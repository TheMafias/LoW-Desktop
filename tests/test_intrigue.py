"""Exercise political decisions and weekly reviews in isolated campaigns."""
import re
import tempfile
import unittest

from app import create_app
from game.bonds import bond
from game.intrigue import advance_intrigue
from game.storage import db


class CourtFixture(unittest.TestCase):
    def setUp(self):
        from legacy_marches import legacy_map
        legacy_map(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(tmp.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Court", "marches", "rowan", "standard")
        self.client = app.test_client()
        self.client.get(ticket, follow_redirects=True)

    def family(self, name="rowan"):
        return db.dynasties.find_one({"_id":name})

    def act(self, action, member="5", **args):
        response = self.client.post("/api/intrigue/rowan/" + action,
                                    data=dict(member=member, ruler="1", **args))
        self.assertEqual(response.status_code, 200)
        return response.json["messages"][0]

    def week(self, t):
        db.campaign.update_one({}, {"turn": t})
        return advance_intrigue(t)

    def plot(self):
        for i in range(7, 43, 7):
            self.week(i)
        self.assertEqual(self.family()["plot"]["leader"], "5")

class IntrigueTests(CourtFixture):
    def test_plots_disabled_after_reload(self):
        from game.bulletin import publish, bulletin
        db.dynasties.update_one({"_id":"rowan"},dict(
            plot=dict(leader="5",kind="claim",due=14,start=0),
            scheme=dict(kind="inquire",target="5",due=7), bonds={"1:5":-50}))
        db.dynasties.update_one({"_id":"arden"},dict(
            scheme=dict(kind="subvert",target="5",due=7),plot=dict(kind="theft",leader="2",due=7)))
        publish([("alert","Someone is plotting to take control.",None,"intrigue"),
                 ("news","Marriage accepted",None,"dynasty")])
        self.games.open(self.games.active)
        self.assertFalse(self.family()["plot"])
        self.assertFalse(self.family()["scheme"])
        self.assertFalse(self.family("arden")["scheme"])
        self.assertEqual([e["message"] for e in bulletin()["events"] if not e["read"]],["Marriage accepted"])
        for action in ("expose","inquire","subvert","settle"):
            self.assertIn("disabled",self.act(action))
        for t in range(7,140,7):
            self.week(t)
        self.assertFalse(any(f.get("plot") for f in db.dynasties.find()))
        self.assertFalse(db.battles.find_one({"rebellion":True}))
        page = self.client.get("/api/realm?panel=intrigue").text
        self.assertNotIn('data-section="Plots"',page)
        self.assertNotIn("Back a claimant",page)
        self.assertIn("Prepare a claim",page)

    def test_bonds_and_authority(self):
        self.assertEqual(self.client.post("/api/intrigue/vey/gift", data=dict(member="5",ruler="1")).status_code, 403)
        self.client.post("/api/dynasty/rowan/name_heir", data=dict(member="5",ruler="1"))
        f = self.family()
        self.assertEqual(bond(f, "3", "1"), -26)
        self.assertEqual(bond(f, "5", "3"), -30)
        self.act("mediate", other="3")
        self.assertIn("already", self.act("sway"))
        self.week(7)
        self.week(14)
        self.assertEqual(bond(self.family(), "3","5"), -5)
        self.assertFalse(self.family()["scheme"])
        self.act("gift")
        self.assertIn("28 days",self.act("gift"))
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],425)

class DormantPlotRules(CourtFixture):
    """Retain coverage for the archived rules independently of live campaigns."""
    def setUp(self):
        from unittest.mock import patch
        feature = patch("game.intrigue.HOUSE_PLOTS",True)
        feature.start()
        self.addCleanup(feature.stop)
        super().setUp()

    def test_investigation_and_restore(self):
        self.plot()
        self.assertIn("Gather evidence", self.client.get("/api/realm?panel=intrigue").text)
        self.assertIn("no longer available", self.act("expose"))
        self.act("inquire")
        self.week(49)
        self.assertFalse(self.family()["plot"]["evidence"])
        self.week(56)
        self.assertTrue(self.family()["plot"]["evidence"])
        self.act("expose")
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.week(63)
        self.assertFalse(self.family()["plot"])
        self.assertFalse(self.family()["scheme"])
        self.assertFalse(db.battles.find_one())

    def test_sway_and_settlement(self):
        self.plot()
        self.act("sway")
        self.week(49)
        self.week(56)
        self.assertFalse(self.family()["plot"])
        self.assertIn("Loyalty", self.client.get("/api/realm?panel=intrigue").text)

    def test_rebellion_repelled_once(self):
        self.plot()
        for i in range(49, 100, 7):
            self.week(i)
        self.assertEqual(len(list(db.battles.find({"rebellion":True}))), 1)
        self.assertEqual(self.family()["ruler"],"1")
        self.assertTrue(self.family()["people"]["5"]["retired"])
        self.assertFalse(self.family()["plot"])

    def test_rebellion_takes_crown_with_clock_pause(self):
        self.plot()
        db.province_details.update_one({"id":"p4"},{"units":{}})
        db.campaign.update_one({},{"turn":83})
        page = self.client.get("/map")
        token = re.search(r'data-view="([a-f0-9]+)"',page.text)[1]
        response = self.client.post("/api/clock/week", json=dict(turn=83,view=token,campaign=self.games.active))
        self.assertTrue(response.json["pause"])
        self.assertEqual(self.family()["ruler"],"5")
        self.assertEqual(self.family()["reigns"][0]["reason"], "was deposed")
        self.assertFalse(self.family()["plot"])
        self.assertEqual(len(list(db.province_details.find({"house":"Rowan"}))),4)
        self.assertTrue(db.battles.find_one()["won"])

    def test_unrest_theft_and_insufficient_funds(self):
        db.province_details.update_many({"house":"Rowan"},{"tax_rate":100,"stockpiles":{"Food":-10}})
        db.dynasties.update_one({"_id":"rowan"},{"bonds":{"1:2":-50}})
        self.week(7)
        self.assertEqual(self.family()["plot"]["kind"],"theft")
        db.houses.update_one({"id":"rowan"},{"treasury":90})
        self.assertIn("requires", self.act("settle","2"))
        self.assertTrue(self.family()["plot"])
        self.week(35)
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],0)
        self.assertFalse(self.family()["plot"])
        theft = db.gold_books.find_one({"_id":"rowan"})["entries"][0]
        self.assertIn("Embezzlement", theft["label"])
        self.assertEqual(theft["amount"], -90)

    def test_enemy_claimant(self):
        self.client.post("/houses/arden/declare-war")
        self.assertIn("Back claimant", self.client.get("/api/realm?panel=intrigue").text)
        self.act("subvert","2",enemy="arden")
        self.week(7)
        self.week(14)
        self.assertEqual(self.family("arden")["plot"]["sponsor"],"Rowan")
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],350)


    def test_settlement_and_deadline(self):
        self.plot()
        self.assertIn("Threat to the throne", self.client.get("/api/realm?panel=province&province=p4").text)
        self.week(70)
        self.assertNotIn("Gather evidence", self.client.get("/api/realm?panel=intrigue").text)
        self.assertIn("cannot help", self.act("inquire"))
        self.assertIn("settlement", self.act("settle"))
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],300)
        self.week(84)
        self.assertFalse(db.battles.find_one())
        self.assertFalse(self.family()["plot"])

    def test_foreign_operation_ends_with_peace(self):
        from game.diplomacy import peace
        self.client.post("/houses/arden/declare-war")
        self.act("subvert","2",enemy="arden")
        self.week(7)
        peace("Rowan","Arden",7)
        self.week(14)
        self.assertFalse(self.family()["scheme"])
        self.assertFalse(self.family("arden").get("plot"))
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],350)
