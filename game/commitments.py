"""Active political ties keep their original strength until the tie ends."""
from game.storage import db
from game.strategy import remember


def refresh(turn):
    houses={h["id"]:h["name"] for h in db.houses.find()}
    active={}
    def tie(a,b,event,value,place=None):
        active[(a,b,event,place)]=value
    for row in db.marriages.find():
        x,y=row["pair"]
        for a,b in ((x,y),(y,x)):
            tie(a,b,"Dynastic marriage",15)
            if row.get("pact")!="political":
                tie(a,b,"Marriage pact",10)
    for h in db.houses.find():
        lord=houses.get(h.get("overlord_id"))
        if lord and lord!=h["name"]:
            tie(h["name"],lord,"Feudal allegiance",5)
            tie(lord,h["name"],"Sworn vassal",5)
    for row in db.house_relations.snapshot():
        if row["relation"]=="ally":
            tie(row["house"],row["target_house"],"Swore alliance",15)
    for p in db.province_details.snapshot():
        if p.get("occupation"):
            tie(p["occupation"]["original"],p["house"],"Occupied settlement",-15,p["id"])
    changes={}
    for h in db.houses.find():
        rows=(db.recollections.find_one({"_id":h["id"]}) or {}).get("events",[])
        for m in rows:
            key=h["name"],m["other"],m["event"],m.get("place")
            value=active.pop(key,None)
            if value is not None:
                if not m.get("persistent"):
                    m.update(persistent=True,impact=value)
                    changes[h["id"]]=rows
            elif m.pop("persistent",False):
                m.update(turn=turn,ruler=h.get("ruler_id"),inherited=True)
                changes[h["id"]]=rows
    for key,rows in changes.items():
        db.recollections.update_one({"_id":key},{"events":rows})
    for (a,b,label,pid),value in active.items():
        remember(a,b,label,value,turn,156,True,pid,persistent=True)
