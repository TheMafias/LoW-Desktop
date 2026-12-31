"""Caller-specific estimates for one front. Rebuilt with each council snapshot."""
from collections import Counter
from game import conflicts, front_power, naval
from game.storage import db

# Ignore marginal gains below one weighted point out of a hundred.
MIN_GAIN = 1
WEIGHTS = dict(military=35, economic=12, food=18, naval=12, logistics=13, strategic=10)


def priority(required, available, expected):
    # Only credit the portion that fills an outstanding shortfall.
    value = 0
    for kind, weight in WEIGHTS.items():
        target = required.get(kind, 0)
        if target > 0:
            gap = max(0, target - available.get(kind, 0))
            value += weight * min(gap, expected.get(kind, 0)) / target
    return round(value, 3)


def assessment(realm, war):
    caller, enemy = war["house"], war["target_house"]
    own, foes = conflicts.sides(caller, enemy, war)
    key = (caller, enemy, war["since"], tuple(own), tuple(foes))
    cache = vars(realm).setdefault("_war_needs", {})
    if key not in cache:
        cache[key] = Assessment(realm, war, own, foes)
    return cache[key]


class Assessment:
    def __init__(self, realm, war, own, foes):
        from game.world import simulation_graph
        from game.combat import strength
        from helpers.units_helper import load_all_units
        caller = war["house"]
        plans = {h["name"]: realm.plans.get(h["id"], {}) for h in realm.active}
        traits = plans[caller].get("traits", {})
        views = plans[caller].get("views", {})
        places = {p["id"]:p for p in realm.towns}
        graph = simulation_graph()
        goals = {i for i,p in places.items() if p.get("house") in foes}
        times = front_power.realm_distances(realm, places, graph, goals)
        troops = front_power.reinforcement_scores(realm, realm.active, war)
        self.potential, self.expected, self.actual = {}, {}, {}
        for h in realm.active:
            name = h["name"]
            self.potential[name] = Counter(military=troops[name],
                economic=max(0,h.get("treasury",0)-150), food=0, naval=0, logistics=0, strategic=0)
            self.actual[name] = Counter()
        units = load_all_units()
        for move in db.unit_movements.indexed(status="moving"):
            owner = move["owner_house"]
            if owner in own and move.get("attack") and move.get("target_house") in foes:
                eta = (move.get("voyage") or {}).get("weeks",times.get(move.get("current_province_id")))
                if eta is not None:
                    force = {move["unit_id"]:move["count"]}
                    self.actual[owner]["military"] += strength(force,{},units)*front_power.arrival(eta)
        ports = vars(realm).setdefault("_port_tiers", {})
        participants = set(own) | set(foes)
        for pid,p in places.items():
            name = p.get("house")
            for force in p.get("foreign_units", []):
                owner = force["owner_house"]
                if owner in own and name in participants and times.get(pid,99)<=4:
                    self.actual[owner]["military"] += strength({force["unit_id"]:force["count"]},{},units)
            if name not in plans or p.get("occupation") or p.get("siege"):
                continue
            cap = self.potential[name]
            report = plans[name].get("assessment",{}).get("towns",{}).get(pid,{})
            food = max(0,(p.get("stockpiles") or {}).get("Food",0)-report.get("targets",{}).get("Food",0))
            if pid not in ports:
                ports[pid] = naval.tier(p)
            port = ports[pid]
            ships = sum((p.get("fleet") or {}).values()) if port else 0
            reach = front_power.arrival(times.get(pid,999)) if pid in times else 0
            cap["food"] += food * max(reach, .5 if ships else 0)
            cap["naval"] += ships
            cap["logistics"] += reach + port * min(1,ships/3)
            cap["strategic"] += int(any(i in goals for i in graph.get(pid,())))
        group = (db.war_sides.read(_id=war["conflict"]) or {}) if war.get("conflict") else {}
        joined = group.get("joined",{})
        def recent(row, date):
            return date > realm.turn-84 and date >= max(war["since"],
                joined.get(row["donor"],war["since"]),joined.get(row["recipient"],war["since"]))

        for trip in db.aid_deliveries.snapshot():
            donor = trip["donor"]
            if donor in own and donor in self.actual and trip["recipient"] in own:
                history = trip.get("history") or [dict(turn=trip["turn"],food=trip["cargo"].get("Food",0))]
                for delivery in history:
                    if recent(trip,delivery["turn"]):
                        actual = self.actual[donor]
                        actual["food"] += delivery["food"]
                        actual["logistics"] += 1
                        actual["naval"] = max(actual["naval"],delivery.get("ships",0))
        for row in db.war_grants.snapshot():
            donor = row["donor"]
            if donor in own and donor in self.actual and row["recipient"] in own:
                self.actual[donor]["economic"] += sum(g["amount"] for g in row["grants"]
                                                      if recent(row,g["turn"]))
        for name,cap in self.potential.items():
            ally = plans[name].get("traits",{})
            trust = views.get(name,{}).get("trust",50)
            reliability = .25 + (trust+ally.get("honor",50))/300
            generosity = .5+(ally.get("compassion",50)-ally.get("greed",50))/200
            estimate = Counter()
            for kind,amount in cap.items():
                share = reliability * (generosity if kind in ("economic","food") else 1)
                estimate[kind] = amount if name==caller else amount*share
            # Replace speculative support with observed deployments and deliveries over 12 weeks.
            if name in own and name!=caller:
                elapsed = max(0,realm.turn-joined.get(name,war["since"]))
                for kind in ("military","food","logistics","economic","naval"):
                    estimate[kind] *= max(0,1-elapsed/84)
            for kind,observed in self.actual[name].items():
                if kind=="military":
                    estimate[kind] += observed
                else:
                    estimate[kind] = max(estimate[kind],observed)
            self.expected[name] = estimate
        self.available = sum((self.expected[n] for n in own if n in plans),Counter())
        power = front_power.front_power(own,foes)
        # Nearby defenders still protect the front after promised aid fades.
        # Use the stronger estimate so columns are never counted twice.
        self.available["military"] = max(self.available["military"],sum(power.get(n,0) for n in own))
        threat = max(100,sum(power.get(n,0) for n in foes))
        caution = (traits.get("suspicion",50)-traits.get("courage",50))/200
        horizon = (1+caution) * (1+min(.5,max(0,realm.turn-war["since"])/728))
        fleet = sum(self.potential.get(n,{}).get("naval",0) for n in foes)
        borders = sum(1 for pid in goals if any(places.get(i,{}).get("house") in own for i in graph.get(pid,())))
        self.required = dict(
            military=threat*(1.15+caution+(traits.get("aggression",50)-50)/250),
            economic=(150+threat*.15)*horizon*(.75+traits.get("greed",50)/200),
            food=threat*.6*horizon, naval=fleet*1.2 if borders else max(3,fleet*1.2),
            logistics=(2+threat/1000)*horizon, strategic=max(2,borders+1))
        self.scores = {n:priority(self.required,self.available,values)
                       for n,values in self.expected.items() if n not in participants}

    def rank(self, candidates):
        return sorted(candidates,key=lambda h:(-self.scores.get(h["name"],0),-h.get("allegiance",0)))
