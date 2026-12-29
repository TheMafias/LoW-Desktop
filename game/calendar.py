"""Campaign time is elapsed days, independent of the operating system clock."""
from datetime import date, timedelta
from bisect import bisect_right
from functools import lru_cache
import math
import random

WEEK = 7
EPOCH = date(1000, 1, 1)
SEASONS = ("Winter", "Spring", "Summer", "Autumn")
# Target milliseconds per week, including the time spent resolving it.
SPEEDS = (4000, 2000, 1000, 500, 250)


def date_for(turn):
    return EPOCH + timedelta(days=turn)


@lru_cache(maxsize=32)
def _calendar(seed):
    # Dedicated generator keeps weather independent of AI decisions and save reloads.
    return [0], random.Random(seed)


def weather(turn, seed=None, offset=0):
    if seed is None:
        from game.storage import db
        info = db.campaign.find_one({"_id":"info"}) if db.connection is not None else None
        offset = (info or {}).get("season_offset",0)
        seed = (info or {}).get("weather_seed",0)
    starts, rng = _calendar(seed)
    week = max(0,turn//WEEK)
    while starts[-1] <= week:
        starts.append(starts[-1] + rng.randint(9,21))
    i = bisect_right(starts,week)-1
    length = starts[i+1]-starts[i]
    elapsed = week-starts[i]
    # Rounded crests in winter and summer. The shoulder seasons connect them.
    phase = elapsed/(length-1)
    rise = (1-math.cos(math.pi*phase))/2
    crest = math.sin(math.pi*phase)**2
    i += offset
    if i%2 == 0:
        extreme = 35 - (20+15*(length-9)/12)*crest
        temp = extreme if i%4 == 0 else 100-extreme
    else:
        temp = 35+30*rise if i%4 == 1 else 65-30*rise
    return SEASONS[i%4], elapsed+1, length, round(temp)


def season(day):
    return weather((day-EPOCH).days)[0]


def year_week(day):
    # Count weekly ticks since the year's first playable date.
    first = (date(day.year,1,1)-EPOCH).days
    return 1+((day-EPOCH).days-first)//WEEK


def day_label(turn, seed=None):
    day = date_for(turn)
    return f"{weather(turn,seed)[0]} · Week {year_week(day)} · {day.year}"


def clock_state(turn):
    day = date_for(turn)
    name, week, length, temp = weather(turn)
    week = year_week(day)
    return dict(turn=turn, date=f"Week {week} · {day.year}", year=day.year,week=week,iso=day.isoformat(),
                season=name, temperature=temp, duration=length)


def family_date(m):
    year = m//12
    if year < EPOCH.year:
        return str(year)
    day = date(year, m%12+1, 1)
    return f"{season(day)} {year}"


def schedule(turn):
    """One weekly simulation step, including any calendar boundaries crossed."""
    day = date_for(turn)
    previous = date_for(turn - WEEK)
    steps = ["replies", "season", "resource", "building", "military", "movement", "command", "trade"]
    if day.month != previous.month:
        steps.extend(["dynasty", "population", "prosperity", "migration"])
    steps.append("tax")
    if day.year != previous.year:
        steps.append("report")
    steps.extend(["intrigue", "council", "reinforce"])
    return steps
