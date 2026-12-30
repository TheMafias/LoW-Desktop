"""Trace actual resource ticks and focus choices in disposable AI campaigns."""
from overhaul_trial import *
import game.engine as engine
import game.specialization as sp
from game.economy import calculate_temperature,workforce
from game.storehouse import town_tier
orig=sp.choose
flows=engine.weekly_flows
choices=[]
rows=[]
week=0
def choose(p,target):
    f=sys._getframe(1).f_locals
    choices.append(dict(week=week,name=p['name'],target=target,scores=dict(f["scores"]),rich=p.get("richness",{}),benefits=f["benefits"],staff=f["staff"],report=f["report"],towns=len(f["local_reports"])))
    return orig(p,target)
def trace(*args,**kwargs):
    capture=sys._getframe(1).f_code.co_name=="_apply_resources"
    for entry in flows(*args,**kwargs):
        p,_,fl,net=entry
        if capture:
            rows.append(dict(w=week,name=p["name"],house=p["house"],temp=calculate_temperature(p),tier=town_tier(p),staff=round(workforce(p)["ratio"],2),units=p.get("units"),siege=bool(p.get("siege")),build=[x["name"] for x in p["buildings_state"] if x["status"]=="finished"],fund=fl["funding"],**{g:[p["stockpiles"].get(g,0),fl["production"].get(g,0),fl["consumption"].get(g,0),net.get(g,0)] for g in ("Food","Metal","Metal Ore","Tools")}))
        yield entry
engine.weekly_flows=trace
sp.choose=choose
random.seed(42)
with tempfile.TemporaryDirectory() as root:
    app,_=create_app(root)
    app.extensions["campaigns"].new("Trial","marches","rowan","standard")
    db.campaign.update_one({"_id":"info"},{"weather_seed":42})
    db.houses.update_one({"id":"rowan"},{"owner_id":None})
    try:
        if sys.argv[2].startswith("prepared"): prepare()
        for week in range(1,int(sys.argv[1])+1):
            turn=week*WEEK
            job=db.tick_jobs.insert_one(dict(status="queued",source="calendar"))
            run_tick_job(job,schedule(turn),PLAYER_ID,day=date_for(turn))
            assert db.tick_jobs.find_one({"_id":job})["status"]=="finished",week
            if week%26==0 or week==1 or week==int(sys.argv[1]):
                Path("reports/overhaul/"+sys.argv[2]+"-trace.json").write_text(json.dumps([choices,rows]))
                print(week,len(rows),len(choices),flush=True)
    finally:
        db.close()
