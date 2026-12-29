import json
from pathlib import Path
import random
from game.storage import db

SETTINGS=json.loads((Path(__file__).resolve().parents[1]/"json-data"/"realm-policy.json").read_text())
PRIORITIES=("Critical","High","Normal","Paused")


def starting_ties(seed):
    from game.contacts import land_neighbors
    from game.strategy import remember
    from game.envoys import eligible,marriage
    rng=random.Random(seed)
    borders=land_neighbors({h["name"] for h in db.houses.find()})
    bands=SETTINGS["opinion_bands"]
    paired=set()
    pairs=[]
    for a,others in sorted(borders.items()):
        for b in sorted(others):
            lo,hi,_=rng.choices(bands,weights=[v[2] for v in bands])[0]
            value=rng.randint(lo,hi)
            if value:
                remember(a,b,"Old border relations",value,0,SETTINGS["opinion_weeks"])
            if a<b:
                pairs.append((a,b))
    rng.shuffle(pairs)
    for a,b in pairs:
        if a in paired or b in paired or rng.random()>=SETTINGS["marriage_chance"]:
            continue
        if eligible(a,0) and eligible(b,0):
            marriage(a,b,rng.choice(SETTINGS["pacts"]),0)
            paired.update((a,b))
    from game.commitments import refresh
    refresh(0)


def order(pid,owner,name,priority):
    from game.economy import normalize_building_states
    place=db.province_details.find_one({"id":pid,"house":owner})
    if not place or priority not in PRIORITIES:
        raise ValueError("Select a valid project priority.")
    states=normalize_building_states(place)
    for state in states:
        if state["name"]==name and state["status"] in ("upgrading","construction"):
            state["priority"]=priority
            db.province_details.update_one({"id":pid},{"buildings_state":states})
            return name+" · "+priority
    raise ValueError("This project is no longer active.")


def prioritize(place,report,catalog,enemies):
    from game.planning import OUTPUT,costs
    from game.specialization import CATEGORY
    from game.economy import normalize_building_states
    states=normalize_building_states(place)
    projects=[]
    changed=False
    for item in states:
        if item["status"] not in ("upgrading","construction"):
            continue
        building=catalog[item["name"]]
        kind=building["class"]
        if item["status"]=="upgrading":
            building=next((b for b in catalog.values() if b["class"]==kind and b["tier"]==building["tier"]+1),building)
        good=OUTPUT.get(kind)
        priority="Normal"
        if report.get("first",{}).get(good,999)<=SETTINGS["urgent_weeks"] or (enemies and kind=="barracks") or (place.get("hunger_weeks") and kind in ("farm","port")):
            priority="Critical"
        elif kind in ("housing","port") or good in report.get("focus",[]) or (good and CATEGORY.get(good)==place.get("specialization") and place.get("specialization")):
            priority="High"
        projects.append((item,priority,costs(building,1)))
    urgent=set()
    for _,priority,cost in projects:
        if priority=="Critical":
            urgent.update(k for k,n in cost.items() if place["stockpiles"].get(k,0)<n*SETTINGS["priority_reserve_weeks"]+report["use"].get(k,0))
    recovering = report.get("recovery") or report.get("active_recovery")
    for item,priority,cost in projects:
        if priority!="Critical" and urgent.intersection(cost):
            priority="Paused"
        kind = catalog[item["name"]]["class"]
        if (recovering and kind != recovering
                and kind not in ("farm","forester","quarry","housing")
                and (item.get("priority")=="Paused" or any(
                    place["stockpiles"].get(g,0) < n+report["use"].get(g,0)
                    or (g in report["industrial_reserve"] and
                        place["stockpiles"].get(g,0)-n<report["industrial_reserve"][g])
                    for g,n in cost.items()))):
            priority = "Paused"
        if kind==recovering:
            priority = "Critical"
        if priority!=item.get("priority","Normal"):
            item["priority"]=priority
            changed=True
    if changed:
        db.province_details.update_one({"id":place["id"]},{"buildings_state":states})
        place["buildings_state"]=states
