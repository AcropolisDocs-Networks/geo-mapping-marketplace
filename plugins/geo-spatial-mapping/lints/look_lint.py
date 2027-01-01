#!/usr/bin/env python3
"""look_lint: the visual hierarchy checks of the visual styling spec, section 8 (0.22.0, stage 4).

Run on every map whose look is not `classic` (classic draws what 0.16 drew and is held to the 0.16 rules). All from the plan; the visual
weight check reads the plan's geometry on the sheet, which is what the renderer draws. None of them blocks: each finding says what to change.

    MAP-CART-029  weight budget: no context line wider than 0.6 x the thinnest data line
    MAP-CART-030  contrast budget: context lines no stronger than 1.8:1 against the land while data is drawn
    MAP-CART-031  point symbols at least 1.4 mm across (not a dot-density layer's dots, 1.17.0)
    MAP-CART-032  point symbols overlapping on more than 15 percent of them after the size step-down
    MAP-CART-033  a sequential palette spans at least 50 L* from its lightest class to its darkest
    MAP-CART-034  categorical colours of small symbols (points under 3 mm, lines) at least delta E 25 apart under colour-vision simulation
    MAP-CART-035  the data carries more of the frame's visual weight than the context
"""
from __future__ import annotations

import math
import re

import limits

WEIGHT_RATIO = 0.6
CONTEXT_CONTRAST_RELIEF = 2.6        # 1.19.0: the budget when a relief is drawn under the map
CONTEXT_CONTRAST_MAX = 1.8
POINT_MIN_MM = limits.get("point_seen_min_mm")
OVERLAP_MAX = 0.15
SEQ_SPAN_MIN = 50.0
SMALL_SYMBOL_MM = 3.0
# 5.24.0 (spec one-contract W5; audit L-13): the two colour distances are data/limits.yaml's. The MAP-CART-034 message said "areas need 15"
# while the build held areas to 10 (MAP-A11Y-001): it now says the number the build enforces.
SMALL_DELTA_E = limits.get("small_symbol_delta_e_min")
AREA_DELTA_E = limits.get("categorical_delta_e_min")


def finding(fid: str, sev: str, message: str, detail=None, layer: str | None = None) -> dict:
    out = {"id": fid, "severity": sev, "message": message, "detail": detail}
    if layer:
        out["layer"] = layer
    return out


def _data(plan):
    return [l for l in plan.layers if l.role not in ("context", "contour") and l.kind != "raster" and l.spec.get("draw", True) is not False]


def _context(plan):
    return [l for l in plan.layers if l.role == "context"]


def _line_widths(l) -> list[float]:
    w = [float(x) for x in (l.symbol or {}).get("_widths") or []]
    return w or [float(l.stroke_w_mm or 0)]


HIDDEN_SHARE = 0.95


def hidden_under_fill(plan, ctx_layer) -> bool:
    """Whether a context line layer lies under the fills and wider lines drawn after it, so the reader never sees its weight."""
    from display import order
    line = order.drawn(plan)
    try:
        by = order.buried(plan, ctx_layer, line[line.index(ctx_layer) + 1:])
    except Exception:                                     # noqa: BLE001 - a check that cannot decide keeps the line in the budget
        return False
    return max(by.values(), default=0.0) >= HIDDEN_SHARE


CONTEXT_KEYS = {"roads": "road|street|motorway", "water": "river|stream|canal|water"}      # the setting that draws a context line, by its kind
CONTEXT_WORDS = {"roads": "roads", "water": "rivers"}


def check_029(plan) -> list[dict]:
    lines = [l for l in _data(plan) if l.kind == "line"]
    ctx = [l for l in _context(plan) if l.kind == "line"]
    if not lines or not ctx:
        return []
    thin = min(min(_line_widths(l)) for l in lines)
    ctx = [l for l in ctx if not hidden_under_fill(plan, l)]           # 1.2.0: a line no one can see has no weight
    heavy = [l for l in ctx if float(l.stroke_w_mm or 0) > WEIGHT_RATIO * thin + 1e-9]
    if not heavy:
        return []
    over = [(l.id, float(l.stroke_w_mm)) for l in heavy]
    drawn_by = sorted({k for l in heavy for k, w in CONTEXT_KEYS.items() if re.search(w, str(getattr(l, "context_kind", None) or l.id))})
    off = f", or leave the {' and '.join(CONTEXT_WORDS[k] for k in drawn_by)} out on the person's word (" + ", ".join(f'gmap.py set context.{k}=false --asked "WORDS"' for k in drawn_by) + ")" if drawn_by else ""
    names = ", ".join(f"{i} ({w:g} mm)" for i, w in over[:3])
    return [finding("MAP-CART-029", "WARN", f"context lines as heavy as the data: {names} against the thinnest data line at {thin:g} mm (the budget is "
                    f"{WEIGHT_RATIO:g} x, {WEIGHT_RATIO * thin:.2f} mm); thicken the data lines{off}",
                    {"thinnest_data_mm": thin, "context": dict(over)})]


def check_030(plan) -> list[dict]:
    import colorlib as cl
    if not _data(plan):
        return []
    land = plan.tokens["land"]
    out = []
    # 1.19.0: over a relief the land is mostly shaded, so a context line needs more contrast with the plain land colour
    # to show at all (neutral 2 at 0.8 vanished over the Phoenix relief; neutral 3 was flagged)
    relief = any(b.get("kind") == "hillshade" for b in (getattr(plan, "basemap", None) or []))
    budget = CONTEXT_CONTRAST_RELIEF if relief else CONTEXT_CONTRAST_MAX
    for l in _context(plan):
        if l.kind != "line" or not str(l.stroke or "").startswith("#"):
            continue
        c = cl.contrast(l.stroke, land)
        eff = 1 + (c - 1) * float(getattr(l, "stroke_opacity", 1.0) or 1.0)       # a see-through line reads about this strong
        if eff > budget + 1e-9:
            out.append(finding("MAP-CART-030", "WARN", f"context layer '{l.id}' stands at {eff:.1f}:1 against the land (the budget is {budget:g}:1 "
                               + ("over a relief " if relief else "") + "while data is drawn): it competes with the data; use context: {opacity: 0.6} or a lighter neutral",
                               {"contrast": round(eff, 2), "budget": budget}, l.id))
    return out


def _point_d(l) -> float:
    sym = l.symbol or {}
    return float(sym["_size_mm"]) if sym.get("_size_mm") else float(sym.get("size", 3)) * 0.3528


CROWD_CM2 = limits.get("points_crowd_per_cm2_max")   # points a square centimetre past which they overplot (cartographic_lint.check_011)


def check_031(plan) -> list[dict]:
    out = []
    for l in _data(plan):
        dots = any(isinstance(o, dict) and o.get("op") == "dot_density" for o in ((getattr(l, "spec", None) or {}).get("ops") or []))
        labels_only = str((l.symbol or {}).get("shape", "")).lower() == "none"        # 1.21.0: no symbol is drawn, only labels
        sp = getattr(l, "spec", None) or {}
        if sp.get("texture") is True or str(sp.get("emphasis") or "") in ("supporting", "background"):
            continue                                                                    # 3.4.0: texture on purpose
        m_ = plan.tpl.get("map") or {}
        if l.gdf is not None and len(l.gdf) > CROWD_CM2 * float(m_.get("w") or 0) * float(m_.get("h") or 0) / 100.0:
            continue                                       # 5.29.0 (first pass 5-22): MAP-CART-011 asks for a smaller symbol where so many points stand
        if l.kind == "point" and l.role != "proportional" and not dots and not labels_only and _point_d(l) < POINT_MIN_MM - 1e-9:     # 1.17.0: dots are small on purpose
            out.append(finding("MAP-CART-031", "WARN", f"layer '{l.id}': point symbols {_point_d(l):.2f} mm across, under the {POINT_MIN_MM:g} mm a reader "
                               "can find and tell apart; drop symbol.size (the look sizes points by count) or raise it (symbol.size is a diameter in points: 4 is about 1.4 mm)", {"diameter_mm": round(_point_d(l), 3)}, l.id))
    return out


def check_032(plan) -> list[dict]:
    out = []
    for l in _data(plan):
        share = (l.symbol or {}).get("_overlap")
        if l.kind == "point" and share is not None and share > OVERLAP_MAX:
            out.append(finding("MAP-CART-032", "INFO", f"layer '{l.id}': {share:.0%} of the points still touch a neighbour at {_point_d(l):g} mm after the size "
                               "step-down; a hexbin (role: hexbin), thin: true or a larger sheet would show the pattern better on a print map; a page gathers "
                               "them with webmap.controls.cluster: true", {"overlap": round(share, 3)}, l.id))
    return out


def ramp_asked(l) -> bool:
    """Whether the layer's ramp is the MapSpec's own (a palette by name, a list or an anchor), not the one the look makes."""
    pal = ((getattr(l, "spec", None) or {}).get("classification") or {}).get("palette")
    return pal not in (None, "", "auto") and not (isinstance(pal, dict) and not {"name", "colors", "ramp"} & set(pal))


def check_033(plan) -> list[dict]:
    import colorlib as cl
    out = []
    for l in _data(plan):
        cols = [c for c in (l.colors or []) if isinstance(c, str) and c.startswith("#")]
        if getattr(l, "palette_kind", None) != "sequential" or len(cols) < 3:
            continue
        ls = [cl.lab(c)[0] for c in cols]
        span = max(ls) - min(ls)
        # 5.29.0 (first pass 23-37, 28-34, 38-24, 50-37): the ramp the look made was faulted, with the advice to leave it to the look; the span
        # is judged by its steps (three classes 22 L* apart are apart), on a ramp the MapSpec names
        if not ramp_asked(l):
            continue
        if span < SEQ_SPAN_MIN * min(1.0, (len(cols) - 1) / 4):
            out.append(finding("MAP-CART-033", "WARN", f"layer '{l.id}': the classes span {span:.0f} L* from lightest to darkest (at least {SEQ_SPAN_MIN:g} keeps "
                               "neighbouring classes apart); leave the palette to the look, which generates a full ramp from the brand colour, or pick a ramp "
                               "with a lighter low end", {"span": round(span, 1)}, l.id))
    return out


def check_034(plan) -> list[dict]:
    import colorlib as cl
    out = []
    for l in _data(plan):
        if getattr(l, "palette_kind", None) != "categorical" or not l.colors or len(l.colors) < 2:
            continue
        small = l.kind == "line" or (l.kind == "point" and l.role != "proportional" and _point_d(l) < SMALL_SYMBOL_MM)
        if not small:
            continue
        d, pair = cl.min_pair_delta_e([c for c in l.colors if isinstance(c, str) and c.startswith("#")])
        if pair and d < SMALL_DELTA_E:
            out.append(finding("MAP-CART-034", "WARN", f"layer '{l.id}': {pair[0]} and {pair[1]} are delta E {d:.0f} apart under colour-vision simulation; on "
                               f"symbols this small they need {SMALL_DELTA_E:g} (areas need {AREA_DELTA_E:g}); give the classes distinct shapes (class_shapes) or fewer classes",
                               {"delta_e": round(d, 1), "pair": list(pair)}, l.id))
    return out


def _mm_per_unit(plan) -> float:
    x0, y0, x1, y1 = plan.extent
    m = plan.tpl.get("map") or {}
    try:
        return min(float(m.get("w") or 0) / max(x1 - x0, 1e-9), float(m.get("h") or 0) / max(y1 - y0, 1e-9))
    except (TypeError, ValueError):
        return 0.0


def weight(l, plan, k: float) -> float:
    """A layer's ink inside the frame: area (mm²) times how far its colour stands from the land (L* difference / 100) times its opacity."""
    import colorlib as cl
    import numpy as np
    land_l = cl.lab(plan.tokens["land"])[0]
    g = l.gdf.geometry
    try:
        g = g.clip_by_rect(*plan.extent)
    except Exception:  # noqa: BLE001 - an unusual geometry: the whole layer
        pass
    g = g[~(g.is_empty | g.isna())]
    if not len(g):
        return 0.0
    cols = l.colors if (l.cls is not None and l.colors and len(l.cls.assigned) == len(l.gdf)) else None
    base = l.fill if l.kind != "line" else l.stroke
    dark = abs(land_l - cl.lab(base)[0]) / 100.0 if isinstance(base, str) and base.startswith("#") else 0.5
    if cols:
        ds = [abs(land_l - cl.lab(c)[0]) / 100.0 for c in cols if isinstance(c, str) and c.startswith("#")]
        dark = float(np.mean(ds)) if ds else dark
    op = float(getattr(l, "group_opacity", 1.0) or 1.0)
    sym = l.symbol or {}
    if l.kind == "polygon":
        # 5.24.3 (run day 12, i034.9 / i036.39): an outline-only polygon (fill: none) weighs its drawn line, not its area: the 45 km ring
        # was counted as 99% of the ink and MAP-STORY-002 then told it to "draw as an outline", which it already was
        if _no_fill(l):
            sd = abs(land_l - cl.lab(l.stroke)[0]) / 100.0 if isinstance(l.stroke, str) and l.stroke.startswith("#") else 0.5
            return float(g.boundary.length.sum()) * k * float(l.stroke_w_mm or 0.15) * sd * op * float(getattr(l, "stroke_opacity", 1.0) or 1.0)
        op *= float(l.fill_opacity or 1.0)
        return float(g.area.sum()) * k * k * dark * op
    if l.kind == "line":
        op *= float(getattr(l, "stroke_opacity", 1.0) or 1.0)
        return float(g.length.sum()) * k * float(np.mean(_line_widths(l))) * dark * op
    if str(sym.get("shape", "")).lower() == "none":
        # 5.24.3 (run day 12, i034.9 / i036.39): a label-only point layer draws no marks; its ink is its names (about 2.5 mm x 2 mm a
        # character at a 7 pt label, in the label colour), so the place names a names map is about are weighed as what the reader sees
        txt = _label_chars(l, plan)
        lab = cl.lab(plan.tokens["label"])[0] if isinstance(plan.tokens.get("label"), str) else 20.0
        return txt * 2.5 * 2.0 * abs(land_l - lab) / 100.0 * 0.45 * op
    d = _point_d(l)
    return len(g) * math.pi * (d / 2) ** 2 * dark * op


def _no_fill(l) -> bool:
    f = getattr(l, "fill", None)
    sym = getattr(l, "symbol", None) or {}
    # 5.25.11 (run 18, item 52 issue 22): a classed layer has no single fill (None) and its class colours: str(None) read as "none", so a
    # choropleth was weighed as its outlines and its region lines were said to carry 92 percent of the ink
    return (f is None and not getattr(l, "colors", None)) or (isinstance(f, str) and f.lower() == "none") or str(sym.get("fill", "")).lower() == "none" or float(getattr(l, "fill_opacity", None) if getattr(l, "fill_opacity", None) is not None else 1.0) == 0.0


def _label_chars(l, plan) -> int:
    """Characters of the names drawn on a layer (its labels: entry's field, else name), at most 40 a feature."""
    fld = None
    for lb in (getattr(plan, "spec", None) or {}).get("labels") or []:
        if isinstance(lb, dict) and str(lb.get("layer")) == str(l.id):
            fld = lb.get("field")
            break
    gdf = l.gdf
    fld = fld if fld in getattr(gdf, "columns", []) else next((c for c in ("name", "label", "NAME") if c in getattr(gdf, "columns", [])), None)
    if fld is None:
        return len(gdf) * 8
    return int(sum(min(40, len(str(v))) for v in gdf[fld].fillna("")))


def check_035(plan) -> list[dict]:
    if any(l.kind == "raster" for l in plan.layers):
        return []                                         # a surface's ink is a picture's; not weighed here
    data, ctx = _data(plan), _context(plan)
    if not data or not ctx:
        return []
    k = _mm_per_unit(plan)
    if k <= 0:
        return []
    try:
        wd = sum(weight(l, plan, k) for l in data)
        wc = sum(weight(l, plan, k) for l in ctx)
    except Exception:  # noqa: BLE001 - a layer the weighing cannot read: no finding rather than a wrong one
        return []
    if wc > wd:
        return [finding("MAP-CART-035", "INFO", f"the context carries more of the map's visual weight than the data ({wc:,.0f} against {wd:,.0f}, ink in mm² "
                        "weighted by contrast with the land): the eye goes to the roads and water first; strengthen the data, quieten the context (context: {opacity: 0.6}), or draw "
                        "less of it on the person's word (gmap.py set context.preset=water --asked \"WORDS\")", {"context": round(wc, 1), "data": round(wd, 1)})]
    return []


def lint(plan, report: dict | None = None, svg: str | None = None) -> list[dict]:
    if getattr(plan, "look", "classic") == "classic":
        return []
    out: list[dict] = []
    for fn in (check_029, check_030, check_031, check_032, check_033, check_034, check_035):
        out += fn(plan)
    return out
