"""Coast polygons share the actual land boundary. Offshore cells bridge adjacent bays."""
from collections import Counter, defaultdict, deque
import json
import math
from pathlib import Path
import random

from game.storage import db
from game.calendar import WEEK

RULES=json.loads((Path(__file__).resolve().parents[1]/"json-data"/"maritime.json").read_text())


def chart(world,seed):
    owners=defaultdict(list)
    for p in world.get("provinces",[]):
        for edge in p["edgeIds"]:
            owners[edge].append(p["id"])
    vertices={v["id"]:dict(x=v["x"],y=v["y"]) for v in world.get("vertices",[])}
    adj=defaultdict(dict)
    for edge in world.get("edges",[]):
        ids=edge["vertexIds"]
        if len(owners[edge["id"]])==1:
            for a,b in zip(ids,ids[1:]):
                adj[a][b]=adj[b][a]=owners[edge["id"]][0]
    if not adj:
        return []
    # Follow the exterior loop only. The game does not generate inland waterways.
    start=min(adj,key=lambda i:vertices[i]["x"])
    here=start
    prev=None
    segments=[]
    for _ in range(len(adj)):
        nxt=next((k for k in adj[here] if k!=prev),None)
        if not nxt:
            return []
        segments.append((adj[here][nxt],vertices[here],vertices[nxt]))
        prev,here=here,nxt
        if here==start:
            break
    groups=[]
    for pid,a,b in segments:
        if not groups or groups[-1][0]!=pid:
            groups.append((pid,[a]))
        groups[-1][1].append(b)
    if len(groups)>1 and groups[0][0]==groups[-1][0]:
        groups[0][1][:0]=groups.pop()[1][:-1]
    def angle(p):
        return math.atan2(p["y"]-.5,p["x"]-.5)
    def radial(a,r):
        return dict(x=.5+r*math.cos(a),y=.5+r*math.sin(a))
    def turn(a,b):
        return (b-a+math.pi)%math.tau-math.pi
    def radius(p):
        return math.hypot(p["x"]-.5,p["y"]-.5)

    # Pick headlands close to evenly spaced bearings. Never split a town's shore.
    angles=[angle(path[0]) for pid,path in groups]
    winding=1 if sum(turn(angles[i-1],a) for i,a in enumerate(angles))>0 else -1
    n=min(len(groups),max(3,RULES["bays"]))
    m=min(n,max(3,RULES["offshore"]))
    cuts=[0]
    for i in range(1,n):
        goal=angles[0]+winding*math.tau*i/n
        cuts.append(min(range(cuts[-1]+1,len(groups)-n+i+1),
                        key=lambda k:abs(turn(goal,angles[k]))-.55*radius(groups[k][1][0])))
    cuts.append(len(groups))
    shores=[groups[a:b] for a,b in zip(cuts,cuts[1:])]
    peaks=[(angle(a),radius(a)) for _,a,_ in segments]
    def shelf(a):
        # A smooth envelope around long promontories keeps the sea clear of land.
        base=.53+.014*math.sin(5*a)+.009*math.sin(11*a+1)+.004*math.sin(21*a)
        return max(base,max(r+.055-.62*abs(turn(a,b)) for b,r in peaks))

    def curve(a,b,i):
        # Adjacent polygons reuse these very same points in reverse order.
        dx,dy=b["x"]-a["x"],b["y"]-a["y"]
        result=[a]
        for k in range(1,10):
            t=k/10
            bend=math.sin(math.pi*t)*(.18*math.sin(7*i+1)+.065*math.sin(8*t+i))
            result.append(dict(x=a["x"]+dx*t-dy*bend,y=a["y"]+dy*t+dx*bend))
        return result+[b]

    # Sample the shared shelf once. Stagger offshore junctions between bay edges.
    step=16
    count=step*n
    bearings=[]
    for i,k in enumerate(cuts[:-1]):
        ideal=angles[0]+winding*math.tau*i/n
        bearings.append(ideal+.6*turn(ideal,angles[k])+.04*math.sin(i*2.4))
    bearings.append(bearings[0]+winding*math.tau)
    rim,outer=[],[]
    for i in range(count):
        j,t=divmod(i,step)
        a=bearings[j]+(bearings[j+1]-bearings[j])*t/step
        r=shelf(a)
        rim.append(radial(a,r))
        outer.append(radial(a+.034*math.sin(7*a),r+.103+.019*math.sin(4*a+1)))
    def side(a,b,p):
        return (b["x"]-a["x"])*(p["y"]-a["y"])-(b["y"]-a["y"])*(p["x"]-a["x"])

    def boundary(i,shore):
        # In a narrow inlet the direct arc can cut across a headland. Bend
        # around it, keeping the exact town boundary as the first vertex.
        a,b=shore[0][1][0],rim[i*step]
        dx,dy=b["x"]-a["x"],b["y"]-a["y"]
        def clear(path):
            for u,v in zip(path,path[1:]):
                for _,x,y in segments:
                    if (side(u,v,x)*side(u,v,y)<0 and side(x,y,u)*side(x,y,v)<0):
                        return False
            return True
        direct=curve(a,b,i)
        if clear(direct):
            return direct
        for depth in (.22,.4,.6):
            for amount in (.15,-.15,.3,-.3,.45,-.45,.6,-.6):
                pivot=dict(x=a["x"]+depth*dx-amount*dy,y=a["y"]+depth*dy+amount*dx)
                candidate=[a]+curve(pivot,b,i)
                if clear(candidate):
                    return candidate
        return direct
    inner=[boundary(i,shore) for i,shore in enumerate(shores)]
    breaks=[round((i+.34)*count/m) for i in range(m)]
    deep=[curve(rim[k],outer[k],i+10) for i,k in enumerate(breaks)]
    rng=random.Random(seed)
    rows=[]
    names={p["id"]:p["name"] for p in db.province_details.find()}
    def bay(i): return f"sea-bay-{i%n}"
    def sea(i): return f"sea-deep-{i%m}"
    def mid(a,b):
        return dict(x=(a["x"]+b["x"])/2,y=(a["y"]+b["y"])/2)
    def add(key,name,homes,polygon,edges,center):
        rows.append(dict(id=key,name=name,home=homes[0] if homes else None,homes=homes,
                         polygon=polygon,neighbors=sorted(set(edges)-{key}),point=center,
                         richness=rng.randint(0,100),food=RULES["reserve"],catch=0))
    offshore=[[] for _ in shores]
    for i,left in enumerate(breaks):
        right=breaks[i+1] if i+1<m else breaks[0]+count
        adjacent={k%count//step for k in range(left,right)}
        for j in adjacent:
            offshore[j].append(sea(i))
        points=((rim+rim)[left:right]+deep[(i+1)%m][:-1]+
                (outer+outer)[left+1:right+1][::-1]+deep[i][:0:-1])
        k=(left+right)//2%count
        add(sea(i),f"Open Sea {i+1}",[],points,
            [sea(i-1),sea(i+1)]+[bay(j) for j in adjacent],mid(rim[k],outer[k]))
    for i,shore in enumerate(shores):
        homes=[pid for pid,path in shore]
        beach=[p for pid,path in shore for p in path[:-1]]
        points=(beach+inner[(i+1)%n][:-1]+(rim+rim)[i*step+1:(i+1)*step+1][::-1]+inner[i][:0:-1])
        tip=rim[i*step+step//2]
        coast=min(beach,key=lambda p:abs(turn(angle(tip),angle(p))))
        name=names.get(homes[0],homes[0])
        add(bay(i),name if name.lower().endswith("bay") else name+" Bay",homes,points,
            [bay(i-1),bay(i+1)]+offshore[i],mid(coast,tip))
    return rows


def sea_center(poly):
    # Area centroid, independent of coastline vertex density.
    xy=[(p["x"],p["y"]) for p in poly]
    edges=list(zip(xy,xy[1:]+xy[:1]))
    area=cx=cy=0
    for (x,y),(u,v) in edges:
        cross=x*v-u*y
        area+=cross
        cx+=(x+u)*cross
        cy+=(y+v)*cross
    if not area:
        return poly[0]
    cx/=3*area
    cy/=3*area
    # A crescent's centroid can be on land. Use an interior span instead.
    def spans(level):
        hits=sorted(x+(level-y)*(u-x)/(v-y) for (x,y),(u,v) in edges
                    if (y>level)!=(v>level))
        return zip(hits[::2],hits[1::2])
    if not any(a<cx<b for a,b in spans(cy)):
        levels=sorted({y for x,y in xy})
        _,cx,cy=max((b-a,(a+b)/2,h) for lo,hi in zip(levels,levels[1:])
                    for h in [(lo+hi)/2] for a,b in spans(h))
    return dict(x=cx,y=cy)


def prepare_chart(state,links=()):
    nodes=state["nodes"]
    shores={pid:[sid] for pid,sid in state["ports"].items()}
    for sid,node in nodes.items():
        for pid in node["homes"]:
            if pid in shores and sid not in shores[pid]:
                shores[pid].append(sid)
    for pid,sid in links:
        if pid in shores and sid in nodes and sid not in shores[pid]:
            shores[pid].append(sid)
    state["access"]=shores
    for node in nodes.values():
        node["point"]=sea_center(node["polygon"])
        node["homes"]=list(node["homes"])
    for pid,seas in shores.items():
        for sid in seas:
            node=nodes[sid]
            if pid not in node["homes"]:
                node["homes"].append(pid)
            if not node.get("home"):
                node["home"]=pid


def access(state,pid):
    # Primary berth first for equal-length routes. A vessel at sea has one start.
    return tuple(state.get("access",{}).get(pid, (state.get("ports",{}).get(pid,pid),)))


def to_port(state,routes,pid):
    return min((routes[s] for s in access(state,pid) if s in routes),key=len,default=None)


def route(coast,origin,target,blocked=()):
    routes=paths(coast.nodes,access(coast.state,origin),blocked)
    return to_port(coast.state,routes,target)


def paths(nodes,start,blocked=()):
    starts=(start,) if isinstance(start,str) else start
    found={s:[s] for s in starts if s in nodes and s not in blocked}
    queue=deque(found)
    while queue:
        key=queue.popleft()
        for neighbor in nodes[key]["neighbors"]:
            if neighbor not in blocked and neighbor not in found:
                found[neighbor]=found[key]+[neighbor]
                queue.append(neighbor)
    return found


def chart_snapshot():
    return next((r for r in db.maritime.snapshot() if r["_id"]=="ocean"), {})


def get():
    state = chart_snapshot()
    if not state:
        return {}
    # Navigation mutates ships and fisheries, never polygon geometry or links.
    return dict(state, nodes={k:dict(n) for k,n in state.get("nodes",{}).items()},
                boats=[dict(b) for b in state.get("boats",())],
                fleets=[dict(f) for f in state.get("fleets",())])


def initialize():
    from game.naval import perimeter
    previous=get()
    if previous.get("chart_version")==2:
        if "access" not in previous:
            links=[]
            if "sea-0" in previous["nodes"]:
                from game.two_mass import shore_links
                links=shore_links()
            elif "sea-0-0" in previous["nodes"]:
                from game.sound import geography
                shores=geography()[1]["access"]
                links=((p,s) for p,seas in shores.items() for s in seas)
            prepare_chart(previous,links)
            save(previous)
        return
    world=db.map_data.find_one({"name":"map"}) or {}
    rows=chart(world,(db.campaign.find_one() or {}).get("weather_seed",0))
    if not rows:
        return
    nodes={node["id"]:node for node in rows}
    ports={pid:s["id"] for s in rows for pid in s["homes"]}
    def nearest(point,options):
        return min(options,key=lambda k:sum((point[d]-nodes[k]["point"][d])**2 for d in ("x","y")))
    old_nodes=previous.get("nodes",{})
    deep=[k for k,s in nodes.items() if not s["homes"]]
    mapping={}
    merged=defaultdict(list)
    for key,node in old_nodes.items():
        dest=ports.get(node.get("home")) or nearest(node["point"],deep)
        mapping[key]=dest
        merged[dest].append(node)
    for key,parts in merged.items():
        for field in ("richness","food"):
            nodes[key][field]=round(sum(p[field] for p in parts)/len(parts),2)
        for field in ("active","catch"):
            nodes[key][field]=sum(p.get(field,0) for p in parts)
    state=dict(_id="ocean",chart_version=2,nodes=nodes,ports=ports,
               boats=previous.get("boats",[]),fleets=previous.get("fleets",[]))
    for item in state["boats"]+state["fleets"]:
        for field in ("position","target","manual"):
            value=item.get(field)
            item[field]=mapping.get(value,value)
    for t in db.caravans.find():
        if not t.get("ships"):
            continue
        a,b=t["origin"],t["destination"]
        target=ports.get(b)
        if target not in nodes:
            continue
        old=t["path"][t["step"]]
        if old==a:
            pos=ports.get(a)
        elif old in mapping:
            pos=mapping[old]
        elif old in nodes:
            pos=old
        else:
            p=perimeter(float(old.split("-")[-1])+.5,.54)
            pos=nearest(p,nodes)
        if pos in nodes:
            path=[a]+paths(nodes,pos)[target]+[b]
            db.caravans.update_one({"_id":t["_id"]},dict(path=path,step=int(old!=a)))
    prepare_chart(state)
    synchronize(state,{p["id"]:p for p in db.province_details.find()})
    db.maritime.update_one({"_id":"ocean"},state,upsert=True)

def save(state):
    db.maritime.update_one({"_id":"ocean"},state)


def guards(state,owner,escort=0):
    """An equal escort can cross, just as under the old port patrol rule."""
    from game.world import military_relation
    blocked=defaultdict(list)
    for fleet in state.get("fleets",[]):
        if not fleet["blockade"] or fleet["owner"]==owner or fleet["count"]<=escort:
            continue
        if military_relation(fleet["owner"],owner) not in ("ally","vassal"):
            blocked[fleet["position"]].append(fleet["owner"])
    return blocked


def known_guards(coast,owner,escort=0,encounter=()):
    """Planning sees charted fleets and any blockade just encountered en route."""
    blocks=guards(coast.state,owner,escort)
    if not blocks:
        return blocks
    from game.visibility import Intelligence
    from game.world import build_province_adjacency, simulation_map
    if not hasattr(coast,"_intel"):
        coast._intel=Intelligence.current(build_province_adjacency(simulation_map()))
        coast._intel.coast=coast
    visible=coast._intel.view(owner)[0]
    return {pid:owners for pid,owners in blocks.items() if pid in visible or pid in encounter}


def obstructed(blockers,owner,turn):
    from game.warnings import offense
    for actor in set(blockers):
        offense(owner,actor,"blockade",turn)


def regeneration(node):
    return RULES["regeneration"]*node["richness"]/100


def synchronize(state,places):
    for kind,field in (("fish","boats"),("war","fleets")):
        items=state[field]
        for p in places.values():
            home=p["id"]
            if home not in state["ports"]:
                continue
            n=p.get("fleet",{}).get(kind,0)
            owned=[x for x in items if x["home"]==home]
            wanted=n if kind=="fish" else int(n>0)
            for x in sorted(owned,key=lambda x:x["position"]!=home)[:max(0,len(owned)-wanted)]:
                items.remove(x)
            for x in owned:
                if x["owner"]!=p["house"]:
                    x.update(owner=p["house"],target=home if kind=="war" else None,manual=None,blockade=False,
                             activity="Docked" if x["position"]==home else "Returning")
                if kind=="war":
                    x["count"]=n
            for i in range(len(owned),wanted):
                import secrets
                items.append(dict(id=secrets.token_hex(8),kind=kind,home=home,position=home,owner=p["house"],
                                  count=1 if kind=="fish" else n,cargo=0,activity="Docked",
                                  target=None,manual=None,blockade=False))


def command(home,owner,key,action,dest):
    state=get()
    item=next((b for b in state["boats"]+state["fleets"] if b["home"]==home and b["id"]==key),None)
    port=db.province_details.find_one({"id":home,"house":owner})
    if not item or item["owner"]!=owner or not port or not port.get("fleet",{}).get(item["kind"]):
        raise ValueError("Review this port's fleet.")
    war=item["kind"]=="war"
    if action=="blockade" and war and item["position"]!=home and item["target"]==item["position"]:
        item.update(blockade=True,activity="Blockading")
    elif action=="auto" and not war:
        item.update(manual=None,target=None)
    elif action=="home" and war:
        item.update(target=home,blockade=False,activity="Docked" if item["position"]==home else "Returning")
    elif action=="move" and dest in state["nodes"]:
        item.update(manual=dest,target=dest,blockade=False)
        if item["activity"]!="Returning" or war:
            item["activity"]=("On station" if war else "Fishing") if item["position"]==dest else "Travelling"
    else:
        raise ValueError("Select a sea province or wait for the fleet to arrive.")
    save(state)
    return "Fleet orders updated." if war else "Fishing assignment updated."


def best(nodes,outbound,inbound,competition,space):
    """Compare complete trips, including expected waiting for the other boats."""
    speed=RULES["speed"]
    best_rate,choice=0,None
    for key,path in outbound.items():
        if key not in inbound:
            continue
        node=nodes[key]
        sailing=math.ceil((len(path)-1)/speed)
        back=math.ceil(len(inbound[key])/speed)
        rivals=competition[key]
        regen=regeneration(node)
        stock=max(0,min(RULES["reserve"],node["food"]+sailing*(regen-rivals*RULES["catch"])))
        # A dry ground with no renewal is unsuitable for an automatic full load.
        deficit=max(0,space*(1+rivals)-stock)
        if deficit and not regen:
            continue
        work=max(math.ceil(space/RULES["catch"]),math.ceil(deficit/regen) if deficit else 0)
        rate=space/(sailing+work+back)
        score=(rate,regen/(1+rivals),stock,-rivals,key)
        if not choice or score>choice:
            choice=score
            best_rate=rate
    return best_rate,choice[-1] if choice else None


def harvest(node,boats):
    # Water-fill small holds first, then divide what remains among the other boats.
    node["catch"]=0
    for i,boat in enumerate(sorted(boats,key=lambda b:-b["cargo"])):
        take=min(RULES["catch"],RULES["cargo"]-boat["cargo"],node["food"]/(len(boats)-i))
        node["food"]=max(0,node["food"]-take)
        node["catch"]+=take
        boat["cargo"]+=take
        if boat["cargo"]>=RULES["cargo"]:
            boat["activity"]="Returning"


def navigate(state,places,commit=False):
    from game.storage import tick_cache
    nodes=state["nodes"]
    # Only topology and blocked nodes affect BFS. Preserve neighbor order for ties.
    topology = tuple((k, tuple(node["neighbors"])) for k,node in nodes.items())
    paths_by_start = tick_cache("ocean_paths").setdefault(topology, {})
    def routes_from(start, blocked=()):
        key = start, frozenset(blocked)
        if key not in paths_by_start:
            paths_by_start[key] = paths(nodes, start, blocked)
        return paths_by_start[key]

    turn=db.campaign.find_one()["turn"]+WEEK
    for node in nodes.values():
        node["food"]=min(RULES["reserve"],node["food"]+regeneration(node))
    speed=RULES["speed"]
    for f in state["fleets"]:
        home=f["home"]
        pos=f["position"]
        goal=f["target"]
        if not goal or f["blockade"] or pos==goal:
            continue
        options=routes_from(access(state,home) if pos==home else pos)
        path=to_port(state,options,goal)
        if not path:
            continue
        path=([home] if pos==home else [])+path+([home] if goal==home else [])
        f["position"]=path[min(speed,len(path)-1)]
        if goal==f["position"]:
            f["activity"]="Docked" if goal==home else "On station"
    competition=Counter(b["target"] for b in state["boats"] if b["activity"]!="Returning")
    fishing=defaultdict(list)
    deliveries=Counter()
    routes={}
    for b in state["boats"]:
        home=b["home"]
        coast=state["ports"][home]
        pos=b["position"]
        owner=b["owner"]
        if home not in routes:
            escort=sum(f["count"] for f in state["fleets"] if f["position"]==home)
            blocks=guards(state,owner,escort)
            routes[home]=(blocks,routes_from(access(state,home),blocks))
        blocks,inbound=routes[home]
        if pos in blocks or not inbound:
            if commit:
                obstructed(blocks.get(pos,blocks.get(coast,[])),owner,turn)
            b["blocked"]=True
            continue
        b["blocked"]=False
        if b["activity"]=="Returning" or b["cargo"]>=RULES["cargo"]:
            if pos not in inbound:
                b["blocked"]=True
                continue
            path=inbound[pos][::-1]+[home]
            if len(path)<=speed+1 and not places[home].get("siege"):
                deliveries[home]+=b["cargo"]
                b.update(position=home,activity="Docked",target=b["manual"],cargo=0)
                competition[b["target"]]+=1
            else:
                b["position"]=path[min(speed,len(path)-2)]
            continue
        if pos==home and (places[home].get("siege") or places[home].get("occupation")):
            continue
        outbound=routes_from(pos,blocks) if pos!=home else {k:[home]+p for k,p in inbound.items()}
        target=b["manual"] or b["target"]
        if not b["manual"] and (target not in outbound or pos==target and
                nodes[pos]["food"]<min(RULES["catch"],RULES["cargo"]-b["cargo"])*competition[pos]):
            competition[b["target"]]-=1
            _,target=best(nodes,outbound,inbound,competition,RULES["cargo"]-b["cargo"])
            competition[target]+=1
        b["target"]=target
        if target not in outbound:
            if commit and target in blocks:
                obstructed(blocks[target],owner,turn)
            b["blocked"]=True
            continue
        if pos!=target:
            route=outbound[target]
            b.update(position=route[min(speed,len(route)-1)],activity="Travelling")
        else:
            fishing[pos].append(b)
            b["activity"]="Fishing"
    for key,node in nodes.items():
        harvest(node,fishing[key])
        node["active"]=len(fishing[key])
    return deliveries


def tick(places,commit):
    state=get()
    if not state:
        return {}
    synchronize(state,places)
    if not state["boats"] and not state["fleets"] and not commit:
        return {}
    result=navigate(state,places,commit)
    if commit:
        save(state)
    return result
