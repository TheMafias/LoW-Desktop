"""Freight spends one movement point per weekly resource update. Previews never mutate stock."""
from game import travel
from collections import Counter, defaultdict
from heapq import heappop, heappush
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

from game import naval
from game.player import PLAYER_ID
from game.logistics import Logistics
from game.calendar import WEEK, day_label
from game.rules import load_schema_defaults, load_trade_rules
from game.world import simulation_map
from game.storage import db
from game.strategy import remember
from game.world import build_province_adjacency, build_land_only_path


UNITS_PER_MOUNT = max(1, int(load_trade_rules().get("units_per_mount", 3)))


def mount_cost(amount, resource):
    if resource == "Mounts":
        return 0
    return (amount + UNITS_PER_MOUNT - 1) // UNITS_PER_MOUNT


class RoadNetwork(dict):
    # Only geography is shared. Never cache ownership, policy or military state.
    def __init__(self, topology, costs=()):
        self.costs = dict(costs)
        super().__init__((pid, frozenset(neighbors)) for pid, neighbors in topology)
        self.ordered = dict(topology)
        self.routes = {}
        self.hops = {}

    def shortest(self, start, end):
        if start not in self.routes:
            routes = {}
            distances = {}
            queue = [(0,(start,))]
            while queue:
                distance, path = heappop(queue)
                here = path[-1]
                if here in routes:
                    continue
                routes[here] = path
                distances[here] = distance
                for neighbor in self.ordered.get(here, ()):
                    if neighbor not in routes:
                        heappush(queue,(distance+self.costs.get(neighbor,1),path+(neighbor,)))
            # A* searches from the opposite end. Reverse the entry costs.
            self.hops[start] = {pid:d+self.costs.get(start,1)-self.costs.get(pid,1)
                                for pid,d in distances.items()}
            self.routes[start] = routes
        return self.routes[start].get(end, ())


@lru_cache(maxsize=2)
def _network(topology, costs):
    return RoadNetwork(topology, costs)


_tick_roads = ContextVar("tick_roads", default=None)


@contextmanager
def weekly_roads():
    # A campaign's borders cannot be edited during the tick transaction.
    token = _tick_roads.set({})
    try:
        yield
    finally:
        _tick_roads.reset(token)


def roads(places):
    cache = _tick_roads.get()
    ids = frozenset(places)
    costs = tuple((pid,travel.cost(p)) for pid,p in places.items())
    if cache is not None and costs in cache:
        network = cache[costs]
    else:
        graph = build_province_adjacency(simulation_map())
        network = _network(tuple((pid,tuple(sorted(neighbors & ids)))
                                 for pid,neighbors in graph.items() if pid in ids),
                           costs)
        if cache is not None:
            cache[costs] = network
    return network, {pid:p.get("is_sea") for pid,p in places.items()}


def forecast_routes(places, graph, sea, logistics, wars):
    """Share unopposed routes only while geography and access agree.

    Military risk is viewer-specific. When raiders are present each forecast
    must use its own intelligence, escort strength and risk estimates.
    """
    cache = _tick_roads.get()
    if cache is None or getattr(logistics, "borders", True) or not isinstance(graph, RoadNetwork):
        return {}
    stamp = (id(graph), tuple((pid, bool(sea.get(pid)), p.get("house"),
             bool(p.get("siege")), bool(p.get("occupation")),
             tuple(g["owner_house"] for g in p.get("foreign_units",())),
             repr(p.get("commercial"))) for pid,p in places.items()),
             tuple((owner,frozenset(enemies)) for owner,enemies in wars.items() if owner is not None),
             frozenset((r["actor"],r["target"]) for r in wars[None] if r["kind"]=="transit"))
    # Resource and trade planners alternate between the full map and land only.
    # Each cached topology keeps its own validated paths for this tick.
    key=("tails",id(graph))
    if key not in cache or cache[key][0]!=stamp:
        cache[key]=stamp,{}
    return cache[key][1]


def cargo(origin, destination, resource, amount, path, places, automatic=False):
    if not path or len(path) < 2 or destination not in places or origin not in places:
        raise ValueError("No route between those towns.")
    if any(places.get(pid, {}).get("siege") for pid in path):
        raise ValueError("Road blocked by a siege.")
    if type(amount) is not int or amount < 1:
        raise ValueError("Choose a positive whole amount.")
    return dict(origin=origin, destination=destination, resource=resource, amount=amount,
                mounts=mount_cost(amount, resource), path=path, step=0, automatic=automatic,
                sender=places[origin].get("house"), receiver=places[destination].get("house"))


def reserve(stock, shipment):
    goods, amount = shipment["resource"], shipment["amount"]
    cost = shipment["mounts"]
    if stock.get(goods, 0) < amount:
        raise ValueError(f"Not enough {goods} in storage.")
    if stock.get("Mounts", 0) < cost:
        raise ValueError(f"Needs {cost:,} mounts for transport.")
    stock[goods] -= amount
    stock["Mounts"] -= cost


def sea_cargo(places, coast, origin, target, resource, amount, assigned):
    path = naval.passage(coast, origin, target)
    if not path or not all(naval.ready(places.get(pid, {})) for pid in (origin, target)):
        raise ValueError("Sea trade requires a finished port in both towns.")
    trip = cargo(origin, target, resource, amount, path, places)
    selected = naval.load_ships(places[origin], assigned, amount, origin)
    trip.update(mounts=0, ships=sum(selected.values()),ship_types=selected)
    return trip


def blockaded(trip, places, coast, logistics=None):
    """Warships control adjacent waters. An equal home fleet protects a crossing."""
    from game.world import military_relation
    relation = logistics.relation if logistics else military_relation
    if trip.get("merchant_fleet"):
        trip=dict(trip,origin=trip.get("carrier_home",trip["origin"]),sender=trip.get("carrier_owner",trip["sender"]))
    source = places.get(trip["origin"], {})
    escort = source.get("fleet", {}).get("war", 0) if source.get("house") == trip["sender"] else 0
    if hasattr(coast,"nodes"):
        from game.waters import guards
        escort=sum(f["count"] for f in coast.state["fleets"] if f["position"]==trip["origin"])
        blocks=guards(coast.state,trip["sender"],escort)
        return any(k in blocks for k in trip["path"][trip["step"]:trip["step"]+2])
    crossing = trip["path"][trip["step"]:trip["step"]+2]
    for pid, sectors in coast.items():
        port = places.get(pid, {})
        if (port.get("fleet", {}).get("war", 0) > escort and port.get("house")
                and any(f"sea-{i}" in crossing for i in sectors)
                and relation(port["house"], trip["sender"]) == "war"):
            return True
    return False


def save_order(origin, house, target, resource, amount, *, once=False, route_id=None, by_sea=False, fleet_id=None):
    """Caller owns the campaign transaction and has verified the source town."""
    places = {p["id"]: p for p in db.province_details.find()}
    if resource not in load_schema_defaults()["resources"]:
        raise ValueError("Select a valid resource.")
    if origin not in places or places[origin].get("house") != house:
        raise ValueError("You no longer control this town.")
    graph, sea = roads(places)
    from game.deals import road,embargoes
    from game.customs import direct
    wars=embargoes()
    if (target not in places or places[target].get("is_sea") or places[target].get("house") in wars.get(house,())
            or not direct(places[origin],places[target],resource,wars[None])):
        raise ValueError("Destination unavailable under current commercial policies.")
    path=road(places,graph,sea,origin,target,wars)
    if fleet_id and (once or not by_sea):
        raise ValueError("Merchant fleets require a recurring sea route.")
    if by_sea:
        shipment = sea_cargo(places, naval.coastline(), origin, target, resource, amount,
                             naval.reservations() if once else Counter())
    else:
        shipment = cargo(origin, target, resource, amount, path, places)
    if once:
        stock = places[origin].get("stockpiles") or {}
        reserve(stock, shipment)
        db.province_details.update_one({"id": origin}, {"stockpiles": stock})
        db.caravans.insert_one(shipment)
        if by_sea:
            return f"Dispatched {amount:,} {resource} by sea to {places[target]['name']}."
        return f"Sent {amount:,} {resource} to {places[target]['name']} · {shipment['mounts']:,} mounts spent."
    fields = {"by_sea": by_sea, "from": origin, "to": target, "amount": amount, "resource": resource,
              "house_name": house, "owner_id": PLAYER_ID, "blocked": ""}
    same = next((r for r in db.player_trade_routes.find({"from":origin,"to":target,"owner_id":PLAYER_ID})
                 if r.get("resource")==resource and bool(r.get("by_sea"))==by_sea
                 and not r.get("fleet_id") and not r.get("per_voyage")), None)
    if same:
        if route_id and route_id != same["_id"]:
            raise ValueError("Edit the existing shipment for that resource.")
        route_id=same["_id"]
    if route_id:
        query = {"_id": route_id, "owner_id": PLAYER_ID, "from": origin}
        existing=db.player_trade_routes.find_one(query)
        if not existing: raise ValueError("That route is no longer available.")
        if existing.get("fleet_id") or existing.get("per_voyage"):
            raise ValueError("Manage this per-voyage route from Merchant Fleets.")
        db.player_trade_routes.update_one(query, fields)
        message = "Route updated for the next round trip."
    else:
        route_id = db.player_trade_routes.insert_one(fields)
        message = "Route saved for the next round trip."
    if fleet_id:
        from game.merchant_fleets import order
        return order(origin, house, dict(operation="existing_route", fleet_id=fleet_id,
                                         player_route_id=route_id))
    return message


def freight_plan(market=None, *, commit=False, logistics=None, departures=None, arrivals=None):
    """Allocate the opening reserves once, in route order. Only arrivals count as imports."""
    # Freight reserves mutate only stockpiles. Reuse the same opening census
    # as logistics, with a private inventory for the allocation pass.
    if logistics is None:
        places = {p["id"]: p for p in db.province_details.find()}
    else:
        places = {pid:dict(p,stockpiles=dict(p.get("stockpiles") or {}))
                  for pid,p in logistics.places.items()}
    graph, sea = roads(places)
    totals = defaultdict(Counter)
    lines = defaultdict(list)
    events = []
    def add(pid, key, label, amount):
        totals[pid][key] += amount
        lines[pid].append((key, label, amount))

    from game import waters
    for pid,amount in waters.tick(places,commit).items():
        add(pid,"Food","Fishing boats unloaded",amount)
    taken = set()
    trips = [dict(t) for t in db.caravans.snapshot()]
    if logistics is None:
        logistics=Logistics(places)
    if logistics is not None:
        logistics.freight_to.clear()
        for shipment in trips:
            path,step=shipment["path"],shipment.get("step",0)
            weeks=(len(path)-1-step if shipment.get("ships") else
                   max(0,sum(graph.costs.get(i,1) for i in path[step+1:])-shipment.get("elapsed",0)))
            logistics.freight_to[shipment["destination"]].append(dict(shipment, weeks_left=weeks))
    assigned = naval.busy(trips)
    coast = naval.coastline() if any(t.get("ships") for t in trips) else None
    from game import customs
    from game.deals import embargoes
    wars=embargoes()
    from game import roundtrip
    from game import merchant_fleets
    tails=forecast_routes(places,graph,sea,logistics,wars)
    merchant_fleets.tick(places,wars,coast,commit,add,departures,arrivals,events)
    _, returned = roundtrip.movement(trips,places,graph,sea,logistics,wars,assigned,coast,commit,add,events,arrivals,tails=tails)
    for trip in trips:
        if trip.get("carrier") or trip.get("merchant_fleet"):
            continue
        if logistics is None:
            logistics = Logistics()
        source, target = trip["origin"], trip["destination"]
        if target not in places or source not in places:
            continue
        if (places[target].get("house")!=trip["receiver"] or trip["receiver"] in wars.get(trip["sender"],())
                or not customs.direct(dict(places[source],house=trip["sender"]),places[target],trip["resource"],wars[None])):
            continue
        if not trip.get("ships"):
            step=trip["step"]
            # Patrol strength and transit rules stay fixed during this pass.
            pos = trip["path"][step]
            route_key = (pos,target,trip["sender"],trip["receiver"],bool(trip.get("aid")))
            if route_key not in tails:
                tails[route_key] = customs.path(places,graph,sea,pos,target,trip["sender"],wars,wars[None],
                    risk_for=lambda x,y:(3 if trip.get("aid") else 8)*logistics.known_risk(x,y,trip["sender"],trip["receiver"]))
            tail = tails[route_key]
            if not tail:
                continue
            if tail[1:2] != trip["path"][step+1:step+2]:
                trip["elapsed"] = 0
            if tail!=trip["path"][step:]:
                trip["path"]=trip["path"][:step]+tail
                if commit:
                    db.caravans.update_one({"_id":trip["_id"]},{"path":trip["path"],"elapsed":trip.get("elapsed",0)})
        if any(places.get(pid, {}).get("siege") for pid in trip["path"][trip["step"]:trip["step"]+2]):
            continue
        if trip.get("ships"):
            if blockaded(trip, places, coast, logistics):
                escort=sum(f["count"] for f in coast.state["fleets"] if f["position"]==source)
                blocks=waters.known_guards(coast,trip["sender"],escort,trip["path"][trip["step"]:trip["step"]+2])
                pos=trip["path"][trip["step"]]
                route=waters.route(coast,pos,target,blocks)
                if not route:
                    if commit:
                        for key in trip["path"][trip["step"]:trip["step"]+2]:
                            waters.obstructed(blocks.get(key,[]),trip["sender"],db.campaign.find_one()["turn"]+WEEK)
                    continue
                trip["path"]=trip["path"][:trip["step"]]+([source] if pos==source else [])+route+[target]
                if commit:
                    db.caravans.update_one({"_id":trip["_id"]},{"path":trip["path"],"elapsed":trip.get("elapsed",0)})
        elif step+1<len(trip["path"]):
            elapsed = travel.advance(trip, tail, places)
            if elapsed:
                if commit:
                    db.caravans.update_one({"_id":trip["_id"]},{"elapsed":elapsed})
                continue
            contents={trip["resource"]:trip["amount"]}
            logistics.intercept_goods(*trip["path"][step:step+2],trip["sender"],contents,commit,trip["receiver"],trip)
            if not contents[trip["resource"]]:
                if commit:
                    db.caravans.delete_one({"_id":trip["_id"]})
                continue
            if contents[trip["resource"]]!=trip["amount"]:
                trip["amount"]=contents[trip["resource"]]
                if commit:
                    db.caravans.update_one({"_id":trip["_id"]},{"amount":trip["amount"]})
        step = trip["step"] + 1
        if step < len(trip["path"]) - 1:
            if commit:
                db.caravans.update_one({"_id": trip["_id"]}, {"step": step, "elapsed": 0})
            continue
        naval.assign(assigned,trip,-1)
        key, amount = trip["resource"], trip["amount"]
        if target in places and places[target].get("house") == trip["receiver"]:
            if commit and trip.get("peace"):
                peace=trip["peace"]
                token=peace["key"]
                row=db.peace_deliveries.find_one({"_id":token}) or {}
                delivered=row.get("amount",0)+amount
                db.peace_deliveries.update_one({"_id":token},{"amount":delivered},upsert=True)
                remember(trip["receiver"],trip["sender"],"Delivered peace reparations",
                         15*min(1,delivered/peace["total"]),db.campaign.find_one()["turn"]+WEEK,104)
            if commit and trip.get("support"):
                customs.delivered(trip,db.campaign.find_one()["turn"]+WEEK)
            if commit and "deal_gold" in trip:
                from game.commerce import delivery
                delivery(trip,db.campaign.find_one()["turn"]+WEEK)
            if trip.get("aid") and commit:
                from game.loyalty import adjust, severe
                turn = db.campaign.find_one()["turn"] + WEEK
                remember(trip["receiver"],trip["sender"],"Delivered emergency food" if key=="Food" else "Delivered emergency supplies",20,turn,156)
                recipient = db.houses.find_one({"name":trip["receiver"]})
                if recipient and recipient.get("overlord_id"):
                    sender = db.houses.find_one({"name":trip["sender"]})
                    if sender and sender["id"] == recipient["overlord_id"]:
                        starving = severe([places[target]])
                        adjust(recipient, 10 if starving else 4,
                               "Famine relief" if starving and key=="Food" else f"{key} aid", turn,
                               regional=True, cooldown=8)
            if arrivals is not None:
                arrivals.append(trip)
            add(target, key, "Import from " + places.get(source, {}).get("name", source), amount)
        else:
            if source in places and places[source].get("house") == trip["sender"]:
                add(source, key, "Returned shipment", amount)
            if not trip["automatic"]:
                events.append(("alert", "Delivery canceled after a change of ownership.", source, "trade"))
        if commit:
            db.caravans.delete_one({"_id": trip["_id"]})

    roundtrip.market_departures(market,list(db.player_trade_routes.find()),places,graph,sea,wars,assigned,coast,
                               logistics,commit,add,departures,events,returned)
    return dict(totals), lines, events
