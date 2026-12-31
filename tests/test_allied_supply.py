from unittest.mock import patch
from game import naval, ally_supply, sea_supply
from game.diplomacy import change
from game.logistics import Logistics
from game.player import PLAYER_ID
from game.storage import db
from tests.support import GameTest


class AlliedSupply(GameTest):
    def setUp(self):
        super().setUp()
        self.a = db.houses.find_one({"owner_id":PLAYER_ID})["name"]
        self.b = next(h["name"] for h in db.houses.find() if h["name"]!=self.a)
        self.src,self.dst = [db.province_details.find_one({"house":name})["id"] for name in (self.a,self.b)]
        change(self.a,self.b,"ally",0)
        for pid in (self.src,self.dst):
            db.province_details.update_one({"id":pid},dict(buildings=["Port"],buildings_state=[],
                stockpiles={"Food":500 if pid==self.src else 0},fleet={"trade":1},terrain="Plains"))
        coast=naval.Coast(dict(ports={self.src:"x",self.dst:"y"},fleets=[],
                              nodes={"x":{"neighbors":["y"]},"y":{"neighbors":["x"]}}))
        mock=patch.object(naval,"coastline",return_value=coast)
        mock.start()
        self.addCleanup(mock.stop)

    def send(self, amount=80, army=None, sea=True):
        net=Logistics()
        rows,_=ally_supply.options(net,self.src)
        row=next(r for r in rows if r["destination"]==self.dst and bool(r["port"])==sea
                 and r["army"]==army)
        response=self.client.post("/api/allies/dispatch/"+self.src,
                                  data={"destination":row["token"],"Food":amount})
        self.assertEqual(response.status_code,200)
        return response.get_json()

    def advance_ship(self):
        net=Logistics()
        net.shipping=sea_supply.Shipping(net.places)
        net.transit(True)
        return net

    def food(self):
        return db.province_details.find_one({"id":self.src})["stockpiles"]["Food"]

    def test_depot_and_ledger(self):
        self.assertFalse(self.send().get("retry"))
        self.assertEqual(self.food(),420)
        self.assertFalse(db.aid_deliveries.find_one())
        for _ in range(3): self.advance_ship()
        self.assertEqual(db.aid_depots.find_one()["stores"]["Food"],80)
        self.assertEqual(db.aid_deliveries.find_one()["total"],80)
        net=Logistics()
        net.register("group","Group",self.b,self.dst,{"militia":100})
        net.prepare()
        net.plan(({},{}),commit=True)
        self.assertGreaterEqual(net.armies["group"]["remaining"],60)
        self.assertFalse(db.aid_depots.find_one()["stores"])
        self.assertEqual(self.food(),420)

    def test_port_falls(self):
        self.send()
        self.advance_ship()
        db.province_details.update_one({"id":self.dst},{"house":"Other"})
        self.advance_ship()
        self.assertEqual(self.advance_ship().returns[self.src]["Food"],80)
        self.assertFalse(db.aid_deliveries.find_one())

    def test_illegal_quantity(self):
        for amount in (-1,501):
            self.assertTrue(self.send(amount).get("retry"))
        self.assertEqual(self.food(),500)
        self.assertFalse(db.military_freight.find_one())

    def test_military_panel(self):
        with patch.object(naval,"ocean",return_value=[]):
            response=self.client.get("/api/realm?panel=military&province="+self.src)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Allied supply",response.data)
        self.assertIn(b"Sea via",response.data)

    def test_army_receives_food(self):
        db.province_details.update_one({"id":self.dst},dict(units={"militia":100},formations=[
            dict(owner_house=self.b,id="group",name="Guard",force={"militia":100})]))
        self.assertFalse(self.send(60,"group").get("retry"))
        for _ in range(3):net=self.advance_ship()
        self.assertEqual(net.armies["group"]["stores"]["Food"],60)
        self.assertFalse(db.aid_depots.find_one())

    def test_road_to_depot(self):
        self.assertFalse(self.send(50,sea=False).get("retry"))
        self.assertEqual(self.food(),450)
        for _ in range(100):
            self.advance_ship()
            if db.aid_deliveries.find_one():
                break
        self.assertEqual(db.aid_depots.find_one()["stores"]["Food"],50)
        self.assertEqual(self.food(),450)

    def test_break_alliance_during_voyage(self):
        self.send()
        self.advance_ship()
        change(self.a,self.b,"war",7,aggressor=self.b,reason="land")
        self.advance_ship()
        self.assertEqual(self.advance_ship().returns[self.src]["Food"],80)
        self.assertFalse(db.aid_depots.find_one())
