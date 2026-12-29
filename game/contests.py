"""Challenges to titles and the consequences of campaigning."""
from game.calendar import WEEK
from game.player import PLAYER_ID
from game.storage import db
from game.strategy import remember
from game.treasury import post_gold

QUARTER = 13*WEEK
YEAR = 52*WEEK
PRICE = 75


def conclude(a,b,pact,winner,turn):
    """Record the initiating house's outcome once, before peace removes the front."""
    attacker = pact.get("aggressor")
    if attacker not in (a,b) or pact.get("reason") not in ("writ","land","claim","defiance"):
        return
    from game.warfare import front
    defender = b if attacker==a else a
    house = db.houses.find_one({"name":attacker})
    if not house or not db.houses.find_one({"name":defender}):
        return
    view = front(attacker,defender,pact,turn)
    success = winner==attacker or (not winner and view["land"]>0)
    record = dict(target=defender,turn=turn,success=success,losses=view["losses"],
                  battles=view["wins"],land=view["land"],ruler=house.get("ruler_id"))
    past = [r for r in house.get("campaign_results",[]) if turn-r["turn"]<2*YEAR]
    db.houses.update_one({"id":house["id"]},{"campaign_results":[record]+past[:23]})


def lessons(h,traits,turn):
    """Recent failed offensives matter most. A successful settlement ends a streak."""
    results, closed = {}, set()
    for battle in h.get("campaign_results",[]):
        b = battle["target"]
        if b in closed or turn-battle["turn"]>=2*YEAR:
            continue
        if battle["success"]:
            closed.add(b)
            continue
        entry = results.setdefault(b,dict(failures=0,losses=0,latest=battle["turn"]))
        entry["failures"] += 1
        entry["losses"] += battle["losses"]
    for entry in results.values():
        age = (turn-entry["latest"])/WEEK
        severity = 10*entry["failures"]+min(20,2*entry["losses"])
        resolve = 1.35 + traits["patience"]*.004 - traits["vengefulness"]*.011
        entry["penalty"] = round(min(65,severity*resolve)*max(0,1-age/104))
        entry["recover"] = (entry["failures"]>=2 and age<13+traits["patience"]//8
                            and traits["vengefulness"]<85)
    return results


def challenge(h, lord, turn):
    data = h.get("challenge") or {}
    if (not lord or data.get("liege")!=lord["id"] or data.get("ruler")!=h.get("ruler_id")
            or data.get("expires",0)<=turn):
        return {}
    return data


def merit(realm,h):
    lord = realm.houses.get(h.get("overlord_id"))
    if not lord or h.get("rank")!="Minor lord" or lord["rank"]!="Warden":
        return {}
    data = challenge(h,lord,realm.turn)
    # Count victories over outsiders and successful defenses, never attacks on regional peers.
    wins = 0
    for battle in realm.battles:
        if battle.get("rebellion") or battle.get("turn",0)<=realm.turn-YEAR:
            continue
        attacker,defender = battle.get("attacker"),battle.get("defender")
        if defender==h["name"] and not battle.get("won"):
            wins += 1
        elif attacker==h["name"] and battle.get("won") and realm.by_name.get(defender,{}).get("region")!=h["region"]:
            wins += 1
    supporters = [v for v in realm.vassals(lord) if v["id"] in data.get("support",[])
                  and (h["name"],v["name"]) not in realm.wars]
    factors = {"Crown allegiance":h["allegiance"]-lord["allegiance"],
               "Royal favor":data.get("favor",0),"Regional backing":min(12,len(supporters)*6),
               "Military service":min(12,wins*4),"Intrigue":data.get("evidence",0)}
    # Score political support against the practical cost of replacing the incumbent.
    if not hasattr(realm,"office_strength"):
        from game import conflicts
        realm.office_strength = conflicts.power_map()
    def comparison(candidate, incumbent, weight):
        if candidate < incumbent*.8:
            return -weight
        if incumbent < candidate*.8:
            return weight
        return 0
    def distress(noble):
        plan = realm.plans.get(noble["id"],{})
        budget = plan.get("budget",{})
        return (8*bool(plan.get("emergency")) + 6*bool(budget.get("arrears"))
                + 4*(noble.get("treasury",0)<budget.get("reserve",0)))
    # Allegiance alone cannot unseat a functioning, better equipped incumbent.
    gap = factors["Crown allegiance"]
    if abs(gap)>12:
        factors["Crown allegiance"] = (1 if gap>0 else -1)*(12+(abs(gap)-12)//2)
    stable = (lord.get("allegiance",0)>=50 and not distress(lord)
              and realm.land[lord["name"]] and realm.office_strength[lord["name"]]>0)
    factors.update({
        "Stable administration":-6 if stable else 0,
        "Military strength":comparison(realm.office_strength[h["name"]],realm.office_strength[lord["name"]],14),
        "Territory":comparison(realm.land[h["name"]],realm.land[lord["name"]],9),
        "Economic stability":distress(lord)-distress(h)})
    return dict(score=sum(factors.values()),factors=factors,backers=[v["name"] for v in supporters])


def campaign(realm,h,action,contacts):
    from game.fealty import update, require, legitimacy
    from game.loyalty import adjust
    turn,king = realm.turn,realm.king
    lord = realm.houses.get(h.get("overlord_id"))
    minor = h["rank"]=="Minor lord"
    require(lord and ((minor and lord["rank"]=="Warden") or
            (h["rank"]=="Warden" and lord==king)), "No title to contest.")
    require(action in ("canvass","expose","favor") and (minor or action!="favor"),"Invalid campaign.")
    require(not any(a==h["name"] for a,b in realm.wars),"Finish your war first.")
    current = challenge(h,lord,turn)
    require(h.get("campaign_until",0)<=turn,"Wait until next quarter.")
    require(h.get("treasury",0)>=PRICE,"Court campaigning requires 75 gold.")
    data = dict(current,liege=lord["id"],ruler=h.get("ruler_id"),expires=turn+YEAR)
    family = db.dynasties.find_one({"_id":h["id"]}) or {}
    ruler = family.get("people",{}).get(h.get("ruler_id"),{})
    cunning = ruler.get("traits",{}).get("cunning",50)
    skill = ruler.get("skills",{}).get("intrigue",5)
    contact = None
    if action=="favor":
        require(data.get("favor",0)<12,"You already have maximum court favor.")
        data["favor"] = min(12,data.get("favor",0)+6)
        remember(king["name"],h["name"],"Service to the Crown",6,turn,52)
        message = f"{h['name']} earned royal favor by serving at court."
    elif action=="canvass":
        peers = [v for v in realm.vassals(lord) if v!=h and v["name"] in contacts and
                 v.get("owner_id")!=PLAYER_ID and v["id"] not in data.get("support",[])
                 and (h["name"],v["name"]) not in realm.wars and (v["name"],lord["name"]) not in realm.wars]
        require(peers,"No eligible local peers remain.")
        field = "warden_allegiance" if minor else "allegiance"
        contact = min(peers,key=lambda v:(v.get(field,50),v["id"]))
        opinion = realm.plans.get(contact["id"],{}).get("views",{}).get(h["name"],{}).get("trust",50)
        willing = contact.get(field,50) <= 45 + opinion//4 + cunning//5 + (0 if minor else 10)
        remember(contact["name"],h["name"],"Court overtures",10,turn,52)
        if willing:
            data["support"] = data.get("support",[])+[contact["id"]]
            adjust(contact,-6,"Political agitation",turn,regional=minor,cooldown=13)
            if not minor:
                update(contact,resist_until=turn+26*WEEK,resist_king=king["id"])
            message = f"{h['name']} persuaded {contact['name']} to question {lord['name']}’s authority."
        else:
            message = f"{contact['name']} declined overtures from {h['name']}."
    else:
        require(not minor or data.get("evidence",0)<12,"Already presented a full case.")
        # A fixed roll per ruler and quarter prevents reloading to reroll a scheme.
        from random import Random
        draw = Random(f"{family.get('seed')}:{h['id']}:{h.get('ruler_id')}:{turn//QUARTER}").randrange(100)
        chance = min(90,30+cunning//3+3*skill+5*len(data.get("support",[])))
        if draw<chance:
            if minor:
                data["evidence"] = min(12,data.get("evidence",0)+6)
                adjust(lord,-4,"Scandal at court",turn,cooldown=13)
                remember(king["name"],lord["name"],"Regional scandal",-8,turn,52)
            else:
                legitimacy(king,-6)
                for v in realm.vassals(king):
                    if v["id"] in data.get("support",[]):
                        adjust(v,-4,"Royal scandal",turn,cooldown=13)
            message = f"{h['name']} undermined {lord['name']} at court."
        else:
            adjust(h,-6,"Exposed intrigue",turn,regional=minor,cooldown=13)
            remember(lord["name"],h["name"],"Plotted against our title",-18,turn,104,public=True)
            data["favor"] = max(0,data.get("favor",0)-6)
            message = f"{lord['name']} exposed {h['name']}’s intrigue."
    if not minor:
        adjust(h,-7,"Campaign for the throne",turn,cooldown=13)
    post_gold(h,-PRICE,"Court campaign",turn)
    update(h,challenge=data,campaign_until=turn+QUARTER)
    return message


def mobilize(realm,h,plan,contacts):
    if (plan.get("emergency") or plan.get("ruler")!=h.get("ruler_id") or plan.get("rank")!=h["rank"]
            or h.get("petition") or h.get("revolt_due") or h.get("campaign_until",0)>realm.turn
            or h.get("treasury",0)<PRICE+plan.get("budget",{}).get("reserve",100)
            or any(a==h["name"] for a,b in realm.wars)):
        return None
    goal = plan.get("ambitions",[""])[0]
    lord = realm.houses.get(h.get("overlord_id"))
    data = challenge(h,lord,realm.turn)
    if goal=="Become warden" and h["rank"]=="Minor lord":
        if not lord or lord["rank"]!="Warden" or merit(realm,h)["score"]>=20:
            return None
        actions = ["canvass","favor","expose"]
        if data.get("support"):
            actions = ["favor","canvass","expose"] if plan["traits"]["honor"]>=60 else ["expose","favor","canvass"]
    elif goal=="Lead the kingdom" and h["rank"]=="Warden":
        if plan.get("readiness",{}).get("support",0)<30:
            return None
        actions = ["expose","canvass"] if data.get("support") else ["canvass","expose"]
    else:
        return None
    for action in actions:
        try:
            return campaign(realm,h,action,contacts)
        except ValueError:
            continue
