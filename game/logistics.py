"""Army stores, friendly supply lines and control of caravan roads."""
from collections import Counter, defaultdict
from math import ceil

from game.formations import roster
from game.military import armies
from game.player import PLAYER_ID
from game.world import simulation_map
from game.storage import db
from game.world import build_province_adjacency, military_relation
from helpers.units_helper import load_all_units

from game.field import Field, CARRY, cost


class Logistics(Field):
    """One snapshot drives the map forecast and weekly resolution."""

    def __init__(self, places=None):
        self.places = places if places is not None else {p["id"]: p for p in db.province_details.find()}
        self.graph = build_province_adjacency(simulation_map())
        self.controlled = {h["name"] for h in db.houses.find({"owner_id":PLAYER_ID})}
        self.units = load_all_units()
        self.records = {r["_id"]: r for r in db.army_supply.find()}
        self.relations = {}
        self.armies = {}
        self.garrisons = {}
        self.freight_to = defaultdict(list)
        self.charges = defaultdict(list)
        self.stacks = set()
        self.threats = {}
        for pid, place in self.places.items():
            if place.get("is_sea"):
                continue
            local = dict(place)
            for owner in dict.fromkeys(a["owner_house"] for a in place.get("formations", [])):
                groups, free = roster(place, owner)
                if owner == place.get("house"):
                    local["units"] = free
                else:
                    guests = [g for g in local.get("foreign_units", []) if g["owner_house"] != owner]
                    local["foreign_units"] = guests + [dict(owner_house=owner, unit_id=u, count=n)
                                                       for u,n in free.items()]
                for army in groups:
                    self.register(army["id"], army["name"], owner, pid, army["force"])
            # Detached visitors have no banner but still belong to their own supply network.
            visitors = defaultdict(Counter)
            for guest in local.get("foreign_units") or []:
                visitors[guest["owner_house"]][guest["unit_id"]] += guest["count"]
            for owner,force in visitors.items():
                if not +force:
                    continue
                key = f"visitors:{pid}:{owner}"
                self.register(key,owner+" visitors",owner,pid,dict(+force),loose=True)
            self.garrisons[pid] = local
        moving = [m for m in db.unit_movements.find({"status":"moving"}) if m.get("route")]
        for col in armies(moving, self.units):
            self.stacks.update(col["stacks"])
            self.register(col["army_id"], col.get("army_name") or col["owner_house"] + " Army",
                          col["owner_house"], col["current_province_id"], col["force"], col["stacks"])
            if col.get("besieging"):
                self.armies[col["army_id"]]["siege_target"] = col["route"][-1]

        self.prepare()

    def register(self, key, name, owner, pid, force, stacks=None, *, loose=False):
        record = self.records.get(key, {})
        army = dict(id=key, name=name, loose=loose, pid=pid, owner=owner, force=force, stacks=stacks,
                    food=record.get("food", 0), missed=record.get("missed", 0),
                    reserve=CARRY,
                    depot=record.get("depot", ""), stance=record.get("stance", "guard"))
        self.armies[key] = army

    def relation(self, owner, other):
        if owner == other:
            return "self"
        pair = (owner, other)
        if pair not in self.relations:
            self.relations[pair] = military_relation(owner, other)
        return self.relations[pair]

    def intercept(self, trip, used):
        edge=trip["path"][trip.get("step",0):trip.get("step",0)+2]
        return len(edge)==2 and self.crossing(*edge,trip["sender"],trip.get("receiver"))[1]>0

    def host_allows(self,army,stock,bill):
        town = self.places[army["pid"]]
        host,guest = town["house"],army["owner"]
        if (town.get("siege") or not host or host==guest or
                self.relation(host,guest) not in ("ally","vassal")):
            return False
        if any(stock[k]<n for k,n in bill.items()):
            return False
        if host in self.controlled:
            return town.get("supply_guests",{}).get(guest)==host
        # AI hosts only volunteer surplus, never an emergency or construction reserve.
        plan = self.councils.get(host,{})
        report = plan.get("assessment",{}).get("towns",{}).get(army["pid"])
        if not report or plan.get("emergency") or plan.get("views",{}).get(guest,{}).get("opinion",0)<0:
            return False
        return all(stock[k]>=report["targets"].get(k,0)+4*n for k,n in bill.items() if n)

    def plan(self, freight, commit=False):
        # Caravans reserve their cargo first. Do not use production or imports early.
        budget = {}
        for pid, place in self.places.items():
            stock = Counter(place.get("stockpiles") or {})
            for good, _, amount in freight[1].get(pid, []):
                if amount < 0:
                    stock[good] += amount
            budget[pid] = +stock
        self.councils = {}
        if any(self.places[a["pid"]].get("house")!=a["owner"] for a in self.armies.values()):
            names = {h["id"]:h["name"] for h in db.houses.find()}
            self.councils = {names.get(c["_id"]):c for c in db.strategies.snapshot()}
        self.raided_goods={}
        self.supply(budget,commit)
        return self

    def capacity(self,army):
        capacity=Counter()
        for uid,n in army["force"].items():
            capacity.update({k:v*n*CARRY for k,v in cost(self.units[uid],army["active"]).items()})
        return capacity

    def raid_shares(self,army):
        # Stores are pooled. Attribute overflow to the most recent loot first.
        excess=army["stores"]-self.capacity(army)
        result={}
        for source in ("settlement","caravan"):
            loot=army.get(source,Counter())
            sent=loot & excess
            excess-=sent
            result[source]={k:(v,v-sent[k],sent[k]) for k,v in loot.items() if v>0}
        return result

    def raid_tip(self,key):
        army=self.armies[key]
        target=army.get("raid_target")
        if target not in self.places:
            return ""
        record=self.records.get(key,{})
        loss=self.losses.get(key,0)
        casualties=int(sum(army["force"].values())*loss+record.get("raid_fraction",0))
        lines=["",f'{self.places[army["pid"]]["name"]} → {self.places[target]["name"]}',
               f'Raid effectiveness {self.raided.get(target,0):.1%} · Projected losses {casualties} ({loss:.1%})']
        def section(title,goods):
            lines.append(title)
            if goods:
                lines.append("Seized · Retained · Sent home")
                lines.extend(f"{k}   "+ " · ".join(f"{v:,.2f}" for v in amounts) for k,amounts in goods.items())
        section("Settlement · next week",self.raid_shares(army)["settlement"])
        section(f'Caravans intercepted last week · {record.get("interceptions",0)}',record.get("intercept_goods",{}))
        return "\n".join(lines)

    def resolve(self):
        events = []
        for key in self.records.keys() - self.armies.keys():
            r=self.records[key]
            if r.get("owner") and r.get("pid") in self.places and r.get("stores"):
                self.home(r,Counter(r["stores"]))
            db.army_supply.delete_one({"_id":key})
        retreats = set()
        for key, army in self.armies.items():
            missed = 0 if not army["hungry"] else army["missed"] + 1
            lost = 0
            host = self.places[army["pid"]].get("house")
            if (army["owner"] not in self.controlled and not army["stacks"] and host and host!=army["owner"]
                    and not army["path"] and not army["remaining"] and self.relation(host,army["owner"])!="war"):
                retreats.add((army["pid"],host,army["owner"]))
            if missed >= 2:
                lost = self.attrition(army)
            exact=sum(army["force"].values())*self.losses.get(key,0)+self.records.get(key,{}).get("raid_fraction",0)
            if int(exact) and not lost:
                self.attrition(army,int(exact))
            capacity=self.capacity(army)
            intercept_goods=self.raid_shares(army)["caravan"] if army.get("interceptions") else {}
            self.home(army,army["stores"]-capacity)
            stores=army["stores"] & capacity
            row = dict(owner=army["owner"],pid=army["pid"],food=stores["Food"],stores=dict(stores),short=army["short"],missed=missed,
                intercept_goods=intercept_goods,interceptions=army.get("interceptions",0),
                raid_fraction=exact-int(exact),linked=bool(army["path"]),raid_target=army.get("raid_target"),stance=army["stance"])
            db.army_supply.update_one({"_id":key}, row, upsert=True)
            if army["owner"] not in self.controlled:
                continue
            message = None
            if lost:
                message = f"Starvation · {lost} unit{'s' if lost != 1 else ''} lost after {missed} weeks short of food."

            elif army["missed"]:
                message = "Full rations restored."
            elif not army["path"] and self.records.get(key, {}).get("linked", True):
                message = "Supply line cut. Using carried food."
            if message and not missed:
                events.append(("alert" if missed or not army["path"] else "news",
                               army["name"] + " · " + message, army["pid"], "military"))
        self.finish()
        from game.orders import withdraw_visitors
        for pid,host,owner in sorted(retreats):
            house = db.houses.find_one({"name":owner})
            if house:
                count,_ = withdraw_visitors(house,{host},town=pid,only={key for key,a in self.armies.items()
                    if a["pid"]==pid and a["owner"]==owner and not a["path"] and not a["remaining"]})
                if count and host in self.controlled:
                    events.append(("news",f"{owner} withdrew {count} unsupplied units.",pid,"military"))
        return events

    def attrition(self, army, count=None):
        force = Counter(army["force"])
        count = count or ceil(sum(force.values()) / 5)
        losses = Counter()
        for _ in range(count):
            uid = max(force, key=force.get)
            force[uid] -= 1
            losses[uid] += 1
        army["force"]=dict(+force)
        if army["stacks"]:
            for key in army["stacks"]:
                row = db.unit_movements.find_one({"_id":key})
                uid = row["unit_id"]
                lost = min(row["count"], losses[uid])
                losses[uid] -= lost
                remaining = row["count"] - lost
                db.unit_movements.update_one({"_id":key}, dict(count=remaining, status="moving" if remaining else "starved"))
        else:
            place = db.province_details.find_one({"id":army["pid"]})
            groups = []
            for a in place.get("formations",[]):
                if a["id"] != army["id"]:
                    groups.append(a)
                elif +force:
                    groups.append(dict(a, force=dict(+force)))
            changes = {"formations":groups}
            if place["house"] == army["owner"]:
                changes["units"] = dict(Counter(place["units"]) - losses)
            else:
                for group in place["foreign_units"]:
                    if group["owner_house"] == army["owner"]:
                        uid = group["unit_id"]
                        lost = min(group["count"], losses[uid])
                        group["count"] -= lost
                        losses[uid] -= lost
                changes["foreign_units"] = [g for g in place["foreign_units"] if g["count"]]
            db.province_details.update_one({"id":army["pid"]}, changes)
        return count
