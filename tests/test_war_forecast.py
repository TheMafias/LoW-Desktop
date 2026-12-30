import unittest
from collections import Counter
from game.war_forecast import WarForecast
from game.economy import administration, stability_factors
from helpers.units_helper import load_all_units


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.houses = {n:dict(id=n,name=n,rank="Minor lord",allegiance=80) for n in "ABCD"}
        self.plans = {n:dict(traits={},views={},campaign_weeks=8) for n in self.houses}
        self.estates = {n:[dict(id=n,units={"house_archer":100})] for n in self.houses}
        self.graph = {"A":"BC","B":"AD","C":"A","D":"B"}
        self.allies = {n:set() for n in self.houses}
        self.enemies = {n:set() for n in self.houses}
        self.power = Counter({n:1000 for n in self.houses})

    def forecast(self, marriages=()):
        return WarForecast(self.houses,self.estates,self.plans,self.power,self.allies,
            self.enemies,{n:set(self.houses) for n in self.houses},self.graph,load_all_units(),70,marriages)

    def test_both_sides_and_shared_ally(self):
        self.assertEqual(self.forecast().balance("A","B"), (1000,1000))
        self.allies["A"].add("C")
        self.assertGreater(self.forecast().balance("A","B")[0],1000)
        self.allies["B"].add("D")
        self.assertGreater(self.forecast().balance("A","B")[1],1000)
        self.allies["B"]={"C"}
        a,b=self.forecast().balance("A","B")
        self.assertFalse(a>1000 and b>1000)

    def test_distance_quality_and_militia(self):
        self.allies["B"].add("D")
        def value():
            return self.forecast().balance("A","B")[1]
        base=value()
        self.graph={"A":"BC","B":"A","C":"AD","D":"C"}
        self.assertLess(value(),base)
        self.estates["D"][0]["units"]={"house_knight":100}
        self.assertGreater(value(),base)
        self.estates["D"][0]["units"]={"militia":10000}
        self.assertEqual(value(),1000)
        self.estates["D"][0]["units"]={"house_knight":100}
        self.graph={"A":"B","B":"A","D":"","C":""}
        self.assertEqual(value(),1000)

    def test_supply_wars_and_economy(self):
        self.allies["A"].add("C")
        def value():
            return self.forecast().balance("A","B")[0]
        base=value()
        self.plans["C"]["campaign_weeks"]=0
        self.assertLess(value(),base)
        self.plans["C"]["campaign_weeks"]=8
        self.plans["C"]["assessment"]={"health":{"economy":10}}
        self.assertLess(value(),base)
        self.enemies["C"].add("D")
        self.assertLess(value(),base)
        self.enemies["C"].add("A")
        self.assertEqual(value(),1000)

    def test_personality_relationships_and_past_service(self):
        self.allies["A"].add("C")
        def value():
            return self.forecast().balance("A","B")[0]
        base=value()
        self.plans["A"]["traits"]={"courage":15,"aggression":10}
        self.assertLess(value(),base)
        self.plans["A"]["traits"]={}
        self.plans["C"]["views"]={"B":{"opinion":30}}
        self.assertLess(value(),base)
        self.plans["C"]["views"]={"A":{"opinion":15}}
        self.assertGreater(value(),base)
        self.plans["C"]["views"]={}
        self.plans["A"]["memories"]=[dict(event="Refused the banners",other="C",value=-20)]
        self.assertLess(value(),base)

    def test_banners_and_pact_direction(self):
        self.houses["A"]["rank"]="Warden"
        self.houses["C"].update(overlord_id="A",warden_allegiance=80)
        self.power["B"]=1500
        self.assertGreater(self.forecast().balance("A","B")[0],1000)
        self.houses["C"]["service_until"]=100
        self.assertEqual(self.forecast().balance("A","B")[0],1000)
        pact=dict(pair=["A","D"],pact="defensive")
        self.assertEqual(self.forecast([pact]).balance("A","B")[0],1000)
        pact["pact"]="offensive"
        self.assertGreater(self.forecast([pact]).balance("A","B")[0],1000)

    def test_title_and_isolation(self):
        self.houses["A"].update(royal=True,rank="King")
        self.houses["B"]["rank"]="Warden"
        towns=[dict(house=n) for n in "ABC"]
        administration(towns,iter(self.houses.values()))
        for town,cost in zip(towns,[5,10,20]):
            self.assertEqual(stability_factors(town,0)["Capital distance"],0)
            factors=stability_factors(town,3,isolated=True)
            self.assertEqual(factors["Capital distance"],-3*cost)
            self.assertEqual(factors["Cut off from capital"],-60)
        self.houses["B"]["rank"]="Minor lord"
        administration(towns,self.houses.values())
        self.assertEqual(stability_factors(towns[1],1)["Capital distance"],-20)

