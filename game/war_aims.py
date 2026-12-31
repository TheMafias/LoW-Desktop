"""Political objectives belong to the two leaders, independently of rally targets."""
from game.storage import db
from game.calendar import WEEK
from game.player import PLAYER_ID
from game import conflicts

SCALES=("Local dispute","Territorial war","Regional war","Major war","Kingdom crisis","Existential war")
CROWN={"revolt","succession","crown"}
LAND={"land","writ","claim","legitimate"}


def land_value(town,owner):
    return (8+town.get("population",0)/500+3*(town.get("walls") or 0)
            +len(town.get("buildings") or [])+30*(town["id"]==owner.get("capital_province_id"))
            +town.get("prosperity",0)/10)


def objective(a,b,cause,pid=None,*,gold=0,good=None,amount=0):
    from game import accords
    from game.diplomacy import REASONS
    lord=accords.house(b)
    base=dict(actor=a,enemy=b,cause=cause,kind=cause,label=REASONS.get(cause,"Defense"),
              provinces=[],value=20,defense="Preserve the status quo",expanded=False)
    if cause in CROWN:
        return dict(base,value=90,defense="Retain the crown")
    if cause=="defiance":
        return dict(base,kind="submission",label="Enforce submission",defense="Retain autonomy",value=35)
    if good:
        from game.rules import load_trade_prices
        value=round(amount*load_trade_prices()["prices"].get(good,1)/5)
        return dict(base,kind="goods",label=f"Deliver {amount} {good}",good=good,amount=amount,value=max(1,value))
    if gold or cause=="retaliation":
        gold=gold or max(25,min(150,int(lord.get("treasury",0)*.15)))
        return dict(base,kind="gold",gold=gold,label=f"Pay {gold} gold in reparations",value=max(1,round(gold/5)))
    if cause not in LAND:
        return base
    claims=accords.claims(a,b,cause)
    towns=[p for p in db.province_details.indexed(house=b) if not p.get("is_sea") and not p.get("occupation")
           and (not claims or p["id"] in claims)]
    if pid and not any(p["id"]==pid for p in towns):
        raise ValueError("Choose an eligible settlement belonging to the other house.")
    if not towns:
        return base
    town=min(towns,key=lambda p:(p["id"]!=pid,land_value(p,lord),p["id"]))
    return dict(base,kind="territory",provinces=[town["id"]],label="Cede "+town["name"],
                defense="Keep "+town["name"],value=round(land_value(town,lord)))


def primary(pact):
    if not pact.get("secondary"):
        return pact
    war=db.war_sides.read(_id=pact.get("conflict")) or {}
    if not war:return pact
    left,right=war["sides"]
    return db.house_relations.read(house=left[0],target_house=right[0]) or pact


def context(pact):
    main=primary(pact)
    attacker=main.get("aggressor") or main["house"]
    defender=main["target_house"] if main["house"]==attacker else main["house"]
    aim=main.get("aim") or dict(actor=attacker,enemy=defender,cause=main.get("reason"),
        kind="legacy",label="Existing "+str(main.get("reason") or "war")+" dispute",
        defense="Defend existing holdings",value=20,provinces=[],expanded=False)
    left,right=conflicts.sides(attacker,defender,main)
    return aim,left,right


def scale(aim,left,right):
    land=aim["provinces"]
    if land:
        holdings=sum(1 for p in db.province_details.indexed(house=aim["enemy"]) if not p.get("is_sea") and p["id"] not in land)
        if not holdings:return 5
    if aim["cause"] in CROWN:return 4
    size=len(left)+len(right)
    if size>=16 or len(land)>=3:return 3
    if size>=7 or len(land)>1 or aim["value"]>=45:return 2
    return int(bool(land) or aim["cause"] in LAND)


def describe(pact):
    aim,left,right=context(pact)
    return dict(aim,scale=SCALES[scale(aim,left,right)])


def interest(guest,caller,enemy,plan,*,pledge=None,bound=False):
    """Adjustment to the normal opinion, personality, obligation and payment roll."""
    from game import accords
    pact=db.house_relations.read(house=caller,target_house=enemy) or {}
    if pact.get("relation")=="war":
        aim,left,right=context(pact)
    elif pledge:
        aim,left,right=pledge,[caller],[enemy]
    else:return 0
    attacking=caller in left
    leader=(left if attacking else right)[0]
    guest_house=accords.house(guest)
    affected=accords.house(aim["enemy"])
    regional=bool(guest_house.get("region") and guest_house["region"]==affected.get("region"))
    kin=guest_house.get("overlord_id")==accords.house(leader).get("id") or guest_house.get("id")==accords.house(leader).get("overlord_id")
    views=plan.get("views",{})
    rival=aim["enemy"] if attacking else aim["actor"]
    opinion=views.get(rival,{}).get("opinion",0)
    local=regional or kin
    size=scale(aim,left,right)
    score=(-30,-24,-12,-5,4,10)[size]
    # Even a large coalition cannot turn an unrelated conquest into a rightful cause.
    if attacking and aim["cause"]=="land":score-=13
    if attacking and aim["cause"]=="legitimate":score+=10
    if caller!=leader:score-=18
    if not local:score-=14
    if not attacking and local:score+=18
    if bound:score+=13 if attacking else 22
    if kin:score+=10
    if aim.get("expanded"):score+=(-22 if attacking else 12)
    traits=plan.get("traits",{})
    score+=max(0,-opinion-30)*(.2+traits.get("vengefulness",50)/200)
    score+=(traits.get("aggression",50)-50)*.15
    if guest_house.get("royal") and attacking and size<3:score-=15
    if plan.get("emergency"):score-=12
    return round(score)


def held(aim):
    return bool(aim["provinces"]) and all(
        (db.province_details.read(id=p) or {}).get("house")==aim["actor"] for p in aim["provinces"])


def terms(aim):
    offer=dict(provinces=list(aim["provinces"]),gold=aim.get("gold",0),tribute=0)
    if aim["kind"]=="submission":offer.update(political="submission")
    if aim["kind"]=="goods":offer.update(good=aim["good"],quantity=aim["amount"],weekly=0)
    return offer


def adjustment(pact,house):
    aim=pact.get("aim")
    if not aim or aim["cause"] in CROWN:return 0
    if held(aim):return 18 if aim["actor"]==house else 12
    return -min(14,aim["value"]*.35) if house==aim["actor"] else 0


def settlement(pact,view,defender_margin):
    """Request only the original prize if the defending council would yield it."""
    aim=pact.get("aim")
    if not aim or aim["kind"] not in ("territory","gold","goods","submission"):return
    if aim["kind"]=="submission":
        from game import accords
        if accords.house(aim["enemy"]).get("overlord_id")!=accords.house(aim["actor"])["id"]:return
    if aim["kind"]=="territory":
        if not held(aim):return
        for pid in aim["provinces"]:
            occ=db.province_details.read(id=pid).get("occupation")
            if occ and occ.get("original")!=aim["enemy"]:return
    offer=terms(aim)
    offer["provinces"]=[pid for pid in aim["provinces"] if (db.province_details.read(id=pid) or {}).get("occupation")]
    if aim["kind"]=="goods" and sum(p.get("stockpiles",{}).get(aim["good"],0)
            for p in db.province_details.indexed(house=aim["enemy"]))<aim["amount"]:return
    score=view["score"] if view["side"][0]==aim["actor"] else -view["score"]
    if defender_margin+score+12>=aim["value"] and offer["gold"]<=max(0,(db.houses.read(name=aim["enemy"]) or {}).get("treasury",0)):
        return offer

def plan_goal(owner,order,plan,turn):
    from game import accords
    enemy=order["enemy"]
    pid=order["target"]
    house=accords.house(owner)
    target=accords.house(enemy)
    rights=accords.causes(owner,enemy,turn)
    if "defiance" in rights and target.get("overlord_id")==house["id"]:
        return objective(owner,enemy,"defiance")
    if pid in accords.claims(owner,enemy,"legitimate"):
        return objective(owner,enemy,"legitimate",pid)
    if pid in accords.claims(owner,enemy,"claim") and house.get("claims",{}).get(target["id"])=="claim":
        return objective(owner,enemy,"claim",pid)
    if "retaliation" in rights and plan.get("objective")!="Expand holdings":
        if plan.get("relief") and plan.get("distress_weeks",0)>=3:
            good=plan["relief"][0]["good"]
            from game.deals import GOODS
            if good in GOODS:
                return objective(owner,enemy,"retaliation",good=good,amount=100)
        return objective(owner,enemy,"retaliation")
    cause="writ" if target["id"] in house.get("writs",{}) else "land"
    return objective(owner,enemy,cause,pid)


def expand(pact,pid,turn):
    from game import accords
    from game.strategy import remember
    aim,left,right=context(pact)
    a,b=aim["actor"],aim["enemy"]
    town=db.province_details.read(id=pid) or {}
    if (pact.get("secondary") or pact.get("relation")!="war" or aim["kind"]!="territory"
            or aim["expanded"] or pid in aim["provinces"] or not held(aim)
            or town.get("is_sea") or (town.get("occupation") or {}).get("original",town.get("house"))!=b):
        raise ValueError("Secure the initial objective before adding one more enemy settlement.")
    aim=dict(aim,expanded=True,expanded_at=turn,provinces=aim["provinces"]+[pid],
             label=aim["label"]+" and "+town["name"],defense=aim["defense"]+" and "+town["name"],
             value=aim["value"]+round(land_value(town,accords.house(b))))
    for x,y in ((a,b),(b,a)):
        db.house_relations.update_one({"house":x,"target_house":y},dict(aim=aim,peace_by=None,terms=None))
    for name in left[1:]:
        remember(name,a,"Expanded war demands",-12,turn,104)
    return a+" expanded its demands to include "+town["name"]+"."


def review(turn):
    from game import accords,diplomacy
    from game.bulletin import diplomatic_report
    events=[]
    for pact in db.house_relations.find({"relation":"war","secondary":False}):
        aim=pact.get("aim")
        if not aim or pact["house"]!=aim["actor"] or aim["kind"]!="territory":continue
        a,b=aim["actor"],aim["enemy"]
        _,left,right=context(pact)
        council=accords.plan(a)
        traits=council.get("traits",{})
        if (not aim["expanded"] and held(aim) and accords.house(a).get("owner_id")!=PLAYER_ID
                and traits.get("ambition",50)+traits.get("greed",50)-traits.get("honor",50)>105
                and not council.get("emergency") and not pact.get("peace_by")
                and not (db.house_relations.read(house=b,target_house=a) or {}).get("peace_by")):
            choices=[p for p in db.province_details.indexed(house=b) if not p.get("is_sea")
                     and not p.get("occupation") and p["id"] not in aim["provinces"]]
            if len(choices)>1:
                extra=min(choices,key=lambda p:land_value(p,accords.house(b)))
                msg=expand(pact,extra["id"],turn)
                if any(accords.house(n).get("owner_id")==PLAYER_ID for n in left+right):
                    events.append(diplomatic_report("alert",msg,a,"Military"))
        elif aim.get("expanded") and turn>=aim["expanded_at"]+WEEK:
            war=conflicts.group(pact)
            if not war:continue
            for member in left[1:]:
                if (war["joined"].get(member,turn)>=aim["expanded_at"] or
                        accords.house(member).get("owner_id")==PLAYER_ID or
                        db.promises.read(recipient=member,status="pending",actor=a)):
                    continue
                plan=accords.plan(member)
                view=plan.get("views",{}).get(a,{})
                loyalty=view.get("opinion",0)*.35+plan.get("traits",{}).get("honor",50)*.4
                if loyalty+interest(member,a,b,plan,bound=bool(accords.bond(member,a)))<0:
                    msg=diplomacy.peace(member,b,turn)
                    war=dict(war,withdrawn=war.get("withdrawn",[])+[member])
                    db.war_sides.update_one({"_id":war["_id"]},{"withdrawn":war["withdrawn"]})
                    if any(accords.house(n).get("owner_id")==PLAYER_ID for n in left+right):
                        events.append(diplomatic_report("news",msg+" The war aims changed.",member,"Military"))
    return events
