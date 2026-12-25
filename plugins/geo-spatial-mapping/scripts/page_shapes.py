#!/usr/bin/env python3
"""page_shapes: the areas and lines a web page carries, simplified and ordered so an engine draws them whole.

- `for_page`: a heavy layer's shapes cut to the page's window and simplified. Areas that share their edges (municipalities, counties) are
  simplified as one coverage, so a shared border stays shared and no sliver opens between neighbours; the finest tolerance that keeps the
  page within the vertex budget is used.
- `largest_first`: a many-part area with its largest part first. MapLibre moves each shape to the whole pixels of a tile and takes the
  turning direction of the first ring as that of every outer ring; a tiny first island whose direction flips in that step made the rest of
  the area read as holes, so a municipality lost its fill at one zoom.
"""
from __future__ import annotations

import numpy as np

FINER = (8, 4, 2)        # the finer tolerances tried, as parts of the coarse one


def largest_first(g):
    """A MultiPolygon with its parts from the largest to the smallest; anything else as it is."""
    if g is None or getattr(g, "geom_type", "") != "MultiPolygon" or len(g.geoms) < 2:
        return g
    from shapely.geometry import MultiPolygon
    return MultiPolygon(sorted(g.geoms, key=lambda p: p.area, reverse=True))


def simplify_together(geoms, tol: float, polygon: bool):
    """The shapes at a tolerance: as a coverage where they are one, each on its own otherwise."""
    import shapely
    arr = np.asarray(geoms, dtype=object)
    if polygon and len(arr) > 1 and hasattr(shapely, "coverage_simplify"):
        try:
            if shapely.coverage_is_valid(arr):
                out = shapely.coverage_simplify(arr, tol, simplify_boundary=True)
                if shapely.is_valid(out).all():
                    return out
        except Exception:  # noqa: BLE001 - not a coverage GEOS reads: simplified one by one, as before
            pass
    return shapely.simplify(arr, tol, preserve_topology=True)


def for_page(geoms: list, window: tuple, tol: float, polygon: bool, budget: int, parts_of=None) -> tuple[list, int]:
    """(the shapes for the page, in the same order, None where nothing of one is in the window; how many were cut to it). `parts_of` keeps the
    parts of the layer's own family of a cut shape."""
    import shapely
    from shapely.geometry import box
    clip = box(*window)
    out: list = [None] * len(geoms)
    cut = 0
    for i, g in enumerate(geoms):
        if g is None or g.is_empty:
            continue
        b = g.bounds
        if b[2] < window[0] or b[0] > window[2] or b[3] < window[1] or b[1] > window[3]:
            continue
        if not clip.contains(g):
            g = g.intersection(clip)
            g = parts_of(g) if parts_of else g
            cut += 1
        out[i] = g if g is not None and not g.is_empty else None
    at = [i for i, g in enumerate(out) if g is not None]
    if not at:
        return out, cut
    kept = [out[i] for i in at]
    best = simplify_together(kept, tol, polygon)
    if int(shapely.get_num_coordinates(best).sum()) * 2 <= budget:         # room left: the finest that still fits
        for k in FINER:
            fine = simplify_together(kept, tol / k, polygon)
            if int(shapely.get_num_coordinates(fine).sum()) <= budget:
                best = fine
                break
    for i, g in zip(at, best, strict=True):
        out[i] = g if g is not None and not g.is_empty else None
    return out, cut
