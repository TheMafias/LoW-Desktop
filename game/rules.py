import json
from functools import lru_cache
import os
import re
DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "json-data")
SCHEMA_PATH = os.path.join(DATA, "schemas", "province_details.json")
TERRAIN_RULES_PATH = os.path.join(DATA, "terrain_rules.json")
RICHNESS_RULES_PATH = os.path.join(DATA, "richness_rules.json")
FOOD_MOUNTS_RULES_PATH = os.path.join(DATA, "food_mounts_rules.json")
BUILDINGS_PATH = os.path.join(DATA, "buildings.json")
POPULATION_RULES_PATH = os.path.join(DATA, "population_rules.json")
MIGRATION_RULES_PATH = os.path.join(DATA, "migration_rules.json")
TRADE_RULES_PATH = os.path.join(DATA, "trade_rules.json")
TRADE_PRICES_PATH = os.path.join(DATA, "trade_prices.json")


def slugify(text):
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(text).strip().lower())
    return cleaned.strip("-") or "house"


def load_schema_defaults():
    from copy import deepcopy
    from game.storage import tick_cache
    cache = tick_cache("province defaults")
    if SCHEMA_PATH not in cache:
        cache[SCHEMA_PATH] = _schema_defaults()
    return deepcopy(cache[SCHEMA_PATH])


def _schema_defaults():
    if not os.path.exists(SCHEMA_PATH):
        return {}
    try:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data.get("default", {}) if isinstance(data, dict) else {}


def get_int(value, fallback=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return fallback


@lru_cache(maxsize=1)
def load_terrain_rules():
    if not os.path.exists(TERRAIN_RULES_PATH):
        return []
    try:
        with open(TERRAIN_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    rules = data.get("rules", [])
    return rules if isinstance(rules, list) else []


@lru_cache(maxsize=1)
def load_richness_rules():
    if not os.path.exists(RICHNESS_RULES_PATH):
        return {}
    try:
        with open(RICHNESS_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_food_mounts_rules():
    if not os.path.exists(FOOD_MOUNTS_RULES_PATH):
        return {}
    try:
        with open(FOOD_MOUNTS_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_buildings():
    if not os.path.exists(BUILDINGS_PATH):
        return []
    try:
        with open(BUILDINGS_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    buildings = data.get("buildings", [])
    return buildings if isinstance(buildings, list) else []


@lru_cache(maxsize=1)
def load_population_rules():
    if not os.path.exists(POPULATION_RULES_PATH):
        return {}
    try:
        with open(POPULATION_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_migration_rules():
    if not os.path.exists(MIGRATION_RULES_PATH):
        return {}
    try:
        with open(MIGRATION_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_trade_rules():
    if not os.path.exists(TRADE_RULES_PATH):
        return {}
    try:
        with open(TRADE_RULES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_trade_prices():
    if not os.path.exists(TRADE_PRICES_PATH):
        return {}
    try:
        with open(TRADE_PRICES_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def clamp(value, min_val, max_val):
    return max(min_val, min(max_val, value))


def default_province_details(province_id, province_name):
    defaults = load_schema_defaults()
    defaults = defaults if isinstance(defaults, dict) else {}
    defaults["id"] = province_id
    defaults["name"] = province_name
    return defaults
