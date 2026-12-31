from types import SimpleNamespace
from unittest.mock import patch
from tests.test_operations import OperationFixture
from game import envoys, war_offers, war_recruitment as recruitment, accords, conflicts
from game.diplomacy import treaty
from game.fealty import Realm
from game.storage import db
from game.player import PLAYER_ID


class Recruitment(OperationFixture):
    def setUp(self):
        super().setUp()
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":"Dusk"},{"treasury":1000})
        db.houses.update_one({"name":"Fallow"},{"treasury":0})
        self.realm=Realm(0)
        self.war=treaty("Fallow","Rowan")
        self.needs=SimpleNamespace(scores={"Rose":12},required={"military":100},available={"military":40})

    def offer(self):
        h=self.realm.by_name
        with patch("game.war_needs.assessment",return_value=self.needs):
            return war_offers.choose(h["Fallow"],h["Rose"],h["Rowan"],0,{},
                    realm=self.realm,envoy=True,margin=-6)

    def test_sponsor(self):
        offer=self.offer()
        self.assertEqual(offer["funded_by"],"Dusk")
        before=accords.house("Rose")["treasury"]
        envoys.send("Fallow","Rose","assist",dict(offer,third="Rowan"),0,sponsored=True)
        self.assertEqual(accords.house("Dusk")["treasury"],1000)
        def remaining():
            return war_offers.budget(self.realm.by_name["Dusk"],self.realm.king,0)[1]
        self.assertEqual(remaining(),140)
        row=db.envoys.find_one({"recipient":"Rose"})
        envoys.decide(row,True,7)
        db.envoys.delete_one({"_id":row["_id"]})
        self.assertEqual(accords.house("Dusk")["treasury"],940)
        self.assertEqual(accords.house("Fallow")["treasury"],0)
        self.assertEqual(accords.house("Rose")["treasury"],before+60)
        self.assertEqual(remaining(),140)
        self.assertTrue(conflicts.comrades("Rose","Dusk"))

    def test_player_funds_protected(self):
        db.houses.update_one({"name":"Dusk"},{"owner_id":PLAYER_ID})
        self.realm=Realm(0)
        offer=self.offer()
        envoys.send("Fallow","Rose","assist",dict(offer,third="Rowan"),0,sponsored=True)
        self.assertFalse(db.envoys.find_one({"recipient":"Rose"}))
        r=db.envoys.find_one({"kind":"sponsorship"})
        self.assertEqual(r["recipient"],"Dusk")
        self.assertEqual(accords.house("Dusk")["treasury"],1000)
        envoys.action(self.realm.by_name["Dusk"],dict(key=r["_id"],kind="accept"),7)
        invitation=db.envoys.find_one({"recipient":"Rose"})
        self.assertTrue(invitation["approved"])
        envoys.decide(invitation,False,14)
        self.assertEqual(accords.house("Dusk")["treasury"],1000)

    def test_shared_contact_and_opinion(self):
        houses=self.realm.by_name
        plans={h:{} for h in houses}
        plans["Dusk"]={"views":{"Rose":{}}}
        plans["Rose"]={"views":{"Rowan":{"opinion":-85}}}
        choice=recruitment.recruit("Fallow",self.war,houses,plans,
                {"Fallow":100,"Rowan":100},self.realm,self.needs,0)
        self.assertEqual(choice[:2],("Rose","assist"))
        self.assertNotIn("views",plans["Fallow"])

    def test_military_pressure(self):
        score=recruitment.priority
        self.assertGreater(score(4,.9,-10,30,{},10),score(4,0,-10,30,{},10))
        self.assertGreater(score(4,.9,-10,30,{},10),score(4,.9,-10,30,{},30))

    def test_mutual_both_directions(self):
        for pact in ("offensive","defensive","mutual"):
            db.marriages.update_one({"_id":"Dusk|Rose"},dict(pair=["Dusk","Rose"],pact=pact),upsert=True)
            self.assertEqual(envoys.binding("Dusk","Rose","Rowan"),"marriage")
            self.assertEqual(envoys.binding("Rose","Dusk","Rowan"),"marriage")
        envoys.send("Dusk","Stag","marriage",dict(pact="defensive"),0)
        self.assertEqual(db.envoys.find_one({"recipient":"Stag"})["pact"],"mutual")
