# bilete din ultimele 10 meciuri: generare, verificare, scor pe Telegram
import os, json, time, datetime as dt, urllib.request as u, urllib.parse as p
from zoneinfo import ZoneInfo
from math import prod

RO = ZoneInfo("Europe/Bucharest"); now = dt.datetime.now(RO); today = str(now.date())
RAPORT = os.environ.get("RAPORT") == "1"  # seara: doar verifică, nu face bilete
if not RAPORT: time.sleep(65)  # limita de 10 cereri pe minut (robot.py a folosit deja 6)
matches, errors = {}, []
for code in ["PL", "PD", "SA", "BL1", "FL1", "CL", "ELC", "DED", "PPL"]:  # 9 cereri, limita gratuită e 10 pe minut
    try:
        req = u.Request(f"https://api.football-data.org/v4/competitions/{code}/matches", headers={"X-Auth-Token": os.environ["FOOTBALL_DATA_KEY"]})
        for m in json.load(u.urlopen(req, timeout=30))["matches"]:
            matches[str(m["id"])] = m
    except Exception as e:
        errors.append(f"{code}: {e}")

def goals(m):
    s = m["score"]; f = s.get("regularTime") or s["fullTime"]; h = s.get("halfTime") or {}
    return (f["home"], f["away"], h.get("home"), h.get("away"))

# fiecare piață: (are nevoie de pauză, test gazde, test oaspeți); g = (date, primite, date pauză, primite pauză)
def won(g): return g[0] > g[1] or (g[2] is not None and g[2] > g[3])
def lost(g): return g[0] < g[1] or (g[2] is not None and g[2] < g[3])
def draw(g): return g[0] == g[1] or (g[2] is not None and g[2] == g[3])
MARKETS = {
    "PSF 1": (True, won, lost), "PSF X": (True, draw, draw), "PSF 2": (True, lost, won),
    "Prima repriză 2+ goluri": (True, lambda g: g[2] + g[3] >= 2, None),
    "GG": (False, lambda g: g[0] > 0 and g[1] > 0, None),
    "Peste 1.5": (False, lambda g: g[0] + g[1] >= 2, None),
    "Peste 2.5": (False, lambda g: g[0] + g[1] >= 3, None),
    "Sub 3.5": (False, lambda g: g[0] + g[1] <= 3, None),
    "Peste 3.5": (False, lambda g: g[0] + g[1] >= 4, None),
    "Peste 4.5": (False, lambda g: g[0] + g[1] >= 5, None),
    "Sub 4.5": (False, lambda g: g[0] + g[1] <= 4, None),
    "GG sau peste 2.5": (False, lambda g: (g[0] > 0 and g[1] > 0) or g[0] + g[1] >= 3, None),
    "GG și peste 2.5": (False, lambda g: g[0] > 0 and g[1] > 0 and g[0] + g[1] >= 3, None),
    "1X": (False, lambda g: g[0] >= g[1], lambda g: g[0] <= g[1]),
    "X2": (False, lambda g: g[0] <= g[1], lambda g: g[0] >= g[1]),
    "12": (False, lambda g: g[0] != g[1], None),
    "Gazde peste 0.5": (False, lambda g: g[0] >= 1, lambda g: g[1] >= 1),
    "Gazde peste 1.5": (False, lambda g: g[0] >= 2, lambda g: g[1] >= 2),
    "Oaspeții marchează": (False, lambda g: g[1] >= 1, lambda g: g[0] >= 1),
    "Gol în prima repriză": (True, lambda g: g[2] + g[3] >= 1, None),
    "Repriza 2 cu mai multe goluri": (True, lambda g: g[0] + g[1] - g[2] - g[3] > g[2] + g[3], None),
}

games, league = {}, []
at_home, away_from = {}, {}  # separat acasă și deplasare
for m in sorted(matches.values(), key=lambda m: m["utcDate"]):
    if m["status"] != "FINISHED": continue
    h, a, hh, ha = goals(m)
    if h is None: continue
    league.append((h, a, hh, ha))
    at_home.setdefault(m["homeTeam"]["id"], []).append((h, a, hh, ha))
    away_from.setdefault(m["awayTeam"]["id"], []).append((a, h, ha, hh))
    games.setdefault(m["homeTeam"]["id"], []).append((h, a, hh, ha))
    games.setdefault(m["awayTeam"]["id"], []).append((a, h, ha, hh))

def rate(home, away, need):
    options = []
    for name, (need_ht, fh, fa) in MARKETS.items():
        ok = lambda g: not need_ht or g[2] is not None
        hg, ag, lg = [g for g in home if ok(g)], [g for g in away if ok(g)], [g for g in league if ok(g)]
        if len(hg) + len(ag) < need: continue
        base = sum(map(fh, lg)) / len(lg)
        hit = sum(map(fh, hg)) + sum(map(fa or fh, ag))
        pr = (hit + 5 * base) / (len(hg) + len(ag) + 5)
        if pr >= 0.55: options.append((pr - base, pr, name))
    return options

candidates, split = [], []
for mid, m in matches.items():
    start = dt.datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00")).astimezone(RO)
    if m["status"] not in ("TIMED", "SCHEDULED") or start <= now or start.date() > now.date() + dt.timedelta(days=1): continue
    home, away = games.get(m["homeTeam"]["id"], [])[-10:], games.get(m["awayTeam"]["id"], [])[-10:]
    if len(home) < 5 or len(away) < 5: continue
    options = rate(home, away, 10)
    venue = rate(at_home.get(m["homeTeam"]["id"], [])[-10:], away_from.get(m["awayTeam"]["id"], [])[-10:], 8)
    if venue:
        _, pr, name = max(venue)
        split.append({"id": mid, "match": f"{m['homeTeam']['name']} - {m['awayTeam']['name']}", "time": start.strftime("%d.%m %H:%M"), "pick": name, "prob": round(pr, 3), "status": "pending"})
    if options:
        _, pr, name = max(options)
        candidates.append({"id": mid, "match": f"{m['homeTeam']['name']} - {m['awayTeam']['name']}", "time": start.strftime("%d.%m %H:%M"), "pick": name, "prob": round(pr, 3), "status": "pending", "options": [(n_, round(p_, 3)) for _, p_, n_ in options]})

try:
    with open("analiza.json") as f: tickets = json.load(f)
except FileNotFoundError:
    tickets = []

used_ids = {l["id"] for t in tickets for l in t["legs"]}  # nu repetăm meciurile
candidates = [x for x in candidates if x["id"] not in used_ids]
split = [x for x in split if x["id"] not in used_ids]
# doar meciurile de azi; dacă sunt sub 3, luăm și următoarele zile
def only_today(items):
    now_day = [x for x in items if x["time"].startswith(f"{now:%d.%m}")]
    return now_day if len(now_day) >= 3 else items
candidates, split = only_today(candidates), only_today(split)

# afișare pe zile în Telegram
ZILE = ["LUNI", "MARȚI", "MIERCURI", "JOI", "VINERI", "SÂMBĂTĂ", "DUMINICĂ"]
def day_of(l, t):
    if "day" in l: return l["day"]
    d, m, sep = l.get("time", "")[:2], l.get("time", "")[3:5], l.get("time", "")[2:3]
    if sep != ".": return t["date"]
    return f"{int(t['date'][:4]) + (m < t['date'][5:7])}-{m}-{d}"
def day_name(d):
    x = dt.date.fromisoformat(d); return f"{ZILE[x.weekday()]} {x:%d.%m.%Y}"
def banner(names):
    return "\n\n━━━━━━━━━━━━━━━\n" + "".join(f"      📅 {n}\n" for n in names) + "━━━━━━━━━━━━━━━\n"
def render(ts, head, line):
    groups = {}
    for t in ts:
        groups.setdefault(tuple(sorted({day_of(l, t) for l in t["legs"]})), []).append(t)
    out = ""
    for days, items in sorted(groups.items()):
        out += banner([day_name(d) for d in days])
        for t in items:
            out += "\n" + head(t) + "\n"
            for d in days:
                if len(days) > 1: out += f"  ▸ {day_name(d)}\n"
                out += "".join(line(l) + "\n" for l in t["legs"] if day_of(l, t) == d)
    return out

# verificare rezultate
before = json.dumps(tickets)
start = len(tickets)
def head_new(t):
    total = prod(l["prob"] for l in t["legs"])
    return f"🎫 Bilet {t.get('kind') or str(t['size']) + ' selecții'} • șansă {total:.0%} • cotă estimată {1 / total:.2f}"
for t in tickets:
    for l in t["legs"]:
        m = matches.get(l["id"])
        if m and m["status"] == "FINISHED" and goals(m)[0] is not None:  # scorul, și la cele deja verificate
            g = goals(m)
            l["score"] = f"{g[0]}-{g[1]}" + (f" (pauză {g[2]}-{g[3]})" if g[2] is not None else "")
        if l["status"] != "pending" or not m: continue
        if m["status"] in ("POSTPONED", "CANCELLED"): l["status"] = "void"; continue
        if m["status"] != "FINISHED": continue
        g = goals(m); need_ht, test, _ = MARKETS[l["pick"]]
        if g[0] is None or (need_ht and g[2] is None): continue
        l["status"] = "win" if test(g) else "loss"
    st = [l["status"] for l in t["legs"]]
    t["status"] = "loss" if "loss" in st else "pending" if "pending" in st else "win" if "win" in st else "void"

text = f"Analiză 10 meciuri - {now:%d.%m}\n"
if not RAPORT and not any(t["date"] == today for t in tickets):
    candidates.sort(key=lambda x: -x["prob"])
    used = 0
    for n in (3, 4, 5):
        if len(candidates) < n: break
        legs = candidates[used:used + n] if len(candidates) >= used + n else candidates[:n]
        used += n
        tickets.append({"date": today, "size": n, "status": "pending", "legs": [{k: v for k, v in x.items() if k != "options"} for x in legs]})
        text += f"\nBilet {n} selecții (șansă {prod(x['prob'] for x in legs):.0%}, cotă estimată {1/prod(x['prob'] for x in legs):.2f}):\n" + "".join(f"- {x['time']} {x['match']}: {x['pick']} ({x['prob']:.0%})\n" for x in legs)
    # câte un bilet de 3 pe fiecare piață, ca să comparăm piețele
    for name in MARKETS:
        pool = sorted(((pr, x) for x in candidates for nm, pr in x["options"] if nm == name), key=lambda z: -z[0])[:3]
        if len(pool) < 3: continue
        legs = [{**{k: v for k, v in x.items() if k != "options"}, "pick": name, "prob": pr} for pr, x in pool]
        tickets.append({"date": today, "size": 0, "kind": f"3 x {name}", "status": "pending", "legs": legs})
        text += f"\nBilet 3 x {name} (șansă {prod(l['prob'] for l in legs):.0%}, cotă estimată {1/prod(l['prob'] for l in legs):.2f}):\n" + "".join(f"- {l['match']} ({l['prob']:.0%})\n" for l in legs)
    best = sorted(split, key=lambda x: -x["prob"])[:3]
    if len(best) == 3:
        tickets.append({"date": today, "size": 0, "kind": "3 x acasă/deplasare", "status": "pending", "legs": [dict(x) for x in best]})
        text += f"\nBilet 3 x acasă/deplasare (cotă estimată {1/prod(x['prob'] for x in best):.2f}):\n" + "".join(f"- {x['match']}: {x['pick']} ({x['prob']:.0%})\n" for x in best)
    if used == 0: text += f"\nPrea puține meciuri noi azi și mâine ({len(candidates)}).\n"

if not RAPORT and tickets[start:]:
    text = f"Analiză 10 meciuri - {now:%d.%m}" + render(tickets[start:], head_new,
        lambda l: f"• {l.get('time', '')[-5:]} {l['match']}: {l['pick']} ({l['prob']:.0%})")

if RAPORT:
    recent = {today, str(now.date() - dt.timedelta(days=1))}
    icon = {"win": "✅", "loss": "❌", "pending": "⏳", "void": "➖"}
    text = "Raport de seară" + render([t for t in tickets if t["date"] in recent],
        lambda t: f"{icon[t['status']]} Bilet {t.get('kind') or str(t['size']) + ' selecții'}",
        lambda l: f"  {icon[l['status']]} {l['match']}: {l['pick']}{' → ' + l['score'] if 'score' in l else ''}")
    text += "\n"

for n in (3, 4, 5):
    done = [t for t in tickets if t["size"] == n and t["status"] in ("win", "loss")]
    if done: text += f"\nBilete de {n}: {sum(t['status'] == 'win' for t in done)}/{len(done)} câștigate"
for name in MARKETS:
    done = [t for t in tickets if t.get("kind") == f"3 x {name}" and t["status"] in ("win", "loss")]
    if done: text += f"\nBilete 3 x {name}: {sum(t['status'] == 'win' for t in done)}/{len(done)}"
done = [t for t in tickets if t.get("kind") == "3 x acasă/deplasare" and t["status"] in ("win", "loss")]
if done: text += f"\nBilete acasă/deplasare: {sum(t['status'] == 'win' for t in done)}/{len(done)}"
legs = {(l["id"], l["pick"]): l for t in tickets for l in t["legs"] if l["status"] in ("win", "loss")}
for name in MARKETS:
    s = [l for (_, pick), l in legs.items() if pick == name]
    if s: text += f"\n{name}: {sum(l['status'] == 'win' for l in s)}/{len(s)}"
if errors: text += "\nErori: " + "; ".join(errors)

for t in tickets:  # stemele echipelor
    for l in t["legs"]:
        m = matches.get(l["id"])
        if m: l["crests"] = [m["homeTeam"].get("crest"), m["awayTeam"].get("crest")]
with open("analiza.json", "w") as f: json.dump(tickets, f, ensure_ascii=False, indent=1)
# la verificările automate scriem doar dacă s-a schimbat ceva
quiet = RAPORT and before == json.dumps(tickets) and os.environ.get("GITHUB_EVENT_NAME") == "schedule"
# mesajele lungi se trimit în bucăți
for i in range(0, 0 if quiet else len(text), 3900):
    data = p.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[i:i + 3900]}).encode()
    u.urlopen(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", data, timeout=30)
