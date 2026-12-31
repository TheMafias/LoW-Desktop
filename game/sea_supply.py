"""Military shipping shares the ocean, blockades and idle merchant hulls with trade."""
from collections import Counter, defaultdict

from game import naval, waters
from game.storage import db


def secure(town, owner):
    return (town and town.get("house") == owner and not town.get("siege")
            and not town.get("occupation") and naval.ready(town))


class Shipping:
    def __init__(self, places):
        self.places = places
        self.coast = naval.coastline()
        self.busy = naval.busy(db.caravans.find())
        self.ports = defaultdict(list)
        self.routes = {}
        self.aid = {r["_id"]:r["stores"] for r in db.aid_depots.find()
                    if places.get(r["_id"],{}).get("house")==r["owner"]}
        for pid in self.coast:
            town = places.get(pid)
            if town and secure(town, town.get("house")):
                self.ports[town["house"]].append(pid)

    def capacity(self, src):
        return sum(naval.holds(self.places[src], self.busy, src))

    def passage(self, src, dst):
        if (src, dst) not in self.routes:
            owner = self.places[src]["house"]
            escort = sum(f["count"] for f in self.coast.state.get("fleets", [])
                         if f["position"] == src and f["owner"] == owner)
            blocks = waters.known_guards(self.coast, owner, escort)
            start, end = self.coast[src], self.coast[dst]
            route = None if start in blocks else waters.paths(self.coast.nodes, start, blocks).get(end)
            self.routes[src, dst] = [src] + route + [dst] if route else []
        return self.routes[src, dst]

    def links(self, owner, sources):
        for src in self.ports.get(owner, ()):
            if src not in sources or not self.capacity(src):
                continue
            for dst in self.ports[owner]:
                if src != dst:
                    path = self.passage(src, dst)
                    if path:
                        yield src, dst, path

    def voyage(self, owner, path, cargo, key):
        src = path[0]
        chosen = naval.load_ships(self.places[src], self.busy, sum(cargo.values()), src)
        trip = dict(owner=owner, origin=src, path=path, step=0, army=key,
                    cargo=dict(cargo), ships=sum(chosen.values()), ship_types=chosen)
        naval.assign(self.busy, trip)
        return trip


def advance(field, trip, commit):
    """Move one sea edge. Hand cargo to land freight and sail the hulls home."""
    owner, home = trip["owner"], trip["origin"]
    path, step = trip["path"], trip["step"]
    coast = field.shipping.coast
    here, port = path[step], path[-1]
    key = trip["army"]
    goods = Counter(trip["cargo"])
    returning = trip.get("returning")
    from game import ally_supply
    receiver = trip.get("aid_for") if not returning else None
    if (not secure(field.places.get(port), receiver or owner)
            or (receiver and not trip.get("camp") and not ally_supply.allied(owner,receiver))):
        # A lost landing port cannot receive supplies. Bring the cargo back.
        if not returning and step and secure(field.places.get(home), owner):
            if commit:
                db.military_freight.update_one({"_id":trip["_id"]},
                    dict(path=path[:step+1][::-1], step=0, returning=True, army=None))
        elif not returning and not step and secure(field.places.get(home), owner):
            field.returns[home].update(goods)
            if commit:
                db.military_freight.delete_one({"_id":trip["_id"]})
        elif field.places.get(home,{}).get("house") != owner and commit:
            db.military_freight.delete_one({"_id":trip["_id"]})
        return
    escort = sum(f["count"] for f in coast.state.get("fleets", [])
                 if f["position"] == home and f["owner"] == owner)
    blocked = waters.guards(coast.state, owner, escort)
    field.incoming[key].update(goods)
    if here in blocked or path[step+1] in blocked:
        blocked = waters.known_guards(coast,owner,escort,path[step:step+2])
        # Hold at a blockade unless a clear detour exists.
        start = coast.get(here, here)
        end = coast.get(port)
        route = (waters.paths(coast.nodes, start, blocked).get(end)
                 if start in coast.nodes and start not in blocked else None)
        if not route:
            return
        path = path[:step] + ([here] if here in coast else []) + route + [port]
    if step + 1 < len(path)-1:
        if commit:
            db.military_freight.update_one({"_id":trip["_id"]},dict(path=path,step=step+1))
        return
    army = field.armies.get(key)
    if army and army.get("embarked"):
        army = None
    if receiver and commit and not trip.get("camp"):
        ally_supply.credit(trip,goods,field.turn)
    if receiver and trip.get("camp"):
        from game import camps
        field.incoming[key].subtract(goods)
        if port==trip["site"]:
            camps.receive(field,trip,goods,commit)
        elif commit:
            db.military_freight.insert_one(dict(owner=receiver, path=[port], step=0,
                army=None, cargo=dict(goods), aid_for=receiver, site=trip["site"], camp=trip["camp"]))
    elif receiver and (not army or army["owner"]!=receiver):
        field.incoming[key].subtract(goods)
        ally_supply.depot(port,goods,receiver,commit)
    elif not army or army["pid"] == port:
        field.incoming[key].subtract(goods)
        (army["stores"] if army else field.returns[port]).update(goods)
    elif commit:
        # Recalculate the final land leg each week, including if the army moves.
        db.military_freight.insert_one(dict(owner=receiver or owner, path=[port], step=0,
                                           army=key, cargo=dict(goods)))
    if commit:
        if returning or field.places.get(home,{}).get("house") != owner:
            db.military_freight.delete_one({"_id":trip["_id"]})
        else:
            db.military_freight.update_one({"_id":trip["_id"]},
                dict(path=path[::-1], step=0, returning=True, army=None, cargo={}))
