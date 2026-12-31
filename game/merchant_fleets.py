"""Persistent merchant fleets and atomic, per-voyage orders.

Fleet ships are owned by the home port and never duplicated in its inventory.
The voyage is canonical; caravan rows are read-only map/freight projections of
real cargo. Each order is an indivisible exchange, paid only when completed.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from math import ceil
from game import naval, waters, customs, roundtrip
from game.calendar import WEEK
from game.rules import load_schema_defaults, load_trade_prices
from game.storage import db
from game.player import PLAYER_ID

MAX_STOPS = 8  # bounded routing search; more assignments roll into later voyages
AI_TERM = 26

def capacity(fleet):
    return sum(naval.SHIPS[k]['cargo']*n for k,n in fleet.get('ships',{}).items() if k in naval.MERCHANTS)

def fleets():
    return db.merchant_fleets.snapshot()

def reserved(places=None):
    rows=fleets()
    if not rows: return Counter()
    if places is None:
        places={p['id']:p for p in db.province_details.snapshot()}
    counts=Counter()
    for f in rows:
        if places.get(f['home'],{}).get('house')!=f['owner']: continue
        for k,n in f['ships'].items():
            counts[f['home'],k]+=n
            counts[f['home']]+=n
    return counts

def pickup_holds(rows=None,places=None):
    """Unvisited pickup orders are reservations, not removed stock.

    The canonical voyage owns them. Completion, skipped stops, loss of home,
    or return remove them automatically. No expiry can strand a reservation.
    """
    totals=Counter(); per_route=Counter()
    for f in (fleets() if rows is None else rows):
        v=f.get('voyage')
        if not v or places is not None and places.get(f['home'],{}).get('house')!=f['owner']:continue
        for r in v['orders'][v['index']:]:
            if places is not None and places.get(r['target'],{}).get('house')!=r['partner']:continue
            for g,n in r['back'].items():
                totals[r['target'],g]+=n; per_route[r['target'],g,r['id']]+=n
    return totals,per_route

def secure(p):
    return bool(p and naval.ready(p) and not p.get('siege') and not p.get('occupation'))

def goods(raw):
    result={}
    for g,n in (raw or {}).items():
        if g not in load_schema_defaults()['resources']: raise ValueError('Choose a valid resource.')
        try: n=int(n)
        except (TypeError,ValueError): raise ValueError('Enter whole resource amounts.')
        if n<0: raise ValueError('Amounts cannot be negative.')
        if n: result[g]=n
    return result

def safe_path(coast,places,owner,home,origin,dest,cache=None):
    """Path from a port or current sea province, always using the fleet owner's rights."""
    if origin==dest: return [origin]
    if dest not in coast: return []
    start=waters.access(coast.state,origin)
    key=(owner,home,start)
    if cache is None: cache={}
    if key not in cache:
        escort=sum(f['count'] for f in coast.state.get('fleets',[]) if f['owner']==owner and f['position']==home)
        blocks=waters.known_guards(coast,owner,escort)
        cache[key]=waters.paths(coast.nodes,start,blocks)
    path=waters.to_port(coast.state,cache[key],dest)
    if path is None: return []
    return ([origin] if origin in coast else [])+path+[dest]

def valid_route(r,f,places,wars,turn,agreements=None,*,in_voyage=False):
    src,dst=r.get('base',f['home']),r['target']; a=f['owner']; b=r['partner']
    if not secure(places.get(src)) or not secure(places.get(dst)) or places[src]['house']!=a or places[dst]['house']!=b:
        return False
    if b in wars.get(a,()): return False
    if not in_voyage and r.get('expires') is not None and turn>=r['expires']: return False
    if r.get('agreement') and not in_voyage:
        d=(agreements or {}).get(r['agreement']) if agreements is not None else db.trade_agreements.find_one({'_id':r['agreement']})
        if not d or d.get('fleet_id')!=f['_id']: return False
        # The route snapshot must still represent the signed terms exactly.
        try: current=agreement_route(d,f)
        except ValueError: return False
        if any(current[k]!=r[k] for k in ('target','partner','out','back','pay_home','pay_partner')): return False
    elif r.get('ai'):
        # Both AI houses agreed in the council. Revalidate politics and expiration.
        if not r.get('signed'): return False
    elif a!=b and not r.get('agreement'):
        # A player may send gifts but cannot collect another house's supplies
        # or demand its gold without a signed foreign agreement.
        if r['back'] or r.get('pay_home') or r.get('pay_partner'): return False
    return all(customs.direct(places[src],places[dst],g,wars.get(None,())) for g in r['out']) and all(
        customs.direct(places[dst],places[src],g,wars.get(None,())) for g in r['back'])

def agreement_route(d,f):
    from game import trade_terms as terms
    home=f['home']; origin=d['origin']; dest=d['destination']
    if home not in (origin,dest): raise ValueError('The agreement must connect to this home port.')
    seller=home==origin
    if (d['sender'] if seller else d['receiver'])!=f['owner']: raise ValueError('The agreement no longer belongs to this house.')
    barter={g:int(n) for g,n in terms.payments(d).items() if g!='Gold' and n>0}
    shipment={d['resource']:int(d['amount'])}
    gold=int(terms.payments(d).get('Gold',0))
    return dict(id='agreement:'+d['_id'],agreement=d['_id'],target=dest if seller else origin,
        partner=d['receiver'] if seller else d['sender'],out=shipment if seller else barter,
        back=barter if seller else shipment,pay_home=0 if seller else gold,pay_partner=gold if seller else 0,
        expires=terms.expiry(d),last=d.get('last_voyage',-1),paused=False)

def free_ships(place,exclude=None):
    # Explicit reservations + ordinary voyages (fleet projections excluded).
    counts=naval.busy(db.caravans.snapshot())
    old=exclude or {}
    return {k:max(0,place.get('fleet',{}).get(k,0)-counts[place['id'],k]+old.get(k,0)) for k in naval.MERCHANTS}

def create(place,owner,name,composition,*,ai=False):
    if not secure(place) or place['house']!=owner: raise ValueError('A secure completed home port is required.')
    composition={k:int(n) for k,n in composition.items() if n}
    available=free_ships(place)
    if not composition or any(k not in available or n<1 or n>available[k] for k,n in composition.items()):
        raise ValueError('Choose available, unassigned merchant ships.')
    f=dict(home=place['id'],owner=owner,name=(name or 'Merchant Fleet')[:64],ships=composition,
           routes=[],voyage=None,paused=False,ai=ai,completed=0,status='Docked')
    f['_id']=db.merchant_fleets.insert_one(f)
    return f

def save(f):
    db.merchant_fleets.update_one({'_id':f['_id']},f)

def order(home,owner,form):
    place=db.province_details.find_one({'id':home,'house':owner})
    if not secure(place): raise ValueError('A secure completed port is required.')
    op=form.get('operation')
    if op=='create':
        create(place,owner,form.get('name','Merchant Fleet'),{k:int(form.get(k,0) or 0) for k in naval.MERCHANTS})
        return 'Merchant fleet formed.'
    f=db.merchant_fleets.find_one({'_id':form.get('fleet_id'),'home':home,'owner':owner})
    if not f or f.get('ai'): raise ValueError('Choose your own merchant fleet.')
    if op=='pause':
        f['paused']=not f.get('paused'); save(f)
        return 'Fleet will finish its voyage and pause.' if f['paused'] else 'Fleet resumed.'
    if f.get('voyage'): raise ValueError('Wait until the fleet returns to its home port.')
    if f.get('station',home)!=home and op in ('composition','disband'):
        raise ValueError('Pause the fleet and wait for it to return home.')
    if op=='composition':
        composition={k:int(form.get(k,0) or 0) for k in naval.MERCHANTS if int(form.get(k,0) or 0)}
        available=free_ships(place,f['ships'])
        if not composition or any(n<1 or n>available[k] for k,n in composition.items()): raise ValueError('Choose available hulls.')
        if any(max(sum(r['out'].values()),sum(r['back'].values()))>capacity({'ships':composition}) for r in f['routes']):
            raise ValueError('One of the assigned complete shipments would no longer fit.')
        if any(max(sum(r['out'].values()),sum(r['back'].values()))>capacity({'ships':composition})
               for r in db.player_trade_routes.find({'fleet_id':f['_id'],'paired':True})):
            raise ValueError('The assigned sea route would no longer fit.')
        f['ships']=composition; f['name']=(form.get('name') or f['name'])[:64]
    elif op=='disband':
        for r in f['routes']:
            if r.get('agreement'):
                # Do not silently turn a per-voyage contract into a weekly dispatch.
                db.trade_agreements.update_one({'_id':r['agreement'],'fleet_id':f['_id']},{'fleet_id':None,'fleet_waiting':True})
            if r.get('player_route'):
                db.player_trade_routes.update_one({'_id':r['player_route']},{'fleet_id':None,'fleet_waiting':True})
        for route in db.player_trade_routes.find({'fleet_id':f['_id'],'paired':True}):
            db.player_trade_routes.update_one({'_id':route['_id']},{'fleet_id':None,'fleet_waiting':True})
        db.merchant_fleets.delete_one({'_id':f['_id']})
        return 'Fleet disbanded. Its agreements remain unassigned until attached to another fleet.'
    elif op=='remove':
        r=next((r for r in f['routes'] if r['id']==form.get('route_id')),None)
        if not r: raise ValueError('Route not found.')
        if r.get('agreement'):
            db.trade_agreements.update_one({'_id':r['agreement'],'fleet_id':f['_id']},{'fleet_id':None,'fleet_waiting':True})
        if r.get('player_route'):
            db.player_trade_routes.update_one({'_id':r['player_route']},{'fleet_id':None,'fleet_waiting':True})
        f['routes']=[x for x in f['routes'] if x['id']!=r['id']]
    elif op=='route_pause':
        r=next((r for r in f['routes'] if r['id']==form.get('route_id')),None)
        if not r: raise ValueError('Route not found.')
        r['paused']=not r.get('paused')
    elif op=='agreement':
        d=db.trade_agreements.find_one({'_id':form.get('agreement_id')})
        if not d or d.get('fleet_id') or d.get('aid') or not d.get('weekly'): raise ValueError('Choose an unassigned signed recurring agreement.')
        r=agreement_route(d,f)
        validate_assignment(f,r,place,verify_agreement=False)
        db.trade_agreements.update_one({'_id':d['_id']},{'fleet_id':f['_id'],'fleet_waiting':False,'per_voyage':True})
        f['routes'].append(r)
    elif op=='existing_route':
        d=db.player_trade_routes.find_one({'_id':form.get('player_route_id'),'from':home,'owner_id':PLAYER_ID})
        if not d or d.get('paired') or d.get('fleet_id') or not d.get('by_sea'): raise ValueError('Choose an unassigned sea trade route.')
        target=db.province_details.find_one({'id':d['to']})
        if not target: raise ValueError('Destination not found.')
        r=dict(id='route:'+d['_id'],player_route=d['_id'],target=d['to'],partner=target['house'],
            out={d['resource']:int(d['amount'])},back=goods(d.get('back')),pay_home=0,pay_partner=0,last=-1,paused=False)
        validate_assignment(f,r,place)
        db.player_trade_routes.update_one({'_id':d['_id']},{'fleet_id':f['_id'],'fleet_waiting':False,'per_voyage':True})
        f['routes'].append(r)
    elif op=='transfer':
        dest=db.province_details.find_one({'id':form.get('target')})
        if not dest or dest['house']!=owner: raise ValueError('Direct two-way orders are limited to your own ports. Use signed agreements for foreign cargo.')
        import secrets
        out=goods({form.get('out_good'):form.get('out_amount',0)} if form.get('out_good') else {})
        back=goods({form.get('back_good'):form.get('back_amount',0)} if form.get('back_good') else {})
        r=dict(id=secrets.token_hex(12),target=dest['id'],partner=owner,out=out,back=back,
               pay_home=0,pay_partner=0,last=-1,paused=False)
        validate_assignment(f,r,place); f['routes'].append(r)
    else: raise ValueError('Unknown fleet order.')
    save(f)
    return 'Fleet orders updated. All amounts are per voyage.'

def validate_assignment(f,r,place,verify_agreement=True):
    from game.deals import embargoes
    dest=db.province_details.find_one({'id':r['target']})
    if not dest or dest['id']==place['id'] or dest['house']!=r['partner'] or not secure(dest): raise ValueError('Choose another completed port.')
    if r['back'] and not r.get('agreement') and dest['house']!=f['owner']:
        raise ValueError('Foreign pickups require a signed trade agreement.')
    if not (r['out'] or r['back']): raise ValueError('Enter cargo to deliver or collect.')
    if max(sum(r['out'].values()),sum(r['back'].values()))>capacity(f): raise ValueError('The entire shipment must fit the fleet.')
    coast=naval.coastline(); places={place['id']:place,dest['id']:dest}
    if not safe_path(coast,places,f['owner'],f['home'],f['home'],r['target']): raise ValueError('No safe sea passage.')
    rules=embargoes()
    if dest['house'] in rules.get(f['owner'],()) or any(not customs.direct(place,dest,g,rules[None]) for g in r['out']) or any(
        not customs.direct(dest,place,g,rules[None]) for g in r['back']): raise ValueError('Commercial restrictions prohibit this trade.')

def reserve_floor(pid,p,owner,ai,house_plans):
    if not ai: return {}
    report=(house_plans.get(owner) or {}).get('assessment',{}).get('towns',{}).get(pid,{})
    return report.get('targets',{})

def route_fits(routes,cap):
    """Every leg's load is the remaining outbound plus collected inbound cargo."""
    load=sum(sum(r['out'].values()) for r in routes)
    if load>cap: return False
    for r in routes:
        load+=sum(r['back'].values())-sum(r['out'].values())
        if load>cap or load<0: return False
    return True

def route_cost(routes,home,path):
    ports=[home]+[r['target'] for r in routes]+[home]
    cost=0
    for a,b in zip(ports,ports[1:]):
        if a==b: continue
        leg=path(a,b)
        if not leg: return None
        cost+=len(leg)-1
    return cost

def choose_routes(f,available,stock,balances,path,turn):
    """Greedy cheapest feasible insertion, oldest unserved complete routes first."""
    if f.get('ai'):
        from game.merchant_planner import optimize
        return optimize(available,capacity(f),f['home'],f['owner'],stock,balances,path)
    selected=[]; cap=capacity(f)
    out=Counter(); pickups=defaultdict(Counter); paid=Counter()
    candidates=sorted(available,key=lambda r:(-r.get('urgency',0),r.get('last',-1),
              -sum(r['out'].values())-sum(r['back'].values()),r['id']))
    for route in candidates:
        if not route['out'] and not route['back']: continue
        if route['target'] not in {r['target'] for r in selected} and len({r['target'] for r in selected})>=MAX_STOPS: continue
        if any(out[g]+n>stock(f['home'],g) for g,n in route['out'].items()): continue
        if any(pickups[route['target']][g]+n>stock(route['target'],g) for g,n in route['back'].items()): continue
        if paid[f['owner']]+route.get('pay_home',0)>balances(f['owner']) or paid[route['partner']]+route.get('pay_partner',0)>balances(route['partner']): continue
        options=[]
        for i in range(len(selected)+1):
            trial=selected[:i]+[route]+selected[i:]
            if not route_fits(trial,cap): continue
            cost=route_cost(trial,f['home'],path)
            if cost is not None: options.append((cost,i,trial))
        if not options: continue
        _,_,selected=min(options,key=lambda x:(x[0],x[1]))
        out.update(route['out']); pickups[route['target']].update(route['back'])
        paid[f['owner']]+=route.get('pay_home',0); paid[route['partner']]+=route.get('pay_partner',0)
    return selected

def audit_load(v,cap):
    return sum(x['amount'] for x in v['cargo'])<=cap and all(x['amount']>0 for x in v['cargo'])

def load_items(r,direction,origin,dest,sender,receiver,turn):
    return [dict(id=r['id']+'|'+direction+'|'+g,route=r['id'],direction=direction,resource=g,amount=n,
        origin=origin,destination=dest,sender=sender,receiver=receiver,departed=turn)
        for g,n in r[direction].items()]

def project(f,coast,places,cache,commit):
    if not commit: return
    v=f.get('voyage')
    if "projections" not in cache:
        index={}
        for x in db.caravans.snapshot():
            if x.get("merchant_fleet"):
                index.setdefault(x["merchant_fleet"],{})[x["_id"]]=x
        cache["projections"]=index
    old=cache["projections"].get(f["_id"],{})
    rows={}
    if v:
        cargo=v['cargo'] or [dict(id='empty',resource='Food',amount=0,origin=f['home'],destination=v['target'],
                   sender=f['owner'],receiver=places.get(v['target'],{}).get('house',f['owner']),departed=v['departed'])]
        # Every row has the same real position. Future delivery destinations have
        # a concatenated planned path for the normal ETA and inbound projections.
        for i,item in enumerate(cargo):
            end=item['destination']; path=list(v['path']); current=v['target']
            if end!=current:
                for r in v['orders'][v['index']+1:]:
                    p=r['target']
                    if p!=current:
                        leg=safe_path(coast,places,f['owner'],f['home'],current,p,cache)
                        if not leg: break
                        path.extend(leg[1:]); current=p
                    if current==end: break
                if current!=end:
                    leg=safe_path(coast,places,f['owner'],f['home'],current,end,cache)
                    if leg: path.extend(leg[1:])
            key='merchant:'+f['_id']+'|'+item['id']
            row=dict(item,_id=key,path=path,step=v['step'],elapsed=0,automatic=True,ships=sum(f['ships'].values()),ship_types=f['ships'],
                carrier='merchant:'+f['_id'],carrier_home=f['home'],carrier_owner=f['owner'],carrier_capacity=capacity(f),
                carrier_secondary=bool(i),merchant_fleet=f['_id'],merchant_projection=True,mounts=0,
                returning=v['index']>=len(v['orders']),empty=not item['amount'])
            rows[key]=row
    for key in old.keys()-rows.keys(): db.caravans.delete_one({'_id':key})
    for key,row in rows.items(): db.caravans.update_one({'_id':key},row,upsert=True)
    cache["projections"][f["_id"]]=rows

def tick(places,wars,coast,commit,add,departures=None,arrivals=None,events=None):
    """One weekly movement/departure pass. Preview mutates only private copies."""
    from game.commerce import delivery
    from game.treasury import post_gold
    from game.strategy import remember
    from game.deals import valid
    from game import trade_terms as terms
    if not fleets(): return
    turn=db.campaign.find_one()['turn']+WEEK
    coast=coast or naval.coastline()
    houses={h['name']:dict(h) for h in db.houses.snapshot()}
    plans_by_id={p['_id']:p for p in db.strategies.snapshot()}
    house_plans={n:plans_by_id.get(h['id'],{}) for n,h in houses.items()}
    agreements={d['_id']:d for d in db.trade_agreements.snapshot()}
    cache={}
    opening=fleets(); holds,own_holds=pickup_holds(opening,places)
    from game.sea_routes import manifest
    schedules=defaultdict(list)
    sailing={key for fleet in opening for order in (fleet.get('voyage') or {}).get('orders',[])
             for key in (order.get('pair'),order.get('player_route')) if key}
    for route in db.player_trade_routes.snapshot():
        if route.get('paired') and route.get('fleet_id'):
            schedules[route['fleet_id']].append(route)
    def release(r):
        for g,n in r['back'].items():
            key=(r['target'],g,r['id']); amount=min(n,own_holds[key]);own_holds[key]-=amount;holds[r['target'],g]-=amount
    def transfer(pid,g,n,label):
        places[pid]['stockpiles'][g]=places[pid]['stockpiles'].get(g,0)+n
        add(pid,g,label,n)
    def pay(buyer,seller,n):
        if not n or buyer==seller: return
        if commit:
            post_gold(houses[buyer],-n,'Bought fleet cargo from '+seller,turn)
            post_gold(houses[seller],n,'Sold fleet cargo to '+buyer,turn)
        else:
            houses[buyer]['treasury']-=n; houses[seller]['treasury']+=n
    def delivered(item,dest,gold=0):
        if not item.get('returned'):
            row=dict(item,destination=dest,deal_gold=gold,merchant_fleet=True)
            if commit:
                delivery(row,turn)
                from game.maritime_ai import record_arrival
                if item.get('ultimate'): record_arrival(row,places,turn)
            if arrivals is not None: arrivals.append(row)
    def log_depart(item):
        if departures is not None: departures.append(dict(item,merchant_fleet=True,ships=1,mounts=0))
    for saved in opening:
        f=deepcopy(saved); home=f['home']; owner=f['owner']; v=f.get('voyage'); cap=capacity(f)
        if places.get(home,{}).get('house')!=owner:
            if v:
                for r in v['orders'][v['index']:]:release(r)
            if commit:
                for r in f['routes']:
                    if r.get('agreement'): db.trade_agreements.update_one({'_id':r['agreement'],'fleet_id':f['_id']},{'fleet_id':None,'fleet_waiting':True})
                    if r.get('player_route'): db.player_trade_routes.update_one({'_id':r['player_route'],'fleet_id':f['_id']},{'fleet_id':None,'fleet_waiting':True})
                for route in schedules.get(f['_id'],()):
                    db.player_trade_routes.update_one({'_id':route['_id']},{'fleet_id':None,'fleet_waiting':True})
                f['voyage']=None; project(f,coast,places,cache,True)
                db.merchant_fleets.delete_one({'_id':f['_id']})
            continue
        if not cap: continue
        def stock(pid,g,route=None):
            p=places[pid]; a=p['house']; ai=houses.get(a,{}).get('owner_id')!=PLAYER_ID
            report=house_plans.get(a,{}).get('assessment',{}).get('towns',{}).get(pid,{})
            floor=max(0,reserve_floor(pid,p,a,ai,house_plans).get(g,0)-report.get('merchant_reserved',{}).get(g,0))
            own=own_holds[pid,g,route.get('id')] if route else 0
            if route and route.get('agreement'):
                floor=max(0,floor-max(0,report.get('pledged',{}).get(g,0)-report.get('merchant_reserved',{}).get(g,0)))
            if own and ai:
                # At pickup, honor the commitment unless basic current upkeep or
                # committed construction requires those goods. Local emergency
                # consumption was never blocked or removed from real storage.
                emergency=report.get('committed',{}).get(g,0)+max(0,report.get('use',{}).get(g,0)-report.get('production',{}).get(g,0))*(2 if g in ('Food','Wood') else 1)
                floor=min(floor,emergency)
            return max(0,int(p['stockpiles'].get(g,0)-floor-max(0,holds[pid,g]-own)))
        def balances(a):
            h=houses.get(a,{}); reserve=house_plans.get(a,{}).get('budget',{}).get('reserve',0) if h.get('owner_id')!=PLAYER_ID else 0
            return max(0,int(h.get('treasury',0)-reserve))
        # Registered home owns the hulls. The service base is where cargo
        # is loaded, and can be either endpoint of a domestic route.
        registered=f['home']
        def path(a,b): return safe_path(coast,places,owner,registered,a,b,cache)
        if v: home=v.get('base',registered)
        if not v:
            # Expired contracts and removed source orders cannot remain active
            # forever. In-flight snapshots finish before any cleanup.
            old_count=len(f['routes'])
            f['routes']=[r for r in f['routes'] if
                (not r.get('agreement') or r['agreement'] in agreements) and
                (not r.get('player_route') or db.player_trade_routes.find_one({'_id':r['player_route'],'fleet_id':f['_id']})) and
                (r.get('expires',turn+1)>turn)]
            if commit and len(f['routes'])!=old_count: save(f)
            station=f.get('station',registered)
            service=None
            if not f.get('paused'):
                candidates=sorted(schedules.get(f['_id'],()),key=lambda d:d.get('last',-1))
                for d in candidates:
                    if d['_id'] in sailing or d['house_name']!=owner: continue
                    base=station if station in (d['from'],d['to']) else d['from']
                    job=manifest(d,base)
                    job['base']=base
                    if not valid_route(job,f,places,wars,turn,agreements): continue
                    if not route_fits([job],cap) or not path(station,base) or not path(base,job['target']): continue
                    if any(stock(base,g)<n for g,n in job['out'].items()): continue
                    if any(stock(job['target'],g)<n for g,n in job['back'].items()): continue
                    service=job
                    break
            # Existing signed orders and domestic service alternate when both
            # are ready. Never mix cargo from different loading ports.
            if f.get('paused') or not secure(places.get(registered)):
                regular=[]
            else:
                regular=f['routes']
            available=[]
            for r in regular:
                if r.get('paused') or not valid_route(r,f,places,wars,turn,agreements): continue
                # Do not start a new voyage before a pre-existing single-route
                # delivery (accepted before fleet assignment) has come home.
                if r.get('agreement'):
                    d=agreements[r['agreement']]
                    if turn<d.get('next_due',0) or roundtrip.busy(d['origin'],d['destination'],places): continue
                if any(stock(home,g,r)<n for g,n in r['out'].items()) or any(stock(r['target'],g,r)<n for g,n in r['back'].items()): continue
                available.append(r)
            # Aggregate stock and gold strictly: use the most conservative floor.
            signed_goods={(f['home'],g) for r in available if r.get('agreement') for g in r['out']}
            signed_goods.update((r['target'],g) for r in available if r.get('agreement') for g in r['back'])
            chosen=choose_routes(f,available,lambda pid,g:stock(pid,g,{'agreement':True} if (pid,g) in signed_goods else None),balances,path,turn)
            if service and (not chosen or not f.get('last_service')):
                home=service['base']
                chosen=[service]
            if not chosen and not f.get('paused') and secure(places.get(station)) and any(
                    station in (d['from'],d['to']) for d in schedules.get(f['_id'],())):
                home=station
            if station!=home:
                leg=path(station,home)
                if leg and commit:
                    f['voyage']=dict(orders=[],index=0,cargo=[],target=home,path=leg,step=0,
                                     departed=turn,completed=[],positioning=True,base=home)
                    f['status']='Sailing empty to '+places[home]['name']
                    save(f); project(f,coast,places,cache,True)
                continue
            if f.get('paused') or not secure(places.get(home)): continue
            if not chosen:
                if commit and f['status']!='Waiting for complete shipments':
                    f['status']='Waiting for complete shipments'; save(f)
                continue
            load=max(sum(sum(r['out'].values()) for r in chosen),sum(sum(r['back'].values()) for r in chosen))
            if f.get('ai') and load<min(cap,100)*.5 and not any(r.get('urgency') for r in chosen):
                started=f.get('wait_since',turn)
                if turn-started<3*WEEK:
                    f['wait_since']=started; f['status']='Consolidating complete shipments'
                    if commit: save(f)
                    continue
            f.pop('wait_since',None)
            cargo=[]
            for r in chosen:
                for g,n in r['out'].items(): transfer(home,g,-n,'Fleet export to '+places[r['target']]['name'])
                for item in load_items(r,'out',home,r['target'],owner,r['partner'],turn):
                    if r.get('ultimate_out',{}).get(item['resource']): item['ultimate']=r['ultimate_out'][item['resource']]
                    cargo.append(item); log_depart(item)
            for r in chosen:
                for g,n in r['back'].items():holds[r['target'],g]+=n;own_holds[r['target'],g,r['id']]+=n
            target=chosen[0]['target']; v=dict(orders=deepcopy(chosen),index=0,cargo=cargo,
                target=target,path=path(home,target),step=0,departed=turn,completed=[])
            if chosen[0].get('pair'):
                v['base']=home
            f['voyage']=v; f['status']='Sailing to '+places[target]['name']
            assert audit_load(v,cap)
            if commit:
                estimate=max(1,route_cost(chosen,home,path) or 1)
                for r in chosen:
                    if r.get('agreement'):
                        db.trade_agreements.update_one({'_id':r['agreement']},{'interval':estimate,'next_due':turn+estimate*WEEK})
                save(f); project(f,coast,places,cache,True)
            continue
        # Complete only one physical movement point per weekly tick.
        target=v['target']; pos=v['path'][v['step']]
        # Redirect from current position when war, occupation or a blockade
        # removes the destination. Undelivered outbound cargo comes home.
        if v['index']<len(v['orders']):
            r=v['orders'][v['index']]
            if not valid_route(r,f,places,wars,turn,agreements,in_voyage=True):
                release(r)
                for item in v['cargo']:
                    if item['route']==r['id'] and item['direction']=='out':
                        item.update(destination=home,receiver=owner,returned=True)
                v['index']+=1
                target=v['orders'][v['index']]['target'] if v['index']<len(v['orders']) else home
                v['target']=target
                reroute=path(pos,target)
                if not reroute:
                    # retain physical position; reconsider in the next tick
                    v['path']=[pos,target]; v['step']=0
                    f['status']='Waiting for safe passage'
                    if commit: save(f); project(f,coast,places,cache,True)
                    continue
                v['path']=reroute; v['step']=0
        if v.get('base') and places.get(home,{}).get('house')!=owner:
            # Do not unload a returning ship at a captured service port.
            home=registered
            v.update(base=home,index=len(v['orders']),target=home)
            target=home
            for item in v['cargo']:
                item.update(destination=home,receiver=owner,returned=True)
        if not secure(places.get(target)):
            f['status']='Waiting for port to reopen'
            if commit: save(f); project(f,coast,places,cache,True)
            continue
        current=v['path'][v['step']]
        reroute=path(current,target)
        if not reroute:
            f['status']='Waiting for safe passage'
            if commit: save(f); project(f,coast,places,cache,True)
            continue
        # A route from a sea node includes that node; a route from a harbor
        # includes the harbor. Advance once, except when already at this stop.
        v['path']=reroute; v['step']=min(1,len(reroute)-1)
        f['status']='Sailing to '+places[target]['name']
        if v['step']<len(reroute)-1:
            if commit: save(f); project(f,coast,places,cache,True)
            continue
        if v.get('positioning'):
            f.update(station=target,voyage=None,status='Docked at '+places[target]['name'])
            if commit: save(f); project(f,coast,places,cache,True)
            continue
        # At harbor, complete successive orders at the same stop atomically.
        while v['index']<len(v['orders']) and v['orders'][v['index']]['target']==target:
            r=v['orders'][v['index']]
            outgoing=[x for x in v['cargo'] if x['route']==r['id'] and x['direction']=='out' and not x.get('returned')]
            enough=Counter({x['resource']:x['amount'] for x in outgoing})==Counter(r['out'])
            fits=sum(x['amount'] for x in v['cargo'])-sum(r['out'].values())+sum(r['back'].values())<=cap
            okay=(enough and fits and valid_route(r,f,places,wars,turn,agreements,in_voyage=True)
                  and all(stock(target,g,r)>=n for g,n in r['back'].items())
                  and balances(owner)>=r.get('pay_home',0) and balances(r['partner'])>=r.get('pay_partner',0))
            if okay:
                if r['partner']!=owner:
                    pay(owner,r['partner'],r.get('pay_home',0)); pay(r['partner'],owner,r.get('pay_partner',0))
                    if commit:
                        remember(owner,r['partner'],'Traded supplies',5,turn,26)
                        remember(r['partner'],owner,'Traded supplies',5,turn,26)
                for i,item in enumerate(outgoing):
                    transfer(target,item['resource'],item['amount'],'Fleet import from '+places[home]['name'])
                    delivered(item,target,r.get('pay_partner',0) if i==0 else 0)
                    v['cargo'].remove(item)
                for i,item in enumerate(load_items(r,'back',target,home,r['partner'],owner,turn)):
                    if r.get('ultimate_back',{}).get(item['resource']): item['ultimate']=r['ultimate_back'][item['resource']]
                    item['gold']=r.get('pay_home',0) if i==0 else 0
                    transfer(target,item['resource'],-item['amount'],'Fleet export to '+places[home]['name'])
                    v['cargo'].append(item); log_depart(item)
                v['completed'].append(r['id'])
                if commit and r.get('agreement'):
                    db.trade_agreements.update_one({'_id':r['agreement']},{'last_voyage':turn,'next_due':turn+WEEK})
            else:
                for item in outgoing: item.update(destination=home,receiver=owner,returned=True)
            release(r)
            v['index']+=1
            assert audit_load(v,cap)
        if target==home and v['index']>=len(v['orders']):
            for item in v['cargo']:
                transfer(home,item['resource'],item['amount'],'Fleet cargo returned' if item.get('returned') else 'Fleet import from '+places[item['origin']]['name'])
                delivered(item,home,item.get('gold',0))
            if not f.get('ai'):
                f['last_service']=bool(v['orders'] and v['orders'][0].get('pair'))
                for job in v['orders']:
                    if commit and job.get('pair'):
                        db.player_trade_routes.update_one({'_id':job['pair'],'fleet_id':f['_id']},{'last':turn})
            for r in f['routes']:
                if r['id'] in v['completed']: r['last']=turn
            if v.get('base'): f['station']=home
            f['voyage']=None; f['completed']=f.get('completed',0)+1; f['status']='Docked'
        else:
            dest=v['orders'][v['index']]['target'] if v['index']<len(v['orders']) else home
            v['target']=dest; v['path']=path(target,dest) or [target,dest]; v['step']=0
        if commit: save(f); project(f,coast,places,cache,True)

def ai_review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,*,domestic=False):
    from game.merchant_planner import review
    return review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,domestic=domestic)
