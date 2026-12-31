"""House economic policy. Forecasts and bids never change actual yields."""
from collections import Counter, defaultdict
from math import ceil

from game.calendar import WEEK
from game.planning import OUTPUT
from game.storage import db

GOODS = tuple(OUTPUT.values())
RAW = {"Metal":"Metal Ore","Tools":"Metal Ore","Slabs":"Stone","Planks":"Wood"}
ESSENTIAL = {"Wood","Food"}
INDUSTRY = {"Metal","Tools","Slabs","Planks"}


def specialize(house, towns, reports):
    """Assign each supply chain to its best local producer, with a labor constraint."""
    from game.specialization import CATEGORY
    # Keep complementary jobs together, without forcing a quota on small estates.
    def industrial_fit(p):
        r = reports[p["id"]]
        room = (r["workers"]-r["jobs"])/max(1,r["workers"])
        return (not (p.get("occupation") or p.get("siege")),
                40*(p.get("specialization")=="Industrial")+20*(p["id"]==house.get("capital_province_id"))
                +min(40,r["population"]/120)+25*room+min(30,r["production"].get("Metal",0))
                +p.get("richness",{}).get("Metal Ore",0)*.25)
    hub = max(towns,key=industrial_fit,default=None)
    for good in GOODS:
        raw = RAW.get(good,good)
        def suitability(p):
            r = reports[p["id"]]
            base = p.get("richness",{}).get(raw,0)
            if raw in ("Food","Mounts"):
                base = p.get("base_"+raw.lower()+"_richness",base)
            terrain = p.get("vegetation",0) if raw in ("Wood","Food","Mounts","Luxuries") else p.get("rockiness",0)
            labor = (r["workers"]-r["jobs"])/max(1,r["workers"])
            fit = base + terrain*.25 + 25*labor
            focus = (p.get("transition") or {}).get("target",p.get("specialization"))
            if focus and CATEGORY.get(good)==focus:
                fit += 50
            if good in INDUSTRY:
                fit += 60*(p is hub)
                fit += min(35,r["population"]/150) + min(25,r["production"].get(raw,0))
            return (not (p.get("siege") or p.get("occupation")),fit-5*len(r.get("focus",[])),p["id"])
        r = reports[max(towns,key=suitability)["id"]]
        r.setdefault("focus",[]).append(good)
    ports = [p for p in towns if p.get("coastal") and not p.get("occupation") and not p.get("siege")]
    harbor = max(ports,key=lambda p:(bool(p.get("fleet")),"Port" in p.get("buildings",[]),
                                     p.get("population",0),p["id"]),default=None)
    for p in towns:
        r = reports[p["id"]]
        r["industry_hub"] = p is hub
        r["port"] = p is harbor
        r["muster"] = p["id"]==house.get("capital_province_id") or (
            r["population"]>=4000 and r["workers"]>r["jobs"] and "Metal" in r.get("focus",[]))
        if len(INDUSTRY.intersection(r.get("focus",[])))>=2:
            r["role"] = "Manufacturing"
        if r["port"]:
            r["role"] += " and shipping"


def delivery(trip, turn):
    """Keep a bounded ledger of actual foreign deliveries, not orders or previews."""
    if trip["sender"]==trip["receiver"] or "deal_gold" not in trip:
        return
    if trip.get("resale"):
        from game.regional_market import arrived
        arrived(trip,turn)
    key = trip["receiver"]
    history = (db.imports.find_one({"_id":key}) or {}).get("history",[])
    row = dict(turn=turn,departed=trip.get("departed",turn-(len(trip.get("path") or [0])-1)*WEEK),seller=trip["sender"],good=trip["resource"],amount=trip["amount"],
               gold=trip["deal_gold"],town=trip["destination"],aid=trip.get("aid",False))
    db.imports.update_one({"_id":key},{"history":([row]+history)[:104]},upsert=True)


def buying_history(turn):
    """Count successful weeks once per partner, and demand per receiving town."""
    partners, purchases = defaultdict(set), defaultdict(list)
    for ledger in db.imports.snapshot():
        for r in ledger["history"]:
            age = turn-r["turn"]
            if r.get("aid") or not 0<=age<52*WEEK:
                continue
            if r.get("departed",r["turn"])>ledger.get("broken",{}).get(r["seller"],-1):
                partners[ledger["_id"],r["seller"]].add(age//WEEK)
            if age<6*WEEK and r.get("town"):
                purchases[ledger["_id"],r["town"],r["good"]].append(r)
    demand = {}
    for key,rows in purchases.items():
        if len({r["turn"] for r in rows})<3:
            continue
        units = sum(r["amount"] for r in rows)
        if units:
            demand[key] = dict(rate=ceil(units/6),price=sum(r.get("gold",0) for r in rows)/units)
    return partners,demand


def commercial_trust(weeks, political, memories=(), partner=None):
    if len(weeks)<3 and any(m.get("other")==partner and m.get("event")=="Broke trade agreement"
                            for m in memories):
        return min(50,political)
    # Reliable suppliers can earn weekly business despite political distance.
    if len(weeks)>=3:
        return max(political,55+min(10,len(weeks)-3))
    return max(political,55) if len(weeks)==2 and political>=50 else political


def suppliers(turn):
    result = defaultdict(dict)
    for ledger in db.imports.snapshot():
        for row in ledger["history"]:
            elapsed = (turn-row["turn"])//WEEK
            if not 0<=elapsed<52:
                continue
            by_good = result[ledger["_id"]].setdefault(row["seller"],Counter())
            by_good[row["good"]] += row["amount"]*(52-elapsed)/52
    return result


def value(stock, target, made, use, strategic=False):
    # Relative to the configured price. A surplus can depress a bid but never erase it.
    scale = max(30,target,4*use)
    excess = max(0,stock-target)
    scarcity = min(1,max(0,target-stock)/scale)
    discount = .55*excess/(scale+excess+12*max(use,made))
    deficit = (use-made)/max(1,use+made)
    return round(min(2.5,max(.25,1+.8*scarcity-discount+.25*deficit+.25*strategic)),2)


def review(plan, previous, imports, turn):
    state = plan["assessment"]
    reports = state["towns"]
    old = (previous or {}).get("policy",{})
    alarm = sorted({g for r in reports.values() for g,w in r["first"].items() if w<=4})
    if not old or old["alarm"]!=alarm or turn-old["review"]>=4*WEEK:
        plan["economy"] = True
    renew = plan["economy"]
    stock, reserve, use, committed = (Counter() for _ in range(4))
    for pid,r in reports.items():
        prior = (previous or {}).get("assessment",{}).get("towns",{}).get(pid,{})
        if prior.get("saving_housing") and not r["committed"]:
            r["saving_housing"] = True
        if prior.get("workforce_plan"):
            r["workforce_plan"] = prior["workforce_plan"]
        if not renew or r["committed"]:
            r["pipeline"] = prior.get("pipeline",[])
            if r["committed"] and len(r["pipeline"])>1:
                for k,n in prior.get("deposit",{}).items():
                    r["targets"][k] = max(r["targets"].get(k,0),r["committed"].get(k,0)+n)
                r["deposit"] = prior.get("deposit",{})
        for total,key in ((stock,"stock"),(reserve,"targets"),(use,"use"),(committed,"committed")):
            total.update(r[key])
    annual = {}
    values = {}
    gaps = {}
    for good in GOODS:
        spending = 52*use[good]
        if good=="Wood":
            spending += sum(r["annual_heat_adjustment"] for r in reports.values())
        target = max(0,ceil(spending+reserve[good]-stock[good]))
        output = sum(r["annual_output"].get(good,52*r["production"].get(good,0)) for r in reports.values())
        strategic = (bool(plan["flags"]["enemies"]) and good in ("Metal","Mounts","Tools")) or committed[good]>0
        values[good] = value(stock[good],reserve[good],output/52,spending/52,strategic)
        annual[good] = dict(target=target,forecast=output,reserve=reserve[good])
        if target>output:
            gaps[good] = min(100,round(100*(target-output)/max(1,target)))
    policy = dict(review=turn if renew else old["review"],alarm=alarm,
                  annual=annual if renew else old["annual"],prices=values,gaps=gaps,
                  suppliers={},dependency={},imports=[])
    plan["policy"] = policy
    for seller,goods in imports.items():
        if seller not in plan["views"] or seller in plan["flags"]["enemies"]:
            continue
        for good,n in goods.items():
            if n<1:
                continue
            policy["suppliers"].setdefault(good,{})[seller] = round(n)
    for good,partners in policy["suppliers"].items():
        total = sum(partners.values())
        need = max(gaps.get(good,0),state["needs"].get(good,0))
        for seller,n in partners.items():
            exposure = round(need*(n/total)*min(1,total/max(10,4*use[good])))
            policy["dependency"][seller] = max(exposure,policy["dependency"].get(seller,0))
            view = plan["views"][seller]
            view["dependency"] = max(view["dependency"],exposure)
        if total>=max(10,4*use[good]) and need and good not in ESSENTIAL and len(partners)>=2:
            policy["imports"].append(good)
    ports = [r for r in reports.values() if r["port"]]
    if ports and (plan["ambitions"][0] in ("Establish a fleet","Lead maritime trade","Command the strongest fleet")
                  or sum(sum(s.values()) for s in policy["suppliers"].values())>=30):
        ports[0]["maritime"] = True
    for good,gap in gaps.items():
        if gap>=15 and good not in policy["imports"]:
            state["needs"][good] = max(state["needs"].get(good,0),gap)


def land_value(plan, town):
    policy = plan.get("policy",{})
    rich = town.get("richness",{})
    return max((round(min(18,weight*.12*policy["prices"][good]*rich.get(RAW.get(good,good),0)/100))
                for good,weight in policy.get("gaps",{}).items()),default=0)


def quote(good, base, buyer, seller, partner):
    bid = buyer.get("policy",{}).get("prices",{}).get(good,1)
    ask = seller.get("policy",{}).get("prices",{}).get(good,1)
    if bid<ask*.8:
        return None
    dependence = buyer.get("policy",{}).get("dependency",{}).get(partner,0)
    leverage = dependence/100*seller.get("traits",{}).get("greed",50)/100
    return max(1,round(base*(ask+(bid-ask)*(.45+.45*leverage))))
