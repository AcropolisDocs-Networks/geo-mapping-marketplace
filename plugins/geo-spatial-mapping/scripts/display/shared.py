"""display.shared: one set of classes for several pictures of one measure, so a colour means the same on each.

    of_compare(plan)           the two sides of a compare that show the same measure, on the values of both
    of_panels(plans)           a layer that two or more panels of a sheet have, on the values of all of them
    of_pages(plan, l, shown)   the layer an atlas pages through, on the rows its pages show
    give(ly, shared)           the classes written into one picture's copy of the layer
    alike(plans)               whether every picture came out with the same classes and colours
    panel_notes(plans, names)  the note of the one key a sheet draws for all its panels
"""
from __future__ import annotations

import copy

import numpy as np

import classify as cf
from display import classes


def _among(plan, l, rows) -> dict | None:
    """The classes of a numeric layer over other rows than its own, by its own scheme; None when they cannot be classed."""
    held, one = copy.copy(plan), copy.copy(l)
    held.notes, held.findings, one.notes, one.gdf = [], [], [], rows
    one.spec = {**l.spec, "classification": {k: v for k, v in (l.spec.get("classification") or {}).items() if k not in ("normalize", "denominator", "per")}}
    c = one.spec["classification"]
    method = cf.ALIASES.get(c.get("method", l.cls.method), c.get("method", l.cls.method))
    c.setdefault("classes", l.cls.k)
    try:
        res, _kind = classes.of_numbers(held, one, c, l.value_field, method)
    except (cf.ClassifyError, ValueError):
        return None
    return _edges(l, res) if _parts(res.edges) else None


def _parts(edges) -> bool:
    return len(edges or []) > 1 and all(b > a for a, b in zip(edges, edges[1:]))


def _edges(l, res) -> dict:
    asked = l.spec.get("value_field")                       # a field that is divided on the way is classed under another name than the MapSpec's
    return {"layer": l.id, "field": l.value_field, **({"of": asked} if asked else {}), "edges": [float(e) for e in res.edges], "decimals": int(res.decimals), "integer_data": bool(res.integer_data), "method": res.method,
            **({"label_style": "integer"} if getattr(res, "stepped", False) else {})}


def _compare_measure(l) -> tuple | None:
    """What a side of a swipe compare measures, for telling whether two sides show the same thing: the unit or legend title written on it."""
    ly = l.spec
    c = ly.get("classification") or {}
    if not l.value_field or l.gdf is None or l.value_field not in l.gdf.columns or l.gdf[l.value_field].dtype.kind not in "iuf":
        return None
    if any(c.get(k) for k in ("edges", "normalize", "denominator")) or str(c.get("method") or "") == "categorical":
        return None
    units = ly.get("units") if isinstance(ly.get("units"), dict) else {}
    said = c.get("breaks") or units.get(l.value_field) or (ly.get("legend") or {}).get("title")
    return (l.role, l.kind, str(said).strip().lower()) if said else None


def of_compare(plan) -> None:
    """The two sides of a compare that show the same measure (the same breaks, units or legend title) are classed together, on the values of
    both: classed each by its own, one shade means two numbers and the swipe hides the change it is for. Classes written with their edges
    are left as they are."""
    cmp_ = (plan.spec.get("webmap") or {}).get("compare")
    if not isinstance(cmp_, dict):
        return
    by_id = {l.id: l for l in plan.layers}
    left, right = ([by_id[x] for x in cmp_.get(side) or [] if x in by_id] for side in ("left", "right"))
    for a in left:
        b = next((x for x in right if _compare_measure(x) and _compare_measure(x) == _compare_measure(a)), None)
        if b is None:
            continue
        ca, cb = a.spec.get("classification") or {}, b.spec.get("classification") or {}
        if ca and cb and ca != cb:                       # two different schemes, both written: the person's choice
            continue
        c = dict(ca or cb)
        vals = np.concatenate([x.gdf[x.value_field].to_numpy(dtype="float64", na_value=np.nan) for x in (a, b)])
        vals = vals[np.isfinite(vals)]
        if vals.size < 2 or np.unique(vals).size < 2:
            continue
        if not c.get("breaks") and str(c.get("method") or "auto").lower() == "auto":
            c = {**c, **classes.auto_classes(vals, explicit=c, tail_split=True)}
        method = str(c.get("method") or "manual")
        form, breaks = cf.year_classes(c.get("format"), a.value_field, vals, c.get("breaks"))
        try:
            res = cf.classify(vals, cf.ALIASES.get(method, method), int(c.get("classes") or classes.default_classes()), breaks,
                              cf.number_format(form), rounding=c.get("rounding", cf.DEFAULT_ROUNDING))
        except cf.ClassifyError as ex:
            plan.notes.append(f"layers '{a.id}' and '{b.id}': the two sides of the swipe keep their own classes ({ex})")
            continue
        if res.kind == "categorical" or not len(getattr(res, "edges", None) or []):
            continue
        shared = {**{k: v for k, v in c.items() if k not in ("breaks", "classes", "_why")}, "method": method, "edges": [float(e) for e in res.edges],
                  "integer_data": bool(np.all(vals == np.round(vals))),
                  "decimals": int(res.decimals)}
        for x in (a, b):
            x.spec["classification"] = dict(shared)
        plan.notes.append(f"layers '{a.id}' and '{b.id}': one set of classes for both sides of the swipe, from the values of both")


def of_panels(plans: list) -> list[dict]:
    """The classes of each numeric layer that two or more panels have, by the first panel's scheme. One that cannot be classed so keeps each
    panel's own classes."""
    import pandas as pd
    seen: dict = {}
    for plan in plans:
        for l in plan.layers:
            if getattr(l.cls, "kind", "") == "numeric" and l.value_field and l.value_field in l.gdf.columns:
                seen.setdefault((l.id, l.value_field), []).append((plan, l))
    out = [_among(*own[0], pd.concat([l.gdf[[f]] for _p, l in own], ignore_index=True)) for (_id, f), own in seen.items() if len(own) > 1]
    return [x for x in out if x]


def of_pages(plan, l, shown=None) -> dict | None:
    """The classes every page of an atlas takes. Classed on every row of the file, half the classes and both ends of the key can belong to
    places on no page, so where the pages leave rows out (`shown`, one answer a row) the classes come from those they show. A layer of two
    measures shares both axes; a layer of categories shares their order, the ones a page lacks included, so each keeps its colour. None
    for a layer with nothing to share, {"one_value": True} for classes that hold a single value and cannot be used on a part of the rows."""
    res = l.cls
    kind = getattr(res, "kind", "") if res is not None else ""
    if kind == "bivariate":
        b = (l.symbol or {}).get("_bivariate") or {}
        return {"layer": l.id, "bivariate": {ax: {k: b[ax][k] for k in ("edges", "decimals", "integer_data")} for ax in ("x", "y")},
                "edges": b["x"]["edges"] + b["y"]["edges"], "decimals": max(b["x"]["decimals"], b["y"]["decimals"])}
    if kind == "categorical" and res.categories:
        return {"layer": l.id, "categorical": {"order": list(res.categories)}, **_water(plan, l)}
    if kind != "numeric" or not res.edges:
        return None
    if not _parts(res.edges):
        return {"one_value": True}
    own = l.spec.get("classification") or {}
    part = shown is not None and not own.get("edges") and 0 < int(np.sum(shown)) < len(l.gdf)
    return {**((_among(plan, l, l.gdf[np.asarray(shown, dtype=bool)]) if part else None) or _edges(l, res)), **_water(plan, l)}


def _water(plan, l) -> dict:
    """Whether the classes of the map of all the values are held off the water's colour: every page then does, or none, so an inland page and
    a coastal one draw a class in one colour."""
    import map_plan as mp
    return {"apart_from_water": bool(mp.water_near(plan, l))} if getattr(l, "kind", None) == "polygon" else {}


def give(ly: dict, shared: dict | None) -> None:
    """Write shared classes into one picture's copy of the layer they were made for."""
    if not shared or shared["layer"] != ly.get("id") or shared.get("of", ly.get("value_field")) != ly.get("value_field"):
        return
    if shared.get("bivariate"):
        bv = dict(ly.get("bivariate") or {})
        for ax, e in shared["bivariate"].items():
            a = {"field": bv.get(ax)} if isinstance(bv.get(ax), str) else dict(bv.get(ax) or {})
            bv[ax] = {**{k: v for k, v in a.items() if k != "breaks"}, **e}
        ly["bivariate"] = bv
        return
    c = dict(ly.get("classification") or ({"method": "categorical"} if shared.get("categorical") else {}))
    if shared.get("categorical"):
        c.update(order=list(shared["categorical"]["order"]), keep_absent=True)
    else:
        c.update({k: shared[k] for k in ("edges", "decimals", "integer_data", "label_style") if k in shared})
        c.pop("breaks", None)
    if shared.get("apart_from_water") is not None:
        c["apart_from_water"] = shared["apart_from_water"]
    ly["classification"] = c


def alike(plans: dict) -> list:
    """The names of the pictures whose classes or colours are not those of the first; [] when all agree. `plans`: {name: plan}."""
    looks = {n: [(l.id, tuple(getattr(l.cls, "edges", None) or getattr(l.cls, "categories", None) or ()), tuple(l.colors or ())) for l in p.layers if l.cls is not None]
             for n, p in plans.items()}
    first = next(iter(looks.values()), None)
    return [n for n, x in looks.items() if x != first]


def panel_notes(plans: list, names: list | None = None) -> None:
    """The one key of a sheet is drawn from its first panel. Where the panels' notes for a layer differ, that panel's note names each
    panel's own, by its caption or its number."""
    by: dict = {}
    for k, plan in enumerate(plans):
        for l in plan.layers:
            n = str((l.legend_block or {}).get("note") or "").strip()
            if n:
                by.setdefault(l.id, []).append((k, n))

    def name(k: int) -> str:
        return str(names[k]).split(":")[0].strip() if names and k < len(names) and names[k] else f"Panel {k + 1}"
    for l in plans[0].layers:
        ns = by.get(l.id) or []
        if len({n for _k, n in ns}) > 1 and l.legend_block:
            l.legend_block = {**l.legend_block, "note": "; ".join(f"{name(k)}: {n}" for k, n in ns)}
