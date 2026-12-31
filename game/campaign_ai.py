"""Evaluate a border operation against the local alternatives."""
from collections import Counter
from game.storage import db
from game.calendar import WEEK
from game.combat import strength,defense_bonus
from game.formations import organize,roster
from game.field import raid_rates
from game import garrisons


def border_order(name,towns,plan,graph,land,enemies,allies,units,output,turn,intel=None):
    traffic=None
    reports=plan["assessment"]["towns"]
    best=None
    preparing=bool((db.houses.read(name=name) or {}).get("preparation"))
    for town in towns:
        pid=town["id"]
        for group in town.get("formations",[]):
            if group["owner_house"]!=name:
                continue
            r=db.army_supply.find_one({"_id":group["id"]}) or {}
            if r.get("campaign_raid"):
                if (preparing or not r.get("raid_target") or r.get("missed") or r["until"]<=turn
                        or land.get(r["raid_target"],{}).get("house") in allies):
                    organize(db.province_details.find_one({"id":pid}),name,dict(army_id=group["id"],release=True),units)
                return
        if preparing or town.get("siege") or town.get("occupation"):
            continue
        report=reports[pid]
        free=garrisons.available(town,report)
        if sum(free.values())<50 or report["first"].get("Food",99)<4:
            continue
        for dst in graph.get(pid,()):
            target=land.get(dst)
            if not target or target.get("siege") or target["house"] in allies or target["house"]==name:
                continue
            foe=target["house"]
            view=plan.get("views",{}).get(foe,{})
            if foe not in enemies and (view.get("opinion",0)>-25 or view.get("fear",0)>60):
                continue
            defense=target.get("units") or {}
            att=strength(free,defense,units)
            guard=strength(defense,free,units,short=target.get("garrison_short"))
            share,rate,_=raid_rates(att,guard)
            if dst not in output:
                from game.economy import calculate_building_effects,calculate_resource_flows
                output[dst]=calculate_resource_flows(target,calculate_building_effects(target))["production"]
            benefit=sum(n*(2 if report["first"].get(k,99)<=12 else .25) for k,n in output.get(dst,{}).items())
            if traffic is None:
                # Only scan freight when there is a viable border operation.
                traffic=Counter()
                if intel is None:
                    from game.visibility import Intelligence
                    intel=Intelligence.current(graph)
                for collection in (db.caravans,db.military_freight):
                    for t in intel.cargo(name,collection.snapshot()):
                        if t.get("owner",t.get("sender"))!=name:
                            traffic[frozenset(t["path"][t["step"]:t["step"]+2])]+=1
            score=share*benefit+traffic[frozenset((pid,dst))]*15-rate*sum(free.values())*3
            if foe not in enemies:
                score-=25+view.get("fear",0)
            if score>5 and (not best or score>best[0]):
                best=score,pid,dst,free
    if best:
        _,pid,dst,free=best
        town=db.province_details.find_one({"id":pid})
        pool=roster(town,name)[1]
        picked={"force_"+u:min(n,pool.get(u,0)) for u,n in free.items()}
        if not sum(picked.values()):
            return
        organize(town,name,dict(picked,army_name=town["name"]+" Raiders"),units)
        key=db.province_details.find_one({"id":pid})["formations"][-1]["id"]
        db.army_supply.update_one({"_id":key},dict(stance="raid",raid_target=dst,campaign_raid=True,until=turn+8*WEEK),upsert=True)


def siege_order(group,target,force,guard,units,neighbors):
    supplies=[db.army_supply.find_one({"_id":a["army_id"]}) or {} for a in group]
    att=sum(strength(a["force"],guard,units,short=r.get("short")) for a,r in zip(group,supplies))
    defender=db.houses.find_one({"name":target["house"]}) or {}
    defense=strength(guard,force,units,short=target.get("garrison_short"),town=target)*(1+defense_bonus(defender,target)/100)
    around=[db.province_details.find_one({"id":n}) or {} for n in neighbors]
    relief=sum(strength(p.get("units") or {},{},units) for p in around if p.get("house")==target["house"])
    backup=sum(strength(p.get("units") or {},{},units) for p in around if p.get("house")==group[0]["owner_house"])
    left=att-.45*defense
    if att>defense*1.1 and left+.25*backup>max(200,.5*relief):
        return "assault"
    damage=sum(units[k]["siege_damage"]*n/100 for k,n in force.items())/4**max(0,target.get("walls",0)-1)
    duration=target.get("wall_condition",100)/max(.01,damage)
    if all(r.get("missed",0) for r in supplies) or (target["siege"]["weeks"]>12 and duration>52 and relief>att+backup):
        return "withdraw"
    return "siege"
