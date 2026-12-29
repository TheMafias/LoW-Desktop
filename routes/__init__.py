from flask import request
from .campaigns import menu
from .clock import clock, view_context
from game.calendar import day_label, family_date

from game.player import PLAYER_ID
from game.storage import db
from .map_routes import map_routes


def register_routes(app):
    app.register_blueprint(map_routes)

    app.register_blueprint(menu)
    app.register_blueprint(clock)
    app.add_template_filter(day_label, "game_date")
    app.add_template_filter(family_date, "family_date")

    @app.context_processor
    def local_realm():
        games = app.extensions["campaigns"]
        if not games.active:
            return {"campaign": None}
        info = db.campaign.find_one()
        base = dict(campaign=info, campaign_id=games.active,
                    background="great_marches.svg" if info.get("layout")=="great_marches" else "marches.svg" if info["scenario"] == "marches" else "Map_Background.png")
        base.update(view_context(app, info))
        if request.blueprint == "menu":
            base["controlled"] = db.houses.find_one({"owner_id": PLAYER_ID})
            return base
        houses = list(db.houses.find({"owner_id": PLAYER_ID}, {"_id": 0, "id": 1, "name": 1}).sort("name", 1))
        names = [h["name"] for h in houses if h.get("name")]
        provinces = list(db.province_details.find(
            {"house": {"$in": names}}, {"_id": 0, "id": 1, "name": 1}
        ).sort("name", 1)) if names else []
        return dict(**base, owned_houses=houses, owned_provinces=provinces, player_id=PLAYER_ID)
