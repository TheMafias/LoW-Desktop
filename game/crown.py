"""The Crown belongs to a dynasty. Individual heirs succeed within that house."""
from game.calendar import day_label
from game.diplomacy import allegiance, declare_war, peace, treaty
from game.player import PLAYER_ID
from game.treasury import post_gold
from game.storage import db
from game.world import get_house_relation

GRANT = 75
THRESHOLD = 25
REBELLIONS = ("crown", "revolt", "succession")


def grant(king, noble, turn):
    if (not king.get("royal") or noble.get("royal") or not noble.get("overlord_id")
            or "allegiance" not in noble or noble["allegiance"] >= 100
            or get_house_relation(king["name"], noble["name"]) == "war"
            or not db.province_details.find_one({"house": noble["name"], "is_sea": {"$ne": True}})):
        return "This house cannot receive royal patronage."
    if noble.get("grant_until", 0) > turn:
        return "Patronage is on cooldown."
    if king.get("treasury", 0) < GRANT:
        return "Royal patronage requires 75 gold."
    with db.transaction():
        post_gold(king, -GRANT, f"Patronage to House {noble['name']}", turn)
        post_gold(noble, GRANT, f"Patronage from House {king['name']}", turn)
        value = allegiance(noble, 30, "Royal patronage", turn)
        db.houses.update_one({"id": noble["id"]}, dict(grant_until=turn+28, revolt_due=None))
    return f"House {noble['name']} received royal patronage. Allegiance is now {value}."


def enthrone(king, winner, turn):
    # Outstanding orders and warrants belong to the deposed Crown.
    db.house_relations.update_many({"relation": "war"}, {"edict": None})
    # The deposed royal family inherits the victor's former regional office.
    for h in db.houses.find():
        if "allegiance" not in h and h["id"] != winner["id"]:
            continue
        royal = h["id"] == winner["id"]
        if h["id"] != king["id"]:
            pact = treaty(h["name"], king["name"])
            if pact.get("reason") in REBELLIONS or (royal and pact.get("relation") == "war"):
                if not pact.get("secondary"):
                    peace(h["name"], king["name"], turn, forced=True)
        parent = h.get("overlord_id")
        office = {}
        if winner.get("rank"):
            if royal:
                office = dict(rank="King", region=king["region"], color=king["color"])
            elif h["id"] == king["id"]:
                office = dict(rank=winner["rank"],region=winner["region"],color=winner["color"])
                parent = winner.get("overlord_id")
            elif parent == winner["id"]:
                parent = king["id"]
            if royal or h["id"] == king["id"]:
                office.update(dues=20,terms_until=0,office_until=0,
                              legitimacy=45 if royal else 0,succession_until=turn+84 if royal else 0,
                              sworn=[])
            office.update(summons=None,petition=None)
        if parent == king["id"] and h.get("rank") != "Minor lord":
            parent = winner["id"]
        db.houses.update_one({"id": h["id"]}, dict(
            royal=royal, defiance={}, writs={}, overlord_id=None if royal else parent or winner["id"], revolt_due=None, **office,
            allegiance_log=[], allegiance=100 if royal else 35 if h["id"] == king["id"] else 65,
            claims={key: value for key, value in h.get("claims", {}).items()
                    if key not in (king["id"], winner["id"])}))
    return f"House {winner['name']} has overthrown House {king['name']}. Long live King {winner.get('ruler_name', winner['name'])}!"


def royal_capture(defender, attacker, capital, eliminated, turn):
    if not defender.get("royal"):
        return ""
    from game.conflicts import group
    pact = treaty(attacker, defender["name"])
    war = group(pact)
    if war:
        attacker = next(side[0] for side in war["sides"] if attacker in side)
        pact = treaty(attacker, defender["name"])
    if eliminated or (capital and pact.get("reason") in REBELLIONS):
        return enthrone(defender, db.houses.find_one({"name": attacker}), turn)
    return ""


def review_crown(turn):
    king = db.houses.find_one({"royal": True})
    if not king:
        return []
    events = []
    lands = {p.get("house") for p in db.province_details.snapshot() if not p.get("is_sea")}
    subjects = sorted((h for h in db.houses.find({"overlord_id": king["id"]})
                       if "allegiance" in h and h["name"] in lands), key=lambda h: h["allegiance"])
    subsidized = king.get("next_patronage", 0) > turn
    legitimacy = king.get("legitimacy",75)
    threshold = THRESHOLD + (10 if legitimacy < 50 else -5 if legitimacy >= 90 else 0)
    if king.get("rank") and turn%28==0 and turn>=king.get("succession_until",0) and legitimacy<75:
        db.houses.update_one({"id":king["id"]},{"legitimacy":legitimacy+1})
    from game.ambitions import revolt_review
    strategies = {p["_id"]:p for p in db.strategies.snapshot()}
    court = strategies.get(king["id"],{})
    patronage = 32 + (court.get("traits",{}).get("compassion",50)-50)//6
    for h in subjects:
        a, b = h["name"], king["name"]
        pact = treaty(a, b)
        if get_house_relation(a, b) == "war":
            continue
        # Review the burden of the oath every four weeks, not on every council.
        value = h["allegiance"]
        if turn and turn % 28 == 0:
            pressure = int(legitimacy < 50) + int(h.get("dues", 20) >= 30)
            if pressure:
                value = allegiance(h, -pressure, "Royal pressure", turn)
            elif threshold < value < 65:
                value = allegiance(h, 1, "Stable reign", turn)
        if h.get("owner_id") == PLAYER_ID:
            continue
        due = h.get("revolt_due")
        ambition, prepared = revolt_review(strategies.get(h["id"]),king,value)
        from game.justice import fatigue
        limit = threshold + ambition - fatigue(h,turn,strategies.get(h["id"]))
        if (king.get("owner_id") != PLAYER_ID and not subsidized and value <= patronage
                and h.get("grant_until", 0) <= turn and king.get("treasury", 0) >= GRANT):
            grant(king, h, turn)
            db.houses.update_one({"id": king["id"]}, {"next_patronage": turn + 21})
            subsidized = True
            continue
        if h.get("no_revolt_until",0)>turn or value > limit or not prepared:
            if due:
                db.houses.update_one({"id": h["id"]}, {"revolt_due": None})
        elif not due:
            db.houses.update_one({"id": h["id"]}, {"revolt_due": turn + 14})
            if king.get("owner_id") == PLAYER_ID:
                events.append(("alert", f"{a} threatens rebellion on {day_label(turn+14)}. Review the Crown in Diplomacy.", None))
        elif turn >= due:
            declare_war(h, king, turn, "revolt")
            db.houses.update_one({"id": h["id"]}, {"revolt_due": None, "warning": None})
            if king.get("owner_id") == PLAYER_ID:
                events.append(("alert", f"House {a} has risen against King {king['ruler_name']}!", None))
    return events
