#!/usr/bin/env python3
"""page_frame: the frame a web page shows, as against the print frame its pictures were made for (5.22.0, run day 7, item 19).

A page fits the map's box into the browser window, so on a wide screen it shows more to either side of a tall box than the print sheet does.
The rasters and the relief of a page were read for the print frame (the brief's box and a tenth round it), so the reader saw the picture end
inside the view (Lagos Island's HRSL stopped in a straight edge to the east and west). While a page is planned (`with page_frame.reading()`),
map_raster.window widens the window every raster and relief is read for to the page's view: the box grown to PAGE_ASPECT (16:9, a laptop or a
desktop browser) about its centre in Web Mercator, as the page itself fits it. The print fallback picture is cut from the same reads.
"""
from __future__ import annotations

import contextlib
import math
import geom as gk
import limits

PAGE_ASPECT = 16.0 / 9.0         # the browser window a page is planned for (width / height)
PHONE_ASPECT = 0.52             # 5.25.15: a phone held upright, the map under its key and over its sheet
PAGE_RASTER_OPACITY = 0.8        # a data raster over a page's basemap: the streets and names under it still read
_STATE: dict = {"on": False, "aspect": PAGE_ASPECT}


def move_within(box) -> list[float]:
    """The box a reader may pan in: the map's own once again on every side, and never narrower than a wide screen shows of a tall map, or lower than a phone
    shows of a wide one. An engine holds its view inside this box, so a state three times as high as it is wide opened cut at the top on a wide screen."""
    w, s, e, n = (float(v) for v in box)
    dx, dy = e - w, n - s
    k = 1.0 / max(0.05, math.cos(math.radians(gk.clamp_lat((s + n) / 2, 85.0))))
    more_x, more_y = max(dx, (SCREEN_WIDE * dy * k - dx) / 2), max(dy, (SCREEN_HIGH * dx / k - dy) / 2)
    return list(gk.held((w - more_x, s - more_y, e + more_x, n + more_y), 85.0))


SCREEN_WIDE, SCREEN_HIGH = limits.get("page_screen_wide"), limits.get("page_screen_high")


@contextlib.contextmanager
def reading(aspect: float = PAGE_ASPECT):
    """While a page is planned: rasters are read for the page's view (map_raster.window), drawn see-through on the basemap."""
    old = dict(_STATE)
    _STATE.update({"on": True, "aspect": float(aspect)})
    try:
        yield
    finally:
        _STATE.clear()
        _STATE.update(old)


def on() -> bool:
    return bool(_STATE.get("on"))


def _my(lat: float) -> float:
    lat = gk.clamp_lat(lat)
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _lat(my: float) -> float:
    return math.degrees(2 * math.atan(math.exp(my)) - math.pi / 2)


def view(ground, aspect: float | None = None) -> gk.Bounds:
    """The ground a page shows when it fits a window into a browser window of `aspect` (Web Mercator, as Leaflet and MapLibre fit it): grown on its short
    side about its centre, over 180 degrees when it reaches there."""
    a = float(aspect or _STATE.get("aspect") or PAGE_ASPECT)
    W, S, E, N = gk.Bounds.parse(ground).unrolled()
    w = max(E - W, 1e-9) / 360.0 * 2 * math.pi
    y0, y1 = _my(S), _my(N)
    h = max(y1 - y0, 1e-12)
    if w / h < a:                                    # a tall box: the page shows more to either side
        grow = (a * h - w) / 2 / (2 * math.pi) * 360.0
        W, E = W - grow, E + grow
    else:                                            # a wide box: more above and below
        extra = (w / a - h) / 2
        S, N = _lat(y0 - extra), _lat(y1 + extra)
    return (gk.Bounds(-180.0, S, 180.0, N) if E - W >= 360.0 else gk.Bounds(W, S, E, N)).clamp_lat(85.0)


def view_lonlat(bbox, aspect: float | None = None) -> list[float]:
    """view() as one plain box [W, S, E, N], west under east."""
    return list(view(bbox, aspect).plain())


def widen_window(win, crs: str, aspect: float | None = None) -> tuple:
    """A display-CRS window grown to cover the page's view of it (the ground it shows fitted to the page's aspect, taken back to the map's CRS and joined to
    the window). The window as it was when it shows no ground, or all the way round the Earth: a wider view of that holds nothing more."""
    try:
        ground = gk.Bounds.from_window(win, crs)
        if ground is None or ground.whole_turn:
            return tuple(win)
        v = view(ground, aspect)
        if aspect is None:                       # 5.25.15, 5.29.0 whole: the phone's upright view too; it saw the terrain end in straight edges
            p = view(ground, PHONE_ASPECT)
            v = gk.Bounds(v.west, min(v.south, p.south), v.west + v.span, max(v.north, p.north))
        x0, y0, x1, y1 = gk.sheet_box(v, crs)
        return (min(float(win[0]), x0), min(float(win[1]), y0), max(float(win[2]), x1), max(float(win[3]), y1))
    except Exception:  # noqa: BLE001 - the print window is a safe fallback
        return tuple(win)


PHONE_NEARER, PHONE_HOLDS, PHONE_CLASS = limits.get("phone_opens_nearer_max"), limits.get("phone_opens_holds_min"), limits.get("phone_opens_class_min")


def phone_box(plan, bbox) -> list | None:
    """Where a phone opens a wide map: the part of `bbox`, up to PHONE_NEARER times narrower, that holds nearly all of the data and all that the map
    lights, and most of every class. None when no narrower part does. A country far wider than high was a strip of a few pixels across an upright
    screen; the part that left out half of its slowest class left out what the map is about."""
    import geom as gk
    import numpy as np
    import shapely
    xs, ws, classes = [], [], []
    w, s, e, n = (float(v) for v in bbox)
    for l in plan.layers:
        if l.gdf is None or not len(l.gdf) or l.role in ("context", "labels", "contour") or getattr(l, "outline", False):
            continue
        g, of_ = shapely.get_parts(np.asarray(l.gdf.geometry.values, dtype=object), return_index=True)         # a class of areas may be one feature
        size = shapely.area(g) if l.kind == "polygon" else shapely.length(g) if l.kind == "line" else np.ones(len(g))
        at = shapely.centroid(g)
        x, y = gk.transformer(plan.crs, "EPSG:4326").transform(shapely.get_x(at), shapely.get_y(at))
        x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        ok = np.isfinite(x) & np.isfinite(y) & (x >= w) & (x <= e) & (y >= s) & (y <= n) & (size > 0)
        lit = getattr(l, "highlight", None)
        lit = None if lit is None else np.asarray(lit, dtype=bool)[of_]
        if ok.any():
            xs.append(x[ok])
            ws.append(size[ok] / size[ok].sum())
            ci = getattr(getattr(l, "cls", None), "assigned", None)
            if ci is not None and len(ci) == len(l.gdf) and not ((l.spec or {}).get("zoom_range") or {}).get("min"):
                for c in (c for c in np.unique(np.asarray(ci)) if c >= 0):
                    q = np.flatnonzero(ok & (np.asarray(ci)[of_] == c))
                    q = q[np.argsort(x[q])]
                    classes.append((x[q], np.concatenate([[0.0], np.cumsum(size[q])])))               # by ground covered: a class of areas has many specks
            if lit is not None and lit[ok].any():
                xs.append(x[ok & lit])
                ws.append(np.full(len(xs[-1]), 10.0))
    if not xs or e <= w:
        return None
    x, k = np.concatenate(xs), np.concatenate(ws)
    turn = np.argsort(x)
    x, held = x[turn], np.concatenate([[0.0], np.cumsum(k[turn])])
    for near in np.arange(PHONE_NEARER, 1.15, -0.1):
        wide = (e - w) / near
        a = np.linspace(w, e - wide, 60)
        share = (held[np.searchsorted(x, a + wide, side="right")] - held[np.searchsorted(x, a, side="left")]) / held[-1]
        for c, sizes in (c for c in classes if len(c[0])):
            part = (sizes[np.searchsorted(c, a + wide, side="right")] - sizes[np.searchsorted(c, a, side="left")]) / sizes[-1]
            share = np.where(part >= PHONE_CLASS, share, 0.0)
        if share.max() >= PHONE_HOLDS:
            best = a[share >= share.max() - 1e-9]
            a0 = float(best[len(best) // 2])
            return [round(a0, 4), round(s, 4), round(a0 + wide, 4), round(n, 4)]
    return None
