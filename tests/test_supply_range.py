import unittest
from collections import Counter
from game.supply_range import CARRY, coverage, exposure
from game.logistics import Logistics
from game.storage import db
from tests.support import GameTest


class SupplyDistance(unittest.TestCase):
    def setUp(self):
        self.land = {i: dict(id=i, house="A" if i in (0,3) else "B",
                             terrain="Plains", stockpiles={"Food":500}) for i in range(6)}
        self.graph = {i:{i-1,i+1} for i in self.land}

    def times(self, rules=(), reports=None):
        return coverage("A", self.land.values(), self.land, self.graph,
                        {"militia":100}, {"militia":{"upkeep":{"food":.2}}}, rules, reports)

    def test_nearest_depot_and_road(self):
        self.assertEqual(exposure(range(6), self.times()), 10)
        self.land[5]["buildings"] = ["Dirt road"]
        self.assertEqual(self.times()[5], 9)
        self.land[3]["stockpiles"]["Food"] = 0
        self.assertEqual(self.times()[3], 15)
        self.assertGreater(exposure(range(6), self.times()), CARRY)

    def test_civilian_reserves_are_not_depots(self):
        reports = {3:dict(targets={"Food":500})}
        self.assertNotIn(5, self.times(reports=reports))
        reports[3]["campaign_food"] = 100
        self.assertEqual(self.times(reports=reports)[5], 10)

    def test_siege_and_transit(self):
        self.land[3]["siege"] = {"weeks":1}
        self.assertNotIn(4, self.times())
        self.assertNotIn(2, self.times([dict(kind="transit", actor="B", target="A")]))
        self.land[1]["is_sea"] = True
        self.assertNotIn(2, self.times())


class SupplyFlow(GameTest):
    def network(self, away=False):
        places = {p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
        home = next(p for p in places.values() if p.get("house"))
        dest = next(p for p in places.values() if p.get("house") != home["house"])
        a,b = home["id"],dest["id"]
        home.update(stockpiles={"Food":10000}, units={}, population=0)
        dest.update(terrain="Plains", buildings=[], buildings_state=[], stockpiles={})
        net = Logistics({a:home,b:dest})
        net.graph = {a:{b},b:{a}}
        net.register("column","Column",home["house"],b if away else a,{"militia":100})
        net.prepare()
        return net, a, b

    def test_local_consumption_and_fifteen_week_capacity(self):
        net,a,b = self.network()
        net.plan(({},{}))
        army = net.armies["column"]
        self.assertEqual(army["remaining"], 15*army["need"])
        self.assertEqual(net.charges[a][0][1]["Food"], 16*army["need"])
        self.assertFalse(net.pending)
        net.resolve()
        self.assertEqual(db.army_supply.find_one({"_id":"column"})["food"],300)

    def test_remote_supplies_travel_before_arrival(self):
        net,a,b = self.network(True)
        net.plan(({},{}))
        army = net.armies["column"]
        self.assertTrue(army["hungry"])
        self.assertEqual(net.pending[0]["path"],[a,b])
        net.finish()
        trip = db.military_freight.find_one({"army":"column"})
        self.assertTrue(trip)
        for week in range(5):
            net.convoys = list(db.military_freight.find())
            net.transit(True)
            if week < 4:
                self.assertEqual(army["stores"]["Food"],0)
        self.assertEqual(army["stores"]["Food"],trip["cargo"]["Food"])
        self.assertFalse(db.military_freight.find_one({"army":"column"}))
