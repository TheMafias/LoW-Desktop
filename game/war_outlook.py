"""Operational evidence for weekly rally and peace decisions."""
from collections import Counter
from game import travel, command_risk
from game.calendar import WEEK
from game.storage import db


def progress(op,turn,group,ready,attack,defense,promised,stocks,convoys,plan,land):
    """Measure actual gains. Repeated promises and stationary freight earn no extensions."""
    previous=op.get("progress") or {}
    site=op["path"][0]
    distance=travel.points(op["path"],land)
    arrived=sum(sum(m["force"].values()) for m in group if m["current_province_id"]==site)
    total=sum(sum(m["force"].values()) for m in group)
    fed=sum(min(distance,stocks.get(m["army_id"],0))*sum(m["force"].values())
            for m in group if m["current_province_id"]==site)
    eta={m["army_id"]:m["weeks"] for m in group}
    approaching=any(n<previous.get("eta",{}).get(k,n) for k,n in eta.items())
    incoming={t["_id"]:travel.eta(t,land) for t in convoys
              if not t.get("returning") and t.get("cargo") and (
                  (t.get("army") in eta and stocks.get(t["army"],0)<distance)
                  or (t.get("camp") and t["camp"]==op.get("camp_id")))}
    moving_food=any(n<previous.get("incoming",{}).get(k,n) for k,n in incoming.items())
    budget=plan.get("budget",{})
    strain=bool(plan.get("emergency") or budget.get("arrears") or
                (budget.get("wages",0)>budget.get("income",0) and
                 plan.get("assessment",{}).get("treasury",0)<budget.get("reserve",0)))
    rising=defense>1.1*previous.get("defense",defense)
    traits=plan.get("traits",{})
    viable=command_risk.willing(promised,defense,traits) and len({m["owner_house"] for m in group})>=2
    can_win=command_risk.willing(attack,defense,traits) and len({m["owner_house"] for m in ready})>=2
    improved=(arrived>previous.get("best_arrived",0) or attack>previous.get("best_attack",0)
              or fed>previous.get("best_fed",0) or total>previous.get("best_total",0))
    last=turn if improved or approaching else previous.get("last",turn)
    stalled=max(0,(turn-last)//WEEK)
    patience=5+round((plan.get("traits",{}).get("patience",50)-50)/20)
    patience+=3*viable+2*moving_food-2*rising-2*strain
    # Several weeks of provisions at the rally count toward the cost of waiting.
    food=(land[site].get("stockpiles") or {}).get("Food",0)
    if arrived and food<.2*arrived*3:
        patience-=2
    patience=max(2,patience)
    op["progress"]=dict(last=last,eta=eta,incoming=incoming,defense=defense,
        best_arrived=max(arrived,previous.get("best_arrived",0)),
        best_attack=max(attack,previous.get("best_attack",0)),
        best_total=max(total,previous.get("best_total",0)),best_fed=max(fed,previous.get("best_fed",0)),
        ready=attack,pledged=promised,viable=viable,can_win=can_win,stalled=stalled,
        undersupplied=bool(arrived and not can_win and viable and arrived==total),
        costly=strain,freight=moving_food)
    if can_win and (attack>=promised*op["fraction"] or stalled>=patience):
        return "advance"
    return "abort" if stalled>=patience else "wait"


def signals(own,foes,failures):
    from game.diplomacy import treaty
    from game.siege import participants
    pact=treaty(own[0],foes[0])
    op=db.operations.find_one(dict(leader=own[0],enemy=foes[0],since=pact.get("since"))) or {}
    data=op.get("progress") or {}
    homes={h["name"]:h.get("capital_province_id") for h in db.houses.snapshot()}
    ours=homes.get(own[0])
    theirs=homes.get(foes[0])
    offense=0
    if data.get("viable") and data.get("stalled",0)<4:
        offense=20 if data.get("can_win") else 10
    threatened=False
    for p in db.province_details.snapshot():
        if not p.get("siege"):
            continue
        attackers=set(participants(p["siege"]).values())
        if p.get("house") in foes and attackers.intersection(own):
            offense=max(offense,30 if p["id"]==theirs else 25)
        if p["id"]==ours and attackers.intersection(foes):
            threatened=True
    from game.visibility import Intelligence
    from game.world import build_province_adjacency,simulation_map
    forces=Counter()
    for row in db.unit_movements.find({"status":"moving"}):
        name=row["owner_house"]
        committed=bool(op) and row.get("operation")==op["_id"]
        attacking=row.get("attack") and row.get("target_house") in foes
        if name in own and (committed or attacking):
            forces[row.get("army_id") or row["_id"]]+=row["count"]
            if attacking:
                offense=max(offense,25)
        if ours and name in foes and row.get("attack") and row.get("destination_province_id")==ours:
            if Intelligence.current(build_province_adjacency(simulation_map())).sees(own[0],row):
                threatened=True
    hungry=sum(forces[r["_id"]] for r in db.army_supply.snapshot() if r.get("missed",0)>=2)
    blocked=pact.get("blocked_goal")
    goal=pact.get("campaign_goal") or {}
    stalled=bool(blocked and blocked==goal.get("target") and not offense)
    failures+=pact.get("failed_operations",0)
    return dict(offense=offense,failures=failures,threatened=threatened,blocked=stalled,
                supply=bool((forces and hungry*3>=sum(forces.values())) or
                            (data.get("undersupplied") and data.get("stalled",0)>=2)))


def adjustment(state,council):
    if not state:
        return 0
    traits=council.get("traits",{})
    budget=council.get("budget",{})
    deficit=max(0,budget.get("wages",0)-budget.get("income",0))
    cash=council.get("assessment",{}).get("treasury")
    broke=bool(budget.get("arrears") or (cash is not None and cash<=4*deficit))
    setbacks=(15*min(2,state["failures"])+25*state["threatened"]+20*state["supply"]
              +15*state["blocked"]+25*broke)
    resolve=(traits.get("ambition",50)+traits.get("courage",50)-100)/500
    return setbacks*(1-resolve)-state["offense"]*(1+resolve)
