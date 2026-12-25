"""Errors the API turns into clean JSON responses."""


class TripError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message, field=None):
        super().__init__(message)
        self.message = message
        self.field = field


class LocationNotFound(TripError):
    code = "location_not_found"


class OutsideUSA(TripError):
    code = "outside_usa"


class NoRoute(TripError):
    status = 422
    code = "no_route"


class NoFuelPlan(TripError):
    status = 422
    code = "no_fuel_plan"


class UpstreamError(TripError):
    status = 502
    code = "routing_unavailable"


class StationsNotLoaded(TripError):
    status = 503
    code = "stations_not_loaded"
