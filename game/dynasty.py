"""A family belongs to a house. Dates for life events are calendar months."""
from random import Random

from game.calendar import EPOCH, date_for
from game.bonds import reshuffle
from game.strategy import identity, outlook
from game.player import PLAYER_ID
from game.treasury import post_gold
from game.storage import db
from game.contacts import audience

SKILLS = ("stewardship", "martial", "diplomacy")
POSTS = {"steward": "stewardship", "marshal": "martial", "chancellor": "diplomacy"}
LAWS = {"birth": "Eldest branch", "senior": "Oldest relative"}
NAMES = ("Alaric", "Lysandra", "Edric", "Mira", "Bryn", "Elowen", "Cassian", "Sabine",
         "Gareth", "Iona", "Tomas", "Maeve", "Leander", "Cora", "Oswin", "Thalia",
         "Evander", "Soren", "Iris", "Ansel", "Matilda", "Lucan", "Rhea", "Finn",
         "Aveline", "Corin", "Rowena", "Hugh", "Dorian", "Aster", "Senna", "Morgan")
MATCHES = {"Hart": "stewardship", "Flint": "martial", "Vale": "diplomacy"}


def month(day):
    return day.year * 12 + day.month - 1


def age(person, now):
    return ((person.get("died") or now) - person["born"]) // 12


def create_member(f, born, *, parent=None, origin=None, specialty=None):
    people = f["people"]
    key = str(len(people) + 1)
    rng = Random(f"{f['_id']}:{key}:{born}")
    used = {p["name"] for p in people.values() if not p.get("died")}
    names = [name for name in NAMES if name not in used]
    name = rng.choice(names) if names else f"{rng.choice(NAMES)} {key}"
    skills = {s: rng.randint(2, 8) for s in SKILLS}
    if specialty:
        skills[specialty] = 9
    parents = [parent] if parent else []
    if parent and people[parent].get("spouse"):
        parents.append(people[parent]["spouse"])
    if parents:
        for skill in SKILLS:
            skills[skill] = round((skills[skill] + sum(people[i]["skills"][skill] for i in parents)) / (len(parents) + 1))
    people[key] = dict(id=key, name=name, born=born, parents=parents, origin=origin,
                       skills=skills, focus=max(skills, key=skills.get), spouse=None,
                       lifespan=rng.randint(62, 88), died=None, retired=False)
    identity(people[key], f)
    return key


def founder_ages(house, rng):
    minimum = 35 if house.get("royal") else 25 if house.get("rank")=="Warden" else 18
    years = rng.randint(minimum,75)
    return years,max(18,years-rng.randint(0,5))


def initial_family(house, now):
    info = db.campaign.find_one({"_id":"info"}) or {}
    f = dict(_id=house["id"], seed=info.get("weather_seed",0), layout=info.get("layout"), people={}, law="birth", choice=None, offices={},
             history=[], renown=0, reigns=[], last_month=now)
    rng = Random(f"{f['seed']}:{house['id']}:founders")
    years,partner = founder_ages(house,rng)
    def adult(age_years, **kwargs):
        key = create_member(f,now-age_years*12,**kwargs)
        person = f["people"][key]
        if person["lifespan"]<=age_years:
            person["lifespan"] = rng.randint(age_years+1,88)
        return key
    leader = adult(years)
    f["ruler"] = leader
    consort = adult(partner,origin="Westmere")
    f["people"][leader].update(spouse=consort)
    f["people"][consort].update(spouse=leader)
    eldest = min(42,partner-18,years-18)
    if eldest>=1:
        create_member(f,now-eldest*12,parent=leader)
    if eldest>=4:
        create_member(f,now-eldest*12+30,parent=leader)
    elif years<45:
        f["people"][leader]["next_child"] = now+(10 if eldest<1 else 20)
    sibling = adult(max(18,years-7) if years>=22 else years+5)
    f["people"][sibling]["branch"] = "Founder's sibling"
    f["reigns"].append(dict(ruler=leader, start=now))
    record(f, now, f"{f['people'][leader]['name']} established the court of {house['name']}.")
    return f


def record(f, now, message):
    f["history"].insert(0, dict(when=now, text=message))


def succession(f):
    """Depth-first primogeniture, then collateral relatives. Consorts cannot inherit."""
    people = f["people"]
    ruler = f["ruler"]
    ordered = sorted(people, key=lambda k: (people[k]["born"], int(k)))
    eligible = [i for i in ordered if i != ruler and not any(people[i].get(a) for a in ("died", "origin", "retired"))]
    if f["law"] == "birth":
        branches = {}
        for i in ordered:
            parents = people[i]["parents"]
            if parents:
                branches.setdefault(parents[0], []).append(i)
        stack = [ruler]
        descendants = []
        while stack:
            current = stack.pop()
            if current in eligible:
                descendants.append(current)
            stack.extend(reversed(branches.get(current, [])))
        eligible = descendants + [i for i in eligible if i not in descendants]
    if f["choice"] in eligible:
        eligible.remove(f["choice"])
        eligible.insert(0, f["choice"])
    return eligible


def adults(f, now):
    return [p for p in f["people"].values() if not p["died"] and not p.get("retired") and p.get("prison_until",0)<=now and age(p, now) >= 18]


def head(f, now):
    ruler = f["people"][f["ruler"]]
    if age(ruler, now) >= 18 and ruler.get("prison_until",0)<=now:
        return ruler
    return max(adults(f, now), key=lambda p: sum(p["skills"].values()), default=None)


def bonuses(f, now):
    leader = head(f, now)
    result = {}
    for post, skill in POSTS.items():
        officer = f["people"].get(f["offices"].get(post))
        base = leader["skills"][skill] // 2 if leader else 0
        result[post] = base + (officer["skills"][skill] if officer and officer != leader else 0)
    return result


def save(f, now):
    acting = head(f, now)
    valid = {p["id"] for p in adults(f, now) if p != acting}
    f["offices"] = {post: i for post, i in f["offices"].items() if i in valid}
    db.dynasties.update_one({"_id": f["_id"]}, f, upsert=True)
    line = succession(f)
    db.houses.update_one({"id": f["_id"]}, {
        "ruler_id": f["ruler"],
        "outlook": outlook(acting) if acting and f.get("layout")=="great_marches" else None,
        "ruler_name": f["people"][f["ruler"]]["name"],
        "heir_name": f["people"][line[0]]["name"] if line else None,
        "court": bonuses(f, now)})


def ensure_families():
    now = month(date_for(db.campaign.find_one({"_id": "info"})["turn"]))
    with db.transaction():
        for house in db.houses.find():
            if not house.get("id"):
                continue
            family = db.dynasties.find_one({"_id":house["id"]})
            if not family:
                save(initial_family(house, now), now)
            elif "seed" not in family:
                info = db.campaign.find_one({"_id":"info"})
                family.update(seed=info.get("weather_seed",0),layout=info.get("layout"))
                for person in family["people"].values():
                    identity(person, family)
                save(family, now)


def ascend(f, now, reason):
    former = f["people"][f["ruler"]]
    line = succession(f)
    if not line:
        cousin = create_member(f, now - 25*12)
        f["people"][cousin]["branch"] = "Distant cousin"
        line = [cousin]
    f["reigns"][-1].update(end=now, reason=reason)
    f.update(ruler=line[0], choice=None)
    f.update(plot={}, scheme={}, resentment={}, gifts={})
    f["reigns"].append(dict(ruler=line[0], start=now))
    new = f["people"][line[0]]
    message = f"{former['name']} {reason}. {new['name']} inherited leadership of the house."
    if age(new, now) < 18:
        message += " A regency begins."
    from game.fealty import succession as royal_succession
    turn = db.campaign.find_one({"_id":"info"})["turn"]
    message += royal_succession(f["_id"],turn,reason=="was deposed",age(new,now)<18)
    record(f, now, message)
    return message


def marry(f, member, house, now):
    spouse = create_member(f, now - 23*12, origin=house, specialty=MATCHES[house])
    partner = f["people"][spouse]
    children = sum(member["id"] in p["parents"] for p in f["people"].values())
    due = now + 10 if children < 2 and age(member, now + 10) < 46 else None
    member.update(spouse=spouse, next_child=due)
    partner.update(spouse=member["id"])
    f["renown"] += 5
    return f"{member['name']} married {partner['name']} of House {house}."


def manage(house, action, form, now):
    """Validate all decisions against the current court before writing."""
    f = db.dynasties.find_one({"_id": house["id"]})
    people = f["people"]
    key = form.get("member")
    person = people.get(key)
    cost = 0
    if form.get("ruler") != f["ruler"]:
        raise ValueError("The ruler changed. Review the court.")
    previous = f["offices"].copy()
    old_line = succession(f)
    if action == "law" and form.get("law") in LAWS:
        f.update(law=form["law"], choice=None)
        message = "Succession now follows " + LAWS[f["law"]].lower() + "."
    elif action == "name_heir" and key in succession(f):
        f["choice"] = key
        message = f"{person['name']} was designated heir."
    elif action == "abdicate":
        line = succession(f)
        if not line or line[0] != key or age(people[f["ruler"]], now) < 18:
            raise ValueError("An adult ruler and a confirmed heir are required.")
        people[f["ruler"]]["retired"] = True
        message = ascend(f, now, "abdicated")
        save(f, now)
        return message
    elif not person or person["died"]:
        raise ValueError("Choose a living member of this family.")
    elif action == "office" and form.get("post") in POSTS:
        if age(person, now) < 18 or person == head(f, now):
            raise ValueError("Choose an adult who is not governing the realm.")
        post = form["post"]
        f["offices"] = {role: i for role, i in f["offices"].items() if i != key}
        f["offices"][post] = key
        message = f"{person['name']} was appointed {post}."
    elif action == "educate" and age(person, now) < 18 and form.get("skill") in SKILLS:
        person["focus"] = form["skill"]
        message = f"{person['name']} is studying {person['focus']}."
    elif action == "marry" and form.get("match") in MATCHES:
        if person["origin"] or person["spouse"] or age(person, now) < 18:
            raise ValueError("Choose an unmarried adult of your house.")
        cost = 100
        message = marry(f, person, form["match"], now)
    elif action == "rename":
        name = form.get("name", "").strip()
        if not 1 <= len(name) <= 30 or any(p["name"].casefold() == name.casefold() for p in people.values()):
            raise ValueError("Enter a distinct name of 1 to 30 characters.")
        message = f"{person['name']} is now known as {name}."
        person["name"] = name
    else:
        raise ValueError("That decision is not available.")
    line = succession(f)
    reshuffle(f, previous, next(iter(old_line), None), next(iter(line), None))
    if cost:
        if house.get("treasury", 0) < cost:
            raise ValueError("A wedding requires 100 gold.")
        post_gold(house, -cost, f"Wedding · {person['name']} and House {form['match']}")
    record(f, now, message)
    save(f, now)
    return message



def rival_court(house, f, now, turn):
    leader = head(f, now)
    available = [p for p in adults(f, now) if p != leader]
    f["offices"] = {}
    for job, skill in POSTS.items():
        if available:
            candidate = max(available, key=lambda p: p["skills"][skill])
            available.remove(candidate)
            f["offices"][job] = candidate["id"]
    line = succession(f)
    for key in [f["ruler"]] + line[:1]:
        person = f["people"][key]
        if (18 <= age(person, now) < 46 and not person["spouse"]
                and house.get("treasury", 0) >= 100):
            plan = db.strategies.find_one({"_id":house["id"]}) or {}
            goal = plan.get("ambitions",[""])[0]
            match = ("Hart" if goal in ("Build a fortune","Secure winter stores","Establish a fleet")
                     else "Flint" if goal in ("Command the strongest army","Expand the demesne","Reclaim family land")
                     else "Vale" if goal in ("Win royal favor","Become warden","Lead the kingdom")
                     else list(MATCHES)[int(key) % len(MATCHES)])
            record(f, now, marry(f, person, match, now))
            post_gold(house, -100, f"Wedding · {person['name']} and House {match}", turn)
            break


def advance_families(day):
    """Birth, aging and succession run together on the first tick of each month."""
    now = month(day)
    visible = audience()
    events = []
    for house in db.houses.find():
        f = db.dynasties.find_one({"_id": house["id"]})
        if not f or now <= f["last_month"]:
            continue
        local = house.get("owner_id") == PLAYER_ID
        people = f["people"]
        old_ruler = people[f["ruler"]]
        messages = []
        for person in list(people.values()):
            if person["died"]:
                continue
            years = age(person, now)
            if years >= person["lifespan"]:
                person["died"] = now
                spouse = people.get(person["spouse"])
                if spouse:
                    spouse.setdefault("late_spouses", []).append(person["id"])
                    spouse.update(spouse=None, next_child=None)
                if person != old_ruler:
                    messages.append(f"{person['name']} died at age {years}.")
                if f["choice"] == person["id"]:
                    f["choice"] = None
            elif 0 < years <= 18 and (now - person["born"]) % 12 == 0:
                skill = person["focus"]
                person["skills"][skill] = min(10, person["skills"][skill] + 1)
                if years == 18:
                    messages.append(f"{person['name']} came of age." + (" The regency ended." if person == old_ruler else ""))
        for parent in list(people.values()):
            if parent["died"] or not parent.get("next_child") or parent["next_child"] > now:
                continue
            spouse = people.get(parent["spouse"])
            if not spouse or spouse["died"] or max(age(spouse, now), age(parent, now)) >= 46:
                parent["next_child"] = None
                continue
            newborn = create_member(f, now, parent=parent["id"])
            count = sum(parent["id"] in p["parents"] for p in people.values())
            parent["next_child"] = (now + 30 if count < 2 and
                                    max(age(spouse, now+30), age(parent, now+30)) < 46 else None)
            f["renown"] += 2
            messages.append(f"{people[newborn]['name']} was born to {parent['name']} and {spouse['name']}.")
        for message in messages:
            record(f, now, message)
            if local:
                events.append(("alert", message, None))
        if old_ruler["died"]:
            message = ascend(f, now, "died")
            if local or (not house.get("royal") and house["name"] in visible):
                events.append(("alert" if local else "news", f"House {house['name']} · {message}", None))
        if not local:
            rival_court(house, f, now, (day - EPOCH).days)
        if (now - f["reigns"][0]["start"]) % 12 == 0:
            f["renown"] += 1
        f["last_month"] = now
        save(f, now)
    return events
