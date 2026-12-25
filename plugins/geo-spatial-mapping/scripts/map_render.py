#!/usr/bin/env python3
"""Render a prepared map (map_plan.Plan) to one SVG in sheet millimetres (spec 6.1, 7.3, 10, 11.7, 11.8).

The SVG is the master. PNG and PDF are made from it by map_export. Every color is a declared brand token, every piece of text is
Inter (embedded as @font-face), and the file carries the brand stamps and the hidden accreditation in <metadata> only.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import brandlib as bl  # noqa: E402
import classify as cf  # noqa: E402
import confidentiality as cfd  # noqa: E402
import contextvars as _cv  # noqa: E402
import gmap_common as gc  # noqa: E402
import label_engine as le  # noqa: E402
import layout as lo  # noqa: E402
import legend as lg  # noqa: E402
import legend_draw as ld  # noqa: E402
import map_extras as mex  # noqa: E402
import geo_locale as gl  # noqa: E402
import map_plan as mp  # noqa: E402
import scalebar as sb  # noqa: E402
import svg_draw as sd  # noqa: E402
import textmeasure as tm  # noqa: E402
import text_lint  # noqa: E402
from label_engine import Rect  # noqa: E402

SIMPLIFY_MM = 0.04
MIN_FEATURE_MM = 0.05            # a polygon smaller than this on the sheet is a speck
PT = sd.PT
PROP_SIZE_STEP_MM = 0.05          # 0.24.0: a very large proportional layer is drawn one path per size step of this much
BANNER_H_MM = 6.0                  # the confidentiality banner's height across the top of the map frame
MIN_SYMBOL_MM = 0.8               # the smallest proportional symbol still has to be seen; above this size area stays proportional
OVERLAY_COVER_OK = 0.015          # overlays may sit over up to this share of the data cells; beyond it the map is reduced to make room (fit: shrink)
SHRINK_STEPS = (0.2, 0.4, 0.6, 0.8, 1.0)   # 1.13.0: the shares of an element's strip the fit's shrink step tries, smallest first
TITLE_COVER_MAX = 0.01          # 5.6.0 (Q-11): the title block may lie over at most this share of the data
TITLE_SHRINK_MIN = 0.8          # ...and the map gives up at most a fifth of its size to clear it
FIT_COVER_PCT = __import__("policy").default_of("extent.fit_cover_pct")   # 5.24.0: the standing default (policy.yaml); limits.py check holds data/limits.yaml's furniture_cover_max_pct to it;              # 1.3.0 (R1-FIT, owner's decision D2): fit auto and overlay let the elements together cover this much of the focus area
UNIFORM_HALO_WIDEN = 1.8         # 2.6.0 (V-06): names.ink uniform: the halo this much wider over a class the dark ink does not read on
AREA_FILL_COVER_PCT = 2.0        # 2.6.0 (V-05): with a region and an area-filling layer (choropleth, cells, raster): 2 percent of the region
# M16 (scale). A layer with more features than LARGE_LAYER is drawn in the compact forms: round point symbols as dots (one path for the
# outlines, one for the fills, per class), and the cells of a choropleth, hexbin or grid, or opaque lines, as one path per class. Smaller
# layers are drawn exactly as before. Above PAGE_SIMPLIFY_ABOVE features, polygons and lines are simplified to one pixel of the output dpi.
LARGE_LAYER = 5_000
PAGE_SIMPLIFY_ABOVE = 20_000
CELL_OUTLINE_FULL_MM = 1.0          # 0.23.0: hexbin and grid cells at least this wide on the sheet keep their full outline...
CELL_OUTLINE_NONE_MM = 0.6          # ...and below this they are drawn without one
CELL_EDGE_MAX_MM = 0.25 * mp.PT_MM    # 2.6.0 (H-08): an H3 cells layer's edge: at most a quarter point...
CELLS_OWN_EDGE_MM = 2.0          # 5.24.3 (i035.68): H3 cells narrower than this on the sheet take their edge in their own colour
EMPTY_TINT = 0.45                # 5.24.3 (i035.71): the empty class's tint, as a share of its outline's opacity
CELL_EDGE_SHARE = 0.06              # ...and at most 6 percent of a cell's printed width
DENSE_FEATURE_MM = 2.0              # 2.6.0 (V-08): a polygon layer whose median feature is under this on the page gets cell-sized edges
MERGE_ROLES = ("choropleth", "hexbin", "grid")       # cells that tile the map: features of one class never overlap, so one path draws the same


def output_dpi(plan) -> float:
    """The dpi the PNG is drawn at (the build's rule): export.dpi, else the template's default, else 300."""
    import map_plan as _mp
    return _mp.output_dpi(plan.spec, plan.tpl)


def _page_simplify(plan, l, frame) -> dict | None:
    """The simplification a large polygon or line layer gets on the page (M16), or None below PAGE_SIMPLIFY_ABOVE features."""
    if l.kind not in ("polygon", "line") or len(l.gdf) <= PAGE_SIMPLIFY_ABOVE:
        return None
    dpi = output_dpi(plan)
    return {"tol_mm": 25.4 / dpi, "dpi": dpi, "coverage": l.kind == "polygon" and l.role in MERGE_ROLES}


def _record_page_simplify(l, page: dict, rep: dict) -> None:
    """Say what the page simplification did, in the report, the layer's methods steps and its provenance."""
    tol = max(page["tol_mm"], SIMPLIFY_MM)
    before, after = int(page.get("vertices_before", 0)), int(page.get("vertices_after", 0))
    how = ("as a coverage, so shared edges stay shared" if page.get("method") == "coverage"
           else "feature by feature (Douglas-Peucker" + (", each polygon keeping its topology)" if l.kind == "polygon" else ")"))
    rec = {"features": int(len(l.gdf)), "tolerance_mm": round(tol, 4), "dpi": page["dpi"], "method": page.get("method"), "vertices_before": int(before),
           "vertices_after": int(after)}
    rep.setdefault("page_simplify", {})[l.id] = rec
    if page.get("method") == "none":
        step = (f"simplified for the page: {len(l.gdf):,} features are more than {PAGE_SIMPLIFY_ABOVE:,}, but every vertex of their outlines stands well clear of "
                f"the {tol:.3f} mm tolerance (one pixel at {page['dpi']:g} dpi), so there was nothing to simplify and they were drawn as they are ({after:,} vertices)")
    else:
        step = (f"simplified for the page: {len(l.gdf):,} features are more than {PAGE_SIMPLIFY_ABOVE:,}, so their outlines were simplified to {tol:.3f} mm on the "
                f"sheet (one pixel at {page['dpi']:g} dpi) {how}: {before:,} vertices drawn as {after:,}")
    if step not in l.transformations:
        l.transformations.append(step)
        l.notes.append(step)
    if isinstance(l.provenance, dict):
        l.provenance["page_simplify"] = rec


def _thin_points(mx, my, vis, cls_of, d_mm: float):
    """`thin: true` (M16): of the visible points of one class that fall in the same cell of half a symbol width, the first is drawn. -> mask."""
    cell = max(d_mm / 2.0, 1e-6)
    idx = np.flatnonzero(vis)
    if not len(idx):
        return vis.copy()
    gx = np.floor(mx[idx] / cell).astype(np.int64)
    gy = np.floor(my[idx] / cell).astype(np.int64)
    key = np.stack([np.asarray(cls_of)[idx].astype(np.int64), gx, gy], axis=1)
    _, first = np.unique(key, axis=0, return_index=True)
    out = np.zeros_like(vis)
    out[idx[np.sort(first)]] = True
    return out


@dataclass
class Rendered:
    svg: str
    report: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    filename_stem: str = ""
    title: str = ""
    alt_text: str = ""


def pack_suffix(plan) -> str:
    """1.4.0: outputs of a pack other than `default` carry its id in the stem, so a new pack never overwrites the default build's files."""
    st = getattr(plan, "style", None)
    return f"_{st.id}" if st is not None and not st.is_default else ""


def _role(name: str):
    """1.4.0 (R2-PACK): measure and draw a function's text in a style pack's `name` face (textmeasure.role); a no-op under `default`."""
    def wrap(fn):
        import functools as _ft

        @_ft.wraps(fn)
        def inner(*a, **k):
            with tm.role(name):
                return fn(*a, **k)
        return inner
    return wrap


def today() -> dt.date:
    fixed = os.environ.get("GMAP_FIXED_DATE")
    return dt.date.fromisoformat(fixed) if fixed else dt.date.today()


def f(fid, sev, msg, detail=None, layer=None):
    d = {"id": fid, "severity": sev, "message": msg, "detail": detail}
    if layer:
        d["layer"] = layer
    return d


# ---------------------------------------------------------------------------------------------------------------- geometry

def _clear_of_layers_above(plan, l, geoms, pts, frame):
    """5.25.7 (run 16, item 48.18): a name placed in place of the key ("Within 20 minutes") sat on the layer drawn over its area (the gap),
    so it named the wrong colour. Each anchor is moved to the part of its area no polygon layer drawn above it covers, when there is one."""
    import shapely
    try:
        ids = [x.id for x in plan.layers]
        above = [x for x in plan.layers[ids.index(l.id) + 1:] if getattr(x, "kind", None) == "polygon" and x.gdf is not None and len(x.gdf)
                 and x.role not in ("context", "hillshade", "raster", "contour")]
        if not above:
            return pts
        cover = shapely.union_all([g for x in above for g in to_sheet(x.gdf, frame, True)[0] if g is not None])
        out = np.array(pts, dtype=object, copy=True)
        for k, g in enumerate(geoms):
            if g is None or not shapely.intersects(pts[k], cover):
                continue
            rest = shapely.difference(g, cover)
            if rest is None or rest.is_empty:
                continue
            parts = list(shapely.get_parts(rest))
            big = max(parts, key=lambda p_: p_.area)
            from shapely.ops import polylabel
            out[k] = polylabel(big, tolerance=max(big.length / 400.0, 0.05)) if big.geom_type == "Polygon" else shapely.point_on_surface(big)
        return out
    except Exception:  # noqa: BLE001 - the plain anchor stands
        return pts

def finite_only(geoms):
    """5.25.9 (run 17, item 50, issue at): a layer reprojected far outside its projection's zone (Arctic data in UTM 33N) holds infinite
    coordinates, and the simplifier stopped the build with "Non-finite envelope". Those geometries are empty here: off the sheet, not drawn."""
    import shapely
    geoms = np.asarray(geoms, dtype=object)
    try:
        coords, idx = shapely.get_coordinates(geoms, return_index=True)
    except Exception:  # noqa: BLE001 - nothing to read: as given
        return geoms
    if not len(coords) or np.isfinite(coords).all():
        return geoms
    bad = np.unique(idx[~np.isfinite(coords).all(axis=1)])
    out = geoms.copy()
    empty = shapely.from_wkt("GEOMETRYCOLLECTION EMPTY")
    for i in bad:
        out[int(i)] = empty
    return out


def to_sheet(gdf_or_geoms, frame: lo.Frame, polygon: bool, pad_frac: float = 0.02, page: dict | None = None):
    """Clip to the visible area (plus a little), simplify to the sheet resolution, and move into sheet millimetres.

    `page` (a large layer, M16): {"tol_mm": one output pixel, "coverage": bool} simplifies to that tolerance instead of SIMPLIFY_MM. Polygons
    that tile the map (choropleth, hexbin, grid cells) are simplified as a coverage, so a shared edge is simplified once and stays shared;
    other polygons and lines feature by feature (Douglas-Peucker; polygons keep their topology). The method used is written back into `page`."""
    import shapely
    geoms = np.asarray(gdf_or_geoms.geometry.values if hasattr(gdf_or_geoms, "geometry") else gdf_or_geoms, dtype=object)
    x0, y0, x1, y1 = frame.visible
    px, py = (x1 - x0) * pad_frac, (y1 - y0) * pad_frac
    geoms = finite_only(geoms)
    clipped = shapely.clip_by_rect(geoms, x0 - px, y0 - py, x1 + px, y1 + py)
    tol = (max(page["tol_mm"], SIMPLIFY_MM) if page else SIMPLIFY_MM) / frame.scale
    keep = ~shapely.is_empty(clipped)
    simp = np.empty(len(clipped), dtype=object)
    simp[:] = None
    if keep.any():
        done = False
        if page and polygon and page.get("coverage") and hasattr(shapely, "coverage_simplify"):
            if _min_vertex_area(clipped[keep]) >= 4 * tol * tol:
                # no vertex makes a triangle with its neighbours anywhere near the tolerance's area, so the coverage simplifier (which
                # removes the smallest such triangles first, while they are under tolerance squared) would remove nothing; it costs 11 s
                # on 100,000 cells to find that out. The cells get the small per-feature simplification every layer gets.
                page["method"] = "none"
                tol = SIMPLIFY_MM / frame.scale
            else:
                try:
                    simp[keep] = shapely.coverage_simplify(clipped[keep], tol, simplify_boundary=True)
                    page["method"] = "coverage"
                    done = True
                except Exception:  # noqa: BLE001 - not a clean coverage (a collection, an overlap GEOS refuses): simplify feature by feature
                    done = False
        if not done:
            simp[keep] = shapely.simplify(clipped[keep], tol, preserve_topology=True) if polygon else shapely.simplify(clipped[keep], tol)
            if page and page.get("method") != "none":
                page["method"] = "feature"
        if page:
            page["vertices_before"] = int(shapely.get_num_coordinates(clipped[keep]).sum())
            page["vertices_after"] = int(shapely.get_num_coordinates(simp[keep]).sum())
    keep = keep & ~shapely.is_empty(np.where(keep, simp, shapely.Geometry("POINT EMPTY") if False else clipped))
    out = np.empty(len(simp), dtype=object)
    out[:] = None
    idx = np.where(keep)[0]
    if len(idx):
        out[idx] = shapely.transform(simp[idx], lambda c: np.column_stack(frame.to_mm(c[:, 0], c[:, 1])))
    return out, keep


def _min_vertex_area(geoms) -> float:
    """The smallest area of the triangle any polygon ring vertex makes with its two neighbours (the measure the coverage simplifier ranks
    vertices by), over all rings of `geoms`; infinity when there is no ring."""
    import shapely
    parts = shapely.get_parts(np.asarray(geoms, dtype=object))
    parts = parts[shapely.get_type_id(parts) == 3]
    if not len(parts):
        return float("inf")
    rings = shapely.get_rings(parts)
    xy, idx = shapely.get_coordinates(rings, return_index=True)
    if len(xy) < 4:
        return float("inf")
    counts = np.bincount(idx, minlength=len(rings))
    starts = np.r_[0, np.cumsum(counts)[:-1]]
    ends = starts + counts                                   # exclusive; the last coordinate repeats the first
    ok = counts >= 4
    real = np.ones(len(xy), dtype=bool)
    real[(ends - 1)[ok]] = False                             # the closing repeat is not a vertex of its own
    real[np.repeat(~ok, counts)] = False
    prev = np.arange(len(xy)) - 1
    prev[starts[ok]] = (ends - 2)[ok]                        # the first vertex's neighbour before it is the ring's last real vertex
    nxt = np.minimum(np.arange(len(xy)) + 1, len(xy) - 1)
    i = np.flatnonzero(real)
    if not len(i):
        return float("inf")
    a, b, c = xy[prev[i]], xy[i], xy[nxt[i]]
    cross = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    return float(np.abs(cross).min() / 2.0)


def _polygons_overlap(geoms, l, rep) -> bool:
    """1.0.0 (TODO M16): whether any two features of a large `polygons` layer overlap (buffers and wedges do; parcels and footprints usually
    do not). Without overlaps the layer is drawn as one path per class like a choropleth (one path draws the same); with them, one per feature."""
    import shapely
    g = np.asarray(geoms)
    tree = shapely.STRtree(g)
    a, b = tree.query(g, predicate="overlaps")
    over = bool((a != b).any())
    rep.setdefault("notes", []).append(f"layer '{l.id}': {len(g):,} polygons " + ("overlap, so each is drawn as its own path" if over else
                                       "do not overlap, so each class is drawn as one path"))
    return over


NAME_LINE_VERTICES_MAX = 250_000   # 1.0.0: above this many line vertices names are not tested against the lines (the test would cost more than it gives)


def hoods_drawn(plan, den: float, cfg: dict) -> bool:
    """Whether neighbourhood names may be drawn on this map (names.neighbourhoods, the scale, and a file kept for the window)."""
    import hoods
    want = (plan.spec.get("names") or {}).get("neighbourhoods", "auto")
    if want is False or str(want).lower() in ("off", "false", "none") or cfg.get("places") == "none":
        return False
    if str(want).lower() == "auto" and den > hoods.MAX_DEN:
        return False
    try:
        return hoods.find(mp._wgs84_extent(plan)) is not None
    except Exception:  # noqa: BLE001
        return False


def neighbourhood_names(plan, frame, den: float, cfg: dict, taken: list, out: list, map_rect, floor: float, pt: float) -> dict:
    """5.12.0 (B5): names.neighbourhoods auto (the default) at 1:300,000 and larger, from the file hoods.py kept for the window. -> stats."""
    import hoods
    import label_engine as le
    want = (plan.spec.get("names") or {}).get("neighbourhoods", "auto")
    if want is False or str(want).lower() in ("off", "false", "none") or cfg.get("places") == "none":
        return {"on": False}
    if str(want).lower() == "auto" and den > hoods.MAX_DEN:
        return {"on": False, "why": f"1:{den:,.0f} is smaller than 1:{hoods.MAX_DEN:,}"}
    try:
        win = mp._wgs84_extent(plan)
        kept = hoods.find(win)
    except Exception:  # noqa: BLE001
        kept = None
    if kept is None:
        plan.notes.append("names: no neighbourhood names are kept for this window; ground_detail.py prepare --spec (or hoods.py prepare "
                          "--bbox=W,S,E,N) reads them once from Overture, then the build draws them")
        return {"on": True, "kept": False}
    import geopandas as gpd
    g = gpd.read_parquet(kept)
    levels = ("macrohood",) if den > hoods.FINE_DEN else ("macrohood", "neighborhood")
    g = g[g["subtype"].isin(levels)]
    if not len(g):
        return {"on": True, "kept": True, "placed": 0}
    g = g.to_crs(plan.crs)
    mx, my = frame.to_mm(g.geometry.x.to_numpy(), g.geometry.y.to_numpy())
    t = plan.tokens
    col, _w = admin_label_color(t)
    # 5.25.11 (run 17, item 51 issue bl): suburb names were 6 pt at about 2.4:1 over the city's tint (READ-1). They are at least HOOD_MIN_PT
    # and reach 4.5:1 on the darker of the land and the page; the halo keeps them off the streets
    col = hood_ink(t, col)
    size = hood_size(floor, pt)
    track = size * PT * 0.08
    strong = _strong_class_lines(plan, frame)
    inside = _subject_area_mm(plan, frame)              # only the neighbourhoods of the place the map is about, not its neighbours'
    cands = [le.Candidate(mp.upper_name(str(n)), "area", float(x), float(y), (2.0 if s == "macrohood" else 1.0) + float(p or 0) / 1e7,
                          avail_w=1e3, tracking=track, style={"tier": "hood"})
             for n, s, x, y, p in zip(g["name"], g["subtype"], mx, my, g["population"] if "population" in g.columns else [0] * len(g))
             if map_rect.x0 < x < map_rect.x1 and map_rect.y0 < y < map_rect.y1 and (inside is None or inside(x, y))]
    if cfg.get("exclude"):                                # 5.27.0 (first pass 2-22): names.exclude is names never drawn, a neighbourhood's too
        cands = [c for c in cands if not mp.name_excluded(str(c.text), cfg["exclude"])]
    cands = one_per_stem(cands)
    # 5.25.14 (run 21, item 61): a neighbourhood the place names already name ("Kanyama" the village, "KANYAMA" the area, 16 mm apart) is
    # named once, by the place name drawn first
    import html as _html
    import re as _re
    said = {_html.unescape(m_).casefold() for o in out if 'data-name="place"' in o for m_ in _re.findall(r">([^<>]+)</text>", o)}
    cands = [c for c in cands if str(c.text).casefold() not in said]
    # a quiet layer of names: at most one per HOOD_CELL_MM square of the subject, with room round each (a city of names is a texture)
    cap = max(4, int(_area_mm2(plan, frame, map_rect) / (HOOD_CELL_MM ** 2)))
    room = [r.grown(HOOD_GAP_MM) for r in taken]
    res = le.place(cands, map_rect, room, size, 500, floor, avoid=strong)
    kept_ = []
    for p in res.placed:                              # names keep a little room from each other too, the strongest first
        if not any(p.rect.grown(HOOD_GAP_MM * 2).hits(q.rect) for q in kept_):
            kept_.append(p)
    res.placed = kept_[:cap]
    ground = t["land"] if plan.basemap else t["background"]
    for p in res.placed:
        out.append(sd.text(p.x, p.y, p.text, size, col, weight=500, anchor=p.anchor, halo=ground, halo_w=max(0.3, size * PT * 0.2), tracking=track,
                           extra=' data-name="neighbourhood" data-tier="hood"'))
        taken.append(p.rect.grown(le.PAD_MM))
    if res.placed:
        try:
            ent = mp.library_entry(hoods.ENTRY)
            plan._name_entries = list(getattr(plan, "_name_entries", None) or []) + [ent]
        except Exception:  # noqa: BLE001
            pass
    return {"on": True, "kept": True, "candidates": len(cands), "placed": len(res.placed), "levels": list(levels)}


HOOD_WORDS = {"subzone", "zone", "planning", "area", "district", "ward", "quarter", "neighbourhood", "neighborhood", "precinct", "estate"}


def hood_stem(text) -> str:
    """5.25.11 (run 18, issue 53-17): a neighbourhood's name without the words for its kind: "Bayfront Subzone" and "Bayfront" are one place."""
    words = name_key(text).split()
    while len(words) > 1 and words[-1] in HOOD_WORDS:
        words.pop()
    return " ".join(words)


def one_per_stem(cands: list) -> list:
    """5.25.11 (run 18, issue 53-17): Overture keeps a city's subzones and its neighbourhoods as rows of their own, so one place came back
    two or three times ("Bayfront Subzone" over "Bayfront", two "Cecil"). One name a stem: the strongest candidate's place, written
    with the shortest of the names ("BAYFRONT")."""
    best: dict = {}
    short: dict = {}
    for c in cands:
        k = hood_stem(c.text)
        if k not in best or c.priority > best[k].priority:
            best[k] = c
        if k not in short or len(c.text) < len(short[k]):
            short[k] = c.text
    out = []
    for k, c in best.items():
        c.text = short[k]
        out.append(c)
    return out


def hood_ink(t: dict, start: str) -> str:
    """5.25.11 (run 17 bl, run 18 54-9): the neighbourhood names' colour: the lightest of the brand's neutrals (from the admin colour toward
    the label ink) that reads at HOOD_MIN_CONTRAST on the darker of the land and the page. Only declared tokens (MAP-BRAND-001): a colour
    pushed darker by arithmetic was a colour the brand does not have."""
    import colorlib as _cl
    grounds = [c for c in (t.get("land"), t.get("background")) if c]
    dark = min(grounds, key=_cl.luminance) if grounds else t["background"]
    cands = [start] + [c for c in (t.get("neutral_ramp") or []) if isinstance(c, str)] + [t["label"]]
    ok = [c for c in cands if _cl.contrast(c, dark) >= HOOD_MIN_CONTRAST]
    return max(ok, key=_cl.luminance) if ok else t["label"]


def hood_size(floor: float, pt: float) -> float:
    return max(floor, pt - 1.0, HOOD_MIN_PT)


def place_size_over_hoods(size: float, hoods_on: bool) -> float:
    """5.25.11 (run 18, issue 54-9): a town's or a village's name was drawn smaller than the neighbourhood names inside it (Whistler under
    Nordic and Whistler Creekside). Where neighbourhood names are drawn, a place name is at least PLACE_OVER_HOOD_PT above them."""
    return max(size, HOOD_MIN_PT + PLACE_OVER_HOOD_PT) if hoods_on else size


HOOD_MIN_PT = 7.0         # 5.25.11 (bl): a neighbourhood name is never smaller than this
PLACE_OVER_HOOD_PT = 1.0  # 5.25.11 (54-9): a place name stands this much larger than the neighbourhood names
HOOD_MIN_CONTRAST = 4.5   # ...and reads at this contrast on the ground
HOOD_CELL_MM = 22.0       # 5.12.0 (B5): at most one neighbourhood name per this square of the subject...
HOOD_GAP_MM = 2.5         # ...and this much room between a name and anything else on the map


def _subject_shape(plan):
    """The area the map is about in its CRS: the region's shape, else the hull of the subject layers' data."""
    import shapely
    reg = getattr(plan, "region", None)
    if reg is not None and getattr(reg, "geometry", None) is not None:
        import geopandas as gpd
        return gpd.GeoSeries([reg.geometry], crs="EPSG:4326").to_crs(plan.crs).iloc[0]
    geoms = [g for l in plan.layers if l.role not in ("context", "raster", "hillshade", "labels") and getattr(l, "gdf", None) is not None
             and len(l.gdf) for g in [shapely.convex_hull(shapely.union_all(l.gdf.geometry.values[:20000]))]]
    return shapely.union_all(geoms) if geoms else None


def _subject_area_mm(plan, frame):
    import shapely
    s = _subject_shape(plan)
    if s is None or s.is_empty:
        return None
    sm = shapely.transform(s, lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1])))
    shapely.prepare(sm)
    return lambda x, y: bool(sm.contains(shapely.Point(x, y)))


def _area_mm2(plan, frame, map_rect) -> float:
    import shapely
    s = _subject_shape(plan)
    if s is None or s.is_empty:
        return map_rect.w * map_rect.h
    sm = shapely.transform(s, lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1])))
    return float(sm.intersection(shapely.box(map_rect.x0, map_rect.y0, map_rect.x1, map_rect.y1)).area)


def _strong_class_lines(plan, frame):
    """5.12.0 (B5): a test `r -> bool` for the class the message names (map_plan.named_class_emphasis), so a neighbourhood name keeps off it.
    5.25.14 (run 21, issue 63-10): with no class named, the top class of a classed line layer (Mount Pleasant and Oakridge were written over
    Vancouver's two busiest corridors, READ-3 2)."""
    import shapely
    geoms = []
    named = any((getattr(l, "symbol", None) or {}).get("_named_class") is not None for l in plan.layers)
    for l in plan.layers:
        if l.kind != "line" or l.cls is None or len(l.cls.assigned) != len(l.gdf) or not len(l.gdf):
            continue
        ci = (getattr(l, "symbol", None) or {}).get("_named_class")
        if ci is None and not named:
            a = np.asarray(l.cls.assigned)
            ci = int(a[a >= 0].max()) if (a >= 0).any() else None
        if ci is None:
            continue
        sel = l.gdf.geometry.to_numpy()[np.asarray(l.cls.assigned) == ci]
        geoms.extend(shapely.transform(sel, lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1]))))
    if not geoms:
        return None
    tree = shapely.STRtree(geoms)
    return lambda r: len(tree.query(shapely.box(r.x0, r.y0, r.x1, r.y1), predicate="intersects")) > 0


ORIGIN_MARKS_MAX = 5      # 5.25.6: a travel-time map from up to this many origins rings each


def isochrone_origin_marks(plan) -> list[dict]:
    """Ring marks for the origins of a travel-time layer: a file layer with the isochrone tool's record beside it (<stem>.isochrone.json),
    from at most ORIGIN_MARKS_MAX origins, each named by the layer's origin column where it has one."""
    import json
    items: list[dict] = []
    for l in getattr(plan, "layers", []) or []:
        src = (getattr(l, "spec", None) or {}).get("source") or {}
        if l.kind != "polygon" or str(src.get("type") or "") != "file" or not src.get("path"):
            continue
        try:
            p = Path(src["path"])
            p = p if p.is_absolute() else Path(plan.spec_path).parent / p
            rec = p.with_name(p.stem + ".isochrone.json")
            if not rec.is_file():
                continue
            origins = json.loads(rec.read_text(encoding="utf-8")).get("origins") or []
        except Exception:  # noqa: BLE001
            continue
        if not origins or len(origins) > ORIGIN_MARKS_MAX:
            continue
        names = {}
        if "origin" in l.gdf.columns:
            names = {str(v): str(v) for v in l.gdf["origin"].dropna().astype(str)}
        for o in origins:
            try:
                lon, lat = float(o["lon"]), float(o["lat"])
            except (KeyError, TypeError, ValueError):
                continue
            nm = str(o.get("name") or names.get(str(o.get("id"))) or (next(iter(names)) if len(names) == 1 else "") or "")
            items.append({"type": "ring", "at": [lon, lat], "radius_mm": 2.5, **({"label": nm} if nm and not nm.startswith("origin ") else {})})
        if items:
            break
    return items


def _said_in(name: str, message: str) -> bool:
    """5.25.6: the message names this place, as a whole word, in any case or accent."""
    import unicodedata
    def fold(x):
        return "".join(ch for ch in unicodedata.normalize("NFKD", str(x)) if not unicodedata.combining(ch)).lower()
    return bool(name) and re.search(r"\b" + re.escape(fold(name)) + r"\b", fold(message)) is not None


def data_line_hit(plan, frame: lo.Frame):
    """A test `r -> bool`: does the label box r cross one of the map's own line layers (not the context pack, not contours)? None when there is
    no such line, or too many vertices to test. Place and state names use it so a town name does not sit on a fibre route or a transit line."""
    import shapely
    geoms = []
    n = 0
    for l in plan.layers:
        if l.kind != "line" or l.role in ("context", "contour") or getattr(l, "gdf", None) is None or not len(l.gdf):
            continue
        if str((getattr(l, "spec", None) or {}).get("emphasis") or getattr(l, "emphasis", "") or "") == "background":
            continue                                      # 5.25.6 (run 14 item 38): background lines are ground; Paris was kept off them
        g = l.gdf.geometry.to_numpy()
        n += int(shapely.get_num_coordinates(g).sum())
        if n > NAME_LINE_VERTICES_MAX:
            return None
        geoms.extend(shapely.transform(g, lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1]))))
    if not geoms:
        return None
    tree = shapely.STRtree(geoms)

    def hit(r) -> bool:
        return len(tree.query(shapely.box(r.x0, r.y0, r.x1, r.y1), predicate="intersects")) > 0
    return hit


def sheet_points(gdf, frame: lo.Frame):
    xy = np.column_stack([gdf.geometry.x.to_numpy(), gdf.geometry.y.to_numpy()])
    mx, my = frame.to_mm(xy[:, 0], xy[:, 1])
    vis = (mx >= frame.rect.x0) & (mx <= frame.rect.x1) & (my >= frame.rect.y0) & (my <= frame.rect.y1)
    return mx, my, vis


def raster_led(plan) -> str | None:
    """The id of a raster layer (not the hillshade, not contours) that covers at least RASTER_LED_SHARE of the map's extent, or None. Such a map
    is picture-led: its vector layers are annotation for the fit and the cover checks unless one says `fit: true` (1.19.0)."""
    ext = getattr(plan, "extent", None)
    if not ext:
        return None
    ew, eh = float(ext[2] - ext[0]), float(ext[3] - ext[1])
    if ew <= 0 or eh <= 0:
        return None
    for l in plan.layers:
        if l.kind != "raster" or l.role in ("hillshade", "contour") or l.gdf is None or not len(l.gdf):
            continue
        try:
            b = [float(v) for v in l.gdf.total_bounds]
        except Exception:  # noqa: BLE001
            continue
        iw, ih = max(0.0, min(b[2], ext[2]) - max(b[0], ext[0])), max(0.0, min(b[3], ext[3]) - max(b[1], ext[1]))
        if iw * ih >= RASTER_LED_SHARE * ew * eh:
            return l.id
    return None


RASTER_LED_SHARE = 0.9
CLAMP_MAX_ZOOM = 1.15          # 1.21.0: the fit zooms in at most this much to keep the frame on a raster's data (more is left to MAP-CART-040)
SHORT_EDGE_MM = 0.5            # 1.21.0: a raster or a filled layer that stops this far inside the frame shows its end as a strip or a line
CLIP_LINE_PARTS = 3            # 1.21.0: this many separate parts of a layer stopping on one straight line is a clip, not a shape
INF = float("inf")


def _lims(lim) -> tuple:
    return (lim[0] if lim[0] is not None else -INF, lim[1] if lim[1] is not None else -INF,
            lim[2] if lim[2] is not None else INF, lim[3] if lim[3] is not None else INF)


def onto_data(fr: "lo.Frame", lim, zoom: bool = True) -> "lo.Frame":
    """1.21.0: the frame moved, and if it must be zoomed in a little (CLAMP_MAX_ZOOM at most), so its window stays on the data of the
    rasters that fill the map (plan.raster_limits). Moving comes first; a window wider than the data is zoomed only as far as it must be."""
    if not lim:
        return fr
    L0, L1, L2, L3 = _lims(lim)
    x0, y0, x1, y1 = fr.visible
    k = 1.0
    if zoom:
        if L2 - L0 < x1 - x0:
            k = max(k, (x1 - x0) / (L2 - L0))
        if L3 - L1 < y1 - y0:
            k = max(k, (y1 - y0) / (L3 - L1))
        if k > CLAMP_MAX_ZOOM:
            k = 1.0
    out = lo.Frame(fr.rect, fr.scale * k, fr.cx, fr.cy, fr.inner)
    x0, y0, x1, y1 = out.visible

    def shift(a0, a1, l0, l1):
        if a0 < l0 and a1 > l1:
            return ((l0 - a0) + (l1 - a1)) / 2
        if a0 < l0:
            return l0 - a0
        if a1 > l1:
            return l1 - a1
        return 0.0
    dx, dy = shift(x0, x1, L0, L2), shift(y0, y1, L1, L3)
    if not dx and not dy and k == 1.0:
        return fr
    return lo.Frame(out.rect, out.scale, out.cx + dx, out.cy + dy, out.inner)


def room_on_data(fr: "lo.Frame", room: tuple, lim) -> tuple:
    """The pan room (dx_min, dx_max, dy_min, dy_max mm) cut to the moves that keep the window on the rasters' data; never excludes no move."""
    if not lim:
        return room
    L0, L1, L2, L3 = _lims(lim)
    x0, y0, x1, y1 = fr.visible
    s = fr.scale
    dx_lo, dx_hi = (x1 - L2) * s, (x0 - L0) * s
    dy_lo, dy_hi = (L1 - y0) * s, (L3 - y1) * s
    return (min(0.0, max(room[0], dx_lo)), max(0.0, min(room[1], dx_hi)), min(0.0, max(room[2], dy_lo)), max(0.0, min(room[3], dy_hi)))


SIDES = ("left", "bottom", "right", "top")




def visible_counts(plan, rep: dict) -> None:
    """3.4.0: `legend: {counts: visible}` on a point (or any) layer adds the number of its features inside the map's extent to its legend
    row ("Drinking fountains (26)"), so a count written on the map follows the window; with `extent.fit: overlay` the extent is the window
    drawn. The counts go to the report as legend_counts."""
    try:
        from shapely.geometry import box
        win = box(*[float(v) for v in plan.extent])
    except Exception:  # noqa: BLE001
        return
    for l in plan.layers:
        lg_ = l.spec.get("legend") if isinstance(l.spec.get("legend"), dict) else {}
        if lg_.get("counts") != "visible" or not l.legend_block or l.gdf is None or not len(l.gdf):
            continue
        try:
            n = int(l.gdf.geometry.intersects(win).sum())
        except Exception:  # noqa: BLE001
            continue
        items = l.legend_block.get("items") or []
        if len(items) == 1:
            it = items[0]
            if not str(it.get("label", "")).endswith(f"({n:,})"):
                it["label"] = f"{it.get('label') or l.title} ({n:,})"
        elif l.legend_block.get("kind") != "points" and not l.legend_block.get("title", "").endswith(")"):
            l.legend_block["title"] = f"{l.legend_block.get('title') or l.title} ({n:,})"
        rep.setdefault("legend_counts", {})[l.id] = n



POINT_KEY_MIN_MM = 1.6         # 3.4.0: the smallest point swatch in a key on paper
POINT_KEY_MIN_SLIDE_MM = 2.2   # ... on a slide or social frame, read from further away


def point_key_min(plan) -> float:
    name = str(getattr(plan, "tpl_name", "") or "")
    return POINT_KEY_MIN_SLIDE_MM if ("slide" in name or "social" in name) else POINT_KEY_MIN_MM


def window_lonlat(plan, rep: dict, visible) -> list[dict]:
    """3.4.0: the window the map draws, in lon/lat (W, S, E, N) and km², in the report as map_window.lonlat and
    .area_km2, so data, counts and captions can follow the frame; MAP-SPEC-013 (INFO) when a bbox extent was drawn more than 5% larger or
    smaller than asked (the corner-clearing fit moves and zooms the map)."""
    try:
        import pyproj
        import shapely
        from shapely.geometry import box
        g = shapely.segmentize(box(*[float(v) for v in visible]), max(float(visible[2]) - float(visible[0]), float(visible[3]) - float(visible[1])) / 20)
        tr = pyproj.Transformer.from_crs(plan.crs, "EPSG:4326", always_xy=True)
        ll = shapely.transform(g, lambda c: __import__("numpy").column_stack(tr.transform(c[:, 0], c[:, 1])))
        w, s_, e, n = (round(float(v), 5) for v in ll.bounds)
        geod = pyproj.Geod(ellps="WGS84")
        area = abs(geod.geometry_area_perimeter(ll)[0]) / 1e6
    except Exception:  # noqa: BLE001 - a CRS pyproj cannot invert: the window stays in the map's own CRS
        return []
    rep["map_window"]["lonlat"] = [w, s_, e, n]
    rep["map_window"]["area_km2"] = round(area, 2)
    ext = (plan.spec.get("extent") or {}) if isinstance(plan.spec.get("extent"), dict) else {}
    if ext.get("mode") == "bbox" and ext.get("bbox"):
        try:
            b = [float(v) for v in ext["bbox"]]
            import pyproj as _p
            from shapely.geometry import box as _box
            asked = abs(_p.Geod(ellps="WGS84").geometry_area_perimeter(_box(*b))[0]) / 1e6
        except Exception:  # noqa: BLE001
            return []
        if asked and abs(area / asked - 1) > 0.05:
            # 5.27.0 (first pass 7-29, 36-43): the remedy named was a standing default, which `set` refuses and the build puts back
            keep = ("extent.fit_data=false" if any("framed on the data" in str(x) for x in plan.notes) else 'extent.fit=overlay --asked "<the person\'s words>"')
            return [{"id": "MAP-SPEC-013", "severity": "INFO", "message": f"extent bbox {', '.join(f'{v:g}' for v in b)} ({asked:.1f} km²) is drawn as "
                     f"{w:g}, {s_:g}, {e:g}, {n:g} ({area:.1f} km², {area / asked:.0%} of it): counts and captions written for the bbox may not "
                     f"match the sheet; the report's map_window.lonlat is the window drawn (gmap.py set {keep} keeps the bbox)",
                     "detail": {"asked": b, "drawn": [w, s_, e, n]}}]
    return []


def coverage_findings(plan, frame: "lo.Frame") -> list[dict]:
    """1.21.0 (and the strip down the right edge):
    MAP-CART-040 a relief or a raster that fills the map stops inside the frame (its data ends; the ground shows as a strip);
    MAP-CART-041 a filled layer stops on a straight line inside the frame, several of its parts on the same line (it was made for a smaller window)."""
    out = []
    vx0, vy0, vx1, vy1 = frame.visible
    s = frame.scale
    pics = [(b.get("layer_id") or "relief", "relief", b["image"]) for b in plan.basemap if b.get("kind") == "hillshade" and b.get("image")]
    pics += [(l.id, "raster", (l.raster or {}).get("image")) for l in plan.layers if l.kind == "raster" and (l.raster or {}).get("image")]
    for lid, what, im in pics:
        lim = im.get("limits")
        if not lim or im.get("partial"):
            continue
        short = []
        for side, v, edge, sign in (("left", lim[0], vx0, 1), ("bottom", lim[1], vy0, 1), ("right", lim[2], vx1, -1), ("top", lim[3], vy1, -1)):
            if v is not None and (v - edge) * sign * s > SHORT_EDGE_MM:
                short.append((side, (v - edge) * sign * s))
        if short:
            where = ", ".join(f"{mm:.1f} mm inside the {side} edge" for side, mm in short)
            try:                                         # 5.22.0 (run day 3, item 9): the window to fetch for, in lon/lat
                import map_raster as _mrs
                env = ", ".join(f"{v:.4f}" for v in _mrs.window_wgs84(plan, (vx0, vy0, vx1, vy1)))
            except Exception:  # noqa: BLE001
                env = None
            out.append(f("MAP-CART-040", "WARN", f"the {what} '{lid}' ends {where} of the frame: its data stops there and the ground shows as a strip "
                                                 f"along the map. Read a {'DEM' if what == 'relief' else 'raster'} that covers the whole frame (fetch it for a wider "
                                                 "window" + (f": the frame's lon/lat envelope is {env}" if env else "") + "), or narrow the extent",
                         {"sides": {k: round(v, 1) for k, v in short}, **({"envelope": env} if env else {})}, lid))
    # 5.22.0 (run day 8, item 24): a DEM with a straight-edged gap inside the frame (a mosaic with a tile missing) read from its own valid cells
    import dem_coverage as dcv
    out += dcv.frame_findings([(lid, what, im) for lid, what, im in pics if what == "relief"], frame.visible, {x.get("layer") for x in out})
    import shapely
    tol = 0.05 / s                                       # a twentieth of a millimetre on the sheet
    for l in plan.layers:
        if l.kind != "polygon" or l.role in ("context", "labels") or l.gdf is None or not len(l.gdf):
            continue
        g = l.gdf.geometry
        g = g[~g.isna() & ~g.is_empty]
        if not len(g):
            continue
        parts = shapely.get_parts(g.values)
        bx0, by0, bx1, by1 = (float(v) for v in shapely.total_bounds(parts))
        for side, axis, line, edge, sign in (("left", 0, bx0, vx0, 1), ("right", 0, bx1, vx1, -1), ("bottom", 1, by0, vy0, 1), ("top", 1, by1, vy1, -1)):
            inside_mm = (line - edge) * sign * s
            if inside_mm <= 1.0:
                continue                                 # the layer reaches the frame (or past it): the frame clips it, as it should
            n, length, mids = 0, 0.0, []
            for p in parts:
                ring = np.asarray(shapely.get_coordinates(shapely.get_exterior_ring(p)))
                if len(ring) < 2:
                    continue
                c = ring[:, axis]
                on = np.abs(c - line) <= tol
                seg = on[:-1] & on[1:]
                if seg.any():
                    d = np.abs(np.diff(ring[:, 1 - axis]))[seg].sum()
                    if d * s >= 0.5:
                        n += 1
                        length += float(d)
                        mids += [tuple((ring[i] + ring[i + 1]) / 2) for i in np.flatnonzero(seg)[:20]]
            span = (vy1 - vy0) if axis == 0 else (vx1 - vx0)
            if n >= CLIP_LINE_PARTS and length >= 0.1 * span:
                import border_lines                      # 5.22.0 (run day 4, items 10 and 11): Colorado's straight state line is the state line
                if border_lines.on_border(plan.crs, mids, getattr(getattr(plan, "region", None), "geometry", None)):
                    continue
                out.append(f("MAP-CART-041", "WARN", f"layer '{l.id}' stops on a straight line {inside_mm:.1f} mm inside the frame's {side} edge ({n} of its parts end "
                                                     f"on it, {length * s:.0f} mm in all): it looks cut to a smaller window than the map's. Make it for the whole "
                                                     "frame, or crop the map to it (extent.crop)", {"side": side, "inside_mm": round(inside_mm, 1), "parts": n}, l.id))
    return out


def explode_points(gdf):
    """MultiPoints become one row per point. Returns (gdf, src): `src[i]` is the row of the original frame that exploded row `i` came from, so
    anything assigned per original row (a class, a value) can be carried to every part instead of falling to no-data (P0-12)."""
    src = np.arange(len(gdf))
    if (gdf.geometry.geom_type == "MultiPoint").any():
        g = gdf.copy()
        g["_gm_src"] = src
        g = g.explode(index_parts=False)
        src = g["_gm_src"].to_numpy()
        gdf = g.drop(columns=["_gm_src"])
    return gdf, src


# ---------------------------------------------------------------------------------------------------------------- layers
def draw_layers(plan: mp.Plan, frame: lo.Frame, rep: dict) -> tuple[list[str], list[Rect]]:
    """Returns the SVG groups and the rectangles of point symbols (label obstacles)."""
    t = plan.tokens
    parts: list[str] = []
    obstacles: list[Rect] = []
    sparse: list[Rect] = []
    by_layer: dict = {}
    import map_focus
    fcfg = map_focus.config(plan.spec, getattr(plan, "look", "classic"))
    farea = map_focus.study_area(plan, fcfg)
    fsheet = map_focus.to_sheet_geom(farea, frame, fcfg["reach_mm"]) if farea is not None else None
    plan.focus_sheet = fsheet                          # draw_names fades the names outside it
    focus_done = fsheet is None
    for l in mp.draw_order(plan.layers):
        if not focus_done and l.role not in ("context", "contour") and l.kind != "raster":
            # 0.18.0: the neighbours fade back (the frame with the study area cut out, in the page colour), then the study area's soft shadow
            parts.append(map_focus.mask_markup(fsheet, frame.rect, t["land"]))
            lift = map_focus.lift_on(fcfg, farea, plan)
            if lift:
                import colorlib
                shadow = min((t["label"], t["background"]), key=colorlib.luminance)      # a shadow is dark on a dark page too
                op_, why_ = map_focus.lift_opacity_for(plan, t["land"], shadow, area=farea)
                if op_ > 0:
                    parts.append(map_focus.lift_markup(fsheet, frame.rect, shadow, opacity=op_))
                else:
                    lift = False
                if why_:
                    rep.setdefault("notes", []).append(why_)
            rep["focus"] = {"mask": True, "lift": bool(lift), "area": fcfg["area"] or "auto",
                            "subject": "region" if farea.geom_type in ("Polygon", "MultiPolygon") else "points or lines"}
            focus_done = True
        if getattr(l, "legend_only", False):            # 1.14.0: keyed in the legend, not drawn
            continue
        n0 = len(obstacles)
        import glow                                      # 5.23.0 (map-types spec T4)
        if getattr(l, "highlight", None) is not None:
            hg_ = highlight_groups(plan, l, frame, rep, obstacles)              # 0.22.0: the rest dimmed, then the highlighted features
            parts.extend([glow.wrap(plan, l, frame, hg_[0], rep)] + hg_[1:] if hg_ else hg_)     # 5.23.0 (T4): the glow once, under both
        else:
            parts.append(glow.wrap(plan, l, frame, layer_group(plan, l, frame, rep, obstacles), rep))     # 5.23.0 (map-types spec T4)
        by_layer[l.id] = obstacles[n0:]
        if len(obstacles) - n0 <= DENSE_POINT_LAYER:
            sparse += obstacles[n0:]
    plan._sparse_point_obstacles = sparse          # 1.14.0: the symbols of layers that are not dense, for the city names (draw_names)
    plan._point_obstacles = obstacles
    plan._obstacles_by_layer = by_layer
    return parts, obstacles


def sketch_fill(plan, l, fill: str, g: list) -> str:
    """1.4.0 (R2-TREAT): under the sketch line character a data layer's fill becomes a jittered hatch in its own colour (its pattern defined
    once per colour, here); the legend's swatches take the same pattern. Anything else keeps the plain fill."""
    lc = (getattr(plan, "treatments", None) or {}).get("line_character") or {}
    import treatments as trm
    if lc.get("style") not in trm.LINE_STYLES or lc.get("hatch_fills", True) is False or l.role == "context" or not str(fill).startswith("#"):
        return fill
    if ((getattr(l, "spec", None) or {}).get("symbol") or {}).get("hatch") is False:      # 5.16.0: a solid fill asked for (a wharf's deck over water)
        return fill
    reg = plan.__dict__.setdefault("_hatch", {})
    pid = f"gm-sk-{str(fill).lstrip('#').upper()}"
    if fill not in reg:
        reg[fill] = pid
        if lc.get("style") == "ink":                         # 5.16.0: pen hatching, cross-hatched on the darker colours
            pat = trm.ink_hatch_pattern(pid, fill, trm._seed(plan.spec["id"], fill), float(lc.get("hatch_spacing_mm") or 1.1),
                                        None if lc.get("crosshatch", True) else False)
        else:
            pat = trm.hatch_pattern(pid, fill, trm._seed(plan.spec["id"], fill))
        g.append(f"<defs>{pat}</defs>")
    return f"url(#{pid})"


def area_label_on_hatch(plan, l) -> bool:
    """5.17.0 (the pen-and-paper re-grade, STYLE-1): whether a label on this area layer sits on a hatch (sketch or ink line character, an
    area layer whose fill is hatched): such a label is set in the label colour with the page's halo. The hatch's wash is too faint for the
    fill-colour rule, which set green and gold outlined names that read as stickers on a pen drawing."""
    import treatments as trm
    lc = (getattr(plan, "treatments", None) or {}).get("line_character") or {}
    if lc.get("style") not in trm.LINE_STYLES or lc.get("hatch_fills", True) is False:
        return False
    if getattr(l, "kind", None) != "polygon" or getattr(l, "role", None) == "context":
        return False
    return ((getattr(l, "spec", None) or {}).get("symbol") or {}).get("hatch") is not False


def casing_dash(l, extra_mm: float) -> str:
    """5.17.0 (the pen-and-paper re-grade, READ-2): a dashed line's casing follows its dashes, each dash longer by the casing's extra width
    and each gap shorter by it (never under 0.1 mm), so the gaps stay open over a picture or a hatch; a solid casing under the dashes read
    as a solid line. '' for a line with no dash."""
    dash = (getattr(l, "symbol", None) or {}).get("dash")
    if not dash:
        return ""
    try:
        vals = [float(v) for v in str(mp.dash_array(dash)).replace(",", " ").split()]
    except (TypeError, ValueError):
        return ""
    if len(vals) < 2 or len(vals) % 2:
        return ""
    out = []
    for i, v in enumerate(vals):
        out.append(v + extra_mm if i % 2 == 0 else max(0.1, v - extra_mm))
    return f' stroke-dasharray="{" ".join(sd.num(v) for v in out)}" stroke-dashoffset="{sd.num(-extra_mm / 2)}"'


def ink_edge(plan, l, edge):
    """5.16.0: under the ink line character a data polygon's edge that would be the page's colour (a choropleth's white seam) is drawn in ink,
    as a pen outlines each shape before it hatches it; any other edge is kept."""
    lc = (getattr(plan, "treatments", None) or {}).get("line_character") or {}
    if lc.get("style") != "ink" or l.role == "context" or edge in (None, "none"):
        return edge
    t = plan.tokens
    page = {str(t.get(k, "")).upper() for k in ("background", "label_halo", "land")} | {"WHITE"}
    return t["label"] if str(edge).upper() in page else edge


def layer_group(plan: mp.Plan, l, frame: lo.Frame, rep: dict, obstacles: list) -> str:
    """One data or context layer as its SVG group (the body of draw_layers; 0.22.0 split out so a highlighted layer can draw twice)."""
    t = plan.tokens
    role_attr = ' data-role="context"' if l.role == "context" else (' data-role="contour"' if l.role == "contour" else "")
    gop = f' opacity="{sd.num(l.group_opacity)}"' if getattr(l, "group_opacity", 1.0) < 1 else ""     # 0.17.0: one see-through group
    g = [f'<g id="gm-layer-{sd.esc(l.id)}" data-layer="{sd.esc(l.id)}"{role_attr}{gop}>']
    if l.kind == "raster":
        im = (l.raster or {}).get("image")
        if im:
            g.append(image_markup(frame, im, f"gm-raster gm-raster-{sd.esc(l.id)}", data_layer=l.id))
        rep.setdefault("drawn", {})[l.id] = 1 if im else 0
    elif l.role == "contour":
        g.append(contour_markup(l, frame, rep))
    elif l.kind == "polygon":
        page = _page_simplify(plan, l, frame)
        geoms, keep = to_sheet(l.gdf, frame, True, page=page)
        # one large tiling layer (cells of a choropleth, hexbin or grid) draws each class as one path: the rings oriented so that the
        # non-zero rule keeps holes as holes and a repeated cell filled once (M16)
        merge = int(keep.sum()) > LARGE_LAYER and (l.role in MERGE_ROLES or (l.role == "polygons" and not _polygons_overlap(geoms[keep], l, rep)))
        orient = merge and hasattr(__import__("shapely"), "orient_polygons")
        if orient:
            import shapely
            idx = np.flatnonzero(keep)
            geoms[idx] = shapely.orient_polygons(geoms[idx])
        ds = sd.polygon_paths(geoms)
        if page:
            _record_page_simplify(l, page, rep)
        rule = "nonzero" if orient else "evenodd"
        n = 0

        def emit(sel):
            nonlocal n
            got = [ds[i] for i in sel.tolist() if ds[i]]
            n += len(got)
            if merge and got:
                g.append(f'<path d="{"".join(got)}"/>')
            else:
                g.extend(f'<path d="{d}"/>' for d in got)
        sw_mm = l.stroke_w_mm
        if l.role in ("hexbin", "grid") and keep.any():
            # 0.23.0 (TODO M16): cells under about 1 mm on the sheet get thinner outlines, and none under 0.6 mm, so 100,000 hexagons read
            # as a surface and not as a halftone of outlines
            import shapely
            cells = geoms[np.flatnonzero(keep)[:4000]]
            cw = float(np.sqrt(np.median(shapely.area(cells)))) if len(cells) else 1.0
            if cw < CELL_OUTLINE_FULL_MM:
                sw_mm = 0.0 if cw < CELL_OUTLINE_NONE_MM else l.stroke_w_mm * cw / CELL_OUTLINE_FULL_MM
                rep.setdefault("notes", []).append(f"layer '{l.id}': cells about {cw:.2f} mm across on the sheet, so their outlines are "
                                                   + ("left off" if sw_mm == 0 else f"thinned to {sw_mm:.2f} mm"))
        empty_ci, empty_mode = getattr(l, "empty_class", None), getattr(l, "empty_mode", "fill")
        cells_own_edge = False
        if not getattr(l, "cells_layer", False) and l.role not in ("hexbin", "grid") and keep.any() and sw_mm > 0 and "stroke_width" not in (l.symbol or {}):
            # 2.6.0 (V-08): any polygon layer whose median feature is under 2 mm on the page gets the cell-sized edge, so a dense outline layer
            # (11,000 small areas) never draws as a solid mass of edges
            import shapely
            sm = geoms[np.flatnonzero(keep)[:4000]]
            mw = float(np.sqrt(np.median(shapely.area(sm)))) if len(sm) else 10.0
            if mw < DENSE_FEATURE_MM:
                sw_mm = min(sw_mm, max(0.03, CELL_EDGE_SHARE * mw))
                rep.setdefault("notes", []).append(f"layer '{l.id}': features about {mw:.2f} mm across on the sheet; edges thinned to {sw_mm:.3f} mm")
        if getattr(l, "cells_layer", False) and keep.any():
            # 2.6.0 (H-08): an H3 grid's edge is sized to its cells (at most a quarter point, at most 6 percent of a cell's width), and the
            # empty cells' outline is see-through by density, so 11,000 cells 0.9 mm across never draw as a solid mass over the relief
            import shapely
            cells = geoms[np.flatnonzero(keep)[:4000]]
            cw = float(np.sqrt(np.median(shapely.area(cells)) / 0.866)) if len(cells) else 1.0
            sw_mm = min(CELL_EDGE_MAX_MM, CELL_EDGE_SHARE * cw)
            l._empty_opacity = float(np.clip(0.12 + 0.18 * (cw - 0.8) / 1.6, 0.12, 0.30))     # dense grids lighter, so the relief reads through
            # 5.24.3 (run day 12, i035.68): cells under CELLS_OWN_EDGE_MM take their edge in their own colour; a page-colour hairline round
            # 1 mm cells turned Germany's fill into hatching and read as pale
            cells_own_edge = cw < CELLS_OWN_EDGE_MM
            rep.setdefault("notes", []).append(f"layer '{l.id}': H3 cells about {cw:.2f} mm across; edges {sw_mm:.3f} mm"
                                               + (f", the empty class as an outline at {l._empty_opacity:.0%}" if empty_ci is not None and empty_mode == "outline" else ""))
        if getattr(l, "smooth", None) is not None and len(l.smooth["fine"]) == len(keep):
            # 2.3.0: a smooth density surface: each fine band (the area at or above its level) in its own step of the ramp, low to high, no edge
            fine = np.asarray(l.smooth["fine"])
            for fi, fill in enumerate(l.smooth["colors"]):
                sel = np.where(keep & (fine == fi))[0]
                if not len(sel):
                    continue
                op = f' fill-opacity="{sd.num(l.fill_opacity)}"' if l.fill_opacity < 1 else ""
                g.append(f'<g fill="{sketch_fill(plan, l, fill, g)}"{op} stroke="none" fill-rule="{rule}">')
                emit(sel)
                g.append("</g>")
        elif l.cls is not None:
            assigned = np.asarray(l.cls.assigned)
            order = list(range(l.cls.k)) + [-1]
            for ci in order:
                sel = np.where(keep & (assigned == ci))[0]
                if not len(sel):
                    continue
                fill = (getattr(l, "nodata_fill", None) or t["no_data"]) if ci == -1 else l.colors[ci]
                if empty_ci is not None and ci == empty_ci and empty_mode in ("outline", "none"):
                    if empty_mode == "outline":           # 2.6.0 (H-08): the zero class of a complete grid is an outline only
                        # 5.24.3 (run day 12, i035.71): with a faint tint of the frame colour inside, so a covered-by-none interior (Australia's)
                        # reads as checked and empty, not as the land behind the map
                        g.append(f'<g fill="{t["frame"]}" fill-opacity="{sd.num(EMPTY_TINT * getattr(l, "_empty_opacity", 0.3))}" stroke="{t["frame"]}" stroke-opacity="{sd.num(getattr(l, "_empty_opacity", 0.3))}" '
                                 f'stroke-width="{sd.num(max(sw_mm, 0.05))}" stroke-linejoin="round">')
                        emit(sel)
                        g.append("</g>")
                    continue
                fo = l.fill_opacity * (l.class_opacity[ci] if getattr(l, "class_opacity", None) and ci >= 0 else 1.0)   # 0.20.0: value by alpha
                if ci == -1:
                    fo *= float(getattr(l, "nodata_opacity", 1.0) or 1.0)       # 1.13.0: no data recedes: it is not what the map is about
                op = f' fill-opacity="{sd.num(fo)}"' if fo < 1 else ""
                edge = fill if getattr(l, "edge_in_fill", False) or cells_own_edge else l.stroke  # 0.22.0: the edge in the class colour
                edge = "none" if sw_mm == 0 else ink_edge(plan, l, edge)
                g.append(f'<g fill="{sketch_fill(plan, l, fill, g)}"{op} stroke="{edge}" stroke-width="{sd.num(sw_mm)}" stroke-linejoin="round" fill-rule="{rule}">')
                emit(sel)
                g.append("</g>")
        else:
            op = f' fill-opacity="{sd.num(l.fill_opacity)}"' if l.fill_opacity < 1 and l.fill else ""
            if getattr(l, "edge_in_fill", False):             # 0.22.0: the edge in the fill colour, at full strength
                l.stroke = l.fill
            elif l.stroke_opacity < 1:                        # 1.2.0: symbol.stroke_opacity is the edge's own strength
                op += f' stroke-opacity="{sd.num(l.stroke_opacity)}"'
            elif (l.fill_opacity < 1 and l.fill and str(l.stroke).upper() == str(l.fill).upper()
                  and not getattr(l, "stroke_named", False)):
                # an outline taken from the fill's own color is see-through too; an edge the spec names keeps its strength (1.2.0)
                op += f' stroke-opacity="{sd.num(l.fill_opacity)}"'
            dash = (l.symbol or {}).get("dash")
            if dash:                                          # 1.2.0: dashed polygon edges
                op += f' stroke-dasharray="{sd.esc(mp.dash_array(dash))}"'
            g.append(f'<g fill="{sketch_fill(plan, l, l.fill, g) if l.fill else "none"}"{op} stroke="{ink_edge(plan, l, l.stroke) or "none"}" stroke-width="{sd.num(l.stroke_w_mm)}" stroke-linejoin="round" fill-rule="{rule}">')
            emit(np.where(keep)[0])
            g.append("</g>")
        rep.setdefault("drawn", {})[l.id] = n
        if merge:
            rep.setdefault("compact", {})[l.id] = "one path per class"
        g.append(small_feature_points(plan, l, geoms, keep, rep))    # 3.7.0 (C6): too small to see -> a point in its own colour
    elif l.kind == "line":
        page = _page_simplify(plan, l, frame)
        src_gdf = _parallel_lines(plan, l, frame, rep) if l.symbol.get("parallel") else l.gdf
        geoms, keep = to_sheet(src_gdf, frame, False, page=page)
        if page:
            _record_page_simplify(l, page, rep)
        geoms, keep, n_stub = _drop_line_stubs(geoms, keep, float(l.stroke_w_mm or 0.3))
        if n_stub:
            # 4.1.0: a part shorter than the line is wide draws as a dot (its round cap inside the casing): left out
            rep.setdefault("line_stubs", {})[l.id] = n_stub
        dash = l.symbol.get("dash")
        # 1.14.0: a named dash (dashed, dotted, dash-dot) is turned into numbers, as on polygon edges; 1.13 wrote the
        # name itself into stroke-dasharray, which renderers ignore, so "dashed" drew solid
        da = f' stroke-dasharray="{sd.esc(mp.dash_array(dash))}"' if dash else ""
        if l.stroke_opacity < 1:
            da += f' stroke-opacity="{sd.num(l.stroke_opacity)}"'
        # opaque lines of one class draw the same as one path (a see-through line would darken where two cross, so it keeps its own)
        merge = int(keep.sum()) > LARGE_LAYER and l.stroke_opacity >= 1
        ds = sd.line_paths(geoms)
        n = 0
        cas = picture_casing(plan, getattr(l, "casing", None))
        if cas:
            # 0.17.0: a band of the land colour under the lines, one path per class (merged: a single stroke, so crossings never darken it).
            # It starts with data-casing so the graduated-width read-back (MAP-CART-019) does not take its widths for class widths.
            cop = f' stroke-opacity="{sd.num(cas["opacity"])}"' if cas["opacity"] < 1 else ""
            classed = l.cls is not None and len(l.cls.assigned) == len(l.gdf)
            cw_ = l.symbol.get("_widths") or []
            groups_ = ([(ci, np.where(keep & (np.asarray(l.cls.assigned) == ci))[0]) for ci in list(range(l.cls.k)) + [-1]] if classed
                       else [(None, np.where(keep)[0])])
            for ci, sel in groups_:
                got = "".join(ds[i] for i in sel.tolist() if ds[i])
                if not got:
                    continue
                w_ = (cw_[max(ci, 0)] if (cw_ and ci is not None) else l.stroke_w_mm) + cas["extra_mm"]
                g.append(f'<g data-casing="1" fill="none" stroke="{cas["color"]}" stroke-width="{sd.num(w_)}" stroke-linecap="butt" '
                         f'stroke-linejoin="round"{cop}{casing_dash(l, cas["extra_mm"])}><path d="{got}"/></g>')

        def emit_lines(sel):
            nonlocal n
            got = [ds[i] for i in sel.tolist() if ds[i]]
            n += len(got)
            if merge and got:
                g.append(f'<path d="{"".join(got)}"/>')
            else:
                g.extend(f'<path d="{d}"/>' for d in got)
        if l.cls is not None and len(l.cls.assigned) == len(l.gdf):      # a classified line layer is drawn class by class, in the class colors
            assigned = np.asarray(l.cls.assigned)
            named = l.symbol.get("_named_class")                             # 5.12.0 (A6): the class the message names, drawn last, on top
            order_ = [ci for ci in range(l.cls.k) if ci != named] + ([named] if named is not None else []) + [-1]
            for ci in order_:
                sel = np.where(keep & (assigned == ci))[0]
                if not len(sel):
                    continue
                col = t["no_data"] if ci == -1 else l.colors[ci]
                cw = (l.symbol.get("_widths") or [])                         # graduated line widths, one per class (M15)
                ew = l.symbol.get("_emph_widths") or []
                w_ = cw[max(ci, 0)] if cw else (ew[ci] if (ew and ci >= 0) else l.stroke_w_mm)
                cop_ = (l.symbol.get("_emph_opacity") or [])
                da_c = da + (f' stroke-opacity="{sd.num(cop_[ci])}"' if (cop_ and ci >= 0 and cop_[ci] < 1 and "stroke-opacity" not in da) else "")
                cls_attr = f' data-gm-class-width="{sd.num(w_)}"' if cw else ""      # 0.24.0: what MAP-CART-019 reads back, whatever the group nesting
                cdash = l.symbol.get("_class_dash") or []                      # 1.4.0 (R2-TREAT category_patterns): one dash per class
                da_ = f' stroke-dasharray="{sd.esc(cdash[ci])}"' if (ci >= 0 and ci < len(cdash) and cdash[ci]) else da_c
                g.append(f'<g fill="none" stroke="{col}" stroke-width="{sd.num(w_)}" stroke-linecap="round" stroke-linejoin="round"{da_}{cls_attr}>')
                emit_lines(sel)
                g.append("</g>")
        else:
            g.append(f'<g fill="none" stroke="{l.stroke}" stroke-width="{sd.num(l.stroke_w_mm)}" stroke-linecap="round" stroke-linejoin="round"{da}>')
            emit_lines(np.where(keep)[0])
            g.append("</g>")
        if l.role not in ("context", "contour"):
            g.append(short_lines_markup(plan, l, geoms, keep, t, rep, frame=frame))     # 1.14.0: lines too short to see at this scale
        import map_look
        if map_look.params(getattr(plan, "look", "classic"))["line_nodes"] and l.role not in ("context", "contour"):
            auto = getattr(plan, "look_asked", "") == "auto"
            if auto and (getattr(l, "emphasis", "primary") or "primary") != "primary":
                rep.setdefault("line_nodes", {})[l.id] = "not drawn: a supporting or background layer (style.look auto)"
            elif (l.symbol or {}).get("nodes") is False:
                rep.setdefault("line_nodes", {})[l.id] = "not drawn (symbol.nodes: false)"      # 5.23.0: a flow tree's branch ends are no stops
            elif river_lines(l) and (l.symbol or {}).get("nodes") is not True:
                # 5.20.0 (run day 2, item 6, both reads): a river network is no network of stops: a node at every river end and tributary mouth
                # drew beads along the Amazon and the Paraná (print and draw video), and read as the key's "too small to show (dot)" row
                rep.setdefault("line_nodes", {})[l.id] = "not drawn: rivers and streams (symbol.nodes: true draws them)"
            elif auto and street_lines(l) and (l.symbol or {}).get("nodes") is not True:
                # 5.25.17 (run 24, item 70): every corner of a street plan carried a bead, as if each were a station
                rep.setdefault("line_nodes", {})[l.id] = "not drawn: streets (symbol.nodes: true draws them)"
            else:
                # 1.14.0: under style.look auto the nodes are drawn up to LINE_NODE_AUTO_MAX line ends, and only on a
                # primary layer; a cable map drew a ring at each of thousands of line ends
                g.append(line_nodes_markup(l, geoms, keep, t, rep, auto=auto))       # 0.22.0 network look: a dot at each line end
        rep.setdefault("drawn", {})[l.id] = n
        if merge:
            rep.setdefault("compact", {})[l.id] = "one path per class"
    else:
        gdf, src = explode_points(l.gdf)
        mx, my, vis = sheet_points(gdf, frame)
        shape = l.symbol.get("shape", "circle")
        n = int(vis.sum())
        rep.setdefault("drawn", {})[l.id] = n
        if l.role == "proportional":
            vals = gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
            ok = vis & np.isfinite(vals) & (vals > 0)
            vmax = float(np.nanmax(vals[ok])) if ok.any() else 1.0
            dmax = float(l.symbol.get("max_size", 14)) * mp.PT_MM
            shared = prop_shared_scale(plan, l)                     # 1.13.0: symbol.scale_with puts layers on one size scale
            if shared:
                vmax, dmax = shared
            size = np.zeros(len(vals))
            size[ok] = np.maximum(dmax * np.sqrt(vals[ok] / vmax), MIN_SYMBOL_MM)     # diameter ~ sqrt(value): AREA is proportional (MAP-CART-010)
            size = np.maximum(size, np.where(ok, 0.8, 0))
            l.symbol["_scale"] = {"max_value": vmax, "max_diameter_mm": dmax}
            l._drawn_sizes = size                                   # 1.2.0: each label sits beside its own circle
            order = np.argsort(-size)
            g.append(f'<g fill="{l.fill}" fill-opacity="{sd.num(lg.PROPORTIONAL_OPACITY)}" stroke="{l.stroke}" stroke-width="{sd.num(float(l.symbol.get("_stroke_mm", 0.15)))}">')
            if int(ok.sum()) > LARGE_LAYER:
                # 0.24.0 (TODO M16 scale): a very large proportional layer is drawn one path per size step (0.05 mm), largest first, instead of
                # one path a symbol, so 250,000 circles reach the PDF in a few hundred paths; each step's circles still sit under the smaller ones
                q = np.round(size / PROP_SIZE_STEP_MM) * PROP_SIZE_STEP_MM
                for qs in sorted({float(v) for v in q[ok]}, reverse=True):
                    sel = np.where(ok & (q == qs))[0]
                    g.append('<path d="' + "".join(sd.symbol_paths(shape, mx[sel], my[sel], qs)) + '"/>')
                obstacles.extend(Rect(mx[i] - size[i] / 2, my[i] - size[i] / 2, mx[i] + size[i] / 2, my[i] + size[i] / 2) for i in order[:LARGE_LAYER] if ok[i])
                rep.setdefault("notes", []).append(f"layer '{l.id}': {int(ok.sum()):,} symbols drawn in {len(set(q[ok].tolist()))} size steps of {PROP_SIZE_STEP_MM} mm")
            else:
                for i in order:
                    if ok[i]:
                        g.append(f'<path d="{sd.symbol_path(shape, mx[i], my[i], size[i])}"/>')
                        obstacles.append(Rect(mx[i] - size[i] / 2, my[i] - size[i] / 2, mx[i] + size[i] / 2, my[i] + size[i] / 2))
            g.append("</g>")
            n = int(ok.sum())
            rep["drawn"][l.id] = n
        elif l.role == "charts" and getattr(l, "chart", None) is not None:
            import chart_symbols                                    # 5.23.0 (map-types spec T2): a small chart at each place
            g.append(chart_symbols.print_markup(plan, l, src, mx, my, vis, frame.rect, rep, obstacles, Rect))
        elif str(shape).lower() == "none":
            rep.setdefault("notes", []).append(f"layer '{l.id}': symbol shape none, so only its labels are drawn")      # 1.2.0 label-only points
        else:
            d_mm = float(l.symbol["_size_mm"]) if l.symbol.get("_size_mm") else float(l.symbol.get("size", 3)) * mp.PT_MM
            sizes_ = l.symbol.get("_class_sizes_mm") if l.cls is not None else None        # 5.27.0: one size per class (symbology)
            if sizes_:
                d_mm = max(sizes_)
            sw = float(l.symbol.get("_stroke_mm", 0.12))            # 0.17.0 auto: a wider light outline (the point's casing)
            halo = picture_halo(plan, l, gdf, vis)                  # 5.15.0 (R11): a point on a picture of its own colour keeps a casing
            if halo is None and not l.symbol.get("_station"):     # 5.25.6: a station keeps its own ring
                halo = line_halo(plan, l, gdf, vis, frame, d_mm)    # 5.24.2 (run 11, item 31.15): or on a line as wide as itself
                if halo is not None:
                    l.stroke, sw = halo
                    l.symbol["_cased_on_line"] = True
                    rep.setdefault("notes", []).append(f"layer '{l.id}': its points sit on a line drawn about as wide as they are, so each has a "
                                                       f"{sw:g} mm casing in {l.stroke}")
                    halo = None
            if halo is not None:
                l.stroke, sw = halo
                rep.setdefault("notes", []).append(f"layer '{l.id}': its points sit on a raster of a close colour, so each has a "
                                                   f"{sw:g} mm casing in {l.stroke} (contrast under {POINT_PICTURE_CONTRAST:g}:1)")
            # the classes were assigned per original row; a MultiPoint's parts all take their row's class
            assigned = (np.asarray(l.cls.assigned)[src] if len(l.cls.assigned) == len(l.gdf) else np.full(len(gdf), -1)) if l.cls is not None else None
            if l.spec.get("thin") is True:                       # asked for, never silent (M16): one point per class in each half-symbol cell
                before = n
                vis = _thin_points(mx, my, vis, assigned if assigned is not None else np.zeros(len(gdf), dtype=int), d_mm)
                n = int(vis.sum())
                rep["drawn"][l.id] = n
                rec = {"points": before, "drawn": n, "not_drawn": before - n, "cell_mm": round(d_mm / 2, 3)}
                rep.setdefault("thinned", {})[l.id] = rec
                step = (f"thinned on request (thin: true): {before - n:,} of {before:,} points were not drawn because they lie within half a symbol width "
                        f"({d_mm / 2:.2f} mm on the sheet) of another point of the same class drawn before them")
                if step not in l.transformations:
                    l.transformations.append(step)
                    l.notes.append(step)
                if isinstance(l.provenance, dict):
                    l.provenance["thinning"] = rec
            # a large layer draws round symbols as dots: the outline colour at the outer diameter, then the fill at the inner one, so each
            # symbol looks as before at two commands a point (M16); squares, triangles, diamonds and crosses keep their outlines
            dots = n > LARGE_LAYER
            stroked = l.stroke not in (None, "", "none") and sw > 0
            behind = False
            if stroked and d_mm < SMALL_DOT_CASING_MM:
                # 5.20.0 (run day 2, item 5, both cold reads): a light casing drawn over a 0.7 mm dot's edge left a white dot with a speck of
                # colour (dot density read as white dots, its key an accent dot). Under small dots the look's own casing is left off; a casing
                # the MapSpec or a picture asks for is drawn behind the dot, so the dot keeps its full size and colour
                sym_ = l.spec.get("symbol") or {}
                if halo is not None or "stroke" in sym_ or float(sym_.get("stroke_width") or 0) > 0:
                    behind = True
                else:
                    stroked = False
                    rep.setdefault("notes", []).append(f"layer '{l.id}': its {d_mm:.2g} mm points are drawn without the light casing (it would cover them)")
            # 1.19.0: a smaller layer is one path per class, and a path paints all its fills before all its strokes, so
            # where symbols overlap every casing covered every fill (Phoenix and Tucson turned solid). Overlapping symbols are drawn in two
            # passes as the large layers are: every casing first, then every fill; a layer whose symbols never touch is drawn as before.
            two_pass = stroked and not dots and (behind or _points_overlap(mx[vis], my[vis], d_mm + sw))

            rot = _point_rotations(plan, l, gdf) if l.symbol.get("rotate_field") else None

            def symbols(col, shp, sel, d_mm=d_mm):
                if getattr(l, "hollow", False):            # 3.4.0 (#23): `symbol: {fill: none}` is a ring in the layer's colour
                    ring = float(l.symbol.get("_ring_mm", 0.35))
                    rp = "".join(sd.symbol_paths(shp, mx[sel], my[sel], max(d_mm - ring, ring)))
                    if stroked:
                        g.append(f'<path fill="none" stroke="{l.stroke}" stroke-width="{sd.num(ring + 2 * sw)}" d="{rp}"/>')
                    g.append(f'<path fill="none" stroke="{col}" stroke-width="{sd.num(ring)}" d="{rp}"/>')
                    return
                if rot is not None and str(shp).lower() == "arrow":
                    import vector_field as vfm               # 5.23.0 (map-types spec T5): arrows sized by length_field, calm as dots
                    g.append(vfm.arrow_markup(l, gdf, mx, my, sel, rot, col, l.stroke, sw, sd.num))
                    return
                if rot is not None:                      # direction of travel (0.11.0): a pointer where the heading is known, the shape where not
                    has = sel[np.isfinite(rot[sel])]
                    if len(has):
                        g.append(f'<path fill="{col}" stroke="{l.stroke}" stroke-width="{sd.num(sw)}" d="' + "".join(
                            sd.pointer_path(float(mx[i]), float(my[i]), d_mm, float(rot[i])) for i in has) + '"/>')
                    sel = sel[~np.isfinite(rot[sel])]
                    if not len(sel):
                        return
                if dots and shp == "circle":
                    path = sd.dot_path(mx[sel], my[sel])
                    if stroked:
                        g.append(f'<path fill="none" stroke="{l.stroke}" stroke-width="{sd.num(d_mm + sw)}" stroke-linecap="round" d="{path}"/>')
                    g.append(f'<path fill="none" stroke="{col}" stroke-width="{sd.num(max(d_mm - sw, d_mm / 2) if stroked and not behind else d_mm)}" stroke-linecap="round" d="{path}"/>')
                elif two_pass:
                    casings.append(f'<path fill="{l.stroke}" stroke="{l.stroke}" stroke-width="{sd.num(sw)}" d="' + "".join(sd.symbol_paths(shp, mx[sel], my[sel], d_mm)) + '"/>')
                    fills.append(f'<path fill="{col}" stroke="none" d="' + "".join(sd.symbol_paths(shp, mx[sel], my[sel], d_mm)) + '"/>')
                elif not stroked:
                    g.append(f'<path fill="{col}" stroke="none" d="' + "".join(sd.symbol_paths(shp, mx[sel], my[sel], d_mm)) + '"/>')
                else:
                    g.append(f'<path fill="{col}" stroke="{l.stroke}" stroke-width="{sd.num(sw)}" d="' + "".join(sd.symbol_paths(shp, mx[sel], my[sel], d_mm)) + '"/>')
            casings: list[str] = []
            fills: list[str] = []
            if l.cls is not None:
                for ci, sel in stack_groups(l, assigned, vis, rep):        # 3.7.0 (B2): the draw order inside the layer (symbol.stack)
                    col = t["no_data"] if ci == -1 else l.colors[ci]
                    shp = shape if (ci == -1 or not l.class_shapes) else l.class_shapes[ci]
                    symbols(col, shp, sel, (min(sizes_) if ci == -1 else sizes_[ci]) if sizes_ else d_mm)
            else:
                idx = np.where(vis)[0]
                if len(idx):
                    symbols(l.fill, shape, idx)
            g.extend(casings + fills)
            if two_pass:
                rep.setdefault("compact", {})[l.id] = "casings, then fills (symbols overlap)"
            if dots:
                rep.setdefault("compact", {})[l.id] = "round symbols as dots"
            if n <= 3000:
                for i in np.where(vis)[0]:
                    d_ = d_mm if not sizes_ else min(sizes_) if assigned[i] < 0 else sizes_[int(assigned[i])]
                    obstacles.append(Rect(mx[i] - d_ / 2, my[i] - d_ / 2, mx[i] + d_ / 2, my[i] + d_ / 2))
    g.append(ld.layer_patterns(l, frame, t, to_sheet))                     # hatch over patterned classes (M15); "" for most layers
    g.append("</g>")
    return "".join(g)


STACK_CHUNKS = 8
SMALL_FEATURE_MM = 0.8       # 3.7.0 (C6): a data polygon smaller than this across on the sheet is also drawn as a point
SMALL_POINT_MM = 1.6
SMALL_DOT_CASING_MM = 1.2       # 5.20.0: points smaller than this get no casing over their edge (a dot-density dot is 0.7 mm)
SMALL_ROLES = ("choropleth", "polygons")
SMALL_POINTS_MAX_SHARE = 0.2     # 5.5.0: more tiny areas than this share of the drawn ones are the data's grain, not islands
SMALL_POINTS_MIN_GRAIN = 50      # ... and more than this many
SMALL_POINTS_MAX_FEATURES = 500     # 4.2.0: a plain polygon layer larger than this is not a set of named places (3,126 line-of-sight patches were)


def water_cap(nmax) -> int | None:
    """5.25.7 (run 16, 46-14): with names.max N, at most a third of N water names (at least one); none set: no cap."""
    try:
        n = int(nmax)
    except (TypeError, ValueError):
        return None
    return max(1, n // 3) if n > 0 else 0


def _left_out_of_key(l) -> bool:
    """5.25.9 (run 17, item 51, issue bj): a layer whose legend.include is false had its entry drawn all the same on a print map."""
    lg_ = l.spec.get("legend") if isinstance(getattr(l, "spec", None), dict) else None
    return isinstance(lg_, dict) and lg_.get("include", True) is False


def small_point_count(l, frame) -> int:
    """5.17.0: how many of a layer's areas the sheet draws as dots (the rule of small_points_markup, predicted from the frame the key is laid
    out against); 0 when none are, or when they are the data's grain and drawn at their true size."""
    import shapely
    if l.role not in SMALL_ROLES or getattr(l, "kind", None) != "polygon" or l.gdf is None or not len(l.gdf) or not small_points_on(l):
        return 0
    x0, y0, x1, y1 = frame.visible
    geoms = shapely.clip_by_rect(np.asarray(l.gdf.geometry.values, dtype=object), x0, y0, x1, y1)
    keep = ~shapely.is_empty(geoms)
    if not keep.any():
        return 0
    b = shapely.bounds(geoms[keep])
    span = np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1]) * frame.scale
    tiny = int((np.isfinite(span) & (span < SMALL_FEATURE_MM)).sum())
    n = int(keep.sum())
    asked = (l.symbol or {}).get("small_points") is True
    grain = tiny > SMALL_POINTS_MAX_SHARE * n and tiny > SMALL_POINTS_MIN_GRAIN
    if tiny and not asked and grain and n > SMALL_POINTS_MAX_FEATURES:
        return 0
    return tiny


def _colour_word(plan) -> str:
    """5.25.15 (run 22, item 65): "color" on a map of the United States, "colour" elsewhere."""
    import geo_locale as gl
    return "color" if gl.plan_locale(plan) == "en-US" else "colour"


def small_point_blocks(plan, tpl: dict, t: dict, blocks: list | None = None) -> list[dict]:
    """5.17.0 (the pen-and-paper re-grade, READ-2 = 2 in both reads): the key rows for areas drawn as dots. Small buildings drawn as solid
    dots had no row and read as an unexplained symbol. `legend: {small_points: false}` on the layer, or a layer kept out of the key, leaves it out.
    5.20.0 (run day 1 cold reads, item 1): the row goes into the layer's own key block in `blocks` (replaced by a copy there): one colour, a dot
    row "Areas too small to show (dot)" under its swatch; classed, a note under its classes (the dots take each area's class colour, so one dot
    in the first class colour keyed five classes as one). Two layers' dot rows no longer stand apart looking alike, and an atlas title is not
    run into the words ("Protected planned too small to show"). A layer with no block of its own keeps a row of its own, returned."""
    out: list[dict] = []
    by_layer = {b.get("layer"): i for i, b in enumerate(blocks or [])}
    try:
        pad_ = float((plan.spec.get("extent") or {}).get("padding_pct", 5))
        fr_ = lo.Frame.fit(lo.rect_of(tpl["map"]), plan.extent, pad_)
    except Exception:  # noqa: BLE001 - no frame to measure against: no row, as before 5.17.0
        return out
    for l in plan.layers:
        lg_ = (l.spec.get("legend") or {}) if isinstance(l.spec.get("legend"), dict) else {}
        if lg_.get("include", True) is False or lg_.get("small_points", True) is False:
            continue
        try:
            n_ = small_point_count(l, fr_)
        except Exception:  # noqa: BLE001 - a layer that cannot be measured keeps its key as it was
            n_ = 0
        if not n_:
            continue
        col = (l.colors[0] if getattr(l, "colors", None) else None) or l.fill or t["emphasis"]
        classed = getattr(l, "cls", None) is not None and len({str(c) for c in (getattr(l, "colors", None) or [])}) > 1
        bi = by_layer.get(l.id)
        try:
            every_ = not classed and n_ >= len(l.gdf)
        except Exception:  # noqa: BLE001
            every_ = False
        if bi is not None and every_:
            # 5.25.13 (run 20, issue 60-16): every area of the layer was too small and drawn as a dot (ancient towns at Eurasia scale), yet the key
            # kept the layer's outline row (a teal line nothing on the map matched) and a second dot row; the dot is the layer's one row
            b = dict(blocks[bi])
            b["items"] = [{"label": str(l.title or l.id), "dot": True, "shape": "circle", "size_mm": SMALL_POINT_MM, "fill": col,
                           "stroke": t["background"], "solid": True}]
            b["kind"] = "points" if b.get("kind") not in ("classes", "categories") else b["kind"]
            blocks[bi] = b
            continue
        if bi is not None and blocks[bi].get("kind") in ("classes", "categories", "polygons"):
            b = dict(blocks[bi])
            if classed:
                note = f"A dot marks an area too small to show, in its class {_colour_word(plan)}"
                b["note"] = f"{b['note']}. {note}" if b.get("note") else note
            else:
                b["items"] = list(b.get("items") or []) + [{"label": "Areas too small to show (dot)", "dot": True, "shape": "circle", "size_mm": SMALL_POINT_MM,
                                                             "fill": col, "stroke": t["background"], "solid": True}]
            blocks[bi] = b
            continue
        out.append({"layer": f"_small_{l.id}", "title": None, "kind": "points",
                    "items": [{"label": f"{l.title}: " + (f"areas too small to show (dot, in the class {_colour_word(plan)})" if classed else "areas too small to show (dot)"),
                               "shape": "circle", "size_mm": SMALL_POINT_MM, "fill": t["label"] if classed else col, "stroke": t["background"], "solid": True}]})
    return out


def small_points_on(l) -> bool:
    """Whether a layer's too-small polygons are also drawn as dots. `symbol.small_points` true or false decides when written. Unwritten: on for
    a choropleth (island states at world scale), and for a plain polygon layer only when it is a short list of features that no analysis op
    made; never for the pieces of a viewshed, a buffer or a grid (4.2.0)."""
    v = (l.symbol or {}).get("small_points")
    if isinstance(v, bool):
        return v
    if l.role == "choropleth":
        return True                                  # island states at world scale; the share of tiny areas is checked when drawn
    spec = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    if str(spec.get("emphasis") or getattr(l, "emphasis", "") or "") == "background":
        return False                                 # 5.25.7 (run 16, 46-3): a background layer's specks (small lakes) are ground, never dots
    if str((getattr(l, "entry", None) or {}).get("id") or "").startswith("ref.context.") and l.cls is None:
        return False                                 # 5.25.17 (run 24, item 71): nor are a physical layer's (glaciers, ice shelves, ocean)
    return not spec.get("ops") and len(l.gdf) <= SMALL_POINTS_MAX_FEATURES


def enclosed_by_same(geoms, idx, tiny, assigned):
    """5.24.3 (run day 12, i036.41): the tiny parts that touch a larger feature drawn in the same colour are left without a dot: a dissolved
    layer kept San Marino and the Vatican as their own specks inside Italy's area of the same class, and the key said "Areas too small to
    show (dot)" for dots that showed nothing new. -> the tiny indices that still get one."""
    import shapely
    big = np.setdiff1d(idx, tiny)
    if not len(big) or not len(tiny):
        return tiny
    tree = shapely.STRtree(geoms[big])
    keep = []
    for i in tiny.tolist():
        hits = tree.query(shapely.buffer(geoms[i], 0.05), predicate="intersects")
        same = [big[h] for h in hits if assigned is None or int(assigned[big[h]]) == int(assigned[i])]
        if not same:
            keep.append(i)
    return np.asarray(keep, dtype=tiny.dtype)


EMPHASIS_RANK = {"primary": 0, "supporting": 1, "background": 2}
SWATCH_KEYS = ("fill", "stroke", "dash", "width_mm", "shape", "size_mm", "outline", "pattern", "opacity", "line", "dot")


def one_row_per_swatch(block: dict) -> dict:
    """5.24.3 (run day 12, i036.50): a block whose rows all draw the same swatch (three disputed-boundary rows for one dashed outline) is one
    row, named by the block's title or its rows' labels together; a block with rows that differ is kept as it is."""
    items = block.get("items") or []
    if len(items) < 2 or not all(isinstance(x, dict) for x in items) or block.get("kind") == "swatches":
        return block
    if any(x.get("href") or (x.get("fill") is None and x.get("stroke") is None) for x in items):
        return block
    sig = {tuple(str(x.get(k)) for k in SWATCH_KEYS) for x in items}
    if len(sig) != 1 or any(x.get("value") is not None or x.get("dot") for x in items):
        return block
    labels = [str(x.get("label") or "").strip() for x in items if str(x.get("label") or "").strip()]
    joined = ", ".join(dict.fromkeys(labels))
    label = joined if len(joined) <= 48 else (str(block.get("title") or "").strip() or labels[0])
    return {**block, "items": [{**items[0], "label": label}]}


def other_title_corner(corner: str) -> str | None:
    """The title's other upper corner (upper-left <-> upper-right); none for a centred or lower title."""
    return {"upper-left": "upper-right", "upper-right": "upper-left"}.get(str(corner))


def small_feature_points(plan, l, geoms, keep, rep: dict) -> str:
    """A data polygon (an island state at world scale) whose drawing is under SMALL_FEATURE_MM across is also drawn as a SMALL_POINT_MM
    dot in its class colour, at a point inside it, so it is seen (the 1:110m world misses Cabo Verde and Curacao; the 50m adds them, and they
    are specks). Reported with the names (MAP-CART-042, INFO). `symbol.small_points: false` turns it off."""
    import shapely
    if l.role not in SMALL_ROLES or not keep.any():
        return ""
    idx = np.flatnonzero(keep)
    b = shapely.bounds(geoms[idx])
    span = np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1])
    tiny = idx[np.isfinite(span) & (span < SMALL_FEATURE_MM)]
    asked = (l.symbol or {}).get("small_points") is True
    grain = len(tiny) > SMALL_POINTS_MAX_SHARE * len(idx) and len(tiny) > SMALL_POINTS_MIN_GRAIN
    if len(tiny) and not asked and (grain or not small_points_on(l)) and len(idx) > SMALL_POINTS_MAX_FEATURES:
        # 5.5.0 (Q-09): when most areas are specks they are the data's grain, not a few islands: a dot each would inflate them
        # (Gilbert's pools, 12% of the land, read as far more). Said, never enlarged quietly.
        rep.setdefault("notes", []).append(
            f"layer '{l.id}': {len(tiny):,} of its areas are under {SMALL_FEATURE_MM:g} mm across and are drawn at their true size (not enlarged); "
            "for how much of the place they cover, a hexbin of their share (role: hexbin) as the main picture and the true shapes in a detail inset read truer")
        return ""
    if not small_points_on(l) or not len(tiny):
        return ""
    t = plan.tokens
    assigned = np.asarray(l.cls.assigned) if l.cls is not None and len(l.cls.assigned) == len(l.gdf) else None
    tiny = enclosed_by_same(geoms, idx, tiny, assigned)
    if not len(tiny):
        return ""
    out = []
    for i in tiny.tolist():
        ci = int(assigned[i]) if assigned is not None else None
        col = (t["no_data"] if ci == -1 else l.colors[ci]) if ci is not None else (l.fill or t["emphasis"])
        pt = shapely.point_on_surface(geoms[i])
        out.append(f'<circle cx="{sd.num(pt.x)}" cy="{sd.num(pt.y)}" r="{sd.num(SMALL_POINT_MM / 2)}" fill="{col}" stroke="{t["background"]}" stroke-width="0.12"/>')
    name_col = next((c for c in ("NAME", "name", "ADMIN", "NAME_EN") if c in l.gdf.columns), None)
    # 5.20.0 (run day 2, item 4): a feature with no name is counted, not named "nan" (MAP-CART-042 read "drawn as points too: nan")
    names = [str(v).strip() for v in (l.gdf.iloc[i][name_col] for i in tiny.tolist()) if isinstance(v, str) and v.strip() and v.strip().lower() not in ("nan", "none")] if name_col else []
    rep.setdefault("small_points", {})[l.id] = {"count": int(len(tiny)), "names": names[:40]}
    return f'<g data-small-points="{sd.esc(l.id)}">' + "".join(out) + "</g>"


def carried_keys(els: dict) -> set[str]:
    """3.7.0 (B5): the layers whose key a figure on the map carries: elements.strip's stack layer (unless key: false), and any figure's
    carries_key list."""
    out: set[str] = set()
    st = els.get("strip") or {}
    if st.get("layer") and st.get("on", True) is not False and st.get("key", True) is not False and (st.get("stack") or {}).get("layer"):
        out.add(str(st["stack"]["layer"]))
    for it in ((els.get("figures") or {}).get("items") or []):
        out |= {str(x) for x in (it.get("carries_key") or [])}
    return out


def stack_groups(l, assigned, vis, rep: dict | None = None) -> list[tuple[int, "np.ndarray"]]:
    """3.7.0 (B2): the order a classed point layer's classes are drawn in, bottom first, as (class index, point indices).

    `symbol.stack`: a list of class labels bottom to top (classes it leaves out go under them, in key order); `shuffle` (a seeded random
    interleave of every class, in a few slices each, so a build is repeatable); `key` (the key's order, last on top: the order before 3.7.0);
    `auto` (the default for categorical points, D10): the class with most points at the bottom, the fewest on top. A class named in
    `classification.background` (or symbol.background) is always drawn first, and the points with no class under everything. The legend
    keeps the key's order."""
    k = l.cls.k
    counts = {ci: int((vis & (assigned == ci)).sum()) for ci in list(range(k)) + [-1]}
    labels = list(l.cls.labels or [])
    sym = l.symbol or {}
    mode = sym.get("stack", "auto" if l.cls.kind == "categorical" else "key")
    bg_names = list((l.spec.get("classification") or {}).get("background") or sym.get("background") or [])
    bg = [labels.index(str(x)) for x in bg_names if str(x) in labels]
    if isinstance(mode, list):
        listed = [labels.index(str(x)) for x in mode if str(x) in labels]
        order = [ci for ci in range(k) if ci not in listed] + listed
        why = "as listed in symbol.stack"
    elif mode == "key":
        order = list(range(k))
        why = None
    elif mode == "shuffle":
        order = list(range(k))
        why = "shuffled (seeded)"
    else:
        order = sorted(range(k), key=lambda ci: (-counts[ci], ci))
        why = "largest class at the bottom" if order != list(range(k)) else None
    order = [-1] + [ci for ci in bg if ci in order] + [ci for ci in order if ci not in bg] if mode != "key" else order + [-1]
    groups = [(ci, np.where(vis & (assigned == ci))[0]) for ci in order]
    groups = [(ci, sel) for ci, sel in groups if len(sel)]
    if mode == "shuffle":
        rng = np.random.default_rng(int(sym.get("seed", 7)))
        head = [(ci, sel) for ci, sel in groups if ci == -1 or ci in bg]
        parts = []
        for ci, sel in groups:
            if ci == -1 or ci in bg:
                continue
            idx = rng.permutation(sel)
            parts += [(ci, chunk) for chunk in np.array_split(idx, min(STACK_CHUNKS, len(idx))) if len(chunk)]
        rng.shuffle(parts)
        groups = head + parts
    if why and rep is not None:
        rep.setdefault("stacking", {})[l.id] = why + (f"; drawn first: {', '.join(labels[ci] for ci in bg)}" if bg else "")
    return groups


def _points_overlap(x, y, d_mm: float) -> bool:
    """Whether any two of these symbol centres are closer than one symbol width (they would overlap on the sheet)."""
    if len(x) < 2 or d_mm <= 0:
        return False
    try:
        from scipy.spatial import cKDTree
        return bool(len(cKDTree(np.column_stack([x, y])).query_pairs(float(d_mm), output_type="ndarray")))
    except ImportError:                                          # a grid of one symbol width: two centres in one cell overlap
        cells = np.floor(np.column_stack([x, y]) / float(d_mm)).astype("int64")
        return len(np.unique(cells, axis=0)) < len(cells)


def prop_group(plan: mp.Plan, l) -> list:
    """The proportional layers that share one size scale with `l` (symbol.scale_with, 1.13.0): l, the layer it names, the layers that name
    either, and so on. [l] alone when none is named."""
    props = {p.id: p for p in plan.layers if p.role == "proportional"}
    links: dict[str, set] = {k: set() for k in props}
    for p in props.values():
        o = (p.symbol or {}).get("scale_with") or ((p.spec or {}).get("symbol") or {}).get("scale_with")
        if o in props and o != p.id:
            links[p.id].add(o)
            links[o].add(p.id)
    seen, todo = set(), [l.id]
    while todo:
        k = todo.pop()
        if k in seen or k not in links:
            continue
        seen.add(k)
        todo.extend(links[k] - seen)
    return [props[k] for k in props if k in seen] or [l]


def prop_shared_scale(plan: mp.Plan, l) -> tuple[float, float] | None:
    """(max value, max diameter mm) shared by l's scale group, or None when l is on a scale of its own. The largest value of any layer in the
    group gets the largest symbol size any of them asks for, so a 1,200 MW plant beside 6,495 MW dams is drawn at its own size on their scale."""
    grp = prop_group(plan, l)
    if len(grp) < 2:
        return None
    vmax = 0.0
    for p in grp:
        v = p.gdf[p.value_field].to_numpy(dtype="float64", na_value=np.nan)
        v = v[np.isfinite(v) & (v > 0)]
        if len(v):
            vmax = max(vmax, float(v.max()))
    dmax = max(float((p.symbol or {}).get("max_size", 14)) for p in grp) * mp.PT_MM
    return (vmax or 1.0), dmax


def proportional_scale(plan: mp.Plan, l) -> tuple[float, float]:
    """(the value drawn at the largest size, that diameter in mm) of a proportional layer: its own largest value and symbol.max_size, or
    the scale it shares under symbol.scale_with. The one statement of the size scale, for the map, its key and the web page."""
    shared = prop_shared_scale(plan, l)
    if shared:
        return shared
    vals = l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
    ok = np.isfinite(vals) & (vals > 0)
    return (float(np.nanmax(vals[ok])) if ok.any() else 1.0), float((l.symbol or {}).get("max_size", 14)) * mp.PT_MM


def proportional_key(plan: mp.Plan, l, t: dict, radius_mm=None) -> dict | None:
    """The size key of a proportional layer (legend.proportional_block): round values, legend.values, legend.count, legend.format, on the
    layer's size scale, at its emphasis. 5.24.0 (spec one-contract W6; audit PAR-04): the web page keyed its own three values with its
    own formatting and none of the legend options; it now calls this, with `radius_mm` giving the size its own engine draws a value at."""
    vals = l.gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
    vals = vals[np.isfinite(vals) & (vals > 0)]
    if not len(vals):
        return None
    vmax, dmax = proportional_scale(plan, l)
    fmt = cf.number_format((l.spec.get("legend") or {}).get("format")).fmt
    block = lg.proportional_block(l.spec | {"title": l.title}, t, list(vals), radius_mm or (lambda v: max(MIN_SYMBOL_MM / 2, dmax / 2 * (v / vmax) ** 0.5)),
                                  lambda v: fmt(v, 0 if float(v).is_integer() else 2), l.fill)
    import map_emphasis
    if map_emphasis.OPACITY.get(getattr(l, "emphasis", "primary"), 1.0) < 1:
        block["key_opacity"] = map_emphasis.OPACITY[l.emphasis]
    return block


HIGHLIGHT_OUTLINE_MM = 0.6      # 5.20.0: the outline that lifts highlighted areas of a classed map


def highlight_groups(plan: mp.Plan, l, frame: lo.Frame, rep: dict, obstacles: list) -> list[str]:
    """A layer with `highlight:` (0.22.0): first the rest of it, its colours desaturated (map_look.dim) and the group at
    HIGHLIGHT_REST_OPACITY, then the highlighted features at full colour, symbols and lines HIGHLIGHT_SIZE larger (proportional symbols keep
    their sizes: the size is the value). Emphasis by contrast; one legend, the layer's own."""
    import copy
    import map_look
    m = np.asarray(l.highlight, dtype=bool)
    classed = l.cls is not None and len(l.cls.assigned) == len(l.gdf)

    def part(mask, rest: bool):
        c = copy.copy(l)
        c.gdf = l.gdf[mask]
        c.symbol = dict(l.symbol)
        if classed:
            c.cls = copy.copy(l.cls)
            c.cls.assigned = np.asarray(l.cls.assigned)[mask]
        how = getattr(l, "highlight_rest", None) or {"dim": True, "opacity": map_look.HIGHLIGHT_REST_OPACITY}
        if rest and how.get("keep"):
            c.id = f"{l.id}--rest"                       # 5.20.0: a classed map's rest keeps its class colours at full strength
        elif not rest and how.get("keep"):
            # 5.20.0 (run day 2, item 5): the highlighted areas lifted by an outline in the label ink, over the rest, in their class colours
            c.stroke, c.edge_in_fill = plan.tokens["label"], False
            c.stroke_w_mm = max(float(l.stroke_w_mm or 0.0) * 2, HIGHLIGHT_OUTLINE_MM)
            c.symbol["stroke_width"] = c.stroke_w_mm / mp.PT_MM       # an edge asked for: not thinned with dense features
        elif rest:
            c.id = f"{l.id}--rest"
            if how.get("neutral"):
                c.colors = [mp.neutral_rest_color(plan.tokens, i) for i in range(len(l.colors or []))]
                c.fill = mp.neutral_rest_color(plan.tokens, 0)
            elif how["dim"]:
                dim = lambda v: map_look.dim(v) if isinstance(v, str) and v.startswith("#") else v      # noqa: E731
                c.colors = [dim(v) for v in (l.colors or [])]
                c.fill, c.stroke = dim(l.fill), (dim(l.stroke) if l.kind == "line" else l.stroke)
            c.group_opacity = how["opacity"] * float(getattr(l, "group_opacity", 1.0))      # 1.13.0: a quieter layer's rest is quieter still
            c.casing = None
        else:
            k = map_look.HIGHLIGHT_SIZE
            if l.kind == "point" and l.role != "proportional":
                if l.symbol.get("_class_sizes_mm"):
                    c.symbol["_class_sizes_mm"] = [s * k for s in l.symbol["_class_sizes_mm"]]
                c.symbol["_size_mm"] = (float(l.symbol["_size_mm"]) if l.symbol.get("_size_mm") else float(l.symbol.get("size", 3)) * mp.PT_MM) * k
            elif l.kind == "line":
                c.stroke_w_mm = l.stroke_w_mm * k
                if l.symbol.get("_widths"):
                    c.symbol["_widths"] = [w * k for w in l.symbol["_widths"]]
        return c
    out = []
    if (~m).any():
        out.append(layer_group(plan, part(~m, True), frame, rep, obstacles))
    out.append(layer_group(plan, part(m, False), frame, rep, obstacles))
    drawn = rep.setdefault("drawn", {})
    drawn[l.id] = drawn.get(l.id, 0) + drawn.pop(f"{l.id}--rest", 0)
    rep.setdefault("highlight", {})[l.id] = {"highlighted": int(m.sum()), "rest": int((~m).sum())}
    return out


DENSE_POINT_LAYER = 200          # a point layer with more symbols than this on the map is dense: it does not hide city names (1.14.0)
SHORT_LINE_MM = 0.8               # a line feature shorter than this on the sheet is hard to see; MAP-CART-039 when most of a layer is
SHORT_LINE_SHARE = 0.5


PICTURE_CASING_OPACITY = 0.55     # 5.12.0 (A5): a casing over imagery, at this strength
POINT_PICTURE_CONTRAST = 3.0      # 5.15.0 (R11): a point's fill against the raster under it, at least this contrast, else a casing
POINT_PICTURE_CASING_MM = 0.35


LINE_HALO_MM = 0.45          # 5.24.2 (item 31.15): the light casing of a point that sits on a data line


def line_halo(plan, l, gdf, vis, frame, d_mm: float) -> tuple[str, float] | None:
    """5.24.2 (run 11, item 31.15): (casing colour, width) for a point layer whose points sit on a data line at least 40 percent as wide as
    the points (hostels and stage towns lost under the Camino's route line), else None. A casing the person set (symbol.stroke) is kept."""
    if (l.symbol or {}).get("stroke") or l.role not in ("points", "proportional") or not len(gdf):
        return None
    lines = [x for x in plan.layers if x is not l and getattr(x, "kind", None) == "line" and x.role not in ("context", "contour")
             and not getattr(x, "legend_only", False) and float(getattr(x, "stroke_w_mm", 0) or 0) >= 0.4 * d_mm]
    if not lines:
        return None
    try:
        from shapely.ops import unary_union
        pts = gdf.geometry[np.asarray(vis)] if vis is not None else gdf.geometry
        if not len(pts):
            return None
        for x in lines:
            u = unary_union([g for g in x.gdf.geometry if g is not None and not g.is_empty])
            reach = (float(x.stroke_w_mm) / 2 + d_mm / 2) / max(frame.scale, 1e-12)
            near = sum(1 for p in pts if p is not None and u.distance(p) <= reach)
            if near and near >= max(1, 0.2 * len(pts)):
                return plan.tokens["background"], LINE_HALO_MM
    except Exception:  # noqa: BLE001 - not judged: drawn as before
        return None
    return None


def picture_at(plan, frame):
    """5.25.12 (run 19, issue 57-21): a test (x, y in sheet mm) -> True where a raster picture of the map is drawn (alpha above half); None
    when the map draws no picture."""
    from rasterio.transform import rowcol
    pics = [x["image"] for x in (getattr(l, "raster", None) or {} for l in plan.layers if getattr(l, "role", None) == "raster")
            if (x.get("image") or {}).get("rgba") is not None and (x.get("image") or {}).get("transform") is not None]
    if not pics:
        return None

    def at(x: float, y: float) -> bool:
        dx, dy = frame.to_display(x, y)
        for im in pics:
            try:
                r, c = rowcol(im["transform"], [float(dx)], [float(dy)])
            except Exception:  # noqa: BLE001
                continue
            r, c = int(np.asarray(r)[0]), int(np.asarray(c)[0])
            a = im["rgba"]
            if 0 <= r < a.shape[1] and 0 <= c < a.shape[2] and a[3, r, c] > 127:
                return True
        return False
    return at


def picture_halo(plan, l, gdf, vis) -> tuple[str, float] | None:
    """5.15.0 (R11): (casing colour, width) for a point layer drawn over a raster whose colour under its points is too close to the points'
    fill (two navy dots in the deep-water navy), else None. The raster's colour is read from its drawn picture at each point, over the page,
    at the layer's opacity. A casing the person set (symbol.stroke) is kept."""
    if (l.symbol or {}).get("stroke") or l.role not in ("points", "proportional"):
        return None
    pics = [x for x in plan.layers if x is not l and getattr(x, "role", None) == "raster" and ((getattr(x, "raster", None) or {}).get("image") or {}).get("rgba") is not None]
    if not pics or not len(gdf):
        return None
    import colorlib as cl
    from rasterio.transform import rowcol
    t = plan.tokens
    bg = np.array(cl.hex_to_rgb(t["background"])) * 255
    fills = list(l.colors or []) or [l.fill]
    xs = np.asarray(gdf.geometry.x)[vis] if len(gdf) else np.array([])
    ys = np.asarray(gdf.geometry.y)[vis] if len(gdf) else np.array([])
    worst = 99.0
    for x_ in pics:
        im = x_.raster["image"]
        rgba = im["rgba"]
        try:
            rows, cols = rowcol(im["transform"], xs, ys)
        except Exception:  # noqa: BLE001 - a picture with no transform here: not judged
            continue
        rows, cols = np.asarray(rows), np.asarray(cols)
        ok = (rows >= 0) & (rows < rgba.shape[1]) & (cols >= 0) & (cols < rgba.shape[2])
        if not ok.any():
            continue
        px = rgba[:, rows[ok], cols[ok]].astype(float)
        a = px[3] / 255.0 * float(im.get("opacity", 1.0))
        rgb = px[:3] * a + bg[:, None] * (1 - a)
        for k in range(rgb.shape[1]):
            under = cl.rgb_to_hex(rgb[:, k] / 255.0)
            worst = min(worst, min(cl.contrast(f, under) for f in fills))
    if worst >= POINT_PICTURE_CONTRAST:
        return None
    dark_fill = min(cl.luminance(f) for f in fills) < 0.18
    return (t["background"] if dark_fill else (t.get("neutral_ramp") or [t["label"]])[-1]), POINT_PICTURE_CASING_MM


def picture_casing(plan, cas: dict | None) -> dict | None:
    """5.12.0 (A5, eval casings, HIER-2): over a picture the land-coloured casing vanished. Over imagery the casing is the page colour at
    reduced strength on a light picture, or a dark halo on a dark one, picked from the picture's median brightness."""
    if not cas:
        return cas
    pics = [x for x in getattr(plan, "layers", []) or [] if getattr(x, "role", None) == "raster" and (getattr(x, "raster", None) or {}).get("median_rgb")]
    if not pics:
        return cas
    import colorlib as cl
    r, g_, b = pics[0].raster["median_rgb"]
    lum = cl.luminance(cl.rgb_to_hex([r / 255, g_ / 255, b / 255]))
    t = plan.tokens
    if lum >= 0.18:
        return {**cas, "color": t["background"], "opacity": PICTURE_CASING_OPACITY, "over_picture": "light"}
    dark = (t.get("neutral_ramp") or [t["label"]])[-1]
    return {**cas, "color": dark, "opacity": PICTURE_CASING_OPACITY, "over_picture": "dark"}


def _fills_frame(plan, l, frame) -> bool:
    """5.11.0 (A9): a line layer that runs across 90% of the frame both ways (or a map set to fit: overlay) is a network that fills it."""
    ext = (plan.spec or {}).get("extent")
    if isinstance(ext, dict) and ext.get("fit") == "overlay":
        return True
    if frame is None:
        return False
    try:
        vx0, vy0, vx1, vy1 = frame.visible
        b = l.gdf.total_bounds
    except Exception:  # noqa: BLE001
        return False
    w, h = vx1 - vx0, vy1 - vy0
    fx, fy = (min(b[2], vx1) - max(b[0], vx0)) / max(w, 1e-9), (min(b[3], vy1) - max(b[1], vy0)) / max(h, 1e-9)
    # a city network fills the frame one way and its own shape the other (Seattle, tall, on a wide slide: 0.97 high, 0.4 wide)
    return (fx >= 0.9 and fy >= 0.9) or (max(fx, fy) >= 0.85 and min(fx, fy) >= 0.2 and len(l.gdf) >= NETWORK_MIN_LINES)


NETWORK_MIN_LINES = 2000      # 5.11.0 (A9): a line layer this large that spans the frame one way is a network


def short_lines_markup(plan, l, geoms, keep, t: dict, rep: dict, frame=None) -> str:
    """1.14.0: `symbol.min_length_mm` marks each line feature shorter than that on the sheet with a dot of its own colour
    (the dot is that long across), drawn over the lines, so a 100 km segment on a world map is still seen. Without it, a layer most of whose
    features are under SHORT_LINE_MM gets MAP-CART-039 (WARN) with the two remedies: a minimum length, or the layer listed after the point
    layers so nothing covers it."""
    import shapely
    idx = [i for i in np.where(keep)[0] if geoms[i] is not None and not geoms[i].is_empty]
    if not idx:
        return ""
    lens = shapely.length(np.asarray([geoms[i] for i in idx], dtype=object))
    min_mm = (l.symbol or {}).get("min_length_mm")
    if not min_mm:
        short = float(np.mean(lens < SHORT_LINE_MM))
        if short >= SHORT_LINE_SHARE and _fills_frame(plan, l, frame):
            # 5.11.0 (A9): a street network that fills the frame is short segments by nature, read as a texture, not
            # one by one: no warning, as fit: overlay keeps MAP-CART-009 quiet
            rep.setdefault("short_lines_network", {})[l.id] = round(short, 3)
            return ""
        if short >= SHORT_LINE_SHARE and len(idx) >= 3:
            # 5.21.5 (run day 6 TODO, item 17): a continuous network cut into many segments (ADOT's interstates as 372 pieces) is read as the
            # joined lines it draws: segments that touch are merged and the merged pieces measured
            try:
                merged = shapely.line_merge(shapely.union_all(np.asarray([geoms[i] for i in idx], dtype=object)))
                parts = list(getattr(merged, "geoms", [merged]))
                if parts:
                    short = min(short, float(np.mean(shapely.length(np.asarray(parts, dtype=object)) < SHORT_LINE_MM)))
            except Exception:
                pass
        if short >= SHORT_LINE_SHARE and len(idx) >= 3 and not any(f.get("id") == "MAP-CART-039" and f.get("layer") == l.id for f in plan.findings):
            rep.setdefault("short_lines", {})[l.id] = round(short, 3)
            plan.findings.append({"id": "MAP-CART-039", "severity": "WARN", "layer": l.id,
                                  "message": (f"layer '{l.id}': {short:.0%} of its lines are shorter than {SHORT_LINE_MM} mm at this scale and may not be seen, "
                                              "least of all under point symbols; set symbol.min_length_mm (a dot that long marks each), list the layer "
                                              "after the point layers, or show whole features"), "detail": {"share": round(short, 3)}})
        return ""
    min_mm = float(min_mm)
    classed = l.cls is not None and len(l.cls.assigned) == len(l.gdf)
    assigned = np.asarray(l.cls.assigned) if classed else None
    groups: dict = {}
    for i, ln in zip(idx, lens):
        if ln >= min_mm:
            continue
        ci = int(assigned[i]) if classed else None
        col = (t["no_data"] if ci == -1 else l.colors[ci]) if classed else l.stroke
        c = shapely.centroid(geoms[i])
        groups.setdefault(col, []).append((float(c.x), float(c.y)))
    if not groups:
        return ""
    d = max(min_mm, 2 * float(l.stroke_w_mm))
    out = [f'<path fill="{col}" stroke="{(getattr(l, "casing", None) or {}).get("color") or t["land"]}" stroke-width="0.2" d="'
           + "".join(sd.symbol_paths("circle", [p[0] for p in pts], [p[1] for p in pts], d)) + '"/>' for col, pts in groups.items()]
    rep.setdefault("short_lines", {})[l.id] = sum(len(v) for v in groups.values())
    return f'<g data-short-lines="1">{"".join(out)}</g>'


LINE_NODE_MAX = 3000              # a network look draws its end nodes up to this many; more would be a point layer of their own
LINE_NODE_MIN_MM = 1.2
LINE_NODE_MAX_MM = 3.2
LINE_NODE_SCALE = 1.6             # a node is this many times the width of its line, between the two sizes above


LINE_NODE_AUTO_MAX = 400         # under style.look auto, nodes only up to this many line ends (look: network keeps LINE_NODE_MAX)


RIVER_WORDS = re.compile(r"\b(rivers?|streams?|creeks?|waterways?|brooks?|tributar(?:y|ies)|rios?|r[ií]o|fleuves?|rivi[eè]res?|fl[uü]sse?)\b", re.I)


def river_lines(l) -> bool:
    """5.20.0: whether a line layer is rivers or streams: `water: true` on the layer, its id, title or source says so, or a feature-class
    column (Natural Earth's featurecla, OSM's waterway) names rivers."""
    if getattr(l, "kind", None) != "line":
        return False
    sp = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    if sp.get("water") is True:
        return True
    src = sp.get("source") if isinstance(sp.get("source"), dict) else {}
    words = " ".join(str(x) for x in (l.id, getattr(l, "title", ""), src.get("id"), src.get("path"), src.get("layer"),
                                       (getattr(l, "provenance", None) or {}).get("source")) if x)
    if RIVER_WORDS.search(words.replace("_", " ").replace("-", " ").replace(".", " ")):
        return True
    g = getattr(l, "gdf", None)
    for col in ("featurecla", "waterway"):
        if g is not None and col in g.columns and len(g):
            v = g[col].astype(str).str.lower()
            if v.str.contains("river|stream", regex=True).mean() > 0.5:
                return True
    return False


STREET_PLAN_MIN = 20           # the lines a layer named "streets" or "road" holds before it is read as a street plan


def street_lines(l) -> bool:
    """Whether a line layer is mostly streets, roads or paths (an OpenStreetMap or OpenHistoricalMap `highway` value on most of its lines, or an
    id or title that says so)."""
    g = getattr(l, "gdf", None)
    if g is not None and len(g) and "highway" in g.columns:
        return float(g["highway"].notna().mean()) > 0.5
    if g is not None and len(g) < STREET_PLAN_MIN:
        return False                                 # a road or two by name is a route, not a street plan
    return bool(re.search(r"(?<![a-z])(streets?|roads?|footpaths?|sidewalks?)(?![a-z])", f"{l.id} {getattr(l, 'title', '') or ''}".lower().replace("_", " ")))


def line_nodes_markup(l, geoms, keep, t: dict, rep: dict, auto: bool = False) -> str:
    """The network look's nodes (0.22.0): a dot at each end of each line part, in the line's (class) colour with a casing-coloured edge. Where
    ends meet, one dot: the one of the widest line there. LINE_NODE_SCALE times the line's width, kept between LINE_NODE_MIN_MM and
    LINE_NODE_MAX_MM. Not drawn past LINE_NODE_MAX ends (noted in the report)."""
    import shapely
    classed = l.cls is not None and len(l.cls.assigned) == len(l.gdf)
    assigned = np.asarray(l.cls.assigned) if classed else None
    widths = l.symbol.get("_widths") or []
    edge = (getattr(l, "casing", None) or {}).get("color") or t["land"]
    at: dict = {}                                     # (x, y) rounded to 0.1 mm -> (width, colour) of the widest line ending there
    ends: dict = {}                                   # (x, y) -> how many line ends meet there
    for i in np.where(keep)[0]:
        gm = geoms[i]
        if gm is None or gm.is_empty:
            continue
        ci = int(assigned[i]) if classed else None
        col = (t["no_data"] if ci == -1 else l.colors[ci]) if classed else l.stroke
        w = widths[max(ci, 0)] if (widths and ci is not None) else l.stroke_w_mm
        for pt in getattr(gm, "geoms", [gm]):
            c = shapely.get_coordinates(pt)
            if len(c) < 2:
                continue
            for x, y in (c[0], c[-1]):
                k = (round(float(x), 1), round(float(y), 1))
                ends[k] = ends.get(k, 0) + 1
                if k not in at or w > at[k][0]:
                    at[k] = (w, col)
        if len(at) > LINE_NODE_MAX:
            rep.setdefault("line_nodes", {})[l.id] = f"not drawn: more than {LINE_NODE_MAX:,} line ends"
            return ""
    # 4.1.0: where exactly two ends meet, one line just continues (a canal split into ways, a cable's segments): no node.
    # Nodes are the ends (one line) and the junctions (three or more)
    # ends closer than the line is wide count as one place (two ways that stop a hair apart)
    keys = list(ends)
    if keys:
        from scipy.spatial import cKDTree
        xy = np.array(keys, dtype=float)
        tol = max(0.3, 1.5 * float(l.stroke_w_mm or 0.3))
        tree = cKDTree(xy)
        meet = {k: sum(ends[keys[j]] for j in tree.query_ball_point(xy[i], tol)) for i, k in enumerate(keys)}
    else:
        meet = {}
    passing = [k for k, n in meet.items() if n == 2]
    for k in passing:
        at.pop(k, None)
    if passing:
        rep.setdefault("line_nodes_passing", {})[l.id] = len(passing)
    if auto:
        if len(at) > LINE_NODE_AUTO_MAX:
            rep.setdefault("line_nodes", {})[l.id] = f"not drawn: {len(at):,} line ends, more than style.look auto draws ({LINE_NODE_AUTO_MAX})"
            return ""
    groups: dict = {}
    for (x, y), (w, col) in at.items():
        d = round(min(max(LINE_NODE_SCALE * w, LINE_NODE_MIN_MM), LINE_NODE_MAX_MM), 3)
        groups.setdefault((col, d), []).append((x, y))
    out = []
    for (col, d), pts in sorted(groups.items(), key=lambda kv: kv[0][1]):      # small dots first, the big ones over them
        xs, ys = zip(*sorted(pts))
        out.append(f'<path fill="{col}" stroke="{edge}" stroke-width="0.25" d="' + "".join(sd.symbol_paths("circle", xs, ys, d)) + '"/>')
    rep.setdefault("line_nodes", {})[l.id] = len(at)
    return f'<g data-nodes="1">{"".join(out)}</g>' if out else ""


def image_markup(frame: lo.Frame, im: dict, cls: str, data_layer: str | None = None) -> str:
    """An embedded picture (a raster layer, a relief, a service picture) placed by its box in display coordinates, the way the tile composite is:
    the file has no outside links. The class marks it as a declared raster for the output lint (MAP-OUT-002 INFO, not WARN)."""
    import base64
    x0, y0, x1, y1 = im["bbox"]
    mx0, my1 = frame.to_mm(x0, y0)
    mx1, my0 = frame.to_mm(x1, y1)
    data = base64.b64encode(im["png"]).decode("ascii")
    op = float(im.get("opacity", 1.0))
    opa = f' opacity="{op:g}"' if op < 1 else ""
    dl = f' data-layer="{sd.esc(data_layer)}"' if data_layer else ""
    return (f'<image class="{cls}" x="{float(mx0):.3f}" y="{float(my0):.3f}" width="{float(mx1 - mx0):.3f}" height="{float(my1 - my0):.3f}" '
            f'preserveAspectRatio="none"{opa}{dl} href="data:image/png;base64,{data}"/>')


def contour_markup(l, frame: lo.Frame, rep: dict) -> str:
    """Contours: thin neutral lines, index lines (every `index_every`-th level) heavier and darker. Their labels are placed after the names."""
    geoms, keep = to_sheet(l.gdf, frame, False)
    idx = l.gdf["index"].to_numpy(dtype=bool) if "index" in l.gdf.columns else np.zeros(len(l.gdf), bool)
    out = []
    n = 0
    op = f' stroke-opacity="{sd.num(l.stroke_opacity)}"' if l.stroke_opacity < 1 else ""
    for heavy, col, w in ((False, l.stroke, l.stroke_w_mm), (True, l.symbol.get("index_stroke") or l.stroke, float(l.symbol.get("index_w_mm") or l.stroke_w_mm * 2))):
        sel = np.where(keep & (idx == heavy))[0]
        if not len(sel):
            continue
        out.append(f'<g fill="none" stroke="{col}" stroke-width="{sd.num(w)}" stroke-linecap="round" stroke-linejoin="round"{op} data-contour="{"index" if heavy else "minor"}">')
        for i in sel:
            d = sd.line_path(geoms[i])
            if d:
                out.append(f'<path d="{d}"/>')
                n += 1
        out.append("</g>")
    rep.setdefault("drawn", {})[l.id] = n
    l.symbol["_sheet"] = (geoms, keep)
    return "".join(out)


CONTOUR_LABEL_MIN_LINE_MM = 25.0      # an index line shorter than this on the sheet is not labelled
CONTOUR_LABEL_STRAIGHT_MM = 0.5       # the line under a label may stray this far from the label's baseline
CONTOUR_LABEL_GAP_MM = 70.0           # a long line gets a label about every this many millimetres


def _rot_rect(cx: float, cy: float, w: float, h: float, ang: float) -> Rect:
    a = math.radians(ang)
    ca, sa = abs(math.cos(a)), abs(math.sin(a))
    hw, hh = (w * ca + h * sa) / 2, (w * sa + h * ca) / 2
    return Rect(cx - hw, cy - hh, cx + hw, cy + hh)


def draw_contour_labels(plan: mp.Plan, frame: lo.Frame, taken: list[Rect], fonts: dict, tpl: dict) -> tuple[str, dict]:
    """Elevation along the index contours: the text follows the line (rotated to its direction, kept upright) where a straight enough stretch has
    room, with a land-coloured halo that breaks the line under it. Labels are the lowest priority on the map: they go where nothing else is.
    5.22.0 (run day 5, item 14): every index level is offered a label first (its longest line, tried at sixteen places and a little more bend
    allowed), then the long lines get their further labels; on a mountain the levels above 2,500 m are small tight rings that lost every place
    to the long lines below them and went unlabelled."""
    import shapely
    from shapely.ops import substring
    t = plan.tokens
    out: list[str] = []
    stats = {"lines": 0, "placed": 0}
    floor = body_label_floor(plan, tpl)
    size = max(floor, float(fonts["label"]) - 1.5)
    hmm = size * PT
    ground = t["land"] if plan.basemap else t["background"]
    rect = frame.rect
    taken = list(taken)

    def try_place(ln, txt, col, fracs, straight, want=None) -> bool:
        L = ln.length
        w = tm.width_mm(txt, size, 500, tnum=True) + 1.0
        want = want or max(1, len(fracs))
        tries = [0.0, 0.08, -0.08, 0.16, -0.16, 0.24, -0.24]
        for f0 in fracs:
            for dfr in tries:
                s_ = (f0 + dfr / want) * L
                if s_ - w / 2 < 0 or s_ + w / 2 > L:
                    continue
                p0, p1 = ln.interpolate(s_ - w / 2), ln.interpolate(s_ + w / 2)
                mid = ln.interpolate(s_)
                seg = substring(ln, s_ - w / 2, s_ + w / 2)
                chord = shapely.LineString([(p0.x, p0.y), (p1.x, p1.y)])
                if seg.hausdorff_distance(chord) > straight:
                    continue
                ang = math.degrees(math.atan2(p1.y - p0.y, p1.x - p0.x))
                if ang > 90:
                    ang -= 180
                elif ang < -90:
                    ang += 180
                r = _rot_rect(mid.x, mid.y, w, hmm * 1.1, ang)
                if r.x0 < rect.x0 + 1 or r.x1 > rect.x1 - 1 or r.y0 < rect.y0 + 1 or r.y1 > rect.y1 - 1:
                    continue
                if any(r.hits(q) for q in taken):
                    continue
                out.append(rotated_text(mid.x, mid.y, txt, size, col, ang, ground, max(0.3, hmm * 0.28)))
                taken.append(r.grown(0.5))
                stats["placed"] += 1
                return True
        return False

    for l in plan.layers:
        iso = bool(l.symbol.get("_isolines"))      # 5.23.0 (fixkeys 3): isolines of an interpolated value carry their values too
        if (l.role != "contour" and not iso) or not l.symbol.get("labels", True) or ("_sheet" not in l.symbol and not iso):
            continue
        geoms, keep = l.symbol["_sheet"] if not iso else to_sheet(l.gdf, frame, False)
        idx = l.gdf["index"].to_numpy(dtype=bool) if "index" in l.gdf.columns and not iso else np.full(len(l.gdf), iso)
        elev = l.gdf["elevation" if not iso else "value"].to_numpy(dtype=float)
        texts = dict(enumerate(l.gdf["label"].astype(str))) if iso and "label" in l.gdf.columns else {}
        col = l.symbol.get("index_stroke") or l.stroke
        order = sorted(np.where(keep & idx)[0], key=lambda i: -(geoms[i].length if geoms[i] is not None else 0))
        parts_of = {}
        for i in order:
            g = geoms[i]
            if g is None or g.is_empty:
                continue
            parts_of[i] = sorted(list(g.geoms) if g.geom_type == "MultiLineString" else [g], key=lambda q: -q.length)
        # 5.22.0: one label for each index level first, the highest levels first (they are the shortest lines)
        done_levels: set = set()
        first_at: set = set()
        for i in sorted(parts_of, key=lambda i: -elev[i]):
            if elev[i] in done_levels:
                continue
            txt = texts.get(i) or f"{elev[i]:,.0f}"
            w = tm.width_mm(txt, size, 500, tnum=True) + 1.0
            for k_, ln in enumerate(parts_of[i]):
                if ln.length < max(3.0 * w, 8.0):
                    break
                if try_place(ln, txt, col, [(k + 0.5) / 16 for k in range(16)], CONTOUR_LABEL_STRAIGHT_MM * 2.0):
                    done_levels.add(elev[i])
                    first_at.add((i, k_))
                    break
        stats["levels"] = len({float(elev[i]) for i in parts_of})
        stats["levels_labelled"] = len(done_levels)
        for i in order:
            if i not in parts_of:
                continue
            for k_, ln in enumerate(parts_of[i]):
                L = ln.length
                if L < CONTOUR_LABEL_MIN_LINE_MM:
                    continue
                stats["lines"] += 1
                if (i, k_) in first_at and L < 2 * CONTOUR_LABEL_GAP_MM:
                    continue                             # labelled in the first pass, and not long enough for a second label
                txt = texts.get(i) or f"{elev[i]:,.0f}"
                want = max(1, int(L // CONTOUR_LABEL_GAP_MM))
                for f0 in [(k + 0.5) / want for k in range(want)]:
                    try_place(ln, txt, col, [f0], CONTOUR_LABEL_STRAIGHT_MM, want)
    return '<g class="gm-contour-labels">' + "".join(out) + "</g>", stats


def rotated_text(cx: float, cy: float, s: str, size_pt: float, fill: str, ang: float, halo: str, halo_w: float) -> str:
    """Text centred on (cx, cy) along a direction `ang` degrees (sheet y down), with a halo; the baseline sits a third of the cap height below the line."""
    size = size_pt * PT
    tr = f'transform="rotate({sd.num(ang)} {sd.num(cx)} {sd.num(cy)})"'
    attrs = f'class="gm-t gm-num" x="{sd.num(cx)}" y="{sd.num(cy + size * 0.35)}" font-size="{sd.num(size)}" font-weight="500" text-anchor="middle" {tr}'
    body = sd.esc(s)
    return (f'<text {attrs} fill="{halo}" stroke="{halo}" stroke-width="{sd.num(halo_w)}" stroke-linejoin="round">{body}</text>'
            f'<text {attrs} fill="{fill}" data-name="contour">{body}</text>')


def _ramp_color_at(stops: list, pos: float) -> str:
    """The ramp's own stop nearest a position (no colour is made up: the brand lint allows only declared and derived colours)."""
    i = int(round(pos * (len(stops) - 1)))
    return stops[max(0, min(len(stops) - 1, i))]


def draw_tiles(plan: mp.Plan, frame: lo.Frame, b: dict) -> str:
    """The prepared tile composite, placed by its Web Mercator box. It is embedded, so the file has no outside links."""
    import base64
    im = b["image"]
    x0, y0, x1, y1 = im.get("bbox") or im["bbox_3857"]           # 1.11.0: `bbox` is a composite warped to the map's own CRS
    mx0, my1 = frame.to_mm(x0, y0)
    mx1, my0 = frame.to_mm(x1, y1)
    raw = Path(im["path"]).read_bytes()
    import map_look
    how = map_look.tile_treatment(plan.spec, getattr(plan, "look", "classic"))
    if how != "none":                                 # 0.20.0: the tiles step back behind the data, in the brand's ground (basemap.treatment)
        raw = map_look.treat_tiles(raw, plan.tokens["land"], how)
    data = base64.b64encode(raw).decode("ascii")
    op = (plan.spec.get("basemap") or {}).get("opacity")
    opa = f' opacity="{float(op):g}"' if op is not None and float(op) < 1 else ""
    return (f'<image class="gm-base gm-base-tiles" x="{float(mx0):.3f}" y="{float(my0):.3f}" width="{float(mx1 - mx0):.3f}" height="{float(my1 - my0):.3f}" '
            f'preserveAspectRatio="none"{opa} href="data:image/png;base64,{data}"/>')


def draw_basemap(plan: mp.Plan, frame: lo.Frame, ground_opacity: float = 1.0) -> str:
    t = plan.tokens
    out = []
    # 5.25.13 (run 20, issue 60-7): a map of a past period (historical_map) drew today's country lines under the realms of 100 CE; on such a
    # map the bundled ground draws land and water only unless basemap.bundled says full
    lines_off = mp.bundled_mode(plan.spec) == "land" or (mp.bundled_mode(plan.spec) == "auto" and historical_map(plan))
    for b in plan.basemap:
        if b["kind"] == "tiles":
            out.append(draw_tiles(plan, frame, b))
            continue
        if b["kind"] == "ground_image":                   # 3.7.0 (C5): a projection with cuts: the ground by inverse projection
            out.append(image_markup(frame, b["ground"], "gm-base gm-base-ground"))
            continue
        if b["kind"] == "hillshade":                      # relief: above the land, countries and states; under the lakes and every layer (M12)
            out.append(image_markup(frame, b["image"], "gm-base gm-relief", data_layer=b.get("layer_id")))
            continue
        if b["kind"] == "boundary" and lines_off:
            continue
        if b["kind"] == "boundary":                       # 1.10.0: border lines of a vector-tile ground (states thinner than countries)
            geoms, keep = to_sheet(b["gdf"], frame, False)
            sw = 0.16 if b.get("class") == "country" else 0.12
            out.append(f'<g class="gm-base gm-base-boundary" fill="none" stroke="{t["frame"]}" stroke-width="{sw}" stroke-linejoin="round" stroke-linecap="round">')
            out += [f'<path d="{d}"/>' for d in (sd.line_path(geoms[i]) for i in np.where(keep)[0]) if d]
            out.append("</g>")
            continue
        poly = True
        geoms, keep = to_sheet(b["gdf"], frame, poly)
        if b["kind"] in ("lake", "ocean"):
            fill, stroke, sw = t["water"], t["water"], 0.1
        elif b["kind"] == "land":
            fill, stroke, sw = t["land"], "none", 0.0
        elif b["kind"] == "state":
            fill, stroke, sw = t["land"], t["frame"], 0.14
        else:
            fill, stroke, sw = t["land"], t["frame"], 0.16
        if lines_off and b["kind"] in ("state", "country"):     # 1.21.0: basemap.bundled: land, no boundary lines
            stroke, sw = "none", 0.0
        gop = f' fill-opacity="{sd.num(ground_opacity)}"' if ground_opacity < 1 and b["kind"] not in ("lake", "ocean") else ""   # 1.4.0: paper shows through
        inner = None
        if b["kind"] in ("state", "country") and stroke != "none" and _coast_from_finer(plan) and _sea_in_frame(geoms, keep, frame):
            # 5.24.3 (run day 12, i034.12 / i034.27): at a large scale over a finer coast (relief, or a detailed land layer), a country's or
            # a state's outline along the sea is a generalised coast drawn over the real one: a grey line crossed Santorini's land and sea
            # and ran through the water round Ios. Only the borders between units are stroked; the coast is the land's own edge
            inner = _inner_borders([geoms[i] for i in np.where(keep)[0]])
            stroke_ = stroke
            stroke, sw_inner, sw = "none", sw, 0.0
        out.append(f'<g class="gm-base gm-base-{b["kind"]}" fill="{fill}"{gop} stroke="{stroke}" stroke-width="{sw}" stroke-linejoin="round" fill-rule="evenodd">')
        ds = [d for d in (sd.polygon_path(geoms[i]) for i in np.where(keep)[0]) if d]
        if ground_opacity < 1 and b["kind"] in ("lake", "ocean") and ds:
            # 5.25.17 (run 24, item 70): on a paper pack the open sea is the water colour over the paper, and a harbour that is a polygon of its
            # own was the bare colour: a flat violet wedge in the river. It is laid on the paper as the sea is
            out.append('<g fill="url(#gm-paper)" stroke="none">' + "".join(f'<path d="{d}"/>' for d in ds) + "</g>")
            out.append(f'<g fill-opacity="{sd.num(PAPER_WATER_OPACITY)}" stroke="none">' + "".join(f'<path d="{d}"/>' for d in ds) + "</g>")
        else:
            out += [f'<path d="{d}"/>' for d in ds]
        out.append("</g>")
        if inner is not None and not inner.is_empty:
            d = sd.line_path(inner)
            if d:
                out.append(f'<g class="gm-base gm-base-{b["kind"]}-borders" fill="none" stroke="{stroke_}" stroke-width="{sw_inner}" stroke-linejoin="round"><path d="{d}"/></g>')
    return "".join(out)


RASTER_OUTLINE_MIN_OPACITY = 0.6
PAPER_WATER_OPACITY = 0.55     # the sea's colour over a pack's paper


def raster_outline_overlay(plan: mp.Plan, frame: lo.Frame) -> str:
    """5.25.11 (run 17, issue i): an opaque raster (an ERA5 anomaly grid, a land-cover picture) is drawn over the ground, so the coast and the
    country and state borders under it vanished and the map located nothing. They are stroked again over the picture, thin and in the frame
    colour (the land is not filled again). A see-through raster (opacity under RASTER_OUTLINE_MIN_OPACITY), no raster, a ground drawn
    without lines (basemap.bundled: land) or `basemap.outline_over_raster: false` draws nothing."""
    rs = [l for l in plan.layers if l.kind == "raster" and (l.raster or {}).get("image") and not getattr(l, "legend_only", False)
          and float(((l.raster or {}).get("image") or {}).get("opacity", 1.0)) * float(getattr(l, "group_opacity", 1.0) or 1.0) >= RASTER_OUTLINE_MIN_OPACITY]
    if not rs or not plan.basemap or mp.bundled_mode(plan.spec) == "land":
        return ""
    if ((plan.spec or {}).get("basemap") or {}).get("outline_over_raster") is False:
        return ""
    t = plan.tokens
    out = []
    for b in plan.basemap:
        if b["kind"] not in ("land", "country", "state", "boundary") or b.get("gdf") is None:
            continue
        geoms, keep = to_sheet(b["gdf"], frame, b["kind"] != "boundary")
        sw = 0.12 if b["kind"] in ("state",) or b.get("class") == "state" else 0.16
        ds = []
        shown = np.where(keep)[0]
        if b["kind"] in ("state", "country") and _coast_from_finer(plan) and _sea_in_frame(geoms, keep, frame):
            # 5.25.15 (run 22, item 64): over Great Britain's elevation the generalised country outline cut across Fife and the Tay beside the
            # OSM coast; as under the layers, only the borders between units are stroked, the coast is the finer land's
            inner = _inner_borders([geoms[i] for i in shown])
            d = sd.line_path(inner) if inner is not None and not inner.is_empty else ""
            ds, shown = ([f'<path d="{d}"/>'] if d else []), []
        for i in shown:
            g = geoms[i]
            d = sd.line_path(g.boundary if b["kind"] != "boundary" else g)
            if d:
                ds.append(f'<path d="{d}"/>')
        if ds:
            out.append(f'<g class="gm-base-over gm-base-over-{b["kind"]}" fill="none" stroke="{t["frame"]}" stroke-width="{sw}" '
                       f'stroke-linejoin="round" stroke-linecap="round">' + "".join(ds) + "</g>")
    return "".join(out)


COAST_FINE_MAX_DENOMINATOR = 2_000_000


def _coast_from_finer(plan) -> bool:
    """Whether the map is at a scale where a generalised country outline misdraws the coast (larger than 1:2,000,000) and something finer
    draws the land: the relief, or a land layer of the ground. The classic look keeps its 0.16 outlines."""
    if getattr(plan, "look", "") == "classic":
        return False
    try:
        if mp.scale_denominator(plan) >= COAST_FINE_MAX_DENOMINATOR:
            return False
    except Exception:  # noqa: BLE001 - no scale: as before
        return False
    kinds = {b.get("kind") for b in plan.basemap or []}
    return bool(kinds & {"hillshade", "land", "ground_image", "tiles"})


def _sea_in_frame(geoms, keep, frame, share: float = 0.02) -> bool:
    """Whether at least `share` of the map frame lies outside the units (sea or a neighbour not drawn): an inland map has no coast to
    misdraw, so its outlines stay as they were."""
    import shapely
    try:
        box = shapely.box(frame.rect.x0, frame.rect.y0, frame.rect.x1, frame.rect.y1)
        gs = [geoms[i] for i in np.where(keep)[0] if geoms[i] is not None and not geoms[i].is_empty]
        if not gs:
            return False
        cov = float(shapely.union_all(shapely.make_valid(np.asarray(gs, dtype=object))).intersection(box).area)
        return cov < (1 - share) * float(box.area)
    except Exception:  # noqa: BLE001 - not measurable: the outlines as they were
        return False


def _inner_borders(geoms):
    """The borders between polygons (each shared edge once), in sheet millimetres: every boundary less the outer edge of their union."""
    import shapely
    gs = [g for g in geoms if g is not None and not g.is_empty]
    if len(gs) < 2:
        return shapely.LineString()
    try:
        allb = shapely.union_all([g.boundary for g in gs])
        outer = shapely.union_all(gs).boundary.buffer(0.05)
        diff = allb.difference(outer)
        parts = [p for p in shapely.get_parts(shapely.get_parts(diff)) if p.geom_type == "LineString" and not p.is_empty]
        return shapely.MultiLineString(parts) if parts else shapely.LineString()
    except Exception:  # noqa: BLE001 - a geometry the overlay cannot take: no borders rather than the coast
        return shapely.LineString()


# ---------------------------------------------------------------------------------------------------------------- graticule
GRAT_STEPS = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 20, 30)


def graticule_label_point(kind: str, pts: list):
    """Where a graticule line's label goes among the points where it meets the frame: a meridian is labelled on the bottom edge (the largest
    y in sheet millimetres; the old rule took the smallest and put every longitude on the top edge), a parallel on the left edge (smallest x)."""
    return max(pts, key=lambda q: q.y) if kind == "lon" else min(pts, key=lambda q: q.x)


def graticule(plan: mp.Plan, frame: lo.Frame, spec_el: dict, fonts: dict, obstacles: list[Rect] | None = None) -> tuple[str, list[Rect]]:
    """The graticule lines and their edge labels; a label is not drawn where an overlay (the scale bar, the legend) already sits."""
    from pyproj import Transformer
    import shapely
    t = plan.tokens
    wgs = mp._wgs84_extent(plan)
    span = min(wgs[2] - wgs[0], (wgs[3] - wgs[1]) * 1.4)
    interval = spec_el.get("interval")
    if not interval or interval == "auto":
        want = span / 5.0
        interval = next((s for s in GRAT_STEPS if s >= want), GRAT_STEPS[-1])
    interval = float(interval)
    lon0, lon1 = np.floor(wgs[0] / interval) * interval, np.ceil(wgs[2] / interval) * interval
    lat0, lat1 = np.floor(wgs[1] / interval) * interval, np.ceil(wgs[3] / interval) * interval
    tr = Transformer.from_crs("EPSG:4326", plan.crs, always_xy=True)
    lines = []
    for lon in np.arange(lon0, lon1 + interval / 2, interval):
        lats = np.linspace(max(lat0 - interval, -89.9), min(lat1 + interval, 89.9), 60)
        lines.append(("lon", float(lon), tr.transform(np.full_like(lats, lon), lats)))
    for lat in np.arange(lat0, lat1 + interval / 2, interval):
        lons = np.linspace(lon0 - interval, lon1 + interval, 60)
        lines.append(("lat", float(lat), tr.transform(lons, np.full_like(lons, lat))))
    rect = frame.rect
    box = shapely.box(rect.x0, rect.y0, rect.x1, rect.y1)
    style = spec_el.get("style", "dashed")                     # 0.15.0: dashed (the default), solid or dotted
    dash = {"solid": "", "dotted": ' stroke-dasharray="0.15 0.6" stroke-linecap="round"'}.get(style, ' stroke-dasharray="0.6 0.9"')
    width = {"solid": 0.1, "dotted": 0.2}.get(style, 0.12)
    out = [f'<g class="gm-graticule" data-style="{sd.esc(style)}" fill="none" stroke="{t["frame"]}" stroke-width="{width}"{dash}>']
    labels = []
    pt = fonts["label"]
    for kind, val, (xs, ys) in lines:
        ok = np.isfinite(xs) & np.isfinite(ys)
        if ok.sum() < 2:
            continue
        mx, my = frame.to_mm(xs[ok], ys[ok])
        ln = shapely.LineString(np.column_stack([mx, my]))
        seg = ln.intersection(box)
        if seg.is_empty:
            continue
        d = sd.line_path(seg) if seg.geom_type in ("LineString", "MultiLineString") else ""
        if d:
            out.append(f'<path d="{d}"/>')
        edge = ln.intersection(box.boundary)
        pts = [edge] if edge.geom_type == "Point" else list(getattr(edge, "geoms", []))
        pts = [p for p in pts if p.geom_type == "Point"]
        if pts:
            p = graticule_label_point(kind, pts)
            hemi = ("E" if val >= 0 else "W") if kind == "lon" else ("N" if val >= 0 else "S")
            txt = f"{abs(val):g}°{hemi}"
            labels.append((kind, p.x, p.y, txt))
    out.append("</g>")
    if spec_el.get("labels", True) is False:                 # 0.15.0: the lines without their edge labels
        return "".join(out), []
    taken: list[Rect] = [o.grown(0.6) for o in (obstacles or [])]
    lab_rects: list[Rect] = []
    lab = []
    for kind, x, y, txt in labels:
        w = tm.width_mm(txt, pt, 400, tnum=True)
        h = pt * PT
        if kind == "lon":                      # on the bottom edge, label sits just inside
            if abs(y - rect.y1) > 1.0 and abs(y - rect.y0) > 1.0:
                continue
            at_bottom = abs(y - rect.y1) <= 1.0
            r = Rect(x - w / 2, (rect.y1 - h - 1.2) if at_bottom else rect.y0 + 1.0, x + w / 2, (rect.y1 - 1.0) if at_bottom else rect.y0 + h + 1.2)
            if r.x0 < rect.x0 + 1 or r.x1 > rect.x1 - 1:
                continue
            tx, ty, anchor = x, r.y1 - 0.4, "middle"
        else:
            if abs(x - rect.x0) > 1.0 and abs(x - rect.x1) > 1.0:
                continue
            at_left = abs(x - rect.x0) <= 1.0
            r = Rect((rect.x0 + 1.2) if at_left else rect.x1 - w - 1.2, y - h - 0.3, (rect.x0 + 1.2 + w) if at_left else rect.x1 - 1.2, y - 0.3 + 0.2)
            if r.y0 < rect.y0 + 1 or r.y1 > rect.y1 - 1:
                continue
            tx, ty, anchor = (r.x0, y - 0.6, "start") if at_left else (r.x1, y - 0.6, "end")
        if any(r.hits(q) for q in taken):
            continue
        taken.append(r)
        lab_rects.append(r)
        lab.append(sd.text(tx, ty, txt, pt, t["label"], anchor=anchor, num_cls=True, halo=t["label_halo"], halo_w=0.5))
    return "".join(out) + "".join(lab), lab_rects


# ---------------------------------------------------------------------------------------------------------------- elements
KEY_MIN_CONTRAST = 1.35       # 1.16.0: a key this close to the legend's ground is outlined in the label colour


def key_edge(fill, stroke, ground: str, label: str) -> tuple[str, bool]:
    """The edge a legend key is drawn with: its own, unless the key and its edge both nearly vanish on the legend's ground (a light-neutral
    antenna on a light legend), when it is the label colour. -> (edge, outlined)."""
    import colorlib as cl
    try:
        faint = isinstance(fill, str) and fill.startswith("#") and cl.contrast(fill, ground) < KEY_MIN_CONTRAST
        weak = not stroke or stroke == "none" or (isinstance(stroke, str) and stroke.startswith("#") and cl.contrast(stroke, ground) < KEY_MIN_CONTRAST)
    except Exception:  # noqa: BLE001 - a colour colorlib cannot read keeps its own edge
        return stroke, False
    return (label, True) if faint and weak else (stroke, False)


def draw_legend(blocks: list[dict], fit: dict, x: float, y: float, t: dict, header: str | None = None, frame: "bool | str" = True) -> str:
    """The legend. `header` is the legend's own title (elements.legend.title, 0.15.0); `frame: false` drops the panel behind it, so the
    legend sits on the map with its labels haloed by the panel colour's absence (the layout still keeps its room)."""
    size = fit["size"]
    lpt, tpt = fit["label_pt"], fit["label_pt"] + 1.0
    if isinstance(frame, str) and frame in ("ruled", "cartouche"):      # 1.4.0 (R2-ORN): elements.legend.frame
        import ornaments
        panel = ornaments.legend_frame(frame, x, y, size["width"], size["height"], t)
    else:
        panel = sd.rect(x, y, size["width"], size["height"], t["legend_bg"], t["legend_frame"], 0.2) if frame else ""
    out = [f'<g class="gm-legend" role="group" aria-label="Legend"{"" if frame else " data-frame=" + chr(34) + "none" + chr(34)}>', panel]
    cx = x + lg.PAD_MM
    cy0 = y + lg.PAD_MM
    if header:
        out.append(sd.text(cx, cy0 + tpt * PT * 0.85, header, tpt + 0.5, t["label"], weight=700))
        cy0 += tm.line_height_mm(tpt + 0.5) + 1.5
    wrap = bool(fit.get("wrap") or size.get("wrap"))
    for ci, idxs in enumerate(size["columns"]):
        cy = cy0
        for bi in idxs:
            b = blocks[bi]
            if b.get("title"):
                tl = lg.title_lines(b, lpt, tpt, wrap)      # 1.2.0: wrapped long titles
                for li, line in enumerate(tl):
                    out.append(sd.text(cx, cy + tpt * PT * 0.85 + li * tm.line_height_mm(tpt), line, tpt, t["label"], weight=600))
                cy += tm.line_height_mm(tpt) * len(tl) + 1.0
            if b["kind"] in ("ramp", "image"):                # a continuous bar, or the service's own legend picture (M12)
                cy = draw_legend_special(out, b, cx, cy, lpt, t)
                cy += lg.BLOCK_GAP_MM
                continue
            if b["kind"] == "bivariate" or (b["kind"] == "proportional" and b.get("nested")):     # M15 keys (legend_draw)
                kop, k0 = float(b.get("key_opacity", 1.0)), len(out)
                cy = (ld.bivariate_key if b["kind"] == "bivariate" else ld.nested_key)(out, b, cx, cy, lpt, t)
                if kop < 1 and len(out) > k0:
                    out.insert(k0, f'<g opacity="{sd.num(kop)}" data-emphasis="key">')
                    out.append("</g>")
                cy += lg.BLOCK_GAP_MM
                continue
            cmode = lg.counts_mode(b)                        # 1.22.0: the key shows how the data is spread: features per class
            if cmode:
                c_x0 = cx + lg.label_column_width(b, lpt, wrap) + lg.COUNT_GAP_MM
                c_x1 = cx + lg.label_column_width(b, lpt, wrap) + lg.counts_width(b, lpt)
                c_max = max((int(i_.get("count") or 0) for i_ in b["items"]), default=0) or 1
            heads = lg.group_heading_at(b)
            for i_it, it in enumerate(b["items"]):
                if i_it in heads:                             # 5.5.0: the group's heading, then its classes
                    out.append(sd.text(cx, cy + lpt * PT * 0.85, heads[i_it], lpt, t["label"], weight=600))
                    cy += tm.line_height_mm(lpt) + lg.ROW_GAP_MM
                ih = lg.item_height(it, lpt, wrap)            # 1.21.0: a wrapped label's lines set the row
                mid = cy + ih / 2
                icon_w = max(lg.SWATCH_W_MM, it.get("size_mm", 0) + 1.5)
                k0 = len(out)
                if b["kind"] in ("classes", "categories", "polygons") and it.get("dot"):
                    # 5.20.0: the layer's own row for its areas drawn as dots, the solid dot as the map draws it, centred on the swatch
                    out.append(f'<path data-solid="1" d="{sd.symbol_path("circle", cx + lg.SWATCH_W_MM / 2, mid, max(float(it["size_mm"]), POINT_KEY_MIN_MM))}" '
                               f'fill="{it["fill"]}" stroke="{it["stroke"]}" stroke-width="0.12"/>')
                elif b["kind"] in ("classes", "categories") and it.get("shape") and b.get("point_keys"):
                    # 5.22.0 (run day 3, item 7; run day 8): a classed point layer's class keyed as the symbol it is drawn as, not a square
                    ksz = max(float(it.get("size_mm") or 0), POINT_KEY_MIN_MM)
                    op = float(it.get("opacity", 1.0))
                    edge, thick = key_edge(it["fill"], it["stroke"], t["legend_bg"] if frame else t["background"], t["label"])
                    out.append(f'<path data-key="point" d="{sd.symbol_path(it["shape"], cx + icon_w / 2, mid, ksz)}" fill="{it["fill"]}" stroke="{edge}" '
                               f'stroke-width="{0.2 if thick else 0.12}"' + (f' fill-opacity="{sd.num(op)}"' if op < 1 else "") + "/>")
                elif b["kind"] in ("classes", "categories", "polygons"):
                    op = float(it.get("opacity", 1.0))
                    opa = f'fill-opacity="{sd.num(op)}"' if op < 1 else ""
                    sw = b.get("swatch")
                    if sw in ("hexagon", "square"):          # a hexbin or grid key is drawn in the cell's own shape (M11)
                        d = swatch_path(sw, cx + icon_w / 2, mid, lg.SWATCH_H_MM)
                        if it.get("outline"):                # 2.6.0 (H-09): the empty class of an H3 grid is keyed as the outline it is drawn as
                            out.append(f'<path d="{d}" fill="none" stroke="{it["stroke"]}" stroke-width="{sd.num(float(it.get("width_mm") or 0.25))}" stroke-linejoin="round"/>')
                        else:
                            out.append(f'<path d="{d}" fill="{it["fill"]}" stroke="{it["stroke"]}" stroke-width="0.15" stroke-linejoin="round"{" " + opa if opa else ""}/>')
                    elif it.get("outline") or it.get("dash") or it.get("stroke_opacity") is not None:
                        # 1.2.0 (9): an outline layer's swatch is its edge, as drawn: no land box, its width, dash and strength
                        sw_w = min(max(float(it.get("width_mm") or 0.3), 0.15), 0.8)
                        extra = (f' stroke-dasharray="{sd.esc(it["dash"])}"' if it.get("dash") else "") + \
                                (f' stroke-opacity="{sd.num(it["stroke_opacity"])}"' if it.get("stroke_opacity") is not None else "")
                        fill_ = it["fill"] if not it.get("outline") else "none"
                        if fill_ != "none" and op < 1:
                            out.append(sd.rect(cx, mid - lg.SWATCH_H_MM / 2, lg.SWATCH_W_MM, lg.SWATCH_H_MM, t["land"]))
                        x0, y0 = cx + sw_w / 2, mid - lg.SWATCH_H_MM / 2 + sw_w / 2
                        out.append(f'<rect x="{sd.num(x0)}" y="{sd.num(y0)}" width="{sd.num(lg.SWATCH_W_MM - sw_w)}" height="{sd.num(lg.SWATCH_H_MM - sw_w)}" '
                                   f'fill="{fill_}"{" " + opa if opa and fill_ != "none" else ""} stroke="{it["stroke"]}" stroke-width="{sd.num(sw_w)}"{extra}/>')
                    else:
                        if op < 1:                          # the swatch shows the fill as the map draws it: see-through, over the land color
                            # 5.24.3 (i034.20, i033.11): or over what it is drawn over (the sea, the layer under it)
                            out.append(sd.rect(cx, mid - lg.SWATCH_H_MM / 2, lg.SWATCH_W_MM, lg.SWATCH_H_MM, it.get("ground") or t["land"]))
                            go = it.get("ground_over")
                            if isinstance(go, dict) and go.get("fill"):   # 5.25.13 (58-13): the see-through layer under it, as drawn
                                out.append(sd.rect(cx, mid - lg.SWATCH_H_MM / 2, lg.SWATCH_W_MM, lg.SWATCH_H_MM, go["fill"], "none", 0.0,
                                                   f'fill-opacity="{float(go.get("opacity", 1.0)):g}"'))
                            if it.get("relief"):            # 3.4.0: over a hillshade the swatch shows the lit and the shaded side
                                y0_, y1_ = mid - lg.SWATCH_H_MM / 2, mid + lg.SWATCH_H_MM / 2
                                out.append(f'<path d="M{sd.num(cx + lg.SWATCH_W_MM)} {sd.num(y0_)}L{sd.num(cx + lg.SWATCH_W_MM)} {sd.num(y1_)}L{sd.num(cx)} {sd.num(y1_)}Z" '
                                           f'fill="{t["label"]}" fill-opacity="0.28"/>')
                        edge, thick = key_edge(it["fill"], it["stroke"], t["legend_bg"] if frame else t["background"], t["label"])
                        out.append(sd.rect(cx, mid - lg.SWATCH_H_MM / 2, lg.SWATCH_W_MM, lg.SWATCH_H_MM, it["fill"], edge, 0.25 if thick else 0.15, opa))
                        if it.get("pattern"):                       # the class's hatch over its colour (M15)
                            out.append(ld.swatch_pattern(it, cx, mid - lg.SWATCH_H_MM / 2, lg.SWATCH_W_MM, lg.SWATCH_H_MM, t, b["layer"]))
                elif b["kind"] == "swatches":                 # a MapServer legend: the server's own swatch picture, the label in Inter (M12)
                    s = float(it.get("size_mm", lg.SWATCH_IMG_MM))
                    op = float(it.get("opacity", 1.0))
                    opa = f' opacity="{op:g}"' if op < 1 else ""
                    out.append(f'<image class="gm-legend-img" x="{sd.num(cx + (icon_w - s) / 2)}" y="{sd.num(mid - s / 2)}" width="{sd.num(s)}" height="{sd.num(s)}"{opa} '
                               f'preserveAspectRatio="xMidYMid meet" href="{it["href"]}"/>')
                elif b["kind"] == "lines":
                    dash = f' stroke-dasharray="{sd.esc(it["dash"])}"' if it.get("dash") else ""
                    out.append(f'<path d="M{sd.num(cx)} {sd.num(mid)}h{sd.num(lg.SWATCH_W_MM)}" stroke="{it["stroke"]}" stroke-width="{sd.num(it["width_mm"])}" fill="none" stroke-linecap="round"{dash}/>')
                else:
                    # 3.4.0: a point's key is at least POINT_KEY_MIN_MM (a 0.7 mm tree dot could not be read in the key); the map keeps its size
                    ksz = max(float(it["size_mm"]), float(it.get("key_min_mm") or POINT_KEY_MIN_MM))
                    if it.get("hollow"):                     # 3.4.0: a hollow point is keyed as the ring it is drawn as
                        ring = float(it.get("ring_mm") or 0.35)
                        out.append(f'<path d="{sd.symbol_path(it["shape"], cx + icon_w / 2, mid, max(ksz - ring, ring))}" fill="none" stroke="{it["fill"]}" stroke-width="{sd.num(ring)}"/>')
                    else:
                        edge, thick = key_edge(it["fill"], it["stroke"], t["legend_bg"] if frame else t["background"], t["label"])
                        solid_ = ' data-solid="1"' if it.get("solid") else ""        # 5.17.0: a dot keyed as the solid dot it is drawn as
                        if float(it.get("opacity", 1.0)) < 1:         # 5.22.0: the dimmed rest of a highlighted layer, at the map's strength
                            solid_ += f' fill-opacity="{sd.num(float(it["opacity"]))}"'
                        out.append(f'<path{solid_} d="{sd.symbol_path(it["shape"], cx + icon_w / 2, mid, ksz)}" fill="{it["fill"]}" stroke="{edge}" stroke-width="{0.2 if thick else 0.12}"/>')
                kop = float(b.get("key_opacity", 1.0))
                if kop < 1 and len(out) > k0:                # 1.13.0: a supporting or background layer's key at the layer's own strength
                    out.insert(k0, f'<g opacity="{sd.num(kop)}" data-emphasis="key">')
                    out.append("</g>")
                il = lg.item_lines(it["label"], lpt, wrap or bool(it.get("wrap")))
                lh = tm.line_height_mm(lpt)
                for li, line in enumerate(il):
                    out.append(sd.text(cx + icon_w + 2.0, mid - (len(il) - 1) * lh / 2 + li * lh + lpt * PT * 0.35, line, lpt, t["label"], num_cls=True))
                if cmode and it.get("count") is not None:
                    if cmode == "bars":
                        bw = max(lg.COUNT_BAR_W_MM * int(it["count"]) / c_max, 0.25 if int(it["count"]) else 0.0)
                        out.append(f'<rect class="gm-legend-count" x="{sd.num(c_x0)}" y="{sd.num(mid - lg.COUNT_BAR_H_MM / 2)}" width="{sd.num(bw)}" '
                                   f'height="{sd.num(lg.COUNT_BAR_H_MM)}" fill="{t["label"]}" fill-opacity="0.35"/>')
                    out.append(sd.text(c_x1, mid + (lpt - 1) * PT * 0.35, lg.count_text(it), lpt - 1, t["label"], anchor="end", num_cls=True))
                cy += ih + lg.ROW_GAP_MM
            for line in lg.note_lines(b, lpt):               # the block's note (a hexbin's resolution and edge length), in the room block_size reserves
                npt = lpt - 1
                out.append(sd.text(cx, cy + npt * PT * 0.85, line, npt, t["label"], num_cls=True))
                cy += tm.line_height_mm(npt)
            cy += lg.gap_after(blocks, bi) - lg.ROW_GAP_MM
        cx += size["col_widths"][ci] + lg.COL_GAP_MM
        cx = cx
    out.append("</g>")
    return "".join(out)


def draw_legend_special(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict) -> float:
    """A ramp block (one gradient through the brand ramp's tokens, ticks and labels under it) or an image block (the picture, scaled). -> the y below it."""
    if b["kind"] == "ramp":
        items = b["items"]
        first = tm.width_mm(items[0]["label"], lpt, 400, tnum=True) if items else 0.0
        x0 = cx + first / 2
        w, h = float(b.get("w_mm") or lg.RAMP_W_MM), lg.RAMP_H_MM
        gid = f"gm-ramp-{re.sub(r'[^A-Za-z0-9_-]', '-', str(b['layer']))}"
        stops = b["stops"]
        full_at = b.get("alpha_full_at")               # 0.20.0: value by alpha; the bar fades in the same way the surface does
        stop_list = [(i / (len(stops) - 1), c) for i, c in enumerate(stops)]
        if full_at:
            stop_list = sorted(stop_list + [(float(full_at), _ramp_color_at(stops, float(full_at)))])
        out.append(f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="0">'
                   + "".join(f'<stop offset="{sd.num(o)}" stop-color="{c}"' + (f' stop-opacity="{sd.num(min(1.0, o / float(full_at)))}"' if full_at and o < full_at else "")
                             + "/>" for o, c in stop_list) + "</linearGradient></defs>")
        op = float(b.get("opacity", 1.0))
        if op < 1 or full_at:                                       # the bar shows the colours as the map draws them: see-through, over the land
            out.append(sd.rect(x0, cy, w, h, t["land"]))
        opa = f'fill-opacity="{sd.num(op)}"' if op < 1 else ""
        out.append(sd.rect(x0, cy, w, h, f"url(#{gid})", t["legend_frame"], 0.15, opa))
        for it in items:
            x = x0 + w * float(it["pos"])
            out.append(f'<path d="M{sd.num(x)} {sd.num(cy + h)}v0.8" stroke="{t["label"]}" stroke-width="0.15" fill="none"/>')
            out.append(sd.text(x, cy + h + 0.8 + lpt * PT * 0.95, it["label"], lpt, t["label"], anchor="middle", num_cls=True))
        cy += h + 0.8 + tm.line_height_mm(lpt)
    else:
        for it in b["items"]:
            out.append(f'<image class="gm-legend-img" x="{sd.num(cx)}" y="{sd.num(cy)}" width="{sd.num(it["w_mm"])}" height="{sd.num(it["h_mm"])}" '
                       f'preserveAspectRatio="xMinYMin meet" href="{it["href"]}"/>')
            cy += float(it["h_mm"]) + lg.ROW_GAP_MM
    for line in lg.note_lines(b, lpt):
        npt = lpt - 1
        out.append(sd.text(cx, cy + npt * PT * 0.85, line, npt, t["label"], num_cls=True))
        cy += tm.line_height_mm(npt)
    return cy


def swatch_path(shape: str, cx: float, cy: float, h: float) -> str:
    """A legend key in a cell's shape, `h` mm tall and centred on (cx, cy): a flat-topped hexagon (as H3 draws them, near enough) or a square."""
    if shape == "square":
        s = h / 2
        return f"M{sd.num(cx - s)} {sd.num(cy - s)}h{sd.num(2 * s)}v{sd.num(2 * s)}h{sd.num(-2 * s)}Z"
    r = h / 2 / 0.8660254                        # circumradius for a flat-to-flat height of h
    pts = [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in (0, 60, 120, 180, 240, 300)]
    return "M" + "L".join(f"{sd.num(x)} {sd.num(y)}" for x, y in pts) + "Z"


SCALE_BAR_H_MM = 1.5


def scale_bar_visible_h(pt: float, show_ratio: bool) -> float:
    """Height of what the scale bar draws: from the top of the bar to the baseline of its labels (or of the ratio line under them)."""
    return SCALE_BAR_H_MM + pt * PT * (2.75 if show_ratio else 1.25)


SCALE_STYLES = ("alternating", "line", "ticks", "ladder")      # 0.15.0: elements.scale_bar.style (1.4.0: ladder)


LOGO_CLEAR_K = 0.5            # 5.5.0 (Q-11): graders read a mark set close to the scale bar's "0" as a stray glyph


def scale_lead_mm(pt: float) -> float:
    """3.4.0 (eval ORIENT-2, STYLE-5): the room kept before the bar beside the logo: half the "0" label, which hangs left of the bar's start,
    and 0.8 mm, so the label and the brand mark never touch."""
    return tm.width_mm("0", pt, 400, tnum=True) / 2 + 0.8


def quiet_scale_bar(plan) -> bool:
    """5.25.14: True when the look is not classic and every data layer is a line layer (a network drawn in strokes), so the scale bar is
    drawn as a ticked line, not filled segments that outweigh the data."""
    if getattr(plan, "look", "classic") == "classic":
        return False
    data = [l for l in (getattr(plan, "layers", None) or []) if getattr(l, "role", "") not in ("context", "basemap", "reference")]
    return bool(data) and all(getattr(l, "kind", "") == "line" for l in data)


def draw_scale_bar(info: dict, x: float, y: float, t: dict, pt: float, show_ratio: bool, style: str = "alternating", lead_mm: float = 0.0) -> tuple[str, float, float]:
    """The scale bar. `alternating` (the default): filled and open segments. `line`: one line with an end tick at each end. `ticks`: one line
    with a tick at every segment boundary. All three keep the same height and labels, so the layout does not change with the style.
    `lead_mm` (3.4.0): room before the bar (beside the logo), included in the width."""
    if info.get("bar2"):                           # 3.1.0 (G-10): miles and kilometres, the second bar under the first, the ratio last
        top, w1, h1 = draw_scale_bar({**info, "bar2": None}, x, y, t, pt, False, style, lead_mm)
        low, w2, h2 = draw_scale_bar({**info, "bar": info["bar2"], "bar2": None}, x, y + h1 - 0.4, t, pt, show_ratio, style, lead_mm)
        return top + low, max(w1, w2), h1 + h2 - 0.4
    x = x + lead_mm
    bar = info["bar"]
    L = bar["length_mm"]
    bh = SCALE_BAR_H_MM
    end_label = bar["ticks"][-1]["label"]
    w = L + tm.width_mm(end_label, pt, 400, tnum=True) / 2 + 1.0 + lead_mm
    h = bh + pt * PT * 1.6 + (pt * PT * 1.4 if show_ratio else 0) + 1.0
    out = [f'<g class="gm-scalebar" data-style="{sd.esc(style)}" role="img" aria-label="Scale bar">']
    if style in ("line", "ticks"):
        lw = 0.3
        out.append(f'<path d="M{sd.num(x)} {sd.num(y + bh)}h{sd.num(L)}" stroke="{t["label"]}" stroke-width="{lw}" fill="none" stroke-linecap="square"/>')
        stops = [0.0, L] if style == "line" else sorted({0.0, L, *[s["start_mm"] for s in bar["segments"]], *[s["end_mm"] for s in bar["segments"]]})
        for s_ in stops:
            tall = s_ in (0.0, L)
            out.append(f'<path d="M{sd.num(x + s_)} {sd.num(y + bh)}v{sd.num(-(bh if tall else bh * 0.6))}" stroke="{t["label"]}" stroke-width="{lw}" fill="none"/>')
    elif style == "ladder":                        # 1.4.0: two rows of segments, offset by one (the engraved double bar)
        for i, s in enumerate(bar["segments"]):
            for row in (0, 1):
                fill = t["label"] if (i + row) % 2 == 0 else t["background"]
                out.append(sd.rect(x + s["start_mm"], y + row * bh / 2, s["end_mm"] - s["start_mm"], bh / 2, fill, t["label"], 0.15))
    else:
        for i, s in enumerate(bar["segments"]):
            fill = t["label"] if i % 2 == 0 else t["background"]
            out.append(sd.rect(x + s["start_mm"], y, s["end_mm"] - s["start_mm"], bh, fill, t["label"], 0.18))
    for tk in sb.thin_ticks(bar["ticks"], lambda s_: tm.width_mm(s_, pt, 400, tnum=True), halo_mm=sb.LABEL_HALO_MM):     # labels that would touch are dropped (M15)
        anchor = "middle"
        out.append(sd.text(x + tk["at_mm"], y + bh + pt * PT * 1.25, tk["label"], pt, t["label"], anchor=anchor, num_cls=True,
                           halo=t["label_halo"], halo_w=0.45))
    if show_ratio:
        out.append(sd.text(x, y + bh + pt * PT * 2.75, info["ratio"], pt - 0.5, t["label"], num_cls=True, halo=t["label_halo"], halo_w=0.45))
    out.append("</g>")
    return "".join(out), w, h


def clear_space_intrusions(placed: dict, logo_box: dict) -> tuple[list[str], float]:
    """(the placed items that reach into the logo's clear space, the clear space in mm). The logo's own rect carries its pad round the mark."""
    lr, pad = placed["logo"]["rect"], logo_box["pad"]
    need = float(logo_box["clear"]) * float(logo_box["h"])
    zx0, zy0, zx1, zy1 = lr.x0 + pad - need, lr.y0 + pad - need, lr.x1 - pad + need, lr.y1 - pad + need
    inside = [k for k, v in placed.items() if k != "logo" and v["rect"].x0 < zx1 - 0.01 and zx0 + 0.01 < v["rect"].x1
              and v["rect"].y0 < zy1 - 0.01 and zy0 + 0.01 < v["rect"].y1]
    return inside, need


def logo_clear_space(plan) -> float | None:
    """0.15.0: the clear space round the logo as a share of its height, from the pack (map-tokens.yaml `logo.clear_space`, else brand.json
    `logo.clear_space`), or None when the brand declares none (then nothing is measured)."""
    for src in ((plan.pack.get("tokens") or {}).get("logo") or {}, (plan.pack.get("brand") or {}).get("logo") or {}):
        v = src.get("clear_space") if isinstance(src, dict) else None
        try:
            if v is not None and 0 < float(v) <= 2:
                return float(v)
        except (TypeError, ValueError):
            pass
    return None


def logo_markup(plan: mp.Plan, ground_hex: str, x: float, y: float, h: float) -> tuple[str, float]:
    import re
    logo = plan.pack["brand"]["logo"]
    if ((plan.spec.get("elements") or {}).get("logo") or {}).get("variant") == "secondary" and isinstance(logo.get("secondary"), dict):
        logo = logo["secondary"]                                   # 0.15.0: the pack's secondary lockup (a wordmark), when it carries one
    r = ground_hex.lstrip("#")
    lum = (0.2126 * int(r[0:2], 16) + 0.7152 * int(r[2:4], 16) + 0.0722 * int(r[4:6], 16)) / 255
    key = "dark" if lum < 0.4 else "light"
    svg = logo.get(key) or logo.get("light") or logo.get("dark")
    if not svg:
        return "", 0.0
    m = re.search(r'viewBox="([\d.\-\s]+)"', svg)
    vb = [float(v) for v in m.group(1).split()] if m else [0, 0, 100, 100]
    w = h * vb[2] / vb[3]
    inner = re.sub(r"^<\?xml[^>]*>\s*", "", svg.strip())
    inner = re.sub(r'<svg\b([^>]*)>', lambda mm: f'<svg x="{sd.num(x)}" y="{sd.num(y)}" width="{sd.num(w)}" height="{sd.num(h)}" viewBox="{m.group(1) if m else "0 0 100 100"}" preserveAspectRatio="xMidYMid meet" class="gm-logo" role="img" aria-label="{sd.esc(plan.brand_name)} logo" xmlns="http://www.w3.org/2000/svg">', inner, count=1)
    return inner, w


def units_mismatch(spec: dict, bar_units, asked=None) -> str | None:
    """5.10.0: the map's own text measures in one system and its scale bar in the other ('266 km²' over a bar in miles).
    The bar's units follow the place (a standing default); this says so, it does not change them."""
    if asked not in (None, "", "auto") or bar_units not in ("mi", "km"):
        return None
    import re
    els = spec.get("elements") or {}
    texts = [str((els.get("title") or {}).get(k) or "") for k in ("text", "subtitle")]
    texts += [str(it.get("text") or "") for it in ((els.get("callouts") or {}).get("items") or []) if isinstance(it, dict)]
    texts += [str((ly.get("legend") or {}).get("label") or "") for ly in spec.get("layers") or [] if isinstance(ly.get("legend"), dict)]
    blob = " ".join(texts)
    metric = re.search(r"\d[\d,.]*\s*(km²|km2|sq\.? ?km|km|ha|hectares?)\b", blob, re.I)
    imperial = re.search(r"\d[\d,.]*\s*(mi²|sq\.? ?mi|square miles?|miles?|mi|acres?)\b", blob, re.I)
    if bar_units == "mi" and metric and not imperial:
        return (f"the map's text measures in {metric.group(1)} and the scale bar in miles (the place's default); "
                "elements.scale_bar.units: km, or both (km and mi), keeps them in one system")
    if bar_units == "km" and imperial and not metric:
        return (f"the map's text measures in {imperial.group(1)} and the scale bar in kilometres (the place's default); "
                "elements.scale_bar.units: mi keeps them in one system")
    return None


def wrap_lines(text: str, w: float, pt: float, weight: int = 400, max_lines: int = 2) -> tuple[list[str], bool]:
    lines = tm.wrap(text, w, pt, weight)
    if len(lines) <= max_lines:
        return lines, False
    keep = lines[:max_lines]
    keep[-1] = tm.fit(keep[-1] + " " + " ".join(lines[max_lines:]), w, pt, weight)
    return keep, True


# ---------------------------------------------------------------------------------------------------------------- main
def _render_overlays(els, findings, fonts, map_rect, on, plan, rep, t, tpl):
    """render, stage 2 (1.9.0): the legend, the confidentiality banner, the locator and the sizes of every overlay, none of which depend on the frame. Split from render() unchanged."""
    # ---- legend (does not depend on the frame)
    visible_counts(plan, rep)                       # 3.4.0: `legend: {counts: visible}` on a point layer
    # 5.24.3 (run day 12, i036.50): the subject's key first (the primary layers, then supporting, then background, each in drawing order):
    # the scripts a names map is about were keyed last, under the disputed outlines; and rows that draw the same swatch are one row
    blocks = [one_row_per_swatch(l.legend_block) for l in sorted((l for l in plan.layers if l.legend_block and not _left_out_of_key(l)), key=lambda l: (EMPHASIS_RANK.get(getattr(l, "emphasis", "primary"), 1), _legend_rank(l)))]
    for i in range(1, len(blocks)):                 # 5.14.0: a block with the title of the one above it continues it
        tt = str(blocks[i].get("title") or "").strip()      # (Link line: the 1 and 2 Lines, then Future Link), one heading for the group
        if tt and tt == str(blocks[i - 1].get("title") or "").strip() and blocks[i].get("kind") == blocks[i - 1].get("kind"):
            blocks[i] = {**blocks[i], "title": None, "continues": True}
    blocks += small_point_blocks(plan, tpl, t, blocks)  # 5.17.0: areas too small to draw, keyed as the dots they are drawn as (5.20.0: in the layer's block)
    kmin = point_key_min(plan)
    for b in blocks:                                # 3.4.0: point keys at least kmin across (the map keeps its own sizes)
        if b.get("kind") == "points":
            for it in b.get("items") or []:
                it["key_min_mm"] = kmin
    if any(b.get("kind") == "hillshade" for b in plan.basemap or []):
        for b in blocks:                            # 3.4.0: a see-through class over the relief is keyed lit and shaded
            for it in b.get("items") or []:
                if float(it.get("opacity", 1.0)) < 1:
                    it["relief"] = True
    classified = {l.id: l.cls for l in plan.layers if l.cls is not None}
    for l in plan.layers:
        if l.role == "proportional" and l.legend_block is None and (l.spec.get("legend") or {}).get("include", True) is not False:
            pk = proportional_key(plan, l, t)
            if pk is not None:
                l.legend_block = pk
                blocks.append(l.legend_block)
        if l.role == "charts" and getattr(l, "chart", None) is not None and l.legend_block in blocks:
            import chart_symbols                                    # 5.23.0 (map-types spec T2): the key's size half, after the parts
            sb_ = chart_symbols.size_block(l, t, lg)
            if sb_:
                blocks.insert(blocks.index(l.legend_block) + 1, sb_)
    mk_ = els.get("marks") or {}                       # 5.5.0: marks.items[].legend keys a mark (one row per distinct label)
    mk_rows = []
    for it in (mk_.get("items") or []) if mk_.get("on", bool(mk_.get("items"))) else []:
        if isinstance(it, dict) and it.get("legend") and str(it["legend"]) not in [r_["label"] for r_ in mk_rows]:
            kind_ = str(it.get("type") or "ring")
            if kind_ == "ring":
                mk_rows.append({"label": str(it["legend"]), "shape": "circle", "size_mm": 3.2, "fill": t["label"], "stroke": t["label"], "hollow": True,
                                "ring_mm": 0.45})
            else:
                mk_rows.append({"label": str(it["legend"]), "stroke": t["label"], "width_mm": 0.45, "_line": True})
    if mk_rows:
        pts_ = [r_ for r_ in mk_rows if not r_.get("_line")]
        lns_ = [{k: v for k, v in r_.items() if k != "_line"} for r_ in mk_rows if r_.get("_line")]
        if pts_:
            blocks.append({"layer": "_marks", "title": None, "kind": "points", "items": pts_})
        if lns_:
            blocks.append({"layer": "_marks_lines", "title": None, "kind": "lines", "items": lns_})
    counts_default = (els.get("legend") or {}).get("counts")       # 1.22.0: elements.legend.counts for every classed key; a layer's own legend.counts wins
    for b in blocks:
        own = ((next((l.spec for l in plan.layers if l.id == b.get("layer")), None) or {}).get("legend") or {}).get("counts")
        if own is not None:
            b["counts"] = own
        elif counts_default and "counts" not in b:
            b["counts"] = counts_default
    _carried = carried_keys(els)
    findings += lg.check_blocks(blocks, [l.spec | {"role": l.role, "_named_on_map": getattr(l, "direct_block", None) is not None or l.id in _carried} for l in plan.layers], classified)
    legend_on = on("legend")
    legend_fit = None
    if blocks and legend_on:
        lmax = tpl["legend_max"]
        cols = int((els.get("legend") or {}).get("columns", 1))
        legend_title = (els.get("legend") or {}).get("title") or None        # 0.15.0: a title for the legend as a whole
        legend_fit = lg.fit_legend(blocks, lmax["w"], min(lmax["h"], map_rect.h * 0.85), columns=cols, template_kind=tpl["kind"],
                                   header=legend_title, start_pt=float((tpl.get("fonts") or {}).get("legend") or 0) or None)
        inset_auto = (els.get("inset_map") or {}).get("on", "auto") == "auto"
        if not legend_fit["fits"] and inset_auto and map_rect.h * 0.85 > lmax["h"] + 1:
            # 1.16.0: an automatic locator gives way to a legend that needs the whole right side
            tall = lg.fit_legend(blocks, lmax["w"], map_rect.h * 0.85, columns=cols, template_kind=tpl["kind"], header=legend_title,
                                 start_pt=float((tpl.get("fonts") or {}).get("legend") or 0) or None)
            if tall["fits"]:
                legend_fit = tall
                ins_h = float((tpl.get("inset_size") or {}).get("h") or 0.0)
                if ins_h and map_rect.h - float(tall["size"]["height"]) - ins_h - 3 * lo.BESIDE_GAP_MM >= 0:
                    # 5.14.0: a legend taller than the template's box still leaves the locator its corner below it
                    legend_fit["notes"] = list(tall["notes"]) + [f"the legend runs {float(tall['size']['height']):.0f} mm down the right side; the locator "
                                                                 "keeps its corner below it"]
                else:
                    legend_fit["notes"] = list(tall["notes"]) + ["the locator was left off to give the legend the height of the map (inset_map: {on: auto})"]
                    els = dict(els, inset_map=dict(els.get("inset_map") or {}, on=False))
        if not legend_fit["fits"]:
            findings.append(f("MAP-SPEC-005", "BLOCK", legend_fit["notes"][0] + "; use a larger template or fewer layers in the legend"))
            # 1.2.0: never silent: a build that goes on past the block says the legend was left off
            rep.setdefault("notes", []).append("legend NOT DRAWN: " + legend_fit["notes"][0] + " (MAP-SPEC-005)")
        for n in legend_fit["notes"]:
            rep.setdefault("notes", []).append(n)
    elif blocks and not legend_on:
        carried = carried_keys(els)                         # 3.7.0 (B5): a figure or the strip may carry a layer's key
        rest = [b for b in blocks if b.get("layer") not in carried]
        if rest:
            findings.append(f("MAP-CART-005", "BLOCK" if any(b["kind"] in ("classes", "categories") for b in rest) else "INFO",
                              "the legend is off but the map has classed or categorical layers; turn it on, or confirm the labels carry the meaning"
                              + (f" (the key of {', '.join(sorted(carried))} is carried by a figure; not of {', '.join(sorted({str(b.get('layer')) for b in rest}))})" if carried else "")))
        else:
            findings.append(f("MAP-CART-005", "INFO", f"the legend is off; the key of {', '.join(sorted(carried))} is carried by a figure on the map"))

    # ---- confidentiality
    # 5.24.0 (spec one-contract W6; audit PAR-01): the banner was drawn for client-confidential layers only, so an internal or
    # restricted-license layer printed as if public; which classes carry a banner is read from the one table (confidentiality.py)
    banner_, conf, banner_off = cfd.banner_state(plan, els, t)
    banner_on = banner_ is not None
    banner_h = BANNER_H_MM if banner_on else 0.0
    if banner_off:
        findings.append(f("MAP-LIC-007", "BLOCK", cfd.off_message(plan, conf)))

    # ---- inset (independent of the main frame)
    inset_cfg = els.get("inset_map") or {}
    inset_on = inset_cfg.get("on", "auto")
    inset = None
    if inset_on is not False:
        inset = build_inset(plan, inset_cfg, tpl, force=(inset_on is True))

    # ---- overlay sizes that do not depend on the frame
    north_wanted = bool(on("north_arrow"))
    na_cfg0 = els.get("north_arrow") or {}
    na_size = max(9.0, min(map_rect.w, map_rect.h) * 0.075)
    if na_cfg0.get("size"):                                    # 0.15.0: the arrow's height in mm, kept between 6 mm and a fifth of the frame
        na_size = max(6.0, min(float(na_cfg0["size"]), min(map_rect.w, map_rect.h) * 0.2))
    na_style = na_cfg0.get("style", "needle") if na_cfg0.get("style", "needle") in sd.NORTH_STYLES else "needle"
    sb_style = (els.get("scale_bar") or {}).get("style", "alternating")
    sb_style = sb_style if sb_style in SCALE_STYLES else "alternating"
    if "style" not in (els.get("scale_bar") or {}) and quiet_scale_bar(plan):
        # 5.25.14 (run 21, item 63): over a map drawn only in thin lines (a bus network) the filled black and white bar was the loudest
        # mark on the sheet: 51 to 64 percent of first attention fell on it (graders HIER-1 2 on every read); the bar is a ticked line there
        sb_style = "ticks"
    sb_wanted = bool(on("scale_bar"))
    # the default layout: title, logo and the other elements sit inside the map frame. 4.2.0: `overlays` says where the logo and
    # the other elements go, `layout` only where the title goes, so a title above the map (title.placement: outside) moves nothing else
    inmap = tpl.get("overlays", tpl.get("layout")) == "in-map"
    tbox = title_box(plan, fonts, map_rect, findings) if tpl.get("layout") == "in-map" else None
    if legend_fit and legend_fit.get("fits"):
        rep["legend_size_mm"] = [round(float(legend_fit["size"]["width"]), 2), round(float(legend_fit["size"]["height"]), 2)]   # 3.4.0: detail width: legend
    lg_cfg = els.get("legend") or {}
    if (tbox and legend_fit and legend_fit.get("fits") and lo.corner("legend", els)[0] == "upper-right"      # 5.20.0: corners from the one resolver
            and lo.corner("title", els)[0] == "upper-left"):
        # 3.4.0 (Antakya #10): a long subtitle made the title box as wide as its cap, the legend no longer fitted beside it and left its corner
        # (the video's counters, placed by the legend, moved with it). The subtitle and tagline wrap in the room beside the legend instead
        room = map_rect.w - float(legend_fit["size"]["width"]) - 3 * TITLE_GAP_MM
        if tbox["w"] > room >= 0.3 * map_rect.w:
            tb2 = title_box(plan, fonts, map_rect, [], text_cap_w=room)
            if tb2 and tb2["w"] <= room + 0.01:
                tbox = tb2
                rep.setdefault("notes", []).append("the subtitle wraps beside the legend, so the legend keeps its corner")
        if tbox["w"] > room and tbox.get("widened"):
            tbox = title_box(plan, fonts, map_rect, [], one_line=False) or tbox      # 4.2.0: no room for the one-line title: the usual box
    logo_box = None
    logo_beside_scale = bool(inmap and sb_wanted and "position" not in (els.get("scale_bar") or {})
                             and lo.corner("logo", els)[0] == lo.default_corner("scale_bar"))
    if inmap and (els.get("logo") or {}).get("on", True):
        lh = float(tpl.get("logo_height_mm", 10)) * LOGO_SCALE_IN_MAP
        if logo_beside_scale:                               # the logo is as tall as the scale bar beside it: top of the bar to the baseline of its labels
            lh = scale_bar_visible_h(float(fonts["scale"]), bool((els.get("scale_bar") or {}).get("ratio", False)))
        _svg, lw = logo_markup(plan, t["land"], 0, 0, lh)
        if _svg:
            cs = logo_clear_space(plan)               # 0.15.0: the brand's clear space round its logo, when the pack declares one
            logo_box = {"h": lh, "w": lw, "pad": max(LOGO_PAD_MM, cs * lh) if cs else LOGO_PAD_MM, "clear": cs}

    dt_cfg = dict(els.get("data_table") or {})             # 0.15.0: a small table or bar chart of the top features (a copy: the row colours go on it)
    dt_rows, dt_size = [], None
    if dt_cfg.get("on", False):
        dt_rows, dt_fs = mex.table_rows(plan, dt_cfg)
        findings += dt_fs
        if dt_rows:
            dt_size = mex.table_size(dt_rows, dt_cfg, float(fonts["label"]))
    lg_cfg = els.get("logo") or {}
    if lg_cfg.get("variant") == "secondary" and not isinstance(plan.pack["brand"]["logo"].get("secondary"), dict):
        findings.append(f("MAP-BRAND-014", "WARN", f"the {plan.brand} brand pack carries no secondary logo; the primary logo is used"))

    inset_try = {"corner": lo.default_corner("inset_map"), "drop": False}           # 0.24.0: the locator's corner, moved (or the locator dropped) if it would cover data
    return banner_h, banner_on, blocks, conf, dt_cfg, dt_rows, dt_size, findings, inmap, inset, inset_cfg, inset_on, inset_try, legend_fit, logo_beside_scale, logo_box, na_cfg0, na_size, na_style, north_wanted, sb_style, sb_wanted, tbox


SIDE_BAND_K = 1.5        # 5.11.0 (J17): the subject is this many times taller (for its frame) than the frame is


def _side_band(plan, map_rect, inmap: bool, els: dict) -> str | None:
    """5.11.0 (J17, eval LAYOUT-2): Seattle, tall, on a 16:9 slide filled a quarter of the frame and left two empty bands. The legend and the
    locator then go into one band (the right, unless the logo or the title holds it) before any other fit step, so the bands carry the
    furniture and the data is not covered. None when the shapes agree or the map is not drawn in-map."""
    if not inmap:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in plan.data_extent) if getattr(plan, "data_extent", None) else (float(v) for v in plan.extent)
        asp = (x1 - x0) / max(1e-9, y1 - y0)
        fasp = map_rect.w / max(1e-9, map_rect.h)
    except Exception:  # noqa: BLE001
        return None
    if fasp / max(asp, 1e-9) <= SIDE_BAND_K:
        return None
    title_pos = lo.corner("title", els)[0]
    return "left" if title_pos.endswith("right") else "right"


REGION_IN_BOX_MIN = 0.7      # 5.25.6: a region with less of its area than this inside a bbox extent is not the fit's focus


def region_spills_box(ext_cfg: dict, region_geom) -> bool:
    """True when the extent is a lon/lat box and the region has less than REGION_IN_BOX_MIN of its area inside it."""
    try:
        if str((ext_cfg or {}).get("mode") or "") != "bbox" or not (ext_cfg or {}).get("bbox") or region_geom is None:
            return False
        from shapely.geometry import box as _box
        a = float(region_geom.area)
        return a > 0 and float(region_geom.intersection(_box(*[float(v) for v in ext_cfg["bbox"][:4]])).area) / a < REGION_IN_BOX_MIN
    except Exception:  # noqa: BLE001
        return False


LOCATOR_CLEAR_MIN = 0.92           # how much of its size a map gives up for a locator and a key that are both off its region
CLEAR_MOVE_MAX_MM = 20.0          # the furthest a map is moved to clear a corner of its region that is within the cover limit


def _render_fit(H, W, banner_h, data_geoms, data_tree, dt_cfg, dt_size, els, findings, fonts, frame, inmap, inset, inset_cfg, inset_on, inset_try, legend_fit, logo_beside_scale, logo_box, map_rect, na_size, north_wanted, pad_pct, plan, rep, sb_wanted, shapely, spec, t, tbox):
    """render, stage 3 (1.9.0): choose the frame and place the overlays: extent.fit auto (move the map first, shrink only past the cover limit), the slide of one element, the locator dropped where its corner holds data. Split from render() unchanged."""
    # 1.3.0 (R1-FIT): extent.fit auto (move the map first, shrink only past fit_cover_pct of the focus area), overlay (never shrink) or shrink (1.2.0)
    ext_cfg = spec.get("extent") or {}
    fit_mode = str(ext_cfg.get("fit") or ("shrink" if getattr(plan, "look", "classic") == "classic" else "auto"))
    if frame is not None:
        fit_mode = "fixed"                                     # a sheet's shared frame: no move, no shrink
    fit_limit = float(ext_cfg.get("fit_cover_pct", FIT_COVER_PCT)) / 100.0
    # 5.24.2 (run 10, item 28.14): classed polygons over a region (drive-time bands, flood zones) fill it as a choropleth does, and the
    # region left unfilled is the message (more than an hour away); the legend sat over north-east Arizona
    area_filling = any(l.role in ("choropleth", "hexbin", "grid", "raster") or getattr(l, "cells_layer", False)
                       or (l.role == "polygons" and getattr(getattr(l, "cls", None), "k", 0)) for l in plan.layers)
    if getattr(plan, "region", None) is not None and area_filling and "fit_cover_pct" not in ext_cfg:
        fit_limit = min(fit_limit, AREA_FILL_COVER_PCT / 100.0)    # 2.6.0 (V-05): furniture never covers the subject region of an area-filling map
    forced_pan = ext_cfg.get("fit_pan_mm")                     # an atlas or a sheet gives every page one shared move
    focus_name = (spec.get("focus") or {}).get("area") if isinstance(spec.get("focus"), dict) else None
    focus_geoms = None
    if fit_mode not in ("shrink", "fixed"):
        if focus_name:
            fl = [l for l in plan.layers if l.id == focus_name and l.kind == "polygon"]
            focus_geoms = lo.layout_parts(np.asarray([g for l in fl for g in l.gdf.geometry.values if g is not None and not g.is_empty], dtype=object)) if fl else None
        if (focus_geoms is None or not len(focus_geoms)) and getattr(plan, "region", None) is not None:
            import geopandas as _gpd                           # 2.6.0 (V-05): the cover is measured against the region the map is about
            rg = _gpd.GeoSeries([plan.region.geometry], crs="EPSG:4326").to_crs(plan.crs)
            if region_spills_box(ext_cfg, plan.region.geometry):
                # 5.25.6 (run 14 item 41): the box was Montréal's island and the region Greater Montréal round it; the furniture was kept
                # off the whole urban area, so the map shrank to 40% and the frame reached Mirabel and Oka. The box's data is the focus
                rep.setdefault("notes", []).append("fit: the region reaches well past the extent's box, so the furniture is kept off the data, not the region")
            else:
                focus_geoms = lo.layout_parts(np.asarray([g for g in rg.values if g is not None and not g.is_empty], dtype=object))
                focus_name = "region"
        if focus_geoms is None or not len(focus_geoms):
            focus_name, focus_geoms = None, data_geoms
    focus_tree = (data_tree if focus_geoms is data_geoms else (shapely.STRtree(focus_geoms) if focus_geoms is not None and len(focus_geoms) else None))
    auto_locator = inset_on == "auto" and "position" not in inset_cfg
    side_band = _side_band(plan, map_rect, inmap, els) if frame is None else None
    if side_band:
        rep["side_band"] = side_band
    fgrids: dict = {}
    data_lim = getattr(plan, "raster_limits", None) if frame is None else None     # 1.21.0: stay on the rasters' data

    title_try: dict = {"corner": None}           # 5.24.3 (run day 12, i036.40): the title's other corner, tried before MAP-CART-045
    legend_try: dict = {"corner": None}          # 5.25.13 (run 20, issue 60-36): a legend that would hide a whole realm (Buyeo) goes to a free corner
    forced_legend = ext_cfg.get("fit_legend_corner")           # 5.25.13 (60-39): an atlas gives every page one legend corner
    if forced_legend and not (els.get("legend") or {}).get("position"):
        legend_try["corner"] = str(forced_legend)

    def evaluate(reserve: tuple, pan: tuple = (0.0, 0.0)) -> dict:
        """Fit the data with `reserve` mm kept free (moved `pan` mm on the sheet), then place the overlays; report how much data they would cover."""
        base = frame if frame is not None else onto_data(lo.Frame.fit(map_rect, plan.extent, pad_pct, (reserve[0], reserve[1] + banner_h, reserve[2], reserve[3])), data_lim)
        fr = onto_data(base.panned(*pan), data_lim, zoom=False)
        oc = lo.occupancy(fr, data_geoms, tree=data_tree) if len(data_geoms) else None
        sb_cfg = els.get("scale_bar") or {}
        inf = sb.scale_info(plan.crs, fr.visible, map_rect.w, units=sb_cfg.get("units", "auto"),
                            rotation=float((els.get("north_arrow") or {}).get("rotation", 0)),
                            segments=int(sb_cfg["segments"]) if sb_cfg.get("segments") else None, true_at=sb_cfg.get("true_at"))
        if inf["distortion"]["severity"] == "block" and sb_cfg.get("true_at") is None and inf.get("bar") is not None:
            # 5.25.13 (run 20, issue 60-17): a continent-wide frame (Rome to Central Asia) BLOCKed on the default bar's 38% variation and left
            # the person to write true_at; the default bar is drawn true at the centre and labelled so, as a world map's already is (5.20.0)
            inf = sb.scale_info(plan.crs, fr.visible, map_rect.w, units=sb_cfg.get("units", "auto"),
                                rotation=float((els.get("north_arrow") or {}).get("rotation", 0)),
                                segments=int(sb_cfg["segments"]) if sb_cfg.get("segments") else None, true_at="centre")
        its = []

        def pos(cfg: dict, default: str) -> tuple[str, bool]:
            """(corner, locked). Every element stays at its default corner, or the corner the spec names; only `position: auto`
            lets the layout move it to a corner with less data under it (0.2.1: defaults always apply, moving is asked for)."""
            p = (cfg or {}).get("position")
            if p == "auto":
                return default, False
            return (p or default), True
        if tbox:
            its.append({"name": "title", "w": tbox["w"], "h": tbox["h"], "prefer": title_try["corner"] or lo.corner("title", els)[0], "locked": True})
        if logo_box:
            its.append({"name": "logo", "w": logo_box["w"] + 2 * logo_box["pad"], "h": logo_box["h"] + 2 * logo_box["pad"],
                        "prefer": lo.corner("logo", els, inmap)[0], "locked": True})
        if legend_fit and legend_fit["fits"]:
            corner, locked = lo.corner("legend", els, inmap)
            if side_band and not (els.get("legend") or {}).get("position"):
                corner = f"upper-{side_band}"                # 5.11.0 (J17): a tall subject in a wide frame: the key goes in the empty band
            corner = legend_try["corner"] or corner
            its.append({"name": "legend", "w": legend_fit["size"]["width"], "h": legend_fit["size"]["height"], "prefer": corner, "locked": locked})
        if inset and not inset_try.get("drop"):
            corner, locked = pos(inset_cfg, inset_try["corner"])
            if side_band and not inset_cfg.get("position") and not inset_try.get("beside"):
                corner = f"lower-{side_band}"                # 5.11.0 (J17): and the locator under it, in the same band
            its.append({"name": "inset", "w": inset["w"], "h": inset["h"], "prefer": corner, "locked": locked,
                        **({"beside": inset_try["beside"], "side": "stack", "gap_mm": 2.0} if inset_try.get("beside") else {})})
        if dt_size:
            corner, locked = lo.corner("data_table", {"data_table": dt_cfg}, inmap)
            its.append({"name": "data_table", "w": dt_size["w"], "h": dt_size["h"], "prefer": corner, "locked": locked})
        if north_wanted and inf["north"]["show"]:
            na_cfg = els.get("north_arrow") or {}
            corner, locked = lo.corner("north_arrow", els, inmap)
            its.append({"name": "north", "w": na_size, "h": na_size + 1.0, "prefer": corner,
                        "locked": locked, **({"beside": "legend", "side": "left", "gap_mm": 3.0} if inmap and "position" not in na_cfg else {})})
        sb_svg_, sw_, sh_ = "", 0.0, 0.0
        if sb_wanted and inf["bar"] is not None:
            lead = scale_lead_mm(float(fonts["scale"])) if (logo_box and logo_beside_scale and plan.look != "classic") else 0.0
            if lead and logo_box:                         # 5.5.0 (Q-11): the brand mark keeps clear space of at least half its own height
                lead = max(lead, LOGO_CLEAR_K * float(logo_box["h"]))
            rep["scale_lead_mm"] = round(lead, 3)
            sb_svg_, sw_, sh_ = draw_scale_bar(inf, 0, 0, t, fonts["scale"], bool((els.get("scale_bar") or {}).get("ratio", False)), lead_mm=lead)
            if logo_box and logo_beside_scale:
                # same height as the logo, so the two line up top and bottom; 5.5.0: two bars (miles and kilometres) keep their own
                # height, so the second is inside the frame and not over the source line
                sh_ = max(logo_box["h"], sh_) if inf.get("bar2") else logo_box["h"]
            corner, locked = lo.corner("scale_bar", els, inmap)
            its.append({"name": "scale", "w": sw_, "h": sh_, "prefer": corner, "locked": locked,
                        # 5.11.0 (J16, eval STYLE-5): at least 3 mm of clear space between the brand mark and the scale bar
                        **({"beside": "logo", "side": "right", "gap_mm": max(3.0, lo.BESIDE_GAP_MM)} if logo_box and logo_beside_scale else {})})
        err = None
        try:
            pl = lo.place_overlays(fr, oc, its, banner_h)
        except lo.LayoutError as ex:
            pl, err = {}, str(ex)
        rects_ = [v["rect"] for v in pl.values()]
        if "scale" in pl and inf.get("bar"):
            # 0.26.0 (TODO M2): the bar's first label ("0") is centred on its left end, so half of it and its halo hang outside the bar's box
            lead = tm.width_mm(str(inf["bar"]["ticks"][0]["label"]), float(fonts["scale"]), 400, tnum=True) / 2 + 0.45
            r_ = pl["scale"]["rect"]
            rects_ = [lo.Rect(r_.x0 - lead, r_.y0, r_.x1, r_.y1) if k == "scale" else v["rect"] for k, v in pl.items()]
        metric = lo.covered_fraction(fr, oc, rects_)
        res = {"frame": fr, "occ": oc, "info": inf, "items": its, "placed": pl, "err": err, "cover": metric, "reserve": reserve, "pan": tuple(pan), "base": base}
        if fit_mode not in ("shrink", "fixed"):
            counted = [r for k, r in zip(pl.keys(), rects_, strict=True) if not (k == "inset" and auto_locator)]
            res["counted"] = counted
            res["room"] = room_on_data(base, lo.pan_room(base, _bbox_mm(base), pad_pct), data_lim)
            key = tuple(round(v, 4) for v in reserve)
            if key not in fgrids:
                fgrids[key] = lo.focus_grid(base, focus_geoms, res["room"], tree=focus_tree)
            res["fgrid"] = fgrids[key]
            res["fcover"] = lo.focus_cover(fgrids[key], counted, *pan)
        return res

    def _bbox_mm(fr) -> tuple:
        x0, y0, x1, y1 = (float(v) for v in plan.extent)
        mx, my = fr.to_mm([x0, x1], [y0, y1])
        return (float(min(mx)), float(min(my)), float(max(mx)), float(max(my)))

    def fit_search(reserve: tuple) -> dict:
        """R1-FIT steps 1 to 3 for one reserve: full placement; then the smallest move that brings the cover to the limit; then sliding the
        elements whose position is auto along their edge, within their corner half. A locked element never moves."""
        c0 = evaluate(reserve)
        if c0["err"] or not c0["items"]:
            return c0
        if forced_pan is not None:
            dx, dy = (float(v) for v in forced_pan)
            r = c0["room"]
            return evaluate(reserve, (min(max(dx, r[0]), r[1]), min(max(dy, r[2]), r[3])))
        if c0["fcover"] <= fit_limit:
            if c0["fcover"] > 0 and focus_name == "region" and area_filling and "fit_cover_pct" not in ext_cfg:
                # 5.25.17 (run 24, item 72): the key sat on the corner of the state, inside the limit, with empty frame below; a move of the map
                # that costs no size and clears it is taken
                po = lo.pan_offsets(c0["base"], _bbox_mm(c0["base"]), c0["counted"], c0["fgrid"], 0.0, c0["room"])
                if po["reached"] and math.hypot(po["dx"], po["dy"]) <= CLEAR_MOVE_MAX_MM:
                    c1 = evaluate(reserve, (po["dx"], po["dy"]))
                    if not c1["err"] and c1["fcover"] <= 0 and c1["cover"] <= c0["cover"] + 1e-9:
                        c1["fcover_before"] = c0["fcover"]
                        return c1
            return c0
        po = lo.pan_offsets(c0["base"], _bbox_mm(c0["base"]), c0["counted"], c0["fgrid"], fit_limit, c0["room"])
        c1 = evaluate(reserve, (po["dx"], po["dy"])) if (po["dx"] or po["dy"]) else c0
        if c1["err"]:
            c1 = c0
        if c1["fcover"] > fit_limit:
            _slide(c1)
        c1["fcover_before"] = c0["fcover"]
        return c1

    def _slide(c: dict) -> None:
        """Step 3: an element whose position is auto slides along its frame edge, inside its own corner half, when that lowers the cover."""
        free_items = [it for it in c["items"] if not it.get("locked") and it["name"] in c["placed"] and not (it["name"] == "inset" and auto_locator)]
        for it in free_items:
            pl_ = c["placed"][it["name"]]
            r0 = pl_["rect"]
            corner = pl_["corner"]
            half_w = map_rect.w / 2
            others = [v["rect"] for k, v in c["placed"].items() if k != it["name"]]
            best_r, best_cv = r0, c["fcover"]
            for k in range(1, 9):
                d = (half_w - r0.w - lo.CORNER_INSET_MM) * k / 8
                if d <= 0:
                    break
                sx = d if corner.endswith("left") else -d
                r = lo.Rect(r0.x0 + sx, r0.y0, r0.x1 + sx, r0.y1)
                if not r.inside(map_rect) or any(r.grown(1.0).hits(o) for o in others):
                    continue
                counted = [r if x is r0 else x for x in c["counted"]]
                cv = lo.focus_cover(c["fgrid"], counted, *c["pan"])
                if cv < best_cv - 1e-9:
                    best_r, best_cv = r, cv
                if cv <= fit_limit:
                    break
            if best_r is not r0:
                pl_["rect"] = best_r
                c["counted"] = [best_r if x is r0 else x for x in c["counted"]]
                c["fcover"] = best_cv
                c.setdefault("slid", []).append(it["name"])
                c["cover"] = lo.covered_fraction(c["frame"], c["occ"], [v["rect"] for v in c["placed"].values()])
            if c["fcover"] <= fit_limit:
                break

    if fit_mode in ("shrink", "fixed"):
        best = evaluate((0.0, 0.0, 0.0, 0.0))
    else:
        best = fit_search((0.0, 0.0, 0.0, 0.0))
    full_scale = best["frame"].scale
    fit_before = best.get("fcover_before", best.get("fcover", 0.0))
    if fit_mode == "auto" and best["fcover"] > fit_limit and best["items"] and not best["err"] and forced_pan is None:
        # Step 4: shrink, only past the limit: the 1.2.0 strips, each with the move run again, so a small shrink with a move beats a larger one
        gap = lo.CORNER_INSET_MM * 2
        want = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
        for it in best["items"]:
            if it.get("beside"):
                continue
            v, h = it["prefer"].split("-")
            want[h] = max(want[h], it["w"] + gap)
            want["top" if v == "upper" else "bottom"] = max(want["top" if v == "upper" else "bottom"], it["h"] + gap)
        cands = [{"left": (size, 0, 0, 0), "right": (0, 0, size, 0), "top": (0, size, 0, 0), "bottom": (0, 0, 0, size)}[side] for side, size in want.items() if size > 0]
        if want["bottom"] and want["top"]:
            cands.append((0, want["top"], 0, want["bottom"]))
        # 1.13.0: each strip is tried at a fifth of its size and up, smallest first, and the first that brings the cover
        # to the limit is that side's answer: the map loses only the room the limit needs (1.12 reserved whole strips, so a state that filled
        # a letter sheet went to 70 percent and the frame took in half of the next state)
        tried = [best]
        for c in cands:
            for frac in SHRINK_STEPS:
                r = fit_search(tuple(v * frac for v in c))
                tried.append(r)
                if r["fcover"] <= fit_limit and not r["err"]:
                    break
        ok = [c for c in tried if c["fcover"] <= fit_limit and not c["err"] and c["frame"].scale >= 0.6 * full_scale]
        pick = max(ok, key=lambda c: c["frame"].scale) if ok else min((c for c in tried if not c["err"] and c["frame"].scale >= 0.6 * full_scale),
                                                                       key=lambda c: (c["fcover"], -c["frame"].scale), default=best)
        best = pick
    if fit_mode == "shrink" and best["cover"] > OVERLAY_COVER_OK and best["items"] and not best["err"]:
        # Overlays would sit on data (a map whose data fills the frame). Keep a strip free on the side that costs the least scale.
        gap = lo.CORNER_INSET_MM * 2
        want = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
        for it in best["items"]:
            if it.get("beside"):
                continue
            v, h = it["prefer"].split("-")
            if h == "left" or h == "right":
                want[h] = max(want[h], it["w"] + gap)
            want["top" if v == "upper" else "bottom"] = max(want["top" if v == "upper" else "bottom"], it["h"] + gap)
        cands = []
        for side, size in want.items():
            if size > 0:
                cands.append({"left": (size, 0, 0, 0), "right": (0, 0, size, 0), "top": (0, size, 0, 0), "bottom": (0, 0, 0, size)}[side])
        if want["bottom"] and want["top"]:
            cands.append((0, want["top"], 0, want["bottom"]))
        tried = [best] + [evaluate(c) for c in cands]
        ok = [c for c in tried if c["cover"] <= OVERLAY_COVER_OK and not c["err"] and c["frame"].scale >= 0.6 * best["frame"].scale]
        pick = max(ok, key=lambda c: c["frame"].scale) if ok else min((c for c in tried if not c["err"] and c["frame"].scale >= 0.6 * best["frame"].scale),
                                                                       key=lambda c: (c["cover"], -c["frame"].scale), default=best)
        if pick is not best:
            rep.setdefault("notes", []).append(
                f"the map was reduced to {pick['frame'].scale / best['frame'].scale:.0%} of full size to keep the legend and other elements off the data "
                f"(they would have covered {best['cover']:.0%} of it)")
        best = pick
    if inmap and fit_mode == "auto" and "title" in best["placed"] and best["occ"] is not None and not best["err"] and forced_pan is None:
        # 5.6.0 (Q-11): the title and subtitle never sit over the data. When they would (more than TITLE_COVER_MAX of the data's cells), the
        # map is moved down past them or reduced by the title's height, whichever keeps it larger; otherwise said
        t_rect = best["placed"]["title"]["rect"]
        t_cov = lo.covered_fraction(best["frame"], best["occ"], [t_rect])
        if t_cov > TITLE_COVER_MAX:
            strip = t_rect.y1 - map_rect.y0 + lo.CORNER_INSET_MM
            alts = [fit_search((0.0, strip, 0.0, 0.0)) if fit_mode not in ("shrink", "fixed") else evaluate((0.0, strip, 0.0, 0.0))]
            # ...and only when the other elements do not take the data the title gave back (the map moved into the legend's corner)
            ok_t = [c for c in alts if not c["err"] and "title" in c["placed"] and c["frame"].scale >= TITLE_SHRINK_MIN * best["frame"].scale
                    and lo.covered_fraction(c["frame"], c["occ"], [c["placed"]["title"]["rect"]]) <= TITLE_COVER_MAX
                    and c["cover"] <= best["cover"] + 1e-9]
            other = other_title_corner(lo.corner("title", els)[0]) if not (els.get("title") or {}).get("position") else None
            c_o = None
            if other and not ok_t:
                title_try["corner"] = other
                c_o = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
                title_try["corner"] = None
                if c_o["err"] or "title" not in c_o["placed"] or c_o["cover"] > best["cover"] + 1e-9 or \
                        lo.covered_fraction(c_o["frame"], c_o["occ"], [c_o["placed"]["title"]["rect"]]) > TITLE_COVER_MAX:
                    c_o = None
            if ok_t:
                pick_t = max(ok_t, key=lambda c: c["frame"].scale)
                rep.setdefault("notes", []).append(f"the map was set below the title so the title and subtitle are off the data (they covered {t_cov:.0%} of it); "
                                                   f"it is drawn at {pick_t['frame'].scale / best['frame'].scale:.0%} of the size it had")
                best = pick_t
            elif c_o is not None:
                # 5.24.3 (run day 12, i036.40): the title's other upper corner keeps it off the data at full size
                rep.setdefault("notes", []).append(f"the title block was set in the {other.replace('-', ' ')} corner, where it covers none of the data "
                                                   f"(it covered {t_cov:.0%} in its own corner)")
                title_try["corner"] = other                  # kept for every later placement of this map
                best = c_o
            else:
                findings.append(f("MAP-CART-045", "WARN", f"the title block sits over {t_cov:.0%} of the data and the map cannot be moved below it without "
                                                          f"losing more than {1 - TITLE_SHRINK_MIN:.0%} of its size; shorten the title or subtitle, or move the "
                                                          "title (elements.title.position)"))
    if (inmap and "legend" in best["placed"] and not best["err"] and not (els.get("legend") or {}).get("position") and not forced_legend
            and lo.hides_a_part(best["frame"], data_geoms, best["placed"]["legend"]["rect"], tree=data_tree)):
        # 5.25.13 (run 20, issue 60-36): the legend in its default corner hid a whole piece of the data (Buyeo in north-east Asia, on every
        # page of a realms atlas). It moves to the first other corner where it hides nothing, covers no more data and the map keeps its size;
        # a legend the MapSpec placed stays where it was put
        own = best["placed"]["legend"].get("corner") or lo.corner("legend", els, inmap)[0]
        t_corner = title_try["corner"] or lo.corner("title", els)[0]
        for alt in [c_ for c_ in ("lower-right", "lower-left", "upper-left", "upper-right") if c_ not in (own, t_corner)]:
            legend_try["corner"] = alt
            c_l = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
            if (not c_l["err"] and "legend" in c_l["placed"] and c_l["cover"] <= best["cover"] + 0.02
                    and c_l["frame"].scale >= 0.98 * best["frame"].scale
                    and not lo.hides_a_part(c_l["frame"], data_geoms, c_l["placed"]["legend"]["rect"], tree=data_tree)):
                rep.setdefault("notes", []).append(f"the legend was set in the {alt.replace('-', ' ')} corner: in its own corner it hid a whole part of the data")
                best = c_l
                break
            legend_try["corner"] = None
    if inmap and "legend" in best["placed"] and not best["err"]:
        rep["legend_place"] = {"corner": best["placed"]["legend"].get("corner"), "moved": bool(legend_try["corner"]) and not forced_legend,
                               "hides": bool(lo.hides_a_part(best["frame"], data_geoms, best["placed"]["legend"]["rect"], tree=data_tree))}
    if (inset is not None and inset_on == "auto" and inset_cfg.get("position") == "auto" and "inset" in best["placed"] and best["occ"] is not None
            and not best["err"] and lo.covered_fraction(best["frame"], best["occ"], [best["placed"]["inset"]["rect"]]) > 0):
        # 1.14.0: `elements.inset_map.position: auto` asks for 0.24.0's rule: a locator that would sit on data moves to a free corner, or is
        # left off; it never covers data
        moved = None
        for corner in ("lower-left", "upper-left", "upper-right"):
            inset_try["corner"] = corner
            c = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
            if not c["err"] and "inset" in c["placed"] and c["cover"] <= best["cover"] and \
                    lo.covered_fraction(c["frame"], c["occ"], [c["placed"]["inset"]["rect"]]) == 0:
                moved = c
                break
        if moved is not None:
            best = moved
            rep.setdefault("notes", []).append(f"locator: moved to the {inset_try['corner'].replace('-', ' ')} corner so it covers no data (position: auto)")
        else:
            inset_try.update(corner=lo.default_corner("inset_map"), drop=True)
            best = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
            inset = None
            rep.setdefault("notes", []).append("locator: left off, because in every corner it would have covered part of the data (position: auto)")
    elif (inset is not None and inset_on == "auto" and "position" not in inset_cfg and "inset" in best["placed"] and best["occ"] is not None
            and not best["err"]):
        # 1.14.0: the automatic locator keeps its corner, lower right, as every element keeps its default corner unless the
        # MapSpec moves it. It stays when it covers no more of the data than the elements may (fit_cover_pct, after the map has been moved);
        # past that it is left off and the notes say so. 1.13 moved it to another free corner (0.24.0), which put it upper right in testing.
        inset_cover = lo.covered_fraction(best["frame"], best["occ"], [best["placed"]["inset"]["rect"]])
        # 5.25.11 (run 18, item 52 issue 16): within the limit, a locator that hides a whole piece of the data (Corsica) is still moved
        hides = inset_cover > 0 and lo.hides_a_part(best["frame"], data_geoms, best["placed"]["inset"]["rect"], tree=data_tree)
        too_much = inset_cover > fit_limit or hides
        stacked = None
        if too_much and "legend" in best["placed"]:
            # 5.10.0: before the locator is left off, it is tried under the legend (above it in a lower corner), where the
            # elements already are; it stays only where it covers no data and the map keeps its size
            inset_try.update(beside="legend")
            c = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
            if (not c["err"] and "inset" in c["placed"] and c["frame"].scale >= best["frame"].scale - 1e-9 and c["cover"] <= best["cover"] + 1e-9
                    and lo.covered_fraction(c["frame"], c["occ"], [c["placed"]["inset"]["rect"]]) == 0):
                stacked = c
            else:
                inset_try.pop("beside", None)
        if stacked is None and too_much and fit_mode != "overlay":      # overlay never shrinks the map
            # 5.22.0 (run day 4, item 11; the Q-11 rule): before the locator is left off, the map is made smaller so the locator has its lower
            # right corner clear of the data: a strip on the right or along the bottom, whichever keeps the map larger (at least 60%)
            ir = best["placed"]["inset"]["rect"]
            gap_ = lo.CORNER_INSET_MM
            r0 = tuple(best["reserve"])
            shrunk = []
            # 5.25.17 (run 24, item 72): the strip along the bottom pushed Oklahoma up under the legend, which then hid its north-east corner;
            # the move may not put the other elements on the data, and a part of each strip is tried before the whole of it
            f_cap = max(fit_limit, float(best.get("fcover", 0.0))) + 1e-9
            wr, hb = ir.x1 - ir.x0 + gap_, ir.y1 - ir.y0 + gap_
            lg_ = best["placed"].get("legend")
            lh = lg_["rect"].h + gap_ if lg_ and float(best.get("fcover", 0.0)) <= 0 and str(lg_.get("corner") or "").startswith("upper") else 0.0
            full, whole = ((0.0, 0.0, wr, 0.0), (0.0, 0.0, 0.0, hb)), []
            for add in (*full, *((0.0, 0.0, 0.0, hb * k) for k in (0.25, 0.5, 0.75)), *((0.0, 0.0, wr * k, 0.0) for k in (0.25, 0.5, 0.75)),
                        *((0.0, lh * k, 0.0, hb) for k in (0.6, 0.8, 1.0) if lh)):
                c = evaluate(tuple(a + b for a, b in zip(r0, add)), best.get("pan", (0.0, 0.0)))
                if (not c["err"] and "inset" in c["placed"] and c["frame"].scale >= 0.6 * best["frame"].scale and float(c.get("fcover", 0.0)) <= f_cap
                        and lo.covered_fraction(c["frame"], c["occ"], [c["placed"]["inset"]["rect"]]) <= fit_limit
                        and not lo.hides_a_part(c["frame"], data_geoms, c["placed"]["inset"]["rect"], tree=data_tree)):
                    shrunk.append(c)
                    whole.append(add in full)
            if any(whole):
                # a part of a strip leaves the locator over an edge of the data: beside a whole strip that serves, only one clear of the data counts
                shrunk = [c for c, w in zip(shrunk, whole) if w or (float(c.get("fcover", 0.0)) <= 0 and c["cover"] <= 0)]
            if shrunk:
                # clear of the data at a size within LOCATOR_CLEAR_MIN of the largest, else the largest
                top_k = max(c["frame"].scale for c in shrunk)
                clear = [c for c in shrunk if float(c.get("fcover", 0.0)) <= 0 and c["frame"].scale >= LOCATOR_CLEAR_MIN * top_k]
                pick_s = max(clear or shrunk, key=lambda c: (round(c["frame"].scale / best["frame"].scale, 2), -float(c.get("fcover", 0.0))))
                k_s = pick_s["frame"].scale / best["frame"].scale
                # 5.25.11 (examples gate): a frame with room to spare moves the map aside at full size; "reduced to 100%" said nothing
                how = f"the map was reduced to {k_s:.0%}" if k_s < 0.995 else "the map was moved aside at full size"
                rep.setdefault("notes", []).append(f"locator: kept in its corner (lower right); {how} so it no longer covers the data "
                                                   f"(it would have covered {inset_cover:.0%}" + (" and hidden a whole part of it)" if hides else ")"))
                best = pick_s
                inset_cover = 0.0
                too_much = False             # 5.25.11 (suite): the shrunk map clears the corner, so the locator stays (52-16 had left it off)
        if stacked is not None:
            best = stacked
            side = "under" if not best["placed"]["legend"]["corner"].startswith("lower") else "above"
            rep.setdefault("notes", []).append(f"locator: moved {side} the legend, because in its corner (lower right) it would have covered "
                                               f"{inset_cover:.0%} of the data; there it covers none")
        elif too_much:
            inset_try.update(corner=lo.default_corner("inset_map"), drop=True)
            best = evaluate(best["reserve"], best.get("pan", (0.0, 0.0)))
            inset = None
            rep.setdefault("notes", []).append(f"locator: left off, because in its corner (lower right) it would have covered {inset_cover:.0%} of the data"
                                               + (" and hidden a whole part of it" if hides else "")
                                               + ", and under the legend it did not fit clear of the data; give elements.inset_map.position to place it elsewhere")
        elif inset_cover > 0:
            rep.setdefault("notes", []).append(f"locator: kept in its corner (lower right), over {inset_cover:.1%} of the data")
    frame, occ, info, _items, placed = best["frame"], best["occ"], best["info"], best["items"], best["placed"]
    if best["err"]:
        findings.append(f("MAP-SPEC-005", "BLOCK", best["err"]))
    if fit_mode not in ("shrink", "fixed") and best["items"] and not best["err"]:            # 1.3.0 (R1-FIT): what the fit did, in the report and the notes
        scale_pct = best["frame"].scale / full_scale * 100 if full_scale else 100.0
        pan_ = tuple(round(float(v), 1) + 0.0 for v in best.get("pan", (0.0, 0.0)))
        moved_ = list(best.get("slid") or [])
        rep["fit"] = {"mode": fit_mode, "cover_limit_pct": round(fit_limit * 100, 2), "focus_basis": "focus-layer" if focus_name else "data",
                      "pan_mm": list(pan_), "scale_pct": round(scale_pct, 1), "cover_before": round(float(fit_before or 0.0) * 100, 2),
                      "cover_after": round(float(best.get("fcover", 0.0)) * 100, 2), "moved": moved_,
                      "room_mm": [round(float(v), 2) for v in best.get("room", (0.0, 0.0, 0.0, 0.0))]}
        plan.fit_record = rep["fit"]                     # 5.15.0 (R6): written into the SVG, so every reader takes the fit's own share
        names = [k for k in placed if not (k == "inset" and auto_locator)]
        what = ", ".join(n.replace("_", " ").replace("scale", "scale bar").replace("north", "north arrow") for n in names)
        basis = "the study area" if focus_name else "the data"
        parts = []
        if pan_[0]:
            parts.append(f"{abs(pan_[0]):.0f} mm {'right' if pan_[0] > 0 else 'left'}")
        if pan_[1]:
            parts.append(f"{abs(pan_[1]):.0f} mm {'down' if pan_[1] > 0 else 'up'}")
        if parts or scale_pct < 99.95 or moved_:
            note = ("the map was moved " + " and ".join(parts) + "; " if parts else "") + \
                   (f"the {', '.join(moved_)} slid along the frame edge; " if moved_ else "") + \
                   f"the {what} now cover {best.get('fcover', 0.0) * 100:.1f}% of {basis} (limit {fit_limit * 100:g}%); scale kept at {scale_pct:.0f}%"
            rep.setdefault("notes", []).append(note)
            findings.append(f("MAP-SPEC-009", "INFO", note))
        if fit_mode == "overlay" and best.get("fcover", 0.0) > fit_limit:
            findings.append(f("MAP-SPEC-010", "WARN", f"extent.fit overlay: the map elements cover {best['fcover'] * 100:.1f}% of {basis}, over the "
                                                      f"{fit_limit * 100:g}% limit; the map is never shrunk in this mode (use fit: auto to allow it)"))
    rep["frame_scale_mm_per_unit"] = frame.scale
    rep["map_window"] = {"crs": plan.crs, "extent": [round(float(v), 6) for v in frame.visible], "rect_mm": [map_rect.x0, map_rect.y0, map_rect.x1, map_rect.y1], "page_mm": [W, H]}
    findings += window_lonlat(plan, rep, frame.visible)       # 3.4.0 (Antakya #9): the window drawn, in lon/lat
    if plan.basemap or any(l.kind == "raster" for l in plan.layers):
        # 1.21.0: what the rasters, the relief and the ground were read for; build_map reads again when the frame left it
        rep["raster_window"] = [round(float(v), 6) for v in (getattr(plan, "raster_window", None) or mp.plan_visible_pad(plan))]
    if data_lim:
        raw = lo.Frame.fit(map_rect, plan.extent, pad_pct).visible
        L0, L1, L2, L3 = _lims(data_lim)
        if raw[0] < L0 or raw[1] < L1 or raw[2] > L2 or raw[3] > L3:
            k = frame.scale / lo.Frame.fit(map_rect, plan.extent, pad_pct).scale
            held = [side for side, v in zip(SIDES, data_lim) if v is not None]
            note = ("the frame was kept on the data of the rasters that fill the map (their files end just past the first frame on the "
                    + " and ".join(held) + (f"; zoomed in {100 * (k - 1):.0f}%" if k > 1.0005 else "") + "), so no strip of bare ground shows along that edge")
            rep.setdefault("notes", []).append(note)
            findings.append(f("MAP-SPEC-009", "INFO", note))
    findings += coverage_findings(plan, frame)
    rep["frame"] = {"rect_mm": [round(frame.rect.x0, 3), round(frame.rect.y0, 3), round(frame.rect.x1, 3), round(frame.rect.y1, 3)],
                    "scale": frame.scale, "cx": frame.cx, "cy": frame.cy,
                    "visible": [float(v) for v in frame.visible], "crs": str(plan.crs)}     # 5.13.0 (C4): what a video's camera crops from          # 1.3.0: the frame itself, so a sheet can show its panels share it
    rep["overlay_cover"] = best["cover"]
    rep["data_cover"] = float(occ.mean()) if occ is not None else 0.0
    if len(data_geoms):
        bx = shapely.bounds(data_geoms[~shapely.is_missing(data_geoms) & ~shapely.is_empty(data_geoms)]).astype("float64")
        if len(bx):
            x0, y0, x1, y1 = bx[:, 0].min(), bx[:, 1].min(), bx[:, 2].max(), bx[:, 3].max()
            vx0, vy0, vx1, vy1 = frame.visible
            rep["extent_fill"] = float(min(1.0, ((x1 - x0) * frame.scale) * ((y1 - y0) * frame.scale) / (frame.inner.w * frame.inner.h)))
            rep["data_aspect"] = round(float((x1 - x0) / max(1e-9, y1 - y0)), 3)        # 5.11.0 (J17): the subject's own shape, for MAP-CART-009
            if rep["extent_fill"] < 0.6 and plan.basemap:
                # 2.1.0: a city on a harbour fills little of its frame because much of the frame is water. The share of the
                # frame's land the data covers says whether the frame is too wide; MAP-CART-009 reads it
                try:
                    import treatments as trm
                    land, _w = trm._land_and_water(plan, frame, True)
                    if land is not None and not land.is_empty:
                        lv = land.intersection(shapely.box(vx0, vy0, vx1, vy1))
                        if lv.area > 0:
                            rep["land_share"] = round(float(lv.area / ((vx1 - vx0) * (vy1 - vy0))), 3)
                            rep["land_fill"] = round(float(lv.intersection(shapely.box(x0, y0, x1, y1)).area / lv.area), 3)
                except Exception:  # noqa: BLE001 - the plain fill stands when the ground cannot be read
                    pass
            rep["clipped_features"] = int(((bx[:, 0] < vx0) | (bx[:, 1] < vy0) | (bx[:, 2] > vx1) | (bx[:, 3] > vy1)).sum())
    # 5.20.0 (audit A8): a subject's points that fall wholly outside the frame, per layer (7 of 40 sites were left off a map that said 40)
    try:
        vx0, vy0, vx1, vy1 = frame.visible
        outside = {}
        for l in plan.layers:
            if l.kind != "point" or l.role in ("context", "labels") or (l.spec or {}).get("draw", True) is False or (l.spec or {}).get("fit") is False:
                continue
            g = l.gdf.geometry.values
            g = g[~shapely.is_missing(g) & ~shapely.is_empty(g)]
            if not len(g):
                continue
            b = shapely.bounds(g).astype("float64")
            n_out = int(((b[:, 2] < vx0) | (b[:, 3] < vy0) | (b[:, 0] > vx1) | (b[:, 1] > vy1)).sum())
            if n_out:
                outside[l.id] = [n_out, int(len(g))]
        if outside:
            rep["subject_outside"] = outside
    except Exception:  # noqa: BLE001 - a count, never a stop
        pass
    return frame, info, inset, placed


def _render_body(H, W, banner_h, banner_on, els, findings, fonts, frame, map_rect, on, placed, plan, rep, t):
    """render, stage 5 (1.9.0): the map body: grounds, relief, context, the data layers in order, the frame. Split from render() unchanged."""
    # ---- body
    body: list[str] = []
    bg_fill = t["water"] if plan.basemap else t["background"]
    trt = getattr(plan, "treatments", None) or {}             # 1.4.0 (R2-TREAT)
    import treatments as trm
    body.append(sd.rect(0, 0, W, H, t["background"], extra='class="gm-page"'))          # the classes let an export drop the fills (M16: --transparent)
    paper_svg = trm.paper_markup(plan.style, trt["paper"], W, H) if "paper" in trt else ""
    if paper_svg:
        body.append(paper_svg)
        rep.setdefault("notes", []).append("paper: the pack's paper under the sheet; the ground and the land drawn see-through over it")
    i_map = len(body)
    body.append('<g id="gm-map" clip-path="url(#gm-clip)">')
    body.append(sd.rect(map_rect.x0, map_rect.y0, map_rect.w, map_rect.h, bg_fill, extra='class="gm-frame-bg"' + (f' fill-opacity="{sd.num(PAPER_WATER_OPACITY)}"' if paper_svg else "")))
    body.append(draw_basemap(plan, frame, ground_opacity=0.5 if paper_svg else 1.0))
    if "water_lining" in trt and (plan.basemap or trm.water_layers(plan)):
        wl_svg, wl_fs, wl_notes = trm.water_lining(plan, frame, trt["water_lining"], t)
        body.append(wl_svg)
        findings += wl_fs
        rep.setdefault("notes", []).extend(wl_notes)
    if "grid" in trt:
        body.append(trm.grid_markup(map_rect, trt["grid"], t))
    obstacles: list[Rect] = []
    grat_taken: list[Rect] = []
    if on("graticule", False):
        gsvg, grat_taken = graticule(plan, frame, els.get("graticule") or {}, fonts, [v["rect"] for v in placed.values()])
        body.append(gsvg)
    import glow
    findings += glow.prepare(plan)                            # 5.23.0 (map-types spec T4): glow on a dark ground; MAP-STYLE-006 on a light one
    if getattr(plan, "_glow", None):
        rep.setdefault("notes", []).append(glow.note(plan._glow))
    plan._overlay_rects = [v["rect"] for v in placed.values()]      # 5.23.0 (fixkeys 6): charts keep off the key and the other overlays
    layer_svgs, point_obstacles = draw_layers(plan, frame, rep)
    body += layer_svgs
    ov_ = raster_outline_overlay(plan, frame)         # 5.25.11 (run 17 issue i): coast and borders over an opaque picture
    if ov_:
        body.append(ov_)
        rep.setdefault("notes", []).append("the coast and the borders are drawn over the raster picture, which hides the ground under it")
    if getattr(plan, "polar_cap", None):               # 5.25.17 (run 24, item 71): the round edge of a map cut at a parallel
        mat_, off_ = polar_mat(plan, frame, t)
        body.append(mat_)
        obstacles += off_
    # 5.25.17 (run 24, item 72): the boxes a video lays on the map (its counter, its captions) take no place names: half-covered ones showed as stray letters
    obstacles += [Rect(*(float(v) for v in q)) for q in (els.get("keep_clear") or {}).get("rects_mm") or []]
    obstacles += point_obstacles + grat_taken
    for v in placed.values():
        obstacles.append(v["rect"])
    if banner_on:
        obstacles.append(Rect(map_rect.x0, map_rect.y0, map_rect.x1, map_rect.y0 + banner_h))
    if "hill_glyphs" in trt:                                  # 1.4.0 (R2-TREAT): after the data, before the labels (which avoid them)
        land_, _w = trm._land_and_water(plan, frame, False) if plan.basemap else (None, None)
        hg_svg, hg_rects, hg_fs, hg_notes = trm.hill_glyphs(plan, frame, trt["hill_glyphs"], t, obstacles, land_)
        body.append(hg_svg)
        obstacles += hg_rects
        findings += hg_fs
        rep.setdefault("notes", []).extend(hg_notes)
    co_cfg = els.get("callouts") or {}                      # 0.15.0: callouts take their room before the labels do
    co_svg = ""
    if co_cfg.get("on", bool(co_cfg.get("items"))) and co_cfg.get("items"):
        co_svg, co_rects, co_recs, co_fs = mex.draw_callouts(plan, frame, co_cfg, obstacles, fonts, strong_data=mex.strong_data_mm(plan, frame))
        obstacles += co_rects
        findings += co_fs
        rep["callouts"] = co_recs
    mk_cfg = els.get("marks") or {}                        # 2.0.0: rings, arrows and brackets: drawn over the data, before the labels
    if not mk_cfg.get("items") and mk_cfg.get("on", True) is not False:
        _om = isochrone_origin_marks(plan)                 # 5.25.6 (run 14 item 38): Châtelet was never marked on its own reach map
        if _om:
            mk_cfg = {"on": True, "items": _om}
            rep.setdefault("notes", []).append("marks: the travel times' origin" + ("s are" if len(_om) > 1 else " is") + " ringed (elements.marks: {on: false} leaves it off)")
    if mk_cfg.get("on", bool(mk_cfg.get("items"))) and mk_cfg.get("items"):
        mk_svg, mk_rects, mk_fs = mex.draw_marks(plan, frame, mk_cfg, obstacles, fonts, under={k: v["rect"] for k, v in placed.items()})
        co_svg += mk_svg
        obstacles += mk_rects
        findings += mk_fs
        rep["marks"] = len(mk_rects)
    fg_cfg = dict(els.get("figures") or {})                 # 1.19.0: figures take their room before the labels do, and are drawn over the data
    if not fg_cfg.get("on", bool(fg_cfg.get("items"))):
        fg_cfg["items"] = []
    dv_drawn = None
    plan.detail_layers, plan.detail_basemap = [], []
    dv_cfg = els.get("detail") or {}                       # 2.0.0: a closer look at one part of the map, drawn again in a corner (detail_inset)
    if dv_cfg.get("on"):
        import detail_inset as dvi
        try:
            dv = dvi.for_map(plan, dv_cfg, legend_w=(rep.get("legend_size_mm") or [None])[0])
            fg_cfg["items"] = list(fg_cfg.get("items") or []) + [dv["figure"]]
            dv_drawn = dv                                    # 5.5.0: its window is outlined once the inset has a place
            import schematic as _sch                         # 5.23.0 (cold read of the golden schematic): the inset keeps off the stations,
            if _sch.is_schematic(plan.spec):                 # and the stations' names keep off the lines
                dv["figure"].update(_sch.keep_off(plan, frame, to_sheet))
                obstacles += _sch.line_obstacles(plan, frame, to_sheet)
            plan.detail_layers = list(dv.get("credit_layers") or [])
            plan.detail_basemap = list(dv.get("credit_basemap") or [])
            findings += dv["findings"]
            rep.setdefault("notes", []).extend(dv["notes"])
            rep["detail"] = {"window": [round(v, 2) for v in dv["window"]], "size_mm": [dv["figure"]["w_mm"], dv["figure"]["h_mm"]]}
        except Exception as ex:  # noqa: BLE001 - a detail inset never stops a map
            findings.append(f("MAP-SPEC-005", "WARN", f"the detail inset could not be drawn ({str(ex)[:200]}); the map was built without it"))
    sc_cfg = els.get("section") or {}
    if sc_cfg.get("on", bool(sc_cfg.get("line"))) and sc_cfg.get("line"):
        import section as sec                                # 1.20.0: a terrain cross-section, drawn as a figure
        try:
            sc = sec.for_map(plan, sc_cfg, map_w_mm=getattr(map_rect, "w", None))
            fg_cfg["items"] = list(fg_cfg.get("items") or []) + [sc["figure"]]
            sec.LAST_SHEET.clear()
            body.append(sec.map_line(plan, frame, sc["line"], sc["ends"], t, float(fonts["label"]), to_sheet))
            obstacles += [Rect(*bx) for bx in sec.LAST_SHEET.get("end_boxes") or []]     # 5.24.2 (item 31.14): the names keep off the end letters
            sc["figure"]["_avoid"] = sec.keep_off()          # 5.22.0 (run day 8, item 24): the box keeps off the cut and its ends
            rep.setdefault("notes", []).extend(sc["notes"])
            rep["section"] = {"length_m": round(sc["profile"]["length_m"], 1), "shadow_share": sc["profile"].get("shadow_share"),
                              "sun_off_deg": sc["profile"].get("sun_off_deg")}
        except Exception as ex:  # noqa: BLE001 - a section never stops a map
            findings.append(f("MAP-SPEC-005", "WARN", f"the section could not be drawn ({str(ex)[:200]}); the map was built without it"))
    st_cfg = els.get("strip") or {}
    if st_cfg.get("on", bool(st_cfg.get("layer"))) and st_cfg.get("layer"):
        import route_strip as rs_                            # 3.7.0 (B4): a line's stops drawn straight, with stacked bars
        try:
            sp = rs_.for_map(plan, st_cfg, map_rect, float(fonts["label"]))
            fg_cfg["items"] = list(fg_cfg.get("items") or []) + [sp["figure"]]
            rep.setdefault("notes", []).extend(sp["notes"])
            rep["strip"] = sp["info"]
        except rs_.StripError as ex:
            findings.append(f("MAP-SPEC-005", "WARN", f"the strip could not be drawn ({ex}); the map was built without it"))
    if fg_cfg.get("items"):
        fg_svg, fg_rects, fg_fs, fg_notes = mex.place_figures(plan, map_rect, placed, fg_cfg, plan.spec_path.parent)
        co_svg += fg_svg
        obstacles += fg_rects
        findings += fg_fs
        rep.setdefault("notes", []).extend(fg_notes)
        rep["figures"] = [[round(r.x0, 2), round(r.y0, 2), round(r.w, 2), round(r.h, 2)] for r in fg_rects]
    if dv_drawn is not None:
        if dv_drawn["figure"].get("_placed") and dv_cfg.get("outline", True) is False:
            pass                                             # 5.23.0 (map-types spec T8): a schematic's true-geography inset has no window on the map
        elif dv_drawn["figure"].get("_placed"):
            body.append(dvi.window_outline(frame, dv_drawn["window"], t, title=(dv_cfg.get("title") if dv_cfg.get("window_name", True) else None),
                                           label_pt=float(fonts["label"]), avoid=list(obstacles)))
            if dvi.LAST_NAME_RECT.get("rect") is not None:        # 5.12.0: the names that follow keep off the window's name
                obstacles.append(dvi.LAST_NAME_RECT["rect"])
        else:                                                # 5.5.0: an inset left out takes its window box and its credits with it
            plan.detail_layers, plan.detail_basemap = [], []
            rep.pop("detail", None)
            rep.setdefault("notes", []).append("detail inset: it did not fit, so neither it nor its window box was drawn")
    return body, co_svg, findings, i_map, obstacles, point_obstacles, trm, trt


def _render_labels(H, W, banner_h, banner_on, blocks, body, border, co_svg, dt_cfg, dt_rows, dt_size, els, findings, fonts, fr_style, frame, i_map, info, inset, inset_cfg, legend_fit, logo_beside_scale, logo_box, map_rect, na_cfg0, na_size, na_style, obstacles, on, ornaments, outer_rect, placed, plan, point_obstacles, rep, sb_style, spec, t, tbox, tpl, trm, trt):
    """render, stage 6 (1.9.0): labels (the data's own first, then place, water and admin names) and the overlays drawn at their placed rectangles. Split from render() unchanged."""
    # ---- labels: the data's own first, then the place, water and admin names in what room is left
    lab_svg, lab_stats, taken = draw_labels(plan, frame, obstacles, fonts, tpl)
    body.append(lab_svg)
    after_names: list[Rect] = []
    names_svg, names_stats = draw_names(plan, frame, taken, point_obstacles, fonts, tpl, out_taken=after_names)
    body.append(names_svg)
    lab_stats["names"] = names_stats
    if names_stats.get("script_fallback"):                    # 1.5.0 (R3-SCRIPT): names whose script has no font or shaper here
        miss = names_stats["script_fallback"]
        import script_text as st_
        keys = sorted({st_.key_for(x) or x.lower() for x in miss})
        findings.append(f("MAP-LOC-003", "WARN", f"place names in {', '.join(miss)} script{'s' if len(miss) > 1 else ''} have no font"
                          + ("" if st_.shaper() else " or shaper (uharfbuzz)") + " here, so those names are in English; run doctor --fonts "
                          + ",".join(keys) + " and build again", {"scripts": miss}))
    if names_stats.get("mixed_scripts"):                      # 5.15.0 (R9): said, never changed unasked (local names stay the default)
        findings.append(f("MAP-LOC-005", "INFO", "place names are drawn in two scripts (" + ", ".join(names_stats["mixed_scripts"][:4])
                          + " beside Latin ones); for a reader of English, names: {script: latin} keeps one script (the English name where the "
                          "local one is not in Latin script)", {"names": names_stats["mixed_scripts"]}))
    if any(l.role == "contour" or (l.symbol or {}).get("_isolines") for l in plan.layers):              # contour elevations last: they take the room nothing else wants (M12)
        c_svg, c_stats = draw_contour_labels(plan, frame, after_names or taken, fonts, tpl)
        body.append(c_svg)
        lab_stats["contours"] = c_stats
    rep["labels"] = lab_stats
    body.append("</g>")
    lc = trt.get("line_character") or {}
    if lc.get("style") in trm.LINE_STYLES:                # 1.4.0 (R2-TREAT): the drawn lines only; the data outputs are never jittered
        body[i_map:] = [trm.sketch_map("".join(body[i_map:]), lc, spec["id"])]
        rep.setdefault("notes", []).append(f"line character: {lc.get('style')} (seeded jitter on the drawn lines; the data files keep the true geometry)")
    frame_on = (els.get("frame") or {}).get("on", True) is not False      # 4.2.0: elements.frame: {on: false} draws no line round the map
    body.append(sd.rect(map_rect.x0, map_rect.y0, map_rect.w, map_rect.h, "none", t["frame"], 0.35, 'class="gm-neatline"') if on("neatline") and frame_on else "")
    if border and frame_on:
        b_svg, b_notes = ornaments.frame_border(fr_style, outer_rect, map_rect, frame, plan.crs, t, max(4.5, float(fonts["label"]) - 1.5),
                                                (els.get("frame") or {}).get("bars"), sheet=(W, H))
        body.append(b_svg)
        rep.setdefault("notes", []).extend(b_notes)
    # overlays
    ov: list[str] = []
    if "title" in placed and tbox:
        r = placed["title"]["rect"]
        cells = None
        if tbox.get("box") == "title-block":
            cells = [("Drawing no.", spec["id"]), ("Date", today().isoformat()), ("Scale", info.get("ratio") or ""),
                     ("Revision", str((els.get("title") or {}).get("revision") or "A")), ("Drawn by", plan.brand_name), ("Sheet", plan.tpl_name)]
        ov.append(draw_title_box(tbox, r.x0, r.y0, t, cells))
    if "logo" in placed and logo_box:
        r = placed["logo"]["rect"]
        ov.append(logo_markup(plan, t["land"], r.x0 + logo_box["pad"], r.y0 + logo_box["pad"], logo_box["h"])[0])
    if "legend" in placed and legend_fit:
        r = placed["legend"]["rect"]
        lfr = (els.get("legend") or {}).get("frame", True)
        leg_svg = draw_legend(blocks, legend_fit, r.x0, r.y0, t, header=(els.get("legend") or {}).get("title") or None,
                              frame=lfr if lfr in ("ruled", "cartouche") else lfr is not False)
        for col, pid in (plan.__dict__.get("_hatch") or {}).items():       # 1.4.0: sketch hatches in the swatches too
            leg_svg = re.sub(rf'(<(?:rect|path)\b(?![^>]*data-solid)[^>]*?)fill="{re.escape(col)}"', rf'\1fill="url(#{pid})"', leg_svg, flags=re.I)
        ov.append(leg_svg)
    if "data_table" in placed and dt_size:
        r = placed["data_table"]["rect"]
        ov.append(mex.draw_table(dt_rows, dt_cfg, dt_size, r.x0, r.y0, t, float(fonts["label"])))
    if co_svg:
        ov.append(co_svg)
    if "inset" in placed and inset:
        r = placed["inset"]["rect"]
        ov.append(draw_inset(inset, r.x0, r.y0, t, frame.visible, float(fonts["label"]), highlight=inset_cfg.get("highlight") or {},
                             min_pt=lo.MIN_FONT_PT.get(tpl.get("kind"), 5.0)))
    if "north" in placed:
        r = placed["north"]["rect"]
        if na_style == "compass-rose":                 # 1.4.0 (R2-ORN): 8 or 16 points, in the pack's ink
            import ornaments
            ov.append(ornaments.compass_rose(r.x0 + na_size / 2, r.y0 + (na_size + 1.0) / 2, na_size, info["north"]["rotation"], t.get("ornament") or t["label"],
                                             t["background"], fonts["label"] + 1, int(na_cfg0.get("points") or 8)))
        else:
            ov.append(sd.north_arrow(r.x0 + na_size / 2, r.y0 + (na_size + 1.0) / 2, na_size, info["north"]["rotation"], t["label"], t["background"], t["label"], fonts["label"] + 1,
                                     style=na_style))
    if "scale" in placed:
        r = placed["scale"]["rect"]
        svg_, _, _ = draw_scale_bar(info, r.x0, r.y0 + (0.09 if (logo_box and logo_beside_scale) else 0.5), t, fonts["scale"], bool((els.get("scale_bar") or {}).get("ratio", False)),
                                    style=sb_style, lead_mm=float(rep.get("scale_lead_mm") or 0.0))
        ov.append(svg_)
    if banner_on:
        # 5.24.0 (audit PAR-15): the banner's default text was written here, in the page and in the QGIS layout; its text, colour token and
        # ink come from confidentiality.banner_state, the same for every medium
        bn = cfd.banner_state(plan, els, t)[0]
        ov.append(f'<g class="gm-conf-banner" data-class="{sd.esc(bn["class"])}">')
        ov.append(sd.rect(map_rect.x0, map_rect.y0, map_rect.w, banner_h, bn["fill"], "none"))
        ov.append(sd.text(map_rect.x0 + map_rect.w / 2, map_rect.y0 + banner_h / 2 + fonts["banner"] * PT * 0.35, bn["text"], fonts["banner"], bn["ink"], weight=700, anchor="middle"))
        ov.append("</g>")
    body += ov
    return body,


def _drop_line_stubs(geoms, keep, width_mm: float):
    """Parts of a line on the sheet shorter than `width_mm` are left out where the line has longer parts (the stubs at a join); a line that
    is short all through is kept for MAP-CART-039. -> (geoms, keep, parts dropped)."""
    import shapely
    from shapely.geometry import MultiLineString
    out = list(geoms)
    keep = np.asarray(keep).copy()
    dropped = 0
    for i, g in enumerate(out):
        if not keep[i] or g is None or g.is_empty:
            continue
        parts = list(g.geoms) if g.geom_type == "MultiLineString" else [g] if g.geom_type == "LineString" else None
        if parts is None:
            continue
        lens = shapely.length(np.asarray(parts, dtype=object))
        good = [p for p, ln in zip(parts, lens) if ln >= width_mm]
        if len(good) == len(parts) or not good:
            continue                 # a line that is short all through stays: MAP-CART-039 marks it or says so
        dropped += len(parts) - len(good)
        if not good:
            keep[i] = False
        else:
            out[i] = good[0] if len(good) == 1 else MultiLineString(good)
    return (np.asarray(out, dtype=object) if isinstance(geoms, np.ndarray) else out), keep, dropped


def render(plan: mp.Plan, frame: "lo.Frame | None" = None, elements_off=()) -> Rendered:
    """The map as one SVG page. 1.3.0 (R1-PANEL): `frame` draws the map in a frame passed in (its rect is the template's map region) instead of
    fitting one, so the panels of a sheet share it exactly; `elements_off` lists the elements the sheet draws once for all of them (legend,
    north_arrow, scale_bar, inset_map, title, logo), which this page then leaves out."""
    if elements_off:
        import copy as _copy
        plan.spec = _copy.deepcopy(plan.spec)
        els_ = plan.spec.setdefault("elements", {})
        for name in elements_off:
            els_[name] = {**(els_.get(name) or {}), "on": False}
    spec, tpl, t = plan.spec, plan.tpl, plan.tokens
    plan.__dict__["_hatch"] = {}
    sd.SCRIPT_FALLBACK.clear()                            # 5.21.1 (item 14): text in a script with no face here is said at the end
    sb.REGION_COUNTRIES.set(list(plan.region.countries) if getattr(plan, "region", None) is not None else None)   # 3.0.0 (G-10)
    OWN_COUNTRIES.set(own_countries(plan))
    if getattr(plan, "style", None) is not None:          # 1.4.0: the plan's pack faces (another plan may have been prepared since)
        tm.use_type({r: f_ for r, f_ in plan.style.type.items() if not f_.get("brand")} or None)
    W, H = tpl["size_mm"]
    fonts = dict(tpl["fonts"])
    els = spec.get("elements") or {}
    findings: list[dict] = []
    rep: dict = {"template": plan.tpl_name, "brand": plan.brand, "crs": plan.crs}

    def on(name: str, default=True):
        v = (els.get(name) or {}).get("on", default)
        return v

    tiles_ = [b for b in plan.basemap if b.get("kind") == "tiles"]
    # 5.11.0 (J11): the detail inset's own layers (their credits join the footer once the inset is drawn, after this fit) keep a line for themselves;
    # a test map's check rebuild shrank the footer to two lines and then blocked MAP-SPEC-005 on the third
    dv0 = els.get("detail") or {}
    detail_extra = (tm.line_height_mm(float(fonts["note"])) if dv0.get("on") and (any(isinstance(x, dict) for x in dv0.get("layers") or [])
                                                                                    or dv0.get("basemap")) else 0.0)
    if tpl.get("footer_fit") and tpl.get("footer_fit_classic") is False and getattr(plan, "look", "classic") == "classic":
        tpl["footer_fit"] = False                 # 1.0.0: a template fitted since 1.0.0 keeps its fixed footer in the classic look
    if tpl.get("footer_fit") and not tiles_:    # M16: the footer takes what its notes need
        grown = lo.fit_footer(tpl, draw_footer(plan, tpl, fonts, {}, [], [], logo_in_map=tpl.get("overlays", tpl.get("layout")) == "in-map")[1]["need_mm"] + detail_extra,
                              (els.get("source_note") or {}).get("room_mm"))
        if grown:
            rep["footer_fit_mm"] = grown
    elif tpl.get("footer_fit") and getattr(plan, "look", "classic") != "classic":
        # 0.19.0: with a tile basemap too, when the prepared tiles still cover the taller frame (the room a shorter footer frees goes to the map)
        trial = dict(tpl)
        grown = lo.fit_footer(trial, draw_footer(plan, trial, fonts, {}, [], [], logo_in_map=tpl.get("overlays", tpl.get("layout")) == "in-map")[1]["need_mm"] + detail_extra,
                              (els.get("source_note") or {}).get("room_mm"))
        if grown:
            vis = lo.Frame.fit(lo.rect_of(trial["map"]), plan.extent, float((spec.get("extent") or {}).get("padding_pct", 5))).visible
            im_ = tiles_[0].get("image") or {}
            bb = im_.get("bbox") or im_.get("bbox_3857")
            if bb and bb[0] <= vis[0] and bb[1] <= vis[1] and bb[2] >= vis[2] and bb[3] >= vis[3]:
                tpl.clear()
                tpl.update(trial)
                rep["footer_fit_mm"] = grown
    import ornaments
    fr_style = str((els.get("frame") or {}).get("style") or "single")       # 1.4.0 (R2-ORN): double or bar-border take a band from the map region
    if (els.get("frame") or {}).get("on", True) is False:
        fr_style = "single"                                                 # 4.2.0: a frame that is off takes no band either
    border = ornaments.border_mm(fr_style) if frame is None else 0.0
    outer_rect = lo.rect_of(tpl["map"])
    if border:
        m_ = dict(tpl["map"])
        m_.update(x=m_["x"] + border, y=m_["y"] + border, w=m_["w"] - 2 * border, h=m_["h"] - 2 * border)
        tpl = {**tpl, "map": m_}
    map_rect = lo.rect_of(tpl["map"])
    pad_pct = float((spec.get("extent") or {}).get("padding_pct", 5))
    import shapely
    # 1.19.0: a layer with `fit: false` is annotation (named landmarks over a relief, a section line): the fit, the cover
    # checks and MAP-CART-009 leave it out. On a picture-led map (a raster other than the hillshade that fills the extent) every vector layer
    # is annotation unless it says `fit: true`: the picture is the subject and fills the frame, so the map is not moved toward the points over
    # it and the locator keeps its corner
    picture_led = raster_led(plan)
    if picture_led:
        rep["picture_led"] = picture_led
    data_parts = [np.asarray(l.gdf.geometry.values, dtype=object) for l in plan.layers
                  if l.role not in ("context", "labels", "contour") and l.kind != "raster"     # a raster fills the frame: overlays may sit on it (M12)
                  and (l.spec.get("fit") is True or (l.spec.get("fit") is not False and not picture_led))]
    data_geoms = np.concatenate(data_parts) if data_parts else np.array([], dtype=object)
    # 2.0.0: multi-part features go into the layout's tree part by part. A feature made of a thousand squares spread over the whole map
    # has a box as wide as the map, so every cell of the occupancy and focus
    # grids was tested against every part of every feature: one picture of that map took over 20 minutes in the fit alone
    data_geoms = lo.layout_parts(data_geoms)
    data_tree = shapely.STRtree(data_geoms) if len(data_geoms) else None          # built once for every layout the overlays try (M16)

    banner_h, banner_on, blocks, conf, dt_cfg, dt_rows, dt_size, findings, inmap, inset, inset_cfg, inset_on, inset_try, legend_fit, logo_beside_scale, logo_box, na_cfg0, na_size, na_style, north_wanted, sb_style, sb_wanted, tbox = _render_overlays(els, findings, fonts, map_rect, on, plan, rep, t, tpl)

    frame, info, inset, placed = _render_fit(H, W, banner_h, data_geoms, data_tree, dt_cfg, dt_size, els, findings, fonts, frame, inmap, inset, inset_cfg, inset_on, inset_try, legend_fit, logo_beside_scale, logo_box, map_rect, na_size, north_wanted, pad_pct, plan, rep, sb_wanted, shapely, spec, t, tbox)

    # ---- scale bar and north arrow findings (for the chosen frame)
    rep["scale"] = {k: info[k] for k in ("scale_denominator", "ratio", "variation", "units", "distortion", "bar_hidden")}
    try:                                                         # 1.5.0: MAP-LOC-001/002, the locale and units chosen and why
        findings += gl.locale_finding(plan, info)
        rep["locale"] = {"country": gl.plan_country(plan), "locale": gl.plan_locale(plan), "units": info.get("units"),
                         "units_reason": info.get("units_reason")}
    except Exception as e:  # noqa: BLE001 - the map does not depend on it
        findings.append(f("MAP-LOC-001", "INFO", f"the country under the centre could not be read ({type(e).__name__}); kilometres and en-GB dates"))
    rep["north"] = info["north"]
    mixed = units_mismatch(spec, info.get("units"), (els.get("scale_bar") or {}).get("units"))
    if mixed and on("scale_bar"):
        findings.append(f("MAP-LOC-002", "INFO", mixed))
    if info["distortion"]["severity"] == "warn" and on("scale_bar"):      # 5.21.0: with no bar there is nothing to be true or false
        findings.append(f("MAP-CRS-003", "WARN", info["distortion"]["message"]))
    elif info["distortion"]["severity"] == "block" and on("scale_bar"):
        findings.append(f("MAP-CRS-003", "BLOCK", info["distortion"]["message"] + "; turn the scale bar off or use another projection"))
    if north_wanted and not info["north"]["show"]:
        findings.append(f("MAP-CART-020", "INFO", "north arrow hidden: " + info["north"]["reason"]))
    if sb_wanted and info["bar"] is None:
        findings.append(f("MAP-CART-021", "INFO", "scale bar hidden: " + info["bar_hidden"]))
    if logo_box and logo_box.get("clear") and "logo" in placed:    # MAP-BRAND-015: nothing inside the logo's clear space
        inside, need = clear_space_intrusions(placed, logo_box)
        if inside:
            findings.append(f("MAP-BRAND-015", "WARN", f"the {', '.join(inside)} sit(s) inside the logo's clear space ({logo_box['clear']:g} of its height, {need:.1f} mm, "
                                                       f"from the {plan.brand} brand pack); move them or the logo"))
    rep["overlays"] = {k: {"corner": v["corner"], "moved_from": v["moved_from"], "reason": v["reason"], "cover": v["cover"],
                           "rect_mm": [round(v["rect"].x0, 2), round(v["rect"].y0, 2), round(v["rect"].x1, 2), round(v["rect"].y1, 2)]} for k, v in placed.items()}
    if inset and "inset" in placed:
        rep["inset"] = {"max_zoom_out": inset["max_zoom_out"], "zoom_out": inset["zoom_out"], "state": inset.get("state"), "crs": inset["crs"], "north": inset.get("north")}
        if "inset" in placed:                     # 5.13.0 (C3): where the locator is and how it maps, so a video can move its box over one picture
            r_i = placed["inset"]["rect"]
            fi = inset["frame"]
            rep["inset"]["rect_mm"] = [round(r_i.x0, 3), round(r_i.y0, 3), round(r_i.x1, 3), round(r_i.y1, 3)]
            rep["inset"]["frame"] = {"rect_mm": [fi.rect.x0, fi.rect.y0, fi.rect.x1, fi.rect.y1], "scale": fi.scale, "cx": fi.cx, "cy": fi.cy,
                                     "inner_mm": [fi.inner.x0, fi.inner.y0, fi.inner.x1, fi.inner.y1]}
            rep["inset"]["main_crs"] = str(inset["main_crs"])
    for k, v in placed.items():
        if v["moved_from"]:
            rep.setdefault("notes", []).append(f"{k} moved from {v['moved_from']} to {v['corner']}: {v['reason']}")

    body, co_svg, findings, i_map, obstacles, point_obstacles, trm, trt = _render_body(H, W, banner_h, banner_on, els, findings, fonts, frame, map_rect, on, placed, plan, rep, t)
    body, = _render_labels(H, W, banner_h, banner_on, blocks, body, border, co_svg, dt_cfg, dt_rows, dt_size, els, findings, fonts, fr_style, frame, i_map, info, inset, inset_cfg, legend_fit, logo_beside_scale, logo_box, map_rect, na_cfg0, na_size, na_style, obstacles, on, ornaments, outer_rect, placed, plan, point_obstacles, rep, sb_style, spec, t, tbox, tpl, trm, trt)

    # ---- title and footer
    if tpl.get("layout") == "in-map":
        title_svg, title_text = "", (tbox["text"] if tbox else "")
    else:
        title_svg, title_text = draw_title(plan, tpl, fonts, findings)
    foot_svg, foot_info = draw_footer(plan, tpl, fonts, info, findings, conf, logo_in_map=inmap)
    body.append(title_svg)
    body.append(foot_svg)
    rep["footer"] = foot_info

    alt = alt_text(plan, title_text, blocks, info)
    svg = assemble(plan, W, H, "".join(body), frame, map_rect, title_text, alt, bool(plan.basemap))
    stem = f"{plan.pack['tokens'].get('output_prefix', '')}{spec['id']}_{plan.tpl_name}{pack_suffix(plan)}_v{today().strftime('%Y%m%d')}"
    if getattr(plan, "style", None) is not None:
        rep["style"] = plan.style.record()
    rep["alt_text"] = alt
    if sd.SCRIPT_FALLBACK and not any(x.get("id") == "MAP-LOC-003" for x in findings):
        # 5.21.1 (item 14): Japanese labels and a Japanese subtitle were drawn in the renderer's fallback face (Droid Sans Fallback) and the
        # PDF then stopped on MAP-OUT-002 "a font other than Inter", with nothing saying why or what to run
        import script_text as st_
        miss = sorted(sd.SCRIPT_FALLBACK)
        keys = sorted({st_.key_for(x) or x.lower() for x in miss if x != "unknown"})
        findings.append(f("MAP-LOC-003", "WARN", f"text in {', '.join(miss)} script{'s' if len(miss) > 1 else ''} (labels, title or notes) has no "
                          "font here, so another face draws it and the PDF will name a font other than Inter (MAP-OUT-002); run doctor --fonts "
                          + (",".join(keys) or "<script>") + " and build again", {"scripts": miss}))
    return Rendered(svg=svg, report=rep, findings=findings, filename_stem=stem, title=title_text, alt_text=alt)


# ---------------------------------------------------------------------------------------------------------------- labels
SAME_NAME_MM = 40.0        # a place name is left out when a data label within this distance says the same name (1.14.0)


def name_key(text) -> str:
    """A name for comparing a data label with a place name: case, accents, punctuation and spacing set aside ("Bremerton", "BREMERTON")."""
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


PLACE_SUFFIXES = {"terminal", "ferry", "station", "stop", "dock", "pier", "port", "harbor", "harbour", "landing", "transit", "center", "centre",
                  "downtown", "city", "town", "wsf", "ferries", "and", "the", "of",
                  # 5.25.10 (run day 18, issue 53-17): a district's own label ("Bayfront Subzone") names the place under it ("Bayfront")
                  "subzone", "zone", "planning", "area", "district", "ward", "quarter", "neighbourhood", "neighborhood", "borough", "precinct",
                  # 5.25.13 (run 20, issue 58-12): a main station's own words ("Zürich HB", "Wien Hbf", "Milano Centrale", "Lyon Part-Dieu"
                  # is a venue): the city's place point was drawn beside the origin "Zürich HB"
                  "hb", "hbf", "bf", "bahnhof", "hauptbahnhof", "gare", "centrale", "centraal", "central", "termini", "stazione", "estacion",
                  "sbb", "main", "union", "railway", "rail"}


def says_place(label_key: str, place_key: str) -> bool:
    """Whether a data label already names a place: the same name, or the place's name followed only by words for a stop on a network
    ("Bremerton terminal", "Bremerton (WSF)"). A venue in the place ("Los Angeles Memorial Coliseum") does not name the place."""
    if not place_key or not label_key.startswith(place_key):
        return False
    rest = label_key[len(place_key):]
    if not rest:
        return True
    return rest.startswith(" ") and all(w in PLACE_SUFFIXES for w in rest.split())


@_role("label")
def _label_value(v, lb: dict) -> str:
    """5.23.0 (cold read of the golden isolines: the stations carried no values): labels[].decimals sets a number's decimals (a measured
    value written as 24.5, not 24.4723); otherwise the value as it is."""
    d = lb.get("decimals")
    if d is not None and isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool) and np.isfinite(float(v)):
        return f"{float(v):.{int(d)}f}"
    return str(v)


def draw_labels(plan: mp.Plan, frame: lo.Frame, obstacles: list[Rect], fonts: dict, tpl: dict) -> tuple[str, dict]:
    import shapely
    t = plan.tokens
    out = []
    stats = {"layers": {}}
    pt = fonts["label"]
    floor = body_label_floor(plan, tpl)
    taken = list(obstacles)
    said: list = []
    sparse_ids = {id(r) for r in getattr(plan, "_sparse_point_obstacles", obstacles)}
    point_ids = {id(r) for r in getattr(plan, "_point_obstacles", [])}
    dense_ids = point_ids - sparse_ids
    import map_emphasis as me
    message = plan.spec.get("message")
    # 1.22.0: the names of directly labelled layers (legend.direct) are placed first, so a line or category that left the key has first call on the room
    for lb in list(getattr(plan, "direct_labels", None) or []) + list(plan.spec.get("labels") or []):
        l = next((x for x in plan.layers if x.id == lb["layer"]), None)
        if l is None:
            continue
        direct = bool(lb.get("direct")) and getattr(l, "direct_texts", None) is not None
        if direct:                                        # the names live on the plan, not in the data: a copy of the layer carries them here only
            import copy as _copy
            l = _copy.copy(l)
            l.gdf = l.gdf.assign(**{mp.DIRECT_FIELD: np.asarray(l.direct_texts, dtype=object)})
        hl_rows = getattr(l, "highlight", None)
        hl_rows = np.asarray(hl_rows, dtype=bool) if hl_rows is not None and len(hl_rows) == len(l.gdf) else None

        def lifted(prio, rows, vals):
            """1.22.0, labels by the message: a feature the message names is labelled first and bold; a highlighted feature next and
            semibold; a direct label semibold. -> (priorities, weights; 0 keeps the layer's own weight). Nothing changes on a map whose
            message names no label and whose layer has no highlight."""
            prio = np.array(prio, dtype="float64", copy=True).reshape(-1) if np.ndim(prio) else np.full(len(rows), float(prio))
            w = np.zeros(len(prio), dtype=int)
            if not len(prio):
                return prio, w
            span = float(np.nanmax(np.abs(prio))) + 1.0
            if hl_rows is not None:
                m = hl_rows[np.asarray(rows, dtype=int)]
                prio[m] += 2 * span
                w[m] = 600
            named = me.named_in(message, [str(v) for v in vals]) if message else set()
            if named:
                m2 = np.fromiter((str(v) in named for v in vals), dtype=bool, count=len(vals))
                prio[m2] += 4 * span
                # 3.4.0 (eval READ-3): bold singles out a few names; when the message names a third or more of a layer's labels (a test map:
                # three of six parks) bold reads as an arbitrary hierarchy, so they keep the layer's weight and are only placed first
                if m2.mean() < NAMED_BOLD_MAX_SHARE:
                    w[m2] = 700
            if direct:
                w = np.maximum(w, 600)
            return prio, w
        field_ = lb.get("field")
        if field_ not in l.gdf.columns:
            raise mp.PlanError(f"labels: layer '{l.id}' has no field '{field_}'", gc.EXIT_USAGE)
        size = float(lb.get("size", pt))
        if size < floor:                                  # 3.7.0 (B3, D11): drawn at the sheet's minimum, and said, never dropped
            stats.setdefault("raised", {})[l.id] = {"asked_pt": size, "drawn_pt": floor, "sheet": tpl["kind"]}
            size = floor
        gdf = l.gdf
        rows0 = None
        cands = []
        wh_ = lb.get("where")
        if wh_:
            # 5.21.5 (run days 3 and 6 TODO, items 7, 17): labels[].where was ignored (every 5 MW plant labelled); only the rows it keeps are
            # named. A dict is field: value (or a list of values); a string is SQL as a source's `where` is read
            try:
                if isinstance(wh_, list) or (isinstance(wh_, dict) and "column" in wh_ and "column" not in gdf.columns):
                    # 5.27.0 (first pass 41-21): written as the layer's own filter is ({column:, in:}), it was read as two columns the layer
                    # does not have, and every name of the layer was dropped without a word
                    sub_ = mp._filter_rows(gdf.assign(_row_=np.arange(len(gdf))), wh_ if isinstance(wh_, list) else [wh_], {}, l.id, {"steps": [], "notes": []})
                    keep_ = np.zeros(len(gdf), dtype=bool)
                    keep_[np.asarray(sub_["_row_"], dtype=int)] = True
                elif isinstance(wh_, dict):
                    keep_ = np.ones(len(gdf), dtype=bool)
                    for k_, v_ in wh_.items():
                        if k_ not in gdf.columns:
                            raise mp.PlanError(f"labels: layer '{l.id}': where names the column '{k_}', which the layer does not have"
                                               + mp.near_column(k_, gdf.columns), gc.EXIT_USAGE)
                        vals_ = {str(x) for x in (v_ if isinstance(v_, list) else [v_])}
                        keep_ &= gdf[k_].astype(str).isin(vals_).to_numpy()
                else:
                    import geo_io as _gio
                    sub_ = _gio._post_filter(gdf.assign(_row_=np.arange(len(gdf))), str(wh_), None, None, [])
                    keep_ = np.zeros(len(gdf), dtype=bool)
                    keep_[np.asarray(sub_["_row_"], dtype=int)] = True
            except mp.PlanError:
                raise
            except Exception as ex:  # noqa: BLE001 - a filter that cannot be read is the person's to fix
                raise mp.PlanError(f"labels: layer '{l.id}': where could not be read ({str(ex).splitlines()[0][:160]})", gc.EXIT_USAGE) from None
            gdf = gdf[keep_]
            rows0 = np.flatnonzero(keep_)
            if direct or hl_rows is not None:
                hl_rows = hl_rows[keep_] if hl_rows is not None else None

        if lb.get("fit") == "area" and l.kind == "polygon":     # 5.23.0 (map-types spec T10): names that fill their area (area_names)
            import area_names
            svg_a, rects_a, st_a = area_names.draw(plan, l, lb, gdf, frame, taken, floor, field_)
            out.append(svg_a)
            taken += rects_a
            said += [(name_key(tx), float("nan"), float("nan")) for tx in st_a.get("texts") or []]
            stats["layers"][l.id] = {k: v for k, v in st_a.items() if k != "texts"}
            continue

        def labelled(frame_, idx):
            """The rows of `idx` whose label value is not missing (None or NaN), and those values."""
            vals = frame_[field_].to_numpy(dtype=object)[idx]
            ok = np.fromiter((not (v is None or (isinstance(v, float) and v != v)) for v in vals), dtype=bool, count=len(vals))
            return idx[ok], vals[ok]

        def priorities(frame_, idx, default):
            pr = lb.get("priority_field")
            if not (pr and pr in frame_.columns) or not len(idx):
                return np.asarray(default, dtype="float64")
            pv = np.asarray(frame_[pr].to_numpy()[idx], dtype="float64")
            return np.where(np.isfinite(pv), pv, default)

        def top(prio):
            """The candidates place() would try, in its order: highest priority first, ties in row order, at most MAX_CANDIDATES (M16:
            chosen before any candidate object is made, so a layer of 250,000 points builds 2,000 of them)."""
            return np.argsort(-prio, kind="stable")[:le.MAX_CANDIDATES]
        if l.kind == "polygon":
            min_km2 = float(lb.get("min_zoom_area_km2", 0) or 0)
            areas = gdf.to_crs("EPSG:6933").area.to_numpy() / 1e6 if gdf.crs is not None else np.zeros(len(gdf))
            geoms, keep = to_sheet(gdf, frame, True)
            idx = np.where(keep)[0]
            idx = idx[areas[idx] >= min_km2]
            idx, vals = labelled(gdf, idx)
            prio, wts = lifted(priorities(gdf, idx, areas[idx].astype("float64")), idx, vals)
            pick = top(prio)
            idx, vals, prio, wts = idx[pick], vals[pick], prio[pick], wts[pick]
            pts = shapely.point_on_surface(geoms[idx]) if len(idx) else np.array([], dtype=object)
            if direct and len(idx):
                pts = _clear_of_layers_above(plan, l, geoms[idx], pts, frame)
            px_, py_ = (shapely.get_x(pts), shapely.get_y(pts)) if len(idx) else (np.array([]), np.array([]))
            bnds = shapely.bounds(geoms[idx]) if len(idx) else np.zeros((0, 4))
            assigned = np.asarray(l.cls.assigned) if l.cls is not None else None
            if assigned is not None and rows0 is not None and len(assigned) != len(gdf):
                # 5.25.15 (run 22, item 66): labels.where kept some of the areas and the ink was read from the class of another row: Chinle's
                # name was dark on the darkest class
                assigned = assigned[rows0]
            for j, i in enumerate(idx.tolist()):
                fill = None
                if assigned is not None:
                    ci = int(assigned[i])
                    fill = t["no_data"] if ci < 0 else l.colors[ci]
                elif l.fill:
                    fill = l.fill
                how_ = getattr(l, "highlight_rest", None) or {}
                if fill and hl_rows is not None and not hl_rows[i] and not how_.get("keep"):
                    # 5.25.13 (run 20, issue 60-19): a rest area drawn in the brand's greys was named in its category's own colour (Imperium
                    # Romanum on a teal halo over a grey Rome); the name takes the colour the area is drawn in
                    if how_.get("neutral"):
                        fill = mp.neutral_rest_color(t, max(int(assigned[i]), 0) if assigned is not None else 0)
                    elif how_.get("dim", True) and str(fill).startswith("#") and len(str(fill)) == 7:
                        import map_look as _ml
                        fill = _ml.dim(fill)
                cands.append(le.Candidate(str(vals[j]), "area", float(px_[j]), float(py_[j]), float(prio[j]), avail_w=float(bnds[j, 2] - bnds[j, 0]), fill=fill,
                                          weight=int(wts[j]) or None))
        elif l.kind == "point":
            gp, _src = explode_points(gdf)
            mx, my, vis = sheet_points(gp, frame)
            # 1.2.0: the offset is the symbol as drawn: a proportional circle's own diameter, the look's count-based
            # size for plain points (it was the 3 pt default for both, so every label on a proportional layer met its own circle)
            if l.symbol.get("_size_mm") is not None and str(l.symbol.get("shape", "")).lower() != "none":
                d = float(l.symbol["_size_mm"]) / 2
            elif str(l.symbol.get("shape", "")).lower() == "none":
                d = 0.0
            else:
                d = float(l.symbol.get("size", 3)) * mp.PT_MM / 2
            sizes = getattr(l, "_drawn_sizes", None)
            if sizes is not None and rows0 is not None and len(gp) == len(rows0) and len(sizes) == len(l.gdf):
                sizes = np.asarray(sizes)[rows0]                   # 5.25.15: the circles of the rows labels.where kept
            sizes = sizes if (l.role == "proportional" and sizes is not None and len(sizes) == len(gp)) else None
            idx, vals = labelled(gp, np.where(vis)[0])
            # 1.19.0: a MultiPoint is one feature, so it gets one label, at its first part on the map (GNIS keeps its
            # landforms as MultiPoints, and Point Sublime printed twice)
            if _src is not None and len(idx):
                _, first = np.unique(np.asarray(_src)[idx], return_index=True)
                keep = np.sort(first)
                idx, vals = idx[keep], np.asarray(vals, dtype=object)[keep]
            pk_prio = None
            if len(idx) > 1:                              # 5.22.0 (run day 5, item 14): a summit's crowd of peaks is named once, highest first
                import peak_labels as pkl
                if pkl.is_peaks(l, gp, lb):
                    idx, vals, pk_prio, pk_st = pkl.thin(gp, idx, vals, mx, my, lb)
                    if pk_st["held"]:
                        stats.setdefault("peaks", {})[l.id] = pk_st
                        plan.notes.append(f"labels '{l.id}': {pk_st['held']} peak name(s) held back beside a higher peak within "
                                          f"{float(lb.get('cluster_mm') or pkl.CLUSTER_MM):g} mm (labels[].peaks: false names every one)")
            prio, wts = lifted(priorities(gp, idx, -idx.astype("float64") if pk_prio is None else pk_prio),
                               (np.asarray(_src)[idx] if _src is not None else idx), vals)
            pick = top(prio)
            idx, vals, prio, wts = idx[pick], vals[pick], prio[pick], wts[pick]
            for j, i in enumerate(idx.tolist()):
                r_ = float(sizes[i]) / 2 if sizes is not None and sizes[i] > 0 else d
                cands.append(le.Candidate(_label_value(vals[j], lb), "point", float(mx[i]), float(my[i]), float(prio[j]), radius=r_, weight=int(wts[j]) or None))
            if lb.get("merge", True) is not False:         # 5.6.0 (Q-06): two names at one dot are one label ("Provincetown · Cape Cod")
                cands, merged_ = mex.merge_same_dot(cands)
                if merged_:
                    stats.setdefault("merged", {})[l.id] = merged_
        else:                                              # 0.15.0: labels that follow their line
            if size < floor:
                stats["layers"][l.id] = {"placed": 0, "dropped_size": len(gdf)}
                continue
            geoms, _keep = to_sheet(gdf, frame, False)
            svg_l, rects_l, st_l = mex.line_label_markup(plan, l, lb, frame, taken, size, geoms)
            out.append(svg_l)
            taken += rects_l
            # 5.5.0: a river named by its own data label is not named again by the names block (the Gila, twice)
            said += [(name_key(tx), float("nan"), float("nan")) for tx in (st_l.get("texts") or [])]
            stats["layers"][l.id] = {"placed": st_l["placed"], "dropped_collision": st_l["collision"], "dropped_size": st_l["too_short"] + st_l["too_bent"],
                                     "dropped_outside": 0, "along_line": st_l}
            if direct:
                asked = sorted({str(v) for v in l.direct_texts if v is not None})
                stats.setdefault("direct", {})[l.id] = {"asked": asked, "missing": sorted(set(asked) - set(st_l.get("texts") or []))}
            continue
        # 1.14.0: a label may sit over the symbols of another, dense layer (thousands of cell sites left 2 of 6 fire
        # labels on the map); it keeps off its own layer's symbols, sparse layers' symbols and every other label and element
        own = {id(r) for r in (getattr(plan, "_obstacles_by_layer", {}) or {}).get(l.id, [])}
        skip = dense_ids - own
        ty_ = mp.label_type(lb, t, f"labels: layer '{l.id}'")
        if ty_["weight"]:
            for c_ in cands:
                c_.weight = ty_["weight"]
        if l.kind == "point" or lb.get("leaders"):         # 5.5.0: each candidate carries its own id, so the placed ones are known exactly
            for k_, c_ in enumerate(cands):
                c_.style = {**(c_.style or {}), "_cid": k_}
        res = le.place(cands, lo.rect_of(tpl["map"]), [r for r in taken if id(r) not in skip] if skip else taken, size, 400, floor)
        stats["layers"][l.id] = res.as_dict()
        if lb.get("leaders"):
            stats["layers"][l.id]["leaders"] = True
        if direct:
            asked = sorted({str(v) for v in l.direct_texts if v is not None})
            stats.setdefault("direct", {})[l.id] = {"asked": asked, "missing": sorted(set(asked) - {p.text for p in res.placed})}
        stack = lb.get("stack", "auto")
        # 5.27.0 (first pass 5-25): leaders: true on a layer of areas or lines did nothing, and the advice was to turn it on
        if (l.kind == "point" and res.dropped_collision and (lb.get("leaders") or (stack is not False and lb.get("leaders") is not False))) or \
                (l.kind != "point" and lb.get("leaders") and (res.dropped_collision or res.dropped_size)):
            # 5.5.0: a label placed beside its symbol is never drawn again with a leader; it was matched by its text near the
            # symbol, and a long label anchored at its start sat more than 30 mm from it ("Speedwell leaks: both turn back", twice)
            got_ids = {(p.style or {}).get("_cid") for p in res.placed}
            left = [c for c in cands if (c.style or {}).get("_cid") not in got_ids]
            taken_now = taken + [p.rect.grown(le.PAD_MM) for p in res.placed]
            n_st = 0
            if stack is not False and l.kind == "point":
                # 5.6.0 (Q-06): where the left-out labels crowd, they are set as a column off the cluster with leaders that never cross;
                # asked for (leaders or stack: true) from two labels, by default from three
                need = mex.STACK_MIN if (lb.get("leaders") or stack is True) else mex.STACK_MIN + 1
                svg_st, rects_st, done_st = mex.stack_labels(plan, left, frame, taken_now, size, min_size=need)
                if done_st:
                    out.append(svg_st)
                    taken += rects_st
                    taken_now = taken_now + rects_st
                    gone = {id(c) for c in done_st}
                    left = [c for c in left if id(c) not in gone]
                    n_st = len(done_st)
                    stats["layers"][l.id]["stacked"] = n_st
                    stats["layers"][l.id]["dropped_collision"] -= n_st
                    said.extend((name_key(c.text), float("nan"), float("nan")) for c in done_st)
            if lb.get("leaders"):                          # 0.15.0: a leader line for a label with no room beside its symbol
                svg_ld, rects_ld, done_ld = mex.leader_labels(plan, left, frame, taken_now, size, ty_["weight"] or 400, ty_["color"])
                out.append(svg_ld)
                taken += rects_ld
                n_ld = len(done_ld)
                stats["layers"][l.id]["with_leader"] = n_ld
                gone_ = [str(c.text) for c in done_ld]
                stats["layers"][l.id]["dropped_texts"] = [x for x in stats["layers"][l.id]["dropped_texts"] if str(x) not in gone_]
                for k_ in ("dropped_collision", "dropped_size"):
                    took_ = min(n_ld, stats["layers"][l.id][k_])
                    stats["layers"][l.id][k_] -= took_
                    n_ld -= took_
        hatched_ = area_label_on_hatch(plan, l)
        for p in res.placed:
            fg, halo = t["label"], t["label_halo"]
            if p.fill and not hatched_:                   # text and halo swap when the fill is dark, so contrast holds on every class
                # The ink reads on the colour as drawn; a dark class at 40 percent is a pale one
                strength_ = float(getattr(l, "fill_opacity", 1.0) or 0.0) * float(getattr(l, "group_opacity", 1.0) or 1.0)
                fg = cf.text_on(cf.drawn_fill(p.fill, strength_, t["land"]), t["label"], t["background"])
                halo = t["background"] if fg == t["label"] else t["label"]
                if getattr(plan, "look", "classic") != "classic" and strength_ >= SOLID_FILL_OPACITY:
                    halo = p.fill                         # 0.18.0: a halo in the fill's own colour breaks the lines under the text, no sticker
            fg = ty_["color"] or fg
            out.append(sd.text(p.x, p.y, p.text, size, fg, anchor=p.anchor, halo=halo,
                               halo_w=max(0.3, size * PT * 0.22), weight=p.weight or 400))
            taken.append(p.rect.grown(le.PAD_MM))
            said.append((name_key(p.text), (p.rect.x0 + p.rect.x1) / 2, (p.rect.y0 + p.rect.y1) / 2))
    plan._data_label_texts = said                         # 1.14.0: the place names leave out a name a data label already says
    stats["total_candidates"] = sum(v["placed"] + v["dropped_collision"] + v["dropped_size"] + v["dropped_outside"] for v in stats["layers"].values())
    stats["placed"] = sum(v["placed"] for v in stats["layers"].values())
    return '<g class="gm-labels">' + "".join(out) + "</g>", stats, taken


MEDIUM_LABEL_PT = 12.0        # 5.6.0 (Q-10): body labels on a slide (and a 1080p video drawn on it) read across a room at this size or more


def body_label_floor(plan, tpl: dict) -> float:
    """The smallest a map's body label (a data label, a place or water name, a line's name) is set: the sheet's minimum, and on a slide under
    every look but classic MEDIUM_LABEL_PT (a town a size down and a name outside the study area a size smaller stop there)."""
    base = lg.MIN_LABEL_PT["print" if tpl["kind"] == "print" else "slide"]
    if tpl.get("kind") == "slide" and getattr(plan, "look", "classic") != "classic":
        return max(base, MEDIUM_LABEL_PT)
    return base


# ---------------------------------------------------------------------------------------------------------------- names (toponymy, M10)
WATER_SLANT_DEG = 12.0                # water names lean like the tagline: Inter has no italic face, so an oblique stands in for it
ADMIN_MIN_FRAME_SHARE = 0.04          # a state or province is named only when at least this share of the frame is its land
ADMIN_WHOLE_FRAME_SHARE = 0.85        # ...and not when it is the whole map (the title already says which state it is)
POINT_CLEARANCE_MM = 1.5              # a place under a data point symbol (within this distance) is never named: the symbol is the point
CITY_DOT_MM = 0.6                     # the dot that marks a named place when no data symbol marks it
OUTSIDE_NAME_STEP_PT = 1.0          # 0.22.0: a place name outside the study area is this much smaller (visual styling spec 4.2)
TIER_SIZE = {"capital": 0.0, "city": 0.0, "town": -0.5, "village": -1.0}   # pt offsets from the template's label size
BIG_CITY_POP = 1_000_000
NAME_TIER_PRIORITY = {"capital": 3, "city": 2, "town": 1, "village": 0}
OWN_COUNTRIES: "_cv.ContextVar[tuple | None]" = _cv.ContextVar("gmap_own_countries", default=None)


def home_shape_mm(own, window, crs, frame):
    """The map's own countries on the sheet (mm), from the bundled 1:50m countries; None when there are none or they cannot be read."""
    import geopandas as gpd
    import shapely
    if not own or not own[0]:
        return None
    try:
        g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_50m_countries.parquet")
        g = g[g["ISO_A2_EH"].astype(str).str.upper().isin(set(own[0]))]
        g = mp.window_reproject(g[["geometry"]], tuple(window), crs)
        if g is None or not len(g):
            return None
        mm = shapely.transform(shapely.union_all(np.asarray(g.geometry.values, dtype=object)),
                               lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1])))
        return shapely.make_valid(mm)
    except Exception:  # noqa: BLE001 - no countries
        return None


def home_keep_off(own, window, crs, frame):
    """5.25.11 (run 18, item 52 issue 25): a test that a label box (sheet mm) lies over the map's own countries, so a neighbour's name is set
    on its own side of the border (BERN was set over France near Geneva). None when the countries cannot be read."""
    from shapely.geometry import box as _box
    from shapely.prepared import prep
    mm = home_shape_mm(own, window, crs, frame)
    if mm is None:
        return None
    pm = prep(mm)

    def off(r) -> bool:
        b = _box(r.x0, r.y0, r.x1, r.y1)
        return pm.intersects(b) and mm.intersection(b).area > 0.25 * b.area
    return off


def own_countries(plan) -> tuple | None:
    """5.24.4 (run day 12, i035.27): the map's own countries and how strongly their names are preferred: the region's countries (one tier
    up, as since 5.21.5), else the country under the frame's centre (a camera tour's stop, a box) when the look is not classic. On a
    regional or local map that is not classic, a name outside them also ranks a tier down, so the Pyrenees stop of a tour of France names
    French valleys before Pamplona and San Sebastian. -> (countries, strong) or None."""
    reg = list(getattr(getattr(plan, "region", None), "countries", None) or [])
    strong = getattr(plan, "look", "") != "classic"
    if not reg and strong:
        try:
            c = gl.plan_country(plan)
            reg = [c] if c else []
        except Exception:  # noqa: BLE001 - no window: no country of its own
            reg = []
    return (tuple(str(c).upper() for c in reg), strong) if reg else None
MAX_NAME_CANDIDATES = 1500


COAST_SLACK_MM = 0.4             # a large city's point this far off its area's generalized coast still lies in it


def place_in_focus(in_focus, x: float, y: float, tier: str) -> bool:
    """Whether a place's own point lies in the study area; a city's or a capital's may stand just off its generalized coast."""
    if in_focus(x, y):
        return True
    return tier in ("capital", "city") and any(in_focus(x + dx * COAST_SLACK_MM, y + dy * COAST_SLACK_MM) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))


def water_label_color(t: dict, quiet: bool = False) -> str:
    """The colour water names are set in: the brand's `water_label` token when a pack declares one; otherwise the declared colour nearest the
    water's hue that reads at 3:1 on the water (the sequential ramp, the accent, the first class colour, then the label colour). Every colour on
    a map must be a declared token (MAP-BRAND-001), so the colour is chosen among them rather than derived from the water."""
    import colorlib as cl
    if t.get("water_label"):
        return t["water_label"]
    water = t["water"]
    if quiet:
        # 5.25.12 (run 19, issue 55-24): on a page the lake names were set in the strong accent and competed with the data; there the
        # darkest neutral step that reads at 3:1 on the water names it (else the label colour)
        import colorlib as cl_
        for c in reversed(list(t.get("neutral_ramp") or [])):
            if cl_.contrast(c, water) >= 3.0:
                return c
        return t["label"]
    hw = cl.hls(water)[0]
    cands = list(t.get("sequential_ramp") or []) + [t["emphasis"]] + list((t.get("categorical") or [])[:1]) + [t["label"]]
    ok = [c for c in cands if cl.contrast(c, water) >= 3.0]
    if not ok:
        return t["label"]
    # 5.24.2: colorlib's hue is in degrees; the distance was taken as if it ran 0 to 1, so the label colour always won
    return min(ok, key=lambda c: min(abs(cl.hls(c)[0] - hw), 360.0 - abs(cl.hls(c)[0] - hw)))


def admin_label_color(t: dict) -> tuple[str, float]:
    """(colour, opacity) for admin names: a muted neutral that still reads at 3:1 on the land, else the label colour a little faded."""
    import colorlib as cl
    for c in reversed(list(t.get("neutral_ramp") or [])):
        if cl.contrast(c, t["land"]) >= 3.0 and cl.contrast(c, t["background"]) >= 3.0:
            return c, 1.0
    return t["label"], 0.75


def place_tier(adm0cap, featurecla, pop_max) -> str:
    """capital (a national capital), city (a million or more), town, or village (under 50,000)."""
    try:
        cap = int(adm0cap or 0) == 1 or str(featurecla or "").startswith("Admin-0 capital")
    except (TypeError, ValueError):
        cap = False
    pop = float(pop_max or 0) if pop_max == pop_max else 0.0
    if cap:
        return "capital"
    if pop >= BIG_CITY_POP:
        return "city"
    if pop < 50_000:
        return "village"
    return "town"


def caps(text: str) -> str:
    """Upper case for a capital's name; Greek capitals drop their accents (ΑΘΗΝΑ, not ΑΘΉΝΑ), as Greek typography sets them."""
    import unicodedata
    u = str(text).upper()
    if any("\u0370" <= ch <= "\u03ff" or "\u1f00" <= ch <= "\u1fff" for ch in u):
        u = unicodedata.normalize("NFC", "".join(ch for ch in unicodedata.normalize("NFD", u) if ch not in "\u0301\u0300\u0342\u0313\u0314\u0345"))
    return u


def pd_num(v) -> float:
    """5.22.0: a number from a gazetteer cell (0 for a missing or non-numeric one)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f else 0.0


NAMED_PRIORITY = 1e12            # select_places: a place the words name carries this much priority
FOREIGN_FEW_COUNTRIES = 2         # 5.25.12: a map of one or two countries keeps a neighbour's places to its great cities on a wide tier
FOREIGN_MIN_POP = 1_000_000


def select_places(gdf, cfg: dict, tier: dict, cap: bool = True):
    """The places a map may name, from the gazetteer frame (any CRS): rows kept, each with its tier and priority. The scale decides the deepest
    scalerank (SCALE_TIERS); `names.places` narrows it to capitals or major cities; `names.min_pop` applies on the local tier; `names.exclude`
    removes names (here by the gazetteer's own name and its ASCII form; the caller also tests the name as drawn, 2.1.0); `names.max` keeps the
    top N by tier and population (`cap=False`: the caller counts the names it draws, 5.27.0)."""
    import pandas as pd
    if cfg["places"] == "none" or not len(gdf):
        return gdf.iloc[0:0].copy()
    g = gdf.copy()
    # 5.21.5 (run day 3 TODO, item 9): a gazetteer row whose name is all lower case in a cased script ("sharkia", a governorate in GeoNames'
    # towns) is a data error, never drawn as a town
    nm_ = g["name"].astype(str)
    g = g[~(nm_.str.lower().eq(nm_) & nm_.str.upper().ne(nm_))]
    named = message_places(g, cfg.get("_message")) if cfg.get("message_places", True) else set()
    named |= {x for x in (cfg.get("_named_extra") or ()) if x in set(g["name"].astype(str))}     # 5.25.8: an airport the message says
    rank = tier["places"]
    if rank is not None and "scalerank" in g.columns:
        keep = g["scalerank"].astype(float) <= rank
    else:
        keep = pd.to_numeric(g["pop_max"], errors="coerce").fillna(0) >= cfg["min_pop"]
    if named:                                         # 3.0.0 (G-08, V-07): a place the message names is labelled at any scale tier
        keep = keep | g["name"].isin(named)
    g = g[keep].copy()
    g["_named"] = g["name"].isin(named)
    g["_tier"] = [place_tier(a, f, p) for a, f, p in zip(g.get("adm0cap", [0] * len(g)), g.get("featurecla", [""] * len(g)), g["pop_max"], strict=True)]
    if cfg["places"] == "capitals":
        g = g[g["_tier"] == "capital"]
    elif cfg["places"] == "major":
        g = g[g["_tier"].isin(["capital", "city"])]
    if cfg["exclude"] and len(g):                     # 5.25.17 (run 24, item 71): on no place at all the empty list took the columns away
        keys = [c for c in ("name", "nameascii") if c in g.columns]
        g = g[[not any(mp.name_excluded(v, cfg["exclude"]) for v in row) for row in zip(*(g[c] for c in keys), strict=True)]]
    pop = pd.to_numeric(g["pop_max"], errors="coerce").fillna(0)
    # 5.21.5 (run days 4 to 6 TODO, items 10, 12, 13, 17): names of the region the brief names go first, before the neighbours'
    # (Washington's map named Nanaimo, Penticton and Abbotsford but not Seattle, Spokane or Tacoma): one tier up inside the region's countries
    own = OWN_COUNTRIES.get()
    reg = set(own[0]) if own else None
    inreg = (g["iso_a2"].astype(str).str.upper().isin(reg) if reg and "iso_a2" in g.columns and len(reg) < 8 else pd.Series(False, index=g.index))
    own_map = bool(reg and own[1] and "iso_a2" in g.columns and len(reg) < 8)
    # 5.25.14 (run 21, item 63): a place with no country of its own (a town the message names, looked up in GeoNames or OpenStreetMap)
    # is not a neighbour's: Burnaby and Richmond were kept off Canada as foreign names and went unlabelled on a Vancouver map
    known_ = (g["iso_a2"].notna() & ~g["iso_a2"].astype(str).str.strip().str.upper().isin(["", "NAN", "NONE", "-99"])
              if "iso_a2" in g.columns else pd.Series(False, index=g.index))
    outreg = (~inreg & known_ if own_map and (tier.get("tier") not in ("world", "continental") or len(reg) <= FOREIGN_FEW_COUNTRIES)
              else pd.Series(False, index=g.index))
    if own_map and (tier.get("tier") in ("world", "continental") or cfg.get("_foreign_strict")) and len(reg) <= FOREIGN_FEW_COUNTRIES:
        # 5.25.12 (run 19, issues 55-15, 55-18, 55-35, 55-38): a national map of Canada named US and Greenland towns, a second Vancouver and
        # Hamilton (Bermuda) set as a capital in the Atlantic, while Canadian cities went unnamed. On a continental map of one or two
        # countries a neighbour's place is named only when it is a great city (FOREIGN_MIN_POP) or the words name it
        big_ = pd.to_numeric(g["pop_max"], errors="coerce").fillna(0) >= FOREIGN_MIN_POP
        g = g[~outreg | big_ | g["_named"]].copy()
        pop = pd.to_numeric(g["pop_max"], errors="coerce").fillna(0)
        inreg, outreg = inreg.loc[g.index], outreg.loc[g.index]
    # 5.22.0 (run day 4, items 10, 12): on a world or continental map a small country's capital no longer outranks a great city: Caribbean
    # capitals were named while Mexico City, Toronto and Chicago were dropped. A capital under a million ranks with the cities, a city of
    # five million or more with the capitals (each still drawn in its own style)
    wide = tier.get("tier") in ("world", "continental")

    def rank_(t_, p_):
        if wide and t_ == "capital" and p_ < 1_000_000:
            return NAME_TIER_PRIORITY["city"]
        if wide and t_ == "city" and p_ >= 5_000_000:
            return NAME_TIER_PRIORITY["capital"]
        return NAME_TIER_PRIORITY[t_]
    g["_prio"] = [rank_(t, p) * 1e9 + (1e9 if r else 0) - (1e9 if o else 0) + p + (1e12 if n else 0)
                  for t, p, n, r, o in zip(g["_tier"], pop, g["_named"], inreg, outreg, strict=True)]
    g["_out"] = list(outreg)                          # 5.25.11 (run 18, item 52 issue 25): a neighbour's place, named as reference
    # 5.25.13 (55-45): on a national map (continental tier, one or two countries) a place is drawn by its own country, not by the study area
    national = own_map and tier.get("tier") in ("world", "continental") and len(reg) <= FOREIGN_FEW_COUNTRIES
    g["_home"] = list(inreg) if national else [None] * len(g)
    g = g.sort_values("_prio", ascending=False)
    if cfg["max"] is not None and cap:
        g = g.head(int(cfg["max"]))
    return g


OWN_ADMIN_SHARE_K = 0.25          # 5.25.12 (55-17): the map's own provinces are named down to a quarter of the usual frame share


SOLID_FILL_OPACITY = 0.8     # 5.25.13 (55-46): a data area this solid hides the context rivers drawn under it


def _solid_data_tree(plan, frame):
    """An STRtree of the data's own solid areas on the sheet (choropleths and filled polygons at SOLID_FILL_OPACITY or more), or None."""
    import shapely
    parts = []
    for l in plan.layers:
        if l.role == "context" or getattr(l, "kind", None) != "polygon" or getattr(l, "gdf", None) is None or not len(l.gdf):
            continue
        if float(getattr(l, "fill_opacity", 1.0) or 0.0) * float(getattr(l, "group_opacity", 1.0) or 1.0) < SOLID_FILL_OPACITY:
            continue
        if l.role not in ("choropleth", "grid", "hexbin") and not (getattr(l, "symbol", None) or {}).get("_fill"):
            continue
        try:
            parts += [g_ for g_ in to_sheet(l.gdf, frame, True)[0] if g_ is not None and not g_.is_empty]
        except Exception:  # noqa: BLE001
            continue
    return shapely.STRtree(shapely.make_valid(np.asarray(parts, dtype=object))) if parts else None


LAKE_NAME_ON_WATER = 0.5     # 5.25.13 (55-46): at least this share of a lake name's box lies on its lake


def _on_water(shape, rect) -> bool:
    """Whether a lake's name, set in `rect`, lies on the lake: its centre on the water (grown a millimetre) and LAKE_NAME_ON_WATER of its box."""
    import shapely
    try:
        box = shapely.box(rect.x0, rect.y0, rect.x1, rect.y1)
        if not shape.buffer(1.0).contains(box.centroid):
            return False
        return box.area <= 0 or shape.buffer(1.0).intersection(box).area / box.area >= LAKE_NAME_ON_WATER
    except Exception:  # noqa: BLE001 - a shape GEOS cannot read keeps its name, as before
        return True


def main_part(geom):
    """5.25.12 (run 19, issue 57-29): the largest part of a shape, where its name goes: a territory of many islands (Nunavut, whose islands in
    Hudson Bay sit off Quebec's coast) is named on its main body, not on whichever part point_on_surface picks."""
    parts = list(getattr(geom, "geoms", []) or [])
    if len(parts) < 2:
        return geom
    polys = [q for q in parts if q.geom_type in ("Polygon", "MultiPolygon")]
    return max(polys, key=lambda q: q.area) if polys else geom


def admin_names_layer(load):
    """The admin-1 areas names come from, worldwide (3.0.0, G-07): the Census states (1:20,000,000) for the United States and Natural Earth's
    1:10m admin-1 for every other country, in one table with a `name` column. A Washington and a British Columbia map name their admin areas
    from this same path."""
    import geopandas as _gpd
    import pandas as _pd
    us = load("states")
    world = load("admin1_world")
    parts = []
    if us is not None and len(us):
        u = us.rename(columns={"NAME": "name"}) if "NAME" in us.columns else us
        u = u.assign(iso_a2="US")
        parts.append(u[["name", "iso_a2", u.geometry.name]].rename_geometry("geometry") if u.geometry.name != "geometry" else u[["name", "iso_a2", "geometry"]])
    if world is not None and len(world):
        import admin1_now
        w = admin1_now.current(world[world["iso_a2"] != "US"] if "iso_a2" in world.columns else world)
        if "name" in w.columns:
            parts.append(w)                                 # the language columns stay: admin_unit_name chooses the name by names.language
    if not parts:
        return None
    crs = parts[0].crs
    return _gpd.GeoDataFrame(_pd.concat([p.to_crs(crs) for p in parts], ignore_index=True), geometry="geometry", crs=crs)


GEONAMES_TOWNS = ("ref.gazetteer.world.place.geonames-cities1000", "ref.gazetteer.world.place.geonames")


# 5.5.0: words of a feature name that are not towns: "Mid-Atlantic Ridge" put a town called Ridge on the map, "Grand Banks" Banks
GENERIC_GEO = {"ridge", "ridges", "bank", "banks", "basin", "basins", "bay", "gulf", "sea", "seas", "ocean", "river", "rivers", "lake", "lakes",
               "mountain", "mountains", "mount", "range", "valley", "valleys", "island", "islands", "isle", "point", "cape", "plain", "plains",
               "plateau", "desert", "strait", "sound", "channel", "canyon", "creek", "falls", "harbor", "harbour", "peninsula", "coast", "shelf",
               "trench", "rise", "seamount", "playa", "wash", "delta", "north", "south", "east", "west", "northern", "southern", "eastern",
               "western", "central", "upper", "lower", "great", "grand", "new", "old", "atlantic", "pacific", "arctic", "indian", "mid",
               "national", "state", "county", "city", "town", "day", "days", "where", "how", "why", "what", "when", "the"}


def subject_words(spec: dict | None, message: str = "") -> set:
    """5.5.0: words that name the map's subject, not a place to look up: a possessive in the title or the message ("The Mayflower's
    Crossing", "Gilbert's rain"), and the words of layer ids and legend titles. They are never looked up as towns."""
    import re as _re
    sp = spec or {}
    el = (sp.get("elements") or {}).get("title") or {}
    texts = [str(el.get("text") or ""), str(el.get("subtitle") or ""), str(message or sp.get("message") or "")]
    out = {m.lower() for t in texts for m in _re.findall(r"\b([A-Z][\w-]+)['’]s\b", t)}
    for ly in sp.get("layers") or []:
        if isinstance(ly, dict):
            out |= {w.lower() for w in _re.split(r"[^A-Za-z]+", str(ly.get("id") or "")) if len(w) > 2}
            lg = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
            out |= {w.lower() for w in _re.findall(r"[A-Za-z]{3,}", str(lg.get("title") or ""))}
    return out


MESSAGE_TOWN_MAX_DEG = 40.0


def country_names() -> set:
    """5.18.0: the bundled Natural Earth country names (and their long forms), never looked up as towns."""
    if "countries" not in _COUNTRY_NAMES:
        out: set = set()
        try:
            import pandas as _pd
            import gmap_common as _gc
            df = _pd.read_parquet(_gc.plugin_root() / "assets" / "basemaps" / "ne_50m_countries.parquet")
            for col in ("NAME", "NAME_LONG", "ADMIN", "NAME_EN"):
                if col in df.columns:
                    out |= {str(x) for x in df[col].dropna()}
        except Exception:  # noqa: BLE001 - no bundled countries here: nothing is skipped, as before
            pass
        _COUNTRY_NAMES["countries"] = out
    return _COUNTRY_NAMES["countries"]


_COUNTRY_NAMES: dict = {}


def message_towns(message, have: set, window, crs, *, fetch: bool = True, skip: set | None = None, exclude=None):
    """3.1.0 (G-07, G-08): towns the message names that the bundled gazetteer lacks (Sandpoint, Moscow), from GeoNames (cities1000, else
    cities15000) inside the map window, as rows shaped like the gazetteer's (name, pop_max, scalerank, featurecla) so select_places takes
    them. Capitalised whole words of three letters or more only. -> (GeoDataFrame or None, the entry id used or None)."""
    import re as _re
    import geopandas as _gpd
    msg = str(message or "")
    phrases = {w.rstrip("'’s").rstrip("'’") if w.endswith(("'s", "’s")) else w for w in _re.findall(r"\b[A-Z][\w'’.-]{2,}(?:\s+[A-Z][\w'’.-]+)*", msg)}
    # 5.25.8 (run 14, item 40.19): a town at the end of a sentence kept its full stop ("Thornton."), so GeoNames never matched it and the
    # carousel slide that said it left it unnamed; a closing full stop goes unless the last word is an abbreviation (D.C.)
    phrases = {(ph[:-1] if ph.endswith(".") and "." not in ph.split()[-1][:-1] else ph) for ph in phrases}
    skip = {x.lower() for x in (skip or set())}
    words = set()
    for ph in phrases:
        parts = [p for p in _re.split(r"[\s-]+", ph) if p]
        if parts and parts[-1].lower() in GENERIC_GEO:      # 5.5.0: "Mid-Atlantic Ridge" is a feature name; neither it nor its parts are towns
            continue
        words.add(ph)
        if len(parts) > 1:
            words |= set(parts)
    words = {w for w in words if w.lower() not in GENERIC_GEO and w.lower() not in skip and not any(p.lower() in skip for p in w.split())}
    if exclude:                                              # 5.5.0: names.exclude is honoured before the lookup, not after it
        words = {w for w in words if not mp.name_excluded(w, exclude)}
    words -= set(have)
    # 5.18.0: a country's name is not a town ("Italy" and "China" were labelled in Texas on a world map), and a window wider than a
    # region (40 degrees of longitude) names no small town the message mentions ("Heritage" from "World Heritage Sites")
    words -= country_names()
    try:
        if float(window[2]) - float(window[0]) > MESSAGE_TOWN_MAX_DEG:
            return None, None
    except (TypeError, ValueError, IndexError):
        pass
    if not words:
        return None, None
    for eid in GEONAMES_TOWNS:
        try:
            import ref_fetch
            e = ref_fetch.find_entry(eid)
            if ref_fetch.cached_path(e) is None:
                if not fetch or map_raster_offline():
                    continue
                ref_fetch.fetch_entry(eid)
            g, _e = mp.load_ref_layer(eid)
        except Exception:  # noqa: BLE001 - not cached and not fetchable here: the message's towns stay unlabelled, as before
            continue
        g = mp.window_reproject(g, window, crs)
        if g is None or not len(g):
            continue
        hit = g[g["name"].astype(str).isin(words) | g.get("asciiname", g["name"]).astype(str).isin(words)]
        if not len(hit):
            return None, eid
        import pandas as _pd
        pop = _pd.to_numeric(hit.get("population", 0), errors="coerce").fillna(0)
        cc_ = hit["country_code"].astype(str).str.upper() if "country_code" in hit.columns else None
        hit = hit.assign(pop_max=pop, nameascii=hit.get("asciiname", hit["name"]), scalerank=10, featurecla="Populated place", adm0cap=0,
                         iso_a2=(cc_ if cc_ is not None else None))
        hit = hit.sort_values("pop_max", ascending=False).drop_duplicates("name")
        return _gpd.GeoDataFrame(hit[["name", "nameascii", "pop_max", "scalerank", "featurecla", "adm0cap", "iso_a2", hit.geometry.name]], geometry=hit.geometry.name, crs=hit.crs), eid
    if fetch and not map_raster_offline():
        # 5.25.6 (run 13 item 37): GeoNames could not be read here (its host is blocked from the cloud), so Ely went unlabelled on a fenland
        # map; OpenStreetMap's place nodes of those names in the window stand in, through Overpass, cached in the working folder
        got = osm_message_towns(sorted(words), window, crs)
        if got is not None:
            return got
    return None, None


AIRPORT_REF = "ref.infrastructure.world.airport.ne10"
AIRPORT_WORD = re.compile(r"\bairports?\b", re.I)


def airport_label(name: str) -> str:
    """Natural Earth's airport name as a reader says it: "Denver Int'l" is "Denver International Airport"."""
    n = re.sub(r"\bInt'?l\.?", "International", str(name or "").strip())
    return n if re.search(r"\b(airport|aeropuerto|aéroport|flughafen|aeroporto)\b", n, re.I) else f"{n} Airport"


def message_airports(message, window, crs, *, fetch: bool = True):
    """5.25.8 (run 14, item 40.19): "commuter rail reached the airport" named a place no gazetteer of towns holds, so the slide left it
    unnamed. When the message says airport(s), Natural Earth's major and mid airports inside the window come back as rows shaped like the
    gazetteer's (at most two, the largest first). -> GeoDataFrame or None."""
    if not AIRPORT_WORD.search(str(message or "")):
        return None
    try:
        import ref_fetch
        e = ref_fetch.find_entry(AIRPORT_REF)
        if ref_fetch.cached_path(e) is None:
            if not fetch or map_raster_offline():
                return None
            ref_fetch.fetch_entry(AIRPORT_REF)
        g, _e = mp.load_ref_layer(AIRPORT_REF)
        g = mp.window_reproject(g, window, crs)
    except Exception:  # noqa: BLE001 - not cached and not fetchable here: the airport stays unnamed, as before
        return None
    if g is None or not len(g) or "name" not in g.columns:
        return None
    if "type" in g.columns:
        g = g[g["type"].astype(str).str.contains("major|mid", case=False, regex=True)] if g["type"].astype(str).str.contains("major|mid", case=False).any() else g
    rank = g["scalerank"].astype(float) if "scalerank" in g.columns else 0
    g = g.assign(_r=rank).sort_values("_r").head(2)
    names = [airport_label(x) for x in g["name"].astype(str)]
    return g.assign(name=names, nameascii=names, pop_max=0, scalerank=10, featurecla="Populated place", adm0cap=0)[
        ["name", "nameascii", "pop_max", "scalerank", "featurecla", "adm0cap", g.geometry.name]]


SAID_FEATURES = ('["place"]', '["railway"="station"]', '["public_transport"="station"]', '["leisure"~"^(park|garden|stadium)$"]',
                 '["natural"~"^(bay|beach|peak|cape)$"]', '["landuse"="harbour"]', '["harbour"="yes"]', '["tourism"="attraction"]')


SAID_STARTERS = {"from", "to", "past", "at", "in", "on", "by", "the", "then", "here", "this", "these", "and", "after", "before", "across",
                 "along", "around", "through", "toward", "towards", "near", "beyond", "inside", "outside", "over", "under", "west", "east",
                 "north", "south", "a", "an", "now", "next", "back", "into", "onto", "via"}


def said_phrases(lines) -> list[str]:
    """The place phrases a tour's captions say: capitalised runs of words ("Darling Harbour", "Central Station", "Moore Park"), each whole,
    never a country's name or a single generic word ("Central", "Harbour"). A feature's own name is kept whole here, unlike message_towns'
    town words: a caption names stations, parks and harbours as well as towns."""
    import re as _re
    out = []
    for line in lines or []:
        for ph in _re.findall(r"\b[A-Z][\w'’.-]{2,}(?:\s+(?:of\s+|the\s+)?[A-Z][\w'’.-]+)*", str(line)):
            words_ = ph.split()
            while len(words_) > 1 and words_[0].lower() in SAID_STARTERS:     # "From Darling Harbour" at a sentence's start
                words_ = words_[1:]
            ph = " ".join(words_)
            ph = ph[:-2] if ph.endswith(("'s", "’s")) else ph
            ph = ph[:-1] if ph.endswith(".") and "." not in ph.split()[-1][:-1] else ph
            if ph.lower() in GENERIC_GEO or ph in country_names() or len(ph) > 60:
                continue
            out.append(ph)
    return list(dict.fromkeys(out))


def said_places(lines, have: set, window, crs, *, fetch: bool = True):
    """5.25.11 (run 17, item 51 issue bq): the places a tour stop's captions name that the map's gazetteer lacks, as gazetteer rows. The towns
    come through message_towns with the message (the captions are added to it); a station, a park or a harbour they name (Central Station,
    Moore Park, Darling Harbour), which no gazetteer of towns holds, from OpenStreetMap's named features of those kinds in the window.
    -> GeoDataFrame or None."""
    phrases = [p for p in said_phrases(lines) if p not in have]
    if not phrases or not fetch or map_raster_offline():
        return None
    return osm_said_features(phrases, window, crs)


def osm_said_features(names: list, window, crs):
    """OpenStreetMap features named as in `names` inside the window (lon/lat) of the kinds a caption names (SAID_FEATURES), each at its centre,
    as gazetteer rows; cached by query under the working folder's osm-places/. None when none is found or no Overpass instance answers."""
    import hashlib
    import json
    import re as _re
    import geopandas as _gpd
    import pandas as _pd
    import gmap_common as _gc
    import osm
    try:
        w, s_, e, n = (float(x) for x in window[:4])
    except (TypeError, ValueError, IndexError):
        return None
    names = [x for x in names if x][:30]
    if not names:
        return None
    alt = "|".join(_re.escape(x).replace('"', "") for x in names)
    body = "\n".join(f'  nwr{k}["name"~"^({alt})$"]({s_:g},{w:g},{n:g},{e:g});' for k in SAID_FEATURES)
    q = f"[out:json][timeout:25];\n(\n{body}\n);\nout center;"
    key = hashlib.sha256(q.encode("utf-8")).hexdigest()[:16]
    cache = _gc.workdir() / "osm-places" / f"{key}.json"
    try:
        if cache.exists():
            doc = json.loads(cache.read_text(encoding="utf-8"))
        else:
            import ogc_http as oh
            h = oh.SafeHTTP(limits={"timeout_s": 40, "max_bytes": 5_000_000, "retries": 0})
            doc, _host, _tried = osm._post_overpass(q, h, lambda _s: None, osm.MIRRORS[:2])
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(doc), encoding="utf-8")
    except Exception:  # noqa: BLE001 - no Overpass instance answers here: the captions' places stay unnamed, as before (MAP-STORY-032 says so)
        return None
    rows = []
    for el in (doc or {}).get("elements") or []:
        tg = el.get("tags") or {}
        at = el if "lat" in el else (el.get("center") or {})
        if not tg.get("name") or "lat" not in at:
            continue
        rows.append({"name": tg["name"], "nameascii": tg.get("name:en") or tg["name"], "pop_max": 0, "scalerank": 10,
                     "featurecla": "Populated place", "adm0cap": 0, "lon": at["lon"], "lat": at["lat"],
                     "_o": 0 if el.get("type") == "node" else 1})
    if not rows:
        return None
    df = _pd.DataFrame(rows).sort_values("_o").drop_duplicates("name").drop(columns=["_o"])
    g = _gpd.GeoDataFrame(df.drop(columns=["lon", "lat"]), geometry=_gpd.points_from_xy(df["lon"], df["lat"]), crs="EPSG:4326")
    return g.to_crs(crs) if crs is not None else g


FEATURE_NAMES_MAX_DEN = 250_000   # 5.25.11 (run 18, issue 54-5): peaks, lakes and highway numbers are named on terrain maps this large or larger
FEATURE_KINDS = ("peaks", "lakes", "roads")
FEATURE_MAX = {"peaks": 8, "lakes": 5, "roads": 3}
PEAK_MM = 1.4                     # the side of a peak's triangle


def feature_names_wanted(plan, den: float) -> tuple[str, ...]:
    """names.features: auto (peaks, lakes and highway numbers on a terrain map at FEATURE_NAMES_MAX_DEN and larger), off, or a list of
    FEATURE_KINDS."""
    want = (plan.spec.get("names") or {}).get("features", "auto")
    if want is False or str(want).lower() in ("off", "false", "none"):
        return ()
    if isinstance(want, (list, tuple)):
        return tuple(k for k in FEATURE_KINDS if k in {str(x).lower() for x in want})
    import map_raster as _mr
    spec = plan.spec or {}
    relief = _mr.terrain_wanted(spec)[0] or any(str(x.get("role")) == "hillshade" for x in spec.get("layers") or [])
    return FEATURE_KINDS if relief and den <= FEATURE_NAMES_MAX_DEN else ()


def osm_features(window, kinds) -> list[dict] | None:
    """OpenStreetMap's named peaks, lakes and numbered highways inside the window (lon/lat): [{kind, name, lon, lat, size}] (size: a peak's
    elevation, a lake's box area in square degrees, a road's 0). Cached by query under the working folder's osm-places/; None when no Overpass
    instance answers and nothing is cached."""
    import hashlib
    import json
    import gmap_common as _gc
    import osm
    try:
        w, s_, e, n = (float(x) for x in window[:4])
    except (TypeError, ValueError, IndexError):
        return None
    bb = f"({s_:.5f},{w:.5f},{n:.5f},{e:.5f})"
    parts = []
    if "peaks" in kinds:
        parts.append(f'  node["natural"="peak"]["name"]{bb};')
    if "lakes" in kinds:
        parts.append(f'  way["natural"="water"]["name"]{bb};\n  relation["natural"="water"]["name"]{bb};')
    if "roads" in kinds:
        parts.append(f'  way["highway"~"^(motorway|trunk|primary)$"]["ref"]{bb};')
    if not parts:
        return []
    q = "[out:json][timeout:25];\n(\n" + "\n".join(parts) + "\n);\nout tags center bb;"
    key = hashlib.sha256(q.encode("utf-8")).hexdigest()[:16]
    cache = _gc.workdir() / "osm-places" / f"features-{key}.json"
    try:
        if cache.exists():
            doc = json.loads(cache.read_text(encoding="utf-8"))
        elif map_raster_offline():
            return None
        else:
            import ogc_http as oh
            h = oh.SafeHTTP(limits={"timeout_s": 40, "max_bytes": 8_000_000, "retries": 0})
            doc, _host, _tried = osm._post_overpass(q, h, lambda _s: None, osm.MIRRORS[:2])
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(doc), encoding="utf-8")
    except Exception:  # noqa: BLE001 - no Overpass instance answers here: the map keeps its place names only (the note says so)
        return None
    return feature_rows(doc)


def feature_rows(doc: dict) -> list[dict]:
    """The rows of an Overpass answer for osm_features (pure: tests feed it a saved answer)."""
    rows = []
    for el in (doc or {}).get("elements") or []:
        tg = el.get("tags") or {}
        at = el if "lat" in el else (el.get("center") or {})
        if "lat" not in at:
            continue
        if tg.get("natural") == "peak" and tg.get("name"):
            try:
                ele = float(str(tg.get("ele") or "0").replace(",", ".").split()[0])
            except ValueError:
                ele = 0.0
            rows.append({"kind": "peaks", "name": tg["name"], "lon": at["lon"], "lat": at["lat"], "size": ele})
        elif tg.get("natural") == "water" and tg.get("name"):
            b = el.get("bounds") or {}
            area = abs((b.get("maxlon", 0) - b.get("minlon", 0)) * (b.get("maxlat", 0) - b.get("minlat", 0))) if b else 0.0
            rows.append({"kind": "lakes", "name": tg["name"], "lon": at["lon"], "lat": at["lat"], "size": area})
        elif tg.get("highway") and tg.get("ref"):
            ref = str(tg["ref"]).split(";")[0].strip()
            rows.append({"kind": "roads", "name": road_ref_name(ref), "lon": at["lon"], "lat": at["lat"], "size": 0.0})
    return rows


def road_ref_name(ref: str) -> str:
    """'99' -> 'Hwy 99'; a ref that already says its network ('US 101', 'I 5', 'A9') stays as it is."""
    return f"Hwy {ref}" if re.fullmatch(r"\d+[A-Z]?", ref) else ref


def feature_names(plan, frame, den: float, taken: list, out: list, map_rect, floor: float, pt: float) -> dict:
    """5.25.11 (run 18, issue 54-5): a terrain map of Whistler named no peak, lake or highway (Whistler Mountain, Green Lake, Hwy 99): the
    names block drew only towns. On terrain maps at FEATURE_NAMES_MAX_DEN and larger, OpenStreetMap's peaks (a small triangle and the name),
    lakes (in the water's ink, slanted) and highway numbers are named after the places, a few of each, the highest and largest first."""
    kinds = feature_names_wanted(plan, den)
    if not kinds:
        return {"on": False}
    win = mp._wgs84_extent(plan)
    rows = osm_features(win, kinds)
    if rows is None:
        plan.notes.append("names: peaks, lakes and highway numbers were not named: no Overpass instance answered and none are cached for this "
                          "window (names.features: off leaves them out)")
        return {"on": True, "fetched": False}
    own = set()
    for l in plan.layers:                                 # a peak the map's own layer already names is not named twice
        g = getattr(l, "gdf", None)
        if g is not None and "name" in getattr(g, "columns", []):
            own |= {str(x) for x in g["name"].dropna().tolist()[:5000]}
    import geopandas as gpd
    t = plan.tokens
    ground = t["land"] if plan.basemap else t["background"]
    size = max(floor, pt - 1.0)
    placed = {}
    for kind in kinds:
        rs = sorted((r for r in rows if r["kind"] == kind and r["name"] not in own), key=lambda r: -r["size"])
        if kind == "roads":
            seen, keep = set(), []
            for r in rs:
                if r["name"] not in seen:
                    seen.add(r["name"])
                    keep.append(r)
            rs = keep
        if not rs:
            continue
        g = gpd.GeoDataFrame(rs, geometry=gpd.points_from_xy([r["lon"] for r in rs], [r["lat"] for r in rs]), crs="EPSG:4326").to_crs(plan.crs)
        mx, my = frame.to_mm(g.geometry.x.to_numpy(), g.geometry.y.to_numpy())
        cands = []
        for i, r in enumerate(rs):
            x, y = float(mx[i]), float(my[i])
            if not (map_rect.x0 < x < map_rect.x1 and map_rect.y0 < y < map_rect.y1):
                continue
            cands.append(le.Candidate(r["name"], "area" if kind == "lakes" else "point", x, y, priority=float(len(rs) - i),
                                      radius=PEAK_MM / 2 if kind == "peaks" else 0.0, style={"tier": "feature", "kind": kind}))
        res = le.place(cands, map_rect, list(taken), size, 400, floor)
        res.placed = res.placed[:FEATURE_MAX[kind]]
        for p in res.placed:
            if kind == "peaks":
                c = next(c for c in cands if c.text == p.text)
                h = PEAK_MM * 0.87
                out.append(f'<path d="M{c.x - PEAK_MM / 2:.2f},{c.y + h / 2:.2f} L{c.x + PEAK_MM / 2:.2f},{c.y + h / 2:.2f} L{c.x:.2f},{c.y - h / 2:.2f} Z" '
                           f'fill="{t["label"]}" stroke="{ground}" stroke-width="0.2" data-name="peak"/>')
                taken.append(Rect(c.x - PEAK_MM / 2, c.y - h / 2, c.x + PEAK_MM / 2, c.y + h / 2))
            ink = water_label_color(t) if kind == "lakes" else t["label"]
            out.append(sd.text(p.x, p.y, p.text, size, ink, weight=400, anchor=p.anchor, halo=ground, halo_w=max(0.3, size * PT * 0.2),
                               slant=12.0 if kind == "lakes" else 0.0, extra=f' data-name="{kind[:-1]}" data-tier="feature"'))
            taken.append(p.rect.grown(le.PAD_MM))
        placed[kind] = len(res.placed)
    if any(placed.values()):
        try:
            import osm
            plan._name_entries = list(getattr(plan, "_name_entries", None) or []) + [mp.library_entry(osm.ENTRY)]
        except Exception:  # noqa: BLE001
            pass
        plan.notes.append("names: " + ", ".join(f"{v} {k}" for k, v in placed.items() if v) + " named from OpenStreetMap (names.features: off leaves them out)")
    return {"on": True, "fetched": True, "placed": placed}


OSM_PLACE_KINDS = ("city", "town", "village", "hamlet", "suburb", "quarter", "neighbourhood", "island", "locality")


def osm_message_towns(words: list, window, crs):
    """(rows shaped like the gazetteer's, the Overpass entry) for OpenStreetMap place nodes named as in `words` inside the window (lon/lat),
    or None when none is found or no Overpass instance answers. The answer is cached by query under the working folder's osm-places/."""
    import hashlib
    import json
    import re as _re
    import geopandas as _gpd
    import pandas as _pd
    import gmap_common as _gc
    import osm
    try:
        w, s_, e, n = (float(x) for x in window[:4])
    except (TypeError, ValueError, IndexError):
        return None
    names = [x for x in words if x and len(x) <= 60][:30]
    if not names:
        return None
    alt = "|".join(_re.escape(x).replace('"', "") for x in names)
    q = (f'[out:json][timeout:25];\n(\n  node["place"~"^({"|".join(OSM_PLACE_KINDS)})$"]["name"~"^({alt})$"]({s_:g},{w:g},{n:g},{e:g});\n);\nout;')
    key = hashlib.sha256(q.encode("utf-8")).hexdigest()[:16]
    cache = _gc.workdir() / "osm-places" / f"{key}.json"
    doc = None
    try:
        if cache.exists():
            doc = json.loads(cache.read_text(encoding="utf-8"))
        else:
            import ogc_http as oh
            h = oh.SafeHTTP(limits={"timeout_s": 40, "max_bytes": 5_000_000, "retries": 0})
            doc, _host, _tried = osm._post_overpass(q, h, lambda _s: None, osm.MIRRORS[:2])
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(doc), encoding="utf-8")
    except Exception:  # noqa: BLE001 - no Overpass instance answers here either: the towns stay unlabelled, as before
        return None
    rows = []
    for el in (doc or {}).get("elements") or []:
        tg = el.get("tags") or {}
        if el.get("type") != "node" or "lat" not in el or not tg.get("name"):
            continue
        try:
            pop = float(str(tg.get("population") or "0").replace(",", "").split()[0] or 0)
        except ValueError:
            pop = 0.0
        rank = {"city": 50000, "town": 10000, "village": 1000}.get(tg.get("place"), 100)
        rows.append({"name": tg["name"], "nameascii": tg.get("name:en") or tg["name"], "pop_max": max(pop, rank), "scalerank": 10,
                     "featurecla": "Populated place", "adm0cap": 0, "lon": el["lon"], "lat": el["lat"]})
    if not rows:
        return None
    df = _pd.DataFrame(rows).sort_values("pop_max", ascending=False).drop_duplicates("name")
    g = _gpd.GeoDataFrame(df.drop(columns=["lon", "lat"]), geometry=_gpd.points_from_xy(df["lon"], df["lat"]), crs="EPSG:4326")
    return (g.to_crs(crs) if crs is not None else g), osm.ENTRY


GEOGRAPHY_LABELS = "ne_10m_geography_labels.parquet"     # 5.5.0 (Q-02): Natural Earth's seas, bays, straits, islands and peninsulas (public domain)
# 5.25.11 (run 17, item 50 issue bd): island groups Natural Earth names only by their islands, named at their middle when the message says them
GEOGRAPHY_GROUPS = {"Svalbard": ("Spitsbergen", "Nordaustlandet")}


def subject_lines_points(plan) -> list:
    """The line and point layers the message names (map_emphasis.subject_layers): the subject a corridor of names is drawn round."""
    try:
        import map_emphasis
        return [l for l in map_emphasis.subject_layers(plan.spec, plan.layers) if l.kind in ("line", "point") and len(l.gdf)]
    except Exception:  # noqa: BLE001
        return []


def subject_corridor(plan, frame, cfg: dict) -> dict | None:
    """5.5.0 (Q-02): when the message names a line or point layer, the subject on the sheet and the reach of the names kept round it
    (names.near_subject_mm, default 22% of the frame's diagonal). A place name further than twice the reach is left out unless the message
    names it. `names: {near_subject: false}` turns it off. None when there is no such subject."""
    import shapely
    if cfg.get("near_subject", True) is False:
        return None
    subj = subject_lines_points(plan)
    if not subj:
        return None
    parts = []
    for l in subj:
        geoms, keep = to_sheet(l.gdf, frame, False)
        parts += [g for g, k in zip(geoms, keep) if k and g is not None and not g.is_empty]
    if not parts:
        return None
    diag = math.hypot(frame.rect.w, frame.rect.h)
    reach = float(cfg.get("near_subject_mm") or 0.22 * diag)
    return {"geom": shapely.union_all(np.asarray(parts, dtype=object)), "reach": reach}


def seas_asked(plan) -> bool:
    """Whether the seas are to be named by request: names.marine: true, or names.marine set with the person's own words (`asks`), whatever its
    value: "with the seas named" recorded beside marine: auto named none, because auto looks at where the subject lies."""
    import policy
    mar = (plan.spec.get("names") or {}).get("marine") if isinstance(plan.spec.get("names"), dict) else None
    return mar is True or (mar is not False and bool(str(policy.asks_of(plan.spec).get("names.marine") or "").strip()))


def subject_at_sea(plan) -> bool:
    """5.5.0 (Q-02): True when most of the subject's line or points lie off the map's land (a crossing, a sea route, a fleet)."""
    import shapely
    if any(float((getattr(l, "raster", None) or {}).get("sea_share") or 0) >= 0.5 for l in plan.layers):
        return True                                      # 5.25.16 (run 23, item 69): a sea floor drawn as the subject: its seas are named
    subj = subject_lines_points(plan)
    land = [g for b in plan.basemap or [] if b.get("kind") in ("land", "country", "state") and b.get("gdf") is not None
            for g in b["gdf"].geometry.values if g is not None and not g.is_empty]
    if not subj or not land:
        return False
    try:
        lu = shapely.union_all(np.asarray(land, dtype=object))
        pts = []
        for l in subj:
            for g in l.gdf.geometry.values:
                if g is None or g.is_empty:
                    continue
                if g.geom_type in ("Point", "MultiPoint"):
                    pts += list(getattr(g, "geoms", [g]))
                else:
                    pts += [g.interpolate(f, normalized=True) for f in np.linspace(0, 1, 40)]
        if not pts:
            return False
        on_land = shapely.contains(lu, np.asarray(pts, dtype=object))
        return float(np.mean(on_land)) < 0.5
    except Exception:  # noqa: BLE001
        return False


OPEN_SEA_SHARE = 0.12            # 5.25.16: a sea that covers this share of the frame is named on the part of it the map shows


def open_sea_candidates(plan, frame, window, have: set) -> list:
    """The seas and oceans that fill the frame and whose own label point lies off it. 5.25.16 (run 23, item 69): a map of the Mariana Trench
    named neither the Philippine Sea nor the Pacific, whose points are far to the west and east."""
    import geopandas as gpd
    import shapely
    try:
        a = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_10m_marine_areas.parquet")
        a = mp.window_reproject(a[~a["name"].astype(str).isin(have)], window, plan.crs)
        geoms, keep = to_sheet(a, frame, True) if a is not None and len(a) else ([], [])
    except Exception:  # noqa: BLE001 - no such file, or no part in the window: no name
        return []
    r, out = frame.rect, []
    for i in np.where(keep)[0]:
        g = shapely.clip_by_rect(geoms[i], r.x0, r.y0, r.x1, r.y1) if geoms[i] is not None else None
        if g is None or g.is_empty or g.area < OPEN_SEA_SHARE * r.w * r.h:
            continue
        part = max(shapely.get_parts(g), key=lambda p: p.area)
        pt = shapely.maximum_inscribed_circle(part, tolerance=2.0).coords[0]        # the middle of its widest open water
        out.append(le.Candidate(str(a["name"].iloc[i]), "area", float(pt[0]), float(pt[1]), 2.9e5, avail_w=part.bounds[2] - part.bounds[0],
                                style={"tier": "water", "kind": "marine"}))
    return out


def geography_label_candidates(plan, frame, window, tier, only_named: str | None = None, said_only: bool = False) -> list:
    """5.5.0 (Q-02): name candidates for the seas and the land shapes in the window, ranked below lakes and rivers and by Natural Earth's
    scalerank; only those whose point lies in the frame, at the tier's water rank and one finer."""
    import geopandas as gpd
    import shapely
    try:
        g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / GEOGRAPHY_LABELS)
    except Exception:  # noqa: BLE001 - the bundled file is missing: no such names, as before
        return []
    lim = tier.get("water")
    if only_named is not None:
        import re as _re
        try:                                             # the named water's own shape, cut to the window: its name goes on the part the map shows
            a = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_10m_marine_areas.parquet")
        except Exception:  # noqa: BLE001
            return []
        a = a[[bool(_re.search(r"(?<![A-Za-z])" + _re.escape(str(n)) + r"(?![A-Za-z])", only_named)) for n in a["name"].astype(str)]]
        a = mp.window_reproject(a, window, plan.crs) if len(a) else a
        if not len(a):
            return []
        geoms, keep = to_sheet(a, frame, True)
        out = []
        for i in np.where(keep)[0]:
            gi = geoms[i]
            if gi is None or gi.is_empty:
                continue
            gi = shapely.clip_by_rect(gi, frame.rect.x0, frame.rect.y0, frame.rect.x1, frame.rect.y1)
            if gi.is_empty or gi.area < 6.0:
                continue
            pt = shapely.point_on_surface(gi)
            b = gi.bounds
            out.append(le.Candidate(str(a["name"].iloc[i]), "area", float(pt.x), float(pt.y), 8e5, avail_w=b[2] - b[0],
                                    style={"tier": "water", "kind": "marine"}))
        return out
    # 5.25.11 (run 17, item 50 issue bd): the place the message is about is named whatever its rank ("Around Svalbard..." left Svalbard
    # unnamed while a Greenland park was labelled); a group Natural Earth names only by its islands is put at their middle
    msg = str((getattr(plan, "spec", None) or {}).get("message") or "")
    said = np.array([_said_in(n, msg) for n in g["name"].astype(str)], dtype=bool) if msg else np.zeros(len(g), bool)
    extra = []
    for grp, members in GEOGRAPHY_GROUPS.items():
        if msg and _said_in(grp, msg) and not (g["name"].astype(str) == grp).any():
            m = g[g["name"].astype(str).isin(members)]
            if len(m):
                extra.append({"name": grp, "featurecla": "island group", "scalerank": 0, "kind": "region",
                              "geometry": shapely.Point(float(m.geometry.x.mean()), float(m.geometry.y.mean()))})
    if extra:
        import pandas as _pd
        g = gpd.GeoDataFrame(_pd.concat([g, gpd.GeoDataFrame(extra, crs=g.crs)], ignore_index=True), crs=g.crs)
        said = np.concatenate([said, np.ones(len(extra), bool)])
    g = g.assign(_said=said)
    if said_only:
        g = g[g["_said"]]
    if lim is not None:
        g = g[(g["scalerank"].astype(float) <= float(lim) + 1) | g["_said"]]
    g = mp.window_reproject(g, window, plan.crs)
    if g is None or not len(g):
        return []
    mx, my, vis = sheet_points(g, frame)
    out = []
    for i in np.where(vis)[0]:
        kind = str(g["kind"].iloc[i])
        pr = (3e5 if kind == "marine" else 2e5) - float(g["scalerank"].iloc[i]) * 1e4
        if bool(g["_said"].iloc[i]):
            pr = 9e5                                     # the message's own place first, above every other name
        out.append(le.Candidate(str(g["name"].iloc[i]), "area", float(mx[i]), float(my[i]), pr, avail_w=None,
                                style={"tier": "water", "kind": "marine" if kind == "marine" else "region", "cla": str(g["featurecla"].iloc[i])}))
    return out


def subject_region_said(cands: list, title: str, region: str = "") -> tuple[list, int]:
    """5.24.3 (i036.38): a land-region name the title already says (BALKANS on "The Balkans in Their Own Scripts") is left off: Natural
    Earth's point for it sat in Thrace and read as a name for that corner, not the whole map."""
    import re as _re
    words = {w.lower().rstrip("s") for w in _re.findall(r"[A-Za-z\u00C0-\u024F]+", title or "") if len(w) > 3}
    keep, n = [], 0
    for c in cands:
        # 5.25.11 (run 17, item 50 issue bd): an island or island group is a shape on the map, not the map's whole ground: "Ice near
        # Svalbard" left Svalbard unnamed. Only a land region (a geoarea, the Balkans) is left to the title
        if str((c.style or {}).get("cla") or "").startswith("island"):
            if region and c.text.strip().lower() == region.strip().lower():      # 5.25.15 (run 22, item 64): the island is the whole map:
                n += 1                                                         # GREAT BRITAIN stood over the Pennines, a name for them
                continue
            keep.append(c)
            continue
        if (c.style or {}).get("kind") == "region" and {w.lower().rstrip("s") for w in _re.findall(r"[A-Za-z\u00C0-\u024F]+", c.text) if len(w) > 3} & words:
            n += 1
            continue
        keep.append(c)
    return keep, n


SUBJECT_FILLED_SHARE = 0.6    # 5.25.15 (run 22, item 66): the share of a state its data polygons fill before the title alone names it


def named_by_title(plan, name: str) -> bool:
    """5.25.15 (run 22, item 66): the map's one region is this state and the title says its name."""
    import re as _re
    if getattr(plan, "look", "") == "classic":
        return False
    region = str(getattr(getattr(plan, "region", None), "name", "") or "").strip().lower()
    title = str((((plan.spec.get("elements") or {}).get("title") or {}).get("text")) or "").lower()
    n = name.strip().lower()
    return bool(n) and n == region and bool(_re.search(r"(?<!\w)" + _re.escape(n) + r"(?!\w)", title))


COUNTRY_NAME_TIERS = ("regional", "continental", "world")    # 5.24.3 (i036.38): country names on a map of several countries
COUNTRY_MIN_FRAME_SHARE = 0.02


def data_footprint(plan, frame):
    """5.25.11 (run 17, item 49 issue z): the box (in the map's CRS) a grid map's data covers, when a visible raster data layer is the map's
    subject and its data ends inside the frame: the names outside it (North Africa's towns under a European grid) labelled a ground the map
    says nothing about. None when there is no such grid, or when vector data layers are drawn too (their places are named as before)."""
    import shapely
    rasters, others = [], 0
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "role", None) in ("context", "contour", "hillshade") or (getattr(l, "spec", {}) or {}).get("visible", True) is False:
            continue
        if getattr(l, "kind", None) == "raster":
            im = (getattr(l, "raster", None) or {}).get("image") or {}
            if im.get("bbox"):
                rasters.append(im)
        elif (getattr(l, "spec", {}) or {}).get("emphasis") != "background":
            others += 1
    if not rasters or others:
        return None
    vx0, vy0, vx1, vy1 = (float(v) for v in frame.visible)
    best = None
    for im in rasters:
        x0, y0, x1, y1 = (float(v) for v in im["bbox"])
        lim = im.get("limits") or (None, None, None, None)
        x0 = max(x0, lim[0]) if lim[0] is not None else x0
        y0 = max(y0, lim[1]) if lim[1] is not None else y0
        x1 = min(x1, lim[2]) if lim[2] is not None else x1
        y1 = min(y1, lim[3]) if lim[3] is not None else y1
        b = shapely.box(max(x0, vx0), max(y0, vy0), min(x1, vx1), min(y1, vy1))
        # 5.25.12 (run 19, item 57 issues 57-16, 57-20): a lat/lon grid in a conic display bends, and the inner box of its bounds left out the
        # south of the data (Toronto, Winnipeg, Calgary unnamed under an RDPS temperature grid); the picture's own drawn cells say where it is
        shape = drawn_footprint(im)
        if shape is not None:
            b = shape.intersection(shapely.box(vx0, vy0, vx1, vy1))
        best = b if best is None else best.union(b)
    vis = shapely.box(vx0, vy0, vx1, vy1)
    if best is None or best.is_empty or best.area >= 0.97 * vis.area:
        return None
    return best


FOOTPRINT_STRIDE = 8          # the drawn picture's cells are read every this many pixels for its footprint


def drawn_footprint(im: dict):
    """The outline (map CRS) of the cells a raster picture draws (alpha above 0), read at 1/FOOTPRINT_STRIDE; None when the picture or its
    transform is not at hand."""
    try:
        import numpy as _np
        import shapely
        from rasterio import features
        from rasterio.transform import Affine
        rgba, tr = im.get("rgba"), im.get("transform")
        if rgba is None or tr is None:
            return None
        a = _np.asarray(rgba)
        mask = (a[3] > 0) if a.ndim == 3 and a.shape[0] == 4 else None
        if mask is None or not mask.any():
            return None
        k = FOOTPRINT_STRIDE
        small = mask[::k, ::k].astype("uint8")
        t2 = tr * Affine.scale(k, k)
        polys = [shapely.geometry.shape(g) for g, v in features.shapes(small, mask=small > 0, transform=t2) if v]
        if not polys:
            return None
        return shapely.union_all(polys).buffer(0)
    except Exception:  # noqa: BLE001 - the box of the bounds stays
        return None


CAP_STEPS = 24                # the strips a side that keep the names inside a round map


def polar_mat(plan, frame, t: dict) -> tuple[str, list]:
    """5.25.17 (run 24, item 71): the page colour over everything past a round map's parallel, the parallel as its edge, and the rectangles outside
    it that no name may use. -> (markup, obstacles)."""
    r, cap = frame.rect, plan.polar_cap
    cx, cy = (float(v) for v in frame.to_mm(*cap["centre"]))
    rad = float(cap["radius_m"]) * frame.scale
    n = sd.num
    ring = f"M{n(cx - rad)},{n(cy)}a{n(rad)},{n(rad)} 0 1,0 {n(2 * rad)},0a{n(rad)},{n(rad)} 0 1,0 {n(-2 * rad)},0Z"
    mat = (f'<g class="gm-polar-mat"><path d="M{n(r.x0)},{n(r.y0)}H{n(r.x1)}V{n(r.y1)}H{n(r.x0)}Z{ring}" fill="{t["background"]}" fill-rule="evenodd"/>'
           f'<path d="{ring}" fill="none" stroke="{t["frame"]}" stroke-width="0.25"/></g>')
    off = []
    ys = np.linspace(r.y0, r.y1, CAP_STEPS * 2 + 1)
    for a, b in zip(ys[:-1], ys[1:]):
        d = max(abs(a - cy), abs(b - cy))
        half = float(np.sqrt(max(rad * rad - d * d, 0.0)))
        if cx - half > r.x0:
            off.append(Rect(r.x0, a, cx - half, b))
        if cx + half < r.x1:
            off.append(Rect(cx + half, a, r.x1, b))
    return mat, off


def pole_view(plan) -> bool:
    """Whether the map's CRS is an azimuthal view on a pole (polar stereographic, or Lambert azimuthal with lat_0 at 90 N or S)."""
    try:
        from pyproj import CRS
        d = CRS.from_user_input(plan.crs).to_dict()
    except Exception:  # noqa: BLE001
        return False
    return d.get("proj") in ("stere", "laea", "aeqd", "ortho") and abs(abs(float(d.get("lat_0", 0) or 0)) - 90.0) < 1e-6


def country_label_candidates(plan, frame, window, cfg: dict, foot=None) -> list:
    """5.24.3 (i036.38): one name per country with at least COUNTRY_MIN_FRAME_SHARE of the frame, from the bundled 1:50m countries, at its
    Natural Earth label point when that point is on the map, else on the visible part; none when the map shows fewer than two countries."""
    import shapely
    try:
        g = mp.load_ref_layer(mp.BASEMAP_REFS["countries"])[0]
    except Exception:  # noqa: BLE001 - no bundled countries: no country names, as before
        return []
    g = mp.window_reproject(g, window, plan.crs)
    if g is not None and len(g):
        # 5.25.11 (run 17, item 50): Canada cut to a polar window crossed itself; clipped to the frame it covered the whole sheet and its name
        # went to the pole
        bad = ~g.geometry.is_valid
        if bad.any():
            g = g.copy()
            g.loc[bad, g.geometry.name] = shapely.make_valid(g.geometry[bad].values)
    if g is not None and foot is not None and len(g):
        g = g.assign(geometry=g.geometry.intersection(foot))
        g = g[~g.geometry.is_empty]
    if g is None or not len(g):
        return []
    geoms, keep = to_sheet(g, frame, True)
    fb = shapely.box(frame.rect.x0, frame.rect.y0, frame.rect.x1, frame.rect.y1)
    farea = frame.rect.w * frame.rect.h
    cols = {c.upper(): c for c in g.columns}
    out = []
    data_poly = data_polygons_on_sheet(plan, frame) if getattr(plan, "look", "") != "classic" else None
    own_ = [str(c).upper() for c in (getattr(getattr(plan, "region", None), "countries", None) or [])]
    own_one = set(own_) if len(own_) == 1 else set()

    def iso_of(k: int) -> str:
        return str(g[cols["ISO_A2_EH"]].iloc[k]).upper() if "ISO_A2_EH" in cols else ""
    for i in np.where(keep)[0]:
        gi = geoms[i]
        if gi is None or gi.is_empty:
            continue
        inside = _valid_op(lambda a, b: a.intersection(b), gi, fb)
        if inside is None or inside.is_empty:
            continue
        share = inside.area / farea if farea else 0.0
        if share < COUNTRY_MIN_FRAME_SHARE:
            continue
        if data_poly is not None:
            # 5.25.15 (run 22, item 66): UNITED STATES OF AMERICA ran across Arizona's shaded school districts; the name goes on the
            # country's land outside the data, when there is enough of it
            free = _valid_op(lambda a, b: a.difference(b), inside, data_poly)
            if free is not None and not free.is_empty and free.area / farea >= COUNTRY_MIN_FRAME_SHARE:
                inside = max(getattr(free, "geoms", [free]), key=lambda q: q.area)
            elif free is not None and iso_of(i) in own_one and free.area < inside.area * (1 - SUBJECT_FILLED_SHARE):
                continue                                           # a map of one country whose areas are the data: the region is the subject
        iso = str(g[cols["ISO_A2_EH"]].iloc[i]) if "ISO_A2_EH" in cols else ""
        name = mp.country_name(iso, cfg) if iso and iso != "-99" else ""
        name = name or str(g[cols.get("NAME", "name")].iloc[i])
        pt = shapely.point_on_surface(inside)
        if pole_view(plan):
            # 5.25.11 (run 17, item 50): on a polar map a country's crescent had its inside point on Ellesmere Island, and CANADA sat on the
            # pole; the name goes to the middle of its largest piece
            big = max(getattr(inside, "geoms", [inside]), key=lambda q: q.area)
            try:
                pt = shapely.polylabel(big, tolerance=max(big.bounds[2] - big.bounds[0], big.bounds[3] - big.bounds[1]) / 200.0)
            except Exception:  # noqa: BLE001 - the inside point stays
                pass
        b = inside.bounds
        out.append(le.Candidate(mp.upper_name(name), "area", float(pt.x), float(pt.y), 6e5 + share * 1e5, avail_w=b[2] - b[0],
                                weight=600, style={"tier": "country"}))
    return out if len(out) >= 2 else []


def map_raster_offline() -> bool:
    try:
        import map_raster
        return bool(map_raster.offline())
    except Exception:  # noqa: BLE001
        return False


# 5.25.16 (run 23, item 68): places Natural Earth puts in the wrong spot, as (name, country): (lon, lat). Bærum lies west of Oslo (its centre is
# Sandvika); the file has it 45 km east, past Lillestrøm
PLACE_MOVES = {("Bærum", "NO"): (10.5277, 59.8907)}


def moved_places(gdf):
    """The populated places (lon/lat) with those of PLACE_MOVES where they are."""
    if gdf is None or not {"name", "iso_a2"} <= set(gdf.columns):
        return gdf
    out = gdf
    for (name, iso), (lon, lat) in PLACE_MOVES.items():
        hit = (gdf["name"] == name) & (gdf["iso_a2"] == iso)
        if hit.any():
            from shapely.geometry import Point
            out = gdf.copy() if out is gdf else out
            out.loc[hit, out.geometry.name] = Point(lon, lat)
    return out


# 3.1.0: names the bundled Natural Earth layers carry wrong (a letter lost in the source), corrected where they are drawn; the files keep
# their published hash
NAME_FIXES = {"rivers": {"Sane": "Saône", "Pend Orielle": "Pend Oreille",    # 3.4.0: Natural Earth misspells it
                          # 5.22.0 (run day 8, item 24): Natural Earth's 10m line named "Rio Rapel" runs down the Aconcagua valley (Los Andes to
                          # Concón, 32.7-32.9 S); the Rapel meets the sea near 33.9 S. The line is the Aconcagua
                          "Rio Rapel": "Río Aconcagua",
                          # 5.25.11 (run 17, item 49 issue q): the bundled names lost their accented letters ("Zncara" on the Spanish page);
                          # each is put back as Natural Earth's own name_en spells it
                          "Mio": "Miño",
                          "Zncara": "Záncara",
                          "Skelleftelven": "Skellefteälven",
                          "Lule lv": "Lule älv",
                          "Purificacin": "Purificación"},
              "lakes": {
                         "Inarijrvi": "Inarijärvi",
                         "Siletitengiz Kli": "Siletitengiz Köli",
                         "Qyzylqaq Kli": "Qyzylqaq Köli",
                         "Shreksor Kli": "Shreksor Köli",
                         "Qarasor Kli": "Qarasor Köli",
                         "Qiyakty Kli": "Qiyakty Köli",
                         "Saryqopa Kli": "Saryqopa Köli",
                         "Shaghalalytengiz Kli": "Shaghalalytengiz Köli",
                         "Zharman Kli": "Zharman Köli",
                         "Qalybek Kli": "Qalybek Köli",
                         "Kishi Qaraoy Kli": "Kishi Qaraoy Köli",
                         "Presa Nezahualcyotl": "Presa Nezahualcóyotl",
                         "Presa Manuel vila Camacho": "Presa Manuel Ávila Camacho",
                         "Embalse de Entrepeas": "Embalse de Entrepeñas",
                         "Qypshaq Kli": "Qypshaq Köli"}}


def message_places(gdf, message) -> set:
    """The gazetteer's place names the message names: whole words, capitalised as written (Sandpoint, Moscow), three letters or more."""
    import re as _re
    msg = str(message or "")
    if not msg.strip() or "name" not in gdf.columns:
        return set()
    out = set()
    for n in set(gdf["name"].dropna().astype(str)):
        if len(n) >= 3 and n[:1].isupper() and _re.search(r"(?<!\w)" + _re.escape(n) + r"(?!\w)", msg):
            out.add(n)
    return out


WATER_WORDS = {"river", "lake", "creek", "reservoir", "bay", "sound", "sea", "gulf", "rio", "the", "of"}


def names_said_twice(cands: list, said: list, exclude) -> tuple[list, int, int]:
    """1.19.0: water and state names from the bundled gazetteer, less the ones `names.exclude` removes and the ones a data
    label on the map already says ("Colorado" beside a data label "Colorado River"). Returns (kept, excluded, same_as_label). The places
    had this since 1.14.0; water and state names could print a name a second time."""
    keys = [k for k, _x, _y in said]
    kept, n_ex, n_same = [], 0, 0
    for c in cands:
        raw = str(c.text)
        if exclude and mp.name_excluded(raw, exclude):
            n_ex += 1
            continue
        k = name_key(raw)
        if k and any(lk == k or (lk.startswith(k + " ") and all(w in WATER_WORDS for w in lk[len(k):].split()))
                     or (k.startswith(lk + " ") and all(w in WATER_WORDS for w in k[len(lk):].split())) for lk in keys if lk):
            n_same += 1
            continue
        kept.append(c)
    return kept, n_ex, n_same


def names_asked(spec: dict) -> bool:
    """True when the MapSpec says whether names are drawn (names.on or elements.names.on), not left to the default (5.20.0)."""
    return "on" in (spec.get("names") or {}) or "on" in ((spec.get("elements") or {}).get("names") or {})


def historical_map(plan) -> bool:
    """5.24.2: whether the map's subject is a past period: a data layer from a historical library entry (historical-basemaps, AWMC, OpenHistoricalMap)
    or read with hist_fetch."""
    for l in getattr(plan, "layers", None) or []:
        if l.role == "context":
            continue
        pv = getattr(l, "provenance", None) or {}
        src = (l.spec or {}).get("source") or {}
        ids = " ".join(str(x) for x in (pv.get("library_entry"), src.get("id"), pv.get("tool"), *(pv.get("derived_from") or [])) if x)
        if ".historical." in ids or "hist_fetch" in ids:
            return True
    return False


GIVEN_TOWNS = ("town", "city", "village")
GIVEN_NAME_PT = 9.0            # names.add: the size of a name the person gave (never under the sheet's own floor)


def given_kind(g: dict) -> str:
    """The kind of a name the person gave: as said, else water where the name itself says so (Cooper River), else a place (Markt)."""
    return str(g.get("kind") or ("water" if set(str(g.get("text")).lower().split()) & (WATER_WORDS - {"the", "of", "rio"}) else "area"))


def given_names(plan, frame, taken: list, tpl: dict) -> tuple[str, dict]:
    """5.25.17 (run 24, item 70): `names.add: [{text, at: [lon, lat], kind: water | area | place}]`, the names the bundled gazetteer lacks (the Cooper
    River beside a street plan of Charleston). A water name (kind water, or a River, Lake or Bay by its own words) leans in the water ink; any other stands upright in the label ink. They are the
    map's own, so they are drawn on a historical map and with names.on false; one outside the frame or with no room is said."""
    given = [g for g in (plan.spec.get("names") or {}).get("add") or [] if isinstance(g, dict) and str(g.get("text") or "").strip()]
    if not given:
        return "", {}
    from pyproj import Transformer
    tr = Transformer.from_crs("EPSG:4326", plan.crs, always_xy=True)
    t, r = plan.tokens, frame.rect
    size = max(body_label_floor(plan, tpl), GIVEN_NAME_PT)
    cands, out, outside = [], [], []
    for i, g in enumerate(given):
        x, y = frame.to_mm(*tr.transform(*(float(v) for v in g["at"])))
        if not (r.x0 <= float(x) <= r.x1 and r.y0 <= float(y) <= r.y1):
            outside.append(str(g["text"]))
            continue
        kind = given_kind(g)
        # 5.27.0 (first pass 38-19): a town was entered as an area: larger than the map's own towns, with no dot, over its own railway
        cands.append(le.Candidate(str(g["text"]).strip(), "point" if kind in GIVEN_TOWNS else "area", float(x), float(y), 1e6 - i,
                                  radius=CITY_DOT_MM / 2 if kind in GIVEN_TOWNS else 0.0, weight=600 if kind == "city" else None,
                                  style={"kind": kind, "cx": float(x), "cy": float(y)}))
    st = {"candidates": len(given), "outside": outside, "placed": 0, "not_placed": []}
    if cands:
        towns, t_done = [c for c in cands if (c.style or {}).get("kind") in GIVEN_TOWNS], set()
        res = le.place([c for c in cands if c not in towns], r, taken, size, 400, body_label_floor(plan, tpl))
        for tier in (k for k in GIVEN_TOWNS if any(c.style["kind"] == k for c in towns)):
            pt = max(float((tpl.get("fonts") or {}).get("label") or size) + TIER_SIZE[tier], body_label_floor(plan, tpl))
            t_res = le.place([c for c in towns if c.style["kind"] == tier], r, taken + [p.rect.grown(le.PAD_MM) for p in res.placed], pt, 400,
                             body_label_floor(plan, tpl), avoid=data_line_hit(plan, frame))
            t_done |= {p.text for p in t_res.placed}
            for p in t_res.placed:
                cx, cy = p.style["cx"], p.style["cy"]
                out.append(f'<circle cx="{sd.num(cx)}" cy="{sd.num(cy)}" r="{sd.num(CITY_DOT_MM / 2)}" fill="{t["label"]}"/>'
                           + sd.text(p.x, p.y, p.text, pt, t["label"], weight=p.weight or 400, anchor=p.anchor, halo=t["label_halo"],
                                     halo_w=0.3, extra=f' data-name="given" data-tier="{p.style["kind"]}"'))
                taken += [p.rect.grown(le.PAD_MM), Rect(cx - CITY_DOT_MM / 2, cy - CITY_DOT_MM / 2, cx + CITY_DOT_MM / 2, cy + CITY_DOT_MM / 2)]
        for p in res.placed:
            water = (p.style or {}).get("kind") == "water"
            out.append(sd.text(p.x, p.y, p.text, size, water_label_color(t) if water else t["label"], anchor=p.anchor,
                               halo=t["water"] if water else t["background"], halo_w=0.3, **({"slant": WATER_SLANT_DEG} if water else {}),
                               extra=' data-name="given" data-tier="water"' if water else ' data-name="given" data-tier="region"'))
            taken.append(p.rect.grown(le.PAD_MM))
        done = {p.text for p in res.placed} | t_done
        st["placed"] = len(done)
        st["not_placed"] = [c.text for c in cands if c.text not in done]
    if outside or st["not_placed"]:
        plan.notes.append("names.add: " + "; ".join(x for x in ("outside the frame: " + ", ".join(outside) if outside else "",
                                                                 "no room: " + ", ".join(st["not_placed"]) if st["not_placed"] else "") if x))
        # 5.27.0 (first pass 68-6): a note is read on one map's report and lost on a sheet, whose Oslo Airport stood on one panel of two
        plan.findings.append({"id": "MAP-CART-007", "severity": "WARN", "detail": {"outside": outside, "not_placed": st["not_placed"]},
                              "message": "names.add: " + "; ".join(x for x in (
                                  f"{', '.join(outside)} {'lies' if len(outside) == 1 else 'lie'} outside the map" if outside else "",
                                  f"{', '.join(st['not_placed'])} found no room and {'is' if len(st['not_placed']) == 1 else 'are'} not on the map" if st["not_placed"] else "") if x)
                                         + "; move its `at`, shorten its text or take a larger sheet"})
    return ('<g class="gm-names">' + "".join(out) + "</g>") if out else "", st


def draw_names(plan: mp.Plan, frame: lo.Frame, taken: list[Rect], point_obstacles: list[Rect], fonts: dict, tpl: dict, out_taken: list | None = None) -> tuple[str, dict]:
    """The map's names: those the person gave (names.add), then the gazetteer's (_gazetteer_names)."""
    given, st0 = given_names(plan, frame, taken, tpl)
    svg, st = _gazetteer_names(plan, frame, taken, point_obstacles, fonts, tpl, out_taken)
    return given + svg, ({**st, "given": st0} if st0 else st)


@_role("label")
def _gazetteer_names(plan: mp.Plan, frame: lo.Frame, taken: list[Rect], point_obstacles: list[Rect], fonts: dict, tpl: dict, out_taken: list | None = None) -> tuple[str, dict]:
    """Place, water and admin names from the bundled gazetteer, placed after the data labels (so they lose every collision with them).

    Capitals are bold small capitals with a ring, cities of a million or more are bold with a dot, towns regular, villages a size smaller; water
    names lean 12 degrees in the water label colour; state and province names are loose uppercase in a muted colour at the inside point of
    what the frame shows of them, only when that is at least 4 percent of the frame. A place that sits under a data point symbol is not named:
    the symbol is the point, and its own label (if the spec asks for one) already said what it is."""
    import shapely
    from shapely.geometry import box as sbox
    t = plan.tokens
    # 4.0.0 (GSC M-3): a place the subtitle or the region names is a place the map is about too (a Bellevue map that names Bellevue only
    # there still labels Bellevue, from GeoNames when Natural Earth leaves it out at that scale). Not the title: Title Case makes every word
    # look like a name
    el_t = (plan.spec.get("elements") or {}).get("title") or {}
    reg = plan.spec.get("region") or {}
    about = " ".join(str(x) for x in (plan.spec.get("message"), el_t.get("subtitle"),
                                      *((reg.get("name"), reg.get("place")) if isinstance(reg, dict) else ())) if x)
    # 5.25.11 (run 17, item 51 issue bq): a tour stop's captions (names.said, set by the tour on each stop's render) are what the reader is
    # told at that stop, so the places they name are named on its map as the message's are
    said_ = [str(x) for x in ((plan.spec.get("names") or {}).get("said") or []) if x]
    about = " ".join([about, *said_]).strip()
    cfg = {**mp.names_config(plan.spec), "_message": about or plan.spec.get("message")}
    placed_xy: dict = {}                                  # 5.22.0 (run day 3, item 9): where each place name went, for the admin names below
    import geo_locale as _gl
    cfg["_home"] = _gl.plan_country(plan)        # 5.22.0 (run day 4, item 12; run day 8): the map's own country, for names.language auto
    import interrupted as _cut
    if cfg["on"] and _cut.is_cut(plan.crs) and "names" not in plan.spec and "on" not in ((plan.spec.get("elements") or {}).get("names") or {}):
        # 3.7.0 (C5): in a projection with cuts the bundled names (water and admin areas above all) land on the wrong side of a cut; they are
        # off unless the MapSpec asks for them (names: {on: true})
        plan.notes.append("names: the place and water names are off in a projection with cuts (names: {on: true} turns them on)")
        return "", {"on": False, "why": "projection with cuts"}
    if cfg["on"] and not names_asked(plan.spec) and any(b.get("kind") == "tiles" and b.get("labelled") for b in plan.basemap):
        # 5.20.0 (run day 1, item 1): over a tile style that letters its own places (Esri streets, CARTO Voyager) the plugin's names said San
        # José and Costa Rica a second time; they are off there by default, as on the web page (names: {on: true} turns them on)
        plan.notes.append("names: off over a tile basemap that carries its own place names (names: {on: true} draws the plugin's names too)")
        return "", {"on": False, "why": "the tile basemap carries names"}
    past = cfg["on"] and historical_map(plan) and not ((plan.spec.get("names") or {}).get("modern") is True)
    if past and seas_asked(plan):
        # 5.27.0 (first pass 26-24): the seas asked for are drawn on a historical map too; every other modern name stays off
        cfg.update(places="none", admin=False, water=True, marine=True, _seas_only=True)
        plan.notes.append("names: a historical map names its places from its own data; of today's names only the seas asked for are drawn")
    elif past:
        # 5.24.2 (the owner's decision, 2026-12-12): a historical map names its places as they were then (its own layers' labels); today's
        # towns and countries are drawn only when asked for as a reference (names: {modern: true})
        plan.notes.append("names: a historical map names its places from its own data; today's place names are left off "
                          "(names: {modern: true} adds them for reference)")
        return "", {"on": False, "why": "a historical map: modern names only on request"}
    stats: dict = {"on": cfg["on"]}
    import treatments as trm
    glyphs = "place_glyphs" in (getattr(plan, "treatments", None) or {})     # 1.4.0 (R2-TREAT): town glyphs in place of the dots
    if not cfg["on"]:
        if out_taken is not None:
            out_taken.extend(taken)
        return "", stats
    den = plan_scale_denominator(frame, plan)
    tier = mp.scale_tier(den)
    stats.update({"tier": tier["tier"], "denominator": round(den)})
    pt = float(fonts["label"])
    floor = body_label_floor(plan, tpl)
    on_line = data_line_hit(plan, frame)                    # 1.0.0 (TODO M10): place and state names keep off the map's own lines
    map_rect = lo.rect_of(tpl["map"])
    ground = t["land"] if plan.basemap else t["background"]
    window = mp.context_window(plan)
    out: list[str] = []
    taken = list(taken)
    import map_focus
    in_focus = map_focus.inside(getattr(plan, "focus_sheet", None))

    out_col = map_focus.outside_color(t)
    fill_at = map_focus.fill_lookup(plan, frame, to_sheet) if getattr(plan, "look", "classic") != "classic" else (lambda x, y: None)

    _halo_k = [1.0]

    admin_ink = admin_label_color(t)[0]
    on_surface = getattr(plan, "look", "classic") != "classic" and any(
        getattr(l, "role", None) == "raster" and getattr(l, "emphasis", "primary") == "primary" for l in plan.layers)

    def paint(col: str, x: float, y: float, home: bool | None = None) -> tuple[str, str]:
        """(text colour, halo colour) for a name at (x, y). On a class fill (0.18.0): the brand's dark or light label colour, whichever reads
        better on that fill, with a halo in the fill's own colour, so the halo still breaks the boundaries under the letters but no white
        sticker sits on a dark class. Elsewhere: the colour asked for (or the outside-the-study-area neutral) on the usual ground halo."""
        f_ = fill_at(x, y)
        _halo_k[0] = 1.0
        if f_ is None:
            if col == admin_ink and on_surface:            # 5.25.15 (run 22, item 64): grey county names faded over an elevation surface
                col = t["label"]
            return fc(col, x, y, home), ground
        if cfg.get("ink", "uniform") == "uniform":
            # 2.6.0 (V-06): one ink over every class, dark on a page-colour halo; over a class the dark ink would not
            # read on, the halo widens instead of the ink switching to white
            if cf.cl.contrast(t["label"], f_) < 4.5:
                _halo_k[0] = UNIFORM_HALO_WIDEN
            if col == admin_ink and getattr(plan, "look", "classic") != "classic" and cf.cl.contrast(col, f_) < 3.0:
                # 5.25.15 (run 22, item 65): NEBRASKA in the muted grey of the state names could not be read on navy counties; over a class
                # that grey does not stand out from, the name takes the label ink of the towns
                col = t["label"]
            return fc(col, x, y, home), t["background"]
        return cf.text_on(f_, t["label"], t["background"]), f_

    def fc(col: str, x: float, y: float, home: bool | None = None) -> str:
        # 0.18.0: a name outside the study area steps back with the land it names: the brand's darkest neutral (still 3:1 on the land),
        # not a see-through group (WeasyPrint clips centred and end-anchored text inside a group with opacity)
        # 5.25.13 (item 55 rebuild, issue 55-45): on a map of its own country a place goes by its country, not by where its point falls:
        # Victoria and Halifax, just off the generalized coast, were grey beside black hamlets, and Detroit and Buffalo, inside the border
        # areas' outline, were black
        if home is not None:
            return col if home else out_col
        return col if in_focus(x, y) else out_col
    counts = {"places": 0, "water": 0, "admin": 0}

    foot = data_footprint(plan, frame) if cfg.get("within", "auto") == "auto" else None
    if foot is not None:
        stats["within"] = "the grid's data area"
        plan.notes.append("names: only places inside the grid's data area are named (names.within: frame names the whole frame)")

    def load(key):
        try:
            gdf, _e = mp.load_ref_layer(mp.NAMES_REFS[key])
        except mp.PlanError as ex:
            plan.notes.append(f"names: {key} not drawn ({ex})")
            return None
        g = mp.window_reproject(moved_places(gdf) if key == "places" else gdf, window, plan.crs)
        if g is not None and "name" in g.columns and NAME_FIXES.get(key):
            g = g.assign(name=g["name"].replace(NAME_FIXES[key]))
        if g is not None and foot is not None and len(g):
            g = g[g.geometry.intersects(foot)]          # 5.25.11 (run 17, item 49 issue z): a name is placed on the part inside the data
            if len(g):
                g = g.assign(geometry=g.geometry.intersection(foot))
                g = g[~g.geometry.is_empty]
        return g

    # ---- places
    msg_town_names, msg_town_entry = set(), None
    pstats = {"candidates": 0, "placed": 0, "dropped_collision": 0, "dropped_size": 0, "dropped_outside": 0, "under_symbol": 0, "tier1": 0, "tier1_dropped": 0}
    places = load("places") if cfg["places"] != "none" else None
    vgr = getattr(plan, "vector_ground", None) or {}
    if cfg["places"] != "none" and vgr.get("places") is not None and len(vgr["places"]):
        # 1.12.0: on a vector-tile ground the file's own places are named, at the detail the file was read at (the bundled gazetteer stops
        # at Natural Earth's towns); past a partial extract's edge the bundled places still name the rest
        fp = mp.window_reproject(vgr["places"], window, plan.crs)
        if vgr.get("partial") and places is not None and len(places):
            import geopandas as _gpd
            import pandas as _pd
            from shapely.geometry import box as _b
            hole = _gpd.GeoSeries([shapely.segmentize(_b(*vgr["partial"]["box"]), 0.05)], crs="EPSG:4326").to_crs(plan.crs).iloc[0]
            rest = places[~places.geometry.within(hole)]
            fp = _gpd.GeoDataFrame(_pd.concat([fp, rest], ignore_index=True), geometry="geometry", crs=plan.crs)
        places = fp
        stats["places_from"] = vgr.get("file")
    if cfg["places"] != "none" and cfg.get("message_places", True) and cfg.get("_message"):
        # 3.1.0 (G-08): a town the message names that Natural Earth lacks comes from GeoNames, so "Sandpoint" is labelled on a Panhandle map
        have = set(places["name"].astype(str)) if places is not None and len(places) else set()
        towns, src_eid = message_towns(cfg["_message"], have, window, plan.crs, skip=subject_words(getattr(plan, "spec", None), cfg["_message"]),
                                       exclude=cfg.get("exclude"))
        if towns is not None and len(towns):
            import pandas as _pd
            import geopandas as _gpd
            places = towns if places is None or not len(places) else _gpd.GeoDataFrame(_pd.concat([places, towns.to_crs(places.crs)], ignore_index=True),
                                                                                      geometry=places.geometry.name, crs=places.crs)
            stats["message_towns"] = {"entry": src_eid, "names": sorted(towns["name"].astype(str))}
            # 5.5.0: credited only when one of them is drawn (below); a town looked up and then dropped brought a two-line credit
            msg_town_names = {str(x) for x in towns["name"].astype(str)}
            msg_town_entry = src_eid
        ports = message_airports(cfg["_message"], window, plan.crs)
        if ports is not None and len(ports):
            import pandas as _pd
            import geopandas as _gpd
            ports = ports.to_crs(places.crs) if places is not None and len(places) and places.crs is not None else ports
            if places is not None and len(places) and ports.geometry.name != places.geometry.name:
                ports = ports.rename_geometry(places.geometry.name)
            places = ports if places is None or not len(places) else _gpd.GeoDataFrame(_pd.concat([places, ports], ignore_index=True),
                                                                                       geometry=places.geometry.name, crs=places.crs)
            cfg["_named_extra"] = sorted(set(cfg.get("_named_extra") or ()) | set(ports["name"].astype(str)))
            stats["message_airports"] = sorted(ports["name"].astype(str))
        if said_:
            have_ = set(places["name"].astype(str)) if places is not None and len(places) else set()
            spots = said_places(said_, have_, window, plan.crs)
            if spots is not None and len(spots):
                import pandas as _pd
                import geopandas as _gpd
                spots = spots.to_crs(places.crs) if places is not None and len(places) and places.crs is not None else spots
                if places is not None and len(places) and spots.geometry.name != places.geometry.name:
                    spots = spots.rename_geometry(places.geometry.name)
                places = spots if places is None or not len(places) else _gpd.GeoDataFrame(_pd.concat([places, spots], ignore_index=True),
                                                                                           geometry=places.geometry.name, crs=places.crs)
                cfg["_named_extra"] = sorted(set(cfg.get("_named_extra") or ()) | set(spots["name"].astype(str)))
                stats["said_places"] = sorted(spots["name"].astype(str))
    if places is not None and len(places):
        sel = select_places(places, cfg, tier, cap=False)
        sel_names, sel_alt, sel_left = mp.choose_place_names(sel, cfg) if len(sel) else ([], [], set())
        if sel_left:
            stats["script_fallback"] = sorted(sel_left)
        if cfg.get("script") != "latin":                    # 5.15.0 (R9): local names in another script beside Latin ones
            other_ = sorted({x for x in sel_names if not mp.is_latin(x)})
            if other_ and (any(mp.is_latin(x) for x in sel_names) or any(mp.is_latin(x) for x in (getattr(plan, "_data_label_texts", None) or []))):
                stats["mixed_scripts"] = other_[:6]
        mx, my, vis = sheet_points(sel, frame)
        groups: dict[str, list[le.Candidate]] = {k: [] for k in TIER_SIZE}
        symbols_index = le.RectIndex(point_obstacles)               # M16: each place is tested against the symbols near it, not all of them
        # 1.14.0: a city or capital is not left unnamed for sitting among a dense layer's symbols (hundreds of cell sites
        # around Seattle, Portland and Spokane hid all three); only a symbol of a sparse layer, which may be the place itself, still does
        sparse_index = le.RectIndex(getattr(plan, "_sparse_point_obstacles", point_obstacles))
        sparse_ids = {id(r) for r in getattr(plan, "_sparse_point_obstacles", point_obstacles)}
        dense_ids = {id(r) for r in point_obstacles if id(r) not in sparse_ids}
        said = getattr(plan, "_data_label_texts", None) or []
        corridor = subject_corridor(plan, frame, cfg)        # 5.5.0 (Q-02): names near the story first; far inland capitals left out
        import map_emphasis as _me
        quiet_ref = bool(getattr(plan, "_quiet_reference", False))
        ref_w = _me.REFERENCE_WEIGHT if quiet_ref else 700     # 5.5.0 (Q-07): reference names a tier below the story
        ref_ink = admin_label_color(t)[0]
        msg_l = str(cfg.get("_message") or "").lower()
        home_off = None
        if "_out" in sel.columns and bool(sel["_out"].any()):
            home_off = home_keep_off(OWN_COUNTRIES.get(), window, plan.crs, frame)
        for i in np.where(vis)[0]:
            x, y = float(mx[i]), float(my[i])
            if corridor is not None:
                d_ = corridor["geom"].distance(shapely.Point(x, y))
                if d_ > corridor["reach"] and str(sel_names[i]).lower() not in msg_l:
                    if d_ > 2 * corridor["reach"]:
                        pstats["far_from_subject"] = pstats.get("far_from_subject", 0) + 1
                        continue
            near = Rect(x - POINT_CLEARANCE_MM, y - POINT_CLEARANCE_MM, x + POINT_CLEARANCE_MM, y + POINT_CLEARANCE_MM)
            big = str(sel["_tier"].iloc[i]) in ("capital", "city")
            if (sparse_index if big else symbols_index).hits(near):
                pstats["under_symbol"] += 1
                continue
            tr = str(sel["_tier"].iloc[i])
            text = str(sel_names[i])
            if cfg["exclude"] and mp.name_excluded(text, cfg["exclude"]):
                # 2.1.0: `names.exclude` also matches the name as drawn. The gazetteer keys New York City as "New York", so
                # excluding the drawn "New York City" did nothing, and "new york" took the state's name too
                pstats["excluded"] = pstats.get("excluded", 0) + 1
                continue
            pk = name_key(text)
            if any(says_place(k, pk) and abs(lx - x) < SAME_NAME_MM and abs(ly - y) < SAME_NAME_MM for k, lx, ly in said):
                pstats["same_as_label"] = pstats.get("same_as_label", 0) + 1      # 1.14.0: Bremerton was named twice
                continue
            # 5.6.0 (Q-07): with a story subject (a line or point the map is about), a capital the words do not name is a reference name:
            # set in its own case, a weight lighter and in the muted reference ink, one tier below the story's labels; a capital the
            # message names keeps its small capitals
            # 5.25.11 (run 18, item 52 issue 25): on a map of one country, a neighbour's capital is a reference name too: BERN was set
            # bold in small capitals over the faded neighbours of a France tour
            foreign_ = bool(sel["_out"].iloc[i]) if "_out" in sel.columns else False
            quiet_ = (quiet_ref or foreign_) and text.lower() not in msg_l
            if tr == "capital" and not quiet_:
                text = caps(text)
            gk = tr
            if tier.get("tier") in ("world", "continental") and tr in ("capital", "city"):
                # 5.22.0 (run day 4, items 10, 12): placed in the pass of its rank (select_places): a capital under a million with the
                # cities, a city of five million or more with the capitals
                pop_ = float(pd_num(sel["pop_max"].iloc[i]) if "pop_max" in sel.columns else 0.0)
                gk = "city" if (tr == "capital" and pop_ < 1_000_000) else "capital" if (tr == "city" and pop_ >= 5_000_000) else tr
            groups[gk].append(le.Candidate(text, "point", x, y, float(sel["_prio"].iloc[i]), radius=(trm.GLYPH_MM.get(tr, 2.0) / 2 if glyphs else CITY_DOT_MM / 2 + (0.25 if tr == "capital" else 0.0)),
                                           weight=((_me.REFERENCE_WEIGHT if quiet_ else ref_w) if tr in ("capital", "city") else 400), tracking=(pt * PT * 0.06 if tr == "capital" and not quiet_ else 0.0),
                                           style={"tier": tr, "cx": x, "cy": y, "alt": sel_alt[i], "quiet": quiet_,
                                                  "pop": float(pd_num(sel["pop_max"].iloc[i]) if "pop_max" in sel.columns else 0.0),
                                                  "home": (None if "_home" not in sel.columns or sel["_home"].iloc[i] is None else bool(sel["_home"].iloc[i]))},
                                           keep_off=home_off if foreign_ else None))
        n_said = len({k for k, _x, _y in said})
        if cfg["places"] == "auto" and n_said >= 5 and tier.get("tier") in ("world", "continental"):
            # 5.24.2 (run 10, item 29.14): over a map of labelled data places (twenty cities), the reference names never outnumber them: at
            # most half as many, highest first; the capitals had out-numbered the data cities on a world map
            keep_n = max(3, n_said // 2)
            allc = sorted(((c, k) for k, cs in groups.items() for c in cs), key=lambda ck: -ck[0].priority)
            kept_ids = {id(c) for c, _k in allc[:keep_n]}
            dropped_ = sum(1 for c, _k in allc if id(c) not in kept_ids)
            if dropped_:
                groups = {k: [c for c in cs if id(c) in kept_ids] for k, cs in groups.items()}
                pstats["fewer_than_data"] = dropped_
        if cfg["max"] is not None:
            # 5.27.0 (first pass 15-18): names.max: 4 drew no town where the map without it drew six: the four were counted before the frame,
            # the symbols and the names already there had their say. The names drawn are counted now (below); these are their candidates
            top_ = {id(c) for c in sorted((c for cs in groups.values() for c in cs), key=lambda c: -c.priority)[:4 * int(cfg["max"]) + 12]}
            groups = {k: [c for c in cs if id(c) in top_] for k, cs in groups.items()}
        for cands in groups.values():                           # every place's dot is kept clear of other names, named or not
            for c in cands:
                taken.append(Rect(c.x - c.radius, c.y - c.radius, c.x + c.radius, c.y + c.radius))
        passes = []
        hoods_on = hoods_drawn(plan, den, cfg)
        for tr, cands in groups.items():
            if not cands:
                continue
            size = place_size_over_hoods(max(floor, pt + TIER_SIZE[tr]), hoods_on)
            if len(cands) > MAX_NAME_CANDIDATES:
                cands = sorted(cands, key=lambda c: -c.priority)[:MAX_NAME_CANDIDATES]
            if getattr(plan, "focus_sheet", None) is not None:
                # 0.22.0 (spec 4.2): names outside the study area one size smaller, placed after the ones inside it, which keep their room
                ins = [c for c in cands if in_focus((c.style or {}).get("cx", c.x), (c.style or {}).get("cy", c.y))]
                outs = [c for c in cands if c not in ins]
                passes += [(tr, ins, size), (tr, outs, max(floor, size - OUTSIDE_NAME_STEP_PT))]
            else:
                passes.append((tr, cands, size))
        passes.sort(key=lambda ps_: ps_[2] < place_size_over_hoods(max(floor, pt + TIER_SIZE[ps_[0]]), hoods_on))       # every inside pass first, in tier order
        # 5.25.12 (run 19, issues 56-22, 57-43): the places a tour stop's caption or the message names (Chandler and Gilbert) lost their room
        # to a larger tier's name (Mesa) and went unnamed at the very stop that spoke of them; they are placed first, each at its own size
        named_passes = []
        for i_, (tr_, cs_, size_) in enumerate(passes if getattr(plan, "look", "classic") != "classic" else []):
            nm_ = [c for c in cs_ if c.priority >= NAMED_PRIORITY]
            if nm_:
                named_passes.append((tr_, nm_, size_))
                passes[i_] = (tr_, [c for c in cs_ if c.priority < NAMED_PRIORITY], size_)
        passes = named_passes + passes
        placed_place_texts: set = set()
        prio_ = {str(c.text): c.priority for _t, cs_, _s in passes for c in cs_}
        for tr, cands, size in passes:
            if not cands:
                continue
            if tr in ("capital", "city") and dense_ids:
                # 1.14.0: a city's name may sit over a dense layer's symbols (with its halo); it still keeps off every other label and symbol
                room = [r for r in taken if id(r) not in dense_ids]
                res = le.place(cands, map_rect, room, size, 400, floor, avoid=on_line)
            else:
                res = le.place(cands, map_rect, taken, size, 400, floor, avoid=on_line)
            if res.dropped_lines and cfg.get("_message"):
                # 5.25.6 (run 14 item 38): a place the message names ("most of Paris") is named over the lines, on its halo
                said = [c for c in cands if str(c.text) in set(res.dropped_lines) and _said_in(str(c.text), cfg["_message"])]
                if said:
                    res2 = le.place(said, map_rect, taken + [p_.rect for p_ in res.placed if getattr(p_, "rect", None) is not None], size, 400, floor)
                    res.placed = list(res.placed) + list(res2.placed)
                    got_ = {str(p_.text) for p_ in res2.placed}
                    res.dropped_lines = [x for x in res.dropped_lines if x not in got_]
            if res.dropped_lines and tr in ("capital", "city") and getattr(plan, "look", "classic") != "classic":
                # 5.25.15 (run 22, item 66): Phoenix had no room clear of the high school districts' lines, so the map named Scottsdale and
                # not the city the state is built round; a big city's name stands over a line, on its halo, before it is left out
                big = [c for c in cands if str(c.text) in set(res.dropped_lines) and float((c.style or {}).get("pop") or 0) >= BIG_CITY_POP]
                if big:
                    res3 = le.place(big, map_rect, taken + [p_.rect for p_ in res.placed if getattr(p_, "rect", None) is not None], size, 400, floor)
                    res.placed = list(res.placed) + list(res3.placed)
                    got_ = {str(p_.text) for p_ in res3.placed}
                    res.dropped_lines = [x for x in res.dropped_lines if x not in got_]
            if cfg["max"] is not None:
                over_ = sorted(res.placed, key=lambda p: -prio_.get(str(p.text), 0.0))[max(0, int(cfg["max"]) - counts["places"]):]
                if over_:
                    pstats["over_names_max"] = pstats.get("over_names_max", 0) + len(over_)
                    res.placed = [p for p in res.placed if not any(p is q for q in over_)]
            if res.dropped_lines:
                pstats.setdefault("dropped_for_lines", []).extend(res.dropped_lines)
            pstats["candidates"] += len(cands)
            for k in ("dropped_collision", "dropped_size", "dropped_outside"):
                pstats[k] += getattr(res, k)
            if tr in ("capital", "city"):
                pstats["tier1"] += len(cands)
                pstats["tier1_dropped"] += res.dropped_collision
            for p in res.placed:
                cx, cy = (p.style or {}).get("cx", p.x), (p.style or {}).get("cy", p.y)
                if glyphs:                                     # 1.4.0 (R2-TREAT): a town glyph in place of the dot
                    out.append(trm.place_glyph(tr, cx, cy, t.get("place_ink") or t["label"], t["background"]))
                elif tr == "capital":
                    out.append(f'<circle cx="{sd.num(cx)}" cy="{sd.num(cy)}" r="{sd.num(CITY_DOT_MM / 2 + 0.25)}" fill="{t["background"]}" stroke="{t["label"]}" stroke-width="0.18"/>')
                    out.append(f'<circle cx="{sd.num(cx)}" cy="{sd.num(cy)}" r="{sd.num(CITY_DOT_MM / 2 - 0.1)}" fill="{t["label"]}"/>')
                else:
                    out.append(f'<circle cx="{sd.num(cx)}" cy="{sd.num(cy)}" r="{sd.num(CITY_DOT_MM / 2)}" fill="{paint(t["label"], cx, cy, (p.style or {}).get("home"))[0]}"/>')
                quiet_p = bool((p.style or {}).get("quiet"))
                home_ = (p.style or {}).get("home")
                if home_ is None and getattr(plan, "look", "classic") != "classic":
                    # 5.25.16 (run 23, item 67): a place belongs where its point lies, not where its name fell: Los Angeles, New York City and
                    # Houston, named over the sea beside their own shaded metros, were as grey as Toronto
                    home_ = place_in_focus(in_focus, cx, cy, tr)
                tc_, hc_ = paint(ref_ink if (quiet_p and ref_ink) else t["label"], p.x, p.y, home_)
                out.append(sd.text(p.x, p.y, p.text, size, tc_, weight=p.weight or 400, anchor=p.anchor, halo=hc_, halo_w=max(0.3, size * PT * 0.2) * _halo_k[0],
                                   tracking=(pt * PT * 0.06 if tr == "capital" and not quiet_p else 0.0),
                                   extra=f' data-name="place" data-tier="{tr}"' + (' data-quiet="1"' if quiet_p else "")))
                taken.append(p.rect.grown(le.PAD_MM))
                alt_ = (p.style or {}).get("alt")
                if alt_:                                       # 1.5.0: names.second_line, a smaller line under the name
                    s2 = max(floor, size - 1.5)
                    y2 = p.y + s2 * PT * 1.15
                    w2 = tm.width_mm(alt_, s2)
                    x2a = p.x - (w2 / 2 if p.anchor == "middle" else w2 if p.anchor == "end" else 0.0)
                    r2 = Rect(x2a, y2 - s2 * PT * 0.8, x2a + w2, y2 + s2 * PT * 0.2)
                    if not any(r2.hits(q) for q in taken):
                        out.append(sd.text(p.x, y2, alt_, s2, tc_, anchor=p.anchor, halo=hc_, halo_w=max(0.3, s2 * PT * 0.2),
                                           extra=' data-name="place-second" data-tier="second"'))
                        taken.append(r2.grown(le.PAD_MM))
                counts["places"] += 1
                placed_place_texts.add(str(p.text).lower())
                placed_xy.setdefault(name_key(p.text), []).append((cx, cy))
        pstats["placed"] = counts["places"]
        drawn_towns = sorted(n for n in msg_town_names if n.lower() in placed_place_texts)
        if drawn_towns and msg_town_entry:
            plan.notes.append(f"names: {', '.join(drawn_towns)} from GeoNames ({msg_town_entry}), named by the message")
            try:
                ent = mp.library_entry(msg_town_entry)
                plan._name_entries = list(getattr(plan, "_name_entries", None) or []) + [ent]      # credited on the source line (CC BY 4.0)
            except Exception:  # noqa: BLE001
                pass
        elif msg_town_names:
            plan.notes.append(f"names: {', '.join(sorted(msg_town_names))} looked up for the message but not drawn; GeoNames is not credited")
        dl_ = pstats.get("dropped_for_lines") or []
        if dl_:                                           # 1.2.0: say which names the map's own lines kept out, never silently
            shown = ", ".join(dl_[:6]) + (f" and {len(dl_) - 6} more" if len(dl_) > 6 else "")
            plan.notes.append(f"names: {len(dl_)} place name(s) left out because every free position crossed one of the map's own lines ({shown}); "
                              "draw that layer as outline polygons, or label the places with a labels: entry")
    stats["places"] = pstats

    # ---- neighbourhoods (5.12.0, B5, DEC-5): Overture's division points at city and local scale, macrohoods first and neighbourhoods from
    #      1:60,000, in loose capitals in the admin colour, after the places; they keep off the class the message names
    stats["neighbourhoods"] = neighbourhood_names(plan, frame, den, cfg, taken, out, map_rect, floor, pt)
    if cfg.get("places") != "none":
        stats["features"] = feature_names(plan, frame, den, taken, out, map_rect, floor, pt)

    # ---- road names (1.12.0): on a vector-tile ground at 1:150,000 and larger, the names of its larger roads, set along them in a muted
    #      colour after the places (so a road name gives way to a place name), at most 40 of them, the longest roads first
    rn = vgr.get("road_names")
    if cfg["places"] != "none":                           # 5.23.0 (cold reads, 2026-12-08: "faint grey lines I could not identify"): the
        import context_names                              # context pack's own roads named on a Natural Earth or TIGER ground too
        rn = context_names.road_names(plan, den, rn)
    if rn is not None and len(rn) and cfg["places"] != "none":
        import types
        rn = rn.head(40)
        rgeoms, _rk = to_sheet(rn, frame, False)
        shim = types.SimpleNamespace(tokens={**t, "label": admin_label_color(t)[0]})
        lyr = types.SimpleNamespace(gdf=rn, id="context-road-names")
        rsize = max(floor, pt - 1.0)
        r_svg, r_rects, r_st = mex.line_label_markup(shim, lyr, {"field": "name", "once_per_name": True}, frame, taken, rsize, rgeoms,
                                                     avoid=data_line_hit(plan, frame))
        out.append(r_svg)
        taken += r_rects
        stats["roads"] = {"candidates": int(len(rn)), "placed": r_st["placed"], "dropped_collision": r_st["collision"],
                          "dropped_size": r_st["too_short"] + r_st["too_bent"]}

    # ---- water
    wstats = {"candidates": 0, "placed": 0, "dropped_collision": 0, "dropped_size": 0, "dropped_outside": 0}
    if cfg["water"]:
        wcol = water_label_color(t)
        on_picture = picture_at(plan, frame) if getattr(plan, "look", "classic") != "classic" else None
        wsize = max(floor, pt - 0.5)
        cands: list[le.Candidate] = []
        lakes = None if cfg.get("_seas_only") else load("lakes")
        if lakes is not None and len(lakes):
            if tier["water"] is not None:
                lakes = lakes[lakes["scalerank"].astype(float) <= tier["water"]]
            lakes = lakes[lakes["name"].notna()]
            if len(lakes):
                geoms, keep = to_sheet(lakes, frame, True)
                for i in np.where(keep)[0]:
                    g = geoms[i]
                    if g is None or g.is_empty or g.area < 4.0:            # a lake smaller than 2 x 2 mm is a speck; its name would hide it
                        continue
                    p = shapely.point_on_surface(g)
                    minx, _, maxx, _ = g.bounds
                    cands.append(le.Candidate(str(lakes["name"].iloc[i]), "area", float(p.x), float(p.y), 1e6 - float(lakes["scalerank"].iloc[i]) * 1e4 + g.area,
                                              avail_w=maxx - minx, style={"tier": "water", "kind": "lake", "shape": g}))
        rivers = None if cfg.get("_seas_only") else load("rivers")
        # 5.25.13 (item 55 rebuild, issue 55-46): the Peace, the North Saskatchewan and the Mackenzie were named on a map that draws no
        # rivers (READ-3); a river is named only where the map draws rivers (the context pack's, the vector ground's or a tile basemap's)
        # rivers (the context pack's, the vector ground's or a tile basemap's) and they are not under the data's own solid areas: the context
        # pack's rivers there ran under a choropleth that covered them
        rivers_drawn = (any(str(getattr(x, "id", "")).startswith("context-rivers") for x in plan.layers)
                        or bool(vgr and vgr.get("rivers") is not None) or any(b.get("kind") == "tiles" for b in plan.basemap))
        covered = _solid_data_tree(plan, frame) if rivers_drawn else None
        if rivers is not None and len(rivers) and not rivers_drawn:
            wstats["rivers_not_drawn"] = int(len(rivers))
            rivers = None
        if rivers is not None and len(rivers):
            if tier["water"] is not None:
                rivers = rivers[rivers["scalerank"].astype(float) <= tier["water"]]
            rivers = rivers[rivers["name"].notna() & (rivers["featurecla"].astype(str) != "Lake Centerline")]
            if len(rivers):
                geoms, keep = to_sheet(rivers, frame, False)
                own_ = OWN_COUNTRIES.get()
                home_mm = (home_shape_mm(own_, window, plan.crs, frame) if own_ and own_[1] and len(own_[0]) <= FOREIGN_FEW_COUNTRIES
                           and tier["tier"] in ("world", "continental") else None)
                for i in np.where(keep)[0]:
                    g = geoms[i]
                    if g is None or g.is_empty:
                        continue
                    if home_mm is not None:
                        # 5.25.12 (run 19, issue 55-18): a national map of Canada named the Yukon in Alaska; a river is named on its
                        # stretch inside the map's own countries, or not at all
                        g = _valid_op(lambda a, b: a.intersection(b), g, home_mm)
                        if g is None or g.is_empty or g.geom_type not in ("LineString", "MultiLineString"):
                            if g is not None and not g.is_empty and hasattr(g, "geoms"):
                                lines_ = [q for q in g.geoms if q.geom_type == "LineString"]
                                g = max(lines_, key=lambda q: q.length) if lines_ else None
                            if g is None or g.is_empty:
                                wstats["foreign"] = wstats.get("foreign", 0) + 1
                                continue
                    ln = max(g.geoms, key=lambda q: q.length) if g.geom_type == "MultiLineString" else g
                    if ln.length < 18.0:                                   # a river shorter than its likely name on the sheet is left unnamed
                        continue
                    p = ln.interpolate(0.5, normalized=True)
                    if covered is not None and len(covered.query(p, predicate="intersects")):
                        wstats["river_under_data"] = wstats.get("river_under_data", 0) + 1
                        continue
                    cands.append(le.Candidate(str(rivers["name"].iloc[i]), "area", float(p.x), float(p.y), 5e5 - float(rivers["scalerank"].iloc[i]) * 1e4 + ln.length,
                                              avail_w=ln.length * 0.9, style={"tier": "water", "kind": "river"}))
        mar = cfg.get("marine", "auto")
        if mar is True or (mar == "auto" and (seas_asked(plan) or subject_at_sea(plan))):
            # 5.5.0 (Q-02): seas, gulfs, bays and straits, and the islands, peninsulas and coasts beside them (Natural Earth's geography
            # labels, bundled): a map of a crossing names the Gulf of Maine and Nova Scotia, not only the inland towns
            cands += geography_label_candidates(plan, frame, window, tier)
            cands += open_sea_candidates(plan, frame, window, {c.text for c in cands})
        elif mar is not False:                           # the sea a legend or the message names is named on the map at any scale
            cands += geography_label_candidates(plan, frame, window, {"water": None}, only_named=mp.spec_texts(plan.spec))
            cands += geography_label_candidates(plan, frame, window, {"water": None}, said_only=True)     # 5.25.11 (bd): an island the message names
        if cands and vgr and not vgr.get("partial"):
            # 1.12.0: on a vector-tile ground a bundled water name is kept only where the file itself draws that water (the bundled lake or
            # river may be generalised away from it at this scale, and its name would sit on land)
            wparts = [g_ for b_ in plan.basemap if b_.get("kind") == "lake" and b_.get("gdf") is not None and len(b_["gdf"]) for g_ in to_sheet(b_["gdf"], frame, True)[0] if g_ is not None]
            if vgr.get("rivers") is not None:
                wparts += [g_.buffer(3.0) for g_ in to_sheet(vgr["rivers"], frame, False)[0] if g_ is not None]
            # 5.20.0 (run day 1, item 3): no union of the water parts (a reprojected world lake or river that GEOS finds invalid threw an
            # uncaught TopologyException here with region: {bbox: [-20, 30, 40, 60]}); each name asks a tree of the parts, made valid
            wtree = shapely.STRtree(shapely.make_valid(np.asarray(wparts, dtype=object))) if wparts else None
            n0 = len(cands)
            cands = [c for c in cands if wtree is not None and len(wtree.query(shapely.Point(c.x, c.y).buffer(1.5), predicate="intersects"))]
            if n0 - len(cands):
                wstats["not_on_the_files_water"] = n0 - len(cands)
        cands, n_subj = subject_region_said(cands, str((((plan.spec.get("elements") or {}).get("title") or {}).get("text")) or ""),
                                            str(getattr(getattr(plan, "region", None), "name", "") or ""))
        if n_subj:
            wstats["region_in_title"] = n_subj
        cands, n_ex, n_same = names_said_twice(cands, getattr(plan, "_data_label_texts", None) or [], cfg["exclude"])
        if n_ex or n_same:
            wstats.update({"excluded": n_ex, "same_as_label": n_same})
        nmax = (plan.spec.get("names") or {}).get("max") if isinstance(plan.spec.get("names"), dict) else None
        wcap = water_cap(nmax)
        if cands and wcap is not None and len(cands) > wcap:
            # 5.25.7 (run 16, 46-14): names.max: 6 kept six place names and every river besides (Ob, Irtysh, Ertis, Nile, Congo on a city
            # map, more in each zoomed stop of the tour); a map that asks for few names gets few water names too, the largest first
            cands = sorted(cands, key=lambda c: -c.priority)[:wcap]
            wstats["cut_by_names_max"] = wcap
        if cands:
            res = le.place(cands, map_rect, taken, wsize, 400, floor)
            wstats.update(res.as_dict() | {"candidates": len(cands)})
            for p in res.placed:
                if (p.style or {}).get("kind") == "region":   # 5.5.0: an island or a peninsula: upright, in the reference ink
                    tc_, hc_ = paint(t["label"], p.x, p.y)
                    out.append(sd.text(p.x, p.y, p.text, wsize, tc_, anchor=p.anchor, halo=hc_, halo_w=0.3 * _halo_k[0],
                                       extra=' data-name="region" data-tier="region"'))
                    taken.append(p.rect.grown(le.PAD_MM))
                    continue
                # 5.25.12 (run 19, issue 57-21): a water name over a raster picture (a temperature field drawn over the sea) was set in the
                # water ink, chosen to read on the water token (2.3:1 on the picture); there it takes the reference ink on the page halo
                shape_ = (p.style or {}).get("shape")
                if shape_ is not None and getattr(p, "rect", None) is not None and not _on_water(shape_, p.rect):
                    # 5.25.13 (item 55 rebuild, issue 55-46): "Lake Ontario" was set on the land north of the lake when no place on the lake
                    # held it; a lake's name sits on its lake or is left off
                    wstats["off_its_water"] = wstats.get("off_its_water", 0) + 1
                    wstats["placed"] = max(0, int(wstats.get("placed", 0)) - 1)
                    continue
                over_pic = on_picture is not None and on_picture(p.x, p.y)
                tc_, hc_ = paint(t["label"] if over_pic else wcol, p.x, p.y)
                if over_pic:
                    hc_ = t["background"]
                    wstats["over_picture"] = wstats.get("over_picture", 0) + 1
                out.append(sd.text(p.x, p.y, p.text, wsize, tc_, anchor=p.anchor, halo=hc_, halo_w=0.3 * _halo_k[0], slant=WATER_SLANT_DEG,
                                   extra=' data-name="water" data-tier="water"'))
                taken.append(p.rect.grown(le.PAD_MM))
            counts["water"] = int(wstats.get("placed", len(res.placed)))
    stats["water"] = wstats

    # ---- countries (5.24.3, i036.38): a map of several countries names them, above the state names
    cstats: dict = {"candidates": 0, "placed": 0}
    # the classic look keeps the 0.16 picture: country names there only when the MapSpec asks (names.countries: true)
    asked_c = ((getattr(plan, "spec", None) or {}).get("names") or {}).get("countries") is True
    if cfg.get("countries", True) and tier["tier"] in COUNTRY_NAME_TIERS and (getattr(plan, "look", "") != "classic" or asked_c):
        ccands = country_label_candidates(plan, frame, window, cfg, foot)
        ccands, n_ex, n_same = names_said_twice(ccands, getattr(plan, "_data_label_texts", None) or [], cfg["exclude"])
        if n_ex or n_same:
            cstats.update({"excluded": n_ex, "same_as_label": n_same})
        if ccands:
            csize = max(floor, pt * 1.15)
            ctrack = csize * PT * 0.2
            for c in ccands:
                c.tracking = ctrack
            res = le.place(ccands, map_rect, taken, csize, 600, floor, avoid=on_line)
            cstats.update(res.as_dict() | {"candidates": len(ccands)})
            ccol, cop = admin_label_color(t)
            for p in res.placed:
                tc_, hc_ = paint(ccol, p.x, p.y)
                out.append(sd.text(p.x, p.y, p.text, csize, tc_, weight=600, anchor=p.anchor, halo=hc_, halo_w=0.35 * _halo_k[0], tracking=ctrack,
                                   extra=' data-name="country" data-tier="country"' + (f' fill-opacity="{sd.num(cop)}"' if cop < 1 else "")))
                taken.append(p.rect.grown(le.PAD_MM))
            counts["countries"] = len(res.placed)
    stats["countries"] = cstats

    # ---- admin (state and province names)
    astats = {"candidates": 0, "placed": 0, "dropped_collision": 0, "dropped_size": 0, "dropped_outside": 0}
    if cfg["admin"] and tier["tier"] != "world":
        if getattr(plan, "look", "classic") == "classic":   # the 0.16 look keeps its North America box: US states inside it, admin-1 outside
            wgs = mp._wgs84_extent(plan)
            in_us = -180 <= wgs[0] and wgs[2] <= -60 and 15 <= wgs[1] and wgs[3] <= 72
            adm = load("states" if in_us else "admin1")
            if adm is not None and in_us and "NAME" in adm.columns:
                adm = adm.rename(columns={"NAME": "name"}).assign(iso_a2="US")
        else:
            adm = admin_names_layer(load)               # 3.0.0 (G-07): one global admin-1 table, the US states as its US rows; no North America box
        name_col = "name"
        if adm is not None and len(adm) and name_col in adm.columns:
            acol, aop = admin_label_color(t)
            asize = max(floor, pt)
            track = asize * PT * 0.16
            frame_box = sbox(frame.rect.x0, frame.rect.y0, frame.rect.x1, frame.rect.y1)
            farea = frame.rect.w * frame.rect.h
            geoms, keep = to_sheet(adm, frame, True)
            data_poly = data_polygons_on_sheet(plan, frame)
            cands = []
            for i in np.where(keep)[0]:
                g = geoms[i]
                if g is None or g.is_empty:
                    continue
                inside = _valid_op(lambda a, b: a.intersection(b), g, frame_box)
                if inside is None:                             # 5.20.0 (run day 1, item 3): GEOS refused even the repaired shape; that name is left off
                    astats["dropped_invalid"] = astats.get("dropped_invalid", 0) + 1
                    continue
                share = inside.area / farea if farea else 0.0
                iso_ = str(adm["iso_a2"].iloc[i]).upper() if "iso_a2" in adm.columns else ""
                own_c = OWN_COUNTRIES.get()
                own_unit = bool(own_c and own_c[1] and len(own_c[0]) <= FOREIGN_FEW_COUNTRIES and iso_ in own_c[0])
                if own_c and own_c[1] and len(own_c[0]) <= FOREIGN_FEW_COUNTRIES and iso_ and not own_unit and tier["tier"] == "continental":
                    # 5.25.12 (run 19, issues 55-17, 55-32): a national map of Canada named US states and left most provinces unnamed; on a
                    # continental map of one or two countries the neighbours' states are not named
                    astats["foreign"] = astats.get("foreign", 0) + 1
                    continue
                min_share = ADMIN_MIN_FRAME_SHARE * (OWN_ADMIN_SHARE_K if own_unit else 1.0)
                if share < min_share or share > ADMIN_WHOLE_FRAME_SHARE:
                    continue
                if getattr(plan, "look", "classic") != "classic":
                    inside = main_part(inside)                 # 5.25.12 (57-29): NUNAVUT was set on its islands off Quebec
                if data_poly is not None:                      # the name goes on the state's land that the data does not fill, when there is enough of it
                    free = _valid_op(lambda a, b: a.difference(b), inside, data_poly)
                    if free is not None and named_by_title(plan, str(adm[name_col].iloc[i])) and free.area < inside.area * (1 - SUBJECT_FILLED_SHARE):
                        # 5.25.15 (run 22, item 66): ARIZONA stood on the shaded districts of the state the title names
                        astats["region_in_title"] = astats.get("region_in_title", 0) + 1
                        continue
                    if free is not None and not free.is_empty and free.area / farea >= ADMIN_MIN_FRAME_SHARE / 2:
                        inside = free
                a_key = name_key(adm[name_col].iloc[i])
                if share < ADMIN_SAME_AS_PLACE_SHARE and a_key in placed_xy and any(inside.contains(shapely.Point(x_, y_)) for x_, y_ in placed_xy[a_key]):
                    # 5.22.0 (run day 3, item 9): Port Said the city and PORT SAID the small governorate round it: one name, the town's (a
                    # large state keeps its name beside its namesake city)
                    astats["same_as_place"] = astats.get("same_as_place", 0) + 1
                    continue
                p = shapely.point_on_surface(inside)
                minx, _, maxx, _ = inside.bounds
                cands.append(le.Candidate(mp.upper_name(str(adm[name_col].iloc[i]) if str(adm["iso_a2"].iloc[i] if "iso_a2" in adm.columns else "") == "US" else mp.admin_unit_name(adm.iloc[i], cfg, name_col)), "area", float(p.x), float(p.y), share, avail_w=maxx - minx,
                                          weight=500, tracking=track, style={"tier": "admin"}))
            if len(cands) < 2 and tier["tier"] in ("local", "metro"):
                cands = []                                    # a city map inside one state does not say which state it is in; the title and the locator do
            cands, n_ex, n_same = names_said_twice(cands, getattr(plan, "_data_label_texts", None) or [], cfg["exclude"])
            if n_ex or n_same:
                astats.update({"excluded": n_ex, "same_as_label": n_same})
            if cands:
                res = le.place(cands, map_rect, taken, asize, 500, floor, avoid=on_line)
                astats.update(res.as_dict() | {"candidates": len(cands)})
                for p in res.placed:
                    tc_, hc_ = paint(acol, p.x, p.y)
                    out.append(sd.text(p.x, p.y, p.text, asize, tc_, weight=500, anchor=p.anchor, halo=hc_, halo_w=0.35 * _halo_k[0], tracking=track,
                                       extra=' data-name="admin" data-tier="admin"' + (f' fill-opacity="{sd.num(aop)}"' if aop < 1 else "")))
                    taken.append(p.rect.grown(le.PAD_MM))
                counts["admin"] = len(res.placed)
    stats["admin"] = astats
    if astats.get("dropped_invalid"):
        plan.notes.append(f"names: {astats['dropped_invalid']} admin name(s) left off: the outline is not a valid shape after reprojection, even repaired")
    stats["counts"] = counts
    if counts.get("countries"):
        plan.notes.append(f"names: {counts['countries']} country names (a map of several countries; names: {{countries: false}} leaves them off)")
    if cfg.get("language") == "local" and counts.get("water"):
        plan.notes.append("names: towns, regions and countries are in their own language; water names are kept in one form each, as Natural Earth writes "
                          "them (names.exclude and names.add change one)")      # 5.27.0 (first pass 36-28): the Danube beside Donau, said
    plan.notes.append(f"{counts['places']} place names, {counts['water']} water names, {counts['admin']} admin names "
                      f"({tier['tier']} tier at 1:{den:,.0f})")
    if out_taken is not None:                     # what the names took, for the labels placed after them (contour elevations, M12)
        out_taken.extend(taken)
    return '<g class="gm-names">' + "".join(out) + "</g>", stats


def _valid_op(fn, a, b):
    """fn(a, b) for two shapely shapes; on a GEOS error (a TopologyException from a shape that reprojection made invalid) the same with both
    made valid; None when GEOS refuses that too (5.20.0, run day 1, item 3)."""
    import shapely
    try:
        return fn(a, b)
    except shapely.errors.GEOSException:
        try:
            return fn(shapely.make_valid(a), shapely.make_valid(b))
        except shapely.errors.GEOSException:
            return None


def data_polygons_on_sheet(plan: mp.Plan, frame: lo.Frame):
    """The union of the data's filled polygons (choropleth, hexbin, grid and polygon layers) in sheet millimetres, or None; admin names stay off it."""
    import shapely
    parts = []
    for l in plan.layers:
        if l.kind != "polygon" or l.role not in (*mp.AREA_ROLES, "polygons") or not len(l.gdf):
            continue
        geoms, keep = to_sheet(l.gdf, frame, True)
        parts += [geoms[i] for i in np.where(keep)[0] if geoms[i] is not None]
    if not parts:
        return None
    if len(parts) > LARGE_LAYER:
        return footprint_grid(np.asarray(parts, dtype=object), frame)
    try:
        u = shapely.unary_union(parts)
        return u if not u.is_empty else None
    except Exception:  # noqa: BLE001 - an invalid union only costs the avoidance
        return None


FOOTPRINT_CELL_MM = 2.0


def footprint_grid(geoms, frame: lo.Frame):
    """Where many polygons lie on the sheet, as the union of the FOOTPRINT_CELL_MM cells any of them touches (M16). The exact union of
    100,000 cells takes longer than the rest of the map; the names that avoid the data need only to know where it is, to a couple of mm."""
    import shapely
    c = FOOTPRINT_CELL_MM
    r = frame.rect
    nx, ny = max(1, int(np.ceil(r.w / c))), max(1, int(np.ceil(r.h / c)))
    xs = r.x0 + np.arange(nx + 1) * c                  # one array of edges, so neighbouring cells share theirs exactly (a clean coverage)
    ys = r.y0 + np.arange(ny + 1) * c
    gx, gy = np.meshgrid(np.arange(nx), np.arange(ny))
    gx, gy = gx.ravel(), gy.ravel()
    cells = shapely.box(xs[gx], ys[gy], xs[gx + 1], ys[gy + 1])
    hit = np.unique(shapely.STRtree(cells).query(geoms, predicate="intersects")[1])
    if not len(hit):
        return None
    try:
        u = shapely.coverage_union_all(cells[hit]) if hasattr(shapely, "coverage_union_all") else shapely.union_all(cells[hit])
    except Exception:  # noqa: BLE001
        u = shapely.union_all(cells[hit])
    return u if not u.is_empty else None


def plan_scale_denominator(frame: lo.Frame, plan: mp.Plan) -> float:
    """The scale denominator of the frame as it will be drawn (the one the scale bar states)."""
    try:
        den = sb.scale_info(plan.crs, frame.visible, frame.rect.w).get("scale_denominator")
    except Exception:  # noqa: BLE001
        den = None
    return float(den) if den else mp.NE_ZOOM0_DENOMINATOR


# ---------------------------------------------------------------------------------------------------------------- inset
INSET_MAX_ZOOM_OUT = 5.0     # default: the locator shows at most 5 times the main map's extent (on its longer side)
METRO_SPAN_KM = 60.0         # 3.7.0 (B6): a window narrower than this gets the metro locator
METRO_MIN_ZOOM = 5.0         # the metro locator is at least this many times the window across


def _geodesic_span_km(wgs) -> float:
    """The longer side of a lon/lat box, in km (great-circle along the middle parallel and meridian)."""
    import math
    x0, y0, x1, y1 = wgs
    lat = math.radians((y0 + y1) / 2)
    return max(abs(x1 - x0) * 111.32 * math.cos(lat), abs(y1 - y0) * 110.57)
INSET_BOX_SHARE_HIDE = 0.25  # auto: hide the locator when the main map would fill more than this share of its area


def _point_rotations(plan, l, gdf) -> np.ndarray:
    """Sheet angles (degrees clockwise from up) for `symbol.rotate_field`, a compass bearing (degrees clockwise from true north) per point, or NaN.
    The bearing is turned into the map's own grid by projecting a point 50 m ahead, so it is right on any projection (0.11.0)."""
    from pyproj import Transformer
    fld = l.symbol.get("rotate_field")
    out = np.full(len(gdf), np.nan)
    if fld not in gdf.columns or not len(gdf):
        return out
    b = pd_numeric(gdf[fld])
    ok = np.isfinite(b)
    if not ok.any():
        return out
    xs, ys = gdf.geometry.x.to_numpy(), gdf.geometry.y.to_numpy()
    to_ll = Transformer.from_crs(plan.crs, "EPSG:4326", always_xy=True)
    to_map = Transformer.from_crs("EPSG:4326", plan.crs, always_xy=True)
    lon, lat = to_ll.transform(xs[ok], ys[ok])
    br = np.radians(b[ok])
    dlat = 50.0 * np.cos(br) / 111_320.0
    dlon = 50.0 * np.sin(br) / (111_320.0 * np.maximum(np.cos(np.radians(lat)), 1e-6))
    fx, fy = to_map.transform(np.asarray(lon) + dlon, np.asarray(lat) + dlat)
    out[ok] = np.degrees(np.arctan2(np.asarray(fx) - xs[ok], np.asarray(fy) - ys[ok]))      # map y is up, so this is clockwise from up on the sheet
    return out


def pd_numeric(series) -> np.ndarray:
    import pandas as pd
    return pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)


def _parallel_lines(plan, l, frame, rep):
    """`symbol: {parallel: true}` on a categorical lines layer: lines that share a path drawn side by side, one line width apart (0.11.0,
    scripts/parallel_lines.py). Computed for this frame's scale; the layer's own geometry (web map, data outputs) is unchanged."""
    import parallel_lines as pl
    if l.cls is None or not l.value_field or l.value_field not in l.gdf.columns:
        return l.gdf                                              # the plan raised MAP-CART-023
    key = (round(frame.scale, 9),)
    cache = getattr(l, "_parallel_cache", None)
    if cache and cache[0] == key:
        return cache[1]
    assigned = np.asarray(l.cls.assigned)
    vals = l.gdf[l.value_field].tolist()
    order = []
    for ci in range(l.cls.k):                                    # the category order of the classes, which is the legend's order
        idx = np.where(assigned == ci)[0]
        if len(idx):
            order.append(vals[int(idx[0])])
    gap_mm = float(l.symbol.get("parallel_gap", 0.0)) * mp.PT_MM
    tol = l.symbol.get("parallel_tolerance")
    out, info = pl.offset(l.gdf, l.value_field, order, 1.0 / frame.scale, float(l.stroke_w_mm), gap_mm, float(tol) if tol is not None else None)
    l._parallel_cache = (key, out)
    rep.setdefault("parallel_lines", {})[l.id] = info
    if info["max_side_by_side"] > 1:
        l.notes.append(f"lines sharing a path are drawn side by side ({info['max_side_by_side']} at most, {info['spacing_mm']:g} mm apart); the data keeps the true paths")
    return out


def inset_window(box: tuple, bounds: tuple, aspect: float, factor: float, hold: tuple | None = None) -> tuple:
    """The window (xmin, ymin, xmax, ymax) the locator shows, in projected units.

    Centred on the main-map box `box`, with the locator's aspect, zoomed out `factor` times on the box's more constrained side (so the window is at most `factor` times the main map's extent on its longer side;
    a very wide or tall map is only ever given the margin it needs to fit the locator's shape). When it runs off the context `bounds` it slides back inside; a window larger than the context shows the context.
    """
    bx0, by0, bx1, by1 = box
    mw, mh = max(bx1 - bx0, 1e-9), max(by1 - by0, 1e-9)
    r = mh * aspect / mw
    k = max(1.25, factor / max(r, 1.0 / r))
    ww = k * max(mw, mh * aspect)
    wh = ww / aspect
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    x0, y0, x1, y1 = bounds
    if ww >= x1 - x0 or wh >= y1 - y0:
        ww = min(ww, (y1 - y0) * aspect)
        ww = min(ww, x1 - x0)
        wh = ww / aspect
    cx = min(max(cx, x0 + ww / 2), x1 - ww / 2)
    cy = min(max(cy, y0 + wh / 2), y1 - wh / 2)
    # 5.22.0 (run day 8, item 23): the main map's box (or `hold`, the most its frame can show) stays inside the locator with a margin: a
    # window slid back inside the context, or shrunk to it, cut the box at the locator's bottom edge, where it sat as a line
    hx0, hy0, hx1, hy1 = hold or box
    m = INSET_HOLD_MARGIN
    need_w, need_h = (hx1 - hx0) * (1 + 2 * m), (hy1 - hy0) * (1 + 2 * m)
    if ww < need_w or wh < need_h:
        ww = max(ww, need_w, need_h * aspect)
        wh = ww / aspect
    for c_, lo_, hi_, half, blo, bhi in ((0, hx0, hx1, ww / 2, x0, x1), (1, hy0, hy1, wh / 2, y0, y1)):
        pad = (hi_ - lo_) * m
        lo_t, hi_t = max(lo_ - pad, min(lo_, blo)), min(hi_ + pad, max(hi_, bhi))     # the margin, as far as the context reaches
        cur = cx if c_ == 0 else cy
        if cur - half > lo_t:
            cur = lo_t + half
        if cur + half < hi_t:
            cur = hi_t - half
        if c_ == 0:
            cx = cur
        else:
            cy = cur
    return (cx - ww / 2, cy - wh / 2, cx + ww / 2, cy + wh / 2)


INSET_HOLD_MARGIN = 0.04     # 5.22.0: the share of the main map's box kept clear round it inside the locator


def _window_quad(visible: tuple, src_crs: str, dst_crs: str, n: int = 24):
    """The main map's visible rectangle (in its own projection) as a densified outline in the locator's projection.

    The rectangle is generally not a rectangle in another projection, so it is sampled along its four edges and drawn as the outline it really is."""
    from pyproj import Transformer
    x0, y0, x1, y1 = (float(v) for v in visible)
    t = np.linspace(0.0, 1.0, n, endpoint=False)
    ex = np.concatenate([x0 + (x1 - x0) * t, np.full(n, x1), x1 - (x1 - x0) * t, np.full(n, x0)])
    ey = np.concatenate([np.full(n, y0), y0 + (y1 - y0) * t, np.full(n, y1), y1 - (y1 - y0) * t])
    px, py = Transformer.from_crs(src_crs, dst_crs, always_xy=True).transform(ex, ey)
    px, py = np.asarray(px, dtype="float64"), np.asarray(py, dtype="float64")
    ok = np.isfinite(px) & np.isfinite(py)
    return px[ok], py[ok]


def inset_box_path(inset: dict, visible: tuple) -> str:
    """Path data (sheet mm, inside the locator) for the outline of the main map's window `visible`.

    `visible` is the final frame's window, so the outline has the main map's real shape (a wide map gives a wide box) and is cut at the
    locator's edge, so it can never leave it."""
    from shapely.geometry import Polygon, box as sbox
    px, py = _window_quad(visible, inset["main_crs"], inset["crs"])
    if len(px) < 3:
        return ""
    mx, my = inset["frame"].to_mm(px, py)
    poly = Polygon(np.column_stack([mx, my]))
    if not poly.is_valid:
        poly = poly.buffer(0)
    w, h = inset["w"], inset["h"]
    x0, y0, x1, y1 = poly.bounds
    if (x1 - x0) < 1.2 or (y1 - y0) < 1.2:                 # a tiny map still gets a box that can be seen
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        hw, hh = max((x1 - x0) / 2, 0.6), max((y1 - y0) / 2, 0.6)
        poly = sbox(cx - hw, cy - hh, cx + hw, cy + hh)
    poly = poly.intersection(sbox(0, 0, w, h))
    return sd.polygon_path(poly) if not poly.is_empty else ""


INSET_STATE_SHARE = 0.5      # a main map inside one US state that fills less than this share of it is located on that state's outline
INSET_STATE_PAD = 0.08       # the state outline gets this margin (share of its longer side) inside the locator
INSET_STATE_IN = 0.95        # the main window counts as inside a state when this share of its area lies in that state


def inset_projection(ctx: str) -> tuple[str, str]:
    """(fallback CRS, BASEMAP_REFS key) for a locator context: EPSG:9311 (US National Atlas Equal Area, the current code for what EPSG:2163 (deprecated) described)
    for the US, Equal Earth for the world. Since 0.11.0 the locator is drawn in matched_north_crs, centred on the map; these are used only when the
    main map's north cannot be measured (a geographic main map, or PROJ cannot give the convergence)."""
    if ctx == "us_states":
        return "EPSG:9311", "states5m"
    if ctx == "admin1":
        return "EPSG:8857", "admin1_loc"              # 1.5.0: the admin-1 locator anywhere (Natural Earth 10m, simplified)             # 0.11.0: the 1:5,000,000 states, so sounds, bays and islands read at inset size
    return "EPSG:8857", "countries"


def _convergence(crs, lon: float, lat: float) -> float | None:
    """PROJ's meridian convergence (degrees) of `crs` at lon, lat, or None when it cannot be had (a geographic CRS has none: north is up)."""
    from pyproj import CRS, Proj
    c = CRS.from_user_input(crs)
    if c.is_geographic:
        return 0.0
    try:
        v = float(Proj(c).get_factors(lon, lat).meridian_convergence)
    except Exception:  # noqa: BLE001 - a projection PROJ cannot give factors for: fall back to the fixed locator projection
        return None
    return v if math.isfinite(v) else None


def matched_north_crs(main_crs, lon: float, lat: float) -> tuple[str, float, float] | None:
    """A Lambert azimuthal equal-area projection centred on the map's latitude whose meridian convergence at lon, lat equals the main map's, so north
    on the locator points the same way as north on the main map (0.11.0). Found by bisection on the central meridian. -> (proj string, main
    convergence, locator convergence) or None."""
    target = _convergence(main_crs, lon, lat)
    if target is None:
        return None

    def crs_for(lon0: float) -> str:
        return f"+proj=laea +lat_0={lat:.6f} +lon_0={lon0:.6f} +datum=WGS84 +units=m +no_defs"

    def f(lon0: float) -> float:
        return (_convergence(crs_for(lon0), lon, lat) or 0.0) - target
    if abs(target) < 1e-6:
        return crs_for(lon), target, 0.0
    lo_, hi_ = lon - 89.0, lon + 89.0
    flo, fhi = f(lo_), f(hi_)
    if flo * fhi > 0:
        return None
    for _ in range(60):
        mid = (lo_ + hi_) / 2
        fm = f(mid)
        if abs(fm) < 1e-7:
            break
        if flo * fm <= 0:
            hi_, fhi = mid, fm
        else:
            lo_, flo = mid, fm
    best = (lo_ + hi_) / 2
    return crs_for(best), target, (_convergence(crs_for(best), lon, lat) or 0.0)


def aspect_box(bounds: tuple, aspect: float, pad: float) -> tuple:
    """`bounds` grown by `pad` (share of the longer side) and widened or heightened to `aspect` (w / h) about its centre."""
    x0, y0, x1, y1 = (float(v) for v in bounds)
    p = max(x1 - x0, y1 - y0) * pad
    x0, y0, x1, y1 = x0 - p, y0 - p, x1 + p, y1 + p
    w, h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if w / max(h, 1e-9) < aspect:
        w = h * aspect
    else:
        h = w / aspect
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def _state_around(states, window_poly, name_col: str = "NAME"):
    """The one state that holds the main map's window (INSET_STATE_IN of the window's land, so a coastal map with sea in its frame still
    counts as inside its state), or None."""
    if window_poly.is_empty or window_poly.area <= 0:
        return None
    cand = states[states.geometry.intersects(window_poly)]
    if not len(cand):
        return None
    parts = [g.intersection(window_poly).area for g in cand.geometry]
    land = sum(parts)
    if land <= 0:
        return None
    for i, a in enumerate(parts):
        if a / land >= INSET_STATE_IN:
            return cand.iloc[i]
    return None


def locator_main_unit(touch, nm_col: str, wpoly, spec: dict | None) -> int:
    """5.25.6 (run 14 item 40): the unit the metro locator names. A Denver map whose window held more of Jefferson County than of Denver was
    labelled Jefferson. A unit the title, the message or the place names comes first; then the one under the window's centre; then the one
    with the most of the window, as before. -> its row position in `touch`."""
    import re as _re
    sp = spec or {}
    el = ((sp.get("elements") or {}).get("title") or {}) if isinstance(sp.get("elements"), dict) else {}
    ext = sp.get("extent") if isinstance(sp.get("extent"), dict) else {}
    reg = sp.get("region") if isinstance(sp.get("region"), dict) else {}
    text = " ".join(str(x or "") for x in (el.get("text"), el.get("subtitle"), sp.get("message"), ext.get("place"), reg.get("place")))
    low = text.lower()
    names = [str(x or "") for x in (touch[nm_col] if nm_col in touch.columns else touch.get("NAME", [""] * len(touch)))]
    hits = []
    for i, nm in enumerate(names):
        core = _re.sub(r"\s+(county|city and county|parish|borough|census area|municipality|district)$", "", nm.strip(), flags=_re.I).strip()
        core = _re.sub(r"^(city and county of|city of|county of)\s+", "", core, flags=_re.I).strip()
        if len(core) >= 3 and _re.search(r"\b" + _re.escape(core.lower()) + r"\b", low):
            hits.append((len(core), i))
    if hits:
        return max(hits)[1]
    try:
        c = wpoly.centroid
        inside = [i for i, g in enumerate(touch.geometry) if g is not None and g.contains(c)]
        if inside:
            return inside[0]
    except Exception:  # noqa: BLE001
        pass
    return int(np.argmax([g.intersection(wpoly).area for g in touch.geometry]))


def build_inset(plan: mp.Plan, cfg: dict, tpl: dict, force: bool = False):
    """The locator: the context layer around the main map, zoomed out at most `max_zoom_out` (default 5) times from it.

    The box it draws is the main map's whole visible window (the frame rectangle after fitting), not the extent of the data: a wide or
    tall main map therefore gets a wide or tall box, in the same shape as the map frame.

    A city or regional map that lies inside one US state (and fills less than half of it) is located on that state instead: the locator shows
    the whole state outline with its neighbours, the state is outlined more strongly and named in small capitals when there is room, and the
    main map's box sits inside it. That reads as 'this part of Arizona', where the zoomed-out rectangle read as a clipped blank."""
    from shapely.geometry import Polygon
    wgs = mp._wgs84_extent(plan)
    cx, cy = (wgs[0] + wgs[2]) / 2, (wgs[1] + wgs[3]) / 2
    asked = cfg.get("extent", "auto")
    ctx = locator_context(plan, asked, wgs)            # 1.5.0 (R3-LOC): auto, the default, chooses the locator for anywhere
    crs, ref_key = inset_projection(ctx)
    cb = mp.PRESET_BBOX["us" if ctx == "us_states" else "world"]
    refs = [mp.BASEMAP_REFS[ref_key]]
    if not (cb[0] <= cx <= cb[2] and cb[1] <= cy <= cb[3]):
        return None
    unit_like = ctx in ("us_states", "admin1")         # a locator that outlines the one unit holding the map
    name_col = "NAME" if ctx == "us_states" else "name"
    # Rule (0.12.0): the locator's north is the main map's north. It is drawn in the main map's own projection, so north is the same grid
    # direction on both everywhere, not only at the centre; a projection that cannot draw the locator's area (non-finite coordinates) falls back
    # to an azimuthal projection whose convergence at the map's centre is matched to the main map's (0.11.0). MAP-CART-025 checks the result.
    north = None
    if cfg.get("match_north", True) is not False:
        mc = _convergence(plan.crs, cx, cy)
        if mc is not None and _locator_ok(plan.crs, cx, cy):
            crs, north = plan.crs, (plan.crs, mc, mc)
        else:
            north = matched_north_crs(plan.crs, cx, cy)
            if north is not None:
                crs = north[0]
    factor = float(cfg.get("max_zoom_out", INSET_MAX_ZOOM_OUT))
    if factor < 1.5:
        factor = 1.5
    if ctx == "world" and asked == "auto" and "max_zoom_out" not in cfg:
        try:
            import geo_locale as gl
            iso = gl.plan_country(plan)
        except Exception:  # noqa: BLE001
            iso = None
        span = max(wgs[2] - wgs[0], wgs[3] - wgs[1], 1e-6)
        if iso and span < 2.0 and _frames_whole_country(iso, wgs):
            # 3.1.0: a small country framed whole (Liechtenstein) is located among its neighbours, about 8 degrees across, not 5x its own size
            factor = max(factor, min(60.0, 8.0 / span))
    w, h = tpl["inset_size"]["w"], tpl["inset_size"]["h"]
    pad_pct = float((plan.spec.get("extent") or {}).get("padding_pct", 5))
    main_vis = lo.Frame.fit(lo.rect_of(tpl["map"]), plan.extent, pad_pct).visible     # the window the main map frame will show
    srcs = [mp.load_ref_layer(r)[0] for r in refs]                     # 0.23.0: kept, so a regional locator can be cut wider
    gdfs = [_locator_layer(g_, crs, cx, cy) for g_ in srcs]
    water_src = None
    water_gdf = None
    if ctx == "admin1":
        # 1.5.0: neighbours outside the bundled admin-1 are land (the 1:110m countries); the 1:10m ocean is the water, the ground provider at
        # the locator's scale
        try:
            c0 = mp.load_ref_layer(mp.BASEMAP_REFS["countries"])[0]
            srcs.append(c0)
            gdfs.append(_locator_layer(c0, crs, cx, cy))
            water_src = mp.load_ref_layer(mp.BASEMAP_REFS["ocean"])[0]
            water_gdf = _locator_layer(water_src, crs, cx, cy)
        except Exception:  # noqa: BLE001
            water_gdf = None
    if ctx == "us_states" and getattr(plan, "look", "classic") != "classic":
        # 0.19.0: Canada and Mexico are land (the 1:110m countries and the 1:50m admin-1 outside the US), and the 1:10m ocean, the main map's own
        # ground at that scale, is laid over the states so sounds and straits (Puget Sound, the Salish Sea) read as water
        try:
            c0 = mp.load_ref_layer(mp.BASEMAP_REFS["countries"])[0]             # every neighbour is land (the 1:50m admin-1 has no Mexico)
            srcs.append(c0[c0["ADM0_A3"] != "USA"])
            gdfs.append(_locator_layer(srcs[-1], crs, cx, cy))
            a1 = mp.load_ref_layer(mp.BASEMAP_REFS["admin1"])[0]
            srcs.append(a1[a1["adm0_a3"] != "USA"])
            gdfs.append(_locator_layer(srcs[-1], crs, cx, cy))
            water_src = mp.load_ref_layer(mp.BASEMAP_REFS["ocean"])[0]
            water_gdf = _locator_layer(water_src, crs, cx, cy)
            # the main map's own detailed water (TIGER, cached by ground_detail prepare for a city or metro map) is the finer cut round the box
            tw = [b["gdf"] for b in plan.basemap if b.get("kind") == "lake" and b.get("gdf") is not None and len(b["gdf"])
                  and str((b.get("entry") or {}).get("id") or "").startswith("ref.context.us.water-area")]
            if tw:
                import pandas as pd
                water_gdf = gpd_concat([water_gdf, tw[0].to_crs(crs)])
        except Exception:  # noqa: BLE001 - the locator keeps its 0.18 land when a bundled layer cannot be read
            water_gdf = None
    px, py = _window_quad(main_vis, plan.crs, crs)
    if len(px) < 3:
        return None
    mbox = (float(px.min()), float(py.min()), float(px.max()), float(py.max()))
    state = None
    # 3.7.0 (B6): a metro-scale map (its window under METRO_SPAN_KM across) gets the metro locator, the counties around it at
    # about five times its span, not its whole state: a 20 km city strip inside New York State read as a dot in a state outline
    span_km = _geodesic_span_km(wgs)
    # The metro needs a layer of units below the state: the US counties are bundled; 5.20.0 (run day 2, platform item 8): elsewhere the
    # country's admin-2 units from geoBoundaries (gbOpen ADM2, fetched once and cached); until that layer is read the locator keeps the
    # admin-1 unit or the country, as before, and says why
    metro = span_km < METRO_SPAN_KM and "state_outline" not in cfg and asked == "auto" and ctx in ("us_states", "admin1")
    if cfg.get("place") and ctx == "us_states":
        # 5.16.0: `inset_map.place: "Seattle, WA"` locates a neighbourhood map in its city: the locator is framed on the Census outline of that
        # place (today's city limits) with the ground around it, the place outlined and named, and the main map's box inside it
        import region as _region
        nm_, _, st_ = str(cfg["place"]).partition(",")
        code_ = _region.us_state_code(st_.strip()) if st_.strip() else None
        pg_ = _region.us_place_outline(nm_.strip(), code_ or "") if code_ else None
        if pg_ is not None:
            import geopandas as _gpd
            pgl = _gpd.GeoSeries([pg_], crs="EPSG:4326").to_crs(crs).iloc[0]
            pb = list(pgl.bounds)
            ub = [min(pb[0], mbox[0]), min(pb[1], mbox[1]), max(pb[2], mbox[2]), max(pb[3], mbox[3])]
            m_ = 0.08 * max(ub[2] - ub[0], ub[3] - ub[1])          # a margin, so the whole outline shows inside the locator's frame
            ub = [ub[0] - m_, ub[1] - m_, ub[2] + m_, ub[3] + m_]
            state = {"name": nm_.strip(), "geometry": pgl, "bounds": tuple(float(v) for v in ub), "iso": "US", "place": True}
            metro = False
            plan.notes.append(f"locator: the inset shows {nm_.strip()} (its Census place outline, today's limits) with the main map's box in it")
        else:
            plan.notes.append(f"locator: no Census place outline found for '{cfg['place']}' (name, state); the default locator is drawn")
    units = None
    if metro and ctx == "admin1":
        units, why_not = admin2_units(plan)
        if units is None:
            metro = False
            plan.notes.append(f"locator: the window is {span_km:.0f} km across (under {METRO_SPAN_KM:.0f} km), but no admin-2 layer was read "
                              f"({why_not}), so the inset shows the admin-1 unit")
    if metro:
        try:
            cz, id_col, nm_col, iso_ = units if units is not None else (mp.load_ref_layer("ref.boundary.us.county.cb")[0], "GEOID", "NAMELSAD", "US")
            czl = _locator_layer(cz, crs, cx, cy)
            wpoly = Polygon(np.column_stack([px, py]))
            wpoly = wpoly if wpoly.is_valid else wpoly.buffer(0)
            touch = czl[czl.geometry.intersects(wpoly)]
            if not len(touch):
                raise ValueError("no county under the window")
            srcs.append(cz)
            gdfs.append(czl)
            # framed on the counties the window touches, with their neighbours, and at least METRO_MIN_ZOOM times the window across, so the
            # box reads as a place in a metro area (a 13 km Phoenix window in Maricopa County, a 20 km Queens strip with the boroughs round it)
            main = touch.iloc[locator_main_unit(touch, nm_col, wpoly, plan.spec)]
            ug = touch.geometry.union_all()
            ub = list(ug.bounds)
            mx_, my_ = (mbox[0] + mbox[2]) / 2, (mbox[1] + mbox[3]) / 2
            half = METRO_MIN_ZOOM * max(mbox[2] - mbox[0], mbox[3] - mbox[1]) / 2
            ub = [min(ub[0], mx_ - half), min(ub[1], my_ - half), max(ub[2], mx_ + half), max(ub[3], my_ + half)]
            nm = str(main.get(nm_col) or main.get("NAME") or "")
            state = {"name": nm, "geometry": ug, "label_geometry": main.geometry, "bounds": tuple(float(v) for v in ub), "iso": iso_,
                     "col": id_col, "values": {str(v) for v in touch[id_col]}, "metro": True, **({"admin2": True} if units is not None else {})}
            more = f" and {len(touch) - 1} more" if len(touch) > 1 else ""
            plan.notes.append(f"locator: the window is {span_km:.0f} km across (under {METRO_SPAN_KM:.0f} km), so the inset shows the metro "
                              f"area around it ({nm}{more} with the " + ("counties" if units is None else "admin-2 units (geoBoundaries)")
                              + " around), not the whole " + ("state" if units is None else "admin-1 unit"))
        except Exception:  # noqa: BLE001 - without the counties the locator is the state, as before
            metro = False
    if unit_like and cfg.get("state_outline", True) is not False and not metro and state is None:
        wpoly = Polygon(np.column_stack([px, py]))
        wpoly = wpoly if wpoly.is_valid else wpoly.buffer(0)
        st = _state_around(gdfs[0], wpoly, name_col)
        if st is not None:
            import region as _region
            st = st.copy()
            st["geometry"] = _region.drop_specks(st.geometry)      # 3.1.0: the Western Cape's locator is not framed on the Prince Edward Islands
            sb_ = st.geometry.bounds
            if wpoly.area / max(st.geometry.area, 1e-9) < INSET_STATE_SHARE:
                state = {"name": (mp.admin_unit_name(st, mp.names_config(plan.spec), name_col) if ctx == "admin1" else str(st.get(name_col, ""))),
                         "geometry": st.geometry, "bounds": tuple(float(v) for v in sb_),
                         "iso": str(st.get("iso_a2", "US") if ctx == "admin1" else "US"), "col": name_col, "value": str(st.get(name_col, ""))}
        if state is None and ctx == "admin1":
            # 1.5.0: larger than one unit but inside one country: the country locator (the country with its neighbours, the country outlined)
            import geo_locale as gl
            iso = gl.plan_country(plan)
            a1 = gdfs[0]
            mine = a1[a1["iso_a2"] == iso] if iso and "iso_a2" in a1.columns else a1.iloc[0:0]
            if len(mine):
                from pyproj import CRS as _C
                bf = 0.008 if _C.from_user_input(crs).is_geographic else 800.0
                cg = mine.geometry.buffer(bf).union_all().buffer(-bf)     # units simplified apart leave slivers between them: closed first
                import shapely as _shp                  # 1.10.0: unit by unit (a reprojected unit can be invalid, and merging the whole table then fails)
                land = float(_shp.area(_shp.intersection(_shp.make_valid(np.asarray(a1.geometry.values, dtype=object)), wpoly)).sum())
                # 5.25.10 (run day 18, issue 53-13): a 3 km window of Singapore's reclaimed waterfront had 91% of its land inside the
                # simplified country outline, so the locator named nothing; a window whose land lies in no other country is inside this one
                others = a1[(a1["iso_a2"] != iso) & a1.geometry.intersects(wpoly)] if "iso_a2" in a1.columns else a1.iloc[0:0]
                foreign = float(_shp.area(_shp.intersection(_shp.make_valid(np.asarray(others.geometry.values, dtype=object)), wpoly)).sum()) if len(others) else 0.0
                inside = wpoly.intersection(cg).area / land >= INSET_STATE_IN if land > 0 else False
                inside = inside or (land > 0 and foreign / land < 1 - INSET_STATE_IN and wpoly.intersection(cg).area > 0)
                if land > 0 and inside and wpoly.area / max(cg.area, 1e-9) < INSET_STATE_SHARE:
                    nm = mp.country_name(iso, mp.names_config(plan.spec))      # 5.22.0: in its own script under names.script: local
                    state = {"name": nm, "geometry": cg, "bounds": tuple(float(v) for v in cg.bounds), "iso": iso, "col": "iso_a2", "value": iso,
                             "country": True}
    if ctx == "admin1" and state is None and not metro and getattr(plan, "look", "classic") != "classic":
        # 5.25.15 (run 22, item 64): the locator of Great Britain outlined every county and department from Portugal to Latvia, a grey mesh;
        # a locator that marks no one unit is drawn on whole countries
        try:
            srcs[0] = mp.load_ref_layer(mp.BASEMAP_REFS["countries_50"])[0]
            gdfs[0] = _locator_layer(srcs[0], crs, cx, cy)
        except Exception:  # noqa: BLE001 - without the 1:50m countries, the units as before
            pass
    win = None
    if state:
        win = aspect_box(state["bounds"], w / h, INSET_STATE_PAD)
        cbnd = tuple(float(v) for v in gdfs[0].total_bounds)
        win = inset_window(win, cbnd, w / h, 1.0) if (win[2] - win[0] > cbnd[2] - cbnd[0]) else win
        zo = max((win[2] - win[0]) / max(mbox[2] - mbox[0], 1e-9), (win[3] - win[1]) / max(mbox[3] - mbox[1], 1e-9))
        if "max_zoom_out" in cfg and zo > factor + 1e-6:       # a limit the spec sets wins over the state outline...
            from shapely.geometry import box as _box
            lim = inset_window(mbox, tuple(float(v) for v in gdfs[0].total_bounds), w / h, factor)
            sg = state["geometry"]
            seen = float(sg.intersection(_box(*lim)).area) / max(float(sg.area), 1e-9)
            # 4.1.0: ...unless it would show less than half of the state the map is in: a metro map with max_zoom_out 5
            # (the default, written out) showed a nearly empty box: the default limit holds only when 90% of the state still shows. A limit
            # other than the default, or inset_map.state: false, keeps it regardless
            if seen >= 0.9 or cfg.get("state") is False or abs(factor - INSET_MAX_ZOOM_OUT) > 1e-9:
                state, win = None, None
            else:
                rep_note = (f"inset_map.max_zoom_out {factor:g} would show {seen:.0%} of {state['name']}; the locator shows the whole of it "
                            "instead (inset_map.state: false keeps the limit)")
                if rep_note not in plan.notes:
                    plan.notes.append(rep_note)
    if win is None:
        # 5.22.0 (run day 8, item 23): a sheet whose footer is fitted to its notes grows its map down after this window is chosen (a video's
        # slide), so the box the locator must hold is the main map's taller by that growth
        _gh = (mbox[3] - mbox[1]) * (lo.MAX_FOOTER_GROWTH / 2 if tpl.get("footer_fit") else 0.0)
        win = inset_window(mbox, tuple(float(v) for v in gdfs[0].total_bounds), w / h, factor, hold=(mbox[0], mbox[1] - _gh, mbox[2], mbox[3] + _gh))
    share = ((mbox[2] - mbox[0]) * (mbox[3] - mbox[1])) / max((win[2] - win[0]) * (win[3] - win[1]), 1e-9)
    zoomed_out = None
    if (not force and share > INSET_BOX_SHARE_HIDE and ctx == "us_states" and "max_zoom_out" not in cfg and len(gdfs) > 1
            and cfg.get("zoom_out_regional", True) is not False):
        # 0.23.0 (owner's decision, 2026-11-08): a multi-state regional map keeps its locator. Zoomed out further, onto North America (the
        # neighbours are land when the look is not classic), until the box is small enough to read; without the neighbours it is hidden as before.
        import pandas as pd
        for span in (None, LOCATOR_SPAN_REGIONAL):
            if span is not None and not _locator_ok(crs, cx, cy, span):
                break
            cand = gdfs if span is None else [_locator_layer(g_, crs, cx, cy, span=span) for g_ in srcs]
            wide = tuple(float(v) for v in pd.concat([g.geometry for g in cand if len(g)]).total_bounds)
            for f in (factor * 1.5, factor * 2.0, factor * 3.0, factor * 4.0):
                w2 = inset_window(mbox, wide, w / h, f)
                s2 = ((mbox[2] - mbox[0]) * (mbox[3] - mbox[1])) / max((w2[2] - w2[0]) * (w2[3] - w2[1]), 1e-9)
                if s2 <= INSET_BOX_SHARE_HIDE:
                    win, share, zoomed_out = w2, s2, round(f, 1)
                    break
            if zoomed_out:
                if span is not None:
                    gdfs = cand
                    if water_src is not None:
                        water_gdf = _locator_layer(water_src, crs, cx, cy, span=span)
                break
    if not force and share > INSET_BOX_SHARE_HIDE:
        return None
    reach = None if zoomed_out or getattr(plan, "look", "classic") == "classic" else _locator_reach(crs, win, cx, cy)
    if reach is not None:                                  # 5.25.15 (run 22, item 64): Poland was cut off on a slant in Great Britain's locator
        gdfs = [_locator_layer(g_, crs, cx, cy, span=reach) for g_ in srcs]
        if water_src is not None:
            water_gdf = _locator_layer(water_src, crs, cx, cy, span=reach)
    fr = lo.Frame.fit(Rect(0, 0, w, h), win, 0.0)
    paths, focus, label = [], [], None
    lands = []                                          # 5.25.15 (run 22, item 64): the land on the inset, which its relief picture is cut to
    edges = []                                          # 5.11.0 (J15): the outlines on the inset, so its names keep off them
    for g in gdfs:
        near = g.cx[win[0]:win[2], win[1]:win[3]]
        geoms, keep = to_sheet(near, fr, True)
        for i in np.where(keep)[0]:
            if geoms[i] is not None and not geoms[i].is_empty:
                edges.append(geoms[i].boundary)
                lands.append(geoms[i])
            d = sd.polygon_path(geoms[i])
            if not d:
                continue
            if (state and not state.get("country") and state.get("col", name_col) in near.columns
                    and (str(near[state.get("col", name_col)].iloc[i]) in state["values"] if state.get("values")
                         else str(near[state.get("col", name_col)].iloc[i]) == state.get("value", state["name"]))):
                focus.append(d)
            else:
                paths.append(d)
    if state and (state.get("country") or state.get("place")):     # the country (5.16.0: or the place) as one outline over its units
        cgeom, ck = to_sheet([state["geometry"]], fr, True)
        if ck[0] and cgeom[0] is not None:
            d = sd.polygon_path(cgeom[0])
            if d:
                focus.append(d)
    water = []
    if water_gdf is not None and len(water_gdf):
        near = water_gdf.cx[win[0]:win[2], win[1]:win[3]]
        geoms, keep = to_sheet(near, fr, True)
        water = [d for d in (sd.polygon_path(geoms[i]) for i in np.where(keep)[0]) if d]
    if state:
        import shapely
        from shapely.geometry import box as sbox
        sgeom, _ = to_sheet([state.get("label_geometry", state["geometry"])], fr, True)
        if sgeom[0] is not None:
            p = shapely.point_on_surface(sgeom[0].intersection(sbox(0, 0, w, h)))
            label = {"text": mp.upper_name(state["name"]), "x": float(p.x), "y": float(p.y)}
    try:
        import shapely
        edge_geom = shapely.union_all(edges) if edges else None
    except Exception:  # noqa: BLE001
        edge_geom = None
    out = {"w": w, "h": h, "paths": paths, "focus": focus, "water": water, "label": label, "state": state["name"] if state else None,
           "_edges": edge_geom,
           "context": ctx, "asked": asked,
           "frame": fr, "crs": crs, "main_crs": plan.crs, "main_visible": main_vis,
           "north": {"matched": north is not None, "same_projection": bool(north is not None and crs == plan.crs),
                     "main_convergence": round(north[1], 4) if north else None,
                     "inset_convergence": round(_convergence(crs, cx, cy), 4) if north else None},
           "window": [round(v, 1) for v in win], "max_zoom_out": round(float(zoomed_out or factor), 2), "regional_zoom_out": zoomed_out,
           "zoom_out": round(((win[2] - win[0]) / max(mbox[2] - mbox[0], 1e-9)) if (mbox[2] - mbox[0]) >= (mbox[3] - mbox[1])
                             else ((win[3] - win[1]) / max(mbox[3] - mbox[1], 1e-9)), 2)}
    if _inset_blank(paths, focus, water, edge_geom, w, h) and not cfg.get("_widened") and "max_zoom_out" not in cfg:
        # 5.22.0 (run day 5, item 18): a locator with no coast, border or outline inside its frame is a flat fill that locates nothing (as
        # over the S-tog page's tiles); it is drawn again zoomed out four times as far, then on the world context
        plan.notes.append("locator: no outline fell inside the inset at this zoom, so it is drawn zoomed out further")
        again = build_inset(plan, {**cfg, "_widened": True, "max_zoom_out": factor * 4, "state_outline": False}, tpl, force)
        if again is not None and not _inset_blank(again["paths"], again["focus"], again["water"], again.get("_edges"), w, h):
            return again
        again = build_inset(plan, {**cfg, "_widened": True, "extent": "world", "max_zoom_out": max(factor * 8, 20.0)}, tpl, force)
        return again if again is not None else out
    if state and (state.get("metro") or state.get("place")):
        pass                                               # said when the counties or the place were read
    elif state and ctx == "us_states":
        plan.notes.append(f"locator: the map lies inside {state['name']}, so the inset shows the whole state with its neighbours")
    elif state and state.get("country"):
        plan.notes.append(f"locator: the map lies inside {state['name']}, so the inset shows the whole country with its neighbours")
    elif state:
        import geo_locale as gl
        word = gl.admin_word(state["iso"]) or "region"
        cn = (gl.country(state["iso"]) or {}).get("name", state["iso"])
        plan.notes.append(f"locator: the map lies inside {state['name']} (a {word} of {cn}), so the inset shows the whole {word} with its neighbours")
    if zoomed_out:
        plan.notes.append(f"locator: a regional map, so the inset is zoomed out {zoomed_out:g} times onto North America to keep the box small enough to read")
    out["metro"] = bool(metro)
    if cfg.get("relief"):
        out["relief"] = locator_relief(plan, cfg["relief"], crs, fr, lands, w, h)
    if metro and state and cfg.get("names", True) is not False:
        out.update(metro_names(gdfs[0], name_col, crs, cx, cy, win, fr, mbox, w, h))
    return out


LOCATOR_RELIEF = {"shaded": "ref.terrain.world.relief.ne50-shaded", "hypsometric": "ref.terrain.world.relief.ne50-hypsometric"}
LOCATOR_RELIEF_DPI = 300
LOCATOR_COAST = "ref.context.world.coastline.ne50"


def _wgs_centre(plan) -> tuple[float, float]:
    b = mp._wgs84_extent(plan)
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2




def locator_relief(plan, asked, crs, fr, lands: list, w: float, h: float) -> dict | None:
    """5.25.15 (run 22, item 64): `elements.inset_map.relief: shaded | hypsometric` (true is shaded): Natural Earth's 50m relief picture under
    the locator's outlines, warped into the locator's projection and cut to its land. Shaded relief is tinted with the brand's land colour;
    the hypsometric picture keeps Natural Earth's own colours. Credited like any source. -> {png, x, y, w, h, kind, entry} or None, with the
    reason in plan.notes (the locator is drawn without relief then, never the build stopped)."""
    kind = "shaded" if asked is True else str(asked)
    if kind not in LOCATOR_RELIEF:
        plan.notes.append(f"locator: relief '{asked}' is not one of {', '.join(LOCATOR_RELIEF)}, so it is drawn without")
        return None
    try:
        import io

        import raster_fetch as rfetch
        import rasterio
        from PIL import Image
        from rasterio import features
        from rasterio.enums import Resampling
        from rasterio.transform import from_bounds
        from rasterio.warp import reproject
        eid = LOCATOR_RELIEF[kind]
        rec = rfetch.raster_for(eid, (-180.0, -90.0, 180.0, 90.0))
        px_w, px_h = max(80, int(round(w / 25.4 * LOCATOR_RELIEF_DPI))), max(80, int(round(h / 25.4 * LOCATOR_RELIEF_DPI)))
        ax, ay, bx, by = fr.visible                             # Frame.fit centres the window, so the frame's edges are not exactly win's
        dst_t = from_bounds(ax, ay, bx, by, px_w, px_h)
        with rasterio.open(rec["path"]) as src:
            bands = [np.zeros((px_h, px_w), dtype="uint8") for _ in range(3 if src.count >= 3 else 1)]
            for i, band in enumerate(bands):
                reproject(rasterio.band(src, i + 1), band, dst_transform=dst_t, dst_crs=crs, resampling=Resampling.bilinear)
        if len(bands) == 1:                                     # grey relief: flat ground (the picture's commonest grey) is the land colour itself
            grey = bands[0].astype("float32")
            seen = bands[0][bands[0] > 0]
            flat = float(np.bincount(seen).argmax()) if seen.size else 200.0
            land = str(plan.tokens["land"]).lstrip("#")
            f = np.clip(1.0 + (grey - flat) / 255.0 * 1.4, 0.35, 1.15)
            bands = [np.clip(int(land[k:k + 2], 16) * f, 0, 255).astype("uint8") for k in (0, 2, 4)]
        sheet_t = from_bounds(0.0, h, w, 0.0, px_w, px_h)       # sheet mm run down, so the top row is y = 0
        mask = features.rasterize([(g, 255) for g in lands], out_shape=(px_h, px_w), transform=sheet_t, fill=0, dtype="uint8", all_touched=True)
        if not mask.any():
            return None
        b = io.BytesIO()
        Image.fromarray(np.dstack([*bands, mask]), "RGBA").save(b, "PNG")
        coast = []
        try:                                                # the relief is cut at 50m, so its shore is the 50m coastline, not the finer admin outline
            import ref_fetch as rff
            if rff.cached_path(mp.library_entry(LOCATOR_COAST)) is None and not rff.offline():
                rff.fetch_entry(LOCATOR_COAST)
            cl, cent = mp.load_ref_layer(LOCATOR_COAST)
            near = _locator_layer(cl, crs, *_wgs_centre(plan)).cx[ax:bx, ay:by]
            geoms, keep = to_sheet(near, fr, True)
            coast = [d for d in (sd.line_path(geoms[i]) for i in np.where(keep)[0]) if d]
            plan._name_entries = [e for e in getattr(plan, "_name_entries", None) or [] if e.get("id") != LOCATOR_COAST] + [cent]
        except Exception as ex:  # noqa: BLE001 - the unit outlines carry the shore, as without relief
            plan.notes.append(f"locator: the 50m coastline could not be read ({type(ex).__name__}); the unit outlines are its shore")
        ent = mp.library_entry(eid)
        plan._name_entries = [e for e in getattr(plan, "_name_entries", None) or [] if e.get("id") != eid] + [ent]
        plan.notes.append(f"locator: drawn on {ent.get('title')} ({eid}, public domain)")
        return {"png": b.getvalue(), "kind": kind, "entry": eid, "px": [px_w, px_h], "coast": coast}
    except Exception as ex:  # noqa: BLE001 - a locator without relief still locates
        plan.notes.append(f"locator: the {kind} relief could not be drawn ({type(ex).__name__}: {str(ex)[:140]}), so it is drawn without")
        return None


LOCATOR_CITIES = 2            # 5.6.0 (Q-11): a metro locator names its state and this many of the largest cities in it (outside the box)
ADMIN2_ENTRY = "ref.boundary.world.country.geoboundaries"


def admin2_units(plan) -> tuple[tuple | None, str]:
    """5.20.0 (run day 2, platform item 8): the admin-2 units of the country a metro-scale map outside the US is in, for the metro locator:
    geoBoundaries gbOpen ADM2 (CC BY 4.0 or more open, read from its API record), cached by the library once a country and read from the cache
    after that. Fetched here only when the cache does not hold it and fetching is allowed (not GMAP_OFFLINE). -> ((GeoDataFrame in WGS84,
    id column, name column, ISO alpha-2), '') or (None, why not)."""
    import os
    try:
        import geo_locale as gl
        iso = gl.plan_country(plan)
        iso3 = (gl.country(iso) or {}).get("iso3") if iso else None
    except Exception as ex:  # noqa: BLE001
        return None, f"the country could not be told ({type(ex).__name__})"
    if not iso3:
        return None, "the country could not be told"
    try:
        import geoboundaries as gb
        import geopandas as gpd
        path = gb.cache_path(ADMIN2_ENTRY, str(iso3), "ADM2")
        if not path.is_file():
            if os.environ.get("GMAP_OFFLINE") == "1":
                return None, f"geoBoundaries ADM2 for {iso3} is not in the cache and this build is offline"
            import ref_fetch as rf
            r = rf.fetch_by_tool(mp.library_entry(ADMIN2_ENTRY), {"state": str(iso3), "level": "ADM2"})
            path = Path(r["path"])
        g = gpd.read_parquet(path)
        g = g.set_crs("EPSG:4326") if g.crs is None else g.to_crs("EPSG:4326")
        id_col = next((c for c in ("shapeID", "shapeISO", "shapeName") if c in g.columns), None)
        nm_col = "shapeName" if "shapeName" in g.columns else id_col
        if id_col is None or not len(g):
            return None, f"geoBoundaries ADM2 for {iso3} has no units"
        plan.notes.append(f"locator: the admin-2 units of {iso3} are geoBoundaries gbOpen ADM2 (CC BY 4.0), read from the library cache")
        return (g, id_col, nm_col, str(iso)), ""
    except Exception as ex:  # noqa: BLE001 - the admin-1 locator, as before, when the layer cannot be read
        return None, f"geoBoundaries ADM2 for {iso3} could not be read: {str(ex).splitlines()[0][:160] if str(ex) else type(ex).__name__}"


def metro_names(states, name_col: str, crs, cx: float, cy: float, win: tuple, fr, mbox: tuple, w: float, h: float) -> dict:
    """5.6.0 (Q-11): what a metro locator (a town in its county and the counties round it) needs to read as a place: the state it is in, and
    the one or two largest cities in the window that the box does not cover (Phoenix beside Gilbert). -> {state_name, cities: [{name, x, y}]}."""
    import shapely
    out: dict = {"state_name": None, "cities": []}
    try:
        cpt = shapely.Point(*[float(v) for v in ((mbox[0] + mbox[2]) / 2, (mbox[1] + mbox[3]) / 2)])
        hit = states[states.geometry.contains(cpt)]
        if len(hit):
            out["state_name"] = str(hit.iloc[0].get(name_col) or "") or None
        pl = mp.load_ref_layer(mp.NAMES_REFS["places"])[0]
        pl = _locator_layer(pl, crs, cx, cy)
        near = pl.cx[win[0]:win[2], win[1]:win[3]]
        inside = near[near.geometry.within(shapely.box(*mbox))]
        near = near[~near.geometry.within(shapely.box(*mbox))]
        # 5.11.0 (J15): a map of the region's largest city names that city beside its box, never the smaller cities round it
        # (the Seattle locator named Tacoma and Bremerton); a neighbour is named only when it is larger than anything the map shows
        if "pop_max" in near.columns and len(inside):
            top_in = inside.sort_values("pop_max", ascending=False).iloc[0]
            near = near[near["pop_max"] > float(top_in["pop_max"])]
            out["mapped_city"] = str(top_in["name"])
        if "pop_max" in near.columns and len(near):
            near = near.sort_values("pop_max", ascending=False).head(LOCATOR_CITIES)
            geoms, keep = to_sheet(near, fr, True)
            for i in np.where(keep)[0]:
                g = geoms[i]
                if g is None or g.is_empty:
                    continue
                x_, y_ = float(g.x), float(g.y)
                if 1.0 < x_ < w - 1.0 and 1.0 < y_ < h - 1.0:
                    out["cities"].append({"name": str(near.iloc[i]["name"]), "x": round(x_, 2), "y": round(y_, 2)})
    except Exception:  # noqa: BLE001 - the locator is drawn as before without its names
        pass
    return out


def _inset_blank(paths, focus, water, edges, w: float, h: float) -> bool:
    """5.22.0: True when nothing drawn on the locator marks a place: no land outline, no water and no edge inside its frame (an edge on the
    frame's rim does not count)."""
    if not paths and not focus and not water:
        return True
    if edges is None or getattr(edges, "is_empty", True):
        return not water
    try:
        import shapely
        inner = shapely.box(0.8, 0.8, max(w - 0.8, 1.0), max(h - 0.8, 1.0))
        return bool(shapely.intersection(edges, inner).is_empty) and not water and not focus
    except Exception:  # noqa: BLE001
        return False


def locator_context(plan, asked: str, wgs) -> str:
    """The locator's context (1.5.0, R3-LOC). us_states and world are kept as asked; auto (the default) is: the US state locator for a map whose
    centre is in the United States (unchanged); the admin-1 locator for a map whose centre is in another country (it falls back to that country's
    neighbourhood when the map is larger than one unit); the world locator for a map larger than a country or at sea."""
    if asked in ("us_states", "world", "admin1"):
        return asked
    try:
        import geo_locale as gl
        iso = gl.plan_country(plan)
    except Exception:  # noqa: BLE001 - without the bundled table, the 1.4 default
        return "us_states"
    if iso == "US":
        return "us_states"
    if iso is None or (wgs[2] - wgs[0]) > 40 or (wgs[3] - wgs[1]) > 30:
        return "world"
    if _frames_whole_country(iso, wgs):           # 3.1.0: a map of a whole country (Liechtenstein) shows where the country is, among its neighbours
        return "world"
    return "admin1"


def _frames_whole_country(iso: str, wgs) -> bool:
    """Whether the map's window holds nearly all of the country (its admin-1 areas' box, 90 percent inside)."""
    try:
        import region as region_mod
        a1 = region_mod._basemap(region_mod.ADMIN1)
        mine = a1[a1["iso_a2"] == iso]
        if not len(mine):
            return False
        W, S, E, N = (float(v) for v in mine.total_bounds)
        ix = max(0.0, min(E, wgs[2]) - max(W, wgs[0])) * max(0.0, min(N, wgs[3]) - max(S, wgs[1]))
        return ix >= 0.9 * max((E - W) * (N - S), 1e-12)
    except Exception:  # noqa: BLE001 - without the table, the admin-1 locator as before
        return False


LOCATOR_SPAN = (30.0, 25.0)            # degrees of longitude and latitude either side of the map's centre a locator layer is cut to (main CRS)
LOCATOR_SPAN_REGIONAL = (50.0, 32.0)   # 0.23.0: wider, for a regional map's North America locator


def _locator_reach(crs, win: tuple, cx: float, cy: float) -> tuple | None:
    """The span a locator layer needs when its window reaches past LOCATOR_SPAN, or None (inside it, or a projection that cannot go there)."""
    from pyproj import CRS, Transformer
    if str(crs).startswith("+proj=laea") or CRS.from_user_input(crs).is_geographic:
        return None                                        # those layers are cut wide, or not at all
    xs, ys = np.linspace(win[0], win[2], 9), np.linspace(win[1], win[3], 9)
    X, Y = np.meshgrid(xs, ys)
    lon, lat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(X.ravel(), Y.ravel())
    ok = np.isfinite(lon) & np.isfinite(lat)
    if not ok.all():
        return None
    need = (float(np.abs(lon - cx).max()) + 2.0, float(np.abs(lat - cy).max()) + 2.0)
    if need[0] <= LOCATOR_SPAN[0] and need[1] <= LOCATOR_SPAN[1] or need[0] > 75:
        return None
    span = (max(need[0], LOCATOR_SPAN[0]), max(need[1], LOCATOR_SPAN[1]))
    return span if _locator_ok(crs, cx, cy, span) else None


def _locator_ok(crs, cx: float, cy: float, span: tuple | None = None) -> bool:
    """Whether the main map's projection draws the locator's neighbourhood (30 x 25 degrees around the centre, or `span`) with finite coordinates."""
    from pyproj import Transformer
    sx, sy = span or LOCATOR_SPAN
    xs = np.linspace(cx - sx, cx + sx, 13)
    ys = np.linspace(max(-89.0, cy - sy), min(89.0, cy + sy), 11)
    X, Y = np.meshgrid(xs, ys)
    try:
        px, py = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(X.ravel(), Y.ravel())
    except Exception:  # noqa: BLE001
        return False
    return bool(np.isfinite(px).all() and np.isfinite(py).all())


def gpd_concat(frames):
    import geopandas as gpd
    import pandas as pd
    fr = [f for f in frames if f is not None and len(f)]
    return gpd.GeoDataFrame(pd.concat([f[["geometry"]] for f in fr], ignore_index=True), crs=fr[0].crs) if fr else None


def _locator_layer(gdf, crs: str, cx: float, cy: float, span: tuple | None = None):
    """A locator layer in `crs`. An azimuthal projection centred on the map cannot show the far side of the earth, and a local projection (the main
    map's own) is wild far from its centre, so a world layer is cut to the area around the map first (the locator shows at most a few times the
    map's extent anyway)."""
    from pyproj import CRS
    c = CRS.from_user_input(crs)
    if not str(crs).startswith("+proj=laea") and not c.is_geographic:
        from shapely.geometry import box
        g = gdf.to_crs("EPSG:4326")
        sx, sy = span or LOCATOR_SPAN
        win = box(max(-180.0, cx - sx), max(-89.0, cy - sy), min(180.0, cx + sx), min(89.0, cy + sy))
        g = g[g.geometry.intersects(win)].copy()
        g["geometry"] = g.geometry.intersection(win)
        return g[~g.geometry.is_empty].to_crs(crs)
    if not str(crs).startswith("+proj=laea"):
        return gdf.to_crs(crs)
    from shapely.geometry import box
    g = gdf.to_crs("EPSG:4326")
    win = box(max(-180.0, cx - 80.0), max(-89.0, cy - 60.0), min(180.0, cx + 80.0), min(89.0, cy + 60.0))
    g = g[g.geometry.intersects(win)].copy()
    g["geometry"] = g.geometry.intersection(win)
    g = g[~g.geometry.is_empty]
    return g.to_crs(crs)


def _inside_outline(paths, rects) -> list[bool]:
    """For each rect, whether it lies inside the outline drawn by `paths` (absolute M/L/Z path data), 0.3 mm in from its edge (M16)."""
    if not paths or not rects:
        return [False] * len(rects)
    import shapely
    rings = []
    for d in paths:
        for part in re.split(r"(?=M)", d):
            nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", part)]
            if len(nums) >= 6:
                rings.append(shapely.Polygon(list(zip(nums[0::2], nums[1::2], strict=True))))
    if not rings:
        return [False] * len(rects)
    rings = [r if r.is_valid else shapely.make_valid(r) for r in rings]      # 1.5.0: a simplified admin-1 outline can self-touch on the sheet
    area = shapely.make_valid(shapely.union_all(rings)).buffer(-0.3)
    return [bool(area.contains(shapely.box(r.x0, r.y0, r.x1, r.y1))) for r in rects]


def _inset_spots(inset: dict, lab: dict, pt: float, w: float, h: float, box_rect) -> tuple[list, list, list, float]:
    """The places a locator's area name may take at `pt`: (spots [((x, y), rect)], inside the focus outline, clear of every line, tracking)."""
    track = pt * PT * 0.12
    tw = tm.width_mm(lab["text"], pt, 500) + track * max(len(lab["text"]) - 1, 0)
    th = pt * PT
    ok = []
    # 5.14.0: beside the first spot as well as above and below it, so a long name in a county of many outlines finds a clear place
    spots = [(lab["x"], lab["y"])] + [(lab["x"], lab["y"] + s_ * th * k) for k in (1.6, 3.2, 4.8, 6.4) for s_ in (-1, 1)]
    spots += [(lab["x"] + sx * tw * fx, lab["y"] + s_ * th * k) for fx in (0.25, 0.5) for sx in (-1, 1) for k in (0.0, 1.6, 3.2) for s_ in (-1, 1)]
    for lx, ly in spots:
        r = Rect(lx - tw / 2, ly - th * 0.8, lx + tw / 2, ly + th * 0.3)
        # 5.23.0 (cold reads: "MARICOPA COUNTY runs to the inset edge"): a name keeps a clear margin from the locator's frame
        if r.x0 < INSET_EDGE_MM or r.x1 > w - INSET_EDGE_MM or r.y0 < INSET_EDGE_MM or r.y1 > h - INSET_EDGE_MM:
            continue
        if box_rect and r.hits(box_rect.grown(1.0)):
            continue
        ok.append(((lx, ly), r))
    inside = _inside_outline(inset.get("focus"), [r for _, r in ok])      # M16: on a tall frame the box covers the middle of the state;
    # 5.11.0 (J15): a name on no boundary line beats one inside the state, which beats one on its border (KING COUNTY was struck through)
    clear = [not _on_edges(inset.get("_edges"), r.grown(INSET_LABEL_CLEAR_MM)) for _, r in ok]
    return ok, inside, clear, track


def _on_edges(edges, r: Rect) -> bool:
    """5.11.0 (J15): does a name's box cross a boundary drawn on the inset?"""
    if edges is None or getattr(edges, "is_empty", True):
        return False
    import shapely
    try:
        return bool(edges.intersects(shapely.box(r.x0, r.y0, r.x1, r.y1)))
    except Exception:  # noqa: BLE001
        return False


ADMIN_SAME_AS_PLACE_SHARE = 0.1       # 5.22.0: an admin area this small in the frame round a town of its own name is not named again
LOCATOR_TINY_MM = 2.5                 # 5.22.0: a main-map window smaller than this on the locator is ringed so it can be found
LOCATOR_RING_MM = 2.4
INSET_HIGHLIGHTS = ("box", "fill", "corners", "none")  # 0.15.0: elements.inset_map.highlight.style; 5.25.11: none (a tour draws its own)
# 5.23.0 (cold reads of the golden jobs: the locator's names were crossed by its boundary lines on most maps): a name on the locator keeps
# this clear of every line on it and of its frame, and its halo is wide enough to break a hairline that still meets it
INSET_LABEL_CLEAR_MM = 0.35
INSET_EDGE_MM = 1.4
INSET_HALO_MM = 0.7
INSET_COLORS = ("emphasis", "danger", "warning", "label")
LOCATOR_MANY_PARTS = 40          # 5.24.3: a focus outline of more parts (an archipelago) is drawn in the frame tone


def draw_inset(inset: dict, x: float, y: float, t: dict, visible: tuple | None = None, label_pt: float = 7.0, highlight: dict | None = None,
               min_pt: float = 5.0) -> str:
    """5.24.0 (data/limits.yaml text_min_pt): `min_pt` is the sheet's own floor for text (10 pt on a slide or a social square): the
    locator's names are set a little under the map's labels and shrunk to find room, never under it."""
    """The locator. Everything is cut at the locator's own rectangle with a real clipPath (a CSS `clip-path: inset(0)` on a group clips to the
    group's own bounding box, which is no clip at all, and let the context layer spill out of the frame)."""
    w, h = inset["w"], inset["h"]
    cid = "gm-inset-clip"
    out = [f'<g class="gm-inset" role="img" aria-label="Locator map" transform="translate({sd.num(x)} {sd.num(y)})">',
           f'<defs><clipPath id="{cid}"><rect x="0" y="0" width="{sd.num(w)}" height="{sd.num(h)}"/></clipPath></defs>',
           sd.rect(0, 0, w, h, t["water"], "none", 0),
           f'<g clip-path="url(#{cid})">',
           f'<g fill="{t["land"]}" stroke="{t["frame"]}" stroke-width="0.1" fill-rule="evenodd">']
    out += [f'<path d="{d}"/>' for d in inset["paths"]]
    out.append("</g>")
    rel = inset.get("relief")
    f_land = "none" if rel else t["land"]                 # 5.25.15: the outlines go over the relief picture, unfilled
    if rel:
        import base64
        out.append(f'<image x="0" y="0" width="{sd.num(w)}" height="{sd.num(h)}" preserveAspectRatio="none" data-locator="relief" '
                   f'href="data:image/png;base64,{base64.b64encode(rel["png"]).decode("ascii")}"/>')
        out.append(f'<g fill="none" stroke="{t["frame"]}" stroke-width="0.1">' + "".join(f'<path d="{d}"/>' for d in inset["paths"]) + "</g>")
        if rel.get("coast"):
            out.append(f'<g fill="none" stroke="{t["frame"]}" stroke-width="0.18" stroke-linejoin="round" data-locator="coast">'
                       + "".join(f'<path d="{d}"/>' for d in rel["coast"]) + "</g>")
    water = inset.get("water") or []
    # 5.24.3 (run day 12, i034.13): Greece's outline in the label colour at 0.28 mm, round a few hundred islands, was a black mass that took
    # 42 percent of first attention (graders HIER-1 2 on every read); a country of many parts is outlined in the frame tone, thinner
    f_col, f_w = t["label"], 0.28
    if sum(str(d_).count("M") for d_ in inset.get("focus") or []) > LOCATOR_MANY_PARTS:
        f_col, f_w = t["frame"], 0.14
    if inset.get("focus"):                                              # the state the map lies in: same land, a stronger outline
        out.append(f'<g fill="{f_land}" stroke="{"none" if water else f_col}" stroke-width="{f_w}" stroke-linejoin="round" fill-rule="evenodd">')
        out += [f'<path d="{d}"/>' for d in inset["focus"]]
        out.append("</g>")
    if water:                                                           # 0.19.0: sounds and straits over the land, then the state's outline on top
        out.append(f'<g fill="{t["water"]}" stroke="none" fill-rule="evenodd" data-locator="water">')
        out += [f'<path d="{d}"/>' for d in water]
        out.append("</g>")
        if inset.get("focus"):
            out.append(f'<g fill="none" stroke="{f_col}" stroke-width="{f_w}" stroke-linejoin="round">')
            out += [f'<path d="{d}"/>' for d in inset["focus"]]
            out.append("</g>")
    d = inset_box_path(inset, visible or inset["main_visible"])
    box_rect = None
    if (highlight or {}).get("style") == "none":
        d = ""
    if d:
        hl = highlight or {}
        style = hl.get("style", "box") if hl.get("style", "box") in INSET_HIGHLIGHTS else "box"
        cname = hl.get("color", "emphasis") if hl.get("color", "emphasis") in INSET_COLORS else "emphasis"
        col = t["status"][cname] if cname in ("danger", "warning") else t[cname]
        if style == "fill":                                         # the window shaded, with a thin outline
            out.append(f'<path d="{d}" fill="{col}" fill-opacity="0.35" stroke="{col}" stroke-width="0.25" stroke-linejoin="miter" data-highlight="fill"/>')
        elif style == "corners":                                    # only the corners of the window, for a map whose window would hide the state
            nums_ = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
            bx0, by0, bx1, by1 = min(nums_[0::2]), min(nums_[1::2]), max(nums_[0::2]), max(nums_[1::2])
            k = max(0.8, min(bx1 - bx0, by1 - by0) * 0.3)
            cp = (f"M{sd.num(bx0)} {sd.num(by0 + k)}V{sd.num(by0)}H{sd.num(bx0 + k)}M{sd.num(bx1 - k)} {sd.num(by0)}H{sd.num(bx1)}V{sd.num(by0 + k)}"
                  f"M{sd.num(bx1)} {sd.num(by1 - k)}V{sd.num(by1)}H{sd.num(bx1 - k)}M{sd.num(bx0 + k)} {sd.num(by1)}H{sd.num(bx0)}V{sd.num(by1 - k)}")
            out.append(f'<path d="{cp}" fill="none" stroke="{col}" stroke-width="0.6" stroke-linecap="square" data-highlight="corners"/>')
        else:
            out.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="0.5" stroke-linejoin="miter"/>')
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
        if len(nums) >= 4:
            box_rect = Rect(min(nums[0::2]), min(nums[1::2]), max(nums[0::2]), max(nums[1::2]))
            if max(box_rect.w, box_rect.h) < LOCATOR_TINY_MM:
                # 5.22.0 (run day 5, item 14): a mountain's window on a locator of all Japan was a speck no one could find; a ring round it
                # (and short ticks pointing in) says where the map is
                cx_, cy_ = (box_rect.x0 + box_rect.x1) / 2, (box_rect.y0 + box_rect.y1) / 2
                rr = LOCATOR_RING_MM
                ticks = "".join(f"M{sd.num(cx_ + dx * (rr + 1.2))} {sd.num(cy_ + dy * (rr + 1.2))}L{sd.num(cx_ + dx * (rr + 0.2))} {sd.num(cy_ + dy * (rr + 0.2))}"
                                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                out.append(f'<circle cx="{sd.num(cx_)}" cy="{sd.num(cy_)}" r="{sd.num(rr)}" fill="none" stroke="{col}" stroke-width="0.45" data-highlight="ring"/>'
                           f'<path d="{ticks}" stroke="{col}" stroke-width="0.35" fill="none"/>')
                box_rect = Rect(cx_ - rr - 1.2, cy_ - rr - 1.2, cx_ + rr + 1.2, cy_ + rr + 1.2)
    lab = inset.get("label")
    lab_rect = None
    if lab:                                                             # the state name in small capitals, when it fits and misses the box
        pt = max(5.5, min_pt, label_pt - 1.0)
        # 5.23.0 (cold reads: "the inset's boundary strikes through MARICOPA COUNTY", "it runs to the inset edge"): a name that finds no
        # place clear of the lines and the frame is tried a little smaller (to 70 percent, never under 5 pt) before the line is broken under it
        tries = [(p_, _inset_spots(inset, lab, p_, w, h, box_rect)) for p_ in sorted({max(5.0, min_pt, pt * f_) for f_ in (1.0, 0.9, 0.8, 0.7)}, reverse=True)]
        pt, (ok, inside, clear, track) = next(((p_, r_) for p_, r_ in tries if any(r_[2])), None) or \
            next(((p_, r_) for p_, r_ in tries if r_[0]), tries[0])
        pick = (next((c for c, i, k in zip(ok, inside, clear, strict=True) if i and k), None)
                or next((c for c, k in zip(ok, clear, strict=True) if k), None)          # 5.14.0: clear of the lines before inside (a test map
                or next((c for c, i in zip(ok, inside, strict=True) if i), ok[0] if ok else None))    # re-grade portrait struck it through again)
        if pick:
            if _on_edges(inset.get("_edges"), pick[1]):     # 5.14.0: no clear place (a long name in a small locator): the line breaks under it
                kr = pick[1].grown(0.3)
                out.append(sd.rect(kr.x0, kr.y0, kr.x1 - kr.x0, kr.y1 - kr.y0, t["land"], "none", 0, extra='data-role="inset-knockout"'))
            out.append(sd.text(pick[0][0], pick[0][1], lab["text"], pt, t["label"], weight=500, anchor="middle", halo=t["land"], halo_w=INSET_HALO_MM, tracking=track,
                               extra=' data-role="inset-state"'))
            lab_rect = pick[1]
    taken_i = ([box_rect.grown(0.6)] if box_rect else []) + ([lab_rect.grown(0.6)] if lab_rect else [])
    if inset.get("cities") or inset.get("state_name") or inset.get("mapped_city"):
        # 5.6.0 (Q-11): a metro locator names its state (in the corner, small capitals) and one or two cities, each a dot and its name
        cpt = max(5.0, min_pt, label_pt - 1.5)
        ch = cpt * PT
        for c in inset.get("cities") or []:
            cw = tm.width_mm(c["name"], cpt, 400)
            sides = []
            for dx_, anchor in ((0.9, "start"), (-0.9, "end")):
                x0 = c["x"] + dx_ if anchor == "start" else c["x"] + dx_ - cw
                r = Rect(x0, c["y"] - ch * 0.5, x0 + cw, c["y"] + ch * 0.5)
                if r.x0 < 0.8 or r.x1 > w - 0.8 or r.y0 < 0.8 or r.y1 > h - 0.8 or any(r.hits(q) for q in taken_i):
                    continue
                sides.append((dx_, anchor, r))
            # 5.23.0 (cold reads): the side whose name no boundary line crosses, when one is
            sides.sort(key=lambda s_: _on_edges(inset.get("_edges"), s_[2].grown(INSET_LABEL_CLEAR_MM)))
            for dx_, anchor, r in sides[:1]:
                out.append(f'<circle cx="{sd.num(c["x"])}" cy="{sd.num(c["y"])}" r="0.35" fill="{t["label"]}" data-role="inset-city"/>')
                out.append(sd.text(c["x"] + dx_, c["y"] + ch * 0.35, c["name"], cpt, t["label"], anchor=anchor, halo=t["land"], halo_w=INSET_HALO_MM * 0.8,
                                   extra=' data-role="inset-city-name"'))
                taken_i.append(r.grown(0.4))
        mc = inset.get("mapped_city")
        if mc and box_rect is not None:                  # 5.11.0 (J15): the mapped city, named beside its box
            cw = tm.width_mm(mc, cpt, 600)
            for x0, yb in ((box_rect.x1 + 0.9, (box_rect.y0 + box_rect.y1) / 2 + ch * 0.35), (box_rect.x0 - 0.9 - cw, (box_rect.y0 + box_rect.y1) / 2 + ch * 0.35),
                           ((box_rect.x0 + box_rect.x1 - cw) / 2, box_rect.y0 - 0.8), ((box_rect.x0 + box_rect.x1 - cw) / 2, box_rect.y1 + ch + 0.6)):
                r = Rect(x0, yb - ch * 0.85, x0 + cw, yb + ch * 0.2)
                if r.x0 < 0.8 or r.x1 > w - 0.8 or r.y0 < 0.8 or r.y1 > h - 0.8 or any(r.hits(q) for q in taken_i[1:]):
                    continue
                out.append(sd.text(x0, yb, mc, cpt, t["label"], weight=600, halo=t["land"], halo_w=INSET_HALO_MM * 0.8, extra=' data-role="inset-mapped-city"'))
                taken_i.append(r.grown(0.4))
                break
        sn = inset.get("state_name")
        if sn:
            sp = max(5.0, min_pt, label_pt - 1.5)
            tr_ = sp * PT * 0.12
            txt = mp.upper_name(sn)
            sw = tm.width_mm(txt, sp, 500) + tr_ * max(len(txt) - 1, 0)
            # 5.23.0 (cold reads of the golden jobs: "the inset's state boundary strikes through ARIZONA"): the state's name takes the first
            # corner no boundary line crosses, then the first free one with the line broken under it, never a corner across a line
            cand_ = []
            for x0, ybase in ((1.2, 1.2 + sp * PT * 0.8), (w - 1.2 - sw, 1.2 + sp * PT * 0.8), (1.2, h - 1.4), (w - 1.2 - sw, h - 1.4)):
                r = Rect(x0, ybase - sp * PT * 0.8, x0 + sw, ybase + sp * PT * 0.2)
                if any(r.hits(q) for q in taken_i):
                    continue
                cand_.append((not _on_edges(inset.get("_edges"), r.grown(INSET_LABEL_CLEAR_MM)), x0, ybase, r))
            if cand_:
                clear_, x0, ybase, r = next((c for c in cand_ if c[0]), cand_[0])
                if not clear_:
                    kr = r.grown(0.3)
                    out.append(sd.rect(kr.x0, kr.y0, kr.x1 - kr.x0, kr.y1 - kr.y0, t["land"], "none", 0, extra='data-role="inset-knockout"'))
                out.append(sd.text(x0, ybase, txt, sp, t["label"], weight=500, halo=t["land"], halo_w=INSET_HALO_MM, tracking=tr_,
                                   extra=' data-role="inset-state-name"'))
    out.append("</g>")
    out.append(sd.rect(0, 0, w, h, "none", t["legend_frame"], 0.25))      # the frame is drawn last, over any edge of the context layer
    out.append("</g>")
    return "".join(out)


# ---------------------------------------------------------------------------------------------------------------- title, footer
TITLE_MAX_FRAC = 0.5          # the in-map title box is at most this share of the map's width (elements.title.max_width_pct sets it, 0.19.0)
NAMED_BOLD_MAX_SHARE = 1 / 3      # 3.4.0: message-named labels are bold only when they are fewer than this share of the layer's labels
TITLE_GAP_MM = 2.0            # 3.4.0: the gap kept between the title box and the legend when the subtitle wraps beside it
TITLE_MAX_FRAC_WIDE = 0.62    # 3.4.0: on a map frame at least WIDE_ASPECT wide (a 16:9 slide), so a title of the 45-character target stays on one line
WIDE_ASPECT = 1.5
TITLE_PAD_MM = 0.5
TITLE_SCALE_IN_MAP = 0.75     # the in-map title is set at this share of the template's title size (it sits on the map, not above it)
TITLE_FLOOR_PT = 11.0
TAGLINE_SLANT_DEG = 12.0      # elements.title.tagline is set as a slanted (oblique) line: Inter has no italic face
LOGO_SCALE_IN_MAP = 0.5       # the in-map logo is this share of the template's logo height
FRAME_LABEL_SCALE = 1.6       # an atlas-by-time page's period (elements.title.frame_label) is this many times the subtitle size (M15)
LOGO_PAD_MM = 0.0


TITLE_ONE_LINE_FRAC = 0.74    # 4.2.0: a title that would wrap may take this share of the map's width to stay on one line


@_role("title")
def title_box(plan: mp.Plan, fonts: dict, map_rect: Rect, findings: list, text_cap_w: float | None = None, one_line: bool = True) -> dict | None:
    """The title (and subtitle) as a box for the map's upper-left corner: wrapped lines, their size and the box's width and height."""
    el = (plan.spec.get("elements") or {}).get("title") or {}
    if el.get("on") is False:
        return None
    text = text_lint.title_text(plan.spec)                # 0.21.0: supplied text as written, else the message's first sentence tidied (map text §10)
    sub = el.get("subtitle")
    if isinstance(sub, dict):                       # 5.25.14 (run 21, item 63): {text: ...} written for the subtitle is read as its words
        sub = sub.get("text") or ""
    frac = TITLE_MAX_FRAC
    if map_rect.w / max(map_rect.h, 1e-6) >= WIDE_ASPECT:  # 3.4.0: on a wide sheet half the width wrapped a 44-character title
        frac = TITLE_MAX_FRAC_WIDE
    if el.get("max_width_pct") is not None:              # 0.19.0: a wider box keeps a long title on one line
        frac = max(0.2, min(0.9, float(el["max_width_pct"]) / 100.0))
    maxw = map_rect.w * frac - 2 * TITLE_PAD_MM
    size = round(float(fonts["title"]) * TITLE_SCALE_IN_MAP * float(el.get("scale") or 1.0), 1)      # 1.4.0: elements.title.scale
    lines, cut = wrap_lines(text, maxw, size, 700, 3)
    widened = False
    # under a style pack's own typeface the width is an estimate (its optical size is not instanced): the wider box is for the brand's face only
    if one_line and len(lines) > 1 and el.get("max_width_pct") is None and text_cap_w is None and tm.face_for("title") is None:
        # 4.2.0: on a square sheet half the width wrapped a 28-character title ("A Tempe Tower's View Over the Roofs"). A title that
        # fits on one line in a wider box takes it; the legend's corner is kept by the wrap beside the legend (the caller), when one is there
        wide = map_rect.w * TITLE_ONE_LINE_FRAC - 2 * TITLE_PAD_MM
        l1, c1 = wrap_lines(text, wide, size, 700, 1)
        if len(l1) == 1 and not c1:
            lines, cut, maxw, widened = l1, False, wide, True
    while cut and size > TITLE_FLOOR_PT:
        size -= 1.0
        lines, cut = wrap_lines(text, maxw, size, 700, 3)
    if cut:
        findings.append(f("MAP-SPEC-005", "WARN", "the title is too long for the template and was shortened"))
    sp = float(fonts["subtitle"])
    if text_cap_w is not None:                            # 3.4.0: the box kept to the room beside the legend; the title lines too
        maxw = min(maxw, text_cap_w - 2 * TITLE_PAD_MM)
        lines, cut = wrap_lines(text, maxw, size, 700, 3)
        if cut:
            return None
    sl = wrap_lines(sub, maxw, sp, 400, 3 if text_cap_w is not None else 2)[0] if sub else []
    tag = el.get("tagline")
    tl = wrap_lines(str(tag), maxw, sp, 400, 1)[0] if tag else []
    lean = sp * PT * 0.75 * math.tan(math.radians(TAGLINE_SLANT_DEG))      # the slant pushes the top of the letters right
    fl = str(el["frame_label"]) if el.get("frame_label") else None          # an atlas-by-time page's period, large (M15)
    fpt = round(sp * FRAME_LABEL_SCALE, 1)
    fl_w = max(tm.width_mm(fl, fpt, 700, tnum=True), tm.width_mm(str(el.get("frame_label_reserve") or ""), fpt, 700, tnum=True)) if fl else 0.0
    w = max([tm.width_mm(ln, size, 700) for ln in lines] + [tm.width_mm(ln, sp, 400) for ln in sl] + [tm.width_mm(ln, sp, 400) + lean for ln in tl] + [fl_w]) + 2 * TITLE_PAD_MM
    h = len(lines) * size * PT * 1.15 + (len(sl) + len(tl)) * sp * PT * 1.3 + 2 * TITLE_PAD_MM + (size * PT * 0.1) + (fpt * PT * 1.35 if fl else 0.0)
    box = str(el.get("box") or "plain")                  # 1.4.0 (R2-ORN): elements.title.box
    pad = 0.0
    if box == "cartouche":
        import ornaments
        pad = ornaments.CARTOUCHE_PAD_MM
        w, h = w + 2 * pad, h + 2 * pad
    elif box == "title-block":
        import ornaments
        w, h = ornaments.title_block_size(text, min(size, 13.0))
        size = min(size, 13.0)
    # 5.11.0 (J18, eval STYLE-4): over a picture (imagery, a raster) the default halo is the crisp one: the glow read as a haze over the photo
    over_picture = any(getattr(l, "role", None) == "raster" and (getattr(l, "entry", None) or {}).get("id", "").find("imagery") >= 0
                       for l in getattr(plan, "layers", []) or [])
    # 5.25.7 (run 16, issue 47-10): over saturated category fills (districts in seven or nine hues) the wide glow read as a pale smudge
    # across the data; the crisp halo is the default there too
    over_categories = any(getattr(l, "kind", None) == "polygon" and getattr(getattr(l, "cls", None), "kind", None) == "categorical"
                          and getattr(l, "role", None) != "context" for l in getattr(plan, "layers", []) or [])
    halo = str(el.get("halo") or ("thin" if getattr(plan, "look", "auto") == "classic" else "crisp" if over_picture or over_categories else "glow"))     # 1.13.0: elements.title.halo
    if halo not in TITLE_HALOS:
        findings.append(f("MAP-SPEC-005", "WARN", f"elements.title.halo '{halo}' is not one of {', '.join(TITLE_HALOS)}; glow is used"))
        halo = "glow"
    return {"text": text, "lines": lines, "size": size, "sub": sl, "tag": tl, "sub_pt": sp, "w": w, "h": h, "frame": fl, "frame_pt": fpt, "box": box, "pad": pad,
            "halo": halo, "widened": widened, "sub_italic": subtitle_italic(el)}


def subtitle_italic(el: dict) -> bool:
    """5.11.0 (J19): elements.title.subtitle_style: italic draws the subtitle slanted (the challenge line under a title)."""
    return str(el.get("subtitle_style") or "").lower() == "italic"


TITLE_HALOS = ("glow", "crisp", "thin", "none")
TITLE_HALO_CRISP = 0.18       # 1.13.0: the crisp halo's full stroke width as a share of the text's size (about 0.09 em shows outside the letters)
TITLE_HALO_GLOW = ((0.62, 0.28), (0.40, 0.5))   # the glow: two wider passes (full stroke width as a share of the text's size, opacity), so
                                                # the cloud of page colour under the letters fades out into the map instead of ending at an edge
TITLE_HALO_MIN_MM = 0.35


def title_halo(style: str, size_pt: float, thin_w: float) -> tuple[float, list | None]:
    """(crisp halo width, glow) in mm for one line of the in-map title block. glow (the default): the crisp halo and a wide see-through one under
    it, so the title, subtitle and tagline read where they lie over lines and class edges; crisp: the crisp halo alone; thin: the 0.17 to 1.12
    halo (the classic look); none: no halo."""
    if style == "none":
        return 0.0, None
    if style == "thin":
        return thin_w, None
    mm = size_pt * PT
    crisp = max(TITLE_HALO_MIN_MM, mm * TITLE_HALO_CRISP)
    if style == "crisp":
        return crisp, None
    return crisp, [(max(crisp * (3 - k), mm * w), op) for k, (w, op) in enumerate(TITLE_HALO_GLOW)]


@_role("title")
def draw_title_box(b: dict, x: float, y: float, t: dict, cells: list | None = None) -> str:
    if b.get("box") == "title-block":                    # 1.4.0 (R2-ORN): an engineering drawing block
        import ornaments
        return ornaments.title_block(x, y, b["w"], b["h"], b["text"], b["size"], cells or [], t)
    pre = ""
    if b.get("box") == "cartouche":                      # 1.4.0 (R2-ORN): an ornamental frame round the title (corners keep their size)
        import ornaments
        pre = ornaments.cartouche(x, y, b["w"], b["h"], t)
        x, y = x + b["pad"], y + b["pad"]
    style = b.get("halo") or "glow"
    out = ['<g class="gm-title">' + pre]                  # no panel behind it: the text carries a halo (1.13.0: a soft glow) so it reads over the map
    ty = y + TITLE_PAD_MM + b["size"] * PT * 0.85
    hw, gl = title_halo(style, b["size"], max(0.5, b["size"] * PT * 0.12))
    for i, ln in enumerate(b["lines"]):
        out.append(sd.text(x + TITLE_PAD_MM, ty, ln, b["size"], t["label"], weight=700, halo=t["label_halo"], halo_w=hw, glow=gl,
                           extra=' id="gm-title-text"' if i == 0 else ""))
        ty += b["size"] * PT * 1.15
    sy = ty - b["size"] * PT * 1.15 + b["sub_pt"] * PT * 1.3
    hw, gl = title_halo(style, b["sub_pt"], 0.5)
    for ln in b["sub"]:
        out.append(sd.text(x + TITLE_PAD_MM, sy, ln, b["sub_pt"], t["label"], weight=400, halo=t["label_halo"], halo_w=hw, glow=gl,
                           slant=TAGLINE_SLANT_DEG if b.get("sub_italic") else 0.0))
        sy += b["sub_pt"] * PT * 1.3
    for ln in b.get("tag") or []:
        out.append(sd.text(x + TITLE_PAD_MM, sy, ln, b["sub_pt"], t["label"], weight=400, halo=t["label_halo"], halo_w=hw, glow=gl, slant=TAGLINE_SLANT_DEG,
                           extra=' data-role="tagline"'))
        sy += b["sub_pt"] * PT * 1.3
    if b.get("frame"):                                     # the period of an atlas-by-time page (M15)
        fy = sy - b["sub_pt"] * PT * 1.3 + b["frame_pt"] * PT * 1.25
        hw, gl = title_halo(style, b["frame_pt"], 0.6)
        out.append(sd.text(x + TITLE_PAD_MM, fy, b["frame"], b["frame_pt"], t["label"], weight=700, halo=t["label_halo"], halo_w=hw, glow=gl, num_cls=True,
                           extra=' data-role="frame-label"'))
    out.append("</g>")
    return "".join(out)


@_role("title")
def draw_title(plan: mp.Plan, tpl: dict, fonts: dict, findings: list) -> tuple[str, str]:
    t = plan.tokens
    spec = plan.spec
    el = (spec.get("elements") or {}).get("title") or {}
    if el.get("on") is False:
        return "", ""
    text = text_lint.title_text(spec)
    sub = el.get("subtitle")
    r = lo.rect_of(tpl["title"])
    size = float(fonts["title"])
    floor = 12.0
    lines, cut = wrap_lines(text, r.w, size, 700, 2)
    while cut and size > floor:
        size -= 1.0
        lines, cut = wrap_lines(text, r.w, size, 700, 2)
    if cut:
        findings.append(f("MAP-SPEC-005", "WARN", "the title is too long for the template and was shortened"))
    out = ['<g class="gm-title">']
    y = r.y0 + size * PT * 0.95
    bottom = y
    for ln in lines:
        out.append(sd.text(r.x0, y, ln, size, t["label"], weight=700, extra=' id="gm-title-text"' if ln == lines[0] else ""))
        bottom = y + size * PT * 0.25
        y += size * PT * 1.15
    if sub:
        sp = float(fonts["subtitle"])
        sl, _ = wrap_lines(sub, r.w, sp, 400, 1)
        sy = y - size * PT * 1.15 + size * PT * 0.25 + sp * PT * 1.15
        out.append(sd.text(r.x0, sy, sl[0], sp, t["label"], weight=400, slant=TAGLINE_SLANT_DEG if subtitle_italic(el) else 0.0))
        bottom = sy + sp * PT * 0.25
        y = sy + size * PT * 1.15 - size * PT * 0.25 - sp * PT * 1.15 + sp * PT * 1.3
    if el.get("tagline"):
        sp = float(fonts["subtitle"])
        tl, _ = wrap_lines(str(el["tagline"]), r.w, sp, 400, 1)
        ty = (bottom if sub else y - size * PT * 1.15 + size * PT * 0.25) + sp * PT * 1.15
        out.append(sd.text(r.x0, ty, tl[0], sp, t["label"], weight=400, slant=TAGLINE_SLANT_DEG, extra=' data-role="tagline"'))
        bottom = ty + sp * PT * 0.25
    if el.get("frame_label"):                             # an atlas-by-time page's period, at the right of the title band (M15)
        fpt = float(fonts["subtitle"]) * FRAME_LABEL_SCALE
        out.append(sd.text(r.x1, r.y0 + fpt * PT * 0.95, str(el["frame_label"]), fpt, t["label"], weight=700, anchor="end", num_cls=True,
                           extra=' data-role="frame-label"'))
    if bottom > r.y1 + 0.5:
        findings.append(f("MAP-SPEC-005", "WARN", "title and subtitle are taller than the template's title band"))
    out.append("</g>")
    return "".join(out), text


def _legend_rank(l) -> float:
    """5.25.6: a layer's `legend.rank` (lower first), 0 when not given; ties keep the drawing order."""
    try:
        return float(((getattr(l, "spec", None) or {}).get("legend") or {}).get("rank") or 0)
    except (TypeError, ValueError):
        return 0.0


PAGE_PROJECTION = "Web Mercator"          # what a web page's interactive map is drawn in, whatever the print map's projection


def small_print(plan: mp.Plan, els: dict | None = None, medium: str = "print") -> list[str]:
    """The small print under the source lines, in the print footer's order: the projection note (elements.crs_note), the disclaimer
    (elements.disclaimer) and the brand's trademark line (elements.trademark_line). 5.24.0 (spec one-contract W6; audit PAR-07): these
    lines were composed in the print footer and again in the QGIS layout, and the web page kept the trademark line only, so a disclaimer
    ("Planning use only; not a survey.") never reached a page. One list for the print footer, the page's Notes and the QGIS layout.
    `medium: page` words the projection note for a page: its interactive map is in Web Mercator, and it says so beside the print map's
    projection (a page that claimed the print projection would be wrong)."""
    els = els if els is not None else (plan.spec.get("elements") or {})
    lines: list[str] = []
    if (els.get("crs_note") or {}).get("on", False):
        name = plan.crs_info["name"]
        lines.append(f"Projection: {PAGE_PROJECTION} on this page; {name} on the print map." if medium == "page" else f"Projection: {name}.")
    disc = els.get("disclaimer") or {}
    if disc.get("on") and disc.get("text"):
        lines.append(str(disc["text"]))
    tm_line = plan.pack["pack"].get("trademark_line")
    if tm_line and (els.get("trademark_line") or {}).get("on", "auto") in ("auto", True):
        lines.append(tm_line)
    return lines


def date_stamp_text(plan: mp.Plan, els: dict | None = None) -> str | None:
    """The date stamp's line ("Map produced December 9, 2026" in the map's locale, or elements.date_stamp.text), None when the stamp is
    off. 5.24.0 (audit PAR-20): the sentence was written out five times (twice here, in the page, the QGIS layout and the sheet)."""
    els = els if els is not None else (plan.spec.get("elements") or {})
    ds = els.get("date_stamp") or {}
    if not ds.get("on", True):
        return None
    return ds.get("text") if ds.get("text") not in (None, "auto") else f"Map produced {gl.plan_date_text(plan, today())}"


def draw_footer(plan: mp.Plan, tpl: dict, fonts: dict, info: dict, findings: list, conf: list, logo_in_map: bool = False) -> tuple[str, dict]:
    t = plan.tokens
    spec = plan.spec
    els = spec.get("elements") or {}
    r = lo.rect_of(tpl["footer"])
    npt = float(fonts["note"])
    min_pt = 6.0 if tpl["kind"] == "print" else 10.0
    logo_h = float(tpl.get("logo_height_mm", 10))
    logo_on = (els.get("logo") or {}).get("on", True)
    logo_svg, logo_w = ("", 0.0)
    if logo_on and not logo_in_map:
        logo_svg, logo_w = logo_markup(plan, t["background"], 0, 0, logo_h)
    ds0 = els.get("date_stamp") or {}
    date_txt = date_stamp_text(plan, dict(els, date_stamp=dict(ds0, on=True)))      # its width is measured whether or not it is drawn
    classic = getattr(plan, "look", "classic") == "classic"
    # 0.19.0: the date stamp's width is kept free in every case (0.18 kept it only with the logo in the map, so with the logo in the footer a long
    # source note ran under the date); classic keeps the 0.16 arithmetic
    date_w = tm.width_mm(date_txt, npt, 400, tnum=True) if ds0.get("on", True) and (logo_in_map or not classic) else 0.0
    right_w = max(logo_w, date_w, 0) + 2.0
    left_w = r.w - right_w - 6.0
    # 1.1.3: the logos a provider's terms require beside its credit (OpenWeather's free plan), at their height, before the source note
    import credits
    import provider_logos as plg
    plogos, pprobs = plg.for_plan(plan)
    for pr_ in pprobs:
        findings.append(f("MAP-LIC-015", "BLOCK", f"a provider's terms require its logo beside its credit and it cannot be drawn: {pr_}"))
    plogo_h = {fn: lg["height_px"] * plg.PX_TO_MM for fn, lg in ((lg["file"], lg) for _, lg in plogos)}
    plogo_w = sum(plogo_h[lg["file"]] * lg["aspect"] for _, lg in plogos) + 1.2 * len(plogos)
    if plogos:
        left_w -= plogo_w
    lines: list[str] = []
    sn = els.get("source_note") or {}
    style = str(sn.get("style") or ("detailed" if classic or tpl.get("kind") == "print" else "consolidated"))
    lines_before = None
    n_detailed = 0
    if sn.get("on", True) and style == "consolidated":
        lines.append(credits.consolidated(plan, str(sn.get("label", "Sources")))[0])
        lines_before = sum(len(tm.wrap(ln, left_w, npt, 400)) for ln in credits.detailed(plan))
    elif sn.get("on", True):
        lines += credits.detailed(plan)
        n_detailed = len(lines)                   # 5.11.0 (J11): the detailed lines, replaced by one short consolidated line if they will not fit
    else:                                         # the credits a licence requires stay when the source note is turned off (MAP-LIC-010)
        if not str(sn.get("reason") or "").strip():               # 0.15.0: turning the source note off needs a stated reason
            findings.append(f("MAP-LIC-011", "BLOCK", "the source note is how a reader checks the map's data; it is turned off with no reason. "
                                                      "Turn it back on, or give elements.source_note.reason (recorded in the report)"))
        import provenance
        kept = [x.rstrip(".") + "." for x in credits.asked(credits.rows(plan))] + provenance.api_notice_lines(plan)
        if kept:
            lines += kept
            findings.append(f("MAP-LIC-010", "INFO", f"the source note is off; {len(kept)} credit line(s) the data's or basemap's terms require are still printed"))
    lines += small_print(plan, els)              # 5.24.0 (audit PAR-07): the projection note, the disclaimer and the trademark line, one list
    # fit the notes: wrap, shrink to the floor, then report
    npt0 = npt

    def _fit(lines_, npt_):
        while True:
            wrapped_ = []
            for ln in lines_:
                wrapped_ += tm.wrap(ln, left_w, npt_, 400)
            need_ = len(wrapped_) * tm.line_height_mm(npt_)
            if need_ <= r.h + 0.2 or npt_ <= min_pt:
                return wrapped_, need_, npt_
            npt_ = round(npt_ - 0.5, 2)
    wrapped, need, npt = _fit(lines, npt)
    if need > r.h + 0.2 and (lines_before is not None or n_detailed):
        # 5.11.0 (J11): before blocking, the credits in their short forms (NAIP's publisher line is over 100 characters)
        n_src = n_detailed or 1
        if credits.has_short_forms(plan) or n_src > 1:
            short_line, _ = credits.consolidated(plan, str(sn.get("label", "Sources")), short=True)
            w2, n2, p2 = _fit([short_line] + lines[n_src:], npt0)
            if n2 < need:
                lines = [short_line] + lines[n_src:]
                wrapped, need, npt = w2, n2, p2
                findings.append(f("MAP-SPEC-005", "INFO", "the credits were printed as one line in their short forms (the library entries' "
                                                          "source.short and license.attribution_short) so the footer fits"))
                info["footer_short_credits"] = True
    if need > r.h + 0.2 and (lines_before is not None or n_detailed):
        # 5.21.5 (run day 3 TODO, item 8): a 16:9 map of one layer needed 9 mm for the ground's, OpenStreetMap's, Natural Earth's and
        # GeoNames' credits where 5 mm is allowed; the barest line (each organization once, products left out where no wording is required)
        # comes before the block
        n_src = 1 if info.get("footer_short_credits") else (n_detailed or 1)
        bare_line, _ = credits.consolidated(plan, str(sn.get("label", "Sources")), bare=True)
        w3, n3, p3 = _fit([bare_line] + lines[n_src:], npt0)
        if n3 < need:
            lines = [bare_line] + lines[n_src:]
            wrapped, need, npt = w3, n3, p3
            findings.append(f("MAP-SPEC-005", "INFO", "the credits were printed as one line, each organization once without its products, so the "
                                                      "footer fits; the full credits are in the provenance record"))
            info["footer_short_credits"] = "bare"
    if need > r.h + 0.2:
        findings.append(f("MAP-SPEC-005", "BLOCK", f"the footer notes need {need:.0f} mm but the template allows {r.h:.0f} mm at the minimum text size; shorten the notes or use a larger template"))
    out = ['<g class="gm-footer">']
    y = r.y0 + npt * PT * 0.95
    lx_ = r.x0
    for _, plogo in plogos:                          # each logo at its height, its foot on the first line's baseline
        h_ = plogo_h[plogo["file"]]
        out.append(f'<g class="gm-provider-logo">{plg.print_svg(plogo, lx_, y + npt * PT * 0.2 - h_, h_, t["label"])}</g>')
        lx_ += h_ * plogo["aspect"] + 1.2
    tx_ = r.x0 + (plogo_w if plogos else 0.0)
    for ln in wrapped:
        out.append(sd.text(tx_, y, ln, npt, t["label"]))
        y += tm.line_height_mm(npt)
    # right block: logo then date stamp
    ry = r.y0
    if logo_svg:
        lx = r.x1 - logo_w
        logo_svg2, _ = logo_markup(plan, t["background"], lx, ry, logo_h)
        out.append(logo_svg2)
        ry += logo_h + 1.5
    ds = els.get("date_stamp") or {}
    aso = None
    if ds.get("on", True):
        txt = date_stamp_text(plan, els)
        out.append(sd.text(r.x1, ry + npt * PT * 0.95, txt, npt, t["label"], anchor="end", num_cls=True))
        aso, aso_fs = mex.data_as_of_text(plan, ds)             # 0.15.0: "Data as of" under the date when the data changes over time
        findings += aso_fs
        if aso:
            out.append(sd.text(r.x1, ry + npt * PT * 0.95 + tm.line_height_mm(npt), aso, npt, t["label"], anchor="end", num_cls=True))
    elif mex.time_sensitive_layers(plan):
        findings.append(f("MAP-CART-028", "WARN", "the date stamp is off but the map has layers that change over time; turn it on so the map says how current it is"))
    out.append("</g>")
    right_h = (logo_h + 1.5 if logo_svg else 0.0) + (npt * PT * 1.25 if ds.get("on", True) else 0.0) + (tm.line_height_mm(npt) if aso else 0.0)
    # 5.24.0 (audit PAR-09): "text" is the notes as printed, before wrapping: the page's About tab says "credited on the printed map" only
    # of what is in it, and the parity check reads it
    return "".join(out), {"note_pt": npt, "lines": len(wrapped), "text": list(lines), "logo": bool(logo_svg) or (logo_on and logo_in_map),
                          **({"provider_logos": [lg["file"] for _, lg in plogos]} if plogos else {}),
                          **({"source_note_style": style, "source_lines_before": lines_before,
                              "source_lines_after": sum(len(tm.wrap(ln, left_w, npt, 400)) for ln in lines[:1])} if lines_before is not None else {}),
                          "need_mm": round(max(need, right_h), 2),
                          "name_entries": [str(e.get("id")) for e in getattr(plan, "_name_entries", None) or [] if isinstance(e, dict) and e.get("id")],
                          **({"source_note_off": str(sn.get("reason"))[:200]} if not sn.get("on", True) else {}),
                          **({"data_as_of": aso} if aso else {})}


def alt_text(plan: mp.Plan, title: str, blocks: list[dict], info: dict) -> str:
    bits = [f"Map: {title or plan.spec['message']}."]
    bits.append(plan.spec["message"].strip())
    for l in plan.layers:
        if l.role == "context":
            continue
        lb = l.legend_block or {}
        if l.kind == "raster" and lb.get("kind") == "ramp" and lb.get("items"):
            bits.append(f"{l.title}: a continuous shading from {lb['items'][0]['label']} to {lb['items'][-1]['label']}.")
            continue
        if l.kind == "raster" and lb.get("kind") in ("classes", "categories") and lb.get("items"):
            bits.append(f"{l.title}: {len(lb['items'])} {'classes' if lb['kind'] == 'classes' else 'categories'}, {', '.join(i['label'] for i in lb['items'][:6])}.")
            continue
        if l.role == "contour":
            bits.append(f"Contour lines every {l.symbol.get('interval', 0):g} m.")
            continue
        if l.cls is not None and l.cls.kind == "bivariate":            # M15
            import bivariate
            bits.append(bivariate.summary(l))
        elif l.cls is not None and l.cls.kind == "numeric":
            bits.append(f"{l.title}: {l.cls.k} classes from {l.cls.labels[0].lower()} to {l.cls.labels[-1].lower()}.")
        elif l.cls is not None:
            bits.append(f"{l.title}: categories {', '.join(l.cls.labels[:6])}.")
        else:
            bits.append(f"{l.title} ({l.role}).")
    if any(b.get("kind") == "hillshade" for b in plan.basemap):
        bits.append("Shaded relief under the map.")
    bits.append(f"Scale about {info['ratio']}." if info.get("scale_denominator") else "")
    return " ".join(b for b in bits if b)


def fit_meta(plan) -> str:
    """5.15.0 (R6): the fit's own measure of the elements over the map's focus, as the sheet's metadata: one definition of the 5% rule, read by
    the evaluator (M-09) and the job's review line, so a full-frame raster is not judged on a pixel mask of the whole frame."""
    fr = getattr(plan, "fit_record", None)
    if not fr:
        return ""
    return (f'<geo:fit cover="{float(fr.get("cover_after") or 0.0):g}" limit="{float(fr.get("cover_limit_pct") or 0.0):g}" '
            f'basis="{sd.esc(str(fr.get("focus_basis") or "data"))}" mode="{sd.esc(str(fr.get("mode") or ""))}"/>')


def assemble(plan: mp.Plan, W: float, H: float, body: str, frame: lo.Frame | None, map_rect: Rect | None, title: str, alt: str, has_basemap: bool) -> str:
    manifest = plan.manifest
    acc = bl.accreditation_props(manifest, plan.brand)
    house = manifest["house_brand"]
    created = today().isoformat()
    meta = (f'<metadata><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:geo="https://acropolisdocs.com/ns/geo-mapping#">'
            f'<rdf:Description rdf:about="">'
            f'<dc:title>{sd.esc(title or plan.spec["id"])}</dc:title><dc:creator>{sd.esc(plan.brand_name)}</dc:creator><dc:publisher>{sd.esc(plan.brand_name)}</dc:publisher>'
            f'<dc:date>{created}</dc:date><dc:description>{sd.esc(plan.spec["message"])}</dc:description><dc:format>image/svg+xml</dc:format>'
            f'<geo:accreditation>{sd.esc(acc["house"])}</geo:accreditation><geo:accreditation_url>{sd.esc(acc["house_url"])}</geo:accreditation_url>'
            f'<geo:generator>{sd.esc(acc["plugin"])} {sd.esc(acc["plugin_version"])}</geo:generator><geo:brand_pack>{sd.esc(acc["brand_pack"])}</geo:brand_pack>'
            f'<geo:crs>{sd.esc(plan.crs)}</geo:crs><geo:template>{sd.esc(plan.tpl_name)}</geo:template>'
            + fit_meta(plan) +
            '</rdf:Description></rdf:RDF></metadata>')
    st = getattr(plan, "style", None)
    if st is not None and st.fonts != "brand":       # 1.4.0 (R2-PACK): the pack's faces, subset to the glyphs this sheet draws
        import map_style
        style = map_style.font_css(st, map_style.text_chars(body)) + ".gm-num{font-variant-numeric:tabular-nums;font-feature-settings:'tnum' 1;}"
    else:
        style = (bl.inter_font_face_css() +
                 ".gm-t{font-family:Inter,sans-serif;font-kerning:normal;}.gm-num{font-variant-numeric:tabular-nums;font-feature-settings:'tnum' 1;}")
    root = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {sd.num(W)} {sd.num(H)}" width="{sd.num(W)}mm" height="{sd.num(H)}mm" '
            f'lang="en" role="img" aria-labelledby="gm-title gm-desc" data-accreditation="{sd.esc(house)}" '
            f'data-map-brand="{sd.esc(plan.brand)}" data-map-edition="{sd.esc(manifest["plugin_name"])}" data-map-id="{sd.esc(plan.spec["id"])}"'
            f' data-map-style-pack="{sd.esc(st.id if st is not None else "default")}">')
    return (root + f'<title id="gm-title">{sd.esc(title or plan.spec["id"])}</title><desc id="gm-desc">{sd.esc(alt)}</desc>' + meta +
            f'<defs><style>{style}</style>'
            + (f'<clipPath id="gm-clip"><rect x="{sd.num(map_rect.x0)}" y="{sd.num(map_rect.y0)}" width="{sd.num(map_rect.w)}" height="{sd.num(map_rect.h)}"/></clipPath>' if map_rect is not None else "")
            + '</defs>' + body + "</svg>")


def assemble_page(plan: mp.Plan, W: float, H: float, body: str, title: str, alt: str) -> str:
    """A page that is not the map (the Data & Methods appendix): same root, fonts, stamps and hidden metadata."""
    return assemble(plan, W, H, body, None, None, title, alt, False)
