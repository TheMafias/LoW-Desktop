from game import travel
import datetime
import heapq
from functools import lru_cache
from game.economy import calculate_migration_attraction
from game.rules import clamp, load_migration_rules
from game.storage import db


def simulation_map():
    """Geometry stays fixed while the simulation updates settlement ownership."""
    return next((m for m in db.map_data.snapshot() if m.get("name")=="map"), {})


def simulation_graph():
    """Read-only topology for planners during this tick."""
    from game.storage import tick_cache
    memo = tick_cache("topology", "map_data")
    if "graph" not in memo:
        memo["graph"] = build_province_adjacency(simulation_map())
    return memo["graph"]


def build_province_adjacency(map_doc):
    provinces = [p for p in map_doc.get("provinces", []) if isinstance(p, dict)]
    blocked = set(map_doc.get("blocked_edges", ()))
    edge_to_provinces = {}
    for province in provinces:
        pid = province.get("id")
        for edge_id in province.get("edgeIds", []):
            if edge_id in blocked:
                continue
            edge_to_provinces.setdefault(edge_id, []).append(pid)
    adjacency = {p.get("id"): set() for p in provinces if p.get("id")}
    for province_ids in edge_to_provinces.values():
        if len(province_ids) < 2:
            continue
        for pid in province_ids:
            adjacency.setdefault(pid, set()).update([other for other in province_ids if other != pid])
    return adjacency


def isolated_holdings(graph, places, capitals):
    """Only contiguous land held by the same house connects to its seat."""
    owners = {p["id"]: p.get("house") for p in places if not p.get("is_sea")}
    connected = set()
    for house, seat in capitals.items():
        if not seat or seat not in owners:
            continue
        pending = [seat]
        while pending:
            pid = pending.pop()
            if pid in connected or owners.get(pid) != house:
                continue
            connected.add(pid)
            pending.extend(graph.get(pid, ()))
    return {pid for pid, house in owners.items()
            if capitals.get(house) in owners and pid not in connected}


def migration_lanes(provinces, turn=None):
    """Only established shipping lanes connect ports. Returning ships allow both directions."""
    from game import naval, trade_terms
    from game.deals import valid
    from game.caravans import blockaded
    places = {p["id"]:p for p in provinces}
    pairs = set()
    for route in db.player_trade_routes.find({"by_sea":True}):
        if route.get("paired") and not route.get("fleet_id"):
            continue
        origin = route["from"]
        if places.get(origin,{}).get("house")==route["house_name"]:
            pairs.add((origin,route["to"]))
    if turn is None:
        turn = (db.campaign.find_one() or {}).get("turn",0)
    houses = {h["name"]:h for h in db.houses.find()}
    for deal in db.trade_agreements.find():
        if deal.get("ships") and trade_terms.expiry(deal)>turn and valid(deal,places,houses):
            pairs.add((deal["origin"],deal["destination"]))
    # Domestic AI routes choose transport at dispatch. Use actual sea crossings,
    # excluding manual one-offs and shipments from expired foreign agreements.
    for trip in db.caravans.find({"automatic":True}):
        if not trip.get("ships") or "deal_gold" in trip or trip.get("sender")!=trip.get("receiver"):
            continue
        a,b = trip["origin"],trip["destination"]
        if places.get(a,{}).get("house")==places.get(b,{}).get("house")==trip["sender"]:
            pairs.add((a,b))
    if not pairs:
        return []
    coast = naval.coastline()
    lanes = {}
    for a,b in sorted(pairs):
        path = naval.passage(coast,a,b)
        if not path or any(p not in places or places[p].get("siege") or not naval.ready(places[p]) for p in (a,b)):
            continue
        source = places[a]
        if not naval.merchants(source) or get_house_relation(source["house"],places[b]["house"])=="war":
            continue
        if any(blockaded(dict(origin=a,sender=source["house"],path=path,step=i),places,coast)
               for i in range(len(path)-1)):
            continue
        lanes[tuple(sorted((a,b)))] = len(path)-1
    return [[a,b,d] for (a,b),d in sorted(lanes.items())]


def build_weighted_distances(adjacency, sea_map, lanes=()):
    # A sea passage is one port-to-port edge. Intersecting passages cannot
    # transfer passengers at sea or land them at an unrelated port.
    graph = {p:{q:2 for q in neighbors if not sea_map.get(q)}
             for p,neighbors in adjacency.items() if not sea_map.get(p)}
    for a,b,distance in lanes:
        if a in graph and b in graph:
            graph[a][b] = graph[b][a] = min(distance,graph[a].get(b,distance))
    # Migration surveys can run twice in the same week. Include the
    # active sea lanes and costs in the key so blockades take effect at once.
    topology = tuple((p,tuple(edges.items())) for p,edges in graph.items())
    return {pid:row.copy() for pid,row in _distances(topology).items()}


@lru_cache(maxsize=1)
def _distances(topology):
    graph = dict(topology)
    distances = {}
    for start_id in graph:
        dist_map = {start_id: 0}
        heap = [(0, start_id)]
        while heap:
            dist, current = heapq.heappop(heap)
            if dist != dist_map.get(current):
                continue
            for neighbor,weight in graph[current]:
                next_dist = dist + weight
                if next_dist < dist_map.get(neighbor, float("inf")):
                    dist_map[neighbor] = next_dist
                    heapq.heappush(heap, (next_dist, neighbor))
        distances[start_id] = dist_map
    return distances


def build_shortest_path(adjacency, start_id, goal_id, sea_map):
    if start_id == goal_id:
        return [start_id]
    def is_sea(pid):
        return bool(sea_map.get(pid)) if isinstance(sea_map, dict) else False
    distances = {start_id: 0}
    prev = {}
    heap = [(0, start_id)]
    while heap:
        dist, current = heapq.heappop(heap)
        if current == goal_id:
            break
        if dist != distances.get(current):
            continue
        for neighbor in adjacency.get(current, []):
            weight = 2 if not is_sea(current) and not is_sea(neighbor) else 1
            next_dist = dist + weight
            if next_dist < distances.get(neighbor, float("inf")):
                distances[neighbor] = next_dist
                prev[neighbor] = current
                heapq.heappush(heap, (next_dist, neighbor))
    if goal_id not in prev and goal_id != start_id:
        return []
    path = [goal_id]
    current = goal_id
    while current != start_id:
        current = prev.get(current)
        if current is None:
            return []
        path.append(current)
    path.reverse()
    return path


def build_land_only_path(adjacency, start_id, goal_id, sea_map):
    """Shortest path restricted to land provinces only (sea tiles are impassable).
    Land-to-land edge cost is always 2. Returns [] if no path exists."""
    def is_sea(pid):
        return bool(sea_map.get(pid)) if isinstance(sea_map, dict) else False
    if is_sea(start_id) or is_sea(goal_id):
        return []
    if start_id == goal_id:
        return [start_id]
    distances = {start_id: 0}
    prev = {}
    heap = [(0, start_id)]
    while heap:
        dist, current = heapq.heappop(heap)
        if current == goal_id:
            break
        if dist != distances.get(current):
            continue
        for neighbor in adjacency.get(current, []):
            if is_sea(neighbor):
                continue
            next_dist = dist + 2  # land-to-land always costs 2
            if next_dist < distances.get(neighbor, float("inf")):
                distances[neighbor] = next_dist
                prev[neighbor] = current
                heapq.heappush(heap, (next_dist, neighbor))
    if goal_id not in prev and goal_id != start_id:
        return []
    path = [goal_id]
    current = goal_id
    while current != start_id:
        current = prev.get(current)
        if current is None:
            return []
        path.append(current)
    path.reverse()
    return path


def get_house_relation(house_a, house_b):
    """Return the canonical relation string between two houses, or 'neutral' if none exists.
    Relations are stored with a direction (house -> target_house) but we look both ways.
    The 'war' state is stored on the document of whoever declared it; we check both directions
    and return 'war' if either side has it, then 'vassal', then 'ally', then whatever is found,
    then 'neutral'.
    Also respects overlord/vassal links stored on the house document itself (overlord_id).
    """
    if not house_a or not house_b or house_a == house_b:
        return "self"
    # Royal allegiance is political. Only a personal vassal pact grants military access.
    house_a_doc = db.houses.read(name=house_a) or {}
    house_b_doc = db.houses.read(name=house_b) or {}
    relations_found = set()
    for first,second in ((house_a,house_b),(house_b,house_a)):
        for record in db.house_relations.indexed(house=first,target_house=second):
            if record.get("relation"):
                relations_found.add(record["relation"])
    if "war" in relations_found:
        return "war"
    if not house_b_doc.get("royal") and house_a_doc.get("overlord_id") and house_a_doc["overlord_id"] == house_b_doc.get("id"):
        return "vassal"  # a is vassal of b
    if not house_a_doc.get("royal") and house_b_doc.get("overlord_id") and house_b_doc["overlord_id"] == house_a_doc.get("id"):
        return "vassal"  # b is vassal of a
    if "ally" in relations_found:
        return "ally"
    if "ally_proposed" in relations_found:
        return "ally_proposed"
    if relations_found:
        return sorted(relations_found)[0]
    return "neutral"


def military_relation(a,b):
    from game.storage import tick_cache
    memo=tick_cache("march access","houses","house_relations","war_sides","passages","marriages")
    if (a,b) not in memo:
        memo[a,b]=_military_relation(a,b)
    return memo[a,b]


def _military_relation(a,b):
    from game.conflicts import comrades
    relation = get_house_relation(a,b)
    from game.accords import access
    if relation == "neutral" and (comrades(a,b) or access(a,b)):
        return "ally"
    return relation


def check_movement_permission(moving_house_name, target_house_name):
    """Check if moving_house can move units into/through a province owned by target_house.
    Returns (allowed: bool, reason: str).
    Uncontrolled/unassigned provinces are always passable.
    Permitted relations: own territory, vassal, ally, war.
    """
    if not target_house_name or target_house_name in ("", "Unassigned"):
        return True, ""
    if moving_house_name == target_house_name:
        return True, ""
    relation = military_relation(moving_house_name, target_house_name)
    if relation in ("self", "vassal", "ally", "war"):
        return True, ""
    return True, f"Unauthorized passage grants {target_house_name} grounds for retaliation."


def army_routes(start, house, adjacency, sea, owners, militia=False):
    """Shortest permitted land routes. A hostile border ends a march."""
    if sea.get(start) or start not in adjacency:
        return {}
    from heapq import heappush, heappop
    places = {p["id"]:p for p in db.province_details.snapshot()}
    blockaded = {pid for pid,p in places.items() if p.get("siege")}
    if start in blockaded:
        return {}
    relations = {}
    paths = {start: [start]}
    # Every incoming edge to a given province costs the same, so the
    # first settled predecessor already gives its fastest route.
    frontier = [(0,start)]
    while frontier:
        distance,current = heappop(frontier)
        for neighbor in sorted(adjacency[current]):
            if neighbor in paths or neighbor not in owners or sea.get(neighbor):
                continue
            owner = owners[neighbor]
            if owner not in relations:
                relations[owner] = ("self" if not owner or owner in (house, "Unassigned")
                                    else military_relation(house, owner))
            relation = relations[owner]
            if relation in ("self", "ally", "vassal", "war", "neutral"):
                paths[neighbor] = paths[current] + [neighbor]
                if relation != "war" and neighbor not in blockaded:
                    heappush(frontier,(distance+travel.cost(places.get(neighbor,{})),neighbor))
    del paths[start]
    return paths


def compute_reachable_provinces(start_id, house_name, adjacency, sea_map, province_house_map):
    return set(army_routes(start_id, house_name, adjacency, sea_map, province_house_map))


def departure_limit(population):
    share = load_migration_rules().get("monthly_departure_share", 0.005)
    return int(max(0, population) * share)


def allocate_migration(routes, population):
    """Share one monthly outbound budget per town across all land and sea routes."""
    requests = {}
    for route in routes:
        if route["from"] in population and route["to"] in population and route["amount"] > 0:
            requests.setdefault(route["from"], []).append(route)

    allocated, totals = [], {}
    for source, group in requests.items():
        demand = sum(r["amount"] for r in group)
        budget = min(demand, departure_limit(population[source]))
        if not budget:
            continue
        # Largest remainders preserve whole people and make ties independent of map order.
        shares = [divmod(r["amount"] * budget, demand) for r in group]
        extra = budget - sum(n for n, _ in shares)
        order = sorted(range(len(group)), key=lambda i: (-shares[i][1], group[i]["to"]))
        bonus = set(order[:extra])
        for i, route in enumerate(group):
            count = shares[i][0] + int(i in bonus)
            if count:
                target = route["to"]
                allocated.append(dict(route, amount=count))
                totals[source] = totals.get(source, 0) - count
                totals[target] = totals.get(target, 0) + count
    return allocated, totals


def calculate_migration_routes(map_doc, provinces, lanes=()):
    rules = load_migration_rules()
    k_mig = float(rules.get("k_mig", 0.0000005))
    dist_exp = float(rules.get("dist_exp", 2))
    dist_floor = float(rules.get("dist_floor", 1))
    max_share = float(rules.get("max_share", 0.001))

    sea_map = {p.get("id"): p.get("is_sea", False) for p in provinces if p.get("id")}
    adjacency = build_province_adjacency(map_doc)
    distance_map = build_weighted_distances(adjacency, sea_map, lanes)

    attraction = {}
    population = {}
    for details in provinces:
        pid = details.get("id")
        if not pid:
            continue
        attraction[pid] = calculate_migration_attraction(details)
        try:
            pop_val = float(details.get("population", 0))
        except (TypeError, ValueError):
            pop_val = 0
        if sea_map.get(pid):
            pop_val = 0
            attraction[pid] = 0
        population[pid] = pop_val

    routes = []
    debug = {
        "k_mig": k_mig,
        "dist_exp": dist_exp,
        "dist_floor": dist_floor,
        "max_share": max_share,
        "max_abs_base_flow": 0,
        "max_abs_flow": 0,
        "max_abs_delta_attraction": 0,
        "max_avg_pop": 0,
        "max_distance": 0,
    }
    ids = [pid for pid in population.keys() if not sea_map.get(pid)]
    for idx, pid in enumerate(ids):
        for other in ids[idx + 1:]:
            dist = distance_map.get(pid, {}).get(other)
            if dist is None:
                continue
            avg_pop = (population[pid] + population[other]) / 2
            debug["max_avg_pop"] = max(debug["max_avg_pop"], avg_pop)
            debug["max_distance"] = max(debug["max_distance"], dist)
            delta_attraction = attraction.get(other, 0) - attraction.get(pid, 0)
            debug["max_abs_delta_attraction"] = max(debug["max_abs_delta_attraction"], abs(delta_attraction))
            base_flow = k_mig * (attraction.get(other, 0) - attraction.get(pid, 0)) * avg_pop
            base_flow /= (dist ** dist_exp + dist_floor)
            debug["max_abs_base_flow"] = max(debug["max_abs_base_flow"], abs(base_flow))
            max_flow = max_share * avg_pop
            flow = clamp(base_flow, -max_flow, max_flow)
            debug["max_abs_flow"] = max(debug["max_abs_flow"], abs(flow))
            flow = int(round(flow))
            if flow == 0:
                continue
            if flow > 0:
                from_id, to_id, amount = pid, other, flow
            else:
                from_id, to_id, amount = other, pid, abs(flow)
            routes.append({"from": from_id, "to": to_id, "amount": amount})
    routes, totals = allocate_migration(routes, population)
    return routes, totals, debug


def find_province_distance(map_doc, start_id, goal_id, sea_map=None, *, adjacency=None):
    if not start_id or not goal_id or start_id == goal_id:
        return 0 if start_id == goal_id and start_id else None
    if adjacency is None:
        adjacency = build_province_adjacency(map_doc)
    if start_id not in adjacency or goal_id not in adjacency:
        return None

    def is_sea(pid):
        if isinstance(sea_map, dict):
            return bool(sea_map.get(pid))
        return False

    distances = {start_id: 0}
    heap = [(0, start_id)]
    while heap:
        dist, current = heapq.heappop(heap)
        if current == goal_id:
            return dist
        if dist != distances.get(current):
            continue
        for neighbor in adjacency.get(current, []):
            weight = 2 if not is_sea(current) and not is_sea(neighbor) else 1
            next_dist = dist + weight
            if next_dist < distances.get(neighbor, float("inf")):
                distances[neighbor] = next_dist
                heapq.heappush(heap, (next_dist, neighbor))
    return None


def _set_relation(house_name, target_name, relation):
    """Write both directions so movement checks agree."""
    db.house_relations.update_one(
        {"house": house_name, "target_house": target_name},
        {"house": house_name, "target_house": target_name, "relation": relation,
                  "updated_at": datetime.datetime.utcnow()},
        upsert=True,
    )
    # Mirror the other direction so get_house_relation finds it from both sides
    db.house_relations.update_one(
        {"house": target_name, "target_house": house_name},
        {"house": target_name, "target_house": house_name, "relation": relation,
                  "updated_at": datetime.datetime.utcnow()},
        upsert=True,
    )
