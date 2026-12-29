"""Seasonal provision targets and settlement rationing."""
from collections import Counter
from math import ceil, cos, pi
from functools import lru_cache

from game.calendar import WEEK, weather
from game.economy import calculate_food_mounts_richness
from game.formations import roster
from game.storage import db


def forecast(turn=None, *, weeks=26):
    info = db.campaign.find_one({"_id":"info"}) or {}
    if turn is None:
        turn = info.get("turn",0) + WEEK
    # A short weather report followed by a seasonal estimate. The longer
    # horizon only knows the current season and elapsed weeks, not future rolls.
    seed = info.get("weather_seed",0)
    season, elapsed, _, _ = weather(turn,seed,info.get("season_offset",0))
    start = [weather(turn+i*WEEK,seed,info.get("season_offset",0))[3] for i in range(1,5)]
    index = ("Winter","Spring","Summer","Autumn").index(season)
    # Approximate each season by a 15-week curve through its typical extremes.
    expected = max(15,elapsed+1)
    result = start[:]
    for week in range(5,weeks+1):
        offset = elapsed-1+week
        phase = (index + offset/expected if offset<expected
                 else index+1+(offset-expected)/15)
        typical = 50-37*cos((phase-.5)*pi/2)
        weight = min(1,(week-4)/5)
        result.append(round(start[-1]*(1-weight)+typical*weight))
    return result


@lru_cache(maxsize=16384)
def farm_richness(base, temperature):
    return calculate_food_mounts_richness(dict(base_food_richness=base,temperature=temperature))["food"]


def food_target(place, buildings, flows, temperatures, extra=0):
    """Cover the worst cumulative shortfall plus two weeks of emergency rations."""
    demand = flows["consumption"].get("Food",0) + extra
    from game.specialization import multiplier
    base = multiplier(place,"Food") * buildings["benefits"].get("food_production",0) * flows["labor"]["ratio"]
    base *= flows.get("operation",{}).get("Food",1)
    balance = worst = 0
    for temp in temperatures:
        local = min(100,max(0,temp + place.get("base_temperature",50)-50))
        richness = farm_richness(place.get("base_food_richness",place.get("richness",{}).get("Food",0)),local)
        balance += demand - round(base * richness / 100)
        worst = max(worst,balance)
    return ceil(worst + 2*demand)


def shortage_deaths(population, weeks, missing, demand):
    rate = min(.03, .005 * max(0, weeks - 2))
    return min(population, ceil(population * rate * min(1, missing / max(1, demand))))


def freezing(place, missing, demand, population):
    """Only unmet household heating can freeze residents."""
    missing = min(demand, missing)
    previous = place.get("freezing_weeks", 0)
    weeks = previous + 1 if missing else 0
    deaths = shortage_deaths(population, weeks, missing, demand)
    updates = dict(freezing_weeks=weeks, heating_shortfall=missing, freezing_deaths=deaths)
    if deaths:
        updates["population"] = population - deaths
    name = place.get("name", place["id"])
    notice = None
    if weeks == 1:
        notice = ("alert", f"{name} lacks heating Wood. Freezing deaths begin in week 3 without relief.")
    elif weeks == 3:
        notice = ("alert", f"Freezing in {name}. {deaths} residents died this week.")
    elif previous and not weeks:
        notice = ("news", f"{name} no longer lacks heating Wood.")
    return updates, notice


def ration(place, missing, demand):
    """Unserved meals expire. Sustained shortages cost lives and unassigned troops."""
    previous = place.get("hunger_weeks",0)
    weeks = previous+1 if missing else 0
    updates = dict(hunger_weeks=weeks, food_shortfall=missing, starvation_deaths=0)
    notice = None
    name = place.get("name",place["id"])
    if weeks == 1:
        notice = ("alert",f"{name} ran out of food")
    elif previous and not weeks:
        notice = ("news",f"{name} has enough food again.")
    if weeks >= 3:
        population = place.get("population",0)
        deaths = shortage_deaths(population, weeks, missing, demand)
        updates.update(population=population-deaths, starvation_deaths=deaths)
        if weeks == 3:
            notice = ("alert",f"Starvation in {name}. {deaths} residents died this week.")
        if weeks % 4 == 0:
            _, free = roster(place,place.get("house"))
            if free:
                unit = max(free,key=free.get)
                updates["units"] = dict(Counter(place["units"])-Counter({unit:1}))
                notice = ("alert",f"Starvation in {name}. One garrison unit deserted and {deaths} residents died this week.")
    return updates, notice
