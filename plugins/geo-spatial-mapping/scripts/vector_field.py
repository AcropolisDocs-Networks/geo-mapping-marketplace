"""vector_field: direction arrows on a grid (5.23.0, the map-types spec of 2026-12-03, T5; GIS Geography type 4).

    ops: [{op: vector_field, u: u10, v: v10, spacing_mm: 6, calm: 0.5}]                        a station table of u/v components
    ops: [{op: vector_field, speed: wind_kmh, direction: wind_dir, direction_is: from}]         a station table of speed and direction
    ops: [{op: vector_field, u_raster: u10.tif, v_raster: v10.tif}]                            a u/v raster pair (ERA5 u10 and v10 through the
                                                                                                CDS tools), sampled over the layer's area

The values are carried onto a grid regular on the sheet (`spacing_mm`, default 6 mm, at the scale the layer's extent gives a frame of
`frame_mm`, default 180 mm across; `spacing` in metres fixes it on the ground instead): a station table by inverse-distance weighting of the
u and v components, never further than twice the stations' median spacing; a raster pair by sampling. Each grid point carries `u`, `v`,
`speed`, `bearing` (the compass direction the flow goes TO, degrees clockwise from north), `direction_from`, `calm` (speed under `calm`,
drawn as a dot) and `tier` (0, 1, 2: the web page's three densities by zoom; the print draws them all).

The symbol extends the rotate_field pointer: `symbol: {shape: arrow, rotate_field: bearing, length_field: speed, length: {min_mm: 1.5, max_mm: 7}}`.
The key holds one reference arrow with its value and the calm dot, and says which way the arrows point. Moving particles are not built
(decision D9); a video steps through time instead.

`vector_field.py openmeteo --bbox W,S,E,N --out winds.geojson [--n 8]` asks Open-Meteo for the current 10 m wind at a grid of points (one
request: comma-separated coordinates; keyless, non-commercial use) and writes a station table with speed and direction (from).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import geom as gk

import limits

DEFAULT_SPACING_MM = 6.0
DEFAULT_FRAME_MM = 180.0
DEFAULT_CALM = 0.5
MAX_ARROWS = 20_000
ARROW_MIN_MM = 1.5
ARROW_MAX_MM = 7.0
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"


class VectorFieldError(ValueError):
    """A refusal with a message that is safe to show."""


def to_bearing(u, v) -> np.ndarray:
    """Compass degrees (clockwise from north) of the direction a (u east, v north) vector goes to."""
    return (np.degrees(np.arctan2(u, v)) + 360.0) % 360.0


def components(speed, direction, direction_is: str = "from") -> tuple[np.ndarray, np.ndarray]:
    """(u, v) from a speed and a compass direction; `from` (the meteorological convention: a north wind blows from the north, to the south)
    turns the direction round."""
    d = np.radians(np.asarray(direction, float) + (180.0 if direction_is == "from" else 0.0))
    s = np.asarray(speed, float)
    return s * np.sin(d), s * np.cos(d)


def tiers(ix, iy) -> np.ndarray:
    """0 on every 4th grid point both ways, 1 on every 2nd, 2 elsewhere: the page's three densities."""
    ix, iy = np.asarray(ix), np.asarray(iy)
    return np.where((ix % 4 == 0) & (iy % 4 == 0), 0, np.where((ix % 2 == 0) & (iy % 2 == 0), 1, 2))


def run(gdf, p: dict, ctx, go):
    """The vector_field op (geo_ops passes itself as `go`)."""
    import geopandas as gpd
    import pandas as pd
    go._require_crs(gdf, "vector_field")
    crs, why = go.measure_crs(gdf, "distance", ctx=ctx)
    m = go._in_measure(gdf, crs)
    raster = bool(p.get("u_raster") or p.get("v_raster"))
    direction_is = str(p.get("direction_is") or "").lower() or None
    if direction_is not in (None, "from", "to"):
        raise go.OpsError("vector_field direction_is is from (the way the wind comes from, the weather convention) or to (the way it goes)")
    find = []
    x0, y0, x1, y1 = gk.box_of(m)
    if p.get("spacing") is not None:
        num, u_ = go.parse_distance(p["spacing"], p.get("units"), "spacing")
        step = num * go.UNITS_M[u_]
        step_words = f"{go._fmt(step)} m on the ground"
    else:
        frame = float(p.get("frame_mm", DEFAULT_FRAME_MM))
        sp = float(p.get("spacing_mm", DEFAULT_SPACING_MM))
        step = max(x1 - x0, y1 - y0, 1.0) / frame * sp
        step_words = f"{sp:g} mm on a {frame:g} mm frame ({go._fmt(step)} m)"
    gx = np.arange(x0 + step / 2, x1 + step / 2, step) if x1 > x0 else np.array([x0])
    gy = np.arange(y0 + step / 2, y1 + step / 2, step) if y1 > y0 else np.array([y0])
    if len(gx) * len(gy) > MAX_ARROWS:
        raise go.OpsError(f"vector_field: {len(gx) * len(gy):,} arrows are too many; give a larger spacing_mm (or spacing in metres)")
    IX, IY = np.meshgrid(np.arange(len(gx)), np.arange(len(gy)))
    X, Y = gx[IX.ravel()], gy[IY.ravel()]
    if raster:
        if not (p.get("u_raster") and p.get("v_raster")):
            raise go.OpsError("vector_field needs both u_raster and v_raster (the east and north components, ERA5's u10 and v10)")
        U, V = _sample_pair(p, ctx, go, X, Y, crs)
        source = f"rasters {Path(str(p['u_raster'])).name} and {Path(str(p['v_raster'])).name}"
        if go._families(gdf) & {"Polygon"}:
            import shapely
            area = shapely.union_all(np.asarray(m.geometry.values, dtype=object))
            inside = shapely.contains_xy(area, X, Y)
            U, V = np.where(inside, U, np.nan), np.where(inside, V, np.nan)
    else:
        if go._families(gdf) - {"Point"}:
            raise go.OpsError("vector_field needs a point layer of stations (u and v, or speed and direction), or u_raster and v_raster")
        sx, sy = m.geometry.x.to_numpy(), m.geometry.y.to_numpy()
        if p.get("u") and p.get("v"):
            for c in (p["u"], p["v"]):
                if c not in gdf.columns:
                    raise go.OpsError(f"vector_field: '{c}' is not a column of the layer")
            su = pd.to_numeric(m[p["u"]], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            sv = pd.to_numeric(m[p["v"]], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            source = f"u and v components ({p['u']}, {p['v']})"
        elif p.get("speed") and p.get("direction"):
            for c in (p["speed"], p["direction"]):
                if c not in gdf.columns:
                    raise go.OpsError(f"vector_field: '{c}' is not a column of the layer")
            if direction_is is None:
                find.append({"id": "MAP-OPS-039", "severity": "WARN", "detail": {"direction": p["direction"]},
                             "message": f"vector_field: '{p['direction']}' is read as the direction the flow comes FROM (the weather convention); "
                                        "say direction_is: from or to, so the arrows cannot point the wrong way"})
                direction_is = "from"
            sp_ = pd.to_numeric(m[p["speed"]], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            di_ = pd.to_numeric(m[p["direction"]], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
            su, sv = components(sp_, di_, direction_is)
            source = f"speed {p['speed']} and direction {p['direction']} ({direction_is})"
        else:
            raise go.OpsError("vector_field needs u and v (component columns), speed and direction, or u_raster and v_raster")
        ok = np.isfinite(su) & np.isfinite(sv) & np.isfinite(sx) & np.isfinite(sy)
        if ok.sum() < 1:
            raise go.OpsError("vector_field: no station has both values")
        import interpolate as ip
        sx, sy, su, sv = sx[ok], sy[ok], su[ok], sv[ok]
        if ok.sum() == 1:
            U, V = np.full(len(X), su[0]), np.full(len(X), sv[0])
            reach = step * 3
        else:
            U = ip.idw(sx, sy, su, X, Y)
            V = ip.idw(sx, sy, sv, X, Y)
            reach = 2.0 * ip.median_spacing(sx, sy)
            reach = max(reach, step)
        d = np.min(np.hypot(X[:, None] - sx[None, :], Y[:, None] - sy[None, :]), axis=1) if len(sx) * len(X) < 5e7 else np.zeros(len(X))
        U, V = np.where(d <= reach, U, np.nan), np.where(d <= reach, V, np.nan)
    calm = float(p.get("calm", DEFAULT_CALM))
    unit, unit_from = speed_unit(p, raster)
    if unit_from == "assumed":
        find.append({"id": "MAP-OPS-050", "severity": "INFO", "detail": {"unit": unit},
                     "message": f"vector_field: no unit given for the speed; {unit} assumed (the unit of u and v components in ERA5, GFS and "
                                "Open-Meteo's ms request); say unit: (m/s, km/h, kn) so the key cannot mislead"})
    keep = np.isfinite(U) & np.isfinite(V)
    if not keep.any():
        raise go.OpsError("vector_field: no grid point has a value (the stations or rasters do not reach the layer's area)")
    U, V, X, Y = U[keep], V[keep], X[keep], Y[keep]
    tx, ty = IX.ravel()[keep], IY.ravel()[keep]
    speed = np.hypot(U, V)
    bearing = to_bearing(U, V)
    is_calm = speed < calm
    out = gpd.GeoDataFrame({"u": np.round(U, 4), "v": np.round(V, 4), "speed": np.round(speed, 4), "bearing": np.where(is_calm, np.nan, np.round(bearing, 2)),
                            "direction_from": np.where(is_calm, np.nan, np.round((bearing + 180) % 360, 2)), "calm": is_calm, "tier": tiers(tx, ty)},
                           geometry=gpd.points_from_xy(X, Y), crs=crs)
    out = go._back(out, gdf.crs)
    if is_calm.all():
        find.append({"id": "MAP-OPS-039", "severity": "WARN", "detail": {"calm": calm},
                     "message": f"vector_field: every grid point is calm (speed under {calm:g}); check the units of the speed, or lower calm"})
    find.insert(0, {"id": "MAP-OPS-038", "severity": "INFO", "detail": {"arrows": int(len(out)), "calm": int(is_calm.sum())},
                    "message": f"vector_field: {len(out):,} arrow(s) on a grid every {step_words}, from {source}; each points the way the flow goes "
                               f"(to) and its length shows the speed; {int(is_calm.sum()):,} calm (under {calm:g}) drawn as dots. The key says "
                               "'to' or 'from'; draw with symbol {shape: arrow, rotate_field: bearing, length_field: speed}"})
    note = (f"Direction arrows from {source}, carried onto a grid every {step_words} in {crs} ({why})" + ("" if raster else " by inverse-distance "
            "weighting of the u and v components, never further than twice the stations' median spacing") + f"; arrows point the way the flow goes; "
            f"calm under {calm:g}.")
    return go.OpResult(out, [note], find, go._prov("vector_field", p, len(gdf), len(out), crs, spacing_m=round(step, 1), calm=calm, calm_points=int(is_calm.sum()),
                                                    direction_is=direction_is or ("to" if not raster and p.get("u") else None), source=source,
                                                    max_speed=round(float(speed.max()), 4), unit=unit or None, unit_from=unit_from,
                                                    method_note=f"Arrows from {source} on a regular grid; they point the way the flow goes"))


UNIT_HINTS = ((r"(km_?h|kmh|kph|km_?per_?h)", "km/h"), (r"(knots?|_kts?$|^kts?$|_kn$)", "kn"), (r"mph", "mph"), (r"(m_?s$|_ms_|mps|m_?per_?s)", "m/s"),
              (r"ft_?s$", "ft/s"))


def speed_unit(p: dict, raster: bool = False) -> tuple[str, str]:
    """5.23.0 (cold read of the golden vector field: "the legend value 5.61 has no unit, so I cannot tell whether it is m/s, mph or knots"):
    (unit, where it came from): the op's `unit:`; a unit the speed (or u) column's name carries (wind_kmh, speed_kn); else m/s for u and v
    components and rasters, the unit every reanalysis and model gives them ('assumed', with MAP-OPS-050); '' for a speed column that says
    nothing."""
    import re
    if str(p.get("unit") or "").strip():
        return str(p["unit"]).strip(), "unit"
    for col in (p.get("speed"), p.get("u"), p.get("u_raster")):
        name = str(col or "").lower()
        for pat, u in UNIT_HINTS:
            if name and re.search(pat, name):
                return u, f"the column name '{col}'"
    if raster or (p.get("u") and p.get("v")):
        return "m/s", "assumed"
    return "", ""


def _sample_pair(p, ctx, go, X, Y, crs):
    """The u and v rasters sampled at the grid points (X, Y in `crs`)."""
    import rasterio
    vals = []
    for key in ("u_raster", "v_raster"):
        src = p[key]
        if str(src).startswith("ref."):
            import raster_fetch as rf
            import geopandas as gpd
            b = gk.box_of(gk.measure(gpd.GeoSeries(gpd.points_from_xy(X, Y), crs=crs), 4326))
            r = (ctx.raster_fetch or (lambda eid, bb: rf.raster_for(eid, bb)))(str(src), tuple(b))
            path = Path(r["path"])
        else:
            path = go._local_path(src, ctx)
        if not path.is_file():
            raise go.OpsError(f"vector_field: raster not found: {src}")
        with rasterio.open(path) as ds:
            tr = gk.transformer(crs, ds.crs or "EPSG:4326")
            rx, ry = tr.transform(X, Y)
            band = int(p.get("band", 1))
            v = np.array([s[0] for s in ds.sample(list(zip(rx, ry, strict=True)), indexes=band)], dtype="float64")
            if ds.nodata is not None:
                v[v == ds.nodata] = np.nan
            l_, b_, r_, t_ = ds.bounds
            v[(rx < l_) | (rx > r_) | (ry < b_) | (ry > t_)] = np.nan
        vals.append(v)
    return vals[0], vals[1]


# ---------------------------------------------------------------------------------------------------------------- the arrow symbol
def arrow_path(x: float, y: float, length: float, angle_deg: float, width: float | None = None) -> str:
    """One arrow as a filled outline, centred on (x, y), pointing angle_deg clockwise from sheet-up; the head a third of its length."""
    from svg_draw import num
    w = width if width is not None else min(0.55, max(0.22, 0.11 * length))
    hl, hw = min(length * 0.38, max(0.9, 4 * w)), max(1.8 * w, min(1.6, 3.2 * w))
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)

    def pt(px, py):                                   # (px across, py along, up = -y) rotated about the centre
        return x + px * ca - py * sa, y + px * sa + py * ca
    half = length / 2
    pts = [pt(-w / 2, half), pt(-w / 2, -half + hl), pt(-hw / 2, -half + hl), pt(0, -half), pt(hw / 2, -half + hl), pt(w / 2, -half + hl), pt(w / 2, half)]
    return "M" + "L".join(f"{num(px)} {num(py)}" for px, py in pts) + "Z"


def lengths_mm(values, sym: dict, vmax: float | None = None, vmin: float | None = None) -> np.ndarray:
    """Arrow lengths on the sheet: the data's own range, from its smallest value (at length.min_mm, the floor) to its largest (at
    length.max_mm). 5.23.0 (cold read of the golden vector field: "arrow lengths look almost identical"): they were scaled from zero, so winds
    of 3 to 6 m/s all fell between 4.3 and 7 mm; the key now shows two reference arrows (the smallest and the largest), so a length is read
    against them, not as a share of zero."""
    mn, mx = length_bounds(sym)
    v = np.asarray(values, float)
    fin = np.isfinite(v)
    top = vmax if vmax is not None else (float(np.nanmax(v)) if fin.any() else 1.0)
    low = vmin if vmin is not None else (float(np.nanmin(v)) if fin.any() else 0.0)
    if not top > low:
        return np.where(fin, mx, mn).astype(float)
    return np.clip(mn + (mx - mn) * (np.where(fin, v, low) - low) / (top - low), mn, mx)


ARROW_FLOOR_MM = 2.5           # 5.23.0: the shortest arrow drawn; under this an arrow is only its head and its direction cannot be read


def length_bounds(sym: dict) -> tuple[float, float]:
    """(shortest, longest) arrow in mm: symbol.length's min_mm and max_mm, the shortest never under ARROW_FLOOR_MM (nor over the longest)."""
    ln = sym.get("length") or {}
    mn, mx = float(ln.get("min_mm", ARROW_MIN_MM)), float(ln.get("max_mm", ARROW_MAX_MM))
    return min(max(mn, ARROW_FLOOR_MM), mx), mx


SPACING_FLOOR_MM = 6.0          # 5.23.0: arrows never closer than this on the sheet ("the grid so dense that the swirls read as texture")
SPACING_PER_LENGTH = 1.3        # ...and never closer than this many times the longest arrow


def thin_to_spacing(mx, my, sel, tier, max_len: float) -> tuple[np.ndarray, int]:
    """5.23.0 (cold read of the golden vector field): the grid thinned on the sheet to a spacing the eye can follow: the coarser tiers (every
    2nd, then every 4th grid point) until neighbouring arrows stand at least max(SPACING_FLOOR_MM, SPACING_PER_LENGTH x the longest arrow)
    apart. -> (the rows kept, the tier kept: 2 all, 1 every 2nd, 0 every 4th)."""
    sel = np.asarray(sel, dtype=int)
    if len(sel) < 3 or tier is None:
        return sel, 2
    from scipy.spatial import cKDTree
    want = max(SPACING_FLOOR_MM, SPACING_PER_LENGTH * float(max_len))
    tier = np.asarray(tier)
    for t in (2, 1, 0):
        keep = sel[tier[sel] <= t]
        if len(keep) < 3:
            return keep, t
        xy = np.column_stack([np.asarray(mx, float)[keep], np.asarray(my, float)[keep]])
        dd, _ = cKDTree(xy).query(xy, k=2)
        if float(np.median(dd[:, 1])) >= want * 0.98 or t == 0:
            return keep, t
    return sel, 2


def arrow_markup(l, gdf, mx, my, sel, rot, fill: str, stroke: str, sw: float, num) -> str:
    """map_render's arrows for a `shape: arrow` layer: an arrow at each point with a heading, its length by `length_field`; calm points (no
    heading, or `calm` true) as small dots."""
    sym = l.symbol
    lf = sym.get("length_field")
    import pandas as pd
    vals = pd.to_numeric(gdf[lf], errors="coerce").to_numpy(dtype="float64", na_value=np.nan) if lf and lf in gdf.columns else np.ones(len(gdf))
    calm = gdf["calm"].to_numpy(dtype=bool) if "calm" in gdf.columns else np.zeros(len(gdf), bool)
    lo_, hi_ = value_range(vals, calm)
    lens = lengths_mm(vals, sym, hi_, lo_)
    if "tier" in gdf.columns and sym.get("thin", True) is not False:
        n0 = len(sel)
        sel, kept = thin_to_spacing(mx, my, sel, gdf["tier"].to_numpy(), float(np.nanmax(lens)) if len(lens) else ARROW_MAX_MM)
        l._arrow_thinned = {"from": int(n0), "to": int(len(sel)), "tier": int(kept)}
    has = np.array([i for i in sel if np.isfinite(rot[i]) and not calm[i]], dtype=int)
    dots = np.array([i for i in sel if not (np.isfinite(rot[i]) and not calm[i])], dtype=int)
    out = []
    if len(has):
        out.append(f'<path fill="{fill}" stroke="{stroke}" stroke-width="{num(min(sw, 0.12))}" stroke-linejoin="round" d="'
                   + "".join(arrow_path(float(mx[i]), float(my[i]), float(lens[i]), float(rot[i])) for i in has) + '"/>')
    if len(dots):
        import svg_draw as sd
        out.append(f'<path fill="{fill}" stroke="none" d="' + "".join(sd.symbol_paths("circle", mx[dots], my[dots], 0.7)) + '"/>')
    l._arrow_ref = {"value": hi_, "length_mm": float(lens.max()) if len(lens) else None, "low": lo_}
    return "".join(out)


def value_range(vals, calm=None) -> tuple[float | None, float | None]:
    """(smallest, largest) of the arrows' values, calm points left out (a calm point is a dot, not an arrow)."""
    v = np.asarray(vals, float)
    m = np.isfinite(v)
    if calm is not None and len(calm) == len(v):
        m2 = m & ~np.asarray(calm, bool)
        m = m2 if m2.any() else m
    if not m.any():
        return None, None
    return float(v[m].min()), float(v[m].max())


def _fmt(x: float) -> str:
    return f"{x:,.1f}" if abs(x) < 100 else f"{x:,.0f}"


def key(plan, l) -> None:
    """The arrow layer's key: two reference arrows (the smallest and the largest value, at the lengths the map draws them, with the unit),
    the calm dot, and which way the arrows point."""
    sym = l.symbol or {}
    if str(sym.get("shape", "")).lower() != "arrow" or l.legend_block is None:
        return
    lf = sym.get("length_field")
    import pandas as pd
    vals = pd.to_numeric(l.gdf[lf], errors="coerce").to_numpy(dtype="float64", na_value=np.nan) if lf and lf in l.gdf.columns else np.array([])
    calm = l.gdf["calm"].to_numpy(dtype=bool) if "calm" in l.gdf.columns else None
    unit = str(sym.get("unit") or "").strip()
    lo_, top = value_range(vals, calm) if len(vals) else (None, None)
    mn, mx = length_bounds(sym)
    u_ = f" {unit}" if unit else ""
    items = []
    if top is not None and lo_ is not None and top > lo_:
        items.append({"label": f"{_fmt(lo_)}{u_}", "shape": "arrow", "size_mm": mn, "fill": l.fill, "stroke": l.fill})
    items.append({"label": (f"{_fmt(top)}{u_}") if top is not None else str(l.title), "shape": "arrow",
                  "size_mm": mx, "fill": l.fill, "stroke": l.fill})
    if "calm" in l.gdf.columns and bool(l.gdf["calm"].astype(bool).any()):
        calm_v = None
        for pr in getattr(l, "ops_provenance", None) or []:
            if isinstance(pr, dict) and pr.get("op") == "vector_field":
                calm_v = pr.get("calm")
        items.append({"label": "Calm" + (f" (under {calm_v:g}{(' ' + unit) if unit else ''})" if calm_v is not None else ""), "shape": "circle",
                      "size_mm": 0.9, "fill": l.fill, "stroke": l.fill})
    to_from = str(sym.get("points") or "to")
    note = (l.legend_block.get("note") or f"Arrows point the way the flow goes ({to_from}); length shows {lf or 'the value'}")
    if unit and lf and unit not in note and lf in note:     # "length shows speed (m/s)"
        note = note.replace(lf, f"{lf} ({unit})", 1)
    l.legend_block = {**l.legend_block, "kind": "points", "items": items, "note": note, "own": True}


def web_svg(length_mm: float, fill: str, edge: str) -> str:
    """One arrow pointing up, in CSS pixels (turned on the page by `_rot`)."""
    px = limits.get("page_px_per_mm")
    L = max(6.0, length_mm * px * 1.4)
    w = math.ceil(max(L * 0.5, 8))
    h = math.ceil(L + 2)
    d = arrow_path(w / 2, h / 2, L, 0.0, width=max(1.4, L * 0.12))
    import svg_draw as sd
    return sd.svg_doc(w, h, f'<path d="{d}" fill="{fill}" stroke="{edge}" stroke-width="0.6" stroke-linejoin="round"/>')


# ---------------------------------------------------------------------------------------------------------------- Open-Meteo
def open_meteo_request(bbox, n: int = 8) -> tuple[str, dict, list[tuple[float, float]]]:
    """(url, params, points): one request for the current 10 m wind at an n x n grid inside bbox (W, S, E, N)."""
    w, s, e, nn = [float(v) for v in bbox]
    n = max(2, min(int(n), 30))
    lons = np.linspace(w, e, n + 2)[1:-1]
    lats = np.linspace(s, nn, n + 2)[1:-1]
    pts = [(float(round(x, 4)), float(round(y, 4))) for y in lats for x in lons]
    params = {"latitude": ",".join(f"{y:g}" for _x, y in pts), "longitude": ",".join(f"{x:g}" for x, _y in pts),
              "current": "wind_speed_10m,wind_direction_10m", "wind_speed_unit": "ms"}
    return OPEN_METEO, params, pts


def open_meteo_points(bbox, n: int = 8, http=None):
    """A station table (GeoDataFrame, EPSG:4326) of the current 10 m wind from Open-Meteo: speed (m/s) and direction (degrees, FROM)."""
    import geopandas as gpd
    url, params, pts = open_meteo_request(bbox, n)
    if http is None:
        import ogc_http as oh
        http = oh.SafeHTTP(limits={"timeout_s": 60, "max_bytes": 20_000_000})
    r = http.get(url, params, expect="json")
    body = r.json() if hasattr(r, "json") and callable(r.json) else json.loads(r.content)
    rows = body if isinstance(body, list) else [body]
    recs = []
    for (x, y), b in zip(pts, rows, strict=False):
        cur = (b or {}).get("current") or {}
        recs.append({"wind_speed": cur.get("wind_speed_10m"), "wind_dir": cur.get("wind_direction_10m"), "time": cur.get("time")})
    g = gpd.GeoDataFrame(recs, geometry=gpd.points_from_xy([p_[0] for p_ in pts[:len(recs)]], [p_[1] for p_ in pts[:len(recs)]]), crs="EPSG:4326")
    g.attrs["credit"] = "Weather data by Open-Meteo.com (CC BY 4.0)"
    return g


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("openmeteo", help="the current 10 m wind at a grid of points from Open-Meteo, as a station table")
    o.add_argument("--bbox", required=True, help="W,S,E,N in degrees")
    o.add_argument("--n", type=int, default=8)
    o.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    g = open_meteo_points([float(v) for v in a.bbox.split(",")], a.n)
    g.to_file(a.out, driver="GeoJSON")
    print(json.dumps({"out": a.out, "points": len(g), "columns": ["wind_speed (m/s)", "wind_dir (degrees, from)"],
                      "use": "{op: vector_field, speed: wind_speed, direction: wind_dir, direction_is: from}", "credit": g.attrs["credit"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
