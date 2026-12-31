"""SQLite persistence for the nested records used by the simulation."""
from contextlib import contextmanager
from datetime import datetime
import json
from math import floor
import secrets
from contextvars import ContextVar
from werkzeug.local import LocalProxy
import sqlite3
from threading import RLock


def _whole_goods(kind, row):
    """Quantize inventories only. Production rates and other simulation factors stay precise."""
    field = {"province_details":"stockpiles", "army_supply":"stores"}.get(kind)
    if not field:
        return False
    changed = False
    goods = row.get(field)
    if isinstance(goods, dict) and any(isinstance(n,float) for n in goods.values()):
        row[field] = {g:floor(n) if isinstance(n,float) else n for g,n in goods.items()}
        changed = True
    if kind == "army_supply" and isinstance(row.get("food"),float):
        row["food"] = floor(row["food"])
        changed = True
    return changed


def _encode(value):
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    raise TypeError(f"Unsupported game data: {type(value)}")


def _decode(value):
    if value.keys() == {"$datetime"}:
        return datetime.fromisoformat(value["$datetime"])
    return value


def record_id(value):
    if len(value) != 24 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("Invalid record ID")
    return value


def _matches(row, where):
    for key, expected in where.items():
        if key == "$or":
            if not any(_matches(row, clause) for clause in expected):
                return False
        elif isinstance(expected, dict):
            if expected.keys() == {"$in"}:
                if row.get(key) not in expected["$in"]:
                    return False
            elif expected.keys() == {"$ne"}:
                if row.get(key) == expected["$ne"]:
                    return False
            else:
                raise ValueError(f"Unsupported filter {expected}")
        elif row.get(key) != expected:
            return False
    return True


class Results:
    def __init__(self, rows, fields):
        self.rows = rows
        self.fields = fields or {}

    def sort(self, key, direction):
        self.rows.sort(key=lambda r: (r.get(key) is not None, r.get(key)), reverse=direction < 0)
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def __iter__(self):
        include = {k for k, v in self.fields.items() if v}
        if include and self.fields.get("_id", True):
            include.add("_id")
        for row in self.rows:
            if include:
                yield {k: v for k, v in row.items() if k in include}
            else:
                yield {k: v for k, v in row.items() if k not in self.fields}


class Store:
    def __init__(self):
        self.lock = RLock()
        self.connection = None

    def open(self, path):
        with self.lock:
            if self.connection is not None:
                raise RuntimeError("A game is already open")
            conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1):
                    raise ValueError(f"Unsupported save version {version}")
                conn.executescript("""
                    BEGIN;
                    CREATE TABLE IF NOT EXISTS records(
                        kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL,
                        PRIMARY KEY(kind, key));
                    CREATE INDEX IF NOT EXISTS game_house ON records(kind, json_extract(data,'$.house'), json_extract(data,'$.target_house'));
                    CREATE INDEX IF NOT EXISTS game_id ON records(kind, json_extract(data,'$.id'));
                    CREATE INDEX IF NOT EXISTS game_name ON records(kind, json_extract(data,'$.name'));
                    PRAGMA user_version=1;
                    COMMIT;
                """)
                # Upgrade existing stockpiles before the first forecast or order.
                with conn:
                    conn.execute("BEGIN")
                    # The old political status also represents a dishonored pact.
                    conn.execute("""UPDATE records SET data=json_set(data,'$.pact','mutual')
                        WHERE (kind='marriages' AND json_extract(data,'$.pact') IN ('offensive','defensive'))
                        OR (kind='envoys' AND json_extract(data,'$.kind')='marriage')""")
                    for kind,key,data in conn.execute(
                            "SELECT kind,key,data FROM records WHERE kind IN ('province_details','army_supply')").fetchall():
                        row = json.loads(data)
                        if _whole_goods(kind,row):
                            conn.execute("UPDATE records SET data=? WHERE kind=? AND key=?",
                                         (json.dumps(row),kind,key))
            except Exception:
                conn.close()
                raise
            self.connection = conn

    def close(self):
        with self.lock:
            if self.connection is not None:
                self.connection.close()
                self.connection = None

    @contextmanager
    def transaction(self):
        with self.lock:
            conn = self.connection
            if conn.in_transaction:
                yield
                return
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield

    def __getitem__(self, kind):
        return Collection(self, kind)

    def __getattr__(self, kind):
        if kind.startswith("_"):
            raise AttributeError(kind)
        return self[kind]

    def list_collection_names(self):
        with self.lock:
            return [r[0] for r in self.connection.execute("SELECT DISTINCT kind FROM records")]


@contextmanager
def tick_snapshots():
    """Share explicitly read-only records only during this tick's transaction."""
    token = _snapshots.set({})
    try:
        yield
    finally:
        _snapshots.reset(token)


_snapshots = ContextVar("tick_snapshots", default=None)


class Collection:
    def __init__(self, store, kind):
        self.store = store
        self.kind = kind

    def snapshot(self):
        """Read-only table view for planners. Never mutate the returned records."""
        cache = _snapshots.get()
        if cache is None:
            return tuple(self._rows({}))
        key = (self.store, self.kind)
        if key not in cache:
            cache[key] = tuple(self._rows({}))
        return cache[key]

    def _invalidate(self):
        cache = _snapshots.get()
        if cache is not None:
            cache.pop((self.store, self.kind), None)

    def _rows(self, where):
        sql = "SELECT data FROM records WHERE kind=?"
        args = [self.kind]
        for field, column in (("house","json_extract(data,'$.house')"),
                              ("target_house","json_extract(data,'$.target_house')"),
                              ("_id", "key"), ("id", "json_extract(data,'$.id')"),
                              ("name", "json_extract(data,'$.name')")):
            if isinstance(where.get(field), str):
                sql += f" AND {column}=?"
                args.append(where[field])
        with self.store.lock:
            for (data,) in self.store.connection.execute(sql + " ORDER BY rowid", args):
                row = json.loads(data, object_hook=_decode) if '"$datetime"' in data else json.loads(data)
                if _matches(row, where):
                    yield row

    def find(self, where=None, fields=None):
        return Results(list(self._rows(where or {})), fields)

    def find_one(self, where=None, fields=None):
        row = next(self._rows(where or {}), None)
        return next(iter(Results([row], fields))) if row is not None else None

    def insert_one(self, data):
        row = dict(data)
        _whole_goods(self.kind, row)
        key = row.setdefault("_id", secrets.token_hex(12))
        with self.store.transaction():
            self._invalidate()
            self.store.connection.execute("INSERT INTO records VALUES (?,?,?)",
                (self.kind, key, json.dumps(row, default=_encode)))
        return key

    def update_one(self, where, changes, upsert=False):
        with self.store.transaction():
            row = self.find_one(where)
            if row is not None:
                self._update(row, changes)
            elif upsert:
                self.insert_one({**where, **changes})

    def update_loaded(self, row, changes):
        """Merge into a complete row just read in the same locked transaction."""
        if not self.store.connection.in_transaction:
            raise RuntimeError("Updating a loaded row requires a transaction")
        return self._update(row, changes)

    def _update(self, row, changes):
        if "_id" in changes and changes["_id"] != row["_id"]:
            raise ValueError("Cannot change the record ID")
        updated = {**row, **changes}
        _whole_goods(self.kind, updated)
        if updated == row:
            return 0
        self._invalidate()
        self.store.connection.execute("UPDATE records SET data=? WHERE kind=? AND key=?",
            (json.dumps(updated, default=_encode), self.kind, row["_id"]))
        return 1

    def update_batch(self, patches):
        """Apply one patch per existing record in a simulation phase, keyed by _id."""
        if not patches:
            return
        with self.store.transaction():
            rows = self.snapshot()
            changes = {}
            batch = []
            for row in rows:
                key = row["_id"]
                if key not in patches:
                    continue
                updated = {**row, **patches[key]}
                if updated["_id"] != key:
                    raise ValueError("Cannot change the record ID")
                _whole_goods(self.kind, updated)
                if updated != row:
                    changes[key] = updated
                    batch.append((json.dumps(updated, default=_encode), self.kind, key))
            if not batch:
                return
            self._invalidate()
            self.store.connection.executemany("UPDATE records SET data=? WHERE kind=? AND key=?", batch)
            cache = _snapshots.get()
            if cache is not None:
                cache[self.store, self.kind] = tuple(changes.get(r["_id"], r) for r in rows)

    def update_many(self, where, changes):
        with self.store.transaction():
            return sum(self._update(row, changes) for row in self.find(where))

    def delete_one(self, where):
        with self.store.transaction():
            row = self.find_one(where)
            if row:
                self._invalidate()
                self.store.connection.execute("DELETE FROM records WHERE kind=? AND key=?",
                                              (self.kind, row["_id"]))


# A concurrent map read can use a private copy of the last committed week.
current_store = ContextVar("campaign_store",default=Store())
db = LocalProxy(current_store)
