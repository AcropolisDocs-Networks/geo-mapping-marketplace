#!/usr/bin/env python3
"""cartogram: areas resized by a value (5.21.0, the map-types spec of 2026-12-03, T1; GIS Geography types 6, 16 and 17).

    cartogram.py morph --spec map.yaml --layer ID --out DIR [--seconds 30] [--sizes slide]   a morph video, true shape to cartogram

Three methods, all run by the `cartogram` op (geo_ops.op_cartogram) in an equal-area CRS:

  contiguous     a diffusion (density-equalizing) cartogram after Gastner and Newman (2004): each area's density (value / area) is laid on a
                 grid, the sea at the mean density, and the density is let diffuse; every vertex rides the flow (v = -grad rho / rho) until
                 the density is even. The flow is solved with numpy's FFT on the grid mirrored to make it periodic, so no scipy is needed.
                 Every vertex moves with the same field, so borders stay shared. A pass is repeated on the moved shapes until the mean area
                 error is under `max_error` (default 0.05) or after 15 passes; the error reached is reported.
  noncontiguous  each area scaled about its centroid by the square root of its density over the highest density (Olson 1976): nothing
                 grows, nothing overlaps; the area with the highest density keeps its true size.
  dorling        a circle (or a square, `shape: square`) per area with its area proportional to the value, started at the area's centroid
                 and pushed apart from the circles it overlaps while each is pulled back toward its own centroid (Dorling 1996). The mean
                 displacement is reported; an area moved further than its own width is said.

The ground no longer measures distance on any of them: the map's scale bar goes off (intent `cartogram` sets it), the legend
says what the area shows, the locator shows the true shape, and no tile basemap is drawn under it.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import geom as gk
import limits

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

METHODS = ("contiguous", "noncontiguous", "dorling")
MAX_PASSES = 25
GRID_CELLS = 256              # cells along the longer side of the window (the FFT runs on twice this, mirrored), up to MANY areas
GRID_CELLS_MANY = 512         # 5.21.0 (spike S3): above MANY areas, so a small area still covers a few cells
MANY = 300
STEP = 0.3
DENSIFY = 1.0                 # cells: the longest edge moved as one straight line
BLUR = 0.5                    # cells: rho0 smoothed this much before each pass
FLOOR_SHARE = 0.01            # an area with no value or zero is drawn at 1% of the mean density (said: MAP-OPS-032)
DORLING_FILL = 0.40           # the circles together cover this share of the areas' total area
DORLING_STEPS = 400
MORPH_HOLD_S = limits.get("morph_hold_s")             # a picture of a morph --seconds long
MORPH_HOLD_MIN_S = limits.get("morph_hold_min_s")        # one frame of the video


class CartogramError(ValueError):
    pass


def size_note(op: dict, what: str) -> str:
    """The key's line on what the size of a shape shows."""
    dorling = str(op.get("method") or "").lower() == "dorling"
    kind = ("Square area" if str(op.get("shape")) == "square" else "Circle area") if dorling else "Area"
    return f"{kind} shows {what}"


def is_size_note(text) -> bool:
    """True for a line size_note wrote: the phone's small key says it too, since half of such a map is its sizes."""
    return bool(re.match(r"(Square area|Circle area|Area) shows ", str(text or "")))


def _round_words(v: float) -> str:
    return f"{v / 1e9:g} billion" if v >= 1e9 else f"{v / 1e6:g} million" if v >= 1e6 else f"{v:,.0f}" if v >= 10 else f"{v:g}"


def size_key(plan, l) -> dict | None:
    """The key's rows for what the size shows: circles of round values as large as the map draws them, or the square a round value fills. None for a
    frame on the way from one shape to the other, whose areas do not show the value yet."""
    import legend as lg
    from display import symbols
    op = next((o for o in (l.spec or {}).get("ops") or [] if isinstance(o, dict) and str(o.get("op")).lower() == "cartogram"), None)
    value = str((op or {}).get("value") or "")
    if op is None or l.kind != "polygon" or l.gdf is None or value not in l.gdf.columns or getattr(plan, "look", "classic") == "classic":
        return None
    v, a = l.gdf[value].to_numpy(dtype="float64", na_value=np.nan), l.gdf.geometry.area.to_numpy(float)
    ok = np.isfinite(v) & (v > 0) & (a > 0)
    if not ok.any() or str(op.get("method") or "").lower() == "noncontiguous":
        return None
    v, a = v[ok], a[ok]
    unit = float(a.sum() / v.sum()) * symbols.sheet_frame(plan).scale ** 2             # mm2 for one of the value
    t, round_ = plan.tokens, str(op.get("method") or "").lower() == "dorling" and str(op.get("shape") or "circle") == "circle"
    fill = t.get("no_data") or t["frame"]
    title = size_note(op, size_words(l.spec, op))
    most = limits.get("size_key_square_mm") ** 2 / unit                # as much as the largest sample may hold
    top = max(m * 10.0 ** k for k in (math.floor(math.log10(most)) - 1, math.floor(math.log10(most))) for m in (1, 2, 5) if m * 10.0 ** k <= most * (1 + 1e-9))
    if round_:
        held = [x for x in v if x <= top] if v.max() > top else list(v)
        blk = lg.proportional_block({"id": l.id, "title": title, "legend": {}}, t, [*held, min(top, float(v.max()))], lambda x: math.sqrt(unit * x / math.pi), _round_words, fill)
        return {**blk, "sizes": True, "items": [{**it, "several": True} for it in blk["items"]]}
    return {"layer": l.id, "title": title, "kind": "points", "note": None, "sizes": True,
            "items": [{"label": _round_words(top), "shape": "square", "size_mm": round(math.sqrt(unit * top), 3), "fill": fill, "stroke": t["background"], "several": True}]}


def size_words(layer: dict, op: dict) -> str:
    """What the size of an area shows, in words: the value the areas are sized by, and never the measure that colours them (a map sized by people
    and coloured by density said "Area shows people per km²"). "population in 2020" of a column pop_2020."""
    import webmap
    value = str(op.get("value"))
    legend, popup = layer.get("legend") or {}, layer.get("popup") if isinstance(layer.get("popup"), dict) else {}
    given = (popup.get("labels") or {}).get(value) if isinstance(popup.get("labels"), dict) else None
    if not given and str(layer.get("value_field") or value) == value:
        given = legend.get("title") or layer.get("name")
    what = str(given or webmap.field_label(value))
    what = re.sub(r"(?<=[a-z)])(?<! in)[ ,]+((?:19|20)\d\d)$", r" in \1", what)
    return what[:1].lower() + what[1:] if what[:2] != what[:2].upper() else what


# ---------------------------------------------------------------------------------------------------------------- contiguous (diffusion)
def _grid(bounds, cells: int):
    """A square-celled grid round the bounds with a margin of half the larger side (the 'sea'). -> (x0, y0, h, nx, ny)."""
    minx, miny, maxx, maxy = bounds
    w, hgt = maxx - minx, maxy - miny
    side = max(w, hgt) or 1.0
    pad = 0.5 * side
    h = (side + 2 * pad) / cells
    nx = int(math.ceil((w + 2 * pad) / h))
    ny = int(math.ceil((hgt + 2 * pad) / h))
    return minx - pad, miny - pad, h, nx, ny


def _density_grid(geoms, dens, x0, y0, h, nx, ny, sea: float):
    """rho on cell centres: each area's density inside it, the mean elsewhere."""
    import shapely
    rho = np.full((ny, nx), sea, dtype=float)
    xs = x0 + (np.arange(nx) + 0.5) * h
    ys = y0 + (np.arange(ny) + 0.5) * h
    for g, d in zip(geoms, dens):
        if g is None or g.is_empty:
            continue
        bx0, by0, bx1, by1 = g.bounds
        i0, i1 = max(0, int((bx0 - x0) / h) - 1), min(nx, int((bx1 - x0) / h) + 2)
        j0, j1 = max(0, int((by0 - y0) / h) - 1), min(ny, int((by1 - y0) / h) + 2)
        if i1 <= i0 or j1 <= j0:
            continue
        gx, gy = np.meshgrid(xs[i0:i1], ys[j0:j1])
        inside = shapely.contains_xy(g, gx, gy)
        if not inside.any():                                     # an area smaller than a cell: its density on the cell under its centre
            c = g.representative_point()
            i, j = int((c.x - x0) / h), int((c.y - y0) / h)
            if 0 <= i < nx and 0 <= j < ny:
                rho[j, i] = d
            continue
        sub = rho[j0:j1, i0:i1]
        sub[inside] = d
    return rho


def _flow_fields(rho):
    """The FFT of rho mirrored both ways (a periodic, even field: the cosine transform), and the wave numbers."""
    ny, nx = rho.shape
    big = np.zeros((2 * ny, 2 * nx))
    big[:ny, :nx] = rho
    big[:ny, nx:] = rho[:, ::-1]
    big[ny:, :nx] = rho[::-1, :]
    big[ny:, nx:] = rho[::-1, ::-1]
    F = np.fft.rfft2(big)
    ky = 2 * np.pi * np.fft.fftfreq(2 * ny)[:, None]
    kx = 2 * np.pi * np.fft.rfftfreq(2 * nx)[None, :]
    return F, kx, ky


def _velocity(F, kx, ky, t: float, ny: int, nx: int):
    """vx, vy on the grid at time t: -grad rho / rho, rho having diffused for t (cell units)."""
    damp = np.exp(-(kx ** 2 + ky ** 2) * t)
    Ft = F * damp
    rho = np.fft.irfft2(Ft, s=(2 * ny, 2 * nx))[:ny, :nx]
    gx = np.fft.irfft2(1j * kx * Ft, s=(2 * ny, 2 * nx))[:ny, :nx]
    gy = np.fft.irfft2(1j * ky * Ft, s=(2 * ny, 2 * nx))[:ny, :nx]
    rho = np.maximum(rho, 1e-12)
    return -gx / rho, -gy / rho


def _bilinear(field, px, py):
    """field (ny, nx) sampled at cell-centre coordinates px, py (cell units, 0 = the first centre)."""
    ny, nx = field.shape
    px = np.clip(px, 0, nx - 1.000001)
    py = np.clip(py, 0, ny - 1.000001)
    i, j = np.floor(px).astype(int), np.floor(py).astype(int)
    fx, fy = px - i, py - j
    return (field[j, i] * (1 - fx) * (1 - fy) + field[j, i + 1] * fx * (1 - fy) + field[j + 1, i] * (1 - fx) * fy + field[j + 1, i + 1] * fx * fy)


def _diffuse(points_xy, rho, max_steps: int = 3000, blur: float = 1.0):
    """Move points (cell units) along the flow that evens the density. -> moved points.

    5.21.0 (spike S3): the fast flow-based form (Gastner, Seguy and More, PNAS 2018). The density runs straight from rho0 to its mean,
    rho_t = (1 - t) rho0 + t mean for t in [0, 1], which the flow v = -grad(phi) / rho_t carries exactly when lap(phi) = mean - rho0: one
    Poisson solve per pass (by the cosine transform of the mirrored grid), then the points move through fixed fields, each step only a
    bilinear read. rho0 is smoothed by `blur` cells first so a step never meets a cliff."""
    ny, nx = rho.shape
    F, kx, ky = _flow_fields(rho)
    k2 = kx ** 2 + ky ** 2
    F = F * np.exp(-0.5 * k2 * blur ** 2)
    s = (2 * ny, 2 * nx)
    rho0 = np.fft.irfft2(F, s=s)[:ny, :nx]
    mean = float(rho0.mean())
    rho0 = np.maximum(rho0, 1e-3 * mean)                      # a near-empty area still has a floor, or its first steps never end
    k2s = np.where(k2 > 0, k2, 1.0)
    P = F / k2s                                                # phi with lap(phi) = mean - rho0 (the k = 0 term is the mean: dropped)
    P[0, 0] = 0.0
    gx = np.fft.irfft2(1j * kx * P, s=s)[:ny, :nx]
    gy = np.fft.irfft2(1j * ky * P, s=s)[:ny, :nx]
    p = points_xy.astype(float).copy()

    def vel(px, py, t):
        r = (1 - t) * _bilinear(rho0, px, py) + t * mean
        return -_bilinear(gx, px, py) / r, -_bilinear(gy, px, py) / r

    t, step = 0.0, 0
    while t < 1.0 - 1e-9 and step < max_steps:
        ux, uy = vel(p[:, 0], p[:, 1], t)
        vmax = float(np.max(np.hypot(ux, uy))) or 1e-12
        dt = min(STEP / vmax, 1.0 - t)                         # a vertex moves at most STEP of a cell a step
        mx, my = p[:, 0] + 0.5 * dt * ux, p[:, 1] + 0.5 * dt * uy
        ux, uy = vel(mx, my, t + 0.5 * dt)
        p[:, 0] += dt * ux
        p[:, 1] += dt * uy
        t += dt
        step += 1
    return p


def _transform_geoms(geoms, fn):
    """Every coordinate of the geometries through fn (an (n, 2) -> (n, 2) array function), all at once, so shared vertices move alike."""
    import shapely
    arr = np.asarray(list(geoms), dtype=object)
    return list(shapely.transform(arr, fn))


def area_error(areas, values) -> tuple[float, np.ndarray]:
    """The mean of |area / target - 1| weighted by the target (sum |area - target| / sum target: the share of the map drawn in the wrong
    area), the target being each area's share of the value times the total area; and each area's own |area / target - 1|. Weighted, so an
    area smaller than a grid cell, which no grid can size exactly, does not hold the whole map back; the worst areas are named apart."""
    a = np.asarray(areas, float)
    v = np.asarray(values, float)
    target = v / v.sum() * a.sum()
    rel = np.abs(a / np.where(target > 0, target, np.nan) - 1)
    rel = np.where(np.isfinite(rel), rel, 0.0)
    w = np.maximum(target, 0)
    return float((rel * w).sum() / (w.sum() or 1.0)), rel


def contiguous(geoms, values, *, max_error: float = 0.05, passes: int = MAX_PASSES, cells: int | None = None, densify: bool = True,
               trim: bool = True):
    """-> (new geometries, {passes, error, errors_by_pass}). geoms in an equal-area CRS (metres)."""
    import shapely
    gs = list(geoms)
    v = np.asarray(values, float)
    cells = int(cells or (GRID_CELLS if len(gs) <= MANY else GRID_CELLS_MANY))
    hist = []
    err0, _ = area_error([g.area for g in gs], v)
    hist.append(round(err0, 4))
    n = 0
    while n < passes and hist[-1] > max_error:
        areas = np.array([g.area for g in gs])
        dens = v / np.where(areas > 0, areas, np.nan)
        dens = np.where(np.isfinite(dens), dens, 0.0)
        sea = float(v.sum() / areas.sum())
        bounds = gk.box_of(gs)
        x0, y0, h, nx, ny = _grid(bounds, cells)
        rho = _density_grid(gs, dens, x0, y0, h, nx, ny, sea)
        rho = rho / rho.mean()

        def fn(xy, _x0=x0, _y0=y0, _h=h, _rho=rho):
            pc = np.column_stack([(xy[:, 0] - _x0) / _h - 0.5, (xy[:, 1] - _y0) / _h - 0.5])
            moved = _diffuse(pc, _rho, blur=BLUR)
            return np.column_stack([(moved[:, 0] + 0.5) * _h + _x0, (moved[:, 1] + 0.5) * _h + _y0])
        # an edge longer than a cell is cut at every cell first: only vertices move, so a long straight edge would sweep across its neighbour
        # (both sides of a shared border are cut at the same points, so it stays shared)
        if densify:                                            # (the morph densifies once beforehand, so its frames keep one vertex list)
            gs = list(shapely.segmentize(np.asarray(gs, dtype=object), h * DENSIFY))
        gs = _transform_geoms(gs, fn)
        gs = [g if g.is_valid else shapely.make_valid(g) for g in gs]
        # the diffusion keeps the total area of the window; scale the result back to the input's total so the map's frame is unchanged
        n += 1
        e, _ = area_error([g.area for g in gs], v)
        hist.append(round(e, 4))
        if len(hist) > 2 and hist[-2] - hist[-1] < 0.002:     # no longer improving
            break
    gs, trimmed = _trim_overlaps(gs, v) if trim else (gs, 0)
    if trimmed:
        e, _ = area_error([g.area for g in gs], v)
        hist[-1] = round(e, 4)
    return gs, {"passes": n, "error": hist[-1], "errors_by_pass": hist, "trimmed": trimmed}


def _trim_overlaps(gs, v) -> tuple[list, int]:
    """Where two areas still overlap (a tiny area squeezed below the grid can fold), the overlap goes to the area less over its target.
    -> (geoms, pairs trimmed)."""
    import shapely
    from shapely.strtree import STRtree
    a = np.array([g.area for g in gs])
    target = np.asarray(v, float) / max(float(np.sum(v)), 1e-12) * a.sum()
    tree = STRtree(gs)
    pairs = tree.query(gs, predicate="overlaps")
    out = list(gs)
    n = 0
    for i, j in zip(*pairs):
        if j <= i:
            continue
        x = out[i].intersection(out[j])
        if x.is_empty or x.area <= 1e-6 * min(out[i].area, out[j].area):
            continue
        over_i = out[i].area / (target[i] or 1e-12)
        over_j = out[j].area / (target[j] or 1e-12)
        k = i if over_i >= over_j else j
        cut = shapely.make_valid(out[k].difference(out[j if k == i else i]))
        if not cut.is_empty:
            out[k] = cut
            n += 1
    return out, n


# ---------------------------------------------------------------------------------------------------------------- non-contiguous
def noncontiguous(geoms, values):
    """Each area scaled about its centroid by sqrt(density / max density). -> (geoms, {scale_min, scale_max})."""
    import shapely
    gs = list(geoms)
    a = np.array([g.area for g in gs])
    v = np.asarray(values, float)
    d = v / np.where(a > 0, a, np.nan)
    d = np.where(np.isfinite(d), d, 0.0)
    dmax = float(d.max()) or 1.0
    s = np.sqrt(d / dmax)
    out = []
    for g, k in zip(gs, s):
        c = g.centroid
        out.append(shapely.affinity.scale(g, xfact=k, yfact=k, origin=c) if k > 0 else g.centroid.buffer(0))
    import shapely.affinity  # noqa: F401
    return out, {"scale_min": round(float(s.min()), 3), "scale_max": round(float(s.max()), 3)}


# ---------------------------------------------------------------------------------------------------------------- Dorling
def dorling(geoms, values, *, shape: str = "circle", fill: float = DORLING_FILL, steps: int = DORLING_STEPS):
    """Circles (or squares) with area proportional to the value, pushed apart. -> (geoms, {mean_move_m, moved_far, radius})."""
    import shapely
    gs = list(geoms)
    v = np.asarray(values, float)
    total = sum(g.area for g in gs)
    cen = np.array([[g.centroid.x, g.centroid.y] for g in gs])
    r = np.sqrt(np.maximum(v, 0) / max(v.sum(), 1e-12) * fill * total / math.pi)
    if shape == "square":
        r = r * math.sqrt(math.pi) / 2                          # a square of side 2r has the circle's area
    p = cen.copy()
    n = len(p)
    if n > 1:
        from scipy.spatial import cKDTree
        rmax = float(r.max())

        def push(p):
            tree = cKDTree(p)
            pairs = tree.query_pairs(2 * rmax, output_type="ndarray")
            if not len(pairs):
                return 0.0
            a, b = pairs[:, 0], pairs[:, 1]
            d = p[b] - p[a]
            dist = np.hypot(d[:, 0], d[:, 1])
            over = r[a] + r[b] - dist
            hit = over > 0
            if not hit.any():
                return 0.0
            a, b, d, dist, over = a[hit], b[hit], d[hit], dist[hit], over[hit]
            dist = np.where(dist > 1e-9, dist, 1e-9)
            u = d / dist[:, None]
            wa = r[b] / (r[a] + r[b])                        # the smaller circle moves more
            half = 0.5 * over[:, None] * u
            delta = np.zeros_like(p)
            np.add.at(delta, a, -half * (wa[:, None] * 2))
            np.add.at(delta, b, half * ((1 - wa)[:, None] * 2))
            p += 0.5 * delta
            return float(over.max())

        for it in range(steps):
            worst = push(p)
            p += 0.05 * (1 - it / steps) * (cen - p)                # held toward its own place, less as it settles
            if worst < 1e-3 * (rmax or 1.0) and it > 20:
                break
        for _ in range(200):                                       # then only pushed, so no two shapes are left overlapping
            if push(p) < 1e-4 * (rmax or 1.0):
                break
    out = []
    for (x, y), rr in zip(p, r):
        if shape == "square":
            out.append(shapely.box(x - rr, y - rr, x + rr, y + rr))
        else:
            out.append(shapely.Point(x, y).buffer(max(rr, 1e-6), quad_segs=16))
    mv = np.hypot(*(p - cen).T)
    far = int(np.sum(mv > 2 * r))
    return out, {"mean_move_m": round(float(mv.mean()), 1), "moved_far": far, "moved_far_ids": [int(i) for i in np.where(mv > 2 * r)[0]],
                 "radius_max_m": round(float(r.max()), 1)}


# ---------------------------------------------------------------------------------------------------------------- the morph video
def morph_frames(true_geoms, carto_geoms, k: int):
    """k + 1 frames from the true shapes to the cartogram (vertex by vertex; both sides must have the same vertex counts)."""
    import shapely
    t = np.asarray(list(true_geoms), dtype=object)
    c = np.asarray(list(carto_geoms), dtype=object)
    ct = shapely.get_coordinates(t)
    cc = shapely.get_coordinates(c)
    if ct.shape != cc.shape:
        raise CartogramError("a morph needs the same vertices on both sides: contiguous and noncontiguous keep them; a Dorling map does not")
    frames = []
    for i in range(k + 1):
        f = 0.5 - 0.5 * math.cos(math.pi * i / k)                # ease in and out
        xy = ct * (1 - f) + cc * f
        frames.append(list(shapely.set_coordinates(shapely.from_wkb(shapely.to_wkb(t)), xy)))
    return frames


def of_layer(layer: dict | None) -> bool:
    """Whether a layer's areas are drawn by a value and lie on no ground: by its own step, or already moved (a picture of a morph)."""
    made = (layer or {}).get("provenance")
    return bool(isinstance(made, dict) and made.get("cartogram")) or any(isinstance(o, dict) and str(o.get("op")).lower() == "cartogram" for o in (layer or {}).get("ops") or [])


def page_circles(gdf, layer: dict | None):
    """The circles of a Dorling layer round in a page's own projection. They are laid out round on an equal-area plane, which a page draws taller
    the farther they lie from the equator. One factor for all of them keeps their areas in proportion, as large as leaves them side by side."""
    ops = [o for o in (layer or {}).get("ops") or [] if isinstance(o, dict) and str(o.get("op")).lower() == "cartogram"]
    if gdf is None or not len(gdf) or gdf.crs is None or not any(str(o.get("method")).lower() == "dorling" and str(o.get("shape", "circle")).lower() == "circle" for o in ops):
        return gdf
    import geom as gk
    import shapely
    out = gk.measure(gdf, "EPSG:3857")
    r = np.sqrt(np.asarray(gk.areas_km2(gdf), dtype=float) * 1e6 / math.pi)
    b = shapely.bounds(out.geometry.values)
    x, y = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
    a, c = np.triu_indices(len(r), 1)
    room = np.hypot(x[a] - x[c], y[a] - y[c]) / np.maximum(r[a] + r[c], 1e-9)
    k = float(room.min()) if len(room) else 1.0
    k = min(k, float(np.median((b[:, 2] - b[:, 0]) / np.maximum(2 * r, 1e-9))))       # a few circles far apart keep the size they had
    return gk.measure(out.set_geometry([shapely.Point(p, q).buffer(k * s, quad_segs=24) for p, q, s in zip(x, y, r)], crs=out.crs), gdf.crs)


def cartogram_layer(spec: dict, layer_id: str | None = None) -> str | None:
    """The layer a morph moves: the one named, else the only one whose cartogram keeps its vertices."""
    ids = [str(x.get("id")) for x in spec.get("layers") or [] if any(isinstance(o, dict) and str(o.get("op")).lower() == "cartogram"
                                                                    and str(o.get("method", "contiguous")).lower() != "dorling" for o in x.get("ops") or [])]
    return layer_id if layer_id in ids else ids[0] if layer_id is None and len(ids) == 1 else None


def less_far_specks(geoms) -> tuple[list, int]:
    """The areas without the far specks of a larger one: an island group of South Africa 1,900 km south was a smudge of shadow on the empty foot of
    the sheet, and the map was drawn a third smaller to hold it. An area that is nothing but a speck stays. -> (areas, parts left out)."""
    import shapely
    geoms = np.asarray(geoms, dtype=object)
    parts, of = shapely.get_parts(geoms, return_index=True)
    area = shapely.area(parts)
    speck = area < limits.get("morph_speck_share_max") * area.sum()
    whole = np.array([area[of == i].max(initial=0.0) for i in range(len(geoms))])[of] <= area      # its area's largest part
    b = shapely.bounds(parts)
    main = b[~speck | whole]
    (x0, y0), (x1, y1) = main[:, :2].min(axis=0), main[:, 2:].max(axis=0)
    drop = speck & ~whole & ((b[:, 2] < x0) | (b[:, 0] > x1) | (b[:, 3] < y0) | (b[:, 1] > y1))
    if not drop.any():
        return list(geoms), 0
    return [g if not drop[of == i].any() else shapely.union_all(parts[(of == i) & ~drop]) for i, g in enumerate(geoms)], int(drop.sum())


def _window(sets, crs) -> list:
    """One window for every frame, in degrees: the ground all of them reach. Each frame fitted to its own shapes made the continent shrink and
    slide while it changed. A speck far out at sea (the Prince Edward Islands, of South Africa) does not widen it."""
    import geom as gk
    import shapely
    parts = np.concatenate([shapely.get_parts(np.asarray(g, dtype=object)) for g in sets])
    area = shapely.area(parts)
    b = shapely.bounds(parts[area >= limits.get("morph_speck_share_max") * area.sum() / len(sets)])
    (x0, y0), (x1, y1) = b[:, :2].min(axis=0), b[:, 2:].max(axis=0)
    ring = shapely.segmentize(shapely.box(x0, y0, x1, y1), max(x1 - x0, y1 - y0) / 40)
    return [round(float(v), 4) for v in gk.on_sheet(ring, "EPSG:4326", src=crs).bounds]


def _steady_names(spec: dict, lid: str, carto, true_geoms, carto_geoms) -> None:
    """While the shapes move, only the areas with room for a name at both ends are named: names came and went from frame to frame."""
    import shapely
    small = np.minimum(shapely.area(np.asarray(true_geoms, dtype=object)), shapely.area(np.asarray(carto_geoms, dtype=object)))
    roomy = small >= limits.get("morph_name_share_min") * small.sum()
    for lb in spec.get("labels") or []:
        f = lb.get("field") if isinstance(lb, dict) else None
        if lb.get("layer") == lid and f in carto.columns and not lb.get("where"):
            lb["where"] = {f: sorted(str(v) for v in carto[f][roomy])}


def no_locator(spec: dict) -> None:
    """A change of shape opens on the true shapes, so it needs no locator; the box of its wide window ran from Brazil to China."""
    els = spec.setdefault("elements", {})
    els["inset_map"] = {**(els.get("inset_map") or {}), "on": False}
    spec["repairs"] = [r for r in spec.get("repairs") or [] if isinstance(r, dict) and r.get("set") != "elements.inset_map.on"] + [
        {"set": "elements.inset_map.on", "criterion": "ORIENT-2"}]            # said, so the standing rules of a build on the road do not put it back


def morph_timing(seconds, first_hold: float, last_hold: float, hold=None, frames=None) -> tuple[float, int]:
    """(seconds a picture, pictures) of a morph: as long as asked for or a picture more, never less."""
    if seconds is not None:
        hold = hold or MORPH_HOLD_S
        frames = frames or max(2, int(np.ceil((float(seconds) - first_hold - last_hold) / hold)) + 2)
    return hold or 0.2, frames or 24


def morph(spec_path, layer_id: str | None, out_dir, *, frames: int | None = None, sizes: str = "slide", hold: float | None = None, last_hold: float = 3.0,
          seconds: float | None = None) -> dict:
    """Write an atlas-by-time folder (one MapSpec per frame: the layer's true shapes moved part way to the cartogram) and animate it. `seconds` is
    the length of the whole run; without it, `frames` pictures of `hold` seconds each."""
    first_hold = 1.5
    hold, frames = morph_timing(seconds, first_hold, last_hold, hold, frames)
    if not MORPH_HOLD_MIN_S <= hold <= 10 or not hold <= last_hold <= 20:                # said before the frames are written, not after
        raise CartogramError(f"--hold is {MORPH_HOLD_MIN_S:g} to 10 seconds a frame, and --last-hold at least that and at most 20")
    import copy
    import geopandas as gpd
    import gmap_common as gc
    import map_plan as mp
    spec_path = Path(spec_path).resolve()
    spec = gc.load_mapspec(spec_path)
    layer_id = layer_id or cartogram_layer(spec)
    ly = next((x for x in spec.get("layers") or [] if x.get("id") == layer_id), None)
    if ly is None:
        raise CartogramError(f"no layer '{layer_id}' in the MapSpec" if layer_id else "name the layer to move (--layer ID): the MapSpec has no single contiguous or noncontiguous cartogram")
    ops = [o for o in ly.get("ops") or [] if str(o.get("op")).lower() == "cartogram"]
    if not ops:
        raise CartogramError(f"layer '{layer_id}' has no cartogram op")
    if str(ops[0].get("method", "contiguous")).lower() == "dorling":
        raise CartogramError("a Dorling map has no vertex-by-vertex morph; animate its circles growing with an atlas by value instead")
    before_ops = [o for o in ly.get("ops") or [] if str(o.get("op")).lower() != "cartogram"]
    true_spec = copy.deepcopy(spec)
    for x in true_spec["layers"]:
        if x.get("id") == layer_id:
            x["ops"] = before_ops
    tmp = spec_path.parent / f".{spec_path.stem}.truth.yaml"
    tmp.write_text(json.dumps(true_spec), encoding="utf-8")
    try:
        plan_t = mp.prepare(str(tmp), mode=None)
        truth0 = next(x for x in plan_t.layers if x.id == layer_id).gdf
    finally:
        tmp.unlink(missing_ok=True)
    import geo_ops as go
    import shapely
    crs, _ = go.measure_crs(truth0, "area", ctx=go.Ctx())
    truth = gk.measure(truth0, crs).reset_index(drop=True)
    truth = truth[~truth.geometry.isna() & ~truth.geometry.is_empty].reset_index(drop=True)
    val = str(ops[0].get("value"))
    v = np.asarray(go.pd_numeric(truth[val]), dtype=float)
    a = truth.geometry.area.to_numpy()
    miss = ~np.isfinite(v) | (v <= 0)
    if miss.any():
        v = np.where(miss, go.CARTOGRAM_FLOOR * float(np.nansum(np.where(miss, 0, v)) / a[~miss].sum()) * a, v)
    # one vertex list for every frame: the true shapes cut at a fine step once, the cartogram moved without cutting again
    b = gk.box_of(truth)
    step = max(b[2] - b[0], b[3] - b[1]) / GRID_CELLS_MANY
    dense = list(shapely.segmentize(np.asarray(truth.geometry.values, dtype=object), step))
    if str(ops[0].get("method", "contiguous")).lower() == "noncontiguous":
        carto_g, _ = noncontiguous(dense, v)
    else:
        carto_g, _ = contiguous(dense, v, max_error=float(ops[0].get("max_error", 0.05)), densify=False, trim=False)
    truth = truth.set_geometry(dense)
    carto = truth.set_geometry(list(carto_g))
    fr = morph_frames(truth.geometry.values, carto.geometry.values, frames)
    first = max(1, round(first_hold / hold))                     # the true shapes stand a moment before they move
    window = _window((fr[0], fr[len(fr) // 2], fr[-1]), truth.crs)
    top = limits.get("morph_title_room_share") if ((spec.get("elements") or {}).get("title") or {}).get("on", True) is not False else 0
    window[3] = round(float(gk.clamp_lat(window[3] + top * (window[3] - window[1]), 85.0)), 4)      # the title's room: each frame moved or shrank its map to clear it
    fr = [fr[0]] * (first - 1) + fr
    what = size_words(ly, ops[0])
    end_label = f"Area shows {what}"
    out = Path(out_dir)
    (out / "atlas" / "specs").mkdir(parents=True, exist_ok=True)
    periods = []
    for i, geoms in enumerate(fr):
        g = gk.measure(gpd.GeoDataFrame(carto.drop(columns=carto.geometry.name), geometry=geoms, crs=carto.crs), 4326)
        f = out / "atlas" / f"frame_{i:03d}.geojson"
        g.to_file(f, driver="GeoJSON")
        s = copy.deepcopy(spec)
        s["id"] = f"{spec.get('id', 'map')}-morph-{i:03d}"
        for x in s["layers"]:
            if x.get("id") == layer_id:
                src = x.get("source") or {}
                prov = dict(x.get("provenance") or {}) if isinstance(x.get("provenance"), dict) else {}
                if src.get("type") == "ref" and src.get("id"):
                    prov.setdefault("library_entry", src["id"])       # the frame keeps the source's credit, licence and logo
                prov["cartogram"] = str(ops[0].get("value"))         # the frame's areas are sized by this value (CART-001 reads it)
                x["source"] = {"type": "file", "path": str(f.resolve())}
                x["provenance"] = prov
                x["ops"] = []
        label = "True shape" if i < first else end_label if i == len(fr) - 1 else f"Resizing by {what}"
        s["extent"] = {"mode": "bbox", "bbox": window, "padding_pct": (spec.get("extent") or {}).get("padding_pct", 4), "fit": "fixed"}
        if first <= i < len(fr) - 1:
            _steady_names(s, layer_id, carto, truth.geometry.values, carto.geometry.values)
        s.setdefault("elements", {}).setdefault("title", {})["frame_label"] = label
        no_locator(s)
        s["elements"]["title"]["frame_label_reserve"] = max(end_label, f"Resizing by {what}", key=len)
        (out / "atlas" / "specs" / f"{i:03d}.yaml").write_text(json.dumps(s), encoding="utf-8")
        periods.append({"label": label or f"{i}"})
    (out / "atlas" / "atlas.json").write_text(json.dumps({"by": "time", "base_id": f"{spec.get('id', 'map')}-morph", "title":
                                                          ((spec.get("elements") or {}).get("title") or {}).get("text"), "periods": periods,
                                                          "kind": "cartogram-morph"}, indent=1), encoding="utf-8")
    import animate as an
    rep = an.animate(out / "atlas", out, sizes=sizes.split(","), formats=["mp4"], hold=hold, last_hold=last_hold, jobs=2)
    return {"ok": True, "frames": len(fr), "atlas": str(out / "atlas"), "video": rep}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("morph")
    m.add_argument("--spec", required=True)
    m.add_argument("--layer", help="the cartogram layer (default: the map's only one)")
    m.add_argument("--out", required=True)
    m.add_argument("--seconds", type=float, help="the length of the video, moved smoothly (ten pictures a second)")
    m.add_argument("--frames", type=int, help="how many steps (default 24, or what --seconds needs)")
    m.add_argument("--sizes", default="slide")
    m.add_argument("--hold", type=float, help="seconds a step is held (default 0.2)")
    m.add_argument("--last-hold", type=float, default=3.0, help="seconds the finished cartogram stands")
    a = ap.parse_args(argv)
    try:
        print(json.dumps(morph(a.spec, a.layer, a.out, frames=a.frames, sizes=a.sizes, hold=a.hold, last_hold=a.last_hold, seconds=a.seconds), indent=1, default=str))
    except CartogramError as ex:
        print(f"cartogram: {ex}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
