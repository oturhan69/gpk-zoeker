"""Add public places with disabled bays from OpenStreetMap that the sign data does not have.

Only places explicitly tagged as public. Volunteer data, so the app labels them as not checked.
"""
import collections, json, math, time, urllib.parse, urllib.request

QUERY = """[out:json][timeout:240];area["ISO3166-1"="NL"]["admin_level"="2"]->.n;
(nwr["amenity"="parking_space"]["parking_space"="disabled"]["access"~"^(yes|public)$"](area.n);
 nwr["amenity"="parking"]["capacity:disabled"]["access"~"^(yes|public)$"](area.n););out center tags;"""
cell = lambda lat, lon: (int(lat * 500), int(lon * 300))
metres = lambda a, b: math.hypot((a[0] - b[0]) * 111200, (a[1] - b[1]) * 68000)

class Grid:
    def __init__(self, items=()):
        self.cells = collections.defaultdict(list)
        for i in items:
            self.add(i)

    def add(self, item):
        self.cells[cell(item[0], item[1])].append(item)

    def around(self, at):
        a, b = cell(at[0], at[1])
        return [i for x in (-1, 0, 1) for y in (-1, 0, 1) for i in self.cells.get((a + x, b + y), ())]

def fetch():
    data = urllib.parse.urlencode({"data": QUERY}).encode()
    for i in range(4):
        try:
            request = urllib.request.Request("https://overpass-api.de/api/interpreter", data=data,
                                             headers={"User-Agent": "parking-lookup/1.0"})
            with urllib.request.urlopen(request, timeout=300) as r:
                answer = json.load(r)
            assert "remark" not in answer and len(answer["elements"]) > 200, "partial answer"
            return answer["elements"]
        except Exception as e:
            print("openstreetmap attempt failed:", e)
            time.sleep(30 * (i + 1))
    return None

def apply(spots, addresses, is_private, excluded, previous):
    """addresses: (lat, lon, street, town); excluded: regex for group-only names."""
    elements = fetch()
    if elements is None:  # keep what was there; this source is an extra, not worth failing the update
        old = [s for s in previous if len(s) > 7 and s[7].startswith("osm")]
        print("openstreetmap: unavailable, kept", len(old))
        return spots + old
    known, streets = Grid(spots), Grid(addresses)
    added = []
    # Single bays first: they are more precise than the middle of a car park.
    for e in sorted(elements, key=lambda e: e["tags"].get("amenity") != "parking_space"):
        tags = e["tags"]
        lat, lon = (e.get("lat"), e.get("lon")) if "lat" in e else (e["center"]["lat"], e["center"]["lon"])
        at = (lat, lon)
        words = " ".join(tags.get(k, "") for k in ("name", "operator", "description"))
        if tags.get("capacity:disabled") in ("no", "0") or excluded.search(words) or is_private(lat, lon):
            continue
        if any(metres(at, s) < 50 for s in known.around(at)):
            continue
        near = min(streets.around(at), key=lambda a: metres(at, a), default=None)
        spot = [round(lat, 5), round(lon, 5), tags.get("name") or (near[2] if near else "onbekende weg"),
                near[3] if near else "", "", "", "", "osmv" if tags.get("amenity") == "parking_space" else "osm"]
        added.append(spot)
        known.add(spot)
    print("openstreetmap: added", len(added))
    return spots + added
