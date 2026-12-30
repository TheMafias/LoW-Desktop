"""Disposable full-map AI trial. No access to working campaigns."""
import sys,tempfile,json,random
from pathlib import Path
from collections import Counter,defaultdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import create_app
from game.calendar import schedule,date_for,WEEK
from game.engine import run_tick_job,weekly_flows
from game.storage import db
from game.conflicts import forces
from game.player import PLAYER_ID


def prepare():
    from game.logistics import Logistics
    from game.diplomacy import change
    from game.formations import organize
    net=Logistics()
    used=set()
    for pid,p in net.places.items():
        if p.get("is_sea") or p["house"] in used:
            continue
        for dst in sorted(net.graph[pid]):
            d=net.places.get(dst)
            if not d or d.get("is_sea") or d["house"] in used or d["house"]==p["house"]:
                continue
            a,b=p["house"],d["house"]
            used.update((a,b))
            change(a,b,"war",0,aggressor=a,reason="land")
            force={"house_footman":500,"catapult":200,"militia":200}
            buildings=[dict(x,name="Tier 3 Housing") if "Housing" in x["name"] else x for x in p["buildings_state"]]
            if len(used)%6==0:
                buildings += [dict(name="Tier 2 "+name,status="finished") for name in ("Forge","Sawmill","Stonemill","Smith")]
            if len(used)%6==2:
                buildings += [dict(name="Tier 3 Mine",status="finished"),dict(name="Tier 2 Gold Mine",status="finished")]
                buildings=[dict(b,name="Tier 3 Quarry") if "Quarry" in b["name"] else b for b in buildings]
            db.province_details.update_one({"id":pid},dict(units=force,buildings_state=buildings,
                buildings=[x["name"] for x in buildings],stockpiles=dict(Food=7000,Wood=2500,Stone=2500,Planks=1500,Metal=1200,Tools=900)))
            db.province_details.update_one({"id":dst},dict(walls=2,wall_condition=100,units={"militia":300}))
            if len(used)%4:
                organize(db.province_details.find_one({"id":pid}),a,dict(army_name="Border guard",force_house_footman=300),net.units)
                key=db.province_details.find_one({"id":pid})["formations"][-1]["id"]
                db.army_supply.update_one({"_id":key},dict(stance="raid",raid_target=dst,campaign_raid=True,until=12*WEEK),upsert=True)
            else:
                db.province_details.update_one({"id":pid},{"units":{"militia":200}})
                for uid in ("house_footman","catapult"):
                    db.unit_movements.insert_one(dict(army_id="camp"+pid,army_name="Column",unit_id=uid,count=force[uid],
                        owner_house=a,owner_id=None,origin_province_id=pid,current_province_id=pid,destination_province_id=dst,
                        route=[pid,dst],route_step=0,movement_banked=0,status="moving",attack=True,target_house=b))
            break


def trial(weeks):
    random.seed(42)
    with tempfile.TemporaryDirectory() as root:
        app,_=create_app(root)
        games=app.extensions["campaigns"]
        games.new("Trial","marches","rowan","standard")
        db.campaign.update_one({"_id":"info"},{"weather_seed":42})
        db.houses.update_one({"id":"rowan"},{"owner_id":None})
        if "--prepared" in sys.argv:
            prepare()
        made,use,stock,short,spec=Counter(),Counter(),Counter(),Counter(),Counter()
        active,completed={},[]
        initial={p["id"]:p["house"] for p in db.province_details.find() if not p.get("is_sea")}
        by_spec=defaultdict(Counter)
        samples_spec=Counter()
        recruits=Counter()
        raid_bill=Counter()
        civilian=Counter()
        severity=Counter()
        from game.rules import load_trade_prices
        prices=load_trade_prices()["prices"]
        def price(goods):
            return round(sum(n*prices.get(g,1) for g,n in goods.items()),1)
        occupied=set()
        captures=attrition=under=hungry=shipments=samples=0
        try:
            for w in range(1,weeks+1):
                turn=w*WEEK
                job=db.tick_jobs.insert_one(dict(status="queued",source="calendar"))
                run_tick_job(job,schedule(turn),PLAYER_ID,day=date_for(turn))
                if db.tick_jobs.find_one({"_id":job})["status"]!="finished":
                    raise RuntimeError(w)
                towns=[p for p in db.province_details.find() if not p.get("is_sea")]
                camps={p["id"] for p in towns if p.get("siege")}
                for pid in set(active)-camps:
                    completed.append(w-active.pop(pid))
                for pid in camps:
                    active.setdefault(pid,w)
                held={p["id"] for p in towns if p.get("occupation")}
                captures+=len(held-occupied)
                occupied=held
                hungry+=sum(bool(p.get("hunger_weeks")) for p in towns)
                under+=sum(sum(p.get("garrison_short",{}).values()) for p in towns)
                for a in db.army_supply.find():
                    under+=sum(a.get("short",{}).values())
                    attrition+=a.get("missed",0)>=2
                shipments+=len(list(db.military_freight.find()))
                for p in towns:
                    recruits.update(job["unit_id"] for job in p.get("units_state",[]))
                if w%4==0:
                    from game.logistics import Logistics
                    from game.caravans import freight_plan
                    from game.engine import current_market
                    network=Logistics()
                    freight=freight_plan(current_market(),logistics=network)
                    network.plan(freight)
                    for p,_,flows,net in weekly_flows(towns,logistics=network,freight=freight):
                        for g,n in net.items():
                            if n<0:
                                left=max(0,p["stockpiles"].get(g,0))/-n
                                severity["critical" if left<=1 else "warning" if left<=4 else "deficit"]+=1
                        group=p.get("specialization") or "General"
                        by_spec[group].update(flows["production"])
                        samples_spec[group]+=1
                        domestic=Counter(flows["consumption"])
                        for _,bill in network.charges[p["id"]]:
                            domestic.subtract(bill)
                        for uid,n in network.garrisons[p["id"]].get("units",{}).items():
                            from helpers.units_helper import load_all_units
                            domestic.subtract({k.title():v*n for k,v in load_all_units()[uid]["upkeep"].items()})
                        civilian.update(+domestic)
                        made.update(flows["production"])
                        use.update(flows["consumption"])
                        stock.update(p["stockpiles"])
                        short.update(k for k,n in net.items() if n<0 and p["stockpiles"].get(k,0)+n<=0)
                        samples+=1
                from helpers.units_helper import load_all_units
                units=load_all_units()
                raiding={a["_id"] for a in db.army_supply.find() if a.get("raid_target")}
                for p in towns:
                    for a in p.get("formations",[]):
                        if a["id"] in raiding:
                            for u,n in a["force"].items():
                                raid_bill.update({g.title():cost*n for g,cost in units[u]["upkeep"].items()})
                if w%13==0:
                    print(w,"weeks",captures,"captures",len(camps),"sieges",flush=True)
            def avg(c):
                return {k:round(v/samples,2) for k,v in c.items()}
            rows=list(db.raids.find())
            armies=forces()
            for p in towns:
                spec[p.get("specialization") or ("Transition" if p.get("transition") else "None")]+=1
            loot=sum((Counter(r.get("goods",{})) for r in rows if r.get("kind")=="raid"),Counter())
            result=dict(domestic_use=avg(civilian),deficit_samples=severity,raid_value=price(loot),raid_upkeep=price(raid_bill),permanent_changes=[dict(town=p["name"],before=initial[p["id"]],after=p["house"]) for p in towns
                               if not p.get("occupation") and initial[p["id"]]!=p["house"]],
                specialization_yields={k:{g:round(n/samples_spec[k],2) for g,n in totals.items()} for k,totals in by_spec.items()},
                training_batch_weeks=recruits,weeks=weeks,samples=samples,production=avg(made),consumption=avg(use),stocks=avg(stock),
                house_stock={k:round(v*len(towns)/len(armies),1) for k,v in avg(stock).items()},
                shortages=short,house_armies=armies,composition=sum(armies.values(),Counter()),
                under_per_week=under/weeks,hunger_town_weeks=hungry,attrition_army_weeks=attrition,
                siege_lengths=completed,ongoing=len(active),captures=captures,held=len(occupied),
                raids=Counter(r.get("kind") for r in rows),gross_loot=sum((Counter(r.get("goods",{})) for r in rows),Counter()),
                military_convoy_weeks=shipments,specializations=spec)
            print(json.dumps(result,indent=2))
        finally:
            db.close()


if __name__=="__main__":
    trial(int(sys.argv[1]))
