"""Personal ties persist through reign changes. Kinship supplies the starting value."""
from game.rules import clamp


def bond_key(a, b):
    return ":".join(sorted((a, b)))


def bond(f, a, b):
    x, y = f["people"][a], f["people"][b]
    if x["spouse"] == b:
        base = 22
    elif a in y["parents"] or b in x["parents"]:
        base = 14
    elif {a, b} == {"1", "5"}:
        base = -12
    elif set(x["parents"]) & set(y["parents"]):
        base = 8
    else:
        base = 0
    return f.get("bonds", {}).get(bond_key(a, b), base)


def adjust(f, a, b, amount):
    if a and b and a != b:
        f.setdefault("bonds", {})[bond_key(a, b)] = clamp(bond(f, a, b) + amount, -50, 50)


def reshuffle(f, previous, old_heir, new_heir):
    """A lost post or inheritance creates a grievance and a personal rivalry."""
    ruler = f["ruler"]
    for job, former in previous.items():
        replacement = f["offices"].get(job)
        if former != replacement and former not in f["offices"].values():
            adjust(f, ruler, former, -20)
            adjust(f, former, replacement, -20)
    if old_heir and old_heir != new_heir:
        adjust(f, ruler, old_heir, -40)
        adjust(f, old_heir, new_heir, -30)

