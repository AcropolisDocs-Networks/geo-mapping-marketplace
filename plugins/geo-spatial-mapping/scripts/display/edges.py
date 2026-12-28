"""display.edges: how wide the edge of a layer's areas is, from how wide the areas themselves are drawn.

    settle(plan)        measures each area layer in the plan's window (`across_mm` on the sheet, `across_px` on a page at zoom 0)
    of(l)               {mm, own, empty}: the edge on the sheet, whether it takes the fill's colour, how strongly an empty cell shows
    full_mm(l)          the edge where its areas are large
    page_px(l)          the widest edge on a page at zoom 0: it doubles with each zoom level up to the layer's own width

An edge has the same width whatever it goes round, so on small areas, thin corridors and a phone's small map it covers the fill it should set off.
"""
from __future__ import annotations

import numpy as np

import geom as gk
import limits


def _page_px(metres: float) -> float:
    """Metres at the equator in pixels of a page at zoom 0, where the world is one tile of 256."""
    return metres / (2 * np.pi * 6378137) * 256


def width_across(geoms) -> float:
    """How wide a layer's narrower areas are (the lower quartile), in the unit of their coordinates: four times the area over the outline, which
    is the side of a square, the width of a hexagon and twice the width of a corridor, whatever its length."""
    import shapely
    g = np.asarray(geoms, dtype=object)
    g = g[:: max(1, len(g) // 4000)]
    around = shapely.length(g)
    ok = np.isfinite(around) & (around > 0)
    return float(np.quantile(4 * shapely.area(g[ok]) / around[ok], 0.25)) if ok.any() else 0.0


def raggedness(geoms) -> float:
    """How compact a layer's areas are: their width against the side of a square as large as their largest part. A square is 1, a county about 0.8,
    the reach of a drive along its roads under 0.3."""
    import shapely
    g = np.asarray(geoms, dtype=object)
    g = g[:: max(1, len(g) // 4000)]
    g = g[~(shapely.is_missing(g) | shapely.is_empty(g))]
    if not len(g):
        return 1.0
    parts, of_ = shapely.get_parts(g, return_index=True)
    largest = np.zeros(len(g))
    np.maximum.at(largest, of_, shapely.area(parts))
    around = shapely.length(g)
    ok = (around > 0) & (largest > 0)
    return float(np.median(4 * shapely.area(g[ok]) / around[ok] / np.sqrt(largest[ok]))) if ok.any() else 1.0


def _cells(l) -> bool:
    return bool(getattr(l, "cells_layer", False)) or l.role in ("hexbin", "grid")


def _asked(l) -> bool:
    return "stroke_width" in (l.symbol or {}) and not _cells(l)


def of(l) -> dict:
    """H3 cells take at most a quarter point; hexbin and grid cells a full edge from one millimetre and none under the size where edges would read
    as a halftone; any other layer of small areas at most a share of an area's width, unless the MapSpec asks for a width. Areas as thin and
    branching as a drive along roads take the edge in their own colour: a light or a grey one would be all a reader sees of them. An outline is
    all there is of its layer, so it keeps a line that shows."""
    sw, across = full_mm(l) if not _cells(l) else float(l.stroke_w_mm or 0.0), float(getattr(l, "across_mm", 0.0) or 0.0)
    out = {"mm": sw, "own": False, "empty": 0.3}
    if across <= 0:
        return out
    share = limits.get("area_edge_share_max")
    if getattr(l, "cells_layer", False):
        return {"mm": min(limits.get("cell_edge_max_mm"), share * across), "own": across < limits.get("cell_own_edge_mm") and getattr(l, "cls", None) is not None,
                "empty": float(np.clip(0.12 + 0.18 * (across - 0.8) / 1.6, 0.12, 0.30))}
    if _cells(l):
        full, none = limits.get("cell_edge_full_mm"), limits.get("cell_edge_none_mm")
        return out | {"mm": sw if across >= full else 0.0 if across < none else sw * across / full}
    if not _asked(l) and across < limits.get("dense_area_mm"):
        out["mm"] = min(sw, max(limits.get("outline_edge_min_mm" if getattr(l, "outline", False) else "area_edge_min_mm"), share * across))
        out["own"] = getattr(l, "ragged", 1.0) < limits.get("ragged_area_max") and not getattr(l, "stroke_named", False) and not getattr(l, "outline", False)
    return out


def full_mm(l) -> float:
    """The edge of the layer's areas where they are drawn large: thin where they are ragged, or a coast of islands is all edge."""
    sw = float(l.stroke_w_mm or 0.0)
    if not _cells(l) and not _asked(l) and not getattr(l, "outline", False) and getattr(l, "ragged", 1.0) < limits.get("ragged_area_max"):
        sw = min(sw, limits.get("ragged_edge_mm"))
    return min(sw, limits.get("cell_edge_max_mm")) if getattr(l, "cells_layer", False) else sw


def page_px(l) -> float | None:
    """None for an edge as wide as the MapSpec asks, and for a layer that was not measured."""
    across = float(getattr(l, "across_px", 0.0) or 0.0)
    return limits.get("area_edge_share_max") * across if across > 0 and not _asked(l) else None


def _say(l) -> str | None:
    seen, sw = of(l), float(l.stroke_w_mm or 0.0)
    if getattr(l, "cells_layer", False):
        shown = getattr(l, "empty_class", None) is not None and getattr(l, "empty_mode", "fill") == "outline"
        return f"H3 cells about {l.across_mm:.2f} mm across; edges {seen['mm']:.3f} mm" + (f", the empty class as an outline at {seen['empty']:.0%}" if shown else "")
    if seen["mm"] == sw:
        return None
    if _cells(l):
        return f"cells about {l.across_mm:.2f} mm across on the sheet, so their outlines are " + ("left off" if seen["mm"] <= 0 else f"thinned to {seen['mm']:.2f} mm")
    return f"features about {l.across_mm:.2f} mm across on the sheet; edges thinned to {seen['mm']:.3f} mm" + (", in the fill's own colour" if seen["own"] else "")


def settle(plan) -> None:
    import shapely
    from display import symbols
    scale = None
    for l in plan.layers:
        if l.kind != "polygon" or l.gdf is None or not len(l.gdf) or float(l.stroke_w_mm or 0.0) <= 0:
            continue
        g = np.asarray(l.gdf.geometry.values, dtype=object)
        if plan.extent is not None:
            g = g[shapely.intersects(g, shapely.box(*plan.extent))]
        if not len(g):
            continue
        scale = scale or symbols.sheet_frame(plan).scale
        here = width_across(g)
        l.across_mm, l.ragged = here * scale, raggedness(g)
        x, y = plan.extent[0] / 2 + plan.extent[2] / 2, plan.extent[1] / 2 + plan.extent[3] / 2
        to = gk.transformer(plan.crs, "EPSG:3857")
        e = (plan.extent[2] - plan.extent[0]) / 200
        ax, bx = (to.transform(x + s * e, y) for s in (-1, 1))
        stretch = float(np.hypot(bx[0] - ax[0], bx[1] - ax[1])) / (2 * e)              # metres of the page's projection to one unit of the sheet's, mid-map
        l.across_px = _page_px(here * stretch) if np.isfinite(stretch) else 0.0
        said, before = _say(l), getattr(l, "edge_note", None)
        if before in l.notes:
            l.notes.remove(before)                         # measured again: a sheet's panel is smaller than the page it was planned on
        if said:
            l.edge_note = f"layer '{l.id}': {said}"
            l.notes.append(l.edge_note)
