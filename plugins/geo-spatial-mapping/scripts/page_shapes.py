"""page_shapes: the shapes a web page carries, cut to its window and no lighter than they must be.

    carried(l, geoms, view)        the shapes of a layer for a page that opens on `view` (geom.Bounds): [(row, shape)] and what was done to them
    lighter(geoms, kind, step)     the shapes with fewer vertices, the areas together, so a border two of them share stays one line
    largest_first(g)               an area of several parts with its largest part first

A page is zoomed far past the view it opens on, so a layer is lightened only as far as its share of the page asks: the step starts at a small part
of a pixel of the opening view and doubles until the layer fits, at most to one pixel.
"""
from __future__ import annotations

import numpy as np
import shapely

import geom as gk
import limits

DIMENSION = {kind: n for n, kind in enumerate(("point", "line", "polygon"))}


def of_kind(geoms: np.ndarray, kind: str) -> np.ndarray:
    """The part of each shape that is of the layer's own kind: an area that only touches the box it was cut to is a line or a point there, and a
    file of areas can hold a collection with a line in it."""
    odd = np.flatnonzero((shapely.get_dimensions(geoms) != DIMENSION[kind]) | (shapely.get_type_id(geoms) == shapely.GeometryType.GEOMETRYCOLLECTION))
    if len(odd):
        geoms = geoms.copy()
        geoms[odd] = [gk.of_dim(g, DIMENSION[kind]) for g in geoms[odd]]
    return geoms


def largest_first(g):
    """MapLibre moves each shape to the whole pixels of a tile and takes the turning direction of the first ring as that of every outer ring; a
    tiny first island whose direction flips in that step made the rest of the area read as holes, so it lost its fill at one zoom."""
    if g is None or g.geom_type != "MultiPolygon" or len(g.geoms) < 2:
        return g
    return shapely.multipolygons(sorted(g.geoms, key=lambda p: p.area, reverse=True))


def vertices(geoms) -> int:
    return int(np.sum(shapely.get_num_coordinates(np.asarray(geoms, dtype=object)))) if len(geoms) else 0


def sound(geoms: np.ndarray, kind: str) -> np.ndarray:
    """Areas whose outline crosses itself or has closed up (an islet of two points, once its corners are rounded) mended: what is left of them
    that has an area."""
    bad = np.flatnonzero(~shapely.is_valid(geoms)) if kind == "polygon" else ()
    if len(bad):
        geoms = geoms.copy()
        geoms[bad] = of_kind(shapely.make_valid(geoms[bad]), kind)
    return geoms


def lighter(geoms: np.ndarray, kind: str, step: float) -> np.ndarray:
    """`step`: how far a line may move, in the shapes' own unit. Areas are taken together (a coverage) where the installed shapely can, so
    neighbours keep one border; an area that comes out broken is lightened by itself."""
    alone = shapely.simplify(geoms, step, preserve_topology=True)
    if kind != "polygon" or not hasattr(shapely, "coverage_simplify"):
        return alone
    try:
        held = shapely.coverage_simplify(geoms, step)
    except shapely.errors.GEOSException:                    # a set no one sheet can be made of
        return alone
    return np.where(shapely.is_valid(held) & ~shapely.is_empty(held), held, alone)


def carried(l, geoms: list, view: tuple) -> tuple[list, dict]:
    """The shapes are all carried as they are while the layer is small; past that only those near the view, and lines and areas cut to it and
    lightened. -> ([(row, shape)], {cut, left_out, step})."""
    most = int(limits.get("page_layer_vertices"))
    whole = [(i, g) for i, g in enumerate(geoms) if g is not None and not g.is_empty]
    flat = np.array([g for _i, g in whole], dtype=object)
    if len(geoms) <= limits.get("page_layer_features") and (l.kind == "point" or vertices(flat) <= most):
        return whole, {}
    seen = gk.Bounds.parse(view)                             # over 180 degrees too: its width there is not the whole turn
    box = seen.pad(share=limits.get("page_window_pad_share")).to_geometry()
    shapely.prepare(box)
    near = np.flatnonzero(shapely.intersects(box, flat))
    did = {"left_out": len(whole) - len(near), "cut": 0, "step": 0.0}
    rows, flat = [whole[i][0] for i in near], flat[near]
    if l.kind == "point":                                   # a site is where it is
        return list(zip(rows, flat)), did
    over = np.flatnonzero(~shapely.contains(box, flat))
    if len(over):
        flat[over] = shapely.intersection(flat[over], box)
        did["cut"] = len(over)
    coarsest = seen.span / limits.get("page_view_w_px")
    flat = sound(of_kind(flat, l.kind), l.kind)
    step, out = coarsest / limits.get("page_step_finer"), flat
    while vertices(flat) and step <= coarsest:
        out, did["step"] = lighter(flat, l.kind, step), step
        if vertices(out) <= most:
            break
        step *= 2
    return [(i, g) for i, g in zip(rows, out) if not shapely.is_empty(g)], did
