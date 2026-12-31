"""Calendar-driven rival decisions. All spending and movement use normal orders."""
from game import travel, negotiation, supply_range, field_command
from game.accords import plan as council_plan
from collections import Counter, defaultdict
from itertools import combinations

from game import war_aims, ultimatums, prewar, mobilization, relief, conflicts, naval, ambitions, storehouse, garrisons
from game.calendar import date_for, WEEK
from game.dynasty import head, month
from game.strategy import deliberate, raid_value, war_value, record, stage
from game.combat import defense_bonus, strength
from game.warfare import front, settle, cost
from game.diplomacy import REASONS, change, declare_war, peace, profile, treaty
from game.economy import build_building_index, normalize_resource_key
from game.economy import district_plan, planned_flows
from game.provisions import food_target, forecast
from game.planning import costs, evaluate, survey, budget, supervise, recover
from game.economy import get_workforce_ratio, STABILITY_PER_UNIT
from game.orders import apply_house_command, RECRUITS_PER_UNIT
from game.player import PLAYER_ID
from game.siege import can_join, fortify, WALLS, affordable_wall
from game.rules import load_buildings, load_schema_defaults
from game.world import simulation_map
from game.storage import db
from game.bulletin import diplomatic_report
from game.contacts import circles
from game.war_forecast import WarForecast
from game.world import army_routes, build_province_adjacency, get_house_relation
from helpers.units_helper import load_all_units


def is_rival(h):
    return h.get("owner_id") != PLAYER_ID


def ready(force, defenders, units, house, target, plan, value):
    from game.command_risk import willing
    attack = strength(force,defenders,units)
    defense = strength(defenders,force,units,town=target)*(1+defense_bonus(house,target)/100)
    return willing(attack,defense,(plan or {}).get("traits",{}))


def prepare_claim(h, family, target, plan, turn):
    from game.intrigue import court_state, decision, SETTLE
    if family.get("scheme") or family.get("plot") or h.get("treasury",0)<175:
        return False
    nobles,_ = court_state(h,family,month(date_for(turn)),list(db.province_details.find({"house":h["name"]})))
    agents = [i for i,n in nobles.items() if n["loyalty"]>=SETTLE]
    if not agents:
        return False
    agent = max(agents,key=lambda i:family["people"][i]["skills"]["intrigue"])
    try:
        decision(h,family,"justify",dict(member=agent,ruler=family["ruler"],enemy=target["id"]),turn)
    except ValueError as error:
        record(plan,str(error),True)
        return False
    plan["claim_target"] = target["name"]
    record(plan,f"Sent an agent to prepare a claim against {target['name']}")
    return True


def run_council(turn, *, replies=False):
    if replies and not any(r.get("peace_by")
                           for r in db.house_relations.snapshot()):
        return []
    houses = {h["name"]: h for h in db.houses.find() if h.get("name")}
    if not any(is_rival(h) for h in houses.values()):
        return []
    graph = build_province_adjacency(simulation_map())
    land = {p["id"]: dict(p,stockpiles=dict(p.get("stockpiles") or {})) for p in db.province_details.snapshot()
            if p.get("id") in graph and not p.get("is_sea")}
    contacts = circles(houses, land, graph)
    owners = {pid: p.get("house") for pid, p in land.items()}
    estates = {a: [] for a in houses}
    for p in land.values():
        if p.get("house") in estates:
            estates[p["house"]].append(p)
    active = sorted(a for a in houses if estates[a])
    rivals = [a for a in active if is_rival(houses[a])]
    players = set(houses) - {a for a in houses if is_rival(houses[a])}
    units = load_all_units()
    moving = list(db.unit_movements.find({"status": "moving"}))
    power = conflicts.power_map()
    enemies = {a: set() for a in houses}
    borders = {a: set() for a in houses}
    events = []

    for a in active:
        for p in estates[a]:
            borders[a].update(owners[n] for n in graph[p["id"]] if owners.get(n) in active and owners[n] != a)
    for pact in db.house_relations.find({"relation":"war"}):
        a,b = pact["house"],pact["target_house"]
        if a in active and b in active:
            enemies[a].add(b)
            enemies[b].add(a)

    def house_gold(name):
        return max(0, db.houses.read(name=name).get("treasury",0))

    def announce(a, b, message, pid=None, category="diplomacy"):
        if not players.intersection((a, b)):
            return
        if category=="diplomacy":
            events.append(diplomatic_report("alert",message,b if a in players else a,"Military"))
        else:
            events.append(("alert", message, pid, category))

    def declare(a, b, reason, cause, aim):
        declare_war(db.houses.find_one({"name": a}), houses[b], turn, cause, aim=aim)
        enemies[a].add(b)
        enemies[b].add(a)
        announce(a, b, f"{a} declared war on {b} Â· {REASONS[cause]}. {reason}")

    for a in sorted(players) if replies else ():
        for b in sorted(set(houses) - players):
            pact = treaty(a, b)
            if pact.get("peace_by")==b and pact.get("peace_until") and pact["peace_until"]<=turn:
                db.house_relations.update_one({"house":a,"target_house":b},{"peace_by":None,"terms":None})
                announce(a,b,f"Peace offer from {b} expired.")
            if pact.get("peace_by") == a and pact.get("relation") == "war":
                view = front(a,b,pact,turn)
                offer = pact.get("terms")
                if offer:
                    from game.warfare import acceptable
                    if acceptable(offer,view,b):
                        try:
                            message = settle(a,b,offer,turn)
                        except ValueError as exc:
                            message = str(exc)
                        else:
                            announce(a,b,message)
                            enemies[a].discard(b)
                            enemies[b].discard(a)
                            continue
                    else:
                        from game.warfare import counterproposal
                        counter=counterproposal(offer,view,b)
                        if counter:
                            db.house_relations.update_one({"house":a,"target_house":b},
                                {"peace_by":b,"terms":counter,"peace_until":turn+28})
                            announce(a,b,f"{b} proposes a compromise. Review the revised terms.")
                            continue
                        message = f"{b} refused the demands. Their council prefers to continue fighting."
                    db.house_relations.update_one({"house":a,"target_house":b},
                        {"peace_by":None,"terms":None,"retry":turn+7})
                    announce(a,b,message)
                elif negotiation.margin(view, council_plan(b), a, pact, reverse=True) >= 0:
                    announce(a, b, peace(a, b, turn))
                    enemies[a].discard(b)
                    enemies[b].discard(a)
                else:
                    db.house_relations.update_one({"house": a, "target_house": b},
                                                  {"peace_by": None, "retry": turn + 7})
                    announce(a, b, f"{b} refused peace. Their council wants to continue fighting. Try again in seven days.")
    if replies:
        return events

    coast = naval.coastline()
    for pid,p in land.items():
        p["coastal"] = pid in coast
    for a in active:
        towns = estates[a]
        houses[a]["realm_metrics"] = dict(
            ports=sum(naval.ready(p) for p in towns if p["coastal"]),
            trade=sum(naval.merchants(p) for p in towns),
            war=sum(p.get("fleet",{}).get("war",0) for p in towns),
            food=int(sum(p.get("stockpiles",{}).get("Food",0) for p in towns)),
            prosperity=round(sum(p.get("prosperity",0) for p in towns)/len(towns)),
            stable=sum(all(p.get("stockpiles",{}).get(k,0)>=500 for k in ("Food","Wood"))
                       and not p.get("hunger_weeks") for p in towns))
    from game import commerce
    from game.payroll import demobilize, defend_reserve, review_payroll
    imports = commerce.suppliers(turn)
    _,purchases = commerce.buying_history(turn)
    temperatures = forecast(turn,weeks=52)
    plans, output = {}, {}
    accounts = budget(houses,estates,turn)
    prior = {r["_id"]:r for r in db.strategies.snapshot()}
    families = {f["_id"]:f for f in db.dynasties.find()}
    allies = {a:set() for a in active}
    dependencies = {a:Counter() for a in active}
    for pact in db.house_relations.find({"relation":"ally"}):
        if pact["house"] in allies:
            allies[pact["house"]].add(pact["target_house"])
            allies[pact["target_house"]].add(pact["house"])
    from game import trade_terms
    from game.logistics import Logistics
    supply = Logistics({p["id"]:p for p in db.province_details.snapshot()}).plan(({},{}))
    agreements = list(db.trade_agreements.find())
    obligations = trade_terms.obligations(agreements)
    catalog, tiers = build_building_index(load_buildings())
    sizes = {n:sum(force.values()) for n,force in conflicts.forces(land.values(),moving).items()}
    vassals = defaultdict(list)
    for noble in houses.values():
        vassals[noble.get("overlord_id")].append(noble["name"])
    contracted = {}
    for deal in agreements:
        left = trade_terms.remaining(deal)
        if left >= 8:
            for _,pid,good,n in trade_terms.goods(deal):
                imports_by_good = contracted.setdefault(pid, {})
                imports_by_good[good] = imports_by_good.get(good,0)+n

    from game.visibility import Intelligence
    intel = Intelligence(land,graph,moving,coast)
    freight = list(db.military_freight.snapshot())
    arrivals = {}
    incoming = Counter()
    for trip in db.caravans.snapshot():
        if not trip.get("ships"):
            freight.append(trip)
        if land.get(trip["destination"],{}).get("house")==trip.get("receiver"):
            incoming[trip["destination"],trip["resource"]] += trip["amount"]
            if trip["sender"]==trip["receiver"] and not trip.get("blocked_by_siege"):
                eta = str(travel.eta(trip,land))
                times = arrivals.setdefault(trip["destination"],{}).setdefault(trip["resource"],{})
                times[eta] = times.get(eta,0)+trip["amount"]
        if trip.get("receiver") in dependencies and trip.get("sender") in active:
            dependencies[trip["receiver"]][trip["sender"]] += 20
    from game.merchant_fleets import pickup_holds
    merchant_holds,_=pickup_holds(places=land)
    for a in rivals:
        h = houses[a]
        f = families.get(h["id"])
        if not f:
            continue
        leader = head(f,month(date_for(turn))) or f["people"][f["ruler"]]
        threats = enemies[a] | {n for n in borders[a] if houses[n].get("warning")==a}
        plans[a], made = deliberate(h,f,leader,estates[a],temperatures,turn,borders[a],houses,
                                    power,enemies[a],allies[a] & contacts[a],dependencies[a],threats,prior.get(h["id"]),
                                    (contacts[a] | enemies[a] | allies[a]) & set(active),supply=supply)
        trade_terms.apply_obligations(plans[a]["assessment"]["towns"],obligations,arrivals)
        for pid,report in plans[a]["assessment"]["towns"].items():
            held={g:n for (town,g),n in merchant_holds.items() if town==pid and n>0}
            if held:
                report['merchant_reserved']=held
                for g,n in held.items():
                    report['targets'][g]=report['targets'].get(g,0)+n
                    report['pledged'][g]=report['pledged'].get(g,0)+n
        mobilization.muster_site(h,estates[a],plans[a]["assessment"],catalog,graph)
        commerce.review(plans[a],prior.get(h["id"]),imports[a],turn)
        for pid,report in plans[a]["assessment"]["towns"].items():
            previous = prior.get(h["id"],{}).get("assessment",{}).get("towns",{}).get(pid,{})
            report["metal_stress"] = garrisons.metal_stress(report,previous,land[pid])
            report["supply_routes"] = {
                good:dict(route,age=route.get("age",0)+1)
                for good,route in previous.get("supply_routes",{}).items()
                if route.get("age",0)<8 and land.get(route["source"],{}).get("house")==a
                and not land[route["source"]].get("siege")
            }
            report["contracted"] = contracted.get(pid,{})
            report["purchases"] = {g:purchases[a,pid,g] for g in commerce.GOODS if (a,pid,g) in purchases}
        from game.planning import plan_metal_supply
        plan_metal_supply(estates[a],plans[a]["assessment"]["towns"],graph)
        from game.industry import prepare
        for town in estates[a]:
            previous = prior.get(h["id"],{}).get("assessment",{}).get("towns",{}).get(town["id"],{})
            prepare(town,plans[a]["assessment"]["towns"][town["id"]],catalog,previous)
        storehouse.manage(estates[a],plans[a]["assessment"]["towns"],graph,incoming)
        supervise(plans[a],estates[a],accounts[h["id"]],enemies[a])
        relief.assess(plans[a],estates[a],prior.get(h["id"]))
        output.update(made)
    from game.industrial_growth import markets
    markets(plans,borders,land)
    from game import maritime_ai
    maritime_ai.investment(land,houses,plans,graph,coast,turn)
    from game.sea_supply import Shipping
    shipping = Shipping(land)
    forecasts = WarForecast(houses,estates,plans,power,allies,enemies,contacts,graph,units,turn,db.marriages.snapshot(),intel)
    for a in plans:
        h = houses[a]
        ambitions.prepare(plans[a],h,houses,power,prior.get(h["id"]),forecasts)
    for a in plans:
        garrisons.review(estates[a],graph,land,houses,plans,enemies[a],allies[a],intel.orders(a))
        mobilization.goals(houses[a],estates[a],plans[a],sizes,borders[a],vassals[houses[a]["id"]],enemies[a],power)
        defend_reserve(plans[a], estates[a], houses[a])
    for battle in db.battles.find({"turn":turn}):
        winner,loser = battle["attacker"],battle["defender"]
        if not battle.get("won"):
            winner,loser = loser,winner
        project = plans.get(winner,{}).get("project",{})
        if project.get("goal")=="Avenge a grievance" and project.get("focus")==loser:
            project["victory"] = True
    def loot(a, target):
        if not plans.get(a) or not plans[a]["assessment"]["needs"]:
            return 0,None
        desperate = plans[a].get("distress_weeks",0)>=3
        if not desperate and not target.get("walls"):
            return 0,None
        if target["id"] not in output:
            output[target["id"]] = planned_flows(target,district_plan(target))["production"]
        if desperate and not target.get("siege") and not target.get("occupation"):
            # Unfortified land can sustain an occupation, but offers no siege income.
            production = output[target["id"]]
            for request in plans[a]["relief"]:
                good = request["good"]
                if production.get(good,0)>0 and not (good=="Food" and target.get("hunger_weeks")):
                    return min(60,round(production[good])),good
            return 0,None
        return raid_value(plans[a],target,output[target["id"]])

    # Prepare against eligible neighbors before a formal ultimatum, including
    # when scattered forces or food shortages currently prevent an attack.
    for a,plan in plans.items():
        h=houses[a]
        old=prior.get(h["id"],{})
        plan["support_requested"]=old.get("support_requested",-10000)
        if h.get("royal") or enemies[a] or h.get("revolt_due"):
            objective=old.get("invasion") or old.get("war_objective",{})
            if objective.get("enemy") in enemies[a] and owners.get(objective.get("target"))==objective["enemy"]:
                plan["war_objective"]=objective
            continue
        options={b for b in borders[a] if not houses[b].get("royal") and b not in allies[a]
                 and b not in enemies[a] and get_house_relation(a,b)=="neutral"
                 and not conflicts.comrades(a,b) and turn>=treaty(a,b).get("retry",0)}
        mobilization.prepare_front(h,estates[a],plan,old,options,graph,land,turn,loot)

    # Occupied land remains contested until its garrison secures it.
    contested = {p["occupation"]["original"] for p in land.values() if p.get("occupation")}
    for a, b in combinations(sorted(houses), 2):
        if ((not estates[a] and a not in contested) or (not estates[b] and b not in contested)) and get_house_relation(a, b) == "war":
            pact = treaty(a,b)
            if pact.get("secondary"):
                conflicts.remove_landless(pact, a if not estates[a] and a not in contested else b, turn)
                continue
            winner = a if estates[a] else b
            message = peace(a,b,turn,winner=winner,forced=True)
            announce(a, b, message)
    for a, b in combinations(active, 2):
        if b not in enemies[a]:
            continue
        pact = treaty(a,b)
        if pact.get("relation")!="war" or pact.get("secondary") or pact.get("vote"):
            continue
        left,right = conflicts.sides(a,b,pact)
        sides = set(left+right)
        if a in rivals and b in rivals:
            if any((p.get("occupation") or {}).get("original") in sides and p["occupation"]["weeks"]<4
                   for member in sides for p in estates[member]):
                continue
            view = front(a,b,pact,turn)
            first = negotiation.margin(view, plans.get(a,{}), b, pact)
            second = negotiation.margin(view, plans.get(b,{}), a, pact, reverse=True)
            goal=pact.get("aim") or {}
            offer=war_aims.settlement(pact,view,second if goal.get("actor")==a else first)
            if offer:
                message=settle(goal["actor"],goal["enemy"],offer,turn)
                if sides & players:
                    events.append(diplomatic_report("alert",message,a,"Military"))
                for x in left:
                    for y in right:
                        if get_house_relation(x,y)!="war":
                            enemies[x].discard(y)
                            enemies[y].discard(x)
                continue
            payment = negotiation.agreement(first, second, house_gold(a), house_gold(b))
            if payment is not None:
                if payment:
                    recipient, payer = (a,b) if payment > 0 else (b,a)
                    terms = dict(provinces=[], gold=abs(payment), tribute=0)
                    message = settle(recipient,payer,terms,turn)
                else:
                    winner = None
                    if pact.get("reason") in negotiation.REBELLIONS:
                        monarch = a if houses[a].get("royal") else b
                        if (view["score"] if monarch == a else -view["score"]) >= 25:
                            winner = monarch
                    message = peace(a,b,turn,winner=winner)
                if sides & players:
                    events.append(diplomatic_report("alert",message,b if players.intersection(left) else a,"Military"))
                else:
                    announce(a,b,message)
                for x in left:
                    for y in right:
                        if get_house_relation(x,y)!="war":
                            enemies[x].discard(y)
                            enemies[y].discard(x)
        elif (a in players) != (b in players):
            player, rival = (a, b) if a in players else (b, a)
            response = treaty(player, rival)
            if not response.get("peace_by") and response.get("retry", 0) <= turn:
                leverage = front(rival,player,response,turn)
                willingness = negotiation.margin(leverage, plans.get(rival,{}), player, response)
                demands = None
                goal=response.get("aim") or {}
                if goal.get("actor")==rival and (war_aims.held(goal) or
                        goal["kind"] in ("gold","goods","submission") and
                        leverage["leverage"]>=goal["value"] and goal.get("gold",0)<=leverage["purse"] and
                        (goal["kind"]!="submission" or houses[player].get("overlord_id")==houses[rival]["id"])):
                    demands=war_aims.terms(goal)
                    demands["provinces"]=[pid for pid in demands["provinces"] if land[pid].get("occupation")]
                elif willingness < 0:
                    from math import ceil
                    if leverage["leverage"] < -willingness:
                        continue
                    demands = dict(provinces=[], gold=0, tribute=0)
                    if leverage["leverage"] >= 25 and leverage["held"]:
                        demands["provinces"] = [leverage["held"][0]["id"]]
                        if cost(demands) > leverage["leverage"]:
                            demands["provinces"] = []
                    demands["gold"] = max(0, ceil((-willingness - cost(demands)) * 5))
                    if demands["gold"] > leverage["purse"]:
                        continue
                db.house_relations.update_one({"house":player, "target_house":rival},
                                              {"peace_by":rival, "terms":demands,"peace_until":turn+28})
                announce(player, rival, f"{rival} offers peace. Respond in Diplomacy.")

    launches = {}
    for a in rivals:
        h = houses[a]
        plan = plans.get(a)
        style = profile(h)
        start = h.get("council_start", turn)
        weeks = (turn - start) // 7
        previous = h.get("warning")
        prior_order = h.get("preparation")
        order = None
        openings = {}
        warning = None
        grace = {"Defensive": 12, "Pragmatic": 7, "Expansionist": 4}[style]
        eligible = not h.get("royal") and not h.get("revolt_due") and not enemies[a] and weeks >= grace and power[a]
        desperate = bool(plan and plan.get("distress_weeks",0)>=3)
        bold = bool(plan and plan["traits"].get("aggression",50)>=65)
        if eligible and plan and h.get("outlook"):
            if not desperate and (plan["emergency"] or plan["assessment"]["health"]["food"] < 25):
                record(plan, "Postponed expansion Â· critical food reserves", True)
                eligible = False
            elif families[h["id"]].get("scheme",{}).get("kind")=="justify":
                eligible = False
            elif not (previous or plan.get("claim_target") or plan["diplomacy"] or plan["strategic"] or plan["expansion"] or plan.get("invasion")):
                eligible = False
        if eligible:
            threshold = {"Defensive": 1.7, "Pragmatic": 1.15, "Expansionist": 0.85}[style]
            options = [b for b in borders[a] if not houses[b].get("royal") and get_house_relation(a, b) == "neutral"
                       and (not enemies[b] or (plan and plan["traits"]["honor"]<50 and
                            plan["traits"]["ambition"]+plan["traits"]["cunning"]>=120
                            and not (allies[a] & allies[b])))
                       and not conflicts.comrades(a,b) and turn >= treaty(a, b).get("retry", 0)
                       and not ultimatums.protected(a,b,turn)
                       and (not ultimatums.pending(a,b) or (prior_order and prior_order["enemy"]==b))]
            if bold:
                threshold=max(.8,threshold-.2)
            if prior_order:
                age=turn-prior_order["started"]
                stalled=turn-prior_order.get("last_progress",prior_order["started"])
                options = [b for b in options if b==prior_order["enemy"] and age<=26*WEEK and stalled<=16*WEEK]
            balances = {b:forecasts.balance(a,b) for b in options}
            options = [b for b in options if balances[b][0] >= threshold * balances[b][1]]
            if plan:
                ranked = []
                for b in sorted(options):
                    lesson = plan.get("lessons",{}).get(b,{})
                    if lesson.get("recover"):
                        record(plan,f"Rebuilding after {lesson['failures']} failed campaigns against {b}",True)
                        continue
                    opening = prewar.objective(a,houses[b],estates[a],land,graph,plan,units,intel,loot,prior_order)
                    if not opening or (desperate and opening["value"]<=0):
                        record(plan,f"Cannot attack {b} Â· no safe target for field troops",True)
                        continue
                    openings[b] = opening
                    authorized = (houses[b]["id"] in h.get("writs",{}) or houses[b]["id"] in h.get("claims",{})
                                  or bool(db.authorizations.find_one({"actor":a,"target":b,"cause":"land"})))
                    ours, theirs = balances[b]
                    rating = war_value(plan,b,ours/max(1,theirs),authorized,opening["value"])
                    if desperate:
                        rating += min(55,25+3*plan["distress_weeks"])
                    rating = ambitions.evaluate_war(plan,b,rating,authorized,estates[b],houses,
                                                      enemies,allies,power,prior,turn,balance=balances[b])
                    prize=war_aims.land_value(land[opening["target"]],houses[b])
                    stake=round(min(12,prize/4)-opening["required"]/60)
                    rating+=stake
                    opportunity=plan["opportunities"][-1]
                    opportunity["factors"]["Settlement value less mobilization cost"]=stake
                    opportunity["score"]=rating
                    staging=plan.get("invasion",{})
                    if staging.get("target")==opening["target"] and mobilization.assembled(
                            staging,land,plan["assessment"]["towns"],units,bold):
                        rating+=8
                    wait = plan["war_threshold"]-(8 if bold else 0)
                    if rating >= wait:
                        ranked.append((rating,b))
                    else:
                        record(plan,f"War with {b} scored {rating} vs waiting {wait}",True)
                options = [b for _,b in sorted(ranked,reverse=True)]
            if plan and plan.get("claim_target") in options:
                options = [plan["claim_target"]]
            if prior_order and options and prior_order["enemy"] in openings:
                order = dict(prior_order,**openings[prior_order["enemy"]])
                if not order.get("aim"):
                    order["aim"]=war_aims.plan_goal(a,order,plan,turn)
                order["phase"] = prewar.review(order,a,houses[order["enemy"]],plan,land,units,intel,turn)
            if order and ultimatums.pending(a,order["enemy"]):
                warning=order["enemy"]
                order["phase"]="Awaiting diplomatic response"
            if order and order["phase"]=="Ready" and previous==order["enemy"]:
                cause=order["aim"]["cause"]
                declare(a,previous,"Objective: "+order["aim"]["label"]+".",cause,order["aim"])
                plan["war_objective"] = dict(plan["invasion"])
                plan["military"] = True
                launches[a] = order
                guest = prewar.honor(order,turn,players)
                if guest:
                    enemies[guest].add(previous)
                    enemies[previous].add(guest)
                order = None
                if plan:
                    plan["campaigns"][previous] = turn
                    plan["claim_target"] = None
                    record(plan,f"Declared war on {previous} Â· {REASONS[cause]}")
            elif order:
                if order["phase"]=="Ready":
                    warning = order["enemy"]
                    traits=plan["traits"]
                    surprise=traits.get("cunning",50)+traits.get("aggression",50)-traits.get("honor",50)>155
                    if not surprise:
                        try:
                            ultimatums.submit(order["aim"],turn,prepared=True)
                        except ValueError:
                            announce(a,warning,f"{a} is mobilizing against {warning}. War is possible in seven days.",category="military")
                        else:
                            order["phase"]="Awaiting diplomatic response"
                            announce(a,warning,f"{a} demands terms: {order['aim']['label']}. Review in Diplomacy within four weeks.")
            elif options and openings:
                warning = options[0]
                rival_id = houses[warning]["id"]
                if (plan and h.get("outlook") and rival_id not in h.get("claims",{})
                        and rival_id not in h.get("writs",{}) and not plan.get("claim_target")
                        and h["treasury"]>=plan["budget"]["reserve"]+75 and plan["traits"]["cunning"]+plan["traits"]["patience"]+plan["skills"]["intrigue"]*4 >= 120
                        and prepare_claim(h,families[h["id"]],houses[warning],plan,turn)):
                    warning = None
                else:
                    order = dict(openings[warning],started=turn,lead=2 if bold else 4,
                                 phase="Scouting and coordinating")
                    order["aim"]=war_aims.plan_goal(a,order,plan,turn)
                    prewar.seek_support(order,a,forecasts,houses,plans,enemies,turn)
                    prewar.camps.open_site(prewar.camp(order,a),land)
                    if order.get("pledge"):
                        record(plan,order["pledge"]["recipient"]+" pledged support against "+warning)
                    warning = None
        if prior_order and not order:
            prewar.camps.close(prewar.camp(prior_order,a))
        if order:
            plan["military"] = True
            record(plan,order["phase"]+" for "+land[order["target"]]["name"])
        h["preparation"] = order
        h["warning"] = warning
        db.houses.update_one({"name": a}, {"council_start": start, "warning": warning, "preparation":order})

    from game import war_objectives
    from game.march_supply import Network
    resupply = Network(land,graph,plans,players,moving)
    evaluated = set()
    priorities,protected,reviews = war_objectives.coordinate(turn,houses,plans,land,graph,moving)
    paused = field_command.reserved_targets(turn)
    calls={pid:field_command.siege_call(p,intel,units) for pid,p in land.items() if p.get("siege")}
    resources = load_schema_defaults()["resources"]
    for a in rivals:
        h = houses[a]
        plan = plans.get(a)
        if plan:
            enemy = min(enemies[a],default=None)
            plan["stage"] = stage(plan,h.get("warning") if not enemy else None,enemy)
            if not enemy and not h.get("warning") and not plan["emergency"]:
                plan["stage"] = next(iter(plan["readiness"]["reasons"]),plan["project"]["action"])
            if plan.get("claim_target") and not enemy and not h.get("warning"):
                plan["stage"] = "Review the claim and border defenses of " + plan["claim_target"]
        if h.get("preparation"):
            order=h["preparation"]
            plan["stage"]=order["phase"]+" for "+land[order["target"]]["name"]
        seat = next((p for p in estates[a] if p["id"] == h.get("capital_province_id")),
                    max(estates[a], key=lambda p: p.get("population", 0)))

        def issue(p, kind, *, march_plan=None, **payload):
            command = dict(command_type=kind, payload=payload, province_id=p["id"],
                           house_name=a, house_id=h.get("id"), owner_id=h.get("owner_id"))
            result = apply_house_command(command, set(graph), resources, catalog, tiers, adjacency=graph, march_plan=march_plan)
            if plan:
                item = payload.get("building_name") or payload.get("unit_id") or land.get(payload.get("to_province_id"),{}).get("name","")
                record(plan,f"{p['name']} Â· {kind.replace('_',' ')} {item}",result["status"]!="completed")
            return result["status"] == "completed"

        if a in launches:
            order = launches[a]
            base = land[order["base"]]
            pid = order["target"]
            if issue(base,"march",force=order["force"],to_province_id=pid,
                     target_house=order["enemy"],attack=True):
                base["units"]=dict(Counter(base["units"])-Counter(order["force"]))
                plan["stage"]="Opening march on "+land[pid]["name"]
                record(plan,plan["stage"])
                evaluated.add(a)
        traffic = intel.traffic(a,freight)
        active_march = next((m for m in moving if m.get("owner_house")==a),None)
        if plan:
            # Warnings and declarations may have changed during this council.
            garrisons.review(estates[a],graph,land,houses,plans,enemies[a],allies[a],intel.orders(a))
            war_objectives.reinforce(plan["assessment"]["towns"],protected[a],land)
            mobilization.goals(h,estates[a],plan,sizes,borders[a],vassals[h["id"]],enemies[a],power)
            reports = plan["assessment"]["towns"]
            cut = None
            if not h.get("preparation") and not enemies[a] and not active_march and not plan["flags"].get("threats"):
                cut = garrisons.reduce_upkeep(estates[a],reports,graph,units,issue)
            staging = h.get("preparation") and plan.get("invasion",{}).get("committed")
            if (plan["military"] and (not active_march or staging) and not cut and a not in launches
                    and (not h.get("preparation") or staging)):
                transfer = (mobilization.organize(estates[a],reports,graph,units,plan) if h.get("preparation")
                            else garrisons.redeploy(estates[a],reports,graph,units))
                if not transfer and not h.get("preparation") and not plan["emergency"]:
                    transfer=mobilization.organize(estates[a],reports,graph,units,plan)
                if transfer:
                    _,source,dest,force,reason = transfer
                    if issue(source,"march",force=force,to_province_id=dest["id"],target_house=a,attack=False):
                        guard = reports[dest["id"]]["guard"]
                        guard["pending"] += sum(force.values())
                        guard["shortage"] = max(0,guard["shortage"]-sum(force.values()))
                        plan["stage"] = f"Reinforce {dest['name']} Â· {reason}"
                        record(plan,plan["stage"])
                        # Use the smaller roster for the recruiting decision below.
                        source["units"] = dict(Counter(source["units"])-Counter(force))
        raised = plan and review_payroll(h, plan, estates[a], turn, issue)
        for place in estates[a]:
            if not place.get("siege") and not place.get("occupation"):
                if plan and plan.get("distress_weeks") and not raised and (turn//7+sum(map(ord,h["id"])))%4==0:
                    rate = relief.tax_target(place,plan)
                    if rate!=place.get("tax_rate",25):
                        issue(place,"set_tax_rate",tax_rate=rate)
                elif plan and not raised and turn>=91 and (turn//7+sum(map(ord,h["id"])))%13==0:
                    rate = place.get("tax_rate",25)
                    if rate>15 and (place.get("stability",50)<15 or place.get("hunger_weeks")
                                    or plan["ambitions"][0]=="Develop the estates" and h["treasury"]>plan["budget"]["reserve"]):
                        issue(place,"set_tax_rate",tax_rate=rate-5)
                    elif (rate<35 and not plan["budget"].get("seek_sales") and place.get("stability",0)>45 and not plan["emergency"]
                          and h.get("treasury",0)<plan["budget"]["reserve"]):
                        issue(place,"set_tax_rate",tax_rate=rate+5)
                report = plan["assessment"]["towns"][place["id"]] if plan else {}
                pid = place["id"]
                if plan and graph[pid] and not travel.has_road(place):
                    links = sum(travel.has_road(land[n]) for n in graph[pid] if n in land)
                    report["road_priority"] = (min(42,traffic[pid]*7) + min(16,links*8)
                        + 12*(place is seat) + 10*(pid in coast) + 8*(len(graph[pid])>=4))
                if (not plan or plan["economy"] or report.get("maritime") or report.get("recovery") or report.get("bottleneck") or report.get("workforce_plan") or report.get("saving_housing")
                        or place.get("hunger_weeks") or plan["assessment"]["needs"]
                        or report.get("guard",{}).get("shortage") or report.get("first_barracks")
                        or (plan.get("recruitment",{}).get("remaining") and any("Barracks" in b for b in place.get("buildings",[])))):
                    plan_settlement(place, place is seat, enemies[a], issue, catalog, units, temperatures, plan,
                                    coastal=place["id"] in coast)
        if active_march and plan:
            town = land.get(active_march.get("destination_province_id"),{})
            plan["stage"] = ("Besieging " if active_march.get("besieging") else "Marching to ") + town.get("name","the border")
        if a in launches or (plan and not plan["military"]):
            continue
        evaluated.add(a)
        # Leave a home guard and never strip a threatened garrison.
        threats = {m["destination_province_id"] for m in intel.orders(a) if m.get("attack") and m.get("owner_house") in enemies[a]}
        targets = []
        for p in estates[a]:
            if not enemies[a] or p["id"] in threats:
                continue
            report = reports[p["id"]] if plan else {}
            if report.get("guard",{}).get("pending"):
                continue
            force = garrisons.available(p,report,campaign=True)
            if not force:
                continue
            routes = army_routes(p["id"], a, graph, {}, owners)
            if p["id"] in shipping.ports.get(a,()) and shipping.capacity(p["id"]):
                from game import troop_transport
                shores = [i for i in shipping.coast if owners.get(i) in enemies[a]
                          and turn != treaty(a,owners[i]).get("since")]
                expedition = force
                while expedition and shores:
                    options = troop_transport.routes(shipping,p["id"],a,expedition,units,routes,
                                                      destinations=shores,reserves=report.get("targets",{}))
                    for pid,trip in options.items():
                        target = intel.town(a,land[pid])
                        defenders = target.get("units") or {}
                        value,good = loot(a,target)
                        if target.get("siege") and not target.get("fogged") and (calls.get(pid) or {}).get("secure"):
                            continue
                        if (a,pid) in paused and not (target.get("siege") and not target.get("fogged") and calls.get(pid)):
                            continue
                        if target.get("siege"):
                            if not field_command.relief(a,expedition,target,units,trip["weeks"]):
                                continue
                        elif not ready(expedition,defenders,units,houses[target["house"]],target,plan,value):
                            continue
                        score = 100+value-4*trip["weeks"]+target.get("population",0)/1000
                        if target.get("siege"):
                            score+=field_command.response_bonus(calls.get(pid),a,plan or {},trip["weeks"])
                        score -= strength(defenders,expedition,units)/max(1,strength(expedition,defenders,units))
                        if plan:
                            score += commerce.land_value(plan,target)
                            if plan.get("war_objective",{}).get("target")==pid:
                                score += 50
                        score += priorities[a][pid]
                        if pid in shipping.ports.get(target["house"],()):
                            score += 25
                        if score>0:
                            targets.append((score,p,target,expedition,True,None))
                    shores = [i for i in shores if i not in options]
                    expedition = {u:n//2 for u,n in expedition.items() if n>=2}
            times = supply_range.coverage(a,estates[a],land,graph,force,units,db.restrictions.snapshot(),reports if plan else None,shipping)
            distant = {pid for pid,path in routes.items() if owners[pid] in enemies[a]
                       and supply_range.exposure(path,times)>supply_range.CARRY}
            alternatives = resupply.routes(a,p["id"],force,units,distant) if distant else {}
            for pid, path in routes.items():
                march_plan = None
                b = owners[pid]
                if b not in enemies[a] and (plan or b!=a):
                    continue
                target = intel.town(a,land[pid])
                defenders = target.get("units") or {}
                if target.get("siege") and not target.get("fogged") and (calls.get(pid) or {}).get("secure"):
                    continue
                if (a,pid) in paused and not (target.get("siege") and not target.get("fogged") and calls.get(pid)):
                    continue
                if b in enemies[a]:
                    if turn == (db.house_relations.read(house=a,target_house=b) or {}).get("since"):
                        continue
                    value, good = loot(a,target)
                    weeks = supply_range.exposure(path,times)
                    if pid in alternatives:
                        path,stops = alternatives[pid]
                        if stops:
                            march_plan = (path,list(stops))
                            weeks = next(iter(stops.values()))
                    if weeks > supply_range.CARRY:
                        if plan:
                            record(plan,f"{target['name']} beyond supply range",True)
                        continue
                    if plan:
                        # A desperate house may seize the missing good at an adjacent fort.
                        # All other supplies must still cover the campaign.
                        seize = good if value and target.get("walls") and defenders and len(path)==2 and report["stock"].get(good,0)==0 else None
                        missing = garrisons.supply_problem(report,force,units,weeks,existing=True,
                                                             urgent=bool(seize or (value and len(path)==2 and plan.get("distress_weeks",0)>=3)),seize=seize)
                        if missing:
                            record(plan,f"{p['name']} Â· insufficient {missing} for {weeks} weeks between supplies",True)
                            continue
                    attack = strength(force, defenders, units)
                    defense = strength(defenders, force, units)
                    if not can_join(a,target):
                        continue
                    if target.get("siege"):
                        eta = field_command.arrival(force,units,path,land)
                        if not field_command.relief(a,force,target,units,eta):
                            continue
                    elif not ready(force,defenders,units,houses[b],target,plan,value):
                        if plan:
                            record(plan, f"{target['name']} Â· insufficient force against its defenses",True)
                        continue
                    score = 100 + value - 4 * len(path) + target.get("population", 0) / 1000 - defense / attack
                    if plan:
                        score += commerce.land_value(plan,target)
                        # A secured enemy port can become a forward depot.
                        if pid in shipping.ports.get(b, ()) and any(
                                shipping.capacity(src) and shipping.passage(src,pid)
                                for src in shipping.ports.get(a, ())):
                            score += 25
                        if plan.get("war_objective",{}).get("target")==pid:
                            score += 50
                    score += priorities[a][pid]
                    if target.get("siege"):
                        score+=field_command.response_bonus(calls.get(pid),a,plan or {},eta)
                    if plan and plan["project"].get("place")==target["id"]:
                        score += 50
                elif not plan and b == a and not defenders and pid not in threats and any(owners.get(n) in enemies[a] for n in graph[pid]):
                    score = 10 - len(path)
                else:
                    continue
                from game.world import military_relation
                violations={owners.get(i) for i in path[1:-1] if owners.get(i) and military_relation(a,owners[i])=="neutral"}
                penalty=sum(15+max(0,(plan or {}).get("views",{}).get(n,{}).get("opinion",0)) for n in violations)
                if score>penalty:
                    targets.append((score-penalty, p, target, force,False,march_plan))
        if not targets and plan and not active_march:
            from game.campaign_ai import border_order
            border_order(a,estates[a],plan,graph,land,enemies[a],allies[a],units,output,turn,intel)
        if targets:
            _, source, target, force, by_sea, march_plan = max(targets, key=lambda item: item[0])
            b = target["house"]
            if issue(source, "march", march_plan=march_plan, by_sea=by_sea, force=force, to_province_id=target["id"], target_house=b, attack=b != a):
                if plan and b != a:
                    value, good = loot(a,target)
                    plan["stage"] = f"March on {target['name']}" + (f" to seize {good}" if value else "")
                    record(plan,plan["stage"])
                if b in players:
                    number = sum(force.values())
                    announce(a, b, f"{a} is marching on {target['name']} with {number} unit{'s' if number != 1 else ''}.", target["id"], "military")
    war_objectives.report_orders(reviews,evaluated)
    council_updates = {}
    for a,plan in plans.items():
        if (not plan["opportunities"] and not plan["strategic"] and not plan["diplomacy"]
                and prior.get(houses[a]["id"],{}).get("leader")==plan["leader"]):
            plan["opportunities"] = (prior.get(houses[a]["id"]) or {}).get("opportunities",[]) if not plan["flags"]["enemies"] else []
        for pid,r in plan["assessment"]["towns"].items():
            reserve = r.get("industrial_reserve",{})
            if reserve or land[pid].get("industrial_reserve"):
                db.province_details.update_one({"id":pid},{"industrial_reserve":
                    dict(house=a,goods=reserve,needs=r.get("recovery_bill",{})) if reserve else {}})
            if any(s["source"]=="Metal" for s in r.get("processing",[])):
                direct = r["use"].get("Metal",0)-sum(s["used"] for s in r["processing"] if s["source"]=="Metal")
                floor = max(0,direct)*8+r.get("pledged",{}).get("Metal",0)
                # Keep a stock for construction, sales and household demand, then
                # make metal available to other towns instead of hoarding tools.
                tools = max(200,r["targets"].get("Tools",0),16*(r["use"].get("Tools",0)
                            +r.get("exports",{}).get("Tools",0)))
                db.province_details.update_one({"id":pid},{"smith_reserve":{
                    "house":a,"amount":floor,"tool_target":tools}})
        demobilize(houses[a], plan["budget"], turn)
        hid = houses[a]["id"]
        if hid in prior:
            council_updates[hid] = plan
        else:
            db.strategies.insert_one({"_id":hid,**plan})
    db.strategies.update_batch(council_updates, take_ownership=True)
    return events


def plan_settlement(place, seat, enemies, issue, catalog, units, temperatures, plan=None, *, coastal=False):
    stock = place.get("stockpiles") or {}
    effects = district_plan(place)
    flows = None if plan else planned_flows(place,effects)
    report = (plan["assessment"]["towns"][place["id"]] if plan else
              survey(place,effects,flows,temperatures,war=bool(enemies)))
    if plan and any(s["status"] in ("construction","upgrading") for s in effects["states"]):
        from game.policies import prioritize
        prioritize(place,report,catalog,enemies)
        effects = district_plan(place)
    if coastal and plan and not report.get("recovery"):
        from game import maritime_ai
        if maritime_ai.commission(place,report,plan):
            return
    if coastal and plan and not report.get("recovery") and naval.fishing_plan(place,report,plan,issue,catalog):
        return
    saving = report.pop("saving_housing",False) or bool(report.get("recovery"))
    if (plan and not saving and plan["ambitions"][0]=="Fortify the domain" and not plan["emergency"]
            and (enemies or "Planks" not in report.get("focus",[]) or report["production"].get("Planks",0))
            and not place.get("walls") and not place.get("wall_work") and affordable_wall(place,report)
            and stock.get("Wood",0)>=WALLS[1][1]+report["targets"].get("Wood",0)
            and stock.get("Stone",0)>=WALLS[1][2]+report["targets"].get("Stone",0)):
        record(plan,fortify(place))
        return
    if plan and recover(plan,place,issue,catalog,effects):
        return
    from game.industrial_growth import specialize_labor
    if plan and not plan["emergency"] and specialize_labor(place,report,catalog,effects,issue):
        return
    project = evaluate(place,seat,enemies,catalog,effects,report,
                       plan["assessment"]["needs"] if plan else {},plan)
    if project:
        previous = project["previous"]
        issue(place,"build_upgrade" if previous else "build_start",building_name=previous or project["name"])
    elif (coastal and plan and not saving and not report.get("saving_housing") and not plan["emergency"] and not place.get("hunger_weeks")
          and report["first"].get("Food",99) > 16 and not place.get("shipbuilding")
          and all(s["status"] == "finished" for s in effects["states"])):
        # A wealthy coast can afford a defensive patrol after civilian projects.
        goal = plan["ambitions"][0]
        merchant = False  # Merchant commissions now require demand/payback review.
        if goal=="Lead maritime trade" and not enemies:
            return
        reserves = report["targets"]
        owner = db.houses.read(name=place["house"])
        budget = owner.get("treasury",0) - plan["budget"]["reserve"]
        surplus = {g:n-report.get("use",{}).get(g,0) for g,n in report.get("production",{}).items()}
        kind = naval.affordable_merchant(stock,reserves,budget,surplus) if merchant else "war"
        ship = naval.SHIPS.get(kind)
        if ship and (merchant or all(stock.get(k,0) >= n + reserves.get(k,0) + ship["upkeep"].get(k,0)*26
                                     for k,n in {**ship["materials"],"Food":0}.items())):
            if not naval.ready(place):
                port = catalog["Port"]
                if (report.get("port") and report["workers"] - report["jobs"] >= port["workforce_required"]
                        and all(stock.get(g,0) >= n for g,n in costs(port).items())):
                    from game.industry import upkeep_gap
                    if not upkeep_gap(report,port,{}):
                        issue(place, "build_start", building_name="Port")
            elif ((enemies and not place.get("fleet",{}).get("war")) or
                  ((merchant or goal in ("Establish a fleet","Lead maritime trade","Command the strongest fleet"))
                   and not (naval.merchants(place) if merchant else place.get("fleet",{}).get(kind)))):
                if budget >= ship["gold"]:
                    facilities=naval.yard(place)
                    if facilities["used"]>=facilities["limit"]:
                        return
                    naval.ship_order(place["id"], place["house"], kind, False)
                    record(plan, place["name"] + " Â· Commission " + ship["name"])
                    return
    guard = report.get("guard",{})
    policy = (plan or {}).get("recruitment",{})
    need_field = policy.get("remaining",0)>0
    weeks = policy.get("reserve_weeks",12)
    food = stock.get("Food",0)
    finished = {s["name"] for s in effects["states"] if s["status"]=="finished"}
    if report.get("metal_stress",0)>=4 or guard.get("pending") or (plan and plan["emergency"]) or (len(place.get("units_state",[]))>=effects["benefits"].get("unit_capacity",0) or place.get("hunger_weeks")
            or report["first"].get("Food",99)<=weeks or (not seat and not enemies and not guard.get("shortage") and not need_field)):
        return
    if flows is None:
        flows = planned_flows(place,effects)
    metal_need = flows["consumption"].get("Metal",0)
    count = sum((place.get("units") or {}).values())
    goal = 6 if enemies else 4
    rebuilding = plan and any(r["recover"] for r in plan.get("lessons",{}).values())
    if rebuilding and not enemies and plan["objective"]=="Repair the economy" and count>=400 and not guard.get("shortage"):
        return
    if plan and plan["ambitions"][0] in ("Dominate the marches","Command the strongest army","Expand the demesne",
                                        "Reclaim family land","Lead the kingdom"):
        goal += 2
    if plan and plan["ambitions"][0]=="Build a fortune" and not enemies:
        goal -= 1
    if rebuilding and plan["objective"]=="Defend the realm":
        goal += 1
    if plan and plan["objective"] in ("Defend the realm","Expand holdings","Settle grievances"):
        goal += 1
    if guard:
        # Rear towns raise only the local guard. The seat also recruits field troops.
        goal = max(guard["target"],100*goal if seat or guard["risk"]>=3 else 0)
    # A recruit leaves the civilian workforce when the order starts.
    jobs = project["jobs"] if project else report["jobs"]
    for state in effects["states"]:
        b = catalog.get(state["name"],{})
        if state["status"]=="construction":
            jobs += b.get("workforce_required",0)
        elif state["status"]=="upgrading" and b:
            nxt = next((item for item in catalog.values() if item["class"]==b["class"]
                        and item.get("tier")==b.get("tier",1)+1),b)
            jobs += nxt.get("workforce_required",0)-b.get("workforce_required",0)
    # Count real commitments. A proposed civilian project cannot indefinitely
    # preempt recruitment. Check the output lost after drafting 100 residents.
    floor = policy.get("staffing_floor",.90)
    spare = max(0,place["population"] - floor*jobs/max(.01,get_workforce_ratio()))
    if spare>=100 and not mobilization.safe_draft(report,jobs,place["population"]):
        spare=0
    if not guard:
        goal *= 100
    from game.formations import roster
    _,free=roster(place,place["house"])
    expansion=bool(enemies or (plan and plan.get("traits",{}).get("aggression",0)>=60))
    queued=100*len(place.get("units_state",[]))
    local = guard.get("shortage") and guard["risk"]<3 and not seat
    order=[]
    if policy:
        goal = guard.get("target",0)
        if need_field:
            goal = max(goal,count+queued+policy["remaining"])
        expansion = expansion or policy["expansion"]
    front=(plan or {}).get("invasion",{})
    if guard and front.get("committed") and front["base"]==place["id"]:
        goal=max(goal,guard["target"]+front["required"]-guard["pending"])
    if spare>=RECRUITS_PER_UNIT and count+queued<goal:
        order.append("militia")
    if not local or count>=goal+100:
        if expansion and seat and count>=300 and not place["units"].get("trebuchet") and plan and plan.get("invasion",{}).get("walls"):
            order.extend(["trebuchet","catapult","ram"])
        order.extend(["house_knight","crossbowman","house_footman","house_archer"] if expansion else
                     ["house_pikeman","longbowman","house_spearman","house_archer"])
        if policy.get("economic"):
            order = [uid for uid in ("militia","house_archer","house_spearman") if uid in order]
        if place.get("walls") and not place["units"].get("house_archer") and not need_field:
            order.insert(0,"house_archer")
    if policy and free.get("militia",0)>=100 and "militia" in order and not local:
        # Give an existing company a chance to train before raising another.
        order.remove("militia")
        order.append("militia")
    for uid in order:
        definition = units.get(uid)
        if not definition:
            continue
        if definition["prerequisite"] and free.get(definition["prerequisite"],0)<100:
            continue
        if plan:
            budget = plan["budget"]
            source = units.get(definition["prerequisite"], {})
            extra = definition["weekly_wage"] - source.get("weekly_wage", 0)
            income=budget.get("income",float("inf"))
            deficit=max(0,budget.get("wages",0)+extra-income)
            surplus=plan["assessment"]["treasury"]-budget["reserve"]-weeks*extra
            bridge = plan["traits"].get("aggression",50)>=65 and deficit<=max(1,.2*income) and surplus>=26*deficit
            if budget.get("arrears") or surplus<0 or (deficit and not bridge):
                continue
        if guard and garrisons.supply_problem(report,{uid:100},units,weeks,recruit=True):
            continue
        price = definition["training_cost"]
        upkeep = definition["batch_upkeep"]
        if (upkeep.get("metal") and
                metal_need + upkeep["metal"] > flows["production"].get("Metal",0)+stock.get("Metal",0)/52):
            continue
        reserve = food_target(place,effects,flows,temperatures[:26],upkeep.get("food",0))
        if food < price.get("food",0) + max(200,reserve,report["targets"]["Food"]*.7):
            continue
        if all(stock.get(normalize_resource_key(k),0) >= price.get(k,0)+4*upkeep.get(k,0)
               for k in set(price)|set(upkeep) if k != "food"):
            if issue(place,"train_unit",unit_id=uid,count=1):
                if plan:
                    budget["wages"] = budget.get("wages",0) + extra
                    budget["reserve"] += weeks*extra
                    if policy and not definition["prerequisite"]:
                        policy["remaining"] = max(0,policy["remaining"]-RECRUITS_PER_UNIT)
                return


def reinforce():
    """Respond to a fresh invasion once, even between weekly planning days."""
    attacks = [m for m in db.unit_movements.find({"status":"moving","attack":True})
               if m.get("target_house") and m.get("noticed_at")!=m.get("destination_province_id")]
    if not attacks:
        return []
    units = load_all_units()
    graph = build_province_adjacency(simulation_map())
    from game.visibility import Intelligence
    intel=Intelligence.current(graph)
    attacks=[m for m in attacks if intel.sees(m["target_house"],m)]
    threatened = {m["destination_province_id"] for m in attacks}
    events = []
    for pid in sorted(threatened):
        target = db.province_details.find_one({"id": pid})
        if not target:
            continue
        name = target.get("house")
        house = db.houses.find_one({"name": name})
        if not house or not is_rival(house):
            continue
        invaders = Counter()
        for m in attacks:
            if m["destination_province_id"] == pid and m.get("target_house") == name:
                db.unit_movements.update_one({"_id":m["_id"]},{"noticed_at":pid})
                invaders[m["unit_id"]] += m["count"]
        guard = Counter(target.get("units") or {})
        for march in db.unit_movements.find({"status":"moving","owner_house":name,"destination_province_id":pid}):
            guard[march["unit_id"]] += march["count"]
        if strength(guard, invaders, units) >= strength(invaders, guard, units):
            continue
        plan = db.strategies.find_one({"_id":house["id"]}) or {}
        reports = plan.get("assessment",{}).get("towns",{})
        candidates = []
        for neighbor in sorted(graph.get(pid, set()) - threatened):
            source = db.province_details.find_one({"id": neighbor, "house": name})
            if source and not source.get("is_sea"):
                report = reports.get(neighbor,{})
                free = garrisons.available(source,report,domestic=True,emergency=True)
                local = report.get("guard",{})
                force = Counter()
                for uid,count in free.items():
                    for _ in range(count):
                        trial = force + Counter({uid:1})
                        # An invasion warrants using the reserve, but troops must
                        # survive the march and have rations on arrival.
                        if report and garrisons.supply_problem(report,trial,units,1,existing=True,urgent=True):
                            break
                        if pid in reports and garrisons.supply_problem(reports[pid],trial,units,1,urgent=True):
                            break
                        force = trial
                if force:
                    remaining = local.get("stability",100)-sum(force.values())*STABILITY_PER_UNIT
                    safety = (remaining>=0, remaining>-50, -local.get("risk",0))
                    power = strength(force,invaders,units)
                    adequate = strength(guard+force,invaders,units)>=strength(invaders,guard+force,units)
                    candidates.append(((adequate,safety if adequate else (),power,safety),neighbor,dict(force)))
        if not candidates:
            continue
        _, origin, force = max(candidates)
        command = dict(command_type="march", province_id=origin, house_name=name,
                       owner_id=house.get("owner_id"), payload=dict(
                           force=force, to_province_id=pid, target_house=name, attack=False))
        result = apply_house_command(command, set(graph), [], {}, {}, adjacency=graph)
        if result["status"] == "completed" and any(m.get("owner_id") == PLAYER_ID
                and m["destination_province_id"] == pid for m in attacks):
            events.append(("alert", f"{name} sent reinforcements to {target['name']}.", pid))
    return events
