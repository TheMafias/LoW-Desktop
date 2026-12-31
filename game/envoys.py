"""The weekly diplomatic inbox. Unilateral actions bypass negotiation."""
from game import war_offers, intervention
from game import accords as law,customs,conflicts,deals,dynasty
from game.calendar import date_for,WEEK
from game.storage import db
from game.bulletin import diplomatic_report
from game.player import PLAYER_ID
from game.strategy import remember
from game.diplomacy import treaty,war_options
from game.warfare import pay
from game.world import get_house_relation

AID_REFUSAL=20
DEFIANCE=20
ORDER_BURDEN=5


def authority(a,b):
    issuer=law.house(a)
    return a!=b and (issuer.get("royal") or issuer.get("rank")=="Warden" and law.house(b).get("overlord_id")==issuer["id"])


def obligation(a,b):
    return (law.house(a).get("overlord_id")==law.house(b)["id"] or
            law.house(b).get("overlord_id")==law.house(a)["id"] or bool(law.bond(a,b)))


def eligible(name,turn):
    f=db.dynasties.find_one({"_id":law.house(name)["id"]})
    return [p for p in dynasty.adults(f,dynasty.month(date_for(turn))) if not p["spouse"] and not p.get("origin")] if f else []


def marriage(a,b,pact,turn):
    if pact!="mutual" or law.bond(a,b):
        raise ValueError("Choose an available marriage arrangement.")
    pair=[a,b]
    matches=[eligible(n,turn) for n in pair]
    if not all(matches):
        raise ValueError("Both houses need an unmarried adult.")
    people={}
    for name,options in zip(pair,matches):
        f=db.dynasties.find_one({"_id":law.house(name)["id"]})
        person=f["people"][options[0]["id"]]
        other=b if name==a else a
        person["spouse"]="foreign:"+other
        person["next_child"]=None
        people[name]=person["id"]
        db.dynasties.update_one({"_id":f["_id"]},{"people":f["people"]})
        remember(name,other,"Dynastic marriage",15,turn,156,persistent=True)
    db.marriages.insert_one(dict(_id="|".join(sorted(pair)),pair=pair,people=people,pact=pact))


def review_marriages():
    for row in db.marriages.find():
        members=[]
        for name,person in row["people"].items():
            f=db.dynasties.find_one({"_id":law.house(name).get("id")}) or {}
            p=f.get("people",{}).get(person,{})
            members.append((f,p))
        if any(not p or p.get("died") or not str(p.get("spouse")).startswith("foreign:") for f,p in members):
            db.marriages.delete_one({"_id":row["_id"]})
            for f,p in members:
                if str(p.get("spouse")).startswith("foreign:"):
                    p["spouse"]=None
                    db.dynasties.update_one({"_id":f["_id"]},{"people":f["people"]})


def ship(a,b,good,n,turn,relief=False,destination=None,formal=0,peace=None,*,preview=False):
    if n<=0 or get_house_relation(a,b)=="war":
        raise ValueError("No delivery possible.")
    if good=="Gold":
        if law.house(a).get("treasury",0)<n:
            raise ValueError("Insufficient gold.")
        if preview:
            return
        pay(law.house(a),law.house(b),n,"Economic support",turn)
        if relief:
            if conflicts.comrades(a,b):
                key = a+"|"+b
                past = db.war_grants.find_one({"_id":key}) or {}
                grants = [g for g in past.get("grants",[]) if g["turn"]>turn-84]
                grants.append(dict(turn=turn,amount=n))
                db.war_grants.update_one({"_id":key},dict(donor=a,recipient=b,grants=grants),upsert=True)
            customs.delivered(dict(sender=a,receiver=b,amount=n,resource=good,destination=destination,formal=formal),turn)
        return
    if good not in deals.GOODS:
        raise ValueError("Unknown resource.")
    places={p["id"]:p for p in db.province_details.snapshot() if not p.get("is_sea")}
    graph,sea=deals.roads(places)
    for src,p in places.items():
        if p["house"]!=a or p.get("stockpiles",{}).get(good,0)<n:
            continue
        for dst,t in places.items():
            if t["house"]!=b or destination and destination!=dst or not customs.direct(p,t,good):
                continue
            road=deals.road(places,graph,sea,src,dst)
            stock=p["stockpiles"].copy()
            try:
                trip=(deals.cargo(src,dst,good,n,road,places) if road else deals.sea_cargo(
                    places,deals.naval.coastline(),src,dst,good,n,deals.naval.reservations()))
                deals.reserve(stock,trip)
            except ValueError:
                continue
            if preview:
                return
            db.province_details.update_one({"id":src},{"stockpiles":stock})
            db.caravans.insert_one(dict(trip,departed=turn,support=relief,formal=formal,peace=peace))
            return
    raise ValueError("No available stock or permitted transport.")


def aid_penalty(need,provided):
    return round(AID_REFUSAL*max(0,need-provided)/need) if need else 0


def relief(row,turn,accepted,n=None):
    a,b,g=row["actor"],row["recipient"],row["good"]
    pid=row["town"]
    if not db.province_details.find_one({"house":a,"id":pid}):
        raise ValueError("The requesting town changed hands.")
    if g=="Gold":
        need=max(0,100-law.house(a).get("treasury",0))
        spare=max(0,law.house(b).get("treasury",0)-100)
    else:
        places={p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
        needs,free=deals.outlook(places,turn)
        deals.terms.allocate({},free,list(db.trade_agreements.find()))
        need=needs.get(pid,{}).get(g,0)
        spare=max((free[k].get(g,0) for k in free if places[k]["house"]==b),default=0)
    legitimate=min(row["amount"],need,spare)
    key=a+"|"+b
    if (db.aid_dates.find_one({"_id":key}) or {}).get("until",0)>turn:
        legitimate=0
    count=min(row["amount"],int(legitimate if n is None else n)) if accepted else 0
    if count>0:
        ship(b,a,g,count,turn,True,pid,legitimate if obligation(a,b) else 0)
    if legitimate and obligation(a,b):
        penalty=aid_penalty(legitimate,count)
        if penalty:
            remember(a,b,"Unfulfilled aid obligation",-penalty,turn,52,public=True)
    if legitimate:
        db.aid_dates.update_one({"_id":key},{"until":turn+8*WEEK},upsert=True)
    return f"{b} sent {max(0,count)} of {row['amount']} {g} requested by {a}."


def binding(a,b,enemy):
    if law.bond(a,b).get("pact") in ("mutual","offensive","defensive"):
        return "marriage"
    if authority(a,b):
        return "feudal"


def refuse_order(a,b,turn):
    from game.loyalty import adjust
    law.grievance(a,b,"Defiance",turn,True,"defiance")
    remember(a,b,"Defied a lawful order",-DEFIANCE,turn,156,public=True)
    adjust(law.house(b),-10,"Defied "+a,turn,regional=not law.house(a).get("royal"))


def diplomatic_score(council,a,c):
    views=council.get("views",{})
    traits=council.get("traits",{})
    v=views.get(a,{})
    score=(v.get("opinion",0)+(v.get("trust",50)-50)*.5+v.get("gratitude",0)*.25
           -v.get("resentment",0)*.3+(traits.get("honor",50)-traits.get("suspicion",50))*.2)
    if c:
        score-=views.get(c,{}).get("opinion",0)*.65
    return score


def willingness(plan, caller, enemy, relative, wars, obligation=0, payment=0):
    """Estimate the reply to a military envoy, using the same factors as an actual reply."""
    traits = plan.get("traits", {})
    score = diplomatic_score(plan, caller, enemy)
    score += obligation*.7 + min(40, payment/10) - 15
    score += max(-90, min(20, 30*(relative-1)))
    score += traits.get("courage", 50)/5 - 10
    score -= 25*bool(plan.get("emergency")) + 10*wars
    return score


def evaluate(row):
    a,b,c=row["actor"],row["recipient"],row.get("third")
    council=law.plan(b)
    traits=council.get("traits",{})
    if row["kind"] in ("assist","call"):
        power = conflicts.power_map()
        bond = 0
        if row["kind"]=="call":
            bond = law.house(b).get("allegiance" if law.house(a).get("royal") else "warden_allegiance",50)
        from game.war_aims import interest
        adjustment=interest(b,a,c,council,pledge=row.get("proposed_goal"),bound=bool(bond))
        return adjustment + willingness(council,a,c,power[a]/max(1,power[c]),len(list(conflicts.participants(b))),
                           bond,0) + war_offers.bonus(row,council,a)
    score=diplomatic_score(council,a,c)
    if row["kind"]=="order":
        score+=law.house(b).get("allegiance" if law.house(a).get("royal") else "warden_allegiance",50)*.7
    if row["kind"] in ("order","pressure"):
        score-=council.get("policy",{}).get("dependency",{}).get(c,0)
        score-=15*sum({b,c}==deals.participants(d) for d in db.trade_agreements.snapshot())
    if row["kind"]=="authorize":
        power=conflicts.power_map()
        score+=max(-90,min(20,30*(power[a]/max(1,power[c])-1)))
        score-=25*bool(council.get("emergency"))+10*len(list(conflicts.participants(b)))
        score+=traits.get("courage",50)/5-10
        score+=15 if row["cause"] in ("legitimate","defiance","retaliation") else -15
    if row["kind"]=="aid":
        score+=traits.get("compassion",50)/3-20+15*obligation(a,b)-40*bool(council.get("emergency"))
    if row["kind"]=="marriage":
        score-=10
    return score


def validate(r):
    a,b,c,k=r["actor"],r["recipient"],r.get("third"),r["kind"]
    if a==b or not law.house(b) or get_house_relation(a,b)=="war":
        raise ValueError("Choose a different house at peace with you.")
    if k=="sponsorship":
        if (law.house(b).get("owner_id")!=PLAYER_ID or not conflicts.can_invite(r["guest"],a,c,0)
                or r["since"]!=treaty(a,c).get("since")):
            raise ValueError("That invitation is no longer available.")
    if k=="intervention":
        intervention.validate(a,b,c,r["since"])
    if k in ("pressure","order","authorize","assist","call"):
        if c in (a,b) or not law.house(c):
            raise ValueError("Choose a distinct third house.")
    if k=="order" and not authority(a,b):
        raise ValueError("You cannot give this house orders.")
    if k=="authorize":
        if not authority(b,a) or get_house_relation(a,c)=="war" or r["cause"] not in war_options(law.house(a),law.house(c)):
            raise ValueError("You need an eligible liege, target and cause.")
    if k=="marriage" and law.bond(a,b):
        raise ValueError("These houses are already married.")
    if k in ("assist","call"):
        if not conflicts.can_support(b,a,c,0) or r.get("since")!=treaty(a,c).get("since"):
            raise ValueError("This house cannot join that conflict.")
        if k=="call" and not binding(a,b,c):
            raise ValueError("No applicable obligation. Request voluntary help.")
        if r.get("promise") and (not db.province_details.find_one({"house":c,"id":r["promise"],"is_sea":{"$ne":True}})
                or db.promises.find_one({"pid":r["promise"],"status":"pending"})):
            raise ValueError("Choose an unpromised enemy settlement.")
    if k=="aid" and (r["amount"]<1 or not db.province_details.find_one({"id":r["town"],"house":a})):
        raise ValueError("Select a receiving town and amount.")


def send(a,b,kind,form,turn,*,sponsored=False):
    if kind not in ("access","marriage","aid","pressure","order","call","assist","authorize","leave"):
        raise ValueError("Unknown proposal.")
    third=form.get("third")
    amount=int(form.get("amount") or 0)
    good=form.get("good","Gold")
    if amount<0 or good not in ("Gold",*deals.GOODS):
        raise ValueError("Check resource and amount.")
    row=dict(actor=a,recipient=b,kind=kind,third=third,good=good,amount=amount,
             restriction=form.get("restriction"),town=form.get("town"),cause=form.get("cause"),
             pact="mutual" if kind=="marriage" else None,promise=form.get("promise") if kind=="assist" else None,
             weekly=bool(form.get("weekly")),objective=form.get("objective","")[:120],
             due=turn+law.REPLY,expires=turn+law.LIFETIME,since=treaty(a,third).get("since") if third else None)
    if kind in ("assist","call"):
        if not conflicts.can_invite(b,a,third,turn):
            raise ValueError("That house is unavailable or already invited.")
        if sponsored and law.house(form["funded_by"]).get("owner_id")==PLAYER_ID and not form.get("approved"):
            if db.envoys.find_one({"kind":"sponsorship","guest":b,"third":third}):
                raise ValueError("Funding is already under review.")
            request=dict(form,actor=a,recipient=form["funded_by"],kind="sponsorship",guest=b,
                         since=row["since"],due=turn+law.REPLY,expires=turn+law.LIFETIME)
            validate(request)
            db.envoys.insert_one(request)
            return "Funding requested."
        source=war_offers.payer(a,third,form) if sponsored else a
        if sponsored:
            row.update(funded_by=source,approved=bool(form.get("approved")))
        row.update(war_offers.prepare(source,b,third,form,turn))
        if form.get("budget_key") and law.house(a).get("owner_id")!=PLAYER_ID:
            row.update({k:form[k] for k in ("budget_key","price","sponsor")})
    validate(row)
    if db.envoys.find_one({"actor":a,"recipient":b,"kind":kind,"third":third}):
        raise ValueError("A reply is already pending.")
    db.envoys.insert_one(row)
    if kind in ("assist","call"):
        conflicts.invited(b,a,third)
    return "Envoy dispatched. Reply due next week."


def decide(r,accept,turn,partial=None):
    validate(r)
    a,b,c,k=r["actor"],r["recipient"],r["third"],r["kind"]
    if k=="sponsorship":
        if not accept:
            return "Funding declined."
        return send(a,r["guest"],"assist",dict(r,approved=True),turn,sponsored=True)
    if k=="aid":
        return relief(r,turn,accept,partial)
    if k=="intervention":
        return intervention.resolve(r,accept,turn)
    if not accept:
        if k=="assist" and get_house_relation(a,b)=="ally":
            remember(a,b,"Declined military assistance",-5,turn,52)
        if k=="call" and binding(a,b,c)=="marriage":
            law.betrayal(a,b,turn,"Dishonored marriage pact")
            db.marriages.update_one({"_id":law.bond(a,b)["_id"]},{"pact":"political"})
        elif k in ("order","call"):
            refuse_order(a,b,turn)
            if k=="order" and law.house(a).get("royal"):
                lord=db.houses.find_one({"id":law.house(b).get("overlord_id")})
                if lord and lord.get("rank")=="Warden" and lord["name"]!=c:
                    db.directives.update_one({"issuer":a,"warden":lord["name"],"subject":b,"third":c},
                        dict(good=r["good"],restriction=r["restriction"],turn=turn),upsert=True)
                    law.grievance(lord["name"],b,"Defiance",turn,True,"defiance")
        return f"{b} refused the {k} request."
    if k=="access":
        db.passages.update_one({"guest":a,"host":b},{"since":turn},upsert=True)
    elif k=="marriage":
        marriage(a,b,r["pact"],turn)
    elif k=="leave":
        war=conflicts.group(treaty(a,c))
        if not war or not any(side[0]==b and a in side[1:] for side in war["sides"]):
            raise ValueError("No shared front.")
        db.war_sides.update_one({"_id":war["_id"]},{"excused":war.get("excused",[])+[a]})
    elif k in ("pressure","order"):
        customs.restrict(b,c,r["restriction"],r["good"],turn)
        if k=="order":
            remember(a,b,"Honored economic order",15,turn,104)
            law.resolve(a,b,"Defiance",turn)
            for order in db.directives.find({"subject":b,"third":c,"restriction":r["restriction"],"good":r["good"]}):
                for issuer in (order["issuer"],order["warden"]):
                    law.resolve(issuer,b,"Defiance",turn)
                db.directives.delete_one({"_id":order["_id"]})
            if law.plan(b).get("policy",{}).get("dependency",{}).get(c,0)>15:
                from game.loyalty import adjust
                adjust(law.house(b),-ORDER_BURDEN,"Costly economic order",turn,regional=not law.house(a).get("royal"))
    elif k=="authorize":
        law.authorize(a,c,r["cause"],b,r["objective"],turn)
    elif k in ("assist","call"):
        war_offers.honor(a,b,c,r,turn)
        message=conflicts.join(b,a,c,turn)
        if k=="call":
            remember(a,b,"Honored military alliance",25,turn,104)
        else:
            from game.policies import SETTINGS
            remember(a,b,"Answered military request",SETTINGS["assistance_opinion"],turn,104)
        db.service.insert_one(dict(actor=a,recipient=b,enemy=c,kind=k,amount=r["amount"] if r["weekly"] else 0,
                                   good=r["good"],due=turn+WEEK))
        return message
    return f"{b} accepted the {k} request."


def envoy_tab(kind):
    if kind=="marriage":
        return "Politics"
    return "Economy" if kind in ("aid","pressure","order") else "Military"


def pending_trade(key,form,turn):
    offer=db.trade_offers.find_one({"_id":key})
    if not offer or offer.get("aid") or offer.get("amends") or not form.get("custom") or offer.get("awaiting") or turn>=offer["expires"]:
        raise ValueError("This offer is unavailable.")
    if not any(law.house(n).get("owner_id")==PLAYER_ID for n in deals.participants(offer)):
        raise ValueError("This offer belongs to another house.")
    if not 1<=int(form.get("send_amount",offer["amount"]))<=offer["amount"]:
        raise ValueError("Check the proposed quantity.")
    db.trade_offers.update_one({"_id":key},{"awaiting":list(form.items(multi=True)),"due":turn+law.REPLY,
                                        "expires":max(offer["expires"],turn+2*law.REPLY)})
    return "Terms sent. Expect an answer next week."


def review_trade_replies(turn):
    from werkzeug.datastructures import MultiDict
    events=[]
    for offer in db.trade_offers.find():
        if not offer.get("awaiting") or offer["due"]>turn:
            continue
        try:
            result=deals.respond(offer["_id"],True,MultiDict(offer["awaiting"]),at=turn)
            partner=offer["receiver"] if offer.get("request") else offer["sender"]
            message=result if isinstance(result,str) else "New counteroffer from "+partner
        except ValueError as exc:
            message=str(exc)
        events.append(("news",message,None,"trade"))
        db.trade_offers.update_one({"_id":offer["_id"]},{"awaiting":None})
    return events


def review(turn):
    events=review_trade_replies(turn)
    review_marriages()
    visible=True
    def notify(msg,tab=None):
        if not visible:
            return
        partner = r["recipient"] if law.house(r["actor"]).get("owner_id")==PLAYER_ID else r["actor"]
        events.append(diplomatic_report("news",msg,partner,tab or envoy_tab(r["kind"])))
    for r in db.envoys.find():
        visible=any(law.house(n).get("owner_id")==PLAYER_ID for n in (r["actor"],r["recipient"]))
        if r["due"]>turn:
            continue
        try:
            validate(r)
        except ValueError as exc:
            notify(f"{r['kind'].title()} withdrawn. {exc}")
            db.envoys.delete_one({"_id":r["_id"]})
            continue
        if turn>=r["expires"]:
            if r["kind"] in ("order","call","aid"):
                try:
                    notify(decide(r,False,turn))
                except ValueError:
                    pass
            notify(f"{r['kind'].title()} request expired.")
        elif law.house(r["recipient"]).get("owner_id")==PLAYER_ID or r.get("counter"):
            continue
        else:
            score=intervention.evaluate(r,turn) if r["kind"]=="intervention" else evaluate(r)
            try:
                notify(decide(r,score>=0,turn))
            except ValueError as exc:
                notify(f"{r['recipient']} withdrew. {exc}")
        db.envoys.delete_one({"_id":r["_id"]})
    visible=True
    for collection in (db.subsidies,db.service):
        for r in collection.find():
            a,b=r["actor"],r["recipient"]
            if r.get("enemy") and get_house_relation(b,r["enemy"])!="war":
                collection.delete_one({"_id":r["_id"]})
                continue
            if not r["amount"] or r["due"]>turn:
                continue
            try:
                peace=None
                if r.get("reparations"):
                    peace=dict(key=r["_id"],total=r.get("total",r["amount"]*r["remaining"]))
                ship(a,b,r["good"],r["amount"],turn,not r.get("enemy") and not r.get("reparations"),peace=peace)
            except ValueError as exc:
                if r.get("enemy"):
                    law.betrayal(b,a,turn,"Unpaid wartime compensation")
                if PLAYER_ID in (law.house(a).get("owner_id"),law.house(b).get("owner_id")):
                    notify(f"Payment from {a} to {b} interrupted. {exc}","Economy")
                continue
            if r.get("remaining")==1:
                collection.delete_one({"_id":r["_id"]})
            else:
                collection.update_one({"_id":r["_id"]},{"due":turn+WEEK,"remaining":r.get("remaining",0)-1})
    for r in db.promises.find({"status":"pending"}):
        if get_house_relation(r["actor"],r["enemy"])!="war":
            p=db.province_details.find_one({"id":r["pid"]}) or {}
            if p.get("house")==r["actor"] and not p.get("occupation"):
                law.betrayal(r["recipient"],r["actor"],turn,"Withheld promised territory")
            db.promises.update_one({"_id":r["_id"]},{"status":"ended"})
    return events


def action(player,form,turn):
    a=player["name"]
    b=form.get("target")
    k=form.get("kind")
    pid=form.get("town")
    key=form.get("key")
    if k in ("demand","demand_reply"):
        from game import ultimatums
        return ultimatums.action(a,b,form,turn)
    if k=="expand_goal":
        from game.war_aims import expand
        pact=treaty(a,b)
        if pact.get("aggressor")!=a:raise ValueError("Only the attacking leader can expand its aims.")
        return expand(pact,pid,turn)
    if k=="enforce":
        order=db.directives.find_one({"_id":key,"warden":a})
        if not order:
            raise ValueError("No outstanding royal directive.")
        return send(a,order["subject"],"order",order,turn)
    if k=="handover":
        return law.handover(a,pid,b,turn)
    if k=="conquer":
        return law.conquer(a,pid,turn)
    if k=="withdraw":
        if db.subsidies.find_one({"_id":key,"actor":a}) and not db.subsidies.find_one({"_id":key}).get("reparations"):
            db.subsidies.delete_one({"_id":key})
        elif db.envoys.find_one({"_id":key,"actor":a}):
            db.envoys.delete_one({"_id":key})
        else:
            raise ValueError("Already resolved.")
        return "Withdrawn."
    if k=="policy":
        p=db.province_details.find_one({"id":pid,"house":a})
        if not p:
            raise ValueError("You do not own that town.")
        policy=p.get("commercial") or {}
        values={key:bool(form.get(key)) for key in ("trade","transit")}
        if b and b!=a and law.house(b):
            exceptions=policy.setdefault("exceptions",{})
            if form.get("clear"):
                exceptions.pop(b,None)
            else:
                exceptions[b]=values
        else:
            policy.update(values)
        db.province_details.update_one({"id":pid},{"commercial":policy})
        return "Commercial policy updated."
    if k in ("accept","reject","revise"):
        row=db.envoys.find_one({"_id":key})
        if not row or row["expires"]<=turn or a!=(row["actor"] if row.get("counter") else row["recipient"]):
            raise ValueError("This proposal is not available.")
        if k=="revise" and row.get("counter"):
            amount=int(form["amount"])
            if amount<0:
                raise ValueError("Check payment.")
            db.envoys.update_one({"_id":key},dict(amount=amount,counter=False,revised=True,due=turn+WEEK,expires=turn+law.LIFETIME))
            return "Revised terms sent."
        result="Offer declined." if row.get("counter") and k=="reject" else decide(row,k=="accept",turn,form.get("partial"))
        db.envoys.delete_one({"_id":key})
        return result
    if not law.house(b) or a==b:
        raise ValueError("Select another house.")
    if k=="restrict":
        customs.restrict(a,b,form.get("restriction"),form.get("good"),turn,bool(form.get("lift")))
        return "Restrictions updated."
    if k=="passage":
        if form.get("lift"):
            db.passages.delete_one({"host":a,"guest":b})
        else:
            if get_house_relation(a,b)=="war":
                raise ValueError("At war.")
            db.passages.update_one({"host":a,"guest":b},{"since":turn},upsert=True)
        return "Passage updated."
    if k=="subsidy":
        amount=int(form["amount"])
        if amount<=0 or form.get("good") not in ("Gold",*deals.GOODS) or get_house_relation(a,b)=="war":
            raise ValueError("Check the subsidy.")
        db.subsidies.insert_one(dict(actor=a,recipient=b,amount=amount,good=form["good"],due=turn+WEEK,
                                      remaining=deals.terms.term({},form)))
        return "Weekly support starts next week."
    if k=="intervention":
        return intervention.propose(a,b,form.get("third"),form,turn)
    if k=="join":
        return conflicts.join(a,b,form.get("third"),turn,"defense" if treaty(b,form.get("third")).get("aggressor")!=b else "banners")
    return send(a,b,k,form,turn)


def initiatives(turn):
    """Councils weigh a response once per new grievance, and solicit outside help in a crisis."""
    events=[]
    houses={h["name"]:h for h in db.houses.find()}
    reports = {r["_id"]:r for r in db.strategies.snapshot()}
    plans={h["name"]:reports.get(h["id"],{}) for h in houses.values()}
    for order in db.directives.find():
        w=order["warden"]
        if houses.get(w,{}).get("owner_id")==PLAYER_ID or order.get("referred"):
            continue
        try:
            send(w,order["subject"],"order",order,turn)
            db.directives.update_one({"_id":order["_id"]},{"referred":True})
        except ValueError:
            continue
    for g in db.grievances.find():
        a,b=g["owner"],g["target"]
        if (g.get("assessed") or a not in houses or b not in houses or houses[a].get("owner_id")==PLAYER_ID
                or g["kind"]!="retaliation" or g.get("expires") and turn>=g["expires"]):
            continue
        council=plans[a]
        if not council:
            continue
        db.grievances.update_one({"_id":g["_id"]},{"assessed":turn})
        traits=council.get("traits",{})
        view=council.get("views",{}).get(b,{})
        motive=traits.get("vengefulness",50)+view.get("resentment",0)-view.get("dependency",0)-view.get("trust",50)/2
        cost=25*sum(deals.participants(d)=={a,b} for d in db.trade_agreements.snapshot())
        if motive<=70+cost or council.get("emergency") or get_house_relation(a,b)=="war":
            continue
        kind="embargo" if motive>95+cost else "transit"
        if not db.restrictions.find_one({"actor":a,"target":b,"kind":kind}):
            customs.restrict(a,b,kind,"",turn)
            if houses[b].get("owner_id")==PLAYER_ID:
                events.append(diplomatic_report("alert",f"{a} imposed a {kind} restriction. You may retaliate.",a,"Economy"))
    for r in db.restrictions.find():
        a,b=r["actor"],r["target"]
        if a not in houses or houses[a].get("owner_id")==PLAYER_ID:
            continue
        view=plans[a].get("views",{}).get(b,{})
        if view.get("opinion",0)>15 and view.get("dependency",0)>10:
            customs.restrict(a,b,r["kind"],r["good"],turn,True)
            if houses.get(b,{}).get("owner_id")==PLAYER_ID:
                events.append(diplomatic_report("news",f"{a} lifted its {r['kind']} restriction.",a,"Economy"))
    power=conflicts.power_map()
    events.extend(intervention.review(turn,houses,plans,power))
    recruitment = None
    for a,h in houses.items():
        if h.get("owner_id")==PLAYER_ID or not plans[a].get("diplomacy") or h.get("envoy_after",0)>turn:
            continue
        council=plans[a]
        views=council.get("views",{})
        wars=[w for w in db.house_relations.indexed(house=a,relation="war") if conflicts.recruiting_front(w)]
        ties = {n:get_house_relation(a,n) for n in views if n in houses}
        choice=None
        if wars:
            from game.fealty import Realm
            from game.war_needs import assessment
            from game.war_recruitment import recruit
            if recruitment is None:
                recruitment=Realm(turn)
            for war in wars:
                choice=recruit(a,war,houses,plans,power,recruitment,assessment(recruitment,war),turn)
                if choice:
                    break
        peers=sorted((n for n in ties if ties[n]!="war"),
                     key=lambda n:views[n].get("opinion",0)+views[n].get("trust",0),reverse=True)
        for b in peers:
            if choice:
                break
            if db.envoys.read(recipient=b):
                continue
            v=views[b]
            if wars:
                enemy=wars[0]["target_house"]
                if not conflicts.can_invite(b,a,enemy,turn):
                    continue
                if any(deals.participants(d)=={b,enemy} for d in db.trade_agreements.snapshot()):
                    choice=b,"order" if authority(a,b) else "pressure",dict(third=enemy,restriction="embargo")
            elif council.get("emergency") and v.get("opinion",0)>15 and not plans[b].get("emergency"):
                requests=council.get("relief",[])
                supply=plans[b].get("assessment",{}).get("towns",{})
                request=next((r for r in requests if any(
                    t["stock"].get(r["good"],0)>t["targets"].get(r["good"],0)
                    for t in supply.values())),None)
                if requests and houses[b].get("owner_id")==PLAYER_ID:
                    # Players have no AI council. Their own reply controls dispatch.
                    request=requests[0]
                if request:
                    choice=b,"aid",dict(good=request["good"],amount=min(200,request["amount"]),town=request["town"])
                    break
                if requests:
                    continue
                risk=next(iter(council.get("assessment",{}).get("risks",[])),None)
                if risk and risk.get("gap",0)>0:
                    p=db.province_details.find_one({"house":a,"name":risk["town"]})
                    if p:
                        choice=b,"aid",dict(good=risk["good"],amount=min(200,risk["gap"]),town=p["id"])
            elif (v.get("opinion",0)>=25 and v.get("trust",0)>55 and not law.bond(a,b)
                  and eligible(a,turn) and eligible(b,turn)):
                choice=b,"marriage",dict(pact="mutual")
            if choice:
                break
        if choice:
            b,kind,details=choice
            try:
                result=send(a,b,kind,details,turn,sponsored=bool(details.get("funded_by")))
                if result=="Funding requested.":
                    events.append(diplomatic_report("alert",f"{a} requests {details['amount']} Gold to recruit {b} against {details['third']}.",a,"Military"))
            except ValueError:
                continue
            db.houses.update_one({"id":h["id"]},{"envoy_after":turn+(8 if kind=="aid" else 26)*WEEK})
            if houses[b].get("owner_id")==PLAYER_ID:
                events.append(diplomatic_report("alert",f"{a} sent a {kind} request. Review it in Diplomacy within four weeks.",a,envoy_tab(kind)))
    return events
