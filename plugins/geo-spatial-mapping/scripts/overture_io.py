#!/usr/bin/env python3
"""overture_io: read one window of an Overture Maps GeoParquet theme by HTTPS range requests (1.5.0, R3-GND).

    overture_io.py files --release 2026-10-21.0 --type land          the release's files for a type (an S3 listing, read-only)
    overture_io.py read  --release R --type water --bbox=W,S,E,N --out F.parquet [--cap-mb 300]
    overture_io.py read  --release R --theme buildings --type building --bbox=W,S,E,N --out F.parquet     1.16.0: buildings (height, floors, name)
    overture_io.py read  --release R --theme transportation --type segment ...  |  --theme base --type infrastructure (piers, bridges)

Rules (spec R3-GND):
- Every byte goes through SafeHTTP (`ogc_http.SafeHTTP.get` with a `Range` header): public-address checks, the capped response, the audit. No
  DuckDB httpfs and no S3FileSystem.
- The host is the Overture bucket's HTTPS endpoint (BUCKET_HOST) and the path is `release/<pinned release>/theme=<theme>/type=<type>/`; any other
  host or path is refused before a request is sent.
- A `pyarrow` file object makes byte-range GETs; each file's footer is read once and kept (`_footers/` in the cache), so a later window reads only
  the row groups whose `bbox` column statistics meet it.
- The bytes read for a window are capped (`cap_bytes`, default 300 MB): over it the read stops with CapExceeded (MAP-GND-003) and nothing is kept.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import geom as gk

BUCKET_HOST = "overturemaps-us-west-2.s3.us-west-2.amazonaws.com"
BASE_URL = f"https://{BUCKET_HOST}/"
DEFAULT_CAP = 300_000_000
BLOCK = 1 << 20                     # read-ahead within one range request
RELEASE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.\d+$")
TYPES = {"base": ("land", "water", "land_cover", "bathymetry", "infrastructure"), "divisions": ("division_area", "division", "division_boundary"),
         "buildings": ("building", "building_part"), "transportation": ("segment", "connector"),
         "places": ("place",), "addresses": ("address",)}          # 5.4.0 (open data portals P4.1): places, addresses, divisions, boundaries, connectors
COLUMNS = ["id", "subtype", "class", "bbox", "geometry"]
# 1.16.0: the columns a type is read with beyond COLUMNS; `names` comes back as `name` (its primary name). a test map read
# buildings, roads and piers through DuckDB on S3 (proxy-injected AWS keys broke it) with a "bbox inside the window" filter that dropped the long
# segments crossing its edge; this reader is anonymous HTTPS and keeps every feature whose bbox meets the window.
# 5.22.0 (run day 6, item 19): `sources` (the dataset each feature came from: OpenStreetMap, Microsoft ML Buildings, Google Open Buildings,
# Esri Community Maps ...) is read for the types a person picks features of by origin; it comes back as `dataset` and `sources`
TYPE_COLUMNS = {"building": ["names", "height", "min_height", "num_floors", "min_floor", "roof_shape", "has_parts", "sources"],
                "building_part": ["names", "height", "min_height", "num_floors", "min_floor", "building_id", "sources"],
                "segment": ["names", "subtype", "class", "sources"], "infrastructure": ["names", "height", "sources"], "water": ["names"], "land": ["names"],
                # 5.4.0: a place comes back with name, category (its taxonomy's primary), brand, address, locality, region, country, postcode and website;
                # e-mail addresses, telephone numbers and social accounts are not read
                "place": ["names", "basic_category", "taxonomy", "confidence", "operating_status", "brand", "addresses", "websites", "sources"],
                "address": ["country", "postcode", "postal_city", "street", "number", "unit"],
                "division": ["names", "country", "region", "admin_level", "population", "wikidata", "parent_division_id"],
                "division_boundary": ["country", "region", "admin_level", "is_land", "is_territorial", "is_disputed"],
                "division_area": ["names", "country", "region", "admin_level", "division_id", "is_land", "is_territorial"],
                "connector": []}


class CapExceeded(Exception):
    """The window needs more bytes than the cap allows (MAP-GND-003)."""


class TimeUp(Exception):
    """5.22.0 (run day 7, item 21; run day 8, items 22, 24): the call's time is spent before the next file is read. What was read is kept
    (read_window's checkpoint folder), so the next call continues from there."""

    def __init__(self, message: str, done: int = 0, total: int = 0, nbytes: int = 0, index_bytes: int = 0):
        super().__init__(message)
        self.done, self.total = done, total
        # 5.23.1 (live check of 5.23.0, the run day 7/8 Overture prepare): the bytes this call read before its time ran out (rows kept, and the
        # files' footers), so the call says what it read; a first call over a small English town said "0.0 MB this call" after reading 30 MB.
        self.bytes, self.index_bytes = int(nbytes), int(index_bytes)


class Refused(Exception):
    pass


def _check(release: str, theme: str, typ: str) -> str:
    if not RELEASE_RE.match(str(release)):
        raise Refused(f"'{release}' is not an Overture release name (YYYY-MM-DD.N)")
    if typ not in TYPES.get(theme, ()):
        raise Refused(f"theme={theme}/type={typ} is not a type the plugin reads")
    return f"release/{release}/theme={theme}/type={typ}/"


def _url_ok(url: str, prefix: str, host: str = BUCKET_HOST) -> None:
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or (u.hostname or "").lower() != host or u.port not in (None, 443):
        raise Refused(f"this reader reads only https://{host}/")
    path = urllib.parse.unquote(u.path.lstrip("/"))
    if path and not path.startswith(prefix):
        raise Refused(f"this reader reads only {prefix}")


def _http(http=None):
    if http is not None:
        return http
    import ogc_http
    return ogc_http.SafeHTTP(limits={"timeout_s": 60, "max_bytes": 200_000_000})


_BUDGET_LOCK = threading.Lock()
FOOTER_THREADS = 6            # 4.2.0: a type's file footers are read side by side, once, then kept
FILE_BBOX_INDEX = "{typ}.bbox.json"


def file_bbox(md) -> list | None:
    """The box that holds every row group of a file, from its footer's bbox statistics; None when a group has none."""
    cols = _bbox_cols(md)
    if cols is None or not md.num_row_groups:
        return None
    lo_x = lo_y = float("inf")
    hi_x = hi_y = float("-inf")
    for i in range(md.num_row_groups):
        rg = md.row_group(i)
        st = {k: rg.column(c).statistics for k, c in cols.items()}
        if any(s is None or not s.has_min_max for s in st.values()):
            return None
        lo_x, hi_x = min(lo_x, st["xmin"].min), max(hi_x, st["xmax"].max)
        lo_y, hi_y = min(lo_y, st["ymin"].min), max(hi_y, st["ymax"].max)
    return [float(lo_x), float(lo_y), float(hi_x), float(hi_y)]


def _index_read(footer_dir: Path | None, typ: str) -> dict:
    if footer_dir is None:
        return {}
    try:
        return json.loads((footer_dir / FILE_BBOX_INDEX.format(typ=typ)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _index_write(footer_dir: Path | None, typ: str, index: dict) -> None:
    if footer_dir is None:
        return
    try:
        footer_dir.mkdir(parents=True, exist_ok=True)
        (footer_dir / FILE_BBOX_INDEX.format(typ=typ)).write_text(json.dumps(index), encoding="utf-8")
    except OSError:
        pass


INDEX_CAP = 4_000_000_000                                   # 5.11.0: the footers of one type, read once (a guard, not a budget)


class Budget:
    def __init__(self, cap: int):
        self.cap, self.used, self.requests = int(cap), 0, 0

    def take(self, n: int) -> None:
        with _BUDGET_LOCK:                                   # 4.2.0: footers are read by several threads
            self.used += n
            self.requests += 1
        if self.used > self.cap:
            raise CapExceeded(f"the window needs more than {self.cap / 1e6:,.0f} MB of this source's data (read {self.used / 1e6:,.1f} MB so far)")


class RangeFile(io.RawIOBase):
    """A read-only, seekable file over HTTPS range GETs, for pyarrow. Each request reads at least BLOCK bytes ahead."""

    def __init__(self, http, url: str, size: int, budget: Budget, prefix: str, host: str = BUCKET_HOST):
        _url_ok(url, prefix, host)                              # 5.4.0: `host` lets the generic GeoParquet reader (window_read.py) use this file object
        self.http, self.url, self.size, self.budget, self.pos = http, url, int(size), budget, 0
        self._buf_start, self._buf = 0, b""

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _fetch(self, a: int, b: int) -> bytes:
        import ogc_http as oh
        for attempt in range(3):          # 5.14.0: a range cut off mid-read (RemoteProtocolError) is asked again, twice
            try:
                r = self.http.get(self.url, headers={"Range": f"bytes={a}-{b - 1}", "Accept-Encoding": "identity"}, max_bytes=b - a + 1024)
                break
            except oh.ServiceError as ex:
                if attempt == 2 or getattr(ex, "rule", None) != "MAP-SVC-010":
                    raise
                time.sleep(1.0 + attempt)
        if r.status not in (200, 206):
            raise OSError(f"HTTP {r.status} for a range of {self.url.rsplit('/', 1)[-1]}")
        data = r.content if r.status == 206 else r.content[a:b]
        self.budget.take(len(data))
        return data

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = max(0, min(n, self.size - self.pos))
        if n == 0:
            return b""
        a, b = self.pos, self.pos + n
        if not (self._buf_start <= a and b <= self._buf_start + len(self._buf)):
            end = min(self.size, max(b, a + BLOCK))
            self._buf_start, self._buf = a, self._fetch(a, end)
        out = self._buf[a - self._buf_start:b - self._buf_start]
        self.pos += len(out)
        return out

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


def list_files(release: str, typ: str, *, theme: str = "base", http=None) -> list[dict]:
    """[{key, size}] of a release's files for a type, from the bucket's own S3 listing (ListObjectsV2, a read-only GET)."""
    prefix = _check(release, theme, typ)
    h = _http(http)
    out, token = [], None
    while True:
        params = {"list-type": "2", "prefix": prefix}
        if token:
            params["continuation-token"] = token
        r = h.get(BASE_URL, params=params, max_bytes=5_000_000)
        if r.status != 200:
            raise OSError(f"the Overture listing answered HTTP {r.status}")
        s = r.content.decode("utf-8", "replace")
        for blk in re.findall(r"<Contents>(.*?)</Contents>", s, re.S):
            k = re.search(r"<Key>([^<]*)</Key>", blk)
            z = re.search(r"<Size>(\d+)</Size>", blk)
            if k and z and k.group(1).endswith(".parquet") and k.group(1).startswith(prefix):
                out.append({"key": k.group(1), "size": int(z.group(1))})
        m = re.search(r"<NextContinuationToken>([^<]*)</NextContinuationToken>", s)
        if re.search(r"<IsTruncated>true</IsTruncated>", s) and m:
            token = m.group(1)
            continue
        return out


def releases(*, http=None) -> list[str]:
    """The releases the bucket holds now (release/<name>/ prefixes), newest last."""
    r = _http(http).get(BASE_URL, params={"list-type": "2", "prefix": "release/", "delimiter": "/"}, max_bytes=2_000_000)
    if r.status != 200:
        return []
    s = r.content.decode("utf-8", "replace")
    return sorted(m for m in re.findall(r"<Prefix>release/([^<]+)/</Prefix>", s) if RELEASE_RE.match(m))


def _no_files(release: str, theme: str, typ: str, h) -> Refused:
    """5.23.1 (live check of 5.23.0): a release Overture has taken down lists no files, and the window was read as empty ground (a tile of
    no land and no water, kept as done). Say so, with the releases the bucket holds now."""
    try:
        have = releases(http=h)
    except Exception:  # noqa: BLE001 - the message is then said without the list
        have = []
    return Refused(f"the Overture bucket lists no {theme}/{typ} files for release {release}: Overture keeps only its latest releases, so this one "
                   "has most likely been taken down" + (f"; the bucket holds {', '.join(have)}" if have else "")
                   + ". The library entry ref.context.world.ground.overture (delivery.release) names the release read; nothing was kept")


def _bbox_cols(md) -> dict | None:
    names = [md.schema.column(i).path for i in range(md.num_columns)]
    want = {k: f"bbox.{k}" for k in ("xmin", "xmax", "ymin", "ymax")}
    if not all(v in names for v in want.values()):
        return None
    return {k: names.index(v) for k, v in want.items()}


def row_groups_in(md, bbox) -> list[int]:
    """The row groups whose bbox statistics meet the window (all of them when the file has no statistics)."""
    cols = _bbox_cols(md)
    W, S, E, N = bbox
    if cols is None:
        return list(range(md.num_row_groups))
    out = []
    for i in range(md.num_row_groups):
        rg = md.row_group(i)
        st = {k: rg.column(c).statistics for k, c in cols.items()}
        if any(s is None or not s.has_min_max for s in st.values()):
            out.append(i)
            continue
        if st["xmin"].min <= E and st["xmax"].max >= W and st["ymin"].min <= N and st["ymax"].max >= S:
            out.append(i)
    return out


def read_window(release: str, typ: str, bbox, *, theme: str = "base", http=None, cap_bytes: int = DEFAULT_CAP, footer_dir: Path | None = None,
                columns=None, files: list[dict] | None = None, deadline: float | None = None, checkpoint: Path | None = None, keep=None,
                plan_only: bool = False):
    """The features of one type whose bbox meets the window, as a GeoDataFrame (EPSG:4326), and what the read cost.
    -> (gdf, {files, row_groups, bytes, requests}).
    5.22.0 (run day 7, item 21; run day 8, items 22, 24): `checkpoint` is a folder where each file's rows for this window are kept as they
    arrive (<file>.parquet), so a read cut off by the call's time limit or the cap continues at the next file; `deadline` (time.monotonic())
    stops the read with TimeUp before a file is started after it.
    Without a checkpoint the footers say what the window needs before any row is read: over the cap it is refused with that number, and
    `plan_only` returns it. The rows are then read one row group at a time, and `keep` (GeoDataFrame -> GeoDataFrame, the read's own
    condition) is applied to each, so a country of millions of rows holds only what is kept in memory."""
    import geopandas as gpd
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    import shapely
    prefix = _check(release, theme, typ)
    h = _http(http)
    budget = Budget(cap_bytes)
    # 5.11.0: the files' footers are the index of the type, read once and kept; they are counted on their own budget,
    # so a first read of a window is not refused for the index a second read would not need
    index_budget = Budget(INDEX_CAP)
    if files is None:
        files = list_files(release, typ, theme=theme, http=h)
        if not files:
            raise _no_files(release, theme, typ, h)
    W, S, E, N = (float(v) for v in bbox)
    n_rg = n_files = 0
    # 4.2.0 (most of it opening every file of the type one after another to read its footer).
    # 1. A file whose box, kept from an earlier read (`<type>.bbox.json` beside the footers), misses the window is not opened at all.
    # 2. The footers still to read are fetched by FOOTER_THREADS threads, each with its own connection, and kept, so they are read once.
    index = _index_read(footer_dir, typ)
    known = len(index)

    def cache_of(f):
        return (footer_dir / f"{typ}-{Path(f['key']).name}.meta") if footer_dir else None      # by type: file names can repeat across types

    def misses(f) -> bool:
        b = index.get(Path(f["key"]).name)
        return bool(b) and not (b[0] <= E and b[2] >= W and b[1] <= N and b[3] >= S)

    todo = [f for f in files if not misses(f)]
    skipped_by_index = len(files) - len(todo)

    def footer(f, hh):
        cached = cache_of(f)
        if cached is not None and cached.exists():
            try:
                return pq.read_metadata(cached)
            except Exception:  # noqa: BLE001 - a damaged footer copy is read again
                pass
        pf_ = pq.ParquetFile(pa.PythonFile(RangeFile(hh, BASE_URL + f["key"], f["size"], index_budget, prefix), mode="r"))
        if cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            pf_.metadata.write_metadata_file(str(cached))
        return pf_.metadata

    need = [f for f in todo if not (cache_of(f) is not None and cache_of(f).exists())]
    metas: dict = {}
    if http is None and len(need) > 2:                     # the plugin's own connections: one per thread (a caller's http is used in order)
        import concurrent.futures as cf
        local = threading.local()

        def one(f):
            if deadline is not None and time.monotonic() > deadline:      # 5.22.0: a footer not started in time is read by the next call
                return f["key"], None
            if not hasattr(local, "h"):
                local.h = _http(None)
            return f["key"], footer(f, local.h)
        with cf.ThreadPoolExecutor(max_workers=FOOTER_THREADS) as ex:
            for key, md_ in ex.map(one, need):
                if md_ is not None:
                    metas[key] = md_
        if len(metas) < len(need):
            if len(index) != known:
                _index_write(footer_dir, typ, index)
            raise TimeUp(f"the call's time ran out while reading the {typ} files' footers ({len(metas)} of {len(need)} read and kept)",
                         len(metas), len(need), budget.used, index_budget.used)
    ck_done = 0
    whole = {"rows": 0, "bytes": 0, "files": 0, "row_groups": 0}
    if checkpoint is None and deadline is None:
        for f in todo:
            md = metas[f["key"]] = metas.get(f["key"]) or footer(f, h)
            fc = forecast(md, row_groups_in(md, (W, S, E, N)), columns or (COLUMNS + TYPE_COLUMNS.get(typ, [])))
            whole = {k: whole[k] + fc[k] for k in whole}
        if plan_only:
            _index_write(footer_dir, typ, {**index, **{Path(k).name: b for k, m in metas.items() if (b := file_bbox(m))}})
            return None, {**whole, "row_group_bytes": whole["bytes"], "requests": index_budget.requests, "index_bytes": index_budget.used, "cap_bytes": budget.cap}
        over_cap(whole, budget.cap)
    parts: list = []

    def add(t) -> None:
        """A table's rows, flattened and held to the read's own condition."""
        if not t.num_rows:
            return
        g = gpd.GeoDataFrame(flat_columns(t), geometry=shapely.from_wkb(t.column("geometry").to_numpy(zero_copy_only=False)), crs="EPSG:4326")
        g = keep(g) if keep is not None else g
        if len(g):
            parts.append(g)

    for f in todo:
        url = BASE_URL + f["key"]
        name = Path(f["key"]).name
        ck = (checkpoint / f"{name}.parquet") if checkpoint is not None else None
        if ck is not None and ck.is_file():                      # 5.22.0: this file's rows were read by an earlier call
            try:
                t = pq.read_table(ck)
                ck_done += 1
            except Exception:  # noqa: BLE001 - a damaged copy is read again
                pass
            else:
                add(t)
                continue
        if deadline is not None and time.monotonic() > deadline:
            if len(index) != known:
                _index_write(footer_dir, typ, index)
            raise TimeUp(f"the call's time ran out after {ck_done + n_files} of {len(todo)} {typ} file(s); what was read is kept",
                         ck_done + n_files, len(todo), budget.used, index_budget.used)
        md = metas.get(f["key"]) or footer(f, h)
        if name not in index:
            fb = file_bbox(md)
            if fb:
                index[name] = fb
        rgs = row_groups_in(md, (W, S, E, N))
        if not rgs:
            if ck is not None:
                _keep(ck, None)
            continue
        src = RangeFile(h, url, f["size"], budget, prefix)
        pf = pq.ParquetFile(pa.PythonFile(src, mode="r"), metadata=md)
        n_files += 1
        n_rg += len(rgs)
        names = pf.schema_arrow.names
        cols = [c for c in (columns or (COLUMNS + TYPE_COLUMNS.get(typ, []))) if c in names]
        for some in ([rgs] if ck is not None else [[i] for i in rgs]):      # a kept file is kept whole
            t = in_box(pf.read_row_groups(some, columns=cols), (W, S, E, N))
            if ck is not None:
                _keep(ck, t)
            add(t)
    if len(index) != known:
        _index_write(footer_dir, typ, index)
    cost = {"files": n_files, "row_groups": n_rg, "bytes": budget.used, "requests": budget.requests + index_budget.requests,
            "index_bytes": index_budget.used, "files_of_type": len(files), "files_skipped_by_index": skipped_by_index, "footers_read": len(need)}
    if not parts:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326"), cost
    return (parts[0] if len(parts) == 1 else gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:4326")).reset_index(drop=True), cost


def forecast(md, rgs: list[int], columns) -> dict:
    """{rows, bytes, files, row_groups} the named row groups hold: their rows, and what their wanted columns weigh as they are sent."""
    want = {str(c) for c in columns}
    rows = size = 0
    for i in rgs:
        rg = md.row_group(i)
        rows += rg.num_rows
        size += sum(rg.column(j).total_compressed_size for j in range(rg.num_columns) if not want or rg.column(j).path_in_schema.split(".")[0] in want)
    return {"rows": int(rows), "bytes": int(size), "files": int(bool(rgs)), "row_groups": len(rgs)}


def over_cap(whole: dict, cap: int) -> None:
    """The refusal of a read over its cap, before anything is read, with the cap that would do."""
    if whole["bytes"] > cap:
        need = whole["bytes"] * 1.05 / 1e6
        raise CapExceeded(f"the window needs about {whole['bytes'] / 1e6:,.0f} MB of this source's data ({whole['rows']:,} rows in {whole['files']} file(s)), more than the "
                          f"{cap / 1e6:,.0f} MB it may read; nothing was read. A cap of {int(need) + 1} MB reads it all")


def in_box(t, bbox):
    """The rows of a table whose `bbox` meets the window."""
    import pyarrow.compute as pc
    if "bbox" not in t.column_names:
        return t
    W, S, E, N = bbox
    bb = t.column("bbox")
    return t.filter(pc.and_(pc.and_(pc.less_equal(pc.struct_field(bb, "xmin"), E), pc.greater_equal(pc.struct_field(bb, "xmax"), W)),
                            pc.and_(pc.less_equal(pc.struct_field(bb, "ymin"), N), pc.greater_equal(pc.struct_field(bb, "ymax"), S))))


def _keep(path: Path, table) -> None:
    """5.22.0: one file's rows for a window, kept whole or not at all (an empty table when the file had none)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    # 5.25.16 (run 23): two builds of one place share this folder: each writes its own part, and when the other finished first and cleared the
    # folder, the file is no longer wanted (a build stopped with "No such file or directory")
    tmp = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table if table is not None else pa.table({"_none": pa.array([], type=pa.int8())}), tmp)
        tmp.replace(path)
    except FileNotFoundError:
        pass


def first_dataset(sources) -> tuple[str | None, str | None]:
    """5.22.0 (run day 6, item 19): (the dataset of a feature's whole geometry, every dataset named once) from Overture's `sources` list.
    The geometry's source is the one whose `property` is empty (or names the geometry); else the first."""
    if not sources:
        return None, None
    rows = [s for s in sources if isinstance(s, dict)]
    if not rows:
        return None, None
    geo = next((s for s in rows if str(s.get("property") or "") in ("", "/geometry")), rows[0])
    names = list(dict.fromkeys(str(s.get("dataset")) for s in rows if s.get("dataset")))
    return (str(geo.get("dataset")) if geo.get("dataset") else None), (";".join(names) or None)


def flat_columns(t) -> dict:
    """A table's columns as plain values: the nested ones Overture uses are read down to the one value a map needs. `names` gives `name` (its
    primary name, 1.16.0); 5.4.0: `taxonomy` gives `category`, `brand` its name, the first of `addresses` gives address, locality, region,
    country and postcode, the first of `websites` gives `website`. A nested column this does not know is left out."""
    import pyarrow as pa
    import pyarrow.compute as pc
    names = set(t.column_names)
    data: dict = {}

    def field(col: str, *path):
        a = t.column(col)
        try:
            for part in path:
                a = pc.struct_field(a, part)
            return a.to_pylist()
        except (pa.ArrowInvalid, KeyError, pa.ArrowNotImplementedError):
            return [None] * t.num_rows

    for c in t.column_names:
        if c in ("geometry", "bbox"):
            continue
        typ = t.schema.field(c).type
        if c == "names":
            data["name"] = field("names", "primary")
        elif c == "taxonomy":
            cat = field("taxonomy", "primary")
            basic = t.column("basic_category").to_pylist() if "basic_category" in names else [None] * t.num_rows
            data["category"] = [a or b for a, b in zip(cat, basic)]
        elif c == "basic_category":
            if "taxonomy" not in names:
                data["category"] = t.column(c).to_pylist()
        elif c == "brand":
            data["brand"] = field("brand", "names", "primary")
        elif c == "addresses":
            first = [(x[0] if x else None) for x in t.column(c).to_pylist()]
            for out, key in (("address", "freeform"), ("locality", "locality"), ("region", "region"), ("country", "country"), ("postcode", "postcode")):
                if out not in data:
                    data[out] = [(a or {}).get(key) if isinstance(a, dict) else None for a in first]
        elif c == "websites":
            data["website"] = [(x[0] if x else None) for x in t.column(c).to_pylist()]
        elif c == "sources":                                 # 5.22.0 (run day 6, item 19): Google's footprints inside Overture can be picked out
            pairs = [first_dataset(x) for x in t.column(c).to_pylist()]
            data["dataset"] = [a for a, _ in pairs]
            data["sources"] = [b for _, b in pairs]
        elif pa.types.is_nested(typ):
            continue
        else:
            data[c] = t.column(c).to_pylist()
    return data


# ------------------------------------------------------------------------------------------------ detailed ground: one z8 quadkey tile a variant
GROUND_PROVIDER = "global-overture"
TILE_ZOOM = 8
LAND_CLASSES = {"land", "island", "islet"}
WATER_SUBTYPES = {"lake", "pond", "reservoir", "river", "canal", "water", "lagoon"}
WATER_CLASS_SKIP = {"swimming_pool", "reflecting_pool", "fountain", "wastewater"}
QK_RE = re.compile(r"^[0-3]{1,12}$")


def tile_of(lon: float, lat: float, z: int = TILE_ZOOM) -> tuple[int, int]:
    import math
    n = 2 ** z
    lat = gk.clamp_lat(lat)
    x = int((float(lon) + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def quadkey(x: int, y: int, z: int = TILE_ZOOM) -> str:
    out = []
    for i in range(z, 0, -1):
        m = 1 << (i - 1)
        out.append(str((1 if x & m else 0) + (2 if y & m else 0)))
    return "".join(out)


def qk_tile(qk: str) -> tuple[int, int, int]:
    x = y = 0
    for i, c in enumerate(qk):
        m = 1 << (len(qk) - i - 1)
        d = int(c)
        x |= m if d & 1 else 0
        y |= m if d & 2 else 0
    return x, y, len(qk)


def qk_bounds(qk: str) -> tuple[float, float, float, float]:
    import math
    x, y, z = qk_tile(qk)
    n = 2 ** z
    lat = lambda yy: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))  # noqa: E731
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


def tiles_for(bbox, z: int = TILE_ZOOM) -> list[str]:
    W, S, E, N = (float(v) for v in bbox)
    x0, y0 = tile_of(W, N, z)
    x1, y1 = tile_of(E, S, z)
    return [quadkey(x, y, z) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def ground_dir(release: str) -> Path:
    """5.22.0 (run day 8, items 22, 24): the ground tiles are written to the cache every job shares (gmap_common.shared_cache_root: the
    person's own folder, or the connected folder in a Cowork VM), keyed by release and z8 quadkey, so three jobs on one place read the
    60-90 MB once. Tiles an earlier release kept in a job's own folder are still found (find_tile reads cache_roots)."""
    if not RELEASE_RE.match(str(release)):
        raise Refused(f"'{release}' is not an Overture release name (YYYY-MM-DD.N)")
    return gc.shared_cache_root() / "cache" / "ground" / GROUND_PROVIDER / str(release)


def partial_dir(release: str, qk: str, typ: str) -> Path:
    """5.22.0: where one tile's rows are kept file by file while it is read over several calls."""
    return ground_dir(release) / "_partial" / str(qk) / typ


def footers_dir(release: str) -> Path:
    """5.21.5 (run day 5 TODO, item 14): the files' footers kept by an earlier read, wherever it ran (gmap_common.cache_roots: the project's
    folder above the job among them), so a new job folder does not read 82 footers again (2 to 3 minutes, two silent 170 s timeouts); the
    write folder's own when none is kept."""
    own = ground_dir(release) / "_footers"
    if own.is_dir() and any(own.iterdir()):
        return own
    for root in gc.cache_roots():
        p = root / "cache" / "ground" / GROUND_PROVIDER / str(release) / "_footers"
        try:
            if p.is_dir() and any(p.iterdir()):
                return p
        except OSError:
            continue
    return own


def tile_path(release: str, qk: str) -> Path:
    return ground_dir(release) / f"{qk}.parquet"


def find_tile(release: str, qk: str) -> Path | None:
    """1.14.0: a cached ground tile wherever a prepare left it (gmap_common.cache_roots), or None. Writing stays in tile_path()."""
    p = tile_path(release, qk)
    if p.is_file():
        return p
    return gc.find_cached("cache", "ground", GROUND_PROVIDER, str(release), f"{qk}.parquet")


def ground_features(land, water):
    """The land (polygons of class land, island, islet) and water areas (polygons, no pools or the sea) of a read, as one frame with `kind`."""
    import geopandas as gpd
    import pandas as pd
    import shapely
    parts = []
    if land is not None and len(land):
        sub = land["subtype"] if "subtype" in land.columns else pd.Series(["land"] * len(land), index=land.index)
        cls = land["class"] if "class" in land.columns else pd.Series(["land"] * len(land), index=land.index)
        m = (sub == "land") & cls.isin(LAND_CLASSES) & land.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
        parts.append(gpd.GeoDataFrame({"kind": "land", "class": cls[m].values}, geometry=land.geometry[m].values, crs="EPSG:4326"))
    if water is not None and len(water):
        sub = water["subtype"] if "subtype" in water.columns else pd.Series(["water"] * len(water), index=water.index)
        cls = water["class"] if "class" in water.columns else pd.Series(["water"] * len(water), index=water.index)
        m = sub.isin(WATER_SUBTYPES) & ~cls.isin(WATER_CLASS_SKIP) & water.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
        called = water["name"][m].values if "name" in water.columns else None             # so a map can name its largest water (display.names)
        parts.append(gpd.GeoDataFrame({"kind": "water", "class": cls[m].values, "name": called}, geometry=water.geometry[m].values, crs="EPSG:4326"))
    parts = [p for p in parts if len(p)]
    if not parts:
        return gpd.GeoDataFrame({"kind": [], "class": []}, geometry=[], crs="EPSG:4326")
    g = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs="EPSG:4326")
    g["geometry"] = shapely.make_valid(g.geometry.values)
    return g[~g.geometry.is_empty]


def fetch_tile(qk: str, release: str, *, http=None, refresh: bool = False, cap_bytes: int = DEFAULT_CAP, files: dict | None = None,
               deadline: float | None = None) -> dict:
    """Read one z8 tile's land and water into the ground cache. -> {quadkey, path, cached, bytes, features}.
    5.22.0 (run day 7, item 21; run day 8, items 22, 24): the rows of each file are kept as they arrive (partial_dir), so a tile cut off by
    the call's time (TimeUp, `deadline`) or by the cap (CapExceeded) continues where it stopped on the next call; the tile itself is still
    written whole or not at all, and its partial rows are removed once it is."""
    import datetime as dt
    import shutil

    import shapely
    if not QK_RE.match(str(qk)) or len(qk) != TILE_ZOOM:
        raise Refused(f"'{qk}' is not a zoom-{TILE_ZOOM} quadkey (eight digits 0 to 3)")
    out = tile_path(release, qk)
    if out.exists() and not refresh:
        return {"quadkey": qk, "path": str(out), "cached": True}
    h = _http(http)
    bb = qk_bounds(qk)
    foot = footers_dir(release)
    used = idx = 0
    reads = {}
    for typ in ("land", "water"):
        fl = (files or {}).get(typ)
        if refresh:
            shutil.rmtree(partial_dir(release, qk, typ), ignore_errors=True)
        try:
            g, cost = read_window(release, typ, bb, http=h, cap_bytes=max(1, cap_bytes - used), footer_dir=foot, files=fl, deadline=deadline,
                                  checkpoint=partial_dir(release, qk, typ))
        except TimeUp as ex:                       # 5.23.1 (live check): the land read before the water's time ran out is counted too
            ex.bytes += used
            ex.index_bytes += idx
            raise
        used += cost["bytes"]
        idx += int(cost.get("index_bytes") or 0)
        reads[typ] = (g, cost)
    g = ground_features(reads["land"][0], reads["water"][0])
    if len(g):
        g["geometry"] = shapely.make_valid(shapely.clip_by_rect(g.geometry.values, *bb))
        g = g[~g.geometry.is_empty & g.geometry.geom_type.isin(["Polygon", "MultiPolygon", "GeometryCollection"])]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{os.getpid()}.part")
    g.to_parquet(tmp)
    rec = {"provider": GROUND_PROVIDER, "release": release, "quadkey": qk, "bounds": [round(v, 6) for v in bb], "bytes_read": used,
           "land": int((g["kind"] == "land").sum()) if len(g) else 0, "water": int((g["kind"] == "water").sum()) if len(g) else 0,
           "read": {k: v[1] for k, v in reads.items()}, "read_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    tmp.replace(out)
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    shutil.rmtree(ground_dir(release) / "_partial" / str(qk), ignore_errors=True)
    return {"quadkey": qk, "path": str(out), "cached": False, "bytes": used, "index_bytes": idx, "features": len(g)}


def from_library(entry: dict, params: dict, *, refresh: bool = False, http=None, store=None) -> dict:
    """ref_fetch's hook (`delivery.tool: overture_io`): the variant is one z8 quadkey; the release is the entry's pinned one."""
    qk = str((params or {}).get("state") or (params or {}).get("quadkey") or "")
    release = str((entry.get("delivery") or {}).get("release") or "")
    cap = int(float((entry.get("delivery") or {}).get("cap_mb", DEFAULT_CAP / 1e6)) * 1e6)
    r = fetch_tile(qk, release, http=http, refresh=refresh, cap_bytes=cap)
    return {"id": entry["id"], "rev": entry.get("rev"), "variant": qk, "release": release, **r}


OUT_FORMATS = {".parquet": "parquet", ".geoparquet": "parquet", ".gpkg": "GPKG", ".geojson": "GeoJSON", ".fgb": "FlatGeobuf"}


def write_out(g, out) -> str:
    """5.11.0: the file is written in the format its name says (a .gpkg had been GeoParquet under that name, and every
    reader that trusted the name failed). Any other extension is refused before anything is written."""
    p = Path(out)
    fmt = OUT_FORMATS.get(p.suffix.lower())
    if fmt is None:
        raise Refused(f"--out {p.name}: write .parquet, .gpkg, .geojson or .fgb")
    if fmt == "parquet":
        g.to_parquet(p)
    else:
        g.to_file(p, driver=fmt, **({"layer": p.stem} if fmt == "GPKG" else {}))
    return fmt


def write_source_record(out, release: str, theme: str, typ: str, bbox: str | None) -> Path:
    """5.25.11 (run 18, item 53 issue 12): the release a file was read from, beside it (`<file>.source.json`): the map's source line named
    the library entry's pinned release (2026-10-21.0) for buildings read from 2026-11-18.0. map_plan.layer_provenance reads it."""
    import datetime as dt
    p = Path(str(out))
    rec = {"tool": "overture_io", "release": str(release), "vintage": str(release), "theme": theme, "type": typ, "bbox": bbox,
           "read_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    side = p.with_name(p.name + ".source.json")
    side.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return side


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("files", "read"))
    ap.add_argument("--release", required=True)
    ap.add_argument("--type", required=True)
    ap.add_argument("--theme", default="base")
    ap.add_argument("--bbox")
    ap.add_argument("--out")
    ap.add_argument("--cap-mb", type=float, default=DEFAULT_CAP / 1e6)
    ap.add_argument("--no-cache", action="store_true", help="4.2.0: do not keep the files' footers and boxes")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "files":
            print(json.dumps(list_files(a.release, a.type, theme=a.theme), indent=2))
            return gc.EXIT_OK
        # 4.2.0: the footers and each file's box are kept beside the ground cache, so the second window of a type opens only the files it needs
        if a.out and Path(a.out).suffix.lower() not in OUT_FORMATS:       # 5.11.0: refused before anything is read
            raise Refused(f"--out {Path(a.out).name}: write .parquet, .gpkg, .geojson or .fgb")
        foot = None if a.no_cache else footers_dir(a.release) / a.theme
        g, cost = read_window(a.release, a.type, [float(v) for v in a.bbox.split(",")], theme=a.theme, cap_bytes=int(a.cap_mb * 1e6), footer_dir=foot)
        if a.out:
            write_out(g, a.out)
            write_source_record(a.out, a.release, a.theme, a.type, a.bbox)
        print(json.dumps({"features": len(g), **cost}, indent=2))
        return gc.EXIT_OK
    except (Refused, CapExceeded) as ex:
        print(f"overture_io: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
