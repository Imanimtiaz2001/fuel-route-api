import csv
import tempfile
from io import StringIO
from pathlib import Path

import numpy as np
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from fuelroute.models import FuelStation
from fuelroute.services.geo import (
    cumulative_miles,
    decode_polyline,
    haversine_miles,
    simplify,
)
from fuelroute.services.routing import Route
from fuelroute.services.stations import StationIndex, get_index

HEADER = [
    "OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Rack ID", "Retail Price",
]  # fmt: skip


class LoadCommandTests(TestCase):
    def load(self, *rows, header=HEADER):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prices.csv"
            with path.open("w", newline="") as handle:
                csv.writer(handle).writerows([header, *rows])
            out = StringIO()
            call_command("load_fuel_prices", path, stdout=out)
            return out.getvalue()

    def test_bundled_file_locates_every_us_station(self):
        out = StringIO()
        call_command("load_fuel_prices", stdout=out)
        self.assertEqual(FuelStation.objects.count(), 6626)
        self.assertIn("620 rows outside the USA, 0 with an unknown town, 0 with", out.getvalue())

    def test_keeps_lowest_price_and_skips_bad_rows(self):
        out = self.load(
            [1, "A ", "I-80", "Omaha   ", "NE", 1, "3.50"],
            [1, "A", "I-80", "Omaha", "NE", 1, "3.10"],
            [2, "B", "HWY 1", "Calgary", "AB", 1, "1.50"],
            [3, "C", "I-80", "Omaha", "NE", 1, "free"],
            [4, "D", "I-80", "Omaha", "NE", 1, "-3"],
            [5, "E", "I-80", "Nosuchtown", "NE", 1, "3.10"],
        )
        station = FuelStation.objects.get()
        self.assertEqual((station.name, station.city, float(station.price)), ("A", "Omaha", 3.1))
        self.assertIn("1 rows outside the USA, 1 with an unknown town, 2 with", out)

    def test_bad_file_leaves_existing_data_alone(self):
        self.load([1, "A", "I-80", "Omaha", "NE", 1, "3.50"])
        with self.assertRaises(CommandError):
            self.load([2, "B", "HWY 1", "Calgary", "AB", 1, "1.50"])
        with self.assertRaises(CommandError):
            self.load(["x"], header=["wrong"])
        self.assertEqual(FuelStation.objects.count(), 1)

    def test_index_refreshes_after_new_prices(self):
        self.load([1, "A", "I-80", "Omaha", "NE", 1, "3.50"])
        self.assertEqual(float(get_index().stations[0].price), 3.5)
        self.load([1, "A", "I-80", "Omaha", "NE", 1, "2.50"])
        self.assertEqual(float(get_index().stations[0].price), 2.5)


class GeometryTests(SimpleTestCase):
    def test_polyline_example_from_the_format_specification(self):
        points = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        np.testing.assert_allclose(points, [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)])
        with self.assertRaises(ValueError):
            decode_polyline("_p~iF~ps|")

    def test_simplify_stays_within_tolerance(self):
        x = np.linspace(0, 6, 3000)
        points = np.stack([40 + 0.3 * np.sin(x), -100 + x], axis=1)
        keep = simplify(points, 0.1)
        self.assertLess(len(keep), 200)
        rebuilt = np.interp(points[:, 1], points[keep, 1], points[keep, 0])
        self.assertLess(np.abs(rebuilt - points[:, 0]).max() * 69.1, 0.15)

    def test_corridor_agrees_with_direct_distances(self):
        rng = np.random.default_rng(3)
        points = np.stack([np.linspace(35, 42, 1500), np.linspace(-110, -90, 1500)], axis=1)
        miles = cumulative_miles(points)
        route = Route(points, miles, miles[-1], 1)
        stations = [
            FuelStation(opis_id=i, price=3, lat=lat, lng=lng)
            for i, (lat, lng) in enumerate(rng.uniform((33, -112), (44, -88), (800, 2)))
        ]
        found = {s.station.pk: s for s in StationIndex(stations).along(route, 25)}
        self.assertGreater(len(found), 20)
        for station in stations:
            away = [haversine_miles(station.lat, station.lng, *p) for p in points]
            nearest = int(np.argmin(away))
            if station.pk in found:
                self.assertAlmostEqual(found[station.pk].off_route, away[nearest], delta=0.3)
                self.assertAlmostEqual(found[station.pk].mile, miles[nearest], delta=1.5)
            else:
                self.assertGreater(away[nearest], 24.7)
