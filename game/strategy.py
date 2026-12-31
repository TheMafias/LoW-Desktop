"""Ruler identity, remembered events and weekly council deliberation."""
from collections import Counter
from random import Random

from game.calendar import WEEK
from game.economy import district_plan, planned_flows
from game.planning import survey
from game.storage import db
from game.conflicts import participants
from game.loyalty import local as liege_loyalty

TRAITS = ("ambition aggression courage honor greed loyalty vengefulness compassion "
          "patience suspicion pride cunning").split()


def identity(person, family):
    rng = Random(f"{family['seed']}:{family['_id']}:{person['id']}:{person['born']}")
    if "traits" not in person:
        person["traits"] = {k: rng.randrange(101) for k in TRAITS}
    for key in ("leadership", "intelligence", "intrigue"):
        person["skills"].setdefault(key, rng.randint(2, 9))


def outlook(person):
    t = person["traits"]
    drive = t["aggression"] + t["ambition"] + t["courage"] - t["patience"]
    return "Expansionist" if drive >= 135 else "Defensive" if drive < 65 else "Pragmatic"


def remember(house, other, event, impact, turn, weeks=52, inherited=False, place=None, persistent=False, *, public=False):
    if not house or not other or house == other:
        return
    owner = db.houses.read(name=house)
    if not owner:
        return
    if public and impact < 0:
        reactions = ruler_backlash(owner, other, -impact, turn, removal=event=="Removed title")
        title = "King" if owner.get("royal") else "Warden"
        for witness, loss in reactions.items():
            remember(witness, other, f"{event} · {title} of House {house}", -loss,
                     turn, min(weeks, 104), place=place)
    key = owner["id"]
    with db.transaction():
        previous = db.recollections.read(_id=key)
        past = (previous or {}).get("events", [])
        entry = dict(other=other, event=event, impact=impact, turn=turn, weeks=weeks,
                     persistent=persistent,inherited=inherited, ruler=owner.get("ruler_id"), place=place)
        # Repeated deliveries refresh goodwill without swamping old grievances.
        history = [entry] + [m for m in past if (m["other"],m["event"],m["place"]) != (other,event,place)]
        changes = {"events":[m for i,m in enumerate(history) if i<64 or m.get("persistent")]}
        if previous is not None:
            db.recollections.update_loaded(previous, changes)
        else:
            db.recollections.update_one({"_id":key}, changes, upsert=True)


def ruler_backlash(target, actor, severity, turn, *, removal=False):
    """Use the political map's current, directional opinion, including human houses."""
    royal = target.get("royal")
    if not royal and target.get("rank") != "Warden":
        return {}
    from game.calendar import date_for
    from game.dynasty import head, month
    now = month(date_for(turn))
    name = target["name"]
    links = {r["house"]:r["relation"] for r in db.house_relations.snapshot()
             if r["target_house"] == name}
    memories = {r["_id"]:[m for m in r["events"] if m["other"] == name]
                for r in db.recollections.snapshot()}
    families = {f["_id"]:f for f in db.dynasties.snapshot()}
    penalties = {}
    for h in db.houses.snapshot():
        observer = h["name"]
        if observer in (name, actor):
            continue
        events = memories.get(h["id"], [])
        opinion = {"ally":25, "war":-40}.get(links.get(observer), 0)
        if events:
            family = families.get(h["id"])
            ruler = head(family, now) if family else None
            traits = dict(pride=50, honor=50, vengefulness=50)
            traits.update((ruler or {}).get("traits", {}))
            towns = db.province_details.find({"house":observer}) if any(
                m["event"] == "Seized territory" for m in events) else ()
            live = feelings(h, traits, turn, towns, persist=False, memories=events)
            opinion += sum(opinion_factors([m["value"] for m in live], traits["pride"], False, False).values())
        regional = removal and target.get("region") and h.get("region")==target["region"]
        if opinion > 0 or ((royal or regional) and opinion == 0):
            penalties[observer] = min(20, max(1, round(severity / (2 if opinion > 0 else 4))))
    return penalties


def feelings(h, traits, turn, towns, *, persist=True, memories=None):
    if memories is None:
        memories = [dict(m) for m in (db.recollections.read(_id=h["id"]) or {}).get("events", [])]
    result = []
    owned = {p["id"] for p in towns}
    legacy = {"Seized territory":.8,"Broke alliance":.5,"Answered the banners":.3,
                  "Delivered emergency food":.3,"Delivered emergency supplies":.3,"Supported rebellion":.5,"Traded supplies":.1,
                  "Refused grain relief":.1,"Declared war":.5,"Murdered parent":1}
    for m in memories:
        old = m["ruler"] != h.get("ruler_id")
        carry = legacy.get(m["event"],.6 if m["inherited"] else 0)
        if m.get("persistent"):
            result.append(dict(m,value=m["impact"]))
            continue
        if old and not carry:
            continue
        if not m.get("resolved") and m["event"] == "Seized territory" and m["place"] in owned:
            if not persist:
                continue
            m["resolved"] = True
            db.recollections.update_one({"_id":h["id"]}, {"events":memories})
        if m.get("resolved"):
            continue
        sensitivity = traits["vengefulness"] if m["impact"] < 0 else traits["honor"]
        lifetime = WEEK * m["weeks"] * (.6 + .008*sensitivity)
        if m["impact"] < 0:
            lifetime *= 1.2-traits.get("compassion",50)*.004
        value = m["impact"] * (1 - max(0,turn-m["turn"])/lifetime)
        if m["event"] == "Seized territory":
            value = m["impact"]
        if value * m["impact"] > 0:
            result.append(dict(m, value=round(value*(carry if old else 1),2)))
    return result


def score(value):
    return round(min(100,max(0,value)))


def opinion_factors(events, pride, friendly, hostile):
    return {"Gratitude":score(sum(v for v in events if v > 0)),
            "Resentment":-score(-sum(v for v in events if v < 0)*(1+pride/200)),
            "Ally":25 if friendly else 0, "War":-40 if hostile else 0}


def relationships(h, traits, memories, others, houses, power, enemies, allies, dependencies):
    views = {}
    a = h["name"]
    for b in sorted(others - {a}):
        if b not in houses:
            continue
        events = [m["value"] for m in memories if m["other"] == b]
        factors = opinion_factors(events, traits["pride"], b in allies, b in enemies)
        gratitude, resentment = factors["Gratitude"], -factors["Resentment"]
        kin = h.get("overlord_id") == houses[b]["id"]
        relative = power[b] / max(1,power[a]+power[b])
        opinion = sum(factors.values())
        views[b] = dict(opinion=max(-100,min(100,opinion)),
            trust=score(65-traits["suspicion"]*.35+opinion*.65),
            fear=score(120*relative-traits["courage"]*.4),
            respect=score(relative*80+gratitude*.3+10*(b in allies)),
            envy=score(relative*traits["ambition"] + 15*houses[b].get("royal",False)),
            gratitude=gratitude, resentment=resentment, dependency=score(dependencies[b]),
            loyalty=score((liege_loyalty(h) if kin else 10) + opinion*.35 + (traits["loyalty"]-50)*.3))
    return views


def assess(h, towns, temperatures, threats, power, family, traits, supply=None):
    reports = {}
    needs, stocks, yields, risks = {}, Counter(), {}, []
    population = jobs = workers = troops = 0
    security = stability = 100
    for p in towns:
        effects = district_plan(p)
        flows = (planned_flows(supply.garrisons[p["id"]],effects,army_charges=supply.charges[p["id"]])
                 if supply else planned_flows(p,effects))
        yields[p["id"]] = flows["production"]
        stock = p.get("stockpiles") or {}
        stocks.update(stock)
        population += p.get("population",0)
        jobs += flows["labor"]["jobs"]
        workers += flows["labor"]["available"]
        troops += sum((p.get("units") or {}).values())
        use = flows["consumption"]
        report = reports[p["id"]] = survey(p,effects,flows,temperatures,traits,bool(threats or h.get("warning")))
        reserve = report["targets"]["Food"]
        security = min(security,score(100*stock.get("Food",0)/max(1,reserve)))
        stability = min(stability,score(85+p.get("stability",0)-25*bool(p.get("siege"))-20*p.get("hunger_weeks",0)))
        for shortages in flows["funding"].values():
            for good in shortages:
                needs[good] = max(65,needs.get(good,0))
        for good, spent in use.items():
            balance = flows["local_net_production"][good]
            if spent <= 0:
                continue
            goal = report["targets"].get(good,0)
            gap = score(100*(goal-stock.get(good,0))/max(1,goal))
            if gap and (balance < 0 or good == "Food" and report["first"].get("Food",99)<=26):
                needs[good] = max(needs.get(good,0),gap)
                risks.append(dict(town=p["name"], good=good, gap=gap,
                                  weeks=report["first"].get(good)))
    from game.commerce import specialize
    specialize(h,towns,reports)
    risk = sum(power[b] for b in threats)
    support = {n for side in participants(h["name"]) for n in side}
    force = sum(power[n] for n in support | {h["name"]})
    health = dict(food=security, economy=score(70 + h.get("treasury",0)/20 - sum(needs.values())/3),
                  military=score(100*force/max(1,force+risk)), stability=stability,
                  influence=score(h.get("legitimacy",h.get("allegiance",50))),
                  dynasty=score(35 + 55*bool(h.get("heir_name")) - 30*bool(family.get("plot"))))
    return dict(towns=reports, health=health, needs=needs, risks=sorted(risks,key=lambda r:-r["gap"]),
                population=population, workers=workers, jobs=jobs, troops=troops,
                treasury=h.get("treasury",0), reserves=dict(stocks)), yields


def record(plan, text, rejected=False):
    e = dict(turn=plan["turn"], text=text, rejected=rejected)
    history = plan["history"]
    if not history or history[0] != e:
        history.insert(0,e)
        del history[24:]


def deliberate(h, family, leader, towns, temperatures, turn, borders, houses, power,
               enemies, allies, dependencies, threats, previous, contacts, supply=None):
    t = leader["traits"]
    skill = leader["skills"].copy()
    for role,area in (("steward","stewardship"),("marshal","martial"),("chancellor","diplomacy")):
        skill[area] = max(skill[area],min(10,h.get("court",{}).get(role,0)))
    a = h["name"]
    week = turn//WEEK
    phase = sum(map(ord,h["id"]))
    rank = h.get("rank","Lord")
    reset = not previous or previous["leader"] != leader["id"] or previous["rank"] != rank or previous["ruler"] != family["ruler"]
    memory = feelings(h,t,turn,towns)
    contacts=set(contacts)|{g["target"] for g in db.grievances.indexed(owner=a)}
    contacts.update(n for m in db.marriages.snapshot() if a in m["pair"] for n in m["pair"])
    memory=[m for m in memory if m["other"] in contacts or m["event"]=="Broke trade agreement"]
    views = relationships(h,t,memory,contacts,houses,power,enemies,allies,dependencies)
    assessment, output = assess(h,towns,temperatures,threats,power,family,t,supply)
    health = assessment["health"]
    health["stability"] = score(health["stability"] + skill["leadership"]-5)
    if family.get("plot"):
        health["stability"] = min(health["stability"],35)
    flags = dict(land=sorted(p["id"] for p in towns), enemies=sorted(enemies),
                 plot=bool(family.get("plot")), heir=h.get("heir_name"), threats=sorted(threats))
    urgent = reset or previous["flags"] != flags or health["food"] < 30 or health["stability"] < 45
    due = lambda n: urgent or (week+phase)%n == 0
    from game.ambitions import pursue
    ambitions, project, chronicle = pursue(h,family,t,towns,houses,power,contacts,memory,health,turn,previous)
    priorities = {
        "Secure provisions": 100-health["food"] + t["compassion"]/10,
        "Repair the economy": 100-health["economy"] + t["greed"]/4,
        "Defend the realm": 100-health["military"] + 25*bool(enemies) + t["loyalty"]/8,
        "Strengthen the court": 100-min(health["dynasty"],health["stability"]) + t["pride"]/5,
        "Expand holdings": (t["ambition"]+t["aggression"]+t["courage"])/4 - (100-health["food"])*.6,
        "Settle grievances": max((v["resentment"] for v in views.values()),default=0)*t["vengefulness"]/100,
        "Wait and conserve": 22+t["patience"]/4}
    political = "Protect royal authority" if h.get("royal") else ("Keep vassals loyal" if rank=="Warden" else "Gain standing")
    priorities[political] = 25 + t["ambition"]/4 + (100-health["influence"])/3
    goals = {"Develop the estates":"Repair the economy","Command the strongest fleet":"Defend the realm",
             "Dominate the marches":"Defend the realm","Lead maritime trade":"Repair the economy",
             "Achieve self-sufficiency":"Secure provisions","Build the largest granaries":"Secure provisions",
             "Fortify the domain":"Defend the realm","Arrange a marriage":"Strengthen the court",
             "Avenge a grievance":"Settle grievances","Secure winter stores":"Secure provisions", "Reclaim family land":"Settle grievances",
             "Establish a fleet":"Repair the economy", "Build a fortune":"Repair the economy", "Secure the succession":"Strengthen the court",
             "Protect the heartland":"Defend the realm","Expand the demesne":"Expand holdings",
             "Command the strongest army":"Defend the realm"}
    for weight, goal in zip((22,10,5),ambitions):
        priorities[goals.get(goal,political)] += weight
    if family.get("plot"):
        priorities["Strengthen the court"] = 100
    if health["food"] < 25:
        priorities["Secure provisions"] = 105
    priorities = {k:score(v) for k,v in sorted(priorities.items(),key=lambda row:-row[1])}
    objective = next(iter(priorities))
    if not reset and not due(13) and previous["objective"] in priorities:
        old = previous["objective"]
        if priorities[old]+10 >= priorities[objective]:
            objective = old
    plan = dict(turn=turn, claim_target=None, ruler=family["ruler"], leader=leader["id"], name=leader["name"], rank=rank,
                traits=t, skills=skill, memories=memory, views=views, assessment=assessment, flags=flags,
                project=project, chronicle=chronicle, priorities=priorities, ambitions=ambitions, objective=objective,
                history=[] if reset else previous["history"], economy=due(4), military=due(2),
                diplomacy=due(8), strategic=due(13), expansion=due(26))
    if reset or previous["objective"] != objective:
        record(plan, f"Council priority · {objective}")
    if not reset:
        for pid,r in assessment["towns"].items():
            last = previous["assessment"].get("towns",{}).get(pid,{})
            if not r["committed"] and not plan["economy"]:
                r["projects"] = last.get("projects",[])
                r["rejected"] = last.get("rejected",[])
                for task in r["projects"]:
                    if task["name"] in last.get("pipeline",[])[:1]:
                        for good,n in task["bill"].items():
                            r["targets"][good] = max(r["targets"].get(good,0),n)
    if not reset and previous.get("claim_target") in borders and not enemies:
        plan["claim_target"] = previous["claim_target"]
    return plan, output


def raid_value(plan, target, output):
    """Only besieged fortified garrisons surrender weekly production."""
    if not target.get("walls") or not sum((target.get("units") or {}).values()) or target.get("siege"):
        return 0, None
    needs = plan["assessment"]["needs"]
    prices = plan.get("policy",{}).get("prices",{})
    choices = [(gap * min(1, output.get(good,0)/25)*prices.get(good,1),good) for good,gap in needs.items()
               if gap >= 25 and output.get(good,0)>0]
    if not choices:
        return 0, None
    value, good = max(choices)
    return round(value*(.4+plan["traits"]["greed"]/500)),good


def war_value(plan, rival, relative, authorized, loot):
    v = plan["views"].get(rival,{})
    t = plan["traits"]
    leverage = min(30,30*(relative-1))
    grievance = v.get("resentment",0)*t["vengefulness"]/170
    cost = (v.get("trust",0)+v.get("fear",0)+v.get("dependency",0))/6
    motive = plan["priorities"]["Expand holdings"] + leverage + grievance + loot*.6
    return round(motive - cost + (32 if authorized else -t["honor"]*.12))


def stage(plan, target=None, enemy=None):
    if target:
        return f"Mobilize against {target}, then review strength and supplies"
    if enemy:
        return f"Keep a home guard and find a safe approach to {enemy}"
    need = plan["assessment"]["needs"]
    if need:
        return f"Replenish {max(need, key=need.get)} before committing more troops"
    return {"Gain standing":"Seek support from the liege",
            "Keep vassals loyal":"Review taxes and obligations",
            "Protect royal authority":"Review disputes and rival power",
            "Strengthen the court":"Protect the succession",
            "Expand holdings":"Train field troops and assess border claims",
            "Defend the realm":"Recruit and reinforce exposed holdings",
            "Repair the economy":"Invest in local production"}.get(plan["objective"],"Conserve reserves and review threats")
