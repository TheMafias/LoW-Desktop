"""Settlement planning. Targets protect stock but never create goods or spend them."""
from collections import Counter
from functools import lru_cache
from math import ceil

from game.economy import (_catalog, get_pops_per_food,
                          normalize_resource_key, calculate_food_mounts_richness, wood_forecast, calculate_temperature)
from game.rules import load_buildings
from game.provisions import farm_richness

OUTPUT = dict(farm="Food", forester="Wood", quarry="Stone", stable="Mounts", mine="Metal Ore",
              sawmill="Planks", stonemill="Slabs", forge="Metal", smith="Tools",
              hunter_lodge="Luxuries", gold_mine="Precious Ore")
INPUT = dict(sawmill="Wood", stonemill="Stone", forge="Metal Ore", smith="Metal")
SPECIALTY = {"Food":"Agriculture", "Wood":"Forestry", "Stone":"Quarrying",
             "Mounts":"Livestock", "Metal Ore":"Mining", "Precious Ore":"Mining",
             "Luxuries":"Hunting"}
SUPPLY_WEEKS = {"Food":12,"Wood":8,"Stone":4,"Mounts":6,"Metal Ore":6,"Metal":8,"Tools":8,
                "Planks":4,"Slabs":4}
WARTIME = {"Metal":16,"Mounts":12,"Metal Ore":10,"Tools":12,"Stone":8}


@lru_cache(maxsize=2048)
def horse_yield(base,temp):
    return calculate_food_mounts_richness(dict(base_mounts_richness=base,temperature=temp))["mounts"]


def costs(building, weeks=None):
    return {normalize_resource_key(k):n*(weeks if weeks is not None else building["building_time_ticks"])
            for k,n in building.get("building_cost_per_tick",{}).items()}


def commitments(effects,flows):
    catalog,tiers = _catalog()
    held, paid = Counter(), Counter()
    for state in effects["states"]:
        b = catalog.get(state["name"])
        if not b or state.get("priority")=="Paused" or state["status"] not in ("construction","upgrading"):
            continue
        if state["status"]=="upgrading":
            b = tiers.get((b["class"],b["tier"]+1),b)
        held.update(costs(b,state.get("remaining_ticks")))
        if flows["funding"].get(state["name"])=={}:
            paid.update(costs(b,1))
    return held, paid


@lru_cache(maxsize=8192,typed=True)
def _reserve_plan(rate, output, weeks, caution, forecast):
    """Keep a good's operating plan until consumption, production, policy or weather changes.

    Stock and construction commitments are checked separately every week.
    Only new low points can be the first week of a shortage.
    """
    balance = low = 0
    lows = []
    milestones = []
    for week,delta in enumerate(forecast,1):
        balance += delta
        low = min(low,balance)
        if not lows or balance < lows[-1][1]:
            lows.append((week,balance))
        if week in (4,12,26):
            milestones.append((str(week),balance))
    cover = max(0,-balance/len(forecast)) if forecast else max(0,rate-output)
    buffer = max(2*rate, ceil((.4*rate+.6*cover)*weeks*caution))
    return max(buffer,-low+2*rate),cover,tuple(lows),tuple(milestones)


def survey(p, effects, flows, temperatures, traits=None, war=False):
    traits = traits or {}
    held,paid = commitments(effects,flows)
    made = Counter(flows["production"])
    spent = Counter(flows["consumption"]) - paid
    spent.update(flows.get("unmet_upkeep",{}))
    stock = Counter(p.get("stockpiles") or {})
    richness = p.get("richness",{})
    local = [max(0,min(100,t+p.get("base_temperature",50)-50)) for t in temperatures]
    year = local[:52] if len(local)>=52 else (local*ceil(52/max(1,len(local))))[:52]
    local = local[:26]
    cold = min(local,default=50)<=25
    # Store the largest projected drawdown even if the 26-week closing
    # balance looks healthy. Never count future production as exportable.
    logging = wood_forecast(p, effects, flows)
    current_heat = logging(calculate_temperature(p))[1]
    wood_year = [logging(t) for t in year]
    efficiency = flows["labor"]["ratio"]
    if p.get("siege"):
        efficiency = 0
    from game.specialization import multiplier
    farm = multiplier(p,"Food")*effects["benefits"].get("food_production",0)*efficiency
    stable = multiplier(p,"Mounts")*effects["benefits"].get("mount_production",0)*efficiency
    farm *= flows.get("operation",{}).get("Food",1)
    stable *= flows.get("operation",{}).get("Mounts",1)
    food = p.get("base_food_richness",richness.get("Food",0))
    horses = p.get("base_mounts_richness",richness.get("Mounts",0))
    crops = [round(farm*farm_richness(food,t)/100) for t in year]
    mounts = [round(stable*horse_yield(horses,t)/100) for t in year]
    annual_output = {"Wood":sum(output for output, _ in wood_year),
                     "Food":sum(crops), "Mounts":sum(mounts)}
    seasonal=dict(Food=[n-spent["Food"] for n in crops],
                  Mounts=[n-spent["Mounts"] for n in mounts],
                  Wood=[output-spent["Wood"]+current_heat-heat for output, heat in wood_year])
    heat_adjustment = sum(heat-current_heat for _, heat in wood_year)
    first, outlook = {}, {}
    caution = 1+(50-traits.get("courage",50))/500+(50-traits.get("greed",50))/700
    weeks = SUPPLY_WEEKS.copy()
    if war:
        weeks.update(WARTIME)
    if cold:
        weeks.update(Wood=16,Food=24)
    weeks["Food"] += (traits.get("compassion",50)-50)/20
    weeks["Metal"] += (traits.get("aggression",50)-50)/20
    targets = Counter(held)
    # Preserve forecast order in saved reports.
    plans = {k:_reserve_plan(spent[k],made[k],w,caution,tuple(seasonal.get(k,())[:len(local)]))
             for k,w in weeks.items()}
    for k in ("Food","Mounts","Wood"):
        _,_,lows,milestones = plans[k]
        for week,balance in lows:
            if stock[k]+balance-held[k] < 0:
                first[k] = week
                break
        for week,balance in milestones:
            outlook.setdefault(week,{})[k] = stock[k]+balance-held[k]
    first = dict(sorted(first.items(),key=lambda pair:pair[1]))
    for k,(buffer,cover,_,_) in plans.items():
        targets[k] += buffer
        if (k not in seasonal or not local) and cover:
            first[k] = max(1,int((stock[k]-held[k])//cover)+1)
    # Protect an operating batch of inputs even when a workshop is idle.
    for shop in flows["workshops"]:
        k = shop["source"]
        targets[k] = max(targets[k],held[k]+min(shop["limit"]*2,60))
    if war:
        targets["Mounts"] = max(targets["Mounts"],80)
    best = max(SPECIALTY,key=lambda k:richness.get(k,0))
    role = SPECIALTY[best]
    return dict(unpaid=flows.get("unmet_upkeep",{}), processing=flows.get("workshops",[]),seasonal=seasonal,annual_output=annual_output, annual_heat_adjustment=heat_adjustment, role=role, primary=best, targets=dict(targets), committed=dict(held),
                outlook=outlook, first=first, production=dict(made), use=dict(spent),
                stock=dict(stock), population=p.get("population",0), jobs=flows["labor"]["jobs"],
                workers=flows["labor"]["available"], name=p["name"], projects=[], rejected=[])


def housing_plan(p, report, capacity, building, prior, blocked, strategy, seat):
    """Compare a year of natural growth with and without the upgrade."""
    from game.economy import monthly_growth, get_workforce_ratio
    stock, use = Counter(report["stock"]), Counter(report["use"])
    jobs, workers = report["jobs"], report["workers"]
    extra = building["workforce_required"]-prior.get("workforce_required",0)
    weeks = building["building_time_ticks"]
    new_capacity = building["benefits"]["population_capacity"]
    baseline = expanded = p["population"]
    def grow(pop, size):
        change = monthly_growth(pop,size,p.get("prosperity",0),p.get("stability",0),p)
        return max(0, round(pop+change))
    for month in range(1,13):
        baseline = grow(baseline,capacity)
        expanded = grow(expanded,capacity if month*52 <= weeks*12 else new_capacity)
    ratio = get_workforce_ratio()
    occupancy = baseline/max(1,capacity)
    employment = jobs/max(1,workers)
    after = expanded*ratio-jobs-extra
    report["growth"] = dict(baseline=baseline,expanded=expanded,extra_jobs=extra,
                            spare=round(after),blocked=len(blocked))
    if not capacity:
        return 140,"",{}
    if p.get("hunger_weeks") or p.get("stability",0)<=-50 or expanded<=baseline:
        return 0,"restore population growth",{}
    demand = 135 if occupancy>=.95 else 107 if occupancy>=.85 else 76 if occupancy>=.75 else 50 if occupancy>=.65 else 0
    pressure = 122 if employment>1 else 110 if employment>=.95 else 88 if employment>=.85 else 57 if employment>=.7 else 0
    score = max(demand,pressure) + (25 if blocked else 0)
    goal = strategy["ambitions"][0] if strategy else ""
    traits = strategy["traits"] if strategy else {}
    if goal in ("Develop the estates","Achieve self-sufficiency","Build a fortune"):
        score += 16 if report.get("focus") else 8
    elif goal in ("Command the strongest army","Expand the demesne","Dominate the marches"):
        score += 18 if seat or report.get("muster") else 0
    elif goal in ("Lead maritime trade","Establish a fleet","Command the strongest fleet"):
        score += 20 if report.get("maritime") or any(s["name"]=="Port" for s in p.get("buildings_state",[])) else 0
    elif goal in ("Fortify the domain","Protect the heartland","Preserve the Crown"):
        score += 15 if p.get("stability",0)>25 and not p.get("coastal") else -10
    cautious = traits.get("courage",50)<40
    score += (traits.get("ambition",50)-50)*.35 - 12*cautious
    # Discount temporary understaffing. Avoid a second expansion while labour
    # is still catching up to the first, even if a workshop is waiting.
    score -= 180*max(0,-after)/max(1,workers)
    if after < -.12*workers or (occupancy<.65 and after<0):
        return 0,"housing needs too many workers",{}
    staffing = min(1,workers/max(1,jobs+extra))/max(.01,min(1,workers/max(1,jobs)))
    people = max(0,ceil(expanded/get_pops_per_food())-round(p["population"]/get_pops_per_food()))
    # Allow a winter drawdown only when existing reserves cover it.
    food = (use["Food"]+people)*52 - report["annual_output"]["Food"]*staffing
    if report["first"].get("Food",99)<=12 or stock["Food"] < max(0,food)+2*use["Food"]:
        return 0,"protect food supply",{}
    reserves = {}
    for good in ("Wood","Stone"):
        upkeep = building["upkeep"].get(good.lower(),0)-prior.get("upkeep",{}).get(good.lower(),0)
        output = report["annual_output"].get(good,52*report["production"].get(good,0))
        annual = 52*(use[good]+upkeep)-output*staffing
        if good=="Wood":
            annual += report["annual_heat_adjustment"]+52*people
        reserves[good] = max(report["targets"].get(good,0),ceil(annual),0)+(12 if cautious else 6)*upkeep
    return score,"",reserves


def import_savings(p,report,b,prior,good,prices):
    """One year of displaced imports, less materials, inputs and added upkeep."""
    history = report.get("purchases",{}).get(good)
    if not history:
        return 0
    from game.rules import load_trade_prices
    from game.storehouse import capacity, used, policy
    base = load_trade_prices().get("prices",{})
    def value(g):
        return base.get(g,10)*prices.get(g,1)
    stock = Counter(report["stock"])
    room = min(capacity(p)-used(stock),policy(p).get(good,float("inf"))-stock[good])
    raw = INPUT.get(b["class"])
    def yield_and_cost(item):
        benefits = item.get("benefits",{})
        if not benefits:
            return 0,0
        if raw:
            rate = next(v for k,v in benefits.items() if k.endswith("_rate"))
            limit = next(v for k,v in benefits.items() if k.startswith("max_"))
            supply = (report["production"].get(raw,0)-report["use"].get(raw,0)
                      +stock[raw]/52+next((v for k,v in prior.get("benefits",{}).items() if k.startswith("max_")),0))
            return min(limit,max(0,supply))*rate,value(raw)/rate
        return sum(benefits.values())*p.get("richness",{}).get(good,80)/100,0
    output,unit_cost = yield_and_cost(b)
    extra = output-yield_and_cost(prior)[0]
    demand = max(history["rate"],report["use"].get(good,0)-report["production"].get(good,0))
    displaced = max(0,min(extra,demand,room+report["use"].get(good,0)))
    margin = (history["price"] or value(good))-unit_cost
    upkeep = sum((n-prior.get("upkeep",{}).get(k,0))*value(normalize_resource_key(k))
                 for k,n in b.get("upkeep",{}).items())
    bill = sum(n*value(g) for g,n in costs(b).items())
    return round((displaced*margin-upkeep)*max(0,52-b["building_time_ticks"])-bill)


def plan_metal_supply(towns, reports, graph=None):
    """Find the missing link before budgeting imports or more workshop capacity."""
    from game.economy import calculate_building_effects
    mine_jobs = next(b["workforce_required"] for b in load_buildings() if b["name"]=="Tier 1 Mine")
    forge_jobs = next(b["workforce_required"] for b in load_buildings() if b["name"]=="Tier 1 Forge")
    for p in towns:
        r = reports[p["id"]]
        if p.get("siege") or p.get("occupation"):
            continue
        stock = Counter(r["stock"])
        made = Counter(r["production"])
        use = Counter(r["use"])
        shops = {s["product"]:s for s in r.get("processing",[])}
        # Idle smiths and discretionary tool stockpiling are not military demand.
        direct = max(0,use["Metal"]-shops.get("Tools",{}).get("used",0))
        direct += r.get("exports",{}).get("Metal",0)
        net = max(0,direct-r.get("contracted",{}).get("Metal",0))
        reserve = max(0,stock["Metal"]-r.get("committed",{}).get("Metal",0))
        forge = shops.get("Metal")
        # Stockpiled ore buys time for a forge before reserves are exhausted.
        horizon = 52 if not forge and stock["Metal Ore"]>=120 else 26
        if not net or reserve >= horizon*net:
            continue
        if not forge:
            # Use surplus ore in place. Do not buy ore for a nonexistent forge.
            if made["Metal Ore"] or stock["Metal Ore"]>=120:
                r["bottleneck"]="forge"
            else:
                r["bottleneck"]="mine"
            continue
        rate = calculate_building_effects(p)["benefits"]["ore_to_metal_rate"]
        # Rebuild eight weeks of metal gradually while meeting recurring upkeep.
        target = ceil((net+max(0,8*net-reserve)/8)/rate)
        ore = min(target,forge["limit"])
        required = max(0,ore-made["Metal Ore"])
        if required and stock["Metal Ore"]<8*required:
            r["targets"]["Metal Ore"] = max(r["targets"].get("Metal Ore",0),8*required)
            r["ore_demand"] = required
            covered = r.get("contracted",{}).get("Metal Ore",0)
            covered += r.get("supply_routes",{}).get("Metal Ore",{}).get("rate",0)
            if required>covered:
                r["bottleneck"]="mine"
                if r.get("workers",0)-r.get("jobs",0)<mine_jobs:
                    # When a workshop cannot staff a mine, develop a nearby
                    # surplus producer. Shipments still require roads and mounts.
                    donors = []
                    for other in towns:
                        if graph is not None and other["id"] not in graph.get(p["id"],()):
                            continue
                        donor = reports[other["id"]]
                        if other is p or other.get("siege") or other.get("occupation"):
                            continue
                        spare = donor["workers"]-donor["jobs"]
                        if spare<mine_jobs or donor.get("first",{}).get("Food",99)<=12:
                            continue
                        output = donor["production"].get("Metal Ore",0)-donor["use"].get("Metal Ore",0)
                        donors.append((output,other.get("richness",{}).get("Metal Ore",0),spare,other["id"]))
                    if donors:
                        output,_,_,pid = max(donors)
                        if output<required-covered:
                            reports[pid].setdefault("bottleneck","mine")
        elif target>forge["limit"] and forge["used"]>=forge["limit"]:
            r["bottleneck"]="forge"

    # A full forge may be unable to expand even though another town has
    # enough workers. Stage ore there using the normal physical market.
    home = {p["id"] for p in towns if not p.get("siege") and not p.get("occupation")}
    for src in sorted(home):
        r = reports[src]
        if not graph or r.get("bottleneck")!="forge" or r.get("workers",0)-r.get("jobs",0)>=forge_jobs:
            continue
        if r["stock"].get("Metal Ore",0)-r.get("targets",{}).get("Metal Ore",0)<120:
            continue
        distances = {src:0}
        queue = [src]
        for pid in queue:
            for nxt in sorted(graph.get(pid,())):
                if nxt in home and nxt not in distances:
                    distances[nxt] = distances[pid]+1
                    queue.append(nxt)
        options = []
        for pid in queue[1:]:
            partner = reports[pid]
            free = partner["workers"]-partner["jobs"]
            if partner.get("first",{}).get("Food",99)<=12:
                continue
            forge = next((s for s in partner.get("processing",[]) if s["product"]=="Metal"),None)
            if forge and forge["used"]>=forge["limit"]:
                continue
            if not forge and (free<forge_jobs or partner.get("bottleneck") not in (None,"forge")):
                continue
            options.append((not forge, distances[pid],-free,pid))
        if options:
            build,_,_,pid = min(options)
            partner = reports[pid]
            if build:
                partner["bottleneck"]="forge"
            partner["targets"]["Metal Ore"] = max(150,partner["targets"].get("Metal Ore",0))
            partner["metal_customer"] = src
            r["targets"]["Metal"] = max(12*max(0,r["use"].get("Metal",0)-r["production"].get("Metal",0)),r["targets"].get("Metal",0))


@lru_cache(maxsize=2048)
def _next_projects(layout, tiers):
    # The eligible tiers persist across weeks. Urgency, prices, workers
    # and actual affordability are always scored from the live report.
    current = dict(tiers)
    ordered = sorted(layout,key=lambda item:item[1]=="housing")
    return tuple(name for name,kind,tier in ordered if tier==current.get(kind,0)+1)


def evaluate(p, seat, enemies, catalog, effects, report, needs, strategy):
    """Rank the next legal tier against doing nothing. Return the preferred order."""
    states = effects["states"]
    if any(s["status"]!="finished" and s.get("priority")!="Paused" for s in states):
        return None
    stock = Counter(report["stock"])
    made, use = Counter(report["production"]),Counter(report["use"])
    held = Counter(report["targets"])
    rich = p.get("richness",{})
    existing = {catalog[s["name"]]["class"]:catalog[s["name"]] for s in states if s["name"] in catalog}
    from game.industry import protects_project, upkeep_gap, income
    from game.industrial_growth import horizon,staffable
    traits = (strategy or {}).get("traits",{})
    report["risk_weeks"] = horizon(traits)
    projected = income(report)
    paused = {catalog[s["name"]]["class"] for s in states
              if s.get("priority")=="Paused" and s["name"] in catalog}
    labor = report["workers"]
    jobs = report["jobs"]
    capacity = effects["benefits"].get("population_capacity",0)
    food_risk = report["first"].get("Food",99)<=12 or bool(p.get("hunger_weeks"))
    assignment = report.get("focus",[])
    favored = report["primary"]
    candidates, rejected = [],[]
    blocked = []
    waiting = report.pop("workforce_plan",{})
    imports = report.get("contracted",{})
    hub = report.get("industry_hub")
    # Score housing after identifying worthwhile projects blocked by labour.
    layout = tuple((name,b["class"],b.get("tier",1)) for name,b in catalog.items())
    tiers = tuple((kind,b.get("tier",0)) for kind,b in existing.items())
    for name in _next_projects(layout,tiers):
        b = catalog[name]
        reserves = {}
        kind = b["class"]
        if kind in paused or (paused and kind != report.get("recovery")):
            continue
        prior = existing.get(kind,{})
        good = OUTPUT.get(kind)
        input_good = INPUT.get(kind)
        if not good and kind not in ("housing","barracks","road") and not (kind=="port" and report.get("maritime")):
            continue
        required = jobs+b.get("workforce_required",0)-prior.get("workforce_required",0)
        weight = 0
        savings = 0
        reason = ""
        if kind=="road":
            priority = report.get("road_priority",0)
            if (priority<12 or required>labor or food_risk or report.get("recovery")
                    or report.get("saving_housing") or report.get("unpaid") or p.get("freezing_weeks")
                    or strategy and strategy.get("emergency") or projected["Wood"]<b["upkeep"]["wood"]
                    or any(stock[k]<held[k]+n for k,n in costs(b).items())):
                continue
            weight = 39 + priority
        elif kind=="port":
            maritime=report.get("maritime_plan")
            # A first harbor also has value as an independent supply route.
            weight = 105+min(40,maritime["gain"]/250) if maritime and not prior else 63
            if not prior and report.get("isolated_port"):
                weight += 150
            if not prior and report.get("port_relief"):
                weight += 100
        elif kind=="housing":
            weight,reason,reserves = housing_plan(p,report,capacity,b,prior,blocked,strategy,seat)
        elif kind=="barracks":
            upkeep = max(1,b.get("upkeep",{}).get("metal",0))
            gap = max(0,use["Metal"]+upkeep-prior.get("upkeep",{}).get("metal",0)-made["Metal"])
            available = stock["Metal"]-report.get("pledged",{}).get("Metal",0)
            domestic = report.get("supply_routes",{}).get("Metal",{}).get("rate",0)
            if gap and available < 26*gap and (available<4*gap or imports.get("Metal",0)+domestic<gap):
                reason = "secure metal before barracks"
                # An unaffordable candidate is not a commitment. Only the
                # selected project below can reserve construction materials.
            weight = 110 if seat and (made["Metal"]>use["Metal"] or not p.get("terrain")) else 0
            if not prior and report.get("first_barracks"):
                weight = 160 if (strategy or {}).get("recruitment",{}).get("consolidate") else 125
            guard = report.get("guard",{})
            if guard.get("shortage") and not food_risk and made["Food"]>=use["Food"]+15:
                weight = max(weight,60 + 8*guard["risk"] + 5*min(guard["shortage"],4))
        else:
            weight = (rich.get(good,80)-80)*.26 + 12*(good==favored)
            if good in assignment or made[good]<use[good]:
                weight += .35*needs.get(good,0)
            if kind!="farm" and made[good]<use[good] and stock[good]<held[good]:
                weight += 65
            if kind=="farm":
                if not prior or p.get("hunger_weeks") or report["first"].get("Food",99)<=12:
                    weight += 150
                elif ((use["Food"]>.82*max(1,effects["benefits"].get("food_production",0))
                       and stock["Food"]<12*use["Food"]) or
                      ("Food" in assignment and prior.get("tier",0)<=1 and
                       needs.get("Food",0)>15 and stock["Food"]<held["Food"])):
                    weight += 69
                else:
                    reason = "existing farm covers projected consumption"
            if not prior:
                if kind in ("forester","quarry","stable"):
                    weight += 95
                if kind in ("mine","forge"):
                    weight += 86 if seat else 65 if "Metal" in assignment else 0
                if kind in ("sawmill","stonemill"):
                    if good in assignment or not strategy:
                        weight += 70 if kind=="sawmill" else 58
                if kind=="hunter_lodge":
                    weight += 46 if "Luxuries" in assignment else 0
                if kind=="smith" and "Tools" in assignment and (made["Metal"]>=use["Metal"]+25 or stock["Metal"]>=400):
                    weight += 70
                if kind=="gold_mine" and good==favored:
                    weight += 36
            if kind=="forge" and (seat or "Tools" in assignment) and prior and made["Metal"]<use["Metal"]+25:
                weight += 70
            if kind=="mine" and "forge" in existing and made[good]<use[good]+30:
                weight += 50
            if hub and kind in ("mine","forge","smith","sawmill","stonemill") and not prior:
                weight += 55 if kind in ("mine","forge") else 32
            if input_good:
                # Only expand a line when the extra capacity can actually be fed.
                batch = next(v for k,v in b["benefits"].items() if k.startswith("max_"))
                feed = made[input_good]-use[input_good]+imports.get(input_good,0)
                feed += report.get("supply_routes",{}).get(input_good,{}).get("rate",0)
                # Existing throughput remains available after an upgrade.
                feed += sum(shop["used"] for shop in report.get("processing",[]) if shop["source"]==input_good)
                # Ore delivered specifically for a new forge is its startup
                # stock. Protect other commitments, not this forge's own buffer.
                protected = held[input_good]
                if kind=="forge" and not prior and report.get("metal_customer"):
                    protected = report.get("committed",{}).get(input_good,0)+report.get("pledged",{}).get(input_good,0)
                if stock[input_good]<10 or (feed<batch*.25 and stock[input_good]-protected<batch*4):
                    reason = "insufficient " + input_good
            market = report.get("export_market",{}).get(good,0)
            future = report.get("future_upkeep",{}).get(good,0)
            if market and market>projected[good]:
                weight += min(140,80+market*3)
            if future and future>projected[good]:
                weight += 100
            if prior and stock[good]>max(500,held[good]*3) and made[good]>=use[good] and not needs.get(good) and not market and not future:
                reason = "enough output in reserve"
        primary = strategy.get("ambitions",[""])[0] if strategy else ""
        if primary in ("Build the largest granaries","Achieve self-sufficiency","Secure winter stores") and (
                kind=="farm" or kind=="forester" and primary=="Achieve self-sufficiency"):
            weight += 25
            if reason=="existing farm covers projected consumption" and stock["Food"]<500:
                reason = ""
                weight += 40
        if primary=="Develop the estates" and kind in ("housing","hunter_lodge"):
            weight += 15
        emergency = kind=="farm" and food_risk
        if prior and kind=="farm" and required>labor and required>jobs and (
                b["benefits"]["food_production"]*min(1,labor/required)
                <=effects["benefits"].get("food_production",0)*min(1,labor/max(1,jobs))):
            reason = "no net harvest gain"
        recovery = kind == report.get("recovery")
        local_emergency = report.get("crisis") in ("Emergency","Collapse")
        supplier = kind in ("forester","stable","quarry") and strategy and (
            good in report.get("relief",{}) or strategy.get("house_balance",{}).get(good,0)<0)
        if supplier:
            weight += 145
        relief_port = kind=="port" and not prior and report.get("port_relief",False)
        if (food_risk or local_emergency) and not relief_port and not supplier and kind not in ("farm","housing","forester","quarry") and not recovery:
            reason = "protect local supplies"
        bill = costs(b)
        if recovery:
            weight += 190
        elif good and good in report.get("feed_gaps",{}):
            weight += 125
        if not emergency and protects_project(report,kind,bill,stock):
            reason = "reserved for industrial recovery"
        if not reason and not recovery and (not emergency or prior):
            gap = upkeep_gap(report,b,prior,projected,relief=relief_port)
            if gap:
                reason = "secure " + gap + " upkeep"
                if weight>=30 and required<=labor:
                    report.setdefault("expansion_needs",{})[gap] = name
        if kind == report.get("bottleneck") and not food_risk:
            weight += 165
        if kind=="housing" and hub and prior.get("tier")==2 and weight>0:
            weight += 25
        weight -= b["building_time_ticks"]*.7 + sum(bill.values())/100 + sum(b.get("upkeep",{}).values())*.3
        if strategy:
            if strategy.get("flags",{}).get("enemies") and kind in ("hunter_lodge","gold_mine"):
                reason = "wartime savings"
            weight += (strategy["traits"]["ambition"]-50)/10
            if strategy["objective"]=="Repair the economy" and good==favored:
                weight += strategy["skills"]["stewardship"]
        if good and not emergency:
            export_gap = report.get("exports",{}).get(good,0) - (made[good]-use[good])
            if good in report.get("exports",{}) and export_gap>0:
                weight += 80
            elif report.get("supplier_demand",{}).get(good):
                weight += 45
            if input_good and b.get("upkeep",{}).get("planks"):
                reserves["Planks"] = 4*b["upkeep"]["planks"]
        if strategy and strategy.get("policy"):
            policy = strategy["policy"]
            if good:
                weight += 16*(policy["prices"][good]-1)
                savings = import_savings(p,report,b,prior,good,policy["prices"])
                if savings>0:
                    weight += min(110,65+savings/100)
                if good in assignment:
                    weight += 12 + .25*policy["gaps"].get(good,0)
                elif good in policy["imports"] and not emergency and savings<=0:
                    weight -= 40
                if good=="Food" and good in assignment and policy["gaps"].get(good,0)>20 and reason=="existing farm covers projected consumption":
                    weight += 62
                    reason = ""
            elif kind=="barracks" and report.get("muster") and not seat and enemies and made["Metal"]>use["Metal"]:
                weight += 65
            if not emergency:
                weight -= min(20,sum(n*max(0,policy["prices"].get(k,1)-1) for k,n in bill.items())/15)
        if not reason and not emergency and kind!="housing" and weight>=30:
            reserved = 0 if kind in ("farm","forester","housing","barracks") or recovery else report.get("military_workers",0)
            if required>labor-reserved and (reserved or not staffable(p,report,b,prior,required,traits)):
                blocked.append((weight,name,required))
                reason = "insufficient workers"
            elif name==waiting.get("next"):
                weight += 65
        if weight < 30:
            reason = reason or "low benefit"
        if reason:
            rejected.append((weight,name,reason))
            continue
        pledge = {} if kind=="housing" else report.get("pledged",{})
        missing = {k:bill.get(k,0)+reserves.get(k,0)+pledge.get(k,0)
                   +max(0,-projected[k])*b["building_time_ticks"]-stock[k] for k in bill.keys()|reserves.keys()}
        missing = {k:n for k,n in missing.items() if n>0}
        candidates.append(dict(name=name,output=OUTPUT.get(kind),score=round(weight),previous=prior.get("name"),bill=bill,
                               missing=missing,jobs=required,reserves=reserves,import_savings=max(0,savings)))
    if blocked:
        _,next_job,required = max(blocked,key=lambda entry:entry[0]+65*(entry[1]==waiting.get("next")))
        report["workforce_plan"] = dict(next=next_job,jobs=required,bill=costs(catalog[next_job]))
        # A blocked job has no budget until it enters the feasible pipeline.
    elif any(item["name"]==waiting.get("next") for item in candidates):
        report["workforce_plan"] = waiting
    report["rejected"] = [dict(name=n,why=r) for _,n,r in sorted(rejected,reverse=True)[:3]]
    report["projects"] = sorted(candidates,key=lambda c:-c["score"])[:3]
    # Sequence feasible work, accounting for workers already promised to earlier jobs.
    running = jobs
    pipeline = []
    for task in sorted(candidates,key=lambda c:(bool(c["missing"]),-c["score"])):
        extra = task["jobs"]-jobs
        if running+extra>labor and pipeline:
            continue
        running += extra
        pipeline.append(task["name"])
        if len(pipeline)==3:
            break
    report["pipeline"] = pipeline
    report["targets"] = dict(held)
    if not candidates:
        return None
    for item in report["projects"]:
        if item["name"] in pipeline[:1]:
            for k,n in item["bill"].items():
                held[k] = max(held[k],n+item["reserves"].get(k,0)+report.get("pledged",{}).get(k,0))
        if item["reserves"] and item["missing"] and item["score"]>=85:
            report["saving_housing"] = True
        if not item["missing"]:
            if item["name"]==report.get("workforce_plan",{}).get("next"):
                report.pop("workforce_plan")
            report.update(targets=dict(held),chosen=item["name"])
            return item
        # Save for a high priority project instead of competing for the same goods.
        if item["score"]>=85 and (item["reserves"] or all(made[k]>use[k] for k in item["missing"])):
            # Do not wait indefinitely on an import if we can build its source.
            if item["reserves"]:
                for supplier in candidates:
                    output = OUTPUT.get(catalog[supplier["name"]]["class"])
                    if output in item["missing"] and made[output]<=use[output] and not supplier["missing"]:
                        report.update(targets=dict(held),chosen=supplier["name"])
                        return supplier
            break
    report["targets"] = dict(held)
    return None


def budget(houses, estates, turn):
    """Forecast the next tax settlement bottom up and reserve outstanding obligations."""
    from game.calendar import date_for, WEEK
    from game.economy import calculate_tax_base
    from game.treasury import tax_due, payroll, wage_points
    from game.conflicts import forces
    from game.storage import db
    troops = forces()
    year = date_for(turn).year
    books = {b["_id"]:b for b in db.gold_books.snapshot()}
    payments = Counter()
    for debt in db.tributes.find():
        payments[debt["payer"]] += debt["remaining"]*debt["amount"]
    accounts = {}
    for name,h in houses.items():
        steward = h.get("court",{}).get("steward",0)
        receipts = round(sum(tax_due(p,p.get("tax_base_remaining") or calculate_tax_base(p),steward)[1]
                       for p in estates[name])/10)
        entries = books.get(h["id"],{}).get("entries",[])
        expenses = -sum(e["amount"] for e in entries if e["amount"]<0 and
                        e.get("year")==year and not e["label"].startswith("Feudal tax"))
        sales = sum(e["amount"] for e in entries if e.get("year")==year and e["label"].startswith("Sold "))
        # Average over a full quarter even on new saves. Discount volatile sales,
        # but count the full cost of imports across the calendar boundary.
        recent = [e for e in entries if turn-12*WEEK < e["turn"] <= turn]
        exports = sum(e["amount"] for e in recent if e["label"].startswith("Sold "))
        imports = -sum(e["amount"] for e in recent if e["label"].startswith("Bought "))
        bill = payroll(h, troops)
        queued = Counter()
        for p in estates[name]:
            for order in p.get("units_state") or []:
                queued[order.get("unit_id")] += order.get("count", 1)
        wages = bill["wages"] + wage_points(queued)
        accounts[h["id"]] = dict(wages=wages, arrears=bill["arrears"], taxes=receipts,incoming=0,dues=0,tribute=payments[name],
                                 spent=expenses,sales=sales,trade_margin=(exports/2-imports)/12)
    for rank in ("Minor lord","Warden"):
        for h in houses.values():
            parent = accounts.get(h.get("overlord_id"))
            if rank!=h.get("rank") or not parent:
                continue
            row = accounts[h["id"]]
            row["dues"] = (row["taxes"]+row["incoming"])*h.get("dues",20)//100
            parent["incoming"] += row["dues"]
    for row in accounts.values():
        row["annual"] = row["taxes"]+row["incoming"]-row["dues"]
        row["income"] = row["annual"]/52 + row["trade_margin"]
        # Protect six months of any structural tax shortfall before optional spending.
        row["payroll_reserve"] = row["arrears"] + ceil(max(
            12*row["wages"], 26*(row["wages"]-row["annual"]/52)))
        row["reserve"] = (row["tribute"] + max(100,min(500,row["annual"]//10))
                          + row["payroll_reserve"])
    return accounts


def crisis(p, report):
    if p.get("hunger_weeks"):
        return "Collapse"
    first = report["first"]
    limit = min((first.get(k,99) for k in ("Food","Wood")),default=99)
    if report.get("unpaid") and any(report["stock"].get(g,0)<report["use"].get(g,0)
                                    for g in ("Mounts","Wood") if g in report["unpaid"]):
        return "Emergency"
    if limit<=2:
        return "Emergency"
    if limit<=4:
        return "Shortage"
    if limit<=12 or any(report["stock"].get(k,0)<n for k,n in report["targets"].items() if n):
        return "Concern"
    return "Stable"


def supervise(plan, towns, account, enemies):
    reports = plan["assessment"]["towns"]
    levels = ["Stable","Concern","Shortage","Emergency","Collapse"]
    for p in towns:
        r = reports[p["id"]]
        r["crisis"] = crisis(p,r)
        if p.get("siege") or p.get("occupation"):
            r["role"] = "Under siege" if p.get("siege") else "Recovery"
    plan["crisis"] = max((r["crisis"] for r in reports.values()), key=levels.index)
    plan["budget"] = account
    plan["emergency"] = plan["crisis"] in ("Emergency","Collapse")
    if enemies:
        account["reserve"] += 100
    if plan["emergency"]:
        plan["objective"] = "Secure provisions"
        plan["priorities"]["Secure provisions"] = 100
    # A conservative campaign estimate counts only supplies above civilian
    # reserves and deployable soldiers. A field march is paid by Logistics.
    from game.mobilization import campaign_weeks
    plan["campaign_weeks"] = campaign_weeks(reports,200)


def recover(plan, place, issue, catalog, effects):
    """Free workers from surplus production only after prolonged deprivation."""
    if place.get("hunger_weeks",0)<3 or any(s["status"]!="finished" for s in effects["states"]):
        return False
    report = plan["assessment"]["towns"][place["id"]]
    for s in effects["states"]:
        b = catalog.get(s["name"],{})
        kind = b.get("class")
        if kind not in ("hunter_lodge","gold_mine","sawmill","stonemill"):
            continue
        good = OUTPUT[kind]
        scarce = any(normalize_resource_key(k) in report.get("relief",{}) for k in b.get("upkeep",{}))
        surplus = report["stock"].get(good,0)>max(200,report["targets"].get(good,0))
        if (surplus and (report["jobs"]>report["workers"] or scarce)
                and not report.get("exports",{}).get(good) and not plan.get("assessment",{}).get("needs",{}).get(good)):
            return issue(place,"build_dismantle",building_name=s["name"])
    return False


def profitable_raid(owner,target,army,units):
    from game.storage import db
    from game.economy import calculate_building_effects, calculate_resource_flows
    h = db.houses.find_one({"name":owner}) or {}
    plan = db.strategies.find_one({"_id":h.get("id")})
    if not plan or plan["traits"]["greed"]<plan["traits"]["ambition"]:
        return False
    supply = db.army_supply.find_one({"_id":army["army_id"]}) or {}
    if supply.get("missed"):
        return False
    goods = calculate_resource_flows(target,calculate_building_effects(target))["seized"]
    cost = Counter()
    for uid,n in army["force"].items():
        for key,v in units[uid]["upkeep"].items():
            cost[normalize_resource_key(key)] += n*v
    return any(gap>=35 and goods.get(k,0)>cost[k] for k,gap in plan["assessment"]["needs"].items())
