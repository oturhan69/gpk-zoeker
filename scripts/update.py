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

# The text data often misses a licence plate that the sign picture does show. A picture of the
# bare sign is 193 pixels high; one with a plate under it is higher. Heights are cached by picture id.
BARE = 193
image_id = lambda p: (p.get("imageUrl") or "").rsplit("/", 1)[-1]

def jpeg_height(image):
    url = "https://wegkenmerken.ndw.nu/api/images/" + image
    for i in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=30) as r:
                head = r.read(1024)
            at = head.index(b"\xff\xc0")
            return int.from_bytes(head[at + 5:at + 7], "big")
        except Exception:
            time.sleep(2 * (i + 1))
    return None

cache_file = OUT + "/data/borden.json"
heights = json.load(open(cache_file)) if os.path.exists(cache_file) else {}
bare_signs = [f["properties"] for f in feats if not f["properties"].get("textSigns")]
wanted = sorted({image_id(p) for p in bare_signs} - set(heights) - {""})
with cf.ThreadPoolExecutor(8) as ex:
    for image, h in zip(wanted, ex.map(jpeg_height, wanted)):
        if h:
            heights[image] = h
missing = sum(1 for p in bare_signs if image_id(p) and image_id(p) not in heights)
assert missing < 0.02 * len(bare_signs), f"could not check {missing} sign pictures"
dump("borden", heights)
print("bare-text signs", len(bare_signs), "heights", collections.Counter(heights.values()).most_common(8))

def unchecked_or_plate(p):
    return not p.get("textSigns") and heights.get(image_id(p)) != BARE

plates = collections.defaultdict(list)  # where a picture shows something under the sign
for f in feats:
    p = f["properties"]
    if not p.get("textSigns") and heights.get(image_id(p), BARE) > BARE:
        lon, lat = f["geometry"]["coordinates"]
        plates[(round(lat * 2000), round(lon * 1200))].append((lat, lon))

def beside_plate(s):
    c = (round(s[0] * 2000), round(s[1] * 1200))
    return any(math.hypot((a - s[0]) * 111200, (b - s[1]) * 68000) < 5
               for dy in (-1, 0, 1) for dx in (-1, 0, 1) for a, b in plates.get((c[0] + dy, c[1] + dx), []))

spots, grid = [], collections.defaultdict(list)
for f in feats:
    p = f["properties"]
    note = public(p.get("textSigns") or [])
    if note is None or unchecked_or_plate(p):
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
spots = [s for s in spots if not is_private(s[0], s[1]) and (s[4] or not beside_plate(s))]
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
dump("datum", datetime.date.today().isoformat())
