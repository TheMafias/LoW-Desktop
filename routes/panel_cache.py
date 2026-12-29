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
        self.insights = None
        self.forecasts = OrderedDict()

    def put(self, key, html):
        self.entries[key] = html
        while len(self.entries) > 24 or sum(map(len, self.entries.values())) > 8000000:
            self.entries.popitem(last=False)


@contextmanager
def panel_reads():
    # Normal requests run under the desktop game lock. A concurrent tick uses
    # its own disposable database and must never publish its preview here.
    conn = db.connection
    key = (conn, conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0],
           current_app.extensions["campaigns"].active)
    if g.get("week_preview") or conn.in_transaction:
        panels = Panels(key)
    else:
        panels = current_app.extensions.get("panel_cache")
        if panels is None or panels.key != key:
            panels = current_app.extensions["panel_cache"] = Panels(key)
    g.panels = panels
    g.panel_only = request.headers.get("X-Panel-Revision") == panels.version
    g.lazy_upgrades = request.headers.get("X-Panel-Lazy") == "1"
    with tick_snapshots(), roundtrip.weekly(), weekly_roads(), weekly_economy():
        yield panels
