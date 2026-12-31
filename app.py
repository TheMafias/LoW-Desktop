"""Embedded game interface. Only a window with the launch ticket can enter."""
import base64
import mimetypes
import secrets
from threading import RLock

from flask import Flask, abort, redirect, request, Response, session, g

from app_core import filters
from game.storage import db, current_store, Store
from game.campaigns import Campaigns
from routes import register_routes


def create_app(data_dir):
    from game.version import VERSION
    app = Flask(__name__)
    app.config["GAME_VERSION"] = VERSION
    games = Campaigns(data_dir)
    app.extensions["campaigns"] = games
    games.startup()
    app.config["IMPORT_FAILED"] = games.import_failed
    app.config.update(SECRET_KEY=secrets.token_bytes(32),
                      SESSION_COOKIE_NAME="low_desktop", SESSION_COOKIE_SAMESITE="Strict")
    app.register_blueprint(filters)
    register_routes(app)
    from game.activity import install
    install(app, games)
    ticket = secrets.token_urlsafe(32)

    # Serialize mutations including campaign switches. Render concurrent panel
    # requests from a disposable snapshot, never a half-committed simulation.
    gate = RLock()
    snapshot = None

    @app.teardown_request
    def release_store(error):
        nonlocal snapshot
        token = g.pop("store_token",None)
        if token is not None:
            db.close()
            current_store.reset(token)
        if g.pop("owns_gate",False):
            snapshot = None
            gate.release()

    @app.before_request
    def desktop_access():
        nonlocal ticket, snapshot
        host = app.config["WINDOW_HOST"]
        origin = "http://" + host
        if request.host != host or request.headers.get("Origin", origin) != origin:
            abort(403)
        if ticket and request.path == "/launch/" + ticket:
            ticket = None
            session["desktop"] = True
            return redirect("/")
        if not session.get("desktop"):
            abort(403)

        if request.endpoint!="static":
            preview = snapshot if request.path=="/api/realm" and request.method=="GET" else None
            if preview is not None:
                image, g.preview_panels = preview
                copy=Store()
                copy.open(":memory:")
                g.store_token=current_store.set(copy)
                copy.connection.deserialize(image)
                g.week_preview=True
            else:
                gate.acquire()
                g.owns_gate=True
                if request.path=="/api/clock/week" and games.active and hasattr(db.connection,"serialize"):
                    from routes.panel_cache import preview_source
                    snapshot = db.connection.serialize(), preview_source()
        view = request.headers.get("X-Clock-View")
        if view and view != app.extensions.get("clock_view"):
            abort(409)
        if request.blueprint == "map_routes" and not games.active:
            return redirect("/")
        if request.blueprint == "map_routes" and request.method == "POST":
            campaign = request.headers.get("X-Campaign", request.form.get("_campaign"))
            if campaign is not None and campaign != games.active:
                abort(409)

    @app.after_request
    def offline_only(response):
        planner = app.extensions.get("next_week")
        if planner and g.get("owns_gate") and response.status_code == 200 and games.active:
            if request.path in ("/map", "/api/realm"):
                try:
                    planner.prepare()
                except Exception:
                    app.logger.exception("Could not prepare a week")
            elif request.path == "/":
                planner.discard()
        if g.get("week_preview"):
            response.headers["X-Week-Preview"]="1"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.get("/desktop/crests/<filename>")
    def desktop_crest(filename):
        crest = db.crests.find_one({"name": filename}) if games.active else None
        if not crest:
            abort(404)
        return Response(base64.b64decode(crest["image"]), mimetype=mimetypes.guess_type(filename)[0])

    return app, "/launch/" + ticket


if __name__ == "__main__":
    import runpy
    runpy.run_module("desktop", run_name="__main__")
