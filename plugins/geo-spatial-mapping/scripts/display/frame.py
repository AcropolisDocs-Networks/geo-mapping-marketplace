"""display.frame: the window every surface of a map opens on (5.29.0; docs/spec-fix-the-class-2026-12-24.md 5.2, Frame).

One table of precedence, read by the sheet, the page, an atlas page, a sheet's panel, a tour's stop and a detail inset:

    1  a box that was asked for (extent.bbox, or extent.bbox with the person's words): drawn whole, and nothing is added but the sheet's shape
    2  a place, a preset or a region: its own outline, taken wider where the map's data lies outside a place that is only a town
    3  what the message names
    4  every layer that is not background

    given(spec)                the words, or who set it, when the extent is somebody's choice; None when a tool worked it out
    exact(spec)                the box is the frame: no room is added round it, and the data does not replace it
    padding(spec)              the room round the subject, in percent of the frame: the one place that decides it
    least_size(spec, floor)    how small the map may be made for its elements: a box that was asked for grows by GROWTH_MAX at most
    hold(fr, moved, keep)      a frame that was moved or zoomed, brought back so that `keep` is still whole in it
    growth(keep, visible)      how much more ground than asked is drawn, by side, as shares of what was asked
    reach_data(...)            a town's outline taken wider when the map's data mostly lies outside it
    of_print(...), of_page(...)   the frame of one surface in the display record, which invariants_frame.py holds to the ask
"""
from __future__ import annotations

import limits

PLACE_HOLDS = limits.get("frame_place_holds_min")       # a town's frame holds at least this share of the data, else it follows the data
POINT_PLACES = ("city", "district", "peak", "undersea")    # kinds of place that are a point with a little ground round it
GROWTH_MAX = limits.get("frame_asked_growth_max")        # an asked box's map is made smaller for its elements by this share of its size at most
SPARE = limits.get("frame_edge_spare_max")   # a hair over the frame's edge is no cut


def _ext(spec: dict | None) -> dict:
    e = (spec or {}).get("extent")
    return e if isinstance(e, dict) else {}


def box_of(spec: dict) -> list | None:
    """The box in degrees the extent gives, when a box is what frames the map."""
    e = _ext(spec)
    b = e.get("bbox")
    return [float(v) for v in b] if isinstance(b, (list, tuple)) and len(b) == 4 and e.get("mode", "bbox") == "bbox" else None


def given(spec: dict) -> str | None:
    """The person's words for the extent, or "set" when it was written with `gmap.py set`."""
    import policy
    asks = policy.asks_of(spec or {})
    for k in ("extent.bbox", "extent", "extent.mode", "extent.crop"):
        if str(asks.get(k) or "").strip():
            return asks[k]
    return next((str(v) for k, v in ((spec or {}).get("set_by") or {}).items() if k in ("extent", "extent.bbox")), None)


def classic(spec: dict) -> bool:
    return str(((spec or {}).get("style") or {}).get("look") or "") == "classic"


def follows_data(spec: dict) -> bool:
    """A box that is only where to look: one beside a named place, or of a map that is read where its data is (isolines, names as the map)."""
    import map_types
    e = _ext(spec)
    if e.get("fit_data") is not None or e.get("crop") is True:
        return e.get("fit_data") is True
    reg = (spec or {}).get("region")
    return not given(spec) and (bool(isinstance(reg, dict) and reg.get("place")) or map_types.fits_its_data(spec))


def on_highlight(spec: dict) -> bool:
    """The frame is about what a layer's highlight names; the faded rest is its surroundings (a page of an atlas by place)."""
    return _ext(spec).get("subject") == "highlight"


def exact(spec: dict) -> bool:
    if on_highlight(spec) and not given(spec):
        return False                                        # the atlas chose the box, so its map may make room for the key
    return box_of(spec) is not None and not follows_data(spec) and not classic(spec)


def padding(spec: dict, default: float | None = None) -> float:
    e = _ext(spec)
    if isinstance(e.get("padding_pct"), (int, float)):
        return float(e["padding_pct"])
    if exact(spec) or e.get("crop") is True:
        return 0.0
    import policy
    return float(default if default is not None else policy.default_of("extent.padding_pct") or 5)


def least_size(spec: dict, floor: float) -> float:
    """The smallest share of its full size the map may be drawn at to make room for its elements."""
    if _ext(spec).get("crop") is True:
        return 1.0
    return max(floor, 1.0 - GROWTH_MAX) if exact(spec) else floor


def _inside(keep, seen, spare: float = 0.0) -> bool:
    return keep[0] >= seen[0] - spare and keep[1] >= seen[1] - spare and keep[2] <= seen[2] + spare and keep[3] <= seen[3] + spare


def hold(first, moved, keep):
    """`moved` (a frame zoomed or slid, to stay on a picture's data or off the title) with `keep` whole in it again, when `first` held it whole:
    the zoom is given back as far as it must be, then the slide. A frame that never held it is left alone."""
    x0, y0, x1, y1 = (float(v) for v in keep)
    spare = SPARE * max(x1 - x0, y1 - y0)
    if not _inside(keep, first.visible, spare) or _inside(keep, moved.visible, spare):
        return moved
    a0, b0, a1, b1 = moved.visible
    k = min(1.0, (a1 - a0) / max(x1 - x0, 1e-12), (b1 - b0) / max(y1 - y0, 1e-12))
    out = type(moved)(moved.rect, max(moved.scale * k, first.scale) if k < 1.0 else moved.scale, moved.cx, moved.cy, moved.inner)
    a0, b0, a1, b1 = out.visible
    dx = x0 - a0 if x0 < a0 else x1 - a1 if x1 > a1 else 0.0
    dy = y0 - b0 if y0 < b0 else y1 - b1 if y1 > b1 else 0.0
    return type(moved)(out.rect, out.scale, out.cx + dx, out.cy + dy, out.inner) if dx or dy else out


def growth(keep, seen) -> dict:
    """{side: share of the asked width or height drawn past it}, with the sides that cut it below zero."""
    w, h = max(keep[2] - keep[0], 1e-12), max(keep[3] - keep[1], 1e-12)
    return {"left": round((keep[0] - seen[0]) / w, 3), "bottom": round((keep[1] - seen[1]) / h, 3),
            "right": round((seen[2] - keep[2]) / w, 3), "top": round((seen[3] - keep[3]) / h, 3)}


def _why(spec: dict, plan) -> str:
    """Who decided the frame: asked | set | region | data."""
    if box_of(spec) is not None:
        words = given(spec)
        return "data" if follows_data(spec) else "set" if words in ("set", "atlas") or not words else "asked"
    mode = str(_ext(spec).get("mode") or "")
    return "region" if getattr(plan, "region", None) is not None and mode in ("", "region") else "data"


def _subjects(layers: list) -> list:
    return [l for l in layers if l.kind in ("polygon", "line", "point") and l.role not in ("context", "hillshade", "contour", "labels") and l.gdf is not None and len(l.gdf)
            and str((l.spec or {}).get("emphasis") or "") != "background" and (l.spec or {}).get("visible", True) is not False]


def of_print(plan, rep: dict) -> dict:
    """{by, box, keep, drawn, growth, scale, crop, shared, holds} of a sheet: what was to be shown, the window that is shown and what it grew by."""
    seen = (rep.get("map_window") or {}).get("extent")
    if not seen or getattr(plan, "extent", None) is None:
        return {}
    fore, ext, why = _subjects(plan.layers), _ext(plan.spec), _why(plan.spec, plan)
    out = {"by": why, "box": box_of(plan.spec) if why in ("asked", "set") else None, "keep": [round(float(v), 6) for v in plan.extent],
           "drawn": [round(float(v), 6) for v in seen], "degrees": (rep.get("map_window") or {}).get("lonlat"), "growth": growth(plan.extent, seen),
           "scale": round(float((rep.get("fit") or {}).get("scale_pct") or 100.0) / 100.0, 3), "exact": exact(plan.spec),
           "crop": ext.get("crop") is True, "shared": str(((plan.spec or {}).get("set_by") or {}).get("extent.fit") or "") == "atlas",
           "holds": round(share_inside(fore, seen), 3) if fore and (why == "data" and box_of(plan.spec) is None or str((getattr(getattr(plan, "region", None), "place", None) or {}).get("kind")) in POINT_PLACES) else None}
    if (loc := rep.get("inset") or {}).get("holds") is not None:
        n = loc.get("north") or {}
        out["locator"] = {"holds": loc["holds"]}
        if n.get("matched") and None not in (n.get("main_convergence"), n.get("inset_convergence")):
            out["locator"]["turned"] = round(abs((float(n["main_convergence"]) - float(n["inset_convergence"]) + 180.0) % 360.0 - 180.0), 1)
    return {k: v for k, v in out.items() if v not in (None, False)}


def of_page(plan, box) -> dict:
    """{by, box} of a page: the box its opening view holds; what is in view is read from the page as opened."""
    why = _why(plan.spec, plan)
    return {"by": why, "box": [round(float(v), 5) for v in box]}


def share_inside(layers: list, box) -> float:
    """The share of the features of the map's own layers whose middle lies in a box, each layer counting the same."""
    import numpy as np
    import shapely
    got = []
    for l in layers:
        g = np.asarray(l.gdf.geometry.values, dtype=object)
        g = g[~shapely.is_missing(g) & ~shapely.is_empty(g)]
        if len(g):
            b = shapely.bounds(g)
            x, y = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
            area = shapely.area(g)
            w = area if area.sum() > 0 else np.ones(len(g))
            got.append(float((w * ((x >= box[0]) & (x <= box[2]) & (y >= box[1]) & (y <= box[3]))).sum() / w.sum()))
    return min(got) if got else 1.0


def reach_data(extent: tuple, layers: list, name: str) -> tuple[tuple, str | None]:
    """A town, a district or a peak is a point with a little ground round it: when less than PLACE_HOLDS of the map's data lies in its frame (the
    hour's drive round a town's hospitals, every stop of a city whose built-up area is a fragment), the frame takes in the data. -> (extent, note)."""
    import geom as gk
    fore = _subjects(layers)
    if not fore:
        return extent, None
    held = share_inside(fore, extent)
    b = gk.box_of([g for l in fore for g in l.gdf.geometry.values])
    if held >= PLACE_HOLDS or b is None:
        return extent, None
    out = (min(extent[0], b[0]), min(extent[1], b[1]), max(extent[2], b[2]), max(extent[3], b[3]))
    return out, (f"extent: {name} alone held {held:.0%} of what the map shows, so the frame takes in the data "
                 "(extent: {mode: bbox, bbox: [...]} frames a box instead)")
