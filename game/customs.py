"""Directional commercial policy and safe routing for loaded and planned freight."""
from game import travel
from heapq import heappush, heappop
from game.storage import db
from game.accords import PENALTIES,grievance,resolve,house
from game.strategy import remember


def restrict(actor,target,kind,good,turn,remove=False):
    from game.commerce import GOODS
    if actor==target or kind not in PENALTIES:
        raise ValueError("Choose another house and a restriction.")
    if kind in ("imports","exports"):
        if good not in GOODS:
            raise ValueError("Choose a resource.")
    else:
        good=""
    key="|".join((actor,target,kind,good))
    existing=db.restrictions.find_one({"_id":key})
    if remove:
        db.restrictions.delete_one({"_id":key})
        resolve(target,actor,key,turn)
    elif not existing:
        db.restrictions.insert_one(dict(_id=key,actor=actor,target=target,kind=kind,good=good))
        grievance(target,actor,key,turn,True)
        remember(target,actor,("Restricted "+kind+" "+good).strip(),-PENALTIES[kind],turn,104,public=True)


def permits(p,foreign,kind):
    if p.get("house")==foreign:
        return True
    policy=p.get("commercial") or {}
    return policy.get("exceptions",{}).get(foreign,{}).get(kind,policy.get(kind,True))


def direct(src,dst,good,rules=None):
    a,b=src["house"],dst["house"]
    if a==b:
        return True
    if not permits(src,b,"trade") or not permits(dst,a,"trade"):
        return False
    for r in rules if rules is not None else db.restrictions.find():
        if {r["actor"],r["target"]}!={a,b}:
            continue
        if r["kind"]=="embargo" or (r["good"]==good and r["kind"]==("exports" if r["actor"]==a else "imports")):
            return False
    return True


def path(places,graph,sea,start,end,sender,wars,rules,risk_for=None,military=False):
    blocked={r["actor"] for r in rules if r["kind"]=="transit" and r["target"]==sender}
    enemies = wars.get(sender,())
    if hasattr(graph, "shortest"):
        # A clear shortest road is also optimal under nonnegative risk.
        # If anything changes its cost or legality, run the full search below.
        route = graph.shortest(start,end)
        if not route:
            return []
        for i in range(1,len(route)):
            nxt = route[i]
            p = places.get(nxt)
            if not p or sea.get(nxt) or p.get("siege") or p.get("occupation"):
                break
            owner = p.get("house")
            if owner in enemies or (nxt != end and (owner in blocked or not permits(p,sender,"transit"))):
                break
            if enemies and any(g["owner_house"] in enemies for g in p.get("foreign_units",())):
                break
            if risk_for and risk_for(route[i-1],nxt):
                break
        else:
            return list(route)
    # The road graph is undirected. Remaining terrain cost is a lower
    # bound even under embargoes, sieges and raids. Use path order to
    # break ties exactly like the original lowest-cost search.
    hops = {}
    if hasattr(graph,"shortest"):
        graph.shortest(end,start)
        hops = graph.hops[end]
    queue=[(0,[start],0)]
    best={start:(0,[start])}
    seen=set()
    entry={}  # What entering each town costs, or None where the sender may not pass.
    def toll(nxt):
        p=places.get(nxt)
        if not p or sea.get(nxt) or (p.get("siege") and not (military and nxt==end)):
            return None
        owner=p.get("house")
        if owner in enemies or (nxt!=end and (owner in blocked or not permits(p,sender,"transit"))):
            return None
        return travel.cost(p)+4*bool(p.get("occupation"))+sum(
            3 for g in p.get("foreign_units",()) if g["owner_house"] in enemies)
    while queue:
        _,route,score=heappop(queue)
        pid=route[-1]
        if pid in seen:
            continue
        seen.add(pid)
        if pid==end:
            return route
        for nxt in graph.get(pid,()):
            if nxt in seen:
                continue
            if nxt not in entry:
                entry[nxt]=toll(nxt)
            if entry[nxt] is None:
                continue
            cost=score+entry[nxt]+(risk_for(pid,nxt) if risk_for else 0)
            candidate=(cost,route+[nxt])
            if nxt not in best or candidate<best[nxt]:
                best[nxt]=candidate
                heappush(queue,(cost+hops.get(nxt,0),candidate[1],cost))
    return []


def delivered(trip,turn):
    from game.rules import load_trade_prices
    a,b=trip["sender"],trip["receiver"]
    good=trip["resource"]
    value=trip["amount"]*load_trade_prices()["prices"].get(good,1)
    town=db.province_details.find_one({"id":trip["destination"]}) or {}
    need=(house(b).get("treasury",0)<=100+trip["amount"] if good=="Gold" else
          (good=="Food" and town.get("hunger_weeks") or town.get("stockpiles",{}).get(good,0)<=0))
    key=a+"|"+b
    past=db.relief_history.find_one({"_id":key}) or {}
    count=past.get("count",0) if turn-past.get("turn",0)<=91 else 0
    benefit=min(20,int(value*(2 if need else 1)/(30*(1+count)**.5)))
    if trip.get("formal"):
        benefit=15*min(1,trip["amount"]/trip["formal"])
    if benefit:
        remember(b,a,"Delivered assistance",benefit,turn,104)
    db.relief_history.update_one({"_id":key},{"count":count+1,"turn":turn},upsert=True)
