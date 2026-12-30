"""Industrial recovery and district operating costs."""
from unittest import TestCase
from unittest.mock import patch, Mock

from game.economy import calculate_resource_flows, calculate_building_effects, ResourceLedger
from game.industry import prepare, protects_project, upkeep_gap
from game.planning import evaluate, survey
from game.rules import load_buildings
from game.specialization import project_focus
from game.trade_terms import proposal
from game.policies import prioritize

CATALOG = {b["name"]:b for b in load_buildings()}


def town(*names, **stock):
    return dict(id="a", name="Test", population=10000, temperature=55,
                stockpiles=stock, richness={"Stone":100},
                buildings_state=[dict(name=n,status="finished") for n in names])


def report_for(p):
    e = calculate_building_effects(p)
    return survey(p,e,calculate_resource_flows(p,e),[55]*52)


class RecoveryTests(TestCase):
    def test_metal_before_tools(self):
        for kind in ("Farm", "Forester", "Quarry", "Stable"):
            bills = [CATALOG[f"Tier {n} {kind}"]["upkeep"] for n in range(3,7)]
            self.assertEqual([bill.get("metal",0) for bill in bills],[0,2,4,8])
            self.assertEqual([bill.get("tools",0) for bill in bills[:2]],[0,1])
            self.assertTrue(all(bill.get("tools",0)>1 for bill in bills[2:]))
        for qty in range(3):
            p = town("Tier 4 Farm",Metal=qty,Planks=12,Slabs=10,Mounts=18,Tools=1)
            p["base_food_richness"]=100
            f = calculate_resource_flows(p,calculate_building_effects(p))
            self.assertEqual(f["operation"].get("Food",1),qty/2)
            self.assertEqual(f["consumption"]["Metal"],qty)
            self.assertEqual(report_for(p)["use"]["Metal"],2)

    def test_upkeep_scales_and_never_borrows(self):
        for wood in range(5):
            p = town("Tier 1 Quarry", Wood=wood, Mounts=1)
            ledger = ResourceLedger()
            flows = calculate_resource_flows(p,calculate_building_effects(p,ledger),ledger=ledger)
            self.assertEqual(flows["production"]["Stone"],wood*15)
            self.assertEqual(flows["consumption"]["Wood"],wood)
            self.assertEqual(sum(ledger.rows["Wood"].values()),-wood)
            self.assertEqual(report_for(p)["use"]["Wood"],4)

    def test_hungry_town_protects_the_harvest(self):
        p = town("Tier 1 Housing","Tier 1 Farm", Wood=4, Stone=4, Mounts=1)
        p.update(hunger_weeks=1,base_food_richness=100,temperature=75)
        f = calculate_resource_flows(p,calculate_building_effects(p))
        self.assertEqual(f["production"]["Food"],138)
        self.assertEqual(f["consumption"]["Wood"],4)
        self.assertEqual(f["unmet_upkeep"]["Wood"],5)

    def test_workshops_restart_on_lower_recipe(self):
        p = town("Tier 3 Sawmill","Tier 3 Stonemill",Wood=500,Stone=500,Mounts=40,Metal=20)
        f = calculate_resource_flows(p,calculate_building_effects(p))
        self.assertEqual(f["production"],dict(Planks=44,Slabs=44))
        self.assertEqual(f["consumption"]["Stone"],72+16)
        self.assertEqual(f["consumption"]["Wood"],72+16)
        self.assertEqual(f["consumption"]["Mounts"],8)
        self.assertEqual(len(f["fallback"]),2)
        p["stockpiles"].update(Planks=6, Slabs=6)
        f = calculate_resource_flows(p,calculate_building_effects(p))
        self.assertEqual(f["production"],dict(Planks=89,Slabs=89))

    def test_house_emergency_does_not_block_local_recovery(self):
        p = town("Tier 2 Sawmill", Stone=600,Wood=1000,Mounts=100,Slabs=300,Food=5000)
        r = report_for(p)
        r["use"]["Planks"] = 50
        r["contracted"] = {"Wood":120}
        prepare(p,r,CATALOG)
        self.assertEqual(r["recovery"],"sawmill")
        self.assertEqual(r["recovery_bill"],{"Slabs":140,"Stone":84})
        plan = dict(emergency=True,traits={"ambition":50},objective="Secure provisions")
        result = evaluate(p,False,False,CATALOG,calculate_building_effects(p),r,{},plan)
        self.assertEqual(result["name"],"Tier 3 Sawmill")

    def test_reserves_cover_costs_and_drawdown(self):
        p = town("Tier 3 Sawmill",Wood=700,Stone=1000,Mounts=90,Metal=20,Slabs=200)
        r = report_for(p)
        r["use"].update(Planks=100,Slabs=6)
        prepare(p,r,CATALOG)
        self.assertEqual(r["recovery_bill"],dict(Slabs=396,Stone=180,Tools=72))
        self.assertEqual(r["industrial_reserve"]["Slabs"],450)
        self.assertTrue(protects_project(r,"barracks",{"Slabs":50},p["stockpiles"]))
        self.assertFalse(protects_project(r,"sawmill",{"Slabs":396},p["stockpiles"]))
        self.assertGreaterEqual(r["targets"]["Slabs"],450)

    def test_new_demand_prompts_supplier_or_imports(self):
        p = town("Tier 2 Farm",Food=10000,Wood=800,Stone=800,Mounts=600)
        r = report_for(p)
        new,old = CATALOG["Tier 3 Farm"],CATALOG["Tier 2 Farm"]
        self.assertEqual(upkeep_gap(r,new,old),"Planks")
        prepare(p,r,CATALOG,{"expansion_needs":{"Planks":new["name"]}})
        self.assertEqual(r["recovery"],"sawmill")
        r["contracted"] = dict(Planks=4,Slabs=3)
        self.assertIsNone(upkeep_gap(r,new,old))

    def test_building_purchase_and_recurring_upkeep(self):
        plan = dict(assessment=dict(towns={"a":dict(recovery_bill={"Tools":72},targets={"Tools":72})}))
        self.assertEqual(proposal(plan,"a","Tools",72,0,70,"Trusted")[1],1)
        self.assertGreaterEqual(proposal(plan,"a","Tools",72,3,70,"Trusted")[1],10)

    def test_stalled_work_pauses_then_resumes(self):
        p = town("Tier 3 Stable",Planks=0,Slabs=0)
        p["buildings_state"][0].update(status="upgrading",remaining_ticks=4)
        r = dict(recovery="sawmill",use={},industrial_reserve={"Slabs":140})
        with patch("game.policies.db",new=Mock()):
            prioritize(p,r,CATALOG,False)
            self.assertEqual(p["buildings_state"][0]["priority"],"Paused")
            self.assertFalse(calculate_building_effects(p)["projects"])
            prioritize(p,dict(use={}),CATALOG,False)
            self.assertNotEqual(p["buildings_state"][0]["priority"],"Paused")
            self.assertEqual(p["buildings_state"][0]["remaining_ticks"],4)

    def test_industrial_incentive_values_tax_income(self):
        p = town("Tier 3 Housing")
        r = report_for(p)
        def scores(tax):
            return project_focus(dict(p,tax_rate=tax),{},1,r,{"a":r},{},False)
        self.assertGreater(scores(25)["Industrial"],scores(0)["Industrial"])
