#!/usr/bin/env python3
"""map_focus: the study area stands out (0.18.0; stage 2 of the visual styling spec).

    focus:
      mask: auto          # auto (the default under style.look auto): on when a choropleth or grid covers a region; true; false
      area: counties      # the layer whose outline is the study area (default: the union of the choropleth and grid layers)
                          # 2.3.0: or a point or line layer: its features (the highlighted ones, when it has a highlight) buffered on the
                          # sheet by reach_mm, so a route, a corridor or a set of sites is the study area
      reach_mm: 6         # 2.3.0: how far around a point or line subject the study area reaches, in sheet millimetres
      lift: true          # a soft shadow under the study area (default: on for a region, off for a point or line subject)

With `mask: true` and no choropleth, grid or named area, the subject is the map's primary point or line layers (2.3.0).

What it draws, all safe for the PDF route (no SVG filter, mask or blend mode; WeasyPrint ignores or drops those):

  mask    one even-odd path, the map frame with the study area cut out of it, filled with the page colour at MASK_OPACITY above the basemap
          and the context and below the data: the neighbours, their roads and their land fade back, the study area keeps full strength.
  lift    a soft shadow of the study area, offset down and to the right, in the brand's label colour at LIFT_OPACITY: LIFT_STEPS grown
          copies of the outline stacked so the edge fades over LIFT_REACH_MM (vector, so a PDF stays vector), above the mask, under the data.
  names   place, water and admin names outside the study area are drawn in the brand's darkest neutral that still reads at 3:1 on the land.

Pure geometry; nothing reads the network.
"""
from __future__ import annotations

import numpy as np
import geom as gk
import limits  # noqa: E402

FOCUS_ROLES = ("choropleth", "grid")           # a classed fill that covers a region (a hexbin covers where the samples are, not a region)
MASK_OPACITY = 0.6
# 5.20.0 (run day 1, item 2, both cold reads): the shadow read as a smudge past the outline: 2.4 mm of fade from a 1 mm offset, drawn under the
# study area too. Now a tight drop (1.2 mm of fade from a 0.75 mm offset) cut to the outside of the outline, so the edge reads lifted
LIFT_SIGMA_MM = 0.6
LIFT_OFFSET_MM = (0.45, 0.6)
LIFT_OPACITY = 0.18
LIFT_REACH_MM = 2 * LIFT_SIGMA_MM            # how far the shadow fades out past the outline (about two sigma of the blur it stands for)
LIFT_STEPS = 5
MANY_PARTS = 500                             # a study area in more pieces than this is outlined piece by piece
SIMPLIFY_MM = 0.15
REACH_MM = 6.0                                # 2.3.0: the default reach round a point or line subject


def config(spec: dict, look: str) -> dict:
    f = dict((spec or {}).get("focus") or {})
    mask = f.get("mask", "auto")
    if isinstance(mask, str) and mask.lower() in ("none", "off", "on"):      # 4.2.0: the words the other switches take
        mask = mask.lower() == "on"
    if look == "classic" and mask == "auto":
        mask = False
    return {"mask": mask, "area": f.get("area"), "lift": f.get("lift"), "reach_mm": float(f.get("reach_mm") or REACH_MM)}


def lift_on(cfg: dict, area, plan=None) -> bool:
    """The shadow: as asked, else on under a region and off round a point or line subject (a shadow under a corridor reads as a smudge).
    4.0.0 (GSC M-2): off by default when the study area is a categorical choropleth, where a shadow along every class edge muddies a flat map."""
    if cfg.get("lift") is not None:
        return cfg["lift"] is not False
    if plan is not None and any(l.role == "choropleth" and l.cls is not None and getattr(l.cls, "kind", None) == "categorical"
                                for l in _subject_layers(plan, cfg)):
        return False
    return area is not None and area.geom_type in ("Polygon", "MultiPolygon")


SAME_GROUND = limits.get("same_area_shared_min")   # two outlines sharing this much of their union are one area


def _subject_layers(plan, cfg: dict) -> list:
    if cfg["area"]:
        return [l for l in plan.layers if l.id == cfg["area"] and l.kind in ("polygon", "point", "line")]
    if cfg["mask"] not in ("auto", True):
        return []
    # 5.5.0: a layer keyed in the legend only (a video's moving values) is not drawn on the base, so it is not the study area; it
    # used to cut the base's mask round six small cells and wash the rest of the map
    ls = [l for l in plan.layers if l.role in FOCUS_ROLES and l.kind == "polygon" and not getattr(l, "legend_only", False)]
    if ls or cfg["mask"] is not True:
        return ls
    # 2.3.0: asked for (mask: true) on a map without a region: the primary point and line layers are the subject
    data = [l for l in plan.layers if l.kind in ("point", "line") and l.role not in ("context", "contour") and not getattr(l, "legend_only", False)]
    prim = [l for l in data if getattr(l, "emphasis", "primary") == "primary"]
    return prim or data


def is_bare_box(plan) -> bool:
    """True when the map's region block is only a bbox (no place, admin, file or h3): a frame, not a study area (5.5.0)."""
    blk = ((getattr(plan, "spec", None) or {}).get("region"))
    return isinstance(blk, dict) and "bbox" in blk and not any(k in blk for k in ("place", "admin", "admin2", "file", "h3"))


def study_area(plan, cfg: dict, unit_per_mm: float = 0.0):
    """The study area in display coordinates, or None: the named layer, else the union of the choropleth and grid layers (auto), else (2.3.0,
    mask: true) the primary point and line layers. A point or line subject is returned as its geometry; to_sheet_geom gives it its reach.
    `unit_per_mm`: the sheet's scale, so a layer of thousands of islands is taken as the sheet shows it."""
    if cfg["mask"] is False:
        return None
    reg = getattr(plan, "region", None)
    if reg is not None and cfg["mask"] == "auto" and any("marine areas" in str(x) for x in [getattr(reg, "definition", ""), *(getattr(reg, "sources", None) or [])]):
        reg = None                                    # a named sea ends at lines drawn across open water: no shade follows them (first pass 50-29)
        if not cfg["area"]:
            return None
    if reg is not None and is_bare_box(plan) and cfg["mask"] == "auto":
        reg = None                                    # 5.5.0: a region given as a bare bbox is a frame, not a study area: no lift, no box
    if reg is not None and getattr(reg, "round", False) and cfg["mask"] == "auto":
        reg = None                                    # a reach round a city is where the frame stands: three cities each lay in a raised disc
        if not cfg["area"] and not any(l.role in FOCUS_ROLES for l in _subject_layers(plan, cfg)):
            return None
    if reg is not None and str(getattr(reg, "name", "") or "") == "World":
        reg = None                                    # 5.22.0 (run day 4, item 12): the world is the whole frame, not a study area to lift
    if reg is not None and not cfg["area"] and cfg["mask"] in ("auto", True) and _subject_layers(plan, cfg):
        # 3.4.0 (#21): a map of a region is about the region: the mask is cut from it, not from the union of the data layer, so
        # the relief inside the region stays clear where the cells do not reach, and the region's own towns keep the inside ink
        try:
            g = gk.on_sheet(reg.geometry, plan.crs)
            if g is not None and not g.is_empty:
                drawn = _drawn_area(plan, cfg, unit_per_mm)
                return drawn if drawn is not None and same_ground(drawn, g) else _on_shore(plan, g)
        except Exception:  # noqa: BLE001 - the data layers stand in
            pass
    if reg is not None and not cfg["area"] and cfg["mask"] == "auto" and _patches_of_a_state(plan):
        return _on_shore(plan, gk.on_sheet(reg.geometry, plan.crs))
    return _drawn_area(plan, cfg, unit_per_mm)


def _on_shore(plan, g):
    import map_plan as mp
    from display import on_shore
    return on_shore.laid(plan, g, mp.plan_visible_pad(plan), mp.gd_units(plan.crs)) if getattr(plan, "basemap", None) else g


POINT_ROLES = ("points", "proportional")


def _patches_of_a_state(plan) -> bool:
    """Whether the map shows classed areas that lie here and there in one state or province: nothing drawn has the state's shape, so its own outline
    has to say which of the units in the frame the map is about."""
    from display import country_names
    states = country_names.named_states(getattr(plan, "region", None))
    if states and len(plan.region.admin1) > 1 and any((l.kind == "point" and l.role in POINT_ROLES or l.kind == "polygon" and l.role == "polygons") and not getattr(l, "legend_only", False) for l in plan.layers):
        return True                                        # sites of some states only: without an outline the empty states between them read as states with none
    return states and any(
        l.role == "polygons" and l.kind == "polygon" and l.cls is not None and not getattr(l, "legend_only", False) for l in plan.layers)


def same_ground(a, b) -> bool:
    """Whether two outlines are one area drawn from two sources: a city's boroughs and the city's own coarser outline, whose edge beside theirs
    showed as wedges of shadow along the border."""
    import shapely
    if a.geom_type not in ("Polygon", "MultiPolygon"):
        return False
    a, b = shapely.make_valid(a), shapely.make_valid(b)
    return shapely.intersection(a, b).area >= SAME_GROUND * shapely.union(a, b).area > 0


def _drawn_area(plan, cfg: dict, unit_per_mm: float = 0.0):
    """The union of the layers the map is about, as the sheet draws them; None when there is none."""
    import shapely
    ls = [l for l in _subject_layers(plan, cfg) if l.gdf is not None]
    geoms = []
    for l in ls:
        vals = (gk.to_scale(l.gdf, unit_per_mm) if l.kind == "polygon" else l.gdf).geometry.values
        hl = getattr(l, "highlight", None)
        if hl is not None and len(hl) == len(vals) and np.asarray(hl, dtype=bool).any():
            vals = vals[np.asarray(hl, dtype=bool)]           # the highlighted features are what the map is about
        geoms += [g for g in vals if g is not None and not g.is_empty]
    if not geoms:
        return None
    try:
        arr = np.asarray(geoms, dtype=object)
        if all(g.geom_type in ("Polygon", "MultiPolygon") for g in geoms):
            arr = shapely.make_valid(arr)
        u = shapely.union_all(arr)
    except Exception:  # noqa: BLE001 - a union GEOS refuses: no focus rather than a wrong one
        return None
    return None if u.is_empty else u


def to_sheet_geom(area, frame, reach_mm: float = REACH_MM):
    """The study area in sheet millimetres, clipped to the frame and simplified to SIMPLIFY_MM. A point or line subject (2.3.0) is buffered
    by reach_mm on the sheet, its corners rounded, so the area is the same size on the page at any scale."""
    import shapely
    from shapely import affinity
    region = area.geom_type in ("Polygon", "MultiPolygon")
    s = frame.scale
    if region:
        g = shapely.clip_by_rect(area, *frame.visible)
    else:
        pad = reach_mm / s if s else 0.0
        x0, y0, x1, y1 = frame.visible
        g = shapely.clip_by_rect(area, x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    if g.is_empty:
        return None
    # display -> sheet: x' = ox + (x - cx) * s ; y' = oy - (y - cy) * s
    ox, oy = (frame.inner.x0 + frame.inner.x1) / 2, (frame.inner.y0 + frame.inner.y1) / 2
    g = affinity.affine_transform(g, [s, 0, 0, -s, ox - frame.cx * s, oy + frame.cy * s])
    if not region:
        r = max(0.5, float(reach_mm))
        g = g.buffer(r * 1.5, quad_segs=8).buffer(-r * 0.5, quad_segs=8)          # rounded, with the gaps between close features filled
        rect = frame.rect
        g = shapely.clip_by_rect(g, rect.x0, rect.y0, rect.x1, rect.y1)
    g = outline(g)
    return None if g.is_empty else g


def outline(g):
    """A shape in sheet millimetres simplified for a mask or a shadow; one in very many pieces part by part, without the pieces a shadow would hide."""
    import shapely
    if int(shapely.get_num_geometries(g)) <= MANY_PARTS:
        return g.simplify(SIMPLIFY_MM, preserve_topology=True)
    return gk.thin([g], SIMPLIFY_MM, LIFT_SIGMA_MM)[0][0]


def _rings(g):
    polys = [g] if g.geom_type == "Polygon" else [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]
    for p in polys:
        yield p.exterior.coords
        for r in p.interiors:
            yield r.coords


def _d(coords) -> str:
    pts = list(coords)
    return "M" + "L".join(f"{x:.2f} {y:.2f}" for x, y in pts) + "Z"


def mask_markup(sheet_area, rect, color: str, opacity: float = MASK_OPACITY) -> str:
    """The frame with the study area cut out (even-odd), in the page colour."""
    frame_d = f"M{rect.x0:.2f} {rect.y0:.2f}H{rect.x1:.2f}V{rect.y1:.2f}H{rect.x0:.2f}Z"
    holes = "".join(_d(r) for r in _rings(sheet_area))
    return (f'<path class="gm-focus-mask" d="{frame_d}{holes}" fill="{color}" fill-opacity="{opacity:g}" fill-rule="evenodd" '
            f'stroke="none" data-focus="mask"/>')


LIFT_CHECK_PARTS = 20         # 5.5.0: a study area in more pieces than this has its shadow between the classes
LIFT_CLASS_DE = 10.0          # 5.5.0: the shadow under the study area keeps this far from every class drawn inside it


def _mix(a: str, b: str, f: float) -> str:
    a_, b_ = a.lstrip("#"), b.lstrip("#")
    ca = [int(a_[i:i + 2], 16) for i in (0, 2, 4)]
    cb = [int(b_[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{int(round(x + (y - x) * f)):02X}" for x, y in zip(ca, cb))


def lift_opacity_for(plan, land: str, shadow: str, area=None) -> tuple[float, str | None]:
    """5.5.0: the shadow's strength, checked against every class colour drawn inside the study area: the land under the shadow must
    stay at least LIFT_CLASS_DE (CIEDE2000) from each class, or the lightest class vanishes into it (Gilbert's 25 to 50 cm). The shadow is
    made lighter until it does; when even a faint one does not, it is left out. -> (opacity, a note or None).

    The shadow shows only round the study area's edge, so it is checked when that edge runs between the classes: a study area of more than
    LIFT_CHECK_PARTS pieces (Gilbert's 3,426 dips, each with its shadow beside it). One region, or a few (a state and its islands), keeps it,
    but for the No data grey: in a lake or a bay between areas the shadow would read as an area without data."""
    import colorlib
    from display import symbols
    many = area is None or len(getattr(area, "geoms", [area])) > LIFT_CHECK_PARTS
    cols = []
    for l in getattr(plan, "layers", []) or []:
        if l.kind == "polygon" and (l.role in FOCUS_ROLES or getattr(l, "cls", None) is not None):
            seen = symbols.marks(plan, l)
            empty = symbols.classed(l) and bool((np.asarray(l.cls.assigned) < 0).any())
            cols += [m.fill for ci, m in seen.items() if (empty if ci == -1 else many) and str(m.fill or "").startswith("#")]
    if not cols or not str(land).startswith("#") or not str(shadow).startswith("#"):
        return LIFT_OPACITY, None
    for op in (LIFT_OPACITY, 0.12, 0.08, 0.05):
        under = _mix(land, shadow, op)
        worst = min(colorlib.delta_e(under, c) for c in cols)
        if worst >= LIFT_CLASS_DE:
            return op, (None if op == LIFT_OPACITY else
                        f"focus: the study area's shadow lightened to {op:.0%} so the lightest class stays {worst:.0f} apart from it")
    return 0.0, "focus: the study area's shadow left out: at any strength it came too close to the lightest class drawn inside it"


def lift_markup(sheet_area, rect, color: str, opacity: float = LIFT_OPACITY) -> str:
    """A soft shadow of the study area, in vector: LIFT_STEPS copies of the outline, offset down and right and grown by up to LIFT_REACH_MM
    with round corners, each at the opacity that stacks to `opacity` where they all overlap. The edge fades over the reach the way a blur
    would, and a PDF stays all vector (no picture, no filter)."""
    import shapely
    from shapely import affinity
    dx, dy = LIFT_OFFSET_MM
    base = outline(affinity.translate(sheet_area, dx, dy))
    # an islet smaller than the shadow's own fade is all shadow and no land: Indonesia's outer islands were a trail of grey smudges on the sea
    parts = shapely.get_parts(base)
    base = shapely.union_all(parts[shapely.area(parts) >= LIFT_REACH_MM ** 2])
    if base.is_empty:
        return ""
    clip = shapely.box(rect.x0, rect.y0, rect.x1, rect.y1)
    try:                                          # 5.20.0: the shadow only outside the study area (inside it the data draws)
        clip = clip.difference(shapely.make_valid(sheet_area))
        # and not in its lakes, harbours and inlets, which the shadow filled with a grey that read as an area without data
        shut = gk.tidy_area(shapely.get_parts(sheet_area), LIFT_REACH_MM)
        clip = clip.difference(shapely.union_all([shapely.Polygon(p.exterior) for p in shapely.get_parts(shut)]))
    except shapely.errors.GEOSException:
        pass
    a = 1.0 - (1.0 - opacity) ** (1.0 / LIFT_STEPS)
    paths = []
    for i in range(LIFT_STEPS):
        g = base.buffer(LIFT_REACH_MM * (i + 0.5) / LIFT_STEPS, quad_segs=4).intersection(clip)
        d = "".join(_d(r) for r in _rings(g))
        if d:
            paths.append(f'<path d="{d}" fill="{color}" fill-opacity="{a:.4f}" fill-rule="evenodd" stroke="none"/>')
    return f'<g class="gm-focus-lift" data-focus="lift">{"".join(paths)}</g>' if paths else ""


def fill_lookup(plan, frame, to_sheet):
    """A function (x, y) -> the class fill colour under that sheet point (choropleth, grid and hexbin cells), or None."""
    import shapely
    t = plan.tokens
    polys, cols = [], []
    for l in plan.layers:
        if l.kind != "polygon" or l.cls is None or not l.colors or l.role not in ("choropleth", "grid", "hexbin") or not len(l.gdf):
            continue
        geoms, keep = to_sheet(l.gdf, frame, True)
        assigned = np.asarray(l.cls.assigned)
        if len(assigned) != len(l.gdf):
            continue
        for i in np.where(keep)[0]:
            g = geoms[i]
            if g is None or g.is_empty:
                continue
            ci = int(assigned[i])
            polys.append(g)
            cols.append(t["no_data"] if ci == -1 else l.colors[ci])
    if not polys:
        return lambda x, y: None
    tree = shapely.STRtree(polys)

    def at(x: float, y: float):
        hit = tree.query(shapely.Point(float(x), float(y)), predicate="intersects")
        return cols[int(hit[-1])] if len(hit) else None
    return at


def outside_color(tokens: dict) -> str:
    """The colour of a name outside the study area: the darkest step of the brand's neutral ramp that still reads at 3:1 on the land."""
    import colorlib as cl
    ground = tokens.get("land") or tokens["background"]
    for c in reversed(list(tokens.get("neutral_ramp") or [])):
        if 3.0 <= cl.contrast(c, ground) < cl.contrast(tokens["label"], ground):
            return c
    return tokens["label"]


def inside(sheet_area):
    """A function (x, y) -> bool: is this sheet point inside the study area (True everywhere when there is none)."""
    if sheet_area is None:
        return lambda x, y: True
    from shapely import Point
    from shapely.prepared import prep
    pa = prep(sheet_area.buffer(0.5))
    return lambda x, y: bool(pa.contains(Point(float(x), float(y))))
