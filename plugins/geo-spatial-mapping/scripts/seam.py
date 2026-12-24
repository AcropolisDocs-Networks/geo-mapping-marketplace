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


def polar_view(crs) -> bool:
    """Whether the CRS is an azimuthal view on a pole (its 180th meridian is a line inside the map, not its edge)."""
    d = _proj_dict(crs)
    try:
        return d.get("proj") in ("stere", "laea", "aeqd", "ortho") and abs(abs(float(d.get("lat_0", 0) or 0)) - 90.0) < 1e-6
    except ValueError:
        return False


CAP_PAD_DEG = 1.0                # a round map's shapes run this far past its edge
ANTIPODE_DEG = 89.0              # an equal-area or equidistant polar map has no one place for the other pole
FAR_SIDE_DEG = 30.0              # a polar stereographic map keeps shapes this far past the equator: beyond it the plane runs to infinity


def near_the_pole(gdf, crs, edge: float | None = None):
    """5.25.17: polygons and lines in degrees made ready for a polar map: edges of at most one degree (the edge of a box along a parallel is a circle
    there), and on a stereographic map nothing from the far side of the globe, where the world's ocean and
    the date line project to infinity. `edge`: the parallel a round map ends at, past which nothing is drawn."""
    import numpy as np
    import shapely
    vals = np.asarray(gdf.geometry.values, dtype=object)
    d = _proj_dict(crs)
    if d.get("proj") in ("stere", "laea", "aeqd"):
        south = float(d.get("lat_0", 0) or 0) < 0
        lim = FAR_SIDE_DEG if d["proj"] == "stere" else ANTIPODE_DEG
        if edge is not None:
            lim = min(lim, edge + CAP_PAD_DEG if south else -(edge - CAP_PAD_DEG))
        keep = shapely.box(-181.0, -90.0, 181.0, lim) if south else shapely.box(-181.0, -lim, 181.0, 90.0)
        b = shapely.bounds(vals)
        far = (b[:, 3] > lim) if south else (b[:, 1] < -lim)
        if far.any():
            vals = vals.copy()
            vals[far] = shapely.intersection(shapely.make_valid(vals[far]), keep)
            gdf = gdf.set_geometry(list(vals), crs=gdf.crs)
            gdf = gdf[~gdf.geometry.is_empty]
            vals = np.asarray(gdf.geometry.values, dtype=object)
    return gdf.set_geometry(list(shapely.segmentize(vals, 1.0)), crs=gdf.crs) if len(gdf) else gdf


SLIT_M = 20.0                    # both sides of a slit are moved this far to meet, and back


def close_polar_slit(gdf, crs):
    """5.25.17 (run 24, item 71): (gdf already in a polar CRS, how many polygons were joined). A ring round a pole is written in lon/lat with an
    edge down each side of the 180th meridian; on a polar map the two edges lie on each other, and an outline drew them as a line from the
    coast to the pole."""
    if gdf is None or not len(gdf) or not polar_view(crs):
        return gdf, 0
    import numpy as np
    import shapely
    from pyproj import Transformer
    t = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    pole = 90.0 if float(_proj_dict(crs).get("lat_0")) > 0 else -90.0
    (x0, x1), (y0, y1) = t.transform([180.0, 180.0], [pole, 0.0])
    if not np.isfinite([x0, x1, y0, y1]).all():
        return gdf, 0
    meridian = shapely.LineString([(x0, y0), (x1, y1)])
    vals = np.asarray(gdf.geometry.values, dtype=object)
    n = 0
    vals = vals.copy()
    for i, g in enumerate(vals):
        if g is None or g.is_empty or shapely.distance(g, meridian) > SLIT_M / 4:       # a clamped edge lies a hair off the meridian
            continue
        along = shapely.intersection(g.boundary, meridian.buffer(SLIT_M / 4)).length
        if along < 10 * SLIT_M:
            continue
        near = shapely.intersection(g, meridian.buffer(50 * SLIT_M, cap_style="square"))       # only the strip beside the meridian is touched
        strip = shapely.intersection(near.buffer(SLIT_M, join_style="mitre").buffer(-SLIT_M, join_style="mitre"), meridian.buffer(SLIT_M))
        joined = shapely.union_all([p for p in (g if g.is_valid else shapely.make_valid(g), strip) if not p.is_empty])
        joined = shapely.union_all([p for p in shapely.get_parts(joined) if p.geom_type in ("Polygon", "MultiPolygon")])
        if not joined.is_empty:
            vals[i] = joined
            n += 1
    out = gdf.set_geometry(list(vals), crs=gdf.crs) if n else gdf
    # one thing written as two features, one on each side of the meridian (the Ross Ice Shelf), is one shape on a polar map
    name = next((c for c in ("name", "NAME", "name_en") if c in out.columns), None)
    if name is not None:
        touch = np.array([g is not None and not g.is_empty and shapely.distance(g, meridian) <= SLIT_M / 4 for g in out.geometry.values])
        for _v, idx in out[touch & out[name].notna().to_numpy() & (out[name].astype(str).str.strip() != "").to_numpy()].groupby(name).groups.items():
            if len(idx) < 2 or not out.index.is_unique:
                continue
            one = shapely.union_all(np.asarray(out.loc[idx].geometry.buffer(SLIT_M, join_style="mitre").values, dtype=object)).buffer(-SLIT_M, join_style="mitre")
            out = out.drop(index=list(idx[1:]))
            geoms = out.geometry.copy()
            geoms.loc[idx[0]] = one
            out = out.set_geometry(geoms)
            n += 1
    return (out, n) if n else (gdf, 0)


CUT_M = 0.5                      # half the width of the cut made along 180 degrees
EDGE_DEG = 1e-4                  # a vertex this near 180 lies on the cut


def to_lonlat(gdf, crs="EPSG:4326"):
    """5.25.17 (run 24, item 71): (a projected layer in degrees, how many features were cut). A shape that touches or crosses the 180th meridian on
    a polar grid came back with some of its edge at 180 and some at -180, so it spanned the whole world. It is cut along that meridian first, and
    each part keeps its edge on its own side. A shape round a pole and a line (the date line lies on that meridian) are left as they are."""
    import numpy as np
    import shapely
    from pyproj import Transformer
    if gdf is None or not len(gdf) or gdf.crs is None or gdf.crs.is_geographic:
        return gdf.to_crs(crs), 0
    t = Transformer.from_crs("EPSG:4326", gdf.crs, always_xy=True)
    x, y = (np.asarray(v) for v in t.transform(np.full(359, 180.0), np.linspace(-89.5, 89.5, 359)))
    ok = np.isfinite(x) & np.isfinite(y) & (np.hypot(x, y) < 4e7)
    vals = np.asarray(gdf.geometry.values, dtype=object).copy()
    n = 0
    if ok.sum() >= 2 and np.hypot(np.diff(x[ok]), np.diff(y[ok])).max() < 2e6:
        line = shapely.LineString(np.c_[x[ok], y[ok]])
        px, py = t.transform([0.0, 0.0], [-90.0, 90.0])
        poles = [shapely.Point(a, b) for a, b in zip(px, py) if np.isfinite([a, b]).all()]
        cut = line.buffer(CUT_M, cap_style="flat")
        for i, g in enumerate(vals):
            if g is None or g.is_empty or "Polygon" not in g.geom_type or not g.intersects(cut) or any(g.contains(p) for p in poles):
                continue
            vals[i] = shapely.difference(g if g.is_valid else shapely.make_valid(g), cut)
            n += 1
    out = gdf.set_geometry(list(vals), crs=gdf.crs).to_crs(crs)
    if not n:
        return out, 0

    def side(a):
        near = np.abs(np.abs(a[:, 0]) - 180.0) < EDGE_DEG
        if near.any():                                     # nothing lies on the meridian itself after the cut, so each vertex knows its side
            a = a.copy()
            a[near, 0] = np.copysign(180.0, a[near, 0])
        return a
    geoms = []
    for g in out.geometry.values:
        parts = [shapely.transform(p, side) for p in shapely.get_parts(g)] if g is not None and not g.is_empty else []
        geoms.append(g if len(parts) == 0 else parts[0] if len(parts) == 1 else shapely.GeometryCollection(parts) if len({p.geom_type for p in parts}) > 1
                     else shapely.multipolygons(parts) if parts[0].geom_type == "Polygon" else shapely.multilinestrings(parts) if parts[0].geom_type == "LineString" else g)
    return out.set_geometry(geoms, crs=out.crs), n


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
