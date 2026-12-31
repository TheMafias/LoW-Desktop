"""Inducements for joining a war. Each house keeps command of its forces."""
from game.storage import db
from game import accords
from game.player import PLAYER_ID


def pending(pid):
    if db.promises.find_one({"pid":pid,"status":"pending"}):
        return True
    if db.envoys.find_one({"promise":pid}):
        return True
    return any(((h.get("summons") or {}).get("offer") or {}).get("promise")==pid
               for h in db.houses.find())


def marriage_pair(a,b,turn):
    from game.envoys import eligible
    if accords.bond(a,b):
        return []
    left,right = eligible(a,turn),eligible(b,turn)
    return [left[0],right[0]] if left and right else []


def prepare(a,b,c,form,turn):
    offer = dict(amount=int(form.get("amount") or 0), good=form.get("good") or "Gold",
                 promise=form.get("promise") or None, wedding=bool(form.get("wedding")))
    if offer["promise"] and pending(offer["promise"]):
        raise ValueError("That province is already promised or offered.")
    if offer["wedding"]:
        pair = marriage_pair(a,b,turn)
        if not pair:
            raise ValueError("Both houses need an eligible unmarried adult and no existing marriage pact.")
        offer["couple"] = [person["id"] for person in pair]
        offer["match"] = f"{pair[0]['name']} of {a} and {pair[1]['name']} of {b}"
    check(a,b,c,offer,turn)
    return offer


def check(a,b,c,offer,turn):
    from game.envoys import ship
    amount=offer.get("amount",0)
    if amount<0:
        raise ValueError("Payment cannot be negative.")
    if amount:
        ship(a,b,offer["good"],amount,turn,preview=True)
    if offer.get("wedding"):
        pair = marriage_pair(a,b,turn)
        if not pair or offer.get("couple") != [p["id"] for p in pair]:
            raise ValueError("The proposed marriage is no longer available.")
    pid = offer.get("promise")
    if pid:
        p = db.province_details.find_one({"id":pid,"house":c})
        if not p or p.get("is_sea") or p.get("occupation") or db.promises.find_one({"pid":pid,"status":"pending"}):
            raise ValueError("Choose an unpromised enemy settlement.")
        offer["land_name"] = p["name"]


def describe(offer):
    parts=[]
    if offer.get("amount"):
        parts.append(f"{offer['amount']} {offer['good']}" + (" weekly" if offer.get("weekly") else " on joining"))
    if offer.get("promise"):
        parts.append(offer.get("land_name",offer["promise"])+" if acquired")
    if offer.get("wedding"):
        parts.append("mutual marriage pact between "+offer["match"])
    return " Offered terms include "+", ".join(parts)+"." if parts else ""


def bonus(offer,plan,caller):
    traits=plan.get("traits",{})
    view=plan.get("views",{}).get(caller,{})
    good=offer.get("good","Gold")
    amount=offer.get("amount",0)
    need=plan.get("assessment",{}).get("needs",{}).get(good,0)
    value=amount/10 if good=="Gold" else amount/15+min(amount,need)/6
    if offer.get("weekly"):
        value*=2
    value=min(40,value*(.75+traits.get("greed",50)/200))
    if offer.get("promise"):
        value+=(10+traits.get("ambition",50)*.2)*(.5+view.get("trust",50)/100)
    if offer.get("wedding"):
        value+=max(4,15+view.get("opinion",0)*.12+traits.get("honor",50)*.08)
    return min(65,round(value,2))


def banner_margin(lord, guest, enemy, plan, royal, turn):
    """Positive means an unpaid summons already clears every loyalty check."""
    from game.loyalty import local
    # Rebellion fatigue is currently excluded from summons decisions.
    views = plan.get("views", {})
    loyalty = views.get(lord["name"], {}).get("loyalty",50)
    loyalty += (plan.get("traits",{}).get("honor",50)-50)//3
    bond = guest["allegiance"] if lord.get("royal") else local(guest)
    if royal and "Win royal favor" in plan.get("ambitions",[]):
        loyalty += 18
    if royal and guest.get("resist_king")==lord["id"] and guest.get("resist_until",0)>turn:
        bond -= 25
    margin = bond - (35+(50-loyalty)//5)
    if royal and enemy["id"]==guest.get("overlord_id"):
        margin = min(margin,bond+(lord.get("legitimacy",75)-75)//3-local(guest))
    if enemy.get("royal") and not lord.get("royal"):
        trust = views.get(enemy["name"],{}).get("trust",50)
        oath = bond+(loyalty-50)//3+(50-trust)//3+(50-guest["allegiance"])//2
        oath -= 20*bool(plan.get("emergency"))
        margin = min(margin,oath-30-enemy.get("legitimacy",75)//3)
    from game.war_aims import interest
    return margin+interest(guest["name"],lord["name"],enemy["name"],plan,bound=True)


def budget(lord, enemy, since):
    """A fixed allowance per caller and war. Unanswered offers reserve their cost."""
    key = f"{lord['id']}|{enemy['id']}|{since}"
    row = db.war_budgets.find_one({"_id":key})
    if not row:
        row = dict(_id=key,limit=max(0,lord.get("treasury",0)//5),spent=0)
        db.war_budgets.insert_one(row)
    pending = [(h.get("summons") or {}).get("offer") or {} for h in db.houses.snapshot()]
    pending.extend(db.envoys.snapshot())
    held = sum(o.get("price",0) for o in pending if o.get("budget_key")==key)
    reserved = sum(o.get("amount",0) for o in pending if o.get("sponsor")==lord["id"]
                   and o.get("good")=="Gold")
    cash = max(0,accords.house(lord["name"]).get("treasury",0)-reserved-150)
    return key,max(0,row["limit"]-row["spent"]-held),cash


def options(gap, plan, caller, ceiling, cash, strategic):
    """Try the least expensive credible package before conceding political assets."""
    if gap <= 0 or gap > 40:
        return []
    candidates = []
    needs = plan.get("assessment",{}).get("needs",{})
    for good in ["Gold"]+[g for g in needs if g!="Gold" and needs[g]>0]:
        # Budget units: one gold or one unit of surplus supplies.
        maximum = min(ceiling,cash,400) if good=="Gold" else min(ceiling,100,int(needs[good]))
        if not maximum:
            continue
        low,high = 1,maximum
        while low<high:
            mid=(low+high)//2
            if bonus(dict(amount=mid,good=good),plan,caller)>=gap:
                high=mid
            else:
                low=mid+1
        form=dict(good=good,amount=low)
        if bonus(form,plan,caller)>=gap:
            candidates.append((low,form))
    if strategic and gap>=12:
        for price,form in [(160,dict(wedding=True)),(220,dict(promise=True))]:
            if price<=ceiling and bonus(form,plan,caller)>=gap:
                candidates.append((price,form))
    return sorted(candidates,key=lambda pair:pair[0])


def sponsorship(lord,guest,enemy,turn,plan,realm,war,gap):
    """Only the coalition leader can underwrite an ally's one-time gold offer."""
    from game import conflicts
    from game.diplomacy import treaty
    from game.war_needs import assessment
    from game.war_recruitment import pressure
    a,b,c=lord["name"],guest["name"],enemy["name"]
    own,foes=conflicts.sides(a,c,war)
    if a==own[0] or c!=foes[0]:
        return {}
    leader=realm.by_name[own[0]]
    primary=treaty(own[0],c)
    needs=assessment(realm,primary)
    value=needs.scores.get(b,0)
    if value<=0:
        return {}
    key,remaining,cash=budget(leader,enemy,primary["since"])
    ceiling=min(remaining,round(value*(12+18*pressure(needs,own,foes))))
    for price,form in options(gap,plan,a,ceiling,cash,False):
        if form.get("good")=="Gold":
            return dict(form,budget_key=key,price=price,sponsor=leader["id"],funded_by=own[0])
    return {}


def payer(a,c,offer):
    from game import conflicts
    from game.diplomacy import treaty
    name=offer.get("funded_by")
    if not name:
        return a
    war=treaty(a,c)
    own,foes=conflicts.sides(a,c,war)
    leader=accords.house(name)
    primary=treaty(name,c)
    if (not leader or (leader.get("owner_id")==PLAYER_ID and not offer.get("approved")) or name!=own[0] or a not in own
            or c!=foes[0] or primary.get("relation")!="war" or offer.get("good")!="Gold"
            or offer.get("weekly") or offer.get("price")!=offer.get("amount")
            or offer.get("sponsor")!=leader["id"]
            or offer.get("budget_key")!=f"{leader['id']}|{accords.house(c)['id']}|{primary['since']}"
            or not db.war_budgets.find_one({"_id":offer["budget_key"]})):
        raise ValueError("The war leader can no longer fund this invitation.")
    return name


def choose(lord,guest,enemy,turn,plan,*,realm=None,envoy=False,urgency=0,margin=None):
    from game.diplomacy import treaty, royal_defense
    from game.war_needs import assessment
    from game import envoys
    a,b,c=lord["name"],guest["name"],enemy["name"]
    if lord.get("owner_id")==PLAYER_ID:
        return {}
    war=treaty(a,c)
    if war.get("relation")!="war":
        return {}
    key,remaining,cash=budget(lord,enemy,war["since"])
    if envoy:
        if margin is None:
            margin=envoys.evaluate(dict(actor=a,recipient=b,third=c,kind="assist",amount=0))
    else:
        if db.house_relations.find_one({"house":b,"relation":"war"}):
            return {}
        margin=banner_margin(lord,guest,enemy,plan,royal_defense(lord,war),turn)
    if margin>=0 or margin < -40:
        return {}
    if realm is None:
        from game.fealty import Realm
        realm=Realm(turn)
    value=assessment(realm,war).scores.get(b,0)
    if value<=0:
        return {}
    ceiling=min(remaining,round(value*(10+20*urgency)))
    for price,form in options(-margin,plan,a,ceiling,cash,value>=25-18*urgency):
        if form.get("promise"):
            town=next((p for p in realm.towns if p.get("house")==c and not p.get("occupation")
                       and p["id"]!=enemy.get("capital_province_id") and not pending(p["id"])),None)
            if not town:
                continue
            form["promise"]=town["id"]
        if form.get("good","Gold")!="Gold":
            good=form["good"]
            reports=realm.plans.get(lord["id"],{}).get("assessment",{}).get("towns",{})
            if not any((p.get("stockpiles") or {}).get(good,0) >= form["amount"] +
                       reports.get(p["id"],{}).get("targets",{}).get(good,0)
                       for p in realm.towns if p.get("house")==a):
                continue
        try:
            offer=prepare(a,b,c,form,turn)
        except ValueError:
            continue
        offer.update(budget_key=key,price=price,sponsor=lord["id"])
        return offer
    return sponsorship(lord,guest,enemy,turn,plan,realm,war,-margin) if envoy else {}


def honor(a,b,c,offer,turn):
    from game.envoys import ship, marriage
    source=payer(a,c,offer)
    check(source,b,c,offer,turn)
    account = db.war_budgets.find_one({"_id":offer["budget_key"]}) if offer.get("budget_key") else None
    if account and account["spent"]+offer["price"]>account["limit"]:
        raise ValueError("The war negotiation budget is exhausted.")
    if offer.get("amount"):
        ship(source,b,offer["good"],offer["amount"],turn)
    if offer.get("wedding"):
        marriage(a,b,"mutual",turn)
    if offer.get("promise"):
        db.promises.insert_one(dict(actor=a,recipient=b,enemy=c,pid=offer["promise"],status="pending"))
    if account:
        db.war_budgets.update_one({"_id":account["_id"]},{"spent":account["spent"]+offer["price"]})
