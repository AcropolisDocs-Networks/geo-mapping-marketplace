"""tour_window: the window of a tour's stop that is asked for by its centre and its height.

  of_heights(views, crs)    each such view gets its window as `disp`, in the map's own units, and the lon/lat box of it
  one_height(view, views)   whether another stop was given the same height
  exact(box, aspect)        that window in the frame's shape, at the height asked for

Stops given one height are compared with each other: the person set the scale. A window written in degrees is taller than asked on a skewed part of a
conic map, and one zoomed out to clear the key and the caption was 188 km high at one stop and 210 km at the next for the 140 km both asked for. A stop with a height of its own still zooms out to clear them.
"""
from __future__ import annotations

import geom as gk
import gmap_common as gc


def of_heights(views: list[dict], crs) -> None:
    """On a map round a pole a square written in degrees has sides past the pole and across every longitude, so the window is always measured on the
    map: half the height north and south of the centre, along its own meridian."""
    from views_anim import ViewsError, to_lonlat
    tr = gk.transformer("EPSG:4326", crs)
    for v in views:
        if not v.get("square"):
            continue
        lon, lat, km = v["square"]
        x, y = tr.transform(lon, lat)
        dlat = km / gk.KM_PER_DEG_LAT / 2
        half = 0.0
        for side in (1, -1):
            if abs(lat + side * dlat) < 90:
                xn, yn = tr.transform(lon, lat + side * dlat)
                half = max(half, ((xn - x) ** 2 + (yn - y) ** 2) ** 0.5)
        if not 0 < half < float("inf"):
            raise ViewsError(f"the view '{v.get('id')}' lies outside the map's projection; give a smaller view", gc.EXIT_USAGE)
        v["disp"] = (x - half, y - half, x + half, y + half)
        v["bbox"] = to_lonlat(v["disp"], crs)
        v["one_height"] = one_height(v, views)


def one_height(view: dict, views: list[dict]) -> bool:
    """Whether another stop was given this stop's height: the small park in an empty frame is what such a tour shows."""
    km = (view.get("square") or (0, 0, 0))[2]
    return bool(km) and sum(1 for v in views if (v.get("square") or (0, 0, 0))[2] == km) > 1


def exact(box, aspect: float) -> tuple:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    h = box[3] - box[1]
    return (cx - h * aspect / 2, cy - h / 2, cx + h * aspect / 2, cy + h / 2)
