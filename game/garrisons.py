"""Rival garrison planning. All transfers use normal march orders and upkeep."""
from collections import Counter
from math import ceil

from game.economy import STABILITY_PER_UNIT, normalize_resource_key
from game.formations import roster


def assess(town, neighbors, houses, plans, enemies, allies, incoming, pending, retention=1):
    owner = town["house"]
    seat = town["id"] == houses[owner].get("capital_province_id")
    count = sum((town.get("units") or {}).values())
    # The monthly stability reading already includes troops present at that time.
    base = town.get("stability",100) - STABILITY_PER_UNIT * town.get("stability_units",count)
    stability = base + STABILITY_PER_UNIT * count
    risk, border = 0, None
    hostile = False
    views = plans.get(owner,{}).get("views",{})
    for other in neighbors:
        rival = other.get("house")
        if not rival or owner==rival or rival not in houses:
            continue
        their_view = plans.get(rival,{}).get("views",{}).get(owner,{})
        view = views.get(rival,{})
        opinion = min(view.get("opinion",0),their_view.get("opinion",view.get("opinion",0)))
        if rival in enemies:
            danger = 4
        elif houses[rival].get("warning")==owner:
            danger = 3
        elif rival in allies or opinion>=20:
            danger = 0
        elif opinion<=-20 or view.get("trust",50)<30:
            danger = 2
        else:
            danger = 1
        hostile |= danger >= 2
        professionals = sum(n for uid,n in (other.get("units") or {}).items() if uid not in ("militia","levy"))
        if danger and professionals>=300:
            danger += 1
        if danger>risk:
            risk,border = danger,rival
    defense = 100*max(1,1+int(seat),risk-int(bool(town.get("walls"))))
    if retention < 1 and not incoming:
        courage = plans.get(owner,{}).get("traits",{}).get("courage",50)
        ratio = retention + (50-courage)/500 - .05*bool(town.get("walls"))
        defense = ceil(defense*min(1,max(.3,ratio,.85 if seat or risk>=4 else 0)))
    # Aim slightly above zero. Do not commit the entire house to a remote conquest.
    peacekeeping = min(600,max(0,ceil((5-base)/STABILITY_PER_UNIT)))
    target = max(defense,peacekeeping,min(800,incoming))
    training = 100*sum(u.get("count",1) for u in town.get("units_state",[]))
    shortage = max(0,target-count-training-pending)
    return dict(target=target,shortage=shortage,stability=stability,defense=defense,
                border=border,hostile=hostile,risk=risk,incoming=incoming,pending=pending,
                reason="incoming attack" if incoming else "low stability" if peacekeeping>defense
                       else f"border with {border}" if border else "home defense")


def review(towns, graph, land, houses, plans, enemies, allies, moving):
    owner = towns[0]["house"]
    reports = plans[owner]["assessment"]["towns"]
    incoming, pending = Counter(), Counter()
    retention = 1
    if enemies:
        from game.storage import db
        wars = list(db.house_relations.find({"house":owner,"relation":"war"}))
        retention = .7
        if any(w.get("aggressor") != owner for w in wars):
            retention = .6
        if any(w.get("reason") in ("revolt","crown","succession") for w in wars):
            retention = .5
        if any(t.get("siege") and t["id"]==houses[owner].get("capital_province_id") for t in towns):
            retention = .3
    for m in moving:
        if m.get("owner_house")==owner:
            pending[m["destination_province_id"]] += m["count"]
        elif m.get("owner_house") in enemies and m.get("attack"):
            incoming[m["destination_province_id"]] += m["count"]
    for town in towns:
        pid = town["id"]
        neighbors = (land[n] for n in sorted(graph[pid]) if n in land)
        reports[pid]["guard"] = assess(town,neighbors,houses,plans,enemies,allies,incoming[pid],pending[pid],retention)


def available(town, report, *, emergency=False, domestic=False, campaign=False):
    """Keep the garrison needed for stability and border defense. Keep reserves during a war."""
    guard = report.get("guard",{})
    if town.get("siege") or town.get("occupation") or guard.get("incoming"):
        return {}
    _, free = roster(town,town["house"])
    keep = 100 if emergency else guard.get("target",100)
    if campaign and not (domestic or emergency) and not report.get("campaign_food"):
        keep += report.get("mobile_reserve",0)
    spare = sum((town.get("units") or {}).values()) - keep
    if guard:
        floor = -49 if emergency else 0
        spare = min(spare,max(0,(guard["stability"]-floor)//STABILITY_PER_UNIT))
    force = {}
    # Prefer trained soldiers for offensives and militia for domestic duty.
    for uid in sorted(free,key=lambda k:(k not in ("militia","levy") if domestic else k in ("militia","levy"),k)):
        n = int(min(spare,free[uid]))
        if n>0:
            force[uid] = n
            spare -= n
    return force


def supply_problem(report, force, units, weeks, *, recruit=False, existing=False, urgent=False, seize=None):
    """Check a single town against the full bill without spending winter or construction stores."""
    upkeep, price = Counter(),Counter()
    for uid,count in force.items():
        for good,n in units[uid].get("upkeep",{}).items():
            upkeep[normalize_resource_key(good)] += count*n
        if recruit:
            for good,n in units[uid]["training_cost"].items():
                price[normalize_resource_key(good)] += count*n/100
    for good in sorted(set(upkeep)|set(price)):
        if good == seize:
            continue
        stock = report["stock"].get(good,0)-price[good]
        reserve = report["targets"].get(good,0)
        made = report["production"].get(good,0)
        used = report["use"].get(good,0)
        extra = 0 if existing else upkeep[good]
        if urgent:
            reserve = 0
        elif report["first"].get(good,99)<=weeks:
            return good
        # Existing garrison upkeep is already included in the town forecast.
        if stock < max(reserve,upkeep[good]) or stock+weeks*(made-used-extra)<reserve:
            return good
        if not urgent and extra:
            for horizon,balances in report.get("outlook",{}).items():
                if good in balances and balances[good] < price[good]+extra*int(horizon):
                    return good
    return None


def redeploy(towns, reports, graph, units):
    """Choose a single home transfer. Prioritize internal routes for reinforcements."""
    home = {p["id"]:p for p in towns if not p.get("siege") and not p.get("occupation")}
    best = None
    for pid,target in home.items():
        report = reports[pid]
        guard = report["guard"]
        if not guard["shortage"] or guard["incoming"] or target.get("hunger_weeks"):
            continue
        distances = {pid:0}
        frontier = [pid]
        for current in frontier:
            for other in sorted(graph[current]):
                if other in home and other not in distances:
                    distances[other] = distances[current]+1
                    frontier.append(other)
        for origin in frontier[1:]:
            source = home[origin]
            donor = reports[origin]
            free = available(source,donor,domestic=True)
            force = Counter()
            for uid,n in free.items():
                for _ in range(min(n,guard["shortage"]-sum(force.values()))):
                    trial = force+Counter({uid:1})
                    if (supply_problem(donor,trial,units,1,existing=True,urgent=True)
                            or supply_problem(report,trial,units,12)):
                        break
                    force = trial
            if force:
                priority = (10*guard["risk"] + min(40,max(0,5-guard["stability"]))
                            + 5*sum(force.values()) - 3*distances[origin] - 4*donor["guard"]["risk"])
                if best is None or priority>best[0]:
                    best = priority,source,target,dict(force),guard["reason"]
    return best

def metal_stress(report, previous, town=None):
    """Count consecutive reviews where ordinary upkeep cannot be sustained."""
    used = report["use"].get("Metal",0)
    used -= sum(s["used"] for s in report.get("processing",[]) if s["source"]=="Metal")
    # A temporary wall bill is not a reason to dismiss soldiers. A stalled
    # project, however, must not shield a permanent upkeep shortfall.
    if town and town.get("wall_work") and not town.get("prepaid_wall"):
        from game.siege import BUILD
        bill = BUILD[town.get("walls",0)+1]
        if all(report["stock"].get(k,0)>=n for k,n in bill.items()):
            used -= bill.get("Metal",0)
    gap = used - report["production"].get("Metal",0) - report.get("contracted",{}).get("Metal",0)
    stock = report["stock"].get("Metal",0)
    if gap<=0 or stock>=gap*8:
        return 0
    return previous.get("metal_stress",0)+1


def reduce_upkeep(towns,reports,graph,units,issue):
    """One full, unassigned company at a time. Never strip a required guard."""
    for source in sorted(towns,key=lambda t:-reports[t["id"]].get("metal_stress",0)):
        pid = source["id"]
        report = reports[pid]
        age = report.get("metal_stress",0)
        if age<8 or age%4 or report["guard"]["pending"]:
            continue
        _,free = roster(source,source["house"])
        if sum(available(source,report).values())<100:
            continue
        candidates = [(units[k]["upkeep"].get("metal",0),k) for k,n in free.items()
                      if n>=100 and k in units and k!="militia"]
        cost,uid = max(candidates,default=(0,None))
        if not cost:
            continue
        for town in towns:
            dest = town["id"]
            if dest not in graph.get(pid,()) or town.get("siege") or town.get("occupation") or town.get("hunger_weeks"):
                continue
            recipient = reports[dest]
            if recipient["guard"]["incoming"] or recipient["guard"]["pending"]:
                continue
            if supply_problem(recipient,{uid:100},units,52):
                continue
            if issue(source,"march",force={uid:100},to_province_id=dest,target_house=source["house"],attack=False):
                recipient["guard"]["pending"]+=100
                source["units"][uid]-=100
                return "transfer"
        if age>=12 and report["stock"].get("Metal",0)<0 and issue(source,"disband_unit",unit_id=uid,count=100):
            source["units"][uid]-=100
            return "disband"
