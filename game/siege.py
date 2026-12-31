"""Settlement defenses, blockades and the transition from occupation to ownership."""
from game.calendar import WEEK
from game.accords import occupation_guard
from game.player import PLAYER_ID
from game.storage import db
from game.world import get_house_relation

BUILD = ({},{"Wood":40},{"Stone":35,"Slabs":15},{"Slabs":80,"Metal":40,"Tools":12})
MAINTAIN = ({},{"Wood":4},{"Stone":8,"Slabs":3},{"Slabs":24,"Metal":12,"Tools":4})
GENERAL = (0,25,100,200)
RANGED = (0,15,35,60)
WALLS = (("Open town", 0, 0, 0), ("Palisade", 40, 0, 13),
         ("Stone walls", 0, 35, 104), ("Citadel", 0, 0, 364))
HOLD = 4


def participants(siege):
    if not siege:
        return {}
    return siege.get("members") or {siege["army"]:siege["attacker"]}


def can_join(owner, town):
    if town.get("fogged") and town.get("siege"):
        return False
    siege = town.get("siege")
    if not siege:
        return True
    return (get_house_relation(owner,town["house"])=="war" and
            all(other==owner or get_house_relation(owner,other)!="war"
                for other in set(participants(siege).values())))


def retain(siege, active):
    members = {key:owner for key,owner in participants(siege).items() if key in active}
    if not members:
        return None
    if siege["army"] not in members:
        leader = next(iter(members))
        siege.update(army=leader,attacker=members[leader],assault=False)
    return dict(siege,members=members)


def wall_bonus(place, ranged=False):
    return (RANGED if ranged else GENERAL)[place.get("walls",0)]*place.get("wall_condition",100)/100


def maintenance(town,stock,consumption,ledger):
    level=town.get("walls",0)
    condition=town.get("wall_condition",100)
    costs=MAINTAIN[level]
    def available(k):
        return max(0,stock.get(k,0)-consumption.get(k,0))
    fraction=min([1]+[available(k)/n for k,n in costs.items()])
    def pay(bill,ratio,label):
        for k,n in bill.items():
            consumption[k]=consumption.get(k,0)+n*ratio
            if ledger is not None:
                ledger.add(k,label,-n*ratio)
    pay(costs,fraction,"Wall upkeep")
    delta=(0 if town.get("siege") else 1) if fraction==1 else -2*(1-fraction)
    changes=dict(wall_condition=min(100,max(0,condition+delta)))
    if town.get("wall_work") and not town.get("siege"):
        bill={} if town.get("prepaid_wall") else BUILD[level+1]
        changes["wall_funded"]=all(available(k)>=n for k,n in bill.items())
        if changes["wall_funded"]:
            pay(bill,1,"Wall construction")
    return changes


def affordable_wall(place, report):
    """Budget the entire build and a further season of upgraded upkeep."""
    level = place.get("walls",0)
    if level+1>=len(WALLS):
        return False
    stock = place.get("stockpiles") or {}
    weeks = WALLS[level+1][3]
    for good,cost in BUILD[level+1].items():
        margin = report.get("production",{}).get(good,0)-report.get("use",{}).get(good,0)
        margin -= report.get("exports",{}).get(good,0)
        free = stock.get(good,0)-report.get("targets",{}).get(good,0)
        upkeep = MAINTAIN[level+1].get(good,0)-MAINTAIN[level].get(good,0)
        if free < 8*cost or free + weeks*(margin-cost) < 26*max(0,upkeep-margin):
            return False
    return True


def fortify(place):
    level = place.get("walls", 0) + 1
    if level >= len(WALLS) or place.get("wall_work") or place.get("siege") or place.get("occupation"):
        raise ValueError("Construction unavailable here.")
    name, wood, stone, weeks = WALLS[level]
    db.province_details.update_one({"id":place["id"]}, {"wall_work":weeks,"wall_funded":False,"prepaid_wall":False})
    return f"{name} started at {place['name']}."


def restore(place, original):
    from game.combat import relocate
    pid = place["id"]
    owner = place["house"]
    guests=place.get("foreign_units") or []
    returning={owner}
    if (place.get("occupation") or {}).get("transferred_by"):
        # A supporting guard should not become a trespasser when peace returns the town.
        returning.update(g["owner_house"] for g in guests if g["owner_house"]!=original)
    removed=set()
    for name in returning:
        home=next((p for p in db.province_details.find({"house":name})
                   if p["id"]!=pid and not p.get("is_sea") and not p.get("occupation")),None)
        if home:
            relocate(place,name,home["id"])
            removed.add(name)
    if owner not in removed:
        from game.accords import house
        owner_id=house(owner).get("owner_id")
        guests=guests+[dict(owner_house=owner,owner_id=owner_id,unit_id=u,count=n)
                       for u,n in (place.get("units") or {}).items() if n]
    from collections import Counter
    local=Counter()
    for g in guests:
        if g["owner_house"]==original:
            local[g["unit_id"]]+=g["count"]
    db.province_details.update_one({"id":pid},dict(house=original,former_lord=None,occupation=None,
        units=dict(local),units_state=[],siege=None,
        foreign_units=[g for g in guests if g["owner_house"] not in removed|{original}],
        garrison_homes={n:pool for n,pool in place.get("garrison_homes",{}).items() if n not in removed},
        formations=[a for a in place.get("formations",[]) if a["owner_house"] not in removed]))
    if not (db.houses.find_one({"name":original}) or {}).get("capital_province_id"):
        db.houses.update_one({"name":original}, {"capital_province_id":pid})
    for route in db.player_trade_routes.find({"from":pid}):
        db.player_trade_routes.delete_one({"_id":route["_id"]})


def review(armies):
    turn = db.campaign.find_one()["turn"] + WEEK
    active = {a["army_id"] for a in armies}
    houses = {h["name"]:h for h in db.houses.find()}
    controlled = {name for name,h in houses.items() if h.get("owner_id") == PLAYER_ID}
    events = []
    plans = {s["_id"]:s for s in db.strategies.snapshot()} if turn % (8 * WEEK) == 0 else {}
    from copy import deepcopy
    for p in db.province_details.snapshot():
        if p.get("occupation") or p.get("siege"):
            p = deepcopy(p)
        pid, owner = p["id"], p.get("house")
        if not owner or p.get("is_sea"):
            continue
        town = p.get("name", pid)
        siege = p.get("siege")
        if siege and not participants(siege).keys() <= active:
            previous = set(participants(siege).values())
            siege = retain(siege,active)
            db.province_details.update_one({"id":pid}, {"siege":siege})
            if not siege and (previous | {owner}) & controlled:
                events.append(("alert", f"The siege of {town} has collapsed.", pid))
        occ = p.get("occupation")
        if occ:
            original = occ["original"]
            if not occupation_guard(p)[1] or get_house_relation(owner,original) != "war":
                restore(p, original)
                if {owner,original} & controlled:
                    events.append(("alert", f"{town} returned to {original}.", pid))
            elif not siege:
                from game.accords import acquisition_terms,conquer,plan,occupation_partners,handover
                if owner not in controlled and not occ.get("transferred_by"):
                    promise=db.promises.find_one({"pid":pid,"status":"pending"})
                    partner=promise and promise["recipient"]
                    if partner and partner in occupation_partners(owner,original):
                        message=handover(owner,pid,partner,turn)
                        if partner in controlled:
                            events.append(("alert",message,pid))
                        owner=partner
                        occ=db.province_details.find_one({"id":pid})["occupation"]
                first=occ["weeks"]==HOLD-1
                occ["weeks"]=min(HOLD,occ["weeks"]+1)
                db.province_details.update_one({"id":pid},{"occupation":occ})
                if occ["weeks"]==HOLD:
                    if owner in controlled and first:
                        events.append(("alert",f"{town} is eligible for conquest. Choose Conquer in Province.",pid))
                    if owner not in controlled:
                        limits=acquisition_terms(owner,original,pid)
                        council=plan(owner)
                        traits=council.get("traits",{})
                        appetite=traits.get("ambition",50)+(traits.get("aggression",50)-traits.get("honor",50))/3
                        if (not limits["exceeds"] or limits["promise"] or
                                appetite>75 and not council.get("emergency")):
                            message=conquer(owner,pid,turn)
                            if {original,occ.get("transferred_by"),limits["recipient"]} & controlled:
                                events.append(("alert",message,pid))
            continue
        if siege:
            continue
        if p.get("wall_work"):
            if not p.get("wall_funded"): continue
            left = p["wall_work"] - 1
            level = p.get("walls", 0) + int(left == 0)
            db.province_details.update_one({"id":pid}, {"wall_work":left, "walls":level,"wall_funded":False})
            if not left and owner in controlled:
                events.append(("news", f"{WALLS[level][0]} completed at {town}.", pid))
        elif owner not in controlled and turn >= 8 * WEEK and turn % (8 * WEEK) == 0:
            capital = houses.get(owner, {}).get("capital_province_id") == pid
            if p.get("walls",0) < (3 if capital else 1) and (capital or turn >= 24 * WEEK):
                plan = plans.get(houses.get(owner,{}).get("id"),{})
                report = plan.get("assessment",{}).get("towns",{}).get(pid,{})
                reserve = report.get("targets",{})
                _, wood, stone, _ = WALLS[p.get("walls",0)+1]
                stock = p.get("stockpiles") or {}
                if (not affordable_wall(p,report) or plan.get("emergency") or report.get("saving_housing")
                        or stock.get("Wood",0) < wood + reserve.get("Wood",0)
                        or stock.get("Stone",0) < stone + reserve.get("Stone",0)):
                    continue
                try:
                    fortify(p)
                except ValueError:
                    pass
    return events
