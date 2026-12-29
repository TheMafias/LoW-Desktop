"""Industrial investment checks. Forecasts never book unconfirmed sales as income."""
from collections import Counter
from math import ceil
from game.specialization import multiplier


def horizon(traits):
    if traits.get("aggression",50)>=65:
        return 13
    if traits.get("patience",50)>=65:
        return 52
    return 20 if traits.get("ambition",50)>=65 else 26


def forecast(report, previous, catalog, current):
    from game.industry import SUPPLIERS
    from game.economy import normalize_resource_key
    names = list(dict.fromkeys(list(previous.get("pipeline",[]))+
             [p["name"] for p in previous.get("projects",[])] +
             list(previous.get("expansion_needs",{}).values())))
    needs = Counter()
    for name in names[:3]:
        b = catalog.get(name)
        if not b:
            continue
        old = current.get(b["class"],{})
        if b["tier"] != old.get("tier",0)+1:
            continue
        for key,n in b.get("upkeep",{}).items():
            good = normalize_resource_key(key)
            if good in SUPPLIERS:
                needs[good] += max(0,n-old.get("upkeep",{}).get(key,0))
    report["future_upkeep"] = dict(needs)
    return needs


def markets(plans,borders,land):
    from game.industry import SUPPLIERS,income
    from game.planning import INPUT
    from game.commerce import quote
    from game.rules import load_trade_prices
    prices = load_trade_prices().get("prices",{})
    buyers, sellers = {},Counter()
    for name,plan in plans.items():
        gaps = Counter()
        for r in plan["assessment"]["towns"].values():
            net = income(r)
            for good in SUPPLIERS:
                gap = r.get("future_upkeep",{}).get(good,0)-net[good]
                if gap>0 and r["stock"].get(good,0)<max(26*gap,r["targets"].get(good,0)):
                    gaps[good]+=gap
                if gap<0:
                    sellers[name,good]+=1
        buyers[name]=gaps
    for name,plan in plans.items():
        for pid,r in plan["assessment"]["towns"].items():
            if not r.get("processing"):
                continue
            for shop in r["processing"]:
                good=shop["product"]
                if good not in SUPPLIERS or not shop["limit"] or not shop["made"]:
                    continue
                raw=INPUT[SUPPLIERS[good]]
                surplus=r["production"].get(raw,0)-r["use"].get(raw,0)
                cost=prices.get(raw,10)*shop["used"]/max(1,shop["made"])
                if surplus>0:
                    cost*=.5
                demand=0
                for other in sorted(borders[name]):
                    if other not in buyers or other in plan["flags"]["enemies"] or not buyers[other][good]:
                        continue
                    price=quote(good,prices.get(good,10),plans[other],plan,name)
                    competition=sum(bool(sellers[n,good]) for n in borders[other] if n!=name)
                    if price and price>cost:
                        demand+=buyers[other][good]/(1+competition)
                        # Potential buyers do not count as guaranteed income.
                        margin=(price-cost)/price
                        r.setdefault("market_potential",{})[good] = max(
                            r.get("market_potential",{}).get(good,0),
                            min(24,buyers[other][good])*margin/(1+competition))
                if demand>=2 and shop["used"]>=.8*shop["limit"] and (r.get("industry_hub") or land[pid].get("specialization")=="Industrial"):
                    r.setdefault("export_market",{})[good]=int(demand)


def staffable(p,r,b,prior,required,traits):
    from game.planning import INPUT,OUTPUT
    kind=b["class"]
    if kind not in INPUT or not prior:
        return False
    ratio=r["workers"]/max(1,required)
    if ratio < (.75 if traits.get("aggression",50)>=65 else .85):
        return False
    old_ratio=min(1,r["workers"]/max(1,r["jobs"]))
    loss=max(0,1-ratio/max(.01,old_ratio))
    good,raw=OUTPUT[kind],INPUT[kind]
    prod,use=r["production"],r["use"]
    for g in ("Food","Wood"):
        if prod.get(g,0)*(1-loss)<use.get(g,0) and r["first"].get(g,99)<=26:
            return False
    cap=next(v for k,v in b["benefits"].items() if k.startswith("max_"))
    rate=next(v for k,v in b["benefits"].items() if k.endswith("_rate"))
    used=sum(s["used"] for s in r["processing"] if s["source"]==raw)
    feed=used+prod.get(raw,0)*(1-loss)-use.get(raw,0)+r.get("contracted",{}).get(raw,0)
    feed+=r.get("supply_routes",{}).get(raw,{}).get("rate",0)
    gain=int(min(int(cap*ratio*multiplier(p,good)),max(0,feed))*rate)-prod.get(good,0)
    return gain>0 and gain>loss*sum(v for k,v in prod.items() if k!=good)


def specialize_labor(place,r,catalog,effects,issue):
    from game.planning import OUTPUT,INPUT
    if place.get("specialization")!="Industrial" or place.get("transition") or place.get("hunger_weeks"):
        return False
    waiting=r.get("workforce_plan",{})
    if catalog.get(waiting.get("next"),{}).get("class") not in INPUT or waiting["jobs"]<=r["workers"]:
        return False
    if any(s["status"]!="finished" for s in effects["states"]):
        return False
    for s in effects["states"]:
        b=catalog[s["name"]]
        if b["class"] not in ("mine","quarry","hunter_lodge","gold_mine","stable"):
            continue
        good=OUTPUT[b["class"]]
        need=r["use"].get(good,0)+r.get("exports",{}).get(good,0)
        imports=r.get("contracted",{}).get(good,0)
        route=r.get("supply_routes",{}).get(good,{})
        if route.get("age",99)<=2:
            imports+=route.get("rate",0)
        if (imports>=max(1,need) and r["stock"].get(good,0)>=max(26*need,r["targets"].get(good,0))
                and r["workers"]+b["workforce_required"]>=waiting["jobs"]):
            return issue(place,"build_dismantle",building_name=s["name"])
    return False
