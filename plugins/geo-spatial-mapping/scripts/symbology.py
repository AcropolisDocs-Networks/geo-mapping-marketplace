"""symbology: the classed-layer extras of the remaining legend types (gap P1-11, M15), applied after a layer's classes and colours are set.

    graduated line widths   a lines layer classed by a value (`classification:` on `value_field`) with `symbol: {graduated: true}` is drawn in
                            one colour, each class a wider line; `symbol.widths_mm: [0.3, 0.7, 1.2, 1.8]` sets the widths (one per class,
                            increasing). The legend shows a line sample of each width. MAP-CART-019 reads the widths back from the SVG.
    patterns                `classification.patterns: auto | true | false | [names]` on a classed area layer: hatch fills over the class colours
                            (patterns.py). `auto` hatches only when MAP-A11Y-001 would find two classes too close.
    line swatches           a classed lines layer's legend shows line samples in the class colours, not boxes (`legend.swatch: rect` keeps boxes).
    nested circles          `legend: {nested: true}` on a proportional layer draws the size key as nested circles with leader lines.

Called once per layer from map_plan.style_layer; changes the layer plan in place and never reads data the plan does not already hold.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))

GRAD_MIN_MM, GRAD_MAX_MM, GRAD_STEP_MM = 0.3, 1.8, 0.45      # default graduated widths: from 0.3 mm in steps of 0.45 mm, at most 1.8 mm
GRAD_MIN_STEP_MM = 0.25                                      # MAP-CART-019: neighbouring widths closer than this read as one
GRAD_THINNEST_MM = 0.2


SEQ_LINE_LOW, SEQ_LINE_HIGH = 0.7, 2.2      # 5.25.14: a sequential classed line layer's widths, as multiples of its own width (fallback)
SEQ_LINE_SHARE = 0.75                        # 5.25.14: ... else the look's graduated widths at this share (a width of 0.9 pt gave 0.2 to 0.7 mm)


def seq_line_steps(k: int) -> list[float]:
    """k rising width factors from SEQ_LINE_LOW to SEQ_LINE_HIGH times the layer's width (one class: its own width)."""
    if k <= 1:
        return [1.0]
    return [SEQ_LINE_LOW + (SEQ_LINE_HIGH - SEQ_LINE_LOW) * i / (k - 1) for i in range(k)]


def graduated_widths(k: int, given=None, look: str = "classic") -> list[float]:
    """k increasing widths in mm: symbol.widths_mm as given, else the look's range (map_look: classic 0.3 to 1.8 mm, auto 0.5 to 2.2 mm)."""
    if given:
        w = [float(x) for x in given]
        if len(w) != k:
            raise ValueError(f"symbol.widths_mm has {len(w)} widths but there are {k} classes")
        # 5.19.1 (run day 2, item 6): a rank (Natural Earth scalerank: 0 is the largest river) is drawn widest at its lowest class, so the
        # widths may also fall steadily; they still have to change at every class
        if not (all(b > a for a, b in zip(w, w[1:])) or all(b < a for a, b in zip(w, w[1:]))):
            raise ValueError("symbol.widths_mm must rise (or fall) steadily from the lowest class to the highest")
        return w
    import map_look
    lo_, hi_, st_ = map_look.params(look)["grad"]
    # 5.23.0 (cold reads of the golden network flow and flow tree: "the five width classes are hard to tell apart, especially 6.0-8.0 versus
    # 8.0-9.5"): the step is never squeezed below the look's own step to fit its top width (five classes got 0.425 mm steps), and each
    # width is at least GRAD_CLEAR_RATIO times the one below, so neighbouring classes read apart by eye; the top may pass the look's top
    out = [float(lo_)]
    for _i in range(1, k):
        out.append(max(out[-1] + st_, out[-1] * GRAD_CLEAR_RATIO))
    return [round(w, 3) for w in out]


GRAD_POINT_PT, GRAD_POINT_STEP_PT = (4.0, 18.0), 3.5      # 5.27.0: points sized by class: from 4 pt in steps of 3.5 pt, at most 18 pt


def graduated_sizes(k: int, given=None) -> list[float]:
    """k point sizes in points, one per class: symbol.sizes as given, else GRAD_POINT_PT's range, rising."""
    if given:
        if len(given) != k:
            raise ValueError(f"symbol.sizes has {len(given)} sizes but there are {k} classes")
        return [float(x) for x in given]
    lo, hi = GRAD_POINT_PT
    step = min(GRAD_POINT_STEP_PT, (hi - lo) / max(1, k - 1))
    return [round(lo + step * i, 2) for i in range(k)]


GRAD_CLEAR_RATIO = 1.3          # 5.23.0: each graduated width at least this much wider than the class below


CLASS_DASHES = ("", "1.6 0.8", "0.3 0.7", "2.4 0.7 0.3 0.7", "3.2 1.4", "0.8 0.8")     # 1.4.0: solid, dashed, dotted, dash-dot, long, short


def after_classes(plan, l) -> None:
    import map_plan as mp
    t, ly = plan.tokens, l.spec
    sym = l.symbol or {}
    lgc = ly.get("legend") or {}
    # ---- 5.27.0 (first pass 23-20): points sized by class. A classed point layer had one size, and role proportional scales the area by the
    # raw value (a magnitude 6 circle 83 percent as wide as the 8.8), so magnitude by size took three filtered copies of the file
    if l.kind == "point" and l.cls is not None and l.role not in ("proportional", "charts") and (sym.get("sizes") or sym.get("graduated")):
        try:
            sizes = graduated_sizes(l.cls.k, sym.get("sizes"))
        except ValueError as ex:
            raise mp.PlanError(f"layer '{l.id}': {ex}", 2)
        mm = sym["_class_sizes_mm"] = [round(s * mp.PT_MM, 3) for s in sizes]
        if l.legend_block and l.legend_block.get("kind") == "points":          # a status map's key (one shape a class) already holds its symbols
            l.legend_block = {**l.legend_block, "items": [{**it, "size_mm": mm[i] if i < len(mm) else min(mm)} for i, it in enumerate(l.legend_block["items"])]}
        l.notes.append(f"points sized by class: {', '.join(f'{s:g}' for s in sizes)} pt for the {l.cls.k} classes of {l.value_field}")
    # ---- graduated line widths
    if l.kind == "line" and l.cls is not None and getattr(l.cls, "kind", "") == "numeric" and sym.get("graduated"):
        try:
            widths = graduated_widths(l.cls.k, sym.get("widths_mm"), getattr(plan, "look", "classic"))
        except ValueError as ex:
            raise mp.PlanError(f"layer '{l.id}': {ex}", 2)
        col = sym.get("_color") or t["emphasis"]
        l.colors = [col] * l.cls.k
        l.palette_kind = "graduated"
        sym["_widths"] = widths
        items = [{"label": lab, "stroke": col, "width_mm": w, "count": n} for lab, w, n in zip(l.cls.labels, widths, l.cls.counts, strict=True)]
        if l.cls.nodata:
            items.append({"label": "No data", "stroke": t["no_data"], "width_mm": min(widths), "nodata": True, "count": l.cls.nodata})
        l.legend_block = {"layer": l.id, "title": l.title, "kind": "lines", "items": items, "graduated": True, "note": lgc.get("note")}
        l.notes.append(f"graduated line widths {', '.join(f'{w:g}' for w in widths)} mm for the {l.cls.k} classes of {l.value_field}, in one colour")
        plan.palette_reports.pop(l.id, None)
    # ---- 5.25.11 (run 17, item 51 issue bk): streets by road group (map_plan.road_hierarchy), each group its own width and shade
    elif l.kind == "line" and l.cls is not None and sym.get("_road_widths") and len(sym["_road_widths"]) == l.cls.k:
        sym["_widths"] = [float(w) for w in sym["_road_widths"]]
        if l.legend_block and l.legend_block.get("kind") in ("classes", "categories"):
            l.legend_block = {**l.legend_block, "kind": "lines", "classed": l.legend_block["kind"],
                              "items": [{"label": it["label"], "stroke": it["fill"], "width_mm": sym["_widths"][min(i, l.cls.k - 1)],
                                         **({"nodata": True} if it.get("nodata") else {})} for i, it in enumerate(l.legend_block["items"])]}
    # ---- 5.25.14 (run 21, item 63): a classed numeric line layer in a sequential ramp also rises in width, class by class (graders on
    # every read: "four shades of one blue-violet at the same width read as two levels"); colour and width tell the classes apart
    # together. symbol.graduated: false keeps one width; the classic look keeps its single width
    elif (l.kind == "line" and l.cls is not None and getattr(l.cls, "kind", "") == "numeric" and sym.get("graduated") is None
          and str(getattr(l, "palette_kind", "") or "") == "sequential" and getattr(plan, "look", "classic") != "classic"
          and l.role != "context" and l.legend_block and l.legend_block.get("kind") == "classes" and lgc.get("swatch") != "rect"):
        try:                                  # the look's graduated range, three quarters as heavy, since the colours step as well
            widths = [round(w_ * SEQ_LINE_SHARE, 2) for w_ in graduated_widths(l.cls.k, None, getattr(plan, "look", "classic"))]
        except ValueError:
            base = max(0.3, float(l.stroke_w_mm or 0.5))
            widths = [round(base * f, 2) for f in seq_line_steps(l.cls.k)]
        sym["_widths"] = widths
        l.legend_block = {**l.legend_block, "kind": "lines", "classed": l.legend_block["kind"],
                          "items": [{"label": it["label"], "stroke": it["fill"], "width_mm": widths[min(i, l.cls.k - 1)] if not it.get("nodata") else widths[0],
                                     **({"nodata": True} if it.get("nodata") else {})} for i, it in enumerate(l.legend_block["items"])]}
        l.notes.append(f"line widths {', '.join(f'{w:g}' for w in widths)} mm rise with the {l.cls.k} classes of {l.value_field}, with the colours")
    # ---- line swatches for any other classed lines layer
    elif l.kind == "line" and l.legend_block and l.legend_block.get("kind") in ("classes", "categories") and lgc.get("swatch") != "rect":
        w = max(0.5, float(l.stroke_w_mm or 0.5))
        l.legend_block = {**l.legend_block, "kind": "lines", "classed": l.legend_block["kind"],
                          "items": [{"label": it["label"], "stroke": it["fill"], "width_mm": w, **({"nodata": True} if it.get("nodata") else {})}
                                    for it in l.legend_block["items"]]}
    # ---- 5.22.0 (run day 3, item 7; run day 8, items 22, 24): a classed point layer is keyed with its own symbol (a dot for round dots,
    # its class shapes when it has them), not with the square swatches of an area layer
    if l.kind == "point" and l.role != "proportional":
        point_keys(l, sym)
    # ---- 1.4.0 (R2-TREAT): a pack that tells categories apart by pattern as well as tint (blueprint, monochrome)
    c = ly.get("classification") or {}
    import pack_rules                         # 5.23.0 (map-types spec 4): cartogram classes and chart parts patterned under ink and sketch too
    if pack_rules.wants_patterns(plan, l) and l.cls is not None and l.role != "context":
        if l.kind == "line" and l.legend_block and l.legend_block.get("kind") == "lines" and not sym.get("_widths"):
            dashes = [CLASS_DASHES[i % len(CLASS_DASHES)] for i in range(l.cls.k)]
            sym["_class_dash"] = dashes
            its = [({**it, "dash": dashes[i]} if (i < len(dashes) and dashes[i] and not it.get("nodata")) else it)
                   for i, it in enumerate(l.legend_block["items"])]
            l.legend_block = {**l.legend_block, "items": its}
            l.notes.append("classes told apart by dash pattern as well as colour (the style pack's category patterns)")
        elif l.kind == "polygon" and c.get("patterns") is None:
            c = {**c, "patterns": "on"}
    # ---- patterns on a classed area layer (a bivariate layer sets its own in bivariate.style)
    if l.kind == "polygon" and l.cls is not None and l.palette_kind != "bivariate" and c.get("patterns") not in (None, False):
        import a11y_lint
        import patterns as pt
        try:
            pats, note = pt.resolve(c.get("patterns"), l.cls.k, a11y_lint.weak_pairs(l.colors, l.palette_kind))
        except pt.PatternError as ex:
            raise mp.PlanError(f"layer '{l.id}': classification.patterns: {ex}", 2)
        if pats:
            sym["_patterns"] = pats
            l.notes.append(note)
            if l.legend_block and l.legend_block.get("kind") in ("classes", "categories"):
                its = list(l.legend_block["items"])
                for i, it in enumerate(its):
                    if not it.get("nodata") and i < len(pats):
                        its[i] = {**it, "pattern": pats[i]}
                l.legend_block = {**l.legend_block, "items": its}
    # ---- 5.24.3 (run 11, item 32.8): a hatch over a single-symbol area layer (flood zones): `symbol.pattern: hatch` (or the
    # `texture: {pattern: hatch}` a session reached for) was read nowhere, and the zones drew as outlines that read as creeks
    tex = ly.get("texture") if isinstance(ly.get("texture"), dict) else {}
    one = (ly.get("symbol") or {}).get("pattern") or tex.get("pattern")
    if one and l.kind == "polygon" and l.cls is None and str(one) != "none":
        import patterns as pt
        try:
            sym["_one_pattern"] = pt.check(str(one))
        except pt.PatternError as ex:
            raise mp.PlanError(f"layer '{l.id}': symbol.pattern: {ex}", 2)
        if l.legend_block and l.legend_block.get("items"):
            l.legend_block = {**l.legend_block, "items": [{**it, "pattern": sym["_one_pattern"]} for it in l.legend_block["items"]]}
        l.notes.append(f"a {one} pattern over the layer's fill (symbol.pattern)")
    l.symbol = sym


def point_keys(l, sym: dict) -> None:
    """5.22.0: the rows of a classed point layer's key carry the symbol the map draws (`shape`, `size_mm`), so the print and the page draw
    each class as that symbol in its colour; the block keeps its kind (classes or categories), its counts and its No data row."""
    import legend as lg
    blk = l.legend_block
    if not isinstance(blk, dict) or blk.get("kind") not in ("classes", "categories") or blk.get("swatch"):
        return
    shape = str(sym.get("shape") or "circle").lower()
    if shape == "none" or shape not in lg.SHAPES:
        return
    size = float(sym.get("_size_mm") or float(sym.get("size", 3)) * 0.35)
    mm = sym.get("_class_sizes_mm")
    shapes = list(getattr(l, "class_shapes", None) or [])
    items = []
    for i, it in enumerate(blk.get("items") or []):
        shp = shapes[i] if (i < len(shapes) and not it.get("nodata")) else shape
        items.append({**it, "shape": shp, "size_mm": size if not mm else mm[i] if i < len(mm) else min(mm)})
    l.legend_block = {**blk, "items": items, "point_keys": True}


TRAILING_PREPOSITION = (" by", " of", " in", " for", " with", " from", " to", " at", " on")


def other_label(label: str) -> str:
    """The key of what a highlight holds back: "Other cell sites". 5.25.15 (run 22, item 65): a title that ends in a preposition ("Most
    licenses won by") read "Other most licenses won by"; there the row is "All others"."""
    s = str(label).strip()
    if s.lower().endswith(TRAILING_PREPOSITION):
        return "All others"
    return "Other " + (s if s.isupper() else s[:1].lower() + s[1:])


def rest_key(l, m, tokens: dict, hl: dict | None = None) -> bool:
    """5.22.0 (run day 8, item 22): a one-symbol layer drawn in two strengths by a `highlight:` (the nearest hospitals at full colour, the
    rest dimmed) is keyed in both: the layer's row for the highlighted features and a second row, in the dimmed colour, for the rest
    (`highlight.rest_label` names it, else "Other <label>"). Returns True when the row was added."""
    blk = l.legend_block
    if l.cls is not None or not isinstance(blk, dict) or blk.get("kind") not in ("points", "lines", "polygons"):
        return False
    items = list(blk.get("items") or [])
    if len(items) != 1 or m is None or not (0 < int(sum(bool(x) for x in m)) < len(m)):
        return False
    import map_look
    hl = hl or {}
    rest = (getattr(l, "highlight_rest", None) or {})
    if rest.get("keep"):
        return False
    it = dict(items[0])
    if hl.get("label"):
        it["label"] = str(hl["label"])
    label = str(items[0].get("label") or l.title or l.id)
    other = dict(items[0])
    other["label"] = str(hl.get("rest_label") or other_label(label))
    other["rest"] = True
    other["opacity"] = round(float(other.get("opacity", 1.0)) * float(rest.get("opacity", map_look.HIGHLIGHT_REST_OPACITY)), 3)
    if rest.get("neutral"):
        import map_plan as mp
        for key in ("fill", "stroke", "color"):
            if isinstance(other.get(key), str) and other[key].startswith("#"):
                other[key] = mp.neutral_rest_color(tokens or {}, 0)
    elif rest.get("dim", True):
        for key in ("fill", "stroke", "color"):
            if isinstance(other.get(key), str) and other[key].startswith("#") and len(other[key]) == 7:
                other[key] = map_look.dim(other[key])
    l.legend_block = {**blk, "items": [it, other], "rest_row": True}
    return True
