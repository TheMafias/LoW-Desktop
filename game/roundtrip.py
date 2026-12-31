"""Experimental reusable economic carriers. Cargo records retain legacy projections.
A vehicle is one transport_routes row and one or more synchronized cargo lines.
Only the lead line represents the physical carrier for ship allocation and travel.
"""
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil
from game.storage import db
from game.calendar import WEEK
from game import travel, naval

_cache=ContextVar("roundtrip_cache",default=None)
@contextmanager
def weekly():
    token=_cache.set({})
    try: yield
    finally: _cache.reset(token)

def states():
    if db.connection is None:
        return {}
    cache=_cache.get()
    if cache is not None and "routes" in cache:
        return cache["routes"]
    rows={r["_id"]:r for r in db.transport_routes.snapshot()}
    if cache is not None: cache["routes"]=rows
    return rows

def key(source,target,place):
    return f'{place.get("house","")}|{source}|{target}'

def route_for(source,target,places):
    return states().get(key(source,target,places[source]))

def route_key(source,target,places):
    return key(source,target,places[source])

def valid_state(state,places):
    return (state and places.get(state["home"],{}).get("house")==state["owner"]
            and places.get(state["target"],{}).get("house")==state["partner"])

def current(source,target,places):
    state=route_for(source,target,places)
    return state if valid_state(state,places) and state.get("active") else None

def busy(source,target,places):
    state=current(source,target,places)
    return bool(state and state.get("active"))

def available_capacity(source,target,places,stock):
    state=current(source,target,places)
    if state:
        return 0
    return max(0,stock.get("Mounts",0))*3

def idle_land_capacity(source):
    return 0  # No reusable land carriers.

def set_state(state,commit=True):
    if not commit: return
    db.transport_routes.update_one({"_id":state["_id"]},state,upsert=True)
    cache=_cache.get()
    if cache is not None and "routes" in cache: cache["routes"][state["_id"]]=dict(state)

def delete_state(state,commit=True):
    if not commit: return
    db.transport_routes.delete_one({"_id":state["_id"]})
    cache=_cache.get()
    if cache is not None and "routes" in cache: cache["routes"].pop(state["_id"],None)

def cycle(path,places,sea=False):
    if not path: return 1
    return max(1,2*(len(path)-1) if sea else travel.points(path,places)+travel.points(list(reversed(path)),places))

def interval(deal):
    return max(1,deal.get('interval',1))

def installments(duration,interval):
    return max(1,ceil(duration/max(1,interval)))

def route_mode(source,target,places,land,amount,busy_ships=None,by_sea=False,coast=None,*,paired=False):
    """Select the quicker available route; an existing land carrier stays land."""
    state=None if paired else current(source,target,places)
    if state and state.get('active'):
        raise ValueError("Carrier is still on its round trip.")
    if state and not state.get('by_sea') and not by_sea:
        if not land: raise ValueError("Land route closed.")
        return land,False,{},state['capacity'],0
    if state and state.get('by_sea'): by_sea=True
    sea_possible=(naval.ready(places[source]) and naval.ready(places[target])
                  and naval.merchants(places[source])>0)
    if sea_possible:
        coast=coast or naval.coastline()
        passage=naval.passage(coast,source,target)
        assigned=busy_ships if busy_ships is not None else naval.reservations()
        holds=sum(naval.holds(places[source],assigned,source))
        if passage and holds and (by_sea or not land or cycle(passage,places,True)<cycle(land,places)):
            wanted=min(holds,max(1,amount))
            if state and state.get('by_sea'):
                wanted=min(wanted,state['capacity'])
            chosen=naval.load_ships(places[source],assigned,wanted,source)
            cap=sum(naval.SHIPS[k]['cargo']*n for k,n in chosen.items())
            return passage,True,chosen,cap,0
    if by_sea: raise ValueError("No free merchant holds or sea passage.")
    if not land: raise ValueError("No land route.")
    return land,False,{},None,None

def prepare(source,target,places,land,goods,stock,*,by_sea=False,busy_ships=None,coast=None,returns=None,strict=False,force_land=False,paired=False):
    """Pure plan: choose capacity at creation, withdraw cargo from opening stocks only."""
    # Ignore invalid carriers after ownership changes.
    existing=None if paired else current(source,target,places)
    if existing and existing.get('active'): raise ValueError("Carrier is still away.")
    # Size to physically available outbound cargo, not a speculative order.
    remaining=Counter(stock)
    requested=0
    for item in goods:
        good=item['resource']
        n=min(max(0,int(item['amount'])),max(0,int(remaining[good])))
        remaining[good]-=n
        requested+=n
    if strict and requested!=sum(int(x['amount']) for x in goods):
        raise ValueError("Insufficient stock.")
    returning=sum(max(0,int(x['amount'])) for x in (returns or []))
    desired=max(requested,returning)
    if desired<=0: raise ValueError("No cargo.")
    if force_land and not (existing and existing.get('by_sea')):
        if not land: raise ValueError("No land route.")
        path,is_sea,ships,capacity,creation=land,False,{},existing['capacity'] if existing else None,0 if existing else None
    else:
        path,is_sea,ships,capacity,creation=route_mode(source,target,places,land,desired,busy_ships,by_sea,coast,paired=paired)
    if not is_sea and capacity is None:
        # All cargo, including traded Mounts, occupies hold space. Initial
        # mount spending is also paid from storage before cargo is loaded.
        available=max(0,int(stock.get('Mounts',0)))
        mount_cargo=sum(int(g['amount']) for g in goods if g['resource']=='Mounts')
        creation=min(max(0,available-mount_cargo) if strict else available,ceil(desired/3))
        if creation<=0: raise ValueError("Not enough mounts to create carrier.")
        capacity=3*creation
    if capacity<=0: raise ValueError("No transport capacity.")
    local=Counter(stock)
    local['Mounts']-=creation or 0
    cargo=[]
    left=capacity
    for item in goods:
        good=item['resource']
        qty=min(left,max(0,int(item['amount'])),max(0,int(local[good])))
        if strict and qty!=item['amount']: raise ValueError("Insufficient cargo space or available stock.")
        if qty:
            cargo.append(dict(item,amount=qty))
            local[good]-=qty; left-=qty
    if not cargo: raise ValueError("No cargo could be loaded.")
    if strict and returning>capacity: raise ValueError("Insufficient return cargo space.")
    state=dict(_id=key(source,target,places[source]),home=source,target=target,
               owner=places[source]['house'],partner=places[target]['house'],
               capacity=capacity,by_sea=is_sea,active=True,
               invested=0)
    if paired:
        state['paired']=True
        state['_id']=pair_id(source,target,is_sea)
    plan=dict(state=state,path=list(path),cargo=cargo,returns=list(returns or []),creation=creation or 0,
              ships=ships,stock=dict(local),interval=cycle(path,places,is_sea))
    return plan

def lines(plan,turn,returning=False,*,cargo=None,path=None):
    state=plan['state']; home,target=state['home'],state['target']
    origin,dest=(target,home) if returning else (home,target)
    sender,receiver=(state['partner'],state['owner']) if returning else (state['owner'],state['partner'])
    goods=plan['cargo'] if cargo is None else cargo
    # Visible dummy advances the empty carrier but is never a delivered shipment.
    if not goods: goods=[{'resource':'Food','amount':0,'empty':True}]
    for i,item in enumerate(goods):
        row=dict(item,origin=origin,destination=dest,sender=sender,receiver=receiver,
                 path=list(path or plan['path']),step=0,elapsed=0,automatic=True,departed=turn,
                 carrier=state['_id'],carrier_home=home,carrier_owner=state['owner'],
                 carrier_capacity=state['capacity'],returning=returning,carrier_secondary=bool(i),
                 mounts=0 if returning or i else plan['creation'])
        if plan['ships']:
            row.update(ships=sum(plan['ships'].values()),ship_types=dict(plan['ships']))
        if not returning and not i:
            row['pickup']=plan['returns']
        yield row

def commit_plan(plan,turn,commit=True):
    set_state(plan['state'],commit)
    rows=list(lines(plan,turn))
    if commit:
        for row in rows: db.caravans.insert_one(row)
    return rows

def launch(source,target,places,land,goods,spare,turn,*,returns=None,by_sea=False,strict=False,force_land=False,commit=True):
    stock=places[source]['stockpiles']
    available={g:min(max(0,n),max(0,stock.get(g,0))) for g,n in spare[source].items()}
    plan=prepare(source,target,places,land,goods,available,returns=returns,by_sea=by_sea,strict=strict,force_land=force_land)
    for item in plan['cargo']:
        g,n=item['resource'],item['amount']
        spare[source][g]-=n; stock[g]-=n
    n=plan['creation']
    spare[source]['Mounts']-=n; stock['Mounts']-=n
    if commit:
        db.province_details.update_one({"id":source},{"stockpiles":stock})
    rows=commit_plan(plan,turn,commit)
    return plan,rows

def cargo_groups(trips):
    groups=defaultdict(list)
    for t in trips:
        if t.get('carrier') and not t.get('merchant_fleet'): groups[t['carrier']].append(t)
    return groups

def movement(trips,places,graph,sea,logistics,wars,assigned,coast,commit,add,events,arrivals,*,tails=None):
    """Move each physical carrier once, then load its return at actual arrival."""
    from game import customs,waters
    from game.caravans import blockaded
    from game.commerce import delivery
    from game.strategy import remember
    from game.loyalty import adjust,severe
    turn=db.campaign.find_one()["turn"]+WEEK
    groups=cargo_groups(trips)
    routes=states()
    patches={}; reverse_market=None; free=[]
    if tails is None: tails={}
    for carrier,rows in groups.items():
        lead=next((r for r in rows if not r.get('carrier_secondary')),rows[0])
        state=routes.get(carrier)
        if not state: continue
        origin,dest=lead['origin'],lead['destination']
        home=state['home']; owner=state['owner']
        if not valid_state(state,places):
            # Ownership changes invalidate this route; no teleporting or releasing ships elsewhere.
            if commit:
                for row in rows: db.caravans.delete_one({'_id':row['_id']})
                delete_state(state,True)
            naval.assign(assigned,lead,-1)
            continue
        returning=lead.get('returning',False)
        if not returning and (state['partner'] in wars.get(owner,()) or any(
                not customs.direct(dict(places[origin],house=owner),places[dest],r['resource'],wars[None])
                for r in rows if r['amount'])):
            continue
        step=lead['step']; path=list(lead['path']); elapsed=lead.get('elapsed',0)
        if not lead.get('ships'):
            pos=path[step]
            tail_key=(pos,dest,owner,lead.get('receiver'),False)
            if tail_key not in tails:
                tails[tail_key]=customs.path(places,graph,sea,pos,dest,owner,wars,wars[None],
                       risk_for=lambda x,y:8*logistics.known_risk(x,y,owner,lead.get('receiver')))
            tail=tails[tail_key]
            if not tail: continue
            if tail[1:2]!=path[step+1:step+2]: elapsed=0
            path=path[:step]+list(tail)
            if any(places.get(pid,{}).get('siege') for pid in path[step:step+2]): continue
            if step+1<len(path):
                # The next leg was already compared with the saved one above.
                cost=graph.costs.get(tail[1]) if hasattr(graph,"costs") else None
                if cost is None:
                    cost=travel.cost(places[tail[1]])
                elapsed=0 if elapsed+1>=cost else elapsed+1
                if elapsed:
                    if commit:
                        patches.update({r['_id']:{'path':path,'elapsed':elapsed} for r in rows})
                    continue
                contents=Counter()
                for r in rows: contents[r['resource']]+=r['amount']
                before=contents.copy()
                if sum(contents.values())>0:
                    logistics.intercept_goods(*path[step:step+2],owner,contents,commit,lead.get('receiver'),lead)
                # Each manifest resource has one aggregate line.
                for r in rows:
                    r['amount']=max(0,contents[r['resource']])
                if sum(before.values())>0 and not sum(contents.values()):
                    if commit:
                        for r in rows: db.caravans.delete_one({'_id':r['_id']})
                        # Complete interception destroys the land carrier and its investment.
                        db.transport_routes.delete_one({'_id':carrier})
                        cache=_cache.get()
                        if cache is not None and 'routes' in cache: cache['routes'].pop(carrier,None)
                    continue
        else:
            if any(places.get(pid,{}).get('siege') for pid in path[step:step+2]): continue
            probe=dict(lead,origin=home,sender=owner)
            if blockaded(probe,places,coast,logistics):
                escort=sum(f['count'] for f in coast.state['fleets'] if f['position']==home)
                blocks=waters.known_guards(coast,owner,escort,path[step:step+2])
                pos=path[step]; start=coast.get(origin) if pos==origin else pos
                route=waters.paths(coast.nodes,start,blocks).get(coast.get(dest)) if start in coast.nodes and start not in blocks else None
                if not route: continue
                path=path[:step]+([origin] if pos==origin else [])+route+[dest]
        step+=1
        if step<len(path)-1:
            if commit:
                patches.update({r['_id']:{'path':path,'step':step,'elapsed':0,'amount':r['amount']} for r in rows})
            continue
        # Complete manifest before moving the carrier again.
        for r in rows:
            n=r['amount']; good=r['resource']
            if n<=0: continue
            if commit and 'deal_gold' in r: delivery(r,turn)
            if commit and r.get('support'): customs.delivered(r,turn)
            if commit and r.get('peace'):
                peace=r['peace']; token=peace['key']
                old=db.peace_deliveries.find_one({'_id':token}) or {}
                delivered=old.get('amount',0)+n
                db.peace_deliveries.update_one({'_id':token},{'amount':delivered},upsert=True)
                remember(r['receiver'],r['sender'],'Delivered peace reparations',15*min(1,delivered/peace['total']),turn,104)
            if commit and r.get('aid'):
                recipient=db.houses.find_one({'name':r['receiver']})
                if recipient:
                    remember(r['receiver'],r['sender'],'Delivered emergency food' if good=='Food' else 'Delivered emergency supplies',20,turn,156)
                    sender=db.houses.find_one({'name':r['sender']})
                    if sender and recipient.get('overlord_id')==sender['id']:
                        adjust(recipient,10 if severe([places[dest]]) else 4,'Famine relief',turn,regional=True,cooldown=8)
            if arrivals is not None: arrivals.append(r)
            add(dest,good,'Import from '+places[origin]['name'],n)
            if commit and r.get('maritime_hub') and r.get('ultimate'):
                from game.maritime_ai import record_arrival
                record_arrival(r,places,turn)
        if returning:
            if commit:
                for r in rows: db.caravans.delete_one({'_id':r['_id']})
                delete_state(state,True)
            naval.assign(assigned,lead,-1)
            free.append(carrier)
            continue
        # Use the planned return transaction only upon arrival. Protect the
        # current destination reserves; no borrowing against future output.
        request=list(lead.get('pickup') or [])
        if owner==state['partner'] and not state.get('paired'):
            # Same-house carrier can carry any current reverse market orders.
            if reverse_market is None:
                from game.trade import current_market
                reverse_market=defaultdict(list)
                # Market rebuilds forecast freight. Refreshing the market inside
                # that forecast recurses when the player has gained/lost a town.
                if commit:
                    market = current_market()
                else:
                    from game.trade import player_land
                    market = db.trade_routes.find_one({"name":"current"}) or {}
                    if not market.get("domestic") or market.get("excluded") != sorted(player_land(places.values())):
                        market = {}
                for r in market.get('routes',[]):
                    reverse_market[r['from'],r['to']].append(dict(resource=r['resource'],amount=r['amount']))
            request.extend(r for r in reverse_market[dest,home] if r['resource'] not in {x['resource'] for x in request})
        seen=Counter(); items={}
        for r in request:
            g=r['resource']; seen[g]+=r['amount']; items[g]=dict(r)
        plans=logistics.councils if hasattr(logistics,'councils') else {}
        # strategy assessments are read once per call, not per item.
        report=town_report(places[dest])
        store=places[dest]['stockpiles']; left=state['capacity']; back=[]
        for g,n in seen.items():
            if left<=0: break
            if not customs.direct(places[dest],places[home],g,wars[None]): continue
            protected=0 if state.get('paired') else report.get('targets',{}).get(g,0)
            qty=min(n,left,max(0,int(store.get(g,0)-protected)))
            item=items[g]
            if item.get('maritime_unit_price'):
                from game.maritime_ai import return_payment
                qty=return_payment(item,qty,owner,state['partner'],turn,commit)
            if qty:
                row=dict(item,amount=qty)
                if item.get('maritime_unit_price'):
                    row['deal_gold']=qty*item['maritime_unit_price']
                back.append(row)
                store[g]-=qty
                add(dest,g,'Return cargo to '+places[home]['name'],-qty)
                left-=qty
        reverse=list(reversed(path))
        # Reuse the same hulls or mount investment; a homebound ship remains busy.
        plan=dict(state=state,path=reverse,cargo=back,returns=[],creation=0,
                  ships=lead.get('ship_types') or ({"trade":lead['ships']} if lead.get('ships') else {}))
        if commit:
            for r in rows: db.caravans.delete_one({'_id':r['_id']})
            for r in lines(plan,turn,True): db.caravans.insert_one(r)
    if commit and patches: db.caravans.update_batch(patches, take_ownership=True)
    return groups,free

def town_report(town):
    cache=_cache.get()
    # Assessments may be updated at council, so the lookup is by snapshot identity.
    rows=db.strategies.snapshot()
    if cache is None:
        return next((p['assessment']['towns'][town['id']] for p in rows
                     if town['id'] in p.get('assessment',{}).get('towns',{})),{})
    if cache.get('report_snapshot') is not rows:
        cache['report_snapshot']=rows
        cache['reports']={pid:r for p in rows for pid,r in p.get('assessment',{}).get('towns',{}).items()}
    return cache['reports'].get(town['id'],{})

def pair_id(a,b,sea):
    return '|'.join(('sea' if sea else 'land', *sorted((a,b))))

def market_departures(market,routes,places,graph,sea,wars,assigned,coast,logistics,commit,add,departures,events,returned=()):
    from game import customs
    from game.player import PLAYER_ID
    controlled={h['name'] for h in db.houses.find({'owner_id':PLAYER_ID})}
    groups=defaultdict(list)
    for automatic,orders in ((False,routes),(True,(market or {}).get('routes',[]))):
        for r in orders:
            if r.get('fleet_id') or r.get('fleet_waiting') or r.get('per_voyage'): continue
            source,target=r['from'],r['to']
            if source not in places or target not in places: continue
            town,dest=places[source],places[target]
            if automatic and (town['house'] in controlled or dest['house']!=town['house']): continue
            if not automatic and town['house'] not in controlled: continue
            if dest['house'] in wars.get(town['house'],()) or not customs.direct(town,dest,r['resource'],wars[None]): continue
            groups[source,target,automatic,bool(r.get('by_sea'))].append(r)
    turn=db.campaign.find_one()['turn']+WEEK
    # Include carriers launched by older saves under directional IDs.
    returned=set(returned)
    away={pair_id(s['home'],s['target'],s.get('by_sea')) for s in states().values()
          if s['_id'] not in returned and s.get('active') and s['owner'] in controlled and valid_state(s,places)}
    taken=set()
    for (src,dst,automatic,sea_order),orders in groups.items():
        pair=pair_id(src,dst,sea_order)
        if automatic and (src,dst) in taken: continue
        if not automatic and pair in away: continue
        # Cargo already travels on the reverse leg when the opposite domestic
        # route has a carrier. Avoid creating another for that purpose.
        if automatic and busy(dst,src,places): continue
        amounts=Counter()
        for r in orders: amounts[r['resource']]+=r['amount']
        goods=[dict(resource=g,amount=n) for g,n in amounts.items()]
        reverse=Counter()
        if automatic:
            for r in groups.get((dst,src,True,False),[])+groups.get((dst,src,True,True),[]):
                reverse[r['resource']]+=r['amount']
            pickup=[dict(resource=g,amount=min(n,max(0,int(places[dst]['stockpiles'].get(g,0)-town_report(places[dst]).get('targets',{}).get(g,0))))) for g,n in reverse.items()]
        else:
            # Freeze both manifests at departure. Goods are withdrawn at pickup.
            for r in groups.get((dst,src,False,sea_order),[]):
                reverse[r['resource']]+=r['amount']
            pickup=[dict(resource=g,amount=n) for g,n in reverse.items()]
        land=customs.path(places,graph,sea,src,dst,places[src]['house'],wars,wars[None])
        try:
            plan=prepare(src,dst,places,land,goods,places[src]['stockpiles'],by_sea=sea_order,
                         busy_ships=assigned,coast=coast,returns=pickup,force_land=not automatic and not sea_order,paired=not automatic)
        except ValueError:
            continue
        if not automatic: away.add(pair)
        taken.add((src,dst))
        places[src]['stockpiles']=plan['stock']
        rows=commit_plan(plan,turn,commit)
        for r in rows:
            add(src,r['resource'],'Export to '+places[dst]['name'],-r['amount'])
            if r['mounts']: add(src,'Mounts','Caravan creation to '+places[dst]['name'],-r['mounts'])
            if departures is not None: departures.append(r)
            if logistics is not None: logistics.freight_to[dst].append(dict(r,weeks_left=travel.eta(r,places)))
            naval.assign(assigned,r)

def internal(source,target,good,amount,path,places,spare,**meta):
    if amount<=0: return 0
    if busy(target,source,places): return 0
    try:
        plan,rows=launch(source,target,places,path,[dict(resource=good,amount=amount,**meta)],
                         spare,db.campaign.find_one()['turn']+WEEK)
        return sum(r['amount'] for r in rows)
    except ValueError:
        return 0
