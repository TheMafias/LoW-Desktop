from flask import Blueprint, current_app, flash, redirect, render_template, request

from game.campaigns import SAVE_ERRORS
from game.scenarios import SCENARIOS, HOUSES, SUPPLIES
from game.storage import db
from game.sound import HOUSES as SOUND_HOUSES
from game.two_mass import HOUSES as MASS_HOUSES

menu = Blueprint("menu", __name__)


def library():
    return current_app.extensions["campaigns"]


def destination():
    return "/map"


@menu.get("/")
@menu.get("/menu/<page>")
def home(page="main"):
    games = library()
    if page not in {"main", "new", "load", "save", "settings", "quickload"}:
        return redirect("/")
    if not games.active and page in {"save", "quickload"}:
        return redirect("/")
    worlds = games.library()
    selected = request.args.get("id", games.active)
    selected = next((w for w in worlds if w["id"] == selected), worlds[0] if worlds else None)
    saves = games.saves(selected["id"]) if selected and page in {"save", "load"} else []
    quick = None
    if page == "quickload":
        quick = next((s for s in games.saves(games.active) if s["slot"] == "quick" and not s.get("error")), None)
    return render_template("index.html", page=page, worlds=worlds, selected=selected, saves=saves,
                           scenarios=SCENARIOS, houses=HOUSES, sound_houses=SOUND_HOUSES, mass_houses=MASS_HOUSES, supplies=SUPPLIES, options=games.options,
                           quick=quick, resume=destination() if games.active else None)


@menu.post("/campaign/<action>")
def manage(action):
    games = library()
    form = request.form
    if action in ("new", "load", "exit"):
        current_app.extensions["clock_view"] = None
    try:
        if action == "new":
            games.new(form.get("name",""), form.get("scenario"), form.get("house"),
                      form.get("supplies","standard"))
            return redirect(destination())
        if action == "load":
            games.restore(form.get("id"), form.get("slot","current"))
            return redirect(destination())
        if action in ("manual", "quick"):
            if form.get("id") != games.active:
                raise ValueError("The active campaign changed. Reopen the save menu.")
            games.save(action, form.get("name",""))
            if request.headers.get("X-Quick-Save"):
                return {"saved": True}
            flash("Game saved.")
            return redirect("/menu/save")
        if action == "settings":
            games.configure(autosave="autosave" in form, on_exit="on_exit" in form, auto_pause="auto_pause" in form)
            flash("Settings saved.")
        if action == "exit":
            close = current_app.config.get("EXIT_GAME")
            if close:
                close()
                return "", 204
    except SAVE_ERRORS as exc:
        current_app.logger.warning("Campaign action failed: %s", exc)
        if request.headers.get("X-Quick-Save"):
            return {"saved": False}, 400
        flash(str(exc) if isinstance(exc, ValueError) else "Could not read or write this save. Check disk space or try another copy.")
        return redirect({"new": "/menu/new", "load": "/menu/load", "manual": "/menu/save"}.get(action, "/"))
    return redirect("/")
