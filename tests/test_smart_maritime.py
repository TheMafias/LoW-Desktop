"""Exercise fleet commands and per-voyage transfers on a disposable campaign."""
import unittest
from copy import deepcopy

from game import merchant_fleets, naval
from game.storage import db
import test_seasons_and_wardens as kingdom


class MerchantFleetTests(unittest.TestCase):
    setUp = kingdom.KingdomTests.setUp
    naval_towns = kingdom.KingdomTests.naval_towns

    def test_player_fleet(self):
        home, dest, _, owner = self.naval_towns()
        db.province_details.update_one({"id":home},{"fleet":{"trade1":1,"trade2":1}})
        def command(operation, **fields):
            return self.client.post("/province/"+home+"/commands",data=dict(
                command_type="merchant_fleet",operation=operation,**fields)).get_json()
        hulls = dict(trade1=1,trade2=1)
        self.assertFalse(command("create",name="Harbor Run",**hulls).get("retry"))
        fleet = db.merchant_fleets.find_one({"home":home})
        self.assertEqual(merchant_fleets.capacity(fleet),300)
        self.assertTrue(command("create",name="Duplicate",**hulls)["retry"])
        self.assertRaises(ValueError,naval.ship_order,home,owner,"trade1",True)
        key=fleet["_id"]
        response=command("transfer",fleet_id=key,target=dest,out_good="Food",out_amount=200,
                         back_good="Planks",back_amount=100)
        self.assertFalse(response.get("retry"),response)
        page=self.client.get("/map?panel=trade&province="+home)
        self.assertIn("Harbor Run",page.text)
        self.assertIn("Merchant Fleets",page.text)
        places={p["id"]:p for p in db.province_details.find()}
        coast=naval.coastline()
        merchant_fleets.tick(deepcopy(places),{},coast,False,lambda *args:None)
        self.assertFalse(db.merchant_fleets.find_one({"_id":key})["voyage"])
        for _ in range(100):
            merchant_fleets.tick(places,{},coast,True,lambda *args:None)
            if db.merchant_fleets.find_one({"_id":key})["completed"]:
                break
        self.assertEqual(db.merchant_fleets.find_one({"_id":key})["completed"],1)
        self.assertEqual([places[i]["stockpiles"]["Food"] for i in (home,dest)],[800,1200])
        self.assertEqual([places[i]["stockpiles"]["Planks"] for i in (home,dest)],[600,400])
        self.assertFalse(command("pause",fleet_id=key).get("retry"))
        self.assertTrue(db.merchant_fleets.find_one({"_id":key})["paused"])
