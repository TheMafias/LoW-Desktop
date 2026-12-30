"""Replay a disposable copy of a campaign without player decisions or autosaves."""
from collections import Counter
from pathlib import Path
import json, random, shutil, sys, tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from game import deals, rivals, payroll
from game.conflicts import forces
from helpers.units_helper import load_all_units
from game.storage import Collection,db
from game.calendar import schedule,date_for,day_label,WEEK
from game.engine import run_tick_job
from game.player import PLAYER_ID

def replay(out):
    random.seed(42)
    start=db.campaign.find_one()['turn']
    if hasattr(deals,"refresh_cash_requests"):
        deals.refresh_cash_requests(start)
    players={h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
    insert,sign,send=Collection.insert_one,deals.schedule,deals.send_shipments
    units = load_all_units()
    drawdown, desert = payroll.demobilize, payroll.desertions
    def demobilize(house,*args):
        n = drawdown(house,*args)
        if n:
            released[house["name"]] += n
        return n
    def desertions(house,*args):
        n = desert(house,*args)
        departed[house["name"]] += n
        return n
    payroll.demobilize, payroll.desertions = demobilize, desertions
    order = rivals.apply_house_command
    def recruit(command,*args,**kwargs):
        result = order(command,*args,**kwargs)
        if command["command_type"] == "train_unit" and result["status"] == "completed":
            payload = command["payload"]
            training[command["house_name"]][units[payload["unit_id"]]["tier"]] += payload["count"]
        return result
    rivals.apply_house_command = recruit
    def track(self,row):
        key=insert(self,row)
        if self.kind=="trade_offers" and row["sender"] in players and row.get("request") and not row.get("aid"):
            opening=row.get("opening",{})
            bids.append(dict(buyer=row["receiver"],good=row["resource"],amount=row["amount"],
                             gold=opening.get("Gold",0),quote=row.get("value",0),weeks=row.get("duration",1)))
        return key
    def contract(offer,turn):
        result=sign(offer,turn)
        if not offer.get("aid") and players.isdisjoint((offer["sender"],offer["receiver"])):
            kind="weekly" if offer.get("weekly") else "spot"
            totals[kind]+=1
            if offer.get("gold"): totals[kind+"Cash"]+=1
        return result
    def shipped(offer,*args):
        result=send(offer,*args)
        if not offer.get("aid") and players.isdisjoint((offer["sender"],offer["receiver"])):
            totals["shipments"]+=1
            if offer.get("gold"):
                totals["cashPayments"]+=1
                totals["gold"]+=offer["gold"]
                totals["cashGoods"]+=offer["amount"]
                amounts[offer["resource"]]+=offer["amount"]
                costs[offer["resource"]]+=offer["gold"]
        return result
    Collection.insert_one,deals.schedule,deals.send_shipments=track,contract,shipped
    try:
        for w in range(105):
            totals,amounts,costs,bids=Counter(),Counter(),Counter(),[]
            released, departed = Counter(), Counter()
            training = {h["name"]:Counter() for h in db.houses.find() if h["name"] not in players}
            turn=start+w*WEEK
            if w:
                job=db.tick_jobs.insert_one(dict(status="queued",source="calendar"))
                run_tick_job(job,schedule(turn),PLAYER_ID,day=date_for(turn))
                status=db.tick_jobs.find_one({"_id":job})
                if status["status"]!="finished": raise RuntimeError(status.get("error"))
            houses={h["name"]:h["treasury"] for h in db.houses.find()}
            ai={h["name"]:h["treasury"] for h in db.houses.find() if h["name"] not in players}
            floors={h["id"]:h["treasury"] for h in db.houses.find() if h["name"] not in players}
            low=[s["_id"] for s in db.strategies.find() if floors.get(s["_id"],1e9)<s["budget"]["reserve"]]
            needs=db.trade_needs.find_one({"_id":"current"}) or {}
            totals["metalNeeds"]=sum(r["good"]=="Metal" for r in needs.get("rows",[]))
            debt={h["name"]:h.get("wage_balance",0)//100 for h in db.houses.find()}
            pay={h["name"]:-sum(e["amount"] for e in (db.gold_books.find_one({"_id":h["id"]}) or {}).get("entries",[])
                                if e["turn"]==turn and e["label"]=="Soldier wages") for h in db.houses.find()}
            troops={name:sum(f.values()) for name,f in forces().items() if name}
            print(json.dumps(dict(totals,released=released,deserted=departed,training=training,debt=debt,pay=pay,troops=troops,week=w,date=day_label(turn),total=sum(houses.values()),ai=sum(ai.values()),
                lowest=min(ai.values()),below=low,houses=houses,bids=bids,amounts=amounts,costs=costs)),file=out,flush=True)
    finally:
        payroll.demobilize, payroll.desertions = drawdown, desert
        rivals.apply_house_command = order
        Collection.insert_one,deals.schedule,deals.send_shipments=insert,sign,send

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root,open(sys.argv[2],"x",encoding="utf8") as out:
        path=Path(root)/"trial.low"
        shutil.copyfile(sys.argv[1],path)
        db.open(path)
        try: replay(out)
        finally: db.close()
