from unittest import TestCase
from game.economy import _catalog
from game.industrial_growth import forecast, horizon, markets, staffable, specialize_labor
from game.industry import upkeep_gap


class IndustrialGrowthTests(TestCase):
    def setUp(self):
        self.catalog = _catalog()[0]

    def test_first_tier_outputs(self):
        for name,expected in (("Sawmill",12),("Stonemill",12),("Forge",10),("Smith",8)):
            benefits=self.catalog["Tier 1 "+name]["benefits"]
            self.assertEqual(int(next(v for k,v in benefits.items() if "max_" in k)*
                                 next(v for k,v in benefits.items() if "_rate" in k)),expected)

    def test_bridge_requires_reserves_and_recovery(self):
        self.assertEqual([horizon(t) for t in (dict(aggression=80),dict(ambition=80),{},dict(patience=80))],
                         [13,20,26,52])
        b=dict(upkeep={"slabs":2},building_time_ticks=2,building_cost_per_tick={"slabs":10},**{"class":"forge"})
        r=dict(production={},use={},stock={"Slabs":72},risk_weeks=26)
        self.assertEqual(upkeep_gap(r,b,{}),"Slabs")
        r["purchases"]={"Slabs":{"rate":2}}
        self.assertIsNone(upkeep_gap(r,b,{}))
        r["stock"]["Slabs"]-=1
        self.assertEqual(upkeep_gap(r,b,{}),"Slabs")

    def test_three_project_incremental_upkeep(self):
        names=["Tier 2 Forge","Tier 2 Smith","Tier 2 Farm","Tier 4 Sawmill"]
        current={n.lower():self.catalog["Tier 1 "+n] for n in ("Forge","Smith","Farm")}
        gaps=forecast({},dict(pipeline=names,projects=[dict(name=n) for n in names]),self.catalog,current)
        self.assertEqual(gaps["Slabs"],16)
        self.assertEqual(gaps["Planks"],13)

    def test_understaffing(self):
        r=dict(workers=800,jobs=600,production={"Wood":65,"Planks":12},
               use={"Wood":20},processing=[dict(source="Wood",used=20)],first={})
        def check(t):
            return staffable({},r,self.catalog["Tier 2 Sawmill"],self.catalog["Tier 1 Sawmill"],1000,t)
        self.assertFalse(check({}))
        self.assertTrue(check({"aggression":80}))
        r["workers"]=850
        self.assertTrue(check({}))
        r["production"]["Wood"]=5
        self.assertFalse(check({}))

    def test_market_with_surplus_raw_material(self):
        r=dict(production={"Wood":60,"Planks":12},use={"Wood":20},stock={},targets={},
               processing=[dict(product="Planks",limit=20,used=20,made=12)])
        b=dict(production={},use={"Planks":10},stock={},targets={})
        plans={k:dict(assessment=dict(towns={k:t}),flags=dict(enemies=[])) for k,t in [("a",r),("b",b)]}
        markets(plans,{"a":{"b"},"b":{"a"}},{"a":{"specialization":"Industrial"},"b":{}})
        self.assertEqual(r["export_market"]["Planks"],10)

    def test_dismantling_requires_imports(self):
        place=dict(specialization="Industrial")
        r=dict(workforce_plan=dict(next="Tier 2 Sawmill",jobs=1200),workers=1100,
               use={"Stone":10},stock={"Stone":300},targets={})
        effects=dict(states=[dict(name="Tier 1 Quarry",status="finished")])
        def check():
            return specialize_labor(place,r,self.catalog,effects,lambda p,k,**kw:k=="build_dismantle")
        self.assertFalse(check())
        r["contracted"]={"Stone":10}
        self.assertTrue(check())
