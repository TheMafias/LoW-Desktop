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

def army_path(column,visible,scouts):
    path=column.get("route",[])[column.get("route_step",0):]
    if column["owner_house"] in scouts:
        return path
    return path[:2] if len(path)>1 and path[1] in visible else path[:1]


class Intelligence:
    """One planning snapshot. Never write an estimate back to a province."""
    def __init__(self,places,graph,moving,coast=None,wars=None):
        from game.storage import db
        self.places=places
        self.graph=graph
        self.coast=coast or {}
        self.wars=list(db.war_sides.snapshot() if wars is None else wars)
        self.moving=list(moving)
        self.banners=[dict(pid=pid,owner=f["owner_house"]) for pid,p in places.items()
                      for f in p.get("formations",[]) if f.get("force") and f.get("owner_house")]
        self.banners.extend(dict(pid=m["current_province_id"],owner=m["owner_house"])
                            for m in self.moving if m.get("owner_house") and m.get("current_province_id") is not None
                            and not m.get("loose"))
        self.cache={}

    @classmethod
    def current(cls,graph):
        from game.storage import db
        return cls({p["id"]:p for p in db.province_details.snapshot()},graph,
                   db.unit_movements.find({"status":"moving"}))

    def view(self,owner):
        if owner not in self.cache:
            self.cache[owner]=sight({owner},self.places,self.graph,self.coast,self.banners,self.wars)
        return self.cache[owner]

    def sees(self,owner,m):
        return m.get("owner_house")==owner or m.get("current_province_id") in self.view(owner)[0]

    def orders(self,owner):
        # Own commands, shared scouts and the same incoming alerts shown in Military.
        visible,scouts=self.view(owner)
        for m in self.moving:
            if not self.sees(owner,m):
                continue
            if m["owner_house"] in scouts or (m.get("attack") and m.get("target_house")==owner):
                yield m
            else:
                path=army_path(m,visible,scouts)
                if len(path)>1:
                    yield dict(m,destination_province_id=path[1],origin_province_id=path[0],
                               route=path,route_step=0)

    def town(self,owner,town):
        if not town or town["id"] in self.view(owner)[0]:
            return town
        # Use a planning baseline for unknown garrisons. Never interpret fog as zero.
        estimate=next(chart([town],set()))
        estimate.update(units={"militia":100},fleet={},garrison_short={})
        if estimate.get("siege"):
            estimate["siege"]={"fogged":True}
        return estimate

    def cargo(self,owner,trips):
        visible=self.view(owner)[0]
        for trip in trips:
            if visible_cargo(trip,{owner},visible):
                yield trip

    def traffic(self,owner,trips):
        from collections import Counter
        visible,scouts=self.view(owner)
        counts=Counter()
        for t in self.cargo(owner,trips):
            step=t["step"]+1
            own=t.get("sender",t.get("owner"))==owner
            counts.update(t["path"][step:] if own else t["path"][step:step+1])
        for m in self.moving:
            if self.sees(owner,m):
                counts.update(army_path(m,visible,scouts)[1:])
        return counts


