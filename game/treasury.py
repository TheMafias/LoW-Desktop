"""Gold transactions and a snapshot of which settlements paid each house."""
from datetime import date
from functools import lru_cache
from game.calendar import WEEK, date_for, day_label
from game.rules import clamp, get_int
from game.storage import db
from game.specialization import industrial_factor


def tax_due(province, base, steward):
    rate = clamp(get_int(province.get("tax_rate"), 25), 0, 100)
    from game.economy import unrest_loss
    return rate, round(max(0, base) * rate / 100 * (1 + steward / 100) *
                       (1-unrest_loss(province.get("stability",0))) * industrial_factor(province))


def taxable_base(province,trade,market):
    from game.economy import calculate_tax_base
    pid = province["id"]
    return (calculate_tax_base(province,trade)
            -market.get("money_costs",{}).get(pid,0)+market.get("money_transfers",{}).get(pid,0))


def installments(year):
    from game.calendar import EPOCH
    # Count payment dates, excluding the campaign's initial day.
    first = (date(year,1,1)-EPOCH).days
    last = (date(year,12,31)-EPOCH).days
    return last//WEEK-max(0,(first-1)//WEEK)


def weekly_tax(province,base,steward,year):
    rate,original = tax_due(province,base,steward)
    exact = original/(10*installments(year))+province.get("tax_carry",0)
    paid = int(exact+1e-10)
    return rate,paid,max(0,round(exact-paid,12))


@lru_cache(maxsize=256)
def period(turn):
    return date_for(turn).year


def save_books(books):
    """Flush each weekly journal once, preserving the order of its entries."""
    existing = {hid:book for hid,(previous,book) in books.items() if previous}
    if existing:
        db.gold_books.update_batch(existing, loaded=[books[hid][0] for hid in existing])
    for hid,(previous,book) in books.items():
        if not previous:
            db.gold_books.insert_one({"_id":hid,**book})


def post_gold(house, amount, label, turn=None, *, receipts=None, books=None, balances=None):
    """Update the balance and journal together, including inside a simulated week."""
    if not amount and receipts is None:
        return
    with db.transaction():
        if turn is None:
            turn = db.campaign.find_one({"_id": "info"})["turn"]
        year = period(turn)
        hid = house["id"]
        if books is not None and hid in books:
            previous,book = books[hid]
            entries = book["entries"]
        else:
            previous = db.gold_books.find_one({"_id":hid})
            book = dict(previous) if previous else {"entries":[]}
            entries = [row for row in book["entries"] if period(row["turn"]) >= year - 1]
        changes = {"treasury": house.get("treasury", 0) + amount}
        if receipts is not None:
            changes["last_income"] = amount
            prior = book.get("receipts",[]) if book.get("collected_year")==year else []
            totals = {row["pid"]:row for row in prior}
            for row in receipts:
                pid = row["pid"]
                totals[pid] = dict(row,paid=row["paid"]+totals.get(pid,{}).get("paid",0))
            book.update(collected_year=year,receipts=list(totals.values()))
        else:
            entries.insert(0, dict(turn=turn, year=year, label=label, amount=amount))
        book["entries"] = entries
        if books is None:
            save_books({hid:(previous,book)})
        else:
            books[hid] = previous,book
        if balances is None:
            db.houses.update_one({"id": house["id"]}, changes)
        else:
            balances.setdefault(house["_id"],{}).update(changes)
        house.update(changes)


# Balances in older saves use hundredths of a gold piece.
SOLDIER_WEEKS = 100


def wage_points(force):
    from helpers.units_helper import load_all_units
    units = load_all_units()
    return sum(count * units.get(uid, {}).get("weekly_wage", 1) for uid, count in force.items())


def payroll(house, forces):
    # Pool all deployments before rounding. Settle any old fractional carry once.
    arrears, carry = divmod(house.get("wage_balance", 0), SOLDIER_WEEKS)
    points = wage_points(forces.get(house["name"], {}))
    wages = (points + carry + SOLDIER_WEEKS - 1) // SOLDIER_WEEKS
    return dict(wages=wages, due=wages + arrears, arrears=arrears)


def pay_soldiers(house, forces, turn, *, books=None, balances=None):
    bill = payroll(house, forces)
    paid = min(bill["due"], max(0, house.get("treasury", 0)))
    balance = (bill["due"] - paid)*SOLDIER_WEEKS
    with db.transaction():
        post_gold(house, -paid, "Soldier wages", turn, books=books, balances=balances)
        if balance != house.get("wage_balance", 0):
            if balances is None:
                db.houses.update_one({"id":house["id"]}, {"wage_balance":balance})
            else:
                balances.setdefault(house["_id"],{})["wage_balance"]=balance
            house["wage_balance"] = balance
    return paid


def statement(houses, estimates, info):
    turn = info["turn"]
    year = period(turn)
    entries = []
    taxes = {}
    unitemized = 0
    partial = period(info.get("gold_since", turn)) == year and info.get("gold_since", turn) > 0
    legacy_receipts = False
    for house in houses:
        book = db.gold_books.find_one({"_id": house["id"]}) or {}
        # Older books kept the latest receipt under a year * 12 + month key.
        collected = book.get("collected_year")
        if collected is None and "collected" in book:
            collected = (book["collected"] - 1) // 12
            legacy_receipts |= collected == year
        if collected == year:
            for receipt in book["receipts"]:
                pid = receipt["pid"]
                taxes[pid] = dict(receipt,paid=receipt["paid"]+taxes.get(pid,{}).get("paid",0))
        elif partial:
            unitemized += house.get("last_income", 0)
        for row in book.get("entries", []):
            if year - 1 <= period(row["turn"]) <= year:
                entries.append(dict(row, year=period(row["turn"]), date=day_label(row["turn"]), house=house["name"]))

    rows = []
    for item in estimates:
        receipt = taxes.pop(item["pid"], None)
        rows.append(dict(item, paid=receipt["paid"] if receipt else None))
    # A captured province still belongs on the former owner's receipt.
    for receipt in taxes.values():
        rows.append(dict(receipt, rate=None, estimate=None))
    entries.sort(key=lambda row: row["turn"], reverse=True)
    current = [row for row in entries if row["year"] == year]
    paid = sum(row["paid"] or 0 for row in rows) + unitemized
    other = sum(max(0, row["amount"]) for row in current)
    spent = sum(max(0, -row["amount"]) for row in current)
    next_collection = day_label(turn+WEEK)
    from game.conflicts import forces
    troops = forces()
    bills = [payroll(h, troops) for h in houses]
    return dict(payrolls={h["name"]:b for h,b in zip(houses,bills)}, wages=sum(b["wages"] for b in bills),
                arrears=sum(b["arrears"] for b in bills), due=sum(b["due"] for b in bills),
                year=year, next_collection=next_collection, rows=rows, paid=paid,
                estimate=sum(row["estimate"] for row in estimates), other=other,
                spent=spent, net=paid + other - spent, current=current, partial=partial or legacy_receipts,
                unitemized=unitemized, previous=[row for row in entries if row["year"] < year])
