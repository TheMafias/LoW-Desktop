import datetime
import logging
import gc
from contextlib import contextmanager
from game.dynasty import advance_families
from game.crown import review_crown
from game.fealty import council as feudal_council
from game.edicts import royal_council
from game.intrigue import advance_intrigue
from game.rivals import reinforce, run_council
from game.calendar import EPOCH, WEEK, date_for, day_label, season, weather
from game.player import PLAYER_ID
from game.provisions import ration, freezing
from game.bulletin import publish, tagged
from game.economy import (
    build_building_index,
    district_plan, weekly_economy,
    calculate_population_growth,
    calculate_prosperity_gain_per_tick,
    planned_flows,
    calculate_stability,
    calculate_tax_base,
    normalize_building_states,
    normalize_resource_key,
)
from game.military import repatriate_guests, run_unit_movement_tick, run_unit_training_tick
from game.orders import run_house_command_tick
from game.rules import clamp, get_int, load_buildings, load_schema_defaults
from game.treasury import pay_soldiers, post_gold, weekly_tax, taxable_base
from game.world import simulation_map
from game.storage import db, tick_snapshots
from game import storehouse
from game.caravans import freight_plan, weekly_roads
from game import roundtrip
from game.logistics import Logistics
from game.warfare import collect_tribute
from game.deals import review as review_trade_deals
from game.trade import (
    current_market,
    run_trade_tick_sync,
)
from game.world import allocate_migration, migration_lanes, calculate_migration_routes, find_province_distance, isolated_holdings, build_province_adjacency
from helpers.units_helper import load_all_units


BP_MAX = 50


def town_temperature(details, temperature):
    return clamp(round(float(details.get("base_temperature", 50)) + (temperature - 50), 2), 0, 100)


def run_season_tick(day=None):
    turn = (day-EPOCH).days if day else (db.campaign.find_one() or {}).get("turn",0)+WEEK
    name, week, length, temperature = weather(turn)
    mod_doc = db.global_modifiers.find_one({"name":"global_modifiers"}) or {}
    temp_offset = temperature - 50
    trend = temp_offset - mod_doc.get("season_temp_offset",0)
    nudge_dir = 1 if trend>=0 else -1
    breakpoint_val = temp_offset

    db.global_modifiers.update_one(
        {"name": "global_modifiers"},
        {
            "season_temp_offset": round(temp_offset, 4),
            "season_trend":       round(trend, 6),
            "season_nudge_dir":   nudge_dir,
            "season_breakpoint":  round(breakpoint_val, 4),
        },
        upsert=True,
    )

    db.season_history.insert_one({
        "game_date": day.isoformat() if day else None,
        "temp_offset": round(temp_offset, 4),
        "trend":       round(trend, 6),
        "nudge_dir":   nudge_dir,
        "created_at":  datetime.datetime.utcnow(),
    })

    # Update every province's temperature to base + seasonal offset
    changes = {p["_id"]:{"temperature":town_temperature(p,temperature)}
               for p in db.province_details.snapshot() if p.get("id")}
    db.province_details.update_batch(changes)
    updated = len(changes)

    return {
        "updated": updated,
        "temp_offset": round(temp_offset, 2),
        "trend": round(trend, 4),
    }


def weekly_flows(all_details, *, explain=None, ledger=None, ledgers=None, names=None, freight=None, logistics=None, temperature=None):
    """Use the same shipment forecast in the HUD and the weekly update."""
    if logistics is None:
        logistics = Logistics()
        freight = freight or freight_plan(current_market(),logistics=logistics)
        logistics.plan(freight)
    elif freight is None:
        freight = freight_plan(current_market(),logistics=logistics)
    reserved = {}
    from collections import Counter
    from game.trade_terms import bills,expiry
    due=db.campaign.find_one()["turn"]+WEEK
    committed={}
    for deal in db.trade_agreements.find():
        if due>=expiry(deal):
            deal=deal.get("successor")
            if not deal or not deal.get("signed"):
                continue
        elif deal.get("next_due",due)>due:
            continue
        for (town,g),n in bills(deal).items():
            committed.setdefault(town,Counter())[g]+=n
    combined_trade_totals, lines, _ = freight
    # The map shares one forecast across town panels. Record each owned
    # town's breakdown in that same pass, leaving the weekly tick untraced.
    traces = ledgers if ledgers is not None else ({explain: ledger} if ledger is not None else {})
    for town, book in traces.items():
        for key, label, amount in lines.get(town, []):
            book.add(key, label, amount)

    # Pre-build marching unit upkeep grouped by current province
    _all_unit_defs = load_all_units()
    _marching_upkeep_by_province = {}
    for _mv in db.unit_movements.find({"status": "moving"}):
        if _mv["_id"] in logistics.stacks:
            continue
        _mv_pid = _mv.get("current_province_id")
        if not _mv_pid:
            continue
        _mv_uid = _mv.get("unit_id")
        _mv_count = _mv.get("count", 0)
        _mv_def = _all_unit_defs.get(_mv_uid) if _mv_uid else None
        if not _mv_def or not _mv_count:
            continue
        try:
            _mv_count = float(_mv_count)
        except (TypeError, ValueError):
            continue
        if _mv_pid not in _marching_upkeep_by_province:
            _marching_upkeep_by_province[_mv_pid] = {}
        for _rk, _rv in _mv_def.get("upkeep", {}).items():
            _rkey = normalize_resource_key(_rk)
            if _rkey:
                try:
                    _marching_upkeep_by_province[_mv_pid][_rkey] = _marching_upkeep_by_province[_mv_pid].get(_rkey, 0) + float(_rv) * _mv_count
                except (TypeError, ValueError):
                    pass

    def local_flows(details):
        pid = details["id"]
        trace = traces.get(pid)
        if temperature is not None:
            details = dict(details, temperature=town_temperature(details, temperature))
        building_effects = district_plan(details, ledger=trace)
        # Workshops cannot spend the same opening reserves as departing caravans.
        available = (details.get("stockpiles") or {}).copy()
        for key, _, change in lines.get(pid, []):
            if change < 0:
                available[key] = available.get(key, 0) + change
        local = logistics.garrisons.get(pid, details)
        resource_flows = planned_flows(
            dict(details, stockpiles=available, units=local.get("units"), foreign_units=local.get("foreign_units")),
            building_effects, marching_upkeep=_marching_upkeep_by_province.get(pid), ledger=trace,
            army_charges=logistics.charges[pid])
        return building_effects, resource_flows

    logistics.plunder = {}
    for details in all_details:
        pid = details.get("id")
        if not pid:
            continue
        trace = traces.get(pid)
        building_effects, resource_flows = local_flows(details)
        logistics.seize(details,resource_flows,trace)
        net = resource_flows.get("total_net_production", {})
        trade_for_province = combined_trade_totals.get(pid, {}) if isinstance(combined_trade_totals, dict) else {}
        if isinstance(trade_for_province, dict):
            for resource, delta in trade_for_province.items():
                try:
                    delta_val = float(delta)
                except (TypeError, ValueError):
                    delta_val = 0
                net[resource] = net.get(resource, 0) + delta_val
        for good,amount in logistics.returns[pid].items():
            net[good]=net.get(good,0)+amount
            if trace is not None:
                trace.add(good,"Returning military caravan",amount)
        resource_flows["before_storage"] = net.copy()
        storage = storehouse.forecast(details,net,trade_for_province,trace)
        imports=Counter()
        for g,label,n in lines.get(pid,()):
            if n>0 and label.startswith("Import from "):
                imports[g]+=n
        storehouse.send_excess(details,net,storage,logistics,reserved,trace,committed.get(pid),imports)
        storehouse.trim_excess(details,net,storage,trace,committed.get(pid))
        resource_flows["storage"] = storage
        if trace is not None:
            for key, value in net.items():
                remainder = value - sum(trace.rows.get(key, {}).values())
                if abs(remainder) > 1e-8:
                    trace.add(key, "Weekly rounding", remainder)
        yield details, building_effects, resource_flows, net


def run_resource_tick():
    with db.transaction():
        return _apply_resources()


def _apply_resources():
    defaults = load_schema_defaults()
    all_details = db.province_details.snapshot()
    patches = {}
    events = []
    controlled = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    # Historic shortages represent missed upkeep, not loans against new cargo.
    all_details = [dict(t,stockpiles=dict(t.get("stockpiles") or {})) for t in all_details]
    for town in all_details:
        stock = town.get("stockpiles") or {}
        for good in stock:
            stock[good] = max(0,stock[good])
    updated = 0
    logistics = Logistics({p["id"]:p for p in db.province_details.snapshot()})
    freight = freight_plan(current_market(), commit=True, logistics=logistics)
    logistics.plan(freight,commit=True)
    events.extend(freight[2])
    funding = {}
    for details, _, flows, net in weekly_flows(all_details, freight=freight, logistics=logistics):
        funding[details["id"]] = flows["funding"]
        pid = details["id"]
        stockpiles = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}
        resources = details.get("resources") if isinstance(details.get("resources"), list) else defaults.get("resources", [])
        # Earlier campaigns have shorter resource lists. Keep custom goods too.
        next_stockpiles = stockpiles.copy()
        changes = {"stockpiles":next_stockpiles,**flows["wall"]}
        if details.get("supply_guests"):
            present = {u["owner_house"] for u in details.get("foreign_units",[]) if u["count"]}
            changes["supply_guests"] = {guest:host for guest,host in details["supply_guests"].items()
                if host==details.get("house") and guest in present and logistics.relation(host,guest) in ("ally","vassal")}
        if details.get("storage_policy"):
            limits = storehouse.policy(details)
            changes["storage_policy"] = dict(owner=details.get("house"),limits=limits,
                exports=storehouse.excess_rules(details))
            for trip in flows["storage"].get("shipments",()):
                if "_roundtrip_plan" in trip:
                    from game import roundtrip
                    roundtrip.commit_plan(trip["_roundtrip_plan"],db.campaign.find_one()["turn"]+WEEK)
                else:
                    db.caravans.insert_one(trip)
        for resource in dict.fromkeys(resources + defaults.get("resources", [])):
            delta = net.get(resource, 0)
            try:
                delta = float(delta)
            except (TypeError, ValueError):
                delta = 0
            current = stockpiles.get(resource, 0)
            try:
                current = float(current)
            except (TypeError, ValueError):
                current = 0
            if resource == "Food":
                # Siege surrender and field army attrition already have their own clocks.
                closing = max(0,current) + delta
                next_stockpiles[resource] = max(0,closing)
                missing = max(0,-closing)
                if missing or details.get("hunger_weeks"):
                    updates, notice = ration(details,missing,flows["consumption"].get("Food",0))
                    changes.update(updates)
                    if notice and notice[0]=="news" and details.get("house") in controlled:
                        events.append((*notice,pid))
                continue
            next_stockpiles[resource] = max(0,current + delta)

        # Apply cold after hunger regardless of resource ordering, using survivors.
        heat = flows.get("heating", 0)
        unmet = max(0, -stockpiles.get("Wood", 0) - net.get("Wood", 0))
        if (heat and unmet) or details.get("freezing_weeks"):
            updates, notice = freezing(details, unmet, heat,
                changes.get("population", details.get("population", 0)))
            changes.update(updates)
            if notice and details.get("house") in controlled:
                events.append((*notice, pid))
        patches[details["_id"]] = changes
        updated += 1
    db.province_details.update_batch(patches, take_ownership=True)
    events.extend(logistics.resolve())
    from game.specialization import review as review_focus
    review_focus(all_details,controlled,db.campaign.find_one()["turn"]+WEEK)
    return {"updated": updated, "events": events, "freight": freight[0], "logistics":logistics, "funding":funding}


def run_prosperity_tick(freight=None, logistics=None):
    all_details = db.province_details.snapshot()
    patches = {}
    map_doc = simulation_map()
    trade_doc = current_market()
    trade_prosperity_totals = trade_doc.get("prosperity_totals", {}) if isinstance(trade_doc, dict) else {}
    if logistics is None:
        plan = freight_plan(trade_doc)
        logistics = Logistics().plan(plan)
        if freight is None:
            freight = plan[0]
    combined_trade_totals = freight
    trade_money_costs = trade_doc.get("money_costs", {}) if isinstance(trade_doc, dict) else {}
    trade_money_transfers = trade_doc.get("money_transfers", {}) if isinstance(trade_doc, dict) else {}
    sea_map = {doc.get("id"): doc.get("is_sea", False) for doc in all_details if doc.get("id")}
    house_caps = {
        house.get("name"): house.get("capital_province_id")
        for house in db.houses.find({}, {"_id": 0, "name": 1, "capital_province_id": 1})
        if house.get("name")
    }
    from game.economy import administration
    all_details = [dict(p) for p in all_details]  # Administration adds temporary domain fields.
    administration(all_details,db.houses.find())
    adjacency = build_province_adjacency(map_doc)
    isolated = isolated_holdings(adjacency, all_details, house_caps)
    updated = 0
    for details in all_details:
        pid = details.get("id")
        if not pid:
            continue
        building_effects = district_plan(details)
        resource_flows = planned_flows(logistics.garrisons.get(pid, details), building_effects,
                                                  army_charges=logistics.charges[pid])
        net = resource_flows.get("total_net_production", {})
        trade_for_province = combined_trade_totals.get(pid, {}) if isinstance(combined_trade_totals, dict) else {}
        if isinstance(trade_for_province, dict):
            for resource, delta in trade_for_province.items():
                try:
                    delta_val = float(delta)
                except (TypeError, ValueError):
                    delta_val = 0
                net[resource] = net.get(resource, 0) + delta_val
        stockpiles = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}
        house_name = details.get("house")
        capital_id = house_caps.get(house_name)
        distance_to_capital = find_province_distance(map_doc, pid, capital_id, sea_map, adjacency=adjacency) if capital_id else 0
        stability_value = calculate_stability(details, distance_to_capital, net, pid in isolated)
        prosperity_gain = calculate_prosperity_gain_per_tick(details, stability_value, resource_flows, stockpiles)
        trade_bonus = 0
        if isinstance(trade_prosperity_totals, dict):
            try:
                trade_bonus = float(trade_prosperity_totals.get(pid, 0))
            except (TypeError, ValueError):
                trade_bonus = 0
        prosperity_gain += trade_bonus
        current_prosperity = details.get("prosperity", 0)
        try:
            current_prosperity = float(current_prosperity)
        except (TypeError, ValueError):
            current_prosperity = 0
        next_prosperity = clamp(current_prosperity + prosperity_gain, -100, 100)
        province_trade_totals = combined_trade_totals.get(pid, {}) if isinstance(combined_trade_totals, dict) else {}
        tax_base = calculate_tax_base(details, province_trade_totals)
        money_cost = 0
        if isinstance(trade_money_costs, dict):
            try:
                money_cost = float(trade_money_costs.get(pid, 0))
            except (TypeError, ValueError):
                money_cost = 0
        money_transfer = 0
        if isinstance(trade_money_transfers, dict):
            try:
                money_transfer = float(trade_money_transfers.get(pid, 0))
            except (TypeError, ValueError):
                money_transfer = 0
        tax_base_remaining = tax_base - money_cost + money_transfer
        patches[details["_id"]] = {
            "stability": stability_value,
            "stability_units": sum((details.get("units") or {}).values()),
            "prosperity": next_prosperity,
            "prosperity_gain_per_tick": prosperity_gain,
            "tax_base": tax_base,
            "tax_base_remaining": tax_base_remaining,
        }
        updated += 1
    db.province_details.update_batch(patches, take_ownership=True)
    return {"updated": updated}


def run_population_tick(turn=None):
    all_details = db.province_details.snapshot()
    patches = {}
    migration_doc = db.migration_routes.find_one({"name": "current"}) or {}
    migration_totals = {}
    # Re-plan stale saves and routes that opened or closed after last month's survey.
    if migration_doc:
        lanes = migration_lanes(all_details,turn)
        if migration_doc.get("lanes") != lanes or "routes" not in migration_doc:
            chart = simulation_map()
            _,migration_totals,_ = calculate_migration_routes(chart,all_details,lanes)
        else:
            # Recruitment and losses since planning can lower the departure budget.
            residents = {p["id"]:p.get("population",0) for p in all_details if not p.get("is_sea")}
            _,migration_totals = allocate_migration(migration_doc["routes"],residents)
    updated = 0
    for details in all_details:
        pid = details.get("id")
        if not pid:
            continue
        is_sea = details.get("is_sea", False)
        population = details.get("population", 0)
        try:
            population = float(population)
        except (TypeError, ValueError):
            population = 0
        if is_sea:
            net_population_change = -population
            next_population = 0
        else:
            population_change = calculate_population_growth(details)
            migration_change = 0
            if isinstance(migration_totals, dict):
                try:
                    migration_change = float(migration_totals.get(pid, 0))
                except (TypeError, ValueError):
                    migration_change = 0
            net_population_change = population_change + migration_change
            next_population = max(0, population + net_population_change)
        patches[details["_id"]] = {
            "population": int(round(next_population)),
            "population_change": int(round(net_population_change)),
        }
        updated += 1
    db.province_details.update_batch(patches, take_ownership=True)
    return {"updated": updated}


def run_building_tick(funding=None):
    buildings = load_buildings()
    building_by_name, building_by_class_tier = build_building_index(buildings)
    all_details = db.province_details.snapshot()
    patches = {}
    updated = 0
    events = []
    completed = 0
    controlled = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    for details in all_details:
        pid = details.get("id")
        if not pid:
            continue
        states = normalize_building_states(details)
        changed = False
        for entry in list(states):
            status = entry.get("status")
            if status == "dismantling":
                entry["remaining_ticks"] -= 1
                changed = True
                if entry["remaining_ticks"] <= 0:
                    states.remove(entry)
                    completed += 1
                    if details.get("house") in controlled:
                        events.append(("news", f"{entry['name']} deconstructed in {details.get('name') or pid}.", pid))
                continue
            if status not in ("construction", "upgrading"):
                continue
            if entry.get("priority")=="Paused" or not funding or funding.get(pid, {}).get(entry["name"], True):
                continue
            building = building_by_name.get(entry.get("name"))
            if not building:
                continue
            remaining = entry.get("remaining_ticks")
            if not isinstance(remaining, (int, float)):
                remaining = None
            if status == "upgrading":
                b_class = building.get("class")
                tier = building.get("tier")
                next_building = None
                if b_class and isinstance(tier, (int, float)):
                    next_building = building_by_class_tier.get((b_class, int(tier) + 1))
                if not next_building:
                    entry["status"] = "finished"
                    entry.pop("remaining_ticks", None)
                    changed = True
                    continue
                if remaining is None:
                    remaining = get_int(next_building.get("building_time_ticks"), 1)
                remaining = max(0, int(round(remaining)) - 1)
                if remaining <= 0:
                    entry["name"] = next_building.get("name", entry.get("name"))
                    entry["status"] = "finished"
                    entry.pop("remaining_ticks", None)
                else:
                    entry["remaining_ticks"] = remaining
                changed = True
            else:
                if remaining is None:
                    remaining = get_int(building.get("building_time_ticks"), 1)
                remaining = max(0, int(round(remaining)) - 1)
                if remaining <= 0:
                    entry["status"] = "finished"
                    entry.pop("remaining_ticks", None)
                else:
                    entry["remaining_ticks"] = remaining
                changed = True
            if remaining <= 0:
                completed += 1
                if details.get("house") in controlled:
                    events.append(("alert", f"{entry['name']} completed in {details.get('name') or pid}.", pid))
        if changed:
            patches[details["_id"]] = {"buildings_state": states, "buildings": [item["name"] for item in states]}
            updated += 1
    db.province_details.update_batch(patches, take_ownership=True)
    return {"updated": updated, "completed": completed, "events": events}


def run_migration_tick(turn=None):
    all_details = list(db.province_details.find({}, {"_id": 0}))
    map_doc = simulation_map()
    lanes = migration_lanes(all_details,turn)
    migration_routes, migration_totals, migration_debug = calculate_migration_routes(map_doc, all_details, lanes)
    db.migration_routes.update_one(
        {"name": "current"},
        {
            "name": "current",
            "lanes": lanes,
            "routes": migration_routes,
            "totals": migration_totals,
            "debug": migration_debug,
            "updated_at": datetime.datetime.utcnow(),
        },
        upsert=True,
    )
    return {"routes": len(migration_routes)}


def collect_taxes(day,freight=None,events=None):
    from game.treasury import save_books
    with db.transaction():
        books = {}
        total = _settle_taxes(day,freight,events,books)
        save_books(books)
        return total


def _settle_taxes(day,freight,events,books):
    receipts = {}
    market = current_market() if freight is not None else {}
    stewardship = {h["name"]: h.get("court", {}).get("steward", 0) for h in db.houses.find()}
    patches = {}
    for province in db.province_details.snapshot():
        if province.get("is_sea"):
            continue
        name = province.get("house")
        base = province.get("tax_base_remaining")
        if freight is not None:
            base = taxable_base(province,freight.get(province["id"],{}),market)
        elif base is None or "tax_base" not in province and not base:
            base = calculate_tax_base(province)
        rate,amount,carry = weekly_tax(province,base,stewardship.get(name,0),day.year)
        receipts.setdefault(name, []).append(dict(pid=province["id"], name=province.get("name") or province["id"],
                                                  paid=amount))
        account = dict(date=str(day.year), income=amount, rate=rate,
                       population=province.get("population", 0),
                       prosperity=round(province.get("prosperity", 0), 1),
                       food=round((province.get("stockpiles") or {}).get("Food", 0)))
        patches[province["_id"]] = {
            "tax_carry":carry,"accounts": [account] + province.get("accounts", [])[:11]}
    db.province_details.update_batch(patches, take_ownership=True)
    total = 0
    houses = {h["id"]:h for h in db.houses.find()}
    balances = {}
    for house in houses.values():
        rows = receipts.get(house["name"], [])
        amount = sum(row["paid"] for row in rows)
        post_gold(house, amount, "Settlement taxes", (day - EPOCH).days, receipts=rows,books=books,balances=balances)
        if house.get("owner_id") == PLAYER_ID:
            total += amount
    # Bottom-up settlement keeps transfers independent of database row order.
    received = {}
    for rank in ("Minor lord", "Warden"):
        for h in houses.values():
            if h.get("rank") != rank:
                continue
            parent = houses.get(h.get("overlord_id"))
            if not parent or parent["id"] == h["id"]:
                continue
            gross = sum(r["paid"] for r in receipts.get(h["name"], [])) + received.get(h["id"],0)
            due,remainder = divmod(max(0,gross*h.get("dues",20))+h.get("dues_carry",0),100)
            balances[h["_id"]]["dues_carry"]=remainder
            received[parent["id"]] = received.get(parent["id"],0)+due
            post_gold(h,-due,f"Feudal tax to {parent['name']}",(day-EPOCH).days,books=books,balances=balances)
            post_gold(parent,due,f"Feudal tax from {h['name']}",(day-EPOCH).days,books=books,balances=balances)
            total += due*(int(parent.get("owner_id")==PLAYER_ID)-int(h.get("owner_id")==PLAYER_ID))
    from game.conflicts import forces
    from game.payroll import desertions
    from game.treasury import payroll
    troops = forces()
    for h in houses.values():
        bill = payroll(h, troops)
        paid = pay_soldiers(h, troops, (day-EPOCH).days,books=books,balances=balances)
        if paid < bill["wages"]:
            lost = desertions(h, troops[h["name"]], bill["wages"]-paid, bill["wages"])
            if lost and h.get("owner_id")==PLAYER_ID and events is not None:
                events.append(("news", f"{h['name']} · {lost:,} soldiers deserted. Paid {paid} of {bill['wages']} gold in weekly wages.",
                               h.get("capital_province_id"), "military"))
        if h.get("owner_id") == PLAYER_ID:
            total -= paid
    db.houses.update_batch(balances, take_ownership=True)
    return total


def annual_report(year):
    houses = list(db.houses.find({"owner_id": PLAYER_ID}))
    provinces = list(db.province_details.find({"house": {"$in": [h["name"] for h in houses]}}))
    population = sum(p.get("population", 0) for p in provinces)
    treasury = sum(h.get("treasury", 0) for h in houses)
    message = f"{year} closed with {len(provinces)} provinces, {population:,} residents and {treasury:,} in the treasury."
    db.annual_reports.update_one({"year": year}, {"message": message}, upsert=True)
    return message


@contextmanager
def _tick_collection():
    # Forecasts build many short-lived containers. Let more of them expire
    # by reference counting before scanning them for cycles. Keep GC enabled.
    previous = gc.get_threshold()
    if previous[0] == 0 or previous[0] >= 50000:
        yield
        return
    gc.set_threshold(50000, *previous[1:])
    try:
        yield
    finally:
        gc.set_threshold(*previous)


def run_tick_job(job_id, selected, requested_by=None, *, day=None, defer_news=None):
    start_time = datetime.datetime.utcnow()
    db.tick_jobs.update_one(
        {"_id": job_id},
        {"status": "running", "started_at": start_time},
    )
    order = [
        ("replies", "Diplomatic replies"),
        ("season", "Season Tick"),
        ("resource", "Resource Tick"),
        ("dynasty", "Noble families"),
        ("population", "Population Tick"),
        ("prosperity", "Prosperity Tick"),
        ("building", "Building Tick"),
        ("military", "Military Tick"),
        ("movement", "Movement Tick"),
        ("command", "Command Tick"),
        ("trade", "Trade Tick"),
        ("tax", "Weekly taxes"),
        ("migration", "Migration Tick"),
        ("report", "Year in review"),
        ("intrigue", "Court politics"),
        ("council", "Rival councils"),
        ("reinforce", "Border defense"),
    ]
    results = []
    freight = logistics = funding = None
    alerts = []
    news = []
    news_categories = []
    events = []
    if day and season(day) != season(day - datetime.timedelta(days=WEEK)):
        news.append(f"{season(day)} begins")
        news_categories.append("realm")
    try:
        with db.transaction(), _tick_collection(), tick_snapshots(), weekly_roads(), weekly_economy(), roundtrip.weekly():
            for key, label in order:
                if key not in selected:
                    continue
                if key in ("replies", "council") and day:
                    if key == "replies":
                        from game.envoys import review as envoys
                        from game import ultimatums, war_aims
                        events.extend(ultimatums.review((day-EPOCH).days))
                        events.extend(war_aims.review((day-EPOCH).days))
                        events.extend(envoys((day-EPOCH).days))
                    if key == "council":
                        events.extend(tagged(collect_tribute((day - EPOCH).days), "diplomacy"))
                        events.extend(tagged(review_crown((day - EPOCH).days), "crown"))
                        events.extend(feudal_council((day - EPOCH).days))
                        events.extend(tagged(royal_council((day - EPOCH).days), "crown"))
                    decisions = run_council((day - EPOCH).days, replies=key == "replies")
                    if key == "council":
                        from game.operations import review as operation_review
                        events.extend(tagged(operation_review((day-EPOCH).days),"military"))
                        events.extend(review_trade_deals((day - EPOCH).days))
                        from game.envoys import initiatives
                        events.extend(initiatives((day-EPOCH).days))
                    events.extend(tagged(decisions, "diplomacy"))
                    results.append(dict(label=label, status="complete", message=f"{len(decisions)} diplomatic and military reports."))
                elif key == "intrigue" and day:
                    reports = advance_intrigue((day - EPOCH).days)
                    events.extend(tagged(reports, "intrigue"))
                    results.append(dict(label=label, status="complete", message=f"{len(reports)} political reports."))
                elif key == "reinforce" and day:
                    events.extend(tagged(reinforce(), "military"))
                elif key == "season":
                    outcome = run_season_tick(day) if day else run_season_tick()
                    results.append({
                        "label": label,
                        "status": "complete",
                        "message": (
                            f"{outcome.get('updated', 0)} provinces updated. "
                            f"Global temp offset: {outcome.get('temp_offset', 0):+.2f}\u00b0, "
                            f"trend: {outcome.get('trend', 0):+.4f}\u00b0/tick"
                        ),
                    })
                elif key == "resource":
                    outcome = run_resource_tick()
                    freight = outcome["freight"]
                    logistics = outcome["logistics"]
                    funding = outcome["funding"]
                    events.extend(tagged(outcome["events"], "economy"))
                    results.append({"label": label, "status": "complete", "message": f"{outcome.get('updated', 0)} provinces updated."})
                elif key == "dynasty" and day:
                    events.extend(tagged(advance_families(day), "dynasty"))
                    from game.envoys import review_marriages
                    review_marriages()
                    results.append(dict(label=label, status="complete", message="Households updated."))
                elif key == "population":
                    outcome = run_population_tick((day-EPOCH).days if day else None)
                    results.append({"label": label, "status": "complete", "message": f"{outcome.get('updated', 0)} provinces updated."})
                elif key == "prosperity":
                    outcome = run_prosperity_tick(freight, logistics)
                    results.append({"label": label, "status": "complete", "message": f"{outcome.get('updated', 0)} provinces updated."})
                elif key == "building":
                    outcome = run_building_tick(funding)
                    events.extend(tagged(outcome.get("events", []), "construction"))
                    results.append(
                        {
                            "label": label,
                            "status": "complete",
                            "message": f"{outcome.get('completed', 0)} buildings finished in {outcome.get('updated', 0)} provinces.",
                        }
                    )
                elif key == "military":
                    if day:
                        from game.levies import review as review_levies
                        review_levies((day-EPOCH).days)
                    from game.naval import advance_shipyards
                    events.extend(tagged(advance_shipyards(), "military"))
                    outcome = run_unit_training_tick()
                    events.extend(tagged(outcome.get("events", []), "military"))
                    results.append(
                        {
                            "label": label,
                            "status": "complete",
                            "message": f"{outcome.get('completed', 0)} units finished training in {outcome.get('updated', 0)} provinces.",
                        }
                    )
                elif key == "movement":
                    outcome = run_unit_movement_tick()
                    from game.accords import trespass
                    events.extend(trespass(db.campaign.find_one()["turn"]+WEEK))
                    from game.warnings import review as warning_review
                    events.extend(warning_review(db.campaign.find_one()["turn"]+WEEK))
                    events.extend(tagged(outcome.get("events", []), "military"))
                    results.append(
                        {
                            "label": label,
                            "status": "complete",
                            "message": f"{outcome.get('arrived', 0)} units arrived, {outcome.get('advanced', 0)} armies advanced, {outcome.get('fights', 0)} battles.",
                        }
                    )
                elif key == "command":
                    outcome = run_house_command_tick((day - EPOCH).days if day else None)
                    events.extend(outcome.get("events", []))

                    results.append(
                        {
                            "label": label,
                            "status": "complete",
                            "message": (
                                f"{outcome.get('processed', 0)} processed "
                                f"({outcome.get('completed', 0)} completed, {outcome.get('failed', 0)} failed)."
                            ),
                        }
                    )
                elif key == "trade":
                    outcome = run_trade_tick_sync(requested_by)
                    if outcome["status"] == "failed":
                        raise RuntimeError(outcome["message"])
                    results.append({"label": label, "status": outcome.get("status", "complete"), "message": outcome.get("message", "")})
                elif key == "tax" and day:
                    message = f"Weekly income: {collect_taxes(day,freight,events):,}"
                    results.append(dict(label=label, status="complete", message=message))
                elif key == "report" and day:
                    message = annual_report(day.year - 1)
                    alerts.append(message)
                    results.append(dict(label=label, status="complete", message=message))
                elif key == "migration":
                    outcome = run_migration_tick((day-EPOCH).days if day else None)
                    results.append(
                        {
                            "label": label,
                            "status": "complete",
                            "message": f"{outcome.get('routes', 0)} routes updated.",
                        }
                    )
            campaign = db.campaign.find_one({"_id": "info"})
            popup_ids = []
            if campaign:
                repatriate_guests()
                from game.commitments import refresh
                refresh(campaign["turn"]+WEEK)
                if day and date_for(campaign["turn"] + WEEK) != day:
                    raise ValueError("This week was already processed")
                db.campaign.update_one({"_id": "info"}, {"turn": campaign["turn"] + WEEK})
                ids = publish(events + [("alert", text, None) for text in alerts]
                        + [("news", text, None, cat) for text, cat in zip(news, news_categories)], campaign["turn"] + WEEK, defer=defer_news) or []
                popup_ids = (ids[len(events):len(events)+len(alerts)]
                             + [ids[i] for i, e in enumerate(events) if e[0] == "alert"]
                             + ids[len(events)+len(alerts):])
            finished_at = datetime.datetime.utcnow()
            db.tick_jobs.update_one(
                {"_id": job_id},
                {
                    "status": "finished",
                    "finished_at": finished_at,
                    "duration_seconds": (finished_at - start_time).total_seconds(),
                    "requested_by": requested_by,
                    "results": results,
                    "alerts": alerts + [text for kind, text, _, _ in events if kind == "alert"],
                    "notice_ids": popup_ids,
                    "notice_categories": (["realm"] * len(alerts)
                        + [cat for kind, _, _, cat in events if kind == "alert"] + news_categories),
                    "news": news,
                    "game_date": day_label(campaign["turn"] + WEEK) if campaign else None,
                },
            )
    except Exception as exc:
        logging.exception("Tick job failed.")
        finished_at = datetime.datetime.utcnow()
        db.tick_jobs.update_one(
            {"_id": job_id},
            {
                "status": "failed",
                "finished_at": finished_at,
                "duration_seconds": (finished_at - start_time).total_seconds(),
                "error": str(exc),
                "requested_by": requested_by,
                "results": [],
            },
        )
