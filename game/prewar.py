"""An offensive commitment is private until the final week's ultimatum."""
from collections import Counter
from math import ceil

from game import camps, command_risk, conflicts, envoys, garrisons, march_supply, travel
from game.calendar import WEEK
from game.front_power import arrival
from game.combat import strength, defense_bonus
from game.storage import db
from game.supply_range import CARRY, protected_stock


def expected_guard(target):
    # A threatened settlement can raise a levy before an attacker arrives.
    guard=Counter(target.get("units") or {})
    if not target.get("levy_owner") and not target.get("hunger_weeks"):
        guard["levy"]+=min(100,int(target.get("population",0))//10)
    return guard


def objective(owner, enemy, towns, land, graph, plan, units, intel, loot, locked=None):
    """Rank border attacks by what can actually assemble on connected friendly land."""
    reports = plan["assessment"]["towns"]
    owned = {p["id"]:p for p in towns if not p.get("occupation") and not p.get("siege")}
    choices = []
    for base, town in owned.items():
        if locked and locked["base"] != base:
            continue
        for pid in sorted(graph[base]):
            if land[pid]["house"] != enemy["name"] or (locked and locked["target"] != pid):
                continue
            target = intel.town(owner,land[pid])
            if target.get("siege") or target.get("occupation"):
                continue
            guard = target.get("units") or {}
            local = garrisons.available(town,reports[base],domestic=True)
            pool = Counter(local)
            queue = [base]
            for here in queue:
                for src in sorted(graph[here]):
                    if src in owned and src not in queue:
                        queue.append(src)
                        pool.update(garrisons.available(owned[src],reports[src],domestic=True))
            # A recruitable shortfall can be filled during staging. Do not
            # reject a viable target solely because its levy is still at home.
            defense = strength(guard,pool,units,town=target)*(1+defense_bonus(enemy,target)/100)
            power = strength(pool,guard,units)
            if not locked and not command_risk.willing(power,defense,plan["traits"]):
                continue
            guard=expected_guard(target)
            defense=strength(guard,pool,units,town=target)*(1+defense_bonus(enemy,target)/100)
            power=strength(pool,guard,units)
            threshold = command_risk.profile(plan["traits"])[1]/100
            required = max(1,ceil(sum(pool.values())*defense*threshold/max(1,power)))
            value,good = loot(owner,target)
            if plan.get("distress_weeks",0)>=3 and good not in {r["good"] for r in plan["relief"]}:
                continue
            choices.append((value, sum(local.values())-required, base, pid, required))
    if choices:
        value,_,base,pid,required = max(choices)
        return dict(base=base,target=pid,enemy=enemy["name"],required=required,value=value)


def camp(order,owner):
    return dict(_id="prepare-"+owner,leader=owner,path=[order["base"]])


def seek_support(order,owner,forecasts,houses,plans,enemies,turn):
    """Ask nearby AI partners for conditional support. Nobody joins before war."""
    enemy = order["enemy"]
    support = forecasts.support(owner,enemy,True)
    # Volunteers use the same envoy terms but only count mobile forces in reach.
    times = forecasts.distances(enemy)
    for guest in sorted(forecasts.contacts[owner]):
        if (guest in support or guest==enemy or guest not in plans
                or guest in forecasts.allies[enemy] or enemy in forecasts.marriages[guest]):
            continue
        projected = sum(power*arrival(times[pid]) for pid,power in forecasts.estimate(owner,guest,True)
                        if times.get(pid,99)<=CARRY)
        if projected:
            support[guest] = projected*.5
    pledged = {(h.get("preparation") or {}).get("pledge",{}).get("recipient") for h in houses.values()}
    for guest in sorted(support,key=lambda n:(-support[n],n)):
        if guest in pledged:
            continue
        if (guest not in plans or enemies[guest] or forecasts.busy(guest) or houses[guest].get("preparation")
                or houses[guest].get("revolt_due") or guest in forecasts.allies[enemy]
                or plans[guest].get("emergency")):
            continue
        kind = "call" if envoys.binding(owner,guest,enemy) else "assist"
        offer = dict(actor=owner,recipient=guest,third=enemy,kind=kind,amount=0,good="Gold",weekly=False)
        offer["proposed_goal"]=order["aim"]
        margin = envoys.evaluate(offer)
        if margin < 0:
            spare = houses[owner].get("treasury",0)-plans[owner]["budget"].get("reserve",0)
            offer["amount"] = ceil(-margin*14)
            if offer["amount"] > spare*.2 or envoys.evaluate(offer)<0:
                continue
        order["pledge"] = offer
        order["pledged_at"] = turn
        break


def honor(order,turn,players):
    offer = order.get("pledge")
    if not offer:
        return
    a,b,c = offer["actor"],offer["recipient"],offer["third"]
    if b in players or db.house_relations.read(house=b,relation="war") or not conflicts.can_invite(b,a,c,turn):
        return
    if (db.houses.read(name=b) or {}).get("preparation") or envoys.evaluate(offer)<0:
        return
    try:
        envoys.decide(dict(offer,since=turn),True,turn)
    except ValueError:
        return
    conflicts.invited(b,a,c)
    return b


def review(order,owner,enemy,plan,land,units,intel,turn):
    """Recalculate from the current garrison, observed defense and local supplies."""
    base,pid = order["base"],order["target"]
    town = land[base]
    report = plan["assessment"]["towns"][base]
    force = garrisons.available(town,report,campaign=True)
    target = intel.town(owner,land[pid])
    guard = expected_guard(target)
    for column in intel.orders(owner):
        if (column["owner_house"]==enemy["name"] and not column.get("attack")
                and column.get("destination_province_id")==pid):
            guard[column["unit_id"]] += column["count"]
    defense = strength(guard,force,units,town=target)*(1+defense_bonus(enemy,target)/100)
    attack = strength(force,guard,units)
    weeks = travel.cost(target)+ (2 if target.get("walls") else 0)
    order.pop("force",None)
    if attack>order.get("peak",0):
        order.update(last_progress=turn,peak=attack)
    order.update(observed=turn,defense=round(defense),attack=round(attack),troops=sum(force.values()),weeks=weeks)
    if not command_risk.willing(attack,defense,plan["traits"]):
        return "Assembling troops"
    # The war reserve is spendable by this army. Preserve civilian reserves.
    civilian = dict(report,targets={g:protected_stock(report,g) for g in report["targets"]})
    if weeks>CARRY or garrisons.supply_problem(civilian,force,units,weeks,existing=True):
        return "Stockpiling provisions"
    for good,n in march_supply.upkeep(force,units).items():
        spare = town["stockpiles"].get(good,0)-protected_stock(report,good)
        if spare<weeks*n:
            return "Stockpiling "+good
    if turn-order["started"] < order["lead"]*WEEK:
        return "Scouting and coordinating"
    order["force"]=force
    return "Ready"
