from flask import get_flashed_messages, Blueprint, render_template, redirect, url_for, request, jsonify, abort, flash, current_app
from werkzeug.utils import secure_filename
from game.player import PLAYER_ID, PLAYER_NAME
from game.siege import fortify, can_join
from game.deals import respond as answer_trade_offer
from game.warfare import front, terms, cost, release, settle
import datetime
import base64
from game.campaigns import SAVE_ERRORS
import json
import os
import random
from game.display import (
    build_center_meter,
    build_meter_segments,
    format_decimal_value,
    format_meter_value,
    net_change_class,
)
from game.economy import (
    capital_penalty,
    calculate_building_effects,
    calculate_food_mounts_richness,
    calculate_migration_attraction,
    calculate_population_capacity,
    calculate_population_change,
    calculate_prosperity_gain_per_tick,
    calculate_resource_flows,
    calculate_stability,
    calculate_tax_base,
    calculate_temperature,
    calculate_workforce_available,
    calculate_workforce_required,
    describe_terrain,
    generate_richness_for_province,
    merge_resource_totals,
    normalize_resource_key,
    parse_tax_rate,
    province_average_y,
)
from game.engine import BP_MAX, run_migration_tick, run_resource_tick, run_tick_job
from game.orders import RECRUITS_PER_UNIT, run_house_command_tick, withdraw_visitors
from game.rules import (
    clamp,
    default_province_details,
    get_int,
    load_buildings,
    load_richness_rules,
    load_schema_defaults,
    slugify,
)
from game.storage import db, record_id
from game.trade import (
    current_market,
    run_trade_tick_sync,
)
from game import naval
from game.caravans import freight_plan, save_order
from game.formations import organize, roster
from game.logistics import Logistics
from game.world import (
    military_relation,
    army_routes,
    build_province_adjacency,
    compute_reachable_provinces,
    find_province_distance,
    get_house_relation,
)
from helpers.units_helper import load_all_units


from game.bulletin import publish, bulletin, save_events, diplomatic_report
from game.calendar import WEEK, date_for, schedule
from game.dynasty import ensure_families, manage, month
from game.intrigue import decision
from game.crown import grant
from game.edicts import answer, intervene
from game.diplomacy import REASONS, player_action, treaty, war_options
from game.military import armies, halt
from .realm import realm_context
from .panel_cache import panel_reads

map_routes = Blueprint('map_routes', __name__)
HOUSE_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def save_house_crest(file_storage, house_id):
    if not file_storage or not file_storage.filename:
        return None
    _, ext = os.path.splitext(file_storage.filename)
    ext = ext.lower()
    if ext not in HOUSE_ALLOWED_EXTENSIONS:
        return None
    filename = secure_filename(f"{house_id}{ext}")
    image = base64.b64encode(file_storage.read()).decode("ascii")
    db.crests.update_one({"name": filename}, {"image": image}, upsert=True)
    return {"url": url_for("desktop_crest", filename=filename), "key": None}


def get_house_crest_url(house):
    url = (house or {}).get("crest_url") or ""
    return url if url.startswith("/desktop/crests/") else None


def _realm_view(cache):
    # Map geometry and raw town records belong to one campaign revision.
    # Every render adds its own calculated fields to fresh town dictionaries.
    if cache.provinces is None:
        cache.world = db.map_data.find_one({"name": "map"}) or {}
        cache.provinces = map_provinces(cache.world)
    return realm_context(cache.world, [dict(p) for p in cache.provinces])


@map_routes.route("/map")
def map_viewer():
    planner = current_app.extensions.get("next_week")
    if planner:
        planner.prepare()
    with panel_reads() as cache:
        data = _realm_view(cache)
        return render_template("map_viewer.html", **data, revision=cache.version)


@map_routes.get("/api/realm")
def realm_panel():
    from flask import g, make_response
    with panel_reads() as cache:
        if request.headers.get("X-Panel-Prefetch") and not g.panel_only:
            return "", 409
        if request.headers.get("X-Panel-Hit") == cache.version:
            return "", 204
        key = (request.query_string, g.panel_only, g.lazy_upgrades)
        html = cache.entries.get(key)
        if html is None:
            data = _realm_view(cache)
            # Do not rotate the running map's clock ticket.
            template = current_app.jinja_env.get_template("realm_parts.html")
            html = template.render(**data, panel_only=g.panel_only)
            cache.put(key, html)
        else:
            cache.entries.move_to_end(key)
        response = make_response(html)
        response.headers["X-Realm-Revision"] = cache.version
        return response


@map_routes.get("/api/upgrade-preview")
def preview_upgrade():
    with panel_reads() as cache:
        if request.headers.get("X-Panel-Revision") != cache.version:
            return "", 409
        key = (request.args.get("province"), request.args.get("building"))
        forecast = cache.forecasts.get(key)
        if forecast is None:
            return "", 404
        if callable(forecast):
            forecast = cache.forecasts[key] = forecast()
        return forecast


@map_routes.post("/api/envoys")
def diplomatic_envoy():
    from game.envoys import action
    try:
        with db.transaction():
            player=_get_user_house()
            if not player:
                abort(403)
            message=action(player,request.form,db.campaign.find_one()["turn"])
            return jsonify(messages=[message])
    except (TypeError,ValueError) as exc:
        return jsonify(messages=[str(exc)],retry=True)


@map_routes.route("/api/regional-market", methods=["GET","POST"])
def regional_board():
    from game.regional_market import panel
    try:
        with db.transaction():
            player=_get_user_house()
            if not player:abort(403)
            return jsonify(panel(player,request.form))
    except (ValueError,TypeError) as exc:
        return jsonify(error=str(exc)),400


@map_routes.post("/api/trade/offers/<key>")
def trade_response(key):
    decision = request.form.get("decision")
    if decision not in ("accept","decline","preview","cancel","suggest"):
        abort(400)
    try:
        if decision=="suggest":
            from game.envoys import pending_trade
            with db.transaction():
                return jsonify(messages=[pending_trade(key,request.form,db.campaign.find_one()["turn"])])
        message = answer_trade_offer(key, decision in ("accept","preview","suggest"), request.form,
                                     preview=decision=="preview", cancel=decision=="cancel")
        return jsonify(message if isinstance(message,dict) else dict(messages=[message]))
    except ValueError as exc:
        return jsonify(messages=[str(exc)],retry=True)


@map_routes.post("/api/allies/dispatch/<pid>")
def dispatch_allied_aid(pid):
    from game.ally_supply import dispatch
    try:
        with db.transaction():
            return jsonify(messages=[dispatch(pid,request.form)])
    except ValueError as exc:
        return jsonify(messages=[str(exc)],retry=True)


@map_routes.post("/api/allies/<house_id>/supplies/<pid>")
def visitor_supplies(house_id,pid):
    with db.transaction():
        guest = db.houses.find_one({"id":house_id})
        town = db.province_details.find_one({"id":pid})
        if (not guest or not town or not db.houses.find_one({"name":town["house"],"owner_id":PLAYER_ID})
                or military_relation(town["house"],guest["name"]) not in ("ally","vassal")
                or not any(g["owner_house"]==guest["name"] for g in town.get("foreign_units",[]))):
            abort(403)
        allowed = dict(town.get("supply_guests",{}))
        if request.form.get("allow")=="1":
            allowed[guest["name"]] = town["house"]
        else:
            allowed.pop(guest["name"],None)
        db.province_details.update_one({"id":pid},{"supply_guests":allowed})
        return jsonify(messages=["Visiting troop supply permission updated."])


@map_routes.post("/api/allies/<house_id>/withdraw")
def request_withdrawal(house_id):
    with db.transaction():
        ally = db.houses.find_one({"id":house_id})
        if not ally or ally.get("owner_id") == PLAYER_ID:
            abort(403)
        hosts = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})
                 if military_relation(h["name"], ally["name"]) in ("ally", "vassal")}
        if not hosts:
            abort(403)
        town = request.form.get("town") or None
        if town and not db.province_details.find_one({"id":town,"house":{"$in":list(hosts)}}):
            abort(403)
        count, blocked = withdraw_visitors(ally, hosts, town=town)
        messages = []
        if count:
            messages.append(f"{ally['name']} agreed to withdraw. {count} units marching home.")
        if blocked:
            messages.append("No open route home from " + ", ".join(blocked) + ".")
        return jsonify(messages=messages or ["No stationed troops to withdraw."], retry=not count)


@map_routes.post("/api/fortress/<pid>")
def fortress(pid):
    with db.transaction():
        place = db.province_details.find_one({"id":pid})
        if not place or place.get("is_sea"):
            abort(404)
        action = request.form.get("action")
        siege = place.get("siege") or {}
        side = siege.get("attacker") if action == "assault" else place.get("house")
        if not side or not db.houses.find_one({"name":side,"owner_id":PLAYER_ID}):
            abort(403)
        if action == "build":
            try:
                message = fortify(place)
            except ValueError as exc:
                return jsonify(messages=[str(exc)], retry=True)
        elif action in ("assault","sortie") and siege:
            siege[action] = not siege.get(action)
            db.province_details.update_one({"id":pid}, {"siege":siege})
            message = action.title() + (" ordered for next week." if siege[action] else " canceled.")
        else:
            return jsonify(messages=["No active siege for that order."], retry=True)
        return jsonify(messages=[message])


@map_routes.post("/api/armies/<army_id>/supply")
def army_supply(army_id):
    with db.transaction():
        network = Logistics()
        army = network.armies.get(army_id)
        if not army or army["owner"] not in network.controlled:
            abort(403)
        target=request.form.get("raid_target")
        town=network.places.get(target,{})
        if target and (army["stacks"] or target not in network.graph.get(army["pid"],()) or
                       town.get("is_sea") or not town.get("house") or town["house"]==army["owner"]):
            return jsonify(messages=["Choose a neighboring foreign town."],retry=True)
        db.army_supply.update_one({"_id":army_id},dict(raid_target=target,stance="raid" if target else "guard"),upsert=True)
        return jsonify(messages=[f"{army['name']} · Supply and road orders updated."])


@map_routes.post("/api/armies/<army_id>/halt")
def halt_army(army_id):
    with db.transaction():
        records = db.unit_movements.find({"owner_id": PLAYER_ID, "status": "moving"})
        army = next((a for a in armies(records, load_all_units()) if a["army_id"] == army_id), None)
        if not army:
            return jsonify(messages=["This army has already stopped."])
        event = halt(army, "March halted")
        ids = publish([event], category="military")
        return jsonify(messages=[event[1]], notice_ids=ids)


@map_routes.post("/api/intrigue/<house_id>/<action>")
def political_action(house_id, action):
    with db.transaction():
        house = db.houses.find_one({"id": house_id, "owner_id": PLAYER_ID})
        if not house:
            abort(403)
        family = db.dynasties.find_one({"_id": house_id})
        turn = db.campaign.find_one({"_id": "info"})["turn"]
        try:
            message = decision(house, family, action, request.form, turn)
        except ValueError as exc:
            return jsonify(messages=[str(exc)])
        ids = publish([("news", message, None)], category="intrigue")
    return jsonify(messages=[message], notice_ids=ids)


@map_routes.post("/api/dynasty/<house_id>/<action>")
def dynasty_action(house_id, action):
    with db.transaction():
        house = db.houses.find_one({"id": house_id, "owner_id": PLAYER_ID})
        if not house:
            abort(403)
        now = month(date_for(db.campaign.find_one({"_id": "info"})["turn"]))
        try:
            message = manage(house, action, request.form, now)
        except ValueError as exc:
            return jsonify(messages=[str(exc)])
        ids = publish([("news", message, None)], category="dynasty")
    return jsonify(messages=[message], notice_ids=ids)


@map_routes.post("/api/warnings")
def respond_warning():
    from game.warnings import change
    with db.transaction():
        player=db.houses.find_one({"owner_id":PLAYER_ID})
        try:
            message=change(player["name"],request.form.get("key"),request.form.get("action"),db.campaign.find_one()["turn"])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
        return jsonify(messages=[message])


def diplomacy_target(entry):
    from game.envoys import envoy_tab
    from game.warnings import LABELS
    import re

    name = entry.get("house_name")
    tab = entry.get("house_tab")
    message = entry["message"]
    if not name:
        # Older campaigns kept the text alone. Prefer the first foreign participant
        # and match whole names so Crow cannot match Crown or Crowwick.
        houses = sorted((h for h in db.houses.find() if h.get("owner_id") != PLAYER_ID),
                        key=lambda h: -len(h["name"]))
        if houses:
            match = re.search(r"(?<!\w)(?:"+"|".join(re.escape(h["name"]) for h in houses)+r")(?!\w)",message)
            if match:
                name = match.group()
        if not name and entry.get("province"):
            place = db.province_details.find_one({"id":entry["province"]}) or {}
            name = place.get("house")
    if not tab:
        text = message.lower()
        request_kind = re.search(r"\b(pressure|order|aid|marriage|assist|access|leave|authorize|call) request\b",text)
        if request_kind:
            tab = envoy_tab(request_kind[1])
        elif any(word in text for word in ("restriction","payment from","requested by")):
            tab = "Economy"
        elif any(word in text for word in ("marriage","tribute","alliance","friendly trade")):
            tab = "Politics"
        else:
            tab = "Military"
        if not name:
            # An old warning acknowledgement may contain only its demand and status.
            kind = next((k for k,v in LABELS.items() if v in message), None)
            if kind:
                players = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
                parties = {r["other"] if r["owner"] in players else r["owner"]
                           for r in db.incidents.find({"kind":kind})
                           if players.intersection((r["owner"],r["other"]))}
                if len(parties)==1:
                    name = parties.pop()
    house = db.houses.find_one({"name":name}) if name else None
    if house and house.get("owner_id") != PLAYER_ID:
        towns = [p["id"] for p in db.province_details.find({"house":name}) if not p.get("is_sea")]
        if towns:
            seat = house.get("capital_province_id")
            return dict(panel="province", province=seat if seat in towns else towns[0], house_tab=tab)
    # An expired, anonymous or landless report has no house profile to open.
    return dict(panel="events", tab="History")


@map_routes.post("/api/notifications/open")
@map_routes.post("/api/notifications/read")
def mark_notifications_read():
    with db.transaction():
        events = bulletin()["events"]
        key = request.form.get("notice")
        dismiss = request.path.endswith("/read")
        if key is None:
            if not dismiss:
                abort(400)
            for entry in events:
                entry["read"] = True
            save_events(events)
            return jsonify(ok=True)
        entry = next((item for item in events if item["id"] == key), None)
        if not entry:
            return jsonify(panel="events")
        if dismiss:
            entry["read"] = True
            save_events(events)
        if entry.get("category") == "diplomacy" or entry.get("destination") == "diplomacy":
            return jsonify(diplomacy_target(entry))
        if entry.get("offer") and entry.get("problem"):
            return jsonify(panel="trade",province=entry["province"],tab="Negotiations",offer=entry["offer"])
        if entry.get("army"):
            return jsonify(panel="army",army=entry["army"])
        if entry.get("destination") and entry["destination"] != "realm":
            return jsonify(panel=entry["destination"],province=entry.get("province"))
        pid = entry.get("province")
        topic = entry.get("category")
        panel = {"fealty":"diplomacy", "construction": "build", "economy": "economy", "crown": "diplomacy",
                 "dynasty": "dynasty", "intrigue": "intrigue",
                 "military": "military", "trade": "trade", "orders": "orders"}.get(topic, "province" if pid else "events")
        if pid:
            place = db.province_details.find_one({"id": pid}) or {}
            own = db.houses.find_one({"name": place.get("house"), "owner_id": PLAYER_ID})
            visiting = any(v.get("owner_id") == PLAYER_ID for v in place.get("foreign_units", []))
            if not own and not (visiting and panel == "military"):
                panel = "province"
        elif panel == "economy":
            panel = "events"
        tab = "Crown" if topic == "crown" else "Fealty" if topic=="fealty" else None
        if panel == "trade" and entry["message"].startswith("Trade offer from"):
            tab = "Negotiations"
        if panel == "military":
            if entry["message"].startswith("Training finished"):
                tab = "Recruit"
            elif entry["message"].startswith(("Marching to", "Attacking")):
                tab = "Armies"
        return jsonify(panel=panel, province=pid, tab=tab)


@map_routes.after_request
def map_action_response(response):
    if (request.headers.get("X-Map-Action") == "1" and request.method == "POST"
            and response.status_code == 302):
        messages = get_flashed_messages()
        ids = []
        action = request.endpoint.split(".")[-1]
        if action in {"house_declare_war", "house_offer_alliance", "house_offer_peace",
                      "house_break_alliance", "cancel_command"}:
            if action == "cancel_command":
                ids = publish([("news", message, None) for message in messages], category="orders")
            else:
                house = db.houses.find_one({"id":request.view_args["house_id"]})
                tab = "Politics" if "alliance" in action else "Military"
                ids = publish([diplomatic_report("news",message,house["name"],tab) for message in messages])
        return jsonify(messages=messages, notice_ids=ids)
    return response


@map_routes.route("/map/editor")
def map_editor():
    global_modifiers = db.global_modifiers.find_one({"name": "global_modifiers"})
    if not global_modifiers:
        global_modifiers = {"name": "global_modifiers"}
        db.global_modifiers.insert_one(global_modifiers)
    current_session = global_modifiers.get("session_counter", 1)
    return render_template("map_editor.html", current_session=current_session)


@map_routes.route("/province/<province_id>")
def province_detail(province_id):
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    provinces = {p.get("id"): p for p in map_doc.get("provinces", []) if isinstance(p, dict)}
    province_names = {pid: data.get("name") for pid, data in provinces.items()}
    province = provinces.get(province_id) or {"id": province_id, "name": province_id}
    details = db.province_details.find_one({"id": province_id}) or {}
    house = db.houses.find_one({"name": details.get("house", "")}, {"_id": 0}) if details.get("house") else None
    is_owner = bool(house and house.get("owner_id") == PLAYER_ID)
    capital_id = house.get("capital_province_id") if house else None
    capital = provinces.get(capital_id) if capital_id else None
    sea_map = {doc.get("id"): doc.get("is_sea", False) for doc in db.province_details.find({}, {"_id": 0, "id": 1, "is_sea": 1}) if doc.get("id")}
    distance_to_capital = find_province_distance(map_doc, province_id, capital_id, sea_map) if capital_id else None
    defaults = default_province_details(province_id, province.get("name", province_id))

    def get_number(value, fallback=0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return fallback

    def get_int_value(value, fallback=0):
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return fallback

    def round_dict_values(source):
        rounded = {}
        if not isinstance(source, dict):
            return rounded
        for key, value in source.items():
            try:
                rounded[key] = int(round(float(value)))
            except (TypeError, ValueError):
                continue
        return rounded

    building_effects = calculate_building_effects(details)

    trade_doc = current_market()
    network = Logistics()
    freight = freight_plan(trade_doc, logistics=network)
    network.plan(freight)
    resource_flows = calculate_resource_flows(network.garrisons.get(province_id, details), building_effects,
                                              army_charges=network.charges[province_id])

    resource_names = details.get("resources") if isinstance(details.get("resources"), list) else defaults["resources"]
    richness_map = details.get("richness") if isinstance(details.get("richness"), dict) else {}
    production_map = resource_flows.get("production", {})
    consumption_map = resource_flows.get("consumption", {})
    local_net_map = resource_flows.get("local_net_production", {})
    trade_map = resource_flows.get("trade", {})
    total_net_map = resource_flows.get("total_net_production", {})
    combined_trade_totals, freight_lines, _ = freight
    if isinstance(combined_trade_totals, dict) and province_id in combined_trade_totals:
        province_trade = combined_trade_totals.get(province_id, {})
        if isinstance(province_trade, dict):
            trade_map = trade_map.copy()
            total_net_map = total_net_map.copy()
            merge_resource_totals(trade_map, province_trade)
            merge_resource_totals(total_net_map, province_trade)

    auto_routes = trade_doc.get("routes", []) if isinstance(trade_doc, dict) else []
    mounts_trade_upkeep = -sum(n for key, label, n in freight_lines.get(province_id, [])
                               if key == "Mounts" and label.startswith("Caravan to "))
    mounts_route_net = combined_trade_totals.get(province_id, {}).get("Mounts", 0) + mounts_trade_upkeep
    if mounts_trade_upkeep > 0:
        consumption_map = consumption_map.copy()
        local_net_map = local_net_map.copy()
        consumption_map["Mounts"] = consumption_map.get("Mounts", 0) + mounts_trade_upkeep
        local_net_map["Mounts"] = production_map.get("Mounts", 0) - consumption_map.get("Mounts", 0)
    trade_map = trade_map.copy()
    trade_map["Mounts"] = mounts_route_net
    total_net_map = total_net_map.copy()
    total_net_map["Mounts"] = local_net_map.get("Mounts", 0) + trade_map.get("Mounts", 0)
    stockpiles_map = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}
    resources = []
    for name in resource_names:
        stock_val = stockpiles_map.get(name)
        net_val = total_net_map.get(name)
        if name in richness_map:
            richness_display = get_int_value(richness_map.get(name))
        else:
            richness_display = "-"
        resources.append(
            {
                "name": name,
                "richness": richness_display,
                "production": get_int_value(production_map.get(name)),
                "consumption": get_int_value(consumption_map.get(name)),
                "local_net_production": get_int_value(local_net_map.get(name)),
                "trade": get_int_value(trade_map.get(name)),
                "total_net_production": get_int_value(total_net_map.get(name)),
                "stockpiles": get_int_value(stockpiles_map.get(name)),
                "net_class": net_change_class(net_val, stock_val),
            }
        )

    trade_routes = []
    routes = trade_doc.get("routes", [])
    if isinstance(routes, list):
        for route in routes:
            if not isinstance(route, dict):
                continue
            if route.get("from") == province_id or route.get("to") == province_id:
                try:
                    route_amount = int(round(float(route.get("amount", 0))))
                except (TypeError, ValueError):
                    route_amount = 0
                trade_routes.append(
                    {
                        "resource": route.get("resource"),
                        "from": route.get("from"),
                        "to": route.get("to"),
                        "amount": route_amount,
                        "from_name": province_names.get(route.get("from"), route.get("from")),
                        "to_name": province_names.get(route.get("to"), route.get("to")),
                        "direction": "exports" if route.get("from") == province_id else "imports",
                        "source": "automatic",
                    }
                )

    player_routes = list(
        db.player_trade_routes.find(
            {"$or": [{"from": province_id}, {"to": province_id}]},
            {"_id": 1, "from": 1, "to": 1, "resource": 1, "amount": 1, "owner_id": 1},
        )
    ) if "player_trade_routes" in db.list_collection_names() else []
    for route in player_routes:
        if not isinstance(route, dict):
            continue
        route_id = route.get("_id")
        if route_id:
            route_id = str(route_id)
        try:
            route_amount = int(round(float(route.get("amount", 0))))
        except (TypeError, ValueError):
            route_amount = 0
        trade_routes.append(
            {
                "resource": route.get("resource"),
                "from": route.get("from"),
                "to": route.get("to"),
                "amount": route_amount,
                "from_name": province_names.get(route.get("from"), route.get("from")),
                "to_name": province_names.get(route.get("to"), route.get("to")),
                "direction": "exports" if route.get("from") == province_id else "imports",
                "source": "player",
                "route_id": route_id,
                "owner_id": route.get("owner_id"),
            }
        )

    migration_doc = db.migration_routes.find_one({"name": "current"}) or {}
    migration_routes = []
    migration_list = migration_doc.get("routes", [])
    if isinstance(migration_list, list):
        for route in migration_list:
            if not isinstance(route, dict):
                continue
            if route.get("from") == province_id or route.get("to") == province_id:
                try:
                    mig_amount = int(round(float(route.get("amount", 0))))
                except (TypeError, ValueError):
                    mig_amount = 0
                migration_routes.append(
                    {
                        "from": route.get("from"),
                        "to": route.get("to"),
                        "amount": mig_amount,
                        "from_name": province_names.get(route.get("from"), route.get("from")),
                        "to_name": province_names.get(route.get("to"), route.get("to")),
                        "direction": "outgoing" if route.get("from") == province_id else "incoming",
                    }
                )

    stability_value = calculate_stability(dict(details, capital_penalty=capital_penalty(house or {})), distance_to_capital, total_net_map)
    population = details.get("population", defaults["population"])
    population_capacity = calculate_population_capacity(details)
    population_change = calculate_population_change(details)
    population_bar = {
        "segments": build_meter_segments(population, population_capacity, population_change),
        "label": f"{format_meter_value(population)} + {format_meter_value(population_change)} / {format_meter_value(population_capacity)}",
    }
    workforce_required = calculate_workforce_required(details)
    workforce_available = calculate_workforce_available(details)
    workforce_bar = {
        "segments": build_meter_segments(workforce_required, workforce_available, 0),
        "label": f"{format_meter_value(workforce_required)} / {format_meter_value(workforce_available)}",
    }
    prosperity_value = float(details.get("prosperity", defaults["prosperity"]))
    prosperity_delta = float(calculate_prosperity_gain_per_tick(details, stability_value, resource_flows, stockpiles_map))
    trade_bonus = 0
    trade_prosperity = trade_doc.get("prosperity_totals", {}) if isinstance(trade_doc, dict) else {}
    if isinstance(trade_prosperity, dict):
        try:
            trade_bonus = float(trade_prosperity.get(province_id, 0))
        except (TypeError, ValueError):
            trade_bonus = 0
    prosperity_delta += trade_bonus
    province_trade_totals = combined_trade_totals.get(province_id, {}) if isinstance(combined_trade_totals, dict) else {}
    tax_base_value = calculate_tax_base(details, province_trade_totals)
    tax_base_remaining = details.get("tax_base_remaining", tax_base_value)
    tax_rate_value = parse_tax_rate(details.get("tax_rate", defaults["tax_rate"]))
    house_income = int(round(max(0, tax_base_remaining) * (tax_rate_value / 100)))
    prosperity_bar = {
        "segments": build_center_meter(prosperity_value, prosperity_delta),
        "label": f"{format_decimal_value(prosperity_value, 3)} ({prosperity_delta:+.3f})",
    }
    duplicate_commands = []
    if is_owner:
        duplicate_commands = list(
            db.house_commands.find(
                {"owner_id": PLAYER_ID, "province_id": province_id, "status": "queued"},
                {"_id": 0, "command_type": 1, "payload": 1},
            )
        )
    province_commands = []
    if is_owner:
        province_commands = list(
            db.house_commands.find(
                {"owner_id": PLAYER_ID, "province_id": province_id},
                {"_id": 0, "command_type": 1, "payload": 1, "status": 1, "created_at": 1},
            ).sort("created_at", -1)
        )
        for cmd in province_commands:
            cmd["detail_summary"] = json.dumps(cmd.get("payload", {}))
            cmd["created_at"] = cmd.get("created_at").strftime("%Y-%m-%d %H:%M") if cmd.get("created_at") else ""
            cmd["result_message"] = cmd.get("result_message", "")
            cmd["processed_at"] = cmd.get("processed_at").strftime("%Y-%m-%d %H:%M") if cmd.get("processed_at") else ""
    buildings_catalog = load_buildings()
    building_names = sorted({b.get("name") for b in buildings_catalog if isinstance(b, dict) and b.get("name")})
    building_catalog = [
        {"name": item.get("name"), "class": item.get("class"), "tier": item.get("tier")}
        for item in buildings_catalog
        if isinstance(item, dict) and item.get("name")
    ]
    all_provinces = [
        {"id": item.get("id"), "name": item.get("name") or item.get("id")}
        for item in map_doc.get("provinces", [])
        if isinstance(item, dict) and item.get("id")
    ]
    all_provinces.sort(key=lambda item: item.get("name", item.get("id", "")))

    # Compute which provinces units can march to from this province
    moving_house_name = house.get("name") if house else ""
    reachable_province_ids = set()       # for province owner's garrison units
    user_reachable_province_ids = set()  # for logged-in user's foreign units stationed here
    _adj_mv = build_province_adjacency(map_doc)
    _sea_mv = {d.get("id"): d.get("is_sea", False) for d in db.province_details.find({}, {"_id": 0, "id": 1, "is_sea": 1}) if d.get("id")}
    _house_map_mv = {d.get("id"): d.get("house", "") for d in db.province_details.find({}, {"_id": 0, "id": 1, "house": 1}) if d.get("id")}
    if moving_house_name and is_owner:
        reachable_province_ids = compute_reachable_provinces(province_id, moving_house_name, _adj_mv, _sea_mv, _house_map_mv)
    user_house_for_reach = db.houses.find_one({"owner_id": PLAYER_ID}, {"_id": 0, "name": 1}) or {}
    user_house_name_for_reach = user_house_for_reach.get("name", "")
    if user_house_name_for_reach and user_house_name_for_reach != moving_house_name:
        user_reachable_province_ids = compute_reachable_provinces(province_id, user_house_name_for_reach, _adj_mv, _sea_mv, _house_map_mv)
    else:
        user_reachable_province_ids = reachable_province_ids

    type_order = {"infantry": 0, "cavalry": 1, "ranged": 2, "support": 3}
    all_unit_defs = load_all_units()
    units_stationed_raw = details.get("units") if isinstance(details.get("units"), dict) else {}
    units_state_raw = details.get("units_state") if isinstance(details.get("units_state"), list) else []

    units_stationed = []
    units_upkeep = {}
    for uid, ucount in units_stationed_raw.items():
        udef = all_unit_defs.get(uid)
        if not udef or not ucount:
            continue
        try:
            ucount = int(ucount)
        except (TypeError, ValueError):
            continue
        unit_upkeep_total = {
            normalize_resource_key(k): int(round(float(v) * ucount))
            for k, v in udef.get("upkeep", {}).items()
            if normalize_resource_key(k)
        }
        unit_size = udef.get("unit_size", 1) or 1
        unit_upkeep_per_100 = {
            normalize_resource_key(k): round(float(v) / unit_size * 100, 1)
            for k, v in udef.get("upkeep", {}).items()
            if normalize_resource_key(k)
        }
        units_stationed.append({
            "id": uid,
            "name": udef.get("name", uid),
            "count": ucount,
            "unit_type": udef.get("unit_type"),
            "weapon": udef.get("weapon"),
            "unit_size": unit_size,
            "upkeep": unit_upkeep_total,
            "upkeep_per_100": unit_upkeep_per_100,
        })
        for res, amt in unit_upkeep_total.items():
            units_upkeep[res] = units_upkeep.get(res, 0) + amt
    units_stationed.sort(key=lambda u: (type_order.get(u["unit_type"], 99), u["name"]))

    units_in_training = []
    for entry in units_state_raw:
        uid = entry.get("unit_id")
        udef = all_unit_defs.get(uid) if uid else None
        if not udef:
            continue
        count = entry.get("count", 1)
        training_cost = {
            normalize_resource_key(k): int(round(float(v) * count))
            for k, v in udef.get("training_cost", {}).items()
            if normalize_resource_key(k)
        }
        units_in_training.append({
            "id": uid,
            "name": udef.get("name", uid),
            "count": count,
            "remaining_ticks": entry.get("remaining_ticks", 0),
            "unit_type": udef.get("unit_type"),
            "training_cost": training_cost,
        })

    unit_catalog = sorted(
        all_unit_defs.values(),
        key=lambda u: (type_order.get(u.get("unit_type"), 99), u.get("name", ""))
    )

    # Foreign units stationed in this province (owned by other houses)
    foreign_stationed = []
    foreign_upkeep = {}
    for fu in (details.get("foreign_units") or []):
        fu_uid = fu.get("unit_id")
        fu_count = get_int(fu.get("count"), 0)
        fu_def = all_unit_defs.get(fu_uid) if fu_uid else None
        if not fu_def or not fu_count:
            continue
        fu_upkeep_total = {
            normalize_resource_key(k): int(round(float(v) * fu_count))
            for k, v in fu_def.get("upkeep", {}).items()
            if normalize_resource_key(k)
        }
        fu_unit_size = fu_def.get("unit_size", 1) or 1
        fu_upkeep_per_100 = {
            normalize_resource_key(k): round(float(v) / fu_unit_size * 100, 1)
            for k, v in fu_def.get("upkeep", {}).items()
            if normalize_resource_key(k)
        }
        foreign_stationed.append({
            "id": fu_uid,
            "name": fu_def.get("name", fu_uid),
            "count": fu_count,
            "unit_type": fu_def.get("unit_type"),
            "owner_house": fu.get("owner_house", ""),
            "upkeep_per_100": fu_upkeep_per_100,
            "upkeep": fu_upkeep_total,
            "can_move": bool(fu.get("owner_id") == PLAYER_ID),
        })
        for res, amt in fu_upkeep_total.items():
            foreign_upkeep[res] = foreign_upkeep.get(res, 0) + amt
    foreign_stationed.sort(key=lambda u: (type_order.get(u["unit_type"], 99), u["name"]))

    # Movements passing through or originating from this province
    user_house_name_for_mv = house.get("name") if house else ""
    movements_here = []
    from game import travel
    movement_places = {p["id"]:p for p in db.province_details.snapshot()}
    for mv in db.unit_movements.find(
        {"status": "moving", "$or": [
            {"current_province_id": province_id},
            {"destination_province_id": province_id},
            {"origin_province_id": province_id},
        ]},
        {"_id": 0, "unit_id": 1, "count": 1, "owner_house": 1, "owner_id": 1,
         "current_province_id": 1, "destination_province_id": 1, "route": 1, "route_step": 1,
         "movement_banked": 1},
    ):
        mv_uid = mv.get("unit_id")
        mv_def = all_unit_defs.get(mv_uid) if mv_uid else None
        dest_province_id_mv = mv.get("destination_province_id", "")
        dest_name_mv = province_names.get(dest_province_id_mv, dest_province_id_mv)
        cur_name_mv = province_names.get(mv.get("current_province_id", ""), mv.get("current_province_id", ""))
        route_mv = mv.get("route", [])
        route_step = get_int(mv.get("route_step"), 0)
        steps_remaining = max(0, len(route_mv) - 1 - route_step)
        try:
            banked = float(mv.get("movement_banked", 0))
        except (TypeError, ValueError):
            banked = 0.0
        from math import ceil
        remaining = travel.points(route_mv,movement_places,route_step) - banked
        weeks_left = max(0,ceil(remaining / max(.1,(mv_def or {}).get("movement_speed",1))))
        next_province_id = route_mv[route_step + 1] if route_step + 1 < len(route_mv) else ""
        next_province_name = province_names.get(next_province_id, next_province_id) if next_province_id else ""
        movements_here.append({
            "unit_name": mv_def.get("name", mv_uid) if mv_def else mv_uid,
            "count": get_int(mv.get("count"), 0),
            "owner_house": mv.get("owner_house", ""),
            "current_province": cur_name_mv,
            "destination": dest_name_mv,
            "steps_remaining": steps_remaining,
            "weeks_left": weeks_left,
            "next_province": next_province_name,
        })

    season_doc = db.global_modifiers.find_one({"name": "global_modifiers"}) or {}
    season_temp_offset = round(float(season_doc.get("season_temp_offset", 0.0)), 2)
    season_trend = round(float(season_doc.get("season_trend", 0.0)), 4)
    season_nudge_dir = int(season_doc.get("season_nudge_dir", 1))
    season_breakpoint = round(float(season_doc.get("season_breakpoint", BP_MAX)), 2)

    return render_template(
        "province_detail.html",
        province_id=province_id,
        province_name=details.get("name") or province.get("name") or province_id,
        season_temp_offset=season_temp_offset,
        season_trend=season_trend,
        season_nudge_dir=season_nudge_dir,
        season_breakpoint=season_breakpoint,
        house=details.get("house", defaults["house"]),
        house_capital=capital.get("name") if capital else None,
        distance_to_capital=distance_to_capital,
        political_control=details.get("political_control", defaults["political_control"]),
        stability=stability_value,
        tax_rate=tax_rate_value,
        base_temperature=details.get("base_temperature", defaults.get("base_temperature", 50)),
        temperature=calculate_temperature(details),
        vegetation=details.get("vegetation", defaults.get("vegetation", 50)),
        rockiness=details.get("rockiness", defaults.get("rockiness", 50)),
        is_sea=details.get("is_sea", defaults.get("is_sea", False)),
        terrain=describe_terrain(
            details.get("base_temperature", defaults.get("base_temperature", 50)),
            details.get("vegetation", defaults.get("vegetation", 50)),
            details.get("rockiness", defaults.get("rockiness", 50)),
            details.get("is_sea", defaults.get("is_sea", False)),
        ),
        population=int(round(population)),
        population_capacity=int(round(population_capacity)),
        population_bar=population_bar,
        workforce_bar=workforce_bar,
        prosperity=prosperity_value,
        prosperity_gain_per_tick=prosperity_delta,
        prosperity_bar=prosperity_bar,
        tax_base=tax_base_value,
        tax_base_remaining=tax_base_remaining,
        house_income=house_income,
        migration_attraction=calculate_migration_attraction(details),
        base_food_richness=details.get("base_food_richness", details.get("richness", {}).get("Food", defaults.get("base_food_richness", 0))),
        base_mounts_richness=details.get("base_mounts_richness", details.get("richness", {}).get("Mounts", defaults.get("base_mounts_richness", 0))),
        calculated_food_richness=get_int_value(calculate_food_mounts_richness(details).get("food")),
        calculated_mounts_richness=get_int_value(calculate_food_mounts_richness(details).get("mounts")),
        resources=resources,
        trade_routes=trade_routes,
        migration_routes=migration_routes,
        buildings=building_effects.get("states", []),
        building_benefits=building_effects.get("benefits", {}),
        building_upkeep=round_dict_values(building_effects.get("upkeep")),
        building_costs=round_dict_values(building_effects.get("build_cost")),
        units_stationed=units_stationed,
        units_in_training=units_in_training,
        units_upkeep=units_upkeep,
        unit_catalog=unit_catalog,
        foreign_stationed=foreign_stationed,
        foreign_upkeep=foreign_upkeep,
        movements_here=movements_here,
        reachable_province_ids=reachable_province_ids,
        user_reachable_province_ids=user_reachable_province_ids,
        is_owner=is_owner,
        building_options=building_names,
        building_catalog=building_catalog,
        all_provinces=all_provinces,
        resource_names=defaults.get("resources", []),
        duplicate_commands=duplicate_commands,
        province_commands=province_commands,
    )


@map_routes.route("/province/<province_id>/commands", methods=["POST"])
def province_queue_command(province_id):
    details = db.province_details.find_one({"id": province_id}) or {}
    province_house = db.houses.find_one({"name": details.get("house", "")}, {"_id": 0}) if details.get("house") else None
    is_province_owner = bool(province_house and province_house.get("owner_id") == PLAYER_ID)

    command_type = request.form.get("command_type")
    if not command_type:
        flash("Command type is required.")
        return redirect(url_for("map_routes.province_detail", province_id=province_id))

    if is_province_owner:
        house = province_house
    elif command_type in ("organize", "march", "disband_troops"):
        # Allow if the user has foreign units stationed in this province
        user_house = db.houses.find_one({"owner_id": PLAYER_ID}, {"_id": 0}) or {}
        user_house_name = user_house.get("name", "")
        foreign_units_list = details.get("foreign_units", []) if isinstance(details.get("foreign_units"), list) else []
        if not user_house_name or not any(f.get("owner_house") == user_house_name for f in foreign_units_list):
            abort(403)
        house = user_house
    else:
        abort(403)

    payload = {}
    if details.get("occupation") and command_type in ("train_unit", "build_start", "build_upgrade", "build_dismantle"):
        return jsonify(messages=["Secure the occupation before recruiting or changing buildings."], retry=True)
    if details.get("siege") and command_type == "march":
        return jsonify(messages=["The roads are blocked. Order a sortie from the town panel."], retry=True)
    if command_type=="raise_levy":
        from game.levies import raise_levy
        try:
            with db.transaction():
                message = raise_levy(province_id,house["name"],db.campaign.find_one({"_id":"info"})["turn"])
            return jsonify(messages=[message])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type=="storage":
        from game.storehouse import order
        try:
            with db.transaction():
                return jsonify(messages=[order(province_id,house["name"],request.form)])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type=="priority":
        from game.policies import order
        try:
            with db.transaction():
                return jsonify(messages=[order(province_id,house["name"],request.form.get("building_name"),request.form.get("priority"))])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type=="sail":
        from game.waters import command
        try:
            with db.transaction():
                message=command(province_id,house["name"],request.form.get("vessel"),
                                request.form.get("action"),request.form.get("destination"))
            return jsonify(messages=[message])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type == "change_queue":
        from game.recruitment import change_queue
        try:
            return jsonify(messages=[change_queue(province_id,house["name"],request.form)])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type in ("ship_build", "ship_retire"):
        try:
            with db.transaction():
                message = naval.ship_order(province_id, house["name"], request.form.get("kind"),
                                           command_type == "ship_retire", queue=request.form.get("queue")=="1")
        except ValueError as exc:
            return jsonify(messages=[str(exc)], retry=True)
        return jsonify(messages=[message])
    if command_type == "trade_save" and request.form.get("transport")=="sea" and "schedule_ids" in request.form:
        from game import sea_routes
        try:
            with db.transaction():
                message=sea_routes.update(province_id,house["name"],request.form)
            return jsonify(messages=[message])
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type == "merchant_fleet":
        from game.merchant_fleets import order
        try:
            with db.transaction():
                message=order(province_id,house["name"],request.form)
            return jsonify(messages=[message])
        except (ValueError,TypeError) as exc:
            return jsonify(messages=[str(exc)],retry=True)
    if command_type in ("trade_save", "trade_send", "trade_stop"):
        key = request.form.get("route_id")
        try:
            # A rejected fleet assignment must roll back the route edit too.
            with db.transaction():
                if command_type == "trade_stop":
                    query = {"_id": key, "from": province_id, "owner_id": PLAYER_ID}
                    existing=db.player_trade_routes.find_one(query) if key else None
                    if not existing: raise ValueError("That route no longer exists.")
                    if existing.get("fleet_id"): raise ValueError("Unassign the route from Merchant Fleets first.")
                    db.player_trade_routes.delete_one(query)
                    message = "Weekly route ended. Shipments in transit will still arrive."
                else:
                    message = save_order(province_id, house["name"], request.form.get("trade_to_id"),
                                         request.form.get("resource"), request.form.get("amount", type=int),
                                         once=command_type == "trade_send", route_id=key,
                                         by_sea=request.form.get("transport") == "sea",
                                         fleet_id=request.form.get("fleet_id"))
        except ValueError as exc:
            return jsonify(messages=[str(exc)], retry=True)
        return jsonify(messages=[message])
    if command_type == "specialize":
        from game.specialization import choose
        try:
            choose(details,request.form.get("target"))
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
        return jsonify(messages=["Specialization transition started · 52 weeks."])
    if command_type == "invest":
        return jsonify(messages=["Development is no longer available."], retry=True)
    if command_type == "transfer":
        payload = {"destination": request.form.get("destination"),
                   "resource": request.form.get("resource"), "amount": request.form.get("amount", type=int)}
    elif command_type == "set_tax_rate":
        tax_rate = parse_tax_rate(request.form.get("tax_rate"))
        payload["tax_rate"] = tax_rate
    elif command_type == "trade_route":
        trade_to_id = request.form.get("trade_to_id")
        resource = request.form.get("resource")
        amount = get_int(request.form.get("amount"), 0)
        if not trade_to_id or not resource or amount <= 0:
            flash("Trade route requires a destination, resource, and amount.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        payload.update({"to_id": trade_to_id, "resource": resource, "amount": amount})
    elif command_type == "trade_route_remove":
        route_id = request.form.get("route_id")
        if not route_id:
            flash("Trade route selection is required.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        try:
            route_obj_id = record_id(route_id)
        except Exception:
            flash("Invalid trade route selection.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        route = db.player_trade_routes.find_one({"_id": route_obj_id})
        if not route or route.get("owner_id") != PLAYER_ID:
            flash("Trade route not found.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        payload.update({"route_id": route_id})
    elif command_type in ("build_start", "build_upgrade", "build_dismantle"):
        building_name = request.form.get("building_name")
        if not building_name:
            flash("Building name is required for this command.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        if building_name == "Port":
            try:
                naval.validate_port(province_id, details, command_type == "build_dismantle")
            except ValueError as exc:
                return jsonify(messages=[str(exc)], retry=True)
        payload["building_name"] = building_name
    elif command_type == "cancel_training":
        with db.transaction():
            town = db.province_details.find_one({"id":province_id,"house":house["name"]})
            queue = (town or {}).get("units_state",[])
            i = request.form.get("slot",type=int)
            if (i is None or not 0<=i<len(queue) or queue[i].get("unit_id")!=request.form.get("unit_id")
                    or queue[i].get("training_id","")!=request.form.get("training_id","")):
                return jsonify(messages=["Training has changed. Review the queue."],retry=True)
            job = queue[i]
            if job.get("count",1)>1:
                job["count"] -= 1
            else:
                queue.pop(i)
            from game.soldiers import cancel
            cancel(town,job,queue)
            return jsonify(messages=["Training cancelled. Recruits returned without an equipment refund."])
    elif command_type == "train_unit":
        unit_id = request.form.get("unit_id")
        count = get_int(request.form.get("count"), 1)
        if not unit_id or count < 1:
            flash("Unit type and count are required.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        if unit_id=="militia" and count * RECRUITS_PER_UNIT > details.get("population",0):
            return jsonify(messages=[f"Training needs {count*RECRUITS_PER_UNIT:,} local residents."], retry=True)
        payload.update({"unit_id": unit_id, "count": count})
    elif command_type == "disband_troops":
        from game.orders import disband
        try:
            selection = []
            for field,value in request.form.items():
                if field.startswith("return:") and value!="0":
                    _,uid,pid = field.split(":",2)
                    selection.append((uid,pid,int(value)))
            with db.transaction():
                place = db.province_details.find_one({"id":province_id})
                message = disband(place,house["name"],selection)
                ids = publish([("order",message,province_id)],category="military")
            return jsonify(messages=[message],notice_ids=ids)
        except ValueError as exc:
            return jsonify(messages=[str(exc)],retry=True)
    elif command_type == "disband_unit":
        unit_id = request.form.get("unit_id")
        count = get_int(request.form.get("count"), 1)
        if not unit_id or count < 1:
            flash("Unit type and count are required.")
            return redirect(url_for("map_routes.province_detail", province_id=province_id))
        payload.update({"unit_id": unit_id, "count": count})
        if request.form.get("army_id"):
            payload["army_id"] = request.form["army_id"]
    elif command_type == "organize":
        with db.transaction():
            place = db.province_details.find_one({"id": province_id})
            try:
                message = organize(place, house["name"], request.form, load_all_units())
            except ValueError as exc:
                return jsonify(messages=[str(exc)],retry=True)
            ids = publish([("order", message, province_id)], category="military")
            return jsonify(messages=[message], notice_ids=ids)
    elif command_type == "march":
        key = request.form.get("army_id")
        army = next((a for a in roster(details, house["name"])[0] if a["id"] == key), None)
        if not army:
            return jsonify(messages=["Form an army and assign troops before marching."])
        if any(o["payload"].get("army_id") == key for o in db.house_commands.find(
                {"province_id": province_id, "command_type": "march", "status": "queued"})):
            return jsonify(messages=["This army already has orders. Cancel them in Orders to redirect it."])
        target = request.form.get("to_province_id")
        destination = db.province_details.find_one({"id": target}) or {}
        if not destination or target == province_id:
            return jsonify(messages=["Choose another territory."])
        owners = {p["id"]: p.get("house") for p in db.province_details.find() if not p.get("is_sea")}
        graph = build_province_adjacency(db.map_data.find_one({"name": "map"}) or {})
        militia = "militia" in army["force"]
        paths = army_routes(province_id, house["name"], graph, {}, owners, militia=militia)
        if destination.get("house") != house["name"] and not can_join(house["name"],destination):
            return jsonify(messages=["Join only against a wartime enemy and alongside non-hostile besiegers."], retry=True)
        if request.form.get("by_sea")=="1":
            from game import troop_transport, sea_supply
            from helpers.units_helper import load_all_units as transport_units
            net = sea_supply.Shipping({p["id"]:p for p in db.province_details.find()})
            if target not in troop_transport.routes(net,province_id,house["name"],army["force"],
                                                     transport_units(),paths,key,[target]):
                return jsonify(messages=["Sea passage unavailable. Check ships, stores and access."])
            payload["by_sea"]=True
        elif target not in paths:
            return jsonify(messages=["No permitted route. Check borders and diplomacy."])
        payload.update(army_id=key, tactic=request.form.get("tactic") if request.form.get("tactic") in ("siege","assault") else None, force=army["force"], to_province_id=target, target_house=destination.get("house"),
                       attack=get_house_relation(house["name"], destination.get("house")) == "war")
    else:
        flash("Unknown command type.")
        return redirect(url_for("map_routes.province_detail", province_id=province_id))

    db.house_commands.insert_one(
        {
            "house_id": house.get("id"),
            "house_name": house.get("name"),
            "owner_id": PLAYER_ID,
            "owner_name": PLAYER_NAME,
            "command_type": command_type,
            "province_id": province_id,
            "payload": payload,
            "status": "queued",
            "created_at": datetime.datetime.utcnow(),
        }
    )
    flash("Command queued.")
    return redirect(url_for("map_routes.province_detail", province_id=province_id))


def format_tick_job(job):
    if not isinstance(job, dict):
        return {}
    formatted = job.copy()
    if formatted.get("_id"):
        formatted["_id"] = str(formatted["_id"])
    for key in ("created_at", "started_at", "finished_at", "updated_at"):
        if formatted.get(key):
            formatted[key] = formatted[key].strftime("%Y-%m-%d %H:%M:%S")
    formatted["result_count"] = len(formatted.get("results", []) or [])
    return formatted


@map_routes.route("/admin/ticks", methods=["GET", "POST"])
def tick_manager():
    job = None
    running_job = db.tick_jobs.find_one({"status": {"$in": ["queued", "running"]}})
    if request.method == "POST":
        if running_job:
            flash("A tick is already running. Please wait for it to finish.")
            return redirect(url_for("map_routes.tick_manager", job_id=str(running_job["_id"])))
        selected = request.form.getlist("ticks")
        if not selected:
            flash("Select at least one tick to run.")
            return redirect(url_for("map_routes.tick_manager"))
        turn = db.campaign.find_one({"_id": "info"})["turn"] + WEEK
        # Even a manual override must settle the yearly accounts exactly once.
        selected = [step for step in selected if step not in ("tax", "report")]
        selected.extend(step for step in schedule(turn) if step in ("tax", "report"))
        job_doc = {
            "status": "queued",
            "created_at": datetime.datetime.utcnow(),
            "requested_by": PLAYER_ID,
            "selected": selected,
        }
        job_result = db.tick_jobs.insert_one(job_doc)
        run_tick_job(job_result, set(selected), PLAYER_ID, day=date_for(turn))
        games = current_app.extensions["campaigns"]
        if games.options["autosave"] and db.tick_jobs.find_one({"_id": job_result})["status"] == "finished":
            try:
                games.save("auto")
            except SAVE_ERRORS:
                current_app.logger.exception("Autosave failed")
                flash("Your turn was committed, but the backup failed. Check disk space.")
        return redirect(url_for("map_routes.tick_manager", job_id=str(job_result)))
    job_id = request.args.get("job_id")
    if job_id:
        try:
            job_obj_id = record_id(job_id)
        except Exception:
            job_obj_id = None
        if job_obj_id:
            job = format_tick_job(db.tick_jobs.find_one({"_id": job_obj_id}))
    elif running_job:
        return redirect(url_for("map_routes.tick_manager", job_id=str(running_job["_id"])))
    return render_template("tick_manager.html", job=job)


@map_routes.route("/admin/ticks/status/<job_id>")
def tick_manager_status(job_id):
    try:
        job_obj_id = record_id(job_id)
    except Exception:
        abort(404)
    job = db.tick_jobs.find_one({"_id": job_obj_id}) or {}
    return jsonify(format_tick_job(job))


@map_routes.route("/admin/ticks/log")
def tick_log():
    jobs = list(db.tick_jobs.find({}).sort("created_at", -1).limit(25))
    jobs = [format_tick_job(job) for job in jobs]
    return render_template("tick_log.html", jobs=jobs, reports=db.annual_reports.find().sort("year", -1))


@map_routes.route("/admin/provinces/reset-population-prosperity", methods=["GET", "POST"])
def reset_population_prosperity():
    if request.method == "POST":
        result = db.province_details.update_many(
            {"is_sea": {"$ne": True}},
            {
                "population": 2000,
                "population_change": 0,
                "prosperity": 0,
                "prosperity_gain_per_tick": 0,
                "stockpiles": {"Food": 100, "Wood": 100, "Stone": 100, "Mounts": 100},
            },
        )
        trade_outcome = run_trade_tick_sync(PLAYER_ID)
        migration_outcome = run_migration_tick()
        flash(
            "Reset population, prosperity, and stockpiles for "
            f"{result} land provinces. "
            f"Trade tick: {trade_outcome.get('message', '')} "
            f"Migration tick: {migration_outcome.get('routes', 0)} routes updated."
        )
        return redirect(url_for("map_routes.tick_manager"))
    return render_template("reset_population_prosperity.html")


@map_routes.route("/admin/commands/tick", methods=["POST"])
def tick_house_commands():
    results = run_house_command_tick()
    flash(
        "Command tick complete: "
        f"{results.get('processed', 0)} processed "
        f"({results.get('completed', 0)} completed, {results.get('failed', 0)} failed)."
    )
    return redirect(request.referrer or url_for("map_routes.admin_commands"))


@map_routes.route("/api/province-details")
def province_details_api():
    return jsonify(items=map_provinces(db.map_data.find_one({"name": "map"}) or {}))


def map_provinces(map_doc):
    map_provinces = [p for p in map_doc.get("provinces", []) if isinstance(p, dict)]
    details_docs = {doc.get("id"): doc for doc in db.province_details.find({}, {"_id": 0}) if doc.get("id")}
    house_map = {
        house.get("name"): house
        for house in db.houses.find({}, {"_id": 0, "name": 1, "color": 1, "crest_url": 1, "crest_key": 1})
        if house.get("name")
    }
    items = []
    if map_provinces:
        for province in map_provinces:
            pid = province.get("id")
            if not pid:
                continue
            defaults = default_province_details(pid, province.get("name", pid))
            merged = defaults.copy()
            merged.update(details_docs.get(pid, {}))
            merged["terrain"] = merged.get("terrain") or describe_terrain(
                merged.get("base_temperature", defaults.get("base_temperature", 50)),
                merged.get("vegetation", defaults.get("vegetation", 50)),
                merged.get("rockiness", defaults.get("rockiness", 50)),
                merged.get("is_sea", defaults.get("is_sea", False)),
            )
            house = house_map.get(merged.get("house"))
            if house:
                merged["house_color"] = house.get("color")
                merged["house_crest_url"] = get_house_crest_url(house)
            items.append(merged)
    else:
        for item in details_docs.values():
            item["terrain"] = item.get("terrain") or describe_terrain(
                item.get("base_temperature", 50),
                item.get("vegetation", 50),
                item.get("rockiness", 50),
                item.get("is_sea", False),
            )
            items.append(item)
    return items


@map_routes.route("/province/<province_id>/edit", methods=["GET", "POST"])
def province_edit(province_id):

    map_doc = db.map_data.find_one({"name": "map"}) or {}
    provinces = {p.get("id"): p for p in map_doc.get("provinces", []) if isinstance(p, dict)}
    province = provinces.get(province_id) or {"id": province_id, "name": province_id}
    details = db.province_details.find_one({"id": province_id}) or {}
    defaults = default_province_details(province_id, province.get("name", province_id))

    def get_number(value, fallback=0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return fallback

    houses = list(db.houses.find({}, {"_id": 0}).sort("name", 1))
    house_names = [house.get("name", "") for house in houses if house.get("name")]
    current_house = details.get("house", defaults.get("house", "Unassigned"))
    if current_house and current_house not in house_names and current_house != "Unassigned":
        house_names.append(current_house)
        house_names.sort()

    if request.method == "POST":
        name = request.form.get("name", "").strip() or province.get("name", province_id)
        house = request.form.get("house", "").strip() or defaults.get("house", "Unassigned")
        political_control = request.form.get("political_control", "").strip() or defaults.get("political_control", "Neutral")
        tax_rate = parse_tax_rate(request.form.get("tax_rate", "").strip() or defaults.get("tax_rate", 50))
        base_temperature = get_int(request.form.get("base_temperature"), defaults.get("base_temperature", 50))
        base_temperature = max(0, min(100, base_temperature))
        base_food_richness = int(round(get_number(details.get("base_food_richness"), defaults.get("base_food_richness", 0))))
        base_mounts_richness = int(round(get_number(details.get("base_mounts_richness"), defaults.get("base_mounts_richness", 0))))
        is_sea = request.form.get("is_sea") == "on"
        vegetation = get_int(request.form.get("vegetation"), defaults.get("vegetation", 50))
        vegetation = max(0, min(100, vegetation))
        rockiness = get_int(request.form.get("rockiness"), defaults.get("rockiness", 50))
        rockiness = max(0, min(100, rockiness))
        if is_sea:
            vegetation = 0
            rockiness = 0
        population = int(round(get_number(request.form.get("population"))))
        prosperity = get_number(request.form.get("prosperity"))

        resource_names = [item.strip() for item in request.form.getlist("resource_name") if item.strip()]
        richness_vals = request.form.getlist("richness")
        stockpiles_vals = request.form.getlist("stockpiles")

        def build_metric(values):
            metric = {}
            for idx, resource in enumerate(resource_names):
                if idx >= len(values):
                    break
                metric[resource] = int(round(get_number(values[idx])))
            return metric

        def build_metric_from_existing(source):
            metric = {}
            source = source if isinstance(source, dict) else {}
            for resource in resource_names:
                metric[resource] = get_number(source.get(resource))
            return metric

        building_names = request.form.getlist("building_name")
        building_statuses = request.form.getlist("building_status")
        buildings_state = []
        for idx, building_name in enumerate(building_names):
            building_name = building_name.strip()
            if not building_name:
                continue
            status = building_statuses[idx] if idx < len(building_statuses) else "finished"
            if status not in ("construction", "upgrading", "finished"):
                status = "finished"
            buildings_state.append({"name": building_name, "status": status})
        unit_stationed_ids = request.form.getlist("unit_stationed_id")
        unit_stationed_counts = request.form.getlist("unit_stationed_count")
        units_dict = {}
        for idx, uid in enumerate(unit_stationed_ids):
            uid = uid.strip()
            if not uid:
                continue
            count = get_int(unit_stationed_counts[idx] if idx < len(unit_stationed_counts) else 0, 0)
            if count > 0:
                units_dict[uid] = units_dict.get(uid, 0) + count

        unit_training_ids = request.form.getlist("unit_training_id")
        unit_training_counts = request.form.getlist("unit_training_count")
        unit_training_ticks_list = request.form.getlist("unit_training_ticks")
        units_state_list = []
        for idx, uid in enumerate(unit_training_ids):
            uid = uid.strip()
            if not uid:
                continue
            count = get_int(unit_training_counts[idx] if idx < len(unit_training_counts) else 1, 1)
            ticks = get_int(unit_training_ticks_list[idx] if idx < len(unit_training_ticks_list) else 0, 0)
            if count > 0:
                units_state_list.append({"unit_id": uid, "count": count, "remaining_ticks": max(0, ticks)})

        richness_map = build_metric(richness_vals)
        if "Food" in richness_map:
            base_food_richness = int(round(richness_map.get("Food", base_food_richness)))
        if "Mounts" in richness_map:
            base_mounts_richness = int(round(richness_map.get("Mounts", base_mounts_richness)))
        if is_sea:
            base_mounts_richness = 0

        payload = {
            "id": province_id,
            "name": name,
            "house": house,
            "political_control": political_control,
            "tax_rate": tax_rate,
            "base_temperature": base_temperature,
            "base_food_richness": base_food_richness,
            "base_mounts_richness": base_mounts_richness,
            "is_sea": is_sea,
            "vegetation": vegetation,
            "rockiness": rockiness,
            "population": population,
            "prosperity": prosperity,
            "resources": resource_names,
            "richness": richness_map,
            "production": build_metric_from_existing(details.get("production")),
            "consumption": build_metric_from_existing(details.get("consumption")),
            "local_net_production": build_metric_from_existing(details.get("local_net_production")),
            "trade": build_metric_from_existing(details.get("trade")),
            "total_net_production": build_metric_from_existing(details.get("total_net_production")),
            "stockpiles": build_metric(stockpiles_vals),
            "buildings_state": buildings_state,
            "buildings": [item["name"] for item in buildings_state],
            "units": units_dict,
            "units_state": units_state_list,
        }

        db.province_details.update_one({"id": province_id}, payload, upsert=True)

        map_doc = db.map_data.find_one({"name": "map"}) or {}
        provinces = map_doc.get("provinces", [])
        if isinstance(provinces, list):
            updated = []
            changed = False
            for item in provinces:
                if not isinstance(item, dict):
                    updated.append(item)
                    continue
                if item.get("id") == province_id and item.get("name") != name:
                    copy_item = item.copy()
                    copy_item["name"] = name
                    updated.append(copy_item)
                    changed = True
                else:
                    updated.append(item)
            if changed:
                db.map_data.update_one({"name": "map"}, {"provinces": updated})

        return redirect(url_for("map_routes.province_detail", province_id=province_id))

    building_effects = calculate_building_effects(details)
    resource_flows = calculate_resource_flows(details, building_effects)

    resource_names = details.get("resources") if isinstance(details.get("resources"), list) else defaults.get("resources", [])
    resource_names = list(resource_names) + ["", "", ""]
    richness_map = details.get("richness") if isinstance(details.get("richness"), dict) else {}
    production_map = resource_flows.get("production", {})
    consumption_map = resource_flows.get("consumption", {})
    local_net_map = resource_flows.get("local_net_production", {})
    trade_map = resource_flows.get("trade", {})
    total_net_map = resource_flows.get("total_net_production", {})
    trade_doc = current_market()
    trade_totals = freight_plan(trade_doc)[0]
    if isinstance(trade_totals, dict) and province_id in trade_totals:
        province_trade = trade_totals.get(province_id, {})
        if isinstance(province_trade, dict):
            trade_map = {**trade_map, **province_trade}
            total_net_map = total_net_map.copy()
            for resource, delta in province_trade.items():
                try:
                    delta_val = float(delta)
                except (TypeError, ValueError):
                    delta_val = 0
                total_net_map[resource] = total_net_map.get(resource, 0) + delta_val
    stockpiles_map = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}

    resources = []
    for name in resource_names:
        stock_val = stockpiles_map.get(name)
        net_val = total_net_map.get(name)
        resources.append(
            {
                "name": name,
                "richness": int(round(richness_map.get(name, 0))),
                "production": int(round(production_map.get(name, 0))),
                "consumption": int(round(consumption_map.get(name, 0))),
                "local_net_production": int(round(local_net_map.get(name, 0))),
                "trade": int(round(trade_map.get(name, 0))),
                "total_net_production": int(round(total_net_map.get(name, 0))),
                "stockpiles": int(round(stockpiles_map.get(name, 0))),
                "net_class": net_change_class(net_val, stock_val),
            }
        )

    buildings_catalog = load_buildings()
    building_names = sorted({b.get("name") for b in buildings_catalog if isinstance(b, dict) and b.get("name")})
    building_rows = building_effects.get("states", [])
    for _ in range(5):
        building_rows.append({"name": "", "status": "finished"})

    edit_type_order = {"infantry": 0, "cavalry": 1, "ranged": 2, "support": 3}
    all_unit_defs_edit = load_all_units()
    unit_catalog_edit = sorted(
        all_unit_defs_edit.values(),
        key=lambda u: (edit_type_order.get(u.get("unit_type"), 99), u.get("name", ""))
    )
    units_stationed_edit = details.get("units") if isinstance(details.get("units"), dict) else {}
    unit_rows = [{"id": uid, "count": count} for uid, count in units_stationed_edit.items()]
    for _ in range(3):
        unit_rows.append({"id": "", "count": ""})
    units_state_edit = details.get("units_state") if isinstance(details.get("units_state"), list) else []
    unit_training_rows = list(units_state_edit)
    for _ in range(2):
        unit_training_rows.append({"unit_id": "", "count": "", "remaining_ticks": ""})

    return render_template(
        "province_edit.html",
        province_id=province_id,
        province_name=details.get("name") or province.get("name") or province_id,
        house=current_house,
        political_control=details.get("political_control", defaults.get("political_control", "Neutral")),
        tax_rate=parse_tax_rate(details.get("tax_rate", defaults.get("tax_rate", 50))),
        base_temperature=details.get("base_temperature", defaults.get("base_temperature", 50)),
        base_food_richness=details.get("base_food_richness", details.get("richness", {}).get("Food", defaults.get("base_food_richness", 0))),
        base_mounts_richness=details.get("base_mounts_richness", details.get("richness", {}).get("Mounts", defaults.get("base_mounts_richness", 0))),
        is_sea=details.get("is_sea", defaults.get("is_sea", False)),
        vegetation=details.get("vegetation", defaults.get("vegetation", 50)),
        rockiness=details.get("rockiness", defaults.get("rockiness", 50)),
        houses=house_names,
        population=details.get("population", defaults.get("population", 0)),
        prosperity=details.get("prosperity", defaults.get("prosperity", 0)),
        resources=resources,
        building_rows=building_rows,
        building_options=building_names,
        unit_rows=unit_rows,
        unit_training_rows=unit_training_rows,
        unit_catalog=unit_catalog_edit,
    )


@map_routes.route("/houses")
def houses_list():
    houses = list(db.houses.find({}, {"_id": 0}).sort("name", 1))
    return render_template("houses_list.html", houses=houses)


@map_routes.route("/houses/<house_id>")
def house_detail(house_id):
    house = db.houses.find_one({"id": house_id}, {"_id": 0})
    if not house:
        abort(404)
    house["crest_display_url"] = get_house_crest_url(house)
    overlord = None
    if house.get("overlord_id"):
        overlord = db.houses.find_one({"id": house.get("overlord_id")}, {"_id": 0})
    owner = {"name": PLAYER_NAME} if house.get("owner_id") == PLAYER_ID else None
    capital = None
    if house.get("capital_province_id"):
        map_doc = db.map_data.find_one({"name": "map"}) or {}
        capital = next(
            (p for p in map_doc.get("provinces", []) if p.get("id") == house.get("capital_province_id")),
            None,
        )
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    map_names = {p.get("id"): p.get("name") for p in map_doc.get("provinces", []) if isinstance(p, dict)}
    defaults = load_schema_defaults()
    trade_doc = current_market()
    trade_totals = freight_plan(trade_doc)[0]
    provinces = []
    for details in db.province_details.find({"house": house.get("name", "")}, {"_id": 0}):
        pid = details.get("id")
        if not pid:
            continue
        province_name = details.get("name") or map_names.get(pid) or pid
        building_effects = calculate_building_effects(details)
        resource_flows = calculate_resource_flows(details, building_effects)
        richness_map = details.get("richness") if isinstance(details.get("richness"), dict) else {}
        stockpiles_map = details.get("stockpiles") if isinstance(details.get("stockpiles"), dict) else {}
        resource_names = details.get("resources") if isinstance(details.get("resources"), list) else defaults.get("resources", [])
        calculated = calculate_food_mounts_richness(details)
        trade_for_province = trade_totals.get(pid, {}) if isinstance(trade_totals, dict) else {}
        resources = []
        for name in resource_names:
            if name == "Food":
                if "Food" in richness_map or "base_food_richness" in details:
                    richness_val = int(round(calculated.get("food", richness_map.get(name, 0))))
                else:
                    richness_val = "-"
            elif name == "Mounts":
                if "Mounts" in richness_map or "base_mounts_richness" in details:
                    richness_val = int(round(calculated.get("mounts", richness_map.get(name, 0))))
                else:
                    richness_val = "-"
            else:
                if name in richness_map:
                    richness_val = int(round(richness_map.get(name, 0)))
                else:
                    richness_val = "-"
            stock_val = stockpiles_map.get(name)
            net_val = resource_flows.get("total_net_production", {}).get(name, 0)
            if isinstance(trade_for_province, dict):
                try:
                    trade_delta = float(trade_for_province.get(name, 0) or 0)
                except (TypeError, ValueError):
                    trade_delta = 0
                net_val += trade_delta
            resources.append(
                {
                    "name": name,
                    "richness": richness_val,
                    "net": int(round(net_val)),
                    "stockpiles": int(round(stock_val or 0)),
                    "net_class": net_change_class(net_val, stock_val),
                }
            )
        provinces.append({"id": pid, "name": province_name, "resources": resources})
    provinces.sort(key=lambda item: item.get("name", item.get("id", "")))
    subjects = list(db.houses.find({"overlord_id": house.get("id")}, {"_id": 0, "id": 1, "name": 1}))
    subjects.sort(key=lambda item: item.get("name", item.get("id", "")))

    # Build relations display: all other houses with their relation to this house
    all_other_houses = list(db.houses.find(
        {"id": {"$ne": house.get("id")}}, {"_id": 0, "id": 1, "name": 1, "overlord_id": 1}
    ))
    house_relations_display = []
    for other in all_other_houses:
        rel = get_house_relation(house.get("name", ""), other.get("name", ""))
        house_relations_display.append({
            "id": other.get("id"),
            "name": other.get("name"),
            "relation": rel,
        })
    house_relations_display.sort(key=lambda r: (r["relation"], r["name"]))

    viewer_house = db.houses.find_one({"owner_id": PLAYER_ID}, {"_id": 0, "id": 1, "name": 1}) or {}
    can_do_diplomacy = bool(viewer_house.get("id") and viewer_house.get("id") != house.get("id"))
    viewer_relation = None
    if viewer_house and viewer_house.get("name"):
        viewer_relation = get_house_relation(viewer_house["name"], house.get("name", ""))

    return render_template(
        "house_detail.html",
        house=house,
        provinces=provinces,
        capital=capital,
        overlord=overlord,
        subjects=subjects,
        owner=owner,
        house_relations=house_relations_display,
        viewer_house=viewer_house,
        war_options=war_options(_get_user_house(), house) if viewer_house else {},
        war_reason=REASONS.get(treaty(viewer_house.get("name"), house["name"]).get("reason")),
        viewer_relation=viewer_relation,
        alliance_incoming=(viewer_relation == "ally_proposed" and
                           treaty(house["name"], viewer_house["name"]).get("offered_by") == house["name"]),
        can_do_diplomacy=can_do_diplomacy,
    )


@map_routes.route("/houses/new", methods=["GET", "POST"])
def house_new():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            return render_template("house_new.html", error="House name is required.")
        house_id = slugify(name)
        if db.houses.find_one({"id": house_id}):
            return render_template("house_new.html", error="A house with this name already exists.")
        color = request.form.get("color", "").strip() or "#777777"
        crest_result = save_house_crest(request.files.get("crest"), house_id)
        crest_url = crest_result.get("url") if crest_result else None
        crest_key = crest_result.get("key") if crest_result else None
        db.houses.update_one(
            {"id": house_id},
            {
                "id": house_id,
                "name": name,
                "description": request.form.get("description", "").strip(),
                "color": color,
                "crest_url": crest_url,
                "crest_key": crest_key,
                "treasury": 0,
                "overlord_id": None,
                "owner_id": PLAYER_ID if request.form.get("play_as") else None,
            },
            upsert=True,
        )
        ensure_families()
        return redirect(url_for("map_routes.house_detail", house_id=house_id))
    return render_template("house_new.html", first_house=not db.houses.find_one({"owner_id": PLAYER_ID}))


@map_routes.route("/houses/<house_id>/edit", methods=["GET", "POST"])
def house_edit(house_id):
    house = db.houses.find_one({"id": house_id}, {"_id": 0})
    if not house:
        abort(404)
    if request.method == "POST":
        description = request.form.get("description", "").strip()
        color = request.form.get("color", "").strip() or house.get("color", "#777777")
        crest_result = save_house_crest(request.files.get("crest"), house_id)
        crest_url = crest_result.get("url") if crest_result else house.get("crest_url")
        crest_key = crest_result.get("key") if crest_result else house.get("crest_key")
        capital_id = request.form.get("capital_province_id", "").strip() or None
        overlord_id = request.form.get("overlord_id", "").strip() or None
        if "allegiance" in house:
            overlord_id = house.get("overlord_id")
        if overlord_id == house_id:
            overlord_id = None
        owner_id = PLAYER_ID if request.form.get("owner_id") == PLAYER_ID else None
        db.houses.update_one(
            {"id": house_id},
            {
                "description": description,
                "color": color,
                "crest_url": crest_url,
                "crest_key": crest_key,
                "capital_province_id": capital_id,
                "overlord_id": overlord_id,
                "owner_id": owner_id,
            },
        )
        return redirect(url_for("map_routes.house_detail", house_id=house_id))
    controlled = list(db.province_details.find({"house": house.get("name", "")}, {"_id": 0, "id": 1, "name": 1}))
    controlled.sort(key=lambda item: item.get("name", item.get("id", "")))
    houses = list(db.houses.find({}, {"_id": 0, "id": 1, "name": 1}))
    houses = [item for item in houses if item.get("id") and item.get("id") != house_id]
    houses.sort(key=lambda item: item.get("name", item.get("id", "")))
    players = [{"id": PLAYER_ID, "name": PLAYER_NAME}]
    house["crest_display_url"] = get_house_crest_url(house)
    return render_template("house_edit.html", house=house, controlled_provinces=controlled, houses=houses, players=players)


def _get_user_house():
    """Return the house document owned by the current user, or None."""
    return db.houses.find_one({"owner_id": PLAYER_ID}, {"_id": 0})


@map_routes.post("/api/wars/<house_id>")
def war_orders(house_id):
    with db.transaction():
        player = _get_user_house()
        target = db.houses.find_one({"id":house_id})
        if not player or not target or get_house_relation(player["name"],target["name"]) != "war":
            abort(403)
        a,b = player["name"],target["name"]
        pact = treaty(a,b)
        turn = db.campaign.find_one()["turn"]
        view = front(a,b,pact,turn)
        order = request.form.get("order")
        try:
            if order != "ransom" and pact.get("vote"):
                raise ValueError("Only war leaders can negotiate the shared treaty.")
            if order == "operation":
                from game.operations import action as operation_action
                message = operation_action(pact,request.form,turn)
            elif order == "objective":
                from game.war_objectives import publish as publish_objective
                message = publish_objective(pact,request.form,turn)
            elif order == "ransom":
                row = next((r for r in view["prisoners"] if r["_id"] == request.form.get("group")),None)
                if not row:
                    raise ValueError("These prisoners have already been released.")
                message = release(row,turn,True)
            elif order == "surrender":
                message = settle(b,a,dict(provinces=[p["id"] for p in view["lost"]],
                                          gold=min(100,max(0,int(player.get("treasury",0)))),tribute=0),turn)
            elif order == "demand":
                if pact.get("retry",0) > turn or pact.get("peace_by") == a:
                    raise ValueError("Wait for the current talks to finish.")
                offer = terms(request.form,view)
                if not any(v for k,v in offer.items() if k not in ("good","impose","against")):
                    raise ValueError("Choose terms or offer peace without demands.")
                db.house_relations.update_one({"house":a,"target_house":b},{"peace_by":a,"terms":offer})
                message = f"Terms sent to {b}. A reply is due next week."
            else:
                abort(400)
        except ValueError as exc:
            return jsonify(messages=[str(exc)], retry=True)
        return jsonify(messages=[message])


def diplomatic_action(house_id, action):
    player = _get_user_house()
    target = db.houses.find_one({"id": house_id})
    if not target or not player:
        abort(403)
    with db.transaction():
        flash(player_action(player, target, action, request.form.get("reason", "land"), request.form.get("objective_id")))
    return redirect(url_for("map_routes.house_detail", house_id=house_id))


@map_routes.post("/api/fealty/<action>")
def feudal_order(action):
    from game.fealty import Realm
    with db.transaction():
        realm = Realm(db.campaign.find_one({"_id":"info"})["turn"])
        # Unranked legacy campaigns can also transfer land and judge a revolt.
        candidates = db.houses.find() if action=="grant-land" or action.startswith("sentence-") else realm.active
        actor = next((h for h in candidates if h.get("owner_id")==PLAYER_ID),None)
        if not actor:
            abort(403)
        try:
            message = realm.handle(actor,action,request.form)
        except ValueError as exc:
            return jsonify(messages=[str(exc)])
        ids = publish([("news",message,None)], category="fealty")
        return jsonify(messages=[message],notice_ids=ids)


@map_routes.post("/api/crown/wars/<action>")
def royal_policy(action):
    with db.transaction():
        king = db.houses.find_one({"royal": True})
        if not king:
            abort(403)
        turn = db.campaign.find_one({"_id": "info"})["turn"]
        a, b = request.form.get("first"), request.form.get("second")
        since = request.form.get("since")
        try:
            if action in ("obey", "refuse"):
                actor = db.houses.find_one({"name": a, "owner_id": PLAYER_ID})
                if not actor:
                    abort(403)
                pact = treaty(a, b)
                if pact.get("relation") != "war" or str(pact.get("since")) != since:
                    raise ValueError("That war has ended.")
                message = answer(king, pact, a, action, turn)
            else:
                if king.get("owner_id") != PLAYER_ID:
                    abort(403)
                message = intervene(king, a, b, action, turn, since)
        except ValueError as exc:
            return jsonify(messages=[str(exc)])
        ids = publish([("news", message, None)], category="crown")
        return jsonify(messages=[message], notice_ids=ids)


@map_routes.post("/api/crown/<house_id>/grant")
def royal_grant(house_id):
    with db.transaction():
        king = db.houses.find_one({"owner_id": PLAYER_ID, "royal": True})
        noble = db.houses.find_one({"id": house_id})
        if not king or not noble:
            abort(403)
        message = grant(king, noble, db.campaign.find_one({"_id": "info"})["turn"])
        ids = publish([("news", message, None)], category="crown")
    return jsonify(messages=[message], notice_ids=ids)


@map_routes.post("/houses/<house_id>/declare-war")
def house_declare_war(house_id):
    return diplomatic_action(house_id, "war")


@map_routes.post("/houses/<house_id>/offer-peace")
def house_offer_peace(house_id):
    return diplomatic_action(house_id, "peace")


@map_routes.post("/houses/<house_id>/offer-alliance")
def house_offer_alliance(house_id):
    return diplomatic_action(house_id, "alliance")


@map_routes.post("/houses/<house_id>/break-alliance")
def house_break_alliance(house_id):
    return diplomatic_action(house_id, "break")


@map_routes.route("/province/<province_id>/reset-temperature", methods=["POST"])
def province_reset_temperature(province_id):
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    vertices = {v.get("id"): v for v in map_doc.get("vertices", []) if isinstance(v, dict) and v.get("id")}
    edges = {e.get("id"): e for e in map_doc.get("edges", []) if isinstance(e, dict) and e.get("id")}
    provinces = {p.get("id"): p for p in map_doc.get("provinces", []) if isinstance(p, dict)}
    province = provinces.get(province_id)
    if not province:
        abort(404)
    avg_y = province_average_y(province, vertices, edges)
    if avg_y is None:
        flash("Could not calculate temperature: no vertex data.")
        return redirect(url_for("map_routes.province_detail", province_id=province_id))
    avg_y = clamp(avg_y, 0, 1)
    base_temp = int(round(10 + (60 - 10) * avg_y))
    db.province_details.update_one(
        {"id": province_id},
        {"base_temperature": base_temp, "temperature": base_temp},
        upsert=True,
    )
    flash(f"Temperature reset to {base_temp}.")
    return redirect(url_for("map_routes.province_detail", province_id=province_id))


@map_routes.route("/province/<province_id>/reset-richness", methods=["POST"])
def province_reset_richness(province_id):
    defaults = load_schema_defaults()
    excluded = {"Metal", "Tools"}
    rules = load_richness_rules()
    if not rules.get("resources"):
        resource_list = defaults.get("resources", [])
        if not isinstance(resource_list, list):
            resource_list = []
        rules["resources"] = [res for res in resource_list if res not in excluded]
    details = db.province_details.find_one({"id": province_id}) or {}
    if not details:
        abort(404)
    merged = defaults.copy()
    merged.update(details)
    rng = random.Random()
    richness = generate_richness_for_province(merged, rules, rng)
    if details.get("richness") and isinstance(details.get("richness"), dict) and not merged.get("is_sea"):
        for keep in excluded:
            if keep in details["richness"]:
                richness[keep] = details["richness"][keep]
    base_food_richness = int(round(richness.get("Food", merged.get("base_food_richness", 0))))
    base_mounts_richness = 0 if merged.get("is_sea") else int(
        round(richness.get("Mounts", merged.get("base_mounts_richness", 0)))
    )
    db.province_details.update_one(
        {"id": province_id},
        {
            "richness": richness,
            "base_food_richness": base_food_richness,
            "base_mounts_richness": base_mounts_richness,
        },
        upsert=True,
    )
    flash("Richness reset.")
    return redirect(url_for("map_routes.province_detail", province_id=province_id))


@map_routes.route("/admin/provinces/assign-temperature", methods=["GET", "POST"])
def assign_province_temperatures():
    if request.method == "GET":
        return render_template("admin_confirm.html", heading="Assign Province Temperatures",
            button="Replace temperatures",
            warning="Replaces the base and current temperature of every province with a value "
                    "based only on its north-south position. There is no undo, so save first.")
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    vertices = {v.get("id"): v for v in map_doc.get("vertices", []) if isinstance(v, dict) and v.get("id")}
    edges = {e.get("id"): e for e in map_doc.get("edges", []) if isinstance(e, dict) and e.get("id")}
    provinces = [p for p in map_doc.get("provinces", []) if isinstance(p, dict)]
    updates = 0
    for province in provinces:
        pid = province.get("id")
        if not pid:
            continue
        avg_y = province_average_y(province, vertices, edges)
        if avg_y is None:
            continue
        avg_y = clamp(avg_y, 0, 1)
        base_temp = 10 + (60 - 10) * avg_y
        base_temp = int(round(base_temp))
        db.province_details.update_one(
            {"id": pid},
            {"base_temperature": base_temp, "temperature": base_temp},
            upsert=True,
        )
        updates += 1
    flash(f"Assigned temperatures to {updates} provinces.")
    return redirect(url_for("map_routes.tick_manager"))


@map_routes.route("/buildings")
def buildings_list():
    buildings = load_buildings()
    return render_template("buildings_list.html", buildings=buildings)


@map_routes.route("/units")
def units_list():
    all_unit_defs = load_all_units()
    units = []
    for unit_def in sorted(all_unit_defs.values(), key=lambda u: (u.get("unit_type", ""), u.get("name", ""))):
        unit_size = unit_def.get("unit_size", 1) or 1
        upkeep_per_100 = {
            k: round(float(v) / unit_size * 100, 1)
            for k, v in unit_def.get("upkeep", {}).items()
        }
        training_cost = unit_def.get("training_cost", {})
        units.append({
            "id": unit_def.get("id"),
            "name": unit_def.get("name"),
            "description": unit_def.get("description", ""),
            "unit_type": unit_def.get("unit_type"),
            "weapon": unit_def.get("weapon"),
            "target_enemy_type": unit_def.get("target_enemy_type"),
            "unit_size": unit_size,
            "hp_per_unit": unit_def.get("hp_per_unit"),
            "damage_per_unit": unit_def.get("damage_per_unit"),
            "training_time_ticks": unit_def.get("training_time_ticks"),
            "training_cost": training_cost,
            "upkeep_per_100": upkeep_per_100,
        })
    return render_template("units_list.html", units=units)


@map_routes.route("/admin/provinces/assign-richness", methods=["GET", "POST"])
def assign_province_richness():
    if request.method == "GET":
        return render_template("admin_confirm.html", heading="Assign Province Richness",
            button="Reroll richness",
            warning="Rerolls the resource richness of every province at random. "
                    "There is no undo, so save first.")
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    provinces = [p for p in map_doc.get("provinces", []) if isinstance(p, dict)]
    defaults = load_schema_defaults()
    excluded = {"Metal", "Tools"}
    rules = load_richness_rules()
    if not rules.get("resources"):
        resource_list = defaults.get("resources", [])
        if not isinstance(resource_list, list):
            resource_list = []
        rules["resources"] = [res for res in resource_list if res not in excluded]
    rng = random.Random()
    updates = 0
    for province in provinces:
        pid = province.get("id")
        if not pid:
            continue
        details = db.province_details.find_one({"id": pid}) or {}
        merged = defaults.copy()
        merged.update(details)
        richness = generate_richness_for_province(merged, rules, rng)
        if details.get("richness") and isinstance(details.get("richness"), dict) and not merged.get("is_sea"):
            for keep in excluded:
                if keep in details["richness"]:
                    richness[keep] = details["richness"][keep]
        base_food_richness = int(round(richness.get("Food", merged.get("base_food_richness", 0))))
        base_mounts_richness = 0 if merged.get("is_sea") else int(
            round(richness.get("Mounts", merged.get("base_mounts_richness", 0)))
        )
        db.province_details.update_one(
            {"id": pid},
            {
                "richness": richness,
                "base_food_richness": base_food_richness,
                "base_mounts_richness": base_mounts_richness,
            },
            upsert=True,
        )
        updates += 1
    flash(f"Rerolled richness in {updates} provinces.")
    return redirect(url_for("map_routes.tick_manager"))


@map_routes.route("/admin/provinces/tick-resources", methods=["POST"])
def tick_province_resources():
    outcome = run_resource_tick()
    flash(
        f"Resource tick complete: {outcome.get('updated', 0)} provinces updated."
    )
    return redirect(request.referrer or url_for("map_routes.map_viewer"))


@map_routes.route("/admin/provinces/tick-trade", methods=["POST"])
def tick_trade_routes():
    result = run_trade_tick_sync(PLAYER_ID)
    flash(result.get("message"))
    return redirect(request.referrer or url_for("map_routes.map_viewer"))


@map_routes.route("/admin/provinces/tick-migration", methods=["POST"])
def tick_migration_routes():
    outcome = run_migration_tick()
    if outcome.get("routes"):
        flash(f"Migration tick complete: {outcome.get('routes', 0)} routes updated.")
    else:
        flash("Migration tick complete: 0 routes.")
    return redirect(request.referrer or url_for("map_routes.map_viewer"))


@map_routes.route("/admin/season")
def season_admin():
    mod_doc = db.global_modifiers.find_one({"name": "global_modifiers"}) or {}
    current = {
        "temp_offset": round(float(mod_doc.get("season_temp_offset", 0.0)), 2),
        "trend":       round(float(mod_doc.get("season_trend", 0.0)), 4),
        "nudge_dir":   int(mod_doc.get("season_nudge_dir", 1)),
        "breakpoint":  round(float(mod_doc.get("season_breakpoint", BP_MAX)), 2),
    }
    history = list(
        db.season_history.find({}, {"_id": 0, "temp_offset": 1, "trend": 1, "nudge_dir": 1})
        .sort("created_at", 1)
    )
    return render_template("season_admin.html", current=current, history=history)


@map_routes.route("/admin/trade-routes")
def trade_routes_overview():
    trade_doc = current_market()
    auto_routes = trade_doc.get("routes", []) if isinstance(trade_doc.get("routes"), list) else []
    trade_debug = trade_doc.get("debug") if isinstance(trade_doc.get("debug"), dict) else None
    player_routes = list(db.player_trade_routes.find({}, {"_id": 0})) if "player_trade_routes" in db.list_collection_names() else []
    jobs = list(db.trade_tick_jobs.find({}).sort("created_at", -1).limit(10))
    for job in jobs:
        if job.get("_id"):
            job["_id"] = str(job["_id"])
        for key in ("created_at", "started_at", "finished_at"):
            if job.get(key):
                job[key] = job[key].strftime("%Y-%m-%d %H:%M:%S")

    map_doc = db.map_data.find_one({"name": "map"}) or {}
    map_names = {p.get("id"): p.get("name") for p in map_doc.get("provinces", []) if isinstance(p, dict)}

    def enrich(routes):
        enriched = []
        for route in routes:
            if not isinstance(route, dict):
                continue
            enriched.append(
                {
                    **route,
                    "from_name": map_names.get(route.get("from"), route.get("from")),
                    "to_name": map_names.get(route.get("to"), route.get("to")),
                }
            )
        return enriched

    return render_template(
        "trade_routes.html",
        auto_routes=enrich(auto_routes),
        player_routes=enrich(player_routes),
        trade_debug=trade_debug,
        trade_jobs=jobs,
    )


@map_routes.route("/commands", methods=["GET"])
def house_commands():
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    map_names = {p.get("id"): p.get("name") for p in map_doc.get("provinces", []) if isinstance(p, dict)}

    commands = list(
        db.house_commands.find({"owner_id": PLAYER_ID}).sort("created_at", -1)
    )
    for cmd in commands:
        if cmd.get("_id"):
            cmd["_id"] = str(cmd["_id"])
        cmd["province_name"] = map_names.get(cmd.get("province_id"), cmd.get("province_id"))
        cmd["detail_summary"] = json.dumps(cmd.get("payload", {}))
        cmd["result_message"] = cmd.get("result_message", "")
        cmd["created_at"] = cmd.get("created_at").strftime("%Y-%m-%d %H:%M") if cmd.get("created_at") else ""
        cmd["processed_at"] = cmd.get("processed_at").strftime("%Y-%m-%d %H:%M") if cmd.get("processed_at") else ""

    return render_template(
        "house_commands.html",
        commands=commands,
    )


@map_routes.route("/commands/<command_id>/cancel", methods=["POST"])
def cancel_command(command_id):
    try:
        command_obj_id = record_id(command_id)
    except Exception:
        abort(404)
    command = db.house_commands.find_one({"_id": command_obj_id})
    if not command or command.get("owner_id") != PLAYER_ID:
        abort(403)
    db.house_commands.delete_one({"_id": command["_id"]})
    flash("Command cancelled.")
    return redirect(url_for("map_routes.house_commands"))


@map_routes.route("/admin/commands")
def admin_commands():
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    map_names = {p.get("id"): p.get("name") for p in map_doc.get("provinces", []) if isinstance(p, dict)}
    commands = list(db.house_commands.find({}).sort("created_at", -1))
    for cmd in commands:
        cmd["province_name"] = map_names.get(cmd.get("province_id"), cmd.get("province_id"))
        cmd["detail_summary"] = json.dumps(cmd.get("payload", {}))
        cmd["result_message"] = cmd.get("result_message", "")
        cmd["created_at"] = cmd.get("created_at").strftime("%Y-%m-%d %H:%M") if cmd.get("created_at") else ""
        cmd["processed_at"] = cmd.get("processed_at").strftime("%Y-%m-%d %H:%M") if cmd.get("processed_at") else ""
    return render_template("admin_commands.html", commands=commands)


@map_routes.route("/api/map-data", methods=["GET", "POST"])
def map_data():
    """
    Persist and retrieve shared map geometry (vertices, edges, provinces).
    Data is stored as a single document keyed by name=map.
    """
    if request.method == "GET":
        doc = db.map_data.find_one({"name": "map"})
        if not doc:
            return jsonify({"vertices": [], "edges": [], "provinces": []})
        doc.pop("_id", None)
        doc.pop("name", None)
        return jsonify(doc)

    payload = request.get_json(silent=True) or {}

    def clean_vertices(vertices):
        cleaned = []
        for item in vertices or []:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("id", "")).strip()
            try:
                x_val = float(item.get("x"))
                y_val = float(item.get("y"))
            except (TypeError, ValueError):
                continue
            if not vid:
                continue
            cleaned.append({"id": vid, "x": x_val, "y": y_val})
        return cleaned

    def clean_edges(edges, vertex_ids):
        cleaned = []
        for item in edges or []:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("id", "")).strip()
            verts = [vid for vid in item.get("vertexIds", []) if vid in vertex_ids]
            if not eid or len(verts) < 2:
                continue
            cleaned.append({"id": eid, "vertexIds": verts})
        return cleaned

    def clean_provinces(provinces, edge_ids):
        cleaned = []
        for item in provinces or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id", "")).strip()
            name = str(item.get("name", pid)).strip() or pid
            edges = [eid for eid in item.get("edgeIds", []) if eid in edge_ids]
            if not pid or not edges:
                continue
            cleaned.append({"id": pid, "name": name, "edgeIds": edges})
        return cleaned

    vertices = clean_vertices(payload.get("vertices", []))
    vertex_ids = {v["id"] for v in vertices}
    edges = clean_edges(payload.get("edges", []), vertex_ids)
    edge_ids = {e["id"] for e in edges}
    provinces = clean_provinces(payload.get("provinces", []), edge_ids)

    # The editor only sends geometry. Keep the coast, river, crossing and biome
    # details of every shape it kept, but not of a new shape reusing a freed ID.
    saved = db.map_data.find_one({"name": "map"}) or {}

    def keep_details(kind, rows, parts):
        known = {row["id"]: row for row in saved.get(kind, [])}
        kept = [(known.get(row["id"], {}), row) for row in rows]
        return [{**old, **row} if set(old.get(parts, ())) & set(row[parts]) else row
                for old, row in kept]

    edges = keep_details("edges", edges, "vertexIds")
    provinces = keep_details("provinces", provinces, "edgeIds")
    drawn = {e["id"]: set(e["vertexIds"]) for e in edges}
    before = {e["id"]: e["vertexIds"] for e in saved.get("edges", [])}
    blocked = [eid for eid in saved.get("blocked_edges", ())
               if drawn.get(eid, set()) & set(before.get(eid, ()))]

    db.map_data.update_one(
        {"name": "map"},
        {
            "name": "map",
            "vertices": vertices,
            "edges": edges,
            "provinces": provinces,
            **({"blocked_edges": blocked} if "blocked_edges" in saved else {}),
            "updated_at": datetime.datetime.utcnow(),
        },
        upsert=True,
    )
    return jsonify({"status": "ok"})
