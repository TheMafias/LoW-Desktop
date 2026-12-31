"""Voluntary coalition operations. Movement rows retain ownership throughout."""
from collections import Counter, defaultdict
from math import ceil
from game import command_risk, camps, conflicts, garrisons, march_supply, travel
from game.calendar import WEEK
from game.combat import strength, defense_bonus
from game.diplomacy import treaty
from game.formations import roster
from game.military import armies, update_army, halt
from game.player import PLAYER_ID
from game.storage import db
from game.world import build_province_adjacency, simulation_map, military_relation
from helpers.units_helper import load_all_units


def lookup(leader,enemy):
    return db.operations.find_one(dict(leader=leader,enemy=enemy))


def columns(op,units):
    return list(armies(db.unit_movements.indexed(status="moving",operation=op["_id"]),units))


def release(group,reason):
    for army in group:
        halt(army,reason)


def finish(op,group,reason,*,failed=False):
    if failed:
        pact=treaty(op["leader"],op["enemy"])
        if pact.get("relation")=="war" and pact.get("since")==op["since"]:
            peak=op.get("progress",{}).get("best_total",0)
            major=max(peak,sum(sum(a["force"].values()) for a in group))>=100
            db.house_relations.update_one({"_id":pact["_id"]},{"blocked_goal":op["target"],
                "failed_operations":pact.get("failed_operations",0)+int(major)})
    release(group,reason)
    camps.close(op)
    db.operations.delete_one({"_id":op["_id"]})


def recall(leader,enemy):
    op=lookup(leader,enemy)
    if op:
        finish(op,columns(op,load_all_units()),"Objective withdrawn")


def threshold(traits):
    return max(.65,min(.9,.775+(50-traits.get("aggression",50))*.0025))


def power(group,target,houses,units):
    from game.accords import occupation_guard
    defenders=occupation_guard(target)[1]
    combined=sum((Counter(a["force"]) for a in group),Counter())
    attack=sum(strength(a["force"],defenders,units,short=a.get("short")) for a in group)
    defense=strength(defenders,combined,units,town=target)*(1+defense_bonus(houses[target["house"]],target)/100)
    return attack,defense


def choose_site(own,target,land,graph,threats,origins,plans):
    from game.front_power import distances
    safe={i:p for i,p in land.items() if p.get("house") in own and i not in threats and
          not (p.get("occupation") or p.get("siege") or p.get("hunger_weeks"))}
    if not safe:
        return None
    routes=distances({**safe,target:land[target]},graph,{target})
    candidates=[]
    for pid,p in safe.items():
        if routes.get(pid,999)>march_supply.CARRY:
            continue
        path=[pid]
        while path[-1]!=target:
            next_step=next((j for j in sorted(graph.get(path[-1],())) if j in routes and
                           routes[j]+travel.cost(land[j])==routes[path[-1]]),None)
            if next_step is None:
                break
            path.append(next_step)
        if path[-1]!=target:
            continue
        report=plans.get(p["house"],{}).get("assessment",{}).get("towns",{}).get(pid,{})
        spare=(p.get("stockpiles") or {}).get("Food",0)-report.get("targets",{}).get("Food",0)
        if spare<=0:
            continue
        approach=distances(safe,graph,{pid})
        etas=[min((approach.get(i,100) for i in sites),default=100) for sites in origins.values()]
        danger=sum(land[j].get("house") not in own for j in graph.get(pid,()) if j in land)
        score=(min(20,spare/200)+4*p.get("walls",0)+min(10,sum((p.get("units") or {}).values())/50)
               -2*routes[pid]-sum(min(n,35) for n in etas)/max(1,len(etas))-4*danger)
        candidates.append((score,path))
    return max(candidates)[1] if candidates else None


def dispatch(op,house,source,force,route,graph,army_id=None):
    from game.orders import apply_house_command
    path,stops=route
    dest=db.province_details.find_one({"id":path[-1]})
    cmd=dict(command_type="march",province_id=source,house_name=house["name"],owner_id=house.get("owner_id"),
             payload=dict(force=force,to_province_id=path[-1],army_id=army_id,
                          target_house=dest["house"],attack=False))
    result=apply_house_command(cmd,set(graph),{},{},{},adjacency=graph,
                               march_plan=(path,list(stops)),operation=op["_id"])
    return result["status"]=="completed"


def context():
    houses={h["name"]:h for h in db.houses.find() if h.get("name")}
    councils={p["_id"]:p for p in db.strategies.snapshot()}
    plans={n:councils.get(h["id"],{}) for n,h in houses.items()}
    land={p["id"]:p for p in db.province_details.snapshot() if not p.get("is_sea")}
    graph=build_province_adjacency(simulation_map())
    players={n for n,h in houses.items() if h.get("owner_id")==PLAYER_ID}
    moving=list(db.unit_movements.find({"status":"moving"}))
    return houses,plans,march_supply.Network(land,graph,plans,players,moving),moving


def propose(pact,own,foes,goal,turn,net,origins,*,path=None):
    path=path or choose_site(own,goal["target"],net.land,net.graph,net.threats,origins,net.plans)
    if not path:
        return None
    op=dict(leader=own[0],enemy=foes[0],since=pact["since"],target=goal["target"],
            path=path,started=turn,phase="Gathering",declined=[],
            fraction=threshold(net.plans.get(own[0],{}).get("traits",{})),reason="Calling for troops")
    op["_id"]=db.operations.insert_one(op)
    camps.open_site(op,net.land)
    return op


def candidates(op,own,goal,group,net,units,extra):
    dest=op["path"][0]
    committed=Counter(a["owner_house"] for a in group)
    sources={a["origin_province_id"] for a in group}
    # A supplied march cannot be faster than an unrestricted march across
    # friendly land. Avoid supply searches for unreachable or distant allies.
    from game.front_power import distances
    side=set(own)
    safe={pid:p for pid,p in net.land.items() if p.get("house") in side}
    minimum=distances(safe, net.graph, {dest})
    for n in own:
        plan=net.plans.get(n,{})
        if (n in net.controlled or committed[n]>=(2 if extra else 1) or n in op["declined"]
                or not plan or plan.get("emergency") or goal.get("replies",{}).get(n)=="Declined"):
            continue
        choices=[]
        for pid in net.estates.get(n, ()):
            p=net.land[pid]
            if (minimum.get(pid,27)>26 or p.get("house")!=n or pid in net.threats or pid in sources or p.get("occupation")
                    or p.get("siege") or p.get("hunger_weeks")):
                continue
            report=plan.get("assessment",{}).get("towns",{}).get(pid)
            if not report or not report.get("guard"):
                continue
            force=garrisons.available(p,report,campaign=True)
            if sum(force.values())<25:
                continue
            route=net.routes(n,pid,force,units,{dest}).get(dest)
            if not route or any(net.land[i].get("house") not in own for i in route[0]):
                continue
            eta=travel.points(route[0],net.land)
            if eta>26 or (pid!=dest and garrisons.supply_problem(report,force,units,
                    next(iter(route[1].values()),eta),existing=True)):
                continue
            choices.append((sum(force.values())/(1+eta/20),pid,force,route))
        for _,src,force,route in sorted(choices,reverse=True)[:(2 if extra else 1)-committed[n]]:
            yield n,src,force,route


def invite(op,own,goal,group,houses,net,units,moving,extra):
    sent=set()
    for n,src,force,route in candidates(op,own,goal,group,net,units,extra):
        if n not in sent and dispatch(op,houses[n],src,force,route,net.graph):
            sent.add(n)
            # Subsequent fronts see only the troops still stationed here.
            net.land[src]=db.province_details.find_one({"id":src})
            net.stock.pop(src,None)


def waiting_columns(own,goal,site,net,units):
    """Count only waiting armies that can physically join the proposed camp."""
    rows=db.unit_movements.indexed(status="moving",destination_province_id=goal["target"])
    for m in armies(rows,units):
        n=m["owner_house"]
        if (not m.get("field_wait") or m.get("operation") or not m.get("attack")
                or n not in own or n in net.controlled or m.get("owner_id")==PLAYER_ID
                or net.plans.get(n,{}).get("emergency")
                or goal.get("replies",{}).get(n)=="Declined"):
            continue
        stores=(db.army_supply.find_one({"_id":m["army_id"]}) or {}).get("stores",{})
        route=net.routes(n,m["current_province_id"],m["force"],units,{site},stores).get(site)
        if (route and travel.points(route[0],net.land)<=26 and
                all(net.land[i].get("house") in own for i in route[0])):
            yield m,route


def feasible_path(own,goal,net,origins,houses,units):
    """Use the same mobilization checks as dispatch, including a second wave."""
    target=net.intel.town(own[0],net.land[goal["target"]])
    if target.get("siege"):
        return None
    excluded=set(net.threats)
    for _ in range(3):
        path=choose_site(own,goal["target"],net.land,net.graph,excluded,origins,net.plans)
        if not path:
            break
        trial=dict(path=path,declined=[])
        waiting=[m for m,_ in waiting_columns(own,goal,path[0],net,units)]
        offered=waiting+[dict(owner_house=n,force=force)
                 for n,src,force,route in candidates(trial,own,goal,waiting,net,units,True)]
        support={m["owner_house"] for m in offered}
        if len(support)>=2 and (not goal.get("commander") or own[0] in support):
            attack,defense=power(offered,target,houses,units)
            if command_risk.willing(attack,defense,net.plans.get(own[0],{}).get("traits",{})):
                return path
        excluded.add(path[0])
    return None


def change_site(op,group,own,net,units,path=None):
    origins=defaultdict(list)
    for a in group:
        origins[a["owner_house"]].append(a["current_province_id"])
    path=path or choose_site(own,op["target"],net.land,net.graph,net.threats|{op["path"][0]},origins,net.plans)
    if not path:
        return False
    camps.close(op)
    op.update(path=path,progress={},reason="Rally moved away from danger")
    camps.open_site(op,net.land)
    for a in group:
        owner=a["owner_house"]
        stores=(db.army_supply.find_one({"_id":a["army_id"]}) or {}).get("stores",{})
        route=net.routes(owner,a["current_province_id"],a["force"],units,{path[0]},stores).get(path[0])
        if route and all(net.land[i].get("house") in own for i in route[0]):
            update_army(a,route=route[0],route_step=0,movement_banked=0,resupply_stops=list(route[1]),
                        target_house=net.land[path[0]]["house"],destination_province_id=path[0])
        else:
            halt(a,"Cannot reach the new rally")
    return True


def rally_targets(own,enemy):
    return {op["target"] for op in db.operations.find({"enemy":enemy}) if op["leader"] in own}


def local_goal(pact,own,foes,turn,net):
    """Consider calls for help and nearby enemy settlements every four weeks."""
    leader=pact["house"]
    if (leader in net.controlled or turn<pact.get("rally_after",0)
            or net.plans.get(leader,{}).get("emergency")):
        return
    requests={r["target"] for r in db.field_requests.find({"owner":leader})
              if r["until"]>turn and r["enemy"] in foes}
    if not requests and (turn//WEEK+own.index(leader))%4:
        return
    border={j for i,p in net.land.items() if p.get("house")==leader
            for j in net.graph.get(i,())}
    reserved=rally_targets(own,foes[0])
    primary=treaty(own[0],foes[0]).get("campaign_goal") or {}
    reserved.update([primary.get("target"),pact.get("blocked_goal")])
    options=[i for i in (border|requests)-reserved if i in net.land
             and net.land[i].get("house") in foes and not net.land[i].get("siege")]
    if options:
        target=min(options,key=lambda i:(i not in requests,sum((net.intel.town(leader,net.land[i]).get("units") or {}).values()),i))
        return dict(kind="Capture",target=target,commander=leader)


def review(turn):
    pacts=[p for p in db.house_relations.find({"relation":"war"})
           if conflicts.recruiting_front(p) and p.get("conflict")]
    pacts.sort(key=lambda p:bool(p.get("secondary")))
    units=load_all_units()
    active={(p["house"],p["target_house"],p["since"]):p for p in pacts}
    for op in db.operations.find():
        front=active.get((op["leader"],op["enemy"],op["since"]))
        shared=(front or {}).get("campaign_goal") or {}
        if not front or (not front.get("secondary") and
                         (shared.get("kind")!="Capture" or shared.get("target")!=op["target"])):
            finish(op,columns(op,units),"Operation ended")
    if not pacts:
        return []
    houses,plans,net,moving=context()
    from game import field_command
    from game.siege import can_join
    calls={pid:field_command.siege_call(p,net.intel,units) for pid,p in net.land.items() if p.get("siege")}
    field_command.supply_sieges(calls,net)
    events=[]
    for pact in pacts:
        a,b=pact["house"],pact["target_house"]
        own,foes=conflicts.sides(a,b,pact)
        op=lookup(a,b)
        if pact.get("secondary"):
            goal=dict(target=op["target"],commander=a) if op else local_goal(pact,own,foes,turn,net)
            own=[a]+[n for n in own if n!=a]
        else:
            goal=pact.get("campaign_goal")
        if not goal or goal.get("kind","Capture")!="Capture":
            continue
        target=net.intel.town(a,net.land.get(goal["target"]))
        if not target or target.get("house") not in foes or len(own)<2:
            if op:
                finish(op,columns(op,units),"Target no longer contested")
            continue
        support=None
        if target.get("siege") and op and op["phase"]=="Gathering" and a not in net.controlled:
            group=columns(op,units)
            if target.get("fogged"):
                # Approach only friendly ground to gain sight before committing.
                path=op["path"][-2:]
                site=net.land[path[0]]
                if (len(path)==2 and site.get("house") in own and path[0] not in net.threats
                        and not (site.get("occupation") or site.get("siege") or site.get("hunger_weeks"))):
                    if op["path"]!=path:
                        change_site(op,group,own,net,units,path)
                        group=columns(op,units)
                    if not group:
                        invite(op,own,goal,group,houses,net,units,moving,False)
                    op["reason"]="Scouting siege from friendly ground"
                    scouts=columns(op,units)
                    eta=min((m["weeks"] for m in scouts),default=0)
                    if eta<op.get("scout_eta",eta+1):
                        op["scout_progress"]=turn
                    op["scout_eta"]=eta
                    if scouts and turn-op.get("scout_progress",turn)<command_risk.patience(plans.get(a,{}).get("traits",{}))*WEEK:
                        db.operations.update_one({"_id":op["_id"]},op)
                        continue
                finish(op,group,"No safe approach to scout siege")
                continue
            support=calls.get(op["target"])
            if (not support or support["caller"] not in own or not can_join(a,target)):
                finish(op,group,"Siege held by another side")
                continue
            if support["secure"]:
                finish(op,group,"Allied siege secure, available for other objectives")
                continue
        if not op:
            if a in net.controlled or turn<pact.get("rally_after",0) or goal["target"] in rally_targets(own,b):
                continue
            origins=defaultdict(list)
            for pid,p in net.land.items():
                if p.get("house") in own:
                    origins[p["house"]].append(pid)
            path=feasible_path(own,goal,net,origins,houses,units)
            if not path:
                continue
            op=propose(pact,own,foes,goal,turn,net,origins,path=path)
            if not op:
                continue
            from game.field_command import redirect
            for m,route in waiting_columns(own,goal,path[0],net,units):
                redirect(m,route,net.land[path[0]],"Reinforcements requested at camp",op["_id"])
            if net.controlled.intersection(own):
                events.append(("alert",f"{a} calls for a rally at {net.land[op['path'][0]]['name']} to take {target['name']}. Review in Wars.",op["path"][0]))
        group=columns(op,units)
        for army in group[:]:
            n=army["owner_house"]
            if n not in own or (n not in net.controlled and (plans.get(n,{}).get("emergency")
                    or army["origin_province_id"] in net.threats
                    or goal.get("replies",{}).get(n)=="Declined")):
                halt(army,"House withdrew from the operation")
                group.remove(army)
                op["declined"].append(n)
        if op["phase"]=="Advancing":
            if not group or (len({m["owner_house"] for m in group})<2 and not target.get("siege")):
                finish(op,group,"Joint operation lost its support",failed=True)
            continue
        site=op["path"][0]
        if (site in net.threats or net.land[site].get("house") not in own or net.land[site].get("hunger_weeks") or
                net.land[site].get("siege") or net.land[site].get("occupation")):
            if change_site(op,group,own,net,units):
                db.operations.update_one({"_id":op["_id"]},op)
            else:
                finish(op,group,"Rally no longer safe",failed=True)
            continue
        camps.open_site(op,net.land)
        potential,required=power(group,target,houses,units)
        invite(op,own,goal,group,houses,net,units,moving,
               turn-op["started"]>=2*WEEK and not command_risk.willing(potential,required,plans.get(a,{}).get("traits",{})))
        group=columns(op,units)
        ready=[]
        stocks={}
        distance=travel.points(op["path"],net.land)
        for army in group:
            record=db.army_supply.find_one({"_id":army["army_id"]}) or {}
            army["short"]=record.get("short",{})
            weeks=march_supply.weeks(record.get("stores",{}),march_supply.upkeep(army["force"],units))
            stocks[army["army_id"]]=weeks
            if army["current_province_id"]==site and not army["short"] and weeks>=distance:
                ready.append(army)
        attack,defense=power(ready,target,houses,units)
        promised,_=power(group,target,houses,units)
        from game.war_outlook import progress
        op["camp_id"]=db.military_camps.find_one({"operation":op["_id"]})["_id"]
        decision=progress(op,turn,group,ready,attack,defense,promised,stocks,
                          db.military_freight.snapshot(),plans.get(a,{}),net.land)
        if support:
            # An existing allied siege supplies the second house for a solo relief column.
            owners={m["owner_house"] for m in ready}
            force=sum((Counter(m["force"]) for m in ready),Counter())
            eta=max((field_command.arrival(m["force"],units,op["path"],net.land) for m in ready),default=0)
            viable=(ready and all(can_join(n,target) for n in owners)
                    and field_command.relief(ready[0]["owner_house"],force,target,units,eta,leader=a))
            if viable and (support["urgent"] or attack>=promised*op["fraction"] or decision=="abort"):
                decision="advance"
            elif decision=="advance":
                decision="abort" if op["progress"]["stalled"]>=command_risk.patience(plans.get(a,{}).get("traits",{})) else "wait"
        if decision=="advance":
            for army in group:
                if army not in ready:
                    halt(army,"Rally departed")
                    continue
                update_army(army,route=op["path"],route_step=0,movement_banked=0,resupply_stops=[],
                            destination_province_id=op["target"],attack=True,target_house=target["house"],
                            joint=True)
            camps.close(op)
            op.update(phase="Advancing",reason="Reinforcing allied siege" if support else "Marching together")
        elif decision=="abort":
            finish(op,group,"Rally stalled",failed=True)
            db.house_relations.update_one({"_id":pact["_id"]},{"rally_after":turn+8*WEEK})
            if net.controlled.intersection(own):
                events.append(("alert",f"{a} called off the stalled rally at {net.land[site]['name']}.",site))
            continue
        elif promised<=defense or len({m["owner_house"] for m in group})<2:
            op["reason"]="Seeking reinforcements"
        else:
            op["reason"]="Waiting for troops and provisions"
        if op["phase"]=="Gathering" and group:
            camps.provision(op,group,own,net,units)
        db.operations.update_one({"_id":op["_id"]},op)
    return events


def advance(group,graph,units,opened,controlled,events):
    """Spend one common movement budget and resolve one battle for the column."""
    from game.combat import battle
    from game.siege import can_join, participants
    op=db.operations.find_one({"_id":group[0]["operation"]})
    if not op:
        release(group,"Operation ended")
        return 0
    group.sort(key=lambda m:m["owner_house"]!=op["leader"])
    first=group[0]
    route,step=first["route"],first["route_step"]
    target=db.province_details.find_one({"id":route[-1]})
    from game.visibility import Intelligence
    intel=Intelligence.current(graph)
    observed=intel.town(op["leader"],target)
    owners={m["owner_house"] for m in group}
    pact=treaty(op["leader"],op["enemy"])
    own,foes=conflicts.sides(op["leader"],op["enemy"],pact)
    if (pact.get("relation")!="war" or op["since"]!=pact.get("since") or not owners.issubset(own)
            or not target or (len(owners)<2 and not observed.get("siege")) or any(m["route"]!=route or m["route_step"]!=step or
            m["target_house"]!=target["house"] or military_relation(m["owner_house"],target["house"])!="war"
            or not can_join(m["owner_house"],observed) for m in group)):
        finish(op,group,"Joint attack cancelled")
        return 0
    for army in group:
        army["short"]=(db.army_supply.find_one({"_id":army["army_id"]}) or {}).get("short",{})
    houses={target["house"]:db.houses.find_one({"name":target["house"]})}
    attack,defense=power(group,observed,houses,units)
    if observed.get("siege"):
        from game.field_command import relief
        combined=sum((Counter(m["force"]) for m in group),Counter())
        if not relief(first["owner_house"],combined,observed,units,max(m["weeks"] for m in group),leader=op["leader"]):
            finish(op,group,"Siege cannot hold until relief",failed=True)
            return 0
    elif not command_risk.willing(attack,defense,command_risk.traits_for(op["leader"])):
        # Reopen the rally once on safe ground. Keep all existing owners and stores.
        here=db.province_details.find_one({"id":route[step]}) or {}
        if (not op.get("regrouped") and not controlled.intersection(owners|{op["leader"]})
                and attack*2>=defense and here.get("house") in own and not here.get("siege")
                and not here.get("occupation") and not here.get("hunger_weeks")
                and not any(m.get("attack") and m.get("destination_province_id")==route[step]
                            for m in intel.orders(op["leader"]))
                and all(march_supply.weeks((db.army_supply.find_one({"_id":m["army_id"]}) or {}).get("stores",{}),
                                           march_supply.upkeep(m["force"],units))>=2 for m in group)):
            op.update(regrouped=True,phase="Gathering",path=route[step:],progress={},
                      reason="Holding for reinforcements")
            db.operations.update_one({"_id":op["_id"]},op)
            camps.open_site(op,{route[step]:here})
            for m in group:
                update_army(m,joint=False,attack=False,route=[route[step]],route_step=0,
                            destination_province_id=route[step],target_house=here["house"],movement_banked=0)
            return 0
        finish(op,group,"Defenses now exceed combined strength",failed=True)
        return 0
    bank=first["movement_banked"]+min(a["speed"] for a in group)
    pid=route[step+1]
    place=db.province_details.find_one({"id":pid})
    last=pid==route[-1]
    if (not place or pid not in graph.get(route[step],()) or
            (not last and (place.get("siege") or any(military_relation(n,place["house"])
                not in ("self","ally","vassal") for n in owners)))):
        finish(op,group,"Joint route closed",failed=True)
        return 0
    cost=travel.cost(place)
    if bank<cost or not last:
        if bank>=cost:
            step+=1
            bank-=cost
        for army in group:
            update_army(army,route_step=step,current_province_id=route[step],movement_banked=bank)
        return 0
    involved=controlled.intersection(owners|{target["house"]})
    if target.get("siege") or (target.get("walls") and target.get("units")):
        siege=target.get("siege") or dict(army=first["army_id"],attacker=first["owner_house"],weeks=0,hunger=0)
        siege["members"]=dict(participants(siege))
        for army in group:
            siege["members"][army["army_id"]]=army["owner_house"]
            update_army(army,operation=None,joint=False,besieging=True,route_step=step+1,
                        current_province_id=pid,movement_banked=0)
        db.province_details.update_one({"id":pid},{"siege":siege})
        opened.add(pid)
        if involved:
            events.append(("alert",f"{', '.join(sorted(owners))} besiege {target['name']}.",pid))
        finish(op,[],"Siege begun")
        return 0
    force=dict(sum((Counter(m["force"]) for m in group),Counter()))
    won,message=battle(first,force,target,route[step],graph,units,participants=group)
    for army in group:
        update_army(army,status="victory" if won else "defeat",current_province_id=army.get("after_battle",pid))
    if involved:
        events.append(("alert",message,pid))
    finish(op,[],"Battle resolved")
    return 1


def panels(own,foes,viewer,land):
    result=[]
    for op in db.operations.find({"enemy":foes[0]}):
        if op["leader"] not in own or op["target"] not in land:
            continue
        pact=treaty(op["leader"],foes[0])
        if pact.get("relation")=="war" and pact.get("since")==op["since"]:
            result.append(describe(op,viewer,land))
    return result


def panel(own,foes,viewer,land):
    op=lookup(own[0],foes[0])
    pact=treaty(own[0],foes[0])
    if not op or op["since"]!=pact.get("since") or (pact.get("campaign_goal") or {}).get("target")!=op["target"]:
        return None
    return describe(op,viewer,land)


def describe(op,viewer,land):
    group=columns(op,load_all_units())
    rows=[]
    site=op["path"][0]
    for m in group:
        n=m["owner_house"]
        state="Advancing" if m.get("joint") else "At rally" if m["current_province_id"]==site else f"{m['weeks']} weeks away"
        rows.append(dict(house=n,count=sum(m["force"].values()),state=state))
    mine=any(r["house"]==viewer for r in rows)
    choices=[]
    if not mine and op["phase"]=="Gathering":
        for pid,p in land.items():
            if not p.get("is_sea") and not p.get("siege"):
                for army in roster(p,viewer)[0]:
                    choices.append(dict(id=army["id"],name=army["name"],count=sum(army["force"].values()),town=p["name"]))
    present=sum(r["count"] for r in rows if r["state"]=="At rally")
    return dict(op,camp=db.military_camps.find_one({"operation":op["_id"]}),rows=rows,mine=mine,choices=choices,total=sum(r["count"] for r in rows),present=present)


def action(pact,form,turn):
    a,b=pact["house"],pact["target_house"]
    own,foes=conflicts.sides(a,b,pact)
    leader=own[0]
    primary=treaty(leader,foes[0])
    goal=primary.get("campaign_goal") or {}
    verb=form.get("operation")
    if (str(primary.get("since"))!=form.get("since") or primary.get("relation")!="war"
            or a not in own or b!=foes[0] or pact.get("relation")!="war"):
        raise ValueError("Review the current war first.")
    if verb=="propose":
        target=form.get("target")
        if len(own)<2 or lookup(a,b) or not target:
            raise ValueError("Each commander may lead one rally per war with allied support.")
        if a==leader:
            if goal.get("kind")!="Capture" or goal["target"]!=target:
                raise ValueError("Choose a shared capture objective first.")
        else:
            goal=dict(target=target,kind="Capture")
            own=[a]+[n for n in own if n!=a]
        if target in rally_targets(own,b):
            raise ValueError("An allied rally already targets that settlement.")
        houses,plans,net,moving=context()
        if net.land.get(goal["target"],{}).get("house") not in foes:
            raise ValueError("The target has changed hands.")
        origins={n:[i for i,p in net.land.items() if p.get("house")==n] for n in own}
        op=propose(pact,own,foes,goal,turn,net,origins)
        if not op:
            raise ValueError("No safe, stocked rally point within reach of the objective.")
        return "Rally proposed at "+net.land[op["path"][0]]["name"]+". Choose an army to contribute."
    op=db.operations.find_one({"_id":form.get("key")})
    if (not op or op["leader"] not in own or op["enemy"]!=b
            or op["since"]!=treaty(op["leader"],b).get("since")):
        raise ValueError("This operation is no longer active.")
    units=load_all_units()
    group=columns(op,units)
    mine=[m for m in group if m["owner_house"]==a]
    if verb=="cancel" and a==op["leader"]:
        finish(op,group,"Leader cancelled the operation")
        return "Operation cancelled. Armies have halted at their current positions."
    if verb=="withdraw":
        release(mine,"Withdrew from the operation")
        db.operations.update_one({"_id":op["_id"]},{"declined":sorted(set(op["declined"])|{a})})
        return "Your house is no longer participating."
    if verb=="join" and not mine and op["phase"]=="Gathering":
        houses,plans,net,moving=context()
        site=op["path"][0]
        if site in net.threats or net.land[site].get("house") not in own or net.land[site].get("siege"):
            raise ValueError("The rally point is unsafe.")
        for pid,p in net.land.items():
            for army in roster(p,a)[0]:
                if army["id"]!=form.get("army") or p.get("siege"):
                    continue
                route=net.routes(a,pid,army["force"],units,{site}).get(site)
                if not route or any(net.land[i].get("house") not in own for i in route[0]) or not dispatch(op,houses[a],pid,army["force"],route,net.graph,army["id"]):
                    raise ValueError("No supplied land route from that army to the rally.")
                db.operations.update_one({"_id":op["_id"]},{"declined":[x for x in op["declined"] if x!=a]})
                return "Your army has joined the operation under your command."
    raise ValueError("Review your army and the current operation.")


def intelligence(land,graph,moving,priorities,protected):
    """Only scouts with local sight can report an actual assembly."""
    from game.visibility import Intelligence
    intel=Intelligence(land,graph,moving)
    for op in db.operations.find({"phase":"Gathering"}):
        pid=op["path"][0]
        present={m["owner_house"] for m in moving if m.get("operation")==op["_id"] and m["current_province_id"]==pid}
        if len(present)<2:
            continue
        pact=treaty(op["leader"],op["enemy"])
        if pact.get("relation")!="war" or pact.get("since")!=op["since"]:
            continue
        own,foes=conflicts.sides(op["leader"],op["enemy"],pact)
        observers=[n for n in foes if pid in intel.view(n)[0]]
        if not observers:
            continue
        # Reinforce exposed border towns; do not reveal the operation's private target.
        for i in graph.get(pid,()):
            if land.get(i,{}).get("house") in observers:
                protected[land[i]["house"]].add(i)
        for n in observers:
            priorities[n][pid]=max(priorities[n][pid],45)
            for i,p in land.items():
                if p.get("house") in present and i!=pid and any(
                        land.get(j,{}).get("house")==n for j in graph.get(i,())):
                    priorities[n][i]=max(priorities[n][i],20)
