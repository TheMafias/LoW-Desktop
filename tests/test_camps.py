from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_operations

from game import camps, ally_supply, operations
from game.logistics import Logistics
from game.storage import db


class CampTests(test_operations.OperationFixture):
    scenario = "two_mass"

    def setUp(self):
        super().setUp()
        camps.open_site(self.op, Logistics().places)
        self.camp = db.military_camps.find_one()

    def test_shared_rations(self):
        db.military_camps.update_one({}, {"stores":{"Food":10}})
        field = Logistics()
        field.armies = {name:dict(owner=name,force={"militia":100},pid=self.a,stores=Counter())
                        for name in ("Dusk","Fallow","Rowan","Rose")}
        field.armies["Rose"]["pid"] = self.b
        camps.issue(field,False)
        self.assertEqual(db.military_camps.find_one()["stores"]["Food"],10)
        self.assertEqual([a["stores"]["Food"] for a in field.armies.values()],[5,5,0,0])
        for a in field.armies.values():
            a["stores"].clear()
        camps.issue(field,True)
        self.assertFalse(db.military_camps.find_one()["stores"])

    def test_open_donations_and_closure(self):
        with patch("game.logistics.build_province_adjacency",return_value=self.graph), patch.object(ally_supply,"allied",return_value=False):
            rows,_ = ally_supply.options(Logistics(),self.b)
            token = next(r["token"] for r in rows if r.get("camp"))
            ally_supply.dispatch(self.b,dict(destination=token,Food=80))
            self.assertEqual(Logistics().places[self.b]["stockpiles"]["Food"],4920)
            for _ in range(8):
                Logistics().plan(({},{}),True)
                if not db.military_freight.find_one({"camp":self.camp["_id"]}):
                    break
            self.assertEqual(db.military_camps.find_one()["stores"]["Food"],80)
            operations.finish(self.op,[],"Ended")
            self.assertFalse(db.military_camps.find_one())
            self.assertEqual(db.aid_depots.find_one({"_id":self.a})["stores"]["Food"],80)
            with self.assertRaises(ValueError):
                ally_supply.dispatch(self.b,dict(destination=token,Food=80))

    def test_ai_respects_player_and_incoming(self):
        plans = {n:{"assessment":{"towns":{pid:{"targets":{"Food":200}}}}}
                 for n,pid in [("Fallow",self.b),("Dusk",self.a)]}
        net = SimpleNamespace(plans=plans,controlled={"Fallow"},threats=set())
        for _ in range(2):
            camps.provision(self.op,[dict(force={"militia":100},army_id="x")],
                            ["Dusk","Fallow"],net,self.units)
        trips = list(db.military_freight.find({"camp":self.camp["_id"]}))
        self.assertEqual([t["owner"] for t in trips],["Dusk"])
        self.assertEqual(Logistics().places[self.b]["stockpiles"]["Food"],5000)
