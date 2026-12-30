"""Local campaign library. Working worlds and checkpoints are SQLite files."""
import base64
from contextlib import closing, contextmanager
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3

from game.calendar import EPOCH, SPEEDS
from game.player import PLAYER_ID
from game.dynasty import ensure_families
from game.scenarios import HOUSES, SCENARIOS, SUPPLIES, TERRAIN_VERSION, seed
from game.storage import Store, db

SAVE_ERRORS = (OSError, sqlite3.Error, ValueError)
SLOT = re.compile(r"current|quick|previous|auto-[0-2]|save-[0-9a-f]{16}")


def label(text):
    name = " ".join(text.split())
    if not 1 <= len(name) <= 48:
        raise ValueError("Enter a name between 1 and 48 characters.")
    return name


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", timeout=2, uri=True)


def inspect_save(path, verify=False):
    with closing(read_only(path)) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("Unsupported world version.")
        if verify and conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("This save is damaged.")
        row = conn.execute("SELECT data FROM records WHERE kind='campaign' AND key='info'").fetchone()
        info = json.loads(row[0]) if row else {}
        if (not isinstance(info, dict) or info.get("format") != 1
                or not isinstance(info.get("name"), str) or type(info.get("turn")) is not int
                or not 0 <= info["turn"] <= (date.max - EPOCH).days
                or type(info.get("speed", 3)) is not int or not 1 <= info.get("speed", 3) <= len(SPEEDS)
                or not isinstance(info.get("scenario"), str) or info.get("scenario") not in SCENARIOS
                or not isinstance(info.get("created"), str)):
            raise ValueError("Invalid campaign metadata.")
        house = conn.execute("""SELECT json_extract(data,'$.name') FROM records
            WHERE kind='houses' AND json_extract(data,'$.owner_id')=? ORDER BY rowid LIMIT 1""",
            (PLAYER_ID,)).fetchone()
        if verify:
            for data, in conn.execute("SELECT data FROM records"):
                if not isinstance(json.loads(data), dict):
                    raise ValueError("Invalid world record.")
    return dict(info, slot=path.stem, house=house[0] if house else None,
                modified=path.stat().st_mtime_ns,
                date=datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d · %H:%M"))


@contextmanager
def staged(path):
    path.parent.mkdir(exist_ok=True, parents=True)
    temp = path.with_name(secrets.token_hex(12) + ".tmp")
    store = Store()
    try:
        store.open(temp)
        yield store
        store.close()
        inspect_save(temp, verify=True)
        os.replace(temp, path)
    finally:
        store.close()
        temp.unlink(missing_ok=True)


def recover_jobs():
    with db.transaction():
        for jobs in (db.tick_jobs, db.trade_tick_jobs):
            jobs.update_many({"status": {"$in": ["queued", "running"]}},
                             {"status": "failed", "finished_at": datetime.utcnow(),
                              "error": "Game closed before completion."})


class Campaigns:
    def __init__(self, data_dir):
        self.data = Path(data_dir)
        self.root = self.data / "campaigns"
        self.root.mkdir(parents=True, exist_ok=True)
        self.active = None
        self.import_failed = False
        self.state = self.root / "preferences.json"
        self.options = {"last": None, "autosave": True, "on_exit": True, "auto_pause": True}
        if self.state.exists():
            try:
                options = json.loads(self.state.read_text(encoding="utf8"))
                if isinstance(options, dict):
                    self.options.update(options)
            except ValueError:
                pass

    def path(self, cid, slot="current"):
        if not re.fullmatch(r"original|[0-9a-f]{16}", cid or "") or not SLOT.fullmatch(slot):
            raise ValueError("Unknown campaign or save slot.")
        return self.root / cid / (slot + ".low")

    def configure(self, **updates):
        options = {**self.options, **updates}
        temp = self.state.with_suffix(".tmp")
        temp.write_text(json.dumps(options), encoding="utf8")
        os.replace(temp, self.state)
        self.options = options

    def startup(self):
        try:
            self._import_legacy()
        except SAVE_ERRORS:
            self.import_failed = True
        last = self.options.get("last")
        worlds = self.library()
        for world in sorted(worlds, key=lambda w: w["id"] != last):
            if not world.get("error"):
                try:
                    self.open(world["id"])
                    return
                except SAVE_ERRORS:
                    continue

    def import_starters(self, folder):
        """Install optional desktop starter saves once, preserving live campaigns."""
        for source in folder.glob("*.low"):
            if not re.fullmatch("[0-9a-f]{16}", source.stem):
                continue
            target = self.path(source.stem)
            if target.parent.exists():
                continue
            info = inspect_save(source, verify=True)
            if any(w["name"].casefold() == info["name"].casefold() for w in self.library()):
                continue
            target.parent.mkdir()
            try:
                with staged(target) as store, closing(read_only(source)) as conn:
                    conn.backup(store.connection)
            except SAVE_ERRORS:
                if not any(target.parent.iterdir()):
                    target.parent.rmdir()
                raise

    def _import_legacy(self):
        legacy = self.data / "world.sqlite3"
        target = self.path("original")
        if legacy.exists() and not target.exists():
            with staged(target) as store, closing(read_only(legacy)) as source:
                if source.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise ValueError("Unsupported legacy world version.")
                source.backup(store.connection)
                for crest in (self.data / "crests").glob("*"):
                    if crest.is_file():
                        store.crests.insert_one(dict(name=crest.name, image=base64.b64encode(
                            crest.read_bytes()).decode("ascii")))
                turns = sum(1 for _ in store.tick_jobs.find({"status": "finished"}))
                self._metadata(store, "Original World", "legacy", turns)

    @staticmethod
    def _metadata(store, name, scenario, turn=0, supplies="standard"):
        store.campaign.insert_one(dict(_id="info", name=name, scenario=scenario,
            turn=turn, format=1, weather_seed=secrets.randbits(31), supplies=supplies, created=datetime.now().isoformat(timespec="seconds")))

    def library(self):
        worlds = []
        for folder in self.root.iterdir():
            if not folder.is_dir() or not any(folder.glob("*.low")):
                continue
            try:
                path = self.path(folder.name)
            except ValueError:
                continue
            try:
                worlds.append(dict(inspect_save(path), id=folder.name))
            except SAVE_ERRORS:
                worlds.append(dict(id=folder.name, name="Unavailable world", modified=0,
                                   error="World missing, damaged or incompatible. Try a saved copy."))
        return sorted(worlds, key=lambda w: w["modified"], reverse=True)

    def saves(self, cid):
        rows = []
        for path in self.path(cid).parent.glob("*.low"):
            if path.stem == "current" or not SLOT.fullmatch(path.stem):
                continue
            try:
                rows.append(inspect_save(path))
            except SAVE_ERRORS:
                rows.append(dict(slot=path.stem, modified=0, error=True, title="Unreadable save"))
        return sorted(rows, key=lambda r: r["modified"], reverse=True)

    def new(self, name, scenario, selected, supplies):
        name = label(name)
        if any(w["name"].casefold() == name.casefold() for w in self.library()):
            raise ValueError("That campaign already exists. Choose another name.")
        if scenario not in ("blank", "marches", "sound","two_mass") or supplies not in SUPPLIES:
            raise ValueError("Unknown scenario or supplies.")
        from game.sound import HOUSES as sound_houses
        if scenario != "blank" and selected not in (sound_houses if scenario in ("sound","two_mass") else HOUSES):
            raise ValueError("Choose a starting house.")
        cid = secrets.token_hex(8)
        with staged(self.path(cid)) as store:
            with store.transaction():
                self._metadata(store, name, scenario, supplies=supplies)
                seed(store, scenario, selected, supplies)
                store.campaign.update_one({"_id":"info"},{"soldiers":True,"season_offset":1,"terrain_contrast":TERRAIN_VERSION,"latitude_climate":True,"seed_politics":scenario in ("marches","sound","two_mass")})
        self.open(cid)

    def open(self, cid):
        path = self.path(cid)
        inspect_save(path, verify=True)
        old = self.active
        db.close()
        try:
            db.open(path)
            recover_jobs()
            info = db.campaign.find_one({"_id": "info"})
            if not info.get("soldiers"):
                from game.soldiers import migrate
                snapshot=path.with_name("before-soldiers.low.bak")
                if not snapshot.exists():
                    with staged(snapshot) as saved:
                        db.connection.backup(saved.connection)
                migrate()
            # Retire unfilled supplier requests from older saves. Signed deals
            # and shipments already in transit have their own records.
            with db.transaction():
                for row in db.purchases.find():
                    db.purchases.delete_one({"_id":row["_id"]})
                for offer in db.trade_offers.find():
                    if offer.get("request_id"):
                        db.trade_offers.delete_one({"_id":offer["_id"]})
            if "gold_since" not in info:
                db.campaign.update_one({"_id": "info"}, {"gold_since": info["turn"]})
            if info.get("scenario") == "marches" and "weather_seed" not in info:
                from game.calendar import weather
                from game.scenarios import retire_specialties
                with db.transaction():
                    seed_value = int(cid,16) if cid != "original" else 0
                    db.campaign.update_one({"_id":"info"}, {"weather_seed":seed_value})
                    retire_specialties(db,weather(info["turn"],seed_value)[3])
            if info.get("scenario") in ("marches","sound","two_mass") and not info.get("latitude_climate"):
                from game.calendar import weather
                from game.scenarios import settlement_climates, apply_climate
                with db.transaction():
                    world = db.map_data.find_one({"name":"map"})
                    if world:
                        bases = settlement_climates(world)
                        global_temp = weather(info["turn"])[3]
                        for town in db.province_details.find():
                            if town["id"] in bases and not town.get("is_sea"):
                                db.province_details.update_loaded(town,apply_climate(bases[town["id"]],global_temp))
                        db.campaign.update_one({"_id":"info"},{"latitude_climate":True})
            if info.get("scenario") in ("marches", "sound","two_mass") and info.get("terrain_contrast", 0) < TERRAIN_VERSION:
                from game.scenarios import terrain_yields
                with db.transaction():
                    for town in db.province_details.find():
                        if town.get("is_sea") or not town.get("richness"):
                            continue
                        rich = terrain_yields(town["richness"], town.get("vegetation", 40), town.get("rockiness", 35),
                                              version=info.get("terrain_contrast", 0))
                        patch = {"richness": rich}
                        for good in ("Food", "Mounts"):
                            if good in rich:
                                patch[f"base_{good.lower()}_richness"] = rich[good]
                        db.province_details.update_loaded(town, patch)
                    db.campaign.update_one({"_id":"info"}, {"terrain_contrast":TERRAIN_VERSION})
            # Old friendships retain trade and access only. Retire unanswered proposals.
            db.house_relations.update_many({"relation":"ally_proposed"},
                                           {"relation":"neutral", "offered_by":None, "retry":0})
            ensure_families()
            from game import waters
            with db.transaction():
                from game.intrigue import retire_house_plots
                retire_house_plots()
                waters.initialize()
                if info.get("seed_politics") and info.get("layout")=="great_marches":
                    from game.policies import starting_ties
                    starting_ties(info["weather_seed"])
                    db.campaign.update_one({"_id":"info"},{"seed_politics":False})
            # Freeze the old score into two independent balances just once.
            with db.transaction():
                for v in db.houses.find({"rank":"Minor lord"}):
                    if "warden_allegiance" not in v:
                        db.houses.update_one({"id":v["id"]},{"warden_allegiance":v.get("allegiance",50)})
            from game.military import repatriate_guests
            repatriate_guests()
            if not info.get("proportional_cash"):
                from game.deals import refresh_cash_requests
                with db.transaction():
                    refresh_cash_requests(info["turn"])
                    db.campaign.update_one({"_id":"info"},{"proportional_cash":True})
            self.configure(last=cid)
        except Exception:
            db.close()
            if old:
                db.open(self.path(old))
            raise
        self.active = cid
        self.open_changes = db.connection.total_changes

    def checkpoint_on_exit(self):
        if self.active and self.options["on_exit"] and db.connection.total_changes > self.open_changes:
            self.save("auto", "Exit save")

    def save(self, kind, title=""):
        if not self.active:
            raise ValueError("Open a campaign first.")
        if kind == "manual":
            slot, title = "save-" + secrets.token_hex(8), label(title)
        elif kind == "quick":
            slot, title = "quick", "Quick save"
        elif kind == "auto":
            slots = [self.path(self.active, f"auto-{i}") for i in range(3)]
            slot = min(slots, key=lambda p: p.stat().st_mtime_ns if p.exists() else 0).stem
            title = title or "Autosave"
        else:
            raise ValueError("Unknown save type.")
        with staged(self.path(self.active, slot)) as target:
            db.connection.backup(target.connection)
            target.campaign.update_one({"_id": "info"}, {"title": title})
        if kind == "auto":
            self.open_changes = db.connection.total_changes
        return slot

    def restore(self, cid, slot):
        if slot == "current":
            return self.open(cid)
        source = self.path(cid, slot)
        inspect_save(source, verify=True)
        live = self.path(cid)
        old = self.active
        # Stage the selected copy before rotating the undo slot, even for an undo.
        try:
            self._replace_world(source, live, cid)
        finally:
            # A failed rename on Windows must not leave the active game disconnected.
            if old == cid and db.connection is None:
                db.open(live)
        self.open(cid)

    def _replace_world(self, source, live, cid):
        with staged(live) as target:
            with closing(read_only(source)) as saved:
                saved.backup(target.connection)
            target.campaign.update_one({"_id": "info"}, {"title": None})
            if live.exists():
                try:
                    inspect_save(live, verify=True)
                except (ValueError, sqlite3.DatabaseError):
                    shutil.copy2(live, live.with_suffix("." + secrets.token_hex(6) + ".damaged"))
                else:
                    with staged(self.path(cid, "previous")) as previous, closing(read_only(live)) as current:
                        current.backup(previous.connection)
                        previous.campaign.update_one({"_id": "info"}, {"title": "Before last load"})
            if self.active == cid:
                db.close()
