"""Local Test13 diagnostics, separate from campaign saves and checkpoints."""
import sqlite3
from contextlib import closing
from flask import g, request, abort
from game.storage import db
from game.calendar import day_label


def install(app, games):
    @app.post("/api/activity")
    def activity():
        if not games.active or request.headers.get("X-Campaign") != games.active:
            abort(409)
        if request.content_length is None or request.content_length > 16384:
            abort(413)
        rows = request.get_json()
        if not isinstance(rows,list) or len(rows)>24:
            abort(400)
        g.interactions = [tuple(str(row.get(key,""))[:80] for key in
            ("date","action","screen","section","target","province","notice"))
            for row in rows if isinstance(row,dict)]
        return "",204

    @app.after_request
    def record(response):
        initial = request.endpoint == "map_routes.map_viewer"
        if response.status_code>=400 or not games.active or not (
                initial or g.get("reports") or g.get("interactions")):
            return response
        info = db.campaign.find_one({"_id":"info"}) or {}
        if info.get("name","").casefold() != "test13":
            return response
        from game.bulletin import bulletin
        reports = list(g.get("reports",{}).values())
        if initial:
            reports.extend(bulletin()["events"])
        try:
            with closing(sqlite3.connect(games.data/"Test13-activity.sqlite3", timeout=.2)) as log, log:
                log.execute("""CREATE TABLE IF NOT EXISTS notifications (
                    campaign, id, first_seen DEFAULT CURRENT_TIMESTAMP, date, category,
                    message, province, house, kind, PRIMARY KEY(campaign,id))""")
                log.execute("""CREATE TABLE IF NOT EXISTS interactions (
                    recorded DEFAULT CURRENT_TIMESTAMP, campaign, date, action, screen,
                    section, target, province, notice)""")
                log.executemany("""INSERT OR IGNORE INTO notifications
                    (campaign,id,date,category,message,province,house,kind) VALUES (?,?,?,?,?,?,?,?)""",
                    [(games.active, e["id"], e.get("date",day_label(info["turn"])), e.get("category"),
                      e.get("message"), str(e.get("province") or ""), str(e.get("house") or ""),
                      e.get("kind")) for e in reports if e.get("id")])
                log.executemany("""INSERT INTO interactions
                    (campaign,date,action,screen,section,target,province,notice)
                    VALUES (?,?,?,?,?,?,?,?)""", [(games.active,*row) for row in g.get("interactions",[])])
        except (sqlite3.Error,OSError):
            app.logger.exception("Could not write Test13 activity")
        return response
