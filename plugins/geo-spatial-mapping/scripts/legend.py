#!/usr/bin/env python3
"""legend-builder: a legend model from layer symbology, sized with real Inter metrics (spec 7.3, 10, 12.3b MAP-CART-005/006).

A layer that carries meaning gets a block; basemap layers never do. A block is one of:
  classes     choropleth, hexbin or grid bins, with a No data swatch when values are null (a hexbin block carries swatch: hexagon and a grid
              block swatch: square, so the key is drawn in the cell's own shape; a choropleth's rectangle is the default)
  categories  one swatch per category
  points      symbol shapes (and proportional-symbol size keys; `nested: true` draws the size key as nested circles with leaders, M15)
  lines       line samples (a classed lines layer's classes, and graduated widths: one sample per class at its width, M15)
  polygons    a single fill/outline swatch
  bivariate   a bivariate key: the n x n grid as a square, the two fields' titles and class edges on arrowed axes (M15, bivariate.py)
  ramp        a continuous colour bar (a raster on the brand's sequential or diverging ramp, gap P1-11): `stops` are the ramp's token colours
              (drawn as one gradient), `items` the labelled values along it (each with the colour at its place, so a renderer that cannot draw a
              gradient shows steps) (M12)
  image       a picture the map cannot redraw in its own symbols: a WMS GetLegendGraphic image, scaled to fit (M12)
  swatches    picture swatches with Inter labels: a MapServer's legend, one small image per class (M12)
The model is data; `layout.py` draws it. `fit_legend` sizes it against the room the template gives and says what it cannot fit.
"""
from __future__ import annotations

import contextvars
import functools
import re
import math

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import textmeasure as tm  # noqa: E402


def _dash(d):
    """1.14.0: the key's line dash in numbers, as the map draws it."""
    if not d:
        return None
    import map_plan as mp
    return mp.dash_array(d)

SWATCH_W_MM = 6.0
SWATCH_H_MM = 3.6
ROW_GAP_MM = 1.4
BLOCK_GAP_MM = 3.0
PAD_MM = 3.0
COL_GAP_MM = 5.0
TITLE_PT, LABEL_PT = 8.5, 7.5
NO_DATA_LABEL = "No data"
# 5.24.0 (spec one-contract W6; audit PAR-20): the strength of a proportional symbol's fill (overlapping circles stay readable), written
# once: the print map (map_render), the nested key (legend_draw) and the web page (webmap) read it. It stood as a literal in five places
# and the page drew 0.85. Still literal in pptx_adapter.py and style_dict.py, which are not this module's to change.
PROPORTIONAL_OPACITY = 0.78
import limits as _limits  # noqa: E402 - 5.24.0 (spec one-contract W5; audit L-13): data/limits.yaml
MIN_LABEL_PT = {m: _limits.get("text_min_pt", m) for m in ("print", "slide")}
SHAPES = ("circle", "square", "triangle", "diamond", "cross")


class LegendError(ValueError):
    pass


SAID: contextvars.ContextVar[str] = contextvars.ContextVar("said", default="")       # the words of the map being planned: its message, title and subtitle


def blank_cell(op: dict, agg: str) -> str:
    """What a grid's blank cell means; the grid's own number and edge are for the record, not for a reader."""
    least = int(op.get("min_count") or 1)
    return f"Blank: fewer than {least} counted" if least > 1 else "Blank: none counted" if agg == "count" else "Blank: no data"


def _layer_title(layer: dict) -> str:
    lg = layer.get("legend") or {}
    # 5.18.0: a layer's name (the web page's Layers tab) titles its key when no legend title is given, before its id
    return str(lg.get("title") or (layer.get("role") == "proportional" and lg.get("label")) or layer.get("title") or layer.get("name") or short_ref_title(layer) or _id_words(layer["id"]))


def short_ref_title(layer: dict) -> str | None:
    """5.25.12 (run 19, issue 56-11): a library boundary keyed by a short name: 'US counties, generalized (Census cartographic boundary)'
    is 'US counties'; the publisher and the product stay in the credits."""
    t = _ref_title(layer)
    if not t:
        return None
    t = re.sub(r"\s*\([^)]*\)", "", str(t)).strip()
    t = re.sub(r",\s*(generalized|generalised|simplified|cartographic|[0-9:,]+)\b.*$", "", t, flags=re.I).strip(" ,")
    # 5.25.13 (run 20, issue 60-9): 'World playas and salt flats, 50m' kept its scale ('50m' is no word boundary) and its 'World'
    t = re.sub(r",\s*1?[0-9]+\s*m\b.*$", "", t, flags=re.I).strip(" ,")
    t = re.sub(r"\s+by\s+(state|county|country|source|geography|collection)\b.*$", "", t, flags=re.I).strip(" ,")             # 5.29.0: how its files are cut is no part of its name
    t = re.sub(r"^(world|global)\s+(?=[a-z])", "", t, flags=re.I)
    t = t[:1].upper() + t[1:] if t else t
    return t or None


def _ref_title(layer: dict) -> str | None:
    """5.25.1 (run 14 item 40): a library layer keyed by its need id read "Rail transit railroads"; its key title is the entry's own title
    ("US railroads (Census TIGER/Line)"), when the layer is the entry's and its id is the need's."""
    src = layer.get("source") or {}
    rid = src.get("id") if isinstance(src, dict) and src.get("type") == "ref" else None
    return _entry_title(str(rid)) if rid else None


@functools.lru_cache(maxsize=256)
def _entry_title(rid: str) -> str | None:
    import yaml
    base = Path(__file__).resolve().parent.parent / "library" / "entries"
    for f in base.glob(f"*/{rid}.yaml"):
        try:
            t = (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("title")
        except Exception:  # noqa: BLE001
            return None
        return str(t).strip() or None if t else None
    return None


def _id_words(lid: str) -> str:
    """A layer id in words for a key title. 5.21.5 (run day 4 TODO, item 10): a theme's id "places_names" was keyed "Places names"; a
    trailing "names" (the theme's word for what is named, not what is drawn) is dropped, so "Places"."""
    w = str(lid).replace("_", " ").replace("-", " ").strip()
    parts = w.split()
    if len(parts) > 1 and parts[-1].lower() == "names":
        parts = parts[:-1]
    out = " ".join(parts).capitalize()
    # 5.29.0 (first pass 38-17): the map's own words say how a short name is written ("RER", not "Rer")
    for w_ in set(re.findall(r"\b[A-Z][A-Z0-9]{1,5}\b", SAID.get())):
        out = re.sub(rf"(?i)\b{re.escape(w_)}\b", w_, out)
    return out


SWATCHES = ("rect", "hexagon", "square")


def class_block(layer: dict, cls, colors: list[str], tokens: dict, *, stroke: str | None = None, swatch: str | None = None) -> dict:
    """A classed-bins block. colors has one entry per class; nulls add a No data swatch. `swatch` names the key's shape: hexagon for a hexbin
    layer, square for a grid layer; unset (a rectangle) for a choropleth."""
    if len(colors) != cls.k:
        raise LegendError(f"{cls.k} classes but {len(colors)} colors")
    if swatch is not None and swatch not in SWATCHES:
        raise LegendError(f"unknown swatch shape '{swatch}' (one of {', '.join(SWATCHES)})")
    items = [{"label": lab, "fill": col, "stroke": stroke or tokens["legend_frame"], "count": cls.counts[i]}
             for i, (lab, col) in enumerate(zip(cls.labels, colors, strict=True))]
    if cls.nodata:
        items.append({"label": NO_DATA_LABEL, "fill": tokens["no_data"], "stroke": stroke or tokens["legend_frame"], "count": cls.nodata, "nodata": True})
    out = {"layer": layer["id"], "title": _layer_title(layer), "kind": "classes" if cls.kind == "numeric" else "categories",
           "items": items, "note": (layer.get("legend") or {}).get("note")}
    if swatch and swatch != "rect":
        out["swatch"] = swatch
    return out


def _note(layer: dict) -> str | None:
    """legend.note under any layer's key (1.13.0)."""
    n = (layer.get("legend") or {}).get("note")
    return str(n) if n not in (None, "") else None


def _single_title(layer: dict) -> str | None:
    """0.19.0: a one-entry block keeps its heading when the layer gives both a legend title and an item label that differ
    (0.18 printed the label alone and dropped the title)."""
    lgd = layer.get("legend") or {}
    ti, la = lgd.get("title"), lgd.get("label")
    return str(ti) if ti and la and str(ti).strip() != str(la).strip() else None


def points_block(layer: dict, tokens: dict) -> dict:
    sym = layer.get("symbol") or {}
    shape = sym.get("shape", "circle")
    if shape not in SHAPES and shape != "arrow":            # 5.23.0 (map-types spec T5): arrow, a vector field's symbol
        raise LegendError(f"unknown symbol shape '{shape}'")
    item = {"label": (layer.get("legend") or {}).get("label") or _layer_title(layer),
            "shape": "arrow" if shape == "arrow" else "pointer" if sym.get("rotate_field") else shape,
            "size_mm": float(sym["_size_mm"]) if sym.get("_size_mm") else float(sym.get("size", 3)) * 0.35,
            "fill": sym.get("_color") or tokens["emphasis"], "stroke": tokens["background"]}
    return {"layer": layer["id"], "title": _single_title(layer), "kind": "points", "items": [item], "note": _note(layer)}


def _ladder(e_lo: int, e_hi: int, mult=(1.0, 2.0, 5.0)) -> list[float]:
    return sorted(m * 10 ** k for k in range(e_lo, e_hi + 1) for m in mult)


def nice_key_values(lo: float, hi: float, n: int = 3) -> list[float]:
    """Round values for a proportional-symbol key, on the 1-2-5 ladder: the largest round number at or below the data's maximum (2.5 or 7.5
    only when that is the only way to stay within half of it), then round values near a half and a tenth of it that sit within the data's
    range. The key reads 10 / 50 / 100 rather than 5 / 25 / 126, and 1.5 million, not 1 million, under a largest of 1.86 million."""
    if not (hi > 0) or lo >= hi:                           # one value (or none): the key is that value, not a round number below it
        return [hi]
    e = math.floor(math.log10(hi))
    base = _ladder(e - 4, e + 1)
    top = max(c for c in base if c <= hi * (1 + 1e-9))
    if top < _limits.get("size_key_top_share_min") * hi:
        top = max(c for c in _ladder(e - 4, e + 1, (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 7.5)) if c <= hi * (1 + 1e-9))
    out = [top]
    for ratio in (0.5, 0.1, 0.25):
        v = min(base, key=lambda c: abs(math.log(c / (top * ratio))))
        # 5.32.3 (62-18): apart from every size already in the key, above or below it; the old test took each new value for the
        # smallest, so a quarter of the top never joined once a tenth had (a 3-size key of Nairobi's sites had 2 sizes)
        if v >= lo * 0.5 and all(max(v, u) >= 1.8 * min(v, u) for u in out):
            out.append(v)
        if len(out) == n:
            break
    out = sorted(out)
    if len(out) < 2 and hi > lo:                           # a narrow range still gets a second size to compare
        v = min(base, key=lambda c: abs(math.log(c / (top / 2))))
        out = sorted({top, v}) if v < top else out
    if lo > 0 and any(v < lo * (1 - 1e-9) for v in out):
        # 5.21.7 (run day 8, item 23): magnitudes 6 to 8.8 were keyed "2" and "5", sizes no symbol on the map has. A range far from zero is
        # keyed with round values inside it: whole steps of the range's own order (6, 7, 8), at most n, the smallest and largest kept
        step = 10 ** math.floor(math.log10(hi - lo))
        first, last = math.ceil(lo / step - 1e-9) * step, math.floor(hi / step + 1e-9) * step
        inside = [round(first + i * step, 10) for i in range(int(round((last - first) / step)) + 1)]
        if len(inside) > n:
            idx = sorted({round(i * (len(inside) - 1) / (n - 1)) for i in range(n)}) if n > 1 else [len(inside) - 1]
            inside = [inside[i] for i in idx]
        out = inside or [hi]
    return out


def proportional_block(layer: dict, tokens: dict, values: list[float], radius_for, fmt, color: str) -> dict:
    """Size key for area-scaled symbols, drawn nested or in a row by the layout.

    legend.values in the layer: a list of numbers (used as given), "nice" (the default: round values such as 10, 50, 100), or "exact"
    (the data's smallest, middle and largest value, which gives numbers like 5, 25, 126)."""
    lo, hi = min(values), max(values)
    cfg = (layer.get("legend") or {}).get("values", "nice")
    if isinstance(cfg, (list, tuple)) and cfg:
        keys = sorted({float(v) for v in cfg if float(v) > 0})
    elif cfg == "exact":
        mid = (lo * hi) ** 0.5 if lo > 0 else (lo + hi) / 2
        keys = [lo, mid, hi]
    else:
        keys = nice_key_values(lo, hi, int((layer.get("legend") or {}).get("count", 3)))
        if not (layer.get("legend") or {}).get("count"):
            keys = common_size(values) + keys if common_size(values, keys[0]) else keys
    items = [{"label": fmt(v), "shape": "circle", "size_mm": 2 * radius_for(v), "fill": color, "stroke": tokens["background"], "value": v}
             for v in keys]
    out = {"layer": layer["id"], "title": _layer_title(layer), "kind": "proportional", "items": items, "note": _note(layer)}
    if (layer.get("legend") or {}).get("nested"):          # nested circles with leaders (M15)
        out["nested"] = True
        out["ring"] = tokens["label"]
    return out


def common_size(values, smallest: float | None = None) -> list[float]:
    """The round value nearest the middle one, where the key's `smallest` is many times larger: a key that began at 50,000 acres said nothing of a map whose
    circles are mostly parks of 3,000."""
    vals = sorted(float(v) for v in values if v and v > 0)
    mid = vals[len(vals) // 2] if vals else 0.0
    if not mid or smallest is not None and mid * _limits.get("size_key_common_apart_min") > smallest:
        return []
    e = math.floor(math.log10(mid))
    return [min(_ladder(e - 1, e + 1), key=lambda c: abs(math.log(c / mid)))]


LINE_ENTRY_WRAP_CHARS = 28     # 5.5.0 (Q-05): a line layer's key entry longer than this wraps beside its swatch


def lines_block(layer: dict, tokens: dict) -> dict:
    sym = layer.get("symbol") or {}
    label = (layer.get("legend") or {}).get("label") or _layer_title(layer)
    # 5.5.0 (Q-05): a faint symbol (a thin or dashed line) is keyed at least as strong as it reads on the map: never under 0.45 mm
    auto_w = str(sym.get("width", "")).lower() == "auto"            # 5.12.0 (A2): an auto width is measured, never a number in the spec
    w = float(sym["_width_mm"]) if sym.get("_width_mm") and (auto_w or tokens.get("_look", "classic") != "classic") else float(sym.get("width", 0.8)) * 0.35
    return {"layer": layer["id"], "title": _single_title(layer), "kind": "lines",
            "items": [{"label": label, "stroke": sym.get("_color") or tokens["emphasis"],
                       "width_mm": max(w, 0.45) if tokens.get("_look", "classic") != "classic" else w, "dash": _dash(sym.get("dash")),
                       **({"wrap": True} if len(str(label)) > LINE_ENTRY_WRAP_CHARS else {})}], "note": _note(layer)}


def polygons_block(layer: dict, tokens: dict) -> dict:
    sym = layer.get("symbol") or {}
    return {"layer": layer["id"], "title": _single_title(layer), "kind": "polygons",
            "items": [{"label": (layer.get("legend") or {}).get("label") or _layer_title(layer), "fill": sym.get("_fill") or tokens["land"],
                       "stroke": sym.get("_stroke") or tokens["frame"], "opacity": float(sym.get("opacity", 1.0))}], "note": _note(layer)}


RAMP_W_MM = 42.0              # a continuous bar's length
RAMP_MIN_W_MM = 24.0          # 5.25.13: the shortest a bar is drawn to fit a narrow legend room
RAMP_H_MM = 3.6
IMAGE_MAX_W_MM = 48.0         # a service legend picture is scaled to at most this width and height
IMAGE_MAX_H_MM = 60.0
IMAGE_MM_PER_PX = 25.4 / 96   # a GetLegendGraphic picture is drawn for a 96 dpi screen
SWATCH_IMG_MM = 4.2


def ramp_block(layer: dict, stops: list[dict], colors: list[str], tokens: dict, *, opacity: float = 1.0, note: str | None = None) -> dict:
    """A continuous ramp: `colors` are the brand ramp's tokens, evenly spaced along the bar; `stops` the labelled values {label, value, pos 0..1}."""
    if len(colors) < 2:
        raise LegendError("a ramp needs at least two colours")
    import numpy as np
    pos = np.linspace(0.0, 1.0, len(colors))
    items = []
    for s in stops:
        k = int(np.argmin(np.abs(pos - float(s["pos"]))))
        items.append({"label": str(s["label"]), "value": s.get("value"), "pos": float(s["pos"]), "fill": colors[k], "stroke": tokens["legend_frame"]})
    return {"layer": layer["id"], "title": _layer_title(layer), "kind": "ramp", "items": items, "stops": list(colors), "opacity": float(opacity), "note": note}


def image_block(layer: dict, href: str | None, tokens: dict, *, px: tuple[int, int] | None = None, note: str | None = None) -> dict:
    """A legend picture (data URI) scaled from its pixel size at 96 dpi to fit IMAGE_MAX_W_MM x IMAGE_MAX_H_MM; no picture leaves the title and the note."""
    if href is None:
        return {"layer": layer["id"], "title": _layer_title(layer), "kind": "image", "items": [], "note": note}
    w_px, h_px = px or (100, 100)
    w, h = w_px * IMAGE_MM_PER_PX, h_px * IMAGE_MM_PER_PX
    k = min(1.0, IMAGE_MAX_W_MM / max(w, 1e-6), IMAGE_MAX_H_MM / max(h, 1e-6))
    return {"layer": layer["id"], "title": _layer_title(layer), "kind": "image",
            "items": [{"label": "", "href": href, "w_mm": round(w * k, 2), "h_mm": round(h * k, 2), "size_mm": round(h * k, 2)}], "note": note}


def swatches_block(layer: dict, entries: list[tuple[str, str]], tokens: dict, *, opacity: float = 1.0, note: str | None = None) -> dict:
    """Picture swatches (data URIs) with labels: a MapServer legend, its symbols as the server drew them and its labels set in Inter."""
    items = [{"label": str(lab), "href": href, "size_mm": SWATCH_IMG_MM, "opacity": float(opacity)} for href, lab in entries]
    return {"layer": layer["id"], "title": _layer_title(layer), "kind": "swatches", "items": items, "note": note}


def status_block(layer: dict, tokens: dict, categories: list[dict]) -> dict:
    """RAG-style status: every entry carries a shape AND a color, never color alone (MAP-A11Y-003)."""
    items = []
    for c in categories:
        if not c.get("shape"):
            raise LegendError(f"status '{c['label']}' needs a shape as well as a color")
        items.append({"label": c["label"], "shape": c["shape"], "size_mm": 3.0, "fill": c["fill"], "stroke": tokens["background"], **({"nodata": True} if c.get("nodata") else {})})
    return {"layer": layer["id"], "title": _layer_title(layer), "kind": "points", "items": items, "note": _note(layer)}


# ---------------------------------------------------------------------------------------------------------------- M15 layouts
BIV_CELL_MM = 8.0             # a bivariate key's cell, at least; wider when the x ticks need it
BIV_AXIS_GAP_MM = 0.8         # between the grid and an axis line
BIV_ARROW_MM = 2.8            # how far an axis runs past the grid to its arrowhead
BIV_TICK_MM = 0.7
NESTED_LEADER_MM = 3.6        # a nested circle key: from the largest circle's edge to the labels (5.24.2, run 10 item 29.7: 2.4 bent every leader into its number)
NESTED_LABEL_GAP_MM = 1.2     # 5.24.2: the leader stops this far short of its number


def bivariate_layout(block: dict, label_pt: float = LABEL_PT) -> dict:
    """Where everything in a bivariate key goes, in mm from the block's top-left (below its title): the y field's title on the first line, the y
    axis with its arrow up the left side and the class edges at its ticks, the n x n grid, the x axis with its arrow along the bottom and its
    ticks, the x field's title under them, then a No data swatch when there is one. Drawing (map_render) and sizing share this."""
    n = int(block["n"])
    PTMM = tm.PT_MM
    lh = tm.line_height_mm(label_pt)
    xt, yt = block["x"]["ticks"], block["y"]["ticks"]
    xw = [tm.width_mm(s, label_pt, 400, tnum=True) for s in xt]
    yw = [tm.width_mm(s, label_pt, 400, tnum=True) for s in yt]
    cell = max(BIV_CELL_MM, max(a + b for a, b in zip(xw, xw[1:])) / 2 + 1.2, lh + 0.6)
    axis_x = max(yw) + 1.0 + BIV_TICK_MM
    grid_left = axis_x + BIV_AXIS_GAP_MM
    grid_right = grid_left + n * cell
    y_title_base = label_pt * PTMM * 0.85
    arrow_top = lh + 0.6
    grid_top = arrow_top + BIV_ARROW_MM
    grid_bottom = grid_top + n * cell
    x_axis_y = grid_bottom + BIV_AXIS_GAP_MM
    x_tick_base = x_axis_y + BIV_TICK_MM + label_pt * PTMM * 0.9
    x_title_base = x_tick_base + lh + 0.2
    bottom = x_title_base + label_pt * PTMM * 0.3
    nodata = None
    if block.get("nodata"):
        nodata = {"y": bottom + 1.2, "h": SWATCH_H_MM}
        bottom = nodata["y"] + SWATCH_H_MM
    arrow_right = grid_right + BIV_ARROW_MM
    w = max(arrow_right + 0.6, grid_right + xw[-1] / 2 + 0.2,
            axis_x + tm.width_mm(block["y"]["title"], label_pt, 600), grid_left + tm.width_mm(block["x"]["title"], label_pt, 600))
    if nodata:
        w = max(w, SWATCH_W_MM + 2.0 + tm.width_mm(block["nodata"]["label"], label_pt, 400))
    nw, nh = note_size(block, label_pt)
    w = max(w, nw)
    return {"n": n, "cell": cell, "axis_x": axis_x, "grid_left": grid_left, "grid_right": grid_right, "grid_top": grid_top, "grid_bottom": grid_bottom,
            "arrow_top": arrow_top, "arrow_right": arrow_right, "x_axis_y": x_axis_y, "x_tick_base": x_tick_base, "x_title_base": x_title_base,
            "y_title_base": y_title_base, "nodata": nodata, "w": w, "h": bottom + nh}


def nested_layout(block: dict, label_pt: float = LABEL_PT) -> dict:
    """A nested proportional key: the circles share their bottom point, largest at the back; each value sits to the right at the height of its
    circle's top, joined to it by a leader, the labels pushed apart to at least a line's height."""
    items = sorted(block["items"], key=lambda it: -float(it["size_mm"]))
    lh = tm.line_height_mm(label_pt)
    dmax = float(items[0]["size_mm"]) if items else 0.0
    cx = dmax / 2
    bottom = max(dmax, lh)
    tops = [bottom - float(it["size_mm"]) for it in items]
    ys = []
    for t_ in tops:                                         # from the largest (highest top) down, keep a line apart; small circles let the
        ys.append(max(t_, (ys[-1] + lh * 1.1) if ys else t_))    # labels run below their bottom rather than above the largest (5.24.2: 0.95 cramped)
    shift = -min(0.0, min(ys) - lh * 0.6) if ys else 0.0   # the first label's cap height above the largest top pushes everything down
    tops = [t_ + shift for t_ in tops]
    ys = [y + shift for y in ys]
    bottom += shift
    lx = cx + dmax / 2 + NESTED_LEADER_MM
    lw = max((tm.width_mm(it["label"], label_pt, 400, tnum=True) for it in items), default=0.0)
    return {"items": items, "cx": cx, "bottom": bottom, "tops": tops, "label_ys": ys, "label_x": lx + NESTED_LABEL_GAP_MM, "leader_x": lx,
            "w": lx + NESTED_LABEL_GAP_MM + lw, "h": max(bottom, (ys[-1] + lh * 0.4) if ys else 0.0)}


# ---------------------------------------------------------------------------------------------------------------- sizing
TITLE_WRAP_MM = 48.0          # 1.2.0: a block title wraps at its content's width or this, whichever is wider


def title_lines(block: dict, label_pt: float = LABEL_PT, title_pt: float = TITLE_PT, wrap: bool = False) -> list[str]:
    """The block title as drawn. With `wrap` (fit_legend's second pass, 1.2.0): a title wider than the block's own content (or TITLE_WRAP_MM)
    wraps onto as many lines as it needs, so a long legend title no longer widens the legend until MAP-SPEC-005 blocks the map."""
    t = block.get("title")
    if not t:
        return []
    if not wrap or tm.width_mm(t, title_pt, 600) <= TITLE_WRAP_MM:
        return [t]
    content_w, _ = _content_size(block, label_pt, wrap)
    return tm.wrap(t, max(content_w, TITLE_WRAP_MM), title_pt, 600)


def block_size(block: dict, label_pt: float = LABEL_PT, title_pt: float = TITLE_PT, wrap: bool = False) -> tuple[float, float]:
    """(width, height) in mm for one block drawn in a single column."""
    w, h = 0.0, 0.0
    lines = title_lines(block, label_pt, title_pt, wrap)
    if lines:
        w = max(tm.width_mm(x, title_pt, 600) for x in lines)
        h += tm.line_height_mm(title_pt) * len(lines) + 1.0
    cw, ch = _content_size(block, label_pt, wrap)
    return max(w, cw), h + ch


NOTE_WRAP_MM = 48.0           # 1.19.0: a block note wraps at its content's width or this, whichever is wider


def note_lines(block: dict, label_pt: float = LABEL_PT) -> list[str]:
    """A block's note as drawn, one size under the labels. 1.19.0: a long note wraps at the block's own width (or
    NOTE_WRAP_MM) instead of widening the legend until MAP-SPEC-005 blocks the whole map."""
    n = block.get("note")
    if not n:
        return []
    npt = label_pt - 1
    if tm.width_mm(str(n), npt, 400) <= NOTE_WRAP_MM:
        return [str(n)]
    cw, _ = _content_size({**block, "note": None}, label_pt)
    return tm.wrap(str(n), max(cw, NOTE_WRAP_MM), npt, 400)


def note_size(block: dict, label_pt: float = LABEL_PT) -> tuple[float, float]:
    lines = note_lines(block, label_pt)
    if not lines:
        return 0.0, 0.0
    npt = label_pt - 1
    return max(tm.width_mm(x, npt, 400) for x in lines), tm.line_height_mm(npt) * len(lines)


LABEL_WRAP_MM = 48.0          # 1.21.0: an entry's label wraps at this width in fit_legend's second pass


def item_lines(label: str, label_pt: float = LABEL_PT, wrap: bool = False) -> list[str]:
    """An entry's label as drawn. 1.21.0: in the wrap pass a label wider than LABEL_WRAP_MM wraps onto more lines beside its
    swatch, so a long entry ("Horizontal pattern, 3.5 GHz (edge 0 dB, centre -40 dB)") costs a line, not a MAP-SPEC-005 block."""
    label = str(label)
    if not wrap or tm.width_mm(label, label_pt, 400, tnum=True) <= LABEL_WRAP_MM:
        return [label]
    return tm.wrap(label, LABEL_WRAP_MM, label_pt, 400) or [label]


def item_height(it: dict, label_pt: float = LABEL_PT, wrap: bool = False) -> float:
    """One entry's row height: the swatch or symbol, or its label's lines when they need more."""
    n = len(item_lines(it["label"], label_pt, wrap or bool(it.get("wrap"))))
    return max(SWATCH_H_MM, tm.line_height_mm(label_pt) * n, it.get("size_mm", 0) + 0.8)


COUNT_BAR_W_MM = 12.0         # 1.22.0, legend counts: the longest bar (the class with the most features)
COUNT_BAR_H_MM = 1.8
COUNT_GAP_MM = 2.5
COUNT_MODES = ("bars", "numbers")


def counts_mode(block: dict) -> str | None:
    """1.22.0: `legend: {counts: bars | numbers}` on a classed layer (or elements.legend.counts for every classed key): how many features
    fall in each class, drawn beside the class, so the key shows how the data is spread and not only what the colours mean."""
    m = block.get("counts")
    if m is True:
        m = "bars"
    if m not in COUNT_MODES or block.get("kind") not in ("classes", "categories"):
        return None
    return m if any(it.get("count") is not None for it in block.get("items") or []) else None


def count_text(it: dict) -> str:
    c = it.get("count")
    return f"{int(c):,}" if c is not None else ""


def label_column_width(block: dict, label_pt: float = LABEL_PT, wrap: bool = False) -> float:
    """The width of a block's swatches and labels: where its counts column starts."""
    w = 0.0
    for it in block.get("items") or []:
        lw = max([tm.width_mm(x, label_pt, 400, tnum=True) for x in item_lines(it["label"], label_pt, wrap or bool(it.get("wrap")))]
                 + ([tm.width_mm(str(it["reserve"]), label_pt, 400, tnum=True)] if it.get("reserve") else []))   # 5.25.13 (60-42)
        w = max(w, max(SWATCH_W_MM, it.get("size_mm", 0) + 1.5) + 2.0 + lw)
    return w


def counts_width(block: dict, label_pt: float = LABEL_PT) -> float:
    mode = counts_mode(block)
    if not mode:
        return 0.0
    numw = max((tm.width_mm(count_text(it), label_pt - 1, 400, tnum=True) for it in block["items"]), default=0.0)
    return COUNT_GAP_MM + ((COUNT_BAR_W_MM + 1.2) if mode == "bars" else 0.0) + numw


def _content_size(block: dict, label_pt: float = LABEL_PT, wrap: bool = False) -> tuple[float, float]:
    """(width, height) of a block below its title."""
    w, h = 0.0, 0.0
    if block["kind"] == "bivariate":
        g = bivariate_layout(block, label_pt)
        return max(w, g["w"]), h + g["h"]
    if block["kind"] == "proportional" and block.get("nested"):
        g = nested_layout(block, label_pt)
        return max(w, g["w"]), h + g["h"]
    if block["kind"] == "ramp":                              # the bar, then its labels under it (the end labels may overhang half their width)
        labs = [it["label"] for it in block["items"]]
        overhang = (tm.width_mm(labs[0], label_pt, 400, tnum=True) + tm.width_mm(labs[-1], label_pt, 400, tnum=True)) / 2 if labs else 0.0
        w = max(w, float(block.get("w_mm") or RAMP_W_MM) + overhang)
        h += RAMP_H_MM + 0.8 + tm.line_height_mm(label_pt)
        nw, nh = note_size(block, label_pt)
        return max(w, nw), h + nh
    if block["kind"] == "image":
        for it in block["items"]:
            w = max(w, float(it["w_mm"]))
            h += float(it["h_mm"]) + ROW_GAP_MM
        nw, nh = note_size(block, label_pt)
        return max(w, nw), h + nh
    heads = group_heading_at(block)
    for i_, it in enumerate(block["items"]):
        if i_ in heads:                                     # 5.5.0: a group's heading above its classes
            w = max(w, tm.width_mm(heads[i_], label_pt, 600))
            h += tm.line_height_mm(label_pt) + ROW_GAP_MM
        lw = max([tm.width_mm(x, label_pt, 400, tnum=True) for x in item_lines(it["label"], label_pt, wrap or bool(it.get("wrap")))]
                 + ([tm.width_mm(str(it["reserve"]), label_pt, 400, tnum=True)] if it.get("reserve") else []))   # 5.25.13 (60-42)
        icon = max(SWATCH_W_MM, it.get("size_mm", 0) + 1.5) if block["kind"] != "proportional" else max(SWATCH_W_MM, it.get("size_mm", 0))
        w = max(w, icon + 2.0 + lw)
        h += item_height(it, label_pt, wrap) + ROW_GAP_MM
    w += counts_width(block, label_pt)                      # 1.22.0: the counts column, when the block asks for one
    nw, nh = note_size(block, label_pt)
    w, h = max(w, nw), h + nh
    return w, h - ROW_GAP_MM if block["items"] else h


def group_heading_at(block: dict) -> dict:
    """5.5.0: {item index: heading text} for a block whose classes are grouped (classification.groups)."""
    return {int(g["at"]): str(g["label"]) for g in block.get("groups") or [] if isinstance(g, dict) and "at" in g}


def apply_groups(block: dict, groups: list) -> list[str]:
    """5.5.0: order a class block's items into the groups asked for (each group's classes together, in the order given) and mark
    where each heading goes; a class no group names stays after them. -> notes (classes a group names that the layer does not have)."""
    notes: list[str] = []
    if not groups or not isinstance(block, dict) or not block.get("items"):
        return notes
    items = list(block["items"])
    by_label = {str(it["label"]): it for it in items}
    new, heads, used = [], [], set()
    for g in groups:
        if not isinstance(g, dict):
            continue
        members = []
        for c in g.get("classes") or []:
            it = by_label.get(str(c))
            if it is None:
                notes.append(f"legend group '{g.get('label')}': no class '{c}'")
            elif str(c) not in used:
                members.append(it)
                used.add(str(c))
        if members:
            heads.append({"label": str(g.get("label") or ""), "at": len(new)})
            new += members
    new += [it for it in items if str(it["label"]) not in used]
    block["items"], block["groups"] = new, heads
    return notes


def gap_after(blocks: list[dict], i: int) -> float:
    """The space under block i: a row gap when the next block continues it (`legend: {continues: <layer>}`, no heading of its own), so the
    two read as one list; the block gap otherwise, wider before a row with no heading that follows a headed list, so it does not read as
    one more of its rows."""
    after = blocks[i + 1] if i + 1 < len(blocks) else None
    if after and after.get("continues"):
        return ROW_GAP_MM
    headed = blocks[i].get("title") or blocks[i].get("continues")
    return BLOCK_GAP_MM * (1.6 if after and headed and not after.get("title") and len(blocks[i].get("items") or []) > 1 else 1.0)


def measure(blocks: list[dict], columns: int = 1, label_pt: float = LABEL_PT, title_pt: float = TITLE_PT, header: str | None = None,
            wrap: bool = False) -> dict:
    """Total size for the blocks stacked into `columns` columns (blocks are never split across columns)."""
    sizes = [block_size(b, label_pt, title_pt, wrap) for b in blocks]
    cols: list[list[int]] = [[] for _ in range(max(1, columns))]
    heights = [0.0] * len(cols)
    for i, (w, h) in enumerate(sizes):                       # fill the shortest column first; a continuation stays with the block above
        j = cols.index(next(c for c in cols if c and c[-1] == i - 1)) if blocks[i].get("continues") and i else heights.index(min(heights))
        cols[j].append(i)
        heights[j] += h + gap_after(blocks, i)
    widths = [max((sizes[i][0] for i in c), default=0.0) for c in cols]
    head_w = tm.width_mm(header, title_pt + 0.5, 700) if header else 0.0
    head_h = (tm.line_height_mm(title_pt + 0.5) + 1.5) if header else 0.0
    inner_w = max(sum(widths) + COL_GAP_MM * (len(cols) - 1), head_w)
    inner_h = max(heights, default=0.0) - BLOCK_GAP_MM + head_h
    return {"width": inner_w + 2 * PAD_MM, "height": max(inner_h, 0.0) + 2 * PAD_MM, "columns": cols, "col_widths": widths,
            "label_pt": label_pt, "title_pt": title_pt, "wrap": wrap}


def fit_legend(blocks: list[dict], max_w_mm: float, max_h_mm: float, *, columns: int = 1, template_kind: str = "print",
               header: str | None = None, start_pt: float | None = None) -> dict:
    """Fit the legend into the room the template allows. Tries more columns, then a smaller font down to the minimum.

    Returns {fits, size, columns, label_pt, notes}. If it cannot fit above the minimum font size, fits is False and the caller
    (layout) reports MAP-SPEC-005 or moves the legend to a larger region; text is never shrunk below the template minimum.
    """
    floor = MIN_LABEL_PT["print" if template_kind == "print" else "slide"]
    start = max(float(start_pt or LABEL_PT), floor)       # a template's own legend size, never below the minimum
    notes: list[str] = []
    # 1.2.0: the first pass keeps every block title on one line, as before; when nothing fits, a second pass wraps long titles
    # before the legend is given up on, so a 70-character title costs a line, not the map
    for wrap in (False, True):
        if wrap and not any((b.get("title") and tm.width_mm(b["title"], start + 1.0, 600) > TITLE_WRAP_MM)
                            or any(tm.width_mm(str(it.get("label", "")), start, 400, tnum=True) > LABEL_WRAP_MM for it in (b.get("items") or [])
                                   if b.get("kind") not in ("ramp", "image", "bivariate"))
                            for b in blocks):
            break
        for cols in range(max(1, columns), 5):
            pt = start
            while pt >= max(floor, 6.0) - 1e-9:
                m = measure(blocks, cols, pt, pt + 1.0, header, wrap)
                if m["width"] <= max_w_mm and m["height"] <= max_h_mm:
                    if wrap:
                        notes.append("long legend titles and labels wrapped onto more lines to fit")
                    if cols != columns:
                        notes.append(f"legend set in {cols} columns to fit")
                    if pt != start:
                        notes.append(f"legend text reduced to {pt:g} pt to fit")
                    return {"fits": True, "size": m, "columns": cols, "label_pt": pt, "notes": notes, "wrap": wrap}
                pt = round(pt - 0.5, 2)
    # 5.25.13 (run 20, issue 59-8): a contact sheet's band was 50 mm wide and the rain ramp's 42 mm bar with its end labels needed 55, so the
    # sheet drew no key at all; a ramp's bar is shortened (down to RAMP_MIN_W_MM) before the legend is given up on
    ramps = [b for b in blocks if b.get("kind") == "ramp" and not b.get("w_mm")]
    if ramps:
        m = measure(blocks, max(1, columns), floor, floor + 1.0, header, True)
        cut = m["width"] - max_w_mm
        if 0 < cut and RAMP_W_MM - cut >= RAMP_MIN_W_MM and m["height"] <= max_h_mm:
            for b in ramps:
                b["w_mm"] = round(RAMP_W_MM - cut - 0.5, 1)
            got = fit_legend(blocks, max_w_mm, max_h_mm, columns=columns, template_kind=template_kind, header=header, start_pt=start_pt)
            if got["fits"]:
                got["notes"] = got["notes"] + [f"the colour bar shortened to {ramps[0]['w_mm']:g} mm to fit"]
                return got
            for b in ramps:
                b.pop("w_mm", None)
    # 1.16.0: the size reported is the nearest miss (the column count that overflows least), not the four-column
    # attempt, which said 280 x 62 mm for a one-column legend that was only too tall
    best = None
    for cols in range(max(1, columns), 5):
        m = measure(blocks, cols, floor, floor + 1.0, header, True)
        over = max(m["width"] / max_w_mm, m["height"] / max_h_mm)
        if best is None or over < best[0]:
            best = (over, cols, m)
    _o, cols, m = best
    tall = m["height"] > max_h_mm
    return {"fits": False, "size": m, "columns": cols, "label_pt": floor, "wrap": True,
            "notes": [f"legend needs {m['width']:.0f} x {m['height']:.0f} mm in {cols} column{'s' if cols > 1 else ''} at {floor:g} pt; the template allows "
                      f"{max_w_mm:.0f} x {max_h_mm:.0f} mm" + ("; a classed layer keyed as one entry (legend: {single: true}) or fewer entries would shorten it"
                                                            if tall else "")]}


# ---------------------------------------------------------------------------------------------------------------- checks
def check_blocks(blocks: list[dict], layers: list[dict], classified: dict) -> list[dict]:
    """MAP-CART-005 / 006 findings for a built legend. `classified` maps layer id -> Classification for symbolized layers."""
    out = []

    def f(i, sev, msg, detail=None):
        out.append({"id": i, "severity": sev, "message": msg, "detail": detail})

    have = {b["layer"] for b in blocks}
    for ly in layers:
        lg = ly.get("legend") or {}
        meaningful = ly.get("role") in ("choropleth", "heat", "proportional", "points", "lines", "polygons", "raster") and lg.get("include", True)
        if ly.get("role") in ("context", "labels", "contour", "hillshade"):
            continue
        if str((ly.get("symbol") or {}).get("shape", "")).lower() == "none":
            continue                                     # 1.2.0: a label-only point layer draws no symbol, so it needs no key
        if ly.get("_picture"):
            continue                                     # 5.3.0: a satellite or aerial picture is shown as it is; the map symbolizes nothing in it
        if ly.get("_named_on_map"):
            continue                                     # 1.22.0: named on the map in place of its key (legend.direct); MAP-STORY-007 if a name found no room
        if str(ly.get("emphasis") or "").lower() == "background" and ly["id"] not in have:
            continue                                     # 5.25.11 (run 17, issue af): ground under the data (a coast) keyed or not; the two rules contradicted
        if meaningful and ly["id"] not in have:
            f("MAP-CART-005", "BLOCK", f"layer '{ly['id']}' is symbolized but has no legend entry", ly["id"])
    for b in blocks:
        if b["kind"] in ("classes", "categories"):
            if not b.get("title") and not b.get("continues"):
                f("MAP-CART-005", "BLOCK", f"legend for '{b['layer']}' has no title (name the measure and unit)", b["layer"])
            c = classified.get(b["layer"])
            if c is not None and c.nodata and not any(i.get("nodata") for i in b["items"]):
                f("MAP-CART-005", "BLOCK", f"'{b['layer']}' has {c.nodata} features with no data but the legend has no No data class", b["layer"])
            labels = [i["label"] for i in b["items"] if not i.get("nodata")]
            if len(set(labels)) != len(labels):
                f("MAP-CART-006", "WARN", f"legend labels for '{b['layer']}' repeat", labels)
            if b["kind"] == "classes":
                decs = {len(x.split(".")[1]) if "." in x else 0 for lab in labels for x in _numbers(lab)}
                if len(decs) > 1:
                    f("MAP-CART-006", "WARN", f"legend labels for '{b['layer']}' mix decimal places", labels)
    for b in blocks:
        # 5.23.0 (cold reads of the golden jobs, fixkeys 2): a template's <placeholder> left in the key ("Interpolated from <N> points") reads
        # as an unfinished map; say which text holds it so the spec can be filled
        import re
        texts = [b.get("title"), b.get("note")] + [i.get("label") for i in b.get("items") or []]
        held = [str(x) for x in texts if x and re.search(r"<[^<>\n]{1,40}>", str(x))]
        if held:
            f("MAP-CART-052", "WARN", f"the key for '{b['layer']}' still holds a template placeholder: {held[0]!r}; write the value in "
                                      "(legend.note, legend.title or the label)", b["layer"])
    return out


def _numbers(label: str) -> list[str]:
    import re
    return re.findall(r"\d[\d,]*\.?\d*", label)


def on_off(ly: dict) -> dict:
    """5.32.3 (62-19): the schema reads legend.on false as include false, but the key drew the layer; the layer, with include false."""
    lg_ = ly.get("legend")
    if isinstance(lg_, dict) and lg_.get("on") is False and "include" not in lg_:
        ly["legend"] = {**lg_, "include": False}
    return ly
