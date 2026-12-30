import unittest

from game.storage import Store, current_store, tick_snapshots
from game.treasury import post_gold, save_books


class WeeklyReads(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.open(":memory:")
        self.addCleanup(self.store.close)
        self.addCleanup(current_store.reset, current_store.set(self.store))

    def test_refresh_and_rollback(self):
        houses = self.store.houses
        houses.insert_one({"id":"crow", "treasury":10})
        with self.assertRaisesRegex(ValueError, "abort"):
            with self.store.transaction(), tick_snapshots():
                start = houses.snapshot()
                self.assertIs(start, self.store.houses.snapshot())
                houses.update_loaded(start[0], {"treasury":5})
                self.assertEqual(houses.snapshot()[0]["treasury"], 5)
                houses.delete_one({"id":"crow"})
                self.assertFalse(houses.snapshot())
                houses.insert_one({"id":"rook"})
                self.assertEqual(houses.snapshot()[0]["id"], "rook")
                raise ValueError("abort")
        self.assertEqual(houses.snapshot()[0]["treasury"], 10)

    def test_payments_keep_order_and_balances(self):
        house = {"id":"crow", "treasury":10}
        self.store.houses.insert_one(house)
        with self.store.transaction(), tick_snapshots():
            books = {}
            for amount, label in [(5,"tax"), (-2,"dues"), (-1,"wages")]:
                post_gold(house, amount, label, 7, books=books)
            self.assertFalse(self.store.gold_books.snapshot())
            self.assertEqual(self.store.houses.snapshot()[0]["treasury"], 12)
            save_books(books)
        post_gold(house, 3, "trade", 14)
        entries = self.store.gold_books.snapshot()[0]["entries"]
        self.assertEqual([e["label"] for e in entries], ["trade","wages","dues","tax"])
