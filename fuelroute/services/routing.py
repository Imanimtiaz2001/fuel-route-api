"""Driving route from OSRM (free, no API key). One HTTP call per new route."""

import logging
from dataclasses import dataclass
from math import isfinite
from threading import Lock

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from .errors import NoRoute, UpstreamError
from .geo import METERS_PER_MILE, cumulative_miles, decode_polyline, simplify
from .http import session

log = logging.getLogger(__name__)

SIMPLIFY_TOLERANCE_MILES = 0.05
MAX_SNAP_MILES = 10
_ROUTE_LOCKS = tuple(Lock() for _ in range(128))


@dataclass(frozen=True)
class Route:
    points: np.ndarray  # (n, 2) lat, lng
    miles: np.ndarray  # route mile at each point
    distance: float  # miles
    duration: float  # hours


def get_route(start, finish):
    """Return ``(route, number_of_http_calls)``; the count is 0 on a cache hit."""
    key = f"route:{start.lat:.6f},{start.lng:.6f};{finish.lat:.6f},{finish.lng:.6f}"
    if route := cache.get(key):
        return route, 0

    # Collapse simultaneous misses for the same route within this process.
    with _ROUTE_LOCKS[hash(key) % len(_ROUTE_LOCKS)]:
        if route := cache.get(key):
            return route, 0
        route, calls = _fetch_route(start, finish)
        cache.set(key, route, settings.ROUTE_CACHE_SECONDS)
        return route, calls


def _fetch_route(start, finish):
    coordinates = f"{start.lng:.6f},{start.lat:.6f};{finish.lng:.6f},{finish.lat:.6f}"
    params = {
        "overview": "full",
        "geometries": "polyline",
        "steps": "false",
        "generate_hints": "false",
    }
    # The second server is only contacted when the first one fails.
    for calls, base in enumerate(settings.OSRM_URLS, start=1):
        try:
            response = session.get(
                f"{base}/route/v1/driving/{coordinates}",
                params=params,
                timeout=settings.HTTP_TIMEOUT,
            )
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("Expected a routing response object")
            if body.get("code") in ("NoRoute", "NoSegment"):
                raise NoRoute(f"There is no driving route from {start.label} to {finish.label}.")
            response.raise_for_status()
            route = _parse(body, start, finish)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            log.warning("Routing server %s failed: %s", base, exc)
            continue
        return route, calls
    raise UpstreamError("The routing service is not responding. Please try again shortly.")


def _parse(body, start, finish):
    for place, waypoint in zip((start, finish), body["waypoints"], strict=True):
        # OSRM snaps to the nearest road, however far away that is.
        snap = waypoint["distance"] / METERS_PER_MILE
        if not isfinite(snap) or snap < 0:
            raise ValueError("Invalid waypoint distance")
        if snap > MAX_SNAP_MILES:
            raise NoRoute(f"There is no road near {place.label}.")

    best = body["routes"][0]
    distance = best["distance"] / METERS_PER_MILE
    duration = best["duration"] / 3600
    if not all(isfinite(value) and value >= 0 for value in (distance, duration)):
        raise ValueError("Invalid route distance or duration")
    geometry = best["geometry"]
    if not isinstance(geometry, str):
        raise ValueError("Invalid route geometry")
    points = decode_polyline(geometry)
    if points.size and (not np.isfinite(points).all() or (np.abs(points) > [90, 180]).any()):
        raise ValueError("Route geometry contains invalid coordinates")
    if len(points) < 2:
        points = np.array([[start.lat, start.lng], [finish.lat, finish.lng]])
    miles = cumulative_miles(points)
    if miles[-1] > 0:
        miles *= distance / miles[-1]  # make the markers agree with OSRM's distance
    keep = simplify(points, SIMPLIFY_TOLERANCE_MILES)
    return Route(points[keep], miles[keep], distance, duration)
