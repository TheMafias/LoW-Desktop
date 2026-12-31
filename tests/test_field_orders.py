from tests.test_operations import OperationFixture
from game import operations, military, field_command
from game.storage import db
from game.player import PLAYER_ID


class FieldOrders(OperationFixture):
    def march(self,owner="Dusk",source=None,path=None):
        src = source or self.a
        db.unit_movements.insert_one(dict(army_id="march",unit_id="militia",count=100,
            owner_house=owner,owner_id=PLAYER_ID if owner=="Fallow" else None,
            origin_province_id=src,current_province_id=src,destination_province_id=self.c,
            route=path or [src,self.c],route_step=0,movement_banked=0,status="moving",
            attack=True,target_house="Rowan"))
        db.army_supply.insert_one(dict(_id="march",stores={"Food":300}))
        return next(military.armies(db.unit_movements.find(),self.units))

    def test_rally_forecast_and_independent_dispatch(self):
        houses,plans,net,moving = operations.context()
        net.controlled.clear()
        for pid,n in ((self.a,"Dusk"),(self.b,"Fallow")):
            plans[n]["assessment"] = dict(towns={pid:dict(guard=dict(stability=90,target=50),
                stock={"Food":5000},targets={},production={},use={},first={})})
        origins = {"Dusk":[self.a],"Fallow":[self.b]}
        args = (["Dusk","Fallow"],self.goal,net,origins,houses,self.units)
        self.assertTrue(operations.feasible_path(*args))
        net.land[self.c]["units"]={"militia":1000}
        self.assertIsNone(operations.feasible_path(*args))
        net.land[self.c]["units"]={"militia":10}
        self.goal["replies"]={"Fallow":"Declined"}
        self.assertIsNone(operations.feasible_path(*args))
        operations.invite(self.op,["Dusk","Fallow"],self.goal,[],houses,net,self.units,
                          [{"owner_house":"Dusk","destination_province_id":self.b}],False)
        self.assertEqual([m["owner_house"] for m in operations.columns(self.op,self.units)],["Dusk"])

    def test_reinforcement_timing(self):
        army=self.march()
        town=db.province_details.find_one({"id":self.c})
        reinforcements=dict(owner_house="Rowan",force={"militia":600},destination_province_id=self.c,weeks=5)
        self.assertTrue(field_command.outlook(army,town,self.units,[reinforcements],4))
        self.assertFalse(field_command.outlook(army,town,self.units,[reinforcements],5))

    def test_siege_must_hold(self):
        town=db.province_details.find_one({"id":self.c})
        town.update(siege={"army":"first","attacker":"Dusk"},units={"militia":100})
        incumbent=dict(army_id="first",besieging=True,force={"militia":80})
        db.army_supply.insert_one(dict(_id="first",stores={"Food":300}))
        def relief(eta):
            return field_command.relief("Dusk",{"militia":75},town,self.units,eta,[incumbent])
        self.assertTrue(relief(1))
        self.assertFalse(relief(15))
        incumbent["force"]={"militia":110}
        self.assertTrue(relief(3))
        db.army_supply.update_one({"_id":"first"},{"stores":{}})
        self.assertFalse(relief(3))

    def test_outmatched_army_regroups(self):
        self.march()
        db.province_details.update_one({"id":self.c},{"units":{"militia":700}})
        military.run_unit_movement_tick()
        m=db.unit_movements.find_one({"army_id":"march"})
        self.assertEqual(m["operation"],self.op["_id"])
        self.assertFalse(m["attack"])
        self.assertTrue(db.field_requests.find_one({"owner":"Dusk","target":self.c}))

    def test_outmatched_army_returns_from_ally(self):
        db.operations.delete_one({"_id":self.op["_id"]})
        self.march(source=self.b,path=[self.b,self.a,self.c])
        db.province_details.update_one({"id":self.c},{"units":{"militia":700}})
        military.run_unit_movement_tick()
        m=db.unit_movements.find_one({"army_id":"march"})
        self.assertEqual(m["destination_province_id"],self.a)
        self.assertFalse(m["attack"])

    def test_route_closed(self):
        self.march(path=[self.a,self.b,self.c])
        db.province_details.update_one({"id":self.b},{"siege":{"army":"other","attacker":"Rowan"}})
        army=next(military.armies(db.unit_movements.find(),self.units))
        reason=field_command.reconsider(army,self.graph,self.units,[],set())
        self.assertIsNone(reason)
        self.assertEqual(army["route"],[self.a,self.c])

    def test_player_chooses_risk(self):
        self.march("Fallow",self.b,[self.b,self.a,self.c])
        db.province_details.update_one({"id":self.c},{"units":{"militia":700}})
        military.run_unit_movement_tick()
        m=db.unit_movements.find_one({"army_id":"march"})
        self.assertTrue(m["attack"])
        self.assertEqual(m["destination_province_id"],self.c)
        self.assertFalse(db.field_requests.find_one())

    def test_target_reserved_only_by_its_coalition(self):
        paused = field_command.reserved_targets(7)
        self.assertEqual(paused,{("Dusk",self.c),("Fallow",self.c)})
        db.operations.delete_one({"_id":self.op["_id"]})
        db.field_requests.insert_one(dict(owner="Dusk",target=self.c,until=28))
        self.assertEqual(field_command.reserved_targets(21),{("Dusk",self.c)})
        self.assertFalse(field_command.reserved_targets(28))
        self.assertFalse(db.field_requests.find_one())

    def test_relief_eta_uses_slowest_unit(self):
        units={"fast":{"movement_speed":2},"slow":{"movement_speed":.5}}
        land={pid:{} for pid in self.graph}
        self.assertEqual(field_command.arrival({"fast":1,"slow":1},units,[self.a,self.c],land),2)

    def test_unsupplied_march_rejoins_camp(self):
        m=self.march()
        self.assertIsNone(field_command.reconsider(m,self.graph,self.units,[],set(),short=True))
        self.assertFalse(m["attack"])
        self.assertEqual(m["operation"],self.op["_id"])
        self.assertEqual(m["route"],[self.a])
        self.assertEqual(db.field_requests.find_one()["reason"],"No supplied route")
