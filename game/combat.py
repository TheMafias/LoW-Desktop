"""Resolve settlement combat by soldier type. Ties favor the garrison."""
from collections import Counter
from math import sqrt

from game.siege import wall_bonus
from game.warfare import capture
from game.calendar import WEEK, day_label
from game.crown import royal_capture
from game.storage import db
from game.world import military_relation
from game.strategy import remember
from game.formations import detach, roster, replace_roster, origins, garrison as garrison_origins, home_update


def strength(force, opposition, units, *, short=None, town=None):
    """Health and effective damage contribute equally on a logarithmic scale."""
    size = sum(opposition.values())
    score = 0
    for uid, count in force.items():
        unit = units.get(uid, units["militia"])
        damage = unit["damage_per_unit"]
        for enemy, n in opposition.items():
            if not n:
                continue
            armor = units.get(enemy, {}).get("resistance") or {}
            if armor.get("type") == unit["damage_type"]:
                damage -= armor["value"] * n / size
        bonus = 0
        if town:
            if unit["unit_type"]=="ranged":
                bonus = wall_bonus(town,True)
            if uid in ("house_spearman","house_pikeman"):
                bonus = 35
        ready=count-.75*min(count,(short or {}).get(uid,0))
        score += ready * (1+bonus/100) * sqrt(unit["hp_per_unit"] * max(1, damage))
    return round(score)


def survivors(force, ratio):
    """Allocate surviving soldiers by largest remainder without creating units."""
    exact = {key: count * ratio for key, count in force.items() if count}
    kept = {key: int(n) for key, n in exact.items()}
    extra = int(sum(exact.values()) + 0.5) - sum(kept.values())
    for key in sorted(exact, key=lambda k: (kept[k] - exact[k], k))[:extra]:
        kept[key] += 1
    return {key: n for key, n in kept.items() if n}


def station(pid, army, force):
    province = db.province_details.find_one({"id": pid})
    if not province or not force:
        return
    if province.get("house") == army["owner_house"]:
        troops = Counter(province.get("units") or {})
        troops.update(force)
        changes = {"units": dict(troops)}
    else:
        guests = [dict(g) for g in province.get("foreign_units") or []]
        for uid, count in force.items():
            for group in guests:
                if group["owner_house"] == army["owner_house"] and group["unit_id"] == uid:
                    group["count"] += count
                    break
            else:
                guests.append(dict(unit_id=uid, count=count, owner_house=army["owner_house"],
                                   owner_id=army["owner_id"]))
        changes = {"foreign_units": guests}
    if army.get("army_name"):
        changes["formations"] = province.get("formations", []) + [detach(army, force)]
    else:
        owner = army["owner_house"]
        pool = garrison_origins(province,owner,roster(province,owner)[1])
        incoming = origins(force,army.get("homes"),army.get("origin_province_id") or pid)
        for uid,towns in incoming.items():
            pool.setdefault(uid,[]).extend(towns)
        changes["garrison_homes"] = home_update(province,owner,pool)
    db.province_details.update_one({"id": pid}, changes)


def relocate(place,owner,pid):
    """Preserve both loose troops and named formations on a forced return."""
    groups,free = roster(place,owner)
    station(pid,dict(owner_house=owner,homes=garrison_origins(place,owner,free)),free)
    for a in groups:
        station(pid,dict(owner_house=owner,army_name=a["name"],army_id=a["id"],homes=a["homes"]),a["force"])


def defense_bonus(house, target):
    capital = house.get("capital_province_id") == target["id"]
    return (10 + wall_bonus(target) + (15 if capital else 0) + (10 if target.get("rockiness", 0) >= 70 else 0)
            + house.get("court", {}).get("marshal", 0))


def divide_survivors(group, force, remaining):
    """Allocate whole units by largest remainder within each troop type."""
    shares = [Counter() for _ in group]
    for uid,count in remaining.items():
        weights = [a["force"].get(uid,0)*count for a in group]
        for share,n in zip(shares,weights):
            share[uid] = n//force[uid]
        extra = count-sum(s[uid] for s in shares)
        for i in sorted(range(len(group)),key=lambda i:-(weights[i]%force[uid]))[:extra]:
            shares[i][uid] += 1
    return [dict(+s) for s in shares]


def battle(army, force, target, fallback, adjacency, units, *, surrender=False, sortie=False, participants=None):
    pid = target["id"]
    place = target.get("name") or pid
    attacker, defender = army["owner_house"], target["house"]
    from game.accords import occupation_guard
    guard,garrison = occupation_guard(target)
    # A transferred occupation may still be defended by the former controller.
    # Keep combat losses and prisoners with the house that owns the troops.
    if guard!=defender and military_relation(attacker,guard)!="war":
        guard,garrison=defender,{}
    house = db.houses.find_one({"name": defender}) or {}
    capital = house.get("capital_province_id") == pid
    bonus = 0 if sortie else defense_bonus(house, target)
    def shortages(key):
        return (db.army_supply.find_one({"_id":key}) or {}).get("short",{})
    attack=sum(strength(a["force"],garrison,units,short=shortages(a.get("army_id")))
               for a in (participants or [dict(army,force=force)]))
    short=Counter(target.get("garrison_short") or {})
    for group in target.get("formations",[]):
        if group["owner_house"]==guard:
            short.update(shortages(group["id"]))
    defense=round(strength(garrison,force,units,short=short,town=None if sortie else target)*(1+bonus/100))
    won = surrender or attack > defense
    ratio = min(attack, defense) / max(1, attack, defense)
    winners = survivors(force if won else garrison, 1 - 0.45 * ratio)
    losers = survivors(garrison if won else force, 0.4 * ratio)
    if surrender:
        winners, losers = force, {}
    group = participants or [dict(army,force=force)]
    shares = divide_survivors(group,force,winners if won else losers)
    original = (target.get("occupation") or {}).get("original", defender)
    liberated = attacker == original
    retreat = db.province_details.find_one({"id": fallback})
    if won:
        remaining = sorted((p for p in db.province_details.find({"house": defender})
                            if p["id"] != pid and not p.get("is_sea") and p["id"] in adjacency),
                           key=lambda p: (-p.get("population", 0), p["id"]))
        retreat = next((p for p in remaining if p["id"] in adjacency[pid]), None)
        if capital:
            db.houses.update_one({"name": defender}, {
                "capital_province_id": remaining[0]["id"] if remaining else None})
        db.province_details.update_one({"id": pid}, {
            "foreign_units":[g for g in target.get("foreign_units") or [] if g["owner_house"]!=guard],
            "formations": replace_roster(target, guard, []),
            "garrison_homes":home_update(target,guard,{}),
            "former_lord": None if liberated else original,
            "house": attacker, "units": {}, "units_state": [], "siege":None, "wall_work":0,
            "occupation":None if liberated else dict(original=original, weeks=0),
            "prosperity": max(-100, target.get("prosperity", 0) - 5)})
        for route in db.player_trade_routes.find({"from": pid}):
            db.player_trade_routes.delete_one({"_id": route["_id"]})
    else:
        db.province_details.update_one({"id":pid}, {"siege":None})
        if guard==defender:
            changes={"units":winners}
        else:
            visitors=[g for g in target["foreign_units"] if g["owner_house"]!=guard]
            guard_id=db.houses.find_one({"name":guard}).get("owner_id")
            visitors.extend(dict(owner_house=guard,owner_id=guard_id,unit_id=u,count=n) for u,n in winners.items())
            changes={"foreign_units":visitors}
        retained,free=roster(dict(target,**changes),guard)
        changes.update(formations=replace_roster(target,guard,retained),
                       garrison_homes=home_update(target,guard,garrison_origins(target,guard,free)))
        db.province_details.update_one({"id":pid},changes)
    if won:
        if guard!=defender:
            retreat=next((p for p in db.province_details.find({"house":guard})
                          if p["id"] in adjacency[pid] and not p.get("is_sea")),None)
        if not retreat:
            losers = {}
        if losers:
            groups,free = roster(target,guard)
            homes = garrison_origins(target,guard,free)
            for group_army in groups:
                for uid,towns in group_army["homes"].items():
                    homes.setdefault(uid,[]).extend(towns)
            station(retreat["id"], {"owner_house":guard,"homes":homes}, losers)
    for member,share in zip(group,shares):
        if not share:
            continue
        owner = member["owner_house"]
        if won and (owner==attacker or military_relation(owner,attacker) in ("ally","vassal")):
            destination = pid
        else:
            destination = member["route"][-2] if participants else fallback
            home = db.province_details.find_one({"id":destination})
            if not home or military_relation(owner,home.get("house")) not in ("self","ally","vassal"):
                home = db.province_details.find_one({"house":owner,"is_sea":{"$ne":True}})
                if not home:
                    share.clear()
                    continue
                destination = home["id"]
        station(destination,member,share)
        if participants:
            member["after_battle"] = destination
    if not won:
        losers = dict(sum(map(Counter,shares),Counter()))
    left, right = (winners, losers) if won else (losers, winners)
    lost_a = sum(force.values()) - sum(left.values())
    lost_d = sum(garrison.values()) - sum(right.values())
    turn = (db.campaign.find_one() or {}).get("turn", 0) + WEEK
    if won:
        prisoners = capture(attacker,guard,garrison,losers,turn,surrender)
    else:
        prisoners = Counter()
        for member,share in zip(group,shares):
            prisoners.update(capture(guard,member["owner_house"],member["force"],share,turn,False))
        prisoners = dict(prisoners)
    losses = Counter()
    for member,share in zip(group,shares):
        losses[member["owner_house"]] += sum(member["force"].values())-sum(share.values())
    report = dict(attacker_losses=dict(losses), prisoners=prisoners, date=day_label(turn), province=pid, place=place, attacker=attacker,
                  attackers=list(dict.fromkeys(a["owner_house"] for a in group)),
                  defender=guard, controller=defender, attack=attack, defense=defense, bonus=bonus, won=won,
                  attacking=force, defending=garrison, lost_a=lost_a, lost_d=lost_d,
                  surrender=surrender, sortie=sortie, retreat=retreat.get("name") if losers else None, fled=losers)
    if won:
        remember(defender,attacker,"Seized territory",-50,turn,1040,True,pid,public=True)
    db.battles.insert_one(dict(report, turn=turn))
    outcome = f"{attacker} captured {place}" if won else f"{defender} held {place}"
    if won:
        if liberated:
            outcome = f"{attacker} liberated {place}"
            if not (db.houses.find_one({"name":attacker}) or {}).get("capital_province_id"):
                db.houses.update_one({"name":attacker}, {"capital_province_id":pid})
        elif surrender:
            outcome = f"{place} surrendered to {attacker}"
        else:
            outcome += " · Occupation began"
        succession = royal_capture(house, attacker, capital, not remaining, turn)
        if succession:
            outcome += " · " + succession
    if prisoners:
        outcome += f" · {sum(prisoners.values())} captured"
    return won, f"{outcome} · Losses: {attacker} {lost_a}, {defender} {lost_d}"
