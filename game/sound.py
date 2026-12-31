"""The Shattered Sound. Each letter marks an estate, dots mark water."""
from collections import defaultdict
import colorsys
import math
import random

from game.player import PLAYER_ID
from game.rules import load_richness_rules
from game.scenarios import apply_climate, settlement_climates, SEATS, TOWNS, terrain_for, tessellate, start_town
from game.waters import RULES

CHART = """...AA...BB.....CC
.AAAA..BBBB...CCCC
.AAA.AABB.BB.CCC.C
..A...B..B...C..C
..D.............F..II
.DDD...RRR.....FF..II
DD.DD..R.R.EE.FFFF..I
.DD.DEEEEEEE.FF.FF..I
..D...EE.E....F.....I
..G......H.........III
.GGG....HHHH..JJ....II
GG.GG..HH.H...JJJ
.GG....HHHH..JJ.JJ
.GG...........JJJ""".splitlines()

# The first two sites in each district form the warden's personal lands.
REGIONS = {
    "A": ("Pinewatch",151,(1,3),(1,4),"Arden Hawthorn Moss Elmsley Thorn Lark Oak Hart Fir Vale Birch"),
    "B": ("Frostspine",219,(1,9),(1,8),"Vey Crane Snow Rook Sable Wolf Hail Rime Frost Skarn Harth"),
    "C": ("The Iron Horn",275,(1,15),(1,16),"Ash Flintlock Wren Crow Yew Pike Slade Stout Graft Raven Slate"),
    "D": ("The Reedlands",28,(5,2),(5,1),"Fen Briar Hazel Beck Ford Brook Otter Eel Marsh Willow Hume"),
    "E": ("Copper Narrows",355,(7,8),(7,9),"Dusk Rose Stag Linden Swift Badger Bell Toll Wyre Fallow Brant"),
    "F": ("The Violet Coast",312,(6,16),(6,15),"Iris Finch Plum Fox Lynx Wine Amble Bywater Clove Rosewood Vane"),
    "G": ("Amber Downs",82,(10,2),(10,1),"Barrow Mill Sheaf Seed Kestrel Flint Hay Rye Moor Dunn Wheat"),
    "H": ("The Orchard",119,(10,9),(10,10),"Pear Apple Lyle Cider Rosethorn Bower Mead Hill Wold Cherry Grove"),
    "I": ("The Outer Keys",183,(9,20),(9,19),"Gale Gull Drake Shell Marlin Salt Shoal Tern Pearl Muir Keel"),
    "J": ("Stormhaven",242,(11,15),(11,14),"Storm Herring Tide Breaker Mackerel Skye Orme Scallop Seal Shark Reef"),
}
# Regional tendencies, with independent rolls even inside a single estate.
FAVORED = {
    "A": "woods", "B": "rock", "C": "rock", "D": "woods",
    "E": "rock", "F": "open", "G": "open", "H": "woods",
    "I": "rock", "J": "woods", "R": "open",
}


def regional_terrain(letter, rng):
    kinds = ("woods", "rock", "open")
    return rng.choices(kinds, weights=[66 if kind == FAVORED[letter] else 17 for kind in kinds])[0]


CROWN = [(5,8),(5,7),(5,9),(6,7),(6,9)]
ESTATES = {"rowan": CROWN}
HOUSES = {"rowan":dict(name="Rowan",seat="Redhaven",region="Royal lands",rank="King",
    color="#eeb733",overlord_id=None,places=TOWNS["Rowan"]+[
        "Highcourt","Old Mint","Brightwater","Crownwatch","Eastgate","Kingsgarden","Royal Quay","Sunspire Hill"])}
for letter,(region,hue,first,second,names) in REGIONS.items():
    sites = [(r,c) for r,line in enumerate(CHART) for c,k in enumerate(line)
             if k==letter and (r,c) not in (first,second)]
    families = names.split()
    for i,(name,locations) in enumerate(zip(families,[[first,second]]+[[s] for s in sites],strict=True)):
        key = name.lower()
        ESTATES[key] = locations
        rgb = colorsys.hls_to_rgb((hue+(i*7%19-9))/360,.32 if not i else .43+.047*(i*3%8),.53)
        places = TOWNS.get(name,[name+("wick","haven","ford","ton","cross")[i%5],
                                 name+(" Bridge"," Lea"," Hall"," Field"," Vale")[i%5]])
        places = places+[name+(" Moor"," Ridge"," Glen"," Hill"," Hollow")[i%5]]
        if not i:
            places += [name+s for s in (" Gate"," Downs"," Watch"," Keep")]
        HOUSES[key] = dict(name=name,seat=SEATS.get(name,places[0]),places=places,
            color="#"+"".join(f"{round(x*255):02x}" for x in rgb),region=region,
            rank="Minor lord" if i else "Warden",overlord_id=families[0].lower() if i else "rowan")


def geography(seed=0):
    rng = random.Random(923)
    terrain_rng = random.Random(f"sound-terrain:{seed}")
    sites, owners, terrain = {}, defaultdict(list), {}
    rules = load_richness_rules()
    width,height = 24,16
    def center(r,c):
        return (100*(c+1.5)+22*math.sin(r*1.26+c*.55)+rng.uniform(-11,11),
                100*(r+1.5)+19*math.sin(c*1.17-r*.6)+rng.uniform(-10,10))
    for key,estates in ESTATES.items():
        for j,(r,c) in enumerate(estates):
            x,y = center(r,c)
            count = 4 if j==0 and len(estates)==2 else 3
            phase = rng.random()*math.tau
            # Preserve the original map RNG sequence and province IDs.
            order = list(range(count))
            rng.shuffle(order)
            kinds = [regional_terrain(CHART[r][c], terrain_rng) for _ in order]
            for k,index in enumerate(order):
                angle = phase+k*math.tau/count
                pid = f"p{len(sites)+1}"
                owners[key].append(pid)
                sites[pid] = x+29*math.cos(angle), y+29*math.sin(angle)
                terrain[pid] = terrain_for(100*len(sites)+round(85*r/13),
                    kinds[index],rules)
    for r in range(-1,height-1):
        for c in range(-1,width-1):
            if 0<=r<len(CHART) and 0<=c<len(CHART[r]) and CHART[r][c]!=".":
                continue
            sites[f"sea-{r+1}-{c+1}"] = center(r,c)
    vertices,edges,borders = tessellate(sites,sites,rng,(0,0,width*100,height*100),0)
    # Bend the whole chart together to break up parallel shores. Two smooth
    # shears preserve connectivity, including narrow channels and road passes.
    def contour(x,y):
        x += math.sin(math.pi*x)*(.025*math.sin(15*y+4*x)+.008*math.cos(27*y-7*x))
        y += math.sin(math.pi*y)*(.035*math.sin(15*x-3*y)+.012*math.sin(29*x+6*y))
        return dict(x=round(x,7),y=round(y,7))
    for vertex in vertices:
        vertex.update(contour(vertex["x"],vertex["y"]))
    # Coast, bays and inland channels use the same vertices as the land graph.
    sides = defaultdict(list)
    for pid,ids in borders.items():
        for eid in ids:
            sides[eid].append(pid)
    from game.landforms import shape_borders
    homes = {pid:key for key,ids in owners.items() for pid in ids}
    regions = {pid:CHART[ESTATES[key][0][0]][ESTATES[key][0][1]] for pid,key in homes.items()}
    blocked = shape_borders(vertices, edges, sides, homes, regions,
                            {r for r,kind in FAVORED.items() if kind=="rock"})
    nodes,ports = {},{}
    points = {v["id"]:dict(x=v["x"],y=v["y"]) for v in vertices}
    paths = {e["id"]:e["vertexIds"] for e in edges}
    for sid,(x,y) in sites.items():
        if sid in terrain:
            continue
        polygon,neighbors = [],set()
        for i,eid in enumerate(borders[sid]):
            path = paths[eid]
            if path[0] not in paths[borders[sid][i-1]]:
                path = path[::-1]
            polygon.extend(points[v] for v in path[:-1])
            neighbors.update(p for p in sides[eid] if p!=sid and p not in terrain)
        nodes[sid] = dict(id=sid,polygon=polygon,point=contour(x/(width*100),y/(height*100)),
            neighbors=sorted(neighbors),richness=rng.randint(0,100),food=RULES["reserve"],
            catch=0,homes=[],home=None)
    # Landlocked lakes are scenic. No shipping route can cross a watershed.
    pending = ["sea-0-0"]
    ocean = set()
    while pending:
        sid = pending.pop()
        if sid not in ocean:
            ocean.add(sid)
            pending.extend(nodes[sid]["neighbors"])
    links=[]
    for pid in terrain:
        choices = [s for e in borders[pid] for s in sides[e] if s in ocean]
        if choices:
            links.extend((pid,s) for s in choices)
            sid = min(choices,key=lambda s: math.dist(sites[s],sites[pid]))
            ports[pid] = sid
            nodes[sid]["homes"].append(pid)
    names = {pid:name for key,h in HOUSES.items() for pid,name in zip(owners[key],h["places"],strict=True)}
    for i,node in enumerate(nodes.values(),1):
        node["name"] = f"Open Sound {i}"
        if node["homes"]:
            node["home"] = node["homes"][0]
            node["name"] = names[node["home"]]+" Roads"
    land_edges = [e for e in edges if any(p in terrain for p in sides[e["id"]])]
    used = {v for e in land_edges for v in e["vertexIds"]}
    world = dict(name="map",blocked_edges=blocked,vertices=[v for v in vertices if v["id"] in used],
        edges=[dict(e,shore=len(sides[e["id"]])==2 and any(p in nodes for p in sides[e["id"]])) for e in land_edges],
        provinces=[dict(id=p,name=names[p],edgeIds=borders[p],biome=t["terrain"]) for p,t in terrain.items()])
    # A pass is a settlement whose removal cuts an otherwise reachable land route.
    from game.world import build_province_adjacency
    graph = build_province_adjacency(world)
    for province in world["provinces"]:
        pid = province["id"]
        neighbors = graph[pid]
        if len(neighbors)<2:
            continue
        seen,pending = {pid},[min(neighbors)]
        while pending and not neighbors.issubset(seen):
            here = pending.pop()
            if here not in seen:
                seen.add(here)
                pending.extend(graph[here]-seen)
        province["pass"] = not neighbors.issubset(seen)
    maritime = dict(_id="ocean",chart_version=2,nodes={s:n for s,n in nodes.items() if s in ocean},
                    ports=ports,boats=[],fleets=[])
    from game.waters import prepare_chart
    prepare_chart(maritime,links)
    for pid,base in settlement_climates(world).items():
        terrain[pid].update(apply_climate(base,35))
    return world,maritime,owners,terrain


def seed_sound(store,selected,supplies,generate=geography,roster=HOUSES):
    world,sea,owners,terrain = generate(store.campaign.find_one({"_id":"info"})["weather_seed"])
    store.campaign.update_one({"_id":"info"},{"layout":"great_marches"})
    store.map_data.insert_one(world)
    store.maritime.insert_one(sea)
    rng = random.Random(432)
    for key,h in roster.items():
        ids = owners[key]
        seat = ids[h["places"].index(h["seat"])]
        store.houses.insert_one(dict(id=key,name=h["name"],color=h["color"],description=h["region"],
            rank=h["rank"],region=h["region"],owner_id=PLAYER_ID if key==selected else None,
            treasury=500,capital_province_id=seat,royal=key=="rowan",large_realm=True,
            overlord_id=h["overlord_id"],allegiance=100 if key=="rowan" else rng.randint(45,82)))
        harbor = None
        if h["rank"] in ("King", "Warden"):
            harbor = next((p for p in ids if p in sea["ports"]), None)
        for pid,name in zip(ids,h["places"],strict=True):
            start_town(store,pid,name,h,terrain[pid],supplies if key==selected else "standard",pid==harbor)
