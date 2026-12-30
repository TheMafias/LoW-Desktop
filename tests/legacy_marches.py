"""Frozen 18-province save fixture for regression tests that depend on old borders."""
from unittest.mock import patch

def legacy_map(case):
    ages = patch("game.dynasty.founder_ages",return_value=(42,38))
    ages.start()
    case.addCleanup(ages.stop)
    seeded = patch("game.campaigns.seed", seed)
    seeded.start()
    case.addCleanup(seeded.stop)

from game.player import PLAYER_ID
from game.rules import default_province_details

HOUSES = {
    "rowan": dict(name="Rowan", color="#ba5038", seat="Redhaven", specialty="Food",
                  places=["Northfield", "Redhaven", "Barley Bay", "Kingsport"]),
    "arden": dict(name="Arden", color="#30866b", seat="Alderkeep", specialty="Wood",
                  places=["Pinewatch", "Alderkeep"]),
    "vey": dict(name="Vey", color="#506bbb", seat="Greyspire", specialty="Stone",
                places=["Iron Pass", "Greyspire"]),
    "ash": dict(name="Ash", color="#784b94", seat="Ashwick", specialty="Wood",
                places=["Crow Wood", "Ashwick"]),
    "fen": dict(name="Fen", color="#a0781a", seat="Fenwatch", specialty="Food",
                places=["Fenwatch", "Reedmere"]),
    "gale": dict(name="Gale", color="#29809d", seat="Saltcliff", specialty="Stone",
                 places=["Saltcliff", "Eastbay"]),
    "briar": dict(name="Briar", color="#748335", seat="Greenford", specialty="Food",
                  places=["Greenford", "Millbank"]),
    "dusk": dict(name="Dusk", color="#a04569", seat="Eventide", specialty="Wood",
                 places=["Eventide", "Southpoint"]),
}
# Rows follow the shoreline of marches.svg. Each column shares its edges.
LAYOUT = [
    (10, 1, 2, 3, 11, 12),
    (13, 4, 5, 6, 14, 15),
    (8, 7, 16, 17, 9, 18),
]
ESTATES = dict(rowan=(1,4,7,8), arden=(2,5), vey=(3,6), ash=(10,13),
               fen=(11,12), gale=(14,15), briar=(16,17), dusk=(9,18))
SCENARIOS = {"marches": "The Three Marches", "blank": "Blank world", "legacy": "Original world"}
SUPPLIES = {"lean": 150, "standard": 350, "plentiful": 700}


def seed(store, scenario, selected, supplies):
    store.campaign.update_one({"_id":"info"}, {"weather_seed":0})
    if scenario == "blank":
        return
    # Coordinates in the 1200 by 800 chart used by all three map views.
    points = [(175,174),(303,124),(431,74),(573,100),(721,126),(841,114),(956,101),
              (89,326),(256,307),(400,289),(604,328),(784,338),(943,301),(1118,273),
              (152,582),(320,548),(470,546),(580,508),(716,496),(896,541),(1082,562),
              (283,697),(394,724),(512,711),(642,698),(789,682),(878,694),(967,706)]
    vertices = [dict(id=f"v{i}", x=x/1200, y=y/800) for i,(x,y) in enumerate(points)]
    edges, provinces = {}, []
    cells = {n: row*7+col for row, numbers in enumerate(LAYOUT) for col, n in enumerate(numbers)}
    for key, house in HOUSES.items():
        royal = key == "rowan"
        capital = ESTATES[key][house["places"].index(house["seat"])]
        store.houses.insert_one(dict(id=key, name=house["name"], color=house["color"],
            description=f"The {house['specialty'].lower()} estates of {house['seat']}.",
            owner_id=PLAYER_ID if key == selected else None, treasury=500,
            capital_province_id=f"p{capital}", royal=royal, overlord_id=None if royal else "rowan",
            allegiance=100 if royal else {"vey": 42, "ash": 50, "arden": 74}.get(key, 60)))
        for n, name in zip(ESTATES[key], house["places"], strict=True):
            pid = f"p{n}"
            i = cells[n]
            border = []
            for a,b in [(i,i+1),(i+1,i+8),(i+8,i+7),(i+7,i)]:
                a,b = sorted((a,b))
                eid = f"e{a}-{b}"
                edges[eid] = dict(id=eid, vertexIds=[f"v{a}",f"v{b}"])
                border.append(eid)
            provinces.append(dict(id=pid, name=name, edgeIds=border))
            province = default_province_details(pid, name)
            structures = ["Housing", "Farm", "Forester", "Quarry", "Stable"]
            buildings = ["Tier 1 " + item for item in structures]
            reserves = SUPPLIES[supplies] if key == selected else SUPPLIES["standard"]
            richness = dict.fromkeys(province["resources"], 100)
            richness[house["specialty"]] = 140
            province.update(house=house["name"], population=3600 if n == capital else 2800,
                            population_capacity=5000, prosperity=10, richness=richness,
                            base_food_richness=richness.get("Food", 100), base_mounts_richness=100,
                            stockpiles={k: reserves for k in ("Food","Wood","Stone","Mounts")},
                            buildings=buildings, units={"militia": 3 if n == capital else 2},
                            buildings_state=[dict(name=n, status="finished") for n in buildings])
            store.province_details.insert_one(province)
    store.map_data.insert_one(dict(name="map", vertices=vertices, edges=list(edges.values()),
                                   provinces=provinces))
