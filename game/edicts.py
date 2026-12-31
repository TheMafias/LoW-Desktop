"""Royal intervention in disputes between landed nobles of the same Crown."""
from game.diplomacy import allegiance, declare_war, peace, profile, royal_defense, treaty
from game.player import PLAYER_ID
from game.loyalty import adjust, refusal_cost
from game.storage import db
from game.contacts import circles
from game.strategy import remember
from game.world import get_house_relation


def subjects(king):
    land = {p.get("house") for p in db.province_details.snapshot() if not p.get("is_sea")}
    return {h["name"]: h for h in db.houses.find({"royal":{"$ne": True}})
            if "allegiance" in h and h["name"] in land}


def disputes(nobles):
    for pact in db.house_relations.find({"relation": "war"}):
        a, b = pact["house"], pact["target_house"]
        if a < b and a in nobles and b in nobles and not pact.get("secondary") and not pact.get("vote"):
            yield pact


def lean(h, side):
    if h["name"] == side:
        return 2
    return {"ally": 1, "war": -1}.get(get_house_relation(h["name"], side), 0)


def reactions(nobles, a, b, backed=None, pact=None, contacts=None):
    """Resolve divided loyalties before policy preferences. An uninvolved peer may abstain."""
    if contacts is None:
        contacts = circles()
    changes = {}
    for name, h in nobles.items():
        if name not in (a, b) and not contacts[name].intersection((a, b)):
            continue
        left = lean(h, a) if name == a or a in contacts[name] else 0
        right = lean(h, b) if name == b or b in contacts[name] else 0
        if backed:
            preference = (left - right) * (1 if backed == a else -1)
            amount = 10 if name == backed else -10 if name in (a, b) else (
                5 if preference > 0 else -5 if preference < 0 else 0)
        elif name in (a, b):
            amount = {"Expansionist": -8, "Defensive": 8}.get(profile(h), 0)
        elif left == right == 1:
            amount = 6
        elif left == right == -1:
            amount = -6
        elif left != right:
            amount = -4 if min(left, right) < 0 else 4
        else:
            amount = {"Expansionist": -3, "Defensive": 3}.get(profile(h), 0)
        changes[name] = max(-h["allegiance"], min(100 - h["allegiance"], amount))
    return changes


def reactions_text(changes):
    return " · ".join(f"{name} {v:+}" for name, v in changes.items() if v) or "No allegiance changes"


def set_edict(a, b, edict):
    for x, y in ((a, b), (b, a)):
        db.house_relations.update_one({"house": x, "target_house": y}, {"edict": edict})


def settle(king, a, b, order, turn):
    refusal = [name for name, reply in order["answers"].items() if reply == "refuse"]
    if refusal:
        causes = king.get("defiance", {}).copy()
        for name in refusal:
            h = db.houses.find_one({"name": name})
            from game.accords import grievance
            grievance(king["name"],name,"Defiance",turn,True,"defiance")
            remember(king["name"],name,"Defied peace order",-20,turn,156,public=True)
            causes[h["id"]] = turn
        db.houses.update_one({"id": king["id"]}, {"defiance": causes})
        return f"{', '.join(refusal)} refused the peace order. The Crown may declare a justified war."
    if "pending" in order["answers"].values():
        return "The game is paused for your reply."
    result=peace(a,b,turn)
    for name in (a,b):
        remember(king["name"],name,"Honored royal peace order",15,turn,104)
    return result


def obeys(h, king, pact, turn=0):
    relation = get_house_relation(h["name"], king["name"])
    threshold = {"Defensive": 22, "Pragmatic": 40, "Expansionist": 55}[profile(h)]
    if h.get("resist_king")==king["id"] and h.get("resist_until",0)>turn:
        threshold += 25
    if pact.get("aggressor") == h["name"]:
        threshold += 10
    return relation == "ally" or (relation != "war" and h["allegiance"] >= threshold)


def intervene(king, a, b, action, turn, since=None):
    nobles = subjects(king)
    if not king.get("royal") or a == b or a not in nobles or b not in nobles:
        raise ValueError("Choose two landed noble houses under this Crown.")
    pact = treaty(a, b)
    war = get_house_relation(a, b) == "war"
    if action == "authorize":
        if (get_house_relation(a, b) != "neutral"
                or nobles[b]["id"] in nobles[a].get("writs", {})
                or nobles[a]["id"] in nobles[b].get("writs", {})):
            raise ValueError("Choose neutral houses without existing authorization.")
    elif (action not in ("peace", "back") or not war or pact.get("secondary") or pact.get("vote") or pact.get("edict")
          or str(pact.get("since")) != str(since)):
        raise ValueError("The war changed or the Crown has already ruled.")
    order = action == "peace"
    if not order:
        from game.accords import authorize
        authorize(a,b,"land",king["name"],"Conquest",turn)
        if war:
            db.authorizations.delete_one({"actor":a,"target":b,"cause":"land"})
    shifts = reactions(nobles, a, b, None if order else a, pact if war else None)
    if order:
        answers = {name: "pending" if nobles[name].get("owner_id") == PLAYER_ID else
                   "obey" if obeys(nobles[name], king, pact, turn) else "refuse" for name in (a, b)}
        edict = dict(answers=answers, due=turn + 7)
        set_edict(a, b, edict)
        result = f"The king ordered {a} and {b} to make peace. " + settle(king, a, b, edict, turn)
    elif war:
        set_edict(a, b, dict(backed=a))
        if pact.get("aggressor") == a:
            for x, y in ((a, b), (b, a)):
                db.house_relations.update_one({"house": x, "target_house": y}, {"authority":king["name"]})
        result = f"The king sanctioned {a}’s war against {b} without joining it."
    else:
        writs = nobles[a].get("writs", {}).copy()
        writs[nobles[b]["id"]] = turn
        db.houses.update_one({"id": nobles[a]["id"]}, {"writs": writs})
        result = f"The king authorized {a} to wage war against {b}."
    for name, amount in shifts.items():
        if amount:
            allegiance(nobles[name], amount, "Royal intervention", turn)
    return result + " Allegiance · " + reactions_text(shifts)


def awaiting(pact):
    answers = (pact.get("edict") or {}).get("answers", {})
    return "pending" in answers.values() and "refuse" not in answers.values()


def regional_peace(pact, warden, turn):
    a, b = pact["house"], pact["target_house"]
    for name in (a, b):
        v = db.houses.find_one({"name":name})
        adjust(v, 5, "Brokered regional peace", turn, regional=True, cooldown=12)
    result=peace(a,b,turn)
    for name in (a,b):
        remember(warden,name,"Honored regional peace order",15,turn,104)
    return f"Warden {warden} imposed a regional settlement. " + result


def answer(king, pact, name, reply, turn):
    if (not awaiting(pact) or pact["edict"]["answers"].get(name) != "pending"
            or reply not in ("obey", "refuse")):
        raise ValueError("There is no outstanding order for this house.")
    edict = pact["edict"]
    edict["answers"][name] = reply
    a, b = pact["house"], pact["target_house"]
    set_edict(a, b, edict)
    if edict.get("warden"):
        if reply == "refuse":
            adjust(db.houses.find_one({"name":name}), -15, "Rejected regional peace", turn, regional=True)
            from game.accords import grievance
            grievance(edict["warden"],name,"Defiance",turn,True,"defiance")
            remember(edict["warden"],name,"Defied peace order",-20,turn,156,public=True)
            return f"{name} refused the warden’s peace. Allegiance −15. The war continues."
        return regional_peace(pact, edict["warden"], turn)
    return settle(king, a, b, edict, turn)


def royal_council(turn):
    king = db.houses.find_one({"royal": True})
    if not king or king.get("owner_id") == PLAYER_ID:
        return []
    nobles = subjects(king)
    events = []
    crown = king["name"]
    strategy = db.strategies.find_one({"_id":king["id"]}) or {}
    views = strategy.get("views",{})
    contacts = circles()
    ruled = False
    for pact in list(disputes(nobles)):
        a, b = pact["house"], pact["target_house"]
        if not contacts[crown].intersection((a, b)):
            continue
        if ruled or pact.get("edict") or turn - pact.get("since", turn) < 14:
            continue
        # One intervention per council. Favor an ally or a markedly more loyal subject.
        ranks = {n: nobles[n]["allegiance"] + 40 * (get_house_relation(crown, n) == "ally")
                 + views.get(n,{}).get("opinion",0)//4
                 for n in (a, b)}
        if ranks[b] > ranks[a]:
            a, b = b, a
        threshold = 30 + (strategy.get("traits",{}).get("compassion",50)-50)//5
        action = "back" if ranks[a] - ranks[b] >= threshold else "peace"
        current = treaty(a,b)
        if current.get("relation")!="war" or current.get("edict") or current.get("since")!=pact["since"]:
            continue
        message = intervene(king, a, b, action, turn, pact["since"])
        local = any(nobles[n].get("owner_id") == PLAYER_ID for n in (a, b))
        if local:
            events.append(("alert", message, None))
        ruled = True
    # Give a defiant house a council's notice. Respect alliances and other wars.
    if not db.house_relations.find_one({"house": crown, "relation": "war"}):
        for h in nobles.values():
            when = king.get("defiance", {}).get(h["id"])
            if (h["name"] in contacts[crown] and when is not None and turn >= when + 7 and get_house_relation(crown, h["name"]) == "neutral"
                    ):
                message = declare_war(king, h, turn, "defiance")
                if h.get("owner_id")==PLAYER_ID:
                    events.append(("alert", f"House {crown} · {message}", None))
                break
    return events


def pending_decree():
    """Find the next unanswered order directly in the saved treaties and oaths."""
    for player in db.houses.find({"owner_id":PLAYER_ID}):
        name = player["name"]
        if player.get("royal"):
            case = db.judgments.find_one({"king":player["id"]})
            if case:
                from game.justice import options
                rebel = db.houses.find_one({"id":case["rebel"]})
                return dict(issuer="Royal court",title="Judgment of House "+rebel["name"],
                            terms="Choose one sentence. Punishment angers the region. Mercy improves opinion. Confiscation returns the garrison to the rebel house.",
                            endpoint="/api/fealty/sentence-",choices=options(case),fields=dict(case=case["_id"]))
        vote = db.treaty_votes.find_one({"house":name})
        if vote:
            return dict(issuer="War leader · " + vote["leader"], title="Peace with House " + vote["enemy"],
                        terms=vote["terms"] + ". Accept peace or fight the opposing leader alone. "
                              "Refusal angers " + ", ".join(vote["friends"]) + ".",
                        endpoint="/api/fealty/", choices={"sign":"Accept treaty","fight":"Continue alone"},
                        fields=dict(treaty=vote["_id"]))
        for pact in db.house_relations.find({"house":name,"relation":"war"}):
            if not awaiting(pact) or pact["edict"]["answers"].get(name) != "pending":
                continue
            warden = pact["edict"].get("warden")
            other = pact["target_house"]
            if warden:
                shift = "+5"
                terms = f"Obey for peace and {shift} allegiance. Refuse to continue fighting and lose 15 allegiance."
            else:
                terms = "Obey for peace. Refusal gives the king grounds to declare war on your house."
            return dict(issuer="Warden " + warden if warden else "The king",
                        title="Make peace with House " + other, terms=terms,
                        endpoint="/api/crown/wars/", choices={"obey":"Obey", "refuse":"Refuse"},
                        fields=dict(first=name,second=other,since=pact["since"]))
        call = player.get("summons")
        if not call:
            continue
        lord = db.houses.find_one({"id":call["liege"]})
        enemy = db.houses.find_one({"id":call["enemy"]})
        if not lord or not enemy:
            continue
        war = treaty(lord["name"],enemy["name"])
        if lord["id"] != player.get("overlord_id") and not royal_defense(lord, war):
            continue
        if war.get("relation") != "war" or war.get("since") != call["since"]:
            continue
        from game.conflicts import sides
        from game.diplomacy import REASONS
        ours, theirs = sides(lord["name"], enemy["name"], war)
        from game.war_offers import describe
        return dict(allies=ours, opponents=theirs, cause=REASONS.get(war.get("reason"),"War"),
                    aggressor=war.get("aggressor"), issuer=("King " if lord.get("royal") else "Warden ") + "of House " + lord["name"],
                    title="Join the war against House " + enemy["name"],
                    terms=f"Join under your own command for +8 allegiance to {lord['name']}. "
                          f"Refusal costs {refusal_cost(player)} allegiance." + describe(call.get("offer",{})),
                    endpoint="/api/fealty/", choices={"accept":"Join war", "refuse":"Refuse"}, fields={})
