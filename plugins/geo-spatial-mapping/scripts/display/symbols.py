"""display.symbols: what each mark of a layer looks like on a surface, decided once.

    marks(plan, l, medium)     {class index, or -1 for no data, or None for a layer of one symbol, or ("rest", index) for what a highlight
                               holds back: Mark}, as the surface draws it
    parts(plan, l)             the layer as it is drawn: one part, or two where a highlight splits it (the rest, then the highlighted)
    measure(l, across)         the edge of a layer of small areas, from how wide its areas are on the sheet
    page_style(plan, l)        a page's style of a layer: both page engines draw from it, and the page's marks are read back from it
    point_sizes(plan, l)       {class index: mm} of a point layer that is not sized by value
    stack_groups(l, ...)       the order the classes of a point layer are drawn in, the last on top
    nodes_on(plan, l)          whether a line layer gets a dot at its ends

A `Mark` states shape, size, fill, stroke, opacity, casing and pattern in sheet millimetres. The print map writes its groups from the marks,
the page engines paint from `page_style`, and every swatch of every key is drawn from the same marks (display.key, legend_draw.swatch), so a
key cannot show a symbol the map does not draw. A mark never reads a file or the network.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np

import geom as gk
import limits
from display import edges

PX_PER_MM = limits.get("page_px_per_mm")
PX_PER_PT = limits.get("page_px_per_pt")
POINT_OPACITY = limits.get("page_point_strength_max")
SOLID_SHAPES = ("triangle", "cross")            # read by form as much as by colour, so a page draws them solid
SHAPED = ("square", "triangle", "diamond", "cross")
NEVER_CASED = ("context", "labels")
RIVER_WORDS = re.compile(r"\b(rivers?|streams?|creeks?|waterways?|brooks?|tributar(?:y|ies)|rios?|r[ií]o|fleuves?|rivi[eè]res?|fl[uü]sse?)\b", re.I)


@dataclass(frozen=True)
class Mark:
    kind: str                               # area, line, point; none: the class is not drawn
    fill: str | None = None
    opacity: float = 1.0                    # the fill's own strength
    stroke: str | None = None
    stroke_mm: float = 0.0
    stroke_opacity: float = 1.0
    dash: str = ""                          # an SVG dash list in mm
    casing: dict | None = None              # {color, extra_mm, opacity} under a line
    shape: str = ""                         # a point's symbol, or the cell a key draws for an area (hexagon, square)
    size_mm: float = 0.0
    ring_mm: float = 0.0                    # a hollow point: the ring's width
    edge_under: bool = False                # a point's edge lies behind its fill, which keeps its whole size
    pattern: str | None = None
    strength: float = 1.0                   # of the whole mark, fill and edge together
    ink: tuple = ()                         # the strengths its colours were mixed with the land at beforehand (class_colours.draw_solid)

    @property
    def color(self) -> str | None:
        """The colour a reader names the mark by."""
        return self.stroke if self.kind == "line" or (self.kind == "area" and not self.fill) else self.fill


# ------------------------------------------------------------------------------------------------------------- shared readings
def widths(plan, l) -> np.ndarray:
    """The width of each feature of a line layer on the sheet, in mm."""
    seen = {ci: m.stroke_mm for ci, m in marks(plan, l).items()}
    if classed(l) and len(l.cls.assigned) == len(l.gdf):
        return np.array([seen.get(int(ci), 0.0) for ci in l.cls.assigned])
    return np.full(len(l.gdf), max(seen.values(), default=0.0))


def sheet_frame(plan):
    """The plan's map frame on the sheet: its scale turns millimetres into ground units."""
    import layout as lo
    from display import frame as framing
    return lo.Frame.fit(lo.rect_of(plan.tpl["map"]), plan.extent, framing.padding(plan.spec))


def dash_of(sym: dict | None) -> str:
    import map_plan as mp
    d = (sym or {}).get("dash")
    return mp.dash_array(d) if d else ""


def classed(l) -> bool:
    return getattr(l, "cls", None) is not None and bool(getattr(l, "colors", None))


def class_indices(l) -> list:
    """The classes of a layer in key order, then no data; [None] for a layer of one symbol."""
    return [*range(l.cls.k), -1] if classed(l) else [None]


def _class_color(plan, l, ci):
    if ci is None:
        return l.fill
    if ci == -1:
        return getattr(l, "nodata_fill", None) or plan.tokens["no_data"]
    return l.colors[ci]


def _empty(l, ci) -> str:
    """How the class of zeros of a complete grid is drawn: fill (as any class), outline, none."""
    return getattr(l, "empty_mode", "fill") if ci is not None and ci == getattr(l, "empty_class", None) else "fill"


def ink_edge(plan, l, edge):
    """Under the ink line character an edge that would be the page's colour (a choropleth's light seam) is drawn in ink, as a pen outlines
    each shape before it hatches it."""
    lc = (getattr(plan, "treatments", None) or {}).get("line_character") or {}
    if lc.get("style") != "ink" or l.role == "context" or edge in (None, "none"):
        return edge
    t = plan.tokens
    page = {str(t.get(k, "")).upper() for k in ("background", "label_halo", "land")} | {"WHITE"}
    return t["label"] if str(edge).upper() in page else edge


# ------------------------------------------------------------------------------------------------------------- the marks on a sheet
def _area(plan, l, ci) -> Mark:
    t, sym = plan.tokens, l.symbol or {}
    seen = edges.of(l)
    edge_mm = seen["mm"]
    strength = float(getattr(l, "group_opacity", 1.0))
    mode = _empty(l, ci)
    if mode == "none":
        return Mark("none")
    if mode == "outline":
        k = seen["empty"]
        return Mark("area", fill=t["frame"], opacity=limits.get("empty_class_tint") * k, stroke=t["frame"], stroke_mm=max(edge_mm, 0.05), stroke_opacity=k, strength=strength)
    fill = _class_color(plan, l, ci)
    op = float(l.fill_opacity)
    if ci == -1:
        op *= float(getattr(l, "nodata_opacity", 1.0) or 1.0)
    elif ci is not None and getattr(l, "class_opacity", None):
        op *= float(l.class_opacity[ci])
    own = getattr(l, "edge_in_fill", False) or seen["own"]
    edge = (fill if own else l.stroke) or "none"
    sop = 1.0
    if seen["own"] or not getattr(l, "edge_in_fill", False):
        if float(l.stroke_opacity) < 1:
            sop = float(l.stroke_opacity)
        elif (ci is None or own) and op < 1 and fill and str(edge).upper() == str(fill).upper() and not getattr(l, "stroke_named", False):
            sop = op                        # an outline taken from the fill's colour is as see-through as the fill
    if getattr(l, "smooth", None) is not None or edge_mm <= 0:
        edge, edge_mm = "none", 0.0
    pats = sym.get("_patterns") or []
    pattern = (sym.get("_one_pattern") if ci is None else sym.get("_nodata_pattern") if ci == -1 else pats[ci] if ci < len(pats) else None)
    return Mark("area", fill=fill, opacity=op if fill else 1.0, stroke=ink_edge(plan, l, edge), stroke_mm=edge_mm, stroke_opacity=sop, dash=dash_of(sym), pattern=pattern if pattern != "none" else None,
                strength=strength)


def _line(plan, l, ci) -> Mark:
    t, sym = plan.tokens, l.symbol or {}
    w, op, dash = float(l.stroke_w_mm or 0.0), float(getattr(l, "stroke_opacity", 1.0)), dash_of(sym)
    col = l.stroke
    if ci is not None:
        col = t["no_data"] if ci == -1 else l.colors[ci]
        widths, emph, eop, dashes = (sym.get(k) or [] for k in ("_widths", "_emph_widths", "_emph_opacity", "_class_dash"))
        w = float(widths[max(ci, 0)]) if widths else float(emph[ci]) if emph and ci >= 0 else w
        if eop and ci >= 0 and float(eop[ci]) < 1 and op >= 1:
            op = float(eop[ci])
        if 0 <= ci < len(dashes) and dashes[ci]:
            dash = dashes[ci]
    return Mark("line", stroke=col, stroke_mm=w, stroke_opacity=op, dash=dash, casing=getattr(l, "casing", None), strength=float(getattr(l, "group_opacity", 1.0)))


def point_mm(plan, l) -> float:
    import map_plan as mp
    sym = l.symbol or {}
    return float(sym["_size_mm"]) if sym.get("_size_mm") else float(sym.get("size", 3)) * mp.PT_MM


def point_sizes(plan, l) -> dict:
    """{class index: the symbol's size in mm}; no data at the smallest class's size."""
    mm = (l.symbol or {}).get("_class_sizes_mm") if classed(l) else None
    if not mm:
        return {ci: point_mm(plan, l) for ci in class_indices(l)}
    return {ci: float(min(mm) if ci == -1 else mm[ci]) for ci in class_indices(l)}


def point_shape(l, ci) -> str:
    sym = l.symbol or {}
    shape = str(sym.get("shape") or "circle").lower()
    shapes = getattr(l, "class_shapes", None)
    if shapes and ci is not None and ci >= 0:
        return str(shapes[ci]).lower()
    return "pointer" if sym.get("rotate_field") and shape != "arrow" else shape


def cased(plan, l, size_mm: float) -> tuple[bool, bool]:
    """(whether a point has a casing, whether it lies behind the dot). A casing over the edge of a very small dot would cover it, so there
    the look's own casing is left off, and one the MapSpec or the ground asks for is drawn behind the dot."""
    sym = l.symbol or {}
    if l.stroke in (None, "", "none") or float(sym.get("_stroke_mm", 0.12)) <= 0:
        return False, False
    if size_mm >= limits.get("dot_casing_from_mm"):
        return True, False
    asked = (l.spec or {}).get("symbol") or {}
    keep = bool(sym.get("_cased")) or "stroke" in asked or float(asked.get("stroke_width") or 0) > 0
    return keep, keep


def edge_under(plan, l, size_mm: float, edge_mm: float) -> bool:
    """Whether the edges of a layer's points lie behind their fills: where points touch, an edge drawn over the fills covers a neighbour's, and a
    town of many sites turns solid in the edge's colour. Every fill keeps its whole size then, on the sheet and in the key."""
    stroked, behind = cased(plan, l, size_mm)
    if not stroked or behind or l.kind != "point" or getattr(plan, "extent", None) is None or getattr(l, "gdf", None) is None:
        return behind
    seen = (size_mm, edge_mm, tuple(plan.extent), id(l.gdf))
    if (getattr(l, "_edge_under", None) or (None,))[0] != seen:
        import shapely
        xy = shapely.get_coordinates(np.asarray(l.gdf.geometry.values, dtype=object)) if len(l.gdf) else np.empty((0, 2))
        x0, y0, x1, y1 = plan.extent
        xy = xy[(xy[:, 0] >= x0) & (xy[:, 0] <= x1) & (xy[:, 1] >= y0) & (xy[:, 1] <= y1)]
        l._edge_under = (seen, len(xy) <= limits.get("compact_layer_features") and bool(touching(xy * sheet_frame(plan).scale, size_mm + edge_mm).any()))
    return l._edge_under[1]


def one_by_one(x, y, seen, d_mm: float) -> np.ndarray:
    """Which points of a layer are drawn each with its own edge, one after the other: those that touch, where only a few do. Their edges tell
    them apart: the four hospitals of a city ran into one block. In a crowd the edges stay behind all the fills."""
    out = np.zeros(len(seen), bool)
    laps = touching(np.column_stack([x, y])[seen], d_mm)
    if laps.any() and laps.mean() <= limits.get("points_few_touch_max"):
        out[np.flatnonzero(seen)[laps]] = True
    return out


def touching(xy_mm: np.ndarray, d_mm: float) -> np.ndarray:
    """Which symbols of this size lie over another."""
    out = np.zeros(len(xy_mm), bool)
    if len(xy_mm) < 2 or d_mm <= 0:
        return out
    try:
        from scipy.spatial import cKDTree
        out[np.unique(cKDTree(xy_mm).query_pairs(float(d_mm), output_type="ndarray"))] = True
    except ImportError:                                          # a grid of one symbol width: two centres in one cell overlap
        _u, at, n = np.unique(np.floor(xy_mm / float(d_mm)).astype("int64"), axis=0, return_inverse=True, return_counts=True)
        out = n[at.ravel()] > 1
    return out


def _point(plan, l, ci) -> Mark:
    sym = l.symbol or {}
    shape = point_shape(l, ci)
    if shape == "none" or l.role == "charts":
        return Mark("none")
    size, largest = point_sizes(plan, l)[ci], max(point_sizes(plan, l).values())
    edge = l.stroke if cased(plan, l, largest)[0] else None
    wide = float(sym.get("_stroke_mm", 0.12)) if edge else 0.0
    return Mark("point", fill=plan.tokens["no_data"] if ci == -1 else _class_color(plan, l, ci), stroke=edge, stroke_mm=wide, shape=shape, size_mm=size, edge_under=edge_under(plan, l, largest, wide),
                ring_mm=float(sym.get("_ring_mm", 0.35)) if getattr(l, "hollow", False) else 0.0, strength=float(getattr(l, "group_opacity", 1.0)), ink=getattr(l, "flat_at", ()))


def size_group(plan, l) -> list:
    """The proportional layers that share one size scale with `l` (symbol.scale_with): l, the layer it names, the layers that name either,
    and so on; [l] when none is named."""
    props = {p.id: p for p in plan.layers if p.role == "proportional"}
    links: dict[str, set] = {k: set() for k in props}
    for p in props.values():
        o = (p.symbol or {}).get("scale_with") or _spec_symbol(p).get("scale_with")
        if o in props and o != p.id:
            links[p.id].add(o)
            links[o].add(p.id)
    seen, todo = set(), [l.id]
    while todo:
        k = todo.pop()
        if k in links and k not in seen:
            seen.add(k)
            todo.extend(links[k] - seen)
    return [props[k] for k in props if k in seen] or [l]


def size_scale(plan, l) -> tuple[float, float]:
    """(the value drawn at the largest size, that diameter in mm) of a proportional layer: its own largest value and symbol.max_size, or over
    its group the largest value of any and the largest size any asks for. The one size scale of the map, its key and the page."""
    import map_plan as mp
    group = size_group(plan, l)
    tops = [v.max() for v in (_positive(p) for p in group) if len(v)]
    return float(max(tops, default=1.0)), max(float((p.symbol or {}).get("max_size", 14)) for p in group) * mp.PT_MM


def _positive(l):
    v = l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
    return v[np.isfinite(v) & (v > 0)]


def sized_mm(value: float, vmax: float, dmax_mm: float) -> float:
    """The diameter a value is drawn at: its area is proportional to the value, never too small to be seen."""
    return max(dmax_mm * (value / vmax) ** 0.5, limits.get("sized_symbol_min_mm"))


def _sized(plan, l) -> Mark:
    import legend as lg
    shape = str((l.symbol or {}).get("shape") or "circle").lower()
    return Mark("point", fill=l.fill, opacity=lg.PROPORTIONAL_OPACITY, stroke=l.stroke, stroke_mm=float((l.symbol or {}).get("_stroke_mm", 0.15)), shape=shape, strength=float(getattr(l, "group_opacity", 1.0)))


DRAWN = {"polygon": _area, "line": _line, "point": _point}


def _sheet_marks(plan, l) -> dict:
    if l.role == "proportional":
        return {None: _sized(plan, l)}
    draw = DRAWN.get(l.kind)
    return {ci: draw(plan, l, ci) for ci in class_indices(l)} if draw else {}


def seen(m: Mark) -> bool:
    """Whether a mark puts ink on the map: a line at no strength and an area with neither fill nor edge do not."""
    fill = m.fill not in (None, "", "none") and m.opacity > 0
    edge = m.stroke not in (None, "", "none") and m.stroke_mm > 0 and m.stroke_opacity > 0
    return m.kind != "none" and m.strength > 0 and (edge if m.kind == "line" else fill or edge)


def edge_line(m: Mark) -> Mark:
    """An area's edge as a line of its own."""
    return Mark("line", stroke=m.stroke, stroke_mm=m.stroke_mm, stroke_opacity=m.stroke_opacity, dash=m.dash, strength=m.strength)


def without_edge(m: Mark) -> Mark:
    return replace(m, stroke=None, stroke_mm=0.0, dash="") if m.fill and m.opacity > 0 else Mark("none")


def one_tone(geoms, m: Mark):
    """The ground a see-through class covers, as one area, where its areas lie over each other (the sectors of neighbouring sites): drawn one
    by one, the overlaps come out darker than the key and read as another class. None where they don't, or the fill is solid."""
    import geom as gk
    import shapely
    if not m.fill or m.opacity >= 1 or len(geoms) < 2:
        return None
    whole = gk.joined(geoms)
    twice = float(shapely.area(np.asarray(geoms, dtype=object)).sum()) - float(whole.area)
    return whole if twice > limits.get("one_tone_overlap_min") * float(whole.area) else None


def edges_once(geoms) -> np.ndarray:
    """The outlines of areas as lines, a border that two of them share once."""
    import shapely
    around = shapely.union_all(shapely.boundary(np.asarray(geoms, dtype=object)))
    return np.asarray(shapely.get_parts(shapely.line_merge(around)), dtype=object)


# ------------------------------------------------------------------------------------------------------------- which mark lies on top
def stack_groups(l, assigned, vis, rep: dict | None = None) -> list[tuple[int, "np.ndarray"]]:
    """The order a classed point layer's classes are drawn in, bottom first, as (class index, point indices): the sheet's, and the page's.

    `symbol.stack`: a list of class labels bottom to top (classes it leaves out go under them, in key order); `shuffle` (a seeded random
    interleave of every class, in a few slices each, so a build is repeatable); `key` (the key's order, last on top: the default for steps
    of a number, so the strongest is never buried); `auto` (the default for categorical points): the class with most points at the bottom, the
    fewest on top, and shuffled where nearly every point touches another. A class named in
    `classification.background` (or symbol.background) is always drawn first, and the points with no class under everything. The legend
    keeps the key's order."""
    k = l.cls.k
    counts = {ci: int((vis & (assigned == ci)).sum()) for ci in list(range(k)) + [-1]}
    labels = list(l.cls.labels or [])
    sym = l.symbol or {}
    mode = sym.get("stack", "auto" if l.cls.kind == "categorical" else "key")
    if mode == "auto" and "stack" not in sym and float(sym.get("_overlap") or 0) > limits.get("stack_shuffle_overlap_min"):
        mode = "shuffle"                     # nearly every point touches another: the class on top would hide the commonest one
    bg_names = list((l.spec.get("classification") or {}).get("background") or sym.get("background") or [])
    bg = [labels.index(str(x)) for x in bg_names if str(x) in labels]
    if isinstance(mode, list):
        listed = [labels.index(str(x)) for x in mode if str(x) in labels]
        order = [ci for ci in range(k) if ci not in listed] + listed
        why = "as listed in symbol.stack"
    elif mode == "key":
        order = list(range(k))
        why = None
    elif mode == "shuffle":
        order = list(range(k))
        why = "shuffled (seeded)"
    else:
        order = sorted(range(k), key=lambda ci: (-counts[ci], ci))
        why = "largest class at the bottom" if order != list(range(k)) else None
    order = [-1] + [ci for ci in bg if ci in order] + [ci for ci in order if ci not in bg] if mode != "key" else order + [-1]
    groups = [(ci, np.where(vis & (assigned == ci))[0]) for ci in order]
    groups = [(ci, sel) for ci, sel in groups if len(sel)]
    if mode == "shuffle":
        rng = np.random.default_rng(int(sym.get("seed", 7)))
        head = [(ci, sel) for ci, sel in groups if ci == -1 or ci in bg]
        parts = []
        for ci, sel in groups:
            if ci == -1 or ci in bg:
                continue
            idx = rng.permutation(sel)
            parts += [(ci, chunk) for chunk in np.array_split(idx, min(int(limits.get("stack_slices")), len(idx))) if len(chunk)]
        rng.shuffle(parts)
        groups = head + parts
    if why and rep is not None:
        rep.setdefault("stacking", {})[l.id] = why + (f"; drawn first: {', '.join(labels[ci] for ci in bg)}" if bg else "")
    return groups


# ------------------------------------------------------------------------------------------------------------- the ends of lines
def each_point(plan, l) -> dict | None:
    """{"color", "mm", "rank", "strength"} with one entry a row of a point layer: the colour, the size and the strength its sheet mark has, and
    its place in the drawing order (all alike for a layer of one symbol). A video that draws its points one by one draws them so; None for any
    other layer."""
    if l.kind != "point" or l.gdf is None:
        return None
    n = len(l.gdf)
    of = np.asarray(l.cls.assigned) if classed(l) and len(l.cls.assigned) == n else None
    values = None
    if l.role == "proportional":
        values = l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
        vmax, dmax = size_scale(plan, l)
        rows = [replace(_sized(plan, l), size_mm=sized_mm(v, vmax, dmax) if np.isfinite(v) and v > 0 else 0.0) for v in values]
    else:
        look = {ci: _point(plan, l, ci) for ci in ({int(c) for c in of} if of is not None else class_indices(l)[:1])}
        rows = [look[int(c)] for c in of] if of is not None else [*look.values()] * n
    rank = np.zeros(n, dtype=int)
    if values is not None or of is not None:
        rank[draw_order(l, of, values, n)] = np.arange(n)
    return {"color": [m.fill for m in rows], "mm": np.array([m.size_mm or 0.0 for m in rows], dtype=float), "rank": rank, "strength": np.array([m.opacity * m.strength for m in rows])}


def draw_order(l, assigned, values, n: int):
    """The rows of a layer in the order the page draws them: a point layer's as the sheet draws it (its classes by `stack_groups`, sized
    circles largest first), every other layer's as the file has them."""
    if l.kind == "point" and values is not None:
        return np.argsort(-np.nan_to_num(np.asarray(values, dtype=float), nan=0.0), kind="stable")
    if l.kind == "point" and l.cls is not None and assigned is not None and len(assigned) == n:
        rows = [sel for _ci, sel in stack_groups(l, np.asarray(assigned), np.ones(n, bool))]
        rest = np.setdiff1d(np.arange(n), np.concatenate(rows) if rows else [])
        return np.concatenate([rest, *rows]).astype(int)
    return np.arange(n)


def rivers(l) -> bool:
    """Whether a line layer is rivers or streams: `water: true` on the layer, its id, title or source says so, or a column of feature classes
    (Natural Earth's featurecla, OpenStreetMap's waterway) names rivers."""
    sp = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    if getattr(l, "kind", None) != "line" or sp.get("water") is True:
        return getattr(l, "kind", None) == "line"
    src = sp.get("source") if isinstance(sp.get("source"), dict) else {}
    words = " ".join(str(x) for x in (l.id, getattr(l, "title", ""), src.get("id"), src.get("path"), src.get("layer"), (getattr(l, "provenance", None) or {}).get("source")) if x)
    if RIVER_WORDS.search(re.sub(r"[_\-.]", " ", words)):
        return True
    g = getattr(l, "gdf", None)
    named = [g[c].astype(str).str.lower().str.contains("river|stream", regex=True) for c in ("featurecla", "waterway") if g is not None and len(g) and c in g.columns]
    return any(is_.sum() > (~is_).sum() for is_ in named)


def nodes_on(plan, l) -> bool:
    """Whether a line layer gets a dot at its ends and junctions. A dot reads as a stop, and the ends of the parts a file cuts its lines into are
    none, so they are drawn when the layer asks (`symbol.nodes: true`) or the person names the network look, never by the builder's own
    choice of a look; and never at the ends of rivers unless the layer asks."""
    import map_look
    asked = (l.symbol or {}).get("nodes")
    if l.role in ("context", "contour") or asked is False:
        return False
    return asked is True or (map_look.params(getattr(plan, "look", "classic"))["line_nodes"] and getattr(plan, "look_asked", "") != "auto" and not rivers(l))


# ------------------------------------------------------------------------------------------------------------- areas too small to show
SMALL_ROLES = ("choropleth", "polygons")


def small_points_on(l) -> bool:
    """Whether areas too small to see are also drawn as dots. `symbol.small_points` decides when written. Else: on for a choropleth, and for a
    plain polygon layer only when it is a short list of named places; never for ground (a background layer, a physical context layer) nor
    for the pieces an analysis step made."""
    v = (l.symbol or {}).get("small_points")
    if isinstance(v, bool):
        return v
    if l.role == "choropleth":
        return True
    spec = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    if str(spec.get("emphasis") or getattr(l, "emphasis", "") or "") == "background":
        return False
    if str((getattr(l, "entry", None) or {}).get("id") or "").startswith("ref.context.") and l.cls is None:
        return False
    return not spec.get("ops") and len(l.gdf) <= limits.get("small_area_features_max")


def _enclosed_by_same(geoms, idx, tiny, assigned):
    """The tiny parts that touch a larger feature drawn in the same colour are left without a dot: a dissolved
    layer kept San Marino and the Vatican as their own specks inside Italy's area of the same class, and the key said "Areas too small to
    show (dot)" for dots that showed nothing new. -> the tiny indices that still get one."""
    import shapely
    big = np.setdiff1d(idx, tiny)
    if not len(big) or not len(tiny):
        return tiny
    tree = shapely.STRtree(geoms[big])
    keep = []
    for i in tiny.tolist():
        hits = tree.query(shapely.buffer(geoms[i], 0.05), predicate="intersects")
        same = [big[h] for h in hits if assigned is None or int(assigned[big[h]]) == int(assigned[i])]
        if not same:
            keep.append(i)
    return np.asarray(keep, dtype=tiny.dtype)


def dot_colour(plan, m) -> str:
    """The colour of the dot that stands for an area too small to see: its fill, or its outline where it has none."""
    return m.fill or m.stroke or plan.tokens["emphasis"]


def _whole_spans(l, scale: float) -> np.ndarray:
    """How long each area is on the sheet, uncut: one the frame's edge cuts to a sliver is not small, and a dot for it lay outside the picture."""
    b = l.gdf.geometry.bounds.to_numpy(dtype="float64")
    return np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1]) * scale


def small_areas(l, geoms, keep, scale: float | None = None) -> tuple[np.ndarray, bool]:
    """(the drawn areas under the size a reader can see that get a dot, whether they are the data's grain: so many that a dot each would inflate them)."""
    import shapely
    none = np.array([], dtype=int)
    if l.role not in SMALL_ROLES or not np.any(keep):
        return none, False
    idx = np.flatnonzero(keep)
    b = shapely.bounds(geoms[idx])
    span = np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1])
    if scale and len(l.gdf) == len(geoms):
        span = np.maximum(span, _whole_spans(l, scale)[idx])
    tiny = idx[np.isfinite(span) & (span < limits.get("small_area_mm"))]
    many = len(tiny) > limits.get("small_area_share_max_pct") / 100 * len(idx) and len(tiny) > limits.get("small_area_grain_min")
    grain = bool(len(tiny)) and (l.symbol or {}).get("small_points") is not True and (many or not small_points_on(l)) and len(idx) > limits.get("small_area_features_max")
    if grain or not small_points_on(l) or not len(tiny):
        return none, grain
    return _enclosed_by_same(geoms, idx, tiny, np.asarray(l.cls.assigned) if classed(l) else None), grain


def small_area_count(l, frame) -> int:
    """How many of a layer's areas the sheet draws as dots, from the frame the key is laid out against."""
    import shapely
    if l.role not in SMALL_ROLES or getattr(l, "kind", None) != "polygon" or l.gdf is None or not len(l.gdf):
        return 0
    x0, y0, x1, y1 = frame.visible
    geoms = shapely.clip_by_rect(np.asarray(l.gdf.geometry.values, dtype=object), x0, y0, x1, y1)
    keep = ~shapely.is_empty(geoms)
    return len(small_areas(l, shapely.transform(geoms, lambda c: c * frame.scale), keep, frame.scale)[0])


# ------------------------------------------------------------------------------------------------------------- what a see-through area lies on
def _filled(l) -> bool:
    return l.kind == "polygon" and l.role != "context" and not getattr(l, "outline", False) and str(l.fill or "").startswith("#") and l.gdf is not None and len(l.gdf) <= limits.get("areas_overlaid_max")


def ground(plan, l) -> dict:
    """{ground, ground_over} a layer of see-through areas is seen on: the fill of an area layer drawn under most of it (with its strength when
    that too is see-through), else the water when most of it lies at sea, else the land."""
    memo = plan.__dict__.setdefault("_ground_of", {})
    if l.id not in memo:
        try:
            memo[l.id] = _ground(plan, l)
        except Exception:  # noqa: BLE001 - shapes that cannot be overlaid are seen on the land
            memo[l.id] = {"ground": plan.tokens["land"]}
    return dict(memo[l.id])


def _ground(plan, l) -> dict:
    t = plan.tokens
    if l.gdf is None or not 0 < len(l.gdf) <= limits.get("areas_overlaid_max"):
        return {"ground": t["land"]}
    pts, weight = gk.spots(l.gdf.geometry.values)
    area = float(weight.sum())
    half = limits.get("swatch_ground_share_min")
    place = next((i for i, x in enumerate(plan.layers) if x.id == l.id), 0)
    for u in reversed([x for x in plan.layers[:place] if _filled(x)]):
        if area and float(weight[gk.held_by(pts, u.gdf.geometry.values)].sum()) / area >= half:
            op = float(u.fill_opacity if u.fill_opacity is not None else 1.0)
            return {"ground": t["land"], "ground_over": {"fill": u.fill, "opacity": op}} if op < 1 else {"ground": u.fill}
    land = gk.land_of(plan.basemap)
    if land is not None and area and float(weight[gk.held_by(pts, [land])].sum()) / area < half:
        return {"ground": t["water"]}
    return {"ground": t["land"]}


# ------------------------------------------------------------------------------------------------------------- the two parts of a highlight
def parts(plan, l) -> list[tuple[object, bool]]:
    """[(the layer as drawn, whether it is the rest)]: the layer itself, or, under `highlight:`, first what is held back (desaturated, in the
    brand's greys, or as it is) and then the highlighted features, larger or outlined. A proportional symbol keeps its size: the size is
    the value."""
    if getattr(l, "highlight", None) is None:
        return [(l, False)]
    m = np.asarray(l.highlight, dtype=bool)
    out = []
    if (~m).any():
        out.append((_part(plan, l, ~m, True), True))
    return [*out, (_part(plan, l, m, False), False)]


def commonest(plan, l, among):
    """The key of the mark most features of a layer wear, of those in `among` (see `marks`)."""
    worn = Counter()
    for part, held in parts(plan, l):
        got = np.asarray(part.cls.assigned).tolist() if classed(part) else [None] * len(part.gdf)
        worn.update(("rest", ci) if held else ci for ci in got)
    return max(among, key=lambda k: worn[k])


def _part(plan, l, mask, rest: bool):
    import map_look
    import map_plan as mp
    c = copy.copy(l)
    c.highlight = None
    c.gdf = l.gdf[mask]
    c.symbol = dict(l.symbol)
    if l.cls is not None and len(l.cls.assigned) == len(l.gdf):
        c.cls = copy.copy(l.cls)
        c.cls.assigned = np.asarray(l.cls.assigned)[mask]
    how = getattr(l, "highlight_rest", None) or {"dim": True, "opacity": map_look.HIGHLIGHT_REST_OPACITY}
    if rest:
        c.id = f"{l.id}--rest"
    if rest and not how.get("keep"):
        from display import class_colours
        if how.get("neutral"):
            c.colors = class_colours.rest_greys(plan, l, len(l.colors or []))
            c.fill = class_colours.neutral_rest_color(plan.tokens, 0)
            c.stroke = c.fill if l.kind == "line" else l.stroke
        elif how["dim"]:
            def dim(v):
                return map_look.dim(v) if isinstance(v, str) and v.startswith("#") else v
            c.colors = [dim(v) for v in (l.colors or [])]
            c.fill, c.stroke = dim(l.fill), (dim(l.stroke) if l.kind == "line" else l.stroke)
        c.group_opacity = how["opacity"] * float(getattr(l, "group_opacity", 1.0))
        c.casing = None
        class_colours.draw_solid(plan, c, how["opacity"])
    elif not rest and how.get("keep"):
        c.stroke, c.edge_in_fill = plan.tokens["label"], False
        c.stroke_w_mm = max(float(l.stroke_w_mm or 0.0) * 2, limits.get("highlight_edge_mm"))
        c.symbol["stroke_width"] = c.stroke_w_mm / mp.PT_MM         # an edge asked for: not thinned with small areas
    elif not rest:
        k = map_look.HIGHLIGHT_SIZE
        if l.kind == "point" and l.role != "proportional":
            if l.symbol.get("_class_sizes_mm"):
                c.symbol["_class_sizes_mm"] = [s * k for s in l.symbol["_class_sizes_mm"]]
            c.symbol["_size_mm"] = point_mm(plan, l) * k
        elif l.kind == "line":
            c.stroke_w_mm = l.stroke_w_mm * k
            if l.symbol.get("_widths"):
                c.symbol["_widths"] = [w * k for w in l.symbol["_widths"]]
    return c


# ------------------------------------------------------------------------------------------------------------- the page
def size_asked(l) -> bool:
    """Whether the MapSpec itself gives this point layer's size."""
    sym = (getattr(l, "spec", None) or {}).get("symbol")
    return isinstance(sym, dict) and (sym.get("size") is not None or sym.get("size_mm") is not None)


def _spec_symbol(l) -> dict:
    sym = (getattr(l, "spec", None) or {}).get("symbol")
    return sym if isinstance(sym, dict) else {}


def page_dash(dash: str) -> str | None:
    """A dash list in mm as CSS pixels."""
    return " ".join(f"{float(v) * PX_PER_MM:.4g}" for v in dash.replace(",", " ").split()) or None


def page_scale(plan, l) -> tuple[float, float]:
    """(the value drawn at the largest size, that radius in CSS pixels) of a proportional layer, on the print map's own size scale."""
    vmax, dmax_mm = size_scale(plan, l)
    return vmax, max(limits.get("page_largest_radius_min_px"), round(dmax_mm * PX_PER_MM / 2, 1))


def page_fill_strength(l, grp: float) -> float:
    """The strength of a fill on a page: a point lets the ground through where points overlap at a far zoom, unless the MapSpec gives its
    opacity or its form is what tells it apart."""
    import legend as lg
    if l.kind == "polygon":
        return 0.0 if getattr(l, "outline", False) else float(l.fill_opacity) * grp
    if l.role == "proportional":
        return lg.PROPORTIONAL_OPACITY * grp
    if "opacity" in _spec_symbol(l):
        return grp
    shape = (l.symbol or {}).get("shape")
    return grp if shape in SOLID_SHAPES else min(POINT_OPACITY, grp)


def block_strength(l) -> float:
    """The strength of the blocks a layer's areas are raised into: `extrude.opacity`, else nearly solid."""
    own = ((l.spec or {}).get("extrude") or {}).get("opacity")
    return limits.get("raised_strength") if own is None else max(0.05, min(1.0, float(own)))


def raised(plan, l) -> bool:
    """Whether a page opens with the layer's areas raised into blocks, which have a strength of their own and no edge."""
    import webmap_3d
    if l.kind != "polygon" or not isinstance((l.spec or {}).get("extrude"), dict) or str((plan.spec.get("webmap") or {}).get("engine") or "auto").lower() == "leaflet":
        return False
    return (webmap_3d.settings(plan.spec) or {}).get("start") == "3d"


def page_radius(plan, l, mm: float) -> float:
    """A point's radius in CSS pixels: its size on the sheet, never so small that a finger cannot find it unless the MapSpec asks for it."""
    data = l.role not in NEVER_CASED
    least = 0.0 if not data else limits.get("page_radius_min_px_asked") if size_asked(l) else limits.get("page_radius_on_small_area_min_px") if getattr(l, "on_small", False) else limits.get("page_radius_min_px")
    return round(max(least, mm * PX_PER_MM / 2), 1)


def page_casing(plan, l) -> tuple[bool, bool]:
    """(whether a page draws a point's casing, whether it lies outside the dot), by the rule and at the size the sheet decides it."""
    if l.role in NEVER_CASED or l.role in ("proportional", "charts") or getattr(l, "hollow", False):
        return True, False
    return cased(plan, l, max(point_sizes(plan, l).values()))


def ink_note(ks) -> str:
    """What a layer's group and its row in a key say of colours mixed with the land beforehand (class_colours.draw_solid): the strengths they
    were mixed at, from which the brand check works them out again."""
    return f' data-ink="{" ".join(f"{k:g}" for k in ks)}"' if ks else ""


def flat_ink(plan, l) -> bool:
    """Whether a page draws a layer's strokes in one flat colour, the stroke at its strength over the land. The sheet draws a layer as one
    see-through group; a page draws every feature by itself, so two lines on one street, or the edges of many small islands, would pile up
    darker than the key. Over a picture, tiles or the shaded areas of another layer the strokes stay see-through, since there is no one
    ground, and so do an area's edges over its own fill."""
    if l.kind not in ("line", "polygon") or (l.kind == "polygon" and not getattr(l, "outline", False) and float(l.fill_opacity) > 0):
        return False
    return not (getattr(plan, "_glow", None) or any(x.kind == "raster" for x in plan.layers) or any(b.get("kind") == "tiles" for b in plan.basemap or []) or _over_fills(plan, l))


def _over_fills(plan, l) -> bool:
    memo = plan.__dict__.setdefault("_over_fills", {})
    if l.id not in memo:
        place = next((i for i, x in enumerate(plan.layers) if x.id == l.id), 0)
        memo[l.id] = l.gdf is not None and any((_filled(x) or x.kind == "polygon" and classed(x) and not getattr(x, "outline", False)) and lies_on(l, x) for x in plan.layers[:place])
    return memo[l.id]


def lies_on(top, ground) -> bool:
    """Whether at least half of one layer's marks are inside another layer's areas."""
    g = top.gdf.geometry
    g = g[~(g.isna() | g.is_empty)]
    g = g.iloc[:: max(1, len(g) // int(limits.get("order_places_max")))].representative_point()
    return bool(len(g)) and len(set(ground.gdf.sindex.query(g.values, predicate="intersects")[0])) >= limits.get("ground_share_min") * len(g)


def stroke_strength(l) -> float:
    grp = getattr(l, "group_opacity", 1.0)
    return max(0.0, min(1.0, float(1.0 if grp is None else grp))) * float(getattr(l, "stroke_opacity", 1.0))


def page_ink(plan, l, color):
    """The colour a page strokes a layer's class with (`flat_ink`)."""
    k = round(stroke_strength(l), 4)
    if not 0 < k < 1 or not str(color or "").startswith("#") or not flat_ink(plan, l):
        return color
    import colorlib as cl
    return cl.mix(plan.tokens["land"], color, k)


def page_style(plan, l) -> tuple[dict, dict]:
    """(the style both page engines draw a layer with, {min_r, max_r, vmax} of its sized symbols)."""
    t, sym = plan.tokens, l.symbol or {}
    none = str(l.stroke or "").lower() == "none"
    go = getattr(l, "group_opacity", 1.0)
    grp = max(0.0, min(1.0, float(1.0 if go is None else go)))
    wide = edges.full_mm(l) if l.kind == "polygon" else float(l.stroke_w_mm or 0.0)
    weight = 0 if none or wide <= 0 else max(limits.get("page_line_min_px"), round(wide * PX_PER_MM, 2))
    s = {"fill": l.fill or t["land"], "fillOpacity": round(page_fill_strength(l, grp), 2), "stroke": (l.fill or t["land"]) if none else (l.stroke or t["frame"]), "weight": weight,
         "dash": page_dash(dash_of(sym)), "opacity": round(stroke_strength(l), 2)}
    if 0 < s["opacity"] < 1 and flat_ink(plan, l):
        s.update(stroke=page_ink(plan, l, s["stroke"]), opacity=1.0, ink=round(stroke_strength(l), 4))
    px = {"min_r": limits.get("page_sized_radius_min_px"), "max_r": limits.get("page_largest_radius_min_px")}
    if l.kind == "polygon":
        if grp < 1 and weight:
            s["weight"] = round(max(0.4, weight * (0.5 + grp / 2)), 2)      # a quieter layer's many edges thin with its strength
        if getattr(l, "edge_in_fill", False) or edges.of(l)["own"]:         # each class's edge in its own colour, as on the sheet
            s.update({"edgeInFill": True} if classed(l) else {"stroke": s["fill"]})
            s["opacity"] = min(s["opacity"], s["fillOpacity"]) if edges.of(l)["own"] else s["opacity"]
        at0 = edges.page_px(l) if weight else None
        if at0:
            s["edge0"] = float(f"{at0:.4g}")                                # the edge's width at zoom 0: thinner than `weight` until the areas are wide enough
            if getattr(l, "outline", False):
                s["edgeMin"] = min(weight, limits.get("outline_edge_min_px"))
        s["strengths"] = sorted({p["_o"] for p in page_looks(plan, l).values() if "_o" in p})
    elif l.kind == "line":
        s["graduated"] = bool(sym.get("_widths") or sym.get("_emph_widths"))
        s["dashes"] = sorted({p["_d"] for p in page_looks(plan, l).values() if "_d" in p})
        if getattr(l, "casing", None):
            s["casing"] = {"color": l.casing["color"], "weight": round((float(l.stroke_w_mm) + float(l.casing["extra_mm"])) * PX_PER_MM, 2), "opacity": float(l.casing["opacity"])}
    elif l.kind == "point":
        if getattr(l, "flat_at", None):
            s["ink"] = l.flat_at[0]
        look = getattr(plan, "look", "classic") != "classic" and bool(sym.get("_size_mm"))
        s["radius"] = page_radius(plan, l, point_mm(plan, l) if look else max(6.0, float(sym.get("size", 3)) * PX_PER_PT * 1.8) / PX_PER_MM)
        stroke_mm = float(sym.get("_stroke_mm", 0.3) or 0)
        asked_w, thin = "stroke_width" in _spec_symbol(l), limits.get("page_line_min_px")
        edge = max(1.0 if look and not asked_w else thin, stroke_mm * PX_PER_MM)
        if not asked_w:                                                     # a width the MapSpec asks for is drawn as it asks
            edge = min(edge, max(thin, limits.get("page_rim_share_max") * s["radius"]))
        s["pointWeight"] = 0 if none or stroke_mm <= 0 else round(edge, 2)
        rimmed, outside = page_casing(plan, l)
        if not rimmed:
            s["pointWeight"] = 0
        elif outside:                                                       # the sheet draws it behind the dot: here round the dot, half as wide
            s.update(pointWeight=round(s["pointWeight"] / 2, 2), radius=round(s["radius"] + s["pointWeight"] / 4, 2))
        s["pointer"] = bool(sym.get("rotate_field"))
        if s["pointer"]:                                                    # wide enough for its nose to read
            s["radius"] = max(s["radius"], limits.get("page_pointer_min_px") / 2)
        s["shapes"] = bool(getattr(l, "class_shapes", None) or str(sym.get("shape", "")).lower() in SHAPED)
        if str(sym.get("shape", "")).lower() == "none":
            s.update(radius=0, weight=0, pointWeight=0, fillOpacity=0.0, opacity=0.0)
        if getattr(l, "hollow", False):
            ring = round(float(sym.get("_ring_mm", 0.35)) * PX_PER_MM, 2)
            s.update(fillOpacity=0.0, stroke=l.fill, pointWeight=ring, radius=round(s["radius"] - ring / 2, 2), edgeInFill=classed(l) or getattr(l, "highlight", None) is not None or bool(getattr(l, "chapter_hl", None)))
    if l.role == "proportional":
        px["vmax"], px["max_r"] = page_scale(plan, l)
    if getattr(l, "highlight", None) is not None or getattr(l, "chapter_hl", None):
        import map_look
        from display import class_colours
        how = (getattr(l, "highlight_rest", None) or {}) if getattr(l, "highlight", None) is not None else None
        keep = bool(how and how.get("keep"))
        larger = how is not None and not keep and l.role != "proportional"
        op, solid = float((how or {}).get("opacity") or map_look.HIGHLIGHT_REST_OPACITY), not keep and class_colours.may_be_solid(l)
        s["highlight"] = {"rest": 1.0 if keep or solid else op, "size": map_look.HIGHLIGHT_SIZE if larger else 1.0, **({"ink": op} if solid and op < 1 else {})}
        if keep and l.kind == "polygon":
            s["highlight"]["edge"] = {"color": t["label"], "weight": round(max(float(l.stroke_w_mm or 0.0) * 2, limits.get("highlight_edge_mm")) * PX_PER_MM, 2)}
    import glow
    g = glow.web_style(plan, l)
    if g:
        s["glow"] = g
    return {k: v for k, v in s.items() if v is not False and v != []}, px


def page_class(plan, l, ci) -> dict:
    """What a feature of a class carries beyond the layer's style: `_c` its colour, `_o` its share of the fill's strength, `_w` its line width
    in CSS pixels, `_d` its dashes, `_s` its shape, `_r` its radius; with `ci` None what a layer of one symbol carries. None for a class that
    is not drawn."""
    mode = _empty(l, ci)
    if mode == "none":
        return None
    sym = l.symbol or {}
    out: dict = {} if ci is None else {"_c": page_ink(plan, l, _class_color(plan, l, ci))}
    if mode == "outline":
        import map_look
        out["_c"] = map_look.empty_tint(plan.tokens)
    if l.kind == "polygon" and ci is not None:
        own = float(getattr(l, "nodata_opacity", 1.0) or 1.0) if ci == -1 else float(l.class_opacity[ci]) if getattr(l, "class_opacity", None) else 1.0
        if own < 1:
            out["_o"] = round(own, 3)
    elif l.kind == "line" and ci is not None:
        m = _line(plan, l, ci)
        if sym.get("_widths") or sym.get("_emph_widths"):
            out["_w"] = round(max(limits.get("page_line_min_px"), m.stroke_mm * PX_PER_MM), 2)
        if m.dash != dash_of(sym):
            out["_d"] = page_dash(m.dash)
    elif l.kind == "point":
        shape = point_shape(l, ci)
        if shape in SHAPED:
            out["_s"] = shape
        if ci is not None and sym.get("_class_sizes_mm"):
            r = max(limits.get("page_radius_min_px_asked"), point_sizes(plan, l)[ci] * PX_PER_MM / 2)
            if getattr(l, "hollow", False):
                r -= float(sym.get("_ring_mm", 0.35)) * PX_PER_MM / 2
            elif all(page_casing(plan, l)):
                r += max(limits.get("page_line_min_px"), float(sym.get("_stroke_mm", 0.3) or 0) * PX_PER_MM) / 4
            out["_r"] = round(r, 2)
    return out


def page_looks(plan, l) -> dict:
    """{class index: what its features carry}, and under ("rest", class index) what the features a highlight holds back carry: their own
    colour, while the engines draw them at the highlight's strength. Points drawn solid carry the held-back colour itself; where the chapters
    of a story each hold back others, every point carries both, its class's (`_c`) and the held-back one (`_cr`)."""
    from display import class_colours
    out = {ci: page_class(plan, l, ci) for ci in class_indices(l)}
    held = next((p for p, rest in parts(plan, l) if rest), None)
    if held is not None:
        held.group_opacity = getattr(l, "group_opacity", 1.0)           # the engines draw the rest at the highlight's strength themselves
        for ci in class_indices(l):
            p = page_class(plan, held, ci)
            if ci is None and (l.kind == "point" or (getattr(l, "highlight_rest", None) or {"dim": True}).get("dim") is not False):
                p = {**p, "_c": page_ink(plan, l, held.stroke) if l.kind == "line" else held.fill}
            out["rest", ci] = p
    if getattr(l, "chapter_hl", None) and class_colours.may_be_solid(l) and not (getattr(l, "highlight_rest", None) or {}).get("keep"):
        held = held or _part(plan, l, np.ones(len(l.gdf), dtype=bool), True)
        for ci in class_indices(l):
            if out[ci] is not None:
                out[ci]["_cr"] = (page_class(plan, held, ci) or {}).get("_c") or held.fill
                if ("rest", ci) in out:
                    out["rest", ci] = dict(out[ci])
    return out


def _page_marks(plan, l) -> dict:
    """The marks of the page, read back from the style and the class properties its engines draw with."""
    s = page_style(plan, l)[0]
    hl = s.get("highlight") if getattr(l, "highlight", None) is not None else None
    out, blocks = {}, raised(plan, l)
    for key, p in page_looks(plan, l).items():
        held = isinstance(key, tuple)
        ci = key[1] if held else key
        if p is None or (l.kind == "point" and (l.role == "charts" or point_shape(l, ci) == "none")):
            out[key] = Mark("none")
            continue
        k, size = (hl["rest"], 1.0) if held else (1.0, hl["size"] if hl else 1.0)
        dash = " ".join(f"{float(v) / PX_PER_MM:.4g}" for v in str(p.get("_d") or s.get("dash") or "").split())
        sop = s["opacity"] * k
        if l.kind == "polygon":
            fill = p.get("_c") or s["fill"]
            fop = float(s["fillOpacity"]) * float(p.get("_o", 1.0)) * k
            edge, w = fill if s.get("edgeInFill") else s["stroke"], s["weight"]
            if blocks:
                fop, w = block_strength(l), 0.0
            if hl and hl.get("edge") and not held:
                edge, w = hl["edge"]["color"], hl["edge"]["weight"]
            out[key] = Mark("area", fill=fill if fop > 0 else None, opacity=fop, stroke=edge if w > 0 else "none", stroke_mm=w / PX_PER_MM, stroke_opacity=sop, dash=dash)
        elif l.kind == "line":
            out[key] = Mark("line", stroke=p.get("_c") or s["stroke"], stroke_mm=float(p.get("_w") or s["weight"]) * size / PX_PER_MM, stroke_opacity=sop, dash=dash,
                            casing=None if held else getattr(l, "casing", None))
        else:
            w = s["pointWeight"] / PX_PER_MM
            hollow = getattr(l, "hollow", False)
            d = 2 * float(p.get("_r") or s["radius"]) * size / PX_PER_MM
            if all(page_casing(plan, l)):
                d, w = d - w, 2 * w
            out[key] = Mark("point", fill=(p.get("_cr") if held else None) or p.get("_c") or (l.fill if hollow else s["fill"]), opacity=(1.0 if hollow else s["fillOpacity"]) * k, stroke=s["stroke"] if w > 0 else None,
                            stroke_mm=w, stroke_opacity=sop, shape=point_shape(l, ci), size_mm=d + (w if hollow else 0.0), ring_mm=w if hollow else 0.0,
                            edge_under=w > 0 and d < limits.get("dot_casing_from_mm"))
    return out


# ------------------------------------------------------------------------------------------------------------- the one door
def marks(plan, l, medium: str = "sheet") -> dict:
    """The marks of a layer on a `sheet` or a `page`, with what a highlight holds back under ("rest", class index)."""
    if medium == "page":
        return _page_marks(plan, l)
    if getattr(l, "highlight", None) is None:
        return _sheet_marks(plan, l)
    out = {}
    for part, held in parts(plan, l):
        out.update({("rest", ci) if held else ci: m for ci, m in _sheet_marks(plan, part).items()})
    return out
