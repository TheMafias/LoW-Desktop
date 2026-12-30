import unittest
from collections import Counter
import test_realm
from game import siege, military, orders, specialization, field, warnings, commitments, strategy
from game.storage import db
from game.combat import strength
from game.logistics import Logistics
from game.engine import run_resource_tick
from helpers.units_helper import load_all_units


class Overhaul(unittest.TestCase):
    setUp=test_realm.RealmTests.setUp
    panel=test_realm.RealmTests.panel
    post=test_realm.RealmTests.post
    form_army=test_realm.RealmTests.form_army

    def town(self,pid="p4"):
        return db.province_details.find_one({"id":pid})

    def update(self,**fields):
        db.province_details.update_one({"id":"p4"},fields)

    def test_reserve_agreements(self):
        from routes.realm import agreement_exports, reserve_projection
        from game.economy import ResourceLedger
        towns = {"p4":dict(self.town(), owned=True), "p5":dict(self.town("p5"), owned=False)}
        houses = list(db.houses.find())
        deal = dict(origin="p5",destination="p4",sender="Arden",receiver="Rowan",
                    resource="Food",amount=30,started=0,duration=10,next_due=7,
                    payments={"Metal":6,"Wood":13,"Gold":3})
        def due(turn):
            return agreement_exports([deal],turn,towns,houses,{"Rowan"}).get("p4",[])
        self.assertEqual(due(7)[0][1],{"Metal":6,"Wood":13,"Mounts":7})
        self.assertFalse(due(70))
        deal["successor"] = dict(deal,payments={"Tools":3},signed=True,ships=1)
        self.assertEqual(due(70)[0][1],{"Tools":3})
        flows = dict(storage=dict(lost={"Wood":2},removed={}),production={},consumption={})
        town = dict(towns["p4"],stockpiles=dict(Wood=50,Metal=7,Mounts=7))
        trace = ResourceLedger()
        net,lines = reserve_projection(town,flows,{"Wood":-2,"Food":4},
            [("Food","Import from Arden",4)],due(7),trace)
        self.assertEqual(net,{"Food":4,"Wood":-15,"Metal":-6,"Mounts":-7})
        self.assertEqual(sum(trace.rows["Wood"].values()),-13)
        self.assertEqual(sum(v for _,v in lines["Wood"]),-15)
        town["stockpiles"]["Mounts"]=6
        self.assertEqual(reserve_projection(town,flows,{},[],due(7),None)[0],{})

    def test_barracks_waiting_list(self):
        self.update(buildings_state=[dict(name="Barracks",status="finished")],
                    stockpiles=dict(Food=100),units={})
        url="/province/p4/commands"
        for _ in range(3):
            self.post(url,command_type="train_unit",unit_id="militia",count=1)
        self.assertIn("0 training · 3 waiting",self.panel("military"))
        self.assertEqual(orders.run_house_command_tick()["completed"],3)
        page=self.panel("military")
        self.assertIn("1 training · 2 waiting",page)
        self.assertIn('aria-label="Recruit Militia" >Queue</button>',page)
        jobs=self.town()["units_state"]
        self.assertEqual(self.town()["stockpiles"]["Food"],25)
        self.post(url,command_type="cancel_training",slot=1,unit_id="militia",
                  training_id=jobs[1]["training_id"])
        self.assertEqual(military.run_unit_training_tick()["completed"],100)
        self.assertEqual(self.town()["units_state"],jobs[2:])
        self.assertEqual(military.run_unit_training_tick()["completed"],100)
        self.assertEqual(self.town()["units"]["militia"],200)
        self.assertEqual(self.town()["units_state"],[])

    def test_batches_and_cancel(self):
        self.update(units={"militia":300},buildings_state=[dict(name="Tier 3 Barracks",status="finished")],
                    stockpiles=dict(Metal=168))
        before=self.town()["population"]
        def train():
            return orders.apply_house_command(dict(command_type="train_unit",house_name="Rowan",province_id="p4",
                payload=dict(unit_id="house_footman")),None,[],{},{} )["status"]
        for _ in range(3):
            self.assertEqual(train(),"completed")
        self.assertEqual(train(),"failed")
        p=self.town()
        self.assertEqual(p["units"]["militia"],0)
        self.assertEqual(p["stockpiles"]["Metal"],0)
        self.assertEqual(p["population"],before)
        self.post("/province/p4/commands",command_type="cancel_training",slot=1,
                  training_id=p["units_state"][1]["training_id"],unit_id="house_footman")
        for _ in range(6):
            military.run_unit_training_tick()
        self.assertEqual(self.town()["units"],{"militia":100})
        military.run_unit_training_tick()
        self.assertEqual(self.town()["units"],{"militia":100,"house_footman":200})
        self.assertEqual(self.town()["population"],before)

    def test_proportional(self):
        units=load_all_units()
        stock=Counter(Food=10,Metal=4,Tools=1)
        self.assertEqual(field.allocate({"house_knight":50},stock,units),({},False))
        self.assertFalse(+stock)
        short,hungry=field.allocate({"house_knight":100},Counter(Food=20,Metal=4,Tools=1),units)
        self.assertEqual(short,{"house_knight":50})
        self.assertFalse(hungry)
        self.assertEqual(strength({"militia":100},{},units,short={"militia":100}),100)
        self.assertEqual(field.raid_rates(400,400),(.25,.01,.0025))
        self.assertEqual(field.raid_rates(400,0),(.5,0,0))

    def test_condition(self):
        p=dict(walls=2,wall_condition=50)
        self.assertEqual(siege.wall_bonus(p),50)
        self.assertEqual(siege.wall_bonus(p,True),17.5)
        for n,want in [(1,51),(.5,49),(0,48)]:
            got=siege.maintenance(p,dict(Stone=8*n,Slabs=3*n),{},None)
            self.assertEqual(got["wall_condition"],want)
        self.assertEqual(siege.maintenance(dict(p,siege=True),dict(Stone=8,Slabs=3),{},None)["wall_condition"],50)
        self.update(stockpiles={"Wood":0})
        siege.fortify(self.town())
        run_resource_tick()
        self.assertFalse(self.town()["wall_funded"])
        self.assertEqual(self.town()["wall_work"],13)

    def test_specialization(self):
        self.update(buildings_state=[dict(name="Tier 3 Housing",status="finished")])
        specialization.choose(self.town(),"Farmland")
        self.assertEqual(specialization.multiplier(self.town(),"Food"),1)
        for i in range(52):
            specialization.review([self.town()],{"Rowan"},i*7)
        self.assertEqual(specialization.multiplier(self.town(),"Food"),1.35)
        specialization.choose(self.town(),"Industrial")
        for k in ("Food","Planks","Stone"):
            self.assertEqual(specialization.multiplier(self.town(),k),.75)
        self.assertEqual(specialization.multiplier(self.town(),"Luxuries"),1)

    def test_soldier_migration(self):
        from game.soldiers import migrate
        self.update(units={"militia":3},formations=[dict(id="a",owner_house="Rowan",force=dict(militia=2),homes=dict(militia=["p4","p4"]))])
        db.army_supply.insert_one(dict(_id="a",food=30))
        db.campaign.update_one({"_id":"info"},{"soldiers":False})
        migrate()
        migrate()
        p=self.town()
        self.assertEqual(p["units"]["militia"],300)
        self.assertEqual(p["formations"][0]["force"]["militia"],200)
        self.assertEqual(db.army_supply.find_one()["stores"]["Food"],30)
        orders.disband(p,"Rowan",[("militia","p4",13)])
        self.assertEqual(self.town()["population"],p["population"]+13)

    def test_warning(self):
        warnings.offense("Rowan","Arden","raid",7,"a")
        key=db.incidents.find_one()["_id"]
        warnings.change("Rowan",key,"issue",7)
        warnings.change("Arden",key,"accept",14)
        warnings.review(21)
        self.assertEqual(db.incidents.find_one()["status"],"accepted")
        warnings.review(28)
        self.assertEqual(db.incidents.find_one()["status"],"fulfilled")

    def test_persistent(self):
        db.marriages.insert_one(dict(pair=["Rowan","Arden"],pact="mutual"))
        commitments.refresh(7)
        def value(turn):
            h=db.houses.find_one({"name":"Rowan"})
            events=strategy.feelings(h,dict(honor=50,vengefulness=50),turn,[])
            return next(e["value"] for e in events if e["event"]=="Dynastic marriage")
        self.assertEqual(value(7000),15)
        db.marriages.delete_one({})
        commitments.refresh(7000)
        self.assertLess(value(7400),15)

    def test_crossing(self):
        self.update(units={"militia":200})
        self.form_army(militia=200)
        key=self.town()["formations"][0]["id"]
        db.province_details.update_one({"id":"p5"},dict(units={"militia":100}))
        self.post("/api/armies/"+key+"/supply",raid_target="p5")
        net=Logistics()
        self.assertEqual(net.crossing("p4","p5","Arden")[1],.5)
        for _ in range(2):
            goods=Counter(Food=100)
            net.intercept_goods("p4","p5","Arden",goods,False)
            self.assertEqual(goods["Food"],50)
        self.assertEqual(net.armies[key]["stores"]["Food"],100)
        self.assertEqual(net.crossing("p4","p1","Arden")[1],0)
        self.assertIn("Raiding",self.panel("military"))

    def test_stores(self):
        self.update(units={"militia":500},stockpiles=dict(Food=1000))
        self.form_army(militia=500)
        run_resource_tick()
        self.assertEqual(db.army_supply.find_one()["stores"]["Food"],300)

    def test_trade_notification_opens_once_and_does_not_decline(self):
        from game.bulletin import bulletin
        other=db.province_details.find_one({"house":"Arden"})
        db.trade_offers.insert_one(dict(_id="invite",receiver="Arden",sender="Rowan",
            origin="p4",destination=other["id"],expires=28,amount=20,resource="Food",
            gold=50,weekly=False,request=True,path=["p4",other["id"]],mounts=7))
        self.panel("province")
        entry=next(e for e in bulletin()["events"] if e.get("problem")=="offer-invite")
        target=self.post("/api/notifications/read",notice=entry["id"])
        self.assertEqual(target,dict(panel="trade",province="p4",tab="Negotiations",offer="invite"))
        self.assertIn('data-negotiation="invite"',self.panel("trade"))
        self.assertTrue(next(e for e in bulletin()["events"] if e["id"]==entry["id"])["read"])

    def test_diplomacy_notices_skip_the_house_picker(self):
        from game.bulletin import publish, diplomatic_report, bulletin
        for message,tab in [
                ("Arden warns Rowan · Cease raiding our territory · pending","Military"),
                ("Rowan declared war on Arden · Land grab.","Military"),
                ("Arden sent a call request. Review it in Diplomacy within four weeks.","Military"),
                ("Arden imposed a transit restriction. You may retaliate.","Economy"),
                ("Arden accepted the aid request.","Economy")]:
            key, = publish([("alert",message,None,"diplomacy")])
            result = self.post("/api/notifications/open",notice=key)
            self.assertEqual(result["house_tab"],tab)
            self.assertEqual(self.town(result["province"])["house"],"Arden")
        key, = publish([diplomatic_report("news","Request expired.","Arden","Politics")])
        target = self.post("/api/notifications/open",notice=key)
        self.assertEqual(self.town(target["province"])["house"],"Arden")
        self.assertEqual(target["house_tab"],"Politics")
        self.assertFalse(bulletin()["events"][0]["read"])
        key, = publish([("news","Request expired.",None,"diplomacy")])
        self.assertEqual(self.post("/api/notifications/open",notice=key)["panel"],"events")

    def test_marriage_notice_opens_partner_politics(self):
        from game.bulletin import publish, bulletin
        for message in ("Arden accepted the marriage request.", "Arden refused the marriage request.",
                        "Arden sent a marriage request. Review it in Diplomacy within four weeks."):
            key, = publish([("news",message,None,"diplomacy")])
            target = self.post("/api/notifications/open",notice=key)
            self.assertEqual(target["panel"],"province")
            self.assertEqual(target["house_tab"],"Politics")
            self.assertEqual(self.town(target["province"])["house"],"Arden")
            self.assertFalse(next(r["read"] for r in bulletin()["events"] if r["id"]==key))

    def test_renewal_preview_replaces_current_shipments(self):
        from routes.realm import trade_previews
        deal = dict(_id="old",origin="p4",destination="p5",amount=43,resource="Food",
                    payments={"Metal Ore":31},started=0,duration=10,next_due=7)
        proposal = dict(deal,_id="new",renewal="old",amount=27)
        data = dict(agreements=[deal],offers=[proposal],gold=dict(estimate=1),trade_reserves={"p4":{}})
        index = {"p4":dict(self.town(),owned=True,scheduled_exports=["old"]),
                 "p5":dict(self.town("p5"),owned=False)}
        trade_previews(data,index,[dict(origin="p5",destination="p4",resource="Metal Ore",amount=31)],0)
        self.assertEqual(proposal["preview"]["prior"],{"Food":-43,"Mounts":-15,"Metal Ore":31})
        data["agreements"]=[]
        trade_previews(data,index,[],70)
        self.assertEqual(proposal["preview"]["prior"],{})

    def test_foreign_province_profile(self):
        other = db.province_details.find_one({"house":"Arden"})
        panel = self.panel("province",other["id"])
        self.assertIn('id="house-profile" data-profile-id="arden"',panel)
        self.assertIn("House Arden",panel)
        for name in ("Economy","Military","Politics"):
            self.assertIn('data-profile-tab="'+name+'"',panel)
        self.assertNotIn("data-open-house",self.panel("province","p4"))
        self.assertNotIn('data-profile-go="diplomacy"',panel)
        header = panel.split('class="place foreign-place"')[1].split("data-open-house")[0]
        self.assertIn('class="terrain-facts"',header)
        economy, military = panel.split('id="profile-Economy"')[1].split('id="profile-Military"')
        military, politics = military.split('id="profile-Politics"')
        self.assertIn('name="suppliers" value="Arden"',economy)
        self.assertIn('action="/houses/arden/declare-war"',military)
        self.assertIn('value="marriage"',politics)
        self.assertIn('Intrigue',politics)
        self.assertNotIn('declare-war',economy)
        self.assertNotIn('value="marriage"',military)

    def test_house_directory_links_to_new_profiles(self):
        panel = self.panel("diplomacy")
        self.assertIn('class="house-directory"', panel)
        self.assertIn('data-house-town=', panel)
        self.assertNotIn('class="diplomat"', panel)

    def test_open_preserves_dispatch_until_explicitly_read(self):
        from game.bulletin import publish
        key, = publish([("news", "Forge ready for work", "p4", "construction")])
        self.assertIn("Forge ready for work", self.panel("events").split('data-section="Unread"')[1].split("</section>")[0])
        self.assertEqual(self.post("/api/notifications/open",notice=key)["panel"],"build")
        panel = self.panel("events")
        self.assertIn("Forge ready for work",panel.split('data-section="Unread"')[1].split("</section>")[0])
        self.assertIn(key,panel.split('id="notice-template"')[1].split("</template>")[0])
        self.assertEqual(self.post("/api/notifications/read",notice=key)["panel"],"build")
        panel = self.panel("events")
        self.assertNotIn("Forge ready for work",panel.split('data-section="Unread"')[1].split("</section>")[0])
        self.assertIn("Forge ready for work",panel.split('data-section="History"')[1])
        self.assertNotIn(key,panel.split('id="notice-template"')[1].split("</template>")[0])

    def test_warning_retains_week_and_dismissal(self):
        from game.bulletin import bulletin,reconcile
        issues = {"stock-p4":dict(category="economy",message="Food running low",province="p4")}
        reconcile(issues,7)
        first = bulletin()["events"][0]
        self.post("/api/notifications/read",notice=first["id"])
        reconcile(issues,21)
        updated = bulletin()["events"][0]
        self.assertTrue(updated["read"])
        self.assertEqual(updated["date"],first["date"])
        reconcile({},28)
        reconcile(issues,35)
        new = bulletin()["events"][0]
        self.assertFalse(new["read"])
        self.assertNotEqual(new["date"],first["date"])

    def test_depletion(self):
        self.update(units={"house_knight":100},stockpiles=dict(Food=0,Tools=0,Metal=0),buildings=[],buildings_state=[])
        self.panel("province")
        from game.bulletin import bulletin
        rows=[e for e in bulletin()["events"] if e.get("problem")=="stock-p4"]
        self.assertEqual(len(rows),1)
        self.assertTrue(all(k in rows[0]["message"] for k in ("Food","Tools","Metal")))
        self.assertEqual(self.post("/api/notifications/read",notice=rows[0]["id"])["panel"],"province")
        self.panel("province")
        self.assertFalse(any(not e["read"] for e in bulletin()["events"] if e.get("problem")=="stock-p4"))

    def test_bombardment(self):
        from game.diplomacy import change
        change("Rowan","Arden","war",0,aggressor="Rowan",reason="land")
        self.update(stockpiles={})
        db.province_details.update_one({"id":"p5"},dict(walls=3,wall_condition=100,
            siege=dict(army="camp",attacker="Rowan",weeks=1,hunger=0),
            stockpiles=dict(Slabs=500,Metal=500,Tools=500,Food=1000)))
        db.unit_movements.insert_one(dict(army_id="camp",army_name="Stone",owner_house="Rowan",
          owner_id=None,unit_id="trebuchet",count=1000,route=["p4","p5"],route_step=1,
          origin_province_id="p4",current_province_id="p5",destination_province_id="p5",
          target_house="Arden",attack=True,besieging=True,status="moving"))
        db.army_supply.insert_one(dict(_id="camp",stores=dict(Food=400,Stone=200,Planks=100,Metal=40,Tools=20)))
        self.assertIn("Stone",self.panel("province","p5"))
        run_resource_tick()
        self.assertEqual(self.town("p5")["wall_condition"],97.5)
        self.assertGreaterEqual(db.army_supply.find_one({"_id":"camp"})["food"],200)
        self.assertEqual(next(military.armies(db.unit_movements.find(),load_all_units()))["speed"],.5)
        db.army_supply.update_one({"_id":"camp"},{"stores":{"Food":300}})
        run_resource_tick()
        self.assertEqual(self.town("p5")["wall_condition"],97.5)

    def test_remote_cargo_once(self):
        self.update(units={"militia":100},stockpiles={})
        self.form_army(militia=100)
        key=self.town()["formations"][0]["id"]
        for p in db.province_details.find({"house":"Rowan"}):
            if p["id"]!="p4":
                db.province_details.update_one({"id":p["id"]},dict(stockpiles={"Food":1000},units={}))
        run_resource_tick()
        convoys=list(db.military_freight.find({"army":key}))
        self.assertTrue(convoys)
        self.assertEqual(db.army_supply.find_one({"_id":key})["food"],0)
        self.assertLessEqual(sum(c["cargo"]["Food"] for c in convoys),100)
        for _ in range(3):
            run_resource_tick()
        for t in convoys:
            self.assertIsNone(db.military_freight.find_one({"_id":t["_id"]}))
        self.assertLessEqual(db.army_supply.find_one({"_id":key})["food"],60)

    def test_military_caravan_interception_and_delivery(self):
        self.update(units={"militia":200})
        self.form_army(militia=200)
        key=self.town()["formations"][0]["id"]
        self.post("/api/armies/"+key+"/supply",raid_target="p5")
        db.province_details.update_one({"id":"p5"},dict(units={"militia":100}))
        db.military_freight.insert_one(dict(owner="Arden",army=None,path=["p4","p5"],step=0,cargo={"Food":100}))
        net=Logistics()
        net.graph={"p4":{"p5"},"p5":{"p4"}}
        net.transit(True)
        self.assertEqual(net.armies[key]["stores"]["Food"],50)
        self.assertEqual(net.returns["p5"]["Food"],50)
        self.assertFalse(list(db.military_freight.find()))
        self.assertTrue(db.grievances.find_one({"owner":"Arden","target":"Rowan"}))

    def test_industry_keeps_conversion(self):
        from game.economy import calculate_building_effects,calculate_resource_flows
        p=self.town()
        p.update(stockpiles=dict(Wood=500,Stone=6,Mounts=1),buildings_state=[dict(name="Tier 1 Sawmill",status="finished")])
        for spec,limit in [(None,30),("Industrial",40),("Farmland",22)]:
            p["specialization"]=spec
            flows=calculate_resource_flows(p,calculate_building_effects(p))
            work=flows["workshops"][0]
            self.assertEqual(work["used"],limit)
            self.assertEqual(work["made"],int(.6*limit))

    def test_estate_gate(self):
        self.update(buildings_state=[dict(name="Tier 3 Housing",status="finished")])
        self.assertEqual(test_realm.RealmTests.advance(self)["specialize"],"p4")
        self.post("/province/p4/commands",command_type="specialize",target="Industrial")
        self.assertEqual(test_realm.RealmTests.advance(self)["turn"],7)
        self.post("/province/p4/commands",command_type="specialize",target="Mineral Town")
        self.assertEqual(self.town()["transition"]["left"],52)

    def test_partial_commercial_delivery(self):
        from game.caravans import freight_plan
        self.update(units={"militia":200})
        self.form_army(militia=200)
        key=self.town()["formations"][0]["id"]
        self.post("/api/armies/"+key+"/supply",raid_target="p5")
        db.province_details.update_one({"id":"p5"},dict(units={"militia":100}))
        for _ in range(2):
            db.caravans.insert_one(dict(sender="Arden",receiver="Arden",origin="p4",destination="p5",
                path=["p4","p5"],step=0,amount=100,automatic=False,resource="Food",mounts=0))
        from unittest.mock import patch
        network=Logistics()
        with patch("game.caravans.roads",return_value=({"p4":["p5"],"p5":["p4"]},{})):
            freight=freight_plan({},commit=True,logistics=network)
        self.assertEqual(freight[0]["p5"]["Food"],100)
        self.assertEqual(network.armies[key]["stores"]["Food"],100)
        self.assertFalse(list(db.caravans.find()))

    def test_mixed_raid(self):
        self.update(units={"militia":300})
        self.form_army(militia=100)
        self.post("/province/p4/commands",command_type="organize",army_name="Second",force_militia=200)
        for a in self.town()["formations"]:
            self.post("/api/armies/"+a["id"]+"/supply",raid_target="p5")
        db.province_details.update_one({"id":"p5"},dict(units={"militia":300},stockpiles=dict(Food=500)))
        net=Logistics()
        net.plan(({}, {}, []))
        self.assertEqual(net.raided["p5"],.25)
        flows=dict(production=dict(Food=600),total_net_production=dict(Food=540))
        amounts=[a["stores"]["Food"] for a in net.raiders["p5"]]
        net.seize(self.town("p5"),flows,None)
        self.assertEqual(flows["total_net_production"]["Food"],390)
        self.assertEqual(sorted(a["stores"]["Food"]-n for n,a in zip(amounts,net.raiders["p5"])),[50,100])
        for army in net.raiders["p5"]:
            seized,kept,sent=net.raid_shares(army)["settlement"]["Food"]
            self.assertAlmostEqual(seized,kept+sent)
            self.assertIn(f"Food   {seized:.2f}",net.raid_tip(army["id"]))

    def test_previous_interceptions_are_separate(self):
        self.update(units={"militia":100})
        self.form_army(militia=100)
        key=self.town()["formations"][0]["id"]
        self.post("/api/armies/"+key+"/supply",raid_target="p5")
        db.province_details.update_one({"id":"p5"},{"units":{}})
        net=Logistics()
        net.intercept_goods("p4","p5","Arden",{"Wood":19},True,trip={"_id":"test"})
        net.plan(({}, {}, []))
        net.resolve()
        next_week=Logistics()
        next_week.plan(({}, {}, []))
        tip=next_week.raid_tip(key)
        self.assertIn("Caravans intercepted last week · 1",tip)
        self.assertIn("Wood   19.00 · 0.00 · 19.00",tip)
        next_week.resolve()
        self.assertEqual(db.army_supply.find_one({"_id":key})["interceptions"],0)

    def test_field_starvation(self):
        self.update(units={"militia":100})
        self.form_army(militia=100)
        for _ in range(2):
            for p in db.province_details.find({"house":"Rowan"}):
                db.province_details.update_one({"id":p["id"]},{"stockpiles":{}})
            run_resource_tick()
        self.assertEqual(self.town()["units"]["militia"],80)

    def test_operational_cost(self):
        u=load_all_units()
        self.assertEqual(field.cost(u["trebuchet"],False),dict(Food=.2))
        self.assertEqual(field.cost(u["trebuchet"],True),dict(Food=.2,Stone=.2,Planks=.1,Metal=.04,Tools=.02))
        self.assertEqual(field.allocate({"trebuchet":100},Counter(Food=20),u,True),({"trebuchet":100},False))

