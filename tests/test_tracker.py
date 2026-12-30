"""Regression coverage for physical fishing, construction and diplomatic context."""
from collections import Counter, defaultdict
from types import SimpleNamespace
import unittest

import test_seasons_and_wardens as base
from game import naval, waters, policies, storehouse
from game.economy import calculate_building_effects, calculate_resource_flows
from game.engine import run_building_tick
from game.storage import db


class Tracker(unittest.TestCase):
    setUp=base.KingdomTests.setUp
    naval_towns=base.KingdomTests.naval_towns

    def test_coast_and_shared_catch(self):
        nodes=waters.get()["nodes"]
        self.assertEqual(len(nodes),waters.RULES["bays"]+waters.RULES["offshore"])
        self.assertEqual(len(naval.coastline()),40)
        bay=next(s for s in nodes.values() if len(s["homes"])>1)
        a,b=bay["homes"][:2]
        self.assertEqual(naval.passage(naval.coastline(),a,b),[a,bay["id"],b])
        for key,node in nodes.items():
            for neighbor in node["neighbors"]:
                self.assertIn(key,nodes[neighbor]["neighbors"])
        self.assertEqual(len(waters.paths(nodes,key)),len(nodes))
        node.update(richness=50,food=105)
        self.assertEqual(waters.regeneration(node),100)
        boats=[dict(cargo=295),dict(cargo=0),dict(cargo=0)]
        waters.harvest(node,boats)
        self.assertEqual([b["cargo"] for b in boats],[300,50,50])
        self.assertEqual(node["food"],0)
        self.assertEqual(boats[0]["activity"],"Returning")

    def test_round_trip_and_relocation(self):
        a,b,_,owner=self.naval_towns()
        places={a:dict(id=a,house=owner,fleet={"fish":1})}
        s=waters.get()
        waters.synchronize(s,places)
        boat=s["boats"][0]
        key=s["ports"][a]
        node=s["nodes"][key]
        node.update(food=999,richness=50)
        boat.update(manual=key)
        self.assertFalse(waters.navigate(s,places))
        self.assertEqual(node["food"],1000)
        for i in range(1,4):
            self.assertFalse(waters.navigate(s,places))
            self.assertEqual(boat["cargo"],100*i)
        self.assertEqual(waters.navigate(s,places),{a:300})
        self.assertFalse(waters.navigate(s,places))
        node.update(food=0,richness=0)
        boat.update(cargo=100)
        waters.navigate(s,places)
        self.assertEqual(boat["position"],key)
        boat["manual"]=None
        waters.navigate(s,places)
        self.assertNotEqual(boat["position"],key)
        self.assertEqual(boat["cargo"],100)

    def test_fleet_and_blockade(self):
        a,b,_,owner=self.naval_towns()
        s=waters.get()
        places={a:dict(id=a,house=owner,fleet=dict(war=2)),b:dict(id=b,house="Crow",fleet=dict(fish=1))}
        waters.synchronize(s,places)
        db.province_details.update_one({"id":a},{"fleet":{"war":2}})
        waters.save(s)
        key=s["fleets"][0]["id"]
        with self.assertRaises(ValueError):
            waters.command(a,"Crow",key,"move",s["ports"][a])
        waters.command(a,owner,key,"move",s["ports"][b])
        s=waters.get()
        for _ in range(2):
            waters.navigate(s,places)
        waters.save(s)
        waters.command(a,owner,key,"blockade",None)
        s=waters.get()
        self.assertIn(s["ports"][b],waters.guards(s,"Crow"))
        self.assertNotIn(s["ports"][b],waters.guards(s,"Crow",2))
        waters.navigate(s,places,True)
        self.assertTrue(s["boats"][0]["blocked"])
        self.assertTrue(db.incidents.find_one({"kind":"blockade","owner":"Crow","other":owner}))
        waters.command(a,owner,key,"home",None)
        self.assertFalse(waters.get()["fleets"][0]["blockade"])

    def test_queue_reordering_and_ship_cancellation(self):
        from game.recruitment import queue_view
        from game.orders import run_house_command_tick
        from game.military import run_unit_training_tick
        a,_,_,owner=self.naval_towns()
        url="/province/"+a+"/commands"
        def town():
            return db.province_details.find_one({"id":a})
        def change(facility,slot,action,version=None):
            return self.client.post(url,data=dict(command_type="change_queue",facility=facility,
                slot=slot,change=action,version=version or queue_view(town(),facility)[1])).json
        db.province_details.update_one({"id":a},dict(
            buildings_state=town()["buildings_state"]+[dict(name="Barracks",status="finished")],
            units_state=[dict(unit_id="house_archer",count=1,remaining_ticks=3),
                         dict(unit_id="house_footman",count=1,remaining_ticks=6)]))
        for kind in ("fish","trade"):
            naval.ship_order(a,owner,kind,False,queue=True)
        stock=town()["stockpiles"]
        gold=db.houses.find_one({"name":owner})["treasury"]
        naval.advance_shipyards()
        version=queue_view(town(),"port")[1]
        self.assertFalse(change("port",1,"up").get("retry"))
        self.assertTrue(change("port",1,"cancel",version)["retry"])
        naval.advance_shipyards()
        self.assertEqual([j["weeks"] for j in naval.jobs(town())],[51,11])
        self.assertFalse(change("port",0,"cancel").get("retry"))
        self.assertEqual(naval.yard(town())["used"],1)
        self.assertFalse(change("port",0,"cancel").get("retry"))
        self.assertEqual(naval.jobs(town()),[])
        for good,n in naval.first_bill(naval.SHIPS["trade"]).items():
            stock[good]-=n
        self.assertEqual(stock,town()["stockpiles"])
        self.assertEqual(gold,db.houses.find_one({"name":owner})["treasury"])
        self.assertFalse(change("barracks",0,"down").get("retry"))
        run_unit_training_tick()
        self.assertEqual([j["remaining_ticks"] for j in town()["units_state"]],[5,3])
        self.client.post(url,data=dict(command_type="train_unit",unit_id="militia",count=1))
        self.assertFalse(change("barracks",2,"up").get("retry"))
        run_house_command_tick()
        self.assertEqual([j["unit_id"] for j in town()["units_state"]],
                         ["house_footman","militia","house_archer"])

    def test_recruit_queues(self):
        a,_,_,owner = self.naval_towns()
        url = "/province/"+a+"/commands"
        def town():
            return db.province_details.find_one({"id":a})
        db.province_details.update_one({"id":a},dict(
            buildings_state=town()["buildings_state"]+[dict(name="Barracks",status="finished")],
            units_state=[dict(unit_id="house_archer",count=1,remaining_ticks=3)]))
        for kind in ("fish","trade"):
            response=self.client.post(url,data=dict(command_type="ship_build",kind=kind,queue="1"))
            self.assertFalse(response.json.get("retry"), response.json)
        naval.advance_shipyards()
        page=self.client.get("/map?panel=military&province="+a).text
        self.assertNotIn('data-section="Port"',page)
        self.assertIn('data-facility="Port"',page)
        queues=page.split('class="recruit-queues">')[1].split('</section>\n</div>')[0]
        self.assertIn("Archers",queues)
        self.assertIn("Queued",queues)
        self.assertIn("11 weeks left",queues)
        self.assertEqual(queues.count('aria-label="Weeks completed"'),2)
        for _ in range(11):
            naval.advance_shipyards()
        self.assertEqual(naval.jobs(town()),[dict(kind="trade",weeks=52,duration=52,materials=naval.SHIPS["trade"]["materials"])])
        naval.advance_shipyards()
        self.assertEqual(naval.jobs(town())[0]["weeks"],51)

    def test_shipyard(self):
        a,b,_,owner=self.naval_towns()
        town=lambda: db.province_details.find_one({"id":a})
        db.province_details.update_one({"id":a},dict(buildings_state=[dict(name="Tier 2 Port",status="finished")],
            stockpiles=dict(Planks=1700,Metal=500,Tools=500)))
        self.assertEqual(naval.yard(town())["limit"],14)
        for k in ("fish","war"):
            naval.ship_order(a,owner,k,False)
        with self.assertRaises(ValueError):
            naval.ship_order(a,owner,"trade",False)
        for i in range(1,105):
            naval.advance_shipyards()
            if i==12:
                naval.ship_order(a,owner,"trade",False)
            if i in (11,12,63,64,103,104):
                for k,week in (("fish",12),("trade",64),("war",104)):
                    self.assertEqual(town().get("fleet",{}).get(k,0),int(i>=week))
        db.province_details.update_one({"id":a},dict(fleet=dict(trade=15)))
        with self.assertRaisesRegex(ValueError,"capacity"):
            naval.ship_order(a,owner,"fish",False)
        self.assertEqual(town()["fleet"]["trade"],15)

    def test_priority_and_paused_upgrade(self):
        t=db.province_details.find_one({"house":"Briar"})
        states=[dict(name=n,status="construction",remaining_ticks=4) for n in ("Barracks","Tier 1 Farm")]
        states.append(dict(name="Tier 1 Housing",status="upgrading",remaining_ticks=6))
        pid=t["id"]
        db.province_details.update_one({"id":pid},dict(buildings_state=states))
        def town():
            return db.province_details.find_one({"id":pid})
        policies.order(pid,"Briar","Tier 1 Farm","Critical")
        policies.order(pid,"Briar","Tier 1 Housing","Paused")
        effects=calculate_building_effects(town())
        self.assertEqual([row[0] for row in effects["projects"]],["Tier 1 Farm","Barracks"])
        stock=Counter(effects["projects"][0][2])
        stock.update({g.title():n for g,n in effects["upkeep"].items()})
        flows=calculate_resource_flows(dict(town(),units={},stockpiles=stock,population=0),effects)
        self.assertFalse(flows["funding"]["Tier 1 Farm"])
        self.assertTrue(flows["funding"]["Barracks"])
        run_building_tick({pid:flows["funding"]})
        self.assertEqual([b["remaining_ticks"] for b in town()["buildings_state"]],[4,3,6])
        policies.order(pid,"Briar","Tier 1 Housing","High")
        run_building_tick({pid:{"Tier 1 Housing":{}}})
        self.assertEqual(town()["buildings_state"][2]["remaining_ticks"],5)

    def test_excess_only(self):
        a,b,_,owner=self.naval_towns()
        places={p["id"]:p for p in db.province_details.find()}
        t=places[a]
        t["storage_policy"]=dict(owner=owner,limits={"Wood":2000},exports={"Wood":dict(amount=300,destination=b)})
        log=SimpleNamespace(places=places,controlled={owner},graph={a:[b],b:[a]},freight_to=defaultdict(list))
        def send(stock,delta,mounts=500,committed=0):
            t["stockpiles"]=dict(Wood=stock,Mounts=mounts)
            storage=dict(lost={})
            net={"Wood":delta}
            storehouse.send_excess(t,net,storage,log,{},committed=dict(Wood=committed))
            return sum(x["amount"] for x in storage["shipments"])
        for stock,delta,n in [(1500,200,0),(2000,0,0),(1900,200,100),(2000,200,200),(2000,500,300),(2200,-100,100)]:
            self.assertEqual(send(stock,delta),n)
        self.assertEqual(send(2200,0,0),0)
        self.assertEqual(send(2200,0,committed=150),50)
        places[b]["stockpiles"]={"Food":9600}
        log.freight_to[b]=[dict(resource="Stone",amount=150)]*2
        self.assertEqual(send(2500,0),100)
        log.freight_to[b].append(dict(resource="Wood",amount=100))
        self.assertEqual(send(2500,0),0)

    def test_assistance(self):
        from game.diplomacy import change
        from game.envoys import decide
        change("Flintlock","Arden","war",0,reason="land",aggressor="Flintlock")
        decide(dict(actor="Flintlock",third="Arden",recipient="Crow",kind="assist",since=0,
                    amount=0,good="Food",weekly=False,promise=None),True,7)
        def reactions(name):
            h=db.houses.find_one({"name":name})
            return [r["impact"] for r in db.recollections.find_one({"_id":h["id"]})["events"]
                    if r["other"]=="Crow" and r["turn"]==7]
        self.assertEqual(reactions("Flintlock"),[policies.SETTINGS["assistance_opinion"]])
        self.assertTrue(any(i<0 for i in reactions("Arden")))

    def test_old_shipment_and_fleet_upgrade(self):
        a,b,_,owner=self.naval_towns()
        db.maritime.delete_one({"_id":"ocean"})
        db.province_details.update_one({"id":a},dict(fleet={"war":8,"trade":1},shipbuilding=dict(kind="trade",weeks=2)))
        db.caravans.insert_one(dict(origin=a,destination=b,path=[a,"sea-2","sea-3",b],step=1,ships=1,
                                      resource="Food",amount=72,sender=owner,receiver=owner))
        waters.initialize()
        state=waters.get()
        trip=db.caravans.find_one()
        self.assertEqual(trip["step"],1)
        self.assertEqual(trip["amount"],72)
        self.assertIn(trip["path"][1],state["nodes"])
        self.assertEqual(state["fleets"][0]["count"],8)
        naval.advance_shipyards()
        naval.advance_shipyards()
        t=db.province_details.find_one({"id":a})
        self.assertEqual(t["fleet"],dict(war=8,trade=2))
        self.assertGreater(naval.yard(t)["used"],naval.yard(t)["limit"])

    def test_detour_around_blockade(self):
        a,_,_,owner=self.naval_towns()
        coast=naval.coastline()
        dest=list(coast)[4]
        path=naval.passage(coast,a,dest)
        coast.state["fleets"]=[dict(owner="Crow",blockade=True,position=path[2],count=1)]
        route=naval.passage(coast,a,dest)
        self.assertTrue(route)
        self.assertNotIn(path[2],route)
        coast.state["fleets"][0]["position"]=coast[dest]
        self.assertFalse(naval.passage(coast,a,dest))

    def test_sustainable_offer(self):
        from game.trade_terms import supported_weeks
        deal=dict(origin="home",destination="away",resource="Food",amount=20,gold=5,ships=1)
        report=dict(seasonal={"Food":[25,25,-50]+[25]*6})
        plan=dict(assessment=dict(towns=dict(home=report)))
        self.assertEqual(supported_weeks(deal,plan,None,{"home":{"Food":40}},10),3)
        report["arrivals"]={"Food":{"3":40}}
        self.assertEqual(supported_weeks(deal,plan,None,{"home":{"Food":40}},10),10)

    def test_starting_politics_survive_reload(self):
        def ties():
            return {r["_id"]:r["events"] for r in db.recollections.find()}
        original=ties()
        self.assertFalse(db.house_relations.find_one({"relation":"war"}))
        seen=set()
        for m in db.marriages.find():
            self.assertFalse(seen.intersection(m["pair"]))
            seen.update(m["pair"])
            for name in m["pair"]:
                h=db.houses.find_one({"name":name})
                person=db.dynasties.find_one({"_id":h["id"]})["people"][m["people"][name]]
                self.assertTrue(person["spouse"].startswith("foreign:"))
                self.assertTrue(any(x["persistent"] and x["event"]=="Dynastic marriage" for x in original[h["id"]]))
        self.games.open(self.games.active)
        self.assertEqual(original,ties())

    def test_viable_barter_only(self):
        from game.deals import opening_terms
        a,b,_,owner=self.naval_towns()
        db.province_details.update_one({"id":b},dict(house="Crow",stockpiles=dict(Wood=1000,Mounts=100)))
        db.province_details.update_one({"id":a},dict(stockpiles=dict(Food=1000,Mounts=100)))
        houses={h["name"]:h for h in db.houses.find()}
        places={p["id"]:p for p in db.province_details.find()}
        offer=dict(origin=a,destination=b,sender=owner,receiver="Crow",resource="Food",
                   request=True,amount=100,gold=0,value=100,weekly=False)
        spare={a:dict(Food=1000,Mounts=100),b:{}}
        self.assertFalse(opening_terms(offer,houses,places,spare))
        spare[b]=dict(Wood=20,Mounts=100)
        self.assertTrue(opening_terms(offer,houses,places,spare))
        self.assertIn("Wood",offer["opening"])
        self.assertFalse(db.caravans.find_one())

    def test_shared_bay_migrates_fishing_orders_and_cargo(self):
        coast=naval.coastline()
        a,b=next(s["homes"][:2] for s in coast.nodes.values() if len(s["homes"])>1)
        town=db.province_details.find_one({"id":a})
        db.province_details.update_one({"id":a},{"fleet":{"fish":1,"trade":1}})
        old={"sea-"+pid:dict(home=pid,food=stock,richness=50) for pid,stock in [(a,200),(b,600)]}
        boat=dict(id="fisher",home=a,owner=town["house"],kind="fish",position="sea-"+a,
                  manual="sea-"+b,target="sea-"+b,cargo=125,activity="Travelling",count=1)
        db.maritime.delete_one({"_id":"ocean"})
        db.maritime.insert_one(dict(_id="ocean",nodes=old,boats=[boat],fleets=[]))
        db.caravans.insert_one(dict(origin=a,destination=b,path=[a,"sea-"+a,"sea-"+b,b],
                                      step=1,ships=1,amount=77,resource="Wood"))
        waters.initialize()
        s=waters.get()
        bay=s["ports"][a]
        self.assertEqual(s["nodes"][bay]["food"],400)
        self.assertEqual(s["boats"][0]["cargo"],125)
        for field in ("manual","position","target"):
            self.assertEqual(s["boats"][0][field],bay)
        trip=db.caravans.find_one()
        self.assertEqual((trip["path"],trip["step"],trip["amount"]),([a,bay,b],1,77))
        waters.initialize()
        self.assertEqual(waters.get(),s)
