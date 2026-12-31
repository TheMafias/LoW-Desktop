"""Rank contacts for one war without changing their own opinion or allegiance."""
from game import conflicts, war_offers
from game.storage import db
from game.world import get_house_relation


def pressure(needs, own, foes):
    required = max(1, needs.required["military"])
    shortage = max(0, 1-needs.available["military"]/required)
    outnumbered = max(0, 1-len(own)/len(foes))
    return min(1, .7*shortage + .3*outnumbered)


def priority(gain, urgency, opinion, grudge, traits, gap, *, ally=False,
             pact=False, introduced=False, discontent=0):
    # Gain already weights distance, expected help and unfilled requirements.
    temperament = (traits.get("courage",50)-traits.get("suspicion",50))/25
    return (min(25,gain)*2 + urgency*11 + opinion*.09 + grudge*.16
            + temperament + 10*ally + 16*pact + discontent*.12
            - (2*(1-urgency) if introduced else 0) - gap*.22)


def recruit(a, war, houses, plans, power, realm, needs, turn):
    from game import envoys
    c = war["target_house"]
    own, foes = conflicts.sides(a,c,war)
    direct = plans[a].get("views",{})
    known = {n for member in own for n in plans.get(member,{}).get("views",{})}
    urgency = pressure(needs,own,foes)
    # Under pressure consider the public vassal rolls of enemy lords too.
    rulers = {houses[n]["id"] for n in foes if n in houses}
    if urgency >= .2:
        known.update(n for n,h in houses.items() if h.get("overlord_id") in rulers)
    ranked = []
    for b in sorted(known.intersection(houses).difference(own,foes)):
        gain = needs.scores.get(b,0)
        if gain <= 0 or db.envoys.read(recipient=b):
            continue
        pact = envoys.binding(a,b,c)=="marriage"
        ally = get_house_relation(a,b)=="ally"
        if not pact and get_house_relation(b,c)=="ally":
            continue
        guest = plans[b]
        v = guest.get("views",{})
        grudge = max([0]+[-v.get(n,{}).get("opinion",0) for n in foes])
        discontent = 0
        if houses[b].get("overlord_id") in rulers:
            discontent = max(0,50-houses[b].get("warden_allegiance",50))
        gap = 0 if pact else -envoys.willingness(guest,a,c,
                    power[a]/max(1,power[c]),len(list(conflicts.participants(b))))
        from game.war_aims import interest
        stake=interest(b,a,c,guest,bound=pact)
        if not pact:
            gap=max(0,gap-stake)
        score = min(0,stake)*.55 + priority(gain,urgency,direct.get(b,{}).get("opinion",0),grudge,
                         plans[a].get("traits",{}),gap,ally=ally,pact=pact,
                         introduced=b not in direct,discontent=discontent)
        if score >= 8:
            ranked.append((score,b,pact,gap))
    for score,b,pact,gap in sorted(ranked,reverse=True):
        if not conflicts.can_invite(b,a,c,turn):
            continue
        details = dict(third=c,amount=0)
        if pact:
            return b,"call",details
        if gap:
            offer = war_offers.choose(houses[a],houses[b],houses[c],turn,plans[b],
                                      realm=realm,envoy=True,urgency=urgency,margin=-gap)
            if not offer and gap>3:
                continue
            details.update(offer)
        return b,"assist",details
