import unittest

from game import garrisons


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.home = dict(id="a", house="A", stability=50, units={"militia":3})
        self.edge = dict(id="b", house="A", stability=50, units={"militia":1})
        self.rival = dict(id="c", house="B", units={"house_archer":3})
        self.houses = {"A":{"capital_province_id":"a"}, "B":{}}
        self.units = {"militia":{"upkeep":{"food":15}, "training_cost":{"wood":25}}}

    def report(self, town, opinion=0, pending=0):
        plans = {"B":{"views":{"A":{"opinion":opinion}}}, "A":{"views":{"B":{"opinion":40}}}}
        neighbors = [self.rival] if town is self.edge else []
        guard = garrisons.assess(town, neighbors, self.houses, plans, set(), set(), 0, pending)
        return dict(guard=guard, stock=dict(Food=600, Wood=50), targets=dict(Food=300, Wood=30),
                    production=dict(Food=60), use=dict(Food=40), first={})

    def test_border_opinion_warning_and_strength(self):
        def target(score):
            return self.report(self.edge,score)["guard"]["target"]
        self.assertEqual([target(30),target(0),target(-30)], [1,2,3])
        self.houses["B"]["warning"] = "A"
        self.assertEqual(target(30),4)
        self.rival["units"] = {"militia":5}
        self.assertEqual(target(30),3)

    def test_stability_counts_each_unit_once(self):
        self.edge.update(stability=-5,stability_units=1)
        self.assertEqual(self.report(self.edge)["guard"]["shortage"],2)
        self.assertEqual(self.report(self.edge,pending=2)["guard"]["shortage"],0)
        self.edge["units"]["militia"] += 2
        report = self.report(self.edge)
        self.assertEqual(report["guard"]["stability"],5)
        self.assertEqual(report["guard"]["shortage"],0)
        self.assertFalse(garrisons.available(self.edge,report,domestic=True))

    def test_transfer_requires_home_route_and_surplus(self):
        reports = {"a":self.report(self.home),"b":self.report(self.edge,-30)}
        def move(path):
            return garrisons.redeploy([self.home,self.edge],reports,path,self.units)
        road = {"a":["b"],"b":["a"]}
        self.assertEqual(move(road)[3],{"militia":1})
        self.assertFalse(garrisons.available(self.home,reports["a"]))
        self.assertIsNone(move({"a":["c"],"b":["c"],"c":["a","b"]}))
        reports["a"]["guard"]["incoming"] = 3
        self.assertIsNone(move(road))
        reports["a"]["guard"]["incoming"] = 0
        reports["b"]["stock"]["Food"] = 10
        self.assertIsNone(move(road))

    def test_training_cost_upkeep_and_winter_reserve(self):
        report = self.report(self.home)
        def shortage():
            return garrisons.supply_problem(report,{"militia":1},self.units,12,recruit=True)
        self.assertEqual(shortage(),"Wood")
        report["stock"]["Wood"] = 100
        self.assertIsNone(shortage())
        report["outlook"] = {"26":{"Food":300}}
        self.assertEqual(shortage(),"Food")
        report["outlook"] = {}
        self.units["militia"]["upkeep"]["metal"] = 2
        self.assertEqual(shortage(),"Metal")
