import unittest
from collections import Counter
from unittest.mock import patch, MagicMock
from game import specialization as sp
from game.calendar import WEEK


class FocusReviewTests(unittest.TestCase):
    def setUp(self):
        self.p=dict(id="a",house="A",population=4000,buildings=["Tier 2 Housing"],
                    buildings_state=[dict(name="Tier 2 Housing",status="finished")])
        self.r=dict(stock={},production={},use={},targets={},processing=[],workers=4000,jobs=900)

    def test_unlock(self):
        with patch.object(sp,"db",new_callable=MagicMock) as db:
            sp.choose(self.p,"Industrial")
            db.province_details.update_one.assert_called_once()
            self.p["buildings_state"][0]["name"]="Tier 1 Housing"
            with self.assertRaises(ValueError):
                sp.choose(self.p,"Industrial")

    def test_winter_is_not_annual_demand(self):
        def score(wood):
            r=dict(self.r,use={"Wood":wood},annual_heat_adjustment=(50-wood)*52)
            return sp.project_focus(self.p,{},1,r,{"a":r},{},False)
        self.assertEqual(score(150),score(25))

    def test_funded_plan(self):
        self.r["pipeline"]=["Tier 1 Sawmill"]
        self.assertFalse(sp.industry_plan(self.p,self.r))
        self.r["stock"]={"Stone":1000,"Wood":100}
        self.assertTrue(sp.industry_plan(self.p,self.r))
        self.r["workers"]=800
        self.assertFalse(sp.industry_plan(self.p,self.r))

    def test_complementary_roles_are_optional(self):
        focus=Counter({("A","Farmland"):1})
        self.r["focus"]=["Stone"]
        def preferred(score):
            return sp.preferred(self.p,self.r,{"Industrial":200,"Farmland":score,"Mineral Town":40},focus)
        self.assertEqual(preferred(45),"Mineral Town")
        self.assertEqual(preferred(100),"Farmland")

    def test_switch_needs_second_review(self):
        self.p["specialization"]="Farmland"
        with patch.object(sp,"db",new_callable=MagicMock) as db, patch.object(sp,"project_focus") as project:
            db.houses.find.return_value=[dict(id="aa",name="A")]
            db.strategies.snapshot.return_value=[dict(_id="aa",assessment=dict(towns={"a":self.r}))]
            db.province_details.update_one.side_effect=lambda query,fields:self.p.update(fields)
            project.side_effect=lambda *args:{"Farmland":5,"Mineral Town":50}
            sp.review([self.p],set(),52*WEEK)
            self.assertNotIn("transition",self.p)
            sp.review([self.p],set(),78*WEEK)
            self.assertEqual(self.p["transition"],dict(target="Mineral Town",left=52))

    def test_commercial_opportunity(self):
        self.r.update(production={"Wood":60},processing=[dict(product="Planks",source="Wood",used=20)])
        def score():
            return sp.project_focus(self.p,{"max_wood_input_per_tick":20,"wood_to_planks_rate":.6},
                                     1,self.r,{"a":self.r},{},False)["Industrial"]
        original=score()
        self.r["market_potential"]={"Planks":8}
        self.assertGreater(score(),original)
