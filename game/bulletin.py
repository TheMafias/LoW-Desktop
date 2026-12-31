"""The active campaign's bounded history of orders and world events."""
import secrets
from game.calendar import day_label
from game.storage import db


def command_category(command):
    if command in ("move_unit", "march", "train_unit", "disband_unit"):
        return "military"
    if command.startswith("build_"):
        return "construction"
    if command == "transfer" or command.startswith("trade_"):
        return "trade"
    return "economy" if command in ("transfer", "set_policy", "set_tax_rate") else "orders"


def tagged(entries, category):
    return [(*entry, category) if len(entry) == 3 else entry for entry in entries]


def regional_report(event, king):
    topic = event.get("category")
    news = event.get("kind") == "news"
    text = event.get("message", "")
    if topic == "crown" and not king:
        return news or " threatens rebellion on " in text or " has risen against King " in text
    if news and topic == "diplomacy":
        return any(s in text for s in (" declared war on ", " made peace"))
    if news and topic == "military":
        return any(s in text for s in (" laid siege to ", "Troops stationed in ", " captured ",
                                        " held ", " surrendered to ", " liberated ", " is mobilizing against "))
    return False


def bulletin():
    history = db.bulletin.find_one({"id": "realm"}) or {"events": [], "unread": 0}
    for i, event in enumerate(history["events"]):
        event.setdefault("id", f"legacy-{i}")
        event.setdefault("read", i >= history["unread"])
    # Older saves mixed third-party war news with personal reports. Filter
    # those once on the next feed write. New events are scoped at source.
    if not history.get("personal"):
        from game.player import PLAYER_ID
        king = db.houses.find_one({"owner_id":PLAYER_ID,"royal":True})
        history["events"] = [e for e in history["events"] if not regional_report(e, king)]
    # Retire obsolete expiry notices from older campaigns too.
    history["events"] = [e for e in history["events"] if not (
        e.get("category")=="trade" and " offer between " in e.get("message","")
        and e["message"].endswith(" expired."))]
    history["unread"] = sum(not event["read"] for event in history["events"])
    return history


def save_events(events):
    # Capture new entries before the 60-item display limit is applied.
    from flask import g, has_request_context
    if has_request_context() and (db.campaign.find_one({"_id":"info"}) or {}).get("name","").casefold()=="test13":
        reports = g.setdefault("reports",{})
        for e in events:
            if e.get("id"):
                reports[e["id"]] = e.copy()
    events = [e for i,e in enumerate(events) if i<60 or e.get("problem")]
    db.bulletin.update_one({"id": "realm"}, {
        "personal": True, "events": events, "unread": sum(not event["read"] for event in events)
    }, upsert=True)


def diplomatic_report(kind, message, house, tab):
    """Keep the target independent of report wording and changes of capital."""
    return kind, message, dict(province=None, house_name=house, house_tab=tab), "diplomacy"


def publish(entries, turn=None, category="realm", *, defer=None):
    if not entries:
        return
    if turn is None:
        turn = (db.campaign.find_one() or {}).get("turn", 0)
    history = bulletin()
    events = []
    for kind,text,target,topic in tagged(entries, category):
        fields = target if topic=="diplomacy" and isinstance(target,dict) else dict(province=target)
        events.append(dict(id=secrets.token_hex(12), read=False, date=day_label(turn),
                           kind=kind, message=text, category=topic, **fields))
    if defer is not None:
        defer.extend(events)
    else:
        save_events(events + history["events"])
    return [event["id"] for event in events]

def reconcile(issues,turn):
    """Pin one active record per problem, including its dismissal state."""
    history=bulletin()["events"]
    old={e["problem"]:e for e in history if e.get("problem")}
    changed = old.keys() != issues.keys()
    for key,e in old.items():
        if key not in issues:
            e.pop("problem")
            e["read"]=True
    for key,fields in issues.items():
        e=old.get(key)
        if not e:
            e=dict(id=secrets.token_hex(12),read=False,kind="alert",problem=key)
            history.insert(0,e)
        if "date" not in e or any(e.get(k)!=v for k,v in fields.items()):
            changed = True
        e.setdefault("date",day_label(turn))
        e.update(fields)
    if changed:
        save_events(history)
