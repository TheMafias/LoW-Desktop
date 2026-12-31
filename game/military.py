from game import travel
from collections import Counter
from math import ceil
from game.player import PLAYER_ID
from game.calendar import WEEK
from game.strategy import remember
from game.combat import battle, station, strength
from game.accords import occupation_guard
from game.siege import review, wall_bonus, participants, retain, can_join
from game.rules import get_int
from game.world import simulation_map
from copy import deepcopy
from game.storage import db
from game.world import build_province_adjacency, check_movement_permission, military_relation
from helpers.units_helper import load_all_units


def run_unit_training_tick():
    all_unit_defs = load_all_units()
    controlled = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    all_details = db.province_details.snapshot()
    updated = 0
    completed = 0
    events = []
    for details in all_details:
        pid = details.get("id")
        if not pid:
            continue
        units_state = details.get("units_state") if isinstance(details.get("units_state"), list) else []
        if not units_state:
            continue
        units_map = dict(details.get("units") or {})
        from game.formations import garrison,home_update,roster
        from game.economy import calculate_building_effects
        slots = calculate_building_effects(details)["benefits"].get("unit_capacity",0)
        owner = details["house"]
        local = garrison(details,owner,roster(details,owner)[1])
        queue = []
        for i,entry in enumerate(units_state):
            entry = dict(entry)
            if i>=slots:
                queue.append(entry)
                continue
            uid=entry["unit_id"]
            entry["remaining_ticks"]-=1
            if entry["remaining_ticks"]>0:
                queue.append(entry)
                continue
            units_map[uid]=units_map.get(uid,0)+100
            local.setdefault(uid,[]).extend(entry.get("homes") or [pid]*100)
            completed+=100
            if owner in controlled:
                events.append(("alert",f"Training finished in {details['name']} · 100 {all_unit_defs[uid]['name']}",pid))
        db.province_details.update_one({"id":pid},dict(units=units_map,units_state=queue,
            garrison_homes=home_update(details,owner,local)))
        updated+=1
    return {"updated": updated, "completed": completed, "events": events}


def armies(records, units):
    """Group marching stacks, including single-stack orders from older saves."""
    groups = {}
    for row in records:
        key = row.get("army_id") or row["_id"]
        groups.setdefault(key, []).append(row)
    places = None
    for key, rows in groups.items():
        army = rows[0].copy()
        force = Counter()
        army["homes"] = {}
        for row in rows:
            uid,n = row["unit_id"],row["count"]
            force[uid] += n
            towns = row.get("recruit_towns",[])[:n]
            army["homes"].setdefault(uid,[]).extend(towns+[row.get("origin_province_id") or row["route"][0]]*(n-len(towns)))
        speed = min(units.get(uid, {}).get("movement_speed", 1) for uid in force)
        if army.get("besieging"):
            # Older campaigns left the column one border short of the siege.
            army.update(current_province_id=army["route"][-1],route_step=len(army["route"])-1,movement_banked=0)
        if places is None:
            places = {p["id"]:p for p in db.province_details.snapshot()}
        path, step = army["route"], army["route_step"]
        bank = army.get("movement_banked", 0)
        remaining = max(0, travel.points(path, places, step) - bank)
        army["progress"] = bank / travel.cost(places.get(path[step+1], {})) if step+1 < len(path) else 0
        army.update(army_id=key, force=dict(force), speed=speed, weeks=ceil(remaining / max(speed, 0.1)),
                    stacks=[row["_id"] for row in rows])
        if army.get("voyage"):
            army.update(weeks=army["voyage"]["weeks"],progress=0)
        yield army


def update_army(army, **changes):
    for key in army["stacks"]:
        db.unit_movements.update_one({"_id": key}, changes)


def repatriate_guests():
    """Return stranded troops after changes of control or military access."""
    from game.formations import replace_roster,home_update
    from game.combat import relocate
    with db.transaction():
        hosts = [p["id"] for p in db.province_details.snapshot() if p.get("foreign_units")]
        for pid in hosts:
            p = db.province_details.find_one({"id":pid})
            guests = p.get("foreign_units") or []
            for owner in {g["owner_house"] for g in guests}:
                host = p.get("house")
                if host and host != "Unassigned" and military_relation(owner, host) in ("ally","vassal","neutral"):
                    continue
                home = p if owner == host else db.province_details.find_one({"house":owner, "is_sea":{"$ne":True}})
                if not home:
                    continue
                force = Counter()
                for g in guests:
                    if g["owner_house"] == owner:
                        force[g["unit_id"]] += g["count"]
                guests = [g for g in guests if g["owner_house"] != owner]
                changes = dict(foreign_units=guests)
                if owner != host:
                    changes["formations"] = replace_roster(p, owner, [])
                    changes["garrison_homes"] = home_update(p,owner,{})
                    relocate(p,owner,home["id"])
                db.province_details.update_one({"id":p["id"]}, changes)
                p.update(changes)
                if owner==host:
                    station(home["id"], dict(owner_house=owner), force)


def halt(army, reason, step=None):
    voyage = army.get("voyage")
    if voyage and voyage["step"] and not voyage.get("returning"):
        from game.troop_transport import turn_back
        return turn_back(army,reason)
    if voyage and voyage.get("returning"):
        return ("alert","Already returning to port.",voyage["origin"])
    target = db.province_details.find_one({"id":army["route"][-1]})
    members = participants(target.get("siege")) if target else {}
    if army["army_id"] in members:
        siege = retain(target["siege"],members.keys()-{army["army_id"]})
        db.province_details.update_one({"id":target["id"]},{"siege":siege})
        reason = "Withdrew from siege" if siege else "Siege lifted"
    if army.get("besieging"):
        step = len(army["route"])-2
    step = army["route_step"] if step is None else step
    pid = army["route"][step]
    province = db.province_details.find_one({"id": pid})
    if (not province or province.get("is_sea")

            or military_relation(army["owner_house"], province.get("house")) not in ("self","ally","vassal","neutral")):
        province = db.province_details.find_one({"house": army["owner_house"], "is_sea": {"$ne": True}})
    if not province:
        update_army(army, status="blocked", block_reason=reason)
        return ("alert", f"{reason}. No land available for retreat.", None)
    pid = province["id"]
    station(pid, army, army["force"])
    update_army(army, status="halted", besieging=False, current_province_id=pid, route_step=step)
    return ("alert" if army.get("owner_id") == PLAYER_ID else "news", f"{reason}. Troops stationed in {province.get('name') or pid}.", pid)


def run_unit_movement_tick():
    units = load_all_units()
    adjacency = build_province_adjacency(simulation_map())
    events = []
    advanced = arrived = fights = 0
    # Reinforcements due on the same week arrive before hostile columns.
    columns = list(armies(db.unit_movements.indexed(status="moving"), units))
    events.extend(review(columns))
    opened = set()
    controlled = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}

    def stop(army, *args):
        report = halt(army, *args)
        if army.get("owner_id") == PLAYER_ID:
            events.append(report)

    joint = {}
    handled = Counter()
    for army in sorted(columns, key=lambda col: bool(col.get("attack"))):
        owner = army["owner_house"]
        route = army["route"]
        step = army["route_step"]
        camp = db.province_details.find_one({"id":army["current_province_id"]}) or {}
        if army.get("besieging"):
            members = participants(camp.get("siege"))
            earlier = list(members)
            if (army["army_id"] not in members or camp.get("house")!=army.get("target_house")
                    or military_relation(owner,camp.get("house"))!="war"
                    or any(military_relation(owner,members[k])=="war" for k in earlier[:earlier.index(army["army_id"])])):
                stop(army,"Siege no longer permitted")
            else:
                update_army(army,current_province_id=route[-1],route_step=step,movement_banked=0)
            continue
        if camp.get("siege"):
            stop(army, "Road blocked at the encampment")
            continue
        if army.get("joint"):
            joint.setdefault(army["operation"],[]).append(army)
            continue
        if army.get("operation") and step==len(route)-1:
            continue
        independent = (owner not in controlled and army.get("owner_id")!=PLAYER_ID and
                       army.get("attack") and not army.get("operation") and
                       not (army.get("voyage") or {}).get("returning"))
        if independent:
            from game.field_command import reconsider
            reason = reconsider(army,adjacency,units,columns,controlled)
            if army.get("field_wait"):
                continue
            if reason:
                stop(army,reason)
                continue
            route,step = army["route"],army["route_step"]
            if army.get("operation") and step==len(route)-1:
                continue
        if army.get("resupply_stops"):
            from game.march_supply import check_stop
            if not check_stop(army,adjacency,units):
                if independent and army.get("attack"):
                    reason = reconsider(army,adjacency,units,columns,controlled,short=True)
                    if reason:
                        stop(army,reason,step)
                    continue
                stop(army,"Insufficient stores for the next supply stop",step)
                continue
            route,step = army["route"],army["route_step"]
        bank = army.get("movement_banked", 0) + army["speed"]
        voyage = army.get("voyage")
        if voyage:
            from game import troop_transport, sea_supply
            landing = db.province_details.find_one({"id":route[-1]})
            if voyage.get("returning"):
                if troop_transport.advance(army,handled,camp):
                    army["voyage"]=None
                    stop(army,"Transport returned",0)
                continue
            if (not landing or landing.get("house")!=army["target_house"]
                    or not troop_transport.allowed(owner,landing)
                    or (military_relation(owner,landing.get("house"))=="war")!=army["attack"]
                    or (landing.get("siege") and not (army["attack"] and can_join(owner,landing)))
                    or (voyage["phase"]=="Loading" and not sea_supply.secure(camp,owner))):
                stop(army,"Transport orders no longer valid",0)
                continue
            if not troop_transport.advance(army,handled,landing):
                advanced += 1
                continue
            bank = travel.cost(landing)
        if not route or step < 0 or step >= len(route) - 1:
            update_army(army, status="blocked", block_reason="Invalid route")
            continue
        while bank >= 1 and step + 1 < len(route):
            pid = route[step + 1]
            target = db.province_details.find_one({"id": pid})
            if not target or target.get("is_sea") or (not voyage and pid not in adjacency.get(route[step], ())):
                stop(army, "Route closed", step)
                break
            host = target.get("house")
            permitted, _ = check_movement_permission(owner, host)
            hostile = military_relation(owner, host) == "war"
            last = step + 1 == len(route) - 1
            if target.get("siege") and (not last or not hostile):
                stop(army, "Route blocked by a siege", step)
                break
            if (not permitted or (hostile and (not last or not army.get("attack", True)))
                    or (last and army.get("attack") and (not hostile or host != army["target_house"]))):
                stop(army, "Borders or relations changed", step)
                break
            cost = travel.cost(target)
            if bank < cost:
                update_army(army, route_step=step, current_province_id=route[step], movement_banked=bank)
                advanced += 1
                break
            if host and owner!=host and military_relation(owner,host)=="neutral":
                from game.accords import grievance
                grievance(host,owner,"Trespass",db.campaign.find_one()["turn"]+WEEK,True)
            bank -= cost
            step += 1
            if hostile:
                siege = target.get("siege")
                if siege and not can_join(owner,target):
                    stop(army, "Hostile army at the siege",step-1)
                    break
                if siege or (occupation_guard(target)[1] and (army.get("tactic")=="siege" or (not army.get("tactic") and target.get("walls")))):
                    remember(host,owner,"Besieged " + target["name"],-18,
                             db.campaign.find_one({"_id":"info"})["turn"]+WEEK,104,place=pid,public=True)
                    if not siege:
                        siege = dict(army=army["army_id"],attacker=owner,weeks=0,hunger=0)
                        opened.add(pid)
                    siege["members"] = dict(participants(siege))
                    siege["members"][army["army_id"]] = owner
                    db.province_details.update_one({"id":pid},{"siege":siege})
                    update_army(army,route_step=step,current_province_id=pid,movement_banked=0,besieging=True)
                    if controlled.intersection({host,*siege["members"].values()}):
                        action = "joined the siege of" if len(siege["members"])>1 else "laid siege to"
                        events.append(("alert", f"{owner} {action} {target['name']}.", pid))
                    break
                won, message = battle(army, army["force"], target, route[step-1], adjacency, units)
                update_army(army, status="victory" if won else "defeat", current_province_id=pid, route_step=step)
                if controlled.intersection((owner,host)):
                    events.append(("alert", message, pid))
                fights += 1
                break
            if not last and pid in army.get("resupply_stops",()):
                update_army(army,route_step=step,current_province_id=pid,movement_banked=0)
                advanced += 1
                break
            if last and army.get("operation"):
                update_army(army,route_step=step,current_province_id=pid,movement_banked=0)
                advanced += 1
                break
            if last:
                station(pid, army, army["force"])
                update_army(army, status="arrived", current_province_id=pid, route_step=step, movement_banked=0)
                count = sum(army["force"].values())
                if army.get("owner_id") == PLAYER_ID:
                    events.append(("alert", f"Arrival in {target.get('name') or pid} · {count} unit{'s' if count != 1 else ''}", pid))
                arrived += count
                break
        else:
            update_army(army, route_step=step, current_province_id=route[step], movement_banked=bank)
            advanced += 1
    for group in joint.values():
        from game.operations import advance
        fights += advance(group,adjacency,units,opened,controlled,events)
        advanced += len(group)
    # Resolve each established siege once, after all this week's arrivals.
    camps = {a["army_id"]:a for a in armies(db.unit_movements.find({"status":"moving","besieging":True}),units)}
    for row in db.province_details.snapshot():
        if not row.get("siege"):
            continue
        target = deepcopy(row)
        siege = target["siege"]
        pid,host = target["id"],target.get("house")
        if not siege or pid in opened:
            continue
        group = [camps[k] for k in participants(siege) if k in camps]
        if not group:
            continue
        army = group[0]
        owner = army["owner_house"]
        force = dict(sum((Counter(a["force"]) for a in group),Counter()))
        involved = bool(controlled.intersection({host,*participants(siege).values()}))
        surrender = sortie = False
        if occupation_guard(target)[1]:
            siege["weeks"] += 1
            starving = (target.get("stockpiles") or {}).get("Food", 0) <= 0
            siege["hunger"] = siege["hunger"] + 1 if starving else 0
            surrender = siege["hunger"] >= 2
            sortie = siege.get("sortie", False) and not surrender
            assault = siege.get("assault", False)
            if army.get("owner_id") != PLAYER_ID and not (surrender or sortie or assault):
                from game.campaign_ai import siege_order
                decision=siege_order(group,target,force,occupation_guard(target)[1],units,adjacency.get(pid,()))
                if decision=="withdraw":
                    stop(army,"Siege cannot be sustained")
                    db.province_details.update_one({"id":pid},{"siege":retain(siege,{m["army_id"] for m in group[1:]})})
                    continue
                siege["assault"]=decision=="assault"
            if not db.houses.find_one({"name":host,"owner_id":PLAYER_ID}):
                guard = occupation_guard(target)[1]
                if strength(guard, force, units) > strength(force, guard, units):
                    sortie = not surrender
            if not (surrender or assault or sortie):
                breached=target.get("walls") and not wall_bonus(target) and not siege.get("breach_reported")
                siege["breach_reported"]=not wall_bonus(target)
                db.province_details.update_one({"id":pid}, {"siege":siege})
                if involved and (starving or breached):
                    text = "Out of food. Surrender next week." if starving else "Walls breached."
                    events.append(("alert", f"{target['name']} · {text}", pid))
                continue
        won, message = battle(army,force,target,army["route"][-2],adjacency,units,
                              surrender=surrender,sortie=sortie,participants=group)
        for member in group:
            update_army(member,status="victory" if won else "defeat",besieging=False,
                        current_province_id=member.get("after_battle",pid))
        if involved:
            events.append(("alert",message,pid))
        fights += 1
    return dict(advanced=advanced, arrived=arrived, fights=fights, events=events)
