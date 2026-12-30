"""Changes within a week and between weeks must invalidate economic plans."""
import unittest
from unittest.mock import patch

from game import economy
from game.planning import _reserve_plan, _next_projects
from game.storage import Store, tick_snapshots
from game.trade import _domestic_road


class WeeklyPlanningTests(unittest.TestCase):
    def test_independent_working_balances_and_live_inputs(self):
        p = dict(id="p1", population=1000, temperature=40, stockpiles={"Food":12},
                 buildings=["Tier 1 Farm"], units={"militia":100})
        with economy.weekly_economy(), patch.object(
                economy, "calculate_resource_flows", wraps=economy.calculate_resource_flows) as compute:
            effects = economy.district_plan(p)
            a = economy.planned_flows(p,effects)
            a["total_net_production"]["Food"] = -900
            b = economy.planned_flows(p,effects)
            self.assertNotEqual(b["total_net_production"]["Food"],-900)
            self.assertEqual(compute.call_count,1)
            p["stockpiles"]["Food"] -= 1
            economy.planned_flows(p,effects)
            p["units"]["militia"] += 100
            economy.planned_flows(p,effects)
            p["temperature"] = 0
            economy.planned_flows(p,effects)
            economy.planned_flows(p,effects,army_charges=[("army",{"Food":1})])
            self.assertEqual(compute.call_count,5)
            p["buildings"].append("Tier 1 Stable")
            self.assertIsNot(effects,economy.district_plan(p))

    def test_plans_react_to_weather_war_and_upgrades(self):
        mild = _reserve_plan(10,10,12,1,(0,)*26)
        cold = _reserve_plan(10,10,12,1,(-10,)*26)
        war = _reserve_plan(10,10,24,1,(0,)*26)
        self.assertGreater(cold[0],mild[0])
        self.assertGreater(war[0],mild[0])
        self.assertEqual(cold[2][0],(1,-10))
        layout = (("I","farm",1),("II","farm",2))
        self.assertEqual(_next_projects(layout,()),("I",))
        self.assertEqual(_next_projects(layout,(("farm",1),)),("II",))

    def test_road_reacts_to_access_and_preserves_path(self):
        safe = (("a",("b","c")),("b",("a","d")),("c",("a","d")),("d",("b","c")))
        blocked = (("a",("c",)),("c",("a","d")),("d",("c",)))
        self.assertEqual(_domestic_road(safe,"a","d"),("a","b","d"))
        self.assertEqual(_domestic_road(blocked,"a","d"),("a","c","d"))

    def test_batch_updates_preserve_current_fields_and_rollback(self):
        store = Store()
        store.open(":memory:")
        self.addCleanup(store.close)
        towns = store.province_details
        towns.insert_one(dict(_id="a",population=100))
        towns.insert_one(dict(_id="b",population=120))
        with self.assertRaisesRegex(ValueError,"rollback"):
            with store.transaction(), tick_snapshots():
                start = towns.snapshot()
                towns.update_one({"_id":"a"},{"population":110})
                towns.update_batch({"a":{"stockpiles":{"Food":10.9}},"b":{"population":130}})
                a,b = towns.snapshot()
                self.assertEqual(a["population"],110)
                self.assertEqual(a["stockpiles"],{"Food":10})
                self.assertEqual(b["population"],130)
                self.assertEqual(start[1]["population"],120)
                raise ValueError("rollback")
        self.assertEqual([r["population"] for r in towns.snapshot()],[100,120])

    def test_caravans_use_only_whole_available_mounts(self):
        from game.deals import best_offer
        from game.caravans import RoadNetwork
        towns = {"a":{"house":"A"}, "b":{"house":"B"}}
        roads = RoadNetwork((("a",("b",)),("b",("a",))))
        def offer(mounts):
            return best_offer({"name":"B","treasury":1000},{"name":"A"},towns,
                {"b":{"Food":30}},{"a":{"Food":30,"Mounts":mounts}},
                roads,{},{"Food":1},wars={None:[]},open_roads=True)
        self.assertIsNone(offer(0.75))
        self.assertEqual(offer(2.75)[1]["amount"],6)
        self.assertIs(type(offer(2.0)[1]["amount"]),int)
