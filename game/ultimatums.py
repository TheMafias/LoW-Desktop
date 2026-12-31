"""One live demand per pair. Only a ratified agreement moves property."""
from game import accords, conflicts, war_aims, camps
from game.storage import db
from game.calendar import WEEK
from game.player import PLAYER_ID
from game.bulletin import diplomatic_report
from game.strategy import remember


def key(a,b):
    return "|".join(sorted((a,b)))


def pending(a,b):
    return db.ultimatums.read(_id=key(a,b))


def valid(aim):
    from game.world import get_house_relation
    a,b=aim["actor"],aim["enemy"]
    if a==b or get_house_relation(a,b)!="neutral" or conflicts.comrades(a,b):
        return False
    towns=[p for p in db.province_details.indexed(house=b) if not p.get("is_sea") and not p.get("occupation")]
    if not towns or not any(not p.get("is_sea") for p in db.province_details.indexed(house=a)):
        return False
    if aim["kind"]=="territory":
        return len(towns)>1 and any(p["id"]==aim["provinces"][0] and not p.get("siege")
            and not db.promises.read(pid=p["id"],status="pending") for p in towns)
    if aim["kind"]=="submission":
        return accords.house(b).get("overlord_id")==accords.house(a)["id"]
    return aim["kind"] in ("gold","goods")


def submit(aim,turn,prepared=False):
    a,b=aim["actor"],aim["enemy"]
    last=db.demand_history.read(_id=key(a,b)) or {}
    if pending(a,b) or last.get("retry",0)>turn or not valid(aim):
        raise ValueError("These terms are unavailable or another demand was made recently.")
    db.ultimatums.insert_one(dict(_id=key(a,b),actor=a,enemy=b,aim=aim,prepared=prepared,
        recipient=b,due=turn+WEEK,expires=turn+4*WEEK,started=turn))


def margin(row):
    a,b=row["actor"],row["enemy"]
    plan=accords.plan(b)
    traits=plan.get("traits",{})
    aim=row["aim"]
    power=conflicts.power_map()
    def resources(n):
        return power[n]+sum(.45*power[r["target_house"]] for r in db.house_relations.indexed(house=n,relation="ally")
                            if r["target_house"] not in (a,b))
    attack,defense=resources(a),resources(b)
    pressure=65*(attack-defense)/max(1,attack+defense)
    pressure+=15*row["prepared"]+20*(aim["cause"]=="legitimate")+16*bool(plan.get("emergency"))
    pressure+=.12*plan.get("views",{}).get(a,{}).get("opinion",0)
    pressure+=.20*(50-traits.get("pride",50))+.15*(50-traits.get("courage",50))
    return round(pressure-aim["value"]-8)


def finish(row,turn,result,settled=False):
    a,b=row["actor"],row["enemy"]
    db.ultimatums.delete_one({"_id":row["_id"]})
    db.demand_history.update_one({"_id":row["_id"]},dict(aim=row["aim"],result=result,
        turn=turn,retry=turn+(26 if settled else 8)*WEEK,settled=settled),upsert=True)
    h=accords.house(a)
    prep=h.get("preparation") or {}
    if prep.get("enemy")==b and settled:
        camps.close(dict(_id="prepare-"+a))
        db.houses.update_one({"name":a},dict(preparation=None,warning=None))
    return result


def protected(a,b,turn):
    last=db.demand_history.read(_id=key(a,b)) or {}
    return last.get("settled") and turn<last["retry"]


def answer(row,who,choice,turn,amount=0):
    a,b=row["actor"],row["enemy"]
    aim=row["aim"]
    if pending(a,b)!=row or who!=row["recipient"] or turn>=row["expires"] or not valid(aim):
        raise ValueError("This demand is no longer actionable.")
    if choice=="delay" and not row.get("extended") and who==b:
        db.ultimatums.update_one({"_id":row["_id"]},dict(extended=True,expires=row["expires"]+2*WEEK,due=turn+2*WEEK))
        return "Two additional weeks granted."
    if choice=="counter" and who==b and 0<amount<=accords.house(b).get("treasury",0):
        db.ultimatums.update_one({"_id":row["_id"]},dict(counter=amount,recipient=a,due=turn+WEEK,expires=turn+4*WEEK))
        return f"{b} offers {amount} gold instead."
    if choice=="refuse":
        return finish(row,turn,f"{who} refused the terms.")
    if choice!="accept":
        raise ValueError("Check the response and available gold.")
    gold=row.get("counter",aim.get("gold",0))
    if gold:
        from game.warfare import pay
        if gold>accords.house(b).get("treasury",0):
            raise ValueError("The promised gold is no longer available.")
        pay(accords.house(b),accords.house(a),gold,"Diplomatic settlement",turn)
        detail=f"{b} paid {a} {gold} gold"
    elif aim["kind"]=="territory":
        from game.siege import restore
        pid=aim["provinces"][0]
        town=db.province_details.find_one({"id":pid})
        restore(town,a)
        db.title_history.insert_one(dict(pid=pid,owner=b,acquired=a,turn=turn))
        if accords.house(b).get("capital_province_id")==pid:
            capital=next(p["id"] for p in db.province_details.indexed(house=b) if not p.get("occupation") and not p.get("is_sea"))
            db.houses.update_one({"name":b},{"capital_province_id":capital})
        detail=f"{b} ceded {town['name']} to {a}"
    elif aim["kind"]=="goods":
        from game.envoys import ship
        ship(b,a,aim["good"],aim["amount"],turn)
        detail=f"{b} sent {aim['amount']} {aim['good']} to {a}"
    else:
        from game.loyalty import adjust
        adjust(accords.house(b),20,"Submission",turn,regional=not accords.house(a).get("royal"))
        detail=f"{b} reaffirmed fealty to {a}"
    remember(a,b,"Honored settlement",10,turn,104)
    remember(b,a,"Forced concession",-15,turn,104)
    return finish(row,turn,detail+" without war.",True)


def review(turn):
    events=[]
    for row in db.ultimatums.find():
        a,b=row["actor"],row["enemy"]
        who=row["recipient"]
        if not valid(row["aim"]) or (row["prepared"] and
                (accords.house(a).get("preparation") or {}).get("enemy")!=b):
            msg=finish(row,turn,"Demand withdrawn as circumstances changed.")
        elif turn>=row["expires"]:
            msg=finish(row,turn,"The demand expired.")
        elif turn<row["due"] or accords.house(who).get("owner_id")==PLAYER_ID:
            continue
        else:
            amount=0
            if who==a:
                t=accords.plan(a).get("traits",{})
                price=row["aim"]["value"]*(5+(t.get("ambition",50)-t.get("greed",50))/30)
                choice="accept" if row["counter"]>=price else "refuse"
            else:
                score=margin(row)
                amount=min(max(0,int(accords.house(b).get("treasury",0)*.3)),max(5,row["aim"]["value"]*5))
                if row["aim"]["kind"]=="gold":amount=min(amount,row["aim"]["gold"]//2)
                choice="accept" if score>=0 else "counter" if score>=-25 and amount else "refuse"
            try:
                msg=answer(row,who,choice,turn,amount)
            except ValueError:
                msg=finish(row,turn,"The terms could not be fulfilled.")
        for actor,other in ((a,b),(b,a)):
            if accords.house(actor).get("owner_id")==PLAYER_ID:
                events.append(diplomatic_report("alert",msg,other,"Military"))
    return events


def action(a,b,form,turn):
    from game.diplomacy import war_options
    if not b or a==b or not accords.house(b):raise ValueError("Choose another house.")
    if form.get("kind")=="demand_reply":
        row=pending(a,b)
        if not row or form.get("started")!=str(row["started"]):
            raise ValueError("That offer has expired.")
        return answer(row,a,form.get("response"),turn,int(form.get("counter") or 0))

    term=form.get("term","")
    amount=int(form.get("amount") or 0)
    if term=="gold" and 0<amount<=100000:
        aim=war_aims.objective(a,b,"land",gold=amount)
    elif term.startswith("goods-") and 0<amount<=100000:
        from game.commerce import GOODS
        if term[6:] not in GOODS:raise ValueError("Choose a trade resource.")
        aim=war_aims.objective(a,b,"land",good=term[6:],amount=amount)
    elif term.startswith("town-"):
        aim=war_aims.objective(a,b,"land",term[5:])
    elif term=="submission" and "defiance" in war_options(accords.house(a),accords.house(b)):
        aim=war_aims.objective(a,b,"defiance")
    else:raise ValueError("Select terms and a positive amount for payment.")
    submit(aim,turn)
    return "Demand sent. Expect a reply next week."
