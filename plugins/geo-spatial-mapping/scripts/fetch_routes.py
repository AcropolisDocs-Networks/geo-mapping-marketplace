#!/usr/bin/env python3
"""fetch_routes: fetch routes for large open files that were "a file you bring" (5.22.0, run day 6, items 16 and 19; run day 3, item 7).

    fetch_routes.py download ENTRY_ID [--variant CC] [--bbox=W,S,E,N] [--time-budget-s 140]    (ref_fetch.py download does the same)
    fetch_routes.py s2 --bbox=W,S,E,N                     the S2 level-4 cells over a box (Google Open Buildings' files)

A library entry names its route in `delivery.route`:

  os-downloads        Ordnance Survey's open products (OS Open Names, OS Open Zoomstack) from the OS Downloads API, no key: the product's
                      download list (api.os.uk/downloads/v1/products/<product>/downloads) gives the file's address, size and MD5; the file is
                      read by byte ranges into the project's folder, a bounded part each call, and the next call continues (ranged_download).
                      The MD5 is checked when the last byte is in. ref_fetch.py read then reads the map's box from it (a GeoPackage inside a
                      zip is read where it is, through GDAL's zip reader, or unpacked once beside it).
  wof-country         Who's On First's per-country SQLite (data.geocode.earth/wof/dist/sqlite/whosonfirst-data-admin-<cc>-latest.db.bz2), any
                      country: the variant is the ISO 3166 alpha-2 code, or the box's countries; downloaded the same way, decompressed once,
                      then read by placetype and box (ref_fetch.read_wof_sqlite).
  open-buildings-s2   Google Open Buildings v3 (polygons_s2_level_4_gzip/<token>_buildings.csv.gz): the S2 level-4 cells over the box are
                      computed here (s2_cells), each cell's file downloaded the same way, then read in chunks keeping the footprints whose
                      centre is in the box, as GeoParquet.
  ms-buildings-quadkey  Microsoft Global ML Building Footprints (5.25.14, run 21 item 61; was "a file you bring"): the index
                      dataset-links.csv (Location, QuadKey, Url) is read once, the zoom-9 quadkeys over the box are computed here
                      (quadkeys), each matching tile's .csv.gz of GeoJSON lines is downloaded the same way, then read keeping the footprints
                      whose centre is in the box, as GeoParquet.

Every byte goes through the plugin's guarded client (ogc_http.SafeHTTP: public addresses, byte and time caps, the audit). The files are kept
where every job reads them (gmap_common.shared_cache_root; or WORK_FOLDER/data/<kind>/ when a tool call names one), so a second map of the
same country downloads nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import geom as gk

CHUNK_MB = 16
CALL_BUDGET_S = 140.0
OS_API = "https://api.os.uk/downloads/v1/products/{product}/downloads"
WOF_URL = "https://data.geocode.earth/wof/dist/sqlite/whosonfirst-data-admin-{cc}-latest.db.bz2"
OPEN_BUILDINGS_URL = "https://storage.googleapis.com/open-buildings-data/v3/polygons_s2_level_4_gzip/{token}_buildings.csv.gz"
MS_BUILDINGS_INDEX = "https://minedbuildings.z5.web.core.windows.net/global-buildings/dataset-links.csv"
ROUTES = ("os-downloads", "wof-country", "open-buildings-s2", "fcc-uls", "ms-buildings-quadkey")
MAX_DOWNLOAD_MB = 6000
CC_RE = re.compile(r"^[a-z]{2}$")


class RouteError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_USAGE, rule: str | None = None):
        super().__init__(message)
        self.code, self.rule = code, rule


def _http(http=None):
    if http is not None:
        return http
    import ogc_http as oh
    return oh.SafeHTTP(limits={"timeout_s": 120, "max_bytes": (CHUNK_MB + 1) * 1_000_000, "retries": 1})


def downloads_dir(kind: str) -> Path:
    """Where a route keeps its files: the named work folder's data/<kind>/ inside a tool call that named one, else the shared cache."""
    if gc._OUTPUTS.get() is not None:
        return gc.data_dir(kind)
    return gc.shared_cache_root() / "cache" / "downloads" / kind


def find_download(kind: str, name: str) -> Path | None:
    """A complete download of NAME wherever a route left it: this call's folder, the shared cache, or any cache root."""
    for d in [downloads_dir(kind), gc.shared_cache_root() / "cache" / "downloads" / kind] + [r / "cache" / "downloads" / kind for r in gc.cache_roots()]:
        p = d / name
        if p.is_file():
            return p
    return None


def os_kept(product: str) -> Path | None:
    """The complete file of an OS product an earlier fetch kept (its <product>.json names it), wherever it is."""
    roots = [downloads_dir("os"), gc.shared_cache_root() / "cache" / "downloads" / "os"] + [r / "cache" / "downloads" / "os" for r in gc.cache_roots()]
    for d in roots:
        try:
            name = json.loads((d / f"{product}.json").read_text(encoding="utf-8")).get("file")
        except (OSError, ValueError):
            continue
        if name and (d / name).is_file():
            return d / name
    return None


# ------------------------------------------------------------------------------------------------------------------ the ranged download
def _total_of(headers: dict) -> int | None:
    cr = None
    for k, v in (headers or {}).items():
        if str(k).lower() == "content-range":
            cr = str(v)
    if cr and "/" in cr:
        t = cr.rsplit("/", 1)[1].strip()
        return int(t) if t.isdigit() else None
    return None


def ranged_download(url: str, dest: Path, *, http=None, size: int | None = None, md5: str | None = None, chunk_mb: float = CHUNK_MB,
                    time_budget_s: float | None = CALL_BUDGET_S, cap_mb: float = MAX_DOWNLOAD_MB, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Read URL into DEST by byte ranges, CHUNK_MB a request, for at most time_budget_s this call; what is read is kept in DEST.part with a
    record (DEST.part.json: url, size, bytes) and the next call continues from there. -> {done, path, bytes, size, calls, md5_checked}.
    A server that answers a range with the whole file (200) is read whole only when the file fits one chunk; else refused."""
    dest = Path(dest)
    if dest.is_file():
        return {"done": True, "path": str(dest), "bytes": dest.stat().st_size, "size": dest.stat().st_size, "cached": True}
    dest.parent.mkdir(parents=True, exist_ok=True)
    part, rec_p = dest.with_name(dest.name + ".part"), dest.with_name(dest.name + ".part.json")
    try:
        rec = json.loads(rec_p.read_text(encoding="utf-8"))
        if rec.get("url") != url:
            rec = {}
    except (OSError, ValueError):
        rec = {}
    have = part.stat().st_size if part.is_file() and rec else 0
    if not rec and part.exists():
        part.unlink()
    rec.update({"url": url, "calls": int(rec.get("calls") or 0) + 1})
    if size:
        rec["size"] = int(size)
    if rec.get("size") and float(rec["size"]) > cap_mb * 1e6:
        raise RouteError(f"the file is {rec['size'] / 1e6:,.0f} MB, over the {cap_mb:,.0f} MB this route downloads", gc.EXIT_REFUSED, "MAP-SVC-004")
    h = _http(http)
    step = int(chunk_mb * 1_000_000)
    t0 = clock()
    while True:
        tot = rec.get("size")
        if tot is not None and have >= int(tot):
            break
        if time_budget_s and clock() - t0 > time_budget_s:
            break
        b = have + step - 1 if tot is None else min(int(tot) - 1, have + step - 1)
        r = h.get(url, headers={"Range": f"bytes={have}-{b}", "Accept-Encoding": "identity"}, expect="any", max_bytes=step + 4096)
        if r.status == 200:
            if have == 0 and len(r.content) <= step:
                with open(part, "wb") as f:
                    f.write(r.content)
                have = len(r.content)
                rec["size"] = have
                break
            raise RouteError("the server answered a byte-range request with the whole file; it cannot be read in parts", gc.EXIT_SERVICE, "MAP-SVC-013")
        if r.status == 416 and tot is None and have > 0:
            rec["size"] = have
            break
        if r.status != 206:
            raise RouteError(f"HTTP {r.status} for bytes {have}-{b} of {url.rsplit('/', 1)[-1].split('?')[0]}", gc.EXIT_SERVICE, "MAP-SVC-013")
        t = _total_of(getattr(r, "headers", {}) or {})
        if t is not None:
            if rec.get("size") and int(rec["size"]) != t:
                raise RouteError(f"the file changed on the server while it was read ({rec['size']} bytes, now {t}); remove {part.name} and start again",
                                 gc.EXIT_SERVICE, "MAP-SVC-013")
            rec["size"] = t
            if t > cap_mb * 1e6:
                raise RouteError(f"the file is {t / 1e6:,.0f} MB, over the {cap_mb:,.0f} MB this route downloads", gc.EXIT_REFUSED, "MAP-SVC-004")
        with open(part, "ab") as f:
            f.write(r.content)
        have += len(r.content)
        rec["bytes"] = have
        rec_p.write_text(json.dumps(rec), encoding="utf-8")
        if not r.content:
            break
    rec["bytes"] = have
    rec_p.write_text(json.dumps(rec), encoding="utf-8")
    done = rec.get("size") is not None and have >= int(rec["size"])
    out = {"done": done, "path": str(dest if done else part), "bytes": have, "size": rec.get("size"), "calls": rec["calls"], "md5_checked": False}
    if not done:
        pct = f" ({have / rec['size']:.0%})" if rec.get("size") else ""
        out["next"] = f"{have / 1e6:,.0f} MB of {((rec.get('size') or 0) / 1e6):,.0f} MB read{pct}; run the same fetch again: it continues from byte {have:,}"
        return out
    if md5:
        hm = hashlib.md5()                                 # noqa: S324 - the publisher's own check sum, not a security use
        with open(part, "rb") as f:
            for blk in iter(lambda: f.read(1 << 22), b""):
                hm.update(blk)
        if hm.hexdigest().lower() != str(md5).lower():
            part.unlink()
            rec_p.unlink(missing_ok=True)
            raise RouteError(f"the downloaded file does not match the publisher's MD5 ({hm.hexdigest()[:12]}..., expected {str(md5)[:12]}...); "
                             "it was removed: fetch again", gc.EXIT_LINT, "MAP-SVC-013")
        out["md5_checked"] = True
    part.replace(dest)
    rec_p.unlink(missing_ok=True)
    out["path"] = str(dest)
    return out


# ------------------------------------------------------------------------------------------------------------------ OS Downloads API
def os_download_info(product: str, fmt: str = "GeoPackage", area: str = "GB", *, http=None) -> dict:
    """{url, size, md5, fileName, format, area} of one file of an OS open product, from the Downloads API's list (no key)."""
    if not re.fullmatch(r"[A-Za-z0-9]+", str(product or "")):
        raise RouteError(f"'{product}' is not an OS product name")
    r = _http(http).get(OS_API.format(product=product), expect="json", max_bytes=2_000_000)
    rows = json.loads(r.content) if isinstance(r.content, (bytes, str)) else r.content
    rows = rows if isinstance(rows, list) else (rows or {}).get("downloads") or []
    want = str(fmt).lower()
    hits = [x for x in rows if isinstance(x, dict) and str(x.get("area") or "").upper() == area.upper()
            and want in str(x.get("format") or "").lower()]
    if not hits:
        have = sorted({f"{x.get('format')} ({x.get('area')})" for x in rows if isinstance(x, dict)})
        raise RouteError(f"OS {product} lists no {fmt} file for {area} (it lists: {', '.join(have) or 'nothing'})", gc.EXIT_SERVICE, "MAP-SVC-013")
    x = hits[0]
    if not str(x.get("url") or "").startswith("https://"):
        raise RouteError(f"OS {product}: the listed address is not https", gc.EXIT_REFUSED, "MAP-SVC-020")
    return {"url": x["url"], "size": int(x["size"]) if str(x.get("size") or "").isdigit() else None, "md5": x.get("md5"),
            "fileName": re.sub(r"[^A-Za-z0-9._-]", "_", str(x.get("fileName") or f"{product}_{area}_{fmt}.zip")), "format": x.get("format"), "area": x.get("area")}


# ------------------------------------------------------------------------------------------------------------------ S2 cells (Open Buildings)
_IJ_TO_POS = ((0, 1, 3, 2), (0, 3, 1, 2), (2, 3, 1, 0), (2, 1, 3, 0))
_POS_TO_ORIENT = (1, 0, 0, 3)
MAX_LEVEL = 30


def _st(u: float) -> float:
    return 0.5 * math.sqrt(1 + 3 * u) if u >= 0 else 1 - 0.5 * math.sqrt(1 - 3 * u)


def s2_cell_id(lon: float, lat: float, level: int = 30) -> int:
    """The S2 cell id at `level` holding a point (the S2 geometry library's face, quadratic projection and Hilbert order)."""
    la, lo = math.radians(lat), math.radians(lon)
    x, y, z = math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)
    ax = [abs(x), abs(y), abs(z)]
    axis = ax.index(max(ax))
    face = axis + (3 if (x, y, z)[axis] < 0 else 0)
    if face == 0:
        u, v = y / x, z / x
    elif face == 1:
        u, v = -x / y, z / y
    elif face == 2:
        u, v = -x / z, -y / z
    elif face == 3:
        u, v = z / x, y / x
    elif face == 4:
        u, v = z / y, -x / y
    else:
        u, v = -y / z, -x / z
    n = 1 << MAX_LEVEL
    i = min(n - 1, max(0, int(math.floor(_st(u) * n))))
    j = min(n - 1, max(0, int(math.floor(_st(v) * n))))
    orient = face & 1
    pos = 0
    for k in range(MAX_LEVEL - 1, -1, -1):
        ij = (((i >> k) & 1) << 1) | ((j >> k) & 1)
        p = _IJ_TO_POS[orient][ij]
        pos = (pos << 2) | p
        orient ^= _POS_TO_ORIENT[p]
    leaf = (face << 61) | (pos << 1) | 1
    lsb = 1 << (2 * (MAX_LEVEL - level))
    return (leaf & -lsb) | lsb


def s2_token(cell_id: int) -> str:
    return f"{cell_id:016x}".rstrip("0") or "X"


def s2_cells(bbox, level: int = 4) -> list[str]:
    """The tokens of the S2 cells at `level` that hold any point of the box, sampled finely enough for that level (a level-4 cell is about
    600 km across): a grid of at most ~0.25 degrees plus the box's edges."""
    W, S, E, N = (float(v) for v in bbox)
    step = min(0.25, max((E - W), (N - S)) / 4 or 0.25)
    nx, ny = max(2, int(math.ceil((E - W) / step)) + 1), max(2, int(math.ceil((N - S) / step)) + 1)
    out = []
    for a in range(nx):
        for b in range(ny):
            lon, lat = W + (E - W) * a / (nx - 1), S + (N - S) * b / (ny - 1)
            t = s2_token(s2_cell_id(lon, lat, level))
            if t not in out:
                out.append(t)
    return out


def open_buildings_read(paths: list[Path], bbox, out: Path, *, min_confidence: float = 0.0, chunk_rows: int = 200_000) -> dict:
    """The footprints of the cells' CSVs whose centre (latitude, longitude columns) is in the box, read in chunks, as GeoParquet at OUT."""
    import geopandas as gpd
    import pandas as pd
    import shapely
    W, S, E, N = (float(v) for v in bbox)
    parts, rows_read = [], 0
    for p in paths:
        for ch in pd.read_csv(p, chunksize=chunk_rows, compression="gzip" if str(p).endswith(".gz") else "infer"):
            rows_read += len(ch)
            m = (ch["longitude"] >= W) & (ch["longitude"] <= E) & (ch["latitude"] >= S) & (ch["latitude"] <= N)
            if "confidence" in ch.columns and min_confidence:
                m &= ch["confidence"] >= float(min_confidence)
            if m.any():
                parts.append(ch[m])
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({"latitude": [], "longitude": [], "geometry": []})
    geom = shapely.from_wkt(df["geometry"].astype(str).to_numpy()) if len(df) else []
    g = gpd.GeoDataFrame(df.drop(columns=["geometry"]), geometry=list(geom), crs="EPSG:4326")
    g["dataset"] = "Google Open Buildings v3"
    out.parent.mkdir(parents=True, exist_ok=True)
    g.to_parquet(out)
    return {"path": str(out), "features": int(len(g)), "rows_read": int(rows_read)}


# ------------------------------------------------------------------------------------------------------------------ Microsoft footprints
def quadkey(lon: float, lat: float, zoom: int) -> str:
    """The Bing Maps quadkey of the web-mercator tile holding (lon, lat) at ZOOM."""
    lat = gk.clamp_lat(lat)
    n = 1 << zoom
    x = min(n - 1, max(0, int((float(lon) + 180.0) / 360.0 * n)))
    s = math.sin(math.radians(lat))
    y = min(n - 1, max(0, int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n)))
    out = []
    for i in range(zoom, 0, -1):
        m, d = 1 << (i - 1), 0
        if x & m:
            d += 1
        if y & m:
            d += 2
        out.append(str(d))
    return "".join(out)


def quadkeys(bbox, zoom: int = 9) -> list[str]:
    """Every zoom-ZOOM quadkey a box touches (corners and a grid finer than a tile, so no tile in between is missed)."""
    W, S, E, N = (float(v) for v in bbox)
    step = 360.0 / (1 << zoom) / 2
    nx, ny = max(2, int((E - W) / step) + 2), max(2, int((N - S) / step) + 2)
    out: list[str] = []
    for a in range(nx):
        for b in range(ny):
            q = quadkey(W + (E - W) * a / (nx - 1), S + (N - S) * b / (ny - 1), zoom)
            if q not in out:
                out.append(q)
    return out


def ms_index_rows(index: Path, keys: list[str]) -> list[dict]:
    """The index rows (Location, QuadKey, Url, Size) for the quadkeys; a quadkey listed under two locations (a border) gives both files."""
    import csv
    want = {str(int(k)) if k.isdigit() else k for k in keys} | set(keys)
    with open(index, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if str(r.get("QuadKey") or "").strip() in want]


def ms_buildings_read(paths: list[Path], bbox, out: Path) -> dict:
    """The footprints of the tiles' GeoJSON lines whose centre is in the box, with height and confidence where given, as GeoParquet at OUT."""
    import gzip
    import geopandas as gpd
    import shapely
    W, S, E, N = (float(v) for v in bbox)
    geoms, height, conf, read = [], [], [], 0
    for p in paths:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                read += 1
                try:
                    ft = json.loads(line)
                except ValueError:
                    continue
                g = shapely.geometry.shape(ft.get("geometry") or {}) if ft.get("geometry") else None
                if g is None or g.is_empty:
                    continue
                c = g.centroid
                if not (W <= c.x <= E and S <= c.y <= N):
                    continue
                pr = ft.get("properties") or {}
                geoms.append(g)
                height.append(pr.get("height") if pr.get("height") not in (None, -1, -1.0) else None)
                conf.append(pr.get("confidence") if pr.get("confidence") not in (None, -1, -1.0) else None)
    g = gpd.GeoDataFrame({"height": height, "confidence": conf}, geometry=geoms, crs="EPSG:4326")
    g["dataset"] = "Microsoft Global ML Building Footprints"
    out.parent.mkdir(parents=True, exist_ok=True)
    g.to_parquet(out)
    return {"path": str(out), "features": int(len(g)), "rows_read": int(read)}


# ------------------------------------------------------------------------------------------------------------------ the routes
def bbox_key(bbox) -> str:
    return hashlib.sha256(",".join(f"{float(v):.4f}" for v in bbox).encode()).hexdigest()[:10]


def countries_of(bbox) -> list[str]:
    import geo_locale as gl
    return [c.lower() for c in gl.countries_in(bbox)]


def route_of(entry: dict) -> str | None:
    r = (entry.get("delivery") or {}).get("route")
    return r if r in ROUTES else None


def download(entry: dict, *, variant: str | None = None, bbox=None, http=None, time_budget_s: float | None = CALL_BUDGET_S, refresh: bool = False,
             min_confidence: float = 0.0) -> dict:
    """One bounded call of an entry's route. -> {done, files: [...], path?, next?, notes} (a route that is not done says how to continue)."""
    d = entry.get("delivery") or {}
    route = route_of(entry)
    eid = entry["id"]
    if route is None:
        raise RouteError(f"{eid} has no fetch route (delivery.route)")
    t0 = time.monotonic()

    def left():
        return None if not time_budget_s else max(1.0, float(time_budget_s) - (time.monotonic() - t0))

    if route == "os-downloads":
        kind = "os"
        product = str(d["os_product"])
        read_it = f"ref_fetch.py read {eid} --bbox=W,S,E,N" + (" --layer NAME" if d.get("layers") else "")
        have = None if refresh else os_kept(product)
        if have is not None:                               # kept by an earlier fetch: nothing is asked of the API
            return {"id": eid, "done": True, "path": str(have), "cached": True, "size": have.stat().st_size, "read_it": read_it}
        info = os_download_info(product, str(d.get("os_format") or "GeoPackage"), str(d.get("os_area") or "GB"), http=http)
        dest = downloads_dir(kind) / info["fileName"]
        if refresh and dest.exists():
            dest.unlink()
        r = ranged_download(info["url"], dest, http=http, size=info.get("size"), md5=info.get("md5"), time_budget_s=left())
        if r["done"]:
            try:
                (dest.parent / f"{product}.json").write_text(json.dumps({"file": dest.name, "size": r.get("size"), "md5": info.get("md5")}),
                                                             encoding="utf-8")
            except OSError:
                pass
        return {"id": eid, **r, "file": info["fileName"], "url_host": "api.os.uk", "read_it": read_it}
    if route == "wof-country":
        ccs = [str(variant).lower()] if variant else (countries_of(bbox) if bbox else [])
        if not ccs:
            raise RouteError(f"{eid}: give the country (--variant gb, an ISO 3166 alpha-2 code) or a box (--bbox=W,S,E,N)")
        files, notes, pending = [], [], []
        for cc in ccs:
            if not CC_RE.match(cc):
                raise RouteError(f"'{cc}' is not a two-letter country code")
            db = downloads_dir("wof") / f"whosonfirst-data-admin-{cc}-latest.db"
            have = None if refresh else find_download("wof", db.name)
            if have is not None:
                files.append(str(have))
                continue
            if left() is not None and left() <= 1.0 and files:
                pending.append(cc)
                continue
            url = str(d.get("url_template") or WOF_URL).format(cc=cc)
            r = ranged_download(url, db.with_name(db.name + ".bz2"), http=http, time_budget_s=left())
            if not r["done"]:
                pending.append(cc)
                notes.append(f"{cc}: {r.get('next')}")
                continue
            import bz2
            tmp = db.with_name(db.name + ".unz")
            with bz2.open(r["path"], "rb") as src, open(tmp, "wb") as out_f:
                for blk in iter(lambda: src.read(1 << 22), b""):
                    out_f.write(blk)
            tmp.replace(db)
            Path(r["path"]).unlink(missing_ok=True)
            notes.append(f"{cc}: downloaded and decompressed once ({db.stat().st_size / 1e6:,.0f} MB)")
            files.append(str(db))
        res = {"id": eid, "done": not pending, "files": files, "countries": ccs, "notes": notes,
               "read_it": f"ref_fetch.py read {eid} --placetype locality --bbox=W,S,E,N"}
        if pending:
            res["next"] = f"run the same fetch again: it continues ({', '.join(pending)} still downloading)"
        if len(files) == 1:
            res["path"] = files[0]
        return res
    if route == "fcc-uls":                               # 5.25.2 (run 15, item 44.1): the FCC's weekly ULS complete file, then its locations in the box
        import fcc_uls
        name = str(d.get("uls_file") or "")
        if not fcc_uls.FILE_RE.match(name):
            raise RouteError(f"{eid}: delivery.uls_file '{name}' is not a ULS complete file name (l_micro, r_tower, ...)")
        dest = downloads_dir("fcc-uls") / f"{name}.zip"
        have = None if refresh else find_download("fcc-uls", dest.name)
        if have is None:
            if refresh and dest.exists():
                dest.unlink()
            r = ranged_download(fcc_uls.BASE + f"{name}.zip", dest, http=http, time_budget_s=left())
            if not r["done"]:
                return {"id": eid, **r, "file": dest.name, "url_host": fcc_uls.HOST}
            have = Path(r["path"])
        res = {"id": eid, "done": True, "path": str(have), "file": have.name, "size": have.stat().st_size,
               "read_it": f"ref_fetch.py read {eid} --bbox=W,S,E,N"}
        if bbox:
            window = tuple(float(v) for v in bbox)
            gdf, notes = (fcc_uls.towers(have, status=d.get("status"), bbox=window) if name == "r_tower"
                          else fcc_uls.locations(have, active=bool(d.get("active", True)), bbox=window))
            out = gc.outputs_dir() / "cache" / "library" / f"{eid}__{bbox_key(bbox)}.gpkg"
            out.parent.mkdir(parents=True, exist_ok=True)
            gdf.to_file(out, driver="GPKG")
            res.update({"path": str(out), "zip": str(have), "features": int(len(gdf)), "notes": list(notes or []),
                        "draw_it": f"source: {{type: file, path: {out}}} with provenance from {eid}"})
        return res
    if route == "ms-buildings-quadkey":                  # 5.25.14 (run 21, item 61): Microsoft's footprints by zoom-9 quadkey
        if not bbox:
            raise RouteError(f"{eid} is read for a box: give --bbox=W,S,E,N (the map's window)")
        index = downloads_dir("ms-buildings") / "dataset-links.csv"
        have = None if refresh else find_download("ms-buildings", index.name)
        if have is None:
            r = ranged_download(str(d.get("index_url") or MS_BUILDINGS_INDEX), index, http=http, time_budget_s=left())
            if not r["done"]:
                return {"id": eid, **r, "file": index.name, "next": "run the same fetch again: it continues (the tile index)"}
            have = index
        keys = quadkeys(bbox, int(d.get("quadkey_zoom") or 9))
        rows = ms_index_rows(have, keys)
        if not rows:
            raise RouteError(f"{eid}: Microsoft's index lists no footprint tile for this box (quadkeys {', '.join(keys[:6])}"
                             + (" ..." if len(keys) > 6 else "") + ")")
        paths, pending, notes = [], [], []
        for row in rows:
            name = f"{row['Location']}_{row['QuadKey']}.csv.gz".replace(" ", "")
            hv = None if refresh else find_download("ms-buildings", name)
            if hv is not None:
                paths.append(hv)
                continue
            if pending or (left() is not None and left() <= 1.0 and paths):
                pending.append(name)
                continue
            r = ranged_download(str(row["Url"]).strip(), downloads_dir("ms-buildings") / name, http=http, time_budget_s=left())
            if r["done"]:
                paths.append(Path(r["path"]))
            else:
                pending.append(name)
                notes.append(f"{name}: {r.get('next')}")
        res = {"id": eid, "quadkeys": keys, "tiles": [f"{r_['Location']}/{r_['QuadKey']}" for r_ in rows], "notes": notes, "done": not pending}
        if pending:
            res["next"] = f"run the same fetch again: it continues ({len(rows) - len(pending)} of {len(rows)} tile file(s) in)"
            return res
        out = gc.outputs_dir() / "cache" / "library" / f"{eid}__{bbox_key(bbox)}.parquet"
        rd = ms_buildings_read(paths, bbox, out)
        res.update({"path": rd["path"], "features": rd["features"], "rows_read": rd["rows_read"],
                    "draw_it": f"source: {{type: file, path: {out}}} with provenance from {eid}"})
        return res
    # open-buildings-s2
    if not bbox:
        raise RouteError(f"{eid} is read for a box: give --bbox=W,S,E,N (the map's window)")
    tokens = s2_cells(bbox, int(d.get("s2_level") or 4))
    tmpl = str(d.get("url_template") or OPEN_BUILDINGS_URL)
    paths, pending, notes = [], [], []
    for tk in tokens:
        name = f"{tk}_buildings.csv.gz"
        have = None if refresh else find_download("open-buildings", name)
        if have is not None:
            paths.append(have)
            continue
        if pending or (left() is not None and left() <= 1.0 and paths):
            pending.append(tk)
            continue
        r = ranged_download(tmpl.format(token=tk), downloads_dir("open-buildings") / name, http=http, time_budget_s=left())
        if r["done"]:
            paths.append(Path(r["path"]))
        else:
            pending.append(tk)
            notes.append(f"cell {tk}: {r.get('next')}")
    res = {"id": eid, "cells": tokens, "notes": notes, "done": not pending}
    if pending:
        res["next"] = f"run the same fetch again: it continues ({len(tokens) - len(pending)} of {len(tokens)} S2 cell file(s) in)"
        return res
    out = gc.outputs_dir() / "cache" / "library" / f"{eid}__{bbox_key(bbox)}.parquet"
    rd = open_buildings_read(paths, bbox, out, min_confidence=min_confidence)
    res.update({"path": rd["path"], "features": rd["features"], "rows_read": rd["rows_read"],
                "draw_it": f"source: {{type: file, path: {out}}} with provenance from {eid}"})
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("download", "s2"))
    ap.add_argument("id", nargs="?")
    ap.add_argument("--variant")
    ap.add_argument("--bbox")
    ap.add_argument("--time-budget-s", type=float, default=CALL_BUDGET_S)
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    bbox = [float(v) for v in a.bbox.split(",")] if a.bbox else None
    try:
        if a.cmd == "s2":
            if not bbox:
                print("s2 needs --bbox=W,S,E,N", file=sys.stderr)
                return gc.EXIT_USAGE
            print(json.dumps({"level": 4, "cells": s2_cells(bbox)}, indent=2))
            return gc.EXIT_OK
        import ref_fetch as rf
        e = rf.find_entry(a.id)
        print(json.dumps(download(e, variant=a.variant, bbox=bbox, time_budget_s=a.time_budget_s, refresh=a.refresh), indent=2, default=str))
        return gc.EXIT_OK
    except RouteError as ex:
        print(f"fetch_routes: {ex}" + (f" ({ex.rule})" if ex.rule else ""), file=sys.stderr)
        return ex.code


if __name__ == "__main__":
    sys.exit(main())
