"""A war has two leaders. Bilateral records still govern movement and combat."""
from collections import Counter, defaultdict
from game.player import PLAYER_ID
from game.storage import db


def group(pact):
    key = pact.get("conflict")
    return db.war_sides.find_one({"_id":key}) if key else None


def sides(a, b, pact):
    key = pact.get("conflict")
    war = db.war_sides.read(_id=key) if key else None
    if not war:
        return [a], [b]
    left, right = map(list,war["sides"])
    return (left, right) if a in left else (right, left)


def participants(name):
    from game.storage import tick_cache
    memo = tick_cache("coalition membership", "war_sides")
    if "members" not in memo:
        members = defaultdict(list)
        for war in db.war_sides.snapshot():
            for side in war["sides"]:
                for member in side:
                    members[member].append(side)
        memo["members"] = members
    for side in memo["members"].get(name, ()):
        yield list(side)


def comrades(a, b):
    return a != b and any(b in side for side in participants(a))


def forces(provinces=None, moving=None):
    troops = defaultdict(Counter)
    if provinces is None:
        provinces = db.province_details.snapshot()
    if moving is None:
        moving = db.unit_movements.indexed(status="moving")
    for p in provinces:
        troops[p.get("house")].update(p.get("units") or {})
        for g in p.get("foreign_units", []):
            troops[g["owner_house"]][g["unit_id"]] += g["count"]
    for m in moving:
        troops[m["owner_house"]][m["unit_id"]] += m["count"]
    return troops


def power_map():
    from game.combat import strength
    from helpers.units_helper import load_all_units
    units = load_all_units()
    return Counter({h:strength(force, {}, units) for h,force in forces().items()})


def total(side, power):
    return sum(power.get(h, 0) for h in side)


def recruiting_front(pact):
    """Only one recruitment front per participant, against the opposing leader."""
    if pact.get("relation")!="war" or pact.get("reason")=="holdout":
        return False
    if not pact.get("secondary"):
        return True
    war = db.war_sides.read(_id=pact["conflict"]) if pact.get("conflict") else None
    if not war or war.get("reason")=="holdout":
        return False
    return any(pact["house"] in side and pact["target_house"]==war["sides"][1-i][0]
               for i,side in enumerate(war["sides"]))


def invitation_key(pact):
    own, foes = sides(pact["house"],pact["target_house"],pact)
    return {"house":own[0],"target_house":foes[0]}


def can_invite(name, caller, enemy, turn):
    from game.diplomacy import treaty
    if not can_support(name,caller,enemy,turn):
        return False
    # Both channels share one invitation per house per coalition for this war.
    leader = db.house_relations.read(**invitation_key(treaty(caller,enemy)))
    if not leader or leader.get("invited",{}).get(name)==leader["since"]:
        return False
    guest = db.houses.read(name=name) or {}
    return not guest.get("summons") and not db.envoys.read(actor=name,kind="intervention") and not any(r["kind"] in ("assist","call")
        for r in db.envoys.indexed(recipient=name))


def invited(name, caller, enemy):
    from game.diplomacy import treaty
    key = invitation_key(treaty(caller,enemy))
    leader = db.house_relations.find_one(key)
    db.house_relations.update_one(key,{"invited":dict(leader.get("invited",{}),**{name:leader["since"]})})


def can_support(name, caller, enemy, turn):
    from game.diplomacy import treaty
    pact = db.house_relations.read(house=caller,target_house=enemy) or {}
    if not recruiting_front(pact) or name in (group(pact) or {}).get("withdrawn",[]):
        return False
    own, foes = sides(caller, enemy, pact)
    if name in own or name in foes:
        return False
    if any((db.house_relations.read(house=name,target_house=h) or {}).get("relation")=="war" for h in own):
        return False
    from game.ultimatums import protected
    for h in foes:
        if protected(name,h,turn):
            return False
        other = db.house_relations.read(house=name,target_house=h) or {}
        if other.get("relation")=="war" or comrades(name,h):
            return False
    return True


def join(name, caller, enemy, turn, reason="banners"):
    from game.diplomacy import change, treaty
    if not can_support(name, caller, enemy, turn):
        raise ValueError("An existing war conflicts with this call.")
    pact = treaty(caller,enemy)
    war = group(pact)
    if not war:
        first = pact.get("aggressor") or caller
        second = enemy if first==caller else caller
        war = dict(sides=[[first],[second]], since=pact["since"], reason=pact.get("reason"),
                   starting_land=dict(pact.get("starting_land",{})), joined={first:pact["since"], second:pact["since"]})
        war["_id"] = db.war_sides.insert_one(war)
        for a,b in ((first,second),(second,first)):
            db.house_relations.update_one({"house":a,"target_house":b},{"conflict":war["_id"]})
    index = 0 if caller in war["sides"][0] else 1
    from game.accords import backlash,break_ties
    from game.strategy import remember
    backlash(name,war["sides"][1-index][0],war["reason"] if not index else "defense",turn,pact.get("authority") if not index else None,beneficiaries=war["sides"][index])
    if index and reason=="volunteer":
        remember(caller,name,"Defended our lands",20,turn,104)
    war["sides"][index].append(name)
    war["joined"][name] = turn
    for p in db.province_details.find({"house":name}):
        if not p.get("is_sea"):
            war["starting_land"].setdefault(p["id"],name)
    db.war_sides.update_one({"_id":war["_id"]},war)
    for foe in war["sides"][1-index]:
        break_ties(name,foe,turn)
        change(name,foe,"war",turn,aggressor=name,reason=reason,conflict=war["_id"],secondary=True)
    return f"House {name} joined {war['sides'][index][0]} against {war['sides'][1-index][0]}."


def refusal_cost(name, friends, turn):
    from game.strategy import remember
    for friend in friends:
        remember(friend,name,"Rejected our peace treaty",-25,turn,104,True,public=True)
    return f"{name} fights on alone. {', '.join(friends)} will remember the refusal (−25 opinion)."


def wants_to_fight(name, leader, foe, power):
    from game.warfare import house, occupied
    h = house(name)
    plan = db.strategies.find_one({"_id":h["id"]}) or {}
    views = plan.get("views",{})
    if plan.get("emergency") or not power[name]:
        return False
    zeal = plan.get("traits",{}).get("aggression",50)
    zeal += views.get(foe,{}).get("resentment",0)
    zeal += 35 if occupied(name,foe) else 0
    zeal += 20 if power[name] > power[foe] else -25
    zeal -= views.get(leader,{}).get("trust",50)//2
    return zeal >= 90


def vote(name, key, refuse, turn):
    from game.diplomacy import peace, treaty
    row = db.treaty_votes.find_one({"_id":key,"house":name})
    if not row:
        raise ValueError("This treaty is no longer pending.")
    db.treaty_votes.delete_one({"_id":key})
    pact = treaty(name,row["enemy"])
    if pact.get("relation")!="war" or pact.get("vote")!=key:
        return "This war has already ended."
    db.house_relations.update_many({"vote":key},{"vote":None})
    if refuse:
        return refusal_cost(name,row["friends"],turn)
    return peace(name,row["enemy"],turn)


def disband(war, turn, terms, forced=False):
    """Return each signatory to peace. A dissenter keeps one independent front."""
    from game.diplomacy import change
    from game.warfare import house
    left,right = war["sides"]
    continuing = {}
    messages = []
    power = power_map()
    for own,foes in ((left,right),(right,left)):
        refusals = []
        pending = []
        for member in own[1:]:
            if forced or not db.province_details.find_one({"house":member,"is_sea":{"$ne":True}}):
                continue
            if house(member).get("owner_id")==PLAYER_ID:
                pending.append(member)
            elif wants_to_fight(member,own[0],foes[0],power):
                refusals.append(member)
        signers = [h for h in own if h not in refusals+pending]
        for member in refusals+pending:
            key = None
            if member in pending:
                key = db.treaty_votes.insert_one(dict(house=member,leader=own[0],enemy=foes[0],
                                                       friends=signers,terms=terms))
            else:
                messages.append(refusal_cost(member,signers,turn))
            continuing[frozenset((member,foes[0]))] = (member,key)
    for row in db.house_relations.find({"conflict":war["_id"]}):
        a,b = row["house"],row["target_house"]
        if a > b:
            continue
        keep = continuing.get(frozenset((a,b)))
        if keep:
            member,key = keep
            for x,y in ((a,b),(b,a)):
                db.house_relations.update_one({"house":x,"target_house":y},
                    dict(aim=None,conflict=None,secondary=False,reason="holdout",aggressor=member,vote=key,
                         since=turn,peace_by=None,terms=None,edict=None,royal_call=None,retry=0))
        else:
            change(a,b,"neutral",turn)
    db.war_sides.delete_one({"_id":war["_id"]})
    return messages


def remove_landless(pact, name, turn):
    from game.diplomacy import change
    war = group(pact)
    if not war or any(side[0]==name for side in war["sides"]):
        return
    for side in war["sides"]:
        if name in side:
            side.remove(name)
    for row in db.house_relations.find({"house":name,"conflict":war["_id"]}):
        change(name,row["target_house"],"neutral",turn)
    db.war_sides.update_one({"_id":war["_id"]},{"sides":war["sides"]})
