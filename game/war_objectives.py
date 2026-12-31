"""One advisory objective per side, stored on its leader's primary war record."""
from collections import Counter, defaultdict
from game import conflicts, naval
from game.calendar import WEEK
from game.diplomacy import treaty
from game.player import PLAYER_ID
from game.storage import db


def kind(town, own, foes):
    if not town or town.get("is_sea"):
        return None
    if town.get("house") in own:
        return "Defend"
    if town.get("house") in foes:
        return "Capture"
    return None


def current(pact, land, own, foes):
    goal = pact.get("campaign_goal") or {}
    if goal and goal["kind"] == kind(land.get(goal["target"]),own,foes):
        return goal


def save(pact, goal):
    db.house_relations.update_one({"house":pact["house"],"target_house":pact["target_house"],
                                   "relation":"war","since":pact["since"]},{"campaign_goal":goal})


def publish(pact, form, turn):
    a,b = pact["house"],pact["target_house"]
    own,foes = conflicts.sides(a,b,pact)
    if pact.get("secondary") or a!=own[0] or b!=foes[0]:
        raise ValueError("Only the war leader can set this side’s objective.")
    if str(pact["since"])!=form.get("since"):
        raise ValueError("This war has changed. Review the front again.")
    from game.operations import recall
    target = form.get("objective")
    if target=="":
        recall(a,b)
        save(pact,None)
        return "Shared objective withdrawn."
    intent,_,target = (target or "").partition("|")
    town = db.province_details.find_one({"id":target}) if target else None
    action = kind(town,own,foes)
    if not action or action!=intent:
        raise ValueError("Check control of the settlement and select a matching objective.")
    if action!="Capture" or target!=(pact.get("campaign_goal") or {}).get("target"):
        recall(a,b)
    save(pact,dict(kind=action,target=target,turn=turn,replies={}))
    return f"Objective shared with your side. {action} {town['name']}."


def panel(own, foes, land):
    pact = treaty(own[0],foes[0])
    goal = current(pact,land,own,foes)
    choices = sorted((p for p in land.values() if kind(p,own,foes)),
                     key=lambda p:(p["house"],p["name"]))
    return dict(goal=goal,since=pact.get("since"),choices=choices)


def select(own,foes,land,graph,plans,houses,moving,old,turn):
    leader = own[0]
    plan = plans.get(leader,{})
    aim = (plan.get("war_objective") or {}).get("target")
    incoming = Counter()
    operations = defaultdict(set)
    for m in moving:
        if m.get("attack") and m["owner_house"] in foes:
            incoming[m["destination_province_id"]] += m["count"]
        if m.get("attack") and m["owner_house"] in own and m.get("target_house") in foes:
            operations[m["destination_province_id"]].add(m["owner_house"])
    requested = {r["target"] for r in db.field_requests.find() if r["owner"] in own
                 and r["enemy"] in foes and r["until"]>turn}
    # A march already ordered proves at least one council found a viable approach.
    # Allow two weeks to organize before switching an unsupported priority.
    redirect = (not old or (old["kind"]=="Capture" and turn-old["turn"]>=2*WEEK
                            and not operations.get(old["target"])))
    choices = []
    for pid,p in land.items():
        action = kind(p,own,foes)
        if not action:
            continue
        capital = houses.get(p["house"],{}).get("capital_province_id")==pid
        siege = (p.get("siege") or {}).get("attacker")
        if action=="Defend":
            if not incoming[pid] and siege not in foes:
                continue
            value = 75+55*capital+min(30,incoming[pid]/20)+15*(siege in foes)
        else:
            if siege and siege not in own:
                continue
            if siege and p.get("siege_secure"):
                continue
            border = any(land.get(i,{}).get("house") in own for i in graph.get(pid,()))
            reclaim = (p.get("occupation") or {}).get("original") in own
            value = (40*border+25*capital+20*naval.ready(p)+55*reclaim+45*(pid==aim)
                     +40*(siege in own)-min(35,sum((p.get("units") or {}).values())/30))
            if pid in requested and not siege:
                value += 45
            if operations.get(pid) and (redirect or (old and old["target"]==pid)):
                value += 55+10*min(3,len(operations[pid]))
        if old and old["target"]==pid:
            value += 20 if turn-old["turn"]<8*WEEK else 5
        choices.append((value,pid,action))
    if not choices:
        return None
    _,pid,action = max(choices)
    if old and old["target"]==pid:
        return old
    return dict(kind=action,target=pid,turn=turn,replies={})


def response(plan, leader, home, oath=None):
    if home:
        return 60,"Home defense"
    if plan.get("emergency"):
        return 0,"Prioritizing local needs"
    view = plan.get("views",{}).get(leader,{})
    traits = plan.get("traits",{})
    score = (view.get("trust",50)+view.get("opinion",0)*.5+
             (traits.get("honor",50)-50)*.4+(traits.get("loyalty",50)-50)*.3)
    if oath is not None:
        score = .65*score+.35*oath
    if score<30:
        return 0,"Declined"
    return min(70,round(score)),"Considering support"


def coordinate(turn,houses,plans,land,graph,moving):
    """Read the same front snapshot for all councils before any house issues orders."""
    from game.loyalty import local
    from game.visibility import Intelligence
    intel=Intelligence(land,graph,moving)
    reviews = []
    priorities = defaultdict(Counter)
    guards = defaultdict(set)
    for pact in db.house_relations.find({"relation":"war"}):
        a,b = pact["house"],pact["target_house"]
        if pact.get("secondary") or pact.get("vote") or a not in houses:
            continue
        own,foes = conflicts.sides(a,b,pact)
        if a!=own[0] or b!=foes[0]:
            continue
        known=list(intel.orders(a))
        goal = current(pact,land,own,foes)
        if houses[a].get("owner_id")!=PLAYER_ID and not (goal and db.operations.find_one(
                {"leader":a,"enemy":b,"since":pact["since"],"target":goal["target"]})):
            perceived={pid:intel.town(a,p) if p.get("house") in foes else p for pid,p in land.items()}
            for pid,p in perceived.items():
                if p.get("house") in foes and (p.get("siege") or {}).get("attacker") in own:
                    from game.field_command import siege_call
                    from helpers.units_helper import load_all_units
                    call=siege_call(p,intel,load_all_units())
                    if call and call["secure"]:
                        perceived[pid]=dict(p,siege_secure=True)
            goal = select(own,foes,perceived,graph,plans,houses,known,goal,turn)
        if not goal:
            if pact.get("campaign_goal"):
                save(pact,None)
            continue
        pid = goal["target"]
        defend = goal["kind"]=="Defend"
        targets = {pid}
        if defend:
            targets = set(graph.get(pid,()))
            targets.update(m.get("current_province_id") for m in known
                           if m.get("attack") and m["destination_province_id"]==pid and m["owner_house"] in foes)
            targets = {i for i in targets if land.get(i,{}).get("house") in foes}
        replies = {}
        for member in own:
            if member not in plans or houses[member].get("owner_id")==PLAYER_ID:
                continue
            home = defend and land[pid]["house"]==member
            guest = houses[member]
            oath = None
            if houses[a].get("royal"):
                oath = guest.get("allegiance",50)
            elif guest.get("overlord_id")==houses[a]["id"]:
                oath = local(guest)
            weight,status = response(plans[member],a,home,oath)
            if member==a:
                weight = 60
            if home:
                guards[member].add(pid)
            if weight:
                for i in targets:
                    priorities[member][i] = max(priorities[member][i],weight)
                if defend and not targets and not home:
                    status = "No enemy staging point identified"
            if member!=a:
                replies[member] = status
        goal["replies"] = replies
        reviews.append((pact,goal,targets))
    from game.operations import intelligence
    intelligence(land,graph,moving,priorities,guards)
    return priorities,guards,reviews


def report_orders(reviews, evaluated):
    if not reviews:
        return
    destinations = defaultdict(set)
    for row in db.unit_movements.find({"status":"moving"}):
        destinations[row["owner_house"]].add(row["destination_province_id"])
    for pact,goal,targets in reviews:
        for member,status in goal["replies"].items():
            if destinations[member] & targets:
                status = "Supporting the objective"
            elif status=="Considering support":
                if destinations[member]:
                    status = "Committed elsewhere"
                elif member in evaluated:
                    status = "No viable attack this week"
                else:
                    status = "Awaiting military review"
            goal["replies"][member] = status
        save(pact,goal)


def reinforce(reports, protected, land):
    for pid in protected:
        guard = reports[pid]["guard"]
        extra = max(25,round(guard["target"]*.25))
        guard["target"] += extra
        present = sum((land[pid].get("units") or {}).values())+guard["pending"]
        training = 100*sum(u.get("count",1) for u in land[pid].get("units_state",[]))
        guard["shortage"] = max(0,guard["target"]-present-training)
        guard["reason"] = "Shared defense objective"
