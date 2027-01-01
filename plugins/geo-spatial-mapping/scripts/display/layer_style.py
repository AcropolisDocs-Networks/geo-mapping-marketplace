"""display.layer_style: the symbol a layer is drawn with, from what the MapSpec asks and what the look gives where it asks nothing.

    settle(plan, l)       a layer's symbol, classes, colours, highlight and key, in the order each depends on the one before
    asked(plan, l)        the layer's `symbol:` block in one set of units and brand colours
    areas, lines, points  fill, edge, width, size and strength of a layer of that kind

What it leaves on the layer is read by display.symbols, which states the marks every surface draws and every key shows.
"""
from __future__ import annotations

import re

import numpy as np

import geom as gk
import gmap_common as gc
import limits
import map_emphasis
import map_look
import map_plan as mp
from display import class_colours, classes, symbols, waters
from display import key as mapkey
from prop_scale import PT_MM

FEW_MIN_MM = limits.get("point_seen_min_mm")
FEW = limits.get("point_size_few_max_n")
SOLID_FROM = limits.get("nested_area_strength")
NAMED_WIDER = limits.get("named_class_wider")
OTHERS_STRENGTH = limits.get("other_classes_strength")


def settle_layers(plan, layers: list) -> None:
    """Every layer of a map. The classed ones come first, so a layer that names no colour is told apart from the colours their classes have,
    not from those they were expected to take. A raster is coloured when it is read for the window (map_raster.prepare)."""
    drawn = [l for l in layers if l.role not in mp.RASTER_ROLES]
    first = {l.id for l in drawn if l.spec.get("classification") or l.role == "choropleth"}
    for l in drawn:
        if l.id in first:
            settle(plan, l)
    class_colours.assign_palette(plan)
    for l in drawn:
        if l.id not in first:
            settle(plan, l)
    for l in layers:
        named_class_emphasis(plan, l)


def settle(plan, l) -> None:
    """Everything that decides how one layer looks. A step reads only what the steps before it left on the layer."""
    asked(plan, l)
    ly, sym = l.spec, l.symbol
    if l.value_field and l.value_field not in l.gdf.columns:
        raise mp.PlanError(f"layer '{l.id}': value_field '{l.value_field}' is not a column; columns are: "
                           f"{', '.join(c for c in l.gdf.columns if c != l.gdf.geometry.name)}", gc.EXIT_USAGE)
    if l.role == "choropleth":
        two = bool(ly.get("bivariate"))
        if two:                                  # two fields at once on a 3 x 3 grid of brand-derived colours
            import bivariate
            bivariate.style(plan, l)
        mp._drop_water_units(plan, l)
        if plan.look != "classic" and ly.get("keep_outside") is not True:
            mp._drop_outside_region(plan, l)
        if l.value_field and not ly.get("classification") and not two:
            ly["classification"] = {"method": "auto"}
    if l.role in (*mp.AREA_ROLES, "points", "polygons", "lines") and l.value_field and ly.get("classification") and not (l.role == "choropleth" and ly.get("bivariate")):
        classes.settle(plan, l)
    {"polygon": areas, "line": lines}.get(l.kind, points)(plan, l)
    import map_types
    try:
        import legend as lg
        map_types.style_hook(plan, l, lg)          # role charts and the arrows' key
    except ValueError as ex:
        raise mp.PlanError(f"layer '{l.id}': {ex}", gc.EXIT_USAGE) from None
    if sym.get("parallel") and (l.kind != "line" or l.cls is None or getattr(l.cls, "kind", "categorical") != "categorical"):
        plan.findings.append({"id": "MAP-CART-023", "severity": "WARN", "layer": l.id, "detail": l.id,
                              "message": f"layer '{l.id}': symbol.parallel sets lines that share a path side by side, so it needs a lines layer "
                                         "classed by category (value_field with classification method categorical); drawn as they are"})
    if l.role == "hexbin" and l.cls is not None and plan.look != "classic" and l.palette_kind == "sequential" and "opacity" not in sym:
        l.class_opacity = map_look.class_alphas(l.cls.k)      # value by alpha: the sparse cells fade toward the ground, the dense ones stand out
    import symbology
    symbology.after_classes(plan, l)               # class patterns, graduated line widths, line swatches for classed lines, nested circles
    class_colours.smooth_surface(plan, l)
    mapkey.finish(plan, l, highlight(plan, l))
    l.spec_dir = plan.spec_path.parent             # where a file's own source record is found
    l.provenance = mp.layer_provenance(l)


# ------------------------------------------------------------------------------------------------------------- what the MapSpec asks
def asked(plan, l) -> None:
    """The layer's symbol block: lengths in points, colours as brand hexes, `none` as no edge; a popup's fields checked against the data."""
    t, ly = plan.tokens, l.spec
    if l.role == "lines" and l.kind == "polygon" and l.gdf is not None and len(l.gdf):
        # role lines on a polygon layer (precinct boundaries) asks for the areas' edges, drawn and keyed as lines
        g = l.gdf.copy()
        g[g.geometry.name] = g.geometry.boundary
        l.gdf, l.kind, l.of_areas = g[~g.geometry.is_empty], "line", True
        l.notes.append(f"layer '{l.id}': role lines on polygons draws their boundaries as lines")
        mp._boundaries_in_region(plan, l)
    sym = l.symbol = dict(ly.get("symbol") or {})
    if isinstance(ly.get("popup"), dict):
        pop = ly["popup"] = mp.plain_popup(ly["popup"])
        made = f"{l.value_field}_per_" if (ly.get("classification") or {}).get("denominator") and getattr(l, "value_field", None) else None
        # 5.29.0 (first pass 72-46): the rate a denominator makes is a column of the finished layer
        miss = [str(f) for f in pop.get("fields") or [] if l.gdf is not None and f not in l.gdf.columns and not (made and str(f).startswith(made))]
        if miss:
            plan.findings.append({"id": "MAP-SPEC-016", "severity": "WARN", "layer": l.id,
                                  "message": f"layer '{l.id}': popup.fields names {len(miss)} column(s) the data does not have: "
                                             + ", ".join(miss[:6]) + (" ..." if len(miss) > 6 else "")})
    note = point_size_units(sym)
    if note and l.kind == "point" and l.role != "proportional":
        l.notes.append(note)
    note = width_units(sym, l.kind)
    if note:
        l.notes.append(f"layer '{l.id}': {note}")
    if "color" in sym:
        sym["_color"] = mp.resolve_color(sym["color"], t, f"layer '{l.id}' symbol color")
    if "fill" in sym and str(sym["fill"]).lower() != "none":
        sym["_fill"] = mp.resolve_color(sym["fill"], t, f"layer '{l.id}' fill")
        class_colours.see_through_apart(plan, l, sym)
    if "stroke" in sym and str(sym["stroke"]).lower() == "none":     # stroke: none is no edge, as stroke_width: 0 is
        sym.pop("stroke")
        sym["stroke_width"] = 0
        sym["_no_stroke"] = True
    if l.kind == "polygon" and "color" in sym and "stroke" not in sym:    # an area's one colour of its own, beside its fill, is its edge's
        sym["stroke"] = sym.pop("color")
        sym.pop("_color", None)
        l.notes.append(f"layer '{l.id}': symbol.color on areas is the colour of their edges (symbol.fill colours the areas)")
    if sym.get("dash") is False:
        sym.pop("dash")
    if "stroke" in sym:
        sym["_stroke"] = mp.resolve_color(sym["stroke"], t, f"layer '{l.id}' stroke")


_LENGTH = re.compile(r"\s*([0-9]*\.?[0-9]+)\s*(mm|pt)?\s*")


def point_size_units(sym: dict) -> str | None:
    """symbol.size is in points; `symbol.size_mm`, or a size written with its unit ("1.6 mm", "4 pt"), says millimetres outright. sym["size"] is
    left in points. -> the note that says how the size was read."""
    if sym.get("size_mm") is not None:
        mm = float(sym.pop("size_mm"))
        sym["size"] = round(mm / PT_MM, 4)
        return f"symbol.size_mm {mm:g}: points drawn {mm:g} mm across"
    v = sym.get("size")
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = _LENGTH.fullmatch(v.lower())
        if not m:
            raise mp.PlanError(f"symbol.size '{v}' is not a size: a number in points, or a number with mm or pt (\"1.6 mm\")", gc.EXIT_USAGE)
        n, unit = float(m.group(1)), m.group(2) or "pt"
        sym["size"] = round(n / PT_MM, 4) if unit == "mm" else n
        return f"symbol.size {v.strip()}: points drawn {sym['size'] * PT_MM:.2g} mm across"
    return f"symbol.size {float(v):g} is in points: points drawn {float(v) * PT_MM:.2g} mm across (symbol.size_mm sets millimetres)"


def width_units(sym: dict, kind: str | None) -> str | None:
    """symbol.width and symbol.stroke_width are points, as symbol.size is, or a string with its unit ("0.35 mm"), read into points here. The
    word of the other kind of layer does the same work (an outline's width, a line's stroke_width). -> the note that says how a width was
    read."""
    note = None
    for k in ("width", "stroke_width"):
        v = sym.get(k)
        if isinstance(v, str) and v.strip().lower() not in ("auto", "none"):
            m = _LENGTH.fullmatch(v.lower())
            if not m:
                raise mp.PlanError(f"symbol.{k} '{v}' is not a width: a number in points, or a number with mm or pt (\"0.35 mm\")" + (", or auto" if k == "width" else ""), gc.EXIT_USAGE)
            n = float(m.group(1))
            sym[k] = round(n / PT_MM, 4) if m.group(2) == "mm" else n
            note = f"symbol.{k} {v.strip()}: drawn {sym[k] * PT_MM:.2g} mm wide"
    this, other = ("width", "stroke_width") if kind == "line" else ("stroke_width", "width")
    if kind in ("line", "polygon") and this not in sym and isinstance(sym.get(other), (int, float)) and not isinstance(sym.get(other), bool):
        sym[this] = sym[other]
        note = note or f"symbol.{other} {float(sym[other]):g} is read as symbol.{this} on this layer: {float(sym[other]) * PT_MM:.2g} mm"
    return note


# ------------------------------------------------------------------------------------------------------------- areas
def _on_relief(plan) -> bool:
    import map_raster
    try:
        return bool(map_raster.terrain_wanted(plan.spec or {})[0])
    except Exception:  # noqa: BLE001 - a spec with no terrain to ask about
        return False


def areas(plan, l) -> None:
    """An area layer: a fill with its edge, or an edge alone where the layer names no fill and has no classes."""
    t, ly, sym = plan.tokens, l.spec, l.symbol
    classic = plan.look == "classic"
    outline = l.role == "polygons" and not l.wedge_info and l.cls is None and mp._is_outline(ly) and not classic
    given = ly.get("symbol") or {}
    if outline and mp.water_polygons(l) and not given.get("stroke") and str(given.get("fill", "")).lower() != "none":
        outline = False                            # lakes with no fill are filled in the water colour, solid, and keyed so
        sym["_fill"], sym["opacity"] = t["water"], 1.0
        sym.setdefault("_stroke", waters.water_ink(t) if _on_relief(plan) else t["water"])          # pale water on pale relief is held by its shore
    if outline and waters.ice_polygons(l) and not given.get("stroke") and str(given.get("fill", "")).lower() != "none":
        outline = False                            # glaciers in the brand's navy read as deep lakes, as an outline as a border
        sym["_fill"], sym["opacity"] = map_look.ice(t["water"], 2, map_look.ground_kind(t))[0], 1.0
        sym.setdefault("_stroke", waters.water_ink(t))
    if l.role == "context":
        own = (ly.get("symbol") or {}).get("fill")
        if str(own or "").lower() == "none" or (not own and not mp.water_polygons(l) and mp.data_raster_in(plan.spec)):
            outline = True                         # an ice sheet given as context is not painted over the heights it lies under
    ground = t["water"] if l.role == "context" and mp.water_polygons(l) else t["land"]
    l.fill = None if outline else (sym.get("_fill") or (ground if l.role in ("polygons", "context") else None))
    steps = l.role in mp.AREA_ROLES or bool((ly.get("classification") or {}).get("ordered"))         # ordered classes meet at a light seam, plain areas at a grey line
    ground_like = outline and not classic and ly.get("emphasis") == "background"          # the outlines of all countries under a map of cables are its ground
    l.stroke = sym.get("_stroke") or (t["emphasis"] if outline and not ground_like else t["background"] if steps else t["frame"])
    l.stroke_w_mm = (float(sym["stroke_width"]) * PT_MM if "stroke_width" in sym else limits.get("outline_edge_mm") if outline
                     else limits.get("area_edge_mm") if steps or l.role == "context" else limits.get("polygon_edge_mm"))
    l.fill_opacity = float(sym.get("opacity", 1.0))
    if l.role == "context" and not classic and not given.get("stroke") and mp.named_seas(l):
        l.stroke, l.stroke_w_mm, outline = "none", 0.0, True               # seas given for their names: a line from cape to cape is no shore
        l.fill = sym.get("_fill")
    l.outline = outline
    if not classic:
        mp.quiet_context(plan, l)
    if "stroke_opacity" in sym:
        l.stroke_opacity = float(sym["stroke_opacity"])
    l.stroke_named = "_stroke" in sym and "stroke" in (ly.get("symbol") or {})
    look = map_look.params(plan.look)
    if l.wedge_info and look["wedge_stroke_mm"]:   # sector wedges: one see-through group with a light edge, overlaps not darkened
        if "_stroke" not in sym:
            l.stroke = t["background"]
        if "stroke_width" not in sym:
            l.stroke_w_mm = look["wedge_stroke_mm"]
        if "opacity" not in sym:
            l.group_opacity = look["wedge_opacity"]
    if (l.role == "polygons" and not classic and "opacity" not in sym and not l.wedge_info and not outline
            and (l.cls is not None or "_fill" in sym) and ly.get("emphasis") != "primary"):
        # an area layer that is not a choropleth lets the context show: a see-through fill, its shape carried by an edge in the fill's colour
        l.fill_opacity = sym["opacity"] = map_look.POLYGON_FILL_OPACITY
        l.edge_in_fill = "_stroke" not in sym
        if l.edge_in_fill and l.cls is None and l.fill:
            l.stroke = l.fill
        if "stroke_width" not in sym:
            l.stroke_w_mm = map_look.POLYGON_EDGE_MM
        nested_solid(l)
    elif not classic and getattr(l.cls, "kind", "") == "categorical" and not l.wedge_info:
        inner = classes.nested_categories(l)
        if inner is not None:
            says_nested(l, inner)
    if l.role == "polygons" and l.cls is None:
        mapkey.of_symbol(plan, l)
        _says_unfilled(plan, l, outline)


def says_nested(l, inner: int) -> None:
    """The key says which category is drawn over the others it lies in: where 5G is, LTE is too, and the map shows only 5G."""
    name = str((l.cls.labels or [None] * (inner + 1))[inner] or "")
    if l.legend_block is not None and not l.legend_block.get("note") and name:
        l.legend_block["note"] = f"{name} areas lie within the others and are drawn on top"


def says_blank(l) -> None:
    """The key of a grid with holes in it says what a hole is: a cell nobody lives in, or with too few measurements, is left out of the data, and
    showed as a white cell beside a nearly white lowest class."""
    b = l.legend_block
    if not b or b.get("note") or getattr(l, "cls", None) is None or l.kind != "polygon" or l.gdf is None or not gk.is_grid(l.gdf):
        return
    if any(i.get("nodata") for i in b.get("items") or []) or not gk.cells_missing(l.gdf):
        return
    b["note"] = "Blank cells have no value"


LOWER_IS_BETTER = re.compile(r"\b(latency|ping|jitter|packet loss|response times?|round[- ]trip times?|outage (?:hours|minutes))\b", re.I)


def and_said(note: str | None, words: str) -> str:
    """The key's note with one more thing said after it: one line, so only its first word has a capital."""
    return f"{note}; {words[:1].lower()}{words[1:]}" if note else words


def says_which_way(l) -> None:
    """The key of a measure where less is better says so: on a map of latency beside maps of speed, the dark class was read as the good one."""
    b = l.legend_block
    if not b or getattr(l, "cls", None) is None or getattr(l.cls, "kind", "") == "categorical" or l.palette_kind != "sequential":
        return
    said = " ".join(str(b.get(k) or "") for k in ("title", "note"))
    if LOWER_IS_BETTER.search(said) and "better" not in said.lower():
        b["note"] = and_said(b.get("note"), "Lower is better")


SAMPLES = re.compile(r"^(?:n_?|num_?|number_of_|count_)?(tests?|samples?|observations?|measurements?|readings?|respondents?|responses?)(?:_?(?:n|count|total))?$", re.I)


def says_how_many(l) -> None:
    """The key of a grid of measurements says how much stands behind a cell, from the count its data carries: a cell of one speed test and one of
    five hundred are drawn alike, and nothing on the map said so."""
    b, few = l.legend_block, limits.get("samples_few")
    if not b or getattr(l, "cls", None) is None or l.kind != "polygon" or l.gdf is None or not gk.is_grid(l.gdf):
        return
    got = next(((c, m) for c in l.gdf.columns if (m := SAMPLES.match(str(c))) and c != l.spec.get("value_field") and l.gdf[c].dtype.kind in "iuf"), None)
    said = " ".join(str(b.get(k) or "") for k in ("title", "note")).lower()
    if got is None or not (n := l.gdf[got[0]].dropna()).size:
        return
    word = got[1].group(1).lower().rstrip("s")
    if word in said:
        return
    half, least = int(n.median()), int(n.min())
    words = f"Half of the cells rest on {half} {word}{'' if half == 1 else 's'} or fewer" if 1 <= half < few else f"At least {least:,} {word}s in each cell" if least >= 2 else ""
    if words:
        b["note"] = and_said(b.get("note"), words)


def nested_solid(l) -> None:
    """Categories that lie one inside another (5G inside LTE) are drawn nearly solid with a thin edge, the inner one last: see-through over
    each other they read muddy, unlike either swatch, and every piece's edge out-shouts the fills. Not on an atlas page with shared
    categories, where one page would draw them solid and the next see-through."""
    if getattr(l.cls, "kind", "") != "categorical" or "opacity" in (l.spec.get("symbol") or {}) or (l.spec.get("classification") or {}).get("keep_absent"):
        return
    inner = classes.nested_categories(l)
    if inner is None or not l.edge_in_fill:
        return
    thin = limits.get("nested_edge_mm")
    l.fill_opacity = l.symbol["opacity"] = SOLID_FROM
    l.stroke_w_mm = min(float(l.stroke_w_mm or thin), thin)
    at = np.asarray(l.cls.assigned)
    order = np.argsort(at == inner, kind="stable")
    l.gdf = l.gdf.iloc[order].reset_index(drop=True)
    l.cls.assigned = at[order]
    says_nested(l, inner)
    l.notes.append("its categories lie one inside another, so they are drawn nearly solid with a thin edge (not see-through), the inner on top")


def _says_unfilled(plan, l, outline: bool) -> None:
    """MAP-CART-043: areas that show only their edges, and what would shade them."""
    ly, t = l.spec, plan.tokens
    plain = "_fill" not in l.symbol and not l.wedge_info and l.fill in (None, t["land"])
    asked = str((ly.get("symbol") or {}).get("fill", "")).lower() == "none"       # 5.29.0 (first pass 67-36): outlines were asked for
    if (plain or outline) and not asked and ly.get("emphasis") == "primary" and not l.symbol.get("_fill"):
        plan.findings.append({"id": "MAP-CART-043", "severity": "WARN", "layer": l.id,
                              "message": f"layer '{l.id}' is the primary layer but has no fill, so it is drawn as an outline (or in the "
                                         "land's colour) and only its edge shows; give it symbol.fill (a @brand colour) so the area reads"})
    elif plain and not outline:
        cat = classes.categorical_candidate(l.gdf)
        if cat:
            plan.findings.append({"id": "MAP-CART-043", "severity": "INFO", "layer": l.id, "detail": {"field": cat},
                                  "message": f"layer '{l.id}': role polygons with no fill draws each area in the land's colour, so only its "
                                             f"edges show; to tell the areas apart by '{cat}', use role: choropleth with value_field: {cat} "
                                             "and classification: {method: categorical}"})


# ------------------------------------------------------------------------------------------------------------- lines
def lines(plan, l) -> None:
    """A line layer: colour, width, casing and strength. A context line that names no colour is a quiet neutral, never the emphasis colour."""
    t, sym, look = plan.tokens, l.symbol, map_look.params(plan.look)
    quiet = l.role == "context" and plan.look != "classic"
    l.stroke = sym.get("_color") or (class_colours.neutral(t, limits.get("context_line_neutral")) if quiet else t["emphasis"])
    if str(sym.get("width", "")).lower() == "auto":
        l.stroke_w_mm, note = auto_line_width(plan, l)
        l.notes.append(note)
    elif "width" in sym:
        l.stroke_w_mm = float(sym["width"]) * PT_MM
    else:
        l.stroke_w_mm = limits.get("context_line_mm") if quiet else look["line_width_mm"] * float(plan.tpl.get("_line_scale", 1.0)) * _beside_areas(plan, l)
    sym["_width_mm"] = l.stroke_w_mm
    # opacity draws the layer as one see-through group (a crossing of two lines of one class does not darken); stroke_opacity is each stroke's
    if "opacity" in sym:
        l.group_opacity = max(0.0, min(1.0, float(sym["opacity"])))
    if "stroke_opacity" in sym:
        l.stroke_opacity = max(0.0, min(1.0, float(sym["stroke_opacity"])))
    if look["casing_extra_mm"] and l.role not in ("context", "contour") and sym.get("casing", True) is not False:
        l.casing = {"color": t[look["casing_color"]], "extra_mm": look["casing_extra_mm"], "opacity": look["casing_opacity"]}
    if l.legend_block is None and l.role != "context":
        mapkey.of_symbol(plan, l)


def _beside_areas(plan, l) -> float:
    """The part of its width a line layer keeps that says where something runs, on a map whose areas carry the values: power lines at full width lay
    heavier than the slopes the page was about. Lines with values of their own, and lines the MapSpec makes the subject, keep all of it."""
    if plan.look == "classic" or l.value_field or l.spec.get("highlight") or l.spec.get("emphasis") == "primary":
        return 1.0
    valued = any(x is not l and x.kind == "polygon" and x.role in mp.AREA_ROLES and x.value_field for x in plan.layers)
    return limits.get("line_beside_areas_share") if valued else 1.0


def auto_line_width(plan, l) -> tuple[float, str]:
    """`symbol.width: auto` for a dense line network: a share of the median gap on the sheet from a line's middle to the nearest line it does
    not touch, between the least width (a template read from across a room raises it) and the most. -> (width mm, the note)."""
    import shapely
    share, most = limits.get("auto_line_share"), limits.get("auto_line_max_mm")
    least = max(limits.get("auto_line_min_mm"), float(plan.tpl.get("line_min_mm") or 0.0))
    try:
        fr = symbols.sheet_frame(plan)
        g = np.asarray(l.gdf.geometry.values, dtype=object)
        g = g[~shapely.is_missing(g) & ~shapely.is_empty(g)]
        g = shapely.get_parts(g)                  # a layer dissolved by class is measured by its parts
        if len(g) > 20000:
            g = g[np.random.default_rng(0).choice(len(g), 20000, replace=False)]
        # a parallel street or sidewalk counts, not the lines met at the ends, so long features and side-by-side ways are measured as the eye
        # sees them; a line with no neighbour within reach counts that far
        tree = shapely.STRtree(g)
        idx = np.arange(len(g))
        if len(g) > 5000:
            idx = np.sort(np.random.default_rng(1).choice(len(g), 5000, replace=False))
        mids = shapely.line_interpolate_point(g[idx], 0.5, normalized=True)
        reach = limits.get("auto_line_reach_mm") / fr.scale
        a, b = tree.query(mids, predicate="dwithin", distance=reach)
        src = idx[a]
        keep = (b != src) & ~shapely.intersects(g[src], g[b])
        near = np.full(len(idx), reach)
        if keep.any():
            dd = shapely.distance(mids[a[keep]], g[b[keep]])
            np.minimum.at(near, a[keep], dd)
        gap_mm = float(np.median(near)) * fr.scale
    except Exception as ex:  # noqa: BLE001 - the default width is used when the spacing cannot be measured
        w = float(plan.tpl.get("line_min_mm") or 0.35)
        return w, f"symbol.width auto: the spacing could not be measured ({type(ex).__name__}); {w:.2f} mm"
    w = round(min(most, max(least, gap_mm * share)), 3)
    return w, f"symbol.width auto: {w:.2f} mm ({share:g} of the {gap_mm:.2f} mm between neighbouring lines on the sheet, {least:g} to {most:g} mm)"


def _class_key(s) -> str:
    s = str(s).lower().replace("–", "-").replace("—", "-").replace(" to ", "-")
    s = re.sub(r"\b(min|mins|minutes|minute|km|mi|miles|m)\b", "", s)
    return re.sub(r"\s+", "", s).strip(".,;:")


def named_class_emphasis(plan, l) -> None:
    """When the message, a callout or a story beat names one class of a classed line layer ("15+ minutes"), that class is drawn wider, on top
    and at full strength; the others step back a tier."""
    if getattr(l, "kind", None) != "line" or l.cls is None or l.symbol.get("_widths") or not getattr(l, "colors", None):
        return
    if (l.spec.get("emphasis") or {}) == "none" or l.spec.get("named_class") is False:
        return
    spec = plan.spec or {}
    texts = [str(spec.get("message") or "")]
    texts += [str(it.get("text") or "") + " " + str(it.get("figure") or "") for it in ((spec.get("elements") or {}).get("callouts") or {}).get("items") or []]
    texts += [str(b.get("say") or "") for b in ((spec.get("story") or {}).get("beats") or []) if isinstance(b, dict)]
    blob = _class_key(" ".join(texts))
    labels = list(getattr(l.cls, "categories", None) or []) or list(l.cls.labels)
    hits = [i for i, lab in enumerate(labels) if len(_class_key(lab)) >= 2 and _class_key(lab) in blob]
    shown = list(l.cls.labels)
    hits += [i for i, lab in enumerate(shown) if i not in hits and len(_class_key(lab)) >= 2 and _class_key(lab) in blob]
    if len(hits) != 1:
        return
    ci = hits[0]
    w = float(l.stroke_w_mm or 0.35)
    l.symbol["_named_class"] = ci
    l.symbol["_emph_widths"] = [round(w * (NAMED_WIDER if i == ci else 1.0), 3) for i in range(l.cls.k)]
    l.symbol["_emph_opacity"] = [1.0 if i == ci else OTHERS_STRENGTH for i in range(l.cls.k)]
    l.notes.append(f"the class the message names ({shown[ci]}) is drawn {NAMED_WIDER:g} times wider, on top; the others at {OTHERS_STRENGTH:.0%}")


# ------------------------------------------------------------------------------------------------------------- points
def points(plan, l) -> None:
    """A point layer: its colour (color or fill), its casing (stroke), its size, and hollow rings for fill: none."""
    t, sym, look = plan.tokens, l.symbol, map_look.params(plan.look)
    sized = l.role == "proportional"
    l.fill = sym.get("_color") or sym.get("_fill") or class_colours.distinct_point_fill(plan, l, t)
    if str(sym.get("fill", "")).lower() == "none" and str(sym.get("shape", "")).lower() != "none":
        l.hollow = True                            # a ring in the stroke colour, else the layer's, with a light casing
        l.fill = sym.get("_stroke") or sym.get("_color") or t["emphasis"]
        wide = float(sym.get("stroke_width") or 0)
        sym["_ring_mm"] = wide * PT_MM if wide > 0 else limits.get("hollow_ring_mm")
        for k in ("stroke", "_stroke", "stroke_width"):
            sym.pop(k, None)
    if "opacity" in sym:
        l.group_opacity = max(0.0, min(1.0, float(sym["opacity"])))
    bare = str(sym.get("stroke", "")).lower() == "none" or ("stroke_width" in sym and float(sym["stroke_width"] or 0) <= 0)
    l.stroke = "none" if bare else (sym.get("_stroke") or t["background"])
    if bare:
        sym["_stroke_mm"] = 0.0
    else:
        sym["_stroke_mm"] = float(sym["stroke_width"]) * PT_MM if "stroke_width" in sym else look["proportional_stroke_mm"] if sized else look["point_stroke_mm"]
    if sized:
        if not l.value_field:
            raise mp.PlanError(f"layer '{l.id}': proportional symbols need value_field", gc.EXIT_USAGE)
        if "max_size" not in (l.spec.get("symbol") or {}):
            import prop_scale                      # the largest symbol is scaled to the frame on a wide map and on one of a few symbols
            most = prop_scale.default_max_size(plan, len(l.gdf) if l.gdf is not None else None)
            if most is not None:
                sym["max_size"] = most
                l.notes.append(f"layer '{l.id}': the largest symbol is {most:g} pt across, scaled to the frame (symbol.max_size sets it)")
        return
    d = point_size(plan, l, look)
    if d:
        sym["_size_mm"] = d
    if str(sym.get("shape", "")).lower() == "none":       # a label-only layer: no symbol, no key; its labels are placed as usual
        l.legend_block = None
        sym["_size_mm"] = 0.0
    elif l.legend_block is None:
        mapkey.of_symbol(plan, l)


def point_size(plan, l, look: dict) -> float | None:
    """A point layer's symbol diameter in mm: symbol.size when given, else by the number of points, down the look's sizes until few enough
    of them touch, and past the smallest of those until the dots leave most of the frame clear (a hundred thousand dots of the smallest
    size bury what they lie on). None under the classic look, whose sizes the renderer keeps."""
    sym = l.symbol
    if plan.look == "classic":
        return None
    if "size" in sym:
        return float(sym["size"]) * PT_MM
    d = map_look.point_size_mm(plan.look, len(l.gdf))
    if d is None:
        return None
    scale = float(plan.tpl.get("_point_scale", 1.0))
    d = round(d * scale, 3)
    try:
        x0, y0, x1, y1 = plan.extent
        m = plan.tpl.get("map") or {}
        w, h = float(m.get("w") or 0), float(m.get("h") or 0)
        mm = min(w / max(x1 - x0, 1e-9), h / max(y1 - y0, 1e-9))
        pts = l.gdf.geometry.representative_point() if l.kind != "point" else l.gdf.geometry
        xy = np.column_stack([pts.x.to_numpy(), pts.y.to_numpy()]) * mm if mm > 0 else None
    except Exception:  # noqa: BLE001 - a multipoint layer or an unusual template: the count rule alone
        return d
    if xy is None or len(xy) < 2 or not np.isfinite(xy).all():
        return d
    first, share = d, map_look.overlap_share(xy, d)
    touched, steps = share, 0
    while share > map_look.POINT_OVERLAP_SHARE:
        smaller = round(map_look.smaller_point(plan.look, d / scale) * scale, 3)
        if smaller >= d - 1e-9 or len(xy) <= FEW and smaller < FEW_MIN_MM:      # sixty stations shrunk until no two touched could not be found on their lines
            break
        d, steps = smaller, steps + 1
        share = map_look.overlap_share(xy, d)
    if steps:
        l.notes.append(f"points drawn at {d:g} mm, {'one size' if steps == 1 else f'{steps} sizes'} down from {first:g} mm: {touched:.0%} of them would touch a neighbour")
    in_frame = int(((xy[:, 0] >= x0 * mm) & (xy[:, 0] <= x1 * mm) & (xy[:, 1] >= y0 * mm) & (xy[:, 1] <= y1 * mm)).sum())
    most = limits.get("point_ink_share_max") * w * h
    if in_frame and in_frame * np.pi / 4 * d * d > most:
        fits = max(limits.get("point_min_mm"), round(float(np.sqrt(most / (in_frame * np.pi / 4))), 2))
        if fits < d:
            l.notes.append(f"points drawn at {fits:g} mm, not {d:g}: {in_frame:,} of them would cover the map")
            d, steps = fits, steps + 1
            share = map_look.overlap_share(xy, d)
    if steps and "opacity" not in sym and getattr(l, "group_opacity", 1.0) >= 1:
        l.group_opacity = l.crowded_at = map_look.POINT_OVERLAP_OPACITY      # the stepped-down points as one see-through group
    sym["_overlap"] = round(float(share), 4)       # what MAP-CART-029 reads
    return d


# ------------------------------------------------------------------------------------------------------------- the highlight
def highlight(plan, l):
    """What a `highlight:` holds at full strength and how the rest is drawn, left on the layer. -> the mask the key is split by, or None."""
    hl = l.spec.get("highlight")
    if hl == "auto":
        hl = _implied(plan, l)
    if not hl or l.kind not in ("polygon", "line", "point") or l.role == "context":
        return None
    m, what = map_emphasis.highlight_mask(l, hl)
    if not m.any():
        plan.findings.append({"id": "MAP-CART-036", "severity": "WARN", "layer": l.id, "detail": dict(hl),
                              "message": f"layer '{l.id}': highlight {what} matches no feature; the layer is drawn as usual"})
        return None
    if m.all():
        plan.notes.append(f"layer '{l.id}': highlight {what} matches every feature; nothing is dimmed")
        return None
    l.highlight, l.highlight_rest = m, highlight_rest(hl)
    said = f"{int(m.sum())} of {len(m)} feature(s) highlighted ({what})"
    if l.kind == "polygon" and l.cls is not None and l.role in mp.AREA_ROLES and hl.get("rest") is None and hl.get("rest_opacity") is None:
        # on a classed map every area keeps its class colour, or one class is drawn in two; the highlighted ones are lifted with an outline
        l.highlight_rest = {"dim": False, "opacity": 1.0, "keep": True}
        plan.notes.append(f"layer '{l.id}': {said} with an outline; every area keeps its class colour")
        return None
    rest = l.highlight_rest
    if not rest.get("neutral") and l.cls is not None and getattr(l.cls, "kind", None) == "numeric" and hl.get("rest_opacity") is None:
        rest["opacity"] = max(rest["opacity"], map_look.HIGHLIGHT_REST_CLASSED_OPACITY)      # the class steps stay apart
    elif not rest.get("neutral") and l.cls is not None and l.cls.k > 2 and hl.get("rest_opacity") is None and hl.get("rest") is None:
        rest.update(dim=False, opacity=max(rest["opacity"], map_look.HIGHLIGHT_REST_CLASSED_OPACITY))      # two or more kinds in the rest: each keeps a colour the key can show
    plan.notes.append(f"layer '{l.id}': {said}; the rest " + ("in the brand's greys" if rest.get("neutral") else "desaturated" if rest["dim"] else "faded")
                      + f" at {rest['opacity']:.0%}")
    return m


def _implied(plan, l) -> dict | None:
    """highlight: auto: the part of the layer the message is about (named values, the top N, one end of the classes), or nothing."""
    sg = map_emphasis.suggest_highlight(plan.spec.get("message"), l, plan.spec.get("region"))
    gr = None if sg else map_emphasis.gradient(l)
    plan.notes.append(f"layer '{l.id}': highlight auto: " + (f"{sg['why']}, so highlight: {sg['highlight']}" if sg else
                      (f"the classes already rise toward the {gr['toward']} across the frame (R² {gr['r2']}), so the ramp carries the message "
                       "and no highlight is drawn" if gr else
                       "the message names no value, top N or end of this layer's values, so it is drawn at one strength")))
    return sg["highlight"] if sg else None


def highlight_rest(hl: dict) -> dict:
    """How the rest of a highlighted layer is drawn: rest: dim (the default: desaturated and see-through) or fade (see-through, its own
    colours), at rest_opacity (default map_look.HIGHLIGHT_REST_OPACITY)."""
    op = hl.get("rest_opacity")
    if str(hl.get("rest") or "") == "neutral":
        # the rest in the brand's own greys, solid, so the highlighted features are the only colour on the layer
        return {"dim": False, "neutral": True, "opacity": 1.0 if op is None else max(0.05, min(1.0, float(op)))}
    op = map_look.HIGHLIGHT_REST_OPACITY if op is None else max(0.05, min(0.95, float(op)))
    return {"dim": str(hl.get("rest") or "dim") != "fade", "opacity": op}
