from random import Random
import unittest

from game import customs, travel
from game.caravans import RoadNetwork

HOUSES = ("Ash", "Birch", "Cedar", "Dale", "Elm")


def country(rng):
    """A random map with wars, sieges, occupations, armies and closed borders."""
    towns = [f"p{i}" for i in range(rng.randint(8, 40))]
    graph = {pid: set() for pid in towns}
    for i, pid in enumerate(towns):
        for other in rng.sample(towns, 2) + towns[max(0, i-1):i]:
            if other != pid and rng.random() < .8:
                graph[pid].add(other)
                graph[other].add(pid)
    places = {}
    for pid in towns:
        place = places[pid] = dict(id=pid, house=rng.choice(HOUSES),
                                   terrain=rng.choice(("Plains", "Forest", "Hills", "Mountains")))
        if rng.random() < .3:
            place["buildings_state"] = [dict(name="Dirt road", status="finished")]
        if rng.random() < .08:
            place["siege"] = {"house": rng.choice(HOUSES)}
        if rng.random() < .1:
            place["occupation"] = {"original": rng.choice(HOUSES)}
        if rng.random() < .15:
            place["foreign_units"] = [dict(owner_house=rng.choice(HOUSES), count=5)]
        if rng.random() < .15:
            place["commercial"] = {"transit": False, "exceptions": {rng.choice(HOUSES): {"transit": True}}}
    wars = {}
    for _ in range(rng.randint(0, 3)):
        a, b = rng.sample(HOUSES, 2)
        wars.setdefault(a, set()).add(b)
        wars.setdefault(b, set()).add(a)
    rules = [dict(actor=a, target=b, kind="transit", good="")
             for a, b in (rng.sample(HOUSES, 2) for _ in range(rng.randint(0, 3)))]
    return places, graph, wars, rules


class RoadSearch(unittest.TestCase):
    def test_network_finds_the_same_routes_as_plain_borders(self):
        found = blocked = 0
        for seed in range(150):
            rng = Random(seed)
            places, graph, wars, rules = country(rng)
            network = RoadNetwork(tuple((pid, tuple(sorted(n))) for pid, n in graph.items()),
                                  ((pid, travel.cost(p)) for pid, p in places.items()))
            sea = dict.fromkeys(places, False)
            for _ in range(12):
                start, end = rng.sample(sorted(places), 2)
                args = sea, start, end, places[start]["house"], wars, rules
                expected = customs.path(places, graph, *args)
                with self.subTest(seed=seed, start=start, end=end):
                    self.assertEqual(customs.path(places, network, *args), expected)
                found += bool(expected)
                blocked += not expected
        self.assertGreater(found, 300)
        self.assertGreater(blocked, 100)
