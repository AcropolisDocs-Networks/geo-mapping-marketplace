"""display.key: the key of a map, generated from the marks its layers are drawn with (display.symbols) and the classes they carry.

    of_classes(plan, l, c)            the key of a classed layer: one row a class, each with its class index
    of_symbol(plan, l)                the key of a layer of one symbol
    finish(plan, l, mask)             what the MapSpec asks of a layer's key (extra rows, a highlight's two strengths, one entry, continues)
    settle(plan, l, medium, block)    the block with every row's look read from the marks of a `sheet` or a `page`
    blocks(plan, medium, ...)         the whole key of a surface, in order: the one builder every output calls
    undrawn(blocks, plan, drawn)      the key without the rows whose mark the picture does not hold
    same_colours(blocks)              a second key of the same rows says whose colours it has
    ground(plan, l)                   the row of a relief or of contour lines, which a page lets its reader switch off
    of(l), add_note(l, words)         a layer's own block, and a note under it

A drawer lays the rows out and draws each swatch with legend_draw.swatch; it adds no row, drops none and sets no colour.
"""
from __future__ import annotations

import json
import re
from dataclasses import replace

import numpy as np

import cartogram
import legend as lg
import limits
from display import empty_lands, symbols

EMPHASES = ("primary", "supporting", "background")    # the order of the key's blocks
LOOK = ("fill", "opacity", "stroke", "width_mm", "edge_under", "stroke_opacity", "dash", "shape", "size_mm", "hollow", "ring_mm", "outline", "pattern", "casing", "ink", "ground", "ground_over")
NODE_NOTE = "A dot marks where a line ends or branches"
LISTS = ("classes", "categories", "polygons", "points", "lines")


def legend_of(l) -> dict:
    v = (getattr(l, "spec", None) or {}).get("legend")
    return v if isinstance(v, dict) else {}


def left_out(l) -> bool:
    return legend_of(l).get("include", True) is False


# ------------------------------------------------------------------------------------------------------------- one layer's rows
def of_classes(plan, l, c: dict) -> None:
    import map_plan as mp
    ly, t, res = l.spec, plan.tokens, l.cls
    named = mp.titled(ly, l)
    if l.class_shapes:
        cats = [{"label": lab, "fill": col, "shape": shp} for lab, col, shp in zip(res.labels, l.colors, l.class_shapes, strict=True)]
        if res.nodata:
            cats.append({"label": lg.NO_DATA_LABEL, "fill": t["no_data"], "shape": str(l.symbol.get("shape") or "circle"), "nodata": True})
        l.legend_block = lg.status_block(named, t, cats)
    else:
        cell = (l.aggregation or {}).get("shape") if l.role in ("hexbin", "grid") else None
        l.legend_block = lg.class_block(named, res, l.colors, t, swatch="hexagon" if (ly.get("source") or {}).get("type") == "h3" else cell)
    for i, it in enumerate(x for x in l.legend_block["items"] if not x.get("nodata")):
        it["class_index"] = i
    if not l.class_shapes:
        _drop_empty(l, res)
        if res.kind == "categorical" and not c.get("labels"):
            _gloss(l, c)
        if res.kind == "categorical" and c.get("keep_absent"):
            for it in l.legend_block["items"]:              # a page where a category is absent says so: the key keeps one width through a series
                lab = str(it.get("label") or "")
                it["reserve"] = lab if lab.endswith(" (none)") else f"{lab} (none)"
    if c.get("groups"):
        l.notes += lg.apply_groups(l.legend_block, c["groups"])


def _drop_empty(l, res) -> None:
    """A numeric class no feature falls in leaves the key, so the key promises no value the map does not hold. Classes shared across a series
    (fixed edges) and `legend.keep_empty: true` keep every class, so the maps compare."""
    if res.kind != "numeric" or getattr(res, "fixed", False) or legend_of(l).get("keep_empty") is True:
        return
    items = l.legend_block["items"]
    gone = [it["label"] for it in items if not it.get("nodata") and it.get("count") == 0]
    if not gone or len(gone) >= sum(not it.get("nodata") for it in items):
        return
    l.legend_block["items"] = [it for it in items if it.get("nodata") or it.get("count") != 0]
    many = len(gone) > 1
    l.notes.append(f"the class{'es' if many else ''} {', '.join(gone)} hold{'' if many else 's'} no feature and {'are' if many else 'is'} left out of the key "
                   f"(legend.keep_empty: true keeps {'them' if many else 'it'})")


def _gloss(l, c: dict) -> None:
    """A category in a script other than Latin is keyed "<English> (<own name>)" when the data carries both, so a reader of the message can
    find it; its own name stays on the map."""
    if str(c.get("field") or l.value_field or "") != "name" or l.gdf is None or "name_en" not in l.gdf.columns:
        return
    en = dict(l.gdf.attrs.get("name_gloss") or {})
    for own, e in zip(l.gdf["name"].astype(str), l.gdf["name_en"]):
        if isinstance(e, str) and e.strip():
            en.setdefault(own, e.strip())
    for it in l.legend_block["items"]:
        lab = str(it.get("label") or "")
        own, tail = (lab[:-7], " (none)") if lab.endswith(" (none)") else (lab, "")
        if own in en and en[own] != own and not all(ord(ch) < 0x0530 for ch in own):
            it["label"] = f"{en[own]} ({own}){tail}"


def of_symbol(plan, l) -> None:
    """One row for a layer of one symbol. An outline is named by what it bounds, a library boundary by its short name."""
    ly, t = l.spec, plan.tokens
    asked = ly | {"title": l.title, "symbol": l.symbol}
    if l.kind == "point":
        l.legend_block = None if str(l.symbol.get("shape", "")).lower() == "none" else lg.points_block(asked, t)
        return
    l.legend_block = (lg.lines_block if l.kind == "line" else lg.polygons_block)(asked, t)
    if l.kind == "polygon" and getattr(l, "outline", False) and not (legend_of(l).get("label") or legend_of(l).get("title") or ly.get("title") or ly.get("name")):
        it = l.legend_block["items"][0]
        it["label"] = lg.short_ref_title(ly) or it["label"]


def other_label(label: str) -> str:
    """The key of what a highlight holds back: "Other cell sites"; after a title that ends in a preposition, "All others"."""
    s = str(label).strip()
    if s.lower().endswith((" by", " of", " in", " for", " with", " from", " to", " at", " on")):
        return "All others"
    return "Other " + (s if s.isupper() else s[:1].lower() + s[1:])


def _named(l, which) -> str | None:
    """The values of the features of the leftover class that a highlight names, when they are few enough for one row."""
    asked = [str(v) for v in ((l.spec or {}).get("highlight") or {}).get("in") or []]
    values = sorted({str(v) for v in l.gdf[l.value_field][which]}, key=lambda v: (asked.index(v) if v in asked else len(asked), v)) if l.value_field in l.gdf.columns else []
    return ", ".join(values) if 0 < len(values) <= limits.get("names_in_a_row_max") else None


def _two_strengths(l, mask) -> None:
    """The rows of a highlighted layer: a class with no highlighted feature is keyed as the rest is drawn; a layer of one symbol gets a second
    row for the rest; what the brand's greys hold back is one row, since those greys only keep neighbours apart, and it is there too when a
    class is held back in part."""
    how, blk = getattr(l, "highlight_rest", None) or {}, l.legend_block
    if not isinstance(blk, dict) or how.get("keep") or blk.get("kind") not in LISTS:
        return
    hl = (l.spec or {}).get("highlight")
    hl = hl if isinstance(hl, dict) else {}
    items = blk["items"]
    if l.cls is None:
        if len(items) != 1:
            return
        label = str(items[0].get("label") or l.title or l.id)
        worded = hl.get("label") or ((l.spec or {}).get("legend") or {}).get("label")           # the key's own words, given, stand as given
        lit_names = [] if worded else [str(v) for v in hl.get("in") or [] if str(v).strip()]
        said = str(hl.get("label") or "") or (", ".join(lit_names) if 0 < len(lit_names) <= limits.get("names_in_a_row_max") else "")
        first = {**items[0], **({"label": said} if said else {})}          # "Named peaks" beside "Other named peaks" did not say which two were red
        l.legend_block = {**blk, "items": [first, {**items[0], "label": str(hl.get("rest_label") or other_label(label)), "rest": True}], "rest_row": True}
        return
    if len(l.cls.assigned) != len(mask):
        return
    of = np.asarray(l.cls.assigned)
    lit = set(of[mask].tolist())
    rows = [it if _index(it, i) in lit else {**it, "rest": True} for i, it in enumerate(items)]
    if how.get("neutral") and blk.get("kind") == "categories":
        both = {ci for ci in lit & set(of[~mask].tolist()) if ci >= 0}         # a class with some of its features held back has two colours
        name, rows = None, [it if it.get("nodata") else {**it, "class_index": _index(it, i)} for i, it in enumerate(rows)]
        held = [x for x in rows if x.get("rest") and not x.get("nodata")]
        for i, it in enumerate(rows):
            if _index(it, i) in both:
                held.append({**it, "rest": True})
                said = _named(l, mask & (of == _index(it, i))) if str(it.get("label")) == "Other" else None
                name, rows[i] = ("Other", {**it, "label": said}) if said else (name, it)
        if len(held) > 1 or both:
            other = {**held[0], "label": str(hl.get("rest_label") or name or other_label(str(l.title or l.id))), "rest_of": [str(x.get("label")) for x in held]}
            rows = [x for x in rows if not x.get("rest") or x.get("nodata")]
            rows.insert(next((i for i, x in enumerate(rows) if x.get("nodata")), len(rows)), other)
    l.legend_block = {**blk, "items": rows}
    if not how.get("neutral") and (~mask & (of >= 0)).any():
        said = hl.get("rest_label") or REST_NOTE.get(l.kind)
        l.legend_block = _noted(l.legend_block, str(said)) if said else l.legend_block


# a faded dot stands apart by itself, and its line in the key made a map of the world smaller
REST_NOTE = {"polygon": "Faded areas are the others, in the same classes", "line": "Faded lines are the others, in the same classes"}


def _one_entry(plan, l) -> dict:
    """`legend: {single: true}`: one row for a classed layer. Its swatch is the mark most of the layer's features wear; where each category has a
    colour of its own, none of them stands for all and it is a mid neutral (`legend.color` names another)."""
    import map_plan as mp
    ask, t = legend_of(l), plan.tokens
    label = str(ask.get("label") or l.title or l.id)
    title = ask.get("title") if ask.get("title") and str(ask["title"]).strip() != label.strip() else None
    n = len((l.legend_block or {}).get("items") or [])
    fill = mp.resolve_color(ask["color"], t, f"layer '{l.id}' legend.color") if ask.get("color") else None
    plan.notes.append(f"layer '{l.id}': one legend entry (legend.single) in place of {n} classes")
    kind = {"point": "points", "line": "lines"}.get(l.kind, "polygons")
    return {"layer": l.id, "title": title, "kind": kind, "items": [{"label": label, "single": fill or True}], **({"note": ask["note"]} if ask.get("note") else {})}


def finish(plan, l, mask=None) -> None:
    import map_plan as mp
    ask, t = legend_of(l), plan.tokens
    for x in ask.get("extra") or []:                        # a state the map shows that is not a class ("Just added" in a video)
        if l.legend_block is not None and isinstance(x, dict) and x.get("label"):
            shp = x.get("shape") or ("circle" if l.legend_block.get("kind") == "points" else None)
            l.legend_block.setdefault("items", []).append({"label": str(x["label"]), "fill": mp.resolve_color(x.get("fill") or "@brand.label", t, f"layer '{l.id}' legend.extra"), "stroke": t["background"],
                                                           **({"shape": shp, "size_mm": 2.0} if shp else {}), "extra": True})
    if mask is not None:
        _two_strengths(l, mask)
    if l.role == "context" or left_out(l):
        l.legend_block = None
    if ask.get("single") and l.legend_block:
        l.legend_block = _one_entry(plan, l)
    cont = ask.get("continues")
    if cont and l.legend_block:
        above = [p for p in plan.layers[:plan.layers.index(l)] if p.legend_block]
        if not above or above[-1].id != cont:
            raise mp.PlanError(f"layer '{l.id}': legend.continues names '{cont}', but the legend block above this one is "
                               f"{('layer ' + repr(above[-1].id)) if above else 'none'}; list '{l.id}' right after '{cont}'", mp.gc.EXIT_USAGE)
        l.legend_block = {**l.legend_block, "title": None, "continues": cont}
    l.legend_block = settle(plan, l, grounded=False)


# ------------------------------------------------------------------------------------------------------------- the look of a row
def _index(it: dict, i: int) -> int:
    return -1 if it.get("nodata") else int(it.get("class_index", i))


def look(m: symbols.Mark, share: float = 1.0) -> dict:
    """A mark as the fields of a key row; `share` is what of its strength the block does not already carry."""
    out: dict = {"stroke": None if m.stroke in (None, "", "none") else m.stroke}
    if m.kind == "line":
        out.update(width_mm=round(m.stroke_mm, 3), casing=m.casing)
    elif m.kind == "area":
        out.update(fill=m.fill or m.stroke, width_mm=round(m.stroke_mm, 3), outline=not m.fill or None, pattern=m.pattern)
    else:
        out.update(fill=m.fill, shape=m.shape, size_mm=round(m.size_mm, 3), width_mm=round(m.stroke_mm, 3), edge_under=m.edge_under or None, hollow=m.ring_mm > 0 or None, ring_mm=m.ring_mm or None)
    out["dash"], out["ink"] = m.dash or None, m.ink or None
    edge = m.kind == "line" or (m.kind == "area" and not m.fill)
    op, sop = round((m.stroke_opacity if edge else m.opacity) * share, 3), round(m.stroke_opacity * share, 3)
    out["opacity"] = op if op < 1 else None
    if m.kind != "line":
        out["stroke_opacity"] = sop if sop < 1 else None
    return {k: v for k, v in out.items() if v is not None or k == "stroke"}


def _box_of(m: symbols.Mark) -> symbols.Mark:
    """`legend: {swatch: rect}`: a line's classes keyed as boxes of its colours."""
    return symbols.Mark("area", fill=m.stroke, opacity=m.stroke_opacity, strength=m.strength)


def settle(plan, l, medium: str = "sheet", block: dict | None = None, grounded: bool = True) -> dict | None:
    """The block of a layer with each row's look read from the marks the surface draws. Rows that key something else than a class (an extra
    row, a value of a size scale, a chart's part, a service's picture) keep the look they were made with. `grounded` false before the plan
    has its ground: what a see-through area lies on is not known yet."""
    blk = block if block is not None else getattr(l, "legend_block", None)
    if not isinstance(blk, dict) or l.kind not in symbols.DRAWN:
        return blk
    page = medium == "page"
    k0 = 1.0 if page else max(0.0, min(1.0, float(getattr(l, "group_opacity", 1.0))))
    out = {**{k: v for k, v in blk.items() if k != "key_opacity"}, **({"key_opacity": round(k0, 4)} if k0 < 1 else {})}
    if page and blk.get("own", blk.get("kind") not in LISTS) and float(getattr(l, "group_opacity", 1.0)) < 1:
        out["key_opacity"] = round(float(l.group_opacity), 4)
    if blk.get("kind") == "bivariate":
        return _two_measures(plan, l, medium, out, grounded)
    if blk.get("kind") not in LISTS or blk.get("own"):
        return out
    marks = symbols.marks(plan, l, medium)
    box = legend_of(l).get("swatch") == "rect" and l.kind == "line"
    under = symbols.ground(plan, l) if l.kind == "polygon" and grounded else None
    items, seen = [], None
    for i, it in enumerate(blk.get("items") or []):
        m = None if it.get("extra") or it.get("dot") or it.get("value") is not None else _mark_for(plan, l, marks, it, i, page)
        if m is None or m.kind == "none":
            items.append(it)
            continue
        seen = m = _box_of(m) if box else m
        row = {**{k: v for k, v in it.items() if k not in LOOK}, **look(m, m.strength / k0 if k0 else 1.0)}
        if under and m.kind == "area" and m.fill and m.opacity * m.strength < 1:
            row.update(under)
        items.append(row)
    out["items"] = items
    if seen is not None:
        _shape_block(out, seen, l)
    return out


def _two_measures(plan, l, medium: str, out: dict, grounded: bool) -> dict:
    """The grid of two measures and its row for no data at the strength the map draws them: the areas without data were drawn at half strength and
    keyed at full."""
    marks, n = symbols.marks(plan, l, medium), int(out["n"])
    under = (symbols.ground(plan, l) or {}) if l.kind == "polygon" and grounded else {}

    def seen(it: dict, ci: int) -> dict:
        m = marks.get(ci)
        faint = m is not None and m.kind == "area" and m.fill and m.opacity < 1
        return {**{k: v for k, v in it.items() if k != "opacity"}, **({"opacity": round(m.opacity, 3), **under} if faint else {})}
    out["cells"] = [[seen(c, j * n + i) for i, c in enumerate(row)] for j, row in enumerate(out["cells"])]
    out["items"] = [seen(it, _index(it, i)) for i, it in enumerate(out.get("items") or [])]
    if out.get("nodata"):
        out["nodata"] = {**seen(out["nodata"], -1), "nodata": True}
    return out


def _mark_for(plan, l, marks: dict, it: dict, i: int, page: bool = False):
    if it.get("single"):
        drawn = {ci: m for ci, m in marks.items() if ci != -1 and m.kind != "none"}
        if not drawn:
            return None
        one = drawn[symbols.commonest(plan, l, drawn)]
        col = None if it["single"] is True else it["single"]
        named = symbols.classed(l) and l.cls.kind == "categorical" and not (((l.spec or {}).get("classification") or {}).get("ordered") or (l.spec or {}).get("highlight"))
        if col is None and named and len({str(m.color).upper() for m in drawn.values()}) > 1:
            from display import class_colours
            col, it["several"] = class_colours.neutral(plan.tokens, 2), True
        if col is None:
            return one
        stroked = one.kind == "line" or (one.kind == "area" and not one.fill)
        return replace(one, **({"stroke": symbols.page_ink(plan, l, col) if page else col} if stroked else {"fill": col}))
    ci = _index(it, i) if symbols.classed(l) else None
    m = marks.get(("rest", ci)) if it.get("rest") else None
    m = m or marks.get(ci)
    if m is not None and m.kind == "none" and l.kind == "polygon":           # a class that is not drawn is keyed as an empty box
        return symbols.Mark("area", stroke=plan.tokens["frame"], stroke_mm=0.15)
    return m


def _shape_block(blk: dict, m: symbols.Mark, l) -> None:
    """The kind of list the marks make: boxes, line samples or symbols."""
    kind = blk["kind"]
    line = m.kind == "line" or (m.kind == "area" and not m.fill and not m.dash and kind in ("polygons", "lines") and getattr(l, "outline", False))
    if line and kind != "lines":
        blk.update(kind="lines", **({"classed": kind} if kind in ("classes", "categories") else {}))
    if m.kind == "point" and kind in ("classes", "categories"):
        blk["point_keys"] = True
    if m.kind == "line" and (l.symbol or {}).get("_widths") and getattr(l, "palette_kind", "") == "graduated":
        blk["graduated"] = True


def settle_plan(plan) -> None:
    """Every layer's key at the end of a plan, after emphasis, boosts and edges have changed what is drawn."""
    for memo in ("_ground_of", "_over_fills"):
        plan.__dict__.pop(memo, None)
    for l in plan.layers:
        if getattr(l, "legend_block", None) is not None:
            l.legend_block = settle(plan, l, grounded=False)


# ------------------------------------------------------------------------------------------------------------- keys of sizes and dots
def sized_block(plan, l, medium: str = "sheet") -> dict | None:
    """The size key of a layer sized by value: round values on the layer's own scale, each at the size the surface draws it."""
    import classify as cf
    vals = symbols._positive(l)
    if not len(vals):
        return None
    if medium == "page":
        px = symbols.page_style(plan, l)[1]

        def radius(v):
            return max(px["min_r"], px["max_r"] * (v / px["vmax"]) ** 0.5) / symbols.PX_PER_MM
    else:
        vmax, dmax = symbols.size_scale(plan, l)

        def radius(v):
            return symbols.sized_mm(v, vmax, dmax) / 2
    fmt = cf.number_format(legend_of(l).get("format")).fmt
    blk = lg.proportional_block(l.spec | {"title": l.title}, plan.tokens, list(vals), radius, lambda v: fmt(v, 0 if float(v).is_integer() else 2), l.fill)
    m = symbols.marks(plan, l, medium)[None]
    k0 = float(m.strength)
    rows = blk["items"]
    alike = limits.get("sized_steps_apart_mm")
    held_ = [it for it in rows if abs(float(it["size_mm"]) - min(float(x["size_mm"]) for x in rows)) < alike]
    if len(held_) > 1:                                      # values the surface draws at one smallest size are one entry, named by the highest
        top = max(held_, key=lambda it: float(it["value"]))
        blk["items"] = rows = [{**it, "label": f"{it['label']} or less"} if it is top else it for it in rows if it is top or it not in held_]
    for it in rows:
        it.update({k: v for k, v in look(replace(m, size_mm=it["size_mm"], opacity=m.opacity)).items()})
        it.setdefault("opacity", 1.0)
    return {**blk, **({"key_opacity": round(k0, 4)} if k0 < 1 else {})}


def _dot_row(plan, label: str, col: str) -> dict:
    return {"label": label, "dot": True, "shape": "circle", "size_mm": limits.get("small_area_dot_mm"), "fill": col, "stroke": plan.tokens["background"], "width_mm": 0.12, "solid": True}


def _small_areas(plan, frame, found: list[dict]) -> list[dict]:
    """The rows of areas drawn as dots because they are too small to see: a row under the layer's swatch, a note under its classes (each dot
    takes its area's class colour), or the layer's only row when every area is a dot. `legend: {small_points: false}` leaves it out."""
    import geo_locale as gl
    word = "color" if gl.plan_locale(plan) == "en-US" else "colour"
    at = {b.get("layer"): i for i, b in enumerate(found)}
    out = []
    for l in plan.layers:
        if left_out(l) or legend_of(l).get("small_points", True) is False:
            continue
        n = symbols.small_area_count(l, frame)
        if not n:
            continue
        classes = l.cls is not None and len({str(c) for c in l.colors or []}) > 1
        col = symbols.dot_colour(plan, next(iter(symbols.marks(plan, l).values())))
        i = at.get(l.id)
        if i is not None and not classes and n >= len(l.gdf):
            b = found[i] = {**found[i], "items": [_dot_row(plan, str(l.title or l.id), col)]}
            if b.get("kind") not in ("classes", "categories"):
                b["kind"] = "points"
        elif i is not None and found[i].get("kind") in ("classes", "categories", "polygons", "lines"):
            b = found[i] = dict(found[i])
            if classes:
                note = f"A dot marks an area too small to outline, in its class {word}"
                b.update(_noted(b, note))
            else:
                b["items"] = [*b["items"], _dot_row(plan, f"{l.title or l.id} too small to outline", col)]
        else:
            says = f"too small to outline (dot, in the class {word})" if classes else "too small to outline (dot)"
            out.append({"layer": f"_small_{l.id}", "title": None, "kind": "points", "items": [_dot_row(plan, f"{l.title}: {says}", plan.tokens["label"] if classes else col)]})
    return out


def _marks_rows(els: dict, t: dict) -> list[dict]:
    """The rings and lines `elements.marks` draws on the map, one row for each different `legend`."""
    ask = els.get("marks") or {}
    rows: dict[str, dict] = {}
    for it in (ask.get("items") or []) if ask.get("on", bool(ask.get("items"))) else []:
        if isinstance(it, dict) and it.get("legend"):
            ring = str(it.get("type") or "ring") == "ring"
            rows.setdefault(str(it["legend"]), {"shape": "circle", "size_mm": 3.2, "fill": t["label"], "stroke": None, "hollow": True, "ring_mm": 0.45} if ring else {"stroke": t["label"], "width_mm": 0.45})
    out = []
    for name, kind, pick in (("_marks", "points", lambda r: "shape" in r), ("_marks_lines", "lines", lambda r: "shape" not in r)):
        got = [{"label": k, **r} for k, r in rows.items() if pick(r)]
        if got:
            out.append({"layer": name, "title": None, "kind": kind, "items": got})
    return out


# ------------------------------------------------------------------------------------------------------------- the whole key
def _rank(l, place: int) -> tuple:
    try:
        own = float(legend_of(l).get("rank") or 0)
    except (TypeError, ValueError):
        own = 0.0
    em = getattr(l, "emphasis", "primary")
    return own, EMPHASES.index(em if em in EMPHASES else "supporting"), place


def _same_look(block: dict) -> dict:
    """A block whose rows all draw one swatch is one row, named by the rows together, or by the block's title when that runs long."""
    items = block.get("items") or []
    if len(items) < 2 or block.get("kind") not in LISTS or any(x.get("value") is not None or x.get("dot") or (x.get("fill") is None and x.get("stroke") is None) for x in items):
        return block
    if len({json.dumps([x.get(k) for k in LOOK], default=str) for x in items}) != 1:
        return block
    labels = list(dict.fromkeys(str(x.get("label") or "").strip() for x in items if str(x.get("label") or "").strip()))
    joined = ", ".join(labels)
    return {**block, "items": [{**items[0], "label": joined if len(joined) <= limits.get("key_joined_label_chars") else (str(block.get("title") or "").strip() or labels[0])}]}


def _look_of(block: dict) -> str:
    return json.dumps({k: v for k, v in block.items() if k != "layer"}, sort_keys=True, default=str)


def smoothed_words(metres: float, miles: bool = False) -> str:
    """The distance a density surface is smoothed over, in both units a reader may think in, the map's own first."""
    km, mi = f"{float(metres) / 1000:,.3g} km", f"{float(metres) / 1609.344:,.2g} miles"
    return f"Smoothed over about {mi} ({km})" if miles else f"Smoothed over about {km} ({mi})"


def reads_miles(spec: dict | None, plan=None) -> bool:
    """Whether the map's distances are in miles: its scale bar's units, else those of its country."""
    asked = str((((spec or {}).get("elements") or {}).get("scale_bar") or {}).get("units") or "auto")
    if asked != "auto":
        return asked in ("mi", "ft", "miles", "imperial")
    import geo_locale
    iso = geo_locale.plan_country(plan) if plan is not None else None
    if plan is None:
        b = ((spec or {}).get("extent") or {}).get("bbox")
        iso = geo_locale.country_at((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) if b and len(b) == 4 else None
    return ((geo_locale.country(iso) or {}).get("units") if iso else "km") == "mi"


UNIT_IN_TITLE = re.compile(r"\(([^()\d]{1,14})\)\s*$")


def unit_once(block: dict) -> dict:
    """The key with its unit in the title alone (5.29.0, first pass 68-26, 28-40, 69-18): "Travel time (min)" over "0–15", not over "0-15 min"; and
    "Depth below sea level (m)" over "8,000 to 10,921", not over "8,000 to 10,921 m deep"."""
    m, items = UNIT_IN_TITLE.search(str(block.get("title") or "")), block.get("items") or []
    rows = [str(x.get("label") or "") for x in items if not x.get("nodata")]
    if not m or not rows or block.get("kind") not in LISTS:
        return block
    tails = {t.group(1) if (t := re.search(rf"\d\+?(\s*{re.escape(m.group(1).strip())}(?:\s+[^\W\d]+)?)$", r)) else None for r in rows}
    if len(tails) != 1 or None in tails:
        return block
    n = len(tails.pop())
    return {**block, "items": [x if x.get("nodata") else {**x, "label": re.sub(r"(?<=\d)\s?-\s?(?=\d)", "\u2013", str(x["label"])[:-n].rstrip())} for x in items]}


def _noted(b: dict, note: str) -> dict:
    return {**b, "note": f"{b['note']}. {note}" if b.get("note") else note}


def _of_layer(plan, l, medium: str) -> list[dict]:
    if left_out(l) or (l.kind in symbols.DRAWN and float(getattr(l, "group_opacity", 1.0)) <= 0):
        return []
    if l.role == "proportional" and l.legend_block is None:
        b = None if getattr(l, "direct_block", None) is not None else sized_block(plan, l, medium)
        return [b] if b else []
    if not l.legend_block or (l.kind in symbols.DRAWN and not l.legend_block.get("own") and not any(symbols.seen(m) for m in symbols.marks(plan, l, medium).values())):
        return []                                           # a layer that puts no ink on the map (it carries names, or cuts another) has no entry
    out = [_same_look(settle(plan, l, medium))]
    if not ((getattr(l, "spec", None) or {}).get("classification") or {}).get("labels"):       # labels written by hand stay as written
        out[0] = unit_once(out[0])
    if getattr(l, "cls", None) is not None and (low := below_zero(l)):
        out[0] = _noted(out[0], low)
    if medium != "page" and (sized := cartogram.size_key(plan, l)):        # on a page the areas grow as a reader zooms in
        out[0] = {k: v for k, v in out[0].items() if k != "note" or not cartogram.is_size_note(v)}
        out.append(sized)
    if l.kind == "line" and medium != "page" and symbols.nodes_on(plan, l):
        out[0] = _noted(out[0], NODE_NOTE)
    spread = next((r["bandwidth_m"] for r in getattr(l, "ops_provenance", None) or [] if r.get("bandwidth_m")), None)
    if spread and "smooth" not in str(out[0].get("note") or "").lower():       # a surface made of points says so where it is read, on every output
        out[0] = _noted(out[0], smoothed_words(spread, miles=reads_miles(getattr(plan, "spec", None), plan)))
    if l.role == "charts" and getattr(l, "chart", None) is not None:
        import chart_symbols
        out += [b for b in [chart_symbols.size_block(l, plan.tokens, lg)] if b]
    return out


def blocks(plan, medium: str = "sheet", *, frame=None) -> list[dict]:
    """The key of a surface: the subject's layers first, then what supports it, then its ground, each in the MapSpec's order; `legend.rank`
    puts one before (below 0) or after (above 0) all that have none. Neighbours with one title are one group; two pictures with one look are
    one key. `frame` (a sheet's) adds the rows of areas drawn as dots."""
    order = {id(l): i for i, l in enumerate(plan.layers)}
    out, pictures = [], set()
    for l in sorted(plan.layers, key=lambda l: _rank(l, order[id(l)])):
        for b in _of_layer(plan, l, medium):
            if l.kind == "raster":
                if _look_of(b) in pictures:
                    continue
                pictures.add(_look_of(b))
            out.append(b)
    if out and (bare := empty_lands.note(plan)):
        out[-1] = _noted(out[-1], bare)
    _join_titles(out)
    els = plan.spec.get("elements") or {}
    if medium != "page":
        out += _small_areas(plan, frame, out) if frame is not None else []
        out += _marks_rows(els, plan.tokens)
    if any(b.get("kind") == "hillshade" for b in plan.basemap or []):
        out = [{**b, "items": [{**it, "relief": True} if _see_through(b, it) else it for it in b.get("items") or []]} for b in out]
    default = (els.get("legend") or {}).get("counts")
    asked = {l.id: legend_of(l).get("counts") for l in plan.layers}
    for b in out:
        want = asked.get(b.get("layer"))
        want = default if want is None else want
        if want and want != "visible":
            b["counts"] = want
    return out


def _see_through(b: dict, it: dict) -> bool:
    return b.get("kind") in ("classes", "categories", "polygons") and not it.get("shape") and float(it.get("opacity") or 1.0) < 1


def _join_titles(out: list[dict]) -> None:
    for i in range(1, len(out)):
        title = str(out[i].get("title") or "").strip()
        head = next((str(b.get("title") or "").strip() for b in reversed(out[:i]) if not b.get("continues")), "")
        kinds = {out[i].get("kind"), out[i - 1].get("kind")}
        if title and title == head and (len(kinds) == 1 or kinds <= {"polygons", "points", "lines"}):      # an area, a point and a line may share a heading
            out[i] = {**out[i], "title": None, "continues": True, "group": title}


def of(l) -> dict:
    return getattr(l, "legend_block", None) or {}


def below_zero(l) -> str | None:
    """What a class that runs over zero, or starts at it, holds: growth of -13 to 49 put shrinking countries with growing ones, and nothing said so."""
    c = (getattr(l, "spec", None) or {}).get("classification") or {}
    e, at = getattr(l.cls, "edges", None) or [], getattr(l.cls, "assigned", None)
    if l.cls.kind != "numeric" or at is None or c.get("denominator") or c.get("normalize") or l.gdf is None or l.value_field not in l.gdf.columns or len(at) != len(l.gdf):
        return None
    v = l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
    for i in range(len(e) - 1):
        held = v[np.asarray(at) == i]
        n = int((held < 0).sum())
        if e[i] < 0 < e[i + 1] and 0 < n < len(held):
            return f"{l.cls.labels[i]}: {n} of {len(held)} below zero"
        none = int((held == 0).sum())                       # "0 to 1" over most of a country did not say whether a division has none at all
        if e[i] == 0 and l.kind == "polygon" and limits.get("zeros_noted_share_min") <= none / max(len(held), 1) < 1:
            return f"{l.cls.labels[i]}: {none} of {len(held)} are zero"
    return None


def add_note(l, words: str) -> None:
    """A note under the layer's rows; one it has already stays."""
    if of(l) and not of(l).get("note") and words:
        l.legend_block = {**l.legend_block, "note": words}


def same_colours(found: list[dict]) -> list[dict]:
    """A second key that would repeat every row of one above it names that one instead (`same_as`)."""
    out, seen = [], {}
    for b in found:
        if b.get("kind") != "ramp" and not b.get("counts") and not b.get("zoomed") and b.get("title") and len(b.get("items") or []) > 2:
            rows = [{k: v for k, v in it.items() if k not in ("count", "n")} for it in b["items"] if isinstance(it, dict)]
            first = seen.setdefault((b["kind"], json.dumps(rows, sort_keys=True, default=str)), b["title"])
            b = {**b, "same_as": first} if first != b["title"] else b
        out.append(b)
    return out


def ground(plan, role: str, lid: str, name: str) -> dict:
    """What a relief or contour lines stand for, beside the mark that draws them."""
    if role == "hillshade":
        row = {"label": "Slopes in light and shade", "fill": plan.tokens["land"], "opacity": 0.0, "relief": True, "extra": True}
        return {"layer": lid, "kind": "polygons", "title": name, "items": [row]}
    l = next(x for x in plan.layers if x.id == lid)
    step = (l.symbol or {}).get("interval")
    m = symbols.Mark("line", stroke=l.stroke, stroke_mm=float(l.stroke_w_mm), stroke_opacity=symbols.stroke_strength(l))
    return {"layer": lid, "kind": "lines", "title": name, "items": [{"label": f"A line every {step:g} m of height" if step else "Lines of equal height", **look(m, 1.0), "extra": True}]}


def undrawn(found: list[dict], plan, drawn: dict) -> tuple[list[dict], list[str]]:
    """(the key without the rows of marks the picture does not hold, a note for each). `drawn` is {layer id: the class indices drawn}. A
    numeric scale keeps all its steps while one is drawn; a series' shared categories and `legend.keep_empty: true` stay."""
    by_id = {l.id: l for l in plan.layers}
    out, notes = [], []
    for b in found:
        l = by_id.get(b.get("layer"))
        got = drawn.get(b.get("layer"))
        c = ((l.spec or {}).get("classification") or {}) if l is not None else {}
        if got is None or b.get("own") or b.get("sizes") or b.get("kind") not in LISTS or c.get("keep_absent") or legend_of(l).get("keep_empty") is True or getattr(l.cls, "fixed", False):
            out.append(b)
            continue
        if not got:
            notes.append(f"layer '{l.id}' has nothing inside the frame, so it is left out of the key")
            continue
        items = b.get("items") or []
        if symbols.classed(l) and getattr(l.cls, "kind", "") == "categorical":
            keep = [it for i, it in enumerate(items) if it.get("extra") or it.get("dot") or it.get("single") or it.get("rest_of") or _index(it, i) in got]
            if len(keep) < len(items):
                notes.append(f"layer '{l.id}': {', '.join(str(x.get('label')) for x in items if x not in keep)} not in the frame, so not in the key")
                b = {**b, "items": keep}
        if b["items"]:
            out.append(b)
    return out, notes


def together(drawn: list) -> dict:
    """What several pictures hold that share one key: {layer: the classes any of them draws}."""
    out: dict = {}
    for d in drawn:
        for layer, got in (d or {}).items():
            out.setdefault(layer, set()).update(got)
    return out


def held(plan, found: list[dict], rep: dict) -> list[dict]:
    """The key once the layers are drawn: each look as the drawing measured it, without the rows of marks that are not there. For a surface
    that sets its key beside a picture of the map (a slide, an atlas page, a video) as for the sheet itself."""
    by_id = {l.id: l for l in plan.layers}
    out = [settle(plan, by_id[b["layer"]], block=b) if b.get("layer") in by_id and b.get("kind") in LISTS and not b.get("sizes") else b for b in found]
    out, notes = undrawn(out, plan, together([rep.get("drawn_classes"), getattr(plan, "drawn_beside", None)]))
    rep.setdefault("notes", []).extend(notes)
    rep["key"] = rows(out)
    return out


def as_drawn(plan, found: list[dict], fit: dict, rect, area, rep: dict, header: str | None = None):
    """The sheet's own key as it is held once the layers are on it. It only ever gets smaller, and stays in the corner it was placed in.
    -> (blocks, fit, rect)."""
    before = sum(len(b.get("items") or []) + 1 for b in found)
    out = held(plan, found, rep)
    if not out:
        return found, fit, rect
    if sum(len(b.get("items") or []) + 1 for b in out) < before:
        size = lg.measure(out, fit["columns"], fit["label_pt"], fit["label_pt"] + 1.0, header, bool(fit.get("wrap")))
        w, h = float(size["width"]), float(size["height"])
        x0 = rect.x0 if rect.x0 - area.x0 <= area.x1 - rect.x1 else rect.x1 - w
        y0 = rect.y0 if rect.y0 - area.y0 <= area.y1 - rect.y1 else rect.y1 - h
        fit, rect = {**fit, "size": size}, type(rect)(x0, y0, x0 + w, y0 + h)
    return out, fit, rect


def count_in_window(plan, rep: dict) -> None:
    """`legend: {counts: visible}`: the number of a layer's features inside the map's extent, in its row ("Drinking fountains (26)") or its
    title, so a count written on the map follows the window."""
    from shapely.geometry import box
    try:
        win = box(*[float(v) for v in plan.extent])
    except (TypeError, ValueError):
        return
    for l in plan.layers:
        blk = l.legend_block
        if legend_of(l).get("counts") != "visible" or not blk or l.gdf is None or not len(l.gdf):
            continue
        n = int(l.gdf.geometry.intersects(win).sum())
        items = blk.get("items") or []
        if len(items) == 1 and not str(items[0].get("label", "")).endswith(f"({n:,})"):
            items[0]["label"] = f"{items[0].get('label') or l.title} ({n:,})"
        elif len(items) > 1 and blk.get("kind") != "points" and not str(blk.get("title") or "").endswith(")"):
            blk["title"] = f"{blk.get('title') or l.title} ({n:,})"
        rep.setdefault("legend_counts", {})[l.id] = n


# ------------------------------------------------------------------------------------------------------------- as data
def rows(found: list[dict]) -> list[dict]:
    """The key as data, for the display record: each entry with the layer and class it stands for and the look of its swatch."""
    out = []
    for b in found:
        title = b.get("title") or b.get("group")
        for i, it in enumerate(b.get("items") or []):
            row = {"layer": str(b.get("layer") or ""), "title": title, "label": str(it.get("label") or ""), "kind": b["kind"], "class": it.get("class_index", -1 if it.get("nodata") else None),
                   "color": it.get("stroke") if b["kind"] == "lines" else it.get("fill"), "strength": round(float(it.get("opacity") or 1.0) * float(b.get("key_opacity") or 1.0), 3),
                   "shape": it.get("shape") or b.get("swatch"), "size_mm": it.get("size_mm") or (it.get("width_mm") if b["kind"] == "lines" else None), "dash": it.get("dash"), "pattern": it.get("pattern"),
                   "covers": it.get("rest_of"), "dot": it.get("dot"), "several": it.get("several"), "ink": list(it.get("ink") or []) or None}
            out.append({k: v for k, v in row.items() if v is not None})
        if not b.get("items") and title:
            out.append({"layer": str(b.get("layer") or ""), "title": title, "label": "", "kind": b["kind"]})
    return out
