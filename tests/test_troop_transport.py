from unittest.mock import patch
from tests.support import GameTest
from game import naval, troop_transport as transport, sea_supply, military, orders
from game.storage import db
from game.logistics import Logistics
from helpers.units_helper import load_all_units


class Transport(GameTest):
    def setUp(self):
        super().setUp()
        self.units=load_all_units()
        self.owner=next(h["name"] for h in db.houses.find() if h.get("rank") and not h.get("owner_id"))
        places=[p for p in db.province_details.find() if not p.get("is_sea")][:2]
        self.src,self.dst=[p["id"] for p in places]
        for p in places:
            db.province_details.update_one({"id":p["id"]},dict(house=self.owner,buildings=["Port"],
                buildings_state=[],fleet={"trade1":1},stockpiles={"Food":1000},formations=[],
                units={"militia":100} if p["id"]==self.src else {},population=0))
        self.coast=naval.Coast(dict(ports={self.src:"x",self.dst:"y"},fleets=[],
            nodes={"x":{"neighbors":["y"],"richness":50,"food":500,"id":"x"},"y":{"neighbors":["x"],"richness":50,"food":500,"id":"y"}}))
        mock=patch.object(naval,"coastline",return_value=self.coast)
        mock.start()
        self.addCleanup(mock.stop)

    def send(self,n):
        cmd=dict(command_type="march",province_id=self.src,owner_id=None,house_name=self.owner,
                 payload=dict(force={"militia":n},by_sea=True,attack=False,
                              to_province_id=self.dst,target_house=self.owner))
        return orders.apply_house_command(cmd,set(),{},{},{},adjacency={self.src:set(),self.dst:set()})

    def test_capacity_and_tiers(self):
        for t in range(1,6):
            self.assertEqual(transport.handling(dict(buildings=["Port" if t==1 else f"Tier {t} Port"])),100*t)
        self.assertEqual(transport.handling({}),25)
        self.assertEqual(self.send(100)["status"],"failed")
        self.assertEqual(naval.busy([])[self.src],0)
        self.assertEqual(db.province_details.find_one({"id":self.src})["stockpiles"]["Food"],1000)

    def test_voyage(self):
        result=self.send(50)
        self.assertEqual(result["status"],"completed",result)
        row=db.unit_movements.find_one({"status":"moving"})
        v=row["voyage"]
        self.assertEqual((v["size"],v["load"],v["sail"],v["unload"]),(100,1,3,1))
        self.assertEqual(naval.busy([])[self.src],1)
        self.assertEqual(db.province_details.find_one({"id":self.src})["stockpiles"]["Food"],950)
        for i in range(v["weeks"]):
            net=Logistics().plan(({},{}),True)
            self.assertEqual(net.armies[row["army_id"]]["remaining"],40-10*i)
            net.resolve()
            self.assertFalse(db.province_details.find_one({"id":self.dst})["units"])
            military.run_unit_movement_tick()
        self.assertEqual(db.province_details.find_one({"id":self.dst})["units"],{"militia":50})
        self.assertEqual(naval.busy([])[self.src],1)
        for i in range(3):
            Logistics().plan(({},{}),True)
        self.assertEqual(naval.busy([])[self.src],0)

    def test_coast_and_faster_land(self):
        db.province_details.update_one({"id":self.dst},{"buildings":[]})
        net=sea_supply.Shipping({p["id"]:p for p in db.province_details.find()})
        args=(net,self.src,self.owner,{"militia":50},self.units)
        trip=transport.routes(*args,{},destinations=[self.dst])[self.dst]
        self.assertGreater(trip["unload"],1)
        self.assertNotIn(self.dst,transport.routes(*args,{self.dst:[self.src,self.dst]},destinations=[self.dst]))

    def test_access_lost_mid_voyage(self):
        self.send(50)
        for _ in range(3):
            military.run_unit_movement_tick()
        db.province_details.update_one({"id":self.dst},{"house":"Other"})
        military.run_unit_movement_tick()
        trip=db.unit_movements.find_one({"status":"moving"})["voyage"]
        self.assertTrue(trip["returning"])
        self.assertEqual(naval.busy([])[self.src],1)
        for _ in range(trip["weeks"]):
            military.run_unit_movement_tick()
        self.assertEqual(naval.busy([])[self.src],0)
        self.assertEqual(db.province_details.find_one({"id":self.src})["units"],{"militia":100})

    def test_player_preview_and_order(self):
        from game.player import PLAYER_ID
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":self.owner},{"owner_id":PLAYER_ID})
        army=dict(owner_house=self.owner,id="marines",name="Marines",force={"militia":50},
                  homes={"militia":[self.src]*50})
        db.province_details.update_one({"id":self.src},{"formations":[army]})
        with patch("game.world.army_routes",return_value={}),patch("routes.map_routes.army_routes",return_value={}):
            response=self.client.get("/api/realm?panel=army&army=marines")
            self.assertEqual(response.status_code,200)
            self.assertTrue(b'by_sea' in response.data)
            result=self.client.post("/province/"+self.src+"/commands",data=dict(command_type="march",
                army_id="marines",to_province_id=self.dst,by_sea="1"))
            self.assertTrue(db.house_commands.find_one({"command_type":"march"})["payload"]["by_sea"],result.data)


    def test_hostile_beach_waits_for_full_unload(self):
        from game.diplomacy import change
        enemy = next(h["name"] for h in db.houses.find() if h.get("rank") and h["name"]!=self.owner)
        db.province_details.update_one({"id":self.dst},{"house":enemy,"buildings":[],"walls":0})
        change(self.owner,enemy,"war",0,aggressor=self.owner)
        cmd=dict(command_type="march",province_id=self.src,owner_id=None,house_name=self.owner,
                 payload=dict(force={"militia":50},by_sea=True,attack=True,tactic="assault",
                              to_province_id=self.dst,target_house=enemy))
        result=orders.apply_house_command(cmd,set(),{},{},{},adjacency={self.src:set(),self.dst:set()})
        self.assertEqual(result["status"],"completed",result)
        trip=db.unit_movements.find_one({"status":"moving"})["voyage"]
        self.assertEqual(trip["unload"],4)
        with patch.object(military,"battle",return_value=(True,"Won")) as fight:
            for _ in range(trip["weeks"]-1):
                military.run_unit_movement_tick()
                fight.assert_not_called()
            military.run_unit_movement_tick()
            fight.assert_called_once()

    def test_shared_dock_and_blockade(self):
        db.province_details.update_one({"id":self.src},{"fleet":{"trade1":2}})
        for _ in range(2):
            self.assertEqual(self.send(50)["status"],"completed")
        military.run_unit_movement_tick()
        phases=sorted(r["voyage"]["phase"] for r in db.unit_movements.find({"status":"moving"}))
        self.assertEqual(phases,["Loading","Sailing"])
        with patch("game.waters.guards",return_value={"x"}):
            military.run_unit_movement_tick()
        for row in db.unit_movements.find({"status":"moving"}):
            self.assertEqual(row["voyage"]["step"],0)
            self.assertEqual(row["voyage"]["phase"],"Sailing")
