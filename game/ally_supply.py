"""Player-ordered military aid. A shipment spends stock once, at departure."""
from collections import Counter
from game import sea_supply, travel
from game.player import PLAYER_ID
from game.storage import db
from game.world import get_house_relation
from game.conflicts import comrades

GOODS = ("Food","Wood","Planks","Metal","Tools")


def allied(owner, recipient):
    relation = get_house_relation(owner,recipient)
    return relation in ("ally","vassal") or (relation=="neutral" and comrades(owner,recipient))


def options(net, source):
    origin = net.places[source]
    owner = origin["house"]
    shipping = sea_supply.Shipping(net.places)
    free = shipping.capacity(source) if source in shipping.ports[owner] else 0
    rows = []
    if origin.get("siege") or origin.get("occupation"):
        return rows,0
    for h in db.houses.find():
        recipient = h["name"]
        if recipient == owner or not allied(owner,recipient):
            continue
        destinations = [(pid,None,p["name"]+" depot") for pid,p in net.places.items()
                        if p.get("house")==recipient and not p.get("is_sea")
                        and not p.get("occupation") and not p.get("siege")]
        destinations += [(a["pid"],key,a["name"]+" (field army)") for key,a in net.armies.items()
                         if a["owner"]==recipient and not a.get("embarked")]
        for dst,key,label in destinations:
            routes = []
            path = net.route(owner,source,dst)
            if path:
                routes.append(("Road",max(1,travel.points(path,net.places)),path,None))
            if free:
                for port in shipping.ports[recipient]:
                    if not key and port != dst:
                        continue
                    sea = shipping.passage(source,port)
                    tail = [port] if port==dst else net.route(recipient,port,dst)
                    if sea and tail:
                        routes.append(("Sea via "+net.places[port]["name"],
                                       len(sea)-1+travel.points(tail,net.places),sea,port))
            for mode,eta,path,port in routes:
                rows.append(dict(recipient=recipient,army=key,destination=dst,label=label,
                                 route=mode,eta=eta,path=path,port=port,
                                 token=f"{h['id']}|{key or ''}|{dst}|{port or ''}"))
    from game import camps
    for camp in db.military_camps.find():
        rows.extend(camps.routes(net,source,shipping,camp))
    return sorted(rows,key=lambda r:(r["recipient"],not r["army"],r["label"],r["eta"])),free


def dispatch(source, form):
    from game.logistics import Logistics
    origin = db.province_details.find_one({"id":source})
    if not origin or origin.get("is_sea") or not db.houses.find_one(
            {"owner_id":PLAYER_ID,"name":origin["house"]}):
        raise ValueError("Choose your own settlement.")
    net = Logistics()
    rows,capacity = options(net,source)
    route = next((r for r in rows if r["token"]==form.get("destination")),None)
    if not route:
        raise ValueError("That route is no longer available. Check your alliance, ports and ships.")
    stock = dict(origin.get("stockpiles") or {})
    cargo = {}
    for good in GOODS:
        try:
            amount = int(form.get(good) or 0)
        except (ValueError,TypeError):
            raise ValueError("Send whole amounts only.")
        if amount < 0 or amount > max(0,stock.get(good,0)):
            raise ValueError("Check your available "+good+" stock.")
        if amount:
            cargo[good] = amount
    if not cargo:
        raise ValueError("Choose supplies to send.")
    if route["port"] and sum(cargo.values()) > capacity:
        raise ValueError(f"Available ship capacity is {capacity:,}.")
    send(net, source, route, cargo, sea_supply.Shipping(net.places))
    return f"Supplies dispatched to {route['recipient']} · {route['label']} · about {route['eta']} weeks."


def send(net, source, route, cargo, shipping):
    origin = net.places[source]
    owner = origin["house"]
    stock = dict(origin["stockpiles"])
    for good,amount in cargo.items():
        stock[good] -= amount
    if route["port"]:
        trip = shipping.voyage(owner,route["path"],cargo,route["army"])
    else:
        trip = dict(owner=owner,path=route["path"],step=0,army=route["army"],cargo=cargo)
    trip.update(aid_for=route["recipient"],aid_label=route["label"],aid_home=source)
    db.province_details.update_one({"id":source},{"stockpiles":stock})
    if route.get("camp"):
        trip.update(camp=route["camp"],site=route["destination"])
    db.military_freight.insert_one(trip)


def credit(trip, goods, turn):
    from game.strategy import remember
    recipient = trip["aid_for"]
    donor = trip["owner"]
    amount = sum(goods.values())
    if amount <= 0:
        return
    key = donor+"|"+recipient
    prev = db.aid_deliveries.find_one({"_id":key}) or {}
    total = amount + (prev.get("total",0) if turn-prev.get("turn",0)<364 else 0)
    history = [r for r in prev.get("history",[]) if r["turn"]>turn-84]
    history.append(dict(turn=turn,food=goods.get("Food",0),ships=trip.get("ships",0)))
    db.aid_deliveries.update_one({"_id":key},dict(turn=turn,total=total,history=history,
        donor=donor,recipient=recipient,cargo=dict(goods),destination=trip["aid_label"]),upsert=True)
    if total>=25:
        remember(recipient,donor,"Supplied our armies",min(10,int(total//25)),turn,52)


def depot(pid, goods, owner, commit):
    if not commit or not +goods:
        return
    row = db.aid_depots.find_one({"_id":pid}) or {}
    stores = Counter(row.get("stores",{}) if row.get("owner")==owner else {})
    stores.update(goods)
    db.aid_depots.update_one({"_id":pid},dict(owner=owner,stores=dict(stores)),upsert=True)


def road_target(field, trip, here):
    recipient = trip["aid_for"]
    owner = trip["owner"]
    if trip.get("camp"):
        town = field.places.get(trip["site"],{})
        if town.get("house")==recipient and not town.get("occupation") and not town.get("siege"):
            return trip["site"],None,True
    elif allied(owner,recipient):
        army = field.armies.get(trip["army"])
        if army and not army.get("embarked") and army["owner"]==recipient:
            return army["pid"],army,True
        dst = trip["path"][-1]
        town = field.places.get(dst,{})
        if town.get("house")==recipient and not town.get("occupation") and not town.get("siege"):
            return dst,None,True
    paths = field.paths(owner,here)
    return min(paths,key=lambda p:travel.points(paths[p],field.places),default=None),None,False
