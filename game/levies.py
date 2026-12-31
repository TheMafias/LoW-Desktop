"""Temporary wartime troops use ordinary formations, supply and casualty records."""
from collections import Counter
from game.calendar import WEEK
from game.player import PLAYER_ID
from game.storage import db


def raise_levy(pid, owner, turn):
    town = db.province_details.find_one({"id":pid})
    if not town or town.get("house") != owner or town.get("is_sea") or town.get("occupation"):
        raise ValueError("Choose a province under your control.")
    if not db.house_relations.find_one({"house":owner,"relation":"war"}):
        raise ValueError("Emergency levies are available during war.")
    if town.get("levy_owner"):
        raise ValueError("This province has already raised its levy.")
    count = min(100, int(town.get("population",0))//10)
    if count < 1:
        raise ValueError("At least ten residents are needed to raise a levy.")
    force = Counter(town.get("units") or {})
    force["levy"] += count
    db.province_details.update_one({"id":pid},dict(units=dict(force),
        population=town["population"]-count, levy_owner=owner, levy_turn=turn, levy_unrest=1))
    return f"{town['name']} raised {count} emergency levies. Survivors return after peace."


def review(turn):
    from game.orders import disband
    from game.formations import roster
    wars = {w["house"] for w in db.house_relations.find({"relation":"war"})}
    houses = {h["name"]:h for h in db.houses.find()}
    plans = {p["_id"]:p for p in db.strategies.snapshot()}
    threats = Counter()
    from game.visibility import Intelligence
    from game.world import build_province_adjacency,simulation_map
    intel=Intelligence.current(build_province_adjacency(simulation_map()))
    for m in intel.moving:
        if m.get("attack") and m.get("target_house") and intel.sees(m["target_house"],m):
            threats[m["destination_province_id"]] += m["count"]
    for town in db.province_details.snapshot():
        if town.get("is_sea"):
            continue
        pid, name = town["id"], town.get("house")
        # Marching survivors muster out once stationed, even on foreign soil.
        owners = {g["owner_house"] for g in town.get("foreign_units",[]) if g["unit_id"]=="levy"}
        if (town.get("units") or {}).get("levy"):
            owners.add(name)
        for owner in owners - wars:
            current = db.province_details.find_one({"id":pid})
            armies,free = roster(current,owner)
            for group in armies + [dict(force=free)]:
                n = group["force"].get("levy",0)
                if n:
                    disband(db.province_details.find_one({"id":pid}),owner,
                            [("levy",None,n)],group.get("id"))
        if town.get("levy_owner"):
            change = (dict(levy_unrest=min(20,1+(turn-town["levy_turn"])//(4*WEEK)))
                      if town["levy_owner"] in wars else dict(levy_owner=None,levy_turn=None,levy_unrest=0))
            db.province_details.update_one({"id":pid},change)
            continue
        h = houses.get(name)
        if not h or name not in wars or h.get("owner_id")==PLAYER_ID or town.get("occupation"):
            continue
        plan = plans.get(h["id"],{})
        guard = plan.get("assessment",{}).get("towns",{}).get(pid,{}).get("guard",{})
        soldiers = sum((town.get("units") or {}).values())
        danger = town.get("siege") or threats[pid] > soldiers or (
            guard.get("risk",0)>=4 and soldiers < guard.get("target",100))
        if danger and town.get("population",0)>=10 and (not town.get("hunger_weeks") or town.get("siege")):
            raise_levy(pid,name,turn)
