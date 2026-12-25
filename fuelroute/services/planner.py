"""Ties it together: two typed locations in, a costed fuel plan out."""

from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings

from . import places
from .errors import NoFuelPlan, TripError
from .optimizer import NoFeasiblePlan, plan_purchases
from .routing import get_route
from .stations import NearbyStation, get_index

CENT = Decimal("0.01")


@dataclass(frozen=True)
class FuelStop:
    station: object
    mile: float
    off_route: float
    detour_miles: float
    arrival_gallons: float
    gallons: float
    cost: Decimal


@dataclass
class Trip:
    start: places.Place
    finish: places.Place
    route: object
    stops: list
    corridor: float
    average_price: float | None  # over every station that was considered
    lowest_cost: Decimal  # with no limit on the number of stops
    routing_calls: int
    geocoding_calls: int
    warnings: list = field(default_factory=list)

    @property
    def total_cost(self):
        return _total(self.stops)

    @property
    def detour_miles(self):
        return sum(stop.detour_miles for stop in self.stops)

    @property
    def total_gallons(self):
        return sum(stop.gallons for stop in self.stops)


def plan_trip(start_text, finish_text, start_fuel_gallons=0.0, stop_penalty=None):
    if stop_penalty is None:
        stop_penalty = settings.STOP_PENALTY_USD
    index = get_index()
    start = places.resolve(start_text, "start")
    finish = places.resolve(finish_text, "finish")
    if (start.lat, start.lng) == (finish.lat, finish.lng):
        raise TripError("Start and finish are the same place.", "finish")
    route, routing_calls = get_route(start, finish)

    warnings = [place.warning for place in (start, finish) if place.warning]
    stations, purchases, corridor = _plan_fuel(
        index, start, route, start_fuel_gallons, stop_penalty, warnings
    )
    stops = _to_stops(stations, purchases)
    lowest_cost = _total(stops)
    if stop_penalty and stops:
        unlimited = _optimise(stations, route, start_fuel_gallons, 0.0)
        lowest_cost = min(lowest_cost, _total(_to_stops(stations, unlimited)))

    prices = [float(s.station.price) for s in stations]
    return Trip(
        start=start,
        finish=finish,
        route=route,
        stops=stops,
        corridor=corridor,
        average_price=sum(prices) / len(prices) if prices else None,
        lowest_cost=lowest_cost,
        routing_calls=routing_calls,
        geocoding_calls=start.geocoder_calls + finish.geocoder_calls,
        warnings=warnings,
    )


def _total(stops):
    return sum((stop.cost for stop in stops), Decimal("0.00"))


def _to_stops(stations, purchases):
    mpg = settings.VEHICLE_MPG
    stops = []
    for purchase in purchases:
        nearby = stations[purchase.index]
        gallons = purchase.bought / mpg
        stops.append(
            FuelStop(
                station=nearby.station,
                mile=nearby.mile,
                off_route=nearby.off_route,
                detour_miles=nearby.detour * 2,
                arrival_gallons=purchase.arrival_fuel / mpg,
                gallons=gallons,
                cost=(Decimal(str(round(gallons, 10))) * nearby.station.price).quantize(
                    CENT, ROUND_HALF_UP
                ),
            )
        )
    return stops


def _optimise(stations, route, start_fuel_gallons, stop_penalty):
    mpg = settings.VEHICLE_MPG
    per_mile = [float(s.station.price) / mpg for s in stations]
    return plan_purchases(
        [(s.mile, price, 0.0, s.detour) for s, price in zip(stations, per_mile, strict=True)],
        route.distance,
        settings.VEHICLE_RANGE_MILES,
        start_fuel_gallons * mpg,
        stop_penalty,
    )


def _plan_fuel(index, start, route, start_fuel_gallons, stop_penalty, warnings):
    start_miles = start_fuel_gallons * settings.VEHICLE_MPG
    if start_miles >= route.distance:
        return [], [], settings.CORRIDOR_MILES[0]
    departure = []
    if start_miles == 0:
        departure = [
            NearbyStation(station, 0.0, distance)
            for distance, station in index.near_point(start.lat, start.lng)
            if distance <= settings.DEPARTURE_RADIUS_MILES
        ]
        if not departure:
            raise NoFuelPlan(
                f"The price list has no station near {start.label}. "
                "Enter fuel already in the tank or start at a listed station."
            )
    at_start = {s.station.pk for s in departure}

    for corridor in settings.CORRIDOR_MILES:
        stations = departure + [
            replace(s, detour=s.off_route)
            for s in index.along(route, corridor)
            if s.station.pk not in at_start
        ]
        try:
            purchases = _optimise(stations, route, start_fuel_gallons, stop_penalty)
        except NoFeasiblePlan as exc:
            error = exc
            continue

        if departure and purchases and purchases[0].index < len(departure):
            warnings.append(
                "This estimate starts at the first listed station shown near the origin. "
                "Reach that station before starting with an empty tank."
            )
        if corridor > settings.CORRIDOR_MILES[0]:
            warnings.append(
                f"Few stations on this route, so stops up to {corridor} miles away were allowed."
            )
        return stations, purchases, corridor
    raise NoFuelPlan(str(error))
