"""on_shore: the outline of a state or a country follows the shore the map itself draws.

A study area is lifted off the map by a shadow round its outline. The outline of a state comes from a generalized file, whose coast is kilometres
off, while the ground of a close map is the detailed one: the shadow ran in straight lines beside Florida's lagoons, and departed from the Rio
Grande. Here the area is laid on the land of the map (MAP-CART-024: one shore on a map), with what lies between the two coasts given to it, and
nothing taken from a neighbour.
"""
from __future__ import annotations

import geom as gk
import limits

REACH_KM = limits.get("shore_gap_max")           # how far apart two drawings of one coast may run
FULL = limits.get("border_strip_share_min")      # a strip of land this much of REACH_KM wide is a neighbour's
OWN = limits.get("same_unit_share_min")          # a unit that shares this much of the smaller of the two is the area itself, or holds it


def _units(plan) -> list:
    return [g for b in plan.basemap if b.get("kind") in ("state", "country") and b.get("gdf") is not None
            for g in b["gdf"].geometry.values if g is not None and not g.is_empty]


def whole_units(region) -> bool:
    """Whether a region is made of whole states or whole countries: a city's own line across its harbour is no coast drawn badly."""
    said = sorted(map(str, getattr(region, "members", None) or []))
    return bool(said) and any(said == sorted(map(str, getattr(region, k, None) or [])) for k in ("admin1", "countries"))


def laid(plan, area, seen, metres_per_unit: float):
    """`area` (display units) on the land drawn inside `seen`; the same area where the map draws no land of its own."""
    import shapely
    land = [g for b in getattr(plan, "basemap", None) or [] if b.get("kind") == "land" and b.get("gdf") is not None for g in b["gdf"].geometry.values if g is not None]
    if not land or area is None or not whole_units(getattr(plan, "region", None)):
        return area
    reach = REACH_KM * 1000.0 / metres_per_unit
    box = (seen[0] - 2 * reach, seen[1] - 2 * reach, seen[2] + 2 * reach, seen[3] + 2 * reach)
    here = gk.valid(shapely.clip_by_rect(gk.valid(area), *box))
    if here.is_empty:
        return area
    ground = gk.valid(shapely.union_all([shapely.clip_by_rect(g, *box) for g in land]))
    others = []
    for u in _units(plan):
        u = gk.valid(shapely.clip_by_rect(u, *box))
        if not u.is_empty and shapely.intersection(u, here).area < OWN * min(u.area, here.area):
            others.append(u)
    more = shapely.difference(shapely.intersection(ground, shapely.buffer(here, reach, quad_segs=2)), shapely.union_all([here, *others]))
    # where the strip beside the area runs its full width over land there is a border and no coast: a neighbour the map has no outline of
    inland = shapely.buffer(shapely.buffer(more, -FULL * reach / 2, quad_segs=2), (FULL + 0.1) * reach / 2, quad_segs=2)
    out = shapely.union(shapely.intersection(ground, shapely.difference(here, shapely.union_all(others)) if others else here), shapely.difference(more, inland))
    return area if out.is_empty else gk.valid(out)
