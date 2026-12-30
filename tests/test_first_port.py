import unittest

from game import maritime_ai, naval
from game.economy import build_building_index
from game.industry import upkeep_gap
from game.rules import load_buildings


class FirstPortTests(unittest.TestCase):
    def setUp(self):
        self.catalog = build_building_index(load_buildings())[0]
        self.port = self.catalog["Port"]

    def test_costs(self):
        self.assertEqual(self.port["workforce_required"], 150)
        self.assertEqual(self.port["upkeep"], dict(food=6, wood=12, stone=6))
        self.assertGreater(self.catalog["Tier 2 Port"]["upkeep"]["metal"], 0)
        self.assertEqual(naval.SHIPS["fish"]["materials"], dict(Wood=100, Planks=80))
        self.assertEqual(naval.SHIPS["fish"]["gold"], 125)

    def test_island_can_plan_before_affording_a_boat(self):
        places = {i: dict(id=i, house="A", population=pop, buildings=[])
                  for i, pop in [("large", 8000), ("small", 2000)]}
        reports = {i: dict(stock=dict(Wood=60, Stone=40, Planks=20),
                           production=dict(Wood=12, Stone=6), use=dict(Food=10),
                           workers=p["population"], jobs=p["population"]-free,
                           targets={}, first={"Food": 0})
                   for (i, p), free in zip(places.items(), [149, 150])}
        plans = {"A": dict(emergency=True, assessment=dict(towns=reports))}
        coast = naval.Coast(dict(ports=dict(large="bay", small="bay"), fleets=[],
                                 nodes=dict(bay=dict(food=1000, richness=100, neighbors=[]))))
        hubs = maritime_ai.first_harbors(places, {"A": {}}, plans,
            {"large": {"small"}, "small": {"large"}}, coast, self.port, {})
        self.assertEqual(hubs, {"A": "small"})
        r = reports["small"]
        self.assertTrue(r["isolated_port"] and r["maritime"] and r["port_relief"])
        self.assertEqual(upkeep_gap(r, self.port, {}), "Food")
        self.assertIsNone(upkeep_gap(r, self.port, {}, relief=True))
        r["production"]["Wood"] = 0
        self.assertEqual(upkeep_gap(r, self.port, {}, relief=True), "Wood")
