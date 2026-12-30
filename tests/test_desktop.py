"""Integration tests use disposable worlds, never the desktop save."""
from pathlib import Path
import tempfile
import io
import unittest
from unittest.mock import patch

from app import create_app
from game import engine, rules
from game.storage import db

TICKS = "season resource population prosperity building military movement command trade migration".split()


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.addCleanup(db.close)
        app, self.ticket = create_app(self.temp.name)
        games = app.extensions["campaigns"]
        games.new("Tests", "blank", None, "standard")
        self.path = games.path(games.active)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.client = app.test_client()
        self.assertEqual(self.client.get("/").status_code, 403)
        self.assertEqual(self.client.get(self.ticket, follow_redirects=True).status_code, 200)
        self.app = app

    def test_window_and_offline_routes(self):
        self.assertEqual(self.app.test_client().get(self.ticket).status_code, 403)
        self.assertEqual(self.client.post("/houses/new", headers={"Origin": "https://example.org"}).status_code, 403)
        for path in ("/login", "/logout", "/admin/ticks/schedule", "/admin/ticks/pause"):
            self.assertEqual(self.client.get(path).status_code, 404)
        for path in ("/map", "/map/editor", "/houses", "/houses/new", "/admin/ticks",
                     "/admin/season", "/admin/trade-routes", "/commands", "/admin/commands",
                     "/units", "/buildings", "/api/province-details", "/admin/ticks/log"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_play_and_reopen(self):
        result = self.client.post("/houses/new", data={"name": "Oak", "play_as": "on"}, follow_redirects=True)
        self.assertIn(b"Local Player", result.data)
        data = {"vertices": [{"id": str(i), "x": x, "y": y} for i, (x, y) in
                             enumerate([(0, 0), (1, 0), (1, 1)])],
                "edges": [{"id": "e", "vertexIds": ["0", "1", "2", "0"]}],
                "provinces": [{"id": "p", "name": "Vale", "edgeIds": ["e"]}]}
        self.assertEqual(self.client.post("/api/map-data", json=data).status_code, 200)
        province = rules.default_province_details("p", "Vale")
        province.update(house="Oak", population=1000)
        db.province_details.insert_one(province)
        for path in ("/province/p", "/province/p/edit", "/houses/oak/edit", "/api/province-details"):
            self.assertEqual(self.client.get(path).status_code, 200)
        result = self.client.post("/province/p/commands", data={"command_type": "set_tax_rate", "tax_rate": "15"})
        self.assertEqual(result.status_code, 302)
        result = self.client.post("/admin/ticks", data={"ticks": TICKS}, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        job = db.tick_jobs.find_one()
        self.assertEqual(job["status"], "finished", job)
        self.assertEqual(len(job["results"]), 11)
        db.close()
        db.open(self.path)
        self.assertEqual(db.map_data.find_one()["provinces"], data["provinces"])
        self.assertEqual(db.tick_jobs.find_one(), job)
        self.assertEqual(db.province_details.find_one()["tax_rate"], 15)
        self.assertEqual(db.house_commands.find_one()["status"], "completed")
        self.assertEqual(self.client.get("/province/p").status_code, 200)
        self.assertEqual(self.client.get("/admin/ticks/status/" + job["_id"]).json["status"], "finished")

    def test_failed_turn_rolls_back(self):
        job = db.tick_jobs.insert_one({"status": "queued"})
        with patch.object(engine, "run_resource_tick", side_effect=ValueError("test")), self.assertLogs(level="ERROR"):
            engine.run_tick_job(job, {"season", "resource"})
        self.assertIsNone(db.season_history.find_one())
        self.assertIsNone(db.global_modifiers.find_one())
        self.assertEqual(db.tick_jobs.find_one()["status"], "failed")

    def test_crest_and_duplicate_house(self):
        self.client.post("/houses/new", data={"name": "Elm", "play_as": "on",
                         "crest": (io.BytesIO(b"crest"), "elm.png")})
        self.client.post("/houses/new", data={"name": "Elm"})
        house = db.houses.find_one()
        self.assertEqual(house["owner_id"], "local-player")
        with self.client.get(house["crest_url"]) as image:
            self.assertEqual(image.data, b"crest")

    def test_restart_does_not_advance_world(self):
        db.global_modifiers.insert_one({"name": "global_modifiers", "season_temp_offset": 4})
        db.tick_jobs.insert_one({"status": "running"})
        db.close()
        create_app(self.temp.name)
        self.assertEqual(db.tick_jobs.find_one()["status"], "failed")
        self.assertEqual(db.global_modifiers.find_one()["season_temp_offset"], 4)
        self.assertIsNone(db.season_history.find_one())
