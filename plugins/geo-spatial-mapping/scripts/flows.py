"""flows: volumes put on a network, and a distributive flow tree (5.23.0, the map-types spec of 2026-12-03, T6b and T6c; GIS Geography types
20 and 5). The radial flow map (type 25) is today's flow_lines from one origin (bend: 0, top); it has a library entry and no op of its own.

    ops: [{op: flow_assign, network: roads, to_x: d_lon, to_y: d_lat, value: trips}]           each pair routed on the line layer `network`
    ops: [{op: flow_assign, network: fibre, to_id: hub, layer: hubs, id_field: code, value: gbps}]
    ops: [{op: flow_tree, to_x: d_lon, to_y: d_lat, value: tonnes}]                            one origin, its destinations as a tree

flow_assign: the layer's points are the origins (a table read with x: and y:), each row a pair with a volume. Each pair is routed by the shortest
path on the network's graph (network_distance's: shared vertices join, ends within `snap_m` join), its volume added to every segment on the way;
the result is the network's segments that carry a flow, with `flow` (the summed volume) and `pairs` (how many routes use it), drawn with the
graduated widths (`symbol: {graduated: true}` on `flow`). The small print says they are modelled paths, not measured traffic (MAP-OPS-040);
pairs that cannot be routed (an end too far from the network, no path between) are named (MAP-OPS-041).

flow_tree: one origin (the rows' common point), the destinations ordered by bearing and merged bottom-up into branches (neighbours by bearing
whose bearings are closest first), a branch's width the sum of everything downstream, each branch a smooth curve. Branches join in bearing
order, so the tree does not cross itself; a crossing that remains is said (MAP-OPS-043). The legend note is "Branches show grouping, not the
route travelled" (MAP-OPS-042).
"""
from __future__ import annotations

import math

import numpy as np
import geom as gk

DEFAULT_SNAP_M = 50.0
TREE_SPLIT = 0.55          # a branch point stands at this share of the distance to its nearest member


# ---------------------------------------------------------------------------------------------------------------- destinations
def destinations(gdf, p: dict, ctx, go, op: str) -> tuple[np.ndarray, np.ndarray]:
    """The destination of each row in EPSG:4326: to_x and to_y columns, or to_id looked up in another layer (layer, id_field)."""
    if p.get("to_x") or p.get("to_y"):
        cols = [p.get("to_x"), p.get("to_y")]
        if any(not c or c not in gdf.columns for c in cols):
            raise go.OpsError(f"{op} needs to_x and to_y: the destination's longitude and latitude columns, both columns of the layer")
        return go.pd_numeric(gdf[cols[0]]).to_numpy(dtype=float), go.pd_numeric(gdf[cols[1]]).to_numpy(dtype=float)
    if p.get("to_id"):
        if p["to_id"] not in gdf.columns:
            raise go.OpsError(f"{op} to_id: '{p['to_id']}' is not a column of the layer")
        places = gk.measure(ctx.other(p.get("layer"), op), "EPSG:4326")
        key = p.get("id_field")
        if not key or key not in places.columns:
            raise go.OpsError(f"{op} with to_id needs id_field: the column of the places layer that the ids match")
        look = {str(k): (pt.x, pt.y) for k, pt in zip(places[key], places.geometry.representative_point(), strict=True)}
        dx = np.array([look.get(str(v), (np.nan, np.nan))[0] for v in gdf[p["to_id"]]], dtype=float)
        dy = np.array([look.get(str(v), (np.nan, np.nan))[1] for v in gdf[p["to_id"]]], dtype=float)
        return dx, dy
    raise go.OpsError(f"{op} needs the destination: to_x and to_y (longitude and latitude columns), or to_id with layer and id_field")


def _values(gdf, p, go, op):
    val = p.get("value")
    if val and val not in gdf.columns:
        raise go.OpsError(f"{op}: the value column '{val}' is not in the layer")
    return (go.pd_numeric(gdf[val]).fillna(0).clip(lower=0).to_numpy(dtype=float) if val else np.ones(len(gdf))), val


# ---------------------------------------------------------------------------------------------------------------- flow_assign
def noded(geoms) -> tuple[list, list[int]]:
    """The lines cut where they cross (shapely.node), each piece with the index of the line it came from: a street grid whose lines cross
    without a shared vertex becomes a network."""
    import shapely
    arr = np.asarray(geoms, dtype=object)
    parts = list(shapely.get_parts(shapely.node(shapely.multilinestrings(list(shapely.get_parts(arr))))))
    if not parts:
        return list(geoms), list(range(len(geoms)))
    tree = shapely.STRtree(arr)
    mids = shapely.line_interpolate_point(np.asarray(parts, dtype=object), 0.5, normalized=True)
    near = tree.nearest(mids)
    return parts, [int(i) for i in near]


def run_assign(gdf, p: dict, ctx, go):
    import geopandas as gpd
    import shapely
    from shapely.geometry import LineString
    go._require_crs(gdf, "flow_assign")
    if go._families(gdf) - {"Point"}:
        raise go.OpsError("flow_assign needs a point layer whose points are the origins (a table read with x: and y: on the origin columns)")
    net_name = p.get("network")
    if not net_name:
        raise go.OpsError("flow_assign needs network: the id of the line layer the pairs are routed on (roads, fibre routes)")
    net = ctx.other(net_name, "flow_assign")
    if go._families(net) - {"LineString"}:
        raise go.OpsError(f"flow_assign network: layer '{net_name}' must be lines")
    dx, dy = destinations(gdf, p, ctx, go, "flow_assign")
    vals, val = _values(gdf, p, go, "flow_assign")
    dest = gpd.GeoSeries(gpd.points_from_xy(dx, dy), crs="EPSG:4326")
    crs, why = go.measure_crs(net, "distance", others=[gdf], ctx=ctx)
    lines = go._in_measure(net, crs)
    snap = float(p.get("snap_m", DEFAULT_SNAP_M))
    reach = float(p.get("max_snap_m", 1000.0))
    geoms_in = list(lines.geometry.values)
    pieces, owner = (noded(geoms_in) if go._bool(p.get("node"), True) else (geoms_in, list(range(len(geoms_in)))))
    nx_, ny_, ea, eb, ew, eseg_p = go._graph(pieces, snap)
    eseg = np.asarray(owner, dtype=int)[eseg_p] if len(eseg_p) else eseg_p
    if not len(ea):
        raise go.OpsError(f"flow_assign: network '{net_name}' has no line with two points")
    o = go._in_measure(gdf, crs).geometry
    d = gk.measure(dest, crs)
    try:
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import dijkstra
        from scipy.spatial import cKDTree
    except ImportError:
        raise go.OpsError("flow_assign needs scipy (python3 -m pip install scipy)") from None
    n = len(nx_)
    tree = cKDTree(np.column_stack([nx_, ny_]))
    ok = np.isfinite(dx) & np.isfinite(dy)
    ox, oy = o.x.to_numpy(), o.y.to_numpy()
    qx, qy = d.x.to_numpy(), d.y.to_numpy()
    do_, io_ = tree.query(np.column_stack([ox, oy]))
    qd = np.column_stack([np.where(ok, qx, 0), np.where(ok, qy, 0)])
    dd_, id_ = tree.query(qd)
    m = coo_matrix((np.r_[ew, ew], (np.r_[ea, eb], np.r_[eb, ea])), shape=(n, n)).tocsr()
    load = np.zeros(len(ea))
    pairs = np.zeros(len(ea), dtype=int)
    edge_of = {}
    for k, (a, b) in enumerate(zip(ea, eb, strict=True)):
        edge_of[(int(a), int(b))] = k
        edge_of[(int(b), int(a))] = k
    failed = []
    routed = 0
    for src in sorted({int(s) for s, good in zip(io_, ok & (do_ <= reach), strict=True) if good}):
        rows = np.where(ok & (io_ == src) & (do_ <= reach) & (dd_ <= reach))[0]
        if not len(rows):
            continue
        dist, pred = dijkstra(m, directed=False, indices=src, return_predecessors=True)
        for r in rows:
            t = int(id_[r])
            if not np.isfinite(dist[t]):
                failed.append(int(r))
                continue
            routed += 1
            cur = t
            while cur != src and cur >= 0:
                pv = int(pred[cur])
                if pv < 0:
                    break
                k = edge_of[(pv, cur)]
                load[k] += vals[r]
                pairs[k] += 1
                cur = pv
    far = [int(r) for r in range(len(gdf)) if ok[r] and (do_[r] > reach or dd_[r] > reach)]
    nodest = [int(r) for r in range(len(gdf)) if not ok[r]]
    failed = sorted(set(failed) | set(far) | set(nodest))
    used = np.where(pairs > 0)[0]
    # one line per run of segments of one network line carrying one volume
    groups: dict = {}
    for k in used:
        groups.setdefault((int(eseg[k]), round(float(load[k]), 9), int(pairs[k])), []).append(k)
    rows_, geoms = [], []
    attrs = [c for c in net.columns if c != net.geometry.name]
    for (si, f, npairs), ks in groups.items():
        segs = [LineString([(nx_[ea[k]], ny_[ea[k]]), (nx_[eb[k]], ny_[eb[k]])]) for k in ks]
        g = shapely.line_merge(shapely.union_all(segs)) if len(segs) > 1 else segs[0]
        rows_.append({**{a: lines.iloc[si][a] for a in attrs[:8]}, "flow": f, "pairs": npairs})
        geoms.append(g)
    out = gpd.GeoDataFrame(rows_, geometry=geoms, crs=crs) if rows_ else gpd.GeoDataFrame(columns=["flow", "pairs", "geometry"], geometry="geometry", crs=crs)
    if len(out):
        out = out.sort_values("flow").reset_index(drop=True)
    out = go._back(out, gdf.crs)
    find = [{"id": "MAP-OPS-040", "severity": "INFO", "detail": {"pairs": int(len(gdf)), "routed": routed, "segments": int(len(out))},
             "message": f"flow_assign: {routed} of {len(gdf)} pair(s) routed by the shortest path on '{net_name}' and their volumes summed on "
                        f"{len(out)} piece(s) of it: modelled paths, not measured traffic (say so in the small print); draw with "
                        "symbol: {graduated: true} on value_field: flow"}]
    if failed:
        find.append({"id": "MAP-OPS-041", "severity": "WARN", "detail": {"rows": failed[:50]},
                     "message": f"flow_assign: {len(failed)} pair(s) could not be routed (rows {', '.join(str(r) for r in failed[:8])}"
                                f"{'...' if len(failed) > 8 else ''}): no destination, an end more than {reach:g} m from the network, or no path "
                                "between them; join the network's pieces (snap_m) or leave those pairs out"})
    note = (f"Volumes{f' of {val}' if val else ''} of {routed} pair(s) assigned to '{net_name}' by the shortest path on its graph (lines joined "
            f"where they cross and at vertices within {snap:g} m; a bridge counts as a crossing unless node: false), measured in {crs} ({why}); "
            "each piece's width shows the summed volume. Modelled paths, not measured traffic.")
    return go.OpResult(out, [note], find, go._prov("flow_assign", p, len(gdf), len(out), crs, routed=routed, failed=len(failed), network=net_name,
                                                    total=float(vals[ok].sum()), legend_note="Modelled paths, not measured traffic",
                                                    method_note=f"Volumes routed by the shortest path on {net_name}: modelled paths, not measured traffic"))


# ---------------------------------------------------------------------------------------------------------------- flow_tree
def _bezier(p0, p1, p2, n=24):
    t = np.linspace(0, 1, n)
    x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t ** 2 * p2[0]
    y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t ** 2 * p2[1]
    return np.column_stack([x, y])


def _sector(nodes, nid) -> tuple[float, float]:
    """The bearings (unwrapped, degrees) of the first and last member of a node in bearing order."""
    return nodes[nid]["lo"], nodes[nid]["hi"]


def build_tree(dx, dy, vals) -> list[dict]:
    """The tree over destinations (dx, dy relative to the origin at 0, 0). -> nodes [{x, y, value, children, members, leaf}], the root last.

    5.23.0 (cold read of the golden flow tree: the thick trunks looped back and crossed): a tree that cannot cross itself by construction.
    The destinations are taken in bearing order, so every cluster is a run of neighbours and owns a sector of bearings [lo, hi] that no other
    cluster at its level overlaps. The two neighbouring clusters with the smallest angular gap between them merge first (then the smaller
    summed value). Their branch point stands IN that gap (at the value-weighted mean bearing, held inside the gap), so the branch to each child
    stays on its own side; and it stands close enough to the origin that the straight branch to each child moves steadily outward
    (r_parent <= r_child x cos of the angle between them, with a margin), so a branch never dips back under its own parent's ring. Branches
    of different sectors then cannot meet, a branch and its subtree meet only at their shared point, and a node whose children lie 90 degrees
    or more apart sits at the origin itself. The root is the origin."""
    ang = np.degrees(np.arctan2(dx, dy)) % 360.0
    dist = np.hypot(dx, dy)
    order = np.argsort(ang, kind="stable")
    n = len(dx)
    # unwrap: start the ring after its widest gap, so no cluster but the last merge straddles it
    if n > 1:
        sa = ang[order]
        gaps = np.diff(np.r_[sa, sa[0] + 360.0])
        start = (int(np.argmax(gaps)) + 1) % n
        order = np.r_[order[start:], order[:start]]
    un = np.zeros(n)
    prev = None
    for i in order:
        a = float(ang[i])
        if prev is not None:
            while a < prev:
                a += 360.0
        un[i] = a
        prev = a
    nodes = [{"x": float(dx[i]), "y": float(dy[i]), "value": float(vals[i]), "children": [], "members": [int(i)], "leaf": True,
              "ang": float(un[i]), "r": float(dist[i]), "lo": float(un[i]), "hi": float(un[i])} for i in range(n)]
    clusters = [int(i) for i in order]                   # node ids in bearing order (a line, not a ring: the widest gap is its two ends)
    while len(clusters) > 1:
        best, bi = None, 0
        for i in range(len(clusters) - 1):
            a, b = clusters[i], clusters[i + 1]
            g = nodes[b]["lo"] - nodes[a]["hi"]
            score = (round(g, 6), nodes[a]["value"] + nodes[b]["value"])
            if best is None or score < best:
                best, bi = score, i
        a, b = clusters[bi], clusters[bi + 1]
        na, nb = nodes[a], nodes[b]
        tot = na["value"] + nb["value"]
        members = na["members"] + nb["members"]
        mean = (sum(nodes[m_]["ang"] * nodes[m_]["value"] for m_ in members) / tot) if tot > 0 else (na["hi"] + nb["lo"]) / 2
        g0, g1 = na["hi"], nb["lo"]
        pad = 0.25 * (g1 - g0)
        theta = min(max(mean, g0 + pad), g1 - pad) if g1 > g0 else g0
        r = TREE_SPLIT * min(dist[m_] for m_ in members)
        for c in (na, nb):
            cosd = math.cos(math.radians(c["ang"] - theta))
            r = min(r, 0.92 * c["r"] * cosd if cosd > 0.05 else 0.0)
        r = max(r, 0.0)
        nid = len(nodes)
        tr = math.radians(theta)
        nodes.append({"x": r * math.sin(tr), "y": r * math.cos(tr), "value": tot, "children": [a, b], "members": members, "leaf": False,
                      "ang": theta, "r": r, "lo": na["lo"], "hi": nb["hi"]})
        clusters[bi:bi + 2] = [nid]
    return nodes


def branch(px, py, cx, cy, n: int = 24) -> np.ndarray:
    """A smooth branch from a parent (px, py) to a child (cx, cy), both relative to the origin: it leaves the parent along the parent's own
    bearing and bends to the child (a quadratic curve), held to a curve whose distance from the origin only grows and whose bearing turns one
    way only, so it stays in the band and sector that keep the tree free of crossings; where the bend would break that, it is eased, down to
    the straight line (which always keeps it, since the parent stands close enough to the origin)."""
    L = math.hypot(cx - px, cy - py)
    pr = math.hypot(px, py)
    if pr <= 1e-9 or L <= 1e-9:
        return np.column_stack([np.linspace(px, cx, n), np.linspace(py, cy, n)])
    ux, uy = px / pr, py / pr
    for k in (0.5, 0.35, 0.2, 0.1, 0.0):
        ctrl = (px + ux * L * k, py + uy * L * k)
        pts = _bezier((px, py), ctrl, (cx, cy), n)
        rr = np.hypot(pts[:, 0], pts[:, 1])
        if np.all(np.diff(rr) >= -1e-9):
            return pts
    return np.column_stack([np.linspace(px, cx, n), np.linspace(py, cy, n)])


def crossings(geoms) -> int:
    """How many pairs of branches cross (meet other than at a shared end)."""
    import shapely
    arr = np.asarray(list(geoms), dtype=object)
    if len(arr) < 2:
        return 0
    tr = shapely.STRtree(arr)
    a_, b_ = tr.query(arr, predicate="crosses")
    return int(sum(1 for i, j in zip(a_, b_, strict=True) if i < j))


def run_tree(gdf, p: dict, ctx, go):
    import geopandas as gpd
    from pyproj import CRS
    from shapely.geometry import LineString
    go._require_crs(gdf, "flow_tree")
    if go._families(gdf) - {"Point"}:
        raise go.OpsError("flow_tree needs a point layer: each row's point is the origin (one place for all rows) and to_x, to_y its destination")
    dx4, dy4 = destinations(gdf, p, ctx, go, "flow_tree")
    vals, val = _values(gdf, p, go, "flow_tree")
    g4 = gk.measure(gdf, "EPSG:4326")
    ox, oy = g4.geometry.x.round(6), g4.geometry.y.round(6)
    key = list(zip(ox, oy, strict=True))
    from collections import Counter
    (olon, olat), n_at = Counter(key).most_common(1)[0]
    find = []
    others = [i for i, k_ in enumerate(key) if k_ != (olon, olat)]
    if others:
        find.append({"id": "MAP-OPS-043", "severity": "WARN", "detail": {"rows": others[:50]},
                     "message": f"flow_tree: a tree grows from one origin; {len(others)} row(s) start elsewhere and are left out (rows "
                                f"{', '.join(str(r) for r in others[:8])}); one tree per origin is one layer each"})
    ok = np.isfinite(dx4) & np.isfinite(dy4) & np.array([k_ == (olon, olat) for k_ in key]) & (vals > 0)
    idx = np.where(ok)[0]
    if len(idx) < 2:
        raise go.OpsError("flow_tree needs at least two destinations with a value above 0 from the one origin")
    crs = CRS.from_proj4(f"+proj=aeqd +lat_0={olat} +lon_0={olon} +datum=WGS84 +units=m +no_defs")       # distances and bearings true from the origin
    d = gk.measure(gpd.GeoSeries(gpd.points_from_xy(dx4[idx], dy4[idx]), crs="EPSG:4326"), crs)
    nodes = build_tree(d.x.to_numpy(), d.y.to_numpy(), vals[idx])
    root = len(nodes) - 1
    rows, geoms = [], []

    def emit(parent_xy, nid, level):
        nd = nodes[nid]
        px, py = parent_xy
        cx, cy = nd["x"], nd["y"]
        if math.hypot(cx - px, cy - py) > 1e-6:          # a node standing on its parent (at the origin) has no branch of its own
            rows.append({"flow": nd["value"], "level": level, "from_origin": bool(math.hypot(px, py) <= 1e-6), "members": len(nd["members"]), "leaf": nd["leaf"],
                         **({"dest_row": int(idx[nd["members"][0]])} if nd["leaf"] else {})})
            geoms.append(LineString(branch(px, py, cx, cy)))
        for ch in nd["children"]:
            emit((cx, cy), ch, level + 1)
    emit((0.0, 0.0), root, 0)
    out = gpd.GeoDataFrame(rows, geometry=geoms, crs=crs)
    crossings_ = crossings(out.geometry.values)       # 5.23.0: none by construction; counted all the same and said if one remains
    if crossings_:
        find.append({"id": "MAP-OPS-043", "severity": "WARN", "detail": {"crossings": crossings_},
                     "message": f"flow_tree: {crossings_} pair(s) of branches cross; the destinations' bearings are too close for their distances. "
                                "Group the nearest destinations first, or draw flow_lines"})
    out = out.sort_values("flow").reset_index(drop=True)
    out = go._back(out, gdf.crs)
    find.insert(0, {"id": "MAP-OPS-042", "severity": "INFO", "detail": {"destinations": int(len(idx)), "branches": int(len(out))},
                    "message": f"flow_tree: {len(idx)} destination(s) from one origin merged into {len(out)} branch(es), each as wide as the sum "
                               "downstream. Branches show grouping, not the route travelled (the legend says so); draw with "
                               "symbol: {graduated: true} on value_field: flow"})
    note = (f"A distributive flow tree of {len(idx)} destination(s){f' by {val}' if val else ''} from one origin ({olat:.4f}, {olon:.4f}): destinations "
            "ordered by bearing and merged bottom-up, each branch as wide as everything downstream, measured in an azimuthal equidistant CRS "
            "centred on the origin. Branches show grouping, not the route travelled.")
    return go.OpResult(out, [note], find, go._prov("flow_tree", p, len(gdf), len(out), crs.to_string(), destinations=int(len(idx)), crossings=crossings_,
                                                    total=float(vals[idx].sum()), legend_note="Branches show grouping, not the route travelled",
                                                    method_note="A distributive flow tree: branches show grouping, not the route travelled"))


# ---------------------------------------------------------------------------------------------------------------- the ends and the unit
# 5.23.0 (cold reads of the golden radial flow, network flow and flow tree: "neither the depot nor the stores has a marker or a label", "the
# legend's numbers have no unit"). A flow map draws where its flows start and end, and its key says what the widths measure.
NAME_COLS = ("to_name", "dest_name", "destination_name", "destination", "dest", "name", "NAME", "label")
ORIGIN_COLS = ("from_name", "origin_name", "origin", "from", "source_name")
ORIGIN_WORDS = ("distribution centre", "distribution center", "data centre", "data center", "headquarters", "warehouse", "depot", "hub",
                "factory", "plant", "mill", "mine", "port", "airport", "exchange", "office", "bakery", "farm", "station", "school", "hospital")
UNIT_WORDS = (("tonnes", "tonnes"), ("tonne", "tonnes"), ("tons", "tons"), ("ton", "tons"), ("kg", "kg"), ("trips", "trips"),
              ("journeys", "journeys"), ("vehicles", "vehicles"), ("trucks", "trucks"), ("passengers", "passengers"), ("riders", "riders"),
              ("people", "people"), ("persons", "people"), ("migrants", "people"), ("tbps", "Tbps"), ("gbps", "Gbps"), ("mbps", "Mbps"),
              ("gwh", "GWh"), ("mwh", "MWh"), ("kwh", "kWh"), ("litres", "litres"), ("liters", "liters"), ("barrels", "barrels"),
              ("bbl", "barrels"), ("teu", "TEU"), ("containers", "containers"), ("parcels", "parcels"), ("packages", "parcels"),
              ("calls", "calls"), ("messages", "messages"), ("visits", "visits"), ("shipments", "shipments"), ("orders", "orders"))
FLOW_OPS = ("flow_lines", "flow_assign", "flow_tree")


def unit_of(op: dict, layer: dict | None = None) -> tuple[str, str]:
    """(unit, where it came from) of a flow op's value: the op's `unit:`, the layer's `units: {field: unit}` (the layer's own field
    metadata), else a unit word the value column's name carries (tonnes, trips, gbps); ('', '') when none says."""
    if str(op.get("unit") or "").strip():
        return str(op["unit"]).strip(), "unit"
    val = str(op.get("value") or "")
    units = (layer or {}).get("units") if isinstance((layer or {}).get("units"), dict) else {}
    if val and units.get(val):
        return str(units[val]).strip(), f"units.{val}"
    import re
    words = [w for w in re.split(r"[^a-z0-9]+", val.lower()) if w]
    for w in words:
        for k, u in UNIT_WORDS:
            if w == k:
                return u, f"the column name '{val}'"
    return "", ""


def origin_word(message: str | None) -> str:
    """The word for the flows' origin: a kind of place the map's message names (the depot, the warehouse), else 'Origin'."""
    m = str(message or "").lower()
    import re
    for w in ORIGIN_WORDS:
        if re.search(rf"\b{re.escape(w)}s?\b", m):
            return w[:1].upper() + w[1:]
    return "Origin"


def plural_of(names) -> str:
    """'Stores' when every destination's name starts with one word (store 1, store 2), else 'Destinations'."""
    first = {str(v).split()[0].lower() for v in names if isinstance(v, str) and v.strip()}
    if len(first) == 1 and len(list(names)) > 1:
        w = first.pop()
        if w.isalpha() and len(w) > 2:
            return w[:1].upper() + w[1:] + ("" if w.endswith("s") else "s")
    return "Destinations"


def run_ends(gdf, p: dict, ctx, go):
    """flow_ends {which: origin | destinations, to_x, to_y | to_id, value, label, name_field}: the points a flow layer starts from (one per
    place, `label` its name, `flow` the volume sent) or ends at (one per place, `label` the destination's name when the data has one, `flow`
    the volume received). map_types adds two such layers beside every flow layer, so the origin is a marked, labelled point and the
    destinations are small dots, named when they have names, both in the key."""
    import geopandas as gpd
    go._require_crs(gdf, "flow_ends")
    which = str(p.get("which") or "destinations").lower()
    if which not in ("origin", "destinations"):
        raise go.OpsError("flow_ends which is origin or destinations")
    if go._families(gdf) - {"Point"}:
        raise go.OpsError("flow_ends needs the flow layer's points (the origins), as flow_lines, flow_assign and flow_tree read them")
    vals, val = _values(gdf, p, go, "flow_ends")
    if p.get("min_value") is not None or p.get("top"):    # the same rows a flow_lines layer draws
        keep_ = vals >= float(p["min_value"]) if p.get("min_value") is not None else np.ones(len(gdf), dtype=bool)
        if p.get("top"):
            top_ = set(np.argsort(-vals)[: int(p["top"])].tolist())
            keep_ &= np.array([i in top_ for i in range(len(vals))], dtype=bool)
        gdf, vals = gdf[keep_], vals[keep_]
    import flow_look
    sides = flow_look.sides(gdf, *destinations(gdf, p, ctx, go, "flow_ends"))
    g4 = gk.measure(gdf, "EPSG:4326")
    if which == "origin":
        xs, ys = g4.geometry.x.round(6).to_numpy(), g4.geometry.y.round(6).to_numpy()
        col = next((c for c in ([p.get("name_field")] if p.get("name_field") else []) + list(ORIGIN_COLS) if c in gdf.columns), None) or flow_look.names_column(gdf, p, sides[0])
    else:
        dx, dy = destinations(gdf, p, ctx, go, "flow_ends")
        xs, ys = np.round(dx, 6), np.round(dy, 6)
        col = next((c for c in ([p.get("name_field")] if p.get("name_field") else []) + list(NAME_COLS) if c in gdf.columns), None)
    keep = np.isfinite(xs) & np.isfinite(ys)
    groups: dict = {}
    for i in np.where(keep)[0]:
        k_ = (float(xs[i]), float(ys[i]))
        gr = groups.setdefault(k_, {"flow": 0.0, "rows": 0, "name": None})
        gr["flow"] += float(vals[i])
        gr["rows"] += 1
        if col is not None and gr["name"] is None:
            v = gdf[col].iloc[i]
            gr["name"] = None if v is None or (isinstance(v, float) and v != v) or not str(v).strip() else str(v)
    keys = list(groups)
    if which == "origin":
        fixed = str(p.get("label") or "").strip()
        labels = [groups[k_]["name"] or fixed or "Origin" for k_ in keys]
    else:
        labels = [groups[k_]["name"] or str(p.get("to_label") or "").strip() or None for k_ in keys]
    out = gk.measure(gpd.GeoDataFrame({"label": labels, "flow": [round(groups[k_]["flow"], 6) for k_ in keys], "rows": [groups[k_]["rows"] for k_ in keys]},
                           geometry=gpd.points_from_xy([k_[0] for k_ in keys], [k_[1] for k_ in keys]), crs="EPSG:4326"), gdf.crs)
    named = sum(1 for v in labels if v)
    find = []
    if which == "origin" and val and not str(p.get("unit") or "").strip() and "unit" in p:
        find.append({"id": "MAP-OPS-049", "severity": "WARN", "detail": {"value": val},
                     "message": f"flow widths: the volume '{val}' has no unit, so the key's numbers say nothing a reader can use; give the flow op "
                                f"unit: (tonnes, trips, Gbps) or the layer units: {{{val}: <unit>}}"})
    note = (f"{len(out)} {'origin' if which == 'origin' else 'destination'}(s) of the flows marked" + (f", {named} named from '{col}'" if col and named else ""))
    return go.OpResult(out, [note], find, go._prov("flow_ends", p, len(gdf), len(out), "EPSG:4326", which=which, named=named, sides=list(sides),
                                                  plural=(plural_of(labels) if which == "destinations" and len(out) != 1 else None)))
