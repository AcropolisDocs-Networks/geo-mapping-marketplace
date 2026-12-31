"""ground_clean (5.22.0, run day 3, item 8): Overture land made safe to draw over the bundled background.

The detailed ground replaces the Natural Earth land inside the map's window with Overture's land (OSM coastline polygons cut to z8 tiles).
Two faults showed on the Barcelona page: a stray land piece (a white wedge over Collserola) and, around it, inland ground drawn in the water
colour where the tiles' land did not reach. Both come from pieces of the tile cut, not from the coast. This module:

  mend_land(land, ne_land, window)   keeps Overture's coast, but fills a gap a tile cut left in the inland core of the Natural Earth land (more than
                                     CORE_KM inside its coast) with land, so a gap in the tiles never reads as water; and drops detached land parts with a
                                     handful of straight edges (MAX_STRAY_VERTICES) that lie off the Natural Earth land, the cut's artefacts.
                                     Real islands have many vertices and are kept.

The result and a report {filled_km2, dropped} are returned; map_plan.choose_ground notes what was mended.
"""
from __future__ import annotations

import geom as gk
import limits

CORE_KM = 2.0                 # Natural Earth 10m's coast is within about this of the true one at the scales detailed ground is drawn
MAX_STRAY_VERTICES = 6        # a detached part with this many corners or fewer is a cut artefact, not an island
KM_PER_DEG = 111.32
CUT_SHARE_MIN = 0.5           # a gap whose edge on the land is at least half straight north-south or east-west lines is a tile's, not a firth's


def _parts(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    return [p for q in getattr(g, "geoms", []) for p in _parts(q)]


def _cut_share(piece, core_edge) -> float:
    """The share of a gap's edge on the land that runs due north or east (a tile's cut), 1 when it has no such edge. The rest of the gap's
    edge lies on `core_edge`, the inland core's own outline, and is left out."""
    import numpy as np
    import shapely
    straight = total = 0.0
    for ring in shapely.get_rings(piece):
        xy = shapely.get_coordinates(ring)
        d = np.abs(np.diff(xy, axis=0))
        on_core = shapely.dwithin(shapely.points((xy[1:] + xy[:-1]) / 2), core_edge, 1e-7)
        n = np.where(on_core, 0.0, np.hypot(d[:, 0], d[:, 1]))
        total += float(n.sum())
        straight += float(n[(d.min(axis=1) < 1e-7) & (n > 1e-5)].sum())
    return straight / total if total else 1.0


ISLAND_MIN_KM2 = 5.0             # a missing island smaller than this is left out
LONG_COAST = int(limits.get("long_coast_points"))      # a piece of land with more points than this is measured by samples
ISLAND_COVER_MAX = 0.1           # an island the land covers less than this share of is missing


def restore_islands(land, ne_land, window) -> tuple:
    """(land with its missing islands, [(lon, lat, km2), ...]). 5.25.15 (run 22, item 64): OpenStreetMap's land polygons of 2026-12-22 had no
    Anglesey (a broken coastline drops the whole island from the day's file), so 720 km2 of Wales was drawn as sea with its heights over it.
    An island of the Natural Earth land that lies in the window and that `land` hardly covers is taken from Natural Earth."""
    import math

    import numpy as np
    import shapely
    from shapely.geometry import box
    if land is None or ne_land is None or ne_land.is_empty:
        return land, []
    wbox = box(*window)
    k = max(math.cos(math.radians((window[1] + window[3]) / 2)), 0.2)
    here = np.asarray(_parts(land), dtype=object)           # asked piece by piece: each island was cut against the coast of the whole window
    tree = shapely.STRtree(here)

    def covered(q) -> float:
        if shapely.get_num_coordinates(q) > LONG_COAST:     # a continent is there or it is not: a few hundred points of it tell
            x0, y0, x1, y1 = q.bounds
            gx, gy = (v.ravel() for v in np.meshgrid(np.linspace(x0, x1, 42)[1:-1], np.linspace(y0, y1, 42)[1:-1]))
            shapely.prepare(q)
            on = shapely.contains_xy(q, gx, gy)
            if on.sum() >= 50:
                return float(q.area) * len(np.unique(tree.query(shapely.points(gx[on], gy[on]), predicate="intersects")[0])) / float(on.sum())
        return float(shapely.area(shapely.intersection(here[tree.query(q)], q)).sum()) if len(here) else 0.0
    add, said = [], []
    for p in _parts(ne_land):
        if not p.intersects(wbox):
            continue
        q = shapely.intersection(p, wbox)
        km2 = float(q.area) * KM_PER_DEG * KM_PER_DEG * k
        if km2 < ISLAND_MIN_KM2 or covered(q) > ISLAND_COVER_MAX * float(q.area):
            continue
        add.append(q)
        c = q.representative_point()
        said.append((round(c.x, 2), round(c.y, 2), round(km2)))
    return (shapely.make_valid(gk.joined([land, *add])) if add else land), said


def mend_land(land, ne_land, window) -> tuple:
    """(the mended land in lon/lat, a report). `land` is Overture's land for the window, `ne_land` the Natural Earth land (lon/lat), `window`
    (x0, y0, x1, y1) in lon/lat."""
    import math

    import shapely
    from shapely.geometry import MultiPolygon, box
    rep = {"filled_km2": 0.0, "dropped": 0}
    if land is None or ne_land is None or ne_land.is_empty:
        return land, rep
    wbox = box(*window)
    lat = (window[1] + window[3]) / 2
    k = max(math.cos(math.radians(lat)), 0.2)
    deg = CORE_KM / KM_PER_DEG
    ne_here = shapely.make_valid(shapely.intersection(ne_land, wbox.buffer(deg * 3 / k)))
    if ne_here.is_empty:
        return land, rep
    near = ne_here.buffer(deg / k)
    keep, dropped = [], 0
    for p in _parts(land):
        n = len(p.exterior.coords) - 1
        if n <= MAX_STRAY_VERTICES and not p.intersects(near):
            dropped += 1
            continue
        keep.append(p)
    land2 = MultiPolygon(keep) if keep else shapely.Polygon()
    core = shapely.intersection(ne_here.buffer(-deg / k), wbox)
    if not core.is_empty:
        gap = [p for p in _parts(shapely.difference(core, land2)) if p.area > 0]
        # 5.25.15 (run 22, item 64): the Beauly Firth and Loch Alsh, narrower than Natural Earth's coast shows, were filled as land. A gap a
        # tile cut leaves meets the land along straight lines of longitude and latitude; a firth meets it along its shore and stays water
        edge = core.boundary
        shapely.prepare(edge)
        fill = [p for p in gap if _cut_share(p, edge) >= CUT_SHARE_MIN]
        rep["inlets_kept"] = len(gap) - len(fill)
        if fill:
            filled = shapely.union_all(fill)
            rep["filled_km2"] = round(float(filled.area) * KM_PER_DEG * KM_PER_DEG * k, 1)
            land2 = shapely.union(land2, filled)
    rep["dropped"] = dropped
    return shapely.make_valid(land2), rep
