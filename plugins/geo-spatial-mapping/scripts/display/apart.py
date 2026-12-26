"""display.apart: areas and the points on them, as strong and as large as leaves each to be seen.

    settle(plan)               both of these on the layers of a finished plan, before their edges and their key are measured
    side_by_side(plan)         area layers in one colour each that lie beside one another (within 20 minutes, beyond it) are what the map compares:
                               nothing lies under them to be seen through, so they are drawn nearly solid
    small_areas(plan)          points of the builder's own size on areas hardly larger than they are step down, on the sheet and on the page

A strength or a size the MapSpec gives is kept.
"""
from __future__ import annotations

import numpy as np

import limits
from display import symbols

CELLS = int(limits.get("overlap_probe_cells"))


def settle(plan) -> None:
    if getattr(plan, "look", "classic") == "classic" or getattr(plan, "extent", None) is None:
        return
    side_by_side(plan)
    small_areas(plan)


def _areas(plan, plain: bool) -> list:
    return [l for l in plan.layers if l.kind == "polygon" and l.role == "polygons" and l.gdf is not None and len(l.gdf) and not getattr(l, "outline", False)
            and (not plain or l.cls is None and l.fill and not l.wedge_info and not getattr(l, "footprint", False))]


def _holds(plan, l) -> np.ndarray:
    """Which places of an even grid over the map lie in the layer."""
    import shapely
    x0, y0, x1, y1 = plan.extent
    x, y = np.meshgrid(x0 + (np.arange(CELLS) + 0.5) / CELLS * (x1 - x0), y0 + (np.arange(CELLS) + 0.5) / CELLS * (y1 - y0))
    out = np.zeros(CELLS * CELLS, bool)
    out[np.unique(l.gdf.sindex.query(shapely.points(x.ravel(), y.ravel()), predicate="intersects")[0])] = True
    return out


def side_by_side(plan) -> None:
    ground = any(b.get("kind") == "tiles" for b in plan.basemap or [] if isinstance(b, dict)) or any(l.role in ("raster", "hillshade", "contour") for l in plan.layers)
    those = [l for l in _areas(plan, True) if "opacity" not in ((l.spec or {}).get("symbol") or {}) and getattr(l, "emphasis", "primary") != "background"]
    if ground or len(_areas(plan, True)) < 2:
        return
    seen, at = {id(l): _holds(plan, l) for l in _areas(plan, False)}, limits.get("side_by_side_strength")
    for l in those:
        mine = seen[id(l)]
        if not mine.any() or float(l.fill_opacity) >= at:
            continue
        if any((mine & o).sum() > limits.get("side_by_side_overlap_max") * max(1, min(mine.sum(), o.sum())) for k, o in seen.items() if k != id(l)):
            continue
        l.fill_opacity = l.symbol["opacity"] = at
        l.notes.append(f"layer '{l.id}': its areas lie beside the others and cover nothing, so they are drawn at {at:.0%} strength")


def small_areas(plan) -> None:
    import shapely
    grounds = _areas(plan, False)
    for l in plan.layers:
        if l.kind != "point" or l.role != "points" or l.gdf is None or not len(l.gdf) or symbols.size_asked(l) or (l.symbol or {}).get("_class_sizes_mm") or not (l.symbol or {}).get("_size_mm"):
            continue
        under = [g for g in grounds if len(g.gdf) <= limits.get("compact_layer_features") and getattr(g, "emphasis", "primary") != "background"
                 and float(getattr(g, "fill_opacity", 0) or 0) > 0]          # the outlines of districts under metro stations are no areas to be seen
        if not under:
            continue
        parts = shapely.get_parts(np.concatenate([np.asarray(g.gdf.geometry.values, dtype=object) for g in under]))
        at = np.asarray(l.gdf.geometry.representative_point().values, dtype=object)
        pt, part = shapely.STRtree(parts).query(at, predicate="intersects")
        if len(np.unique(pt)) < limits.get("ground_share_min") * len(at):
            continue
        across = np.zeros(len(at))
        np.maximum.at(across, pt, np.sqrt(shapely.area(parts[part])))
        room = float(np.median(across[across > 0])) * symbols.sheet_frame(plan).scale
        d = float(l.symbol["_size_mm"])
        fits = round(max(limits.get("point_on_small_area_least") * d, limits.get("point_on_small_area_share") * room), 2)
        if fits < d:
            l.symbol["_size_mm"], l.on_small = fits, True
            l.notes.append(f"layer '{l.id}': points drawn {fits:g} mm across, not {d:g}: the areas they stand on are about {room:.2g} mm across")
