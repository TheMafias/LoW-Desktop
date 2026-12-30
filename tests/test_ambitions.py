import unittest
from collections import Counter
from game.ambitions import pursue, personality, revolt_review, evaluate_war
from game.strategy import TRAITS


class Ambitions(unittest.TestCase):
    def setUp(self):
        self.t = dict.fromkeys(TRAITS, 35)
        self.t.update(greed=100, patience=85)
        self.h = dict(name="A",rank="Minor lord",treasury=100,heir_name="B",allegiance=70)
        self.family = dict(ruler="1")
        self.towns = [dict(id="a")]
        self.health = dict(food=95)

    def decide(self,week,last=None):
        goals,project,archive = pursue(self.h,self.family,self.t,self.towns,{},Counter(A=20),
                                       set(),[],self.health,week*7,last)
        self.assertEqual(len(set(goals)),3)
        return dict(project=project,chronicle=archive,rank=self.h["rank"],ruler=self.family["ruler"],
                    name="Alice",ambitions=goals,turn=week*7)

    def test_goalposts_survive_reviews_and_completion(self):
        start=self.decide(1)
        self.assertEqual(start["project"]["goal"],"Build a fortune")
        self.h["treasury"]=599
        next_year=self.decide(53,start)
        self.assertEqual(next_year["project"]["target"],600)
        self.h["treasury"]=600
        done=self.decide(54,next_year)
        self.assertEqual(done["chronicle"][0]["result"],"Succeeded")
        self.assertNotEqual(done["project"]["goal"],"Build a fortune")
        self.assertEqual(len(self.decide(55,done)["chronicle"]),1)

    def test_succession_clears_personal_plan(self):
        first=self.decide(1)
        self.family["ruler"]="2"
        self.t.update(greed=0,aggression=100,ambition=90,loyalty=90)
        heir=self.decide(2,first)
        self.assertEqual(heir["chronicle"][0]["result"],"Succession")
        self.assertEqual(heir["project"]["goal"],"Expand the demesne")
        self.assertIn("Conqueror",personality(self.t))
        self.towns.append(dict(id="b"))
        self.assertEqual(self.decide(3,heir)["chronicle"][0]["result"],"Succeeded")

    def test_title_progress_does_not_award_a_title(self):
        self.t.update(ambition=100,loyalty=0,greed=0)
        first=self.decide(1)
        self.assertEqual(first["project"]["goal"],"Become warden")
        self.h["allegiance"]=85
        improved=self.decide(2,first)
        self.assertFalse(improved["chronicle"])
        self.assertEqual(improved["project"]["progress_turn"],14)
        self.h["rank"]="Warden"
        self.assertEqual(self.decide(3,improved)["chronicle"][0]["result"],"Succeeded")

    def test_rebellion_waits_for_banners_and_food(self):
        self.t.update(ambition=100,loyalty=0,courage=95)
        plan=dict(rank="Warden",traits=self.t,views={},readiness=dict(support=15,overall=82),
                  ambitions=["Lead the kingdom"],emergency=False,flags=dict(enemies=[]))
        def ready():
            return revolt_review(plan,{"name":"Crown"},31)[1]
        self.assertFalse(ready())
        plan["readiness"]["support"]=80
        self.assertTrue(ready())
        plan["emergency"]=True
        self.assertFalse(ready())

    def test_fortifications_are_recognized_when_all_complete(self):
        self.t.update(greed=5,suspicion=100,patience=100)
        first=self.decide(1)
        self.assertEqual(first["project"]["goal"],"Fortify the domain")
        self.towns[0]["walls"]=1
        self.assertEqual(self.decide(2,first)["chronicle"][0]["result"],"Succeeded")

    def test_repeat_campaign_is_less_attractive(self):
        plan=dict(traits=self.t,views={},power=100,project=dict(goal="Expand the demesne"),
                  assessment=dict(treasury=200),campaign_weeks=12,budget=dict(reserve=100),
                  opportunities=[],war_threshold=60,campaigns={})
        def rate():
            return evaluate_war(plan,"B",75,True,[{}],{"B":{"id":"b"}},{"B":set()},
                                {"B":set()},Counter(B=60),{},70)
        self.assertGreater(rate(),60)
        plan["campaigns"]["B"]=35
        self.assertLess(rate(),60)
        self.assertEqual(plan["opportunities"][-1]["decision"],"Prepare")
