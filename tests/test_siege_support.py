from unittest.mock import patch
from tests.test_operations import OperationFixture
from game import operations as ops, field_command as field, military
from game.storage import db


class SiegeSupport(OperationFixture):
    def siege(self,count=10):
        db.province_details.update_one({"id":self.c},{"walls":1,"siege":dict(
            army="ally",attacker="Fallow",weeks=0,hunger=0)})
        db.unit_movements.insert_one(dict(army_id="ally",owner_house="Fallow",target_house="Rowan",
            status="moving",besieging=True,attack=True,unit_id="militia",count=count,
            origin_province_id=self.b,current_province_id=self.c,destination_province_id=self.c,
            route=[self.b,self.a,self.c],route_step=2,movement_banked=0))
        db.army_supply.insert_one(dict(_id="ally",stores={"Food":5000}))

    def rally(self):
        self.assertTrue(ops.dispatch(self.op,self.houses["Dusk"],self.a,{"militia":100},
                                     ([self.a],{}),self.graph))
        army=ops.columns(self.op,self.units)[0]
        db.army_supply.update_one({"_id":army["army_id"]},dict(stores={"Food":300}),upsert=True)
        return army

    def test_urgent_solo_column_joins_existing_siege(self):
        self.siege()
        army=self.rally()
        ops.review(7)
        self.assertEqual(ops.lookup("Dusk","Rowan")["phase"],"Advancing")
        for _ in range(10):
            group=ops.columns(self.op,self.units)
            if not group:
                break
            ops.advance(group,self.graph,self.units,set(),set(),[])
        siege=db.province_details.find_one({"id":self.c})["siege"]
        self.assertEqual(siege["members"],{"ally":"Fallow",army["army_id"]:"Dusk"})

    def test_overwhelming_ally_releases_rally(self):
        self.siege(250)
        self.rally()
        with patch.object(ops,"finish",wraps=ops.finish) as end:
            ops.review(7)
            self.assertIn("secure",end.call_args.args[2])
        self.assertFalse(ops.lookup("Dusk","Rowan"))

    def test_request_response(self):
        call=dict(request=True,owners={"Fallow"},caller="Fallow",secure=False,urgent=True)
        bonus=lambda eta,opinion,aggression:field.response_bonus(call,"Dusk",dict(
            views={"Fallow":dict(opinion=opinion)},traits=dict(aggression=aggression)),eta)
        self.assertGreater(bonus(1,50,70),bonus(3,0,40))
        self.assertEqual(bonus(30,-50,10),0)
        self.assertEqual(field.response_bonus(call,"Rowan",{},1),0)

    def test_limited_food_convoy_and_no_duplicate(self):
        self.siege()
        db.houses.update_one({"name":"Fallow"},{"owner_id":None})
        db.army_supply.update_one({"_id":"ally"},{"stores":{}})
        _,_,net,_=ops.context()
        net.plans["Dusk"]=dict(assessment=dict(towns={self.a:dict(targets={"Food":4997})}))
        request=field.siege_call(net.land[self.c],net.intel,self.units)
        self.assertTrue(request["request"])
        with patch("game.logistics.build_province_adjacency",return_value=self.graph):
            field.supply_sieges({self.c:request},net)
            field.supply_sieges({self.c:request},net)
        trips=list(db.military_freight.find({"army":"ally"}))
        self.assertEqual(len(trips),1)
        self.assertEqual(trips[0]["cargo"],{"Food":3})
        self.assertEqual(trips[0]["aid_for"],"Fallow")
        self.assertEqual(db.province_details.find_one({"id":self.a})["stockpiles"]["Food"],4997)

    def test_wait_for_supplies(self):
        self.siege()
        army=self.rally()
        db.army_supply.update_one({"_id":army["army_id"]},{"stores":{}})
        ops.review(7)
        self.assertEqual(ops.lookup("Dusk","Rowan")["phase"],"Gathering")

    def test_hostile_and_secure_targets_are_skipped(self):
        from game.war_objectives import select
        for caller in ("Third party","Fallow"):
            target=dict(id=self.c,house="Rowan",siege=dict(attacker=caller),siege_secure=caller=="Fallow")
            goal=select(["Dusk","Fallow"],["Rowan"],{self.c:target},self.graph,{},self.houses,[],None,7)
            self.assertIsNone(goal)

    def test_reinforcements_prevent_secure_classification(self):
        self.siege(250)
        _,_,net,_=ops.context()
        town=net.land[self.c]
        self.assertTrue(field.siege_call(town,net.intel,self.units)["secure"])
        net.intel.moving.append(dict(owner_house="Rowan",current_province_id=self.a,
            destination_province_id=self.c,route=[self.a,self.c]))
        call=field.siege_call(town,net.intel,self.units)
        self.assertTrue(call["urgent"])
        self.assertFalse(call["secure"])

    def test_scout_only_on_friendly_ground(self):
        self.rally()
        self.graph.update({self.a:{self.b},self.b:{self.a,self.c},self.c:{self.b}})
        db.province_details.update_one({"id":self.b},{"formations":[]})
        db.province_details.update_one({"id":self.c},{"siege":dict(army="unknown",attacker="Third party")})
        db.operations.update_one({"_id":self.op["_id"]},{"path":[self.a,self.b,self.c]})
        ops.review(7)
        op=ops.lookup("Dusk","Rowan")
        self.assertEqual(op["reason"],"Scouting siege from friendly ground")
        group=ops.columns(op,self.units)
        self.assertEqual(group[0]["destination_province_id"],self.b)
        self.assertFalse(group[0]["attack"])
        military.update_army(group[0],current_province_id=self.b,route_step=1)
        with patch.object(ops,"finish",wraps=ops.finish) as end:
            ops.review(14)
            self.assertIn("another side",end.call_args.args[2])
