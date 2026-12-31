import unittest
from game.negotiation import agreement, margin
from tests.support import GameTest
from game.storage import db


class NegotiationTests(unittest.TestCase):
    def setUp(self):
        self.view = dict(strength=100, enemy_strength=100, weeks=6, score=0,
                         own=0, enemy=0)
        self.revolt = dict(reason="revolt", aggressor="Dusk")

    def test_revolt_survives_six_weeks(self):
        for score in (0, 35):
            view = dict(self.view, score=score)
            rebel = margin(view, {}, "Rowan", self.revolt)
            crown = margin(view, {}, "Dusk", self.revolt, reverse=True)
            self.assertLess(rebel, 0)
            self.assertIsNone(agreement(rebel, crown, 500, 500))

    def test_personality_and_opinion_change_decision(self):
        view = dict(self.view, own=31, enemy=31)
        def sign(pride=50, opinion=0):
            plan = dict(traits=dict(pride=pride), views={"B": dict(opinion=opinion)})
            return margin(view, plan, "B", {}) >= 0
        self.assertTrue(sign(pride=10))
        self.assertFalse(sign(pride=90))
        self.assertTrue(sign(opinion=60))
        self.assertFalse(sign(opinion=-60))

    def test_score_changes_both_sides(self):
        view = dict(self.view, score=40)
        self.assertLess(margin(view, {}, "B", {}), 0)
        self.assertGreater(margin(view, {}, "A", {}, reverse=True), 0)

    def test_crisis_and_heavy_losses(self):
        early = dict(self.view, weeks=1, own=0, enemy=0)
        self.assertGreater(margin(early, dict(emergency=True), "B", {}), 0)
        late = dict(self.view, weeks=34, own=100, enemy=100)
        self.assertGreater(margin(late, {}, "Rowan", self.revolt), 0)

    def test_time_alone_never_changes_willingness(self):
        for reverse,opponent in [(False,"Rowan"),(True,"Dusk")]:
            for exhaustion in (0,30,100):
                view=dict(self.view,own=exhaustion,enemy=exhaustion)
                initial=margin(view,{},opponent,self.revolt,reverse=reverse)
                for weeks in (22,32,33,60,520):
                    self.assertEqual(margin(dict(view,weeks=weeks),{},opponent,self.revolt,
                                            reverse=reverse),initial)

    def test_reparations_require_consent_and_funds(self):
        self.assertEqual(agreement(1, 5, 0, 0), 0)
        self.assertEqual(agreement(-10, 15, 0, 50), 50)
        self.assertEqual(agreement(15, -10, 50, 0), -50)
        self.assertIsNone(agreement(-10, 9, 0, 500))
        self.assertIsNone(agreement(-10, 15, 0, 49))


class PeaceIntegration(GameTest):
    def test_council_rejects_idle_peace_then_accepts_after_losses(self):
        from game.diplomacy import change, treaty
        from game.rivals import run_council
        from game.player import PLAYER_ID
        houses = list(db.houses.find())
        a = next(h["name"] for h in houses if h.get("owner_id")==PLAYER_ID)
        b = next(h["name"] for h in houses if h["name"]!=a)
        change(a,b,"war",0,aggressor=a,reason="land")
        from game.warfare import front
        for turn in (7,420):
            view=front(a,b,treaty(a,b),turn)
            self.assertEqual((view["score"],view["own"],view["enemy"]),(0,0,0))
            self.assertEqual(view["weeks"],turn//7)
            db.house_relations.update_one({"house":a,"target_house":b},{"peace_by":a})
            run_council(turn,replies=True)
            self.assertEqual(treaty(a,b)["relation"],"war")
        db.battles.insert_one(dict(attacker=a,defender=b,lost_a=100,lost_d=1600,won=True,turn=427))
        view=front(a,b,treaty(a,b),427)
        self.assertEqual((view["score"],view["own"],view["enemy"]),(40,4,64))
        db.house_relations.update_one({"house":a,"target_house":b},{"peace_by":a})
        run_council(455,replies=True)
        self.assertEqual(treaty(a,b)["relation"],"neutral")

    def test_occupation_exhaustion_tracks_current_control(self):
        from game.diplomacy import change,treaty
        from game.warfare import front
        a,b=[h["name"] for h in db.houses.find() if h.get("rank")][:2]
        change(a,b,"war",0,aggressor=a,reason="land")
        town=db.province_details.find_one({"house":b,"is_sea":{"$ne":True}})
        db.province_details.update_one({"id":town["id"]},dict(house=a,occupation=dict(original=b,weeks=1)))
        for turn in (7,700):
            view=front(a,b,treaty(a,b),turn)
            self.assertEqual((view["score"],view["own"],view["enemy"]),(25,0,12))
        db.province_details.update_one({"id":town["id"]},dict(house=b,occupation=None))
        self.assertEqual(front(a,b,treaty(a,b),707)["enemy"],0)
