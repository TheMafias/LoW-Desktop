"""Terrain-weighted delivery times for a marching column."""
from collections import Counter
from heapq import heappop, heappush

from game import travel
from game.customs import permits

CARRY = 15


def protected_stock(report, good):
    # The campaign allocation is intended for the troops, not civilians.
    reserve = report.get("targets", {}).get(good, 0)
    return max(0, reserve - (report.get("campaign_food", 0) if good == "Food" else 0))


def coverage(owner, towns, land, graph, force, units, rules, reports=None, shipping=None):
    """Shortest delivery from any usable depot, stopping at the carry limit.

    A convoy may deliver at a closed border or siege but cannot pass through.
    Allied hospitality is local and discretionary, never a guaranteed depot.
    """
    bill = Counter()
    for uid, count in force.items():
        for good, rate in units[uid]["upkeep"].items():
            if rate:
                bill[good.title()] += rate * count
    blocked = {r["actor"] for r in rules if r["kind"] == "transit" and r["target"] == owner}
    times = {}
    queue = []
    for town in towns:
        if (town.get("house") != owner or town.get("siege") or town.get("occupation")
                or town.get("is_sea") or town.get("hunger_weeks")):
            continue
        stock = town.get("stockpiles") or {}
        report = (reports or {}).get(town["id"], {})
        aid = shipping.aid.get(town["id"],{}) if shipping else {}
        if all(aid.get(k,0)+max(0,stock.get(k, 0)-protected_stock(report,k)) >= n for k,n in bill.items()):
            times[town["id"]] = 0
            heappush(queue, (0, town["id"]))
    # Only count secure ports with a stocked embarkation point, a free
    # transport, and a passage that the current blockade permits.
    if shipping:
        for src, dst, path in shipping.links(owner, set(times)):
            eta = len(path) - 1
            if eta <= CARRY and eta < times.get(dst, CARRY + 1) and shipping.capacity(src) >= sum(bill.values()):
                times[dst] = eta
                heappush(queue, (eta, dst))
    while queue:
        weeks, pid = heappop(queue)
        if weeks != times[pid]:
            continue
        here = land[pid]
        if here.get("siege") or here.get("house") in blocked or not permits(here, owner, "transit"):
            continue
        for dest in graph.get(pid, ()):
            place = land.get(dest)
            if not place or place.get("is_sea"):
                continue
            eta = weeks + travel.cost(place)
            if eta <= CARRY and eta < times.get(dest, CARRY + 1):
                times[dest] = eta
                heappush(queue, (eta, dest))
    return times


def exposure(path, times):
    """The least accessible leg determines the reserve, not the whole round trip."""
    return max(1, max(times.get(pid, CARRY + 1) for pid in path))
