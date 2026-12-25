"""Cheapest refuelling plan along a fixed route (exact dynamic programme).

The problem
-----------
Stations sit at known mile markers with known prices. The tank holds ``capacity``
miles of fuel. Choose where to stop and how much to buy so that total cost is
minimal and the tank never runs dry.

A plain greedy ("buy just enough to reach the next cheaper pump") minimises fuel
cost but makes many pointless stops to save a few cents. We therefore minimise

    fuel cost + stop_penalty * number_of_stops

``stop_penalty`` only influences *which* plan wins. It is never added to the money
reported. With ``stop_penalty=0`` the result is the pure minimum fuel cost. A station
may also carry its own fixed cost (third tuple item), used to handicap stations that
have a fixed stopping cost. The optional fourth item adds one-way detour miles.

Why it is exact and fast
------------------------
In some optimal plan, for two consecutive stops i -> j, either the tank is filled
at i, or it is empty on arrival at j (otherwise shifting one gallon between the
two would not cost more). So only two states per station matter:

    empty[j]  cheapest way to roll into j with an empty tank
    full[j]   cheapest way to leave j with a full tank

Transitions only look one tank ahead, where the work per station is bounded by the number
of stations within one tank of each other.
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import inf

EPS = 1e-6  # miles


class NoFeasiblePlan(Exception):
    """A stretch of the route is longer than one tank and has no station."""

    def __init__(self, from_mile, to_mile):
        self.from_mile = from_mile
        self.to_mile = to_mile
        super().__init__(
            f"No station between mile {from_mile:.0f} and mile {to_mile:.0f}, "
            "which is further than the vehicle can go on one tank."
        )


@dataclass(frozen=True)
class Purchase:
    index: int  # position in the ``stations`` list passed in
    arrival_fuel: float  # miles of fuel in the tank on arrival
    bought: float  # miles of fuel bought


def plan_purchases(stations, distance, capacity, start_fuel=0.0, stop_penalty=0.0):
    """Return the optimal list of :class:`Purchase`.

    ``stations`` is a list of ``(mile, price_per_mile)`` or
    ``(mile, price_per_mile, fixed_cost, one_way_detour_miles)``, sorted by mile.
    The last two items are optional.
    ``distance``, ``capacity`` and ``start_fuel`` are all in miles.
    """
    if start_fuel >= distance - EPS:
        return []
    _check_reachable(stations, distance, capacity, start_fuel)

    # The starting tank behaves like a free fill-up at a virtual station placed so
    # that ``start_fuel`` miles are left at mile 0. The finish is the last node.
    n = len(stations)
    pos = [start_fuel - capacity] + [s[0] for s in stations] + [distance]
    price = [0.0] + [s[1] for s in stations] + [0.0]
    fee = [0.0] + [stop_penalty + (s[2] if len(s) > 2 else 0.0) for s in stations] + [0.0]
    finish = n + 1
    detours = [0.0] + [s[3] if len(s) > 3 else 0.0 for s in stations] + [0.0]
    entry = [mile + detour for mile, detour in zip(pos, detours, strict=True)]
    exit_ = [mile - detour for mile, detour in zip(pos, detours, strict=True)]
    by_exit = sorted(range(finish), key=exit_.__getitem__)
    by_entry = sorted(range(1, finish + 1), key=entry.__getitem__)
    exits = [exit_[i] for i in by_exit]
    entries = [entry[i] for i in by_entry]

    empty = [inf] * (n + 2)
    full = [inf] * (n + 2)
    empty_from = [None] * (n + 2)  # (stop j, full station before j or None)
    full_from = [None] * (n + 2)  # full station before j, or None if j was reached empty
    full[0] = 0.0

    for j in range(1, n + 1):
        cost = price[j]
        first = bisect_left(exits, entry[j] - capacity - EPS)
        last = bisect_right(exits, entry[j] + EPS)
        earlier = [i for i in by_exit[first:last] if i < j]

        # Fill the tank at j after driving both station approaches.
        full[j] = empty[j] + capacity * cost + fee[j]
        for i in earlier:
            total = full[i] + (entry[j] - exit_[i]) * cost + fee[j]
            if total < full[j]:
                full[j], full_from[j] = total, i

        # Scan reachable later stops in arrival-distance order so the minimum
        # over earlier full tanks can be maintained without a third nested loop.
        first = bisect_left(entries, exit_[j] - EPS)
        last = bisect_right(entries, exit_[j] + capacity + EPS)
        cursor, best, best_i = 0, inf, None
        for k in by_entry[first:last]:
            if k <= j:
                continue
            travel_via_j = entry[k] + 2 * detours[j]
            while cursor < len(earlier) and exit_[earlier[cursor]] + capacity <= travel_via_j + EPS:
                i = earlier[cursor]
                value = full[i] - (exit_[i] + capacity) * cost
                if value < best:
                    best, best_i = value, i
                cursor += 1
            from_empty = empty[j] + (entry[k] - exit_[j]) * cost + fee[j]
            from_full = best + travel_via_j * cost + fee[j]
            if from_empty < empty[k]:
                empty[k], empty_from[k] = from_empty, (j, None)
            if from_full < empty[k]:
                empty[k], empty_from[k] = from_full, (j, best_i)

    return _rebuild(entry, exit_, capacity, start_fuel, finish, empty_from, full_from)


def _rebuild(entry, exit_, capacity, start_fuel, finish, empty_from, full_from):
    """Walk the parent links backwards, then simulate the trip forwards."""
    stops = []  # (node, miles of fuel in the tank when leaving it)
    node = finish
    while node is not None:
        j, before = empty_from[node]
        stops.append((j, entry[node] - exit_[j]))
        while before:  # a chain of fill-ups; 0 is the virtual start
            stops.append((before, capacity))
            j, before = before, full_from[before]
        node = j if before is None else None
    stops.reverse()

    purchases, fuel, at = [], start_fuel, 0.0
    for node, leave_with in stops:
        fuel -= entry[node] - at
        at = exit_[node]
        bought = leave_with - fuel
        if bought > EPS:
            purchases.append(Purchase(node - 1, max(fuel, 0.0), bought))
            fuel = leave_with
    return purchases


def _check_reachable(stations, distance, capacity, start_fuel):
    reach, last = start_fuel, 0.0
    first_unreachable = None
    for station in stations:
        mile = station[0]
        detour = station[3] if len(station) > 3 else 0.0
        if mile + detour > reach + EPS:
            if first_unreachable is None:
                first_unreachable = mile
            continue
        if mile - detour + capacity > reach:
            reach, last = mile - detour + capacity, mile
            first_unreachable = None
    if distance > reach + EPS:
        raise NoFeasiblePlan(last, first_unreachable if first_unreachable is not None else distance)
