"""Read-only projections for the current desktop campaign revision."""
from collections import OrderedDict
from contextlib import contextmanager
from secrets import token_hex

from flask import current_app, g, request
from game import roundtrip
from game.engine import weekly_economy, weekly_roads
from game.storage import db, tick_snapshots


class Panels:
    def __init__(self, key):
        self.key = key
        self.version = token_hex(12)
        self.entries = OrderedDict()
        self.economy = None
        self.provinces = None
        self.world = None
        self.trips = None
        self.metrics = {}
        self.records = {}
        self.insights = None
        self.forecasts = OrderedDict()

    def put(self, key, html):
        self.entries[key] = html
        while len(self.entries) > 24 or sum(map(len, self.entries.values())) > 8000000:
            self.entries.popitem(last=False)


def revision_key(conn):
    return (conn, conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0],
            current_app.extensions["campaigns"].active)


def preview_source():
    # Capture only a matching, committed revision while the game gate is held.
    source = current_app.extensions.get("panel_cache")
    if source and source.key == revision_key(db.connection) and not db.connection.in_transaction:
        return source


@contextmanager
def panel_reads():
    # Normal requests run under the desktop game lock. A concurrent tick uses
    # its own disposable database and must never publish its preview here.
    conn = db.connection
    key = revision_key(conn)
    if g.get("week_preview") or conn.in_transaction:
        panels = Panels(key)
        source = g.get("preview_panels")
        if source is not None:
            # Use a private cache and connection. Reuse only the completed
            # projections from the exact week being previewed.
            panels.version = source.version
            panels.entries = source.entries.copy()
            panels.world = source.world
            panels.provinces = source.provinces
            panels.economy = source.economy
            panels.insights = source.insights
            panels.metrics = source.metrics.copy()
            panels.trips = source.trips
    else:
        panels = current_app.extensions.get("panel_cache")
        if panels is None or panels.key != key:
            panels = current_app.extensions["panel_cache"] = Panels(key)
    g.panels = panels
    g.panel_only = request.headers.get("X-Panel-Revision") == panels.version
    g.lazy_upgrades = request.headers.get("X-Panel-Lazy") == "1"
    # Preserve only read-only table snapshots between serialized requests.
    # Derived caches can contain request-local objects, so start those fresh.
    records = panels.records.copy()
    with tick_snapshots(records=records), roundtrip.weekly(), weekly_roads(), weekly_economy():
        yield panels
        panels.records = {k:v for k,v in records.items() if len(k) == 2}
