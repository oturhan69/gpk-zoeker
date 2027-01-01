"""Download the newest NDW traffic signs and PDOK postcodes and rebuild data/."""
import collections, concurrent.futures as cf, datetime, json, math, os, re, time, urllib.error, urllib.request

OUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.makedirs(OUT + "/data", exist_ok=True)
AGENT = {"User-Agent": "parking-lookup/1.0"}
B="https://api.pdok.nl/bzk/locatieserver/search/v3_1/free?q=*:*&fq=type:postcode&fl=postcode,straatnaam,woonplaatsnaam,centroide_ll&sort=postcode%20asc"
def get(u):
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers=AGENT),timeout=60) as r: return json.load(r)["response"]
        except urllib.error.HTTPError as e:
            if e.code==400: raise
            err=e
        except Exception as e: err=e
        time.sleep(3*(i+1))
    raise err
def pc3(p):
    out=[];start=0
    while True:
        r=get(f"{B}&fq=postcode:{p}*&rows=100&start={start}")
        out+=r["docs"];start+=len(r["docs"])
        if not r["docs"] or start>=r["numFound"]: break
    assert len(out)==r["numFound"],(p,len(out),r["numFound"])
    return out
rows = []
with cf.ThreadPoolExecutor(6) as ex:
    for part in ex.map(pc3, range(100, 1000)):
        rows += part

url = "https://data.ndw.nu/api/rest/static-road-data/traffic-signs/v4/current-state?rvvCode=E6"
with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=600) as r:
    feats = json.load(r)["features"]
# Never overwrite good data with a partial download.
assert len(rows) > 400_000, f"too few postcodes: {len(rows)}"
assert len(feats) > 80_000, f"too few signs: {len(feats)}"
dump = lambda name, obj: open(f"{OUT}/data/{name}.json", "w").write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

# A sub-sign is acceptable for a public spot only if it is about time, days, disc or direction.
TIME = re.compile(r"^(?:[\s\d.:,;\-–/()]|max(?:imaal)?|uur|u|h|hr|min|ma|di|wo|do|vr|za|zo|t/m|tm|tot|van|en|op|"
                  r"met|parkeerschijf|verplicht|gebruik|parkeerduur|parkeren|\dx)*$", re.I)

GENERAL = re.compile(r"^(algemeen|algemene\s+(gpp|gehandicaptenparkeerplaats))\b", re.I)

def public(signs):
    """Return the time-limit text for a public spot, or None when the spot may be reserved."""
    notes = []
    # A time limit marks a general spot; the extra blank plate next to it is usually the arrows.
    limited = any(TIME.match(s.get("text") or "-x") and re.search(r"max|uur|\d\s*h\b", s.get("text") or "", re.I) for s in signs)
    general = any(GENERAL.match((s.get("text") or "").strip()) and "kenteken" not in s["text"].lower() for s in signs)
    limited = limited or general
    for s in signs:
        kind, text = s["type"], (s.get("text") or "").strip()
        if limited and kind == "VRIJ" and not text:
            continue
        if general and kind != "KEN" and GENERAL.match(text) and "kenteken" not in text.lower():
            notes.append(text)
        elif kind == "TIJD":
            notes.append(text)
        elif kind == "RICH" and (not text or text.startswith("[[")):
            continue
        elif kind in ("VRIJ", "RICH") and text and TIME.match(text):
            notes.append(text)
        else:
            return None  # KEN, VOOR, UIT, blacked-out licence plate, unreadable, free text
    return ", ".join(n for n in notes if n and not re.fullmatch(r"\d\s*x", n, re.I))

spots, grid = [], collections.defaultdict(list)
for f in feats:
    p = f["properties"]
    note = public(p.get("textSigns") or [])
    if note is None:
        continue
    lon, lat = f["geometry"]["coordinates"]
    road = p.get("roadName") or "onbekende weg"
    seen = (p.get("lastSeenOn") or "")[:4]
    photo = (p.get("imageUrl") or "").rsplit("/", 1)[-1]
    cell = (round(lat * 2000), round(lon * 1200))
    near = None
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            for s in grid[(cell[0] + dy, cell[1] + dx)]:
                if s[2] == road and math.hypot((s[0] - lat) * 111200, (s[1] - lon) * 68000) < 25:
                    near = s
    if near:  # several signs marking the same group of bays
        if note and not near[4]:
            near[4], near[6] = note, photo
        near[5] = max(near[5], seen)
        continue
    s = [round(lat, 5), round(lon, 5), road, p.get("townName") or p.get("countyName") or "", note, seen, photo]
    spots.append(s)
    grid[cell].append(s)
# Spots reported as private on site stay out, whatever the sign data says.
private = json.load(open(OUT + "/scripts/prive.json"))
is_private = lambda lat, lon: any(math.hypot((p["lat"] - lat) * 111200, (p["lon"] - lon) * 68000) < 25 for p in private)
spots = [s for s in spots if not is_private(s[0], s[1])]
previous = OUT + "/data/plekken.json"
if os.path.exists(previous):
    assert len(spots) > 0.9 * len(json.load(open(previous))), "public spots dropped more than 10%, check the source"
dump("plekken", spots)

chunks = collections.defaultdict(lambda: collections.defaultdict(list))
places = collections.defaultdict(set)
for r in rows:
    lon, lat = map(float, r["centroide_ll"][6:-1].split())
    pc, place = r["postcode"], r["woonplaatsnaam"]
    chunks[pc[:2]][f'{place}|{r["straatnaam"]}'].append([pc[2:], round((lat - 50) * 1e5), round((lon - 3) * 1e5)])
    places[place].add(pc[:2])
for k, v in chunks.items():
    dump("pc" + k, v)
dump("plaatsen", {k: sorted(v) for k, v in sorted(places.items())})

print("signs", len(feats), "public spots", len(spots), "places", len(places), "files", len(os.listdir(OUT + "/data")))
print("MB", sum(os.path.getsize(f"{OUT}/data/{f}") for f in os.listdir(OUT + "/data")) / 1e6)
# Doubtful signs: not recognised as public, but not clearly reserved either.
PLATE = re.compile(r"kenteken|\b(?=[A-Z0-9-]*\d)[A-Z0-9]{1,3}-[A-Z0-9]{2,3}-[A-Z0-9]{1,3}\b|x{2}-", re.I)
doubt, dgrid = [], collections.defaultdict(list)
for f in feats:
    p = f["properties"]
    signs = p.get("textSigns") or []
    if public(signs) is not None or any(s["type"] == "KEN" or PLATE.search(s.get("text") or "") for s in signs):
        continue
    lon, lat = f["geometry"]["coordinates"]
    road = p.get("roadName") or "onbekende weg"
    close = lambda s: s[2] == road and math.hypot((s[0] - lat) * 111200, (s[1] - lon) * 68000) < 25
    cell = (round(lat * 2000), round(lon * 1200))
    around = [(cell[0] + dy, cell[1] + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
    if any(close(s) for c in around for s in grid.get(c, []) + dgrid.get(c, [])):
        continue
    text = ", ".join(s["text"].strip() for s in signs if (s.get("text") or "").strip())
    dgrid[cell].append([lat, lon, road])
    doubt.append([round(lat, 5), round(lon, 5), road, p.get("townName") or p.get("countyName") or "",
                  text, (p.get("lastSeenOn") or "")[:4], (p.get("imageUrl") or "").rsplit("/", 1)[-1]])
doubt = [s for s in doubt if not is_private(s[0], s[1])]
dump("onzeker", doubt)
print("doubtful", len(doubt), "MB", os.path.getsize(OUT + "/data/onzeker.json") / 1e6)
dump("datum", datetime.date.today().isoformat())
