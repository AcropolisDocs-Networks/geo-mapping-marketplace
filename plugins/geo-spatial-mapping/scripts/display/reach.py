"""Where a layer's own data ends: many small features that fill straight-sided blocks inside the map (buildings measured in three windows of a
point cloud) stop where the source was read, not where the town ends. A reader cannot tell the two apart, so the map says it.

    blocks(xy, window)     the straight-sided blocks the points fill inside the window, when they are the layer's whole reach on the map
    note(plan)             the sentence for the source note, or None
"""
from __future__ import annotations

import numpy as np

import limits

LEAST = limits.get("reach_least_features")
FILL = limits.get("reach_block_fill")
GRID = 80


def blocks(xy: np.ndarray, window: tuple) -> list[tuple]:
    from scipy import ndimage
    x0, y0, x1, y1 = window
    cell = max(x1 - x0, y1 - y0) / GRID
    rows, cols = int(np.ceil((y1 - y0) / cell)), int(np.ceil((x1 - x0) / cell))
    c, r = np.floor((xy[:, 0] - x0) / cell).astype(int), np.floor((xy[:, 1] - y0) / cell).astype(int)
    ok = (c >= 0) & (c < cols) & (r >= 0) & (r < rows)
    if ok.sum() < LEAST:
        return []
    seen = np.zeros((rows + 4, cols + 4), bool)
    seen[r[ok] + 2, c[ok] + 2] = True
    seen = ndimage.binary_fill_holes(ndimage.binary_closing(seen, np.ones((3, 3), bool)))[2:-2, 2:-2]
    names, _n = ndimage.label(seen, np.ones((3, 3), bool))
    out, held = [], 0
    for i, (rs, cs) in enumerate(ndimage.find_objects(names), 1):
        part = names[rs, cs] == i
        inside = sum((rs.start > 1, rs.stop < rows - 1, cs.start > 1, cs.stop < cols - 1))          # sides that end inside the map
        if min(part.shape) >= 4 and part.mean() >= FILL and inside >= 2:
            out.append((x0 + cs.start * cell, y0 + rs.start * cell, x0 + cs.stop * cell, y0 + rs.stop * cell))
            held += int(part.sum())
    return out if out and held >= FILL * seen.sum() else []


def _a_place(blocks_: list[tuple], plan) -> bool:
    """Whether an area the map draws has the blocks' own shape (a county as square as its survey): its edge is a border, not the data's end."""
    import shapely
    own = shapely.union_all([shapely.box(*b) for b in blocks_])
    for l in [*plan.layers, *(plan.basemap or [])]:
        g = getattr(l, "gdf", None)
        if getattr(l, "kind", None) != "polygon" or g is None or not 0 < len(g) < LEAST:
            continue
        near = [x for x in g.geometry if x is not None and x.intersects(own)]
        if any(x.intersection(own).area >= FILL * max(own.area, x.area) for x in near if x.is_valid):
            return True
    return False


def note(plan) -> str | None:
    if getattr(plan, "look", "classic") == "classic":
        return None
    says, several = [], False
    for l in plan.layers:
        g = l.gdf
        if g is None or len(g) < LEAST or l.role in ("choropleth", "grid", "hexbin", "raster"):
            continue
        b = g.geometry.bounds.dropna().to_numpy()
        got = blocks(np.c_[(b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2], tuple(plan.extent))
        if got and not _a_place(got, plan):
            says.append(str(l.title or l.id))
            several = several or len(got) > 1
    if not says:
        return None
    names = says[0] if len(says) == 1 else ", ".join(says[:-1]) + " and " + says[-1]
    return f"{names}: the data covers only the straight-edged area{'s' if several else ''} shown."
