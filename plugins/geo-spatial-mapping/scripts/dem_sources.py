"""dem_sources: the national and polar elevation sources beyond 3DEP, Copernicus and Terrarium (3.1.0, T-08), each fetched keylessly
from its publisher's own service and returned as a GeoTIFF with the same fetch record the other sources write.

    canada-mrdem   NRCan CanElevation MRDEM-30 (DTM), one Cloud-Optimized GeoTIFF for Canada on AWS; overview range reads. OGL-Canada.
    gsi-japan      GSI elevation tiles (dem_png, zoom 14, about 10 m), PNG tiles decoded as GSI documents. GSI content terms (attribution).
    ga-lidar-5m    Geoscience Australia 5 m LiDAR DEM, one WCS 1.0.0 GetCoverage (GeoTIFF, GDA94). CC BY 4.0. Covers the populated coast and
                   the Murray-Darling floodplains, not all of Australia: where it has no data the next source fills the window.
    ign-rge-alti   IGN RGE ALTI (France), the Geoplateforme WMS-R as 32-bit floats (image/x-bil), Lambert-93. Licence Ouverte 2.0.
    arcticdem      PGC ArcticDEM mosaic v4.1, 32 m tiles (100 km, EPSG:3413) on AWS. CC BY 4.0.
    rema           PGC REMA mosaic v2.0, 32 m tiles (100 km, EPSG:3031) on AWS. CC BY 4.0.
    gebco          GEBCO grid (15 arc seconds, the sea floor and the land), one COG on Source Cooperative. Public domain, credit asked.
    flanders-dhmv  Digitaal Vlaanderen's DHMV II DTM (1 m, bare earth), one WCS 1.0.0 GetCoverage in Belgian Lambert 72. Free reuse with credit.
    flanders-lidar The DHMV II point cloud itself (openlidar LAZ tiles, gridded by lidar.py): named only, for a site where the 1 m grid is not
                   enough or a surface model (terrain.surface: dsm) is wanted.
    usgs-lidar     5.20.0: a USGS 3DEP point cloud (Entwine Point Tiles on the public usgs-lidar-public bucket), gridded to bare earth by
                   lidar.py: named only, for a US site finer than the 3DEP 1 m/10 m grid. lidar.py usgs --surface ground+buildings adds roofs.
    lantmateriet   Lantmäteriet's Markhöjdmodell (1 m DTM, Sweden), STAC items of COGs read by range; CC BY 4.0, but the files need a free
                   Geotorget login (the person's own credential `lantmateriet`, HTTP Basic, sent only to dl1.lantmateriet.se). Without it
                   the chain goes on to Copernicus, with an INFO saying how to add the login.
    nasadem        3.2.0: NASADEM (reprocessed SRTM, 1 arc second, 60 N to 56 S) from LP DAAC's cloud archive: CMR lists the 1-degree tiles in
                   the window (keyless), each zipped HGT is downloaded with the person's ONE Earthdata token (`earthdata`, earthdata.py; the
                   archive hands the file to a signed S3 address, which gets no token). Public domain (CC0), the dataset cited. 5.22.0:
                   nasadem.py: the archive's documented tile address when CMR cannot be searched, OpenTopography (demtype NASADEM) with only
                   an OpenTopography key, and `terrain.py fetch --hgt` for the zips a person brought.

Each fetch writes `<cache>/terrain/<source>/<key>.tif` and returns a record (entry, crs, res_m, bytes, sha256, requests, attribution, licence).
Every request goes through ogc_http.SafeHTTP or GDAL's range reads of a fixed public address built here; nothing takes a URL from a spec.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import sys
import urllib.parse
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ogc_http as oh  # noqa: E402
import raster_io as rio  # noqa: E402
import geom as gk  # noqa: E402

NODATA = -9999.0
MRDEM_URL = "https://canelevation-dem.s3.ca-central-1.amazonaws.com/mrdem-30/mrdem-30-dtm.tif"
GSI_URL = "https://cyberjapandata.gsi.go.jp/xyz/dem_png/{z}/{x}/{y}.png"
GSI_MAX_ZOOM = 14
GSI_MAX_TILES = 64
GA_WCS = "https://services.ga.gov.au/gis/services/DEM_LiDAR_5m_2025/MapServer/WCSServer"
IGN_WMS = "https://data.geopf.fr/wms-r/wms"
IGN_LAYER = "RGEALTI-MNT_PYR-ZIP_FXX_LAMB93_WMS"
# 5.23.1 (live check of 5.20.0, item 68): the layer above is RGE ALTI's own Lambert-93 pyramid for metropolitan France (Corsica included),
# whose finest level is the 1 m grid (MinScaleDenominator 3571.43 in the WMS-R capabilities read 2026-12-08). ELEVATION.ELEVATIONGRIDCOVERAGE
# .HIGHRES, used until 5.23.0, is a pyramid in longitude and latitude (IGNF:WGS84G only): asked for 1 m cells in Lambert-93 it repeated each
# of its cells (about 3 m east-west and 4.7 m north-south in Paris) 2 to 5 times, 68 to 79 percent of neighbouring cells were equal, and a
# hillshade showed a dashed diagonal texture. The native layer repeats 5 to 10 percent (flat ground). HIGHRES stays the layer for the
# overseas departments, which the Lambert-93 pyramid does not cover.
IGN_LAYER_OVERSEAS = "ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES"
IGN_FXX_BOX = (-5.6, 41.2, 10.0, 51.3)          # metropolitan France and Corsica, lon/lat
IGN_TILE_PX = 2048
PGC = "https://pgc-opendata-dems.s3.us-west-2.amazonaws.com/"
POLAR = {"arcticdem": {"crs": "EPSG:3413", "origin": -4_000_000.0, "path": "arcticdem/mosaics/v4.1/32m/{t}/{t}_32m_v4.1_dem.tif"},
         "rema": {"crs": "EPSG:3031", "origin": -3_000_000.0, "path": "rema/mosaics/v2.0/32m/{t}/{t}_32m_v2.0_dem.tif"}}
POLAR_TILE_M = 100_000.0
POLAR_CELLS = (32.0, 10.0, 2.0)      # the mosaics' own cells: one 100 km tile at 32 and 10 m, four quarters of it (row, column from its lower left corner) at 2 m
POLAR_MAX_TILES = 64
# 5.25.17 (run 24, item 71): a whole ice sheet is 1,500 tiles, but each is a COG whose smallest overview is 256 m a cell (about 200 KB), so a
# window that wide is read from the overviews, in the mosaic's own grid
POLAR_INDEX = {"arcticdem": "arcticdem/mosaics/v4.1/32m.json", "rema": "rema/mosaics/v2.0/32m.json"}
POLAR_WIDE_TILES = 4000
POLAR_WIDE_RES_M = 500.0
POLAR_WORKERS = 16
GEBCO_URL = "https://data.source.coop/ausantarctic/gebco/GEBCO_2026.tif"
FLANDERS_WCS = "https://geo.api.vlaanderen.be/el-dtm/wcs"
FLANDERS_COVERAGE = "EL.GridCoverage.DTM"
LM_STAC = "https://api.lantmateriet.se/stac-hojd/v1/collections/dtm-cog/items"
LM_HOST = "dl1.lantmateriet.se"
LM_MAX_ITEMS = 16
MAX_PX = 4096

INFO = {
    "canada-mrdem": {"entry": "ref.terrain.ca.dem.mrdem", "surface": "bare earth (DTM)", "license": "attribution",
                     "attribution": "Elevation: Medium Resolution Digital Elevation Model (MRDEM), Natural Resources Canada; contains information licensed under the "
                                    "Open Government Licence - Canada."},
    "gsi-japan": {"entry": "ref.terrain.jp.dem.gsi", "surface": "bare earth (DTM)", "license": "attribution",
                  "attribution": "Elevation: Geospatial Information Authority of Japan (GSI) elevation tiles (国土地理院)."},
    "ga-lidar-5m": {"entry": "ref.terrain.au.dem.ga-lidar-5m", "surface": "bare earth (DTM)", "license": "attribution",
                    "attribution": "Elevation: Digital Elevation Model of Australia derived from LiDAR 5 Metre Grid, (c) Commonwealth of Australia (Geoscience Australia), CC BY 4.0."},
    "ign-rge-alti": {"entry": "ref.terrain.fr.dem.rge-alti", "surface": "bare earth (DTM)", "license": "attribution",
                     "attribution": "Elevation: IGN RGE ALTI, Institut national de l'information géographique et forestière, Licence Ouverte 2.0."},
    "arcticdem": {"entry": "ref.terrain.arctic.dem.arcticdem", "surface": "surface model (DSM)", "license": "attribution",
                  "attribution": "Elevation: ArcticDEM v4.1 mosaic, Polar Geospatial Center (University of Minnesota), CC BY 4.0; DEMs created from Maxar imagery."},
    "rema": {"entry": "ref.terrain.antarctica.dem.rema", "surface": "surface model (DSM)", "license": "attribution",
             "attribution": "Elevation: Reference Elevation Model of Antarctica (REMA) v2.0 mosaic, Polar Geospatial Center (University of Minnesota), CC BY 4.0."},
    "gebco": {"entry": "ref.terrain.world.bathymetry.gebco", "surface": "sea floor and land (bathymetry)", "license": "public-domain",
              "attribution": "Bathymetry: GEBCO Compilation Group (2026) GEBCO 2026 Grid."},
    "flanders-dhmv": {"entry": "ref.terrain.be-vlg.dem.dhmv", "surface": "bare earth (DTM)", "license": "attribution",
                      "attribution": "Elevation: Digitaal Hoogtemodel Vlaanderen II, DTM, 1 m, Digitaal Vlaanderen, Modellicentie Gratis Hergebruik."},
    "flanders-lidar": {"entry": "ref.terrain.be-vlg.lidar.dhmv-openlidar", "surface": "bare earth (DTM)", "license": "attribution",
                       "attribution": "Elevation: LiDAR Digitaal Hoogtemodel Vlaanderen II (DHMV II) point cloud, Digitaal Vlaanderen, "
                                      "Modellicentie Gratis Hergebruik (free reuse with credit)."},
    # 5.20.0 (run day 2, item 8): the 3DEP point clouds themselves (EPT, usgs-lidar-public), gridded by lidar.py; named only
    "usgs-lidar": {"entry": "ref.terrain.us.lidar.3dep-ept", "surface": "bare earth (DTM)", "license": "public-domain",
                   "attribution": "Elevation: USGS 3D Elevation Program (3DEP) lidar point cloud, public domain, read from the usgs-lidar-public EPT bucket."},
    "lantmateriet": {"entry": "ref.terrain.se.dem.lantmateriet-mhm", "surface": "bare earth (DTM)", "license": "attribution",
                     "attribution": "Elevation: Markhöjdmodell, © Lantmäteriet, CC BY 4.0."},
    # 5.25.15 (run 22, item 64): OS Terrain 50, one national GeoTIFF built once from the OS Downloads zip (os_terrain.py); named only
    "os-terrain-50": {"entry": "ref.terrain.uk.dem.os-terrain-50", "surface": "bare earth (DTM)", "license": "attribution",
                      "attribution": "Contains OS data © Crown copyright and database right 2026 (Open Government Licence v3.0)."},
    "opentopography": {"entry": "ref.terrain.world.dem.opentopography", "surface": "per dataset (COP30: surface model; SRTMGL1, NASADEM: radar ground)",
                       "license": "attribution", "attribution": "Elevation data via OpenTopography; dataset credit per the source (SRTM: NASA/USGS; Copernicus DEM: ESA)."},
    "nasadem": {"entry": "ref.terrain.world.dem.nasadem", "surface": "radar ground (SRTM; tall canopy and dense buildings partly in it)", "license": "public-domain",
                "attribution": "Elevation: NASA JPL (2020). NASADEM Merged DEM Global 1 arc second V001, NASA EOSDIS LP DAAC."},
}
FETCHERS = tuple(INFO)


def native_m(src: str) -> float:
    """A source's finest cell in metres, as its library entry declares it."""
    import terrain_fetch as tf
    return float(tf.source_info(src)["native_m"])


class DemSourceError(oh.ServiceError):
    """An elevation source that did not serve the window: a reader of failed services reads it as one."""


def _deg(res_m: float, lat: float) -> tuple[float, float]:
    dy = res_m / 111_320.0
    return res_m / (111_320.0 * max(0.05, math.cos(math.radians(lat)))), dy


def grid_4326(bounds, res_m: float, max_px: int = MAX_PX) -> tuple:
    """The output grid in lon/lat for a window and a cell size, capped at max_px a side (a coarser cell when the cap binds)."""
    from rasterio.transform import from_origin
    W, S, E, N = bounds
    dx, dy = _deg(res_m, (S + N) / 2)
    w, h = max(1, int(round((E - W) / dx))), max(1, int(round((N - S) / dy)))
    k = max(1.0, w / max_px, h / max_px)
    if k > 1:
        w, h, dx, dy = int(w / k), int(h / k), dx * k, dy * k
    return from_origin(W, N, dx, dy), (h, w), res_m * k


def _finish(src: str, arr, transform, crs, out: Path, res_m: float, requests: list, extra: dict | None = None) -> dict:
    a = np.where(np.isfinite(arr), arr, NODATA).astype("float32")
    w = rio.write_geotiff(out, np.ma.masked_equal(a, NODATA), transform, crs, nodata=NODATA)
    info = INFO[src]
    rec = {"source": src, "entry": info["entry"], "crs": rio.crs_string(crs), "res_m": float(res_m), "bytes": w["bytes"], "sha256": w["sha256"],
           "path": str(out), "requests": requests, "pixels": [int(a.shape[1]), int(a.shape[0])], "nodata": NODATA, "surface": info["surface"],
           "attribution": info["attribution"], "license": info["license"], "missing_share": float((a == NODATA).mean())}
    rec.update(extra or {})
    return rec


# ---------------------------------------------------------------------------------------------------------------- COG sources
def cog_open(url: str, overview_level: int | None = None):
    import rasterio
    kw = {"overview_level": overview_level} if overview_level is not None else {}
    return rasterio.open(("/vsicurl/" + url) if url.startswith("https://") else url, **kw)


def _overview_for(ds, want_m: float) -> int | None:
    """The coarsest overview whose cells are still no larger than the target (None: the full resolution)."""
    native = abs(ds.res[0])
    if str(ds.crs).upper() in ("EPSG:4326", "OGC:CRS84") or (ds.crs and ds.crs.is_geographic):
        native *= 111_320.0
    best = None
    for i, f in enumerate(ds.overviews(1) or []):
        if native * f <= want_m:
            best = i
    return best


def _warp_into(url: str, dst, transform, crs, res_m: float, opener=None) -> int:
    """Read one COG into the destination grid (bilinear, overviews by range reads). -> 1 when it was read, 0 when it is not there."""
    import rasterio
    from rasterio.warp import reproject, Resampling
    op = opener or cog_open
    try:
        with rasterio.Env(**_gdal_env()):
            with op(url) as ds0:
                lvl = _overview_for(ds0, res_m)
            with op(url, lvl) if lvl is not None else op(url) as ds:
                tmp = np.full(dst.shape, np.nan)
                reproject(rasterio.band(ds, 1), tmp, src_transform=ds.transform, src_crs=ds.crs, dst_transform=transform, dst_crs=crs,
                          src_nodata=ds.nodata, dst_nodata=np.nan, resampling=Resampling.bilinear)
    except rasterio.errors.RasterioIOError:
        return 0
    ok = np.isfinite(tmp) & np.isnan(dst)
    dst[ok] = tmp[ok]
    return 1


def _gdal_env() -> dict:
    import terrain_fetch as tf
    return tf._gdal_http_env()


def fetch_cog(src: str, url: str, bounds, res_m: float, out: Path, *, opener=None) -> dict:
    tr, shape, got_m = grid_4326(bounds, max(res_m, native_m(src)))
    arr = np.full(shape, np.nan)
    n = _warp_into(url, arr, tr, "EPSG:4326", got_m, opener)
    if not n:
        raise DemSourceError(f"{src}: {url} could not be read")
    return _finish(src, arr, tr, "EPSG:4326", out, got_m, [{"url": url, "bytes": 0, "range_reads": True}])


POLAR_GRID_MAX = 99               # the mosaics' names hold two digits; a window past the grid asks for no tile that cannot be


def polar_tiles(src: str, bounds) -> list[str]:
    """The 100 km mosaic tiles (row_col, 1-based from the grid origin) a lon/lat window touches, in the source's polar stereographic grid."""
    p = POLAR[src]
    t = gk.transformer("EPSG:4326", p["crs"])
    W, S, E, N = bounds
    xs, ys = [], []
    for i in range(9):
        for j in range(9):
            x, y = t.transform(W + (E - W) * i / 8, S + (N - S) * j / 8)
            xs.append(x)
            ys.append(y)
    o = p["origin"]
    c0, c1 = int((min(xs) - o) // POLAR_TILE_M) + 1, int((max(xs) - o) // POLAR_TILE_M) + 1
    r0, r1 = int((min(ys) - o) // POLAR_TILE_M) + 1, int((max(ys) - o) // POLAR_TILE_M) + 1
    return [f"{r:02d}_{c:02d}" for r in range(max(1, r0), min(POLAR_GRID_MAX, r1) + 1) for c in range(max(1, c0), min(POLAR_GRID_MAX, c1) + 1)]


def polar_cell(res_m: float) -> float:
    """The mosaic to read for cells of `res_m`: the coarsest whose own cell is no larger, else the finest. A map of one mountain was read at 32 m."""
    return next((c for c in POLAR_CELLS if c <= float(res_m) * 1.05), POLAR_CELLS[-1])


def polar_urls(src: str, tile: str, cell: float) -> list[str]:
    path = PGC + POLAR[src]["path"].format(t=tile)
    if cell >= 32.0:
        return [path]
    folder = path.replace("/32m/", f"/{cell:g}m/")
    parts = [f"{tile}_{r}_{c}" for r in (1, 2) for c in (1, 2)] if cell < 10.0 else [tile]
    return [folder.replace(f"/{tile}_32m_", f"/{p}_{cell:g}m_") for p in parts]


def polar_index(src: str, opener=None) -> set[str]:
    """The names of the tiles the mosaic holds, from its STAC collection (one 300 KB file): a tile of open sea is never asked for."""
    import json
    import re
    if opener is not None:
        text = opener(PGC + POLAR_INDEX[src])
    else:
        text = oh.SafeHTTP().get(PGC + POLAR_INDEX[src], expect="any", max_bytes=8 * 1024 * 1024).content.decode("utf-8")
    return {m[1] for m in (re.fullmatch(r"Tile (\d{2}_\d{2})", str(ln.get("title") or "")) for ln in json.loads(text).get("links") or []) if m}


def fetch_polar_wide(src: str, tiles: list[str], res_m: float, out: Path, *, opener=None, index=None) -> dict:
    """5.25.17: a window of more than POLAR_MAX_TILES tiles, or one that holds the pole, read from the tiles' overviews into the mosaic's own
    polar grid. In longitude and latitude a pole is a whole row of cells, and the Terrain Tiles that stood in before end at 85 degrees, so a map
    of Antarctica had a flat disc at its centre and no REMA in it."""
    from concurrent.futures import ThreadPoolExecutor
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin
    p = POLAR[src]
    have = index if index is not None else polar_index(src)
    tiles = [t for t in tiles if t in have]
    if not tiles:
        raise DemSourceError(f"{src}: none of the mosaic's tiles lie in this window (open sea, or outside the coverage)")
    if len(tiles) > POLAR_WIDE_TILES:
        raise DemSourceError(f"{src}: the window needs {len(tiles)} mosaic tiles; the limit is {POLAR_WIDE_TILES}")
    rc = [tuple(int(v) for v in t.split("_")) for t in tiles]
    r0, r1, c0, c1 = min(r for r, _ in rc), max(r for r, _ in rc), min(c for _, c in rc), max(c for _, c in rc)
    span = max(r1 - r0, c1 - c0) + 1
    n = max(1, min(int(POLAR_TILE_M // max(res_m, POLAR_WIDE_RES_M)), MAX_PX // span))        # whole cells a tile, so no tile needs a warp
    cell = POLAR_TILE_M / n
    west, north = p["origin"] + (c0 - 1) * POLAR_TILE_M, p["origin"] + r1 * POLAR_TILE_M
    tr = from_origin(west, north, cell, cell)
    arr = np.full(((r1 - r0 + 1) * n, (c1 - c0 + 1) * n), np.nan)
    op = opener or cog_open

    def one(k):
        (r, c), t = rc[k], tiles[k]
        x0, y1 = p["origin"] + (c - 1) * POLAR_TILE_M, p["origin"] + r * POLAR_TILE_M
        url = PGC + p["path"].format(t=t)
        try:
            with rasterio.Env(**_gdal_env()):
                with op(url) as ds:
                    w = ds.window(x0, y1 - POLAR_TILE_M, x0 + POLAR_TILE_M, y1)
                    a = ds.read(1, window=w, out_shape=(n, n), masked=True, boundless=False, resampling=Resampling.average)
        except (rasterio.errors.RasterioIOError, rasterio.errors.WindowError):
            return url, False
        i, j = (r1 - r) * n, (c - c0) * n
        arr[i:i + n, j:j + n] = np.ma.filled(a.astype("float64"), np.nan)
        return url, True

    with ThreadPoolExecutor(POLAR_WORKERS) as ex:
        got = list(ex.map(one, range(len(tiles))))
    found = sum(ok for _, ok in got)
    if found < 0.98 * len(tiles):
        raise DemSourceError(f"{src}: {len(tiles) - found} of {len(tiles)} mosaic tiles could not be read")
    return _finish(src, arr, tr, p["crs"], out, cell, [{"url": u, "bytes": 0, "range_reads": True, "found": ok} for u, ok in got],
                   {"tiles": tiles, "route": "cog-overviews"})


POLE_FILL_LAT = -84.0                  # south of here everything is ice, so a cell without data is a gap in the mosaic, never sea


def fill_south_pole(arr, transform, res_m: float, out: Path, *, opener=None) -> dict | None:
    """5.25.17 (run 24, item 71): REMA has no data in a disc round the South Pole (the satellites' orbits do not reach it) and in a few strips
    beside it. Those cells are read from the Copernicus GLO-90 tiles they lie in, by overviews, onto the same polar grid, and the Copernicus
    notice is printed with REMA's. None when there is no gap. -> a record like the other fetchers'."""
    from concurrent.futures import ThreadPoolExecutor
    import rasterio
    import terrain_fetch as tf
    void = ~np.isfinite(arr) | (np.nan_to_num(arr, nan=NODATA) <= NODATA + 1)
    j, i = np.nonzero(void)
    if not len(i):
        return None
    x, y = transform.c + (i + 0.5) * transform.a, transform.f + (j + 0.5) * transform.e
    lon, lat = gk.transformer("EPSG:3031", "EPSG:4326").transform(x, y)
    keep = lat < POLE_FILL_LAT
    i, j, lon, lat = i[keep], j[keep], lon[keep], lat[keep]
    if not len(i):
        return None
    la, lo = np.floor(lat).astype(int), np.clip(np.floor(lon), -180, 179).astype(int)
    got = np.full(arr.shape, np.nan)
    op = opener or cog_open

    def one(t):
        name = tf.cop_tile_name(int(t[0]), int(t[1]), 90)
        m = (la == t[0]) & (lo == t[1])
        try:
            with rasterio.Env(**_gdal_env()):
                with op(f"{tf.COP_BUCKETS[90]}{name}/{name}.tif") as ds:
                    ny = max(4, min(ds.height, int(111_000.0 / max(res_m / 2, 90.0))))
                    a = ds.read(1, out_shape=(ny, max(2, min(ds.width, ny))), resampling=rasterio.enums.Resampling.average)
                    b = ds.bounds
        except rasterio.errors.RasterioIOError:
            return name, False
        c = np.clip(((lon[m] - b.left) / (b.right - b.left) * a.shape[1]).astype(int), 0, a.shape[1] - 1)
        r = np.clip(((b.top - lat[m]) / (b.top - b.bottom) * a.shape[0]).astype(int), 0, a.shape[0] - 1)
        got[j[m], i[m]] = a[r, c]
        return name, True

    with ThreadPoolExecutor(POLAR_WORKERS) as ex:
        read = list(ex.map(one, sorted(set(zip(la.tolist(), lo.tolist())))))
    if not any(ok for _, ok in read):
        return None
    a = np.where(np.isfinite(got), got, NODATA).astype("float32")
    w = rio.write_geotiff(out, np.ma.masked_equal(a, NODATA), transform, "EPSG:3031", nodata=NODATA)
    return {"source": "copernicus", "entry": tf.COP_ENTRY, "crs": "EPSG:3031", "res_m": float(res_m), "bytes": w["bytes"], "sha256": w["sha256"], "path": str(out),
            "requests": [{"url": f"{tf.COP_BUCKETS[90]}{n}/{n}.tif", "bytes": 0, "range_reads": True, "found": ok} for n, ok in read],
            "pixels": [int(a.shape[1]), int(a.shape[0])], "nodata": NODATA, "surface": "DSM", "license": "attribution", "route": "pole-fill",
            "attribution": f"Elevation: {tf.COP_NOTICE[90]}. Copernicus DEM accessed {tf.today()} from {tf.COP_REGISTRY}."}


def fetch_polar(src: str, bounds, res_m: float, out: Path, *, opener=None, index=None) -> dict:
    tiles = polar_tiles(src, bounds)
    W, S, E, N = bounds
    if len(tiles) > POLAR_MAX_TILES or max(abs(S), abs(N)) > 89.0 or (E - W) > 120.0:
        if res_m < POLAR_WIDE_RES_M / 2 and len(tiles) > POLAR_MAX_TILES:
            raise DemSourceError(f"{src}: the window needs {len(tiles)} mosaic tiles; the limit is {POLAR_MAX_TILES} at {res_m:g} m a cell")
        return fetch_polar_wide(src, tiles, res_m, out, opener=opener, index=index)
    cell = polar_cell(res_m)
    tr, shape, got_m = grid_4326(bounds, max(res_m, cell))
    arr = np.full(shape, np.nan)
    reqs, found = [], 0
    for t in tiles:
        for c in [c for c in reversed(POLAR_CELLS) if c >= cell]:         # a tile with no file at the finer cell is read at the next one
            got = 0
            for url in polar_urls(src, t, c):
                n = _warp_into(url, arr, tr, "EPSG:4326", got_m, opener)
                got += n
                reqs.append({"url": url, "bytes": 0, "range_reads": True, "found": bool(n)})
            found += got
            if got:
                break
    if not found:
        raise DemSourceError(f"{src}: none of the {len(tiles)} mosaic tile(s) for this window exist (open sea, or outside the coverage)")
    return _finish(src, arr, tr, "EPSG:4326", out, got_m, reqs, {"tiles": tiles})


def decode_gsi(png: bytes) -> np.ndarray:
    """GSI dem_png: x = R * 2^16 + G * 2^8 + B; x < 2^23 -> x * 0.01 m; x > 2^23 -> (x - 2^24) * 0.01 m; x = 2^23 is no data."""
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.int64)
    x = a[..., 0] * 65536 + a[..., 1] * 256 + a[..., 2]
    h = np.where(x < 2 ** 23, x * 0.01, (x - 2 ** 24) * 0.01).astype("float64")
    h[x == 2 ** 23] = np.nan
    return h


def fetch_gsi(bounds, res_m: float, out: Path, *, http) -> dict:
    import terrain_fetch as tf
    from rasterio.transform import from_origin
    g = tf.choose_zoom(bounds, max(res_m, 10.0), max_tiles=GSI_MAX_TILES, max_zoom=GSI_MAX_ZOOM)
    z, cols, rows = g["z"], g["cols"], g["rows"]
    arr = np.full((len(rows) * 256, len(cols) * 256), np.nan)
    reqs = []
    for i, ty in enumerate(rows):
        for j, tx in enumerate(cols):
            url = GSI_URL.format(z=z, x=tx, y=ty)
            try:
                r = http.get(url, expect="any", max_bytes=2_000_000)
            except Exception as ex:  # noqa: BLE001 - a 404 is open sea or outside Japan
                reqs.append({"url": url, "status": getattr(ex, "status", None), "bytes": 0})
                continue
            reqs.append({"url": url, "status": 200, "bytes": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest()})
            arr[i * 256:(i + 1) * 256, j * 256:(j + 1) * 256] = decode_gsi(r.content)
    if not any(q.get("status") == 200 for q in reqs):
        raise DemSourceError("gsi-japan: no elevation tile was found for this window (outside Japan, or open sea)")
    x0, _y0, _x1, y1 = g["bbox_3857"]
    px = g["tile_m"] / 256
    tr = from_origin(x0, y1, px, px)
    return _finish("gsi-japan", arr, tr, "EPSG:3857", out, g["res_m"], reqs, {"zoom": z, "limited_by_cap": g["limited_by_cap"]})


def fetch_ga(bounds, res_m: float, out: Path, *, http) -> dict:
    tr, (h, w), got_m = grid_4326(bounds, max(res_m, 5.0))
    W, S, E, N = bounds
    params = {"service": "WCS", "version": "1.0.0", "request": "GetCoverage", "coverage": "1", "CRS": "EPSG:4283",
              "BBOX": f"{W},{S},{E},{N}", "WIDTH": str(w), "HEIGHT": str(h), "FORMAT": "GeoTIFF"}
    r = http.get(GA_WCS, params=params, expect="any", max_bytes=400_000_000)
    if not r.content[:4] in (b"II*\x00", b"MM\x00*"):
        raise DemSourceError("ga-lidar-5m: the WCS did not return a GeoTIFF")
    import rasterio
    with rasterio.MemoryFile(r.content) as mf, mf.open() as ds:
        a = ds.read(1).astype("float64")
        if ds.nodata is not None:
            a[a == ds.nodata] = np.nan
        a[a < -1000] = np.nan
        t2, crs = ds.transform, ds.crs or "EPSG:4283"
    return _finish("ga-lidar-5m", a, t2, crs, out, got_m, [{"url": GA_WCS, "params": params, "status": 200, "bytes": len(r.content),
                                                            "sha256": hashlib.sha256(r.content).hexdigest()}])


def ign_cell(res_m: float, native: float = 1.0, up: bool = False) -> float:
    """5.20.0: a WMS-R cell that is a whole multiple of the source's native cell (2.4 m asked: 2 m; `up`: 3 m), never under the native one."""
    n = max(1, (math.ceil if up else round)(float(res_m) / native - (1e-9 if up else 0)))
    return float(n * native)


def ign_layer(bounds) -> str:
    """5.23.1 (live check, item 68): the WMS-R layer for a window: the native Lambert-93 1 m pyramid inside metropolitan France, else the
    longitude-latitude pyramid that also covers the overseas departments."""
    W, S, E, N = bounds
    x, y = (W + E) / 2, (S + N) / 2
    a, b, c, d = IGN_FXX_BOX
    return IGN_LAYER if a <= x <= c and b <= y <= d else IGN_LAYER_OVERSEAS


def fetch_ign(bounds, res_m: float, out: Path, *, http) -> dict:
    """RGE ALTI in Lambert-93 from the WMS-R as raw float32 (image/x-bil;bits=32), in tiles of at most 2048 px, at most 4096 px a side."""
    from rasterio.transform import from_origin
    t = gk.transformer("EPSG:4326", "EPSG:2154")
    W, S, E, N = bounds
    xs, ys = zip(*[t.transform(W + (E - W) * i / 4, S + (N - S) * j / 4) for i in range(5) for j in range(5)])
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    native = native_m("ign-rge-alti")
    cell = ign_cell(res_m, native)
    cols, rows = int(math.ceil((x1 - x0) / cell)), int(math.ceil((y1 - y0) / cell))
    k = max(1.0, cols / MAX_PX, rows / MAX_PX)
    if k > 1:
        cell = ign_cell(cell * k, native, up=True)
    # 5.20.0 (run day 2, item 4): the grid on whole cells of the native 1 m grid, in whole metres from its origin. At 2.4 m on a window with
    # float edges, the WMS-R picked its 1 m cells 2 and 3 apart in a pattern whose phase moved from tile to tile, and the inset's relief showed
    # diagonal stripes; a whole-metre cell on a whole-cell origin samples the same way everywhere
    while True:
        sx0, sy1 = math.floor(x0 / cell) * cell, math.ceil(y1 / cell) * cell
        cols, rows = int(math.ceil((x1 - sx0) / cell)), int(math.ceil((sy1 - y0) / cell))
        if max(cols, rows) <= MAX_PX:
            break
        cell += native
    x0, y1 = sx0, sy1
    arr = np.full((rows, cols), np.nan)
    reqs = []
    layer = ign_layer(bounds)
    for r0 in range(0, rows, IGN_TILE_PX):
        for c0 in range(0, cols, IGN_TILE_PX):
            hh, ww = min(IGN_TILE_PX, rows - r0), min(IGN_TILE_PX, cols - c0)
            bx0, by1 = x0 + c0 * cell, y1 - r0 * cell
            bbox = f"{bx0},{by1 - hh * cell},{bx0 + ww * cell},{by1}"
            params = {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": layer, "STYLES": "", "CRS": "EPSG:2154", "BBOX": bbox,
                      "WIDTH": str(ww), "HEIGHT": str(hh), "FORMAT": "image/x-bil;bits=32"}
            r = http.get(IGN_WMS, params=params, expect="any", max_bytes=ww * hh * 4 + 1024)
            if len(r.content) != ww * hh * 4:
                raise DemSourceError(f"ign-rge-alti: the WMS-R answered {len(r.content)} bytes, not {ww * hh * 4} (a {ww} x {hh} float grid)")
            a = np.frombuffer(r.content, dtype="<f4").reshape(hh, ww).astype("float64")
            a[a <= -99_000] = np.nan
            arr[r0:r0 + hh, c0:c0 + ww] = a
            reqs.append({"url": IGN_WMS, "params": params, "status": 200, "bytes": len(r.content)})
    return _finish("ign-rge-alti", arr, from_origin(x0, y1, cell, cell), "EPSG:2154", out, cell, reqs)


def _wcs10_projected(src: str, url: str, coverage: str, crs: str, bounds, res_m: float, out: Path, *, http) -> dict:
    """One WCS 1.0.0 GetCoverage as GeoTIFF on a square grid in a projected CRS (the window's corners carried into it), at most MAX_PX a side."""
    t = gk.transformer("EPSG:4326", crs)
    W, S, E, N = bounds
    xs, ys = zip(*[t.transform(W + (E - W) * i / 4, S + (N - S) * j / 4) for i in range(5) for j in range(5)])
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    cell = max(float(res_m), native_m(src))
    cols, rows = int(math.ceil((x1 - x0) / cell)), int(math.ceil((y1 - y0) / cell))
    k = max(1.0, cols / MAX_PX, rows / MAX_PX)
    if k > 1:
        cell *= k
        cols, rows = int(math.ceil((x1 - x0) / cell)), int(math.ceil((y1 - y0) / cell))
    params = {"service": "WCS", "version": "1.0.0", "request": "GetCoverage", "coverage": coverage, "crs": crs,
              "bbox": f"{x0},{y1 - rows * cell},{x0 + cols * cell},{y1}", "width": str(cols), "height": str(rows), "format": "GeoTIFF"}
    r = http.get(url, params=params, expect="any", max_bytes=cols * rows * 4 + 4_000_000)
    if r.content[:4] not in (b"II*\x00", b"MM\x00*"):
        raise DemSourceError(f"{src}: the WCS did not return a GeoTIFF")
    import rasterio
    with rasterio.MemoryFile(r.content) as mf, mf.open() as ds:
        a = ds.read(1).astype("float64")
        if ds.nodata is not None:
            a[a == ds.nodata] = np.nan
        a[a < -1000] = np.nan
        t2, crs2 = ds.transform, ds.crs or crs
    return _finish(src, a, t2, crs2, out, cell, [{"url": url, "params": params, "status": 200, "bytes": len(r.content),
                                                 "sha256": hashlib.sha256(r.content).hexdigest()}])


def fetch_flanders_lidar(bounds, res_m: float, out: Path, *, http) -> dict:
    import lidar
    try:
        rec = lidar.flanders(bounds, out, cell=max(1.0, float(res_m)), http=http)
    except lidar.LidarError as ex:
        raise DemSourceError(f"flanders-lidar: {ex}") from None
    rec.update({"entry": INFO["flanders-lidar"]["entry"], "license": "attribution"})
    return rec


def fetch_usgs_lidar(bounds, res_m: float, out: Path, *, http) -> dict:
    """5.20.0 (run day 2, item 8): a USGS 3DEP point cloud for the window, bare earth (lidar.usgs; at most lidar.USGS_MAX_MB a read)."""
    import lidar
    try:
        rec = lidar.usgs(bounds, out, cell=max(1.0, float(res_m)), surface="dtm", http=http)
    except lidar.LidarError as ex:
        raise DemSourceError(f"usgs-lidar: {ex}") from None
    rec.update({"entry": INFO["usgs-lidar"]["entry"], "license": "public-domain"})
    return rec


def lantmateriet_items(bounds, http) -> list[dict]:
    """The Markhöjdmodell STAC items that touch a lon/lat window (keyless search). -> [{id, href}] of the COG data assets."""
    W, S, E, N = bounds
    r = http.get(LM_STAC, params={"bbox": f"{W},{S},{E},{N}", "limit": str(LM_MAX_ITEMS + 1)}, expect="json", max_bytes=10_000_000)
    feats = json.loads(r.content).get("features") or []
    out = []
    for f in feats:
        href = str(((f.get("assets") or {}).get("data") or {}).get("href") or "")
        u = urllib.parse.urlsplit(href)
        if u.scheme == "https" and (u.hostname or "").lower() == LM_HOST and href.lower().endswith(".tif"):
            out.append({"id": f.get("id"), "href": href})
    return out


def _basic_env(auth) -> dict:
    """GDAL's own HTTP Basic for /vsicurl/ reads, from the person's registered credential (never logged; the env lives for one read)."""
    url, headers = auth.apply("https://" + LM_HOST + "/", {})
    h = headers.get("Authorization") or ""
    return {"GDAL_HTTP_HEADERS": f"Authorization: {h}"} if h else {}


def fetch_lantmateriet(bounds, res_m: float, out: Path, *, http, store=None) -> dict:
    import credentials as cr
    try:
        auth = cr.resolve("cred:lantmateriet", store=store, host=LM_HOST)
    except cr.CredentialError as ex:
        raise DemSourceError("lantmateriet: the Markhöjdmodell files need your free Geotorget login, registered as map-credentials add lantmateriet "
                             f"--kind basic --host {LM_HOST} ({ex.findings[0]['message']})") from None
    items = lantmateriet_items(bounds, http)
    if not items:
        auth.close()
        raise DemSourceError("lantmateriet: no Markhöjdmodell tile in this window (Sweden only)")
    if len(items) > LM_MAX_ITEMS:
        auth.close()
        raise DemSourceError(f"lantmateriet: the window needs more than {LM_MAX_ITEMS} tiles; Copernicus covers a window this large")
    tr, shape, got_m = grid_4326(bounds, max(res_m, 1.0))
    arr = np.full(shape, np.nan)
    import rasterio
    n = 0
    try:
        env = {**_gdal_env(), **_basic_env(auth)}
        with rasterio.Env(**env):
            for it in items:
                n += _warp_into(it["href"], arr, tr, "EPSG:4326", got_m)
    finally:
        auth.close()
    if not n:
        raise DemSourceError("lantmateriet: the tiles could not be read (the login may lack the Markhöjdmodell order in Geotorget)")
    return _finish("lantmateriet", arr, tr, "EPSG:4326", out, got_m, [{"url": it["href"], "bytes": 0, "range_reads": True} for it in items],
                   {"credential": "lantmateriet", "host": LM_HOST})


def fetch_nasadem(bounds, res_m: float, out: Path, *, http, store=None) -> dict:
    """3.2.0: NASADEM tiles found through CMR and downloaded with the person's Earthdata token, mosaicked into the window's grid. 5.22.0 (run
    day 8, item 24): nasadem.py, with the archive's documented address when CMR cannot be searched and OpenTopography (demtype NASADEM) when
    only an OpenTopography key is registered."""
    import nasadem
    try:
        return nasadem.fetch(bounds, res_m, out, http=http, store=store)
    except nasadem.NasademError as ex:
        raise DemSourceError(f"nasadem: {ex}") from None


OT_DEMTYPES = ("COP30", "SRTMGL1", "NASADEM", "AW3D30", "COP90", "SRTMGL3", "SRTM15Plus")


def fetch_opentopography(bounds, res_m: float, out: Path, *, http, store=None, demtype: str = "COP30") -> dict:
    """3.2.0: OpenTopography's Global DEM API with the person's key (cred:opentopography): one GeoTIFF for the box, read into the window's grid.
    Named only (terrain.source: opentopography): a free key has 50 calls a day."""
    import library_request as lr
    if demtype not in OT_DEMTYPES:
        raise DemSourceError(f"opentopography: demtype is one of {', '.join(OT_DEMTYPES)}")
    W, S, E, N = bounds
    try:
        r = lr.run("ref.terrain.world.dem.opentopography", params={"demtype": demtype, "south": f"{S:.6f}", "north": f"{N:.6f}", "west": f"{W:.6f}",
                                                                  "east": f"{E:.6f}"}, http=http, store=store)
    except lr.RequestError as ex:
        raise DemSourceError(f"opentopography: {ex}") from None
    if r.get("answer") != "geotiff":
        raise DemSourceError(f"opentopography: the API answered {r.get('answer')}, not a GeoTIFF")
    tr, shape, got_m = grid_4326(bounds, max(res_m, 30.0 if demtype != "COP90" and demtype != "SRTMGL3" else 90.0))
    arr = np.full(shape, np.nan)
    if not _warp_into(r["path"], arr, tr, "EPSG:4326", got_m):
        raise DemSourceError("opentopography: the GeoTIFF could not be read")
    return _finish("opentopography", arr, tr, "EPSG:4326", out, got_m, [{"url": r["send"], "bytes": Path(r["path"]).stat().st_size}],
                   {"credential": "opentopography", "demtype": demtype})


def fetch(src: str, bounds, res_m: float, out: Path, *, http=None, opener=None) -> dict:
    """One of FETCHERS for the window, written to `out`. -> the fetch record."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if src == "canada-mrdem":
        return fetch_cog(src, MRDEM_URL, bounds, res_m, out, opener=opener)
    if src == "gebco":
        return fetch_cog(src, GEBCO_URL, bounds, res_m, out, opener=opener)
    if src in POLAR:
        return fetch_polar(src, bounds, res_m, out, opener=opener)
    if http is None:
        import terrain_fetch as tf
        http = tf.safe_http()
    if src == "gsi-japan":
        return fetch_gsi(bounds, res_m, out, http=http)
    if src == "ga-lidar-5m":
        return fetch_ga(bounds, res_m, out, http=http)
    if src == "ign-rge-alti":
        return fetch_ign(bounds, res_m, out, http=http)
    if src == "flanders-dhmv":
        return _wcs10_projected(src, FLANDERS_WCS, FLANDERS_COVERAGE, "EPSG:31370", bounds, res_m, out, http=http)
    if src == "flanders-lidar":
        return fetch_flanders_lidar(bounds, res_m, out, http=http)
    if src == "usgs-lidar":
        return fetch_usgs_lidar(bounds, res_m, out, http=http)
    if src == "lantmateriet":
        return fetch_lantmateriet(bounds, res_m, out, http=http)
    if src == "os-terrain-50":
        import os_terrain
        return os_terrain.fetch(bounds, res_m, out, http=http)
    if src == "nasadem":
        return fetch_nasadem(bounds, res_m, out, http=http)
    if src == "opentopography":
        return fetch_opentopography(bounds, res_m, out, http=http)
    raise DemSourceError(f"no elevation source '{src}'")
