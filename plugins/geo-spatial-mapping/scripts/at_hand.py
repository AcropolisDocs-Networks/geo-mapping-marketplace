"""at_hand: is a source's data already here (docs/spec-fix-the-class-2026-12-24.md 5.8; class `data-route`)?

A job stopped with "this source needs the person's computer" for files that lay in its own cache, in the cache of the project's folder or in
the person's home. Every door that would send for data asks here first, and every reader finds what this finds: the same folders
(gmap_common.cache_roots), the same names.

    find(entry, frame=None)               Held or None: the entry's file, table, window or grid that serves the frame (lon/lat box)
    raster(entry_id, frame, share=1.0)    a kept raster window or elevation grid that covers `share` of the frame, the finest first
    needed(need, entry, frame, where)     whether a chosen source still needs the person's computer: it does, nothing is kept and none is linked

What is kept where (written by the fetch doors, read from every cache root):

    cache/library/<entry>[__variant].parquet    ref_fetch: a whole file, or one state's, country's or period's part of it
    cache/census/acs-<year>-<group>-...         census_query: a table
    cache/window/<entry>/*.json                 window_read: what a bulk source holds in one window
    fetch/rasters/<entry>/**/*.tif              raster_fetch, imagery: a raster window
    terrain/<source>/*.tif                      terrain_fetch: an elevation grid; `mosaic` holds several sources
    captures/ref/<entry>-*/                     map_sources: a service's features in a window
    cache/library/<tool>/**.json                a data tool's result with a record that names the entry
    data/**.json (beside the work folder)       the same, written into the job's own folder

A part (a state, a country, a window) counts only when it covers the frame: `held_cover_min_pct` of data/limits.yaml, and all of a raster
unless the caller takes less. Reads files only; nothing is requested.
"""
from __future__ import annotations

import functools
import itertools
import json
import re
from dataclasses import dataclass
from pathlib import Path

import gmap_common as gc
import limits


@dataclass(frozen=True)
class Held:
    path: str
    what: str                                # file | part | table | window | raster | grid | result
    covers: float | None = None              # the share of the frame it covers; None when it has no extent of its own (a table)
    vintage: str | None = None
    retrieved_at: str | None = None
    record: str | None = None

    @property
    def says(self) -> str:
        """For the source sheet: where it is and since when."""
        when = f", fetched {self.retrieved_at}" if self.retrieved_at else ""
        part = f", covers {round(100 * self.covers)}% of the map's window" if self.covers is not None and round(100 * self.covers) < 100 else ""
        return f"here (kept in {Path(self.path).parent.name}/{when}{part})".replace("/,", ",").replace("/)", ")")


# ---------------------------------------------------------------------------------------------------------------- boxes
def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def share(box, frame) -> float:
    """The share of the frame a lon/lat box covers. A frame across 180 degrees (west > east) is measured in its two parts."""
    w, s, e, n = (float(v) for v in frame)
    parts = [(w, s, 180.0, n), (-180.0, s, e, n)] if w > e else [(w, s, e, n)]
    whole = sum(_area(p) for p in parts)
    hit = sum(_area((max(p[0], box[0]), max(p[1], box[1]), min(p[2], box[2]), min(p[3], box[3]))) for p in parts)
    return hit / whole if whole else float(any(box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3] for p in parts))


@functools.lru_cache(maxsize=512)
def extent(path: str, _mtime: float = 0.0) -> tuple | None:
    """The lon/lat box of a file, from its own header (GeoParquet, GeoTIFF); None for a table, or a file that does not say."""
    try:
        if path.endswith(".parquet"):
            import pyarrow.parquet as pq
            geo = json.loads((pq.read_schema(path).metadata or {}).get(b"geo", b"{}"))
            col = (geo.get("columns") or {}).get(geo.get("primary_column")) or {}
            box, system = col.get("bbox"), col.get("crs")
            if not box:
                return None
            code = (system.get("id") if isinstance(system, dict) else None) or {}
            crs = f"{code['authority']}:{code['code']}" if code else system or "EPSG:4326"
        else:
            import rasterio
            with rasterio.open(path) as ds:
                box, crs = tuple(ds.bounds), ds.crs or "EPSG:4326"
        return _lonlat(tuple(float(v) for v in box[:4]), crs)
    except Exception:  # noqa: BLE001 - a file that cannot be read has no extent to go by
        return None


def _lonlat(box: tuple, crs) -> tuple:
    from pyproj import CRS, Transformer
    c = CRS.from_user_input(crs)
    if c.is_geographic:
        return box
    return tuple(Transformer.from_crs(c, "EPSG:4326", always_xy=True).transform_bounds(*box, densify_pts=21))


def _extent(p: Path) -> tuple | None:
    return extent(str(p), p.stat().st_mtime)


def record_of(p) -> dict:
    """The record beside a kept file ({} when there is none)."""
    p = Path(p)
    r = p.with_suffix(".json")
    try:
        d = json.loads(r.read_text(encoding="utf-8")) if r.is_file() else {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _held(p: Path, what: str, covers: float | None = None, rec: dict | None = None) -> Held:
    rec = record_of(p) if rec is None else rec
    return Held(str(p), what, covers, str(rec["vintage"]) if rec.get("vintage") else None, str(rec["retrieved_at"])[:10] if rec.get("retrieved_at") else None,
                str(p.with_suffix(".json")) if p.with_suffix(".json").is_file() else None)


def enough() -> float:
    """The share of the frame a kept part covers before it stands for the source (data/limits.yaml)."""
    return float(limits.get("held_cover_min_pct")) / 100.0


# ---------------------------------------------------------------------------------------------------------------- what is kept
def _library(e: dict, frame) -> Held | None:
    eid, best = str(e.get("id")), None
    for root in gc.cache_roots():
        whole = root / "cache" / "library" / f"{eid}.parquet"
        if whole.is_file():
            return _held(whole, "file")
        for p in sorted((root / "cache" / "library").glob(f"{eid}__*.parquet")):
            got = _part_covers(p, p.stem[len(eid) + 2:], frame)
            if got is not None and got >= enough() and (best is None or got > (best.covers or 0)):
                best = _held(p, "part", got)
    return best


def parts(entry: dict | None, frame) -> list[dict]:
    """The parts of a source that are kept here and hold some of the frame, when together or alone they do not stand for it: [{name, path, share}].
    A map of two states finds one state's file here, and can be drawn for that state."""
    if not entry or not frame:
        return []
    eid, out = str(entry.get("id")), []
    for root in gc.cache_roots():
        for p in sorted((root / "cache" / "library").glob(f"{eid}__*.parquet")):
            variant = p.stem[len(eid) + 2:]
            box = _extent(p)
            got = share(box, frame) if box is not None else 0.0
            if got > limits.get("part_at_hand_min") and variant not in {x["variant"] for x in out}:
                out.append({"variant": variant, "name": _part_name(variant), "path": str(p), "share": got})
    return sorted(out, key=lambda x: -x["share"])


def _part_name(variant: str) -> str:
    """A part's name for a reader: the state of its two-figure code, else the variant itself."""
    st = re.search(r"(?:^|-)(\d{2})$", variant)
    try:
        import census_query as cq
        import tnm
        return next(n for n, a in tnm._ABBR.items() if st and cq.fips(a) == st.group(1))
    except Exception:  # noqa: BLE001 - no table of states here, or a variant that is none
        return variant


def parts_say(need: dict, entry: dict | None, frame) -> str:
    """What to tell of a source that has to be fetched when a part of it is here."""
    got = parts(entry, frame)
    if not got:
        return ""
    return (f"; a part of it is here, {', '.join(x['name'] for x in got)}, about {round(100 * min(1.0, got[0]['share']))}% of the map's window: "
            f"gmap.py data add {need.get('theme')} --file \"{got[0]['path']}\" draws the map with that part, and the subtitle then says so")


def _part_covers(p: Path, variant: str, frame) -> float | None:
    """How much of the frame a part of a source holds. A table has no extent: the state its variant names is looked up; with neither, or with no
    frame to measure against, it counts."""
    box = _extent(p) if frame else None
    if not frame:
        return 1.0
    if box is not None:
        return share(box, frame)
    st = re.search(r"(?:^|-)(\d{2})$", variant)
    if not st:
        return 1.0
    mine = _states(tuple(frame))
    return 1.0 if mine is None or st.group(1) in mine else 0.0


@functools.lru_cache(maxsize=64)
def _states(frame: tuple) -> set | None:
    """The two-figure codes of the US states the frame meets; None when that cannot be told."""
    try:
        import census_query as cq
        import tnm
        names = tnm.states_over(frame)
        return {cq.fips(tnm._ABBR[n]) for n in names if n in tnm._ABBR} or None if names else None
    except Exception:  # noqa: BLE001 - without the outline any state's part may do
        return None


def _census(e: dict, frame) -> Held | None:
    group = str((((e.get("delivery") or {}).get("query")) or {}).get("group") or "")
    for root in gc.cache_roots():
        for p in sorted((root / "cache" / "census").glob(f"acs-*-{group or '*'}-*.parquet")):
            rec = record_of(p)
            within = str(rec.get("in") or "")
            if within.startswith("state:") and frame:
                mine = _states(tuple(frame))
                if mine is not None and not set(within[6:].split(",")) >= mine:
                    continue
            return _held(p, "table", None, rec)
    return None


def _window(e: dict, frame) -> Held | None:
    for root in gc.cache_roots():
        for folder in [root / "cache" / "window" / str(e.get("id")), *(root / "captures" / "ref").glob(re.sub(r"[^a-z0-9]+", "-", str(e.get("id")).lower()).strip("-") + "-*")]:
            for rp in sorted(folder.glob("*.json")) if folder.is_dir() else []:
                rec = record_of(rp)
                box = rec.get("window_wgs84") or rec.get("bbox_wgs84") or ((rec.get("request") or {}).get("bbox") if isinstance(rec.get("request"), dict) else None)
                data = next((q for q in (rp.with_suffix(x) for x in (".parquet", ".gpkg", ".geojson")) if q.is_file()), None)
                if data is None or not isinstance(box, (list, tuple)) or len(box) != 4:
                    continue
                got = share(box, frame) if frame else 1.0
                if got >= enough():
                    return _held(data, "window", got, rec)
    return None


def raster(entry_id: str, frame, *, share_min: float | None = None, variant: str | None = None) -> Held | None:
    """A kept raster of an entry (or an elevation source's id) that covers the frame, the one with the smallest cells first. A mosaic the source
    leads comes before the source's own grid: what the source lacks is filled there (the round hole of the Antarctic model at the pole)."""
    if not frame:
        return None
    try:
        import terrain_fetch as tf
        sid = tf.source_for_entry(entry_id) or (entry_id if entry_id in tf.SOURCE_NAMES else None)
    except Exception:  # noqa: BLE001 - no raster libraries here: nothing of a raster can be read either
        return None
    need, found = 1.0 - 1e-6 if share_min is None else share_min, []
    for root in gc.cache_roots():
        for folder in ([root / "terrain" / sid, root / "terrain" / "mosaic"] if sid else []) + [root / "fetch" / "rasters" / entry_id / (variant or "")]:
            for p in sorted(folder.rglob("*.tif")) if folder.is_dir() else []:
                if "parts" in p.parts or (sid and not _in_metres(p)):
                    continue                                                   # a source's own working file: its reader cuts the window and writes the metres
                mixed = p.parent.name == "mosaic" and sid
                if mixed and next((x.get("source") for x in record_of(p).get("sources") or []), None) != sid:
                    continue
                box = _extent(p)
                got = share(box, frame) if box else 0.0
                if got >= need:
                    found.append((round(-got, 2), not mixed, _cell(p), str(p), got))
    if not found:
        return None
    _c, _mixed, _cell_, path, got = min(found)
    return _held(Path(path), "grid" if sid else "raster", got)


def _in_metres(p: Path) -> bool:
    """Whether a kept grid's stored numbers are its heights: many readers of an elevation model take the numbers as they lie."""
    try:
        import raster_io
        import rasterio
        with rasterio.open(p) as ds:
            return not raster_io.scaled(ds)
    except Exception:  # noqa: BLE001 - a file that cannot be opened serves nothing
        return False


def _cell(p: Path) -> float:
    """The size of a raster's cell in degrees or metres turned into degrees: only compared with its like."""
    try:
        import rasterio
        with rasterio.open(p) as ds:
            box = _extent(p)
            return (box[2] - box[0]) / max(1, ds.width)
    except Exception:  # noqa: BLE001
        return 1e9


def _result(e: dict, frame) -> Held | None:
    """A data tool's result kept with a record that names the entry (a coverage map, an operator's towers, a historical extract)."""
    eid = str(e.get("id"))
    for root in gc.cache_roots():
        for folder in (root / "cache" / "library", root.parent / "data"):
            if not folder.is_dir():
                continue
            records = folder.glob("*/**/*.json") if folder.name == "library" else folder.rglob("*.json")
            for rp in itertools.islice(records, int(limits.get("held_records_max"))):
                rec = record_of(rp)
                prov = rec.get("provenance") if isinstance(rec.get("provenance"), dict) else {}
                if eid not in (rec.get("entry"), rec.get("library_ref"), prov.get("library_ref"), prov.get("entry")):
                    continue
                data = next((q for q in (rp.with_suffix(x) for x in (".parquet", ".gpkg", ".geojson", ".csv", ".tif")) if q.is_file()), None)
                box = _extent(data) if data and frame else None
                if data and (box is None or share(box, frame) >= enough()):
                    return _held(data, "result", share(box, frame) if box else None, rec)
    return None


def find(entry: dict | None, frame=None) -> Held | None:
    """What is kept of a library entry that serves the frame, or None. A data tool's entry is looked for where that tool writes; anything else as a
    whole file or part first, then a window, a raster, a tool's result."""
    if not entry or not entry.get("id"):
        return None
    d = entry.get("delivery") or {}
    if d.get("tool") == "census_query":
        return _census(entry, frame) or _library(entry, frame)
    got = _library(entry, frame) or _window(entry, frame)
    if got:
        return got
    raster_like = any(isinstance(d.get(k), dict) for k in ("cog", "raster", "stac")) or str(entry["id"]).startswith("ref.terrain.") or entry.get("type") in ("terrain", "imagery")
    if raster_like or (Path(gc.workdir()) / "fetch" / "rasters" / str(entry["id"])).is_dir() or any((r / "fetch" / "rasters" / str(entry["id"])).is_dir() for r in gc.cache_roots()):
        got = raster(str(entry["id"]), frame, share_min=enough()) if frame else None
        if got:
            return got
    return _result(entry, frame)


def needed(need: dict, entry: dict | None, frame, where: dict) -> bool:
    """Whether a chosen source still has to come from the person's computer and none is linked. Asked again at each step: what was fetched or
    brought since the sheet was made is here now, and the need says so."""
    if not need.get("needs_computer"):
        return False
    if find(entry, frame) is not None:
        need["needs_computer"] = False
        return False
    return bool(where.get("cloud")) and where.get("computer") != "linked"
