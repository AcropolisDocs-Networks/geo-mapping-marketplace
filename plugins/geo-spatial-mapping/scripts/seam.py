"""seam (5.22.0, run day 5, item 15; run day 4, item 12): a world map centred away from Greenwich.

A world projection centred on lon_0 has its edge, the seam, at lon_0 + 180 (30 W for Robinson on 150 E), not at 180. A polygon or line that
crosses the seam drew a streak across the whole map (Greenland across the Arctic, Antarctica's band), and the plugin's own Natural Earth
files, written from 180 W to 180 E, were refused as crossing (MAP-DATA-009). Here:

  seam_lon(crs)          the seam's longitude for a projection centred off Greenwich, or None (lon_0 = 0, a local or conic projection)
  cut_at_seam(gdf, crs)  every geometry cut along a thin strip at the seam, in lon/lat, before it is projected; returns (gdf, changed)
  span_world(crs)        the lon/lat box whose projection is the whole world in this projection (for region: World)
"""
from __future__ import annotations

import re

STRIP_DEG = 1e-6                 # the cut's width: nothing a map could show is lost
WORLD_KINDS = ("robin", "eqearth", "moll", "wintri", "natearth", "natearth2", "eck4", "eck6", "kav7", "wag7", "hammer", "eqc", "merc",
               "mill", "goode", "sinu", "times", "patterson", "loxim", "aitoff", "gall", "cea", "vandg")


def _proj_dict(crs) -> dict:
    from pyproj import CRS
    try:
        s = CRS.from_user_input(crs).to_proj4()
    except Exception:  # noqa: BLE001
        return {}
    return dict(re.findall(r"\+(\w+)=([^\s]+)", s))


def seam_lon(crs) -> float | None:
    d = _proj_dict(crs)
    if d.get("proj") not in WORLD_KINDS:
        return None
    try:
        lon0 = float(d.get("lon_0", 0) or 0)
    except ValueError:
        return None
    if abs(((lon0 + 180) % 360) - 180) < 1e-9:
        return None
    s = ((lon0 + 180) + 180) % 360 - 180
    return s


def cut_at_seam(gdf, crs):
    """(gdf in its own CRS with every geometry cut at the seam, the number of features changed). Points are left as they are."""
    s = seam_lon(crs)
    if s is None or gdf is None or not len(gdf) or gdf.crs is None:
        return gdf, 0
    import numpy as np
    import shapely
    g = gdf.to_crs("EPSG:4326") if not gdf.crs.is_geographic else gdf
    strip = shapely.box(s - STRIP_DEG, -90.0, s + STRIP_DEG, 90.0)
    vals = np.asarray(g.geometry.values, dtype=object)
    hit = np.array([v is not None and not v.is_empty and v.geom_type not in ("Point", "MultiPoint") and v.intersects(strip) for v in vals])
    if not hit.any():
        return gdf, 0
    vals = vals.copy()
    vals[hit] = shapely.make_valid(shapely.difference(vals[hit], strip))
    out = g.set_geometry(list(vals), crs=g.crs)
    out = out[~out.geometry.is_empty]
    if not gdf.crs.is_geographic:
        out = out.to_crs(gdf.crs)
    return out, int(hit.sum())


def span_world(crs, south: float = -66.0, north: float = 85.0) -> tuple:
    """The world's box for a map centred on lon_0: from the seam eastward round to the seam, as lon/lat (it may run past 180)."""
    s = seam_lon(crs)
    if s is None:
        return (-180.0, south, 180.0, north)
    return (s + STRIP_DEG * 10, south, s + 360.0 - STRIP_DEG * 10, north)
