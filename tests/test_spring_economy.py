import unittest
from game.calendar import weather
from game.specialization import project_focus
from game.planning import evaluate, survey
from game.rules import load_buildings


class SpringEconomy(unittest.TestCase):
    def test_latitude_and_seasonal_extremes(self):
        from game.scenarios import settlement_climates, apply_climate
        from game.engine import town_temperature
        world = dict(vertices=[],edges=[],provinces=[])
        for i,y in enumerate((-100,-50,0,50,100)):
            world["vertices"].extend([dict(id=2*i,y=y-4),dict(id=2*i+1,y=y+4)])
            world["edges"].append(dict(id=i,vertexIds=[2*i,2*i+1]))
            world["provinces"].append(dict(id=i,edgeIds=[i]))
        bases = settlement_climates(world)
        self.assertEqual(bases[0],bases[4])
        self.assertEqual(bases[1],bases[3])
        self.assertLess(bases[0],bases[1])
        self.assertLess(bases[1],bases[2])
        for temp,expected in [(0,[0,10,0]),(50,[35,60,35]),(100,[85,100,85])]:
            towns = [apply_climate(bases[i],temp) for i in (0,2,4)]
            self.assertEqual([p["temperature"] for p in towns],expected)
            self.assertEqual([town_temperature(p,temp) for p in towns],expected)

    def test_industrial_income_and_natural_growth(self):
        from game.treasury import tax_due, weekly_tax, installments
        from game.economy import calculate_population_growth
        town = dict(population=2000, stability=50, tax_rate=20,
                    buildings=["Tier 3 Housing"])
        industrial = dict(town, specialization="Industrial")
        normal = calculate_population_growth(town)
        self.assertGreater(normal, 0)
        self.assertEqual(calculate_population_growth(industrial), normal*1.25)
        self.assertEqual(tax_due(industrial, 1000, 0), (20, 250))
        self.assertEqual(weekly_tax(industrial, 200*installments(1011), 0, 1011)[1], 5)
        for p in (dict(industrial, transition={"target":"Farmland"}),
                  dict(town, specialization="Mineral Town")):
            self.assertEqual(tax_due(p, 1000, 0), (20, 200))
            self.assertEqual(calculate_population_growth(p), normal)
        self.assertEqual(calculate_population_growth(dict(industrial,hunger_weeks=1)), 0)
        self.assertEqual(calculate_population_growth(dict(industrial,stability=-50)), 0)
        self.assertEqual(calculate_population_growth(dict(industrial,population=40000)),
                         calculate_population_growth(dict(town,population=40000)))

    def test_old_calendars_remain_in_phase(self):
        self.assertEqual(weather(0,42)[0],"Winter")
        self.assertEqual(weather(0,42,1)[0],"Spring")
        self.assertGreater(weather(7*10,42,1)[3],weather(0,42,1)[3])

    def test_local_freeze_affects_farms_and_forecasts_only(self):
        from game.economy import calculate_resource_flows
        from game.engine import town_temperature
        from game.provisions import farm_richness
        effects = dict(benefits=dict(food_production=100, mount_production=100))
        for climate, food, mounts in [(49,0,64), (50,0,65), (51,48,66)]:
            town = dict(base_temperature=climate, base_food_richness=100, base_mounts_richness=100)
            town["temperature"] = town_temperature(town,15)
            output = calculate_resource_flows(town,effects)["production"]
            self.assertEqual(output, {"Food":food,"Mounts":mounts})
            self.assertEqual(farm_richness(100,town["temperature"]),food)

    def test_winter_wood_and_forecasts(self):
        from game.economy import calculate_resource_flows
        from game.shortages import forecast
        effects = dict(states=[], benefits=dict(wood_production=120))
        town = dict(name="Trial", population=2000, temperature=50,
                    richness=dict(Wood=100), stockpiles=dict(Wood=40, Food=500))
        flows = calculate_resource_flows(town, effects)
        for temp, wood, heat in [(0,30,99),(5,45,79),(10,60,79),(11,62,59),
                                 (25,90,59),(26,91,30),(50,120,30),(51,120,0)]:
            with self.subTest(temp=temp):
                actual = calculate_resource_flows(dict(town,temperature=temp), effects)
                self.assertEqual(actual["production"]["Wood"], wood)
                self.assertEqual(actual["consumption"].get("Wood",0), heat)
                plan = survey(town, effects, flows, [temp]*52)
                self.assertEqual(plan["annual_output"]["Wood"], wood*52)
                self.assertEqual(plan["outlook"]["4"]["Wood"], 40+4*(wood-heat))
        warning = forecast(town, effects, flows, flows["local_net_production"], [0]*5, [])
        self.assertEqual(warning["Wood"], 3)

    def test_farm_forecast_includes_focus(self):
        effects = dict(states=[],benefits=dict(food_production=100))
        flows = dict(production={},consumption={},workshops=[],labor=dict(ratio=1,jobs=0,available=10))
        def output(focus):
            return survey(dict(specialization=focus,base_food_richness=100,name="Trial"),
                          effects,flows,[50]*52)["annual_output"]["Food"]
        self.assertEqual(output("Farmland"),135*52)
        self.assertEqual(output("Industrial"),75*52)

    def test_industry_needs_feedstock(self):
        benefits = dict(ore_to_metal_rate=.7,max_ore_input_per_tick=80)
        r = dict(stock={},production={"Food":50},use={},targets={},industry_hub=True)
        def best():
            scores = project_focus({},benefits,1,r,{"a":r},{},False)
            return max(scores,key=scores.get)
        self.assertEqual(best(),"Farmland")
        r["stock"]["Metal Ore"] = 6000
        self.assertEqual(best(),"Industrial")

    def test_guard_pressure_cannot_bypass_metal_budget(self):
        catalog = {b["name"]:b for b in load_buildings() if b["name"]=="Barracks"}
        r = dict(stock=dict(Food=2000,Wood=2000,Stone=2000),production=dict(Food=100),
                 use=dict(Food=30),primary="Food",targets={},workers=5000,jobs=0,first={},
                 guard=dict(shortage=3,risk=4))
        def project():
            return evaluate({},True,True,catalog,dict(states=[],benefits={}),r,{},None)
        self.assertIsNone(project())
        self.assertEqual(r["targets"].get("Metal",0),0)
        r["stock"]["Metal"]=26
        self.assertEqual(project()["name"],"Barracks")

    def test_ore_stockpile_and_missing_forge(self):
        from game.planning import plan_metal_supply
        town = dict(id="a")
        r = dict(stock={"Metal Ore":1777,"Metal":20},use={"Metal":8},production={"Metal Ore":35})
        plan_metal_supply([town],{"a":r})
        self.assertEqual(r["bottleneck"],"forge")

    def test_idle_forge_forecasts_ore(self):
        from game.planning import plan_metal_supply
        town = dict(id="a",buildings_state=[dict(name="Tier 2 Forge",status="finished")])
        r = dict(stock={},production={},use={"Metal":14},targets={},
                 processing=[dict(product="Metal",limit=80,used=0)])
        plan_metal_supply([town],{"a":r})
        self.assertEqual(r["bottleneck"],"mine")
        self.assertEqual(r["ore_demand"],40)
        self.assertEqual(r["targets"]["Metal Ore"],320)

    def test_smith_stops_at_buffer_for_ai_only(self):
        from game.economy import calculate_building_effects,calculate_resource_flows
        town = dict(id="a",house="A",population=5000,units={},stockpiles=dict(Tools=500,Metal=200,Stone=6,Planks=3),
                    buildings_state=[dict(name="Tier 1 Smith",status="finished")],
                    smith_reserve=dict(house="A",amount=8,tool_target=200))
        effects = calculate_building_effects(town)
        def used():
            return calculate_resource_flows(town,effects)["workshops"][0]["used"]
        self.assertEqual(used(),0)
        town["house"]="B"
        self.assertGreater(used(),0)

    def test_understaffed_forge_prefers_reachable_mine(self):
        from game.planning import plan_metal_supply
        towns = [dict(id="a",buildings_state=[dict(name="Tier 2 Forge",status="finished")]),
                 dict(id="b"),dict(id="c",richness={"Metal Ore":140})]
        reports = {p["id"]:dict(stock={},production={},use={},targets={},workers=500,jobs=0) for p in towns}
        reports["a"].update(use={"Metal":14},jobs=600,processing=[dict(product="Metal",limit=60,used=0)])
        plan_metal_supply(towns,reports,{"a":{"b"}})
        self.assertEqual(reports["b"]["bottleneck"],"mine")
        self.assertNotIn("bottleneck",reports["c"])

    def test_overworked_mine_can_supply_a_neighboring_forge(self):
        from game.planning import plan_metal_supply
        reports = {"a":dict(stock={"Metal Ore":5000},production={"Metal Ore":170},use={"Metal":19},
                            workers=2800,jobs=4000,targets={}),
                   "b":dict(stock={},production={},use={},workers=1800,jobs=1100,targets={})}
        plan_metal_supply([dict(id="a"),dict(id="b")],reports,{"a":{"b"}})
        self.assertEqual(reports["b"]["bottleneck"],"forge")
        self.assertGreaterEqual(reports["b"]["targets"]["Metal Ore"],120)
        self.assertGreaterEqual(reports["a"]["targets"]["Metal"],19*12)
        self.assertEqual(reports["b"]["stock"],{})
