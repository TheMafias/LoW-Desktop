"""Run a hands-off Three Marches campaign. Output only reports, never a live save."""
from collections import Counter, defaultdict
import csv
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import create_app
from game import calendar, diplomacy
from game.engine import run_tick_job
from game.player import PLAYER_ID
from game.storage import db


def run():
    output = ROOT/"reports"/"phase20-5"
    output.mkdir(parents=True,exist_ok=True)
    seed = 20201220
    actions = []
    outcomes = {}
    from game import contests
    original_campaign = contests.campaign
    def observe_campaign(realm,h,method,contacts):
        msg = original_campaign(realm,h,method,contacts)
        actions.append([realm.turn//7,h["name"],method,msg,realm.king.get("legitimacy",75),h["allegiance"]])
        return msg
    wars, seen, plans, phases, weeks = [], set(), {}, defaultdict(set), []
    original = diplomacy.change
    def observe(a,b,state,turn,**fields):
        primary = state=="war" and not fields.get("secondary") and diplomacy.treaty(a,b).get("relation")!="war"
        original(a,b,state,turn,**fields)
        if primary:
            name = fields.get("aggressor") or a
            target = b if a==name else a
            wars.append([turn//7,name,target,fields.get("reason"),plans.get(name,{}).get("ambitions",[""])[0]])
    with tempfile.TemporaryDirectory() as temp:
        app,_ = create_app(temp)
        try:
            with patch("game.campaigns.secrets.randbits",return_value=seed):
                app.extensions["campaigns"].new("Reigns","marches","rowan","standard")
            db.houses.update_many({},{"owner_id":None})
            start = {h["name"]:h for h in db.houses.find()}
            land = Counter(p["house"] for p in db.province_details.find())
            initial, ledger = {}, {}
            assessments = []
            with patch.object(diplomacy,"change",observe), patch.object(contests,"campaign",observe_campaign):
                for week in range(1,(365*3+6)//7+1):
                    turn = week*7
                    steps = calendar.schedule(turn)
                    job = db.tick_jobs.insert_one(dict(status="queued",selected=steps,source="calendar"))
                    run_tick_job(job,steps,PLAYER_ID,day=calendar.date_for(turn))
                    status = db.tick_jobs.find_one({"_id":job})
                    if status["status"]!="finished":
                        raise RuntimeError((week,status.get("error")))
                    houses = {h["id"]:h for h in db.houses.find()}
                    for h in houses.values():
                        for r in h.get("campaign_results",[]):
                            outcomes[h["name"],r["target"],r["turn"]] = r
                        old = start[h["name"]]
                        if old["rank"]!=h["rank"]:
                            actions.append([week,h["name"],"title",old["rank"]+" to "+h["rank"],"",h["allegiance"]])
                            start[h["name"]] = dict(old,rank=h["rank"])
                    plans = {houses[p["_id"]]["name"]:p for p in db.strategies.find()}
                    for name,p in plans.items():
                        initial.setdefault(name,p["ambitions"][0])
                        if week in (1,52,104,157):
                            r = p["readiness"]
                            assessments.append([week,name,p["rank"],p["project"]["goal"],p["objective"],r["phase"],
                                                r["military"],r["economy"],r["support"],r["overall"],
                                                houses[p["_id"]].get("allegiance")," | ".join(r["reasons"])])
                        phases[name].add(p["readiness"]["phase"])
                        for event in p["chronicle"]:
                            ledger[name,event["turn"],event["goal"]] = event["result"]
                    for r in db.house_relations.find({"relation":"war"}):
                        if not r.get("secondary") and r["house"]==r.get("aggressor"):
                            key = (r["since"]//7,r["house"],r["target_house"])
                            if key not in seen and not any(tuple(x[:3])==key for x in wars):
                                wars.append([*key,r["reason"],plans.get(r["house"],{}).get("ambitions",[""])[0]])
                            seen.add(key)
                    wardens = [h for h in houses.values() if h["rank"]=="Warden"]
                    crown = next(h for h in houses.values() if h.get("royal"))
                    weeks.append([week,crown["name"],min((w["allegiance"] for w in wardens),default=None),
                                  sum(bool(w.get("revolt_due")) for w in wardens),
                                  sum(bool(p["emergency"]) for p in plans.values()),len(wars)])
                    if week%52==0:
                        print(week,weeks[-1],Counter(ledger.values()),flush=True)
            end = Counter(p["house"] for p in db.province_details.find())
            uprisings = [[b["turn"]//7,b["attacker"],b["defender"],b["won"]] for b in db.battles.find({"rebellion":True})]
            print("wars",wars,"internal",uprisings)
            print("goals",Counter(initial.values()),"completed",Counter(g for (_,_,g),r in ledger.items() if r=="Succeeded"))
            print("rulers changed", [h["name"] for h in houses.values() if h.get("ruler_id")!=start[h["name"]].get("ruler_id")])
            print("weeks",weeks[-1],"lowest",min(x[2] for x in weeks),"warnings",sum(bool(x[3]) for x in weeks))
            def export(name,header,rows):
                with (output/("phase20-"+name+".csv")).open("w",newline="",encoding="utf8") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(header)
                    writer.writerows(rows)
            export("politics",["Week","House","Action","Event","Legitimacy","Crown allegiance"],actions)
            export("campaigns",["Week","House","Opponent","Objective met","Losses","Land score"],
                   [[t//7,n,b,r["success"],r["losses"],r["land"]] for (n,b,t),r in outcomes.items()])
            export("assessments",["Week","House","Rank","Ambition","Priority","Phase","Military","Economy","Support","Readiness","Crown allegiance","Concerns"],assessments)
            export("wars",["Week","Aggressor","Defender","Cause","Previous council ambition"],wars)
            export("rebellions",["Week","Challenger","House","Succeeded"],uprisings)
            export("weeks",["Week","Crown","Lowest warden oath","Revolt warnings","Emergencies","Cumulative wars"],weeks)
            export("history",["House","Week","Ambition","Outcome"],[[n,t//7,g,r] for (n,t,g),r in ledger.items()])
            rows = []
            for n,p in sorted(plans.items()):
                j=p["project"]
                rows.append([n,p["rank"],p["name"],", ".join(p["personality"]),land[n],end[n],initial[n],j["goal"],
                             j["current"],j["target"],j["unit"],p["readiness"]["phase"],len(phases[n]),
                             sum(r=="Succeeded" and name==n for (name,_,_),r in ledger.items()),
                             p["stage"]])
            export("rulers",["House","Rank","Leader","Personality","Start towns","End towns","First","Current",
                   "Progress","Target","Unit","Phase","Distinct phases","Achieved","Last action"],rows)
        finally:
            db.close()


if __name__=="__main__":
    run()
    import ruler_report
    ruler_report.ROOT = ROOT/"reports"/"phase20-5"
    ruler_report.build()
