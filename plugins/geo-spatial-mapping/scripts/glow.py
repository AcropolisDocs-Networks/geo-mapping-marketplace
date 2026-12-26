"""glow: the glow treatment (5.23.0, map-types spec T4, the firefly map). Vector and deterministic: gradients and opacity, never an SVG filter
(MAP-OUT-019 holds, and WeasyPrint, pdfium and Chromium draw it the same).

    points   each symbol sits on a disc of radial gradient (one <radialGradient> per class colour, in the symbol's own bounding box, reused by
             every symbol of that colour), brightest next to the symbol (`core`) and fading to nothing `points_mm` past its edge; over
             GRADIENT_MAX points, `passes` stacked see-through discs, one path per pass and colour (spike S2: the PDF stays small)
    lines    `passes` strokes under the line, each wider and fainter than the last, out to `lines_mm` past its edge; the line itself is the core
    areas    the same passes as inset strokes along the edge, clipped to the shape (one clip path per class), so an area glows inward

Settings: a pack's `treatments.glow` (the firefly pack) or `style.treatments.glow` on any dark map: {points_mm, lines_mm, passes, core}.
Rules: the glow is drawn in the symbol's own class colour, so it never carries a value alone (size or class colour still does); it is drawn
on a dark ground only and dropped with MAP-STYLE-006 (INFO) on a light one (the paper packs, a light theme). Crossing glows are stacked opacity,
and every point also casts a wide faint pool (5.23.0) whose light adds up where points crowd, so a crowd glows brightest; never `mix-blend-mode` (spike S1, docs/spikes-map-types.md: WeasyPrint does not honour it, so the PDF and the page would differ).

The web page carries the same glow (web_style): MapLibre draws circle-blur and line-blur layers under the layer, Leaflet stacked paths. The
event video draws a soft disc under each event (video_glow); the draw-on video draws the sheet as built, so the glow is drawn with its layer.
"""
from __future__ import annotations

import numpy as np

import limits
import svg_draw as sd

DEFAULTS = {"points_mm": 2.4, "lines_mm": 1.1, "passes": 3, "core": 0.55}
SKIP_ROLES = ("context", "contour", "labels", "hillshade", "raster")
STOPS = ((0.0, 1.0), (0.32, 0.62), (0.62, 0.24), (1.0, 0.0))     # (offset, share of core) of a point's gradient, centre to rim
GRADIENT_MAX = 1500           # 5.23.0 (spike S2): over this many points a layer's glow is stacked discs, not one gradient disc each
RING_STEP_MM = 0.1
# 5.23.0 (cold read of the golden firefly map: "every dot has the same faint halo, so nothing glows brighter where dots cluster"): under the
# halo each point also casts a wide, faint pool of light; pools are stacked opacity, so where points crowd the light adds up and the crowd
# glows brightest (spike S1: never mix-blend-mode). The pool's radius follows the points' own spacing on the sheet (their median nearest
# neighbour times CROWD_NN_K, held between CROWD_MIN_MM and CROWD_MAX_MM), so a lone point keeps a faint pool and a crowd overlaps.
CROWD_MIN_MM, CROWD_MAX_MM = 4.0, 10.0
CROWD_NN_K = 1.6               # the pool's radius: this many times the points' median nearest-neighbour spacing
CROWD_CORE = 0.4
CROWD_STOPS = ((0.0, 1.0), (0.5, 0.5), (1.0, 0.0))
CROWD_CELL_MM = 1.0
CROWD_LEVELS = (0.6, 1.2, 2.0, 3.5, 6.0, 10.0)      # stacked bands over many points: pools covering a place, at least this many
DARK_L = 0.5                                                      # a ground at or under this OKLab lightness is dark (as map_look reads it)


def _ground_dark(tokens: dict) -> bool:
    import colorlib as cl
    g = (tokens or {}).get("land") or (tokens or {}).get("background")
    return isinstance(g, str) and g.startswith("#") and cl.oklab(g)[0] <= DARK_L


def config(plan) -> tuple[dict | None, list[dict]]:
    """The glow settings of a build, or None; with the MAP-STYLE-006 finding when the glow is asked for on a light ground and dropped."""
    trt = getattr(plan, "treatments", None) or {}
    if "glow" not in trt:
        return None, []
    cfg = {**DEFAULTS, **(trt.get("glow") or {})}
    if not _ground_dark(getattr(plan, "tokens", None) or {}):
        st = getattr(plan, "style", None)
        under = f"the {st.id} pack's light ground" if st is not None and not st.is_default else "a light ground"
        return None, [{"id": "MAP-STYLE-006", "severity": "INFO", "message": f"glow: dropped on {under}; a glow reads only on a dark map (the firefly pack, "
                       "theme: dark or style.look: dark), so the symbols are drawn plain", "detail": {"treatment": "glow"}}]
    cfg["passes"] = max(1, min(6, int(cfg["passes"])))
    cfg["core"] = float(min(1.0, max(0.1, float(cfg["core"]))))
    return cfg, []


def prepare(plan) -> list[dict]:
    """Once per render, before the layers are drawn: plan._glow is the settings (or None); -> the findings."""
    cfg, fs = config(plan)
    plan._glow = cfg
    return fs


def active(plan, l) -> bool:
    cfg = getattr(plan, "_glow", None)
    return bool(cfg) and getattr(l, "role", None) not in SKIP_ROLES and getattr(l, "kind", None) in ("point", "line", "polygon") \
        and not getattr(l, "legend_only", False) and ((getattr(l, "spec", None) or {}).get("glow", True) is not False)


def gradient_id(color: str) -> str:
    return "gm-glow-" + str(color).lstrip("#").upper()


def gradient(color: str, core: float) -> str:
    """One radial gradient of a class colour: core strength at the centre, nothing at the rim (objectBoundingBox, so one serves every disc)."""
    stops = "".join(f'<stop offset="{sd.num(o)}" stop-color="{color}" stop-opacity="{sd.num(core * k)}"/>' for o, k in STOPS)
    return f'<radialGradient id="{gradient_id(color)}" cx="0.5" cy="0.5" r="0.5">{stops}</radialGradient>'


def pass_widths(w_mm: float, cfg: dict) -> list[tuple[float, float]]:
    """(stroke width, opacity) of each pass under a line of width w_mm, widest (faintest) first."""
    P = int(cfg["passes"])
    out = []
    for k in range(P, 0, -1):
        f = k / P
        out.append((w_mm + 2.0 * float(cfg["lines_mm"]) * f, float(cfg["core"]) * 0.5 * ((P - k + 1) / P) ** 1.5))
    return out


def _class_colors(plan, l, n_rows: int, src=None):
    """Each row's colour as the layer draws it (display.symbols.marks): a line's stroke, a fill, or the edge of an area that has none."""
    from display import symbols
    marks = symbols.marks(plan, l)
    if symbols.classed(l) and len(l.cls.assigned) == len(l.gdf):
        a = np.asarray(l.cls.assigned)
        return np.array([marks[ci].color for ci in (a if src is None else a[np.asarray(src)]).tolist()], dtype=object)
    return np.array([next(iter(marks.values())).color] * n_rows, dtype=object)


def _points(plan, l, frame, cfg) -> tuple[str, dict]:
    import map_render as mr
    if str((l.symbol or {}).get("shape", "circle")).lower() == "none":
        return "", {}
    gdf, src = mr.explode_points(l.gdf)
    mx, my, vis = mr.sheet_points(gdf, frame)
    sizes = getattr(l, "_drawn_sizes", None)
    if l.role == "proportional" and sizes is not None and len(sizes) == len(gdf):
        d = np.asarray(sizes, dtype="float64")
    else:
        from display import symbols
        mm = symbols.point_sizes(plan, l)
        of = np.asarray(l.cls.assigned) if symbols.classed(l) and len(l.cls.assigned) == len(l.gdf) else None
        d = np.full(len(gdf), max(mm.values())) if of is None else np.array([mm[int(ci)] for ci in (of if src is None else of[np.asarray(src)])])
    ok = vis & (d > 0)
    cols = _class_colors(plan, l, len(gdf), src if src is not None else None)
    if int(ok.sum()) > GRADIENT_MAX:
        svg_r, rec_r = _point_rings(mx, my, d, ok, cols, cfg)
        pool, prec = crowd_bands(mx, my, ok, cols)
        if svg_r and pool:
            j = svg_r.find(">") + 1
            svg_r = svg_r[:j] + pool + svg_r[j:]
            rec_r = {**rec_r, "crowd": prec}
        return svg_r, rec_r
    R = d / 2 + float(cfg["points_mm"])
    pool, prec = crowd_pools(mx, my, ok, cols)
    defs, groups, n = [], [pool] if pool else [], 0
    for col in sorted({str(c) for c in cols[ok]}):
        if not col.startswith("#"):
            continue
        sel = np.where(ok & (cols == col))[0]
        defs.append(gradient(col, cfg["core"]))
        paths = "".join(f'<path d="{sd.symbol_path("circle", float(mx[i]), float(my[i]), float(2 * R[i]))}"/>' for i in sel.tolist())
        groups.append(f'<g fill="url(#{gradient_id(col)})" stroke="none">{paths}</g>')
        n += len(sel)
    if not n:
        return "", {}
    return (f'<g class="gm-glow" data-glow="points"><defs>{"".join(defs)}</defs>{"".join(groups)}</g>',
            {"kind": "points", "drawn": n, "gradients": len(defs), **({"crowd": prec} if prec else {})})


def crowd_radius(mx, my, ok) -> float:
    """The pool radius in mm: CROWD_NN_K times the points' median nearest-neighbour spacing on the sheet, held between CROWD_MIN_MM and
    CROWD_MAX_MM."""
    sel = np.where(ok)[0]
    if len(sel) < 2:
        return CROWD_MIN_MM
    from scipy.spatial import cKDTree
    xy = np.column_stack([np.asarray(mx, float)[sel], np.asarray(my, float)[sel]])
    dd, _ = cKDTree(xy).query(xy, k=2)
    nn = dd[:, 1]
    nn = nn[nn > 1e-6]
    return float(min(CROWD_MAX_MM, max(CROWD_MIN_MM, CROWD_NN_K * float(np.median(nn)) if len(nn) else CROWD_MIN_MM)))


def crowd_gradient(color: str) -> str:
    stops = "".join(f'<stop offset="{sd.num(o)}" stop-color="{color}" stop-opacity="{sd.num(CROWD_CORE * k)}"/>' for o, k in CROWD_STOPS)
    return f'<radialGradient id="gm-crowd-{str(color).lstrip("#").upper()}" cx="0.5" cy="0.5" r="0.5">{stops}</radialGradient>'


def crowd_pools(mx, my, ok, cols) -> tuple[str, dict]:
    """A wide faint pool of light under every point, one element each so their opacity stacks: brightest where the points crowd."""
    rc = crowd_radius(mx, my, ok)
    defs, parts, n = [], [], 0
    for col in sorted({str(c) for c in cols[ok]}):
        if not col.startswith("#"):
            continue
        sel = np.where(ok & (cols == col))[0]
        defs.append(crowd_gradient(col))
        cid = f"gm-crowd-{col.lstrip('#').upper()}"
        parts.append(f'<g fill="url(#{cid})" stroke="none">'
                     + "".join(f'<path d="{sd.symbol_path("circle", float(mx[i]), float(my[i]), 2 * rc)}"/>' for i in sel.tolist()) + "</g>")
        n += len(sel)
    if not n:
        return "", {}
    return (f'<g class="gm-crowd" data-crowd-mm="{sd.num(rc)}"><defs>{"".join(defs)}</defs>{"".join(parts)}</g>',
            {"pools": n, "radius_mm": round(rc, 2), "peak": peak_overlap(mx, my, ok, rc)})


def peak_overlap(mx, my, ok, rc: float) -> int:
    """The most pools that overlap any one point's centre (1 for a lone point): how much brighter the brightest crowd is."""
    sel = np.where(ok)[0]
    if not len(sel):
        return 0
    from scipy.spatial import cKDTree
    xy = np.column_stack([np.asarray(mx, float)[sel], np.asarray(my, float)[sel]])
    return int(max(len(v) for v in cKDTree(xy).query_ball_point(xy, rc)))


def crowd_bands(mx, my, ok, cols) -> tuple[str, dict]:
    """Over GRADIENT_MAX points: the pools' summed light as stacked bands (CROWD_LEVELS of pools covering a place), one path per band and
    colour on a CROWD_CELL_MM grid, so the file stays small and the light still adds up where the points crowd."""
    from scipy.ndimage import gaussian_filter
    rc = crowd_radius(mx, my, ok)
    out, nb = [], 0
    for col in sorted({str(c) for c in cols[ok]}):
        if not col.startswith("#"):
            continue
        sel = np.where(ok & (cols == col))[0]
        x, y = np.asarray(mx, float)[sel], np.asarray(my, float)[sel]
        x0, y0 = x.min() - 2 * rc, y.min() - 2 * rc
        nx_, ny_ = int((x.max() - x0 + 2 * rc) / CROWD_CELL_MM) + 1, int((y.max() - y0 + 2 * rc) / CROWD_CELL_MM) + 1
        if nx_ * ny_ > 4_000_000:
            continue
        grid = np.zeros((ny_, nx_))
        np.add.at(grid, (((y - y0) / CROWD_CELL_MM).astype(int), ((x - x0) / CROWD_CELL_MM).astype(int)), 1.0)
        sig = rc / 2.0 / CROWD_CELL_MM
        cover = gaussian_filter(grid, sig) * (2 * np.pi * sig * sig) * 0.5     # about how many pools cover each cell
        op = 1.0 - (1.0 - CROWD_CORE) ** 0.5
        for lv in CROWD_LEVELS:
            m = cover >= lv
            if not m.any():
                break
            d = []
            for r in np.where(m.any(axis=1))[0]:
                row = np.r_[False, m[r], False].astype(np.int8)
                starts = np.where(np.diff(row) == 1)[0]
                ends = np.where(np.diff(row) == -1)[0]
                for a, b in zip(starts, ends, strict=True):
                    d.append(f"M{sd.num(x0 + a * CROWD_CELL_MM)} {sd.num(y0 + r * CROWD_CELL_MM)}h{sd.num((b - a) * CROWD_CELL_MM)}"
                             f"v{sd.num(CROWD_CELL_MM)}h{sd.num(-(b - a) * CROWD_CELL_MM)}Z")
            out.append(f'<path d="{"".join(d)}" fill="{col}" fill-opacity="{sd.num(op)}"/>')
            nb += 1
    if not out:
        return "", {}
    return f'<g class="gm-crowd" data-mode="bands">{"".join(out)}</g>', {"bands": nb, "radius_mm": round(rc, 2)}


def _point_rings(mx, my, d, ok, cols, cfg) -> tuple[str, dict]:
    """Over GRADIENT_MAX points (spike S2: 5,000 gradient discs made a PDF five times the size and doubled the build), the glow is `passes`
    stacked see-through discs instead, one path per pass and colour (sizes stepped at 0.1 mm), so the file holds a handful of paths."""
    out, n = [], 0
    steps = np.round(d / RING_STEP_MM) * RING_STEP_MM
    for col in sorted({str(c) for c in cols[ok]}):
        if not col.startswith("#"):
            continue
        sel_c = ok & (cols == col)
        for pw, op in pass_widths(0.0, cfg):
            reach = pw / 2.0 * float(cfg["points_mm"]) / max(float(cfg["lines_mm"]), 1e-6)     # the pass's share of points_mm
            parts = []
            for qs in sorted({float(v) for v in steps[sel_c]}):
                sel = np.where(sel_c & (steps == qs))[0]
                parts += sd.symbol_paths("circle", mx[sel], my[sel], qs + 2.0 * reach)
            out.append(f'<path d="{"".join(parts)}" fill="{col}" fill-opacity="{sd.num(op)}"/>')
        n += int(sel_c.sum())
    if not out:
        return "", {}
    return (f'<g class="gm-glow" data-glow="points" data-mode="rings">{"".join(out)}</g>',
            {"kind": "points", "drawn": n, "mode": "rings", "passes": int(cfg["passes"])})


def _lines(plan, l, frame, cfg) -> tuple[str, dict]:
    import map_render as mr
    geoms, keep = mr.to_sheet(l.gdf, frame, False)
    ds = sd.line_paths(geoms)
    cols = _class_colors(plan, l, len(l.gdf))
    from display import symbols
    marks = symbols.marks(plan, l)
    out, n = [], 0
    classed = symbols.classed(l) and len(l.cls.assigned) == len(l.gdf)
    assigned = np.asarray(l.cls.assigned) if classed else np.zeros(len(l.gdf), dtype=int)
    for ci in sorted({int(a) for a in assigned[keep].tolist()}) if keep.any() else []:
        sel = [i for i in np.where(keep & (assigned == ci))[0].tolist() if ds[i]]
        if not sel:
            continue
        col = str(cols[sel[0]])
        if not col.startswith("#"):
            continue
        w = marks[ci if ci in marks else None].stroke_mm
        d = "".join(ds[i] for i in sel)
        for pw, op in pass_widths(w, cfg):
            out.append(f'<g fill="none" stroke="{col}" stroke-width="{sd.num(pw)}" stroke-opacity="{sd.num(op)}" stroke-linecap="round" '
                       f'stroke-linejoin="round"><path d="{d}"/></g>')
        n += len(sel)
    if not out:
        return "", {}
    return f'<g class="gm-glow" data-glow="lines">{"".join(out)}</g>', {"kind": "lines", "drawn": n, "passes": int(cfg["passes"])}


def _areas(plan, l, frame, cfg) -> tuple[str, dict]:
    import map_render as mr
    geoms, keep = mr.to_sheet(l.gdf, frame, True)
    ds = sd.polygon_paths(geoms)
    cols = _class_colors(plan, l, len(l.gdf))
    out, n = [], 0
    lid = "".join(ch if ch.isalnum() else "-" for ch in str(l.id))
    for k, col in enumerate(sorted({str(c) for c in cols[keep]})):
        if not col.startswith("#"):
            continue
        sel = [i for i in np.where(keep & (cols == col))[0].tolist() if ds[i]]
        if not sel:
            continue
        d = "".join(ds[i] for i in sel)
        cid = f"gm-glow-clip-{lid}-{k}"
        out.append(f'<defs><clipPath id="{cid}"><path d="{d}" clip-rule="evenodd"/></clipPath></defs><g clip-path="url(#{cid})" fill="none" '
                   f'stroke="{col}" stroke-linejoin="round">')
        for pw, op in pass_widths(0.0, cfg):            # an inset stroke: half of it falls inside the clip
            out.append(f'<path d="{d}" stroke-width="{sd.num(pw)}" stroke-opacity="{sd.num(op)}"/>')
        out.append("</g>")
        n += len(sel)
    if not out:
        return "", {}
    return f'<g class="gm-glow" data-glow="areas">{"".join(out)}</g>', {"kind": "areas", "drawn": n, "passes": int(cfg["passes"])}


def wrap(plan, l, frame, group_svg: str, rep: dict | None = None) -> str:
    """The layer's group with its glow: under the symbols for points and lines (right after the group's opening tag), over the fill for areas
    (before its closing tag, so the inset strokes are seen). The group is returned unchanged when the glow is off for it."""
    if not group_svg or not active(plan, l):
        return group_svg
    cfg = plan._glow
    try:
        svg, rec = (_points if l.kind == "point" else _lines if l.kind == "line" else _areas)(plan, l, frame, cfg)
    except Exception as ex:  # noqa: BLE001 - a glow never stops a map; the plain symbols stand and the report says why
        if rep is not None:
            rep.setdefault("notes", []).append(f"layer '{l.id}': glow not drawn ({str(ex).splitlines()[0][:120]})")
        return group_svg
    if not svg:
        return group_svg
    if rep is not None:
        rep.setdefault("glow", {})[l.id] = rec
    if l.kind == "polygon":
        i = group_svg.rfind("</g>")
        return group_svg[:i] + svg + group_svg[i:] if i >= 0 else group_svg + svg
    j = group_svg.find(">") + 1
    return group_svg[:j] + svg + group_svg[j:]


def note(cfg: dict) -> str:
    return (f"glow: points {cfg['points_mm']:g} mm, lines and area edges {cfg['lines_mm']:g} mm in {cfg['passes']} passes, core {cfg['core']:g}; "
            "gradients and opacity, no filter; drawn in each class's own colour, so size and colour still carry the values")


# ---------------------------------------------------------------------------------------------------------------- web and video
PX_PER_MM = limits.get("page_px_per_mm")


def web_style(plan, l) -> dict | None:
    """What a web page needs to draw the layer's glow (display.symbols.page_style puts it under style.glow), or None when it has none."""
    if getattr(plan, "_glow", "unset") == "unset":
        prepare(plan)
    if not active(plan, l):
        return None
    cfg = plan._glow
    return {"px": round(float(cfg["points_mm"]) * PX_PER_MM, 2), "line_px": round(float(cfg["lines_mm"]) * PX_PER_MM, 2), "passes": int(cfg["passes"]),
            "core": round(float(cfg["core"]), 3), "pass_opacity": [round(op, 3) for _w, op in pass_widths(0.0, cfg)]}


def maplibre_layers(d: dict, src: str, sl: dict, vis: dict, meta: dict, radius, width) -> list[dict]:
    """MapLibre layers drawn under a page layer for its glow: a blurred circle under each point (circle-blur 1 fades it to its rim), blurred
    lines under each line (line-blur), and blurred edges on areas. Colours are the layer's own (`_c`, else its single colour)."""
    s = d["style"]
    g = s.get("glow") or {}
    if not g:
        return []
    lid = d["id"]
    out = []
    if d["kind"] == "point":
        out.append({"id": f"{lid}--glow", "type": "circle", "source": src, **sl, "layout": dict(vis), "metadata": meta,
                    "paint": {"circle-radius": ["+", radius, g["px"]], "circle-color": ["coalesce", ["get", "_c"], s["fill"]],
                              "circle-blur": 1, "circle-opacity": g["core"], "circle-stroke-width": 0}})
        return out
    base_w = width if d["kind"] == "line" else 0
    col = ["coalesce", ["get", "_c"], s["stroke"] if d["kind"] == "line" else s["fill"]]
    P = int(g["passes"])
    for k in range(P, 0, -1):
        f = k / P
        w = ["+", base_w, round(2 * g["line_px"] * f, 2)] if not isinstance(base_w, (int, float)) else round(float(base_w) + 2 * g["line_px"] * f, 2)
        out.append({"id": f"{lid}--glow{k}", "type": "line", "source": src, **sl, "layout": {**vis, "line-join": "round", "line-cap": "round"},
                    "metadata": meta, "paint": {"line-color": col, "line-width": w, "line-blur": round(g["line_px"] * f, 2),
                                                "line-opacity": g["pass_opacity"][P - k]}})
    return out


def video_glow(plan, r_px: float, ppm: float) -> dict | None:
    """The event video's glow for its event layer: rings drawn under each event dot, out to points_mm past its edge, fading out."""
    cfg, _fs = config(plan)
    if not cfg:
        return None
    return {"r_px": float(cfg["points_mm"]) * ppm, "core": float(cfg["core"]), "rings": 6}


def draw_video_glow(d, x: float, y: float, r: float, col: tuple, g: dict, fade: float = 1.0, ss: int = 1) -> None:
    """Soft rings under one event dot (PIL ImageDraw on the supersampled overlay), outermost and faintest first."""
    n = int(g["rings"])
    for j in range(n, 0, -1):
        f = j / n
        rr = r + g["r_px"] * ss * f
        alpha = int(255 * g["core"] * (1 - f) ** 1.6 * 0.9 * fade) + 6
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=(*col, min(255, alpha)))
