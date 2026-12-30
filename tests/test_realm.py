"""Integration checks for map panels using disposable campaign databases."""
import re
import tempfile
import unittest

from app import create_app
from game.bulletin import bulletin
from game.storage import db
from routes.realm import PANELS


class RealmTests(unittest.TestCase):
    def setUp(self):
        from legacy_marches import legacy_map
        legacy_map(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(tmp.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Marches", "marches", "rowan", "standard")
        self.client = app.test_client()
        self.client.get(ticket, follow_redirects=True)
        self.map = self.client.get("/map").text
        self.ticket = re.search(r'data-view="([a-f0-9]+)"',self.map)[1]
        self.headers = {"X-Map-Action":"1", "X-Campaign":self.games.active, "X-Clock-View":self.ticket}

    def panel(self, key, province="p4"):
        response = self.client.get("/api/realm", query_string=dict(panel=key,province=province),
                                   headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.text

    def post(self, path, **data):
        response = self.client.post(path, data=data, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.is_json)
        return response.json

    def advance(self):
        result = self.client.post("/api/clock/week", json=dict(view=self.ticket,
            campaign=self.games.active,turn=db.campaign.find_one()["turn"]))
        self.assertEqual(result.status_code, 200, result.data)
        return result.json

    def test_activity_is_local_and_only_for_test13(self):
        import sqlite3
        from contextlib import closing
        from game.bulletin import publish
        path = self.games.data/"Test13-activity.sqlite3"
        rows = [dict(action="click",screen="province",target="build")]
        self.client.post("/api/activity",headers=self.headers,json=rows)
        self.assertFalse(path.exists())
        db.campaign.update_one({"_id":"info"},{"name":"Test13"})
        with self.client.application.test_request_context("/map"):
            publish([("news",f"Report {i}",None) for i in range(65)])
            self.client.application.process_response(self.client.application.response_class())
        self.client.post("/api/activity",headers=self.headers,json=rows)
        with closing(sqlite3.connect(path)) as log:
            self.assertEqual(log.execute("select count(*) from notifications where message like 'Report %'").fetchone()[0],65)
            self.assertEqual(log.execute("select target from interactions").fetchone()[0],"build")

    def test_map_starts_clear_and_opens_provinces(self):
        self.assertIn('<main id="atlas" class="closed">', self.map)
        for html in (self.map,self.panel("realm"),self.panel("map")):
            self.assertIn('id="panel" inert hidden',html)
            self.assertNotIn('data-panel="realm"',html)
            self.assertNotIn("Realm overview",html)
        for pid in ("p4","p5","p1"):
            page = self.panel("province",pid)
            self.assertIn(f'data-name="province" data-pid="{pid}"',page)
            self.assertNotIn('id="panel" inert hidden',page)
            self.assertNotIn('data-panel="realm"',page)

    def test_panels_clock_ownership_and_resource_bar(self):
        self.assertIn("12,000",self.map)
        self.assertIn("1,400",self.map)
        for panel in PANELS:
            with self.subTest(panel=panel):
                self.assertIn(f'data-name="{panel}"',self.panel(panel))
        self.assertNotIn("Local reserves",self.panel("province","p5"))
        self.assertEqual(self.client.post("/province/p5/commands",data=dict(
            command_type="build_start",building_name="Barracks"),headers=self.headers).status_code,403)
        self.advance()
        food = sum(p["stockpiles"]["Food"] for p in db.province_details.find({"house":"Rowan"}))
        self.assertIn(f"{food:,.0f}",self.panel("economy"))

    def test_order_and_notifications(self):
        self.post("/province/p4/commands",command_type="build_start",building_name="Barracks")
        self.assertIn("Barracks",self.panel("orders"))
        self.advance()
        self.assertIn("Construction started",self.panel("events"))
        self.assertTrue(bulletin()["unread"])
        self.games.save("quick")
        self.post("/api/notifications/read")
        self.assertFalse(bulletin()["unread"])
        for _ in range(5):
            self.advance()
        self.assertIn("Recruit troops",self.panel("military"))
        self.assertTrue(any(e["province"] == "p4" and "Barracks completed in Redhaven" in e["message"]
                            for e in bulletin()["events"]))
        self.assertTrue(bulletin()["unread"])
        self.games.new("Empty", "blank", None, "standard")
        self.assertFalse(bulletin()["events"])
        self.assertEqual(self.client.get("/api/realm").status_code,200)

    def form_army(self, pid="p4", **force):
        result = self.post(f"/province/{pid}/commands", command_type="organize", army_name="Watch",
                           **{"force_" + uid: n for uid, n in force.items()})
        place = db.province_details.find_one({"id":pid})
        self.assertTrue(place.get("formations"), result)
        return place["formations"][0]["id"]

    def march(self, key, target, origin="p4"):
        return self.post(f"/province/{origin}/commands", command_type="march", army_id=key, to_province_id=target)

    def test_stationed_troops_add_stability_once(self):
        from game.economy import calculate_stability, stability_factors
        from game.engine import run_prosperity_tick
        from game.military import run_unit_movement_tick
        def town(pid="p4"):
            return db.province_details.find_one({"id":pid})
        def bonus(pid="p4"):
            return stability_factors(town(pid))["Stationed troops"]
        db.province_details.update_one({"id":"p4"}, {"units":{"militia":2,"house_footman":1},"tax_rate":25})
        self.assertEqual(bonus(),15)
        self.assertEqual(calculate_stability(town())-calculate_stability(dict(town(),units={})),15)
        self.assertEqual(stability_factors(dict(town(),foreign_units=[dict(count=3)]))["Stationed troops"],15)
        key = self.form_army(house_footman=1)
        self.assertEqual(bonus(),15)
        self.assertIn("Stationed troops",self.panel("economy","p4"))
        before = bonus("p1")
        run_prosperity_tick()
        old_stability = town()["stability"]
        self.march(key,"p1")
        self.advance()
        self.assertEqual(bonus(),10)
        run_prosperity_tick()
        self.assertEqual(town()["stability"],old_stability-5)
        for _ in range(3):
            run_unit_movement_tick()
        self.assertEqual(bonus("p1"),before+5)

    def test_movement_trade_and_cancel(self):
        self.march(self.form_army(militia=1), "p1")
        self.post("/province/p4/commands",command_type="trade_route",trade_to_id="p7",resource="Wood",amount=5)
        self.post("/province/p4/commands",command_type="set_tax_rate",tax_rate=16)
        tax = db.house_commands.find_one({"command_type":"set_tax_rate"})
        self.post(f"/commands/{tax['_id']}/cancel")
        self.advance()
        self.assertIn("5 Wood per week",self.panel("trade"))
        self.assertIn("Northfield",self.panel("military"))
        self.assertEqual(db.province_details.find_one({"id":"p4"})["tax_rate"],25)
        self.assertEqual(db.unit_movements.find_one()["count"],1)
        self.post("/houses/arden/declare-war")
        self.assertIn("Offer peace",self.panel("diplomacy"))
        self.assertIn("War declared",self.panel("events"))


    def test_industrial_estate_bonus(self):
        db.province_details.update_one({"id":"p4"}, dict(specialization="Industrial",
            population=2000, stability=60, buildings=["Tier 3 Housing"],
            buildings_state=[dict(name="Tier 3 Housing",status="finished")]))
        estate = self.panel("economy")
        self.assertTrue("Includes +25% Industrial tax income" in estate)
        self.assertTrue("Industrial · +25% natural growth" in estate)

    def test_estate_removes_development_and_shows_domain_and_slider(self):
        from game.engine import weekly_flows
        p = db.province_details.find_one({"id": "p4"})
        initial = next(weekly_flows([p]))[2]["production"]
        db.province_details.update_one({"id":"p4"},{"development":3})
        self.assertEqual(next(weekly_flows([dict(p,development=3)]))[2]["production"],initial)
        self.assertTrue(self.post("/province/p4/commands",command_type="invest",level=0)["retry"])
        estate = self.panel("economy")
        for text in ("Development","Local reserves","Tax records","How staffing and richness"):
            self.assertNotIn(text,estate)
        for text in ('id="flow-domain"', 'type="range"', 'name="tax_rate"', "8 stability"):
            self.assertIn(text,estate)
        local = self.panel("province")
        for text in ("Base output","Temperature ·", "Richness ·","Staffing ·",'aria-label="Food storage limit"'):
            self.assertIn(text,local)
        build = self.panel("build")
        self.assertIn("10,000 shared storage",build)
        self.assertNotIn(">Upgrade</small>",build)

    def test_shipments_respect_stock_and_owner(self):
        for target, amount in (("p1", 35), ("p5", 50), ("p1", 99999), ("p1", -5)):
            self.post("/province/p4/commands", command_type="transfer", destination=target,
                      resource="Wood", amount=amount)
        self.advance()
        def wood(pid):
            return db.province_details.find_one({"id": pid})["stockpiles"]["Wood"]
        self.assertEqual(wood("p1"), wood("p7"))
        self.assertEqual(db.caravans.find_one({"origin":"p4"})["mounts"], 12)
        self.advance()
        self.assertEqual(wood("p1"), wood("p7") + 35)
        # The capital burns four more wood per week to heat its extra households.
        self.assertEqual(wood("p4"), wood("p7") - 35 - 8)
        self.assertEqual(len(list(db.house_commands.find({"status": "failed"}))), 3)

    def test_workshop_chain_on_older_world(self):
        names = ["Tier 1 " + name for name in ("Sawmill", "Stonemill", "Forge", "Smith")]
        db.province_details.update_one({"id": "p4"}, dict(
            resources=["Food", "Wood", "Stone", "Metal Ore", "Metal", "Tools"],
            buildings_state=[], buildings=names,
            stockpiles={"Food": 500, "Wood": 100, "Stone": 100, "Metal Ore": 30, "Mounts": 30}))
        self.assertNotIn('data-panel="industry"', self.panel("economy"))
        self.advance()
        def stock():
            return db.province_details.find_one({"id": "p4"})["stockpiles"]
        # The Smith must wait for the first Plank delivery before paying upkeep.
        self.assertEqual(stock()["Planks"], 18)
        self.assertEqual(stock()["Slabs"], 18)
        self.assertEqual(stock()["Metal"], 15)
        self.assertEqual(stock()["Tools"], 0)
        self.post("/province/p4/commands", command_type="set_policy", priority="balanced", workshops="off")
        self.advance()
        self.assertEqual(stock()["Tools"], 8)
        self.assertEqual(stock()["Metal"], 0)
        self.advance()
        # Household heating exhausted Wood, so the Stonemill cannot pay upkeep.
        self.assertEqual(stock()["Wood"], 0)
        self.assertEqual(stock()["Slabs"], 18)

    def test_house_shortage_thresholds(self):
        from unittest.mock import patch
        def forecast(p,*args):
            return {"Metal":10,"Tools":11,"Wood":52,"Stone":53,"Planks":0} if p["id"]=="p4" else {}
        with patch("game.shortages.forecast",side_effect=forecast):
            html = self.panel("province")
        notices = [e["message"] for e in bulletin()["events"] if e.get("problem")=="stock-p4"]
        self.assertEqual(len(notices),1)
        self.assertIn("Wood · 52w",notices[0])
        self.assertNotIn("Stone",notices[0])
        self.assertIn("53w left",html)
        for good in ("Metal","Tools","Planks"):
            button = html.split(f'data-resource="{good}"',1)[1].split("</button>",1)[0]
            table = html.split(f'aria-label="{good} by settlement"',1)[1].split("</table>",1)[0]
            self.assertEqual("supply-alert" in button,good!="Tools")
            self.assertEqual("supply-critical" in table,good!="Tools")

    def test_expired_trade_invitation_is_silent(self):
        from game.deals import review
        self.setup_friendly_market("Arden","Rowan")
        review(0)
        offer = db.trade_offers.find_one()
        events = review(offer["expires"])
        self.assertFalse(db.trade_offers.find_one({"_id":offer["_id"]}))
        self.assertFalse(any("expired" in entry[1] for entry in events))

    def test_labor_and_shortage_forecast(self):
        from game.engine import weekly_flows
        p = db.province_details.find_one({"id": "p4"})
        full = next(weekly_flows([p]))[2]
        p["population"] = full["labor"]["jobs"] / 2
        limited = next(weekly_flows([p]))[2]
        self.assertEqual(limited["production"]["Wood"], full["production"]["Wood"] / 2)
        db.province_details.update_one({"id": "p4"}, dict(
            stockpiles={"Food": 80}, units={"militia":300}, buildings_state=[], buildings=[]))
        self.assertIn("Critical settlement supply", self.panel("map"))
        # 36 civilian food plus 60 for three full militia units.
        self.assertIn("Estimated depletion in 1 week", self.panel("province"))
        db.province_details.update_one({"id": "p4"}, {"units": {}})
        self.assertIn("Estimated depletion in 3 weeks", self.panel("province"))
        db.campaign.update_one({}, {"turn": 364})
        self.advance()
        self.assertNotIn("Tax records", self.panel("economy"))
        self.assertEqual(sum(p["accounts"][0]["income"] for p in db.province_details.find({"house": "Rowan"})),
                         db.houses.find_one({"id": "rowan"})["last_income"])

    def test_mixed_army_takes_capital_and_records_losses(self):
        db.province_details.update_one({"id":"p4"}, {"units":{"house_archer":2,"house_footman":2}})
        self.post("/houses/arden/declare-war")
        key = self.form_army(house_archer=2, house_footman=2)
        self.assertIn("Watch", self.panel("military"))
        self.march(key, "p5")
        self.advance()
        self.assertIn("2w remaining", self.panel("military"))
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"], {})
        self.advance()
        self.assertIn("1w remaining", self.panel("military"))
        result = self.advance()
        self.assertTrue(result["pause"])
        capital = db.province_details.find_one({"id":"p5"})
        report = db.battles.find_one()
        self.assertTrue(report["won"])
        self.assertEqual(capital["house"], "Rowan")
        self.assertEqual(sum(capital["units"].values()) + report["lost_a"], 4)
        self.assertEqual(report["lost_d"] + sum(report["fled"].values()), 4)
        self.assertNotEqual(db.houses.find_one({"id":"arden"})["capital_province_id"], "p5")
        self.assertIn("Battle reports", self.panel("military"))
        self.assertIn("Rowan captured Alderkeep", self.panel("events"))
        self.assertIn("Local reserves", self.panel("province","p5"))
        self.assertFalse(db.unit_movements.find_one({"status":"moving"}))

    def test_defender_holds_and_survivors_fall_back(self):
        self.post("/houses/arden/declare-war")
        db.province_details.update_one({"id":"p4"}, {"units":{"house_archer":3}})
        self.march(self.form_army(house_archer=3), "p5")
        for _ in range(3):
            self.advance()
        fight = db.battles.find_one()
        self.assertFalse(fight["won"])
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"], "Arden")
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"], {"house_archer":1})
        self.assertEqual(fight["retreat"], "Redhaven")

    def test_peace_halt_and_neutral_borders(self):
        db.province_details.update_one({"id":"p4"}, {"units":{"house_archer":2}})
        key = self.form_army(house_archer=2)
        def march():
            self.march(key, "p5")
            self.advance()
        march()
        self.advance()
        self.advance()
        from game.accords import causes
        self.assertIn("retaliation",causes("Arden","Rowan",21))
        self.assertFalse(db.battles.find_one())
        from game.diplomacy import peace
        self.post("/houses/arden/declare-war")
        peace("Rowan","Arden",21)
        response=self.post("/houses/arden/declare-war")
        self.assertIn("War declared",response["messages"][0])

    def test_training_charges_local_population_only_when_started(self):
        from game.orders import run_house_command_tick
        key = {"id": "p4"}
        p = db.province_details.find_one(key)
        db.province_details.update_one(key, {
            "population": 200,
            "buildings_state": p["buildings_state"] + [dict(name="Barracks", status="finished")]})
        def train(count):
            return self.post("/province/p4/commands", command_type="train_unit",
                             unit_id="militia", count=count)
        self.assertTrue(train(3)["retry"])
        train(2)
        self.assertEqual(db.province_details.find_one(key)["population"], 200)
        self.assertEqual(run_house_command_tick()["completed"], 1)
        self.assertEqual(db.province_details.find_one(key)["population"], 0)
        self.assertTrue(train(1)["retry"])

    def test_command_views(self):
        key = self.form_army(militia=1)
        panel = self.panel("military")
        self.assertNotIn('id="army-overview"', self.panel("province"))
        organize = panel.split('data-section="Organize"',1)[1].split('data-section="Recruit"',1)[0]
        self.assertIn('id="army-overview"', organize)
        self.assertNotIn('March orders', organize)
        self.assertNotIn('id="march"', organize)
        self.assertIn('aria-label="Weekly upkeep"', organize)
        self.assertIn('Gold · wage share per week', organize)
        self.assertIn('Food per week', organize)
        self.assertIn('data-army-tab="forces"', organize)
        self.assertIn('data-army-tab="towns"', organize)
        self.assertIn(f'aria-expanded="false" aria-controls="stores-{key}"', organize)
        self.assertIn(f'<section hidden class="command-card" id="stores-{key}"', organize)
        self.assertIn(f'data-stores="{key}"', organize)
        self.assertIn('data-army-page="towns"',panel)
        self.assertNotIn('data-section="Armies"',panel)
        self.assertNotIn('data-section="Supply"',panel)
        for name,amount in (("Rowan",31),("Arden",42)):
            db.caravans.insert_one(dict(origin="p4",destination="p1",sender=name,receiver=name,
                resource="Tools",amount=amount,mounts=12,step=0,path=["p4","p1"],automatic=True))
        section=self.panel("trade").split('data-section="Caravans"')[1].split("</section>")[0]
        self.assertIn("31 Tools",section)
        self.assertNotIn("42 Tools",section)

    def test_war_dock_and_opponent(self):
        from game.diplomacy import change
        change("Rowan", "Vey", "war", 0, reason="land", aggressor="Vey")
        self.assertIn('id="war-dock"', self.map)
        panel = self.panel("diplomacy")
        self.assertIn('data-wars="1"', panel)
        self.assertIn('data-front-id="vey"', panel)

    def test_army_disband_preserves_garrison(self):
        from game.formations import roster
        key = self.form_army(militia=2)
        def units():
            return roster(db.province_details.find_one({"id":"p4"}), "Rowan")
        before = units()[1]
        for remaining in (1, 0):
            self.post("/province/p4/commands",command_type="disband_unit",army_id=key,unit_id="militia",count=1)
            self.advance()
            armies, free = units()
            self.assertEqual(free,before)
            self.assertEqual(sum(a["force"]["militia"] for a in armies), remaining)

    def test_isolation_and_estate(self):
        from game.world import isolated_holdings
        from game.economy import calculate_stability
        graph = {"a":{"b"}, "b":{"a","c"}, "c":{"b"}}
        places = [dict(id=p,house="A") for p in graph]
        seats = {"A":"a"}
        self.assertFalse(isolated_holdings(graph, places, seats))
        places[1]["house"] = "B"
        self.assertEqual(isolated_holdings(graph, places, seats), {"c"})
        town = db.province_details.find_one({"id":"p4"})
        self.assertEqual(calculate_stability(town)-calculate_stability(town,isolated=True),60)
        for key in ("growth","stability","prosperity","workforce"):
            self.assertIn('aria-describedby="flow-'+key+'"',self.panel("economy"))
        self.assertNotIn("<h2>Notifications",self.panel("realm"))

    def test_opinion_map_and_private_shipments(self):
        import json
        from game.strategy import remember
        remember("Arden","Rowan","Broke a promise",-30,0)
        db.caravans.insert_one(dict(origin="p5", destination="p2", sender="Arden", receiver="Vey",
            resource="Tools", amount=5, mounts=2, step=0, path=["p5","p2"], automatic=True, deal_gold=10))
        panel = self.panel("trade")
        self.assertNotIn("Agreed shipments on the road", panel)
        data = json.loads(panel.split('id="chart-data" type="application/json">')[1].split('</script>')[0])
        views = next(p["politics"]["views"] for p in data if p["house"]=="Arden")
        self.assertLess(views["Rowan"]["score"],0)
        self.assertIn("Broke a promise",views["Rowan"]["memories"])

    def test_personal_reports(self):
        db.battles.insert_one(dict(turn=0, attacker="Arden",defender="Vey",place="Foreign battle"))
        db.raids.insert_one(dict(turn=0,participants=["Arden","Vey"],message="Foreign raid"))
        db.raids.insert_one(dict(turn=0,participants=["Rowan","Vey"],message="Home raid"))
        panel = self.panel("military")
        self.assertNotIn("Foreign battle",panel)
        self.assertNotIn("Foreign raid",panel)
        self.assertIn("Home raid",panel)

    def test_realm_panel_revision_and_lazy_forecast(self):
        def get(panel, **extra):
            return self.client.get("/api/realm?panel="+panel+"&province=p4",
                                   headers={**self.headers, **extra})
        full = get("province")
        version = full.headers["X-Realm-Revision"]
        partial = {"X-Panel-Revision":version, "X-Panel-Lazy":"1"}
        self.assertIn('id="chart-data"',full.text)
        build = get("build", **partial)
        self.assertNotIn('id="chart-data"',build.text)
        self.assertEqual(build.data,get("build", **partial).data)
        self.assertEqual(get("build", **{"X-Panel-Hit":version}).status_code,204)
        name = re.search(r'data-preview="([^"]+)"',build.text)[1]
        def preview():
            return self.client.get("/api/upgrade-preview", headers=partial,
                                   query_string=dict(province="p4",building=name))
        self.assertIn("Workers available",preview().text)
        self.assertIn(preview().text,get("build").text)
        reply = self.post("/province/p4/commands", command_type="storage",
                          operation="limit", resource="Wood", limit=1234)
        self.assertFalse(reply.get("retry"),reply)
        self.assertEqual(preview().status_code,409)
        updated = get("province", **partial)
        self.assertIn('id="chart-data"',updated.text)
        self.assertIn('value="1234"',updated.text)
        version = updated.headers["X-Realm-Revision"]
        self.advance()
        after = get("province", **{"X-Panel-Hit":version})
        self.assertEqual(after.status_code,200)
        self.assertNotEqual(after.headers["X-Realm-Revision"],version)

    def test_trade_navigation(self):
        page = self.panel("trade")
        for name in ("Trade", "Routes", "Merchant Fleets", "Negotiations", "Caravans"):
            self.assertIn(f'data-section="{name}"', page)
        self.assertNotIn('data-section="Agreements"', page)
        self.assertNotIn('data-section="Requests"', page)
        self.assertNotIn('data-section="History"', page)
        self.assertNotIn('data-section="Policies"', page)
        self.assertNotIn('class="trade-policies"', page)

    def test_trade_starts_without_a_destination(self):
        section = self.panel("trade").split('data-section="Trade"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Click another town to send goods from", section)
        self.assertIn('<input type="hidden" name="trade_to_id">', section)
        self.assertNotIn("Choose a town", section)
        import json
        towns = json.loads(section.split('id="trade-towns">')[1].split('</script>')[0])
        self.assertNotIn("p4", {t["id"] for t in towns})
        self.assertIn("p1", {t["id"] for t in towns})
        self.assertIn('type="submit" disabled>Send now', section)

    def test_trade_editor_incoming(self):
        from game.caravans import save_order
        save_order("p4", "Rowan", "p1", "Wood", 19, once=True)
        save_order("p4", "Rowan", "p1", "Metal", 12)
        trip = db.caravans.find_one({"destination":"p1"})
        db.caravans.update_one({"_id":trip["_id"]}, {"step":len(trip["path"])-2,"elapsed":99})
        def incoming(pid):
            panel = self.panel("trade",pid)
            self.assertIn('data-mode-route="sea"',panel)
            self.assertIn('id="trade-lanes"',panel)
            return panel.split('class="trade-imports"',1)[1].split('class="trade-editor"',1)[0]
        self.assertIn("+19",incoming("p1"))
        self.assertNotIn("+19",incoming("p4"))
        self.assertNotIn("+12",incoming("p1"))
        db.caravans.update_one({"_id":trip["_id"]}, {"aid":True})
        self.assertNotIn("+19",incoming("p1"))

    def test_pair_groups_reverse_routes_and_cargo(self):
        from game.caravans import save_order
        save_order("p4", "Rowan", "p1", "Food", 50)
        save_order("p1", "Rowan", "p4", "Mounts", 20)
        save_order("p1", "Rowan", "p4", "Wood", 12, once=True)
        panel = self.panel("trade")
        routes = panel.split('data-section="Routes"', 1)[1].split('</section>', 1)[0]
        self.assertEqual(routes.count('data-pair-from='), 1)
        self.assertIn('2 weekly', routes)
        self.assertEqual(panel.count('data-partner="p1" data-weekly'), 2)
        self.assertIn('data-partner="p1" data-cargo', panel)

    def test_market_contract_in_routes(self):
        from game.deals import schedule
        deal = schedule(dict(weekly=True, origin="p5", destination="p4", sender="Arden",
                             receiver="Rowan", amount=100, resource="Stone", gold=5,
                             duration=16, interval=4, board="Copper Vale", pair="arden|rowan"), 0)
        routes = self.panel("trade").split('data-section="Routes"',1)[1].split("</section>",1)[0]
        self.assertIn("Copper Vale market",routes)
        self.assertIn("4w round trip",routes)
        self.assertIn('data-post-similar="'+deal["_id"]+'"',routes)
        self.assertIn('/api/trade/offers/'+deal["_id"],routes)
        self.post("/api/trade/offers/"+deal["_id"],decision="cancel")
        self.assertIsNone(db.trade_agreements.find_one({"_id":deal["_id"]}))

    def test_weekly_route_sections_and_quick_amount(self):
        from game.caravans import save_order
        from game.deals import schedule
        save_order("p4", "Rowan", "p1", "Food", 50)
        save_order("p1", "Rowan", "p4", "Mounts", 20)
        save_order("p4", "Rowan", "p5", "Wood", 12)
        schedule(dict(weekly=True, origin="p5", destination="p4", sender="Arden",
                      receiver="Rowan", amount=10, resource="Stone", gold=5, duration=16), 0)
        routes = self.panel("trade").split('data-section="Routes"',1)[1].split("</section>",1)[0]
        internal, external = routes.split("<h2>External")
        self.assertIn("<h2>Internal",internal)
        self.assertEqual(internal.count('class="route-pair"'),1)
        self.assertEqual(internal.count('class="route-quick"'),2)
        self.assertEqual(external.count('class="route-pair"'),1)
        self.assertEqual(external.count('type="range"'),1)
        self.assertIn("House Arden",external)
        self.assertIn("Stone · Signed",external)
        self.assertIn('End agreement',external)
        self.assertIn('Next dispatch',external)
        self.assertIn('Expires',external)
        self.assertNotIn('data-show="Agreements"',external)
        route = db.player_trade_routes.find_one({"to":"p5"})
        self.assertIn('data-edit-route="'+route["_id"]+'"',external)
        self.post("/province/p4/commands",command_type="trade_save",trade_to_id="p5",
                  route_id=route["_id"],resource="Wood",transport="land",amount=420)
        self.assertEqual(db.player_trade_routes.find_one({"to":"p5"})["amount"],420)
        self.assertEqual(db.player_trade_routes.find_one({"from":"p1"})["amount"],20)
        self.assertEqual(db.trade_agreements.find_one()["amount"],10)

    def test_disband_to_recruiting_towns(self):
        from game.military import run_unit_movement_tick
        def town(pid):
            return db.province_details.find_one({"id":pid})
        db.province_details.update_one({"id":"p4"},{"units":{"militia":200,"house_footman":100}})
        db.province_details.update_one({"id":"p1"},{"units":{"militia":200}})
        key=self.form_army(militia=100,house_footman=100)
        self.march(key,"p1")
        self.advance()
        for _ in range(3):
            run_unit_movement_tick()
        url="/province/p1/commands"
        self.post(url,command_type="organize",army_id=key,release=1)
        page=self.panel("military","p1")
        self.assertIn('id="disband-dialog"',page)
        self.assertIn('name="return:militia:p4"',page)
        before=[town(pid)["population"] for pid in ("p4","p1")]
        order={"return:militia:p4":100,"return:house_footman:p4":100,"return:militia:p1":100}
        result=self.post(url,command_type="disband_troops",**order)
        self.assertFalse(result.get("retry"),result)
        self.assertEqual(town("p1")["units"],{"militia":100})
        self.assertEqual([town(pid)["population"] for pid in ("p4","p1")],[before[0]+200,before[1]+100])
        self.assertTrue(self.post(url,command_type="disband_troops",**order)["retry"])
        self.assertEqual(town("p1")["population"],before[1]+100)

    def test_recruit_origin_survives_army_transfer(self):
        from game.military import run_unit_training_tick,run_unit_movement_tick
        def town(pid):
            return db.province_details.find_one({"id":pid})
        db.province_details.update_one({"id":"p4"},{"units":{},"units_state":[
            dict(unit_id="militia",count=1,remaining_ticks=1)]})
        run_unit_training_tick()
        self.assertEqual(town("p4")["garrison_homes"]["Rowan"]["militia"],["p4"])
        key=self.form_army(militia=1)
        self.march(key,"p1")
        self.advance()
        for _ in range(3):
            run_unit_movement_tick()
        url="/province/p1/commands"
        self.post(url,command_type="organize",army_name="Reserve",force_militia=2)
        peer=next(a["id"] for a in town("p1")["formations"] if a["id"]!=key)
        self.post(url,command_type="organize",army_id=key,army_name="Watch",partner=peer,force_militia=2)
        self.post(url,command_type="organize",army_id=peer,army_name="Reserve",partner=key,force_militia=2)
        self.post(url,command_type="organize",army_id=peer,release=1)
        before=town("p4")["population"]
        self.post(url,command_type="disband_troops",**{"return:militia:p4":1})
        self.assertEqual(town("p4")["population"],before+100)
        self.assertEqual(town("p1")["formations"][0]["homes"]["militia"],["p1"])

    def test_disband_cannot_touch_assigned_units(self):
        self.form_army(militia=2)
        url="/province/p4/commands"
        for count in (0,-1,2):
            result=self.post(url,command_type="disband_troops",**{"return:militia:p4":count})
            self.assertTrue(result["retry"])
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"]["militia"],3)

    def test_transfer_between_armies(self):
        from game.formations import roster
        first = self.form_army(militia=1)
        url = "/province/p4/commands"
        self.post(url,command_type="organize",army_name="Second",force_militia=2)
        def troops():
            p = db.province_details.find_one({"id":"p4"})
            return roster(p,p["house"])
        groups,free = troops()
        second = groups[1]["id"]
        self.assertFalse(free)
        self.post(url,command_type="organize",army_id=first,army_name="Watch",partner=second,force_militia=2)
        self.assertEqual([a["force"]["militia"] for a in troops()[0]],[2,1])
        self.post(url,command_type="organize",army_id=first,release=1)
        self.assertEqual(troops()[1]["militia"],2)

    def test_recruitment_reserves_and_disband(self):
        p = db.province_details.find_one({"id":"p4"})
        db.province_details.update_one({"id":"p4"}, {
            "buildings_state":p["buildings_state"]+[dict(name="Barracks",status="finished")]})
        self.post("/province/p4/commands", command_type="train_unit", unit_id="house_footman", count=1)
        self.post("/province/p4/commands", command_type="train_unit", unit_id="militia", count=2)
        self.advance()
        p = db.province_details.find_one({"id":"p4"})
        self.assertEqual(len(p["units_state"]), 1)
        self.assertEqual(p["units_state"][0]["unit_id"], "militia")
        self.assertIn("56 Metal", self.panel("events"))
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"]["militia"], 4)
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"]["militia"], 5)
        self.post("/province/p4/commands", command_type="disband_unit", unit_id="militia", count=1)
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"]["militia"], 4)

    def test_expedition_returns_and_hostile_borders_end_paths(self):
        from game.world import _set_relation
        _set_relation("Rowan", "Arden", "war")
        _set_relation("Rowan", "Vey", "war")
        db.province_details.update_one({"id":"p4"}, {"units":{"house_archer":2}})
        key = self.form_army(house_archer=1)
        def choices():
            from game.world import army_routes
            from game.logistics import Logistics
            network = Logistics()
            owners = {pid:p.get("house") for pid,p in network.places.items() if not p.get("is_sea")}
            return [network.places[pid]["name"] for pid in army_routes("p4","Rowan",network.graph,{},owners)]
        self.assertIn("Greyspire", choices())
        _set_relation("Rowan", "Arden", "ally")
        self.assertIn("Greyspire", choices())
        for origin, destination in (("p4", "p5"), ("p5", "p4")):
            self.march(key, destination, origin)
            self.assertIn("→", self.panel("orders"))
            for _ in range(3):
                self.advance()
            if destination == "p5":
                self.assertIn("Watch", self.panel("military", "p5"))
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"], {"house_archer":2})
        self.assertFalse(db.province_details.find_one({"id":"p5"})["foreign_units"])
        self.assertFalse(db.battles.find_one())

    def test_march_cannot_overdraw_or_turn_into_attack(self):
        from game.world import _set_relation
        _set_relation("Rowan", "Arden", "ally")
        db.province_details.update_one({"id":"p4"}, {"units":{"house_archer":2}})
        key = self.form_army(house_archer=2)
        self.march(key, "p5")
        _set_relation("Rowan", "Arden", "war")
        self.post("/province/p4/commands", command_type="march", force_militia=1,
                  force_house_archer=1, to_province_id="p5")
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"], {"house_archer":2})
        self.assertFalse(db.unit_movements.find_one())

    def test_defensive_pacts_disabled_even_for_old_friends(self):
        from game.world import get_house_relation
        from game.diplomacy import change
        self.assertNotIn("Offer alliance",self.panel("diplomacy"))
        self.post("/houses/arden/offer-alliance")
        self.assertEqual(get_house_relation("Rowan","Arden"),"neutral")
        change("Rowan","Arden","ally",0)
        change("Vey","Rowan","war",0,aggressor="Vey")
        self.advance()
        self.assertEqual(get_house_relation("Arden","Vey"),"neutral")
        self.assertNotIn("Honoring the alliance",self.panel("events"))

    def test_rival_construction_training_without_incoming_offer(self):
        for _ in range(3):
            self.advance()
        self.assertNotIn("Accept alliance", self.panel("diplomacy"))
        self.assertFalse(db.house_relations.find_one({"relation":"ally_proposed"}))
        for _ in range(10):
            self.advance()
        rival = db.province_details.find_one({"id":"p5"})
        self.assertIn("Barracks", rival["buildings"])
        # Each recruitment order now trains just one unit.
        self.assertGreaterEqual(sum(rival["units"].values()), 3)
        self.assertNotIn("Training finished in Alderkeep", self.panel("events"))

    def mobilize_vey(self):
        from game.world import get_house_relation
        self.games.new("Frontier", "marches", "arden", "standard")
        page = self.client.get("/map").text
        self.ticket = re.search(r'data-view="([a-f0-9]+)"', page)[1]
        self.headers.update({"X-Campaign": self.games.active, "X-Clock-View": self.ticket})
        for _ in range(5):
            self.advance()
        self.assertIn("Mobilizing against Arden", self.panel("diplomacy"))
        self.assertEqual(get_house_relation("Arden", "Vey"), "neutral")
        self.advance()
        self.assertEqual(get_house_relation("Arden", "Vey"), "war")

    def test_rival_delays_unsupplied_invasion(self):
        self.mobilize_vey()
        db.province_details.update_one({"id":"p6"}, {"units":{"militia":3,"house_archer":5}})
        self.advance()
        self.assertFalse(db.unit_movements.find_one({"owner_house":"Vey","attack":True,"status":"moving"}))
        history = db.strategies.find_one({"_id":"vey"})["history"]
        self.assertTrue(any("insufficient Food" in e["text"] for e in history))

    def test_rival_warning_attack_and_truce(self):
        self.mobilize_vey()
        # Give the invader a field army and enough winter stores for a campaign.
        stock = db.province_details.find_one({"id":"p6"})["stockpiles"]
        stock.update(Food=4500,Wood=1500)
        db.province_details.update_one({"id":"p6"}, {"units":{"militia":3, "house_archer":5},"stockpiles":stock})
        self.advance()
        self.assertIn("Incoming attacks", self.panel("military","p5"))
        self.assertIn("Vey is marching", self.panel("events"))
        self.post("/houses/vey/offer-peace")
        self.advance()
        self.assertIn("refused peace", self.panel("events"))
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p5"})["house"],"Vey")
        self.assertEqual(db.battles.find_one({"province":"p5"})["attacker"], "Vey")

    def test_rival_offers_peace_and_player_accepts(self):
        from game.world import get_house_relation
        self.post("/houses/arden/declare-war")
        db.province_details.update_one({"id":"p4"}, {"units":{"militia":20}})
        for _ in range(14):
            self.advance()
        self.assertIn("Accept peace", self.panel("diplomacy"))
        self.post("/houses/arden/offer-peace")
        self.assertNotIn("Truce until", self.panel("diplomacy"))
        self.assertEqual(get_house_relation("Rowan", "Arden"), "neutral")
        self.post("/houses/arden/declare-war")
        self.assertEqual(get_house_relation("Rowan", "Arden"), "war")

    def test_rival_reinforcements_arrive_before_combat(self):
        self.post("/houses/arden/declare-war")
        db.province_details.update_one({"id":"p1"}, {"units":{"house_archer":2}})
        self.march(self.form_army("p1", house_archer=2), "p2", "p1")
        self.advance()
        self.assertIn("reinforcements to Pinewatch", self.panel("events"))
        self.assertEqual(db.province_details.find_one({"id":"p5"})["units"], {"militia":1})
        self.advance()
        self.advance()
        self.assertEqual(db.battles.find_one()["defending"], {"militia":4})
        self.assertEqual(db.province_details.find_one({"id":"p2"})["house"], "Arden")

    def test_every_resource_in_house_and_local_reserves(self):
        from game.rules import load_schema_defaults
        keys = load_schema_defaults()["resources"]
        for pid, offset in [("p4", 110), ("p1", 220), ("p7", 330), ("p8", 440)]:
            db.province_details.update_one({"id":pid}, {"stockpiles":{key: offset+i for i,key in enumerate(keys)}})
        page = self.panel("province")
        house, local = page.split('<aside id="panel"')
        accounts, sidebar = self.panel("economy").split('<div class="panel-body province-fixed">')
        for i, key in enumerate(keys):
            with self.subTest(resource=key):
                tag = f'data-resource="{key}"'
                self.assertIn(f'<strong>{1100+4*i:,}</strong>', house.split(tag)[1].split('</button>')[0])
                self.assertIn(f'<b>{110+i}</b>', local.split(tag)[1].split('</button>')[0])
                self.assertIn(f'data-account="{key}"', local)
                self.assertNotIn(f'data-account="{key}"', accounts)
                self.assertEqual(sidebar.count(f'data-account="{key}"'), 1)
                self.assertIn('id="i-' + key.replace(' ', '-') + '"', self.map)
        self.assertIn('aria-label="Tools · 0', self.map)

    def test_player_is_excluded_from_all_market_layers(self):
        from game.trade import calculate_trade_routes, current_market, run_trade_tick_sync
        for pid in ("p1", "p2"):
            db.province_details.update_one({"id":pid}, {"stockpiles":{"Food":-1000}})
        self.assertEqual(run_trade_tick_sync()["status"], "complete")
        market = current_market()
        self.assertGreater(market["totals"]["p2"]["Food"], 0)
        player = {"p1","p4","p7","p8"}
        for metric in ("totals","money_costs","money_transfers","prosperity_totals"):
            self.assertFalse(player.intersection(market[metric]))
        # The only possible land connection between the two rivals crosses a player province.
        world = {"provinces":[dict(id="p2",edgeIds=["a"]), dict(id="p4",edgeIds=["a","b"]),
                              dict(id="p5",edgeIds=["b"])]}
        land = [db.province_details.find_one({"id":i}) for i in ("p2","p4","p5")]
        self.assertFalse(calculate_trade_routes(world, land)[0])
        db.province_details.update_one({"id":"p2"}, {"house":"Rowan"})
        self.assertNotIn("p2", current_market()["totals"])
        self.assertIn("p2", current_market()["excluded"])

    def test_saved_market_replaced_and_manual_exports_continue(self):
        from game.trade import current_market
        from game.engine import run_resource_tick, run_prosperity_tick, weekly_flows
        db.trade_routes.insert_one(dict(name="current", totals={"p4":{"Food":-120,"Mounts":-8}},
            routes=[{"from":"p4","to":"p2","resource":"Food","amount":120}],
            money_transfers={"p4":600}, money_costs={"p4":15}, prosperity_totals={"p4":5}))
        self.post("/province/p4/commands", command_type="trade_route", trade_to_id="p7",
                  resource="Food", amount=6)
        self.advance()
        self.assertIn("6 Food per week", self.panel("trade"))
        self.assertFalse(any("p4" in (r["from"],r["to"]) for r in current_market()["routes"]))
        before = db.province_details.find_one({"id":"p4"})
        flows = next(weekly_flows([before]))[2]
        run_resource_tick()
        run_prosperity_tick()
        after = db.province_details.find_one({"id":"p4"})
        for key, manual in (("Food",-6), ("Mounts",-2)):
            self.assertEqual(after["stockpiles"][key] - before["stockpiles"][key],
                             flows["local_net_production"][key] + manual)
        self.assertEqual(after["tax_base"], after["tax_base_remaining"])

    def test_local_weekly_breakdown_matches_stock_update(self):
        from game.economy import ResourceLedger
        from game.engine import weekly_flows, run_resource_tick
        p = db.province_details.find_one({"id":"p4"})
        states = p["buildings_state"]
        states[1]["status"] = "upgrading"
        states.extend([dict(name="Tier 1 Mine", status="construction"),
                       dict(name="Tier 1 Smith", status="finished")])
        stock = dict(p["stockpiles"], Metal=30)
        db.province_details.update_one({"id":"p4"}, dict(stockpiles=stock, buildings_state=states,
            foreign_units=[dict(unit_id="militia", owner_house="Arden", count=1)]))
        db.unit_movements.insert_one(dict(status="moving", unit_id="militia", count=1, current_province_id="p4"))
        for a,b in [("p1","p4"), ("p4","p7")]:
            db.player_trade_routes.insert_one({"from":a, "to":b, "resource":"Food", "amount":6})
        p = db.province_details.find_one({"id":"p4"})
        ledger = ResourceLedger()
        net = next(weekly_flows([p], explain="p4", ledger=ledger, names={"p1":"Northfield","p7":"Barley Bay"}))[3]
        self.assertEqual(net, next(weekly_flows([p]))[3])
        for resource, entries in ledger.districts.items():
            for label, district in entries.items():
                self.assertEqual(district["base"] + sum(n for _,n in district["changes"]),
                                 ledger.rows[resource][label])
        self.assertEqual(ledger.rows["Food"]["Garrison · 3 × Militia"], -45)
        self.assertNotIn("Arden · 1 × Militia",ledger.rows["Food"])
        self.assertNotIn("Army supplies · Arden visitors",ledger.rows["Food"])
        self.assertEqual(ledger.rows["Food"]["Marching armies"], -15)
        self.assertNotIn("Import from Northfield", ledger.rows["Food"])
        self.assertEqual(ledger.rows["Mounts"]["Caravan to Barley Bay"], -2)
        self.assertEqual(ledger.rows["Food"]["Export to Barley Bay"], -6)
        self.assertEqual(ledger.rows["Wood"]["Construction · Tier 1 Mine"], -12)
        self.assertEqual(ledger.rows["Wood"]["Upgrade · Tier 1 Farm"], -28)
        self.assertIn("Tier 1 Smith → Tools",ledger.rows["Metal"])
        run_resource_tick()
        after = db.province_details.find_one({"id":"p4"})["stockpiles"]
        for key in set(ledger.rows) | set(net):
            self.assertAlmostEqual(sum(ledger.rows.get(key,{}).values()), after[key]-stock.get(key,0), msg=key)

    def test_inline_settlement_sections_and_training_cancel(self):
        p=db.province_details.find_one({"id":"p4"})
        db.province_details.update_one({"id":"p4"},{"buildings_state":p["buildings_state"]+[dict(name="Barracks",status="finished")]})
        for panel in ("build","military","trade","economy"):
            result=self.client.get("/api/realm",query_string=dict(panel=panel,province="p4",inline=1),headers=self.headers)
            self.assertEqual(result.status_code,200)
            html=result.text.split('<aside id="panel"')[1]
            self.assertEqual(html.count('class="place settlement-info"'),1)
            self.assertIn('data-panel="'+panel+'" data-inline-town aria-pressed="true"',html)
            self.assertIn('id="town-window"',html)
            summary = panel in ("economy","build")
            self.assertEqual(html.count('class="build-overview"'),int(summary))
            if summary:
                self.assertLess(html.index('class="town-tabs"'),html.index('class="build-overview"'))
            tabs = html.split('<nav class="town-tabs"',1)[1].split('</nav>')[0]
            self.assertEqual(tabs.count('data-province="p4"'),4)
            self.assertEqual(tabs.count('aria-current="page"'),1)
            self.assertIn(f'data-panel="{panel}" data-province="p4" aria-current="page"',tabs)
            self.assertEqual('Workers / month' in html,summary)
            self.assertIn("Shared storage",html.split('</section>\n<div class="panel-body province-fixed">')[-1])
            if panel=="build":
                self.assertIn('class="upgrade-column"',html)
                self.assertIn('class="new-column"',html)
                self.assertIn("Workers / month",html)
                for group in ("Industrial","Mining","Farmland","Military"):
                    self.assertEqual(html.count(f'data-show="{group}"'),1)
                self.assertIn('class="upgrade-preview"',html)
                self.assertIn("Town net / wk",html)
                self.assertIn("Upkeep / wk",html)
            if panel=="military":
                self.assertIn('class="recruit-card"',html)
        url="/province/p4/commands"
        self.post(url,command_type="train_unit",unit_id="militia",count=1)
        self.advance()
        def town():
            return db.province_details.find_one({"id":"p4"})
        job=town()["units_state"][0]
        before=town()["population"]
        data=dict(command_type="cancel_training",slot=0,unit_id="militia",training_id=job["training_id"])
        self.assertFalse(self.post(url,**data).get("retry"))
        self.assertEqual(town()["units_state"],[])
        self.assertTrue(self.post(url,**data)["retry"])
        self.assertEqual(town()["population"],before+100)

    def test_settlement_navigation_and_tooltips(self):
        for panel in ("province","economy"):
            page = self.panel(panel)
            self.assertIn("Previous settlement", page)
            self.assertIn("Next settlement", page)
            if panel == "economy":
                self.assertNotIn("Local reserves",page)
                continue
            self.assertIn("Tier 1 Farm", page)
            self.assertIn("Tier 1 Stable upkeep", page)
            self.assertIn("Residents · 3,600", page)
            self.assertIn("Build Tier 1 Smith to produce Tools using Metal.", page)
            self.assertIn('role="tooltip"',page.split('<aside id="panel"')[1])
            self.assertIn("Garrison · 2 × Militia", self.panel(panel,"p1"))
        bar, rival = self.panel("province","p5").split('<aside id="panel"')
        self.assertIn('id="flow-richness"',rival)
        self.assertNotIn('class="flow-sheet"',rival)
        self.assertIn('aria-label="Food by settlement"',bar)
        self.assertNotIn("Alderkeep",bar)
        page = self.panel("province")
        self.assertNotIn('data-producer=',page)
        self.assertIn('aria-label="Population relative to housing"',page)
        self.assertIn('aria-label="Share of jobs staffed"',page)
        food = page.split('<details data-account="Food">',1)[1].split('</details>',1)[0]
        self.assertNotIn('flow-sheet',food)
        self.assertIn('Auto-send excess Food',food)
        self.assertIn('data-building="Tier 1 Smith"',self.panel("build"))
        self.assertIn("30 Stone → 18 Slabs", self.panel("build"))

    def test_house_resource_contributions(self):
        from game.engine import weekly_flows
        from game.rules import load_schema_defaults
        for start, end, amount in [("p4","p1",12), ("p1","p5",9)]:
            db.player_trade_routes.insert_one({"from":start, "to":end, "resource":"Food", "amount":amount})
        page = self.panel("realm")
        from game.engine import run_season_tick
        run_season_tick()
        estates = list(db.province_details.find({"house":"Rowan"}))
        flows = list(weekly_flows(estates))
        for key in load_schema_defaults()["resources"]:
            with self.subTest(resource=key):
                table = page.split(f'aria-label="{key} by settlement">')[1].split("</table>")[0]
                rows = {}
                for name, cells in re.findall(r'<th scope="row">(.*?)</th>(.*?)</tr>', table, re.S):
                    rows[name] = [int(v.replace(",", "")) for v in re.findall(r'<td[^>]*>(.*?)</td>', cells)]
                self.assertEqual(set(rows), {p["name"] for p in estates} | {"House total"})
                total = rows.pop("House total")
                self.assertEqual(total, [sum(col) for col in zip(*rows.values())])
                for p, _, flow, net in flows:
                    produced = flow["production"].get(key,0)
                    used = flow["consumption"].get(key,0)
                    trade = {"Food":{"p4":-12, "p1":-9}, "Mounts":{"p4":-4,"p1":-3}}.get(key,{}).get(p["id"],0)
                    self.assertEqual(rows[p["name"]], [p["stockpiles"].get(key,0), produced, used,
                                                        trade, net.get(key,0)])
                self.assertEqual(total[3], {"Food":-21, "Mounts":-7}.get(key,0))

    def test_gold_statement_and_checkpoint(self):
        from game.treasury import statement
        def report():
            return statement([db.houses.find_one({"id":"rowan"})], [], db.campaign.find_one({"_id":"info"}))
        self.assertIn('aria-describedby="flow-house-gold"', self.map)
        self.assertEqual(report()["paid"], 0)
        self.post("/api/crown/arden/grant")
        self.post("/api/crown/arden/grant")  # cooldown
        self.assertEqual(report()["spent"], 75)
        db.campaign.update_one({}, {"turn":364})
        self.assertEqual(report()["spent"], 75)
        self.advance()
        self.post("/api/dynasty/rowan/marry", member="3", ruler="1", match="Flint")
        self.post("/api/intrigue/rowan/gift", member="5", ruler="1")
        rows = report()
        house = db.houses.find_one({"id":"rowan"})
        self.assertEqual(rows["paid"], house["last_income"])
        self.assertEqual(rows["spent"], 175 + 1)  # Gift, wedding and one payroll.
        self.assertEqual(rows["net"], house["treasury"] - 425)
        self.assertEqual(len(rows["previous"]), 1)
        self.assertEqual(rows["previous"][0]["amount"], -75)
        page = self.panel("realm")
        for text in ("Gift ·", "Wedding ·", "Patronage to House Arden", "Week 1 · 1001"):
            self.assertIn(text, page)
        self.games.save("quick")
        self.post("/api/crown/vey/grant")
        self.assertEqual(report()["spent"], 250 + 1)
        self.games.restore(self.games.active, "quick")
        self.assertEqual(report(), rows)

    def test_gold_receipts_survive_conquest(self):
        db.campaign.update_one({}, {"turn":364})
        self.advance()
        paid = db.houses.find_one({"id":"rowan"})["last_income"]
        db.province_details.update_one({"id":"p1"}, {"house":"Vey"})
        db.province_details.update_one({"id":"p5"}, {"house":"Rowan"})
        table = self.panel("realm").split('aria-label="Settlement taxes">')[1].split('</table>')[0]
        self.assertIn(f"<td>{paid:,}</td>", table)
        self.assertIn("Northfield</th>\n<td>Former holding", table)
        self.assertIn("Alderkeep</th>\n<td>25%</td>\n<td>—</td>", table)
        self.assertNotIn("Pinewatch", table)

    def test_map_stances_follow_relations_and_unit_owners(self):
        import json
        from game.diplomacy import change

        def chart():
            raw = self.panel("realm").split('<script id="chart-data" type="application/json">')[1].split('</script>')[0]
            return {p["id"]: p for p in json.loads(raw)}

        data = chart()
        self.assertEqual(data["p4"]["force_side"], "own")
        self.assertEqual(data["p5"]["force_side"], "neutral")
        self.assertEqual(data["p2"]["force_side"], "neutral")
        change("Rowan", "Arden", "ally", 0)
        change("Rowan", "Vey", "war", 0, aggressor="Vey", reason="land")
        db.province_details.update_one({"id":"p2"}, {"foreign_units":[dict(unit_id="militia", owner_house="Rowan", count=2, owner_id="local-player")]})
        data = chart()
        self.assertEqual(data["p5"]["force_side"], "ally")
        self.assertEqual(data["p6"]["force_side"], "enemy")
        self.assertEqual(data["p2"]["force_side"], "own")
        self.assertEqual(data["p2"]["present"], 4)
        self.assertEqual(data["p5"]["politics"]["style"], "Defensive")
        self.assertIn("Rowan", data["p5"]["politics"]["allies"])
        self.assertIn("Rowan", data["p6"]["politics"]["wars"])
        self.assertEqual(data["p5"]["housing"], 5000)

    def test_notification_topics(self):
        from game.diplomacy import change
        change("Rowan","Arden","war",7,aggressor="Arden")
        self.post("/houses/arden/offer-peace")
        self.post("/province/p4/commands", command_type="build_start", building_name="Barracks")
        # Training only advances in a completed barracks. Use a separate town
        # from the construction order so both notifications are exercised.
        seat = next(p for p in db.province_details.find({"house":"Rowan"}) if p["id"]!="p4")
        db.province_details.update_one({"id":seat["id"]}, {
            "buildings_state":seat["buildings_state"]+[dict(name="Barracks",status="finished")],
            "units_state":[{"unit_id":"militia","count":100,"remaining_ticks":1}]})
        day = self.advance()
        self.assertEqual(len(day["categories"]), len(day["notices"]))
        self.assertIn("military", day["categories"])
        self.assertIn("diplomacy", day["categories"])
        feed = self.panel("events")
        for topic in ("construction", "military", "diplomacy"):
            self.assertIn(f'data-topic="{topic}"', feed)
        self.assertIn("Military · Alert", feed)

    def test_starting_militia_and_roster(self):
        seats = {h["capital_province_id"] for h in db.houses.find()}
        for p in db.province_details.find():
            self.assertEqual(p["units"]["militia"], 3 if p["id"] in seats else 2)
        key = self.form_army(militia=2)
        self.post("/province/p4/commands", command_type="organize", army_name="Second", force_militia=2)
        self.assertEqual(len(db.province_details.find_one({"id":"p4"})["formations"]), 1)
        self.post("/province/p4/commands", command_type="organize", army_id=key, army_name="Guard", force_militia=3)
        self.assertIn("Guard", self.panel("military"))
        self.post("/province/p4/commands", command_type="organize", army_id=key, release=1)
        place = db.province_details.find_one({"id":"p4"})
        self.assertFalse(place["formations"])
        self.assertEqual(place["units"]["militia"], 3)

    def test_militia_cannot_cross_foreign_land(self):
        from game.world import army_routes, _set_relation
        _set_relation("Rowan", "Arden", "ally")
        graph = {"a":["b"], "b":["c"], "c":[]}
        owners = dict(a="Rowan", b="Arden", c="Rowan")
        self.assertNotIn("c", army_routes("a", "Rowan", graph, {}, owners, militia=True))
        db.province_details.update_one({"id":"p4"}, {"units":{"militia":1,"house_archer":1}})
        key = self.form_army(militia=1, house_archer=1)
        self.assertIn("Militia", self.march(key, "p5")["messages"][0])
        self.assertFalse(db.house_commands.find_one())
        self.march(key, "p1")
        self.advance()
        db.province_details.update_one({"id":"p1"}, {"house":"Arden"})
        self.advance()
        self.advance()
        self.assertFalse(db.unit_movements.find_one({"status":"moving"}))
        self.assertEqual(db.province_details.find_one({"id":"p4"})["formations"][0]["id"], key)

    def test_read_one_report_and_navigate(self):
        from game.bulletin import publish
        key = publish([("alert", "Training finished", "p4")], category="military")[0]
        other = publish([("news", "Offer", None)], category="diplomacy")[0]
        for _ in range(2):
            target = self.post("/api/notifications/read", notice=key)
            self.assertEqual((target["panel"],target["province"]), ("military","p4"))
            self.assertEqual(bulletin()["unread"], 1)
        self.assertEqual(self.post("/api/notifications/read", notice=other)["panel"], "diplomacy")
        self.assertEqual(bulletin()["unread"], 0)

    def test_town_grows_after_housing_upgrade(self):
        import json
        def tier():
            raw = self.panel("realm").split('<script id="chart-data" type="application/json">')[1].split('</script>')[0]
            return next(p["housing_tier"] for p in json.loads(raw) if p["id"] == "p4")

        states = db.province_details.find_one({"id":"p4"})["buildings_state"]
        housing = next(b for b in states if b["name"] == "Tier 1 Housing")
        housing.update(status="upgrading", remaining_ticks=1)
        db.province_details.update_one({"id":"p4"}, {"buildings_state":states})
        self.assertEqual(tier(), 1)
        self.advance()
        self.assertEqual(tier(), 2)

    def test_army_banner_follows_orders_and_arrival(self):
        key = self.form_army(militia=2)
        self.post("/province/p4/commands", command_type="organize", army_name="Reserve", force_militia=1)

        def inspect():
            response = self.client.get("/api/realm", query_string=dict(panel="army", army=key),
                                       headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn(f'class="army-flag" data-army="{key}"', response.text)
            return response.text.split('<aside id="panel"')[1].split('</aside>')[0]

        self.assertIn("Other armies here", inspect())
        self.assertIn("Militia<b>× 2", inspect())
        self.march(key, "p1")
        self.assertIn("Order queued · Northfield", inspect())
        self.advance()
        self.assertIn("Marching to Northfield", inspect())
        self.assertNotIn('id="map-march"', inspect())
        self.advance()
        self.advance()
        self.assertIn("House Rowan · Northfield", inspect())
        self.assertIn('id="map-march"', inspect())

    def test_foreign_banner_inspection_only(self):
        db.province_details.update_one({"id":"p5"}, {"formations":[dict(
            id="foreign", owner_house="Arden", name="Alder Guard", force={"militia":2})]})
        page = self.client.get("/api/realm?panel=army&army=foreign", headers=self.headers).text
        self.assertIn("Only House Arden", page)
        self.assertNotIn('id="map-march"', page)
        self.assertEqual(self.client.post("/province/p5/commands", data=dict(
            command_type="march", army_id="foreign", to_province_id="p2"), headers=self.headers).status_code, 403)

    def test_trade_panel_uses_selected_settlement_flows(self):
        self.post("/province/p4/commands", command_type="trade_route", trade_to_id="p7", resource="Wood", amount=5)
        self.advance()
        self.advance()  # First departure. The incoming load is now due next week.
        for pid, label in [("p4", "Export to Barley Bay"), ("p7", "Import from Redhaven")]:
            trade = self.panel("trade", pid).split('<aside id="panel"')[1].split("</aside>")[0]
            self.assertIn(label, trade)
            self.assertIn('id="export-balance"', trade)
            self.assertIn('data-resource="Tools"', trade)
            self.assertIn('data-resource="Metal"', trade)
            self.assertIn('data-net=', trade)

    def shipment(self, kind, amount, target="p8", resource="Tools", **extra):
        return self.post("/province/p4/commands", command_type=kind, amount=amount,
                         trade_to_id=target, resource=resource, **extra)

    def test_caravan_spends_once_and_survives_checkpoint(self):
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Tools":9, "Mounts":3}})
        self.shipment("trade_send", 7)
        def tools():
            return db.province_details.find_one({"id":"p8"})["stockpiles"].get("Tools", 0)
        self.assertEqual(db.province_details.find_one({"id":"p4"})["stockpiles"], {"Tools":2,"Mounts":0})
        self.assertTrue(self.shipment("trade_send", 1)["retry"])
        self.assertEqual(tools(), 0)
        self.assertIn("7 Tools", self.panel("trade"))
        self.advance()
        self.assertEqual(tools(), 0)
        self.assertEqual(db.caravans.find_one({"origin":"p4"})["step"], 1)
        self.games.save("quick")
        self.advance()
        self.assertEqual(tools(), 7)
        self.games.restore(self.games.active, "quick")
        self.assertEqual(tools(), 0)
        self.advance()
        self.advance()
        self.assertEqual(tools(), 7)
        self.assertFalse(db.caravans.find_one({"origin":"p4"}))

    def test_mount_cargo_and_validation(self):
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Mounts":6}})
        for qty in (0, -2, 7):
            self.assertTrue(self.shipment("trade_send", qty, resource="Mounts")["retry"])
        self.assertTrue(self.shipment("trade_send", 1, "p4", "Mounts")["retry"])
        self.assertFalse(db.caravans.find_one())
        self.shipment("trade_send", 6, resource="Mounts")
        self.assertEqual(db.province_details.find_one({"id":"p4"})["stockpiles"]["Mounts"], 0)
        self.assertEqual(db.caravans.find_one()["amount"], 6)
        self.assertEqual(db.caravans.find_one()["mounts"], 0)

    def test_mount_charges_round_once_per_shipment(self):
        from game.caravans import mount_cost
        for amount, expected in [(1,1), (2,1), (3,1), (4,2), (6,2), (7,3)]:
            self.assertEqual(mount_cost(amount, "Wood"), expected)
            self.assertEqual(mount_cost(amount, "Mounts"), 0)
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Mounts":5}})
        self.shipment("trade_save", 5, resource="Mounts")
        self.advance()
        trip = db.caravans.find_one({"origin":"p4"})
        self.assertEqual((trip["amount"], trip["mounts"]), (5, 0))

    def test_edit_cancel_and_competing_routes(self):
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Tools":8,"Mounts":4}})
        self.shipment("trade_save", 7)
        key = db.player_trade_routes.find_one()["_id"]
        self.shipment("trade_save", 6, "p1")
        self.advance()
        self.assertEqual(len(list(db.caravans.find({"origin":"p4"}))), 1)
        self.assertTrue(db.player_trade_routes.find_one({"to":"p1"})["blocked"])
        self.shipment("trade_save", 2, "p7", "Wood", route_id=key)
        self.assertEqual(db.player_trade_routes.find_one({"_id":key})["resource"], "Wood")
        self.assertEqual(db.caravans.find_one({"origin":"p4"})["destination"], "p8")
        rejected = self.post("/province/p1/commands", command_type="trade_stop", route_id=key)
        self.assertTrue(rejected["retry"])
        self.post("/province/p4/commands", command_type="trade_stop", route_id=key)
        self.assertFalse(db.player_trade_routes.find_one({"_id":key}))
        self.advance()
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p8"})["stockpiles"]["Tools"], 7)

    def test_full_army_bill_follows_one_supply_town(self):
        from game.logistics import Logistics
        db.province_details.update_many({"house":"Rowan"},{"stockpiles":{"Food":300,"Wood":30,"Metal":0}})
        db.province_details.update_one({"id":"p1"},{"stockpiles":{"Food":300,"Wood":30,"Metal":30}})
        db.province_details.update_one({"id":"p4"},{"units":{"house_archer":1,"house_footman":1}})
        key = self.form_army(house_archer=1, house_footman=1)
        logistics = Logistics().plan(({},{}))
        self.assertEqual(logistics.armies[key]["path"][-1],"p1")
        self.assertEqual(dict(logistics.charges["p1"][0][1]),{"Food":150,"Wood":5,"Metal":5})
        self.assertFalse(logistics.charges["p4"])
        self.post(f"/api/armies/{key}/supply",depot="p4",reserve=0,stance="guard")
        logistics = Logistics().plan(({},{}))
        self.assertEqual(dict(logistics.charges["p4"][0][1]),{"Food":50,"Wood":5,"Metal":5})
        self.assertFalse(logistics.charges["p1"])

    def test_supply_line_reserves_cut_and_release(self):
        from game.engine import run_resource_tick
        key = self.form_army(militia=2)
        path = f"/api/armies/{key}/supply"
        self.assertTrue(self.post(path, depot="p5", reserve=2, stance="guard")["retry"])
        self.post(path, depot="p1", reserve=2, stance="guard")
        self.assertIn("Army supplies · Watch", self.panel("province", "p1"))
        self.assertNotIn("Army supplies · Watch", self.panel("province", "p4"))
        run_resource_tick()
        self.assertEqual(db.army_supply.find_one()["food"], 60)
        self.games.save("quick")
        db.province_details.update_one({"id":"p1"}, {"house":"Arden"})
        self.post(path, depot="p1", reserve=2, stance="raid")
        self.assertEqual(db.army_supply.find_one()["stance"], "raid")
        for left, missed in [(30,0), (0,0), (0,1)]:
            run_resource_tick()
            row = db.army_supply.find_one()
            self.assertFalse(row["linked"])
            self.assertEqual((row["food"],row["missed"]), (left,missed))
        self.games.restore(self.games.active,"quick")
        self.assertEqual(db.army_supply.find_one()["food"],60)
        from game.formations import organize
        home = db.province_details.find_one({"id":"p4"})
        organize(home, "Rowan", dict(army_id=key, release=True), {})
        self.assertEqual(db.province_details.find_one({"id":"p4"})["stockpiles"]["Food"],
                         home["stockpiles"]["Food"] + 60)
        self.assertIsNone(db.army_supply.find_one())

    def test_attrition_and_recovery(self):
        from game.engine import run_resource_tick
        key = self.form_army(militia=2)
        self.post(f"/api/armies/{key}/supply", depot="p4", reserve=0, stance="guard")
        db.province_details.update_one({"id":"p4"}, dict(stockpiles={"Food":0}, buildings=[], buildings_state=[]))
        for count in [2,1]:
            run_resource_tick()
            town = db.province_details.find_one({"id":"p4"})
            self.assertEqual(town["formations"][0]["force"]["militia"], count)
            self.assertEqual(town["units"]["militia"], count+1)
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Food":100}})
        run_resource_tick()
        self.assertEqual(db.army_supply.find_one()["missed"], 0)

    def test_caravan_raid_only_on_targeted_crossing(self):
        from game.engine import run_resource_tick
        from game.world import _set_relation
        _set_relation("Rowan","Arden","war")
        db.province_details.update_one({"id":"p4"}, {"units":{"house_footman":2}})
        key = self.form_army(house_footman=2)
        self.post(f"/api/armies/{key}/supply", raid_target="p5")
        for _ in range(2):
            db.caravans.insert_one(dict(origin="p5",destination="p2",sender="Arden",receiver="Arden",
                resource="Tools",amount=5,mounts=2,step=0,path=["p5","p2"],automatic=True))
        self.assertIn('data-raid="p5"',self.panel("military"))
        self.assertIsNone(db.raids.find_one())
        run_resource_tick()
        self.assertEqual(len(list(db.raids.find())),1)
        # p5 -> p2 never crosses the raided p4/p5 border.
        self.assertEqual(db.province_details.find_one({"id":"p2"})["stockpiles"]["Tools"],10)
        self.assertEqual(db.province_details.find_one({"id":"p4"})["stockpiles"]["Tools"],0)
        self.assertIn(db.raids.find_one()["message"],self.panel("trade"))
        from game.logistics import Logistics
        db.province_details.update_one({"id":"p5"},{"units":{}})
        network=Logistics()
        self.assertTrue(network.intercept(dict(path=["p5","p4"],step=0,sender="Arden"),set()))
        self.assertFalse(network.intercept(dict(path=["p5","p2"],step=0,sender="Arden"),set()))

    def test_guard_prevents_enemy_interception(self):
        from game.engine import run_resource_tick
        from game.world import _set_relation
        _set_relation("Rowan","Arden","war")
        db.province_details.update_one({"id":"p5"}, {"units":{"house_footman":1}})
        db.province_details.update_one({"id":"p4"}, {"units":{"house_footman":2},
            "stockpiles":{"Tools":12,"Mounts":4,"Food":400}})
        key = self.form_army(house_footman=2)
        for stance in ["guard","raid"]:
            self.post(f"/api/armies/{key}/supply", stance=stance, depot="", reserve=1)
            self.shipment("trade_send", 6, "p1")
            self.panel("trade")
            run_resource_tick()
            self.assertEqual(bool(db.raids.find_one()),stance=="raid")
            self.assertEqual(db.province_details.find_one({"id":"p1"})["stockpiles"]["Tools"],6)

    def test_meals_take_priority_over_spare_rations(self):
        from game.engine import run_resource_tick
        for pid in ["p4", "p1"]:
            key = self.form_army(pid, militia=1)
            self.post(f"/api/armies/{key}/supply", depot="p4", reserve=4, stance="guard")
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Food":30}})
        run_resource_tick()
        self.assertEqual([(r["missed"],r["food"]) for r in db.army_supply.find()], [(0,0),(0,0)])

    def test_starving_march_only_delivers_survivors(self):
        from game.engine import run_resource_tick
        from game.military import run_unit_movement_tick
        key = self.form_army(militia=2)
        self.post(f"/api/armies/{key}/supply", depot="p4", reserve=0, stance="guard")
        self.march(key, "p1")
        self.advance()
        db.province_details.update_one({"id":"p4"}, dict(stockpiles={"Food":0}, buildings=[], buildings_state=[]))
        run_resource_tick()
        run_resource_tick()
        self.assertEqual(db.unit_movements.find_one({"army_id":key})["count"],1)
        run_unit_movement_tick()
        run_unit_movement_tick()
        town = db.province_details.find_one({"id":"p1"})
        self.assertEqual(town["units"]["militia"],3)
        self.assertEqual(town["formations"][0]["force"],{"militia":1})

    def start_siege(self):
        db.province_details.update_one({"id":"p4"}, {"units":{"house_footman":10}})
        db.province_details.update_one({"id":"p5"}, {"walls":1})
        self.post("/houses/arden/declare-war")
        key = self.form_army(house_footman=10)
        self.march(key, "p5")
        for _ in range(3):
            self.advance()
        self.assertIsNone(db.battles.find_one())
        self.assertEqual(db.province_details.find_one({"id":"p5"})["siege"]["army"],key)
        return key

    def test_fortification_cost_progress_and_access(self):
        path = "/api/fortress/p4"
        self.assertEqual(self.client.post("/api/fortress/p5",data={"action":"build"},headers=self.headers).status_code,403)
        from game.siege import WALLS
        self.assertEqual([w[3] for w in WALLS[1:]], [7,52,260])
        stock = db.province_details.find_one({"id":"p4"})["stockpiles"]
        db.province_details.update_one({"id":"p4"},{"stockpiles":dict(stock,Wood=900,Stone=900)})
        before = db.province_details.find_one({"id":"p4"})["stockpiles"]
        self.post(path, action="build")
        self.assertTrue(self.post(path, action="build")["retry"])
        after = db.province_details.find_one({"id":"p4"})["stockpiles"]
        self.assertEqual((before["Wood"]-after["Wood"],before["Stone"]-after["Stone"]),(400,200))
        for _ in range(6):
            self.advance()
        self.assertIn("1w until completion",self.panel("build"))
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["walls"],1)
        self.assertIn("Palisade",self.panel("build"))
        self.assertNotIn("Palisade",self.panel("province"))

    def test_siege_assault_and_occupation(self):
        key = self.start_siege()
        self.assertIn("Assault next week",self.panel("province","p5"))
        self.assertIn("Besieging Alderkeep",self.panel("military"))
        self.assertIn("Alderkeep · Siege",self.panel("diplomacy"))
        self.assertIn("Besieging Alderkeep",self.client.get("/api/realm",query_string=dict(panel="army",army=key),headers=self.headers).text)
        self.advance()
        self.assertRegex(self.panel("province","p5"),r"Palisade <em>\+25(?:\.0+)?% defense")
        self.post("/api/fortress/p5",action="assault")
        self.advance()
        self.assertTrue(db.battles.find_one()["won"])
        self.assertIn("Occupied by Rowan",self.panel("province","p5"))
        front=self.panel("diplomacy").split('class="front-reports">')[1]
        self.assertIn("Controlled by House Rowan",front)
        self.assertIn("deployed",front)
        for _ in range(4):
            self.advance()
        place = db.province_details.find_one({"id":"p5"})
        self.assertEqual(place["house"],"Rowan")
        self.assertEqual(place["occupation"]["weeks"],4)
        self.assertIn("Conquer",self.panel("province","p5"))
        self.post("/api/envoys",kind="conquer",town="p5")
        self.assertIsNone(db.province_details.find_one({"id":"p5"})["occupation"])

    def test_siege_starvation_and_peace(self):
        from game.diplomacy import peace
        self.start_siege()
        db.province_details.update_one({"id":"p5"}, {"stockpiles":{"Food":0}})
        self.advance()
        self.assertIn("Surrender next week",self.panel("province","p5"))
        self.advance()
        self.assertTrue(db.battles.find_one()["surrender"])
        self.assertEqual(db.battles.find_one()["lost_a"],0)
        peace("Rowan","Arden",db.campaign.find_one()["turn"])
        self.advance()
        place = db.province_details.find_one({"id":"p5"})
        self.assertEqual(place["house"],"Arden")
        self.assertIsNone(place["occupation"])

    def test_weekly_siege_loot_and_supply_cut(self):
        from game.engine import weekly_flows, run_resource_tick
        from game.logistics import Logistics
        from game.caravans import freight_plan
        from game.trade import current_market
        key = self.start_siege()
        db.province_details.update_one({"id":"p5"},{"stockpiles":{"Food":800,"Wood":800,"Stone":800,"Mounts":30}})
        logistics = Logistics()
        freight = freight_plan(current_market(),logistics=logistics)
        logistics.plan(freight)
        depot = logistics.armies[key]["path"][-1]
        rows = {p["id"]:(flows,net) for p,_,flows,net in
                weekly_flows(logistics.places.values(),logistics=logistics,freight=freight)}
        loot = rows["p5"][0]["seized"]
        self.assertGreater(loot["Wood"],0)
        self.assertGreater(loot["Food"],0)
        self.assertEqual(rows["p5"][0]["production"]["Food"],0)
        self.assertIn("Weekly loot",self.panel("province","p5"))
        self.assertIn("Siege loot",self.panel("province",depot))
        for pid in ("p5",depot):
            flows,net = rows[pid]
            for good,amount in loot.items():
                self.assertEqual(net[good]-flows["local_net_production"].get(good,0),
                    (amount if pid==depot else 0)+freight[0].get(pid,{}).get(good,0))
        run_resource_tick()
        after = db.province_details.find_one({"id":depot})["stockpiles"]
        for good in loot:
            self.assertEqual(after[good],logistics.places[depot]["stockpiles"].get(good,0)+rows[depot][1][good])
        db.army_supply.update_one({"_id":key},{"depot":"p5"},upsert=True)
        self.assertNotIn("Siege loot",self.panel("province",depot))
        self.assertIn("No loot delivered",self.panel("province","p5"))
        self.post(f"/api/armies/{key}/halt")
        self.assertNotIn("Weekly loot",self.panel("province","p5"))

    def test_peace_ends_loot_before_the_next_resource_step(self):
        from game.diplomacy import peace
        self.start_siege()
        peace("Rowan","Arden",db.campaign.find_one()["turn"])
        self.assertFalse(db.province_details.find_one({"id":"p5"}).get("siege"))
        self.assertNotIn("Siege loot",self.panel("province","p4"))

    def test_joint_siege_location_and_victory(self):
        from game.military import run_unit_movement_tick
        from game.logistics import Logistics
        first = self.start_siege()
        column = db.unit_movements.find_one({"army_id":first})
        self.assertEqual(column["current_province_id"],"p5")
        self.assertEqual(column["route_step"],len(column["route"])-1)
        self.assertEqual(Logistics().armies[first]["pid"],"p5")
        db.province_details.update_one({"id":"p4"},{"units":{"house_footman":4}})
        second = self.form_army(house_footman=4)
        self.march(second,"p5")
        for _ in range(3):
            self.advance()
        town = db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["siege"]["weeks"],3)
        self.assertEqual(set(town["siege"]["members"]),{first,second})
        self.assertIn("14 attackers",self.panel("province","p5"))
        self.post("/api/fortress/p5",action="assault")
        self.assertEqual(run_unit_movement_tick()["fights"],1)
        battle = db.battles.find_one()
        self.assertEqual(battle["attacking"],{"house_footman":14})
        town = db.province_details.find_one({"id":"p5"})
        self.assertEqual(set(a["id"] for a in town["formations"]),{first,second})
        self.assertEqual(town["units"]["house_footman"],14-battle["lost_a"])

    def test_joint_siege_keeps_neutral_troops_separate(self):
        from game.world import _set_relation
        from game.military import run_unit_movement_tick
        self.start_siege()
        _set_relation("Vey","Arden","war")
        db.unit_movements.insert_one(dict(army_id="guest",army_name="West",owner_house="Vey",owner_id="rival",
            unit_id="house_footman",count=5,status="moving",attack=True,target_house="Arden",
            current_province_id="p6",destination_province_id="p5",route=["p6","p5"],route_step=0,movement_banked=1))
        self.post("/api/fortress/p5",action="assault")
        run_unit_movement_tick()
        result = db.battles.find_one()
        self.assertEqual(result["attackers"],["Rowan","Vey"])
        self.assertTrue(result["won"])
        self.assertEqual(sum(result["attacker_losses"].values()),result["lost_a"])
        town = db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["units"]["house_footman"],10-result["attacker_losses"]["Rowan"])
        survivors = db.province_details.find_one({"id":"p6"})["formations"]
        self.assertEqual(survivors[0]["force"]["house_footman"],5-result["attacker_losses"]["Vey"])

    def test_neutral_besieger_and_leader_withdrawal(self):
        from game.world import _set_relation
        from game.military import run_unit_movement_tick
        from game.siege import can_join
        first = self.start_siege()
        _set_relation("Vey","Arden","war")
        town = db.province_details.find_one({"id":"p5"})
        self.assertTrue(can_join("Vey",town))
        _set_relation("Vey","Rowan","war")
        self.assertFalse(can_join("Vey",town))
        _set_relation("Vey","Rowan","neutral")
        db.unit_movements.insert_one(dict(army_id="relief",owner_house="Vey",owner_id="rival",
            unit_id="house_footman",count=5,status="moving",attack=True,target_house="Arden",
            current_province_id="p4",destination_province_id="p5",route=["p4","p5"],route_step=0,movement_banked=1))
        run_unit_movement_tick()
        self.assertIn("15 attackers",self.panel("province","p5"))
        self.post("/api/fortress/p5",action="assault")
        self.post(f"/api/armies/{first}/halt")
        siege = db.province_details.find_one({"id":"p5"})["siege"]
        self.assertEqual((siege["army"],siege["attacker"],siege["weeks"]),("relief","Vey",1))
        self.assertFalse(siege["assault"])
        self.assertEqual(db.province_details.find_one({"id":"p4"})["units"]["house_footman"],10)

    def test_siege_withdrawal(self):
        key = self.start_siege()
        self.post(f"/api/armies/{key}/halt")
        self.assertIsNone(db.province_details.find_one({"id":"p5"})["siege"])
        self.assertEqual(db.province_details.find_one({"id":"p4"})["formations"][0]["id"],key)

    def test_defensive_sortie_blockade_and_save(self):
        from game.world import _set_relation
        from game.military import run_unit_movement_tick
        from game.engine import run_resource_tick
        _set_relation("Arden","Rowan","war")
        db.province_details.update_one({"id":"p4"}, {"walls":2,"units":{"house_footman":8},
            "stockpiles":{"Food":900,"Tools":6,"Mounts":2}})
        self.shipment("trade_send", 6, "p1")
        db.unit_movements.insert_one(dict(army_id="invader",unit_id="house_footman",count=2,
            owner_house="Arden",owner_id="rival",current_province_id="p5",destination_province_id="p4",
            route=["p5","p4"],route_step=0,movement_banked=1,status="moving",attack=True,target_house="Rowan"))
        run_unit_movement_tick()
        self.assertIn("Send garrison out",self.panel("province"))
        self.assertIn("Waiting for siege", self.panel("trade"))
        self.assertIn("fields cut off", self.panel("province"))
        self.assertEqual(self.client.post("/api/fortress/p4",data={"action":"assault"},headers=self.headers).status_code,403)
        self.post("/api/fortress/p4",action="sortie")
        self.games.save("quick")
        run_resource_tick()
        self.assertIsNotNone(db.caravans.find_one({"origin":"p4"}))
        run_unit_movement_tick()
        self.assertTrue(db.battles.find_one()["sortie"])
        self.assertFalse(db.battles.find_one()["won"])
        self.assertIsNone(db.province_details.find_one({"id":"p4"})["siege"])
        run_resource_tick()
        self.assertIsNone(db.caravans.find_one({"origin":"p4"}))
        self.games.restore(self.games.active,"quick")
        self.assertTrue(db.province_details.find_one({"id":"p4"})["siege"]["sortie"])

    def test_retake_occupied_land(self):
        db.province_details.update_one({"id":"p4"}, {"units":{"house_footman":8}})
        db.province_details.update_one({"id":"p5"}, {"occupation":{"original":"Rowan","weeks":0}})
        self.post("/houses/arden/declare-war")
        key = self.form_army(house_footman=8)
        self.march(key,"p5")
        for _ in range(3):
            self.advance()
        town = db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["house"],"Rowan")
        self.assertIsNone(town["occupation"])
        self.assertIn("liberated Alderkeep",self.panel("events"))

    def test_last_stronghold_stays_contested(self):
        from game.world import get_house_relation
        db.province_details.update_one({"id":"p2"}, {"house":"Vey"})
        db.province_details.update_one({"id":"p4"}, {"units":{"house_footman":8}})
        self.post("/houses/arden/declare-war")
        key = self.form_army(house_footman=8)
        self.march(key,"p5")
        for _ in range(3):
            self.advance()
        self.assertEqual(get_house_relation("Rowan","Arden"),"war")
        self.assertTrue(self.post("/province/p5/commands",command_type="train_unit",unit_id="house_footman",count=1)["retry"])
        for _ in range(4):
            self.advance()
        town = db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["house"],"Rowan")
        self.assertEqual(town["occupation"]["weeks"],4)
        self.post("/api/envoys",kind="conquer",town="p5")
        self.assertIsNone(db.province_details.find_one({"id":"p5"})["occupation"])

    def test_detached_visitors_need_permission_for_host_upkeep(self):
        from game.world import _set_relation
        from game.logistics import Logistics
        _set_relation("Rowan","Arden","ally")
        db.province_details.update_many({"house":"Arden"},{"stockpiles":{"Food":0,"Metal":0}})
        db.province_details.update_one({"id":"p4"},dict(
            stockpiles=dict(Food=500,Metal=50),
            foreign_units=[dict(owner_house="Arden",unit_id="house_footman",count=1)]))
        path = "/api/allies/arden/supplies/p4"
        self.assertIn(path,self.panel("military"))
        key = "visitors:p4:Arden"
        def check():
            return Logistics().plan(({},{}))
        self.assertFalse(check().charges["p4"])
        self.post(path,allow=1)
        self.assertEqual(check().charges["p4"][0][1],dict(Food=25,Metal=5))
        db.province_details.update_many({"house":"Arden"},{"stockpiles":{"Food":100,"Metal":25}})
        supply = check()
        self.assertFalse(supply.charges["p4"])
        self.assertEqual(supply.places[supply.armies[key]["path"][-1]]["house"],"Arden")
        self.post(path,allow=0)
        db.province_details.update_many({"house":"Arden"},{"stockpiles":{"Food":0,"Metal":0}})
        db.army_supply.update_one({"_id":key},{"food":50},upsert=True)
        self.assertEqual(check().armies[key]["remaining"],25)
        self.assertFalse(check().charges["p4"])

    def test_withdraw_visiting_allies(self):
        from game.world import _set_relation, get_house_relation
        from game.military import run_unit_movement_tick
        _set_relation("Rowan","Arden","ally")
        guest = dict(owner_house="Arden",owner_id=None,unit_id="house_footman",count=3)
        formation = dict(id="guards",name="Visitors",owner_house="Arden",force={"house_footman":2})
        db.province_details.update_one({"id":"p4"},dict(foreign_units=[guest],formations=[formation]))
        db.province_details.update_one({"id":"p1"},dict(foreign_units=[guest]))
        self.assertIn("Ask Arden to withdraw", self.panel("province"))
        self.assertIn("Request withdrawal", self.panel("military"))
        self.post("/api/allies/arden/withdraw",town="p4")
        self.assertFalse(db.province_details.find_one({"id":"p4"})["foreign_units"])
        self.assertTrue(db.province_details.find_one({"id":"p1"})["foreign_units"])
        self.assertEqual(self.client.post("/api/allies/vey/withdraw",headers=self.headers).status_code,403)
        self.post("/api/allies/arden/withdraw")
        self.assertTrue(self.post("/api/allies/arden/withdraw")["retry"])
        self.assertEqual(get_house_relation("Arden","Rowan"),"ally")
        self.assertEqual(sum(m["count"] for m in db.unit_movements.find({"status":"moving"})),6)
        self.assertFalse(db.province_details.find_one({"id":"p4"})["foreign_units"])
        for _ in range(3):
            run_unit_movement_tick()
        self.assertEqual(sum(p["units"].get("house_footman",0) for p in db.province_details.find({"house":"Arden"})),6)
        self.assertEqual(db.province_details.find_one({"id":"p5"})["formations"][0]["id"],"guards")

    def test_quiet_delivery_and_estate_breakdown(self):
        db.province_details.update_one({"id":"p4"}, {"stockpiles":{"Tools":6,"Mounts":2}})
        self.shipment("trade_send", 6, "p1")
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p1"})["stockpiles"]["Tools"],6)
        self.assertNotIn("delivered to Northfield", self.panel("events"))
        for panel in ["economy","province"]:
            page = self.panel(panel)
            self.assertNotIn('data-panel="accounts"',page)
            self.assertNotIn('How staffing and richness affect output',page)
        province = self.panel("province")
        self.assertIn('data-account="Food"',province)
        self.assertNotIn('<details class="province-info"',province)
        self.assertIn('class="place settlement-info"',province)
        self.assertIn("Auto-send excess Food",province)
        self.assertNotIn("Send only what exceeds Max",province)

    def test_desktop_only_and_units_detail(self):
        self.assertNotRegex(self.map, r'href="/(admin|houses|units|buildings|province|map/editor)')
        self.assertIn('id="flow-house-units"',self.map)
        self.assertIn('3 × Militia',self.map)
        for key in ("province","military","diplomacy","trade","events","build"):
            page=self.panel(key)
            self.assertNotRegex(page,r'href="/(admin|houses|units|buildings|province|map/editor)')
            self.assertNotIn("Edit province",page)
        self.assertNotIn('World Editor', self.client.get("/").text)

    def test_dismantle_takes_half_time_and_no_refund(self):
        from game.economy import calculate_building_effects, dismantle_weeks
        from game.rules import load_buildings
        from game.engine import run_building_tick
        b=next(b for b in load_buildings() if b.get("building_time_ticks",0)>=3)
        db.province_details.update_one({"id":"p4"},dict(buildings=[b["name"]],buildings_state=[]))
        self.assertIn("Deconstruct",self.panel("build"))
        self.post("/province/p4/commands",command_type="build_dismantle",building_name=b["name"])
        self.advance()
        town=lambda: db.province_details.find_one({"id":"p4"})
        before=town()["stockpiles"]
        weeks=(b["building_time_ticks"]+1)//2
        self.assertEqual(dismantle_weeks(b),weeks)
        for left in range(weeks,0,-1):
            self.assertEqual(town()["buildings_state"][0]["remaining_ticks"],left)
            self.assertEqual(calculate_building_effects(town())["benefits"],{})
            run_building_tick()
        self.assertFalse(town()["buildings"])
        self.assertEqual(town()["stockpiles"],before)

    def test_unauthorized_visitors_remain(self):
        from game.military import repatriate_guests
        guest=dict(unit_id="house_archer",count=1,owner_house="Briar",owner_id=None)
        db.province_details.update_one({"id":"p4"},dict(foreign_units=[guest]))
        repatriate_guests()
        repatriate_guests()
        self.assertEqual(db.province_details.find_one({"id":"p4"})["foreign_units"],[guest])

    def test_negotiated_cession_reparations_tribute(self):
        from game.world import get_house_relation
        self.start_siege()
        self.post("/api/fortress/p5",action="assault")
        self.advance()
        self.assertIn("War exhaustion",self.panel("diplomacy"))
        self.assertFalse(self.post("/api/wars/arden",order="demand",province="p2").get("retry"))
        db.house_relations.update_one({"house":"Rowan","target_house":"Arden"},{"peace_by":None,"terms":None})
        self.post("/api/wars/arden",order="demand",province="p5",gold=50,tribute=10)
        before=db.houses.find_one({"id":"rowan"})["treasury"]
        start=db.campaign.find_one()["turn"]
        def wage_expense():
            return -sum(e["amount"] for e in db.gold_books.find_one({"_id":"rowan"})["entries"]
                        if e["turn"] > start and e["label"] == "Soldier wages")
        self.advance()
        self.assertEqual(get_house_relation("Rowan","Arden"),"neutral")
        town=db.province_details.find_one({"id":"p5"})
        self.assertEqual(town["house"],"Rowan")
        self.assertIsNone(town["occupation"])
        paid=db.houses.find_one({"id":"rowan"})["last_income"]
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],before+50+paid-wage_expense())
        for _ in range(4):
            self.advance()
            paid+=db.houses.find_one({"id":"rowan"})["last_income"]
        self.assertIsNone(db.tributes.find_one())
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],before+90+paid-wage_expense())

    def test_ransom_and_refusal(self):
        from game.world import get_house_relation
        self.start_siege()
        db.province_details.update_one({"id":"p5"},{"stockpiles":{"Food":0}})
        self.advance()
        self.advance()
        row=db.captives.find_one()
        self.assertEqual(row["holder"],"Rowan")
        self.assertIn("Collect",self.panel("diplomacy"))
        before=db.houses.find_one({"id":"rowan"})["treasury"]
        self.post("/api/wars/arden",order="ransom",group=row["_id"])
        self.assertTrue(self.post("/api/wars/arden",order="ransom",group=row["_id"])["retry"])
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],before+row["price"])
        self.post("/api/wars/arden",order="demand",province="p5",gold=200,tribute=50)
        self.advance()
        self.assertEqual(get_house_relation("Rowan","Arden"),"war")
        self.post("/api/wars/arden",order="surrender")
        self.assertEqual(get_house_relation("Rowan","Arden"),"neutral")

    def test_rival_terms_require_acceptance(self):
        from game.rivals import run_council
        from game.diplomacy import treaty
        self.post("/houses/arden/declare-war")
        db.battles.insert_one(dict(turn=7,attacker="Arden",defender="Rowan",won=True,lost_a=0,lost_d=2))
        before=db.houses.find_one({"id":"rowan"})["treasury"]
        run_council(42)
        offer=treaty("Rowan","Arden")
        self.assertEqual(offer["terms"]["gold"],50)
        self.assertIn("Their terms",self.panel("diplomacy"))
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],before)
        self.post("/houses/arden/offer-peace")
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],before-50)
        self.assertEqual(treaty("Rowan","Arden")["relation"],"neutral")

    def setup_friendly_market(self, seller, buyer):
        from game.world import _set_relation
        _set_relation(seller,buyer,"ally")
        for p in db.province_details.find():
            stock = {"Food":2000,"Wood":2000,"Stone":2000,"Mounts":0}
            if p["name"] in ("Redhaven","Alderkeep") and p["house"]==seller:
                stock.update(Tools=90,Mounts=80)
            if p["house"]==buyer and p["id"] in ("p5","p6","p4"):
                stock["Tools"]=-9
            db.province_details.update_one({"id":p["id"]},{"stockpiles":stock})

    def test_player_must_approve_feudal_grain_aid(self):
        from game.deals import review, respond
        from game.engine import run_resource_tick
        self.setup_friendly_market("Rowan","Arden")
        db.province_details.update_one({"id":"p5"},{"stockpiles":{"Food":0,"Wood":500,"Mounts":50}})
        db.strategies.insert_one(dict(_id="arden",emergency=True,views={},assessment={"towns":{}}))
        stock = lambda: db.province_details.find_one({"id":"p4"})["stockpiles"]
        before = stock()
        balance = db.houses.find_one({"id":"rowan"})["treasury"]
        allegiance = db.houses.find_one({"id":"arden"})["allegiance"]
        review(7)
        aid = db.trade_offers.find_one({"aid":True})
        self.assertEqual(aid["gold"],0)
        self.assertEqual(before,stock())
        self.assertFalse(db.caravans.find_one({"origin":"p4"}))
        self.assertIn("Send aid",self.panel("trade"))
        respond(aid["_id"],True)
        self.assertEqual(stock()["Food"],before["Food"]-aid["amount"])
        self.assertEqual(stock()["Mounts"],before["Mounts"]-aid["mounts"])
        self.assertEqual(db.houses.find_one({"id":"rowan"})["treasury"],balance)
        self.assertEqual(db.houses.find_one({"id":"arden"})["allegiance"],allegiance)
        run_resource_tick()
        self.assertEqual(db.houses.find_one({"id":"arden"})["allegiance"],allegiance+4)

    def weekly_trade_request(self, treasury=1200):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        # Fund the entire three-tool term for negotiation and renewal tests.
        db.houses.update_one({"id":"arden"},{"treasury":treasury})
        db.province_details.update_one({"id":"p5"},{"stockpiles":dict(Tools=-9,Mounts=50,Food=2000,Wood=2000,Stone=2000)})
        db.strategies.insert_one(dict(_id="arden",views={"Rowan":dict(trust=75,opinion=25)},
            assessment=dict(towns={"p5":dict(targets={},use={"Tools":3},production={})})))
        review(0)
        offer = db.trade_offers.find_one()
        self.assertTrue(offer["weekly"] and offer["request"])
        if treasury==1200:
            self.assertEqual(offer["amount"],3*offer["interval"])
        return offer

    def test_weekly_offer_scales_cargo_instead_of_discounting(self):
        offer=self.weekly_trade_request(treasury=500)
        self.assertEqual(offer["amount"],1)
        self.assertEqual(offer["opening"],{"Gold":10})
        self.assertLessEqual(offer["gold"]*offer["duration"],500)

    def test_treasury_credits_surplus_once_and_protects_successors(self):
        from game.trade_terms import finance
        plan=dict(budget=dict(annual=100,reserve=200))
        house=dict(name="Arden",treasury=3000)
        d=dict(started=0,next_due=7,duration=10,receiver="Arden",gold=10,
               successor=dict(signed=True,gold=20,duration=10))
        self.assertEqual(finance(house,plan,7,[d],{})["available"],2510)
        house["treasury"]=400
        self.assertEqual(finance(house,plan,7,[d],{})["available"],0)

    def test_old_cash_bid_reprices_only_before_negotiation(self):
        from game.deals import refresh_cash_requests
        offer=self.weekly_trade_request()
        key={"_id":offer["_id"]}
        db.trade_offers.update_one(key,dict(gold=2,opening={"Gold":2},counter={"amount":3}))
        refresh_cash_requests(0)
        self.assertEqual(db.trade_offers.find_one(key)["gold"],2)
        db.trade_offers.update_one(key,{"counter":None})
        refresh_cash_requests(0)
        self.assertEqual(db.trade_offers.find_one(key)["opening"],{"Gold":30})

    def test_spot_cooldown_follows_town_across_suppliers(self):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        db.strategies.insert_one(dict(_id="arden",views={"Rowan":dict(trust=30,opinion=5)},
            assessment=dict(towns={"p5":dict(targets={},use={"Tools":3},production={})})))
        db.spot_purchases.insert_one(dict(_id="Arden|p5|Tools",until=56))
        review(7)
        self.assertIsNone(db.trade_offers.find_one())
        review(56)
        self.assertFalse(db.trade_offers.find_one()["weekly"])

    def test_breach_levels_and_cargo_in_flight(self):
        from game.trade_terms import breach,penalties
        from game.commerce import delivery,buying_history
        deal = dict(sender="Rowan",receiver="Arden",started=0,next_due=7,duration=52)
        pair = frozenset(("Rowan","Arden"))
        for i,impact in enumerate((15,15,15),1):
            breach(deal,"Rowan",7*i)
            self.assertEqual(penalties(i*7)[pair],i)
            self.assertEqual(db.recollections.find_one({"_id":"arden"})["events"][0]["impact"],-impact)
        delivery(dict(deal,resource="Tools",amount=5,deal_gold=10,departed=14,destination="p5"),28)
        self.assertFalse(buying_history(28)[0]["Arden","Rowan"])
        self.assertEqual(penalties(54*7)[pair],3)
        self.assertNotIn(pair,penalties(55*7))

    def test_contract_cost_and_delivery_deadline(self):
        from game.trade_terms import obligations,apply_obligations,supported_weeks
        deal = dict(origin="a",destination="b",started=0,next_due=7,duration=10,
                    resource="Metal",amount=3,payments={"Planks":2})
        reports = {"b":dict(production={},use={},targets={})}
        apply_obligations(reports,obligations([deal]),{"b":{"Planks":{"2":14}}})
        self.assertEqual(reports["b"]["pledged"],{"Planks":18,"Mounts":9})
        plan = dict(assessment=dict(towns=reports))
        spare = {"b":{"Planks":4,"Mounts":9}}
        self.assertEqual(supported_weeks(deal,None,plan,spare,9),9)
        reports["b"]["arrivals"]["Planks"] = {"3":14}
        self.assertEqual(supported_weeks(deal,None,plan,spare,9),2)

    def test_emergency_terms_need_consent(self):
        from game.deals import review,respond
        offer = self.weekly_trade_request()
        respond(offer["_id"],True,dict(duration=10,payment="Wood",quantity=2))
        # A sudden shortage in exportable goods, while gold is still available.
        from unittest.mock import patch
        from game import deals
        normal = deals.outlook
        def shortage(*args,**kwargs):
            result = normal(*args,**kwargs)
            if kwargs.get("signed") is not None:
                kwargs["signed"]["p5"]["Wood"] = 4
            return result
        with patch("game.deals.outlook",side_effect=shortage):
            review(7)
        proposal = db.trade_offers.find_one({"amends":offer["_id"]})
        self.assertEqual(proposal["emergency_reason"],"Change payment")
        self.assertIn("Projected shortage",self.panel("trade"))
        self.assertEqual(db.trade_agreements.find_one()["payments"],{"Wood":2})
        respond(proposal["_id"],False)
        self.assertEqual(db.trade_agreements.find_one()["payments"],{"Wood":2})

    def test_weekly_term_limited_by_goods_and_freight(self):
        from game.trade_terms import supported_weeks
        offer = dict(origin="a",destination="b",resource="Planks",amount=3,payments={"Metal":2})
        vendor = dict(assessment=dict(towns={"a":dict(production={"Planks":2})}))
        buyer = dict(assessment=dict(towns={"b":dict(production={"Metal":2})}))
        spare = {"a":{"Planks":14,"Mounts":30},"b":{"Metal":5,"Mounts":10}}
        self.assertEqual(supported_weeks(offer,vendor,buyer,spare,26),10)
        offer["ships"] = 1
        self.assertEqual(supported_weeks(offer,vendor,buyer,spare,26),12)

    def answer_bid(self,url,**params):
        from game.envoys import review_trade_replies as review
        result=self.post(url,**params)
        self.assertFalse(result.get("retry"),result)
        self.assertTrue(db.trade_offers.find_one()["awaiting"])
        review(7)
        return db.trade_offers.find_one()

    def test_player_can_counter_an_ai_sale(self):
        from game.deals import review
        self.setup_friendly_market("Arden","Rowan")
        review(0)
        offer=db.trade_offers.find_one()
        url="/api/trade/offers/"+offer["_id"]
        params=dict(decision="suggest",custom=1,town=offer["destination"],send_amount=3,payment="Gold",quantity=1)
        counter=self.answer_bid(url,**params)["counter"]
        self.assertFalse(db.caravans.find_one())
        params["quantity"]=counter["payments"]["Gold"]
        self.assertGreater(params["quantity"],1)
        self.assertFalse(self.answer_bid(url,**params))
        self.assertTrue(db.caravans.find_one())

    def test_trade_counter_concessions_require_an_improved_bid(self):
        offer=self.weekly_trade_request()
        url="/api/trade/offers/"+offer["_id"]
        def suggest(quantity):
            result=self.answer_bid(url,decision="suggest",custom=1,town=offer["origin"],
                              send_amount=3,duration=10,payment="Wood",quantity=quantity)
            return result["counter"]["payments"]["Wood"] if result else None
        first=suggest(100)
        self.assertEqual(first,suggest(100))
        self.assertEqual(first,suggest(110))
        revised=suggest(80)
        self.assertGreater(revised,first)
        self.assertFalse(db.trade_agreements.find_one())
        self.assertFalse(db.caravans.find_one())
        self.assertIn("We can meet you partway.",self.panel("trade"))
        self.assertIsNone(suggest(revised))
        trip, = db.caravans.find()
        self.assertEqual(trip["resource"],"Tools")
        self.assertEqual(trip["pickup"][0]["resource"],"Wood")
        self.assertEqual(trip["pickup"][0]["amount"],revised)

    def test_renewal_preserves_installments(self):
        from game.deals import respond,review
        offer = self.weekly_trade_request()
        agreed = dict(duration=10,payment="Gold",quantity=2)
        respond(offer["_id"],True,agreed)
        for w in range(1,7):
            review(w*7)
        proposal = db.trade_offers.find_one({"renewal":offer["_id"]})
        self.assertEqual(proposal["begins"],70)
        self.assertIn("wants to renew",self.panel("trade"))
        respond(proposal["_id"],True,dict(agreed,quantity=3))
        self.assertEqual(len(list(db.caravans.find())),7)
        for w in range(7,11):
            review(w*7)
        self.assertEqual(sum(t["deal_gold"] for t in db.caravans.find()),23)
        self.assertEqual(db.trade_agreements.find_one()["started"],70)
        self.assertEqual(db.trade_history.find_one()["outcome"],"Renewed")

    def test_renewal_grace_without_shipments(self):
        from game.deals import respond,review
        offer = self.weekly_trade_request()
        respond(offer["_id"],True,dict(duration=10,payment="Gold",quantity=2))
        for w in range(1,14):
            review(w*7)
        self.assertEqual(len(list(db.caravans.find())),10)
        self.assertTrue(db.trade_offers.find_one({"renewal":offer["_id"]}))
        review(98)
        self.assertIsNone(db.trade_offers.find_one({"renewal":offer["_id"]}))
        self.assertEqual(db.trade_history.find_one()["outcome"],"Renewal lapsed")

    def test_multi_item_trade_preview_and_weekly_dispatch(self):
        from game.deals import review
        offer = self.weekly_trade_request()
        url = "/api/trade/offers/"+offer["_id"]
        stock = lambda: db.province_details.find_one({"id":"p5"})["stockpiles"]
        gold = lambda: db.houses.find_one({"id":"rowan"})["treasury"]
        before, cash = stock(), gold()
        terms = dict(payment=["Wood","Stone","Gold"],quantity=[1,1,1],duration=10,send_amount=3)
        for invalid in (dict(payment=["Wood","Wood","Gold"]),dict(quantity=[2,1]),dict(send_amount=4),
                        dict(quantity=[0,1,1]),dict(send_amount=2,quantity=[1,1,1])):
            self.assertTrue(self.post(url,decision="accept",**{**terms,**invalid})["retry"])
        preview = self.post(url,decision="preview",**terms)
        self.assertIn("would accept",preview["messages"][0])
        self.assertEqual(stock(),before)
        self.assertEqual(gold(),cash)
        self.assertFalse(db.caravans.find_one())
        self.assertFalse(self.post(url,decision="accept",**terms).get("retry"))
        self.assertEqual(db.trade_agreements.find_one()["payments"],{"Wood":1,"Stone":1,"Gold":1})
        for n in (1,2):
            if n==2:
                review(7)
            self.assertEqual(gold(),cash+n)
            self.assertEqual(stock()["Wood"],before["Wood"]-n)
            self.assertEqual(stock()["Stone"],before["Stone"]-n)
            self.assertEqual(stock()["Mounts"],before["Mounts"]-2*n)
            self.assertEqual(sum(t["deal_gold"] for t in db.caravans.find()),n)
            self.assertEqual(len(list(db.caravans.find())),3*n)

    def test_sales_reminders_back_off_and_reset(self):
        from game.deals import review,respond
        self.setup_friendly_market("Arden","Rowan")
        review(0)
        self.assertTrue(db.trade_offers.find_one())
        review(4*7)
        self.assertFalse(db.trade_offers.find_one())
        self.assertEqual(db.trade_reminders.find_one()["until"],8*7)
        review(8*7)
        respond(db.trade_offers.find_one()["_id"],False)
        self.assertEqual(db.trade_reminders.find_one()["until"],16*7)
        review(15*7)
        self.assertFalse(db.trade_offers.find_one())
        review(16*7)
        respond(db.trade_offers.find_one()["_id"],True)
        self.assertFalse(db.trade_reminders.find_one())

    def test_weekly_revision_needs_consent(self):
        from game.deals import review,respond
        db.houses.update_one({"name":"Arden"},{"treasury":2000})
        offer=self.weekly_trade_request()
        respond(offer["_id"],True,dict(payment="Gold",quantity=12,duration=10))
        db.strategies.update_one({"_id":"arden"},{"policy":{"prices":{"Tools":.3}}})
        review(7)
        revision=db.trade_offers.find_one()
        self.assertEqual(revision["gold"],9)
        self.assertIn("Accept new terms",self.panel("trade"))
        self.assertEqual(db.trade_agreements.find_one()["gold"],12)
        self.assertRaises(ValueError,respond,revision["_id"],True,preview=True)
        respond(revision["_id"],True)
        deal=db.trade_agreements.find_one()
        self.assertEqual((deal["gold"],deal["next_due"],deal["expires"]),(9,14,70))
        self.assertEqual(len(list(db.caravans.find())),2)
        review(14)
        self.assertEqual(sum(t["deal_gold"] for t in db.caravans.find()),33)

    def test_declined_revision_preserves_original_price(self):
        from game.deals import review,respond
        offer=self.weekly_trade_request()
        respond(offer["_id"],True,dict(payment="Wood",quantity=2,duration=10))
        db.strategies.update_one({"_id":"arden"},{"policy":{"prices":{"Tools":.7,"Mounts":.5}}})
        review(7)
        revision=db.trade_offers.find_one()
        self.assertEqual(revision["payments"],{"Wood":1})
        respond(revision["_id"],False)
        review(14)
        self.assertFalse(db.trade_offers.find_one())
        self.assertEqual(db.trade_agreements.find_one()["payments"],{"Wood":2})
        self.assertFalse(any(m["event"]=="Broke trade agreement" for m in db.recollections.find_one({"_id":"arden"})["events"]))

    def test_reprice_includes_freight_and_respects_limits(self):
        from game.trade_terms import reprice
        vendor=dict(policy=dict(prices={"Metal":.78,"Mounts":.67}))
        buyer=dict(policy=dict(prices={"Metal":1.5,"Tools":.4,"Mounts":.3}))
        deal=dict(amount=5,resource="Metal",gold=45)
        self.assertEqual(reprice(deal,vendor,buyer,{}, {},100)["gold"],53)
        self.assertIsNone(reprice(deal,vendor,buyer,{}, {},52))
        deal.update(payment="Tools",quantity=4,gold=0)
        self.assertEqual(reprice(deal,vendor,buyer,{},dict(Tools=10,Mounts=2),100)["quantity"],6)
        self.assertIsNone(reprice(deal,vendor,buyer,{},dict(Tools=10,Mounts=1),100))

    def test_trade_counter_and_weekly_cancellation(self):
        from game.deals import review
        offer = self.weekly_trade_request()
        page = self.panel("trade")
        self.assertIn("House Arden wants to trade",page)
        self.assertEqual(page.count('data-negotiation="'+offer["_id"]+'"'),1)
        self.assertIn("data-add-payment",page)
        self.assertIn("Available to trade",page)
        self.assertIn("Seeking resources",page)
        self.assertTrue(offer["opening"])
        url = "/api/trade/offers/"+offer["_id"]
        self.assertTrue(self.post(url,decision="preview",payment="Wood",quantity=200)["retry"])
        self.assertTrue(self.post(url,decision="accept",payment="Wood",quantity=200)["retry"])
        self.assertIn("would accept",self.post(url,decision="preview",payment="Wood",quantity=2)["messages"][0])
        self.assertFalse(db.caravans.find_one())
        for term in (9,53,"abc"):
            self.assertTrue(self.post(url,decision="accept",payment="Wood",quantity=2,duration=term)["retry"])
        self.assertFalse(db.caravans.find_one())
        # A year of return caravans needs 52 mounts. The initial exportable
        # surplus only covers 38 weeks without ongoing production.
        refused = self.post(url,decision="accept",payment="Wood",quantity=2,duration=52)
        self.assertTrue(refused["retry"])
        self.assertIn("reserves support",refused["messages"][0])
        self.assertIsNone(db.trade_agreements.find_one())
        report = db.strategies.find_one({"_id":"arden"})["assessment"]
        report["towns"]["p5"]["production"]["Mounts"] = 1
        db.strategies.update_one({"_id":"arden"},{"assessment":report})
        self.post(url,decision="accept",payment="Wood",quantity=2,duration=52)
        self.assertEqual(db.trade_agreements.find_one()["expires"],52*7)
        self.assertEqual(sorted(t["resource"] for t in db.caravans.find()),["Tools","Wood"])
        self.assertEqual(db.province_details.find_one({"id":"p5"})["stockpiles"]["Mounts"],49)
        review(7)
        self.assertEqual(len(list(db.caravans.find())),4)
        self.assertIn("End weekly trade",self.panel("trade"))
        self.post(url,decision="cancel")
        penalty = db.recollections.find_one({"_id":"arden"})["events"][0]
        self.assertEqual((penalty["other"],penalty["impact"]),("Rowan",-15))
        review(14)
        self.assertFalse(db.trade_agreements.find_one())
        self.assertEqual(len(list(db.caravans.find())),4)

    def test_term_finance_and_shipments(self):
        from game.trade_terms import finance,allocate
        d = dict(started=0,next_due=7,duration=10,receiver="Arden",origin="a",destination="b",
                 resource="Metal",amount=5,gold=10)
        plan = dict(budget=dict(annual=1000,reserve=100,spent=150,tribute=50))
        book = dict(entries=[dict(year=1000,amount=-50,label="Bought Metal")])
        account = finance(dict(name="Arden",treasury=500),plan,7,[d],book)
        self.assertEqual(account,dict(limit=450,paid=50,reserved=90,available=310))
        needs = {"b":{"Metal":30}}
        spare = {"a":{"Metal":100,"Mounts":30}}
        rates = allocate(needs,spare,[d,dict(d,amount=2)])
        self.assertEqual((rates["b","Metal"],needs["b"]["Metal"],spare["a"]["Metal"]),(7,2,72))

    def setup_barter_market(self):
        self.setup_friendly_market("Arden","Vey")
        for house,other,pid,good,want in (("Arden","Vey","p5","Tools","Metal"),("Vey","Arden","p6","Metal","Tools")):
            db.province_details.update_one({"id":pid},{"stockpiles":{good:60,want:-9,"Food":2000,"Wood":2000,"Mounts":100}})
            db.strategies.insert_one(dict(_id=house.lower(),views={other:dict(trust=80,opinion=30)},
                assessment=dict(towns={pid:dict(targets={},use={want:3},production={good:4})})))

    def test_fractional_construction_barter(self):
        from game.trade_terms import proposal, barter
        plan = {"assessment":{"towns":{"dst":{"committed":{"Tools":19.5}}}}}
        rate, weeks, _ = proposal(plan,"dst","Tools",19,0,50,"Unproven")
        self.assertEqual((rate,weeks),(1,10))
        self.assertIs(type(rate),int)
        self.assertIs(type(weeks),int)
        offer = dict(origin="src",destination="dst",resource="Tools",amount=1.0)
        swap = barter(offer,{}, {},{"src":{"Metal":1.5}},
                      {"dst":{"Metal":1.5,"Mounts":1}},{"Tools":1,"Metal":1},plan,plan,None)
        self.assertEqual((swap["amount"],swap["quantity"]),(1,1))
        self.assertIs(type(swap["amount"]),int)
        self.assertIs(type(swap["quantity"]),int)

    def test_one_way_trade_road(self):
        from unittest.mock import patch
        from game import deals
        self.setup_barter_market()
        normal = deals.road
        def one_way(places,graph,sea,source,target,wars=None):
            if (source,target)==("p6","p5"):
                return []
            return normal(places,graph,sea,source,target,wars)
        with patch.object(deals,"road",one_way):
            deals.review(0)
        trips = list(db.caravans.find())
        self.assertTrue(trips)
        self.assertTrue(all(t["origin"]=="p5" and t["deal_gold"]>0 for t in trips))

    def test_barter_between_rivals(self):
        from game.deals import review
        self.setup_barter_market()
        review(0)
        self.assertEqual(sorted(t["resource"] for t in db.caravans.find()),["Metal","Tools"])
        self.assertEqual(db.trade_agreements.find_one()["gold"],0)
        for name in ["Arden","Vey"]:
            self.assertEqual(db.houses.find_one({"name":name})["treasury"],500)

    def test_natural_expiry_without_penalty(self):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        db.strategies.insert_one(dict(_id="arden",views={"Rowan":dict(trust=75,opinion=25)},
            assessment=dict(towns={"p5":dict(targets={},use={"Tools":3},production={})})))
        review(0)
        offer = db.trade_offers.find_one()
        self.post("/api/trade/offers/"+offer["_id"],decision="accept",duration=10,payment="Gold",quantity=2)
        for w in range(1,11):
            review(w*7)
        self.assertEqual(len(list(db.caravans.find({"receiver":"Arden"}))),10)
        self.assertIsNone(db.trade_agreements.find_one())
        self.assertFalse(any(m["impact"]<0 for m in db.recollections.find_one({"_id":"arden"})["events"]))

    def test_recurring_purchases_can_outweigh_politics(self):
        from game.deals import review
        from game.world import _set_relation
        self.setup_friendly_market("Rowan","Arden")
        _set_relation("Rowan","Arden","neutral")
        db.strategies.insert_one(dict(_id="arden",views={"Rowan":dict(trust=35,opinion=-15)},
            assessment=dict(towns={"p5":dict(targets={},use={},production={})})))
        db.imports.insert_one(dict(_id="Arden",history=[
            dict(turn=t,seller="Rowan",town="p5",good="Tools",amount=6,gold=60) for t in (70,77,84)]))
        review(91)
        o = db.trade_offers.find_one()
        self.assertTrue(o["weekly"])
        self.assertEqual(o["amount"],3)
        db.trade_offers.delete_one({"_id":o["_id"]})
        plan = db.strategies.find_one({"_id":"arden"})
        plan["assessment"]["towns"]["p5"].update(committed={"Tools":5})
        db.strategies.update_one({"_id":"arden"},{"assessment":plan["assessment"]})
        review(98)
        self.assertFalse(db.trade_offers.find_one()["weekly"])

    def test_breach_resets_commercial_history(self):
        from game.commerce import buying_history,commercial_trust
        db.imports.insert_one(dict(_id="Arden",history=[
            dict(turn=t,seller="Rowan",town="p5",good="Tools",amount=6,gold=60) for t in (70,77,84)],
            broken={"Rowan":78}))
        weeks,demand=buying_history(91)
        self.assertEqual(len(weeks["Arden","Rowan"]),1)
        self.assertLess(commercial_trust(weeks["Arden","Rowan"],80,
            [dict(other="Rowan",event="Broke trade agreement")],"Rowan"),55)
        self.assertEqual(demand["Arden","p5","Tools"]["rate"],3)
        self.assertFalse(buying_history(130)[1])

    def test_freight_can_rule_out_cash_and_barter(self):
        from game.trade_terms import cash_price,barter
        offer=dict(resource="Metal Ore",amount=19,gold=120,origin="a",destination="b")
        seller=dict(policy=dict(prices={"Metal Ore":.58,"Mounts":.37,"Metal":1.23}))
        buyer=dict(policy=dict(prices={"Metal Ore":.65,"Metal":.5}))
        self.assertIsNone(cash_price(offer,buyer,seller,{}))
        self.assertEqual(cash_price(dict(offer,ships=1),buyer,seller,{}),120)
        deal = barter(offer,{},{},{"a":{"Metal":10}},{"b":{"Metal":10,"Mounts":20}},
                      {},buyer,seller,None)
        self.assertEqual((deal["amount"],deal["quantity"]),(17,10))
        buyer["policy"]["prices"]["Mounts"]=3
        self.assertIsNone(barter(offer,{},{},{"a":{"Metal":10}},{"b":{"Metal":10,"Mounts":20}},
                                 {},buyer,seller,None))
        buyer["policy"]["prices"]["Metal Ore"]=1.5
        self.assertEqual(cash_price(offer,buyer,seller,{}),137)

    def test_import_savings_require_inputs_and_storage(self):
        from game.planning import import_savings,build_building_index,load_buildings
        b=build_building_index(load_buildings())[0]["Tier 1 Sawmill"]
        p=dict(house="Arden",buildings_state=[dict(name="Tier 1 Housing",status="finished")])
        report=dict(purchases={"Planks":dict(rate=11,price=16)},production={"Wood":50},stock={},use={})
        def savings():
            return import_savings(p,report,b,{},"Planks",{"Wood":.35})
        self.assertGreater(savings(),0)
        report["stock"]["Stone"]=10000
        self.assertLess(savings(),0)
        report["stock"].clear()
        report["production"].clear()
        self.assertLess(savings(),0)

    def test_frequent_distant_supplier_can_become_weekly(self):
        from game.deals import review
        from game.world import _set_relation
        self.setup_friendly_market("Rowan","Arden")
        _set_relation("Rowan","Arden","neutral")
        db.strategies.insert_one(dict(_id="arden",views={},
            assessment=dict(towns={"p5":dict(targets={},use={"Tools":3},production={})})))
        db.imports.insert_one(dict(_id="Arden",history=[
            dict(turn=t,seller="Rowan",good="Tools",amount=9) for t in (7,70)]))
        review(98)
        offer = db.trade_offers.find_one()
        self.assertTrue(offer["weekly"])
        self.assertEqual(offer["amount"],3)
        url="/api/trade/offers/"+offer["_id"]
        result=self.post(url,decision="preview",payment="Gold",quantity=1)
        self.assertIn("Low return",result["messages"][0])

    def test_ore_cannot_buy_back_more_metal_than_the_forge_makes(self):
        from game.deals import negotiate
        db.strategies.insert_one(dict(_id="arden",policy=dict(prices={"Metal":.36})))
        offer = dict(receiver="Arden",destination="p5",request=True,resource="Metal Ore",
                     amount=100,value=1200,gold=20)
        town = dict(buildings_state=[dict(name="Tier 2 Forge",status="finished")])
        def counter(n):
            return negotiate(offer,dict(payment="Metal",quantity=n),{"Arden":{"id":"arden"}},
                             {"p5":{"Metal":2000}},town)
        self.assertEqual(counter(70)["quantity"],70)
        with self.assertRaises(ValueError):
            counter(71)
        with self.assertRaises(ValueError):
            counter(352)

    def test_stocked_forge_stops_requesting_ore(self):
        from game.deals import outlook
        p=db.province_details.find_one({"id":"p5"})
        p.update(buildings_state=[dict(name=n,status="finished") for n in
                ("Tier 2 Housing","Tier 1 Mine","Tier 2 Forge")],population=5000,
                stockpiles=dict(Food=2000,Wood=1500,Stone=1200,Mounts=100,Metal=1969,**{"Metal Ore":82}))
        p["richness"]["Metal Ore"]=81
        db.strategies.insert_one(dict(_id="arden",assessment=dict(towns={"p5":dict(targets={"Metal Ore":285,"Metal":100})})))
        places = {t["id"]:t for t in db.province_details.find()}
        places["p5"]=p
        self.assertNotIn("Metal Ore",outlook(places)[0]["p5"])
        p["stockpiles"]["Metal"]=0
        self.assertIn("Metal Ore",outlook(places)[0]["p5"])

    def test_distrust_limits_request_to_one_shipment(self):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        db.strategies.insert_one(dict(_id="arden",views={"Rowan":dict(trust=30,opinion=5)},
            assessment=dict(towns={"p5":dict(targets={},use={"Tools":3},production={})})))
        review(0)
        offer = db.trade_offers.find_one()
        self.assertFalse(offer["weekly"])
        self.assertEqual(offer["amount"],9)
        self.post("/api/trade/offers/"+offer["_id"],decision="accept",payment="Gold",quantity=5)
        self.assertIsNone(db.trade_agreements.find_one())
        self.assertEqual(db.caravans.find_one()["deal_gold"],5)

    def test_local_supplies_before_kingdom_requests(self):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        db.province_details.update_one({"id":"p2"},{"stockpiles":dict(Tools=30,Mounts=20,Wood=500,Food=2000)})
        review(0)
        self.assertFalse(db.trade_offers.find_one())
        self.assertEqual(db.caravans.find_one({"origin":"p2","destination":"p5"})["amount"],9)

    def test_regional_supplier_before_nearer_kingdom_seller(self):
        from game.deals import review
        from game.world import _set_relation
        self.setup_friendly_market("Rowan","Arden")
        _set_relation("Arden","Gale","ally")
        for h in ("Arden","Gale"):
            db.houses.update_one({"name":h},{"region":"Test"})
        db.province_details.update_one({"id":"p15"},{"stockpiles":dict(Tools=50,Mounts=20,Food=2000)})
        review(0)
        self.assertFalse(db.trade_offers.find_one())
        self.assertEqual(db.caravans.find_one({"sender":"Gale","receiver":"Arden"})["amount"],9)

    def test_paid_allied_offer_requires_consent(self):
        from game.deals import review
        self.setup_friendly_market("Rowan","Arden")
        self.advance()
        offer=db.trade_offers.find_one()
        self.assertEqual(offer["amount"],9)
        self.assertEqual(offer["mounts"],3)
        self.assertIn("Sell to Arden",self.panel("trade"))
        self.assertFalse(db.caravans.find_one({"origin":"p4"}))
        gold=lambda n:db.houses.find_one({"name":n})["treasury"]
        stock=lambda:db.province_details.find_one({"id":"p4"})["stockpiles"]
        balance=gold("Rowan"),gold("Arden")
        before=stock()
        path="/api/trade/offers/"+offer["_id"]
        self.post(path,decision="accept")
        self.assertTrue(self.post(path,decision="accept")["retry"])
        self.assertEqual(stock()["Tools"],81)
        self.assertEqual(stock()["Mounts"],before["Mounts"]-3)
        self.assertEqual((gold("Rowan"),gold("Arden")),(balance[0]+offer["gold"],balance[1]-offer["gold"]))
        self.assertIn("9 Tools",self.panel("trade"))
        self.advance()
        self.assertEqual(db.province_details.find_one({"id":"p5"})["stockpiles"]["Tools"],0)
        self.assertFalse(db.trade_offers.find_one())

    def test_friendly_offer_decline_and_recheck(self):
        from game.deals import review
        from game.world import _set_relation
        self.setup_friendly_market("Arden","Rowan")
        before=db.houses.find_one({"name":"Rowan"})["treasury"]
        review(0)
        self.assertIn("Buy from Arden",self.panel("trade"))
        path="/api/trade/offers/"+db.trade_offers.find_one()["_id"]
        _set_relation("Rowan","Arden","war")
        self.assertTrue(self.post(path,decision="accept")["retry"])
        _set_relation("Rowan","Arden","ally")
        self.post(path,decision="decline")
        review(7)
        self.assertFalse(db.trade_offers.find_one())
        self.assertFalse(db.caravans.find_one())
        self.assertEqual(db.houses.find_one({"name":"Rowan"})["treasury"],before)

    def test_rivals_buy_surplus_only_from_friends(self):
        from game.deals import review
        from game.world import _set_relation
        self.setup_friendly_market("Arden","Vey")
        _set_relation("Arden","Vey","neutral")
        review(0)
        self.assertIsNone(db.caravans.find_one())
        _set_relation("Arden","Vey","ally")
        review(0)
        trip = db.caravans.find_one({"origin":"p5","destination":"p6"})
        self.assertTrue(trip["automatic"])
        self.assertEqual(trip["amount"],9)
        self.assertFalse(db.trade_offers.find_one())
        self.assertEqual(db.houses.find_one({"name":"Vey"})["treasury"],500-trip["deal_gold"])
        review(7)
        self.assertEqual(len(list(db.caravans.find())),1)
