from game.storage import db
from tests.support import GameTest

ASSIGN = ("/admin/provinces/assign-temperature", "/admin/provinces/assign-richness")
TICKS = ("/admin/provinces/tick-resources", "/admin/provinces/tick-trade",
         "/admin/provinces/tick-migration", "/admin/commands/tick")


class AdminRoutes(GameTest):
    def test_no_page_load_changes_the_world(self):
        values = {"province_id": db.province_details.find_one()["id"],
                  "house_id": db.houses.find_one()["id"]}
        self.client.get("/map/editor")  # Creates its settings record on first use.
        checked = 0
        adapter = self.app.url_map.bind("localhost")
        paths = [adapter.build(rule.endpoint, {k: values[k] for k in rule.arguments})
                 for rule in self.app.url_map.iter_rules()
                 if "GET" in rule.methods and rule.arguments <= values.keys()]
        for path in paths:
            with self.subTest(path=path):
                # Opening the map refreshes the notification feed, not the world.
                before = self.records("bulletin")
                self.assertLess(self.client.get(path).status_code, 500)
                after = self.records("bulletin")
                changed = {k[0] for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
                self.assertEqual(changed, set())
                checked += 1
        self.assertGreater(checked, 20)

    def test_assign_tools_ask_first_and_act_on_post(self):
        for path in ASSIGN:
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertIn(b'<form method="post"', page.data)
                before = self.records()
                response = self.client.post(path, data={"_campaign": self.games.active})
                self.assertEqual(response.status_code, 302)
                self.assertNotEqual(self.records(), before)

    def test_single_ticks_require_post(self):
        for path in TICKS:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 405)
                self.assertEqual(self.client.post(path).status_code, 302)
