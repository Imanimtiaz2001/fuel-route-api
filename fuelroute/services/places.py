"""Turn a typed location into coordinates inside the USA.

"City, ST", ZIP codes and "lat,lng" are resolved from bundled data with no network
call. Only street addresses and landmarks fall back to a free online geocoder.
"""

import csv
import gzip
import hashlib
import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from .errors import LocationNotFound, OutsideUSA, TripError, UpstreamError
from .geo import MILES_PER_DEGREE, haversine_miles
from .http import session

log = logging.getLogger(__name__)
DATA = Path(__file__).resolve().parent.parent / "data"

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip
STATE_CODES = {name.lower(): code for code, name in US_STATES.items()}
FOREIGN = {
    "canada", "mexico", "ontario", "quebec", "british columbia", "alberta", "manitoba",
    "saskatchewan", "nova scotia", "new brunswick", "newfoundland", "yukon",
    "on", "qc", "bc", "ab", "mb", "sk", "ns", "nb", "nl", "yt", "pe", "nt", "nu",
    "united kingdom", "uk", "england", "france", "germany", "india", "pakistan",
}  # fmt: skip
ALIASES = {
    "nyc": "newyork", "newyorkcity": "newyork", "washingtondc": "washington",
    "dc": "washington", "la": "losangeles", "sf": "sanfrancisco", "vegas": "lasvegas",
    "philly": "philadelphia",
}  # fmt: skip

LAT_LNG = re.compile(r"^\(?\s*([+-]?\d+(?:\.\d+)?)\s*[,\s]\s*([+-]?\d+(?:\.\d+)?)\s*\)?$")
ZIP = re.compile(r"^(?:.*[\s,])?(\d{5})(?:-\d{4})?$")
COUNTRY = re.compile(r"[\s,]+(?:usa|us|u\.s\.a?\.?|united states(?: of america)?)$", re.I)
BORDER_TOLERANCE_MILES = 0.3  # the bundled coastline is slightly generalised


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lng: float
    source: str  # "coordinates", "zip", "gazetteer" or "geocoder"
    warning: str = ""
    geocoder_calls: int = 0


def normalise(name):
    """Make spellings comparable: "St. Louis" and "SAINT LOUIS " both give "saintlouis"."""
    name = re.sub(r"[^a-z0-9 ]", " ", name.lower().replace("'", ""))
    for short, long in (("st", "saint"), ("ft", "fort"), ("mt", "mount")):
        name = re.sub(rf"\b{short}\b", long, name)
    return name.replace(" ", "")


def _rows(filename):
    with gzip.open(DATA / filename, "rt", encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


@lru_cache(maxsize=1)
def gazetteer():
    """{(normalised name, state): (name, lat, lng, population)}"""
    return {
        (normalise(r["name"]), r["state"]): (
            r["name"], float(r["lat"]), float(r["lng"]), int(r["population"]),
        )
        for r in _rows("us_places.csv.gz")
    }  # fmt: skip


@lru_cache(maxsize=1)
def _states_by_name():
    states = defaultdict(list)
    for name, state in gazetteer():
        states[name].append(state)
    return states


@lru_cache(maxsize=1)
def _zips():
    return {
        r["zip"]: (r["city"], r["state"], float(r["lat"]), float(r["lng"]))
        for r in _rows("us_zips.csv.gz")
    }


@lru_cache(maxsize=1)
def _outline():
    rings = json.loads(gzip.decompress((DATA / "us_outline.json.gz").read_bytes()))
    starts = np.array([p for ring in rings for p in ring[:-1]])
    ends = np.array([p for ring in rings for p in ring[1:]])
    return starts, ends


def in_usa(lat, lng):
    """Even-odd point-in-polygon test, with a small tolerance at the border."""
    (x1, y1), (x2, y2) = (a.T for a in _outline())
    crosses = (y1 > lat) != (y2 > lat)
    x_at = x1[crosses] + (lat - y1[crosses]) * (x2 - x1)[crosses] / (y2 - y1)[crosses]
    if np.count_nonzero(x_at > lng) % 2:
        return True
    sx, sy = MILES_PER_DEGREE * np.cos(np.radians(lat)), MILES_PER_DEGREE
    ax, ay, dx, dy = (x1 - lng) * sx, (y1 - lat) * sy, (x2 - x1) * sx, (y2 - y1) * sy
    t = np.clip(-(ax * dx + ay * dy) / np.maximum(dx * dx + dy * dy, 1e-12), 0, 1)
    return bool(np.min(np.hypot(ax + t * dx, ay + t * dy)) <= BORDER_TOLERANCE_MILES)


def resolve(text, field):
    """Resolve user input to a :class:`Place` or raise a ``TripError``."""
    query = " ".join(text.split())

    match = LAT_LNG.match(query)
    if match:
        lat, lng = float(match[1]), float(match[2])
        if not in_usa(lat, lng):
            raise OutsideUSA(f"'{query}' is not inside the USA. Use 'lat,lng'.", field)
        return Place(f"{lat:g}, {lng:g}", lat, lng, "coordinates")

    query = COUNTRY.sub("", query).strip(" ,")
    match = ZIP.match(query)
    # "12345" or "City, ST 12345", but not a street address that ends in a ZIP.
    if match and not re.match(r"^\d+\s+\S*[A-Za-z]", query):
        if match[1] in _zips():
            city, state, lat, lng = _zips()[match[1]]
            return Place(f"{city}, {state} {match[1]}", lat, lng, "zip")
        if query == match[0] and query[:5].isdigit():
            raise LocationNotFound(f"'{query}' is not a known US ZIP code.", field)

    name, state = _split_state(query)
    if state is None and "," in query and query.rsplit(",", 1)[1].strip().lower() in FOREIGN:
        raise OutsideUSA(f"'{query}' is outside the USA.", field)
    key = ALIASES.get(normalise(name), normalise(name))
    if state:
        hit = gazetteer().get((key, state))
        if hit:
            return Place(f"{hit[0]}, {state}", hit[1], hit[2], "gazetteer")
        key = normalise(query)  # "Port Washington" is a town, not Port in WA
    elif query.lower() in STATE_CODES and key not in ("newyork", "washington"):
        raise LocationNotFound(f"'{query}' is a state. Add a city, e.g. 'City, ST'.", field)
    if "," not in query and _states_by_name().get(key):
        options = _states_by_name()[key]
        state = max(options, key=lambda s: gazetteer()[key, s][3])
        hit = gazetteer()[key, state]
        warning = ""
        if len(options) > 1:
            warning = (
                f"'{query}' matches places in {len(options)} states. "
                f"Used {hit[0]}, {state}. Add a state to choose another."
            )
        return Place(f"{hit[0]}, {state}", hit[1], hit[2], "gazetteer", warning)

    locality = []
    if not re.match(r"^\d+\s", query):
        locality = _landmark_locality(name, state)
        if not locality:
            raise TripError(
                "For a landmark, include the city and state, such as 'Navy Pier, Chicago, IL'.",
                field,
            )
    return _geocode_online(query, field, locality)


def _landmark_locality(name, state):
    """Find a known city at the end of a landmark query, optionally constrained by state."""
    words = name.replace(",", " ").split()
    for length in range(min(4, len(words) - 1), 0, -1):
        key = normalise(" ".join(words[-length:]))
        states = [state] if state else _states_by_name().get(key, [])
        matches = [gazetteer()[key, code][1:3] for code in states if (key, code) in gazetteer()]
        if matches:
            return matches
    return []


def _split_state(query):
    """Split off a trailing state: "Austin TX" or "Austin, Texas" -> ("Austin", "TX")."""
    if "," in query:
        name, tail = (part.strip() for part in query.rsplit(",", 1))
        code = STATE_CODES.get(tail.lower()) or tail.upper().replace(".", "")
        if name and code in US_STATES:
            return name, code
        return query, None
    words = query.split(" ")
    if len(words) > 1 and words[-1].upper() in US_STATES:
        return " ".join(words[:-1]), words[-1].upper()
    for size in (3, 2, 1):  # "Charleston West Virginia"
        if len(words) > size and (code := STATE_CODES.get(" ".join(words[-size:]).lower())):
            return " ".join(words[:-size]), code
    return query, None


def _geocode_online(query, field, locality):
    cache_key = "geocode:v2:" + hashlib.sha256(query.lower().encode()).hexdigest()
    if hit := cache.get(cache_key):
        return Place(*hit, "geocoder")

    # The Census geocoder is quick and exact for street addresses but knows nothing
    # else, so only ask it when there is a house number.
    providers = [_nominatim]
    if re.match(r"^\d+\s", query):
        providers.insert(0, _census)
    calls, failed = 0, False
    for provider in providers:
        calls += 1
        try:
            hit = provider(query)
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            log.warning("Geocoder %s failed: %s", provider.__name__, exc)
            failed = True
            continue
        if (
            hit
            and locality
            and not any(haversine_miles(lat, lng, hit[1], hit[2]) <= 30 for lat, lng in locality)
        ):
            continue
        if hit:
            cache.set(cache_key, hit, settings.ROUTE_CACHE_SECONDS)
            return Place(*hit, "geocoder", geocoder_calls=calls)
    hint = "Try 'City, ST', a ZIP code or 'lat,lng'."
    if failed:
        raise UpstreamError(f"Could not look up '{query}' right now. {hint}", field)
    raise LocationNotFound(f"Could not find '{query}' in the USA. {hint}", field)


def _census(query):
    params = {"address": query, "benchmark": "Public_AR_Current", "format": "json"}
    response = session.get(settings.CENSUS_URL, params=params, timeout=settings.HTTP_TIMEOUT)
    response.raise_for_status()
    matches = response.json()["result"]["addressMatches"]
    if not matches:
        return None
    point = matches[0]["coordinates"]
    return matches[0]["matchedAddress"], float(point["y"]), float(point["x"])


def _nominatim(query):
    params = {"q": query, "countrycodes": "us", "format": "jsonv2", "limit": 1}
    response = session.get(settings.NOMINATIM_URL, params=params, timeout=settings.HTTP_TIMEOUT)
    response.raise_for_status()
    results = response.json()
    if not results:
        return None
    return results[0]["display_name"], float(results[0]["lat"]), float(results[0]["lon"])
