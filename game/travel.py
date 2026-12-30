"""One movement point per week at normal speed. Pay for the province entered."""
COST = {"Plains": 5, "Grassland": 5, "Forest": 6, "Hills": 7, "Mountains": 9, "Sea": 1}


def has_road(place):
    states = place.get("buildings_state")
    if states:
        return any(b.get("name")=="Dirt road" and b.get("status","finished")=="finished" for b in states)
    return "Dirt road" in (place.get("buildings") or ())


def cost(place):
    # Older maps without terrain keep their original travel time.
    base = COST.get(place.get("terrain") or place.get("biome"), 1)
    return base - 1 if base > 1 and has_road(place) else base


def points(path, places, step=0, *, costs=None):
    if costs is not None:
        # RoadNetwork costs belong to this planning pass. Missing provinces
        # on legacy paths have the same one-week fallback as cost({}).
        return sum(costs.get(pid, 1) for pid in path[step+1:])
    return sum(cost(places.get(pid, {})) for pid in path[step+1:])


def eta(trip, places, *, costs=None):
    step = trip.get("step", 0)
    if trip.get("ships"):
        return len(trip["path"]) - 1 - step
    return max(0, points(trip["path"], places, step, costs=costs) - trip.get("elapsed", 0))


def advance(trip, path, places):
    """Return elapsed weeks on the next leg, or zero if crossing this week."""
    old = trip["path"][trip["step"]+1:trip["step"]+2]
    elapsed = trip.get("elapsed", 0) if old == path[1:2] else 0
    return 0 if elapsed + 1 >= cost(places[path[1]]) else elapsed + 1


def position(trip, places):
    if trip.get("ships"):
        return .5
    target = trip["path"][trip["step"]+1]
    return min(1, (trip.get("elapsed", 0) + .5) / cost(places.get(target, {})))

