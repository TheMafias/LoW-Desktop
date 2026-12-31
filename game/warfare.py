"""War accounts, prisoners and negotiated settlements."""
from collections import Counter
from math import ceil

from game.calendar import WEEK
from game import conflicts
from game.player import PLAYER_ID
from game.storage import db
from game.bulletin import diplomatic_report
from game.treasury import post_gold

RANSOM = 25
TRIBUTE_WEEKS = 4


def house(name):
    return db.houses.find_one({"name":name})


def occupied(winner, loser):
    return [p for p in db.province_details.find({"house":winner})
            if (p.get("occupation") or {}).get("original") == loser]


def front(a, b, pact, turn, *, reports_for=None):
    reports = []
    war = (db.war_sides.read(_id=pact["conflict"]) if pact.get("conflict") else None) or pact
    own_side, other_side = conflicts.sides(a,b,pact)
    start = war.get("since",0)
    joined = war.get("joined",{})
    weeks = max(0,(turn-start)//WEEK)
    losses, wins, failures = Counter(), Counter(), Counter()
    def side(name):
        return a if name in own_side else b if name in other_side else None
    for battle in db.battles.snapshot():
        x,y = battle.get("attacker"),battle.get("defender")
        attackers = battle.get("attacker_losses") or {x:battle["lost_a"]}
        present = [h for h in attackers if {side(h),side(y)}=={a,b}
                   and battle.get("turn",0)>max(joined.get(h,start),joined.get(y,start))]
        if not present:
            continue
        if reports_for and reports_for.intersection([y, *present]):
            reports.append(battle)
        attacking = side(present[0])
        if not battle["won"] and (len(present)>1 or sum((battle.get("attacking") or {}).values())>=100):
            failures[attacking]+=1
        wins[attacking if battle["won"] else side(y)] += 1
        losses[attacking] += sum(attackers[h] for h in present)
        losses[side(y)] += battle["lost_d"]
    battles = 10*(wins[a]-wins[b]) + round(2*(losses[b]-losses[a])/100)
    changed, occupied_count = Counter(), Counter()
    held, lost, conquered = [], [], []
    for p in db.province_details.snapshot():
        owner = p.get("house")
        occ = p.get("occupation") or {}
        original = occ.get("original", war.get("starting_land",{}).get(p["id"]))
        if {side(owner),side(original)} != {a,b}:
            continue
        changed[side(owner)] += 1
        if not occ:
            conquered.append(p)
        if occ:
            occupied_count[side(owner)] += 1
            if original == b:
                held.append(p)
            elif original == a:
                lost.append(p)
    land = 25*(changed[a]-changed[b])
    score = max(-100,min(100,battles+land))
    own = min(100, round(4*losses[a]/100) + 12*occupied_count[b])
    enemy = min(100, round(4*losses[b]/100) + 12*occupied_count[a])
    leverage = max(0,min(100,score + (enemy-own)//2))
    prisoners = [r for r in db.captives.find() if
                 (r["holder"]==a and r["owner"] in other_side) or (r["owner"]==a and r["holder"] in other_side)]
    from game.front_power import front_power
    power = front_power(own_side,other_side)
    from game.war_outlook import signals
    outlooks=(signals(own_side,other_side,failures[a]),signals(other_side,own_side,failures[b]))
    return dict(reports=sorted(reports, key=lambda r:r.get("turn",0), reverse=True)[:20], conquered=conquered,available=available(b,own_side),concessions=available(a,other_side),
                side=own_side, opposition=other_side, leader=own_side[0]==a,
                strength=conflicts.total(own_side,power), enemy_strength=conflicts.total(other_side,power),
                outlooks=outlooks, weeks=weeks, wins=wins[a], defeats=wins[b], losses=losses[a], enemy_losses=losses[b],
                battles=battles, land=land, held=held, lost=lost, score=score, own=own, enemy=enemy,
                leverage=leverage, prisoners=prisoners, purse=max(0,int(house(b).get("treasury",0))))


def capture(holder, owner, force, escaped, turn, surrender):
    # Only units already removed from the losing side can become prisoners.
    missing = Counter(force) - Counter(escaped)
    count = sum(missing.values()) if surrender else sum(missing.values())//2
    taken = {}
    for uid,n in missing.most_common():
        if count <= 0:
            break
        taken[uid] = min(count,n)
        count -= taken[uid]
    if taken:
        db.captives.insert_one(dict(holder=holder,owner=owner,force=taken,turn=turn,
                                    price=ceil(RANSOM*sum(taken.values())/100)))
    return taken


def pay(payer, receiver, amount, label, turn):
    if amount:
        post_gold(payer, -amount, f"{label} to {receiver['name']}", turn)
        post_gold(receiver, amount, f"{label} from {payer['name']}", turn)


def release(row, turn, ransom=False):
    owner = house(row["owner"])
    home = db.province_details.find_one({"id":owner.get("capital_province_id"),"house":row["owner"]})
    home = home or db.province_details.find_one({"house":row["owner"],"is_sea":{"$ne":True}})
    if not home and not ransom:
        # A landless house may be getting its last town back in this peace.
        from game.siege import restore
        returning = occupied(row["holder"], row["owner"])
        if returning:
            restore(returning[0],row["owner"])
            home = db.province_details.find_one({"id":returning[0]["id"]})
    if not home:
        raise ValueError("The prisoners have no home settlement to return to.")
    if ransom:
        if owner.get("treasury",0) < row["price"]:
            raise ValueError("The prisoners’ house cannot afford the ransom.")
        pay(owner, house(row["holder"]), row["price"], "Ransom", turn)
    db.province_details.update_one({"id":home["id"]},
        {"units":dict(Counter(home.get("units") or {}) + Counter(row["force"]))})
    db.captives.delete_one({"_id":row["_id"]})
    return f"{sum(row['force'].values())} units returned to {home['name']}."


def release_pair(a,b,turn):
    for row in db.captives.find():
        if {row["holder"],row["owner"]} == {a,b}:
            if db.province_details.find_one({"house":row["owner"],"is_sea":{"$ne":True}}) or occupied(row["holder"],row["owner"]):
                release(row,turn)
            else:
                db.captives.delete_one({"_id":row["_id"]})


def available(owner,side):
    return [p for p in db.province_details.snapshot() if not p.get("is_sea") and
            ((p.get("occupation") or {}).get("original",p.get("house"))==owner and
             (p.get("house")==owner or p.get("house") in side))]


def terms(form,view):
    from game.commerce import GOODS
    row={}
    for field,items in (("province","available"),("cede","concessions")):
        ids=list(dict.fromkeys(form.getlist(field)))
        if set(ids)-{p["id"] for p in view[items]}:
            raise ValueError("Choose land controlled by the negotiating houses.")
        row["provinces" if field=="province" else field]=ids
    for field in ("gold","give","tribute","quantity","weekly"):
        row[field]=int(form.get(field) or 0)
        if row[field]<0:
            raise ValueError("Enter positive amounts.")
    row["good"]=form.get("good","Food")
    row["policy"]=form.get("policy","")
    row["political"]=form.get("political","")
    if (row["good"] not in GOODS or row["policy"] not in ("","embargo","transit","imports","exports")
            or row["political"] not in ("","submission","recognition","title")):
        raise ValueError("Invalid terms.")
    row["impose"]=bool(form.get("impose"))
    row["against"]=form.get("against") if row["impose"] else None
    if row["impose"] and (not row["policy"] or not house(row["against"]) or row["against"] in view["side"]+view["opposition"]):
        raise ValueError("Choose a policy and an outside house.")
    return row


def cost(offer):
    # A council estimate, never a maximum or a condition for sending terms.
    def value(pid):
        p=db.province_details.find_one({"id":pid}) or {}
        lord=house((p.get("occupation") or {}).get("original",p.get("house"))) or {}
        from game.war_aims import land_value
        return land_value(p,lord)
    from game.rules import load_trade_prices
    price=load_trade_prices()["prices"].get(offer.get("good"),1)
    return round(sum(map(value,offer["provinces"]))-sum(map(value,offer.get("cede",[])))+
        (offer["gold"]-offer.get("give",0)+TRIBUTE_WEEKS*offer["tribute"]+
         price*(offer.get("quantity",0)+TRIBUTE_WEEKS*offer.get("weekly",0)))/5+
        8*bool(offer.get("policy"))+(85 if offer.get("political")=="title" else 20*bool(offer.get("political"))))


def acceptable(offer,view,b):
    from game.accords import plan
    from game.negotiation import margin
    from game.diplomacy import treaty
    opponent = view["side"][0]
    pressure = margin(view, plan(b), opponent, treaty(opponent,b), reverse=True)
    if offer.get("quantity") or offer.get("weekly"):
        available=sum(p.get("stockpiles",{}).get(offer["good"],0) for p in view["available"] if p["house"]==b)
        if available<offer["quantity"]+offer["weekly"]*TRIBUTE_WEEKS:
            return False
    aim=treaty(opponent,b).get("aim") or {}
    if aim.get("actor")==b:
        if (aim.get("provinces") and set(aim["provinces"])<=set(offer.get("cede",[]))
                or aim.get("gold") and offer.get("give",0)>=aim["gold"]):
            pressure+=18
    return cost(offer)<=pressure and offer["gold"]<=view["purse"]


def counterproposal(offer,view,b):
    for scale in (.6,.3):
        revised=dict(offer,counter=True)
        for key in ("gold","tribute","quantity","weekly"):
            revised[key]=int(scale*offer.get(key,0))
        if scale<.5:
            revised.update(provinces=[],political="",policy="",impose=False,against=None)
        if 0<cost(revised)<cost(offer) and acceptable(revised,view,b):
            return revised


def settle(winner, loser, offer, turn):
    from game.diplomacy import peace, treaty
    pact = treaty(winner,loser)
    from game.accords import acquire
    if pact.get("vote") or pact.get("relation")!="war":
        raise ValueError("This treaty cannot be signed.")
    side,other=conflicts.sides(winner,loser,pact)
    towns={p["id"]:p for p in available(loser,side)}
    own={p["id"]:p for p in available(winner,other)}
    payer,receiver=house(loser),house(winner)
    if (set(offer["provinces"])-towns.keys() or set(offer.get("cede",[]))-own.keys()
            or offer["gold"]>max(0,payer.get("treasury",0)) or offer.get("give",0)>max(0,receiver.get("treasury",0))):
        raise ValueError("The terms are no longer available.")
    title=offer.get("political")=="title"
    if title and not (payer.get("royal") or payer.get("rank")=="Warden" and receiver.get("overlord_id")==payer["id"]):
        raise ValueError("That title is no longer available.")
    if title and not payer.get("royal"):
        from game.fealty import Realm
        realm=Realm(turn)
        if (not realm.king or receiver.get("rank")!="Minor lord"
                or (winner,realm.king["name"]) in realm.wars
                or any((winner,v["name"]) in realm.wars for v in realm.vassals(payer))):
            raise ValueError("Resolve other regional conflicts before transferring this title.")
    if offer.get("political")=="submission" and payer.get("overlord_id")!=receiver["id"]:
        raise ValueError("No applicable feudal obligation.")
    details=[]
    for pid in offer["provinces"]:
        recipient=acquire(winner,loser,towns[pid],turn)
        details.append(towns[pid]["name"]+" to "+recipient)
    for pid in offer.get("cede",[]):
        acquire(loser,winner,own[pid],turn)
    if offer.get("give"):
        pay(receiver,payer,offer["give"],"Peace concession",turn)
    if offer.get("policy"):
        from game.customs import restrict
        restrict(loser,offer.get("against") or winner,offer["policy"],offer["good"],turn,not offer.get("impose"))
    if offer.get("political")=="submission":
        from game.loyalty import adjust
        if payer.get("overlord_id")==receiver["id"]:
            adjust(payer,20,"Submission",turn,regional=not receiver.get("royal"))
    if offer.get("political")=="recognition":
        for pid in pact.get("claimed") or []:
            db.title_history.insert_one(dict(owner=winner,pid=pid,turn=turn))
    for field,count in (("quantity",1),("weekly",TRIBUTE_WEEKS)):
        if offer.get(field):
            db.subsidies.insert_one(dict(actor=loser,recipient=winner,good=offer["good"],amount=offer[field],
                                        remaining=count,total=offer[field]*count,due=turn+WEEK,reparations=True))
    if offer["gold"]:
        pay(payer,receiver,offer["gold"],"Reparations",turn)
        from game.strategy import remember
        remember(winner,loser,"Paid peace reparations",15,turn,104)
        details.append(f"{offer['gold']} gold")
    if offer["tribute"]:
        db.tributes.insert_one(dict(payer=loser, receiver=winner, amount=offer["tribute"],
                                    remaining=TRIBUTE_WEEKS, due=turn+WEEK))
        details.append(f"{offer['tribute']} gold/week for {TRIBUTE_WEEKS} weeks")
    description = f"Terms in favor of {winner} · " + ", ".join(details) if details else f"{loser} surrenders"
    message = peace(winner,loser,turn,winner=winner,terms=description)
    if title:
        if payer.get("royal"):
            from game.crown import enthrone
            message+=" "+enthrone(payer,receiver,turn)
        else:
            from game.fealty import Realm
            realm=Realm(turn)
            message+=" "+realm.appoint(realm.houses[receiver["id"]],forfeit=True)
    return message + (" " + description + "." if details else "")


def collect_tribute(turn):
    events = []
    for t in db.tributes.find():
        if t["due"] > turn:
            continue
        payer, receiver = house(t["payer"]), house(t["receiver"])
        amount = min(t["amount"], max(0,int(payer.get("treasury",0))))
        pay(payer,receiver,amount,"Tribute",turn)
        if amount < t["amount"] and PLAYER_ID in (payer.get("owner_id"),receiver.get("owner_id")):
            other = t["receiver"] if payer.get("owner_id")==PLAYER_ID else t["payer"]
            events.append(diplomatic_report("alert", f"{t['payer']} paid only {amount} of {t['amount']} tribute.", other,"Politics"))
        paid=t.get("paid",0)+amount
        if t["remaining"] == 1:
            from game.strategy import remember
            if paid:
                remember(t["receiver"],t["payer"],"Fulfilled peace tribute",15*paid/(TRIBUTE_WEEKS*t["amount"]),turn,104)
            db.tributes.delete_one({"_id":t["_id"]})
        else:
            db.tributes.update_one({"_id":t["_id"]}, dict(remaining=t["remaining"]-1,due=turn+WEEK,paid=paid))
    return events
