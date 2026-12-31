"""Market-driven coastal hubs. Uses real freight, treasury, routes and shipyards.

Planning never teleports goods or assumes a future stockpile is available.
Economic thresholds are intentionally tunable for the five-year experiment.
"""
from collections import Counter, defaultdict
from math import ceil
from game import naval, waters, travel, customs, roundtrip, storehouse
from game import trade_terms as terms
from game.calendar import WEEK
from game.commerce import quote
from game.rules import load_trade_prices
from game.storage import db
from game.player import PLAYER_ID
from game.treasury import post_gold

HORIZON=260
MAX_WAIT=3
GOODS=tuple(g for g in ('Food','Wood','Stone','Mounts','Metal Ore','Metal','Precious Ore','Luxuries','Tools','Planks','Slabs'))

def safe(p):
    return not (p.get('siege') or p.get('occupation'))

def willing(a,b,houses,plans,wars):
    if b in wars.get(a,()) or houses[a].get('warning')==b or houses[b].get('warning')==a:
        return False
    if not plans.get(a) or not plans.get(b): return False
    if b in plans[a].get('allies',()) or a in plans[b].get('allies',()): return True
    for x,y in ((a,b),(b,a)):
        view=plans[x].get('views',{}).get(y,{})
        if view.get('trust',50)<25 or view.get('opinion',0)<=-40: return False
    return True

def sea_paths(coast,origin,places,cache):
    if origin not in cache:
        start=waters.access(coast.state,origin)
        blocks={}
        if any(f['blockade'] for f in coast.state['fleets']):
            escort=sum(f['count'] for f in coast.state['fleets'] if f['position']==origin)
            blocks=waters.known_guards(coast,places[origin]['house'],escort)
        routes=waters.paths(coast.nodes,start,blocks)
        cache[origin]=routes
    return cache[origin]

def voyage(coast,x,y,places,cache):
    route=waters.to_port(coast.state,sea_paths(coast,x,places,cache),y)
    return [x]+route+[y] if route and x!=y else []

def groups(places,houses,coast,finished=True):
    towns=defaultdict(list); ports={}
    for pid,p in places.items():
        name=p['house']
        if name not in houses or houses[name].get('owner_id')==PLAYER_ID or not safe(p): continue
        towns[name].append(pid)
        if pid not in coast or (finished and not naval.ready(p)): continue
        # Existing ports, hulls and local population determine the primary hub.
        score=(naval.ready(p),naval.merchants(p),p.get('population',0))
        if name not in ports or score>ports[name][0]: ports[name]=(score,pid)
    return towns,{n:v[1] for n,v in ports.items()}

def aggregate(towns, data):
    return {a:sum((Counter(data.get(pid,{})) for pid in ids),Counter()) for a,ids in towns.items()}

def value(plan,good,prices):
    return terms.worth(plan,good,prices)

def freight_value(spec,plan,prices):
    return sum(n*value(plan,g,prices) for g,n in spec.items())

def road(places,graph,sea,a,b,wars,cache):
    if a==b: return [a]
    if (a,b) not in cache:
        cache[a,b]=customs.path(places,graph,sea,a,b,places[a]['house'],wars,wars.get(None,()))
    return cache[a,b]

def max_available(p,good,spare):
    return max(0,int(min(p['stockpiles'].get(good,0),spare.get(good,0))))

def first_harbors(places, houses, plans, graph, coast, port, wars):
    """Choose infrastructure independently of whether the house can buy a ship."""
    from game.industry import upkeep_gap
    from game.planning import costs
    bill = costs(port)
    hubs = {}
    markets = [i for i in coast if i in places and safe(places[i]) and naval.ready(places[i])]
    competition = Counter(b['target'] for b in coast.state.get('boats', []))
    for a, plan in plans.items():
        reports = plan['assessment']['towns']
        if any(naval.ready(places[i]) or any(b['name']=='Port' for b in places[i].get('buildings_state', []))
               for i in reports):
            continue
        # Every physical land route abroad must cross a first foreign border.
        isolated = not any(j in places and places[j]['house'] != a
                           for i in reports for j in graph[i])
        candidates = []
        interest = any(r.get('maritime') for r in reports.values())
        for i, r in reports.items():
            p = places[i]
            if i not in coast or not safe(p):
                continue
            paths = sea_paths(coast, i, places, {})
            partners = [j for j in markets if waters.to_port(coast.state,paths,j) and places[j]['house'] in plans
                        and willing(a, places[j]['house'], houses, plans, wars)]
            links = [len(waters.to_port(coast.state,paths,j)) for j in partners]
            food_risk = (p.get('hunger_weeks') or r['first'].get('Food',99)<=26
                         or r['stock'].get('Food',0)<r['targets'].get('Food',0))
            relief = False
            if food_risk or plan.get('emergency'):
                catch,_ = waters.best(coast.nodes, {k:[i]+v for k,v in paths.items()},
                                      paths, competition, naval.RULES['cargo'])
                imports = any(places[j]['stockpiles'].get('Food',0) >
                              plans[places[j]['house']]['assessment']['towns'][j]['targets'].get('Food',0)
                              and customs.direct(places[j],p,'Food',wars.get(None,())) for j in partners)
                relief = bool(imports or catch >= naval.RULES['ai']['minimum_gain'] +
                              naval.SHIPS['fish']['upkeep']['Food'] + port['upkeep']['food'])
            gap = upkeep_gap(r, port, {}, relief=relief)
            free = r['workers']-r['jobs']-port['workforce_required']
            missing = sum(max(0,n-r['stock'].get(g,0)+r.get('pledged',{}).get(g,0)) for g,n in bill.items())
            output = sum(r['production'].values())
            access = sum(1/max(1,d) for d in links)
            busy = any(b['status']!='finished' for b in p.get('buildings_state',[]))
            score = (not gap and free>=0 and not missing and not busy, not gap, free>=0,
                     -missing, relief, access + min(output,1000)/500 + min(free,1000)/1000, i)
            candidates.append((score,i,relief))
        if not candidates:
            continue
        _, hub, relief = max(candidates)
        hubs[a] = hub
        for _,i,_ in candidates:
            r = reports[i]
            r['port'] = i == hub
            r.pop('maritime',None)
        r = reports[hub]
        if isolated or relief or interest:
            r.update(maritime=True, isolated_port=isolated, port_relief=relief)
    return hubs


def review_due(name, turn):
    # Stable across save/load and Python's randomized hash seeds.
    from zlib import crc32
    return crc32(name.encode("utf8")) % 4 == turn // WEEK % 4


def investment(places,houses,plans,graph,coast,turn):
    """Forecast trade and match buildable hull size to economically reachable markets."""
    from game.deals import embargoes
    from game.caravans import roads
    from game.economy import build_building_index
    from game.rules import load_buildings
    from game.planning import costs
    if not plans: return
    catalog,_=build_building_index(load_buildings())
    wars=embargoes()
    hubs=first_harbors(places,houses,plans,graph,coast,catalog['Port'],wars)
    # Recalculate once each four weeks; otherwise keep the last viable plan.
    due={a for a in plans if review_due(a,turn)}
    prior={r['_id']:r for r in db.strategies.snapshot()}
    for a,plan in plans.items():
        if a in due:
            continue
        old=prior.get(houses[a]['id'],{}).get('assessment',{}).get('towns',{})
        for pid,r in plan['assessment']['towns'].items():
            if old.get(pid,{}).get('maritime_plan') and (a not in hubs or hubs[a]==pid):
                r['maritime_plan']=old[pid]['maritime_plan'];r['maritime']=True
    if not due:
        return
    towns,ports=groups(places,houses,coast,False)
    prices=load_trade_prices().get('prices',{})
    ports.update(hubs)
    entry_costs={pid:travel.cost(p) for pid,p in places.items()}
    sc={}
    supply={}; demand={}; balance={}
    for a,ids in towns.items():
        r=plans.get(a,{}).get('assessment',{}).get('towns',{})
        supply[a]=Counter(); demand[a]=Counter(); balance[a]=Counter()
        for pid in ids:
            report=r.get(pid,{})
            stock=places[pid]['stockpiles']; target=report.get('targets',{})
            for g in GOODS:
                net=report.get('production',{}).get(g,0)-report.get('use',{}).get(g,0)
                balance[a][g]+=net
                supply[a][g]+=max(0,stock.get(g,0)-target.get(g,0))+max(0,net)*26
                demand[a][g]+=max(0,target.get(g,0)-stock.get(g,0))+max(0,-net)*26
        # Prioritize complementary long-run production and real reserve gaps.
        for g in GOODS:
            home=min(supply[a][g],demand[a][g])
            supply[a][g]-=home; demand[a][g]-=home
    for a,src in ports.items():
        if a not in due:
            continue
        land_times=None
        plan=plans.get(a)
        if not plan: continue
        p=places[src]; report=plan['assessment']['towns'].get(src,{})
        if not report: continue
        urgent = plan.get('emergency') or report.get('first',{}).get('Food',99)<=16 or p.get('hunger_weeks')
        port=naval.ready(p)
        port_weeks = 0 if port else catalog["Port"]["building_time_ticks"]
        portcost=0 if port else freight_value(costs(catalog['Port']),plan,prices)+freight_value({g.title():n for g,n in catalog['Port'].get('upkeep',{}).items()},plan,prices)*max(0,HORIZON-port_weeks)
        budget=max(0,houses[a].get('treasury',0)-plan.get('budget',{}).get('reserve',0))
        best=None
        for b,dst in ports.items():
            if a==b or not willing(a,b,houses,plans,wars): continue
            nr=plans[b]; out=Counter(); back=Counter()
            for g in GOODS:
                if supply[a][g] and demand[b][g] and customs.direct(p,places[dst],g,wars[None]) and value(nr,g,prices)>=value(plan,g,prices):
                    out[g]=min(supply[a][g],demand[b][g])
                if supply[b][g] and demand[a][g] and customs.direct(places[dst],p,g,wars[None]) and value(plan,g,prices)>=value(nr,g,prices):
                    back[g]=min(supply[b][g],demand[a][g])
            if urgent and not back["Food"]: continue
            # At least one direction must cover operating costs; count repeatable
            # throughput only over the 26-week forecast, not full stocks every week.
            qty=max(sum(out.values()),sum(back.values()))
            if qty<30: continue
            path=voyage(coast,src,dst,places,sc)
            if not path: continue
            eta=len(path)-1; duration=2*eta
            # Include likely first/last mile costs: proportion held/needed away from hub.
            local=sum(min(out[g],max(0,p['stockpiles'].get(g,0)-report.get('targets',{}).get(g,0))) for g in out)
            offshore=max(0,1-local/max(1,sum(out.values()))) if sum(out.values()) else 0
            if land_times is None:
                land_times=customs.market_times(places,graph,src,a,wars,entry_costs)
            land=dst in land_times
            land_eta=land_times.get(dst,HORIZON)
            for kind in reversed(naval.MERCHANTS):
                spec=naval.SHIPS[kind]; cap=spec['cargo']
                trips=max(0,(HORIZON-spec['weeks']-port_weeks)//duration)
                if not trips: continue
                # Payback uses conservatively recurring freight (26-week horizon).
                per_trip=min(cap,qty*duration/26)
                if per_trip<cap*.25: continue
                moved=per_trip*trips
                mount_savings=moved/3*value(plan,'Mounts',prices)*max(.25,1-.5*offshore)
                time_value=moved*.12*max(0,min(2,land_eta/max(1,eta)-1))*min(value(plan,'Food',prices),10)
                if not land: time_value+=moved*2
                cost=spec['gold']+freight_value(spec['materials'],plan,prices)+portcost+freight_value(spec['upkeep'],plan,prices)*(HORIZON-spec['weeks'])
                gain=mount_savings+time_value-cost
                # Consider future affordability, but do not actually order an unfundable hull.
                if gain<=0: continue
                if best is None or gain>best[0]:
                    best=(gain,dict(kind=kind,partner=b,target=dst,expected=round(per_trip,1),
                        food_import=bool(back["Food"]),gain=round(gain),cycle=duration,land_eta=land_eta,port=port))
        if best:
            report['maritime_plan']=best[1]
            report['maritime']=True
    from game.merchant_planner import domestic_investment
    domestic_investment(places,houses,plans,graph,coast,turn)

def commission(place,report,plan):
    m=report.get('maritime_plan')
    if not m or m.get('receiver_only') or m.get('existing_hull') or not naval.ready(place) or not safe(place) or naval.jobs(place):
        return False
    if naval.merchants(place):
        # A new hull requires sustained use and unmet forecast capacity.
        fleet=sum(naval.holds(place))
        busy=naval.physical_busy(db.caravans.snapshot())
        if busy[place['id']]<naval.merchants(place) or m['expected']<=fleet*.8: return False
    if naval.yard(place)['used']>=naval.yard(place)['limit']: return False
    h=db.houses.find_one({'name':place['house']})
    budget=h['treasury']-plan.get('budget',{}).get('reserve',0)
    if (plan.get('emergency') or report.get('first',{}).get('Food',99)<=16 or place.get('hunger_weeks')) and not m.get('food_import'): return False
    # Smaller ships are legitimate starting investments rather than a fixed largest-hull rule.
    for k in (m['kind'],*(x for x in reversed(naval.MERCHANTS) if naval.SHIPS[x]['cargo']<naval.SHIPS[m['kind']]['cargo'])):
        spec=naval.SHIPS[k]
        if m['expected']<.25*spec['cargo'] or budget<spec['gold']: continue
        stock=place['stockpiles']; reserve=report.get('targets',{})
        if any(stock.get(g,0)<reserve.get(g,0)+spec['upkeep'].get(g,0)*26+
               max(naval.first_bill(spec).get(g,0),spec['materials'].get(g,0)-max(0,report.get('production',{}).get(g,0)-report.get('use',{}).get(g,0))*(spec['weeks']-1))
               for g in spec['materials'].keys()|spec['upkeep'].keys()): continue
        try: naval.ship_order(place['id'],place['house'],k,False)
        except ValueError: continue
        from game.strategy import record
        record(plan,place['name']+' Ãƒâ€šÃ‚Â· Commission '+spec['name']+' for '+m['partner'])
        return True
    return False

def record_arrival(row,places,turn):
    # Actual delivered cargo only. Recheck ownership before domestic forwarding.
    n=row['amount']; port=row['destination']; g=row['resource']
    for pid,qty in row['ultimate'].items():
        if n<=0: break
        qty=min(n,qty); n-=qty
        if pid==port or places.get(pid,{}).get('house')!=row['receiver']: continue
        key='|'.join((port,pid,g))
        old=db.maritime_forward.find_one({'_id':key}) or {}
        db.maritime_forward.update_one({'_id':key},dict(port=port,target=pid,good=g,house=row['receiver'],
            amount=old.get('amount',0)+qty,expires=turn+26*WEEK),upsert=True)

def return_payment(item,qty,buyer,seller,turn,commit):
    if qty<=0: return 0
    h=db.houses.find_one({'name':buyer}); v=db.houses.find_one({'name':seller})
    if not h or not v: return 0
    council=db.strategies.find_one({'_id':h['id']}) or {}
    budget=terms.current_budget(h,council,turn)['available']
    unit=item['maritime_unit_price']; n=min(qty,max(0,budget)//unit)
    if n and commit:
        post_gold(h,-n*unit,'Bought maritime return '+item['resource']+' from '+seller,turn)
        post_gold(v,n*unit,'Sold maritime return '+item['resource']+' to '+buyer,turn)
    return n

def ensure_room(p,g,n):
    # Increase a hub's limit just enough for contracted/staged cargo, not shared capacity.
    limits=storehouse.policy(p)
    limits[g]=min(storehouse.capacity(p),max(limits.get(g,0),int(p['stockpiles'].get(g,0))+n))
    settings=dict(owner=p['house'],limits=limits,exports=storehouse.excess_rules(p))
    p['storage_policy']=settings
    db.province_details.update_one({'id':p['id']},{'storage_policy':settings})

def distribute(places,needs,spare,graph,sea,wars,rc,turn):
    for r in db.maritime_forward.snapshot():
        src,dst,g=r['port'],r['target'],r['good']
        if r['expires']<=turn or any(places.get(pid,{}).get('house')!=r['house'] for pid in (src,dst)):
            db.maritime_forward.delete_one({'_id':r['_id']}); continue
        # A previously arranged domestic shipment may already have fulfilled this need.
        n=min(r['amount'],needs.get(dst,{}).get(g,0),spare[src].get(g,0))
        if n<=0: continue
        path=road(places,graph,sea,src,dst,wars,rc)
        if not path or roundtrip.busy(dst,src,places): continue
        try:
            plan,_=roundtrip.launch(src,dst,places,path,[dict(resource=g,amount=n,maritime_forward=True)],spare,turn,force_land=True)
        except ValueError: continue
        qty=sum(x['amount'] for x in plan['cargo']); needs[dst][g]-=qty
        if r['amount']<=qty: db.maritime_forward.delete_one({'_id':r['_id']})
        else: db.maritime_forward.update_one({'_id':r['_id']},{'amount':r['amount']-qty})

def allocations(ids,hub,g,n,needs,places,graph,sea,wars,rc):
    data={}
    for pid in sorted(ids,key=lambda pid:(pid!=hub,places[pid]['stockpiles'].get(g,0))):
        if pid!=hub and not road(places,graph,sea,hub,pid,wars,rc): continue
        q=min(n,needs.get(pid,{}).get(g,0))
        if q: data[pid]=q; n-=q
        if n<=0: break
    return data

def reduce_needs(items,needs):
    for item in items:
        left=item['amount']; g=item['resource']
        for pid,n in item.get('ultimate',{}).items():
            used=min(left,n); left-=used
            needs[pid][g]=max(0,needs[pid].get(g,0)-used)

def review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,*,domestic=False):
    from game.merchant_fleets import ai_review
    ai_review(turn,places,houses,needs,spare,councils,budgets,graph,sea,active,domestic=domestic)
