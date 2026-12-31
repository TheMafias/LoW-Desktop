"""Direct coastal legs for marching armies. One soldier or resource takes one slot."""
from collections import Counter
from math import ceil
from game import naval, travel, waters
from game.storage import db
from game.supply_range import CARRY
from game.world import military_relation


def handling(town):
    return 100 * naval.tier(town) or 25


def allowed(owner, town):
    host = town.get("house")
    return (not host or host in (owner,"Unassigned") or
            military_relation(owner,host) in ("ally","vassal","war"))


def manifest(force, units, sailing, loading, unloading):
    bill = Counter()
    for uid,n in force.items():
        bill.update({k.title():v*n for k,v in units[uid]["upkeep"].items()})
    # More provisions increase handling time. Find the first self-sufficient load.
    for weeks in range(sailing+2,CARRY+1):
        cargo = {k:round(v*weeks,8) for k,v in bill.items() if v}
        size = sum(force.values()) + ceil(round(sum(cargo.values()),8))
        load = ceil(size/loading)
        # Rations consumed before arrival no longer need unloading.
        landed = sum(force.values()) + ceil(round(sum(bill.values())*max(0,weeks-load-sailing),8))
        unload = ceil(landed/unloading)
        if load+sailing+unload <= weeks:
            return dict(size=size, cargo=cargo, load=load, sail=sailing, unload=unload,
                        weeks=load+sailing+unload, landed=landed)


def routes(net, src, owner, force, units, land_paths, key=None, destinations=None, reserves=None):
    if src not in net.ports.get(owner,()) or net.capacity(src)<sum(force.values()):
        return {}
    town = net.places[src]
    existing = db.army_supply.find_one({"_id":key}) if key else None
    stores = Counter((existing or {}).get("stores",{}))
    stock = Counter(town.get("stockpiles") or {})
    stock.subtract(reserves or {})
    speed = min(units[u].get("movement_speed",1) for u in force)
    result = {}
    for dst in (net.coast if destinations is None else destinations):
        if dst==src or dst not in net.coast or dst not in net.places:
            continue
        target = net.places[dst]
        if not allowed(owner,target) or target.get("siege"):
            continue
        path = net.passage(src,dst)
        if not path:
            continue
        trip = manifest(force,units,len(path)-1,handling(town),handling(target))
        if not trip or trip["size"]>net.capacity(src):
            continue
        if any(stock[k]+stores[k]+1e-8<n for k,n in trip["cargo"].items()):
            continue
        if dst in land_paths and ceil(travel.points(land_paths[dst],net.places)/speed)<=trip["weeks"]:
            continue
        ships = naval.load_ships(town,net.busy,trip["size"],src)
        result[dst] = dict(trip,owner=owner,origin=src,path=path,ships=sum(ships.values()),
                           ship_types=ships,phase="Loading",step=0,handled=0)
    return result


def embark(key, trip, town):
    row = db.army_supply.find_one({"_id":key}) or {}
    stock = Counter(town.get("stockpiles") or {})
    stock.update(row.get("stores",{}))
    stock.subtract(trip["cargo"])
    db.province_details.update_one({"id":town["id"]},{"stockpiles":dict(+stock)})
    db.army_supply.update_one({"_id":key},dict(stores=trip["cargo"],food=trip["cargo"].get("Food",0),
                              pid=town["id"],owner=trip["owner"]),upsert=True)


def turn_back(army, reason):
    from game.military import update_army
    v = army["voyage"]
    src = v["origin"]
    home = db.province_details.find_one({"id":src}) or {}
    supply = db.army_supply.find_one({"_id":army["army_id"]}) or {}
    size = sum(army["force"].values())+ceil(sum(supply.get("stores",{}).values()))
    path = v["path"][:v["step"]+1][::-1]
    v.update(path=path,returning=True,handled=0,phase="Sailing",step=0,landed=size,
             weeks=len(path)-1+ceil(size/handling(home)))
    update_army(army,voyage=v,attack=False,target_house=v["owner"],
                destination_province_id=src,route=[src,src],route_step=0)
    return ("alert",f"{reason}. Returning to port.",src)


def advance(army, used, target):
    """Return True only when the whole column can enter normal arrival/combat."""
    from game.military import update_army
    v = army["voyage"]
    owner,src = v["owner"],v["origin"]
    phase = v["phase"]
    if phase=="Sailing":
        coast = naval.coastline()
        escort = sum(f["count"] for f in coast.state.get("fleets",[])
                     if f["position"]==src and f["owner"]==owner)
        blocked = waters.guards(coast.state,owner,escort)
        if any(node in blocked for node in v["path"][v["step"]:v["step"]+2]):
            return False
        v["step"] += 1
        if v["step"]==len(v["path"])-1:
            v["phase"]="Unloading"
    else:
        loading = phase=="Loading"
        town = db.province_details.find_one({"id":src}) if loading else target
        pid = town["id"]
        total = v["size"] if loading else v["landed"]
        amount = min(total-v["handled"],max(0,handling(town)-used[pid]))
        used[pid] += amount
        v["handled"] += amount
        if v["handled"]>=total:
            if loading:
                v.update(phase="Sailing",handled=0)
            else:
                if v.get("returning"):
                    update_army(army,voyage=None)
                    return True
                # Empty hulls remain unavailable until the return voyage ends.
                db.military_freight.insert_one(dict(owner=owner,origin=src,path=v["path"][::-1],
                    ships=v["ships"],ship_types=v["ship_types"],step=0,army=None,cargo={},returning=True))
                update_army(army,voyage=None)
                return True
    if phase=="Sailing" or amount:
        v["weeks"]=max(1,v["weeks"]-1)
    update_army(army,voyage=v)
    return False
