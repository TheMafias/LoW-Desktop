import unittest
import test_realm
from game import travel, planning
from game.engine import run_building_tick
from game.economy import calculate_building_effects, workforce
from game.storage import db
from game.rules import load_buildings


class RoadTests(unittest.TestCase):
    setUp = test_realm.RealmTests.setUp
    post = test_realm.RealmTests.post
    advance = test_realm.RealmTests.advance
    panel = test_realm.RealmTests.panel

    def test_construction(self):
        db.province_details.update_one({"id":"p4"},{"terrain":"Plains"})
        def town():
            return db.province_details.find_one({"id":"p4"})
        self.assertIn('data-show="Roads"',self.panel("build"))
        self.post("/province/p4/commands",command_type="build_start",building_name="Dirt road")
        self.advance()
        p=town()
        self.assertEqual(travel.cost(p),5)
        self.assertIn(("Dirt road","construction",{"Wood":20,"Stone":10}),calculate_building_effects(p)["projects"])
        run_building_tick({"p4":{"Dirt road":{"Wood":1}}})
        for _ in range(11):
            run_building_tick({"p4":{"Dirt road":{}}})
        self.assertEqual(travel.cost(town()),5)
        run_building_tick({"p4":{"Dirt road":{}}})
        end=town()
        self.assertEqual(travel.cost(end),4)
        self.assertEqual(workforce(end)["jobs"]-workforce(p)["jobs"],100)
        self.assertEqual(calculate_building_effects(end)["upkeep"].get("wood",0)
                         -calculate_building_effects(p)["upkeep"].get("wood",0),3)
        self.assertIn("Dirt road",self.panel("build"))

    def test_costs_and_progress(self):
        for terrain,n in zip(("Plains","Grassland","Forest","Hills","Mountains","Sea"),(5,5,6,7,9,1)):
            town=dict(terrain=terrain)
            self.assertEqual(travel.cost(town),n)
            town["buildings"]=["Dirt road"]
            self.assertEqual(travel.cost(town),max(1,n-1))
        trip=dict(path=["a","b"],step=0,elapsed=4)
        places={"a":dict(terrain="Mountains"),"b":dict(terrain="Plains",buildings=["Dirt road"])}
        self.assertEqual(travel.advance(trip,trip["path"],places),0)
        self.assertEqual(travel.points(trip["path"],places),4)
        self.assertEqual(travel.points(["b","a"],places),9)

    def test_ai(self):
        catalog={b["name"]:b for b in load_buildings() if b["class"]=="road"}
        def choose(**extra):
            report=dict(stock={"Wood":1000,"Stone":1000},production={"Wood":12},use={"Wood":3},targets={},
                        workers=200,jobs=70,first={},primary="Wood",road_priority=45)
            report.update(extra)
            return planning.evaluate({},False,False,catalog,dict(states=[],benefits={}),report,{},None)
        self.assertEqual(choose()["name"],"Dirt road")
        self.assertIsNone(choose(workers=100))
        self.assertIsNone(choose(first={"Food":5}))
        self.assertIsNone(choose(road_priority=0))
        self.assertIsNone(choose(targets={"Wood":900}))

