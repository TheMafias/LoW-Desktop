"""Political consequences and independent rights. Dates are campaign days."""
from collections import Counter, defaultdict
from game.calendar import WEEK
from game.storage import db
from game.bulletin import diplomatic_report
from game.strategy import remember, ruler_backlash
from game import conflicts

GRACE = 13*WEEK
REPLY = WEEK
LIFETIME = 4*WEEK
OVERREACH = 20
AUTHORITY_FACTOR = .5
TRESPASS_MAX = 20
BETRAYAL = 50
PENALTIES = dict(imports=5,exports=5,embargo=20,transit=10)
# Target, target allies, own allies, neighbours, warden
REACTIONS = dict(land=(35,20,0,10,20), claim=(35,20,10,10,20),
                 legitimate=(20,0,10,0,0), revolt=(35,20,0,0,0),
                 crown=(35,20,0,0,0), defiance=(20,10,0,0,0),
                 defense=(20,10,0,0,0), retaliation=(20,10,0,5,10))


def house(name):
    return db.houses.find_one({"name":name}) or {}


def plan(name):
    return db.strategies.find_one({"_id":house(name).get("id")}) or {}


def grievance(a,b,reason,turn,ongoing=False,kind="retaliation"):
    key = "|".join((a,b,kind,reason))
    db.grievances.update_one({"_id":key},dict(owner=a,target=b,reason=reason,
        kind=kind,expires=None if ongoing else turn+GRACE),upsert=True)


def resolve(a,b,reason,turn):
    for g in db.grievances.find({"owner":a,"target":b,"reason":reason}):
        if g["expires"] is None:
            db.grievances.update_one({"_id":g["_id"]},{"expires":turn+GRACE})


def causes(a,b,turn):
    return {g["kind"] for g in db.grievances.indexed(owner=a,target=b)
            if g["expires"] is None or turn<g["expires"]}


def bond(a,b):
    return db.marriages.find_one({"_id":"|".join(sorted((a,b)))}) or {}


def access(a,b):
    return bool(db.passages.read(guest=a,host=b) or (db.marriages.read(_id="|".join(sorted((a,b)))) or {}).get("pact") in ("mutual","offensive","defensive"))


def reactions(a,b,cause,authority=None,world=None,*,turn=None):
    from game.contacts import land_neighbors
    houses,neighbors = world or (None,None)
    if not houses:
        houses = {h["name"]:h for h in db.houses.find()}
        neighbors = land_neighbors(houses)
    if a not in houses or b not in houses:
        return {}
    def allies(name):
        return {x["target_house"] for x in db.house_relations.indexed(house=name,relation="ally")} | {
            n for m in db.marriages.snapshot() if m["pact"]!="political" and name in m["pair"] for n in m["pair"] if n!=name}
    own,other = allies(a),allies(b)
    t,e,f,n,w = REACTIONS.get(cause,REACTIONS["land"])
    result = {}
    auth = houses.get(authority,{})
    if turn is None:
        turn = (db.campaign.find_one({"_id":"info"}) or {}).get("turn",0)
    supporters = ruler_backlash(houses[b], a, t, turn)
    for name,h in houses.items():
        if name==a:
            continue
        dislike = (db.strategies.read(_id=h["id"]) or {}).get("views",{}).get(a,{}).get("opinion",0)
        conditional = cause not in ("claim","retaliation") or dislike<0
        penalty = max(t if name==b else 0,e if name in other and (cause!="claim" or dislike<0) else 0,
                      f if name in own else 0,n if conditional and name in neighbors.get(a,()) else 0,
                      w if conditional and houses[a].get("overlord_id")==h["id"] and not h.get("royal") else 0)
        # One reaction per declaration, keeping any stronger existing consequence.
        penalty = max(penalty, supporters.get(name, 0))
        if cause=="revolt":
            if h.get("royal"):
                penalty=max(penalty,20)
            if h.get("overlord_id")==houses[b]["id"] and (dislike<0 or h.get("allegiance" if houses[b].get("royal") else "warden_allegiance",50)>=60):
                penalty=max(penalty,10)
        if cause=="crown" and (dislike<0 or h.get("allegiance",50)>50+dislike):
            penalty=max(penalty,20)
        if auth and name!=b and name not in other:
            if name==authority:
                penalty=0
            elif auth.get("royal") or auth.get("region")==h.get("region"):
                penalty=round(penalty*AUTHORITY_FACTOR)
        if penalty:
            result[name]=-penalty
    return result


def backlash(a,b,cause,turn,authority=None,beneficiaries=()):
    for name,value in reactions(a,b,cause,authority,turn=turn).items():
        if name!=b and (name==authority or name in beneficiaries):
            continue
        remember(name,a,"War against "+b+" · "+cause,value,turn,156,True)


def betrayal(a,b,turn,event):
    remember(a,b,event,-BETRAYAL,turn,520,True,public=True)
    grievance(a,b,event,turn)


def break_ties(a,b,turn):
    m=bond(a,b)
    if m and m["pact"]!="political":
        betrayal(b,a,turn,"Betrayed marriage pact")
        db.marriages.update_one({"_id":m["_id"]},{"pact":"political"})
    elif m:
        remember(b,a,"Attacked kin",-20,turn,156,public=True)
    for row in db.subsidies.find():
        if {row["actor"],row["recipient"]}=={a,b} and not row.get("reparations"):
            db.subsidies.delete_one({"_id":row["_id"]})
    for x,y in ((a,b),(b,a)):
        if db.passages.find_one({"guest":x,"host":y}):
            db.passages.delete_one({"guest":x,"host":y})
            remember(b,a,"Violated military access",-10,turn,104,public=True)


def trespass(turn):
    from game.world import military_relation
    from helpers.units_helper import load_all_units
    from game.combat import strength
    from game.player import PLAYER_ID
    troops=defaultdict(Counter)
    hosts={}
    for p in db.province_details.snapshot():
        host=hosts[p["id"]]=p.get("house")
        for g in p.get("foreign_units",[]):
            troops[host,g["owner_house"]][g["unit_id"]]+=g["count"]
    for m in db.unit_movements.indexed(status="moving"):
        troops[hosts.get(m.get("current_province_id")),m["owner_house"]][m["unit_id"]]+=m["count"]
    active=set()
    power=conflicts.power_map() if troops else {}
    units=load_all_units()
    events=[]
    for (host,guest),force in troops.items():
        if not host or host==guest or military_relation(guest,host)!="neutral" or not sum(force.values()):
            continue
        penalty=min(TRESPASS_MAX,max(1,round(5*strength(force,{},units)/max(1,power[host]))))
        from game.warnings import offense
        offense(host,guest,"passage",turn)
        active.add((host,guest))
        grievance(host,guest,"Trespass",turn,True)
        remember(host,guest,f"Unauthorized troops · week {turn//WEEK}",-penalty,turn,52,public=True)
        if PLAYER_ID in (house(host).get("owner_id"),house(guest).get("owner_id")):
            other = guest if house(host).get("owner_id")==PLAYER_ID else host
            events.append(diplomatic_report("news",f"{guest} trespassed in {host} lands (−{penalty}). {host} can retaliate.",other,"Military"))
    for g in db.grievances.find({"reason":"Trespass"}):
        if g["expires"] is None and (g["owner"],g["target"]) not in active:
            resolve(g["owner"],g["target"],"Trespass",turn)
    return events


def claims(a,b,kind):
    if kind not in ("claim", "legitimate"):
        return []
    land=[p["id"] for p in db.province_details.indexed(house=b) if not p.get("is_sea")]
    if kind=="legitimate":
        return [pid for pid in land if db.title_history.read(pid=pid,owner=a)]
    if kind=="claim":
        target=house(b)
        pid=house(a).get("fabrications",{}).get(target.get("id"),target.get("capital_province_id"))
        return [pid] if pid in land else land[:1] if not pid else []
    return []


def scope(a,b,pid):
    from game.diplomacy import treaty,REASONS
    pact=treaty(a,b)
    war=conflicts.group(pact)
    leader=war["sides"][0][0] if war else pact.get("aggressor")
    if war:
        pact=treaty(leader,war["sides"][1][0])
    kind=pact.get("reason") if a==leader or war and a in war["sides"][0] else "defense"
    covered=pid in (pact.get("claimed") or []) and a==leader
    exceeds=kind not in ("land","writ") and not covered
    promised=db.promises.find_one({"pid":pid,"status":"pending"})
    return dict(reason=REASONS.get(kind,kind),covered=covered,exceeds=exceeds,
                promise=promised and promised["recipient"],authority=pact.get("authority"))


def occupation_partners(controller,original):
    """Only participants on this same front may receive the occupation."""
    from game.diplomacy import treaty
    pact=treaty(controller,original)
    war=conflicts.group(pact)
    if not war or pact.get("relation")!="war":
        return []
    own,other=conflicts.sides(controller,original,pact)
    if controller not in own or original not in other:
        return []
    return [n for n in own if n!=controller and treaty(n,original).get("relation")=="war"
            and treaty(n,original).get("conflict")==war["_id"]]


def occupation_guard(p):
    """An allied garrison can hold a transferred town without changing allegiance."""
    troops=p.get("units") or {}
    owner=p.get("house")
    occ=p.get("occupation") or {}
    if sum(troops.values()) or not occ.get("transferred_by"):
        return owner,troops if sum(troops.values()) else {}
    allies=occupation_partners(owner,occ["original"])
    guests=defaultdict(Counter)
    for g in p.get("foreign_units") or []:
        if g["owner_house"] in allies and g["count"]>0:
            guests[g["owner_house"]][g["unit_id"]]+=g["count"]
    if not guests:
        return owner,{}
    guard=max(guests,key=lambda n:sum(guests[n].values()))
    return guard,dict(guests[guard])


def handover(controller,pid,recipient,turn):
    with db.transaction():
        p=db.province_details.find_one({"id":pid}) or {}
        occ=p.get("occupation")
        if not occ or p.get("house")!=controller or p.get("siege") or not occupation_guard(p)[1]:
            raise ValueError("Choose a garrisoned town you occupy that is not under siege.")
        if recipient not in occupation_partners(controller,occ["original"]):
            raise ValueError("Choose another house on your side of this war.")
        # Formations and recruitment histories are keyed by troop owner.
        # Reclassify the local and visiting totals without moving any soldiers.
        stationed=Counter()
        guests=[]
        for g in p.get("foreign_units") or []:
            if g["owner_house"]==recipient:
                stationed[g["unit_id"]]+=g["count"]
            else:
                guests.append(g)
        owner_id=house(controller).get("owner_id")
        for uid,n in (p.get("units") or {}).items():
            if n:
                guests.append(dict(owner_house=controller,owner_id=owner_id,unit_id=uid,count=n))
        db.province_details.update_one({"id":pid},dict(house=recipient,units=dict(stationed),
            foreign_units=guests,occupation=dict(occ,transferred_by=controller,transferred_at=turn),
            commercial={},supply_guests={}))
        for route in db.player_trade_routes.find():
            if pid in (route.get("from"),route.get("to")):
                db.player_trade_routes.delete_one({"_id":route["_id"]})
        return f"{controller} transferred the occupation of {p['name']} to {recipient}. Troops remain under their own banners."


def acquisition_terms(a,b,pid):
    terms=scope(a,b,pid)
    promised=terms["promise"]
    if promised and promised in occupation_partners(a,b):
        a=promised
        terms=scope(a,b,pid)
    affected=[b]
    liege=house(a).get("overlord_id")
    for h in db.houses.find():
        if h["name"] not in (a,b) and (h["id"]==liege or h["name"]==terms["authority"]):
            affected.append(h["name"])
    return dict(terms,recipient=a,affected=affected if terms["exceeds"] else [])


def acquire(a,b,p,turn):
    from game.siege import restore
    pid=p["id"]
    terms=acquisition_terms(a,b,pid)
    a=terms["recipient"]
    if terms["promise"]==a:
        db.promises.update_one({"pid":pid,"status":"pending"},{"status":"fulfilled"})
    if terms["affected"]:
        for observer, loss in ruler_backlash(house(b), a, OVERREACH, turn).items():
            if observer not in terms["affected"]:
                remember(observer,a,"Annexed beyond justification against "+b,-loss,turn,104,place=pid)
    for name in terms["affected"]:
        event="Annexed beyond justification" if name==b else "Exceeded war aims"
        remember(name,a,event,-OVERREACH,turn,260 if name==b else 156,True,pid)
    db.title_history.insert_one(dict(pid=pid,owner=b,acquired=a,turn=turn))
    if p["house"]==a:
        db.province_details.update_one({"id":pid},{"occupation":None,"former_lord":None})
    else:
        restore(p,a)
    if house(b).get("capital_province_id")==pid:
        home=next((x["id"] for x in db.province_details.find({"house":b}) if not x.get("occupation") and not x.get("is_sea")),None)
        db.houses.update_one({"name":b},{"capital_province_id":home})
    return a


def conquer(a,pid,turn):
    from game.siege import HOLD
    from game.world import get_house_relation
    p=db.province_details.find_one({"id":pid}) or {}
    occ=p.get("occupation") or {}
    if (p.get("house")!=a or occ.get("weeks",0)<HOLD or p.get("siege")
            or not occupation_guard(p)[1] or get_house_relation(a,occ["original"])!="war"):
        raise ValueError("Maintain a garrison for four weeks during war without a siege.")
    terms=acquisition_terms(a,occ["original"],pid)
    owner=acquire(a,occ["original"],p,turn)
    penalty=f" Beyond war aims · −{OVERREACH} opinion with "+", ".join(terms["affected"])+"." if terms["affected"] else ""
    return f"{owner} permanently acquired {p['name']}."+penalty


def authorize(actor,target,cause,issuer,objective,turn):
    from game.world import get_house_relation
    db.authorizations.update_one({"actor":actor,"target":target,"cause":cause},
        {"issuer":issuer,"objective":objective,"claimed":claims(actor,target,cause)},upsert=True)
    supporters = ruler_backlash(house(target), issuer, 20, turn)
    for h in db.houses.find():
        name=h["name"]
        if name in (actor,issuer):
            continue
        if name==target or get_house_relation(name,target)=="ally" or bond(name,target).get("pact") in ("mutual","defensive","offensive"):
            supporters[name] = 20 if name==target else 10
    for name, loss in supporters.items():
        if name != actor:
            remember(name,issuer,"Authorized war against "+target,-loss,turn,104)
