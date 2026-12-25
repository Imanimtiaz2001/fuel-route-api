"""Plan a real trip against the live routing service and time it."""

from time import perf_counter

from django.core.management.base import BaseCommand, CommandError

from fuelroute.services.errors import TripError
from fuelroute.services.planner import plan_trip


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("start", nargs="?", default="New York, NY")
        parser.add_argument("finish", nargs="?", default="Los Angeles, CA")

    def handle(self, *args, start, finish, **options):
        for label in ("First request", "Same trip again"):
            began = perf_counter()
            try:
                trip = plan_trip(start, finish)
            except TripError as exc:
                raise CommandError(exc.message) from exc
            elapsed = (perf_counter() - began) * 1000
            self.stdout.write(
                f"{label}: {elapsed:.0f} ms, {trip.routing_calls} routing call(s), "
                f"{trip.geocoding_calls} geocoding call(s)"
            )
        self.stdout.write(
            f"{trip.route.distance:.0f} miles, {len(trip.stops)} stops, ${trip.total_cost}"
        )
        for stop in trip.stops:
            self.stdout.write(
                f"  mile {stop.mile:>6.0f}  {stop.gallons:5.1f} gal at "
                f"${stop.station.price:.3f} = ${stop.cost}  {stop.station}"
            )
