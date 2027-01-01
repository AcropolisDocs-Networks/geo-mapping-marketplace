"""Cartographic lint, MAP-CART-* (spec 12.3b). Reads the finished plan and the render report; no network, no writes.

    lint_plan(plan, report) -> [{"id", "severity", "message", "detail"}]

MAP-CART-005/006 (legend) and the minimum text size half of 007 are enforced where the legend and labels are built
(legend.check_blocks, label_engine); this module adds the rest, including 017 (place names that did not fit, M10). A BLOCK rule can be overridden for one layer with a
written justification: `layers[].override: {MAP-CART-001: "why"}`; the override is reported as an INFO finding.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import classify as cf  # noqa: E402
import colorlib as cl  # noqa: E402
import limits  # noqa: E402
import geom as gk  # noqa: E402

MIN_JUSTIFICATION_CHARS = 12


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def _override(layer_spec: dict, rule: str) -> str | None:
    j = (layer_spec.get("override") or {}).get(rule)
    return str(j).strip() if j and len(str(j).strip()) >= MIN_JUSTIFICATION_CHARS else None


def _gate(out: list, layer, rule: str, sev: str, message: str, detail=None):
    """Add a finding unless the layer carries a written justification for this rule (then add an INFO saying so)."""
    j = _override(layer.spec, rule) if sev == "BLOCK" else None
    if j:
        out.append(finding(rule, "INFO", f"layer '{layer.id}': {message} (overridden: {j})", detail))
    else:
        out.append(finding(rule, sev, message, detail))


def _areas(layer, crs: str):
    try:
        return gk.measure(layer.gdf, crs).geometry.area.to_numpy()
    except Exception:  # noqa: BLE001
        return None


def check_001(plan) -> list[dict]:
    out = []
    for l in plan.layers:
        if l.role != "choropleth" or not l.value_field or l.value_field not in l.gdf:
            continue
        if (l.spec.get("classification") or {}).get("method") == "categorical":
            continue
        if any(isinstance(o, dict) and str(o.get("op")).lower() == "cartogram" and o.get("value") == l.value_field for o in l.spec.get("ops") or []) \
                or (isinstance(l.spec.get("provenance"), dict) and l.spec["provenance"].get("cartogram") == l.value_field):
            continue          # 5.21.0 (map-types spec T1): a cartogram's area is sized by this count, so the areas are no longer "of unequal size" for it
        if l.value_field in OP_COUNT_FIELDS:
            continue          # 5.21.2 (run day 6, item 18): the overlap op's count of the features each one overlaps is the feature's own reading, not a count over areas
        unit = str(((l.spec.get("legend") or {}).get("title")) or "")
        stated = (l.spec.get("classification") or {}).get("measure")
        if cf.is_measure(l.value_field, unit, stated if isinstance(stated, bool) else None):
            continue                                       # 5.5.0: depth in metres is a measure, not a raw count
        res = cf.normalization_check(l.value_field, l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan), areas=_areas(l, plan.crs))
        if res["raw_count_suspected"] and not re.search(r"\b(per|%|percent|share|rate|ratio|density|average|median|mean)\b", unit, re.I):
            _gate(out, l, "MAP-CART-001", "BLOCK",
                  f"layer '{l.id}': '{l.value_field}' looks like a raw count over units of unequal size; {res['suggest']}", res["reasons"])
    return out


OP_COUNT_FIELDS = ("overlap_count",)
RATE_WORDS = re.compile(r"\b(per|%|percent|share|rate|ratio|density|average|median|mean)\b", re.I)


def check_001_bivariate(plan) -> list[dict]:
    """MAP-CART-001 for both fields of a bivariate map (M15): each axis must be a rate, not a count, by the same rules as a choropleth's value
    field (the field's name, whole numbers that rise with unit area), unless its axis title states the unit as a rate."""
    out = []
    for l in plan.layers:
        b = (l.symbol or {}).get("_bivariate")
        if l.role != "choropleth" or not b:
            continue
        areas = _areas(l, plan.crs)
        for ax in ("x", "y"):
            f_ = b[ax]["field"]
            res = cf.normalization_check(f_, np.asarray(b["values"][ax], dtype="float64"), areas=areas)
            if res["raw_count_suspected"] and not RATE_WORDS.search(str(b[ax]["title"])):
                _gate(out, l, "MAP-CART-001", "BLOCK", f"layer '{l.id}': bivariate {ax} '{f_}' looks like a raw count over units of unequal size; a bivariate "
                      f"map compares two rates. {res['suggest']}", res["reasons"])
    return out


def check_018(plan) -> list[dict]:
    """MAP-CART-018 (M15): a bivariate map needs enough areas for its grid. With n x n cells and fewer than MIN_FEATURES_PER_CELL features per
    cell on average, most cells hold a handful of areas and the pattern is noise; WARN, and say how many cells are empty."""
    import bivariate as bv
    out = []
    for l in plan.layers:
        b = (l.symbol or {}).get("_bivariate")
        if not b or l.cls is None:
            continue
        cells = b["n"] * b["n"]
        n = int(sum(l.cls.counts))
        empty = sum(1 for c in l.cls.counts if c == 0)
        if n / cells < bv.MIN_FEATURES_PER_CELL:
            out.append(finding("MAP-CART-018", "WARN", f"layer '{l.id}': {n} areas over {cells} bivariate cells is {n / cells:.1f} per cell (fewer than "
                               f"{bv.MIN_FEATURES_PER_CELL}); {empty} cell(s) are empty. Use classes: 2 (a 2 x 2 grid), or more, smaller areas", {"features": n, "cells": cells, "empty": empty}))
        elif empty:
            out.append(finding("MAP-CART-018", "INFO", f"layer '{l.id}': {empty} of {cells} bivariate cells hold no area; they stay in the key", empty))
    return out


def check_019(plan, rendered_svg: str | None) -> list[dict]:
    """MAP-CART-019 (M15): graduated line widths read back from the rendered SVG: each class wider than the one before by at least
    symbology.GRAD_MIN_STEP_MM, the thinnest at least GRAD_THINNEST_MM, so the widths can be told apart on paper."""
    import symbology as sy
    out = []
    if not rendered_svg:
        return out
    for l in plan.layers:
        if l.palette_kind != "graduated":
            continue
        m = re.search(r'<g id="gm-layer-' + re.escape(l.id) + r'"[^>]*>(.*?)</g></g>', rendered_svg, re.S)
        body = m.group(1) if m else ""
        widths = sorted({float(w) for w in re.findall(r'data-gm-class-width="([0-9.]+)"', body)})          # 0.24.0: the data attribute first
        if not widths:
            widths = sorted({float(w) for w in re.findall(r'<g fill="none" stroke="[^"]+" stroke-width="([0-9.]+)"', body)})
        if not widths:
            out.append(finding("MAP-CART-019", "WARN", f"layer '{l.id}': graduated widths were asked for but no class line was drawn", None))
            continue
        steps = [b - a for a, b in zip(widths, widths[1:])]
        if widths[0] < sy.GRAD_THINNEST_MM or any(s_ < sy.GRAD_MIN_STEP_MM - 1e-6 for s_ in steps):
            out.append(finding("MAP-CART-019", "WARN", f"layer '{l.id}': graduated widths {', '.join(f'{w:g}' for w in widths)} mm are too close or too thin to tell apart "
                               f"(at least {sy.GRAD_MIN_STEP_MM:g} mm between classes, the thinnest {sy.GRAD_THINNEST_MM:g} mm); set symbol.widths_mm or use fewer classes", widths))
    return out


WIDE_CLASS_SHARE = limits.get("wide_class_share_max")    # a class set by hand over more of the range than this...
WIDE_CLASS_MIN = limits.get("wide_class_areas_min")        # ...with at least this many areas in it


def check_002(plan) -> list[dict]:
    out = []
    for l in plan.layers:
        c = l.cls
        if l.role not in ("choropleth", "hexbin", "grid") or c is None or c.kind != "numeric":   # hex and grid cells are classed fills too (0.4.0)
            continue
        e = list(c.edges)
        spec_c = l.spec.get("classification") or {}
        asked = spec_c.get("classes")
        if c.k < cf.MIN_CLASSES or c.k > cf.MAX_CLASSES:
            ht = getattr(c, "method", "") == "head_tail"                 # 0.23.0: head/tail breaks stop early on data that is not heavy-tailed
            out.append(finding("MAP-CART-002", "BLOCK", f"layer '{l.id}': a choropleth needs {cf.MIN_CLASSES} to {cf.MAX_CLASSES} classes, this has {c.k}"
                               + ("; head/tail breaks found only this many because the values are not heavy-tailed: use method quantile (or jenks) with 5 classes"
                                  if ht else ""), c.k))
        elif asked is not None and spec_c.get("method") != "manual" and not (cf.MIN_CLASSES <= int(asked) <= cf.MAX_CLASSES):
            out.append(finding("MAP-CART-002", "WARN", f"layer '{l.id}': {asked} classes were requested; a choropleth needs {cf.MIN_CLASSES} to {cf.MAX_CLASSES}, so {c.k} are used", asked))
        # Jenks may isolate the top value as a one-value class, which repeats the last edge on purpose
        body = e[:-1] if len(e) >= 3 and e[-1] == e[-2] else e
        if any(b <= a for a, b in zip(body, body[1:])):
            out.append(finding("MAP-CART-002", "BLOCK", f"layer '{l.id}': the class breaks are not unique and ascending", e))
        empty = [lab for lab, n in zip(c.labels, c.counts, strict=True) if n == 0]
        if empty and not getattr(c, "fixed", False):          # an atlas page may hold nothing in a class the other pages need
            out.append(finding("MAP-CART-002", "WARN", f"layer '{l.id}': empty class(es) {', '.join(empty)}; use fewer classes or another method", empty))
        if spec_c.get("method") == "manual" and c.k > 2 and e[-1] > e[0] and (e[-1] - e[-2]) / (e[-1] - e[0]) > WIDE_CLASS_SHARE and int((np.asarray(c.assigned) == c.k - 1).sum()) >= WIDE_CLASS_MIN:
            out.append(finding("MAP-CART-002", "INFO", f"layer '{l.id}': the top class, {c.labels[-1]}, holds {(e[-1] - e[-2]) / (e[-1] - e[0]):.0%} of the whole range of the values, so its "
                               "highest places look like the others in it; add a break inside it (classification.breaks)", round((e[-1] - e[-2]) / (e[-1] - e[0]), 3)))
    return out


def check_003(plan) -> list[dict]:
    out = []
    for l in plan.layers:
        if l.role not in ("choropleth", "hexbin", "grid") or l.cls is None:
            continue
        c = l.spec.get("classification") or {}
        if l.palette_kind == "diverging" and c.get("midpoint") is None:
            out.append(finding("MAP-CART-003", "BLOCK", f"layer '{l.id}': a diverging palette needs a meaningful midpoint (classification.midpoint)", None))
        elif l.palette_kind == "sequential" and l.value_field in l.gdf:
            # 5.23.4 (run day 10, item 28): an ordered category on a sequential ramp ('0-15 min' ...) is text; the check is for numbers only
            import pandas as pd
            v = pd.to_numeric(l.gdf[l.value_field], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            v = v[np.isfinite(v)]
            if v.size and v.min() < 0 < v.max() and c.get("midpoint") is None:
                out.append(finding("MAP-CART-003", "INFO",
                                   f"layer '{l.id}': values run below and above zero on a sequential ramp; consider a diverging palette with midpoint 0", None))
    return out


def check_004(plan) -> list[dict]:
    out = []
    for l in plan.layers:
        c = l.cls
        if c is None or c.kind != "categorical":
            continue
        total = sum(c.counts) or 1
        if "Other" in c.categories:
            share = c.counts[c.categories.index("Other")] / total
            out.append(finding("MAP-CART-004", "WARN" if share > 0.25 else "INFO",
                               f"layer '{l.id}': {share:.0%} of features are grouped into 'Other', beside {len(c.categories) - 1} categories with a colour of their own", share))
    return out


def check_042(report: dict) -> list[dict]:
    """3.7.0 (C6): polygons too small to see at the map's scale, drawn as points too (an island state on a world map)."""
    out = []
    for lid, r in ((report or {}).get("small_points") or {}).items():
        names = ", ".join(r.get("names") or [])
        out.append(finding("MAP-CART-042", "INFO", f"layer '{lid}': {r['count']} feature(s) too small to see at this scale are drawn as points too"
                           + (f": {names}" if names else ""), r))
    return out


def _leaders_or(s: dict) -> str:
    """5.27.0 (first pass 5-25): the advice for a name with no room, never the step already taken."""
    return "take a larger sheet (template)" if s.get("leaders") else "turn on leaders (labels: leaders: true)"


def _first(texts: list, n: int = 5) -> str:
    """The first names of a list, and how many more there are."""
    return ", ".join(f"'{x}'" for x in texts[:n]) + (f" and {len(texts) - n} more" if len(texts) > n else "")


def check_007(report: dict) -> list[dict]:
    lab = (report or {}).get("labels") or {}
    out = []
    for lid, r in (lab.get("raised") or {}).items():    # 3.7.0 (B3): a size below the sheet's minimum is drawn at the minimum, and said
        sheet = "slide" if r.get("sheet") != "print" else "print"
        out.append(finding("MAP-CART-007", "WARN", f"labels for '{lid}': size {r['asked_pt']:g} is below the {r['drawn_pt']:g} pt {sheet} minimum, so they are "
                           f"drawn at {r['drawn_pt']:g}; set size: {r['drawn_pt']:g} (or more) to say so in the MapSpec", r))
    inset = {str(x) for x in ((report or {}).get("detail") or {}).get("names") or []}
    for lid, s in (lab.get("layers") or {}).items():
        if inset & set(s.get("dropped_texts") or []):       # 5.29.0 (first pass 7-34): a name the detail inset draws is on the map
            left = [x for x in s["dropped_texts"] if x not in inset]
            s = {**s, "dropped_texts": left, "dropped_collision": max(0, s["dropped_collision"] - (len(s["dropped_texts"]) - len(left)))}
        tot = s["placed"] + s["dropped_collision"] + s["dropped_size"] + s["dropped_outside"]
        if tot >= 8 and (s["dropped_collision"] + s["dropped_size"]) / tot > 0.35:
            out.append(finding("MAP-CART-007", "WARN", f"labels for '{lid}': {s['dropped_collision'] + s['dropped_size']} of {tot} could not be placed "
                               "without collisions or below the minimum text size; label fewer features or use a larger template", s))
        elif s.get("dropped_texts") and tot < 8:
            # 4.1.0: a small layer's label that found no room was left out without a word (the Amsterdam hop)
            names = _first(s["dropped_texts"])
            out.append(finding("MAP-CART-007", "WARN" if s.get("dropped_collision") else "INFO", f"labels for '{lid}': {names} found no room and {'is' if len(s['dropped_texts']) == 1 else 'are'} not "
                               "on the map; shorten the text, " + _leaders_or(s) + " or move what covers it", s))
        elif s.get("dropped_texts"):
            # 5.14.0: a few names lost from a long
            # list are said too, as a note
            names = _first(s["dropped_texts"])
            out.append(finding("MAP-CART-007", "INFO", f"labels for '{lid}': {names} found no room and {'is' if len(s['dropped_texts']) == 1 else 'are'} not "
                               "on the map; " + _leaders_or(s) + " or move what covers it", s))
    return out


NAMES_TIER1_DROP_WARN = 0.6     # more than this share of capitals and big cities lost to collisions: the sheet is too small for its names


def check_017(report: dict) -> list[dict]:
    """Place names (M10): INFO when names are on but none fit; WARN when most of the first tier (capitals, cities of a million) were dropped."""
    names = ((report or {}).get("labels") or {}).get("names") or {}
    if not names or not names.get("on"):
        return []
    out = []
    counts = names.get("counts") or {}
    p = names.get("places") or {}
    total_c = (p.get("candidates") or 0) + ((names.get("water") or {}).get("candidates") or 0) + ((names.get("admin") or {}).get("candidates") or 0)
    if total_c and not any(counts.values()):
        out.append(finding("MAP-CART-017", "INFO", f"place names are on but none of the {total_c} candidate(s) fit beside the data and its labels; "
                           "a larger template, fewer data labels or names.max would make room", names))
    t1, t1d = p.get("tier1") or 0, p.get("tier1_dropped") or 0
    if t1 >= 3 and t1d / t1 > NAMES_TIER1_DROP_WARN:
        out.append(finding("MAP-CART-017", "WARN", f"{t1d} of {t1} capitals and major cities could not be named without a collision; "
                           "use a larger sheet, names.max to keep only the names that matter, or no place names (gmap.py set names.on=false --asked \"WORDS\"; "
                           "names.on: false written by hand is put back by the rules, MAP-POL-001)", {"tier1": t1, "dropped": t1d}))
    return out


def _chroma(h: str) -> float:
    L, a, b = cl.lab(h)
    return (a * a + b * b) ** 0.5


def check_008(plan) -> list[dict]:
    """The basemap must stay quieter than the data: lower chroma and lighter or equal contrast against the ground."""
    out = []
    t = plan.tokens
    data_fills = [c for l in plan.layers if l.role in ("choropleth", "hexbin", "grid", "points", "proportional", "polygons") for c in (l.colors or ([l.fill] if l.fill else []))]
    if not data_fills or not [b for b in plan.basemap if b["kind"] != "tiles"]:
        return out
    base_c = max(_chroma(t["land"]), _chroma(t["water"]))
    top = max(_chroma(c) for c in data_fills if c)
    if base_c > top * 0.9 and base_c > 12:
        out.append(finding("MAP-CART-008", "WARN", "the basemap colors are as saturated as the data; the basemap should stay quieter", {"basemap": round(base_c, 1), "data": round(top, 1)}))
    if cl.contrast(t["land"], t["background"]) > 2.5:
        out.append(finding("MAP-CART-008", "WARN", "the land color contrasts strongly with the page; the basemap may compete with the data", None))
    return out


def _data_aspect(plan, report=None) -> float:
    """The data's width over its height: the build's measure, else the extent's. 5.20.0 (run day 2, item 4): a measure that is not a number
    (no data drawn) falls back to the extent, and a shape that cannot be measured raises, so no finding says "nan times as wide"."""
    import math
    asp = (report or {}).get("data_aspect")
    try:
        asp = float(asp) if asp is not None else None
    except (TypeError, ValueError):
        asp = None
    if not asp or not math.isfinite(asp):
        x0, y0, x1, y1 = plan.extent
        asp = (x1 - x0) / max(1e-9, (y1 - y0))
    if not math.isfinite(asp) or asp <= 0:
        raise ValueError("the data's shape cannot be measured")
    return asp


PORTRAIT_UNDER = limits.get("portrait_sheet_shape_max")


def _better_template(plan, report=None) -> str | None:
    """2.6.0 (V-04): the sheet whose shape fits the subject, by its width over its height in the display projection. 5.11.0 (J17): the
    data's own shape when the build measured it (the extent is already widened to the frame, so it named no other sheet for Seattle)."""
    try:
        asp = _data_aspect(plan, report)
        import layout as lo
        import map_plan as mp
        if (plan.tpl or {}).get("kind") == "print":
            # 5.29.0 (first pass 4-49, 28-35): a letter sheet was told to become a square post for a phone; the other way up is a sheet's choice
            way = "portrait" if asp < PORTRAIT_UNDER else "landscape"
            want = re.sub(r"(portrait|landscape)$", way, str(plan.tpl_name))
            return None if want == plan.tpl_name or want not in lo.template_names() else f"template {want} suits a subject {asp:.2f} times as wide as it is tall"
        kind = "auto-social" if "social" in str(plan.tpl_name) or str(plan.tpl_name) == "story" else "auto-slide"
        want = next(name for lim, name in mp.SHAPE_AUTO[kind] if asp < lim)
        return None if want == plan.tpl_name else f"template {want} suits a subject {asp:.2f} times as wide as it is tall"
    except Exception:  # noqa: BLE001
        return None


ASPECT_MISMATCH = 1.5         # 5.5.0 (Q-10): the subject's shape and the frame's differ by more than this


def aspect_mismatch(plan, report=None) -> str | None:
    """5.5.0 (Q-03, Q-10): when the data's shape and the template's map frame differ by more than ASPECT_MISMATCH (Gilbert, tall, in a wide
    slide with a dead third), the template that fits, or a main map with a detail inset; None when they agree."""
    try:
        asp = _data_aspect(plan, report)
        m = (plan.tpl or {}).get("map") or {}
        fasp = float(m.get("w")) / float(m.get("h"))
    except Exception:  # noqa: BLE001
        return None
    k = max(asp / fasp, fasp / asp)
    if k <= ASPECT_MISMATCH:
        return None
    better = _better_template(plan, report)
    return (f"the data is {asp:.2f} times as wide as it is tall and the frame {fasp:.2f}: the shapes differ {k:.1f} times, so the frame is padded "
            "with surroundings; " + (better + ", " if better else "") + "or a main map with a detail inset (elements.detail) frames it tighter")


def check_009(plan, report) -> list[dict]:
    out = []
    if (report or {}).get("picture_led"):           # 1.19.0: the picture fills the frame; the points over it are annotation
        return out
    cover = (report or {}).get("data_cover")
    ext = (report or {}).get("extent_fill")
    land_fill = (report or {}).get("land_fill")
    if ext is not None and ext < 0.6 and land_fill is not None and land_fill >= 0.6:
        # 2.1.0: the rest of the frame is mostly water: the frame is as tight as the land allows
        out.append(finding("MAP-CART-009", "INFO", f"the data fills {ext:.0%} of the map frame, but {land_fill:.0%} of the land in it: the rest is water", ext))
    elif ext is not None and ext < 0.6 and (((getattr(plan, "spec", None) or {}).get("extent") or {}).get("subject") == "highlight"):
        out.append(finding("MAP-CART-009", "INFO", f"the page's own area fills {ext:.0%} of the map frame; the rest is its neighbours, faded", ext))
    elif ext is not None and ext < 0.6:
        better = _better_template(plan, report)
        out.append(finding("MAP-CART-009", "WARN", f"the data fills only {ext:.0%} of the map frame; zoom the extent or choose a template that fits the shape better"
                           + (f" ({better})" if better else ""), ext))
    elif cover is not None and cover < 0.03:
        out.append(finding("MAP-CART-009", "INFO", "the data covers very little of the frame", cover))
    else:
        mis = aspect_mismatch(plan, report)         # 5.5.0 (Q-03, Q-10): a tall town in a wide slide, padded with context
        if mis:
            out.append(finding("MAP-CART-009", "INFO", mis, None))
    clipped = (report or {}).get("clipped_features")
    if clipped:
        if full_bleed(plan, report):
            # 3.4.0: a street network meant to run off every edge (fit: overlay, or a line layer that fills the window) is
            # cut by the frame on purpose; said once as a note, not a warning
            out.append(finding("MAP-CART-009", "INFO", f"{clipped:,} feature(s) run past the frame: the map is full-bleed by design", clipped))
        elif _set_frame(plan):
            # 5.10.0: the MapSpec names its frame (extent: bbox, or a region's box), so what runs past it (a river out of the
            # lake, a road out of town) is cut where the person drew the edge: said as a note, every frame of a series no longer warns
            out.append(finding("MAP-CART-009", "INFO", f"{clipped} feature(s) run past the frame the MapSpec sets (extent bbox); widen it to show them whole", clipped))
        else:
            out.append(finding("MAP-CART-009", "WARN", f"{clipped} feature(s) are cut by the frame; widen the extent if that is not intended", clipped))
    # 5.20.0 (audit A8): points of a data layer that are not on the map at all, said per layer with the count; an inventory map (every one
    # of them is the point) BLOCKs, any other WARNs
    outcome = str(((getattr(plan, "spec", None) or {}).get("outcome")) or "")
    for lid, (n_out, n) in ((report or {}).get("subject_outside") or {}).items():
        # 5.21.7 (run day 8, item 22): an explore page set to a box on purpose (Reykjanes of all Iceland's towns) pans to the rest; a note there
        # 5.22.0 (run day 5, items 13 and 14): a frame the MapSpec sets (extent: bbox, the person's own box) leaves the rest out on purpose; 65 of
        # 79 points outside it warned on every draft. Said as a note there (the map's small print should say so); an inventory still BLOCKs
        sev = "BLOCK" if outcome == "inventory" else ("INFO" if _set_frame(plan) else "WARN")
        msg = (f"layer '{lid}': {n_out} of its {n} points fall outside the map frame and are not drawn; widen the extent "
               "(or extent: {mode: fit_layers}) so the map shows what it says it shows")
        if sev == "INFO":
            msg = (f"layer '{lid}': {n_out} of its {n} points fall outside the frame the MapSpec sets (extent bbox) and are not drawn; say so in "
                   "the note if the reader would expect them")
        out.append(finding("MAP-CART-009", sev, msg, {"layer": lid, "outside": n_out, "of": n}))
    return out


def _set_frame(plan) -> bool:
    ext = (getattr(plan, "spec", None) or {}).get("extent")
    return isinstance(ext, dict) and str(ext.get("mode") or "") == "bbox" and bool(ext.get("bbox"))


def full_bleed(plan, report) -> bool:
    ext = (getattr(plan, "spec", None) or {}).get("extent")
    if isinstance(ext, dict) and ext.get("fit") == "overlay":
        return True
    win = ((report or {}).get("map_window") or {}).get("extent")
    if not win:
        return False
    w, h = float(win[2]) - float(win[0]), float(win[3]) - float(win[1])
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "kind", None) != "line" or getattr(l, "gdf", None) is None or not len(l.gdf):
            continue
        b = gk.box_of(l.gdf)
        if b is None:
            continue
        if (min(b[2], win[2]) - max(b[0], win[0])) >= 0.9 * w and (min(b[3], win[3]) - max(b[1], win[1])) >= 0.9 * h:
            return True
    return False


def texture(l) -> bool:
    """3.4.0: a layer set as texture or as supporting/background on purpose (thousands of trees) is not held to the find-and-tell-
    apart size or the overplotting count."""
    sp = getattr(l, "spec", None) or {}
    return sp.get("texture") is True or str(sp.get("emphasis") or "") in ("supporting", "background")


def check_010(plan) -> list[dict]:
    out = []
    for l in plan.layers:
        if l.role != "proportional":
            continue
        scaling = (l.symbol or {}).get("scaling", "area")
        if scaling != "area":
            _gate(out, l, "MAP-CART-010", "BLOCK", f"layer '{l.id}': proportional symbols must be scaled by area, not {scaling}")
    return out


def check_011(plan, report) -> list[dict]:
    out = []
    t = plan.tpl
    map_cm2 = (t["map"]["w"] * t["map"]["h"]) / 100.0
    for l in plan.layers:
        if l.kind != "point" or l.role in ("context", "labels") or texture(l):
            continue
        n = len(l.gdf)
        if n / map_cm2 > 12 and l.fill_opacity >= 0.999:
            out.append(finding("MAP-CART-011", "WARN", f"layer '{l.id}': {n:,} points on {map_cm2:.0f} cm² will overplot; use transparency, a smaller symbol, or aggregate with role: hexbin (or ops grid/hexbin)", n))
    return out


def check_012(plan, report) -> list[dict]:
    den = ((report or {}).get("scale") or {}).get("scale_denominator")
    gd = (getattr(plan, "crs_info", None) or {}).get("ground_detail") or {}
    if gd.get("drawn"):
        return []                         # 0.11.0: Census 1:500,000 land and TIGER water were drawn for this window
    if getattr(plan, "vector_ground", None):
        return []                         # 1.10.0: the ground is the person's own vector tile file, read at the zoom of this scale
    if den and [b for b in plan.basemap if b["kind"] != "tiles"] and den < 1_000_000:
        hint = ("run ground_detail.py prepare --spec on this MapSpec (detailed land and water: TIGER in the US, Overture elsewhere, fetched once) and build again" if gd
                else "draw boundaries from a detailed data layer, or put a tile basemap under it (basemap-render)")
        prov = ((plan.spec or {}).get("basemap") or {}).get("provider", "none") if hasattr(plan, "spec") else None
        why = ""
        if prov == "none":
            # 1.2.0: with no basemap the bundled land, water and state lines still come with the relief or the context pack
            why = (" (basemap provider is none, but the bundled land, water and boundary lines are still drawn under the "
                   + ("relief" if any(b.get("kind") == "hillshade" for b in plan.basemap) else "context pack")
                   + "; context: {on: false} and no relief keep the page bare)")
        return [finding("MAP-CART-012", "WARN", f"the bundled basemap is generalized for scales smaller than about 1:1,000,000; this map is about 1:{den:,.0f}{why}; {hint}", den)] + _layer_scale(plan, den)
    return _layer_scale(plan, den)


SCALE_TIERS = ("world", "national", "regional", "state", "metro", "local")


def _tier_of_den(den: float) -> str:
    return "world" if den > 60e6 else "national" if den > 12e6 else "regional" if den > 5e6 else "state" if den > 800e3 else "metro" if den > 60e3 else "local"


def _layer_scale(plan, den) -> list[dict]:
    """5.20.0 (audit A6): a library layer drawn at a scale finer than any its entry is made for (the bundled 1:20,000,000 counties on a
    1:3,700,000 state map) is said, with the finer entry of its kind when the library has one."""
    if not den:
        return []
    t = _tier_of_den(float(den))
    out = []
    for l in getattr(plan, "layers", None) or []:
        e = l.entry or {}
        sc = [str(x).lower() for x in ((e.get("tags") or {}).get("scale") or []) if str(x).lower() in SCALE_TIERS]
        if not sc or l.role in ("context",):
            continue
        if max(SCALE_TIERS.index(x) for x in sc) < SCALE_TIERS.index(t):
            out.append(finding("MAP-CART-012", "WARN", f"layer '{l.id}' ({e.get('id')}) is made for {', '.join(sc)} maps; this map is about 1:{float(den):,.0f} "
                               f"({t}), so its lines are coarser than the map; take a finer source (gmap.py sources ranks them by scale)", {"layer": l.id, "tier": t}))
    return out


def check_024(plan, report=None) -> list[dict]:
    """Rule (0.12.0): land and water come from one source at one resolution, so their edges agree: a 1:500,000 coast beside full-resolution TIGER
    water, or Natural Earth lakes over TIGER land, draws two shorelines a few hundred metres apart. Raised as a BLOCK: the map is not written."""
    gr = (getattr(plan, "crs_info", None) or {}).get("ground_resolution") or {}
    out = []
    if gr and gr.get("land") != gr.get("water"):
        out.append(finding("MAP-CART-024", "BLOCK", f"the land ({gr.get('land')}) and the water ({gr.get('water')}) are at different resolutions; "
                           "draw both from one source (ground_detail.py prepare for TIGER, or basemap ground_detail: false for Natural Earth)", gr))
    ctx_water = [l.id for l in getattr(plan, "layers", []) if l.role == "context" and str(l.id).startswith(("context-lakes", "context-rivers"))]
    if getattr(plan, "vector_ground", None):
        ctx_water = []                                                                # 1.10.0: the river lines come from the same tile file as the ground
    if gr and ctx_water and "Natural Earth 1:50m" in str(gr.get("water")):            # 5.2.0: the 1:50m ground takes the 1:50m rivers and its own lakes
        wrong = [l.id for l in plan.layers if l.id in ctx_water and ".ne50" not in str((getattr(l, "entry", None) or {}).get("id"))]
        if wrong:
            out.append(finding("MAP-CART-024", "BLOCK", f"context water ({', '.join(wrong)}) is not Natural Earth 1:50m on {gr.get('water')} ground", wrong))
    elif gr and ctx_water and "Natural Earth 1:10m" not in str(gr.get("water")):     # 1.5.0: OSM simplified land keeps the 10m lakes
        out.append(finding("MAP-CART-024", "BLOCK", f"context water ({', '.join(ctx_water)}) is Natural Earth 1:10m on {gr.get('water')} ground", ctx_water))
    return out


NORTH_TOLERANCE_DEG = 0.25


def check_025(plan, report=None) -> list[dict]:
    """Rule (0.12.0): the locator inset's north points the same way as the main map's, measured as PROJ's meridian convergence at the main map's
    centre in both projections. A BLOCK when they differ by more than a quarter of a degree, or when the inset could not be drawn north-matched
    while the main map has a north (a world-scale or polar map, where north is not one direction, is exempt: MAP-CART-020 hides its arrow)."""
    ins = (report or {}).get("inset") or {}
    n = ins.get("north")
    if not ins or n is None:
        return []
    if ((report or {}).get("north") or {}).get("show") is False:
        return []
    if not n.get("matched"):
        return [finding("MAP-CART-025", "BLOCK", "the locator inset is not drawn with the main map's north (match_north is off or could not be met); "
                        "turn match_north on, or the inset off", n)]
    d = abs(float(n.get("main_convergence") or 0) - float(n.get("inset_convergence") or 0))
    if d > NORTH_TOLERANCE_DEG:
        return [finding("MAP-CART-025", "BLOCK", f"the locator inset's north differs from the main map's by {d:.2f} degrees", n)]
    return []


def check_013(plan) -> list[dict]:
    title = (((plan.spec.get("elements") or {}).get("title")) or {})
    if title.get("on") is False:
        return [finding("MAP-CART-013", "INFO", "the title is off, so the map does not state its message", None)]
    text = " ".join(str(title.get(k) or "") for k in ("text", "subtitle")).lower()
    words = lambda s: {w for w in re.findall(r"[a-z]{4,}", s.lower())}  # noqa: E731
    stop = {"that", "with", "this", "from", "have", "were", "which", "their", "map", "more", "than"}
    if text.strip() and not ((words(text) & words(plan.spec.get("message", ""))) - stop):
        return [finding("MAP-CART-013", "INFO", "the title shares no key words with the message; check that it states what the map shows", None)]
    return []


UI_TOKENS = ("label", "label_halo", "background", "land", "water", "frame", "legend_bg", "legend_frame", "no_data")
DATA_ROLES = ("lines", "points", "polygons", "proportional")      # never "context": the bundled context pack is drawn in page colours on purpose
DISTINCT_DELTA_E = limits.get("layers_delta_e_min")     # two data layers closer than this (worst colour-vision type) read as the same layer (5.24.0: data/limits.yaml)


def _data_color(l) -> tuple[str | None, str | None]:
    """(the color a single-symbol data layer is drawn in, the token name the spec asked for) or (None, None) for classified layers."""
    if l.role not in DATA_ROLES or getattr(l, "cls", None) is not None:
        return None, None
    sym = l.spec.get("symbol") or {}
    raw = sym.get("color") or sym.get("fill")
    color = getattr(l, "stroke", None) if l.kind == "line" else getattr(l, "fill", None)
    return color, (str(raw) if raw else None)


def _drawn_color(l, tokens) -> str | None:
    """The color as the reader sees it: a see-through polygon fill is mixed with the land under it."""
    color, _ = _data_color(l)
    if color and l.kind == "polygon" and float(getattr(l, "fill_opacity", 1.0) or 1.0) < 1:
        return cl.mix(tokens["land"], color, float(l.fill_opacity))
    return color


def label_only(l) -> bool:
    """3.4.0: a layer drawn as names alone (`symbol: {shape: none}` or role labels) shows no symbol: no colour to clash and the
    label colour is its own to take."""
    sym = (getattr(l, "spec", None) or {}).get("symbol") or {}
    return str(sym.get("shape") or "").lower() == "none" or getattr(l, "role", None) == "labels"


def _shape_key(l) -> tuple:
    sym = (getattr(l, "spec", None) or {}).get("symbol") or {}
    return (str(sym.get("shape") or "circle").lower(), str(sym.get("fill") or "").lower() == "none")


_WATER = re.compile(r"\b(water|lakes?|lochs?|loughs?|rivers?|sea|seas|ocean|bays?|reservoirs?|canals?|streams?|ponds?|lagoons?)\b", re.IGNORECASE)


def _is_water(l) -> bool:
    sp = getattr(l, "spec", None) or {}
    return sp.get("water") is True or bool(_WATER.search(" ".join(str(x or "") for x in (str(l.id).replace("_", " ").replace("-", " "), sp.get("name"), (sp.get("legend") or {}).get("title") if isinstance(sp.get("legend"), dict) else ""))))


def check_015(plan) -> list[dict]:
    """A data layer is drawn in a page or text color (label, background, land, frame, no data...), not the brand palette."""
    out = []
    t = plan.tokens
    ui = {t[k].upper(): k for k in UI_TOKENS if isinstance(t.get(k), str)}
    import schematic as _sch
    from a11y_lint import _ringed
    for l in plan.layers:
        if label_only(l) or _sch.is_station_layer(l):      # 5.23.0: a schematic's stations are drawn in ink and paper, as metro maps are
            continue
        color, raw = _data_color(l)
        if not color or (not raw and l.kind == "polygon"):        # an unfilled polygon layer is an outline over the land on purpose
            continue
        name = raw[len("@brand."):] if raw and raw.startswith("@brand.") else None
        hit = name if name in UI_TOKENS else ui.get(color.upper()) if not name else None
        if hit and getattr(l, "emphasis", "primary") == "background":
            continue                                       # a coastline kept in the background is ground, and the frame's grey is what ground is drawn in
        if l.kind == "point" and hit == "background" and _ringed(l, t["land"]):
            continue                                       # a stop of a transit map: a white dot read by its ring
        if hit == "water" and _is_water(l):
            continue                                       # 5.29.0 (first pass 64-66): lochs are drawn as the sea is
        if hit:
            out.append(finding("MAP-CART-015", "WARN", f"layer '{l.id}' is drawn in the brand's {hit} color, which is a page or text color, not a data color; "
                               "use the palette: @brand.categorical.N, @brand.status.*, @brand.accent, or leave the color out and the next free palette color is used", hit))
    return out


def _as_drawn(l, tokens):
    """The colour a layer would be drawn in if it were given another one: a layer that steps back is mixed with the land at its own strength.
    None for a layer at full strength, whose colours are drawn as they are."""
    import map_emphasis as me
    import map_plan as mp
    k = me.OPACITY.get(getattr(l, "emphasis", "primary"), 1.0)
    own = str((l.spec.get("symbol") or {}).get("color") or "")
    if k >= 1 or (own and str(_data_color(l)[0]).upper() == str(mp.resolve_color(own, tokens, l.id)).upper()):
        return None
    return lambda c: cl.mix(tokens["land"], c, k)


def brand_alternative(tokens: dict, against: list[str], floor: float = DISTINCT_DELTA_E, drawn=None) -> tuple[str, str] | None:
    """1.14.0: the brand colour (a categorical or status token) that stays most distinct from every colour in `against` under
    normal vision and the three colour-vision types, as (token, hex), when it clears `floor`; else None. The warnings name it, so the fix is
    one line of the MapSpec, not a search through the palette. `drawn` turns a colour into the one the layer would be seen in."""
    taken = {str(a).upper() for a in against}
    # 5.29.0 (first pass 48-60): a status colour says good or bad, so it is offered only where no colour of the palette stands apart
    for cands in ([(f"@brand.categorical.{i}", c) for i, c in enumerate(tokens.get("categorical") or [])],
                  [(f"@brand.status.{k}", c) for k, c in (tokens.get("status") or {}).items()]):
        best = None
        for tok, c in cands:
            seen = drawn(c) if drawn else c
            if str(seen).upper() in taken:
                continue
            d = min((cl.cvd_min_delta_e(seen, a) for a in against), default=99.0)
            if best is None or d > best[2]:
                best = (tok, c, d)
        if best and best[2] >= floor:
            return best[0], best[1]
    return None


SIZE_STEP = limits.get("dot_size_step_min")   # two dots whose diameters differ by this much are told apart by their size


def check_016(plan) -> list[dict]:
    """Two single-symbol data layers share a color or are too close to tell apart. 1.14.0: the message names a brand colour that would not.
    5.25.7 (run 16, item 48.16): the colours were suggested one clash at a time and checked against background lines that are in no key, so
    each fix met the next clash; every clash is now solved together (each layer to change gets its own colour, distinct from the keyed
    layers' colours and from each other) and every finding gives the whole set."""
    out = []
    seen: list[tuple[str, str]] = []
    shape = {l.id: _shape_key(l) for l in plan.layers}
    point = {l.id: getattr(l, "kind", None) == "point" for l in plan.layers}
    import look_lint
    size = {l.id: look_lint._point_d(l) if point[l.id] else 0.0 for l in plan.layers}
    kind = {l.id: "area" if l.kind == "polygon" and not look_lint._no_fill(l) else "line" if l.kind in ("polygon", "line") else str(l.kind) for l in plan.layers}
    # 1.16.0: the parts of one structure (stands, wall, roof) share a `group` and are meant to read as one; a layer left out
    # of the legend is never told apart from another in it
    grp = {l.id: (l.spec or {}).get("group") for l in plan.layers}
    keyed = {l.id: ((l.spec or {}).get("legend") or {}).get("include", True) is not False if isinstance((l.spec or {}).get("legend"), (dict, type(None)))
             else (l.spec or {}).get("legend") is not False for l in plan.layers}
    every = [c for c in (_drawn_color(l, plan.tokens) for l in plan.layers if not label_only(l) and keyed.get(l.id, True)) if c]
    every += [c for l in plan.layers if keyed.get(l.id, True) for c in (getattr(l, "colors", None) or []) if isinstance(c, str)]   # 3.4.0: class colours too
    clashes: list[tuple[str, str, float]] = []
    color_of: dict = {}
    for l in plan.layers:
        color = _drawn_color(l, plan.tokens)
        if not color or label_only(l):
            continue
        color_of[l.id] = color
        for other_id, other in seen:
            if (grp.get(l.id) and grp.get(l.id) == grp.get(other_id)) or not keyed.get(l.id, True) or not keyed.get(other_id, True):
                continue
            if {kind[l.id], kind[other_id]} in ({"point", "line"}, {"line", "area"}):
                continue                                  # a dot is no road and a street is no building, in the key as on the map
            if point.get(l.id) and point.get(other_id) and shape[l.id] != shape[other_id]:
                continue                                  # 3.4.0: a triangle beside a circle, a ring beside a dot, is told apart by its shape
            if point.get(l.id) and point.get(other_id) and max(size[l.id], size[other_id]) >= SIZE_STEP * min(size[l.id], size[other_id]) > 0:
                continue                                  # 5.29.0 (first pass 23-25): magnitude 6 at 5 pt and 7 at 8 pt are steps of one measure
            d = cl.cvd_min_delta_e(color, other)
            if d < DISTINCT_DELTA_E:
                clashes.append((other_id, l.id, d))
        seen.append((l.id, color))
    if not clashes:
        return out
    change = list(dict.fromkeys(b for _a, b, _d in clashes))
    keep = [c for lid, c in color_of.items() if lid not in change and keyed.get(lid, True)]
    keep += [c for l in plan.layers if keyed.get(l.id, True) for c in (getattr(l, "colors", None) or []) if isinstance(c, str)]
    plan_: dict = {}
    by_id = {l.id: l for l in plan.layers}
    for lid in change:
        others = keep + [c for _t, c in plan_.values()]
        # a layer that steps back is seen paler than the token named: the advice was one the layer already followed
        alt = brand_alternative(plan.tokens, others, drawn=_as_drawn(by_id[lid], plan.tokens))
        if alt is None and (alt := brand_alternative(plan.tokens, others)):
            alt = (f"{alt[0]} with emphasis: primary", alt[1])
        if alt is None:
            plan_ = {}
            break
        plan_[lid] = alt
    whole = ("; ".join(f"'{lid}' {t} ({c})" for lid, (t, c) in plan_.items()) + (" together, distinct from each other and the other keyed colours"
             if len(plan_) > 1 else ", which stays distinct from the map's other keyed colours")) if plan_ else ""
    for a, b, d in clashes:
        hint = (f"give {whole}" if plan_ else "give one of them another palette color")
        out.append(finding("MAP-CART-016", "WARN", f"layers '{a}' and '{b}' have colors too close to tell apart (delta E {d:.0f} under colour-vision simulation); "
                           + hint, [a, b]))
    return out


RASTER_HUE_SHARE = 0.3        # 5.20.0: a point colour within DISTINCT_DELTA_E of this share of a raster's colours is lost on it


def _raster_colors(l) -> list[str]:
    """The colours a raster layer is drawn in, read from its key: the classes' fills, or the ramp's stops (5.20.0)."""
    b = getattr(l, "legend_block", None) or {}
    if b.get("kind") == "ramp":
        return [c for c in b.get("stops") or [] if isinstance(c, str)]
    return [it.get("fill") for it in b.get("items") or [] if isinstance(it.get("fill"), str) and it.get("fill", "").startswith("#")]


AREA_INK_FEW = 0.1        # 5.25.12: the largest tenth of a choropleth's areas...
AREA_INK_SHARE = 0.5      # ...holding this share of its drawn area in the top class is said (MAP-CART-009 INFO)


def check_area_ink(plan) -> list[dict]:
    """5.25.12 (run 19, issues 56-8 / 56-15): Maricopa's tracts drawn to the county: a few large, thinly settled rural tracts in the darkest
    class took most of the ink, and the metro core, where the households are, was small. Says so, with the levers that answer it (a box on
    the core, or a count drawn as dots). Not under the classic look."""
    out = []
    if getattr(plan, "look", "classic") == "classic":
        return out
    for l in plan.layers:
        c = l.cls
        if l.role != "choropleth" or c is None or getattr(c, "kind", "") != "numeric" or len(l.gdf) < 40:
            continue
        a = _areas(l, plan.crs)
        asg = np.asarray(getattr(c, "assigned", []))
        if a is None or len(asg) != len(a) or not np.isfinite(a).all() or a.sum() <= 0:
            continue
        top = asg == (c.k - 1)
        if not top.any():
            continue
        cut = np.quantile(a, 1 - AREA_INK_FEW)
        big = a >= cut
        share = float(a[top & big].sum() / max(1e-12, a[top].sum()))
        if share >= AREA_INK_SHARE and (top & big).sum() < top.sum() / 2:
            out.append(finding("MAP-CART-009", "INFO", f"layer '{l.id}': {int((top & big).sum())} of its largest areas hold {share:.0%} of the top class's "
                               f"ink, though they are {int((top & big).sum())} of {int(top.sum())} areas in that class; the eye goes to the empty "
                               "land. Frame the dense part (extent.bbox) or draw a count as dots", round(share, 3)))
    return out


def check_048(plan) -> list[dict]:
    """5.20.0 (run day 1, item 2): a point or line layer of one colour drawn over a raster in the same hue (Metro stations in @brand.accent on
    the GHSL sequential ramp) vanishes into it, and nothing said so. WARN when the colour is within DISTINCT_DELTA_E (worst colour-vision
    type) of RASTER_HUE_SHARE or more of the raster's colours; the message names a brand colour that stays apart from them."""
    out = []
    rasters = [(l, _raster_colors(l)) for l in getattr(plan, "layers", None) or [] if getattr(l, "kind", None) == "raster" and getattr(l, "draw", True) is not False]
    rasters = [(r, cs) for r, cs in rasters if cs]
    if not rasters:
        return out
    for l in plan.layers:
        if getattr(l, "kind", None) not in ("point", "line") or label_only(l) or getattr(l, "legend_only", False):
            continue
        color = _drawn_color(l, plan.tokens)
        if not color:
            continue
        for r, cs in rasters:
            near = [c for c in cs if cl.cvd_min_delta_e(color, c) < DISTINCT_DELTA_E]
            if len(near) >= max(1, RASTER_HUE_SHARE * len(cs)):
                alt = brand_alternative(plan.tokens, cs)
                # 5.25.10 (run day 18, 54-15): the hint names the key that takes the colour (style: and color: were tried and ignored)
                hint = (f"give '{l.id}' {alt[0]} ({alt[1]}), which stays apart from the raster's colours: gmap.py set symbol.color={alt[0]} --layer {l.id}" if alt
                        else "give it a colour of another hue, or a dark casing (symbol.stroke)")
                out.append(finding("MAP-CART-048", "WARN", f"layer '{l.id}' ({color}) is drawn over raster '{r.id}' in colours too close to its own "
                                   f"({len(near)} of {len(cs)} within delta E {DISTINCT_DELTA_E:g}): it is lost on the raster; " + hint, [l.id, r.id]))
                break
    return out


BORDER_TOL_MM = 0.3           # 5.7.0: an element's box may touch the map's border by this much (a frame line's width)
CREDITS_GROUP = "gm-footer"   # the one group allowed outside the border: the source credits, the date and their small print


def _inside(r, fr, tol: float = BORDER_TOL_MM) -> bool:
    return r[0] >= fr[0] - tol and r[1] >= fr[1] - tol and r[2] <= fr[2] + tol and r[3] <= fr[3] + tol


def check_046(plan, report: dict | None, svg: str | None) -> list[dict]:
    """MAP-CART-046 (5.7.0), what a map is: everything within its border. The title, subtitle, logo, legend, locator, north arrow, scale
    bar, callouts, figures (a detail inset, a section, a strip, a data table) and any banner sit inside the map frame; outside it there is
    only the small print of the credits (sources, the date, the projection, a disclaimer or trademark line, 'Data as of', and the logo a
    data licence requires beside its credit). BLOCK when an element's box leaves the frame or the brand logo is drawn in the credits band;
    a title set above the map with `elements.title.placement: outside` is the one opt-out, and is said (INFO)."""
    out: list[dict] = []
    rep = report or {}
    fr = ((rep.get("map_window") or {}).get("rect_mm"))
    if not fr:
        return out
    boxes = [(f"the {k.replace('_', ' ')}", v.get("rect_mm")) for k, v in (rep.get("overlays") or {}).items() if isinstance(v, dict)]
    boxes += [(f"callout {c.get('n')}", c.get("box_mm")) for c in (rep.get("callouts") or []) if isinstance(c, dict)]
    boxes += [(f"figure {i + 1}", [r[0], r[1], r[0] + r[2], r[1] + r[3]]) for i, r in enumerate(rep.get("figures") or []) if len(r) == 4]
    bad = [name for name, r in boxes if r and len(r) == 4 and not _inside(r, fr)]
    if svg and f'class="{CREDITS_GROUP}"' in svg and 'class="gm-logo"' in svg:
        try:
            from lxml import etree
            root = etree.fromstring(svg.encode("utf-8"), etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
            ns = "{http://www.w3.org/2000/svg}"
            for g in root.iter(f"{ns}g"):
                if (g.get("class") or "") == CREDITS_GROUP and any("gm-logo" in (e.get("class") or "") for e in g.iter()):
                    bad.append("the brand logo (in the credits band)")
                    break
        except Exception:  # noqa: BLE001 - an SVG that cannot be read here is checked by the output lint
            pass
    if bad:
        out.append({"id": "MAP-CART-046", "severity": "BLOCK", "detail": {"outside": bad, "frame_mm": fr},
                    "message": f"{', '.join(bad)} sit(s) outside the map's border. A map is everything within its border: only the source "
                               "credits and the date of production may be outside it; move the element into the map (its position) or leave it off"})
    t_el = ((plan.spec.get("elements") or {}).get("title") or {}) if getattr(plan, "spec", None) else {}
    if t_el.get("placement") == "outside" and t_el.get("on", True) is not False:
        out.append({"id": "MAP-CART-046", "severity": "INFO", "detail": {"opt_out": "elements.title.placement: outside"},
                    "message": "the title sits above the map's border, as elements.title.placement: outside asks; by the plugin's definition a "
                               "map is everything within its border, so leave placement out to set the title inside the map"})
    return out


PICTURE_DE_MIN = 12.0       # 5.12.0 (A4): a data fill closer than this (delta E) to the picture under it blends into it


def check_047(plan) -> list[dict]:
    """5.12.0 (A4): an area layer's fill within PICTURE_DE_MIN of the median colour
    of the imagery under the map is hard to tell from the picture. WARN, with the fixes."""
    import colorlib as cl
    out = []
    pics = [l for l in getattr(plan, "layers", []) or [] if getattr(l, "role", None) == "raster" and (getattr(l, "raster", None) or {}).get("median_rgb")]
    if not pics:
        return out
    med = cl.rgb_to_hex([v / 255 for v in pics[0].raster["median_rgb"]])
    for l in plan.layers:
        if getattr(l, "kind", None) != "polygon" or getattr(l, "role", None) in ("raster", "context") or not getattr(l, "fill", None):
            continue
        fills = list(getattr(l, "colors", None) or []) or [l.fill]
        for c in fills:
            try:
                de = cl.delta_e(c, med)
            except ValueError:
                continue
            if de < PICTURE_DE_MIN:
                out.append(finding("MAP-CART-047", "WARN", f"layer '{l.id}': its fill {c} is only {de:.0f} (delta E) from the picture under it ({med}); "
                                   "it blends into the imagery. Mute the picture (raster.treatment: muted), give the layer an edge, or use another "
                                   "brand colour", {"layer": l.id, "delta_e": round(de, 1)}))
                break
    return out


def lint_plan(plan, report: dict | None = None, svg: str | None = None) -> list[dict]:
    """`svg` is the rendered map, for the rules that read the output back (MAP-CART-019)."""
    out: list[dict] = []
    for fn in (check_001, check_001_bivariate, check_002, check_003, check_004, check_008, check_010, check_013, check_015, check_016, check_018, check_047, check_048, check_area_ink):
        out += fn(plan)
    for fn in (check_009, check_011, check_012, check_024, check_025):
        out += fn(plan, report)
    out += check_007(report) + check_017(report) + check_019(plan, svg) + check_042(report) + check_046(plan, report, svg)
    import look_lint                                      # 0.22.0: the visual hierarchy checks (MAP-CART-029 to 035), not under classic
    out += look_lint.lint(plan, report, svg)
    return out
