#!/usr/bin/env python3
"""lod: a level-of-detail pyramid for a large polygon layer on a web page (1.6.0, R4-BLD), and for a dense line network (5.14.0, C8).

At the top zoom a page carries every footprint. Below it, each zoom gets its own source layer `<id>_lod<z>`:
  - footprints closer than the merge gap (merge_gap_m, or half a pixel of that zoom when that is wider) whose heights fall in the same band
    (height_band_m) and that share a class colour are dissolved into blocks;
  - each block is simplified at half a pixel of that zoom, and a block smaller than one square pixel is dropped at that zoom only;
  - a block's height is the band's highest footprint (`lod_height: max`) or the area-weighted mean (`mean`); its base is the lowest base.
Each zoom reports the share of the footprint area its blocks keep (MAP-WEB-018 extended: under 98 percent is a WARN).

Zooms are MapLibre zooms (512-pixel tiles); the page numbers them one higher.
"""
from __future__ import annotations

import math
import geom as gk
import limits

R = 6378137.0
KEEP_AREA_MIN = 0.98
DEFAULTS = {"lod": "auto", "merge_gap_m": 1.0, "height_band_m": 3.0, "lod_height": "max", "min_zoom": "auto"}
TOP_ZOOM_MAX = 15                  # MapLibre zoom 15 is page zoom 16: the top zoom never goes past it


def config(ex: dict | None) -> dict:
    c = dict(DEFAULTS)
    c.update({k: v for k, v in (ex or {}).items() if k in DEFAULTS})
    if str(c["lod"]).lower() in ("off", "false", "none"):
        c["lod"] = "off"
    return c


def px_3857(z: int) -> float:
    """The size of one pixel at MapLibre zoom z, in Web Mercator units."""
    return 2 * math.pi * R / (512 * 2 ** z)


RASTER_MIN = 50000      # 5.25.14: a class of this many footprints is closed on a grid of half a page pixel, not by polygon unions


def _raster_closing(geoms, px: float, gap: float, cell_share: float = 0.5):
    """5.25.14 (run 21, item 61): the blocks of a very large class (393,562 Lusaka footprints) at one zoom: the footprints burnt into a grid
    of half a page pixel, closed over the merge gap (a disc), and traced back to polygons. A block is drawn at page resolution anyway, so the
    grid loses nothing a reader sees; the polygon unions took over 30 minutes for 14 zooms. None when the grid would be too large or
    rasterio and scipy are missing (the polygon route is used)."""
    import numpy as np
    import shapely
    try:
        from rasterio import features
        from rasterio.transform import from_origin
        from scipy import ndimage
    except ImportError:
        return None
    cell = px * cell_share
    x0, y0, x1, y1 = gk.box_of(geoms)
    r = max(1, int(math.ceil(gap / 2 / cell)))
    pad = (r + 2) * cell
    w, h = int(math.ceil((x1 - x0 + 2 * pad) / cell)), int(math.ceil((y1 - y0 + 2 * pad) / cell))
    if w * h > 64_000_000:
        return None
    tf = from_origin(x0 - pad, y1 + pad, cell, cell)
    grid = features.rasterize(((gm, 1) for gm in geoms), out_shape=(h, w), transform=tf, fill=0, dtype="uint8", all_touched=True)
    yy, xx = np.ogrid[-r:r + 1, -r:r + 1]
    grid = ndimage.binary_closing(grid.astype(bool), structure=(xx * xx + yy * yy) <= r * r).astype("uint8")
    polys = [shapely.geometry.shape(gj) for gj, v in features.shapes(grid, mask=grid.astype(bool), transform=tf, connectivity=8) if v == 1]
    if not polys:
        return np.array([], dtype=object)
    return shapely.get_parts(shapely.simplify(np.array(polys, dtype=object), cell / 2))


def _dissolve(geoms):
    """5.25.14 (run 21, item 61): the union of many polygons, made one touching group at a time (an STRtree finds the pairs that touch, the
    groups are the graph's connected parts) instead of one union of all of them, which took minutes per zoom for 393,562 footprints. The
    result is the same set of parts."""
    import numpy as np
    import shapely
    geoms = np.asarray(geoms, dtype=object)
    if len(geoms) < 2000:
        return shapely.union_all(geoms)
    try:
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
    except ImportError:                                        # scipy is optional here: the one union is slower, not different
        return shapely.union_all(geoms)
    a, b = shapely.STRtree(geoms).query(geoms, predicate="intersects")
    n = len(geoms)
    _k, lab = connected_components(coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(n, n)), directed=False)
    order = np.argsort(lab, kind="stable")
    cuts = np.flatnonzero(np.diff(lab[order])) + 1
    out = []
    for idx in np.split(order, cuts):
        out.append(geoms[idx[0]] if len(idx) == 1 else shapely.union_all(geoms[idx]))
    return shapely.multipolygons(shapely.get_parts(np.array(out, dtype=object)))


def pyramid(gdf, zooms, *, merge_gap_m: float = 1.0, height_band_m: float = 3.0, lod_height: str = "max") -> tuple[dict, dict]:
    """Blocks for each zoom. `gdf`: the layer in lon/lat with `_h` (height), optionally `_b` (base) and `_c` (class colour).
    -> ({z: GeoDataFrame in lon/lat with _h, _b, _c, _n}, {z: {"blocks", "footprints", "area_kept"}})."""
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    import shapely
    g = gk.measure(gdf, "EPSG:3857").reset_index(drop=True)
    g = g[g.geometry.notna() & ~g.geometry.is_empty & g.geometry.geom_type.isin(["Polygon", "MultiPolygon"])].reset_index(drop=True)
    h = pd.to_numeric(g.get("_h", pd.Series(np.zeros(len(g)))), errors="coerce").fillna(0.0).to_numpy()
    b = pd.to_numeric(g.get("_b", pd.Series(np.zeros(len(g)))), errors="coerce").fillna(0.0).to_numpy()
    c = g["_c"].astype(str).to_numpy() if "_c" in g.columns else np.array([""] * len(g))
    lat = float(np.degrees(2 * np.arctan(np.exp(float(np.mean(gk.box_of(g)[1::2])) / R)) - np.pi / 2)) if len(g) else 0.0
    m_to_3857 = 1.0 / max(0.05, math.cos(math.radians(lat)))          # one ground metre in Web Mercator units here
    band = np.floor(h / max(0.1, float(height_band_m))).astype(int)
    geoms = shapely.make_valid(g.geometry.values)
    area = shapely.area(geoms)
    total = float(area.sum()) or 1.0
    rp = shapely.point_on_surface(geoms)
    out, report = {}, {}
    # 5.25.14 (run 21, item 61): the zooms are made finest first, and each coarser zoom merges the finer zoom's blocks (a closing of a closing
    # with a wider gap is the closing with the wider gap), not every footprint again: 393,562 Lusaka footprints took over 30 minutes, each of
    # 14 zooms buffering and dissolving all of them
    finer: dict = {}
    for z in sorted(zooms, reverse=True):
        px = px_3857(z)
        gap = max(float(merge_gap_m) * m_to_3857, px / 2)
        pieces, _owners = [], []                                   # each block before the size rule, and the footprints it holds
        for key in sorted(set(zip(band.tolist(), c.tolist(), strict=True))):
            sel = np.where((band == key[0]) & (c == key[1]))[0]
            src = finer.get(key)
            parts = _raster_closing(geoms[sel], px, gap) if len(sel) >= RASTER_MIN else None
            if parts is None:
                merged = _dissolve(shapely.buffer(geoms[sel] if src is None else src, gap / 2, quad_segs=2))
                # the closing's inward step is taken part by part: one inward buffer of the whole dissolved layer (tens of thousands of
                # parts in one MultiPolygon) ran for over 20 minutes at one zoom; the parts are disjoint, so each shrinks on its own
                parts = shapely.get_parts(shapely.buffer(shapely.get_parts(merged), -gap / 2, quad_segs=2))
            parts = parts[~shapely.is_empty(parts)]
            finer[key] = parts if len(parts) else src
            if not len(parts):
                continue
            tree = shapely.STRtree(parts)
            pi, fi = tree.query(rp[sel], predicate="intersects")
            first = {}
            for a_, b_ in zip(pi.tolist(), fi.tolist(), strict=True):
                first.setdefault(a_, b_)                          # a footprint belongs to one block
            groups: dict = {}
            for a_, b_ in first.items():
                groups.setdefault(b_, []).append(int(sel[a_]))
            for b_, fps in groups.items():
                pieces.append([parts[b_], key[1], fps])
        if not pieces:
            out[z] = gpd.GeoDataFrame({"_h": [], "_b": [], "_n": []}, geometry=[], crs="EPSG:4326")
            report[z] = {"blocks": 0, "footprints": int(len(g)), "area_kept": 0.0}
            continue
        pa = np.array([shapely.area(p_[0]) for p_ in pieces])
        small = pa < px * px
        # a piece under one square pixel follows the nearest piece beside it (within the merge gap, the same class colour), which may itself
        # follow another: a row of buildings of mixed heights becomes one block at a coarse zoom and is not lost. A block keeps its own
        # height (the root piece's); pieces that follow it add their area. What is still under one square pixel is dropped at this zoom only.
        geo_arr = np.array([p_[0] for p_ in pieces], dtype=object)
        tree = shapely.STRtree(geo_arr)
        parent = list(range(len(pieces)))
        has_big = [not sm for sm in small.tolist()]

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        si = np.where(small)[0]
        if len(si):
            qa, qb = tree.query(geo_arr[si], predicate="dwithin", distance=gap)
            edges = sorted({(int(si[a_]), int(b_)) for a_, b_ in zip(qa.tolist(), qb.tolist(), strict=True) if int(si[a_]) != int(b_)
                            and pieces[int(si[a_])][1] == pieces[int(b_)][1]},
                           key=lambda e: shapely.distance(geo_arr[e[0]], geo_arr[e[1]]))
            for a_, b_ in edges:
                ra, rb = root(a_), root(b_)
                if ra == rb or (has_big[ra] and has_big[rb]):
                    continue                                       # two blocks of their own never merge through a small piece
                if has_big[rb] or (not has_big[ra] and pa[rb] > pa[ra]):
                    ra, rb = rb, ra
                parent[rb] = ra
                has_big[ra] = has_big[ra] or has_big[rb]
        comps: dict = {}
        for i in range(len(pieces)):
            comps.setdefault(root(i), []).append(i)
        rows, lost = [], []
        kept_area = 0.0
        for r_, members in comps.items():
            geo = shapely.union_all([geo_arr[i] for i in members]) if len(members) > 1 else geo_arr[r_]
            if len(members) > 1:
                geo = shapely.buffer(shapely.buffer(geo, gap / 2, quad_segs=2), -gap / 2, quad_segs=2)
            if shapely.area(geo) >= px * px:
                geo = shapely.simplify(geo, px / 2, preserve_topology=True)
            if shapely.area(geo) < px * px:
                lost += [f for i in members for f in pieces[i][2]]
                continue
            own = pieces[r_][2] if not small[r_] else [f for i in members for f in pieces[i][2]]
            allf = [f for i in members for f in pieces[i][2]]
            hh = float(h[own].max()) if lod_height != "mean" else float((h[own] * area[own]).sum() / max(area[own].sum(), 1e-9))
            rows.append((geo, round(hh, 1), round(float(b[allf].min()), 1), pieces[r_][1], len(allf)))
            kept_area += float(area[allf].sum())
        if lost and rows and "_c" in g.columns and not h.any():
            # flat areas in classes: what is too small for a block is marked on the zoom's own pixels where no block lies
            on = shapely.STRtree(np.array([r[0] for r in rows], dtype=object)).query(rp[lost], predicate="intersects")[0]
            free = np.setdiff1d(np.arange(len(lost)), on)
            if len(free):
                f = np.asarray(lost)[free]
                xy = shapely.get_coordinates(rp[f])
                rows += [(q, 0.0, 0.0, col_, n_) for q, col_, n_ in zip(*cells(xy[:, 0], xy[:, 1], area[f], c[f], z), strict=True)]
            kept_area += float(area[lost].sum())
        gz = gk.measure(gpd.GeoDataFrame({"_h": [r[1] for r in rows], "_b": [r[2] for r in rows], "_c": [r[3] or None for r in rows], "_n": [r[4] for r in rows]},
                              geometry=[r[0] for r in rows], crs="EPSG:3857"), "EPSG:4326")
        if "_c" not in gdf.columns:
            gz = gz.drop(columns=["_c"])
        out[z] = gz
        report[z] = {"blocks": len(gz), "footprints": int(len(g)), "area_kept": round(kept_area / total, 4)}
    return dict(sorted(out.items())), dict(sorted(report.items()))


CELL_PX = int(limits.get("grid_square_px"))                       # the squares a grid too small for a zoom is drawn in there, and the marks of what a zoom's blocks would drop
GRID_TILE_PX = limits.get("grid_cell_own_px")                # a grid's own cells are drawn from the zoom where they are this wide
GRID_TILE_ZOOMS = int(limits.get("grid_own_zooms_count"))               # and written for this many zooms: MapLibre enlarges the last of them, and squares lose nothing by it


def cells(x, y, area, colour, z: int, cell_px: float = CELL_PX) -> tuple:
    """Areas too small for zoom z as squares on that zoom's own pixel grid: each the class most of the ground in it has, so a class of scattered
    small areas stays on the map (Papua's slow tiles were the first to go, and Papua read as empty). x, y, area: numpy arrays in Web Mercator.
    -> (geometries, colours, how many areas each holds): the squares of one class that touch are one shape."""
    import numpy as np
    import pandas as pd
    import shapely
    size = px_3857(z) * cell_px
    d = pd.DataFrame({"i": np.floor(x / size).astype("int64"), "j": np.floor(y / size).astype("int64"), "c": colour, "a": area, "n": 1})
    by = d.groupby(["i", "j", "c"], sort=True, as_index=False).agg(a=("a", "sum"), n=("n", "sum"))
    count = by.groupby(["i", "j"])["n"].transform("sum")
    by = by.assign(n=count).sort_values(["i", "j", "a"], kind="stable").drop_duplicates(["i", "j"], keep="last")
    geo, cols, held = [], [], []
    for c, g in by.groupby("c", sort=True):
        i, j, n = g["i"].to_numpy(), g["j"].to_numpy(), g["n"].to_numpy()
        # a run of squares along a row is one box before the rows are joined: a country of 60,000 squares in under a second
        o = np.lexsort((i, j))
        i, j, n = i[o], j[o], n[o]
        start = np.flatnonzero(np.r_[True, (np.diff(j) != 0) | (np.diff(i) != 1)])
        end = np.r_[start[1:], len(i)] - 1
        parts = shapely.get_parts(shapely.union_all(shapely.box(i[start] * size, j[start] * size, (i[end] + 1) * size, (j[start] + 1) * size)))
        a_, b_ = shapely.STRtree(parts).query(shapely.points((i + 0.5) * size, (j + 0.5) * size), predicate="intersects")
        tot = np.zeros(len(parts), dtype="int64")
        np.add.at(tot, b_, n[a_])
        geo += list(parts)
        cols += [c] * len(parts)
        held += tot.tolist()
    return geo, cols, held


def grid_levels(gdf, zmin: int, zmax: int) -> dict | None:
    """The zooms of a grid of flat cells: {first (its own cells from here), blocks {z: GeoDataFrame}, report}. None for what is no grid or stands
    in the third dimension. A grid needs no joining of shapes: 184,741 tiles took four minutes of it, and at the middle zooms a click on a tile
    answered for thousands."""
    import geopandas as gpd
    import math as m_
    import numpy as np
    import shapely
    if "_h" in gdf.columns or not gk.is_grid(gdf):
        return None
    g = gk.measure(gdf, "EPSG:3857")
    arr = np.asarray(g.geometry.values, dtype=object)
    area = shapely.area(arr)
    side = float(np.sqrt(np.median(area)))
    first = int(m_.ceil(m_.log2(max(1e-9, GRID_TILE_PX * px_3857(0) / side))))
    first = max(zmin, min(first, zmax))
    b = shapely.bounds(arr)
    x, y = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
    colour = gdf["_c"].fillna("").astype(str).to_numpy() if "_c" in gdf.columns else np.full(len(gdf), "")
    blocks, report = {}, {}
    for z in range(zmin, first):
        geo, cols, held = cells(x, y, area, colour, z)
        d = {"_n": held, **({"_c": [c or None for c in cols]} if "_c" in gdf.columns else {})}
        blocks[z] = gk.measure(gpd.GeoDataFrame(d, geometry=geo, crs="EPSG:3857"), "EPSG:4326")
        report[z] = {"blocks": len(geo), "footprints": int(len(gdf)), "area_kept": 1.0, "cells": True}
    return {"first": first, "last": min(zmax, first + GRID_TILE_ZOOMS - 1), "blocks": blocks, "report": report}


def named(blocks: dict, gdf) -> dict:
    """The blocks with the key's words for their class (`_k`), which a click on one says."""
    if "_c" not in gdf.columns or "_k" not in gdf.columns:
        return blocks
    says = gdf[["_c", "_k"]].dropna().drop_duplicates("_c").set_index("_c")["_k"].to_dict()
    return {z: b.assign(_k=[says.get(c) for c in b["_c"]]) if "_c" in b.columns and len(b) else b for z, b in blocks.items()}


def zooms_for(top: int, page_min: int, asked_min) -> list[int]:
    lo = page_min if asked_min in (None, "auto") else max(0, int(asked_min) - 1)          # min_zoom is in page numbering
    return list(range(max(0, lo), top))


# ---------------------------------------------------------------------------------------------------------------- lines (5.14.0, C8)
LINE_KEYS = ("_c", "_k", "_i", "_e", "_hc", "_hl", "_t", "_per", "_w")      # the properties a line's style reads: a merged line keeps them (5.20.0: `_w`, a graduated width)
LINE_TOL_PX = 0.5                     # each zoom's lines are simplified at half a pixel of that zoom
LINE_MIN_PX = 0.25                    # a joined part shorter than this share of a pixel is dropped at that zoom (dense short parts still colour it)
LINE_KEEP_MIN = 0.9                   # a zoom that keeps under this share of the network's length is said (MAP-WEB-018)


def line_pyramid(gdf, zooms, *, tol_px: float = LINE_TOL_PX) -> tuple[dict, dict]:
    """5.14.0 (C8): lines for each zoom below the one where every line fits a tile. Lines that share their style properties
    (LINE_KEYS: the class colour and key, an index contour, a highlight, a period) are joined end to end (line merge, no overlay), simplified at
    `tol_px` of a pixel of that zoom, and a part shorter than a quarter of a pixel is dropped at that zoom only (dense short parts still
    colour the network there). The parts are grouped by the tile their
    middle falls in, one feature per style and tile, so a tile holds a few features however dense the network.
    -> ({z: GeoDataFrame in lon/lat with the style properties and `_n`, the lines it holds}, {z: {"features", "lines", "length_kept"}})."""
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    import shapely
    from tiles_out import _tile_index
    g = gk.measure(gdf, "EPSG:3857").reset_index(drop=True)
    g = g[g.geometry.notna() & ~g.geometry.is_empty & g.geometry.geom_type.isin(["LineString", "MultiLineString"])].reset_index(drop=True)
    keys = [k for k in LINE_KEYS if k in g.columns]
    if keys:
        gid, uniq = pd.factorize(pd.MultiIndex.from_frame(g[keys].astype(object).where(g[keys].notna(), None).astype(str)))
        firsts = {i: g.loc[int(np.argmax(gid == i)), keys].to_dict() for i in range(len(uniq))}
    else:
        gid, firsts = np.zeros(len(g), dtype=int), {0: {}}
    geoms = g.geometry.values
    total = float(shapely.length(geoms).sum()) or 1.0
    by_group = {i: shapely.get_parts(geoms[np.where(gid == i)[0]]) for i in firsts}
    merged = {i: shapely.get_parts(shapely.line_merge(shapely.multilinestrings(p))) for i, p in by_group.items() if len(p)}
    out, report = {}, {}
    for z in zooms:
        px = px_3857(z)
        rows, kept = [], 0.0
        for i, parts in merged.items():
            s = shapely.simplify(parts, px * float(tol_px), preserve_topology=False)
            ln = shapely.length(s)
            ok = (ln >= px * LINE_MIN_PX) & ~shapely.is_empty(s)
            if not ok.any():
                continue
            s, ln = s[ok], ln[ok]
            kept += float(ln.sum())
            mid = shapely.get_coordinates(shapely.line_interpolate_point(s, 0.5, normalized=True))
            tx, ty = _tile_index(mid[:, 0], mid[:, 1], z)
            cell = tx.astype(np.int64) * (2 ** z) + ty
            for c_ in np.unique(cell):
                sel = cell == c_
                rows.append({**firsts[i], "_n": int(sel.sum()), "geometry": shapely.multilinestrings(s[sel])})
        if rows:
            gz = gk.measure(gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:3857"), "EPSG:4326")
            for k in keys:                                  # back to the column's own type where it was numeric
                if pd.api.types.is_numeric_dtype(g[k]):
                    gz[k] = pd.to_numeric(gz[k], errors="coerce")
        else:
            gz = gpd.GeoDataFrame({"_n": []}, geometry=[], crs="EPSG:4326")
        out[z] = gz
        report[z] = {"features": int(len(gz)), "lines": int(len(g)), "length_kept": round(min(1.0, kept / total), 4)}
    return out, report
