"""In-memory station index and "which stations are near this route?" lookups."""

import threading
from dataclasses import dataclass

import numpy as np
from django.db.models import Count, Max

from ..models import FuelStation
from .errors import StationsNotLoaded
from .geo import MILES_PER_DEGREE

COARSE_STEP_MILES = 5.0


@dataclass(frozen=True)
class NearbyStation:
    station: FuelStation
    mile: float  # route mile of the closest point
    off_route: float  # straight-line miles from the route
    detour: float = 0.0  # estimated one-way distance from the route


class StationIndex:
    """The cheapest station in every town, as arrays.

    Coordinates are town level, so stations in one town share a location and only
    the cheapest can ever be part of an optimal plan.
    """

    def __init__(self, stations):
        cheapest = {}
        for station in stations:
            here = (station.lat, station.lng)
            if here not in cheapest or station.price < cheapest[here].price:
                cheapest[here] = station
        self.stations = list(cheapest.values())
        self.lat = np.array([s.lat for s in self.stations])
        self.lng = np.array([s.lng for s in self.stations])
        self.vectors = _unit_vectors(self.lat, self.lng)

    def near_point(self, lat, lng):
        """All stations as ``(miles away, station)``, nearest first."""
        miles = _angle_miles(self.vectors @ _unit_vectors(lat, lng))
        return [(float(miles[i]), self.stations[i]) for i in np.argsort(miles)]

    def along(self, route, corridor):
        """Stations within ``corridor`` miles of the route, ordered by route mile."""
        # Coarse pass: compare with a point every few miles along the route.
        marks = np.arange(0, route.miles[-1] + COARSE_STEP_MILES, COARSE_STEP_MILES)
        lat = np.interp(marks, route.miles, route.points[:, 0])
        lng = np.interp(marks, route.miles, route.points[:, 1])
        closest = (self.vectors @ _unit_vectors(lat, lng).T).max(axis=1)
        candidates = np.flatnonzero(_angle_miles(closest) <= corridor + COARSE_STEP_MILES)

        # Fine pass: exact distance to every route segment, on a local flat map.
        y1, x1 = route.points[:-1].T
        y2, x2 = route.points[1:].T
        found = []
        for index in candidates:
            sy = MILES_PER_DEGREE
            sx = sy * np.cos(np.radians(self.lat[index]))
            ax, ay = (x1 - self.lng[index]) * sx, (y1 - self.lat[index]) * sy
            dx, dy = (x2 - x1) * sx, (y2 - y1) * sy
            length2 = np.maximum(dx * dx + dy * dy, 1e-12)
            t = np.clip(-(ax * dx + ay * dy) / length2, 0, 1)
            distance2 = (ax + t * dx) ** 2 + (ay + t * dy) ** 2
            best = int(np.argmin(distance2))
            off_route = float(np.sqrt(distance2[best]))
            if off_route <= corridor:
                span = route.miles[best + 1] - route.miles[best]
                mile = float(route.miles[best] + t[best] * span)
                found.append(NearbyStation(self.stations[index], mile, off_route))
        return sorted(found, key=lambda s: s.mile)


def _unit_vectors(lat, lng):
    lat, lng = np.radians(lat), np.radians(lng)
    return np.stack([np.cos(lat) * np.cos(lng), np.cos(lat) * np.sin(lng), np.sin(lat)], axis=-1)


def _angle_miles(cosine):
    return np.degrees(np.arccos(np.clip(cosine, -1, 1))) * MILES_PER_DEGREE


_lock = threading.Lock()
_current = (None, None)  # (version, index)


def get_index():
    """The shared index, rebuilt only after ``load_fuel_prices`` has run again."""
    global _current
    version = tuple(FuelStation.objects.aggregate(Max("loaded_at"), Count("pk")).values())
    if not version[1]:
        raise StationsNotLoaded("No fuel prices loaded. Run: python manage.py load_fuel_prices")
    if _current[0] != version:
        with _lock:
            if _current[0] != version:
                _current = (version, StationIndex(FuelStation.objects.all()))
    return _current[1]
