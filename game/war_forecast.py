"""Expected reinforcements for a prospective war, scoped to a single council."""
from game import travel
from game.front_power import arrival
from collections import defaultdict
from game.garrisons import available
from heapq import heapify, heappop, heappush
from game.combat import strength
from game.loyalty import local
from game.player import PLAYER_ID
from game.envoys import willingness


class WarForecast:
    def __init__(self, houses, estates, plans, power, allies, enemies, contacts, graph, units, turn, marriages, intel=None):
        self.intel = intel
        self.houses, self.estates, self.plans = houses, estates, plans
        self.power, self.allies, self.enemies = power, allies, enemies
        self.contacts, self.graph, self.turn = contacts, graph, turn
        self.marriages = defaultdict(dict)
        for row in marriages:
            a,b = row["pair"]
            if row["pact"] != "political":
                self.marriages[a][b] = self.marriages[b][a] = row["pact"]
        self.vassals = defaultdict(set)
        self.stationed = defaultdict(list)
        self.costs = {}
        self.owners, self.columns, self.paths = {}, defaultdict(list), {}
        for name, towns in estates.items():
            self.vassals[houses[name].get("overlord_id")].add(name)
            for p in towns:
                self.costs[p["id"]] = travel.cost(p)
                self.owners[p["id"]] = name
                self.stationed[name].append((p["id"],strength(p.get("units") or {},{},units)))
                if p.get("siege") or p.get("occupation"):
                    continue
                # Count only troops that can leave the home guard behind.
                reports = (plans.get(name) or {}).get("assessment", {}).get("towns", {})
                troops = available(p, reports.get(p["id"], {}), campaign=True)
                if troops:
                    self.columns[name].append((p["id"],strength(troops, {}, units)))

    def distances(self, target):
        if target not in self.paths:
            dist = {p["id"]:0 for p in self.estates[target]}
            queue = [(0,pid) for pid in dist]
            heapify(queue)
            while queue:
                weeks,pid = heappop(queue)
                if weeks != dist[pid]:
                    continue
                via = weeks + self.costs[pid]
                for n in self.graph.get(pid, ()):
                    if n in self.owners and via < dist.get(n, float("inf")):
                        dist[n] = via
                        heappush(queue,(via,n))
            self.paths[target] = dist
        return self.paths[target]

    def estimate(self,observer,name,deployable):
        # Public house totals do not disclose how units are distributed.
        actual=self.columns[name] if deployable else self.stationed[name]
        if not self.intel or observer==name:
            return actual
        visible=self.intel.view(observer)[0]
        known=[(pid,power) for pid,power in actual if pid in visible]
        unseen=[pid for pid,_ in self.stationed[name] if pid not in visible]
        if unseen:
            seen=sum(power for pid,power in self.stationed[name] if pid in visible)
            average=max(0,self.power.get(name,0)-seen)/len(unseen)
            if deployable:
                average*=.5
            if average:
                known.extend((pid,average) for pid in unseen)
        return known

    def projected(self, name, enemy, observer=None):
        times = self.distances(enemy)
        return sum(force*arrival(times[pid]) for pid,force in self.estimate(observer or name,name,False) if pid in times)

    def support(self, caller, enemy, attacking, observer=None):
        observer=observer or caller
        h = self.houses[caller]
        royal = h.get("royal") and not attacking
        warden = h.get("rank")=="Warden"
        rally = warden and self.houses[enemy].get("royal")
        plan = self.plans.get(caller,{})
        invitations = {n:"ally" for n in self.allies[caller] - self.allies[enemy]}
        for n,pact in self.marriages[caller].items():
            if pact in ("mutual","offensive","defensive"):
                invitations[n] = "pact"
        if royal:
            candidates = [n for n in self.estates if n not in (caller,enemy) and self.estates[n]
                          and not self.enemies[n] and not self.houses[n].get("revolt_due")
                          and self.houses[n].get("allegiance",50)>=35 and not self.busy(n)]
            times = self.distances(enemy)
            scores = {n:sum(power*arrival(times[pid]) for pid,power in self.estimate(observer,n,True)
                            if times.get(pid,99)<=12) * (.5+self.houses[n].get("allegiance",50)/200)
                      for n in candidates}
            candidates = sorted((n for n in candidates if scores[n]),key=lambda n:(-scores[n],n))
            for n in candidates[:2 if self.houses[enemy].get("rank")=="Warden" else 1]:
                invitations.setdefault(n,"royal")
        elif warden and (rally or plan.get("emergency") or self.power[caller]<self.power[enemy]):
            for n in self.vassals[h["id"]]:
                if (not self.busy(n) and not self.enemies[n] and enemy not in self.allies.get(n,())
                        and (enemy in self.contacts.get(n,()) or self.houses[n].get("owner_id")==PLAYER_ID)):
                    invitations.setdefault(n,"banner")
        result = {}
        for n,reason in sorted(invitations.items()):
            if n in (caller,enemy) or not self.estimate(observer,n,True) or {caller,enemy} & self.enemies[n]:
                continue
            peer = self.houses[n]
            aid = self.plans.get(n,{})
            views = aid.get("views",{})
            traits = aid.get("traits",{})
            wars = len(self.enemies[n])
            if reason in ("banner","royal"):
                bond = peer.get("allegiance",50) if royal else local(peer)
                score = bond-35 + (views.get(caller,{}).get("loyalty",50)-50)/5
                score += (traits.get("honor",50)-50)/15 - views.get(enemy,{}).get("opinion",0)/3
                if rally:
                    score += (50-peer.get("allegiance",50))/2
                if royal and peer.get("overlord_id")==self.houses[enemy]["id"]:
                    score = min(score, bond-local(peer))
            else:
                obligation = peer.get("allegiance" if h.get("royal") else "warden_allegiance",50) if reason=="pact" else 0
                score = willingness(aid,caller,enemy,self.power[caller]/max(1,self.power[enemy]),wars,obligation)
            # A record of service matters beyond general relations.
            for memory in plan.get("memories",()):
                if memory["other"]==n and memory["event"] in (
                    "Answered the banners","Refused the banners","Honored military alliance",
                    "Dishonored marriage pact","Answered military request","Declined military assistance"):
                    score += memory["value"]*.5
            chance = max(.05,min(.95,.5+score/80))
            health = aid.get("assessment",{}).get("health",{})
            fitness = min(health.get("food",100),health.get("economy",100))/100
            supply = min(1,aid.get("campaign_weeks",6)/6)
            readiness = (.25+.75*fitness)*(.3+.7*supply)/(1+wars)
            if aid.get("emergency") or peer.get("wage_balance",0)>=100:
                readiness *= .5
            dist = self.distances(enemy if attacking or royal else caller)
            reachable = sum(force*arrival(dist[pid]) for pid,force in self.estimate(observer,n,True) if pid in dist)
            if reachable:
                result[n] = reachable*chance*readiness
        return result

    def busy(self, name):
        h = self.houses[name]
        return h.get("summons") or h.get("service_until",0)>self.turn

    def balance(self, a, b):
        own, rival = self.support(a,b,True), self.support(b,a,False,a)
        # A house courted by both camps can only contribute once.
        for n in own.keys() & rival.keys():
            difference = own[n]-rival[n]
            own[n],rival[n] = max(0,difference), max(0,-difference)
        traits = self.plans.get(a,{}).get("traits",{})
        confidence = (traits.get("aggression",50)+traits.get("courage",50)-100)/500
        return (self.projected(a,b)+sum(own.values())*(1+confidence),
                self.projected(b,a,a)+sum(rival.values())*(1-confidence))

