#!/usr/bin/env python3
"""polyhedral_map: a map on a polyhedral net, its own road through build_map (5.23.0, TODO "Polyhedral projections" C1 to C4 and "polyhedral
solids beyond the four": rhombicuboctahedron, myriahedral nets, an animated fold).

    build_map.py --spec world-football.yaml --out out/        (a MapSpec whose crs is {type: polyhedral, ...})
    polyhedral_map.py fold  world-football.yaml --out out/ [--frames 48]      the net folding into the solid, as a GIF
    polyhedral_map.py build world-football.yaml --out out/ [--formats svg,pdf,png] [--strict]

# 5.24.0 (docs/spec-one-contract-2026-12-09.md, W1, W4, W5): a net keeps the contract a print map keeps: the standing rules, the lint
# families through the ledger, stamped files read back, the provenance sidecar, the terms register and a result record (deliver.finish).

# 5.23.0 (TODO, waiting list: polyhedral projections; D12 held them so the rest shipped): the plan still loads the layers, the brand, the
# template and the credits (in lon/lat: the plan's CRS is EPSG:4326 on this road), then this module projects everything with polyhedral.py and
# draws the sheet itself, so the scale bar, the graticule, the locator and the labels are told the map is a net:
#   C1 `crs: {type: polyhedral, solid: truncated-icosahedron | icosahedron | cube | octahedron | dymaxion | rhombicuboctahedron | geodesic-N,
#      orientation: auto | native | [lon, lat, roll], net: auto | [face order]}`: gnomonic per face, clipped per face, the net joined across the
#      seams that carry the most land, lines split at the cut seams. `dymaxion` is Fuller's icosahedron (its corners in the ocean).
#   C2 `orientation: {auto: {keep_together: LAYER, keep_off: [LAYER], north_within_deg: 35, tries, seed}}`: a seeded search.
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
import legend as lg  # noqa: E402
import legend_draw as ld  # noqa: E402
import polyhedral as ph  # noqa: E402
import geom as gk  # noqa: E402
import svg_draw as sd  # noqa: E402
from display import key as mapkey  # noqa: E402
from display import symbols  # noqa: E402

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
            raise ph.PolyError("crs.orientation is auto, native, [lon, lat, roll] or {auto: {keep_together, keep_off, north_within_deg}}")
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
    # 5.24.0 (audit PS-03): the net's own `elements.inset: {kind: solid}` is read by this road and is not the plan's element
    el.pop("inset", None)
    for k in ("scale_bar", "inset_map", "north_arrow"):
        el[k] = {**(el.get(k) if isinstance(el.get(k), dict) else {}), "on": False}


# 5.24.0 (spec one-contract W5; audit L-02): what a net cannot be checked for, said in the result's ledger beside the families that ran.
# The plan on this road is in lon/lat and has no single frame, so the checks that read one projection's frame have nothing to read.
NET_SKIPPED = {
    "rules.layout": "a net lays out its own sheet (the title, the legend and the solid in the free space between the faces, the logo and "
                    "notes along the foot); the MapSpec's element positions and its locator, north arrow, scale bar, names and ground "
                    "settings are not read on a net",
    "cartographic.frame": "a net has no single frame or scale: the frame-fill, scale bar, north arrow and locator checks read one projection "
                          "(MAP-POLY-004 says where the scale holds)",
    "story.measures": "the message check measures the drawing of one projection (its focus and its furniture); a net has no such report",
}
# findings of the plan's lon/lat stand-in, which is this road's and not the map's
NET_NOT_THE_MAPS = ("MAP-CRS-001", "MAP-CRS-002")


def _land_entry(fine: bool) -> dict | None:
    """The library entry of the land the net draws (the bundled Natural Earth countries)."""
    import map_plan as mp
    import ref_library as rl
    eid = mp.NE_COUNTRY_DETAIL["50m" if fine else "110m"]
    return next((x for x in rl.all_entries("all") if x.get("id") == eid), None)


def _land_record(e: dict | None, crs_used: str, rows: int) -> dict | None:
    """The provenance record of that land."""
    if e is None:
        return None
    src = e.get("source") or {}
    lic = e.get("license") or {}
    return {"layer_id": "basemap:land", "source_name": f"{src.get('publisher', '')}, {src.get('product', e.get('title'))}".strip(", "),
            "source_url": src.get("url"), "retrieved_at": str(e.get("url_verified_on") or (e.get("maintenance") or {}).get("reviewed_on")),
            "license": lic.get("class"), "attribution_text": lic.get("attribution_text"), "crs_original": "EPSG:4326", "crs_used": crs_used,
            "transformations": ["projected onto the faces of the solid (gnomonic on each face) and cut at the net's seams"], "row_count": int(rows),
            "library_ref": e["id"], "library_rev": e.get("rev")}


def _file_checks(path, plan, *, checks, size_mm=None, dpi=None) -> list[dict]:
    """5.24.0 (spec one-contract W5; audit L-02): the output and brand guards of one written file. deliver.file_checks is the one place
    for them; an edition without it yet runs the same guards here, as build_map calls them."""
    import deliver
    import lint_run
    # a file of ONE map (lint_run.map_file_checks: a PDF of two pages is a BLOCK), else the shared check by file type
    fc = getattr(lint_run, "map_file_checks", None) or getattr(deliver, "file_checks", None)
    if fc is not None:
        return list(fc(path, plan, checks=checks, size_mm=size_mm, dpi=dpi) or [])
    import output_lint
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".svg":
        text = p.read_text(encoding="utf-8")
        return checks.run("brand", lambda: lint_run.guard_findings(text, plan)) + checks.run("output", lambda: output_lint.check_svg(text))
    if ext == ".pdf":
        return checks.run("output", lambda: output_lint.check_pdf(str(p), size_mm, fonts_allowed=lint_run.pdf_fonts(plan)))
    if ext == ".png":
        return checks.run("output", lambda: output_lint.check_png(str(p), size_mm, dpi))
    return []


def _land(fine: bool):
    import geopandas as gpd
    return gk.measure(gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / LAND_FILE["fine" if fine else "coarse"]), "EPSG:4326")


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
def _drawn(m, pg, tf, mm: float) -> str:
    """One piece of a feature as its mark (display/symbols.Mark), `mm` the size of a point."""
    dash = f' stroke-dasharray="{sd.esc(m.dash)}"' if m.dash else ""
    edge = f'stroke="{m.stroke}" stroke-width="{sd.num(m.stroke_mm)}" stroke-opacity="{sd.num(m.stroke_opacity)}"{dash}' if m.stroke and m.stroke_mm > 0 else 'stroke="none"'
    if pg.geom_type == "Point":
        x, y = tf(np.array([[pg.x, pg.y]]))[0]
        if m.ring_mm:
            return f'<path d="{sd.symbol_path(m.shape, x, y, max(mm - m.ring_mm, m.ring_mm))}" fill="none" stroke="{m.fill}" stroke-width="{sd.num(m.ring_mm)}"/>'
        return f'<path d="{sd.symbol_path(m.shape, x, y, mm)}" fill="{m.fill}" fill-opacity="{sd.num(m.opacity)}" {edge}/>'
    path = _geom_path(pg, tf)
    if m.kind == "line":
        under = m.casing and f'<path d="{path}" fill="none" stroke="{m.casing["color"]}" stroke-width="{sd.num(m.stroke_mm + m.casing["extra_mm"])}"/>'
        return f'{under or ""}<path d="{path}" fill="none" {edge} stroke-linecap="round"/>'
    return f'<path d="{path}" fill="{m.fill or "none"}" fill-opacity="{sd.num(m.opacity)}" {edge} fill-rule="evenodd"/>'


def layer_on_faces(plan, l, net, tf) -> tuple[str, int, list]:
    """A layer on the faces of the net, each feature drawn as the mark the display record gives it; how many pieces there are, and of which
    classes."""
    out, n, seen = [], 0, set()
    for part, _rest in symbols.parts(plan, l):
        marks, g = symbols.marks(plan, part), part.gdf
        classed = part.cls is not None and len(part.cls.assigned) == len(g) and part.role != "proportional"
        assigned = [int(x) for x in part.cls.assigned] if classed else [None] * len(g)
        values = g[part.value_field].to_numpy(dtype="float64", na_value=np.nan) if part.role == "proportional" else None
        scale = symbols.size_scale(plan, l) if values is not None else None
        rows = []
        for i in symbols.draw_order(part, np.asarray(part.cls.assigned) if classed else None, values, len(g)):
            m, geom = marks.get(assigned[i]), g.geometry.values[i]
            if m is None or geom is None or geom.is_empty or not symbols.seen(m) or (values is not None and not values[i] > 0):
                continue
            mm = symbols.sized_mm(values[i], *scale) if scale else m.size_mm
            rows += [_drawn(m, pg, tf, mm) for _f, pg in ph.project_geom(net, geom)]
            seen.add(assigned[i])
        n += len(rows)
        out.append(f'<g id="gm-layer-{sd.esc(part.id)}" class="gm-layer" data-layer="{sd.esc(part.id)}" opacity="{sd.num(float(getattr(part, "group_opacity", 1.0)))}"{symbols.ink_note(getattr(part, "flat_at", ()))}>{"".join(rows)}</g>')
    return "".join(out), n, sorted(seen, key=str)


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


def build(spec_path, out_dir, formats=None, *, brand=None, template=None, mode=None, fold_frames: int | None = None, strict: bool = False,
          draft: bool = False, keep: bool = False, spec_edit=None, pol: dict | None = None, export_options: dict | None = None,
          **_ignored) -> dict:
    """A map on a polyhedral net, from its MapSpec.
    5.24.0 (spec one-contract W1, W4, W5; audits L-02, PS-03, BLD-08): a net left build_map before the rules, every lint after the plan,
    the provenance sidecar and the terms register, and its files failed the brand guards by hand. It keeps the contract a print map keeps:
    the standing rules act on the MapSpec before it is planned (policy.on_build, as build_map's own wrapper; a caller that ran them hands
    in its `spec_edit` and the `pol` it filled), the sheet carries the stamps and hidden accreditation, the PDF and PNG are stamped, the
    lint families of one map run on what a net has (NET_SKIPPED says what it has not), the files are read back, the sidecar and the terms
    register are written, and the build ends in deliver.finish. `draft` writes one small picture in place of the full set."""
    import copy
    import os
    import shapely
    import credits
    import deliver
    import lint_run
    import map_plan as mp
    import map_render as mr
    import provenance
    from display import record
    import textmeasure as tm
    spec_path = Path(spec_path)
    raw = gc.load_mapspec(spec_path)
    findings: list[dict] = []
    own_rules = pol is None
    pol = pol if pol is not None else {"dev": None, "reverted": [], "intent": []}

    def edit(spec):                                       # a caller's edit, then the rules on the MapSpec as the person wrote it, then this road's own plan
        if spec_edit:
            spec_edit(spec)
        if own_rules:
            try:
                import policy as _policy
                _policy.on_build(spec, pol)
            except Exception as ex:  # noqa: BLE001 - the rules never stop a build they cannot read
                pol["error"] = type(ex).__name__
        _plan_edit(spec)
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
    plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, spec_edit=edit, use_tiles=False)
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
    blocks = [b for b in mapkey.blocks(plan) if b.get("layer") in {l.id for l in drawn}]
    fit = lg.fit_legend(blocks, W * 0.4, H * 0.6, start_pt=l_pt)
    lw, lh = float(fit["size"]["width"]), float(fit["size"]["height"])
    inset_on = str(((plan.spec.get("elements") or {}).get("inset") or {}).get("kind") or (raw.get("elements") or {}).get("inset", {}).get("kind") or "") == "solid"
    isz = min(W, H) * 0.28
    # 5.24.0 (audit PS-03): the standing rules say the logo is on (data/policy.yaml, lower left), and a net drew none, so a put-back
    # "drawn as on" would have been false. The brand's mark stands in the notes band, the notes beside it, as on a comparison sheet;
    # `elements.logo.on: false` (asked for) leaves it out.
    land_e = _land_entry(len(sol.faces) <= 40)
    cplan = copy.copy(plan)                                # what the net draws, for its credits: these layers and its own land
    cplan.layers, cplan.basemap = list(drawn), [{"kind": "land", "entry": land_e}] if land_e else []
    row, foot_y = n_pt * tm.PT_MM, H - margin + n_pt * tm.PT_MM * 0.2
    logo_svg, logo_w = "", 0.0
    if ((plan.spec.get("elements") or {}).get("logo") or {}).get("on", True) is not False:
        logo_h = min(float(plan.tpl.get("logo_height_mm", 10)), row * 3.4)
        logo_svg, logo_w = mr.logo_markup(plan, t["background"], margin, foot_y - logo_h, logo_h)
    nx = margin + (logo_w + 3.0 if logo_svg else 0.0)
    src = tm.wrap(credits.consolidated(cplan)[0], W - margin - nx, n_pt)
    notes_h = row * (3.4 + 1.3 * (len(src) - 1))
    lay = layout(net, cfg, ref_ll, W, H, margin, (tw, th), (lw, lh), (isz, isz) if inset_on else None, findings, bottom_mm=notes_h)
    tf = _tf(lay["scale"], lay["ox"], lay["oy"])
    # the drawing
    pieces_land: dict = {}
    for g in land_g.geometry.values:
        for f, pg in ph.project_geom(net, g):
            pieces_land.setdefault(f, []).append(pg)
    body = [sd.rect(0, 0, W, H, t["background"], extra='class="gm-page"'), '<g class="gm-net">']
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
    counts, classes = {}, {}
    for l in drawn:
        got, counts[l.id], classes[l.id] = layer_on_faces(plan, l, net, tf)
        body.append(got)
    body.append(f'<g fill="none" stroke="{t["frame"]}" stroke-width="0.25" stroke-linejoin="round" class="gm-faces">'
                + "".join(f'<path d="{_path(tf(net.polys[f]))}Z"/>' for f in net.order) + "</g></g>")
    # furniture. 5.24.0 (audit PS-03): `elements.title.on` and `elements.legend.on` mean on a net what they mean on a print map (the net
    # drew both whatever they said, so the deviations table and the drawing disagreed); off, the free space keeps their room
    els_ = plan.spec.get("elements") or {}
    title_on = (els_.get("title") or {}).get("on", True) is not False
    legend_on = (els_.get("legend") or {}).get("on", True) is not False
    tx, ty, _w, _h = lay["title"]
    if title_on:
        body.append('<g class="gm-title">' + sd.text(tx, ty + t_pt * tm.PT_MM, title, t_pt, t["label"], weight=700)
                    + (sd.text(tx, ty + t_pt * tm.PT_MM * 1.25 + s_pt * tm.PT_MM * 1.1, sub, s_pt, t["label"]) if sub else "") + "</g>")
    lx, ly, _lw, _lh = lay["legend"]
    if legend_on:
        body.append(ld.draw_legend(blocks, fit, lx, ly, t))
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
    if logo_svg:
        body.append(f'<g class="gm-logo">{logo_svg}</g>')
        report["logo"] = True
    top = foot_y - row * 1.3 * (len(src) - 1)
    body.append('<g class="gm-notes">' + sd.text(nx, top - row * 1.5, note, n_pt, t["label"])
                + "".join(sd.text(nx, top + row * 1.3 * k, ln, n_pt, t["label"]) for k, ln in enumerate(src)) + "</g>")
    findings.append(finding("MAP-POLY-004", "INFO", "a polyhedral net has no single scale: the scale bar is left out and the scale at a face's "
                            f"centre is in the notes (1 cm is about {km_cm:,.0f} km there)", {"km_per_cm_at_centre": round(km_cm, 1)}))
    # 5.24.0 (audits L-02, BLD-08): the sheet through the renderer's own page assembly, so it carries the brand and edition stamps, the
    # hidden accreditation and the pack's faces (the hand-written root failed MAP-BRAND-010 and MAP-BRAND-004)
    crs_label = f"polyhedral:{sol.name}"
    aplan = copy.copy(plan)
    aplan.crs = crs_label                                  # the map's projection in the metadata and the records; the plan keeps its lon/lat
    alt = str(plan.spec.get("message") or title)
    svg = mr.assemble_page(aplan, W, H, "".join(body), title, alt).replace("<svg ", f'<svg data-crs="{sd.esc(crs_label)}" ', 1)
    stem = f"{plan.pack['tokens'].get('output_prefix', '')}{plan.spec['id']}_{plan.tpl_name}{mr.pack_suffix(plan)}_v{mr.today().strftime('%Y%m%d')}"
    report.update(layout={k: lay[k] for k in ("turn_deg", "north_off_deg", "band_mm")}, features=counts, km_per_cm_at_centre=round(km_cm, 1))
    recs = provenance.records(aplan)
    land_rec = _land_record(land_e, crs_label, len(land_g))
    if land_rec:
        recs.append(land_rec)
    # ---- the lint families of one map, on what a net has (lint_run.plan_checks), through the ledger
    checks = deliver.Checks()
    plan.findings = [f for f in plan.findings if f.get("id") not in NET_NOT_THE_MAPS]      # the plan's lon/lat is this road's, not the map's
    net_report = {"polyhedral": report, "overlays": {**({"title": {"rect_mm": list(lay["title"])}} if title_on else {}),
                                                     **({"legend": {"rect_mm": list(lay["legend"])}} if legend_on else {})},
                  "drawn_classes": classes, **({"key": mapkey.rows(blocks)} if legend_on else {}), "notes": [note]}
    rendered = mr.Rendered(svg=svg, report=net_report, findings=findings, filename_stem=stem, title=title, alt_text=alt)
    lint_fs, story_measures = lint_run.plan_checks(plan, rendered, checks=checks, draft=draft, recs=recs, out_dir=out_dir)
    for fam, why in NET_SKIPPED.items():
        checks.skipped(fam, why)
    findings = [f for f in lint_fs if not _reads_one_projection(f)]
    dpi = float((plan.spec.get("export") or {}).get("dpi") or 150)
    extra = {"id": plan.spec["id"], "template": plan.tpl_name, "brand": plan.brand, "crs": crs_label, "polyhedral": report, "report": net_report,
             "notes": list(plan.notes) + [note], "dpi": dpi, "svg_bytes": len(svg.encode("utf-8")),
             "story": {"message": plan.spec.get("message"), "measures": story_measures}, "display": {"polyhedral": record.of_print(cplan, rendered, "polyhedral", src)}}
    state: dict = {"files": [], "written": []}

    def done():
        import text_lint
        el = (plan.spec.get("elements") or {}).get("title") or {}
        extra["map_text"] = {"title": title, "subtitle": sub or None, "supplied": bool(el.get("text")),
                             "callout": text_lint.summary_lines(findings, client=__import__("ref_select").is_public(plan.spec.get("audience")))}
        if keep:                                          # the objects a pipeline packages from; never serialised
            extra["_objects"] = {"plan": plan, "rendered": rendered, "records": recs, "methods": None}
        # the shared finish (deliver.py): the rules' own findings and ledger line, what does not apply left out and counted, sorted,
        # `--strict`, the record. The job is told by the road itself, as for a print map.
        res = deliver.finish("polyhedral", stem=stem, out_dir=out_dir, files=state["files"], findings=findings, checks=checks, spec_path=spec_path,
                             pol=pol, strict=strict, draft=draft, extra=extra, written=state["written"], link=False)
        res["summary"] = f"polyhedral_map: {res.get('id')}: " + ("blocked" if res["blocked"] else "draft" if draft else f"{len(res['files'])} file(s)")
        return res

    if strict and any(f.get("severity") == "BLOCK" for f in findings):
        return done()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = state["written"]
    if os.environ.get("GMAP_DRAFT_SVG") and draft:         # a job keeps the draft's SVG beside its record, for the draft's readings
        try:
            Path(os.environ["GMAP_DRAFT_SVG"]).write_text(svg, encoding="utf-8")
        except OSError:
            pass
    if draft:
        # one small picture of the whole sheet; the SVG, the PDF, the full-size PNG, the sidecar and the terms register are the full build's
        import map_preview as pv
        dp = pv.write_draft(svg, out, stem)
        written.append(dp)
        state["files"] = [str(dp)]
        extra.update(dpi=pv.DRAFT_DPI)
        extra["notes"] = extra["notes"] + ["draft: one picture at 96 dpi; build again without the draft for the SVG, PDF and full-size PNG "
                                           "(and the reference library checks, the terms register and the file checks)"]
        checks.skipped("terms", "the terms register is written by the full build, not by a draft")
        return done()
    sp = out / f"{stem}.svg"
    sp.write_text(svg, encoding="utf-8")
    written.append(sp)

    def add(found: list[dict]) -> None:                   # a file check may repeat what the drawing's own check already said
        seen = {(f.get("id"), f.get("message")) for f in findings}
        findings.extend(f for f in found if (f.get("id"), f.get("message")) not in seen)
    if "svg" in formats:
        add(_file_checks(sp, aplan, checks=checks, size_mm=(W, H)))
    if "pdf" in formats or "png" in formats:
        import map_brand
        import map_export as mx
        props = {f: map_brand.props_for(plan.brand, plan.manifest, f) for f in ("pdf", "png")}
        try:
            opts = mx.options_from(plan.spec.get("export"), export_options)
        except mx.ExportError as ex:
            raise mp.PlanError(str(ex), gc.EXIT_USAGE) from None
        ex = mx.export(svg, out, stem, [f for f in formats if f in ("pdf", "png")], props=props, title=title, alt=alt, dpi=dpi,
                       subject=str(plan.spec.get("message") or ""), options={**opts, "inkscape": False, "outline_text": False},
                       style=getattr(plan, "style", None))
        for fp in ex["files"]:
            written.append(Path(fp))
            add(_file_checks(fp, aplan, checks=checks, size_mm=ex["size_mm"], dpi=dpi))
    import output_lint
    add(output_lint.check_name(str(sp), plan.pack["tokens"].get("output_prefix") or None, plan.spec["id"], plan.tpl_name))
    side = provenance.write_sidecar(out / f"{stem}.provenance.json", aplan, recs, None)
    written.append(side)
    import terms_register as tr
    tdoc, tfs, tfiles = tr.for_deliverable(out, recs, deliverable="map", stem=stem, outputs={"svg": svg, "html": None}, title=title,
                                           audience=(plan.spec or {}).get("audience"))
    findings += tfs
    checks.ran("terms", len(tfs))
    written += [Path(x) for x in tfiles]
    extra.update(provenance=str(side), terms={"files": [str(f) for f in tfiles], "summary": tdoc["summary"]})
    if "svg" not in formats:
        try:
            sp.unlink()
        except OSError:               # a folder that keeps its files (5.21.2 guarded the map's same step); the SVG stays, unlisted
            pass
    files = [w for w in written if w.suffix.lower() in (".svg", ".pdf", ".png") and (w != sp or "svg" in formats)]
    if cfg["fold"]:
        g = fold_gif(net, pieces_land, t, out / f"{stem}_fold.gif", frames=int(cfg["fold"]["frames"]), seconds=float(cfg["fold"]["seconds"]),
                     size_px=int(cfg["fold"]["size_px"]))
        written.append(g)
        files.append(g)
        report["fold"] = {"file": str(g), **cfg["fold"]}
    state["files"] = [str(f) for f in files]
    return done()


def _reads_one_projection(f: dict) -> bool:
    """A finding of the frame-reading checks, which a net cannot answer (NET_SKIPPED): the plan's lon/lat frame is this road's stand-in."""
    msg = str(f.get("message") or "")
    if f.get("id") == "MAP-CART-009":                     # the data against the frame
        return True
    if f.get("id") in ("MAP-CART-020", "MAP-CART-021"):   # north arrow and scale bar hidden: MAP-POLY-004 says it for a net
        return True
    return f.get("id") == "MAP-CART-011" and "scale" in msg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "fold"):
        p = sub.add_parser(name)
        p.add_argument("spec")
        p.add_argument("--out", required=True)
        p.add_argument("--formats", default="")
        p.add_argument("--frames", type=int, default=FOLD_DEFAULT["frames"])
        p.add_argument("--strict", action="store_true", help="5.24.0: a blocked build leaves no files behind (its record still says why)")
    a = ap.parse_args(argv)
    import map_plan as mp
    try:
        if a.cmd == "fold":
            res = build(a.spec, a.out, ["svg"], fold_frames=a.frames, strict=a.strict)
        else:
            res = build(a.spec, a.out, [f for f in a.formats.split(",") if f] or None, strict=a.strict)
    except (mp.PlanError, ph.PolyError) as ex:
        print(f"polyhedral_map: {ex}", file=sys.stderr)
        return gc.EXIT_LINT
    print(json.dumps({k: v for k, v in res.items() if not str(k).startswith("_")}, indent=2, default=str))
    if res.get("_result_path"):                           # 5.24.0: the record every builder leaves (deliver.finish), named for the road
        print(f"result file: {res['_result_path']}", file=sys.stderr)
    return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
