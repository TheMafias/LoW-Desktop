import json
import re
import unittest
import test_realm
from game.storage import db
from game.visibility import sight, visible_cargo


class MapVision(unittest.TestCase):
    setUp = test_realm.RealmTests.setUp
    post = test_realm.RealmTests.post
    march = test_realm.RealmTests.march
    form_army = test_realm.RealmTests.form_army
    advance = test_realm.RealmTests.advance

    def view(self,key):
        return self.client.get("/api/realm", query_string=dict(panel="army",army=key),
                               headers=self.headers).text

    def read(self,html,key):
        return json.loads(re.search('<script id="'+key+'" type="application/json">(.*?)</script>',html)[1])

    def test_route_order_and_progress(self):
        db.province_details.update_one({"id":"p1"},{"terrain":"Plains"})
        key = self.form_army(militia=1)
        preview = self.view(key)
        plan = self.read(preview,"march-options")["p1"]
        self.assertEqual(plan,dict(path=["p4","p1"],weeks=5))
        self.assertIn("Confirm march",preview)
        self.assertFalse(db.house_commands.find_one({"command_type":"march"}))
        self.march(key,"p1")
        queued = self.view(key)
        self.assertIn("5 weeks of travel",queued)
        self.assertTrue(any(p.get("marches") for p in self.read(queued,"chart-data")))
        self.advance()
        self.assertIn("5 weeks remaining",self.view(key))

    def test_shared_sight(self):
        towns = {i:dict(house="A" if i==1 else "B") for i in range(1,12)}
        graph = {i:{i-1,i+1}.intersection(towns) for i in towns}
        coast = {1:"bay",2:"other",10:"sound"}
        armies = [dict(owner="A",pid=5),dict(owner="B",pid=10),dict(owner="C",pid=8)]
        wars = [dict(sides=[["A","B"],["C"]])]
        visible,scouts=sight({"A"},towns,graph,coast,armies,wars)
        self.assertEqual(visible,{1,2,4,5,6,9,10,11,"bay","sound"})
        self.assertEqual(scouts,{"A","B"})
        self.assertNotIn(10,sight({"A"},towns,graph,coast,armies,[])[0])
        trip = dict(sender="C",receiver="A",path=[8,9,10],step=0)
        self.assertFalse(visible_cargo(trip,{"A"},visible))
        self.assertTrue(visible_cargo(dict(trip,step=1),{"A"},visible))
        self.assertTrue(visible_cargo(dict(trip,sender="A"),{"A"},visible))

    def test_hidden_banner(self):
        towns = self.read(self.view("hidden"),"chart-data")
        far = next(p for p in towns if p.get("fogged"))
        self.assertNotIn("units",far)
        a = dict(owner_house=far["house"],name="Hidden column",id="hidden",force={"militia":1})
        db.province_details.update_one({"id":far["id"]},{"formations":[a]})
        self.assertNotIn("Hidden column",self.view("hidden"))
        db.war_sides.insert_one(dict(sides=[["Rowan",far["house"]],["Rival"]]))
        self.assertIn("Hidden column",self.view("hidden"))

