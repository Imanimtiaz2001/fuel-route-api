import logging
from time import perf_counter

from django.conf import settings
from django.http import JsonResponse
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import TemplateView
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.views import exception_handler as drf_exception_handler

from .serializers import RouteRequestSerializer, trip_json
from .services.errors import TripError
from .services.planner import plan_trip

log = logging.getLogger(__name__)


class RouteView(APIView):
    """GET or POST ``start`` and ``finish``; returns the route and the fuel plan."""

    def get(self, request):
        return self.respond(request, request.query_params.dict())

    def post(self, request):
        # JSON, form fields or query parameters all work; the body wins.
        body = request.data
        if isinstance(body, dict):
            body = request.query_params.dict() | (body.dict() if hasattr(body, "dict") else body)
        return self.respond(request, body)

    def respond(self, request, data):
        started = perf_counter()
        serializer = RouteRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data
        trip = plan_trip(
            params["start"],
            params["finish"],
            params["start_fuel_gallons"],
            params["stop_penalty"],
        )
        query = {"start": params["start"], "finish": params["finish"]}
        if params["start_fuel_gallons"]:
            query["start_fuel_gallons"] = f"{params['start_fuel_gallons']:g}"
        if params["stop_penalty"] is not None:
            query["stop_penalty"] = f"{params['stop_penalty']:g}"
        map_url = request.build_absolute_uri(f"{reverse('map')}?{urlencode(query)}")
        body = trip_json(trip, map_url)
        elapsed = (perf_counter() - started) * 1000
        return Response(body, headers={"Server-Timing": f"total;dur={elapsed:.1f}"})


class MapView(TemplateView):
    """A small page that calls the API and draws the result on a map."""

    template_name = "fuelroute/map.html"


def exception_handler(exc, context):
    """Every error has the same shape: {"error": {"code", "message", "fields"?}}."""
    if isinstance(exc, TripError):
        error = {"code": exc.code, "message": exc.message}
        if exc.field:
            error["fields"] = {exc.field: [exc.message]}
        return Response({"error": error}, status=exc.status)

    response = drf_exception_handler(exc, context)
    if response is None:
        if settings.DEBUG:
            return None  # show Django's debug page
        log.error("Unhandled error", exc_info=exc)
        error = {"code": "server_error", "message": "Something went wrong on the server."}
        return Response({"error": error}, status=500)

    code = getattr(exc, "default_code", "error")
    if isinstance(response.data, dict) and "detail" in response.data:
        error = {"code": code, "message": str(response.data["detail"])}
    else:
        error = {"code": "invalid", "message": "Invalid input.", "fields": response.data}
    response.data = {"error": error}
    return response


def not_found(request, exception=None):
    error = {"code": "not_found", "message": "No such page. The API is at /api/route/."}
    return JsonResponse({"error": error}, status=404)
