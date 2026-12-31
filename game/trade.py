from collections import Counter
from game import travel
import datetime
from functools import lru_cache
import logging
from game.economy import (
    district_plan,
    planned_flows,
)
from game.rules import clamp, load_schema_defaults, load_trade_prices, load_trade_rules
from game.world import simulation_map
from game.storage import db
from game.player import PLAYER_ID
from game.logistics import Logistics
from game.caravans import UNITS_PER_MOUNT, freight_plan, mount_cost
from game.world import (
    build_province_adjacency,
    build_shortest_path,
)


def build_player_trade_totals():
    return freight_plan()[0]


def player_land(provinces):
    names = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    return {p["id"] for p in provinces if p.get("id") and p.get("house") in names}


def current_market():
    """Expire both ends of old automatic trades together, including transit bonuses."""
    market = db.trade_routes.find_one({"name": "current"})
    if not market:
        return {}
    names = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
    excluded = {p["id"] for name in names for p in db.province_details.find({"house":name}) if p.get("id")}
    if not market.get("domestic") or market.get("excluded") != sorted(excluded):
        market, _ = _rebuild_market()
    return market


def _rebuild_market():
    provinces = db.province_details.snapshot()
    world = simulation_map()
    trades, totals, prosperity, costs, transfers, debug = calculate_trade_routes(world, provinces)
    routes, summary = build_trade_storage(trades, debug, load_trade_rules())
    market = dict(name="current", domestic=True, routes=routes, totals=totals, prosperity_totals=prosperity,
                  money_costs=costs, money_transfers=transfers, debug=summary,
                  excluded=sorted(player_land(provinces)), updated_at=datetime.datetime.utcnow())
    db.trade_routes.update_one({"name": "current"}, market, upsert=True)
    return market, len(trades)


def run_trade_tick_sync(requested_by=None):
    start_time = datetime.datetime.utcnow()
    job_doc = {
        "status": "running",
        "created_at": start_time,
        "started_at": start_time,
        "requested_by": requested_by,
    }
    job_result = db.trade_tick_jobs.insert_one(job_doc)
    try:
        market, count = _rebuild_market()
        trade_totals = market["totals"]
        finished_at = datetime.datetime.utcnow()
        db.trade_tick_jobs.update_one(
            {"_id": job_result},
            {
                "status": "finished",
                "finished_at": finished_at,
                "duration_seconds": (finished_at - start_time).total_seconds(),
                "trade_count": count,
                "province_count": len(trade_totals),
                "requested_by": requested_by,
            },
        )
        return {"status": "complete", "message": f"{count} routes updated."}
    except Exception as exc:
        logging.exception("Trade tick failed.")
        finished_at = datetime.datetime.utcnow()
        db.trade_tick_jobs.update_one(
            {"_id": job_result},
            {
                "status": "failed",
                "finished_at": finished_at,
                "duration_seconds": (finished_at - start_time).total_seconds(),
                "error": str(exc),
                "requested_by": requested_by,
            },
        )
        return {"status": "failed", "message": "Trade tick failed."}


@lru_cache(maxsize=4096)
def _domestic_road(network, seller, buyer):
    """An unchanged, connected, safe land network retains its established path."""
    return tuple(build_shortest_path(dict(network),seller,buyer,{}))


def calculate_trade_routes(map_doc, provinces):
    from game.provisions import food_target, forecast
    from game import roundtrip
    temperatures = forecast()
    targets = {}
    plans = {pid:(plan["_id"],town) for plan in db.strategies.snapshot()
             for pid,town in plan["assessment"].get("towns",{}).items()}
    ids = {h["name"]:h["id"] for h in db.houses.find()}
    places_by_id = {p["id"]:p for p in provinces}
    from game import naval
    idle_by_source = Counter()
    for vehicle in roundtrip.states().values():
        if not vehicle.get("active") and not vehicle.get("by_sea"):
            idle_by_source[vehicle["home"]]+=vehicle["capacity"]
    hold_by_source={pid:sum(naval.holds(p)) for pid,p in places_by_id.items()}
    inbound = {}
    costs = travel.entry_costs(places_by_id)
    for trip in db.caravans.snapshot():
        # The freight forecast below already includes this week's arrivals.
        if travel.eta(trip,places_by_id,costs) <= 1:
            continue
        key = trip["destination"],trip["receiver"],trip["resource"]
        inbound[key] = inbound.get(key,0) + trip["amount"]
    excluded = player_land(provinces)
    provinces = [p for p in provinces if p.get("id") not in excluded]
    defaults = load_schema_defaults()
    rules = load_trade_rules()
    prices_doc = load_trade_prices()
    base_prices = prices_doc.get("prices", {}) if isinstance(prices_doc, dict) else {}
    resources = defaults.get("resources", [])
    if not isinstance(resources, list):
        resources = []

    net_price_slope = float(rules.get("net_price_slope", 0.05))
    stockpile_price_slope = float(rules.get("stockpile_price_slope", 0.02))
    min_price = float(rules.get("min_price", 1))
    max_price = float(rules.get("max_price", 1000))
    money_cost_per_unit = float(rules.get("money_cost_per_unit", 1))
    mounts_trade_money_cost_per_unit = float(rules.get("mounts_trade_money_cost_per_unit", 0.05))
    trade_chunk_pct = float(rules.get("trade_chunk_pct", 0.05))
    min_trade_amount = int(round(float(rules.get("min_trade_amount", 1))))
    min_net_improvement = float(rules.get("min_net_improvement", 0.01))
    trade_max_iterations = int(round(float(rules.get("max_trade_iterations", 1_000_000))))
    store_trade_deals = str(rules.get("store_trade_deals", "false")).lower() in ("1", "true", "yes")
    max_trade_routes_store = int(round(float(rules.get("max_trade_routes_store", 5000))))
    max_trade_debug_stops = int(round(float(rules.get("max_trade_debug_stops", 50))))
    prosperity_price_multiplier = float(rules.get("prosperity_price_multiplier", 0.001))
    siphon_max = float(rules.get("siphon_max", 0.7))
    siphon_log_scale = float(rules.get("siphon_log_scale", 1))

    sea_map = {p.get("id"): p.get("is_sea", False) for p in provinces if p.get("id")}
    # Domestic transfers never cross another house's land. Foreign deals
    # are evaluated separately after domestic routes have been budgeted.
    owners = {p["id"]:p.get("house") for p in provinces if not p.get("is_sea") and not p.get("siege")}
    adjacency = {pid:{n for n in neighbors if n in owners and owners[n] == owners[pid]}
                 for pid,neighbors in build_province_adjacency(map_doc).items() if pid in owners}
    # Exclude roads where a hostile patrol currently beats the escorts.
    # Test an imaginary crossing without committing an interception.
    at_war = {w["house"] for w in db.house_relations.find({"relation":"war"})}
    logistics = Logistics({p["id"]:p for p in db.province_details.snapshot()}).plan(({},{}))
    if at_war:
        for a,edges in adjacency.items():
            if owners[a] not in at_war:
                continue
            for b in list(edges):
                if a>=b:
                    continue
                probe = dict(_id="forecast",sender=owners[a],receiver=owners[a],path=[a,b],step=0)
                if logistics.intercept(probe,set()):
                    edges.discard(b)
                    adjacency[b].discard(a)
    regions = {}
    for root in adjacency:
        if root in regions:
            continue
        regions[root] = root
        frontier = [root]
        for pid in frontier:
            for neighbor in adjacency[pid]:
                if neighbor not in regions:
                    regions[neighbor] = root
                    frontier.append(neighbor)

    local_net_by_province = {}
    stockpiles_by_province = {}
    for details in provinces:
        pid = details.get("id")
        if not pid:
            continue
        building_effects = district_plan(details)
        resource_flows = planned_flows(logistics.garrisons.get(pid,details), building_effects,
                                                  army_charges=logistics.charges[pid])
        owner, old = plans.get(pid,(None,{}))
        targets[pid] = dict(old["targets"]) if old and owner==ids.get(details.get("house")) else {}
        if not old or owner!=ids.get(details.get("house")):
            from game.planning import commitments
            targets[pid].update(commitments(building_effects,resource_flows)[0])
        targets[pid]["Food"] = max(targets[pid].get("Food",0),
                                   food_target(details,building_effects,resource_flows,temperatures))
        local_net_by_province[pid] = resource_flows.get("local_net_production", {})
        stockpiles_by_province[pid] = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}

    available = {pid: stock.copy() for pid, stock in stockpiles_by_province.items()}
    trades = []
    by_route = {}
    domestic_paths = {}
    trade_totals = {}
    prosperity_totals = {}
    money_costs = {}
    money_transfers = {}
    player_trade_totals = freight_plan(logistics=logistics)[0]
    debug = {
        "iterations": 0,
        "trades": 0,
        "stops": [],
        "max_buyer_price": None,
        "min_seller_price": None,
        "max_shipping_cost": 0,
        "resources": {},
        "layers": [],
    }

    def get_base_price(resource):
        return float(base_prices.get(resource, 10))

    def compute_local_price(pid, resource, local_net, stockpile):
        base_price = get_base_price(resource)
        price = base_price - (local_net * net_price_slope) - (stockpile * stockpile_price_slope)
        return clamp(price, min_price, max_price)

    resource_order = [res for res in resources if res != "Mounts"] + (["Mounts"] if "Mounts" in resources else [])

    def run_layer(layer_name, province_ids):
        groups = {}
        for pid in province_ids:
            groups.setdefault(regions.get(pid, pid), []).append(pid)
        for group in groups.values():
            if len(group) > 1:
                settle_region(layer_name, group)

    def settle_region(layer_name, province_ids):
        network = None
        # When a town faces hunger before a second caravan could arrive, pool
        # emergency food by weeks of cover. Never release stock to foreign buyers.
        draw = {pid:max(0,-local_net_by_province[pid].get("Food",0)) for pid in province_ids}
        food = {pid:stockpiles_by_province[pid].get("Food",0) for pid in province_ids}
        reserve_food = {}
        if (all(pid in plans and plans[pid][0]==ids.get(owners[pid]) for pid in province_ids)
                and any(draw[pid] and food[pid]<3*draw[pid] for pid in province_ids)):
            # Hold at least one week of meals even if a harvest is expected.
            meals = {pid:max(1,plans[pid][1]["use"].get("Food",0)) for pid in province_ids}
            cover = min(3,sum(max(0,f) for f in food.values())/sum(meals.values()))
            for pid in province_ids:
                minimum = max(meals[pid],round(cover*meals[pid]))
                if draw[pid] or food[pid]>3*meals[pid]:
                    reserve_food[pid] = min(targets[pid]["Food"],minimum) if draw[pid] else 3*meals[pid]
        layer_stats = {"name": layer_name, "resources": {}}
        for resource in resource_order:
            iter_count = 0
            max_iterations = max(1, trade_max_iterations)
            debug["resources"].setdefault(
                resource,
                {
                    "iterations": 0,
                    "trades": 0,
                    "stop_reason": None,
                    "max_buyer_price": None,
                    "min_seller_price": None,
                    "max_shipping_cost": 0,
                },
            )
            layer_stats["resources"][resource] = {"iterations": 0, "trades": 0, "stop_reason": None}
            # Only the two parties change balances after each match.
            changed = province_ids
            price_by_province = {}
            demand_by_province = {}
            supply_by_province = {}
            while True:
                iter_count += 1
                if iter_count >= max_iterations:
                    logging.error(
                        "TRADE TICK SAFETY CAP HIT layer=%s resource=%s iterations=%s",
                        layer_name,
                        resource,
                        iter_count,
                    )
                    debug["stops"].append({"resource": resource, "reason": "safety_cap_hit", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "safety_cap_hit"
                    layer_stats["resources"][resource]["stop_reason"] = "safety_cap_hit"
                    break
                for pid in changed:
                    local_net = local_net_by_province.get(pid, {})
                    trade_delta = trade_totals.get(pid, {}).get(resource, 0) if isinstance(trade_totals.get(pid), dict) else 0
                    player_delta = player_trade_totals.get(pid, {}).get(resource, 0) if isinstance(player_trade_totals.get(pid), dict) else 0
                    local_val = float(local_net.get(resource, 0) or 0) + float(trade_delta or 0) + float(player_delta or 0)
                    stock_val = float(stockpiles_by_province.get(pid, {}).get(resource, 0) or 0)
                    # Routes apply once before the next weekly market. Both sides
                    # must converge on the same projected balance after each deal.
                    reserve = targets[pid].get(resource,0)
                    if resource=="Food":
                        reserve = reserve_food.get(pid,reserve)
                    balance = stock_val + trade_delta + min(0,player_delta) - reserve
                    if not reserve:
                        balance += min(0,local_net.get(resource,0))
                    arriving = inbound.get((pid,owners.get(pid),resource),0) + max(0,player_delta)
                    demand = int(max(0, -balance-arriving))
                    stock = available.get(pid, {})
                    mounts = max(0, int(stock.get("Mounts", 0))-targets[pid].get("Mounts",0))
                    capacity = mounts * UNITS_PER_MOUNT + idle_by_source[pid]
                    # Existing vessels are also transport capacity; freight rechecks the specific route.
                    capacity += hold_by_source[pid]
                    supply = int(max(0, min(balance, stock.get(resource, 0), capacity)))
                    price_by_province[pid] = compute_local_price(pid, resource, local_val, stock_val)
                    demand_by_province[pid] = demand
                    supply_by_province[pid] = supply

                buyer_id = None
                buyer_price = None
                for pid, demand in demand_by_province.items():
                    if demand <= 0:
                        continue
                    price = price_by_province.get(pid)
                    if buyer_price is None or price > buyer_price:
                        buyer_id = pid
                        buyer_price = price

                seller_id = None
                seller_price = None
                for pid, supply in supply_by_province.items():
                    if supply <= 0:
                        continue
                    price = price_by_province.get(pid)
                    if seller_price is None or price < seller_price:
                        seller_id = pid
                        seller_price = price

                if buyer_id is None or seller_id is None:
                    debug["stops"].append({"resource": resource, "reason": "no_buyer_or_seller", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "no_buyer_or_seller"
                    layer_stats["resources"][resource]["stop_reason"] = "no_buyer_or_seller"
                    break

                changed = (seller_id, buyer_id)
                if changed not in domestic_paths:
                    if network is None:
                        # Ownership, sieges and hostile patrols have already cut
                        # the graph. A changed component gets a new cache key.
                        network = tuple((pid,tuple(sorted(adjacency[pid]))) for pid in province_ids)
                    domestic_paths[changed] = list(_domestic_road(network,seller_id,buyer_id))
                path = domestic_paths[changed]
                if not path:
                    debug["stops"].append({"resource": resource, "reason": "no_path", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "no_path"
                    layer_stats["resources"][resource]["stop_reason"] = "no_path"
                    break

                land_edges = 0
                sea_edges = 0
                for idx in range(len(path) - 1):
                    a = path[idx]
                    b = path[idx + 1]
                    if not sea_map.get(a, False) and not sea_map.get(b, False):
                        land_edges += 1
                    else:
                        sea_edges += 1

                mounts_trade_delta = trade_totals.get(buyer_id, {}).get("Mounts", 0) if isinstance(trade_totals.get(buyer_id), dict) else 0
                mounts_player_delta = player_trade_totals.get(buyer_id, {}).get("Mounts", 0) if isinstance(player_trade_totals.get(buyer_id), dict) else 0
                mounts_price = compute_local_price(
                    buyer_id,
                    "Mounts",
                    float(local_net_by_province.get(buyer_id, {}).get("Mounts", 0) or 0) + float(mounts_trade_delta or 0) + float(mounts_player_delta or 0),
                    float(stockpiles_by_province.get(buyer_id, {}).get("Mounts", 0) or 0),
                )
                land_cost_value = 0 if resource == "Mounts" else mounts_price / UNITS_PER_MOUNT
                sea_cost_value = sea_edges * money_cost_per_unit
                shipping_cost_value = land_cost_value + sea_cost_value
                debug["max_shipping_cost"] = max(debug["max_shipping_cost"], shipping_cost_value)
                debug["resources"][resource]["max_shipping_cost"] = max(
                    debug["resources"][resource]["max_shipping_cost"],
                    shipping_cost_value,
                )

                net_improvement = buyer_price - shipping_cost_value - seller_price
                relief = resource=="Food" or targets[buyer_id].get(resource,0)>0
                if not relief and net_improvement <= min_net_improvement:
                    debug["stops"].append({"resource": resource, "reason": "price_gap_too_small", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "price_gap_too_small"
                    layer_stats["resources"][resource]["stop_reason"] = "price_gap_too_small"
                    break

                demand = demand_by_province.get(buyer_id, 0)
                supply = supply_by_province.get(seller_id, 0)
                raw_trade_amount = min(demand, supply) * trade_chunk_pct
                if resource == "Mounts":
                    trade_amount = int(round(raw_trade_amount))
                else:
                    trade_amount = max(min_trade_amount, int(round(raw_trade_amount)))
                trade_amount = min(trade_amount, demand, supply)
                if trade_amount <= 0:
                    debug["stops"].append({"resource": resource, "reason": "trade_amount_zero", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "trade_amount_zero"
                    layer_stats["resources"][resource]["stop_reason"] = "trade_amount_zero"
                    break


                payment_per_unit = buyer_price - shipping_cost_value
                # Domestic relief still uses wagons and mounts. No profit or
                # prosperity is credited when the route cannot cover its costs.
                if relief and payment_per_unit < seller_price:
                    payment_per_unit = 0
                elif payment_per_unit < seller_price:
                    debug["stops"].append({"resource": resource, "reason": "payment_below_seller", "layer": layer_name})
                    debug["resources"][resource]["stop_reason"] = "payment_below_seller"
                    layer_stats["resources"][resource]["stop_reason"] = "payment_below_seller"
                    break

                # Deals between the same towns for one good share a caravan.
                route_key = (resource, seller_id, buyer_id)
                existing = by_route.get(route_key)
                prior = existing["amount"] if existing else 0
                vehicle=roundtrip.current(seller_id,buyer_id,places_by_id)
                # Actual departure chooses the mode, is limited by the vehicle
                # capacity and pays creation costs only if not already built.
                cost = 0 if vehicle else mount_cost(prior + trade_amount, resource) - mount_cost(prior, resource)
                cost = min(cost,max(0,int(available[seller_id].get("Mounts",0))))
                trade_totals.setdefault(seller_id, {}).setdefault("Mounts", 0)
                trade_totals[seller_id]["Mounts"] -= cost
                available[seller_id]["Mounts"] -= cost
                available[seller_id][resource] -= trade_amount

                money_cost = trade_amount * sea_edges * money_cost_per_unit
                if resource == "Mounts" and mounts_trade_money_cost_per_unit > 0:
                    money_cost += trade_amount * mounts_trade_money_cost_per_unit
                if money_cost > 0:
                    money_costs[buyer_id] = money_costs.get(buyer_id, 0) + money_cost

                payment_total = payment_per_unit * trade_amount
                money_transfers[buyer_id] = money_transfers.get(buyer_id, 0) - payment_total
                money_transfers[seller_id] = money_transfers.get(seller_id, 0) + payment_total

                deal = {
                    "amount": trade_amount,
                    "payment_per_unit": payment_per_unit,
                    "payment_total": payment_total,
                    "shipping_cost_value": shipping_cost_value,
                    "money_cost": money_cost,
                }
                if existing:
                    existing["amount"] += trade_amount
                    existing["payment_total"] += payment_total
                    existing["shipping_cost_total"] += shipping_cost_value
                    existing["money_cost_total"] += money_cost
                    if existing["amount"] > 0:
                        existing["payment_per_unit"] = existing["payment_total"] / existing["amount"]
                    existing["deals"].append(deal)
                else:
                    trades.append(
                        {
                            "resource": resource,
                            "from": seller_id,
                            "to": buyer_id,
                            "amount": trade_amount,
                            "path": path,
                            "land_edges": land_edges,
                            "sea_edges": sea_edges,
                            "payment_per_unit": payment_per_unit,
                            "payment_total": payment_total,
                            "shipping_cost_total": shipping_cost_value,
                            "money_cost_total": money_cost,
                            "deals": [deal],
                        }
                    )
                    by_route[route_key] = trades[-1]
                debug["iterations"] += 1
                debug["trades"] += 1
                debug["resources"][resource]["iterations"] += 1
                debug["resources"][resource]["trades"] += 1
                layer_stats["resources"][resource]["iterations"] += 1
                layer_stats["resources"][resource]["trades"] += 1
                debug["max_buyer_price"] = buyer_price if debug["max_buyer_price"] is None else max(debug["max_buyer_price"], buyer_price)
                debug["min_seller_price"] = seller_price if debug["min_seller_price"] is None else min(debug["min_seller_price"], seller_price)
                debug["resources"][resource]["max_buyer_price"] = (
                    buyer_price
                    if debug["resources"][resource]["max_buyer_price"] is None
                    else max(debug["resources"][resource]["max_buyer_price"], buyer_price)
                )
                debug["resources"][resource]["min_seller_price"] = (
                    seller_price
                    if debug["resources"][resource]["min_seller_price"] is None
                    else min(debug["resources"][resource]["min_seller_price"], seller_price)
                )

                trade_totals.setdefault(seller_id, {}).setdefault(resource, 0)
                trade_totals.setdefault(buyer_id, {}).setdefault(resource, 0)
                trade_totals[seller_id][resource] -= trade_amount
                trade_totals[buyer_id][resource] += trade_amount

                prosperity_gain = payment_total * prosperity_price_multiplier
                if prosperity_gain > 0:
                    hops = max(1, len(path) - 1)
                    siphon_fraction = siphon_max * (1 - (1 + hops) ** (-siphon_log_scale))
                    siphon_total = prosperity_gain * siphon_fraction
                    remaining = prosperity_gain - siphon_total
                    prosperity_totals[seller_id] = prosperity_totals.get(seller_id, 0) + (remaining / 2)
                    prosperity_totals[buyer_id] = prosperity_totals.get(buyer_id, 0) + (remaining / 2)
                    siphon_nodes = [pid for pid in path[1:-1] if not sea_map.get(pid, False)]
                    if siphon_nodes:
                        per_node = siphon_total / len(siphon_nodes)
                        for pid in siphon_nodes:
                            prosperity_totals[pid] = prosperity_totals.get(pid, 0) + per_node

        debug["layers"].append(layer_stats)

    holdings = {}
    for pid,owner in owners.items():
        holdings.setdefault(owner,[]).append(pid)
    for house in db.houses.find():
        run_layer(f"house:{house['id']}", holdings.get(house["name"],()))

    debug["store_trade_deals"] = store_trade_deals
    debug["max_trade_routes_store"] = max_trade_routes_store
    debug["max_trade_debug_stops"] = max_trade_debug_stops
    return trades, trade_totals, prosperity_totals, money_costs, money_transfers, debug


def compress_trade_debug(debug, max_stops=50):
    if not isinstance(debug, dict):
        return {}
    compact = {
        "iterations": debug.get("iterations"),
        "trades": debug.get("trades"),
        "max_buyer_price": debug.get("max_buyer_price"),
        "min_seller_price": debug.get("min_seller_price"),
        "max_shipping_cost": debug.get("max_shipping_cost"),
        "resources": debug.get("resources"),
        "layers": debug.get("layers"),
    }
    stops = debug.get("stops", [])
    if isinstance(stops, list):
        compact["stops"] = stops[-max_stops:] if max_stops > 0 else []
        compact["stops_truncated"] = max(0, len(stops) - len(compact["stops"]))
    return compact


def build_trade_storage(trades, debug, rules):
    store_deals = str(rules.get("store_trade_deals", "false")).lower() in ("1", "true", "yes")
    max_routes = int(round(float(rules.get("max_trade_routes_store", 5000))))
    max_stops = int(round(float(rules.get("max_trade_debug_stops", 50))))
    trimmed = []
    for route in trades:
        if not isinstance(route, dict):
            continue
        entry = {
            "resource": route.get("resource"),
            "from": route.get("from"),
            "to": route.get("to"),
            "amount": route.get("amount"),
            "path": route.get("path"),
            "land_edges": route.get("land_edges"),
            "sea_edges": route.get("sea_edges"),
            "payment_per_unit": route.get("payment_per_unit"),
            "payment_total": route.get("payment_total"),
            "shipping_cost_total": route.get("shipping_cost_total"),
            "money_cost_total": route.get("money_cost_total"),
        }
        if store_deals and route.get("deals"):
            entry["deals"] = route.get("deals")
        trimmed.append(entry)
    if max_routes > 0 and len(trimmed) > max_routes:
        trimmed.sort(key=lambda item: float(item.get("amount", 0) or 0), reverse=True)
        trimmed = trimmed[:max_routes]
    return trimmed, compress_trade_debug(debug, max_stops)
