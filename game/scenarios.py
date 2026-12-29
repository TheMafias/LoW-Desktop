"""Starting houses and shared borders for the Three Marches."""
import colorsys
import math
import random
from game.player import PLAYER_ID
from game.rules import default_province_details, load_richness_rules
from game.economy import calculate_richness_mean

SCENARIOS = {"two_mass":"Two Mass", "sound":"The Shattered Sound", "marches": "The Three Marches", "blank": "Blank world", "legacy": "Original world"}
SUPPLIES = {"lean":150, "standard":350, "plentiful":700}

# Each cluster has three towns, except the two outer royal pairs.
LAYOUT = [".ABC.", "AABCC", "ABBBC", "AARFC", "DDRFC",
          "DDRFF", "DDEEF", ".EEEF"]
REGIONS = {
    "A": ("Western Vale", 148, "Arden Hawthorn Moss Elmsley Thorn Lark"),
    "B": ("High March", 223, "Vey Crane Snow Rook Sable"),
    "C": ("Ember Hills", 282, "Ash Flintlock Wren Crow Yew Pike"),
    "D": ("Low Fens", 22, "Fen Briar Hazel Beck Ford Brook"),
    "E": ("Windward Coast", 185, "Gale Gull Drake Shell Marlin"),
    "F": ("Southern Reach", 340, "Dusk Rose Stag Linden Swift Badger"),
}
TOWNS = {
    "Rowan": ["Northfield","Redhaven","Barley Bay","Kingsport","Crown Hill","Queensbridge","Goldwater"],
    "Arden": ["Pinewatch","Alderkeep"], "Vey":["Iron Pass","Greyspire"],
    "Ash":["Crow Wood","Ashwick"], "Fen":["Fenwatch","Reedmere"],
    "Gale":["Saltcliff","Eastbay"], "Briar":["Greenford","Millbank"],
    "Dusk":["Eventide","Southpoint"]
}
SEATS = {"Rowan":"Redhaven","Arden":"Alderkeep","Vey":"Greyspire","Ash":"Ashwick"}
HOUSES = {"rowan":dict(name="Rowan",seat="Redhaven",places=TOWNS["Rowan"],color="#dfa72c",
                        region="Royal lands",rank="King",overlord_id=None)}
PAIRS = {"R":["rowan"]*3}
for letter,(region,hue,nobles) in REGIONS.items():
    names = nobles.split()
    ids = PAIRS[letter] = [name.lower() for name in names]
    for i,name in enumerate(names):
        suffix = ("ford","haven","cross","wick","mere","ton")[i]
        places = TOWNS.get(name,[name+suffix, name+(" Hill"," Bridge"," Hall"," Creek"," Field"," Point")[i]])
        rgb = colorsys.hls_to_rgb((hue+[0,-9,8,0,10,-8][i])/360, (.32,.48,.58,.67,.42,.57)[i], .56)
        HOUSES[ids[i]] = dict(name=name,seat=SEATS.get(name,places[0]),places=places+[name+(" Ridge"," Vale"," Hollow"," Glen"," Down"," Moor")[i]],
            color="#"+"".join(f"{round(v*255):02x}" for v in rgb),region=region,
            rank="Minor lord" if i else "Warden",overlord_id=ids[0] if i else "rowan")


# Scale the original terrain weights for weekly production. The seasonal
# multipliers for food and mounts apply separately after this calculation.
YIELDS = {  # offset, scale, minimum, maximum
    "Food": (78, .5, 62, 100), "Mounts": (60, .8, 58, 100),
    "Wood": (49, 1.65, 52, 135), "Stone": (42, 1.45, 48, 135),
    "Metal Ore": (35, 2, 25, 135), "Precious Ore": (28, 9, 15, 135),
    "Luxuries": (45, 8, 30, 135),
}


TERRAIN_VERSION = 2


def terrain_yields(original, vegetation, rockiness, version=0):
    """Widen terrain differences without rerolling the original resource variation."""
    green, rock = vegetation - 40, rockiness - 35
    changes = {
        "Food": -.15*green - .25*rock,
        "Mounts": -.20*green - .20*rock,
        "Wood": .40*green,
        "Luxuries": .35*green - .10*rock,
        "Stone": .40*rock,
        "Metal Ore": .40*rock,
        "Precious Ore": .40*rock,
    }
    result = original.copy()
    # Reproduce the first release's rounding and caps before applying the
    # second increment. Older saves stored True for the first adjustment.
    limits = [((40, 115), (10, 155)), ((25, 130), (5, 180))]
    for farm_limits, raw_limits in limits[int(version):]:
        for good, delta in changes.items():
            if good in result:
                low, high = farm_limits if good in ("Food", "Mounts") else raw_limits
                result[good] = max(low, min(high, round(result[good] + delta)))
    return result


def terrain_for(site, kind, rules):
    rng = random.Random(3100 + site)
    if kind == "open":
        vegetation, rock = rng.randint(7, 36), rng.randint(3, 21)
        terrain = "Grassland" if vegetation >= 23 else "Plains"
    elif kind == "woods":
        vegetation, rock = rng.randint(72, 98), rng.randint(8, 37)
        terrain = "Forest"
    else:
        vegetation, rock = rng.randint(9, 46), rng.randint(54, 95)
        terrain = "Mountains" if rock >= 70 else "Hills"
    # Preserve the original richness rolls independently of local weather.
    row = (site % 100) // 11
    climate = 47 + row - rock // 18 + rng.randint(-2, 2)
    richness = {}
    for good, (offset, scale, low, high) in YIELDS.items():
        mean = calculate_richness_mean(climate, vegetation, rock, good, rules)
        value = rng.gauss(offset + scale * mean, rules["stddev"])
        richness[good] = min(high, max(low, round(value)))
    richness = terrain_yields(richness, vegetation, rock)
    return dict(terrain=terrain, vegetation=vegetation, rockiness=rock,
                base_temperature=climate, temperature=climate-15, richness=richness,
                base_food_richness=richness["Food"], base_mounts_richness=richness["Mounts"])


def settlement_climates(world):
    """Base temperatures from the north/south position of each land province."""
    ys = {v["id"]:v["y"] for v in world["vertices"]}
    edges = {e["id"]:e["vertexIds"] for e in world["edges"]}
    centers = {}
    for p in world["provinces"]:
        if p.get("is_sea"):
            continue
        heights = [ys[v] for edge in p.get("edgeIds",()) for v in edges.get(edge,()) if v in ys]
        if heights:
            centers[p["id"]] = (min(heights)+max(heights))/2
    if not centers:
        return {}
    north,south = min(centers.values()),max(centers.values())
    if north == south:
        return dict.fromkeys(centers,50)
    return {pid:round(60-25*abs(2*(y-north)/(south-north)-1)) for pid,y in centers.items()}


def apply_climate(base, global_temp):
    return dict(base_temperature=base,temperature=max(0,min(100,global_temp+base-50)))


def seed(store, scenario, selected, supplies):
    if scenario == "two_mass":
        from game.sound import seed_sound
        from game import two_mass
        return seed_sound(store,selected,supplies,two_mass.geography,two_mass.HOUSES)
    if scenario == "sound":
        from game.sound import seed_sound
        return seed_sound(store, selected, supplies)
    if scenario == "blank":
        return
    store.campaign.update_one({"_id":"info"}, {"layout":"great_marches"})
    rng = random.Random(74)
    rules = load_richness_rules()
    cells = {key:[] for key in HOUSES}
    terrain = {}
    for letter,keys in PAIRS.items():
        positions = [(r,c) for r,row in enumerate(LAYOUT) for c,k in enumerate(row) if k==letter]
        if letter != "R":
            # Put the warden near the center of the region.
            positions = sorted(positions,key=lambda pos:sum(abs(pos[0]-r)+2*abs(pos[1]-c) for r,c in positions))
        for key,(r,c) in zip(keys,positions,strict=True):
            left = r*11+2*c
            group = [left, left+1]
            kinds = ["open", "woods", "rock"]
            random.Random(left+601).shuffle(kinds)
            if letter != "R" or r == 4:
                group.append(100+left)
            cells[key].extend(group)
            for site, kind in zip(group, kinds):
                terrain[site] = terrain_for(site, kind, rules)
    vertices, edges, borders = province_shapes([i for group in cells.values() for i in group])
    provinces = []
    world = dict(name="map",vertices=vertices,edges=edges,provinces=provinces)
    climates = settlement_climates(dict(world,provinces=[dict(id=i,edgeIds=borders[i]) for i in terrain]))
    numbers = iter(n for n in range(1,75) if n not in (4,5))
    extra = iter(range(75, 75 + len(HOUSES)))
    for key,h in HOUSES.items():
        royal = key == "rowan"
        names = h["places"]
        ids = ["p4" if name=="Redhaven" else "p5" if name=="Alderkeep" else f"p{next(numbers)}" for name in names[:-1]]
        ids.append(f"p{next(extra)}")
        store.houses.insert_one(dict(id=key, name=h["name"], color=h["color"],description=h["region"],
            rank=h["rank"], region=h["region"],owner_id=PLAYER_ID if key==selected else None,
            treasury=500, capital_province_id=ids[names.index(h["seat"])], royal=royal,
            overlord_id=h["overlord_id"],allegiance=100 if royal else rng.randint(45,82)))
        for pid,name,i in zip(ids,names,cells[key],strict=True):
            provinces.append(dict(id=pid,name=name,edgeIds=borders[i]))
            terrain[i].update(apply_climate(climates[i],35))
            start_town(store,pid,name,h,terrain[i],supplies if key==selected else "standard")
    store.map_data.insert_one(world)


def start_town(store,pid,name,h,terrain,supplies,harbor=False):
    royal = h["rank"]=="King"
    p=default_province_details(pid,name)
    royal_seat = royal and name == h["seat"]
    tier = 2 if royal_seat else 1
    buildings=[f"Tier {tier} "+b for b in ("Housing","Farm","Forester","Quarry","Stable")]
    reserve=SUPPLIES[supplies]
    capital = name==h["seat"]
    population = (3600 if capital else 2800) + {"King":1200,"Warden":400,"Minor lord":0}[h["rank"]]
    p.update(terrain, house=h["name"], population=8000 if royal_seat else population,
        population_capacity=5000*tier, prosperity=10,
        stockpiles={k:reserve for k in ("Food","Wood","Stone","Mounts")},buildings=buildings,
        units={"militia":100*(2+int(capital)+2*int(royal))},
        buildings_state=[dict(name=n,status="finished") for n in buildings])
    if harbor:
        p["buildings"].append("Port")
        p["buildings_state"].append(dict(name="Port",status="finished"))
        p["fleet"] = {"trade":1}
    # Reserve a typical winter drawdown independently of opening spring surpluses.
    from game.economy import calculate_building_effects, calculate_resource_flows
    from game.provisions import food_target
    effects = calculate_building_effects(p)
    flows = calculate_resource_flows(p,effects)
    winter = [round(35-28*math.sin(math.pi*i/14)**2) for i in range(15)]
    buffer = max(8*flows["consumption"]["Food"],food_target(p,effects,flows,winter))
    p["stockpiles"]["Food"] = max(reserve,math.ceil(buffer*reserve/SUPPLIES["standard"]))
    if harbor:
        # Add two full calendar years of port and ship upkeep on top of civilian stores.
        from game.calendar import EPOCH, WEEK
        from game.economy import _catalog, normalize_resource_key
        from game.naval import SHIPS
        weeks = math.ceil((EPOCH.replace(year=EPOCH.year+2)-EPOCH).days / WEEK)
        catalog, _ = _catalog()
        for bill in (catalog["Port"]["upkeep"], SHIPS["trade"]["upkeep"]):
            for key, cost in bill.items():
                good = normalize_resource_key(key)
                p["stockpiles"][good] = p["stockpiles"].get(good,0) + math.ceil(weeks*cost)
    store.province_details.insert_one(p)


def retire_specialties(store, temperature):
    """Remove exact legacy starting bonuses without redrawing or reseeding old campaigns."""
    for p in store.province_details.find():
        changes = {"temperature":max(0,min(100,p.get("base_temperature",50)+temperature-50))}
        richness = dict(p.get("richness") or {})
        for good in ("Food","Wood","Stone"):
            if richness.get(good) == 140:
                richness[good] = 100
                changes["richness"] = richness
        if p.get("base_food_richness") == 140:
            changes["base_food_richness"] = 100
        store.province_details.update_one({"id":p["id"]},changes)


def province_shapes(cells):
    """Clip each settlement to its nearest land, with offshore sites shaping the coast."""
    rng = random.Random(217)
    sites = {}
    for r in range(-1, 9):
        for c in range(-1, 11):
            x = (c-4.5)*106 + (r%2)*37 + rng.uniform(-24,24)
            y = (r-3.5)*88 + rng.uniform(-22,22)
            sites[r*11+c if 0<=c<10 and 0<=r<8 else (r,c)] = (
                x*(1-.013*(r-3.5)**2)+27*math.sin(r*1.3), y*(1-.007*(c-4.5)**2)+21*math.cos(c))
    # Open up a triangle within each existing pair for the additional town.
    for site in cells:
        if site < 100:
            continue
        left = site-100
        x,y = sites[left]
        u,v = sites[left+1]
        sites[left] = (x+8,y-15)
        sites[left+1] = (u-8,v-15)
        sites[site] = ((x+u)/2,(y+v)/2+30)
    return tessellate(cells, sites, rng, (-535,-365,570,365))


def tessellate(cells, sites, rng, bounds, margin=.035):
    """Warp shared Voronoi edges once so adjacent polygons fit exactly."""
    xmin,ymin,xmax,ymax = bounds
    vertices, edges, borders = {}, {}, {}

    def vertex(point):
        key = tuple(round(n,5) for n in point)
        if key not in vertices:
            vertices[key] = dict(id=f"v{len(vertices)}",x=key[0],y=key[1])
        return vertices[key]["id"]

    for cell in cells:
        x,y = sites[cell]
        poly = [(xmin,ymin),(xmax,ymin),(xmax,ymax),(xmin,ymax)]
        for other,(u,v) in sites.items():
            if other == cell:
                continue
            # Keep the half-plane on this town's side of the perpendicular bisector.
            dist = [(a-(x+u)/2)*(u-x)+(b-(y+v)/2)*(v-y) for a,b in poly]
            clipped = []
            for j,b in enumerate(poly):
                a = poly[j-1]
                da,db = dist[j-1],dist[j]
                if (da<0) != (db<0):
                    t = da/(da-db)
                    clipped.append((a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])))
                if db<0:
                    clipped.append(b)
            poly = clipped

        borders[cell] = []
        for j,b in enumerate(poly):
            a = poly[j-1]
            key = tuple(sorted((vertex(a),vertex(b))))
            if key not in edges:
                # Taper bends to zero at junctions. Neighbors share the entire path.
                dx,dy = b[0]-a[0],b[1]-a[1]
                phase = rng.random()*math.tau
                path = [vertex(a)]
                steps = math.ceil(math.hypot(dx,dy)/6)
                for k in range(1,steps):
                    t = k/steps
                    bend = math.sin(math.pi*t)*(.09*math.sin(7*t+phase)+.038*math.sin(16*t)+rng.uniform(-.025,.025))
                    path.append(vertex((a[0]+dx*t-dy*bend,a[1]+dy*t+dx*bend)))
                edges[key] = dict(id=f"e{len(edges)}",vertexIds=path+[vertex(b)])
            borders[cell].append(edges[key]["id"])
    points = list(vertices.values())
    for axis in ("x","y"):
        lo,hi = min(v[axis] for v in points),max(v[axis] for v in points)
        for v in points:
            v[axis] = round(margin+(1-2*margin)*(v[axis]-lo)/(hi-lo),7)
    return points,list(edges.values()),borders
