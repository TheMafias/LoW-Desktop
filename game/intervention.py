"""Unsolicited intervention. The neutral house chooses its side and its price."""
from game import conflicts, war_offers
from game.calendar import WEEK
from game.diplomacy import treaty
from game.player import PLAYER_ID
from game.storage import db
from game.bulletin import diplomatic_report


def motive(plan, friends, foes, power):
    views, traits = plan.get("views",{}), plan.get("traits",{})
    def opinion(name):
        return views.get(name,{}).get("opinion",0)
    rival = min(foes,key=opinion)
    friend = max(friends,key=opinion)
    hatred = max(0,-opinion(rival))
    affection = max(0,opinion(friend))
    revenge = hatred*(.45+traits.get("vengefulness",50)/125)
    loyalty = affection*(.25+traits.get("honor",50)/200)
    # A rival buried in the coalition matters, as do friends on the other side.
    divided = max(0,max(map(opinion,foes))) + max(0,-min(map(opinion,friends)))
    ours, theirs = (conflicts.total(side,power) for side in (friends,foes))
    danger = max(0,theirs-ours)/max(1,ours+theirs)
    score = (revenge+loyalty-.55*divided+.15*opinion(friends[0])
             +.15*(traits.get("aggression",50)-50)+.1*(traits.get("ambition",50)-50)
             -danger*(100-traits.get("courage",50))*.5
             -35*bool(plan.get("emergency"))-45)
    why = f"grudge against {rival}" if revenge>=loyalty else f"loyalty to {friend}"
    return score, why


def validate(a,b,c,since):
    war = treaty(b,c)
    if (not all(db.province_details.find_one({"house":n,"is_sea":{"$ne":True}}) for n in (a,b,c))
            or war.get("secondary") or war.get("since")!=since
            or db.house_relations.find_one({"house":a,"relation":"war"})
            or not conflicts.can_support(a,b,c,0)):
        raise ValueError("This house can no longer intervene in that war.")


def propose(a,b,c,form,turn,why=""):
    from game import accords, deals
    since = treaty(b,c).get("since")
    validate(a,b,c,since)
    if not conflicts.can_invite(a,b,c,turn):
        raise ValueError("That house already has a proposal or has been invited.")
    offer = war_offers.prepare(b,a,c,form,turn)
    if not (offer["amount"] or offer["promise"] or offer["wedding"]):
        raise ValueError("Choose terms or join directly.")
    if offer["good"] not in ("Gold",*deals.GOODS):
        raise ValueError("Unknown resource.")
    db.envoys.insert_one(dict(offer,kind="intervention",actor=a,recipient=b,third=c,
        since=since,due=turn+accords.REPLY,expires=turn+accords.LIFETIME,objective=why))
    conflicts.invited(a,b,c)
    return f"{a} offered to join {b} against {c}."


def price(row):
    return row["amount"] + 160*bool(row.get("wedding")) + 220*bool(row.get("promise"))


def evaluate(row,turn):
    from game.fealty import Realm
    from game.war_needs import assessment
    a,b,c = row["actor"],row["recipient"],row["third"]
    realm = Realm(turn)
    if any(n not in realm.by_name for n in (a,b,c)):
        return -1
    war = treaty(b,c)
    from game.war_recruitment import pressure
    needs = assessment(realm,war)
    urgency = pressure(needs,*conflicts.sides(b,c,war))
    value = needs.scores.get(a,0)
    leader = realm.by_name[b]
    key,remaining,cash = war_offers.budget(leader,realm.by_name[c],war["since"])
    if row["good"]=="Gold" and row["amount"]>cash:
        return -1
    if row["good"]!="Gold" and row["amount"]:
        reports = realm.plans.get(leader["id"],{}).get("assessment",{}).get("towns",{})
        if not any((p.get("stockpiles") or {}).get(row["good"],0)>=row["amount"]+
                   reports.get(p["id"],{}).get("targets",{}).get(row["good"],0)
                   for p in realm.towns if p.get("house")==b):
            return -1
    if (row.get("promise") or row.get("wedding")) and value<25-18*urgency:
        return -1
    cost = price(row)
    row.update(budget_key=key,sponsor=leader["id"],price=cost)
    return min(remaining,round(value*(10+20*urgency)))-cost


def resolve(row,accept,turn):
    a,b,c = row["actor"],row["recipient"],row["third"]
    if not accept:
        return f"{b} declined {a}'s terms. {a} remains neutral."
    war_offers.honor(b,a,c,row,turn)
    return conflicts.join(a,b,c,turn,"volunteer")


def review(turn,houses,plans,power):
    events = []
    wars = [p for p in db.house_relations.find({"relation":"war"})
            if not p.get("secondary") and p.get("aggressor")==p["house"]
            and p.get("reason")!="holdout" and p["since"]<turn]
    if not wars:
        return events
    for name,h in houses.items():
        plan = plans[name]
        if (h.get("owner_id")==PLAYER_ID or not plan.get("diplomacy")
                or h.get("summons") or h.get("envoy_after",0)>turn
                or not power.get(name) or db.house_relations.find_one({"house":name,"relation":"war"})
                or db.envoys.find_one({"actor":name,"kind":"intervention"})):
            continue
        choices = []
        for original in wars:
            # Refresh after each join, including the first supporter of a bilateral war.
            x,y = original["house"],original["target_house"]
            left,right = conflicts.sides(x,y,treaty(x,y))
            for own,foes in ((left,right),(right,left)):
                b,c = own[0],foes[0]
                from game.war_aims import interest
                score,why = motive(plan,own,foes,power)
                score+=interest(name,b,c,plan)
                if score>=-14 and conflicts.can_invite(name,b,c,turn):
                    choices.append((score,b,c,why,own+foes))
        if not choices:
            continue
        score,b,c,why,members = max(choices)
        traits = plan.get("traits",{})
        gap = (traits.get("greed",50)-50)*.15-score
        if gap<=0:
            msg = conflicts.join(name,b,c,turn,"volunteer")
            if any(houses[n].get("owner_id")==PLAYER_ID for n in members):
                events.append(diplomatic_report("news",msg+" Motivated by "+why+".",name,"Military"))
            continue
        options = war_offers.options(gap,plan,b,400,400,True)
        if traits.get("ambition",50)>=75:
            options.sort(key=lambda item:not item[1].get("promise"))
        elif traits.get("honor",50)>=75:
            options.sort(key=lambda item:not item[1].get("wedding"))
        for _,form in options:
            if form.get("promise"):
                town = next((p for p in db.province_details.find({"house":c})
                    if not p.get("is_sea") and not p.get("occupation")
                    and p["id"]!=houses[c].get("capital_province_id") and not war_offers.pending(p["id"])),None)
                if not town:
                    continue
                form["promise"] = town["id"]
            try:
                msg = propose(name,b,c,form,turn,why)
            except ValueError:
                continue
            db.houses.update_one({"id":h["id"]},{"envoy_after":turn+12*WEEK})
            h["envoy_after"] = turn+12*WEEK
            if houses[b].get("owner_id")==PLAYER_ID:
                events.append(diplomatic_report("alert",msg+" Review their terms in Diplomacy.",name,"Military"))
            break
    return events
