"""Shared port facilities and sea routes."""
from collections import Counter
from game.storage import db
from game import waters

RULES=waters.RULES
SHIPS=RULES["ships"]
CAPACITY=SHIPS["trade"]["cargo"]
# Geometry for relocating shipments from the old ring.
SIDE=6
SIZE=SIDE*4


def perimeter(i, radius):
    side, offset = divmod(i % SIZE, SIDE)
    x = (2 * offset / SIDE - 1) * radius
    dx, dy = [(x, -radius), (radius, x), (-x, radius), (-radius, -x)][int(side)]
    return dict(x=.5 + dx, y=.5 + dy)


class Coast(dict):
    def __init__(self,state):
        self.state=state
        self.nodes=state.get("nodes",{})
        super().__init__(state.get("ports",{}))


def coastline():
    return Coast(waters.chart_snapshot())


def ocean(coast):
    return [dict(s,regen=waters.regeneration(s),maximum=RULES["reserve"]) for s in coast.nodes.values()]


def tier(place):
    # Same eligibility as normalize_building_states, without allocating a
    # normalized copy of every building for a single port lookup.
    states=place.get("buildings_state")
    if isinstance(states,list) and states:
        level=0
        for state in states:
            if isinstance(state,dict):
                rank=PORT_LEVEL.get(state.get("name"),0)
                if rank>level and state.get("status") not in ("construction","dismantling"):
                    level=rank
        return level
    legacy=place.get("buildings")
    return max((PORT_LEVEL.get(n,0) for n in legacy if isinstance(n,str)),default=0) if isinstance(legacy,list) else 0


PORT_LEVEL={"Port":1,**{f"Tier {i} Port":i for i in range(2,6)}}
PORTS=set(PORT_LEVEL)


def ready(place):
    return tier(place)>0


def jobs(place):
    queue=place.get("shipbuilding") or []
    return [queue] if isinstance(queue,dict) else queue


def yard(place):
    level=tier(place)
    orders=jobs(place)
    return dict(level=level,jobs=orders,slots=level*RULES["yards_per_tier"],
                limit=level*RULES["capacity_per_tier"],used=sum(place.get("fleet",{}).values())+len(orders))


def sea_paths(coast,origin):
    if origin not in coast:return {}
    start=waters.access(coast.state,origin)
    blocks={}
    if any(f["blockade"] for f in coast.state["fleets"]):
        owner=db.province_details.find_one({"id":origin})["house"]
        escort=sum(f["count"] for f in coast.state["fleets"] if f["position"]==origin)
        blocks=waters.known_guards(coast,owner,escort)
    return waters.paths(coast.nodes,start,blocks)


def passage(coast,origin,target):
    if origin==target or origin not in coast or target not in coast:
        return []
    route=waters.to_port(coast.state,sea_paths(coast,origin),target)
    return [origin]+route+[target] if route else []


# The original key stays valid for existing fleets, construction and voyages.
MERCHANTS = tuple(sorted((k for k,s in SHIPS.items() if "cargo" in s),
                         key=lambda k: SHIPS[k]["cargo"], reverse=True))


def assign(counts, trip, change=1):
    if not trip.get("ships") or trip.get("carrier_secondary") or trip.get("merchant_fleet"):
        return
    origin = trip.get("carrier_home",trip["origin"])
    counts[origin] += change * trip["ships"]
    for kind,n in (trip.get("ship_types") or {"trade":trip["ships"]}).items():
        counts[origin,kind] += change*n


def merchants(place):
    fleet = place.get("fleet", {})
    return sum(fleet.get(k,0) for k in MERCHANTS)


def holds(place, assigned=None, origin=None):
    fleet = place.get("fleet", {})
    return [SHIPS[k]["cargo"] for k in MERCHANTS
            for _ in range(fleet.get(k,0) - (assigned.get((origin or place.get("id"),k),0) if assigned else 0))]


def affordable_merchant(stock, reserves, budget, surplus=None):
    """Choose the largest affordable hold with 26 weeks of upkeep in reserve."""
    for kind in MERCHANTS:
        spec = SHIPS[kind]
        initial = first_bill(spec)
        if budget >= spec["gold"] and all(
            stock.get(good,0) >= reserves.get(good,0) + 26*spec["upkeep"].get(good,0)
            + max(initial.get(good,0), spec["materials"].get(good,0)
                  - max(0,(surplus or {}).get(good,0))*(spec["weeks"]-1))
            for good in spec["materials"].keys() | spec["upkeep"].keys()
        ):
            return kind
    return None


def load_ships(place, assigned, amount, origin=None):
    """Fewest hulls first, using the smallest suitable final hold."""
    fleet = place.get("fleet", {})
    available = {k:fleet.get(k,0)-assigned.get((origin or place.get("id"),k),0) for k in MERCHANTS}
    chosen = Counter()
    while amount > 0:
        options = [k for k in MERCHANTS if available[k]>0]
        if not options:
            raise ValueError(f"Insufficient trade ships. Available cargo space: {sum(holds(place,assigned,origin)):,}.")
        kind = next((k for k in reversed(options) if SHIPS[k]["cargo"]>=amount),options[0])
        chosen[kind] += 1
        available[kind] -= 1
        amount -= SHIPS[kind]["cargo"]
    return dict(chosen)


def troop_reservations(counts):
    seen=set()
    for stack in db.unit_movements.indexed(status="moving"):
        if stack.get("voyage") and stack["army_id"] not in seen:
            assign(counts,stack["voyage"])
            seen.add(stack["army_id"])


def physical_busy(trips):
    counts=Counter()
    for t in trips:
        if t.get("merchant_fleet") and not t.get("carrier_secondary"):
            t=dict(t); t.pop("merchant_fleet",None)
        assign(counts,t)
    troop_reservations(counts)
    for t in db.military_freight.snapshot():
        assign(counts,t)
    return counts

def reservations():
    """Return a private counter so a planner can reserve hulls locally."""
    from game.storage import tick_cache
    memo = tick_cache("assigned hulls", "caravans", "unit_movements", "military_freight", "merchant_fleets", "province_details")
    if "busy" not in memo:
        memo["busy"] = busy(db.caravans.snapshot())
    return memo["busy"].copy()


def busy(trips):
    # All assigned hulls are unavailable to independent shipping, even docked.
    from game.merchant_fleets import reserved
    counts = reserved()
    for t in trips:
        assign(counts,t)
    troop_reservations(counts)
    for t in db.military_freight.snapshot():
        assign(counts,t)
    return counts


def validate_port(pid, place, dismantle=False):
    if pid not in coastline():
        raise ValueError("Only coastal towns can build a port.")
    if dismantle and (place.get("shipbuilding") or any(place.get("fleet", {}).values())):
        raise ValueError("Finish construction and retire your ships before dismantling the port.")


def first_bill(spec):
    return {g:(n+spec["weeks"]-1)//spec["weeks"] for g,n in spec["materials"].items()}


def next_bill(job):
    # Missing terms mean the order was prepaid, including pre-update queues.
    total = job.get("materials", {})
    left = job["weeks"]
    duration = job.get("duration",left)
    # Difference of cumulative payments keeps the last week's total exact.
    return {g:n*left//duration - n*(left-1)//duration for g,n in total.items()}


def shipyard_plan(place, stock):
    """Reserve complete installments in queue order, including parallel slots."""
    available = Counter(stock)
    for job in jobs(place)[:yard(place)["slots"]]:
        due = next_bill(job)
        short = {g:n-available[g] for g,n in due.items() if available[g]<n}
        if not short:
            available.subtract(due)
        yield job,due,short


def ship_order(pid, owner, kind, retire, *, queue=False):
    from game.treasury import post_gold
    place = db.province_details.find_one({"id": pid, "house": owner})
    validate_port(pid, place)
    if not place or not ready(place) or place.get("occupation") or place.get("siege"):
        raise ValueError("A secure, completed port is required.")
    spec = SHIPS.get(kind)
    if not spec:
        raise ValueError("Choose a ship type.")
    fleet = place.get("fleet", {})
    if retire:
        away = busy(db.caravans.find())[pid,kind] if kind in MERCHANTS else 0
        state=waters.get()
        if kind not in MERCHANTS:
            away=sum(b["count"] for b in state["boats"]+state["fleets"]
                     if b["home"]==pid and b["kind"]==kind and b["position"]!=pid)
        if fleet.get(kind, 0) <= away:
            raise ValueError("No available ship to retire.")
        fleet[kind] -= 1
        db.province_details.update_one({"id": pid}, {"fleet": fleet})
        place["fleet"]=fleet
        waters.synchronize(state,{pid:place})
        waters.save(state)
        return "Ship retired."
    facilities=yard(place)
    if facilities["used"]>=facilities["limit"]:
        raise ValueError("Fleet capacity reserved. Upgrade the port or retire a ship.")
    waiting = len(facilities["jobs"])>=facilities["slots"]
    if waiting and not queue:
        raise ValueError("The shipyard is busy.")
    house = db.houses.find_one({"name": owner})
    stock = place.get("stockpiles", {})
    if house.get("treasury", 0) < spec["gold"]:
        raise ValueError(f"Requires {spec['gold']} gold.")
    job = dict(kind=kind,weeks=spec["weeks"])
    if kind in MERCHANTS:
        job.update(materials=spec["materials"],duration=spec["weeks"])
    else:
        for resource, amount in spec["materials"].items():
            if stock.get(resource, 0) < amount:
                raise ValueError(f"Requires {amount} {resource}.")
            stock[resource] -= amount
    post_gold(house, -spec["gold"], spec["name"] + " Â· " + place["name"])
    db.province_details.update_one({"id": pid}, dict(stockpiles=stock,
        shipbuilding=facilities["jobs"]+[job]))
    return spec["name"] + (" queued." if waiting else " commissioned.")


def advance_shipyards():
    from game.player import PLAYER_ID
    events = []
    controlled = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    for place in db.province_details.snapshot():
        orders=jobs(place)
        if not orders or place.get("siege") or place.get("occupation") or not ready(place):
            continue
        orders=[dict(job) for job in orders]
        fleet=dict(place.get("fleet",{}))
        stock = dict(place.get("stockpiles",{}))
        for job,due,short in shipyard_plan(dict(place,shipbuilding=orders),stock):
            if short:
                continue
            for good,n in due.items():
                stock[good] -= n
            job["weeks"]-=1
            if job["weeks"]<=0:
                kind=job["kind"]
                fleet[kind]=fleet.get(kind,0)+1
                if place["house"] in controlled:
                    events.append(("news",f"{place['name']} launched a {SHIPS[kind]['name'].lower()}.",place["id"]))
        db.province_details.update_one({"id":place["id"]},dict(shipbuilding=[j for j in orders if j["weeks"]>0],fleet=fleet,stockpiles=stock))
    state=waters.get()
    if state:
        waters.synchronize(state,{p["id"]:p for p in db.province_details.snapshot()})
        waters.save(state)
    return events

def fishing_plan(place,report,plan,issue,catalog):
    """Forecast the extra boat's net food after travel, competition and upkeep."""
    if place.get("occupation") or place.get("siege"):
        return False
    ai=RULES["ai"]
    spec=SHIPS["fish"]
    if not ready(place):
        return False
    facilities=yard(place)
    fish=place.get("fleet",{}).get("fish",0)
    pending=sum(j["kind"]=="fish" for j in facilities["jobs"])
    if (facilities["used"]>=facilities["limit"] or len(facilities["jobs"])>=facilities["slots"]):
        return False
    stock=place.get("stockpiles",{})
    food=stock.get("Food",0)
    use=report["use"].get("Food",0)
    horizon=ai["lookahead"]
    deficit=max(use-report.get("annual_output",{}).get("Food",0)/horizon,
                (report["targets"].get("Food",0)-food)/ai["food_weeks"])
    if report.get("first",{}).get("Food",999)<=ai["food_weeks"]:
        deficit=max(deficit,use)
    if deficit<=0 or food<spec["upkeep"]["Food"]*ai["reserve_weeks"]:
        return False
    owner=db.houses.find_one({"name":place["house"]})
    if owner["treasury"]<plan["budget"]["reserve"]+spec["gold"]:
        return False
    for good,n in spec["materials"].items():
        if stock.get(good,0)<n+report["targets"].get(good,0)+spec["upkeep"].get(good,0)*ai["reserve_weeks"]:
            return False
    state=waters.chart_snapshot()
    coast=state.get("ports",{}).get(place["id"])
    if not state or coast not in state["nodes"]:
        return False
    blocked=waters.guards(state,place["house"])
    inbound=waters.paths(state["nodes"],waters.access(state,place["id"]),blocked)
    if not inbound:
        return False
    rivals=Counter(b["target"] for b in state["boats"])
    rivals[coast]+=pending
    gain,_=waters.best(state["nodes"],{k:[place["id"]]+path for k,path in inbound.items()},inbound,rivals,RULES["cargo"])
    gain-=spec["upkeep"]["Food"]
    if gain<ai["minimum_gain"] or (fish+pending)*gain>=deficit:
        return False
    ship_order(place["id"],place["house"],"fish",False)
    return True
