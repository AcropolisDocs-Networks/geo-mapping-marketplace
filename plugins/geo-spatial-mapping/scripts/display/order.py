"""display.order: which layer lies on which, the same on every surface.

    settle(plan)         a layer the key names, and that another would bury, is raised over the one that buries it
    drawn(plan)          the layers in drawing order: pictures, the context pack, contours, the data as the MapSpec lists it, then its points; the context
                         pack's roads, rivers and lakes lie over the last area layer that would hide them
    buried(plan, l, by)  the share of a line, an outline or a point layer that lies under the fills and the wider lines of other layers

A map is composed layer by layer in the order its data arrived, so a border, a route or a tram can land under the areas or the streets it was asked
to stand out from; the key then names a mark nobody can see.
"""
from __future__ import annotations

import numpy as np
import shapely

import geom as gk
import limits
from display import class_colours, symbols


OVER_AREAS = ("roads", "rivers", "lakes")        # what of the context pack is read through a filled area


def drawn(plan) -> list:
    """A point layer lies over the other data unless it asks for its listed place (`keep_order: true`); a raised layer over what buried it."""
    import map_plan as mp
    from display import ground_over
    def tier(l) -> int:
        if l.kind == "raster":
            return 0
        if l.role in ("context", "contour"):
            return 1 if l.role == "context" else 2
        return 4 if l.kind == "point" and not (l.spec or {}).get("keep_order") else 3
    out = sorted(plan.layers, key=tier)
    # the outline of a river the map brings itself is the ground's river: half of the Thames lay under the cells, half of it (the ground's) over them
    context = [l for l in out if l.role == "context" and (getattr(l, "context_kind", None) in OVER_AREAS or l.kind == "polygon" and (mp.water_polygons(l) or class_colours.is_river_shape(l)))]
    solid = [l for l in out if l.kind == "polygon" and ground_over.solid(plan, l)] if context else []
    if solid:
        wet = any(ground_over.about_water(plan, l) for l in solid)
        up = [l for l in context if getattr(l, "context_kind", None) == "roads" or not wet]
        out = [l for l in out if not any(l is x for x in up)]
        at = next(i for i, l in enumerate(out) if l is solid[-1]) + 1
        out[at:at] = up
    for l in [x for x in out if getattr(x, "raised_over", None)]:
        under = [i for i, x in enumerate(out) if x.id in l.raised_over]
        if under and out.index(l) < max(under):
            out.insert(max(under), out.pop(out.index(l)))
    return out


def _middles(plan, l) -> np.ndarray:
    """Places on the layer inside the plan's extent: the points, or the middles of the pieces its lines are cut into there."""
    g = np.asarray(l.gdf.geometry.values, dtype=object)
    g = g[~(shapely.is_missing(g) | shapely.is_empty(g))]
    if plan.extent is not None and len(g) and plan.extent[2] > plan.extent[0] and plan.extent[3] > plan.extent[1]:       # one site has no extent yet to cut on
        g = shapely.clip_by_rect(shapely.boundary(g) if l.kind == "polygon" else g, *plan.extent)
        g = g[~shapely.is_empty(g)]
    parts = shapely.get_parts(shapely.get_parts(g))
    most = int(limits.get("order_places_max"))
    if l.kind == "point" or not len(parts):
        return parts[:: max(1, len(parts) // most)]
    long = shapely.length(parts)
    at = np.linspace(0, long.sum(), min(most, 20 * len(parts)), endpoint=False) + long.sum() / (2 * min(most, 20 * len(parts)))      # even along the whole length
    ends = np.cumsum(long)
    k = np.minimum(np.searchsorted(ends, at), len(parts) - 1)
    return shapely.line_interpolate_point(parts[k], at - (ends[k] - long[k]))


def buried(plan, l, by: list) -> dict:
    """{the id of each layer of `by` that hides some of `l`: the share it hides}, a fill where it is nearly solid, a line where it is wider."""
    at = _middles(plan, l)
    out = {}
    if not len(at):
        return out
    x0, y0, x1, y1 = gk.box_of(at) or (0.0, 0.0, 0.0, 0.0)
    hair = (x1 - x0 + y1 - y0) * 1e-6      # an outline that is the area's own edge lies under it
    scale, own = None, float(symbols.widths(plan, l).max()) if l.kind == "line" else 0.0
    for h in by:
        if h.gdf is None or not len(h.gdf):
            continue
        g = np.asarray(h.gdf.geometry.values, dtype=object)
        strength = max((m.opacity * m.strength for m in symbols.marks(plan, h).values() if m.kind == "area" and m.fill), default=0.0) if h.kind == "polygon" else 0.0
        if strength >= limits.get("order_solid_min"):
            hit = shapely.STRtree(g[~shapely.is_missing(g)]).query(at, predicate="dwithin", distance=hair)[0]
        elif h.kind == "line" and l.kind == "line":
            wide = symbols.widths(plan, h)
            hit = np.empty(0, int)
            for w in np.unique(wide[wide > own]):           # each road class hides what lies wholly inside its own width
                scale = scale or symbols.sheet_frame(plan).scale
                hit = np.concatenate([hit, shapely.STRtree(g[wide == w]).query(at, predicate="dwithin", distance=(w - own) / 2 / scale)[0]])
        else:
            continue
        if len(hit):
            out[h.id] = len(np.unique(hit)) / len(at)
    return out


def settle(plan) -> None:
    from display import key
    line = drawn(plan)
    for i, l in enumerate(line):
        edge = l.kind == "polygon" and (getattr(l, "outline", False) or str(l.fill or "none").lower() == "none")
        if l.role in ("context", "contour", "labels") or not (l.kind in ("line", "point") or edge) or (l.spec or {}).get("keep_order") or l.gdf is None or not len(l.gdf):
            continue
        if not key.of(l) or key.left_out(l):
            continue
        by = {h: s for h, s in buried(plan, l, [x for x in line[i + 1:] if x.role != "labels" and not getattr(x, "legend_only", False)]).items() if s >= limits.get("order_buried_max")}
        if by:
            l.raised_over = tuple(by)
            plan.notes.append(f"layer '{l.id}' is drawn over {', '.join(repr(h) for h in by)}, which would hide {max(by.values()):.0%} of it (keep_order: true keeps its listed place)")
