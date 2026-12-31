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
def tick_snapshots(*, records=None):
    """Share explicitly read-only records only during this tick's transaction."""
    token = _snapshots.set({} if records is None else records)
    try:
        yield
    finally:
        _snapshots.reset(token)


_snapshots = ContextVar("tick_snapshots", default=None)


def tick_cache(name, *kinds):
    """Per-store memo for derived data, reset after any dependency changes."""
    cache = _snapshots.get()
    if cache is None:
        return {}
    store = current_store.get()
    key = store, "derived", name, kinds
    stamp = tuple(cache.get((store, kind, "revision"), 0) for kind in kinds)
    if key not in cache or cache[key][0] != stamp:
        cache[key] = stamp, {}
    return cache[key][1]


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

    def indexed(self, **where):
        """Read-only matches in row order. Only use for scalar equality queries."""
        cache = _snapshots.get()
        if cache is None:
            return tuple(self.find(where))
        fields = tuple(where)
        indexes = cache.setdefault((self.store, self.kind, "indexes"), {})
        rows = self.snapshot()
        if fields not in indexes:
            index = {}
            for position,row in enumerate(rows):
                key = tuple(row.get(k) for k in fields)
                index.setdefault(key, []).append(position)
            indexes[fields] = index
        return tuple(rows[i] for i in indexes[fields].get(tuple(where.values()), ()))

    def read(self, **where):
        if _snapshots.get() is None:
            return self.find_one(where)
        return next(iter(self.indexed(**where)), None)

    def _invalidate(self):
        cache = _snapshots.get()
        if cache is not None:
            version = self.store, self.kind, "revision"
            cache[version] = cache.get(version, 0) + 1
            cache.pop((self.store, self.kind), None)
            cache.pop((self.store, self.kind, "indexes"), None)

    def _written(self, data, key):
        # Keep old readers stable and detach nested values from the writer.
        cache = _snapshots.get()
        if cache is None:
            return
        table = self.store, self.kind
        version = (*table, "revision")
        cache[version] = cache.get(version, 0) + 1
        rows = cache.get(table)
        if rows is None:
            return
        value = json.loads(data, object_hook=_decode) if '"$datetime"' in data else json.loads(data)
        indexes = cache.setdefault((*table, "indexes"), {})
        if ("_id",) not in indexes:
            indexes["_id",] = {(row["_id"],):[i] for i,row in enumerate(rows)}
        positions = indexes["_id",].get((key,))
        if not positions:
            self._invalidate()
            return
        pos = positions[0]
        old = rows[pos]
        cache[table] = rows[:pos] + (value,) + rows[pos+1:]
        # Positions survive replacements. Only changed columns require rebuilding.
        for fields in tuple(indexes):
            if any(old.get(k) != value.get(k) for k in fields):
                del indexes[fields]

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
            data = json.dumps(row, default=_encode)
            self.store.connection.execute("INSERT INTO records VALUES (?,?,?)",
                (self.kind, key, data))
            cache = _snapshots.get()
            if cache is not None:
                table = self.store, self.kind
                rows = cache.get(table)
                self._invalidate()
                if rows is not None:
                    # New SQLite rowids follow all existing rows. Keep old views stable.
                    value = json.loads(data, object_hook=_decode) if '"$datetime"' in data else json.loads(data)
                    cache[table] = rows + (value,)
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
        data = json.dumps(updated, default=_encode)
        self.store.connection.execute("UPDATE records SET data=? WHERE kind=? AND key=?",
            (data, self.kind, row["_id"]))
        self._written(data, row["_id"])
        return 1

    def update_batch(self, patches, *, loaded=None, take_ownership=False):
        """Apply patches keyed by _id. Owned phase output must never be edited afterwards."""
        if not patches:
            return
        with self.store.transaction():
            # Callers with complete rows from the same transaction can avoid a reread.
            rows = self.snapshot() if loaded is None else loaded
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
            cache = _snapshots.get()
            previous = cache.get((self.store, self.kind)) if cache is not None else None
            self._invalidate()
            self.store.connection.executemany("UPDATE records SET data=? WHERE kind=? AND key=?", batch)
            # A supplied batch may only cover part of the table.
            if previous is not None:
                if not take_ownership:
                    for data, _, key in batch:
                        changes[key] = json.loads(data, object_hook=_decode) if '"$datetime"' in data else json.loads(data)
                cache[self.store, self.kind] = tuple(changes.get(r["_id"], r) for r in previous)

    def update_many(self, where, changes):
        with self.store.transaction():
            return sum(self._update(row, changes) for row in self.find(where))

    def delete_one(self, where):
        with self.store.transaction():
            row = self.find_one(where)
            if row:
                self.store.connection.execute("DELETE FROM records WHERE kind=? AND key=?",
                                              (self.kind, row["_id"]))
                cache = _snapshots.get()
                if cache is not None:
                    table = self.store, self.kind
                    rows = cache.get(table)
                    self._invalidate()
                    if rows is not None:
                        key = row["_id"]
                        cache[table] = tuple(r for r in rows if r["_id"] != key)


# A concurrent map read can use a private copy of the last committed week.
current_store = ContextVar("campaign_store",default=Store())
db = LocalProxy(current_store)
