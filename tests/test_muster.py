import unittest
from game.front_power import arrival, distances
from game import levies
from game.player import PLAYER_ID
from game.storage import db
from game.diplomacy import change
from game.formations import organize
from helpers.units_helper import load_all_units
from tests.support import GameTest


class MarchTimes(unittest.TestCase):
    def test_terrain_and_no_route(self):
        towns = {n:dict(terrain="Plains") for n in "abcd"}
        towns["b"]["terrain"]="Mountains"
        towns["c"]["buildings"]=["Dirt road"]
        graph = {"a":{"b"},"b":{"a","c"},"c":{"b"},"d":set()}
        self.assertEqual(distances(towns,graph,{"c"}), {"c":0,"b":4,"a":13})
        towns["b"]["siege"]={"weeks":1}
        self.assertNotIn("a",distances(towns,graph,{"c"}))
        self.assertEqual(arrival(0),1)
        self.assertEqual(arrival(4),.5)
        self.assertAlmostEqual(arrival(12),.1)
        self.assertLess(arrival(32),.02)


class EmergencyLevy(GameTest):
    def setUp(self):
        super().setUp()
        self.a = db.houses.find_one({"owner_id":PLAYER_ID})["name"]
        self.b = next(h["name"] for h in db.houses.find() if h["name"]!=self.a)
        self.pid = db.province_details.find_one({"house":self.a})["id"]
        db.province_details.update_one({"id":self.pid},{"population":1200})

    def town(self):
        return db.province_details.find_one({"id":self.pid})

    def test_survivors_only_and_unrest(self):
        with self.assertRaises(ValueError):
            levies.raise_levy(self.pid,self.a,0)
        change(self.a,self.b,"war",0,aggressor=self.a,reason="land")
        levies.raise_levy(self.pid,self.a,0)
        self.assertEqual(self.town()["population"],1100)
        with self.assertRaises(ValueError):
            levies.raise_levy(self.pid,self.a,7)
        levies.review(28)
        self.assertEqual(self.town()["levy_unrest"],2)
        db.province_details.update_one({"id":self.pid},{"units":dict(self.town()["units"],levy=65)})
        change(self.a,self.b,"neutral",35)
        levies.review(42)
        levies.review(49)
        self.assertEqual(self.town()["population"],1165)
        self.assertNotIn("levy",self.town()["units"])
        self.assertEqual(self.town()["levy_unrest"],0)

    def test_levy_route_and_formed_army(self):
        change(self.a,self.b,"war",0,aggressor=self.a,reason="land")
        result=self.client.post("/province/"+self.pid+"/commands",data={"command_type":"raise_levy"})
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.town()["units"]["levy"],100)
        town=self.town()
        db.province_details.update_one({"id":self.pid},{"formations":[dict(
            owner_house=self.a,id="levy-company",name="Levy",force={"levy":80},homes={"levy":[self.pid]*80})]})
        change(self.a,self.b,"neutral",7)
        levies.review(14)
        self.assertEqual(self.town()["population"],1200)
        self.assertFalse(self.town()["formations"])
        self.assertNotIn("levy",self.town()["units"])

    def test_all_ranks(self):
        change(self.a,self.b,"war",0,aggressor=self.a,reason="land")
        for rank in ("Minor lord","Warden","King"):
            db.houses.update_one({"name":self.a},{"rank":rank})
            levies.raise_levy(self.pid,self.a,0)
            self.assertEqual(self.town()["units"]["levy"],100)
            change(self.a,self.b,"neutral",7)
            levies.review(14)
            change(self.a,self.b,"war",21,aggressor=self.a,reason="land")
