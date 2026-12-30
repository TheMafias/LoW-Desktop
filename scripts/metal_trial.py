"""Run 104 full calendar ticks on a disposable copy, without player orders."""
from collections import Counter
import json,random,sys,shutil,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from game.storage import db,Collection
from game.calendar import schedule,date_for,day_label,WEEK
from game.engine import run_tick_job
from game.player import PLAYER_ID
from game import deals

def run(weeks):
    random.seed(42)
    player={h['name'] for h in db.houses.find({'owner_id':PLAYER_ID})}
    start=db.campaign.find_one()['turn']
    print('start',day_label(start),player,flush=True)
    from game import garrisons
    if hasattr(garrisons,"reduce_upkeep"):
        reduce = garrisons.reduce_upkeep
        def monitor(*args):
            result = reduce(*args)
            if result: tally[result]+=1
            return result
        garrisons.reduce_upkeep=monitor
    insert,contract=Collection.insert_one,deals.schedule
    def track(self,row):
        key=insert(self,row)
        if self.kind=="caravans" and row.get("resource") in ("Metal","Metal Ore"):
            kind="home" if row["sender"]==row["receiver"] else "external"
            if row['sender'] not in player:
                tally[kind+row['resource']]+=row['amount']
                tally[kind+"Trips"+row['resource']]+=1
        if self.kind=="trade_offers" and row.get('resource')=='Metal':
            tally['metalOffers']+=1
        if self.kind=="house_commands" and row.get("command_type")=="disband":
            tally["disband"]+=1
        return key
    def sign(offer,turn):
        result=contract(offer,turn)
        kind="weekly" if offer.get("weekly") else "spot"
        tally[kind]+=1
        if any(g=="Metal" for _,_,g,_ in deals.terms.goods(offer)):
            tally[kind+"Metal"]+=1
        return result
    Collection.insert_one,deals.schedule=track,sign
    try:
        for w in range(weeks+1):
            tally=Counter()
            if w:
                turn=start+w*WEEK
                job=db.tick_jobs.insert_one(dict(status="queued",source="calendar"))
                run_tick_job(job,schedule(turn),PLAYER_ID,day=date_for(turn))
                result=db.tick_jobs.find_one({"_id":job})
                if result["status"]!="finished": raise RuntimeError(result.get("error"))
            towns={p["id"]:p for p in db.province_details.find() if p.get("house") and p["house"] not in player and not p.get("is_sea")}
            rows=[r for r in db.trade_needs.find_one()["rows"] if r["good"]=="Metal" and r["town"] in towns]
            metal={p["name"]:round(p["stockpiles"].get("Metal",0),2) for p in towns.values()}
            negative={k:v for k,v in metal.items() if v<0}
            tally.update(dict(week=w,needs=len(rows),short=sum(r["shortage"] for r in rows),
                recurring=sum(r.get("weekly",0)>0 for r in rows),negative=len(negative),debt=-sum(negative.values()),
                ford=metal.get("Fordmere",0),rook=metal.get("Rookwick",0),stock=round(sum(metal.values())),
                walls=sum(bool(p.get("wall_work")) for p in towns.values())))
            ford={p["name"]:dict(knights=p.get("units",{}).get("house_knight",0),
                    forge=[b["name"] for b in p["buildings_state"] if "Forge" in b["name"]],
                    ore=int(p["stockpiles"].get("Metal Ore",0)))
                  for p in towns.values() if p["house"]=="Ford"}
            recovery=[(o["sender"],o["receiver"],o["amount"],o["duration"]) for o in db.trade_agreements.find()
                      if o.get("purpose")=="Recover metal reserves"]
            print(json.dumps(dict(tally,fordTowns=ford,recovery=recovery,below=negative)),flush=True)
    finally:
        Collection.insert_one,deals.schedule=insert,contract
        if hasattr(garrisons,"reduce_upkeep"): garrisons.reduce_upkeep=reduce

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root:
        path=Path(root)/"copy.low"
        shutil.copyfile(sys.argv[1],path)
        db.open(path)
        try: run(int(sys.argv[2]) if len(sys.argv)>2 else 104)
        finally: db.close()
