"""Shared land and sea contours and permanent crossings in the Sound."""
import math
from collections import defaultdict, deque


def shape_borders(vertices, edges, sides, homes, regions, rocky):
    coast, networks, features = set(), defaultdict(lambda: defaultdict(list)), {}
    inland, shores = {}, set()
    for edge in edges:
        key = edge["id"]
        path = edge["vertexIds"]
        a, b = path[0], path[-1]
        land = [p for p in sides[key] if p in homes]
        if len(land) == 1:
            shores.add(key)
            coast.update((a, b))
        elif len(land) == 2:
            p, q = inland[key] = land
            if homes[p] != homes[q] and regions[p] == regions[q]:
                links = networks[regions[p]]
                links[a].append((b, key))
                links[b].append((a, key))

    # Cut across peninsulas along estate boundaries. Keep one central pass
    # or ford, then restore additional crossings wherever a branch needs one.
    blocked = set()
    for region, links in networks.items():
        best = []
        for start in sorted(coast.intersection(links)):
            queue = deque([(start, [])])
            seen = {start}
            while queue:
                here, route = queue.popleft()
                for neighbor, key in links[here]:
                    if neighbor in seen:
                        continue
                    seen.add(neighbor)
                    extended = route + [key]
                    if neighbor in coast:
                        if len(best) < len(extended) <= 9:
                            best = extended
                    elif len(extended) < 9:
                        queue.append((neighbor, extended))
        if len(best) >= 3:
            features.update(dict.fromkeys(best, "ridge" if region in rocky else "river"))
            blocked.update(best)
            blocked.remove(best[len(best) // 2])

    parent = {p: p for p in homes}

    def root(p):
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    for key in sorted(inland, key=blocked.__contains__):
        a, b = map(root, inland[key])
        if a != b:
            parent[a] = b
            blocked.discard(key)

    points = {v["id"]: (2400*v["x"], 1600*v["y"]) for v in vertices}
    for index, edge in enumerate(edges):
        key = edge["id"]
        if key in features:
            edge.update(feature=features[key], blocked=key in blocked)
        elif key not in shores:
            continue
        # Both sides use one polyline, with fixed junctions and tapered bends.
        line = edge["vertexIds"]
        x, y = points[line[0]]
        u, v = points[line[-1]]
        length = math.hypot(u-x, v-y)
        if length < 6:
            continue
        nx, ny = (y-v)/length, (u-x)/length
        phase = index * 2.4
        kind = features.get(key, "shore")
        refined = [line[0]]
        for i, (a, b) in enumerate(zip(line, line[1:])):
            for fraction in (0.5, 1):
                if b == line[-1] and fraction == 1:
                    continue
                t = (i+fraction)/(len(line)-1)
                px, py = (s+(e-s)*fraction for s, e in zip(points[a], points[b]))
                wave = math.sin(math.tau*t + phase)
                if kind == "river":
                    bend = .08*wave
                elif kind == "ridge":
                    bend = .04*wave + (.022 if fraction == 1 else -.022)
                else:
                    bend = .10*wave + .035*math.sin(5*math.pi*t+phase) + .012*math.cos(15*math.pi*t)
                shift = min(55, length)*math.sin(math.pi*t)**2*bend
                vid = f"geo-{len(vertices)}"
                vertices.append(dict(id=vid, x=round((px+nx*shift)/2400, 7),
                                     y=round((py+ny*shift)/1600, 7)))
                refined.append(vid)
        edge["vertexIds"] = refined + [line[-1]]
    return sorted(blocked)
