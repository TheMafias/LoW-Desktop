"""New game, saved geography and trade routes on Two Mass."""
from collections import Counter
import tempfile
import unittest

from app import create_app
from game import naval
from game.storage import db
from game.two_mass import HOUSES
from game.world import build_province_adjacency


class TwoMassTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.addClassCleanup(db.close)
        app, ticket = create_app(temp.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        client = app.test_client()
        client.get(ticket, follow_redirects=True)
        cls.menu = client.get("/menu/new").get_data(as_text=True)
        response = client.post("/campaign/new",data=dict(
            name="Two continents",scenario="two_mass",house="brant",supplies="standard"))
        if response.location != "/map":
            raise AssertionError(response.location)
        games = app.extensions["campaigns"]
        games.open(games.active)
        cls.world = client.get("/api/map-data").get_json()
        cls.sea = db.maritime.find_one({"_id":"ocean"})
        cls.places = list(db.province_details.find())
        cls.houses = list(db.houses.find())

    def test_roster(self):
        self.assertIn('value="two_mass">Two Mass',self.menu)
        self.assertIn('value="sound">The Shattered Sound',self.menu)
        self.assertEqual(len(self.places),385)
        self.assertEqual(Counter(h["rank"] for h in self.houses),
                         {"Minor lord":100,"Warden":10,"King":1})
        self.assertEqual({p["terrain"] for p in self.places},
                         {"Forest","Mountains","Grassland","Plains","Hills"})
        for h in self.houses:
            towns=[p for p in self.places if p["house"]==h["name"]]
            self.assertEqual(h["region"],HOUSES[h["id"]]["region"])
            self.assertEqual(len(towns),{"King":15,"Warden":7,"Minor lord":3}[h["rank"]])
            self.assertEqual(sum(p["population"] for p in towns),
                             {"King":64000,"Warden":23200,"Minor lord":9200}[h["rank"]])
            if h["rank"]=="Warden":
                self.assertEqual(sum(v["overlord_id"]==h["id"] for v in self.houses),10)

    def test_routes(self):
        graph = build_province_adjacency(self.world)
        coast = self.sea["ports"]
        entitled = {h["name"] for h in self.houses if h["rank"]!="Minor lord"}
        ports = [p for p in self.places if naval.ready(p)]
        self.assertEqual(len(ports),11)
        self.assertEqual({p["house"] for p in ports},entitled)
        for p in ports:
            self.assertIn(p["id"],coast)
            self.assertEqual(p["fleet"],{"trade":1})
        # Test potential connectivity including future ports, without adding
        # artificial land routes to the army graph.
        for pid,sid in coast.items():
            graph[pid].add(sid)
            self.assertIn(pid,self.sea["nodes"][sid]["homes"])
        for sid,node in self.sea["nodes"].items():
            graph[sid] = set(node["neighbors"]+node["homes"])
        visited=set()
        pending=[ports[0]["id"]]
        while pending:
            p=pending.pop()
            if p not in visited:
                visited.add(p)
                pending.extend(graph[p]-visited)
        self.assertEqual(visited,set(graph))

    def test_edges(self):
        graph = build_province_adjacency(self.world)
        sides = {}
        features=set()
        for p in self.world["provinces"]:
            for eid in p["edgeIds"]:
                sides.setdefault(eid,[]).append(p["id"])
        for edge in self.world["edges"]:
            ids=sides[edge["id"]]
            self.assertEqual(len(ids),1 if edge["shore"] else 2)
            if "feature" in edge:
                features.add((edge["feature"],edge["blocked"]))
                self.assertEqual(ids[0] in graph[ids[1]],not edge["blocked"])
        self.assertEqual(features,{(f,b) for f in ("river","ridge") for b in (True,False)})
