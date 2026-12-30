"""Observe twenty years of normal weekly councils without touching any user save."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import create_app
from game import calendar, diplomacy, fealty, contests
from game.engine import run_tick_job
from game.player import PLAYER_ID
from game.storage import db

SEED = 20201220
END = date(calendar.EPOCH.year+20,1,1)
WEEKS = ((END-calendar.EPOCH).days+6)//7


def run():
    output = ROOT/".local"/"reigns20.jsonl"
    output.parent.mkdir(exist_ok=True)
    events = []
    change, appoint, campaign = diplomacy.change, fealty.Realm.appoint, contests.campaign

    def relation(a,b,state,turn,**kw):
        pact = diplomacy.treaty(a,b)
        change(a,b,state,turn,**kw)
        if state=="war" and pact.get("relation")!="war" and not kw.get("secondary"):
            x = kw.get("aggressor") or a
            king = db.houses.find_one({"royal":True})
            events.append(["war",x,b if a==x else a,kw.get("reason"),king["name"] if king else ""])
        elif state!="war" and pact.get("relation")=="war" and not pact.get("secondary"):
            events.append(["end",a,b,pact.get("reason")])

    def appointment(realm,v,**kw):
        old = realm.houses[v["overlord_id"]]
        vacant = not realm.land[old["name"]]
        result = appoint(realm,v,**kw)
        events.append(["office",v["region"],old["name"],v["name"],
                       "vacant" if vacant else "forfeit" if kw.get("forfeit") else "petition"])
        return result

    def canvass(realm,h,method,contacts):
        result = campaign(realm,h,method,contacts)
        events.append(["politics",h["name"],method,result])
        return result

    with TemporaryDirectory() as temp, output.open("w", encoding="utf8") as log:
        app,_ = create_app(temp)
        try:
            with patch("game.campaigns.secrets.randbits",return_value=SEED):
                app.extensions["campaigns"].new("Twenty years","marches","rowan","standard")
            db.houses.update_many({},{"owner_id":None})
            db.connection.execute("PRAGMA synchronous=OFF")
            db.connection.execute("PRAGMA journal_mode=MEMORY")
            with patch.object(diplomacy,"change",relation),patch.object(fealty.Realm,"appoint",appointment),patch.object(contests,"campaign",canvass):
                for week in range(WEEKS+1):
                    events.clear()
                    turn = week*7
                    if week:
                        steps=calendar.schedule(turn)
                        key=db.tick_jobs.insert_one(dict(status="queued",selected=steps,source="calendar"))
                        run_tick_job(key,steps,PLAYER_ID,day=calendar.date_for(turn))
                        job=db.tick_jobs.find_one({"_id":key})
                        if job["status"]!="finished":
                            raise RuntimeError((week,job.get("error")))
                    plans={p["_id"]:p for p in db.strategies.find() if p["turn"]==turn}
                    land={}
                    for p in db.province_details.find():
                        land[p["house"]]=land.get(p["house"],0)+1
                    houses={}
                    for h in db.houses.find():
                        p=plans.get(h["id"],{})
                        n=h["name"]
                        houses[n]=dict(rank=h["rank"],region=h["region"],ruler=h.get("ruler_id"),name=h.get("ruler_name"),
                            allegiance=h.get("allegiance"),due=h.get("revolt_due"),legitimacy=h.get("legitimacy",75),
                            land=land.get(n,0),goals=p.get("ambitions",[]),leader=p.get("leader"),style=p.get("personality"),
                            priority=p.get("objective"),since=p.get("project",{}).get("start"),phase=p.get("readiness",{}).get("phase"),
                            outcome=[r for r in p.get("chronicle",[]) if r["turn"]==turn])
                    log.write(json.dumps([week,str(calendar.date_for(turn)),houses,events],separators=(",",":"))+"\n")
                    if week%26==0 or week==WEEKS:
                        log.flush()
                        print(week,calendar.date_for(turn),len(plans),flush=True)
            for k,items in [("reigns",{f["_id"]:f["reigns"] for f in db.dynasties.find()}),
                            ("uprisings",[b for b in db.battles.find() if b.get("rebellion")])]:
                log.write(json.dumps([k,items])+"\n")
        finally:
            db.close()


if __name__=="__main__":
    run()
