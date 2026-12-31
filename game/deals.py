"""Source local shortfalls, negotiate terms and dispatch physical shipments."""
from game import travel
from collections import Counter, defaultdict
from game.calendar import WEEK
from game.commerce import GOODS, quote, buying_history, commercial_trust
from game import relief, customs, naval, trade_terms as terms, roundtrip
from game.caravans import UNITS_PER_MOUNT, cargo, freight_plan, reserve, roads, sea_cargo, mount_cost
from game.player import PLAYER_ID
from game.rules import load_schema_defaults, load_trade_prices
from game.storage import db
from game.strategy import remember
from game.trade import current_market
from game.treasury import post_gold
from game.industry import purchase
from game.world import build_land_only_path, get_house_relation

FRIENDLY = ("ally", "vassal")
WINDOW = 4


def participants(offer):
    return {offer["sender"], offer["receiver"]}


def embargoes():
    blocked = {None:customs.TradeRules(db.restrictions.snapshot())}
    for row in db.house_relations.snapshot():
        if row.get("relation") != "war":
            continue
        a,b = row["house"],row["target_house"]
        blocked.setdefault(a,set()).add(b)
        blocked.setdefault(b,set()).add(a)
    return blocked


def road(places, graph, sea, source, target, wars=None):
    a,b = places[source]["house"],places[target]["house"]
    if wars is None:
        wars = embargoes()
    if places[source].get("siege") or b in wars.get(a,()):
        return []
    return customs.path(places,graph,sea,source,target,a,wars,wars.get(None,()))


def outlook(places, turn=None, deficits=None, *, signed=None):
    from game.provisions import food_target, forecast
    temperatures = forecast(turn)
    controlled = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
    # Use the same forecast as the settlement UI, including armies and loaded freight.
    from game.engine import weekly_flows
    departures = []
    from game.logistics import Logistics
    logistics = Logistics(places)
    freight = freight_plan(current_market(),departures=departures,logistics=logistics)
    logistics.plan(freight)
    later = Counter()
    for trip in departures:
        later[trip["destination"],trip["resource"]] += trip["amount"]
    costs = travel.entry_costs(places)
    for trip in db.caravans.snapshot():
        if travel.eta(trip,places,costs) > 1 and places.get(trip["destination"],{}).get("house") == trip["receiver"]:
            later[trip["destination"],trip["resource"]] += trip["amount"]
            if trip.get("maritime_hub") or trip.get("merchant_fleet"):
                remaining=trip["amount"]
                for pid,n in trip.get("ultimate",{}).items():
                    qty=min(remaining,n); remaining-=qty
                    if pid!=trip["destination"] and places.get(pid,{}).get("house")==trip["receiver"]:
                        later[pid,trip["resource"]]+=qty
    protected = {pid:Counter(r["targets"])-Counter(r.get("pledged",{})) for plan in db.strategies.snapshot()
                 for pid,r in plan["assessment"].get("towns",{}).items() if pid in places and
                 places[pid]["house"] not in controlled}
    from game.merchant_fleets import pickup_holds
    holds,_=pickup_holds(places=places)
    needs, spare = {}, {}
    keys = load_schema_defaults()["resources"]
    forecasts = list(weekly_flows(list(places.values()), freight=freight, logistics=logistics))
    # Count planned overflow even if the recipient precedes the supplier in map order.
    for _,_,flows,_ in forecasts:
        for trip in flows["storage"].get("shipments",()):
            later[trip["destination"],trip["resource"]] += trip["amount"]
    for p, buildings, flows, net in forecasts:
        pid = p["id"]
        needs[pid], spare[pid] = {}, {}
        if signed is not None:
            signed[pid] = {}
            from game.planning import commitments
            active_cost,paid = commitments(buildings,flows)
        outgoing = Counter()
        for key, _, amount in freight[1].get(pid, []):
            if amount < 0:
                outgoing[key] -= amount
        for trip in flows["storage"].get("shipments",()):
            outgoing[trip["resource"]] += trip["amount"]
            outgoing["Mounts"] += trip["mounts"]
        waiting = Counter()
        for missing in flows["funding"].values():
            waiting |= Counter(missing)
        # A forge running at capacity is not an ore crisis when its metal is
        # already piling up. Preserve direct demand and unfinished commitments.
        discretionary = Counter()
        if p.get("house") not in controlled:
            for shop in flows["workshops"]:
                product = shop["product"]
                demand = flows["consumption"].get(product,0) + outgoing[product]
                buffer = max(100, 8*demand, 2*protected.get(pid,{}).get(product,0))
                if (p.get("stockpiles") or {}).get(product,0)>=buffer and not waiting[product]:
                    discretionary[shop["source"]] += shop["used"]
        for key in keys:
            stock = (p.get("stockpiles") or {}).get(key,0)
            balance = net.get(key,0)
            forecast = stock + balance + (WINDOW-1)*min(0,balance) + later[pid,key]
            shortage = max(-forecast, waiting[key] - max(0,balance) - later[pid,key])
            reserve = protected.get(pid,{}).get(key,0)
            if key == "Food" and p.get("house") not in controlled:
                reserve = max(reserve,food_target(p, buildings, flows, temperatures))
            if reserve:
                shortage = max(shortage, reserve-stock-net.get(key,0)+flows["local_net_production"].get(key,0)-later[pid,key])
            if key in discretionary:
                direct = max(0,flows["consumption"].get(key,0)-discretionary[key])
                committed = max(waiting[key],WINDOW*direct)
                protected_bill = (p.get("industrial_reserve") or {})
                if protected_bill.get("house")==p.get("house"):
                    committed = max(committed,protected_bill.get("goods",{}).get(key,0))
                shortage = min(shortage,committed-stock+outgoing[key]-later[pid,key])
            if shortage >= 1:
                needs[pid][key] = int(shortage)
                if deficits is not None:
                    rate = max(0,-flows["local_net_production"].get(key,0))
                    deficits[pid,key] = dict(town=pid,good=key,shortage=int(shortage),weekly=int(rate))
            # Never sell future production, reserved exports or four weeks of upkeep.
            free = stock - outgoing[key] - max(reserve,WINDOW*flows["consumption"].get(key,0))
            spare[pid][key] = max(0, int(min(free, forecast))-holds[pid,key])
            if signed is not None:
                # Signed deliveries precede discretionary buffers and future building plans.
                floor = active_cost[key]+max(0,flows["consumption"].get(key,0)-paid[key])
                if key=="Food":
                    floor = max(floor,food_target(p,buildings,flows,temperatures))
                signed[pid][key] = max(0,int(stock-outgoing[key]-floor)-holds[pid,key])
    return needs, spare


def best_offer(buyer, seller, places, needs, spare, graph, sea, prices, council=None, aid=False, vendor=None, shipping=None, wars=None, exchange=False, open_roads=False, market_road=None):
    best = None
    budget = max(0, buyer.get("treasury",0)//4)
    if council and not council.get("emergency"):
        budget = min(budget,max(0,buyer["treasury"]-council.get("budget",{}).get("reserve",0)))
    # Prices and spending caps apply to the house pair, but cargo and
    # permissions depend on the towns. Preserve their original tie order.
    quotes = {}
    policy = (council or {}).get("policy",{})
    negotiable = not aid and seller.get("owner_id")==PLAYER_ID
    for target, short in needs.items():
        if not short or places[target].get("siege") or places[target].get("house") != buyer["name"]:
            continue
        report = (council or {}).get("assessment",{}).get("towns",{}).get(target,{})
        for source, stock in spare.items():
            if places[source].get("siege") or places[source].get("house") != seller["name"]:
                continue
            if not any(gap and stock.get(g,0)>0 for g,gap in short.items()):
                continue
            vehicle=roundtrip.current(source,target,places)
            if vehicle and vehicle.get("active"): continue
            land = None
            for good, gap in short.items():
                rescue_priority = relief.priority(report,good)
                if not gap or stock.get(good,0)<=0 or (aid and good!="Food" and not rescue_priority):
                    continue
                priority = 3 if good=="Food" else 2 if good=="Wood" and report.get("crisis") in ("Emergency","Collapse") else int(bool(purchase(report,good)))
                priority = max(priority,rescue_priority)
                if best and priority < best[0][0]:
                    continue
                if good not in quotes:
                    price = 1 if aid else quote(good,prices.get(good,10),council or {},vendor or {},seller["name"])
                    if price is not None and negotiable:
                        price = min(price,max(1,int(1.25*prices.get(good,10))))
                    if price is None:
                        quotes[good] = (0,0)
                    else:
                        # Stock, actual need, freight and the negotiated budget determine cargo.
                        limit = None if aid or negotiable or exchange else budget//price
                        quotes[good] = price,limit
                price,limit = quotes[good]
                if price is None or price <= 0 or limit == 0 or not customs.direct(places[source],places[target],good,(wars or {}).get(None)):
                    continue
                if aid and rescue_priority and good!="Food":
                    limit = report["relief"][good] if limit is None else min(limit, report["relief"][good])
                amount = int(min(gap, stock[good]))
                if limit is not None:
                    amount = min(amount, limit)
                if amount<=0:
                    continue
                if land is None:
                    land = (list(graph.shortest(source,target)) if open_roads else
                            market_road(source,target) if market_road else road(places,graph,sea,source,target,wars))
                    passage = []
                    if shipping and source in shipping[0] and target in shipping[0]:
                        coast,busy = shipping
                        if (naval.merchants(places[source])>busy[source]
                                and naval.ready(places[source]) and naval.ready(places[target])):
                            passage = naval.passage(coast,source,target)
                    if not land and not passage:
                        break
                    costs = getattr(graph, "costs", None)
                    land_time = (sum(costs[i] for i in land[1:]) if costs else travel.points(land,places)) if land else 0
                sea_route = passage and (not vehicle or vehicle.get("by_sea")) and (not land or len(passage)-1<land_time or
                                          good!="Mounts" and stock["Mounts"]*UNITS_PER_MOUNT<amount)
                if sea_route:
                    amount = min(amount,sum(naval.holds(places[source],busy,source)))
                path = passage if sea_route else land
                if vehicle:
                    if vehicle.get("by_sea") and not sea_route: continue
                    amount=min(amount,vehicle["capacity"])
                if not sea_route and not vehicle:
                    amount=min(amount,int(stock["Mounts"])*UNITS_PER_MOUNT)
                if amount <= 0:
                    continue
                partners = policy.get("suppliers",{}).get(good,{})
                # Prefer proven roads, but diversify when one rival has too much leverage.
                familiarity = 1.15 if seller["name"] in partners else 1
                if partners and seller["name"] not in partners and sum(partners.values())>=10:
                    familiarity = 1.4
                urgency = policy.get("prices",{}).get(good,1)
                duration = len(path)-1 if sea_route else land_time
                rating = (priority, amount*urgency*familiarity/(price*duration), -duration)
                if best is None or rating > best[0]:
                    trip = (sea_cargo(places,coast,source,target,good,amount,busy) if sea_route
                            else cargo(source,target,good,amount,path,places))
                    best = rating, dict(trip, gold=0 if aid else price*amount, shortage=gap,aid=aid,
                                        interval=max(1,2*duration if sea_route else
                                                     2*duration+travel.cost(places[source])-travel.cost(places[target])))
    return best


def direct_lord(buyer,seller):
    return buyer.get("overlord_id")==seller["id"] and get_house_relation(buyer["name"],seller["name"])!="war"


def valid(offer, places, houses):
    if (not participants(offer)<=houses.keys()
            or places.get(offer["origin"],{}).get("house") != offer["sender"]
            or places.get(offer["destination"],{}).get("house") != offer["receiver"]):
        return False
    if not customs.direct(places[offer["origin"]],places[offer["destination"]],offer.get("resource","")):
        return False
    if offer.get("aid"):
        return direct_lord(houses[offer["receiver"]],houses[offer["sender"]])
    relation = get_house_relation(offer["sender"],offer["receiver"])
    return relation in (*FRIENDLY,"neutral")


def negotiate(offer, form, houses, spare, town=None):
    """Use identical valuation and cargo checks for a preview and a signed offer."""
    if offer.get("weekly"):
        offer = dict(offer,duration=terms.term(offer,form))
    if offer.get("aid") or (not offer.get("request") and not form.get("custom")):
        return offer
    # A legacy confirmation without counter terms accepts the quoted gold price.
    if "payment" not in form and "quantity" not in form and not form.get("custom"):
        goods, amounts = ["Gold"], [offer["gold"]]
    elif hasattr(form,"getlist"):
        goods, amounts = form.getlist("payment"), form.getlist("quantity")
    else:
        goods, amounts = [form.get("payment")], [form.get("quantity")]
    if not goods or len(goods)!=len(amounts) or len(goods)>len(GOODS):
        raise ValueError("Add gold or goods to request in return.")
    try:
        amount = int(form.get("send_amount",offer["amount"]))
        counts = [int(n) for n in amounts]
    except (TypeError,ValueError):
        raise ValueError("Enter whole amounts.")
    if not 1 <= amount <= offer["amount"]:
        raise ValueError(f"Offer between 1 and {offer['amount']} {offer['resource']}.")
    if len(set(goods))!=len(goods) or any(g not in ("Gold",*GOODS) or g==offer["resource"] for g in goods):
        raise ValueError("Choose each good once and leave out the requested resource.")
    if any(n<1 for n in counts):
        raise ValueError("Enter a positive amount for each item.")
    payments = dict(zip(goods,counts))
    if not offer.get("request"):
        seller = houses[offer["sender"]]
        vendor = db.strategies.find_one({"_id":seller["id"]}) or {}
        prices = load_trade_prices()["prices"]
        floor = seller_floor(offer,amount,vendor,prices)
        value = sum(n if g=="Gold" else n*terms.worth(vendor,g,prices) for g,n in payments.items())
        if value+1e-8<floor:
            raise ValueError("Your payment does not cover the goods and freight.")
        return dict(offer,amount=amount,payments=payments,gold=payments.get("Gold",0))
    buyer = houses[offer["receiver"]]
    plan = db.strategies.find_one({"_id":buyer["id"]}) or {}
    values = plan.get("policy",{}).get("prices",{})
    prices = load_trade_prices().get("prices",{})
    unit_value = offer.get("value",offer["gold"]) / offer["amount"]
    budget = min(unit_value,1.25*prices.get(offer["resource"],10)) * amount
    # A surplus discount must never let a supplier buy back more finished
    # goods than the delivered inputs can produce, even in a mixed payment.
    from game.economy import RECIPES, calculate_building_effects
    benefits = calculate_building_effects(town)["benefits"] if town else {}
    replacement = {offer["resource"]:budget/amount}
    for source,product,raw,finished in RECIPES:
        if source in replacement:
            rate = benefits.get(f"{raw}_to_{finished}_rate",1)
            replacement[product] = replacement[source]/max(.01,rate)
    total = 0
    for good,count in payments.items():
        if good=="Gold":
            available = terms.current_budget(buyer,plan,db.campaign.find_one()["turn"])["available"]
            installments=roundtrip.installments(offer.get("duration",1),roundtrip.interval(offer)) if offer.get("per_voyage") else offer.get("duration",1)
            limit = min(offer["gold"],buyer.get("treasury",0),available//installments)
            price = 1
        else:
            price = max(replacement.get(good,0),prices.get(good,10)*max(1,values.get(good,1)))
            limit = spare[offer["destination"]].get(good,0)
        limit = min(limit,int(budget/price+1e-8))
        if count>limit:
            reason = "Insufficient gold after existing commitments." if good=="Gold" else f"That would exceed our available {good} or leave too little for domestic needs."
            raise ValueError(reason)
        total += price*count
    spending = sum(n if g=="Gold" else n*terms.worth(plan,g,prices)+terms.freight(plan,g,n,prices,offer.get("ships"))
                   for g,n in payments.items())
    if values and spending>amount*terms.worth(plan,offer["resource"],prices)+1e-8:
        raise ValueError(f"{offer['receiver']} would decline after transport costs.")
    if total>budget+1e-8:
        raise ValueError(f"{offer['receiver']} would decline. Reduce the combined price or send more {offer['resource']}.")
    deal = dict(offer,amount=amount,payments=payments,gold=payments.get("Gold",0))
    reference = sum(count*(1 if good=="Gold" else prices.get(good,10)) for good,count in payments.items())
    if reference < .75*amount*prices.get(offer["resource"],10):
        deal["low_return"] = True
    if len(payments)==1:
        deal.update(payment=goods[0],quantity=counts[0])
    if not deal.get("ships"):
        deal["mounts"] = mount_cost(amount,offer["resource"])
    return deal


class Default(ValueError):
    def __init__(self,actor,message):
        self.actor = actor
        super().__init__(message)


def prepare(offer, places, houses, spare):
    source,target=offer["origin"],offer["destination"]
    seller,buyer=houses[offer["sender"]],houses[offer["receiver"]]
    if offer["gold"] and buyer.get("treasury",0)<offer["gold"]:
        raise Default(buyer["name"],"The buyer can no longer afford the deal.")
    graph,sea=roads(places)
    path=road(places,graph,sea,source,target)
    available={g:min(n,places[source]["stockpiles"].get(g,0)) for g,n in spare[source].items()}
    goods=[]; returns=[]
    for origin,dest,g,n in terms.goods(offer):
        if not customs.direct(places[origin],places[dest],g):
            raise ValueError("Commercial policy prohibits this shipment.")
        if origin==source:
            goods.append(dict(resource=g,amount=n,deal_gold=offer["gold"],aid=offer.get("aid",False)))
        else:
            if spare[origin].get(g,0)<n: raise Default(buyer["name"],"Insufficient barter goods.")
            returns.append(dict(resource=g,amount=n,deal_gold=0,barter=True))
    for g in goods: g["barter"]=bool(returns)
    plan=roundtrip.prepare(source,target,places,path,goods,available,by_sea=bool(offer.get("ships")),
                          returns=returns,strict=True)
    # Existing callers inspect the leading legacy-shaped record for previews.
    trips=list(roundtrip.lines(plan,0))
    return [(dict(trips[0],_roundtrip_plan=plan),plan["stock"])]


def dispatch(offer, turn, places, houses, spare):
    shipments = prepare(offer,places,houses,spare)
    send_shipments(offer,turn,places,houses,spare,shipments)


def send_shipments(offer,turn,places,houses,spare,shipments):
    plan=shipments[0][0]["_roundtrip_plan"]
    origin=offer["origin"]
    for item in plan["cargo"]:
        g,n=item["resource"],item["amount"]
        spare[origin][g]-=n; places[origin]["stockpiles"][g]-=n
    n=plan["creation"]
    spare[origin]["Mounts"]-=n; places[origin]["stockpiles"]["Mounts"]-=n
    db.province_details.update_one({"id":origin},{"stockpiles":places[origin]["stockpiles"]})
    roundtrip.commit_plan(plan,turn)
    offer["interval"]=plan["interval"]
    offer["mounts"]=n
    if offer.get("aid"):
        return
    seller,buyer = houses[offer["sender"]],houses[offer["receiver"]]
    label = f"{offer['amount']} {offer['resource']}"
    remember(buyer["name"],seller["name"],"Traded supplies",5,turn,26)
    remember(seller["name"],buyer["name"],"Traded supplies",5,turn,26)
    post_gold(buyer,-offer["gold"],f"Bought {label} from {seller['name']}",turn)
    post_gold(seller,offer["gold"],f"Sold {label} to {buyer['name']}",turn)
    if offer.get("board"):
        from game.regional_market import record
        record(offer,turn)


def schedule(offer, turn):
    if offer.get("weekly"):
        duration = terms.term(offer,{})
        row = dict(offer,next_due=turn+roundtrip.interval(offer)*WEEK,started=turn,duration=duration,expires=turn+duration*WEEK)
        for k in ("prior","renewal","begins","previous","previous_amount","counter","awaiting","due","quoted"):
            row.pop(k,None)
        row["_id"] = db.trade_agreements.insert_one(row)
        return row
    if not offer.get("aid"):
        archive(offer,turn,"Dispatched")
        for _,dst,good,_ in terms.goods(offer):
            buyer = offer["receiver"] if dst==offer["destination"] else offer["sender"]
            db.spot_purchases.update_one({"_id":"|".join((buyer,dst,good))},{"until":turn+8*WEEK},upsert=True)


def invitation_id(offer):
    return "|".join((offer["sender"],offer["receiver"],offer["resource"]))


def defer_invitation(offer,turn,declined=False):
    key = {"_id":invitation_id(offer)}
    past = db.trade_reminders.find_one(key) or {}
    strikes = past.get("strikes",0) if turn-past.get("last",turn)<52*WEEK else 0
    delay = min(32,(8 if declined else 4)*2**min(3,strikes))
    db.trade_reminders.update_one(key,dict(last=turn,strikes=strikes+1,until=turn+delay*WEEK),upsert=True)


def rescue(deal,turn,places,houses,spare,councils):
    """Check this dispatch and the next four before negotiating a replacement."""
    from math import ceil
    seller,buyer = houses[deal["sender"]],houses[deal["receiver"]]
    vendor,plan = (None if h.get("owner_id")==PLAYER_ID else councils.get(h["id"],{})
                   for h in (seller,buyer))
    left = terms.remaining(deal)
    horizon = min(left,WINDOW+1)
    if (left<2 or deal.get("rescue_until",0)>turn or deal.get("successor",{}).get("signed")
            or (not plan and not vendor)):
        return
    def cover(row,limit):
        n = terms.supported_weeks(row,vendor,plan,spare,limit)
        if plan and row["gold"]:
            n = min(n,max(0,buyer["treasury"]-plan.get("budget",{}).get("reserve",0))//row["gold"])
        return n
    if cover(deal,horizon)>=horizon:
        return
    src,dst,good = deal["origin"],deal["destination"],deal["resource"]
    prices = load_trade_prices()["prices"]
    old = terms.payments(deal)
    budget = buyer["treasury"]//left
    if plan:
        budget = min(budget,deal["gold"]+terms.current_budget(buyer,plan,turn)["available"]//left)
    def alternatives():
        # Keep terms intact if another town of the distressed house can ship.
        for key,side,policy in (("origin",seller,vendor),("destination",buyer,plan)):
            if not policy or (key=="destination" and not any(g!="Gold" for g in old)):
                continue
            for pid,p in places.items():
                if pid==deal[key] or p["house"]!=side["name"] or p.get("siege"):
                    continue
                if key=="origin" and not spare[pid].get(good):
                    continue
                yield {key:pid},"Move trade to "+p["name"]
        if plan and any(g!="Gold" for g in old):
            value = sum(v if g=="Gold" else v*terms.worth(vendor,g,prices) for g,v in old.items())
            if vendor:
                value = max(value,deal["amount"]*terms.worth(vendor,good,prices)+
                            terms.freight(vendor,good,deal["amount"],prices,deal.get("ships")))
            # Replace missing payment goods with gold or a useful alternative.
            for g in ("Gold",*GOODS):
                if g==good or (g!="Gold" and (not spare[dst].get(g) or g in old)):
                    continue
                cost = ceil(value/(1 if g=="Gold" else terms.worth(vendor,g,prices))-1e-8)
                if cost>0:
                    yield dict(payments={g:cost},gold=cost if g=="Gold" else 0,payment=g,quantity=cost),"Change payment"
        for amount in range(deal["amount"]-1,0,-1):
            pay = {g:max(1,round(v*amount/deal["amount"])) for g,v in old.items()}
            change = dict(amount=amount,payments=pay,gold=pay.get("Gold",0))
            if len(pay)==1:
                change.update(payment=next(iter(pay)),quantity=next(iter(pay.values())))
            yield change,"Reduce weekly quantities"
    for change,reason in alternatives():
        row = dict(deal,**change)
        if cover(row,left)<left or row["gold"]>budget:
            continue
        pay = terms.payments(row)
        cost = sum(v if g=="Gold" else v*terms.worth(plan,g,prices)+terms.freight(plan,g,v,prices,row.get("ships"))
                   for g,v in pay.items())
        value = sum(v if g=="Gold" else v*terms.worth(vendor,g,prices) for g,v in pay.items())
        if plan and plan.get("policy") and cost>row["amount"]*terms.worth(plan,good,prices)+1e-8:
            continue
        if vendor and vendor.get("policy") and value+1e-8<row["amount"]*terms.worth(vendor,good,prices)+terms.freight(
                vendor,good,row["amount"],prices,row.get("ships")):
            continue
        try:
            trip = prepare(row,places,houses,spare)[0][0]
        except ValueError:
            continue
        change.update(path=trip["path"],mounts=trip["mounts"],payments=pay)
        return reason,change
    # AI parties can consent to an orderly exit while the next installment is still safe.
    # A missed payment today is a default, not a retroactive release.
    if cover(deal,1) and (vendor is None or plan is None or not plan.get("emergency")):
        return "End by mutual agreement",None


def revise(deal,turn,houses,spare,councils):
    seller,buyer = houses[deal["sender"]],houses[deal["receiver"]]
    player = PLAYER_ID in (seller.get("owner_id"),buyer.get("owner_id"))
    if deal.get("reviewed") or terms.remaining(deal)<2:
        return
    emergency = any(councils.get(h["id"],{}).get("emergency") for h in (seller,buyer))
    if deal.get("last_revision") is not None and turn-deal["last_revision"]<8*WEEK and not emergency:
        return
    if player and db.trade_offers.find_one({"amends":deal["_id"]}):
        return
    def council(h):
        return None if h.get("owner_id")==PLAYER_ID else councils.get(h["id"],{})
    vendor,plan = council(seller),council(buyer)
    if (vendor is not None and not vendor.get("policy")) or (plan is not None and not plan.get("policy")):
        return
    limit = buyer["treasury"]
    if plan:
        # The existing installments already count against the spending limit.
        available = terms.current_budget(buyer,plan,turn)["available"]
        limit = min(limit,deal["gold"]+available//terms.remaining(deal))
    change = terms.reprice(deal,vendor,plan,load_trade_prices()["prices"],spare[deal["destination"]],limit)
    if not change:
        return
    if terms.supported_weeks(dict(deal,**change),vendor,plan,spare,terms.remaining(deal))<terms.remaining(deal):
        return
    key = {"_id":deal["_id"]}
    if player:
        proposal = dict(deal,**change)
        proposal.pop("_id")
        proposal.update(amends=deal["_id"],previous=terms.payments(deal),request=False,
                        expires=min(terms.expiry(deal)-WEEK,turn+WINDOW*WEEK))
        db.trade_offers.insert_one(proposal)
        db.trade_agreements.update_one(key,{"last_revision":turn})
    else:
        change["last_revision"] = turn
        deal.update(change)
        db.trade_agreements.update_one(key,change)


def archive(deal,turn,outcome):
    row = {k:deal[k] for k in ("sender","receiver","resource","amount","duration","started",
                               "origin","destination","purpose","weekly","standing") if k in deal}
    db.trade_history.insert_one(dict(row,ended=turn,outcome=outcome,payments=terms.payments(deal)))


def cash_request(offer, unit_quote, unit_worth, cap):
    """Scale whole cargo to the installment budget, never discount it to fit."""
    unit = min(unit_quote, unit_worth)
    if unit<=0 or cap<1:
        return False
    count = min(offer["amount"], int((cap+1e-8)/unit))
    if not count:
        return False
    offer.update(amount=count, value=int(unit_quote*count+1e-8), gold=int(unit*count+1e-8))
    if not offer.get("ships"):
        offer["mounts"] = mount_cost(count,offer["resource"])
    return True


def refresh_cash_requests(turn):
    """Correct old budget-clipped opening bids without touching negotiated terms."""
    prices = load_trade_prices()["prices"]
    for offer in db.trade_offers.find({"request":True}):
        if (offer.get("expires",0)<=turn or not offer.get("value") or not offer.get("amount")
                or any(offer.get(k) for k in ("aid","awaiting","counter","amends","renewal"))
                or not offer.get("gold") or offer.get("opening")!={"Gold":offer["gold"]}
                or offer["gold"]>=offer["value"]):
            continue
        buyer = db.houses.find_one({"name":offer["receiver"]})
        if not buyer or buyer.get("owner_id")==PLAYER_ID:
            continue
        plan = db.strategies.find_one({"_id":buyer["id"]})
        if not plan:
            continue
        cap = min(buyer["treasury"]//4,terms.current_budget(buyer,plan,turn)["available"]//offer.get("duration",1))
        worth = terms.worth(plan,offer["resource"],prices)
        quote = offer["value"]/offer["amount"]
        if offer["gold"]>=int(min(quote,worth)*offer["amount"]+1e-8):
            continue
        if cash_request(offer,quote,worth,cap):
            offer["opening"]={"Gold":offer["gold"]}
            db.trade_offers.update_one({"_id":offer["_id"]},offer)
        else:
            db.trade_offers.delete_one({"_id":offer["_id"]})


def extension(deal,turn,places,houses,spare,needs,councils,history):
    """Price a fresh term independently of the installments still owed."""
    seller,buyer = houses[deal["sender"]],houses[deal["receiver"]]
    if terms.penalties(turn).get(frozenset(participants(deal)),0)>=2:
        return
    vendor,plan = (councils.get(h["id"],{}) if h.get("owner_id")!=PLAYER_ID else None
                   for h in (seller,buyer))
    src,dst,good = deal["origin"],deal["destination"],deal["resource"]
    gap = needs[dst].get(good,0)
    status = terms.standing(history,plan,seller["name"])
    trust = commercial_trust(history,(plan or {}).get("views",{}).get(seller["name"],{}).get("trust",55),
                             (plan or {}).get("memories",()),seller["name"])
    rate = max(0,int(-terms.production(plan,dst,good))) if plan is not None else deal["amount"]
    if plan is not None and not gap and spare[dst].get(good,0)>=rate*26:
        return
    rate,duration,purpose = terms.proposal(plan,dst,good,gap,rate,trust,status)
    if duration<terms.MIN_TERM:
        return
    n = min(rate,spare[src].get(good,0))
    if deal.get("ships"):
        # A renewal is for a future term: use owned cargo capacity, not only ships idle today.
        n = min(n,sum(naval.holds(places[src])))
    elif good!="Mounts":
        n = min(n,spare[src].get("Mounts",0)*UNITS_PER_MOUNT)
    if not n:
        return
    proposal = {k:deal[k] for k in ("sender","receiver","resource","origin","destination","pair",
                                     "ships","path","commercial","tier") if k in deal}
    proposal.update(weekly=True,request=vendor is None,rate=rate,shortage=gap,standing=status,
                    purpose=purpose,duration=duration,amount=n,renewal=deal["_id"],
                    previous=terms.payments(deal),previous_amount=deal["amount"],
                    begins=terms.expiry(deal),expires=terms.expiry(deal)+WINDOW*WEEK)
    prices = load_trade_prices()["prices"]
    available = terms.current_budget(buyer,plan,turn)["available"] if plan is not None else buyer["treasury"]
    payments = {g:max(1,round(v*n/deal["amount"])) for g,v in terms.payments(deal).items()}
    proposal.update(payments=payments,gold=payments.get("Gold",0))
    if set(payments)=={"Gold"}:
        price = (seller_floor(proposal,n,vendor,prices) if plan is None else
                 terms.cash_price(proposal,plan,vendor,prices))
        if not price:
            return
        proposal.update(gold=price,payments={"Gold":price})
    elif plan and vendor:
        change = terms.reprice(proposal,vendor,plan,prices,spare[dst],available//duration)
        if change:
            proposal.update(change)
        received = sum(n*(1 if g=="Gold" else terms.worth(vendor,g,prices)) for g,n in proposal["payments"].items())
        paid = sum(n if g=="Gold" else n*terms.worth(plan,g,prices)+terms.freight(plan,g,n,prices,deal.get("ships"))
                   for g,n in proposal["payments"].items())
        if (paid>n*terms.worth(plan,good,prices)+1e-8 or received+1e-8<n*terms.worth(vendor,good,prices)+
                terms.freight(vendor,good,n,prices,deal.get("ships"))):
            return
    if proposal["gold"] and vendor is not None:
        proposal["duration"] = min(duration,available//proposal["gold"])
        if proposal["duration"]<terms.MIN_TERM:
            return
    if vendor is None:
        worth = terms.worth(plan,good,prices)
        cap = min(buyer["treasury"]//4,available//proposal["duration"])
        if set(payments)=={"Gold"}:
            quote = min(1.25*prices.get(good,10),worth)
            if not cash_request(proposal,quote,worth,cap):
                return
            n = proposal["amount"]
            proposal["payments"] = {"Gold":proposal["gold"]}
        else:
            proposal["value"] = int(worth*n)
            proposal["gold"] = min(proposal["value"],cap)
    if vendor and plan:
        proposal["duration"] = terms.supported_weeks(proposal,vendor,plan,spare,proposal["duration"])
        if proposal["duration"]<terms.MIN_TERM:
            return
    proposal["mounts"] = 0 if deal.get("ships") else mount_cost(n,good)
    return proposal


def renew(turn, places, houses, spare, needs, events, councils):
    active = []
    deliveries,_ = buying_history(turn)
    for deal in db.trade_agreements.find():
        key = {"_id":deal["_id"]}
        sides = participants(deal)
        player = any(houses.get(n,{}).get("owner_id")==PLAYER_ID for n in sides)
        try:
            if not valid(deal,places,houses):
                raise ValueError("Diplomatic access ended.")
            end = terms.expiry(deal)
            if deal.get("per_voyage") or deal.get("fleet_id") or deal.get("fleet_waiting"):
                if turn>=end:
                    archive(deal,turn,"Completed")
                    db.trade_agreements.delete_one(key)
                else:
                    active.append(deal)
                continue  # Fleet moves complete orders; no weekly backlog or duplicate dispatch.
            if not deal.get("interval") and not deal.get("reviewed") and turn>=end-WINDOW*WEEK:
                proposal = extension(deal,turn,places,houses,spare,needs,councils,
                                     deliveries[deal["receiver"],deal["sender"]])
                pending = db.trade_offers.find_one({"amends":deal["_id"]})
                if pending and not pending.get("emergency_reason"):
                    db.trade_offers.delete_one({"_id":pending["_id"]})
                deal.update(reviewed=True)
                if proposal and player:
                    if opening_terms(proposal,houses,places,spare):
                        db.trade_offers.insert_one(proposal)
                elif proposal:
                    deal["successor"] = proposal
                elif player:
                    events.append(("news",f"{deal['resource']} agreement will conclude. No viable renewal.",None,"trade"))
                db.trade_agreements.update_one(key,deal)
            if turn>=end:
                successor = deal.get("successor")
                if successor and not player:
                    successor = extension(deal,turn,places,houses,spare,needs,councils,
                                          deliveries[deal["receiver"],deal["sender"]])
                db.trade_agreements.delete_one(key)
                if successor and roundtrip.busy(deal["origin"],deal["destination"],places): successor=None
                if not successor:
                    pending = db.trade_offers.find_one({"renewal":deal["_id"]})
                    if not pending:
                        archive(deal,turn,"Completed")
                    else:
                        db.trade_offers.update_one({"_id":pending["_id"]},{"prior":deal})
                    continue
                if not valid(successor,places,houses):
                    raise ValueError("Renewal town changed hands.")
                dispatch(successor,turn,places,houses,spare)
                archive(deal,turn,"Renewed")
                active.append(schedule(successor,turn))
                continue
            if turn>=deal["next_due"]:
                if roundtrip.busy(deal["origin"],deal["destination"],places):
                    active.append(deal)
                    continue
                emergency = None if deal.get("interval") else rescue(deal,turn,places,houses,spare,councils)
                if emergency:
                    reason,change = emergency
                    db.trade_offers.delete_one({"amends":deal["_id"]})
                    if player:
                        proposal = dict(deal,**(change or {}))
                        proposal.pop("_id")
                        proposal.update(amends=deal["_id"],emergency_reason=reason,release_trade=change is None,
                                        previous=terms.payments(deal),previous_amount=deal["amount"],request=False,
                                        expires=min(end-WEEK,turn+WINDOW*WEEK))
                        db.trade_offers.insert_one(proposal)
                        deal["rescue_until"] = turn+WINDOW*WEEK
                        db.trade_agreements.update_one(key,{"rescue_until":deal["rescue_until"]})
                    elif change:
                        deal.update(change,last_revision=turn,rescue_until=turn+WINDOW*WEEK)
                        db.trade_agreements.update_one(key,deal)
                    else:
                        archive(deal,turn,"Mutual release")
                        db.trade_agreements.delete_one(key)
                        db.trade_cooldowns.update_one({"_id":deal["pair"]},{"until":turn+WINDOW*WEEK},upsert=True)
                        continue
                elif not deal.get("interval") and not deal.get("rescue_until",0)>turn:
                    revise(deal,turn,houses,spare,councils)
                try:
                    dispatch(deal,turn,places,houses,spare)
                except ValueError:
                    if not deal.get("interval"): raise
                    # Wait for actual supplies or safe transport instead of treating a delay as default.
                    active.append(deal)
                    continue
                deal["next_due"] = turn+roundtrip.interval(deal)*WEEK
                db.trade_agreements.update_one(key,{"next_due":deal["next_due"],"interval":roundtrip.interval(deal)})
                for src,pid,good,n in terms.goods(deal):
                    if good in needs.get(pid,{}):
                        needs[pid][good] = max(0,needs[pid][good]-n)
            active.append(deal)
        except ValueError as exc:
            if isinstance(exc,Default):
                terms.breach(deal,exc.actor,turn)
            db.trade_offers.delete_one({"amends":deal["_id"]})
            archive(deal,turn,str(exc))
            db.trade_agreements.delete_one(key)
            db.trade_offers.delete_one({"renewal":deal["_id"]})
            db.trade_cooldowns.update_one({"_id":deal["pair"]},{"until":turn+4*WEEK},upsert=True)
            if player:
                events.append(("news",f"Weekly trade between {deal['sender']} and {deal['receiver']} ended. {exc}",None,"trade"))
    return active


def provision_exports(places,houses,active,spare,councils,graph,sea):
    """Maintain same-house routes for the life of contracts, after domestic essentials."""
    costs = terms.obligations(active)
    enroute = Counter()
    for trip in db.caravans.snapshot():
        if trip["sender"]==trip["receiver"] and not trip.get("blocked_by_siege"):
            enroute[trip["destination"],trip["resource"]] += trip["amount"]
    for target,goods in costs.items():
        owner = places.get(target,{}).get("house")
        if owner not in houses or houses[owner].get("owner_id")==PLAYER_ID:
            continue
        plan = councils.get(houses[owner]["id"],{})
        for good,bill in goods.items():
            if not bill:
                continue
            income = terms.production(plan,target,good)
            # Protect the whole outstanding balance from unrelated sales.
            need = max(sum(bill[:n])-max(0,income)*(n-1) for n in range(1,len(bill)+1))
            stock = spare[target].get(good,0)
            # allocate() has already withheld up to four dispatches.
            extra = max(0,need-sum(bill[:WINDOW]))
            spare[target][good] = max(0,stock-extra)
            if income>=max(bill):
                continue
            report = plan.get("assessment",{}).get("towns",{}).get(target,{})
            floor = max(0,report.get("targets",{}).get(good,0)-report.get("pledged",{}).get(good,0))
            available = places[target]["stockpiles"].get(good,0)-floor
            short = int(need-available-enroute[target,good])
            if short<=0:
                continue
            options = []
            for src,p in places.items():
                if p["house"]!=owner or src==target or not spare[src].get(good) or src in costs:
                    continue
                path = road(places,graph,sea,src,target,{})
                if path:
                    options.append((len(path),-terms.production(plan,src,good),src,path))
            for _,_,src,path in sorted(options):
                n = roundtrip.internal(src,target,good,min(short,spare[src][good]),path,places,spare,contract_supply=True)
                if not n: continue
                short -= n
                if not short:
                    break


def domestic_relief(places, houses, needs, spare, deficits, graph, sea, councils=None):
    """Handle remaining internal gaps, including needs missed by the scheduled market."""
    def priority(item):
        (pid,good),note = item
        stock = places[pid]["stockpiles"].get(good,0)
        owner = places[pid]["house"]
        plan = (councils or {}).get(houses.get(owner,{}).get("id"),{})
        report = plan.get("assessment",{}).get("towns",{}).get(pid,{})
        return (good!="Food",good!="Wood" and not purchase(report,good),stock>=0,
                not note.get("weekly"),stock/max(1,note.get("weekly",0)))
    donors = defaultdict(list)
    for pid,stock in spare.items():
        for good,amount in stock.items():
            if amount:
                donors[places[pid]["house"],good].append(pid)
    for (target,good),note in sorted(deficits.items(),key=priority):
        owner = places[target]["house"]
        if houses.get(owner,{}).get("owner_id")==PLAYER_ID or places[target].get("siege"):
            continue
        plan = (councils or {}).get(houses.get(owner,{}).get("id"),{})
        reports = plan.get("assessment",{}).get("towns",{})
        routes = reports.get(target,{}).setdefault("supply_routes",{})
        if not needs[target][good]:
            continue
        previous = routes.pop(good,None) or {}
        options = []
        for source in donors[owner,good]:
            if source==target or not spare[source].get(good):
                continue
            if places[source].get("occupation") or places[target].get("occupation"):
                continue
            path = road(places,graph,sea,source,target,{})
            if path:
                donor = reports.get(source,{})
                rate = max(0,donor.get("production",{}).get(good,0)-donor.get("use",{}).get(good,0)
                           -donor.get("exports",{}).get(good,0))
                options.append((not bool(rate),source!=previous.get("source"),len(path),source,path,rate))
        for _,_,_,source,path,rate in sorted(options):
            amount=roundtrip.internal(source,target,good,min(needs[target][good],spare[source][good]),path,places,spare)
            if not amount: continue
            needs[target][good] -= amount
            # Retain a proven supplier for rolling replenishment. Revalidate stock,
            # mounts and access before each subsequent shipment.
            if rate and note.get("weekly") and good not in routes:
                routes[good] = dict(source=source,rate=min(rate,note["weekly"],amount))
            note["domestic"] = note.get("domestic",0)+amount
            note["home_rate"] = note.get("home_rate",0)+min(rate,amount)
            if not needs[target][good]:
                break


def metal_recovery(plan, town, debt, trust, contracted, domestic):
    """Repay only the outstanding deficit, alongside uncovered weekly costs."""
    from math import ceil
    duration = 26 if trust>=65 else 52
    gap = -terms.production(plan,town,"Metal")
    rate = max(0,ceil(gap+debt/duration)-contracted-domestic)
    return rate,duration


def review(turn):
    houses = {h["name"]:h for h in db.houses.find()}
    places = {p["id"]:dict(p,stockpiles=dict(p.get("stockpiles") or {}))
              for p in db.province_details.snapshot() if not p.get("is_sea")}
    events,used = [],set()
    deficits = {}
    # The domestic market and already loaded caravans are deducted in outlook.
    signed = {}
    needs, spare = outlook(places,turn,deficits,signed=signed)
    # Relief planning only edits the route dictionaries. Keep the shared
    # weekly assessments intact and persist only houses whose routes change.
    prior_plans = {r["_id"]:r for r in db.strategies.snapshot()}
    councils = {}
    for key,row in prior_plans.items():
        assessment = row["assessment"]
        towns = {pid:dict(r, supply_routes=dict(r["supply_routes"])) if "supply_routes" in r else dict(r)
                 for pid,r in assessment["towns"].items()}
        councils[key] = dict(row,assessment=dict(assessment,towns=towns))
    opening = {pid:dict(stock) for pid,stock in signed.items()}
    active = renew(turn,places,houses,signed,needs,events,councils)
    for pid,stock in spare.items():
        for good in stock:
            stock[good] = max(0,stock[good]-opening[pid][good]+signed[pid][good])
    agreements = {d["pair"] for d in active}
    rates = terms.allocate(needs,spare,active)
    books = {b["_id"]:b for b in db.gold_books.snapshot()}
    budgets = {}
    for name,h in houses.items():
        plan = councils.get(h["id"])
        budgets[name] = terms.finance(h,plan,turn,active,books.get(h["id"],{}))
    graph, sea = roads(places)
    # Replenish recurring industrial deficits early enough for a caravan
    # to arrive. These extra requests are domestic only, never foreign bids.
    external = {}
    for plan in councils.values():
        for pid,r in plan["assessment"]["towns"].items():
            if pid not in needs or houses.get(places[pid]["house"],{}).get("owner_id")==PLAYER_ID:
                continue
            for good in ("Metal","Metal Ore"):
                gap = int(r["use"].get(good,0)-r["production"].get(good,0)-rates[pid,good])
                if gap<=0:
                    continue
                stock = places[pid]["stockpiles"].get(good,0)
                target = max(r["targets"].get(good,0),gap*12)
                extra = min(4*gap,max(0,int(target-r["targets"].get(good,0))))
                if extra and stock<target and needs[pid].get(good,0)>0:
                    external[pid,good] = needs[pid][good]
                    needs[pid][good] += extra
    # Prioritize actual landed hub cargo before ordinary internal redistribution.
    from game import maritime_ai
    maritime_ai.distribute(places,needs,spare,graph,sea,embargoes(),{},turn)
    # Domestic maritime orders are planned ahead of the unscheduled land relief.
    before={k:needs[k[0]].get(k[1],0) for k in deficits}
    maritime_ai.review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,domestic=True)
    for (pid,g),n in before.items():
        relieved=max(0,n-needs[pid].get(g,0))
        if relieved: deficits[pid,g]['domestic']=deficits[pid,g].get('domestic',0)+relieved
    domestic_relief(places,houses,needs,spare,deficits,graph,sea,councils)
    for (pid,good),original in external.items():
        needs[pid][good] = max(0,original-deficits[pid,good].get("domestic",0))
    provision_exports(places,houses,active,spare,councils,graph,sea)
    from game import regional_market
    regional_market.review(turn,places,houses,graph,sea,councils,needs,spare,budgets,active)
    agreements.update(d["pair"] for d in active)
    maritime_ai.review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active)
    db.strategies.update_batch({
        key:{"assessment":plan["assessment"]} for key,plan in councils.items()
        if plan["assessment"] != prior_plans[key]["assessment"]
    })
    for offer in db.trade_offers.find():
        if offer.get("amends"):
            if turn>=offer["expires"] or not any(d["_id"]==offer["amends"] for d in active):
                db.trade_offers.delete_one({"_id":offer["_id"]})
            continue
        viable=valid(offer,places,houses)
        if turn >= offer["expires"] or not viable:
            if turn < offer["expires"] and any(houses.get(n,{}).get("owner_id")==PLAYER_ID for n in participants(offer)):
                events.append(("news",f"{offer['resource']} offer between {offer['sender']} and {offer['receiver']} withdrawn because supply or access changed.",None,"trade"))
            db.trade_offers.delete_one({"_id":offer["_id"]})
            if offer.get("prior"):
                archive(offer["prior"],turn,"Renewal lapsed")
            if not offer.get("aid") and turn>=offer["expires"]:
                defer_invitation(offer,turn)
        elif offer.get("renewal"):
            agreements.add(offer["pair"])
        else:
            used.update(participants(offer))
    land = sorted(({p.get("house") for p in places.values()} & houses.keys()) - used)
    wars = embargoes()
    friends = {(r["house"],r["target_house"]) for r in db.house_relations.find({"relation":"ally"})}
    # Index only live, post-relief deficits and exportable goods. Keep town
    # order and house-pair order stable so equal bids break ties as before.
    demand_by_house = {n:{} for n in land}
    supply_by_house = {n:{} for n in land}
    exporters = defaultdict(set)
    wanted = defaultdict(set)
    for pid,p in places.items():
        name = p["house"]
        if name not in demand_by_house or p.get("siege"):
            continue
        short = {g:v for g,v in needs.get(pid,{}).items() if v}
        if short:
            demand_by_house[name][pid] = short
            wanted[name].update(short)
        goods = [g for g,v in spare.get(pid,{}).items() if v>0]
        if goods:
            supply_by_house[name][pid] = spare[pid]
            for good in goods:
                exporters[good].add(name)
    suppliers = {n:set().union(*(exporters[g] for g in wanted[n])) - {n} for n in land}
    partners = {n:set() for n in land}
    for buyer,sellers in suppliers.items():
        for seller in sellers:
            first,second = (buyer,seller) if buyer<seller else (seller,buyer)
            partners[first].add(second)
    def willing(a,b):
        if houses[a].get("owner_id")==PLAYER_ID:
            return True
        plan = councils.get(houses[a]["id"])
        if not plan or houses[a].get("warning")==b:
            return False
        view = plan["views"].get(b,{})
        return view.get("trust",50)>=25 and view.get("opinion",0)>-40

    pairs = []
    for a,b in ((a,b) for a in land for b in sorted(partners[a])):
        if b in wars.get(a,()):
            continue
        related = houses[a].get("overlord_id")==houses[b]["id"] or houses[b].get("overlord_id")==houses[a]["id"]
        friendly = (a,b) in friends or (b,a) in friends or (related and not (houses[a].get("royal") or houses[b].get("royal")))
        commercial = friendly or (willing(a,b) and willing(b,a))
        if commercial or related:
            pairs.append((a,b,commercial,friendly))
    prices = load_trade_prices().get("prices",{})
    candidates = []
    shipping = (naval.coastline(),naval.reservations()) if any(
        naval.merchants(p) for p in places.values()) else None
    penalties = terms.penalties(turn)
    recent_spot = {r["_id"] for r in db.spot_purchases.find() if r["until"]>turn}
    cooling = {r["_id"] for r in db.trade_cooldowns.find() if r["until"]>turn}
    suppressed = {r["_id"] for r in db.trade_reminders.find() if r["until"]>turn}
    deliveries,purchases = buying_history(turn)
    # During candidate scoring, peace and transit permissions are fixed.
    # Only send affected traders through the full route checks.
    restricted = {r["target"] for r in wars[None] if r["kind"]=="transit"}
    clear = hasattr(graph,"shortest") and not any(
        p.get("siege") or p.get("occupation") or p.get("commercial") or p.get("is_sea")
        for p in places.values())
    # Only valid during this scoring pass. Check the common shortest path
    # against the sender's obstacles before attempting a risk-aware search.
    obstacles = {}
    def market_road(source, target):
        sender = places[source]["house"]
        if not hasattr(graph, "shortest") or places[source].get("siege"):
            return road(places,graph,sea,source,target,wars)
        route = graph.shortest(source,target)
        if not route:
            return []
        if sender not in obstacles:
            enemies = wars.get(sender,())
            banned = {r["actor"] for r in wars[None] if r["kind"]=="transit" and r["target"]==sender}
            unsafe, closed = set(graph).difference(places), set()
            for pid,p in places.items():
                if (sea.get(pid) or p.get("occupation") or p.get("siege") or p.get("house") in enemies
                    or (enemies and any(g["owner_house"] in enemies for g in p.get("foreign_units",())))):
                    unsafe.add(pid)
                if p.get("house") in banned or not customs.permits(p,sender,"transit"):
                    closed.add(pid)
            obstacles[sender] = unsafe,closed
        unsafe,closed = obstacles[sender]
        if unsafe.isdisjoint(route[1:]) and closed.isdisjoint(route[1:-1]):
            return list(route)
        return road(places,graph,sea,source,target,wars)

    for a,b,commercial,friendly in pairs:
        key = "|".join(sorted((houses[a]["id"],houses[b]["id"])))
        penalty = penalties.get(frozenset((a,b)),0)
        if penalty>=3 or key in agreements or key in cooling:
            continue
        for buyer,seller in ((a,b),(b,a)):
            if all(houses[n].get("owner_id") == PLAYER_ID for n in (a,b)):
                continue
            if seller not in suppliers[buyer]:
                continue
            plan = councils.get(houses[buyer]["id"])
            if not plan and not friendly:
                continue
            aid = bool(plan and plan.get("emergency") and houses[buyer].get("owner_id")!=PLAYER_ID
                       and direct_lord(houses[buyer],houses[seller]) and
                       not councils.get(houses[seller]["id"],{}).get("emergency"))
            if not aid and not commercial:
                continue
            demand = demand_by_house[buyer]
            if not aid and suppressed and PLAYER_ID in (houses[buyer].get("owner_id"),houses[seller].get("owner_id")):
                demand = {p:{g:n for g,n in goods.items() if "|".join((seller,buyer,g)) not in suppressed}
                          for p,goods in demand.items()}
            open_roads = clear and seller not in restricted and not wars.get(seller)
            candidate = best_offer(houses[buyer],houses[seller],places,
                                   demand,
                                   supply_by_house[seller],
                                   graph,sea,prices,plan,aid,councils.get(houses[seller]["id"]),shipping,wars,
                                   exchange=bool(plan and houses[seller]["id"] in councils),open_roads=open_roads,market_road=market_road)
            if not candidate and aid and commercial:
                # An emergency food appeal must not exclude a paid industrial purchase.
                aid = False
                candidate = best_offer(houses[buyer],houses[seller],places,demand,
                    supply_by_house[seller],graph,sea,prices,
                    plan,False,councils.get(houses[seller]["id"]),shipping,wars,
                    exchange=bool(plan and houses[seller]["id"] in councils),open_roads=open_roads,market_road=market_road)
            if candidate:
                rating,offer = candidate
                view = (plan or {}).get("views",{}).get(seller,{})
                trust = view.get("trust",65 if friendly else 50)
                opinion = view.get("opinion",0)
                regional = bool(houses[buyer].get("region") and houses[buyer]["region"]==houses[seller].get("region"))
                tier = "Region" if regional else "Kingdom"
                deficit = deficits[offer["destination"],offer["resource"]]
                r = (plan or {}).get("assessment",{}).get("towns",{}).get(offer["destination"],{})
                good = offer["resource"]
                rate = max(0,int(r["use"].get(good,0)-r["production"].get(good,0))) if r else deficit["weekly"]
                if good=="Metal Ore":
                    rate = max(rate,r.get("ore_demand",0))
                dest = offer["destination"]
                observed = purchases.get((buyer,dest,good),{}).get("rate",0)
                # Construction is excluded from operating consumption. Limit
                # temporary demand to work still outstanding at this settlement.
                committed = r.get("committed",{}).get(good,0)
                if committed:
                    outstanding = max(0,committed-r.get("stock",{}).get(good,0))
                    observed = min(observed,int(outstanding//terms.MIN_TERM))
                rate = max(0,int(max(rate,observed)-rates[dest,good]))
                history = deliveries[buyer,seller]
                trust = commercial_trust(history,trust,(plan or {}).get("memories",()),seller)
                status = terms.standing(history,plan,seller)
                if penalty:
                    trust,status = min(trust,45),"Unreliable" if penalty>=2 else "Probation"
                recovery = purchase(r,good)
                if recovery:
                    rate = max(0,int(r["use"].get(good,0)-r["production"].get(good,0)
                                  -rates[dest,good]-deficit.get("home_rate",0)))
                    rate = max(rate,r.get("feed_gaps",{}).get(good,0),
                               r.get("industrial_gaps",{}).get(good,0)-deficit.get("home_rate",0))
                rate,duration,purpose = terms.proposal(plan,dest,good,offer["shortage"],rate,trust,status)
                if good=="Metal" and plan and not aid and trust>=40 and status!="Unreliable":
                    debt = min(-places[dest]["stockpiles"].get(good,0),needs[dest][good])
                    if debt>0:
                        rate,duration = metal_recovery(plan,dest,debt,trust,rates[dest,good],deficit.get("home_rate",0))
                        if not rate:
                            continue
                        purpose = "Recover metal reserves"
                urgent = bool(plan and plan.get("emergency") and good in r.get("relief",{}))
                weekly = bool(not aid and plan and duration>=terms.MIN_TERM and (opinion>=-20 or len(history)>=3))
                request = not aid and houses[seller].get("owner_id")==PLAYER_ID
                if urgent and not request and budgets[buyer]["available"] < (offer["gold"]//offer["amount"])*max(1,rate)*duration:
                    weekly = False
                offer.update(standing=status,purpose=purpose,runout=r.get("first",{}).get(good),
                             balance=int(terms.production(plan,dest,good)) if r else -deficit["weekly"])
                potential = offer["amount"]
                price = offer["gold"]//potential
                if weekly:
                    offer["amount"] = int(min(max(1,rate*roundtrip.interval(offer)),offer["amount"]))
                vendor = councils.get(houses[seller]["id"])
                barter_args = offer,houses[buyer],houses[seller],needs,spare,prices,plan,vendor,shipping
                swap = None
                if weekly and vendor:
                    confidence = commercial_trust(deliveries[seller,buyer],vendor["views"].get(buyer,{}).get("trust",50),
                                                  vendor.get("memories",()),buyer)
                    payer = terms.standing(deliveries[seller,buyer],vendor,buyer)
                    if confidence>=40 and payer!="Unreliable":
                        swap = terms.barter(*barter_args,recurring=True)
                ongoing_swap = bool(swap)
                if not swap:
                    swap = terms.barter(*barter_args)
                # The original carrier collects return goods; no second ship is required.
                # Transit rights belong to the sender of each leg. If the buyer
                # cannot send goods back, consider a cash purchase instead.
                if swap and not offer.get("ships") and not road(places,graph,sea,dest,offer["origin"],wars):
                    swap = None
                # A distressed seller prefers cash for safe surplus. Keep barter
                # available if the buyer cannot cover the full proposed shipment.
                payroll_sale = (not aid and not request and vendor and
                                vendor.get("budget",{}).get("seek_sales") and
                                not vendor.get("emergency") and plan)
                if payroll_sale and swap:
                    bill = price*offer["amount"]
                    if budgets[buyer]["available"] >= bill*(roundtrip.installments(duration,roundtrip.interval(offer)) if weekly else 1) and houses[buyer]["treasury"]//4 >= bill:
                        swap = None
                if swap:
                    offer = swap
                    weekly = ongoing_swap
                    if not weekly:
                        offer["purpose"] = "Limited barter surplus"
                elif not aid:
                    funds = budgets[buyer]["available"] if plan else houses[buyer]["treasury"]//4
                    if plan and plan.get("relief") and good not in r.get("relief",{}):
                        funds = min(funds,max(0,houses[buyer]["treasury"]-plan["budget"]["reserve"]-budgets[buyer]["reserved"]))
                    if weekly and not request and funds<price*roundtrip.installments(duration,roundtrip.interval(offer)):
                        duration = (funds//price)*roundtrip.interval(offer)
                        weekly = duration>=terms.MIN_TERM
                    cap = min(houses[buyer]["treasury"]//(1 if urgent and not request else 4),funds//(roundtrip.installments(duration,roundtrip.interval(offer)) if weekly else 1))
                    if request:
                        if not cash_request(offer,price,terms.worth(plan,good,prices),cap):
                            # Keep barter possible when even one unit is unaffordable.
                            offer.update(value=price*offer["amount"],gold=0)
                    else:
                        offer["amount"] = min(offer["amount"],cap//price)
                        if offer["amount"]<1:
                            continue
                        offer["gold"] = price*offer["amount"]
                        adjusted = terms.cash_price(offer,plan,vendor,prices)
                        if not adjusted or adjusted>cap:
                            continue
                        rating = (rating[0],rating[1]*offer["gold"]/adjusted,rating[2])
                        offer["gold"] = adjusted
                if weekly and vendor and plan:
                    duration = terms.supported_weeks(offer,vendor,plan,spare,duration)
                    if duration<terms.MIN_TERM:
                        continue
                if weekly:
                    offer["duration"] = duration
                if not offer.get("ships"):
                    offer["mounts"] = mount_cost(offer["amount"],good)
                # Compare affordable quantities. A distant bulk offer should not
                # beat a nearby supplier who covers the recurring shortfall.
                useful = min(offer["amount"],rate or offer["shortage"])
                preference = rating[1]*(useful/potential)*(1+trust/100+opinion/200+.25*friendly)*(1.2 if swap else 1)
                if payroll_sale and not swap and offer["gold"]:
                    preference *= 1.5
                if not weekly and not aid and plan and not urgent and not (good=="Food" and plan.get("emergency")):
                    # A rotating shortlist of sellers must not turn a temporary purchase
                    # into an unbudgeted, de facto weekly route.
                    if "|".join((buyer,dest,good)) in recent_spot:
                        continue
                    if not recovery and rate and r.get("first",{}).get(good,99)>WINDOW and r.get("targets") and not committed:
                        continue
                    if rates[dest,good] and r.get("first",{}).get(good,99)>WINDOW:
                        continue
                    # Avoid spending the last of the annual budget on less than
                    # one week's consumption unless construction or food depends on it.
                    if (not swap and not request and not committed and good!="Food"
                            and rate and offer["amount"]<rate and plan.get("budget")
                            and funds<price*terms.MIN_TERM):
                        continue
                    if rate and duration<terms.MIN_TERM and trust>=40:
                        if r.get("first",{}).get(good,0)>WINDOW:
                            continue
                        offer["purpose"] = "Short-term supply within budget"
                regional_priority = int(regional) * (2 if friendly or opinion>0 else 1)
                candidates.append(((rating[0],regional_priority,weekly,aid,preference,rating[2]),
                                  dict(offer,pair=key,expires=turn+WINDOW*WEEK,request=request,
                                       commercial=commercial,weekly=weekly,rate=rate,tier=tier)))
    relief_orders = Counter()
    addressed = set()
    for _,offer in sorted(candidates,key=lambda item:item[0],reverse=True):
        names = participants(offer)
        buyer = offer["receiver"]
        dest,good = offer["destination"],offer["resource"]
        plan = councils.get(houses[buyer]["id"],{})
        rescue = (plan.get("emergency") and good in plan["assessment"]["towns"].get(dest,{}).get("relief",{})
                  and not any(houses[n].get("owner_id")==PLAYER_ID for n in names))
        if used & names or (buyer in relief_orders and not rescue) or offer["sender"] in relief_orders:
            continue
        if rescue and ((dest,good) in addressed or relief_orders[buyer]>=3 or
                       offer["gold"]*roundtrip.installments(offer.get("duration",1),roundtrip.interval(offer))>budgets[buyer]["available"]):
            continue
        local = next((n for n in names if houses[n].get("owner_id")==PLAYER_ID),None)
        if local:
            other = next(n for n in names if n != local)
            if not opening_terms(offer,houses,places,spare):
                continue
            db.trade_offers.insert_one(offer)
            if offer.get("aid"):
                events.append(("news",f"Emergency request from {other} · {offer['amount']} {offer['resource']}",None,"trade"))
        else:
            # Only skip invalid proposals before any stock or gold changes hands.
            try:
                shipments = prepare(offer,places,houses,spare)
            except ValueError:
                continue
            send_shipments(offer,turn,places,houses,spare,shipments)
            schedule(offer,turn)
            account = budgets[offer["receiver"]]
            account["paid"] += offer["gold"]
            account["reserved"] += offer["gold"]*(roundtrip.installments(offer.get("duration",1),roundtrip.interval(offer))-1)
            account["available"] = max(0,account["available"]-offer["gold"]*roundtrip.installments(offer.get("duration",1),roundtrip.interval(offer)))
            if not offer.get("weekly"):
                db.trade_cooldowns.update_one({"_id":offer["pair"]},{"until":turn+4*WEEK},upsert=True)
        deficit = deficits[offer["destination"],offer["resource"]]
        deficit.update(tier=offer["tier"],supplier=offer["sender"],amount=offer["amount"])
        if rescue:
            relief_orders[buyer]+=1
            addressed.add((dest,good))
            used.add(offer["sender"])
        else:
            used.update(names)
    for name,account in budgets.items():
        if houses[name]["id"] in councils:
            db.trade_budgets.update_one({"_id":houses[name]["id"]},account,upsert=True)
    db.trade_needs.update_one({"_id":"current"},{"turn":turn,"rows":list(deficits.values())},upsert=True)
    return events


def seller_floor(offer,amount,vendor,prices):
    from math import ceil
    good = offer["resource"]
    floor = offer.get("quoted",offer["gold"])*amount/offer["amount"]
    if vendor.get("policy"):
        floor = max(floor,amount*terms.worth(vendor,good,prices)+
                    terms.freight(vendor,good,amount,prices,offer.get("ships")))
    return ceil(floor-1e-8)


def select_route(offer, form, places):
    """Only the player's endpoint can change. Recompute freight for that town."""
    field = "origin" if offer.get("request") else "destination"
    town = form.get("town",offer[field])
    if town not in places or places[town]["house"]!=places[offer[field]]["house"]:
        raise ValueError("Choose a settlement of the trading house.")
    if town==offer[field]:
        return offer
    updated = dict(offer,**{field:town})
    src,dst = updated["origin"],updated["destination"]
    path = road(places,*roads(places),src,dst)
    if path:
        updated.pop("ships",None)
        updated.update(path=path,mounts=mount_cost(offer["amount"],offer["resource"]))
    else:
        trip = sea_cargo(places,naval.coastline(),src,dst,offer["resource"],offer["amount"],
                         naval.reservations())
        updated.update(trip)
    return updated


def verify_weekly(row,houses,spare):
    if not row.get("weekly"):
        return
    vendor,plan = (None if houses[name].get("owner_id")==PLAYER_ID else
                   db.strategies.find_one({"_id":houses[name]["id"]}) or {"assessment":{}}
                   for name in (row["sender"],row["receiver"]))
    weeks = terms.supported_weeks(row,vendor,plan,spare,row["duration"])
    if weeks<row["duration"]:
        raise ValueError(f"AI reserves support {weeks} weeks. Reduce the amount or change payment.")


def counter_terms(offer,form,places,houses,spare):
    """Respond to a price proposal. Never sign or dispatch a counter without consent."""
    from werkzeug.datastructures import MultiDict
    try:
        n = int(form.get("send_amount",offer["amount"]))
        if not 1<=n<=offer["amount"]:
            return
        duration = terms.term(offer,form) if offer.get("weekly") else 1
        items = form.getlist("payment")
        counts = [int(v) for v in form.getlist("quantity")]
        if (not items or len(items)!=len(set(items)) or len(items)!=len(counts) or
                min(counts)<1 or any(g not in ("Gold",*GOODS) or g==offer["resource"] for g in items)):
            return
    except (ValueError,TypeError):
        return
    def test(payment):
        candidate = MultiDict(dict(custom="1",duration=duration,send_amount=n))
        for g,v in payment.items():
            candidate.add("payment",g)
            candidate.add("quantity",v)
        try:
            deal = negotiate(offer,candidate,houses,spare,places[offer["destination"]])
            verify_weekly(deal,houses,spare)
            prepare(deal,places,houses,spare)
            return dict(amount=n,duration=duration,payments=payment)
        except ValueError:
            return
    def bargain(limit):
        # Keep the valuation private. Move halfway toward it only when the
        # other house improves its bid on the same exchange.
        buying = offer.get("request")
        bid = dict(zip(items,counts))
        last = offer.get("counter") or {}
        previous = last.get("bid",{})
        old = last.get("payments",{})
        same = (last.get("town")==form.get("town") and last.get("amount")==n
                and last.get("duration")==duration and previous.keys()==bid.keys()
                and old.keys()==limit.keys())
        reply = "These are our terms. What do you think?"
        if same:
            direction = 1 if buying else -1
            improved = bid!=previous and all(direction*(previous[g]-bid[g])>=0 for g in bid)
            payment = dict(old)
            if improved:
                for g,v in limit.items():
                    if direction*(v-old[g])>0:
                        payment[g] += direction*((abs(v-old[g])+1)//2)
            if payment!=old:
                reply = "We can meet you partway."
            elif (held := test(old)):
                return dict(held,bid=previous,reply="We stand by our last offer.")
            else:
                same = False
        if not same:
            payment = {g:max(1,v*3//4) if buying else v+(v+3)//4 for g,v in limit.items()}
        proposal = test(payment) or test(limit)
        if proposal:
            return dict(proposal,bid=bid,reply=reply)

    if offer.get("request"):
        if items==["Gold"] and offer.get("opening",{}).get("Gold"):
            buyer = houses[offer["receiver"]]
            plan = db.strategies.find_one({"_id":buyer["id"]}) or {}
            funds = terms.current_budget(buyer,plan,db.campaign.find_one()["turn"])["available"]
            n = min(n,(funds//duration)*offer["amount"]//offer["opening"]["Gold"])
            if not n:
                return
        # Find the largest affordable proportional payment in the requested goods.
        lo,hi,best = 1,1000,None
        while lo<=hi:
            mid = (lo+hi)//2
            proposal = test({g:max(1,v*mid//1000) for g,v in zip(items,counts)})
            if proposal:
                best,lo = proposal,mid+1
            else:
                hi = mid-1
        if best:
            return bargain(best["payments"])
        buyer = houses[offer["receiver"]]
        plan = db.strategies.find_one({"_id":buyer["id"]}) or {}
        available = terms.current_budget(buyer,plan,db.campaign.find_one()["turn"])["available"]
        price = min(available//duration,offer["gold"],int(n*terms.worth(plan,offer["resource"],load_trade_prices()["prices"])))
    else:
        vendor = db.strategies.find_one({"_id":houses[offer["sender"]]["id"]}) or {}
        price = seller_floor(offer,n,vendor,load_trade_prices()["prices"])
    if price and (counter:=bargain({"Gold":price})):
        return counter
    if offer.get("opening") and (alternative:=test(offer["opening"])):
        return dict(alternative,bid=dict(zip(items,counts)),reply="We can still offer our original payment.")


def respond(key, accept, form=None, *, preview=False, cancel=False, at=None):
    with db.transaction():
        collection = db.trade_agreements if cancel else db.trade_offers
        offer = collection.find_one({"_id":key})
        turn = db.campaign.find_one()["turn"] if at is None else at
        houses = {h["name"]:h for h in db.houses.find()}
        places = {p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
        if not offer or not any(houses.get(n,{}).get("owner_id") == PLAYER_ID for n in participants(offer)):
            raise ValueError("No pending offer for your house.")
        if cancel:
            actor = next(n for n in participants(offer) if houses[n].get("owner_id")==PLAYER_ID)
            db.trade_offers.delete_one({"amends":key})
            db.trade_offers.delete_one({"renewal":key})
            archive(offer,turn,"Cancelled")
            terms.breach(offer,actor,turn)
            collection.delete_one({"_id":key})
            db.trade_cooldowns.update_one({"_id":offer["pair"]},{"until":turn+WINDOW*WEEK},upsert=True)
            return "Weekly trade ended. Departed shipments will finish their journeys."
        if offer.get("amends"):
            if preview:
                raise ValueError("Revised terms can only be accepted or declined.")
            target = {"_id":offer["amends"]}
            deal = db.trade_agreements.find_one(target)
            if accept:
                if (not deal or turn>=offer["expires"] or not terms.remaining(deal)
                        or not valid(deal,places,houses) or terms.payments(deal)!=offer["previous"]):
                    raise ValueError("The proposed revision is no longer valid.")
                if offer.get("release_trade"):
                    archive(deal,turn,"Mutual release")
                    db.trade_agreements.delete_one(target)
                    db.trade_offers.delete_one({"amends":deal["_id"]})
                    db.trade_offers.delete_one({"renewal":deal["_id"]})
                    return "Agreement ended by consent. No penalty."
                change = {k:offer[k] for k in ("payments","payment","quantity","gold","origin","destination","amount","mounts","path") if k in offer}
                if not valid(offer,places,houses):
                    raise ValueError("The proposed town is no longer eligible.")
                spare = {}
                outlook(places,signed=spare)
                terms.allocate({},spare,[d for d in db.trade_agreements.find() if d["_id"]!=deal["_id"]])
                prepare(dict(deal,**change),places,houses,spare)
                db.trade_agreements.update_one(target,change)
            db.trade_offers.delete_one({"_id":key})
            return "Revised terms apply from the next shipment." if accept else "Original agreement retained."
        if accept:
            if turn >= offer["expires"] or not valid(offer,places,houses):
                raise ValueError("The offer is no longer valid.")
            penalty = terms.penalties(turn).get(frozenset(participants(offer)),0)
            if not offer.get("aid") and (penalty>=3 or penalty>=2 and offer.get("weekly")):
                raise ValueError("Recent trade defaults prevent signing these terms.")
            _, spare = outlook(places)
            terms.allocate({},spare,list(db.trade_agreements.find()))
            form = form or {}
            if offer.get("aid") and form.get("partial"):
                from game.envoys import relief
                n=int(form["partial"])
                if n<1 or n>offer["amount"]:
                    raise ValueError("Check the quantity offered.")
                if n<offer["amount"]:
                    result=relief(dict(actor=offer["receiver"],recipient=offer["sender"],good=offer["resource"],
                                  town=offer["destination"],amount=offer["amount"]),turn,True,n)
                    db.trade_offers.delete_one({"_id":key})
                    return result
            fleet=None
            if form.get("merchant_fleet"):
                from game import merchant_fleets as mf
                fleet=db.merchant_fleets.find_one({"_id":form.get("merchant_fleet")})
                if (not fleet or fleet.get("voyage") or not offer.get("weekly") or offer.get("aid") or offer.get("renewal")
                    or houses.get(fleet["owner"],{}).get("owner_id")!=PLAYER_ID or fleet["owner"] not in participants(offer)):
                    raise ValueError("Choose a docked merchant fleet and a new recurring commercial agreement.")
                field="origin" if offer["sender"]==fleet["owner"] else "destination"
                offer=dict(offer,**{field:fleet["home"]})
                other=offer["destination"] if field=="origin" else offer["origin"]
                path=mf.safe_path(naval.coastline(),places,fleet["owner"],fleet["home"],fleet["home"],other)
                if not path or not mf.secure(places.get(other)) or not mf.secure(places.get(fleet["home"])):
                    raise ValueError("Both agreement endpoints must have secure ports and a safe route.")
                offer.update(ships=sum(fleet["ships"].values()),path=path,mounts=0,interval=max(1,2*(len(path)-1)),per_voyage=True)
            elif form.get("custom") and not offer.get("aid"):
                offer = select_route(offer,form,places)
            try:
                agreed = negotiate(offer,form,houses,spare,places[offer["destination"]])
                verify_weekly(agreed,houses,spare)
                if fleet:
                    test=dict(agreed,_id="preview",started=turn,next_due=turn+WEEK)
                    r=mf.agreement_route(test,fleet)
                    mf.validate_assignment(fleet,r,places[fleet["home"]],verify_agreement=False)
                elif form.get("custom"):
                    prepare(agreed,places,houses,spare)
            except ValueError:
                if fleet or form.get("decision")!="suggest" or not form.get("custom") or offer.get("aid"):
                    raise
                counter = counter_terms(offer,form,places,houses,spare)
                if not counter:
                    raise
                counter["town"] = form.get("town")
                db.trade_offers.update_one({"_id":key},{"counter":counter,"expires":turn+WINDOW*WEEK})
                return {"counter":key,"messages":["Counteroffer received. Review the revised terms."]}
            offer = agreed
            if fleet:
                if preview:
                    return f"Accepted terms: {offer['amount']} {offer['resource']} per voyage. The fleet will wait for every agreed resource and payment."
                offer.update(fleet_id=fleet["_id"],fleet_waiting=False,per_voyage=True)
                d=schedule(offer,turn)
                db.trade_agreements.update_one({"_id":d["_id"]},{"next_due":turn+WEEK})
                route=mf.agreement_route(d,fleet)
                fleet["routes"].append(route); mf.save(fleet)
                db.trade_offers.delete_one({"_id":key})
                db.trade_cooldowns.update_one({"_id":offer["pair"]},{"until":turn+WINDOW*WEEK},upsert=True)
                return "Per-voyage agreement signed and assigned to your merchant fleet."
            if preview:
                legs = prepare(offer,places,houses,spare)
                partner = offer["receiver"] if offer.get("request") else offer["sender"]
                outbound = legs[0][0]
                count = outbound.get("ships") or outbound["mounts"]
                unit = "trade ship" if outbound.get("ships") else "mount"
                transport = f"{count} {unit}{'s' if count!=1 else ''}"
                result = f"{partner} would accept. {travel.eta(outbound,places)}w travel · {transport}."
                if offer.get("low_return"):
                    result += " Low return for your house · You are asking for less than 75% of the base value."
                if offer.get("weekly"):
                    total = ", ".join(f"{n*offer['duration']:,} {g}" for g,n in terms.payments(offer).items())
                    result += f" Full term · {total} for {offer['amount']*offer['duration']:,} {offer['resource']}."
                if len(legs)>1:
                    total = sum(trip.get("ships") or trip["mounts"] for trip,_ in legs[1:])
                    unit = "ship" if offer.get("ships") else "mount"
                    result += f" Return cargo · {total} {unit}{'s' if total!=1 else ''}."
                return result
            if offer.get("renewal") and turn<offer["begins"]:
                target = {"_id":offer["renewal"]}
                if not db.trade_agreements.find_one(target):
                    raise ValueError("The original agreement has ended.")
                prepare(offer,places,houses,spare)
                db.trade_agreements.update_one(target,{"successor":dict(offer,signed=True)})
                db.trade_offers.delete_one({"_id":key})
                return "Renewal signed. New terms begin when the current term ends."
            dispatch(offer,turn,places,houses,spare)
            schedule(offer,turn)
        elif offer.get("aid"):
            from game.envoys import relief
            relief(dict(actor=offer["receiver"],recipient=offer["sender"],good=offer["resource"],
                        town=offer["destination"],amount=offer["amount"]),turn,False)
        db.trade_offers.delete_one({"_id":key})
        if offer.get("prior"):
            archive(offer["prior"],turn,"Renewed" if accept else "Renewal declined")
        if not offer.get("aid") and not accept:
            defer_invitation(offer,turn,declined=True)
        else:
            if not offer.get("aid"):
                db.trade_reminders.delete_one({"_id":invitation_id(offer)})
            db.trade_cooldowns.update_one({"_id":offer["pair"]},{"until":turn+WINDOW*WEEK},upsert=True)
        if offer.get("aid"):
            return "Emergency aid dispatched." if accept else "Relief request declined."
        if not accept:
            return "Trade offer declined."
        return "Weekly trade started." if offer.get("weekly") else "Terms accepted. Shipment dispatched."


def opening_terms(offer,houses,places,spare):
    """Use the same negotiating, budget, logistics and term checks as the reply."""
    from werkzeug.datastructures import MultiDict
    if offer.get("aid"):
        try:
            prepare(offer,places,houses,spare)
            return True
        except ValueError:
            return False
    purchase=offer.get("request")
    payment=terms.payments(offer)
    options=[payment] if payment and all(payment.values()) else []
    if purchase:
        g=offer["resource"]
        buyer=houses[offer["receiver"]]
        plan=db.strategies.find_one({"_id":buyer["id"]}) or {}
        prices=load_trade_prices()["prices"]
        budget=offer.get("value",offer["gold"])
        for good,n in spare[offer["destination"]].items():
            if good==g or n<1:
                continue
            rate=terms.worth(plan,good,prices)
            pay=min(int(n),int(budget/max(rate,1e-6)))
            if pay:
                options.append({good:pay})
        if offer.get("gold"):
            options.append({"Gold":offer["gold"]})
    for option in options:
        form=MultiDict(dict(custom="1",duration=offer.get("duration",1)))
        for good,n in option.items():
            form.add("payment",good)
            form.add("quantity",n)
        try:
            deal=negotiate(offer,form,houses,spare,places[offer["destination"]])
            verify_weekly(deal,houses,spare)
            prepare(deal,places,houses,spare)
        except ValueError:
            continue
        offer["opening"]=dict(option)
        return True
    return False


def trading_outlook(offer,places,houses,spare,needs,turn):
    """Qualitative availability for the AI town only, without exposing inventories."""
    from game.policies import SETTINGS
    selling=houses[offer["sender"]].get("owner_id")!=PLAYER_ID
    pid=offer["origin" if selling else "destination"]
    h=houses[places[pid]["house"]]
    plan=db.strategies.find_one({"_id":h["id"]}) or {}
    report=plan.get("assessment",{}).get("towns",{}).get(pid,{})
    available,seeking={},{}
    for g,n in needs.get(pid,{}).items():
        if n>0:
            seeking[g]="Urgent" if report.get("first",{}).get(g,999)<=SETTINGS["urgent_weeks"] else "Low reserves"
    if not selling:
        seeking.setdefault(offer["resource"],"Requested")
    for g,n in spare.get(pid,{}).items():
        if n<1 or g in seeking:
            continue
        if not offer.get("ships") and g!="Mounts" and spare[pid].get("Mounts",0)<1:
            continue
        if not customs.direct(places[pid],places[offer["destination" if selling else "origin"]],g):
            continue
        if offer.get("weekly"):
            row=dict(offer,origin=pid,destination=offer["destination" if selling else "origin"],resource=g,amount=1,payments={},gold=0)
            duration=offer.get("duration",terms.MIN_TERM)
            if terms.supported_weeks(row,plan or {"assessment":{}},None,spare,duration)<duration:
                continue
        available[g]="Surplus" if terms.production(plan,pid,g)>0 else "Available"
    if not selling and offer["gold"] and terms.current_budget(h,plan,turn)["available"]>=offer.get("duration",1):
        available["Gold"]="Available"
    return dict(available=available,seeking=seeking)
