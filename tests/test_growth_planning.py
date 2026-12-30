"""Housing investment, food safety and follow-up project planning."""
import unittest

from game.economy import monthly_growth
from game.planning import evaluate, housing_plan
from game.rules import load_buildings


class GrowthTests(unittest.TestCase):
    def setUp(self):
        names = ["Tier 1 Housing", "Tier 2 Housing", "Tier 1 Forester"]
        self.catalog = {b["name"]:b for b in load_buildings() if b["name"] in names}
        self.town = dict(population=4900,prosperity=45,stability=40)
        self.report = dict(workers=4900,jobs=4700,stock=dict(Food=2000,Wood=500,Stone=500,Mounts=100),
                           production=dict(Wood=60,Stone=50),use=dict(Food=30,Wood=25,Stone=5),
                           targets=dict(Wood=150,Stone=40),annual_heat_adjustment=100,
                           first={},annual_output=dict(Food=4000),primary="Food")
        self.effects = dict(states=[dict(name="Tier 1 Housing",status="finished")],
                            benefits=dict(population_capacity=5000))

    def forecast(self, strategy=None):
        return housing_plan(self.town,self.report,5000,self.catalog["Tier 2 Housing"],
                            self.catalog["Tier 1 Housing"],[],strategy,True)

    def choose(self):
        return evaluate(self.town,True,False,self.catalog,self.effects,self.report,{},None)

    def test_population_is_not_capped(self):
        self.assertGreater(monthly_growth(5010,5000,10,40),0)
        self.town["population"] = self.report["workers"] = 5000
        score,reason,_ = self.forecast()
        forecast = self.report["growth"]
        self.assertGreater(forecast["baseline"],5000)
        self.assertGreater(forecast["expanded"],forecast["baseline"])
        self.assertEqual(forecast["extra_jobs"],500)
        self.assertEqual(forecast["spare"],forecast["expanded"]-5200)
        self.assertGreater(score,85)
        self.assertFalse(reason)

    def test_no_expansion_when_workers_would_be_overstretched(self):
        self.report["jobs"] = 5500
        self.assertIn("workers",self.forecast()[1])
        self.assertIsNone(self.choose())

    def test_food_and_winter_take_priority(self):
        self.report["first"]["Food"] = 6
        self.assertIn("food",self.forecast()[1])
        self.report["first"].clear()
        self.report["stock"]["Wood"] = 250
        self.assertIsNone(self.choose())
        self.assertTrue(self.report["saving_housing"])
        self.assertGreaterEqual(self.report["targets"]["Wood"],350)
        self.assertGreaterEqual(self.report["targets"]["Stone"],240)

    def test_returns_to_blocked_project_after_growth(self):
        self.assertEqual(self.choose()["name"],"Tier 2 Housing")
        self.assertEqual(self.report["workforce_plan"]["next"],"Tier 1 Forester")
        self.effects["states"][0]["name"] = "Tier 2 Housing"
        self.effects["benefits"]["population_capacity"] = 10000
        self.town["population"] = self.report["workers"] = 5500
        self.report["jobs"] = 5200
        self.assertEqual(self.choose()["name"],"Tier 1 Forester")
        self.assertNotIn("workforce_plan",self.report)

    def test_personality_and_supply_change_priority_without_storage_pressure(self):
        ambitious = dict(ambitions=["Command the strongest army"],traits=dict(ambition=85))
        cautious = dict(ambitions=["Fortify the domain"],traits=dict(courage=20))
        self.town["coastal"] = True
        aggressive = self.forecast(ambitious)
        conservative = self.forecast(cautious)
        self.assertGreater(aggressive[0],conservative[0])
        self.assertLess(aggressive[2]["Wood"],conservative[2]["Wood"])
        self.report["stock"]["Luxuries"] = 10000
        self.assertEqual(self.forecast(ambitious),aggressive)
