from game.player import PLAYER_ID
from game.caravans import save_order
from game.formations import roster, replace_roster, garrison, home_update, origins
from game.bulletin import command_category
import datetime
import secrets
from game.economy import (
    dismantle_weeks,
    build_building_index,
    calculate_building_effects,
    normalize_building_states,
    parse_tax_rate,
    normalize_resource_key,
)
from game.rules import clamp, get_int, load_buildings, load_schema_defaults
from game.world import simulation_map
from game.storage import db, record_id
from game.world import (
    army_routes,
    build_province_adjacency,
    get_house_relation,
)
from helpers.units_helper import load_all_units

RECRUITS_PER_UNIT = 100


def disband(place,house,selection,army_id=None, *, desert=False):
    """Remove a validated batch and credit each unit's recruitment town once."""
    from collections import Counter
    from game.formations import organize
    groups,free = roster(place,house)
    army = next((a for a in groups if a["id"]==army_id),None)
    if army_id and not army:
        raise ValueError("This army is no longer stationed here.")
    pool = army["homes"] if army else garrison(place,house,free)
    returning,removed = Counter(),Counter()
    for uid,pid,n in selection:
        towns = pool.get(uid,[])
        if n<1 or n>len(towns) or (pid and towns.count(pid)<n):
            raise ValueError("The roster has changed. Review the available troops.")
        for _ in range(n):
            home = pid or towns[0]
            towns.remove(home)
            returning[home] += 1
        removed[uid] += n
    if not removed:
        raise ValueError("Choose at least one unit to disband.")
    if desert:
        returning.clear()  # Deserters leave service without organized repatriation.
    towns = {pid:db.province_details.find_one({"id":pid}) for pid in returning}
    if any(not town or town.get("is_sea") for town in towns.values()):
        raise ValueError("A recruitment town is missing. No troops were disbanded.")
    changes = {}
    if army:
        army["force"] = dict(Counter(army["force"])-removed)
        if army["force"]:
            changes["formations"] = replace_roster(place,house,groups)
        else:
            organize(place,house,dict(army_id=army_id,release=True),{})
            changes["garrison_homes"] = home_update(place,house,garrison(place,house,free))
    else:
        changes["garrison_homes"] = home_update(place,house,pool)
    if place["house"]==house:
        changes["units"] = dict(Counter(place["units"])-removed)
    else:
        guests = []
        for row in place.get("foreign_units",[]):
            if row["owner_house"]==house:
                uid = row["unit_id"]
                n = min(removed[uid],row["count"])
                removed[uid] -= n
                row = dict(row,count=row["count"]-n)
            if row["count"]:
                guests.append(row)
        changes["foreign_units"] = guests
    db.province_details.update_one({"id":place["id"]},changes)
    for pid,n in returning.items():
        db.province_details.update_one({"id":pid},{"population":towns[pid].get("population",0)+n})
    summary = ", ".join(f"{towns[pid]['name']} +{n:,}" for pid,n in returning.items())
    return f"Troops returned home · {summary}"


def build_command_result(status, message):
    return {"status": status, "message": message}


def apply_house_command(command, province_ids, resources, building_by_name, building_by_class_tier, adjacency=None, sea_map=None, turn=None, *, march_plan=None, operation=None):
    command_type = command.get("command_type")
    payload = command.get("payload") if isinstance(command.get("payload"), dict) else {}
    province_id = command.get("province_id")
    if not province_id:
        return build_command_result("failed", "Missing province id.")
    if province_ids and province_id not in province_ids:
        return build_command_result("failed", "Province not found on map.")
    details = db.province_details.find_one({"id": province_id}) or {}
    if not details:
        return build_command_result("failed", "Province details not found.")
    house_name = command.get("house_name")
    if house_name and details.get("house") != house_name and command_type not in ("march", "move_unit"):
        return build_command_result("failed", "House no longer controls the province.")

    if details.get("occupation") and command_type in ("train_unit", "build_start", "build_upgrade", "build_dismantle"):
        return build_command_result("failed", "Secure the occupation before recruiting or changing buildings.")
    if command_type == "transfer":
        house = db.houses.find_one({"name": house_name, "owner_id": PLAYER_ID})
        if not house or details.get("house") != house_name or details.get("is_sea"):
            return build_command_result("failed", "This estate is no longer under your control.")
        target = payload.get("destination")
        resource = payload.get("resource")
        amount = payload.get("amount")
        receiver = db.province_details.find_one({"id": target, "house": house_name})
        if not receiver or target == province_id or target not in province_ids or receiver.get("is_sea"):
            return build_command_result("failed", "Select another province of the same house.")
        try:
            return build_command_result("completed", save_order(province_id, house_name, target, resource, amount, once=True))
        except ValueError as exc:
            return build_command_result("failed", str(exc))

    if command_type == "set_tax_rate":
        tax_rate = parse_tax_rate(payload.get("tax_rate"))
        tax_rate = int(round(clamp(tax_rate, 0, 100)))
        db.province_details.update_one(
            {"id": province_id},
            {"tax_rate": tax_rate},
            upsert=True,
        )
        return build_command_result("completed", f"Tax rate set to {tax_rate}%.")

    if command_type == "trade_route":
        to_id = payload.get("to_id")
        resource = payload.get("resource")
        amount = get_int(payload.get("amount"), 0)
        if not to_id or not resource or amount <= 0:
            return build_command_result("failed", "Trade route payload missing destination, resource, or amount.")
        if to_id == province_id:
            return build_command_result("failed", "Trade route destination must differ from origin.")
        if province_ids and to_id not in province_ids:
            return build_command_result("failed", "Trade route destination not found.")
        if resources and resource not in resources:
            return build_command_result("failed", "Trade route resource is not valid.")
        try:
            return build_command_result("completed", save_order(province_id, house_name, to_id, resource, amount))
        except ValueError as exc:
            return build_command_result("failed", str(exc))

    if command_type == "trade_route_remove":
        route_id = payload.get("route_id")
        if not route_id:
            return build_command_result("failed", "Trade route selection is required.")
        try:
            route_obj_id = record_id(route_id)
        except Exception:
            return build_command_result("failed", "Invalid trade route selection.")
        route = db.player_trade_routes.find_one({"_id": route_obj_id})
        if not route:
            return build_command_result("failed", "Trade route not found.")
        if route.get("owner_id") != command.get("owner_id"):
            return build_command_result("failed", "Trade route owner mismatch.")
        if route.get("from") != province_id:
            return build_command_result("failed", "Only the origin province may remove this route.")
        db.player_trade_routes.delete_one({"_id": route_obj_id})
        return build_command_result("completed", "Trade route removed.")

    if command_type in ("build_start", "build_upgrade", "build_dismantle"):
        building_name = payload.get("building_name")
        if not building_name:
            return build_command_result("failed", "Building name is required.")
        if building_name not in building_by_name:
            return build_command_result("failed", "Unknown building name.")
        if building_by_name[building_name].get("class")=="port":
            from game.naval import validate_port
            try:
                validate_port(province_id, details, command_type == "build_dismantle")
            except ValueError as exc:
                return build_command_result("failed", str(exc))
        states = normalize_building_states(details)

        if command_type == "build_start":
            if building_by_name[building_name].get("class")=="port" and (building_name!="Port" or any(building_by_name.get(s["name"],{}).get("class")=="port" for s in states)):
                return build_command_result("failed","Upgrade the existing port one tier at a time.")
            if any(item.get("name") == building_name for item in states):
                return build_command_result("failed", "Building already exists in the province.")
            states.append({"name": building_name, "status": "construction"})
            db.province_details.update_one(
                {"id": province_id},
                {"buildings_state": states, "buildings": [item["name"] for item in states]},
                upsert=True,
            )
            return build_command_result("completed", f"Construction started for {building_name}.")

        if command_type == "build_upgrade":
            entry = next((item for item in states if item.get("name") == building_name), None)
            if not entry:
                return build_command_result("failed", "Building not found in the province.")
            if entry.get("status") != "finished":
                return build_command_result("failed", "Building is already under construction or upgrading.")
            building = building_by_name.get(building_name)
            b_class = building.get("class")
            tier = building.get("tier")
            if not b_class or not isinstance(tier, (int, float)):
                return build_command_result("failed", "Building cannot be upgraded.")
            next_building = building_by_class_tier.get((b_class, int(tier) + 1))
            if not next_building:
                return build_command_result("failed", "No higher tier building is available.")
            entry["status"] = "upgrading"
            db.province_details.update_one(
                {"id": province_id},
                {"buildings_state": states, "buildings": [item["name"] for item in states]},
                upsert=True,
            )
            return build_command_result("completed", f"Upgrade started toward {next_building.get('name', building_name)}.")

        if command_type == "build_dismantle":
            entry = next((item for item in states if item["name"] == building_name), None)
            if not entry or entry["status"] != "finished":
                return build_command_result("failed", "Only finished buildings can be deconstructed.")
            weeks = dismantle_weeks(building_by_name[building_name])
            entry.update(status="dismantling", remaining_ticks=weeks)
            db.province_details.update_one({"id":province_id}, {"buildings_state":states})
            return build_command_result("completed", f"Deconstruction started for {building_name}. No refund.")

    if command_type == "train_unit":
        unit_id = payload.get("unit_id")
        count = get_int(payload.get("count"), 1)
        if not unit_id or count < 1:
            return build_command_result("failed", "Unit type and count are required.")
        all_unit_defs = load_all_units()
        unit_def = all_unit_defs.get(unit_id)
        if unit_id=="levy":
            return build_command_result("failed", "Use the wartime levy order.")
        if not unit_def:
            return build_command_result("failed", f"Unknown unit type: {unit_id}.")
        building_effects = calculate_building_effects(details)
        unit_capacity = get_int(building_effects.get("benefits", {}).get("unit_capacity"), 0)
        if unit_capacity <= 0:
            return build_command_result("failed", "This province has no Barracks. Build one before training units.")
        units_state = details.get("units_state") if isinstance(details.get("units_state"), list) else []
        # Capacity limits simultaneous training. The weekly tick advances the queue in order.
        waiting = len(units_state) >= unit_capacity
        source = unit_def["prerequisite"]
        recruits = 0 if source else count * RECRUITS_PER_UNIT
        troops = dict(details.get("units") or {})
        pool = garrison(details,house_name,roster(details,house_name)[1])
        if source and len(pool.get(source,[])) < 100*count:
            return build_command_result("failed",f"Requires {100*count} unassigned {all_unit_defs[source]['name']}.")
        population = get_int(details.get("population"), 0)
        if population < recruits:
            return build_command_result("failed", f"Training needs {recruits:,} residents. Only {population:,} available.")
        training_ticks = get_int(unit_def.get("training_time_ticks"), 1)
        stock = details.get("stockpiles") or {}
        for key, each in unit_def.get("training_cost", {}).items():
            resource = normalize_resource_key(key)
            total = count * each
            if stock.get(resource, 0) < total:
                return build_command_result("failed", f"Training needs {total:,} {resource} in local reserves.")
            stock[resource] -= total
        for _ in range(count):
            homes = pool[source][:100] if source else [province_id]*100
            if source:
                troops[source] -= 100
                pool[source] = pool[source][100:]
            units_state.append(dict(unit_id=unit_id,count=1,source=source,homes=homes,
                remaining_ticks=training_ticks,training_id=secrets.token_hex(10)))
        if "training_priority" in command:
            from game.recruitment import priority
            for job in units_state[-count:]:
                job["training_priority"] = command["training_priority"]
            units_state.sort(key=priority)
        db.province_details.update_one({"id":province_id},dict(units_state=units_state,
            stockpiles=stock,population=population-recruits,units=troops,
            garrison_homes=home_update(details,house_name,pool)))
        if waiting:
            return build_command_result("completed",f"Queued {100*count} {unit_def['name']} for training.")
        return build_command_result("completed",f"Training {100*count} {unit_def['name']} · {training_ticks} weeks.")

    if command_type == "disband_unit":
        unit_id = payload.get("unit_id")
        count = get_int(payload.get("count"), 1)
        if not unit_id or count < 1:
            return build_command_result("failed", "Unit type and count are required.")
        try:
            message = disband(details,house_name,[(unit_id,None,count)],payload.get("army_id"))
        except ValueError as exc:
            return build_command_result("failed",str(exc))
        return build_command_result("completed",message)

    if command_type in ("move_unit", "march"):
        force = payload.get("force") if command_type == "march" else {
            payload.get("unit_id"): payload.get("count")}
        target = payload.get("to_province_id")
        catalogue = load_all_units()
        if not isinstance(force, dict) or not force or any(uid not in catalogue or not isinstance(n, int) or n < 1
                            for uid, n in force.items()):
            return build_command_result("failed", "Select at least one available unit.")
        if not house_name or not db.houses.find_one({"name": house_name, "owner_id": command.get("owner_id")}):
            return build_command_result("failed", "You no longer command this house.")
        formations, free = roster(details, house_name)
        army = next((a for a in formations if a["id"] == payload.get("army_id")), None)
        if command.get("owner_id") == PLAYER_ID and (not army or force != army["force"]):
            return build_command_result("failed", "Form an army or review its changed roster before marching.")
        here = details.get("house") == house_name
        stationed = details.get("units") or {}
        visitors = details.get("foreign_units") or []
        available = stationed if here else {f["unit_id"]: f["count"] for f in visitors
                                            if f.get("owner_house") == house_name}
        if any(n > available.get(uid, 0) for uid, n in force.items()):
            return build_command_result("failed", "Not enough troops remain at the starting province.")
        if adjacency is None:
            adjacency = build_province_adjacency(simulation_map())
        land = db.province_details.snapshot()
        planned = march_plan and (operation or command.get("owner_id")!=PLAYER_ID)
        if not planned or (payload.get("by_sea") and command_type=="march"):
            paths = army_routes(province_id, house_name, adjacency,
                                {p["id"]: p.get("is_sea") for p in land},
                                {p["id"]: p.get("house") for p in land}, militia="militia" in force)
            path = paths.get(target)
        stops = []
        if planned:
            path,stops = march_plan
            if (path[0]!=province_id or path[-1]!=target or
                    any(y not in adjacency.get(x,()) for x,y in zip(path,path[1:]))):
                return build_command_result("failed","Supply route changed.")
        voyage = None
        if payload.get("by_sea") and command_type=="march":
            from game import troop_transport, sea_supply
            net = sea_supply.Shipping({p["id"]:p for p in land})
            voyage = troop_transport.routes(net,province_id,house_name,force,catalogue,paths,
                                            army["id"] if army else None,[target]).get(target)
            if not voyage:
                return build_command_result("failed","Sea route, ships or provisions unavailable. Review the march.")
            path = [province_id,target]
        if not path:
            return build_command_result("failed", "No permitted route. Check borders and diplomacy.")
        destination = next((p for p in land if p["id"] == target),None)
        if not destination:
            return build_command_result("failed", "Destination unavailable.")
        enemy = get_house_relation(house_name, destination.get("house")) == "war"
        if enemy and destination.get("siege"):
            from game.siege import can_join
            if not can_join(house_name,destination):
                return build_command_result("failed","Hostile besiegers prevent joining this siege.")
        if command_type == "march" and (payload.get("target_house") != destination.get("house")
                                        or payload.get("attack") != enemy):
            return build_command_result("failed", "Ownership or diplomacy changed. Review the march.")
        if army:
            homes = army["homes"]
        else:
            pool = garrison(details,house_name,free)
            homes = origins(force,pool,province_id)
            for uid,n in force.items():
                pool[uid] = pool.get(uid,[])[n:]
        if here:
            for uid, n in force.items():
                stationed[uid] -= n
                if not stationed[uid]:
                    del stationed[uid]
            changes = {"units": stationed}
        else:
            for visitor in visitors:
                if visitor.get("owner_house") == house_name:
                    visitor["count"] -= force.get(visitor["unit_id"], 0)
            changes = {"foreign_units": [v for v in visitors if v["count"] > 0]}
        if army:
            formations.remove(army)
            changes["formations"] = replace_roster(details, house_name, formations)
        else:
            changes["garrison_homes"] = home_update(details,house_name,pool)
        db.province_details.update_one({"id": province_id}, changes)
        # One record per unit type preserves existing upkeep and old save support.
        army_id = army["id"] if army else command.get("_id") or secrets.token_hex(12)
        if voyage:
            troop_transport.embark(army_id,voyage,details)
        for uid, n in force.items():
            db.unit_movements.insert_one(dict(operation=operation,voyage=voyage,resupply_stops=stops,
                army_id=army_id, army_name=army["name"] if army else None, recruit_towns=homes[uid], unit_id=uid, count=n, owner_house=house_name,
                owner_id=command.get("owner_id"), origin_province_id=province_id,
                current_province_id=province_id, destination_province_id=target,
                route=path, route_step=0, movement_banked=0, status="moving",
                attack=enemy, tactic=payload.get("tactic"), target_house=destination.get("house"), created_at=datetime.datetime.utcnow()))
        action = "Attacking" if enemy else "Marching to"
        return build_command_result("completed", f"{action} {destination.get('name') or target} · {sum(force.values())} units.")

    return build_command_result("failed", "Unknown command type.")


def withdraw_visitors(ally, hosts, *, town=None, only=None):
    """Start non-hostile return marches for named armies and loose visiting troops."""
    name = ally["name"]
    places = {p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
    owners = {pid:p.get("house") for pid,p in places.items()}
    graph = build_province_adjacency(simulation_map())
    leaving, blocked = 0, []
    for pid, place in places.items():
        if owners[pid] not in hosts or (town and pid!=town):
            continue
        groups, free = roster(place, name)
        if not groups and not free:
            continue
        paths = army_routes(pid, name, graph, {}, owners)
        target = next((key for key in paths if owners[key] == name and not places[key].get("siege")), None)
        if not target:
            blocked.append(place["name"])
            continue
        if free:
            groups.append(dict(force=free))
        for group in groups:
            if only is not None and group.get("id",f"visitors:{pid}:{name}") not in only:
                continue
            result = apply_house_command(dict(command_type="march", house_name=name, province_id=pid,
                owner_id=ally.get("owner_id"), payload=dict(army_id=group.get("id"), force=group["force"],
                    to_province_id=target, target_house=name, attack=False)), set(places), [], {}, {}, adjacency=graph)
            if result["status"] != "completed":
                blocked.append(place["name"])
                break
            leaving += sum(group["force"].values())
    return leaving, blocked


def run_house_command_tick(turn=None):
    queued = list(db.house_commands.find({"status": "queued"}).sort("created_at", 1))
    counts = {"processed": len(queued), "completed": 0, "failed": 0}
    if not queued:
        return counts
    # Resolve priority changes within a town without moving unrelated orders.
    from game.recruitment import priority
    slots = {}
    for i,cmd in enumerate(queued):
        if cmd["command_type"] == "train_unit":
            slots.setdefault(cmd["province_id"],[]).append(i)
    for indices in slots.values():
        ranked = sorted((queued[i] for i in indices), key=priority)
        for i,cmd in zip(indices,ranked):
            queued[i] = cmd
    map_doc = simulation_map()
    province_ids = {
        province.get("id")
        for province in map_doc.get("provinces", [])
        if isinstance(province, dict) and province.get("id")
    }
    defaults = load_schema_defaults()
    resources = defaults.get("resources", [])
    if not isinstance(resources, list):
        resources = []
    buildings = load_buildings()
    building_by_name, building_by_class_tier = build_building_index(buildings)
    # Pre-build adjacency and sea map once for move_unit pathfinding
    adjacency = build_province_adjacency(map_doc)
    sea_map = {d.get("id"): d.get("is_sea", False) for d in db.province_details.find({}, {"_id": 0, "id": 1, "is_sea": 1}) if d.get("id")}
    for command in queued:
        processed_at = datetime.datetime.utcnow()
        result = apply_house_command(command, province_ids, resources, building_by_name, building_by_class_tier, adjacency=adjacency, sea_map=sea_map, turn=turn)
        status = result.get("status", "failed")
        if status == "completed":
            counts["completed"] += 1
        else:
            counts["failed"] += 1
        if command.get("owner_id") == PLAYER_ID:
            counts.setdefault("events", []).append((
                "order" if status == "completed" else "alert",
                result.get("message") or status, command.get("province_id"),
                command_category(command.get("command_type") or "")))
        db.house_commands.update_one(
            {"_id": command["_id"]},
            {
                "status": status,
                "result_message": result.get("message", ""),
                "processed_at": processed_at,
            },
        )
    return counts
