"""Metal logistics and garrison safeguards."""
import unittest
from unittest.mock import patch

from game import garrisons
from game.siege import affordable_wall
from game.planning import plan_metal_supply


class MetalPlanning(unittest.TestCase):
    def test_citadel_requires_sustainable_materials(self):
        town = dict(walls=2,stockpiles={"Slabs":1500,"Metal":1000,"Tools":600})
        report = dict(production={"Slabs":90,"Metal":42,"Tools":16},use={"Metal":15})
        self.assertFalse(affordable_wall(town,report))
        report["production"]["Metal"]=60
        self.assertTrue(affordable_wall(town,report))
        report["exports"]={"Metal":20}
        self.assertFalse(affordable_wall(town,report))

    def test_full_forge_stages_ore_across_connected_towns(self):
        reports = {"mine":dict(stock={"Metal Ore":1400},production={"Metal":13,"Metal Ore":35},
                    use={"Metal":19},processing=[dict(product="Metal",used=26,limit=26)],
                    workers=1900,jobs=2400,targets={})}
        for pid,workers in [("middle",0),("workshop",1800),("isolated",3000)]:
            reports[pid]=dict(stock={},production={},use={},workers=workers,jobs=0,targets={})
        graph={"mine":{"middle"},"middle":{"mine","workshop"}}
        with patch("game.economy.calculate_building_effects",return_value={"benefits":{"ore_to_metal_rate":.5}}):
            plan_metal_supply([{"id":k} for k in reports],reports,graph)
        self.assertEqual(reports["workshop"]["metal_customer"],"mine")
        self.assertNotIn("metal_customer",reports["isolated"])
        self.assertEqual(reports["workshop"]["stock"],{})

    def test_metal_stress_resets_when_imports_cover_upkeep(self):
        r=dict(use={"Metal":19},production={"Metal":13},stock={"Metal":-496})
        self.assertEqual(garrisons.metal_stress(r,{"metal_stress":7}),8)
        r["contracted"]={"Metal":6}
        self.assertEqual(garrisons.metal_stress(r,{"metal_stress":7}),0)

    def test_keep_required_defenders_and_return_only_one_company(self):
        town=dict(id="a",house="A",units={"knight":200})
        report=dict(guard=dict(target=200,stability=80,pending=0),metal_stress=12,stock={"Metal":-20})
        orders=[]
        def issue(p,kind,**data):
            orders.append((kind,data))
            return True
        def review():
            return garrisons.reduce_upkeep([town],{"a":report},{},{"knight":{"upkeep":{"metal":.08}}},issue)
        with patch("game.garrisons.roster",return_value=([],{"knight":200})):
            self.assertIsNone(review())
            report["guard"]["target"]=100
            self.assertEqual(review(),"disband")
        self.assertEqual(orders,[("disband_unit",dict(unit_id="knight",count=100))])

    def test_delivered_ore_is_available_for_its_intended_forge(self):
        from game.rules import load_buildings
        from game.planning import evaluate
        name = "Tier 1 Forge"
        catalog = {b["name"]:b for b in load_buildings() if b["name"]==name}
        r = dict(stock={"Metal Ore":150,"Wood":800,"Stone":800,"Food":1000},
                 production={"Food":120},use={"Food":20},primary="Food",targets={"Metal Ore":150},
                 workers=1800,jobs=100,first={},bottleneck="forge",metal_customer="A")
        project = evaluate({},False,False,catalog,dict(states=[],benefits={}),r,{},None)
        self.assertEqual(project["name"],name)
        r["committed"]={"Metal Ore":100}
        self.assertIsNone(evaluate({},False,False,catalog,dict(states=[],benefits={}),r,{},None))

    def test_stalled_walls_do_not_mask_upkeep(self):
        town = dict(walls=2,wall_work=300)
        r = dict(use={"Metal":19},production={"Metal":13},stock={"Metal":-10})
        self.assertEqual(garrisons.metal_stress(r,{},town),1)
        r.update(use={"Metal":45},stock={"Metal":50,"Slabs":90,"Tools":14})
        self.assertEqual(garrisons.metal_stress(r,{},town),0)

    def test_recovery_deducts_existing_contracts_and_local_supply(self):
        from game.deals import metal_recovery
        plan = {"assessment":{"towns":{"a":{"production":{"Metal":13},"use":{"Metal":19}}}}}
        self.assertEqual(metal_recovery(plan,"a",496,70,1,0),(25,26))
        self.assertEqual(metal_recovery(plan,"a",496,50,1,5),(10,52))
        self.assertEqual(metal_recovery(plan,"a",496,50,1,20),(0,52))
