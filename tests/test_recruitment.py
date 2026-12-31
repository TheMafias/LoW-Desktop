from tests.support import GameTest
from game import conflicts, envoys
from game.diplomacy import declare_war, treaty
from game.fealty import Realm
from game.storage import db
from game.war_needs import assessment


class Recruitment(GameTest):
    scenario = "two_mass"

    def setUp(self):
        super().setUp()
        realm = Realm(0)
        declare_war(realm.by_name["Dusk"],realm.king,0,"revolt")
        self.warden = next(h["name"] for h in realm.active if h["rank"]=="Warden"
                           and h["name"]!="Dusk" and realm.vassals(h))
        conflicts.join(self.warden,"Rowan","Dusk",7)
        conflicts.join("Fallow","Dusk","Rowan",7)
        self.realm = Realm(14)
        self.lord = self.realm.by_name[self.warden]
        self.enemy = self.realm.by_name["Dusk"]
        self.guest = next(v for v in self.realm.vassals(self.lord) if self.realm.may_join(v,self.enemy))

    def test_secondary_banners_share_war(self):
        r = self.realm
        self.assertFalse(conflicts.recruiting_front(treaty(self.warden,"Fallow")))
        war = treaty(self.warden,"Dusk")
        self.assertTrue(conflicts.recruiting_front(war))
        self.assertIsNot(assessment(r,war),assessment(r,treaty("Rowan","Dusk")))
        r.call(self.lord,self.guest,self.enemy,{})
        name = self.guest["name"]
        with self.assertRaises(ValueError):
            envoys.send("Rowan",name,"assist",dict(third="Dusk"),14)
        r.answer(self.guest,True)
        self.assertIn(name,conflicts.sides("Rowan","Dusk",treaty("Rowan","Dusk"))[0])
        self.assertEqual(treaty(name,"Fallow")["conflict"],war["conflict"])
        self.assertFalse(conflicts.can_support(name,"Dusk","Rowan",21))

    def test_secondary_envoy_and_refusal(self):
        name = self.guest["name"]
        envoys.send(self.warden,name,"assist",dict(third="Dusk"),14)
        row = db.envoys.find_one({"recipient":name})
        envoys.decide(row,False,21)
        db.envoys.delete_one({"_id":row["_id"]})
        self.assertFalse(conflicts.can_invite(name,"Rowan","Dusk",28))
        self.assertNotEqual(treaty(name,"Dusk").get("relation"),"war")

    def test_crown_can_reinforce_after_two_calls(self):
        for name in ("Willow","Amble"):
            if name!=self.warden:
                conflicts.join(name,"Rowan","Dusk",14)
        for name in conflicts.sides("Rowan","Dusk",treaty("Rowan","Dusk"))[0][1:3]:
            db.house_relations.update_one({"house":name,"target_house":"Dusk"},{"royal_call":["rowan",0]})
        r = Realm(21)
        from unittest.mock import patch
        with patch("game.war_needs.assessment") as get:
            needs = get.return_value
            needs.rank.side_effect = lambda rows: rows
            needs.scores = {v["name"]:10 for v in r.active}
            self.assertIsNotNone(r.royal_reinforcement(treaty("Rowan","Dusk")))
            needs.scores = {}
            self.assertIsNone(r.royal_reinforcement(treaty("Rowan","Dusk")))

    def test_warden_relays_call_without_direct_contact(self):
        from game import fealty
        from unittest.mock import patch
        from collections import defaultdict
        name = self.guest["name"]
        db.houses.update_one({"name":self.warden},{"owner_id":None})
        db.houses.update_one({"name":name},{"owner_id":None})
        with patch.object(fealty,"circles",return_value=defaultdict(set)), patch.object(
                Realm,"royal_reinforcement",return_value=None), patch(
                "game.war_needs.assessment") as assess, patch.object(
                fealty.war_offers,"choose",return_value={}), patch.object(
                fealty.war_offers,"banner_margin",return_value=100):
            needs = assess.return_value
            needs.required = {"military":100}
            needs.available = {"military":100}
            needs.rank.side_effect = lambda rows: sorted(rows,key=lambda v:v["name"]!=name)
            needs.scores = {name:10}
            fealty.council(21)
            fealty.council(28)
        self.assertIn(name,conflicts.sides("Rowan","Dusk",treaty("Rowan","Dusk"))[0])
        self.assertTrue(treaty(self.warden,"Dusk")["banner_called"])
