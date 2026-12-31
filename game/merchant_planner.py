"""AI maritime networks: real stock, future demand, whole trades and throughput.

Forecasts are procurement advice, not stock. Goods and gold still change hands
only at the actual merchant fleet tick. Player-directed itineraries are unchanged.
"""
from collections import Counter, defaultdict
from math import ceil, gcd
from game import naval, customs, roundtrip, travel, storehouse
from game.calendar import WEEK
from game.storage import db
from game.rules import load_trade_prices
from game.player import PLAYER_ID
from game.trade_terms import worth
from game import maritime_ai as ai

MAX_LOOKAHEAD=104

def net(report,g,weeks):
    series=report.get('seasonal',{}).get(g,())
    if series:
        return sum(series[i%len(series)] for i in range(weeks))
    return weeks*(report.get('production',{}).get(g,0)-report.get('use',{}).get(g,0))

def forecast_need(report,good,stock,arrival,cycle,incoming=(),current=0,limit=float('inf')):
    """Projected replenishment until the *next* feasible visit; no weekly duplication.

    Keep the pre-existing protected operating reserve, but subtract known inbound
    cargo and account for seasonal net output. Do not promise to fill an old
    shortage before this ship arrives. Cap the order at the receiving storage.
    """
    arrival=max(1,min(MAX_LOOKAHEAD,int(arrival)))
    end=min(MAX_LOOKAHEAD,arrival+max(1,int(cycle)))
    floor=max(0,report.get('targets',{}).get(good,0)-report.get('pledged',{}).get(good,0))
    planned=Counter()
    for eta,n in incoming:
        if n>0: planned[max(1,int(eta))]+=n
    series=report.get('seasonal',{}).get(good,())
    constant=report.get('production',{}).get(good,0)-report.get('use',{}).get(good,0)
    available=stock; gap=0
    for w in range(1,end+1):
        available+=planned[w]+(series[(w-1)%len(series)] if series else constant)
        # Unmet consumption is lost, not a negative stockpile that must all be repaid.
        if w<=arrival: available=max(0,available)
        if w>=arrival: gap=max(gap,floor-available)
    # A known arriving shipment can cover the existing shortfall. Current
    # construction/industrial needs are retained only to the uncovered extent.
    gap=max(gap,current)
    return max(0,int(min(limit,ceil(gap))))

def forecast_incoming(places, fleets, trips):
    """Actual in-transit shipments plus uncollected, signed fleet pickups."""
    from game import merchant_fleets as mf
    result=defaultdict(list)
    costs=travel.entry_costs(places)
    for t in trips:
        if not t.get('amount') or t['destination'] not in places or places[t['destination']]['house']!=t['receiver']: continue
        eta=max(1,travel.eta(t,places,costs)); left=t['amount']; ultimate=t.get('ultimate',{})
        for pid,n in ultimate.items():
            if pid not in places or places[pid]['house']!=t['receiver']: continue
            qty=min(left,n); left-=qty
            result[pid,t['resource']].append((eta+(2 if pid!=t['destination'] else 0),qty))
        if left: result[t['destination'],t['resource']].append((eta,left))
    coast=naval.coastline(); cache={}
    for f in fleets:
        v=f.get('voyage'); home=f['home']
        if not v or home not in places or places[home]['house']!=f['owner']: continue
        remaining=v['orders'][v['index']:]; tail=max(0,len(v['path'])-1-v['step']); prev=v['target']
        for r in remaining:
            if r['target']==prev: continue
            path=mf.safe_path(coast,places,f['owner'],home,prev,r['target'],cache)
            tail+=max(1,len(path)-1); prev=r['target']
        if prev!=home:
            path=mf.safe_path(coast,places,f['owner'],home,prev,home,cache); tail+=max(1,len(path)-1)
        for r in remaining:
            for g,n in r['back'].items():
                left=n
                for pid,q in r.get('ultimate_back',{}).get(g,{}).items():
                    if places.get(pid,{}).get('house')!=f['owner']: continue
                    amt=min(left,q); left-=amt; result[pid,g].append((max(1,tail)+(2 if pid!=home else 0),amt))
                if left: result[home,g].append((max(1,tail),left))
    return result

def peak_load(routes):
    load=sum(sum(r['out'].values()) for r in routes); peak=load
    for r in routes:
        load+=sum(r['back'].values())-sum(r['out'].values());peak=max(peak,load)
    return peak

def route_value(r):
    # Urgency modestly increases useful delivered value; do not reward distance.
    return r.get('value',sum(r['out'].values())+sum(r['back'].values()))*(1+.35*r.get('urgency',0))

def feasible(routes,cap,home,owner,stock,balances):
    from game.merchant_fleets import route_fits
    if not route_fits(routes,cap): return False
    if len({r['target'] for r in routes})>8: return False
    goods=defaultdict(Counter); payments=Counter()
    for r in routes:
        goods[home].update(r['out']);goods[r['target']].update(r['back'])
        payments[owner]+=r.get('pay_home',0);payments[r['partner']]+=r.get('pay_partner',0)
    return all(n<=stock(pid,g) for pid,items in goods.items() for g,n in items.items()) and all(n<=balances(a) for a,n in payments.items())

def optimize(routes,cap,home,owner,stock,balances,path):
    """Best single stop, then accept only insertions improving value per circuit week.

    An extra stop with zero added distance may fill unused space. A distant
    detour must raise average delivered value/week, not just fill the hold.
    """
    from game.merchant_fleets import route_cost
    selected=[]; score=0
    remaining=sorted(routes,key=lambda r:(-route_value(r),r['target'],r['id']))[:24]
    while remaining and len(selected)<8:
        best=None
        for r in remaining:
            for i in range(len(selected)+1):
                trial=selected[:i]+[r]+selected[i:]
                if not feasible(trial,cap,home,owner,stock,balances): continue
                weeks=route_cost(trial,home,path)
                if weeks is None: continue
                value=sum(route_value(x) for x in trial)
                rate=value/max(1,weeks)
                if rate+1e-9<score: continue
                candidate=(rate,value,-weeks,-i,r['id'])
                if best is None or candidate>best[0]: best=(candidate,trial,r)
        if not best: break
        score=best[0][0]; selected=best[1];remaining.remove(best[2])
    return selected

def hull_options(available):
    # Smallest adequate separate ship or combination. Consider each attainable
    # subset capacity; at most one representative per capacity/hull count.
    options={0:{}}
    for k,n in available.items():
        for _ in range(n):
            for cap,comp in list(options.items()):
                total=cap+naval.SHIPS[k]['cargo']; candidate=dict(comp);candidate[k]=candidate.get(k,0)+1
                if total not in options or sum(candidate.values())<sum(options[total].values()): options[total]=candidate
    return [(c,options[c]) for c in sorted(options) if c]

def select_itinerary(available,routes,home,owner,stock,balances,path):
    from game.merchant_fleets import route_cost
    best=None
    for cap,comp in hull_options(available):
        chosen=optimize(routes,cap,home,owner,stock,balances,path)
        if not chosen: continue
        weeks=max(1,route_cost(chosen,home,path)); val=sum(route_value(r) for r in chosen); hulls=sum(comp.values())
        # A larger/combined fleet needs economically useful incremental cargo.
        # Prefer the same throughput with fewer hulls/smaller capacity.
        key=(val/weeks/hulls,val/weeks,-cap,-hulls)
        if best is None or key>best[0]:best=(key,chosen,comp)
    return (best[1],best[2]) if best else ([],{})

def reserve_transport(available, src, ports, coast, places, road):
    """Keep one small hull out of trade where military shipping saves time."""
    from game.merchant_fleets import secure
    if not secure(places[src]):
        return False
    for dst in ports:
        if dst == src or not secure(places[dst]):
            continue
        passage = naval.passage(coast,src,dst)
        if not passage:
            continue
        land = road(src,dst)
        if land and travel.points(land,places) <= len(passage)-1:
            continue
        for kind in reversed(naval.MERCHANTS):
            if available.get(kind,0):
                available[kind] -= 1
                return True
    return False


def review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,*,domestic=False):
    from game import merchant_fleets as mf
    from game.deals import embargoes
    coast=naval.coastline(); wars=embargoes(); rc={}; sc={}; trips=db.caravans.snapshot(); fleets=mf.fleets()
    towns,unused=ai.groups(places,houses,coast); plans={a:councils.get(houses[a]['id'],{}) for a in towns}
    # Every completed port, not merely one hub per house. Catchments prevent
    # the same inland demand being simultaneously offered at every port.
    ports={a:sorted(pid for pid in ids if pid in coast and naval.ready(places[pid])) for a,ids in towns.items() if plans.get(a)}
    ports={a:ids for a,ids in ports.items() if ids}; hubs=[(a,pid) for a,ids in sorted(ports.items()) for pid in ids]
    if not hubs: return
    prices=load_trade_prices().get('prices',{}); reports={pid:r for plan in plans.values() for pid,r in plan.get('assessment',{}).get('towns',{}).items()}
    catch=defaultdict(list); dist={}
    for a,ids in ports.items():
        for pid in towns[a]:
            if pid in ids: catch[pid].append(pid);dist[pid,pid]=0;continue
            options=[]
            for hub in ids:
                land=ai.road(places,graph,sea,hub,pid,wars,rc)
                if land: options.append((travel.points(land,places),hub))
            if options:
                t,hub=min(options);catch[hub].append(pid);dist[hub,pid]=t
    deployed = {t["origin"] for t in db.military_freight.find() if t.get("ships")}
    assigned=naval.busy(trips); currents={f['home']:dict(f) for f in fleets if f.get('ai') and places.get(f['home'],{}).get('house')==f['owner']}
    pending=forecast_incoming(places,fleets,trips)
    pending_new=defaultdict(list); projected=Counter(); booked_pairs={frozenset((f['home'],r['target'])) for f in fleets if f.get('voyage') for r in f['voyage']['orders'][f['voyage']['index']:]}
    signed_pairs={d['pair'] for d in active}; planned_ports=set()
    for f in fleets:
        if f.get('ai') and f.get('plan_turn')==turn and not f.get('voyage') and f.get('routes'):
            planned_ports.add(f['home']);booked_pairs.update(frozenset((f['home'],r['target'])) for r in f['routes'])
            # Domestic pass already earmarked its orders against same-week foreign bids.
            for r in f['routes']:
                for key,items,ultimate in ((r['target'],r['out'],r.get('ultimate_out',{})),(f['home'],r['back'],r.get('ultimate_back',{}))):
                    for g,n in items.items():
                        left=n
                        for pid,q in ultimate.get(g,{}).items():
                            amt=min(left,q);left-=amt; projected[pid,g]+=amt
                        projected[key,g]+=left
    demand_cache={}
    def need(pid,g,arrival,cycle):
        k=(pid,g,arrival,cycle)
        if k not in demand_cache:
            p=places[pid];report=reports.get(pid,{})
            demand_cache[k]=forecast_need(report,g,p['stockpiles'].get(g,0),arrival,cycle,pending[pid,g],needs.get(pid,{}).get(g,0),storehouse.capacity(p))
        return max(0,demand_cache[k]-projected[pid,g])
    delivery_times={}
    def terminal_alloc(hub,source,g,n,eta,cycle):
        # Compare full port-to-door travel with land; an inland feeder is never free.
        result={}
        for pid in sorted(catch[hub],key=lambda p:(p!=hub,places[p]['stockpiles'].get(g,0),p)):
            if pid==source: continue
            last=dist.get((hub,pid),0)
            if not need(pid,g,eta+last,cycle): continue
            if (source,pid) not in delivery_times:
                route=ai.road(places,graph,sea,source,pid,wars,rc)
                delivery_times[source,pid]=(bool(route),travel.points(route,places) if route else 999)
            direct,direct_time=delivery_times[source,pid]
            if pid!=hub and eta+last>=direct_time: continue
            # For urgent deficits, do not monopolize nearer land relief with a slower sea shipment.
            if places[pid]['stockpiles'].get(g,0)<1 and direct and direct_time<eta+last: continue
            q=min(n,need(pid,g,eta+last,cycle));
            if q>0: result[pid]=q; n-=q
            if n<=0:break
        return result
    for a,src in hubs:
        p=places[src];f=currents.get(src)
        if src in planned_ports or f and f.get('voyage') or not naval.merchants(p):continue
        old=f.get('ships',{}) if f else {}; available={k:max(0,p.get('fleet',{}).get(k,0)-assigned[src,k]+old.get(k,0)) for k in naval.MERCHANTS}
        if (wars.get(a) and houses[a].get("owner_id") != PLAYER_ID and src not in deployed
                and len(ports[a]) > 1 and any(available.values())
                and not any(r.get("agreement") for r in (f or {}).get("routes",[]))):
            reserve_transport(available,src,ports[a],coast,places,
                              lambda x,y:ai.road(places,graph,sea,x,y,wars,rc))
        cap=sum(naval.SHIPS[k]["cargo"]*n for k,n in available.items())
        if not cap:
            if f and old:
                for k,n in old.items():
                    assigned[src,k]-=n
                    assigned[src]-=n
                f["ships"]={}
                f["routes"]=[]
                mf.save(f)
            continue
        path=lambda x,y:mf.safe_path(coast,places,a,src,x,y,sc)
        proposals=[]; stage=[]
        for b,dst in hubs:
            if src==dst or (a==b)!=domestic:continue
            if not domestic and (not ai.willing(a,b,houses,plans,wars) or '|'.join(sorted((houses[a]['id'],houses[b]['id']))) in signed_pairs):continue
            if frozenset((src,dst)) in booked_pairs:continue
            if roundtrip.busy(src,dst,places) or roundtrip.busy(dst,src,places):continue
            leg=path(src,dst); backleg=path(dst,src)
            if not leg or not backleg:continue
            eta=len(leg)-1;cycle=eta+len(backleg)-1; out={};back={};uo={};ub={};prices_out={};prices_back={}; values={}
            for fromname,toname,source,hub,arrival,offer,ult,unit in ((a,b,src,dst,eta,out,uo,prices_out),(b,a,dst,src,cycle,back,ub,prices_back)):
                for g in ai.GOODS:
                    if not customs.direct(places[source],places[hub],g,wars[None]):continue
                    ask=worth(plans[fromname],g,prices);bid=worth(plans[toname],g,prices)
                    if not domestic and ask>bid:continue
                    price=max(1,ceil((ask+bid)/2))
                    if not domestic and price>bid:continue
                    # Real opening surplus only. Foreign offers never raid a home's current unresolved domestic shortfall.
                    stock=spare[source].get(g,0)
                    if not domestic:
                        stock=max(0,stock-sum(needs.get(t,{}).get(g,0) for t in towns[fromname] if t!=source))
                    desired=terminal_alloc(hub,source,g,cap,arrival,cycle)
                    q=min(cap,stock,sum(desired.values()));alloc=terminal_alloc(hub,source,g,q,arrival,cycle) if q else {};q=sum(alloc.values())
                    if q:
                        offer[g]=q;ult[g]=alloc;unit[g]=price;values[hub,g]=max(1,bid)
                    # Staging is considered only if a physical feeder + voyage beats inland
                    # travel or replaces an impossible direct land route. It is not a booking.
                    if source==src and sum(desired.values())>q and (domestic or budgets[toname]['available']>=price*min(10,sum(desired.values()))):
                        for donor in catch[src]:
                            if donor==source or spare[donor].get(g,0)<10:continue
                            feeder=ai.road(places,graph,sea,donor,src,wars,rc);direct=ai.road(places,graph,sea,donor,hub,wars,rc)
                            if not feeder or direct and travel.points(feeder,places)+eta>=travel.points(direct,places):continue
                            if roundtrip.busy(donor,src,places) or roundtrip.busy(src,donor,places):continue
                            take=min(cap-q,sum(desired.values())-q,spare[donor].get(g,0),spare[donor].get('Mounts',0)*3)
                            if take>=10:stage.append((take*max(1,bid)/max(1,cycle+travel.points(feeder,places)),donor,src,g,take,feeder))
            # Do not ship identical goods in opposite directions on the same route.
            for g in out.keys()&back.keys():
                cut=min(out[g],back[g]);out[g]-=cut;back[g]-=cut
            sell=Counter();buy=Counter();leftout=leftback=cap;pay_a=pay_b=0
            if domestic:
                for g,n in sorted(out.items(),key=lambda x:-x[1]*values[dst,x[0]]):
                    qty=min(n,leftout);sell[g]+=qty;leftout-=qty
                for g,n in sorted(back.items(),key=lambda x:-x[1]*values[src,x[0]]):
                    qty=min(n,leftback);buy[g]+=qty;leftback-=qty
            else:
                for g,n in sorted(out.items(),key=lambda x:-x[1]):
                    for h,m in sorted(back.items(),key=lambda x:-x[1]):
                        if g==h:continue
                        z=gcd(prices_out[g],prices_back[h]);x=prices_back[h]//z;y=prices_out[g]//z
                        lots=min((n-sell[g])//x,(m-buy[h])//y,leftout//x,leftback//y)
                        if lots>0:sell[g]+=lots*x;buy[h]+=lots*y;leftout-=lots*x;leftback-=lots*y
                cash_b=budgets[b]['available'];cash_a=budgets[a]['available']
                for g,n in sorted(out.items(),key=lambda x:-x[1]*values[dst,x[0]]):
                    qty=min(n-sell[g],leftout,cash_b//prices_out[g]);sell[g]+=qty;leftout-=qty;gold=qty*prices_out[g];cash_b-=gold;pay_b+=gold
                for g,n in sorted(back.items(),key=lambda x:-x[1]*values[src,x[0]]):
                    qty=min(n-buy[g],leftback,cash_a//prices_back[g]);buy[g]+=qty;leftback-=qty;gold=qty*prices_back[g];cash_a-=gold;pay_a+=gold
            sell=+sell;buy=+buy
            if not(sell or buy):continue
            land=ai.road(places,graph,sea,src,dst,wars,rc);land_time=travel.points(land,places) if land else 999
            # Direct sea saves consumed mounts; slow sea is still useful when the
            # need is future and the saved mounts justify the extra travel time.
            volume=sum(sell.values())+sum(buy.values());saved=ceil(sum(sell.values())/3)+ceil(sum(buy.values())/3)
            mount_value=max(1,worth(plans[a],'Mounts',prices)); useful=sum(n*values[dst,g] for g,n in sell.items())+sum(n*values[src,g] for g,n in buy.items())
            time_penalty=max(0,eta-land_time)*useful/max(1,cycle)
            benefit=useful+saved*mount_value-time_penalty
            if benefit<=0 or (eta>land_time and volume<20):continue
            urgent=int(any(g=='Food' and places[pid]['stockpiles'].get(g,0)<100 for bag,ult in ((sell,uo),(buy,ub)) for g in bag for pid in ult.get(g,{})))
            import secrets
            proposals.append(dict(id=secrets.token_hex(12),target=dst,partner=b,out=dict(sell),back=dict(buy),pay_home=pay_a,pay_partner=pay_b,ultimate_out=uo,ultimate_back=ub,ai=True,signed=True,expires=turn+max(26,cycle+4)*WEEK,last=-1,paused=False,urgency=urgent,value=benefit,cycle=cycle,domestic=domestic))
        stock=lambda pid,g:spare[pid].get(g,0); balances=lambda n:budgets[n]['available']
        chosen,comp=select_itinerary(available,proposals,src,a,stock,balances,path)
        # Hold a viable docked domestic itinerary; foreign review may use other ports.
        if not chosen:
            if not domestic and f:
                for k,n in old.items():assigned[src,k]-=n;assigned[src]-=n
                f['routes']=[]
                # Release idle AI hulls to normal coastal freight without erasing fleet identity.
                # Docked AI fleets may have zero reserved hulls; reassigned next review.
                f['ships']={};mf.save(f)
            if stage:
                _,donor,home,g,n,feeder=max(stage,key=lambda x:x[0]);incoming=sum(t['amount'] for t in trips if t.get('maritime_stage') and t['destination']==home and t['resource']==g)
                room=max(0,storehouse.capacity(p)-storehouse.used(p['stockpiles'])-incoming);n=min(n-incoming,room)
                if n>0:
                    try:
                        plan,_=roundtrip.launch(donor,home,places,feeder,[dict(resource=g,amount=n,maritime_stage=True)],spare,turn,force_land=True);ai.ensure_room(p,g,sum(x['amount'] for x in plan['cargo'])+incoming)
                    except ValueError:pass
            continue
        if not f:
            f=mf.create(p,a,'Merchant Supply Fleet' if domestic else 'Merchant Fleet',comp,ai=True);currents[src]=f
        for k,n in old.items():assigned[src,k]-=n;assigned[src]-=n
        for k,n in comp.items():assigned[src,k]+=n;assigned[src]+=n
        f['ships']=comp;f['routes']=chosen;f['plan_turn']=turn;mf.save(f);planned_ports.add(src)
        for r in chosen:
            booked_pairs.add(frozenset((src,r['target'])))
            for sender,receiver,items,ult in ((src,r['target'],r['out'],r.get('ultimate_out',{})),(r['target'],src,r['back'],r.get('ultimate_back',{}))):
                for g,n in items.items():
                    spare[sender][g]=max(0,spare[sender].get(g,0)-n);ai.ensure_room(places[receiver],g,n)
                    left=n
                    for pid,qty in ult.get(g,{}).items():
                        used=min(left,qty);left-=used;projected[pid,g]+=used;needs[pid][g]=max(0,needs[pid].get(g,0)-used)
                    if left:projected[receiver,g]+=left;needs[receiver][g]=max(0,needs[receiver].get(g,0)-left)
            budgets[a]['available']-=r['pay_home'];budgets[r['partner']]['available']-=r['pay_partner']


def domestic_investment(places,houses,plans,graph,coast,turn):
    """Choose an economically justified internal coastal corridor.

    Compare repeatable local imbalances, saved physical mount costs and time
    value to actual new port/ship construction and upkeep over five years.
    Only new infrastructure is charged; existing hull/port upkeep is sunk.
    The receiving port is a real construction order, not a free unlocked harbor.
    """
    from game.economy import build_building_index
    from game.rules import load_buildings
    from game.planning import costs
    from game.deals import embargoes
    from game.merchant_fleets import safe_path
    catalog,_=build_building_index(load_buildings()); port_spec=catalog['Port']; prices=load_trade_prices().get('prices',{})
    wars=embargoes();land_sea={pid:False for pid in places};rc={};sc={}
    groups=defaultdict(list)
    for pid,p in places.items():
        if pid in coast and p['house'] in plans and ai.safe(p):groups[p['house']].append(pid)
    def flow(r,g):
        series=r.get('seasonal',{}).get(g,()); return sum(series)/len(series) if series else r.get('production',{}).get(g,0)-r.get('use',{}).get(g,0)
    port_upkeep={g.title():n for g,n in port_spec.get('upkeep',{}).items()}
    for a,ids in groups.items():
        if len(ids)<2 or not ai.review_due(a,turn):continue
        plan=plans[a];reports=plan['assessment']['towns']
        if plan.get('emergency'):continue
        best=None
        for src in sorted(ids):
            p=places[src];pr=reports.get(src,{})
            if not pr or pr.get('first',{}).get('Food',99)<=12:continue
            for dst in sorted(ids):
                if src==dst:continue
                q=places[dst];qr=reports.get(dst,{})
                if not qr or qr.get('first',{}).get('Food',99)<=8:continue
                sea=safe_path(coast,places,a,src,src,dst,sc);ret=safe_path(coast,places,a,src,dst,src,sc)
                if not sea or not ret:continue
                eta=len(sea)-1;cycle=eta+len(ret)-1;land=ai.road(places,graph,land_sea,src,dst,wars,rc);land_eta=travel.points(land,places) if land else 260
                # Sea service on this pair may go either way; both directions share the hold.
                rates=[];lots=[];priority=[]
                for x,y,xr,yr in ((p,q,pr,qr),(q,p,qr,pr)):
                    recurring=oneoff=0; useful=0
                    for g in ai.GOODS:
                        rate=max(0,min(flow(xr,g),-flow(yr,g))); recurring+=rate
                        available=max(0,x['stockpiles'].get(g,0)-xr['targets'].get(g,0))
                        short=max(0,yr['targets'].get(g,0)-y['stockpiles'].get(g,0))
                        oneoff+=min(available,short); useful+=rate*max(1,worth(plan,g,prices))
                    rates.append(recurring);lots.append(oneoff);priority.append(useful/max(1,recurring))
                if not any(rates) and not any(lots):continue
                missing_ports=int(not naval.ready(p))+int(not naval.ready(q));existing=naval.merchants(p)
                cap_used=sum(naval.holds(p)); options=[(True,None,cap_used)] if existing else []
                options.extend((False,k,naval.SHIPS[k]['cargo']) for k in reversed(naval.MERCHANTS))
                for existing_hull,k,cap in options:
                    if existing_hull and not missing_ports:continue  # already-operational, review dispatch instead
                    if not existing_hull and existing and max(rates)*cycle<=cap_used*.8:continue
                    spec=naval.SHIPS[k] if k else None; setup=max(port_spec["building_time_ticks"] if missing_ports else 0,spec['weeks'] if spec else 0)
                    operating=max(0,ai.HORIZON-setup);cycles=operating//cycle
                    if not cycles:continue
                    moved=sum(min(cap*cycles,rate*operating+oneoff) for rate,oneoff in zip(rates,lots))
                    if moved<cap*.25:continue
                    mount_savings=moved/3*max(1,worth(plan,'Mounts',prices)) if land else 0
                    # Only credit time for real recurring demand transported faster.
                    time_saved=sum(min(cap*cycles,r*operating)*v for r,v in zip(rates,priority))*.12*max(0,min(2,land_eta/max(1,eta)-1))
                    if not land:time_saved+=moved*2
                    port_cost=missing_ports*(ai.freight_value(costs(port_spec),plan,prices)+ai.freight_value(port_upkeep,plan,prices)*operating)
                    hull_cost=0 if existing_hull else spec['gold']+ai.freight_value(spec['materials'],plan,prices)+ai.freight_value(spec['upkeep'],plan,prices)*operating
                    gain=mount_savings+time_saved-port_cost-hull_cost
                    if gain<=0:continue
                    expected=max(min(cap,rate*cycle+oneoff) for rate,oneoff in zip(rates,lots))
                    rec={'kind':k or naval.MERCHANTS[0],'partner':a,'target':dst,'expected':round(expected,1),'gain':round(gain),'cycle':cycle,'land_eta':land_eta,'port':naval.ready(p),'domestic':True,'existing_hull':existing_hull}
                    if best is None or gain>best[0]:best=(gain,src,dst,rec)
        if not best:continue
        gain,src,dst,rec=best
        for pid,info in ((src,rec),(dst,dict(rec,target=src,receiver_only=True))):
            if pid==dst and naval.ready(places[pid]):continue
            r=reports[pid]
            if gain>r.get('maritime_plan',{}).get('gain',0):r['maritime_plan']=info;r['maritime']=True
