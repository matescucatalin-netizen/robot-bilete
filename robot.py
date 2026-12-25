import csv
import datetime as dt
import json
import os
import re
import unicodedata
import urllib.parse as p
import urllib.request as u
from itertools import combinations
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


def fetch_json(url, headers=None):
    req = u.Request(url, headers=headers or {})
    with u.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    odds_key = os.environ["ODDS_API_KEY"]
    fd_key = os.environ.get("FOOTBALL_DATA_KEY", "")

    found = []
    errors = []
    pool = []
    match_meta = {}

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

            match_label = f"{m['home_team']} vs {m['away_team']}"
            hour = t.strftime("%H:%M")
            match_meta[m["id"]] = {
                "id": m["id"],
                "sport": s,
                "home": m["home_team"],
                "away": m["away_team"],
                "match": match_label,
                "hour": hour,
                "books": n_books,
            }

            options = []
            for name, v in probs.items():
                pr = sum(v) / len(v)
                odds, book = best[name]
                if name != "Draw" and pr >= 0.55:
                    pool.append({
                        "id": m["id"],
                        "sport": s,
                        "name": name,
                        "match": match_label,
                        "odds": odds,
                        "prob": pr,
                        "book": book,
                        "status": "pending",
                    })
                if pr >= 0.40:
                    edge = pr * odds - 1.0
                    options.append((edge, pr, odds, book, name, match_label, hour))

            if options:
                found.append(max(options))

    top = sorted(found, reverse=True)[:5]

    # 2. Formă + GG/BTTS din ultimele 10 meciuri (football-data.org)
    teams = {}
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
                    for side, gf, ga in [("homeTeam", h, a), ("awayTeam", a, h)]:
                        team_obj = m[side]
                        t_entry = teams.setdefault(
                            team_obj["id"],
                            {
                                "names": {
                                    words(team_obj.get("name", "")),
                                    words(team_obj.get("shortName") or team_obj.get("name", "")),
                                },
                                "games": [],
                            },
                        )
                        t_entry["games"].append((m["utcDate"], int(gf), int(ga)))
            except Exception as e:
                errors.append(f"formă {code}: {e}")

    missing = set()
    team_stats_cache = {}

    def get_team_stats(name):
        if name in team_stats_cache:
            return team_stats_cache[name]
        w = words(name)
        matches_t = [t for t in teams.values() if w in t["names"]] or [
            t for t in teams.values() if any(n and (n <= w or w <= n) for n in t["names"])
        ]
        if len(matches_t) != 1:
            missing.add(name)
            team_stats_cache[name] = None
            return None
        last = sorted(matches_t[0]["games"])[-10:]
        if len(last) < 5:
            team_stats_cache[name] = None
            return None
        n_g = len(last)
        ppg = sum(3 if gf > ga else 1 if gf == ga else 0 for _, gf, ga in last) / n_g
        diff = sum(gf - ga for _, gf, ga in last) / n_g
        gg = sum(1 for _, gf, ga in last if gf > 0 and ga > 0) / n_g
        o25 = sum(1 for _, gf, ga in last if gf + ga >= 3) / n_g
        stats = {
            "n": n_g,
            "form_score": ppg + 0.25 * clamp(diff, -2.0, 2.0),
            "gg": gg,
            "o25": o25,
        }
        team_stats_cache[name] = stats
        return stats

    pool_form = []
    for x in pool:
        home, away = x["match"].split(" vs ", 1)
        sh, sa = get_team_stats(home), get_team_stats(away)
        adj = 0.0
        if sh and sa:
            direction = 1.0 if x["name"] == home else -1.0
            adj = clamp(0.02 * (sh["form_score"] - sa["form_score"]) * direction, -0.05, 0.05)
        new_prob = clamp(x["prob"] + adj, 0.05, 0.95)
        pool_form.append({**x, "prob": new_prob, "adj": adj})

    # Verificări GG / BTTS pe meciurile zilei
    gg_picks = []
    for mid, meta in match_meta.items():
        sh = get_team_stats(meta["home"])
        sa = get_team_stats(meta["away"])
        if not sh or not sa:
            continue
        btts_prob = clamp(0.25 + 0.55 * ((sh["gg"] + sa["gg"]) / 2.0), 0.20, 0.85)
        o25_prob = clamp(0.25 + 0.55 * ((sh["o25"] + sa["o25"]) / 2.0), 0.20, 0.85)
        gg_picks.append({
            "id": mid,
            "sport": meta["sport"],
            "match": meta["match"],
            "hour": meta["hour"],
            "home_gg": sh["gg"],
            "away_gg": sa["gg"],
            "btts_prob": btts_prob,
            "o25_prob": o25_prob,
        })
    gg_picks.sort(key=lambda r: -r["btts_prob"])

    # 3. Bilete virtuale: încărcare + verificare rezultate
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
                h_goals = goals.get(m["home_team"])
                a_goals = goals.get(m["away_team"])
                if h_goals is None or a_goals is None:
                    continue
                if l.get("market") == "btts":
                    l["status"] = "win" if (h_goals > 0 and a_goals > 0) else "loss"
                else:
                    winner = m["home_team"] if h_goals > a_goals else m["away_team"] if a_goals > h_goals else "Draw"
                    l["status"] = "win" if winner == l.get("name") else "loss"

    for t in tickets:
        legs = t.get("legs", [])
        if not legs:
            continue
        statuses = [l.get("status", "pending") for l in legs]
        if "loss" in statuses:
            t["status"] = "loss"
        elif all(x == "win" for x in statuses):
            t["status"] = "win"
        else:
            t["status"] = "pending"

    # 4. Construire raport Telegram + bilete noi
    text = f"Top {len(top)} - {NOW:%d.%m}\n"
    for i, (edge, pr, odds, book, name, match, hour) in enumerate(top, 1):
        label = "Egal" if name == "Draw" else name
        text += (
            f"\n{i}. {match} ({hour})\n"
            f"{label} @{odds} la {book}\n"
            f"Motiv: șansă medie {pr:.0%}, valoare {edge:+.1%}\n"
        )

    if gg_picks:
        text += "\nVerificare 10m (GG / Ambele marchează):\n"
        for g in gg_picks[:4]:
            text += (
                f"- {g['match']} ({g['hour']}): GG est. {g['btts_prob']:.0%} "
                f"(H {g['home_gg']:.0%} / A {g['away_gg']:.0%}, 3+ {g['o25_prob']:.0%})\n"
            )

    kinds = [("cota 1.30", 2, 1.23, 1.37, pool), ("cota 2.00", 3, 1.85, 2.15, pool)]
    if teams:
        kinds += [
            ("cota 1.30 formă", 2, 1.23, 1.37, pool_form),
            ("cota 2.00 formă", 3, 1.85, 2.15, pool_form),
        ]

    for kind, n_legs, lo, hi, src in kinds:
        if any(t.get("date") == str(NOW.date()) and t.get("kind") == kind for t in tickets):
            continue
        by_match = {}
        for x in sorted(src, key=lambda r: -r["prob"]):
            if x["id"] not in by_match:
                by_match[x["id"]] = x
        ranked = list(by_match.values())[:16]
        valid = [
            c for c in combinations(ranked, n_legs)
            if lo <= prod(x["odds"] for x in c) <= hi
        ]
        if not valid:
            text += f"\nFără bilet {kind} azi."
            continue
        best_combo = max(valid, key=lambda c: prod(x["prob"] for x in c) * (prod(x["odds"] for x in c) ** 0.25))
        total_odds = prod(x["odds"] for x in best_combo)
        tickets.append({
            "date": str(NOW.date()),
            "kind": kind,
            "odds": round(total_odds, 2),
            "status": "pending",
            "legs": [dict(x, market="h2h") for x in best_combo],
        })
        lines = "\n".join(
            f"- {x['match']}: {x['name']} @{x['odds']} la {x['book']}"
            + (f" (formă {x['adj']*100:+.1f}p)" if "adj" in x else "")
            for x in best_combo
        )
        text += f"\n\nBilet {kind} (@{total_odds:.2f}):\n{lines}"

    # Bilet virtual GG (fără cotă de piață, doar monitorizare istorică)
    gg_kind = "GG 10m"
    if len(gg_picks) >= 2 and not any(t.get("date") == str(NOW.date()) and t.get("kind") == gg_kind for t in tickets):
        sel_gg = gg_picks[:2]
        tickets.append({
            "date": str(NOW.date()),
            "kind": gg_kind,
            "odds": 1.0,
            "status": "pending",
            "legs": [
                {
                    "id": g["id"],
                    "sport": g["sport"],
                    "market": "btts",
                    "name": "BTTS Yes",
                    "match": g["match"],
                    "odds": 1.0,
                    "prob": round(g["btts_prob"], 3),
                    "book": "model-10m",
                    "status": "pending",
                }
                for g in sel_gg
            ],
        })

    all_kinds = [k for k, *_ in kinds] + [gg_kind]
    for kind in all_kinds:
        if kind == gg_kind:
            continue
        done = [t for t in tickets if t.get("kind") == kind and t.get("status") != "pending"]
        won = [t for t in done if t.get("status") == "win"]
        if done:
            pnl = sum(100.0 * float(t["odds"]) for t in won) - 100.0 * len(done)
            text += f"\nScor {kind}: {len(won)}/{len(done)} câștigate, profit virtual {pnl:+.0f} lei"

    with open("bilete.json", "w", encoding="utf-8") as f:
        json.dump(tickets, f, ensure_ascii=False, indent=1)

    if missing:
        text += "\nEchipe fără formă găsită: " + ", ".join(sorted(missing))
    if errors:
        text += "\nErori: " + "; ".join(errors)

    send_telegram(text)

    # 5. Jurnal CSV (un rând per meci, cu header la creare)
    csv_exists = os.path.exists("jurnal.csv") and os.path.getsize("jurnal.csv") > 0
    with open("jurnal.csv", "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not csv_exists:
            writer.writerow(["date", "hour", "match", "pick", "odds", "book", "prob", "edge"])
        for edge, pr, odds, book, name, match, hour in top:
            writer.writerow([NOW.date(), hour, match, name, odds, book, round(pr, 3), round(edge, 3)])


if __name__ == "__main__":
    main()
