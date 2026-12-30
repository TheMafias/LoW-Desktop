import unittest
import test_realm
from game import travel, military, customs
from game.storage import db
from game.caravans import cargo, freight_plan, RoadNetwork
from game.logistics import Logistics


class TerrainTravel(unittest.TestCase):
    setUp = test_realm.RealmTests.setUp
    post = test_realm.RealmTests.post
    march = test_realm.RealmTests.march
    advance = test_realm.RealmTests.advance
    form_army = test_realm.RealmTests.form_army

    def test_march(self):
        db.province_details.update_one({"id":"p1"},{"terrain":"Mountains"})
        self.march(self.form_army(militia=1),"p1")
        self.advance()
        for week in range(9):
            rows = db.unit_movements.find({"status":"moving"})
            column = next(military.armies(rows,{"militia":{"movement_speed":1}}))
            self.assertEqual(column["weeks"],9-week)
            self.assertAlmostEqual(column["progress"],week/9)
            military.run_unit_movement_tick()
        self.assertTrue(db.unit_movements.find_one({"status":"arrived"}))

    def test_ship_and_road(self):
        db.province_details.update_one({"id":"p1"},{"terrain":"Plains"})
        places = {p["id"]:p for p in db.province_details.find()}
        trip = cargo("p4","p1","Wood",12,["p4","p1"],places)
        self.assertEqual(travel.eta(dict(trip,ships=1),places),1)
        db.caravans.insert_one(trip)
        for remaining in (5,4,3,2,1):
            freight_plan()
            self.assertEqual(travel.eta(db.caravans.find_one(),places),remaining)
            freight_plan(commit=True)
        self.assertFalse(db.caravans.find_one())

    def test_supply_and_reroute(self):
        db.province_details.update_one({"id":"p1"},{"terrain":"Forest"})
        db.military_freight.insert_one(dict(path=["p4","p1"],step=0,owner="Rowan",
                                          army="gone",cargo={"Food":9}))
        for week in (1,2,3,4,5):
            Logistics().transit(True)
            trip = db.military_freight.find_one()
            self.assertEqual(trip["elapsed"],week)
            self.assertEqual(travel.advance(trip,["p4","new"],{"new":{"terrain":"Hills"}}),1)
        Logistics().transit(True)
        self.assertFalse(db.military_freight.find_one())

    def test_faster_detour_and_siege_speed(self):
        towns = {k:dict(terrain="Mountains" if k in "bc" else "Plains") for k in "abcdefg"}
        graph = RoadNetwork(tuple((k,tuple(v)) for k,v in zip("abcdefg",("be","ac","bd","cg","af","eg","fd"))),
                            {k:travel.cost(p) for k,p in towns.items()})
        from game.world import army_routes
        for pid,p in towns.items():
            db.province_details.insert_one(dict(id=pid,**p))
        paths = army_routes("a","X",graph,{},dict.fromkeys(graph,"X"))
        self.assertEqual(paths["d"],list("aefgd"))
        for network in (graph,dict(graph)):
            self.assertEqual(customs.path(towns,network,{},"a","d","X",{},[]),list("aefgd"))
        db.province_details.update_one({"id":"p1"},{"terrain":"Mountains"})
        row=dict(_id="a",unit_id="slow",count=1,route=["p4","p1"],route_step=0)
        self.assertEqual(next(military.armies([row],{"slow":{"movement_speed":.5}}))["weeks"],18)

