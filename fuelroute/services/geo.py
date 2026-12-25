"""Small geometry helpers. Coordinates are degrees, distances are miles."""

import math

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344
MILES_PER_DEGREE = math.radians(1) * EARTH_RADIUS_MILES


def haversine_miles(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def decode_polyline(encoded, precision=5):
    """Decode a Google/OSRM polyline into an (n, 2) array of lat, lng."""
    values, current, shift = [], 0, 0
    for char in encoded.encode("ascii"):
        chunk = char - 63
        current |= (chunk & 0x1F) << shift
        shift += 5
        if chunk < 0x20:
            values.append(~(current >> 1) if current & 1 else current >> 1)
            current = shift = 0
    if shift or len(values) % 2:
        raise ValueError("Truncated polyline")
    return np.cumsum(np.array(values, dtype=float).reshape(-1, 2), axis=0) / 10**precision


def cumulative_miles(points):
    """Distance travelled at each vertex of an (n, 2) lat/lng array."""
    lat, lng = np.radians(points).T
    a = (
        np.sin(np.diff(lat) / 2) ** 2
        + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(np.diff(lng) / 2) ** 2
    )
    steps = 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
    return np.concatenate([[0.0], np.cumsum(steps)])


def simplify(points, tolerance_miles):
    """Douglas-Peucker. Returns the indices of the vertices to keep."""
    y = points[:, 0] * MILES_PER_DEGREE
    x = points[:, 1] * MILES_PER_DEGREE * np.cos(np.radians(points[:, 0]))
    keep = np.zeros(len(points), dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        px, py = x[a + 1 : b] - x[a], y[a + 1 : b] - y[a]
        dx, dy = x[b] - x[a], y[b] - y[a]
        length2 = dx * dx + dy * dy
        t = np.clip((px * dx + py * dy) / length2, 0, 1) if length2 else 0.0
        d2 = (px - t * dx) ** 2 + (py - t * dy) ** 2
        worst = int(np.argmax(d2))
        if d2[worst] > tolerance_miles**2:
            middle = a + 1 + worst
            keep[middle] = True
            stack += [(a, middle), (middle, b)]
    return np.flatnonzero(keep)
