"""A real app on a throwaway data folder. Never touches %LOCALAPPDATA%\\LoW.

Run everything from the project folder, with the bundled Python:
    runtime\\python.exe -B -m unittest
Each test class can also run in its own process, for example:
    runtime\\python.exe -B -m unittest tests.test_simulation.TwoMassWeeks
"""
from pathlib import Path
import tempfile
import unittest

from app import create_app
from game.scenarios import HOUSES
from game.sound import HOUSES as SOUND_HOUSES
from game.storage import db
from game.two_mass import HOUSES as MASS_HOUSES

ROSTERS = {"marches": HOUSES, "sound": SOUND_HOUSES, "two_mass": MASS_HOUSES}


class GameTest(unittest.TestCase):
    scenario = "marches"

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="low-test-")
        self.addCleanup(folder.cleanup)
        self.addCleanup(db.close)  # Runs first: Windows cannot delete an open save.
        self.app, launch = create_app(Path(folder.name))
        self.app.config["WINDOW_HOST"] = "localhost"
        self.games = self.app.extensions["campaigns"]
        self.client = self.app.test_client()
        self.assertEqual(self.client.get(launch).status_code, 302)
        self.games.new("Test", self.scenario, next(iter(ROSTERS[self.scenario])), "standard")

    def records(self, *skip):
        """Every stored record, for exact before and after comparisons."""
        rows = db.connection.execute("SELECT kind, key, data FROM records")
        return {(kind, key): data for kind, key, data in rows if kind not in skip}

    def turn(self):
        return db.campaign.find_one({"_id": "info"})["turn"]

    def advance(self):
        """Run one week, answering the specialization prompts that pause the clock."""
        self.assertEqual(self.client.get("/map").status_code, 200)
        for _ in range(20):
            response = self.client.post("/api/clock/week", json={
                "view": self.app.extensions["clock_view"],
                "campaign": self.games.active, "turn": self.turn()})
            town = response.get_json().get("specialize")
            if not town:
                return response
            self.client.post(f"/province/{town}/commands",
                             data={"command_type": "specialize", "target": "Farmland"})
        self.fail(f"{town} still needs a specialization")
