"""display.ground_over: the parts of the ground a reader finds their place by, drawn again over the areas and pictures that hide them, on every surface.

    pieces(plan)           [Piece]: after which layer, and what of the ground is laid over it
    solid(plan, l)         whether what lies under a layer is to be drawn over it again
    hides(plan, l)         whether a layer covers the ground solidly
    about_water(plan, l)   whether a layer says something about the water itself, so the ground's water stays under it

A travel-time band over a city hid its river, a filled region its lochs, and the roads that explain a drive-time map lay under its bands. Lakes and wide
rivers, the borders of countries and states, and the context pack's roads and rivers (display.order) are read through the data, so they lie over it. The
data keeps what is its own: water under a layer about water, the coast and the borders an area layer draws itself, and what lies under a see-through fill.
`basemap.over_data: false` leaves the data on top.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import geom as gk
import limits

WATER_CLASS = re.compile(r"\b(water|sea|oceans?|lakes?|rivers?|reservoirs?|wetlands?|flood(ed|s)?)\b", re.I)
OWN_BORDER_MM = limits.get("own_border_near_max")   # an area layer's edge this close to a border of the ground is that border
SAMPLES = 60                   # a layer is read at this many places along each side of the map


@dataclass(frozen=True)
class Piece:
    after: str                 # the id of the layer it lies over
    picture: bool              # over a picture (the whole frame) or over an area layer (where its areas are)
    water: bool
    borders: bool
    shore: bool

    def said(self) -> str:
        what = [w for w, on in (("the lakes and rivers", self.water), ("the borders", self.borders), ("the coast", self.shore)) if on]
        return (", ".join(what[:-1]) + " and " if len(what) > 1 else "") + what[-1]


def _on(plan) -> bool:
    asked = ((getattr(plan, "spec", None) or {}).get("basemap") or {}).get("over_data")
    if getattr(plan, "look", "") == "classic" or asked is False:
        return False
    from display import past
    return asked is True or past.shore_note(plan, said=False) is None           # a wharf of 1900 is not under the harbour of today


def solid(plan, l) -> bool:
    """Whether the ground is to be read through this layer: it hides it, and the map has not asked for the data on top."""
    return _on(plan) and hides(plan, l)


def hides(plan, l) -> bool:
    from display import symbols
    if getattr(l, "legend_only", False) or l.role in ("context", "contour", "labels", "hillshade") or (l.spec or {}).get("extrude"):
        return False
    least = limits.get("ground_hidden_min")
    if l.kind == "raster":
        im = (l.raster or {}).get("image")
        return bool(im) and float(im.get("opacity", 1.0)) * float(getattr(l, "group_opacity", 1.0) or 1.0) >= least
    if l.kind != "polygon" or l.gdf is None or not len(l.gdf):
        return False
    return max((m.opacity * m.strength for m in symbols.marks(plan, l).values() if m.kind == "area" and m.fill), default=0.0) >= least


def about_water(plan, l) -> bool:
    if not getattr(plan, "basemap", None):                      # asked before the ground is chosen
        return _about_water(plan, l)
    if getattr(l, "_about_water", None) is None:
        l._about_water = _about_water(plan, l)
    return l._about_water


def _labels(l) -> list[str]:
    """The words of its classes: a picture's stand in its key."""
    said = [str(x) for x in getattr(getattr(l, "cls", None), "labels", None) or []]
    return said + ([str(x.get("label") or "") for x in (getattr(l, "legend_block", None) or {}).get("items") or [] if isinstance(x, dict)] if l.kind == "raster" else [])


def _keyed_water(l) -> bool:
    return any(WATER_CLASS.search(x) for x in _labels(l))


def _about_water(plan, l) -> bool:
    import map_plan as mp
    if _keyed_water(l):
        return True
    if l.kind == "raster":
        import map_raster
        return map_raster.is_picture_spec(l.spec, l.entry) or float((l.raster or {}).get("sea_share") or 0) >= limits.get("raster_covers_sea_min")
    if mp.water_polygons(l) or WATER_CLASS.search(re.sub(r"[_.\-/]", " ", f"{l.id} {l.title or ''}")):
        return True
    return _share_on_water(plan, l) > limits.get("over_water_max")


def _share_on_water(plan, l) -> float:
    """How much of an area layer lies on the ground's own water, read at places spread evenly over the map (at one place in each area when they are small)."""
    import numpy as np
    import shapely
    wet = [g for b in getattr(plan, "basemap", None) or [] if b.get("kind") in ("lake", "ocean") and b.get("gdf") is not None for g in b["gdf"].geometry.values if g is not None]
    own = np.asarray(l.gdf.geometry.values, dtype=object)
    own = own[~(shapely.is_missing(own) | shapely.is_empty(own))]
    box = gk.box_of(own)
    if not wet or box is None:
        return 0.0
    x0, y0, x1, y1 = box if plan.extent is None else (max(box[0], plan.extent[0]), max(box[1], plan.extent[1]), min(box[2], plan.extent[2]), min(box[3], plan.extent[3]))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    x, y = np.meshgrid(np.linspace(x0, x1, SAMPLES + 2)[1:-1], np.linspace(y0, y1, SAMPLES + 2)[1:-1])
    at = shapely.points(x.ravel(), y.ravel())
    at = at[np.unique(shapely.STRtree(own).query(at, predicate="intersects")[0])]
    if len(at) < SAMPLES:
        at = shapely.point_on_surface(own)
    return len(np.unique(shapely.STRtree(wet).query(at, predicate="intersects")[0])) / max(1, len(at))


def _borders_missing(plan, l) -> bool:
    """Whether borders of the ground run under an area layer that does not draw them itself: a surface or a travel-time band has none, and the units of a
    statistical map have those of the countries or the states as their own edges, of another resolution than the ground's."""
    import numpy as np
    import page_ground
    import shapely
    from display import symbols
    own = np.asarray(l.gdf.geometry.values, dtype=object)
    own = own[~(shapely.is_missing(own) | shapely.is_empty(own))]
    areas = shapely.STRtree(own)
    edges = shapely.STRtree(shapely.boundary(own))
    near, crossed = OWN_BORDER_MM / symbols.sheet_frame(plan).scale, False
    for b in plan.basemap:
        if b.get("kind") not in ("country", "state", "boundary") or b.get("gdf") is None or not len(b["gdf"]):
            continue
        g = np.asarray(b["gdf"].geometry.values, dtype=object)
        line = shapely.union_all(g) if b["kind"] == "boundary" else page_ground.borders(g)
        if line is not None and plan.extent is not None:
            line = shapely.clip_by_rect(line, *plan.extent)
        if line is None or not line.length:
            continue
        at = np.concatenate([shapely.line_interpolate_point(x, np.linspace(0, 1, max(2, int(6 * SAMPLES * x.length / line.length))), normalized=True)
                             for x in shapely.get_parts(line)])
        at = at[np.unique(areas.query(at, predicate="dwithin", distance=near)[0])]
        if len(at) < 3:
            continue
        crossed = True
        if len(np.unique(edges.query(at, predicate="dwithin", distance=near)[0])) >= 0.5 * len(at):
            return False
    return crossed


def order_of(plan) -> list:
    from display import order
    return order.drawn(plan)


def pieces(plan) -> list[Piece]:
    import map_plan as mp
    if not _on(plan) or not any(b.get("gdf") is not None for b in getattr(plan, "basemap", None) or []):
        return []
    from display import past
    lines = mp.bundled_mode(plan.spec) != "land" and not (past.is_past(plan) and mp.bundled_mode(plan.spec) != "full")
    out = []
    for l in order_of(plan):
        if not hides(plan, l):
            continue
        wet = about_water(plan, l)
        p = Piece(l.id, l.kind == "raster", not wet, lines and (l.kind == "raster" or _borders_missing(plan, l)), lines and l.kind == "raster" and not _keyed_water(l))
        if p.water or p.borders or p.shore:
            out.append(p)
    return out
