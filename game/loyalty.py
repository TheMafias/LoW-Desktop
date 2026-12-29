"""Independent oaths to the Crown and the current regional warden."""
from game.storage import db
from game.rules import clamp
from game.calendar import WEEK


def local(house):
    if house.get("rank") == "Minor lord":
        return house.get("warden_allegiance", house.get("allegiance", 50))
    return house.get("allegiance", 50)


def adjust(house, amount, reason, turn, *, regional=False, cooldown=0):
    """Read the latest balance because several councils can affect one house."""
    key = {"id": house["id"]}
    current = db.houses.find_one(key)
    regional = regional and current.get("rank") == "Minor lord"
    field = "warden_allegiance" if regional else "allegiance"
    old = current.get(field, current.get("allegiance", 50))
    changes = {}
    if cooldown:
        dates = current.get("favor_dates", {}).copy()
        if dates.get(reason, 0) > turn:
            return old
        dates[reason] = turn + cooldown * WEEK
        changes["favor_dates"] = dates
    value = clamp(old + amount, 0, 100)
    changes[field] = value
    if amount:
        entry = dict(turn=turn, reason=reason, delta=value-old, value=value)
        changes[field+"_log"] = [entry] + current.get(field+"_log", [])[:11]
    db.houses.update_one(key, changes)
    house.update(changes)
    return value


def forecast(v, lord, plan, turn):
    rate = v.get("dues", 20)
    opinion = plan.get("views", {}).get(lord["name"], {}).get("opinion", 0)
    trait = plan.get("traits", {}).get("loyalty")
    if trait is None:
        family = db.dynasties.find_one({"_id":v["id"]}) or {}
        ruler = family.get("people", {}).get(family.get("ruler"), {})
        traits = dict(pride=50, honor=50, vengefulness=50)
        traits.update(ruler.get("traits",{}))
        trait = traits.get("loyalty", 50)
        # Human houses have memories but no weekly AI plan.
        from game.strategy import feelings, opinion_factors
        memories = feelings(v, traits, turn, db.province_details.find({"house":v["name"]}), persist=False)
        events = [m["value"] for m in memories if m["other"]==lord["name"]]
        link = db.house_relations.find_one({"house":v["name"],"target_house":lord["name"]}) or {}
        factors = opinion_factors(events,traits["pride"],link.get("relation")=="ally",link.get("relation")=="war")
        opinion = clamp(sum(factors.values()),-100,100)
    factors = {"Base":45, "Dues":20-rate, "Ruler loyalty":round((trait-50)/5),
               "Opinion of warden":round(opinion/5)}
    target = clamp(sum(factors.values()), 25, 65)
    gain = clamp((target-local(v)+7)//8, 0, 5)
    return dict(target=target, gain=gain, factors=factors)


def severe(towns):
    return any(p.get("hunger_weeks", 0) or p.get("food_shortfall", 0)
               or (p.get("stockpiles") or {}).get("Food",0)<0 for p in towns)


def refusal_cost(house):
    name = house["name"]
    if db.house_relations.find_one({"house":name,"relation":"war"}):
        return 0
    if severe(db.province_details.find({"house":name})):
        return 0
    return 5


def reward_victory(war, winner, turn):
    """A warden can help a vassal defend or lead a joint victory."""
    if not war:
        return
    for side in war["sides"]:
        leader = side[0]
        if winner not in side:
            continue
        for name in side:
            v = db.houses.find_one({"name":name})
            if not v or v.get("rank") != "Minor lord":
                continue
            lord = db.houses.find_one({"id":v["overlord_id"]})
            if not lord or lord["name"] not in side:
                continue
            defense = leader == name and side == war["sides"][1]
            if defense:
                from game.strategy import remember
                remember(name,lord["name"],"Defended our settlement",20,turn,260,True)
            adjust(v, 15 if defense else 5, "Successful defense" if defense else "Joint victory",
                   turn, regional=True, cooldown=12)
