import logging
from math import isfinite
from unittest.mock import patch

from game.calendar import WEEK
from game.storage import db
from tests.support import GameTest


class Weeks:
    """Shared by one class per scenario, so scenarios can run in parallel."""
    weeks = 5  # Crosses a month boundary, which adds the monthly steps.

    def test_weeks_complete_with_a_valid_world(self):
        towns = {p["id"] for p in db.province_details.find()}
        steps = set()
        for week in range(1, self.weeks + 1):
            response = self.advance()
            self.assertEqual(response.status_code, 200, response.data[:300])
            body = response.get_json()
            self.assertEqual(self.turn(), week * WEEK, f"clock did not advance: {body}")
            steps.update(body["steps"])
            self.check_world(towns)
        self.assertLessEqual({"resource", "trade", "population", "migration"}, steps)
        self.assertEqual({j["status"] for j in db.tick_jobs.find()}, {"finished"})

    def check_world(self, towns):
        details = list(db.province_details.find())
        self.assertEqual({p["id"] for p in details}, towns)
        houses = {h["name"] for h in db.houses.find()}
        for p in details:
            with self.subTest(province=p["id"], turn=self.turn()):
                self.assertGreaterEqual(p.get("population", 0), 0)
                self.assertTrue(-100 <= p.get("prosperity", 0) <= 100)
                if p.get("house") not in (None, "", "Unassigned"):
                    self.assertIn(p["house"], houses)
                for good, amount in (p.get("stockpiles") or {}).items():
                    self.assertIsInstance(amount, int, good)
                    self.assertGreaterEqual(amount, 0, good)
                for unit, count in (p.get("units") or {}).items():
                    self.assertGreaterEqual(count, 0, unit)
        for h in db.houses.find():
            self.assertTrue(isfinite(h.get("treasury", 0)), h["name"])


class MarchesWeeks(Weeks, GameTest):
    scenario = "marches"


class SoundWeeks(Weeks, GameTest):
    scenario = "sound"


class TwoMassWeeks(Weeks, GameTest):
    scenario = "two_mass"


class WeekSafety(GameTest):
    def test_failed_week_rolls_back(self):
        self.advance()  # Answers the opening decisions.
        self.client.get("/map")  # Refreshes the notification feed for the new week.
        turn, before = self.turn(), self.records("tick_jobs")
        self.assertEqual(turn, WEEK)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        # Taxes run late, after most of the week has already been written.
        with patch("game.engine.collect_taxes", side_effect=RuntimeError("boom")) as taxes:
            response = self.advance()
        taxes.assert_called_once()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.records("tick_jobs"), before)
        self.assertEqual(self.turn(), turn)
        self.assertEqual([j["status"] for j in db.tick_jobs.find()], ["finished", "failed"])

    def test_restoring_a_save_undoes_later_weeks(self):
        slot = self.games.save("manual", "Before")
        before = self.records("campaign")
        self.assertEqual(self.advance().status_code, 200)
        self.assertEqual(self.turn(), WEEK)
        self.assertNotEqual(self.records("campaign"), before)
        self.games.restore(self.games.active, slot)
        self.assertEqual(self.turn(), 0)
        self.assertEqual(self.records("campaign"), before)
