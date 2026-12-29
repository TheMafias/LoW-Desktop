from game.storage import db
from game.world import build_province_adjacency
from tests.support import GameTest


class MapEditor(GameTest):
    scenario = "two_mass"

    def world(self):
        return db.map_data.find_one({"name": "map"})

    def editor_payload(self):
        """The fields serializeState() in map-editor.js sends."""
        world = self.client.get("/api/map-data").get_json()
        keep = {"vertices": ("id", "x", "y"), "edges": ("id", "vertexIds"),
                "provinces": ("id", "name", "edgeIds")}
        return {kind: [{k: row[k] for k in fields} for row in world[kind]]
                for kind, fields in keep.items()}

    def save(self, payload):
        self.assertEqual(self.client.post("/api/map-data", json=payload).status_code, 200)

    def test_unchanged_save_keeps_everything(self):
        before = self.world()
        self.save(self.editor_payload())
        after = self.world()
        after.pop("updated_at")
        before.pop("updated_at", None)
        self.assertEqual(after, before)
        self.assertEqual(build_province_adjacency(after), build_province_adjacency(before))

    def test_edits_apply_without_losing_other_fields(self):
        before = self.world()
        payload = self.editor_payload()
        payload["provinces"][0]["name"] = "Renamed"
        payload["vertices"][0]["x"] += .01
        self.save(payload)
        after = self.world()
        self.assertEqual(after["provinces"][0], {**before["provinces"][0], "name": "Renamed"})
        self.assertEqual(after["vertices"][0]["x"], payload["vertices"][0]["x"])

    def test_reused_ids_do_not_inherit_old_fields(self):
        # The editor hands the highest deleted ID to the next new shape.
        before = self.world()
        old = next(e for e in before["edges"] if e["id"] in before["blocked_edges"])
        payload = self.editor_payload()
        payload["vertices"] += [dict(id="new-a", x=.1, y=.1), dict(id="new-b", x=.2, y=.2)]
        edge = next(e for e in payload["edges"] if e["id"] == old["id"])
        edge["vertexIds"] = ["new-a", "new-b"]
        province = payload["provinces"][0]
        province["edgeIds"] = [payload["provinces"][-1]["edgeIds"][0]]
        self.assertNotIn(province["edgeIds"][0], before["provinces"][0]["edgeIds"])
        self.save(payload)
        after = self.world()
        self.assertEqual(next(e for e in after["edges"] if e["id"] == old["id"]), edge)
        self.assertNotIn(old["id"], after["blocked_edges"])
        self.assertEqual(after["provinces"][0], province)
