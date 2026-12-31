from unittest import TestCase
from unittest.mock import patch

from game import march_supply as supply, military
from game.diplomacy import change
from game.logistics import Logistics
from game.player import PLAYER_ID
from game.storage import db
from helpers.units_helper import load_all_units
from tests.support import GameTest


class Stops(TestCase):
    def test_partial_chain_and_detour(self):
        land={i:dict(terrain="Plains") for i in range(8)}
        graph={0:{1,5},1:{2},2:{3},3:{4},5:{6},6:{7},7:{3}}
        def routes(refills):
            return supply.search(0,graph,land,15,lambda i:refills.get(i,0),lambda i:False,{4})
        self.assertFalse(routes({2:4}))
        self.assertEqual(routes({2:5})[4][0],[0,1,2,3,4])
        path,stops=routes({5:5,7:5})[4]
        self.assertEqual(path,[0,5,6,7,3,4])
        self.assertEqual(stops,{5:5,7:15})
        land[7]["siege"]={"weeks":1}
        self.assertFalse(routes({5:5,7:5}))

    def test_permissions_and_reserves(self):
        town=dict(id=1,house="B")
        plan=dict(assessment=dict(towns={1:dict(targets={"Food":100})}))
        def allows(food,controlled=(),relation="ally"):
            return supply.hospitality(town,"A",{"Food":food},{"Food":10},plan,controlled,lambda a,b:relation)
        self.assertTrue(allows(140))
        self.assertFalse(allows(139))
        self.assertFalse(allows(140,relation="neutral"))
        self.assertFalse(allows(140,["B"]))
        town["supply_guests"]={"A":"B"}
        self.assertTrue(allows(140,["B"]))
        plan["emergency"]=True
        self.assertFalse(allows(500))
        plan.update(emergency=False,views={"A":{"opinion":-1}})
        self.assertFalse(allows(500))
        self.assertEqual(supply.weeks({"Food":200,"Metal":7},{"Food":5,"Metal":2}),3)


class AlliedMarch(GameTest):
    def setUp(self):
        super().setUp()
        self.host=db.houses.find_one({"owner_id":PLAYER_ID})["name"]
        self.guest=next(h["name"] for h in db.houses.find() if h.get("rank") and h["name"]!=self.host)
        change(self.host,self.guest,"ally",0)
        self.path=[p["id"] for p in db.province_details.find() if not p.get("is_sea")][:5]
        self.graph={}
        for i,pid in enumerate(self.path):
            self.graph[pid]=set(self.path[max(0,i-1):i]+self.path[i+1:i+2])
            db.province_details.update_one({"id":pid},dict(terrain="Plains",units={},buildings=[],
               buildings_state=[],population=0,formations=[],house=self.guest if i==0 else self.host,
               stockpiles={"Food":1000 if i in (0,2) else 0},supply_guests={self.guest:self.host}))
        self.land={p["id"]:p for p in db.province_details.find() if p["id"] in self.path}
        self.mid=self.path[2]

    def route(self,threats=()):
        net=supply.Network(self.land,self.graph,{},[self.host],threats)
        return net.routes(self.guest,self.path[0],{"militia":100},load_all_units(),{self.path[-1]})

    def test_host_under_attack_or_short(self):
        self.assertFalse(self.route([dict(attack=True,destination_province_id=self.mid)]))
        self.land[self.mid]["stockpiles"]["Food"]=80
        self.assertFalse(self.route())
        self.land[self.mid]["stockpiles"]["Food"]=100
        self.assertTrue(self.route())

    def march(self,withdraw=False):
        path,stops=self.route()[self.path[-1]]
        self.assertEqual(list(stops),[self.mid])
        db.unit_movements.insert_one(dict(army_id="test",owner_house=self.guest,owner_id=None,
            origin_province_id=path[0],current_province_id=path[0],destination_province_id=path[-1],
            route=path,route_step=0,unit_id="militia",count=100,status="moving",attack=False,
            target_house=self.host,resupply_stops=list(stops)))
        with patch.object(military,"build_province_adjacency",return_value=self.graph):
            for i in range(20):
                if i==10 and withdraw:
                    self.land[self.mid]["supply_guests"]={}
                net=Logistics(self.land)
                net.graph=self.graph
                # Isolate local draws from remote deliveries.
                net.route=lambda *args:None
                net.plan(({},{}),True)
                net.resolve()
                if i==10 and not withdraw:
                    self.assertEqual(net.armies["test"]["remaining"],300)
                    self.assertTrue(net.charges[self.mid])
                military.run_unit_movement_tick()
                row=db.unit_movements.find_one({"army_id":"test"})
                if row["status"]!="moving":
                    return i+1,row["status"],row["current_province_id"]

    def test_refill_and_continue(self):
        self.assertEqual(self.march(),(20,"arrived",self.path[-1]))

    def test_host_revokes_permission(self):
        self.assertEqual(self.march(True),(11,"halted",self.mid))
