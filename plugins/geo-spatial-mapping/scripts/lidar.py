"""lidar: LAS and LAZ point clouds as elevation grids (3.1.0). A lidar file becomes a GeoTIFF the rest of the plugin reads as any DEM:
hillshade, contours, profiles, line of sight and viewsheds.

    lidar.py info FILE [FILE ...]                      points, classes, bounds, CRS, point density
    lidar.py grid FILE [FILE ...] --out dtm.tif [--cell 1] [--surface dtm|dsm] [--crs EPSG:31370] [--fill 12]
    lidar.py flanders --bbox W,S,E,N [--out dtm.tif] [--cell 1] [--surface dtm|dsm]   Flanders' DHMV II tiles (openlidar), keyless
    lidar.py usgs --bbox W,S,E,N [--plan] [--resource NAME] [--cell 6] [--surface dtm|dsm|ground+buildings --buildings FOOTPRINTS]
                                                       5.20.0: a USGS 3DEP point cloud (EPT on the public usgs-lidar-public bucket), keyless

5.20.0 (run a test map, item 8): the USGS 3DEP point clouds are read as Entwine Point Tiles from the public AWS bucket
usgs-lidar-public: the resource from the boundaries index (hobuinc/usgs-lidar on GitHub) or by name, the octree nodes that meet the window to the
depth the cell needs, at most USGS_MAX_NODES nodes and USGS_MAX_MB a read (--plan says the cost first), kept in <cache>/lidar/usgs/<resource>.
`ground+buildings` is the bare ground with each building footprint raised to the 90th percentile of its lidar points (at least 3 m over the
ground), and nothing else: trees, wires and poles stay out, as a line of sight over roofs needs (terrain.py viewshed --dem the result).

The surface a grid stands on:
    dtm (bare earth)   the ground (class 2) and water (class 9) points; the lowest point a cell where several fall
    dsm (surface)      every point that is not noise (classes 7 and 18 are left out); the highest point a cell
Cells no point fell in are filled from their neighbours up to `fill` cells away (an inverse-distance mean, ring by ring); further than that
they stay nodata, so a gap in the survey shows as a gap, not as invented ground.

A file is read in chunks of 2 million points (laspy's chunk iterator), so a 500 m tile of 2.4 million points needs about 60 MB, not the whole
cloud at once. LAZ needs the lazrs backend (`pip install laspy[lazrs]`, in `doctor.py --fix --profile raster`). A file whose header names no
CRS takes --crs (Flanders' tiles carry none: Belgian Lambert 72, EPSG:31370).

Flanders (openlidar): the tile index is the WFS of remotesensing.vlaanderen.be (layer LiDAR_DHMV_II_LAZtiles, 500 m tiles in EPSG:31370);
each tile downloads keylessly from /download/openlidar/<tile_location>. At most FLANDERS_MAX_TILES files and FLANDERS_MAX_MB a request (a file is one
flight line's part of a 500 m square, and the lines overlap) and 60 MB a tile; the tiles are kept in <cache>/lidar/flanders so a second map of the same place downloads nothing.
Licence: Modellicentie Gratis Hergebruik (Flemish free reuse licence, CC BY 4.0 compatible): credit Digitaal Vlaanderen.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import urllib.parse
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

NODATA = -9999.0
CHUNK = 2_000_000
DTM_CLASSES = (2, 9)
NOISE_CLASSES = (7, 18)
MAX_CELLS = 4096 * 4096
FLANDERS_WFS = "https://remotesensing.vlaanderen.be/services/openlidar/wfs"
FLANDERS_DOWNLOAD = "https://remotesensing.vlaanderen.be/download/openlidar/"
FLANDERS_LAYER = "LiDAR_DHMV_II_LAZtiles"
FLANDERS_CRS = "EPSG:31370"
FLANDERS_MAX_TILES = 64          # files a request; one a flight line and 500 m square, so 4 to 8 lie over each other
FLANDERS_MAX_MB = 600.0          # the same reading as USGS_MAX_MB
FLANDERS_MB_A_MPOINT = 7.0       # a guess on the high side for LAZ (4 to 7 bytes a point); the index gives points, not bytes
FLANDERS_TILE_BYTES = 60_000_000
FLANDERS_ATTRIBUTION = ("Elevation: LiDAR Digitaal Hoogtemodel Vlaanderen II (DHMV II) point cloud, Digitaal Vlaanderen, "
                        "Modellicentie Gratis Hergebruik (free reuse with credit).")
FLANDERS_ENTRY = "ref.terrain.be-vlg.lidar.dhmv-openlidar"


class LidarError(Exception):
    def __init__(self, message: str, code: int = 2, rule: str | None = None):
        super().__init__(message)
        self.code, self.rule = code, rule


def _laspy():
    try:
        import laspy
    except ImportError:
        raise LidarError("reading LAS or LAZ needs laspy (and lazrs for LAZ): doctor.py --fix --profile raster installs them", 4) from None
    return laspy


def is_lidar(path) -> bool:
    return Path(str(path)).suffix.lower() in (".las", ".laz")


def _open(path: Path):
    laspy = _laspy()
    try:
        return laspy.open(str(path))
    except Exception as ex:  # noqa: BLE001 - laspy raises its own errors for a bad header or a missing LAZ backend
        msg = str(ex)
        if "LazBackend" in msg or "lazrs" in msg or "laszip" in msg.lower():
            raise LidarError(f"{path.name}: a LAZ file needs the lazrs backend: doctor.py --fix --profile raster installs it", 4) from None
        raise LidarError(f"{path.name} is not a LAS or LAZ file laspy can read: {msg[:160]}", 3) from None


def header_crs(path: Path) -> str | None:
    with _open(path) as f:
        try:
            c = f.header.parse_crs()
        except Exception:  # noqa: BLE001 - a malformed VLR is read as no CRS
            c = None
    if c is None:
        return None
    try:
        e = c.to_epsg()
        return f"EPSG:{e}" if e else c.to_wkt()
    except Exception:  # noqa: BLE001
        return None


def info(paths) -> dict:
    """What is in the files: points, classes, bounds, the CRS the header names, points per square metre."""
    out = []
    for p in [Path(x) for x in paths]:
        with _open(p) as f:
            h = f.header
            counts: dict[int, int] = {}
            for pts in f.chunk_iterator(CHUNK):
                u, n = np.unique(np.asarray(pts.classification), return_counts=True)
                for a, b in zip(u.tolist(), n.tolist(), strict=True):
                    counts[int(a)] = counts.get(int(a), 0) + int(b)
            mins, maxs = [float(v) for v in h.mins], [float(v) for v in h.maxs]
        area = max(1e-9, (maxs[0] - mins[0]) * (maxs[1] - mins[1]))
        out.append({"path": str(p), "version": str(h.version), "point_format": int(h.point_format.id), "points": int(h.point_count),
                    "classes": {str(k): v for k, v in sorted(counts.items())}, "bounds": [mins[0], mins[1], maxs[0], maxs[1]], "z": [mins[2], maxs[2]],
                    "crs": header_crs(p), "density_per_m2": round(int(h.point_count) / area, 2)})
    return {"files": out, "points": sum(f["points"] for f in out)}


def _keep(cls: np.ndarray, surface: str) -> np.ndarray:
    if surface == "dtm":
        return np.isin(cls, DTM_CLASSES)
    return ~np.isin(cls, NOISE_CLASSES)


def _bounds_of(paths, bbox=None) -> tuple[float, float, float, float]:
    if bbox is not None:
        return tuple(float(v) for v in bbox)
    W = S = math.inf
    E = N = -math.inf
    for p in paths:
        with _open(p) as f:
            W, S = min(W, float(f.header.mins[0])), min(S, float(f.header.mins[1]))
            E, N = max(E, float(f.header.maxs[0])), max(N, float(f.header.maxs[1]))
    return W, S, E, N


def fill_gaps(a: np.ndarray, rings: int) -> np.ndarray:
    """Empty cells (NaN) take the inverse-distance mean of the filled cells around them, one ring at a time, up to `rings` cells away."""
    a = a.copy()
    for _ in range(max(0, int(rings))):
        miss = np.isnan(a)
        if not miss.any():
            break
        tot = np.zeros_like(a)
        wt = np.zeros_like(a)
        valid = np.pad(~miss, 1).astype(float)          # the frame beyond the edge carries nothing
        filled = np.pad(np.where(~miss, a, 0.0), 1)
        h, w_ = a.shape
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                w = 1.0 / math.hypot(dx, dy)
                tot += w * filled[1 + dy:1 + dy + h, 1 + dx:1 + dx + w_]
                wt += w * valid[1 + dy:1 + dy + h, 1 + dx:1 + dx + w_]
        new = miss & (wt > 0)
        if not new.any():
            break
        a[new] = tot[new] / wt[new]
    return a


def grid(paths, *, cell: float = 1.0, surface: str = "dtm", crs: str | None = None, bbox=None, fill: int = 12) -> dict:
    """The points of the files on a grid of `cell` metres in their own CRS. -> {array (NaN where empty), transform, crs, cell, counts}."""
    from rasterio.transform import from_origin
    if surface not in ("dtm", "dsm"):
        raise LidarError("surface is dtm (bare earth) or dsm (everything above it)", 2)
    paths = [Path(p) for p in paths]
    if not paths:
        raise LidarError("no lidar files", 2)
    for p in paths:
        if not p.is_file():
            raise LidarError(f"file not found: {p}", 2)
    own = {header_crs(p) for p in paths} - {None}
    if len(own) > 1:
        raise LidarError(f"the files name different CRSs ({', '.join(sorted(own))}); grid each set on its own", 3)
    use_crs = next(iter(own), None) or crs
    if not use_crs:
        raise LidarError("the files name no CRS: say which they use with --crs (Flanders' tiles are EPSG:31370)", 3)
    W, S, E, N = _bounds_of(paths, bbox)
    cell = float(cell)
    if cell <= 0:
        raise LidarError("cell must be positive", 2)
    cols, rows = max(1, int(math.ceil((E - W) / cell))), max(1, int(math.ceil((N - S) / cell)))
    if cols * rows > MAX_CELLS:
        k = math.sqrt(cols * rows / MAX_CELLS)
        cell *= k
        cols, rows = max(1, int(math.ceil((E - W) / cell))), max(1, int(math.ceil((N - S) / cell)))
    best = np.full(rows * cols, np.inf if surface == "dtm" else -np.inf)
    counts = np.zeros(rows * cols, dtype=np.int64)
    used = 0
    for p in paths:
        with _open(p) as f:
            for pts in f.chunk_iterator(CHUNK):
                x, y, z = np.asarray(pts.x), np.asarray(pts.y), np.asarray(pts.z)
                k = _keep(np.asarray(pts.classification), surface) & (x >= W) & (x < E) & (y > S) & (y <= N)
                if not k.any():
                    continue
                c = np.clip(((x[k] - W) / cell).astype(np.int64), 0, cols - 1)
                r = np.clip(((N - y[k]) / cell).astype(np.int64), 0, rows - 1)
                idx = r * cols + c
                if surface == "dtm":
                    np.minimum.at(best, idx, z[k])
                else:
                    np.maximum.at(best, idx, z[k])
                np.add.at(counts, idx, 1)
                used += int(k.sum())
    a = best.reshape(rows, cols)
    a[~np.isfinite(a)] = np.nan
    empty = float(np.isnan(a).mean())
    a = fill_gaps(a, fill)
    return {"array": a, "transform": from_origin(W, N, cell, cell), "crs": use_crs, "cell": cell, "points_used": used,
            "empty_before_fill": empty, "empty_after_fill": float(np.isnan(a).mean()), "bounds": [W, S, E, N], "surface": surface}


def write(g: dict, out: Path, *, sources: list[str], attribution: str | None = None, entry: str | None = None) -> dict:
    import raster_io as rio
    a = np.where(np.isfinite(g["array"]), g["array"], NODATA).astype("float32")
    w = rio.write_geotiff(out, np.ma.masked_equal(a, NODATA), g["transform"], g["crs"], nodata=NODATA, overviews=True)
    rec = {"source": "lidar", "entry": entry, "surface": {"dtm": "bare earth (DTM)", "ground+buildings": "ground plus buildings (lidar roofs on bare earth)"}.get(
               g["surface"], "surface model (DSM)"), "crs": g["crs"],
           "res_m": g["cell"], "path": str(out), "bytes": w["bytes"], "sha256": w["sha256"], "pixels": [int(a.shape[1]), int(a.shape[0])],
           "nodata": NODATA, "points_used": g["points_used"], "empty_before_fill": round(g["empty_before_fill"], 4),
           "missing_share": round(g["empty_after_fill"], 4), "files": [Path(s).name for s in sources], "attribution": attribution,
           "license": "attribution" if attribution else None, "requests": []}
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return rec


def as_raster(path, *, cell: float | None = None, surface: str = "dtm", crs: str | None = None, cache_dir=None) -> Path:
    """A LAS or LAZ file the person supplied, gridded once into <cache>/lidar/<sha>.tif (keyed by the file, the cell and the surface);
    any other path is returned as it is. The map build and terrain analysis call this before they open a raster."""
    p = Path(str(path))
    if not is_lidar(p):
        return p
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    cell = float(cell or 1.0)
    root = Path(cache_dir) if cache_dir else gc.cache_roots()[0] / "lidar"
    out = root / f"{h.hexdigest()[:16]}_{surface}_{cell:g}m.tif"
    if out.is_file():
        return out
    g = grid([p], cell=cell, surface=surface, crs=crs)
    write(g, out, sources=[str(p)])
    return out


# ---------------------------------------------------------------------------------------------------------------- Flanders openlidar
def flanders_tiles(bbox_lambert, http) -> list[dict]:
    """The DHMV II LAZ tiles that touch a box in EPSG:31370 (the openlidar WFS). -> [{location, year, points, density}]."""
    W, S, E, N = bbox_lambert
    params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": FLANDERS_LAYER, "outputFormat": "application/json",
              "bbox": f"{W},{S},{E},{N},{FLANDERS_CRS}", "count": "1000"}
    r = http.get(FLANDERS_WFS, params=params, expect="json", max_bytes=20_000_000)
    feats = json.loads(r.content).get("features") or []
    out, seen = [], set()
    for f in feats:
        pr = f.get("properties") or {}
        loc = str(pr.get("tile_location") or "")
        if not loc.lower().endswith(".laz") or ".." in loc or loc.startswith("/") or loc in seen:
            continue
        seen.add(loc)
        out.append({"location": loc, "year": pr.get("tile_year"), "points": pr.get("tile_totalpoints"),
                    "density": pr.get("tile_point_density_allreturn")})
    return out


def flanders(bounds_wgs84, out: Path, *, cell: float = 1.0, surface: str = "dtm", http=None, cache_dir=None) -> dict:
    """Flanders' DHMV II point cloud for a lon/lat window, gridded to `out` (EPSG:31370). -> the fetch record."""
    from pyproj import Transformer
    if http is None:
        import terrain_fetch as tf
        http = tf.safe_http()
    t = Transformer.from_crs("EPSG:4326", FLANDERS_CRS, always_xy=True)
    W, S, E, N = bounds_wgs84
    xs, ys = zip(*[t.transform(W + (E - W) * i / 4, S + (N - S) * j / 4) for i in range(5) for j in range(5)])
    box = (min(xs), min(ys), max(xs), max(ys))
    tiles = flanders_tiles(box, http)
    if not tiles:
        raise LidarError("the openlidar index has no DHMV II tile in this window (Flanders only)", 3, "MAP-TER-003")
    mb = sum(float(t_.get("points") or 2_500_000) for t_ in tiles) / 1e6 * FLANDERS_MB_A_MPOINT
    if len(tiles) > FLANDERS_MAX_TILES or mb > FLANDERS_MAX_MB:
        km2 = (box[2] - box[0]) * (box[3] - box[1]) / 1e6
        fits = km2 * min(FLANDERS_MAX_TILES / len(tiles), FLANDERS_MAX_MB / max(mb, 1e-9))
        raise LidarError(f"the window ({km2:.2g} km2) needs {len(tiles)} lidar files, about {mb:,.0f} MB (at most {FLANDERS_MAX_TILES} files and "
                         f"{FLANDERS_MAX_MB:,.0f} MB a read; the survey's flight lines overlap): a window of about {fits:.1g} km2 fits, or take the 1 m "
                         "DHMV II DTM (terrain.source: flanders-dhmv) for this one", 3, "MAP-TER-003")
    root = Path(cache_dir) if cache_dir else gc.cache_roots()[0] / "lidar" / "flanders"
    root.mkdir(parents=True, exist_ok=True)
    files, reqs = [], []
    for tl in tiles:
        local = root / Path(tl["location"]).name
        if not local.is_file():
            url = FLANDERS_DOWNLOAD + urllib.parse.quote(tl["location"])
            r = http.get(url, expect="any", max_bytes=FLANDERS_TILE_BYTES)
            if r.content[:4] != b"LASF":
                raise LidarError(f"openlidar answered something that is not a LAS file for {Path(tl['location']).name}", 3, "MAP-TER-003")
            local.write_bytes(r.content)
            reqs.append({"url": url, "status": 200, "bytes": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest()})
        files.append(local)
    g = grid(files, cell=cell, surface=surface, crs=FLANDERS_CRS, bbox=box)
    rec = write(g, out, sources=[str(f) for f in files], attribution=FLANDERS_ATTRIBUTION, entry=FLANDERS_ENTRY)
    rec.update({"source": "flanders-lidar", "requests": reqs, "tiles": len(tiles), "years": sorted({t["year"] for t in tiles if t.get("year")})})
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return rec


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: ground plus buildings
def ground_plus_buildings(paths, footprints, *, cell: float = 1.0, crs: str | None = None, bbox=None, percentile: float = 90.0,
                          min_height_m: float = 3.0, fill: int = 12) -> dict:
    """5.20.0 (run a test map, item 8): a surface of the bare ground with the buildings standing on it, and nothing else.
    The ground is the DTM (class 2 and 9, the lowest a cell); each footprint's roof is the `percentile` of the lidar points inside it (every
    class but noise), less the median ground under it; a building at least `min_height_m` tall is raised to that height over its own cells.
    Trees, wires and poles are left out: a raw DSM made the power lines along Tempe's arterials read as 25-30 m walls (0.3% visible).
    `footprints` is a GeoDataFrame of polygons (Overture or OSM buildings) or a file geo_io reads. -> grid()'s dict, surface ground+buildings."""
    import pandas as pd
    from rasterio import features as rfeat
    g = grid(paths, cell=cell, surface="dtm", crs=crs, bbox=bbox, fill=fill)
    fp = footprints
    if not hasattr(fp, "geometry"):
        import geo_io
        fp = geo_io.read(fp).gdf
    if fp.crs is None:
        raise LidarError("the building footprints have no CRS", 3)
    fp = fp.to_crs(g["crs"])
    fp = fp[fp.geometry.notna() & fp.geometry.geom_type.isin(["Polygon", "MultiPolygon"])].reset_index(drop=True)
    ground = g["array"]
    rows, cols = ground.shape
    ids = rfeat.rasterize(((geom, i + 1) for i, geom in enumerate(fp.geometry)), out_shape=(rows, cols), transform=g["transform"], fill=0,
                          dtype="int32") if len(fp) else np.zeros((rows, cols), dtype="int32")
    W, S, E, N = g["bounds"]
    c_ = g["cell"]
    got_id, got_z = [], []
    for p in [Path(x) for x in paths]:
        with _open(p) as f:
            for pts in f.chunk_iterator(CHUNK):
                x, y, z = np.asarray(pts.x), np.asarray(pts.y), np.asarray(pts.z)
                k = ~np.isin(np.asarray(pts.classification), NOISE_CLASSES) & (x >= W) & (x < E) & (y > S) & (y <= N)
                if not k.any():
                    continue
                c = np.clip(((x[k] - W) / c_).astype(np.int64), 0, cols - 1)
                r = np.clip(((N - y[k]) / c_).astype(np.int64), 0, rows - 1)
                bid = ids[r, c]
                inside = bid > 0
                got_id.append(bid[inside])
                got_z.append(z[k][inside])
    out = ground.copy()
    heights = []
    if got_id and sum(len(a) for a in got_id):
        roof = pd.Series(np.concatenate(got_z)).groupby(np.concatenate(got_id)).quantile(float(percentile) / 100.0)
        flat_ids = ids.ravel()
        gr = pd.Series(ground.ravel()).groupby(flat_ids).median()
        for bid, rz in roof.items():
            gz = gr.get(bid)
            if gz is None or not np.isfinite(gz):
                continue
            h = float(rz) - float(gz)
            if h >= float(min_height_m):
                m = ids == bid
                out[m] = ground[m] + h
                heights.append(h)
    g.update(array=out, surface="ground+buildings", buildings=int(len(fp)), raised=len(heights),
             median_height_m=round(float(np.median(heights)), 2) if heights else None, percentile=float(percentile), min_height_m=float(min_height_m))
    return g


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: USGS 3DEP point clouds
USGS_BUCKET = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public/"
USGS_HOST = "s3-us-west-2.amazonaws.com"
USGS_INDEX = "https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/boundaries/resources.geojson"
USGS_ENTRY = "ref.terrain.us.lidar.3dep-ept"
USGS_ATTRIBUTION = "Elevation: USGS 3D Elevation Program (3DEP) lidar point cloud, public domain, read from the usgs-lidar-public EPT bucket."
USGS_MAX_NODES = 4000
USGS_MAX_MB = 600.0
USGS_BYTES_PER_POINT = 8.0              # a test map: 54.6 M points in 427 MB of LAZ nodes
_RES_NAME = __import__("re").compile(r"^[A-Za-z0-9_.-]{3,120}$")


def usgs_resources(bounds_wgs84, http, index=None) -> list[dict]:
    """The 3DEP EPT resources whose footprint meets a lon/lat window, from the public boundaries index (hobuinc/usgs-lidar on GitHub):
    [{name, url, points}], the most points first. `index` (the GeoJSON as a dict) replaces the download (tests)."""
    from shapely.geometry import box, shape
    if index is None:
        r = http.get(USGS_INDEX, expect="json", max_bytes=80_000_000)
        index = json.loads(r.content)
    win = box(*bounds_wgs84)
    out = []
    for f in (index or {}).get("features") or []:
        pr = f.get("properties") or {}
        name = str(pr.get("name") or "")
        if not _RES_NAME.match(name):
            continue
        try:
            if not shape(f.get("geometry")).intersects(win):
                continue
        except Exception:  # noqa: BLE001 - a footprint that cannot be read is passed over
            continue
        out.append({"name": name, "url": f"{USGS_BUCKET}{name}/ept.json", "points": pr.get("count")})
    return sorted(out, key=lambda d: -(d.get("points") or 0))


def _ept_box(ept: dict, key: str) -> tuple[float, float, float, float]:
    d, x, y, _z = (int(v) for v in key.split("-"))
    b = ept["bounds"]
    size = (b[3] - b[0]) / (2 ** d), (b[4] - b[1]) / (2 ** d)
    return b[0] + x * size[0], b[1] + y * size[1], b[0] + (x + 1) * size[0], b[1] + (y + 1) * size[1]


def ept_srs(ept: dict) -> str:
    s = ept.get("srs") or {}
    if s.get("authority") and s.get("horizontal"):
        return f"{s['authority']}:{s['horizontal']}"
    return "EPSG:3857"


def ept_depth_for(ept: dict, cell: float) -> int:
    """The shallowest depth whose point spacing (the cube's width over span x 2^depth) is at most half a cell, at most 12."""
    b = ept["bounds"]
    span = float(ept.get("span") or 128)
    w = float(b[3] - b[0])
    d = 0
    while d < 12 and w / (span * 2 ** d) > float(cell) / 2.0:
        d += 1
    return d


def ept_nodes(base: str, ept: dict, box_srs, depth: int, http) -> list[dict]:
    """The octree nodes (key, points) at depth <= `depth` whose square meets the window (in the EPT's own CRS), walking the JSON hierarchy
    and its sub-pages (a count of -1)."""
    W, S, E, N = box_srs
    out, pages, seen = [], ["0-0-0-0"], set()
    while pages:
        pg = pages.pop()
        if pg in seen:
            continue
        seen.add(pg)
        r = http.get(f"{base}ept-hierarchy/{pg}.json", expect="json", max_bytes=50_000_000)
        for key, n in (json.loads(r.content) or {}).items():
            try:
                d = int(key.split("-")[0])
            except ValueError:
                continue
            if d > depth:
                continue
            x0, y0, x1, y1 = _ept_box(ept, key)
            if x1 < W or x0 > E or y1 < S or y0 > N:
                continue
            if int(n) == -1:
                pages.append(key)
            elif int(n) > 0:
                out.append({"key": key, "points": int(n)})
    return sorted(out, key=lambda t: [int(v) for v in t["key"].split("-")])


def usgs_plan(bounds_wgs84, *, cell: float = 1.0, resource: str | None = None, depth: int | None = None, http=None, index=None) -> dict:
    """What a 3DEP point-cloud read of a window would download: the resource, the depth, the nodes, the points and about how many MB.
    Nothing but the index, ept.json and the hierarchy pages is read."""
    from pyproj import Transformer
    if http is None:
        import terrain_fetch as tf
        http = tf.safe_http(timeout_s=90, max_bytes=100_000_000)
    if resource:
        if not _RES_NAME.match(resource):
            raise LidarError(f"'{resource}' is not a 3DEP resource name (AZ_MaricopaPinal_1_2020)", 2)
        res = {"name": resource, "url": f"{USGS_BUCKET}{resource}/ept.json"}
    else:
        found = usgs_resources(bounds_wgs84, http, index=index)
        if not found:
            raise LidarError("no USGS 3DEP point cloud covers this window (the boundaries index lists none)", 3, "MAP-TER-003")
        res = found[0]
    base = res["url"].rsplit("/", 1)[0] + "/"
    ept = json.loads(http.get(res["url"], expect="json", max_bytes=5_000_000).content)
    if str(ept.get("dataType") or "laszip") != "laszip":
        raise LidarError(f"{res['name']}: the EPT holds {ept.get('dataType')} nodes; only laszip is read", 3, "MAP-TER-003")
    srs = ept_srs(ept)
    t = Transformer.from_crs("EPSG:4326", srs, always_xy=True)
    W, S, E, N = bounds_wgs84
    xs, ys = zip(*[t.transform(W + (E - W) * i / 4, S + (N - S) * j / 4) for i in range(5) for j in range(5)])
    box_srs = (min(xs), min(ys), max(xs), max(ys))
    d = int(depth) if depth is not None else ept_depth_for(ept, cell)
    nodes = ept_nodes(base, ept, box_srs, d, http)
    pts = sum(n["points"] for n in nodes)
    mb = pts * USGS_BYTES_PER_POINT / 1e6
    refusal = None
    if len(nodes) > USGS_MAX_NODES:
        refusal = f"{len(nodes)} nodes at depth {d} (at most {USGS_MAX_NODES}): a smaller window or a coarser cell"
    elif mb > USGS_MAX_MB:
        refusal = f"about {mb:,.0f} MB of point cloud (at most {USGS_MAX_MB:,.0f} MB a read): a smaller window, a coarser cell or a lower depth"
    return {"resource": res["name"], "base": base, "srs": srs, "box_srs": [round(v, 2) for v in box_srs], "depth": d, "nodes": nodes, "node_count": len(nodes),
            "points": pts, "estimated_mb": round(mb, 1), "refusal": refusal, "hosts": [USGS_HOST], "attribution": USGS_ATTRIBUTION}


def usgs(bounds_wgs84, out: Path, *, cell: float = 1.0, surface: str = "dtm", resource: str | None = None, depth: int | None = None, buildings=None,
         percentile: float = 90.0, min_height_m: float = 3.0, http=None, cache_dir=None, index=None, plan: dict | None = None) -> dict:
    """5.20.0 (run day 2, item 8): a USGS 3DEP point cloud (EPT on the public usgs-lidar-public bucket) for a lon/lat window, gridded to `out` in
    the EPT's own CRS: dtm (bare earth), dsm (everything but noise) or ground+buildings (with `buildings`, footprints). The nodes are kept in
    <cache>/lidar/usgs/<resource>/, so a second map of the same place downloads nothing. -> the fetch record."""
    if surface not in ("dtm", "dsm", "ground+buildings"):
        raise LidarError("surface is dtm, dsm or ground+buildings", 2)
    if surface == "ground+buildings" and buildings is None:
        raise LidarError("surface ground+buildings needs the building footprints (--buildings FILE: Overture or OpenStreetMap buildings)", 2)
    if http is None:
        import terrain_fetch as tf
        http = tf.safe_http(timeout_s=90, max_bytes=100_000_000)
    p = plan or usgs_plan(bounds_wgs84, cell=cell, resource=resource, depth=depth, http=http, index=index)
    if p["refusal"]:
        raise LidarError(f"{p['resource']}: {p['refusal']}", 3, "MAP-TER-003")
    root = (Path(cache_dir) if cache_dir else gc.cache_roots()[0] / "lidar") / "usgs" / p["resource"]
    root.mkdir(parents=True, exist_ok=True)
    files, reqs = [], []
    for n in p["nodes"]:
        local = root / f"{n['key']}.laz"
        if not local.is_file():
            url = f"{p['base']}ept-data/{n['key']}.laz"
            r = http.get(url, expect="any", max_bytes=200_000_000)
            if r.content[:4] != b"LASF":
                raise LidarError(f"the bucket answered something that is not a LAZ node for {n['key']}", 3, "MAP-TER-003")
            local.write_bytes(r.content)
            reqs.append({"url": url, "status": 200, "bytes": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest()})
        files.append(local)
    box = tuple(p["box_srs"])
    if surface == "ground+buildings":
        g = ground_plus_buildings(files, buildings, cell=cell, crs=p["srs"], bbox=box, percentile=percentile, min_height_m=min_height_m)
    else:
        g = grid(files, cell=cell, surface=surface, crs=p["srs"], bbox=box)
    rec = write(g, out, sources=[str(f) for f in files], attribution=USGS_ATTRIBUTION, entry=USGS_ENTRY)
    rec.update({"source": "usgs-lidar", "resource": p["resource"], "depth": p["depth"], "nodes": p["node_count"], "requests": reqs,
                "license": "public-domain", "hosts": [USGS_HOST]})
    for k in ("buildings", "raised", "median_height_m", "percentile", "min_height_m"):
        if k in g:
            rec[k] = g[k]
    rec["files"] = [f"{p['resource']}/{Path(f).name}" for f in files][:50]
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="op", required=True)
    a1 = sub.add_parser("info")
    a1.add_argument("files", nargs="+")
    a2 = sub.add_parser("grid")
    a2.add_argument("files", nargs="+")
    a2.add_argument("--out", required=True)
    a3 = sub.add_parser("flanders")
    a3.add_argument("--bbox", required=True, help="W,S,E,N in lon/lat")
    a3.add_argument("--out", default="flanders-dtm.tif")
    a4 = sub.add_parser("usgs", help="5.20.0: a USGS 3DEP point cloud (EPT, usgs-lidar-public) for a window")
    a4.add_argument("--bbox", required=True, help="W,S,E,N in lon/lat")
    a4.add_argument("--out", default="usgs-lidar.tif")
    a4.add_argument("--resource", help="the 3DEP resource (AZ_MaricopaPinal_1_2020); else the largest that covers the window")
    a4.add_argument("--depth", type=int, help="the octree depth to read to; else from the cell")
    a4.add_argument("--plan", action="store_true", help="the nodes, points and MB only; nothing is downloaded")
    for a in (a2, a3, a4):
        a.add_argument("--cell", type=float, default=1.0)
        a.add_argument("--surface", choices=["dtm", "dsm"] + (["ground+buildings"] if a in (a2, a4) else []), default="dtm")
    for a in (a2, a4):
        a.add_argument("--buildings", help="building footprints (ground+buildings): a polygon file geo_io reads")
        a.add_argument("--percentile", type=float, default=90.0, help="the roof: this percentile of the points in a footprint (90)")
        a.add_argument("--min-height", type=float, default=3.0, help="a footprint lower than this over the ground stays ground (3 m)")
    a2.add_argument("--crs")
    a2.add_argument("--fill", type=int, default=12)
    a = ap.parse_args(argv)
    try:
        if a.op == "info":
            res = info(a.files)
        elif a.op == "grid" and a.surface == "ground+buildings":
            if not a.buildings:
                raise LidarError("surface ground+buildings needs --buildings FILE", 2)
            g = ground_plus_buildings(a.files, a.buildings, cell=a.cell, crs=a.crs, percentile=a.percentile, min_height_m=a.min_height, fill=a.fill)
            res = write(g, Path(a.out), sources=a.files)
        elif a.op == "grid":
            g = grid(a.files, cell=a.cell, surface=a.surface, crs=a.crs, fill=a.fill)
            res = write(g, Path(a.out), sources=a.files)
        elif a.op == "usgs":
            b = [float(v) for v in a.bbox.split(",")]
            if a.plan:
                pl = usgs_plan(b, cell=a.cell, resource=a.resource, depth=a.depth)
                res = {k: v for k, v in pl.items() if k != "nodes"}
            else:
                res = usgs(b, Path(a.out), cell=a.cell, surface=a.surface, resource=a.resource, depth=a.depth, buildings=a.buildings,
                           percentile=a.percentile, min_height_m=a.min_height)
        else:
            res = flanders([float(v) for v in a.bbox.split(",")], Path(a.out), cell=a.cell, surface=a.surface)
    except LidarError as ex:
        print(json.dumps({"ok": False, "error": str(ex), "rule": ex.rule}), file=sys.stderr)
        return ex.code
    print(json.dumps({"ok": True, **res}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
