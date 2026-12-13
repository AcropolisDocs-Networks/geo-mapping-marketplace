#!/usr/bin/env python3
"""map_sources: two MapSpec layer sources that reach the network once and then build offline (M13 integration).

1. A library entry served by a public data service, drawn as a layer:

       layers:
         - id: flood
           source: {type: ref, id: ref.context.us.hazard.fema-nfhl, where: "SFHA_TF = 'T'"}
           role: polygons

   The entry's `delivery.mode` is `service`, it names a shipped profile (`delivery.profile`) and a layer (`delivery.layer`), and
   `delivery.layer_kind` (or `delivery.geometry`) says the layer holds points, lines or polygons. The build fetches that layer for the map
   window through the service capture path (service_query.capture: capabilities and field names checked, the count asked for, stable paging,
   the capture record) with the profile's caps, once. The window is `source.bbox`, else the map's extent (bbox, place or preset), else the
   other layers' bounds, widened to the map frame's shape and margin. The capture is kept in the working folder
   (`captures/ref/<entry>-<key>/`), keyed by the entry, its rev, the layer, the filter, the fields and the window, so a rebuild of the same map
   reads it and sends no request; `source.refresh: true` fetches again. More features in the window than the profile's cap: the first cap's
   worth are captured, the record is marked truncated, and the build reports the existing MAP-SVC-005 ("the result is incomplete");
   `source.accept_incomplete: <why>` makes it a WARN. A value-only service (the ACS API), a portal of many layers and a raster service are
   refused with what to do instead.

2. A table of addresses geocoded into points:

       source: {type: geocode, table: venues.csv, address: [street, city, state, zip], provider: census, purpose: venues}

   through geocode.geocode_table: the privacy gate first (MAP-SVC-035: a declared purpose, no column naming a private person), the
   provider's terms (MAP-SVC-036), then the geocoder; unmatched rows are left out and counted (MAP-SVC-037). The points and the geocoding
   record are cached in `captures/geocode/` by the table's SHA-256 and the request, so a rebuild sends nothing; the gate runs on every build.

Both return what map_plan.load_source returns: (gdf, entry, crs_assumed, notes, capture). A note dict may carry `step`, a sentence for the
methods page (the layer's transformations).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402

VECTOR_KINDS = {"point": "point", "points": "point", "multipoint": "point", "line": "line", "lines": "line", "polyline": "line", "linestring": "line",
                "multilinestring": "line", "polygon": "polygon", "polygons": "polygon", "multipolygon": "polygon"}
RASTER_KINDS = ("raster", "image", "grid", "coverage")
FRAME_MARGIN = 0.10          # beyond the extent padding: the frame's own margin around the visible area (map_plan.plan_visible_pad)
MIN_WINDOW_DEG = 0.002       # a window around a single point is at least this wide (about 200 m)
WINDOW_DECIMALS = 4          # the window is rounded outward to 1/10,000 degree, so the same map asks for the same box


class SourceError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME):
        super().__init__(message)
        self.code = code


def _plan_error(message: str, code: int):
    import map_plan as mp
    return mp.PlanError(message, code)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "layer"


# ---------------------------------------------------------------------------------------------------------------- library service entries
_ENTRIES: dict = {"key": None, "by_id": {}}


def _fingerprint() -> tuple:
    """Every entry file's path, size and modification time: reading the library costs about a second, a listing a few milliseconds."""
    import ref_library as rl
    out = []
    for root in (rl.shipped_lib() / "entries", rl.local_lib() / "entries"):
        for p in sorted(root.rglob("*.yaml")) if root.is_dir() else []:
            s = p.stat()
            out.append((str(p), s.st_size, s.st_mtime_ns))
    return tuple(out)


def _entries() -> dict:
    """The library by id (read-only; a local entry of the same id wins, as in ref_fetch), read again only when an entry file changed."""
    import ref_library as rl
    key = _fingerprint()
    if _ENTRIES["key"] == key:
        return _ENTRIES["by_id"]
    out: dict = {}
    by: dict = {}
    for e in rl.all_entries("all"):
        if "id" in e:
            by.setdefault(e["id"], []).append(e)
    for k, hits in by.items():                    # 3.7.0: local, then the person's own sources, then shipped
        out[k] = rl.pick(hits)
    _ENTRIES.update(key=key, by_id=out)
    return out


def service_entry(entry_id) -> dict | None:
    """The library entry (a copy) when it is delivered by a data service (`delivery.mode: service`), else None (unknown ids included)."""
    import copy
    if not entry_id:
        return None
    e = _entries().get(str(entry_id))
    return copy.deepcopy(e) if e and (e.get("delivery") or {}).get("mode") == "service" else None


def layer_kind(entry: dict) -> str | None:
    """point | line | polygon when the entry's service layer holds vector geometry (`delivery.layer_kind`, else `delivery.geometry`), else None."""
    d = entry.get("delivery") or {}
    k = str(d.get("layer_kind") or d.get("geometry") or "").strip().lower().replace("esrigeometry", "")
    return VECTOR_KINDS.get(k)


def _placeholder(layer) -> bool:
    return not layer or str(layer).strip().startswith("(")


def refusal(entry: dict) -> str:
    """Why a service entry cannot be drawn as a layer, and what to do instead."""
    eid = entry["id"]
    d = entry.get("delivery") or {}
    k = str(d.get("layer_kind") or d.get("geometry") or "").strip().lower()
    if k in RASTER_KINDS or str(d.get("protocol") or "").lower() in ("wms", "wmts", "arcgis-imageserver"):
        return (f"library entry '{eid}' is a raster or image service ({d.get('protocol') or k}), not a vector layer: it is not fetched as features. "
                "Use it as a raster (raster-data, terrain-analysis) or a tile background (basemap-render)")
    if d.get("profile") and _placeholder(d.get("layer")):
        return (f"library entry '{eid}' is a portal of many layers (profile {d['profile']}): choose one with geo-service-explore, capture it "
                f"(service_query.py fetch --profile {d['profile']} --layer <layer> --bbox=...) and draw it with source: {{type: service, capture: <capture id>}}")
    if not d.get("profile") or not d.get("layer"):
        return (f"library entry '{eid}' is a data service that supplies values, not geometry: join its values to a boundary layer "
                f"({', '.join(entry.get('pairs_with') or []) or 'a library boundary entry'}) with join:, using the request in its delivery.request")
    return (f"library entry '{eid}' does not say what geometry its service layer holds (delivery.layer_kind: point, line or polygon), "
            "so it cannot be drawn as a layer; capture it with service_query.py fetch and draw the capture")


def load_refusal(entry: dict) -> str:
    """The message for map_plan.load_ref_layer, which reads files: a vector service layer is drawn through a MapSpec layer instead."""
    if layer_kind(entry) and entry.get("delivery", {}).get("profile") and not _placeholder(entry["delivery"].get("layer")):
        return (f"library entry '{entry['id']}' is a layer of a data service (profile {entry['delivery']['profile']}), not a file: draw it as a MapSpec layer "
                f"with source: {{type: ref, id: {entry['id']}}}, which fetches it for the map window into a capture")
    return refusal(entry)


def is_service_layer(ly: dict, entries: dict | None = None) -> bool:
    """A MapSpec layer whose source is a library entry delivered by a data service."""
    src = ly.get("source") or {}
    if src.get("type") != "ref":
        return False
    e = (entries if entries is not None else _entries()).get(str(src.get("id")))
    return bool(e and (e.get("delivery") or {}).get("mode") == "service")


def defer(order: list, spec: dict) -> list:
    """The load order with the library service layers that no other layer's ops name moved to the end, so the layers the window is fitted to
    are loaded first. Draw order is the spec's own and does not change."""
    import mapspec_lint as ml
    named = {r for ly in spec.get("layers") or [] for r in ml.op_layer_refs(ly)}
    refs = [ly for ly in order if (ly.get("source") or {}).get("type") == "ref"]
    if not refs:
        return list(order)
    entries = _entries()
    late = [ly for ly in refs if ly["id"] not in named and is_service_layer(ly, entries)]
    return [ly for ly in order if ly not in late] + late


# ---------------------------------------------------------------------------------------------------------------- the window
def _round_out(b) -> tuple:
    f = 10 ** WINDOW_DECIMALS
    x0, y0, x1, y1 = b
    return (math.floor(x0 * f) / f, math.floor(y0 * f) / f, math.ceil(x1 * f) / f, math.ceil(y1 * f) / f)


def frame_window(wgs, tpl: dict | None, padding_pct: float = 5.0) -> tuple:
    """A lon/lat box that covers what the map frame will show around `wgs`: widened to the frame's shape (the frame fills its rectangle, so a
    tall extent on a landscape sheet shows more to east and west), then the extent padding and the frame margin on every side; rounded outward."""
    x0, y0, x1, y1 = (float(v) for v in wgs)
    if x1 - x0 < MIN_WINDOW_DEG:
        c = (x0 + x1) / 2
        x0, x1 = c - MIN_WINDOW_DEG / 2, c + MIN_WINDOW_DEG / 2
    if y1 - y0 < MIN_WINDOW_DEG:
        c = (y0 + y1) / 2
        y0, y1 = c - MIN_WINDOW_DEG / 2, c + MIN_WINDOW_DEG / 2
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    kx = max(math.cos(math.radians(max(-85.0, min(85.0, cy)))), 0.05)          # ground width of a degree of longitude, relative to latitude
    w, h = (x1 - x0) * kx, (y1 - y0)
    m = (tpl or {}).get("map") or {}
    aspect = float(m.get("w") or 0) / float(m.get("h") or 1) if m.get("w") and m.get("h") else None
    if aspect:
        if w / h < aspect:
            w = h * aspect
        else:
            h = w / aspect
    grow = 1.0 + 2 * (float(padding_pct) / 100.0 + FRAME_MARGIN)
    w, h = w * grow, h * grow
    hw, hh = w / kx / 2, h / 2
    return _round_out((max(cx - hw, -180.0), max(cy - hh, -90.0), min(cx + hw, 180.0), min(cy + hh, 90.0)))


def _bounds4326(gdf):
    if gdf is None or not len(gdf) or gdf.crs is None:
        return None
    g = gdf if gdf.crs.equals("EPSG:4326") else gdf.to_crs("EPSG:4326")
    g = g[g.geometry.notna() & ~g.geometry.is_empty]
    if not len(g):
        return None
    return tuple(float(v) for v in g.total_bounds)


WEB_CONTEXT_WIDEN = 2.0      # 1.19.0: a context layer on a web page is read for twice the map window's width and height


def window(spec: dict, tpl: dict | None, layer: dict, loaded: dict, base: Path) -> tuple:
    """(lon/lat box, what it came from) for a library service layer. `loaded` holds the frames of the layers loaded so far, by id.
    1.19.0: a reference layer (role context) on a web page is read for a wider box than the map window, because a page is
    zoomed out past its first view and roads cut at the window sat entirely under the data; `source.widen` (a factor, 1 for none) sets it
    for any layer."""
    box, why = _window(spec, tpl, layer, loaded, base)
    src = layer.get("source") or {}
    k = src.get("widen")
    if k is None and layer.get("role") == "context" and spec.get("webmap") is not None and not src.get("bbox"):
        k = WEB_CONTEXT_WIDEN
    try:
        k = float(k) if k is not None else 1.0
    except (TypeError, ValueError):
        k = 1.0
    if k > 1.0:
        x0, y0, x1, y1 = box
        cx, cy, hw, hh = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * k / 2, (y1 - y0) * k / 2
        box = _round_out([max(-180.0, cx - hw), max(-85.0, cy - hh), min(180.0, cx + hw), min(85.0, cy + hh)])
        why = f"{why}, widened {k:g} times" + (" for the page's wider views" if src.get("widen") is None else " (source.widen)")
    return box, why


def _window(spec: dict, tpl: dict | None, layer: dict, loaded: dict, base: Path) -> tuple:
    import map_plan as mp
    src = layer.get("source") or {}
    ext = spec.get("extent") or {}
    pad = float(ext.get("padding_pct", 5))
    if src.get("bbox"):
        b = [float(v) for v in src["bbox"]]
        if len(b) != 4 or not (b[0] < b[2] and b[1] < b[3]):
            raise _plan_error(f"layer '{layer['id']}': source.bbox is four numbers, west, south, east, north in degrees", gc.EXIT_USAGE)
        return _round_out(b), "source.bbox"
    # 5.20.0 (run day 2, item 5): a map with a region: is framed by it (as map_plan frames it), so a service layer is read for the region's
    # window. "West Virginia" in the brief and the MapSpec, and the build still asked for a bbox for the BEAD layer.
    reg = mp._BUILD.get("region")
    mode = ext.get("mode", "region" if reg is not None else "fit_layers")
    if mode == "region" and reg is not None:
        return frame_window(reg.frame_bounds, tpl, pad), f"the map's region ({reg.name})"
    if mode == "bbox" and ext.get("bbox"):
        return frame_window(ext["bbox"], tpl, pad), "the map extent (bbox)"
    if mode == "place":
        return frame_window(mp.place_bbox(ext.get("place", "")), tpl, pad), f"the map extent (place {ext.get('place')})"
    if mode == "preset" and ext.get("preset") in mp.PRESET_BBOX:
        return frame_window(mp.PRESET_BBOX[ext["preset"]], tpl, pad), f"the map extent (preset {ext.get('preset')})"
    entries = _entries()
    others = [ly for ly in spec.get("layers") or [] if ly is not layer and not is_service_layer(ly, entries)]
    drawn = [ly for ly in others if ly.get("draw", True) is not False and ly.get("role") in mp.DATA_ROLES]
    parts = []
    for ly in drawn or others:
        gdf = loaded.get(ly["id"])
        if gdf is None:
            gdf = mp.load_source(ly, base)[0]             # not loaded yet (it waits for this layer through its ops): read it for its bounds only
        b = _bounds4326(gdf)
        if b:
            parts.append(b)
    if not parts:
        raise _plan_error(f"layer '{layer['id']}': a library service layer is fetched for the map window, and this map has no other layer to fit; "
                          "give extent: {mode: bbox, bbox: [west, south, east, north]}, extent.place, or source.bbox", gc.EXIT_USAGE)
    wgs = (min(p[0] for p in parts), min(p[1] for p in parts), max(p[2] for p in parts), max(p[3] for p in parts))
    return frame_window(wgs, tpl, pad), "the other layers' extent"


# ---------------------------------------------------------------------------------------------------------------- fetch and cache
def make_http(profile: dict):
    """The guarded client for a fetch (tests replace it)."""
    import service_query as sq
    return sq.make_http(profile)


def cache_root() -> Path:
    return gc.outputs_dir() / "captures" / "ref"


def request_for(entry: dict, src: dict, bbox: tuple, profile: dict) -> dict:
    import service_query as sq
    d = entry["delivery"]
    props = src.get("properties")
    props = [p.strip() for p in props.split(",")] if isinstance(props, str) else (list(props) if props else None)
    cap = int((profile.get("limits") or {}).get("max_total_features") or 200_000)
    return sq.request_from({"profile": d["profile"], "protocol": d.get("protocol") or "arcgis", "layer": d["layer"], "where": src.get("where") or None,
                            "bbox": [float(v) for v in bbox], "srs": "EPSG:4326", "properties": props, "max_features": cap})


def cache_key(entry: dict, req: dict) -> str:
    key = {"id": entry["id"], "rev": entry.get("rev"), **{k: req.get(k) for k in ("profile", "protocol", "layer", "cql_filter", "bbox", "properties", "max_features")}}
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:10]


def cached_record(folder: Path) -> Path | None:
    """The capture record of an earlier fetch of the same request, when its data file is still there."""
    for rp in sorted(folder.glob("*/capture.json")) if folder.is_dir() else []:
        try:
            rec = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        res = rec.get("result") or {}
        p = Path(res.get("path") or "")
        if res.get("path") and (p.is_file() or (rp.parent / p.name).is_file()):
            return rp
    return None


def _mark_truncated(rp: Path, rec: dict, profile: dict, accept: str | None) -> dict:
    """More features in the window than the cap: the capture holds the first cap's worth. It is recorded as truncated (and, when the person
    said why, accepted), so the build's capture lint reports the existing MAP-SVC-005."""
    import service_lint as sl
    rec["truncated"] = True
    note = f"the window holds {rec.get('hits_expected')} features; the profile's cap is {rec.get('received')}: only those were captured"
    if note not in (rec.get("notes") or []):
        rec.setdefault("notes", []).append(note)
    if accept:
        rec["accepted_incomplete"] = str(accept)[:300]
    rec["findings"] = [f for f in (rec.get("findings") or []) if f.get("id") != "MAP-SVC-005"] + [f for f in sl.lint_capture(rec, profile) if f.get("id") == "MAP-SVC-005"]
    rp.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return rec


SPLIT_DEPTH = 2              # 5.24.4 (run 11, item 32.3): a window the host will not answer is read as 2 x 2 boxes, each of those once more
ID_FIELDS = ("objectid", "fid", "gml_id", "id", "globalid")


def kept_containing(entry: dict, req: dict) -> Path | None:
    """5.24.4 (run 11, item 32.3): a capture kept for the same entry, rev, layer, filter and fields whose box holds this one, complete (not
    truncated): the map draws its window from it, and nothing is fetched. A rebuild whose window moved by the page's widening read again."""
    root = cache_root()
    if not root.is_dir():
        return None
    b = req.get("bbox") or []
    if len(b) != 4:
        return None
    same = {k: req.get(k) for k in ("profile", "protocol", "layer", "cql_filter", "properties")}
    best = None
    for rp in root.glob(f"{slug(entry['id'])}-*/*/capture.json"):
        try:
            rec = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        asked = rec.get("asked") or {}
        lib = rec.get("library_kept") or {}
        if lib.get("id") != entry["id"] or lib.get("rev") != entry.get("rev") or rec.get("truncated"):
            continue
        if any(asked.get(k) != v for k, v in same.items() if k not in ("profile",)):
            continue
        kb = asked.get("bbox") or []
        if len(kb) != 4 or not (kb[0] <= b[0] and kb[1] <= b[1] and kb[2] >= b[2] and kb[3] >= b[3]):
            continue
        res = rec.get("result") or {}
        if not res.get("path") or not (Path(res["path"]).is_file() or (rp.parent / Path(res["path"]).name).is_file()):
            continue
        area = (kb[2] - kb[0]) * (kb[3] - kb[1])
        if best is None or area < best[0]:
            best = (area, rp)
    return best[1] if best else None


def _quarters(b) -> list[tuple]:
    x0, y0, x1, y1 = (float(v) for v in b)
    cx, cy = round((x0 + x1) / 2, WINDOW_DECIMALS), round((y0 + y1) / 2, WINDOW_DECIMALS)
    return [(x0, y0, cx, cy), (cx, y0, x1, cy), (x0, cy, cx, y1), (cx, cy, x1, y1)]


def _fetch_split(entry: dict, src: dict, bbox: tuple, folder: Path, req: dict, why: str, *, refresh: bool, http, depth: int) -> tuple[Path, bool]:
    """5.24.4 (run 11, item 32.3): the FEMA host reset a county-wide read (ConnectError, then 500) and the build fetched it again on every
    try. The window is read as four boxes (each paged as usual, kept on its own, so a later try reads only the boxes still missing), and the
    four are joined into one capture for the window, features on a box edge once."""
    import geopandas as gpd
    import pandas as pd
    import geo_io
    subs, cached_all = [], True
    for q in _quarters(bbox):
        rp, cached = fetch(entry, src, q, refresh=refresh, http=http, _depth=depth + 1)
        subs.append(json.loads(rp.read_text(encoding="utf-8")) | {"_rp": str(rp)})
        cached_all = cached_all and cached
    frames = []
    for s in subs:
        res = s.get("result") or {}
        p = Path(res.get("path") or "")
        if not p.is_file():
            p = Path(s["_rp"]).parent / p.name
        if res.get("path") and p.is_file():
            frames.append(geo_io.read(p).gdf)
    g = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=frames[0].crs) if frames else None
    if g is not None and len(g):
        idf = next((c for c in g.columns if str(c).lower() in ID_FIELDS), None)
        if idf is not None:
            g = g.drop_duplicates(subset=[idf]).reset_index(drop=True)
        else:
            g = g.loc[~g.geometry.to_wkb().duplicated()].reset_index(drop=True)
    out = folder / "split"
    out.mkdir(parents=True, exist_ok=True)
    result = None
    if g is not None and len(g):
        dp = out / "joined.gpkg"
        geo_io.gpkg_write(g, dp, layer="joined")
        result = {"path": str(dp), "format": "gpkg", "sha256": hashlib.sha256(dp.read_bytes()).hexdigest(), "features": int(len(g)),
                  "bbox": [float(v) for v in g.total_bounds], "crs": str(subs[0].get("result", {}).get("crs") or "EPSG:4326"),
                  "fields": [c for c in g.columns if c != "geometry"]}
    first = subs[0]
    rec = {k: v for k, v in first.items() if not k.startswith("_")}
    rec.update({"id": f"{first.get('id', 'capture')}-split", "asked": {**(first.get("asked") or {}), "bbox": list(bbox)},
                "request": {**(first.get("request") or {}), "bbox": list(bbox)},
                "hits_expected": sum(int(s.get("hits_expected") or 0) for s in subs) if all(s.get("hits_expected") is not None for s in subs) else None,
                "received": sum(int(s.get("received") or 0) for s in subs), "truncated": any(s.get("truncated") for s in subs),
                "pages": [p_ for s in subs for p_ in s.get("pages") or []], "calls": [c for s in subs for c in s.get("calls") or []],
                "result": result, "findings": [f for s in subs for f in s.get("findings") or []],
                "notes": [f"the host did not answer the read of the whole window ({why}); it was read as 4 boxes and joined, "
                          f"{len(g) if g is not None else 0} feature(s), each once"] + [n for s in subs for n in s.get("notes") or []],
                "split": {"boxes": [list(q) for q in _quarters(bbox)], "depth": depth + 1, "captures": [s["_rp"] for s in subs]},
                "library_kept": {"id": entry["id"], "rev": entry.get("rev")}})
    rp = out / "capture.json"
    rp.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return rp, cached_all


def fetch(entry: dict, src: dict, bbox: tuple, *, refresh: bool = False, http=None, _depth: int = 0) -> tuple[Path, bool]:
    """(capture record path, came from the cache). Raises SourceError for a refusal, a service failure or a BLOCK finding."""
    import ogc_http as oh
    import service_query as sq
    d = entry["delivery"]
    try:
        profile = sq.need_mcp_profile(d["profile"])
    except FileNotFoundError as ex:
        raise SourceError(f"library entry '{entry['id']}' names the service profile '{d['profile']}', which is neither shipped nor saved: {ex}", gc.EXIT_USAGE)
    except oh.Refusal as ex:
        raise SourceError(f"{ex.rule or 'MAP-SVC-019'} library entry '{entry['id']}': the profile '{d['profile']}' cannot be used by the plugin's client: {ex}", gc.EXIT_REFUSED)
    try:
        req = request_for(entry, src, bbox, profile)
    except oh.Refusal as ex:                             # 5.24.4 (item 32.4): a where the service cannot be sent is refused before any request
        raise SourceError(f"{ex.rule or 'MAP-SVC-038'} library entry '{entry['id']}': source.where: {ex}", gc.EXIT_REFUSED)
    folder = cache_root() / f"{slug(entry['id'])}-{cache_key(entry, req)}"
    if not refresh:
        hit = cached_record(folder)
        if hit is not None:
            rec = json.loads(hit.read_text(encoding="utf-8"))
            accept = str(src["accept_incomplete"])[:300] if src.get("accept_incomplete") else None
            if rec.get("truncated") and rec.get("accepted_incomplete") != accept:     # the MapSpec's acceptance changed; the data did not
                rec.pop("accepted_incomplete", None)
                _mark_truncated(hit, rec, profile, accept)
            return hit, True
        held = kept_containing(entry, req) if _depth == 0 else None
        if held is not None:                              # 5.24.4 (item 32.3): a kept read of a wider window serves this one
            return held, True
    folder.mkdir(parents=True, exist_ok=True)
    try:
        r = sq.capture(http or make_http(profile), profile, req, outroot=folder, resume=not refresh)
    except oh.Refusal as ex:
        raise SourceError(f"{ex.rule or 'MAP-SVC-020'} library entry '{entry['id']}': {ex}", gc.EXIT_REFUSED)
    except oh.ServiceError as ex:
        if _depth < SPLIT_DEPTH and (bbox[2] - bbox[0]) > 2 * 10 ** -WINDOW_DECIMALS and (bbox[3] - bbox[1]) > 2 * 10 ** -WINDOW_DECIMALS:
            return _fetch_split(entry, src, tuple(bbox), folder, req, f"{ex.rule or 'MAP-SVC-013'}: {str(ex)[:120]}", refresh=refresh, http=http, depth=_depth)
        raise SourceError(f"{ex.rule or 'MAP-SVC-013'} library entry '{entry['id']}': the service did not answer the fetch for the map window"
                          + (f" (read as {4 ** _depth} boxes)" if _depth else "") + f": {ex}", gc.EXIT_SERVICE)
    rec = r.get("record")
    blocks = [f for f in r.get("findings") or [] if f.get("severity") == "BLOCK"]
    if rec is None:
        f0 = blocks[0] if blocks else {"id": "MAP-SVC-013", "message": "no capture was made"}
        raise SourceError(f"{f0['id']} library entry '{entry['id']}': {f0['message']}", gc.EXIT_LINT)
    rp = Path(r["record_path"])
    if rec.get("result") and rec.get("library_kept") is None:   # 5.24.4 (item 32.3): which entry and rev this read was for, for a later window
        rec["library_kept"] = {"id": entry["id"], "rev": entry.get("rev")}
        rp.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    if rec.get("hits_expected") is not None and (rec.get("received") or 0) < rec["hits_expected"]:
        rec = _mark_truncated(rp, rec, profile, src.get("accept_incomplete"))
    hard = [f for f in blocks if f.get("id") not in ("MAP-SVC-005", "MAP-SVC-012")]
    if hard:
        raise SourceError(f"{hard[0]['id']} library entry '{entry['id']}': {hard[0]['message']}", gc.EXIT_LINT)
    if not rec.get("result"):
        raise SourceError(f"library entry '{entry['id']}': nothing of the layer lies in the map window {list(bbox)}"
                          + (f" with {src['where']}" if src.get("where") else "") + "; check the window or the filter", gc.EXIT_USAGE)
    return rp, False


def load_service_layer(layer: dict, base: Path, window_fn=None):
    """A `source: {type: ref, id: <service entry>}` layer -> (gdf, entry, False, notes, capture record)."""
    import map_plan as mp
    lid = layer["id"]
    src = layer["source"]
    e = service_entry(src.get("id"))
    if e is None:
        raise mp.PlanError(f"MAP-REF-001: the reference library has no service entry '{src.get('id')}'", gc.EXIT_USAGE)
    st = e.get("status")
    if st in ("blocked", "retired", "draft"):
        why = (e.get("blocked") or {}).get("why") if st == "blocked" else None
        raise mp.PlanError(f"MAP-REF-002: library entry '{e['id']}' is {st}" + (f": {why}" if why else "; it carries no verified service layer"), gc.EXIT_REFUSED)
    kind = layer_kind(e)
    if not kind or _placeholder((e.get("delivery") or {}).get("layer")) or not (e.get("delivery") or {}).get("profile"):
        raise mp.PlanError(f"layer '{lid}': {refusal(e)}", gc.EXIT_REFUSED)
    if window_fn is None:
        raise mp.PlanError(f"layer '{lid}': a library service layer is fetched for the map window, which only a map build knows", gc.EXIT_USAGE)
    import licence_ack as la                               # 5.2.0: a service layer under a third party's terms (WDPA) asks them first, as a file does
    if la.required(e) and la.current(la.key_for(e, src.get("variant") if isinstance(src.get("variant"), str) else None)) is None:
        raise mp.PlanError(f"MAP-LIC-018: layer '{lid}': {la.refusal(e)}", gc.EXIT_REFUSED)
    bbox, why = window_fn()
    preset = None
    if src.get("preset"):                                  # 5.11.0 (B6): a filter the entry names (PAD-US parks)
        preset = ((e.get("delivery") or {}).get("presets") or {}).get(str(src["preset"]))
        if preset is None:
            have = ", ".join((e.get("delivery") or {}).get("presets") or {}) or "none"
            raise mp.PlanError(f"layer '{lid}': library entry {e['id']} has no preset '{src['preset']}' (presets: {have})", gc.EXIT_USAGE)
        if preset.get("where"):
            src = {**src, "where": f"({preset['where']})" + (f" AND ({src['where']})" if src.get("where") else "")}
    try:
        rp, cached = fetch(e, src, bbox, refresh=bool(src.get("refresh")))
    except SourceError as ex:
        raise mp.PlanError(f"layer '{lid}': {ex}", ex.code)
    gdf, _none, _assumed, notes, rec = mp.load_capture({"id": lid, "source": {"type": "service", "capture": str(rp)}}, base)
    rec["library_entry"] = {"id": e["id"], "rev": e.get("rev")}
    where = f" where {src['where']}" if src.get("where") else ""
    how = "read from the capture made on an earlier build; no request was sent" if cached else "fetched for this map"
    step = (f"library entry {e['id']} rev {e.get('rev')}: layer {e['delivery']['layer']} of the {e['delivery']['profile']} service{where}, inside the box "
            f"{', '.join(f'{v:g}' for v in bbox)} (lon/lat; {why}); {how}")
    notes = list(notes) + [{"id": "IO", "sev": "INFO", "message": step, "step": step}]
    if preset is not None and len(gdf):
        gdf, pnote = apply_preset(gdf, preset, str(src["preset"]))
        notes.append({"id": "IO", "sev": "INFO", "message": pnote, "step": pnote})
    if kind and len(gdf):
        got = mp.geom_kind(gdf)
        if got != kind:
            notes.append({"id": "IO", "sev": "WARN", "message": f"the entry says the layer holds {kind}s, the capture holds {got}s"})
    return gdf, e, False, notes, rec


def apply_preset(gdf, preset: dict, name: str):
    """5.11.0 (B6): what an entry's preset keeps once the service's filter (`where`) has run: names that match
    `drop_names` (a regular expression) or are codes only (`drop_code_names`) left out, rows whose `drop_field` holds a `drop_values` value
    left out, pieces of one name dissolved (`dissolve_by`), and areas under `min_acres` dropped. -> (gdf, the step said in one line)."""
    import re as _re
    n0 = len(gdf)
    g = gdf
    nm = preset.get("name_field")
    if nm and nm in g.columns:
        if preset.get("drop_names"):
            g = g[~g[nm].fillna("").astype(str).str.contains(_re.compile(preset["drop_names"], _re.I))]
        if preset.get("drop_code_names"):
            g = g[~g[nm].fillna("").astype(str).str.match(preset["drop_code_names"])]
    for fld, vals in (preset.get("drop_values") or {}).items():
        if fld in g.columns:
            g = g[~g[fld].isin(list(vals))]
    g = g.copy()
    g["geometry"] = g.geometry.make_valid()
    if preset.get("dissolve_by") and preset["dissolve_by"] in g.columns and len(g):
        by = preset["dissolve_by"]
        g[by] = g[by].fillna(preset.get("unnamed") or "Unnamed").astype(str).str.strip()
        keep = {c: "first" for c in g.columns if c not in (by, g.geometry.name)}
        g = g.dissolve(by=by, as_index=False, aggfunc=keep).explode(index_parts=False).reset_index(drop=True)
        g = g[g.geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    if preset.get("min_acres") and len(g):
        gm = g.to_crs(g.estimate_utm_crs())
        g = g[(gm.geometry.area / 4046.856).to_numpy() >= float(preset["min_acres"])]
    return g, (f"preset '{name}': {len(g):,} of {n0:,} features kept ({preset.get('note') or 'the entry says what it keeps'})")


def entry_provenance(p: dict, e: dict) -> dict:
    """The library entry's part of a service layer's provenance (source, vintage, license, attribution, library_ref and rev); the capture adds
    when and how it was fetched (map_plan.capture_provenance only fills what is still missing)."""
    src = e.get("source") or {}
    lic = e.get("license") or {}
    p.setdefault("source", f"{src.get('publisher', '')}, {src.get('product', e.get('title', ''))}".strip(", "))
    p.setdefault("url", src.get("url"))
    if (e.get("vintage") or {}).get("current"):
        p.setdefault("vintage", e["vintage"]["current"])
    if lic.get("class"):
        p.setdefault("license", lic["class"])
    if lic.get("attribution_text"):
        p.setdefault("attribution", lic["attribution_text"])
    p["library_ref"] = e["id"]
    p["library_rev"] = e.get("rev")
    return p


# ---------------------------------------------------------------------------------------------------------------- geocoded tables
GEOCODE_OPTS: dict = {}       # extra keywords for geocode.geocode_table (tests pass a transport and a resolver)


def geocode_root() -> Path:
    return gc.outputs_dir() / "captures" / "geocode"


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_geocode(layer: dict, base: Path):
    """A `source: {type: geocode, table, address, provider, purpose, ...}` layer -> (points in EPSG:4326, None, False, notes, None)."""
    import geo_io
    import geocode as gcd
    import map_plan as mp
    lid = layer["id"]
    src = layer["source"]
    if not src.get("table"):
        raise mp.PlanError(f"layer '{lid}': a geocode source needs table: (a CSV, TSV or XLSX of addresses beside the MapSpec)", gc.EXIT_USAGE)
    p = Path(str(src["table"]))
    p = p if p.is_absolute() else base / p
    if not p.is_file():
        raise mp.PlanError(f"layer '{lid}': table not found: {src['table']}", gc.EXIT_USAGE)
    provider = str(src.get("provider") or "census").strip().lower()
    purpose = src.get("purpose")
    country = str(src.get("country") or "us")
    terms = bool(src.get("terms_acknowledged"))
    id_col = src.get("id_column")
    try:
        df = gcd.read_table(p, src.get("sheet"))
        cols = gcd.address_columns(df, src.get("address"))
        if id_col and id_col not in df.columns:
            raise gcd.GeocodeError(f"id_column '{id_col}' is not a column of {p.name}")
        blocks = [f for f in gcd.gate(df, cols, purpose, provider, terms, country) if f["severity"] == "BLOCK"]
    except gcd.GeocodeError as ex:
        raise mp.PlanError(f"layer '{lid}': geocode: {ex}", gc.EXIT_USAGE)
    if blocks:                                                   # the privacy gate and the terms run on every build, cached or not
        raise mp.PlanError(f"layer '{lid}': geocoding refused: " + "; ".join(f"{f['id']} {f['message']}" for f in blocks), gc.EXIT_REFUSED)
    sha = _sha256_file(p)
    key = hashlib.sha256(json.dumps({"sha256": sha, "address": cols, "provider": provider, "purpose": purpose, "country": country, "id_column": id_col},
                                    sort_keys=True).encode()).hexdigest()[:10]
    out = geocode_root() / f"{slug(p.stem)}-{key}.gpkg"
    rec_p = out.with_suffix(".geocode.json")
    cached = out.is_file() and rec_p.is_file() and not src.get("refresh")
    if cached:
        try:
            report = json.loads(rec_p.read_text(encoding="utf-8"))
            gdf = geo_io.read(out).gdf
        except (OSError, ValueError, geo_io.GeoIOError):
            cached = False
    if not cached:
        try:
            gdf, report = gcd.geocode_table(df, cols, provider, purpose, country, terms, id_col=id_col, **GEOCODE_OPTS)
        except gcd.GeocodeRefused as ex:
            raise mp.PlanError(f"layer '{lid}': geocoding refused: " + "; ".join(f"{f['id']} {f['message']}" for f in ex.findings), gc.EXIT_REFUSED)
        except gcd.GeocodeError as ex:
            raise mp.PlanError(f"layer '{lid}': geocode: {ex}", gc.EXIT_USAGE)
        except Exception as ex:  # noqa: BLE001 - a network or service failure while geocoding
            raise mp.PlanError(f"layer '{lid}': the {provider} geocoder did not answer: {str(ex)[:200]}", gc.EXIT_SERVICE)
        report.update({"input": p.name, "input_sha256": sha, "result": out.name})
        gcd.write_points(gdf, out)
        rec_p.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    kept = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    if not len(kept):
        raise mp.PlanError(f"layer '{lid}': the {provider} geocoder matched none of the {report.get('rows')} addresses in {p.name}; check the address columns ({', '.join(cols)})", gc.EXIT_USAGE)
    rate = report.get("match_rate")
    step = (f"geocoded {report.get('matched')} of {report.get('rows')} addresses from {p.name} (SHA-256 {sha[:16]}) with the {provider} geocoder "
            f"(purpose: {purpose}; columns {', '.join(cols)}); {report.get('unmatched_total', 0)} unmatched row(s) left out"
            + (f"; match rate {rate * 100:.0f} percent" if isinstance(rate, (int, float)) else "")
            + ("; read from the geocoding record of an earlier build, no request was sent" if cached else ""))
    notes = [{"id": "IO", "sev": "INFO", "message": step, "step": step}]
    for f in report.get("findings") or []:
        if f.get("severity") in ("WARN", "BLOCK"):
            notes.append({"id": f.get("id"), "sev": "WARN", "message": f"{f.get('id')} {f.get('message')}"})
    prov = layer.setdefault("provenance", {})                    # in memory only: the layer's provenance names the table and the geocoder
    if isinstance(prov, dict):
        prov.setdefault("source", f"{p.name}, geocoded with the {provider} geocoder")
        prov.setdefault("attribution", report.get("attribution"))
        prov.setdefault("license", "supplied by the user; " + ("ODbL 1.0 (geocoded positions)" if provider == "nominatim" else "positions public domain (U.S. Census Bureau)"))
        prov.setdefault("retrieved_at", str(report.get("finished_at") or "")[:10] or None)
    return kept, None, False, notes, None
