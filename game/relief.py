"""Coordinate local shortages with house spending, aid and border policy."""
from collections import Counter
from math import ceil


def assess(plan, towns, prior):
    reports = plan["assessment"]["towns"]
    margin = Counter()
    requests = []
    for p in towns:
        r = reports[p["id"]]
        if p.get("occupation") or p.get("siege"):
            continue
        for good in ("Food", "Wood", "Mounts"):
            expected = r.get("seasonal", {}).get(good, [])[:12]
            balance = sum(expected)/len(expected) if expected else r["production"].get(good,0)-r["use"].get(good,0)
            margin[good] += balance + r.get("contracted",{}).get(good,0) - r.get("exports",{}).get(good,0)
        if not p.get("population"):
            continue
        # Request inputs that are actually missing, not every unpaid co-input.
        local = {}
        for g in r.get("unpaid",{}):
            need = r["use"].get(g,0)
            stock = r["stock"].get(g,0)
            if stock < need and g in ("Wood","Mounts","Food","Stone","Planks","Slabs","Metal","Tools"):
                local[g] = max(1,ceil(2*need-stock))
        for g in ("Wood","Mounts","Food"):
            if r["first"].get(g,99)<=4:
                local.setdefault(g,max(1,ceil(4*r["use"].get(g,0)-r["stock"].get(g,0))))
        if p.get("freezing_weeks"):
            local["Wood"] = max(local.get("Wood", 0), p.get("heating_shortfall", 0), 1)
            r["freezing"] = p["freezing_weeks"]
        if not local:
            continue
        r["relief"] = local
        r["hungry"] = p.get("hunger_weeks",0)
        for good,n in local.items():
            requests.append((priority(r,good),p["id"],good,n))
            plan["assessment"]["needs"][good] = max(70,plan["assessment"]["needs"].get(good,0))
    plan["house_balance"] = {k:round(v) for k,v in margin.items()}
    if not requests:
        return
    requests.sort(reverse=True)
    plan["relief"] = [dict(town=p,good=g,amount=n) for _,p,g,n in requests]
    if plan["emergency"]:
        plan["distress_weeks"] = (prior or {}).get("distress_weeks",0)+1
        plan["economy"] = True
        plan["diplomacy"] = True
        plan["military"] = True


def priority(report,good):
    if good not in report.get("relief",{}):
        return 0
    hunger = min(8,report.get("hungry",0))
    # Aid must reach the hungriest towns, but keeping the farm running
    # outranks topping off food reserves. Mounts can travel without freight.
    if good == "Wood" and report.get("freezing"):
        return 20 + min(8, report["freezing"])
    if good == "Food" and hunger:
        return 20+hunger
    if good in report.get("unpaid",{}):
        return (15 if good=="Mounts" else 13)+hunger
    return (9 if good=="Mounts" else 8)-report["first"].get(good,4)


def tax_target(p,plan):
    rate = p.get("tax_rate",25)
    stability = p.get("stability",50)
    if p.get("hunger_weeks") or stability<15:
        return max(0,rate-5)
    if stability>=55 and rate<35 and plan["assessment"]["treasury"]<plan["budget"]["reserve"]+100:
        return min(35,rate+5)
    return rate
