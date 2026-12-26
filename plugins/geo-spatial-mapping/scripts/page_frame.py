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
        if aspect is None:                       # 5.25.15 (run 22, item 64): the phone's upright view too, never taller than the picture is wide
            p = view(ground, PHONE_ASPECT)       # (so the picture keeps its detail): a phone saw the terrain end in straight edges
            mid = (v.south + v.north) / 2
            sq = view(gk.Bounds(v.west, mid - 1e-6, v.west + v.span, mid + 1e-6), 1.0)
            v = gk.Bounds(v.west, min(v.south, max(p.south, sq.south)), v.west + v.span, max(v.north, min(p.north, sq.north)))
        x0, y0, x1, y1 = gk.sheet_box(v, crs)
        return (min(float(win[0]), x0), min(float(win[1]), y0), max(float(win[2]), x1), max(float(win[3]), y1))
    except Exception:  # noqa: BLE001 - the print window is a safe fallback
        return tuple(win)
