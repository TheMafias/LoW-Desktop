"""Weekly industrial capacity, recovery purchases and project reserves."""
from collections import Counter
from math import ceil

from game.economy import normalize_resource_key
from game.specialization import multiplier

SUPPLIERS = {"Planks":"sawmill", "Slabs":"stonemill", "Metal":"forge", "Tools":"smith"}


SUPPLIER_GOODS = {kind:g for g,kind in SUPPLIERS.items()}


def income(report):
    net = Counter(report["production"])
    net.subtract(report["use"])
    net.subtract(report.get("exports", {}))
    net.update(report.get("contracted", {}))
    for g,route in report.get("supply_routes", {}).items():
        net[g] += route["rate"]
    return net


def upkeep_gap(report, building, prior, projected=None, *, relief=False):
    """Check new costs against sustainable supply or a half-year raw reserve."""
    net = projected.copy() if projected is not None else income(report)
    for key,n in building.get("upkeep", {}).items():
        good = normalize_resource_key(key)
        increase = n-prior.get("upkeep", {}).get(key,0)
        if relief and building["class"] == "port" and not prior and good == "Food":
            continue
        if increase <= 0 or (building["class"]=="barracks" and good=="Metal"):
            continue
        if good in ("Food","Wood","Mounts") and good in report.get("seasonal", {}):
            weeks = report["seasonal"][good]
            if weeks:
                net[good] += sum(weeks)/len(weeks)-report["production"].get(good,0)+report["use"].get(good,0)
        if net[good] < increase:
            from game.planning import costs
            free = (report["stock"].get(good,0)-costs(building).get(good,0)
                    -report.get("committed",{}).get(good,0)-report.get("pledged",{}).get(good,0))
            if good in SUPPLIERS:
                weeks = report.get("risk_weeks")
                supplier = SUPPLIERS[good]
                recovery = (report.get("recovery")==supplier or report.get("active_recovery")==supplier
                            or report.get("industrial_gaps",{}).get(good) and report.get("feed_gaps")
                            or report.get("purchases",{}).get(good,{}).get("rate",0)>=increase-net[good])
                if not weeks or not recovery or free<weeks*(increase-net[good]):
                    return good
            elif free<26*(increase-net[good]):
                return good
    return None


def prepare(place, report, catalog, previous=None):
    from game.planning import costs, INPUT
    from game.economy import normalize_building_states
    stock,net = Counter(report["stock"]),income(report)
    states = normalize_building_states(place)
    current = {catalog[j["name"]]["class"]:catalog[j["name"]] for j in states
               if j["name"] in catalog and j["status"] not in ("dismantling","construction")}
    active = {catalog[j["name"]]["class"] for j in states
              if j["name"] in catalog and j["status"] in ("upgrading","construction")}
    targets = report["targets"]
    # Continue protecting construction stock after work begins.
    running = next((catalog[j["name"]]["class"] for j in states
                    if j["status"] in ("upgrading","construction") and j.get("priority")!="Paused"
                    and j["name"] in catalog and catalog[j["name"]]["class"] in SUPPLIER_GOODS),None)
    if running and report.get("committed"):
        report["active_recovery"] = running
        report["recovery_bill"] = report["committed"].copy()
        report["industrial_reserve"] = report["committed"].copy()
        for good,n in report["committed"].items():
            targets[good] = max(targets.get(good,0),n)
    # A proposed upgrade can require a supplier before the town has a deficit.
    from game.industrial_growth import forecast
    upcoming = forecast(report,previous or {},catalog,current)
    for g,name in (previous or {}).get("expansion_needs",{}).items():
        if name not in catalog or g not in SUPPLIERS:
            continue
        b = catalog[name]
        prior = current.get(b["class"],{})
        if b["tier"]==prior.get("tier",0)+1 and b["class"] not in active:
            upcoming[g] = max(upcoming[g],b["upkeep"].get(g.lower(),0)-prior.get("upkeep",{}).get(g.lower(),0))
    gaps = {}
    for good,kind in SUPPLIERS.items():
        # A capacity shortfall must be distinguished from an idle mill missing input.
        gap = ceil(upcoming[good]-net[good])
        if gap <= 0 or (not upcoming[good] and stock[good] >= max(26*gap,targets.get(good,0))):
            continue
        gaps[good] = gap
        targets[good] = max(targets.get(good,0),8*gap)
    report["industrial_gaps"] = gaps
    choices = []
    for good,gap in gaps.items():
        kind = SUPPLIERS[good]
        if kind in active:
            continue
        prior = current.get(kind,{})
        tier = prior.get("tier",0)+1
        b = next((x for x in catalog.values() if x["class"]==kind and x["tier"]==tier),None)
        benefits = prior.get("benefits",{})
        cap = next((n for k,n in benefits.items() if k.startswith("max_")),0)
        rate = next((n for k,n in benefits.items() if k.endswith("_rate")),0)
        possible = int(int(cap*multiplier(place,good))*rate)
        required = report["production"].get(good,0)+gap
        raw = INPUT[kind]
        if possible >= required:
            # Existing capacity can recover after the missing input is delivered.
            if rate:
                short = ceil(required/rate)-max(0,net[raw]+sum(
                    j["used"] for j in report.get("processing",[]) if j["source"]==raw))
                if short>0:
                    report.setdefault("feed_gaps",{})[raw] = short
                    targets[raw] = max(targets.get(raw,0),4*short)
            continue
        if not b:
            continue
        bill = costs(b)
        reserve = {g:ceil(n+max(0,-net[g])*b["building_time_ticks"]+
                          report.get("pledged",{}).get(g,0)) for g,n in bill.items()}
        shortfall = sum(max(0,n-stock[g]) for g,n in reserve.items())
        # Prefer a feasible expansion when two goods are blocking one another.
        workers = report.get("jobs",0)+b["workforce_required"]-prior.get("workforce_required",0)
        constrained = workers>report.get("workers",0) or stock[raw]<10
        choices.append((constrained,shortfall>0,stock[good]/gap,shortfall,-gap,kind,bill,reserve))
    if choices and not report.get("recovery_bill"):
        _,_,_,_,_,kind,bill,reserve = min(choices)
        report["recovery"] = kind
        if upcoming[SUPPLIER_GOODS[kind]]:
            g = SUPPLIER_GOODS[kind]
            if g in (previous or {}).get("expansion_needs",{}):
                report.setdefault("expansion_needs",{})[g] = previous["expansion_needs"][g]
        report["recovery_bill"] = bill
        report["industrial_reserve"] = reserve
        for g,n in reserve.items():
            targets[g] = max(targets.get(g,0),n)


def protects_project(report, kind, bill, stock):
    if kind == report.get("recovery"):
        return False
    return any(bill.get(g,0)>0 and stock.get(g,0)-bill[g]<n
               for g,n in report.get("industrial_reserve",{}).items())


def purchase(report, good):
    if good in report.get("recovery_bill",{}):
        return "Industrial construction"
    if good in report.get("industrial_gaps",{}) or good in report.get("feed_gaps",{}):
        return "Industrial supply"
    return ""
