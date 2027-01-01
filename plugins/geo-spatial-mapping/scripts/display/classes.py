"""display.classes: which classes a layer has, decided once for every surface.

    settle(plan, l)            a layer's classes, their words, their shapes and their colours, from its values and its classification block
    scheme(plan, l, field)     the classification block as it is applied: the policy's method and count where the MapSpec names none
    of_names, of_numbers       the classes of a field of categories, and of a field of numbers (divided, scaled, broken, centred)
    cells(plan, l, res)        what the class of zeros of an H3 grid is drawn as

The colours come from display.class_colours. Every surface reads `l.cls`, `l.colors` and `l.class_shapes`; none works a break or a class
colour out again.
"""
from __future__ import annotations

import re

import numpy as np

import classify as cf
import geom as gk
import gmap_common as gc
import limits
import map_plan as mp
import policy
from display import class_colours
from display import key as mapkey


# ------------------------------------------------------------------------------------------------------------- the classification block
def default_class_method() -> str:
    """A layer's classification method when it names none."""
    return str(_policy("classification.method", "auto"))


def default_classes() -> int:
    """The classes of a method written with no count."""
    return int(_policy("classification.count", 5))


def _policy(key: str, fallback):
    try:
        v = policy.default_of(key)
    except Exception:  # noqa: BLE001 - no policy file here: the fallback
        v = None
    return fallback if v is None else v


def scheme(plan, l, field: str) -> dict:
    """The classification block as it is applied, written back to the layer: a method the MapSpec leaves out is the policy's, `auto` is
    settled on the values, and breaks written without a method are manual ones."""
    ly = l.spec
    c = ly["classification"]
    has = field in l.gdf.columns
    if "method" not in c and not c.get("breaks") and not c.get("edges") and default_class_method() == "auto" and has:
        c = ly["classification"] = {**c, "method": "auto"}
    if str(c.get("method") or "").lower() == "auto" and has:
        # the tail split's breaks are values, so a field that normalize or a denominator divides takes them from the divided values later
        divided = bool(c.get("normalize") or c.get("denominator"))
        tail = plan.look != "classic"
        c = ly["classification"] = {**c, **auto_classes(l.gdf[field], explicit=c, tail_split=tail and not divided)}
        if tail and divided and c.get("method") == "quantile":
            c["_tail_after"] = True
        plan.notes.append(f"layer '{l.id}': classification auto chose {c['method']}, {c.get('classes', default_classes())} classes ({c.pop('_why', '')})")
    if c.get("breaks") and not c.get("method"):
        c = ly["classification"] = {**c, "method": "manual"}
    return c


def method_of(plan, l, c: dict, field: str) -> str:
    """The method by its own name. Edges written with no method leave a field of a few whole numbers one class a value."""
    method = cf.ALIASES.get(c.get("method", "quantile"), c.get("method", "quantile"))
    if "method" in c or c.get("breaks") or c.get("edges") or c.get("classes") or field not in l.gdf.columns:
        return method
    try:
        v = l.gdf[field].to_numpy(dtype="float64", na_value=np.nan)
    except (TypeError, ValueError):
        return method
    v = v[np.isfinite(v)]
    if v.size and np.all(v == np.round(v)) and 2 <= np.unique(v).size <= cf.DISCRETE_AUTO:
        plan.notes.append(f"layer '{l.id}': '{field}' holds {np.unique(v).size} whole-number values; one class each (classification.method: discrete)")
        return "discrete"
    return method


def settle(plan, l) -> None:
    """The classes of a layer: which they are, what they are called, which symbol and which colour each takes. What every surface draws and
    every key states is read from what this leaves on the layer."""
    c, field = scheme(plan, l, l.value_field), l.value_field
    method = method_of(plan, l, c, field)
    if method == "categorical":
        res, kind = of_names(plan, l, c, field), "categorical"
    else:
        res, kind = of_numbers(plan, l, c, field, method)
        c = l.spec["classification"]
    colors, palette_kind = class_colours.choose(plan, l, res, kind, c)
    if res.kind != "categorical":
        number_words(plan, l, res, c)
    l.class_shapes = shapes_of(l, res, c) or l.class_shapes
    l.cls, l.colors, l.palette_kind = res, class_colours.ground_classes(plan, l, res, c, colors), palette_kind
    if res.nodata and res.kind != "categorical" and l.colors:
        class_colours.nodata_apart(plan, l)
    plan.palette_reports[l.id] = cf.palette_report(l.colors, plan.tokens["background"])
    l.notes += res.notes
    mapkey.of_classes(plan, l, c)
    if (l.spec.get("source") or {}).get("type") == "h3":
        cells(plan, l, res)


# ------------------------------------------------------------------------------------------------------------- a field of categories
def of_names(plan, l, c: dict, field: str):
    """The classes of a categorical field: which values have a class of their own, in which order, and what each is called."""
    order = _order_of(plan, l, c, field)
    named = named_categories(l, l.spec, field, c)
    cap, have = _room(plan, l, c, field, named)
    res = cf.classify(l.gdf[field].tolist(), "categorical", order=order, max_categories=cap, keep_absent=bool(c.get("keep_absent")))
    lost = [x for x in named if x not in res.categories]
    if lost:
        plan.findings.append({"id": "MAP-CART-004", "severity": "WARN", "layer": l.id,
                              "message": f"layer '{l.id}': {', '.join(lost[:6])} {'is' if len(lost) == 1 else 'are'} named in the MapSpec and still drawn as 'Other': "
                                         f"the brand has {have} colours to tell categories apart" + (f" and max_categories is {c['max_categories']}" if c.get("max_categories") is not None else "")
                                         + "; name fewer, or give classification.colors"})
    _category_words(l, res, c, field)
    return res


def _order_of(plan, l, c: dict, field: str):
    """The order of the categories: as written; else ordered values by their numbers, values that start with a year in time order, and
    numbered names of one pattern ("District 2", "District 9") by their number; else None, and _categorical_order ranks them."""
    order = c.get("order")
    if isinstance(order, list) and order and not c.get("keep_absent"):        # an atlas's shared order names absent values on purpose
        have = set(map(str, l.gdf[field].dropna().unique()))
        miss = [str(x) for x in order if str(x) not in have]
        if miss:
            plan.findings.append({"id": "MAP-SPEC-016", "severity": "WARN", "layer": l.id,
                                  "message": f"layer '{l.id}': classification.order names {len(miss)} value(s) not in '{field}': "
                                             + ", ".join(miss[:6]) + (" ..." if len(miss) > 6 else "")})
    if order is None and c.get("ordered") is True:
        order = cf.natural_order(l.gdf[field].tolist())
    if order is None and c.get("ordered") is None:
        if cf.year_led(l.gdf[field].tolist()):
            order = cf.natural_order(l.gdf[field].tolist())
            l.notes.append("classes that start with a year are listed in time order")
        elif not c.get("labels"):
            vals = [str(x) for x in l.gdf[field].dropna().unique()]
            number = re.compile(r"(?:^|\D)(\d+)(?:\D|$)")
            most = max(cf.MAX_CATEGORIES, int(c.get("max_categories") or 0), len(c.get("colors") or []))
            if 2 <= len(vals) <= max(most, limits.get("categories_drawn_max")) and len({re.sub(r"\d+", "#", x) for x in vals}) == 1 and all(number.search(x) for x in vals):
                order = cf.natural_order(l.gdf[field].tolist())
    return _categorical_order(l, l.spec, field, order, int(c.get("max_categories", cf.MAX_CATEGORIES)))


def _room(plan, l, c: dict, field: str, named: list[str]) -> tuple[int, int]:
    """(how many categories get a class, how many colours the brand has to tell them apart). As many as are asked for (max_categories, the
    colours given, the categories the MapSpec names), and every category when they are few enough to read in a key and the brand can colour
    each: a grey 'Other' that stands for two of nine districts hides what the map is about."""
    given = c["colors"] if isinstance(c.get("colors"), list) and c["colors"] else None
    most = c.get("max_categories")
    cap = int(most) if most is not None else len(given) if given else cf.MAX_CATEGORIES
    palette = (plan.tokens or {}).get("categorical") or []
    have = len(given) if given else len(palette) or cap
    total = int(l.gdf[field].nunique())
    need = len(named) + (1 if total > len(named) else 0)
    why = f"max_categories {most}"
    want = most
    if most is None and not given and plan.tokens:
        if total > min(cap, have) and total <= limits.get("categories_drawn_max") and len(cf.extended_categorical(plan.tokens, total, partial=True) or []) >= total:
            want, why = total, f"{total} categories"
        elif named and need > min(cap, have):
            want, why = need, f"{need} classes named in the MapSpec (with Other)"
        cap = want or cap
    if not given and want is not None and cap > have and plan.tokens:
        wide = len(cf.extended_categorical(plan.tokens, cap, partial=True) or [])
        if wide > have:
            have = wide
            l.notes.append(f"layer '{l.id}': {why} is more than the {len(palette)} categorical colours; the rest come from the brand's status and ramp colours ({wide} in all)")
    return max(1, min(cap, have)), have


def _category_words(l, res, c: dict, field: str) -> None:
    """The display names of the categories: a mapping {value: name}, or a list in the order of `order`."""
    if isinstance(c.get("labels"), dict):
        names = {catkey(k): str(v) for k, v in c["labels"].items()}
        unknown = sorted(set(names) - {catkey(x) for x in res.labels})
        if unknown:
            raise mp.PlanError(f"MAP-SPEC-014: layer '{l.id}': classification.labels names {', '.join(unknown[:5])}, which are not categories "
                               f"of '{field}' ({', '.join(res.labels[:8])})", gc.EXIT_USAGE)
        res.labels = [names.get(catkey(x), str(x)) for x in res.labels]
    elif c.get("labels"):
        if len(c["labels"]) != res.k:
            raise mp.PlanError(f"layer '{l.id}': classification.labels has {len(c['labels'])} entries but there are {res.k} categories", gc.EXIT_USAGE)
        res.labels = [str(x) for x in c["labels"]]


def catkey(x) -> str:
    """A category written as a key: 0, '0' and 0.0 are one category (a float column reads 0 as 0.0)."""
    t = str(x).strip()
    try:
        f = float(t)
        return str(int(f)) if f == int(f) else t
    except (TypeError, ValueError, OverflowError):
        return t


def named_categories(l, ly: dict, vf: str, c: dict) -> list[str]:
    """The categories the MapSpec itself names, in its order: classification.order, then a highlight's `in` list, those the data has."""
    hl = ly.get("highlight") if isinstance(ly.get("highlight"), dict) else {}
    told = [str(x) for x in (c.get("order") if isinstance(c.get("order"), list) else [])]
    told += [str(x) for x in (hl.get("in") or [])] if hl.get("column") in (None, vf) else []
    present = set(map(str, l.gdf[vf].dropna().unique()))
    return [x for x in dict.fromkeys(told) if x in present]


def _categorical_order(l, ly: dict, vf: str, order, cap: int = 8):
    """The categories that keep a colour when there are more than the palette holds. A highlight's `in` list
    names them (the realms the message is about, not the polities with the most rows); otherwise polygons rank by the area they cover, not
    by how many rows they have (historical-basemaps' world file gave 'Polynesians' and 'Aceh' a colour on a Mediterranean map)."""
    c = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
    names = l.gdf[vf].dropna().astype(str)
    lead = [str(x) for x in order] if order is not None else named_categories(l, ly, vf, c)
    if order is not None and set(names) <= set(lead):
        return order
    if l.kind == "polygon" and names.nunique() > cap:         # only when some must go into Other: the rest keep their order
        try:
            import pandas as pd
            area = pd.Series(gk.areas_km2(l.gdf), index=l.gdf.index).groupby(l.gdf[vf].astype(str)).sum().sort_values(ascending=False)
            return lead + [str(x) for x in area.index if str(x) in set(names) - set(lead)]
        except Exception:  # noqa: BLE001 - an area that cannot be measured leaves the order to the row counts
            pass
    if order is not None:
        return order
    return lead + list(names[~names.isin(lead)].value_counts().index) if lead else None


def categorical_candidate(gdf) -> str | None:
    """A text column that would make a categorical choropleth: 2 to 12 different values, each area named ."""
    try:
        for c in gdf.columns:
            if c == gdf.geometry.name or str(gdf[c].dtype) not in ("object", "string", "str"):
                continue
            v = gdf[c].dropna().astype(str)
            if len(v) >= 2 and 2 <= v.nunique() <= 12:
                return str(c)
    except Exception:  # noqa: BLE001 - a hint only
        return None
    return None


# ------------------------------------------------------------------------------------------------------------- a field of numbers
def of_numbers(plan, l, c: dict, field: str, method: str) -> tuple:
    """(the classes of a numeric field, sequential or diverging). The values are divided and scaled first, as the block asks; then the edges
    given are used, or breaks are made, and a diverging scale is centred on its midpoint."""
    vals = l.gdf[field].to_numpy(dtype="float64", na_value=np.nan)
    if not np.isfinite(vals).any():
        raise mp.PlanError(f"layer '{l.id}': '{field}' holds no numbers", gc.EXIT_USAGE)
    if c.get("normalize"):                       # value / geodesic area, in place of a denominator column
        vals, field = normalize_layer(plan, l, field, str(c["normalize"]))
        # with no `per` the density is scaled by the power of ten that brings its middle value to 1 or more; per: 1 keeps it
        scale = c["per"] if c.get("per") not in (None, "auto") else title_per(l.title) or auto_per(vals)
        if c.get("per") not in (None, "auto") or scale > 1:
            vals, field = per_layer(plan, l, field, scale)
    elif c.get("denominator"):
        vals, field = denominate_layer(plan, l, field, str(c["denominator"]), c.get("per"))
    if c.pop("_tail_after", False) and method == "quantile":
        tb = tail_split_breaks(vals, int(c.get("classes", default_classes())))
        if tb:
            method = "manual"
            c = l.spec["classification"] = {**c, "method": "manual", "breaks": tb[0]}
            plan.notes.append(f"layer '{l.id}': the divided values have {tb[1]}")
    form, breaks = cf.year_classes(c.get("format") or (l.spec.get("legend") or {}).get("format"), field, vals, c.get("breaks"))
    fmt = cf.number_format(form)
    if c.get("edges"):                           # an atlas hands every map the same edges (MAP-CART-014)
        try:
            res = cf.classify_fixed(vals, c["edges"], int(c.get("decimals", 0)), fmt, bool(c.get("integer_data")), str(c.get("label_style") or "auto"), method=f"{method.replace('_', ' ')}, edges shared across the atlas")
        except cf.ClassifyError as ex:
            raise mp.PlanError(f"layer '{l.id}': {ex}", gc.EXIT_USAGE) from None
    else:
        res = cf.classify(vals, method, int(c.get("classes", default_classes())), breaks, fmt, rounding=c.get("rounding", cf.DEFAULT_ROUNDING), label_style=str(c.get("label_style") or "auto"))
    midpoint = c.get("midpoint")
    if midpoint is None:
        midpoint = temperature_zero(plan, l, c, field, vals)
    kind = cf.choose_kind(method, midpoint, vals if midpoint is not None else None)
    if kind == "diverging":
        res = centre_on_midpoint(plan, l, res, vals, cf.diverging_midpoint(vals, midpoint), fmt, c)
    return res, kind


def temperature_zero(plan, l, c: dict, field: str, vals) -> float | None:
    """0 for a layer of temperatures that run below and above zero and has no palette of its own: cold and warm are two sides, and in one ramp the
    coldest places came out palest. None for everything else."""
    named = l.spec.get("palette") or c.get("colors") or c.get("reverse") is not None
    if plan.look == "classic" or named or not cf.is_temperature(field, l.id, l.title, l.spec.get("name"), (l.spec.get("legend") or {}).get("title"), c.get("format")):
        return None
    x = np.asarray(vals, dtype="float64")
    x = x[np.isfinite(x)]
    if not len(x) or not x.min() < 0 < x.max():
        return None
    l.notes.append(f"layer '{l.id}': temperatures below and above zero are drawn from cold to warm about 0 (classification.midpoint sets another, palette: one ramp)")
    return 0.0


def number_words(plan, l, res, c: dict) -> None:
    """The words of numeric classes: the look's form of a range, or the labels the MapSpec gives, one a class."""
    whole = getattr(res, "stepped", False) or c.get("label_style") == "integer" or bool(getattr(res, "integer_data", False)) and int(getattr(res, "decimals", 0) or 0) == 0 and c.get("label_style") != "continuous"
    if plan.look == "classic":
        res.labels = cf.classic_labels(res.labels, whole)
    elif not whole and res.k > 1 and cf.HALF_OPEN_NOTE not in l.notes:
        l.notes.append(cf.HALF_OPEN_NOTE)
    given = c.get("labels")
    if isinstance(given, dict):
        raise mp.PlanError(f"MAP-SPEC-014: layer '{l.id}': classification.labels for numeric classes is a list, one per class in order "
                           f"({'; '.join(res.labels)}); a mapping names categories", gc.EXIT_USAGE)
    if given:
        if len(given) != res.k:
            raise mp.PlanError(f"layer '{l.id}': classification.labels has {len(given)} entries but there are {res.k} classes "
                               f"({'; '.join(res.labels)}) (MAP-SPEC-006)", gc.EXIT_USAGE)
        res.labels = [str(x) for x in given]


def shapes_of(l, res, c: dict) -> list[str] | None:
    """The symbol of each class: `shapes` or `class_shapes` on the classification, the layer or its symbol, for categories and numbers."""
    import legend as lg
    asked = c.get("shapes") or c.get("class_shapes") or l.spec.get("class_shapes") or (l.spec.get("symbol") or {}).get("class_shapes")
    if not asked:
        return None
    out = list(asked)
    if len(out) != res.k or any(x not in lg.SHAPES for x in out):
        raise mp.PlanError(f"layer '{l.id}': classification.shapes needs one of {', '.join(lg.SHAPES)} for each of the {res.k} "
                           + ("categories" if res.kind == "categorical" else "classes"), gc.EXIT_USAGE)
    if l.kind != "point":
        raise mp.PlanError(f"layer '{l.id}': classification.shapes is for point layers", gc.EXIT_USAGE)
    return out


def tail_split_breaks(v, k: int):
    """The breaks of a long-tailed spread: quantiles, and the areas above the tail's own quantile in a class of their own; None when the
    spread has no long top tail or there are too few areas. (breaks, why)."""
    tail = limits.get("tail_class_from")
    v = np.asarray(v, dtype="float64")
    v = v[np.isfinite(v)]
    if k < 4 or v.size < limits.get("tail_areas_min"):
        return None
    med, top = float(np.median(v)), float(v.max())
    qk = float(np.quantile(v, (k - 1) / k))
    if top - qk <= qk - float(v.min()):
        return None
    qs = [float(np.quantile(v, i / k)) for i in range(1, k - 1)] + [float(np.quantile(v, tail))]
    # two significant figures read as the key's own numbers (3.7, 9.2, 27, 380); three where two would merge two breaks
    br = sorted({float(f"{b:.2g}") for b in qs})
    if len(br) != k - 1:
        br = sorted({float(f"{b:.3g}") for b in qs})
    if len(br) != k - 1:
        return None
    return br, (f"a skewed spread with a long top tail (median {med:,.3g}, top {top:,.3g}): quantiles, the top "
                f"{1 - tail:.0%} of areas a class of their own")


def auto_classes(series, explicit: dict | None = None, tail_split: bool = False) -> dict:
    """The classes a choropleth gets when none are written, by one fixed rule, so the same data always gets the same map:
    whole numbers with seven values or fewer, one class each (discrete); fewer than 8 areas, equal interval in 3; a skewed spread (the mean
    more than 1.5 times the median, or the top value more than 4 times the median), quantile; else natural breaks (Jenks). 5 classes from 15
    areas, 4 from 8. A written `classes:` is kept. Returns {method, classes, _why}."""
    try:
        v = np.asarray(series.to_numpy(dtype="float64", na_value=np.nan) if hasattr(series, "to_numpy") else series, dtype="float64")
    except (TypeError, ValueError):                   # a text field ('0-5 min') is categories
        return {"method": "categorical", "_why": "the field holds text, one class per value"}
    v = v[np.isfinite(v)]
    n = int(v.size)
    want = (explicit or {}).get("classes")
    if str(want or "").strip().lower() == "auto":      # `classes: auto` is the count not written
        want = None
    if n == 0:
        return {"method": "quantile", "classes": int(want or default_classes()), "_why": "no values"}
    uniq = np.unique(v)
    if np.all(v == np.round(v)) and 2 <= uniq.size <= 7:
        return {"method": "discrete", "_why": f"{uniq.size} whole-number values, one class each"}
    k = int(want or (5 if n >= 15 else 4 if n >= 8 else 3))
    k = max(2, min(k, int(uniq.size)))
    if n < 8:
        return {"method": "equal_interval", "classes": k, "_why": f"{n} areas, too few for quantiles"}
    med = float(np.median(v))
    mean, top = float(v.mean()), float(v.max())
    skew = med > 0 and (mean > 1.5 * med or top > 4 * med)
    if skew:
        if tail_split:
            # quantiles of a long-tailed spread make one top class wider than all below it together
            tb = tail_split_breaks(v, k)
            if tb:
                return {"method": "manual", "breaks": tb[0], "classes": k, "_why": tb[1]}
        return {"method": "quantile", "classes": k, "_why": f"a skewed spread (mean {mean:,.3g}, median {med:,.3g}, top {top:,.3g})"}
    return {"method": "jenks", "classes": k, "_why": f"{n} areas without a strong skew: natural breaks"}


def normalize_layer(plan, l, vf: str, unit: str):
    """`classification.normalize: area_km2` (area_mi2, area_m2, area_ha, area_acre): the value field divided by each feature's geodesic area, in
    place of a denominator column. The quotient becomes a column of its own (`<field>_per_<unit>`) that the classes, the renderer, the web page
    and the cartographic lints all read, so MAP-CART-001 sees a density and not the count; the legend title carries the unit ("per km²") and the
    methods page records the division. Returns (values, the new value field)."""
    try:
        vals, info = cf.normalize_by_area(l.gdf, vf, unit)
    except cf.ClassifyError as ex:
        raise mp.PlanError(f"layer '{l.id}': {ex}", gc.EXIT_USAGE)
    if not np.isfinite(vals).any():
        raise mp.PlanError(f"layer '{l.id}': '{vf}' divided by area leaves no numbers (no feature has a measurable area)", gc.EXIT_USAGE)
    new_vf = f"{vf}_per_{info['unit']}"
    l.gdf = l.gdf.copy()
    l.gdf[new_vf] = vals
    l.value_field = new_vf
    suffix = info["suffix"]
    # a title that already names the area unit ("Masts per 1,000 km²"), in any of its spellings, is given no second one
    unit_word = suffix.split(" ", 1)[-1].lower()
    same = {"sq mi": r"(?:sq\.? ?mi|mi²|mi2|square miles?)", "km²": r"(?:km²|km2|sq\.? ?km|square kilomet(?:er|re)s?)"}.get(unit_word, re.escape(unit_word))
    if suffix.lower() not in l.title.lower() and not re.search(r"\bper\b.*" + same, l.title.lower()):
        l.title = f"{l.title}, {suffix}"
    note = f"{info['note']} ({new_vf}); the legend reads {suffix}"
    l.notes.append(note)
    l.transformations.append(info["note"])
    plan.notes.append(f"layer '{l.id}': {note}")
    return vals, new_vf


def _per(per) -> float:
    try:
        f = float(per)
    except (TypeError, ValueError):
        raise mp.PlanError(f"classification.per must be a number (100 for a percentage, 1000 for per thousand), not {per!r}", gc.EXIT_USAGE)
    if not f > 0:
        raise mp.PlanError("classification.per must be greater than zero", gc.EXIT_USAGE)
    return f


def denominate_layer(plan, l, vf: str, den: str, per=None):
    """`classification.denominator: <column>` divides the value field by that column, feature by feature, and
    `per: 100` (or 1000, 100000) scales the quotient, so a count becomes a rate or a share. A feature whose denominator is missing, zero or
    negative has no rate (no data), never infinity. The quotient is a column of its own (`<field>_per_<denominator>`) that the classes, the
    web page and the lints all read; the methods page records the division. Returns (values, the new value field)."""
    import pandas as pd
    if den not in l.gdf.columns:
        raise mp.PlanError(f"layer '{l.id}': classification.denominator names '{den}', which is not a column ({', '.join(map(str, list(l.gdf.columns)[:12]))})",
                        gc.EXIT_USAGE)
    num = pd.to_numeric(l.gdf[vf], errors="coerce").to_numpy(dtype="float64")
    d = pd.to_numeric(l.gdf[den], errors="coerce").to_numpy(dtype="float64")
    k = _per(per) if per is not None else 1.0
    with np.errstate(divide="ignore", invalid="ignore"):
        vals = np.where(np.isfinite(d) & (d > 0), num / d * k, np.nan)
    if not np.isfinite(vals).any():
        raise mp.PlanError(f"layer '{l.id}': '{vf}' divided by '{den}' leaves no numbers (every denominator is missing or zero)", gc.EXIT_USAGE)
    new_vf = f"{vf}_per_{den}"
    l.gdf = l.gdf.copy()
    l.gdf[new_vf] = vals
    l.value_field = new_vf
    skipped = int((~(np.isfinite(d) & (d > 0))).sum())
    what = "percent of" if k == 100 else (f"per {k:,.0f}" if k != 1 else "per")
    note = (f"'{vf}' divided by '{den}'" + (f" times {k:g}" if k != 1 else "") + f" ({new_vf}): {what} {den}"
            + (f"; {skipped} feature(s) with no {den} have no rate" if skipped else ""))
    l.notes.append(note)
    l.transformations.append(note)
    plan.notes.append(f"layer '{l.id}': {note}")
    return vals, new_vf


def auto_per(vals) -> float:
    """The power of ten a density is given per (10, 100, ... 100,000) so its median reads 1 or more; 1 when it already does."""
    x = np.asarray(vals, dtype="float64")
    x = x[np.isfinite(x) & (x > 0)]
    if not len(x):
        return 1.0
    med = float(np.median(x))
    if med >= 1.0:
        return 1.0
    steps = [10.0 ** n for n in range(1, 6)]
    return next((k for k in steps if med * k >= 1.0), steps[-1])


TITLE_PER = re.compile(r"\bper\s+(\d{1,3}(?:,\d{3})+|\d+)\s+(?:km|sq\b|square|mi\b|mi²|ha\b|hectare|acre|m²|m2\b)", re.I)


def title_per(title) -> float | None:
    """The scale a legend title already states for an area ("Licensed sites per 1,000 km²"): the density
    is given per that many, so the auto scale (per 100) does not go in beside it ("per 100 1,000 km²"). None when the title states none, or
    states a scale of something else ("Events per 1,000 people")."""
    m = TITLE_PER.search(str(title or ""))
    if not m:
        return None
    k = float(m.group(1).replace(",", ""))
    return k if k > 1 else None


def per_layer(plan, l, vf: str, per):
    """`per` with `normalize`: the density scaled (per 100 sq mi), so the classes read in whole numbers."""
    import pandas as pd
    k = _per(per)
    vals = pd.to_numeric(l.gdf[vf], errors="coerce").to_numpy(dtype="float64") * k
    l.gdf = l.gdf.copy()
    l.gdf[vf] = vals
    if l.title and " per " in l.title and f"per {k:g}" not in l.title and f"per {k:,.0f}" not in l.title:
        l.title = l.title.replace(" per ", f" per {k:,.0f} ", 1)
    l.notes.append(f"the density times {k:g}")
    return vals, vf


def centre_on_midpoint(plan, l, res, vals, mid, fmt, c: dict):
    """A diverging palette turns on a midpoint (`classification.midpoint: auto` or a number): the class break nearest the midpoint is moved onto
    it, so no class holds values from both sides, and a note says which midpoint was used. Edges handed down by an atlas, manual breaks and a
    midpoint outside the data are left as they are (noted)."""
    if mid is None:
        return res
    mid = res.midpoint = float(mid)
    x = np.asarray(vals, dtype="float64")
    x = x[np.isfinite(x)]
    how = f"{mid:g}"
    if isinstance(c.get("midpoint"), str):          # auto: say how it was chosen
        how += " (midpoint: auto; the values run below and above zero)" if bool(x.min() < 0 < x.max()) else " (midpoint: auto; the median, since the values lie on one side of zero)"
    edges = [float(e) for e in res.edges]
    note = f"diverging palette centred on midpoint {how}"
    if res.fixed or res.method == "manual" or len(edges) < 3:
        note += "; the class breaks were kept as given"
    elif not (x.min() < mid < x.max()):
        note += f"; every value lies on one side of it (the data runs {x.min():g} to {x.max():g})"
    elif mid in edges:
        note += ", which is already a class break"
    else:
        interior = edges[1:-1]
        i = int(np.argmin([abs(e - mid) for e in interior]))
        moved = interior[i]
        interior[i] = mid
        new_edges = cf._dedupe(sorted([edges[0]] + interior + [edges[-1]]))
        try:
            res2 = cf.classify_fixed(vals, new_edges, int(res.decimals), fmt, bool(res.integer_data), "integer" if res.stepped else str(c.get("label_style") or "auto"), method=res.method)
        except cf.ClassifyError:
            return res
        res2.fixed, res2.midpoint = False, mid
        res2.notes = list(res.notes) + [f"the class break at {moved:g} was moved to the midpoint {mid:g}"]
        res = res2
        note += f" (the break at {moved:g} was moved to it)"
    l.notes.append(note)
    plan.notes.append(f"layer '{l.id}': {note}")
    return res


# ------------------------------------------------------------------------------------------------------------- ordered categories
BAND_PHRASE = re.compile(r"^\s*(?:under|over|less than|more than|up to|within|beyond|below|above|[<>≤≥])?\s*\d+(?:[.,]\d+)?"
                         r"(?:\s*(?:-|–|to)\s*\d+(?:[.,]\d+)?)?\s*\+?\s*(?:min(?:ute)?s?|h(?:ours?)?|km|mi(?:les?)?|m)\b(?:\s*\+)?(?:\s*[:(,].*)?$", re.I)


BAND_LABEL = re.compile(r"^\s*[<>≤≥]?\s*\d+(?:[.,]\d+)?\s*(?:[-–to]+\s*\d+(?:[.,]\d+)?|\+)?\s*[a-zA-Z%°²]*\s*\+?\s*$")


def ordered_classes(c: dict, res, plan) -> dict | None:
    """Whether categories are an ordered scale, and which end is strongest. `classification.ordered: true` says so; with `order`
    given and every category a band of numbers ("0-5 min", "15+ min") it is read so (`ordered: false` keeps the categorical colours).
    `strong: last | first` (default: last, the far end: the message of a time-to or distance-to map is about the long trip);
    `exception: <category> | true` (the last) takes the brand's danger colour as its own accent. -> {strong, exception} or None."""
    o = c.get("ordered")
    if o is False:
        return None
    labels = [str(x) for x in (c.get("order") or [])]
    # with no order given the data's own categories are read the same way; a band said in words with its count after it is a band too
    from_data = not labels
    if from_data:
        labels = [str(x) for x in (getattr(res, "categories", None) or [])]
    looks = bool(labels) and len(labels) >= 2 and all(BAND_LABEL.match(x) or BAND_PHRASE.match(x) for x in labels)
    if looks and all(re.fullmatch(r"\s*\d+\s*", x) for x in labels):
        # bare whole numbers ("01" to "09", district and county codes) are names, not bands of a scale
        looks = False
    if not (o is True or looks):
        return None
    strong = str(c.get("strong") or reach_end(getattr(plan, "spec", None) or {})).lower()
    cats = [str(x) for x in getattr(res, "categories", None) or res.labels]
    if not c.get("strong"):
        # "the far end" is the largest number, wherever the order puts it
        nums = [_first_number(x) for x in cats]
        if len(nums) >= 2 and nums[0] is not None and nums[-1] is not None and nums[0] > nums[-1]:
            strong = "last" if strong == "first" else "first"
    ex = c.get("exception")
    ex_i = None
    if ex is True:
        ex_i = len(cats) - 1
    elif ex not in (None, False, ""):
        ex_i = cats.index(str(ex)) if str(ex) in cats else None
    return {"strong": "first" if strong == "first" else "last", "exception": ex_i}


def _first_number(label: str) -> float | None:
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(label))
    return float(m.group(0).replace(",", ".")) if m else None


REACH_WORDS = re.compile(r"\b(within|reach|reaches|reached|reachable|takes you|in under|under \d+|access|accessible)\b", re.I)


FAR_WORDS = re.compile(r"\b(more than|over \d+|longest|far(?:thest)?|beyond|cut off|isolated|remote|deserts?)\b", re.I)


def reach_end(spec: dict) -> str:
    """Which end of a band scale is strongest when the classification does not say. A message about what is in
    reach ("put most of Paris within 30 minutes") is about the near bands, so they take the darkest ink (the outer 30-45 band had it, and
    the message's own area read pale); a message about the long trip, or one that says neither, keeps the far end."""
    msg = str((spec or {}).get("message") or "")
    t = ((spec or {}).get("elements") or {}).get("title") or {}
    text = " ".join([msg, str(t.get("text") or "") if isinstance(t, dict) else ""])
    return "first" if REACH_WORDS.search(text) and not FAR_WORDS.search(text) else "last"


# ------------------------------------------------------------------------------------------------------------- two sides, cells, nesting
def nested_categories(l) -> int | None:
    """The category (its class index) most of whose area lies inside another category's areas (coverage by technology: 5G within LTE), or
    None."""
    try:
        import shapely
        g, asg = l.gdf, np.asarray(getattr(l.cls, "assigned", []))
        if g is None or not len(g) or len(g) > limits.get("nested_features_max") or len(asg) != len(g):
            return None
        geoms = np.asarray(g.geometry.values, dtype=object)
        least, parts = limits.get("nested_share_min"), {}
        if not _may_nest(geoms, asg, least):
            return None
        for k in sorted(set(int(a) for a in asg if a >= 0)):
            sel = [x for x in geoms[asg == k] if x is not None and not x.is_empty]
            if sel:
                parts[k] = shapely.make_valid(shapely.union_all(sel))
        ks = list(parts)
        for i in ks:
            for j in ks:
                if i != j and parts[i].area > 0 and parts[i].intersection(parts[j]).area >= least * parts[i].area:
                    return i
    except Exception:  # noqa: BLE001 - drawn as before
        return None
    return None


def _may_nest(geoms, asg, least: float) -> bool:
    """Whether points in one category's areas lie in another's as often as nesting takes, give or take what a sample misses. Areas side by side are told by
    this alone; the overlay of tens of thousands of patches took minutes to say the same."""
    import geom as gk
    areas = {k: geoms[asg == k] for k in sorted(set(int(a) for a in asg if a >= 0))}
    for k, own in areas.items():
        pts, weight = gk.spots(own[[x is not None and not x.is_empty for x in own]])
        if any(float(weight[gk.held_by(pts, other)].sum()) >= least * limits.get("sampled_share_slack") * float(weight.sum()) for j, other in areas.items() if j != k):
            return True
    return False


def cells(plan, l, res) -> None:
    """An H3 layer's cells. The class of zeros (no data, from a complete grid) is drawn as an outline by default (`empty: outline | none |
    fill`), and the cell size is the key's note."""
    ly = l.spec
    info = (mp._BUILD.get("h3") or {}).get(l.id) or {}
    l.cells_layer = True
    zero = None
    if res is not None and getattr(res, "edges", None) and res.kind != "categorical":
        e = list(res.edges)
        if e and float(e[0]) == 0.0 and (len(e) == 2 or float(e[1]) > 0):
            zero = 0
    complete = bool((ly.get("h3") or {}).get("complete"))
    mode = ly.get("empty") or ("outline" if complete else "fill")
    l.empty_class, l.empty_mode = (zero, mode) if zero is not None else (None, "fill")
    block = l.legend_block or {}
    items = block.get("items") or []
    if zero is not None and items and mode == "outline" and str(items[0].get("label")) in ("0", "0–0"):
        items[0]["label"] = "None"
    elif zero is not None and items and mode == "none":
        if (ly.get("h3") or {}).get("legend") is False or (ly.get("legend") or {}).get("empty") is False:
            block["items"] = items[1:]             # the class drawn as nothing need not be keyed; legend.note can say it instead
        else:
            items[0]["label"] = str((ly.get("legend") or {}).get("empty_label") or "None (not drawn)")
    if info.get("resolution") is not None:
        km2 = info.get("cell_km2")
        size = f"{km2:.1f}".removesuffix(".0") if km2 and km2 >= 1 else f"{km2:.2f}"
        from display import layer_style
        block["note"] = layer_style.and_said(block.get("note"), f"Each cell covers about {size} km²")
        l.legend_block = block
