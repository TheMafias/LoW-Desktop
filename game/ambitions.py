"""Private, persistent ruler projects and the public evidence of their conduct."""
from game.calendar import WEEK

ARCHETYPES = {
    "Conqueror": ("ambition", "aggression", "courage"),
    "Schemer": ("cunning", "ambition", "patience"),
    "Loyalist": ("loyalty", "honor", "patience"),
    "Opportunist": ("ambition", "cunning", "-honor"),
    "Steward": ("compassion", "patience", "-aggression"),
    "Tyrant": ("pride", "aggression", "-compassion"),
    "Merchant": ("greed", "patience", "cunning"),
    "Vengeful": ("vengefulness", "pride", "aggression"),
    "Timid": ("-courage", "suspicion", "-aggression"),
    "Diplomat": ("honor", "compassion", "cunning"),
    "Usurper": ("ambition", "cunning", "-loyalty"),
    "Zealot": ("loyalty", "aggression", "honor"),
}


def personality(traits):
    def strength(key):
        return 100-traits[key[1:]] if key.startswith("-") else traits[key]
    scores = {name:sum(map(strength,keys))/len(keys) for name,keys in ARCHETYPES.items()}
    return [name for name in sorted(scores,key=scores.get,reverse=True)[:2]
            if scores[name]>=60] or ["Pragmatic"]


def pct(n):
    return max(0,min(100,round(n)))


def pursue(h, family, t, towns, houses, power, contacts, memory, health, turn, previous):
    """Reconsider the alternatives annually. Keep the goalpost fixed through setbacks."""
    a = h["name"]
    peers = [houses[n] for n in sorted(contacts-{a}) if n in houses and
             houses[n].get("region")==h.get("region") and not houses[n].get("royal")]
    old = (previous or {}).get("project",{})
    archive = list((previous or {}).get("chronicle",[]))
    same = previous and previous.get("ruler")==family["ruler"]
    score, measures = {}, {}
    def offer(goal, weight, current, target, unit, action, focus=None):
        score[goal] = weight
        measures[goal] = dict(current=current, target=target, unit=unit, action=action, focus=focus)

    crown = h.get("royal")
    rank = h.get("rank")
    lord = next((b for b in houses.values() if b["id"]==h.get("overlord_id")),{})
    wealth = h.get("treasury",0)
    troops = power[a]
    drive = t["ambition"] + (100-t["loyalty"])*.4
    if crown:
        offer("Preserve the Crown",125,0,52,"weeks", "Maintain authority for a year")
    elif rank=="Warden":
        offer("Lead the kingdom",drive,0,1,"crown","Secure banner support and challenge a weak Crown",lord.get("name"))
    elif rank=="Minor lord":
        offer("Become warden",drive,0,1,"office","Earn royal favor and petition for office",lord.get("name"))
    if not h.get("heir_name") or old.get("goal")=="Secure the succession":
        offer("Secure the succession",135,int(bool(h.get("heir_name"))),1,"heir","Arrange a marriage and protect the heir")
    sovereign = family.get("people",{}).get(family["ruler"],{})
    if not sovereign.get("spouse") and sovereign.get("born") is not None:
        from game.calendar import date_for
        from game.dynasty import age,month
        if 18<=age(sovereign,month(date_for(turn)))<46:
            offer("Arrange a marriage",t["pride"]*.6+t["cunning"]*.5,0,1,"marriage","Choose a spouse to strengthen the court")
    if any(not p.get("walls") for p in towns) or old.get("goal")=="Fortify the domain":
        offer("Fortify the domain",t["suspicion"]*.75+t["patience"]*.45,
              sum(bool(p.get("walls")) for p in towns),len(towns),"fortified settlements",
              "Fund palisades after protecting winter stocks")
    grievances = [m for m in memory if m.get("impact",0)<-20 and not m.get("place")]
    if grievances:
        rival = min(grievances,key=lambda r:r["value"])
        offer("Avenge a grievance",t["vengefulness"]+t["pride"]*.4,0,1,"victory",
              "Win a battle against a rival",rival["other"])
    offer("Build a fortune",t["greed"]+t["patience"]*.3,wealth,
          max(wealth+500,max((b.get("treasury",0) for b in peers),default=0)+1),"gold","Grow production and retain a cash reserve")
    offer("Command the strongest army",t["courage"]+t["pride"]*.25,troops,
          max(troops+2,max((power[b["name"]] for b in peers),default=0)+1),"strength","Train field troops without stripping farms")
    offer("Expand the demesne",t["aggression"]+t["ambition"]*.4-4*len(towns),
          len(towns),len(towns)+1,"settlements","Secure a defensible neighboring settlement")
    safe = not any(p.get("siege") or p.get("occupation") or p.get("hunger_weeks") for p in towns)
    offer("Protect the heartland",t["compassion"]+t["loyalty"]*.35,int(safe),26,
          "safe weeks","Maintain six months without hunger, occupation or siege")
    offer("Secure winter stores",t["patience"]*.5+t["compassion"]*.45+20*(health["food"]<40),
          health["food"],95,"food security","Produce a winter surplus")
    if rank=="Warden":
        offer("Dominate the marches",t["pride"]*.5+t["ambition"]*.5,
              troops,max([troops+1]+[power[n]+1 for n in contacts if n in houses and houses[n].get("rank")=="Warden"]),
              "strength","Outmatch rival wardens while retaining loyal banners")
    if not crown and h.get("allegiance",100)<85:
        offer("Win royal favor",t["loyalty"]+t["honor"]*.28,h.get("allegiance",0),85,
              "allegiance","Honor royal summons and support succession")
    if lord and h.get("dues",0)>15:
        offer("Reduce obligations",t["greed"]*.6+(100-t["loyalty"])*.5,
              30-h["dues"],15,"tax relief","Petition the Crown for lower dues")
    if any(p.get("fleet") or "Port" in p.get("buildings",[]) or p.get("coastal") for p in towns):
        offer("Establish a fleet",t["greed"]*.6+t["courage"]*.5,
              sum(sum(p.get("fleet",{}).values()) for p in towns),1,"ship","Fund a port and commission a patrol")
    if h.get("realm_metrics"):
        metrics = h["realm_metrics"]
        neighbors = [b["realm_metrics"] for b in peers if b.get("realm_metrics")]
        if metrics["ports"]:
            offer("Lead maritime trade",t["greed"]*.7+t["cunning"]*.4,metrics["trade"],
                  max([1]+[b["trade"]+1 for b in neighbors]),"trade ships","Build a merchant fleet and supply coastal towns")
            offer("Command the strongest fleet",t["courage"]*.55+t["pride"]*.55,metrics["war"],
                  max([1]+[b["war"]+1 for b in neighbors]),"warships","Maintain stronger patrols than regional rivals")
        offer("Develop the estates",t["compassion"]*.6+t["greed"]*.4,metrics["prosperity"],
              min(100,metrics["prosperity"]+15),"average prosperity","Invest in civilian production and ease taxes")
        offer("Build the largest granaries",t["patience"]*.7+t["greed"]*.3,metrics["food"],
              max([metrics["food"]+500]+[b["food"]+1 for b in neighbors]),"food","Expand farms and hold a regional food reserve")
        offer("Achieve self-sufficiency",t["patience"]*.55+t["suspicion"]*.5,metrics["stable"],
              len(towns),"supplied settlements","Hold 500 food and wood per town without hunger")
    feud = next((m for m in memory if m["event"]=="Seized territory"),None)
    if feud:
        offer("Reclaim family land",90+t["vengefulness"]*.65,0,1,"settlement",
              "Recover the family holding",feud["other"])
        measures["Reclaim family land"]["place"] = feud["place"]
    goal = old.get("goal")
    prior = measures.get(goal)
    done = bool(goal and ((goal=="Arrange a marriage" and sovereign.get("spouse")) or
                (goal=="Avenge a grievance" and old.get("victory")) or
                (goal=="Become warden" and rank=="Warden") or
                (goal=="Lead the kingdom" and crown) or
                (goal=="Win royal favor" and h.get("allegiance",0)>=85) or
                (goal=="Reduce obligations" and h.get("dues",20)<=15) or
                (goal=="Reclaim family land" and any(p["id"]==old.get("place") for p in towns))))
    if same and prior:
        prior["target"] = old["target"]
        if goal=="Fortify the domain":
            prior["target"] = len(towns)
        if goal=="Preserve the Crown":
            prior["current"] = (turn-old["start"])//WEEK
        if goal=="Avenge a grievance":
            prior["focus"] = old["focus"]
            if old["focus"] not in contacts:
                prior = None
        if goal=="Protect the heartland" and safe:
            prior["current"] = old["current"] + int(turn>previous["turn"])
        if goal=="Reclaim family land":
            prior.update(place=old["place"],focus=old["focus"])
        done |= bool(prior and prior["current"] >= prior["target"])
    abandoned = (not prior or not same or previous["rank"]!=rank or
                 (turn-old["progress_turn"]>=104*WEEK and (turn-old["start"])%(52*WEEK)==0))
    if goal and (done or abandoned):
        result = "Succeeded" if same and done else "Succession" if not same else "Reconsidered"
        archive.insert(0,dict(turn=turn,goal=goal,name=previous["name"],result=result))
        goal = None
    for name in list(score):
        if measures[name]["current"]>=measures[name]["target"] and name!=goal:
            del score[name]
        elif any(r["goal"]==name and turn-r["turn"]<52*WEEK for r in archive):
            score[name] -= 65
    ranked = sorted(score,key=score.get,reverse=True)
    if not goal:
        goal = ranked[0]
    project = dict(measures[goal],goal=goal)
    if goal in ("Become warden","Lead the kingdom"):
        from game.contests import challenge
        effort = challenge(h,lord,turn)
        # Political influence is progress toward a title, never the title itself.
        followers = [b for b in houses.values() if b.get("overlord_id")==h["id"]]
        backing = sum(b.get("warden_allegiance",0)>=60 for b in followers)
        influence = (backing*10 if followers else h.get("allegiance",0))
        influence += 100-lord.get("legitimacy",lord.get("allegiance",50))
        influence += effort.get("favor",0)+effort.get("evidence",0)+len(effort.get("support",[]))*6
        project["influence"] = influence
        project["best_support"] = max(influence,old.get("best_support",0)) if goal==old.get("goal") and same else influence
    current = project["current"]
    if old.get("goal")==goal and not abandoned and not done:
        project.update(start=old["start"],best=max(current,old["best"]),
                       progress_turn=turn if current>old["best"] else old["progress_turn"])
    else:
        project.update(start=turn,best=current,progress_turn=turn)
    if project.get("influence",0)>old.get("best_support",0):
        project["progress_turn"] = turn
    ranked.remove(goal)
    if same and not abandoned and not done and (turn-project["start"])%(52*WEEK):
        held = [g for g in previous["ambitions"][1:] if g in ranked]
        ranked = held + [g for g in ranked if g not in held]
    return [goal]+ranked[:2],project,archive[:16]


def prepare(plan,h,houses,power,previous,forecasts=None):
    """Estimate support from known oaths, without assuming every banner answers."""
    a = h["name"]
    t = plan["traits"]
    project = plan["project"]
    goal = project["goal"]
    old = (previous or {}).get("readiness",{})
    health = plan["assessment"]["health"]
    vassals = [b for b in houses.values() if b.get("overlord_id")==h["id"]]
    supporters = [b for b in vassals if b.get("warden_allegiance",b.get("allegiance",0))>=60]
    support = pct(100*len(supporters)/len(vassals)) if vassals else health["influence"]
    lord = next((b for b in houses.values() if b["id"]==h.get("overlord_id")),None)
    opposed = lord and goal in ("Lead the kingdom","Become warden")
    from game.contests import challenge, lessons
    effort = challenge(h,lord,plan["turn"]) if opposed else {}
    if effort:
        support = pct(support + 5*len(effort.get("support",[])))
    strength = power[a]+sum(power[v["name"]] for v in supporters)*.65
    if opposed:
        other = power[lord["name"]]
        if forecasts:
            strength, other = forecasts.balance(a,lord["name"])
        military = pct(80*strength/max(1,other))
    else:
        military = health["military"]
    economy = min(health["food"],health["economy"])
    overall = pct(.4*military+.3*support+.3*economy)
    reasons = []
    if plan["emergency"] or economy<40:
        reasons.append("Rebuild civilian reserves")
    if opposed and support<50:
        reasons.append("Insufficient political support")
    if military<50:
        reasons.append("Strengthen the garrison and field army")
    if opposed and lord.get("legitimacy",lord.get("allegiance",0))>55:
        reasons.append("Liege still secure")
    last = plan["turn"] if plan["flags"]["enemies"] else old.get("last_war",-1000)
    campaigns = {n:date for n,date in (previous or {}).get("campaigns",{}).items()
                 if plan["turn"]-date<26*WEEK}
    plan["campaigns"] = campaigns
    plan["lessons"] = lessons(h,t,plan["turn"])
    if any(r["recover"] for r in plan["lessons"].values()) and not plan["flags"]["enemies"] and not plan["emergency"]:
        reasons.append("Rebuild after repeated failed offensives")
        plan["objective"] = "Repair the economy" if economy<75 or plan["campaign_weeks"]<6 else "Defend the realm"
    phase = ("Defend holdings" if plan["flags"]["enemies"] else
             "Rebuild reserves" if plan["emergency"] or economy<40 else
             "Build support" if opposed and support<50 else
             "Raise troops" if military<50 else "Wait for an opening" if reasons else "Pursue goal")
    plan["readiness"] = dict(military=military,economy=economy,support=support,overall=overall,
        phase=phase,reasons=reasons,last_war=last,backers=[b["name"] for b in supporters])
    plan["opportunities"] = []
    if goal=="Lead the kingdom" and support<50 and not plan["emergency"] and not plan["flags"]["enemies"]:
        plan["objective"] = "Keep vassals loyal"
    if goal=="Become warden" and lord:
        if h.get("petition"):
            reasons.append("Await a royal ruling")
        elif h.get("allegiance",0)+effort.get("favor",0)<lord.get("allegiance",0)+20:
            reasons.append("Build a stronger case for appointment")
    if goal=="Lead the kingdom":
        adjustment,ready = revolt_review(plan,lord or {},h.get("allegiance",0))
        if not ready:
            reasons.append("Rebellion too risky for this ruler")
        if h.get("allegiance",0)>25+adjustment:
            reasons.append("Royal oath still holds")
    plan["personality"] = personality(t)
    plan["power"] = power[a]
    plan["war_threshold"] = round(62+(t["patience"]-t["aggression"])*.13+(50-t["courage"])*.12)
    if plan["turn"]-last < 6*WEEK and not plan["flags"]["enemies"]:
        plan["war_threshold"] += 18
        reasons.append("Recover from the previous war")
    if not previous or old.get("phase")!=phase or previous.get("project",{}).get("start")!=project["start"] or previous.get("leader")!=plan["leader"]:
        project["phase_since"] = plan["turn"]
    else:
        project["phase_since"] = previous.get("project",{}).get("phase_since",plan["turn"])


def evaluate_war(plan,b,base,authorized,towns,houses,enemies,allies,power,prior,turn,*,balance=None):
    t, project = plan["traits"],plan["project"]
    view = plan["views"].get(b,{})
    target = houses[b]
    old = prior.get(target["id"],{}).get("power",0)
    vulnerable = bool(enemies[b]) or any(p.get("siege") or p.get("hunger_weeks") for p in towns)
    from game.commerce import land_value
    factors = {
        "Needed local resources":max((land_value(plan,p) for p in towns),default=0),
        "Loss of supplier":-round(view.get("dependency",0)*.45),
        "Strength, grievance, spoils and cause":base,
        "Unsuccessful offensives":-plan.get("lessons",{}).get(b,{}).get("penalty",0),
        "Recent campaign":-round((26-(turn-plan["campaigns"][b])/WEEK)*1.6) if b in plan["campaigns"] else 0,
        "Revenge":18 if project["goal"]=="Avenge a grievance" and project.get("focus")==b else 0,
        "Exposed rival":round((100-t["honor"]+t["cunning"])/10) if vulnerable else 0,
        "Recent losses":12 if old and power[b]<.75*old else 0,
        "Disputed land":25 if project.get("place") and project.get("focus")==b else 0,
        "Political risk":-round((view.get("respect",0)+t["honor"])/16) if not authorized else 0,
        "A stronger rival":round(view.get("envy",0)/12),
        "Fortifications":-3*min(p.get("walls",0) for p in towns),
        "Short supply":-10 if plan["campaign_weeks"]<6 else 0,
        "Treasury below reserve":-14 if plan["assessment"]["treasury"]<plan["budget"]["reserve"] else 0,
        "Home defense":-15 if project["goal"] in ("Protect the heartland","Secure winter stores") else 0}
    rating = sum(factors.values())
    decision = ("Mobilize" if rating>=plan["war_threshold"] else "Prepare" if rating>=35
                else "Monitor" if rating>=0 else "Reject")
    plan["opportunities"].append(dict(target=b,turn=turn,score=rating,decision=decision,
                                       expected_power=[round(n) for n in balance] if balance else None,
                                       factors={k:v for k,v in factors.items() if v}))
    return rating


def revolt_review(plan, king, allegiance):
    if not plan or not plan.get("readiness") or plan.get("rank")!="Warden":
        return 0,True
    t = plan["traits"]
    view = plan["views"].get(king.get("name"),{})
    r = plan["readiness"]
    intent = (t["ambition"]-t["loyalty"]+view.get("resentment",0)-view.get("fear",0)/2)/8
    if plan["ambitions"][0]=="Lead the kingdom":
        intent += 10
    threshold = round(55+(t["patience"]-t["courage"])/6)
    ready = (not plan["emergency"] and not plan["flags"]["enemies"] and
             (allegiance<=5 or (r["support"]>=30 and r["overall"]>=threshold)))
    return round(min(20,max(-10,intent))),ready
