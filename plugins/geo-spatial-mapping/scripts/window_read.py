#!/usr/bin/env python3
"""window_read: a library source kept as large GeoParquet files in a public bucket, read for the map's window only (5.4.0, open data portals
P4.1 and P4.3).

    window_read.py read ENTRY --bbox=W,S,E,N [--where "country = 'KE'"] [--out F.parquet] [--refresh]
    window_read.py plan ENTRY --bbox=W,S,E,N            what the window would download, and whether its cap holds it; no row is read

A library entry says how in a `delivery.window` block, so a new source of this kind is data, never code:

    delivery:
      mode: fetch
      window:
        reader: overture                    Overture Maps: its pinned release, theme and type (overture_io reads it)
        theme: places
        type: place
        release: 2026-11-18.0
        cap_mb: 400                         the most the window may cost; a window that needs more is refused before a row is read
        max_span_deg: 12                    a window wider than this is refused: the source is read for a region, not a continent

        reader: geoparquet                  any GeoParquet in a public bucket (AWS, Source Cooperative)
        list: https://data.source.coop/fused/?list-type=2&prefix=fsq-os-places/2025-02-06/places/      the bucket's own listing, or
        files: [https://host/a.parquet, ...]
        bbox: bbox                          the struct column with xmin, ymin, xmax, ymax whose statistics pick the row groups
        geometry: geometry                  the WKB column (or {lon: longitude, lat: latitude})
        columns: [name, country, ...]       what is read; a column not named is not fetched
        first_of: {category: fsq_category_labels}      a list column read as its first value, under a plain name

Every byte goes through SafeHTTP as an HTTPS range request (public addresses, capped, audited): no cloud keys, no DuckDB httpfs. Each file's
footer is read once and kept, with the box that holds its rows, so a later window opens only the files it needs. Only the row groups whose
box statistics meet the window are read, then only the rows whose box meets it. The result is kept beside the library cache with a record
(the files, the row groups, the bytes, the requests, the seconds), and a later map inside a kept window reads nothing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import lineage  # noqa: E402

DEFAULT_CAP_MB, MAX_SPAN_DEG = 300.0, 12.0
PRIVATE_COLUMNS = ("tel", "phone", "phones", "email", "emails", "socials", "facebook_id", "instagram", "twitter")     # never read, whatever an entry lists


class WindowError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME, rule: str | None = None):
        super().__init__(message)
        self.code, self.rule = code, rule


READERS = ("overture", "geoparquet", "tnm")


def block(entry) -> dict | None:
    """The entry's `delivery.window` block, or None."""
    w = ((entry or {}).get("delivery") or {}).get("window") if isinstance(entry, dict) else None
    return w if isinstance(w, dict) and w.get("reader") in READERS else None


def cache_root(entry_id: str) -> Path:
    return gc.outputs_dir() / "cache" / "window" / entry_id


def _http(http=None):
    if http is not None:
        return http
    import ogc_http
    return ogc_http.SafeHTTP(limits={"timeout_s": 90, "max_bytes": 200_000_000, "retries": 1})


def _kept(root: Path, bbox, ident: str) -> tuple[Path, dict] | None:
    for rp in sorted(root.glob("*.json")):
        try:
            rec = json.loads(rp.read_text(encoding="utf-8"))
        except ValueError:
            continue
        w = rec.get("window_wgs84") or []
        f = rp.with_suffix(".parquet")
        if len(w) == 4 and f.is_file() and rec.get("ident") == ident and w[0] <= bbox[0] and w[1] <= bbox[1] and w[2] >= bbox[2] and w[3] >= bbox[3]:
            return f, rec
    return None


# ------------------------------------------------------------------------------------------------ any GeoParquet in a public bucket
def list_objects(list_url: str, http) -> list[dict]:
    """[{url, size}] of the .parquet objects an S3-style listing address names (ListObjectsV2, a read-only GET, followed while truncated)."""
    u = urllib.parse.urlsplit(list_url)
    if u.scheme != "https":
        raise WindowError("a listing address is https", gc.EXIT_USAGE)
    base = f"https://{u.netloc}{u.path}"
    q = dict(urllib.parse.parse_qsl(u.query))
    q.setdefault("list-type", "2")
    out, token = [], None
    for _page in range(50):
        params = dict(q)
        if token:
            params["continuation-token"] = token
        r = http.get(base, params, max_bytes=8_000_000)
        if r.status != 200:
            raise WindowError(f"the bucket's listing answered HTTP {r.status}", gc.EXIT_SERVICE)
        s = r.content.decode("utf-8", "replace")
        for blk in re.findall(r"<Contents>(.*?)</Contents>", s, re.S):
            k, z = re.search(r"<Key>([^<]*)</Key>", blk), re.search(r"<Size>(\d+)</Size>", blk)
            if k and z and k.group(1).endswith(".parquet") and "/_" not in "/" + k.group(1):
                out.append({"url": base.rstrip("/") + "/" + urllib.parse.quote(k.group(1)), "size": int(z.group(1))})
        m = re.search(r"<NextContinuationToken>([^<]*)</NextContinuationToken>", s)
        if "<IsTruncated>true</IsTruncated>" in s and m:
            token = m.group(1)
            continue
        break
    return out


def _stat_cols(md, bcol: str) -> dict | None:
    names = [md.schema.column(i).path for i in range(md.num_columns)]
    want = {k: f"{bcol}.{k}" for k in ("xmin", "xmax", "ymin", "ymax")}
    return {k: names.index(v) for k, v in want.items()} if all(v in names for v in want.values()) else None


def _groups(md, bbox, cols) -> tuple[list[int], list | None]:
    """(row groups whose box statistics meet the window, the box that holds the whole file or None when a group has no statistics)."""
    W, S, E, N = bbox
    if cols is None:
        return list(range(md.num_row_groups)), None
    out, box, whole = [], [float("inf"), float("inf"), float("-inf"), float("-inf")], True
    for i in range(md.num_row_groups):
        rg = md.row_group(i)
        st = {k: rg.column(c).statistics for k, c in cols.items()}
        if any(s is None or not s.has_min_max for s in st.values()):
            out.append(i)
            whole = False
            continue
        box = [min(box[0], st["xmin"].min), min(box[1], st["ymin"].min), max(box[2], st["xmax"].max), max(box[3], st["ymax"].max)]
        if st["xmin"].min <= E and st["xmax"].max >= W and st["ymin"].min <= N and st["ymax"].max >= S:
            out.append(i)
    return out, ([float(v) for v in box] if whole and md.num_row_groups else None)


def read_geoparquet(w: dict, bbox, *, http=None, cap_bytes: int, footer_dir: Path | None = None, plan_only: bool = False, keep=None):
    """The rows of a remote GeoParquet whose box meets the window. -> (GeoDataFrame EPSG:4326 or None for a plan, cost)."""
    import geopandas as gpd
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    import overture_io as ov
    h = _http(http)
    files = [{"url": str(u), "size": None} for u in (w.get("files") or [])] or list_objects(str(w["list"]), h)
    if not files:
        raise WindowError("the source lists no GeoParquet file", gc.EXIT_SERVICE)
    host = urllib.parse.urlsplit(files[0]["url"]).hostname or ""
    if any((urllib.parse.urlsplit(f["url"]).hostname or "") != host for f in files):
        raise WindowError("the source's files are on more than one host; an entry reads one bucket", gc.EXIT_USAGE)
    bcol = str(w.get("bbox") or "bbox")
    geom = w.get("geometry") or "geometry"
    first_of = {str(k): str(v) for k, v in (w.get("first_of") or {}).items()}
    want = [c for c in (w.get("columns") or []) if c not in PRIVATE_COLUMNS]
    budget = ov.Budget(cap_bytes)
    W, S, E, N = (float(v) for v in bbox)
    index_p = (footer_dir / "files.bbox.json") if footer_dir else None
    try:
        index = json.loads(index_p.read_text(encoding="utf-8")) if index_p and index_p.is_file() else {}
    except ValueError:
        index = {}
    known = len(index)
    n_files = n_rg = n_rows_in = opened = est = 0
    parts: list = []
    whole = {"rows": 0, "bytes": 0, "files": 0, "row_groups": 0}
    gcols = [geom] if isinstance(geom, str) else [geom["lon"], geom["lat"]]
    named = list(dict.fromkeys(want + list(first_of.values()) + gcols + [bcol])) if want else []

    def name_of(f) -> str:
        return Path(urllib.parse.urlsplit(f["url"]).path).name

    def prefix_of(f) -> str:
        return urllib.parse.unquote(urllib.parse.urlsplit(f["url"]).path.lstrip("/")).rsplit("/", 1)[0]

    def kept_of(f):
        return (footer_dir / f"{name_of(f)}.meta") if footer_dir else None

    def misses(f) -> bool:
        b = index.get(name_of(f))
        return bool(b) and not (b[0] <= E and b[2] >= W and b[1] <= N and b[3] >= S)

    def footer(f, hh):
        """A file's footer: the kept copy, or read once by range request and kept."""
        kept = kept_of(f)
        if kept is not None and kept.is_file():
            try:
                return pq.read_metadata(kept), False
            except Exception:  # noqa: BLE001 - a damaged footer copy is read again
                pass
        if f["size"] is None:
            import raster_fetch as rf
            f["size"] = rf.remote_size(f["url"], hh)
            if f["size"] is None:
                raise WindowError(f"{name_of(f)} did not answer a byte-range request", gc.EXIT_SERVICE)
        md_ = pq.ParquetFile(pa.PythonFile(ov.RangeFile(hh, f["url"], f["size"], budget, prefix_of(f), host=host), mode="r")).metadata
        if kept is not None:
            kept.parent.mkdir(parents=True, exist_ok=True)
            md_.write_metadata_file(str(kept))
        return md_, True

    todo = [f for f in files if not misses(f)]                     # a file whose rows lie elsewhere is not opened
    need = [f for f in todo if not (kept_of(f) is not None and kept_of(f).is_file())]
    metas: dict = {}
    try:
        if http is None and len(need) > 2:                         # the plugin's own connections, one a thread: the footers are read side by side, once
            import concurrent.futures as cf
            import threading
            local = threading.local()

            def one(f):
                if not hasattr(local, "h"):
                    local.h = _http(None)
                return f["url"], footer(f, local.h)
            with cf.ThreadPoolExecutor(max_workers=ov.FOOTER_THREADS) as ex:
                for url, got in ex.map(one, need):
                    metas[url] = got
    except ov.CapExceeded as ex:
        raise WindowError(str(ex), gc.EXIT_REFUSED, "MAP-GND-003") from None
    try:                                                           # what the window needs, said before a row is read
        for f in todo:
            got = metas[f["url"]] = metas.get(f["url"]) or footer(f, h)
            fc = ov.forecast(got[0], _groups(got[0], (W, S, E, N), _stat_cols(got[0], bcol))[0], named)
            whole = {k: whole[k] + fc[k] for k in whole}
        if not plan_only:
            ov.over_cap(whole, budget.cap)
    except ov.CapExceeded as ex:
        raise WindowError(f"MAP-GND-003: {ex} (source.cap_mb, or --cap-mb)", gc.EXIT_REFUSED, "MAP-GND-003") from None
    for f in todo:
        name = name_of(f)
        md, fresh = metas[f["url"]]
        opened += int(fresh)
        src = ov.RangeFile(h, f["url"], f["size"] if f["size"] is not None else 0, budget, prefix_of(f), host=host) if not plan_only else None
        rgs, fbox = _groups(md, (W, S, E, N), _stat_cols(md, bcol))
        if fbox and name not in index:
            index[name] = fbox
        if not rgs:
            continue
        n_files += 1
        n_rg += len(rgs)
        est += sum(md.row_group(i).total_byte_size for i in rgs)
        if plan_only:
            continue
        if f["size"] is None:
            import raster_fetch as rf
            f["size"] = rf.remote_size(f["url"], h) or 0
            src = ov.RangeFile(h, f["url"], f["size"], budget, prefix_of(f), host=host)
        pf = pq.ParquetFile(pa.PythonFile(src, mode="r"), metadata=md)
        names = pf.schema_arrow.names
        cols = [c for c in dict.fromkeys((want or [n for n in names if n not in PRIVATE_COLUMNS]) + list(first_of.values()) + gcols + [bcol]) if c in names]
        for i in rgs:                                              # one row group at a time: only the rows kept stay in memory
            try:
                t = pf.read_row_groups([i], columns=cols)
            except ov.CapExceeded as ex:
                raise WindowError(str(ex) + "; draw a smaller window, or raise the entry's cap for this read", gc.EXIT_REFUSED, "MAP-GND-003") from None
            n_rows_in += t.num_rows
            if bcol in t.column_names:
                bb = t.column(bcol)
                t = t.filter(pc.and_(pc.and_(pc.less_equal(pc.struct_field(bb, "xmin"), E), pc.greater_equal(pc.struct_field(bb, "xmax"), W)),
                                     pc.and_(pc.less_equal(pc.struct_field(bb, "ymin"), N), pc.greater_equal(pc.struct_field(bb, "ymax"), S))))
            elif not isinstance(geom, str):
                lo, la = t.column(geom["lon"]), t.column(geom["lat"])
                t = t.filter(pc.and_(pc.and_(pc.greater_equal(lo, W), pc.less_equal(lo, E)), pc.and_(pc.greater_equal(la, S), pc.less_equal(la, N))))
            if t.num_rows:
                g = _frame(t, geom, bcol, first_of)
                g = keep(g) if keep is not None else g
                if len(g):
                    parts.append(g)
    if index_p is not None and len(index) != known:
        index_p.parent.mkdir(parents=True, exist_ok=True)
        index_p.write_text(json.dumps(index), encoding="utf-8")
    cost = {"files": n_files, "row_groups": n_rg, "bytes": budget.used, "requests": budget.requests, "files_of_source": len(files), "footers_read": opened,
            "rows_read": n_rows_in, "row_group_bytes": int(est), **({"rows": whole["rows"], "download_bytes": whole["bytes"]} if plan_only else {})}
    if plan_only:
        return None, cost
    if not parts:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326"), cost
    return gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:4326"), cost


def _frame(t, geom, bcol: str, first_of: dict):
    """A table's rows as a GeoDataFrame: its plain columns, and the first value of the lists `first_of` names."""
    import geopandas as gpd
    import pyarrow as pa
    import shapely
    if isinstance(geom, str):
        g = shapely.from_wkb(t.column(geom).to_numpy(zero_copy_only=False))
    else:
        g = shapely.points(t.column(geom["lon"]).to_numpy(zero_copy_only=False), t.column(geom["lat"]).to_numpy(zero_copy_only=False))
    data: dict = {}
    for c in t.column_names:
        if c == bcol or c == geom or c in first_of.values() or pa.types.is_nested(t.schema.field(c).type):
            continue
        data[c] = t.column(c).to_pylist()
    for out_name, col in first_of.items():
        if col in t.column_names:
            data[out_name] = [(x[0] if x else None) for x in t.column(col).to_pylist()]
    return gpd.GeoDataFrame(data, geometry=g, crs="EPSG:4326")


# ------------------------------------------------------------------------------------------------ the one call
def held_to(g, where: str):
    """The rows a condition holds for (it means what it means to ogr2ogr)."""
    import geo_io
    if g is None or not len(g):
        return g
    return geo_io._post_filter(g, where, None, None, [])


def elsewhere(entry: dict, bbox, root: Path) -> str:
    """5.25.11 (run 17, item 51 issue ba): what to do when the source's host cannot be reached from here. In a cloud workspace (whose network
    allows only some hosts: data.source.coop is not among them) the read is made on the linked computer through the plugin's ref_fetch tool,
    and the layer it keeps is copied into this folder's window cache, where the build reads it with no request."""
    try:
        import env_probe
        cloud = env_probe.cloud_workspace()
    except Exception:  # noqa: BLE001 - the advice is the same, said less precisely
        cloud = False
    box = ",".join(f"{float(v):g}" for v in bbox)
    if cloud:
        return (f". This cloud workspace cannot reach the source's host. Read the window on the linked computer: call the plugin's ref_fetch tool "
                f"with id={entry['id']} bbox={box}; it keeps the layer as GeoParquet with a .json record beside it. Copy both files into {root} here "
                "and build again: the build reads the window from there and sends no request (MAP-SVC-020)")
    return (f". The source's host cannot be reached from this computer; try again later, or read the window where it can be reached "
            f"(ref_fetch id={entry['id']} bbox={box}) and copy the .parquet and its .json into {root}")


def read(entry: dict, bbox, src: dict | None = None, *, http=None, refresh: bool = False, plan_only: bool = False, focus=None, where: str | None = None) -> tuple:
    """(GeoDataFrame, record) of the entry's features in the lon/lat window. Kept; a later window inside a kept one reads nothing.
    `where` is applied to each part as it is read, so what it leaves out is never held; the result is kept under its own name."""
    import geopandas as gpd
    w = block(entry)
    if w is None:
        raise WindowError(f"'{(entry or {}).get('id')}' is not read by window (it has no delivery.window block)", gc.EXIT_USAGE)
    if entry.get("status") != "active":
        raise WindowError(f"library entry '{entry['id']}' is {entry.get('status')}", gc.EXIT_REFUSED, "MAP-REF-002")
    bbox = tuple(float(v) for v in bbox)
    if not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        raise WindowError("the window is W,S,E,N with W < E and S < N", gc.EXIT_USAGE)
    span = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
    lim = float((src or {}).get("max_span_deg") or w.get("max_span_deg") or MAX_SPAN_DEG)
    # 5.23.4 (run day 10, item 28): USGS staged products come whole by state or watershed, so their cost is held by the file plan's cap,
    # not by the span: a state map's frame (Arizona's, 13.2 degrees with the page's margins) was refused though one 583 MB file holds it.
    # a plan reads no row, and a cap named for this read is the person's own bound: neither needs the width as a guard
    if span > lim and w.get("reader") != "tnm" and not plan_only and not (src or {}).get("cap_mb"):
        raise WindowError(f"the window is {span:.1f} degrees wide; {entry['id']} is read for a region of at most {lim:g} degrees unless the read's cap is named. "
                          "See what the window needs first (window_read.py plan, the same --bbox), then say the cap (--cap-mb, or source.cap_mb), or draw a smaller window", gc.EXIT_REFUSED)
    cap_mb = float((src or {}).get("cap_mb") or w.get("cap_mb") or DEFAULT_CAP_MB)
    layer = (src or {}).get("layer") or w.get("layer")
    if w["reader"] == "tnm" and w.get("layers") and layer not in w["layers"]:
        raise WindowError(f"{entry['id']} has no layer '{layer}'; it has: {', '.join(w['layers'])} (say source.layer)", gc.EXIT_USAGE)
    ident = hashlib.sha256(json.dumps({**{k: w.get(k) for k in ("reader", "theme", "type", "release", "list", "files", "columns", "dataset", "format")},
                                       "layer": layer if w["reader"] == "tnm" else None, **({"where": where} if where else {})}, sort_keys=True, default=str).encode()).hexdigest()[:10]
    keep = (lambda g: held_to(g, where)) if where else None
    root = cache_root(entry["id"])
    if not refresh and not plan_only:
        hit = _kept(root, bbox, ident)
        if hit is not None:
            g = gpd.read_parquet(hit[0])
            if tuple(hit[1]["window_wgs84"]) != bbox and len(g):
                g = g[g.geometry.intersects(__import__("shapely").box(*bbox))].copy()
            return g, {**hit[1], "cached": True, "path": str(hit[0])}
    import overture_io as ov
    t0 = time.time()
    try:
        if w["reader"] == "overture":
            rel, theme, typ = str(w.get("release") or ""), str(w.get("theme") or ""), str(w.get("type") or "")
            foot = ov.footers_dir(rel) / theme   # 5.21.5: footers kept by an earlier job are read
            g, cost = ov.read_window(rel, typ, bbox, theme=theme, http=http, cap_bytes=int(cap_mb * 1e6), footer_dir=foot, keep=keep, plan_only=plan_only)
            what = f"Overture {theme}/{typ}, release {rel}"
        elif w["reader"] == "tnm":                          # USGS staged products: the file(s) over the window, kept, each layer read by box
            import tnm
            try:
                if plan_only:
                    pl = tnm.plan(w, bbox, http, cap_mb, focus=focus)
                    if pl["refusal"]:
                        raise WindowError(pl["refusal"], gc.EXIT_REFUSED)
                    return None, {"entry": entry["id"], "what": pl["dataset"], "window_wgs84": list(bbox), "cost": pl["cost"],
                                  "files": [{"title": i["title"], "bytes": i["bytes"], "published": i["published"]} for i in pl["take"]]}
                g, trec = tnm.read_vector(w, bbox, layer=layer, http=http, cap_mb=cap_mb, refresh=refresh, focus=focus)
                g = keep(g) if keep is not None else g
            except tnm.TNMError as ex:
                raise WindowError(str(ex), ex.code) from None
            cost = {"files": len(trec["files"]), "row_groups": 0, "bytes": trec["bytes"], "requests": trec["requests"], "products": trec["files"],
                    "layer": trec["layer"], "published": trec["published"]}
            what = f"{trec['dataset']} ({trec['layer']}), published {trec['published']}"
        else:
            g, cost = read_geoparquet(w, bbox, http=http, cap_bytes=int(cap_mb * 1e6), footer_dir=root / "_footers", plan_only=plan_only, keep=keep)
            what = str(w.get("title") or "GeoParquet in a public bucket")
    except ov.CapExceeded as ex:
        raise WindowError(f"MAP-GND-003: {ex}; or draw a smaller window. Say the cap as source.cap_mb, or --cap-mb by hand", gc.EXIT_REFUSED, "MAP-GND-003") from None
    except ov.Refused as ex:
        raise WindowError(str(ex), gc.EXIT_REFUSED) from None
    except OSError as ex:
        raise WindowError(f"the source did not answer: {str(ex)[:200]}{elsewhere(entry, bbox, root)}", gc.EXIT_SERVICE) from None
    except Exception as ex:                             # 5.25.11 (run 17, item 51 issue ba): the HTTP client's own refusals ended in a traceback
        import ogc_http as oh
        if isinstance(ex, oh.Refusal):
            unreachable = getattr(ex, "rule", None) == "MAP-SVC-020"
            raise WindowError(f"{entry['id']}: {ex}{elsewhere(entry, bbox, root) if unreachable else ''}", gc.EXIT_SERVICE if unreachable else gc.EXIT_REFUSED,
                              getattr(ex, "rule", None)) from None
        if isinstance(ex, oh.ServiceError):
            raise WindowError(f"{entry['id']}: the source did not answer: {str(ex)[:200]}{elsewhere(entry, bbox, root)}", gc.EXIT_SERVICE,
                              getattr(ex, "rule", None)) from None
        raise
    secs = round(time.time() - t0, 1)
    if plan_only:
        mb = float(cost.get("download_bytes", cost.get("bytes") or 0)) / 1e6
        return None, {"entry": entry["id"], "what": what, "window_wgs84": list(bbox), **cost, "seconds": secs, "cap_mb": cap_mb, "fits_the_cap": mb <= cap_mb,
                      "cost": f"about {mb:,.0f} MB to download: {cost.get('rows', 0):,} rows in {cost['row_groups']} row group(s) of {cost['files']} file(s)"
                              + ("" if mb <= cap_mb else f"; over the {cap_mb:g} MB a read may take: say --cap-mb {int(mb * 1.05) + 1} (source.cap_mb in a map)")}
    key = hashlib.sha256(json.dumps([[round(v, 4) for v in bbox], ident]).encode()).hexdigest()[:12]
    out = root / f"{key}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    g.to_parquet(out)
    lic = entry.get("license") or {}
    rec = {"entry": entry["id"], "what": what, "ident": ident, "window_wgs84": list(bbox), "features": int(len(g)), **cost, "seconds": secs, "cached": False,
           "retrieved_at": dt.date.today().isoformat(), "sha256": hashlib.sha256(out.read_bytes()).hexdigest(), "attribution": lic.get("attribution_text"),
           "license": lic.get("class"), "release": w.get("release")}
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return g, {**rec, "path": str(out)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("read", "plan"))
    ap.add_argument("entry")
    ap.add_argument("--bbox", required=True, help="W,S,E,N (write --bbox=-112.4,33.2,-111.6,33.8)")
    ap.add_argument("--where", help="read: keep the rows this condition holds for, after the window (country = 'KE')")
    ap.add_argument("--out", help="read: also write the layer here (GeoParquet, GeoPackage or GeoJSON by extension)")
    ap.add_argument("--cap-mb", type=float)
    ap.add_argument("--layer", help="a source with several layers (USGS staged products): the one to read")
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    import geo_io
    try:
        import ref_library as rl
        e = next((x for x in rl.all_entries("all") if x.get("id") == a.entry), None)
        if e is None:
            raise WindowError(f"the reference library has no entry '{a.entry}'", gc.EXIT_USAGE)
        g, rec = read(e, [float(v) for v in a.bbox.split(",")], {k: v for k, v in (("cap_mb", a.cap_mb), ("layer", a.layer)) if v} or None, refresh=a.refresh, plan_only=a.cmd == "plan", where=a.where)
        if g is not None and a.where:
            rec["kept_where"] = int(len(g))
        if g is not None and a.out:
            geo_io.write(g, Path(a.out), None)
            rec["out"] = a.out
            lineage.note(a.out, [f"ref:{str(rec.get('entry') or '').removeprefix('ref:')}"] if rec.get("entry") else [], "window_read")      # what is made from it is credited to the source, not to a file's name
        print(json.dumps(rec, indent=2, default=str))
        return gc.EXIT_OK
    except WindowError as ex:
        print(f"window_read: {ex}", file=sys.stderr)
        return ex.code
    except geo_io.GeoIOError as ex:                       # a condition that can't be read
        print(f"window_read: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
