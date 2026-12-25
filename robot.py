import csv
import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Bucharest")
NOW = dt.datetime.now(TZ)
TODAY_STR = NOW.strftime("%Y-%m-%d")
ALLOWED_DATES = {
    (NOW + dt.timedelta(days=i)).strftime("%Y-%m-%d")
    for i in range(0, 4)
}

ODDS_API_KEY = os.getenv("ODDS_API_KEY", "").strip()
FOOTBALL_DATA_KEY = os.getenv("FOOTBALL_DATA_KEY", "").strip()
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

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

CSV_FIELDS = ["date", "hour", "match", "pick", "odds", "book", "prob", "edge"]


def http_get_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(
        url,
        headers=headers or {"User-Agent": "BetCalcPro/2.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_json_safe(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def load_csv_rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    rows = []
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for r in reader:
                if r.get("match"):
                    rows.append(r)
    except Exception:
        return []
    return rows


def save_csv_rows(path: str, rows: list[dict]):
    seen = set()
    clean = []
    for r in rows:
        key = (r.get("date", ""), r.get("hour", ""), r.get("match", ""), r.get("pick", ""))
        if key in seen:
            continue
        seen.add(key)
        clean.append({k: r.get(k, "") for k in CSV_FIELDS})
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(clean)


def fetch_odds_matches() -> list[dict]:
    if not ODDS_API_KEY:
        print("[DIAG] ODDS_API_KEY este GOL / lipsă.")
        return []
    print(f"[DIAG] ODDS_API_KEY detectat (lungime={len(ODDS_API_KEY)}). Ferestre date: {sorted(ALLOWED_DATES)}")

    out = []
    for sport in SPORTS:
        q = urllib.parse.urlencode({
            "apiKey": ODDS_API_KEY,
            "regions": "eu,uk",
            "markets": "h2h,totals",
            "oddsFormat": "decimal",
        })
        url = f"https://api.the-odds-api.com/v4/sports/{sport}/odds/?{q}"
        try:
            events = http_get_json(url)
        except urllib.error.HTTPError as e:
            print(f"[DIAG] {sport}: HTTP {e.code} ({e.reason})")
            continue
        except Exception as e:
            print(f"[DIAG] {sport}: eroare {e}")
            continue

        if not isinstance(events, list):
            print(f"[DIAG] {sport}: răspuns neașteptat ({type(events).__name__})")
            continue

        kept_sport = 0
        for ev in events:
            commence = ev.get("commence_time", "")
            try:
                dt_ev = dt.datetime.fromisoformat(commence.replace("Z", "+00:00")).astimezone(TZ)
            except Exception:
                continue
            d_str = dt_ev.strftime("%Y-%m-%d")
            if d_str not in ALLOWED_DATES:
                continue

            home = (ev.get("home_team") or "").strip()
            away = (ev.get("away_team") or "").strip()
            if not home or not away:
                continue

            best_1 = best_x = best_2 = 0.0
            best_o25 = 0.0
            best_book = ""

            for bk in ev.get("bookmakers", []):
                bname = bk.get("title", "")
                for mk in bk.get("markets", []):
                    key = mk.get("key")
                    outcomes = {o.get("name"): float(o.get("price") or 0) for o in mk.get("outcomes", [])}
                    if key == "h2h":
                        o1 = outcomes.get(home, 0.0)
                        ox = outcomes.get("Draw", 0.0)
                        o2 = outcomes.get(away, 0.0)
                        if o1 > best_1:
                            best_1, best_book = o1, bname
                        if ox > best_x:
                            best_x = ox
                        if o2 > best_2:
                            best_2 = o2
                    elif key == "totals":
                        for o in mk.get("outcomes", []):
                            if o.get("name") == "Over" and float(o.get("point") or 0) == 2.5:
                                pr = float(o.get("price") or 0)
                                if pr > best_o25:
                                    best_o25 = pr

            if best_1 <= 1.01 or best_2 <= 1.01:
                continue

            inv_1 = 1.0 / best_1
            inv_x = (1.0 / best_x) if best_x > 1.01 else 0.22
            inv_2 = 1.0 / best_2
            s_inv = inv_1 + inv_x + inv_2
            p1, px, p2 = inv_1 / s_inv, inv_x / s_inv, inv_2 / s_inv

            p1x = min(0.95, p1 + px)
            px2 = min(0.95, p2 + px)
            p12 = min(0.96, p1 + p2)
            o1x = round(1.0 / p1x, 2) if p1x > 0.05 else 0.0
            ox2 = round(1.0 / px2, 2) if px2 > 0.05 else 0.0
            o12 = round(1.0 / p12, 2) if p12 > 0.05 else 0.0

            p_o25 = (1.0 / best_o25) if best_o25 > 1.01 else min(0.82, max(0.35, 0.45 + px * 0.6))
            p_gg = min(0.84, max(0.36, 0.42 + (1.0 - abs(p1 - p2)) * 0.35))

            candidates = [
                ("1", best_1, p1),
                ("2", best_2, p2),
                ("1X", o1x, p1x),
                ("X2", ox2, px2),
                ("12", o12, p12),
                ("2.5+", best_o25 if best_o25 > 1.01 else round(1.0 / p_o25, 2), p_o25),
                ("GG", round(1.0 / p_gg, 2), p_gg),
            ]
            viable = [c for c in candidates if c[1] >= 1.25 and c[2] >= 0.52]
            pool = viable if viable else candidates
            best_pick, best_odds, best_prob = max(pool, key=lambda c: c[2] * (1.0 + (c[1] - 1.0) * 0.08))

            markets = {
                "1": {"odds": round(best_1, 2), "prob": round(p1, 3)},
                "2": {"odds": round(best_2, 2), "prob": round(p2, 3)},
                "1X": {"odds": o1x, "prob": round(p1x, 3)},
                "X2": {"odds": ox2, "prob": round(px2, 3)},
                "12": {"odds": o12, "prob": round(p12, 3)},
                "GG": {"odds": round(1.0 / p_gg, 2), "prob": round(p_gg, 3)},
                "2.5+": {"odds": round(best_o25 if best_o25 > 1.01 else 1.0 / p_o25, 2), "prob": round(p_o25, 3)},
            }
            if best_x > 1.01:
                markets["X"] = {"odds": round(best_x, 2), "prob": round(px, 3)}

            edge = round(best_prob * best_odds - 1.0, 3)
            out.append({
                "id": f"{d_str}_{home} vs {away}",
                "date": d_str,
                "hour": dt_ev.strftime("%H:%M"),
                "sport": sport,
                "league": sport,
                "match": f"{home} vs {away}",
                "pick": best_pick,
                "odds": round(best_odds, 2),
                "book": best_book,
                "prob": round(best_prob, 3),
                "edge": edge,
                "markets": markets,
            })
            kept_sport += 1

        print(f"[DIAG] {sport}: total={len(events)}, eligibile={kept_sport}")

    out.sort(key=lambda x: (x["date"], -x["prob"]))
    return out


def plan_auto_count(n_matches: int) -> int:
    if n_matches < 2:
        return 0
    if n_matches <= 3:
        return 2
    if n_matches <= 6:
        return 3
    return 5


def build_auto_tickets(matches: list[dict]) -> list[dict]:
    by_date: dict[str, list[dict]] = {}
    for m in matches:
        by_date.setdefault(m["date"], []).append(m)

    tickets = []
    for d_str, pool in sorted(by_date.items()):
        pool_sorted = sorted(pool, key=lambda x: -x["prob"])
        n_t = plan_auto_count(len(pool_sorted))
        if n_t == 0:
            continue
        used = set()
        for i in range(1, n_t + 1):
            avail = [m for m in pool_sorted if m["match"] not in used]
            if len(avail) < 2:
                avail = pool_sorted
            legs_raw = avail[:2]
            for l in legs_raw:
                used.add(l["match"])
            odds = 1.0
            legs = []
            for l in legs_raw:
                o = float(l.get("odds") or 1.0)
                if o > 1.01:
                    odds *= o
                legs.append({
                    "match": l["match"],
                    "pick": l["pick"],
                    "odds": round(o, 2),
                    "prob": l["prob"],
                    "hour": l.get("hour", ""),
                    "sport": l.get("sport", ""),
                    "status": "pending",
                })
            tickets.append({
                "id": f"rb_{d_str}_Auto #{i}",
                "date": d_str,
                "kind": f"Auto #{i}",
                "stake": 100,
                "odds": round(odds, 2),
                "status": "pending",
                "profit": 0,
                "legs": legs,
            })
    return tickets


def send_telegram_chunks(text: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    limit = 3800
    for i in range(0, len(text), limit):
        ch = text[i:i + limit]
        payload = urllib.parse.urlencode({"chat_id": TG_CHAT_ID, "text": ch}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=payload)
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            print(f"[DIAG] Telegram eroare: {e}")


def main():
    existing_csv = load_csv_rows("jurnal.csv")
    existing_tickets = load_json_safe("bilete.json", [])
    existing_cote = load_json_safe("cote_zi.json", [])

    fresh_matches = fetch_odds_matches()
    print(f"[DIAG] Total meciuri proaspete: {len(fresh_matches)}")

    if fresh_matches:
        new_csv_rows = [
            {
                "date": m["date"],
                "hour": m["hour"],
                "match": m["match"],
                "pick": m["pick"],
                "odds": m["odds"],
                "book": m["book"],
                "prob": m["prob"],
                "edge": m["edge"],
            }
            for m in fresh_matches
        ]
        save_csv_rows("jurnal.csv", new_csv_rows + existing_csv)

        fresh_dates = {m["date"] for m in fresh_matches}
        kept_cote = [m for m in existing_cote if m.get("date") not in fresh_dates]
        cote_zi = fresh_matches + kept_cote
        with open("cote_zi.json", "w", encoding="utf-8") as f:
            json.dump(cote_zi, f, ensure_ascii=False, indent=2)

        with open("analize.json", "w", encoding="utf-8") as f:
            json.dump(fresh_matches, f, ensure_ascii=False, indent=2)

        auto_today = build_auto_tickets(fresh_matches)
        by_id = {t.get("id"): t for t in existing_tickets if isinstance(t, dict)}
        for t in auto_today:
            by_id.setdefault(t["id"], t)
        merged_tickets = list(by_id.values())
        with open("bilete.json", "w", encoding="utf-8") as f:
            json.dump(merged_tickets, f, ensure_ascii=False, indent=2)
        print(f"[DIAG] Salvat: {len(fresh_matches)} meciuri, {len(auto_today)} bilete auto.")
    else:
        save_csv_rows("jurnal.csv", existing_csv)
        with open("bilete.json", "w", encoding="utf-8") as f:
            json.dump(existing_tickets, f, ensure_ascii=False, indent=2)
        with open("cote_zi.json", "w", encoding="utf-8") as f:
            json.dump(existing_cote, f, ensure_ascii=False, indent=2)
        if not os.path.exists("analize.json"):
            with open("analize.json", "w", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False, indent=2)
        auto_today = []
        print("[DIAG] Niciun meci nou; s-a păstrat istoricul existent.")

    lines = [f"BetCalc Pro · {TODAY_STR} (ora {NOW.strftime('%H:%M')})"]
    if fresh_matches:
        lines.append("\nTop 5 variante:")
        for m in fresh_matches[:5]:
            lines.append(f"• {m['hour']} {m['match']} → {m['pick']} @{m['odds']} ({int(m['prob']*100)}%)")
        lines.append(f"\nBilete auto generate: {len(auto_today)}")
        for t in auto_today:
            legs_txt = " + ".join(f"{l['match']} [{l['pick']}]" for l in t["legs"])
            lines.append(f"• {t['date']} {t['kind']} @{t['odds']}: {legs_txt}")
    else:
        lines.append("\nNu s-au găsit meciuri noi în fereastra de 4 zile.")

    done = [t for t in existing_tickets if t.get("status") in ("win", "loss")]
    won = sum(1 for t in done if t.get("status") == "win")
    lines.append(f"\nScor auto total: {won}/{len(done)}")
    send_telegram_chunks("\n".join(lines))


if __name__ == "__main__":
    main()
