"""Two Mass uses a fixed atlas. Only yields and regional weather vary by save."""
from collections import defaultdict
import json
import math
from pathlib import Path
import random

from game.rules import load_richness_rules
from game.scenarios import apply_climate, settlement_climates, terrain_for
from game.sound import HOUSES as FAMILIES
from game.waters import RULES
from game.world import build_province_adjacency


def atlas():
    return json.loads((Path(__file__).resolve().parents[1]/"json-data"/"two-mass.json").read_text())


HOUSES = {key:dict(FAMILIES[key],region=region,color=color)
          for key,(region,color) in atlas()["roster"].items()}


def point(x,y):
    # Apply the same gentle bends to settlements, shared borders and sea zones.
    # A taper keeps the outside of the ocean flush with the map rectangle.
    x += math.sin(math.pi*x/800)*(1.8*math.sin(y*.198)+.6*math.cos(y*.49))
    y += math.sin(math.pi*y/450)*(1.6*math.sin(x*.216)+.5*math.cos(x*.51))
    return dict(x=round(x/800,7),y=round(y/450,7))


def shore_links():
    data=atlas()
    count=len(data["owners"])
    for a,b in data["sides"]:
        if a<count<=b:
            yield f"p{a+1}",f"sea-{b-count}"


def geography(seed=0):
    data = atlas()
    rng = random.Random(seed)
    rules = load_richness_rules()
    owners = defaultdict(list)
    terrain, provinces = {}, []
    for i,key in enumerate(data["owners"]):
        pid = f"p{i+1}"
        name = HOUSES[key]["places"][len(owners[key])]
        owners[key].append(pid)
        biome = data["biomes"][i]
        kind = {"Forest":"woods","Hills":"rock","Mountains":"rock"}.get(biome,"open")
        # Preserve the map biome while rolling within its vegetation/rock band.
        while True:
            t = terrain_for(100*rng.randrange(1000000)+i%100,kind,rules)
            if t["terrain"] == biome:
                break
        terrain[pid] = t
        provinces.append(dict(id=pid,name=name,biome=biome,
                              edgeIds=[f"e{j}" for j in data["borders"][i]]))

    vertices, edges = {}, []
    for i,line in enumerate(data["paths"]):
        ids = []
        for x,y in line:
            if (x,y) not in vertices:
                vertices[x,y] = dict(id=f"v{len(vertices)}",**point(x,y))
            ids.append(vertices[x,y]["id"])
        edge = dict(id=f"e{i}",vertexIds=ids,shore=data["sides"][i][1]>=len(provinces))
        if str(i) in data["features"]:
            edge.update(feature=data["features"][str(i)],blocked=False)
        edges.append(edge)

    # Land routes across rivers/ridges need a crossing. Preserve every
    # connected component by reopening the widest necessary links first.
    parent = list(range(len(provinces)))
    def root(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    for i in sorted(range(len(edges)),key=lambda j:("feature" in edges[j],-len(data["paths"][j]))):
        edge = edges[i]
        if edge["shore"]:
            continue
        a,b = map(root,data["sides"][i])
        if a!=b:
            parent[a]=b
        elif "feature" in edge:
            edge["blocked"] = len(data["paths"][i])<10 or i%4!=0
    world = dict(name="map",vertices=list(vertices.values()),edges=edges,provinces=provinces,
                 aspect=1600/900,islets=[[point(*p) for p in line] for line in data["islets"]],
                 blocked_edges=[e["id"] for e in edges if e.get("blocked")])
    graph = build_province_adjacency(world)
    for p in provinces:
        neighbors = graph[p["id"]]
        seen = {p["id"]}
        pending = sorted(neighbors)[:1]
        while pending and not neighbors.issubset(seen):
            here = pending.pop()
            if here not in seen:
                seen.add(here)
                pending.extend(graph[here]-seen)
        p["pass"] = not neighbors.issubset(seen)
    # Determine latitude before the cosmetic coastline bends.
    climate_map = dict(world, vertices=[dict(id=v["id"], y=round(y/450,7))
                                       for (_,y),v in vertices.items()])
    for pid,base in settlement_climates(climate_map).items():
        terrain[pid].update(apply_climate(base,35))

    nodes,ports = {},{}
    for i,(x,y,links,poly) in enumerate(data["ocean"]):
        sid = f"sea-{i}"
        nodes[sid] = dict(id=sid,name=f"Open Sea {i+1}",point=point(x+.5,y+.5),
            neighbors=[f"sea-{j}" for j in links],polygon=[point(*v) for v in poly],
            richness=rng.randint(0,100),food=RULES["reserve"],catch=0,homes=[],home=None)
    for k,j in data["ports"].items():
        p = provinces[int(k)]
        sid = ports[p["id"]] = f"sea-{j}"
        node = nodes[sid]
        node["homes"].append(p["id"])
        if not node["home"]:
            node.update(home=p["id"],name=p["name"]+" Bay")
    from game.waters import prepare_chart
    maritime=dict(_id="ocean",chart_version=2,nodes=nodes,ports=ports,boats=[],fleets=[])
    prepare_chart(maritime,shore_links())
    return world,maritime,owners,terrain
