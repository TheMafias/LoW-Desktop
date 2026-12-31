import unittest
from game import war_outlook as outlook, negotiation
from game.storage import db
from game.diplomacy import change,treaty
from game.warfare import front
from tests.support import GameTest


class RallyProgress(unittest.TestCase):
    def setUp(self):
        self.land={"a":{"terrain":"Plains","stockpiles":{"Food":5000}},"b":{"terrain":"Plains"}}
        self.op=dict(started=0,path=["a","b"],fraction=.8,deadline=182)
        self.group=[dict(army_id=n,owner_house=n,force={"militia":100},
                         current_province_id="a",weeks=0) for n in ("Rose","Badger")]

    def decision(self,week,attack=90,defense=110,ready=1,plan=None,stock=2,cargo=None):
        return outlook.progress(self.op,week*7,self.group,self.group[:ready],attack,defense,200,
            {"Rose":6,"Badger":stock},cargo or [],plan or {},self.land)

    def test_old_deadline_passes_then_supplies_arrive(self):
        self.assertEqual(self.decision(25),"wait")
        self.assertEqual(self.decision(26,stock=3),"wait")
        self.assertEqual(self.decision(27,stock=4),"wait")
        self.assertEqual(self.decision(28,attack=200,ready=2,stock=5),"advance")

    def test_distant_troops_make_progress_and_stalled_rally_ends(self):
        self.group[1].update(current_province_id="c",weeks=40)
        for i in range(31):
            self.group[1]["weeks"]-=1
            self.assertEqual(self.decision(i),"wait")
        self.assertEqual(self.decision(39),"abort")

    def test_freight_must_move_to_extend_wait(self):
        trip=dict(_id="t",army="Badger",cargo={"Food":100},path=["a","b"],step=0)
        self.decision(1,cargo=[trip])
        trip["elapsed"]=1
        self.assertEqual(self.decision(9,cargo=[trip]),"wait")
        self.assertEqual(self.decision(10,cargo=[trip]),"abort")

    def test_cost_and_rising_defense_shorten_wait(self):
        self.decision(1)
        self.assertEqual(self.decision(5,defense=175,plan={"budget":{"arrears":25}}),"abort")

    def test_never_advance_understrength(self):
        self.decision(1)
        self.assertEqual(self.decision(30,attack=140,defense=180,ready=2),"wait")
        self.assertEqual(self.decision(40,attack=140,defense=180,ready=2),"abort")


class OutlookIntegration(GameTest):
    def setUp(self):
        super().setUp()
        self.a,self.b=[h["name"] for h in db.houses.find() if h.get("rank")][:2]
        change(self.a,self.b,"war",0,aggressor=self.a,reason="land")
        self.pact=treaty(self.a,self.b)

    def view(self):
        return front(self.a,self.b,self.pact,7)

    def test_stage_does_not_stack_and_capital_pressure_is_directional(self):
        a,b=self.a,self.b
        cap=db.houses.find_one({"name":b})["capital_province_id"]
        key=db.operations.insert_one(dict(leader=a,enemy=b,since=0,progress=dict(viable=True)))
        self.assertEqual(self.view()["outlooks"][0]["offense"],10)
        db.operations.update_one({"_id":key},{"progress":dict(viable=True,can_win=True)})
        self.assertEqual(self.view()["outlooks"][0]["offense"],20)
        march=db.unit_movements.insert_one(dict(status="moving",army_id="arm",owner_house=a,attack=True,
            current_province_id="outside-sight",
            unit_id="militia",count=150,target_house=b,destination_province_id=cap))
        first,second=self.view()["outlooks"]
        self.assertEqual(first["offense"],25)
        self.assertFalse(second["threatened"])
        db.unit_movements.update_one({"_id":march},{"current_province_id":cap})
        first,second=self.view()["outlooks"]
        self.assertTrue(second["threatened"])
        db.province_details.update_one({"id":cap},{"siege":dict(attacker=a,army="arm")})
        first,second=self.view()["outlooks"]
        self.assertEqual(outlook.adjustment(first,{}),-30)
        self.assertEqual(outlook.adjustment(second,{}),25)
        db.army_supply.insert_one(dict(_id="arm",missed=2))
        self.assertTrue(self.view()["outlooks"][0]["supply"])

    def test_failed_attacks_and_crisis(self):
        for i in range(1,4):
            db.battles.insert_one(dict(attacker=self.a,defender=self.b,won=False,lost_a=25,lost_d=5,
                                       attacking=dict(militia=180),turn=i))
            state=self.view()["outlooks"][0]
            self.assertEqual(outlook.adjustment(state,{}),min(30,i*15))
        self.assertEqual(outlook.adjustment(state,dict(budget=dict(arrears=25))),55)
        self.assertLess(outlook.adjustment(state,dict(traits=dict(ambition=90))),30)
        change(self.a,self.b,"neutral",14)
        change(self.a,self.b,"war",21)
        self.assertEqual(front(self.a,self.b,treaty(self.a,self.b),28)["outlooks"][0]["failures"],0)

    def test_margins_use_opposite_sides(self):
        v=self.view()
        a,b=self.a,self.b
        before=[negotiation.margin(v,{},n,self.pact,reverse=r) for r,n in enumerate((b,a))]
        v["outlooks"][0].update(blocked=True,supply=True)
        v["outlooks"][1].update(offense=25)
        self.assertAlmostEqual(negotiation.margin(v,{},b,self.pact)-before[0],35)
        self.assertAlmostEqual(negotiation.margin(v,{},a,self.pact,reverse=True)-before[1],-25)
