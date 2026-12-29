"""Physical storage is shared by all goods. Planning and settlement use the same forecast."""
from math import floor
from game.economy import normalize_building_states
from game.rules import load_buildings,load_schema_defaults
from game.storage import db

PER_TIER = 10000
DISPOSAL = 500
AI_EXPORT_MAX = 500


def town_tier(place):
    housing = {b["name"]:b["tier"] for b in load_buildings() if b["class"]=="housing"}
    completed = {b["name"] for b in normalize_building_states(place)
                 if b["status"] in ("finished","upgrading")}
    # Legacy towns may have a flat building list with no Housing record.
    legacy = bool(not place.get("buildings_state") and place.get("buildings"))
    return max([int(legacy),*(housing.get(name,0) for name in completed)])


def capacity(place):
    from game.naval import ready
    return PER_TIER*(town_tier(place)+int(ready(place)))


def used(stock):
    return sum(max(0,n) for n in stock.values())


def policy(place):
    saved = place.get("storage_policy") or {}
    if saved.get("owner")!=place.get("house"):
        return {}
    return dict(saved.get("limits",{}))


def excess_rules(town):
    saved = town.get("storage_policy") or {}
    return dict(saved.get("exports",{})) if saved.get("owner")==town.get("house") else {}


def room(place, good):
    stock = place.get("stockpiles") or {}
    maximum = capacity(place)
    limits = policy(place)
    return _room(stock,good,maximum-used(stock),limits.get(good,maximum))


def _room(stock,good,free,limit):
    space = min(free,limit-max(0,stock.get(good,0)))
    return max(0,floor(space))+max(0,-stock.get(good,0))


def order(pid, owner, form):
    town = db.province_details.find_one({"id":pid,"house":owner})
    good = form.get("resource")
    if not town or town.get("is_sea") or good not in load_schema_defaults()["resources"]:
        raise ValueError("Select a resource in your settlement.")
    limits = policy(town)
    exports = excess_rules(town)
    action = form.get("operation")
    if action=="limit":
        raw = form.get("limit","").strip()
        if raw:
            if not raw.isdecimal() or len(raw)>9 or int(raw)>capacity(town):
                raise ValueError("Enter a whole limit between zero and the settlement capacity.")
            limits[good] = int(raw)
        else:
            limits.pop(good,None)
        message = f"{good} storage limit updated."
    elif action=="export":
        if "limit" in form:
            raw=form["limit"].strip()
            if not raw.isdecimal() or len(raw)>9 or int(raw)>capacity(town):
                raise ValueError("Choose how much to keep in the settlement.")
            limits[good]=int(raw)
        from game.caravans import roads
        from game.world import build_land_only_path
        target = form.get("destination")
        raw = form.get("amount","")
        places = {p["id"]:p for p in db.province_details.find()}
        dest = places.get(target,{})
        if target==pid or dest.get("house")!=owner or dest.get("is_sea"):
            raise ValueError("Choose another town you own.")
        if not raw.isdecimal() or len(raw)>9 or int(raw)<1:
            raise ValueError("Set a positive weekly shipping maximum.")
        graph,sea = roads(places)
        if not build_land_only_path(graph,pid,target,sea):
            raise ValueError("No land route to that town.")
        exports[good] = dict(destination=target,amount=int(raw))
        message = f"Excess {good} will go to {dest['name']} by caravan."
    elif action=="stop_export":
        exports.pop(good,None)
        message = f"Stopped sending excess {good}."
    else:
        raise ValueError("Choose a storage order.")
    db.province_details.update_one({"id":pid},{"storage_policy":dict(owner=owner,limits=limits,exports=exports)})
    return message


def forecast(town, net, incoming, trace=None):
    stock = town.get("stockpiles") or {}
    # Pool weekly activity before dropping remainders. Fractions cannot reserve
    # shared space, ship to another town or accumulate into next week's goods.
    for good, change in net.items():
        net[good] = floor(change)
    cap = capacity(town)
    limits = policy(town)
    lost = {}
    # Protect retained stock even after a downgrade. Only new gains may be turned away.
    retained = {k:max(0,n+min(0,net.get(k,0))) for k,n in stock.items()}
    space = max(0,cap-used(retained))
    gains = {}
    for good,change in net.items():
        if change<=0:
            continue
        # Food deficits become hunger, never a debt carried into the next tick.
        debt = 0 if good=="Food" else min(0,stock.get(good,0))
        growth = max(0,change+debt)
        available = max(0,limits.get(good,cap)-retained.get(good,0))
        gains[good] = min(growth,available)
        lost[good] = growth-gains[good]
    # Unload arriving cargo first, then food and fuel, then smaller stockpiles.
    priority = lambda k: (k not in ("Food","Wood"),k!="Food",retained.get(k,0),k)
    for good in sorted(gains,key=priority):
        unload = min(space,gains[good],max(0,floor(incoming.get(good,0))))
        gains[good] -= unload
        space -= unload
    for good in sorted(gains,key=priority):
        keep = min(space,gains[good])
        space -= keep
        lost[good] += gains[good]-keep
    # Per-good limits are disposal targets. Excess can occupy spare space
    # until it is shipped or removed, but cannot crowd out other new goods.
    for good in sorted(lost,key=priority):
        temporary = min(space,lost[good])
        space -= temporary
        lost[good] -= temporary
        if lost[good]>0:
            net[good] -= lost[good]
            if trace is not None:
                trace.add(good,"Storage limit · not stored",-lost[good])
    return dict(removed={},lost={k:v for k,v in lost.items() if v>0})


def trim_excess(town,net,storage,trace=None,committed=None):
    """Use one shared weekly allowance after consumption and overflow shipments."""
    limits = policy(town)
    stock = town.get("stockpiles") or {}
    excess = {g:floor(stock.get(g,0)+net.get(g,0)-limit-(committed or {}).get(g,0)) for g,limit in limits.items()}
    budget = DISPOSAL
    for good in sorted(excess,key=lambda g:(-excess[g],g)):
        n = min(budget,excess[good])
        if n<=0:
            break
        net[good] = net.get(good,0)-n
        storage["removed"][good] = n
        budget -= n
        if trace is not None:
            trace.add(good,"Above storage limit · discarded",-n)


def manage(towns, reports, graph, incoming):
    """Plan same-house relief before clearing excess stock. Recheck actual freight on dispatch."""
    from game.world import build_land_only_path
    from game.caravans import UNITS_PER_MOUNT, mount_cost
    home = {t["id"]:t for t in towns if not t.get("occupation") and not t.get("siege")}
    roads = {pid:set(graph.get(pid,())) & home.keys() for pid in home}
    goods = load_schema_defaults()["resources"]
    caps = {pid:capacity(t) for pid,t in home.items()}
    # Only incoming commitments change during this house's export planning.
    space = {pid:caps[pid]-used(t.get("stockpiles") or {}) for pid,t in home.items()}
    current_limits = {pid:policy(t) for pid,t in home.items()}
    def limit(pid,good):
        share = {"Food":.32,"Wood":.19,"Stone":.12,"Mounts":.10}.get(good,.07)
        return min(caps[pid],max(int(caps[pid]*share),reports[pid]["targets"].get(good,0)))

    for pid,town in home.items():
        cap = caps[pid]
        stock = town.get("stockpiles") or {}
        report = reports[pid]
        net = {g:report["production"].get(g,0)-report["use"].get(g,0) for g in goods}
        # Continue managing limits after a housing upgrade or a successful export.
        if not policy(town) and (not cap or max(used(stock),used(stock)+sum(net.values()))<cap*.8):
            continue
        limits = {g:limit(pid,g) for g in goods} if cap else {}
        exports = {}
        crowded = used(stock)>cap*.9
        mount_floor = report["targets"].get("Mounts",0)
        mounts = max(0,floor(stock.get("Mounts",0)+min(0,net["Mounts"])-mount_floor))
        # Forecast shared overflow with the new limits and no disposal yet.
        planned = dict(town,storage_policy=dict(owner=town["house"],limits=limits))
        lost = forecast(planned,net,{})["lost"]
        candidates = []
        for good in limits:
            excess = floor(lost.get(good,0)+max(0,stock.get(good,0)+net[good]-limits[good]))
            if excess<=0:
                continue
            if good!="Mounts" and not mounts:
                continue
            choices = []
            for dest,other in home.items():
                if dest==pid or not caps[dest]:
                    continue
                peer = reports[dest]
                draw = peer["use"].get(good,0)-peer["production"].get(good,0)
                held = (other.get("stockpiles") or {}).get(good,0)+incoming[dest,good]
                # Cover the local reserve or four weeks of net consumption first.
                goal = max(peer["targets"].get(good,0),4*draw)
                urgent = held<goal
                if crowded and peer["use"].get(good,0):
                    goal = max(goal,limit(dest,good)//2)
                goal = min(goal,limit(dest,good))
                if goal <= held:
                    continue
                available = _room(other.get("stockpiles") or {},good,space[dest],
                                  current_limits[dest].get(good,caps[dest]))
                need = min(floor(goal-held),available-incoming[dest,good])
                if need<=0:
                    continue
                path = build_land_only_path(roads,pid,dest,{})
                if path:
                    choices.append((urgent,held<=0,-len(path),need,dest,goal))
            if choices:
                urgent,empty,distance,need,dest,goal = max(choices)
                priority = (urgent,good=="Food",empty,good=="Wood",distance)
                candidates.append((priority,good,dest,goal,min(need,excess,AI_EXPORT_MAX)))
        for priority,good,dest,goal,amount in sorted(candidates,reverse=True):
            if good!="Mounts":
                amount = min(amount,mounts*UNITS_PER_MOUNT)
            if amount<=0:
                continue
            exports[good] = dict(destination=dest,amount=amount,goal=goal,automatic=True,
                                 reserve=report["targets"].get(good,0),mount_floor=mount_floor)
            incoming[dest,good] += amount
            mounts -= mount_cost(amount,good)
        settings = dict(owner=town["house"],limits=limits,exports=exports)
        if settings!=town.get("storage_policy"):
            db.province_details.update_one({"id":pid},{"storage_policy":settings})


def send_excess(town, net, storage, logistics, reserved, trace=None, committed=None, arrivals=None):
    """Plan overflow after consumption and normal freight, before disposal. Commit only on a weekly tick."""
    rules = excess_rules(town)
    if not rules:
        return
    automatic = town.get("house") not in logistics.controlled
    from game.caravans import cargo, UNITS_PER_MOUNT
    from game import roundtrip
    from game.world import build_land_only_path
    places = logistics.places
    source = town["id"]
    sea = {pid:p.get("is_sea") for pid,p in places.items()}
    limits = policy(town)
    stock = town.get("stockpiles") or {}
    lost = storage["lost"]
    status = storage["export_status"] = {}
    shipments = storage["shipments"] = []
    used_routes=set()
    # Pay transport before evaluating any surplus mounts themselves.
    committed=committed or {}
    arrivals=arrivals or {}
    ordered = sorted(rules)
    for good in sorted(ordered,key=lambda g:g=="Mounts"):
        rule = rules[good]
        if automatic != rule.get("automatic",False):
            continue
        target = rule["destination"]
        dest = places.get(target,{})
        if dest.get("house")!=town["house"] or dest.get("is_sea") or target==source:
            status[good] = "Paused · Choose another town you own."
            continue
        if town.get("occupation") or dest.get("occupation"):
            status[good] = "Paused during occupation."
            continue
        closing = stock.get(good,0) + net.get(good,0)
        rejected = lost.get(good,0)
        # Legacy rules without a personal limit use rejected shared overflow only.
        keep=max(limits.get(good,closing),rule.get("reserve",0))
        excess=closing+rejected-keep-committed.get(good,0)-arrivals.get(good,0)
        n=min(rule["amount"],floor(max(0,excess)))
        if automatic:
            n = min(n,floor(closing+rejected-rule["reserve"]))
        if n<=0:
            status[good] = "Waiting for excess."
            continue
        if target not in reserved:
            incoming = dict(dest.get("stockpiles") or {})
            for trip in logistics.freight_to.get(target,()):
                key = trip["resource"]
                incoming[key] = incoming.get(key,0)+trip["amount"]
            reserved[target] = dict(dest,stockpiles=incoming)
        receiving = reserved[target]
        n = min(n,room(receiving,good))
        if automatic:
            n = min(n,floor(rule["goal"]-receiving["stockpiles"].get(good,0)))
        if n<=0:
            status[good] = "Waiting for storage at destination."
            continue
        vehicle=roundtrip.current(source,target,places)
        if target in used_routes or roundtrip.busy(source,target,places) or roundtrip.busy(target,source,places):
            status[good]="Waiting for reusable carrier."
            continue
        if good!="Mounts" and not vehicle:
            mounts = floor(stock.get("Mounts",0)+net.get("Mounts",0))
            mounts -= rule.get("mount_floor",0)+committed.get("Mounts",0)
            n = min(n,mounts*UNITS_PER_MOUNT)
            if n<=0:
                status[good] = "Waiting for mounts."
                continue
        graph = logistics.graph
        if automatic:
            allowed = {pid for pid,p in places.items() if p.get("house")==town["house"]
                       and not p.get("siege") and not p.get("occupation")}
            graph = {pid:set(graph.get(pid,())) & allowed for pid in allowed}
        if hasattr(logistics,"rules"):
            from game import customs
            path=customs.path(places,graph,sea,source,target,town["house"],{},logistics.rules)
        else:
            path = build_land_only_path(graph,source,target,sea)
        try:
            avail={g:max(0,floor(v+net.get(g,0))) for g,v in stock.items()}
            avail[good]=n
            avail["Mounts"]=max(0,floor(stock.get("Mounts",0)+net.get("Mounts",0))-rule.get("mount_floor",0)-committed.get("Mounts",0))
            if good=="Mounts": avail["Mounts"]=max(0,floor(closing+rejected)-rule.get("reserve",0))
            plan=roundtrip.prepare(source,target,places,path,[dict(resource=good,amount=n,excess=True)],avail,force_land=True)
            from game.calendar import WEEK
            trip=dict(next(roundtrip.lines(plan,db.campaign.find_one()["turn"]+WEEK)),_roundtrip_plan=plan)
            n=trip["amount"]
        except ValueError as exc:
            status[good] = str(exc)
            continue
        trip["excess"] = True
        used_routes.add(target)
        shipments.append(trip)
        incoming = receiving["stockpiles"]
        incoming[good] = incoming.get(good,0)+n
        # Newly rejected goods have already been deducted from net by forecast().
        salvaged = min(n,rejected)
        if salvaged:
            lost[good] -= salvaged
            if not lost[good]:
                del lost[good]
        net[good] = net.get(good,0)+salvaged-n
        if trip["mounts"]:
            net["Mounts"] = net.get("Mounts",0)-trip["mounts"]
        if trace is not None:
            if salvaged:
                trace.add(good,"Storage limit · not stored",salvaged)
            trace.add(good,"Excess to "+dest["name"],-n)
            trace.add("Mounts","Caravan to "+dest["name"],-trip["mounts"])
        status[good] = f"Scheduled · {n:,} {good} · {trip['mounts']} mounts"
