from collections import Counter, defaultdict
from unittest.mock import patch
from tests.support import GameTest
from game import operations as ops, military, conflicts
from game.diplomacy import declare_war,treaty,change
from game.fealty import Realm
from game.player import PLAYER_ID
from game.storage import db


class OperationFixture(GameTest):
    scenario="two_mass"

    def setUp(self):
        super().setUp()
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":"Fallow"},{"owner_id":PLAYER_ID})
        r=Realm(0)
        self.king=r.king
        declare_war(r.by_name["Dusk"],self.king,0,"revolt")
        conflicts.join("Fallow","Dusk","Rowan",0)
        self.units=ops.load_all_units()
        self.houses=r.by_name
        self.url="/api/wars/"+self.king["id"]
        self.a,self.b,self.c=[next(p["id"] for p in r.towns if p["house"]==name)
                              for name in ("Dusk","Fallow","Rowan")]
        a,b,c=self.a,self.b,self.c
        self.graph={a:{b,c},b:{a},c:{a}}
        for pid in (a,b,c):
            db.province_details.update_one({"id":pid},dict(units={"militia":20 if pid==c else 200},
                formations=[],walls=0,terrain="Plains",buildings=[],buildings_state=[],stockpiles={"Food":5000}))
        db.province_details.update_one({"id":b},{"formations":[dict(id="volunteers",name="Volunteers",
            owner_house="Fallow",force={"militia":100},homes={"militia":[b]*100})]})
        self.goal=dict(target=c,turn=0,kind="Capture",replies={})
        db.house_relations.update_one({"house":"Dusk","target_house":"Rowan"},{"campaign_goal":self.goal})
        self.op=dict(leader="Dusk",enemy="Rowan",target=c,path=[a,c],since=0,started=0,
            deadline=26*7,phase="Gathering",fraction=.75,declined=[],reason="Waiting")
        self.op["_id"]=db.operations.insert_one(self.op)
        for module in (military,ops):
            m=patch.object(module,"build_province_adjacency",return_value=self.graph)
            m.start()
            self.addCleanup(m.stop)


class JointOperation(OperationFixture):
    def post(self,verb):
        return self.client.post(self.url,data=dict(order="operation",operation=verb,key=self.op["_id"],
            army="volunteers",since=0,target=self.c)).get_json()

    def group(self):
        return ops.columns(self.op,self.units)

    def assemble(self):
        self.assertTrue(ops.dispatch(self.op,self.houses["Dusk"],self.a,{"militia":100},
                                     ([self.a],{}),self.graph))
        self.assertNotIn("retry",self.post("join"))
        ops.review(7)
        self.assertEqual(ops.lookup("Dusk","Rowan")["phase"],"Gathering")
        for _ in range(5):
            military.run_unit_movement_tick()
        self.assertEqual(len(self.group()),2)
        for army in self.group():
            self.assertEqual(army["current_province_id"],self.a)
            db.army_supply.update_one({"_id":army["army_id"]},dict(stores={"Food":300}),upsert=True)
        ops.review(42)
        self.assertEqual(ops.lookup("Dusk","Rowan")["phase"],"Advancing")

    def test_joint_battle(self):
        self.assemble()
        for _ in range(5):
            military.run_unit_movement_tick()
        reports=list(db.battles.find({"province":self.c}))
        self.assertEqual(len(reports),1)
        self.assertEqual(set(reports[0]["attackers"]),{"Dusk","Fallow"})
        self.assertEqual(reports[0]["attacking"]["militia"],200)
        self.assertFalse(self.group())

    def test_shared_siege(self):
        self.assemble()
        db.province_details.update_one({"id":self.c},{"walls":1})
        for _ in range(5):
            military.run_unit_movement_tick()
        siege=db.province_details.find_one({"id":self.c})["siege"]
        self.assertEqual(set(siege["members"].values()),{"Dusk","Fallow"})

    def test_player_controls_only_own_army(self):
        view=self.client.get("/api/realm?panel=diplomacy")
        self.assertTrue(b"Join rally" in view.data)
        self.assertTrue(self.post("cancel")["retry"])
        self.assertNotIn("retry",self.post("join"))
        self.assertTrue(self.post("join")["retry"])
        self.assertEqual(self.group()[0]["owner_house"],"Fallow")
        self.assertEqual(db.province_details.find_one({"id":self.b})["units"]["militia"],100)
        self.assertNotIn("retry",self.post("withdraw"))
        self.assertFalse(self.group())
        self.assertEqual(db.province_details.find_one({"id":self.b})["units"]["militia"],200)
        self.assertTrue(ops.lookup("Dusk","Rowan"))

    def test_decline_and_cancel_on_peace(self):
        self.assertNotIn("retry",self.post("withdraw"))
        self.assertIn("Fallow",ops.lookup("Dusk","Rowan")["declined"])
        db.house_relations.update_one({"house":"Dusk","target_house":"Rowan"},{"campaign_goal":None})
        ops.review(7)
        self.assertFalse(ops.lookup("Dusk","Rowan"))

    def test_scouts_and_personality(self):
        self.assertLess(ops.threshold({"aggression":100}),ops.threshold({"aggression":0}))
        moving=[dict(owner_house=n,operation=self.op["_id"],current_province_id=self.a) for n in ("Fallow","Dusk")]
        priorities,guards=defaultdict(Counter),defaultdict(set)
        land={i:db.province_details.find_one({"id":i}) for i in self.graph}
        ops.intelligence(land,{},moving,priorities,guards)
        self.assertFalse(guards)
        ops.intelligence(land,self.graph,moving,priorities,guards)
        self.assertIn(self.c,guards["Rowan"])
        self.assertGreater(priorities["Rowan"][self.a],0)


    def test_rally_relocation(self):
        houses,plans,net,_=ops.context()
        net.graph={self.a:{self.b,self.c},self.b:{self.a,self.c},self.c:{self.a,self.b}}
        net.land={pid:net.land[pid] for pid in net.graph}
        net.threats.add(self.a)
        self.assertTrue(ops.change_site(self.op,[],["Dusk","Fallow"],net,self.units))
        self.assertEqual(self.op["path"],[self.b,self.c])

    def test_leader_proposes_and_recalls(self):
        db.operations.delete_one({"_id":self.op["_id"]})
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":"Dusk"},{"owner_id":PLAYER_ID})
        self.assertNotIn("retry",self.post("propose"))
        self.assertTrue(ops.lookup("Dusk","Rowan"))
        result=self.client.post(self.url,data=dict(order="objective",since="0",objective=""))
        self.assertNotIn("retry",result.get_json())
        self.assertFalse(ops.lookup("Dusk","Rowan"))

    def test_withdrawing_during_advance_stops_joint_attack(self):
        self.assemble()
        self.assertNotIn("retry",self.post("withdraw"))
        military.run_unit_movement_tick()
        self.assertFalse(self.group())
        self.assertFalse(db.battles.find_one({"province":self.c}))
        town=db.province_details.find_one({"id":self.a})
        self.assertEqual(town["units"]["militia"],200)
        self.assertEqual(sum(r["count"] for r in town["foreign_units"] if r["owner_house"]=="Fallow"),100)

    def test_defenders_grow_too_strong(self):
        self.assemble()
        db.province_details.update_one({"id":self.c},{"units":{"militia":1000}})
        military.run_unit_movement_tick()
        self.assertFalse(self.group())
        self.assertFalse(ops.lookup("Dusk","Rowan"))
