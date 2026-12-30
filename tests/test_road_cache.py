"""Cached land routes must follow the current political and military situation."""
import unittest

from game.caravans import RoadNetwork
from game.customs import path
from game.world import build_weighted_distances


class RoadCacheTests(unittest.TestCase):
    def setUp(self):
        self.roads = RoadNetwork((("a",("b","c")),("b",("a","d")),
                                  ("c",("a","d")),("d",("b","c")),("e",())))
        self.towns = {k:{"house":k} for k in self.roads}

    def route(self, end="d", rules=(), wars=None, risk=None):
        return path(self.towns,self.roads,{},"a",end,"a",wars or {},rules,risk)

    def test_projected_travel_matches_terrain_and_road_progress(self):
        from game import travel
        places = {"a":{"terrain":"Forest"}, "b":{"terrain":"Plains"},
                  "c":{"terrain":"Mountains","buildings":["Dirt road"]}}
        costs = {pid:travel.cost(p) for pid,p in places.items()}
        trip = {"path":["a","b","c","legacy"], "step":1, "elapsed":2}
        self.assertEqual(travel.eta(trip,places,costs=costs),7)
        self.assertEqual(travel.eta(trip,places,costs=costs),travel.eta(trip,places))
        trip["ships"] = 1
        self.assertEqual(travel.eta(trip,places,costs=costs),2)

    def test_diplomacy_changes_between_searches(self):
        initial = self.route()
        self.assertEqual(initial,["a","b","d"])
        initial.pop()
        ban = [{"actor":"b","target":"a","kind":"transit"}]
        self.assertEqual(self.route(rules=ban),["a","c","d"])
        self.assertEqual(self.route("b",ban),["a","b"])
        self.assertEqual(self.route(wars={"a":{"b","c"}}),[])
        self.assertEqual(self.route(),["a","b","d"])
        self.assertEqual(self.route("e"),[])

    def test_route_reacts_to_current_patrol_and_siege(self):
        self.assertEqual(self.route(risk=lambda a,b: 5 if b=="b" else 0),["a","c","d"])
        self.towns["c"]["siege"] = True
        self.assertEqual(self.route(risk=lambda a,b: 5 if b=="b" else 0),["a","b","d"])
        self.towns["b"]["occupation"] = True
        self.towns["c"]["siege"] = False
        self.assertEqual(self.route(),["a","c","d"])

    def test_migration_lanes_change_and_results_are_independent(self):
        lanes = [["a","e",3]]
        result = build_weighted_distances(self.roads,{},lanes)
        result["a"]["e"] = 9
        self.assertEqual(build_weighted_distances(self.roads,{},lanes)["a"]["e"],3)
        self.assertNotIn("e",build_weighted_distances(self.roads,{})["a"])
