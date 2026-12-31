"""Shared AI commitment thresholds, measured against effective defending power."""
from game.storage import db

PROFILES = (("Timid",150),("Cautious",130),("Balanced",110),
            ("Aggressive",90),("Reckless",75))


def profile(traits):
    boldness = (3*traits.get("aggression",50)+2*traits.get("courage",50))//5
    return PROFILES[max(0,min(4,int(boldness//20)))]


def traits_for(owner):
    h = db.houses.find_one({"name":owner}) or {}
    plan = db.strategies.find_one({"_id":h.get("id")}) or {}
    return plan.get("traits",{})


def willing(attack,defense,traits):
    return attack>0 and attack*100+1e-8>=defense*profile(traits)[1]


def patience(traits):
    return 2+int(traits.get("patience",50)>=35)+int(traits.get("patience",50)>=70)
