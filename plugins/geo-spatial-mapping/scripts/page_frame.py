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

PAGE_ASPECT = 16.0 / 9.0         # the browser window a page is planned for (width / height)
PHONE_ASPECT = 0.52             # 5.25.15: a phone held upright, the map under its key and over its sheet
PAGE_RASTER_OPACITY = 0.8        # a data raster over a page's basemap: the streets and names under it still read
_STATE: dict = {"on": False, "aspect": PAGE_ASPECT}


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
    lat = max(min(lat, 85.0511), -85.0511)
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _lat(my: float) -> float:
    return math.degrees(2 * math.atan(math.exp(my)) - math.pi / 2)


def view_lonlat(bbox, aspect: float | None = None) -> list[float]:
    """The lon/lat box a page shows when it fits `bbox` [W, S, E, N] into a window of `aspect` (Web Mercator, as Leaflet and MapLibre fit it):
    the box grown on its short side about its centre."""
    a = float(aspect or _STATE.get("aspect") or PAGE_ASPECT)
    W, S, E, N = (float(v) for v in bbox)
    w = max(E - W, 1e-9) / 360.0 * 2 * math.pi
    y0, y1 = _my(S), _my(N)
    h = max(y1 - y0, 1e-12)
    if w / h < a:                                    # a tall box: the page shows more to either side
        grow = (a * h - w) / 2 / (2 * math.pi) * 360.0
        W, E = max(-180.0, W - grow), min(180.0, E + grow)
    else:                                            # a wide box: more above and below
        extra = (w / a - h) / 2
        S, N = max(-85.0, _lat(y0 - extra)), min(85.0, _lat(y1 + extra))
    return [W, S, E, N]


def widen_window(win, crs: str, aspect: float | None = None) -> tuple:
    """A display-CRS window grown to cover the page's view of it (its lon/lat envelope fitted to the page's aspect, taken back to the map's
    CRS and joined to the window). The window as it was when the CRS cannot be inverted."""
    import numpy as np
    from pyproj import Transformer
    try:
        to_ll = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
        to_xy = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        xs = np.linspace(win[0], win[2], 9)
        ys = np.linspace(win[1], win[3], 9)
        X, Y = np.meshgrid(xs, ys)
        lon, lat = to_ll.transform(X.ravel(), Y.ravel())
        ok = np.isfinite(lon) & np.isfinite(lat)
        if not ok.any():
            return tuple(win)
        ll = [float(np.min(lon[ok])), float(np.min(lat[ok])), float(np.max(lon[ok])), float(np.max(lat[ok]))]
        v = view_lonlat(ll, aspect)
        if aspect is None:                       # 5.25.15 (run 22, item 64): the phone's upright view too, never taller than the picture is wide
            p = view_lonlat(ll, PHONE_ASPECT)    # (so the picture keeps its detail): a phone saw the terrain end in straight edges
            sq = view_lonlat([v[0], (v[1] + v[3]) / 2 - 1e-6, v[2], (v[1] + v[3]) / 2 + 1e-6], 1.0)
            v = [v[0], min(v[1], max(p[1], sq[1])), v[2], max(v[3], min(p[3], sq[3]))]
        gx, gy = np.meshgrid(np.linspace(v[0], v[2], 9), np.linspace(v[1], v[3], 9))
        px, py = to_xy.transform(gx.ravel(), gy.ravel())
        ok2 = np.isfinite(px) & np.isfinite(py)
        if not ok2.any():
            return tuple(win)
        return (min(float(win[0]), float(np.min(px[ok2]))), min(float(win[1]), float(np.min(py[ok2]))),
                max(float(win[2]), float(np.max(px[ok2]))), max(float(win[3]), float(np.max(py[ok2]))))
    except Exception:  # noqa: BLE001 - the print window is a safe fallback
        return tuple(win)
