"""Run with python -m scripts.benchmark_maritime. Uses only a disposable campaign."""
from collections import Counter
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json

from game import deals, engine, naval, waters
from game.calendar import WEEK, date_for, schedule, season
from game.campaigns import Campaigns
from game.storage import db


def run(stress):
    coast=naval.coastline()
    stats=Counter()
    if stress:
        # Give AI coasts a shipyard and materials. Let the AI buy every boat.
        for pid in coast:
            town=db.province_details.find_one({"id":pid})
            if town["house"]=="Crow":
                continue
            buildings=[b for b in town["buildings_state"] if "Farm" not in b["name"]]
            buildings.append(dict(name="Port",status="finished"))
            stock=dict(town["stockpiles"],Food=400,Planks=1500,Metal=500,Tools=400)
            db.province_details.update_one({"id":pid},dict(stockpiles=stock,buildings_state=buildings,
                                                         buildings=[b["name"] for b in buildings]))
    flows=engine.weekly_flows
    opening=deals.opening_terms
    navigate=waters.navigate
    order=naval.ship_order

    def production(*args,**kwargs):
        for row in flows(*args,**kwargs):
            t,effects,local,net=row
            key="coast" if t["id"] in coast else "inland"
            stats[key+" food"]+=local["production"].get("Food",0)
            stats[key+" weeks"]+=1
            stats["boat weeks"]+=t.get("fleet",{}).get("fish",0)
            priorities={b["name"]:b.get("priority","Normal") for b in effects["states"]}
            for name,gap in local["funding"].items():
                stats[priorities[name]+(" waiting" if gap else " funded")]+=1
            for shipment in local["storage"].get("shipments",[]):
                stats["auto shipments"]+=1
                stats["auto goods"]+=shipment["amount"]
            yield row

    def resources():
        with patch.object(engine,"weekly_flows",production):
            return original_resources()

    def proposals(*args):
        result=opening(*args)
        stats["viable" if result else "screened"]+=1
        return result

    def sailing(state,places,commit=False):
        result=navigate(state,places,commit)
        if commit:
            stats["landed"]+=sum(result.values())
            stats["dry"]+=sum(n["food"]==0 for n in state["nodes"].values())
            stats["fished"]+=sum(n["active"]>0 for n in state["nodes"].values())
            if winter:
                stats["winter landed"]+=sum(result.values())
        return result

    def orders(pid,owner,kind,retire):
        result=order(pid,owner,kind,retire)
        if not retire:
            stats[kind+" orders"]+=1
        return result

    original_resources=engine._apply_resources
    with patch.object(engine,"_apply_resources",resources), patch.object(deals,"opening_terms",proposals),             patch.object(waters,"navigate",sailing), patch.object(naval,"ship_order",orders):
        for week in range(1,53):
            turn=week*WEEK
            winter=season(date_for(turn))=="Winter"
            stats["winter weeks"]+=winter
            job=db.tick_jobs.insert_one({})
            engine.run_tick_job(job,schedule(turn),day=date_for(turn))
            record=db.tick_jobs.find_one({"_id":job})
            if record["status"]!="finished":
                raise RuntimeError(record)
            for t in db.province_details.find():
                key="coast" if t["id"] in coast else "inland"
                if t.get("hunger_weeks"):
                    stats[key+" hunger"]+=1
                    stats[key+" winter hunger"]+=winter
            if week%13==0:
                print("Stress" if stress else "Standard",week,dict(stats),flush=True)
    boats=waters.get()["boats"]
    stats["boats"]=len(boats)
    stats["fishing ports"]=len({b["home"] for b in boats})
    stats["ports"]=sum(naval.ready(t) for t in db.province_details.find())
    return stats


if __name__=="__main__":
    with TemporaryDirectory() as root:
        try:
            games=Campaigns(root)
            games.new("Maritime","marches","crow","standard")
            games.save("quick")
            print("Starting marriages",len(list(db.marriages.find())),flush=True)
            standard=run(False)
            games.restore(games.active,"quick")
            stress=run(True)
            print(json.dumps(dict(standard=standard,stress=stress),indent=2))
        finally:
            db.close()
