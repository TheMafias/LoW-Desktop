"""Estimate stock exhaustion from the ledger and known deliveries."""
from collections import Counter,defaultdict
from math import ceil
from game.economy import wood_forecast, calculate_temperature
from game.provisions import farm_richness
from game.specialization import multiplier


def forecast(p,effects,flows,net,weather,shipments,obligations=None,lines=()):
    obligations=obligations or {}
    recurring=Counter()
    for good,label,amount in lines:
        if amount<0 and label.startswith(("Export to ","Caravan to ")):
            recurring[good]+=amount
    arriving=defaultdict(Counter)
    for trip in shipments:
        eta=max(1,trip.get("weeks_left",len(trip["path"])-1-trip["step"]))
        if eta>1 and not p.get("siege"):
            arriving[eta][trip["resource"]]+=trip["amount"]
    out={}
    stock=p.get("stockpiles",{})
    for k in sorted(net.keys()|stock.keys()|obligations.keys()):
        now=stock.get(k,0)
        costs=obligations.get(k,[])
        first=net.get(k,0)-(costs[0] if costs else 0)
        rate=recurring[k]+flows["local_net_production"].get(k,0)-flows.get("raid",{}).get(k,0)
        if k not in ("Food","Wood") and rate>=0 and first>=0 and not costs:
            continue
        amount=now+first
        if now<=0 and (first<0 or now<0 and rate<=0):
            out[k]=0
            continue
        if amount<=0 and first<0:
            out[k]=1
            continue
        if k == "Wood":
            logging = wood_forecast(p, effects, flows)
            current_heat = logging(calculate_temperature(p))[1]
        for week,temp in enumerate(weather,2):
            local=max(0,min(100,temp+p.get("base_temperature",50)-50))
            change=rate
            if k=="Food" and not p.get("siege"):
                base=effects["benefits"].get("food_production",0)*flows["labor"]["ratio"]*multiplier(p,k)
                base *= flows.get("operation",{}).get("Food",1)
                rich=farm_richness(p.get("base_food_richness",p.get("richness",{}).get(k,0)),local)
                change+=round(base*rich/100)-flows["production"].get(k,0)
            elif k=="Wood":
                output, heat = logging(local)
                change += output - flows["production"].get(k, 0) + current_heat - heat
            if week<=len(costs):
                change-=costs[week-1]
            amount+=change+arriving[week][k]
            if amount<=0 and change<0:
                out[k]=week
                break
        else:
            if rate<0:
                out[k]=len(weather)+1+ceil(max(0,amount)/-rate)
    return out


def severity(weeks):
    return "critical" if weeks<=1 else "warning" if weeks<=4 else "info"
