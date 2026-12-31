import unittest

from game.garrisons import available
from game.storage import db
from tests.support import GameTest


class CampaignForce(unittest.TestCase):
    def test_professionals_first_then_surplus_militia(self):
        town = dict(house="A", units=dict(militia=300, house_spearman=100))
        report = dict(guard=dict(target=200, stability=100))
        self.assertEqual(available(town, report, campaign=True),
                         dict(house_spearman=100, militia=100))
        report["guard"]["incoming"] = 100
        self.assertEqual(available(town, report, campaign=True), {})

    def test_home_guard_stays(self):
        town = dict(house="A", units=dict(militia=100))
        self.assertFalse(available(town, {}, campaign=True))


class MilitiaMarch(GameTest):
    def test_militia_only_attack(self):
        from game.diplomacy import change
        from game.orders import apply_house_command
        from game.player import PLAYER_ID
        from game.war_forecast import WarForecast
        from helpers.units_helper import load_all_units
        lord = next(h for h in db.houses.find() if h.get("owner_id") != PLAYER_ID)
        a = lord["name"]
        home = db.province_details.find_one({"house":a})
        target = next(t for t in db.province_details.find()
                      if t.get("house") and t["house"] != a and not t.get("is_sea"))
        b = target["house"]
        start, end = home["id"], target["id"]
        graph = {start:[end], end:[start]}
        change(a,b,"war",0,aggressor=a,reason="land")
        home["units"] = dict(militia=300)
        db.province_details.update_one({"id":start}, {"units": home["units"]})
        forecast = WarForecast({a:lord},{a:[home]}, {}, {}, {}, {}, {}, graph,
                               load_all_units(), 0, [])
        self.assertGreater(forecast.columns[a][0][1], 0)
        force = available(home, {}, campaign=True)
        self.assertEqual(force, dict(militia=200))
        cmd = dict(command_type="march", province_id=start, house_name=a,
                   owner_id=lord.get("owner_id"), payload=dict(force=force,
                   to_province_id=end, target_house=b, attack=True))
        result = apply_house_command(cmd, set(graph), {}, {}, {}, adjacency=graph)
        self.assertEqual(result["status"], "completed", result)
        movement = db.unit_movements.find_one({"origin_province_id":start,"attack":True})
        self.assertEqual((movement["unit_id"], movement["count"]), ("militia",200))
