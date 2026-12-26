#!/usr/bin/env python3
"""schematic: a line network drawn as a schematic (5.23.0, the map-types spec T8; GIS Geography's type 19, the metro map).

    ops: [{op: schematize, mode: octilinear, spacing: equal | proportional, line_field: line, layer: stops, snap_m: 150}]

The op reads a line network (one feature per line or per piece of a line, `line_field` naming the line) and, optionally, its stops (a
points layer named with `layer:`), and redraws it as a schematic:

  reduced     the network is cut down to the places that matter: the stops (each snapped to every line within `snap_m` of it, so an
              interchange is one node), the junctions where lines meet, part or cross at a shared point, and the ends of the lines.
              Everything between two of them is one edge, carrying the set of lines that run along it.
  octilinear  every edge runs at 0, 45 or 90 degrees. Each node's edges get distinct directions in the same turn order as on the ground
              (the order of the lines round each node is kept), chosen node by node to stay as close to the true bearings as they can.
  spacing     equal: every edge the same length (the stops evenly spaced); proportional: each edge as long as the track it stands for.
  solved      the positions come from one bounded least-squares solve (scipy.optimize.lsq_linear): each edge along its direction, as near
              its length as the others allow, each node pulled gently towards its true place (so the schematic sits where the network is).
  checked     every edge's angle is read back (within ANGLE_TOL_DEG of its direction), the turn order round every node is compared with the
              ground's, and every pair of edges is tested for a crossing the true network does not have. A layout that does not settle is
              tried again (other directions for the edges that fail, a stronger pull to the ground); the best layout found is the one
              drawn, with MAP-SCH-002 or MAP-SCH-003 saying what is still wrong.

The same op draws the stations: on the stops layer, `{op: schematize, output: stations, layer: <the lines>}` moves each stop to its node
of the same layout (the layout is a pure function of the lines, the stops and the settings, kept once per build). A MapSpec need only say
`{op: schematize, layer: stops}` on its lines: `prepare_spec` (run before the plan) adds the stations op to the stops layer and the true
lines and stops as hidden helper layers, so both are read from their true positions.

Intent `schematic` turns the ground, context, scale bar, north arrow, graticule and locator off; `prepare_spec` puts "Not to scale" in the
small print and a detail inset of the true geography in the corner (elements.detail, its own layers: the lines where they run). On the web
page the true lines are a layer of their own, off until the reader turns it on. Parallel lines along one edge are drawn side by side by the
existing `symbol: {parallel: true}` (map_render._parallel_lines); names stay horizontal.

Findings: MAP-SCH-001 (INFO, what was drawn), MAP-SCH-002 (WARN, did not settle: edges off the 45-degree grid, turn order changed, a node
with more than eight branches), MAP-SCH-003 (WARN, crossings the true network does not have), MAP-SCH-004 (WARN, stops too far from any line,
left out).
"""
from __future__ import annotations

import copy
import hashlib
import math
import geom as gk

ANGLE_TOL_DEG = 1.0          # an edge within this of its direction is octilinear
SNAP_M = 150.0               # a stop further than this from every line is left out (MAP-SCH-004)
MERGE_M = 5.0                # line vertices closer than this are one point (two lines on one track)
ANCHOR = 0.08                # the pull of each node towards its true place, against an edge's own pull (1)
EDGE_W = 60.0                # the weight that keeps each edge on its direction
MIN_LEN = 0.45               # the shortest an edge may be, as a share of its target length
TRIES = 6                    # layouts tried when one does not settle
MAX_NODES = 1500             # a network larger than this is refused: a schematic of it would not be read
LINE_FIELDS = ("line", "route", "route_short_name", "route_name", "ref", "line_name", "name")
NAME_FIELDS = ("name", "stop_name", "station", "NAME")
DIRS = [(math.cos(math.radians(45 * k)), math.sin(math.radians(45 * k))) for k in range(8)]
_MEMO: dict = {}


class SchematicError(ValueError):
    pass


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


# ---------------------------------------------------------------------------------------------------------------- the reduced network
def _angle(dx: float, dy: float) -> float:
    return math.degrees(math.atan2(dy, dx)) % 360.0


def _adiff(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


class _UF:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def reduce_network(lines: list, names: list, stops: list | None = None, stop_names: list | None = None, snap_m: float = SNAP_M,
                   merge_m: float = MERGE_M) -> dict:
    """The network reduced to stations, junctions and ends. `lines`: shapely LineStrings in metres, `names` the line each belongs to;
    `stops`: shapely Points in metres. -> {nodes: [{id, xy, kind, stop, name}], edges: [{u, v, lines, length, coords}], unsnapped: [stop
    index], crossings_true: set of edge-index pairs whose true tracks cross}."""
    import numpy as np
    from shapely.geometry import LineString
    from shapely.strtree import STRtree
    stops = list(stops or [])
    stop_names = list(stop_names or [None] * len(stops))
    parts, pnames = [], []
    for g, nm in zip(lines, names, strict=True):
        for q in (getattr(g, "geoms", None) or [g]):
            if q is not None and not q.is_empty and q.geom_type == "LineString" and q.length > 0:
                parts.append(q)
                pnames.append(str(nm))
    if not parts:
        raise SchematicError("schematize needs a line network: the layer has no lines")
    # each stop snapped to every line it is within snap_m of (an interchange joins its lines)
    on_line: dict[int, list] = {i: [] for i in range(len(parts))}
    unsnapped = []
    if stops:
        tree = STRtree(parts)
        for si, s in enumerate(stops):
            if s is None or s.is_empty:
                unsnapped.append(si)
                continue
            hits = [int(h) for h in tree.query(s.buffer(snap_m))]
            near = [h for h in hits if parts[h].distance(s) <= snap_m]
            if not near:
                unsnapped.append(si)
                continue
            for h in near:
                on_line[h].append((float(parts[h].project(s)), si))
    # each part's vertices, with its stops inserted at their distances along it
    seqs = []
    for pi, q in enumerate(parts):
        cs = [(float(x), float(y)) for x, y in np.asarray(q.coords)[:, :2]]
        cum = [0.0]
        for a, b in zip(cs, cs[1:]):
            cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        items = [(cum[k], 0, (cs[k][0], cs[k][1]), None) for k in range(len(cs))]
        for d, si in on_line[pi]:
            pt = q.interpolate(d)
            items.append((d, 1, (float(pt.x), float(pt.y)), si))
        items.sort(key=lambda t: (t[0], t[1]))
        seqs.append(items)
    # vertices: a stop is one node wherever it sits; other vertices within merge_m of each other are one point
    pts, tag = [], []
    for items in seqs:
        for _d, _k, xy, si in items:
            pts.append(xy)
            tag.append(si)
    P = np.asarray(pts, dtype=float)
    uf = _UF(len(P))
    from scipy.spatial import cKDTree
    free = [i for i, t in enumerate(tag) if t is None]
    if len(free) > 1 and merge_m > 0:
        kt = cKDTree(P[free])
        for a, b in kt.query_pairs(merge_m):
            uf.union(free[a], free[b])
    first_of_stop: dict[int, int] = {}
    for i, t in enumerate(tag):
        if t is not None:
            if t in first_of_stop:
                uf.union(first_of_stop[t], i)
            else:
                first_of_stop[t] = i
    if stops and free:                          # a line vertex at a stop (a junction under the platform) is that stop
        kt = cKDTree(P[free])
        reach = max(merge_m, min(snap_m / 3.0, 60.0))
        for t, i in first_of_stop.items():
            for j in kt.query_ball_point(P[i], reach):
                uf.union(i, free[j])
    root_id: dict[int, int] = {}
    vid = []
    for i in range(len(P)):
        r = uf.find(i)
        if r not in root_id:
            root_id[r] = len(root_id)
        vid.append(root_id[r])
    nv = len(root_id)
    vxy = np.zeros((nv, 2))
    cnt = np.zeros(nv)
    vstop: dict[int, int] = {}
    for i, v in enumerate(vid):
        if tag[i] is not None:
            vstop[v] = tag[i]
    for i, v in enumerate(vid):
        if v in vstop:
            if tag[i] is not None:
                vxy[v] = P[i]
                cnt[v] = 1
        else:
            vxy[v] += P[i]
            cnt[v] += 1
    vxy = vxy / np.maximum(cnt, 1)[:, None]
    # the graph of vertices, each edge with the lines that run along it
    adj: dict[int, dict[int, set]] = {}
    routes = []                                  # (line name, [vertex ids]) per part
    k = 0
    for pi, items in enumerate(seqs):
        seq = []
        for _ in items:
            v = vid[k]
            k += 1
            if not seq or seq[-1] != v:
                seq.append(v)
        routes.append((pnames[pi], seq))
        for a, b in zip(seq, seq[1:]):
            adj.setdefault(a, {}).setdefault(b, set()).add(pnames[pi])
            adj.setdefault(b, {}).setdefault(a, set()).add(pnames[pi])
    ends = {seq[0] for _, seq in routes if seq} | {seq[-1] for _, seq in routes if seq}
    key = set(vstop) | ends
    for v, nb in adj.items():
        if len(nb) != 2:
            key.add(v)
        else:
            a, b = list(nb.values())
            if a != b:
                key.add(v)                      # a line joins or leaves here
    # chains between key vertices
    seen_e = set()
    chains = []
    for s in sorted(key):
        for nb in sorted(adj.get(s, {})):
            if (s, nb) in seen_e:
                continue
            path = [s, nb]
            seen_e.add((s, nb))
            seen_e.add((nb, s))
            while path[-1] not in key:
                cur, prev = path[-1], path[-2]
                nxt = [w for w in adj[cur] if w != prev]
                if not nxt:
                    break
                path.append(nxt[0])
                seen_e.add((cur, nxt[0]))
                seen_e.add((nxt[0], cur))
            chains.append(path)
    for v in adj:                                # a ring with no key vertex on it: one of its vertices becomes one
        for nb in adj[v]:
            if (v, nb) not in seen_e:
                key.add(v)
                path = [v, nb]
                seen_e.add((v, nb))
                seen_e.add((nb, v))
                while path[-1] != v:
                    cur, prev = path[-1], path[-2]
                    nxt = [w for w in adj[cur] if w != prev and (cur, w) not in seen_e] or [w for w in adj[cur] if w != prev]
                    path.append(nxt[0])
                    seen_e.add((cur, nxt[0]))
                    seen_e.add((nxt[0], cur))
                chains.append(path)
    # nodes; a second chain between the same two nodes (or a loop) gets bend nodes so no two edges lie on one another
    nodes: list[dict] = []
    nid: dict[int, int] = {}

    def node_of(v: int, kind: str | None = None) -> int:
        if v not in nid:
            si = vstop.get(v)
            deg = len(adj.get(v, {}))
            kd = kind or ("station" if si is not None else ("end" if deg <= 1 else "junction"))
            nid[v] = len(nodes)
            nodes.append({"id": len(nodes), "xy": (float(vxy[v][0]), float(vxy[v][1])), "kind": kd, "stop": si,
                          "name": (stop_names[si] if si is not None else None)})
        return nid[v]
    edges: list[dict] = []
    pairs: set = set()
    for path in chains:
        coords = [tuple(vxy[v]) for v in path]
        ln = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(coords, coords[1:]))
        lines_on = sorted(adj[path[0]][path[1]])
        u, w = node_of(path[0]), node_of(path[-1])
        cuts = []
        if u == w:
            cuts = [len(path) // 3, 2 * len(path) // 3]
        elif (min(u, w), max(u, w)) in pairs:
            cuts = [len(path) // 2]
        cuts = sorted({c for c in cuts if 0 < c < len(path) - 1})
        if (u == w or (min(u, w), max(u, w)) in pairs) and not cuts:
            mid = LineString(coords).interpolate(0.5, normalized=True)
            nodes.append({"id": len(nodes), "xy": (float(mid.x), float(mid.y)), "kind": "bend", "stop": None, "name": None})
            bend = len(nodes) - 1
            half = [(u, bend, coords[: max(2, len(coords) // 2 + 1)]), (bend, w, coords[len(coords) // 2:])]
            for a_, b_, cc in half:
                if len(cc) < 2:
                    cc = [nodes[a_]["xy"], nodes[b_]["xy"]]
                edges.append({"u": a_, "v": b_, "lines": lines_on, "length": ln / 2, "coords": [nodes[a_]["xy"]] + list(cc[1:-1]) + [nodes[b_]["xy"]]})
                pairs.add((min(a_, b_), max(a_, b_)))
            continue
        bounds = [0] + cuts + [len(path) - 1]
        prev_n = u
        for j in range(len(bounds) - 1):
            seg = path[bounds[j]: bounds[j + 1] + 1]
            end_n = w if j == len(bounds) - 2 else node_of(seg[-1], "bend")
            cc = [tuple(vxy[v]) for v in seg]
            sl = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(cc, cc[1:]))
            edges.append({"u": prev_n, "v": end_n, "lines": lines_on, "length": sl, "coords": cc})
            pairs.add((min(prev_n, end_n), max(prev_n, end_n)))
            prev_n = end_n
    return {"nodes": nodes, "edges": edges, "unsnapped": unsnapped, "routes": routes, "n_parts": len(parts)}


def true_crossings(net: dict) -> set:
    """The pairs of edges (indexes) whose true tracks cross away from a shared node."""
    from shapely.geometry import LineString
    return _crossings([LineString(e["coords"]) for e in net["edges"]], net, [nd["xy"] for nd in net["nodes"]])


def _crossings(geoms: list, net: dict, xy) -> set:
    """Pairs of edges that meet anywhere but at a node they share (a crossing, or one lying along the other)."""
    from shapely.geometry import Point
    from shapely.strtree import STRtree
    edges = net["edges"]
    tree = STRtree(geoms)
    out = set()
    for i, g in enumerate(geoms):
        for j in tree.query(g):
            j = int(j)
            if j <= i:
                continue
            ei, ej = edges[i], edges[j]
            shared = {ei["u"], ei["v"]} & {ej["u"], ej["v"]}
            if not g.intersects(geoms[j]):
                continue
            if shared:
                inter = g.intersection(geoms[j])
                tol = 1e-6 * max(1.0, g.length, geoms[j].length)
                ends = [Point(xy[s][0], xy[s][1]) for s in shared]
                if inter.length <= tol and all(min(q.distance(e_) for e_ in ends) <= tol
                                                for q in (getattr(inter, "geoms", None) or [inter]) if not q.is_empty):
                    continue
            out.add((i, j))
    return out


# ---------------------------------------------------------------------------------------------------------------- directions
def _incident(net: dict) -> dict:
    inc: dict[int, list] = {n["id"]: [] for n in net["nodes"]}
    for ei, e in enumerate(net["edges"]):
        inc[e["u"]].append(ei)
        inc[e["v"]].append(ei)
    return inc


def _true_bearing_at(net: dict, ei: int, node: int) -> float:
    """The edge's bearing leaving `node` on the ground (towards its far end, read over the whole edge)."""
    e = net["edges"][ei]
    a, b = net["nodes"][e["u"]]["xy"], net["nodes"][e["v"]]["xy"]
    if node == e["v"]:
        a, b = b, a
    if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-9:
        c = e["coords"]
        a, b = (c[0], c[1]) if node == e["u"] else (c[-1], c[-2])
    return _angle(b[0] - a[0], b[1] - a[1])


def _slot_at(slots: list, net: dict, ei: int, node: int) -> int:
    s = slots[ei]
    return s if net["edges"][ei]["u"] == node else (s + 4) % 8


def _cyc_order(angles: list) -> list:
    return [i for i, _ in sorted(enumerate(angles), key=lambda t: t[1])]


def _same_cycle(a: list, b: list) -> bool:
    if len(a) != len(b):
        return False
    if len(a) <= 2:
        return True
    k = b.index(a[0])
    return b[k:] + b[:k] == a


def assign_directions(net: dict, avoid: dict | None = None, rounds: int = 12) -> tuple[list, list]:
    """One of the eight directions for every edge (0 = east, counted anticlockwise in 45-degree steps), distinct at each node and in the
    ground's turn order. `avoid` {edge index: set of slots} keeps an edge off directions that failed before. -> (slots, nodes that could not
    be given distinct directions in order)."""
    from itertools import combinations
    inc = _incident(net)
    avoid = avoid or {}
    slots = []
    for ei, e in enumerate(net["edges"]):
        b = _true_bearing_at(net, ei, e["u"])
        order = sorted(range(8), key=lambda k: _adiff(b, 45 * k))
        pick = next((k for k in order if k not in avoid.get(ei, set())), order[0])
        slots.append(pick)
    fixed_by: dict[int, int] = {}
    bad: set = set()
    order_nodes = sorted(inc, key=lambda n: -len(inc[n]))
    for _r in range(rounds):
        changed = False
        bad = set()
        for n in order_nodes:
            es = inc[n]
            d = len(es)
            if d < 2:
                continue
            if d > 8:
                bad.add(n)
                continue
            bear = [_true_bearing_at(net, ei, n) for ei in es]
            cyc = _cyc_order(bear)                 # edge positions in anticlockwise order
            cur = [_slot_at(slots, net, ei, n) for ei in es]
            ok = len(set(cur)) == d and _same_cycle(cyc, _cyc_order([45 * s + 0.001 * i for i, s in enumerate(cur)]))
            if ok:
                continue
            best, best_c = None, None
            for subset in combinations(range(8), d):
                for rot in range(d):
                    assign = {}
                    for j, pos in enumerate(cyc):
                        assign[pos] = subset[(j + rot) % d]
                    c = 0.0
                    for pos, s in assign.items():
                        ei = es[pos]
                        c += _adiff(bear[pos], 45 * s)
                        if s == cur[pos]:
                            c -= 0.5                  # keep what the other end chose when it costs little
                        su = s if net["edges"][ei]["u"] == n else (s + 4) % 8
                        if su in avoid.get(ei, set()):
                            c += 90.0
                        if fixed_by.get(ei) not in (None, n) and s != cur[pos]:
                            c += 30.0
                    if best_c is None or c < best_c:
                        best, best_c = assign, c
            for pos, s in best.items():
                ei = es[pos]
                su = s if net["edges"][ei]["u"] == n else (s + 4) % 8
                if slots[ei] != su:
                    slots[ei] = su
                    changed = True
                fixed_by.setdefault(ei, n)
        if not changed:
            break
    for n in order_nodes:                        # what is still wrong after the rounds
        es = inc[n]
        if len(es) < 2:
            continue
        cur = [_slot_at(slots, net, ei, n) for ei in es]
        bear = [_true_bearing_at(net, ei, n) for ei in es]
        if len(es) > 8 or len(set(cur)) != len(es) or not _same_cycle(_cyc_order(bear), _cyc_order([45 * s + 0.001 * i for i, s in enumerate(cur)])):
            bad.add(n)
    return slots, sorted(bad)


# ---------------------------------------------------------------------------------------------------------------- positions
def target_lengths(net: dict, spacing: str) -> list[float]:
    import numpy as np
    L = np.array([max(float(e["length"]), 1e-6) for e in net["edges"]])
    med = float(np.median(L)) if len(L) else 1.0
    if spacing == "proportional":
        return [float(max(x, 0.35 * med)) for x in L]
    return [med] * len(L)


def solve_positions(net: dict, slots: list, lengths: list, anchor: float = ANCHOR) -> "tuple":
    """Node positions with each edge along its direction: min over p, l of EDGE_W^2 |p_v - p_u - l_e d_e|^2 + |l_e - L_e|^2 +
    anchor^2 |p - p0|^2 with l_e >= MIN_LEN L_e (scipy.optimize.lsq_linear). -> (positions n x 2, lengths)."""
    import numpy as np
    from scipy.optimize import lsq_linear
    from scipy.sparse import lil_matrix
    n, m = len(net["nodes"]), len(net["edges"])
    p0 = np.array([nd["xy"] for nd in net["nodes"]], dtype=float)
    c = p0.mean(axis=0)
    p0c = p0 - c
    scale = max(float(np.median(lengths)) if lengths else 1.0, 1e-6)
    rows = 2 * m + m + 2 * n
    A = lil_matrix((rows, 2 * n + m))
    b = np.zeros(rows)
    r = 0
    for ei, e in enumerate(net["edges"]):
        dx, dy = DIRS[slots[ei]]
        u, v = e["u"], e["v"]
        for k, dk in ((0, dx), (1, dy)):
            A[r, 2 * v + k] = EDGE_W
            A[r, 2 * u + k] = -EDGE_W
            A[r, 2 * n + ei] = -EDGE_W * dk
            r += 1
    for ei in range(m):
        A[r, 2 * n + ei] = 1.0
        b[r] = lengths[ei] / scale
        r += 1
    for i in range(n):
        for k in range(2):
            A[r, 2 * i + k] = anchor
            b[r] = anchor * p0c[i, k] / scale
            r += 1
    lb = np.full(2 * n + m, -np.inf)
    ub = np.full(2 * n + m, np.inf)
    lb[2 * n:] = [MIN_LEN * x / scale for x in lengths]
    res = lsq_linear(A.tocsr(), b, bounds=(lb, ub), lsmr_tol="auto", max_iter=4000)
    x = res.x
    pos = x[: 2 * n].reshape(n, 2) * scale + c
    return pos, list(x[2 * n:] * scale)


def check(net: dict, slots: list, pos, crossings0: set) -> dict:
    """How good a layout is: edges off their direction, nodes whose turn order changed, crossings the ground does not have."""
    from shapely.geometry import LineString
    off, worst = [], 0.0
    for ei, e in enumerate(net["edges"]):
        a, b = pos[e["u"]], pos[e["v"]]
        ln = math.hypot(b[0] - a[0], b[1] - a[1])
        dev = 180.0 if ln < 1e-9 else _adiff(_angle(b[0] - a[0], b[1] - a[1]), 45 * slots[ei])
        worst = max(worst, dev)
        if dev > ANGLE_TOL_DEG:
            off.append(ei)
    inc = _incident(net)
    order_changed = []
    for n, es in inc.items():
        if len(es) < 3:
            continue
        tb = [_true_bearing_at(net, ei, n) for ei in es]
        nb = []
        for ei in es:
            e = net["edges"][ei]
            o = e["v"] if e["u"] == n else e["u"]
            nb.append(_angle(pos[o][0] - pos[n][0], pos[o][1] - pos[n][1]))
        if not _same_cycle(_cyc_order(tb), _cyc_order(nb)):
            order_changed.append(n)
    geoms = [LineString([tuple(pos[e["u"]]), tuple(pos[e["v"]])]) for e in net["edges"]]
    new = sorted(_crossings(geoms, net, [tuple(p) for p in pos]) - set(crossings0))
    return {"off": off, "worst_deg": round(worst, 2), "order_changed": order_changed, "new_crossings": new,
            "score": (len(new), len(order_changed), len(off), worst)}


def layout(net: dict, spacing: str = "equal", tries: int = TRIES) -> dict:
    """The best octilinear layout found in up to `tries` attempts. -> {pos, slots, check, tries, settled, bad_nodes}."""
    crossings0 = true_crossings(net)
    lengths = target_lengths(net, spacing)
    avoid: dict[int, set] = {}
    best = None
    anchor = ANCHOR
    for t in range(max(1, tries)):
        slots, bad_nodes = assign_directions(net, avoid)
        pos, _ = solve_positions(net, slots, lengths, anchor)
        ck = check(net, slots, pos, crossings0)
        cand = {"pos": pos, "slots": slots, "check": ck, "tries": t + 1, "bad_nodes": bad_nodes}
        if best is None or (len(bad_nodes),) + ck["score"] < (len(best["bad_nodes"]),) + best["check"]["score"]:
            best = cand
        if not bad_nodes and not ck["off"] and not ck["new_crossings"] and not ck["order_changed"]:
            break
        for ei in ck["off"]:                         # the edges that could not lie on their direction try their next best
            avoid.setdefault(ei, set()).add(slots[ei])
        for i, j in ck["new_crossings"]:
            avoid.setdefault(i, set()).add(slots[i])
            anchor = min(anchor * 2.0, 2.0)          # and the layout keeps closer to the ground
    ck = best["check"]
    best["settled"] = not best["bad_nodes"] and not ck["off"] and not ck["new_crossings"] and not ck["order_changed"]
    best["crossings_true"] = len(crossings0)
    return best


# ---------------------------------------------------------------------------------------------------------------- the op
def _pick(cols, wanted, given, what: str):
    if given:
        if given not in cols:
            raise SchematicError(f"schematize: {what} '{given}' is not a field (fields: {', '.join(sorted(map(str, cols)))})")
        return given
    return next((c for c in wanted if c in cols), None)


def _digest(*frames_and_params) -> str:
    h = hashlib.sha256()
    for x in frames_and_params:
        if x is None:
            h.update(b"-")
        elif hasattr(x, "geometry"):
            h.update(str(x.crs).encode())
            for g in x.geometry.values:
                h.update(b"" if g is None else g.wkb)
            for c in sorted(map(str, x.columns)):
                if c != x.geometry.name:
                    h.update(c.encode())
                    h.update("|".join(map(str, x[c].tolist())).encode())
        else:
            h.update(repr(x).encode())
    return h.hexdigest()


def compute(lines_gdf, stops_gdf, p: dict, ctx) -> dict:
    """The layout for these lines, stops and settings, made once per build and kept (both ops of a MapSpec ask for it)."""
    import geo_ops as go
    mode = str(p.get("mode") or "octilinear").lower()
    if mode != "octilinear":
        raise SchematicError(f"schematize mode is octilinear (edges at 0, 45 and 90 degrees), not '{mode}'")
    spacing = str(p.get("spacing") or "equal").lower()
    if spacing not in ("equal", "proportional"):
        raise SchematicError(f"schematize spacing is equal or proportional, not '{spacing}'")
    lf = _pick(lines_gdf.columns, LINE_FIELDS, p.get("line_field"), "line_field")
    snap = go.to_metres(p.get("snap_m", SNAP_M), "m", "snap_m")[0] if p.get("snap_m") is not None else SNAP_M
    merge = float(p.get("merge_m", MERGE_M))
    key = _digest(lines_gdf, stops_gdf, (mode, spacing, lf, snap, merge, ctx.measure_crs if ctx else None))
    if key in _MEMO:
        return _MEMO[key]
    crs, why = go.measure_crs(lines_gdf, "distance", [stops_gdf] if stops_gdf is not None else None, ctx=ctx)
    L = gk.measure(lines_gdf, crs)
    names = [str(v) for v in L[lf].tolist()] if lf else ["line"] * len(L)
    S, snames, nf = None, None, None
    if stops_gdf is not None and len(stops_gdf):
        S = gk.measure(stops_gdf, crs)
        nf = _pick(S.columns, NAME_FIELDS, p.get("name_field"), "name_field")
        snames = [str(v) if v is not None else None for v in (S[nf].tolist() if nf else [None] * len(S))]
        pts = [g if (g is not None and g.geom_type == "Point") else (g.representative_point() if g is not None and not g.is_empty else None) for g in S.geometry]
    else:
        pts = []
    net = reduce_network(list(L.geometry), names, pts, snames, snap_m=snap, merge_m=merge)
    if len(net["nodes"]) > MAX_NODES:
        raise SchematicError(f"schematize: the network reduces to {len(net['nodes'])} stations and junctions, more than {MAX_NODES}; "
                             "a schematic of it would not be read. Draw one part of it (a filter on the lines), or the true network")
    lay = layout(net, spacing)
    out = {"net": net, "layout": lay, "crs": crs, "why": why, "line_field": lf, "name_field": nf, "spacing": spacing, "mode": mode,
           "snap_m": snap, "key": key}
    _MEMO[key] = out
    if len(_MEMO) > 16:
        _MEMO.pop(next(iter(_MEMO)))
    return out


def _findings(res: dict, what: str, stops_gdf, nf) -> list[dict]:
    net, lay = res["net"], res["layout"]
    ck = lay["check"]
    kinds = {}
    for nd in net["nodes"]:
        kinds[nd["kind"]] = kinds.get(nd["kind"], 0) + 1
    lines = sorted({ln for e in net["edges"] for ln in e["lines"]})
    fs = [finding("MAP-SCH-001", "INFO",
                  f"schematize ({what}): {len(lines)} line(s) reduced to {kinds.get('station', 0)} station(s), {kinds.get('junction', 0)} junction(s) and "
                  f"{kinds.get('end', 0)} end(s) joined by {len(net['edges'])} edge(s), every edge at 0, 45 or 90 degrees with {res['spacing']} spacing "
                  f"({lay['tries']} layout(s) tried). It is not to scale: distances and bearings are not the ground's (the inset shows the true lines)",
                  {"lines": lines, "nodes": kinds, "edges": len(net["edges"]), "tries": lay["tries"], "settled": lay["settled"]})]
    if not lay["settled"] and (ck["off"] or ck["order_changed"] or lay["bad_nodes"]):
        bits = []
        if ck["off"]:
            bits.append(f"{len(ck['off'])} edge(s) off the 45-degree grid (up to {ck['worst_deg']:g} degrees)")
        if ck["order_changed"]:
            bits.append(f"the turn order changed at {len(ck['order_changed'])} node(s)")
        many = [n for n in lay["bad_nodes"] if sum(1 for e in net["edges"] if n in (e["u"], e["v"])) > 8]
        if many:
            bits.append(f"{len(many)} node(s) with more than eight branches, which no octilinear drawing can give a direction each")
        names = [net["nodes"][n]["name"] or f"{net['nodes'][n]['kind']} {n}" for n in (ck["order_changed"] + lay["bad_nodes"])[:6]]
        fs.append(finding("MAP-SCH-002", "WARN", "schematize: the layout did not settle after " + f"{lay['tries']} tries: " + "; ".join(bits)
                          + ". The best layout found is drawn" + (f" (look at {', '.join(dict.fromkeys(names))})" if names else "")
                          + "; fewer stops, a filter to the lines that matter or spacing: proportional may let it settle",
                          {"off_edges": len(ck["off"]), "worst_deg": ck["worst_deg"], "order_changed": len(ck["order_changed"]),
                           "bad_nodes": lay["bad_nodes"][:20]}))
    if ck["new_crossings"]:
        pairs = []
        for i, j in ck["new_crossings"][:4]:
            ei, ej = net["edges"][i], net["edges"][j]
            pairs.append(f"{'/'.join(ei['lines'])} with {'/'.join(ej['lines'])}")
        fs.append(finding("MAP-SCH-003", "WARN", f"schematize: {len(ck['new_crossings'])} pair(s) of edges cross on the schematic that do not cross on the "
                          f"ground ({'; '.join(pairs)}); the best layout found is drawn. A reader follows a line through a crossing it does not have, so "
                          "check them, or try spacing: proportional", {"new_crossings": len(ck["new_crossings"]), "true_crossings": lay["crossings_true"]}))
    if net["unsnapped"] and stops_gdf is not None:
        nm = [str(stops_gdf.iloc[i][nf]) if nf else f"#{i}" for i in net["unsnapped"][:8]]
        fs.append(finding("MAP-SCH-004", "WARN", f"schematize: {len(net['unsnapped'])} stop(s) lie further than {res['snap_m']:g} m from every line and are "
                          f"left off the schematic ({', '.join(nm)}{' ...' if len(net['unsnapped']) > 8 else ''}); raise snap_m or check the stops belong to these lines",
                          {"unsnapped": len(net["unsnapped"])}))
    return fs


def op(gdf, p: dict, ctx):
    """geo_ops entry: schematize {mode, spacing, line_field, layer, output: lines | stations, snap_m, merge_m, name_field}."""
    import geo_ops as go
    import geopandas as gpd
    from shapely.geometry import LineString, MultiLineString, Point
    from shapely.ops import linemerge
    go._require_crs(gdf, "schematize")
    output = str(p.get("output") or "lines").lower()
    if output not in ("lines", "stations"):
        raise go.OpsError(f"schematize output is lines or stations, not '{output}'")
    other = ctx.other(p.get("layer"), "schematize") if p.get("layer") else None
    if output == "stations" and other is None:
        raise go.OpsError("schematize (output: stations) needs `layer:` naming the lines it stands on")
    lines_gdf, stops_gdf = (gdf, other) if output == "lines" else (other, gdf)
    if go._families(lines_gdf) - {"LineString"}:
        raise go.OpsError("schematize needs a line network (" + ("this layer" if output == "lines" else f"layer '{p.get('layer')}'") + " is not lines)")
    if stops_gdf is not None and go._families(stops_gdf) - {"Point"}:
        raise go.OpsError("schematize: the stops are points (" + (f"layer '{p.get('layer')}'" if output == "lines" else "this layer") + " is not)")
    try:
        res = compute(lines_gdf, stops_gdf, p, ctx)
    except SchematicError as ex:
        raise go.OpsError(str(ex)) from None
    net, lay, crs = res["net"], res["layout"], res["crs"]
    pos = lay["pos"]
    findings = _findings(res, output, stops_gdf, res["name_field"])
    if output == "lines":
        lf = res["line_field"]
        L = lines_gdf
        rows = []
        for name in sorted({ln for e in net["edges"] for ln in e["lines"]}):
            segs = [LineString([tuple(pos[e["u"]]), tuple(pos[e["v"]])]) for e in net["edges"] if name in e["lines"]]
            merged = linemerge(MultiLineString(segs)) if len(segs) > 1 else segs[0]
            src = L[L[lf].astype(str) == name].iloc[0] if lf else L.iloc[0]
            row = {c: src[c] for c in L.columns if c != L.geometry.name}
            if lf:
                row[lf] = src[lf]
            row["sch_edges"] = len(segs)
            row["sch_stations"] = len({n for e in net["edges"] if name in e["lines"] for n in (e["u"], e["v"]) if net["nodes"][n]["kind"] == "station"})
            row["geometry"] = merged
            rows.append(row)
        out = gk.measure(gpd.GeoDataFrame(rows, geometry="geometry", crs=crs), lines_gdf.crs)
        note = (f"drawn as a schematic: {len(rows)} line(s) at 0, 45 and 90 degrees, {res['spacing']} spacing between stations and junctions, "
                f"laid out in {crs} near their true places; not to scale")
    else:
        S = stops_gdf
        on = {nd["stop"]: nd for nd in net["nodes"] if nd["stop"] is not None}
        lines_at: dict[int, set] = {}
        for e in net["edges"]:
            for n in (e["u"], e["v"]):
                lines_at.setdefault(n, set()).update(e["lines"])
        rows = []
        for i in range(len(S)):
            nd = on.get(i)
            if nd is None:
                continue
            row = {c: S.iloc[i][c] for c in S.columns if c != S.geometry.name}
            row["sch_kind"] = "interchange" if len(lines_at.get(nd["id"], ())) > 1 else "station"
            row["sch_lines"] = ", ".join(sorted(lines_at.get(nd["id"], ())))
            # 5.23.0 (cold read of the golden schematic): every station is named (sch_name, whatever the stops call their name field), the
            # interchanges first, then the ends of the lines, then the rest (sch_rank, the labels' priority)
            nf_ = res["name_field"]
            nm_ = S.iloc[i][nf_] if nf_ else None
            row["sch_name"] = str(nm_) if nm_ is not None and str(nm_).strip() and str(nm_) != "nan" else ""
            deg_ = sum(1 for e in net["edges"] if nd["id"] in (e["u"], e["v"]))
            row["sch_rank"] = 3 if row["sch_kind"] == "interchange" else 2 if deg_ <= 1 else 1
            row["geometry"] = Point(float(pos[nd["id"]][0]), float(pos[nd["id"]][1]))
            rows.append(row)
        out = gk.measure(gpd.GeoDataFrame(rows, geometry="geometry", crs=crs), stops_gdf.crs) if rows else stops_gdf.iloc[0:0].copy()
        note = f"stations moved to their places on the schematic: {len(rows)} of {len(S)} stop(s)"
    ck = lay["check"]
    prov = go._prov("schematize", p, len(gdf), len(out), crs, output=output, spacing=res["spacing"], mode=res["mode"], settled=lay["settled"],
                    nodes=len(net["nodes"]), edges=len(net["edges"]), tries=lay["tries"], new_crossings=len(ck["new_crossings"]),
                    off_edges=len(ck["off"]), worst_deg=ck["worst_deg"], layout_key=res["key"][:16])
    return go.OpResult(out, [note], findings, prov)


# ---------------------------------------------------------------------------------------------------------------- the MapSpec before the plan
def _sch_op(ly: dict):
    return next((o for o in ly.get("ops") or [] if isinstance(o, dict) and str(o.get("op")).lower() == "schematize"), None)


def is_schematic(spec: dict) -> bool:
    return any(isinstance(ly, dict) and _sch_op(ly) is not None for ly in (spec or {}).get("layers") or [])


NOT_TO_SCALE = "Not to scale: a schematic; distances and bearings are not the ground's (the inset shows the true lines)."


def prepare_spec(spec: dict) -> list[str]:
    """Before the plan (map_plan.prepare): a lines layer with `{op: schematize, layer: stops}` gets its stops drawn on the schematic too.
    The true lines and stops become hidden helper layers (draw: false) that both ops read; the stops layer gets the stations op; the small
    print says "Not to scale"; and, unless the MapSpec has its own, a detail inset shows the true lines. -> notes."""
    if not isinstance(spec, dict) or not is_schematic(spec):
        return []
    notes = []
    layers = [ly for ly in spec.get("layers") or [] if isinstance(ly, dict)]
    by_id = {ly.get("id"): ly for ly in layers}
    added = []
    after: list[tuple[str, dict]] = []
    for ly in layers:
        o = _sch_op(ly)
        if o is None or str(o.get("output") or "lines").lower() != "lines":
            continue
        sid = o.get("layer")
        st = by_id.get(sid) if sid else None
        if st is None or st.get("draw", True) is False or _sch_op(st) is not None:
            continue
        idx = ly["ops"].index(o)
        t_lines = {k: copy.deepcopy(v) for k, v in ly.items() if k in ("source", "join", "provenance", "filter", "role")}
        t_lines.update({"id": f"{ly['id']}-true", "draw": False})
        if idx:
            t_lines["ops"] = copy.deepcopy(ly["ops"][:idx])
        t_stops = {k: copy.deepcopy(v) for k, v in st.items() if k in ("source", "join", "provenance", "filter", "role", "ops")}
        t_stops.update({"id": f"{sid}-true", "draw": False})
        params = {k: v for k, v in o.items() if k not in ("op", "layer", "output")}
        o["layer"] = t_stops["id"]
        st["ops"] = list(st.get("ops") or []) + [{"op": "schematize", "output": "stations", "layer": t_lines["id"], **copy.deepcopy(params)}]
        st.setdefault("symbol", {})
        added += [t_lines, t_stops]
        after += station_layers(spec, st)
        notes.append(f"schematic: layer '{sid}' is drawn at its stations on the schematic of '{ly['id']}' (their true places are read from hidden "
                     f"helper layers '{t_lines['id']}' and '{t_stops['id']}')")
    if added:
        spec["layers"] = added + list(spec.get("layers") or [])
    for sid_, ic_ in after:                                 # each stops layer's interchanges drawn just above its other stops
        lst = spec["layers"]
        k_ = next(i for i, x in enumerate(lst) if isinstance(x, dict) and x.get("id") == sid_)
        lst.insert(k_ + 1, ic_)
        notes.append(f"schematic: the interchanges of '{sid_}' are drawn as white rings with a dark edge (layer '{ic_['id']}'), its other "
                     "stops as small dark dots, and every station named, interchanges first")
    els = spec.setdefault("elements", {})
    disc = els.get("disclaimer") if isinstance(els.get("disclaimer"), dict) else {}
    if "Not to scale" not in str(disc.get("text") or ""):
        txt = NOT_TO_SCALE + (" " + str(disc["text"]) if disc.get("on") and disc.get("text") else "")
        els["disclaimer"] = {**disc, "on": True, "text": txt}
    dv = els.get("detail")
    if not (isinstance(dv, dict) and (dv.get("layers") or dv.get("bbox") or dv.get("layer") or dv.get("subject"))) and (not isinstance(dv, dict) or dv.get("on", True) is not False):
        ly = next(x for x in spec["layers"] if isinstance(x, dict) and _sch_op(x) is not None and str(_sch_op(x).get("output") or "lines") == "lines")
        o = _sch_op(ly)
        idx = ly["ops"].index(o)
        true_ly = {k: copy.deepcopy(v) for k, v in ly.items() if k in ("source", "join", "provenance", "filter", "role", "symbol", "classification", "palette", "value_field")}
        true_ly.update({"id": f"{ly['id']}-geography", "name": "True geography", "legend": {"include": False}})
        true_ly["symbol"] = {k: v for k, v in (true_ly.get("symbol") or {}).items() if k not in ("parallel", "parallel_gap", "parallel_tolerance")}
        if idx:
            true_ly["ops"] = copy.deepcopy(ly["ops"][:idx])
        els["detail"] = {"on": True, "layer": ly["id"], "pad": 0.08, "layers": [true_ly], "title": "True geography", "outline": False,
                         "position": (dv or {}).get("position", "lower-right") if isinstance(dv, dict) else "lower-right"}
        notes.append("schematic: the inset shows the true lines (elements.detail)")
    return notes


# 5.23.0 (cold read of the golden schematic): no station was named, the interchanges were drawn as every other stop, the stops' colour was
# near one line's, the line named Red was drawn in teal, and the true-geography inset sat on a line's last stop. A schematic is drawn as a
# metro map is: interchanges as white rings with a dark edge, the other stops as small dark dots, every station named (horizontal, clear of
# the lines, interchanges first), each line in the colour its name or its data gives, and the inset kept off the stations.
INTERCHANGE_SYMBOL = {"fill": "@brand.background", "stroke": "@brand.label", "stroke_width": 2.2, "size_mm": 4.2}
STATION_SYMBOL = {"fill": "@brand.label", "stroke": "@brand.background", "stroke_width": 0.6, "size_mm": 1.9}
KIND_FIELD = "sch_kind"


def _with_filter(f, cond: dict) -> list:
    if f is None:
        return [cond]
    return (list(f) if isinstance(f, list) else [f]) + [cond]


def station_layers(spec: dict, st: dict) -> list[tuple[str, dict]]:
    """The stops layer `st` (already given its stations op) keeps the plain stops; a copy of it keeps the interchanges, drawn as rings over
    them. Both are named on the map, the interchanges' names placed first. -> [(stops layer id, the interchanges layer)] to insert."""
    sid = st["id"]
    if any(isinstance(x, dict) and x.get("id") == f"{sid}-interchanges" for x in spec.get("layers") or []):
        return []
    ic = copy.deepcopy(st)
    ic.update({"id": f"{sid}-interchanges", "name": "Interchanges", "filter": _with_filter(st.get("filter"), {"column": KIND_FIELD, "in": ["interchange"], "allow_empty": True})})
    st["filter"] = _with_filter(st.get("filter"), {"column": KIND_FIELD, "in": ["station"], "allow_empty": True})
    st.setdefault("name", "Stops")
    own = {k: v for k, v in (st.get("symbol") or {}).items() if v is not None}
    if not any(k in own for k in ("fill", "color", "stroke", "size", "size_mm")):
        st["symbol"] = {**own, **STATION_SYMBOL}
        ic["symbol"] = {**own, **INTERCHANGE_SYMBOL}
    ic.pop("legend", None)
    if ic.get("emphasis") in (None, "auto"):              # the interchanges are where the lines meet: never faded with the other stops
        ic["emphasis"] = "primary"
    labels = spec.get("labels") if isinstance(spec.get("labels"), list) else []
    own_l = [x for x in labels if isinstance(x, dict) and x.get("layer") == sid]
    if not own_l:
        base = {"field": "sch_name", "priority_field": "sch_rank", "stack": False}
        # interchanges first, so they take their places before the other stops' names
        spec["labels"] = [{"layer": ic["id"], **base}, {"layer": sid, **base}] + list(labels)
    elif not any(isinstance(x, dict) and x.get("layer") == ic["id"] for x in labels):
        # the stops' own labels name the interchanges too, before the other stops
        for x in own_l:
            x.setdefault("priority_field", "sch_rank")
        spec["labels"] = [{**copy.deepcopy(x), "layer": ic["id"]} for x in own_l] + list(labels)
    return [(sid, ic)]


class _Words(dict):
    """The colour words (data/colour-words.yaml: word -> its colour), read once when first asked."""
    def _load(self):
        if not dict.__len__(self):
            import gmap_common as gc
            try:
                d = gc.load_yaml(gc.plugin_root() / "data" / "colour-words.yaml") or {}
            except OSError:
                d = {}
            dict.update(self, {str(k).lower(): str(v) for k, v in (d.get("words") or {}).items()})
        return self

    def __contains__(self, k):
        return dict.__contains__(self._load(), k)

    def __getitem__(self, k):
        return dict.__getitem__(self._load(), k)

    def get(self, k, default=None):
        return dict.get(self._load(), k, default)


COLOUR_WORDS = _Words()
COLOUR_FIELDS = ("colour", "color", "route_color", "route_colour", "line_color", "line_colour", "colour_hex", "color_hex")
HUE_TOL_DEG = 40.0            # a brand colour this close in hue to a colour word stands for it
NEUTRAL_WORDS = ("grey", "gray", "black", "white", "silver")
RED_GREEN = {"red": "r", "crimson": "r", "maroon": "r", "pink": "r", "orange": "r", "green": "g", "lime": "g", "olive": "g"}
CVD_APART = 20.0              # two lines' colours at least this far apart under colour-vision simulation (MAP-CART-044's floor)


def _hue_chroma(h: str) -> tuple[float, float, float]:
    import colorlib as cl
    L, a, b = cl.lab(h)
    return math.degrees(math.atan2(b, a)) % 360.0, math.hypot(a, b), L


def _hex_of(v) -> str | None:
    import re
    s = str(v or "").strip().lstrip("#")
    return ("#" + s.upper()) if re.fullmatch(r"[0-9A-Fa-f]{6}", s) else None


def word_of(name: str) -> str | None:
    import re
    for w in re.findall(r"[A-Za-z]+", str(name or "")):
        if w.lower() in COLOUR_WORDS:
            return w.lower()
    return None


def brand_ranked(word: str, candidates: list[str]) -> list[str]:
    """The brand colours (of `candidates`) that can stand for a colour word, best first: near in hue (within HUE_TOL_DEG), strong, not far
    lighter or darker, near the word's own colour; for a neutral word the greys nearest in lightness. [] when the brand has none."""
    import colorlib as cl
    ref = COLOUR_WORDS[word]
    h0, _c0, L0 = _hue_chroma(ref)
    ranked: list = []
    for c in candidates:
        h, ch, L = _hue_chroma(c)
        if word in NEUTRAL_WORDS:
            if ch < 12 and abs(L - L0) < 25:
                ranked.append((abs(L - L0), c))
            continue
        if ch < 20 or abs(L - L0) > 35:                    # a dull or far darker colour does not stand for the word (an ochre is not yellow)
            continue
        d = abs((h - h0 + 180.0) % 360.0 - 180.0)
        if d > HUE_TOL_DEG:
            continue
        ranked.append((d + 0.5 * max(0.0, 40.0 - ch) + 0.2 * cl.delta_e(c, ref), c))
    return [c for _s, c in sorted(ranked)]


def brand_match(word: str, candidates: list[str], taken: set) -> str | None:
    """The best brand colour for a colour word that is not taken and that every colour-vision type tells from the taken ones, else the
    best not taken; None when the brand has none."""
    import colorlib as cl
    ranked = [c for c in brand_ranked(word, candidates) if c not in taken]
    apart = [c for c in ranked if all(cl.cvd_min_delta_e(c, y) >= CVD_APART for y in taken)]
    return (apart or ranked or [None])[0]


def assign_words(words: dict, candidates: list[str], fixed: dict) -> dict:
    """{line: colour word} -> {line: brand colour or None}: chosen together, so the lines named for colours stay apart under colour-vision
    simulation where the brand allows it (Blue and Green in the brand's blue and green, not one of them in a third hue), each as near its
    word as can be. `fixed` holds the colours the data gave."""
    import itertools
    import colorlib as cl
    keys = list(words)
    opts = [brand_ranked(words[k], candidates)[:4] or [None] for k in keys]
    if not keys:
        return {}
    if math.prod(len(o) for o in opts) > 20000:            # many colour-named lines: one at a time
        out, taken = {}, set(fixed.values())
        for k in keys:
            out[k] = brand_match(words[k], candidates, taken)
            if out[k]:
                taken.add(out[k])
        return out
    best, best_key = None, None
    for combo in itertools.product(*opts):
        cs = [c for c in combo if c]
        if len(set(cs)) < len(cs):
            continue
        tagged = [(c, words[k]) for k, c in zip(keys, combo, strict=True) if c] + [(c, None) for c in fixed.values()]
        # a red and a green line are told apart by their names on a metro map; every other pair is kept apart by its colours
        close = sum(1 for (a, wa), (b, wb) in itertools.combinations(tagged, 2)
                    if cl.cvd_min_delta_e(a, b) < CVD_APART and {RED_GREEN.get(wa), RED_GREEN.get(wb)} != {"r", "g"})
        key = (close, sum(o.index(c) if c else 9 for o, c in zip(opts, combo, strict=True)))
        if best_key is None or key < best_key:
            best, best_key = combo, key
    return dict(zip(keys, best or [None] * len(keys), strict=True))


def line_colours(spec: dict, ly: dict, gdf, tokens: dict) -> list[str]:
    """After a layer's ops (map_plan, beside los_defaults): a schematic's lines layer (or its true-geography inset) coloured by line, with no
    colours of its own, takes each line's colour from its data (a colour field holding a hex colour, as GTFS route_color does), else from its
    name when the name is a colour word (the Red line in the brand's red, or the word's own colour when the brand has none near it), else
    the brand's categorical colours in order, skipping the ones taken. Writes classification order and colours; a given colour is admitted
    to the palette (tokens['_given']). -> notes."""
    if not isinstance(spec, dict) or not isinstance(ly, dict) or gdf is None or not len(gdf):
        return []
    inset = str(ly.get("id") or "").endswith("-geography") and NOT_TO_SCALE in str(((spec.get("elements") or {}).get("disclaimer") or {}).get("text") or "")
    if not (is_schematic(spec) or inset):
        return []
    if str(ly.get("role") or "") != "lines" or not ly.get("value_field") or ly["value_field"] not in gdf.columns:
        return []
    c = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
    if str(c.get("method") or "") != "categorical" or c.get("colors") or (ly.get("palette") or {}).get("name"):
        return []
    import colorlib as cl
    vf = ly["value_field"]
    vals = [str(v) for v in gdf[vf].tolist()]
    order = [str(x) for x in c.get("order")] if c.get("order") else sorted(dict.fromkeys(vals), key=lambda v: (-vals.count(v), v))
    cfield = next((f for f in COLOUR_FIELDS if f in gdf.columns), None)
    cand = list(dict.fromkeys([x for x in (tokens.get("categorical") or []) if isinstance(x, str)]
                              + [x for x in (tokens.get("status") or {}).values() if isinstance(x, str)]))
    out: dict[str, str] = {}
    how: dict[str, str] = {}
    given: list[str] = []
    for v in order:                                       # the data's own colour first
        if cfield:
            hx = next((_hex_of(r) for r, n in zip(gdf[cfield].tolist(), vals, strict=True) if n == v and _hex_of(r)), None)
            if hx:
                out[v], how[v] = hx, f"its {cfield}"
                given.append(hx)
    words = {v: word_of(v) for v in order if v not in out and word_of(v)}
    picks = assign_words(words, [c for c in cand if c not in out.values()], dict(out))
    for v in order:                                       # then a colour word in its name
        if v not in words:
            continue
        w = words[v]
        m = picks.get(v)
        if m is None:
            m = COLOUR_WORDS[w]
            given.append(m)
            how[v] = f"the colour its name says ({w}; the brand has none near it)"
        else:
            how[v] = f"the brand's {w}"
        out[v] = m
    rest = [x for x in (tokens.get("categorical") or []) if isinstance(x, str)]
    for v in order:                                       # the others: the brand's categorical colours, none near one already used
        if v in out:
            continue
        pick = next((x for x in rest if x not in out.values() and all(cl.delta_e(x, y) >= 18 for y in out.values())), None) \
            or next((x for x in rest if x not in out.values()), rest[0] if rest else None)
        if pick is None:
            return []
        out[v] = pick
    if not how:
        return []
    if given:
        tokens["_given"] = list(dict.fromkeys(list(tokens.get("_given") or []) + given))
    ly["classification"] = {**c, "order": order, "colors": [out[v] for v in order]}
    return [f"layer '{ly.get('id')}': line {v} drawn in {how[v]} ({out[v]})" for v in order if v in how]


def is_station_layer(l) -> bool:
    """A layer drawn as a schematic's stations (its ops end in schematize output: stations): dark dots and white rings with a dark edge, the
    metro map's own signs, on purpose in the page's ink and paper (MAP-CART-015 and MAP-A11Y-007 do not apply: the ring and the dot read
    by their dark edge and fill)."""
    ops = [o for o in ((getattr(l, "spec", None) or {}).get("ops") or []) if isinstance(o, dict)]
    return bool(ops) and str(ops[-1].get("op") or "").lower() == "schematize" and str(ops[-1].get("output") or "").lower() == "stations"


def keep_off(plan, frame, to_sheet) -> dict:
    """The true-geography inset's room: it keeps off the schematic's stations (and their names' room) and lines. -> the figure keys
    map_extras.place_figures reads (_keep_off, _avoid, _avoid_what)."""
    import shapely
    from shapely.ops import unary_union
    parts = []
    for l in plan.layers:
        g = getattr(l, "gdf", None)
        if g is None or not len(g) or (l.spec or {}).get("draw", True) is False:
            continue
        if KIND_FIELD in g.columns:
            geoms, keep = to_sheet(g, frame, False)
            parts += [x.buffer(5.0) for x in geoms[keep] if x is not None and not x.is_empty]
        elif l.kind == "line" and _sch_op(l.spec or {}) is not None:
            geoms, keep = to_sheet(g, frame, False)
            parts += [x.buffer(1.5) for x in geoms[keep] if x is not None and not x.is_empty]
    if not parts:
        return {}
    return {"_keep_off": True, "_avoid": shapely.make_valid(unary_union(parts)), "_avoid_what": "the schematic's stations or lines"}


def line_obstacles(plan, frame, to_sheet, step_mm: float = 2.0) -> list:
    """The schematic's lines as small boxes along them, so the stations' names are set clear of the lines."""
    from label_engine import Rect
    out = []
    for l in plan.layers:
        g = getattr(l, "gdf", None)
        if g is None or not len(g) or l.kind != "line" or _sch_op(l.spec or {}) is None or (l.spec or {}).get("draw", True) is False:
            continue
        geoms, keep = to_sheet(g, frame, False)
        for geom in geoms[keep]:
            if geom is None or geom.is_empty:
                continue
            for part in getattr(geom, "geoms", [geom]):
                n = max(1, int(part.length / step_mm))
                for k in range(n + 1):
                    pt = part.interpolate(k * part.length / n)
                    out.append(Rect(pt.x - 0.9, pt.y - 0.9, pt.x + 0.9, pt.y + 0.9))
    return out


def web_edit(spec: dict) -> None:
    """The web page's true geography: the lines where they run, a layer of their own that is off until the reader turns it on."""
    if not is_schematic(spec):
        return
    out = []
    for ly in spec.get("layers") or []:
        out.append(ly)
        o = _sch_op(ly) if isinstance(ly, dict) else None
        if o is None or str(o.get("output") or "lines").lower() != "lines":
            continue
        idx = ly["ops"].index(o)
        t = {k: copy.deepcopy(v) for k, v in ly.items() if k in ("source", "join", "provenance", "filter")}
        t.update({"id": f"{ly['id']}-true-geography", "name": "True geography", "role": "lines", "visible": False,
                  "symbol": {"color": "@brand.neutral.4", "width": 1.0}, "legend": {"include": False}})
        if idx:
            t["ops"] = copy.deepcopy(ly["ops"][:idx])
        out.append(t)
    spec["layers"] = out
