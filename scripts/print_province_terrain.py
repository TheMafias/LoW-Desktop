import os
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from game.storage import db
from game.campaigns import Campaigns


def load_schema_defaults(schema_path):
    try:
        with open(schema_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            defaults = data.get("default", {})
            return defaults if isinstance(defaults, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def load_food_mounts_rules(rules_path):
    try:
        with open(rules_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_temp_brackets(temp_points, temperature):
    if not isinstance(temp_points, dict) or not temp_points:
        return None, None, 0
    try:
        temp_val = float(temperature)
    except (TypeError, ValueError):
        temp_val = 50.0
    keys = []
    for key in temp_points.keys():
        try:
            keys.append(float(key))
        except (TypeError, ValueError):
            continue
    if not keys:
        return None, None, 0
    keys.sort()
    if temp_val <= keys[0]:
        return keys[0], keys[0], 0
    if temp_val >= keys[-1]:
        return keys[-1], keys[-1], 0
    for idx in range(len(keys) - 1):
        low = keys[idx]
        high = keys[idx + 1]
        if low <= temp_val <= high:
            t = 0 if high == low else (temp_val - low) / (high - low)
            return low, high, t
    return keys[0], keys[-1], 0


def temperature_multiplier(rules, temperature, resource_key):
    points = rules.get("temperature_points", {})
    low_temp, high_temp, t = resolve_temp_brackets(points, temperature)
    if low_temp is None:
        return 1
    low_key = str(int(low_temp) if float(low_temp).is_integer() else low_temp)
    high_key = str(int(high_temp) if float(high_temp).is_integer() else high_temp)
    low_val = points.get(low_key, {}).get(resource_key, 1)
    high_val = points.get(high_key, {}).get(resource_key, 1)
    return low_val + (high_val - low_val) * t


def calculate_food_mounts_richness(details, rules, defaults):
    temperature = details.get("temperature", details.get("base_temperature", defaults.get("base_temperature", 50)))
    base_food = details.get("base_food_richness", details.get("richness", {}).get("Food", 0))
    base_mounts = details.get("base_mounts_richness", details.get("richness", {}).get("Mounts", 0))
    food_mult = temperature_multiplier(rules, temperature, "Food")
    mounts_mult = temperature_multiplier(rules, temperature, "Mounts")
    food = max(0, min(100, round(base_food * food_mult, 2)))
    mounts = max(0, min(100, round(base_mounts * mounts_mult, 2)))
    return food, mounts


def resolve_defaults():
    root = Path(__file__).resolve().parents[1]
    schema_path = root / "json-data" / "schemas" / "province_details.json"
    return load_schema_defaults(schema_path)


def collect_rows(db, defaults, food_mounts_rules):
    map_doc = db.map_data.find_one({"name": "map"}) or {}
    map_provinces = [p for p in map_doc.get("provinces", []) if isinstance(p, dict)]
    details_docs = {
        doc.get("id"): doc
        for doc in db.province_details.find({}, {"_id": 0})
        if doc.get("id")
    }

    rows = []

    if map_provinces:
        for province in map_provinces:
            pid = province.get("id")
            if not pid:
                continue
            details = defaults.copy()
            details.update(details_docs.get(pid, {}))
            name = (province.get("name") or details.get("name") or pid).strip() or pid
            temperature = details.get("temperature", details.get("base_temperature", defaults.get("base_temperature", 50)))
            vegetation = details.get("vegetation", defaults.get("vegetation", 50))
            rockiness = details.get("rockiness", defaults.get("rockiness", 50))
            base_food = details.get("base_food_richness", defaults.get("base_food_richness", 0))
            base_mounts = details.get("base_mounts_richness", defaults.get("base_mounts_richness", 0))
            calc_food, calc_mounts = calculate_food_mounts_richness(details, food_mounts_rules, defaults)
            richness = details.get("richness", {})
            if not isinstance(richness, dict):
                richness = {}
            richness = {key: value for key, value in richness.items() if key not in ("Tools", "Metal")}
            richness_json = json.dumps(richness, sort_keys=True)
            rows.append(
                (
                    name,
                    pid,
                    temperature,
                    vegetation,
                    rockiness,
                    base_food,
                    base_mounts,
                    calc_food,
                    calc_mounts,
                    richness_json,
                )
            )
    else:
        for pid, details in details_docs.items():
            name = (details.get("name") or pid).strip() or pid
            temperature = details.get("temperature", details.get("base_temperature", defaults.get("base_temperature", 50)))
            vegetation = details.get("vegetation", defaults.get("vegetation", 50))
            rockiness = details.get("rockiness", defaults.get("rockiness", 50))
            base_food = details.get("base_food_richness", defaults.get("base_food_richness", 0))
            base_mounts = details.get("base_mounts_richness", defaults.get("base_mounts_richness", 0))
            calc_food, calc_mounts = calculate_food_mounts_richness(details, food_mounts_rules, defaults)
            richness = details.get("richness", {})
            if not isinstance(richness, dict):
                richness = {}
            richness = {key: value for key, value in richness.items() if key not in ("Tools", "Metal")}
            richness_json = json.dumps(richness, sort_keys=True)
            rows.append(
                (
                    name,
                    pid,
                    temperature,
                    vegetation,
                    rockiness,
                    base_food,
                    base_mounts,
                    calc_food,
                    calc_mounts,
                    richness_json,
                )
            )

    rows.sort(key=lambda item: (item[0].lower(), item[1]))
    return rows


def main():
    root = Path(__file__).resolve().parents[1]
    games = Campaigns(Path(os.environ["LOCALAPPDATA"]) / "LoW")
    if not games.options.get("last"):
        raise SystemExit("Create or load a campaign first.")
    path = games.path(games.options["last"])
    if not path.is_file():
        raise SystemExit("Start Lords of War once before running the report.")
    db.open(path)
    defaults = resolve_defaults()
    food_mounts_rules = load_food_mounts_rules(root / "json-data" / "food_mounts_rules.json")
    rows = collect_rows(db, defaults, food_mounts_rules)

    db.close()
    print(
        "name\tid\ttemperature\tvegetation\trockiness\t"
        "base_food_richness\tbase_mounts_richness\t"
        "calculated_food_richness\tcalculated_mounts_richness\t"
        "richness"
    )
    for row in rows:
        (
            name,
            pid,
            temperature,
            vegetation,
            rockiness,
            base_food,
            base_mounts,
            calc_food,
            calc_mounts,
            richness_json,
        ) = row
        print(
            f"{name}\t{pid}\t{temperature}\t{vegetation}\t{rockiness}\t"
            f"{base_food}\t{base_mounts}\t{calc_food}\t{calc_mounts}\t"
            f"{richness_json}"
        )


if __name__ == "__main__":
    main()
