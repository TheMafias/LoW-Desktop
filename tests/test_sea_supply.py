from unittest.mock import patch

from game import naval, sea_supply
from game.logistics import Logistics
from game.storage import db
from game.supply_range import coverage
from tests.support import GameTest


class SeaSupply(GameTest):
    def setUp(self):
        super().setUp()
        places = [p for p in db.province_details.find() if p.get("house") and not p.get("is_sea")]
        self.owner = places[0]["house"]
        self.enemy = next(p["house"] for p in places if p["house"] != self.owner)
        self.home, self.port, self.front = [p["id"] for p in places[:3]]
        a,b,c = self.home,self.port,self.front
        for town in places[:3]:
            town.update(house=self.owner, fleet={}, buildings=["Port"], buildings_state=[],
                        population=0, stockpiles={}, units={}, terrain="Plains")
        places[0].update(stockpiles={"Food":10000},fleet={"trade":1})
        places[2].update(house=self.enemy,buildings=[])
        self.land={p["id"]:p for p in places[:3]}
        self.coast=naval.Coast(dict(ports={a:"x",b:"y"},fleets=[],
                              nodes={"x":{"neighbors":["y"]},"y":{"neighbors":["x"]}}))
        patcher=patch.object(naval,"coastline",return_value=self.coast)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.net=Logistics(self.land)
        self.net.graph={a:set(),b:{c},c:{b}}
        self.net.register("test","Column",self.owner,c,{"militia":100})
        self.net.prepare()

    def distances(self):
        return coverage(self.owner,self.land.values(),self.land,self.net.graph,
                        {"militia":100},self.net.units,[],shipping=sea_supply.Shipping(self.land))

    def step(self):
        self.net.convoys=list(db.military_freight.find())
        self.net.incoming.clear()
        self.net.transit(True)

    def test_camp_sea_to_land_and_return(self):
        from game import ally_supply, camps
        self.land[self.front]["house"]=self.owner
        camp=dict(site=self.front,host=self.owner,leader=self.owner,operation="test",stores={})
        camp["_id"]=db.military_camps.insert_one(camp)
        self.net.shipping=sea_supply.Shipping(self.land)
        route=next(r for r in camps.routes(self.net,self.home,self.net.shipping,camp) if r["port"])
        ally_supply.send(self.net,self.home,route,{"Food":50},self.net.shipping)
        for _ in range(10):
            self.step()
        self.assertEqual(db.military_camps.find_one()["stores"],{"Food":50})
        self.assertFalse(db.military_freight.find_one())

    def test_sea_to_land_and_return(self):
        self.assertEqual(self.distances()[self.front],8)
        self.net.plan(({},{}))
        trip=self.net.pending[0]
        self.assertEqual(trip["path"],[self.home,"x","y",self.port])
        self.assertGreater(trip["cargo"]["Food"],0)
        self.assertLessEqual(sum(trip["cargo"].values()),naval.CAPACITY)
        self.net.finish()
        self.assertEqual(naval.busy([])[self.home],1)
        self.assertNotIn(self.front,self.distances())
        for _ in range(3):self.step()
        self.assertEqual(naval.busy([])[self.home],1)
        self.assertTrue(db.military_freight.find_one({"returning":True}))
        for _ in range(4):self.step()
        self.assertEqual(naval.busy([])[self.home],0)
        self.assertEqual(self.net.armies["test"]["stores"]["Food"],0)
        self.step()
        self.assertEqual(self.net.armies["test"]["stores"]["Food"],trip["cargo"]["Food"])

    def test_blockade_before_and_during_crossing(self):
        self.net.plan(({},{}))
        self.net.finish()
        self.step()
        self.coast.state["fleets"].append(dict(blockade=True,owner=self.enemy,count=3,position="y"))
        self.step()
        self.assertEqual(db.military_freight.find_one({"army":"test"})["step"],1)
        self.coast.state["fleets"].clear()
        self.step()
        self.assertEqual(db.military_freight.find_one({"army":"test"})["step"],2)

    def test_blockaded_route_unavailable_until_escorted(self):
        fleets=self.coast.state["fleets"]
        fleets.append(dict(blockade=True,owner=self.enemy,count=3,position="y"))
        self.assertNotIn(self.front,self.distances())
        self.net.plan(({},{}))
        self.assertFalse(self.net.pending)
        fleets.append(dict(blockade=False,owner=self.owner,count=3,position=self.home))
        self.assertEqual(self.distances()[self.front],8)

    def test_no_ships_no_sea_route(self):
        self.land[self.home]["fleet"]={}
        self.assertNotIn(self.front,self.distances())
        self.net.plan(({},{}))
        self.assertFalse(self.net.pending)

    def test_lost_port_returns_cargo(self):
        self.net.plan(({},{}))
        self.net.finish()
        self.step()
        self.land[self.port]["house"]=self.enemy
        self.step()
        self.step()
        self.assertGreater(self.net.returns[self.home]["Food"],0)
        self.assertEqual(naval.busy([])[self.home],0)

    def test_faster_road_wins(self):
        a,c=self.home,self.front
        self.net.graph[a].add(c)
        self.net.graph[c].add(a)
        self.net.plan(({},{}))
        self.assertNotIn("ships",self.net.pending[0])
        self.assertEqual(self.distances()[c],5)

    def test_transport_reserve_only_on_useful_route(self):
        from game.merchant_planner import reserve_transport
        a,b = self.home,self.port
        ships={"trade":2}
        self.assertTrue(reserve_transport(ships,a,[a,b],self.coast,self.land,lambda x,y:[]))
        self.assertEqual(ships["trade"],1)
        self.land[b]["terrain"]="Sea"
        self.assertFalse(reserve_transport(ships,a,[a,b],self.coast,self.land,lambda x,y:[x,y]))
        self.assertEqual(ships["trade"],1)
