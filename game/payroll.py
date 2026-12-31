"""Military reductions from planned economies and unpaid current wages."""
from math import ceil

from game.calendar import WEEK
from game.formations import roster
from game.orders import disband
from game.player import PLAYER_ID
from game.storage import db
from helpers.units_helper import load_all_units


def demobilize(house, budget, turn):
    """Return up to one company a month, leaving a core local guard."""
    if (house.get("owner_id") == PLAYER_ID or turn < house.get("last_drawdown", -4*WEEK)+4*WEEK
            or budget["wages"] <= budget["income"] or house["treasury"] >= budget.get("normal_reserve",budget["reserve"])
            or (not budget.get("arrears") and turn < house.get("last_payroll_tax_raise",-4*WEEK)+4*WEEK)):
        return 0
    name = house["name"]
    units = load_all_units()
    options = []
    for p in db.province_details.find({"house":name}):
        if p.get("occupation") or p.get("siege"):
            continue
        _, free = roster(p, name)
        guard = 300 if p["id"] == house.get("capital_province_id") else 200
        guard = max(guard,budget.get("guards",{}).get(p["id"],0))
        excess = sum(free.values()) - guard
        for uid, count in free.items():
            n = min(100, count, excess)
            if n > 0:
                options.append((units.get(uid, {}).get("weekly_wage",1)*n, p, uid, n))
    if not options:
        return 0
    _, town, uid, n = max(options, key=lambda x:x[0])
    disband(town, name, [(uid,None,n)])
    db.houses.update_one({"id":house["id"]}, {"last_drawdown":turn})
    return n


def desertions(house, force, shortfall, wages):
    """Up to 5% leave per missed payroll. Allocate across all postings by headcount."""
    total = sum(force.values())
    if not total or shortfall <= 0:
        return 0
    target = ceil(total*shortfall/(20*wages))
    name = house["name"]
    postings = []
    for p in db.province_details.snapshot():
        if p.get("house") != name and not any(g["owner_house"] == name for g in p.get("foreign_units", [])):
            continue
        armies, free = roster(p, name)
        for key, group in [(None,free)] + [(a["id"],a["force"]) for a in armies]:
            for uid,n in group.items():
                postings.append((n,p["id"],key,uid,None))
    for m in db.unit_movements.find({"owner_house":name,"status":"moving"}):
        postings.append((m["count"],None,None,m["unit_id"],m))
    # Cumulative rounding prevents small stacks escaping or multiplying losses.
    seen = lost = 0
    for count, pid, army, uid, movement in postings:
        seen += count
        n = seen*target//total - lost
        if not n:
            continue
        if movement:
            left = count-n
            db.unit_movements.update_one({"_id":movement["_id"]}, {
                "count":left, "status":"moving" if left else "deserted",
                "recruit_towns":movement.get("recruit_towns",[])[:left]})
        else:
            place = db.province_details.find_one({"id":pid})
            disband(place, name, [(uid,None,n)], army, desert=True)
        lost += n
    return lost


def funding_weeks(house, bill, taxes, transfers, agreements, turn):
    """Full paydays covered in the next ten weeks at the present troop strength."""
    from game.trade_terms import expiry
    cash = house["treasury"] - bill["arrears"]
    if cash < 0:
        return 0
    if not bill["wages"]:
        return 10
    for week in range(1, 11):
        day = turn + week*WEEK
        cash += taxes + transfers - bill["wages"]
        for d in agreements:
            if d["next_due"] <= day < expiry(d):
                if d["sender"] == house["name"]:
                    cash += d.get("gold", 0)
                if d["receiver"] == house["name"]:
                    cash -= d.get("gold", 0)
        if cash < 0:
            return week-1
    return 10


def defend_reserve(plan, towns, house):
    """Protect additional guard companies and a twenty-week payroll near hostile borders."""
    budget = plan["budget"]
    reports = plan["assessment"]["towns"]
    budget["normal_reserve"] = budget["reserve"]
    guards = {}
    for p in towns:
        g = reports[p["id"]]["guard"]
        if g["hostile"] or g["incoming"]:
            core = 300 if p.get("id") == house.get("capital_province_id") else 200
            guards[p["id"]] = max(core+100, g["target"])
    if guards:
        extra = max(0, 20*budget["wages"] + budget["arrears"] - budget["payroll_reserve"])
        budget["payroll_reserve"] += extra
        budget["reserve"] += extra
    budget["guards"] = guards


def review_payroll(house, plan, towns, turn, issue):
    """Try a stable town's taxes before releasing troops. Give the increase time to work."""
    budget = plan["budget"]
    pressure = (budget["wages"] > 0 and (budget["arrears"] or
                (budget["income"] < budget["wages"] and house["treasury"] < budget["reserve"])))
    budget["seek_sales"] = bool(pressure)
    if not pressure or turn < house.get("last_payroll_tax_raise", -13*WEEK)+13*WEEK:
        return False
    candidates = [p for p in towns if p.get("stability",0) >= 55 and not p.get("hunger_weeks")
                  and not p.get("occupation") and not p.get("siege") and p.get("tax_rate",25)<35]
    for town in sorted(candidates, key=lambda p:p.get("population",0), reverse=True):
        rate = min(35,town.get("tax_rate",25)+5)
        if issue(town,"set_tax_rate",tax_rate=rate):
            house["last_payroll_tax_raise"] = turn
            db.houses.update_one({"id":house["id"]},{"last_payroll_tax_raise":turn})
            return True
    return False
