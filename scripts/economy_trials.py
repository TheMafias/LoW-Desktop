"""Run repeatable economic stress tests in disposable campaigns. Never open live saves."""
import argparse
from collections import Counter
from contextlib import ExitStack
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import create_app
from game import calendar
from game.diplomacy import change, peace
from game.engine import run_tick_job
from game.player import PLAYER_ID
from game.storage import db

CASES = ("normal","cold","heat","war","lean","peace")


def trial(case, seed, years):
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        app,_ = create_app(temp)
        stack.callback(db.close)
        with patch("game.campaigns.secrets.randbits",return_value=seed):
            app.extensions["campaigns"].new("Trial","marches","rowan","lean" if case=="lean" else "standard")
        if case=="lean":
            # The normal difficulty selector applies only to the player.
            for p in db.province_details.find():
                db.province_details.update_one({"id":p["id"]},{"stockpiles":{k:150 for k in p["stockpiles"]}})
        original = calendar.weather
        def weather(turn,seed=None):
            season,week,duration,temp = original(turn,seed)
            if case=="cold" and season=="Winter":
                temp = max(0,temp-12)
            if case=="heat" and season=="Summer":
                temp = min(100,temp+12)
            return season,week,duration,temp
        for module in ("calendar","engine","provisions"):
            stack.enter_context(patch("game."+module+".weather",weather))
        hungry = deaths = projects = 0
        deficits, debt, raids = Counter(),Counter(),set()
        weeks = (years*365+6)//7
        shipments = set()
        for week in range(1,weeks+1):
            turn = week*7
            if case=="war":
                for a,b in (("Arden","Vey"),("Gale","Dusk"),("Ash","Pike")):
                    if not db.house_relations.find_one({"house":a,"target_house":b,"relation":"war"}):
                        change(a,b,"war",turn-7,aggressor=a,reason="land")
            steps = calendar.schedule(turn)
            key = db.tick_jobs.insert_one(dict(status="queued",requested_by=PLAYER_ID,selected=steps,source="calendar"))
            run_tick_job(key,steps,PLAYER_ID,day=calendar.date_for(turn))
            job = db.tick_jobs.find_one({"_id":key})
            if job["status"]!="finished":
                raise RuntimeError((week,job.get("error")))
            if case=="peace":
                # Enforce peace between weekly reviews, including after revolts.
                for r in db.house_relations.find({"relation":"war"}):
                    if r["house"]<r["target_house"]:
                        peace(r["house"],r["target_house"],turn)
            towns = [p for p in db.province_details.find() if p["house"]!="Rowan"]
            for p in towns:
                deaths += p.get("starvation_deaths",0)
                hungry += int(bool(p.get("hunger_weeks")))
                if p.get("siege"):
                    raids.add(p["siege"]["army"])
                debt.update(k for k,v in p["stockpiles"].items() if v<0)
                projects += sum(s["status"]!="finished" for s in p.get("buildings_state",[]))
            shipments.update(t["_id"] for t in db.caravans.find() if t["automatic"])
            reports = [r for plan in db.strategies.find() for r in plan["assessment"]["towns"].values()]
            for r in reports:
                deficits.update(k for k,v in r["use"].items() if v>r["production"].get(k,0))
            if week%52==0 or week==weeks:
                houses = [h for h in db.houses.find() if h["name"]!="Rowan"]
                print(json.dumps(dict(case=case,seed=seed,week=week,towns=len(towns),
                    population=sum(p["population"] for p in towns),deaths=deaths,hunger=hungry,
                    negative=debt,deficits=deficits,treasury=median(h["treasury"] for h in houses),
                    shipments=len(shipments),sieges=len(raids),construction_weeks=projects,
                    stock={k:median(p["stockpiles"].get(k,0) for p in towns) for k in towns[0]["resources"]},
                    staffed=round(sum(min(r["jobs"],r["workers"]) for r in reports)/max(1,sum(r["jobs"] for r in reports)),3),
                    buildings=Counter(s["name"] for p in towns for s in p["buildings_state"] if s["status"]=="finished"))),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case",choices=CASES)
    parser.add_argument("--seed",type=int,default=71425)
    parser.add_argument("--years",type=int)
    args=parser.parse_args()
    trial(args.case,args.seed,args.years or (10 if args.case=="peace" else 5))
