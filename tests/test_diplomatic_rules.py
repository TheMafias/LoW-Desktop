import unittest
import test_realm
from game import accords,customs,envoys,conflicts
from game.diplomacy import change,declare_war,peace,treaty
from game.storage import db


class Diplomacy(unittest.TestCase):
    setUp=test_realm.RealmTests.setUp
    post=test_realm.RealmTests.post
    panel=test_realm.RealmTests.panel
    advance=test_realm.RealmTests.advance
    setup_friendly_market=test_realm.RealmTests.setup_friendly_market

    def reactions_to(self, observer, actor):
        key = accords.house(observer)["id"]
        return [r["impact"] for r in (db.recollections.find_one({"_id":key}) or {}).get("events",[])
                if r["other"]==actor]

    def test_warden_offense(self):
        from game.strategy import remember
        db.houses.update_one({"name":"Fen"},{"rank":"Warden"})
        remember("Briar","Fen","Rescue",15,7)
        remember("Vey","Fen","Dispute",-10,7)
        remember("Fen","Ash","One-way goodwill",20,7)
        customs.restrict("Arden","Fen","embargo","",7)
        self.assertEqual(self.reactions_to("Fen","Arden"),[-20])
        self.assertEqual(self.reactions_to("Briar","Arden"),[-10])
        self.assertFalse(self.reactions_to("Vey","Arden"))
        self.assertFalse(self.reactions_to("Ash","Arden"))
        self.assertFalse(self.reactions_to("Rowan","Arden"))

    def test_royal_offense(self):
        from game.strategy import remember
        from game.edicts import settle
        remember("Briar","Rowan","Favor",20,7)
        remember("Ash","Rowan","Dispute",-10,7)
        settle(accords.house("Rowan"),"Arden","Vey",{"answers":{"Arden":"refuse","Vey":"obey"}},7)
        self.assertEqual(self.reactions_to("Rowan","Arden"),[-20])
        self.assertEqual(self.reactions_to("Briar","Arden"),[-10])
        self.assertEqual(self.reactions_to("Vey","Arden"),[-5])
        self.assertFalse(self.reactions_to("Ash","Arden"))
        self.assertFalse(self.reactions_to("Arden","Arden"))

    def test_war_backlash_once(self):
        from game.strategy import remember
        db.houses.update_one({"name":"Fen"},{"rank":"Warden"})
        remember("Rowan","Fen","Favor",10,7)
        change("Briar","Fen","ally",7)
        results=accords.reactions("Arden","Fen","legitimate",turn=7)
        self.assertEqual(results["Rowan"],-10)
        self.assertNotIn("Vey",results)
        accords.backlash("Arden","Fen","legitimate",7)
        self.assertEqual(self.reactions_to("Rowan","Arden"),[-10])
        self.assertEqual(self.reactions_to("Briar","Arden"),[-10])
        self.assertEqual(self.reactions_to("Fen","Arden"),[-20])

    def test_royal_war_preview_and_expired_opinion(self):
        from game.strategy import remember
        remember("Briar","Rowan","Supported us",15,0)
        remember("Vey","Rowan","Old quarrel",-10,0,weeks=1)
        remember("Ash","Rowan","Recent quarrel",-15,21)
        effects=accords.reactions("Arden","Rowan","legitimate",turn=21)
        self.assertEqual(effects["Briar"],-10)
        self.assertEqual(effects["Vey"],-5)
        self.assertNotIn("Ash",effects)
        self.assertNotIn("Arden",effects)
        self.assertFalse(self.reactions_to("Vey","Arden"))
        accords.backlash("Arden","Rowan","legitimate",21)
        self.assertEqual(self.reactions_to("Vey","Arden"),[-5])
        self.assertEqual(self.reactions_to("Rowan","Arden"),[-20])

    def test_rival_requests_voluntary_help_from_ally(self):
        change("Vey","Arden","ally",0)
        change("Vey","Ash","war",7,aggressor="Vey",reason="land")
        db.strategies.update_one({"_id":"vey"},dict(diplomacy=True,views={"Arden":{"opinion":25}}),upsert=True)
        envoys.initiatives(14)
        request=db.envoys.find_one({"actor":"Vey","recipient":"Arden"})
        self.assertEqual((request["third"],request["kind"],request["amount"]),("Ash","assist",0))
        self.assertFalse(conflicts.comrades("Vey","Arden"))
        envoys.decide(request,True,21)
        self.assertTrue(conflicts.comrades("Vey","Arden"))

    def test_direction_and_detour(self):
        places={x:dict(id=x,house=x) for x in "ABCDE"}
        graph=dict(A="BC",B="D",C="E",E="D")
        def route():
            return customs.path(places,graph,{},"A","D","A",{},list(db.restrictions.find()))
        self.assertEqual(route(),list("ABD"))
        customs.restrict("B","A","embargo","",0)
        self.assertEqual(route(),list("ABD"))
        self.assertFalse(customs.direct(places["A"],places["B"],"Wood"))
        customs.restrict("B","A","embargo","",7,True)
        customs.restrict("B","A","transit","",7)
        places["B"]["commercial"]={"exceptions":{"A":{"transit":True}}}
        self.assertEqual(route(),list("ACED"))
        self.assertTrue(customs.direct(places["A"],places["B"],"Wood"))
        customs.restrict("B","A","imports","Wood",7)
        self.assertFalse(customs.direct(places["A"],places["B"],"Wood"))
        self.assertTrue(customs.direct(places["B"],places["A"],"Wood"))
        places["B"]["commercial"]={"trade":False}
        self.assertFalse(customs.direct(places["B"],places["A"],"Food"))

    def test_retired_supplier_requests(self):
        db.purchases.insert_one({"buyer":"Rowan"})
        db.trade_offers.insert_one({"request_id":"former"})
        db.trade_offers.insert_one({"_id":"direct","request":True})
        db.trade_agreements.insert_one({"_id":"signed"})
        self.games.open(self.games.active)
        self.assertFalse(db.purchases.find_one())
        self.assertEqual([o["_id"] for o in db.trade_offers.find()],["direct"])
        self.assertTrue(db.trade_agreements.find_one({"_id":"signed"}))

    def test_justification_clock(self):
        self.post("/api/envoys",kind="restrict",target="Arden",restriction="embargo")
        self.assertIn("retaliation",accords.causes("Arden","Rowan",140))
        self.post("/api/envoys",kind="restrict",target="Arden",restriction="embargo",lift=1)
        self.assertIn("retaliation",accords.causes("Arden","Rowan",90))
        self.assertNotIn("retaliation",accords.causes("Arden","Rowan",91))
        self.assertEqual(db.recollections.find_one({"_id":"arden"})["events"][0]["impact"],-20)
        self.assertEqual([envoys.aid_penalty(500,n) for n in [0,100,250,400,500]],[20,16,10,4,0])

    def test_permission_and_borders(self):
        for p in db.province_details.find({"house":"Rowan"}):
            db.province_details.update_one({"id":p["id"]},{"units":{}})
        guest=dict(unit_id="house_archer",count=1,owner_house="Briar",owner_id=None)
        db.province_details.update_one({"id":"p4"},dict(foreign_units=[guest,guest],units={"house_archer":2}))
        for day in (7,14):
            accords.trespass(day)
        entries=db.recollections.find_one({"_id":"rowan"})["events"]
        self.assertEqual([e["impact"] for e in entries],[-5,-5])
        self.post("/api/envoys",kind="passage",target="Briar")
        accords.trespass(21)
        self.assertNotIn("retaliation",accords.causes("Rowan","Briar",112))

    def test_intervention_and_separate_peace(self):
        declare_war(accords.house("Rowan"),accords.house("Arden"),0,"land")
        conflicts.join("Briar","Arden","Rowan",7)
        self.assertEqual(treaty("Briar","Rowan")["relation"],"war")
        peace("Briar","Rowan",14)
        self.assertEqual(treaty("Briar","Rowan")["relation"],"neutral")
        self.assertEqual(treaty("Rowan","Arden")["relation"],"war")

    def test_marriage_obligations(self):
        from game.dynasty import ensure_families
        ensure_families()
        envoys.marriage("Rowan","Arden","defensive",0)
        self.panel("dynasty")
        self.panel("diplomacy")
        change("Briar","Rowan","war",0,aggressor="Briar",reason="land")
        self.assertEqual(envoys.binding("Rowan","Arden","Briar"),"marriage")
        self.assertNotEqual(treaty("Arden","Briar").get("relation"),"war")
        envoys.decide(dict(actor="Rowan",recipient="Arden",third="Briar",kind="call",since=0),False,7)
        self.assertEqual(accords.bond("Rowan","Arden")["pact"],"political")
        self.assertIn("retaliation",accords.causes("Rowan","Arden",7))

    def test_order_refusal_and_authorization(self):
        db.houses.update_one({"name":"Rowan"},{"royal":True})
        envoys.send("Rowan","Arden","order",dict(third="Briar",restriction="embargo"),0)
        row=db.envoys.find_one()
        envoys.decide(row,False,7)
        self.assertIn("defiance",accords.causes("Rowan","Arden",140))
        envoys.decide(row,True,147)
        self.assertNotIn("defiance",accords.causes("Rowan","Arden",238))
        self.assertTrue(db.restrictions.find_one({"actor":"Arden","target":"Briar"}))
        accords.authorize("Arden","Briar","land","Rowan","Border war",147)
        self.assertEqual(db.recollections.find_one({"_id":"briar"})["events"][0]["impact"],-20)
        declare_war(accords.house("Arden"),accords.house("Briar"),154,"land")
        self.assertEqual(treaty("Arden","Briar")["authority"],"Rowan")

    def test_scope_and_reactions(self):
        houses={h["name"]:h for h in db.houses.find()}
        world=houses,{"Rowan":{"Briar","Vey"}}
        change("Briar","Arden","ally",0)
        self.assertEqual(accords.reactions("Rowan","Arden","land",world=world)["Briar"],-20)
        self.assertNotIn("Briar",accords.reactions("Rowan","Arden","claim",world=world))
        db.strategies.insert_one({"_id":"briar","views":{"Rowan":{"opinion":-1}}})
        self.assertEqual(accords.reactions("Rowan","Arden","claim",world=world)["Briar"],-20)
        houses["Fen"]["royal"]=True
        effects=accords.reactions("Rowan","Arden","land","Fen",world)
        self.assertEqual(effects["Vey"],-5)
        self.assertEqual(effects["Arden"],-35)
        self.assertEqual(effects["Briar"],-20)

    def test_promised_town_in_unoccupied_peace(self):
        from game.warfare import settle
        declare_war(accords.house("Rowan"),accords.house("Arden"),0,"land")
        envoys.send("Rowan","Briar","assist",dict(third="Arden",promise="p5"),0)
        envoys.decide(db.envoys.find_one(),True,7)
        settle("Rowan","Arden",dict(provinces=["p5"],gold=0,tribute=0),14)
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"],"Briar")
        self.assertEqual(db.promises.find_one()["status"],"fulfilled")
        self.assertIn("p5",accords.claims("Arden","Briar","legitimate"))

    def test_marriage_lapses_on_death(self):
        from game.dynasty import ensure_families
        ensure_families()
        envoys.marriage("Rowan","Arden","mutual",0)
        row=accords.bond("Rowan","Arden")
        f=db.dynasties.find_one({"_id":"arden"})
        f["people"][row["people"]["Arden"]]["died"]=123
        db.dynasties.update_one({"_id":"arden"},{"people":f["people"]})
        envoys.review_marriages()
        self.assertFalse(accords.bond("Rowan","Arden"))
        self.assertFalse(db.dynasties.find_one({"_id":"rowan"})["people"][row["people"]["Rowan"]]["spouse"])

    def test_manual_embargo_and_held_cargo(self):
        from game.caravans import save_order,freight_plan
        self.setup_friendly_market("Rowan","Arden")
        customs.restrict("Arden","Rowan","embargo","",0)
        self.assertRaises(ValueError,save_order,"p4","Rowan","p5","Tools",3,once=True)
        customs.restrict("Arden","Rowan","embargo","",7,True)
        save_order("p4","Rowan","p5","Tools",3,once=True)
        shipment=db.caravans.find_one()
        customs.restrict("Arden","Rowan","imports","Tools",7)
        freight_plan(commit=True)
        self.assertEqual(db.caravans.find_one(),shipment)
        customs.restrict("Arden","Rowan","imports","Tools",14,True)
        totals,_,_=freight_plan(commit=True)
        self.assertEqual(totals["p5"]["Tools"],3)
        self.assertIsNone(db.caravans.find_one())

    def test_delivery_based_subsidy(self):
        self.setup_friendly_market("Rowan","Arden")
        from game.caravans import freight_plan
        envoys.ship("Rowan","Arden","Tools",12,7,True,"p5")
        def gifts():
            return [m for m in (db.recollections.find_one({"_id":"arden"}) or {}).get("events",[])
                    if m["event"]=="Delivered assistance"]
        self.assertFalse(gifts())
        freight_plan(commit=True)
        self.assertGreater(gifts()[0]["impact"],0)

    def test_trade_policy_endpoint_and_expiry(self):
        self.post("/api/envoys",kind="policy",town="p4",transit="on")
        town=db.province_details.find_one({"id":"p4"})
        self.assertFalse(customs.permits(town,"Arden","trade"))
        self.assertTrue(customs.permits(town,"Arden","transit"))
        self.post("/api/envoys",kind="policy",town="p4",target="Arden",trade="on")
        self.assertTrue(customs.permits(db.province_details.find_one({"id":"p4"}),"Arden","trade"))
        envoys.send("Arden","Rowan","access",{},0)
        self.assertIn("Accept",self.panel("province","p5"))
        envoys.review(28)
        self.assertFalse(db.envoys.find_one())
        self.assertFalse(db.passages.find_one())

    def occupied_front(self,weeks=2):
        change("Rowan","Arden","war",0,aggressor="Rowan",reason="retaliation")
        conflicts.join("Briar","Rowan","Arden",7)
        db.province_details.update_one({"id":"p5"},dict(house="Rowan",units={"house_archer":3},
            occupation=dict(original="Arden",weeks=weeks),foreign_units=[],siege=None,
            formations=[dict(id="watch",name="Watch",owner_house="Rowan",
                force={"house_archer":3},homes={"house_archer":["p4"]*3})]))

    def test_conquer_beyond_scope(self):
        self.occupied_front(4)
        html=self.panel("province","p5")
        self.assertIn("Conquer beyond war aims",html)
        self.assertIn("Transfer occupation",html)
        response=self.post("/api/envoys",kind="conquer",town="p5")
        self.assertFalse(response.get("retry"),response)
        self.assertIn("−20",response["messages"][0])
        self.assertIsNone(db.province_details.find_one({"id":"p5"})["occupation"])
        memories=db.recollections.find_one({"_id":"arden"})["events"]
        self.assertEqual([e["impact"] for e in memories if e["event"]=="Annexed beyond justification"],[-20])

    def test_occupation_control_and_guard(self):
        from game.siege import review
        self.occupied_front()
        for n in ("Rowan","Arden","Vey"):
            self.assertTrue(self.post("/api/envoys",kind="handover",town="p5",target=n)["retry"])
        response=self.post("/api/envoys",kind="handover",town="p5",target="Briar")
        self.assertFalse(response.get("retry"),response)
        town=lambda:db.province_details.find_one({"id":"p5"})
        self.assertEqual(town()["house"],"Briar")
        self.assertEqual(town()["occupation"]["weeks"],2)
        self.assertEqual(accords.occupation_guard(town()),("Rowan",{"house_archer":3}))
        self.assertFalse(town()["units"])
        self.assertFalse(db.title_history.find_one())
        review([])
        self.assertEqual(town()["occupation"]["weeks"],3)
        accords.handover("Briar","p5","Rowan",14)
        self.assertEqual(town()["units"],{"house_archer":3})
        self.assertFalse(town()["foreign_units"])
        self.assertEqual(town()["formations"][0]["homes"]["house_archer"],["p4"]*3)
        self.assertRaises(ValueError,accords.conquer,"Rowan","p5",14)

    def test_handover_peace_returns_troops(self):
        self.occupied_front()
        accords.handover("Rowan","p5","Briar",14)
        peace("Rowan","Arden",21,forced=True)
        town=db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["house"],"Arden")
        self.assertFalse(town["foreign_units"])
        self.assertIsNone(town["occupation"])
        self.assertEqual(sum(a["id"]=="watch" for p in db.province_details.find({"house":"Rowan"})
                             for a in p.get("formations",[])),1)

    def test_recapture_against_transferred_guard(self):
        from game.combat import battle
        from helpers.units_helper import load_all_units
        self.occupied_front()
        accords.handover("Rowan","p5","Briar",14)
        target=db.province_details.find_one({"id":"p5"})
        won,_=battle(dict(owner_house="Arden",owner_id=None),{"house_footman":30},target,"p2",
                     {"p5":{"p2","p4"},"p2":{"p5"},"p4":{"p5"}},load_all_units())
        self.assertTrue(won)
        self.assertEqual(db.battles.find_one()["defending"],{"house_archer":3})
        self.assertFalse(db.province_details.find_one({"id":"p5"})["foreign_units"])

    def test_recipient_garrison_and_withdrawal(self):
        from game.siege import review
        self.occupied_front()
        db.province_details.update_one({"id":"p5"},{"foreign_units":[
            dict(owner_house="Briar",unit_id="house_footman",count=2,owner_id=None)]})
        accords.handover("Rowan","p5","Briar",14)
        town=db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["units"],{"house_footman":2})
        self.assertEqual(town["foreign_units"][0]["owner_house"],"Rowan")
        self.assertIn("Briar holds the town with 2 units",self.panel("province","p5"))
        db.province_details.update_one({"id":"p5"},{"units":{},"foreign_units":[],"formations":[]})
        review([])
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"],"Arden")

    def test_ai_can_take_unclaimed_transferred_town(self):
        from game.siege import review
        self.occupied_front(3)
        accords.handover("Rowan","p5","Briar",21)
        db.strategies.update_one({"_id":"briar"},{"traits":{"ambition":100}},upsert=True)
        review([])
        town=db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["house"],"Briar")
        self.assertIsNone(town["occupation"])
        self.assertEqual(db.recollections.find_one({"_id":"arden"})["events"][0]["other"],"Briar")
        self.assertEqual(db.recollections.find_one({"_id":"arden"})["events"][0]["impact"],-20)

    def test_military_map_perspectives(self):
        import json
        change("Rowan","Arden","war",0,aggressor="Rowan",reason="land")
        conflicts.join("Briar","Arden","Rowan",7)
        db.marriages.insert_one(dict(pair=["Vey","Arden"],pact="defensive"))
        raw=self.panel("realm").split('id="chart-data" type="application/json">')[1].split('</script>')[0]
        views={p["house"]:p["politics"] for p in json.loads(raw)}
        self.assertEqual(views["Rowan"]["military_strength"], conflicts.power_map()["Rowan"])
        self.assertGreater(views["Rowan"]["unit_count"],0)
        self.assertIn("Arden",views["Rowan"]["military_enemies"])
        self.assertIn("Rowan",views["Arden"]["military_enemies"])
        self.assertIn("Briar",views["Arden"]["military_allies"])
        self.assertIn("Arden",views["Vey"]["military_allies"])
        self.assertNotIn("Vey",views["Arden"]["allies"])
        self.assertNotIn("Vey",views["Rowan"]["military_enemies"])

    def test_promised_occupation_in_peace(self):
        from game.warfare import settle
        self.occupied_front()
        db.promises.insert_one(dict(actor="Rowan",recipient="Briar",enemy="Arden",pid="p5",status="pending"))
        settle("Rowan","Arden",dict(provinces=["p5"],gold=0,tribute=0),21)
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"],"Briar")
        self.assertEqual(db.promises.find_one()["status"],"fulfilled")

    def test_promised_occupation_after_separate_peace(self):
        from game.warfare import settle
        self.occupied_front()
        db.promises.insert_one(dict(actor="Rowan",recipient="Briar",enemy="Arden",pid="p5",status="pending"))
        peace("Briar","Arden",14)
        settle("Rowan","Arden",dict(provinces=["p5"],gold=0,tribute=0),21)
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"],"Rowan")
        envoys.review(28)
        memories=db.recollections.find_one({"_id":"briar"})["events"]
        self.assertTrue(any(e["other"]=="Rowan" and e["impact"]==-50 for e in memories))
