"""display.edges: how wide the edge of a layer's areas is, from how wide the areas themselves are drawn.

    settle(plan)        measures each area layer in the plan's window (`across_mm` on the sheet, `across_px` on a page at zoom 0)
    outer_over_inner(plan)  the areas that hold another layer's smaller ones have the stronger edge
    of(l)               {mm, own, empty}: the edge on the sheet, whether it takes the fill's colour, how strongly an empty cell shows
    full_mm(l)          the edge where its areas are large
    cells_small(plan, l)  whether a grid's cells are read as dots are
    patches(geoms, extent) how wide a layer's parts are, and how much of the frame they fill
    heavy_bounds(plan)  says when bounds asked for by width cover the shading under them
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


def cells_small(plan, l) -> bool:
    """Whether a layer is a grid of cells so small on the sheet that a cell's colour is read as a dot's is, not as an area's."""
    if l.kind != "polygon" or l.gdf is None or not len(l.gdf) or plan.extent is None or not (_cells(l) or gk.is_grid(l.gdf)):
        return False
    from display import symbols
    return 0 < width_across(l.gdf.geometry.values) * symbols.sheet_frame(plan).scale < limits.get("small_cell_mm")


def patches(geoms, extent) -> tuple[float, float]:
    """(the width of a layer's middling part, half its area over half its edge; the share of the frame its parts fill)."""
    import shapely
    parts = shapely.get_parts(np.asarray(geoms, dtype=object))
    a, edge = shapely.area(parts), shapely.length(parts)
    ok = (a > 0) & (edge > 0)
    if not ok.any():
        return float("inf"), 0.0
    a, w = a[ok], 2 * a[ok] / edge[ok]
    turn = np.argsort(w)
    x0, y0, x1, y1 = extent
    return float(w[turn][np.searchsorted(np.cumsum(a[turn]), a.sum() / 2)]), float(a.sum() / max((x1 - x0) * (y1 - y0), 1e-9))


def outer_over_inner(plan) -> None:
    """The edge of areas that hold the smaller areas of another layer, drawn as bounds alone, is the stronger of the two: districts and their
    precincts had one thin line each, and no reader saw where a district ended."""
    import shapely
    if plan.look == "classic":
        return
    areas = [l for l in plan.layers if l.kind == "polygon" and l.gdf is not None and len(l.gdf) and l.role != "context" and l.fill and l.cls is not None
             and l.cls.kind == "categorical" and not getattr(l, "outline", False)]
    bounds = [l for l in plan.layers if l.gdf is not None and len(l.gdf) and (l.kind == "polygon" and getattr(l, "outline", False) or getattr(l, "of_areas", False))]
    for a in areas:
        if getattr(a, "stroke_named", False) or "stroke_width" in (a.symbol or {}):
            continue
        box = shapely.box(*gk.box_of(a.gdf))
        for b in bounds:
            if len(b.gdf) < limits.get("inner_areas_times") * len(a.gdf) or shapely.intersection(box, shapely.box(*gk.box_of(b.gdf))).area < 0.5 * box.area:
                continue
            a.stroke, a.edge_in_fill, a.stroke_opacity = plan.tokens["label"], False, 1.0
            a.stroke_w_mm = max(limits.get("outer_edge_mm"), limits.get("outer_edge_times") * float(b.stroke_w_mm or 0.0))
            a.notes.append(f"layer '{a.id}': its edges are drawn stronger than those of '{b.id}', the smaller areas inside it")
            break


def heavy_bounds(plan) -> None:
    """MAP-CART-053: bounds over shaded areas whose width the MapSpec asks for, so wide that they cover the shading where the areas are small. The
    width stays as asked; left to itself it would be thinned."""
    shaded = [l for l in plan.layers if l.kind == "polygon" and getattr(l, "cls", None) is not None]
    for l in plan.layers:
        across = float(getattr(l, "across_mm", 0.0) or 0.0)
        if not (getattr(l, "outline", False) and _asked(l) and across > 0 and any(x is not l for x in shaded)):
            continue
        share = 2 * full_mm(l) / across                    # an edge on each side of an area this wide
        if share > limits.get("asked_edge_share_max") and not any(f.get("id") == "MAP-CART-053" and f.get("layer") == l.id for f in plan.findings):
            fits = limits.get("asked_edge_share_max") * across / 2 / 0.3528
            plan.findings.append({"id": "MAP-CART-053", "severity": "WARN", "layer": l.id, "detail": {"share": round(share, 2), "across_mm": round(across, 2)},
                                  "message": f"the bounds of '{l.id}' cover about {min(share, 1):.0%} of the shading where its areas are small ({across:.1f} mm across), so the "
                                             f"colours under them are hard to tell; set symbol.stroke_width to {fits:.2f} or leave it out (the builder thins it)"})


def settle(plan) -> None:
    import shapely
    from display import symbols
    outer_over_inner(plan)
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
    heavy_bounds(plan)
