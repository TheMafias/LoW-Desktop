"""Production focus and periodic economic review."""
from collections import Counter
from game.storehouse import town_tier
from game.storage import db

WEEKS = 52
BONUS, PENALTY = 1.35, .75
GROUPS = {"Farmland":("Food","Wood","Mounts"),"Industrial":("Planks","Slabs","Metal","Tools"),
          "Mineral Town":("Stone","Metal Ore","Precious Ore")}
CATEGORY = {g:k for k,goods in GROUPS.items() for g in goods}


def industrial_factor(town):
    return 1.25 if town.get("specialization") == "Industrial" and not town.get("transition") else 1


def multiplier(town, good):
    focus=town.get("specialization")
    if not focus or good not in CATEGORY:
        return 1
    return BONUS if not town.get("transition") and CATEGORY[good]==focus else PENALTY


def choose(town, target):
    if town_tier(town)<2 or target not in GROUPS:
        raise ValueError("Choose a specialization at Tier 2 Housing.")
    if target==(town.get("transition") or {}).get("target",town.get("specialization")):
        raise ValueError("Already selected.")
    db.province_details.update_one({"id":town["id"]},{"transition":dict(target=target,left=WEEKS),"focus_review":None})


def annual_use(report):
    use = Counter(report["use"])
    use["Wood"] += report.get("annual_heat_adjustment",0)/WEEKS
    return use


def industry_plan(p, report):
    """Without a workshop, require a funded project and a plausible source of inputs."""
    from game.economy import _catalog
    from game.planning import INPUT, costs
    if report.get("processing"):
        return True
    catalog = _catalog()[0]
    building = {s["name"] for s in p.get("buildings_state",[]) if s["status"]=="construction"}
    for name in sorted(building.union(report.get("pipeline",[]))):
        b = catalog.get(name,{})
        raw = INPUT.get(b.get("class"))
        if not raw:
            continue
        if name not in building and any(report["stock"].get(g,0)<n for g,n in costs(b).items()):
            continue
        if report.get("workers",0)<report.get("jobs",0)+b["workforce_required"]:
            continue
        supply = (report["production"].get(raw,0)-annual_use(report)[raw]
                  +report.get("contracted",{}).get(raw,0)
                  +report.get("supply_routes",{}).get(raw,{}).get("rate",0))
        if supply>0 or report["stock"].get(raw,0)>=52:
            return True
    return False


def growth_value(p,report):
    """Five years of incremental taxes and labour for current and planned jobs."""
    from game.economy import (calculate_population_capacity, calculate_tax_base,
                              get_workforce_ratio, monthly_growth)
    from game.treasury import tax_due
    normal = dict(p,specialization=None,transition=None)
    industry = dict(normal,specialization="Industrial")
    capacity = calculate_population_capacity(p)
    start = p.get("population",0)
    if not start:
        return 0
    ratio = get_workforce_ratio()
    jobs = max([report.get("jobs",0),report.get("workforce_plan",{}).get("jobs",0)]
               + [x.get("jobs",0) for x in report.get("projects",[])])
    tax = tax_due(normal,calculate_tax_base(normal),0)[1]/10
    population = accelerated = start
    revenue = 0
    for month in range(60):
        if not (p.get("hunger_weeks") or p.get("freezing_weeks")):
            population += monthly_growth(population,capacity,p.get("prosperity",0),p.get("stability",0),normal)
            accelerated += monthly_growth(accelerated,capacity,p.get("prosperity",0),p.get("stability",0),industry)
        revenue += tax*(1.25*accelerated-population)/(12*start)
    extra = max(0,min(jobs,accelerated*ratio)-min(jobs,population*ratio))
    # One score point per 50 gold or 20 additional staffed jobs, capped so a
    # large capital still weighs its food and fuel security.
    return min(35,revenue/50)+min(30,extra/20)


def project_focus(p, benefits, staff, report, reports, plan, war):
    """Value a year of delivered output. An idle workshop earns no capacity bonus."""
    from game.economy import RECIPES
    prices = plan.get("policy",{}).get("prices",{})
    stock = Counter(report["stock"])
    use = annual_use(report)
    base = Counter(report["production"])
    for good,n in report.get("annual_output",{}).items():
        base[good] = n/WEEKS
    for good in CATEGORY:
        base[good] /= multiplier(p,good)
    for shop in report.get("processing",[]):
        use[shop["source"]] -= shop["used"]
    imports = Counter(report.get("contracted",{}))
    for good,route in report.get("supply_routes",{}).items():
        imports[good] += route["rate"]
    exports = Counter(report.get("exports",{}))
    demand = Counter()
    available = Counter()
    for other in reports.values():
        if other is report:
            continue
        other_use = annual_use(other)
        for g in CATEGORY:
            produced = other.get("annual_output",{}).get(g,52*other["production"].get(g,0))/52
            surplus = produced-other_use[g]-other.get("exports",{}).get(g,0)
            demand[g] += max(0,-surplus)
            available[g] += max(0,surplus)
    # Only budget a discounted share of the household's net surplus. Existing
    # domestic routes already count toward that share.
    for g in CATEGORY:
        pool = available[g]-demand[g]
        demand[g] = max(0,-pool)
        imports[g] = max(imports[g],.5*pool)

    industrial_value = growth_value(p,report)
    potential = report.get("market_potential",{})
    scores = {}
    for category,goods in {**GROUPS,"Transition":()}.items():
        made = Counter({g:n*(BONUS if g in goods else PENALTY) for g,n in base.items()})
        for source,product,raw,finished in RECIPES:
            rate = benefits.get(f"{raw}_to_{finished}_rate",0)
            capacity = benefits.get(f"max_{raw}_input_per_tick",0)*staff
            feed = made[source]+imports[source]-use[source]-exports[source]
            feed += max(0,stock[source]-report["targets"].get(source,0))/WEEKS
            used = min(max(0,feed),capacity*(BONUS if category=="Industrial" else PENALTY))
            made[product] = int(used*rate)
            made[source] -= used
        value = industrial_value if category=="Industrial" else 0
        for g in CATEGORY:
            required = use[g]+exports[g]-imports[g]
            # Prefer local replacement of imports when a workshop can actually run.
            if g in GROUPS["Industrial"]:
                displaced = min(imports[g], max(0,made[g]-max(0,required)))
                value += .5*displaced*prices.get(g,1)
            spare = min(max(0,made[g]),made[g]-required)
            gap = max(0,report["targets"].get(g,0)-stock[g])/WEEKS
            # Price local shortfalls above exports. Discount uncontracted surplus.
            worth = prices.get(g,1)*(1.5 if war and g in ("Metal","Tools") else 1)
            value += worth*(min(0,spare+max(0,stock[g])/WEEKS)*2
                            +min(max(0,spare),gap+demand[g])+.06*max(0,spare-gap-demand[g]))
        # Value saleable output from staffed districts, weighted by house policy.
        # A mill's nominal throughput alone is worthless without its inputs.
        for g in goods:
            if g in report.get("focus",[]) or (category=="Industrial" and report.get("industry_hub")):
                value += min(35,max(0,made[g])*.45)*prices.get(g,1)
            elif category=="Mineral Town" and g in ("Metal Ore","Precious Ore"):
                value += min(25,max(0,made[g])*.25)
        if category=="Industrial":
            # Value practical capacity, not idle buildings or unreachable buyers.
            shops = [s["product"] for s in report.get("processing",[]) if made[s["product"]]>0]
            value += 6*len(shops) + 8*(len(shops)>=2) + 8*bool(shops and report.get("industry_hub"))
            for g in shops:
                local = max(0,use[g]-imports[g])
                surplus = max(0,made[g]-local)
                sold = min(surplus,exports[g])
                prospects = max(potential.get(g,0),report.get("export_market",{}).get(g,0)*.5)
                value += min(18,sold+min(surplus-sold,prospects)*.75)*prices.get(g,1)
        scores[category] = value
    transition = scores.pop("Transition")
    current = p.get("specialization")
    if current in scores:
        loss = max(0,scores[current]-transition)
        for category in scores:
            if category!=current:
                scores[category] -= loss/2
    return scores


def preferred(p, report, scores, focus):
    owner,current=p["house"],p.get("specialization")
    if current!="Industrial" and not industry_plan(p,report):
        scores.pop("Industrial",None)
    for category in scores:
        copies=max(0,focus[owner,category]-int(current==category))
        # Diminishing returns reward complementary producers without quotas.
        scores[category] -= min(.48,.12*copies)*abs(scores[category])
        assigned = set(report.get("focus",[])).intersection(GROUPS[category])
        if not copies and assigned and any(focus[owner,k] for k in GROUPS if k!=category):
            scores[category] += 6*min(2,len(assigned))
    target=max(scores,key=scores.get)
    if current and scores[target]-scores[current] <= max(5,abs(scores[current])*.35):
        return current
    return target


def review(towns, controlled, turn):
    from game.calendar import WEEK
    from game.economy import calculate_building_effects, workforce
    eligible=[p for p in towns if not p.get("is_sea") and (p.get("transition") or town_tier(p)>=2)]
    if not eligible:
        return
    wars={r["house"] for r in db.house_relations.find({"relation":"war"})}
    plans={s["_id"]:s for s in db.strategies.snapshot()}
    houses={h["name"]:h for h in db.houses.find()}
    focus=Counter((p.get("house"),(p.get("transition") or {}).get("target",p.get("specialization"))) for p in towns)
    for p in eligible:
        pid,owner=p["id"],p.get("house")
        if p.get("transition"):
            job=dict(p["transition"])
            job["left"]-=1
            changes=dict(transition=job)
            if job["left"]<=0:
                changes.update(specialization=job["target"],transition=None,specialized_at=turn)
            db.province_details.update_one({"id":pid},changes)
            continue
        current=p.get("specialization")
        if owner in controlled or owner not in houses or p.get("occupation") or p.get("siege"):
            continue
        if current and (turn%(26*WEEK) or turn-p.get("specialized_at",0)<52*WEEK):
            continue
        plan=plans.get(houses[owner]["id"],{})
        report=plan.get("assessment",{}).get("towns",{}).get(pid,{})
        local_reports=plan.get("assessment",{}).get("towns",{})
        if not report or turn<8*WEEK:
            continue  # Wait for the first council forecast.
        benefits=calculate_building_effects(p)["benefits"]
        staff=workforce(p)["ratio"]
        scores=project_focus(p,benefits,staff,report,local_reports,plan,owner in wars)
        target=preferred(p,report,scores,focus)
        previous=p.get("focus_review") or {}
        if target==current:
            if previous:
                db.province_details.update_one({"id":pid},{"focus_review":None})
            continue
        # A switch must win two consecutive half-year reviews for the same owner.
        if current and previous!=dict(owner=owner,target=target,turn=turn-26*WEEK):
            db.province_details.update_one({"id":pid},{"focus_review":dict(owner=owner,target=target,turn=turn)})
            continue
        choose(p,target)
        if current:
            focus[owner,current]-=1
        focus[owner,target]+=1
