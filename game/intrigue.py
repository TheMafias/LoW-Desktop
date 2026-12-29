"""Weekly domestic politics, with visible deadlines and deterministic outcomes."""
from game.bonds import adjust, bond
from game.calendar import date_for, day_label
from game.combat import defense_bonus, strength, survivors
from game.dynasty import adults, ascend, head, month, record, save, succession
from game.diplomacy import REASONS, allegiance, grounds, war_options
from game.player import PLAYER_ID
from game.rules import clamp
from game.treasury import post_gold
from game.storage import db
from game.world import get_house_relation
from game.formations import roster, replace_roster
from helpers.units_helper import load_all_units

# Keep the dormant rules available for a later court redesign.
HOUSE_PLOTS = False
PLOT_ACTIONS = {"subvert","inquire","expose","settle"}
PLOT_THRESHOLD = 35
SETTLE = 55
SCHEMES = {"justify": "Prepare a claim", "agitate": "Stir dissent", "subvert": "Back a claimant", "sway": "Win support", "mediate": "Reconcile nobles", "inquire": "Investigate"}


def clear_plot_state(f):
    if f.get("plot"):
        f["plot"] = {}
    if (f.get("scheme") or {}).get("kind") in PLOT_ACTIONS:
        f["scheme"] = {}
    f.pop("calm_until",None)


def retire_house_plots():
    """Retire outstanding threats on open, including restored checkpoints."""
    if HOUSE_PLOTS:
        return
    from game.bulletin import bulletin, save_events
    for family in db.dynasties.find():
        if (family.get("plot") or family.get("calm_until")
                or (family.get("scheme") or {}).get("kind") in PLOT_ACTIONS):
            clear_plot_state(family)
            db.dynasties.update_one({"_id":family["_id"]},
                {"plot":{}, "scheme":family.get("scheme",{}), "calm_until":0})
    events = bulletin()["events"]
    changed = False
    for event in events:
        if event.get("category") != "intrigue" or event.get("read"):
            continue
        text = event.get("message","")
        if any(token in text for token in ("is plotting to", "plot resolves", "gathering militia at",
                                           "expose the plot", "is challenging the ruler of")):
            event["read"] = True
            changed = True
    if changed:
        save_events(events)


def discontent(p):
    """Local burdens add pressure, while troops and moderate taxation reduce it."""
    return int(clamp((p.get("tax_rate", 25) - 30) // 2
                     + (20 if p.get("hunger_weeks") or (p.get("stockpiles") or {}).get("Food", 0) < 0 else 0)
                     + max(0, -p.get("prosperity", 0)) / 4
                     - 3 * sum((p.get("units") or {}).values()), 0, 40))


def seat_of(house, land):
    return next((p for p in land if p["id"] == house.get("capital_province_id")),
                max(land, key=lambda p: p.get("population", 0), default=None))


def court_state(house, f, now, land):
    council = [p for p in adults(f, now) if p["id"] != f["ruler"]]
    line = succession(f)
    pressure = round(sum(discontent(p) for p in land) / max(len(land), 1))
    acting = head(f, now)
    nobles = {}
    for p in council:
        key = p["id"]
        ties = [{"id": q["id"], "name": q["name"], "value": bond(f, key, q["id"])}
                for q in council if q["id"] != key]
        factors = {"Disposition": 60, "Ruler bond": bond(f, key, f["ruler"]),
                   "Office": 16 if key in f["offices"].values() or acting == p else 0,
                   "Heir": 12 if line and key == line[0] else 0,
                   "Ambition": -8 if key in line else 0,
                   "Neglect": -f.get("resentment", {}).get(key, 0),
                   "Unrest": -pressure}
        loyalty = clamp(sum(factors.values()), 0, 100)
        nobles[key] = dict(id=key, name=p["name"], loyalty=loyalty, factors=factors,
                            ties=ties, claimant=key in line, office=p.get("office"))
    return nobles, pressure


def backers(f, nobles, leader):
    return [key for key, person in nobles.items() if key != leader and person["loyalty"] < 60
            and bond(f, key, leader) >= 8 and bond(f, key, leader) > bond(f, key, f["ruler"])]


def uprising(house, f, seat, nobles, pressure):
    plot = f["plot"]
    chief = plot["leader"]
    allies = backers(f, nobles, chief)
    count = 1 + len(allies) + pressure // 10 + f["people"][chief]["skills"]["martial"] // 5
    units = load_all_units()
    force = {"militia": 100*count}
    garrison = seat.get("units") or {}
    bonus = defense_bonus(house, seat)
    defense = round(strength(garrison, force, units) * (1 + bonus / 100))
    return dict(force=force, count=count*100, allies=allies, attack=strength(force, garrison, units),
                defense=defense, bonus=bonus)


def end_plot(f, turn):
    f["plot"] = {}
    f["calm_until"] = turn + 56
    if f.get("scheme", {}).get("kind") == "inquire":
        f["scheme"] = {}


def verdict(house, f, turn, seat, nobles, pressure):
    plot = f["plot"]
    key = plot["leader"]
    noble = nobles[key]["name"]
    if plot["kind"] == "theft":
        loss = min(250, max(0, house.get("treasury", 0)))
        post_gold(house, -loss, f"Embezzlement · {noble}", turn)
        end_plot(f, turn)
        return f"{noble} diverted {loss:,} gold from the treasury."

    odds = uprising(house, f, seat, nobles, pressure)
    attack, defense = odds["attack"], odds["defense"]
    won = attack > defense
    defenders = seat.get("units") or {}
    keep = survivors(defenders, (0.4 * defense / attack) if won else (1 - 0.45 * attack / defense))
    losses = sum(defenders.values()) - sum(keep.values())
    db.province_details.update_one({"id":seat["id"]}, {
        "formations": replace_roster(seat, seat["house"], roster(dict(seat, units=keep), seat["house"])[0]),
        "units":keep, "prosperity":max(-100, seat.get("prosperity", 0) - (10 if won else 4))})
    db.battles.insert_one(dict(turn=turn, date=day_label(turn), province=seat["id"],
        place=seat["name"], attacker=noble + " rebels", defender=house["name"], won=won,
        attacking=odds["force"], defending=defenders, attack=attack, defense=defense,
        bonus=odds["bonus"], lost_a=round(odds["count"] * 0.45 * defense / attack) if won else odds["count"],
        lost_d=losses, retreat=None, fled={}, rebellion=True))
    end_plot(f, turn)
    if won:
        f["people"][f["ruler"]]["retired"] = True
        f["choice"] = key
        ascend(f, month(date_for(turn)), "was deposed")
        return f"{noble} won the rebellion at {seat['name']} and took control of the house. The house retains its lands."
    f["people"][key]["retired"] = True
    f["offices"] = {job: who for job, who in f["offices"].items() if who != key}
    if f["choice"] == key:
        f["choice"] = None
    return f"{seat['name']} held. {noble} lost the right to inherit. Garrison losses · {losses}."


def foreign_targets(house, turn):
    """Only other, AI-controlled belligerents with a viable claimant are eligible."""
    if not HOUSE_PLOTS:
        return
    now = month(date_for(turn))
    for rival in db.houses.find():
        if rival.get("owner_id") == PLAYER_ID or get_house_relation(house["name"], rival["name"]) != "war":
            continue
        f = db.dynasties.find_one({"_id": rival["id"]})
        if not f or f.get("plot") or f.get("calm_until", 0) > turn or not holdings(rival):
            continue
        eligible = {p["id"] for p in adults(f, now)}
        key = next((i for i in succession(f) if i in eligible), None)
        if key:
            yield rival, f, key


def scheme_targets(house, action):
    for rival in db.houses.find():
        if rival["id"] == house["id"] or not holdings(rival):
            continue
        if action == "justify":
            if get_house_relation(house["name"], rival["name"]) == "war" or grounds(rival) in war_options(house, rival):
                continue
        elif (house.get("royal") or rival.get("royal") or "allegiance" not in rival
              or rival.get("owner_id") == PLAYER_ID):
            continue
        yield rival


def decision(house, f, action, form, turn):
    if not HOUSE_PLOTS and action in PLOT_ACTIONS:
        raise ValueError("House plots are disabled.")
    now = month(date_for(turn))
    if form.get("ruler") != f["ruler"]:
        raise ValueError("The ruler changed. Review the court.")
    land = holdings(house)
    nobles, pressure = court_state(house, f, now, land)
    key = form.get("member")
    if key not in nobles:
        raise ValueError("Choose a living adult at this court.")
    name = nobles[key]["name"]
    plot = f.get("plot")
    leader = plot and key == plot["leader"]
    cost = 0
    if action == "gift":
        if f.get("gifts", {}).get(key, 0) > turn:
            raise ValueError("Wait 28 days between gifts to the same noble.")
        if bond(f, f["ruler"], key) >= 50:
            raise ValueError("This bond is already at its strongest.")
        cost = 75
        adjust(f, key, f["ruler"], 20)
        f.setdefault("gifts", {})[key] = turn + 28
        message = f"{name} received a gift of 75 gold."
    elif action in SCHEMES:
        if f.get("scheme"):
            raise ValueError("Another operation is already underway.")
        other = form.get("other")
        if action == "mediate" and (other == key or other not in nobles):
            raise ValueError("Choose two different adult nobles.")
        if action == "inquire" and not leader:
            raise ValueError("The suspected plot is no longer active.")
        due = turn + 14
        if action == "inquire" and (plot.get("evidence") or due >= plot["due"]):
            raise ValueError("An investigation cannot help before this deadline.")
        f["scheme"] = dict(kind=action, target=key, other=other, due=due)
        if action in ("justify", "agitate"):
            rival = next((r for r in scheme_targets(house, action) if r["id"] == form.get("enemy")), None)
            if not rival or not land or nobles[key]["loyalty"] < SETTLE:
                raise ValueError("Choose a loyal agent and an eligible landed house.")
            cost = 75
            f["scheme"].update(enemy=rival["id"], cause=grounds(rival))
            name += " against " + rival["name"]
        if action == "subvert":
            target = next((t for t in foreign_targets(house, turn) if t[0]["id"] == form.get("enemy")), None)
            if not target or nobles[key]["loyalty"] < SETTLE:
                raise ValueError("Choose a loyal agent and an eligible enemy.")
            rival, enemy, claimant = target
            cost = 150
            f["scheme"].update(enemy=rival["id"], claimant=claimant, ruler=enemy["ruler"])
        message = f"{SCHEMES[action]} · {name} · Due {day_label(due)}."
    elif action == "cancel" and f.get("scheme", {}).get("target") == key:
        f["scheme"] = {}
        message = "Court operation cancelled."
    elif action == "settle" and leader:
        cost = 200
        adjust(f, key, f["ruler"], 25)
        end_plot(f, turn)
        message = f"{name} accepted a settlement of 200 gold. Plot ended."
    elif action == "expose" and leader and plot.get("evidence"):
        f["offices"] = {job: who for job, who in f["offices"].items() if who != key}
        adjust(f, key, f["ruler"], -15)
        end_plot(f, turn)
        message = f"{name} was publicly exposed and removed from office. Plot ended."
    else:
        raise ValueError("This decision is no longer available.")
    if cost and cost > house.get("treasury", 0):
        raise ValueError(f"This decision requires {cost} gold.")
    if cost:
        purpose = {"gift": "Gift", "settle": "Plot settlement", **SCHEMES}[action]
        recipient = rival["name"] if action == "subvert" else name
        post_gold(house, -cost, f"{purpose} · {recipient}", turn)
    if f.get("plot") and leader and court_state(house, f, now, land)[0][key]["loyalty"] >= SETTLE:
        end_plot(f, turn)
        message += " Loyalty restored. Plot ended."
    record(f, now, message)
    save(f, now)
    return message


def holdings(house):
    return [p for p in db.province_details.find({"house": house["name"]}) if not p.get("is_sea")]



def finish_scheme(house, f, nobles, turn):
    task = f.get("scheme")
    if not task:
        return None
    key, other = task["target"], task.get("other")
    if key not in nobles or (task["kind"] == "mediate" and other not in nobles):
        f["scheme"] = {}
        return "The court operation ended because a participant is unavailable."
    if task["due"] > turn:
        return None
    f["scheme"] = {}
    name = nobles[key]["name"]
    if task["kind"] in ("justify", "agitate"):
        rival = next((r for r in scheme_targets(house, task["kind"]) if r["id"] == task["enemy"]), None)
        if not rival or grounds(rival) != task["cause"] or nobles[key]["loyalty"] < SETTLE or not holdings(house):
            return "The agent lost support or the political situation changed. The operation failed."
        if task["kind"] == "agitate":
            value = allegiance(rival, -35, "Stirred dissent", turn)
            db.houses.update_one({"id": rival["id"]}, {"grant_until": turn + 21})
            return f"{rival['name']} now has {value} allegiance. Royal patronage blocked for 21 days."
        claims = house.get("claims", {}).copy()
        claims[rival["id"]] = task["cause"]
        sites=house.get("fabrications",{}).copy()
        if task["cause"]=="claim":
            town=db.province_details.find_one({"house":rival["name"],"is_sea":{"$ne":True}})
            if town:
                sites[rival["id"]]=town["id"]
        db.houses.update_one({"id": house["id"]}, {"claims": claims,"fabrications":sites})
        return f"{REASONS[task['cause']]} against {rival['name']} ready. Declare war in Diplomacy."
    if task["kind"] == "subvert":
        target = next((t for t in foreign_targets(house, turn) if t[0]["id"] == task["enemy"]), None)
        if not target or nobles[key]["loyalty"] < SETTLE or target[1]["ruler"] != task["ruler"] or target[2] != task["claimant"]:
            return "The agent lost support or the rival court changed. The operation failed."
        rival, enemy, claimant = target
        adjust(enemy, enemy["ruler"], claimant, -100)
        enemy["plot"] = dict(kind="claim", leader=claimant, start=turn, due=turn+42,
                             evidence=False, sponsor=house["name"])
        message = f"{enemy['people'][claimant]['name']} is challenging the ruler of {rival['name']} with backing from {house['name']}."
        record(enemy, month(date_for(turn)), message)
        save(enemy, month(date_for(turn)))
        return message
    if task["kind"] == "inquire":
        if f.get("plot", {}).get("leader") != key:
            return "No active plot remains to investigate."
        f["plot"]["evidence"] = True
        return f"Evidence gathered against {name}. You can now expose the plot."
    if task["kind"] == "mediate":
        adjust(f, key, other, 25)
        for i in (key, other):
            adjust(f, i, f["ruler"], 8)
        return f"{name} and {nobles[other]['name']} grew closer through mediation."
    adjust(f, key, f["ruler"], 18)
    f.setdefault("resentment", {})[key] = 0
    return f"{name} warmed to the ruler. Resentment cleared."


def advance_intrigue(turn):
    events = []
    now = month(date_for(turn))
    for house in db.houses.find():
        f = db.dynasties.find_one({"_id": house["id"]})
        if not f or f.get("politics_turn", -1) >= turn:
            continue
        local = house.get("owner_id") == PLAYER_ID
        land = holdings(house)
        seat = seat_of(house, land)
        nobles, pressure = court_state(house, f, now, land)
        f["politics_turn"] = turn

        def notify(text, public=False):
            record(f, now, text)
            if local:
                events.append(("alert", f"{house['name']} · {text}",
                               seat["id"] if seat else None))

        if not HOUSE_PLOTS:
            clear_plot_state(f)
        result = finish_scheme(house, f, nobles, turn)
        if result:
            notify(result)
        resentment = f.setdefault("resentment", {})
        for key, person in nobles.items():
            overlooked = (person["claimant"] and not person["factors"]["Heir"]
                          and not person["factors"]["Office"])
            resentment[key] = clamp(resentment.get(key, 0) + (1 if overlooked else -3), 0, 14)
        nobles, pressure = court_state(house, f, now, land)
        plot = f.get("plot")
        if plot:
            key = plot["leader"]
            chief = nobles.get(key)
            if not chief or not seat or (plot["kind"] == "claim" and not chief["claimant"]):
                end_plot(f, turn)
                notify("The conspiracy dissolved as circumstances changed.")
            elif chief["loyalty"] >= SETTLE:
                end_plot(f, turn)
                notify(f"{chief['name']} abandoned the plot after loyalty recovered.")
            elif turn >= plot["due"]:
                message = verdict(house, f, turn, seat, nobles, pressure)
                notify(message, plot["kind"] == "claim")
            elif not local and not plot.get("sponsor") and house.get("treasury", 0) >= 200 and turn >= plot["start"] + 14:
                post_gold(house, -200, f"Plot settlement · {chief['name']}", turn)
                adjust(f, key, f["ruler"], 25)
                end_plot(f, turn)
                notify(f"{chief['name']} accepted a settlement.")
            elif plot["kind"] == "claim" and turn - 7 < plot["due"] - 14 <= turn:
                notify(f"Rebellion! {chief['name']} is gathering militia at {seat['name']}. Battle in 14 days.")
            elif turn - 7 < plot["due"] - 7 <= turn:
                notify(f"Final warning · {chief['name']}'s plot resolves in seven days.")
        elif HOUSE_PLOTS and seat and turn >= f.get("calm_until", 0):
            candidates = [p for p in nobles.values() if p["loyalty"] < PLOT_THRESHOLD
                          and not f["people"][p["id"]]["retired"]]
            if candidates:
                chief = min(candidates, key=lambda p: p["loyalty"])
                claim = chief["claimant"]
                due = turn + (42 if claim else 28)
                f["plot"] = dict(leader=chief["id"], start=turn, due=due,
                                 kind="claim" if claim else "theft", evidence=False)
                goal = "take control of the house" if claim else "embezzle gold"
                notify(f"{chief['name']} is plotting to {goal}. Act before {day_label(due)}.")
        save(f, now)
    return events
