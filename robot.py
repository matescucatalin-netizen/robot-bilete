import csv
import datetime as dt
import json
import os
import re
import unicodedata
import urllib.parse as p
import urllib.request as u
from math import prod
from zoneinfo import ZoneInfo

RO = ZoneInfo("Europe/Bucharest")
NOW = dt.datetime.now(RO)

SPORTS = [
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_france_ligue_one",
    "soccer_uefa_champs_league",
    "soccer_uefa_europa_league",
    "soccer_uefa_europa_conference_league",
]

STOP = {
    "fc", "cf", "afc", "ssc", "ac", "as", "rc", "sc", "ss", "us", "ud",
    "cd", "sv", "vfb", "vfl", "tsg", "fsv", "bc", "club", "de", "calcio",
    "and", "rcd", "ogc", "losc",
}

ALIAS = {
    "inter milan": "internazionale milano",
    "bayern munich": "bayern munchen",
    "athletic bilbao": "athletic",
    "atletico madrid": "atletico madrid",
    "lyon": "lyonnais",
    "rennes": "rennais",
    "brest": "brestois",
    "sporting lisbon": "sporting clube portugal",
}


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def words(name):
    x = "".join(
        c for c in unicodedata.normalize("NFKD", (name or "").lower())
        if not unicodedata.combining(c)
    )
    x = " ".join(re.findall("[a-z]+", x))
    x = ALIAS.get(x, x)
    return frozenset(w for w in x.split() if w not in STOP)


def fetch_json(url, headers=None):
    req = u.Request(url, headers=headers or {})
    with u.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    limit = 3800
    chunks = []
    rest = text
    while rest:
        if len(rest) <= limit:
            chunks.append(rest)
            break
        cut = rest.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")

    for part in chunks:
        payload = p.urlencode({"chat_id": chat_id, "text": part}).encode()
        try:
            u.urlopen(url, payload, timeout=30).read()
        except Exception as e:
            print("Telegram error:", e)


def main():
    odds_key = os.environ["ODDS_API_KEY"]
    fd_key = os.environ.get("FOOTBALL_DATA_KEY", "")

    errors = []
    raw_matches = []

    # 1. Cote h2h din The Odds API
    for s in SPORTS:
        try:
            matches = fetch_json(
                f"https://api.the-odds-api.com/v4/sports/{s}/odds/?regions=eu&markets=h2h&apiKey={odds_key}"
            )
        except Exception as e:
            errors.append(f"{s}: {e}")
            continue

        for m in matches:
            t = dt.datetime.fromisoformat(m["commence_time"].replace("Z", "+00:00")).astimezone(RO)
            if t.date() != NOW.date() or t <= NOW:
                continue

            probs, best, n_books = {}, {}, 0
            for b in m.get("bookmakers", []):
                for mk in b.get("markets", []):
                    if mk.get("key") != "h2h":
                        continue
                    outcomes = [o for o in mk.get("outcomes", []) if float(o.get("price", 0)) > 1.01]
                    if len(outcomes) < 2:
                        continue
                    inv = sum(1.0 / float(o["price"]) for o in outcomes)
                    n_books += 1
                    for o in outcomes:
                        name = o["name"]
                        price = float(o["price"])
                        probs.setdefault(name, []).append((1.0 / price) / inv)
                        if price > best.get(name, (0.0, ""))[0]:
                            best[name] = (price, b.get("title", ""))

            if n_books < 3:
                continue

            avg_probs = {k: sum(v) / len(v) for k, v in probs.items()}
            raw_matches.append({
                "id": m["id"],
                "sport": s,
                "home": m["home_team"],
                "away": m["away_team"],
                "match": f"{m['home_team']} vs {m['away_team']}",
                "hour": t.strftime("%H:%M"),
                "probs": avg_probs,
                "best": best,
                "books": n_books,
            })

    # 2. Formă ultimele 10 meciuri + H2H ultimele 5 directe (football-data.org)
    teams = {}
    h2h_store = {}
    if fd_key:
        for code in ["PL", "PD", "SA", "BL1", "FL1", "CL"]:
            try:
                data = fetch_json(
                    f"https://api.football-data.org/v4/competitions/{code}/matches?status=FINISHED",
                    headers={"X-Auth-Token": fd_key},
                )
                for m in data.get("matches", []):
                    ft = (m.get("score") or {}).get("fullTime") or {}
                    h, a = ft.get("home"), ft.get("away")
                    if h is None or a is None:
                        continue
                    h_id = m["homeTeam"]["id"]
                    a_id = m["awayTeam"]["id"]
                    gf, ga = int(h), int(a)
                    utc = m["utcDate"]

                    for side, tid, xgf, xga in [("homeTeam", h_id, gf, ga), ("awayTeam", a_id, ga, gf)]:
                        obj = m[side]
                        entry = teams.setdefault(
                            tid,
                            {
                                "names": {
                                    words(obj.get("name", "")),
                                    words(obj.get("shortName") or obj.get("name", "")),
                                },
                                "games": [],
                            },
                        )
                        entry["games"].append((utc, xgf, xga))

                    pair = tuple(sorted((h_id, a_id)))
                    h2h_store.setdefault(pair, []).append((utc, h_id, gf, ga))
            except Exception as e:
                errors.append(f"formă {code}: {e}")

    missing = set()
    cache = {}

    def get_team(name):
        if name in cache:
            return cache[name]
        w = words(name)
        found_t = [t for t in teams.values() if w in t["names"]] or [
            t for t in teams.values() if any(n and (n <= w or w <= n) for n in t["names"])
        ]
        if len(found_t) != 1:
            missing.add(name)
            cache[name] = None
            return None
        last = sorted(found_t[0]["games"])[-10:]
        if len(last) < 5:
            cache[name] = None
            return None
        n_g = len(last)
        ppg = sum(3 if x > y else 1 if x == y else 0 for _, x, y in last) / n_g
        diff = sum(x - y for _, x, y in last) / n_g
        gg = sum(1 for _, x, y in last if x > 0 and y > 0) / n_g
        o25 = sum(1 for _, x, y in last if x + y >= 3) / n_g
        tid = next((k for k, v in teams.items() if v is found_t[0]), None)
        res = {"id": tid, "form": ppg + 0.25 * clamp(diff, -2.0, 2.0), "gg": gg, "o25": o25}
        cache[name] = res
        return res

    def get_h2h(id_a, id_b):
        if not id_a or not id_b:
            return None
        games = sorted(h2h_store.get(tuple(sorted((id_a, id_b))), []))[-5:]
        if not games:
            return None
        n_g = len(games)
        return {
            "gg": sum(1 for _, _, x, y in games if x > 0 and y > 0) / n_g,
            "o25": sum(1 for _, _, x, y in games if x + y >= 3) / n_g,
        }

    # 3. Alege cea mai bună variantă per meci după procentul calculat
    best_per_match = []
    for m in raw_matches:
        home, away = m["home"], m["away"]
        p_h = m["probs"].get(home, 0.0)
        p_d = m["probs"].get("Draw", 0.0)
        p_a = m["probs"].get(away, 0.0)

        th, ta = get_team(home), get_team(away)
        h2h = get_h2h(th["id"] if th else None, ta["id"] if ta else None)

        candidates = []
        for side_name, label, base_p in [
            (home, f"Victorie {home}", p_h),
            (away, f"Victorie {away}", p_a),
            (home, "1X", p_h + p_d),
            (away, "X2", p_a + p_d),
            ("12", "12", p_h + p_a),
        ]:
            odds, book = m["best"].get(side_name, (1.0, m["best"].get(home, (1.0, ""))[1]))
            adj = 0.0
            if th and ta and side_name in (home, away):
                direction = 1.0 if side_name == home else -1.0
                adj = clamp(0.02 * (th["form"] - ta["form"]) * direction, -0.05, 0.05)
            pr = clamp(base_p + adj, 0.05, 0.95)
            edge = pr * odds - 1.0 if odds > 1.01 else 0.0
            candidates.append({
                "id": m["id"],
                "sport": m["sport"],
                "market": "1x2_dc",
                "name": side_name,
                "pick": label,
                "match": m["match"],
                "hour": m["hour"],
                "odds": round(odds, 2),
                "book": book,
                "prob": round(pr, 4),
                "edge": round(edge, 4),
                "status": "pending",
            })

        if th and ta:
            gg_base = (th["gg"] + ta["gg"]) / 2.0
            gg_h2h = h2h["gg"] if h2h else gg_base
            p_gg = clamp(0.25 + 0.35 * gg_base + 0.20 * gg_h2h, 0.20, 0.85)
            candidates.append({
                "id": m["id"],
                "sport": m["sport"],
                "market": "btts",
                "name": "BTTS Yes",
                "pick": "GG (Ambele marchează)",
                "match": m["match"],
                "hour": m["hour"],
                "odds": 1.0,
                "book": "model-10m+h2h",
                "prob": round(p_gg, 4),
                "edge": 0.0,
                "status": "pending",
            })

            o25_base = (th["o25"] + ta["o25"]) / 2.0
            o25_h2h = h2h["o25"] if h2h else o25_base
            p_o25 = clamp(0.25 + 0.35 * o25_base + 0.20 * o25_h2h, 0.20, 0.85)
            candidates.append({
                "id": m["id"],
                "sport": m["sport"],
                "market": "o25",
                "name": "Over 2.5",
                "pick": "Peste 2.5 goluri",
                "match": m["match"],
                "hour": m["hour"],
                "odds": 1.0,
                "book": "model-10m+h2h",
                "prob": round(p_o25, 4),
                "edge": 0.0,
                "status": "pending",
            })

        winner = max(candidates, key=lambda c: c["prob"])
        best_per_match.append(winner)

    best_per_match.sort(key=lambda x: -x["prob"])
    top = best_per_match[:5]

    # 4. Bilete virtuale: încărcare + verificare rezultate
    try:
        with open("bilete.json", encoding="utf-8") as f:
            tickets = json.load(f)
        if not isinstance(tickets, list):
            tickets = []
    except FileNotFoundError:
        tickets = []

    pending_sports = {
        l["sport"]
        for t in tickets
        for l in t.get("legs", [])
        if l.get("status") == "pending" and l.get("sport")
    }
    for s in pending_sports:
        try:
            score_list = fetch_json(
                f"https://api.the-odds-api.com/v4/sports/{s}/scores/?daysFrom=3&apiKey={odds_key}"
            )
            scores = {m["id"]: m for m in score_list}
        except Exception as e:
            errors.append(f"scoruri {s}: {e}")
            continue

        for t in tickets:
            for l in t.get("legs", []):
                if l.get("status") != "pending":
                    continue
                m = scores.get(l.get("id"))
                if not m or not m.get("completed") or not m.get("scores"):
                    continue
                goals = {x["name"]: int(x["score"]) for x in m["scores"]}
                h_g = goals.get(m["home_team"])
                a_g = goals.get(m["away_team"])
                if h_g is None or a_g is None:
                    continue

                mkt = l.get("market")
                name = l.get("name")
                if mkt == "btts":
                    l["status"] = "win" if (h_g > 0 and a_g > 0) else "loss"
                elif mkt == "o25":
                    l["status"] = "win" if (h_g + a_g >= 3) else "loss"
                elif name == "12":
                    l["status"] = "win" if (h_g != a_g) else "loss"
                elif l.get("pick") == "1X":
                    l["status"] = "win" if (h_g >= a_g) else "loss"
                elif l.get("pick") == "X2":
                    l["status"] = "win" if (a_g >= h_g) else "loss"
                else:
                    winner_team = m["home_team"] if h_g > a_g else m["away_team"] if a_g > h_g else "Draw"
                    l["status"] = "win" if winner_team == name else "loss"

    for t in tickets:
        legs = t.get("legs", [])
        if not legs:
            continue
        st = [l.get("status", "pending") for l in legs]
        if "loss" in st:
            t["status"] = "loss"
        elif all(x == "win" for x in st):
            t["status"] = "win"
        else:
            t["status"] = "pending"

    # 5. Generează 5 bilete auto pe zi (doar dacă nu există deja pe azi)
    day_str = str(NOW.date())
    if not any(t.get("date") == day_str and str(t.get("kind", "")).startswith("Auto #") for t in tickets):
        used = set()
        for idx in range(1, 6):
            avail = [x for x in best_per_match if x["id"] not in used]
            if len(avail) < 2:
                avail = best_per_match
            if len(avail) < 2:
                break
            picks = avail[:2]
            for x in picks:
                used.add(x["id"])
            priced = [x["odds"] for x in picks if float(x.get("odds", 1.0)) > 1.01]
            odds = round(prod(priced), 2) if len(priced) == len(picks) else 1.0
            prob_combo = prod(x["prob"] for x in picks)
            tickets.append({
                "date": day_str,
                "kind": f"Auto #{idx}",
                "prob_combo": round(prob_combo, 4),
                "odds": odds,
                "status": "pending",
                "legs": [dict(x, status="pending") for x in picks],
            })

    with open("bilete.json", "w", encoding="utf-8") as f:
        json.dump(tickets, f, ensure_ascii=False, indent=1)

    # 6. Raport Telegram
    text = f"Top {len(top)} (cea mai bună variantă) - {NOW:%d.%m}\n"
    for i, x in enumerate(top, 1):
        odds_txt = f" @{x['odds']:.2f} ({x['book']})" if x["odds"] > 1.01 else ""
        text += f"\n{i}. {x['match']} ({x['hour']})\n{x['pick']} — {x['prob']:.0%}{odds_txt}\n"

    today_auto = [t for t in tickets if t.get("date") == day_str and str(t.get("kind", "")).startswith("Auto #")]
    if today_auto:
        text += "\nBilete auto azi:\n"
        for t in today_auto:
            legs_txt = " + ".join(f"{l['match'].split(' vs ')[0]}: {l['pick']} ({l['prob']:.0%})" for l in t["legs"])
            text += f"- {t['kind']} [{t['status']}]: {legs_txt}\n"

    done_auto = [t for t in tickets if str(t.get("kind", "")).startswith("Auto #") and t.get("status") != "pending"]
    won_auto = [t for t in done_auto if t.get("status") == "win"]
    if done_auto:
        text += f"\nScor auto total: {len(won_auto)}/{len(done_auto)} câștigate"

    if missing:
        text += "\nEchipe fără istoric: " + ", ".join(sorted(missing))
    if errors:
        text += "\nErori: " + "; ".join(errors)

    send_telegram(text)

    # 7. Jurnal CSV (un rând per meci, cu header la creare)
    csv_exists = os.path.exists("jurnal.csv") and os.path.getsize("jurnal.csv") > 0
    with open("jurnal.csv", "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not csv_exists:
            writer.writerow(["date", "hour", "match", "pick", "odds", "book", "prob", "edge"])
        for x in top:
            writer.writerow([day_str, x["hour"], x["match"], x["pick"], x["odds"], x["book"], x["prob"], x["edge"]])


if __name__ == "__main__":
    main()
