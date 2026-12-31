"""Plan land marches through friendly settlements without promising remote allied deliveries."""
from collections import Counter
from heapq import heappop, heappush
from itertools import count
from math import floor

from game import travel
from game.storage import db
from game.supply_range import CARRY, protected_stock
from game.world import military_relation


def hospitality(town, guest, stock, bill, plan, controlled, relation):
    host = town.get("house")
    if (not host or host==guest or town.get("siege") or town.get("occupation")
            or relation(host,guest) not in ("ally","vassal")):
        return False
    if any(stock.get(k,0)<n for k,n in bill.items()):
        return False
    if host in controlled:
        return town.get("supply_guests",{}).get(guest)==host
    report = plan.get("assessment",{}).get("towns",{}).get(town["id"])
    if not report or plan.get("emergency") or plan.get("views",{}).get(guest,{}).get("opinion",0)<0:
        return False
    return all(stock.get(k,0)>=report.get("targets",{}).get(k,0)+4*n for k,n in bill.items() if n)


def upkeep(force, units):
    bill = Counter()
    for uid,n in force.items():
        bill.update({k.title():rate*n for k,rate in units[uid]["upkeep"].items() if rate>0})
    return bill


def weeks(stock,bill,limit=CARRY):
    return min([limit]+[max(0,floor((stock.get(k,0)+1e-8)/n)) for k,n in bill.items() if n])


def search(start, graph, land, initial, refill, hostile, targets):
    """Keep faster and better supplied approaches. Never replenish twice at one stop."""
    serial = count()
    queue = [(0,next(serial),start,initial,[start],{})]
    best = {}
    results = {}
    while queue:
        elapsed,_,pid,left,path,stops = heappop(queue)
        if pid in targets and pid not in results:
            results[pid]=(path,stops)
            if len(results)==len(targets):
                break
        if pid!=start and (hostile(pid) or land[pid].get("siege")):
            continue
        if pid!=start and left<CARRY:
            gain = min(CARRY-left,refill(pid))
            if gain:
                left += gain
                stops = {**stops,pid:elapsed}
        if best.get(pid,-1)>=left:
            continue
        best[pid]=left
        for other in sorted(graph.get(pid,())):
            if other in path or other not in land or land[other].get("is_sea"):
                continue
            cost = travel.cost(land[other])
            if cost<=left:
                heappush(queue,(elapsed+cost,next(serial),other,left-cost,path+[other],stops))
    return results


class Network:
    def __init__(self, land, graph, plans, controlled, moving):
        self.land,self.graph,self.plans,self.controlled = land,graph,plans,controlled
        from game.visibility import Intelligence
        self.intel = Intelligence(land,graph,moving)
        self.threats = {m["destination_province_id"] for m in self.intel.moving if m.get("attack")
                        and (host:=land.get(m["destination_province_id"],{}).get("house"))
                        and ("owner_house" not in m or self.intel.sees(host,m))}
        self.estates = {}
        for pid, place in land.items():
            self.estates.setdefault(place.get("house"), []).append(pid)
        self.stock = {}
        self.ties = {}

    def relation(self,a,b):
        if (a,b) not in self.ties:
            self.ties[a,b]=military_relation(a,b)
        return self.ties[a,b]

    def routes(self,owner,start,force,units,targets,carried=None):
        from game.field import local_budget
        bill = upkeep(force,units)
        def refill(pid):
            p=self.land[pid]
            host=p.get("house")
            if (not host or p.get("siege") or p.get("occupation") or p.get("hunger_weeks")
                    or pid in self.threats or self.relation(host,owner) not in ("self","ally","vassal")):
                return 0
            if pid not in self.stock:
                self.stock[pid]=Counter(p.get("stockpiles") or {})
                local_budget(p,self.stock[pid],units)
            stock=self.stock[pid]
            plan=self.plans.get(host,{})
            report=plan.get("assessment",{}).get("towns",{}).get(pid,{})
            if host!=owner and not hospitality(p,owner,stock,bill,plan,self.controlled,self.relation):
                return 0
            reserve = {k:protected_stock(report,k) if host==owner else report.get("targets",{}).get(k,0)
                       for k in bill}
            return weeks(stock-Counter(reserve),bill,CARRY+1 if pid==start else CARRY)
        initial = weeks(carried,bill) if carried is not None else max(0,refill(start)-1)
        def hostile(pid):
            return self.relation(owner,self.land[pid].get("house")) not in ("self","ally","vassal","neutral")
        return search(start,self.graph,self.land,initial,refill,hostile,targets)


def check_stop(army,graph,units):
    """After weekly provisioning, verify the next leg against actual stores."""
    from game.player import PLAYER_ID
    path,step = army["route"],army["route_step"]
    pid = path[step]
    stops = army["resupply_stops"]
    if step and pid not in stops:
        return True
    record = db.army_supply.find_one({"_id":army["army_id"]}) or {}
    stores = record.get("stores",{})
    places = {p["id"]:p for p in db.province_details.snapshot() if not p.get("is_sea")}
    end = next((i for i in range(step+1,len(path)) if path[i] in stops),len(path)-1)
    if weeks(stores,upkeep(army["force"],units))>=travel.points(path[step:end+1],places)-army.get("movement_banked",0):
        return True
    houses = list(db.houses.find())
    plans = {p["_id"]:p for p in db.strategies.snapshot()}
    net = Network(places,graph,{h["name"]:plans.get(h["id"],{}) for h in houses if h.get("name")},
                  {h["name"] for h in houses if h.get("owner_id")==PLAYER_ID},
                  db.unit_movements.find({"status":"moving"}))
    reroute = net.routes(army["owner_house"],pid,army["force"],units,{path[-1]},stores).get(path[-1])
    if not reroute:
        return False
    from game.military import update_army
    new_path,new_stops = reroute
    army.update(route=new_path,route_step=0,resupply_stops=list(new_stops),movement_banked=0)
    update_army(army,route=new_path,route_step=0,resupply_stops=list(new_stops),movement_banked=0)
    return True
