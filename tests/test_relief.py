import unittest
from game import relief, trade_terms
from game.planning import recover
from game.rivals import offensive_targets
from unittest.mock import patch


class ReliefTests(unittest.TestCase):
    def setUp(self):
        self.town = dict(id="t",population=3000,stability=75,tax_rate=20)
        self.report = dict(stock={"Food":500,"Mounts":0,"Stone":500},
                           use={"Food":100,"Mounts":12,"Stone":10}, production={},
                           unpaid={"Mounts":12,"Stone":10},first={"Food":3},targets={})
        self.plan = dict(emergency=True,crisis="Emergency",budget={"reserve":180},
                         assessment=dict(towns={"t":self.report},needs={},treasury=190))
        relief.assess(self.plan,[self.town],{"distress_weeks":2})

    def test_prioritize_missing_inputs(self):
        self.assertEqual(self.plan["distress_weeks"],3)
        self.assertEqual(self.plan["house_balance"]["Mounts"],-12)
        self.assertEqual(self.plan["relief"][0]["good"],"Mounts")
        self.assertNotIn("Stone",self.report["relief"])
        self.assertGreater(relief.priority(self.report,"Mounts"),relief.priority(self.report,"Food"))
        self.report["hungry"]=2
        self.assertGreater(relief.priority(self.report,"Food"),relief.priority(self.report,"Mounts"))

    def test_taxes_and_spending(self):
        self.assertEqual(relief.tax_target(self.town,self.plan),25)
        self.assertEqual(relief.tax_target(dict(self.town,hunger_weeks=1),self.plan),15)
        h=dict(treasury=190,name="Sable")
        self.assertEqual(trade_terms.finance(h,self.plan,7,[],{})["available"],145)
        self.assertEqual(trade_terms.finance(h,dict(self.plan,crisis="Stable"),7,[],{})["available"],10)

    def test_dismantle_surplus_only(self):
        self.town["hunger_weeks"]=4
        self.report.update(jobs=100,workers=100)
        self.report["stock"]["Luxuries"]=500
        catalog={"lodge":dict(upkeep={"mounts":5},**{"class":"hunter_lodge"})}
        effects=dict(states=[dict(status="finished",name="lodge")])
        def order(p,kind,building_name):
            return kind=="build_dismantle" and building_name=="lodge"
        self.assertTrue(recover(self.plan,self.town,order,catalog,effects))
        self.report["exports"]={"Luxuries":1}
        self.assertFalse(recover(self.plan,self.town,order,catalog,effects))

    @patch("game.rivals.ready",return_value=True)
    @patch("game.rivals.garrisons.supply_problem",return_value=None)
    @patch("game.rivals.garrisons.available",return_value={"archers":100})
    def test_campaign_requires_accessible_resource_and_supply(self,available,supply,ready):
        town=dict(self.town,house="Sable")
        land={"t":town,"r":dict(id="r",house="Rime")}
        def options(good):
            return list(offensive_targets([town],land,{"t":{"r"}},{},
                       "Rime",{"Rime":{}},self.plan,lambda a,t:(50,good)))
        self.assertEqual(options("Food"),[50])
        self.assertEqual(options("Luxuries"),[])
        supply.return_value="Wood"
        self.assertEqual(options("Food"),[])
