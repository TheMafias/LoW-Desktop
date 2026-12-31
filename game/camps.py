"""Shared rally stores. Each new site gets its own convoy destination."""
from collections import Counter
from game import ally_supply, conflicts, march_supply, sea_supply, travel
from game.storage import db
from game.supply_range import CARRY


def open_site(op, land):
    site = op["path"][0]
    if not db.military_camps.find_one({"operation":op["_id"]}):
        db.military_camps.insert_one(dict(operation=op["_id"], site=site,
            host=land[site]["house"], leader=op["leader"], stores={}))


def close(op):
    camp = db.military_camps.find_one({"operation":op["_id"]})
    if camp:
        town = db.province_details.find_one({"id":camp["site"]}) or {}
        if town.get("house")==camp["host"] and not town.get("occupation"):
            ally_supply.depot(camp["site"], Counter(camp["stores"]), camp["host"], True)
        db.military_camps.delete_one({"_id":camp["_id"]})


def secure(camp, places):
    town = places.get(camp["site"], {})
    return town.get("house")==camp["host"] and not town.get("siege") and not town.get("occupation")


def receive(field, trip, goods, commit):
    if not commit:
        field.camp_arrivals[trip["camp"]].update(goods)
        return
    camp = db.military_camps.find_one({"_id":trip["camp"]})
    if camp:
        stock = Counter(camp["stores"])
        stock.update(goods)
        db.military_camps.update_one({"_id":camp["_id"]}, {"stores":dict(stock)})
    else:
        ally_supply.depot(trip["site"], goods, trip["aid_for"], True)


def issue(field, commit):
    from game.diplomacy import treaty
    for camp in db.military_camps.find():
        stock = Counter(camp["stores"])
        if not commit:
            stock.update(field.camp_arrivals[camp["_id"]])
        if not secure(camp, field.places) or not stock:
            continue
        op = db.operations.find_one({"_id":camp["operation"]})
        if not op or op["phase"]!="Gathering":
            continue
        leader, enemy = op["leader"], op["enemy"]
        pact = treaty(leader, enemy)
        if pact.get("relation")!="war" or pact.get("since")!=op["since"]:
            continue
        own, foes = conflicts.sides(leader, enemy, pact)
        rows = [(a["stores"], march_supply.upkeep(a["force"],field.units))
                for a in field.armies.values() if a["pid"]==camp["site"]
                and not a.get("embarked") and a["owner"] not in foes
                and (a["owner"] in own or ally_supply.allied(leader,a["owner"]))]
        # Cover this week's meal before filling any reserve. Split scarce rations by need.
        for good in stock:
            for week in range(1,CARRY+2):
                if stock[good]<=0:
                    break
                gaps = [(bag,max(0,week*bill[good]-bag[good])) for bag,bill in rows]
                total = sum(n for _,n in gaps)
                if total:
                    taken = min(stock[good],total)
                    for bag,n in gaps:
                        if n:
                            bag[good] += taken*n/total
                    stock[good] -= taken
        if commit:
            db.military_camps.update_one({"_id":camp["_id"]},{"stores":dict(+stock)})


def routes(net, source, shipping, camp):
    owner = net.places[source]["house"]
    dst, host = camp["site"], camp["host"]
    if not secure(camp,net.places):
        return
    label = net.places[dst]["name"]+" military camp ("+camp["leader"]+")"
    def option(mode, eta, path, port=None):
        return dict(recipient=host, army=None, destination=dst, label=label,
                    route=mode, eta=eta, path=path, port=port, camp=camp["_id"],
                    token=f"camp|{camp['_id']}|{port or ''}")
    path = [source] if source==dst else net.route(owner,source,dst)
    if path:
        yield option("Road",max(1,travel.points(path,net.places)),path)
    if source in shipping.ports[owner] and shipping.capacity(source):
        for port in shipping.ports[host]:
            if port==source:
                continue
            sea = shipping.passage(source,port)
            tail = [port] if port==dst else net.route(host,port,dst)
            if sea and tail:
                yield option("Sea via "+net.places[port]["name"],
                             len(sea)-1+travel.points(tail,net.places),sea,port)


def provision(op, group, own, net, units):
    """Send spare AI stock, counting goods already on the way only once."""
    from game.logistics import Logistics
    from game.field import local_budget
    camp = db.military_camps.find_one({"operation":op["_id"]})
    need = Counter()
    for army in group:
        bill = march_supply.upkeep(army["force"],units)
        bag = (db.army_supply.find_one({"_id":army["army_id"]}) or {}).get("stores",{})
        need.update({k:max(0,(CARRY+1)*v-bag.get(k,0)) for k,v in bill.items()})
    need.subtract(camp["stores"])
    for trip in db.military_freight.indexed(camp=camp["_id"]):
        need.subtract(trip["cargo"])
    if not +need:
        return
    field = Logistics({p["id"]:p for p in db.province_details.snapshot()})
    shipping = sea_supply.Shipping(field.places)
    offers = []
    for pid,p in field.garrisons.items():
        owner = p.get("house")
        plan = net.plans.get(owner,{})
        if (owner not in own or owner in net.controlled or pid in net.threats or
                plan.get("emergency") or p.get("siege") or p.get("occupation") or p.get("hunger_weeks")):
            continue
        report = plan.get("assessment",{}).get("towns",{}).get(pid)
        if not report:
            continue
        spare = Counter(p.get("stockpiles") or {})
        local_budget(p,spare,units)
        spare.subtract(report.get("targets",{}))
        if not (+spare & +need):
            continue
        route = min(routes(field,pid,shipping,camp),key=lambda r:r["eta"],default=None)
        if route:
            offers.append((route["eta"],pid,route,spare))
    for eta,pid,route,spare in sorted(offers):
        capacity = shipping.capacity(pid) if route["port"] else float("inf")
        cargo = {}
        for k in ally_supply.GOODS:
            n = int(min(capacity,need[k],spare[k]))
            if n>0:
                cargo[k] = n
                capacity -= n
        if cargo:
            ally_supply.send(field, pid, route, cargo, shipping)
            need.subtract(cargo)
        if not +need:
            break
