"""Correctness checks for the simulation's per-tick optimizations."""
import random
import unittest
from types import SimpleNamespace

from game import caravans, customs, maritime_ai, travel
from game.storage import Store, current_store, tick_cache, tick_snapshots
from game.visibility import Intelligence


class TickViews(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.open(":memory:")
        self.addCleanup(self.store.close)
        self.addCleanup(current_store.reset, current_store.set(self.store))

    def test_snapshot_replacement_and_index_invalidation(self):
        table = self.store.towns
        table.insert_one(dict(_id="one", house="A", stores={"food":20}))
        with tick_snapshots():
            old = table.read(house="A")
            self.assertEqual(table.indexed(house="A"), (old,))
            memo = tick_cache("food", "towns")
            memo["amount"] = 20
            self.store.other.insert_one({})
            self.assertIs(memo, tick_cache("food", "towns"))
            fresh = {"food":12}
            table.update_one({"_id":"one"}, dict(house="B",stores=fresh))
            fresh["food"] = 1
            self.assertFalse(tick_cache("food", "towns"))
            self.assertEqual(old["stores"]["food"],20)
            self.assertIsNone(table.read(house="A"))
            self.assertEqual(table.read(house="B")["stores"]["food"],12)
            table.insert_one(dict(_id="two",house="B"))
            self.assertEqual([r["_id"] for r in table.indexed(house="B")],["one","two"])
            table.update_batch({"two":dict(house="C")})
            self.assertEqual(table.read(house="C")["_id"],"two")
            table.delete_one({"_id":"two"})
            self.assertFalse(table.indexed(house="C"))
        with tick_snapshots():
            self.assertFalse(tick_cache("food","towns"))

    def test_batch_taxes_and_payroll_match_immediate_writes(self):
        from game.treasury import post_gold, pay_soldiers, save_books
        for name in ("direct","batch"):
            self.store.houses.insert_one(dict(_id=name,id=name,name=name,treasury=20,wage_balance=250))
        with self.store.transaction(), tick_snapshots():
            for name in ("direct","batch"):
                house=self.store.houses.find_one({"id":name})
                books,balances=({}, {}) if name=="batch" else (None,None)
                post_gold(house,7,"Taxes",7,receipts=[dict(pid="a",paid=7)],books=books,balances=balances)
                post_gold(house,-3,"Dues",7,books=books,balances=balances)
                pay_soldiers(house,{name:{"militia":10}},7,books=books,balances=balances)
                if balances is not None:
                    self.assertEqual(self.store.houses.read(id=name)["treasury"],20)
                    self.store.houses.update_batch(balances,take_ownership=True)
                    save_books(books)
            for table in (self.store.houses,self.store.gold_books):
                a,b=table.snapshot()
                def values(row):
                    return {k:v for k,v in row.items() if k not in ("id","_id","name")}
                self.assertEqual(values(a),values(b))

    def test_memo_resets_after_any_dependency_write(self):
        with tick_snapshots():
            def cache():
                return tick_cache("front","armies","towns")
            cache()["result"]=10
            self.store.armies.insert_one(dict(_id="A",units=100))
            self.assertFalse(cache())
            cache()["result"]=20
            self.store.armies.update_one({"_id":"A"},dict(units=90))
            self.assertFalse(cache())
            cache()["result"]=30
            self.store.towns.insert_one(dict(_id="B"))
            self.assertFalse(cache())

    def test_fleet_changes_persist_and_invalidate_reservations(self):
        from game import naval, merchant_fleets
        ship = naval.MERCHANTS[0]
        self.store.province_details.insert_one(dict(id="p",house="A"))
        self.store.merchant_fleets.insert_one(dict(_id="f",home="p",owner="A",ships={ship:1}))
        with tick_snapshots():
            old = merchant_fleets.fleets()[0]
            busy = naval.reservations()
            busy["p"] += 10
            self.assertEqual(naval.reservations()["p"],1)
            merchant_fleets.save(dict(old, ships={ship:3}))
            self.assertEqual(old["ships"][ship],1)
            self.assertEqual(naval.reservations()["p"],3)
            self.store.province_details.update_one({"id":"p"},{"house":"B"})
            self.assertEqual(naval.reservations()["p"],0)
        self.assertEqual(self.store.merchant_fleets.find_one({"_id":"f"})["ships"][ship],3)

    def test_access_changes_within_week(self):
        from game.world import military_relation
        with tick_snapshots():
            self.assertEqual(military_relation("A","B"),"neutral")
            self.store.passages.insert_one(dict(guest="A",host="B"))
            self.assertEqual(military_relation("A","B"),"ally")
            self.assertEqual(military_relation("B","A"),"neutral")
            self.store.house_relations.insert_one(dict(house="B",target_house="A",relation="war"))
            self.assertEqual(military_relation("A","B"),"war")

    def test_index_survives_nonkey_updates_and_moves(self):
        for n in range(4):
            self.store.teams.insert_one(dict(_id=str(n),name="A",value=n))
        with tick_snapshots():
            table=self.store.teams
            self.assertEqual(len(table.indexed(name="A")),4)
            table.update_one({"_id":"1"},{"value":9})
            table.update_one({"_id":"2"},{"name":"B"})
            self.assertEqual([r["value"] for r in table.indexed(name="A")],[0,9,3])
            self.assertEqual(table.read(name="B")["value"],2)

    def test_directional_trade_rules_match_raw_rules(self):
        rules=[dict(kind=k,actor=a,target=b,good="Food") for k,a,b in
               [("imports","A","B"),("exports","C","B"),("embargo","A","C"),("transit","D","A")]]
        indexed=customs.TradeRules(rules)
        for a in "ABCD":
            for b in "ABCD":
                for g in ("Food","Wood"):
                    args=(dict(house=a),dict(house=b),g)
                    self.assertEqual(customs.direct(*args,rules),customs.direct(*args,indexed))

    def test_forecast_reuse_requires_same_access_and_no_raiders(self):
        net = SimpleNamespace(borders={})
        land = {"a":dict(house="A"), "b":dict(house="B")}
        graph = caravans.RoadNetwork((("a",("b",)),("b",("a",))))
        wars = {None:[]}
        def view():
            return caravans.forecast_routes(land,graph,{},net,wars)
        with caravans.weekly_roads():
            first = view()
            self.assertIs(view(),first)
            land["b"]["commercial"]={"transit":False}
            self.assertIsNot(view(),first)
            second=view()
            wars["A"]={"B"}
            self.assertIsNot(view(),second)
            net.borders["a"]=True
            self.assertIsNot(view(),view())

    def test_traffic_keeps_foreign_future_legs_private(self):
        land={i:dict(house=i) for i in "abcd"}
        intel=Intelligence(land,{"b":{"a"}},[],wars=[])
        trips=[dict(sender="d",path=list("abcd"),step=0)]
        self.assertEqual(dict(intel.traffic("b",trips)),{"b":1})
        self.assertEqual(dict(intel.traffic("c",trips)),{})
        self.assertEqual(dict(intel.traffic("d",trips)),dict(b=1,c=1,d=1))


class Investment(unittest.TestCase):
    def test_review_once_per_four_weeks(self):
        phases=set()
        for n in ("Stag","Badger","Rose","Dusk","Rowan","Fallow"):
            weeks=[w for w in range(16) if maritime_ai.review_due(n,w*7)]
            self.assertEqual(weeks,list(range(weeks[0],16,4)))
            phases.add(weeks[0])
        self.assertGreater(len(phases),1)

    def test_market_travel_matches_individual_searches(self):
        rng=random.Random(896)
        for _ in range(20):
            towns={i:dict(house=rng.choice("ABCD"),terrain=rng.choice(["Forest","Mountains","Plains"]),
                          occupation=rng.random()<.15,siege=rng.random()<.1,
                          commercial=dict(transit=rng.random()>.2),
                          foreign_units=[dict(owner_house="D")]*rng.randrange(3))
                   for i in range(18)}
            towns[0]=dict(house="A")
            graph={i:set() for i in towns}
            for i in towns:
                for j in range(i):
                    if rng.random()<.3:
                        graph[i].add(j)
                        graph[j].add(i)
            rules=[dict(actor="C",target="A",kind="transit")]
            wars={None:rules,"A":{"D"}}
            costs={i:travel.cost(p) for i,p in towns.items()}
            actual=customs.market_times(towns,graph,0,"A",wars,costs)
            for i in towns:
                path=customs.path(towns,graph,{},0,i,"A",wars,rules)
                self.assertEqual(actual.get(i),travel.points(path,towns) if path else None)
