"""display.country_names: the country names of a page (5.29.0, first pass 36-29). The sheet has named the countries of a map of several since 5.24.3; a page
about the Balkans' scripts and borders named none.

    for_page(plan, view, fit, cfg, said)   [{name, x, y, share, min_zoom, max_zoom, out}], or [] on a map of one country

A country is named where its part in the view has room, at the middle of its widest part, on ground free of the data's areas when it has enough of it.
"""
from __future__ import annotations

import math

import limits

MIN_SHARE = limits.get("page_country_min_share")
NAME_PX = limits.get("country_name_letter_px")   # a spaced capital at 12 px
CROSS = limits.get("country_name_cross_max")   # a name may be this much wider than its country before it waits for a closer view
DEEPER = limits.get("country_name_zooms_max")   # zoom levels past the opening at which a country's name has done its work


def _middle(shape) -> tuple:
    """(the point of the shape's largest part with the most room round it, that part's width in degrees)."""
    import shapely
    big = max(getattr(shape, "geoms", [shape]), key=lambda q: q.area)
    w, h = big.bounds[2] - big.bounds[0], big.bounds[3] - big.bounds[1]
    try:
        return shapely.polylabel(big, tolerance=max(w, h) / 50.0), w
    except Exception:  # noqa: BLE001 - the inside point serves
        return shapely.point_on_surface(big), w


def _data_areas(plan):
    """The coloured areas the page draws, as one shape in degrees; None when it draws none."""
    import geom as gk
    import shapely
    got = []
    for l in getattr(plan, "layers", None) or []:
        if getattr(l, "kind", None) != "polygon" or l.role == "context" or l.gdf is None or not len(l.gdf) or len(l.gdf) > 20000 or str(l.fill or "none") == "none" and l.cls is None:
            continue
        got.append(shapely.union_all(gk.valid(gk.degrees(l.gdf).geometry.simplify(0.02).to_numpy())))
    return shapely.union_all(got) if got else None


def for_page(plan, view, fit: float, cfg: dict, said: list, load) -> list[dict]:
    import geom as gk
    import map_plan as mp
    import map_render as mr
    import shapely
    if cfg.get("countries", True) is False or cfg.get("_seas_only") or getattr(plan, "look", "classic") == "classic":
        return []
    lat = (view[1] + view[3]) / 2
    if mp.scale_tier(mp.denominator_for_zoom(fit, lat))["tier"] not in mr.COUNTRY_NAME_TIERS:
        return []
    g = load()
    if g is None or not len(g):
        return []
    col = {c.upper(): c for c in g.columns}
    iso = g[col["ISO_A2_EH"]].astype(str) if "ISO_A2_EH" in col else None
    here = shapely.box(*view)
    areas = _data_areas(plan)
    keys = {k for k, _x, _y in said}
    out = []
    for i, whole in enumerate(gk.valid(g.geometry.to_numpy())):
        part = shapely.intersection(whole, here)
        seen = not part.is_empty and part.area >= MIN_SHARE * here.area
        shape = part if seen else whole
        if shape.is_empty or shape.area < MIN_SHARE * here.area:
            continue
        code = iso.iloc[i] if iso is not None else ""
        if areas is not None:
            free = shapely.difference(shape, areas)
            if free.area < shape.area * (1 - mr.SUBJECT_FILLED_SHARE) and (shapely.intersection(whole, areas).area < mr.SUBJECT_FILLED_SHARE * whole.area
                                                                           or mr.named_by_title(plan, mp.country_name(code, {"language": "en"}) or "")):
                continue          # the data is a part of the country that fills the view (UNITED STATES OF AMERICA lay across Arizona), or the country the title names
            if not free.is_empty and free.area >= max(MIN_SHARE * here.area, 0.2 * shape.area):
                shape = free
        name = (mp.country_name(code, cfg) if code and code != "-99" else "") or str(g[col.get("NAME", "name")].iloc[i])
        if cfg.get("exclude") and mp.name_excluded(name, cfg["exclude"]) or mr.name_key(name) in keys:
            continue
        p, wide = _middle(shape)
        needs = math.log2(NAME_PX * len(name) / CROSS * 360.0 / (256.0 * max(wide, 1e-6)))
        out.append({"name": mp.upper_name(name), "x": float(p.x), "y": float(p.y), "share": float(shape.area / here.area), "seen": seen,
                    "min_zoom": round(max(needs, 0.0), 1), "max_zoom": round(max(float(fit) + DEEPER, needs + 2.0), 1)})
    return out if sum(c["seen"] for c in out) >= 2 else []
