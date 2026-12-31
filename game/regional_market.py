"""Regional gold order books. One lot is 100 units, shipped by the seller."""
from collections import Counter, defaultdict
from heapq import heappush, heappop
from math import ceil
from game import customs, naval, waters, roundtrip, travel, commerce
from game.storage import db
from game.calendar import WEEK
from game.player import PLAYER_ID
from game.commerce import GOODS

LAND, SEA = 12, 26


def record(deal, turn):
    # A paid departure sets the price. Unfilled bids never enter the tape.
    db.board_sales.insert_one(dict(turn=turn, **{k:deal[k] for k in
        ("board","resource","sender","receiver","amount","gold","weekly","origin","destination")}))


def history(turn):
    groups=defaultdict(list)
    for row in db.board_sales.snapshot():
        age=(turn-row["turn"])//WEEK
        if 0<=age<52:
            groups[row["board"],row["resource"]].append((age,row))
    return groups


def summary(rows):
    def avg(start,end):
        lots=sum(r["amount"] for age,r in rows if start<=age<end)
        return round(100*sum(r["gold"] for age,r in rows if start<=age<end)/lots) if lots else None
    return dict(recent=avg(0,13),year=avg(0,52),previous=avg(13,26),
                volume=sum(r["amount"] for age,r in rows if age==0),
                last=next((round(r["gold"]*100/r["amount"]) for age,r in sorted(rows,key=lambda x:x[0])),None),
                series=[avg(i,i+4) for i in range(48,-1,-4)])


class Board:
    def __init__(self,turn,places,houses,graph,sea):
        from game import deals
        self.turn,self.places,self.houses=turn,places,houses
        self.graph,self.sea=graph,sea
        self.wars=deals.embargoes()
        self.rules=self.wars[None]
        self.regions={h["name"]:h.get("region") or "Realm" for h in houses.values()}
        self.owned=defaultdict(list)
        self.ports=[]
        for pid,p in places.items():
            if p.get("house") in houses and not (p.get("occupation") or p.get("siege")):
                self.owned[p["house"]].append(pid)
                if naval.ready(p):
                    self.ports.append(pid)
        self.coast=naval.coastline() if self.ports else {}
        self.connections={}
        self.sales=history(turn)
        self.orders=[dict(r) for r in db.board_orders.snapshot()]

    def access(self,name):
        if name in self.connections:
            return self.connections[name]
        owned=self.owned[name]
        home=self.regions[name]
        found={home:(0,"Home","Local")} if owned else {}
        enemies=self.wars.get(name,())
        blocked={r["actor"] for r in self.rules if r["target"]==name and r["kind"]=="transit"}
        embargo={n for r in self.rules if r["kind"]=="embargo" and name in (r["actor"],r["target"])
                 for n in (r["actor"],r["target"]) if n!=name}
        def visit(pid,d,mode):
            p=self.places[pid]
            owner=p["house"]
            if owner in enemies or owner in embargo or not customs.permits(p,name,"trade"):
                return
            region=self.regions[owner]
            item=(d,mode,p["name"])
            if region not in found or item<found[region]:
                found[region]=item
        queue=[]
        for pid in owned:
            heappush(queue,(0,pid))
        seen=set()
        while queue:
            d,pid=heappop(queue)
            if pid in seen: continue
            seen.add(pid)
            p=self.places[pid]
            owner=p.get("house")
            if owner not in self.houses or owner in enemies or p.get("occupation") or p.get("siege"): continue
            if any(g["owner_house"] in enemies for g in p.get("foreign_units",())): continue
            visit(pid,d,"Land")
            if owner in blocked or not customs.permits(p,name,"transit"): continue
            for nxt in self.graph.get(pid,()):
                if nxt not in seen and nxt in self.places:
                    cost=d+travel.cost(self.places[nxt])
                    if cost<=LAND: heappush(queue,(cost,nxt))
        for src in owned:
            if src not in self.ports: continue
            paths=naval.sea_paths(self.coast,src)
            for dst in self.ports:
                if self.regions[self.places[dst]["house"]]==home: continue
                route=waters.to_port(self.coast.state,paths,dst)
                if route and len(route)+1<=SEA: visit(dst,len(route)+1,"Sea")
        self.connections[name]=found
        return found

    def live(self,o):
        return (o["amount"]>0 and o["expires"]>self.turn and o["owner"] in self.houses
                and o["town"] in self.owned[o["owner"]] and o["board"] in self.access(o["owner"]))

    def post(self,name,data,auto=False,*,preview=False):
        side,good,board,pid=(data.get(k) for k in ("side","resource","board","town"))
        if side not in ("buy","sell") or good not in GOODS or board not in self.access(name) or pid not in self.owned[name]:
            raise ValueError("Choose an accessible market, resource and your own open settlement.")
        amount,price,duration,ttl=(int(data.get(k,0)) for k in ("amount","price","duration","ttl"))
        if amount<100 or amount%100 or price<1 or not 1<=ttl<=52 or duration and not 10<=duration<=52:
            raise ValueError("Use lots of 100, positive gold, 1–52 listing weeks and 10–52 contract weeks.")
        row=dict(side=side,resource=good,board=board,town=pid,owner=name,amount=amount,price=price,
                 duration=duration,created=self.turn,expires=self.turn+ttl*WEEK,auto=auto)
        if not auto:
            mine=[r for r in self.orders if r["owner"]==name and self.live(r) and r["side"]==side]
            if side=="buy" and sum(r["price"]*r["amount"]//100 for r in mine)+price*amount//100>self.houses[name]["treasury"]:
                raise ValueError("Not enough gold for the opening shipments of your bids.")
            if side=="sell" and sum(r["amount"] for r in mine if r["town"]==pid and r["resource"]==good)+amount>self.places[pid]["stockpiles"].get(good,0):
                raise ValueError("Not enough unlisted stock at this town.")
        if preview:return row
        row["_id"]=db.board_orders.insert_one(row.copy())
        self.orders.append(row)
        return row

    def remove(self,row):
        db.board_orders.delete_one({"_id":row["_id"]})
        self.orders.remove(row)

    def trade(self,s,b,stock,cash,broker=None,*,preview=False):
        from game import deals
        a,z=s["owner"],b["owner"]
        src,dst=s["town"],b["town"]
        good=s["resource"]
        if a==z or s["price"]>b["price"] or any(s[k]!=b[k] for k in ("resource","board","duration")):
            return
        price=s["price"] if s["created"]<=b["created"] else b["price"]
        cap=min(s["amount"],b["amount"],stock[src].get(good,0),100*(min(cash[z],self.houses[z]["treasury"])//price))
        if cap<100 or z in self.wars.get(a,()) or not customs.direct(self.places[src],self.places[dst],good,self.rules):
            return
        if roundtrip.busy(src,dst,self.places) or roundtrip.busy(dst,src,self.places): return
        path=deals.road(self.places,self.graph,self.sea,src,dst,self.wars)
        try:
            route,water,ships,space,_=roundtrip.route_mode(src,dst,self.places,path,cap,coast=self.coast)
            if space is None:
                mounts=stock[src].get("Mounts",0)
                space=mounts*3 if good!="Mounts" else mounts*3//4
            qty=int(min(cap,space)//100)*100
            if qty<100:return
            term=s["duration"]
            interval=roundtrip.cycle(route,self.places,water)
            if term and interval>=term: return
            if term and b["auto"]:
                qty=min(qty,100*(cash[z]//(price*roundtrip.installments(term,interval))))
                if qty<100:return
            gold=qty//100*price
            offer=dict(origin=src,destination=dst,resource=good,amount=qty,sender=a,receiver=z,
                gold=gold,payments={"Gold":gold},weekly=bool(term),duration=term,aid=False,
                pair="|".join(sorted((self.houses[a]["id"],self.houses[z]["id"]))),
                board=s["board"],purpose="Regional market",ships=sum(ships.values()),path=route,
                step=0,automatic=True,interval=interval)
            shipments=deals.prepare(offer,self.places,self.houses,stock)
        except ValueError:
            return
        if preview:
            plan=shipments[0][0]["_roundtrip_plan"]
            eta=len(route)-1 if water else travel.points(route,self.places)
            return dict(amount=qty,gold=gold,arrival=eta,back=interval,
                        ships=offer["ships"],mounts=plan["creation"])
        if broker:shipments[0][0]["_roundtrip_plan"]["cargo"][0]["resale"]=broker
        deals.send_shipments(offer,self.turn,self.places,self.houses,stock,shipments)
        agreement=deals.schedule(offer,self.turn)
        cash[z]-=gold*(roundtrip.installments(term,interval) if term else 1)
        for r in (s,b):
            r["amount"]-=qty
            if "_id" in r:
                if r["amount"]:db.board_orders.update_one({"_id":r["_id"]},{"amount":r["amount"]})
                else:self.remove(r)
        return offer,agreement

    def quote(self,region,g,plan,pid,h,buy):
        r=plan["assessment"]["towns"][pid]
        use=r["use"].get(g,0)
        made=r["production"].get(g,0)
        stock=r.get("stock",self.places[pid]["stockpiles"]).get(g,0)
        target=r["targets"].get(g,0)
        urgency=commerce.value(stock,target,made,use,r.get("committed",{}).get(g,0)>0)
        house=plan.get("policy",{}).get("prices",{}).get(g,urgency)
        # Gold opportunity cost from this house's own cash flow and local productivity.
        income=max(0,plan.get("budget",{}).get("income",0))
        cash=max(0,h["treasury"]-plan.get("budget",{}).get("reserve",0))
        local=(income+cash/52)/max(1,len(self.owned[h["name"]]))
        # Compare a lot with the town's weekly throughput. A missing industry
        # cannot justify spending the entire treasury on a single lot.
        volume=max(made,use,max(stock,target)/13)
        worth=(house+urgency)/2*local*(100/(100+volume))**.5
        tape=self.sales[region,g]
        if tape:
            price=sum(r["gold"] for _,r in tape)*100/sum(r["amount"] for _,r in tape)
            worth=.7*price+.3*worth
        if buy and r.get("first",{}).get(g,99)<=4:worth*=1.6
        return max(1,round(worth))

    def advertise(self,plans,needs,stock,cash):
        listings=defaultdict(list)
        for o in self.orders:
            listings[o["resource"],o["side"]].append(o)
        for name,h in sorted(self.houses.items()):
            plan=plans.get(h["id"])
            if h.get("owner_id")==PLAYER_ID or not plan or not self.owned[name]: continue
            regions=self.access(name)
            existing=[o for o in self.orders if o["owner"]==name]
            funds=cash[name]-sum(o["amount"]//100*o["price"] for o in existing if o["side"]=="buy")
            for buy in (True,False):
                side="buy" if buy else "sell"
                limit=2-sum(o["side"]==side for o in existing)
                if limit<=0:continue
                candidates=[]
                for pid in self.owned[name]:
                    r=plan["assessment"]["towns"].get(pid)
                    if not r: continue
                    for g,n in (needs if buy else stock).get(pid,{}).items():
                        if g not in GOODS or n<(1 if buy else 100) or any(o["resource"]==g for o in existing):continue
                        if not buy and (needs.get(pid,{}).get(g) or not (stock[pid].get("Mounts",0)>=34 or naval.merchants(self.places[pid]))):continue
                        rate=r["production"].get(g,0)-r["use"].get(g,0)
                        priority=n/max(1,r["targets"].get(g,0),100)
                        if buy:priority+=max(0,13-r.get("first",{}).get(g,99))
                        candidates.append((priority,pid,g,n,rate))
                for _,pid,g,n,rate in sorted(candidates,reverse=True):
                    if any(o["resource"]==g for o in existing):continue
                    region=self.regions[name]
                    duration=26 if (rate<=-5 if buy else rate>=5) else 0
                    quotes={}
                    def price(board):
                        if board not in quotes:quotes[board]=self.quote(board,g,plan,pid,h,buy)
                        return quotes[board]
                    options=[]
                    for other in listings[g,"sell" if buy else "buy"]:
                        board=other["board"]
                        if board not in regions or other["owner"]==name or other["owner"] in self.wars.get(name,()): continue
                        margin=(price(board)-other["price"])*(1 if buy else -1)
                        if margin<0 or (other["duration"] and not duration):continue
                        options.append((margin,-regions[board][0],board,other["duration"]))
                    if options:_,_,region,duration=max(options)
                    quote=price(region)
                    lots=min(5,ceil(n/100) if buy else int(n//100))
                    if duration:lots=min(lots,max(1,int(abs(rate)//10)))
                    if buy:lots=min(lots,int(funds//quote))
                    if lots<1:continue
                    row=self.post(name,dict(board=region,side=side,resource=g,amount=lots*100,price=quote,
                        town=pid,duration=duration,ttl=4),True)
                    existing.append(row)
                    listings[g,side].append(row)
                    if buy:funds-=lots*quote
                    limit-=1
                    if not limit:break

    def match(self,stock,cash,needs,active):
        asks=defaultdict(list)
        bids=[]
        for o in self.orders:
            if o["side"]=="sell":asks[o["board"],o["resource"],o["duration"]].append(o)
            else:bids.append(o)
        for b in sorted(bids,key=lambda o:(-o["price"],o["created"],o["_id"])):
            key=b["board"],b["resource"],b["duration"]
            pid,g=b["town"],b["resource"]
            if b["auto"] and not needs.get(pid,{}).get(g):
                self.remove(b)
                continue
            for s in sorted(asks[key],key=lambda o:(o["price"],o["created"],o["_id"])):
                if not b["amount"] or s["price"]>b["price"]:break
                if not s["amount"]:continue
                result=self.trade(s,b,stock,cash)
                if not result:continue
                offer,agreement=result
                if agreement:active.append(agreement)
                needs[pid][g]=max(0,needs[pid].get(g,0)-offer["amount"])
                if b["auto"] and not needs[pid][g]:break

    def resell(self,plans,stock,cash):
        # Only risk a small share of discretionary money. The second leg
        # must await physical arrival and can still lose its buyer.
        from game import deals,storehouse
        best={}
        for o in self.orders:
            if not o["amount"] or o["duration"] or o["side"]!="buy":continue
            key=o["resource"],o["board"]
            if key not in best or best[key]["price"]<o["price"]:best[key]=o
        for name,h in sorted(self.houses.items()):
            plan=plans.get(h["id"],{})
            if (h.get("owner_id")==PLAYER_ID or not plan or plan.get("emergency") or
                len(self.access(name))<2 or (plan.get("traits",{}).get("greed",0)<65 and
                not set(plan.get("ambitions",())) & {"Build a fortune","Lead maritime trade"})):continue
            options=[]
            for o in self.orders:
                if o["side"]!="sell" or o["duration"] or o["owner"]==name or o["board"] not in self.access(name) or o["price"]*10>cash[name]:continue
                for region in self.access(name):
                    b=best.get((o["resource"],region))
                    if not b or region==o["board"] or b["owner"] in (name,o["owner"]):continue
                    gain=b["price"]-o["price"]
                    if gain>=max(2,o["price"]*.3):options.append((gain,o,b))
            for gain,s,b in sorted(options,key=lambda x:-x[0])[:3]:
                done=False
                for pid in self.owned[name]:
                    p=self.places[pid]
                    if storehouse.capacity(p)-sum(p["stockpiles"].values())<100:continue
                    if not customs.direct(p,self.places[b["town"]],s["resource"],self.rules):continue
                    path=deals.road(self.places,self.graph,self.sea,pid,b["town"],self.wars)
                    try:
                        route,water,_,space,_=roundtrip.route_mode(pid,b["town"],self.places,path,100,coast=self.coast)
                    except ValueError:continue
                    if not water and stock[pid].get("Mounts",0)<34:continue
                    bid=dict(owner=name,town=pid,resource=s["resource"],price=s["price"],amount=100,
                             duration=0,board=s["board"],created=self.turn,auto=True)
                    if self.trade(s,bid,stock,cash,dict(board=b["board"],price=b["price"])):
                        done=True
                        break
                if done:break


def arrived(trip,turn):
    info=trip["resale"]
    if trip["amount"]>=100:
        db.board_orders.insert_one(dict(owner=trip["receiver"],town=trip["destination"],side="sell",
            resource=trip["resource"],amount=100,created=turn,expires=turn+13*WEEK,
            duration=0,auto=True,resale=True,**info))


def review(turn,places,houses,graph,sea,councils,needs,spare,budgets,active):
    board=Board(turn,places,houses,graph,sea)
    for o in board.orders[:]:
        if not board.live(o):board.remove(o)
    for sale in db.board_sales.snapshot():
        if sale["turn"]<=turn-52*WEEK:db.board_sales.delete_one({"_id":sale["_id"]})
    cash={n:int(budgets[n]["available"]) if h.get("owner_id")!=PLAYER_ID else h["treasury"] for n,h in houses.items()}
    opening=cash.copy()
    stock=spare.copy()
    for pid,p in places.items():
        if houses[p["house"]].get("owner_id")==PLAYER_ID:
            stock[pid]=Counter(p["stockpiles"])
    board.advertise(councils,needs,stock,cash)
    board.match(stock,cash,needs,active)
    if turn//WEEK%4==0:board.resell(councils,stock,cash)
    for pid in stock:
        if stock[pid] is not spare[pid]:
            for g in spare[pid]:spare[pid][g]=min(spare[pid][g],stock[pid][g])
    for name in budgets:
        budgets[name]["available"]=max(0,budgets[name]["available"]-opening[name]+cash[name])


def panel(player,form):
    from game import deals
    name=player["name"]
    turn=db.campaign.find_one()["turn"]
    places={p["id"]:p for p in db.province_details.find() if not p.get("is_sea")}
    houses={h["name"]:h for h in db.houses.find()}
    board=Board(turn,places,houses,*deals.roads(places))
    access=board.access(name)
    if not access:raise ValueError("No open settlements.")
    message=""
    if form:
        action=form.get("action")
        if action in ("post","edit","fill") and any(not str(form.get(k,"0")).isdecimal()
                for k in ("amount","price","duration","ttl")):
            raise ValueError("Enter positive whole numbers.")
        target=next((o for o in board.orders if o["_id"]==form.get("id")),None)
        if action in ("remove","edit"):
            if not target or target["owner"]!=name:raise ValueError("Listing no longer available.")
            board.remove(target)
            message="Listing withdrawn."
        if action in ("edit","post"):
            board.post(name,form)
            message="Order posted. Matching runs each week."
        elif action in ("fill","preview"):
            if not target or not board.live(target) or target["board"] not in access or target["owner"]==name:
                raise ValueError("Listing unavailable. Refresh the market.")
            amount=int(form["amount"])
            if amount>target["amount"]:raise ValueError("Fewer goods are available. Refresh the market.")
            data=dict(target,side="sell" if target["side"]=="buy" else "buy",amount=amount,town=form["town"],ttl=1)
            preview=action=="preview"
            mine=board.post(name,data,preview=preview)
            s,b=(target,mine) if data["side"]=="buy" else (mine,target)
            stock={s["town"]:Counter(places[s["town"]]["stockpiles"])}
            if s["auto"]:
                plan=db.strategies.find_one({"_id":houses[s["owner"]]["id"]}) or {}
                report=plan.get("assessment",{}).get("towns",{}).get(s["town"],{})
                for g,n in report.get("targets",{}).items():
                    stock[s["town"]][g]=max(0,int(stock[s["town"]][g]-n))
            buyer=houses[b["owner"]]
            limit=buyer["treasury"]
            if b["auto"]:
                council=db.strategies.find_one({"_id":buyer["id"]})
                limit=deals.terms.current_budget(buyer,council,turn)["available"]
            result=board.trade(s,b,stock,{b["owner"]:limit},preview=preview)
            if not result:
                raise ValueError("Shipment blocked. Check stock, gold, access, free transport and contract length.")
            if preview:return result
            if mine["amount"]:board.remove(mine)
            offer,_=result
            board.sales=history(turn)
            message=f"Dispatched {offer['amount']:,} {offer['resource']} for {offer['gold']:,} gold. Round trip {offer['interval']} weeks."
        elif action=="cancel":
            row=db.trade_agreements.find_one({"_id":form.get("id")})
            if not row or not row.get("board"):raise ValueError("Contract unavailable.")
            message=deals.respond(row["_id"],False,cancel=True)
        elif action!="remove":raise ValueError("Unknown order.")
    orders=[o for o in board.orders if o["board"] in access and board.live(o)]
    names={pid:p["name"] for pid,p in places.items()}
    contracts=[dict(id=d["_id"],board=d["board"],duration=d.get("duration",26),resource=d["resource"],amount=d["amount"],gold=d["gold"],
                    seller=d["sender"],buyer=d["receiver"],origin=names.get(d["origin"]),destination=names.get(d["destination"]),
                    due=max(0,(d["next_due"]-turn)//WEEK),left=max(0,(d["expires"]-turn)//WEEK),interval=d["interval"])
               for d in db.trade_agreements.find() if d.get("board") and name in deals.participants(d)]
    return dict(name=name,home=board.regions[name],gold=houses[name]["treasury"],goods=GOODS,
        access=access,orders=[dict(o,place=names[o["town"]],left=(o["expires"]-turn)//WEEK) for o in orders],
        towns=[dict(id=k,name=names[k],stock=places[k]["stockpiles"]) for k in board.owned[name]],
        contracts=contracts,message=message,prices={r:{g:summary(board.sales[r,g]) for g in GOODS} for r in access},
        sales=[dict(r,age=age) for (region,g),rows in board.sales.items() if region in access for age,r in rows])

