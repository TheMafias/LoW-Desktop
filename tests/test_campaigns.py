from pathlib import Path
import tempfile
import os
import unittest
from unittest.mock import patch

from app import create_app
from game.storage import db
from game.world import build_province_adjacency
from game.campaigns import inspect_save
from test_desktop import TICKS


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(db.close)
        self.launch()

    def launch(self):
        app, ticket = create_app(self.data)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.client = app.test_client()
        self.assertEqual(self.client.get(ticket, follow_redirects=True).status_code, 200)

    def start(self, name="West", house="rowan"):
        result = self.client.post("/campaign/new", data=dict(
            name=name, scenario="marches", house=house, supplies="standard"))
        self.assertEqual(result.location, "/map")
        return self.games.active

    def test_terrain_upgrade_once(self):
        from game.scenarios import terrain_yields
        self.games.new("Terrain", "sound", "rowan", "standard")
        cid = self.games.active
        original = db.province_details.find_one()
        key = {"id":original["id"]}
        old = {"Food":90, "Mounts":85, "Wood":110, "Stone":65}
        db.province_details.update_one(key, dict(vegetation=90, rockiness=10, richness=old))
        db.campaign.update_one({"_id":"info"}, {"terrain_contrast":False})
        expected = terrain_yields(old,90,10)
        self.assertEqual(expected["Wood"],150)
        self.assertEqual(expected["Stone"],45)
        for _ in range(2):
            self.games.open(cid)
            town = db.province_details.find_one(key)
            self.assertEqual(town["richness"],expected)
            self.assertEqual(town["base_food_richness"],expected["Food"])
            self.assertEqual(town["base_mounts_richness"],expected["Mounts"])
            self.assertEqual(town["stockpiles"],original["stockpiles"])

        # A v0.1.9 campaign already has the first terrain adjustment.
        intermediate = dict(Food=89, Mounts=80, Wood=130, Stone=55)
        db.province_details.update_one(key, {"richness":intermediate})
        db.campaign.update_one({"_id":"info"}, {"terrain_contrast":True})
        self.games.open(cid)
        self.assertEqual(db.province_details.find_one(key)["richness"], expected)

    def test_new_campaign_and_switch(self):
        self.assertEqual(self.client.get("/map").location, "/")
        one = self.start()
        self.assertEqual(len(list(db.province_details.find())), 109)
        self.assertEqual(len(build_province_adjacency(db.map_data.find_one())["p5"]), 4)
        for path in ["/", "/map", "/province/p4", "/houses/rowan", "/menu/settings",
                     "/menu/new", "/menu/save", "/menu/load", "/menu/quickload"]:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        db.houses.update_one({"id":"rowan"}, {"treasury":101})
        two = self.start("East", "vey")
        self.assertNotEqual(one, two)
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"], 500)
        self.assertEqual(db.houses.find_one({"owner_id":"local-player"})["id"], "vey")
        self.assertEqual(self.client.post("/api/map-data", headers={"X-Campaign":one}, json={}).status_code,409)
        self.client.post("/campaign/load", data={"id":one})
        db.close()
        self.launch()
        self.assertEqual(self.games.active, one)
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],101)

    def test_checkpoints_rollback_and_recovery(self):
        cid = self.start()
        self.client.post("/campaign/manual",data=dict(id=cid,name="Founding"))
        manual = self.games.saves(cid)[0]["slot"]
        for turn in range(1,5):
            self.client.post("/admin/ticks",data={"ticks":TICKS})
            self.assertEqual(db.campaign.find_one()["turn"], turn * 7, list(db.tick_jobs.find())[-1])
        self.assertEqual(sorted(s["turn"] for s in self.games.saves(cid)), [0,14,21,28])
        self.client.post("/campaign/quick",data=dict(id=cid))
        self.client.post("/campaign/load",data=dict(id=cid,slot=manual))
        self.assertEqual(db.campaign.find_one()["turn"], 0)
        self.assertEqual(inspect_save(self.games.path(cid,"previous"))["turn"], 28)
        self.games.restore(cid,"previous")
        self.assertEqual(db.campaign.find_one()["turn"], 28)
        db.close()
        self.games.path(cid).write_bytes(b"damaged")
        self.launch()
        self.assertIsNone(self.games.active)
        self.assertIn(b"damaged",self.client.get("/menu/load").data)
        self.games.restore(cid,"quick")
        self.assertEqual(db.campaign.find_one()["turn"],28)
        self.assertTrue(list(self.games.path(cid).parent.glob("*.damaged")))

    def test_invalid_save_and_settings(self):
        cid = self.start()
        self.client.post("/campaign/settings", data={})
        self.client.post("/admin/ticks",data={"ticks":["season"]})
        self.assertEqual(self.games.saves(cid), [])
        self.games.path(cid,"quick").write_bytes(b"broken")
        self.client.post("/campaign/load",data=dict(id=cid,slot="quick"))
        self.assertEqual(db.campaign.find_one()["turn"],7)
        with self.assertRaises(ValueError):
            self.games.restore(cid,"../current")
        with self.assertRaises(ValueError):
            self.games.new("WEST","blank",None,"standard")
        db.close()
        self.launch()
        self.assertFalse(self.games.options["autosave"])

    def test_legacy_copy_only_once(self):
        original = self.data / "world.sqlite3"
        db.open(original)
        db.houses.insert_one({"name":"Elm"})
        db.close()
        before = original.read_bytes()
        self.launch()
        self.assertEqual(self.games.active,"original")
        db.houses.update_one({},{"name":"Oak"})
        db.close()
        self.launch()
        self.assertEqual(db.houses.find_one()["name"],"Oak")
        self.assertEqual(original.read_bytes(),before)

    def test_interrupted_restore_reopens_live_world(self):
        cid = self.start()
        self.games.save("quick")
        db.houses.update_one({"id":"rowan"}, {"treasury":123})
        replace = os.replace

        def fail_live(src, dest):
            if dest == self.games.path(cid):
                raise PermissionError("locked")
            return replace(src, dest)

        with patch("game.campaigns.os.replace", side_effect=fail_live), self.assertRaises(PermissionError):
            self.games.restore(cid, "quick")
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],123)

    def test_exit_save_and_crest_isolation(self):
        import io
        cid = self.start()
        self.games.checkpoint_on_exit()
        self.assertFalse(self.games.saves(cid))
        self.client.post("/houses/new", data={"name":"Elm","crest":(io.BytesIO(b"emblem"), "elm.png")})
        url = db.houses.find_one({"id":"elm"})["crest_url"]
        self.games.checkpoint_on_exit()
        self.assertEqual(self.games.saves(cid)[0]["title"],"Exit save")
        self.start("Other")
        self.assertEqual(self.client.get(url).status_code,404)
        self.games.restore(cid,self.games.saves(cid)[0]["slot"])
        self.assertEqual(self.client.get(url).data,b"emblem")
