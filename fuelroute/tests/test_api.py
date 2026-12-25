from io import StringIO
from unittest import mock

import requests
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from fuelroute.models import FuelStation

from .support import encode_polyline, fake_http, recorded, reply

URL = "/api/route/"
NY_LA = {"start": "New York, NY", "finish": "Los Angeles, CA"}


def straight_road(start, finish, miles, snap_meters=5):
    steps = [i / 200 for i in range(201)]
    points = [tuple(a + (b - a) * t for a, b in zip(start, finish, strict=True)) for t in steps]
    return {
        "code": "Ok",
        "routes": [
            {
                "geometry": encode_polyline(points),
                "distance": miles * 1609.344,
                "duration": miles * 60,
            }
        ],
        "waypoints": [{"distance": snap_meters}, {"distance": 5}],
    }


class RouteApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_fuel_prices", stdout=StringIO())

    def setUp(self):
        cache.clear()

    def test_coast_to_coast(self):
        with fake_http(reply(recorded("new_york_los_angeles"))) as http:
            response = self.client.get(URL, NY_LA)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(http.call_count, 1)
        trip = response.json()
        summary, stops = trip["summary"], trip["fuel_stops"]

        self.assertAlmostEqual(summary["distance_miles"], 2794.2, places=1)
        self.assertGreater(summary["estimated_detour_miles"], 0)
        self.assertAlmostEqual(
            summary["total_gallons_bought"], summary["estimated_driving_miles"] / 10, delta=0.01
        )
        self.assertAlmostEqual(
            summary["total_fuel_cost"], round(sum(s["cost"] for s in stops), 2), places=2
        )
        self.assertLess(summary["total_fuel_cost"], summary["cost_at_average_station_price"])
        self.assertLessEqual(
            summary["lowest_cost_ignoring_number_of_stops"], summary["total_fuel_cost"]
        )

        fuel, mile = 0, 0
        for stop in stops:
            detour = stop["estimated_detour_miles"] / 20
            fuel -= (stop["route_mile"] - mile) / 10 + detour
            mile = stop["route_mile"]
            self.assertAlmostEqual(fuel, stop["gallons_on_arrival"], delta=0.1)
            self.assertGreaterEqual(fuel, -0.1)
            fuel += stop["gallons_bought"]
            self.assertLessEqual(fuel, 50.1)
            fuel -= detour
            self.assertAlmostEqual(
                stop["cost"], stop["gallons_bought"] * stop["price_per_gallon"], delta=0.02
            )
            station = FuelStation.objects.get(pk=stop["station_id"])
            self.assertAlmostEqual(float(station.price), stop["price_per_gallon"], places=4)
            self.assertLessEqual(stop["miles_from_route"], 15)
        self.assertAlmostEqual(fuel, (summary["distance_miles"] - mile) / 10, delta=0.1)

        line = trip["route_geometry"]
        self.assertEqual(line["type"], "LineString")
        self.assertAlmostEqual(line["coordinates"][0][0], -74.0056, places=3)
        self.assertAlmostEqual(line["coordinates"][-1][1], 34.0523, places=3)
        self.assertEqual(trip["external_calls"], {"routing": 1, "geocoding": 0})

    def test_repeat_request_makes_no_external_call(self):
        with fake_http(reply(recorded("chicago_dallas"))) as http:
            body = {"start": "Chicago, IL", "finish": "Dallas, TX"}
            first = self.client.get(URL, body).json()
            second = self.client.post(URL, body, content_type="application/json").json()
        self.assertEqual(http.call_count, 1)
        self.assertEqual(second["external_calls"]["routing"], 0)
        self.assertEqual(first["fuel_stops"], second["fuel_stops"])

    def test_full_tank_is_not_charged(self):
        with fake_http(reply(recorded("chicago_dallas"))):
            trip = self.client.get(
                URL, {"start": "Chicago, IL", "finish": "Dallas, TX", "start_fuel_gallons": 50}
            ).json()
        self.assertAlmostEqual(
            trip["summary"]["total_gallons_bought"],
            trip["summary"]["estimated_driving_miles"] / 10 - 50,
            delta=0.01,
        )
        self.assertLessEqual(trip["fuel_stops"][0]["route_mile"], 500)

    def test_short_trip_with_full_tank_buys_nothing(self):
        road = straight_road((30.267, -97.743), (32.783, -96.807), 195)
        with fake_http(reply(road)):
            trip = self.client.get(
                URL, {"start": "Austin, TX", "finish": "Dallas, TX", "start_fuel_gallons": 50}
            ).json()
        self.assertEqual((trip["fuel_stops"], trip["summary"]["total_fuel_cost"]), ([], 0))

    def test_no_penalty_gives_the_lowest_cost(self):
        with fake_http(reply(recorded("new_york_los_angeles"))):
            normal = self.client.get(URL, NY_LA).json()["summary"]
            cheapest = self.client.get(URL, NY_LA | {"stop_penalty": 0}).json()["summary"]
        self.assertEqual(
            cheapest["total_fuel_cost"], normal["lowest_cost_ignoring_number_of_stops"]
        )
        self.assertLess(cheapest["total_fuel_cost"], normal["total_fuel_cost"])
        self.assertGreater(cheapest["fuel_stops"], normal["fuel_stops"])

    def test_distant_listed_station_cannot_supply_empty_departure_tank(self):
        road = straight_road((34.052, -118.244), (33.448, -112.074), 372)
        with fake_http(reply(road)):
            params = {"start": "Los Angeles, CA", "finish": "Phoenix, AZ"}
            response = self.client.get(URL, params)
            prepaid = self.client.get(URL, params | {"start_fuel_gallons": 50})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Enter fuel already in the tank", response.json()["error"]["message"])
        self.assertEqual(prepaid.status_code, 200)
        self.assertEqual(prepaid.json()["fuel_stops"], [])

    def test_second_routing_server_is_used_when_the_first_fails(self):
        for failure in (
            requests.ConnectionError(),
            reply("busy", 503),
            reply({"code": "Ok"}),
            reply([]),
            reply(None),
        ):
            cache.clear()
            with (
                self.subTest(failure=failure),
                self.assertLogs("fuelroute", "WARNING"),
                fake_http(failure, reply(recorded("chicago_dallas"))),
            ):
                trip = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"})
                self.assertEqual(trip.json()["external_calls"]["routing"], 2)

    def test_routing_outage(self):
        with fake_http(requests.Timeout(), requests.Timeout()), self.assertLogs("fuelroute"):
            response = self.client.get(URL, NY_LA)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "routing_unavailable")

    def test_no_road_between_places(self):
        no_route = reply({"code": "NoRoute", "message": "Impossible route"}, 400)
        with fake_http(no_route) as http:
            response = self.client.get(URL, {"start": "Honolulu, HI", "finish": "Reno, NV"})
        self.assertEqual((response.status_code, http.call_count), (422, 1))

    def test_start_far_from_any_road(self):
        road = straight_road((36, -115), (33.4, -112), 300, snap_meters=39_489)
        with fake_http(reply(road)):
            response = self.client.get(URL, {"start": "36,-115", "finish": "Phoenix, AZ"})
        self.assertEqual(response.json()["error"]["code"], "no_route")

    def test_no_station_near_start(self):
        road = straight_road((61.2, -149.9), (64.8, -147.7), 360)
        with fake_http(reply(road)):
            response = self.client.get(URL, {"start": "Anchorage, AK", "finish": "Fairbanks, AK"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "no_fuel_plan")

    def test_invalid_input_never_reaches_the_network(self):
        cases = [
            {},
            {"start": "", "finish": "Miami, FL"},
            {"start": "Miami, FL"},
            {"start": "x" * 201, "finish": "Miami, FL"},
            {"start": "Toronto, ON", "finish": "Miami, FL"},
            {"start": "Miami, FL", "finish": "miami fl"},
            NY_LA | {"start_fuel_gallons": 51},
            NY_LA | {"start_fuel_gallons": -1},
            NY_LA | {"start_fuel_gallons": "nan"},
            NY_LA | {"stop_penalty": "inf"},
        ]
        with fake_http() as http:
            for params in cases:
                with self.subTest(params=params):
                    response = self.client.get(URL, params)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("message", response.json()["error"])
            for body in ("{bad", "[1]", "null", '"text"'):
                response = self.client.post(URL, body, content_type="application/json")
                self.assertEqual(response.status_code, 400, body)
            self.assertEqual(self.client.delete(URL).status_code, 405)
        http.assert_not_called()

    def test_post_accepts_form_fields_query_parameters_and_no_trailing_slash(self):
        fields = {"start": "Chicago, IL", "finish": "Dallas, TX"}
        with fake_http(reply(recorded("chicago_dallas"))):
            form = self.client.post("/api/route", fields)
            mixed = self.client.post(
                f"{URL}?start=Chicago,%20IL", {"finish": "Dallas, TX"}, "application/json"
            )
            empty = self.client.post(f"{URL}?start=Chicago,%20IL&finish=Dallas,%20TX")
            bare = self.client.get("/api/route", fields)
        for response in (form, mixed, empty, bare):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["summary"]["fuel_stops"], 3)

    def test_same_spot_on_the_road_needs_no_fuel(self):
        road = {"code": "Ok", "waypoints": [{"distance": 3}, {"distance": 4}]}
        road["routes"] = [{"geometry": encode_polyline([(41.88, -87.63)] * 2)}]
        road["routes"][0] |= {"distance": 0, "duration": 0}
        with fake_http(reply(road)):
            trip = self.client.get(URL, {"start": "41.88,-87.63", "finish": "41.88001,-87.63"})
        self.assertEqual(trip.status_code, 200)
        self.assertEqual(trip.json()["summary"]["total_fuel_cost"], 0)

    def test_unexpected_failure_is_json_and_logged(self):
        with (
            mock.patch("fuelroute.views.plan_trip", side_effect=RuntimeError("boom")),
            self.assertLogs("fuelroute", "ERROR"),
        ):
            response = self.client.get(URL, NY_LA)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "server_error")
        self.assertEqual(self.client.get("/nope/").json()["error"]["code"], "not_found")

    def test_map_url_opens_the_map_page(self):
        with fake_http(reply(recorded("chicago_dallas"))):
            trip = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}).json()
        self.assertTrue(trip["map_url"].endswith("/?start=Chicago%2C+IL&finish=Dallas%2C+TX"))
        page = self.client.get(trip["map_url"])
        self.assertContains(page, 'const API = "/api/route/"')
        self.assertEqual(page.headers["Referrer-Policy"], "strict-origin-when-cross-origin")

    @override_settings(VEHICLE_RANGE_MILES=250.0)
    def test_shorter_range_is_respected(self):
        with fake_http(reply(recorded("chicago_dallas"))):
            trip = self.client.get(URL, {"start": "Chicago, IL", "finish": "Dallas, TX"}).json()
        miles = [s["route_mile"] for s in trip["fuel_stops"]] + [967.2]
        self.assertTrue(all(b - a <= 250.1 for a, b in zip(miles, miles[1:], strict=False)))


class SparseStationTests(TestCase):
    """A 700-mile road with one station at the start and two off the route half way."""

    def setUp(self):
        cache.clear()
        now = timezone.now()
        for pk, price, lat in ((1, "3.50", 40.0), (2, "3.00", 40.17), (3, "2.97", 40.35)):
            FuelStation.objects.create(
                opis_id=pk, name=f"S{pk}", address="-", city="-", state="NE", price=price,
                lat=lat, lng=-100.0 if pk == 1 else -93.4, loaded_at=now,
            )  # fmt: skip

    def plan(self, **params):
        road = straight_road((40.0, -100.0), (40.0, -86.8), 700)
        with fake_http(reply(road)):
            return self.client.get(URL, {"start": "40,-100", "finish": "40,-86.8"} | params)

    def test_corridor_widens_and_nearer_station_wins_over_slightly_cheaper(self):
        trip = self.plan().json()
        self.assertEqual([s["station_id"] for s in trip["fuel_stops"]], [1, 2])
        self.assertEqual(trip["assumptions"]["station_search_miles"], 25)
        self.assertTrue(any("up to 25 miles away" in note for note in trip["warnings"]))

    def test_gap_longer_than_one_tank_is_explained(self):
        FuelStation.objects.filter(pk__gt=1).delete()
        response = self.plan()
        self.assertEqual(response.status_code, 422)
        self.assertIn("further than the vehicle can go", response.json()["error"]["message"])


class EmptyDatabaseTests(TestCase):
    def test_clear_message_when_prices_are_not_loaded(self):
        response = self.client.get(URL, NY_LA)
        self.assertEqual(response.status_code, 503)
        self.assertIn("load_fuel_prices", response.json()["error"]["message"])
