"""over: what floats over a picture (a caption, a chart, a counter) stands off what the picture is about (5.29.0).

Each video placed its own floating boxes against the furniture and, at best, against the names: the caption of a tour lay on the hospitals
the map was about with an ocean empty beside it, and the chart covered the west of the city at every stop. What a picture is about is
counted once, as cells of the frame, and every floating box is weighed on it:

  shapes(plan, crs)            the areas, the lines and the dots the map is about, in the display CRS
  ground(shapes, wins, ...)    the cells of the frame they stand on in one view or in several, summed from the top left corner
  under(ground, box)           how much of a box lies on them
  hidden(ground, box)          how much of them a box hides
"""
from __future__ import annotations

import geom as gk
import numpy as np
import limits  # noqa: E402

CELL = 8                     # one cell of the frame (video pixels); heat_anim counts its changing ground in the same cells
SHAPES_MAX = int(limits.get("over_shapes_max"))
QUIET = ("context", "contour", "hillshade", "labels", "raster")


def shapes(plan, crs) -> list:
    """What the map is about: its highlighted features when it has any, else every feature of its primary layers. A raster fills its
    frame, so it says nothing about where to stand."""
    import shapely
    lit, rest = [], []
    for l in getattr(plan, "layers", None) or []:
        g = getattr(l, "gdf", None)
        if g is None or not len(g) or l.role in QUIET or getattr(l, "context_kind", None) or getattr(l, "emphasis", "primary") not in ("primary", "supporting"):
            continue
        if getattr(l, "emphasis", "primary") == "supporting" and l.kind != "point":
            continue
        try:
            geoms = np.asarray(gk.project(g, crs).geometry.values, dtype=object)
        except Exception:  # noqa: BLE001 - a layer that has no place on this projection is not in the picture
            continue
        hl = getattr(l, "highlight", None)
        hl = np.asarray(hl, dtype=bool) if hl is not None and len(hl) == len(geoms) else None
        if hl is not None and hl.any() and not hl.all():
            lit += [q for q in geoms[hl] if q is not None and not q.is_empty]
        rest += [q for q in geoms if q is not None and not q.is_empty]
    out = lit or rest
    return out if len(out) <= SHAPES_MAX else [shapely.box(*q.bounds) for q in out[:: len(out) // SHAPES_MAX + 1]]


def ground(things: list, wins: list, rect, size) -> np.ndarray | None:
    """The cells of a frame of `size` pixels whose map (`rect`, pixels) shows one of `things` in any of the windows `wins` (display units), as
    counts summed from the top left corner. None when they stand nowhere in it, or everywhere: then no place is better than another."""
    import shapely
    if not things or not wins:
        return None
    W, H = int(size[0]), int(size[1])
    x0, y0, x1, y1 = (float(v) for v in rect)
    xs = np.arange(x0 + CELL / 2, x1, CELL)
    ys = np.arange(y0 + CELL / 2, y1, CELL)
    if not len(xs) or not len(ys):
        return None
    gx, gy = (a.ravel() for a in np.meshgrid(xs, ys))
    tree = shapely.STRtree(things)
    on = np.zeros(len(gx), dtype=bool)
    for w in wins:
        ux, uy = (w[2] - w[0]) / max(x1 - x0, 1e-9), (w[3] - w[1]) / max(y1 - y0, 1e-9)
        pts = shapely.points(w[0] + (gx - x0) * ux, w[3] - (gy - y0) * uy)
        hit = tree.query(pts, predicate="dwithin", distance=0.75 * CELL * max(ux, uy))
        on[np.unique(hit[0])] = True
    if not on.any() or on.all():
        return None
    m = np.zeros((H // CELL + 2, W // CELL + 2), dtype=int)
    m[np.clip((gy[on] // CELL).astype(int) + 1, 0, m.shape[0] - 1), np.clip((gx[on] // CELL).astype(int) + 1, 0, m.shape[1] - 1)] = 1
    return m.cumsum(axis=0).cumsum(axis=1)


def _cells(g: np.ndarray, box) -> tuple[int, int]:
    """(the cells of the subject under a box, the cells of the box)."""
    x0, x1 = (int(np.clip(round(v / CELL), 0, g.shape[1] - 1)) for v in (box[0], box[2]))
    y0, y1 = (int(np.clip(round(v / CELL), 0, g.shape[0] - 1)) for v in (box[1], box[3]))
    return int(g[y1, x1] - g[y0, x1] - g[y1, x0] + g[y0, x0]), max(1, (x1 - x0) * (y1 - y0))


def under(g: np.ndarray | None, box) -> float:
    if g is None or box is None:
        return 0.0
    n, of = _cells(g, box)
    return n / of


def hidden(g: np.ndarray | None, box) -> float:
    if g is None or box is None:
        return 0.0
    return _cells(g, box)[0] / max(1, int(g[-1, -1]))
