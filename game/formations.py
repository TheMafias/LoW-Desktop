"""Stationed armies earmark troops in the province totals used by upkeep and combat."""
from collections import Counter
import secrets

from game.storage import db


def origins(force, homes, fallback):
    """One town per surviving unit. Old saves only know the last station."""
    result = {}
    for uid,n in force.items():
        known = [town or fallback for town in (homes or {}).get(uid,[])[:n]]
        if n>0:
            result[uid] = known+[fallback]*(n-len(known))
    return result


def garrison(place,house,free):
    return origins(free,place.get("garrison_homes",{}).get(house),place["id"])


def home_update(place,house,homes):
    saved = dict(place.get("garrison_homes",{}))
    saved[house] = {uid:pids for uid,pids in homes.items() if pids}
    return saved


def redistribute(source,target,desired):
    # Keep existing assignments first, then take the oldest available units.
    for uid in source.keys() | target.keys():
        members = target.get(uid,[])
        pool = source.get(uid,[])
        n = desired.get(uid,0)
        target[uid] = (members+pool)[:n]
        source[uid] = (members+pool)[n:]


def roster(place, house):
    if place.get("house") == house:
        free = Counter(place.get("units") or {})
    else:
        free = Counter()
        for group in place.get("foreign_units") or []:
            if group["owner_house"] == house:
                free[group["unit_id"]] += group["count"]
    armies = []
    for army in place.get("formations", []):
        if army["owner_house"] != house:
            continue
        remaining = free & Counter(army["force"])
        if remaining:
            armies.append(dict(army, force=dict(remaining),homes=origins(remaining,army.get("homes"),place["id"])))
            free.subtract(remaining)
    return armies, dict(+free)


def replace_roster(place, house, armies):
    return [a for a in place.get("formations", []) if a["owner_house"] != house] + armies


def detach(army, force):
    return dict(id=army["army_id"], name=army["army_name"], owner_house=army["owner_house"], force=force,
                homes=origins(force,army.get("homes"),army.get("origin_province_id") or army.get("current_province_id")))


def organize(place, house, form, catalogue):
    armies, free = roster(place, house)
    local = garrison(place,house,free)
    key = form.get("army_id")
    army = next((a for a in armies if a["id"] == key), None)
    if key and not army:
        raise ValueError("This army is no longer here.")
    if army and form.get("release"):
        redistribute(local,army["homes"],{})
        armies.remove(army)
        stores = db.army_supply.find_one({"_id":key})
        if stores:
            cargo=stores.get("stores",{"Food":stores.get("food",0)})
            if cargo:
                if place["house"]==house:
                    stock=Counter(place.get("stockpiles") or {})
                    stock.update(cargo)
                    db.province_details.update_one({"id":place["id"]},{"stockpiles":dict(stock)})
                else:
                    db.military_freight.insert_one(dict(owner=house,army=None,path=[place["id"]],step=0,cargo=cargo))
            db.army_supply.delete_one({"_id":key})
        message = f'{army["name"]} returned to the garrison.'
    else:
        name = (form.get("army_name") or "").strip()[:40] or f'{place["name"]} Guard'
        # Province totals include every formation. Transfers only change allocations.
        peer_id = form.get("partner")
        peer = next((other for other in armies if other["id"]==peer_id),None)
        if peer_id and (not peer or not army or army==peer):
            raise ValueError("Choose another army stationed in this town.")
        pool = Counter(peer["force"] if peer else free)
        if army:
            pool.update(army["force"])
        force = {}
        for uid in catalogue:
            count = int(form.get("force_" + uid) or 0)
            if count < 0 or count > pool[uid]:
                raise ValueError("Only unassigned troops at this location can join.")
            if count:
                force[uid] = count
        if not force:
            raise ValueError("Keep at least one unit, or disband the army.")
        if peer:
            remainder = pool-Counter(force)
            if not remainder:
                raise ValueError("Leave at least one unit in the other army.")
            peer["force"] = dict(remainder)
        if any(a is not army and a["name"].casefold() == name.casefold() for a in armies):
            raise ValueError("Choose another army name.")
        if not army:
            army = dict(id=secrets.token_hex(12), owner_house=house)
            armies.append(army)
        redistribute(peer["homes"] if peer else local,army.setdefault("homes",{}),force)
        army.update(name=name, force=force)
        message = f'{name} · {sum(force.values())} unit{"s" if sum(force.values())!=1 else ""} stationed in {place["name"]}.'
    db.province_details.update_one({"id": place["id"]}, {"formations": replace_roster(place, house, armies),
        "garrison_homes":home_update(place,house,local)})
    return message
