import os, csv, json, re, unicodedata, datetime as dt, urllib.request as u, urllib.parse as p
from zoneinfo import ZoneInfo
from itertools import combinations
from math import prod
RO = ZoneInfo("Europe/Bucharest"); now = dt.datetime.now(RO); found = []; errors = []; pool = []
for s in ["soccer_epl","soccer_spain_la_liga","soccer_italy_serie_a","soccer_germany_bundesliga","soccer_france_ligue_one","soccer_uefa_champs_league","soccer_uefa_europa_league","soccer_uefa_europa_conference_league"]:
    try:
        matches = json.load(u.urlopen(u.Request(f"https://bet-proxy.smartdeal-buyonline.workers.dev/?sport={s}", headers={"User-Agent": "robot-bilete"}), timeout=30))
    except Exception as e:
        errors.append(f"{s}: {e}"); continue
    for m in matches:
        t = dt.datetime.fromisoformat(m["commence_time"].replace("Z", "+00:00")).astimezone(RO)
        if t <= now or t.date() > now.date() + dt.timedelta(days=1): continue
        probs, best, n = {}, {}, 0
        for b in m["bookmakers"]:
            for mk in b["markets"]:
                if mk["key"] != "h2h": continue
                inv = sum(1/o["price"] for o in mk["outcomes"]); n += 1
                for o in mk["outcomes"]:
                    probs.setdefault(o["name"], []).append(1/o["price"]/inv)
                    if o["price"] > best.get(o["name"], (0,))[0]: best[o["name"]] = (o["price"], b["title"])
        if n < 3: continue
        options = []
        for name, v in probs.items():
            pr = sum(v)/len(v); odds, book = best[name]
            if pr >= 0.4: pool.append({"day": str(t.date()), "time": t.strftime("%d.%m %H:%M"), "id": m["id"], "sport": s, "name": name, "match": f"{m['home_team']} vs {m['away_team']}", "odds": odds, "prob": pr, "book": book, "status": "pending"})
        for name, v in probs.items():
            pr = sum(v)/len(v); odds, book = best[name]
            if pr >= 0.4: options.append((pr*odds-1, pr, odds, book, name, f"{m['home_team']} vs {m['away_team']}", t.strftime("%d.%m %H:%M")))
        if options: found.append(max(options))
top = sorted(found, reverse=True)[:5]
text = f"Top {len(top)} - {now:%d.%m}\n" + "".join(
    f"\n{i}. {match} ({hour})\n{'Egal' if name=='Draw' else name} @{odds} la {book}\nMotiv: șansă medie {pr:.0%}, cota dă valoare {edge:+.1%}\n"
    for i,(edge,pr,odds,book,name,match,hour) in enumerate(top,1))
# formă: ultimele 10 meciuri din football-data.org (bonus de cel mult 5 puncte)
STOP = {"fc","cf","afc","ssc","ac","as","rc","sc","ss","us","ud","cd","sv","vfb","vfl","tsg","fsv","bc","club","de","calcio","and","rcd","ogc","losc"}
ALIAS = {"inter milan": "internazionale milano", "bayern munich": "bayern munchen", "athletic bilbao": "athletic",
         "atletico madrid": "atletico madrid", "lyon": "lyonnais", "rennes": "rennais", "brest": "brestois",
         "sporting lisbon": "sporting clube portugal"}

def words(name):
    x = "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(c))
    x = " ".join(re.findall("[a-z]+", x))
    x = ALIAS.get(x, x)
    return frozenset(w for w in x.split() if w not in STOP)

teams = {}
for code in ["PL", "PD", "SA", "BL1", "FL1", "CL"]:
    try:
        req = u.Request(f"https://api.football-data.org/v4/competitions/{code}/matches?status=FINISHED", headers={"X-Auth-Token": os.environ["FOOTBALL_DATA_KEY"]})
        for m in json.load(u.urlopen(req, timeout=30))["matches"]:
            h, a = m["score"]["fullTime"]["home"], m["score"]["fullTime"]["away"]
            if h is None or a is None: continue
            for side, gf, ga in [("homeTeam", h, a), ("awayTeam", a, h)]:
                t = teams.setdefault(m[side]["id"], {"names": {words(m[side]["name"]), words(m[side].get("shortName") or m[side]["name"])}, "games": []})
                t["games"].append((m["utcDate"], gf, ga))
    except Exception as e:
        errors.append(f"formă {code}: {e}")

missing = set()
def form(name):
    w = words(name)
    found_ = [t for t in teams.values() if w in t["names"]] or [t for t in teams.values() if any(n and (n <= w or w <= n) for n in t["names"])]
    if len(found_) != 1:
        missing.add(name); return None
    last = sorted(found_[0]["games"])[-10:]
    if len(last) < 5: return None
    points = sum(3 if gf > ga else 1 if gf == ga else 0 for _, gf, ga in last) / len(last)
    diff = sum(gf - ga for _, gf, ga in last) / len(last)
    return points + 0.25 * max(-2, min(2, diff))

pool_form = []
for x in pool:
    home, away = x["match"].split(" vs ", 1)
    fh, fa = form(home), form(away)
    adj = 0
    if fh is not None and fa is not None and x["name"] != "Draw":
        adj = max(-0.05, min(0.05, 0.02 * (fh - fa) * (1 if x["name"] == home else -1)))
    pool_form.append({**x, "prob": x["prob"] + adj, "adj": adj})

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

# bilete virtuale: salvare zilnică și verificare rezultate
try:
    with open("bilete.json") as f: tickets = json.load(f)
except FileNotFoundError:
    tickets = []
start = len(tickets)
for s in {l["sport"] for t in tickets for l in t["legs"] if l["status"] == "pending" and "id" in l}:
    try:
        scores = {m["id"]: m for m in json.load(u.urlopen(u.Request(f"https://bet-proxy.smartdeal-buyonline.workers.dev/?sport={s}&endpoint=scores&daysFrom=3", headers={"User-Agent": "robot-bilete"}), timeout=30))}
    except Exception as e:
        errors.append(f"scoruri {s}: {e}"); continue
    for l in (l for t in tickets for l in t["legs"] if l["status"] == "pending"):
        m = scores.get(l.get("id"))
        if not m or not m["completed"] or not m["scores"]: continue
        g = {x["name"]: int(x["score"]) for x in m["scores"]}
        h, a = g[m["home_team"]], g[m["away_team"]]
        winner = m["home_team"] if h > a else m["away_team"] if a > h else "Draw"
        l["status"] = "win" if winner == l["name"] else "loss"
        l["score"] = f"{h}-{a}"
for t in tickets:
    st = [l["status"] for l in t["legs"]]
    t["status"] = "loss" if "loss" in st else "win" if all(x == "win" for x in st) else "pending"

used_ids = {l.get("id") for t in tickets for l in t["legs"]}  # nu repetăm meciurile
pool = [x for x in pool if x["id"] not in used_ids]
pool_form = [x for x in pool_form if x["id"] not in used_ids]
# doar meciurile de azi; dacă sunt sub 3, luăm și următoarele zile
azi = [x for x in pool if x["day"] == str(now.date())]
if len({x["id"] for x in azi}) >= 3:
    pool, pool_form = azi, [x for x in pool_form if x["day"] == str(now.date())]
KINDS = [("cota 1.30", 2, 1.23, 1.37, pool), ("cota 2.00", 3, 1.85, 2.15, pool)]
if teams:
    KINDS += [("cota 1.30 formă", 2, 1.23, 1.37, pool_form), ("cota 2.00 formă", 3, 1.85, 2.15, pool_form)]
for kind, n, lo, hi, source in KINDS:
    source = sorted((x for x in source if x["prob"] >= 0.4), key=lambda x: -x["prob"])[:60]
    if any(t["date"] == str(now.date()) and t["kind"] == kind for t in tickets): continue
    ok = [c for c in combinations(source, n) if len({x["id"] for x in c}) == n and lo <= prod(x["odds"] for x in c) <= hi]
    if not ok: text += f"\nFără bilet {kind} azi."; continue
    c = max(ok, key=lambda c: prod(x["prob"]*x["odds"] for x in c))
    odds = prod(x["odds"] for x in c)
    tickets.append({"date": str(now.date()), "kind": kind, "odds": round(odds, 2), "status": "pending", "legs": [dict(x) for x in c]})
    text += f"\n\nBilet {kind} (@{odds:.2f}):\n" + "\n".join(f"- {x['match']}: {'Egal' if x['name']=='Draw' else x['name']} @{x['odds']} la {x['book']}" + (f" (formă {x['adj']*100:+.1f}p)" if "adj" in x else "") for x in c)
# mesajul, delimitat pe zile
skipped = [x for x in text.split("\n") if x.startswith("Fără bilet")]
text = f"Robot bilete - {now:%d.%m}"
top_days = {}
for r in top:
    d, m = r[6][:2], r[6][3:5]
    top_days.setdefault(f"{now.year + (int(m) < now.month)}-{m}-{d}", []).append(r)
for d, rows in sorted(top_days.items()):
    text += banner([day_name(d)]) + "TOP selecții\n" + "".join(
        f"• {r[6][-5:]} {r[5]}: {'Egal' if r[4] == 'Draw' else r[4]} @{r[2]} la {r[3]}\n" for r in sorted(rows, key=lambda r: r[6]))
text += render(tickets[start:], lambda t: f"🎫 Bilet {t['kind']} • cotă {t['odds']:.2f}",
    lambda l: f"• {l['match']}: {'Egal' if l['name'] == 'Draw' else l['name']} @{l['odds']}")
text += "".join("\n" + x for x in skipped)
for kind in ["cota 1.30", "cota 2.00", "cota 1.30 formă", "cota 2.00 formă"]:
    done = [t for t in tickets if t["kind"] == kind and t["status"] != "pending"]
    won = [t for t in done if t["status"] == "win"]
    if done: text += f"\nScor {kind}: {len(won)}/{len(done)} câștigate, profit virtual {sum(100*t['odds'] for t in won) - 100*len(done):+.0f} lei"
with open("bilete.json", "w") as f: json.dump(tickets, f, ensure_ascii=False, indent=1)

if missing: text += "\nEchipe fără formă găsită: " + ", ".join(sorted(missing))
if errors: text += "\nErori: " + "; ".join(errors)
for i in range(0, len(text), 3900):
    data = p.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[i:i + 3900]}).encode()
    u.urlopen(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", data, timeout=30)
with open("jurnal.csv", "a", newline="") as f:
    csv.writer(f).writerows([now.date(), r[5], r[4], r[2], r[3], round(r[1],3), round(r[0],3)] for r in top)
with open("erori_robot.json", "w") as f: json.dump(errors, f, ensure_ascii=False)
