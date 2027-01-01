"""label_ground: what lies under a name on the sheet (5.29.0).

  colours(plan, frame, to_sheet)    -> at(x, y): the colour drawn there (an area of the data at its strength, else a pixel of a picture), or
                                       None on the plain ground
  along(at, rect, col)              the ground a name laid over areas is read against
  cost(plan, frame, to_sheet)       -> of(box): how much of the data a name in that box would lie on, 0 for free ground

A name's ink was chosen on the classed areas alone, so a name on a satellite picture, a wash of one colour or a shaded relief kept the ink of
the plain land; and a town's name went to the first free side of its dot, over a crowd of dots or a small area the map is about, with
empty land on the other side.
"""
from __future__ import annotations

from contextvars import ContextVar

import colorlib
import numpy as np
import limits  # noqa: E402
from display import names as dn

DOTS_FULL = int(limits.get("label_dots_under_max"))   # this many dots of a crowded layer under a name make its place as bad as one can be
SMALL_AREA = limits.get("label_hides_area_max")   # an area smaller than this many times the name's box is hidden by it
LINE_COST = limits.get("label_line_cost_max")
ON_LINE_MM = limits.get("dot_on_line_mm_max")
JOINED = limits.get("dots_on_line_share_min")
RUN_COST = limits.get("label_line_run_cost_max")
BEHIND_COST = limits.get("label_line_behind_cost_max")
COORDS_MAX = int(limits.get("label_ground_vertices_max"))   # past this many vertices the lines and the small areas are not weighed
SEEN_FILL = limits.get("fill_seen_strength_min")
SPOTS, ON_AREAS = limits.get("name_ground_spots"), limits.get("name_ground_share_min")      # five points fell in the gaps of a travel-time area
WIDE_HALO = limits.get("name_halo_wide")
ABOUT_NAME_MM = limits.get("name_ground_reach_mm")   # a name on a picture is read against what most of the ground so far about it is


# The layers a video draws over the map frame by frame: they are in its key only, and its names keep off them as off the data of a sheet
PLAYED: ContextVar[frozenset] = ContextVar("played", default=frozenset())


def _data(plan, played: bool = False):
    from display import order
    for l in order.drawn(plan):
        if l.role in ("context", "contour", "labels", "hillshade") or getattr(l, "legend_only", False) and not (played and l.id in PLAYED.get()):
            continue
        if l.kind == "raster" or l.gdf is not None and len(l.gdf):
            yield l


def _fills(plan, l) -> list:
    """The colour each feature of an area layer is drawn in on the land, None where it has none."""
    from display import symbols
    import treatments

    def strength(m) -> float:
        pen = treatments.hatch_of(plan, l, m.fill)
        return m.opacity * m.strength * (treatments.hatch_strength(pen) if pen else 1.0)
    seen = {k: (colorlib.drawn_fill(m.fill, strength(m), plan.tokens["land"]) if m.kind == "area" and str(m.fill or "").startswith("#")
                and m.opacity * m.strength >= SEEN_FILL else None) for k, m in symbols.marks(plan, l).items()}
    n = len(l.gdf)
    cls = np.asarray(l.cls.assigned) if symbols.classed(l) and len(l.cls.assigned) == n else np.zeros(n, dtype=int)
    hl = getattr(l, "highlight", None)
    hl = np.asarray(hl, dtype=bool) if hl is not None and len(hl) == n else np.ones(n, dtype=bool)
    plain = next((v for k, v in seen.items() if not isinstance(k, tuple)), None) if not symbols.classed(l) else None
    return [seen.get(int(c) if h else ("rest", int(c)), plain) for c, h in zip(cls, hl, strict=True)]


def colours(plan, frame, to_sheet):
    import shapely
    polys, cols = [], []
    pics = []
    for l in _data(plan):
        if l.kind == "raster":
            im = (getattr(l, "raster", None) or {}).get("image") or {}
            if im.get("rgba") is not None and im.get("transform") is not None:
                pics.append((im["rgba"], ~im["transform"]))
            continue
        if l.kind != "polygon":
            continue
        fills = _fills(plan, l)
        if not any(fills):
            continue
        geoms, keep = to_sheet(l.gdf, frame, True)
        for i in np.flatnonzero(keep):
            if fills[i] and geoms[i] is not None and not geoms[i].is_empty:
                polys.append(geoms[i])
                cols.append(fills[i])
    tree = shapely.STRtree(polys) if polys else None

    def at(x: float, y: float) -> str | None:
        if tree is not None:
            hit = tree.query(shapely.Point(float(x), float(y)), predicate="intersects")
            if len(hit):
                return cols[int(max(hit))]
        for rgba, inv in reversed(pics):
            c, r = inv @ tuple(float(v) for v in frame.to_display(x, y))
            # a town's own pixel may be a park in the built-up red, and one name of three turned white on black among the others: what most of
            # the ground about it is, decides
            k = max(1, round(abs((inv @ tuple(float(v) for v in frame.to_display(x + ABOUT_NAME_MM, y)))[0] - c)))
            r, c = int(r), int(c)
            if 0 <= r < rgba.shape[1] and 0 <= c < rgba.shape[2]:
                near = np.median(rgba[:, max(0, r - k):r + k + 1, max(0, c - k):c + k + 1].reshape(rgba.shape[0], -1).astype(float), axis=1)
                if rgba.shape[0] < 4 or near[3] > 60:
                    col = "#" + "".join(f"{int(round(v)):02X}" for v in near[:3])
                    return colorlib.drawn_fill(col, near[3] / 255 if rgba.shape[0] > 3 else 1.0, plan.tokens["land"])
        return None
    return at


def along(at, rect, col: str) -> tuple[str | None, bool]:
    """(the ground under a name laid over areas, whether nearly all of it lies on them): of what lies along its middle line, the ground the name's ink
    `col` reads worst on (ABERDEENSHIRE began on white land and ran on over the red, in the grey of the land), or None where it stands on plain land.
    `at`: colours()'s reading."""
    held = [f for x in np.linspace(rect.x0, rect.x1, SPOTS + 2)[1:-1] if (f := at(x, (rect.y0 + rect.y1) / 2)) is not None]
    return (min(held, key=lambda f: colorlib.contrast(col, f)) if len(held) >= ON_AREAS * SPOTS else None), len(held) >= (1 - ON_AREAS) * SPOTS


def ink_over(ground: str, whole: bool, own: str, t: dict, base: str) -> tuple[str, str, float]:
    """display.names.ink for a name along `ground`; one that lies on dark areas and on open land keeps dark letters on a wide light halo, which are read on
    both (SEINE-SAINT-DENIS, half on navy, was light on the land and grey on the navy)."""
    got = dn.ink(ground, own, t, base=base)
    return got if whole or got[0] != t["background"] else (t["label"], t["background"], WIDE_HALO)


def _through(lines: list, dots: list) -> bool:
    """Whether the lines join the dots: at least half of them stand on one."""
    import shapely
    near = shapely.distance(shapely.union_all(lines), shapely.points([(c.x, c.y) for c in dots]))
    return float(np.mean(near <= ON_LINE_MM)) >= JOINED


def cost(plan, frame, to_sheet, *, lines: bool = True, told: list = (), sized: bool = False):
    """`told`: the dots of the names, where they are the data's own. They keep off a line that runs through them (a station's), not off a border that is only
    near them: to clear one by a letter, Prishtina's name took the room of Kosovo's. They look farther for a clear place than the ground's names, which
    would take the room of one another. `sized`: the dots are circles that say a number, whose names keep off all of the data."""
    import shapely
    dots, small, wires, pull, bounds = [], [], [], [], []
    n = 0
    for l in _data(plan, played=True):
        if l.kind == "raster" or getattr(l, "emphasis", "primary") == "background":
            continue
        n += int(shapely.get_num_coordinates(l.gdf.geometry.values).sum())
        if n > COORDS_MAX:
            break
        geoms, keep = to_sheet(l.gdf, frame, l.kind == "polygon")
        g = [geoms[i] for i in np.flatnonzero(keep) if geoms[i] is not None and not geoms[i].is_empty]
        if l.kind == "point":
            dots += [q for q in g]
        elif l.kind == "polygon" and getattr(l, "outline", False):
            bounds += g                                    # areas drawn as bounds alone hide under no name: their lines strike through it
        elif l.kind == "polygon":
            small += g
        elif lines and (not told or sized or _through(g, told)):
            wires += g
            pull += [BEHIND_COST if getattr(l, "emphasis", "primary") == "supporting" else LINE_COST] * len(g)     # a bus route behind the metro hides less of a name's place than the metro
    if dots:
        dots = list(shapely.points(shapely.get_coordinates(dots)))
    t_dot = shapely.STRtree(dots) if dots else None
    t_wire = shapely.STRtree(wires) if wires else None
    t_small = shapely.STRtree(small) if small else None
    size = shapely.area(np.asarray(small, dtype=object)) if small else np.array([])
    edges = shapely.boundary(np.asarray(bounds, dtype=object)) if bounds else None
    t_edge = shapely.STRtree(edges) if bounds else None
    if t_dot is None and t_wire is None and t_small is None and t_edge is None or told and not sized and t_wire is None:
        return None

    def of(r) -> float:
        b = shapely.box(r.x0, r.y0, r.x1, r.y1)
        out = 0.0
        if t_dot is not None:
            out += min(1.0, len(t_dot.query(b, predicate="intersects")) / DOTS_FULL)
        if t_wire is not None and len(hit := t_wire.query(b, predicate="intersects")):
            # of two places on a line, the one with less line under the name: Bellevue's stood along its own flow, the thickest of the map
            run = float(shapely.length(shapely.intersection(np.asarray(wires, dtype=object)[hit], b)).sum())
            out += max(pull[i] for i in hit) + RUN_COST * bool(told) * min(1.0, run / (r.x1 - r.x0 + r.y1 - r.y0))
        if t_edge is not None:
            hit = t_edge.query(b, predicate="intersects")
            if len(hit):                                   # each bound is two areas' edge; a mesh under the whole name is as bad as a line through it
                run = float(shapely.length(shapely.intersection(edges[hit], b)).sum()) / 2
                out += LINE_COST * min(1.0, run / (r.x1 - r.x0 + r.y1 - r.y0))
        if t_small is not None:
            hit = t_small.query(b, predicate="intersects")
            hit = hit[size[hit] < SMALL_AREA * b.area] if len(hit) else hit
            if len(hit):
                got = np.asarray([small[i] for i in hit], dtype=object)
                out += float(np.max(shapely.area(shapely.intersection(shapely.make_valid(got), b)) / np.maximum(size[hit], 1e-9)))
        return round(out, 3)
    of.told = bool(told) and t_wire is not None
    return of
