"""The Shattered Sound must function as a trading map, not just a drawing."""
from collections import Counter
import tempfile
import unittest

from app import create_app
from game import customs, naval
from game.economy import administration
from game.storage import db
from game.world import build_province_adjacency, isolated_holdings


class SoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.addClassCleanup(db.close)
        app,_ = create_app(tmp.name)
        games = app.extensions["campaigns"]
        games.new("Isles","sound","gale","standard")
        games.open(games.active)
        cls.houses = list(db.houses.find())
        cls.places = {p["id"]:p for p in db.province_details.find()}
        cls.world = db.map_data.find_one({"name":"map"})
        cls.graph = build_province_adjacency(cls.world)

    def test_landform_crossings_preserve_land_reachability(self):
        original = build_province_adjacency(dict(self.world, blocked_edges=[]))
        sides = {}
        for province in self.world["provinces"]:
            for edge in province["edgeIds"]:
                sides.setdefault(edge, []).append(province["id"])
        found = set()
        for edge in self.world["edges"]:
            if not edge.get("feature"):
                continue
            a, b = sides[edge["id"]]
            found.add((edge["feature"], edge["blocked"]))
            self.assertEqual(b in self.graph[a], not edge["blocked"])
        self.assertEqual(found, {(k,b) for k in ("river","ridge") for b in (True,False)})
        remaining = set(self.graph)
        while remaining:
            seen, todo = set(), [next(iter(remaining))]
            while todo:
                here = todo.pop()
                if here not in seen:
                    seen.add(here)
                    todo.extend(self.graph[here] - seen)
            for pid in seen:
                self.assertTrue(original[pid] <= seen)
            remaining -= seen

    def test_regional_terrain(self):
        from game.sound import FAVORED, REGIONS, geography, regional_terrain
        import random
        self.assertEqual(set(FAVORED), set(REGIONS) | {"R"})
        rng = random.Random(42)
        for letter, favored in FAVORED.items():
            rolls = Counter(regional_terrain(letter, rng) for _ in range(10000))
            for kind in ("woods", "rock", "open"):
                self.assertAlmostEqual(rolls[kind]/10000, .66 if kind == favored else .17, delta=.02)
        world, sea, owners, terrain = geography(42)
        other, other_sea, other_owners, other_terrain = geography(43)
        self.assertEqual(owners, other_owners)
        self.assertEqual(world["edges"], other["edges"])
        self.assertEqual(sea, other_sea)
        self.assertNotEqual(terrain, other_terrain)

    def test_demesnes(self):
        self.assertEqual(Counter(h["rank"] for h in self.houses),{"King":1,"Warden":10,"Minor lord":100})
        self.assertEqual(len(set(p["name"] for p in self.places.values())),385)
        capitals = {h["name"]:h["capital_province_id"] for h in self.houses}
        self.assertFalse(isolated_holdings(self.graph,self.places.values(),capitals))
        administration(self.places.values(),self.houses)
        for p in self.places.values():
            self.assertEqual(p["domain_count"],p["domain_limit"])
        for h in self.houses:
            towns = [p for p in self.places.values() if p["house"]==h["name"]]
            count,pop = {"Minor lord":(3,9200),"Warden":(7,23200),"King":(15,64000)}[h["rank"]]
            self.assertEqual(len(towns),count)
            self.assertEqual(sum(p["population"] for p in towns),pop)
            if h["rank"]=="Warden":
                self.assertEqual(sum(v["overlord_id"]==h["id"] for v in self.houses),10)

    def test_trade_pass(self):
        towns = {p["name"]:pid for pid,p in self.places.items()}
        def route(rules):
            return customs.path(self.places,self.graph,{},towns["Greyspire"],towns["Redhaven"],"Vey",{},rules)
        self.assertIn(towns["Fir Hill"],route([]))
        self.assertFalse(route([dict(actor="Fir",kind="transit",target="Vey")]))

    def test_island_shipping(self):
        coast = naval.coastline()
        ports = {p["house"]:pid for pid,p in self.places.items() if naval.ready(p)}
        entitled = {h["name"] for h in self.houses if h["rank"] in ("King","Warden")}
        self.assertEqual(set(ports),entitled)
        self.assertEqual(sum(naval.ready(p) for p in self.places.values()),11)
        for pid,p in self.places.items():
            if pid not in ports.values():
                self.assertFalse(any(p.get("fleet",{}).values()))
        for pid in ports.values():
            self.assertIn(pid,coast)
            town = self.places[pid]
            self.assertEqual(town["fleet"],{"trade":1})
            self.assertEqual(naval.tier(town),1)
            from game.storehouse import capacity
            self.assertLessEqual(sum(town["stockpiles"].values()),capacity(town))
            for good,cost in dict(Food=16,Wood=12,Stone=6,Planks=4,Tools=1).items():
                self.assertGreaterEqual(town["stockpiles"][good],105*cost)
        for name in ("Storm","Gale"):
            a,b = ports[name],ports["Rowan"]
            self.assertFalse(customs.path(self.places,self.graph,{},a,b,name,{},[]))
            self.assertTrue(naval.passage(coast,a,b))
