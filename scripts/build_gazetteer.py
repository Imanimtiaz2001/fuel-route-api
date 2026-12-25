"""Rebuild the offline place data in fuelroute/data/. Only needed to refresh it.

    pip install geonamescache zipcodes
    npm pack us-atlas@3 && tar xzf us-atlas-3*.tgz
    DJANGO_SETTINGS_MODULE=config.settings python scripts/build_gazetteer.py package/nation-10m.json

Sources: GeoNames cities500 (CC BY 4.0), USPS ZIP code centroids from the
``zipcodes`` package (MIT), US outline from us-atlas / US Census Bureau (ISC).
"""

import csv
import gzip
import io
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

import geonamescache
import zipcodes

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fuelroute.services.geo import haversine_miles  # noqa: E402
from fuelroute.services.places import US_STATES, normalise  # noqa: E402

DATA = ROOT / "fuelroute" / "data"
MAX_DISAGREEMENT_MILES = 25
# Places whose ZIP centroid is far from town, so the usual check picks wrongly.
OVERRIDES = {("wendover", "UT"): (40.73715, -114.03751)}


def write_gz(name, header, rows):
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    # mtime=0 keeps the output identical between runs.
    (DATA / name).write_bytes(gzip.compress(text.getvalue().encode(), 9, mtime=0))


def build_places():
    towns, by_zip_city, names = defaultdict(list), defaultdict(list), {}
    zip_rows = []
    cities = geonamescache.GeonamesCache(min_city_population=500).get_cities()
    for c in cities.values():
        if c["countrycode"] == "US" and c["admin1code"] in US_STATES:
            key = normalise(c["name"]), c["admin1code"]
            towns[key].append((c["latitude"], c["longitude"], c["population"]))
            names[key] = c["name"]
    for z in zipcodes.list_all():
        lat, lng = float(z["lat"] or 0), float(z["long"] or 0)
        if z["state"] not in US_STATES or not lat:  # some rows are (0, 0)
            continue
        zip_rows.append((z["zip_code"], z["city"], z["state"], round(lat, 4), round(lng, 4)))
        key = normalise(z["city"]), z["state"]
        by_zip_city[key].append((lat, lng))
        names.setdefault(key, z["city"])

    rows = []
    for key in sorted(names):
        name, state = names[key], key[1]
        if key not in by_zip_city:
            lat, lng, population = max(towns[key], key=lambda t: t[2])
        else:
            # A state can hold two towns of one name. The ZIP centroid says which
            # one mail addresses mean; GeoNames then gives the precise town centre.
            centre = tuple(median(p[i] for p in by_zip_city[key]) for i in (0, 1))
            lat, lng, population = *centre, 0
            if towns[key]:
                town = min(towns[key], key=lambda t: haversine_miles(*centre, *t[:2]))
                if haversine_miles(*centre, *town[:2]) <= MAX_DISAGREEMENT_MILES:
                    lat, lng, population = town
        if key in OVERRIDES:
            lat, lng = OVERRIDES[key]
        rows.append((name, state, round(lat, 5), round(lng, 5), population))
    write_gz("us_places.csv.gz", ("name", "state", "lat", "lng", "population"), rows)
    write_gz("us_zips.csv.gz", ("zip", "city", "state", "lat", "lng"), sorted(zip_rows))
    print(len(rows), "places,", len(zip_rows), "ZIP codes")


def build_outline(topojson_path):
    topo = json.loads(Path(topojson_path).read_text())
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        points = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            points.append((round(x * sx + tx, 4), round(y * sy + ty, 4)))
        arcs.append(points)
    rings = []
    for geometry in topo["objects"]["nation"]["geometries"]:
        polygons = geometry["arcs"]
        for polygon in polygons if geometry["type"] == "MultiPolygon" else [polygons]:
            for ring in polygon:
                points = []
                for index in ring:
                    arc = arcs[index] if index >= 0 else arcs[~index][::-1]
                    points.extend(arc[1:] if points else arc)
                rings.append(points)
    payload = json.dumps(rings, separators=(",", ":")).encode()
    (DATA / "us_outline.json.gz").write_bytes(gzip.compress(payload, 9, mtime=0))
    print(len(rings), "outline rings")


if __name__ == "__main__":
    build_places()
    build_outline(sys.argv[1])
