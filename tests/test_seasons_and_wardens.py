"""New kingdom integration checks against disposable campaign saves."""
import tempfile
import unittest
from collections import Counter
from datetime import date

from app import create_app
from game.calendar import weather
from game.crown import enthrone
from game.economy import calculate_building_effects, calculate_resource_flows
from game.engine import collect_taxes, run_resource_tick, run_building_tick
from game.storage import db
from game.world import build_province_adjacency


class KingdomTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(tmp.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Kingdom","marches","briar","standard")
        self.client = app.test_client()
        self.client.get(ticket,follow_redirects=True)

    def naval_towns(self):
        from game.naval import coastline
        from game.player import PLAYER_ID
        coast = coastline()
        house = db.houses.find_one({"owner_id":PLAYER_ID})
        a,b = list(coast)[:2]
        inland = next(p["id"] for p in db.province_details.find() if p["id"] not in coast)
        db.houses.update_one({"id":house["id"]},{"treasury":2000})
        for pid in (a,b,inland):
            db.province_details.update_one({"id":pid},dict(house=house["name"],siege=None,
                buildings=["Port"], buildings_state=[dict(name="Port",status="finished")],
                stockpiles=dict(Planks=500,Tools=100,Metal=200,Food=1000,Mounts=0)))
        return a,b,inland,house["name"]

    def test_migration_proportional_budget(self):
        from game.world import allocate_migration, departure_limit
        self.assertEqual([departure_limit(n) for n in (0,199,200,999,1000)],[0,0,1,4,5])
        populations = dict(a=1000,b=10000,c=200,d=199)
        requests = [{"from":src,"to":dst,"amount":n} for src,dst,n in
                    [("a","c",3),("a","b",7),("b","a",20),("d","b",6),("c","a",4)]]
        for order in (requests, requests[::-1]):
            routes, totals = allocate_migration(order,populations)
            self.assertEqual({(r["from"],r["to"]):r["amount"] for r in routes},
                             {("a","b"):4,("a","c"):1,("b","a"):20,("c","a"):1})
            self.assertEqual(totals,dict(a=16,b=-16,c=0))

    def test_migration_combines_land_and_sea_departures(self):
        from game.world import calculate_migration_routes
        chart = dict(provinces=[dict(id="a",edgeIds=[1]),dict(id="b",edgeIds=[1]),dict(id="c",edgeIds=[])])
        towns = [dict(id=pid,population=n,prosperity=score,buildings=["Tier 4 Housing"])
                 for pid,n,score in [("a",1000,-100),("b",20000,100),("c",20000,100)]]
        routes,totals,_ = calculate_migration_routes(chart,towns,[["a","c",2]])
        self.assertEqual(totals,dict(a=-5,b=3,c=2))
        self.assertEqual(sum(r["amount"] for r in routes),5)

    def test_migration_rechecks_saved_departures_after_population_loss(self):
        from game.engine import run_population_tick
        a,b = list(db.province_details.find({"house":"Briar"}))[:2]
        for town in (a,b):
            db.province_details.update_one({"id":town["id"]},dict(population=400,hunger_weeks=1))
        db.migration_routes.update_one({"name":"current"},dict(lanes=[],
            totals={a["id"]:-40,b["id"]:40},routes=[{"from":a["id"],"to":b["id"],"amount":40}]),upsert=True)
        run_population_tick()
        self.assertEqual(db.province_details.find_one({"id":a["id"]})["population"],398)
        self.assertEqual(db.province_details.find_one({"id":b["id"]})["population"],402)
        self.assertIn("Monthly emigration limit · 1 resident across",self.client.get("/map?panel=economy&province="+a["id"]).text)

    def test_migration_vacancy_share(self):
        from game.economy import calculate_migration_attraction
        def score(tier,pop,prosperity=60):
            return calculate_migration_attraction(dict(population=pop,prosperity=prosperity,
                buildings_state=[dict(name=f"Tier {tier} Housing",status="finished")]))
        self.assertEqual(score(1,2500),score(4,20000))
        self.assertEqual(score(4,20000),7500)
        self.assertGreater(score(2,3000),score(2,6000))
        self.assertEqual(score(2,10500),5700)
        self.assertEqual(score(1,2500,-25),-2500)

    def test_migration_needs_a_sea_route(self):
        from game.world import migration_lanes, calculate_migration_routes
        from game.caravans import save_order
        a,b,_,owner = self.naval_towns()
        db.province_details.update_one({"id":a},{"fleet":{"trade":1}})
        # Two islands share a water sector but have no land crossing.
        chart = dict(provinces=[dict(id=a,edgeIds=[1]),dict(id=b,edgeIds=[2]),
                                dict(id="water",edgeIds=[1,2])])
        towns = [dict(id=pid,house=owner,population=50000,prosperity=score,
                      buildings_state=[dict(name="Tier 5 Housing",status="finished")])
                 for pid,score in ((a,-100),(b,100))]
        towns.append(dict(id="water",is_sea=True))
        def links():
            return migration_lanes(list(db.province_details.find()))
        self.assertEqual(calculate_migration_routes(chart,towns)[0],[])
        save_order(a,owner,b,"Food",10,once=True,by_sea=True)
        self.assertFalse(links())
        save_order(a,owner,b,"Food",10,by_sea=True)
        lanes = links()
        self.assertEqual(len(lanes),1)
        self.assertEqual(set(lanes[0][:2]),{a,b})
        for origin,destination in ((a,b),(b,a)):
            _,totals,_ = calculate_migration_routes(chart,towns,lanes)
            self.assertGreater(totals[destination],0)
            self.assertEqual(totals[origin],-totals[destination])
            towns[0]["prosperity"],towns[1]["prosperity"] = 100,-100
        db.province_details.update_one({"id":b},{"siege":{"attacker":"Rowan"}})
        self.assertFalse(links())
        db.province_details.update_one({"id":b},{"siege":None,"buildings_state":[],"buildings":[]})
        self.assertFalse(links())

    def test_migration_domestic_ships_require_current_ownership(self):
        from game.world import migration_lanes
        a,b,_,owner = self.naval_towns()
        db.province_details.update_one({"id":a},{"fleet":{"trade":1}})
        db.caravans.insert_one(dict(ships=1,origin=a,destination=b,sender=owner,receiver=owner,automatic=True))
        self.assertEqual(len(migration_lanes(list(db.province_details.find()))),1)
        db.province_details.update_one({"id":b},{"house":"Rowan"})
        self.assertFalse(migration_lanes(list(db.province_details.find())))

    def test_migration_agreement_expiry_and_blockade(self):
        from game.world import migration_lanes, _set_relation
        from game.engine import run_population_tick, run_migration_tick
        from unittest.mock import patch
        a,b,_,owner = self.naval_towns()
        db.province_details.update_one({"id":a},{"fleet":{"trade":1}})
        db.province_details.update_one({"id":b},{"house":"Rowan"})
        _set_relation(owner,"Rowan","ally")
        db.trade_agreements.insert_one(dict(origin=a,destination=b,sender=owner,receiver="Rowan",
            weekly=True,started=0,duration=10,ships=1))
        towns = list(db.province_details.find())
        self.assertEqual(len(migration_lanes(towns,63)),1)
        self.assertFalse(migration_lanes(towns,70))
        with patch("game.caravans.blockaded",return_value=True):
            self.assertFalse(migration_lanes(towns,63))
        run_migration_tick(63)
        self.assertTrue(db.migration_routes.find_one()["lanes"])
        from game.world import calculate_migration_routes
        with patch("game.engine.calculate_migration_routes",wraps=calculate_migration_routes) as refresh:
            run_population_tick(70)
            refresh.assert_called_once()
            self.assertEqual(refresh.call_args.args[-1],[])

    def test_storage_discards_fractions_before_sharing_capacity(self):
        from game.storehouse import forecast
        p = db.province_details.find_one({"house":"Briar"})
        key = {"id":p["id"]}
        db.province_details.update_one(key, {"stockpiles":{"Food":9999.99,"Wood":0.95,"Metal":-1.3}})
        stock = db.province_details.find_one(key)["stockpiles"]
        self.assertEqual(stock, {"Food":9999,"Wood":0,"Metal":-2})
        p = dict(stockpiles=stock, buildings=["Tier 1 Housing"])
        net = dict(Food=0.8,Wood=1.2,Metal=-0.25)
        forecast(p,net,{})
        self.assertEqual(net,dict(Food=0,Wood=1,Metal=-1))
        db.army_supply.insert_one(dict(_id="example",stores={"Food":9.9},food=9.9,raid_fraction=.25))
        army = db.army_supply.find_one({"_id":"example"})
        self.assertEqual((army["stores"]["Food"],army["food"],army["raid_fraction"]),(9,9,.25))

    def test_shared_storage_tiers_and_overflow(self):
        from game.storehouse import capacity, forecast, used
        p = dict(house="Briar",buildings_state=[dict(name="Tier 1 Housing",status="upgrading"),
                 dict(name="Port",status="construction")],stockpiles=dict(Food=6000,Wood=3990,Metal=-50))
        self.assertEqual(capacity(p),10000)
        net = dict(Food=50,Wood=-10,Metal=55)
        result = forecast(p,net,{"Metal":55})
        self.assertEqual(net,dict(Food=15,Wood=-10,Metal=55))
        self.assertEqual(result["lost"],{"Food":35})
        self.assertEqual(used({k:v+net[k] for k,v in p["stockpiles"].items()}),10000)
        p["buildings_state"][0].update(name="Tier 2 Housing",status="finished")
        self.assertEqual(capacity(p),20000)
        p["buildings_state"][1]["status"]="finished"
        self.assertEqual(capacity(p),30000)
        p["stockpiles"]["Food"] = 31000
        net = dict(Food=40,Stone=25)
        forecast(p,net,{})
        self.assertEqual(net,dict(Food=0,Stone=0))
        p["stockpiles"] = dict(Food=-50,Stone=29990)
        net = dict(Food=80)
        forecast(p,net,{})
        self.assertEqual(net["Food"],10)

    def test_auto_send_excess_limit_and_caravan(self):
        from game.engine import weekly_flows
        from game.economy import ResourceLedger
        a,b = list(db.province_details.find({"house":"Briar"}))[:2]
        pid = a["id"]
        def submit(op,**params):
            return self.client.post("/province/"+pid+"/commands",data=dict(
                command_type="storage",resource="Tools",operation=op,**params)).json
        def town():
            return db.province_details.find_one({"id":pid})
        a["stockpiles"].update(Tools=115,Mounts=60)
        db.province_details.update_one({"id":pid},{"stockpiles":a["stockpiles"]})
        self.assertTrue(submit("export",destination=pid,amount=5)["retry"])
        self.assertTrue(submit("export",destination=b["id"],amount=0)["retry"])
        self.assertTrue(submit("export",destination=db.province_details.find_one({"house":"Arden"})["id"],amount=5)["retry"])
        self.assertFalse(submit("export",destination=b["id"],amount=10).get("retry"))
        self.assertFalse(submit("limit",limit=100).get("retry"))
        ledger = ResourceLedger()
        _,_,flows,net = next(weekly_flows([town()],explain=pid,ledger=ledger))
        self.assertEqual(flows["storage"]["shipments"][0]["amount"],10)
        self.assertEqual(net["Tools"],-15)
        self.assertEqual(flows["storage"]["removed"],{"Tools":5})
        self.assertEqual(ledger.rows["Mounts"]["Caravan to "+b["name"]],-4)
        self.assertFalse(db.caravans.find_one())
        run_resource_tick()
        self.assertEqual(town()["stockpiles"]["Tools"],100)
        self.assertEqual(town()["stockpiles"]["Mounts"],60+net["Mounts"])
        self.assertEqual(db.caravans.find_one({"excess":True})["amount"],10)
        run_resource_tick()
        self.assertEqual(town()["stockpiles"]["Tools"],100)
        self.assertEqual(next(weekly_flows([town()]))[2]["storage"]["shipments"],[])
        self.assertFalse(submit("stop_export").get("retry"))
        self.assertFalse(town()["storage_policy"]["exports"])
        self.assertEqual(town()["storage_policy"]["limits"],{"Tools":100})

    def test_overflow_shared_storage_and_transport_limits(self):
        from game.storehouse import forecast,send_excess
        from types import SimpleNamespace
        from collections import defaultdict
        a,b = [dict(id=pid,house="Briar",name=pid,stockpiles={"Wood":9998,"Mounts":2},
                    buildings_state=[dict(name="Tier 1 Housing",status="finished")]) for pid in ("a","b")]
        b["stockpiles"] = {"Stone":9990}
        a["storage_policy"] = dict(owner="Briar",exports={"Wood":dict(destination="b",amount=18)})
        world = SimpleNamespace(places={"a":a,"b":b},controlled={"Briar"},graph={"a":{"b"},"b":{"a"}},
                                freight_to=defaultdict(list))
        def preview():
            net={"Wood":20}
            storage=forecast(a,net,{})
            send_excess(a,net,storage,world,{})
            return storage,net
        storage,net = preview()
        self.assertEqual(storage["shipments"][0]["amount"],6)
        self.assertEqual(storage["lost"],{"Wood":14})
        self.assertEqual(net,{"Wood":0,"Mounts":-2})
        world.freight_to["b"].append(dict(resource="Stone",amount=8))
        self.assertEqual(preview()[0]["shipments"][0]["amount"],2)
        b["stockpiles"]["Stone"]=10000
        self.assertFalse(preview()[0]["shipments"])
        b["stockpiles"]={}
        b["house"]="Arden"
        self.assertFalse(preview()[0]["shipments"])
        b["house"]="Briar"
        b["siege"]={"army":"invader"}
        self.assertFalse(preview()[0]["shipments"])

    def test_rival_excess_routes_reserve_mounts_and_stop_when_supplied(self):
        from game import storehouse
        from game.engine import weekly_flows
        from unittest.mock import patch
        graph = build_province_adjacency(db.map_data.find_one())
        towns = {t["id"]:t for t in db.province_details.find({"house":"Arden"})}
        a,b = next((pid,n) for pid in towns for n in graph[pid] if n in towns)
        def setup(pid,stock):
            db.province_details.update_one({"id":pid},dict(stockpiles=stock,units={},population=0,
                buildings=["Tier 1 Housing"],buildings_state=[dict(name="Tier 1 Housing",status="finished")]))
        setup(a,dict(Tools=940,Wood=3000,Food=3200,Stone=2000,Mounts=25))
        setup(b,dict(Tools=5,Wood=500,Food=300,Stone=100,Mounts=0))
        reports = {a:dict(targets={"Mounts":20,"Tools":850},production={},use={}),
                   b:dict(targets={"Tools":50},production={},use={"Wood":2})}
        def read(pid):
            return db.province_details.find_one({"id":pid})
        def plan(pending):
            storehouse.manage([read(a),read(b)],reports,graph,Counter({(b,"Tools"):pending}))
            return read(a)["storage_policy"]
        # Only five spare mounts. When Tools are already in transit the timber can go.
        self.assertEqual(set(plan(45)["exports"]),{"Wood"})
        policy = plan(0)
        self.assertNotIn("Wood",policy["exports"])
        self.assertEqual(policy["exports"]["Tools"]["destination"],b)
        self.assertNotIn("queue",policy)
        with patch("game.engine.current_market",return_value={}):
            flows = next(weekly_flows([read(a)]))[2]
            trip, = flows["storage"]["shipments"]
            self.assertTrue(trip["automatic"])
            self.assertEqual((trip["amount"],trip["mounts"]),(15,5))
            self.assertFalse(db.caravans.find_one())
            run_resource_tick()
            self.assertEqual(read(a)["stockpiles"]["Tools"],925)
            self.assertEqual(read(a)["stockpiles"]["Mounts"],20)
            self.assertEqual(db.caravans.find_one({"excess":True})["destination"],b)
            run_resource_tick()
            self.assertEqual(read(b)["stockpiles"]["Tools"],20)
            self.assertFalse(db.caravans.find_one({"excess":True}))

    def test_fresh_surplus_uses_same_disposal_allowance(self):
        from game.storehouse import forecast,trim_excess
        p=dict(house="Briar",stockpiles={"Wood":300,"Stone":200},
               buildings_state=[dict(name="Tier 1 Housing",status="finished")],
               storage_policy=dict(owner="Briar",limits={"Wood":300,"Stone":100},queue={"Food":99}))
        net={"Wood":700,"Stone":30}
        storage=forecast(p,net,{})
        trim_excess(p,net,storage)
        self.assertEqual(storage["removed"],{"Wood":500})
        self.assertEqual(net,{"Wood":200,"Stone":30})

    def test_storage_orders_and_weekly_disposal(self):
        from game.storehouse import policy
        p = db.province_details.find_one({"house":"Briar"})
        pid = p["id"]
        p["stockpiles"].update(Tools=820,Metal=400)
        db.province_details.update_one({"id":pid},{"stockpiles":p["stockpiles"]})
        def submit(op,key,**params):
            return self.client.post("/province/"+pid+"/commands",data=dict(
                command_type="storage",resource=key,operation=op,**params)).json
        self.assertTrue(submit("limit","Food",limit=-1)["retry"])
        self.assertTrue(submit("limit","Food",limit=10001)["retry"])
        self.assertTrue(submit("destroy","Tools",amount=670)["retry"])
        self.assertFalse(submit("limit","Tools",limit=150).get("retry"))
        self.assertFalse(submit("limit","Metal",limit=0).get("retry"))
        town = lambda:db.province_details.find_one({"id":pid})
        view = self.client.get("/map?panel=province&province="+pid).text
        self.assertIn("Shared storage",view)
        self.assertNotIn("Queue disposal",view)
        self.assertEqual(town()["stockpiles"]["Tools"],820)
        run_resource_tick()
        self.assertEqual(town()["stockpiles"]["Tools"],320)
        run_resource_tick()
        self.assertEqual(town()["stockpiles"]["Metal"],0)
        self.assertEqual(town()["stockpiles"]["Tools"],220)
        run_resource_tick()
        self.assertEqual(town()["stockpiles"]["Tools"],150)
        submit("limit","Metal",limit="")
        submit("limit","Tools",limit="")
        self.assertEqual(policy(town()),{})
        self.assertEqual(self.client.post("/province/p4/commands",data=dict(command_type="storage",
            operation="destroy",resource="Food",amount=1)).status_code,403)

    def test_port_routes_trade_only(self):
        a,b,inland,owner = self.naval_towns()
        db.province_details.update_one({"id":a},{"fleet":{"trade":1}})
        page=self.client.get("/map?panel=military&province="+a).text
        self.assertNotIn("Set a sea trade route",page)
        self.assertNotIn('data-port-route="'+inland+'"',page)
        def ship(target):
            return self.client.post("/province/"+a+"/commands",data=dict(command_type="trade_save",
                trade_to_id=target,amount=10,resource="Food",transport="sea")).json
        self.assertTrue(ship(inland)["retry"])
        self.assertFalse(ship(b).get("retry"))
        self.assertTrue(db.player_trade_routes.find_one({"from":a,"to":b})["by_sea"])

    def test_port_building_and_upkeep(self):
        from game.naval import advance_shipyards
        from game.orders import run_house_command_tick
        a,b,inland,owner = self.naval_towns()
        for pid in (a,inland):
            db.province_details.update_one({"id":pid},dict(buildings=[],buildings_state=[]))
            url = "/province/"+pid+"/commands"
            result = self.client.post(url,data=dict(command_type="build_start",building_name="Port"))
            if pid == inland:
                self.assertTrue(result.json["retry"])
            panel = self.client.get("/map?panel=build&province="+pid).text
            self.assertEqual('data-building="Port"' in panel,pid==a)
        self.assertEqual(run_house_command_tick()["completed"],1)
        url = "/province/"+a+"/commands"
        def commission():
            return self.client.post(url,data=dict(command_type="ship_build",kind="trade")).json
        self.assertTrue(commission()["retry"])
        from game.planning import costs
        from game.naval import ready
        from game.economy import build_building_index
        from game.rules import load_buildings
        catalog,_ = build_building_index(load_buildings())
        self.assertEqual(costs(catalog["Port"]), {"Wood":60,"Stone":40,"Planks":20})
        for _ in range(4):
            self.assertFalse(ready(db.province_details.find_one({"id":a})))
            run_building_tick({a:{"Port":{}}})
        self.assertFalse(commission().get("retry"))
        self.assertTrue(commission()["retry"])
        self.assertEqual(db.houses.find_one({"name":owner})["treasury"],1000)
        db.province_details.update_one({"id":a},{"stockpiles":dict(Planks=1640,Metal=312,Tools=104)})
        for _ in range(52):
            advance_shipyards()
        p = db.province_details.find_one({"id":a})
        self.assertEqual(p["fleet"],{"trade":1})
        self.assertEqual(p["stockpiles"]["Planks"],340)
        effects = calculate_building_effects(p)
        with_ship = calculate_resource_flows(p,effects)["total_net_production"]
        p["fleet"] = {}
        without = calculate_resource_flows(p,effects)["total_net_production"]
        self.assertEqual(without.get("Planks",0)-with_ship["Planks"],4)

    def test_fixed_merchant_costs(self):
        from game import naval
        for kind,bill in [("trade1",dict(Planks=20)),("trade2",dict(Planks=20,Metal=5)),
                          ("trade",dict(Planks=25,Metal=6,Tools=2))]:
            spec=naval.SHIPS[kind]
            for weeks in range(1,spec["weeks"]+1):
                self.assertEqual(naval.next_bill(dict(materials=spec["materials"],
                    weeks=weeks,duration=spec["weeks"])),bill)

    def test_trade_ship_tiers(self):
        from game import naval
        from game.caravans import save_order
        a,b,_,owner = self.naval_towns()
        def town():
            return db.province_details.find_one({"id":a})
        stock=dict(Planks=960,Metal=160,Tools=0,Food=1000,Mounts=0)
        db.province_details.update_one({"id":a},{"stockpiles":stock})
        naval.ship_order(a,owner,"trade1",False)
        naval.ship_order(a,owner,"trade2",False,queue=True)
        self.assertEqual(town()["stockpiles"],stock)
        self.assertEqual(db.houses.find_one({"name":owner})["treasury"],1300)
        for _ in range(16):
            naval.advance_shipyards()
        self.assertEqual(town()["stockpiles"],dict(stock,Planks=640))
        for _ in range(32):
            naval.advance_shipyards()
        self.assertEqual(town()["stockpiles"],dict(stock,Planks=0,Metal=0))
        self.assertEqual(naval.holds(town()),[200,100])
        save_order(a,owner,b,"Food",85,once=True,by_sea=True)
        trip = db.caravans.find_one({"origin":a})
        self.assertEqual(trip["ship_types"],{"trade1":1})
        busy = naval.busy([trip])
        self.assertEqual(naval.holds(town(),busy),[200])
        page = self.client.get("/map?panel=military&province="+a).text
        for kind in naval.MERCHANTS:
            self.assertIn(naval.SHIPS[kind]["name"],page)
        trade = self.client.get("/map?panel=trade&province="+a).text
        self.assertIn('data-holds="[200]" data-total="300"',trade)
        with self.assertRaises(ValueError):
            naval.ship_order(a,owner,"trade1",True)
        with self.assertRaises(ValueError):
            save_order(a,owner,b,"Food",201,once=True,by_sea=True)
        naval.assign(busy,trip,-1)
        self.assertEqual(naval.load_ships(town(),busy,275),{"trade1":1,"trade2":1})
        naval.ship_order(a,owner,"trade2",True)
        self.assertEqual(naval.holds(town()),[100])

    def test_weekly_ship_materials_pause_and_prepaid(self):
        from game import naval
        a,_,_,owner = self.naval_towns()
        def town():
            return db.province_details.find_one({"id":a})
        stock=dict(Planks=1300,Metal=312,Tools=0)
        db.province_details.update_one({"id":a},{"stockpiles":stock})
        naval.ship_order(a,owner,"trade",False)
        naval.advance_shipyards()
        self.assertEqual(naval.jobs(town())[0]["weeks"],52)
        self.assertEqual(town()["stockpiles"],stock)
        page = self.client.get("/map?panel=military&province="+a).text
        self.assertIn("Next payment",page)
        self.assertIn("Short ·",page)
        db.province_details.update_one({"id":a},{"stockpiles":dict(stock,Tools=104)})
        for _ in range(52):
            naval.advance_shipyards()
        self.assertEqual(town()["stockpiles"],dict(Planks=0,Metal=0,Tools=0))
        self.assertEqual(town()["fleet"]["trade"],1)
        db.province_details.update_one({"id":a},{"shipbuilding":[dict(kind="trade",weeks=1)]})
        naval.advance_shipyards()
        self.assertEqual(town()["fleet"]["trade"],2)

    def test_merchant_legacy_and_ai(self):
        from game import naval
        busy = naval.busy([dict(origin="p",ships=1)])
        self.assertEqual(naval.holds(dict(id="p",fleet=dict(trade=1,trade1=1)),busy),[100])
        stock = dict(Food=500,Planks=1404)
        self.assertEqual(naval.affordable_merchant(stock,{},500),"trade1")
        stock["Metal"]=312
        self.assertEqual(naval.affordable_merchant(stock,{},500),"trade2")
        stock["Tools"]=130
        self.assertEqual(naval.affordable_merchant(stock,{},1000),"trade")
        self.assertEqual(naval.affordable_merchant(stock,{},200),"trade1")
        self.assertIsNone(naval.affordable_merchant(stock,{"Planks":1300},500))

    def test_sea_freight(self):
        from game.caravans import save_order, freight_plan
        from game.naval import passage, coastline
        a,b,inland,owner = self.naval_towns()
        db.province_details.update_one({"id":a},{"fleet":{"trade":1}})
        with self.assertRaises(ValueError):
            save_order(a,owner,inland,"Food",1,once=True,by_sea=True)
        with self.assertRaises(ValueError):
            save_order(a,owner,b,"Food",301,once=True,by_sea=True)
        save_order(a,owner,b,"Food",250,once=True,by_sea=True)
        save_order(a,owner,b,"Food",150,by_sea=True)
        self.assertEqual(db.province_details.find_one({"id":a})["stockpiles"]["Food"],750)
        self.assertTrue(self.client.post("/province/"+a+"/commands",
            data=dict(command_type="ship_retire",kind="trade")).json["retry"])
        path = passage(coastline(),a,b)
        self.assertTrue(all(pid.startswith("sea-") for pid in path[1:-1]))
        for _ in path[1:-1]:
            totals = freight_plan(commit=True)[0]
            self.assertFalse(totals.get(b))
            self.assertFalse(totals.get(a))
        preview = freight_plan()[0]
        self.assertEqual(preview,freight_plan(commit=True)[0])
        self.assertEqual(preview[b]["Food"],250)
        self.assertEqual(preview[a]["Food"],-150)
        self.assertEqual(db.caravans.find_one({"origin":a})["mounts"],0)

    def test_coastal_patrol(self):
        from game.caravans import blockaded
        from types import SimpleNamespace
        logistics = SimpleNamespace(relation=lambda a,b: "war" if a!=b else "self")
        places = {"a":dict(house="A"),"b":dict(house="B",fleet={"war":1})}
        trip = dict(origin="a",sender="A",path=["a","sea-0","sea-1","b"],step=0)
        self.assertFalse(blockaded(trip,places,{"b":{1}},logistics))
        trip["step"] = 1
        self.assertTrue(blockaded(trip,places,{"b":{1}},logistics))
        places["a"]["fleet"] = {"war":1}
        self.assertFalse(blockaded(trip,places,{"b":{1}},logistics))

    def test_regional_contacts_and_reports(self):
        from game.contacts import circles, audience
        from game.diplomacy import change, treaty
        from game.rivals import run_council
        from game.strategy import remember

        visible = audience()
        self.assertTrue({"Briar", "Rowan", "Fen", "Brook"} <= visible)
        self.assertNotIn("Crow", visible)
        self.assertIn("Fen", circles()["Rowan"])
        self.assertNotIn("Crow", circles()["Briar"])
        remember("Fen", "Crow", "Old grievance", -60, 0)
        change("Fen", "Pike", "war", 0)
        change("Crow", "Pike", "war", 0)
        change("Wren", "Pike", "war", 0)
        run_council(7)
        reports = run_council(49)
        self.assertNotEqual(treaty("Fen", "Crow").get("relation"), "ally")
        self.assertNotEqual(treaty("Crow", "Wren").get("relation"), "ally")
        self.assertFalse(any("Fen" in entry[1] and "Pike" in entry[1] for entry in reports))
        self.assertFalse(any("Crow" in entry[1] for entry in reports))
        views = db.strategies.find_one({"_id":"fen"})["views"]
        self.assertIn("Briar", views)
        self.assertNotIn("Crow", views)
        town = db.province_details.find_one({"house":"Briar"})
        db.province_details.update_one({"id":town["id"]},{"house":"Crow"})
        self.assertIn("Crow", audience())

    def test_war_popup_only_contains_own_fronts(self):
        from game.diplomacy import change
        change("Crow", "Wren", "war", 0, reason="land", aggressor="Crow")
        change("Briar", "Hazel", "war", 0, reason="land", aggressor="Hazel")
        page = self.client.get("/api/realm?panel=diplomacy").text
        section = lambda key: page.split('data-section="' + key + '"',1)[1].split("</section>",1)[0]
        wars = section("Wars")
        self.assertIn('data-front-id="hazel"', wars)
        self.assertEqual(wars.count("data-front-id="), 1)
        self.assertNotIn("Declare war", wars)
        self.assertNotIn("Kingdom wars", wars)
        self.assertIn("Kingdom wars", section("Crown"))
        self.assertIn("Declare war on", section("Houses"))

    def test_map_and_lieges(self):
        houses = {h["id"]:h for h in db.houses.find()}
        self.assertEqual(Counter(h["rank"] for h in houses.values()),{"King":1,"Warden":6,"Minor lord":28})
        self.assertEqual(len({h["color"] for h in houses.values()}),35)
        graph = build_province_adjacency(db.map_data.find_one())
        self.assertEqual(len(graph),109)
        visited = set()
        queue = ["p4"]
        for pid in queue:
            if pid not in visited:
                visited.add(pid)
                queue.extend(graph[pid]-visited)
        self.assertEqual(len(visited),109)
        regions = {}
        for h in houses.values():
            ids = regions.setdefault(h["region"],set())
            ids.update(p["id"] for p in db.province_details.find({"house":h["name"]}))
        for region, ids in regions.items():
            reached = set()
            queue = [next(iter(ids))]
            for pid in queue:
                if pid not in reached:
                    reached.add(pid)
                    queue.extend((graph[pid] & ids) - reached)
            self.assertEqual(reached,ids,region)
        for h in houses.values():
            land=list(db.province_details.find({"house":h["name"]}))
            self.assertEqual(len(land),7 if h["royal"] else 3)
            ids = {p["id"] for p in land}
            reached = {h["capital_province_id"]}
            for _ in land:
                reached.update(set.union(*(graph[i] for i in reached)) & ids)
            self.assertEqual(reached, ids, h["name"])
            kinds = {p["terrain"] for p in land}
            self.assertIn("Forest", kinds)
            self.assertTrue(kinds & {"Plains", "Grassland"})
            self.assertTrue(kinds & {"Mountains", "Hills"})
            if not h["royal"]:
                self.assertEqual(houses[h["overlord_id"]]["rank"],"Warden" if h["rank"]=="Minor lord" else "King")
            for p in land:
                self.assertIn(p["terrain"], {"Grassland","Forest","Plains","Mountains","Hills"})
                seat=p["id"]==h["capital_province_id"]
                self.assertEqual(p["population"],8000 if h["royal"] and seat else {"King":4000,"Warden":3200,"Minor lord":2800}[h["rank"]]+800*seat)
                self.assertEqual(p["units"]["militia"],100*(2+seat+2*h["royal"]))
        self.assertIn("Minor lord",self.client.get("/map?panel=realm").text)

    def test_terrain_and_royal_start(self):
        towns = list(db.province_details.find())
        self.assertEqual(len({p["name"] for p in towns}), 109)
        for p in towns:
            tier = 2 if p["id"] == "p4" else 1
            self.assertEqual(len(p["buildings"]), 5)
            self.assertTrue(all(b.startswith(f"Tier {tier} ") for b in p["buildings"]))
            effects = calculate_building_effects(p)
            self.assertEqual(effects["benefits"]["population_capacity"], p["population_capacity"])
            self.assertEqual(p["base_food_richness"], p["richness"]["Food"])
            self.assertEqual(p["base_mounts_richness"], p["richness"]["Mounts"])
            self.assertEqual(p["rockiness"] >= 70, p["terrain"] == "Mountains")
        def average(terrain, good):
            values = [p["richness"][good] for p in towns if p["terrain"] == terrain]
            return sum(values)/len(values)
        for good in ("Stone", "Metal Ore", "Precious Ore"):
            self.assertGreater(average("Mountains",good), average("Plains",good))
        self.assertGreater(average("Forest","Wood"), average("Plains","Wood"))
        self.assertGreater(average("Grassland","Food"), average("Mountains","Food"))
        page = self.client.get("/map?panel=province&province=p4").text
        self.assertIn("Royal seat · " + db.province_details.find_one({"id":"p4"})["terrain"], page)
        self.assertIn("Rockiness", page)

    def test_tax_flow_and_throne_change(self):
        for p in db.province_details.find():
            db.province_details.update_one({"id":p["id"]},{"tax_rate":10,"tax_base_remaining":520000})
        for h in db.houses.find():
            db.houses.update_one({"id":h["id"]},{"court":{}})
        collect_taxes(date(1001,1,7))
        houses={h["id"]:h for h in db.houses.find()}
        self.assertEqual(houses["briar"]["treasury"],500+240)
        self.assertEqual(houses["fen"]["treasury"],500+480)
        self.assertEqual(houses["rowan"]["treasury"],500+700+(6*300+28*60)//5)
        self.assertEqual(sum(h["treasury"]-500 for h in houses.values()),10900)
        enthrone(houses["rowan"],houses["briar"],371)
        houses={h["id"]:h for h in db.houses.find()}
        self.assertEqual(houses["rowan"]["overlord_id"],"fen")
        self.assertEqual(houses["fen"]["overlord_id"],"briar")
        self.assertTrue(houses["briar"]["royal"])

    def test_heat_and_harvest(self):
        for t, food, mounts, wood in [(0,0,20,60),(15,0,26,36),(16,58,26,36),(25,90,30,36),(26,91,30,18),
                                     (50,120,40,18),(51,121,40,0),(75,150,40,0),(100,0,10,0)]:
            with self.subTest(temp=t):
                p=dict(population=1200,temperature=t,base_food_richness=100,base_mounts_richness=100)
                f=calculate_resource_flows(p,dict(benefits=dict(food_production=120,mounts_production=40)))
                self.assertEqual(f["production"],{"Food":food,"Mounts":mounts})
                self.assertEqual(f["consumption"].get("Wood",0),wood)

    def test_weather_replays(self):
        sequence = [weather(day) for day in range(0,1400,7)]
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(sequence,[weather(day) for day in range(0,1400,7)])
        self.assertGreater(len({x[2] for x in sequence}),2)
        self.assertTrue(all(9<=x[2]<=21 and 0<=x[3]<=100 for x in sequence))

    def test_projects_reserve_only_complete_bundles(self):
        key={"id":"p4"}
        state=[dict(name="Barracks",status="construction",remaining_ticks=2),
               dict(name="Tier 1 Forge",status="construction",remaining_ticks=2)]
        db.province_details.update_one(key,dict(buildings_state=state,units={},temperature=55,
            stockpiles={"Wood":16,"Stone":14,"Food":500}))
        result=run_resource_tick()
        run_building_tick(result["funding"])
        p=db.province_details.find_one(key)
        self.assertEqual([s["remaining_ticks"] for s in p["buildings_state"]],[1,2])
        self.assertEqual(p["stockpiles"]["Stone"],0)
        self.assertEqual(p["stockpiles"]["Wood"],0)
        db.province_details.update_one(key,dict(stockpiles={"Wood":100,"Stone":0,"Food":500}))
        run_building_tick(run_resource_tick()["funding"])
        self.assertEqual(db.province_details.find_one(key)["stockpiles"]["Wood"],100)
        db.province_details.update_one(key,dict(stockpiles={"Wood":100,"Stone":100,"Food":500}))
        run_building_tick(run_resource_tick()["funding"])
        p=db.province_details.find_one(key)
        self.assertEqual(p["buildings_state"][0]["status"],"finished")
        self.assertEqual(p["buildings_state"][1]["remaining_ticks"],1)

    def test_unfunded_forge_keeps_operating(self):
        p=dict(buildings_state=[dict(name="Tier 2 Forge",status="upgrading",remaining_ticks=3)],
               stockpiles={"Tools":0,"Planks":500,"Slabs":500,"Metal Ore":200,"Mounts":6},population=4000,temperature=55)
        f=calculate_resource_flows(p,calculate_building_effects(p))
        self.assertEqual(f["funding"]["Tier 2 Forge"]["Tools"],8)
        self.assertEqual(f["production"]["Metal"],56)
        self.assertEqual(f["consumption"]["Planks"],8)
        self.assertEqual(f["consumption"]["Slabs"],8)

    def test_partial_freezing(self):
        from game.provisions import freezing
        town = dict(id="cold", freezing_weeks=2)
        self.assertEqual(freezing(town, 50, 100, 10000)[0]["freezing_deaths"],25)
        town["freezing_weeks"] = 12
        self.assertEqual(freezing(town, 200, 100, 10000)[0]["freezing_deaths"],300)
        self.assertEqual(freezing(town, 0, 100, 10000)[0]["freezing_weeks"],0)

    def test_freezing_and_hunger_separate(self):
        from game.economy import calculate_population_growth
        key = {"id":db.province_details.find_one({"house":"Briar"})["id"]}
        db.province_details.update_one(key,dict(population=6000,temperature=0,stockpiles={},units={},
            buildings=[],buildings_state=[]))
        for week in range(1,4):
            run_resource_tick()
            town = db.province_details.find_one(key)
            self.assertEqual(town["freezing_weeks"], week)
            self.assertEqual(town["heating_shortfall"], 300)
            self.assertEqual(town["food_shortfall"], 100)
            self.assertEqual(town["freezing_deaths"], 30 if week==3 else 0)
        self.assertEqual(town["population"],5940)
        db.province_details.update_one(key,dict(stockpiles={"Food":500}))
        run_resource_tick()
        town = db.province_details.find_one(key)
        self.assertEqual(town["hunger_weeks"],0)
        self.assertEqual(town["freezing_deaths"],60)
        self.assertEqual(calculate_population_growth(town),0)
        db.province_details.update_one(key,dict(temperature=60))
        run_resource_tick()
        town = db.province_details.find_one(key)
        self.assertEqual(town["freezing_weeks"],0)
        self.assertEqual(town["freezing_deaths"],0)

    def test_hunger_and_recovery(self):
        from game.economy import calculate_population_growth, calculate_stability, calculate_migration_attraction
        from game.intrigue import discontent
        key = {"house":"Briar"}
        place = db.province_details.find_one(key)
        key = {"id":place["id"]}
        db.province_details.update_one(key,dict(temperature=0,stockpiles={"Food":1},
            units={"militia":2},formations=[dict(id="g",name="Guard",owner_house="Briar",force={"militia":1})]))
        for week in range(1,5):
            run_resource_tick()
            p = db.province_details.find_one(key)
            self.assertEqual(p["stockpiles"]["Food"],0)
            self.assertEqual(p["hunger_weeks"],week)
            self.assertGreater(p["food_shortfall"],0)
            self.assertEqual(calculate_population_growth(p),0)
            self.assertEqual(p["starvation_deaths"]>0,week>=3)
        self.assertEqual(p["units"],{"militia":1})
        self.assertEqual(p["formations"][0]["force"],{"militia":1})
        healthy = dict(p,hunger_weeks=0)
        self.assertLess(calculate_stability(p),calculate_stability(healthy))
        self.assertLess(calculate_migration_attraction(p),calculate_migration_attraction(healthy))
        self.assertGreater(discontent(p),discontent(healthy))
        db.province_details.update_one(key,dict(temperature=75,stockpiles={"Food":500,"Wood":500}))
        run_resource_tick()
        recovered = db.province_details.find_one(key)
        self.assertEqual(recovered["hunger_weeks"],0)
        self.assertEqual(recovered["starvation_deaths"],0)
        self.assertGreater(recovered["stockpiles"]["Food"],0)
        self.assertGreater(calculate_population_growth(recovered),0)

    def test_council_personality_memory_and_succession(self):
        import os
        from unittest.mock import patch
        from game.strategy import remember
        from game.dynasty import save, ascend, month
        from game.calendar import date_for
        from game.rivals import run_council
        key = {"_id":"arden"}
        family = db.dynasties.find_one(key)
        self.assertTrue(all(len(p["traits"])==12 for p in family["people"].values()))
        remember("Arden","Hawthorn","Raided caravan",-15,0,104)
        remember("Arden","Hawthorn","Old feud",-50,0,260,True)
        run_council(7)
        plan = db.strategies.find_one(key)
        self.assertIsNone(db.strategies.find_one({"_id":"briar"}))
        self.assertEqual(len(plan["ambitions"]),3)
        self.assertEqual(plan["project"]["goal"],plan["ambitions"][0])
        self.assertIn("support",plan["readiness"])
        diplomacy = self.client.get("/map?panel=diplomacy").text
        self.assertIn("Ruler profile",diplomacy)
        self.assertNotIn("best_support",diplomacy)
        self.assertNotIn("AI inspection",diplomacy)
        self.assertGreater(plan["views"]["Hawthorn"]["resentment"],50)
        self.assertNotIn("AI inspection",self.client.get("/map?panel=dynasty&court=arden").text)
        with patch.dict(os.environ,LOW_AI_DEBUG="1"):
            page = self.client.get("/map?panel=dynasty&court=arden").text
            self.assertIn("AI inspection",page)
            self.assertIn("Old feud",page)
            self.assertIn("Economic council",page)
            self.assertIn("Economic plan · next 52 weeks",page)
            self.assertIn("In 26 weeks",page)
        self.games.save("quick")
        self.games.restore(self.games.active,"quick")
        self.assertEqual(plan,db.strategies.find_one(key))
        db.strategies.update_one(key,{"claim_target":"Hawthorn"})
        family = db.dynasties.find_one(key)
        now = month(date_for(14))
        family["people"][family["ruler"]]["retired"] = True
        ascend(family,now,"retired")
        save(family,now)
        run_council(14)
        child = db.strategies.find_one(key)
        self.assertIsNone(child["claim_target"])
        self.assertNotEqual(child["ruler"],plan["ruler"])
        self.assertNotEqual(child["traits"],plan["traits"])
        self.assertEqual(child["chronicle"][0]["result"],"Succession")
        events = [m["event"] for m in child["memories"]]
        self.assertIn("Old feud",events)
        self.assertNotIn("Raided caravan",events)

    def test_needed_supplies_influence_siege_choice(self):
        from game.strategy import raid_value
        from game.diplomacy import change
        from game.world import get_house_relation
        p = {"walls":1,"units":{"militia":2}}
        plan = {"traits":{"greed":50},"assessment":{"needs":{"Food":80}}}
        self.assertEqual(raid_value(plan,p,{"Wood":100}), (0,None))
        benefit,good = raid_value(plan,p,{"Food":100})
        self.assertEqual(good,"Food")
        self.assertGreater(benefit,0)
        self.assertEqual(raid_value(plan,dict(p,walls=0),{"Food":100}),(0,None))
        change("Fen","Briar","war",7,aggressor="Fen")
        self.assertEqual(get_house_relation("Fen","Briar"),"war")
        change("Fen","Briar","neutral",14)
        self.assertEqual(get_house_relation("Fen","Briar"),"vassal")

    def test_hungry_army_selects_food_producing_fort(self):
        from game.diplomacy import change
        from game.rivals import run_council
        graph = build_province_adjacency(db.map_data.find_one())
        towns = {p["id"]:p for p in db.province_details.find()}
        origin = "p5"
        db.province_details.update_one({"id":origin},{
            "units":{"militia":2,"house_footman":20},
            "stockpiles":{"Food":0,"Wood":800,"Stone":800,"Mounts":800,"Metal":800}})
        targets = sorted(i for i in graph[origin] if towns[i]["house"]!="Arden")
        barren, farm = targets[:2]
        for pid in (barren, farm):
            buildings = ["Tier 1 Housing"] + (["Tier 1 Farm"] if pid == farm else [])
            db.province_details.update_one({"id":pid},{
                "house":"Briar","walls":1,"units":{"militia":1},
                "population":3000 if pid==farm else 5000,
                "buildings":buildings,"buildings_state":[dict(name=b,status="finished") for b in buildings]})
        change("Arden","Briar","war",0,aggressor="Briar")
        run_council(7)
        order = db.unit_movements.find_one({"owner_house":"Arden","attack":True})
        self.assertEqual(order["destination_province_id"],farm)
        self.assertIn("seize Food",db.strategies.find_one({"_id":"arden"})["stage"])

    def test_planning_horizons_and_material_commitments(self):
        from unittest.mock import patch
        from game.provisions import forecast
        from game.planning import survey,crisis
        with patch("game.provisions.weather",return_value=("Winter",2,16,10)) as report:
            temps = forecast(7)
        self.assertEqual(len(temps),26)
        self.assertLessEqual(max(c.args[0] for c in report.call_args_list),35)
        p = db.province_details.find_one({"id":"p5"})
        p["buildings_state"].append(dict(name="Tier 1 Mine",status="construction",remaining_ticks=2))
        p["stockpiles"]["Food"]=0
        effects = calculate_building_effects(p)
        flows = calculate_resource_flows(p,effects)
        cold = survey(p,effects,flows,[0]*26)
        warm = survey(p,effects,flows,[70]*26)
        self.assertEqual(cold["committed"],{"Wood":24,"Stone":20})
        self.assertEqual(set(cold["outlook"]),{"4","12","26"})
        self.assertGreater(cold["targets"]["Food"],warm["targets"]["Food"])
        self.assertGreater(cold["targets"]["Wood"],warm["targets"]["Wood"])
        self.assertEqual(crisis(p,cold),"Emergency")
        self.assertEqual(crisis(dict(p,hunger_weeks=3),cold),"Collapse")

    def test_budget_routes_tax_and_reserves_tribute(self):
        from game.planning import budget
        houses = {h["name"]:h for h in db.houses.find()}
        estates = {n:[] for n in houses}
        for p in db.province_details.find():
            estates[p["house"]].append(dict(p,tax_rate=10,tax_base_remaining=1000))
        for h in houses.values():
            h["court"]={}
        db.tributes.insert_one(dict(payer="Briar",receiver="Fen",remaining=3,amount=50))
        rows=budget(houses,estates,7)
        self.assertEqual(sum(r["annual"] for r in rows.values()),1090)
        self.assertEqual(rows["briar"]["dues"],6)
        self.assertEqual(rows["briar"]["tribute"],150)
        self.assertGreaterEqual(rows["briar"]["reserve"],250)

    def test_peacetime_recruitment_preserves_growth_buffer(self):
        from game.economy import build_building_index
        from game.planning import survey
        from game.rules import load_buildings
        from game.rivals import plan_settlement
        from helpers.units_helper import load_all_units
        catalog,_ = build_building_index(load_buildings())
        p = db.province_details.find_one({"id":"p5"})
        p["buildings_state"] += [dict(name="Barracks",status="finished"),
                                dict(name="Tier 1 Mine",status="construction",remaining_ticks=2)]
        p["units"] = {}
        p["stockpiles"].update(Food=5000,Metal=500)
        effects = calculate_building_effects(p)
        jobs = calculate_resource_flows(p,effects)["labor"]["jobs"]
        p["population"] = jobs+catalog["Tier 1 Mine"]["workforce_required"]+125
        report = survey(p,effects,calculate_resource_flows(p,effects),[70]*52)
        plan = dict(assessment=dict(towns={p["id"]:report},needs={}),flags=dict(threats=[]),
                    ambitions=["Develop the estates"],objective="Repair the economy",emergency=False)
        orders = []
        def issue(place,kind,**args):
            orders.append(kind)
            return True
        plan_settlement(p,True,False,issue,catalog,load_all_units(),[70]*52,plan)
        self.assertNotIn("train_unit",orders)
        plan["flags"]["threats"] = ["Invader"]
        plan_settlement(p,True,False,issue,catalog,load_all_units(),[70]*52,plan)
        self.assertIn("train_unit",orders)

    def test_recruitment_leaves_workers_for_project(self):
        from game.economy import build_building_index
        from game.rules import load_buildings
        from game.rivals import plan_settlement
        from helpers.units_helper import load_all_units
        catalog,_=build_building_index(load_buildings())
        p=db.province_details.find_one({"id":"p5"})
        p["buildings_state"] += [dict(name="Barracks",status="finished"),
                                dict(name="Tier 1 Mine",status="construction",remaining_ticks=2)]
        p["population"]=2200
        p["stockpiles"].update(Food=5000,Metal=500)
        orders=[]
        plan_settlement(p,True,True,lambda p,k,**kw: orders.append(k),catalog,load_all_units(),[70]*26)
        self.assertNotIn("train_unit",orders)

    def test_domestic_orders_count_moving_materials_once(self):
        from game.trade import calculate_trade_routes
        from game.caravans import cargo
        graph = build_province_adjacency(db.map_data.find_one())
        land = {p["id"]:p for p in db.province_details.find({"house":"Arden"})}
        a,b = next((a,b) for a in land for b in graph[a] if b in land)
        for p in land.values():
            p["stockpiles"].update(Food=5000, Mounts=200, Tools=0)
        land[a]["stockpiles"]["Tools"]=100
        db.strategies.insert_one(dict(_id="arden",assessment={"towns":{b:{"targets":{"Tools":30}}}}))
        def demand():
            return calculate_trade_routes(db.map_data.find_one(),list(land.values()))[1].get(b,{}).get("Tools",0)
        self.assertEqual(demand(),30)
        db.caravans.insert_one(cargo(a,b,"Tools",10,[a,b],land,True))
        self.assertEqual(demand(),20)

    def test_request_warden_withdrawal(self):
        from game.world import get_house_relation
        graph = build_province_adjacency(db.map_data.find_one())
        homes = {p["id"] for p in db.province_details.find({"house":"Fen"})}
        host = next(p for p in db.province_details.find({"house":"Briar"}) if graph[p["id"]] & homes)
        guest = dict(owner_house="Fen",owner_id=None,unit_id="house_footman",count=6)
        db.province_details.update_one({"id":host["id"]},{"foreign_units":[guest]})
        for panel in ("military","province","diplomacy"):
            page = self.client.get("/map",query_string=dict(panel=panel,province=host["id"])).text
            self.assertIn("Ask Fen to withdraw all troops",page)
        result = self.client.post("/api/allies/fen/withdraw")
        self.assertEqual(result.status_code,200)
        self.assertEqual(get_house_relation("Fen","Briar"),"vassal")
        movement = db.unit_movements.find_one({"owner_house":"Fen","status":"moving"})
        self.assertEqual(movement["count"],6)
        self.assertIn(movement["destination_province_id"],homes)

    def test_weather_changes_ai_plans(self):
        from game.economy import build_building_index
        from game.rules import load_buildings
        from game.rivals import plan_settlement
        from helpers.units_helper import load_all_units
        catalog,_ = build_building_index(load_buildings())
        p = db.province_details.find_one({"id":"p5"})
        p["buildings_state"].append(dict(name="Barracks",status="finished"))
        p["stockpiles"]["Food"] = 450
        def orders(temp):
            issued = []
            def issue(place,kind,**args):
                issued.append((kind,args.get("building_name")))
                return True
            plan_settlement(p,True,False,issue,catalog,load_all_units(),[temp]*12)
            return issued
        for extreme in (0,100):
            self.assertEqual(orders(extreme),[("build_upgrade","Tier 1 Farm")])
        self.assertIn(("train_unit",None),orders(75))

    def test_villages_build_workshops_without_player_automation(self):
        from game.rivals import run_council
        from unittest.mock import patch
        with patch("game.rivals.forecast",return_value=[60]*12):
            run_council(7)
        self.assertTrue(any("Tier 1 Sawmill" in p["buildings"] for p in db.province_details.find({"house":"Arden"})))
        for p in db.province_details.find({"house":"Briar"}):
            self.assertTrue(all(s["status"]=="finished" for s in p["buildings_state"]))

    def test_house_economic_policy(self):
        from game.rivals import run_council
        from game.commerce import GOODS
        run_council(7)
        self.assertIsNone(db.strategies.find_one({"_id":"briar"}))
        for plan in db.strategies.find():
            policy = plan["policy"]
            self.assertEqual(policy["review"],7)
            self.assertEqual(set(policy["annual"]),set(GOODS))
            towns = plan["assessment"]["towns"]
            self.assertEqual(Counter(g for r in towns.values() for g in r.get("focus",[])),Counter(GOODS))
            self.assertLessEqual(sum(r["port"] for r in towns.values()),1)
            for r in towns.values():
                if r.get("chosen"):
                    self.assertEqual(r["pipeline"][0],r["chosen"])
        run_council(35)
        self.assertEqual(db.strategies.find_one({"_id":"arden"})["policy"]["review"],35)

    def test_paid_deliveries_remembered_only_after_arrival(self):
        from game.commerce import suppliers, delivery, value, quote
        trip = dict(sender="Arden",receiver="Vey",destination="p5",amount=90,resource="Metal")
        delivery(trip,7)
        self.assertFalse(suppliers(7))
        delivery(dict(trip,deal_gold=400),7)
        self.assertEqual(suppliers(7)["Vey"]["Arden"]["Metal"],90)
        self.assertEqual(suppliers(7+26*7)["Vey"]["Arden"]["Metal"],45)
        self.assertFalse(suppliers(7+52*7))
        self.assertGreater(value(0,50,0,20),value(900,50,15,0))
        seller = dict(traits=dict(greed=100),policy=dict(prices={"Metal":.5}))
        buyer = dict(policy=dict(prices={"Metal":2},dependency={}))
        first = quote("Metal",10,buyer,seller,"Arden")
        buyer["policy"]["dependency"]["Arden"] = 90
        self.assertGreater(quote("Metal",10,buyer,seller,"Arden"),first)
        self.assertIsNone(quote("Metal",10,seller,buyer,"Vey"))

    def test_sea_supplier_requires_a_free_ship(self):
        from game.deals import best_offer
        from game.naval import coastline
        coast = coastline()
        a,b = list(coast)[:2]
        places = {pid:dict(house=name,buildings_state=[dict(name="Port",status="finished")],
                           fleet={"trade":1}) for pid,name in ((a,"Arden"),(b,"Vey"))}
        args = (dict(name="Vey",treasury=500),dict(name="Arden"),places,{b:{"Food":10}},
                {a:{"Food":40,"Mounts":0}},{a:set(),b:set()},{},{})
        offer = best_offer(*args,shipping=(coast,Counter()))[1]
        self.assertEqual((offer["ships"],offer["mounts"]),(1,0))
        self.assertIsNone(best_offer(*args,shipping=(coast,Counter({a:1}))))
        for port in (a,b):
            places[port]["siege"] = {"attacker":"Briar"}
            self.assertIsNone(best_offer(*args,shipping=(coast,Counter())))
            del places[port]["siege"]

    def test_early_domestic_relief_protects_the_sender(self):
        from unittest.mock import patch
        from game.trade import calculate_trade_routes
        towns = list(db.province_details.find({"house":"Arden"}))
        buyer, seller = towns[:2]
        # Give both donors a surplus above fourteen weeks of current upkeep.
        # Neither should have enough on its own to cover the buyer's winter.
        for donor in towns[1:]:
            consumption = calculate_resource_flows(donor,calculate_building_effects(donor))["consumption"]["Food"]
            donor["stockpiles"]["Food"] = 14*consumption + 350
        buyer["stockpiles"]["Food"] = 350
        def market(t):
            with patch("game.provisions.forecast",return_value=[t]*12):
                return calculate_trade_routes(db.map_data.find_one(),towns)[1]
        calm = market(75)
        self.assertEqual(calm.get(buyer["id"],{}).get("Food",0),0)
        cold = market(0)
        relief = cold[buyer["id"]]["Food"]
        self.assertGreater(relief,0)
        self.assertEqual(sum(cold[p["id"]]["Food"] for p in towns[1:]), -relief)
        for sender in towns[1:]:
            sent = -cold[sender["id"]]["Food"]
            self.assertGreater(sent, 0)
            use = calculate_resource_flows(sender,calculate_building_effects(sender))["consumption"]["Food"]
            self.assertGreaterEqual(sender["stockpiles"]["Food"]-sent,14*use)
