import unittest
from types import SimpleNamespace

from game import contests, mobilization


class RecruitmentTests(unittest.TestCase):
    def goals(self,rank="Minor lord",enemies=(),**traits):
        plan=dict(traits=traits, ambitions=["Win royal favor"],objective="Hold",
                  flags={},budget={"income":20},
                  assessment={"towns":{"a":{"guard":{"target":200}}}})
        house=dict(name="A",rank=rank,capital_province_id="a")
        towns=[dict(id="a",population=8000,units={"militia":700},units_state=[{"count":1}])]
        sizes={"A":700,"B":2000}
        mobilization.goals(house,towns,plan,sizes,["B"],["B"],enemies,sizes)
        return plan["recruitment"]

    def test_titles_and_training(self):
        minor=self.goals()
        warden=self.goals("Warden")
        self.assertFalse(minor["consolidate"])
        self.assertTrue(warden["consolidate"])
        self.assertGreaterEqual(warden["target"],2400)
        self.assertEqual(warden["remaining"],warden["target"]-800)
        self.assertGreaterEqual(self.goals("King")["target"],5000)

    def test_field_force(self):
        for enemies in ([],["B"]):
            r=self.goals(enemies=enemies)
            self.assertEqual(r["garrisons"]+r["mobile"]+r["offensive"],r["target"])
            self.assertEqual(bool(r["offensive"]),bool(enemies))

    def test_personality(self):
        self.assertLess(self.goals(aggression=90)["reserve_weeks"],self.goals(patience=90)["reserve_weeks"])
        self.assertGreater(self.goals(ambition=90)["target"],self.goals()["target"])
        self.assertGreater(self.goals(loyalty=90)["mobile"],self.goals()["mobile"])

    def test_first_barracks(self):
        town=dict(id="a",buildings=[])
        report=dict(workers=1200,jobs=200,production={},use={},first={},targets={},stock={},committed={})
        state=dict(towns={"a":report},needs={})
        catalog={"Barracks":dict(workforce_required=100,building_cost_per_tick={"wood":5},
                                  building_time_ticks=4,upkeep={"metal":1})}
        mobilization.muster_site({},[town],state,catalog)
        self.assertEqual(state["needs"],{"Wood":20,"Metal":12})
        town["buildings"]=["Tier 2 Barracks"]
        state["needs"].clear()
        mobilization.muster_site({},[town],state,catalog)
        self.assertFalse(state["needs"])

    def test_appointment_cost(self):
        lord=dict(id="b",name="B",rank="Warden",allegiance=50)
        noble=dict(id="a",name="A",rank="Minor lord",overlord_id="b",allegiance=75)
        realm=SimpleNamespace(houses={"b":lord},turn=0,battles=[],vassals=lambda h:[],
                              office_strength={"A":700,"B":1500},land={"A":3,"B":7},plans={})
        self.assertLess(contests.merit(realm,noble)["score"],20)
        noble["allegiance"]=100
        self.assertLess(contests.merit(realm,noble)["score"],20)
        lord["allegiance"]=10
        self.assertGreaterEqual(contests.merit(realm,noble)["score"],20)
        realm.plans["a"]={"emergency":True,"budget":{"arrears":10,"reserve":200}}
        self.assertLess(contests.merit(realm,noble)["score"],20)

    def test_staffing_and_supply(self):
        self.assertEqual(self.goals(patience=80)["staffing_floor"],.95)
        self.assertEqual(self.goals()["staffing_floor"],.90)
        self.assertEqual(self.goals(aggression=80)["staffing_floor"],.80)
        r=dict(stock={"Food":500,"Wood":100},targets={"Food":200},workers=1000,jobs=1000,
               seasonal={"Wood":[0]*26},first={},use={"Wood":100})
        self.assertEqual(mobilization.campaign_weeks({"a":r},200),6)
        self.assertFalse(mobilization.safe_draft(r,1000,1000))
        r["stock"]["Wood"]=500
        self.assertTrue(mobilization.safe_draft(r,1000,1000))

    def test_house_reserves_at_center(self):
        towns=[dict(id=k,population=2000,buildings=["Barracks"] if k=="a" else [],units={}) for k in "abc"]
        reports={k:dict(workers=2000,jobs=1000,guard=dict(target=100,incoming=k=="c")) for k in "abc"}
        plan=dict(assessment=dict(towns=reports),traits={},ambitions=["Hold"],objective="Hold",flags={},budget={})
        for rank,reserve in [("Minor lord",180),("Warden",300),("King",420)]:
            mobilization.goals(dict(rank=rank,name="A"),towns,plan,{"A":0},[],[],[],{})
            self.assertEqual(reports["a"]["military_workers"],reserve)
            self.assertEqual(plan["recruitment"]["staffing_floor"],.70)

    def test_assembly_and_militia(self):
        towns=[dict(id=k,house="A",units={"militia":100},buildings=[]) for k in "ab"]
        reports={k:dict(guard=dict(target=100,incoming=0,risk=0,stability=70),stock={"Food":900},
                        targets={"Food":200},production={},use={},first={}) for k in "ab"}
        graph={"a":{"b"},"b":{"a"}}
        units={"militia":{},"footman":{}}
        towns[0]["units"]["footman"]=100
        plan=dict(invasion=dict(base="b",required=100))
        move=mobilization.organize(towns,reports,graph,units,plan)
        self.assertEqual(move[3],{"footman":100})
        towns[0]["units"]={"militia":200}
        self.assertIsNone(mobilization.organize(towns,reports,graph,units,plan))
        towns[1].update(buildings=["Barracks"],units={"footman":100})
        self.assertEqual(mobilization.organize(towns,reports,graph,units,{})[3],{"militia":100})
        towns[0]["units"]={"militia":100,"footman":60}
        towns[1]["units"]={"militia":100,"footman":40}
        self.assertEqual(mobilization.organize(towns,reports,graph,units,{})[3],{"footman":60})
