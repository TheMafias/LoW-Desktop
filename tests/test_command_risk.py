from tests.test_operations import OperationFixture
from tests import test_field_orders, test_operations
from game import operations
from game import military, command_risk
from game.storage import db


class CommandRisk(OperationFixture):
    march = test_field_orders.FieldOrders.march

    def test_profile_boundaries(self):
        for i, threshold in enumerate([150,130,110,90,75]):
            traits = dict(aggression=i*20,courage=i*20)
            self.assertTrue(command_risk.willing(threshold,100,traits))
            self.assertFalse(command_risk.willing(threshold-1,100,traits))
        self.assertEqual(command_risk.profile({}),("Balanced",110))
        self.assertEqual([command_risk.patience(dict(patience=p)) for p in (34,35,70)],[2,3,4])

    def setup_attack(self):
        db.operations.delete_one({"_id":self.op["_id"]})
        db.province_details.update_one({"id":self.c},{"units":{"militia":180}})
        self.march()

    def column(self):
        return db.unit_movements.find_one({"army_id":"march"}) or {}

    def test_finite_wait(self):
        self.setup_attack()
        for i in range(1,4):
            military.run_unit_movement_tick()
            self.assertEqual(self.column().get("field_wait"),i)
            self.assertEqual(self.column()["current_province_id"],self.a)
        self.assertTrue(db.field_requests.find_one({"owner":"Dusk"}))
        military.run_unit_movement_tick()
        self.assertFalse(self.column().get("field_wait"))

    def test_resumes(self):
        self.setup_attack()
        military.run_unit_movement_tick()
        self.assertTrue(self.column().get("field_wait"))
        db.province_details.update_one({"id":self.c},{"units":{"militia":10}})
        military.run_unit_movement_tick()
        self.assertFalse(self.column().get("field_wait"))

    def test_waiting_army_can_rally(self):
        self.setup_attack()
        military.run_unit_movement_tick()
        net = operations.context()[2]
        def candidates():
            return list(operations.waiting_columns(["Dusk","Fallow"],self.goal,self.a,net,self.units))
        self.assertEqual(len(candidates()),1)
        self.goal["replies"]["Dusk"]="Declined"
        self.assertFalse(candidates())

    def test_no_hold_during_hunger(self):
        self.setup_attack()
        db.province_details.update_one({"id":self.a},{"hunger_weeks":1})
        military.run_unit_movement_tick()
        self.assertFalse(self.column().get("field_wait"))


class Regroup(OperationFixture):
    assemble = test_operations.JointOperation.assemble
    group = test_operations.JointOperation.group
    post = test_operations.JointOperation.post

    def test_joint_hold(self):
        self.assemble()
        db.houses.update_one({"name":"Fallow"},{"owner_id":None})
        db.unit_movements.update_many({"owner_house":"Fallow"},{"owner_id":None})
        db.province_details.update_one({"id":self.c},{"units":{"militia":320}})
        operations.advance(self.group(),self.graph,self.units,set(),set(),[])
        op=operations.lookup("Dusk","Rowan")
        self.assertTrue(op["regrouped"])
        self.assertEqual(op["phase"],"Gathering")
        self.assertEqual(len(self.group()),2)
        self.assertTrue(all(not m["joint"] for m in self.group()))
