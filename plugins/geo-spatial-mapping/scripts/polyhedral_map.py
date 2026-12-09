#!/usr/bin/env python3
"""polyhedral_map: a map on a polyhedral net, its own road through build_map (5.23.0, TODO "Polyhedral projections" C1 to C4 and "polyhedral
solids beyond the four": rhombicuboctahedron, myriahedral nets, an animated fold).

    build_map.py --spec world-football.yaml --out out/        (a MapSpec whose crs is {type: polyhedral, ...})
    polyhedral_map.py fold  world-football.yaml --out out/ [--frames 48]      the net folding into the solid, as a GIF

# 5.23.0 (TODO, waiting list: polyhedral projections; D12 held them so the rest shipped): the plan still loads the layers, the brand, the
# template and the credits (in lon/lat: the plan's CRS is EPSG:4326 on this road), then this module projects everything with polyhedral.py and
# draws the sheet itself, so the scale bar, the graticule, the locator and the labels are told the map is a net:
#   C1 `crs: {type: polyhedral, solid: truncated-icosahedron | icosahedron | cube | octahedron | dymaxion | rhombicuboctahedron | geodesic-N,
#      orientation: auto | native | [lon, lat, roll], net: auto | [face order]}`: gnomonic per face, clipped per face, the net joined across the
#      seams that carry the most land, lines split at the cut seams. `dymaxion` is Fuller's icosahedron (its corners in the ocean).
#   C2 `orientation: {auto: {keep_together: LAYER, avoid_seams: true, keep_off: [LAYER], north_within_deg: 35, tries, seed}}`: a seeded search.
#   C3 the free space between the faces holds the title, legend, notes and the solid; "north within N degrees" turns the net (the turn
#      that fits the sheet best within that range).
#   C4 `elements.inset: {kind: solid}`: the solid folded back up (orthographic, painter's order, shaded by the angle to the light), north up
#      as on the main map.
#   `crs.fold: true` (or {frames, seconds, size_px}): the net folding into the solid as an animated GIF beside the map.
# No scale bar is drawn across the net (MAP-POLY-004 says why; the scale at a face's centre is in the notes); no locator (the net is the world).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import polyhedral as ph  # noqa: E402

DEFAULT_SOLID = "truncated-icosahedron"
GRATICULE_DEG = 15
LAND_FILE = {"fine": "ne_50m_countries.parquet", "coarse": "ne_110m_countries.parquet"}
FOLD_DEFAULT = {"frames": 48, "seconds": 4.0, "size_px": 640}


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def is_polyhedral(spec) -> bool:
    if not isinstance(spec, dict):
        try:
            spec = gc.load_mapspec(Path(spec))
        except Exception:  # noqa: BLE001 - not a MapSpec: build_map says why
            return False
    crs = spec.get("crs") if isinstance(spec, dict) else None
    return isinstance(crs, dict) and str(crs.get("type") or "").lower() == "polyhedral"


def config(spec: dict) -> dict:
    """The polyhedral block, checked (MAP-POLY-001)."""
    c = dict(spec.get("crs") or {})
    name = str(c.get("solid") or DEFAULT_SOLID).lower()
    try:
        ph.solid(name)
    except ph.PolyError as ex:
        raise ph.PolyError(f"crs.solid: {ex}") from None
    o = c.get("orientation", "auto")
    auto = {}
    if isinstance(o, dict):
        if set(o) - {"auto"}:
            raise ph.PolyError("crs.orientation is auto, native, [lon, lat, roll] or {auto: {keep_together, avoid_seams, keep_off, north_within_deg}}")
        auto = dict(o.get("auto") or {})
        o = "auto"
    elif isinstance(o, (list, tuple)):
        ph.orientation_matrix(ph.solid(name), o)
    elif o not in ("auto", "native"):
        raise ph.PolyError("crs.orientation is auto, native, [lon, lat, roll] or {auto: {...}}")
    if name == "dymaxion" and o == "auto" and not auto:
        o = "native"                                    # Fuller's own placement is the point of the Dymaxion map
    net = c.get("net", "auto")
    if not (net == "auto" or (isinstance(net, list) and all(isinstance(x, int) for x in net))):
        raise ph.PolyError("crs.net is auto or a list of face numbers in the order they are joined")
    nw = auto.get("north_within_deg", c.get("north_within_deg", 35))
    if not (isinstance(nw, (int, float)) and 0 <= nw <= 180):
        raise ph.PolyError("north_within_deg is 0 to 180")
    layer_ids = {ly.get("id") for ly in spec.get("layers") or [] if isinstance(ly, dict)}
    for k in ("keep_together",):
        if auto.get(k) and auto[k] not in layer_ids:
            raise ph.PolyError(f"orientation.auto.{k} names layer '{auto[k]}', which the MapSpec does not have")
    for lid in auto.get("keep_off") or []:
        if lid not in layer_ids:
            raise ph.PolyError(f"orientation.auto.keep_off names layer '{lid}', which the MapSpec does not have")
    fold = c.get("fold", False)
    if fold is True:
        fold = dict(FOLD_DEFAULT)
    elif isinstance(fold, dict):
        fold = {**FOLD_DEFAULT, **fold}
    elif fold not in (False, None):
        raise ph.PolyError("crs.fold is true, false or {frames, seconds, size_px}")
    return {"solid": name, "orientation": o, "auto": auto, "net": net, "north_within_deg": float(nw), "fold": fold or None,
            "graticule": c.get("graticule", GRATICULE_DEG)}


def _plan_edit(spec: dict) -> None:
    spec["crs"] = {"display": "EPSG:4326", "alignment_check": False, "clip_to": "none"}
    spec["extent"] = {"mode": "bbox", "bbox": [-180, -90, 180, 90]}
    spec["basemap"] = {"provider": "none"}
    el = spec.setdefault("elements", {})
    for k in ("scale_bar", "locator", "north_arrow"):
        el[k] = {**(el.get(k) or {}), "on": False} if isinstance(el.get(k), dict) or k in el else {"on": False}


def _land(fine: bool):
    import geopandas as gpd
    return gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / LAND_FILE["fine" if fine else "coarse"]).to_crs("EPSG:4326")


def _points_of(layer) -> np.ndarray:
    g = layer.gdf.geometry
    c = g.representative_point() if not all(g.geom_type == "Point") else g
    return np.array([[p.x, p.y] for p in c if p is not None and not p.is_empty])


def _land_samples(land_union, n: int = 1500, seed: int = 7) -> np.ndarray:
    import shapely
    rng = np.random.default_rng(seed)
    z = rng.uniform(-1, 1, n * 3)
    lon = rng.uniform(-180, 180, n * 3)
    lat = np.degrees(np.arcsin(z))
    keep = shapely.contains_xy(land_union, lon, lat)
    return np.stack([lon[keep], lat[keep]], axis=1)[:n]


# ---------------------------------------------------------------------------------------------------------------- free space (C3)
def empty_rects(occ: np.ndarray, cell: float, min_w: float, min_h: float) -> list[tuple[float, float, float, float, float]]:
    """Maximal empty rectangles of an occupancy grid (row 0 at the top), as (x, y, w, h, area) in mm, largest first."""
    rows, cols = occ.shape
    h = np.zeros(cols, int)
    found = []
    for r in range(rows):
        h = np.where(occ[r], 0, h + 1)
        stack: list = []
        for c in range(cols + 1):
            cur = h[c] if c < cols else 0
            start = c
            while stack and stack[-1][1] >= cur:
                s, sh = stack.pop()
                w = c - s
                if sh * cell >= min_h and w * cell >= min_w:
                    found.append((s * cell, (r - sh + 1) * cell, w * cell, sh * cell, w * sh * cell * cell))
                start = s
            stack.append((start, cur))
    found.sort(key=lambda x: -x[4])
    return found


def _place(rects, need_w, need_h, taken, prefer="top-left"):
    """The first free rectangle that holds need_w x need_h and does not overlap one already taken; its top-left corner placement."""
    best = None
    for x, y, w, h, _a in rects:
        if w < need_w or h < need_h:
            continue
        for (px, py) in ((x, y), (x + w - need_w, y), (x, y + h - need_h), (x + w - need_w, y + h - need_h)):
            box = (px, py, need_w, need_h)
            if any(not (px + need_w <= tx or tx + tw <= px or py + need_h <= ty or ty + th <= py) for tx, ty, tw, th in taken):
                continue
            score = (py + px * 0.3) if prefer == "top-left" else (-(py + need_h) - px * 0.3) if prefer == "bottom" else (py - px * 0.3)
            if best is None or score < best[0]:
                best = (score, box)
    return None if best is None else best[1]


# ---------------------------------------------------------------------------------------------------------------- drawing
def _tf(scale: float, ox: float, oy: float):
    """net xy -> sheet mm (y down)."""
    def f(xy):
        a = np.asarray(xy, float)
        return np.stack([ox + a[:, 0] * scale, oy - a[:, 1] * scale], axis=1)
    return f


def _path(coords) -> str:
    import svg_draw as sd
    c = np.asarray(coords)
    if len(c) < 2:
        return ""
    return "M" + "L".join(f"{sd.num(x)} {sd.num(y)}" for x, y in c)


def _geom_path(g, tf) -> str:
    import shapely
    out = []
    for p in shapely.get_parts(g):
        if p.geom_type == "Polygon":
            out.append(_path(tf(np.asarray(p.exterior.coords))) + "Z")
            out += [_path(tf(np.asarray(r.coords))) + "Z" for r in p.interiors]
        elif p.geom_type == "LineString":
            out.append(_path(tf(np.asarray(p.coords))))
    return "".join(out)


def _shade(fill: str, k: float) -> tuple[str, float]:
    """A face's shade as an overlay: the label colour at this opacity over the face's own fill (colours stay the brand's)."""
    return fill, max(0.0, min(0.35, 0.35 * (1 - k)))


def solid_svg(net, faces_xy_land, tokens: dict, box: tuple, view, *, title: str = "") -> str:
    """C4: the solid folded up, orthographic, faces in painter's order, shaded by the angle to the light."""
    import svg_draw as sd
    x0, y0, w, h = box
    F3, M = ph.solid_faces_3d(net, 1.0)
    light = np.array([-0.4, 0.5, 0.77])
    light /= np.linalg.norm(light)
    items = []
    for f, P in F3.items():
        Q = P @ view.T
        n = net.solid.normals[f] @ M[f][0].T @ view.T
        if n[2] <= 0:
            continue
        items.append((float(Q[:, 2].mean()), f, Q, float(max(0.0, n @ light))))
    items.sort()
    r = min(w, h) / 2 * 0.95
    cx, cy = x0 + w / 2, y0 + h / 2

    def to_sheet(Q):
        return np.stack([cx + Q[:, 0] * r, cy - Q[:, 1] * r], axis=1)
    out = [f'<g class="gm-inset gm-solid" aria-label="{sd.esc(title or "The net folded back into the solid")}">']
    for _z, f, Q, k in items:
        poly = to_sheet(Q)
        out.append(f'<path d="{_path(poly)}Z" fill="{tokens["water"]}" stroke="none"/>')
        for g in faces_xy_land.get(f, []):
            import shapely
            for part in shapely.get_parts(g):
                if part.geom_type != "Polygon":
                    continue
                L3 = ph.lift(net, f, np.asarray(part.exterior.coords), M) @ view.T
                out.append(f'<path d="{_path(to_sheet(L3))}Z" fill="{tokens["land"]}" stroke="none"/>')
        _c, op = _shade(tokens["water"], k)
        if op > 0.01:
            out.append(f'<path d="{_path(poly)}Z" fill="{tokens["label"]}" fill-opacity="{sd.num(op)}" stroke="none"/>')
        out.append(f'<path d="{_path(poly)}Z" fill="none" stroke="{tokens["frame"]}" stroke-width="0.2" stroke-linejoin="round"/>')
    out.append("</g>")
    return "".join(out)


def _hex_rgb(c: str) -> tuple:
    c = str(c).lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def fold_gif(net, land_pieces: dict, tokens: dict, path: Path, *, frames: int = 48, seconds: float = 4.0, size_px: int = 640,
             view=None) -> Path:
    """The net folding into the solid (item 480): orthographic frames, painter's order, the faces shaded; held at both ends."""
    from PIL import Image, ImageDraw
    import shapely
    sol = net.solid
    if view is None:
        root = net.order[0]
        z = sol.normals[root]
        y = np.cross(z, [1, 0, 0]) if abs(z[0]) < 0.9 else np.cross(z, [0, 1, 0])
        y /= np.linalg.norm(y)
        view = np.stack([np.cross(y, z), y, z])
        view = ph.rot_axis([1, 0, 0], math.radians(-20)) @ view
    light = np.array([-0.4, 0.5, 0.77])
    light /= np.linalg.norm(light)
    bg, water, land_c, frame_c = (_hex_rgb(tokens[k]) for k in ("background", "water", "land", "frame"))
    imgs = []
    ts = [0.0] * 6 + [0.5 - 0.5 * math.cos(math.pi * i / (frames - 1)) for i in range(frames)] + [1.0] * 10
    for i, t in enumerate(ts):
        F3, M = ph.solid_faces_3d(net, t)
        spin = ph.rot_axis([0, 1, 0], math.radians(40 * t)) @ view
        im = Image.new("RGB", (size_px, size_px), bg)
        dr = ImageDraw.Draw(im)
        order = sorted(F3, key=lambda f: float((F3[f] @ spin.T)[:, 2].mean()))
        cur = np.vstack(list(F3.values())) @ spin.T
        mid = (cur[:, :2].max(axis=0) + cur[:, :2].min(axis=0)) / 2
        scale = size_px / 2 / max(float(np.abs(cur[:, :2] - mid).max()) * 1.08, 1e-9)       # the picture follows the shape as it folds

        def px(Q):
            return [(size_px / 2 + (q[0] - mid[0]) * scale, size_px / 2 - (q[1] - mid[1]) * scale) for q in Q]
        for f in order:
            Q = F3[f] @ spin.T
            n = sol.normals[f] @ M[f][0].T @ spin.T
            k = 0.45 + 0.55 * abs(float(n @ light))
            shade = (lambda c: tuple(int(v * k) for v in c))
            dr.polygon(px(Q), fill=shade(water), outline=frame_c)
            for g in land_pieces.get(f, []):
                for part in shapely.get_parts(g):
                    if part.geom_type == "Polygon" and len(part.exterior.coords) >= 3:
                        L3 = ph.lift(net, f, np.asarray(part.exterior.coords), M) @ spin.T
                        dr.polygon(px(L3), fill=shade(land_c))
        imgs.append(im.convert("P", palette=Image.ADAPTIVE, colors=64))
        del i
    path.parent.mkdir(parents=True, exist_ok=True)
    ms = max(20, int(seconds * 1000 / max(1, frames)))
    imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=ms, loop=0, optimize=False)
    return path


# ---------------------------------------------------------------------------------------------------------------- the build
def layout(net, cfg: dict, ref_ll, W: float, H: float, margin: float, title_box: tuple, legend_box: tuple, inset_box: tuple | None,
           findings: list, bottom_mm: float = 0.0) -> dict:
    """C3: turn the net (north within N degrees at the reference place, the turn that fits best), scale it to the sheet, and find room for the
    title, the legend and the solid in the free space between the faces; a band is taken only when there is none (MAP-POLY-005)."""
    from shapely.geometry import Polygon
    from shapely import STRtree
    up = 90.0 - ph.north_angle(net, *ref_ll)
    nw = cfg["north_within_deg"]
    best = None
    steps = np.arange(-nw, nw + 0.01, 5.0) if nw > 0 else np.array([0.0])
    base_polys = dict(net.polys)
    for d in steps:
        a = math.radians(up + d)
        Rm = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        P = np.vstack([p @ Rm.T for p in base_polys.values()])
        bw, bh = np.ptp(P[:, 0]), np.ptp(P[:, 1])
        s = min((W - 2 * margin) / bw, (H - 2 * margin - bottom_mm) / bh)
        if best is None or s > best[0] + 1e-9 or (abs(s - best[0]) < 1e-9 and abs(d) < abs(best[1])):
            best = (s, d)
    net.rotate(up + best[1])
    x0, y0, x1, y1 = net.bounds()

    def fit(top: float, bottom: float):
        s = min((W - 2 * margin) / (x1 - x0), (H - top - bottom) / (y1 - y0))
        ox = margin + ((W - 2 * margin) - (x1 - x0) * s) / 2 - x0 * s
        oy = top + ((H - top - bottom) - (y1 - y0) * s) / 2 + y1 * s
        return s, ox, oy
    taken_band = 0.0
    for attempt in range(3):
        s, ox, oy = fit(margin + taken_band, margin + bottom_mm)
        tf = _tf(s, ox, oy)
        sheet_polys = [Polygon(tf(p)).buffer(1.2) for p in net.polys.values()]
        tree = STRtree(sheet_polys)
        cell = 2.0
        cols, rows = int(W / cell), int(H / cell)
        occ = np.zeros((rows, cols), bool)
        import shapely
        xs = (np.arange(cols) + 0.5) * cell
        ys = (np.arange(rows) + 0.5) * cell
        X, Y = np.meshgrid(xs, ys)
        pts = shapely.points(X.ravel(), Y.ravel())
        hit = np.zeros(len(pts), bool)
        for pi, gi in zip(*tree.query(pts, predicate="intersects")):
            hit[pi] = True
        occ = hit.reshape(rows, cols)
        occ[:int(math.ceil(margin / cell)), :] = True
        occ[-int(math.ceil((margin + bottom_mm) / cell)):, :] = True
        occ[:, :int(math.ceil(margin / cell))] = True
        occ[:, -int(math.ceil(margin / cell)):] = True
        rects = empty_rects(occ, cell, min(title_box[0], legend_box[0], inset_box[0] if inset_box else 1e9) * 0.5, 6.0)
        taken: list = []
        t_at = _place(rects, *title_box, taken, "top-left")
        if t_at:
            taken.append(t_at)
        l_at = _place(rects, *legend_box, taken, "top-left") if t_at else None
        if l_at:
            taken.append(l_at)
        i_at = _place(rects, *inset_box, taken, "bottom") if (inset_box and t_at and l_at) else None
        if t_at and l_at and (i_at or not inset_box):
            return {"scale": s, "ox": ox, "oy": oy, "title": t_at, "legend": l_at, "inset": i_at, "turn_deg": round(up + best[1], 1),
                    "north_off_deg": round(best[1], 1), "band_mm": taken_band}
        taken_band += title_box[1] + 2
    findings.append(finding("MAP-POLY-005", "WARN", "the net leaves no free space for the title, legend and solid; a band at the top holds the "
                            "title and the legend sits over the net's corner (try orientation auto or a wider template)"))
    s, ox, oy = fit(margin + title_box[1] + 2, margin + bottom_mm)
    return {"scale": s, "ox": ox, "oy": oy, "title": (margin, margin, *title_box),
            "legend": (W - margin - legend_box[0], H - margin - bottom_mm - legend_box[1], *legend_box),
            "inset": None, "turn_deg": round(up + best[1], 1), "north_off_deg": round(best[1], 1), "band_mm": title_box[1] + 2}


def build(spec_path, out_dir, formats=None, *, brand=None, template=None, mode=None, fold_frames: int | None = None, **_ignored) -> dict:
    import shapely
    import map_plan as mp
    import svg_draw as sd
    import textmeasure as tm
    import brandlib as bl
    spec_path = Path(spec_path)
    raw = gc.load_mapspec(spec_path)
    findings: list[dict] = []
    try:
        cfg = config(raw)
    except ph.PolyError as ex:
        raise mp.PlanError(f"{ex.rule}: {ex}", gc.EXIT_LINT) from None
    if fold_frames:
        cfg["fold"] = {**(cfg["fold"] or FOLD_DEFAULT), "frames": int(fold_frames)}
    formats = [f for f in (formats or (raw.get("export") or {}).get("formats") or ["svg"]) if f != "html"]
    bad = [f for f in formats if f not in ("svg", "pdf", "png")]
    if bad:
        raise mp.PlanError(f"MAP-POLY-001: a polyhedral map writes svg, pdf and png (not {', '.join(bad)}); a web page of a net is not built", gc.EXIT_USAGE)
    plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, spec_edit=_plan_edit, use_tiles=False)
    t = plan.tokens
    W, H = (float(v) for v in plan.tpl["size_mm"])
    margin = float(plan.tpl.get("margin_mm") or 8)
    sol = ph.solid(cfg["solid"])
    land_g = _land(fine=len(sol.faces) <= 40)
    land_u = shapely.union_all(land_g.geometry.values)
    shapely.prepare(land_u)
    layers = {l.id: l for l in plan.layers}
    together = _points_of(layers[cfg["auto"]["keep_together"]]) if cfg["auto"].get("keep_together") in layers else None
    off = [_points_of(layers[i]) for i in cfg["auto"].get("keep_off") or [] if i in layers]
    report: dict = {"solid": sol.name, "faces": len(sol.faces), "face_kinds": sorted({sol.kind_of(f) for f in range(len(sol.faces))})}
    if cfg["orientation"] == "auto":
        R, orep = ph.auto_orientation(sol, together=together, off_seams=np.vstack(off) if off else None, land=_land_samples(land_u, 600),
                                      tries=int(cfg["auto"].get("tries", 3000 if len(sol.faces) <= 40 else 600)), seed=int(cfg["auto"].get("seed", 22)))
        report["orientation"] = {"mode": "auto", **orep}
        if together is not None and orep.get("together_faces", 1) > 1:
            findings.append(finding("MAP-POLY-003", "INFO", f"layer '{cfg['auto']['keep_together']}' spans {orep['together_faces']} faces at the best of "
                                    f"{orep['tries']} orientations; it cannot sit on one face of the {sol.name}", orep))
    else:
        R = ph.orientation_matrix(sol, None if cfg["orientation"] == "native" else cfg["orientation"])
        report["orientation"] = {"mode": "native" if cfg["orientation"] == "native" else "given", "value": cfg["orientation"]}
    weights = ph.seam_land(sol, R, lambda x, y: shapely.contains_xy(land_u, x, y))
    if together is not None and len(together):
        c = np.mean(ph.to_xyz(*together.T), axis=0)
        ref_ll = tuple(ph.to_lonlat(c))
        root = int(ph.face_of(sol, (c / np.linalg.norm(c))[None] @ R.T)[0])
    else:
        face_land = {}
        for (f, g), w in weights.items():
            face_land[f] = face_land.get(f, 0.0) + w
        root = max(face_land, key=face_land.get) if face_land else 0
        ref_ll = tuple(ph.to_lonlat(sol.centers[root] @ R))
    try:
        net = ph.unfold(sol, R, root=root, order=None if cfg["net"] == "auto" else cfg["net"], weights=weights)
    except ph.PolyError as ex:
        raise mp.PlanError(f"{ex.rule}: {ex}", gc.EXIT_LINT) from None
    report.update(root_face=root, cut_land_share=net.cut_land, overlaps=list(net.overlaps))
    if net.overlaps:
        findings.append(finding("MAP-POLY-002", "WARN", f"{len(net.overlaps)} face(s) of the {sol.name} net overlap others: no tree of this solid "
                                "keeps every face apart with these seams joined; try net auto with another orientation, or fewer faces", net.overlaps))
    # the title, legend and solid sizes, then the layout (C3)
    title = __import__("text_lint").title_text(plan.spec)
    sub = str(((plan.spec.get("elements") or {}).get("title") or {}).get("subtitle") or "")
    fonts = plan.tpl.get("fonts") or {}
    t_pt, s_pt, l_pt, n_pt = (float(fonts.get(k) or d) for k, d in (("title", 18), ("subtitle", 10), ("legend", 7.5), ("note", 6)))
    tw = max(tm.width_mm(title, t_pt, 700), tm.width_mm(sub, s_pt) if sub else 0) + 2
    th = t_pt * tm.PT_MM * 1.25 + (s_pt * tm.PT_MM * 1.4 if sub else 0) + 1
    drawn = [l for l in plan.layers if getattr(l, "draw", True) and l.gdf is not None and len(l.gdf)]
    entries = []
    for l in drawn:
        if l.cls is not None and l.colors:
            entries.append((l.title, None, l.kind))
            entries += [(lab, l.colors[i], l.kind) for i, lab in enumerate(l.cls.labels)]
        else:
            entries.append((l.title, l.fill or l.stroke or t["emphasis"], l.kind))
    lw = max([tm.width_mm(str(e[0]), l_pt) + 8 for e in entries] + [30])
    lh = (len(entries) + 1) * l_pt * tm.PT_MM * 1.6 + 2
    inset_on = str(((plan.spec.get("elements") or {}).get("inset") or {}).get("kind") or (raw.get("elements") or {}).get("inset", {}).get("kind") or "") == "solid"
    isz = min(W, H) * 0.28
    notes_h = n_pt * tm.PT_MM * 3.4
    lay = layout(net, cfg, ref_ll, W, H, margin, (tw, th), (lw, lh), (isz, isz) if inset_on else None, findings, bottom_mm=notes_h)
    tf = _tf(lay["scale"], lay["ox"], lay["oy"])
    # the drawing
    pieces_land: dict = {}
    for g in land_g.geometry.values:
        for f, pg in ph.project_geom(net, g):
            pieces_land.setdefault(f, []).append(pg)
    body = [f'<rect x="0" y="0" width="{sd.num(W)}" height="{sd.num(H)}" fill="{t["background"]}"/>', '<g class="gm-net">']
    for f in net.order:
        body.append(f'<path d="{_path(tf(net.polys[f]))}Z" fill="{t["water"]}" stroke="none" data-face="{f}" data-kind="{sol.kind_of(f)}"/>')
    body.append(f'<g fill="{t["land"]}" stroke="{t["frame"]}" stroke-width="0.12" stroke-linejoin="round">')
    for f, gs in pieces_land.items():
        body += [f'<path d="{_geom_path(g, tf)}"/>' for g in gs]
    body.append("</g>")
    gstep = cfg["graticule"]
    if gstep:
        gl = []
        for lon in range(-180, 180, int(gstep)):
            gl += ph.project_geom(net, shapely.LineString([(lon, -89.9), (lon, 89.9)]))
        for lat in range(-90 + int(gstep), 90, int(gstep)):
            gl += ph.project_geom(net, shapely.LineString([(-180, lat), (180, lat)]))
        body.append(f'<g fill="none" stroke="{t["frame"]}" stroke-width="0.1" stroke-opacity="0.6" class="gm-graticule">'
                    + "".join(f'<path d="{_geom_path(g, tf)}"/>' for _f, g in gl) + "</g>")
    counts = {}
    for l in drawn:
        assigned = np.asarray(l.cls.assigned) if (l.cls is not None and len(l.cls.assigned) == len(l.gdf)) else None
        out_l = [f'<g class="gm-layer" data-layer="{sd.esc(l.id)}">']
        n_parts = 0
        for i, geom in enumerate(l.gdf.geometry.values):
            if geom is None or geom.is_empty:
                continue
            col = (t["no_data"] if assigned[i] < 0 else l.colors[assigned[i]]) if assigned is not None else (l.fill or l.stroke or t["emphasis"])
            for _f, pg in ph.project_geom(net, geom):
                n_parts += 1
                if pg.geom_type == "Point":
                    x, y = tf(np.array([[pg.x, pg.y]]))[0]
                    r = float((l.symbol or {}).get("size") or 3.0) * 0.18
                    out_l.append(f'<circle cx="{sd.num(x)}" cy="{sd.num(y)}" r="{sd.num(r)}" fill="{col}" stroke="{t["background"]}" stroke-width="0.2"/>')
                elif l.kind == "line" or pg.geom_type.endswith("LineString"):
                    out_l.append(f'<path d="{_geom_path(pg, tf)}" fill="none" stroke="{col}" stroke-width="{sd.num(max(0.2, l.stroke_w_mm))}" stroke-linecap="round"/>')
                else:
                    out_l.append(f'<path d="{_geom_path(pg, tf)}" fill="{col}" fill-opacity="{sd.num(l.fill_opacity)}" stroke="{l.stroke or t["frame"]}" '
                                 f'stroke-width="{sd.num(max(0.08, l.stroke_w_mm))}" fill-rule="evenodd"/>')
        out_l.append("</g>")
        counts[l.id] = n_parts
        body += out_l
    body.append(f'<g fill="none" stroke="{t["frame"]}" stroke-width="0.25" stroke-linejoin="round" class="gm-faces">'
                + "".join(f'<path d="{_path(tf(net.polys[f]))}Z"/>' for f in net.order) + "</g></g>")
    # furniture
    tx, ty, _w, _h = lay["title"]
    body.append('<g class="gm-title">' + sd.text(tx, ty + t_pt * tm.PT_MM, title, t_pt, t["label"], weight=700)
                + (sd.text(tx, ty + t_pt * tm.PT_MM * 1.25 + s_pt * tm.PT_MM * 1.1, sub, s_pt, t["label"]) if sub else "") + "</g>")
    lx, ly, lw_, lh_ = lay["legend"]
    leg = ['<g class="gm-legend">' + sd.rect(lx, ly, lw_, lh_, fill=t["legend_bg"], stroke=t["legend_frame"], sw=0.2)]
    yy = ly + l_pt * tm.PT_MM * 1.4
    for lab, col, kind in entries:
        if col is None:
            leg.append(sd.text(lx + 2, yy, str(lab), l_pt, t["label"], weight=600))
        else:
            if kind == "point":
                leg.append(f'<circle cx="{sd.num(lx + 3.5)}" cy="{sd.num(yy - 1)}" r="1.2" fill="{col}"/>')
            elif kind == "line":
                leg.append(f'<path d="M{sd.num(lx + 2)} {sd.num(yy - 1)}L{sd.num(lx + 5.5)} {sd.num(yy - 1)}" stroke="{col}" stroke-width="0.6"/>')
            else:
                leg.append(sd.rect(lx + 2, yy - 2.6, 3.5, 2.6, fill=col, stroke=t["frame"], sw=0.1))
            leg.append(sd.text(lx + 7, yy, str(lab), l_pt, t["label"]))
        yy += l_pt * tm.PT_MM * 1.6
    leg.append("</g>")
    body += leg
    if inset_on:
        if lay["inset"]:
            view = ph.view_matrix(ref_ll[0], ref_ll[1], R)
            body.append(solid_svg(net, pieces_land, t, lay["inset"], view, title=f"The {sol.name} folded up"))
            report["inset"] = "solid"
        else:
            findings.append(finding("MAP-POLY-005", "WARN", "no free space between the faces holds the folded solid; it is left out"))
    kpu = ph.km_per_unit(net, root)
    km_cm = kpu / lay["scale"] * 10
    corner = 1.0 / float(np.min(sol.verts[sol.faces[root]] @ sol.centers[root])) ** 2
    note = (f"{sol.name.replace('-', ' ').capitalize()} net, gnomonic on each face. Scale at a face's centre: 1 cm is about {km_cm:,.0f} km, "
            f"growing to {corner:.1f} times that at its corners; no single scale bar holds across the seams.")
    credits = sorted({str((l.provenance or {}).get("attribution") or (l.provenance or {}).get("source") or "").strip() for l in drawn} - {""})
    src = "Sources: " + "; ".join(credits + ["Natural Earth"]) + "."
    body.append('<g class="gm-notes">' + sd.text(margin, H - margin + n_pt * tm.PT_MM * 0.2 - n_pt * tm.PT_MM * 1.5, note, n_pt, t["label"])
                + sd.text(margin, H - margin + n_pt * tm.PT_MM * 0.2, src, n_pt, t["label"]) + "</g>")
    findings.append(finding("MAP-POLY-004", "INFO", "a polyhedral net has no single scale: the scale bar is left out and the scale at a face's "
                            f"centre is in the notes (1 cm is about {km_cm:,.0f} km there)", {"km_per_cm_at_centre": round(km_cm, 1)}))
    style = bl.inter_font_face_css() + ".gm-t{font-family:Inter,sans-serif;font-kerning:normal;}.gm-num{font-variant-numeric:tabular-nums;}"
    svg = (sd.sheet_open(W, H, title)[:-1] + f' data-map-brand="{sd.esc(plan.brand)}" data-map-id="{sd.esc(plan.spec["id"])}" data-crs="polyhedral:{sol.name}">'
           + f"<title>{sd.esc(title)}</title><desc>{sd.esc(str(plan.spec.get('message') or ''))}</desc><style>{style}</style>" + "".join(body) + "</svg>")
    import map_render as mr
    stem = f"{plan.pack['tokens'].get('output_prefix', '')}{plan.spec['id']}_{plan.tpl_name}_v{mr.today().strftime('%Y%m%d')}"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = []
    (out / f"{stem}.svg").write_text(svg, encoding="utf-8")
    files.append(out / f"{stem}.svg")
    if "pdf" in formats or "png" in formats:
        import map_export as mx
        pdf = mx.to_pdf_bytes(svg, title)
        if "pdf" in formats:
            (out / f"{stem}.pdf").write_bytes(pdf)
            files.append(out / f"{stem}.pdf")
        if "png" in formats:
            dpi = float((plan.spec.get("export") or {}).get("dpi") or 150)
            (out / f"{stem}.png").write_bytes(mx.rasterize(pdf, dpi, svg))
            files.append(out / f"{stem}.png")
    if "svg" not in formats:
        (out / f"{stem}.svg").unlink(missing_ok=True)
        files = [f for f in files if f.suffix != ".svg"]
    if cfg["fold"]:
        g = fold_gif(net, pieces_land, t, out / f"{stem}_fold.gif", frames=int(cfg["fold"]["frames"]), seconds=float(cfg["fold"]["seconds"]),
                     size_px=int(cfg["fold"]["size_px"]))
        files.append(g)
        report["fold"] = {"file": str(g), **cfg["fold"]}
    report.update(layout={k: lay[k] for k in ("turn_deg", "north_off_deg", "band_mm")}, features=counts, km_per_cm_at_centre=round(km_cm, 1))
    findings = list(plan.findings) + findings
    findings = [f for f in findings if f.get("id") not in ("MAP-CRS-001", "MAP-CRS-002")]       # the plan's lon/lat is this road's, not the map's
    return {"id": plan.spec["id"], "stem": stem, "template": plan.tpl_name, "brand": plan.brand, "crs": f"polyhedral:{sol.name}",
            "files": [str(f) for f in files], "findings": findings, "blocked": any(f.get("severity") == "BLOCK" for f in findings),
            "polyhedral": report, "svg_bytes": len(svg.encode("utf-8"))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "fold"):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--out", required=True)
        p.add_argument("--formats", default="")
        p.add_argument("--frames", type=int, default=FOLD_DEFAULT["frames"])
    a = ap.parse_args(argv)
    import map_plan as mp
    try:
        if a.cmd == "fold":
            res = build(a.spec, a.out, ["svg"], fold_frames=a.frames)
        else:
            res = build(a.spec, a.out, [f for f in a.formats.split(",") if f] or None)
    except (mp.PlanError, ph.PolyError) as ex:
        print(f"polyhedral_map: {ex}", file=sys.stderr)
        return gc.EXIT_LINT
    res.pop("_net", None)
    print(json.dumps(res, indent=2, default=str))
    return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
