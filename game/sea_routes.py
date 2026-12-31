"""One domestic sea schedule per unordered port pair, independent of ships."""
from collections import Counter
from game import naval, customs
from game.player import PLAYER_ID
from game.storage import db
from game.rules import load_schema_defaults


def schedules(routes, places):
    # Read old individual sea orders together. Only consolidate on explicit save.
    plans = {}
    def signature(row):
        return (row["from"],row["to"],row.get("resource"),row.get("amount"),
                tuple(sorted((row.get("back") or {}).items())))
    assigned={signature(r) for r in routes if r.get("fleet_id") and not r.get("paired")
              and r.get("owner_id")==PLAYER_ID and r.get("by_sea")}
    for r in routes:
        if not r.get("by_sea") or r.get("owner_id") != PLAYER_ID:
            continue
        a,b = r["from"],r["to"]
        if not all(places.get(k,{}).get("house")==r["house_name"] for k in (a,b)):
            continue
        key = tuple(sorted((a,b)))
        plan = plans.setdefault(key,dict(a=a,b=b,out=Counter(),back=Counter(),ids=[],fleets=[],paired=bool(r.get("paired"))))
        plan["ids"].append(r["_id"])
        if r.get("fleet_waiting") and not r.get("paired") and signature(r) in assigned:
            plan["duplicate"]=True
            continue
        if r.get("fleet_id") and r["fleet_id"] not in plan["fleets"]:
            plan["fleets"].append(r["fleet_id"])
            plan.setdefault("assigned_id",r["_id"])
        out,back = (plan["out"],plan["back"]) if plan["a"]==a else (plan["back"],plan["out"])
        out.update(r["out"] if r.get("paired") else {r["resource"]:r["amount"]})
        back.update(r.get("back") or {})
    return list(plans.values())


def update(home,owner,form):
    from game import merchant_fleets as mf
    from game.deals import embargoes
    target=form.get("trade_to_id")
    places={p["id"]:p for p in db.province_details.snapshot()}
    if home==target or not all(places.get(pid,{}).get("house")==owner for pid in (home,target)):
        raise ValueError("Choose two ports belonging to the same house.")
    plans=schedules(db.player_trade_routes.snapshot(),places)
    plan=next((p for p in plans if {home,target}=={p["a"],p["b"]}),None)
    ids=plan["ids"] if plan else []
    if sorted(ids)!=sorted(filter(None,form.get("schedule_ids","").split(","))):
        raise ValueError("The route changed. Reopen Trade to refresh.")
    # The arrow changes only the leg being edited. Read the other leg and
    # all untouched resources from the saved route, never from browser state.
    forward=not plan or plan["a"]==home
    out=dict(plan["out" if forward else "back"]) if plan else {}
    back=dict(plan["back" if forward else "out"]) if plan else {}
    good=form.get("resource")
    if good not in load_schema_defaults()["resources"]:
        raise ValueError("Choose a valid resource.")
    deleting=form.get("operation")=="remove_goods"
    if deleting:
        if good not in out:
            raise ValueError("That shipment no longer exists.")
        del out[good]
    else:
        shipment=mf.goods({good:form.get("amount")})
        if not shipment:
            raise ValueError("Enter a positive whole amount.")
        out.update(shipment)
    remove=not out and not back
    if not remove:
        coast=naval.coastline()
        if not all(mf.secure(places[pid]) for pid in (home,target)) or not naval.passage(coast,home,target):
            raise ValueError("Choose two secure, connected ports.")
        rules=embargoes()[None]
        for src,dst,items in ((home,target,out),(target,home,back)):
            if any(not customs.direct(places[src],places[dst],g,rules) for g in items):
                raise ValueError("Commercial restrictions prohibit this shipment.")
        fleet_id=form.get("fleet_id") or None
        if deleting and len(plan["fleets"])==1:
            fleet_id=plan["fleets"][0]
        if fleet_id:
            fleet=db.merchant_fleets.find_one({"_id":fleet_id,"owner":owner})
            if not fleet or fleet.get("ai") or places.get(fleet["home"],{}).get("house")!=owner:
                raise ValueError("Choose your own merchant fleet.")
            if max(sum(out.values()),sum(back.values()))>mf.capacity(fleet):
                raise ValueError("Each direction must fit the fleet capacity.")
            if (fleet["home"] not in (home,target)
                    and not naval.passage(coast,fleet["home"],home)):
                raise ValueError("The fleet cannot reach these ports.")
    # Remove legacy manifest copies. A voyage already sailing has its own
    # snapshot and finishes before the revised service can depart.
    for f in db.merchant_fleets.find({"owner":owner}) if ids else ():
        keep=[r for r in f["routes"] if r.get("player_route") not in ids]
        if len(keep)!=len(f["routes"]):
            db.merchant_fleets.update_one({"_id":f["_id"]},{"routes":keep})
    for key in ids:
        db.player_trade_routes.delete_one({"_id":key})
    if remove:
        return "Sea route ended. Cargo already aboard will finish its voyage."
    if plan and plan["a"]!=home:
        home,target,out,back=target,home,back,out
    row={"from":home,"to":target,"out":out,"back":back,"owner_id":PLAYER_ID,
         "house_name":owner,"fleet_id":fleet_id,"fleet_waiting":not fleet_id,
         "by_sea":True,"per_voyage":True,"paired":True,"blocked":""}
    if ids:
        row["_id"]=plan.get("assigned_id",ids[0])
    db.player_trade_routes.insert_one(row)
    return "Route saved for "+fleet["name"]+"." if fleet_id else "Sea route saved. Awaiting fleet assignment."


def manifest(route,base):
    forward=base==route["from"]
    return dict(id="pair:"+route["_id"],pair=route["_id"],partner=route["house_name"],
                target=route["to"] if forward else route["from"],
                out=route["out" if forward else "back"],back=route["back" if forward else "out"],
                pay_home=0,pay_partner=0)
