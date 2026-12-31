"""Serial, foreground-only week requests from the active game view."""
from datetime import datetime
import secrets

from flask import Blueprint, current_app, request

from game.calendar import SPEEDS, WEEK, clock_state, date_for, schedule
from game.campaigns import SAVE_ERRORS
from game.engine import run_tick_job
from game.edicts import pending_decree
from game.player import PLAYER_ID
from game.storage import db

clock = Blueprint("clock", __name__)
PLAY_VIEWS = {"map_viewer", "province_detail", "house_detail", "houses_list",
              "buildings_list", "units_list", "house_commands", "trade_routes_overview"}


def view_context(app, info):
    # A navigation invalidates outstanding timer callbacks even when reloading
    # a checkpoint of the same campaign on the same day.
    enabled = request.endpoint.split(".")[-1] in PLAY_VIEWS
    existing = app.extensions.get("clock_view")
    if enabled and existing and request.headers.get("X-Clock-View") == existing:
        token = existing
    else:
        token = secrets.token_hex(12) if enabled else None
    app.extensions["clock_view"] = token
    return dict(clock=clock_state(info["turn"]), clock_view=token, intervals=SPEEDS,
                speed=info.get("speed", 3))


@clock.post("/api/clock/<action>")
def advance(action):
    games = current_app.extensions["campaigns"]
    body = request.get_json(silent=True)
    token = current_app.extensions.get("clock_view")
    if (not isinstance(body, dict) or not games.active or not token
            or body.get("view") != token or body.get("campaign") != games.active):
        return {"error": "This view is no longer active. Reopen the campaign."}, 409
    info = db.campaign.find_one({"_id": "info"})
    if action == "speed":
        speed = body.get("speed")
        if type(speed) is not int or not 1 <= speed <= len(SPEEDS):
            return {"error": "Choose a speed from 1 to 5."}, 400
        db.campaign.update_one({"_id": "info"}, {"speed": speed})
        return {"speed": speed}
    if action not in ("week", "day"):
        return {"error": "Unknown clock action."}, 400
    if body.get("turn") != info["turn"]:
        return {"error": "The date changed. Refresh before advancing again."}, 409
    decree = pending_decree()
    if decree:
        return dict(**clock_state(info["turn"]), pause=True, decree=decree,
                    notices=[], notice_ids=[], categories=[], steps=[])
    from game.storehouse import town_tier
    for h in db.houses.find({"owner_id":PLAYER_ID}):
        for town in db.province_details.find({"house":h["name"]}):
            if (not town.get("is_sea") and not town.get("occupation") and not town.get("specialization")
                    and not town.get("transition") and town_tier(town)>=2):
                return dict(**clock_state(info["turn"]),pause=True,specialize=town["id"],
                            notices=[],notice_ids=[],categories=[],steps=[])
    turn = info["turn"] + WEEK
    try:
        day = date_for(turn)
    except OverflowError:
        return {"error": "The calendar has reached its last supported date."}, 400
    steps = schedule(turn)
    planner = current_app.extensions.get("next_week")
    job = planner.consume(turn) if planner else None
    if job is None:
        job_id = db.tick_jobs.insert_one(dict(status="queued", created_at=datetime.utcnow(),
            requested_by=PLAYER_ID, selected=steps, source="calendar"))
        run_tick_job(job_id, steps, PLAYER_ID, day=day)
        job = db.tick_jobs.find_one({"_id": job_id})
    if job["status"] != "finished":
        return {"error": "Week rolled back. See World Tools → Tick Manager for details."}, 500

    # Overlap the next calculation with this week's backup and rendering.
    if planner:
        planner.prepare()

    # Every completed week is a checkpoint when autosaves are enabled.
    decree = pending_decree()
    pause = bool(decree) or (bool(job["alerts"]) and games.options.get("auto_pause", True))
    notices = job["alerts"] + job["news"]
    categories = job["notice_categories"]
    ids = job["notice_ids"]
    if games.options["autosave"]:
        try:
            games.save("auto")
        except SAVE_ERRORS:
            current_app.logger.exception("Calendar backup failed")
            ids.insert(0, None)
            categories.insert(0, "realm")
            notices.insert(0, "Week saved, but checkpoint failed. Check free disk space.")
            pause = True
    return dict(**clock_state(turn), pause=pause, decree=decree, notices=notices, notice_ids=ids, categories=categories, steps=steps)
