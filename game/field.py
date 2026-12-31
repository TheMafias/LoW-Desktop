"""Weekly field accounting. Forecasts hold proposed transfers until resolve."""
from game import travel
from collections import Counter,defaultdict
from math import floor
from game.calendar import WEEK,day_label
from game.storage import db
from game.combat import strength
from game import customs, sea_supply, ally_supply

from game.supply_range import CARRY, protected_stock
RAID_MAX=.5
RAID_LOSS=.02
DEFENDER_LOSS=.005


def raid_rates(attack,defense):
    share=attack/(attack+defense) if attack else 0
    return RAID_MAX*share,RAID_LOSS*(1-share) if attack else 0,DEFENDER_LOSS*share if defense else 0


def cost(unit,active):
    bill={k.title():v for k,v in unit["upkeep"].items()}
    if active:
        bill.update({k:v/100 for k,v in unit["operations"].items()})
    return bill


def allocate(force,stock,units,active=False):
    short={}
    hungry=False
    for uid,n in sorted(force.items()):
        bill=cost(units[uid],active)
        ready=min([n]+[floor((stock.get(k,0)+1e-8)/v) for k,v in bill.items() if v])
        if ready<n:
            short[uid]=n-ready
        for k,v in bill.items():
            due=v*(n if k=="Food" else ready)
            if k=="Food" and stock.get(k,0)+1e-8<due:
                hungry=True
            stock[k]=round(max(0,stock.get(k,0)-due),8)
    return short,hungry


def local_budget(p,stock,units):
    short,_=allocate(p.get("units") or {},stock,units)
    from game.economy import (calculate_building_effects, normalize_resource_key,
        get_pops_per_food, household_heating, calculate_temperature)
    meals = round(p.get("population", 0) / get_pops_per_food())
    stock["Food"] = max(0, stock["Food"] - meals)
    stock["Wood"] = max(0, stock.get("Wood", 0) - household_heating(meals, calculate_temperature(p)))
    effects=calculate_building_effects(p)
    for bill in [effects["upkeep"]]+[costs for _,_,costs in effects["projects"]]:
        for k,n in bill.items():
            k=normalize_resource_key(k)
            stock[k]=max(0,stock[k]-n)
    return short


class Field:
    def prepare(self):
        self.camp_arrivals=defaultdict(Counter)
        self.convoys=list(db.military_freight.find())
        self.incoming=defaultdict(Counter)
        underway=defaultdict(Counter)
        for trip in self.convoys:
            underway[trip["army"]].update(trip["cargo"])
        self.returns=defaultdict(Counter)
        self.pending=[]
        self.losses={}
        self.risks={}
        self.borders=defaultdict(list)
        self.raiders=defaultdict(list)
        self.raided={}
        self.garrison_short=defaultdict(dict)
        self.rules=customs.TradeRules(db.restrictions.snapshot())
        self._paths = {}
        self._roads = None
        self.turn=(db.campaign.find_one() or {}).get("turn",0)+WEEK
        self.sea={pid:p.get("is_sea") for pid,p in self.places.items()}
        self.damage=Counter()
        self.crossing_power={}
        for key,a in self.armies.items():
            r=self.records.get(key,{})
            a["stores"]=Counter(r.get("stores",{"Food":r.get("food",0)}))
            a["carried"]=dict(a["stores"])
            a["underway"]=dict(underway[key])
            a["short"]=r.get("short",{})
            a["last_short"]=a["short"]
            dst=r.get("raid_target")
            if (not a["stacks"] and r.get("stance")=="raid" and dst in self.graph.get(a["pid"],())
                    and dst in self.places and not self.sea[dst] and self.places[dst].get("house")!=a["owner"]):
                a["raid_target"]=dst
                self.borders[frozenset([a["pid"],dst])].append(a)
                self.raiders[dst].append(a)
            else:
                a["stance"]="guard"

    def power(self,a,opponent=None):
        return strength(a["force"],opponent or {},self.units,short=a["short"])

    def known_risk(self,x,y,owner,receiver=None):
        """Planning can avoid spotted raiders. Actual interception uses crossing."""
        if frozenset((x,y)) not in self.borders:
            return 0
        if not hasattr(self,"_sight"):
            self._sight={}
        if owner not in self._sight:
            from game.visibility import sight
            self._sight[owner]=sight({owner},self.places,self.graph,{},self.armies.values(),
                                     db.war_sides.snapshot())[0]
        return self.crossing(x,y,owner,receiver,visible=self._sight[owner])[1]

    def crossing(self,x,y,owner,receiver=None,*,visible=None):
        edge=frozenset((x,y))
        if edge not in self.borders:
            return [],0
        key=(edge,owner,receiver) if visible is None else (edge,owner,receiver,"observed")
        if key not in self.risks:
            attackers=[a for a in self.borders[edge] if a["owner"] not in (owner,receiver)
                       and (visible is None or a["pid"] in visible)]
            attack=sum(self.power(a) for a in attackers)
            guard=0
            for pid in edge:
                if visible is not None and pid not in visible:
                    continue
                p=self.garrisons[pid]
                if p["house"] in (owner,receiver) or self.relation(owner,p["house"]) in ("ally","vassal"):
                    guard+=strength(p.get("units") or {},{},self.units,short=p.get("garrison_short"))
            self.crossing_power[key]=guard
            self.risks[key]=attackers,max(0,1-guard/attack) if attack else 0
        return self.risks[key]

    def route(self,owner,x,y,urgency=6):
        # Supply routing uses this field's own terrain, restrictions and sight.
        # Share only the terrain lower bounds across fields.
        if self._roads is None:
            from game.caravans import _network
            topology = tuple((pid, tuple(sorted(n for n in adjacent if n in self.places)))
                             for pid,adjacent in self.graph.items() if pid in self.places)
            self._roads = _network(topology, tuple(travel.entry_costs(self.places).items()))
        key = owner,x,y,urgency if self.borders else 0
        if key not in self._paths:
            risk = (lambda a,b:urgency*self.known_risk(a,b,owner)) if self.borders else None
            self._paths[key] = customs.path(self.places,self._roads,self.sea,x,y,owner,{},self.rules,
                                           risk_for=risk,military=True)
        return list(self._paths[key])

    def paths(self,owner,start):
        return {pid:path for pid,p in self.places.items() if p.get("house")==owner
                and not p.get("is_sea") and not p.get("siege")
                and (path:=self.route(owner,start,pid))}

    def send(self,owner,path,cargo,key=None):
        if +cargo:
            self.pending.append(dict(owner=owner,path=path,step=0,army=key,cargo=dict(+cargo)))

    def home(self,a,goods):
        if not +goods:
            return
        from game.storehouse import room
        paths=self.paths(a["owner"],a["pid"])
        if not paths:
            self.send(a["owner"],[a["pid"]],goods)
            return
        def score(pid):
            p=self.places[pid]
            path=paths[pid]
            risk=sum(self.known_risk(x,y,a["owner"]) for x,y in zip(path,path[1:]))
            return (sum(max(0,n-room(p,k)) for k,n in goods.items()),travel.points(path,self.places)+10*risk,
                    sum(p.get("stockpiles",{}).get(k,0) for k in goods),pid)
        self.send(a["owner"],paths[min(paths,key=score)],goods)

    def loot(self,attackers,goods,source=None):
        power=sum(self.power(a) for a in attackers)
        for a in attackers:
            share=self.power(a)/max(1,power)
            portion=Counter({k:v*share for k,v in goods.items()})
            a["stores"].update(portion)
            if source and +portion:
                a.setdefault(source,Counter()).update(portion)
                if source=="caravan":
                    a["interceptions"]=a.get("interceptions",0)+1

    def intercept_goods(self,x,y,owner,cargo,commit,receiver=None,trip=None):
        attackers,rate=self.crossing(x,y,owner,receiver)
        if not attackers:
            return
        if trip:
            a=attackers[0]
            self.threats[trip["_id"]]=dict(army=a["id"],owner=a["owner"],origin=a["pid"],
                target=a["raid_target"],name=a["name"],guarded=not rate,
                power=sum(self.power(r) for r in attackers),guard=self.crossing_power[frozenset((x,y)),owner,receiver])
        if rate<=0:
            return
        goods={k:v*rate for k,v in cargo.items()}
        for k,v in goods.items():
            cargo[k]=max(0,cargo[k]-v)
        self.loot(attackers,goods,"caravan" if trip else None)
        if commit:
            for a in attackers:
                share=self.power(a)/max(1,sum(self.power(r) for r in attackers))
                self.incident(a,owner,"trade" if trip else "supplies",{k:v*share for k,v in goods.items()})

    def incident(self,a,victim,kind,goods):
        if not victim:
            return
        from game.warnings import offense
        offense(victim,a["owner"],kind,self.turn,a["id"])
        report=f"{a['name']} of {a['owner']} raided {victim} · {kind} · "+", ".join(f"{v:.2f} {k}" for k,v in goods.items() if v)
        db.raids.insert_one(dict(turn=self.turn,date=day_label(self.turn),message=report,
            participants=[victim,a["owner"]],kind=kind,goods=goods))

    def transit(self,commit):
        # Road convoys are independent until they arrive. Keep deliveries,
        # interceptions and ship transfers in order; batch positions only.
        moved = {}
        for t in self.convoys:
            if t.get("ships"):
                sea_supply.advance(self,t,commit)
                continue
            owner=t["owner"]
            here=t["path"][t["step"]]
            a=self.armies.get(t["army"])
            if a and a.get("embarked"):
                a=None
            dst=a["pid"] if a else t["path"][-1]
            gift = False
            if t.get("aid_for"):
                dst,a,gift = ally_supply.road_target(self,t,here)
                if dst is None:
                    continue
            elif not a and (self.places[dst].get("house")!=owner or self.places[dst].get("siege")):
                paths=self.paths(owner,here)
                if not paths:
                    continue
                dst=min(paths,key=lambda p:travel.points(paths[p],self.places))
            path=self.route(owner,here,dst,3 if a and not a["food"] else 9)
            if not path:
                continue
            goods=Counter(t["cargo"])
            if len(path)>1:
                elapsed = travel.advance(t,path,self.places)
                if elapsed:
                    self.incoming[t["army"]].update(goods)
                    if commit:
                        moved[t["_id"]] = dict(path=path,step=0,elapsed=elapsed)
                    continue
                self.intercept_goods(here,path[1],owner,goods,commit)
            if len(path)>2 and +goods:
                self.incoming[t["army"]].update(goods)
                if commit:
                    moved[t["_id"]] = dict(path=path,step=1,elapsed=0,cargo=dict(goods))
                continue
            if gift and commit and not t.get("camp"):
                ally_supply.credit(t,goods,self.turn)
            if gift and t.get("camp"):
                from game import camps
                camps.receive(self,t,goods,commit)
            elif a:
                a["stores"].update(goods)
            elif gift:
                ally_supply.depot(dst,goods,t["aid_for"],commit)
            else:
                self.returns[dst].update(goods)
            if commit:
                db.military_freight.delete_one({"_id":t["_id"]})

        if moved:
            db.military_freight.update_batch(moved, loaded=self.convoys)

    def supply(self,budget,commit):
        self.shipping = sea_supply.Shipping(self.places)
        self.transit(commit)
        from game import camps
        camps.issue(self,commit)
        aid = defaultdict(Counter)
        for row in db.aid_depots.find():
            pid = row["_id"]
            if self.places.get(pid,{}).get("house")==row["owner"]:
                aid[pid].update(row["stores"])
            elif commit:
                db.aid_depots.delete_one({"_id":pid})
        used_aid = set()
        for pid,p in self.garrisons.items():
            stock=budget[pid]
            self.garrison_short[pid]=local_budget(p,stock,self.units)
        for key,a in sorted(self.armies.items()):
            pid=a["pid"]
            p=self.places[pid]
            siege=p.get("siege") or {}
            active=bool(a.get("siege_target") and p.get("walls") and p.get("wall_condition",100)>0 and not siege.get("assault"))
            bill=Counter()
            for uid,n in a["force"].items():
                bill.update({k:v*n for k,v in cost(self.units[uid],active).items()})
            stock=a["stores"]
            if a.get("embarked"):
                short,hungry=allocate(a["force"],stock,self.units)
                a.update(providers=[],active=False,short=short,hungry=hungry,upkeep=dict(bill),
                         need=bill["Food"],reserve=CARRY,supplied=not short,path=[pid],sources={},
                         remaining=stock["Food"],charges={},draw=0,incoming={})
                continue
            # Local stocks are immediate. Remote shipments follow the actual
            # outbound road, including directional transit restrictions.
            paths = {}
            for source, town in self.places.items():
                if (town.get("house") != a["owner"] or town.get("is_sea")
                        or town.get("siege") or town.get("occupation")):
                    continue
                route = [pid] if source == pid else self.route(a["owner"],source,pid)
                if route:
                    paths[source] = route[::-1]
            if not p.get("occupation") and self.host_allows(a,budget[pid],bill):
                paths[pid]=[pid]
            drawn=Counter()
            providers=[]
            incoming=self.incoming[key]
            targets={}
            # Compare full delivery times, including road travel after unloading.
            voyages = {}
            eta = {src:travel.points(path[::-1],self.places) for src,path in paths.items()}
            for src,port,sea in self.shipping.links(a["owner"], budget):
                if port not in paths or not any(budget[src][k]+aid[src][k]>0 for k in bill):
                    continue
                tail = paths[port]
                duration = len(sea)-1 + travel.points(tail[::-1],self.places)
                if duration < eta.get(src,float("inf")):
                    voyages[src] = (sea,tail)
                    eta[src] = duration
            paths.update({src:tail for src,(_,tail) in voyages.items()})
            for source,path in sorted(paths.items(),key=lambda pair:eta[pair[0]]+sum(
                    self.known_risk(x,y,a["owner"])*6 for x,y in zip(pair[1],pair[1][1:]))):
                cargo=Counter()
                paid=Counter()
                report=self.councils.get(a["owner"],{}).get("assessment",{}).get("towns",{}).get(source,{})
                for k,n in bill.items():
                    weeks=eta[source]
                    donated = aid[source][k] if self.places[source]["house"] == a["owner"] else 0
                    if budget[source][k]+donated<=0:
                        continue
                    # Size one pipeline per good, independent of the number of possible depots.
                    target=targets.get(k,(CARRY+max(1,weeks))*n)
                    desired=target-stock[k]-incoming[k]
                    reserve = protected_stock(report,k)
                    if source == pid and p.get("house") != a["owner"]:
                        host = self.councils.get(p["house"],{}).get("assessment",{}).get("towns",{}).get(pid,{})
                        reserve = host.get("targets",{}).get(k,0)
                    # Allow immediate rations even when the home reserve is low.
                    if source == pid and p.get("house") == a["owner"]:
                        reserve = min(reserve, max(0, budget[source][k]-max(0,n-stock[k])))
                    quantity=min(donated+max(0,budget[source][k]-reserve),max(0,desired))
                    if source in voyages:
                        quantity=min(quantity,self.shipping.capacity(source)-sum(cargo.values()))
                    if quantity<1e-8:
                        continue
                    targets[k]=target
                    grant = min(quantity,donated)
                    if grant:
                        used_aid.add(source)
                        aid[source][k] -= grant
                    paid[k] = quantity-grant
                    budget[source][k]-=paid[k]
                    cargo[k]=quantity
                if cargo:
                    providers.append(source)
                    if +paid:
                        self.charges[source].append((a["name"],+paid))
                    drawn.update(cargo)
                    if source in voyages:
                        self.pending.append(self.shipping.voyage(a["owner"],voyages[source][0],cargo,key))
                        incoming.update(cargo)
                    elif source==pid:
                        stock.update(cargo)
                    else:
                        self.send(a["owner"],path[::-1],cargo,key)
                        incoming.update(cargo)
            short,hungry=allocate(a["force"],stock,self.units,active)
            a.update(providers=providers,active=active,short=short,hungry=hungry,upkeep=dict(bill),need=bill["Food"],reserve=CARRY,
                     supplied=not short,path=paths[min(eta,key=eta.get)] if eta else [],sources=paths,
                     remaining=stock["Food"],charges=dict(drawn),draw=drawn["Food"],incoming=dict(incoming))
            if active:
                for uid,n in a["force"].items():
                    self.damage[pid]+=(n-short.get(uid,0))*self.units[uid]["siege_damage"]/100/4**(p["walls"]-1)
        if commit:
            for source in used_aid:
                db.aid_depots.update_one({"_id":source},{"stores":dict(+aid[source])})
        for pid,group in self.raiders.items():
            p=self.places[pid]
            guard=p.get("units") or {}
            short=Counter(self.garrison_short[pid])
            for army in self.armies.values():
                if army["pid"]==pid and army["owner"]==p["house"] and not army["stacks"]:
                    short.update(army["short"])
            opposition=sum((Counter(a["force"]) for a in group),Counter())
            defense=strength(guard,opposition,self.units,short=short)
            rates=raid_rates(sum(self.power(a,guard) for a in group),defense)
            self.raided[pid]=rates[0]
            for a in group:
                self.losses[a["id"]]=rates[1]
            self.losses[pid]=rates[2]

    def seize(self,p,flows,trace):
        pid=p["id"]
        if p.get("siege"):
            from game.siege import participants
            group=[self.armies[k] for k in participants(p["siege"]) if k in self.armies]
            if group:
                self.loot(group,flows["seized"])
                self.plunder[pid]=dict(depot=None,town="Army stores",goods=flows["seized"])
        elif pid in self.raided:
            goods={k:n*self.raided[pid] for k,n in flows["production"].items() if n>0}
            self.loot(self.raiders[pid],goods,"settlement")
            for k,n in goods.items():
                flows["total_net_production"][k]-=n
                if trace is not None:
                    trace.add(k,"Border raid",-n)
            flows["raid"]=goods
            self.raided_goods[pid]=goods

    def finish(self):
        from game.combat import survivors
        for pid,short in self.garrison_short.items():
            p=self.places[pid]
            changes={}
            if short or p.get("garrison_short"):
                changes["garrison_short"]=short
            if self.damage[pid]:
                current=db.province_details.find_one({"id":pid})
                changes["wall_condition"]=max(0,current.get("wall_condition",100)-self.damage[pid])
            if pid in self.raiders and not p.get("siege"):
                total=sum(self.power(a) for a in self.raiders[pid])
                for a in self.raiders[pid]:
                    fraction=self.power(a)/max(1,total)
                    self.incident(a,p["house"],"raid",{k:v*fraction for k,v in self.raided_goods.get(pid,{}).items()})
                current=db.province_details.find_one({"id":pid})
                guard=current.get("units") or {}
                exact=sum(guard.values())*self.losses[pid]+p.get("raid_fraction",0)
                changes["raid_fraction"]=exact-int(exact)
                if guard and int(exact):
                    changes["units"]=survivors(guard,max(0,1-int(exact)/sum(guard.values())))
            if changes:
                db.province_details.update_one({"id":pid},changes)
        for t in self.pending:
            db.military_freight.insert_one(t)
