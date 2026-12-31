from tests.support import GameTest
from game import war_objectives as goals
from game.diplomacy import declare_war, treaty, change
from game.fealty import Realm
from game.storage import db
from game.player import PLAYER_ID


class WarObjectives(GameTest):
    scenario="two_mass"

    def setUp(self):
        super().setUp()
        realm=Realm(0)
        self.king=realm.king
        declare_war(realm.by_name["Dusk"],self.king,0,"revolt")
        self.realm=Realm(0)
        self.land={p["id"]:p for p in self.realm.towns}
        self.target=next(i for i,p in self.land.items() if p["house"]=="Rowan")
        self.home=next(i for i,p in self.land.items() if p["house"]=="Fallow")
        self.url="/api/wars/"+self.king["id"]
        self.choose("Dusk")

    def choose(self,member):
        db.houses.update_many({"owner_id":PLAYER_ID},{"owner_id":None})
        db.houses.update_one({"name":member},{"owner_id":PLAYER_ID})

    def post(self,value,since="0"):
        return self.client.post(self.url,data={"order":"objective","since":since,"objective":value}).get_json()

    def join(self):
        r=self.realm
        r.call(r.by_name["Dusk"],r.by_name["Fallow"],self.king,{})
        r.answer(r.by_name["Fallow"],True)

    def coordinate(self,plan):
        houses=Realm(7).by_name
        return goals.coordinate(7,houses,{"Fallow":plan},self.land,
                                {self.home:[self.target]},[])

    def test_leader_and_ally_panels(self):
        self.assertNotIn("retry",self.post("Capture|"+self.target))
        self.join()
        self.assertEqual(treaty("Dusk","Rowan")["campaign_goal"]["target"],self.target)
        view=self.client.get("/api/realm?panel=diplomacy")
        self.assertIn(b"Share priority",view.data)
        self.choose("Fallow")
        view=self.client.get("/api/realm?panel=diplomacy")
        self.assertIn(b"Shared objective",view.data)
        self.assertNotIn(b"Share priority",view.data)
        self.assertTrue(self.post("")["retry"])
        self.assertIsNotNone(treaty("Dusk","Rowan")["campaign_goal"])

    def test_invalid_stale_and_clear(self):
        for invalid in ("Defend|"+self.target,"Capture|"+self.home,"Capture|unknown"):
            self.assertTrue(self.post(invalid)["retry"])
        self.assertTrue(self.post("Capture|"+self.target,"-7")["retry"])
        self.post("Capture|"+self.target)
        self.post("")
        self.assertIsNone(treaty("Dusk","Rowan")["campaign_goal"])
        self.post("Capture|"+self.target)
        change("Dusk","Rowan","neutral",7)
        self.assertIsNone(treaty("Dusk","Rowan")["campaign_goal"])

    def test_independent_decisions_and_completed_target(self):
        self.join()
        self.post("Capture|"+self.target)
        scores,_,reviews=self.coordinate({"views":{"Dusk":{"trust":90}}})
        self.assertGreater(scores["Fallow"][self.target],0)
        goals.report_orders(reviews,{"Fallow"})
        self.assertEqual(treaty("Dusk","Rowan")["campaign_goal"]["replies"]["Fallow"],"No viable attack this week")
        scores,_,reviews=self.coordinate({"emergency":True})
        self.assertFalse(scores["Fallow"])
        self.land[self.target]["house"]="Dusk"
        self.coordinate({})
        self.assertIsNone(treaty("Dusk","Rowan")["campaign_goal"])

    def test_defense(self):
        self.join()
        self.post("Defend|"+self.home)
        scores,guards,_=self.coordinate({})
        self.assertIn(self.home,guards["Fallow"])
        self.assertGreater(scores["Fallow"][self.target],0)
        reports={self.home:{"guard":dict(target=200,shortage=0,pending=0)}}
        goals.reinforce(reports,guards["Fallow"],self.land)
        self.assertEqual(reports[self.home]["guard"]["target"],250)

    def test_leader_reconsiders_unsupported_capture(self):
        alternate=next(i for i,p in self.land.items() if p["house"]=="Rowan" and i!=self.target)
        towns={i:dict(self.land[i],buildings=[],buildings_state=[],units={}) for i in (alternate,self.target)}
        old=dict(kind="Capture",target=self.target,turn=0)
        moving=[dict(owner_house="Rose",target_house="Rowan",destination_province_id=alternate,attack=True)]
        args=(["Dusk","Rose"],["Rowan"],towns,{}, {},{},moving,old)
        self.assertEqual(goals.select(*args,7)["target"],self.target)
        self.assertEqual(goals.select(*args,14)["target"],alternate)

    def test_oath_and_emergency(self):
        plan={"views":{"Dusk":{"trust":15}}}
        self.assertEqual(goals.response(plan,"Dusk",False,10)[0],0)
        self.assertGreater(goals.response(plan,"Dusk",False,90)[0],0)
        plan["emergency"]=True
        self.assertEqual(goals.response(plan,"Dusk",False,90)[0],0)
