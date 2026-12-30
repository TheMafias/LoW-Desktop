"""Feudal actions in disposable ranked campaigns."""
import tempfile
import unittest
from datetime import date

from app import create_app
from game.crown import enthrone, review_crown
from game.diplomacy import change, treaty
from game.engine import collect_taxes
from game.fealty import council, Realm, succession
from game.player import PLAYER_ID
from game.storage import db


class FealtyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(tmp.name)
        app.config.update(TESTING=True,WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Oaths","marches","rowan","standard")
        self.client = app.test_client()
        self.client.get(ticket,follow_redirects=True)

    def house(self,key):
        return db.houses.find_one({"id":key})

    def play(self,key):
        db.houses.update_many({},{"owner_id":None})
        db.houses.update_one({"id":key},{"owner_id":PLAYER_ID})

    def post(self,action,**fields):
        result = self.client.post("/api/fealty/"+action,data=fields)
        self.assertEqual(result.status_code,200)
        return result.json["messages"][0]

    def panel(self):
        text = self.client.get("/map?panel=diplomacy").text
        self.assertIn('data-section="Fealty"',text)
        return text

    def test_warden_removal_scope_and_protection(self):
        from game.strategy import remember
        realm=Realm(7)
        old=realm.houses["fen"]
        candidate=realm.houses["briar"]
        local,hostile=[v for v in realm.vassals(old) if v!=candidate][:2]
        friend,outsider=[v for v in realm.active if v["region"]!=old["region"] and v!=realm.king][:2]
        for v in (local,hostile,friend,outsider):
            db.recollections.update_one({"_id":v["id"]},{"events":[]},upsert=True)
            db.house_relations.update_one({"house":v["name"],"target_house":old["name"]},{"relation":"neutral"},upsert=True)
        remember(friend["name"],old["name"],"Help",40,7)
        remember(hostile["name"],old["name"],"Grievance",-40,7)
        realm.appoint(candidate)
        def losses(v):
            return [e["impact"] for e in db.recollections.find_one({"_id":v["id"]})["events"]
                    if e["event"].startswith("Removed title") and e["other"]==realm.king["name"]]
        self.assertEqual(losses(local),[-15])
        self.assertEqual(losses(friend),[-20])
        self.assertEqual(losses(hostile),[])
        self.assertEqual(losses(outsider),[])
        self.assertEqual(candidate["office_until"],7+156*7)
        with self.assertRaisesRegex(ValueError,"protected"):
            realm.appoint(old)

    def test_grant_territory(self):
        self.play("briar")
        seat = self.house("briar")["capital_province_id"]
        self.assertIn("capital",self.post("grant-land",target="fen",pid=seat))
        towns = list(db.province_details.find({"house":"Briar"}))
        pid = next(p["id"] for p in towns if p["id"]!=seat)
        self.assertNotIn("Grant territory",self.client.get("/api/realm?panel=province&province="+pid).text)
        total = sum(sum(p["units"].values()) for p in towns)
        self.assertIn("belongs to Fen",self.post("grant-land",target="fen",pid=pid))
        self.assertEqual(db.province_details.find_one({"id":pid})["house"],"Fen")
        self.assertEqual(sum(sum(p["units"].values()) for p in db.province_details.find({"house":"Briar"})),total)

    def test_royal_judgment(self):
        from game.diplomacy import peace
        from game.edicts import pending_decree
        from game.justice import fatigue
        change("Fen","Rowan","war",0,reason="revolt",aggressor="Fen")
        peace("Rowan","Fen",14,winner="Rowan")
        self.assertGreater(fatigue(self.house("fen"),14),0)
        order = pending_decree()
        self.assertIn("prison",order["choices"])
        self.assertIn("remove-briar",order["choices"])
        self.assertIn("imprisoned",self.post("sentence-prison",**order["fields"]))
        self.assertFalse(db.judgments.find_one())
        from game.dynasty import head, month
        from game.calendar import EPOCH
        family = db.dynasties.find_one({"_id":"fen"})
        self.assertNotEqual(head(family,month(EPOCH))["id"],family["ruler"])
        self.assertEqual(head(family,month(EPOCH)+24)["id"],family["ruler"])

    def test_domain_and_instability(self):
        from game.economy import administration,stability_factors
        from game.treasury import tax_due
        towns = [dict(house="Briar",tax_rate=20) for _ in range(5)]
        administration(towns,[self.house("briar")])
        self.assertEqual(stability_factors(towns[0])["Oversized domain"],-16)
        for stability,gold in ((0,200),(-25,150),(-50,100)):
            self.assertEqual(tax_due(dict(towns[0],stability=stability),1000,0)[1],gold)

    def test_royal_sentences(self):
        from game.diplomacy import peace
        from game.edicts import pending_decree
        for week,choice in enumerate(["fine","pardon","abdicate","execute"],1):
            with self.subTest(choice=choice):
                turn = week*364
                previous = self.house("fen")["ruler_id"]
                change("Fen","Rowan","war",turn-14,reason="revolt",aggressor="Fen")
                peace("Rowan","Fen",turn,winner="Rowan")
                self.post("sentence-"+choice,**pending_decree()["fields"])
                self.assertIsNone(db.judgments.find_one())
                if choice=="fine":
                    self.assertEqual(self.house("fen")["treasury"],250)
                    self.assertEqual(self.house("rowan")["treasury"],750)
                if choice in ("abdicate","execute"):
                    f = db.dynasties.find_one({"_id":"fen"})
                    self.assertNotEqual(f["ruler"],previous)
                    self.assertTrue(f["people"][previous]["retired" if choice=="abdicate" else "died"])

    def test_ai_crown_pardons(self):
        from game.diplomacy import peace
        self.play("briar")
        db.strategies.update_one({"_id":"rowan"},{"traits":{"compassion":90}},upsert=True)
        change("Fen","Rowan","war",0,reason="revolt",aggressor="Fen")
        self.assertIn("pardoned",peace("Rowan","Fen",14,winner="Rowan"))
        self.assertIsNone(db.judgments.find_one())

    def test_founder_ages(self):
        from game.dynasty import age,month
        from game.calendar import EPOCH
        for h in db.houses.find():
            f = db.dynasties.find_one({"_id":h["id"]})
            years = age(f["people"][f["ruler"]],month(EPOCH))
            self.assertGreaterEqual(years,35 if h.get("royal") else 25 if h.get("rank")=="Warden" else 18)
            self.assertLessEqual(years,75)
            for person in f["people"].values():
                for parent in person["parents"]:
                    self.assertGreaterEqual(age(f["people"][parent],person["born"]),18)

    def test_crown_seizure(self):
        from game.diplomacy import peace
        from game.edicts import pending_decree
        change("Fen","Rowan","war",0,reason="revolt",aggressor="Fen")
        peace("Rowan","Fen",14,winner="Rowan")
        order = pending_decree()
        key = next(k for k in order["choices"] if k.startswith("seize-"))
        self.assertIn("belongs to Rowan",self.post("sentence-"+key,**order["fields"]))
        self.assertEqual(db.province_details.find_one({"id":key[6:]})["house"],"Rowan")

    def test_obligations_and_weekly_taxes(self):
        self.assertIn("direct liege",self.post("terms",target="briar",rate=30))
        self.assertIn("25%",self.post("terms",target="fen",rate=25))
        self.assertIn("binding",self.post("terms",target="fen",rate=30))
        self.play("fen")
        self.assertIn("25% tax",self.panel())
        self.post("terms",target="briar",rate=10)
        db.province_details.update_many({},{"tax_rate":10,"tax_base_remaining":520000})
        db.houses.update_many({},{"court":{}})
        collect_taxes(date(1001,1,7))
        self.assertEqual(self.house("briar")["treasury"],770)
        self.assertEqual(self.house("fen")["treasury"],500+570-142)
        self.assertEqual(sum(h["treasury"]-500 for h in db.houses.find()),10900)

    def test_service_and_victory_tip_an_office_petition(self):
        self.play("briar")
        db.houses.update_one({"id":"briar"},{"allegiance":70})
        db.houses.update_one({"id":"fen"},{"allegiance":60})
        self.assertIn("Compete for wardenship",self.panel())
        start = self.house("briar")["treasury"]
        self.assertIn("royal favor",self.post("campaign",method="favor"))
        self.assertIn("quarter",self.post("campaign",method="favor"))
        self.assertEqual(self.house("briar")["treasury"],start-75)
        self.post("petition",kind="office")
        self.assertFalse(Realm(7).petition_review(self.house("briar"))["approve"])
        db.battles.insert_one(dict(turn=7,attacker="Ash",defender="Briar",won=False))
        review=Realm(7).petition_review(self.house("briar"))
        self.assertEqual(review["claim"]["score"],14)
        self.assertFalse(review["approve"])
        db.houses.update_one({"id":"fen"},{"allegiance":48})
        self.assertTrue(Realm(7).petition_review(self.house("briar"))["approve"])
        council(7)
        self.assertEqual(self.house("briar")["rank"],"Warden")

    def test_agitation_is_local_and_expires(self):
        from game.contests import campaign, challenge, YEAR
        from game.edicts import obeys
        self.play("fen")
        db.houses.update_one({"id":"gale"},{"allegiance":47,"outlook":"Pragmatic"})
        realm=Realm(7)
        actor=realm.houses["fen"]
        with self.assertRaises(ValueError):
            campaign(realm,actor,"canvass",set())
        self.assertTrue(obeys(self.house("gale"),realm.king,{},7))
        campaign(realm,actor,"canvass",{"Gale"})
        self.assertEqual(self.house("gale")["allegiance"],41)
        self.assertFalse(obeys(self.house("gale"),realm.king,{},14))
        self.assertTrue(obeys(self.house("gale"),realm.king,{},7+YEAR))
        self.assertFalse(challenge(actor,realm.king,7+YEAR))
        self.assertFalse(challenge(dict(actor,ruler_id="successor"),realm.king,14))

    def test_ai_political_interference(self):
        from unittest.mock import patch
        from game.contests import mobilize
        self.play("rowan")
        realm=Realm(91)
        h=realm.houses["fen"]
        plan=dict(ruler=h["ruler_id"],rank="Warden",ambitions=["Lead the kingdom"],
                  readiness={"support":80},traits={"honor":50})
        with patch("random.Random.randrange",return_value=1):
            self.assertIn("undermined",mobilize(realm,h,plan,set()))
        self.assertEqual(self.house("rowan")["legitimacy"],69)
        self.assertFalse(mobilize(realm,h,plan,set()))

    def test_repeated_offensives_and_success(self):
        from game.contests import lessons
        from game.diplomacy import peace
        traits = dict(patience=80,vengefulness=20)
        for week in (1,10):
            change("Briar","Ash","war",week*7,aggressor="Briar",reason="land")
            peace("Briar","Ash",(week+2)*7)
        h=self.house("briar")
        self.assertNotIn("campaign_results",self.house("ash"))
        lesson=lessons(h,traits,91)["Ash"]
        self.assertTrue(lesson["recover"])
        revenge=lessons(h,dict(traits,vengefulness=98),91)["Ash"]
        self.assertFalse(revenge["recover"])
        self.assertLess(revenge["penalty"],lesson["penalty"])
        self.assertFalse(lessons(h,traits,900))
        change("Briar","Ash","war",210,aggressor="Briar",reason="claim")
        peace("Briar","Ash",217,winner="Briar")
        self.assertFalse(lessons(self.house("briar"),traits,224))

    def test_petition_and_replacement(self):
        self.play("briar")
        self.assertIn("Petition the Crown",self.panel())
        self.assertIn("Only the Crown",self.post("appoint",target="briar"))
        self.post("petition",kind="office")
        self.play("rowan")
        self.assertIn("Replace Fen as warden",self.panel())
        self.post("grant",target="briar")
        self.assertEqual(self.house("fen")["overlord_id"],"briar")
        self.assertEqual(self.house("hazel")["overlord_id"],"briar")
        self.assertEqual(self.house("briar")["overlord_id"],"rowan")
        self.assertIn("protected",self.post("appoint",target="fen"))
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(self.house("briar")["rank"],"Warden")
        self.assertEqual(len(list(db.houses.find({"rank":"Warden"}))),6)

    def test_intervention_respects_region(self):
        self.play("fen")
        change("Briar","Hazel","war",0,aggressor="Hazel",reason="land")
        self.assertIn("Impose peace",self.panel())
        self.assertIn("Both houses",self.post("arbitrate",target="briar",enemy="ash"))
        self.post("arbitrate",target="briar",enemy="hazel")
        self.assertEqual(treaty("Briar","Hazel")["relation"],"neutral")

    def test_warden_order_stops_clock_until_answered(self):
        import re
        from game.edicts import pending_decree
        self.play("briar")
        change("Briar","Hazel","war",0,aggressor="Hazel",reason="land")
        realm = Realm(7)
        realm.arbitrate(self.house("fen"),self.house("hazel"),self.house("briar"))
        order = pending_decree()
        self.assertEqual(order["issuer"],"Warden Fen")
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(pending_decree(),order)
        view = re.search(r'data-view="([a-f0-9]+)"',self.client.get("/map").text)[1]
        self.games.configure(auto_pause=False)
        result = self.client.post("/api/clock/week",json=dict(view=view,campaign=self.games.active,turn=0))
        self.assertEqual(result.json["turn"],0)
        self.assertTrue(result.json["pause"])
        prior = self.house("briar")["warden_allegiance"]
        self.client.post(order["endpoint"]+"refuse",data=order["fields"])
        self.assertIsNone(pending_decree())
        self.assertEqual(self.house("briar")["warden_allegiance"],prior-15)
        self.assertEqual(treaty("Briar","Hazel")["relation"],"war")
        self.assertFalse(self.house("rowan").get("defiance"))

    def test_warden_banner_cost_uses_strength(self):
        self.play("fen")
        change("Fen","Ash","war",0,aggressor="Ash",reason="land")
        db.province_details.update_many({},{"units":dict(militia=2)})
        before = self.house("beck")["warden_allegiance"]
        self.post("call",target="briar",enemy="ash")
        self.assertEqual(self.house("beck")["warden_allegiance"],before-5)
        db.province_details.update_many({"house":"Ash"},{"units":dict(militia=1)})
        self.post("call",target="hazel",enemy="ash")
        self.assertEqual(self.house("beck")["warden_allegiance"],before-5)
        db.province_details.update_many({"house":"Ash"},{"units":dict(militia=4)})
        self.post("call",target="brook",enemy="ash")
        self.assertEqual(self.house("beck")["warden_allegiance"],before-5)

    def test_no_automatic_weekly_allegiance_loss(self):
        db.houses.update_one({"id":"fen"},{"allegiance":55})
        for turn in range(7, 365, 7):
            review_crown(turn)
        self.assertEqual(self.house("fen")["allegiance"],65)
        self.assertTrue(self.house("rowan")["royal"])

    def test_royal_defense_calls_minor_lords_across_regions(self):
        from game.edicts import pending_decree
        change("Fen","Rowan","war",0,aggressor="Fen",reason="revolt")
        panel = self.panel()
        self.assertIn("Defend the Crown",panel)
        self.assertIn("Summon against Fen",panel)
        # Briar owes its oath to the rebel. Crow is in a distant region.
        for target in ("briar","crow"):
            self.assertIn("calls",self.post("call",target=target,enemy="fen"))
        self.play("briar")
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(pending_decree()["issuer"], "King of House Rowan")
        self.assertIn("answered",self.post("accept"))
        self.assertEqual(treaty("Briar","Fen")["reason"],"banners")
        council(7)
        self.assertEqual(treaty("Crow","Fen")["reason"],"banners")
        self.assertEqual(self.house("briar")["overlord_id"],"fen")

    def test_royal_call_limits_and_lapsed_order(self):
        from game.edicts import pending_decree
        change("Rowan","Fen","war",0,aggressor="Rowan",reason="land")
        self.assertNotIn("Defend the Crown",self.panel())
        self.assertIn("outside",self.post("call",target="crow",enemy="fen"))
        change("Ash","Rowan","war",0,aggressor="Ash",reason="revolt")
        change("Crow","Ash","neutral",0,truce=28)
        self.assertIn("calls Crow",self.post("call",target="crow",enemy="ash"))
        self.assertIn("hostile",self.post("call",target="fen",enemy="ash"))
        self.post("call",target="briar",enemy="ash")
        self.play("briar")
        change("Ash","Rowan","neutral",7)
        self.assertIsNone(pending_decree())
        council(7)
        self.assertIsNone(self.house("briar")["summons"])
        self.assertNotEqual(treaty("Briar","Ash").get("relation"),"war")

    def test_ai_king_escalates_warden_rebellion(self):
        self.play("fen")
        change("Fen","Rowan","war",0,aggressor="Fen",reason="revolt")
        for week in range(1,6):
            council(7*week)
            supporters = [w["house"] for w in db.house_relations.find({"target_house":"Fen"})
                          if w.get("royal_call")==["rowan",0]]
            if week==2:
                self.assertTrue(any(db.houses.find_one({"name":n})["rank"]=="Warden" for n in supporters))
        self.assertEqual(len(supporters),2)
        self.assertFalse(any((h.get("summons") or {}).get("liege")=="rowan" for h in db.houses.find()))

    def test_ai_king_prefers_attacker_neighbor(self):
        from game.contacts import land_neighbors
        self.play("briar")
        change("Briar","Rowan","war",0,aggressor="Briar",reason="land")
        neighbors = land_neighbors(Realm(0).by_name)["Briar"]
        for turn in (7,14,21):
            council(turn)
        support = [w["house"] for w in db.house_relations.find({"target_house":"Briar"})
                   if w.get("royal_call")==["rowan",0]]
        self.assertEqual(len(support),1)
        self.assertIn(support[0],neighbors)

    def shared_revolt(self):
        from game.conflicts import join
        change("Fen","Rowan","war",0,aggressor="Fen",reason="revolt")
        join("Briar","Fen","Rowan",7)
        join("Ash","Rowan","Fen",7)

    def test_roster_matches_recruitment(self):
        from helpers.units_helper import load_all_units
        from game.orders import RECRUITS_PER_UNIT
        self.assertEqual(RECRUITS_PER_UNIT,100)
        self.assertEqual({u["unit_size"] for u in load_all_units().values()},{100})

    def test_supporter_captures_seat_for_claimant(self):
        from game.crown import royal_capture
        self.shared_revolt()
        royal_capture(self.house("rowan"),"Briar",True,False,14)
        self.assertTrue(self.house("fen")["royal"])
        self.assertFalse(db.war_sides.find_one())
        self.assertFalse(db.house_relations.find_one({"relation":"war"}))

    def test_ai_holdout_and_friends(self):
        from game.diplomacy import peace
        from game.conflicts import join
        self.shared_revolt()
        join("Hazel","Fen","Rowan",7)
        db.strategies.insert_one({"_id":"briar","traits":{"aggression":95},
                                  "views":{"Rowan":{"resentment":90}}})
        result = peace("Rowan","Fen",21)
        self.assertIn("Briar fights on alone",result)
        self.assertEqual(treaty("Briar","Rowan")["relation"],"war")
        self.assertEqual(treaty("Briar","Ash")["relation"],"neutral")
        self.assertEqual(treaty("Hazel","Rowan")["relation"],"neutral")
        for key in ("fen","hazel"):
            self.assertTrue(any(e["event"]=="Rejected our peace treaty"
                                for e in db.recollections.find_one({"_id":key})["events"]))

    def test_shared_front_and_leader_authority(self):
        from game.warfare import front
        from game.conflicts import power_map
        from game.world import military_relation
        self.shared_revolt()
        db.battles.insert_one(dict(turn=14,attacker="Ash",defender="Briar",lost_a=1,lost_d=3,won=True))
        p = power_map()
        view = front("Rowan","Fen",treaty("Rowan","Fen"),14)
        self.assertEqual(view["strength"],p["Rowan"]+p["Ash"])
        self.assertEqual(view["enemy_strength"],p["Fen"]+p["Briar"])
        self.assertEqual(view["score"],14)
        self.assertEqual(military_relation("Briar","Fen"),"vassal")
        self.assertEqual(military_relation("Ash","Rowan"),"ally")
        self.assertEqual(military_relation("Briar","Ash"),"war")
        self.play("briar")
        page = self.panel()
        self.assertIn('data-wars="1"',page)
        self.assertIn("Separate peace",page)
        self.assertIn("Offer surrender",page)
        self.assertFalse(self.client.post("/api/wars/rowan",data={"order":"surrender"}).json.get("retry"))
        self.assertEqual(treaty("Briar","Rowan")["relation"],"neutral")
        self.assertEqual(treaty("Fen","Rowan")["relation"],"war")

    def test_treaty_refusal_after_reload(self):
        from game.diplomacy import peace
        from game.edicts import pending_decree
        self.shared_revolt()
        self.play("briar")
        db.campaign.update_one({"_id":"info"},{"turn":21})
        peace("Fen","Rowan",21)
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        vote = pending_decree()
        self.assertIn("Continue alone",vote["choices"].values())
        self.assertIn("alone",self.post("fight",**vote["fields"]))
        self.assertEqual(treaty("Briar","Rowan")["reason"],"holdout")
        self.assertIsNone(pending_decree())
        self.assertEqual(treaty("Fen","Rowan")["relation"],"neutral")
        self.assertEqual(treaty("Ash","Briar")["relation"],"neutral")
        self.assertFalse(db.war_sides.find_one())
        self.assertTrue(any(e["other"]=="Briar" and e["impact"]<0
                            for e in db.recollections.find_one({"_id":"fen"})["events"]))
        self.games.restore(self.games.active,"quick")
        self.post("sign",**vote["fields"])
        self.assertFalse(db.house_relations.find_one({"relation":"war"}))
        self.assertEqual(treaty("Briar","Rowan")["relation"],"neutral")
        self.assertIsNone(pending_decree())

    def test_warden_defeat_and_white_peace(self):
        from game.diplomacy import peace
        from game.warfare import settle
        self.shared_revolt()
        peace("Fen","Rowan",7)
        self.assertEqual(self.house("fen")["rank"],"Warden")
        self.assertEqual(self.house("fen")["treasury"],500)
        change("Fen","Rowan","war",42,aggressor="Fen",reason="revolt")
        db.houses.update_one({"id":"fen"},{"office_until":999})
        settle("Rowan","Fen",dict(gold=100,tribute=0,provinces=[]),49)
        self.assertEqual(self.house("fen")["rank"],"Warden")
        self.post("sentence-remove-briar",case=db.judgments.find_one()["_id"])
        loser = self.house("fen")
        self.assertEqual(loser["rank"],"Minor lord")
        self.assertEqual(loser["treasury"],400)
        self.assertEqual(self.house("rowan")["treasury"],600)
        self.assertEqual(self.house(loser["overlord_id"])["rank"],"Warden")
        self.assertEqual(len(list(db.houses.find({"rank":"Warden"}))),6)

    def test_royal_loyalty_splits_vassals(self):
        self.play("fen")
        change("Fen","Rowan","war",0,aggressor="Fen",reason="revolt")
        for key,allegiance in (("briar",48),("hazel",95)):
            db.houses.update_one({"id":key},{"warden_allegiance":allegiance,"allegiance":50,"duty":"defend"})
            self.post("call",target=key,enemy="rowan")
        council(7)
        self.assertNotEqual(treaty("Briar","Rowan").get("relation"),"war")
        self.assertEqual(treaty("Hazel","Rowan")["relation"],"war")

    def test_rebel_warden_rallies_region_in_one_council(self):
        from game.edicts import pending_decree
        self.play("briar")
        change("Fen","Rowan","war",0,aggressor="Fen",reason="revolt")
        db.houses.update_many({"overlord_id":"fen"},{"duty":"defend","warden_allegiance":95})
        db.houses.update_one({"id":"briar"},{"warden_allegiance":0})
        db.houses.update_one({"id":"brook"},{"service_until":84})
        change("Beck","Rowan","neutral",0,truce=28)
        council(7)
        self.assertEqual(self.house("briar")["summons"]["liege"], "fen")
        self.assertIn("Rowan", pending_decree()["opponents"])
        self.assertFalse(self.house("brook").get("summons"))
        self.assertFalse(self.house("beck").get("summons"))
        self.assertEqual(self.house("hazel")["service_until"],91)
        self.post("accept")
        self.assertEqual(treaty("Briar","Rowan")["relation"],"war")

    def test_banner_rights_and_refusal(self):
        change("Rowan","Ash","war",0,aggressor="Rowan",reason="land")
        db.houses.update_one({"id":"fen"},{"duty":"defend"})
        self.assertNotIn("Military duty", self.panel())
        self.post("call",target="fen",enemy="ash")
        self.play("fen")
        self.assertIn("calls your banners",self.panel())
        from game.edicts import pending_decree
        call = pending_decree()
        self.assertEqual(call["allies"], ["Rowan"])
        self.assertEqual(call["opponents"], ["Ash"])
        prior = self.house("fen")["allegiance"]
        self.post("refuse")
        self.assertEqual(self.house("fen")["allegiance"],prior-5)
        self.assertNotEqual(treaty("Fen","Ash").get("relation"),"war")

    def test_answer_and_lapsed_call(self):
        self.play("fen")
        change("Fen","Ash","war",0,aggressor="Ash",reason="land")
        for target in ("briar","hazel"):
            self.post("call",target=target,enemy="ash")
        self.play("briar")
        self.post("accept")
        self.assertEqual(treaty("Briar","Ash")["reason"],"banners")
        change("Fen","Ash","neutral",7)
        self.play("hazel")
        self.assertIn("lapsed",self.post("accept"))

    def test_coalitions_removed(self):
        self.play("briar")
        self.assertNotIn("coalition", self.panel().lower())
        for action in ("join","leave","defend"):
            self.assertIn("Unknown feudal order", self.post(action,target="ash"))

    def test_disputed_succession(self):
        succession("rowan",7,True,False)
        self.play("fen")
        self.post("swear")
        self.assertEqual(self.house("rowan")["legitimacy"],43)
        self.assertIn("No open",self.post("challenge"))
        self.play("briar")
        self.assertIn("Contest the throne",self.panel())
        self.post("challenge")
        self.assertEqual(treaty("Briar","Rowan")["reason"],"succession")
        enthrone(self.house("rowan"),self.house("briar"),14)
        self.assertEqual(self.house("fen")["overlord_id"],"briar")
        self.assertEqual(self.house("rowan")["overlord_id"],"fen")
        self.assertEqual(self.house("briar")["legitimacy"],45)

    def test_ai_ruling_and_vacant_office(self):
        self.play("briar")
        self.post("petition",kind="relief")
        db.houses.update_one({"id":"briar"},{"allegiance":70})
        council(7)
        self.assertEqual(self.house("briar")["dues"],15)
        db.province_details.update_many({"house":"Fen"},{"house":"Gale"})
        council(14)
        self.assertEqual(self.house("fen")["rank"],"Minor lord")

    def test_ai_terms_ignore_legacy_membership(self):
        self.play("briar")
        db.houses.update_one({"id":"briar"},{"warden_allegiance":30})
        events = council(91)
        self.assertEqual(self.house("briar")["dues"],15)
        self.assertTrue(any(e[3]=="fealty" for e in events))
        db.province_details.update_many({"house":"Vey"},{"house":"Ash"})
        db.houses.update_one({"id":"briar"},{"coalition":"ash"})
        db.houses.update_one({"id":"fen"},{"coalition":"ash"})
        change("Ash","Fen","war",91,reason="land",aggressor="Ash")
        events = council(98)
        self.assertFalse(any("coalition member" in e[1] for e in events))
        self.assertNotEqual(treaty("Briar","Ash").get("relation"),"war")

    def test_old_oath_recovery_and_history(self):
        self.play("briar")
        db.houses.update_one({"id":"briar"},{"warden_allegiance":0,"allegiance":65,"dues":10})
        db.houses.update_one({"id":"fen"},{"treasury":100})
        council(28)
        council(28)
        v = self.house("briar")
        self.assertEqual(v["warden_allegiance"],5)
        self.assertEqual(v["allegiance"],65)
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(self.house("briar")["warden_allegiance"],5)
        self.assertIn("Regional recovery", self.panel())
        self.assertIn("Natural target", self.panel())

    def test_refusal_waived_for_war_or_hunger(self):
        from game.loyalty import refusal_cost
        v=self.house("briar")
        self.assertEqual(refusal_cost(v),5)
        db.province_details.update_many({"house":"Briar"},{"hunger_weeks":1})
        self.assertEqual(refusal_cost(v),0)
        db.province_details.update_many({"house":"Briar"},{"hunger_weeks":0})
        change("Briar","Ash","war",0,aggressor="Ash",reason="land")
        self.assertEqual(refusal_cost(v),0)

    def test_support_actions_and_cooldowns(self):
        self.play("fen")
        db.houses.update_one({"id":"rowan"},{"defiance":{"briar":0}})
        db.houses.update_one({"id":"briar"},{"warden_allegiance":10})
        for action in ("pardon","fund"):
            self.post("support",target="briar",support=action)
            self.assertIn("no longer",self.post("support",target="briar",support=action))
        self.assertNotIn("briar", self.house("rowan")["defiance"])
        self.assertEqual(self.house("fen")["treasury"],325)
        self.assertEqual(self.house("briar")["warden_allegiance"],25)
        seat = self.house("fen")["capital_province_id"]
        pid = next(p["id"] for p in db.province_details.find({"house":"Fen"}) if p["id"]!=seat)
        db.province_details.update_one({"id":pid},{"former_lord":"Briar"})
        self.post("support",target="briar",support="return_"+pid)
        self.assertEqual(db.province_details.find_one({"id":pid})["house"],"Briar")
        self.assertEqual(self.house("briar")["warden_allegiance"],45)

    def test_defense_reward(self):
        from game.diplomacy import peace
        self.play("fen")
        before=self.house("briar")["warden_allegiance"]
        change("Ash","Briar","war",0,aggressor="Ash",reason="land")
        self.post("support",target="briar",support="protect_ash")
        self.assertEqual(treaty("Fen","Ash")["relation"],"war")
        peace("Briar","Ash",7,winner="Briar")
        self.assertEqual(self.house("briar")["warden_allegiance"],before+15)

    def test_relief_for_starving_low_allegiance_vassal(self):
        self.play("briar")
        db.houses.update_one({"id":"briar"},{"allegiance":0})
        db.province_details.update_many({"house":"Briar"},{"hunger_weeks":2})
        self.post("petition",kind="relief")
        council(7)
        self.assertEqual(self.house("briar")["dues"],15)
        self.assertEqual(self.house("briar")["allegiance"],10)

    def test_manual_relief_requires_delivery(self):
        from game.engine import run_resource_tick
        self.play("fen")
        db.province_details.update_many({"house":"Fen"},{"stockpiles":{"Food":1200,"Mounts":100}})
        db.province_details.update_many({"house":"Briar"},{"hunger_weeks":3,"stockpiles":{"Food":0}})
        before=self.house("briar")["warden_allegiance"]
        self.assertIn("Relief sent", self.post("support",target="briar",support="relief"))
        trip=db.caravans.find_one({"aid":True})
        stock=db.province_details.find_one({"id":trip["origin"]})["stockpiles"]
        self.assertEqual((stock["Food"],stock["Mounts"]),(1050,50))
        self.assertEqual(self.house("briar")["warden_allegiance"],before)
        db.caravans.update_one({"_id":trip["_id"]},{"step":len(trip["path"])-2})
        run_resource_tick()
        self.assertEqual(self.house("briar")["warden_allegiance"],before+10)

    def test_denial_scales_with_hardship(self):
        self.play("briar")
        self.post("petition",kind="relief")
        self.play("rowan")
        before=self.house("briar")["allegiance"]
        self.post("deny",target="briar")
        self.assertEqual(self.house("briar")["allegiance"],before-3)
        db.houses.update_one({"id":"briar"},{"petition":{"kind":"relief","due":28}})
        db.province_details.update_many({"house":"Briar"},{"hunger_weeks":1})
        self.post("deny",target="briar")
        self.assertEqual(self.house("briar")["allegiance"],before-11)

    def test_political_memories_affect_player_target(self):
        from game.loyalty import forecast
        from game.strategy import remember
        self.play("briar")
        db.recollections.update_one({"_id":"briar"},{"events":[]},upsert=True)
        db.house_relations.update_one({"house":"Briar","target_house":"Fen"},{"relation":"neutral"},upsert=True)
        remember("Briar","Fen","Old insult",-45,0)
        result=forecast(self.house("briar"),self.house("fen"),{},0)
        self.assertLess(result["factors"]["Opinion of warden"],0)
