"""symbology: the classed-layer extras of the remaining legend types (gap P1-11, M15), applied after a layer's classes and colours are set.

    graduated line widths   a lines layer classed by a value (`classification:` on `value_field`) with `symbol: {graduated: true}` is drawn in
                            one colour, each class a wider line; `symbol.widths_mm: [0.3, 0.7, 1.2, 1.8]` sets the widths (one per class,
                            increasing). MAP-CART-019 reads the widths back from the SVG.
    patterns                `classification.patterns: auto | true | false | [names]` on a classed area layer: hatch fills over the class colours
                            (patterns.py). `auto` hatches only when MAP-A11Y-001 would find two classes too close.
    nested circles          `legend: {nested: true}` on a proportional layer draws the size key as nested circles with leader lines.

How the key shows them is read from the marks (display.key). Called once per layer from display.layer_style.settle; changes the layer plan in place and never reads data the plan does not already hold.
"""
from __future__ import annotations

import re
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


def far_is_less(l) -> bool:
    """Whether a line layer's value is how far each line is from something (the minutes on foot to a station), written by network_nearest: the nearest lines
    are what the map is about, and a width that rises with the distance drew the farthest streets as its heaviest."""
    made = [p for p in (getattr(l, "ops_provenance", None) or []) if isinstance(p, dict)] or [o for o in (getattr(l, "spec", None) or {}).get("ops") or [] if isinstance(o, dict)]
    return any(p.get("op") == "network_nearest" for p in made) and bool(re.search(FAR_FIELD, str(l.value_field or ""), re.I))


FAR_FIELD = r"(^|_)(min(utes)?|mins|dist(ance)?|m|km|mi|miles|metres|meters|time|walk)(_|$)"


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
        sym["_class_sizes_mm"] = [round(s * mp.PT_MM, 3) for s in sizes]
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
        l.notes.append(f"graduated line widths {', '.join(f'{w:g}' for w in widths)} mm for the {l.cls.k} classes of {l.value_field}, in one colour")
        plan.palette_reports.pop(l.id, None)
    # ---- streets by road group (display.roads), each group its own width and shade
    elif l.kind == "line" and l.cls is not None and sym.get("_road_widths") and len(sym["_road_widths"]) == l.cls.k:
        sym["_widths"] = [float(w) for w in sym["_road_widths"]]
    # ---- 5.25.14 (run 21, item 63): a classed numeric line layer in a sequential ramp also rises in width, class by class (graders on
    # every read: "four shades of one blue-violet at the same width read as two levels"); colour and width tell the classes apart
    # together. symbol.graduated: false keeps one width; the classic look keeps its single width
    elif (l.kind == "line" and l.cls is not None and getattr(l.cls, "kind", "") == "numeric" and sym.get("graduated") is None
          and not far_is_less(l) and str(getattr(l, "palette_kind", "") or "") == "sequential" and getattr(plan, "look", "classic") != "classic"
          and l.role != "context" and l.legend_block and l.legend_block.get("kind") == "classes" and lgc.get("swatch") != "rect"):
        try:                                  # the look's graduated range, three quarters as heavy, since the colours step as well
            widths = [round(w_ * SEQ_LINE_SHARE, 2) for w_ in graduated_widths(l.cls.k, None, getattr(plan, "look", "classic"))]
        except ValueError:
            base = max(0.3, float(l.stroke_w_mm or 0.5))
            widths = [round(base * f, 2) for f in seq_line_steps(l.cls.k)]
        sym["_widths"] = widths
        l.notes.append(f"line widths {', '.join(f'{w:g}' for w in widths)} mm rise with the {l.cls.k} classes of {l.value_field}, with the colours")
    # ---- 1.4.0 (R2-TREAT): a pack that tells categories apart by pattern as well as tint (blueprint, monochrome)
    c = ly.get("classification") or {}
    import pack_rules                         # 5.23.0 (map-types spec 4): cartogram classes and chart parts patterned under ink and sketch too
    if pack_rules.wants_patterns(plan, l) and l.cls is not None and l.role != "context":
        if l.kind == "line" and l.legend_block and lgc.get("swatch") != "rect" and not sym.get("_widths"):
            sym["_class_dash"] = [CLASS_DASHES[i % len(CLASS_DASHES)] for i in range(l.cls.k)]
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
        l.notes.append(f"a {one} pattern over the layer's fill (symbol.pattern)")
    l.symbol = sym
