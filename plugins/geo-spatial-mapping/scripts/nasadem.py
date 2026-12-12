#!/usr/bin/env python3
"""nasadem: NASADEM tiles read, mosaicked and fetched (5.22.0, run day 8, item 24).

NASADEM (NASA JPL 2020, reprocessed SRTM, 1 arc second, 60 N to 56 S) comes as one zip a 1-degree tile, `NASADEM_HGT_n36w113.zip`, holding
`n36w113.hgt`: 3,601 x 3,601 big-endian 16-bit heights in metres from the tile's north-west corner, -32768 where there is no height, the cells
centred on whole arc seconds (so the first row and column overlap the next tile's last). Item 24 brought four tiles by hand and needed a mosaic
step of its own, because terrain.py fetch had no NASADEM source. Now:

    terrain.py fetch --source nasadem --bounds W,S,E,N --out dem.tif             (fetched: CMR lists the tiles; else the documented address)
    terrain.py fetch --hgt NASADEM_HGT_n36w113.zip n36w112.hgt DIR/ --out dem.tif [--bounds W,S,E,N] [--res 30]
                                                                                 (the tiles a person brought: zips, .hgt files or a folder)

Routes for a fetch, in order (`route`):
  cmr              CMR's granule search for NASADEM_HGT 001 in the window (keyless), each zip downloaded with the person's ONE Earthdata
                   token (earthdata.py, cred:earthdata) from the LP DAAC cloud archive.
  direct           the archive's documented address pattern, tile by tile, when CMR cannot be searched:
                   https://data.lpdaac.earthdatacloud.nasa.gov/lp-prod-protected/NASADEM_HGT.001/NASADEM_HGT_{tile}/NASADEM_HGT_{tile}.zip
                   (the same token; a tile of open sea is not in the archive and is said as missing).
  opentopography   OpenTopography's Global DEM API (demtype NASADEM) with the person's OpenTopography key (cred:opentopography), when no
                   Earthdata token is registered and that key is.

Keys go through the plugin's credentials module (map-credentials add earthdata, map-credentials add opentopography): never a key or a token
on a command line, in a MapSpec or in a URL written here. Every tile the window needs and does not get is named (`missing_tiles`), so a
mosaic that would end inside the map says which tile to fetch, not only that the relief has an edge (dem_coverage, MAP-CART-040).
"""
from __future__ import annotations

import math
import re
import zipfile
from pathlib import Path

import numpy as np

DIRECT_URL = "https://data.lpdaac.earthdatacloud.nasa.gov/lp-prod-protected/NASADEM_HGT.001/NASADEM_HGT_{tile}/NASADEM_HGT_{tile}.zip"
HGT_NODATA = -32768
TILE_RE = re.compile(r"([ns])(\d{2})([ew])(\d{3})", re.I)
MAX_TILES = 9                 # as earthdata.DEM_MAX_TILES: a window wider than this is Copernicus's
NATIVE_M = 30.0


class NasademError(Exception):
    pass


def tile_name(lat: int, lon: int) -> str:
    """The tile whose south-west corner is (lat, lon): n36w113."""
    return f"{'n' if lat >= 0 else 's'}{abs(lat):02d}{'e' if lon >= 0 else 'w'}{abs(lon):03d}"


def tile_origin(name: str) -> tuple[int, int]:
    """(lat, lon) of a tile's south-west corner from its name (n36w113 -> (36, -113))."""
    m = TILE_RE.search(Path(str(name)).name)
    if not m:
        raise NasademError(f"{Path(str(name)).name} is not named as a NASADEM or SRTM tile (n36w113)")
    lat = int(m.group(2)) * (1 if m.group(1).lower() == "n" else -1)
    lon = int(m.group(4)) * (1 if m.group(3).lower() == "e" else -1)
    return lat, lon


def tiles_for(bounds) -> list[str]:
    """The tiles a lon/lat window touches (its far edges exclusive: a window ending on a whole degree does not take the next tile)."""
    W, S, E, N = (float(v) for v in bounds)
    lats = range(int(math.floor(S)), max(int(math.floor(S)), int(math.ceil(N)) - 1) + 1)
    lons = range(int(math.floor(W)), max(int(math.floor(W)), int(math.ceil(E)) - 1) + 1)
    return [tile_name(la, lo) for la in lats for lo in lons]


def direct_urls(bounds) -> list[dict]:
    """The archive's documented address for every tile of the window. -> [{tile, url}]"""
    return [{"tile": t, "url": DIRECT_URL.format(tile=t)} for t in tiles_for(bounds)]


def read_hgt(path) -> tuple[np.ndarray, int, int]:
    """One tile's heights (float, NaN where there is none), from a .hgt file or the .hgt inside a zip. -> (array, lat, lon of its SW corner)."""
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            member = next((n for n in z.namelist() if n.lower().endswith(".hgt")), None)
            if member is None:
                raise NasademError(f"{p.name} holds no .hgt file")
            raw = z.read(member)
            name = member
    else:
        raw = p.read_bytes()
        name = p.name
    n = int(round(math.sqrt(len(raw) // 2)))
    if n * n * 2 != len(raw) or n < 2:
        raise NasademError(f"{Path(name).name} is not a square grid of 16-bit heights ({len(raw)} bytes)")
    a = np.frombuffer(raw, dtype=">i2").reshape(n, n).astype("float32")
    a[a == HGT_NODATA] = np.nan
    lat, lon = tile_origin(name if TILE_RE.search(Path(name).name) else p.name)
    return a, lat, lon


def hgt_files(paths) -> list[Path]:
    """The tiles among the paths given: zips and .hgt files, and those inside a folder."""
    out: list[Path] = []
    for x in paths:
        p = Path(x)
        if p.is_dir():
            out += sorted(q for q in p.iterdir() if q.suffix.lower() in (".zip", ".hgt") and TILE_RE.search(q.name))
        elif p.is_file():
            out.append(p)
        else:
            raise NasademError(f"{p} is not a file or a folder")
    if not out:
        raise NasademError("no NASADEM tile (.zip or .hgt, named as n36w113) among the paths given")
    return out


def mosaic(paths, out: Path, *, bounds=None, res_m: float | None = None) -> dict:
    """The tiles given mosaicked into one GeoTIFF in lon/lat (float32 metres, nodata -9999) for `bounds` (default: every tile given) at
    `res_m` (default 30 m, the tiles' own 1 arc second). -> a fetch record (source nasadem, entry, attribution, tiles, missing_tiles)."""
    import dem_sources as ds_
    from rasterio.transform import from_origin
    from rasterio.warp import reproject, Resampling
    files = hgt_files(paths)
    tiles = []
    for f in files:
        a, lat, lon = read_hgt(f)
        tiles.append((f, a, lat, lon))
    if bounds is None:
        bounds = (min(t[3] for t in tiles), min(t[2] for t in tiles), max(t[3] for t in tiles) + 1, max(t[2] for t in tiles) + 1)
    bounds = tuple(float(v) for v in bounds)
    res = float(res_m or NATIVE_M)
    tr, shape, got_m = ds_.grid_4326(bounds, max(res, NATIVE_M))
    dst = np.full(shape, np.nan)
    used = []
    for f, a, lat, lon in tiles:
        if lon + 1 <= bounds[0] or lon >= bounds[2] or lat + 1 <= bounds[1] or lat >= bounds[3]:
            continue
        n = a.shape[0]
        step = 1.0 / (n - 1)
        src_tr = from_origin(lon - step / 2, lat + 1 + step / 2, step, step)
        tmp = np.full(shape, np.nan)
        reproject(a, tmp, src_transform=src_tr, src_crs="EPSG:4326", dst_transform=tr, dst_crs="EPSG:4326", src_nodata=np.nan, dst_nodata=np.nan,
                  resampling=Resampling.bilinear)
        ok = np.isfinite(tmp) & np.isnan(dst)
        dst[ok] = tmp[ok]
        used.append(tile_name(lat, lon))
    if not used:
        raise NasademError("none of the tiles given lies in the window")
    want = tiles_for(bounds)
    missing = [t for t in want if t not in used]
    rec = ds_._finish("nasadem", dst, tr, "EPSG:4326", Path(out), got_m, [], {"tiles": sorted(used), "missing_tiles": missing, "route": "files",
                                                                           "files": [Path(f).name for f in files]})
    rec["bounds_wgs84"] = list(bounds)
    return rec


def fetch(bounds, res_m: float, out: Path, *, http=None, store=None, route: str = "auto", search=None, download=None, opentopo=None) -> dict:
    """NASADEM for a window by the first route that works (cmr, then direct; opentopography when no Earthdata token is registered and an
    OpenTopography key is). `search`, `download` and `opentopo` stand in for earthdata.dem_tiles, earthdata.fetch and
    dem_sources.fetch_opentopography (tests). -> the fetch record."""
    import dem_sources as ds_
    import earthdata as ed
    want = tiles_for(bounds)
    if len(want) > MAX_TILES:
        raise NasademError(f"the window touches {len(want)} one-degree tiles, more than {MAX_TILES}; Copernicus covers a window this large")
    route = (route or "auto").lower()
    if route not in ("auto", "cmr", "direct", "opentopography"):
        raise NasademError("route is auto, cmr, direct or opentopography")
    search = search or (lambda b: ed.dem_tiles("nasadem", b, http=http))
    download = download or (lambda urls: ed.fetch(urls=urls, short_name=ed.NASADEM["short_name"], http=http, store=store,
                                                  max_files=ed.DEM_MAX_TILES, max_mb=400))
    notes = []
    if route in ("auto", "opentopography"):
        try:
            have_token = ed.token(store, required=False) is not None
        except ed.EarthdataError:
            have_token = False
        if route == "opentopography" or not have_token:
            import terrain_fetch as tf
            if route == "opentopography" or not tf.credential_missing(tf.source_info("opentopography"), store):
                ot = opentopo or (lambda b, r, o: ds_.fetch_opentopography(b, r, o, http=http, store=store, demtype="NASADEM"))
                try:
                    rec = ot(bounds, res_m, out)
                except ds_.DemSourceError as ex:
                    raise NasademError(str(ex)) from None
                rec.update({"route": "opentopography", "source": "nasadem", "entry": ds_.INFO["nasadem"]["entry"],
                            "attribution": ds_.INFO["nasadem"]["attribution"], "via": "OpenTopography Global DEM API (demtype NASADEM)"})
                return rec
            if not have_token:
                raise NasademError("NASADEM needs your Earthdata token (map-credentials add earthdata) or an OpenTopography key (map-credentials "
                                   "add opentopography); none can be read here. Where the keys are kept on the person's computer and this shell "
                                   "cannot read them, fetch the tiles with the data server's earthdata_search and earthdata_fetch (short_name "
                                   "NASADEM_HGT), then mosaic them: terrain.py fetch --hgt TILE.zip ... --bounds W,S,E,N --out dem.tif")
    urls, used_route = None, None
    if route in ("auto", "cmr"):
        try:
            found = search(bounds)
            urls = [t["url"] for t in found]
            used_route = "cmr"
            if not urls:
                raise NasademError("CMR lists no NASADEM tile in this window (open sea, or outside 60 N to 56 S)")
        except ed.EarthdataError as ex:
            if route == "cmr":
                raise NasademError(f"CMR search: {ex}") from None
            notes.append(f"CMR could not be searched ({str(ex)[:120]}); the tiles were asked at the archive's documented address")
    if urls is None:
        urls = [d["url"] for d in direct_urls(bounds)]
        used_route = "direct"
    got = {"files": [], "handoff": []}
    if used_route == "cmr":
        try:
            got = download(urls)
        except ed.EarthdataError as ex:
            raise NasademError(str(ex)) from None
    else:                                    # tile by tile: a tile of open sea is not in the archive, and the others still come
        for u in urls:
            try:
                g1 = download([u])
            except ed.EarthdataError as ex:
                if "token" in str(ex).lower() or str(getattr(ex, "rule", "") or "").startswith("MAP-CRED"):
                    raise NasademError(str(ex)) from None
                notes.append(f"{Path(u).name}: not fetched ({str(ex)[:100]})")
                continue
            got["files"] += list(g1.get("files") or [])
            got["handoff"] += list(g1.get("handoff") or [])
    files = [Path(p) for p in got.get("files") or []]
    if not files:
        raise NasademError("the tiles were asked for and none came back" + (f": {notes[-1]}" if notes else ""))
    rec = mosaic(files, out, bounds=bounds, res_m=res_m)
    rec.update({"route": used_route, "credential": "earthdata", "handoff": got.get("handoff"), "notes": notes,
                "requests": [{"url": u, "bytes": next((Path(f).stat().st_size for f in files if Path(f).name == Path(u).name), 0)} for u in urls]})
    return rec
