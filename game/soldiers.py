"""Save upgrade and training refunds. Counts are soldiers except queued batches."""
from game.storage import db
from game.formations import roster, garrison, home_update


def cancel(town, job, queue):
    source = job.get("source")
    changes = dict(units_state=queue)
    if source:
        owner = town["house"]
        homes = garrison(town, owner, roster(town, owner)[1])
        homes.setdefault(source, []).extend(job["homes"])
        troops = town["units"]
        troops[source] = troops.get(source, 0) + len(job["homes"])
        changes.update(units=troops, garrison_homes=home_update(town, owner, homes))
    else:
        changes["population"] = town["population"] + 100
    db.province_details.update_one({"id":town["id"]},changes)


def migrate():
    from helpers.units_helper import load_all_units
    units = load_all_units()
    def scale(force):
        return {k:n*100 for k,n in (force or {}).items()}
    def expand(rows):
        return [pid for pid in rows for _ in range(100)]
    def homes(groups):
        return {k:expand(rows) for k,rows in groups.items()}
    with db.transaction():
        if db.campaign.find_one({"_id":"info"}).get("soldiers"):
            return
        for p in db.province_details.find():
            if p.get("is_sea"):
                continue
            changes = dict(units=scale(p.get("units")),wall_condition=100,
                stability_units=p.get("stability_units",sum((p.get("units") or {}).values()))*100,
                garrison_homes={h:homes(v) for h,v in p.get("garrison_homes",{}).items()},
                foreign_units=[dict(g,count=g["count"]*100) for g in p.get("foreign_units",[])],
                formations=[dict(a,force=scale(a["force"]),homes=homes(a.get("homes",{}))) for a in p.get("formations",[])],
                units_state=[])
            if p.get("wall_work"):
                changes["prepaid_wall"]=True
            for job in p.get("units_state") or []:
                for i in range(job.get("count",1)):
                    duration=units[job["unit_id"]]["training_time_ticks"]
                    changes["units_state"].append(dict(job,count=1,remaining_ticks=duration if i else job.get("remaining_ticks") or duration))
            db.province_details.update_one({"id":p["id"]},changes)
        for m in db.unit_movements.find({"status":"moving"}):
            db.unit_movements.update_one({"_id":m["_id"]},dict(count=m["count"]*100,
                recruit_towns=expand(m.get("recruit_towns",[])),movement_banked=m.get("movement_banked",0)/2))
        for row in db.battles.find():
            changes={key:scale(row[key]) for key in ("attacking","defending","attacker_losses","prisoners","fled") if isinstance(row.get(key),dict)}
            changes.update({key:100*row[key] for key in ("lost_a","lost_d") if key in row})
            db.battles.update_one({"_id":row["_id"]},changes)
        for cmd in db.house_commands.find({"status":"queued"}):
            payload=cmd.get("payload",{})
            if "force" in payload:
                db.house_commands.update_one({"_id":cmd["_id"]},{"payload":dict(payload,force=scale(payload["force"]))})
        for row in db.captives.find():
            db.captives.update_one({"_id":row["_id"]},{"force":scale(row["force"])})
        for a in db.army_supply.find():
            db.army_supply.update_one({"_id":a["_id"]},dict(stores={"Food":a.get("food",0)},reserve=3))
        db.campaign.update_one({"_id":"info"},{"soldiers":True})
