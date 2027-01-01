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
SPOTS = int(limits.get("country_name_spots"))
OFF_LAND = limits.get("country_name_off_land_cost")   # a name wholly off its country weighs as so many points under it
OWN_POINTS = int(limits.get("country_own_points_min"))   # a country with so many of the data's points is one the page is about
DEEPER = limits.get("country_name_zooms_max")   # zoom levels past the opening at which a country's name has done its work


def of_states(region) -> bool:
    """Whether a region is one or more states or provinces, and no whole country."""
    units = list(getattr(region, "admin1", None) or [])
    return bool(units) and sorted(map(str, getattr(region, "members", None) or [])) == sorted(map(str, units))      # the person's own order is no other region


def named_states(region) -> bool:
    """Whether the states were named as such: Scotland is one place, and its thirty-two council areas are not what its map is of."""
    return of_states(region) and (getattr(region, "place", None) or {}).get("kind") != "region"


def beside(shape, text_w: float, text_h: float, land) -> list:
    """Centres in sheet mm for the name of a state its own sites fill: on open water along its coast, within a letter or two of it, the nearest to the
    state's middle first. `land`: every outline on the sheet, so the name never stands on a neighbour."""
    import numpy as np
    import shapely
    gap = text_h * 0.9
    ring = shapely.buffer(shape, gap + text_h / 2, quad_segs=4)
    ring = max(getattr(ring, "geoms", [ring]), key=lambda q: q.area).exterior
    mid = shape.centroid
    tree = shapely.STRtree(land)
    out = []
    for d in np.arange(0.0, ring.length, max(text_h, 0.5)):
        at = ring.interpolate(d)
        x = at.x + math.copysign(text_w / 2, at.x - mid.x)     # the near end of the name on the line, not its middle
        box = shapely.box(x - text_w / 2, at.y - text_h / 2, x + text_w / 2, at.y + text_h / 2)
        if not len(tree.query(box, predicate="intersects")):
            out.append((math.hypot(x - mid.x, at.y - mid.y), x, at.y))
    return [(x, y) for _d, x, y in sorted(out)]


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


def _data_points(plan):
    """The points the page draws, in degrees, for a country's name to keep off."""
    import geom as gk
    import numpy as np
    got = [gk.degrees(l.gdf).geometry.to_numpy() for l in getattr(plan, "layers", None) or []
           if getattr(l, "kind", None) == "point" and l.role not in ("context", "labels") and getattr(l, "gdf", None) is not None and 0 < len(l.gdf) <= 20000 and l.gdf.crs is not None]
    got = [g for a in got for g in a if g is not None and not g.is_empty and g.geom_type == "Point"]
    return np.array([(g.x, g.y) for g in got]) if got else None


def _clear_spot(shape, pts, half: float, high: float):
    """Where in its country a name lies over the fewest points: the middle of the free-est of a grid of places it fits on, nearer the middle first."""
    import numpy as np
    import shapely
    mid, _w = _middle(shape)
    x0, y0, x1, y1 = shape.bounds
    xs, ys = np.meshgrid(np.linspace(x0, x1, SPOTS), np.linspace(y0, y1, SPOTS))
    at = np.vstack([[mid.x, mid.y], np.column_stack([xs.ravel(), ys.ravel()])])
    at = at[np.r_[True, shapely.intersects_xy(shape, at[1:, 0], at[1:, 1])]]
    held = shapely.area(shapely.intersection(shapely.box(at[:, 0] - half, at[:, 1] - high, at[:, 0] + half, at[:, 1] + high), shape)) / (4 * half * high)
    under = np.array([int(((np.abs(pts[:, 0] - x) < half * 1.1) & (np.abs(pts[:, 1] - y) < high * 1.4)).sum()) for x, y in at])
    far = np.hypot((at[:, 0] - mid.x) / max(x1 - x0, 1e-9), (at[:, 1] - mid.y) / max(y1 - y0, 1e-9))
    return shapely.Point(at[int(np.argmin(under + OFF_LAND * (1 - held) + far))])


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
    # a map of one state or province is named by that unit: its country's name lay across the state's border, larger than the state's own
    unit = getattr(plan, "region", None)
    ours = {str(c).upper() for c in getattr(unit, "countries", None) or []} if of_states(unit) else set()
    pts = _data_points(plan)
    out = []
    for i, whole in enumerate(gk.valid(g.geometry.to_numpy())):
        part = shapely.intersection(whole, here)
        seen = not part.is_empty and part.area >= MIN_SHARE * here.area
        shape = part if seen else whole
        if shape.is_empty or shape.area < MIN_SHARE * here.area:
            continue
        code = iso.iloc[i] if iso is not None else ""
        if code and code in ours:
            continue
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
        own = pts is not None and int(shapely.intersects_xy(whole, pts[:, 0], pts[:, 1]).sum()) >= OWN_POINTS
        if own:                                             # Denmark, Sweden and Finland gave way to their own stations, and Norway, which has none, was named
            px = 360.0 / (256.0 * 2.0 ** max(float(fit), 0.0))
            p = _clear_spot(shape, pts, NAME_PX * len(name) / 2 * px, 8 * px * math.cos(math.radians(lat)))
        needs = math.log2(NAME_PX * len(name) / CROSS * 360.0 / (256.0 * max(wide, 1e-6)))
        out.append({"name": mp.upper_name(name), "x": float(p.x), "y": float(p.y), "share": float(shape.area / here.area), "seen": seen, "own": own,
                    "min_zoom": round(max(min(needs, float(fit) - 1.0) if own else needs, 0.0), 1), "max_zoom": round(max(float(fit) + DEEPER, needs + 2.0), 1)})
    return out if sum(c["seen"] for c in out) >= (1 if ours else 2) else []
