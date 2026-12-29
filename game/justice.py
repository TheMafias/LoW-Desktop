"""Rebel fatigue, royal judgments and voluntary grants of territory."""
from game.calendar import WEEK, date_for
from game.storage import db
from game.player import PLAYER_ID
from game.strategy import remember
from game.loyalty import adjust

YEAR = 52*WEEK


def transfer_problem(place, owner):
    if not place or place.get("is_sea") or place.get("house")!=owner["name"]:
        return "Choose land you control."
    if place["id"]==owner.get("capital_province_id"):
        return "The capital must stay with the house."
    if place.get("occupation") or place.get("siege") or place.get("foreign_units"):
        return "Resolve sieges, occupation and visiting troops first."
    if place.get("units_state") or place.get("shipbuilding") or any(place.get("fleet",{}).values()):
        return "Finish recruitment and shipbuilding and retire the fleet first."
    if not any(p["id"]!=place["id"] and not p.get("is_sea") and not p.get("occupation")
               for p in db.province_details.find({"house":owner["name"]})):
        return "Keep a home for your troops."
    if db.house_commands.find_one({"province_id":place["id"],"status":"queued"}):
        return "Resolve queued orders at this settlement first."


def transfer(owner, recipient, pid, turn, *, seized=False):
    from game.siege import restore
    from game.world import get_house_relation
    place = db.province_details.find_one({"id":pid})
    problem = transfer_problem(place,owner)
    if problem:
        raise ValueError(problem)
    if not recipient or owner["id"]==recipient["id"] or get_house_relation(owner["name"],recipient["name"])=="war":
        raise ValueError("Choose another house at peace with you.")
    db.title_history.insert_one(dict(pid=pid,owner=owner["name"],acquired=recipient["name"],turn=turn))
    restore(place,recipient["name"])
    if not db.province_details.find_one({"id":recipient.get("capital_province_id"),"house":recipient["name"]}):
        db.houses.update_one({"id":recipient["id"]},{"capital_province_id":pid})
    for route in db.player_trade_routes.find({"to":pid}):
        db.player_trade_routes.delete_one({"_id":route["_id"]})
    if seized:
        remember(owner["name"],recipient["name"],"Seized territory",-40,turn,1040,True,pid,public=True)
    else:
        remember(recipient["name"],owner["name"],"Granted land",25,turn,260,True,pid)
    return f"{place['name']} now belongs to {recipient['name']}. Troops returned to {owner['name']}."


def fatigue(h,turn,plan=None):
    remaining = h.get("recovery_until",0)-turn
    if remaining<=0:
        return 0
    pressure = min(40,10+remaining//(3*WEEK))
    traits = (plan or {}).get("traits",{})
    drive = max(traits.get("ambition",50),traits.get("vengefulness",50))
    return round(pressure*(1-max(0,drive-60)/100))


def failure(rebel,king,turn,side,defeated):
    from game.warfare import house
    from game.fealty import update
    from game.dynasty import record, month
    loser = house(rebel)
    crown = house(king)
    repeat = int(loser.get("recovery_until",0)>turn)
    update(loser,revolt_due=None,recovery_until=turn+YEAR*(2+repeat),
           no_revolt_until=turn+(26 if defeated else 13)*WEEK)
    family = db.dynasties.find_one({"_id":loser["id"]})
    if family:
        family["renown"] = max(0,family.get("renown",0)-(20 if defeated else 10))
        record(family,month(date_for(turn)),"Failed challenge to the Crown. The banners are weary.")
        db.dynasties.update_one({"_id":loser["id"]},family)
    for v in db.houses.find({"overlord_id":loser["id"]}):
        backed = v["name"] in side
        adjust(v,-12 if backed else -5,"Failed rebellion",turn,regional=True,cooldown=13)
    for name in side:
        if name!=rebel:
            remember(name,rebel,"Failed our banners",-25,turn,156,True)
    message = f"{rebel} lost standing and its banners are weary."
    if not defeated or not db.province_details.find_one({"house":rebel}):
        return message
    case = dict(rebel=loser["id"],king=crown["id"],turn=turn,ruler=loser.get("ruler_id"),side=side)
    case["_id"] = db.judgments.insert_one(case)
    if crown.get("owner_id")==PLAYER_ID:
        return message+" The Crown must pass judgment."
    choices = options(case)
    traits = (db.strategies.find_one({"_id":crown["id"]}) or {}).get("traits",{})
    priorities = ["remove","seize","fine","abdicate","prison","pardon"]
    if traits.get("compassion",50)>=80:
        priorities.insert(0,"pardon")
    elif traits.get("vengefulness",50)>80 and traits.get("compassion",50)<35:
        priorities.insert(0,"execute")
    elif traits.get("greed",50)>70:
        priorities.insert(0,"fine")
    elif traits.get("suspicion",50)>65:
        priorities[:0] = ["abdicate","prison"]
    choice = next(key for prefix in priorities for key in choices if key.startswith(prefix))
    return message+" "+sentence(crown,case["_id"],choice,turn)


def options(case):
    from game.fealty import Realm
    realm = Realm(case["turn"])
    h = realm.houses.get(case["rebel"]) or db.houses.find_one({"id":case["rebel"]})
    result = {"pardon":"Pardon · +25 allegiance"}
    fine = min(1500,max(0,int(h.get("treasury",0)))//2)
    if fine:
        result["fine"] = f"Reparations · {fine} gold"
    if realm.king and h.get("rank")=="Warden":
        for v in sorted(realm.vassals(h),key=lambda v:-v["allegiance"]):
            if (v["name"] not in case["side"] and (v["name"],realm.king["name"]) not in realm.wars
                    and not any((v["name"],other["name"]) in realm.wars for other in realm.vassals(h))):
                result["remove-"+v["id"]] = "Replace with "+v["name"]
    for p in db.province_details.find({"house":h["name"]}):
        if not transfer_problem(p,h):
            result["seize-"+p["id"]] = "Confiscate "+p["name"]
    f = db.dynasties.find_one({"_id":h["id"]})
    if f and f["ruler"]==case["ruler"]:
        result.update(prison="Imprison for 2 years",abdicate="Force abdication",execute="Execute ruler · −8 legitimacy")
    return result


def sentence(king,key,choice,turn):
    from game.fealty import Realm, legitimacy, require
    from game.dynasty import ascend, save, month, record
    from game.warfare import pay
    case = db.judgments.find_one({"_id":key,"king":king["id"]})
    require(king.get("royal") and case and choice in options(case),"That judgment is unavailable.")
    h = db.houses.find_one({"id":case["rebel"]})
    name = h["name"]
    reaction = -10
    if choice=="pardon":
        adjust(h,25,"Royal pardon",turn)
        message = f"The Crown pardoned {name}. Allegiance +25."
        reaction = 20
    elif choice=="fine":
        amount = min(1500,int(h["treasury"])//2)
        pay(h,king,amount,"Rebellion reparations",turn)
        message = f"{name} paid {amount} gold in reparations."
    elif choice.startswith("seize-"):
        message = transfer(h,king,choice[6:],turn,seized=True)
    elif choice.startswith("remove-"):
        realm = Realm(turn)
        message = realm.appoint(realm.houses[choice[7:]],forfeit=True)
    else:
        now = month(date_for(turn))
        f = db.dynasties.find_one({"_id":h["id"]})
        person = f["people"][f["ruler"]]
        if choice=="prison":
            person["prison_until"] = now+24
            message = f"{person['name']} of {name} was imprisoned for two years. A regent governs."
            record(f,now,message)
        else:
            if choice=="execute":
                person["died"] = now
                if person.get("spouse") in f["people"]:
                    f["people"][person["spouse"]].update(spouse=None,next_child=None)
                legitimacy(king,-8)
                reaction = -45
            else:
                person["retired"] = True
            message = ascend(f,now,"was executed" if choice=="execute" else "abdicated")
        save(f,now)
    remember(name,king["name"],"Royal judgment",reaction,turn,260,True)
    for peer in db.houses.find({"region":h.get("region")}):
        if h.get("region") and peer["id"] not in (h["id"],king["id"]):
            remember(peer["name"],king["name"],"Judgment of "+name,
                     5 if choice=="pardon" else -12 if choice=="execute" else -3,turn,104)
    db.judgments.delete_one({"_id":key})
    return message
