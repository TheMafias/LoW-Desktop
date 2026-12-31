"""House-wide recruiting goals, measured in individual soldiers."""
from collections import Counter
from math import ceil
from game.planning import costs


def muster_site(house, towns, assessment, catalog, graph=None):
    """Plan one additional recruitment center at a time, including work in progress."""
    reports = assessment["towns"]
    candidates = []
    centers = 0
    for p in towns:
        states = p.get("buildings_state") or []
        if any(catalog.get(b["name"], {}).get("class") == "barracks" and
               b["status"] != "demolishing" for b in states):
            centers += 1
            continue
        if not states and any("Barracks" in b for b in p.get("buildings", [])):
            centers += 1
            continue
        if p.get("siege") or p.get("occupation"):
            continue
        r = reports[p["id"]]
        spare = r["workers"] - r["jobs"]
        metal = r["production"].get("Metal", 0) - r["use"].get("Metal", 0)
        from game.travel import has_road
        position = len((graph or {}).get(p["id"],())) + 3*has_road(p) + 2*(p["id"]==house.get("capital_province_id"))
        stores = sum(min(1,r["stock"].get(g,0)/max(1,n)) for g,n in costs(catalog["Barracks"]).items())
        score = (not p.get("hunger_weeks") and r["first"].get("Food", 99)>12,
                 spare >= catalog["Barracks"]["workforce_required"]+100, metal>0,
                 position+stores+min(4,spare/250), spare, p["id"])
        candidates.append((score,p["id"]))
    minimum = {"Warden":2,"King":5}.get(house.get("rank"),1)
    if centers >= max(minimum,ceil(len(towns)/3)) or not candidates:
        return
    r = reports[max(candidates)[1]]
    r["first_barracks"] = True
    building = catalog["Barracks"]
    bill = Counter(costs(building))
    bill["Metal"] += 12*building.get("upkeep",{}).get("metal",0)
    for good, amount in bill.items():
        if amount <= 0:
            continue
        target = max(r["targets"].get(good,0), amount + r["committed"].get(good,0))
        r["targets"][good] = target
        gap = target - r["stock"].get(good,0)
        if gap > 0:
            needs = assessment["needs"]
            needs[good] = max(needs.get(good,0), gap)


def goals(house, towns, plan, sizes, neighbors, vassals, enemies, power):
    reports = plan["assessment"]["towns"]
    traits = plan["traits"]
    ambition = plan["ambitions"][0]
    rank = house.get("rank")
    low, high = {"King":(5000,8000), "Warden":(1800,2800)}.get(rank,(700,1200))
    aggressive = traits.get("aggression",50)>=65
    cautious = traits.get("patience",50)>=65 and not aggressive
    economic = ambition in ("Build a fortune","Lead maritime trade")
    loyal = traits.get("loyalty",50)>=70 and rank!="King"
    ambitious = traits.get("ambition",50)>=65 or ambition=="Command the strongest army"
    expansion = bool(plan.get("invasion") or enemies or house.get("warning") or plan.get("claim_target") or
                     plan["objective"] in ("Expand holdings","Settle grievances") or
                     ambition in ("Dominate the marches","Expand the demesne","Reclaim family land"))
    current = sizes[house["name"]]
    training = sum(100*u.get("count",1) for p in towns for u in p.get("units_state",[]))
    local = sum(reports[p["id"]]["guard"]["target"] for p in towns)
    population = sum(p["population"] for p in towns)
    income = max(0,plan["budget"].get("income",0))
    rival = max((sizes.get(n,0) for n in neighbors if n != house["name"]),default=0)
    strongest = max((sizes.get(n,0) for n in vassals),default=0)
    rival_power = max((power.get(n,0) for n in vassals),default=0)
    consolidate = rank=="Warden" and strongest>0 and (
        current<1.2*strongest or power.get(house["name"],0)<1.2*rival_power)
    # Aim for about 5% of residents, plus companies funded by recurring income.
    target = max(low, min(high, int(population*.05)+100*int(income//15)))
    if ambitious:
        target = max(target,min(high,rival+100))
    if economic and not expansion:
        target = max(low,target-100)
    if rank=="Warden":
        target = max(target,ceil(1.2*strongest))
    defense = max(200,low//4) + 100*(cautious+loyal+bool(plan["flags"].get("threats")))
    if enemies:
        defense += min(low//3,max((sizes.get(e,0) for e in enemies),default=0)//5)
    attack = max(200,low//3) if expansion else 0
    defense = 100*ceil(defense/100)
    attack = 100*ceil(attack/100)
    target = 100*ceil(max(target+100*(aggressive+loyal+cautious),local+defense+attack)/100)
    invasion = plan.get("invasion",{})
    target = max(target,local+invasion.get("required",0))
    remaining = max(0,target-current-training)
    invaded = any(r["guard"].get("incoming") for r in reports.values())
    floor = .70 if invaded else .80 if aggressive else .95 if cautious else .90
    fraction = {"King":.07,"Warden":.05}.get(rank,.03)
    if aggressive or enemies or consolidate:
        fraction *= 1.25
    elif cautious:
        fraction *= .8
    reserve = min(remaining,ceil(round(population*fraction,8)))
    centers = []
    for p in towns:
        r = reports[p["id"]]
        r["military_workers"] = 0
        if reserve and (r.get("first_barracks") or any("Barracks" in name for name in p.get("buildings",[]))):
            capacity = max(0,int(r["workers"]-floor*r["jobs"]))
            centers.append((capacity,p["id"]))
    for i,(capacity,pid) in enumerate(sorted(centers)):
        share = min(capacity,ceil(reserve/(len(centers)-i)))
        reports[pid]["military_workers"] = share
        reserve -= share
    if invasion:
        r=reports[invasion["base"]]
        r["targets"]["Food"]=max(r["targets"].get("Food",0),invasion["food"])
    plan["campaign_weeks"] = campaign_weeks(reports,invasion.get("required",max(100,attack)))
    weeks = 16 if cautious or economic else 8 if aggressive or consolidate else 12
    # Split the entire planned field force between home response and campaigns.
    surplus = target-local-defense-attack
    if expansion:
        attack += surplus
    else:
        defense += surplus
    plan["recruitment"] = dict(target=target, strength=current, training=training,
        remaining=remaining, garrisons=local, mobile=defense, offensive=attack,
        consolidate=consolidate, strongest_vassal=strongest, reserve_weeks=weeks,
        economic=economic, expansion=expansion, staffing_floor=floor)
    # Keep a mobile response force at home. It may still reinforce a threatened town.
    if enemies:
        # Release the campaign contingent even when the house is below target.
        defense = min(defense,max(0,current-local-attack))
    for p in sorted(towns,key=lambda p:p["id"]!=house.get("capital_province_id")):
        report = reports[p["id"]]
        spare = max(0,sum(p["units"].values())-report["guard"]["target"])
        report["mobile_reserve"] = min(defense,spare)
        defense -= report["mobile_reserve"]
    if consolidate and not plan.get("emergency"):
        plan["stage"] = "Consolidate wardenship and recruit against vassal strength"


def campaign_weeks(reports, soldiers):
    """Estimate the intended column's rations even before promotion begins."""
    spare = sum(max(0,r.get("stock",{}).get("Food",0)-r.get("targets",{}).get("Food",0)+r.get("campaign_food",0))
                for r in reports.values())
    return int(spare//(25*max(1,ceil(soldiers/100))))


def safe_draft(report,jobs,population):
    from game.economy import get_workforce_ratio
    ratio = min(1,(population-100)*get_workforce_ratio()/max(1,jobs))
    current = min(1,report["workers"]/max(1,report["jobs"]))
    loss = max(0,1-ratio/max(.01,current))
    for good in ("Food","Wood"):
        balance = report["stock"].get(good,0)
        forecast = report.get("seasonal",{}).get(good,[])
        if report["first"].get(good,99)<=12:
            return False
        for delta in forecast[:26]:
            balance += delta-loss*max(0,delta+report["use"].get(good,0))
            if balance<0:
                return False
    return True


def prepare_front(house,towns,plan,prior,options,graph,land,turn,loot):
    """Maintain one reachable objective. Never count prospective troops as present."""
    from game import travel
    from game.storage import db
    from game.envoys import send
    from game.world import get_house_relation
    old=(prior or {}).get("invasion",{})
    order=house.get("preparation")
    if order:
        old=order
    aggressive=plan["traits"].get("aggression",50)>=65
    if not (old or aggressive or plan.get("expansion") or plan.get("claim_target")
            or plan["objective"] in ("Expand holdings","Settle grievances")
            or plan.get("distress_weeks",0)>=3):
        return
    choices=[]
    reports=plan["assessment"]["towns"]
    for base in towns:
        if base.get("siege") or base.get("occupation"):
            continue
        for pid in sorted(graph[base["id"]]):
            target=land.get(pid)
            if not target or target["house"] not in options or target.get("siege"):
                continue
            if order and (pid!=order["target"] or base["id"]!=order["base"] or target["house"]!=order["enemy"]):
                continue
            enemy=target["house"]
            defenders=sum(target["units"].values())
            walls=target.get("walls",0)
            value,_=loot(house["name"],target)
            priority=(value+target["population"]/500-defenders/100-4*walls
                      +20*(pid==old.get("target"))+40*(enemy==plan.get("claim_target"))
                      -plan.get("views",{}).get(enemy,{}).get("opinion",0))
            choices.append((priority,pid,base["id"],enemy,defenders,walls))
    if not choices:
        return
    _,pid,base,enemy,defenders,walls=max(choices)
    weeks=travel.cost(land[pid])
    required=100*max(1,ceil((defenders*(1.05 if aggressive else 1.35)+50+walls*50)/100))
    if order:
        required=order["required"]
        weeks+=2 if walls else 0
    food=25*ceil(required/100)*weeks
    r=reports[base]
    r["targets"]["Food"]=r["targets"].get("Food",0)+food
    r["campaign_food"]=food
    short=r["targets"]["Food"]-r["stock"].get("Food",0)
    if short>0:
        plan["assessment"]["needs"]["Food"]=max(plan["assessment"]["needs"].get("Food",0),short)
    requested=(prior or {}).get("support_requested",-10000)
    plan["invasion"]=dict(base=base,target=pid,enemy=enemy,required=required,food=food,walls=walls)
    if order:
        plan["invasion"]["committed"]=True
    plan["support_requested"]=requested
    plan["campaign_weeks"]=campaign_weeks(reports,required)
    if (turn-requested>=52*7 and house.get("overlord_id") and not plan.get("emergency")
            and plan["campaign_weeks"]>=weeks and (plan.get("claim_target")==enemy
            or house.get("warning")==enemy or plan.get("diplomacy") and aggressive)):
        lord=db.houses.find_one({"id":house["overlord_id"]})
        if lord and lord["name"]!=enemy and get_house_relation(lord["name"],enemy)!="ally":
            if not db.authorizations.find_one({"actor":house["name"],"target":enemy,"cause":"land"}):
                try:
                    send(house["name"],lord["name"],"authorize",
                         dict(third=enemy,cause="land",objective="Capture "+land[pid]["name"]),turn)
                except ValueError:
                    pass
                else:
                    plan["support_requested"]=turn


def organize(towns,reports,graph,units,plan):
    """Reinforce the staging town, combine fragments, then supply training centers."""
    from game.garrisons import available,supply_problem
    from game.formations import roster
    owned={p["id"]:p for p in towns if not p.get("occupation") and not p.get("siege")}
    front=plan.get("invasion",{})
    candidates=[]
    for home,p in owned.items():
        if front.get("committed") and home==front["base"]:
            continue
        # Each candidate moves one type. Consider both ways of filling the home guard.
        free=available(p,reports[home],domestic=True)
        free.update(available(p,reports[home],domestic=True,campaign=True))
        trained=available(p,reports[home],campaign=True) if home!=front.get("base") else {}
        if not free:
            continue
        reachable={home}
        queue=[home]
        for node in queue:
            for other in sorted(graph[node]):
                if other in owned and other not in reachable:
                    reachable.add(other)
                    queue.append(other)
        for dest in queue[1:]:
            target=owned[dest]
            report=reports[dest]
            if target.get("hunger_weeks") or report["guard"]["incoming"]:
                continue
            center=any("Barracks" in n for n in target.get("buildings",[]))
            staging=dest==front.get("base")
            reinforce=(not front and not center and trained and report["guard"]["risk"]>reports[home]["guard"]["risk"]
                       and any("Barracks" in b for b in p.get("buildings",[])))
            if not (center or staging or reinforce):
                continue
            stationed=roster(target,target["house"])[1]
            for uid,n in free.items():
                have=stationed.get(uid,0)
                if front.get("committed"):
                    if not staging:
                        continue
                    present=sum(available(target,report,campaign=True).values())+report["guard"]["pending"]
                    count=min(n,ceil(front["required"]*1.1)-present) if present<front["required"] else 0
                    priority=3
                elif staging and uid!="militia":
                    present=sum(q for k,q in stationed.items() if k!="militia")
                    count=min(n,front["required"]+report["guard"]["target"]-present)
                    priority=3
                elif center and uid=="militia" and have<100:
                    if any("Barracks" in b for b in p.get("buildings",[])) and n>=100 and not have:
                        continue
                    count=min(n,100-have)
                    priority=2
                elif center and have%100 and n>=100-have%100 and home!=front.get("base"):
                    count=100-have%100
                    if n%100<count or have%100+n%100<100:
                        continue
                    priority=1
                elif reinforce and trained.get(uid,0)>=100 and not any(k!="militia" and v for k,v in stationed.items()):
                    count=100
                    priority=0
                else:
                    continue
                force={uid:count}
                if count<=0 or supply_problem(report,force,units,4) or supply_problem(
                        reports[home],force,units,1,existing=True,urgent=True):
                    continue
                candidates.append((priority,count,home,dest,uid))
    if candidates:
        priority,count,home,dest,uid=max(candidates)
        return priority,owned[home],owned[dest],{uid:count},{3:"assemble field army",2:"prepare training",1:"combine companies",0:"reinforce border"}[priority]


def assembled(front,land,reports,units,bold):
    from game.garrisons import available,supply_problem
    from game.travel import cost
    base=land[front["base"]]
    report=reports[front["base"]]
    force=available(base,report,campaign=True)
    required=ceil(front["required"]*(.85 if bold else 1))
    if sum(force.values())<required:
        return False
    weeks=cost(land[front["target"]])
    if report["stock"].get("Food",0)<report["targets"].get("Food",0):
        return False
    # Rations are already in the campaign reserve. Do not bill them twice.
    return not supply_problem(report,force,units,weeks,existing=True)
