"""Prepare the live map and its management panels from one world snapshot."""
from game import travel, visibility
import math
import os
from collections import Counter
from flask import request, g as flask_g, has_request_context, current_app
from game import storehouse
from game.bulletin import bulletin
from game.calendar import WEEK, day_label, date_for, weather
from game.dynasty import LAWS, MATCHES, POSTS, SKILLS, age, head, month, succession
from game.diplomacy import REASONS, grounds, profile, treaty, war_options
from game.orders import RECRUITS_PER_UNIT
from game.crown import REBELLIONS
from game.contacts import audience, circles
from game import conflicts
from game.edicts import pending_decree, awaiting, disputes, reactions, reactions_text, subjects
from game.economy import (
    dismantle_weeks, RECIPES, ResourceLedger, normalize_resource_key, build_building_index, calculate_population_growth, calculate_stability,
    STABILITY_PER_UNIT, stability_factors, calculate_prosperity_gain_per_tick, normalize_building_states,
)
from game.engine import weekly_flows, town_temperature
from game.combat import defense_bonus
from game.warfare import front, cost
from game.siege import WALLS, HOLD, wall_bonus, participants as siege_members
from game.economy import calculate_population_capacity, workforce
from game.player import PLAYER_ID
from game.intrigue import scheme_targets, foreign_targets, SCHEMES, court_state, discontent, seat_of, uprising, PLOT_THRESHOLD, SETTLE
from game.military import armies
from game.formations import roster
from game.caravans import UNITS_PER_MOUNT, mount_cost, roads, freight_plan
from game.logistics import Logistics
from game.world import build_land_only_path, military_relation, departure_limit
from game import naval
from game.rules import load_buildings, load_schema_defaults
from game.storage import db
from game.specialization import industrial_factor
from game.treasury import wage_points, SOLDIER_WEEKS, statement, weekly_tax, installments, taxable_base
from game.trade import current_market
from game.world import isolated_holdings, find_province_distance, get_house_relation
from helpers.units_helper import load_all_units


PANELS = {
    "intrigue": "Intrigue", "dynasty": "House court", "family": "Noble family", "succession": "Succession",
    "map": "Map", "economy": "Economy", "build": "Construction", "military": "Military", "army": "Army",
    "trade": "Trade", "diplomacy": "Diplomacy", "orders": "Orders", "events": "Notifications",
    "province": "Province",
}


def building_yield(building):
    if building.get("class") == "road":
        return "Saves 1 movement point when entering by land, including for enemy armies."
    if building.get("class") == "port":
        return f"Build trade ships and warships · Opens sea routes · +{storehouse.PER_TIER:,} shared storage"
    benefits = building["benefits"]
    for source, product, raw, finished in RECIPES:
        rate = benefits.get(f"{raw}_to_{finished}_rate")
        if rate:
            limit = benefits[f"max_{raw}_input_per_tick"]
            return f"Full week at capacity · {limit} {source} → {math.floor(limit * rate)} {product}"
    for key, amount in benefits.items():
        if key.endswith("_production"):
            return f"Base output · {amount} {normalize_resource_key(key.removesuffix('_production'))} per week"
        if key == "population_capacity":
            return f"Housing for {amount:,} residents · {building['tier'] * storehouse.PER_TIER:,} shared storage"
        if key == "unit_capacity":
            return f"Room for {amount:,} units"
    return ""


def map_insights(index, houses, controlled, units, moving, turn):
    """Expose public house relations and the forces actually present at each location."""
    housing_tiers = {b["name"]: b["tier"] for b in load_buildings() if b.get("class") == "housing"}
    by_name = {h["name"]: h for h in houses}
    by_id = {h["id"]: h for h in houses}
    for h in houses:
        h["liege"] = by_id.get(h.get("overlord_id"),{}).get("name")
    own = {h["name"] for h in controlled}
    relations = list(db.house_relations.find())
    # Military ties are public. Passage rights alone do not make a house an ally.
    allies = {name:set() for name in by_name}
    enemies = {name:set() for name in by_name}
    def link(group, names):
        members=set(names) & by_name.keys()
        for member in members:
            group[member].update(members-{member})
    for r in relations:
        if r.get("relation") in ("ally","war"):
            link(enemies if r["relation"]=="war" else allies,(r["house"],r["target_house"]))
    for marriage in db.marriages.find():
        if marriage.get("pact") in ("mutual","defensive","offensive"):
            link(allies,marriage["pair"])
    for war in db.war_sides.find():
        for side in war["sides"]:
            link(allies,side)
    from game.strategy import feelings, opinion_factors
    plans = {p["_id"]:p for p in db.strategies.find()}
    from game.ambitions import personality
    from game.dynasty import age, head, month
    from game.calendar import date_for
    now = month(date_for(turn))
    families = {f["_id"]:f for f in db.dynasties.find()}
    politics = {}
    for name, h in by_name.items():
        ties = [get_house_relation(local, name) for local in own]
        stance = ("own" if name in own else "enemy" if "war" in ties else
                  "ally" if "ally" in ties or "vassal" in ties else "neutral")
        links = [r for r in relations if r["house"] == name]
        info = dict(stance=stance, region=h.get("region"), rank=h.get("rank"), dues=h.get("dues",20), liege=h["liege"], royal=h.get("royal", False), ruler=h.get("ruler_name"),
                    heir=h.get("heir_name"), style=profile(h) if name not in own else None,
                    seat=index.get(h.get("capital_province_id"), {}).get("name"),
                    allies=[r["target_house"] for r in links if r.get("relation") == "ally"],
                    wars=[r["target_house"] for r in links if r.get("relation") == "war"],
                    military_allies=sorted(allies[name]-enemies[name]),
                    military_enemies=sorted(enemies[name]))
        if not info["royal"]:
            info["allegiance"] = h.get("allegiance")
            if h.get("rank")=="Minor lord":
                info["warden_allegiance"] = h.get("warden_allegiance",h.get("allegiance"))
        if h.get("revolt_due"):
            info["revolt"] = day_label(h["revolt_due"])
        if h.get("warning"):
            info["warning"] = h["warning"]

        # Re-evaluate current memories even between AI council meetings.
        traits = dict(pride=50, honor=50, vengefulness=50)
        plan = plans.get(h["id"], {})
        family = families.get(h["id"])
        acting = head(family,now) if family else None
        if acting:
            traits.update(acting.get("traits",{}))
        if acting and "ambition" in traits:
            sovereign = family["people"][family["ruler"]]
            info.update(personality=" · ".join(personality(traits)),age=age(sovereign,now),
                        reign=max(0,(now-family["reigns"][-1]["start"])//12),
                        regent=acting["name"] if acting!=sovereign else None)
            # Reveal conduct, never the private goal, candidate targets or calculations.
            interests = []
            if info["wars"]:
                interests.append("At war")
            if h.get("petition"):
                interests.append("Petitioning the Crown")
            towns = [p for p in index.values() if p.get("house")==name]
            if any(p.get("shipbuilding") or p.get("fleet") for p in towns):
                interests.append("Maritime power")
            if any(p.get("units_state") for p in towns):
                interests.append("Recruiting soldiers")
            if any(s.get("status") in ("construction","upgrading") for p in towns for s in p.get("buildings_state",[])):
                interests.append("Developing settlements")
            info["activity"] = " · ".join(interests[:2]) or "No visible preparations"
        memories = feelings(h, traits, turn, [p for p in index.values() if p.get("house")==name], persist=False)
        views = info["views"] = {}
        for other in set(info["allies"] + info["wars"]) | {m["other"] for m in memories}:
            events = [m for m in memories if m["other"] == other and m["value"]]
            factors = opinion_factors([m["value"] for m in events], traits["pride"],
                                      other in info["allies"], other in info["wars"])
            views[other] = dict(score=max(-100,min(100,sum(factors.values()))),
                                factors={k:v for k,v in factors.items() if v},
                                memories=[m["event"] for m in events])
        h["public_profile"] = info
        if controlled:
            observer = controlled[0]["name"]
            h["attitude"] = plan.get("views",{}).get(observer,{}) if plan.get("ruler")==h.get("ruler_id") else {}
            h["recent"] = [m for m in memories if m["other"]==observer and m["value"]][:5]
            h["opinion"] = views.get(observer,{}).get("score",0)
        politics[name] = info

    from game.combat import strength
    from game.conflicts import forces as realm_forces
    house_forces = realm_forces(index.values(), moving)
    for name, info in politics.items():
        force = house_forces[name]
        info.update(military_strength=strength(force, {}, units), unit_count=sum(force.values()))

    moving_here = {}
    for stack in moving:
        pid = stack["route"][-1] if stack.get("besieging") else stack.get("current_province_id")
        moving_here.setdefault(pid, []).append(stack)
    for pid, p in index.items():
        name = p.get("house")
        p["politics"] = politics.get(name, {"stance": "neutral"})
        p["house_color"] = by_name.get(name, {}).get("color")
        if p.get("is_sea"):
            continue
        p["housing"] = calculate_population_capacity(p)
        p["housing_tier"] = max((housing_tiers.get(b["name"], 0) for b in normalize_building_states(p)
                                 if b["status"] not in ("construction","dismantling")), default=0)
        labor = workforce(p)
        p["workers"] = round(labor["available"])
        p["jobs"] = labor["jobs"]
        p["defense"] = defense_bonus(by_name.get(name, {}), p)
        groups = Counter()
        for uid, count in (p.get("units") or {}).items():
            groups[(name, uid, "Garrison")] += count
        for kind, stacks in (("Visiting", p.get("foreign_units") or []), ("Marching", moving_here.get(pid, []))):
            for stack in stacks:
                groups[(stack.get("owner_house"), stack.get("unit_id"), "Besieging" if stack.get("besieging") else kind)] += stack.get("count", 0)
        forces = [dict(house=owner, unit=units.get(uid, {}).get("name", uid), count=count, kind=kind,
                       stance=politics.get(owner, {}).get("stance", "neutral"))
                  for (owner, uid, kind), count in groups.items() if count > 0]
        p["forces"] = forces
        p["present"] = sum(row["count"] for row in forces)
        sides = {row["stance"] for row in forces}
        p["force_side"] = next((s for s in ("enemy", "own", "ally", "neutral") if s in sides), "empty")

def deferred_upgrade(item, upgrade, current, town, logistics, freight, flows):
    def render():
        b = dict(item)
        from copy import deepcopy
        upgrade_forecast(b, upgrade, current, town, deepcopy(logistics, {id(logistics._roads): logistics._roads}) if getattr(logistics, "_roads", None) else deepcopy(logistics), freight, flows)
        labor = flows["labor"]
        return current_app.jinja_env.get_template("upgrade_tip.html").render(
            b=b, focus=town, labor=labor, spare=labor["available"]-labor["jobs"],
            number=lambda n: "{:,.0f}".format(n or 0))
    return render


def upgrade_forecast(item,upgrade,current,focus,logistics,freight,flows):
    # Use the same local production, workshop and garrison calculations
    # as the weekly tick, before surplus is exported or discarded.
    def preview(done):
        changed = dict(name=upgrade["name"],status="finished") if done else dict(name=item["name"],status="upgrading")
        states = [changed if b["name"]==item["name"] else b for b in normalize_building_states(focus)]
        town = dict(focus,buildings_state=states)
        return next(weekly_flows([town],logistics=logistics,freight=freight))[2]
    during,after = preview(False),preview(True)
    before = flows["before_storage"]
    def costs_for(b,key):
        return Counter({normalize_resource_key(k):n for k,n in b.get(key,{}).items() if n})
    cost = costs_for(upgrade,"building_cost_per_tick")
    old,new = costs_for(current,"upkeep"),costs_for(upgrade,"upkeep")
    missing = during["funding"].get(item["name"],{})
    item["construction"] = []
    item["running"] = []
    for g in sorted(set(cost)|set(before)|set(after["before_storage"])):
        now = before.get(g,0)
        build = during["before_storage"].get(g,0)-(cost[g] if missing else 0)
        future = after["before_storage"].get(g,0)
        if cost[g] or build!=now:
            item["construction"].append(dict(good=g,charge=cost[g],before=now,net=build,
                ok=g not in missing and focus["stockpiles"].get(g,0)+build*upgrade["building_time_ticks"]>=0))
        if old[g] or new[g] or now!=future:
            item["running"].append(dict(good=g,old=old[g],charge=new[g],before=now,net=future,ok=future>=0))


def agreement_exports(agreements, due, index, houses, names):
    """Signed cargo is charged after the resource tick. Imports enter via freight on arrival."""
    from game.deals import valid
    from game.trade_terms import expiry, bills
    exports = {}
    owners = {h["name"]: h for h in houses}
    for deal in agreements:
        if deal["sender"] not in names and deal["receiver"] not in names:
            continue
        if due >= expiry(deal):
            deal = deal.get("successor")
            if not deal or not deal.get("signed"):
                continue
        elif deal["next_due"] > due:
            continue
        if not valid(deal, index, owners):
            continue
        for pid in (deal["origin"], deal["destination"]):
            if not index[pid]["owned"]:
                continue
            dest = deal["destination"] if pid == deal["origin"] else deal["origin"]
            other = index[dest]
            label = f"{other['house']} · {other['name']}"
            costs = {g:n for (src,g),n in bills(deal).items() if src == pid}
            if costs:
                exports.setdefault(pid, []).append((label,costs,deal.get("_id")))
    return exports


def reserve_projection(p, flows, net, routes, exports, trace):
    # Preserve the raw tick for stability, construction and the separate depletion model.
    projected = dict(net)
    entries = {}
    def line(good, label, amount):
        if amount:
            entries.setdefault(good, []).append((label, amount))
    for good,label,amount in routes:
        line(good,label,amount)
    storage = flows["storage"]
    for field,label in (("lost","Storage overflow"),("removed","Over limit · discarded")):
        for good,n in storage[field].items():
            line(good,label,-n)
    for trip in storage.get("shipments",()):
        line(trip["resource"],"Auto-send excess",-trip["amount"])
        line("Mounts","Auto-send transport",-trip["mounts"])
    p["unfilled"] = max(0,-((p.get("stockpiles") or {}).get("Food",0)+net.get("Food",0)))
    if p["unfilled"]:
        projected["Food"] = projected.get("Food",0)+p["unfilled"]
        line("Food","Unfilled rations",p["unfilled"])
        if trace:
            trace.add("Food","Unfilled rations",p["unfilled"])
    # A shipment cannot depart partially or spend the same mounts twice.
    available = Counter(p.get("stockpiles") or {})
    available.update(projected)
    p["scheduled_exports"] = []
    for partner,costs,deal_id in exports:
        blocked = any(available[g] < n for g,n in costs.items())
        if not blocked:
            p["scheduled_exports"].append(deal_id)
        for good,n in costs.items():
            prefix = "Agreement"
            if good == "Mounts" and len(costs)>1:
                prefix = "Agreement incl. transport"
            label = prefix + " → " + partner
            if blocked:
                note = "Insufficient stock or transport · " + label
                entries.setdefault(good, []).append((note,0))
                if trace:
                    trace.notes[good] = note
                continue
            available[good] -= n
            projected[good] = projected.get(good,0)-n
            line(good,label,-n)
            if trace:
                trace.add(good,label,-n)
    if p.get("shipbuilding") and not p.get("siege") and not p.get("occupation"):
        for job,due,short in naval.shipyard_plan(p,available):
            if short:
                continue
            label = "Construction · " + naval.SHIPS[job["kind"]]["name"]
            for good,n in due.items():
                projected[good] = projected.get(good,0)-n
                line(good,label,-n)
                if trace:
                    trace.add(good,label,-n)
    for good,n in projected.items():
        other = n-flows["production"].get(good,0)+flows["consumption"].get(good,0)
        other -= sum(v for _,v in entries.get(good,()))
        if abs(other)>1e-8:
            line(good,"Other adjustments",other)
    return projected, entries


def trade_previews(data, index, arrivals, turn):
    """Credit only the old installments already counted in the selected town's forecast."""
    from game import trade_terms
    from game.deals import road, embargoes
    active = {d["_id"]:d for d in data["agreements"]}
    gold = data["gold"]["estimate"] - data["gold"]["due"]
    for d in active.values():
        if d["next_due"] <= turn+WEEK < trade_terms.expiry(d):
            gold += d.get("gold",0) * (1 if index[d["origin"]]["owned"] else -1)
    data["trade_gold_rate"] = gold
    data["units_per_mount"] = UNITS_PER_MOUNT
    if not data["offers"]:
        return
    graph, sea = roads(index)
    wars = embargoes()
    from game.deals import outlook,trading_outlook
    from game.trade_terms import allocate
    needs,spare=outlook({pid:p for pid,p in index.items() if not p.get("is_sea")},turn)
    allocate({},spare,list(db.trade_agreements.find()))
    for offer in data["offers"]:
        if data.get("merchants"):
            offer["market"]=trading_outlook(offer,index,data["merchants"],spare,needs,turn)
        selling = index[offer["origin"]]["owned"]
        home = offer["origin" if selling else "destination"]
        partner = offer["destination" if selling else "origin"]
        sea_towns = []
        for pid,town in data["trade_reserves"].items():
            if pid == home:
                voyage = offer.get("ships")
            else:
                src,dst = (pid,partner) if selling else (partner,pid)
                voyage = not road(index,graph,sea,src,dst,wars)
            if voyage:
                sea_towns.append(pid)
        old = active.get(offer.get("renewal") or offer.get("amends"))
        preview = offer["preview"] = dict(sea=sea_towns, prior={}, home=home)
        if not old:
            continue
        pid = old["origin" if selling else "destination"]
        preview["home"] = pid
        prior = Counter()
        if old["_id"] in index[pid]["scheduled_exports"]:
            for (src,g),amount in trade_terms.bills(old).items():
                if src==pid:
                    prior[g] -= amount
        if old["next_due"] <= turn+WEEK < trade_terms.expiry(old) and old.get("gold"):
            prior["Gold"] = old["gold"] * (1 if selling else -1)
        for src,dst,g,n in trade_terms.goods(old):
            if dst==pid:
                received = sum(t["amount"] for t in arrivals if "deal_gold" in t and t["origin"]==src and
                               t["destination"]==dst and t["resource"]==g)
                prior[g] += min(n,received)
        preview["prior"] = dict(prior)


# Keep simulation histories and management records in their own panels.
# Apply fog first, then remove fields the interactive canvas never consumes.
_CHART_OMIT = frozenset({
    "accounts", "garrison_homes", "recruit_towns", "buildings_state", "buildings",
    "storage_policy", "limits", "resources", "net", "exports", "export_status",
    "formations", "foreign_units", "shipbuilding", "industrial_reserve",
})


def realm_context(world, provinces):
    houses = list(db.houses.find({}))
    controlled = [h for h in houses if h.get("owner_id") == PLAYER_ID]
    names = {h["name"] for h in controlled}
    king = next((h for h in houses if h.get("royal")), None)
    wardens = {h.get("capital_province_id") for h in houses if h.get("rank") == "Warden"}
    capitals = {h.get("capital_province_id") for h in houses}
    player = controlled[0] if controlled else None
    owned = []
    index = {}
    coast = naval.coastline()
    for province in provinces:
        province["dirt_road"] = travel.has_road(province)
        province["entry_cost"] = travel.cost(province)
        province["coastal"] = province["id"] in coast
        province["port"] = province["coastal"] and naval.ready(province)
        pid = province["id"]
        province["owned"] = province.get("house") in names
        province["capital"] = pid in capitals
        province["warden_seat"] = pid in wardens
        province["royal_seat"] = bool(king and pid == king.get("capital_province_id"))
        province["soldiers"] = sum((province.get("units") or {}).values())
        index[pid] = province
        if province["owned"]:
            owned.append(province)

    owned.sort(key=lambda p: (not p["capital"], p["name"]))
    selected = index.get(request.args.get("province"))
    panel = request.args.get("panel", "map")
    if panel not in PANELS or (panel == "province" and not selected):
        panel = "map"
    if panel == "map":
        selected = None
    foreign = (panel=="province" and player and selected and not selected["owned"]
               and not selected.get("is_sea") and selected.get("house"))
    focus = selected if selected and selected["owned"] else next(iter(owned), None)
    totals, balance, production, use = Counter(), Counter(), Counter(), Counter()
    info = db.campaign.find_one({"_id":"info"})
    turn = info["turn"]
    tax_year = date_for(turn+WEEK).year
    tax_estimates = []
    owners = {h["name"]: h for h in controlled}
    settlement_flows = []
    local = {}
    risks = []
    critical_goods = set()
    ledger = ResourceLedger() if focus and panel in ("province", "trade", "economy", "build", "military") else None
    settlements = [p for p in provinces if not p.get("is_sea")]
    from game.economy import administration, unrest_loss
    administration(provinces,houses)
    cache = flask_g.get("panels") if has_request_context() else None
    # Freight also updates threats, cargo reservations and military supply.
    # Keep those effects together and bind each copy to this panel's towns.
    from copy import copy, deepcopy
    market = current_market()
    if cache is None or cache.economy is None:
        logistics = Logistics(index)
        arrivals = []
        freight = freight_plan(market, logistics=logistics, arrivals=arrivals)
        logistics.plan(freight)
        books = {p["id"]: ResourceLedger() for p in owned if not p.get("is_sea")}
        projections = {p["id"]: (effects, flows, net) for p,effects,flows,net in
                       weekly_flows(settlements, ledgers=books, logistics=logistics,
                                    freight=freight, temperature=weather(turn+WEEK)[3])}
        if cache is not None:
            cache.economy = (logistics, freight, arrivals, projections, books)
    else:
        base, freight, arrivals, projections, books = cache.economy
        # Planning is complete. Panels only read the freight and supply network.
        # Keep the town bindings and mutable lookup maps local to this request.
        logistics = copy(base)
        logistics.places = index
        logistics.relations = base.relations.copy()
        logistics.freight_to = base.freight_to.copy()
    if ledger is not None:
        ledger = deepcopy(books.get(focus["id"], ledger))
    capitals_by_house = {h["name"]:h.get("capital_province_id") for h in houses}
    isolated = isolated_holdings(logistics.graph, provinces, capitals_by_house)
    sea = {p["id"]:bool(p.get("is_sea")) for p in provinces}
    from game.shortages import forecast as depletion, severity
    from game.provisions import forecast as seasons
    from game.trade_terms import obligations
    agreements = list(db.trade_agreements.find())
    obligations_by_town=obligations(agreements)
    exports = agreement_exports(agreements,turn+WEEK,index,houses,names)
    next_temp = weather(turn+WEEK)[3]
    if selected:
        selected["global_temp"] = weather(turn)[3]
        selected["next_temp"] = town_temperature(selected,next_temp)
    temperatures=seasons(weeks=52)
    issues={}
    for p in settlements:
        pid = p["id"]
        effects, flows, net = projections[pid]
        if cache is not None and pid in cache.metrics:
            p.update(cache.metrics[pid])
        else:
            distance = find_province_distance(world, pid, capitals_by_house.get(p.get("house")), sea, adjacency=logistics.graph)
            p["isolated"] = pid in isolated
            p["stability"] = calculate_stability(p, distance, net, p["isolated"])
            p["factors"] = stability_factors(p, distance, net, p["isolated"])
            p["unrest_tax"] = int(100*unrest_loss(p["stability"]))
            p["growth"] = calculate_population_growth(p)
            p["prospect"] = (calculate_prosperity_gain_per_tick(p, p["stability"], flows)
                             + market.get("prosperity_totals", {}).get(pid, 0))
            p["net"] = net
            p["stored"] = storehouse.used(p.get("stockpiles") or {})
            p["storage_capacity"] = storehouse.capacity(p)
            p["limits"] = storehouse.policy(p)
            p["exports"] = storehouse.excess_rules(p)
            p["export_status"] = flows["storage"].get("export_status",{})
            p["overflow"] = sum(flows["storage"]["lost"].values())
            if cache is not None:
                cache.metrics[pid] = {k:p[k] for k in (
                    "isolated", "stability", "factors", "unrest_tax", "growth", "prospect",
                    "net", "stored", "storage_capacity", "limits", "exports", "export_status", "overflow")}
        if not p["owned"]:
            continue
        stock = p.get("stockpiles") or {}
        p["net"], entries = reserve_projection(p,flows,net,freight[1].get(pid,()),
            exports.get(pid,()),ledger if p is focus else None)
        remaining=p["remaining"]=depletion(dict(p,temperature=town_temperature(p,next_temp)),effects,flows,net,temperatures,logistics.freight_to[pid],
            obligations_by_town.get(pid,{}),freight[1].get(pid,()))
        # Keep the full forecast in Province, but only notify within a year.
        for key,change in p["net"].items():
            if change < 0 and stock.get(key,0) <= 0:
                remaining[key] = 0
        critical = {key:weeks for key,weeks in remaining.items() if weeks<=10}
        settlement_flows.append(dict(name=p["name"], stock=stock, made=flows["production"],
                                     used=flows["consumption"], net=p["net"], entries=entries, critical=critical))
        critical_goods.update(critical)
        warnings = {key:weeks for key,weeks in remaining.items() if weeks<=52}
        if warnings:
            labels=[]
            for key,weeks in sorted(warnings.items(),key=lambda r:r[1]):
                risks.append(dict(name=p["name"],id=pid,resource=key,weeks=weeks))
                labels.append(key+(" · "+str(weeks)+"w" if weeks else " · depleted"))
            issues["stock-"+pid]=dict(category="economy",province=pid,destination="province",
                severity=severity(min(warnings.values())),message=p["name"]+" · "+" / ".join(labels))
        house = owners[p["house"]]
        steward = house.get("court", {}).get("steward", 0)
        trade = freight[0].get(p["id"],{})
        taxable = taxable_base(p,trade,market)
        if not p.get("is_sea"):
            rate,estimate,_ = weekly_tax(p,taxable,steward,tax_year)
            tax_estimates.append(dict(pid=p["id"], name=p["name"], rate=rate, estimate=estimate))
        if p is focus and panel in ("province", "economy", "build","trade","military"):
            local = dict(labor=flows["labor"], housing=effects["benefits"].get("population_capacity", 0),
                         stability_per_unit=STABILITY_PER_UNIT, industrial=industrial_factor(p),
                         growth=p["growth"], stability=p["stability"], max_departures=departure_limit(p["population"]),
                         flows=flows, trade=trade, weekly_estimate=estimate, divisor=10*installments(tax_year), taxable=max(0,taxable) * (1 + steward/100) * (1-p["unrest_tax"]/100) * industrial_factor(p))
        p["capacity"] = int(effects["benefits"].get("unit_capacity", 0))
        p["training"] = sum(q.get("count", 0) for q in p.get("units_state", []))
        totals.update(p.get("stockpiles") or {})
        balance.update(p["net"])
        production.update(flows["production"])
        use.update(flows["consumption"])

    units = load_all_units()
    moving = list(db.unit_movements.find({"status": "moving"}))
    moves = [m for m in moving if m.get("owner_id") == PLAYER_ID]
    marching = list(armies([m for m in moving if m.get("route")], units))
    columns = [c for c in marching if c.get("owner_id") == PLAYER_ID]
    visible, scouts = visibility.sight(names,index,logistics.graph,coast,
                                       logistics.armies.values(),db.war_sides.snapshot())
    incoming = [c for c in marching if c.get("owner_id") != PLAYER_ID
                and c["current_province_id"] in visible
                and c.get("attack") and c.get("target_house") in names
                and index.get(c.get("destination_province_id"), {}).get("owned")
                and get_house_relation(c["owner_house"], c["target_house"]) == "war"]
    stationed = sum(p["soldiers"] for p in owned)
    away = sum(unit.get("count", 0) for p in provinces for unit in p.get("foreign_units", [])
               if unit.get("owner_id") == PLAYER_ID)
    army = stationed + away + sum(m["count"] for m in moves)
    deployment = []
    for p in provinces:
        force = Counter(p.get("units") or {}) if p["owned"] else Counter()
        for g in p.get("foreign_units") or []:
            if g.get("owner_id") == PLAYER_ID:
                force[g["unit_id"]] += g["count"]
        if sum(force.values()):
            deployment.append((p["name"], "Home" if p["owned"] else "Abroad", force))
    for col in columns:
        deployment.append((col.get("army_name") or "Army", ("Besieging " if col.get("besieging") else "To ") +
                           index.get(col["destination_province_id"], {}).get("name","unknown"), col["force"]))
    allied_visitors = {}
    for p in owned:
        for g in p.get("foreign_units") or []:
            name = g["owner_house"]
            if g["count"] and military_relation(p["house"], name) in ("ally", "vassal"):
                visit = allied_visitors.setdefault(name, dict(total=0, towns=Counter()))
                visit["towns"][p["id"]] += g["count"]
                visit["total"] += g["count"]
    banners = {}
    by_house = {h["name"]: h for h in houses}
    for place in provinces:
        for owner in dict.fromkeys(a["owner_house"] for a in place.get("formations", [])):
            if place["id"] not in visible:
                continue
            for a in roster(place, owner)[0]:
                banners[a["id"]] = dict(**a, pid=place["id"], house=by_house.get(owner),
                                        own=owner in names, path=[place["id"]], progress=0)
    for column in marching:
        current = index.get(column["current_province_id"])
        if not current or current["id"] not in visible:
            continue
        owner = column["owner_house"]
        path = visibility.army_path(column,visible,scouts)
        progress = column["progress"] if len(path)>1 else 0
        key = column["army_id"]
        banners[key] = dict(id=key, name=column.get("army_name") or f"{owner} Army",
                            owner_house=owner, house=by_house.get(owner), force=column["force"],
                            pid=current["id"], own=owner in names, path=path, progress=progress,
                            moving=True, operation=column.get("operation"), voyage=column.get("voyage"), screened=owner not in scouts, besieging=column.get("besieging"), weeks=column["weeks"], attack=column.get("attack"))
        current.setdefault("marches", []).append({
            "hostile": column in incoming, "path": path, "attack": column.get("attack", False),
            "weeks": column["weeks"] if owner in names and panel=="army" and request.args.get("army")==key else None,
            "progress": progress})
    for key, banner in banners.items():
        banner["supply"] = logistics.armies[key]
        banner["raid_target"]=banner["supply"].get("raid_target")
        banner["raid_tip"]=logistics.raid_tip(key)
    active = banners.get(request.args.get("army")) if panel == "army" else None
    if panel == "military":
        for banner in banners.values():
            if banner["own"]:
                banner["wage_share"] = wage_points(banner["force"]) / SOLDIER_WEEKS
    if active:
        active["wage_share"] = wage_points(active["force"]) / SOLDIER_WEEKS
        selected = index[active["pid"]]
    resources = load_schema_defaults()["resources"]
    orders = list(db.house_commands.find({"owner_id": PLAYER_ID}).sort("created_at", -1))
    queue = [o for o in orders if o.get("status") == "queued"]
    active_wars = []
    tracked = set()
    for w in db.house_relations.find({"relation":"war"}):
        if w["house"] not in names:
            continue
        key = w.get("conflict") or w["_id"]
        if key not in tracked:
            active_wars.append(w)
            tracked.add(key)
    sea_state=coast.state
    vessels=[dict(b,bay=coast.get(b["home"]),own=b["owner"] in names,port=index[b["home"]]["name"],capacity=naval.RULES["cargo"])
             for b in sea_state.get("boats",[])+sea_state.get("fleets",[]) if b["home"] in index and
             (b["owner"] in names or b["position"] in visible or
              (b["position"] not in coast.nodes and coast.get(b["home"]) in visible))]
    data = dict(ocean=naval.ocean(coast) if coast else [], vessels=vessels, yard=naval.yard(focus or {}), ships=naval.SHIPS,
        decree=pending_decree(),
        supply_snapshot=logistics,
        recruits_per_unit=RECRUITS_PER_UNIT, active_wars=active_wars,
        peace_waiting=sum(w.get("peace_by")==w["target_house"] for w in active_wars),
        deployment=deployment, stationed=stationed, away=away, allied_visitors=allied_visitors, banners=banners, active_army=active,
        pending_march=next((o for o in queue if active and o["command_type"] == "march"
                            and o["payload"].get("army_id") == active["id"]), None),
        storehouse=storehouse, ledger=ledger, panel=panel, titles=PANELS, player=player, controlled=controlled, houses=houses,
        provinces=provinces, owned=owned, selected=selected, focus=focus, index=index,
        population=sum(p["population"] for p in owned), army=army, moves=moves, units=units,
        treasury=sum(h.get("treasury", 0) for h in controlled),
        income=sum(h.get("last_income", 0) for h in controlled),
        settlement_flows=settlement_flows, critical_goods=critical_goods, resources=resources, totals=totals, balance=balance, production=production, use=use,
        queue=queue, recent=[o for o in orders if o.get("status") != "queued"][:12],
        routes=list(db.player_trade_routes.find({"owner_id": PLAYER_ID})),
        auto_routes=current_market().get("routes", []) if panel == "trade" else [],
    )
    if cache is None or cache.insights is None:
        map_insights(index, houses, controlled, units, moving, turn)
        if cache is not None:
            # Keep only fields derived by map_insights, never selection or form state.
            town_fields = ("politics","house_color","housing","housing_tier","workers",
                           "jobs","defense","forces","present","force_side")
            house_fields = ("liege","public_profile","attitude","recent","opinion")
            cache.insights = (
                {i:{k:p[k] for k in town_fields if k in p} for i,p in index.items()},
                {h["id"]:{k:h[k] for k in house_fields if k in h} for h in houses})
    else:
        towns, profiles = cache.insights
        for i,p in index.items():
            p.update(towns[i])
        for h in houses:
            h.update(profiles[h["id"]])
    data["visible"] = visible
    if cache is None or not flask_g.panel_only:
        data["chart"] = [{k:v for k,v in town.items() if k not in _CHART_OMIT}
                         for town in visibility.chart(provinces,visible)]
    for water in data["ocean"]:
        if water["id"] not in visible:
            water["fogged"] = True
            water.pop("active",None)
            water.pop("catch",None)
    if active and active["own"] and not active.get("moving"):
        from game.world import army_routes
        from game.siege import can_join
        from math import ceil
        owner = active["owner_house"]
        paths = army_routes(active["pid"],owner,logistics.graph,logistics.sea,
                            {pid:p.get("house") for pid,p in index.items()},militia="militia" in active["force"])
        speed = min(units[uid].get("movement_speed",1) for uid in active["force"])
        data["march_options"] = {pid:dict(path=path,weeks=ceil(travel.points(path,index)/speed))
                                 for pid,path in paths.items()
                                 if not index[pid].get("siege") or can_join(owner,index[pid])}
        from game import troop_transport, sea_supply
        net = sea_supply.Shipping(index)
        for pid,trip in troop_transport.routes(net,active["pid"],owner,active["force"],units,paths,active["id"]).items():
            data["march_options"][pid]=dict(path=[active["pid"],pid],weeks=trip["weeks"],sea=True,
                load=trip["load"],sail=trip["sail"],unload=trip["unload"],ships=trip["ships"],size=trip["size"])
        if data["pending_march"]:
            plan = data["march_options"].get(data["pending_march"]["payload"]["to_province_id"])
            if plan:
                data["queued_route"] = plan
                selected.setdefault("marches",[]).append(dict(plan,preview=True))
    data["gold"] = statement(controlled, tax_estimates, info)
    if player and (panel=="diplomacy" or foreign):
        from game.warnings import options
        data["warnings"]=options(player["name"],turn)
    from game.siege import BUILD,MAINTAIN,GENERAL
    for key,a in logistics.armies.items():
        if a["owner"] in names and (a["short"] or not a["path"]) and not a["loose"]:
            issues["army-"+key]=dict(category="military",province=a["pid"],army=key,
                severity="critical" if a["hungry"] else "warning",message=f"{a['name']} · {sum(a['short'].values())} undersupplied" if a["short"] else f"{a['name']} · Supply line cut")
    data.update(wall_cost=BUILD,wall_maintenance=MAINTAIN,wall_defense=GENERAL,walls=WALLS, hold_weeks=HOLD, wall_bonus=wall_bonus, siege_members=siege_members,
                fronts=[p for p in provinces if (p.get("siege") or p.get("occupation")) and
                        (p["owned"] or names.intersection(siege_members(p.get("siege")).values()) or
                         (p.get("occupation") or {}).get("original") in names)])
    from game.deals import valid as valid_offer, participants
    from game import trade_terms
    merchants = {h["name"]:h for h in houses}
    from game import accords,customs
    data.update(accords=accords,customs=customs,
                petitions=[r for r in db.envoys.find() if r["actor"] in names or r["recipient"] in names],
                regulations=list(db.restrictions.find()),passages=list(db.passages.find()),
                assistance=[s for s in db.subsidies.find() if s["actor"] in names or s["recipient"] in names],
                pending_bids=[r for r in db.trade_offers.find() if r.get("awaiting") and participants(r)&names],
                promises=[r for r in db.promises.find({"status":"pending"}) if {r["actor"],r["recipient"]}&names],
                directives=[r for r in db.directives.find() if {r["issuer"],r["warden"],r["subject"]}&names],
                mandates=list(db.authorizations.find()))
    data.update(king=king, today=turn, day_label=day_label,
                offers=[r for r in db.trade_offers.find() if not r.get("awaiting") and r["expires"]>turn and
                        participants(r) & names and valid_offer(r,index,merchants)],
                trade_terms=trade_terms,
                agreements=[r for r in db.trade_agreements.find() if participants(r) & names
                            and turn<trade_terms.expiry(r)])
    from game.bulletin import reconcile
    from game.payroll import funding_weeks
    gold = data["gold"]
    gold["warnings"] = []
    for h in controlled:
        name = h["name"]
        taxes = sum(row["estimate"] for row in tax_estimates if index[row["pid"]]["house"] == name)
        transfers = sum(e["amount"] for e in gold["current"] + gold["previous"]
                        if e["house"] == name and e["turn"] > turn-4*WEEK
                        and e["label"].startswith("Feudal tax")) / 4
        weeks = funding_weeks(h,gold["payrolls"][name],taxes,transfers,data["agreements"],turn)
        if weeks < 10:
            message = f"{name} · Payroll at risk · {weeks} full weeks of wages covered"
            gold["warnings"].append(message)
            issues["payroll-"+h["id"]] = dict(category="military",province=h.get("capital_province_id"),
                destination="military",severity="critical" if weeks <= 2 else "warning",message=message)
    for offer in data["offers"]:
        if offer.get("path"):
            offer["travel_weeks"] = travel.eta(offer,index)
        selling = offer["sender"] in names
        other = offer["receiver"] if selling else offer["sender"]
        pid = offer["origin"] if selling else offer["destination"]
        action = ("makes a counteroffer" if offer.get("counter") else
                  "wants to renew" if offer.get("renewal") else
                  "proposes new terms" if offer.get("amends") else "wants to trade")
        interval = "weekly" if offer.get("weekly") else "one time"
        issues["offer-"+str(offer["_id"])] = dict(
            category="trade", kind="news", severity="info", province=pid, offer=offer["_id"],
            partner_town=offer["destination"] if selling else offer["origin"],
            message=f"House {other} {action} · {offer['amount']} {offer['resource']} · {interval}")
    # Reconciliation may write the displayed alerts on the first view of a
    # week. That specific write is already reflected in the rendered feed.
    before = db.connection.total_changes
    reconcile(issues,turn)
    if cache is not None and cache.key[1] == before and before != db.connection.total_changes:
        planner = current_app.extensions.get("next_week")
        if planner and not flask_g.get("week_preview"):
            planner.reconciled(cache.key[:3])
        cache.key = (db.connection, db.connection.total_changes, *cache.key[2:])
    data["feed"]=bulletin()
    data.update(local, incoming=incoming, next_council=day_label(turn + WEEK))
    data["risks"] = sorted(risks, key=lambda risk: (risk["weeks"], risk["name"], risk["resource"]))
    from game.intrigue import HOUSE_PLOTS
    data["house_plots"] = HOUSE_PLOTS
    data["conspiracies"] = []
    for h in controlled if HOUSE_PLOTS else ():
        risk = (db.dynasties.find_one({"_id": h["id"]}) or {}).get("plot")
        if risk:
            data["conspiracies"].append(h)
            seat = seat_of(h, [p for p in owned if p["house"] == h["name"] and not p.get("is_sea")])
            if seat and risk["kind"] == "claim":
                seat["rebellion"] = dict(court=h["id"], due=day_label(risk["due"]),
                                         mobilizing=risk["due"] - turn <= 14)
    if foreign:
        family = db.dynasties.find_one({"_id":player["id"]})
        if family:
            nobles,_ = court_state(player,family,month(date_for(turn)),[p for p in owned if p["house"]==player["name"] and not p.get("is_sea")])
            operations = {}
            if not family.get("scheme"):
                for kind in ("justify","agitate"):
                    target = next((r for r in scheme_targets(player,kind) if r["name"]==foreign),None)
                    if target:
                        operations[kind] = REASONS[grounds(target)] if kind=="justify" else "Reduce allegiance by 35"
                for target,enemy,key in foreign_targets(player,turn):
                    if target["name"]==foreign:
                        operations["subvert"] = "Back "+enemy["people"][key]["name"]
            data.update(agents=[n for n in nobles.values() if n["loyalty"]>=SETTLE],
                        operations=operations,schemes=SCHEMES,player_family=family)
    if panel in ("dynasty", "family", "succession", "intrigue") and houses:
        house = next((h for h in houses if h["id"] == request.args.get("court")), player or houses[0])
        family = db.dynasties.find_one({"_id": house["id"]})
        if family:
            now = month(date_for(turn))
            acting = head(family, now)
            people = family["people"]
            for person in people.values():
                person["age"] = age(person, now)
                person["office"] = next((job for job, i in family["offices"].items() if i == person["id"]), None)
                person["children"] = [p for p in people.values() if person["id"] in p["parents"]]
            if house in controlled:
                land = [p for p in owned if p["house"] == house["name"] and not p.get("is_sea")]
                nobles, pressure = court_state(house, family, now, land)
                seat = seat_of(house, land)
                plot = family.get("plot") if HOUSE_PLOTS else None
                data.update(nobles=nobles, pressure=pressure, seat=seat, today=turn, day_label=day_label,
                            plot=plot, schemes=SCHEMES, threshold=PLOT_THRESHOLD, settle=SETTLE,
                            burdens=[(p, discontent(p)) for p in land])
                if panel == "intrigue":
                    data["claims"] = [(r["id"], r["name"], REASONS[grounds(r)]) for r in scheme_targets(house, "justify")]
                    data["agitators"] = list(scheme_targets(house, "agitate"))
                    data["opponents"] = [(r["id"], r["name"], enemy["people"][key]["name"])
                                         for r, enemy, key in foreign_targets(house, turn)]
                if plot and seat and plot["kind"] == "claim" and plot["leader"] in nobles:
                    data["odds"] = uprising(house, family, seat, nobles, pressure)
            relatives = []
            stack = [p for p in reversed(list(people.values())) if not p["parents"] and not p["origin"]]
            while stack:
                relative = stack.pop()
                relatives.append(relative)
                if relative["spouse"] in people and not relative["died"]:
                    relatives.append(people[relative["spouse"]])
                stack.extend(reversed(relative["children"]))
            relatives.extend(p for p in people.values() if p not in relatives)
            if panel=="dynasty" and house not in controlled and os.getenv("LOW_AI_DEBUG")=="1":
                data["trade_budget"] = db.trade_budgets.find_one({"_id":house["id"]})
                data["shortfalls"] = [r for r in (db.trade_needs.find_one({"_id":"current"}) or {}).get("rows",[])
                                      if index.get(r["town"],{}).get("house")==house["name"]]
                data["inspection"] = db.strategies.find_one({"_id":house["id"]})
            data.update(court=house, family=family, people=people, acting=acting, now=now, relatives=relatives,
                        line=succession(family), ruler=people[family["ruler"]], editable=house in controlled,
                        skills=SKILLS, posts=POSTS, laws=LAWS, matches=MATCHES)
    if king and panel == "diplomacy":
        nobles = subjects(king)
        contacts = circles()
        visible = audience(contacts)
        data["visible_houses"] = visible
        wars = list(disputes(nobles))
        for pact in wars:
            a, b = pact["house"], pact["target_house"]
            pact["response"] = bool(player and awaiting(pact) and
                                    pact["edict"]["answers"].get(player["name"]) == "pending")
            if panel == "diplomacy" and player and player.get("royal") and not pact.get("edict"):
                pact["opinions"] = {side: reactions_text(reactions(nobles, a, b, side, pact, contacts))
                                    for side in (None, a, b)}
        data.update(disputes=wars, subjects=nobles, reasons=REASONS,
                    pending_orders=sum(w["response"] for w in wars),
                    writs=[(h["name"], t["name"]) for h in nobles.values() for t in nobles.values()
                           if t["id"] in h.get("writs", {})])
    if panel == "diplomacy" or foreign:
        if not foreign and king and player and player.get("rank"):
            from game.fealty import Realm
            realm = Realm(turn)
            data["fealty"] = realm.panel(realm.houses[player["id"]])
            from game.loyalty import forecast
            data["oaths"] = {v["id"]:forecast(v,realm.houses[v["overlord_id"]],realm.plans.get(v["id"],{}),turn)
                             for v in realm.active if v["rank"]=="Minor lord" and v.get("overlord_id") in realm.houses}
        from game.contacts import land_neighbors
        from game.envoys import authority
        from game import war_aims, ultimatums
        def conflict_summary(caller,enemy):
            link=treaty(caller,enemy)
            return war_aims.describe(link) if link.get("relation")=="war" else None
        data["conflict_summary"]=conflict_summary
        public={h["name"]:[] for h in houses}
        def publish_tie(a,b,label):
            if a in public and b in public:
                public[a].append(label+" · "+b)
        for m in db.marriages.find():
            a,b=m["pair"]
            label=m["pact"].title()+" marriage"
            publish_tie(a,b,label)
            publish_tie(b,a,label)
        for r in data["passages"]:
            publish_tie(r["host"],r["guest"],"Grants military passage to")
            publish_tie(r["guest"],r["host"],"May march through")
        for r in data["regulations"]:
            publish_tie(r["actor"],r["target"],r["kind"].title()+" restricted against")
        for r in db.trade_agreements.find():
            if turn<trade_terms.expiry(r):
                publish_tie(r["sender"],r["receiver"],"Trades with")
                publish_tie(r["receiver"],r["sender"],"Trades with")
        for w in db.house_relations.find({"relation":"war"}):
            if not w.get("secondary") and w.get("aggressor")==w["house"]:
                publish_tie(w["house"],w["target_house"],REASONS.get(w.get("reason"),"War"))
        for w in db.war_sides.find():
            for side in w["sides"]:
                for n in side[1:]:
                    publish_tie(n,side[0],"Fighting alongside")
        for r in db.title_history.find():
            if r.get("acquired") and r["pid"] in index and index[r["pid"]]["house"]==r["acquired"]:
                publish_tie(r["acquired"],r["owner"],"Acquired "+index[r["pid"]]["name"]+" from")
        data["public_ties"]={n:sorted(set(lines)) for n,lines in public.items()}
        data.update(authority=authority,public_wars=[w for w in db.house_relations.find({"relation":"war"}) if not w.get("secondary") and w.get("aggressor")==w["house"]])
        realm=(merchants,land_neighbors(merchants))
        data["tributes"] = [t for t in db.tributes.find() if {t["receiver"], t["payer"]} & names]
        # War overrides every other relation in either direction.
        enemies = {}
        for link in db.house_relations.snapshot():
            if link.get("relation") == "war":
                a,b = link["house"], link["target_house"]
                if a and b and a != b:
                    enemies.setdefault(a,set()).add(b)
                    enemies.setdefault(b,set()).add(a)
        for house in houses:
            name = house["name"]
            if foreign and name!=foreign and get_house_relation(player["name"],name)!="war":
                continue
            holdings = [p for p in provinces if p.get("house") == name and not p.get("is_sea")]
            house["holdings"] = len(holdings)
            if holdings:
                house["profile_town"] = next((p["id"] for p in holdings if p["id"]==house.get("capital_province_id")),holdings[0]["id"])
            house["troops"] = (sum(p["soldiers"] for p in holdings)
                               + sum(m["count"] for m in moving if m.get("owner_house") == name)
                               + sum(g["count"] for p in provinces for g in p.get("foreign_units", [])
                                     if g.get("owner_house") == name))
            if king:
                house["rebelling"] = treaty(name, king["name"]).get("reason") in REBELLIONS
            house["style"] = "Local" if name in names else profile(house)
            house["wars"] = [h["name"] for h in houses if h["name"] in enemies.get(name,())]
            if player:
                record = treaty(player["name"], name)
                house["goal_towns"]=[dict(id=p["id"],name=p["name"]) for p in holdings
                                     if not p.get("occupation") and not p.get("siege")]
                house["demand"]=ultimatums.pending(player["name"],name)
                house["truce"]=ultimatums.protected(player["name"],name,turn)
                last=db.demand_history.read(_id=ultimatums.key(player["name"],name)) or {}
                if last.get("retry",0)>turn:
                    house["recent_demand"]=last
                house["relation"] = get_house_relation(player["name"], name)
                house["incoming"] = (record.get("offered_by") == name or
                                     (not record.get("offered_by") and treaty(name, player["name"]).get("relation") == "ally_proposed"))
                house["comrade"] = conflicts.comrades(player["name"],name)
                house["war_options"] = war_options(player, house)
                house["reactions"]={}
                for cause in house["war_options"]:
                    permission=db.authorizations.find_one({"actor":player["name"],"target":name,"cause":cause})
                    issuer=permission["issuer"] if permission else None
                    house["reactions"][cause]=dict(issuer=issuer,claimed=accords.claims(player["name"],name,cause),
                        effects=accords.reactions(player["name"],name,cause,issuer,realm))
                house["war_reason"] = REASONS.get(record.get("reason"))
                house["peace_by"] = record.get("peace_by")
                if house["relation"] == "war":
                    goal=house["political_goal"]=war_aims.describe(record)
                    house["can_expand"]=(not record.get("secondary") and goal["actor"]==player["name"]
                        and not goal["expanded"] and war_aims.held(goal) and house["goal_towns"])
                    own_side, opposition = conflicts.sides(player["name"],name,record)
                    house["front_id"] = next(h["id"] for h in houses if h["name"]==opposition[0])
                    if name==opposition[0]:
                        from game.war_objectives import panel as campaign_panel
                        house["campaign"] = campaign_panel(own_side,opposition,index)
                        from game.operations import panels as operation_panel
                        house["rallies"] = operation_panel(own_side,opposition,player["name"],index)
                        house["front"] = front(player["name"],name,record,turn,reports_for=names)
                        house["aggressor"] = treaty(own_side[0],name).get("aggressor")
                        house["war_reason"] = REASONS.get(treaty(own_side[0],name).get("reason"))
                    house["terms"] = record.get("terms")
                    house["offer_cost"] = cost(house["terms"]) if house["terms"] else 0
                for key in ("retry",):
                    if record.get(key, 0) > turn:
                        house[key] = day_label(record[key])
    if ledger:
        # Explain missing or unavailable districts in the resource tooltip.
        catalog, _ = build_building_index(load_buildings())
        current = {catalog.get(b["name"], {}).get("class"): b for b in normalize_building_states(focus)}
        recipes = {f"{raw}_to_{finished}_rate": (source, product)
                   for source, product, raw, finished in RECIPES}
        for building in catalog.values():
            if building.get("tier") != 1:
                continue
            for benefit in building.get("benefits", {}):
                if benefit in recipes:
                    source, product = recipes[benefit]
                elif benefit.endswith("_production"):
                    source, product = None, normalize_resource_key(benefit.removesuffix("_production"))
                else:
                    continue
                actual = current.get(building["class"])
                label = actual["name"] if actual else building["name"]
                if not actual:
                    inputs = f" using {source}" if source else ""
                    ledger.notes[product] = f"Build {label} to produce {product}{inputs}."
                elif actual["status"] == "dismantling":
                    ledger.notes[product] = f"{label} is being deconstructed."
                elif actual["status"] == "construction":
                    ledger.notes[product] = f"{label} is still under construction."
    if panel in ("economy","build") and focus and focus["owned"]:
        from game.economy import get_workforce_ratio
        data["builder_house"] = owners.get(focus["house"])
        data["worker_growth"] = local["growth"] * get_workforce_ratio()
    if panel == "build" and focus:
        data["build_groups"] = {
            "Industrial": ("housing","sawmill","stonemill","forge","smith"),
            "Mining": ("mine","gold_mine","quarry"),
            "Farmland": ("farm","forester","stable","hunter_lodge"),
            "Military": ("barracks","port"),
            "Roads": ("road",),
        }
        buildings = load_buildings()
        catalog, tiers = build_building_index(buildings)
        existing = normalize_building_states(focus)
        def structure_order(item):
            spec = catalog.get(item["name"], {})
            kind = spec.get("class")
            group = 0 if kind == "housing" else 1 if kind in data["build_groups"]["Military"] else 2
            return group, -spec.get("tier", 1), kind or item["name"]
        existing.sort(key=structure_order)
        data["wall_position"] = sum(structure_order(item)[0] < 2 for item in existing)
        present = {catalog.get(item["name"], {}).get("class") for item in existing}
        for item in existing:
            current = catalog.get(item["name"], {})
            item["demolition"] = dismantle_weeks(current)
            item["upgrade"] = tiers.get((current.get("class"), current.get("tier", 0) + 1))
            if item["upgrade"]:
                upgrade = item["upgrade"]
                item["added_jobs"] = upgrade.get("workforce_required",0)-current.get("workforce_required",0)
                if item["status"]!="finished":
                    continue
                town = dict(focus, temperature=town_temperature(focus,next_temp))
                if cache is not None and flask_g.lazy_upgrades:
                    item["lazy_preview"] = True
                    key = (focus["id"], item["name"])
                    cache.forecasts.setdefault(key, deferred_upgrade(
                        item, upgrade, current, town, cache.economy[0], freight, local["flows"]))
                else:
                    upgrade_forecast(item,upgrade,current,town,logistics,freight,local["flows"])
        def build_changes(costs, weeks):
            net = local["flows"]["before_storage"]
            stock = focus.get("stockpiles") or {}
            for key, charge in costs.items():
                if charge:
                    good = normalize_resource_key(key)
                    before = net.get(good, 0)
                    during = before - charge
                    yield dict(good=good, charge=charge, before=before, net=during,
                               ok=stock.get(good, 0) + during * weeks >= 0)
        data.update(build_changes=build_changes, existing=existing, building_yield=building_yield, catalog=catalog, available=[b for b in buildings
                    if b["tier"] == 1 and b["class"] not in present and (b["class"] != "port" or focus["coastal"])])
    # Earlier saves recorded only player raids, without participant names.
    raids = []
    markers = {}
    for report in db.raids.find().sort("turn",-1):
        if report.get("participants") and not names.intersection(report["participants"]):
            continue
        if len(raids) < 10:
            raids.append(report)
        if report["turn"] == turn and report.get("marker"):
            marker = report["marker"]
            markers[marker["army"]] = marker
        if len(raids) == 10 and report["turn"] < turn:
            break
    if cache is not None and cache.trips is not None:
        trips = [dict(t) for t in cache.trips]
    else:
        trips = [dict(t) for t in db.caravans.snapshot()]
    from game import merchant_fleets
    data["merchant_fleets"]=[dict(f,capacity=merchant_fleets.capacity(f),
        weekly={g:sum(n*naval.SHIPS[k]["upkeep"].get(g,0) for k,n in f["ships"].items())
                for g in dict.fromkeys(g for k in f["ships"] for g in naval.SHIPS[k]["upkeep"])},
        load=sum(x["amount"] for x in (f.get("voyage") or {}).get("cargo",[])),
        available=merchant_fleets.free_ships(index[f["home"]],f["ships"]))
        for f in merchant_fleets.fleets() if f["owner"] in names and f["home"] in index]
    data["fleet_free"]=merchant_fleets.free_ships(focus) if focus and focus.get("owned") else {}
    data["merchant_types"]=naval.MERCHANTS
    data["at_sea"] = naval.busy(trips)  # Includes docked reservations, for retire/individual availability.
    data["physical_at_sea"] = naval.physical_busy(trips)
    data["ship_bills"] = [dict(due=due,short=short) for _,due,short in
                          naval.shipyard_plan(focus,focus.get("stockpiles",{}))] if focus and focus.get("shipbuilding") else []
    data["weekly_ship_costs"] = {k:naval.first_bill(naval.SHIPS[k]) for k in naval.MERCHANTS}
    data["free_holds"] = naval.holds(focus or {},data["at_sea"])
    data["total_hold"] = sum(naval.holds(focus or {}))
    from game.caravans import blockaded
    if cache is None or cache.trips is None:
        costs = travel.entry_costs(index)
        for t in trips:
            t["weeks_left"] = travel.eta(t,index,costs)
            t["blockaded"] = t.get("ships") and blockaded(t, index, coast, logistics)
            t["blocked_by_siege"] = any(index.get(pid, {}).get("siege") for pid in t["path"][t["step"]:t["step"]+2])
            t["threat"] = logistics.threats.get(t["_id"])
        if cache is not None:
            cache.trips = [dict(t) for t in trips]
    for t in trips:
        threat = t["threat"]
        if threat and not threat["guarded"]:
            markers[threat["army"]] = threat
    patrols = []
    for key, marker in markers.items():
        if marker["target"] not in index or marker["origin"] not in index:
            continue
        raider = banners.get(key)
        if raider and not raider.get("moving") and raider["pid"] == marker["origin"]:
            raider["raid_target"] = marker["target"]
        elif key.startswith("patrol-") and marker["owner"] in by_house and marker["origin"] in visible:
            patrols.append(dict(marker, house=by_house[marker["owner"]]))
    data["patrols"] = patrols
    data["wagons"] = [dict(id=t["_id"], progress=travel.position(t,index), ship=bool(t.get("ships")), path=t["path"][t["step"]:t["step"]+2],
                           danger=bool(t["blockaded"] or t["threat"] and not t["threat"]["guarded"]), own=t["sender"] in names)
                      for t in trips if visibility.visible_cargo(t,names,visible)]
    data["wagons"].extend(dict(id=t["_id"],progress=travel.position(t,index),military=True,ship=bool(t.get("ships")),path=t["path"][t["step"]:t["step"]+2],
                               own=t["owner"] in names,danger=False) for t in logistics.convoys if len(t["path"])>t["step"]+1
                               and visibility.visible_cargo(t,names,visible))
    from game.march_supply import upkeep as troop_bill, weeks as supply_weeks
    garrisons = []
    for place in provinces if panel == "military" else ():
        owners = {g["owner_house"] for g in place.get("foreign_units", []) if g["owner_house"] in names}
        if place["owned"]:
            owners.add(place["house"])
        for owner in sorted(owners):
            free = roster(place,owner)[1]
            if sum(free.values()):
                garrisons.append((place, free, wage_points(free)/SOLDIER_WEEKS, troop_bill(free,units)))
    transit = [t for t in trips if names.intersection((t["sender"],t["receiver"]))]
    risks = [t for t in transit if t["blockaded"] or t["blocked_by_siege"] or
             (t["threat"] and not t["threat"]["guarded"])]
    if panel == "military":
        garrisons.sort(key=lambda row: row[0]["id"] != request.args.get("province"))
    data.update(supply_weeks=supply_weeks, garrisons=garrisons, risk_routes=len({(t["origin"],t["destination"]) for t in risks}),
                field_armies=[a for a in banners.values() if a["own"]],
                at_risk=risks, raids=raids)
    if active and active["own"]:
        groups, pool = roster(selected,active["owner_house"])
        data.update(free=pool,formations=groups)
        army = active["supply"]
        zone = {army["pid"]}
        if any(uid != "militia" for uid in army["force"]):
            zone.update(logistics.graph.get(army["pid"], ()))
        data["nearby"] = [t for t in trips if not t.get("ships") and visibility.visible_cargo(t,names,visible) and zone.intersection(t["path"][t["step"]:t["step"]+2])
                          and (t["sender"] == army["owner"] or
                          (t["receiver"] != army["owner"] and logistics.relation(army["owner"], t["sender"]) == "war"))]
    if (panel == "trade" or foreign) and focus:
        data["merchants"] = merchants
        for deal in data["agreements"]:
            actor = next(iter(participants(deal) & names))
            deal["weeks_left"] = max(0,(trade_terms.expiry(deal)-turn)//WEEK)
            deal["penalty"] = trade_terms.next_penalty(deal,actor,turn)["impact"]
        data["trade_reserves"] = {p["id"]:dict(name=p["name"],stock=p["stockpiles"],net=p["net"])
                                  for p in settlements if p["owned"]}
        trade_previews(data,index,arrivals,turn)
    if panel == "trade" and focus:
        graph, sea = roads(index)
        from game.deals import road,embargoes
        wars=embargoes()
        from game.sea_routes import schedules
        # Keep both directions tied to the assigned fleet before town-wide grouping.
        manifests = {f["_id"]: [] for f in data["merchant_fleets"]}
        for route in data["routes"]:
            if route.get("paired") and route.get("fleet_id") in manifests:
                manifests[route["fleet_id"]].append(dict(
                    a=route["from"], b=route["to"], out=route["out"], back=route.get("back") or {}))
        for fleet in data["merchant_fleets"]:
            fleet["manifests"] = manifests[fleet["_id"]]
            for route in fleet["routes"]:
                fleet["manifests"].append(dict(
                    a=route.get("base",fleet["home"]), b=route["target"],
                    out=route["out"], back=route["back"], paused=route.get("paused")))
        data["sea_schedules"]=schedules(data["routes"],index)
        scheduled={key for plan in data["sea_schedules"] for key in plan["ids"]}
        data["routes"]=[r for r in data["routes"] if not r.get("paired") and r["_id"] not in scheduled]
        underway = {}
        for trip in db.caravans.snapshot():
            if trip.get("carrier_secondary") or not trip.get("carrier") or trip.get("merchant_fleet"):
                continue
            a,b = trip["origin"],trip["destination"]
            if focus["id"] not in (a,b):
                continue
            other = b if focus["id"]==a else a
            eta = travel.eta(trip,index)
            sea_trip = bool(trip.get("ships"))
            returning = trip.get("returning")
            back = len(trip["path"])-1 if sea_trip else travel.points(trip["path"][::-1],index)
            underway.setdefault(other,{})["sea" if sea_trip else "land"] = dict(
                arrival=0 if returning else eta, home=eta if returning else eta+back,
                base=index.get(trip["carrier_home"],{}).get("name","Home"))
        targets = []
        for p in sorted(settlements, key=lambda p: (not p["owned"], p["name"])):
            if p is focus:
                continue
            path = road(index,graph,sea,focus["id"],p["id"],wars)
            voyage = naval.passage(coast, focus["id"], p["id"]) if focus["port"] and p["port"] else []
            if path or voyage:
                targets.append(dict(sea_weeks=max(0,len(voyage)-1), id=p["id"], name=p["name"], house=p.get("house"),
                                    weeks=travel.points(path,index), back=travel.points(path[::-1],index), active=underway.get(p["id"],{}), stock=p.get("stockpiles") or {}, net=p["net"],
                                    space=max(0,p["storage_capacity"]-p["stored"]),limits=p["limits"]))
        pairs = {}
        def pair_for(source, dest):
            key = tuple(sorted((source,dest)))
            internal = all(index.get(pid,{}).get("owned") for pid in key)
            return pairs.setdefault(key,dict(source=source,dest=dest,internal=internal,
                                             routes=[],contracts=[]))

        for route in data["routes"]:
            pair_for(route["from"],route["to"])["routes"].append(route)
        for deal in data["agreements"]:
            pair_for(deal["origin"],deal["destination"])["contracts"].append(deal)
        data["trade_pairs"] = list(pairs.values())
        # Delivered cargo from every origin, before storage overflow. Do not
        # include local production, returning transports or promised shipments.
        imports = Counter()
        for trip in arrivals:
            if trip["destination"] == focus["id"] and not any(
                    trip.get(flag) for flag in ("aid", "peace", "support")):
                imports[trip["resource"]] += trip["amount"]
        data["trade_imports"] = imports
        lanes = []
        for route in data["routes"]:
            # Fleet assignments are counted from their active manifests below.
            if route.get("fleet_id") or route.get("per_voyage"):
                continue
            if focus["id"] in (route["from"],route["to"]):
                lanes.append(dict(source=route["from"], target=route["to"], good=route["resource"],
                                  amount=route["amount"], id=route["_id"],
                                  mode="sea" if route.get("by_sea") else "land",
                                  blocked=route.get("blocked") or ""))
        for deal in data["agreements"]:
            a,b = deal["origin"],deal["destination"]
            if focus["id"] not in (a,b) or deal.get("per_voyage") or deal.get("fleet_id"):
                continue
            for src,dst,goods in ((a,b,{deal["resource"]:deal["amount"]}),
                                  (b,a,trade_terms.payments(deal))):
                for good,n in goods.items():
                    if good in resources and n:
                        lanes.append(dict(source=src,target=dst,good=good,amount=n,
                                          agreement=True, mode="sea" if deal.get("ships") else "land"))
        for fleet in data["merchant_fleets"]:
            if fleet.get("paused"):
                continue
            for route in fleet["routes"]:
                if route.get("player_route") in scheduled:
                    continue
                a,b = fleet["home"],route["target"]
                if route.get("paused") or focus["id"] not in (a,b):
                    continue
                for src,dst,goods in ((a,b,route["out"]), (b,a,route["back"])):
                    for good,n in goods.items():
                        if n and good in resources:
                            lanes.append(dict(source=src,target=dst,good=good,amount=n,
                                              fleet=True,mode="sea"))
        data["trade_lanes"] = lanes
        partners = {pid for pair in pairs if focus["id"] in pair for pid in pair}
        partners.update(t["destination"] if t["origin"]==focus["id"] else t["origin"]
                        for t in trips if focus["id"] in (t["origin"],t["destination"]))
        targets.sort(key=lambda p:p["id"] not in partners)
        data.update(deals=[t for t in trips if "deal_gold" in t and names.intersection((t["sender"],t["receiver"]))], trade_towns=targets, mount_cost=mount_cost, units_per_mount=UNITS_PER_MOUNT,
                    transit=transit)
    if panel == "military":
        bases = [p for p in owned if not p.get("is_sea")]
        for p in provinces:
            if p["owned"]:
                continue
            guests = Counter()
            for group in p.get("foreign_units", []):
                if group.get("owner_id") == PLAYER_ID and group.get("owner_house") in names:
                    guests[group["unit_id"]] += group["count"]
            if guests:
                bases.append(dict(p, units=dict(guests), soldiers=sum(guests.values())))
        base = next((p for p in bases if p["id"] == request.args.get("province")), next(iter(bases), None))
        for town in bases:
            town["garrison"] = roster(index[town["id"]],town["house"] if town["owned"] else player["name"])[1]
        if base and base["owned"]:
            from game import ally_supply
            routes,space = ally_supply.options(logistics,base["id"])
            data.update(aid_routes=routes,aid_capacity=space,aid_goods=ally_supply.GOODS,
                        aid_trips=[t for t in logistics.convoys if t.get("aid_for") and not t.get("returning")
                                   and t.get("aid_home")==base["id"]],
                        aid_received=[r for r in db.aid_deliveries.find({"donor":base["house"]})],
                        aid_stock=(logistics.shipping.aid.get(base["id"],{}) if hasattr(logistics,"shipping") else {}))
            from game.recruitment import queue_view
            data["training_rows"], data["barracks_version"] = queue_view(base,"barracks")
            data["yard"] = naval.yard(base)
            _, data["port_version"] = queue_view(base,"port")
        data.update(bases=bases, focus=base, columns=columns)
        if base:
            commander = base["house"] if base["owned"] else player["name"]
            formations, free = roster(base, commander)
            from collections import Counter as UnitCounts
            from game.formations import garrison
            homes = garrison(base,commander,free)
            data.update(formations=formations, free=free,
                        returning={uid:UnitCounts(towns) for uid,towns in homes.items()})
    return data
