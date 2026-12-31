"""Political contacts follow current land borders and feudal offices."""
from game.player import PLAYER_ID
from game.world import simulation_map
from game.storage import db
from game.world import build_province_adjacency


def land_neighbors(houses, places=None, graph=None):
    if places is None:
        places = {p["id"]: p for p in db.province_details.snapshot() if not p.get("is_sea")}
    if graph is None:
        graph = build_province_adjacency(simulation_map())
    owners = {pid: p["house"] for pid, p in places.items()
              if not p.get("is_sea") and p.get("house") in houses}
    contacts = {a: set() for a in houses}
    for pid, a in owners.items():
        for other in graph.get(pid, ()):
            b = owners.get(other)
            if b and b != a:
                contacts[a].add(b)
    return contacts


def circles(houses=None, places=None, graph=None):
    if houses is None:
        houses = {h["name"]: h for h in db.houses.find() if h.get("name")}
    contacts = land_neighbors(houses, places, graph)
    for a, h in houses.items():
        for b, peer in houses.items():
            if a != b and (peer.get("royal")
                           or (h.get("region") and h["region"] == peer.get("region"))
                           or (h.get("overlord_id") and h["overlord_id"] == peer.get("id"))
                           or (h.get("id") and peer.get("overlord_id") == h["id"])):
                contacts[a].add(b)
    return contacts


def audience(contacts=None):
    """Include the player's own houses, even when a house loses its last seat."""
    if contacts is None:
        contacts = circles()
    players = {h["name"] for h in db.houses.find({"owner_id": PLAYER_ID})}
    return players.union(*(contacts.get(a, ()) for a in players))
