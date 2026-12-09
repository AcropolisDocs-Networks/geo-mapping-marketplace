#!/usr/bin/env python3
"""border_lines: whether a straight edge of a layer is a real boundary (5.22.0, run day 4, items 10 and 11).

MAP-CART-041 says a filled layer that stops on a straight line inside the frame was cut to a smaller window. Colorado's counties stop on
Colorado's straight state line, and the check read that as a cut. A straight edge that runs along a country, admin-1 (state, province) or
US county boundary, or along the map's own region outline, is that boundary, not a window. The boundaries are the bundled Natural Earth
1:50m countries and admin-1 areas and the US Census cartographic states and counties, read for the edge's neighbourhood only.
"""
from __future__ import annotations

TOL_DEG = 0.03            # about 3 km: the bundled outlines are generalised; a window cut is not this close to a boundary by chance
SHARE = 0.8               # this share of the edge's pieces on a boundary makes it the boundary
FILES = ("ne_50m_countries.parquet", "ne_50m_admin1.parquet", "us_states_cb.parquet", "us_counties_cb.parquet")
_CACHE: dict = {}


def _frame(name: str):
    if name not in _CACHE:
        import geopandas as gpd
        import gmap_common as gc
        try:
            _CACHE[name] = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / name)
        except Exception:  # noqa: BLE001 - not bundled here: that file says nothing
            _CACHE[name] = None
    return _CACHE[name]


def to_lonlat(crs, xs, ys) -> tuple[list[float], list[float]]:
    if crs is None or str(crs).upper() in ("EPSG:4326", "OGC:CRS84"):
        return list(xs), list(ys)
    from pyproj import Transformer
    t = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    lo, la = t.transform(list(xs), list(ys))
    return list(lo), list(la)


def boundaries_near(lons, lats, region_geom=None):
    """The boundary lines (lon/lat) round the points: country, admin-1, US state and county edges, and the region's own outline."""
    import shapely
    from shapely.geometry import box
    w, s, e, n = min(lons) - 0.2, min(lats) - 0.2, max(lons) + 0.2, max(lats) + 0.2
    win = box(w, s, e, n)
    lines = []
    for f in FILES:
        g = _frame(f)
        if g is None or not len(g):
            continue
        try:
            sub = g[g.intersects(win)]
        except Exception:  # noqa: BLE001
            continue
        for geom in sub.geometry:
            if geom is not None and not geom.is_empty:
                lines.append(shapely.boundary(geom).intersection(win))
    if region_geom is not None and not region_geom.is_empty:
        lines.append(shapely.boundary(region_geom).intersection(win))
    lines = [x for x in lines if x is not None and not x.is_empty]
    return shapely.union_all(lines) if lines else None


def on_border(crs, points, region_geom=None, tol_deg: float = TOL_DEG) -> bool:
    """Whether most of `points` (display coordinates in `crs`: the middles of the edge's pieces) lie on a boundary."""
    if not points:
        return False
    try:
        import shapely
        lons, lats = to_lonlat(crs, [p[0] for p in points], [p[1] for p in points])
        b = boundaries_near(lons, lats, region_geom)
        if b is None:
            return False
        pts = shapely.points(lons, lats)
        near = shapely.distance(pts, b) <= tol_deg
        return float(near.mean()) >= SHARE
    except Exception:  # noqa: BLE001 - the check stands as it was when the boundaries cannot be read
        return False
