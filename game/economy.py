import math
from contextvars import ContextVar
from contextlib import contextmanager
import re
from game.rules import (
    clamp,
    load_buildings,
    load_food_mounts_rules,
    load_population_rules,
    load_terrain_rules,
)
from helpers.units_helper import load_all_units


STABILITY_PER_UNIT = 0.05
RECIPES = (
    ("Wood", "Planks", "wood", "planks"),
    ("Stone", "Slabs", "stone", "slabs"),
    ("Metal Ore", "Metal", "ore", "metal"),
    ("Metal", "Tools", "metal", "tools"),
)


def workforce(details):
    jobs = calculate_workforce_required(details)
    available = max(0, calculate_workforce_available(details))
    return dict(jobs=jobs, available=available, ratio=min(1, available / jobs) if jobs else 1)


def dismantle_weeks(building):
    return max(1, math.ceil(building.get("building_time_ticks", 1) / 2))


def parse_tax_rate(value):
    if value is None:
        return 25
    if isinstance(value, (int, float)):
        return int(round(float(value)))
    text = str(value).strip()
    match = re.search(r"[-+]?\d*\.?\d+", text)
    if not match:
        return 25
    try:
        return int(round(float(match.group(0))))
    except ValueError:
        return 25


def get_pops_per_food():
    rules = load_population_rules()
    value = rules.get("pops_per_food", 60)
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 60
    if value <= 0:
        return 60
    return value


def get_workforce_ratio():
    rules = load_population_rules()
    value = rules.get("workforce_ratio", 1)
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 1
    if value <= 0:
        return 1
    return value


def rule_matches(rule, temperature, vegetation, rockiness, is_sea=False):
    if "is_sea" in rule and bool(rule.get("is_sea")) != bool(is_sea):
        return False

    def unpack_range(range_value, min_key, max_key):
        if isinstance(range_value, (list, tuple)) and len(range_value) >= 2:
            return range_value[0], range_value[1]
        return rule.get(min_key), rule.get(max_key)

    min_temp, max_temp = unpack_range(rule.get("temperature"), "min_temperature", "max_temperature")
    min_veg, max_veg = unpack_range(rule.get("vegetation"), "min_vegetation", "max_vegetation")
    min_rock, max_rock = unpack_range(rule.get("rockiness"), "min_rockiness", "max_rockiness")

    if min_temp is not None and temperature < min_temp:
        return False
    if max_temp is not None and temperature > max_temp:
        return False
    if min_veg is not None and vegetation < min_veg:
        return False
    if max_veg is not None and vegetation > max_veg:
        return False
    if min_rock is not None and rockiness < min_rock:
        return False
    if max_rock is not None and rockiness > max_rock:
        return False
    return True


def describe_terrain(temperature, vegetation, rockiness, is_sea=False):
    rules = load_terrain_rules()
    for rule in rules:
        name = rule.get("name")
        if not name:
            continue
        if rule_matches(rule, temperature, vegetation, rockiness, is_sea):
            return name
    if is_sea:
        return "Sea"
    return "Unknown"


def capital_penalty(house):
    if house.get("royal") or house.get("rank") == "King":
        return 5
    return 10 if house.get("rank") == "Warden" else 20


def administration(places, houses):
    """Allow each rank a personal domain before administration strains stability."""
    from collections import Counter
    counts = Counter(p.get("house") for p in places if not p.get("is_sea"))
    houses = list(houses)
    penalties = {h["name"]:capital_penalty(h) for h in houses}
    limits = {h["name"]:(15 if h.get("royal") else 7 if h.get("rank")=="Warden" else 3)
              if h.get("large_realm") else
              (7 if h.get("royal") else 5 if h.get("rank")=="Warden" else 3) for h in houses}
    for place in places:
        name = place.get("house")
        if name in limits:
            place["capital_penalty"] = penalties[name]
            place["domain_limit"] = limits[name]
            place["domain_count"] = counts[name]


def unrest_loss(stability):
    return .5 if stability<=-50 else .25 if stability<=-25 else 0


def stability_factors(details, distance_to_capital=0, total_net_map=None, isolated=False):
    tax_rate = parse_tax_rate(details.get("tax_rate", 0))
    try:
        distance = float(distance_to_capital or 0)
    except (TypeError, ValueError):
        distance = 0
    total_net_map = total_net_map if isinstance(total_net_map, dict) else {}
    try:
        luxury_net = float(total_net_map.get("Luxuries", 0))
    except (TypeError, ValueError):
        luxury_net = 0
    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    population_capacity = calculate_population_capacity(details)
    try:
        population_capacity = float(population_capacity)
    except (TypeError, ValueError):
        population_capacity = 0
    overage = max(0, population - population_capacity)

    excess = max(0,details.get("domain_count",0)-details.get("domain_limit",0))
    # Local units already include formed armies. Visitors and besiegers are separate.
    stationed = sum((details.get("units") or {}).values())
    return {"Levy unrest": -details.get("levy_unrest",0), "Stationed troops": stationed * STABILITY_PER_UNIT,
            "Oversized domain":-min(80,8*excess),"Base":100, "Hunger":-min(50,10*details.get("hunger_weeks",0)),
            "Taxes":-2*tax_rate, "Capital distance":-details.get("capital_penalty",20)*distance,
            "Cut off from capital":-60 if isolated else 0,
            "Net luxuries":2*luxury_net, "Overcrowding":-0.1*overage}


def calculate_stability(details, distance_to_capital=0, total_net_map=None, isolated=False):
    factors = stability_factors(details, distance_to_capital, total_net_map, isolated)
    return int(round(clamp(sum(factors.values()), -100, 100)))


def calculate_population_growth(details):
    if details.get("is_sea") or details.get("hunger_weeks") or details.get("freezing_weeks"):
        return 0
    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    population_capacity = calculate_population_capacity(details)
    try:
        population_capacity = float(population_capacity)
    except (TypeError, ValueError):
        population_capacity = 0
    prosperity = details.get("prosperity", 0)
    try:
        prosperity = float(prosperity)
    except (TypeError, ValueError):
        prosperity = 0
    return monthly_growth(population,population_capacity,prosperity,details.get("stability",0), details)


def monthly_growth(population, population_capacity, prosperity, stability, town=None):
    """Natural growth uses housing as a curve parameter, not a population ceiling."""
    if population_capacity <= 0:
        return 0
    base_growth = population_capacity * 0.0004
    s_curve_growth = population * 0.005 * (1 - population / population_capacity) * (1 + (prosperity / 100))
    growth = base_growth + s_curve_growth
    if stability<=-50:
        return min(0,growth)
    if growth > 0 and town:
        from game.specialization import industrial_factor
        growth *= industrial_factor(town)
    return growth


def calculate_population_change(details):
    if details.get("is_sea"):
        return 0
    if "population_change" in details:
        try:
            return float(details.get("population_change") or 0)
        except (TypeError, ValueError):
            return 0
    return calculate_population_growth(details)


def calculate_population_capacity(details):
    effects = calculate_building_effects(details)
    return effects.get("benefits", {}).get("population_capacity", 0)


def calculate_tax_base(details, trade_totals=None):
    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    labor = workforce(details)
    workforce_employed = min(labor["available"], labor["jobs"])
    prosperity = details.get("prosperity", 0)
    try:
        prosperity = float(prosperity)
    except (TypeError, ValueError):
        prosperity = 0
    prosperity = clamp(prosperity, -100, 100)
    prosperity_multiplier = 1 + (prosperity / 100) * 0.5

    trade_totals = trade_totals if isinstance(trade_totals, dict) else {}
    export_total = 0
    import_total = 0
    for value in trade_totals.values():
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            continue
        if numeric < 0:
            export_total += abs(numeric)
        elif numeric > 0:
            import_total += numeric
    trade_impact = export_total - import_total
    weighted_population = (population - workforce_employed) + (workforce_employed * 2)

    return int(round((weighted_population * prosperity_multiplier) + trade_impact))


def calculate_migration_attraction(details):
    if details.get("is_sea"):
        return 0
    prosperity = details.get("prosperity", 0)
    try:
        prosperity = float(prosperity)
    except (TypeError, ValueError):
        prosperity = 0
    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    population_capacity = calculate_population_capacity(details)
    try:
        population_capacity = float(population_capacity)
    except (TypeError, ValueError):
        population_capacity = 0
    migration_attraction = prosperity * 100 - min(5000,1000*details.get("hunger_weeks",0))
    if prosperity > 0:
        room = population_capacity - population
        # Scale positive vacancy to a Tier 1 town. Keep the overcrowding penalty.
        if room > 0 and population_capacity > 0:
            room = 5000 * room / population_capacity
        migration_attraction += room * (prosperity / 100)
    return int(round(migration_attraction))


def _catalog():
    # The rules loader reuses its list until the configuration is reloaded.
    buildings = load_buildings()
    cached = getattr(_catalog, "_cached", None)
    if cached is None or cached[0] is not buildings:
        cached = buildings, build_building_index(buildings)
        _catalog._cached = cached
    return cached[1]


def calculate_workforce_required(details):
    by_name, _ = _catalog()
    total = 0
    for entry in normalize_building_states(details):
        if entry.get("status") in ("construction", "dismantling"):
            continue
        building = by_name.get(entry.get("name"))
        if not building:
            continue
        workforce = building.get("workforce_required", 0)
        try:
            total += float(workforce)
        except (TypeError, ValueError):
            continue
    return total


def calculate_workforce_available(details):
    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    return population * get_workforce_ratio()


def calculate_prosperity_gain_per_tick(details, stability=None, resource_flows=None, stockpiles=None):
    if resource_flows is None:
        building_effects = calculate_building_effects(details)
        resource_flows = calculate_resource_flows(details, building_effects)
    production = resource_flows.get("production", {})
    consumption = resource_flows.get("consumption", {})
    prod_total = sum(float(value) for value in production.values() if isinstance(value, (int, float)))
    cons_total = sum(float(value) for value in consumption.values() if isinstance(value, (int, float)))

    if stability is None:
        stability = calculate_stability(details, 0, resource_flows.get("total_net_production", {}))

    if stability < 0:
        gain = -0.1 * abs(stability)
    else:
        base_gain = prod_total * 0.001 + cons_total * 0.0005
        gain = base_gain * (stability / 100)

    penalty = 0
    stockpiles = stockpiles if isinstance(stockpiles, dict) else details.get("stockpiles", {})
    if isinstance(stockpiles, dict):
        for value in stockpiles.values():
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            if numeric < 0:
                penalty += 0.1 * abs(numeric)
    return gain - penalty


def calculate_temperature(details):
    return details.get("temperature", details.get("base_temperature", 50))


def household_heating(food, temperature):
    if temperature <= 0:
        return food * 3
    if temperature <= 10:
        return round(food * 2.4)
    if temperature <= 25:
        return round(food * 1.8)
    return round(food * 0.9) if temperature <= 50 else 0


def forester_factor(temperature):
    if temperature <= 10:
        return .25 + max(0, temperature) / 40
    if temperature <= 25:
        return .5 + (temperature - 10) / 60
    return min(1, .75 + (temperature - 25) / 100)


def wood_forecast(place, effects, flows):
    """Forecast local logging and heating separately from other Wood uses."""
    from game.specialization import multiplier
    food = round(place.get("population", 0) / get_pops_per_food())
    base = effects.get("benefits", {}).get("wood_production", 0)
    richness = float(place.get("richness", {}).get("Wood", 0) or 0)
    staffing = 0 if place.get("siege") else flows["labor"]["ratio"]
    focus = multiplier(place, "Wood") * flows.get("operation",{}).get("Wood",1)

    def weekly(temp):
        output = base * (richness * forester_factor(temp) / 100) * staffing * focus
        return round(output), household_heating(food, temp)
    return weekly


def temperature_multiplier(rules, temperature, resource_key):
    if resource_key == "Food" and temperature <= rules.get("farm_freeze_at", 0):
        return 0
    points = rules.get("temperature_points", {})
    low_temp, high_temp, t = resolve_temp_brackets(points, temperature)
    if low_temp is None:
        return 1
    low_key = str(int(low_temp) if float(low_temp).is_integer() else low_temp)
    high_key = str(int(high_temp) if float(high_temp).is_integer() else high_temp)
    low_val = points.get(low_key, {}).get(resource_key, 1)
    high_val = points.get(high_key, {}).get(resource_key, 1)
    return low_val + (high_val - low_val) * t


def calculate_food_mounts_richness(details):
    rules = load_food_mounts_rules()
    temperature = details.get("temperature", details.get("base_temperature", 50))
    base_food = details.get("base_food_richness", details.get("richness", {}).get("Food", 0))
    base_mounts = details.get("base_mounts_richness", details.get("richness", {}).get("Mounts", 0))
    food_mult = temperature_multiplier(rules, temperature, "Food")
    mounts_mult = temperature_multiplier(rules, temperature, "Mounts")
    return {
        "food": clamp(round(base_food * food_mult, 2), 0, 162.5),
        "mounts": clamp(round(base_mounts * mounts_mult, 2), 0, 130),
    }


def aggregate_building_benefits(building_names):
    by_name, _ = _catalog()
    totals = {}
    for name in building_names or []:
        building = by_name.get(name)
        if not building:
            continue
        benefits = building.get("benefits", {})
        if not isinstance(benefits, dict):
            continue
        for key, value in benefits.items():
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            totals[key] = totals.get(key, 0) + numeric
    return totals


def normalize_building_states(details):
    states = details.get("buildings_state")
    if isinstance(states, list) and states:
        normalized = []
        for item in states:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            status = item.get("status", "finished")
            if not name:
                continue
            if status not in ("construction", "upgrading", "finished", "dismantling"):
                status = "finished"
            state = {"name": name, "status": status}
            if status in ("construction","upgrading") and item.get("priority") in ("Critical","High","Paused"):
                state["priority"]=item["priority"]
            if status != "finished" and isinstance(item.get("remaining_ticks"), (int, float)):
                state["remaining_ticks"] = item["remaining_ticks"]
            normalized.append(state)
        return normalized
    legacy = details.get("buildings") if isinstance(details.get("buildings"), list) else []
    return [{"name": name, "status": "finished"} for name in legacy if isinstance(name, str) and name]


def build_building_index(buildings):
    by_name = {}
    by_class_tier = {}
    for building in buildings:
        if not isinstance(building, dict):
            continue
        name = building.get("name")
        if name:
            by_name[name] = building
        b_class = building.get("class")
        tier = building.get("tier")
        if b_class and isinstance(tier, (int, float)):
            by_class_tier[(b_class, int(tier))] = building
    return by_name, by_class_tier


def merge_resource_totals(totals, delta):
    if not isinstance(delta, dict):
        return totals
    for key, value in delta.items():
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            continue
        totals[key] = totals.get(key, 0) + numeric
    return totals


class ResourceLedger:
    """Optional itemization for the selected settlement, recorded during the normal calculation."""

    def __init__(self):
        self.rows = {}
        self.providers = {}
        self.notes = {}
        self.districts = {}

    def district(self, good, name, base, stages):
        """Keep only the final output in rows. Show the steps separately, including zero yields."""
        previous = round(base)
        changes = []
        for label, value in stages:
            current = round(value)
            changes.append((label, current - previous))
            previous = current
        self.districts.setdefault(good, {})[name] = dict(base=round(base), changes=changes)
        self.rows.setdefault(good, {})[name] = previous

    def add(self, key, label, amount):
        if amount:
            rows = self.rows.setdefault(key, {})
            rows[label] = rows.get(label, 0) + amount

    def building(self, name, status, benefits, upkeep, cost):
        if status != "construction":
            for key in benefits:
                self.providers.setdefault(key, []).append(name)
            for key, value in upkeep.items():
                self.add(normalize_resource_key(key), name + " upkeep", -float(value))
        if status != "finished":
            label = "Upgrade" if status == "upgrading" else "Construction"
            for key, value in cost.items():
                self.add(normalize_resource_key(key), f"{label} · {name}", -float(value))

    def supplier(self, key):
        return ", ".join(dict.fromkeys(self.providers.get(key, []))) or "Local production"


_weekly_economy = ContextVar("weekly_economy", default=None)


@contextmanager
def weekly_economy():
    token = _weekly_economy.set(({}, {}))
    try:
        yield
    finally:
        _weekly_economy.reset(token)


def district_plan(details, ledger=None):
    """Read-only effects shared by simulation planners with identical districts."""
    cache = _weekly_economy.get()
    if cache is None or ledger is not None:
        return calculate_building_effects(details,ledger)
    key = repr(details.get("buildings_state") or details.get("buildings"))
    if key not in cache[0]:
        cache[0][key] = calculate_building_effects(details)
    return cache[0][key]


# Economic inputs only. Snapshot nested values so later stock and unit
# mutations cannot turn an old forecast into a cache hit.
_FLOW_INPUTS = ("population","temperature","base_temperature","richness","base_food_richness",
                "base_mounts_richness","units","units_state","fleet","stockpiles","house",
                "siege","hunger_weeks","walls","wall_condition","wall_work","prepaid_wall",
                "specialization","transition","industrial_reserve","smith_reserve")


def planned_flows(details,effects,marching_upkeep=None,ledger=None,army_charges=()):
    cache = _weekly_economy.get()
    if cache is None or ledger is not None:
        return calculate_resource_flows(details,effects,marching_upkeep,ledger,army_charges)
    key = (details.get("id"),id(effects),repr((list(map(details.get,_FLOW_INPUTS)),
                                               marching_upkeep,army_charges)))
    flows = cache[1].get(key)
    if flows is None:
        flows = calculate_resource_flows(details,effects,marching_upkeep,ledger,army_charges)
        cache[1][key] = flows
    # Freight, raids and prosperity adjust the working net independently.
    return dict(flows,total_net_production=flows["total_net_production"].copy())


def calculate_building_effects(details, ledger=None):
    by_name, by_class_tier = _catalog()
    states = normalize_building_states(details)
    benefits = {}
    upkeep = {}
    build_cost = {}
    projects = []

    for entry in states:
        building = by_name.get(entry["name"])
        if not building:
            continue
        status = entry["status"]
        if status == "dismantling":
            continue
        current_upkeep = building.get("upkeep", {})
        current_benefits = building.get("benefits", {})
        current_cost = building.get("building_cost_per_tick", {})
        next_cost = None

        if status == "upgrading":
            b_class = building.get("class")
            tier = building.get("tier")
            if b_class and isinstance(tier, (int, float)):
                next_building = by_class_tier.get((b_class, int(tier) + 1))
                if next_building:
                    next_cost = next_building.get("building_cost_per_tick", {})
            next_cost = next_cost if next_cost is not None else current_cost

        if entry.get("priority")=="Paused":
            if status=="upgrading":
                merge_resource_totals(upkeep,current_upkeep)
                merge_resource_totals(benefits,current_benefits)
                if ledger is not None:
                    ledger.building(entry["name"],status,current_benefits,current_upkeep,{})
            continue
        if status in ("construction","upgrading"):
            costs = next_cost if status == "upgrading" else current_cost
            projects.append((entry["name"], status, {normalize_resource_key(k):v for k,v in costs.items()}))
        if ledger is not None:
            ledger.building(entry["name"], status, current_benefits, current_upkeep, {})
        if status == "construction":
            merge_resource_totals(build_cost, current_cost)
        elif status == "upgrading":
            merge_resource_totals(upkeep, current_upkeep)
            merge_resource_totals(benefits, current_benefits)
            merge_resource_totals(build_cost, next_cost)
        else:
            merge_resource_totals(upkeep, current_upkeep)
            merge_resource_totals(benefits, current_benefits)

    from game.policies import PRIORITIES
    priority={s["name"]:PRIORITIES.index(s.get("priority","Normal")) for s in states}
    projects.sort(key=lambda job:priority[job[0]])
    return {"benefits": benefits, "upkeep": upkeep, "build_cost": build_cost, "states": states, "projects":projects}


def normalize_resource_key(key):
    if not key:
        return None
    # Stables define mount_production, while stockpiles and upkeep use Mounts.
    name = key.replace("_", " ").title()
    return {"Mount": "Mounts", "Luxury": "Luxuries"}.get(name, name)


def fund_districts(details, effects, consumption, ledger):
    """Allocate opening supplies after residents and troops. Never borrow future output."""
    benefits = effects.get("benefits", {})
    bill = {normalize_resource_key(k):v for k,v in effects.get("upkeep", {}).items() if v}
    if not bill:
        return benefits, {}, {}, {}
    stock = details.get("stockpiles") or {}
    left = {g:max(0, int(n-consumption.get(g,0))) for g,n in stock.items()}
    states = effects.get("states", [])
    if not states or all(left.get(g,0)>=n for g,n in bill.items()):
        for g,n in bill.items():
            consumption[g] = consumption.get(g,0)+n
        return benefits, {}, {}, {}

    catalog, tiers = _catalog()
    from game.planning import OUTPUT, INPUT
    active = [catalog[j["name"]] for j in states if j["name"] in catalog
              and j["status"] in ("finished","upgrading")]
    # Allocate shared scarce inputs proportionally. Pay whole units only.
    shares = {g:min(1,left.get(g,0)/n) for g,n in bill.items()}
    operation, unmet, fallback = {}, {}, {}
    benefits = benefits.copy()
    def charge(cost, fraction, title):
        for g,n in cost.items():
            paid = min(left.get(g,0),math.ceil(n*fraction-1e-9))
            left[g] = left.get(g,0)-paid
            consumption[g] = consumption.get(g,0)+paid
            if ledger is not None:
                ledger.add(g,title,-paid)

    # Protect the harvest when there are fewer than four weeks of rations.
    # Other districts split what remains, including indivisible last units.
    def priority(b):
        return {"farm":0,"stable":1,"forester":2,"quarry":3}.get(b["class"],4)
    stalled = []
    for b in sorted(active,key=priority):
        kind = b["class"]
        product = OUTPUT.get(kind)
        cost = {normalize_resource_key(k):v for k,v in b["upkeep"].items() if v}
        urgent_farm = (kind=="farm" and calculate_temperature(details)>load_food_mounts_rules().get("farm_freeze_at",0)
                       and (details.get("hunger_weeks") or stock.get("Food",0)<4*consumption.get("Food",0)))
        ratio = min((min(1 if urgent_farm else shares[g],left.get(g,0)/n)
                     for g,n in cost.items()), default=1)
        if ledger is not None:
            for g,n in cost.items():
                ledger.add(g,b["name"]+" upkeep",n)
        charge(cost,ratio,b["name"]+" upkeep")
        if urgent_farm:
            for g,n in cost.items():
                if bill[g]>n:
                    shares[g] = min(1,left.get(g,0)/(bill[g]-n))
        if ratio>=1:
            continue
        if product:
            operation[product] = ratio
        for g,n in cost.items():
            missing = n-math.ceil(n*ratio-1e-9)
            if missing:
                unmet[g] = unmet.get(g,0)+missing
        if not ratio and kind in INPUT:
            stalled.append(b)
    # A mill without its manufactured inputs may run an older recipe, paying
    # that tier's complete bill out of the remaining supplies. Never upgrade for free.
    for b in stalled:
        kind = b["class"]
        for tier in range(b["tier"]-1,0,-1):
            lower = tiers[kind,tier]
            cost = {normalize_resource_key(k):v for k,v in lower["upkeep"].items()}
            if all(left.get(g,0)>=n for g,n in cost.items()) and left.get(INPUT[kind],0)>0:
                charge(cost,1,lower["name"]+" emergency operation")
                benefits.update(lower["benefits"])
                operation[OUTPUT[kind]] = 1
                fallback[OUTPUT[kind]] = "Running as "+lower["name"]
                break
    return benefits, operation, unmet, fallback


def calculate_resource_flows(details, building_effects, marching_upkeep=None, ledger=None, army_charges=()):
    richness_map = details.get("richness") if isinstance(details.get("richness"), dict) else {}
    base_food = details.get("base_food_richness", richness_map.get("Food", 0))
    base_mounts = details.get("base_mounts_richness", richness_map.get("Mounts", 0))
    calculated = calculate_food_mounts_richness(details)
    richness_map = {
        **richness_map,
        "Food": calculated.get("food", base_food),
        "Mounts": calculated.get("mounts", base_mounts),
    }

    labor = workforce(details)
    from game.specialization import multiplier
    efficiency = labor["ratio"]
    consumption = {}
    all_unit_defs = load_all_units()
    def charge_units(unit_id, count, group):
        definition = all_unit_defs.get(unit_id)
        if not definition or not count:
            return
        try:
            count = float(count)
        except (TypeError, ValueError):
            return
        for key, value in definition.get("upkeep", {}).items():
            resource = normalize_resource_key(key)
            if not resource:
                continue
            try:
                cost = float(value) * count
            except (TypeError, ValueError):
                continue
            consumption[resource] = consumption.get(resource, 0) + cost
            if ledger is not None:
                ledger.add(resource, f"{group} · {count:g} × {definition['name']}", -cost)

    for job in details.get("units_state") or []:
        if job.get("source"):
            charge_units(job["source"], 100*job["count"], "Training")
    if isinstance(details.get("units"), dict):
        for uid, count in details["units"].items():
            charge_units(uid, count, "Garrison")
    # All visiting troops are billed by Logistics at their assigned supply town.
    if details.get("fleet"):
        from game.naval import SHIPS
        for kind, spec in SHIPS.items():
            count = details["fleet"].get(kind, 0)
            if count:
                for resource, amount in spec["upkeep"].items():
                    consumption[resource] = consumption.get(resource, 0) + amount * count
                    if ledger is not None:
                        ledger.add(resource, f"Port · {count} × {spec['name']}", -amount * count)

    for name, costs in army_charges:
        for resource, value in costs.items():
            consumption[resource] = consumption.get(resource, 0) + value
            if ledger is not None:
                ledger.add(resource, f"Army supplies · {name}", -value)

    # Older ungrouped movements have no supply record.
    if marching_upkeep:
        for res_key, res_val in marching_upkeep.items():
            rkey = normalize_resource_key(res_key)
            if not rkey:
                continue
            try:
                consumption[rkey] = consumption.get(rkey, 0) + float(res_val)
                if ledger is not None:
                    ledger.add(rkey, "Marching armies", -float(res_val))
            except (TypeError, ValueError):
                pass

    consumption = {key: int(round(value)) for key, value in consumption.items()}

    population = details.get("population", 0)
    try:
        population = float(population)
    except (TypeError, ValueError):
        population = 0
    pops_per_food = get_pops_per_food()
    upkeep_food = consumption.get("Food", 0)
    if population > 0 and pops_per_food > 0:
        consumption["Food"] = consumption.get("Food", 0) + (population / pops_per_food)

    consumption["Food"] = upkeep_food + round(consumption.get("Food", 0)-upkeep_food)

    if ledger is not None:
        ledger.add("Food", f"Residents · {population:,.0f}", upkeep_food - consumption["Food"])

    temperature = calculate_temperature(details)
    firewood = household_heating(max(0, consumption["Food"] - upkeep_food), temperature)
    if firewood:
        consumption["Wood"] = consumption.get("Wood", 0) + firewood
        if ledger is not None:
            ledger.add("Wood", f"Household heating · {temperature:g}°", -firewood)

    benefits, operation, unmet, fallback = fund_districts(details, building_effects, consumption, ledger)
    production = {}
    for key, value in benefits.items():
        if not key.endswith("_production"):
            continue
        resource_key = normalize_resource_key(key.replace("_production", ""))
        if not resource_key:
            continue
        try:
            amount = float(value)
        except (TypeError, ValueError):
            continue
        richness = float(richness_map.get(resource_key, 0) or 0)
        if resource_key == "Wood":
            richness *= forester_factor(calculate_temperature(details))
        output = amount * (richness / 100) * efficiency * multiplier(details,resource_key)
        funding_ratio = operation.get(resource_key, 1)
        output *= funding_ratio
        production[resource_key] = production.get(resource_key, 0) + output
        if ledger is not None:
            # Show rounded intermediate values so the changes sum to the actual weekly yield.
            stages = []
            natural = richness
            if resource_key in ("Food", "Mounts"):
                natural = float(base_food if resource_key == "Food" else base_mounts)
            if resource_key == "Wood":
                natural = float(richness_map.get("Wood", 0) or 0)
            stages.append((f"Richness · {natural:g}%", amount * (natural / 100)))
            if resource_key in ("Food", "Mounts", "Wood"):
                temp = details.get("temperature", details.get("base_temperature", 50))
                frozen = resource_key == "Food" and temp <= load_food_mounts_rules().get("farm_freeze_at", 0)
                effect = "Frozen fields" if frozen else f"{richness:g}% effective richness"
                stages.append((f"Temperature · {temp:g}° · {effect}", amount * (richness / 100)))
            stages.append((f"Staffing · {efficiency:.0%}", amount*richness/100*efficiency))
            if multiplier(details,resource_key)!=1:
                stages.append(("Specialization",amount*richness/100*efficiency*multiplier(details,resource_key)))
            if funding_ratio < 1:
                stages.append((f"Upkeep · {funding_ratio:.0%} funded",output))
            ledger.district(resource_key, ledger.supplier(key), amount, stages)

    production = {key: int(round(value)) for key, value in production.items()}

    # A project gets either its entire weekly bundle or none of it.
    stock = details.get("stockpiles") or {}
    from game.siege import maintenance
    wall=maintenance(details,stock,consumption,ledger)
    funding = {}
    for name, status, costs in building_effects.get("projects", []):
        missing = {}
        for key, amount in costs.items():
            gap = amount + consumption.get(key, 0) - stock.get(key, 0)
            if gap > 0:
                missing[key] = math.ceil(gap)
        funding[name] = missing
        if missing:
            continue
        for key, amount in costs.items():
            consumption[key] = consumption.get(key, 0) + amount
            if ledger is not None:
                label = "Upgrade" if status == "upgrading" else "Construction"
                ledger.add(key, f"{label} · {name}", -amount)

    # Reserve upkeep and construction inputs first. Never feed a workshop with
    # its own week's output or spend the same stock on two stages of a chain.
    workshops = []
    stock = details.get("stockpiles") or {}
    for source, product, raw, finished in RECIPES:
        rate = benefits.get(f"{raw}_to_{finished}_rate", 0)
        if not rate:
            continue
        limit = int(benefits.get(f"max_{raw}_input_per_tick", 0) * labor["ratio"] * multiplier(details,product))
        funded = operation.get(product, 1)
        full_limit = limit
        limit = int(limit * funded)
        surplus = max(0, int(stock.get(source, 0) - consumption.get(source, 0)))
        earmarked = details.get("industrial_reserve") or {}
        if (earmarked.get("house")==details.get("house")
                and stock.get(product,0)>=earmarked.get("needs",{}).get(product,0)):
            surplus = max(0,surplus-int(earmarked.get("goods",{}).get(source,0)))
        reserve = details.get("smith_reserve",{})
        if source=="Metal" and reserve.get("house")==details.get("house"):
            surplus = max(0,surplus-int(reserve.get("amount",0)))
            if "tool_target" in reserve:
                wanted = reserve["tool_target"]+consumption.get("Tools",0)-stock.get("Tools",0)
                surplus = min(surplus,max(0,math.ceil(wanted/rate)))
        used = min(limit, surplus)
        made = math.floor(used * rate)
        if not made:
            used = 0
        consumption[source] = consumption.get(source, 0) + used
        production[product] = production.get(product, 0) + made
        if ledger is not None:
            name = ledger.supplier(f"{raw}_to_{finished}_rate")
            ledger.add(source, f"{name} → {product}", -used)
            capacity = benefits[f"max_{raw}_input_per_tick"]
            ledger.district(product, name, math.floor(capacity * rate), [
                (f"Staffing · {efficiency:.0%}", math.floor(capacity*efficiency*rate)),
                ("Specialized capacity",math.floor(full_limit*rate)),
                (fallback.get(product, f"Upkeep · {funded:.0%} funded"),math.floor(limit*rate)),
                (f"{source} processed · {used} / {limit}", made),
            ])
        workshops.append(dict(source=source, product=product, used=used, made=made, limit=limit))

    seized = {}
    if details.get("siege"):
        seized = {key: n for key, n in production.items() if n > 0}
        for key, amount in seized.items():
            if ledger is not None:
                label = "Siege · fields cut off" if key == "Food" else "Siege"
                ledger.add(key, f"{label} · seized by {details['siege']['attacker']}", -amount)
            production[key] = 0
        # Starvation is counted in siege weeks, never in accumulated food debt.
        missing = max(0, consumption.get("Food", 0) - max(0, stock.get("Food", 0)))
        if missing:
            consumption["Food"] -= missing
            if ledger is not None:
                ledger.add("Food", "Unfilled rations", missing)
    local_net = {}
    all_resources = set(production.keys()) | set(consumption.keys())
    for resource in all_resources:
        local_net[resource] = production.get(resource, 0) - consumption.get(resource, 0)

    return {
        "production": production,
        "consumption": consumption,
        "heating":firewood, "operation":operation, "unmet_upkeep":unmet, "fallback":fallback,
        "wall":wall, "seized": seized, "labor": labor, "workshops": workshops, "funding":funding,
        "local_net_production": local_net,
        "trade": {},
        "total_net_production": local_net.copy(),
    }


def province_average_y(province, vertices, edges):
    vertex_ids = []
    for edge_id in province.get("edgeIds", []):
        edge = edges.get(edge_id)
        if not edge:
            continue
        vertex_ids.extend(edge.get("vertexIds", []))
    coords = [vertices.get(vid) for vid in set(vertex_ids) if vid in vertices]
    coords = [pt for pt in coords if isinstance(pt, dict) and "y" in pt]
    if not coords:
        return None
    return sum(pt.get("y", 0) for pt in coords) / len(coords)


def resolve_temp_brackets(temp_points, temperature):
    keys = sorted([float(k) for k in temp_points.keys()])
    if not keys:
        return None, None, 0
    if temperature <= keys[0]:
        return keys[0], keys[0], 0
    if temperature >= keys[-1]:
        return keys[-1], keys[-1], 0
    for idx in range(len(keys) - 1):
        if keys[idx] <= temperature <= keys[idx + 1]:
            low = keys[idx]
            high = keys[idx + 1]
            t = 0 if high == low else (temperature - low) / (high - low)
            return low, high, t
    return keys[-1], keys[-1], 0


def calculate_richness_mean(temperature, vegetation, rockiness, resource, rules):
    baseline = rules.get("base", {}).get(resource, 0)

    vegetation_mult = vegetation / 100
    rockiness_mult = rockiness / 100

    veg_effect = rules.get("vegetation", {}).get(resource, 0) * vegetation_mult
    rock_effect = rules.get("rockiness", {}).get(resource, 0) * rockiness_mult

    base_temp_mult = rules.get("standard_temperature_multipliers", {}).get(resource, 1)
    temp_mult = base_temp_mult
    if temperature < 50:
        cold_temp_mult = rules.get("cold_temperature_multipliers", {}).get(resource, 1)
        temp_mult = base_temp_mult + (cold_temp_mult - base_temp_mult) * abs(temperature - 50) / (50)
    else:
        hot_temp_mult = rules.get("hot_temperature_multipliers", {}).get(resource, 1)
        temp_mult = base_temp_mult + (hot_temp_mult - base_temp_mult) * abs(temperature - 50) / (50)
    
    return (baseline + veg_effect + rock_effect) * temp_mult


def generate_richness_for_province(details, rules, rng):
    if details.get("is_sea"):
        value = rng.gauss(50, 20)
        food_val = int(clamp(round(value, 0), 0, 100))
        food_val = max(10, food_val)
        return {"Food": food_val}

    temperature = details.get("base_temperature", 50)
    vegetation = details.get("vegetation", 50)
    rockiness = details.get("rockiness", 50)
    resources = rules.get("resources", [])
    stddev = rules.get("stddev", 5)
    richness = {}
    for resource in resources:
        if resource in ("Tools", "Metal"):
            continue
        mean = calculate_richness_mean(temperature, vegetation, rockiness, resource, rules)
        value = rng.gauss(mean, stddev)
        resource_val = int(clamp(round(value, 0), 0, 100))
        if resource == "Food":
            resource_val = max(10, resource_val)
        elif resource == "Mounts":
            resource_val = max(5, resource_val)
        richness[resource] = resource_val
    return richness
