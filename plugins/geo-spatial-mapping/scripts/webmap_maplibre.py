"""webmap_maplibre: the MapLibre half of the web page (M14, gap analysis P1-9): the MapLibre style, large layers as embedded PMTiles with their
clusters baked in, the Inter glyphs, the Protomaps vector basemap layers and the page's Content-Security-Policy. `webmap.build_page` calls it
when the page's engine is MapLibre; nothing here touches the network.

Large layers. A layer the page carries with more than TILE_LAYER_FEATURES features, or more than TILE_LAYER_BYTES of GeoJSON, goes into the
page as a PMTiles archive (tiles_out.write_pmtiles, GDAL's own writer), base64 in a script element, and is read in the browser through a
PMTiles source over that in-memory buffer (`maplibregl.addProtocol('pmtiles', ...)`). Smaller layers stay GeoJSON sources.

Clusters on the time slider (1.11.0). A tiled point layer on the slider gets one cluster set per period (bake_period_clusters), each cluster
tagged with its period; the page shows the set of the period the slider is on. A GeoJSON layer on the slider (1.12.0) gets the same sets
as a small collection of its own (`<layer>__pc`: a cluster carries its period and its zoom).

Clusters. Which point layers are gathered is decided in display/clusters.py. A GeoJSON layer uses
MapLibre's own clustering. A tiled layer cannot be clustered in the browser, so its clusters are made here the way MapLibre's clustering
(supercluster) makes them: from the zoom below the points down, every item not yet taken gathers the items within 50 pixels, the cluster sits
at their weighted mean, and each zoom is built from the one above, so clusters nest. One source layer per zoom carries them, with
`point_count`; the points themselves start at the zoom where most of them stand apart (`points_zoom`). A layer with a time field is clustered per
period (see above), since MapLibre's own clustering cannot follow the slider.

Zoom numbers. The page's own zoom numbers (the configuration, the shared address, the names' `min_zoom`) are those of 256-pixel tiles, as
Leaflet counts. MapLibre counts 512-pixel tiles, so its zoom is the page's minus one; the style below is written in MapLibre's numbers.
"""
from __future__ import annotations

import base64
import json
import math
import re
from pathlib import Path

import gmap_common as gc
import geom as gk
import limits
from display.symbols import POINT_OPACITY

MAPLIBRE_VERSION = "5.24.0"
PMTILES_VERSION = "4.5.0"
TILE_LAYER_FEATURES = 20_000            # a layer above this many features goes into the page as PMTiles
TILE_LAYER_BYTES = 3 * 1024 * 1024      # ...or above this much GeoJSON
CLUSTER_RADIUS_PX = 50                  # the cluster radius in screen pixels
CLUSTER_SINGLE_SHARE = 0.6              # the points show on their own from the first zoom at which this share of them stands alone
POINTS_EXTRA_ZOOMS = 2                  # a tiled point layer is cut at its first zoom and up to this many more (MapLibre enlarges past that)
MERC_HALF = 20037508.342789244
GLYPH_STACKS = {"Inter Regular": "inter-regular", "Inter SemiBold": "inter-semibold"}
BASEMAP_GLYPH_RANGES = ("0-255", "256-511", "512-767", "8192-8447")     # a vector basemap's names are unknown when the page is built
PMTILES_EMBED_MAX = 40 * 1024 * 1024    # a basemap file larger than this is not embedded: it is served beside the page
FIT_TEXT_MAX_PX = 200        # 5.23.0 (T10): a fitted name's largest size on the page (MapLibre refuses text of 255 px or more)
NAME_TIERS = ("hood", "village", "town", "water", "country", "city", "capital", "country-wide", "admin", "country-own")   # drawn bottom to top; the top one is placed first


class StyleError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------- glyphs
def glyph_dir() -> Path:
    return gc.plugin_root() / "assets" / "glyphs"


def glyph_manifest() -> dict:
    return json.loads((glyph_dir() / "MANIFEST.json").read_text(encoding="utf-8"))


def range_of(cp: int) -> str:
    lo = (cp // 256) * 256
    return f"{lo}-{lo + 255}"


def covered(manifest: dict, stack: str) -> set[int]:
    out: set[int] = set()
    for r in (manifest["stacks"].get(stack) or {}).get("ranges", {}).values():
        for a, b in r["codepoints"]:
            out.update(range(a, b + 1))
    return out


_COVER: dict = {}


def glyphs_cover(text: str) -> bool:
    """1.9.0: every character of the text, and of its upper-case form, is in both label stacks' glyph files (Latin, Greek, Cyrillic)."""
    if "all" not in _COVER:
        man = glyph_manifest()
        sets = [covered(man, st) for st in man["stacks"]]
        _COVER["all"] = set.intersection(*sets) if sets else set()
    return all(ord(ch) in _COVER["all"] or ch.isspace() for ch in str(text) + str(text).upper())


def glyph_ranges_for(texts: dict[str, set[str]]) -> dict[str, set[str]]:
    """{stack: {range}} the label texts need. `texts` is {stack: {text}}; upper-case forms are included (labels drawn upper case)."""
    out: dict[str, set[str]] = {}
    for stack, ts in texts.items():
        rs = out.setdefault(stack, {"0-255"})
        for t in ts:
            for ch in str(t) + str(t).upper():
                rs.add(range_of(ord(ch)))
    return out


def pack_stack(style) -> dict | None:
    """1.10.0: the glyph files of a style pack's own label face (the pack's glyphs/ folder, written by tools/sdf_glyphs.py --packs):
    {stack, dir, ranges} or None when the pack labels in the brand's Inter or brings no glyph files. A file that does not match the
    manifest is not used."""
    if style is None or getattr(style, "fonts", "brand") == "brand" or not (getattr(style, "type", None) or {}).get("label"):
        return None
    if (style.type["label"] or {}).get("brand"):
        return None
    d = Path(style.dir) / "glyphs"
    try:
        man = json.loads((d / "MANIFEST.json").read_text(encoding="utf-8"))
        ranges = {r: v for r, v in (man.get("ranges") or {}).items() if (d / f"{r}.pbf").is_file() and (d / f"{r}.pbf").stat().st_size == v.get("bytes")}
    except (OSError, ValueError):
        return None
    if not man.get("stack") or "0-255" not in ranges:
        return None
    return {"stack": str(man["stack"]), "dir": d, "ranges": ranges}


def use_pack_stack(st: dict, stack: str) -> int:
    """Every label the engine draws takes the pack's label face. Returns the number of layers changed."""
    n = 0
    for ly in st["layers"]:
        if ly.get("type") == "symbol" and (ly.get("layout") or {}).get("text-field"):
            ly["layout"]["text-font"] = [stack]
            n += 1
    return n


def glyph_payload(ranges: dict[str, set[str]], pack: dict | None = None) -> tuple[dict, list[str]]:
    """({'<stack>/<range>': base64}, [ranges asked for that the plugin has no file for]). A pack's stack is served from the pack's own
    files; a range the pack's face has no file for (Greek, Cyrillic) is served from Inter Regular under the pack's name, so those names
    are still drawn."""
    man = glyph_manifest()
    out, missing = {}, []
    for stack, rs in ranges.items():
        own = pack["ranges"] if pack and stack == pack["stack"] else {}
        base = "Inter Regular" if own or stack not in GLYPH_STACKS else stack
        folder = GLYPH_STACKS[base]
        have = (man["stacks"].get(base) or {}).get("ranges", {})
        for r in sorted(rs, key=lambda s: int(s.split("-")[0])):
            if r in own:
                out[f"{stack}/{r}"] = base64.b64encode((pack["dir"] / f"{r}.pbf").read_bytes()).decode("ascii")
            elif r in have:
                out[f"{stack}/{r}"] = base64.b64encode((glyph_dir() / folder / f"{r}.pbf").read_bytes()).decode("ascii")
            else:
                missing.append(f"{stack} {r}")
    return out, missing


# ---------------------------------------------------------------------------------------------------------------- zooms
def ml_zoom(page_zoom: float) -> float:
    return max(0.0, float(page_zoom) - 1.0)


def _merc(lon, lat):
    import numpy as np
    lon = np.asarray(lon, dtype="float64")
    lat = gk.clamp_lat(np.asarray(lat, dtype="float64"))
    x = np.radians(lon) * 6378137.0
    y = np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) * 6378137.0
    return x, y


def _grid(x, y, z: int, radius_px: int = CLUSTER_RADIUS_PX):
    """Cell keys of a radius_px grid at MapLibre zoom z (512-pixel tiles)."""
    import numpy as np
    cell = 2 * MERC_HALF / (512 * 2 ** z) * radius_px
    gx = np.floor((x + MERC_HALF) / cell).astype("int64")
    gy = np.floor((MERC_HALF - y) / cell).astype("int64")
    return gx * 4_294_967_296 + gy


def points_zoom(lon, lat, zmin: int, zmax: int) -> int:
    """The first MapLibre zoom from zmin at which CLUSTER_SINGLE_SHARE of the points stand alone in a CLUSTER_RADIUS_PX grid (never past zmax)."""
    import numpy as np
    x, y = _merc(lon, lat)
    n = len(x)
    for z in range(zmin, zmax + 1):
        _, inv, cnt = np.unique(_grid(x, y, z), return_inverse=True, return_counts=True)
        if n and (cnt[inv] == 1).sum() / n >= CLUSTER_SINGLE_SHARE:
            return z
    return zmax


def bake_clusters(lon, lat, zooms, colors=None) -> dict:
    """{z: GeoDataFrame of clusters at MapLibre zoom z}, made as supercluster (MapLibre's clustering) makes them: from the highest zoom down,
    each item not yet taken (the biggest first) gathers the untaken items within CLUSTER_RADIUS_PX, the cluster sits at their weighted mean,
    and the next zoom down starts from these clusters. Each carries point_count, point_count_abbreviated and cluster = 1 (MapLibre's own
    names, so one style draws both kinds)."""
    import geopandas as gpd
    import numpy as np
    import shapely
    try:                                          # scipy is SOFT: its k-d tree is faster; shapely's STRtree (always there) finds the same neighbours
        from scipy.spatial import cKDTree
    except ImportError:
        cKDTree = None
    cx, cy = _merc(lon, lat)
    whole = (cx.min(), cx.max(), cy.min(), cy.max()) if len(cx) else None
    w = np.ones(len(cx), dtype="int64")
    # 5.20.0 (run day 2, item 5): with `colors` (one class colour per point) each cluster counts its points of each colour and carries the
    # colour most of them have as `_c`; 5.24.3: a cluster holds one class only, so that colour is all of them
    pal, cnt = None, None
    if colors is not None and len(colors) == len(cx):
        pal = sorted({str(c) for c in colors if c})
        if 0 < len(pal) <= CLUSTER_CLASSES_MAX:
            ix = {c: i for i, c in enumerate(pal)}
            cnt = np.zeros((len(cx), len(pal)), dtype="int64")
            for i, c in enumerate(colors):
                if c in ix:
                    cnt[i, ix[c]] = 1
        else:
            pal = None
    # the classes of one town stand side by side, so a town gathers from farther the more classes there are: four of each fifty pixels pushed one another into
    # the sea, a hundred and twenty circles on one country
    reach = CLUSTER_RADIUS_PX * math.sqrt(min(len(pal), CLUSTER_CLASSES_MAX) if pal else 1)
    out = {}
    for z in sorted(zooms, reverse=True):
        r = 2 * MERC_HALF / (512 * 2 ** z) * reach
        if cKDTree is not None:
            kd = cKDTree(np.c_[cx, cy])
            near = lambda i, kd=kd, r=r: np.asarray(kd.query_ball_point((cx[i], cy[i]), r), dtype="int64")
        else:
            pts = shapely.points(cx, cy)
            st = shapely.STRtree(pts)
            near = lambda i, st=st, pts=pts, r=r: np.asarray(st.query(pts[i], predicate="dwithin", distance=r), dtype="int64")
        taken = np.zeros(len(cx), dtype=bool)
        nx, ny, nw, nc = [], [], [], []
        for i in np.argsort(-w, kind="stable"):
            if taken[i]:
                continue
            nb = np.sort(near(i))
            nb = nb[~taken[nb]]
            if cnt is not None and len(nb) > 1:
                # 5.24.3 (run 11, item 32.14): a cluster gathers points of its own class only, so in-zone and outside points are never
                # counted under one colour (each class clusters apart)
                own = np.argmax(cnt[i])
                nb = nb[np.argmax(cnt[nb], axis=1) == own]
            taken[nb] = True
            ww = w[nb]
            s = ww.sum()
            nx.append(float((cx[nb] * ww).sum() / s))
            ny.append(float((cy[nb] * ww).sum() / s))
            nw.append(int(s))
            if cnt is not None:
                nc.append(cnt[nb].sum(axis=0))
        cx, cy, w = np.asarray(nx), np.asarray(ny), np.asarray(nw, dtype="int64")
        if cnt is not None:
            cnt = np.asarray(nc, dtype="int64").reshape(len(w), len(pal))
        ax, ay = set_apart(cx, cy, w, z, within=whole) if cnt is not None else (cx, cy)          # what is drawn; the next zoom down gathers from the true places
        lo = np.degrees(ax / 6378137.0)
        la = np.degrees(2 * np.arctan(np.exp(ay / 6378137.0)) - np.pi / 2)
        cols = {"point_count": w, "point_count_abbreviated": [abbreviate(int(c)) for c in w], "cluster": np.ones(len(w), dtype="int64")}
        if cnt is not None:
            cols["_c"] = [pal[int(k)] for k in np.argmax(cnt, axis=1)]
        out[z] = gpd.GeoDataFrame(cols, geometry=shapely.points(lo, la), crs="EPSG:4326")
    return out


CLUSTER_PX = ((30000, 34), (10000, 29), (3000, 25), (1000, 21), (100, 16), (0, 12))      # a numbered circle's radius by the points it holds, from the most


def cluster_radius(n: int) -> int:
    return next(r for least, r in CLUSTER_PX if n >= least)


def set_apart(x, y, w, z: int, rounds: int = 40, within: tuple | None = None):
    """The middles (Web Mercator metres) of the numbered circles of zoom z, moved until no two of them overlap: the circles of two classes gathered at one
    town lay on one another and neither number could be read (first pass 5-p25-4). Each gives way in proportion to the other's points,
    and none leaves the ground of the data (`within`: least and most x, then y) where that has room for them: one stood past the edge of the opening view."""
    import numpy as np
    import shapely
    px = 2 * MERC_HALF / (512 * 2 ** z)
    r = np.array([cluster_radius(int(n)) + CLUSTER_GAP_PX for n in w], dtype=float)
    x, y, w = np.array(x, dtype=float) / px, np.array(y, dtype=float) / px, np.asarray(w, dtype=float)
    ground = [(v, lo / px, hi / px) for v, lo, hi in ((x, *within[:2]), (y, *within[2:])) if hi - lo >= CLUSTER_ROOM * r.max() * px] if within and len(x) else []
    for _ in range(rounds if len(x) > 1 else 0):
        pts = shapely.points(x, y)
        i, j = shapely.STRtree(pts).query(pts, predicate="dwithin", distance=2 * r.max())
        i, j = i[i < j], j[i < j]
        d = np.hypot(x[j] - x[i], y[j] - y[i])
        near = d < r[i] + r[j] - 1e-6
        if not near.any():
            break
        i, j, d = i[near], j[near], d[near]
        ux, uy = np.where(d > 1e-9, (x[j] - x[i]) / np.maximum(d, 1e-9), 1.0), np.where(d > 1e-9, (y[j] - y[i]) / np.maximum(d, 1e-9), 0.0)
        push = (r[i] + r[j] - d) * 0.55
        for k, sign, share in ((i, -1.0, w[j] / (w[i] + w[j])), (j, 1.0, w[i] / (w[i] + w[j]))):
            np.add.at(x, k, sign * ux * push * share)
            np.add.at(y, k, sign * uy * push * share)
        for v, lo, hi in ground:
            np.clip(v, lo, hi, out=v)
    return x * px, y * px


CLUSTER_GAP_PX = limits.get("cluster_gap_px")
CLUSTER_ROOM = limits.get("cluster_ground_room")      # the ground of the data has room for its circles from this many radii of the largest


def abbreviate(n: int) -> str:
    """As MapLibre's clustering abbreviates a count: 1234 -> 1.2k, 12345 -> 12k."""
    if n >= 10000:
        return f"{round(n / 1000)}k"
    if n >= 1000:
        return f"{round(n / 100) / 10:g}k"
    return str(n)


# ---------------------------------------------------------------------------------------------------------------- tiled layers
def needs_tiles(col: dict) -> bool:
    n = len(col["features"])
    if n > TILE_LAYER_FEATURES:
        return True
    return n > 2000 and len(json.dumps(col, separators=(",", ":"))) > TILE_LAYER_BYTES


DISSOLVE_MAX_GROUPS = 2000     # 1.19.0: an extruded layer with at most this many (height, base, class) values is dissolved, not tiled
DISSOLVE_KEYS = ("_h", "_b", "_c", "_k")


def dissolve_by_value(col: dict) -> tuple[dict, int] | None:
    """1.19.0: an extruded layer of many same-looking blocks (a square-bin or hexbin grid: 30,138 bars) is one block
    per drawn value, not a tile pyramid: features with the same height, base and class are dissolved into one MultiPolygon, so the layer stays
    GeoJSON (154 features, under 3 MB) and shows at every zoom. Returns (collection, groups) or None when the layer has more than
    DISSOLVE_MAX_GROUPS distinct values (buildings, each its own height). Popups per feature are given up (the caller says so)."""
    import shapely
    from shapely.geometry import mapping, shape
    groups: dict = {}
    for f in col["features"]:
        pr = f.get("properties") or {}
        key = tuple(pr.get(k) for k in DISSOLVE_KEYS)
        groups.setdefault(key, []).append(f)
        if len(groups) > DISSOLVE_MAX_GROUPS:
            return None
    out = []
    for key, fs in groups.items():
        geoms = [shape(f["geometry"]) for f in fs if f.get("geometry")]
        if not geoms:
            continue
        g = shapely.union_all(geoms) if len(geoms) > 1 else geoms[0]
        g = shapely.set_precision(g, 1e-6)
        props = {k: v for k, v in zip(DISSOLVE_KEYS, key) if v is not None}
        props["_n"] = len(fs)
        out.append({"type": "Feature", "geometry": mapping(g), "properties": props})
    return {**col, "features": out}, len(out)


def collection_gdf(col: dict):
    """The page's GeoJSON collection of a layer as a GeoDataFrame in lon/lat (the properties the page uses, nothing else)."""
    import geopandas as gpd
    from shapely.geometry import shape
    feats = col["features"]
    keys: list[str] = []
    for f in feats:
        for k in f["properties"]:
            if k not in keys:
                keys.append(k)
    data = {k: [f["properties"].get(k) for f in feats] for k in keys}
    return gpd.GeoDataFrame(data, geometry=[shape(f["geometry"]) for f in feats], crs="EPSG:4326")


LOD_MVT_LIMITS = {"MAX_SIZE": 2_000_000, "MAX_FEATURES": 500_000}     # 1.6.0: per tile, for a layer with a level-of-detail pyramid
LOD_BLOCK_SHARE = 0.25          # 5.25.14: a block zoom with more blocks than this share of the footprints is left out (the zoom below stands in)
LOD_BUDGET_BYTES = 8 * 1024 * 1024                                       # the archive of such a layer; over it the pyramid starts a zoom higher


def lod_tile_layer(lid: str, col: dict, *, zmin: int, zmax: int, scratch: Path, attribution: str | None, cfg: dict,
                   budget: int = LOD_BUDGET_BYTES) -> dict:
    """1.6.0 (R4-BLD): a large polygon layer as every footprint from the top zoom (at most MapLibre 15, page 16) with GDAL's per-tile limits
    raised, and a level-of-detail pyramid below it (`<id>_lod<z>`, one zoom each). Returns tile_layer's record plus `lod`: {zooms, report}."""
    import lod
    import tiles_out as to
    gdf = collection_gdf(col)
    name = to.safe_layer_name(lid)
    top = min(lod.TOP_ZOOM_MAX, zmax)
    zs = lod.zooms_for(top, zmin, cfg.get("min_zoom"))
    grid = lod.grid_levels(gdf, zs[0] if zs else top, top)
    if grid:
        top, zmax, zs, blocks, report = grid["first"], grid["last"], sorted(grid["blocks"]), grid["blocks"], grid["report"]
    else:
        blocks, report = lod.pyramid(gdf, zs, merge_gap_m=float(cfg["merge_gap_m"]), height_band_m=float(cfg["height_band_m"]),
                                     lod_height=str(cfg["lod_height"]))
    blocks = lod.named(blocks, gdf)
    notes = []
    # 5.25.14 (run 21, item 61): a zoom whose blocks are nearly as many as the footprints (246,161 blocks of 393,562 at zoom 15) weighs as
    # much as the footprints and adds little; it is left out, and the zoom below it is drawn up to the next one kept. Over the budget, the
    # finest block zoom goes next, never the coarse ones: the budget used to drop the coarse zooms first (a few hundred blocks each) and, with
    # the footprints alone over it, all of them, so 393,562 Lusaka footprints showed nothing below page zoom 16
    zs = [z for i, z in enumerate(zs) if i == 0 or int(report[z]["blocks"]) <= LOD_BLOCK_SHARE * max(1, len(gdf))]
    base_bytes = None
    while True:
        layers = {name: gdf}
        zooms = {name: (top, max(top, zmax))}
        kept = [z for z in zs if len(blocks[z])]
        ranges = {z: (z, (kept[i + 1] - 1) if i + 1 < len(kept) else top - 1) for i, z in enumerate(kept)}
        for z in kept:
            layers[f"{name}_lod{z}"] = blocks[z]
            zooms[f"{name}_lod{z}"] = ranges[z]
        path = scratch / f"{name}.pmtiles"
        rep = to.write_pmtiles(layers, path, minzoom=min(v[0] for v in zooms.values()), maxzoom=max(v[1] for v in zooms.values()), simplify=True,
                               attribution=attribution, name=lid, description=f"layer {lid} of a web map page", layer_zooms=zooms, check=False,
                               mvt_limits=LOD_MVT_LIMITS, fixed_zooms=True)
        if rep["bytes"] > budget and base_bytes is None:
            # 5.25.14 (run 21, item 61): the budget is for the blocks; the footprints themselves are on the page whatever it holds (393,562
            # Lusaka footprints are 8 MB alone, so every block zoom down to page 13 was dropped and zoom 16 to 13 drew zoom 12's blocks)
            base = to.write_pmtiles({name: gdf}, scratch / f"{name}--base.pmtiles", minzoom=top, maxzoom=max(top, zmax), simplify=True,
                                    attribution=attribution, name=lid, description=f"layer {lid} of a web map page", layer_zooms={name: (top, max(top, zmax))},
                                    check=False, mvt_limits=LOD_MVT_LIMITS, fixed_zooms=True)
            base_bytes = int(base["bytes"])
            budget = budget + base_bytes
        if rep["bytes"] <= budget or len(zs) <= 1:
            break
        # as many of the finest at once as their share of the blocks says is over: every writing of 184,741 tiles takes half a minute
        a_block = (int(rep["bytes"]) - base_bytes) / max(1, sum(len(blocks[z]) for z in zs))
        size = int(rep["bytes"])
        while len(zs) > 1 and size > budget:
            size -= a_block * len(blocks[zs[-1]])
            notes.append(f"layer '{lid}': the blocks of zoom {zs[-1] + 1} (page numbering) are left out, the zoom below drawn in their place, to keep "
                         f"the blocks near {LOD_BUDGET_BYTES / 1048576:.0f} MB beside the footprints")
            zs = zs[:-1]
    zs = [z for z in zs if len(blocks[z])]
    if len(rep["paths"]) != 1:
        raise StyleError(f"layer '{lid}': GDAL's tiling call is not reachable here, so the layer cannot go into one PMTiles archive")
    info = {k: {"features": int(v["features"]), "minzoom": int(v["minzoom"]), "maxzoom": int(v["maxzoom"]), "kind": v["kind"], "cluster": False,
                "points": int(v["features"]), "lod": k != name} for k, v in rep["layers"].items()}
    if zs and grid:
        notes.append(f"layer '{lid}': every cell of its grid from zoom {top + 1}; below it, squares of {lod.CELL_PX} pixels, each in the class most of its ground has")
    elif zs:
        notes.append(f"layer '{lid}': every footprint from zoom {top + 1}; below it, blocks at zooms {zs[0] + 1} to {top} (page numbering), "
                     + ", ".join(f"{report[z]['area_kept']:.1%} of the area at {z + 1}" for z in zs))
    return {"key": f"gm-{name}", "path": str(path), "bytes": int(rep["bytes"]), "layers": info, "points_zoom": None, "source_layer": name,
            "zmin": min(i["minzoom"] for i in info.values()), "zmax": max(i["maxzoom"] for i in info.values()), "notes": notes,
            "lod": {"top": top, "zooms": zs, "ranges": {z: list(ranges[z]) for z in zs}, "report": {z: report[z] for z in zs}}}


LINE_LOD_BUDGET_BYTES = 16 * 1024 * 1024            # 5.14.0 (C8): a line network's archive; over it the lines are simplified harder, then start higher


def line_lod_tile_layer(lid: str, col: dict, *, zmin: int, zmax: int, scratch: Path, attribution: str | None,
                        budget: int = LINE_LOD_BUDGET_BYTES) -> dict | None:
    """5.14.0 (C8): a line layer too dense for a tile at the page's own zoom (a city's streets at city zoom) gets a level of detail
    instead of starting zooms higher (MAP-WEB-047): every line from the zoom where they fit a tile, and below it `<id>_lod<z>`, the lines of
    each style joined end to end and simplified for that zoom (lod.line_pyramid). None when every line already fits at the page's zoom."""
    import lod
    import tiles_out as to
    gdf = collection_gdf(col)
    g3 = gk.measure(gdf, "EPSG:3857")
    top, _worst = to.dense_minzoom(g3, "line", zmin, zmax)
    if top <= zmin:
        return None
    name = to.safe_layer_name(lid)
    zs = list(range(zmin, top))
    notes = []
    for tol in (lod.LINE_TOL_PX, 1.0, 2.0, None):
        if tol is None:                                    # still too large at two pixels: the level of detail starts a zoom higher
            if len(zs) <= 1:
                break
            notes.append(f"layer '{lid}': the level of detail starts at zoom {zs[1] + 1} (page numbering), not {zs[0] + 1}, to keep the tiles under "
                         f"{budget / 1048576:.0f} MB")
            zs, tol = zs[1:], 2.0
        lines, report = lod.line_pyramid(gdf, zs, tol_px=tol)
        layers = {name: gdf}
        zooms = {name: (top, max(top, zmax))}
        for z in zs:
            if len(lines[z]):
                layers[f"{name}_lod{z}"] = lines[z]
                zooms[f"{name}_lod{z}"] = (z, z)
        path = scratch / f"{name}.pmtiles"
        rep = to.write_pmtiles(layers, path, minzoom=min(v[0] for v in zooms.values()), maxzoom=max(v[1] for v in zooms.values()), simplify=True,
                               attribution=attribution, name=lid, description=f"layer {lid} of a web map page", layer_zooms=zooms, check=False,
                               mvt_limits=LOD_MVT_LIMITS, fixed_zooms=True)
        if rep["bytes"] <= budget:
            break
    if len(rep["paths"]) != 1:
        raise StyleError(f"layer '{lid}': GDAL's tiling call is not reachable here, so the layer cannot go into one PMTiles archive")
    info = {k: {"features": int(v["features"]), "minzoom": int(v["minzoom"]), "maxzoom": int(v["maxzoom"]), "kind": v["kind"], "cluster": False,
                "points": int(v["features"]), "lod": k != name} for k, v in rep["layers"].items()}
    zs = [z for z in zs if f"{name}_lod{z}" in layers]
    if zs:
        notes.append(f"layer '{lid}': every line from zoom {top + 1}; below it, the lines of each class joined and simplified at zooms {zs[0] + 1} to {top} "
                     "(page numbering), " + ", ".join(f"{report[z]['length_kept']:.0%} of the length at {z + 1}" for z in zs))
    return {"key": f"gm-{name}", "path": str(path), "bytes": int(rep["bytes"]), "layers": info, "points_zoom": None, "source_layer": name,
            "zmin": min(i["minzoom"] for i in info.values()), "zmax": max(i["maxzoom"] for i in info.values()), "notes": notes,
            "lod": {"top": top, "zooms": zs, "report": {z: report[z] for z in zs}, "kind": "line"}}


def lod_style(layers: list[dict], source_layer: str, lod_info: dict) -> list[dict]:
    """The page's style for a layer with a pyramid: every style layer that reads `source_layer` starts at the top zoom, and a copy of it reads
    each `<source_layer>_lod<z>` at that zoom only (fills, outlines and extrusions alike)."""
    import copy
    out = []
    for L in layers:
        if L.get("source-layer") != source_layer:
            out.append(L)
            continue
        for z in lod_info["zooms"]:
            c = copy.deepcopy(L)
            c["id"] = f"{L['id']}--lod{z}"
            c["source-layer"] = f"{source_layer}_lod{z}"
            lo_, hi_ = (lod_info.get("ranges") or {}).get(z) or (z, z)      # 5.25.14: a block zoom drawn up to the next one kept
            # 5.25.14 (run 21, item 61): inside the layer's own zooms (zoom_range): the blocks drew below the zoom the footprints were given
            c["minzoom"], c["maxzoom"] = max(lo_, float(L.get("minzoom", 0))), min(hi_ + 1, float(L.get("maxzoom", 24)))
            if c["minzoom"] >= c["maxzoom"]:
                continue
            c.setdefault("metadata", {})["gm:lod"] = z
            out.append(c)
        top = copy.deepcopy(L)
        if lod_info["zooms"]:
            top["minzoom"] = max(top.get("minzoom", 0), lod_info["top"])
        out.append(top)
    return out


PERIOD_CLUSTER_MAX = 3_000_000          # points x periods: past this a layer on the time slider is not clustered (the baking would take minutes)


def bake_period_clusters(lon, lat, t, n_periods: int, cumulative: bool, zooms, colors=None) -> dict:
    """1.11.0: {z: GeoDataFrame} of clusters for a layer on the time slider: one cluster set per period, made from the points that period
    shows (a cumulative slider: every point up to it), each cluster carrying `_per`, its period. The page shows the set of the period the
    slider is on, so a count is always the count of what is on the map then."""
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    lon, lat, t = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float), np.asarray(t)
    out: dict = {}
    for p in range(int(n_periods)):
        m = ((t >= 0) & (t <= p)) if cumulative else (t == p)
        if not m.any():
            continue
        for z, g in bake_clusters(lon[m], lat[m], zooms, None if colors is None else [c for c, k in zip(colors, m) if k]).items():
            g = g.copy()
            g["_per"] = p
            out.setdefault(z, []).append(g)
    return {z: gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:4326") for z, parts in out.items()}


THIN_CELL_PX = (3, 4, 6, 9)          # of dots this close on the screen only the topmost is seen; the first that lets every tile hold what is left


def thinned(g3, zooms, minzoom_of) -> dict:
    """{zoom: the rows of a point layer that show there}: below the zoom where every point fits a tile, the dots that lie on another of their own
    colour, shape and period are left out, so the picture is the layer's own and no tile holds more than it can."""
    import numpy as np
    import pandas as pd
    x, y = np.asarray(g3.geometry.x), np.asarray(g3.geometry.y)
    kinds = {c: g3[c].astype(str).to_numpy() for c in ("_c", "_s", "_t", "_hl") if c in g3.columns}
    out = {}
    for z in zooms:
        for px in THIN_CELL_PX:
            cell = 2 * np.pi * 6378137.0 / (512 * 2 ** z) * px
            at = pd.DataFrame({"i": np.floor(x / cell), "j": np.floor(y / cell), **kinds})
            keep = np.flatnonzero(~at.duplicated(keep="last").to_numpy())
            if minzoom_of(g3.iloc[keep], z) <= z:
                out[z] = keep
                break
    return out


def tile_layer(lid: str, col: dict, kind: str, *, zmin: int, zmax: int, cluster: bool, scratch: Path, attribution: str | None,
               lod_cfg: dict | None = None, periods: dict | None = None) -> dict:
    """Write one large layer as an embedded PMTiles archive. Returns {key, path, bytes, layers: {source layer: {features, minzoom, maxzoom,
    kind, cluster}}, points_zoom, notes}. Zooms are MapLibre zooms (512-pixel tiles). 1.6.0: a polygon layer with `lod_cfg` (its extrude block
    or its `lod` block, lod not off) gets a level-of-detail pyramid (lod_tile_layer)."""
    import numpy as np
    import tiles_out as to
    if kind == "polygon" and lod_cfg and lod_cfg.get("lod") != "off":
        return lod_tile_layer(lid, col, zmin=zmin, zmax=zmax, scratch=scratch, attribution=attribution, cfg=lod_cfg)
    if kind == "line" and not periods and (lod_cfg is None or lod_cfg.get("lod") != "off"):
        r = line_lod_tile_layer(lid, col, zmin=zmin, zmax=zmax, scratch=scratch, attribution=attribution)      # 5.14.0 (C8)
        if r is not None:
            return r
    gdf = collection_gdf(col)
    notes = []
    name = to.safe_layer_name(lid)
    layers = {name: gdf}
    zooms = {name: (zmin, zmax)}
    pz = lod = None
    if kind == "point":
        lon = np.asarray(gdf.geometry.x)
        lat = np.asarray(gdf.geometry.y)
        g3 = gk.measure(gdf, "EPSG:3857")
        pz = points_zoom(lon, lat, zmin, zmax) if cluster else zmin
        dz, _worst = to.dense_minzoom(g3, "point", pz, zmax)
        stand = {} if cluster or dz <= pz else thinned(g3, range(pz, dz), lambda part, z: to.dense_minzoom(part, "point", z, zmax)[0])
        for z, rows in stand.items():
            layers[f"{name}_lod{z}"], zooms[f"{name}_lod{z}"] = gdf.iloc[rows], (z, z)
        if stand:
            lod = {"top": dz, "zooms": sorted(stand), "kind": "point"}
            notes.append(f"layer '{lid}': every point from zoom {dz + 1} (page numbering); below it, one dot for those that would lie on it: "
                         + ", ".join(f"{len(stand[z]):,} dots at {z + 1}" for z in sorted(stand)))
        elif dz > pz:
            notes.append(f"layer '{lid}': the points start at zoom {dz + 1} (page numbering), not {pz + 1}: below it one tile would hold over "
                         f"{to.TILE_FEATURES_POINTS:,} of them" + ("" if cluster else "; turn clustering on to show them as counts below that zoom"))
        first, pz = min(stand, default=dz), dz
        zooms[name] = (pz, min(zmax, pz + POINTS_EXTRA_ZOOMS))
        if cluster and pz > zmin:
            ccols = gdf["_c"].tolist() if "_c" in gdf.columns else None          # 5.20.0: clusters in their points' class colour
            baked = (bake_period_clusters(lon, lat, periods["t"], periods["n"], periods["cumulative"], range(zmin, pz), ccols) if periods
                     else bake_clusters(lon, lat, range(zmin, pz), ccols))
            for z, cg in baked.items():
                cn = f"{name}__c{z}"
                layers[cn] = cg
                zooms[cn] = (z, z)
    path = scratch / f"{name}.pmtiles"
    # 4.1.0: a layer on a period slider is judged a period at a time, and its tiles may hold every period's features
    per_field = "_t" if (periods and not periods.get("cumulative") and kind != "point" and "_t" in gdf.columns) else None
    rep = to.write_pmtiles(layers, path, minzoom=min(z[0] for z in zooms.values()), maxzoom=max(z[1] for z in zooms.values()),
                           simplify=kind != "point", attribution=attribution, name=lid, description=f"layer {lid} of a web map page",
                           layer_zooms=zooms, check=False, period_field=per_field, mvt_limits=LOD_MVT_LIMITS if per_field else None)
    if len(rep["paths"]) != 1:
        raise StyleError(f"layer '{lid}': GDAL's tiling call is not reachable here, so the layer cannot go into one PMTiles archive")
    info = {}
    for k, v in rep["layers"].items():
        info[k] = {"features": int(v["features"]), "minzoom": int(v["minzoom"]), "maxzoom": int(v["maxzoom"]), "kind": v["kind"],
                   **({"cluster": False, "lod": k != name, "points": int(v["features"])} if lod or k == name else {"cluster": True, "points": int(layers[k]["point_count"].sum())})}
        if periods and info[k]["cluster"]:                # per period: the counts of one period add up to the points that period shows
            info[k]["by_period"] = {int(p): int(c) for p, c in layers[k].groupby("_per")["point_count"].sum().items()}
    notes += [n for n in rep["notes"] if "top zoom" not in n]
    return {"key": f"gm-{name}", "path": str(path), "bytes": int(rep["bytes"]), "layers": info, "points_zoom": first if lod else pz, "source_layer": name,
            "zmin": min(i["minzoom"] for i in info.values()), "zmax": max(i["maxzoom"] for i in info.values()), "notes": notes, **({"lod": lod} if lod else {})}


def first_zoom(col: dict, kind: str, zmin: int, zmax: int) -> int:
    """The zoom a layer's tiles would start at (tiles_out.dense_minzoom), without writing them."""
    import tiles_out as to
    return int(to.dense_minzoom(gk.measure(collection_gdf(col), "EPSG:3857"), kind, zmin, zmax)[0])


def b64_file(path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


# ---------------------------------------------------------------------------------------------------------------- style
def _num(v, nd=3):
    return round(float(v), nd)


def _meta(layer: str, role: str, **kw) -> dict:
    return {"gm:layer": layer, "gm:role": role, **kw}



def _scaled(v, k: float):
    if isinstance(v, list) and v and str(v[0]).startswith("interpolate"):          # the zoom stays the outermost expression, as the style needs it
        return [_scaled(x, k) if i >= 4 and i % 2 == 0 else x for i, x in enumerate(v)]
    return v * k if isinstance(v, (int, float)) else ["*", v, k]


def highlight_passes(layers: list[dict], hl: dict) -> list[dict]:
    """Each drawn layer twice: the rest (`_hl` 0) faded to hl.rest of its opacity, or in its held-back colour (`_cr`), then the highlighted features (`_hl` 1) with widths and radii
    hl.size larger, or, where the rest is kept as it is, with the edge hl.edge names. Both keep the layer's metadata, so the opacity slider
    still moves both; a numeric opacity stays numeric for it."""
    import copy
    rest, top = [], []
    for L in layers:
        r, t = copy.deepcopy(L), copy.deepcopy(L)
        r["id"] = L["id"] + "--rest"
        for lay, cond in ((r, ["==", ["get", "_hl"], 0]), (t, ["!=", ["get", "_hl"], 0])):
            lay["filter"] = ["all", lay["filter"], cond] if lay.get("filter") else cond
        for prop, v in list(r.get("paint", {}).items()):
            if prop.endswith("-opacity"):
                r["paint"][prop] = round(float(v) * hl["rest"], 3) if isinstance(v, (int, float)) else ["*", v, hl["rest"]]
            elif hl.get("ink") and isinstance(v, list) and v[:2] == ["coalesce", ["get", "_c"]]:
                r["paint"][prop] = ["coalesce", ["get", "_cr"], *v[1:]]                # solid in the colour it has when it is held back
        if r.get("paint") and not any(p.endswith("-opacity") for p in r["paint"]):
            key = {"line": "line-opacity", "fill": "fill-opacity", "circle": "circle-opacity"}.get(r.get("type"))
            if key:
                r["paint"][key] = hl["rest"]
        areas = (L.get("metadata") or {}).get("gm:edge")
        if hl.get("size", 1) != 1 and not areas:
            for part, prop in (("paint", "line-width"), ("paint", "circle-radius"), ("layout", "icon-size")):
                if prop in t.get(part, {}):
                    t[part][prop] = _scaled(t[part][prop], hl["size"])
        if hl.get("edge") and areas:
            t["paint"].update({"line-color": hl["edge"]["color"], "line-width": _num(hl["edge"]["weight"])})
        if L["id"].endswith("--casing"):          # what is held back has no casing
            top.append(t)
            continue
        rest.append(r)
        top.append(t)
    return rest + top

def zoom_ranged(layers: list[dict], zr: dict | None) -> list[dict]:
    """5.25.14 (run 21, item 61): a layer's `zoom_range` (page zooms) on each of its style layers, inside any zooms they already have: the
    hexagons that hand over to their footprints as the reader zooms in. MapLibre zooms are page zooms less one."""
    if not zr:
        return layers
    out = []
    for L in layers:
        L = dict(L)
        if zr.get("min") is not None:
            L["minzoom"] = max(float(L.get("minzoom", 0)), ml_zoom(zr["min"]))
        if zr.get("max") is not None:
            L["maxzoom"] = min(float(L.get("maxzoom", 24)), ml_zoom(zr["max"]))
        out.append(L)
    return out


SHAPE_ICON_PX = limits.get("shape_icon_px")            # at icon-size 1 (engine-maplibre.js, images)


def edge_width(s: dict):
    """The width of an area's edge: from its width at zoom 0 (this engine's zoom 0 is a world twice as wide) it doubles with the zoom up to its
    full width; an outline never gets thinner than `edgeMin`."""
    full, at0, least = float(s["weight"]), 2 * float(s.get("edge0") or 0), float(s.get("edgeMin") or 0)
    if not 0 < at0 < full or least >= full:
        return _num(full)
    start = max(at0, least)
    return ["interpolate", ["exponential", 2], ["zoom"], _num(math.log2(start / at0), 4), round(start, 5), _num(math.log2(full / at0), 4), _num(full)]


def dashes(px: str, width) -> list:
    """A dash list in CSS pixels in the unit of MapLibre's line-dasharray, the line's width."""
    w = max(float(width), 0.1)
    return [_num(float(v) / w, 2) for v in str(px).split()]


def by_value(layer: dict, prop: str, values: list, change) -> list[dict]:
    """A style layer for the features without a property and one for each value of it, where a paint takes a plain number and not an
    expression (a strength the opacity slider multiplies, a dash list). `change(layer, value)` sets what the value changes."""
    import copy
    if not values:
        return [layer]

    def only(lay, cond):
        lay["filter"] = ["all", lay["filter"], cond] if lay.get("filter") else cond
        return lay
    out = [only(copy.deepcopy(layer), ["!", ["has", prop]])]
    for i, v in enumerate(values):
        one = only({**copy.deepcopy(layer), "id": f"{layer['id']}{prop}{i}"}, ["==", ["get", prop], v])
        change(one, v)
        out.append(one)
    return out


def data_layers(d: dict, src: str, source_layer: str | None, t: dict, *, visible: bool, cluster: dict | None, label_field: str | None, label_zoom: float = 0,
                tiled: dict | None) -> tuple[list[dict], list[dict]]:
    """(drawn layers, symbol layers) for one page layer. Symbol layers (point collision boxes, feature labels, cluster counts) go above the
    place names so the names are placed after them and avoid them."""
    s = d["style"]
    vis = {"visibility": "visible" if visible else "none"}
    sl = {"source-layer": source_layer} if source_layer else {}
    lid = d["id"]
    base, syms = [], []
    op = _num(s.get("opacity", 1) if s.get("opacity") is not None else 1)
    if d["kind"] == "polygon":
        fill = {"id": f"{lid}--fill", "type": "fill", "source": src, **sl, "layout": dict(vis), "metadata": _meta(lid, "data"),
                "paint": {"fill-color": ["coalesce", ["get", "_c"], s["fill"]], "fill-opacity": _num(s.get("fillOpacity", 1))}}

        def fainter(lay, v):
            lay["paint"]["fill-opacity"] = _num(float(s.get("fillOpacity", 1)) * float(v))
        base += by_value(fill, "_o", s.get("strengths") or [], fainter)
        if d.get("poleEdges"):
            # 5.25.11 (run 17, item 50 issue an): an area round a pole is filled from its plane polygon, cut along 180 and closed on the pole;
            # its outline is its own rings (the `_pe` line features), so neither cut is drawn
            for f in base:
                f["filter"] = ["all", ["!", ["has", "_pe"]], f["filter"]] if f.get("filter") else ["!", ["has", "_pe"]]
        if s.get("weight", 0) > 0:
            ln = {"id": f"{lid}--line", "type": "line", "source": src, **sl, "layout": {**vis, "line-join": "round"}, "metadata": _meta(lid, "data", **{"gm:edge": 1}),
                  "paint": {"line-color": ["coalesce", ["get", "_c"], s["stroke"]] if s.get("edgeInFill") else s["stroke"], "line-width": edge_width(s), "line-opacity": op,
                            **({"line-dasharray": dashes(s["dash"], s["weight"])} if s.get("dash") else {})}}
            if d.get("poleEdges"):
                ln["filter"] = ["!=", ["get", "_pc"], 1]
            base.append(ln)
        if label_field:
            # 5.25.7 (run 16, issue 47-17): `labels: [{layer, field}]` on an area layer (district numbers) is drawn on the page as in print;
            # 5.25.6 labelled point layers only. 5.25.13 (run 20, issue 60-27): from one point a feature (the page's `<id>--lpt` source)
            lsrc, lsl = (f"{src}--lpt", {}) if not source_layer else (src, sl)
            syms.append({"id": f"{lid}--sym", "type": "symbol", "source": lsrc, **lsl, "metadata": _meta(lid, "label"),
                         "minzoom": ml_zoom(label_zoom) if label_zoom else 0,
                         "layout": {**vis, "text-field": ["to-string", ["get", label_field]], "text-font": ["Inter SemiBold" if d.get("labelWeight", 400) >= 550 else "Inter Regular"],
                                    "text-size": 12, "symbol-placement": "point", "text-padding": 2, "text-optional": True,
                                    "symbol-sort-key": ["coalesce", ["get", "_sk"], 0]},
                         # 5.25.15 (run 22, item 66): the light ink on a dark class (`_ink`, webmap.label_inks)
                         "paint": {"text-color": d.get("labelColor") or ["case", ["has", "_ink"], t["background"], t["label"]],
                                   "text-halo-color": ["case", ["has", "_ink"], ["coalesce", ["get", "_c"], t["label"]], t["land"]],   # as in print: the class's own colour
                                   "text-halo-width": 1.5}})
    elif d["kind"] == "line":
        # 5.20.0 (run day 2, item 6): a graduated line's own width (`_w`), as the print draws each class wider
        lw = ["coalesce", ["get", "_w"], _num(s["weight"])] if s.get("graduated") else _num(s["weight"])
        paint = {"line-color": ["coalesce", ["get", "_c"], s["stroke"]], "line-width": lw, "line-opacity": op}
        if s.get("dash"):
            paint["line-dasharray"] = dashes(s["dash"], s["weight"])
        if d.get("contour"):                         # index contours heavier and darker, as on paper (TODO M12)
            c = d["contour"]
            paint["line-color"] = ["case", ["==", ["get", "_i"], 1], c["index_stroke"], s["stroke"]]
            paint["line-width"] = ["case", ["==", ["get", "_i"], 1], _num(c["index_weight"]), _num(s["weight"])]
        if s.get("casing"):                           # 0.22.0: the print's casing, a wider land-coloured line under the data line
            c_ = s["casing"]
            cw = (["+", ["coalesce", ["get", "_w"], _num(s["weight"])], _num(float(c_["weight"]) - float(s["weight"]))] if s.get("graduated")
                  else _num(c_["weight"]))
            base.append({"id": f"{lid}--casing", "type": "line", "source": src, **sl, "layout": {**vis, "line-join": "round", "line-cap": "round"},
                         "metadata": _meta(lid, "data"), "paint": {"line-color": c_["color"], "line-width": cw, "line-opacity": _num(c_["opacity"])}})

        def dashed(lay, v):
            lay["paint"]["line-dasharray"] = dashes(v, s["weight"])
        base += by_value({"id": f"{lid}--line", "type": "line", "source": src, **sl, "layout": {**vis, "line-join": "round", "line-cap": "round"},
                          "metadata": _meta(lid, "data"), "paint": paint}, "_d", s.get("dashes") or [], dashed)
        if label_field and not (d.get("contour") and d["contour"].get("labels")):
            # names set along their line and beside it, as in print, not across it
            syms.append({"id": f"{lid}--sym", "type": "symbol", "source": src, **sl, "metadata": _meta(lid, "label"), "minzoom": ml_zoom(label_zoom) if label_zoom else 0,
                         "layout": {**vis, "symbol-placement": "line", "text-field": ["to-string", ["get", label_field]],
                                    "text-font": ["Inter SemiBold" if d.get("labelWeight", 400) >= 550 else "Inter Regular"], "text-size": 12, "symbol-spacing": 360,
                                    "text-max-angle": 30, "text-keep-upright": True, "text-padding": 4, "text-optional": True, "text-anchor": "bottom",
                                    "text-offset": [0, _num(-0.15 - float(s["weight"]) / 24)], "symbol-sort-key": ["coalesce", ["get", "_sk"], 0]},
                         "paint": {"text-color": d.get("labelColor") or t["label"], "text-halo-color": t["land"], "text-halo-width": 1.5}})
        if d.get("contour") and d["contour"].get("labels"):
            syms.append({"id": f"{lid}--elev", "type": "symbol", "source": src, **sl, "minzoom": ml_zoom(d["contour"]["label_zoom"]),
                         "filter": ["==", ["get", "_i"], 1], "metadata": _meta(lid, "label"),
                         "layout": {**vis, "symbol-placement": "line", "text-field": ["to-string", ["get", "_e"]], "text-font": ["Inter Regular"],
                                    "text-size": 10, "symbol-spacing": 320, "text-max-angle": 30, "text-keep-upright": True},
                         "paint": {"text-color": d["contour"]["index_stroke"], "text-halo-color": t["land"], "text-halo-width": 1.5}})
    elif d["kind"] == "point":
        unclustered = ["!", ["has", "point_count"]]
        radius = ["coalesce", ["get", "_r"], _num(s["radius"])]
        pt_filter = unclustered if cluster else None
        rim = float(s.get("pointWeight", 1))            # a circle's stroke lies outside its radius here, and half inside it on the sheet and in the key
        edge = ["coalesce", ["get", "_c"], s["stroke"]] if s.get("edgeInFill") else s["stroke"]
        inner = ["max", ["-", radius, _num(rim / 2)], 0.3] if rim else radius
        circ = {"id": f"{lid}--pt", "type": "circle", "source": src, **sl, "layout": dict(vis), "metadata": _meta(lid, "data"),
                # 5.24.0 (audit PAR-05): the outline at the layer's own strength (a supporting layer's points are quiet all through)
                "paint": {"circle-radius": inner, "circle-color": ["coalesce", ["get", "_c"], s["fill"]], "circle-opacity": _num(s.get("fillOpacity", POINT_OPACITY)),
                          "circle-stroke-color": edge, "circle-stroke-width": _num(rim),
                          "circle-stroke-opacity": op}}
        if pt_filter:
            circ["filter"] = pt_filter
        if (dense := s.get("dense")) and not cluster:   # a crowd of dots opens small and doubles with each zoom step, as the space between them does
            z0, k = ml_zoom(dense["zoom"]), float(dense["k"])
            for prop, full in (("circle-radius", inner), ("circle-stroke-width", _num(rim))):
                circ["paint"][prop] = ["interpolate", ["exponential", 2], ["zoom"], _num(z0), full * k if isinstance(full, (int, float)) else ["*", _num(k), full],
                                       _num(z0 + math.log2(1 / k)), full]
        own_clusters = bool(cluster and cluster.get("geojson"))     # 1.12.0: per-period clusters of a GeoJSON layer, in their own source
        if own_clusters:
            circ.pop("filter", None)
            pt_filter = None
            circ["minzoom"] = int(cluster["points_zoom"])
        if tiled:
            circ["minzoom"] = tiled["points_zoom"]
        if s.get("pointer"):
            # 1.14.0: points with a heading (`_rot`, compass degrees) are drawn as the print map's pointer, turned with the
            # map, so the direction of travel reads on the page too; points without one stay dots
            has = ["has", "_rot"]
            circ["filter"] = ["all", ["!", has], circ["filter"]] if circ.get("filter") else ["!", has]
            ptr = {"id": f"{lid}--dir", "type": "symbol", "source": src, **sl, "metadata": _meta(lid, "data"),
                   "filter": ["all", has, pt_filter] if pt_filter else has,
                   "layout": {**vis, "icon-image": "gm-pointer", "icon-size": ["/", ["*", 2, radius], 11], "icon-rotate": ["get", "_rot"],
                              "icon-rotation-alignment": "map", "icon-pitch-alignment": "map", "icon-allow-overlap": True,
                              "icon-ignore-placement": True, "icon-anchor": "center"},
                   "paint": {"icon-color": ["coalesce", ["get", "_c"], s["fill"]], "icon-opacity": _num(s.get("fillOpacity", POINT_OPACITY)),
                             "icon-halo-color": s["stroke"], "icon-halo-width": _num(max(0.5, float(s.get("pointWeight", 1)) * 0.75))}}
            for k in ("minzoom",):
                if k in circ:
                    ptr[k] = circ[k]
            base.append(circ)
            base.append(ptr)
        else:
            base.append(circ)
        if s.get("svgIcons"):
            # 5.23.0 (map-types spec T2, T5): a chart or an arrow per feature, the image its `_icon` names (the engine loads each `_svg`); an
            # arrow is turned by `_rot` with the map; a vector field's densities are three layers, each shown from its own zoom (gm:tier)
            hi_ = ["to-boolean", ["coalesce", ["get", "_icon"], ""]]
            circ["filter"] = ["all", ["!", hi_], circ["filter"]] if circ.get("filter") else ["!", hi_]
            lay_ = {**vis, "icon-image": ["get", "_icon"], "icon-allow-overlap": True, "icon-ignore-placement": True, "icon-anchor": "center",
                    "icon-rotate": ["coalesce", ["get", "_rot"], 0], "icon-rotation-alignment": "map"}
            for k_ in ((0, 1, 2) if s.get("zoomTiers") else (None,)):
                f_ = ["all", hi_, ["==", ["coalesce", ["get", "_zt"], 0], k_]] if k_ is not None else hi_
                ic = {"id": f"{lid}--svg" + (f"-{k_}" if k_ is not None else ""), "type": "symbol", "source": src, **sl,
                      "metadata": _meta(lid, "data", **({"gm:tier": k_} if k_ is not None else {})),
                      "filter": ["all", f_, pt_filter] if pt_filter else f_, "layout": dict(lay_)}
                if "minzoom" in circ:
                    ic["minzoom"] = circ["minzoom"]
                base.append(ic)
        if s.get("shapes"):
            # 5.20.0 (run day 2, item 4): points with a shape of their own (`_s`: square, triangle, diamond, cross; summits as triangles) are the
            # page's SDF shape icons at the dot's size, filled and outlined as the dot; the rest stay dots
            hs_ = ["has", "_s"]
            circ["filter"] = ["all", ["!", hs_], circ["filter"]] if circ.get("filter") else ["!", hs_]
            shp = {"id": f"{lid}--shape", "type": "symbol", "source": src, **sl, "metadata": _meta(lid, "data"),
                   "filter": ["all", hs_, pt_filter] if pt_filter else hs_,
                   "layout": {**vis, "icon-image": ["concat", "gm-shape-", ["get", "_s"]], "icon-size": ["/", inner, SHAPE_ICON_PX],
                              "icon-allow-overlap": True, "icon-ignore-placement": True, "icon-anchor": "center"},
                   "paint": {"icon-color": ["coalesce", ["get", "_c"], s["fill"]], "icon-opacity": _num(s.get("fillOpacity", POINT_OPACITY)),
                             "icon-halo-color": edge, "icon-halo-width": _num(rim)}}
            if "minzoom" in circ:
                shp["minzoom"] = circ["minzoom"]
            base.append(shp)
        # the collision layer: an invisible box per point (so the place names avoid the data's symbols) and the feature label beside it
        lay = {**vis, "icon-image": "gm-box", "icon-size": ["/", ["*", 2, radius], 8], "icon-allow-overlap": True, "icon-ignore-placement": False,
               "icon-padding": 0}
        paint = {"icon-opacity": 0}
        if label_field:
            lay.update({"text-field": ["step", ["zoom"], "", ml_zoom(label_zoom), ["to-string", ["get", label_field]]],
                        "text-font": ["Inter SemiBold" if d.get("labelStrong") else "Inter Regular"], "text-size": LABEL_PX,
                        # 5.25.11 (run 18, issue 54-20): a name that crossed another on its right was dropped; it may sit on any side
                        "text-variable-anchor": ["left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"], "text-justify": "auto",
                        "text-radial-offset": ["max", LABEL_GAP_EM, ["/", ["+", radius, _num(rim / 2 + 2.5)], LABEL_PX]], "text-optional": True, "text-padding": 2,
                        # 5.27.0 (first pass): the names of the largest first (`_sk`, webmap.name_order): Britain's third summit had none
                        "symbol-sort-key": ["coalesce", ["get", "_sk"], 0]})
            if d.get("d3") == "mast" or d.get("mast"):
                lay["text-variable-anchor"] = ["bottom"]       # a pole's name stands over it: beside it, a name crossed onto the stadium it stands round
            if d.get("labelAlone"):
                for k_ in ("text-variable-anchor", "text-radial-offset", "text-justify"):
                    lay.pop(k_)
                lay["text-anchor"] = "center"
            paint.update({"text-color": d.get("labelColor") or t["label"], "text-halo-color": t["land"], "text-halo-width": 1.5})
        sym = {"id": f"{lid}--sym", "type": "symbol", "source": src, **sl, "layout": lay, "paint": paint, "metadata": _meta(lid, "label")}
        if pt_filter:
            sym["filter"] = pt_filter
        if tiled:
            sym["minzoom"] = tiled["points_zoom"]
        elif own_clusters:
            sym["minzoom"] = int(cluster["points_zoom"])
        if label_field and not d.get("labelAlone"):
            # 5.29.0 (73-14): MapLibre sets a layer's names one by one, each clear only of the marks before it, so a name could lie on the next dot: every
            # dot takes its room first, in a layer of its own above all names (style_of)
            box = {k: lay.pop(k) for k in [k for k in lay if k.startswith("icon-")]}
            paint.pop("icon-opacity")
            syms.append({**sym, "id": f"{lid}--room", "layout": {**vis, **box}, "paint": {"icon-opacity": 0}, "metadata": _meta(lid, "room")})
        syms.append(sym)
        if cluster:
            ccol = cluster["fill"]
            ctext = cluster["text"]
            cls_ = cluster.get("classes") or []
            cstroke, cwidth = cluster["stroke"], 1.5
            if cls_:
                # 5.20.0 (run day 2, item 5): a cluster of a classed layer takes the colour of most of its points (BEAD unserved and underserved
                # read apart before the points stand alone): MapLibre's own clusters count each class (clusterProperties c0, c1, ...), baked
                # clusters carry the colour as `_c`; the count is written in the colour that reads on it
                if tiled or own_clusters:
                    ccol = ["coalesce", ["get", "_c"], cluster["fill"]]
                else:
                    ccol = majority_color(cls_, cluster["fill"])
                    if len(cls_) > 1:                # 5.23.3 (run day 9, item 27): a cluster that also holds another class rings in its smallest class
                        cstroke, cwidth = minority_ring(cls_, cluster["stroke"])
                tx = [x for c_ in cls_ for x in (c_["color"], c_["text"])]
                ctext = ["match", ccol, *tx, cluster["text"]] if isinstance(ccol, list) else cls_[0]["text"]
            steps = ["step", ["get", "point_count"], CLUSTER_PX[-1][1], *(v for least, r_ in reversed(CLUSTER_PX[:-1]) for v in (least, r_))]
            cdefs = []
            if tiled:                                # one source layer per zoom, each shown at its own zoom only
                for z in range(tiled["zmin"], tiled["points_zoom"]):
                    cdefs.append((f"{source_layer}__c{z}", z, z + 1, f"{lid}--cl{z}"))
            elif own_clusters:                       # 1.12.0: one collection, a set per period and zoom
                for z in range(int(cluster["zmin"]), int(cluster["points_zoom"])):
                    cdefs.append((None, z, z + 1, f"{lid}--cl{z}"))
            else:
                cdefs.append((None, None, None, f"{lid}--cl"))
            for csl, zlo, zhi, cid in cdefs:
                extra = {"source-layer": csl} if csl else {"filter": ["has", "point_count"]}
                per = {}
                if csl and cluster.get("periods"):   # 1.11.0: one cluster set per period; the slider picks the set (gm:period)
                    extra["filter"] = ["==", ["get", "_per"], int(cluster.get("period0") or 0)]
                    per = {"gm:period": 1}
                elif own_clusters:
                    extra = {"filter": ["all", ["==", ["get", "_z"], zlo], ["==", ["get", "_per"], int(cluster.get("period0") or 0)]]}
                    per = {"gm:period": 1, "gm:z": zlo}
                zr = {} if zlo is None else {"minzoom": zlo, "maxzoom": zhi}
                csrc = f"pc-{lid}" if own_clusters else src
                base.append({"id": cid, "type": "circle", "source": csrc, **extra, **zr, "layout": dict(vis), "metadata": {**_meta(lid, "cluster"), **per},
                             "paint": {"circle-color": ccol, "circle-radius": steps, "circle-opacity": POINT_OPACITY, "circle-stroke-color": cstroke,
                                       "circle-stroke-width": cwidth, "circle-stroke-opacity": 1}})
                syms.append({"id": cid + "-n", "type": "symbol", "source": csrc, **extra, **zr, "metadata": {**_meta(lid, "cluster-count"), **per},
                             "layout": {**vis, "text-field": ["get", "point_count_abbreviated"], "text-font": ["Inter SemiBold"], "text-size": 11,
                                        "text-allow-overlap": True, "text-ignore-placement": False, "icon-image": "gm-box",
                                        "icon-size": ["/", ["*", 2, steps], 8], "icon-allow-overlap": True, "icon-ignore-placement": False},
                             "paint": {"text-color": ctext, "icon-opacity": 0}})
    if s.get("highlight"):                    # 0.23.0: the print's highlight, as two passes over the same features (filters on _hl)
        base = highlight_passes(base, s["highlight"])
    if s.get("glow"):                         # 5.23.0 (map-types spec T4): circle-blur and line-blur layers under the layer, its own colours
        import glow
        w_ = ["coalesce", ["get", "_w"], _num(s["weight"])] if s.get("graduated") else _num(s.get("weight", 1))
        gl_ = glow.maplibre_layers(d, src, sl, vis, _meta(lid, "glow"), ["coalesce", ["get", "_r"], _num(s.get("radius", 3))], w_)
        for x in gl_:
            if tiled and d["kind"] == "point":
                x["minzoom"] = tiled["points_zoom"]
        base = gl_ + base
    return base, syms


CLUSTER_CLASSES_MAX = 8                 # 5.20.0: a classed point layer's clusters are coloured by class up to this many class colours


def cluster_properties(classes: list[dict]) -> dict:
    """5.20.0: MapLibre clusterProperties counting each class colour of a GeoJSON point layer (c0, c1, ...)."""
    return {f"c{i}": ["+", ["case", ["==", ["get", "_c"], c["color"]], 1, 0]] for i, c in enumerate(classes)}


def minority_ring(classes: list[dict], stroke: str) -> tuple:
    """5.23.3 (run day 9, item 27; run day 5): a cluster coloured by its majority hid a small class (operating mines among deposits); a
    cluster holding more than one class is ringed in the colour of the smallest class it holds, 3 px wide; one class keeps the plain edge.
    -> (circle-stroke-color, circle-stroke-width) expressions."""
    n = len(classes)
    present = ["+", *[["case", [">", ["get", f"c{i}"], 0], 1, 0] for i in range(n)]]
    smallest: list = ["case"]
    for i, c in enumerate(classes):
        smallest += [["all", [">", ["get", f"c{i}"], 0],
                      *[["any", ["==", ["get", f"c{j}"], 0], ["<" if j < i else "<=", ["get", f"c{i}"], ["get", f"c{j}"]]] for j in range(n) if j != i]], c["color"]]
    smallest += [stroke]
    return ["case", [">", present, 1], smallest, stroke], ["case", [">", present, 1], 3, 1.5]


def majority_color(classes: list[dict], fallback: str) -> list:
    """5.20.0: the colour of the class most of a cluster's points belong to (the first of equal counts)."""
    if len(classes) == 1:
        return classes[0]["color"]
    expr: list = ["case"]
    for i, c in enumerate(classes):
        expr += [["all", *[[">=", ["get", f"c{i}"], ["get", f"c{j}"]] for j in range(len(classes)) if j != i]], c["color"]]
    return expr + [fallback]


CITY_VIEW_ZOOM = 9.0             # MapLibre zoom from which a capital or a city fills the view: its name is drawn over the dots of the data


def names_layers(t: dict, admin_color: str, water_color: str, visible: bool, over_points: bool = False) -> list[dict]:
    """Place, water and admin names as symbol layers, one per tier, shown by Natural Earth's own zoom (the page's numbers, so MapLibre's
    zoom plus one), thinned by MapLibre's own collision pass, the higher tiers placed first. 5.25.16 (run 23, item 68): `over_points` (no data layer has labels of its
    own) draws a capital's or city's name over the data's dots once the view is a city's: 863 stops left no free place for "Oslo", so the
    page of Oslo never said where Oslo was."""
    vis = "visible" if visible else "none"
    zf = ["all", [">=", ["+", ["zoom"], 1], ["get", "min_zoom"]], ["<=", ["+", ["zoom"], 1], ["coalesce", ["get", "max_zoom"], 99]]]
    # 5.25.12 (56-17): reads on dark class fills; 5.29.0: light on a dark halo where the fill under the name is darker than the ink can stand
    halo = {"text-halo-color": ["case", ["==", ["get", "on"], 2], t["label"], t["land"]], "text-halo-width": 2.0, "text-halo-blur": 0.4}
    seen = lambda own: ["case", ["==", ["get", "on"], 2], t["background"], ["==", ["get", "on"], 1], t["label"], ["==", ["get", "out"], 1], admin_color, own]      # noqa: E731
    tiers = {
        "capital": {"font": "Inter SemiBold", "size": 12, "upper": True, "spacing": 0.06, "icon": "gm-dot-capital", "color": t["label"]},
        "city": {"font": "Inter SemiBold", "size": 12, "icon": "gm-dot", "color": t["label"]},
        "town": {"font": "Inter Regular", "size": 11, "icon": "gm-dot", "color": t["label"]},
        "village": {"font": "Inter Regular", "size": 10, "icon": "gm-dot", "color": t["label"]},
        # 5.25.14 (run 21, item 61): neighbourhood names, as the print draws them (spaced capitals, no dot)
        "hood": {"font": "Inter Regular", "size": 10, "upper": True, "spacing": 0.1, "color": t["label"]},
        "water": {"font": "Inter Regular", "size": 11, "color": water_color},
        "admin": {"font": "Inter Regular", "size": 11, "upper": True, "spacing": 0.16, "color": admin_color},
        "country": {"font": "Inter SemiBold", "size": 12, "spacing": 0.14, "color": admin_color},
        "country-own": {"font": "Inter SemiBold", "size": 12, "spacing": 0.14, "color": admin_color},      # drawn over the data's points, on its halo
        "country-wide": {"font": "Inter SemiBold", "size": 12, "spacing": 0.14, "color": admin_color},
    }
    first = ["any", ["has", "must"], ["has", "seat"]]     # a county's seat too, once the page is zoomed in to its points
    out = []
    for tier in NAME_TIERS:
        c = tiers[tier]
        lay = {"visibility": vis, "text-field": ["get", "name"], "text-font": [c["font"]], "text-size": c["size"], "symbol-sort-key": ["-", 0, ["get", "prio"]],
               "text-padding": 2, "text-max-width": 8}
        if c.get("upper"):
            lay["text-transform"] = "uppercase" if tier != "hood" else ["case", ["has", "asis"], "none", "uppercase"]
        if c.get("spacing"):
            lay["text-letter-spacing"] = c["spacing"]
        if c.get("icon"):
            lay.update({"icon-image": c["icon"], "icon-size": 1, "text-variable-anchor": ["left", "right", "top", "bottom"], "text-radial-offset": 0.45,
                        "text-justify": "auto"})
        if tier.startswith("country") or tier in ("admin", "hood"):  # 5.29.0: beside its point where the data stands on it
            lay.update({"text-variable-anchor": ["center", "top", "bottom", "left", "right"], "text-radial-offset": 1.0, "text-justify": "auto"})
        if tier == "country-own":
            lay = {k: v for k, v in lay.items() if k not in ("text-variable-anchor", "text-radial-offset")} | {"text-allow-overlap": True}
        if tier == "admin":                               # a whole name to one side of its point stands on the state next door
            lay.pop("text-variable-anchor"), lay.pop("text-radial-offset")
            lay["text-variable-anchor-offset"] = [v for at, x, y in (("center", 0, 0), ("top", 0, 1), ("bottom", 0, -1), ("top", 0, 2.2), ("bottom", 0, -2.2), ("center", 2, 0),
                                                                     ("center", -2, 0), ("top", 2, 1), ("top", -2, 1), ("bottom", 2, -1), ("bottom", -2, -1)) for v in (at, [x, y])]
        if tier == "water":                               # 5.29.0: a river's name stands beside its line, not across it
            lay.update({"text-anchor": ["case", ["==", ["get", "kind"], "river"], "bottom", "center"],
                        "text-offset": ["case", ["==", ["get", "kind"], "river"], ["literal", [0, -0.35]], ["literal", [0, 0]]]})
        if over_points and tier in ("capital", "city"):
            lay.update({k: ["step", ["zoom"], False, CITY_VIEW_ZOOM + (tier == "city"), True] for k in ("text-allow-overlap", "icon-allow-overlap")})
        out.append({"id": f"gm-names-{tier}", "type": "symbol", "source": "gm-names",
                    "filter": ["all", ["==", ["get", "tier"], tier.split("-")[0]], ["!", first],
                               *([["has", tier.split("-")[1]]] if "-" in tier else [["!", ["any", ["has", "wide"], ["has", "own"]]]] if tier == "country" else []), zf],
                    "layout": lay, "paint": {"text-color": seen(c["color"]), **halo, **({"text-opacity": ["case", ["==", ["get", "out"], 1], 0.7, 1]} if tier == "admin" else {})},
                    "metadata": _meta("gm-names", "names", tier=tier)})
    # 5.29.0: the capital and the largest towns of the subject have the first call on the room, before the data's own symbols, so the page of
    # Arizona's hospitals says where Phoenix is
    big = ["match", ["get", "tier"], ["capital", "city"]]
    out.append({"id": "gm-names-must", "type": "symbol", "source": "gm-names", "filter": ["all", first, zf],
                "layout": {"visibility": vis, "text-field": ["case", ["==", ["get", "tier"], "capital"], ["upcase", ["get", "name"]], ["get", "name"]],
                           "text-font": ["Inter SemiBold"], "text-size": [*big, 12, 11], "symbol-sort-key": ["-", 0, ["get", "prio"]], "text-padding": 2,
                           "text-max-width": 8, "icon-image": ["case", ["==", ["get", "tier"], "capital"], "gm-dot-capital", "gm-dot"], "icon-size": 1,
                           "text-variable-anchor": ["left", "right", "top", "bottom"], "text-radial-offset": 0.45, "text-justify": "auto"},
                "paint": {"text-color": seen(t["label"]), **halo}, "metadata": _meta("gm-names", "names", tier="must")})
    # 5.23.0 (map-types spec T10): names that fill their area: each its own size at the opening zoom (`fs` px at page zoom `fz`), doubled at
    # each zoom level in, and turned along its area (`rot`, with the map)
    fs_raw = lambda z: ["*", ["get", "fs"], ["^", 2, ["-", z + 1, ["get", "fz"]]]]         # noqa: E731 - MapLibre's zoom is the page's less one
    fs_at = lambda z: ["min", FIT_TEXT_MAX_PX, fs_raw(z)]                                  # noqa: E731 - MapLibre draws text under 255 px
    out.append({"id": "gm-names-fit", "type": "symbol", "source": "gm-names", "filter": ["all", ["==", ["get", "tier"], "fit"], zf],
                "layout": {"visibility": vis, "text-field": ["get", "name"], "text-font": ["Inter SemiBold"],
                           "text-size": ["interpolate", ["exponential", 2], ["zoom"], 0, fs_at(0), 22, fs_at(22)],
                           "text-rotate": ["get", "rot"], "text-rotation-alignment": "map", "text-max-width": 100, "symbol-sort-key": ["-", 0, ["get", "prio"]],
                           "text-padding": 2},
                "paint": {"text-color": ["case", ["==", ["get", "wet"], 1], water_color, t["label"]], **halo,          # too small to read at a zoom: not drawn (area_names.PAGE_MIN_PX)
                          "text-opacity": ["step", ["zoom"], *[x for z in range(23) for x in ((["case", ["<", fs_raw(z), 7], 0, 1],) if z == 0 else
                                                                                          (z, ["case", ["<", fs_raw(z), 7], 0, 1]))]]},
                "metadata": _meta("gm-names", "names", tier="fit")})
    # what the open chapter of a story singles out, by name: before every other name (engine: storyHighlight sets the chapter)
    out.append({"id": "gm-names-chapter", "type": "symbol", "source": "gm-names", "filter": ["==", ["get", "ch"], ""],
                "layout": {"visibility": vis, "text-field": ["get", "name"], "text-font": ["Inter SemiBold"], "text-size": 13, "text-max-width": 8, "text-padding": 2,
                           "text-allow-overlap": True, "text-anchor": ["case", ["has", "beside"], "left", "center"],
                           "text-offset": ["case", ["has", "beside"], ["literal", [0.8, 0]], ["literal", [0, 0]]]},
                "paint": {"text-color": t["label"], "text-halo-color": t["land"], "text-halo-width": 2.0, "text-halo-blur": 0.4},
                "metadata": _meta("gm-names", "names", tier="chapter")})
    return out


WATER_QUIET = [["!=", ["get", "kind"], "basin"], ["!=", ["get", "kind_detail"], "basin"], ["!=", ["get", "intermittent"], True],
               ["!=", ["get", "intermittent"], "yes"]]


def protomaps_layers(t: dict, src: str, visible: bool, group: str) -> list[dict]:
    """A quiet basemap from Protomaps vector tiles (schema v4: earth, landuse, water, roads, boundaries, places), in the brand's map colours."""
    vis = "visible" if visible else "none"
    m = lambda role: _meta(group, role)                          # noqa: E731
    roads_w = ["interpolate", ["linear"], ["zoom"], 5, 0.3, 10, 0.8, 14, 2.4]
    return [
        {"id": f"{group}--earth", "type": "fill", "source": src, "source-layer": "earth", "layout": {"visibility": vis}, "paint": {"fill-color": t["land"]}, "metadata": m("basemap")},
        # 4.1.0: dry basins, intermittent water and the generalized river polygons of the low zooms (the Salt River's dry bed
        # drew as broad lavender bands across Phoenix) are left out; rivers come in at zoom 10, where their outline is the river's own
        {"id": f"{group}--water", "type": "fill", "source": src, "source-layer": "water", "layout": {"visibility": vis},
         "filter": ["all", ["==", ["geometry-type"], "Polygon"], *WATER_QUIET, ["!=", ["get", "kind_detail"], "river"]],
         "paint": {"fill-color": t["water"]}, "metadata": m("basemap")},
        {"id": f"{group}--water-river", "type": "fill", "source": src, "source-layer": "water", "minzoom": 10, "layout": {"visibility": vis},
         "filter": ["all", ["==", ["geometry-type"], "Polygon"], *WATER_QUIET, ["==", ["get", "kind_detail"], "river"]],
         "paint": {"fill-color": t["water"]}, "metadata": m("basemap")},
        {"id": f"{group}--minor", "type": "line", "source": src, "source-layer": "roads", "minzoom": 11,
         "filter": ["in", ["get", "kind"], ["literal", ["minor_road", "other"]]], "layout": {"visibility": vis, "line-cap": "round", "line-join": "round"},
         "paint": {"line-color": t["frame"], "line-width": ["interpolate", ["linear"], ["zoom"], 11, 0.3, 15, 1.5], "line-opacity": 0.5}, "metadata": m("basemap")},
        {"id": f"{group}--major", "type": "line", "source": src, "source-layer": "roads",
         "filter": ["in", ["get", "kind"], ["literal", ["highway", "major_road"]]], "layout": {"visibility": vis, "line-cap": "round", "line-join": "round"},
         "paint": {"line-color": t["frame"], "line-width": roads_w, "line-opacity": 0.8}, "metadata": m("basemap")},
        {"id": f"{group}--bound", "type": "line", "source": src, "source-layer": "boundaries", "layout": {"visibility": vis},
         "paint": {"line-color": t["frame"], "line-width": 0.8, "line-dasharray": [3, 2]}, "metadata": m("basemap")},
        {"id": f"{group}--places", "type": "symbol", "source": src, "source-layer": "places", "filter": ["in", ["get", "kind"], ["literal", ["locality", "region"]]],
         "layout": {"visibility": vis, "text-field": ["get", "name"], "text-font": ["Inter Regular"], "text-size": 11, "symbol-sort-key": ["coalesce", ["get", "min_zoom"], 10],
                    "text-padding": 3},
         "paint": {"text-color": t["label"], "text-halo-color": t["land"], "text-halo-width": 1.5}, "metadata": m("basemap-label")},
    ]


# 1.10.0: the same quiet basemap from the two other common tile schemas. role -> (source layer, filter or None); a role a schema has no
# layer for is left out (OpenMapTiles and Shortbread carry no land layer: the page's water background is covered by a land-colour layer
# under the water, drawn as the map background of that basemap).
def _in(attr: str, values: list) -> list:
    return ["in", ["to-string", ["get", attr]], ["literal", values]]


VECTOR_SCHEMAS = {
    "openmaptiles": {"water": ("water", None), "minor": ("transportation", _in("class", ["tertiary", "minor"])),
                     "major": ("transportation", _in("class", ["motorway", "trunk", "primary", "secondary"])),
                     "bound": ("boundary", ["all", _in("admin_level", ["2", "3", "4"]), ["!=", ["to-string", ["get", "maritime"]], "1"]]),
                     "places": ("place", _in("class", ["city", "town", "state"])), "sort": "rank"},
    "shortbread": {"water": ("ocean", None), "water2": ("water_polygons", None), "minor": ("streets", _in("kind", ["tertiary", "unclassified", "residential"])),
                   "major": ("streets", _in("kind", ["motorway", "trunk", "primary", "secondary"])),
                   "bound": ("boundaries", ["all", _in("admin_level", ["2", "4"]), ["!=", ["to-string", ["get", "maritime"]], "true"]]),
                   "places": ("place_labels", _in("kind", ["capital", "state_capital", "city", "town"])), "sort": "population"},
}


def style_id_findings(st: dict) -> list[dict]:
    """3.7.0 (B14): MAP-WEB-046 (BLOCK) for a layer id that appears twice in the style. MapLibre refuses such a style
    without an error in the console, so the page stays a blank water colour."""
    from collections import Counter
    c = Counter(str(l.get("id")) for l in st.get("layers") or [])
    dup = sorted(k for k, n in c.items() if n > 1)
    if not dup:
        return []
    return [{"id": "MAP-WEB-046", "severity": "BLOCK", "detail": dup,
             "message": f"the page's map style has the layer id {', '.join(dup[:4])} more than once; MapLibre would refuse the style and draw nothing"}]


def vector_base_layers(t: dict, src: str, visible: bool, group: str, schema: str | None) -> list[dict]:
    """The basemap layers for a vector tile source in its own schema (Protomaps when the schema is not named)."""
    sc = VECTOR_SCHEMAS.get(schema or "")
    if sc is None:
        return protomaps_layers(t, src, visible, group)
    vis = "visible" if visible else "none"
    m = lambda role: _meta(group, role)                          # noqa: E731
    out = [{"id": f"{group}--earth", "type": "background", "layout": {"visibility": vis}, "paint": {"background-color": t["land"]}, "metadata": m("basemap")}]

    def add(role, kind, paint, layout=None, minzoom=None, key=None):
        if (key or role) not in sc:
            return
        layer, flt = sc[key or role]
        d = {"id": f"{group}--{key or role}", "type": kind, "source": src, "source-layer": layer, "layout": {"visibility": vis, **(layout or {})}, "paint": paint,
             "metadata": m("basemap-label" if kind == "symbol" else "basemap")}
        if flt:
            d["filter"] = flt
        if minzoom is not None:
            d["minzoom"] = minzoom
        out.append(d)

    round_ = {"line-cap": "round", "line-join": "round"}
    add("water", "fill", {"fill-color": t["water"]})
    add("water", "fill", {"fill-color": t["water"]}, key="water2")
    add("minor", "line", {"line-color": t["frame"], "line-width": ["interpolate", ["linear"], ["zoom"], 11, 0.3, 15, 1.5], "line-opacity": 0.5}, round_, 11)
    add("major", "line", {"line-color": t["frame"], "line-width": ["interpolate", ["linear"], ["zoom"], 5, 0.3, 10, 0.8, 14, 2.4], "line-opacity": 0.8}, round_)
    add("bound", "line", {"line-color": t["frame"], "line-width": 0.8, "line-dasharray": [3, 2]})
    add("places", "symbol", {"text-color": t["label"], "text-halo-color": t["land"], "text-halo-width": 1.5},
        {"text-field": ["get", "name"], "text-font": ["Inter Regular"], "text-size": 11, "text-padding": 3,
         "symbol-sort-key": (["coalesce", ["get", "rank"], 10] if sc["sort"] == "rank" else ["-", 0, ["coalesce", ["to-number", ["get", "population"]], 0]])})
    return out


def bundled_layers(bdefs: list[dict], detail_zoom: int, over: str | None = None) -> list[dict]:
    """The bundled background (Natural Earth countries, US states, lakes: the same data the print map draws) as fill and line layers, faded
    past the zoom where its generalized outlines stop being a position reference. `over`: the pieces laid again over that layer of the data."""
    out = []
    fade = ["step", ["zoom"], 1, ml_zoom(detail_zoom), 0.45]
    for b in bdefs:
        if b.get("over") != over:
            continue
        st, src = b["style"], b.get("data") or b["id"]
        views = {k: b[k] for k in ("within", "past", "near") if b.get(k)}                                      # those it is drawn in (page_ground, view.js)
        at = {**_meta("bundled", "bundled"), **({"gm:ground": views} if views else {}), **({"gm:over": over} if over else {})}
        hid = {"layout": {"visibility": "none"}} if b.get("past") else {}
        # 1.14.0: the fills keep their strength past the detail zoom and only the outlines fade. A faded land fill let the
        # page's water colour through, so land read as water. Detailed ground (b["detail"]) never fades.
        # Over the data it goes there: a generalized lake would hide what the data says of the shore.
        # An area with a cut edge (page_ground.features) is filled whole and stroked along its own outline only.
        if not b.get("lines"):
            out.append({"id": f"{b['id']}--fill", "type": "fill", "source": src, "filter": ["!", ["has", "_pe"]], "paint": {"fill-color": st["fillColor"], "fill-opacity": 1},
                        **({"maxzoom": ml_zoom(detail_zoom)} if over and not b.get("detail") else {}), "metadata": at, **hid})
        if st.get("weight", 0) > 0:
            out.append({"id": f"{b['id']}--line", "type": "line", "source": src, "filter": ["!", ["has", "_pc"]],
                        "paint": {"line-color": st["color"], "line-width": st["weight"], "line-opacity": 1 if b.get("detail") else fade},
                        "metadata": at, **hid})
    return out


def style(*, t: dict, bdefs: list[dict], base_defs: list[dict], defs: list[dict], tiles: dict, label_fields: dict,
          clusters: dict, names_on: bool, label_zoom: float = 0, admin_color: str, water_color: str, detail_zoom: int, dry_from: float | None = None) -> dict:
    """The MapLibre style of the page. GeoJSON sources carry `{"gm": id}` in place of their data; the page fills them from #gmap-data. The
    bundled background's credit is the attribution control's own text (customAttribution, as on the Leaflet page), so its sources carry none;
    a basemap source carries its provider's credit, which MapLibre shows while the basemap is on."""
    sources: dict = {}
    layers: list[dict] = [{"id": "gm-water", "type": "background", "paint": {"background-color": t["water"] if dry_from is None else ["step", ["zoom"], t["water"], dry_from, t["land"]]},
                           "metadata": _meta("bundled", "bundled")}]
    for b in (b for b in bdefs if not b.get("over")):
        # 5.25.17 (run 24, item 70): MapLibre's own simplifying crossed a marsh coast with itself, and a wedge of James Island was drawn as water; the
        # ground is generalized for the page already (page_ground.DETAIL_MAX_KB), so it is drawn as it is
        sources[b["id"]] = {"type": "geojson", "data": {"gm": b["id"]}, "attribution": "", "maxzoom": 12, "tolerance": 0}
    layers += bundled_layers(bdefs, detail_zoom)
    first = base_defs[0]["id"] if base_defs else "bundled"
    for b in base_defs:
        on = b["id"] == first
        if b["mode"] == "tiles":
            sources[f"base-{b['id']}"] = {"type": "raster", "tiles": [b["url"]], "tileSize": int(b.get("tileSize") or 256), "maxzoom": int(b["nativeMaxZoom"]) + (1 if int(b.get("tileSize") or 256) == 512 else 0),
                                          "minzoom": int(b.get("nativeMinZoom") or 0), "attribution": b.get("attribution") or ""}
            layers.append({"id": f"base-{b['id']}", "type": "raster", "source": f"base-{b['id']}", "layout": {"visibility": "visible" if on else "none"},
                           "metadata": _meta(f"base:{b['id']}", "basemap")})
            if b.get("treatment"):                         # 0.22.0: greyed, and see-through over the land colour, as on paper
                layers[-1]["paint"] = {"raster-saturation": -_num(b["treatment"]["grayscale"]), "raster-opacity": _num(b["treatment"]["opacity"])}
                if b["treatment"].get("brightness"):          # 5.23.0 (map-types spec T4): basemap.treatment night, darkened
                    layers[-1]["paint"]["raster-brightness-max"] = _num(b["treatment"]["brightness"])
        elif b["mode"] in ("vector", "vector-file"):
            sources[f"base-{b['id']}"] = ({"type": "vector", "tiles": [b["url"]], "maxzoom": int(b["nativeMaxZoom"]), "attribution": b.get("attribution") or ""}
                                          if b["mode"] == "vector" else {"type": "vector", "url": b["url"], "attribution": b.get("attribution") or ""})
            layers += vector_base_layers(t, f"base-{b['id']}", on, f"base:{b['id']}", b.get("schema"))
    syms: list[dict] = []
    after: str | None = None
    for d in [*defs, None]:
        if after:
            layers += bundled_layers(bdefs, detail_zoom, after)
        if d is None:
            break
        after = d["id"]
        if d["kind"] == "live":                            # 0.15.0: a live service layer, fetched by the viewer's browser from its one host
            sid = f"live-{d['id']}"
            on = "visible" if d["visible"] else "none"
            if d["raster"]:
                sources[sid] = {"type": "raster", "tiles": [d["url"]], "tileSize": 256, "minzoom": int(d.get("minzoom") or 0), "maxzoom": int(d.get("maxzoom") or 19),
                                "attribution": d.get("credit") or ""}
                layers.append({"id": f"{d['id']}--img", "type": "raster", "source": sid, "layout": {"visibility": on},
                               "paint": {"raster-opacity": _num(d.get("opacity", 1)), "raster-fade-duration": 0}, "metadata": _meta(d["id"], "image")})
                continue
            if d["live"] == "mvt":
                sources[sid] = {"type": "vector", "tiles": [d["url"]], "minzoom": int(d.get("minzoom") or 0), "maxzoom": int(d.get("maxzoom") or 14),
                                "attribution": d.get("credit") or ""}
                b, s = data_layers({**d, "kind": d["geometry"]}, sid, d["source_layer"], t, visible=d["visible"], cluster=None, label_field=None, tiled=None)
            else:
                sources[sid] = {"type": "geojson", "data": d["url"], "attribution": d.get("credit") or ""}
                b, s = data_layers({**d, "kind": d["geometry"]}, sid, None, t, visible=d["visible"], cluster=None, label_field=None, tiled=None)
            layers += b
            syms += s
            continue
        if d["kind"] == "image":
            sid = f"img-{d['id']}"
            b = d["bounds"]                                    # [[south, west], [north, east]]
            s, w, n, e = b[0][0], b[0][1], b[1][0], b[1][1]
            sources[sid] = {"type": "image", "url": f"gmimg://{d['id']}", "coordinates": [[w, n], [e, n], [e, s], [w, s]]}
            seen = _num(d.get("opacity", 1))
            if d.get("fade"):
                seen = ["interpolate", ["linear"], ["zoom"], ml_zoom(d["fade"][0]), seen, ml_zoom(d["fade"][1]), 0]
            layers.append({"id": f"{d['id']}--img", "type": "raster", "source": sid, "layout": {"visibility": "visible" if d["visible"] else "none"},
                           "paint": {"raster-opacity": seen, "raster-fade-duration": 0}, "metadata": _meta(d["id"], "image")})
            continue
        tl = tiles.get(d["id"])
        if tl:
            sid = f"tiles-{d['id']}"
            sources[sid] = {"type": "vector", "url": f"pmtiles://{tl['key']}", "attribution": ""}
            sl = tl["source_layer"]
        else:
            sid = f"data-{d['id']}"
            # 5.25.17 (run 24, item 71): simplified by MapLibre, an ocean of 15,000 points and 182 islands crossed itself at one zoom and covered East
            # Antarctica; a polygon layer is drawn as the page carries it (it was simplified for the page already)
            src = {"type": "geojson", "data": {"gm": d["id"]}, "attribution": "", "tolerance": 0 if d["kind"] == "polygon" else 0.3}
            if clusters.get(d["id"]) and clusters[d["id"]].get("geojson"):
                # 1.12.0: a layer on the time slider: its clusters are a small collection of their own, one set per period and zoom
                sources[f"pc-{d['id']}"] = {"type": "geojson", "data": {"gm": clusters[d["id"]]["geojson"]}, "attribution": ""}
            elif clusters.get(d["id"]):
                c = clusters[d["id"]]
                src.update({"cluster": True, "clusterRadius": CLUSTER_RADIUS_PX, "clusterMaxZoom": max(0, int(c["points_zoom"]) - 1)})
                if c.get("classes"):                  # 5.20.0: each class counted in every cluster, so a cluster takes its points' colour
                    src["clusterProperties"] = cluster_properties(c["classes"])
            sources[sid] = src
            sl = None
        if d.get("kind") == "polygon" and label_fields.get(d["id"]) and not sl:
            sources[f"{sid}--lpt"] = {"type": "geojson", "data": {"gm": f"{d['id']}--lpt"}, "attribution": ""}
        b, s = data_layers(d, sid, sl, t, visible=d["visible"], cluster=clusters.get(d["id"]), label_field=label_fields.get(d["id"]), label_zoom=label_zoom, tiled=tl)
        layers += zoom_ranged(b, d.get("zoomRange"))
        syms += zoom_ranged(s, d.get("zoomRange"))
    if names_on:
        sources["gm-names"] = {"type": "geojson", "data": {"gm": "gm-names"}, "attribution": ""}
        layers += names_layers(t, admin_color, water_color, True,
                               over_points=bool(syms) and not any("text-field" in (x.get("layout") or {}) for x in syms))
    said = [x for x in layers if x["id"] == "gm-names-chapter"]          # over everything: what the open chapter speaks of
    first = [x for x in layers if x["id"] == "gm-names-must"]             # over the data, so its names are placed before the data's symbols
    counts = [x for x in syms if (x.get("metadata") or {}).get("gm:role") == "cluster-count"]        # but after the numbers of the circles, which always stand
    room = [x for x in syms if (x.get("metadata") or {}).get("gm:role") == "room"]                   # the dots of the named layers before any name
    if counts or room:
        for x in first:
            x["layout"].pop("text-variable-anchor"), x["layout"].pop("text-radial-offset")
            x["layout"].update({"text-variable-anchor-offset": beside_circles() if counts else beside(0.45, CITY_GAP_EM / 2, CITY_GAP_EM), "icon-optional": True})
    layers = ([x for x in layers if x not in first and x not in said] + _by_rank([x for x in syms if x not in counts and x not in room], defs)
              + first + room + counts + said)
    return {"version": 8, "name": "gmap", "glyphs": "gmglyph://{fontstack}/{range}.pbf", "sources": sources, "layers": layers,
            "metadata": {"gm:engine": "maplibre", "gm:zoom": "MapLibre zoom = page zoom - 1"}}


LABEL_PX = int(limits.get("page_label_px"))   # a data name's size on the page
LABEL_GAP_EM = limits.get("page_label_dot_gap_em")   # the least distance of a name from the middle of its dot


CITY_GAP_EM = limits.get("page_city_gap_em_max")   # how far from its middle a large town's name may stand among named dots, in its size


def beside(*gaps) -> list:
    """The places a name may take round its point: at each side at the first distance, then at the next."""
    return [v for gap in gaps for side, (dx, dy) in (("left", (1, 0)), ("right", (-1, 0)), ("top", (0, 1)), ("bottom", (0, -1))) for v in (side, [dx * gap, dy * gap])]


def beside_circles(px: float = 11) -> list:
    """Where a large town's name may stand on a page of numbered circles (5.29.0, first pass 5-p25-4): beside its dot, or just clear of the circle that
    covers the dot. Written across it, neither the name nor the number could be read."""
    return beside(0.45, *(round((r + 3) / px, 2) for _, r in reversed(CLUSTER_PX)))


def _by_rank(syms: list, defs: list) -> list:
    """5.29.0: the layers that carry names in the order `labels:` lists them, the first on top, whose names MapLibre places first; the layers
    without names keep their places."""
    rank = {d["id"]: d["labelRank"] for d in defs if isinstance(d, dict) and d.get("labelRank") is not None}
    spots = [i for i, x in enumerate(syms) if "text-field" in (x.get("layout") or {}) and (x.get("metadata") or {}).get("gm:layer") in rank]
    order = sorted(spots, key=lambda i: -rank[syms[i]["metadata"]["gm:layer"]])
    out = list(syms)
    for spot, i in zip(spots, order, strict=True):
        out[spot] = syms[i]
    return out


def style_texts(st: dict, data: dict, tiles_text: dict[str, set[str]]) -> dict[str, set[str]]:
    """{stack: {text}} every symbol layer of the style can draw, read from the style and the page's data (the glyph lint uses the same)."""
    out: dict[str, set[str]] = {}
    for ly in st["layers"]:
        if ly.get("type") != "symbol":
            continue
        lay = ly.get("layout") or {}
        tf = lay.get("text-field")
        if not tf:
            continue
        stack = (lay.get("text-font") or ["Inter Regular"])[0]
        bucket = out.setdefault(stack, set())
        field = _text_field(tf)
        src = (st["sources"].get(ly.get("source")) or {})
        if field == "point_count_abbreviated":
            bucket.update({"0123456789.k"})
            continue
        if src.get("type") == "geojson" and isinstance(src.get("data"), dict) and src["data"].get("gm"):
            col = data.get(src["data"]["gm"]) or {}
            for f in col.get("features") or []:
                v = (f.get("properties") or {}).get(field)
                if v is not None:
                    bucket.add(str(v))
        elif ly.get("source", "").startswith("tiles-"):
            bucket.update(tiles_text.get(ly["source"][len("tiles-"):], set()))
    return out


def _text_field(tf) -> str | None:
    s = json.dumps(tf)
    m = re.search(r'\["get", "([^"]+)"\]', s)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------------------------------------------- CSP
def csp(engine: str, img_hosts: list[str], fetch_hosts: list[str], self_fetch: bool = False) -> str:
    """The page's Content-Security-Policy: nothing but what the engine needs. Leaflet loads tile pictures as images (img-src). MapLibre also
    starts its worker from a blob: URL (worker-src, child-src) and fetches tiles with fetch() (connect-src); a basemap file served beside
    the page is fetched from the page's own origin ('self')."""
    img = "data: blob:" + "".join(" https://" + h for h in img_hosts)
    conn = " ".join((["'self'"] if self_fetch else []) + ["https://" + h for h in fetch_hosts]) or "'none'"
    parts = ["default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'", "font-src data:", f"img-src {img}"]
    if engine == "maplibre":
        parts += ["worker-src blob:", "child-src blob:"]
    parts += [f"connect-src {conn}", "base-uri 'none'", "form-action 'none'"]
    return "; ".join(parts)


def vendor_text(name: str) -> str:
    return (gc.plugin_root() / "vendor" / "maplibre" / name).read_text(encoding="utf-8")


def available() -> str | None:
    """None when the MapLibre engine can be built; otherwise why not."""
    root = gc.plugin_root()
    for rel in ("vendor/maplibre/maplibre-gl.js", "vendor/maplibre/maplibre-gl.css", "vendor/maplibre/pmtiles.js", "assets/glyphs/MANIFEST.json",
                "assets/web/engine-maplibre.js"):
        if not (root / rel).is_file():
            return f"{rel} is missing from this edition"
    return None


def zoom_note(z: float) -> int:
    """A MapLibre zoom in the page's numbers (for messages)."""
    return int(math.floor(z)) + 1
