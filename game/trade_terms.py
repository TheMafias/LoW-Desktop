"""Fixed-term external trade, forward commitments and house spending limits."""
from collections import Counter
from math import ceil
from game.calendar import WEEK, date_for
from game.player import PLAYER_ID
from game.storage import db
from game.strategy import remember

MIN_TERM, MAX_TERM = 10, 52
REVIEW = 4
BREACH = 15


def term(offer, form):
    try:
        n = int(form.get("duration",offer.get("duration",MIN_TERM)))
    except (TypeError,ValueError):
        n = 0
    if not MIN_TERM <= n <= MAX_TERM:
        raise ValueError("Choose a whole number of weeks from 10 to 52.")
    return n


def standing(weeks, plan, seller):
    if len(weeks)<3 and any(m.get("other")==seller and m.get("event")=="Broke trade agreement"
                            for m in (plan or {}).get("memories",())):
        return "Unreliable"
    if len(weeks)>=10 and (plan or {}).get("policy",{}).get("dependency",{}).get(seller,0)>=40:
        return "Essential"
    return "Trusted" if len(weeks)>=10 else "Established" if len(weeks)>=3 else "Unproven"


def proposal(plan, town, good, gap, rate, trust, status):
    """Distinguish finite project bills from recurring operating costs and seasonal reserves."""
    report = (plan or {}).get("assessment",{}).get("towns",{}).get(town,{})
    bill = max(0,report.get("committed",{}).get(good,0)-report.get("stock",{}).get(good,0))
    from game.industry import purchase
    recovery = purchase(report, good)
    if recovery and not rate:
        return 0,1,recovery
    bridge = any(p.get("output")==good for p in report.get("projects",[])[:1])
    if plan and plan.get("flags",{}).get("enemies") and good in ("Metal","Mounts","Tools") and rate:
        duration,purpose = (26 if trust>=65 else 16),"Wartime supplies"
    elif bill and production(plan,town,good)>=0:
        gap = min(gap,bill)
        rate = min(max(1,rate,ceil(gap/16)),bill//MIN_TERM)
        duration = min(16,bill//max(rate,1))
        purpose = "Construction materials"
    elif bridge and rate:
        duration, purpose = 16, "Bridge supply while planning local production"
    elif good in ("Food","Wood") and (rate or gap>=MIN_TERM):
        duration = 26 if trust>=65 else 16
        rate = rate or max(1,gap//duration)
        purpose = "Seasonal provisions"
    elif rate:
        duration = 52 if status in ("Trusted","Essential") else 26
        purpose = "Recurring shortage"
    elif gap>=MIN_TERM and report and (report.get("targets",{}).get(good,0)>=MIN_TERM or
                                       good in ("Planks","Slabs","Tools","Metal")):
        duration,rate,purpose = 10,gap//10,"Rebuild working reserves"
    else:
        return 0,1,"Fill a shortfall"
    # Construction forecasts can be fractional. Floor division on a float
    # still returns a float, but shipments and contract weeks must be integers.
    rate, duration = int(rate), int(duration)
    if status=="Unreliable" or trust<40:
        return rate,1,"Trial delivery due to low trust"
    if not rate or duration<MIN_TERM:
        return 0,1,"Finish a construction order"
    return rate, min(duration,10 if trust<55 else MAX_TERM), purpose


def expiry(deal):
    # Older saves had open-ended agreements. Count elapsed shipments toward a year.
    return deal["started"]+WEEK*deal.get("duration",MAX_TERM)


def remaining(deal):
    step = WEEK*max(1,deal.get("interval",1))
    return max(0,ceil((expiry(deal)-deal["next_due"])/step))


def payments(deal):
    """Existing saves store a single price or barter good."""
    if "payments" in deal:
        return deal["payments"]
    return {deal.get("payment","Gold"):deal.get("quantity",deal.get("gold",0))}


def goods(deal):
    yield deal["origin"],deal["destination"],deal["resource"],deal["amount"]
    for good,n in payments(deal).items():
        if good!="Gold":
            yield deal["destination"],deal["origin"],good,n


def finance(house,plan,turn,agreements,book):
    """Use accumulated cash above the emergency floor, net of signed commitments."""
    account = (plan or {}).get("budget",{})
    year = date_for(turn).year
    paid = -sum(e["amount"] for e in book.get("entries",[]) if e["amount"]<0
                and e.get("year")==year and e["label"].startswith("Bought "))
    reserved = 0
    for d in agreements:
        if d["receiver"]==house["name"]:
            reserved += d["gold"]*remaining(d)
            future = d.get("successor")
            if future and future.get("signed"):
                reserved += future["gold"]*ceil(future["duration"]/max(1,future.get("interval",1)))
    # The treasury already reflects this year's purchases. Do not deduct them twice.
    floor = account.get("reserve",0)
    if (plan or {}).get("relief"):
        floor *= {"Shortage":.75,"Emergency":.25,"Collapse":0}.get(plan.get("crisis"),1)
    cash = max(0,int(house.get("treasury",0)-floor))
    return dict(limit=paid+cash,paid=paid,reserved=reserved,available=max(0,cash-reserved))


def current_budget(house,plan,turn):
    return finance(house,plan,turn,db.trade_agreements.find(),
                   db.gold_books.find_one({"_id":house["id"]}) or {})


def bills(deal):
    """Weekly physical costs per town, including mounts on both barter legs."""
    from game.caravans import mount_cost
    weekly = Counter()
    for src,_,good,amount in goods(deal):
        weekly[src,good] += amount
        if not deal.get("ships") and not deal.get("interval"):
            weekly[src,"Mounts"] += mount_cost(amount,good)
    return +weekly


def obligations(deals):
    """Current and signed future costs, indexed from the next dispatch."""
    costs = {}
    now=db.campaign.find_one()["turn"]+WEEK
    for deal in deals:
        left=remaining(deal)
        interval=max(1,deal.get("interval",1))
        start=max(0,ceil((deal["next_due"]-now)/WEEK))
        offsets=[start+i*interval for i in range(left) if start+i*interval < max(0,ceil((expiry(deal)-now)/WEEK))]
        for row,slots in ((deal,offsets),(deal.get("successor"),[])):
            if not row or (row is not deal and not row.get("signed")): continue
            if row is not deal:
                first=max(0,ceil((expiry(deal)-now)/WEEK))
                slots=list(range(first,first+row["duration"],max(1,row.get("interval",1))))
            if not slots: continue
            for (pid,g),amount in bills(row).items():
                schedule=costs.setdefault(pid,{}).setdefault(g,[])
                schedule.extend([0]*max(0,slots[-1]+1-len(schedule)))
                for week in slots: schedule[week]+=amount
    return costs


def apply_obligations(reports,costs,arrivals):
    """Protect the largest cumulative withdrawal and request domestic replenishment."""
    for pid,r in reports.items():
        r["arrivals"] = arrivals.get(pid,{})
        r["exports"] = {}
        r["pledged"] = {}
        for g,schedule in costs.get(pid,{}).items():
            if not schedule:
                continue
            income = max(0,r["production"].get(g,0)-r["use"].get(g,0))
            balance = required = 0
            for week,bill in enumerate(schedule):
                if week:
                    balance += income
                balance -= bill
                required = max(required,-balance)
            r["pledged"][g] = required
            r["exports"][g] = max(schedule)
            r["targets"][g] = r["targets"].get(g,0)+required
            if max(schedule)>income:
                # Give the best existing workshop a reason to expand too.
                producer = max(reports.values(),key=lambda p:p["production"].get(g,0))
                if producer["production"].get(g,0):
                    producer.setdefault("supplier_demand",{})[g] = max(schedule)-income


def commitments(deals):
    incoming,outgoing,rates = Counter(),Counter(),Counter()
    for d in deals:
        left = remaining(d)
        if not left:
            continue
        for src,dst,good,n in goods(d):
            interval=max(1,d.get("interval",1))
            count=min(ceil(REVIEW/interval),left)
            incoming[dst,good] += n*count
            rates[dst,good] += n/interval
            outgoing[src,good] += n*count
            if good!="Mounts" and not d.get("ships") and not d.get("interval"):
                from game.caravans import mount_cost
                outgoing[src,"Mounts"] += mount_cost(n,good)*min(REVIEW,left)
    return incoming,outgoing,rates


def allocate(needs,spare,agreements):
    incoming,outgoing,rates = commitments(agreements)
    for (pid,g),n in incoming.items():
        if g in needs.get(pid,{}):
            needs[pid][g] = max(0,needs[pid][g]-n)
    for (pid,g),n in outgoing.items():
        if g in spare.get(pid,{}):
            spare[pid][g] = max(0,spare[pid][g]-n)
    return rates


def penalties(turn):
    """Bilateral restrictions are independent of the political contact list."""
    limits = {}
    for entry in db.trade_breaches.find():
        if entry["until"]>turn:
            pair = frozenset((entry["actor"],entry["partner"]))
            limits[pair] = max(limits.get(pair,0),entry["level"])
    return limits


def next_penalty(deal,actor,turn):
    partner = next(n for n in (deal["sender"],deal["receiver"]) if n!=actor)
    key = actor+"|"+partner
    row = db.trade_breaches.find_one({"_id":key}) or {}
    dates = [day for day in row.get("dates",[]) if 0<=turn-day<52*WEEK]
    level = min(3,len(dates)+1)
    return dict(_id=key,partner=partner,actor=actor,dates=dates+[turn],level=level,
                impact=BREACH,until=turn+(13,26,52)[level-1]*WEEK)


def breach(deal,actor,turn):
    if remaining(deal) and turn<expiry(deal):
        entry = next_penalty(deal,actor,turn)
        db.trade_breaches.update_one({"_id":entry["_id"]},entry,upsert=True)
        partner = entry["partner"]
        ledger = db.imports.find_one({"_id":partner}) or {}
        broken = dict(ledger.get("broken",{}))
        broken[actor] = turn
        db.imports.update_one({"_id":partner},{"history":ledger.get("history",[]),"broken":broken},upsert=True)
        from game.accords import grievance
        grievance(partner,actor,"Trade breach",turn)
        remember(partner,actor,"Broke trade agreement",-15,turn,52,True,public=True)


def production(plan,pid,good):
    report = (plan or {}).get("assessment",{}).get("towns",{}).get(pid,{})
    return report.get("production",{}).get(good,0)-report.get("use",{}).get(good,0)


def supported_weeks(deal,vendor,plan,spare,duration):
    """Use existing surplus plus net production to size both export legs, including freight."""
    for (src,good),amount in bills(deal).items():
        council = vendor if src==deal["origin"] else plan
        if not council:
            continue
        report = council.get("assessment",{}).get("towns",{}).get(src,{})
        arrivals = report.get("arrivals",{}).get(good,{})
        income = production(council,src,good)
        balance = spare[src].get(good,0)
        interval=max(1,deal.get("interval",1))
        seasonal=report.get("seasonal",{}).get(good,[])
        for week in range(duration):
            if week:
                net=seasonal[week-1] if week<=len(seasonal) else income
                balance += net+arrivals.get(str(week),arrivals.get(week,0))
            if week % interval == 0: balance -= amount
            if balance<0:
                duration = week
                break
    return duration


def worth(plan,good,prices):
    multiplier = (plan or {}).get("policy",{}).get("prices",{}).get(good,1)
    return prices.get(good,10)*multiplier


def freight(plan,good,n,prices,sea=False):
    from game.caravans import mount_cost
    return 0 if sea else mount_cost(n,good)*worth(plan,"Mounts",prices)


def cash_price(offer,plan,vendor,prices):
    """Find a whole-gold price inside both houses' valuations, including freight."""
    good,n = offer["resource"],offer["amount"]
    if not vendor or not vendor.get("policy"):
        return min(offer["gold"],int(n*worth(plan,good,prices))) if plan else offer["gold"]
    cost = n*worth(vendor,good,prices)+freight(vendor,good,n,prices,offer.get("ships"))
    floor = ceil(cost-1e-8)
    ceiling = int(n*worth(plan,good,prices)+1e-8)
    if floor>ceiling:
        return None
    return min(ceiling,max(floor,offer["gold"]))


def reprice(deal,seller,buyer,prices,stock,gold_limit):
    """Find a mutually viable adjustment to one payment line. None denotes a player."""
    if deal.get("aid") or not (seller or buyer):
        return
    good,n = deal["resource"],deal["amount"]
    sea = deal.get("ships")
    old = payments(deal)
    def receipt(plan,g,count):
        return count if g=="Gold" else count*worth(plan,g,prices)
    def cost(plan,g,count):
        return receipt(plan,g,count)+(0 if g=="Gold" else freight(plan,g,count,prices,sea))
    seller_net = (sum(receipt(seller,g,v) for g,v in old.items())-cost(seller,good,n)) if seller else 0
    buyer_net = (receipt(buyer,good,n)-sum(cost(buyer,g,v) for g,v in old.items())) if buyer else 0
    if min(seller_net,buyer_net)>=-1e-8:
        return
    for g,count in old.items():
        unit = receipt(seller,g,1)
        if seller_net < -1e-8:
            revised = count+ceil((-seller_net-1e-8)/unit)
        else:
            # Return cargo uses whole mounts. Keep as much of the agreed
            # payment as the buyer can afford at its current valuation.
            revised = count-1
            if g=="Gold":
                revised = count-ceil(-buyer_net-1e-8)
            elif buyer:
                while revised>0 and buyer_net+cost(buyer,g,count)-cost(buyer,g,revised)<-1e-8:
                    revised -= 1
        if revised<1 or (seller and seller_net+(revised-count)*unit < -1e-8):
            continue
        if buyer and buyer_net+cost(buyer,g,count)-cost(buyer,g,revised)<-1e-8:
            continue
        new = dict(old)
        new[g] = revised
        if new.get("Gold",0)>gold_limit:
            continue
        cargo = Counter({k:v for k,v in new.items() if k!="Gold"})
        if not sea:
            from game.caravans import mount_cost
            cargo["Mounts"] += sum(mount_cost(v,k) for k,v in cargo.items())
        if any(v>stock.get(k,0) for k,v in cargo.items()):
            continue
        change = dict(payments=new,gold=new.get("Gold",0))
        if len(new)==1 and ("payment" in deal or g!="Gold"):
            change.update(payment=g,quantity=revised)
        return change


def barter(offer,buyer,seller,needs,spare,prices,buy_plan,sell_plan,shipping,*,recurring=False):
    """Match reciprocal shortages without spending either side's civilian reserve."""
    if (not buy_plan or not sell_plan or offer.get("aid") or
            PLAYER_ID in (buyer.get("owner_id"),seller.get("owner_id"))):
        return None
    src,dst = offer["origin"],offer["destination"]
    if offer.get("ships") and (not shipping or dst not in shipping[0]):
        return None
    # Older councils without a price policy lack any local valuation.
    priced = bool(buy_plan.get("policy") and sell_plan.get("policy"))
    def cost(plan,g,n):
        return freight(plan,g,n,prices,offer.get("ships")) if priced else 0
    good = offer["resource"]
    best = None
    # A price-only appraisal may have no towns loaded. Use the origin's
    # transport constraints when supplied, and revalidate at dispatch.
    from game import roundtrip, naval
    if not any(spare[dst].get(g,0)>0 for g in needs.get(src,{})):
        return None
    town=db.province_details.read(id=src) if db.connection is not None else None
    target=db.province_details.read(id=dst) if town else None
    vehicle=roundtrip.current(src,dst,{src:town,dst:target}) if target else None
    limit = None
    if vehicle:
        limit = vehicle["capacity"]
    elif offer.get("ships"):
        if not town:
            return None
        limit = sum(naval.holds(town,shipping[1],src))
    elif src in spare or town:
        limit = int(spare.get(src,{}).get("Mounts",0))*3
    for other,gap in needs.get(src,{}).items():
        capacity = min(gap,spare[dst].get(other,0))
        if limit is not None:
            capacity=min(capacity,limit)
        if recurring:
            demand=max(gap//MIN_TERM,-int(production(sell_plan,src,other)))
            capacity=min(capacity,demand*max(1,offer.get("interval",1)))
        capacity = int(capacity)
        if other==good or capacity<1:
            continue
        low = worth(sell_plan,good,prices)/worth(sell_plan,other,prices)
        high = worth(buy_plan,good,prices)/worth(buy_plan,other,prices)
        if low>high:
            continue
        # Find whole quantities acceptable at both houses' own valuations.
        for n in range(min(int(offer["amount"]),int(capacity/low)),0,-1):
            minimum = max(1,ceil(n*low+cost(sell_plan,good,n)/worth(sell_plan,other,prices)-1e-8))
            maximum = min(capacity,int(n*high+1e-8))
            # Without a quoted shared carrier the buyer must budget its own freight.
            while maximum>=minimum and (maximum*worth(buy_plan,other,prices)
                                         + (cost(buy_plan,other,maximum) if limit is None else 0)
                                         > n*worth(buy_plan,good,prices)+1e-8):
                maximum -= 1
            if minimum<=maximum:
                count = (minimum+maximum)//2
                candidate = dict(offer,amount=n,payment=other,quantity=count,gold=0)
                if recurring:
                    # Keep reducing the return cargo within the mutually fair range
                    # before trying a smaller delivery on the outward leg.
                    # Barter relies on two independent stockpiles. Allow a review
                    # cycle of headroom for changing consumption at either end.
                    horizon = MIN_TERM+REVIEW
                    if supported_weeks(candidate,sell_plan,buy_plan,spare,horizon)<horizon:
                        # Smaller return cargo never costs more stock or freight.
                        # Find the largest feasible quantity below the midpoint.
                        candidate["quantity"] = minimum
                        if minimum == count or supported_weeks(candidate,sell_plan,buy_plan,spare,horizon)<horizon:
                            continue
                        lo,hi = minimum,count
                        while hi-lo>1:
                            candidate["quantity"] = mid = (lo+hi)//2
                            if supported_weeks(candidate,sell_plan,buy_plan,spare,horizon)<horizon:
                                hi = mid
                            else:
                                lo = mid
                        candidate["quantity"] = lo
                if not best or n>best["amount"]:
                    best = candidate
                break
    return best
