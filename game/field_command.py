"""AI field decisions for independent marches and support of existing sieges."""
from collections import Counter
from math import ceil
from game import march_supply, travel, command_risk
from game.accords import occupation_guard
from game.calendar import WEEK
from game.combat import strength, defense_bonus
from game.siege import can_join, participants
from game.storage import db
from game.world import military_relation


def siege_call(town, intel, units):
    """An AI besieger requests support while the siege is contested or short."""
    siege=town.get("siege") or {}
    caller=siege.get("attacker")
    if not caller or town.get("fogged"):
        return None
    from game.military import armies
    from game.player import PLAYER_ID
    from game.operations import power
    ids=participants(siege)
    group=[m for m in armies([m for m in intel.moving if m.get("besieging")
                              and m.get("army_id") in ids],units)]
    if not group:
        return None
    defenders={town["house"]:db.houses.find_one({"name":town["house"]}) or {}}
    needs={}
    for m in group:
        rec=db.army_supply.find_one({"_id":m["army_id"]}) or {}
        m["short"]=rec.get("short",{})
        bill=march_supply.upkeep(m["force"],units)
        stores=rec.get("stores",{})
        if march_supply.weeks(stores,bill)<4 or m["short"]:
            needs[m["army_id"]]={k:ceil(n*8-stores.get(k,0)) for k,n in bill.items() if n*8>stores.get(k,0)}
    attack,defense=power(group,town,defenders,units)
    defending_side=intel.view(town["house"])[1]
    danger=any(m.get("owner_house") in defending_side and m.get("destination_province_id")==town["id"]
               and not m.get("besieging") for m in intel.orders(caller))
    urgent=bool(danger or siege.get("sortie") or attack<defense)
    return dict(caller=caller,needs=needs,urgent=urgent,owners=set(ids.values()),
                request=not db.houses.find_one({"name":caller,"owner_id":PLAYER_ID}),
                secure=not (urgent or needs) and attack>=max(1,2*defense))


def response_bonus(call,owner,plan,eta):
    from game.conflicts import comrades
    if not call or not call["request"] or call["secure"] or owner in call["owners"]:
        return 0
    if not comrades(owner,call["caller"]) or plan.get("emergency"):
        return 0
    opinion=plan.get("views",{}).get(call["caller"],{}).get("opinion",0)
    traits=plan.get("traits",{})
    return max(0,35+opinion/2+(traits.get("aggression",50)-50)/2
               +25*call["urgent"]-4*eta)


def supply_sieges(calls,net):
    from game import ally_supply
    from game.logistics import Logistics
    from game.supply_range import protected_stock
    field=None
    pending={t.get("army") for t in db.military_freight.find() if t.get("aid_for") and not t.get("returning")}
    for pid,call in calls.items():
        if not call or not call["request"]:
            continue
        for key,need in call["needs"].items():
            if key in pending or not need:
                continue
            if field is None:
                field=Logistics()
            if key not in field.armies:
                continue
            recipient=field.armies[key]["owner"]
            best=None
            for src,p in net.land.items():
                n=p.get("house")
                if (n in net.controlled or src in net.threats or p.get("siege") or p.get("occupation")
                        or n not in net.intel.view(call["caller"])[1] or n in call["owners"]):
                    continue
                plan=net.plans.get(n,{})
                report=plan.get("assessment",{}).get("towns",{}).get(src)
                if not report or not ally_supply.allied(n,recipient) or plan.get("emergency"):
                    continue
                cargo={k:min(v,int(p.get("stockpiles",{}).get(k,0)-protected_stock(report,k))) for k,v in need.items()}
                cargo={k:v for k,v in cargo.items() if v>0}
                if not cargo:
                    continue
                path=field.route(n,src,pid)
                if not path or len(path)<2:
                    continue
                eta=travel.points(path,field.places)
                score=response_bonus(call,n,plan,eta)
                if score and (not best or score>best[0]):
                    best=score,src,path,cargo
            if best:
                _,src,path,cargo=best
                route=dict(port=None,path=path,army=key,recipient=recipient,label="Siege relief")
                ally_supply.send(field,src,route,cargo,None)
                net.land[src]=db.province_details.find_one({"id":src})
                field.places[src]=net.land[src]
                net.stock.pop(src,None)


def reserved_targets(turn):
    """Hold an independent attack only for its requesting house or gathering coalition."""
    from game import conflicts
    from game.diplomacy import treaty
    paused = set()
    for request in db.field_requests.find():
        if request["until"]<=turn:
            db.field_requests.delete_one({"_id":request["_id"]})
        else:
            paused.add((request["owner"],request["target"]))
    for op in db.operations.find({"phase":"Gathering"}):
        pact = treaty(op["leader"],op["enemy"])
        if pact.get("relation")=="war" and pact.get("since")==op["since"]:
            side,_ = conflicts.sides(op["leader"],op["enemy"],pact)
            paused.update((name,op["target"]) for name in side)
    return paused


def arrival(force,units,path,places):
    speed = min(units[uid].get("movement_speed",1) for uid in force)
    return max(1,ceil(travel.points(path,places)/max(.1,speed)))


def relief(owner, force, target, units, eta, columns=None, *, leader=None):
    """Do not count a besieging force that cannot hold until relief arrives."""
    if not can_join(owner,target):
        return False
    from game.military import armies
    siege = target["siege"]
    ids = participants(siege)
    if columns is None:
        columns = armies(db.unit_movements.find({"status":"moving","besieging":True}),units)
    guard = occupation_guard(target)[1]
    waiting = Counter()
    surviving = Counter()
    for m in columns:
        if m["army_id"] not in ids or not m.get("besieging"):
            continue
        record = db.army_supply.find_one({"_id":m["army_id"]}) or {}
        available = Counter(m["force"])-Counter(record.get("short") or {})
        waiting.update(available)
        bill = march_supply.upkeep(m["force"],units)
        if march_supply.weeks(record.get("stores",{}),bill)>=eta-1:
            surviving.update(available)
    if eta>1 and (siege.get("assault") or siege.get("sortie") or
                  strength(waiting,guard,units)<strength(guard,waiting,units)):
        surviving.clear()
    combined = surviving+Counter(force)
    defender = db.houses.find_one({"name":target["house"]}) or {}
    defense = strength(guard,combined,units,town=target)*(1+defense_bonus(defender,target)/100)
    return command_risk.willing(strength(combined,guard,units),defense,
                                command_risk.traits_for(leader or owner))


def outlook(army, town, units, columns, eta):
    """Compare against current defenders and friendly-to-town columns due first."""
    owner = army["owner_house"]
    if not town or town.get("house")!=army.get("target_house") or military_relation(owner,town["house"])!="war":
        return False
    if town.get("siege"):
        return relief(owner,army["force"],town,units,eta,columns)
    guard = Counter(occupation_guard(town)[1])
    for other in columns:
        if (other["owner_house"]==town["house"] and not other.get("attack")
                and other.get("destination_province_id")==town["id"] and other["weeks"]<=eta):
            guard.update(other["force"])
    force = army["force"]
    defender = db.houses.find_one({"name":town["house"]}) or {}
    defense = strength(guard,force,units,town=town)*(1+defense_bonus(defender,town)/100)
    return command_risk.willing(strength(force,guard,units),defense,command_risk.traits_for(owner))


def redirect(m, route, site, reason, operation=None):
    from game.military import update_army
    path,stops = route
    changes = dict(route=path,route_step=0,movement_banked=0,resupply_stops=list(stops),field_wait=0,
                   destination_province_id=site["id"],target_house=site["house"],
                   operation=operation,attack=False,tactic=None,field_decision=reason)
    m.update(changes)
    update_army(m,**changes)


def reconsider(m,graph,units,columns,controlled,short=False):
    """Return a reason to halt, or None when cleared to continue or redirected."""
    from game.military import update_army
    from game import conflicts
    owner = m["owner_house"]
    start = m["current_province_id"]
    dst = m["route"][-1]
    from game.visibility import Intelligence
    intel=Intelligence.current(graph)
    town = intel.town(owner,db.province_details.find_one({"id":dst}))
    visible,scouts=intel.view(owner)
    columns=[other for other in columns if intel.sees(owner,other)
             and (other["owner_house"] in scouts or
                  (dst in visible and other.get("route",[])[other.get("route_step",0)+1:]==[dst]))]
    eta = max(1,m["weeks"])
    viable = outlook(m,town,units,columns,eta)
    waited = m.get("field_wait",0)
    if waited:
        m.update(field_wait=0,field_decision=None)
        update_army(m,field_wait=0,field_decision=None)
    if m.get("voyage"):
        return None if viable else "Landing no longer viable"
    def closed(pid):
        p = db.province_details.find_one({"id":pid})
        return not p or p.get("siege") or military_relation(owner,p.get("house"))=="war"
    if viable and not short and not any(closed(pid) for pid in m["route"][m["route_step"]+1:-1]):
        return None
    places = {p["id"]:p for p in db.province_details.snapshot() if not p.get("is_sea")}
    plans = {p["_id"]:p for p in db.strategies.snapshot()}
    net = march_supply.Network(places,graph,{h["name"]:plans.get(h["id"],{}) for h in db.houses.find()},
                               controlled,db.unit_movements.find({"status":"moving"}))
    stores = (db.army_supply.find_one({"_id":m["army_id"]}) or {}).get("stores",{})
    def routes(targets):
        return net.routes(owner,start,m["force"],units,targets,stores) if targets else {}
    if viable and not short:
        path = routes({dst}).get(dst)
        if path and outlook(m,town,units,columns,arrival(m["force"],units,path[0],places)):
            changes = dict(route=path[0],route_step=0,movement_banked=0,resupply_stops=list(path[1]),
                           field_decision="Rerouted around a closed road")
            update_army(m,**changes)
            m.update(changes)
            return None
    reason = "No supplied route" if viable else "Attack no longer viable"
    turn = (db.campaign.find_one({"_id":"info"}) or {}).get("turn",0)+WEEK
    # Ask the coalition to consider this target for a joint attack. Avoid immediately
    # reissuing the same failed independent order from the home settlement.
    db.field_requests.update_one({"_id":owner+"|"+dst},
        dict(owner=owner,target=dst,enemy=m.get("target_house"),until=turn+4*WEEK,reason=reason),upsert=True)
    for op in db.operations.find({"phase":"Gathering"}):
        if owner in op.get("declined",[]):
            continue
        pact = db.house_relations.find_one({"house":op["leader"],"target_house":op["enemy"]}) or {}
        own,foes = conflicts.sides(op["leader"],op["enemy"],pact)
        site = op["path"][0]
        if (owner not in own or m.get("target_house") not in foes or site in net.threats
                or pact.get("relation")!="war" or pact.get("since")!=op["since"]
                or (pact.get("campaign_goal") or {}).get("replies",{}).get(owner)=="Declined"):
            continue
        route = routes({site}).get(site)
        if (route and not places[site].get("siege") and not places[site].get("occupation")
                and all(places[i].get("house") in own for i in route[0])):
            redirect(m,route,places[site],"Regroup at allied camp",op["_id"])
            return None
    # Stay in the movement ledger: troops still consume supplies and cannot
    # be recruited a second time. Councils can fold them into a joint rally.
    here = places.get(start,{})
    traits = net.plans.get(owner,{}).get("traits",{})
    if (not viable and not short and town and not town.get("siege")
            and town.get("house")==m.get("target_house")
            and military_relation(owner,town["house"])=="war"
            and start not in net.threats and not here.get("siege") and not here.get("occupation")
            and not here.get("hunger_weeks") and not net.plans.get(owner,{}).get("emergency")
            and military_relation(owner,here.get("house")) in ("self","ally","vassal")
            and waited<command_risk.patience(traits)
            and march_supply.weeks(stores,march_supply.upkeep(m["force"],units))>=2
            and not any(closed(pid) for pid in m["route"][m["route_step"]+1:-1])
            and len(conflicts.sides(owner,town["house"],db.house_relations.find_one(
                {"house":owner,"target_house":town["house"]}) or {})[0])>1
            and (here.get("house")==owner or strength(m["force"],{},units)*3>=
                 strength(occupation_guard(town)[1],{},units))):
        changes = dict(field_wait=waited+1,field_decision="Holding for reinforcements")
        m.update(changes)
        update_army(m,**changes)
        return None
    if places.get(start,{}).get("house")==owner:
        return reason
    homes = {i for i,p in places.items() if p.get("house")==owner and not p.get("occupation")
             and not p.get("siege") and i not in net.threats and not p.get("hunger_weeks")}
    safe = routes(homes)
    if safe:
        pid = min(safe,key=lambda i:travel.points(safe[i][0],places))
        redirect(m,safe[pid],places[pid],"Return to a supplied home settlement")
        return None
    return reason
