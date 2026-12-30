"""Family events and decisions run on disposable campaign databases."""
from datetime import date
import tempfile
import unittest

from app import create_app
from game.calendar import EPOCH
from game.combat import defense_bonus
from game.dynasty import advance_families, ensure_families, head, month, succession
from game.storage import db


class DynastyTests(unittest.TestCase):
    def setUp(self):
        from legacy_marches import legacy_map
        legacy_map(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(directory.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Lineage", "marches", "rowan", "standard")
        self.client = app.test_client()
        self.client.get(ticket, follow_redirects=True)

    def family(self):
        return db.dynasties.find_one({"_id": "rowan"})

    def house(self):
        return db.houses.find_one({"id": "rowan"})

    def decide(self, action, member="", **args):
        args.setdefault("ruler", self.family()["ruler"])
        response = self.client.post("/api/dynasty/rowan/" + action, data=dict(member=member, **args))
        self.assertEqual(response.status_code, 200)
        return response.json["messages"][0]

    def test_ownership_initialization_and_checkpoint(self):
        self.assertEqual(len(list(db.dynasties.find())), 8)
        self.assertEqual(self.client.post("/api/dynasty/vey/rename", data=dict(
            member="1", ruler="1", name="Outsider")).status_code, 403)
        self.assertIn("Read only", self.client.get("/api/realm?panel=family&court=vey").text)
        self.assertNotIn("Arrange marriage", self.client.get("/api/realm?panel=family&court=vey").text)
        self.decide("rename", "1", name="Marian")
        self.games.save("quick")
        self.decide("rename", "1", name="Anwen")
        self.games.restore(self.games.active, "quick")
        self.assertEqual(self.house()["ruler_name"], "Marian")
        db.dynasties.delete_one({"_id":"vey"})
        ensure_families()
        self.assertEqual(len(list(db.dynasties.find())), 8)
        self.assertEqual(self.house()["ruler_name"], "Marian")

    def test_marriage_birth_education_and_offices(self):
        self.decide("marry", "4", match="Flint")
        self.assertEqual(self.house()["treasury"], 500)
        self.decide("marry", "3", match="Flint")
        self.decide("marry", "3", match="Hart")
        self.assertEqual(self.house()["treasury"], 400)
        self.assertEqual(self.family()["people"]["6"]["spouse"], "3")
        old = defense_bonus(self.house(), {"id":"p4"})
        self.decide("office", "6", post="marshal")
        self.assertEqual(defense_bonus(self.house(), {"id":"p4"}), old+9)
        self.decide("office", "6", post="steward")
        self.assertNotIn("marshal", self.family()["offices"])
        self.decide("educate", "4", skill="martial")
        before = self.family()["people"]["4"]["skills"]["martial"]
        advance_families(date(1000, 7, 1))
        self.assertEqual(self.family()["people"]["4"]["skills"]["martial"], before+1)
        events = advance_families(date(1000, 11, 1))
        self.assertTrue(any("was born" in text for _,text,_ in events))
        self.assertEqual(self.family()["people"]["7"]["parents"], ["3","6"])
        self.assertEqual(succession(self.family()), ["3","7","4","5"])
        self.assertFalse(advance_families(date(1000, 11, 1)))

    def test_seniority_designation_and_regency(self):
        self.decide("law", law="senior")
        self.assertEqual(succession(self.family())[0], "5")
        self.decide("name_heir", "2")
        self.assertIsNone(self.family()["choice"])
        self.decide("name_heir", "4")
        self.decide("abdicate", "4")
        family = self.family()
        self.assertEqual(family["ruler"], "4")
        self.assertNotEqual(head(family, month(EPOCH))["id"], "4")
        self.assertNotIn("1", succession(family))
        self.assertIn("regency", self.client.get("/api/realm?panel=succession").text.lower())
        self.assertIn("changed", self.decide("abdicate", "5", ruler="1"))
        self.decide("abdicate", "5")
        self.assertEqual(self.family()["ruler"], "4")
        advance_families(date(1000,7,1))
        self.assertEqual(head(self.family(), month(date(1000,7,1)))["id"], "4")
        self.assertEqual(self.house()["treasury"], 500)
        self.assertEqual(len(list(db.province_details.find({"house":"Rowan"}))), 4)

    def test_monthly_death_last_relative_and_continuity(self):
        f = self.family()
        for p in f["people"].values():
            p["lifespan"] = 1
        db.dynasties.update_one({"_id":"rowan"}, f)
        db.campaign.update_one({}, {"turn":30})
        page = self.client.get("/map")
        import re
        view = re.search(r'data-view="([a-f0-9]+)"',page.text)[1]
        response = self.client.post("/api/clock/week", json=dict(view=view, campaign=self.games.active, turn=30))
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.json["pause"])
        self.assertTrue(any("inherited" in s for s in response.json["notices"]))
        self.assertEqual(self.family()["people"]["6"]["branch"], "Distant cousin")
        self.assertEqual(self.family()["ruler"], "6")
        self.assertEqual(len(self.family()["reigns"]), 2)
        self.assertIn("Distant cousin", self.client.get("/api/realm?panel=family").text)


    def test_custom_house_establishes_durable_court(self):
        self.games.new("Frontier", "blank", None, "standard")
        self.assertIn("Create a house", self.client.get("/api/realm?panel=dynasty").text)
        result = self.client.post("/houses/new", data={"name":"Briar", "play_as":"on"})
        self.assertEqual(result.status_code, 302)
        first = db.dynasties.find_one({"_id":"briar"})
        self.assertIsNotNone(first)
        self.games.open(self.games.active)
        self.assertEqual(first, db.dynasties.find_one({"_id":"briar"}))
        self.assertIn("House Briar", self.client.get("/map?panel=dynasty&court=briar").text)

    def test_rival_court_and_descendants(self):
        advance_families(date(1000,2,1))
        family = db.dynasties.find_one({"_id":"arden"})
        self.assertEqual(len(family["offices"]), 3)
        self.assertEqual(db.houses.find_one({"id":"arden"})["treasury"], 400)
        for m in range(3,13):
            advance_families(date(1000,m,1))
        family = db.dynasties.find_one({"_id":"arden"})
        self.assertEqual(len(family["people"]), 7)
        self.assertEqual(self.house()["treasury"], 500)
        self.assertIn("Children", self.client.get("/api/realm?panel=family&court=arden").text)
