"""Regional offices, annual dues, calls to arms and contested royal successions."""
from collections import Counter

from game.combat import strength
from game import conflicts, contests, war_offers
from helpers.units_helper import load_all_units
from game.diplomacy import allegiance, declare_war, royal_defense, treaty
from game.player import PLAYER_ID
from game.loyalty import adjust, local as oath_value, forecast, severe, refusal_cost
from game.rules import clamp
from game.storage import db
from game.contacts import circles, audience, land_neighbors
from game.strategy import remember
from game.world import get_house_relation

RATES = (10, 15, 20, 25, 30)



def update(h, **changes):
    db.houses.update_one({"id":h["id"]}, changes)
    h.update(changes)


def legitimacy(king, amount):
    update(king, legitimacy=clamp(king.get("legitimacy",75)+amount,0,100))


def succession(house_id, turn, contested, regency):
    king = db.houses.find_one({"id":house_id})
    if king and king.get("rank") == "King":
        update(king, legitimacy=max(20,king.get("legitimacy",75)-15-20*contested-15*regency),
               succession_until=turn+84, sworn=[])
        return " The Crown faces twelve weeks of succession challenges."
    return ""


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Realm:
    def __init__(self, turn):
        self.turn = turn
        self.houses = {h["id"]:h for h in db.houses.find() if h.get("rank")}
        self.king = next((h for h in self.houses.values() if h.get("royal")),None)
        self.towns = [p for p in db.province_details.snapshot() if not p.get("is_sea")]
        self.land = Counter(p.get("house") for p in self.towns)
        self.battles = list(db.battles.snapshot())
        self.plans = {p["_id"]:p for p in db.strategies.snapshot()}
        self.active = [h for h in self.houses.values() if self.land[h["name"]]]
        self.by_name = {h["name"]:h for h in self.active}
        self.wars = {(w["house"],w["target_house"]):w for w in db.house_relations.indexed(relation="war")
                     if w["house"] in self.by_name and w["target_house"] in self.by_name}

    def vassals(self, h):
        return [v for v in self.active if v.get("overlord_id")==h["id"]]

    def may_join(self, h, enemy):
        return (enemy and h != enemy and not conflicts.comrades(h["name"],enemy["name"]) and get_house_relation(h["name"],enemy["name"])=="neutral"
                )

    def change_terms(self, actor, v, rate):
        require(v in self.vassals(actor), "Only a direct liege may change these obligations.")
        require(v.get("terms_until",0)<=self.turn, "These terms are still binding.")
        require(rate in RATES, "Choose a listed tax rate.")
        old = v.get("dues",20)
        shift = old-rate
        require(shift, "The terms are unchanged.")
        update(v,dues=rate,terms_until=self.turn+91)
        adjust(v,shift,"Changed dues",self.turn,regional=True)
        return f"{actor['name']} set {v['name']}’s dues to {rate}% · allegiance {shift:+}."

    def appoint(self, candidate, *, forfeit=False):
        old = self.houses.get(candidate.get("overlord_id"))
        require(candidate["rank"]=="Minor lord" and old and old["rank"]=="Warden",
                "Choose a minor lord from the region.")
        require(forfeit or old.get("office_until",0)<=self.turn or not self.land[old["name"]], "The appointment is protected.")
        require((candidate["name"], self.king["name"]) not in self.wars, "A rebel cannot hold this office.")
        require(not any((candidate["name"],v["name"]) in self.wars for v in self.vassals(old)),
                "Settle regional wars involving the candidate first.")
        for v in self.vassals(old):
            if v != candidate:
                update(v,overlord_id=candidate["id"],warden_allegiance=50,warden_allegiance_log=[],favor_dates={},summons=None,petition=None)
        remember(old["name"],self.king["name"],"Removed title",-60,self.turn,2600,public=True)
        old_color = old["color"]
        update(old,rank="Minor lord",warden_allegiance=35,warden_allegiance_log=[],favor_dates={},overlord_id=candidate["id"],color=candidate["color"],
               dues=20,summons=None,petition=None,revolt_due=None,terms_until=0)
        update(candidate,rank="Warden",overlord_id=self.king["id"],color=old_color,
               dues=20,office_until=self.turn+156*7,summons=None,petition=None,terms_until=0)
        if not forfeit:
            allegiance(old,-25,"Replaced as warden",self.turn)
        allegiance(candidate,20,"Appointed warden",self.turn)
        remember(candidate["name"],self.king["name"],"Granted wardenship",40,self.turn,2600)
        if not forfeit:
            legitimacy(self.king,-5)
        return f"House {candidate['name']} replaces {old['name']} as Warden of {old['region']}. Regional oaths and taxes now go to {candidate['name']}."

    def petition(self, h, kind):
        require(h != self.king and not h.get("petition") and h.get("appeal_until",0)<=self.turn,
                "A petition is already pending or on cooldown.")
        require(kind=="relief" and h.get("dues",20)>10 or kind=="office" and h["rank"]=="Minor lord",
                "That petition is unavailable.")
        require((h["name"],self.king["name"]) not in self.wars, "Make peace with the Crown first.")
        update(h,petition=dict(kind=kind,due=self.turn+28),appeal_until=self.turn+182)
        return f"{h['name']} petitions the Crown for " + ("the wardenship." if kind=="office" else "lower taxes.")

    def petition_review(self, v):
        towns = [p for p in self.towns if p.get("house")==v["name"]]
        lord = self.houses.get(v.get("overlord_id"))
        crown = self.plans.get(self.king["id"],{}).get("views",{})
        rapport = crown.get(v["name"],{}).get("opinion",0)
        rival = lord and lord!=self.king and (lord["allegiance"]<35 or
                 crown.get(lord["name"],{}).get("opinion",0)<-20)
        war = any(w["house"]==v["name"] and (w.get("relation")=="war" )
                  for w in db.house_relations.indexed(house=v["name"]))
        famine = severe(towns)
        declining = sum(p.get("population_change",0) for p in towns)<0
        dues = v.get("dues",20)
        score = (4*famine + 2*declining + 2*war + (dues-15)//5 + int(bool(rival))
                 + clamp((v["allegiance"]-40+rapport)//25,-2,2))
        office = (v.get("petition") or {}).get("kind")=="office"
        claim = contests.merit(self,v) if office else {}
        approve = (claim.get("score",0)>=20 and lord.get("office_until",0)<=self.turn) if office else score>=2
        penalty = 8 if not office and (famine or declining and dues>=25) else 3
        return dict(approve=approve,claim=claim,penalty=penalty,famine=famine,declining=declining,war=war)

    def decide(self, v, approve):
        request = v.get("petition")
        require(request and self.turn<=request["due"], "No active petition.")
        if approve and request["kind"]=="office":
            return self.appoint(v)
        penalty = self.petition_review(v)["penalty"]
        if approve:
            rate = max(10,v.get("dues",20)-5)
            update(v,dues=rate,terms_until=self.turn+364)
            message = f"The Crown reduced {v['name']}’s dues to {rate}% for at least a year."
        else:
            message = f"The Crown denied {v['name']}’s petition."
        update(v,petition=None)
        allegiance(v,10 if approve else -penalty,"Tax relief" if approve else "Petition denied",self.turn)
        legitimacy(self.king,2 if approve else -2)
        return message

    def arbitrate(self, actor, a, b):
        require(actor["rank"]=="Warden" and a in self.vassals(actor) and b in self.vassals(actor),
                "Both houses must answer to this warden.")
        war = self.wars.get((a["name"],b["name"]))
        require(war and not war.get("secondary") and not war.get("edict"), "No unresolved local war. Royal rulings take precedence.")
        require(actor.get("mediation_until",0)<=self.turn,"Regional intervention is on cooldown.")
        from game.edicts import regional_peace, set_edict
        update(actor,mediation_until=self.turn+56)
        if any(v.get("owner_id")==PLAYER_ID for v in (a,b)):
            answers = {v["name"]: "pending" if v.get("owner_id")==PLAYER_ID else "obey" for v in (a,b)}
            set_edict(a["name"], b["name"], dict(warden=actor["name"], answers=answers, due=self.turn+7))
            return f"Warden {actor['name']} orders {a['name']} and {b['name']} to make peace."
        return regional_peace(war, actor["name"], self.turn)

    def banner_cost(self, actor, enemy):
        if actor["rank"] != "Warden" or treaty(actor["name"],enemy["name"]).get("banner_called"):
            return 0
        if not hasattr(self, "forces"):
            self.forces = conflicts.forces()
        a,b = actor["name"],enemy["name"]
        own_side,opposition = conflicts.sides(a,b,treaty(a,b))
        ours = sum((self.forces[h] for h in own_side),Counter())
        theirs = sum((self.forces[h] for h in opposition),Counter())
        units = load_all_units()
        own, opposing = strength(ours,theirs,units), strength(theirs,ours,units)
        return 10 if own > opposing else 5 if own == opposing else 0

    def can_fight(self, v, enemy, royal):
        if not royal:
            return self.may_join(v, enemy)
        # A rebel's own vassals can side with the Crown.
        pact = treaty(v["name"],enemy["name"])
        return v != enemy and pact.get("relation") != "war"

    def royal_options(self, war):
        enemy = self.by_name[war["target_house"]]
        if not hasattr(self, "neighbors"):
            self.neighbors = land_neighbors(self.by_name)
        adjacent = self.neighbors[enemy["name"]]
        choices = [v for v in self.active if v != self.king and not v.get("summons")
                   and v.get("service_until",0) <= self.turn
                   and (self.king["name"],v["name"]) not in self.wars
                   and self.can_fight(v,enemy,True)
                   and conflicts.can_invite(v["name"],self.king["name"],enemy["name"],self.turn)]
        def priority(v):
            warden = v["rank"] == "Warden"
            neighbor = v["name"] in adjacent
            return (not (warden and enemy["rank"] == "Warden"), not neighbor,
                    not warden, -v["allegiance"], v["name"])
        return dict(enemy=enemy, choices=sorted(choices,key=priority), adjacent=adjacent)

    def royal_reinforcement(self, war):
        enemy = self.by_name[war["target_house"]]
        if any((v.get("summons") or {}).get("liege")==self.king["id"] and
               v["summons"]["enemy"]==enemy["id"] for v in self.active):
            return None
        options = self.royal_options(war)
        available = [v for v in options["choices"] if v["allegiance"] >= 35
                     and not v.get("revolt_due") and not any(a==v["name"] for a,b in self.wars)]
        from game.war_needs import MIN_GAIN, assessment
        needs = assessment(self,war)
        return next((v for v in needs.rank(available) if needs.scores.get(v["name"],0)>=MIN_GAIN),None)

    def call(self, actor, v, enemy, form=None):
        war = self.wars.get((actor["name"],enemy["name"]))
        require((actor["name"],v["name"]) not in self.wars, "A hostile vassal cannot be summoned.")
        royal = royal_defense(actor,war)
        require(v in self.active and v != actor and (royal or
                (v in self.vassals(actor) and war)), "This war is outside the oath.")
        require(not v.get("summons") and v.get("service_until",0)<=self.turn and self.can_fight(v,enemy,royal),
                "This house is unavailable, already fighting, or allied.")
        require(conflicts.can_invite(v["name"],actor["name"],enemy["name"],self.turn),
                "This house is unavailable for the shared war.")
        if form is None:
            from game.war_recruitment import pressure
            from game.war_needs import assessment
            urgency=pressure(assessment(self,war),*conflicts.sides(actor["name"],enemy["name"],war))
        offer = (war_offers.prepare(actor["name"],v["name"],enemy["name"],form,self.turn)
                 if form is not None else war_offers.choose(actor,v,enemy,self.turn,self.plans.get(v["id"],{}),realm=self,urgency=urgency))
        cost = self.banner_cost(actor, enemy)
        if actor["rank"]=="Warden":
            db.house_relations.update_one({"house":actor["name"],"target_house":enemy["name"]},
                                          {"banner_called":True})
        consequence = ""
        if cost:
            for subject in self.vassals(actor):
                adjust(subject,-cost,"Unnecessary banner call",self.turn,regional=True)
            consequence = f" Calling against a {'weaker' if cost == 10 else 'matching'} force cost each vassal {cost} allegiance."
        if offer:
            offer["summary"]=war_offers.describe(offer)
        conflicts.invited(v["name"],actor["name"],enemy["name"])
        update(v,summons=dict(liege=actor["id"],enemy=enemy["id"],since=war["since"],due=self.turn+14,offer=offer),
               service_until=self.turn+84)
        return f"{actor['name']} calls {v['name']}’s banners against {enemy['name']}. Answer within two weeks." + war_offers.describe(offer) + consequence

    def answer(self, v, accept):
        call = v.get("summons")
        require(call, "No outstanding call.")
        lord = self.houses[call["liege"]]
        enemy = self.houses[call["enemy"]]
        war = self.wars.get((lord["name"],enemy["name"]))
        royal = royal_defense(lord,war)
        update(v,summons=None)
        if (not war or (lord["name"],v["name"]) in self.wars or war["since"]!=call["since"] or (not royal and v.get("overlord_id")!=lord["id"])
                or not self.can_fight(v,enemy,royal)
                or not conflicts.can_support(v["name"],lord["name"],enemy["name"],self.turn)):
            update(v,service_until=0)
            return f"{v['name']}’s call to arms has lapsed."
        if accept:
            try:
                war_offers.honor(lord["name"],v["name"],enemy["name"],call.get("offer",{}),self.turn)
            except ValueError as exc:
                update(v,service_until=0)
                return f"{v['name']}’s call lapsed without penalty. {exc}"
            remember(lord["name"],v["name"],"Answered the banners",15,self.turn,520,True)
            adjust(v,8,"Answered "+lord["name"]+"’s banners",self.turn,regional=not lord.get("royal"))
            message = conflicts.join(v["name"],lord["name"],enemy["name"],self.turn)
            if royal:
                db.house_relations.update_one({"house":v["name"],"target_house":enemy["name"]},
                                              {"royal_call":[lord["id"],war["since"]]})
            return f"{v['name']} answered {lord['name']}’s call. " + message
        from game.accords import grievance
        grievance(lord["name"],v["name"],"Defiance",self.turn,True,"defiance")
        remember(lord["name"],v["name"],"Refused the banners",-20,self.turn,156,public=True)
        cost = refusal_cost(v)
        adjust(v,-cost,"Refused "+lord["name"]+"’s banners",self.turn,regional=not lord.get("royal"))
        return f"{v['name']} refused {lord['name']}’s banners. Allegiance −{cost}."

    def contest(self, actor, swear):
        king = self.king
        require(actor!=king and king.get("succession_until",0)>self.turn
                and actor["id"] not in king.get("sworn",[]), "No open succession decision.")
        if swear:
            require((actor["name"],king["name"]) not in self.wars, "Make peace before swearing loyalty.")
            update(king,sworn=king.get("sworn",[])+[actor["id"]])
            allegiance(actor,10,"Recognized monarch",self.turn)
            legitimacy(king,3)
            return f"{actor['name']} recognized the new monarch. Legitimacy +3."
        require(actor.get("no_revolt_until",0)<=self.turn,"Your banners are still recovering.")
        require(king.get("legitimacy",75)<60 and self.may_join(actor,king),
                "A challenge requires legitimacy below 60 and no alliance or war.")
        return f"{actor['name']} disputes the succession. "+declare_war(actor,king,self.turn,"succession")

    def relief_cargo(self, actor, v):
        from game.caravans import cargo, roads
        from game.deals import road
        places = {p["id"]:p for p in self.towns}
        for town in self.towns:
            if town["house"]!=v["name"] or not severe([town]):
                continue
            if db.caravans.find_one({"aid":True,"destination":town["id"]}):
                continue
            graph,sea = roads(places)
            routes = []
            for source in self.towns:
                if source["house"]!=actor["name"] or source.get("siege"):
                    continue
                stock = source.get("stockpiles") or {}
                if stock.get("Food",0)<150 or stock.get("Mounts",0)<50:
                    continue
                path = road(places,graph,sea,source["id"],town["id"])
                if path:
                    routes.append(path)
            if routes:
                path = min(routes,key=len)
                return dict(cargo(path[0],town["id"],"Food",150,path,places),aid=True,deal_gold=0)

    def aid_options(self, actor, v):
        if actor.get("rank")!="Warden" or v not in self.vassals(actor) or (actor["name"],v["name"]) in self.wars:
            return {}
        dates = v.get("favor_dates",{})
        options = {}
        if actor.get("owner_id")==PLAYER_ID and dates.get("Famine relief",0)<=self.turn:
            trip = self.relief_cargo(actor,v)
            if trip:
                names = {p["id"]:p["name"] for p in self.towns}
                options["relief"] = f"Send 150 food from {names[trip['origin']]} to {names[trip['destination']]} · 50 mounts"
        if dates.get("Financial aid",0)<=self.turn and oath_value(v)<100 and actor.get("treasury",0)>=75:
            options["fund"] = "Send 75 gold · +5"
        if (v["id"] in self.king.get("defiance",{}) and actor.get("treasury",0)>=100
                and dates.get("Royal pardon",0)<=self.turn and
                all((s["name"],self.king["name"]) not in self.wars for s in (actor,v))):
            options["pardon"] = "Pay Crown 100 gold for pardon · +10"
        if dates.get("Returned land",0)<=self.turn and any(p.get("house")==actor["name"] and not p.get("occupation") and p["id"]==actor.get("capital_province_id") for p in self.towns):
            for p in self.towns:
                if (p.get("house")==actor["name"] and p.get("former_lord")==v["name"]
                        and not p.get("siege") and not p.get("occupation")
                        and p["id"]!=actor.get("capital_province_id") and self.land[actor["name"]]>1):
                    options["return_"+p["id"]] = "Return "+p["name"]+" · +20"
        for (a,b),war in self.wars.items():
            if (a==v["name"] and war.get("aggressor")==b and not war.get("secondary")
                    and self.by_name[b] not in self.vassals(actor) and self.may_join(actor,self.by_name[b])
                    and conflicts.can_support(actor["name"],a,b,self.turn)):
                options["protect_"+self.by_name[b]["id"]] = "Defend against "+b+" · +15 on victory"
        return options

    def aid(self, actor, v, action):
        from game.warfare import pay
        require(action in self.aid_options(actor,v),"This support is no longer available.")
        if action.startswith("protect_"):
            enemy = self.houses[action[8:]]
            return conflicts.join(actor["name"],v["name"],enemy["name"],self.turn)
        if action=="relief":
            from game.caravans import reserve
            trip = self.relief_cargo(actor,v)
            source = db.province_details.find_one({"id":trip["origin"]})
            stock = dict(source["stockpiles"])
            reserve(stock,trip)
            db.province_details.update_one({"id":source["id"]},{"stockpiles":stock})
            db.caravans.insert_one(trip)
            return f"Relief sent to {v['name']}. Allegiance is earned on delivery."
        if action=="fund":
            pay(actor,v,75,"Financial aid",self.turn)
            reason,points = "Financial aid",5
        elif action=="pardon":
            pay(actor,self.king,100,"Royal pardon",self.turn)
            causes = self.king["defiance"].copy()
            del causes[v["id"]]
            update(self.king,defiance=causes)
            reason,points = "Royal pardon",10
        else:
            from game.siege import restore
            pid = action[7:]
            town = db.province_details.find_one({"id":pid,"house":actor["name"]})
            require(town and any(p["house"]==actor["name"] and p["id"]!=pid
                    and not p.get("occupation") for p in self.towns),"No home for the garrison.")
            restore(town,v["name"])
            db.province_details.update_one({"id":pid},{"former_lord":None})
            reason,points = "Returned land",20
        adjust(v,points,reason,self.turn,regional=True,cooldown=26)
        return f"{reason} from {actor['name']} to {v['name']}. Warden allegiance +{points}."

    def handle(self, actor, action, form):
        if action in ("sign","fight"):
            return conflicts.vote(actor["name"],form.get("treaty"),action=="fight",self.turn)
        if action.startswith("sentence-"):
            from game.justice import sentence
            return sentence(actor,form.get("case"),action[9:],self.turn)
        if action=="grant-land":
            from game.justice import transfer
            return transfer(actor,db.houses.find_one({"id":form.get("target")}),form.get("pid"),self.turn)
        require(self.king and actor in self.active,"A landed house is required.")
        target = self.houses.get(form.get("target"))
        enemy = self.houses.get(form.get("enemy"))
        if action in ("terms","appoint","grant","deny","call","arbitrate"):
            require(target in self.active,"Choose a landed house.")
        if action in ("appoint","grant","deny"):
            require(actor==self.king,"Only the Crown can rule on this.")
            if action=="appoint":
                return self.appoint(target)
            return self.decide(target,action=="grant")
        if action=="campaign":
            return contests.campaign(self,actor,form.get("method"),circles()[actor["name"]])
        if action=="support":
            require(target in self.active,"Choose a landed vassal.")
            return self.aid(actor,target,form.get("support"))
        if action=="terms":
            return self.change_terms(actor,target,int(form.get("rate","0")))
        if action=="petition":
            return self.petition(actor,form.get("kind"))
        if action in ("call","arbitrate"):
            require(enemy in self.active,"Choose an active opponent.")
            if action=="call":
                return self.call(actor,target,enemy,form)
            return self.arbitrate(actor,target,enemy)
        if action in ("accept","refuse"):
            return self.answer(actor,action=="accept")
        if action in ("swear","challenge"):
            return self.contest(actor,action=="swear")
        raise ValueError("Unknown feudal order.")

    def panel(self, actor):
        vassals = self.vassals(actor)
        local = {v["name"] for v in vassals}
        defenses = [self.royal_options(w) for w in self.wars.values() if royal_defense(actor,w)]
        calls = {}
        for v in vassals:
            calls[v["id"]] = [self.by_name[b] for (a,b),war in self.wars.items() if a==actor["name"] and (a,v["name"]) not in self.wars
                              and conflicts.recruiting_front(war) and not royal_defense(actor,war) and self.may_join(v,self.by_name[b])
                              and conflicts.can_invite(v["name"],actor["name"],b,self.turn)]
        costs = {enemy["id"]: self.banner_cost(actor, enemy)
                 for options in calls.values() for enemy in options}
        return dict(merit=contests.merit(self,actor),
                    challenge=contests.challenge(actor,self.houses.get(actor.get("overlord_id")),self.turn),
                    aid={v["id"]:self.aid_options(actor,v) for v in vassals},
                    reviews={v["id"]:self.petition_review(v) for v in self.active if v.get("petition")},
                    refusal=refusal_cost(actor), defenses=defenses, banner_costs=costs, by_name=self.by_name, vassals=vassals, calls=calls, rates=RATES, peers=self.houses,
                    petitioners=[h for h in self.active if h.get("petition")],
                    local_wars=[w for (a,b),w in self.wars.items() if a<b and a in local and b in local and not w.get("secondary") and not w.get("edict")],
                    candidates=[v for v in self.active if v["rank"]=="Minor lord"])


def council(turn):
    realm = Realm(turn)
    king = realm.king
    if not king:
        return []
    contacts = circles()
    visible = audience(contacts)
    events = []
    human = next((h for h in realm.active if h.get("owner_id")==PLAYER_ID),None)

    def report(message, *concerned, urgent=False):
        if human and (not concerned or human in concerned):
            events.append(("alert" if urgent else "news",message,None,"fealty"))

    for lord in realm.houses.values():
        if lord["rank"]=="Warden" and not realm.land[lord["name"]]:
            candidates = sorted(realm.vassals(lord),key=lambda v:-v["allegiance"])
            for v in candidates:
                try:
                    message = realm.appoint(v)
                    if human and (human in (king,v,lord) or human.get("overlord_id")==v["id"]):
                        report(message)
                    break
                except ValueError:
                    continue

    plans = realm.plans
    for v in realm.active:
        if v.get("rank")!="Minor lord" or not turn or turn%28 or v.get("reviewed_oaths")==turn:
            continue
        lord = realm.houses.get(v.get("overlord_id"))
        if lord and (v["name"],lord["name"]) not in realm.wars:
            gain = forecast(v,lord,plans.get(v["id"],{}),turn)["gain"]
            if gain:
                adjust(v,gain,"Regional recovery",turn,regional=True)
        update(v,reviewed_oaths=turn)
    for h in realm.active:
        plan = plans.get(h["id"],{})
        lord = realm.houses.get(h.get("overlord_id"))
        ai = h.get("owner_id")!=PLAYER_ID
        call = h.get("summons")
        if call:
            enemy = realm.houses[call["enemy"]]
            caller = realm.houses[call["liege"]]
            war = realm.wars.get((caller["name"],enemy["name"]))
            royal = royal_defense(caller,war)
            if ai or not war or war["since"]!=call["since"] or (not royal and caller!=lord):
                margin = war_offers.banner_margin(caller,h,enemy,plan,royal,turn)
                willing = (ai and (royal or (war and war.get("secondary")) or enemy["name"] in contacts[h["name"]])
                           and not any(a==h["name"] for a,b in realm.wars)
                           and margin+war_offers.bonus(call.get("offer",{}),plan,caller["name"])>=0)
                response = realm.answer(h,willing)
                if ai and enemy.get("royal") and h.get("service_until",0)>turn:
                    remember(enemy["name"],h["name"],"Supported rebellion" if willing else "Remained loyal",
                             -30 if willing else 15,turn,104,True)
                    if not willing:
                        response += " The house stayed loyal to the Crown."
                report(response,h,caller,enemy,urgent=human==enemy)
        petition = h.get("petition")
        if petition:
            if (h["name"],king["name"]) in realm.wars or turn>=petition["due"]:
                update(h,petition=None)
                allegiance(h,-3,"Petition lapsed",turn)
                report(f"{h['name']}’s petition lapsed. Allegiance −3.",h,king)
            elif king.get("owner_id")!=PLAYER_ID:
                approve = realm.petition_review(h)["approve"]
                try:
                    message = realm.decide(h,approve)
                except ValueError:
                    message = realm.decide(h,False)
                report(message,h,king,lord)
        if not ai:
            continue
        if turn and turn % contests.QUARTER==0:
            message = contests.mobilize(realm,h,plan,contacts[h["name"]])
            if message:
                report(message,h,lord)
        # Revisit at most one oath per quarter.
        if turn and turn%91==0 and h["rank"] in ("King","Warden"):
            for v in sorted(realm.vassals(h),key=oath_value):
                if (v.get("terms_until",0)>turn or v.get("summons") or v.get("petition")
                        or (h["name"],v["name"]) in realm.wars):
                    continue
                rate = v.get("dues",20)
                threshold = 35 + (plan.get("traits",{}).get("compassion",50)-50)//5
                if "Lead the kingdom" in plan.get("ambitions",[]):
                    threshold += 15
                if oath_value(v)<=threshold and rate>10:
                    rate -= 5
                elif h.get("treasury",0)<150 and rate<30 and oath_value(v)>=60:
                    rate += 5
                else:
                    continue
                report(realm.change_terms(h,v,rate),v,urgent=True)
                break
        if lord and not petition and h.get("appeal_until",0)<=turn and (h["name"],king["name"]) not in realm.wars:
            dues = h.get("dues",20)
            relief = dues>15 and "Reduce obligations" in plan.get("ambitions",[])
            seeks_office = (h["rank"]=="Minor lord" and lord["rank"]=="Warden"
                            and lord.get("office_until",0)<=turn
                            and plan.get("ambitions",[""])[0]=="Become warden"
                            and contests.merit(realm,h)["score"]>=20)
            if seeks_office and not plan.get("emergency") and not any(a==h["name"] for a,b in realm.wars):
                report(realm.petition(h,"office"),king,lord,urgent=True)
            elif relief or dues>=25 or dues>10 and (oath_value(h)<25 or plan.get("emergency")):
                report(realm.petition(h,"relief"),king,urgent=True)
            elif (h["rank"]=="Minor lord" and lord["rank"]=="Warden" and lord.get("office_until",0)<=turn and h["allegiance"]>=65
                  and lord["allegiance"]<=(45 if plan.get("ambitions",[""])[0]=="Become warden" else 25)
                  and turn%(28 if "Become warden" in plan.get("ambitions",[]) else 56)==0):
                report(realm.petition(h,"office"),king,lord,urgent=True)
        if h["rank"]=="Warden" and h.get("mediation_until",0)<=turn:
            local = {v["name"]:v for v in realm.vassals(h)}
            for (a,b),war in realm.wars.items():
                if a<b and a in local and b in local and not war.get("secondary") and not war.get("edict") and turn-war["since"]>=7:
                    message = realm.arbitrate(h,local[a],local[b])
                    if visible.intersection((a, b, h["name"])):
                        report(message,local[a],local[b])
                    break
        if h!=king and king.get("succession_until",0)>turn and h["id"] not in king.get("sworn",[]):
            from game.ambitions import revolt_review
            ambition, prepared = revolt_review(plan,king,h["allegiance"])
            from game.justice import fatigue
            ambition -= fatigue(h,turn,plan)
            if h["rank"]=="Warden" and h.get("no_revolt_until",0)<=turn and prepared and h["allegiance"]<=25+ambition and king["legitimacy"]<60 and realm.may_join(h,king):
                message = realm.contest(h,False)
                if human == king:
                    report(message,urgent=True)
            elif h["rank"]=="Warden" and h["allegiance"]>=65 and (h["name"],king["name"]) not in realm.wars:
                report(realm.contest(h,True),king)
        # Avoid a public loss of confidence unless an emergency warrants it.
        fronts = [w for (a,b),w in realm.wars.items() if a==h["name"] and conflicts.recruiting_front(w)]
        def rebellion(war):
            return (h["rank"] == "Warden" and war["target_house"] == king["name"]
                    and war.get("aggressor") == h["name"] and war.get("reason") in ("revolt","succession","crown"))

        fronts.sort(key=lambda w:(not (royal_defense(h,w) or rebellion(w)),
                                  realm.by_name[w["target_house"]]["rank"]!="Warden"))
        for war in fronts:
            a,b = war["house"],war["target_house"]
            if treaty(a,b).get("relation")!="war":
                continue
            if royal_defense(h,war):
                v = realm.royal_reinforcement(war)
                if v:
                    report(realm.call(h,v,realm.by_name[b]),v,realm.by_name[b],urgent=human==v)
                    break
                continue
            rally = rebellion(war)
            if not rally and not war.get("secondary") and realm.banner_cost(h, realm.by_name[b]) and not plan.get("emergency"):
                continue
            available = [v for v in realm.vassals(h) if not v.get("summons") and (a,v["name"]) not in realm.wars and
                         v.get("service_until",0)<=turn and
                         (war.get("secondary") or v.get("owner_id")==PLAYER_ID or b in contacts[v["name"]]) and
                         realm.may_join(v,realm.by_name[b]) and conflicts.can_invite(v["name"],a,b,turn)]
            if available:
                # A challenge to the Crown calls the whole region at once.
                from game.war_needs import MIN_GAIN, assessment
                needs = assessment(realm,war)
                ranked = needs.rank(available)
                if war.get("secondary") and realm.banner_cost(h,realm.by_name[b]) and not plan.get("emergency"):
                    ranked = [v for v in ranked if needs.scores.get(v["name"],0)>=5]
                targets = ranked if rally else [v for v in ranked if needs.scores.get(v["name"],0)>=MIN_GAIN][:1]
                if not targets:
                    continue
                for v in targets:
                    report(realm.call(h,v,realm.by_name[b]),v,urgent=True)
                break
    # Resolve discretionary help after calls so a new front cannot invalidate a pending order.
    realm = Realm(turn)
    for warden in realm.active:
        if warden["rank"]!="Warden" or warden.get("owner_id")==PLAYER_ID:
            continue
        for v in sorted(realm.vassals(warden), key=oath_value):
            options = realm.aid_options(warden,v)
            action = next((k for k in options if k.startswith("return_")), None)
            if not action and "pardon" in options and warden["treasury"]>=350 and oath_value(v)>=40:
                action = "pardon"
            if (not action and not warden.get("summons") and oath_value(v)>=45 and
                    not any(a==warden["name"] for a,b in realm.wars)):
                from game.war_aims import interest
                action = next((k for k in options if k.startswith("protect_") and
                               not realm.houses[k[8:]].get("royal") and
                               oath_value(v)-45+interest(warden["name"],v["name"],realm.houses[k[8:]]["name"],
                                   realm.plans.get(warden["id"],{}),bound=True)>=0),None)
            if (not action and "fund" in options and turn%28==0 and warden["treasury"]>=400
                    and (oath_value(v)<35 or v.get("treasury",0)<100)):
                action = "fund"
            if action:
                report(realm.aid(warden,v,action),v)
                break
    return events
