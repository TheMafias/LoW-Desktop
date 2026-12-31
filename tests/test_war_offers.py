from tests.support import GameTest
from game import accords, envoys, war_offers
from game.diplomacy import declare_war, treaty
from game.fealty import Realm
from game.storage import db
from game.player import PLAYER_ID


class WarOffers(GameTest):
    scenario="two_mass"

    def setUp(self):
        if self._testMethodName in ("test_neutral_requests_marriage_and_territory","test_marriage_envoy"):
            from unittest.mock import patch
            from game.policies import SETTINGS
            # Keep eligible spouses available for the offer under test.
            with patch.dict(SETTINGS,marriage_chance=0):
                super().setUp()
        else:
            super().setUp()
        self.realm=Realm(0)
        self.king=self.realm.king
        self.lord=self.realm.by_name["Dusk"]
        self.guest=self.realm.by_name["Fallow"]
        self.town=next(p for p in self.realm.towns if p["house"]==self.king["name"])
        declare_war(self.lord,self.king,0,"revolt")
        self.realm=Realm(0)
        self.lord=self.realm.by_name["Dusk"]
        self.guest=self.realm.by_name["Fallow"]
        self.king=self.realm.king

    def test_accept_land_and_gold(self):
        before=accords.house("Fallow")["treasury"]
        self.realm.call(self.lord,self.guest,self.king,dict(amount="10",promise=self.town["id"]))
        self.assertEqual(accords.house("Fallow")["treasury"],before)
        with self.assertRaises(ValueError):
            war_offers.prepare("Dusk","Rose","Rowan",dict(promise=self.town["id"]),0)
        self.realm.answer(self.guest,True)
        self.assertEqual(accords.house("Fallow")["treasury"],before+10)
        self.assertEqual(treaty("Fallow","Rowan")["relation"],"war")
        self.assertEqual(accords.acquire("Dusk","Rowan",self.town,7),"Fallow")
        self.assertEqual(db.promises.find_one({"pid":self.town["id"]})["status"],"fulfilled")

    def test_refuse(self):
        before=accords.house("Dusk")["treasury"]
        self.realm.call(self.lord,self.guest,self.king,dict(amount=15,promise=self.town["id"]))
        self.realm.answer(self.guest,False)
        self.assertFalse(db.promises.find_one({"pid":self.town["id"]}))
        self.assertEqual(accords.house("Dusk")["treasury"],before)
        self.assertNotEqual(treaty("Fallow","Rowan").get("relation"),"war")

    def test_marriage_envoy(self):
        pair=next((n for n in self.realm.by_name if n not in ("Dusk","Rowan")
                   and war_offers.marriage_pair("Dusk",n,0)),None)
        self.assertTrue(pair)
        envoys.send("Dusk",pair,"assist",dict(third="Rowan",wedding="1"),0)
        row=db.envoys.find_one({"recipient":pair})
        self.assertFalse(accords.bond("Dusk",pair))
        envoys.decide(row,True,7)
        self.assertEqual(accords.bond("Dusk",pair)["pact"],"mutual")
        self.assertEqual(treaty(pair,"Rowan")["relation"],"war")

    def test_no_short_payment(self):
        self.realm.call(self.lord,self.guest,self.king,dict(amount=10))
        db.houses.update_one({"name":"Dusk"},{"treasury":0})
        self.assertIn("lapsed",self.realm.answer(self.guest,True))
        self.assertNotEqual(treaty("Fallow","Rowan").get("relation"),"war")

    def test_scoring(self):
        gift=dict(amount=60,good="Food")
        self.assertGreater(war_offers.bonus(gift,{"assessment":{"needs":{"Food":60}}},"Dusk"),
                           war_offers.bonus(gift,{},"Dusk"))
        self.assertGreater(war_offers.bonus(dict(promise="p1"),{"traits":{"ambition":90}},"Dusk"),0)
        self.assertGreater(war_offers.bonus(dict(wedding=True),{},"Dusk"),0)

    def test_resource_ships_only_on_acceptance(self):
        from game.world import build_province_adjacency, simulation_map
        graph=build_province_adjacency(simulation_map())
        towns={p["id"]:p for p in self.realm.towns}
        src,dst=next((s,towns[pid]) for s in towns.values() if s["house"]=="Dusk"
                     for pid in graph[s["id"]] if pid in towns and towns[pid]["house"] not in ("Dusk","Rowan"))
        stock=dict(src["stockpiles"],Food=500,Mounts=500)
        for p in towns.values():
            if p["house"]=="Dusk":
                db.province_details.update_one({"id":p["id"]},{"stockpiles":stock if p==src else {}})
        n=dst["house"]
        envoys.send("Dusk",n,"assist",dict(third="Rowan",amount=50,good="Food"),0)
        self.assertEqual(db.province_details.find_one({"id":src["id"]})["stockpiles"]["Food"],500)
        envoys.decide(db.envoys.find_one({"recipient":n}),True,7)
        self.assertEqual(db.province_details.find_one({"id":src["id"]})["stockpiles"]["Food"],450)
        self.assertTrue(db.caravans.find_one({"sender":"Dusk","receiver":n,"amount":50}))

    def test_player_offer_dialog(self):
        from game.edicts import pending_decree
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":"Dusk"},{"owner_id":PLAYER_ID})
        page=self.client.get("/api/realm?panel=diplomacy")
        self.assertEqual(page.status_code,200)
        self.assertTrue(b"Offer terms for joining" in page.data)
        response=self.client.post("/api/fealty/call",data={"target":self.guest["id"],
            "enemy":self.king["id"],"amount":30,"promise":self.town["id"]})
        self.assertIn("30 Gold",str(response.get_json()))
        db.houses.update_one({"name":"Dusk"},{"owner_id":None})
        db.houses.update_one({"name":"Fallow"},{"owner_id":PLAYER_ID})
        order=pending_decree()
        self.assertEqual(set(order["choices"].values()),{"Join war","Refuse"})
        self.assertIn("30 Gold",order["terms"])
        self.assertIn(self.town["name"],order["terms"])

    def test_ai_prices_by_margin_and_unmet_needs(self):
        from unittest.mock import patch
        self.lord.update(owner_id=None,treasury=500)
        db.houses.update_one({"name":"Dusk"},{"owner_id":None,"treasury":500})
        def choose(margin,value):
            with patch.object(war_offers,"banner_margin",return_value=margin), patch(
                    "game.war_needs.assessment") as assessment:
                assessment.return_value.scores={"Fallow":value}
                return war_offers.choose(self.lord,self.guest,self.king,0,{},realm=self.realm)
        self.assertFalse(choose(0,30))
        self.assertFalse(choose(-41,30))
        self.assertFalse(choose(-6,2))
        self.assertEqual(choose(-2,30)["amount"],20)
        offer=choose(-6,30)
        self.assertEqual(offer["amount"],60)
        self.assertEqual(war_offers.bonus(offer,{},"Dusk"),6)
        with patch.object(war_offers,"choose",return_value=offer):
            self.realm.call(self.lord,self.guest,self.king)
        since=treaty("Dusk","Rowan")["since"]
        def remaining():
            return war_offers.budget(self.lord,self.king,since)[1]
        self.assertEqual(remaining(),40)
        self.realm.answer(self.guest,True)
        self.assertEqual(remaining(),40)
        self.assertEqual(db.war_budgets.find_one({"_id":offer["budget_key"]})["spent"],60)

    def test_ai_reserves_political_terms_for_valuable_allies(self):
        options=war_offers.options
        self.assertEqual(options(18,{},"Dusk",300,0,False),[])
        self.assertEqual(options(10,{},"Dusk",300,0,True),[])
        self.assertEqual(options(18,{},"Dusk",300,0,True),
                         [(160,{"wedding":True}),(220,{"promise":True})])

    def test_contribution_gaps_change_priority(self):
        from game.war_needs import priority
        target=dict(food=100,military=100)
        food=dict(food=120)
        troops=dict(military=80)
        self.assertGreater(priority(target,{},troops),priority(target,{},food))
        self.assertGreater(priority(target,troops,food),priority(target,troops,troops))
        self.assertEqual(priority(target,food,food),0)
        self.assertEqual(priority(target,{},dict(naval=99)),0)

    def test_join_refreshes_estimate_and_deliveries_replace_forecast(self):
        from game.war_needs import assessment
        war=treaty("Dusk","Rowan")
        before=assessment(self.realm,war)
        self.assertIn("Fallow",before.scores)
        self.realm.call(self.lord,self.guest,self.king,{})
        self.realm.answer(self.guest,True)
        after=assessment(self.realm,treaty("Dusk","Rowan"))
        self.assertNotIn("Fallow",after.scores)
        self.assertGreaterEqual(after.available["economic"],before.available["economic"])
        from game.ally_supply import credit
        trip=dict(owner="Fallow",aid_for="Dusk",aid_label="Depot",ships=2)
        for turn in (1,70,90):
            credit(trip,{"Food":60},turn)

        later=assessment(Realm(91),treaty("Dusk","Rowan"))
        self.assertEqual(later.expected["Fallow"]["food"],120)
        self.assertEqual(later.actual["Fallow"]["logistics"],2)
        self.assertEqual(later.actual["Fallow"]["naval"],2)
