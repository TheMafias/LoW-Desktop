"""Player-controlled training and shipbuilding order, including pending recruits."""
from game import naval
from game.player import PLAYER_ID
from game.storage import db


def priority(row):
    return row.get("training_priority", float("inf"))


def training_rows(town):
    rows = [dict(job=job, slot=i, priority=priority(job))
            for i,job in enumerate(town.get("units_state") or [])]
    pending = db.house_commands.find(dict(province_id=town["id"], owner_id=PLAYER_ID,
                                          command_type="train_unit", status="queued"))
    for cmd in pending.sort("created_at", 1):
        rows.append(dict(cmd=cmd, priority=priority(cmd)))
    return sorted(rows, key=lambda r:r["priority"])


def queue_view(town, facility):
    if facility == "port":
        rows = naval.jobs(town)
        keys = [f"{j['kind']}:{j['weeks']}" for j in rows]
    elif facility == "barracks":
        rows = training_rows(town)
        keys = []
        for row in rows:
            if "cmd" in row:
                keys.append(row["cmd"]["_id"])
            else:
                job = row["job"]
                keys.append(f"{job.get('training_id','')}:{job['unit_id']}:{job['remaining_ticks']}")
    else:
        raise ValueError("Unknown recruitment queue.")
    return rows, "|".join(keys)


def change_queue(pid, owner, form):
    with db.transaction():
        town = db.province_details.find_one({"id":pid,"house":owner})
        if not town:
            raise ValueError("Settlement ownership changed.")
        facility = form.get("facility")
        rows, version = queue_view(town, facility)
        index = form.get("slot", type=int)
        if version != form.get("version") or index is None or not 0 <= index < len(rows):
            raise ValueError("The queue changed. Review the current orders.")
        action = form.get("change")
        if action == "cancel" and facility == "port":
            ship = rows.pop(index)
            db.province_details.update_one({"id":pid},{"shipbuilding":rows})
            return naval.SHIPS[ship["kind"]]["name"] + " cancelled. No refund."
        other = index + {"up":-1, "down":1}.get(action, 0)
        if other == index or not 0 <= other < len(rows):
            raise ValueError("Cannot move that order any further.")
        rows[index], rows[other] = rows[other], rows[index]
        if facility == "port":
            db.province_details.update_one({"id":pid},{"shipbuilding":rows})
        else:
            # Pending orders still pay for recruits at the normal weekly update.
            jobs = []
            for rank,row in enumerate(rows):
                if "cmd" in row:
                    db.house_commands.update_one({"_id":row["cmd"]["_id"]},{"training_priority":rank})
                else:
                    jobs.append(dict(row["job"], training_priority=rank))
            db.province_details.update_one({"id":pid},{"units_state":jobs})
        return "Queue updated."
