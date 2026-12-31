"""Treaties live in the campaign, on the same records as movement permissions."""
from game import conflicts
from game.calendar import day_label
from game.storage import db
from game.strategy import remember
from game.warfare import release_pair, settle
from game.rules import clamp
from game.world import _set_relation, get_house_relation


PROFILES = {"ash": "Expansionist", "dusk": "Expansionist", "gale": "Defensive", "rowan": "Pragmatic", "arden": "Defensive", "vey": "Expansionist"}


def profile(house):
    return house.get("outlook") or PROFILES.get(house.get("id"), "Pragmatic")


def treaty(a, b):
    return db.house_relations.find_one({"house": a, "target_house": b}) or {}


def royal_defense(caller, war):
    return bool(caller.get("royal") and war and not war.get("secondary") and war.get("reason")!="holdout" and war.get("relation") == "war"
                and war["house"] == caller["name"] and war.get("aggressor") == war["target_house"])


def change(a, b, state, turn, **fields):
    with db.transaction():
        before = treaty(a,b)
        prior = before.get("relation")
        if state == "war" and prior != "war" and not fields.get("secondary"):
            attacker = fields.get("aggressor") or a
            from game.accords import backlash,break_ties
            victim=b if attacker==a else a
            backlash(attacker,victim,fields.get("reason","land"),turn,fields.get("authority"))
            break_ties(attacker,victim,turn)
        elif state == "ally" and prior != "ally":
            for x,y in ((a,b),(b,a)):
                remember(x,y,"Swore alliance",15,turn,156)
        elif state=="neutral" and prior=="ally_proposed" and before.get("offered_by"):
            sender = before["offered_by"]
            remember(sender,b if sender==a else a,"Alliance declined",-5,turn,26)
        elif state=="neutral" and prior=="ally":
            remember(b,a,"Broke alliance",-50,turn,520,True,public=True)
        if state != "war" and get_house_relation(a,b) == "war":
            release_pair(a,b,turn)
            # Peace can precede this week's resource step. Lift the blockade now.
            from game.military import armies, halt
            from helpers.units_helper import load_all_units
            moving = [m for m in db.unit_movements.find({"status":"moving"})
                      if m.get("besieging") and {m.get("owner_house"),m.get("target_house")}=={a,b}]
            for army in armies(moving,load_all_units()):
                halt(army,"Peace agreed")
        if state == "war":
            fields["starting_land"] = {p["id"]:p["house"] for p in db.province_details.snapshot()
                                       if p.get("house") in (a,b) and not p.get("is_sea")}
        if prior=="war" and state!="war":
            from game.siege import restore
            from game.accords import resolve
            for x,y in ((a,b),(b,a)):
                resolve(x,y,"Defiance",turn)
                for p in db.province_details.find({"house":x}):
                    if (p.get("occupation") or {}).get("original")==y:
                        restore(p,y)
        _set_relation(a, b, state)
        for first, second in ((a, b), (b, a)):
            db.house_relations.update_one({"house": first, "target_house": second}, {
                "aim":None, "failed_operations":0, "blocked_goal":None, "rally_after":0, "campaign_goal":None, "banner_called":False, "since": turn, "conflict":None, "secondary":False, "vote":None, "authority":None, "claimed":[], "offered_by": None, "peace_by": None, "terms": None,
                "edict": None, "royal_call": None, "reason": None, "aggressor": None, "retry": 0, **fields})


def peace(a, b, turn, *, winner=None, terms="No demands", forced=False):
    with db.transaction():
        pact = treaty(a,b)
        if pact.get("secondary"):
            side,foes=conflicts.sides(a,b,pact)
            member=a if a!=side[0] else b
            friends=side if member==a else foes
            war=conflicts.group(pact)
            if not war or member==friends[0]:
                raise ValueError("Invalid separate peace.")
            if member not in war.get("excused",[]):
                from game.accords import bond
                for friend in friends:
                    bound=bond(member,friend).get("pact") in ("mutual","offensive","defensive") or db.service.find_one({"actor":friend,"recipient":member})
                    remember(friend,member,"Separate peace",-35 if bound else -10,turn,156,public=True)
            conflicts.remove_landless(pact,member,turn)
            return member+" negotiated a separate peace."
        from game.contests import conclude
        conclude(a,b,pact,winner,turn)
        war = conflicts.group(pact)
        messages = [f"{a} and {b} made peace."]
        if war:
            from game.loyalty import reward_victory
            reward_victory(war, winner, turn)
            messages.extend(conflicts.disband(war,turn,terms,forced))
        else:
            change(a,b,"neutral",turn)
        if pact.get("reason") in ("revolt","crown","succession") and (not forced or winner):
            from game.justice import failure
            rebel = pact.get("aggressor")
            king = b if rebel==a else a
            if rebel in (a,b) and winner!=rebel and db.houses.find_one({"name":king,"royal":True}):
                rebels = next((s for s in war["sides"] if rebel in s),[rebel]) if war else [rebel]
                messages.append(failure(rebel,king,turn,rebels,winner==king))
        return " ".join(messages)


REASONS = {"retaliation":"Retaliation","legitimate":"Legitimate territorial claim","holdout":"Rejected treaty","banners":"Answer the banners",
           "succession":"Disputed royal succession", "defiance": "Enforcement of authority", "writ": "Royal authorization",
           "land": "Conquest", "claim": "Fabricated territorial claim", "crown": "Claim the throne",
           "defense": "Defense", "revolt": "Rebellion"}


def grounds(target):
    return "crown" if target.get("royal") else "claim"


def war_options(player, target):
    options = {"land": REASONS["land"]}
    cause = grounds(target)
    if player.get("claims", {}).get(target["id"]) == cause:
        options[cause] = REASONS[cause]
    from game.accords import causes,claims
    a,b=player["name"],target["name"]
    if cause=="claim" and not claims(a,b,"claim"):
        options.pop("claim",None)
    if claims(a,b,"legitimate"):
        options["legitimate"]=REASONS["legitimate"]
    if player.get("overlord_id")==target["id"]:
        options["revolt"]=REASONS["revolt"]
    for kind in causes(a,b,db.campaign.find_one()["turn"]):
        options[kind]=REASONS[kind]
    if target["id"] in player.get("defiance",{}):
        options["defiance"]=REASONS["defiance"]
    if target["id"] in player.get("writs", {}) and not target.get("royal"):
        options["writ"] = REASONS["writ"]
    return options


def allegiance(house, amount, reason="Royal policy", turn=None):
    from game.loyalty import adjust
    if turn is None:
        turn = db.campaign.find_one()["turn"]
    return adjust(house, amount, reason, turn)


def declare_war(attacker, defender, turn, cause, *, aim=None):
    a, b = attacker["name"], defender["name"]
    if defender.get("royal") or attacker.get("royal"):
        subject = attacker if defender.get("royal") else defender
        db.houses.update_one({"id": subject["id"]}, {"revolt_due": None})
    from game.accords import claims
    claimed=claims(a,b,cause)
    permission=db.authorizations.find_one({"actor":a,"target":b,"cause":"land" if cause=="writ" else cause})
    if permission and permission.get("claimed") and set(claimed)-set(permission["claimed"]):
        permission=None
    authority=permission["issuer"] if permission else None
    if permission:
        db.authorizations.delete_one({"_id":permission["_id"]})
    if cause in ("claim","crown"):
        remaining=attacker.get("claims",{}).copy()
        remaining.pop(defender["id"],None)
        db.houses.update_one({"id":attacker["id"]},{"claims":remaining})
    if cause=="defiance":
        records=attacker.get("defiance",{}).copy()
        records.pop(defender["id"],None)
        db.houses.update_one({"id":attacker["id"]},{"defiance":records})
    # A writ covers only the next war between the two houses.
    for side, other in ((attacker, defender), (defender, attacker)):
        if other["id"] in side.get("writs", {}):
            writs = side["writs"].copy()
            del writs[other["id"]]
            db.houses.update_one({"id": side["id"]}, {"writs": writs})
    from game.war_aims import objective
    aim=aim or objective(a,b,cause)
    edict = dict(backed=a) if cause == "writ" else None
    change(a, b, "war", turn, aggressor=a, reason=cause, edict=edict, claimed=claimed, authority=authority, aim=aim)
    return f"War declared on House {b} · {REASONS[cause]}."


def player_action(player, target, action, reason="land", objective_id=None):

    turn = db.campaign.find_one({"_id": "info"})["turn"]
    a, b = player["name"], target["name"]
    state = get_house_relation(a, b)
    pact = treaty(a, b)
    if a == b:
        return "This relationship cannot be changed here."
    if state=="war" and pact.get("vote"):
        return "Only war leaders negotiate the shared treaty."
    if action == "war":
        if conflicts.comrades(a,b):
            return "You are fighting on the same side."
        if state=="war":
            return "Already at war."
        if reason not in war_options(player,target):
            return "Choose an available war reason. Prepare claims through Intrigue."
        if not all(db.province_details.find_one({"house": n, "is_sea": {"$ne": True}}) for n in (a, b)):
            return "Both houses must hold land."
        from game import ultimatums, war_aims
        if ultimatums.protected(a,b,turn):
            return "A negotiated truce is still in force."
        try:
            if ultimatums.pending(a,b):
                return "Wait for the diplomatic response before declaring war."
            last=db.demand_history.read(_id=ultimatums.key(a,b)) or {}
            prior=last.get("aim",{})
            if (not objective_id and last.get("retry",0)>turn and prior.get("actor")==a
                    and prior.get("cause")==reason and ultimatums.valid(prior)):
                aim=prior
            else:
                aim=war_aims.objective(a,b,reason,objective_id or None)
        except ValueError as error:
            return str(error)
        return declare_war(player,target,turn,reason,aim=aim)
    if action == "peace" and state == "war":
        if pact.get("peace_by") == b:
            if pact.get("terms"):
                try:
                    return settle(a,b,pact["terms"],turn) if pact["terms"].get("counter") else settle(b,a,pact["terms"],turn)
                except ValueError:
                    db.house_relations.update_one({"house":a,"target_house":b},{"terms":None,"peace_by":None})
                    return "That offer has expired. Review the current front."
            return peace(a, b, turn)
        if pact.get("peace_by") == a:
            return "A proposal is already pending."
        if pact.get("retry", 0) > turn:
            return "Talks can resume on " + day_label(pact["retry"]) + "."
        db.house_relations.update_one({"house": a, "target_house": b}, {"peace_by": a, "terms": None})
        return f"Peace proposal sent to {b}. Expect an answer next week."
    if action == "alliance":
        return "Defensive alliances are unavailable."
    if action == "break" and state == "ally":
        change(a, b, "neutral", turn)
        return f"Military access and friendly trade with {b} ended."
    if action == "break" and state == "war" and pact.get("peace_by"):
        db.house_relations.update_one({"house": a, "target_house": b}, {"peace_by": None, "terms": None, "retry": turn + 7})
        return f"Peace talks with {b} ended."
    return "Relations have changed. Review the current treaty."

