"""display.casing: the edge that keeps a data point or line apart from what it lies on.

    settle(plan)              every point layer of a finished plan: a point on a picture of its own colour, or on a data line about as wide as
                              itself, takes a casing; the casing of a line on a picture takes a colour that shows there. Set on the layer, so the
                              sheet, the page, the videos and the key all draw it.
    over_picture(plan, l)     (casing colour, width mm, what the points lie on) where a raster's colour under them is too close to their fill
    over_fills(plan, l)       the same where some of the classed areas under them are as dark as they are: 1 dot = 100 homes could not be seen on the
                              darkest counties, the ones the map is about (first pass 5-44)
    over_ground(plan, l)      the same where the palest of its classes is about the colour of the land or the sea it lies on
    over_line(plan, l)        the same where a data line under them would hide them

A casing the MapSpec sets (symbol.stroke, `none` too) is kept.
"""
from __future__ import annotations

import numpy as np

import colorlib as cl
import limits
from display import symbols


def settle(plan) -> None:
    from display import key
    _lines(plan)
    for l in plan.layers:
        if l.role not in ("points", "proportional") or l.gdf is None or not len(l.gdf) or _asked(l) or str((l.symbol or {}).get("shape") or "circle").lower() == "none":
            continue
        got = over_picture(plan, l) or over_fills(plan, l) or (None if l.role != "points" or l.symbol.get("_station") else over_line(plan, l) or over_ground(plan, l))      # a station keeps its own ring
        if got is None:
            _left_off(plan, l)
            continue
        l.stroke, l.symbol["_stroke_mm"], on = got
        l.symbol["_cased"] = True
        l.notes.append(f"layer '{l.id}': its points sit on {on}, so each has a {l.symbol['_stroke_mm']:g} mm casing in {l.stroke}")
        if getattr(l, "legend_block", None) is not None:
            l.legend_block = key.settle(plan, l, grounded=False)


def _asked(l) -> bool:
    """The MapSpec names this layer's casing, none of it included."""
    asked = (l.spec or {}).get("symbol") or {}
    return "stroke" in asked or "stroke_width" in asked or bool((l.symbol or {}).get("stroke"))


def _left_off(plan, l) -> None:
    d_mm = max(symbols.point_sizes(plan, l).values()) if l.role == "points" else 0.0
    if d_mm and l.stroke not in (None, "", "none") and float(l.symbol.get("_stroke_mm", 0.12)) > 0 and not symbols.cased(plan, l, d_mm)[0]:
        l.notes.append(f"layer '{l.id}': its {d_mm:.2g} mm points are drawn without the light casing (it would cover them)")


def _lines(plan) -> None:
    """Over a picture a casing in the land's colour vanishes: there it is the page colour over a light picture, or a dark neutral over a
    dark one, by the picture's median brightness."""
    med = next((x.raster["median_rgb"] for x in plan.layers if x.role == "raster" and (getattr(x, "raster", None) or {}).get("median_rgb")), None)
    if med is None:
        return
    t, under = plan.tokens, cl.rgb_to_hex([c / 255 for c in med])
    light, dark = t["background"], (t.get("neutral_ramp") or [t["label"]])[-1]
    on_light = cl.contrast(under, dark) >= cl.contrast(under, light)
    for l in plan.layers:
        if getattr(l, "casing", None):
            l.casing = {**l.casing, "color": light if on_light else dark, "opacity": limits.get("line_casing_on_picture_share")}


def _at(plan, l) -> tuple[np.ndarray, np.ndarray]:
    """The middles of the layer's points that lie in the plan's extent, in display coordinates."""
    b = np.asarray(l.gdf.geometry.bounds)
    x, y = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
    ok = np.isfinite(x) & np.isfinite(y)
    if getattr(plan, "extent", None) is not None:
        x0, y0, x1, y1 = plan.extent
        ok &= (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    return x[ok], y[ok]


def over_picture(plan, l) -> tuple[str, float, str] | None:
    """The raster's colour is read from its drawn picture at each point, over the page, at the picture's strength."""
    from rasterio.transform import rowcol
    pics = [im for im in ((getattr(x, "raster", None) or {}).get("image") or {} for x in plan.layers if x is not l and getattr(x, "role", None) == "raster")
            if im.get("rgba") is not None and im.get("transform") is not None]
    if not pics:
        return None
    t = plan.tokens
    bg = np.array(cl.hex_to_rgb(t["background"])) * 255
    fills = [f for f in (list(l.colors) if symbols.classed(l) else [l.fill]) if f]
    xs, ys = _at(plan, l)
    need, under = limits.get("graphic_contrast_min"), set()
    for im in pics:
        rows, cols = (np.asarray(v) for v in rowcol(im["transform"], xs, ys))
        rgba = im["rgba"]
        ok = (rows >= 0) & (rows < rgba.shape[1]) & (cols >= 0) & (cols < rgba.shape[2])
        px = rgba[:, rows[ok], cols[ok]].astype(float)
        a = px[3] / 255.0 * float(im.get("opacity", 1.0))
        under |= {tuple(c) for c in np.unique(np.round(px[:3] * a + bg[:, None] * (1 - a)), axis=1).T}
    if all(cl.contrast(f, cl.rgb_to_hex(np.array(u) / 255.0)) >= need for u in under for f in fills):
        return None
    ring = max((t["background"], (t.get("neutral_ramp") or [t["label"]])[-1]), key=lambda c: min(cl.contrast(c, f) for f in fills))
    return ring, limits.get("casing_on_picture_mm"), f"a raster of a close colour (contrast under {need:g}:1)"


ON_FILL_MM = limits.get("casing_on_fill_mm")
ON_GROUND = limits.get("casing_on_ground_contrast_min")


def over_fills(plan, l) -> tuple[str, float, str] | None:
    if l.role != "points" or getattr(plan, "look", "classic") == "classic":
        return None
    under = []
    for x in plan.layers[:next((i for i, y in enumerate(plan.layers) if y is l), 0)]:
        if x.kind == "polygon" and x.role != "context" and symbols.classed(x) and not getattr(x, "outline", False) and x.gdf is not None and len(x.gdf) and symbols.lies_on(l, x):
            k = float(getattr(x, "fill_opacity", 1.0)) * float(getattr(x, "group_opacity", 1.0))
            under = [cl.drawn_fill(c, k, plan.tokens["land"]) for c in x.colors if str(c).startswith("#")]          # the topmost areas are what they lie on
    fills = [f for f in (list(l.colors) if symbols.classed(l) else [l.fill]) if str(f or "").startswith("#")]
    need = limits.get("graphic_contrast_min")
    if not under or not fills or all(cl.contrast(f, u) >= need for u in under for f in fills):
        return None
    t = plan.tokens
    ring = max((t["background"], (t.get("neutral_ramp") or [t["label"]])[-1]), key=lambda c: min(cl.contrast(c, f) for f in fills))
    return ring, max(ON_FILL_MM, float(l.symbol.get("_stroke_mm", 0) or 0) if symbols.cased(plan, l, max(symbols.point_sizes(plan, l).values()))[0] else 0.0), "areas about as dark as they are"


def _at_sea(plan, l) -> bool:
    """Whether any of its points lie off the land the sheet draws, whose bare ground is the sea."""
    import shapely
    land = [b["gdf"].geometry.values for b in plan.basemap or [] if isinstance(b, dict) and b.get("kind") in ("land", "country") and b.get("gdf") is not None]
    x, y = _at(plan, l)
    if not land or not len(x):
        return False
    on = np.unique(shapely.STRtree(np.concatenate([np.asarray(g, dtype=object) for g in land])).query(shapely.points(x, y), predicate="intersects")[0])
    return len(on) < len(x)


def over_ground(plan, l) -> tuple[str, float, str] | None:
    """Classed points in one hue: the palest class of a magnitude could not be found on a sea of the same hue. The rim is the layer's own darkest colour
    where that stands off the ground, so the points stay one family."""
    if getattr(plan, "look", "classic") == "classic" or not symbols.classed(l):
        return None
    t, fills = plan.tokens, [f for f in l.colors if str(f or "").startswith("#")]
    d_mm = max(symbols.point_sizes(plan, l).values())
    grounds = [t["land"], *([t["water"]] if t.get("water") and _at_sea(plan, l) else [])]
    if not fills or d_mm < ON_FILL_MM * 6 or all(cl.contrast(f, g) >= ON_GROUND for f in fills for g in grounds):
        return None
    ink = max((*fills, t["label"]), key=lambda c: min(cl.contrast(c, g) for g in grounds) * (1.0 if c in fills else 0.5))
    return ink, ON_FILL_MM, "ground about as pale as their palest class"


def over_line(plan, l) -> tuple[str, float, str] | None:
    """A data line at least a share as wide as the points hides them where enough of them lie on it."""
    import shapely
    d_mm = max(symbols.point_sizes(plan, l).values())
    lines = [x for x in plan.layers if x is not l and getattr(x, "kind", None) == "line" and x.role not in ("context", "contour") and x.gdf is not None and len(x.gdf)
             and not getattr(x, "legend_only", False) and float(getattr(x, "stroke_w_mm", 0) or 0) >= limits.get("casing_line_width_share") * d_mm]
    if not lines:
        return None
    x, y = _at(plan, l)
    if not len(x):
        return None
    scale = symbols.sheet_frame(plan).scale
    pts = shapely.points(x, y)
    for ln in lines:
        reach = (float(ln.stroke_w_mm) / 2 + d_mm / 2) / scale
        g = np.asarray(ln.gdf.geometry.values, dtype=object)
        near = np.unique(shapely.STRtree(g[~shapely.is_missing(g)]).query(pts, predicate="dwithin", distance=reach)[0])
        if len(near) and len(near) >= limits.get("casing_points_share_min") * len(pts):
            return plan.tokens["background"], limits.get("casing_on_line_mm"), "a line drawn about as wide as they are"
    return None
