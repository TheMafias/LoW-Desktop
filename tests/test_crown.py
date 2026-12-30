"""Political integration checks using temporary Three Marches campaigns."""
import tempfile
import unittest
from collections import Counter

from app import create_app
from game.calendar import schedule
from game.combat import battle
from game.crown import review_crown
from game.diplomacy import change, declare_war, treaty, war_options
from game.edicts import royal_council
from game.intrigue import advance_intrigue
from game.storage import db
from game.world import build_province_adjacency
from helpers.units_helper import load_all_units


class CrownTests(unittest.TestCase):
    def setUp(self):
        from legacy_marches import legacy_map
        legacy_map(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(tmp.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Politics", "marches", "rowan", "standard")
        self.client = app.test_client()
        self.client.get(ticket, follow_redirects=True)

    def house(self, key):
        return db.houses.find_one({"id": key})

    def play_noble(self):
        self.games.new("Challenger", "marches", "arden", "standard")

    def scheme(self, kind, enemy):
        response = self.client.post("/api/intrigue/arden/" + kind,
                                    data=dict(member="2", ruler="1", enemy=enemy))
        self.assertIn("Due", response.json["messages"][0])
        for turn in (7, 14):
            db.campaign.update_one({}, {"turn": turn})
            advance_intrigue(turn)

    def capture(self):
        adjacency = build_province_adjacency(db.map_data.find_one())
        won, _ = battle({"owner_house": "Arden"}, {"militia": 40},
                        db.province_details.find_one({"id": "p4"}), "p5", adjacency, load_all_units())
        self.assertTrue(won)

    def test_setup_and_removed_petitions(self):
        land = {p["id"]: p["house"] for p in db.province_details.find()}
        self.assertEqual(sorted(Counter(land.values()).values()), [2]*7 + [4])
        self.assertEqual(len(list(db.houses.find({"overlord_id": "rowan"}))), 7)
        graph = build_province_adjacency(db.map_data.find_one())
        self.assertEqual(set(graph), set(land))
        for pid, owner in land.items():
            self.assertTrue(any(land[n] == owner for n in graph[pid]))
        self.assertNotIn("events", schedule(7))
        self.assertNotIn("Decisions", self.client.get("/map").text)
        self.assertEqual(self.client.post("/api/decisions/old").status_code, 404)
        self.assertIn("King "+db.houses.find_one({"royal":True})["ruler_name"], self.client.get("/api/realm?panel=diplomacy").text)

    def test_claim_changes_crown_and_survives_reload(self):
        self.play_noble()
        self.assertEqual(self.client.post("/api/crown/vey/grant").status_code, 403)
        self.client.post("/houses/rowan/declare-war", data=dict(reason="crown"))
        self.assertFalse(treaty("Arden", "Rowan"))
        self.scheme("justify", "rowan")
        self.assertIn("Claim the throne", self.client.get("/houses/rowan").text)
        self.client.post("/houses/rowan/declare-war", data=dict(reason="crown"))
        self.assertEqual(treaty("Rowan", "Arden")["reason"], "crown")
        self.assertFalse(self.house("arden")["claims"])
        self.capture()
        self.games.save("quick")
        self.games.restore(self.games.active, "quick")
        self.assertTrue(self.house("arden")["royal"])
        self.assertEqual(self.house("rowan")["overlord_id"], "arden")
        self.assertEqual(len(list(db.houses.find({"royal": True}))), 1)
        self.assertEqual(treaty("Rowan", "Arden")["relation"], "neutral")

    def test_land_grab_does_not_usurp(self):
        self.play_noble()
        self.client.post("/houses/rowan/declare-war")
        self.assertEqual(treaty("Arden", "Rowan")["reason"], "land")
        self.assertEqual(self.house("arden")["allegiance"], 74)
        self.capture()
        self.assertTrue(self.house("rowan")["royal"])

    def test_ancestral_claim(self):
        self.play_noble()
        self.scheme("justify", "vey")
        self.client.post("/houses/vey/declare-war", data=dict(reason="claim"))
        self.assertEqual(treaty("Arden", "Vey")["reason"], "claim")
        self.assertEqual(self.house("arden")["allegiance"], 74)

    def test_stir_dissent(self):
        self.play_noble()
        self.scheme("agitate", "vey")
        review_crown(14)
        self.assertEqual(self.house("vey")["revolt_due"], 28)
        review_crown(28)
        self.assertEqual(treaty("Vey", "Rowan")["reason"], "revolt")

    def test_patronage_and_coalition(self):
        for key in ("ash", "vey", "fen", "dusk"):
            db.houses.update_one({"id": key}, {"allegiance": 23})
        review_crown(7)
        self.assertEqual(self.house("ash")["revolt_due"], 21)
        for _ in range(2):
            self.client.post("/api/crown/ash/grant")
        self.assertEqual(self.house("rowan")["treasury"], 425)
        self.assertEqual(self.house("ash")["treasury"], 575)
        self.assertIsNone(self.house("ash")["revolt_due"])
        review_crown(21)
        self.assertTrue(self.house("rowan")["royal"])
        for rebel in ("Vey", "Fen", "Dusk"):
            self.assertEqual(treaty("Rowan", rebel)["reason"], "revolt")

    def rule(self, action, first="Arden", second="Fen", since=0):
        return self.client.post("/api/crown/wars/" + action, data=dict(
            first=first, second=second, since=since))

    def test_royal_truce_and_outsiders(self):
        declare_war(self.house("arden"), self.house("fen"), 0, "land")
        self.assertIn("Order peace", self.client.get("/api/realm?panel=diplomacy").text)
        self.rule("peace")
        self.assertEqual(treaty("Arden", "Fen")["relation"], "neutral")
        self.assertEqual(self.house("gale")["allegiance"], 63)
        self.assertEqual(self.house("ash")["allegiance"], 50)  # Outside both local circles
        self.assertEqual(self.house("briar")["allegiance"], 60)
        self.rule("peace")
        self.assertEqual(self.house("gale")["allegiance"], 63)

    def test_refusal_justifies_only_the_refuser(self):
        declare_war(self.house("vey"), self.house("arden"), 0, "land")
        self.rule("peace", second="Vey")
        king = self.house("rowan")
        self.assertIn("defiance", war_options(king, self.house("vey")))
        self.assertNotIn("defiance", war_options(king, self.house("arden")))
        self.assertIn("Enforcement of authority", self.client.get("/api/realm?panel=diplomacy").text)
        self.assertEqual(treaty("Vey", "Arden")["relation"], "war")
        self.client.post("/houses/vey/declare-war", data={"reason": "defiance"})
        self.assertEqual(treaty("Rowan", "Vey")["reason"], "defiance")
        self.assertFalse(self.house("rowan")["defiance"])
        self.assertEqual(self.house("briar")["allegiance"], 60)

    def test_support_with_allies_and_no_troops(self):
        change("Ash", "Arden", "ally", 0)
        change("Briar", "Arden", "ally", 0)
        change("Gale", "Fen", "ally", 0)
        declare_war(self.house("arden"), self.house("fen"), 0, "land")
        self.assertIn("Arden +10", self.client.get("/api/realm?panel=diplomacy").text)
        self.rule("back")
        self.rule("back", first="Fen", second="Arden")
        self.assertEqual(treaty("Fen", "Arden")["authority"], "Rowan")
        self.assertEqual(self.house("arden")["allegiance"], 84)
        self.assertEqual(self.house("ash")["allegiance"], 50)  # A distant alliance alone is insufficient
        self.assertEqual(self.house("briar")["allegiance"], 65)
        self.assertEqual(self.house("gale")["allegiance"], 55)
        self.assertFalse(treaty("Rowan", "Fen"))
        self.assertFalse(db.unit_movements.find_one())

    def test_authorize_before_war(self):
        self.rule("authorize")
        self.rule("authorize", first="Fen", second="Arden")
        self.assertIn("writ", war_options(self.house("arden"), self.house("fen")))
        self.assertNotIn("writ", war_options(self.house("fen"), self.house("arden")))
        declare_war(self.house("arden"), self.house("fen"), 1, "writ")
        self.assertEqual(self.house("arden")["allegiance"], 84)
        self.assertFalse(self.house("arden")["writs"])

    def test_noble_can_answer_and_reload(self):
        self.play_noble()
        declare_war(self.house("arden"), self.house("fen"), 0, "land")
        self.assertEqual(self.rule("back").status_code, 403)
        db.campaign.update_one({}, {"turn": 14})
        royal_council(14)
        self.assertIn("Refuse the king", self.client.get("/api/realm?panel=diplomacy").text)
        self.assertEqual(self.rule("obey", first="Fen", second="Arden").status_code, 403)
        self.games.save("quick")
        self.rule("obey")
        self.assertEqual(treaty("Fen", "Arden")["relation"], "neutral")
        self.games.restore(self.games.active, "quick")
        self.rule("refuse")
        royal_council(21)
        self.assertEqual(treaty("Rowan", "Arden")["reason"], "defiance")
        self.games.restore(self.games.active, "quick")
        royal_council(21)
        self.assertEqual(treaty("Arden","Fen")["edict"]["answers"]["Arden"], "pending")
