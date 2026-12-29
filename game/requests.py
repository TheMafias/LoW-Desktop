"""Player purchase requests use the same forecasts, physical freight and terms as AI deals."""
from math import ceil
from werkzeug.datastructures import MultiDict
from game import deals,naval,trade_terms as terms,customs
from game.accords import house,plan,LIFETIME,REPLY
from game.storage import db
from game.player import PLAYER_ID
from game.rules import load_trade_prices

MAX_QUOTES=3


def create(actor,form,turn):
    pid=form.get("town")
    good=form.get("good")
    amount=int(form.get("amount",0))
    duration=terms.term({},form) if form.get("weekly") else 1
    mode=form.get("mode","either")
    if (not db.province_details.find_one({"id":pid,"house":actor["name"]}) or amount<1
            or good not in deals.GOODS or mode not in ("gold","barter","either")):
        raise ValueError("Choose your receiving town, a good and a positive quantity.")
    scope=form.get("scope")
    selected=form.getlist("suppliers")
    suppliers=[h["name"] for h in db.houses.find() if h.get("owner_id")!=PLAYER_ID and (
        scope=="all" or scope=="region" and h.get("region")==actor.get("region")
        or scope=="selected" and h["name"] in selected)]
    if not suppliers:
        raise ValueError("Choose at least one other house.")
    db.purchases.insert_one(dict(buyer=actor["name"],town=pid,good=good,remaining=amount,
        amount=amount,mode=mode,duration=duration,suppliers=suppliers,due=turn+REPLY,expires=turn+LIFETIME))
    return "Request sent. Suppliers will answer next week."


def close(key):
    for row in db.trade_offers.find({"request_id":key}):
        db.trade_offers.delete_one({"_id":row["_id"]})
    db.purchases.delete_one({"_id":key})


def secure(offer,turn):
    key=offer["request_id"]
    req=db.purchases.find_one({"_id":key})
    if (not req or offer["amount"]>req["remaining"] or offer["destination"]!=req["town"]
            or offer.get("duration",1)!=req["duration"]):
        raise ValueError("Check the outstanding quantity, town and term.")
    left=req["remaining"]-offer["amount"]
    if not left:
        close(key)
        return
    db.purchases.update_one({"_id":key},{"remaining":left})
    for row in db.trade_offers.find({"request_id":key}):
        if row["_id"]!=offer["_id"] and row["amount"]>left:
            price=ceil(row["gold"]*left/row["amount"])
            payments={g:ceil(n*left/row["amount"]) for g,n in terms.payments(row).items()}
            db.trade_offers.update_one({"_id":row["_id"]},dict(amount=left,gold=price,quoted=ceil(row.get("quoted",row["gold"])*left/row["amount"]),payments=payments,counter=None))


def quote(req,name,places,houses,spare,prices,turn,network):
    target,good=req["town"],req["good"]
    buyer=req["buyer"]
    vendor=plan(name)
    view=vendor.get("views",{}).get(buyer,{})
    if view.get("opinion",0)<-40 or view.get("trust",50)<25 or vendor.get("emergency"):
        return
    weeks=req["duration"]
    best=None
    graph,sea,wars=network
    for src,p in places.items():
        if p["house"]!=name or not customs.direct(p,places[target],good) or buyer in wars.get(name,()):
            continue
        cap=min(req["remaining"],int(spare[src].get(good,0)))
        if not cap:
            continue
        road=deals.road(places,graph,sea,src,target,wars)
        if not road and not (naval.ready(p) and naval.ready(places[target])):
            continue
        if road and good!="Mounts":
            cap=min(cap,spare[src].get("Mounts",0)*deals.UNITS_PER_MOUNT)
        low,high=1,int(cap)
        while low<=high:
            n=(low+high)//2
            try:
                trip=(deals.cargo(src,target,good,n,road,places) if road else
                      deals.sea_cargo(places,naval.coastline(),src,target,good,n,naval.busy(db.caravans.find())))
                row=dict(trip,weekly=weeks>1,duration=weeks,request=False,commercial=True,
                         pair="|".join(sorted((houses[name]["id"],houses[buyer]["id"]))),
                         expires=turn+LIFETIME,request_id=req["_id"],gold=0)
                price=max(1,deals.seller_floor(row,n,vendor,prices),ceil(n*terms.worth(vendor,good,prices)+terms.freight(vendor,good,n,prices,row.get("ships"))),
                          ceil(n*terms.worth(vendor,good,prices)*(1.12-view.get("opinion",0)/1000)))
                row["gold"]=price
                row["payments"]={"Gold":price}
                if req["mode"]=="barter" or req["mode"]=="either" and houses[buyer]["treasury"]<price*weeks:
                    candidates=[g for g in deals.GOODS if g!=good and spare[target].get(g,0)*terms.worth(vendor,g,prices)>=price]
                    if not candidates:
                        raise ValueError("Insufficient barter goods")
                    g=max(candidates,key=lambda x:vendor.get("policy",{}).get("prices",{}).get(x,1))
                    row["payments"]={g:ceil(price/max(.01,terms.worth(vendor,g,prices)))}
                    row["barter"]=True
                if terms.supported_weeks(row,vendor or {"assessment":{}},None,spare,weeks)<weeks:
                    raise ValueError("Unsustainable")
                row["quoted"]=row["gold"]
                row["gold"]=row["payments"].get("Gold",0)
                deals.prepare(row,places,houses,spare)
            except ValueError:
                high=n-1
                continue
            low=n+1
            risk=sum(bool(places.get(i,{}).get("occupation")) for i in row["path"])
            score=(n/req["remaining"]+.01*view.get("trust",50)-.12*len(row["path"])-risk
                   -price/n/max(1,prices.get(good,1))+min(1,spare[src][good]/(n*weeks))*.2)
            if not best or score>best[0]:
                best=score,row
    return best


def pending(key,form,turn):
    offer=db.trade_offers.find_one({"_id":key})
    if not offer or offer.get("aid") or offer.get("amends") or not form.get("custom") or offer.get("awaiting") or turn>=offer["expires"]:
        raise ValueError("This offer is unavailable.")
    if not any(house(n).get("owner_id")==PLAYER_ID for n in deals.participants(offer)):
        raise ValueError("This offer belongs to another house.")
    if offer.get("request_id") and (form.get("town")!=offer["destination"] or
            int(form.get("duration",1))!=offer["duration"]):
        raise ValueError("Use the receiving town and term of the open request.")
    if not 1<=int(form.get("send_amount",offer["amount"]))<=offer["amount"]:
        raise ValueError("Check the proposed quantity.")
    if offer.get("request_id"):
        db.purchases.update_one({"_id":offer["request_id"]},{"expires":turn+LIFETIME+REPLY})
    db.trade_offers.update_one({"_id":key},{"awaiting":list(form.items(multi=True)),"due":turn+REPLY,
                                        "expires":max(offer["expires"],turn+2*REPLY)})
    return "Terms sent. Expect an answer next week."


def review(turn):
    events=[]
    def note(message):
        events.append(("news",message,None,"trade"))
    for r in db.trade_offers.find():
        if not r.get("awaiting") or r["due"]>turn:
            continue
        current=db.trade_offers.find_one({"_id":r["_id"]})
        if not current:
            continue
        if current["amount"]!=r["amount"] and int(MultiDict(r["awaiting"]).get("send_amount",r["amount"]))>current["amount"]:
            db.trade_offers.update_one({"_id":r["_id"]},{"awaiting":None})
            note("Another supplier filled part of your request. Review the reduced offer.")
            continue
        try:
            result=deals.respond(r["_id"],True,MultiDict(r["awaiting"]),at=turn)
            note(result if isinstance(result,str) else "New counteroffer from "+(r["receiver"] if r.get("request") else r["sender"]))
        except ValueError as exc:
            note(str(exc))
        db.trade_offers.update_one({"_id":r["_id"]},{"awaiting":None})
    for req in db.purchases.find():
        if turn>=req["expires"]:
            note("Request expired · "+req["good"])
            close(req["_id"])
            continue
        if req["due"]>turn or req.get("answered"):
            continue
        places={p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
        houses={h["name"]:h for h in db.houses.find()}
        if places.get(req["town"],{}).get("house")!=req["buyer"]:
            close(req["_id"])
            continue
        _,spare=deals.outlook(places,turn)
        terms.allocate({},spare,list(db.trade_agreements.find()))
        for offer in db.trade_offers.find():
            if offer.get("request_id"):
                for (pid,g),n in terms.bills(offer).items():
                    if pid in spare:
                        spare[pid][g]=max(0,spare[pid].get(g,0)-n*offer["duration"])
        network=(*deals.roads(places),deals.embargoes())
        prices=load_trade_prices()["prices"]
        bids=[quote(req,n,places,houses,spare,prices,turn,network) for n in req["suppliers"] if n in houses]
        chosen=sorted(filter(None,bids),key=lambda x:x[0],reverse=True)[:MAX_QUOTES]
        for _,row in chosen:
            db.trade_offers.insert_one(row)
        db.purchases.update_one({"_id":req["_id"]},{"answered":True,"expires":turn+LIFETIME})
        note(f"{req['good']} request · {len(chosen)} supplier offers" if chosen else "No viable supplier for "+req["good"])
    return events
