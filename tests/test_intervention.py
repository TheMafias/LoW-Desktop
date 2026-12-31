from unittest.mock import patch
from tests.support import GameTest
from game import accords, conflicts, envoys, intervention
from game.diplomacy import declare_war, treaty
from game.fealty import Realm
from game.player import PLAYER_ID
from game.storage import db


class Intervention(GameTest):
    scenario = "two_mass"

    def setUp(self):
        if self._testMethodName in ("test_neutral_requests_marriage_and_territory","test_marriage_envoy"):
            from unittest.mock import patch
            from game.policies import SETTINGS
            # Keep eligible spouses available for the offer under test.
            with patch.dict(SETTINGS,marriage_chance=0):
                super().setUp()
        else:
            super().setUp()
        r = Realm(0)
        declare_war(r.by_name["Dusk"],r.king,0,"revolt")
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        self.houses = {h["name"]:h for h in db.houses.find()}
        self.guest = "Fallow"
        self.gold = accords.house("Fallow")["treasury"]

    def act(self, opinion, vengeance):
        plans = {n:{} for n in self.houses}
        plans[self.guest] = dict(diplomacy=True,views={"Rose":{"opinion":opinion}},
                                 traits={"vengefulness":vengeance})
        intervention.review(7,self.houses,plans,{n:100 for n in self.houses})

    def test_enemy_of_secondary_participant(self):
        conflicts.join("Rose","Dusk","Rowan",0)
        self.act(-70,5)
        self.assertNotEqual(treaty("Fallow","Dusk").get("relation"),"war")
        self.act(-70,100)
        self.assertTrue(conflicts.comrades("Fallow","Rowan"))
        self.assertEqual(treaty("Fallow","Rose")["relation"],"war")
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold)

    def test_volunteer_requests_then_joins(self):
        conflicts.join("Rose","Dusk","Rowan",0)
        # A distant rebellion carries a 10-point penalty for Fallow.
        self.act(-55,50)
        self.assertFalse(db.envoys.find_one({"kind":"intervention"}))
        self.assertFalse(conflicts.comrades("Fallow","Rowan"))
        self.act(-67,50)
        row = db.envoys.find_one({"kind":"intervention"})
        self.assertEqual(row["recipient"],"Rowan")
        self.assertGreater(row["amount"],0)
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold)
        self.assertFalse(conflicts.can_invite("Fallow","Dusk","Rowan",7))
        with patch("game.war_needs.assessment") as assess:
            assess.return_value.required = {"military":100}
            assess.return_value.available = {"military":100}
            assess.return_value.scores = {"Fallow":30}
            envoys.review(14)
        self.assertTrue(conflicts.comrades("Fallow","Rowan"))
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold+row["amount"])
        self.assertFalse(db.envoys.find_one({"kind":"intervention"}))

    def test_refusal_and_expiry(self):
        for name in ("Fallow","Rose"):
            intervention.propose(name,"Rowan","Dusk",{"amount":10},7)
        before = accords.house("Rowan")["treasury"]
        row = db.envoys.find_one({"actor":"Fallow"})
        envoys.action(self.houses["Rowan"],{"kind":"reject","key":row["_id"]},14)
        envoys.review(35)
        self.assertFalse(db.envoys.find_one({"kind":"intervention"}))
        self.assertEqual(accords.house("Rowan")["treasury"],before)
        self.assertFalse(conflicts.comrades("Rose","Rowan"))
        self.assertFalse(conflicts.comrades("Fallow","Rowan"))

    def test_player_terms_and_stale_payment(self):
        form = dict(kind="intervention",target="Dusk",third="Rowan",amount=20)
        envoys.action(self.houses["Fallow"],form,7)
        row = db.envoys.find_one({"actor":"Fallow"})
        db.houses.update_one({"name":"Dusk"},{"treasury":0})
        with self.assertRaises(ValueError):
            envoys.decide(row,True,14)
        self.assertFalse(conflicts.comrades("Fallow","Dusk"))
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold)

    def test_protect_player_and_existing_war(self):
        conflicts.join("Rose","Dusk","Rowan",0)
        self.houses["Fallow"]["owner_id"] = PLAYER_ID
        self.act(-100,100)
        self.assertFalse(conflicts.comrades("Fallow","Rowan"))
        intervention.propose("Fallow","Dusk","Rowan",{"amount":10},7)
        conflicts.join("Fallow","Rowan","Dusk",7)
        envoys.review(14)
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold)
        self.assertFalse(db.envoys.find_one({"kind":"intervention"}))

    def test_player_requests_payment_from_leader(self):
        db.houses.update_one({"name":"Fallow"},{"owner_id":PLAYER_ID})
        pid = self.houses["Dusk"]["capital_province_id"]
        page = self.client.get("/api/realm?panel=province&province="+pid)
        self.assertTrue(b"Offer to join Dusk against Rowan for terms" in page.data)
        response = self.client.post("/api/envoys",data=dict(kind="intervention",
            target="Dusk",third="Rowan",amount="10",good="Gold"))
        self.assertIn("offered to join",str(response.get_json()))
        row = db.envoys.find_one({"actor":"Fallow"})
        db.houses.update_one({"name":"Fallow"},{"owner_id":None})
        db.houses.update_one({"name":"Dusk"},{"owner_id":PLAYER_ID})
        guest = self.houses["Fallow"]["capital_province_id"]
        page = self.client.get("/api/realm?panel=province&province="+guest)
        self.assertTrue(b"Fallow will join Dusk against Rowan" in page.data)
        self.client.post("/api/envoys",data=dict(kind="accept",key=row["_id"]))
        self.assertTrue(conflicts.comrades("Fallow","Dusk"))
        self.assertEqual(accords.house("Fallow")["treasury"],self.gold+10)

    def test_neutral_requests_marriage_and_territory(self):
        from game import war_offers
        n = next(n for n in self.houses if n not in ("Dusk","Rowan")
                 and war_offers.marriage_pair("Dusk",n,7))
        town = db.province_details.find_one({"house":"Rowan","is_sea":False})
        intervention.propose(n,"Dusk","Rowan",dict(wedding=True,promise=town["id"]),7)
        self.assertFalse(accords.bond("Dusk",n))
        self.assertFalse(db.promises.find_one({"pid":town["id"]}))
        envoys.decide(db.envoys.find_one({"actor":n}),True,14)
        self.assertEqual(accords.bond("Dusk",n)["pact"],"mutual")
        self.assertEqual(accords.acquire("Dusk","Rowan",town,21),n)

    def test_leader_ships_asked_resources(self):
        from game.world import build_province_adjacency, simulation_map
        graph = build_province_adjacency(simulation_map())
        towns = {p["id"]:p for p in Realm(7).towns}
        src,name = next((p,towns[i]["house"]) for p in towns.values() if p["house"]=="Dusk"
                        for i in graph[p["id"]] if i in towns and towns[i]["house"] not in ("Dusk","Rowan"))
        for p in towns.values():
            if p["house"]=="Dusk":
                stock = dict(Food=500,Mounts=500) if p==src else {}
                db.province_details.update_one({"id":p["id"]},{"stockpiles":stock})
        intervention.propose(name,"Dusk","Rowan",dict(good="Food",amount=50),7)
        envoys.decide(db.envoys.find_one({"actor":name}),True,14)
        self.assertEqual(db.province_details.find_one({"id":src["id"]})["stockpiles"]["Food"],450)
        self.assertTrue(conflicts.comrades(name,"Dusk"))
