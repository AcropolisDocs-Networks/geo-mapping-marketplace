"""interpolate: a surface from values measured at points (5.23.0, the map-types spec of 2026-12-03, T3; GIS Geography types 18 and 22).

    ops: [{op: interpolate, value: rsrp, method: idw | linear | rbf, power: 2, max_dist: auto, within: land, classes: 5, as: bands | lines | raster,
           unit: dBm}]

The samples' values are carried onto a grid in a metric CRS and the grid is cut into `classes` bands (polygons, the density surface's band
cutter), drawn as isolines (contour lines through the grid, labelled in the value's unit) or as a smooth surface (fine stacked bands with no
edges, drawn as a continuous ramp; `as: raster`). Rules (the spec's T3):

  - Nothing is drawn further than `max_dist` from a sample (default twice the median spacing between samples): no extrapolation. `linear`
    stops at the samples' hull as well. `within` keeps the surface inside another layer (the land).
  - A leave-one-out error (each sample predicted from the others: RMSE, and as a share of the value range) goes into the methods sentence and
    the op's record. Fewer than 10 samples is MAP-OPS-036; an error above 25 percent of the range is MAP-OPS-037.
  - The legend note is "Interpolated from N points (IDW)"; a surface from signal measurements is "interpolated measurements", never coverage
    (MAP-TEL-020 reads the op).
  - A date or time value gives "reached by" bands (type 22, a timeslice): each band is the area reached by its end date, the legend in dates.

No kriging (decision D3): it needs a variogram a person must judge. `idw` runs on numpy alone; `linear` and `rbf` use scipy.
"""
from __future__ import annotations

import math

import numpy as np

METHODS = ("idw", "linear", "rbf")
AS = ("bands", "lines", "raster")
MIN_SAMPLES = 10              # MAP-OPS-036 below this
MAX_ERROR_SHARE = 0.25        # MAP-OPS-037 above this share of the range
GRID_CELLS = 220              # the grid's longer side, in cells
IDW_NEIGHBOURS = 12
LOO_MAX = 400                 # at most this many samples are left out one at a time (a seeded subset beyond it)
SMOOTH_STEPS_PER_CLASS = 6
DAY_S = 86400.0
# 5.23.0 (cold read of the golden isolines: "broken, jagged pieces, tight loops round single stations, only two levels though the key says
# every 5 C"): isolines are traced from a smoothed surface (a Gaussian of LINE_SMOOTH x the median spacing of the samples over the grid, so
# a line follows the field the samples share, not each station's own wiggle), at an interval that gives LINE_LEVELS_MIN to LINE_LEVELS_MAX
# levels over the surface's range (at most 6, so the light bands between them stay within a choropleth's 7 classes), and a piece shorter
# than LINE_MIN_PIECE x the median spacing (a stub, or a loop round one sample) is left out. `smooth: 0` keeps the method's raw surface; `interval:` sets the step.
LINE_SMOOTH = 0.6
LINE_LEVELS_MIN = 4
LINE_LEVELS_MAX = 6
LINE_MIN_PIECE = 0.9
HULL_PAD = 0.75               # isolines and their fill reach this many median spacings past the samples' hull (never past max_dist)
NICE = (1, 2, 2.5, 5)


class InterpolateError(ValueError):
    """A refusal with a message that is safe to show."""


# ---------------------------------------------------------------------------------------------------------------- values
def as_numbers(series) -> tuple[np.ndarray, str]:
    """(values as floats, kind): 'number', or 'time' for dates and times (as days since 1970-01-01)."""
    import pandas as pd
    s = series
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    if pd.api.types.is_datetime64_any_dtype(s):
        t = pd.to_datetime(s, errors="coerce", utc=True)
        return ((t - epoch) / pd.Timedelta(days=1)).to_numpy(dtype="float64", na_value=np.nan), "time"
    num = pd.to_numeric(s, errors="coerce")
    if num.notna().sum() >= max(1, 0.8 * s.notna().sum()):
        return num.to_numpy(dtype="float64", na_value=np.nan), "number"
    t = pd.to_datetime(s.astype(str), errors="coerce", utc=True, format="mixed")
    if t.notna().sum() >= max(1, 0.8 * s.notna().sum()):
        return ((t - epoch) / pd.Timedelta(days=1)).to_numpy(dtype="float64", na_value=np.nan), "time"
    return num.to_numpy(dtype="float64", na_value=np.nan), "number"


def date_text(days: float, span_days: float) -> str:
    import datetime as dt
    d = dt.datetime(1970, 1, 1) + dt.timedelta(days=float(days))
    if span_days > 3 * 365:
        return d.strftime("%Y-%m")
    if span_days > 3:
        return d.strftime("%Y-%m-%d")
    return d.strftime("%Y-%m-%d %H:%M")


def fmt(v: float) -> str:
    a = abs(v)
    if a >= 1000:
        return f"{v:,.0f}"
    if a >= 10:
        return f"{v:.0f}"
    if a >= 1:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.3g}"


def nice_step(span: float, k: int) -> float:
    raw = span / max(1, k)
    if raw <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * e >= raw:
            return m * e
    return 10 * e


def levels_for(lo: float, hi: float, k: int, kind: str) -> np.ndarray:
    """k+1 band edges covering lo..hi: round numbers for values, even steps for dates."""
    if hi <= lo:
        hi = lo + 1.0
    if kind == "time":
        return np.linspace(lo, hi, k + 1)
    step = nice_step(hi - lo, k)
    start = math.floor(lo / step) * step
    lv = np.arange(start, hi + step * 1.0001, step)
    if len(lv) < 3:
        lv = np.linspace(lo, hi, k + 1)
    return lv.astype(float)


def widen_for_error(lv: np.ndarray, lo: float, hi: float, k: int, kind: str, rmse, keep: bool = False) -> tuple[np.ndarray, dict | None]:
    """5.23.0 (cold reads of the golden jobs, fixkeys 4): classes (or a line interval) narrower than the leave-one-out error claim a precision
    the samples do not have (RSRP classes 10 dB wide from samples off by 15 dB). The step is widened to the first round number at or above
    the error, so fewer, wider classes: -> (levels, {step_before, step, classes}) or (levels, None) when the error fits."""
    if keep or rmse is None or not np.isfinite(rmse) or rmse <= 0 or len(lv) < 2:
        return lv, None
    step0 = float(lv[1] - lv[0])
    if rmse <= step0:
        return lv, None
    if kind == "time":
        k2 = max(2, min(k - 1, int((hi - lo) // rmse)))
        if k2 >= k:
            return lv, None
        out = np.linspace(lo, hi, k2 + 1)
    else:
        step = nice_step(rmse, 1)
        start = math.floor(lo / step) * step
        out = np.arange(start, hi + step * 1.0001, step).astype(float)
        if len(out) < 3:                                 # one class is no map: two, split at a round number inside the range
            mid = round(((lo + hi) / 2) / step) * step
            out = np.array([start, mid if start < mid < hi else (lo + hi) / 2, max(hi, start + step)], dtype=float)
    if len(out) >= len(lv):
        return lv, None
    return out, {"step_before": step0, "step": float(out[1] - out[0]), "classes": int(len(out) - 1)}


def line_levels(lo: float, hi: float, rmse=None, keep: bool = False, interval=None) -> tuple[np.ndarray, dict | None]:
    """5.23.0: the isolines' levels: the round step that gives LINE_LEVELS_MIN to LINE_LEVELS_MAX levels strictly inside lo..hi (the finest
    such step at or above the leave-one-out error, else the coarsest that still gives LINE_LEVELS_MIN, said). -> (levels, info or None);
    `interval` sets the step outright."""
    if hi <= lo:
        return np.array([lo], dtype=float), None

    def inner(step):
        start = math.floor(lo / step) * step
        return np.array([v for v in np.arange(start, hi + step, step) if lo < v < hi], dtype=float)
    if interval:
        return inner(float(interval)), None
    e0 = math.floor(math.log10((hi - lo) / LINE_LEVELS_MAX)) - 1
    steps = sorted({round(m * 10 ** e, 12) for e in range(e0, e0 + 4) for m in NICE})
    ok = [st for st in steps if LINE_LEVELS_MIN <= len(inner(st)) <= LINE_LEVELS_MAX]
    if not ok:                                         # a narrow range: the step that gives the most levels up to the most
        ok = [max((st for st in steps if len(inner(st)) <= LINE_LEVELS_MAX), key=lambda st: (len(inner(st)), -st))]
    fine = ok[0]
    info = None
    if rmse is not None and np.isfinite(rmse) and rmse > fine and not keep:
        wide = [st for st in ok if st >= rmse]
        if wide:
            info = {"step_before": fine, "step": wide[0], "classes": len(inner(wide[0]))}
            fine = wide[0]
        else:
            fine = ok[-1]
            info = {"step_before": ok[0], "step": fine, "classes": len(inner(fine)), "kept": True}
    return inner(fine), info


def smooth_grid(z: np.ndarray, sigma_cells: float) -> np.ndarray:
    """5.23.0: a Gaussian of the grid that ignores the cells left empty (normalised convolution), the empty cells kept empty."""
    if sigma_cells <= 0.5:
        return z
    try:
        from scipy.ndimage import gaussian_filter
    except ImportError:
        return z
    ok = np.isfinite(z)
    num = gaussian_filter(np.where(ok, z, 0.0), sigma_cells, mode="nearest")
    den = gaussian_filter(ok.astype(float), sigma_cells, mode="nearest")
    out = np.where(den > 1e-6, num / np.maximum(den, 1e-6), np.nan)
    return np.where(ok, out, np.nan)


# ---------------------------------------------------------------------------------------------------------------- estimators
def median_spacing(x, y) -> float:
    """The median distance from each sample to its nearest neighbour."""
    pts = np.column_stack([x, y])
    if len(pts) < 2:
        return 0.0
    try:
        from scipy.spatial import cKDTree
        d, _ = cKDTree(pts).query(pts, k=2)
        return float(np.median(d[:, 1]))
    except ImportError:
        best = []
        for i in range(len(pts)):
            dd = np.hypot(pts[:, 0] - pts[i, 0], pts[:, 1] - pts[i, 1])
            dd[i] = np.inf
            best.append(dd.min())
        return float(np.median(best))


def idw(x, y, v, qx, qy, power: float = 2.0, k: int = IDW_NEIGHBOURS) -> np.ndarray:
    """Inverse-distance weighting from the k nearest samples (numpy alone when scipy is missing)."""
    pts = np.column_stack([x, y])
    q = np.column_stack([qx, qy])
    k = min(k, len(pts))
    try:
        from scipy.spatial import cKDTree
        d, i = cKDTree(pts).query(q, k=k)
        if k == 1:
            d, i = d[:, None], i[:, None]
    except ImportError:
        out = np.empty(len(q))
        for s in range(0, len(q), 2000):
            qq = q[s:s + 2000]
            dd = np.hypot(qq[:, None, 0] - pts[None, :, 0], qq[:, None, 1] - pts[None, :, 1])
            ii = np.argsort(dd, axis=1)[:, :k]
            d_ = np.take_along_axis(dd, ii, axis=1)
            out[s:s + 2000] = _idw_rows(d_, v[ii], power)
        return out
    return _idw_rows(d, v[i], power)


def _idw_rows(d, vv, power):
    exact = d < 1e-9
    w = 1.0 / np.maximum(d, 1e-9) ** power
    est = (w * vv).sum(axis=1) / w.sum(axis=1)
    hit = exact.any(axis=1)
    if hit.any():                                            # a query on a sample takes the sample's value
        est[hit] = vv[hit, np.argmax(exact[hit], axis=1)]
    return est


def estimate(method: str, x, y, v, qx, qy, power: float = 2.0) -> np.ndarray:
    if method == "idw":
        return idw(x, y, v, qx, qy, power)
    try:
        import scipy.interpolate as si
    except ImportError:
        raise InterpolateError(f"interpolate method {method} needs scipy (python3 -m pip install scipy); method idw runs without it") from None
    if method == "linear":
        if len(x) < 3:
            raise InterpolateError("interpolate method linear needs at least 3 samples")
        return si.griddata(np.column_stack([x, y]), v, (qx, qy), method="linear")
    if method == "rbf":
        sc = max(float(np.ptp(x)), float(np.ptp(y)), 1.0)           # thin-plate splines on coordinates scaled to about 1
        f = si.RBFInterpolator(np.column_stack([x, y]) / sc, v, kernel="thin_plate_spline", neighbors=min(len(x), 60), smoothing=0.0)
        return f(np.column_stack([qx, qy]) / sc)
    raise InterpolateError(f"interpolate method is one of {', '.join(METHODS)}, not '{method}'")


def leave_one_out(method: str, x, y, v, power: float = 2.0, cap: int = LOO_MAX, seed: int = 7) -> dict:
    """Each sample predicted from the others: {rmse, share (of the value range), n (samples tried)}."""
    n = len(v)
    idx = np.arange(n)
    if n > cap:
        idx = np.sort(np.random.default_rng(seed).choice(n, cap, replace=False))
    err = []
    for i in idx:
        m = np.ones(n, dtype=bool)
        m[i] = False
        try:
            p = estimate(method, x[m], y[m], v[m], np.array([x[i]]), np.array([y[i]]), power)[0]
        except Exception:  # noqa: BLE001 - a sample the others cannot reach (outside their hull) is not scored
            continue
        if np.isfinite(p):
            err.append(p - v[i])
    rng = float(np.nanmax(v) - np.nanmin(v)) if n else 0.0
    if not err:
        return {"rmse": None, "share": None, "n": 0, "range": rng}
    rmse = float(np.sqrt(np.mean(np.square(err))))
    return {"rmse": rmse, "share": (rmse / rng) if rng > 0 else 0.0, "n": len(err), "range": rng}


def grid(x, y, v, method: str, power: float, max_dist: float, cells: int = GRID_CELLS):
    """(xs, ys, z): the surface on a grid over the samples padded by max_dist; cells further than max_dist from every sample are NaN."""
    pad = max_dist
    x0, x1, y0, y1 = x.min() - pad, x.max() + pad, y.min() - pad, y.max() + pad
    cell = max(x1 - x0, y1 - y0) / cells
    xs = np.arange(x0 + cell / 2, x1, cell)
    ys = np.arange(y0 + cell / 2, y1, cell)
    X, Y = np.meshgrid(xs, ys)
    z = estimate(method, x, y, v, X.ravel(), Y.ravel(), power).reshape(X.shape)
    try:
        from scipy.spatial import cKDTree
        d, _ = cKDTree(np.column_stack([x, y])).query(np.column_stack([X.ravel(), Y.ravel()]), k=1)
    except ImportError:
        d = np.min(np.hypot(X.ravel()[:, None] - x[None, :], Y.ravel()[:, None] - y[None, :]), axis=1)
    z = np.where(d.reshape(X.shape) <= max_dist, z, np.nan)
    return xs, ys, z, cell


# ---------------------------------------------------------------------------------------------------------------- the op
def run(gdf, p: dict, ctx, go):
    """The interpolate op (geo_ops passes itself as `go` for its helpers: measure_crs, OpResult, _prov, ...)."""
    import geopandas as gpd
    import shapely

    import thematic as tm
    go._require_crs(gdf, "interpolate")
    if go._families(gdf) - {"Point"}:
        raise go.OpsError("interpolate needs a point layer of samples (the places a value was measured)")
    val = p.get("value")
    if not val or val not in gdf.columns:
        raise go.OpsError("interpolate needs value: the column measured at each point" + (f" ('{val}' is not a column)" if val else ""))
    method = str(p.get("method") or "idw").lower()
    if method not in METHODS:
        raise go.OpsError(f"interpolate method is one of {', '.join(METHODS)}, not '{method}' (no kriging: it needs a variogram a person must judge)")
    shape = str(p.get("as") or "bands").lower()
    if shape not in AS:
        raise go.OpsError(f"interpolate as is one of {', '.join(AS)}, not '{shape}'")
    k = int(p.get("classes", 5))
    if not 2 <= k <= 9:
        raise go.OpsError("interpolate classes is between 2 and 9")
    power = float(p.get("power", 2.0))
    unit = str(p.get("unit") or "").strip()
    if not unit and p.get("unit") is None:
        # 5.23.0 (cold reads of the golden jobs, fixkeys 3): the unit read from the column's name when the op names none (rsrp -> dBm,
        # temp_c -> °C), so the bands, the isolines and the error carry it; unit: "" keeps none
        import reader_words as rw
        unit = rw.unit_for(val) or ""
    crs, why = go.measure_crs(gdf, "distance", ctx=ctx)
    m = go._in_measure(gdf, crs)
    v, kind = as_numbers(m[val])
    x, y = m.geometry.x.to_numpy(), m.geometry.y.to_numpy()
    ok = np.isfinite(v) & np.isfinite(x) & np.isfinite(y)
    x, y, v = x[ok], y[ok], v[ok]
    # one value per place: samples at the same spot (to 1 m) are averaged, or IDW and the triangulation see a zero distance
    key = np.round(x).astype(np.int64) * 1_000_003 + np.round(y).astype(np.int64)
    _u, first, inv = np.unique(key, return_index=True, return_inverse=True)
    if len(first) < len(v):
        v = np.bincount(inv, weights=v) / np.bincount(inv)
        x, y = x[first], y[first]
    n = len(v)
    if n < 3:
        raise go.OpsError(f"interpolate needs at least 3 samples with a value in '{val}' (it has {n})")
    find = []
    if n < MIN_SAMPLES:
        find.append({"id": "MAP-OPS-036", "severity": "WARN", "detail": {"samples": n},
                     "message": f"interpolate: only {n} sample(s) with a value; a surface from fewer than {MIN_SAMPLES} is mostly guesswork between "
                                "them. Draw the samples themselves (graduated points), or measure more places"})
    spacing = median_spacing(x, y)
    md = p.get("max_dist", "auto")
    if md in (None, "auto"):
        max_dist = 2.0 * spacing if spacing > 0 else max(float(np.ptp(x)), float(np.ptp(y))) / 4
        md_words = f"{go._fmt(max_dist)} m (twice the median spacing of the samples)"
    else:
        num, u = go.parse_distance(md, p.get("units"), "max_dist")
        max_dist = num * go.UNITS_M[u]
        md_words = f"{go._fmt(max_dist)} m"
    like_lines = (shape == "lines" or str(p.get("levels") or "") == "lines") and kind != "time"
    try:
        xs, ys, z, cell = grid(x, y, v, method, power, max_dist * (1.15 if like_lines else 1.0))
        loo = leave_one_out(method, x, y, v, power)
    except InterpolateError as ex:
        raise go.OpsError(f"interpolate: {ex}") from None
    if not np.isfinite(z).any():
        raise go.OpsError("interpolate: no grid cell lies within max_dist of a sample; give a larger max_dist")
    smooth_m = 0.0
    # 5.23.0: `levels: lines` cuts bands at the isolines' levels from the same smoothed surface (the light fill under isolines, so a reader
    # sees which side of a line is higher)
    if like_lines:
        sm = p.get("smooth", "auto")
        smooth_m = (LINE_SMOOTH * spacing) if sm in (None, "auto", True) else max(0.0, float(sm or 0) * spacing)
        z = smooth_grid(z, smooth_m / cell)
    clip_ = None
    lo, hi = float(np.nanmin(z)), float(np.nanmax(z))
    if like_lines:
        # 5.23.0: isolines and their fill end on a smooth outline, the samples' hull a little widened and never past max_dist from a sample
        # (the grid's own edge drew a staircase of cells); the levels span the values inside it, so no band is keyed that is not drawn
        hull = shapely.convex_hull(shapely.multipoints(np.column_stack([x, y])))
        reach = shapely.union_all(shapely.buffer(shapely.points(np.column_stack([x, y])), max_dist, quad_segs=16))
        clip_ = shapely.intersection(shapely.buffer(hull, HULL_PAD * spacing, quad_segs=16), reach)
        XX, YY = np.meshgrid(xs, ys)
        inside = shapely.contains_xy(clip_, XX, YY) & np.isfinite(z)
        if inside.any():
            lo, hi = float(z[inside].min()), float(z[inside].max())
    span_days = hi - lo
    lab = (lambda d: date_text(d, span_days)) if kind == "time" else (lambda q: fmt(q) + (f" {unit}" if unit else ""))

    def rng(a, b):                                    # "-100 to -95 dBm": the unit once
        return f"{fmt(a)} to {fmt(b)}" + (f" {unit}" if unit else "")
    if like_lines:
        inner_lv, widened = line_levels(lo, hi, loo.get("rmse"), keep=bool(p.get("keep_classes")), interval=p.get("interval"))
        step_ = float(widened["step"]) if widened else (float(inner_lv[1] - inner_lv[0]) if len(inner_lv) > 1 else max(hi - lo, 1e-9))
        lv = np.concatenate([[inner_lv[0] - step_] if len(inner_lv) else [lo], inner_lv, [inner_lv[-1] + step_] if len(inner_lv) else [hi]])
    else:
        lv = levels_for(lo, hi, k, kind)
        lv, widened = widen_for_error(lv, lo, hi, k, kind, loo.get("rmse"), keep=bool(p.get("keep_classes")))
    if like_lines and len(lv) > 1:
        # 5.23.0: values at a step of 2.5 are written 17.5 and 22.5 (fmt wrote 18 and 22, so "15 to 18" and "18 to 20" read as uneven bands)
        dec = 0 if abs(float(lv[1] - lv[0]) - round(float(lv[1] - lv[0]))) < 1e-9 else 1
        lab = (lambda q: f"{q:,.{dec}f}".rstrip("0").rstrip(".") + (f" {unit}" if unit else "") if dec else f"{q:,.0f}" + (f" {unit}" if unit else ""))  # noqa: E731
        rng = (lambda a, b: f"{a:,.{dec}f} to {b:,.{dec}f}" + (f" {unit}" if unit else ""))                  # noqa: E731
    if widened and widened.get("kept"):
        u_ = f" {unit}" if unit else ""
        find.append({"id": "MAP-OPS-047", "severity": "WARN", "detail": {"rmse": loo["rmse"], **widened},
                     "message": f"interpolate: the leave-one-out error ({fmt(loo['rmse'])}{u_}) is wider than the line interval "
                                f"({fmt(widened['step'])}{u_}), and a wider one would leave fewer than {LINE_LEVELS_MIN} lines over the range; the "
                                "lines show the trend the samples share, not values to read to the interval. Measure more places to earn it"})
    elif widened:
        u_ = " days" if kind == "time" else (f" {unit}" if unit else "")
        find.append({"id": "MAP-OPS-047", "severity": "WARN", "detail": {"rmse": loo["rmse"], **widened},
                     "message": f"interpolate: the leave-one-out error ({fmt(loo['rmse'])}{u_}) is wider than a "
                                f"{'line interval' if shape == 'lines' else 'class'} ({fmt(widened['step_before'])}{u_}), so a "
                                f"{'line' if shape == 'lines' else 'band edge'} could not be placed better than that; "
                                f"{'the interval is' if shape == 'lines' else 'the classes are'} widened to {fmt(widened['step'])}{u_} "
                                f"({widened['classes']} {'level(s)' if shape == 'lines' else 'class(es)'}). keep_classes: true keeps the "
                                "finer ones; measure more places to earn them"})
    zz = np.ma.masked_invalid(z)
    rows, geoms = [], []
    line_note = None
    if shape == "lines":
        import raster_io as rio
        from rasterio.transform import Affine
        tr = Affine(cell, 0, xs[0] - cell / 2, 0, cell, ys[0] - cell / 2)         # rows run upward here: y = f + e * (row + 0.5)
        inner = [q for q in lv if lo < q < hi]
        cl = rio.contours(np.asarray(zz.filled(np.nan)), tr, crs, levels=inner, index_every=0)
        min_piece = LINE_MIN_PIECE * spacing if (kind != "time" and p.get("min_piece") is None) else float(p.get("min_piece") or 0) * spacing
        dropped = 0
        for _, r in cl.iterrows():
            g_ = r.geometry
            if min_piece > 0 and g_.length < min_piece:
                dropped += 1                          # 5.23.0: a stub, or a loop round one sample, is no line of the field
                continue
            rows.append({"value": float(r["elevation"]), "label": lab(float(r["elevation"])), "index": False})
            geoms.append(g_)
        if dropped:
            line_note = f"{dropped} piece(s) shorter than {go._fmt(min_piece)} m left out"
    elif shape == "raster":
        nf = min(48, k * SMOOTH_STEPS_PER_CLASS)
        fine = np.linspace(lo, hi, nf + 1)
        fine[-1] = hi * (1 + 1e-9) + 1e-12
        parts = tm.bands(xs, ys, zz, fine)
        cum, stack = None, []
        for flo, _fhi, g in reversed(parts):
            cum = go._clean_area(g if cum is None else shapely.union(cum, go._clean_area(g, cell)), cell)
            stack.append((flo, cum))
        for j, (flo, g) in enumerate(reversed(stack)):
            ci = int(min(k - 1, max(0, np.searchsorted(lv, flo, side="right") - 1)))
            rows.append({"band": ci + 1, "band_fine": j + 1, "tone": round((j + 0.5) / len(stack), 4), "value_min": round(float(flo), 6),
                         "value_max": round(hi, 6), "band_label": rng(lv[ci], lv[ci + 1]) if kind != "time" else f"Reached by {lab(lv[ci + 1])}"})
            geoms.append(g)
    else:
        lv2 = lv.copy()
        lv2[-1] = max(lv2[-1], hi) * (1 + 1e-9) + 1e-12 if hi >= 0 else max(lv2[-1], hi + 1e-9)
        for i, (blo, bhi, g) in enumerate(tm.bands(xs, ys, zz, lv2)):
            j = int(np.searchsorted(lv, blo, side="right") - 1)
            j = min(max(j, 0), len(lv) - 2)
            label = (f"Reached by {lab(lv[j + 1])}" if kind == "time" else rng(lv[j], lv[j + 1]))
            rows.append({"band": j + 1, "value_min": round(float(lv[j]), 6), "value_max": round(float(lv[j + 1]), 6), "band_label": label})
            geoms.append(go._clean_area(g, cell))
    if clip_ is not None and geoms:
        keep_ = []
        for i_, g_ in enumerate(geoms):
            gg = shapely.intersection(g_, clip_)
            if gg is not None and not gg.is_empty:
                geoms[i_] = gg
                keep_.append(i_)
        rows, geoms = [rows[i_] for i_ in keep_], [geoms[i_] for i_ in keep_]
    cols = ["band", "value_min", "value_max", "band_label"] if shape != "lines" else ["value", "label", "index"]
    out = gpd.GeoDataFrame(rows, geometry=geoms, crs=crs) if rows else gpd.GeoDataFrame(columns=cols + ["geometry"], geometry="geometry", crs=crs)
    steps = []
    if shape == "lines":
        if smooth_m > 0:
            steps.append(f"lines traced from the surface smoothed over {go._fmt(smooth_m)} m (smooth: 0 keeps the raw surface)")
        if line_note:
            steps.append(line_note)
    if p.get("within") and len(out):
        other = ctx.other(p["within"], "interpolate")
        if go._families(other) - {"Polygon"}:
            raise go.OpsError(f"interpolate within: layer '{p['within']}' must be polygons (the land, a study area)")
        mask = shapely.union_all(shapely.make_valid(np.asarray(go._in_measure(other, crs).geometry.values, dtype=object)))
        out = out.set_geometry(gpd.GeoSeries(shapely.intersection(np.asarray(out.geometry.values, dtype=object), mask), crs=crs))
        out = out[~out.geometry.is_empty].reset_index(drop=True)
        steps.append(f"kept inside layer '{p['within']}'")
    out = go._back(out, gdf.crs)
    mname = {"idw": "IDW", "linear": "linear", "rbf": "RBF"}[method]
    err_words = (f"a leave-one-out error of {fmt(loo['rmse'])}{(' days' if kind == 'time' else (' ' + unit if unit else ''))} RMSE "
                 f"({loo['share']:.0%} of the range, {loo['n']} sample(s) each predicted from the others)") if loo["rmse"] is not None else \
        "no leave-one-out error (no sample could be predicted from the others)"
    if loo["share"] is not None and loo["share"] > MAX_ERROR_SHARE:
        find.append({"id": "MAP-OPS-037", "severity": "WARN", "detail": loo,
                     "message": f"interpolate: the leave-one-out error is {loo['share']:.0%} of the value range (over {MAX_ERROR_SHARE:.0%}); the surface "
                                "does not hold between the samples. Draw the samples themselves, or try method linear or a smaller max_dist"})
    legend_note = f"Interpolated from {n} points ({mname})" + ("; each band is reached by its end date" if kind == "time" else "")
    find.insert(0, {"id": "MAP-OPS-035", "severity": "INFO", "detail": {"samples": n, "method": method, "loo": loo},
                    "message": f"interpolate: {legend_note.lower()[0] + legend_note[1:]}; nothing drawn further than {md_words} from a sample; "
                               f"{err_words}. Values between samples are estimates, not measurements (interpolated measurements, never "
                               "coverage); draw the samples on top"})
    note = (f"Surface of {val} interpolated from {n} sample point(s) by {mname}{f' (power {power:g})' if method == 'idw' else ''} on a {go._fmt(cell)} m grid "
            f"in {crs} ({why}); nothing drawn further than {md_words} from a sample (no extrapolation); {err_words}; "
            + {"bands": f"{len(out)} band(s)", "lines": f"{len(out)} isoline(s)", "raster": f"a smooth surface of {len(out)} fine step(s)"}[shape]
            + (" read as 'reached by' a date" if kind == "time" else "") + "." + "".join(f" {s[0].upper() + s[1:]}." for s in steps))
    return go.OpResult(out, [note], find, go._prov("interpolate", p, len(gdf), len(out), crs, method=method, samples=n, value=val, value_kind=kind,
                                                    max_dist_m=round(max_dist, 1), cell_m=round(cell, 1), loo=loo, levels=[round(float(q), 6) for q in lv],
                                                    labels=[rng(lv[i], lv[i + 1]) if kind != "time" else f"Reached by {lab(lv[i + 1])}"
                                                            for i in range(len(lv) - 1)],
                                                    legend_note=legend_note, unit=unit or None, shape=shape,
                                                    method_note=f"{legend_note}; leave-one-out RMSE {fmt(loo['rmse']) if loo['rmse'] is not None else 'n/a'}"
                                                                + (" days" if kind == "time" and loo["rmse"] is not None else (f" {unit}" if unit and loo["rmse"] is not None else ""))))
