#!/usr/bin/env python3
"""os_terrain: OS Terrain 50, Ordnance Survey's 50 m bare-earth model of Great Britain, as an elevation source (5.25.15, run 22, item 64).

    os_terrain.py build terr50_gagg_gb.zip gb.tif [--res 50|100|200]   # one GeoTIFF of Great Britain from the zip of zips
    terrain.source: os-terrain-50                                       # on a map: the zip is downloaded once (162 MB), then read from the cache

The library entry was a draft: the Downloads API lists the ASCII grid (a zip holding one zip per 10 km square, each with one .asc of 200 x 200
cells), and nothing read it. The zip is downloaded once from the OS Downloads API (keyless, Open Government Licence) into the terrain cache, built
into one GeoTIFF in British National Grid (heights kept to 0.1 m, with overviews), and each map reads its window from that. Named only: `auto`
never starts a 162 MB download. Squares that are all sea are not in the product; those cells are nodata and the next source fills them.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

URL = "https://api.os.uk/downloads/v1/products/Terrain50/downloads?area=GB&format=ASCII+Grid+and+GML+%28Grid%29&redirect"
ZIP_NAME, TIF_NAME = "terr50_gagg_gb.zip", "os-terrain-50_gb.tif"
MAX_MB = 400
CELL = 50
TILE_M, N = 10_000, 200                         # a 10 km square of 200 x 200 cells
XMIN, YMIN, XMAX, YMAX = 0, 0, 700_000, 1_300_000  # the National Grid's land extent
SCALE = 0.1                                     # heights are published to 0.1 m
ND = -32768
MAX_PX = 8192                                   # the source is a local file: a large sheet may read a finer window than a service allows


class OsTerrainError(Exception):
    pass


def parse_asc(data: bytes) -> tuple[float, float, np.ndarray]:
    """One ESRI ASCII grid tile -> (west, south, heights with row 0 in the north, NaN where the tile says nodata)."""
    head: dict = {}
    fh = io.BytesIO(data)
    pos = 0
    for line in fh:
        m = re.match(rb"\s*([A-Za-z_]+)\s+(-?[\d.eE+]+)\s*$", line)
        if not m:
            break
        head[m.group(1).decode().lower()] = float(m.group(2))
        pos = fh.tell()
    try:
        nc, nr, cell = int(head["ncols"]), int(head["nrows"]), head["cellsize"]
        w, s = head["xllcorner"], head["yllcorner"]
    except KeyError as ex:
        raise OsTerrainError(f"not an ASCII grid: no {ex.args[0]} in the header") from None
    if cell != CELL or nc != N or nr != N:
        raise OsTerrainError(f"an OS Terrain 50 tile has {N} x {N} cells of {CELL} m, not {nc} x {nr} of {cell:g} m")
    a = np.array(data[pos:].split(), dtype="float64")
    if a.size != nc * nr:
        raise OsTerrainError(f"the tile holds {a.size} heights, not {nc * nr}")
    a = a.reshape(nr, nc)
    if "nodata_value" in head:
        a[a == head["nodata_value"]] = np.nan
    return w, s, a


def tiles(zip_path):
    """(name, west, south, heights) for every 10 km square in the zip of zips."""
    with zipfile.ZipFile(zip_path) as z:
        inner = [n for n in z.namelist() if n.lower().endswith(".zip")]
        if not inner:
            raise OsTerrainError(f"{Path(zip_path).name} holds no tile zips: download the ASCII Grid format of OS Terrain 50")
        for n in inner:
            with zipfile.ZipFile(io.BytesIO(z.read(n))) as t:
                asc = next((m for m in t.namelist() if m.lower().endswith(".asc")), None)
                if asc:
                    yield (n, *parse_asc(t.read(asc)))


def sea_out(a: np.ndarray) -> np.ndarray:
    """The grid with its sea cells as nodata, in place. The tiles carry the sea as heights from -2.4 m to 0, so it drew as low land; a cell at
    or under 0 that joins the open sea is sea. Ground under sea level behind its banks (the Fens, the Somerset Levels) stays land."""
    from scipy import ndimage
    gone = a == ND
    if gone.any():
        a[ndimage.binary_propagation(gone, mask=gone | (a <= 0))] = ND
    return a


def build(zip_path, out, res: int = CELL) -> dict:
    """The zip of zips as one GeoTIFF in EPSG:27700 (int16 decimetres, overviews; the sea is nodata, sea_out). `res` is 50, 100 or 200 m; a coarser cell is the mean of its
    50 m cells."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin
    from rasterio.windows import Window
    if res % CELL or N % (res // CELL):
        raise OsTerrainError("res is a multiple of 50 m that divides a 10 km square: 50, 100, 200")
    k, n = res // CELL, N // (res // CELL)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    W, H = (XMAX - XMIN) // res, (YMAX - YMIN) // res
    a_all = np.full((H, W), ND, "int16")
    count, top = 0, -9999.0
    for _name, w, s, a in tiles(zip_path):
        if k > 1:
            a = a.reshape(n, k, n, k).mean(axis=(1, 3))
        ok = np.isfinite(a)
        if not ok.any():
            continue
        c, r = int(round((w - XMIN) / res)), int(round((YMAX - s - TILE_M) / res))
        if not (0 <= c <= W - n and 0 <= r <= H - n):
            continue
        a_all[r:r + n, c:c + n] = np.where(ok, np.round(np.where(ok, a, 0) / SCALE), ND).astype("int16")
        top = max(top, float(np.nanmax(a)))
        count += 1
    if not count:
        raise OsTerrainError(f"{Path(zip_path).name} holds no tile that could be read")
    sea_out(a_all)
    tmp = out.with_suffix(".part.tif")
    with rasterio.open(tmp, "w", driver="GTiff", width=W, height=H, count=1, dtype="int16", crs="EPSG:27700", nodata=ND, tiled=True,
                       blockxsize=512, blockysize=512, compress="deflate", predictor=2, zlevel=6, transform=from_origin(XMIN, YMAX, res, res)) as ds:
        for r in range(0, H, 2048):
            h = min(2048, H - r)
            ds.write(a_all[r:r + h], 1, window=Window(0, r, W, h))
        ds.scales = (SCALE,)
        ds.build_overviews([2, 4, 8, 16, 32], Resampling.average)
    tmp.replace(out)
    return {"path": str(out), "tiles": count, "res_m": res, "highest_m": round(top, 1), "bytes": out.stat().st_size}


def national(folder: Path, http) -> tuple[Path, list]:
    """The one GeoTIFF of Great Britain in the terrain cache, made from the zip on first use. -> (path, requests made)."""
    tif, zp, reqs = folder / TIF_NAME, folder / ZIP_NAME, []
    if tif.is_file():
        return tif, reqs
    if not zp.is_file():
        try:
            r = http.download(URL, zp, max_mb=MAX_MB)
        except Exception as ex:  # noqa: BLE001 - said with the way round it
            raise OsTerrainError(f"the 162 MB grid could not be downloaded from the OS Downloads API ({str(ex)[:160]}); download the ASCII Grid of OS "
                                 f"Terrain 50 in a browser and save it as {zp}") from None
        reqs.append({"url": URL, "status": 200, "bytes": zp.stat().st_size, "sha256": getattr(r, "sha256", None)})
        if not zipfile.is_zipfile(zp):
            zp.unlink()
            raise OsTerrainError("the OS Downloads API did not answer with a zip")
    build(zp, tif)
    return tif, reqs


def fetch(bounds, res_m: float, out: Path, *, http) -> dict:
    """dem_sources.fetch for os-terrain-50: the window read from the national GeoTIFF, heights in metres."""
    import dem_sources as ds
    import rasterio
    from rasterio.warp import reproject, Resampling
    try:
        tif, reqs = national(Path(out).parent, http)
    except OsTerrainError as ex:
        raise ds.DemSourceError(f"os-terrain-50: {ex}") from None
    with rasterio.open(tif) as d:
        native = float(abs(d.res[0]))
    tr, shape, got = ds.grid_4326(bounds, max(float(res_m), native), max_px=MAX_PX)
    with rasterio.open(tif) as d0:
        lvl = ds._overview_for(d0, got)
    arr = np.full(shape, np.nan, "float32")
    with (rasterio.open(tif, overview_level=lvl) if lvl is not None else rasterio.open(tif)) as d:
        reproject(rasterio.band(d, 1), arr, src_transform=d.transform, src_crs=d.crs, src_nodata=ND, dst_transform=tr, dst_crs="EPSG:4326",
                  dst_nodata=np.nan, resampling=Resampling.bilinear)
    if not np.isfinite(arr).any():
        raise ds.DemSourceError("os-terrain-50: no height in this window (Great Britain only: not Northern Ireland, the Isle of Man or open sea)")
    return ds._finish("os-terrain-50", arr * SCALE, tr, "EPSG:4326", Path(out), got, reqs,
                      {"national_file": str(tif), "national_res_m": native, "national_sha256": hashlib.sha256(tif.read_bytes()).hexdigest()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="the zip of zips as one GeoTIFF")
    b.add_argument("zip")
    b.add_argument("out")
    b.add_argument("--res", type=int, default=CELL)
    a = ap.parse_args(argv)
    try:
        print(json.dumps({"ok": True, **build(a.zip, a.out, a.res)}, indent=2))
        return 0
    except (OsTerrainError, OSError, zipfile.BadZipFile) as ex:
        print(json.dumps({"ok": False, "error": str(ex)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
