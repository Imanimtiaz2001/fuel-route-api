import requests
from django.core.cache import cache
from django.test import SimpleTestCase

from fuelroute.services.errors import LocationNotFound, OutsideUSA, TripError, UpstreamError
from fuelroute.services.places import in_usa, resolve

from .support import fake_http, reply


class OfflineLookupTests(SimpleTestCase):
    def test_common_ways_to_write_a_place(self):
        cases = {
            "New York, NY": "New York, NY",
            "nyc": "New York, NY",
            "  st louis   mo ": "St. Louis, MO",
            "Saint Louis, Missouri, USA": "St. Louis, MO",
            "Charleston West Virginia": "Charleston, WV",
            "Washington DC": "Washington, DC",
            "Ontario, CA": "Ontario, CA",
            "Port Washington": "Port Washington, NY",
            "60601": "Chicago, IL 60601",
            "Boise, ID 83702-1234": "Boise, ID 83702",
            "40.7128, -74.0060": "40.7128, -74.006",
        }
        with fake_http() as http:
            for text, label in cases.items():
                with self.subTest(text=text):
                    self.assertEqual(resolve(text, "start").label, label)
        http.assert_not_called()

    def test_ambiguous_name_uses_largest_place_and_says_so(self):
        place = resolve("Portland", "start")
        self.assertEqual(place.label, "Portland, OR")
        self.assertIn("Add a state", place.warning)

    def test_foreign_places_are_rejected(self):
        for text in ("Toronto, ON", "Montreal, Canada", "51.5,-0.12", "43.6532 -79.3832"):
            with self.subTest(text=text), self.assertRaises(OutsideUSA):
                resolve(text, "start")

    def test_state_or_unknown_zip_is_rejected(self):
        for text in ("Texas", "99999"):
            with self.subTest(text=text), self.assertRaises(LocationNotFound):
                resolve(text, "start")

    def test_border_cities(self):
        for inside in (
            (42.329, -83.04),
            (31.75, -106.487),
            (24.5465, -81.7975),
            (21.277, -157.827),
        ):
            self.assertTrue(in_usa(*inside), inside)
        for outside in ((42.3149, -83.0364), (31.73, -106.48), (32.525, -117.02), (43.09, -79.085)):
            self.assertFalse(in_usa(*outside), outside)


class OnlineLookupTests(SimpleTestCase):
    ADDRESS = "1600 Pennsylvania Ave NW, Washington, DC"
    CENSUS_HIT = {
        "result": {
            "addressMatches": [
                {
                    "matchedAddress": "1600 PENNSYLVANIA AVE NW, WASHINGTON, DC, 20500",
                    "coordinates": {"x": -77.035189, "y": 38.898702},
                }
            ]
        }
    }
    CENSUS_MISS = {"result": {"addressMatches": []}}
    NOMINATIM_HIT = [{"display_name": "Willis Tower, Chicago", "lat": "41.8789", "lon": "-87.6359"}]

    def setUp(self):
        cache.clear()

    def test_street_address_uses_one_call_then_the_cache(self):
        with fake_http(reply(self.CENSUS_HIT)) as http:
            first = resolve(self.ADDRESS, "start")
            second = resolve(self.ADDRESS, "start")
        self.assertEqual(http.call_count, 1)
        self.assertEqual((first.geocoder_calls, second.geocoder_calls), (1, 0))
        self.assertAlmostEqual(first.lat, 38.898702)

    def test_landmark_goes_straight_to_nominatim(self):
        with fake_http(reply(self.NOMINATIM_HIT)) as http:
            self.assertEqual(resolve("Willis Tower Chicago", "start").geocoder_calls, 1)
        self.assertIn("nominatim", http.call_args.args[0])

    def test_falls_back_when_census_fails(self):
        with fake_http(requests.Timeout(), reply(self.NOMINATIM_HIT)):
            self.assertEqual(resolve("233 S Wacker Dr Chicago", "start").geocoder_calls, 2)

    def test_not_found_and_unavailable_are_different_errors(self):
        with fake_http(reply(self.CENSUS_MISS), reply([])), self.assertRaises(LocationNotFound):
            resolve("1 Nowhere Road, Atlantis", "start")
        with fake_http(reply("<html>", 503)), self.assertRaises(UpstreamError):
            resolve("Some Landmark, Chicago, IL", "start")

    def test_unqualified_landmark_requires_city_or_address(self):
        with fake_http() as http, self.assertRaisesMessage(TripError, "include the city"):
            resolve("Navy Pier", "finish")
        http.assert_not_called()

    def test_qualified_landmark_rejects_result_from_another_city(self):
        san_diego = [{"display_name": "Navy Pier, San Diego", "lat": "32.71", "lon": "-117.17"}]
        with fake_http(reply(san_diego)), self.assertRaises(LocationNotFound):
            resolve("Navy Pier, Chicago, IL", "finish")
