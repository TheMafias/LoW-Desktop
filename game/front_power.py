"""Expected combat power at a front, based on terrain weeks rather than hex count."""
from collections import Counter
from heapq import heappop, heappush, heapify
from game import travel


def arrival(weeks):
    # Half credit at four weeks, a tenth at twelve.
    return 1 / (1 + (weeks / 4) ** 2)


def distances(places, graph, goals):
    times = {pid:0 for pid in goals if pid in places}
    queue = [(0,pid) for pid in times]
    heapify(queue)
    while queue:
        weeks,pid = heappop(queue)
        if weeks != times[pid]:
            continue
        # Reverse search: troops pay for entering the province ahead.
        via = weeks + travel.cost(places[pid])
        for other in graph.get(pid, ()):
            p = places.get(other)
            if not p or p.get("is_sea") or p.get("siege") or via >= times.get(other,float("inf")):
                continue
            times[other] = via
            heappush(queue,(via,other))
    return times


def front_power(left, right):
    from game.storage import tick_cache
    memo = tick_cache("front strength", "province_details", "unit_movements", "map_data")
    left, right = frozenset(left), frozenset(right)
    key = frozenset((left, right))
    if key not in memo:
        memo[key] = _front_power(left, right)
    return dict(memo[key])


def realm_distances(realm, places, graph, goals):
    # Identify goals with the caller's own sight before sharing terrain costs.
    memo = vars(realm).setdefault("_reinforcement_distances", {})
    key = frozenset(goals)
    if key not in memo:
        memo[key] = distances(places,graph,goals)
    return memo[key]


def _front_power(left, right):
    from game.storage import db
    from game.world import simulation_graph
    from game.combat import strength
    from helpers.units_helper import load_all_units
    places = {p["id"]:p for p in db.province_details.snapshot() if not p.get("is_sea")}
    graph = simulation_graph()
    units = load_all_units()
    moving = db.unit_movements.indexed(status="moving")
    result = Counter()
    for side, enemies in ((left,right),(right,left)):
        side, enemies = set(side), set(enemies)
        goals = {pid for pid,p in places.items() if p.get("house") in enemies}
        goals.update(m["destination_province_id"] for m in moving
                     if m["owner_house"] in enemies and m.get("attack") and m.get("target_house") in side)
        goals.update(pid for pid,p in places.items() if p.get("house") in side and
                     (p.get("siege") or {}).get("attacker") in enemies)
        times = distances(places,graph,goals)
        def add(name,pid,force):
            if name in side and pid in times:
                result[name] += strength(force,{},units)*arrival(times[pid])
        for pid,p in places.items():
            add(p.get("house"),pid,p.get("units") or {})
            for guest in p.get("foreign_units",[]):
                add(guest["owner_house"],pid,{guest["unit_id"]:guest["count"]})
        for m in moving:
            add(m["owner_house"],m.get("current_province_id"),{m["unit_id"]:m["count"]})
    return {name:round(power) for name,power in result.items()}


def reinforcement_scores(realm, candidates, war):
    from game import conflicts, garrisons
    from game.combat import strength
    from game.storage import db
    from game.world import simulation_graph
    from helpers.units_helper import load_all_units
    own,foes = conflicts.sides(war["house"],war["target_house"],war)
    places = {p["id"]:p for p in realm.towns}
    goals = {pid for pid,p in places.items() if p.get("house") in foes
             or (p.get("house") in own and (p.get("siege") or {}).get("attacker") in foes)}
    moving = db.unit_movements.indexed(status="moving")
    from game.visibility import Intelligence
    graph=simulation_graph()
    intel=Intelligence(places,graph,moving)
    goals.update(m["destination_province_id"] for m in intel.orders(war["house"]) if m.get("attack")
                 and m["owner_house"] in foes and m.get("target_house") in own)
    times = realm_distances(realm,places,graph,goals)
    units = load_all_units()
    scores = Counter()
    by_owner = {}
    for pid, weeks in times.items():
        by_owner.setdefault(places[pid].get("house"), []).append((pid, weeks))
    for v in candidates:
        reports = realm.plans.get(v["id"],{}).get("assessment",{}).get("towns",{})
        for pid,weeks in by_owner.get(v["name"], ()):
            p = places[pid]
            report = reports.get(pid,{})
            guard = dict(report.get("guard") or {})
            guard.setdefault("stability",p.get("stability",100))
            guard["target"] = round(.6*guard.get("target",100))
            force = garrisons.available(p,dict(report,guard=guard),campaign=True)
            if force:
                scores[v["name"]] += strength(force,{},units)*arrival(weeks)
    return scores
