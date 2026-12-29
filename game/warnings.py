"""Formal demands have independent response and compliance deadlines."""
from game.storage import db
from game.bulletin import diplomatic_report
from game.calendar import WEEK
from game.strategy import remember
from game.player import PLAYER_ID
from game import accords, conflicts

LABELS={"blockade":"Lift the naval blockade","passage":"Withdraw your troops","raid":"Cease raiding our territory",
        "trade":"Stop intercepting our trade","supplies":"Stop intercepting our supplies"}
REACTIONS={"fulfilled":5,"refused":-10,"broken":-30}


def offense(owner,other,kind,turn,army=None):
    key="|".join([owner,other,kind])
    db.incidents.update_one({"_id":key},dict(owner=owner,other=other,kind=kind,last=turn,army=army),upsert=True)
    if kind!="passage":
        label={"blockade":"Naval blockade","raid":"Border raid","trade":"Caravan raid","supplies":"Supply interception"}[kind]
        accords.grievance(owner,other,label,turn)
        remember(owner,other,label,-15,turn,104,public=True)


def options(name,turn):
    return [dict(r,label=LABELS[r["kind"]]) for r in db.incidents.find()
            if (r["owner"]==name and (r.get("status") in ("pending","accepted") or
                r["last"]>=turn-2*WEEK and r.get("until",0)<=turn))
            or (r["other"]==name and r.get("status") in ("pending","accepted"))]


def change(name,key,action,turn):
    r=db.incidents.find_one({"_id":key})
    if not r:
        raise ValueError("This warning is no longer available.")
    if action=="issue" and name==r["owner"]:
        if r.get("status") in ("pending","accepted") or r.get("until",0)>turn or r["last"]<turn-2*WEEK:
            raise ValueError("Warning unavailable.")
        state=dict(status="pending",due=turn+WEEK)
    elif name==r["other"] and r.get("status")=="pending" and action in ("accept","refuse"):
        if action=="refuse":
            return finish(r,"refused",turn)
        state=dict(status="accepted",due=turn+2*WEEK,accepted=turn)
    else:
        raise ValueError("No applicable warning.")
    db.incidents.update_one({"_id":key},state)
    return LABELS[r["kind"]]+" · "+state["status"]


def finish(r,status,turn):
    remember(r["owner"],r["other"],"Formal warning "+status,REACTIONS[status],turn,104,public=True)
    db.incidents.update_one({"_id":r["_id"]},dict(status=status,until=turn+8*WEEK))
    return r["other"]+" · "+LABELS[r["kind"]]+" · "+status


def review(turn):
    events=[]
    rows=list(db.incidents.find())
    if not rows:
        return events
    power=conflicts.power_map()
    players={h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
    for r in rows:
        a,b=r["owner"],r["other"]
        status=r.get("status")
        msg=None
        if status=="pending" and r["due"]<=turn:
            plan=accords.plan(b)
            view=plan.get("views",{}).get(a,{})
            tied=bool(accords.bond(a,b))
            burden=len(list(conflicts.participants(b)))
            desperation=bool(plan.get("assessment",{}).get("needs")) and r["kind"]=="raid"
            risk=power[a]/max(1,power[b])+burden*.3+view.get("opinion",0)/100
            caution=risk>=.85+.25*desperation or tied or plan.get("emergency")
            accept=b not in players and (caution or burden>1)
            msg=change(b,r["_id"],"accept" if accept else "refuse",turn)
            if accept:
                if r["kind"]=="passage":
                    from game.orders import withdraw_visitors
                    withdraw_visitors(accords.house(b),{a})
                elif r.get("army"):
                    db.army_supply.update_one({"_id":r["army"]},dict(stance="guard",raid_target=None))
        elif status=="accepted" and turn>=r["due"]:
            msg=finish(r,"broken" if r["last"]>=turn else "fulfilled",turn)
        elif status not in ("pending","accepted") and a not in players and r.get("until",0)<=turn and r["last"]==turn:
            if (power[a]>=.3*power[b] or accords.plan(a).get("emergency") or accords.bond(a,b)):
                msg=a+" warns "+b+" · "+change(a,r["_id"],"issue",turn)
        if msg and players.intersection((a,b)):
            events.append(diplomatic_report("alert",msg,b if a in players else a,"Military"))
    return events
