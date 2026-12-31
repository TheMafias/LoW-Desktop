"""Prepare a single possible next week in an isolated in-memory campaign."""
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import logging
import multiprocessing

from game.calendar import WEEK, date_for, schedule
from game.player import PLAYER_ID
from game.storage import db


def simulate(turn, news):
    from game.engine import run_tick_job
    steps = schedule(turn)
    job_id = db.tick_jobs.insert_one(dict(status="queued", created_at=datetime.utcnow(),
        requested_by=PLAYER_ID, selected=steps, source="calendar"))
    run_tick_job(job_id, steps, PLAYER_ID, day=date_for(turn), defer_news=news)
    return db.tick_jobs.find_one({"_id":job_id})


_worker_job = None


def _prepare(image, turn, predecessor=None):
    # Reuse the worker's isolated copy only for the exact job we just accepted.
    # All other inputs, including campaign switches, start from a fresh image.
    global _worker_job
    if image is not None:
        db.close()
        db.open(":memory:")
        db.connection.deserialize(image)
    elif predecessor is None or predecessor != _worker_job:
        return None
    _worker_job = None
    conn = db.connection
    if db.campaign.find_one({"_id":"info"})["turn"] + WEEK != turn:
        return None
    # Track touched rows within SQLite. Even a delete followed by rowid reuse
    # is captured; all replacements are reinserted with their original rowids.
    if image is not None:
        conn.executescript("""
            CREATE TEMP TABLE touched(id INTEGER PRIMARY KEY);
            CREATE TEMP TRIGGER mark_update AFTER UPDATE ON records BEGIN
              INSERT OR IGNORE INTO touched VALUES (NEW.rowid);
            END;
            CREATE TEMP TRIGGER mark_insert AFTER INSERT ON records BEGIN
              INSERT OR IGNORE INTO touched VALUES (NEW.rowid);
            END;
            CREATE TEMP TRIGGER mark_delete AFTER DELETE ON records BEGIN
              INSERT OR IGNORE INTO touched VALUES (OLD.rowid);
            END;
        """)
    else:
        conn.execute("DELETE FROM touched")
    news = []
    job = simulate(turn, news)
    if job["status"] != "finished":
        return None
    changes = list(conn.execute("""
        SELECT id,kind,key,data FROM touched LEFT JOIN records ON records.rowid=touched.id ORDER BY id
    """))
    # A new feed would consume a rowid on the live connection. Start from
    # another image in that case instead of assuming identical row positions.
    if db.bulletin.find_one({"id":"realm"}):
        _worker_job = job["_id"]
    return job, changes, news, _worker_job


def revision():
    conn = db.connection
    return conn, conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0]


class NextWeek:
    """All main-process methods run under the desktop request gate."""
    def __init__(self):
        self.pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
        self.pending = None
        self.key = None

    def reconciled(self, before):
        # The map just refreshed pinned alerts only. These are not simulation
        # inputs; the actual news feed is assembled at commit, not in the worker.
        if self.key == before:
            after = revision()
            if before[2] == after[2]:
                self.key = after

    def prepare(self):
        try:
            self._start()
        except Exception:
            self.discard()
            logging.exception("Could not prepare the next week")

    def _start(self):
        if db.connection is None or db.connection.in_transaction:
            return
        version = revision()
        if self.key == version:
            return
        self.discard()
        info = db.campaign.find_one({"_id":"info"})
        # Test13 captures Flask request-local activity during resolution.
        if not info or info.get("name","").casefold()=="test13":
            return
        self.key = version
        self.pending = self.pool.submit(_prepare, db.connection.serialize(), info["turn"]+WEEK)

    def discard(self):
        if self.pending is not None:
            self.pending.cancel()
        self.key = self.pending = None

    def consume(self, turn):
        future, version = self.pending, self.key
        self.pending = self.key = None
        if future is None:
            return None
        if version != revision() or (not future.running() and not future.done()):
            future.cancel()
            return None
        try:
            result = future.result(timeout=8)
            if result is None:
                return None
            job, changes, news, predecessor = result
            # Overlap the next computation with committing, backing up and
            # displaying the accepted week. No additional weeks run on idle.
            following = None
            if predecessor:
                following = self.pool.submit(_prepare, None, turn+WEEK, predecessor)
            # Verify again under BEGIN IMMEDIATE. Apply only the changed rows,
            # preserving insertion order and rolling back on any failure.
            with db.transaction():
                if version != revision() or db.campaign.find_one({"_id":"info"})["turn"]+WEEK != turn:
                    return None
                conn = db.connection
                conn.executemany("DELETE FROM records WHERE rowid=?",
                                 ((i,) for i,kind,_,_ in changes if kind is None))
                conn.executemany("INSERT INTO records(rowid,kind,key,data) VALUES (?,?,?,?) "
                                 "ON CONFLICT(rowid) DO UPDATE SET kind=excluded.kind, key=excluded.key, data=excluded.data",
                                 (row for row in changes if row[1] is not None))
                if news:
                    from game.bulletin import bulletin, save_events
                    save_events(news + bulletin()["events"])
                if db.campaign.find_one({"_id":"info"})["turn"] != turn:
                    raise ValueError("Incorrect prepared week")
                new_key = revision()
            if following is not None:
                self.pending = following
                self.key = new_key
            return job
        except Exception:
            logging.exception("Prepared week unavailable. Resolving in foreground.")
            return None

    def close(self):
        self.discard()
        self.pool.shutdown(wait=False, cancel_futures=True)
