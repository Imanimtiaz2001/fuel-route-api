import math

from django.conf import settings
from rest_framework import serializers


def finite(value):
    if not math.isfinite(value):
        raise serializers.ValidationError("Must be a finite number.")


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200)
    finish = serializers.CharField(max_length=200)
    start_fuel_gallons = serializers.FloatField(default=0.0, min_value=0, validators=[finite])
    stop_penalty = serializers.FloatField(
        default=None, allow_null=True, min_value=0, max_value=1000, validators=[finite]
    )

    def validate_start_fuel_gallons(self, value):
        tank = settings.VEHICLE_RANGE_MILES / settings.VEHICLE_MPG
        if value > tank:
            raise serializers.ValidationError(f"The tank holds {tank:g} gallons.")
        return value


def place_json(place):
    return {"name": place.label, "lat": place.lat, "lng": place.lng, "resolved_by": place.source}


def stop_json(number, stop):
    station = stop.station
    return {
        "stop": number,
        "station_id": station.pk,
        "name": station.name,
        "address": station.address,
        "city": station.city,
        "state": station.state,
        "lat": station.lat,
        "lng": station.lng,
        "route_mile": round(stop.mile, 1),
        "miles_from_route": round(stop.off_route, 1),
        "estimated_detour_miles": round(stop.detour_miles, 2),
        "price_per_gallon": round(float(station.price), 4),
        "gallons_on_arrival": round(stop.arrival_gallons, 2),
        "gallons_bought": round(stop.gallons, 2),
        "cost": float(stop.cost),
    }


def trip_json(trip, map_url):
    gallons, cost = trip.total_gallons, float(trip.total_cost)
    summary = {
        "distance_miles": round(trip.route.distance, 1),
        "estimated_detour_miles": round(trip.detour_miles, 2),
        "estimated_driving_miles": round(trip.route.distance + trip.detour_miles, 2),
        "driving_hours": round(trip.route.duration, 1),
        "fuel_stops": len(trip.stops),
        "total_gallons_bought": round(gallons, 2),
        "total_fuel_cost": cost,
        "average_price_paid": round(cost / gallons, 4) if gallons else None,
        "cost_at_average_station_price": (
            round(gallons * trip.average_price, 2) if gallons else 0.0
        ),
        "lowest_cost_ignoring_number_of_stops": float(trip.lowest_cost),
    }
    return {
        "start": place_json(trip.start),
        "finish": place_json(trip.finish),
        "summary": summary,
        "fuel_stops": [stop_json(n, stop) for n, stop in enumerate(trip.stops, start=1)],
        "map_url": map_url,
        "warnings": trip.warnings,
        "assumptions": {
            "max_range_miles": settings.VEHICLE_RANGE_MILES,
            "miles_per_gallon": settings.VEHICLE_MPG,
            "currency": "USD",
            "station_search_miles": trip.corridor,
        },
        "external_calls": {"routing": trip.routing_calls, "geocoding": trip.geocoding_calls},
        # GeoJSON, so longitude comes first. Last because it is long.
        "route_geometry": {
            "type": "LineString",
            "coordinates": [
                [round(lng, 5), round(lat, 5)] for lat, lng in trip.route.points.tolist()
            ],
        },
    }
