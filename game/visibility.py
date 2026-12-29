"""Map intelligence for one or more controlled houses. No persistent exploration."""
def sight(names, places, graph, coast, armies, wars):
    scouts = set(names)
    for war in wars:
        for side in war["sides"]:
            if names.intersection(side):
                scouts.update(side)
    sources = {pid for pid,p in places.items() if p.get("house") in names}
    sources.update(a["pid"] for a in armies if not a.get("loose") and a["owner"] in scouts)
    visible = sources.copy()
    for pid in sources:
        visible.update(graph.get(pid, ()))
        if pid in coast:
            visible.add(coast[pid])
    return visible, scouts


def visible_cargo(trip, names, visible):
    owner = trip.get("sender", trip.get("owner"))
    return owner in names or trip["path"][trip["step"]] in visible


def chart(provinces, visible):
    hidden = {"units","units_state","formations","foreign_units","fleet","shipbuilding",
              "recruit_towns","garrison","marches","forces","soldiers","present","force_side"}
    for p in provinces:
        if p["id"] in visible:
            yield p
        else:
            public = {k:v for k,v in p.items() if k not in hidden}
            if public.get("siege"):
                public["siege"] = True
            yield dict(public, fogged=True, force_side="empty")

