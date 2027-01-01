"""Download the newest NDW traffic signs and PDOK postcodes and rebuild data/."""
import collections, concurrent.futures as cf, datetime, http.client, io, json, math, os, re, threading
import time, urllib.error, urllib.request
from PIL import Image, ImageChops, ImageStat
import amsterdam, osm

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

# Only a spot with a licence plate (or a reservation for one person) under the sign is left out.
PLATE = re.compile(
    r"kenteken|gereserveerd|passag\w*\W+t\W?b\W?v|\bVB20\d\d-\d+|x{2}[- ]|"
    r"\b(?=[a-z0-9-]*\d)(?=[a-z0-9-]*[a-z])[a-z0-9]{1,3}-[a-z0-9]{2,4}-[a-z0-9]{1,4}\b|"
    r"\b\d{2}[- ](?:\d{2}|[a-z]{2})[- ][a-z]{2}\b|\b[a-z]{2}-[a-z]{2}-\d{2}\b|"
    r"\b[a-z]{2,3}-\d{2,4}\b|"
    r"\b(?:[a-z]{2}[- ]?\d{3}[- ]?[a-z]|\d[- ]?[a-z]{3}[- ]?\d{2}|\d{2}[- ]?[a-z]{3}[- ]?\d|[a-z]{3}[- ]?\d{2}[- ]?[a-z])\b", re.I)
tidy = lambda text: re.sub(r"\s*-+\s*", "-", text or "")

# A spot for visitors, residents, staff or another fixed group is private too.
GROUP = re.compile(r"bez(?:o|oe|eo|a)?e?k|bewoner|pati[eë]nt|cli[eë]nt|personeel|medewerk|werknemer|nachtdienst|klanten|\bgasten|\bleden\b|huurder|"
                   r"vergunn?ing\s*houder|ontheffing|standplaats(?! ambulante)|\bB\.V\.|tolbrug|ten behoeve van|"
                   r"\bt\.?\s?b\.?\s?v\b(?!\.?\s*(?:gehandicapten|invaliden|minder))", re.I)
for_group = lambda signs: any(GROUP.search(s.get("text") or "") for s in signs)

def reserved_by_text(signs):
    return any(s["type"] == "KEN" or PLATE.search(tidy(s.get("text"))) for s in signs) or for_group(signs)

# The text data often has no plate where the sign picture shows one. NDW draws every plate as the
# same dummy number, which is recognised by comparing with a cut-out of it (kenteken.png).
TEMPLATE = Image.open(OUT + "/scripts/kenteken.png").convert("L")
BARE_HEIGHT = 193

def classify(data):
    """0: bare sign, 1: something under it that is not a plate, 2: a licence plate under it."""
    im = Image.open(io.BytesIO(data)).convert("L")
    if im.height <= BARE_HEIGHT:
        return 0
    w, h = TEMPLATE.size
    for y in range(188, im.height - h + 1):
        for x in range(12, 25):
            if ImageStat.Stat(ImageChops.difference(im.crop((x, y, x + w, y + h)), TEMPLATE)).mean[0] < 15:
                return 2
    return 1

local = threading.local()
def check(image):
    for i in range(4):
        try:
            if not getattr(local, "conn", None):
                local.conn = http.client.HTTPSConnection("wegkenmerken.ndw.nu", timeout=30)
            local.conn.request("GET", "/api/images/" + image, headers=AGENT)
            r = local.conn.getresponse()
            data = r.read()
            if r.status == 404:
                return None
            if r.status == 200:
                return classify(data)
        except Exception:
            local.conn = None
        time.sleep(2 * (i + 1))
    return None

image_id = lambda p: (p.get("imageUrl") or "").rsplit("/", 1)[-1]
blank = lambda signs: any(not (s.get("text") or "").strip() for s in signs)
cache_file = OUT + "/data/kentekens.json"
seen_before = json.load(open(cache_file)) if os.path.exists(cache_file) else {}
# A picture is needed unless every sub-sign already has its text.
wanted = [f["properties"] for f in feats]
wanted = [p for p in wanted if image_id(p) and (not p.get("textSigns") or blank(p["textSigns"]))]
todo = sorted({image_id(p) for p in wanted} - set(seen_before))
print("pictures needed", len(wanted), "to download", len(todo), flush=True)
with cf.ThreadPoolExecutor(12) as ex:
    for n, (image, kind) in enumerate(zip(todo, ex.map(check, todo))):
        if kind is not None:
            seen_before[image] = kind
        if n % 5000 == 4999:
            print("checked", n + 1, flush=True)
missing = sum(1 for p in wanted if image_id(p) not in seen_before)
assert missing < 0.02 * len(wanted), f"could not check {missing} pictures"
# If NDW ever draws plates differently, recognition would silently let reserved spots through.
empty = [seen_before[image_id(p)] for p in wanted if p.get("textSigns") and image_id(p) in seen_before
         and all(s["type"] == "VRIJ" and not (s.get("text") or "").strip() for s in p["textSigns"])]
assert empty.count(2) > 0.8 * len(empty), f"plate recognition looks broken: {empty.count(2)} of {len(empty)}"
dump("kentekens", seen_before)
print("pictures", collections.Counter(seen_before.values()))

spots, grid = [], collections.defaultdict(list)
for f in feats:
    p = f["properties"]
    signs = p.get("textSigns") or []
    kind = seen_before.get(image_id(p))
    if reserved_by_text(signs) or kind == 2:
        continue
    checked = kind is not None or (signs and not blank(signs))
    if not checked and signs:
        continue  # an empty sub-sign in the text and no picture: nearly always a plate
    texts = [(s.get("text") or "").strip() for s in signs]
    note = ", ".join(t for t in texts if t and not t.startswith("[[") and not re.fullmatch(r"\d\s*x", t, re.I))
    if not note and kind == 1:
        note = "zie de afbeelding"
    lon, lat = f["geometry"]["coordinates"]
    road = p.get("roadName") or "onbekende weg"
    seen = (p.get("lastSeenOn") or "")[:4]
    photo = image_id(p) if checked else ""
    cell = (round(lat * 2000), round(lon * 1200))
    near = None
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            for s in grid[(cell[0] + dy, cell[1] + dx)]:
                if s[2] == road and math.hypot((s[0] - lat) * 111200, (s[1] - lon) * 68000) < 25:
                    near = s
    if near:  # several signs marking the same group of bays
        near[4] = near[4] or note
        near[5] = max(near[5], seen)
        near[6] = near[6] or photo
        continue
    s = [round(lat, 5), round(lon, 5), road, p.get("townName") or p.get("countyName") or "", note, seen, photo]
    spots.append(s)
    grid[cell].append(s)
# Spots reported as private on site stay out, whatever the sign data says.
private = json.load(open(OUT + "/scripts/prive.json"))
is_private = lambda lat, lon: any(math.hypot((p["lat"] - lat) * 111200, (p["lon"] - lon) * 68000) < 25 for p in private)
spots = [s for s in spots if not is_private(s[0], s[1])]
# Bare signs right next to a group-only sign mark bays of the same private car park.
groups = [(f["geometry"]["coordinates"], f["properties"].get("roadName") or "onbekende weg")
          for f in feats if for_group(f["properties"].get("textSigns") or [])]
near_group = lambda s: any(road == s[2] and math.hypot((s[0] - c[1]) * 111200, (s[1] - c[0]) * 68000) < 15 for c, road in groups)
spots = [s for s in spots if s[4] not in ("", "zie de afbeelding") or not near_group(s)]
spots = amsterdam.apply(spots, is_private)
previous = OUT + "/data/plekken.json"
addresses = [(float(r["centroide_ll"][6:-1].split()[1]), float(r["centroide_ll"][6:-1].split()[0]),
              r["straatnaam"], r["woonplaatsnaam"]) for r in rows]
spots = osm.apply(spots, addresses, is_private, GROUP,
                  json.load(open(previous)) if os.path.exists(previous) else [])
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
