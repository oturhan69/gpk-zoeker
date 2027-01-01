"""Check the spots against the parking bays that the city of Amsterdam registers.

In Amsterdam the national sign data often lacks the licence plate under a sign. The city knows per bay
whether it is general (E6a) or reserved for one licence plate (E6b).
"""
import json, math, time, urllib.request

URL = "https://api.data.amsterdam.nl/v1/parkeervakken/parkeervakken/?eType=%s&_pageSize=1000"
HEADERS = {"User-Agent": "parking-lookup/1.0", "Accept-Crs": "EPSG:4326"}

def fetch(url):
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=120) as r:
                return json.load(r)
        except Exception:
            if i == 4:
                raise
            time.sleep(5 * (i + 1))

def bays(kind):
    url, out = URL % kind, []
    while url:
        page = fetch(url)
        for v in page["_embedded"]["parkeervakken"]:
            ring = v["geometry"]["coordinates"][0]
            lon = sum(p[0] for p in ring) / len(ring)
            lat = sum(p[1] for p in ring) / len(ring)
            out.append((lat, lon, v.get("straatnaam") or "onbekende weg"))
        url = page["_links"].get("next", {}).get("href")
    return out

metres = lambda a, b: math.hypot((a[0] - b[0]) * 111200, (a[1] - b[1]) * 68000)
within = lambda spot, others, m: any(abs(spot[0] - o[0]) < 0.001 and metres(spot, o) < m for o in others)

def apply(spots, is_private):
    general, reserved = bays("E6a"), bays("E6b")
    # Never continue on a partial answer: that would let reserved spots back in.
    assert len(general) > 1000 and len(reserved) > 5000, (len(general), len(reserved))
    kept = [s for s in spots
            if len(s) < 8 and (within(s, general, 15) or not within(s, reserved, 10))]
    removed = len([s for s in spots if len(s) < 8]) - len(kept)
    added = []
    for lat, lon, road in general:
        at = (lat, lon)
        if within(at, kept, 30) or is_private(lat, lon) or any(a[2] == road and metres(a, at) < 25 for a in added):
            continue
        added.append([round(lat, 5), round(lon, 5), road, "Amsterdam", "", "", "", "ams"])
    print("amsterdam: removed", removed, "reserved, added", len(added), "general")
    return kept + added
