import random
from math import inf

from django.test import SimpleTestCase

from fuelroute.services.optimizer import NoFeasiblePlan, plan_purchases


def brute_force(stations, distance, capacity, start_fuel, penalty):
    """Independent check: try every whole-mile fuel level at every mile."""
    cost = [inf] * (capacity + 1)
    cost[start_fuel] = 0
    for mile in range(distance + 1):
        if mile:
            cost = cost[1:] + [inf]
        if mile == distance:
            return min(cost)
        for at, price, fee in stations:
            if at == mile:
                cost = [
                    min(
                        [cost[fuel]]
                        + [cost[f] + (fuel - f) * price + penalty + fee for f in range(fuel)]
                    )
                    for fuel in range(capacity + 1)
                ]


class OptimizerTests(SimpleTestCase):
    def cost(self, stations, purchases, penalty=0):
        return sum(
            p.bought * stations[p.index][1] + penalty + stations[p.index][2] for p in purchases
        )

    def test_matches_brute_force_on_random_trips(self):
        rng = random.Random(42)
        solved = 0
        for _ in range(2000):
            capacity, distance = rng.randint(3, 12), rng.randint(1, 35)
            start_fuel = rng.choice([0, capacity, rng.randint(0, capacity)])
            penalty = rng.choice([0, 0, 1, 2.5, 7])
            stations = [
                (rng.randint(0, distance), rng.randint(1, 9), rng.choice([0, 0, 0, 3, 6]))
                for _ in range(rng.randint(0, 11))
            ]
            stations = sorted(stations + [(0, rng.randint(1, 9), 0)])
            case = (stations, distance, capacity, start_fuel, penalty)
            expected = brute_force(*case)
            with self.subTest(case=case):
                try:
                    purchases = plan_purchases(*case)
                except NoFeasiblePlan:
                    self.assertEqual(expected, inf)
                    continue
                solved += 1
                self.assertAlmostEqual(self.cost(stations, purchases, penalty), expected)
                self.assert_drivable(stations, purchases, distance, capacity, start_fuel)
        self.assertGreater(solved, 700)

    def assert_drivable(self, stations, purchases, distance, capacity, fuel):
        at = 0
        for p in purchases:
            fuel -= stations[p.index][0] - at
            at = stations[p.index][0]
            self.assertGreaterEqual(fuel, -1e-6)
            self.assertAlmostEqual(fuel, p.arrival_fuel)
            fuel += p.bought
            self.assertLessEqual(fuel, capacity + 1e-6)
        self.assertGreaterEqual(fuel - (distance - at), -1e-6)

    def test_buys_just_enough_to_reach_a_cheaper_station(self):
        purchases = plan_purchases([(0, 4), (200, 2)], 600, 500)
        self.assertEqual([(p.index, p.bought) for p in purchases], [(0, 200), (1, 400)])

    def test_fills_up_before_expensive_stations(self):
        purchases = plan_purchases([(0, 2), (400, 5)], 700, 500)
        self.assertEqual([(p.index, p.bought) for p in purchases], [(0, 500), (1, 200)])

    def test_stop_penalty_drops_stops_that_save_pennies(self):
        stations = [(0, 0.30), (100, 0.299), (200, 0.298)]
        self.assertEqual(len(plan_purchases(stations, 400, 500, stop_penalty=0)), 3)
        self.assertEqual(len(plan_purchases(stations, 400, 500, stop_penalty=2)), 1)

    def test_station_needing_a_detour_must_earn_it(self):
        near, far = (0, 0.30), (0, 0.29, 8.0)
        self.assertEqual(plan_purchases([near, far], 400, 500)[0].index, 0)  # saves $4
        self.assertEqual(plan_purchases([near, (0, 0.27, 8.0)], 400, 500)[0].index, 1)  # $12

    def test_exactly_one_tank_is_reachable(self):
        self.assertEqual(len(plan_purchases([(0, 1)], 500, 500)), 1)
        self.assertEqual(plan_purchases([], 500, 500, start_fuel=500), [])

    def test_gap_longer_than_one_tank_is_reported(self):
        with self.assertRaises(NoFeasiblePlan) as caught:
            plan_purchases([(0, 1), (501, 1)], 600, 500)
        self.assertEqual((caught.exception.from_mile, caught.exception.to_mile), (0, 501))
        with self.assertRaises(NoFeasiblePlan):
            plan_purchases([], 501, 500, start_fuel=500)

    def test_detour_can_put_a_projected_stop_beyond_tank_range(self):
        with self.assertRaises(NoFeasiblePlan):
            plan_purchases([(0, 0.35, 0, 0), (498, 0.30, 0, 25)], 700, 500)

    def test_detour_is_charged_in_both_directions(self):
        plans = plan_purchases(
            [(0, 0.35, 0, 0), (350, 0.30, 0, 12), (350, 0.297, 0, 24)],
            700,
            500,
            stop_penalty=2,
        )
        self.assertEqual(
            [(p.index, p.arrival_fuel, p.bought) for p in plans], [(0, 0, 362), (1, 0, 362)]
        )

    def test_skips_unreachable_detour_to_use_later_on_route_station(self):
        plans = plan_purchases([(0, 0.35), (490, 0.10, 0, 25), (500, 0.30)], 900, 500)
        self.assertEqual([(p.index, p.bought) for p in plans], [(0, 500), (2, 400)])
