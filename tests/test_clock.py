"""Clock tests run in a fresh, disposable Three Marches campaign."""
from datetime import date
import re
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from game.calendar import EPOCH, SPEEDS, clock_state, schedule, day_label, weather
from game.storage import db


class ClockTests(unittest.TestCase):
    def setUp(self):
        from legacy_marches import legacy_map
        legacy_map(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(db.close)
        app, ticket = create_app(directory.name)
        app.config.update(TESTING=True, WINDOW_HOST="localhost")
        self.games = app.extensions["campaigns"]
        self.games.new("Time", "marches", "rowan", "standard")
        self.client = app.test_client()
        self.client.get(ticket, follow_redirects=True)
        self.visit()

    def visit(self, url="/map"):
        page = self.client.get(url)
        self.token = re.search(rb'data-view="([a-f0-9]+)"', page.data)[1].decode()
        return page

    def request(self, action="week", **fields):
        return self.client.post("/api/clock/" + action, json={
            "view": self.token, "campaign": self.games.active,
            "turn": db.campaign.find_one()["turn"], **fields,
        })

    def advance(self):
        response = self.request()
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def test_wage_tiers_round_once_per_house(self):
        from game.treasury import payroll
        house = {"name":"Rowan"}
        def bill(**force):
            return payroll(house, {"Rowan":force})["due"]
        self.assertEqual(bill(), 0)
        self.assertEqual(bill(militia=100), 1)
        self.assertEqual(bill(house_footman=100), 4)
        self.assertEqual(bill(house_knight=100), 8)
        self.assertEqual(bill(militia=32, house_archer=15, trebuchet=1), 1)
        self.assertEqual(bill(militia=33, house_archer=15, trebuchet=1), 2)
        house["wage_balance"] = 225
        self.assertEqual(bill(militia=50), 3)

    def test_wages_follow_house_and_carry_unpaid_balances(self):
        from game.conflicts import forces
        from game.treasury import pay_soldiers, post_gold, statement
        house = db.houses.find_one({"id":"rowan"})
        name = house["name"]
        troops = forces([
            dict(house=name, units={"militia":100}, units_state=[{"count":1}]),
            dict(house="Other", foreign_units=[dict(owner_house=name, unit_id="ram", count=50)])
        ], [dict(owner_house=name, unit_id="house_archer", count=100)])
        db.houses.update_one({"id":"rowan"}, {"treasury":1})
        house["treasury"] = 1
        self.assertEqual(pay_soldiers(house, troops, 7), 1)
        saved = db.houses.find_one({"id":"rowan"})
        self.assertEqual((saved["treasury"], saved["wage_balance"]), (0,600))
        post_gold(saved, 16, "Sale", 14)
        self.assertEqual(pay_soldiers(saved, troops, 14), 13)
        self.assertEqual((saved["treasury"], saved["wage_balance"]), (3,0))
        self.assertEqual(statement([saved], [], {"turn":14})["spent"], 14)

    def test_desertion_is_proportional_across_postings(self):
        from game.payroll import desertions
        from game.conflicts import forces
        from game.formations import roster
        h = db.houses.find_one({"id":"rowan"})
        for p in db.province_details.find({"house":"Rowan"}):
            db.province_details.update_one({"id":p["id"]},{"units":{}})
        key = {"id":h["capital_province_id"]}
        town = db.province_details.find_one(key)
        db.province_details.update_one(key,dict(units={"militia":200},
            formations=[dict(id="army",owner_house="Rowan",force={"militia":100})]))
        host = db.province_details.find_one({"house":"Arden"})
        db.province_details.update_one({"id":host["id"]},dict(foreign_units=[
            dict(owner_house="Rowan",unit_id="house_archer",count=100)]))
        db.unit_movements.insert_one(dict(status="moving",owner_house="Rowan",unit_id="ram",
                                          count=100,recruit_towns=[town["id"]]*100))
        self.assertEqual(desertions(h, forces()["Rowan"], 0, 4), 0)
        self.assertEqual(desertions(h, forces()["Rowan"], 2, 4), 10)
        self.assertEqual(sum(forces()["Rowan"].values()),390)
        saved = db.province_details.find_one(key)
        self.assertEqual(saved["population"],town["population"])
        armies,free = roster(saved,"Rowan")
        self.assertEqual(armies[0]["force"]["militia"]+free["militia"],195)
        march = db.unit_movements.find_one({"status":"moving"})
        self.assertEqual(len(march["recruit_towns"]),march["count"])

    def test_drawdown_protects_guard_and_returns_residents(self):
        from game.payroll import demobilize
        h = db.houses.find_one({"id":"arden"})
        key = {"id":h["capital_province_id"]}
        town = db.province_details.find_one(key)
        db.province_details.update_one(key,{"units":{"militia":300,"house_archer":150}})
        budget = dict(reserve=600, wages=6, income=7)
        self.assertEqual(demobilize(h,budget,7),0)
        budget["income"] = 3
        self.assertEqual(demobilize(h,budget,7),100)
        h = db.houses.find_one({"id":"arden"})
        self.assertEqual(demobilize(h,budget,14),0)
        self.assertEqual(demobilize(h,budget,35),50)
        saved = db.province_details.find_one(key)
        self.assertEqual(saved["population"],town["population"]+150)
        self.assertEqual(saved["units"],{"militia":300})

    def test_payroll_precedes_discretionary_trade(self):
        from game.planning import budget
        from game.trade_terms import finance
        from game.treasury import post_gold
        h = db.houses.find_one({"id":"arden"})
        towns = list(db.province_details.find({"house":h["name"]}))
        for town in towns:
            town["tax_rate"] = 0
            db.province_details.update_one({"id":town["id"]},{"units":{"house_archer":100}})
        post_gold(h, 240, "Sold Food", 364)
        post_gold(h, -60, "Bought Planks", 371)
        row = budget({h["name"]:h},{h["name"]:towns},371)[h["id"]]
        self.assertEqual(row["income"], 5)
        self.assertEqual(row["payroll_reserve"], 26*row["wages"])
        h["treasury"] = row["reserve"]+4
        self.assertEqual(finance(h,{"budget":row},371,[],{})["available"],4)

    def test_payroll_warning_and_expiring_sales(self):
        from game.payroll import funding_weeks
        h = dict(name="Rowan",treasury=90)
        bill = dict(wages=12, arrears=0)
        self.assertEqual(funding_weeks(h,bill,2,0,[],0),9)
        deal = dict(sender="Rowan",receiver="Arden",started=0,duration=2,next_due=7,gold=5)
        self.assertEqual(funding_weeks(h,bill,2,0,[deal],0),9)
        h["treasury"] = 95
        self.assertEqual(funding_weeks(h,bill,2,0,[deal],0),10)
        db.houses.update_one({"id":"rowan"},{"treasury":0})
        for p in db.province_details.find({"house":"Rowan"}):
            db.province_details.update_one({"id":p["id"]},{"tax_rate":0,"units":{"militia":100}})
        self.assertIn(b"Payroll at risk",self.visit().data)
        self.visit()
        alerts = db.bulletin.find_one({"id":"realm"})["events"]
        self.assertEqual(sum(e.get("problem")=="payroll-rowan" for e in alerts),1)
        db.houses.update_one({"id":"rowan"},{"treasury":500})
        self.assertNotIn(b"Payroll at risk",self.visit().data)

    def test_payroll_tax_and_border_reserve(self):
        from game.payroll import review_payroll, defend_reserve, demobilize
        h = db.houses.find_one({"id":"arden"})
        pid = h["capital_province_id"]
        town = db.province_details.find_one({"id":pid})
        town.update(stability=65,tax_rate=32)
        budget = dict(wages=30,income=10,arrears=0,reserve=550,payroll_reserve=360)
        plan = dict(budget=budget,assessment=dict(towns={pid:dict(guard=dict(hostile=True,target=300))}))
        defend_reserve(plan,[town],h)
        self.assertEqual((budget["reserve"],budget["guards"][pid]),(790,400))
        calls = []
        def issue(t,action,tax_rate):
            calls.append((action,tax_rate))
            return True
        self.assertTrue(review_payroll(h,plan,[town],91,issue))
        self.assertTrue(budget["seek_sales"])
        self.assertFalse(review_payroll(h,plan,[town],98,issue))
        self.assertEqual(calls,[("set_tax_rate",35)])
        db.province_details.update_one({"id":pid},{"units":{"militia":500}})
        self.assertEqual(demobilize(h,budget,98),0)
        self.assertEqual(demobilize(h,budget,119),100)
        self.assertEqual(demobilize(h,budget,147),0)

    def test_weekly_fractional_taxes(self):
        from game.treasury import weekly_tax,installments
        for year in range(1000,1010):
            p=dict(tax_rate=25,stability=50)
            total=0
            for _ in range(installments(year)):
                _,amount,p["tax_carry"]=weekly_tax(p,400,0,year)
                total+=amount
            self.assertEqual(total,10)

    def test_dates_and_schedule(self):
        self.assertEqual(clock_state(0)["date"], "Week 1 · 1000")
        start = 0
        for expected in ("Spring","Summer","Autumn","Winter"):
            label, week, length, temperature = weather(start)
            self.assertEqual((label,week),(expected,1))
            self.assertTrue(9 <= length <= 21)
            start += length*7
        feb = (date(1004,2,28)-EPOCH).days
        self.assertEqual(clock_state(feb+1)["date"], "Week 9 · 1004")
        self.assertNotIn("population",schedule(feb+1))
        self.assertIn("population",schedule(feb+2))
        self.assertIn("trade",schedule(13))
        self.assertIn("trade",schedule(7))
        self.assertEqual(len(SPEEDS),5)
        self.assertEqual(sorted(SPEEDS,reverse=True),list(SPEEDS))

    def test_clock_ownership_and_restore(self):
        self.assertEqual(self.request("speed",speed=6).status_code,400)
        self.assertEqual(self.request("speed",speed=5).status_code,200)
        self.games.save("quick")
        self.assertEqual(self.advance()["date"], "Week 2 · 1000")
        self.assertEqual(self.request(turn=0).status_code,409)
        self.assertEqual(self.request(campaign="other").status_code,409)
        self.client.get("/menu/load")
        self.assertEqual(self.request().status_code,409)
        self.client.post("/campaign/load", data={"id":self.games.active,"slot":"quick"})
        self.assertEqual(self.request().status_code,409)
        self.assertEqual(db.campaign.find_one()["turn"],0)
        self.assertIn(b'data-speed="5"',self.visit().data)
        self.client.get("/map/editor")
        self.assertEqual(self.request().status_code,409)

    def test_month_and_annual_report(self):
        db.campaign.update_one({}, {"turn":30})
        result = self.advance()
        self.assertEqual(result["date"], "Week 6 · 1000")
        self.assertIn("population",result["steps"])
        self.assertIn("tax",result["steps"])
        self.assertGreater(db.houses.find_one({"id":"rowan"})["treasury"],500)
        db.campaign.update_one({}, {"turn":364})
        result = self.advance()
        self.assertIn("tax",result["steps"])
        house = db.houses.find_one({"id":"rowan"})
        self.assertGreater(house["treasury"],500)
        self.assertIn("tax",self.advance()["steps"])
        self.assertGreater(db.houses.find_one({"id":"rowan"})["treasury"],house["treasury"])
        self.assertTrue(result["pause"])
        self.assertEqual(result["date"], "Week 1 · 1001")
        self.assertEqual(db.annual_reports.find_one()["year"],1000)
        self.assertIn(b"1000 closed",self.client.get("/admin/ticks/log").data)

    def test_building_finishes_and_pauses(self):
        province = db.province_details.find_one({"id":"p4"})
        states = province["buildings_state"] + [{"name":"Tier 1 Mine","status":"construction"}]
        db.province_details.update_one({"id":"p4"},{"buildings_state":states})
        for remaining in (2,1):
            self.advance()
            record = db.province_details.find_one({"id":"p4"})
            self.assertEqual(record["buildings_state"][-1]["remaining_ticks"],remaining)
        result = self.advance()
        self.assertTrue(result["pause"])
        self.assertEqual(self.games.saves(self.games.active)[0]["turn"],21)
        self.assertEqual(db.province_details.find_one({"id":"p4"})["buildings_state"][-1]["status"],"finished")

    def test_weekly_and_pause_option(self):
        self.games.configure(auto_pause=False)
        db.province_details.update_one({"id":"p4"},{"units_state":[{"unit_id":"militia","count":2,"remaining_ticks":1}]})
        self.visit("/province/p4")
        result = self.advance()
        self.assertFalse(result["pause"])
        self.assertTrue(result["notices"])
        for _ in range(6):
            self.advance()
        self.assertEqual(self.games.saves(self.games.active)[0]["turn"],49)
        self.assertIsNotNone(db.trade_routes.find_one())
        self.assertTrue(self.client.get("/province/p4",headers={"X-Clock-View":self.token}).status_code==200)
        self.assertEqual(self.advance()["turn"],56)

    def test_failed_day_does_not_advance(self):
        with patch("game.engine.run_resource_tick",side_effect=ValueError("test")),self.assertLogs(level="ERROR"):
            self.assertEqual(self.request().status_code,500)
        self.assertEqual(db.campaign.find_one()["turn"],0)
        self.assertIsNone(db.season_history.find_one())
        self.assertFalse(self.games.saves(self.games.active))

    def test_stables_supply_mounts_and_real_shortages_pause(self):
        start = db.province_details.find_one({"id":"p4"})["stockpiles"]["Mounts"]
        self.advance()
        self.assertGreater(db.province_details.find_one({"id":"p4"})["stockpiles"]["Mounts"],start)
        db.province_details.update_one({"id":"p4"},{"stockpiles":{"Food":1},"buildings":[],"buildings_state":[]})
        state = self.advance()
        self.assertTrue(state["pause"])
        self.assertIn("Redhaven ran out of food",state["notices"])

    def test_full_calendar_year(self):
        self.games.configure(autosave=False)
        months = 0
        taxes = 0
        for _ in range(53):
            result = self.advance()
            months += int("population" in result["steps"])
            taxes += int("tax" in result["steps"])
        self.assertEqual(months, 12)
        self.assertEqual(taxes, 53)
        self.assertEqual(len(list(db.trade_tick_jobs.find())), 53)
        self.assertEqual(result["date"],"Week 1 · 1001")
        self.assertEqual(len(list(db.annual_reports.find())),1)
        for province in db.province_details.find():
            self.assertGreater(province["stockpiles"]["Mounts"],0)
            self.assertEqual(len(province["accounts"]), 12)
            self.assertEqual(province["accounts"][0]["date"], "1001")

    def test_off_cycle_save_and_yearly_statement(self):
        from game.treasury import statement, post_gold
        key = {"id":"rowan"}
        db.campaign.update_one({}, {"turn":30})
        house = db.houses.find_one(key)
        post_gold(house, -25, "January expense")
        self.assertEqual(self.advance()["turn"], 37)
        info = db.campaign.find_one()
        result = statement([house], [], info)
        self.assertEqual(result["spent"], 25 + 1)
        self.assertEqual(result["next_collection"], day_label(44))
        self.assertGreater(result["paid"], 0)
        db.campaign.update_one({}, {"turn":359})
        self.assertIn("tax", self.advance()["steps"])
        house = db.houses.find_one(key)
        for _ in range(5):
            self.assertIn("tax", self.advance()["steps"])
        result = statement([house], [], db.campaign.find_one())
        self.assertGreater(result["paid"], 0)
        self.assertEqual(result["spent"], 6)  # Six weekly payrolls since the year changed.
        self.assertEqual(result["net"],db.houses.find_one(key)["treasury"]-house["treasury"]+house["last_income"]-1)
        self.assertEqual([e["amount"] for e in result["previous"]], [-1, -25])

    def test_manual_year_boundary(self):
        db.campaign.update_one({}, {"turn":364})
        self.client.post("/admin/ticks", data={"ticks":["prosperity"]})
        self.assertEqual(db.campaign.find_one()["turn"],371)
        self.assertEqual(db.annual_reports.find_one()["year"],1000)
        self.assertGreater(db.houses.find_one({"id":"rowan"})["last_income"],0)
