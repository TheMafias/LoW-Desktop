from tests.test_operations import OperationFixture
from game import operations as ops
from game.storage import db
from game.player import PLAYER_ID


class AlliedRally(OperationFixture):
    def setUp(self):
        super().setUp()
        self.d=next(p["id"] for p in db.province_details.find({"house":"Rowan"})
                    if p["id"]!=self.c and not p.get("is_sea"))
        self.graph[self.d]={self.b}
        self.graph[self.b].add(self.d)
        db.province_details.update_one({"id":self.d},dict(units={"militia":10},
            formations=[],walls=0,terrain="Plains",buildings=[],buildings_state=[]))

    def issue(self,verb,key=None,target=None):
        return self.client.post(self.url,data=dict(order="operation",operation=verb,
            key=key or self.op["_id"],army="volunteers",since="0",target=target or self.d)).get_json()

    def test_separate_commands(self):
        self.assertIn(b"Lead your own rally",self.client.get("/api/realm?panel=diplomacy").data)
        self.assertIn("retry",self.issue("propose",target=self.c))
        self.assertNotIn("retry",self.issue("propose"))
        other=ops.lookup("Fallow","Rowan")
        self.assertEqual(other["target"],self.d)
        self.assertIn("retry",self.issue("propose"))
        self.assertNotIn("retry",self.issue("join",other["_id"]))
        self.assertIn("retry",self.issue("join"))
        ops.review(7)
        self.assertEqual(len(list(db.military_camps.find())),2)
        self.assertIn("retry",self.issue("cancel"))
        self.assertNotIn("retry",self.issue("cancel",other["_id"]))
        self.assertTrue(ops.lookup("Dusk","Rowan"))
        self.assertFalse(ops.lookup("Fallow","Rowan"))
        self.assertEqual(len(list(db.military_camps.find())),1)

    def test_local_ai_without_shared_goal(self):
        db.house_relations.update_one({"house":"Dusk","target_house":"Rowan"},{"campaign_goal":None})
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        for pid,n in ((self.a,"Dusk"),(self.b,"Fallow")):
            db.strategies.update_one({"_id":self.houses[n]["id"]},dict(emergency=False,
                assessment=dict(towns={pid:dict(guard=dict(stability=90,target=50),
                stock={"Food":5000},targets={},production={},use={},first={})})),upsert=True)
        ops.review(21)
        other=ops.lookup("Fallow","Rowan")
        self.assertTrue(other)
        self.assertEqual(other["target"],self.d)
        self.assertEqual({m["owner_house"] for m in ops.columns(other,self.units)},{"Dusk","Fallow"})
        ops.review(28)
        self.assertTrue(ops.lookup("Fallow","Rowan"))

    def test_late_member_keeps_rally_after_priority_changes(self):
        db.house_relations.update_one({"house":"Fallow","target_house":"Rowan"},{"since":14})
        self.assertNotIn("retry",self.issue("propose"))
        other=ops.lookup("Fallow","Rowan")
        self.assertEqual(other["since"],14)
        ops.recall("Dusk","Rowan")
        db.house_relations.update_one({"house":"Dusk","target_house":"Rowan"},
                                       {"campaign_goal":dict(self.goal,target=self.d)})
        ops.review(21)
        self.assertEqual(ops.lookup("Fallow","Rowan")["_id"],other["_id"])
        self.assertFalse(ops.lookup("Dusk","Rowan"))
        self.assertNotIn("retry",self.issue("cancel",other["_id"]))
