#!/usr/bin/env python3
"""atlas: one map per value of a field, from one MapSpec, with the same classes in every map and one combined PDF (spec 7.2 map-atlas-run, MAP-CART-014).

    atlas.py plan  MAP.yaml --layer ID --field COL [--mode filter|focus] [--values a,b,c] [--max-maps 60]
    atlas.py build MAP.yaml --layer ID --field COL --out DIR [--formats pdf,png,svg] [--no-shared-classes] [--no-index] [--contact-sheet] [--strict]
    atlas.py plan|build MAP.yaml --layer ID --by time [--field DATECOL] [--unit auto|year|quarter|month|day|hour] [--cumulative] [--animate gif,mp4]

by time (M15): one map per period of the layer's `time_field` (or --field), in time order, every page on the whole data's frame with the period as
the large frame label under the title; `--cumulative` draws everything up to the period with the period's own features larger, in the next palette
colour, and the features still planned as small grey dots (`planned: false` leaves those out). `--animate gif,mp4` adds the animation stage.

The iterated layer is the one named by `layer`; `field` is a column of that layer (a boundary's STUSPS, a site list's vendor). One map is made per distinct value, or per value in `values`.

  mode filter  the layer shows only the features whose field equals the value (one vendor's sites, one state's counties); the extent follows the data
  mode focus   the layer keeps every feature and the extent is fitted to the value's features, so the others stay as context (one market among all markets)

5.24.0 (spec one-contract W1, W2, W5): `atlas.py build` ends in the atlas's own result record, `<id>-atlas.result.json` beside the combined PDF
(in --out when the atlas stopped before it was packaged), written by deliver.finish: its files one by one (the combined PDF first, the contact
sheet, the pages, the index), the pages' checks merged with the atlas's own (the combined PDF, the index pages and the contact sheet read
back), one deviations block, each put-back said once with its number of pages, the atlas's terms register; `--strict` leaves no files. The
answer on stdout keeps `ok`, `deliverable` and `findings` and adds `files` and `result_file`; the last line on stderr is `result file: <path>`.

Shared classes (default on): a numeric classified layer takes its class edges from ALL the data, not from each map's subset, so a color means the same thing on every page and the legend
is identical (MAP-CART-014). Turn it off with `shared_classes: false` only when each map is meant to stand alone; the index page then says the maps are not comparable.

Findings
  MAP-ATL-001 BLOCK  the layer or the field is missing, or the field has no values
  MAP-ATL-002 BLOCK  more maps than max_maps (a typo guard: name `values` or raise `max_maps`)
  MAP-ATL-003 WARN   values left out (listed in `values:` but absent from the data)
  MAP-ATL-004 INFO   a tile basemap is not used in an atlas; the bundled basemap is drawn
  MAP-ATL-005 BLOCK  one map cannot be built (the value is named; fix it, or leave the value out with values=)
  MAP-ATL-006 INFO   shared classes were not applied (no numeric classified layer, or one class holds a single value)
  MAP-ATL-007 BLOCK  the combined PDF does not have the pages it should
  MAP-ATL-008 BLOCK  by time: the time field cannot be read as dates, years, months, quarters or named periods (WARN when only some values fail,
                     INFO for features with no value: those are on no page)
  MAP-ATL-009 INFO   by time: periods between the first and the last hold nothing and get no page; or a cumulative atlas leaves the layer's classes out
  MAP-CART-014 BLOCK maps of one atlas have different class edges or colors although shared classes were asked for
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import budget  # noqa: E402
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402
import limits  # noqa: E402
import text_lint  # noqa: E402
from display import frame as framing  # noqa: E402
from display import record as display_record  # noqa: E402
from display import shared as shared_classes  # noqa: E402

DEFAULT_MAX = 60
HARD_MAX = 300
ROWS_PER_PAGE = 36
# 5.24.0 (spec one-contract W1; audits RM-01, L-10, RM-16): the last atlas run in this process: its pages (build_all), its index pages and
# its contact sheet as drawn (index_pages, contact_sheet). atlas.build reads it after the pipeline returns, to check the atlas's own files
# and write the atlas's one record.
_LAST_RUN: dict = {}


class AtlasError(ValueError):
    def __init__(self, message: str, fid: str = "MAP-ATL-001"):
        super().__init__(message)
        self.fid = fid


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def slug(v) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", gc.ascii_fold(str(v).strip())).strip("-")
    if len(s) > 40 and s[40] != "-" and "-" in s[20:40]:
        return s[:40].rsplit("-", 1)[0]                   # 5.23.3: cut at a word, never inside one
    return s[:40].rstrip("-") or "map"


def values_of(text: str) -> list[str]:
    """The values of --values: parted by commas, by semicolons when a value holds a comma ("Boston-Cambridge-Newton, MA-NH")."""
    return [v.strip() for v in str(text).split(";" if ";" in str(text) else ",") if v.strip()]


def values_text(vals: list) -> str:
    """The same values written back so that values_of reads them."""
    return "; ".join(vals) + ";" if any("," in v for v in vals) else ",".join(vals)


def norm_options(opt: dict) -> dict:
    o = dict(opt or {})
    vals = o.get("values")
    if isinstance(vals, str):
        vals = values_of(vals)
    mode = str(o.get("mode") or "filter")
    if mode not in ("filter", "focus"):
        raise AtlasError("mode is filter or focus")
    try:
        mx = int(o.get("max_maps") or DEFAULT_MAX)
    except (TypeError, ValueError):
        raise AtlasError("max_maps is a whole number")
    by = str(o.get("by") or "field").lower()
    by = {"region": "regions", "region-list": "regions", "state": "admin1", "province": "admin1", "county": "admin2", "district": "admin2", "cells": "h3"}.get(by, by)
    if by not in ("field", "time") + SPATIAL_BY:
        raise AtlasError("by is field (one map per value), time (one map per period of the layer's time_field), admin1 or admin2 (one map per area of "
                         "the region), regions (one map per named region in values=) or h3 (one map per H3 cell at resolution=)")
    cum = _flag(o.get("cumulative"), False)
    planned = _flag(o.get("planned"), cum)
    return {"layer": o.get("layer"), "field": o.get("field"), "values": vals, "mode": mode, "max_maps": min(mx, HARD_MAX),
            "pages": int(o["pages"]) if o.get("pages") else None,
            "shared_classes": o.get("shared_classes") is not False, "index_page": o.get("index_page") is not False,
            # 5.11.0 (C14): title_value false keeps the map's own title on every page; subtitle puts the value in the subtitle
            "title": o.get("title") or ("{title}" if by == "time" or _title_value(o) != "title" else "{title}, {value}"),
            "title_value": _title_value(o),
            "by": by, "cumulative": cum, "unit": str(o.get("unit") or "auto"), "planned": planned, "labels": dict(o.get("labels") or {}),
            "later_label": o.get("later_label"),             # 5.20.0 (run day 1, item 1): the name of the features still to come
            # 1.12.0: keep the MapSpec's tile basemap, prepared per page extent. 5.20.0 (run day 1, item 1): None (not said) keeps the job's own
            # prepared composite when the pages share its extent; false draws the bundled basemap
            "tiles": _flag(o.get("tiles"), None),
            "animate": _list(o.get("animate")), "animate_sizes": _list(o.get("animate_sizes")) or ["square", "slide"],
            "hold": float(o["hold"]) if o.get("hold") else None, "last_hold": float(o.get("last_hold") or 3.0),
            "contact_sheet": _flag(o.get("contact_sheet"), False),
            "region": o.get("region"), "resolution": int(o.get("resolution") or 4),
            # 5.9.0: by time over a picture: each period's dates for the imagery layer, and a table of each period's figures for its text
            "dates": o.get("dates"), "years": o.get("years"), "season": o.get("season"), "skip": o.get("skip") or [], "dates_from": o.get("dates_from"),
            "table": o.get("table"), "table_key": o.get("table_key")}


SPATIAL_BY = ("admin1", "admin2", "regions", "h3")       # 3.1.0 (G-05): one map per area, whatever the country


def _flag(v, default: bool) -> bool:
    if v is None:
        return default
    return str(v).lower() in ("true", "1", "yes", "on") if isinstance(v, str) else bool(v)


def _list(v) -> list[str]:
    if v in (None, False, "", "none"):
        return []
    if v is True:
        return ["gif", "mp4"]
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x) for x in v]


# ---------------------------------------------------------------------------------------------------------------- discovery
def _title_value(o: dict) -> str:
    """5.11.0 (C14): where a page's value goes: title (the default), subtitle, or nowhere (title_value: false)."""
    v = o.get("title_value", True)
    if v is False or str(v).lower() in ("false", "off", "no", "none"):
        return "none"
    return "subtitle" if str(v).lower() == "subtitle" else "title"


def title_value(value, base_title) -> str:
    """5.24.0 (spec one-contract W6; audit PAR-16): the value set into a Title Case title is written in Title Case too. "Event Rate by Grid
    Cell, rural" tripped the title rule (MAP-TEXT-010) on every page of an atlas the plugin titled itself; a title the person wrote in
    another case keeps the value as the data has it."""
    v = str(value)
    t = str(base_title or "").strip()
    if not t or not text_lint.is_title_case(t):
        return v
    return text_lint.ap_title_case(v)


def _value_in_subtitle(title: dict, o: dict, value) -> None:
    if o.get("title_value") == "subtitle":
        title["subtitle"] = str(value)


def discover(spec_path, opt: dict) -> dict:
    """Read the data the plan would draw and decide the values and, for shared classes, the edges. Changes nothing."""
    d = _discover(spec_path, opt)
    n = d["options"].get("pages")
    if n and len(d["values"]) > n:              # the first pages alone, in the classes and the frame of the whole atlas
        d["values"] = d["values"][:n]
        d["counts"] = {v: c for v, c in d["counts"].items() if v in d["values"]}
    _job_tiles(spec_path, d)
    return d


def _job_tiles(spec_path, d: dict) -> None:
    """5.20.0 (run day 1, item 1): the job's draft was drawn over a prepared tile composite (an Esri composite made by basemap_tiles for the
    map's own id), and every atlas page and every frame of the rollout animation dropped it for the bundled basemap, so the TERMS register
    lost the provider too. When tiles= is not said, the pages share one extent (by field in filter mode, by time) and that composite is there
    and matches the MapSpec's provider and style, every page reads it (`prepared_as` the job's key) and is framed on the composite's own
    window, so nothing is fetched and the composite covers every page. tiles=false still draws the bundled basemap."""
    o = d.get("options") or {}
    if not d.get("tiles") or o.get("tiles") is not None or o.get("by") in SPATIAL_BY or (o.get("by") != "time" and o.get("mode") == "focus"):
        return
    import basemap_render as br
    spec = gc.load_mapspec(Path(spec_path))
    bm = br.basemap_block(spec)
    key = str(bm.get("prepared_as") or spec.get("id") or "")
    rec = br.load_prepared(key) if key else None
    if not rec or "error" in rec or rec.get("provider") != bm.get("provider") or (bm.get("style") and rec.get("style") and bm["style"] != rec["style"]):
        return
    import layout as lo
    import map_plan as mp
    try:                                                 # the draft's own frame: what the composite was made round (with a tenth to spare)
        plan = mp.prepare(str(spec_path))
        vis = lo.Frame.fit(lo.rect_of(plan.tpl["map"]), plan.extent, framing.padding(plan.spec)).visible
        win = list(mp._wgs84_of_box(plan, vis))
    except Exception:  # noqa: BLE001 - the composite's own window, less the tenth it was read with
        b = [float(x) for x in rec["bbox_wgs84"]]
        win = [b[0] + (b[2] - b[0]) / 12, b[1] + (b[3] - b[1]) / 12, b[2] - (b[2] - b[0]) / 12, b[3] - (b[3] - b[1]) / 12]
    d["job_tiles"] = {"key": key, "bbox": win, "provider": rec.get("provider"), "attribution": rec.get("attribution")}
    d["findings"] = [f for f in d["findings"] if f["id"] != "MAP-ATL-004"] + [
        finding("MAP-ATL-004", "INFO", f"the job's prepared '{rec.get('provider')}' tile composite is kept on every page and frame (one extent, nothing "
                "fetched); tiles=false draws the bundled basemap")]


def _keep_job_tiles(s: dict, disc: dict) -> bool:
    """5.20.0 (run day 1, item 1): a page reads the job's composite and shows its window (a hair inside it, so the window the build fits to the
    page's shape stays inside the composite)."""
    jt = disc.get("job_tiles")
    if not jt:
        return False
    b = jt["bbox"]
    ex, ey = (b[2] - b[0]) * 0.002, (b[3] - b[1]) * 0.002
    s["basemap"] = {**(s["basemap"] if isinstance(s.get("basemap"), dict) else {"provider": jt["provider"]}), "prepared_as": jt["key"]}
    s["extent"] = {"mode": "bbox", "bbox": [b[0] + ex, b[1] + ey, b[2] - ex, b[3] - ey], "padding_pct": 0}
    return True


def _discover(spec_path, opt: dict) -> dict:
    import map_plan as mp
    o = norm_options(opt)
    if o["by"] == "time":
        raw = gc.load_mapspec(Path(spec_path))
        rl = _picture_layer(raw, o)
        if rl is not None:
            return _discover_picture_time(Path(spec_path), raw, rl, o)
        sl = _stack_layer(Path(spec_path), raw, o)
        if sl is not None:
            return _discover_stack_time(Path(spec_path), raw, sl, o)
    try:
        plan = mp.prepare(spec_path)
    except mp.PlanError as ex:
        # 5.24.2 (run 10, item 30.6b): the first line is only "the MapSpec has blocking problems:"; the problems are the lines after it
        lines_ = [x.strip() for x in str(ex).splitlines() if x.strip()]
        msg = lines_[0] if len(lines_) < 2 else lines_[0].rstrip(":") + ": " + "; ".join(x.lstrip("-* ") for x in lines_[1:6])
        raise AtlasError(msg[:900], "MAP-ATL-001")
    layers = {l.id: l for l in plan.layers}
    if not o["layer"]:
        cand = [l.id for l in plan.layers if l.role in ("choropleth", "points", "polygons", "proportional", "lines")]
        if len(cand) == 1:
            o["layer"] = cand[0]
        else:
            raise AtlasError(f"say which layer to iterate with layer= (layers: {', '.join(layers)})")
    if o["layer"] not in layers:
        raise AtlasError(f"the MapSpec has no layer '{o['layer']}' (layers: {', '.join(layers)})")
    lay = layers[o["layer"]]
    g = lay.gdf
    if o["by"] == "time":
        return _discover_time(plan, lay, o)
    if o["by"] in SPATIAL_BY:
        return _discover_units(plan, lay, o)
    if not o["field"] and not o["values"] and not (opt or {}).get("by") and lay.spec.get("time_field"):
        o.update(by="time", title=(opt or {}).get("title") or "{title}")        # the layer says how it is stepped through: a page per period
        d = _discover_time(plan, lay, o)
        d["findings"].append(finding("MAP-ATL-009", "INFO", f"one page per {d['time']['word']} of '{lay.spec['time_field']}', the layer's time_field (as --by time); field= pages by another column"))
        return d
    if not o["field"] or o["field"] not in g.columns:
        cols = ", ".join(c for c in g.columns if c != g.geometry.name)
        raise AtlasError(f"say which column to iterate with field= (columns of '{lay.id}': {cols})")
    series = g[o["field"]].dropna().astype(str).str.strip()
    series = series[series != ""]
    if series.empty:
        raise AtlasError(f"'{o['field']}' has no values to iterate")
    present = sorted(series.unique(), key=lambda s: (s.lower(), s))
    fs = []
    if o["values"]:
        want = [str(v) for v in o["values"]]
        missing = [v for v in want if v not in present]
        if missing:
            fs.append(finding("MAP-ATL-003", "WARN", f"{len(missing)} value(s) are not in '{o['field']}' and were left out: {', '.join(missing[:10])}", missing))
        values = [v for v in want if v in present]
        if not values:
            raise AtlasError(f"none of the values are in '{o['field']}' (it holds, for example: {', '.join(present[:6])})")
    else:
        values = present
    if len(values) > o["max_maps"]:
        raise AtlasError(f"{len(values)} values would make {len(values)} maps, more than max_maps={o['max_maps']}; name the values you want with values= or raise max_maps", "MAP-ATL-002")
    of = g[o["field"]].astype(str).str.strip()
    counts = {v: int((of == v).sum()) for v in values}
    shared = _shared(o, plan, lay, fs, of.isin(values) if o["mode"] == "filter" else None)
    g, wider = _whole_values(spec_path, plan, lay, o["field"], values)
    if wider:
        of = g[o["field"]].astype(str).str.strip()
        counts = {v: int((of == v).sum()) for v in values}
        fs.append(finding("MAP-ATL-003", "INFO", f"{', '.join(wider[:6])}: the area runs past the region the MapSpec names, so its page is framed on the whole of it", wider))
    tiles = (plan.spec.get("basemap") or {}).get("provider") not in (None, "none", "bundled")
    if tiles and not o.get("tiles"):
        fs.append(finding("MAP-ATL-004", "INFO", "a tile basemap is prepared for one extent, so an atlas draws the bundled basemap instead; "
                          "tiles=true keeps it (one composite per page extent, inside the provider's tile caps)"))
    return {"options": o, "layer": lay.id, "role": lay.role, "field": o["field"], "values": values, "counts": counts, "shared": shared, "findings": fs, "tiles": tiles,
            "base_title": text_lint.title_text(plan.spec), "base_id": str(plan.spec["id"]), "gdf": g, "wider": wider}


def _whole_values(spec_path, plan, lay, field: str, values: list) -> tuple:
    """(the layer's features, the values whose area runs past the MapSpec's region). A map of a state draws the state's features only, so the page of
    a metropolitan area that crosses its line was framed on the part inside: 35 of Providence's 116 ZIP codes, the city itself off the page. A value
    takes the features of its name beside those inside, not its namesakes across the country."""
    import map_plan as mp
    import pandas as pd
    import shapely
    g = lay.gdf
    if not plan.spec.get("region") or lay.kind not in ("polygon", "point", "line"):
        return g, []
    spec = copy.deepcopy(plan.spec if isinstance(plan.spec, dict) else {})
    try:
        spec = gc.load_mapspec(Path(spec_path))
        _abs_paths(spec, Path(spec_path).parent)
        spec.pop("region", None)
        spec["extent"] = {"mode": "fit_layers"}
        spec["layers"] = [ly for ly in spec["layers"] if ly.get("id") == lay.id]
        spec["labels"] = []
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "whole.yaml"
            import yaml
            p.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
            full = next(l for l in mp.prepare(p).layers if l.id == lay.id).gdf
    except Exception:  # noqa: BLE001 - the pages stay on the region's features
        return g, []
    if field not in full.columns or len(full) <= len(g):
        return g, []
    full = gk.project(full, g.crs) if full.crs != g.crs else full
    rows, wider = [], []
    named = full[field].astype(str).str.strip()
    inner = g[field].astype(str).str.strip()
    for v in values:
        all_, mine = full[named == v], g[inner == v]
        if len(all_) <= len(mine):
            continue
        shapes, held = all_.geometry.to_numpy(), all_.geometry.intersects(shapely.box(*gk.box_of(mine))).to_numpy().copy()
        while True:                                        # what lies beside it, and beside that
            b = gk.box_of(all_[held])
            near = shapely.intersects(shapes, shapely.box(*b).buffer(BESIDE * max(b[2] - b[0], b[3] - b[1])))
            if (near == held).all():
                break
            held = held | near
        if held.sum() > len(mine):
            rows.append(all_[held])
            wider.append(v)
    if not wider:
        return g, []
    return pd.concat([g[~inner.isin(wider)], *rows], ignore_index=True), wider


BESIDE = limits.get("atlas_value_beside_share")


def _atlas_region(plan, lay, o: dict):
    """The region a spatial atlas divides: the atlas's region= option, else the MapSpec's region: block, else the countries the layer's data
    lie in."""
    import region as region_mod
    import map_plan as mp
    if o.get("region"):
        blk = o["region"]
        if isinstance(blk, str):
            codes = [c.strip() for c in blk.split(",") if c.strip()]
            blk = {"admin": codes if len(codes) > 1 else codes[0]} if all(region_mod.CODE.match(c.upper()) for c in codes) else {"place": blk}
        return region_mod.resolve(blk)
    if mp._BUILD.get("region") is not None:
        return mp._BUILD["region"]
    a0 = region_mod._basemap(region_mod.ADMIN1)
    pts = gk.measure(lay.gdf, "EPSG:4326")
    hit = a0[a0.geometry.intersects(pts.geometry.union_all().envelope)]
    cs = sorted(set(hit["iso_a2"]))
    if not cs:
        raise AtlasError("the layer's data lie in no country of the admin-1 table; give region= (a place or admin codes)")
    return region_mod.resolve({"admin": cs if len(cs) > 1 else cs[0]})


def _discover_units(plan, lay, o: dict) -> dict:
    """3.1.0 (G-05): by admin1, admin2, regions or h3. Each value is an area (its code); its count is the layer's features that touch it. Areas the
    data never touch are left out unless named in values=."""
    import geopandas as gpd
    import region as region_mod
    fs = []
    g = gk.measure(lay.gdf, "EPSG:4326")
    try:
        if o["by"] == "regions":
            names = o["values"] or []
            if not names:
                raise AtlasError("by: regions needs values= naming the regions (gazetteer names or admin codes)")
            rows = []
            for nm in names:
                r = region_mod.resolve(nm)
                rows.append({"code": nm, "name": r.name, "geometry": r.geometry})
            units = gpd.GeoDataFrame(rows, crs="EPSG:4326")
            reg = None
        else:
            reg = _atlas_region(plan, lay, o)
            units = region_mod.units_in(reg, o["by"], resolution=o["resolution"])
    except region_mod.RegionError as ex:
        raise AtlasError(str(ex), ex.rule)
    counts = {str(u.code): int(g.geometry.intersects(u.geometry).sum()) for u in units.itertuples()}
    if o["values"] and o["by"] != "regions":
        want = [str(v) for v in o["values"]]
        missing = [v for v in want if v not in counts]
        if missing:
            fs.append(finding("MAP-ATL-003", "WARN", f"{len(missing)} area(s) are not in the region and were left out: {', '.join(missing[:10])}", missing))
        values = [v for v in want if v in counts]
    else:
        values = [c for c in units["code"].astype(str) if counts.get(c, 0) > 0 or o["by"] == "regions"]
        dropped = len(units) - len(values)
        if dropped:
            fs.append(finding("MAP-ATL-003", "INFO", f"{dropped} area(s) of the {o['by']} level hold no feature of '{lay.id}' and get no page"))
    if not values:
        raise AtlasError(f"no {o['by']} area of the region holds a feature of '{lay.id}'")
    if len(values) > o["max_maps"]:
        raise AtlasError(f"{len(values)} areas would make {len(values)} maps, more than max_maps={o['max_maps']}; name the areas with values= or raise max_maps", "MAP-ATL-002")
    names = dict(zip(units["code"].astype(str), units["name"].astype(str), strict=False))
    paged = units.geometry[units["code"].astype(str).isin(values)]
    shared = _shared(o, plan, lay, fs, g.geometry.intersects(paged.union_all()) if o["mode"] == "filter" else None)
    tiles = (plan.spec.get("basemap") or {}).get("provider") not in (None, "none", "bundled")
    return {"options": o, "layer": lay.id, "role": lay.role, "field": None, "values": values, "counts": counts, "shared": shared, "findings": fs, "tiles": tiles,
            "base_title": text_lint.title_text(plan.spec), "base_id": str(plan.spec["id"]), "gdf": g, "units": {"level": o["by"], "names": names,
            "region": reg.name if reg is not None else None}}


def _unit_block(level: str, code: str, names: dict) -> dict:
    """The region: block of one page of a spatial atlas."""
    if level == "admin1":
        return {"admin": code}
    if level == "h3":
        return {"h3": [code]}
    if level == "regions":
        return code if isinstance(code, dict) else ({"admin": code} if __import__("region").CODE.match(str(code).upper()) else {"place": code})
    if str(code).isdigit():                                            # a county by the code its country's own tables write
        import resolve_places
        g = resolve_places.gazetteer()
        return {"admin2": {"in": g.places[g.by_code[str(code)]].a1, "names": [names.get(code, code)]}}
    parent = str(code).rsplit("-", 1)[0] if "-" in str(code) else None
    return {"admin2": {"in": parent or str(code)[:2], "names": [names.get(code, code)]}}


def _shared(o: dict, plan, lay, fs: list, shown=None):
    """The classes every page takes (display.shared), or None with a finding saying why not. `shown`: which rows some page draws."""
    if not o["shared_classes"]:
        return None
    got = shared_classes.of_pages(plan, lay, shown)
    if got is None:
        fs.append(finding("MAP-ATL-006", "INFO", "no numeric classified layer, so there are no class edges to share; each map keeps the colors and legend of the MapSpec"))
    elif got.get("one_value"):
        fs.append(finding("MAP-ATL-006", "WARN", "the classes include a class of one value, which cannot be reused on a subset; choose another classification method to share classes"))
        return None
    return got


def _words_of(block) -> set[str]:
    """Every word a MapSpec block holds, at any depth: a column of the layer among them is one the map draws."""
    if isinstance(block, dict):
        return set().union(*(_words_of(v) for v in block.values())) if block else set()
    if isinstance(block, list):
        return set().union(*(_words_of(v) for v in block)) if block else set()
    return {block} if isinstance(block, str) else set()


def _unchanged_periods(disc: dict) -> dict:
    """{period: the period before it} for each period whose features are the same shapes and say the same as in the one before (a coverage map
    that did not change between two years). Stations stand still while their readings change, so the columns the map draws count too."""
    import hashlib
    g, fld, tm_ = disc.get("gdf"), disc.get("field"), disc["time"]
    if g is None or fld not in getattr(g, "columns", []):
        return {}
    raw = g[fld].astype(str)
    said = [c for c in g.columns if c in disc.get("drawn_by", ()) and c not in (fld, g.geometry.name)]
    out, prev_v, prev_h = {}, None, None
    for v in disc["values"]:
        try:
            sub = g[raw.isin(tm_["at"][v])]
            h = hashlib.sha256(b"".join(sorted(x.wkb + repr(r).encode() for x, r in zip(sub.geometry, sub[said].itertuples(index=False, name=None), strict=True)
                                               if x is not None))).hexdigest() if len(sub) else None
        except Exception:  # noqa: BLE001
            h = None
        if h is not None and h == prev_h:
            out[v] = prev_v
        prev_v, prev_h = v, h
    return out


def _plan_crs_text(plan) -> str | None:
    """The base plan's display CRS as a MapSpec crs.display, when the spec left it to the builder (None when it named one)."""
    if str((plan.spec.get("crs") or {}).get("display") or "auto") != "auto":
        return None
    try:
        c = plan.crs
        auth = c.to_authority() if hasattr(c, "to_authority") else None
        return f"{auth[0]}:{auth[1]}" if auth else (c.to_proj4() if hasattr(c, "to_proj4") else str(c))
    except Exception:  # noqa: BLE001
        return None


def _discover_time(plan, lay, o: dict) -> dict:
    """by: time (M15). The pages are the periods of the layer's `time_field` (or `field=`), first to last; the classes come from the whole range
    (every period at once), so a colour means the same in every month; the frame is the whole data's, so the maps do not move between pages."""
    import timekeys as tk
    g = lay.gdf
    fld = o["field"] or lay.spec.get("time_field")
    if not fld:
        raise AtlasError("by: time needs the layer's time_field (layers[].time_field: on_air) or field= naming the column of dates, years or periods")
    if fld not in g.columns:
        raise AtlasError(f"'{lay.id}' has no column '{fld}' for time (columns: {', '.join(c for c in g.columns if c != g.geometry.name)})")
    try:
        per = tk.periods(g[fld].tolist(), o["unit"], order=lay.spec.get("time_order"))
    except tk.TimeError as ex:
        raise AtlasError(f"time_field '{fld}': {ex}", "MAP-ATL-008")
    fs = []
    if per.unreadable:
        fs.append(finding("MAP-ATL-008", "WARN", f"{per.unreadable} value(s) of '{fld}' could not be read as a date, year or period; those features are on no page"))
    nulls = int(sum(1 for k in per.keys if k is None)) - per.unreadable
    if nulls:
        fs.append(finding("MAP-ATL-008", "INFO", f"{nulls} feature(s) have no '{fld}' and are on no page"))
    values = list(per.order)
    if o["values"]:
        want = [str(v) for v in o["values"]]
        by_label = {per.label(k): k for k in per.order}
        values = [k for k in per.order if k in want or per.label(k) in want]
        missing = [v for v in want if v not in per.order and v not in by_label]
        if missing:
            fs.append(finding("MAP-ATL-003", "WARN", f"{len(missing)} period(s) are not in '{fld}' and were left out: {', '.join(missing[:10])}", missing))
        if not values:
            raise AtlasError(f"none of the periods are in '{fld}' (it holds, for example: {', '.join(per.label(k) for k in per.order[:6])})")
    if len(values) > o["max_maps"]:
        raise AtlasError(f"{len(values)} periods would make {len(values)} maps, more than max_maps={o['max_maps']}; name the periods with values= or use a coarser unit= "
                         "(month, quarter, year)", "MAP-ATL-002")
    if per.unit in ("month", "quarter", "year") and len(values) > 1:
        gaps = _gaps(values, per.unit)
        if gaps:
            fs.append(finding("MAP-ATL-009", "INFO", f"{len(gaps)} {per.word}(s) between the first and the last have no features and get no page: {', '.join(gaps[:8])}", gaps))
    raw = g[fld].astype(str).tolist()
    at = {v: sorted({r for r, k in zip(raw, per.keys, strict=True) if k == v}) for v in values}
    upto = {v: sorted({r for r, k in zip(raw, per.keys, strict=True) if k is not None and k <= v}) for v in values}
    counts = {v: sum(1 for k in per.keys if k == v) for v in values}
    shared = _shared(o, plan, lay, fs, [k in counts for k in per.keys])
    if o["cumulative"] and lay.cls is not None:
        fs.append(finding("MAP-ATL-009", "INFO", f"cumulative pages draw '{lay.id}' as planned, earlier and this {per.word}; its classes are not drawn"))
        shared = None
    tiles = (plan.spec.get("basemap") or {}).get("provider") not in (None, "none", "bundled")
    if tiles and not o.get("tiles"):
        fs.append(finding("MAP-ATL-004", "INFO", "a tile basemap is prepared for one extent, so an atlas draws the bundled basemap instead; "
                          "tiles=true keeps it (one composite per page extent, inside the provider's tile caps)"))
    bbox = gk.box_of([g for l in plan.layers if l.role not in ("context", "labels", "hillshade", "contour") and l.kind != "raster" and len(l.gdf)
                      for g in gk.measure(l.gdf, "EPSG:4326").geometry])
    bbox = list(bbox) if bbox else None
    return {"options": o, "layer": lay.id, "role": lay.role, "kind": lay.kind, "field": fld, "values": values, "counts": counts, "shared": shared, "findings": fs,
            "tiles": tiles, "base_title": text_lint.title_text(plan.spec), "base_id": str(plan.spec["id"]), "gdf": g, "drawn_by": _words_of(lay.spec),
            "time": {"unit": per.unit, "word": per.word, "labels": {v: per.label(v) for v in values}, "at": at, "upto": upto, "bbox": bbox,
                     "crs": _plan_crs_text(plan), "frame": [float(v) for v in plan.extent],
                     "cumulative_counts": {v: sum(1 for k in per.keys if k is not None and k <= v) for v in values}}}


# ---------------------------------------------------------------------------------------------------------------- by time over a picture (5.9.0)
def _picture_layer(spec: dict, o: dict) -> dict | None:
    """The imagery layer an atlas by time steps through: the layer named, when it is a library picture; or, when the periods' dates are
    given (dates, years and season, dates_from), the MapSpec's first library picture."""
    import imagery
    pics = [ly for ly in spec.get("layers") or [] if ly.get("role") == "raster" and (ly.get("source") or {}).get("type") == "ref"
            and imagery.stac_block(str((ly.get("source") or {}).get("id"))) is not None]
    if o.get("layer"):
        return next((ly for ly in pics if ly.get("id") == o["layer"]), None)
    if o.get("dates") or o.get("years") or o.get("dates_from"):
        if not pics and any(ly.get("role") == "raster" and str((ly.get("source") or {}).get("type") or "file") == "file" for ly in spec.get("layers") or []):
            return None                                   # 5.25.11: years: then names a band stack's bands
        if not pics:
            raise AtlasError("the periods' dates are given, but the MapSpec has no library imagery layer (role: raster, source type ref) to give them to")
        return pics[0]
    return None


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if f.is_integer() and "." not in str(v) else f


def fill_text(obj, values: dict):
    """Every {name} and {name:format} in the MapSpec's text that names a period's value, filled (gmap_common.fill_text)."""
    try:
        return gc.fill_text(obj, values)
    except ValueError as ex:
        raise AtlasError(str(ex)) from None


def _discover_picture_time(spec_path: Path, spec: dict, ly: dict, o: dict) -> dict:
    """5.9.0: by time over a library picture. The pages are the periods, each with its own dates for the imagery layer (dates:, years: with
    season:, or dates_from: the file imagery.py series wrote); every page keeps the MapSpec's frame. With table: and table_key: each period's
    row fills the MapSpec's text ({area_km2:,.0f}), with {period}, and with dates_from {scene_date} and {scene_month} of its main scene."""
    import imagery
    if o["cumulative"]:
        raise AtlasError("cumulative pages stack features; a picture is one per period, so an atlas by time over imagery is not cumulative")
    fs, scenes = [], {}
    try:
        if o.get("dates_from"):
            sp = Path(o["dates_from"])
            sp = sp if sp.is_absolute() else spec_path.parent / sp
            doc = json.loads(sp.read_text(encoding="utf-8"))
            rows = [r for r in doc.get("periods") or [] if not r.get("error")]
            bad = [str(r.get("period")) for r in doc.get("periods") or [] if r.get("error")]
            if bad:
                fs.append(finding("MAP-ATL-003", "WARN", f"{len(bad)} period(s) of the series failed and get no page: {', '.join(bad)}", bad))
            skip = {str(x) for x in _list(o.get("skip"))}
            dates = {str(r["period"]): str(r["dates"]) for r in rows if str(r["period"]) not in skip}
            scenes = {str(r["period"]): r.get("scenes") or [] for r in rows}
            if doc.get("bounds"):
                fs.append(finding("MAP-ATL-009", "INFO", f"the periods' dates come from the series in {sp.name} (read for {', '.join(f'{v:.3f}' for v in doc['bounds'])})"))
        else:
            dates = imagery.series_dates(o.get("years"), o.get("season"), o.get("dates") if isinstance(o.get("dates"), dict) else None, o.get("skip") or [])
    except (OSError, ValueError, KeyError) as ex:
        raise AtlasError(f"dates_from: {ex}") from None
    except imagery.ImageryError as ex:
        raise AtlasError(str(ex)) from None
    if not dates:
        raise AtlasError("no period is left to draw")
    values = list(dates)
    if o["values"]:
        want = [str(v) for v in o["values"]]
        values = [v for v in values if v in want]
        if not values:
            raise AtlasError(f"none of the periods asked for are among {', '.join(list(dates)[:6])}")
    if len(values) > o["max_maps"]:
        raise AtlasError(f"{len(values)} periods would make {len(values)} maps, more than max_maps={o['max_maps']}; name the periods with values= or raise max_maps", "MAP-ATL-002")
    table = {}
    if o.get("table"):
        import csv
        tp = Path(o["table"])
        tp = tp if tp.is_absolute() else spec_path.parent / tp
        key = o.get("table_key") or "period"
        try:
            with tp.open(encoding="utf-8-sig", newline="") as f:
                rd = list(csv.DictReader(f))
        except OSError as ex:
            raise AtlasError(f"table: {ex}") from None
        if rd and key not in rd[0]:
            raise AtlasError(f"table {tp.name} has no column '{key}' (table_key; columns: {', '.join(rd[0])})")
        table = {str(r[key]).strip(): {k: _num(v) for k, v in r.items()} for r in rd}
        miss = [v for v in values if v not in table]
        if miss:
            raise AtlasError(f"table {tp.name} has no row for {', '.join(miss[:8])}: every period's text needs its figures")
    tvars = {}
    for v in values:
        sc = scenes.get(v) or []
        main = sc[0] if sc else None
        when = (main or {}).get("datetime") or ""
        extra = {}
        if when:
            import datetime as _dt
            d0 = _dt.date.fromisoformat(when[:10])
            extra = {"scene_date": d0.isoformat(), "scene_month": d0.strftime("%B"), "scene_year": d0.year}
        tvars[v] = {**table.get(v, {}), **extra, "period": v, "dates": dates[v]}
    unit = "year" if all(re.fullmatch(r"\d{4}", v) for v in values) else "month" if all(re.fullmatch(r"\d{4}-\d{2}", v) for v in values) else "period"
    import timekeys as tk_
    # 5.25.13 (run 20, issue 59-6): a band a month was titled "2025-05"; its pages are named as months are elsewhere ("May 2025")
    labels = {v: (tk_._label(v, "month") if unit == "month" else v) for v in values}
    tiles = (spec.get("basemap") or {}).get("provider") not in (None, "none", "bundled")
    return {"options": o, "layer": ly["id"], "role": "raster", "kind": "raster", "field": "dates", "values": values, "counts": {v: 1 for v in values},
            "shared": None, "findings": fs, "tiles": tiles, "base_title": text_lint.title_text(spec), "base_id": str(spec["id"]), "gdf": None,
            "picture": {"dates": {v: dates[v] for v in values}, "vars": tvars, "entry": (ly.get("source") or {}).get("id")},
            "time": {"unit": unit, "word": unit, "labels": labels, "at": {v: [v] for v in values}, "upto": {v: values[:i + 1] for i, v in enumerate(values)},
                     "bbox": None, "cumulative_counts": {v: i + 1 for i, v in enumerate(values)}}}


# ---------------------------------------------------------------------------------------------------------------- by time over a band stack (5.25.11)
# Run 17, item 49 issue s: 35 Decembers of ERA5 sat in one GeoTIFF, a band a year, and an atlas by time could page only library imagery; the
# run had to grid each year into points first. A role: raster layer read from the person's own multi-band file is now paged a band a period.
def _stack_file(spec_path: Path, ly: dict) -> Path | None:
    src = ly.get("source") or {}
    if ly.get("role") != "raster" or str(src.get("type") or "file") != "file" or not src.get("path"):
        return None
    p = Path(str(src["path"]))
    return p if p.is_absolute() else spec_path.parent / p


def _stack_layer(spec_path: Path, spec: dict, o: dict) -> dict | None:
    """The raster layer an atlas by time pages band by band: the layer named, or the MapSpec's only file raster, when its file has more than
    one band."""
    import raster_io
    rasters = [ly for ly in spec.get("layers") or [] if _stack_file(spec_path, ly) is not None]
    if o.get("layer"):
        rasters = [ly for ly in rasters if ly.get("id") == o["layer"]]
    elif len(rasters) != 1 or any(ly.get("role") in ("choropleth", "points", "polygons", "proportional", "lines") and ly.get("time_field")
                                  for ly in spec.get("layers") or []):
        return None
    if not rasters:
        return None
    try:
        info = raster_io.open_info(_stack_file(spec_path, rasters[0]))
    except Exception:  # noqa: BLE001 - a file that cannot be read is the build's to report
        return None
    return rasters[0] if int(info.get("bands") or 1) > 1 else None


def stack_periods(info: dict, o: dict) -> list[tuple[str, int]]:
    """(period, band) for each band: the bands' own descriptions when every band has one (1991, 1992-12), else o["years"] (1991-2025, one year a
    band in order), else Band 1, Band 2..."""
    n = int(info.get("bands") or 1)
    desc = [str(d or "").strip() for d in (info.get("descriptions") or [])][:n]
    if len(desc) == n and all(desc) and len(set(desc)) == n:
        return [(d, i + 1) for i, d in enumerate(desc)]
    yrs = o.get("years")
    if yrs:
        m = re.fullmatch(r"\s*(\d{4})\s*[-:]\s*(\d{4})\s*", str(yrs))
        if not m:
            raise AtlasError(f"years: '{yrs}' is a range such as 1991-2025, one year a band")
        a, b = int(m.group(1)), int(m.group(2))
        if b - a + 1 != n:
            raise AtlasError(f"years: {a}-{b} is {b - a + 1} years but the file has {n} bands (one year a band)")
        return [(str(a + i), i + 1) for i in range(n)]
    return [(f"Band {i + 1}", i + 1) for i in range(n)]


def stack_range(path: Path, bands: list[int], vmin=None, vmax=None) -> tuple[float, float]:
    """One stretch for every page: the 2nd and 98th percentiles over all the bands paged (each page stretched on its own made the same colour
    mean another value from page to page)."""
    import numpy as np
    import raster_io
    rio = raster_io._rasterio()
    vals = []
    with rio.open(path) as ds:
        step = max(1, int(max(ds.width, ds.height) / 512))
        for b in bands:
            a = ds.read(b, out_shape=(max(1, ds.height // step), max(1, ds.width // step)), masked=True)
            v = np.asarray(a.compressed() if hasattr(a, "compressed") else a, float).ravel()
            vals.append(v[np.isfinite(v)])
    allv = np.concatenate(vals) if vals else np.array([0.0])
    lo = float(vmin) if vmin is not None else float(np.percentile(allv, 2)) if allv.size else 0.0
    hi = float(vmax) if vmax is not None else float(np.percentile(allv, 98)) if allv.size else 1.0
    return lo, hi


def _discover_stack_time(spec_path: Path, spec: dict, ly: dict, o: dict) -> dict:
    import raster_io
    if o["cumulative"]:
        raise AtlasError("cumulative pages stack features; a band is one picture per period, so an atlas by time over a band stack is not cumulative")
    path = _stack_file(spec_path, ly)
    info = raster_io.open_info(path)
    periods = stack_periods(info, o)
    values = [p for p, _b in periods]
    band_of = dict(periods)
    if o["values"]:
        want = [str(v) for v in o["values"]]
        values = [v for v in values if v in want]
        if not values:
            raise AtlasError(f"none of the periods asked for are among {', '.join([p for p, _ in periods][:6])}")
    if len(values) > o["max_maps"]:
        raise AtlasError(f"{len(values)} bands would make {len(values)} maps, more than max_maps={o['max_maps']}; name the periods with values= or raise max_maps", "MAP-ATL-002")
    r = ly.get("raster") or {}
    fs = []
    rng = None
    if not r.get("classes"):
        rng = stack_range(path, [band_of[v] for v in values], r.get("vmin"), r.get("vmax"))
        import map_raster
        if str(r.get("ramp") or "").lower() == "diverging" and r.get("vmin") is None and r.get("vmax") is None:
            mid = float(r.get("midpoint") or 0.0)
            half = map_raster.nice_round(max(abs(rng[0] - mid), abs(rng[1] - mid), 1e-9), "up")
            rng = (mid - half, mid + half)
        else:
            if r.get("vmin") is None and 0.0 <= rng[0] < 0.01 * (rng[1] - rng[0]):
                rng = (0.0, rng[1])               # 5.25.13 (run 20, issue 59-7): the key read "0.038 or less" for a rain stretch from 0 to 630
            rng = (rng[0] if r.get("vmin") is not None else map_raster.nice_round(rng[0], "down"),
                   rng[1] if r.get("vmax") is not None else map_raster.nice_round(rng[1], "nearest"))
        fs.append(finding("MAP-ATL-009", "INFO", f"every page of {path.name} is coloured on one stretch, {rng[0]:.4g} to {rng[1]:.4g} (the bands' 2nd to 98th "
                                                 "percentile; raster.vmin and vmax set it)"))
    unit = "year" if all(re.fullmatch(r"\d{4}", v) for v in values) else "month" if all(re.fullmatch(r"\d{4}-\d{2}", v) for v in values) else "period"
    import timekeys as tk_
    # 5.25.13 (run 20, issue 59-6): a band a month was titled "2025-05"; its pages are named as months are elsewhere ("May 2025")
    labels = {v: (tk_._label(v, "month") if unit == "month" else v) for v in values}
    tiles = (spec.get("basemap") or {}).get("provider") not in (None, "none", "bundled")
    return {"options": o, "layer": ly["id"], "role": "raster", "kind": "raster", "field": "band", "values": values, "counts": {v: 1 for v in values},
            "shared": None, "findings": fs, "tiles": tiles, "base_id": str(spec["id"]), "gdf": None,
            # the page adds its period under the title; a {period} the title holds is not left in it as written
            "base_title": re.sub(r"\s*\{(period|band)(:[^}]*)?\}", "", text_lint.title_text(spec)).strip(),
            "stack": {"bands": {v: band_of[v] for v in values}, "range": rng, "file": path.name, "path": str(path)},
            "time": {"unit": unit, "word": unit, "labels": labels, "at": {v: [v] for v in values}, "upto": {v: values[:i + 1] for i, v in enumerate(values)},
                     "bbox": None, "cumulative_counts": {v: i + 1 for i, v in enumerate(values)}}}


def _gaps(values: list[str], unit: str) -> list[str]:
    """The months, quarters or years between the first and the last period that hold nothing."""
    def idx(k):
        y = int(k[:4])
        return y * 12 + int(k[5:7]) - 1 if unit == "month" else (y * 4 + int(k[-1]) - 1 if unit == "quarter" else y)

    def key(i):
        return f"{i // 12:04d}-{i % 12 + 1:02d}" if unit == "month" else (f"{i // 4:04d}-Q{i % 4 + 1}" if unit == "quarter" else f"{i:04d}")
    have = {idx(v) for v in values}
    return [key(i) for i in range(min(have), max(have) + 1) if i not in have]


# ---------------------------------------------------------------------------------------------------------------- per-map specs
def _abs_paths(spec: dict, base: Path) -> None:
    """The per-map specs live in the run folder, so every relative path in the base spec becomes absolute. 5.11.0 (C13): the
    detail inset's own layers too (they were looked for beside the sheet, and the story sheet dropped the inset)."""
    dv = (spec.get("elements") or {}).get("detail")
    detail_layers = [x for x in (dv.get("layers") or []) if isinstance(x, dict)] if isinstance(dv, dict) else []
    for ly in list(spec.get("layers") or []) + detail_layers:
        src = ly.get("source") or {}
        if src.get("path") and not Path(src["path"]).is_absolute():
            src["path"] = str((base / src["path"]).resolve())
        j = ly.get("join") or {}
        if j.get("table") and isinstance(j["table"], str) and not Path(j["table"]).is_absolute():
            j["table"] = str((base / j["table"]).resolve())
        elif isinstance(j.get("table"), dict) and j["table"].get("path") and not Path(j["table"]["path"]).is_absolute():
            j["table"] = dict(j["table"], path=str((base / j["table"]["path"]).resolve()))      # 5.25.12: {path, derive}
    reg = spec.get("region")
    if isinstance(reg, dict) and reg.get("file") and not Path(str(reg["file"])).is_absolute():
        reg["file"] = str((base / str(reg["file"])).resolve())
    for k in ("logo", "image"):
        el = (spec.get("elements") or {}).get(k)
        if isinstance(el, dict) and el.get("path") and not Path(el["path"]).is_absolute():
            el["path"] = str((base / el["path"]).resolve())
    # 4.2.0 (sheet #2): a figure's SVG is a file beside the spec too; left relative it was looked for in the run folder and dropped
    figs = (spec.get("elements") or {}).get("figures")
    for it in (figs.get("items") or []) if isinstance(figs, dict) else []:
        if isinstance(it, dict) and isinstance(it.get("svg"), str) and it["svg"] and not Path(it["svg"]).is_absolute():
            it["svg"] = str((base / it["svg"]).resolve())


def _own_sheet(s: dict, disc: dict, box: list) -> None:
    """A tall area takes the upright sheet of the same paper and a wide one the wide sheet, when that draws it a good deal larger and the
    person named no template: Boston's metropolitan area was a strip in the middle of a wide page."""
    import math
    import policy
    import layout as lo
    name = str(s.get("template") or "")
    twin = name.replace("-landscape", "-portrait") if name.endswith("-landscape") else name.replace("-portrait", "-landscape") if name.endswith("-portrait") else ""
    if disc["options"].get("one_sheet") or not twin or twin == name or policy.asks_of(s).get("template"):
        return
    try:
        here, there = (lo.load_template(n)["map"] for n in (name, twin))
    except (KeyError, lo.LayoutError):
        return
    w, h = max(1e-9, (box[2] - box[0]) * math.cos(math.radians((box[1] + box[3]) / 2))), max(1e-9, box[3] - box[1])
    size = [min(float(m["w"]) / w, float(m["h"]) / h) for m in (here, there)]
    if size[1] >= size[0] * limits.get("atlas_other_sheet_gain"):
        s["template"] = twin


def _one_locator(s: dict, disc: dict) -> None:
    """Every page of an atlas by place has the same locator, the whole atlas with the page's box on it; a page chose its own from its own frame,
    so one showed a state with its name and the next a coast with none. A locator the person set stays."""
    if disc.get("gdf") is None or not len(disc["gdf"]):
        return
    im = (s.get("elements") or {}).get("inset_map")
    im = dict(im) if isinstance(im, dict) else ({} if im in (None, True, "auto") else None)
    if im is None or im.get("on") is False or any(k in im for k in ("extent", "place", "state_outline", "max_zoom_out")):
        return
    s.setdefault("elements", {})["inset_map"] = {**im, "extent": [round(float(v), 5) for v in gk.box_of(gk.measure(disc["gdf"], "EPSG:4326"))]}


def make_specs(spec_path, disc: dict, out_dir: Path) -> list[dict]:
    """Write one MapSpec per value into out_dir; returns [{value, slug, id, spec, title, features}]."""
    import yaml
    spec_path = Path(spec_path)
    base_spec = gc.load_mapspec(spec_path)
    o = disc["options"]
    out_dir.mkdir(parents=True, exist_ok=True)
    if o.get("by") == "time":
        return _time_specs(base_spec, spec_path, disc, out_dir)
    if o.get("by") in SPATIAL_BY:
        return _unit_specs(base_spec, spec_path, disc, out_dir)
    seen: dict[str, int] = {}
    maps = []
    for v in disc["values"]:
        s = copy.deepcopy(base_spec)
        _abs_paths(s, spec_path.parent)
        sl = slug(v)
        seen[sl] = seen.get(sl, 0) + 1
        if seen[sl] > 1:
            sl = f"{sl}-{seen[sl]}"
        s["id"] = f"{base_spec['id']}-{sl}"
        ly = next(l for l in s["layers"] if l["id"] == disc["layer"])
        framed = o["mode"] != "filter"
        if o["mode"] == "filter":
            flt = ly.get("filter")
            flts = [flt] if isinstance(flt, dict) else list(flt or [])
            flts.append({"column": o["field"], "in": [v]})
            ly["filter"] = flts if len(flts) > 1 else flts[0]
            if base_spec.get("region"):
                # 5.24.2 (run 10, item 30.5): a filtered page of a MapSpec with a region was framed on the whole region (one state's LGAs
                # on 4 percent of an Australia frame); each page is framed on its own value, and the region gives way to it
                s.pop("region", None)
                framed = True
        if framed:
            g = disc["gdf"]
            sel = g[g[o["field"]].astype(str).str.strip() == v]
            minx, miny, maxx, maxy = gk.box_of(gk.measure(sel, "EPSG:4326"))
            if maxx - minx < 1e-6:
                minx, maxx = minx - 0.01, maxx + 0.01
            if maxy - miny < 1e-6:
                miny, maxy = miny - 0.01, maxy + 0.01
            if v in (disc.get("wider") or []):             # its other half lies outside the region, which would leave it off the page
                s.pop("region", None)
            # 5.29.0 (issue 67-18): the page's own area is its frame, and on a page that keeps the neighbours it is the one at full strength
            s["extent"] = {"mode": "bbox", "bbox": [minx, miny, maxx, maxy], "padding_pct": framing.padding(base_spec, 8) or 8, "fit_data": False}
            if o["mode"] == "focus" and not ly.get("highlight"):
                area = disc["role"] in ("choropleth", "polygons")
                ly["highlight"] = {"column": o["field"], "in": [v], "rest": "fade", **({"outline": True} if area else {}), "rest_label": f"Faded: outside {v}"}
                s["extent"]["subject"] = "highlight"
                for lb in s.get("labels") or []:                # the neighbours keep their places in the picture and give up their names
                    if isinstance(lb, dict) and lb.get("layer") == ly["id"] and not lb.get("where"):
                        lb["where"] = {o["field"]: [v]}
            _own_sheet(s, disc, [minx, miny, maxx, maxy])
        shared_classes.give(ly, disc["shared"])
        title = dict((s.get("elements") or {}).get("title") or {})
        title["on"] = True
        if "{value}" in str(title.get("subtitle") or "") or "{value}" in str(disc["base_title"]):
            # 5.25.16 (run 23, item 68): the person's own words with a place for the value ("leaving at {value}") printed the braces
            title["text"] = str(disc["base_title"]).replace("{value}", title_value(v, disc["base_title"]))
            title["subtitle"] = str(title.get("subtitle") or "").replace("{value}", str(v))
        else:
            title["text"] = o["title"].format(title=disc["base_title"], value=title_value(v, disc["base_title"]), field=o["field"])
        _value_in_subtitle(title, o, v)
        s.setdefault("elements", {})["title"] = title
        if framed:
            _one_locator(s, disc)
        if _keep_job_tiles(s, disc):                     # 5.20.0 (run day 1, item 1): the job's own prepared composite
            pass
        elif disc["tiles"] and not o.get("tiles"):
            s["basemap"] = {"provider": "bundled"}
        elif disc["tiles"]:
            # 1.12.0: the page keeps the tile basemap. Pages that show the same extent (a time atlas, a filter atlas) share one composite;
            # a focus atlas zooms each page, so each has its own
            own_extent = o.get("by") != "time" and (o.get("mode") == "focus" or bool(base_spec.get("region")))
            s["basemap"] = {**(s.get("basemap") or {}), "prepared_as": s["id"] if own_extent else f"{disc['base_id']}-atlas"}
        p = out_dir / f"{sl}.yaml"
        p.write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
        maps.append({"value": v, "slug": sl, "id": s["id"], "spec": str(p), "title": title["text"], "features": disc["counts"][v]})
    return maps


def _unit_specs(base_spec: dict, spec_path: Path, disc: dict, out_dir: Path) -> list[dict]:
    """3.1.0 (G-05): one MapSpec per area. Each page's region: block is the area, so the frame, the projection, the names and the units follow it;
    mode filter clips the iterated layer to the area (`ops: [{op: clip, layer: region}]`), mode focus frames the area over all the data."""
    import yaml
    o, names = disc["options"], disc["units"]["names"]
    maps, seen = [], {}
    for v in disc["values"]:
        s = copy.deepcopy(base_spec)
        _abs_paths(s, spec_path.parent)
        sl = slug(names.get(v, v))
        seen[sl] = seen.get(sl, 0) + 1
        if seen[sl] > 1:
            sl = f"{sl}-{seen[sl]}"
        s["id"] = f"{base_spec['id']}-{sl}"
        s["region"] = _unit_block(disc["units"]["level"], v, names)
        s["extent"] = {"mode": "region", **({"padding_pct": (base_spec.get("extent") or {}).get("padding_pct")} if (base_spec.get("extent") or {}).get("padding_pct") else {})}
        ly = next(l for l in s["layers"] if l["id"] == disc["layer"])
        if o["mode"] == "filter":
            ops = list(ly.get("ops") or [])
            if not any(isinstance(x, dict) and x.get("op") == "clip" and x.get("layer") == "region" for x in ops):
                ops.append({"op": "clip", "layer": "region"})
            ly["ops"] = ops
        shared_classes.give(ly, disc["shared"])
        title = dict((s.get("elements") or {}).get("title") or {})
        title["on"] = True
        title["text"] = o["title"].format(title=disc["base_title"], value=title_value(names.get(v, v), disc["base_title"]), field=disc["units"]["level"])
        _value_in_subtitle(title, o, names.get(v, v))
        s.setdefault("elements", {})["title"] = title
        _one_locator(s, disc)
        if disc["tiles"] and not o.get("tiles"):
            s["basemap"] = {"provider": "bundled"}
        elif disc["tiles"]:
            s["basemap"] = {**(s.get("basemap") or {}), "prepared_as": s["id"]}
        p = out_dir / f"{sl}.yaml"
        p.write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
        maps.append({"value": names.get(v, v), "code": v, "slug": sl, "id": s["id"], "spec": str(p), "title": title["text"], "features": disc["counts"].get(v, 0)})
    return maps


TIME_LABELS = {"planned": "Planned", "earlier": "Earlier", "period": "New this {word}"}
TIME_SIZE = {"planned": 0.7, "earlier": 1.0, "period": 1.5}
def later_label(o: dict, unit: str, values: list) -> str:
    """5.20.0 (run day 1, item 1): the legend name of the features not yet on a page. A historical series (Costa Rica's protected areas,
    decade by decade) called the later decades "Planned". later_label= names it; otherwise "Later" when the series' last period is already
    past (dates, years, quarters, months), and "Planned" when it reaches today or later or its periods are named ones."""
    if o.get("later_label"):
        return str(o["later_label"])
    import datetime as dt
    import os
    import timekeys as tk
    if unit not in ("year", "quarter", "month", "day") or not values:
        return TIME_LABELS["planned"]
    fixed = os.environ.get("GMAP_FIXED_DATE")
    today = dt.date.fromisoformat(fixed) if fixed else dt.date.today()
    return "Later" if str(values[-1]) < tk._from_date(today, unit) else TIME_LABELS["planned"]


PLANNED_MIN_SIZE = 2.4         # 0.23.0 (TODO M16): planned sites stay visible on a 1080 px frame, and so does their key in the legend


def _time_specs(base_spec: dict, spec_path: Path, disc: dict, out_dir: Path) -> list[dict]:
    """One MapSpec per period (by: time, M15). Every page keeps the whole data's frame (an extent bbox) so nothing moves between pages, and the
    title block carries the period as its frame label, measured for the longest one so the title box keeps its size. Per period: the layer
    filtered to that period; or, cumulative, three layers in its place: every feature as planned (small, in a brand neutral; `planned: false`
    leaves it out, and the pages may then reflow as features arrive), every feature up to and including the period (the layer's colour) and
    the period's own features on top (larger, the next palette colour). Legend labels say 'this month' rather than naming it, so the legend
    keeps its size too."""
    import yaml
    o, tm_ = disc["options"], disc["time"]
    labels = {**TIME_LABELS, **{k: str(v) for k, v in (o.get("labels") or {}).items()}}
    if "planned" not in (o.get("labels") or {}):
        labels["planned"] = later_label(o, tm_["unit"], disc["values"])
    longest = max(tm_["labels"].values(), key=len)
    same = _unchanged_periods(disc) if not o["cumulative"] and not disc.get("picture") and not disc.get("stack") else {}
    maps = []
    for n, v in enumerate(disc["values"]):
        s = copy.deepcopy(base_spec)
        _abs_paths(s, spec_path.parent)
        lab = tm_["labels"][v]
        sl = f"{n + 1:02d}-{slug(lab)}"
        s["id"] = f"{base_spec['id']}-{slug(lab)}"
        idx = next(i for i, l in enumerate(s["layers"]) if l["id"] == disc["layer"])
        ly = s["layers"][idx]
        if disc.get("picture"):                           # 5.9.0: the period's own dates for the picture, and its figures in the text
            ly["source"] = {**(ly.get("source") or {}), "dates": disc["picture"]["dates"][v]}
            s = fill_text(s, disc["picture"]["vars"][v])
            ly = s["layers"][idx]
        if disc.get("stack"):                             # 5.25.11: the period's own band, on the stretch every page shares
            st = disc["stack"]
            rr = dict(ly.get("raster") or {})
            rr["band"] = int(st["bands"][v])
            if st.get("range"):
                rr["vmin"], rr["vmax"] = float(st["range"][0]), float(st["range"][1])
            ly["raster"] = rr
            s = fill_text(s, {"period": v, "band": rr["band"]})
            ly = s["layers"][idx]
        prior = ly.get("filter")
        prior = [prior] if isinstance(prior, dict) else list(prior or [])

        def with_filter(layer: dict, vals: list[str]) -> dict:
            fl = prior + [{"column": disc["field"], "in": list(vals)}]
            layer["filter"] = fl if len(fl) > 1 else fl[0]
            return layer
        if o["cumulative"]:
            key = "fill" if ly.get("role") == "polygons" else "color"
            sym0 = dict(ly.get("symbol") or {})
            own = sym0.get(key) or sym0.get("color") or "@brand.categorical.0"
            nxt = "@brand.categorical.2" if own == "@brand.categorical.1" else "@brand.categorical.1"
            base = {k: v_ for k, v_ in ly.items() if k not in ("classification", "value_field", "palette", "legend")}
            size = float(sym0.get("size", 3))
            pts = ly.get("role") == "points"
            parts = []
            if o.get("planned", True):
                pl = copy.deepcopy(base)
                pl["id"] = f"{ly['id']}-planned"
                pl["symbol"] = {**sym0, key: "@brand.neutral.4", **({"size": round(max(size * TIME_SIZE["planned"], PLANNED_MIN_SIZE), 2)} if pts else {})}
                pl["legend"] = {"label": labels["planned"].format(word=tm_["word"], period=lab)}
                if not pts:
                    # 5.25.6 (run 14 item 40): the later lines were drawn as heavy as the data and read as open; they are ground
                    pl["emphasis"] = "background"
                    if ly.get("role") == "lines":
                        pl["symbol"]["width"] = round(max(0.25, float(sym0.get("width") or 0.6) * 0.5), 2) if not isinstance(sym0.get("width"), str) else sym0.get("width")
                if prior:
                    pl["filter"] = prior if len(prior) > 1 else prior[0]
                parts.append(pl)
            ea = with_filter(copy.deepcopy(base), tm_["upto"][v])
            ea["symbol"] = {**sym0, key: own}
            ea["legend"] = {"label": labels["earlier"].format(word=tm_["word"], period=lab)}
            parts.append(ea)
            nw = with_filter(copy.deepcopy(base), tm_["at"][v])
            nw["id"] = f"{ly['id']}-period"
            nw["symbol"] = {**sym0, key: nxt, **({"size": round(size * TIME_SIZE["period"], 2)} if pts else {})}
            nw["legend"] = {"label": labels["period"].format(word=tm_["word"], period=lab), "rank": -1}     # 5.25.6: the key reads new, earlier, later
            parts.append(nw)
            s["layers"][idx:idx + 1] = parts
        elif not disc.get("picture") and not disc.get("stack"):
            with_filter(ly, tm_["at"][v])
            shared_classes.give(ly, disc["shared"])
        if tm_["bbox"] and (base_spec.get("extent") or {}).get("mode", "fit_layers") == "fit_layers":
            # 5.25.13 (run 20, issue 58-25): fit_data off, or a map whose region is a named place was framed again on each period's own data
            # (the 00:30 page of a reach-by-hour atlas zoomed to a 2 km circle while the others showed 40 km)
            # 5.29.0 (issue 50-28): the frame is the map's own, as it lies on the sheet: a box in degrees round a pole came back as every longitude
            s["extent"] = {"mode": "bbox", "bbox": tm_["bbox"], "padding_pct": framing.padding(base_spec), "fit_data": False, **({"display_bbox": tm_["frame"]} if tm_.get("frame") and not framing.classic(base_spec) else {})}
        if tm_.get("crs"):
            # 5.25.12 (run 19, issue 55-42): the projection was chosen again for each period's data; when 2015's coverage reached Alaska the
            # national projection gave way to a centred one and the camera jumped. Every period keeps the whole job's projection
            s["crs"] = {**(s.get("crs") or {}), "display": tm_["crs"]}
        if not (base_spec.get("extent") or {}).get("fit"):
            # 5.25.9 (run 17, item 50, issues ar and bg): a page whose period had little data (the September minimum) chose another frame to
            # keep the legend off it, so August and September zoomed out and the scale bar shrank in the video; a time series keeps one frame
            s.setdefault("extent", {})["fit"] = "fixed"
            # 5.27.0 (first pass 50-38): the standing rules put it back on all 12 pages and the hand-over blamed a change nobody made
            s["set_by"] = {**(s.get("set_by") or {}), "extent.fit": "atlas"}
        title = dict((s.get("elements") or {}).get("title") or {})
        title["on"] = True
        title["text"] = o["title"].format(title=disc["base_title"], value=lab, field=disc["field"])
        _value_in_subtitle(title, o, lab)
        title["frame_label"] = lab
        title["frame_label_reserve"] = longest
        s.setdefault("elements", {})["title"] = title
        if v in same:
            # 5.25.12 (run 19, issue 55-37): 2019's map was 2018's to the pixel and the time-lapse read as stalled; the subtitle says so
            was = str(title.get("subtitle") or "").rstrip(" .")
            title["subtitle"] = f"{was}{'. ' if was else ''}No change from {tm_['labels'][same[v]]}"
        if _keep_job_tiles(s, disc):                     # 5.20.0 (run day 1, item 1): the job's own prepared composite
            pass
        elif disc["tiles"] and not o.get("tiles"):
            s["basemap"] = {"provider": "bundled"}
        elif disc["tiles"]:
            # 1.12.0: the page keeps the tile basemap. Pages that show the same extent (a time atlas, a filter atlas) share one composite;
            # a focus atlas zooms each page, so each has its own
            own_extent = o.get("by") != "time" and o.get("mode") == "focus"
            s["basemap"] = {**(s.get("basemap") or {}), "prepared_as": s["id"] if own_extent else f"{disc['base_id']}-atlas"}
        p = out_dir / f"{sl}.yaml"
        p.write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
        feats = tm_["cumulative_counts"][v] if o["cumulative"] else disc["counts"][v]
        maps.append({"value": lab, "period": v, "slug": sl, "id": s["id"], "spec": str(p), "title": f"{title['text']}, {lab}", "features": feats,
                     "new": disc["counts"][v]})
    return maps


# ---------------------------------------------------------------------------------------------------------------- the shared-classes check
def compare_classes(results: list[dict]) -> list[dict]:
    """MAP-CART-014: every map built for an atlas that asked for shared classes must show the same class edges and the same colors for the iterated layer."""
    plans = {r["value"]: (r.get("objects") or {}).get("plan") for r in results}
    plans = {v: p for v, p in plans.items() if p}
    bad = shared_classes.alike(plans)
    if not bad:
        return []
    ref_v = next(iter(plans))
    return [finding("MAP-CART-014", "BLOCK",
                    f"shared classes were asked for, but {len(bad)} map(s) have different class edges or colors from '{ref_v}' (for example {', '.join(bad[:5])}); a color would mean different things on different pages", bad)]


# ---------------------------------------------------------------------------------------------------------------- the index page and the combined PDF
def index_pages(plan, rows: list[dict], disc: dict, first_page: int, shared_note: str, title: str) -> list[str]:
    """Letter-portrait SVG pages listing every map with its page number. `plan` is the first map's plan (brand, tokens, fonts, hidden metadata)."""
    import map_render as mr
    import provenance as pv
    import svg_draw as sd
    import textmeasure as tm
    W, H = pv.PAGE_MM
    try:
        # 5.25.11 (run 17, item 50 issue am): the index takes the maps' own sheet, so a landscape atlas has no portrait page in it
        W, H = (float(v) for v in (getattr(plan, "tpl", None) or {})["size_mm"])
    except (KeyError, TypeError, ValueError):
        pass
    t = plan.tokens
    mx_, my_ = 18.0, 18.0
    cw = W - 2 * mx_
    pages = []
    per_page = max(8, int(ROWS_PER_PAGE * (H - 60.0) / (pv.PAGE_MM[1] - 60.0)))
    # a count that is the same on every map says nothing (Features 3 on every row of a time atlas over one picture a period)
    show_n = len({r.get("features") for r in rows}) > 1
    n_pages = max(1, -(-len(rows) // per_page))
    for pi in range(n_pages):
        chunk = rows[pi * per_page:(pi + 1) * per_page]
        out = [sd.rect(0, 0, W, H, t["background"])]
        y = my_
        y = pv._para(out, mx_, y, title, cw, 20, t["label"], 700, 1.0)
        if pi == 0:
            y = pv._para(out, mx_, y, disc["base_title"], cw, 11, t["label"], 600, 2.0)
            y = pv._para(out, mx_, y, shared_note, cw, 9, t["label"], 400, 2.5)
        out.append(f'<line x1="{sd.num(mx_)}" y1="{sd.num(y)}" x2="{sd.num(mx_ + cw)}" y2="{sd.num(y)}" stroke="{t["frame"]}" stroke-width="0.25"/>')
        y += 3.0
        out.append(sd.text(mx_, y + 9 * pv.PT * 0.85, "Map", 9, t["label"], weight=700))
        if show_n:
            out.append(sd.text(mx_ + cw - 22, y + 9 * pv.PT * 0.85, index_noun(disc), 9, t["label"], weight=700, anchor="end"))
        out.append(sd.text(mx_ + cw, y + 9 * pv.PT * 0.85, "Page", 9, t["label"], weight=700, anchor="end"))
        y += tm.line_height_mm(9) + 1.5
        for r in chunk:
            label = r["title"]
            while tm.width_mm(label, 9, 400) > cw - 40 and len(label) > 8:
                label = label[:-2]
            if label != r["title"]:
                label = label.rstrip() + "…"
            out.append(sd.text(mx_, y + 9 * pv.PT * 0.85, label, 9, t["label"], weight=400))
            if show_n:
                out.append(sd.text(mx_ + cw - 22, y + 9 * pv.PT * 0.85, f"{r['features']:,}", 9, t["label"], weight=400, anchor="end", num_cls=True))
            out.append(sd.text(mx_ + cw, y + 9 * pv.PT * 0.85, str(r["page"]), 9, t["label"], weight=400, anchor="end", num_cls=True))
            y += tm.line_height_mm(9) + 0.6
        if n_pages > 1:
            out.append(sd.text(mx_, H - 12, f"Index page {pi + 1} of {n_pages}", 8, t["label"], weight=400))
        body = "".join(out)
        pages.append(mr.assemble_page(plan, W, H, body, f"{title} (index)", f"Index of {len(rows)} maps: {disc['base_title']}"))
    _LAST_RUN["index_svgs"] = list(pages)                  # 5.24.0 (audits L-10, BLD-16): read back by atlas.build with the brand guards
    _LAST_RUN["index_plan"] = plan
    return pages


def index_rows(results: list[dict], first_page: int) -> list[dict]:
    """The index page's rows. 5.25.16 (run 23, item 67): with the value kept off the pages' titles, seven rows read "Median Age by ZIP Code"
    and none said which metro; a page whose title does not name its value is listed by the value."""
    rows = []
    for i, r in enumerate(results):
        name, val = str(r.get("title") or ""), str(r.get("value") or "")
        if val and title_value(val, "").casefold() not in name.casefold() and val.casefold() not in name.casefold():
            name = val
        rows.append({"title": name, "features": r["features"], "page": first_page + i})
    return rows


def shared_note(disc: dict) -> str:
    o = disc["options"]
    # 5.25.16 (run 23, item 67): "features where metro equals the value" was the program's wording, not a reader's
    what = re.sub(r"[_\s]+", " ", str(o["field"])).strip()
    what = what.lower() if what.isupper() or "_" in str(o["field"]) else what
    how = f"One map for each {what}." if o["mode"] == "filter" else f"One map for each {what}, framed on it; the others stay as context."
    if o.get("by") == "time":
        w = disc["time"]["word"]
        how = (f"One page per {w}, in time order, all on the same frame. "
               + (f"Each page shows every feature up to its {w}; that {w}'s own features are larger and in the second color"
                  + ((", and the features still planned are small grey dots." if later_label(o, disc["time"]["unit"], disc["values"]) == "Planned"
                      else ", and the later features are small grey dots.") if o.get("planned") else ".")     # 5.20.0: a past series has none planned
                  if o["cumulative"] else f"Each page shows its own {w} only."))
    sh = disc["shared"]
    if sh and sh.get("bivariate"):
        b = sh["bivariate"]
        ex = ", ".join(f"{e:,.{b['x']['decimals']}f}" for e in b["x"]["edges"])
        ey = ", ".join(f"{e:,.{b['y']['decimals']}f}" for e in b["y"]["edges"])
        return f"{how} All maps use the same bivariate classes (x edges {ex}; y edges {ey}), so a color means the same thing on every page."
    nd = disc.get("nodata_pages") or []
    nd_line = ((" Some places have no data, and the key says so, on: " + ", ".join(nd[:8])
                + (f" and {len(nd) - 8} more" if len(nd) > 8 else "") + ".") if nd else "")
    if sh and sh.get("categorical"):
        return (f"{how} All maps use the same categories in the same colors, in one order, so a category missing from a page keeps its color on "
                f"the others.{nd_line}")
    if sh:
        edges = ", ".join(f"{e:,.{sh['decimals']}f}" for e in sh["edges"])
        return (f"{how} All maps use the same classes, with edges at {edges}, so a color means the same thing on every page and the pages can be "
                f"compared.{nd_line}")
    if o["shared_classes"]:
        return f"{how} The maps share their colors and legend."
    return f"{how} Classes were set for each map on its own, so colors are not comparable between pages."


# ---------------------------------------------------------------------------------------------------------------- contact sheet (0.27/0.28)
SHEET_DROP = ("gm-title", "gm-legend", "gm-inset", "gm-logo", "gm-north", "gm-footer", "gm-page", "gm-scalebar")   # each tile is the bare map
SHEET_PAD = 0.06                  # a tile shows its data's box with this much room round it (the page's frame also holds room for its elements)
SHEET_MAX = 24
SHEET_GAP_MM = 4.0
SHEET_CAPTION_MM = 5.0


def _tile_svg(svg: str, rect: list, prefix: str, keep_only: str | None = None) -> str:
    """The inside of one page's SVG for a nested <svg>: the element groups in SHEET_DROP removed (or, with `keep_only`, everything but that
    group and the defs and styles), every id prefixed so the tiles' clips and patterns do not collide. -> the children as text."""
    import re as _re
    from lxml import etree as ET
    root = ET.fromstring(svg.encode("utf-8"), ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True))

    def cls(el) -> set:
        return set(str(el.get("class") or "").split())
    for el in list(root.iter()):
        if not isinstance(el.tag, str) or el.getparent() is None:
            continue
        c = cls(el)
        tag = ET.QName(el).localname
        if keep_only:
            if el.getparent() is root and tag not in ("defs", "style") and keep_only not in c:
                root.remove(el)
        elif c & set(SHEET_DROP) or tag in ("title", "desc"):
            el.getparent().remove(el)
    inner = "".join(ET.tostring(ch, encoding="unicode") for ch in root)
    inner = _re.sub(r'\bid="([^"]+)"', lambda m: f'id="{prefix}{m.group(1)}"', inner)
    inner = _re.sub(r'url\(#([^)]+)\)', lambda m: f"url(#{prefix}{m.group(1)})", inner)
    inner = _re.sub(r'href="#([^"]+)"', lambda m: f'href="#{prefix}{m.group(1)}"', inner)
    return inner


def _data_box_mm(rendered, plan) -> list[float]:
    """The data's box on the page, in mm (from the plan's data extent and the page's map window), with SHEET_PAD round it, inside the frame."""
    mw = rendered.report["map_window"]
    fr, vis = mw["rect_mm"], mw["extent"]
    ex = [float(v) for v in plan.extent]
    fx = (fr[2] - fr[0]) / ((vis[2] - vis[0]) or 1.0)
    fy = (fr[3] - fr[1]) / ((vis[3] - vis[1]) or 1.0)
    x0, x1 = fr[0] + (ex[0] - vis[0]) * fx, fr[0] + (ex[2] - vis[0]) * fx
    y0, y1 = fr[1] + (vis[3] - ex[3]) * fy, fr[1] + (vis[3] - ex[1]) * fy
    px, py = (x1 - x0) * SHEET_PAD, (y1 - y0) * SHEET_PAD
    return [max(fr[0], x0 - px), max(fr[1], y0 - py), min(fr[2], x1 + px), min(fr[3], y1 + py)]


def sheet_grid(n: int, aspect: float, w: float, h: float) -> tuple[int, int, float, float]:
    """(columns, rows, tile width, tile height) that make the tiles largest in a w x h area, each tile of `aspect` (w / h) with its caption."""
    best = (1, n, 0.0, 0.0)
    for cols in range(1, n + 1):
        rows = -(-n // cols)
        tw = min((w - (cols - 1) * SHEET_GAP_MM) / cols, ((h - (rows - 1) * SHEET_GAP_MM) / rows - SHEET_CAPTION_MM) * aspect)
        if tw > best[2]:
            best = (cols, rows, tw, tw / aspect)
    return best


def contact_sheet(results: list[dict], disc: dict) -> tuple[str | None, list[dict]]:
    """1.0.0 (TODO M7): the atlas's maps side by side on one sheet of the pages' own size, each tile the bare map (data, names, scale bar) with
    its value as the caption, one legend (the classes are shared, so the first page's legend is every page's), the title and the source lines.
    1.3.0 (R1-PANEL): drawn on the panel sheet's path (sheet.compose): each map is drawn again in its tile's own frame, at most 24 tiles.
    -> (SVG or None, findings)."""
    import copy as _copy

    import sheet as sh
    fs = []
    ok = [r for r in results if r.get("objects") and r["ok"]]
    if not disc.get("shared") and not disc.get("stack") and disc.get("kind") != "raster":
        return None, [finding("MAP-ATL-010", "INFO", "no contact sheet: the maps do not share their classes (shared_classes is off), so one legend cannot stand for them")]
    if len(ok) > SHEET_MAX:
        return None, [finding("MAP-ATL-010", "INFO", f"no contact sheet: {len(ok)} maps is more than one sheet holds legibly ({SHEET_MAX}); filter the values or split the atlas")]
    if not ok:
        return None, fs
    plans = [_copy.copy(r["objects"]["plan"]) for r in ok]
    p0 = plans[0]
    scales = {round(float(r["objects"]["rendered"].report["scale"]["scale_denominator"] or 0), -3) for r in ok}
    tpl = lo_apply(p0)
    sheet_d = {"id": f"{disc.get('base_id') or p0.spec['id']}-contact-sheet",
               "title": {"text": str(disc.get("base_title") or ""), "subtitle": f"{len(ok)} maps, one legend: the classes are the same on every map"
                                                                             + ("; each map is at its own scale" if len(scales) > 1 else "")},
               "arrangement": {"gap_mm": SHEET_GAP_MM, "caption": "below"},
               "shared": {"extent": "each", "scale": "each", "legend": "shared", "locator": "none", "north_arrow": "none", "scale_bar": "each", "sources": "one"}}
    n = len(ok)
    area = lo_rect(tpl)
    exts = [[float(v) for v in p.extent] for p in plans]
    aspect = sorted((e[2] - e[0]) / max(e[3] - e[1], 1e-9) for e in exts)[n // 2]     # the median map shape
    best = (1, n, 0.0)
    for c in range(1, n + 1):                         # the arrangement that draws the maps largest
        r_ = -(-n // c)
        tw = (area.w * 0.78 - (c - 1) * SHEET_GAP_MM) / c
        th = (area.h - (r_ - 1) * SHEET_GAP_MM) / r_ - SHEET_CAPTION_MM
        size = min(tw, th * aspect)
        if size > best[2]:
            best = (c, r_, size)
    sheet_d["arrangement"].update(columns=best[0], rows=best[1])
    if disc.get("stack"):
        bars = stack_means(ok, disc)
        if bars:
            lt = next((str((ly.get("legend") or {}).get("title") or "") for ly in p0.spec.get("layers") or [] if ly.get("id") == disc.get("layer")), "")
            um = re.search(r"\(([^()]+)\)\s*$", lt)
            sheet_d["band_chart"] = {"title": "Average over the cells with data" + (f" ({um.group(1)})" if um else ""), "bars": bars}
    try:
        comp = sh.compose(sheet_d, [{"plan": p, "caption": str(r["value"])} for p, r in zip(plans, ok)], tpl, contact=True)
    except sh.SheetError as ex:
        return None, [finding("MAP-ATL-010", "INFO", f"no contact sheet: {ex}")]
    g = comp["report"].get("grid") or {}
    fs.append(finding("MAP-ATL-010", "INFO", f"contact sheet: {n} maps in {g.get('columns')} x {g.get('rows')} tiles of "
                      f"{(g.get('panel_mm') or [0, 0])[0]:.0f} x {(g.get('panel_mm') or [0, 0])[1]:.0f} mm, one shared legend"))
    _LAST_RUN["contact"] = {"svg": comp["svg"], "plan": p0, "title": f"{disc.get('base_title') or ''}: contact sheet",
                            "alt": sh.sheet_alt([str(r["value"]) for r in ok]) if hasattr(sh, "sheet_alt") else ""}
    return comp["svg"], fs


def stack_means(ok: list[dict], disc: dict) -> list[list] | None:
    """5.25.13 (run 20, issue 59-9): each page's band averaged over its cells with data, for the contact sheet's chart; month pages are named
    by the month's short name (May), others by their page name. None when the file cannot be read."""
    import numpy as np
    import raster_io
    st = disc["stack"]
    path = st.get("path")
    if not path or not Path(path).exists():
        return None
    rio = raster_io._rasterio()
    out = []
    try:
        with rio.open(path) as ds:
            for r in ok:
                v = str(r["value"])
                if v not in st["bands"]:          # a page's value can come back as its label (May 2025)
                    v = next((k for k, lab in ((disc.get("time") or {}).get("labels") or {}).items() if lab == v), v)
                b = st["bands"].get(v)
                if b is None:
                    continue
                a = ds.read(int(b), masked=True)
                arr = np.asarray(a.compressed() if hasattr(a, "compressed") else a, float)
                arr = arr[np.isfinite(arr)]
                if not arr.size:
                    continue
                lab = (disc.get("time") or {}).get("labels", {}).get(v, v)
                if (disc.get("time") or {}).get("unit") == "month":
                    lab = str(lab).split()[0][:3]
                out.append([lab, round(float(arr.mean()), 1)])
    except Exception:  # noqa: BLE001 - the chart is an addition; a file that cannot be read leaves it out
        return None
    return out or None


def lo_apply(plan):
    import layout as lo
    tpl = lo.apply_layout(lo.load_template(plan.spec.get("template") or plan.tpl_name), {"elements": {"title": {"placement": "outside"}}}, classic=True)
    tpl["name"] = plan.tpl_name
    return tpl


def lo_rect(tpl):
    import layout as lo
    return lo.rect_of(tpl["map"])


def combine_pdf(index_pdfs: list[bytes], map_pdfs: list[tuple[str, bytes]], props: dict, title: str, subject: str) -> bytes:
    """Index pages first, then each map; an outline entry for every map. The Info dictionary and XMP carry the hidden accreditation."""
    import io

    import map_export as mx
    import pikepdf
    pdf = pikepdf.new()
    for b in index_pdfs:
        with pikepdf.open(io.BytesIO(b)) as src:
            pdf.pages.extend(src.pages)
    first = len(pdf.pages)
    for _, b in map_pdfs:
        with pikepdf.open(io.BytesIO(b)) as src:
            pdf.pages.extend(src.pages)
    with pdf.open_outline() as ol:
        if index_pdfs:
            ol.root.append(pikepdf.OutlineItem("Index", 0))
        for i, (name, _) in enumerate(map_pdfs):
            ol.root.append(pikepdf.OutlineItem(name, first + i))
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    return mx.stamp_pdf(buf.getvalue(), props, title, subject)


def page_count(b: bytes) -> int:
    import io

    import pikepdf
    with pikepdf.open(io.BytesIO(b)) as p:
        return len(p.pages)


# ---------------------------------------------------------------------------------------------------------------- by: time in the pipeline (M15)
def plan_extra(d: dict) -> dict:
    """The animation's share of the plan's cost: frame renders and files (counted per period and size), or nothing."""
    o = d["options"]
    if not o.get("animate"):
        return {}
    if o.get("by") != "time":
        raise AtlasError("animate needs by: time (one page per period); this atlas is one map per value")
    import animate as an
    return an.cost(len(d["values"]), an.check_sizes(o["animate_sizes"]), o["animate"])


_CLOCK_OR_DATE = re.compile(r"\d{1,2}:\d{2}|\d{4}|\d{4}-\d{2}(-\d{2})?|\d{4}[- ]?Q[1-4]")


def values_are_periods(d: dict) -> bool:
    """5.25.16 (run 23, item 68): an atlas by a field of clock times or dates (a transit reach at 24 departure times) is a run in time order
    like an atlas made with by: time, so it can be played too. True when its pages filter one frame and every value is a time in order."""
    vals = [str(v) for v in d.get("values") or []]
    return bool(len(vals) >= 2 and d["options"].get("by") == "field" and d["options"].get("mode") == "filter"
                and all(_CLOCK_OR_DATE.fullmatch(v) for v in vals) and vals == sorted(vals, key=lambda v: v.zfill(5)))


def package_time(d: dict, results: list[dict], dest: Path, meta: dict, add_file) -> None:
    """A by-time atlas also keeps each period's MapSpec in time order (specs/, what the animation draws from) and its periods in atlas.json."""
    import shutil
    clock = values_are_periods(d)
    if d["options"].get("by") != "time" and not clock:
        return
    sd_ = dest / "specs"
    sd_.mkdir(parents=True, exist_ok=True)
    if clock:
        rows = []
        for i, r in enumerate(results, 1):
            name = f"{i:03d}-{Path(r['spec']).name}"
            shutil.copy2(r["spec"], sd_ / name)
            add_file(sd_ / name, "spec")
            rows.append({"period": str(r["value"]), "label": str(r["value"]), "features": r["features"], "spec": f"specs/{name}"})
        meta.update({"by": "field", "time_field": d["field"], "base_id": d["base_id"], "title": d["base_title"], "periods": rows})
        return
    for r in results:
        shutil.copy2(r["spec"], sd_ / Path(r["spec"]).name)
        add_file(sd_ / Path(r["spec"]).name, "spec")
    o = d["options"]
    meta.update({"by": "time", "time_field": d["field"], "unit": d["time"]["unit"], "cumulative": o["cumulative"], "base_id": d["base_id"], "title": d["base_title"],
                 "periods": [{"period": r.get("period"), "label": r["value"], "features": r["features"], "new": r.get("new"), "spec": f"specs/{Path(r['spec']).name}",
                              **({"dates": d["picture"]["dates"].get(r.get("period"))} if d.get("picture") else {})}
                             for r in results]})
    if d.get("picture"):
        meta.update({"picture_layer": d["layer"], "picture_entry": d["picture"]["entry"]})
    if d.get("stack"):
        meta.update({"stack_layer": d["layer"], "stack_file": d["stack"]["file"], "stack_bands": d["stack"]["bands"]})


def stage_animate(c) -> dict:
    """map-atlas-run stage 'animate' (by: time with animate=gif,mp4): the GIF and MP4 at each size, from the packaged specs."""
    a = c.results.get("atlas") or {}
    d = a.get("disc") or {}
    o = d.get("options") or {}
    if not o.get("animate"):
        return {"ok": True, "summary": "no animation asked for", "findings": []}
    import animate as an
    dest = Path(c.results["dest"])
    try:
        r = an.animate(dest, dest / "animation", sizes=o["animate_sizes"], formats=o["animate"], hold=o["hold"], last_hold=o["last_hold"],
                       brand=c.options.get("brand"), stem=d.get("base_id"))
    except an.AnimateError as ex:
        return {"ok": False, "summary": str(ex)[:160], "findings": [finding("MAP-OUT-013", "BLOCK", str(ex))]}
    for f in r["files"]:
        c.add_file(Path(f["path"]), "animation")
    meta_p = dest / "atlas.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    meta["animation"] = [{"file": f"animation/{Path(f['path']).name}", **{k: v for k, v in f.items() if k != "path"}} for f in r["files"]]
    meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    kinds = ", ".join(Path(f["path"]).name for f in r["files"])
    return {"ok": not r["blocked"], "summary": f"{len(r['files'])} animation file(s): {kinds}" + (f"; {r['notes'][0]}" if r["notes"] else ""), "findings": r["findings"]}


# ---------------------------------------------------------------------------------------------------------------- tile basemaps (1.12.0)
def tile_groups(maps: list[dict]) -> dict:
    """{composite key: first page spec that uses it} for pages that keep a tile basemap (`basemap.prepared_as`)."""
    out: dict = {}
    for m in maps:
        key = (gc.load_mapspec(Path(m["spec"])).get("basemap") or {}).get("prepared_as")
        if key and key not in out:
            out[key] = m["spec"]
    return out


def prepare_tiles(maps: list[dict], *, tier: str = "T1", http=None, env=None, sleep=None) -> dict:
    """The tile composites an atlas's pages need: one per distinct page extent, each inside the provider's cap for one map, and all of them
    together inside basemap_render.HARD_CAP tiles (an atlas is one deliverable, not a way round the cap). When the total would pass it, or a
    composite cannot be made, the pages are rewritten to the bundled basemap and a finding says why. -> {composites, tiles, fetched, findings}."""
    import time
    import yaml
    import basemap_render as br
    groups = tile_groups(maps)
    fs: list[dict] = []
    if not groups:
        return {"composites": 0, "tiles": 0, "fetched": 0, "findings": fs}

    def to_bundled(why: str, sev: str = "WARN"):
        for m in maps:
            s = gc.load_mapspec(Path(m["spec"]))
            if (s.get("basemap") or {}).get("prepared_as"):
                s["basemap"] = {"provider": "bundled"}
                Path(m["spec"]).write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
        fs.append(finding("MAP-ATL-004", sev, f"the atlas draws the bundled basemap: {why}"))

    plans = {}
    for key, spec in groups.items():
        p = br.plan_render(spec, tier=tier, env=env)
        if not p["ok"]:
            why = next((f["message"] for f in p["findings"] if f["severity"] == "BLOCK"), "the tiles cannot be planned")
            to_bundled(why)
            return {"composites": 0, "tiles": 0, "fetched": 0, "findings": fs}
        plans[key] = p
    total = sum(len(p["plan"]["tiles"]) for p in plans.values())
    if total > br.HARD_CAP:
        to_bundled(f"its {len(plans)} page extents need {total} tiles together, more than the {br.HARD_CAP} one deliverable may take; "
                   "use fewer pages, mode=filter (one extent for all pages) or your own tile file")
        return {"composites": 0, "tiles": total, "fetched": 0, "findings": fs}
    fetched = 0
    for key, spec in groups.items():
        r = br.render(spec, tier=tier, http=http, env=env, outroot=br.out_dir(key), **({"sleep": sleep} if sleep else {"sleep": time.sleep}))
        if not r["ok"]:
            why = next((f["message"] for f in r["findings"] if f["severity"] == "BLOCK"), "a composite could not be made")
            to_bundled(why)
            return {"composites": 0, "tiles": total, "fetched": fetched, "findings": fs}
        fetched += int(r["record"].get("fetched") or 0)
        fs += [f for f in r["findings"] if f["severity"] == "WARN"]
    fs.append(finding("MAP-ATL-004", "INFO", f"tile basemap kept: {len(groups)} composite(s) for {sum(1 for m in maps)} page(s), {total} tile(s), "
                      f"{fetched} fetched now and the rest read from the cache"))
    return {"composites": len(groups), "tiles": total, "fetched": fetched, "findings": fs}


def _has_library_picture(spec_path) -> bool:
    import imagery
    s = gc.load_mapspec(Path(spec_path))
    return any(str(ly.get("role")) == "raster" and str((ly.get("source") or {}).get("type")) == "ref"
               and imagery.stac_block(str((ly.get("source") or {}).get("id"))) is not None for ly in s.get("layers") or [])


def prefetch_imagery(maps: list[dict], *, template=None, http=None) -> list[dict]:
    """5.14.0 (E2 finished, 3.7 minutes a page): before the pages are built,
    each page's imagery window is found by planning it up to the read (nothing fetched), and the pages that read the same picture with the same
    settings get one read of their windows' union (imagery.prefetch_union). Each page's own read then cuts its window from it. -> findings."""
    import imagery
    if len(maps) < 2 or not _has_library_picture(maps[0]["spec"]):
        return []
    groups: dict = {}
    for m in maps:
        try:
            got = imagery.layer_of_spec(m["spec"], template=template)
        except imagery.ImageryError:
            continue
        key = (got["entry"], json.dumps(got.get("source") or {}, sort_keys=True, default=str))
        groups.setdefault(key, []).append(list(got["bounds"]))
    fs = []
    for (eid, src_j), wins in groups.items():
        if len(wins) < 2:
            continue                                   # pages with their own dates (an atlas by time) each read their own picture
        try:
            r = imagery.prefetch_union(eid, wins, json.loads(src_j), http=http)
        except imagery.ImageryError as ex:
            fs.append(finding("MAP-ATL-011", "INFO", f"{eid}: the pages' pictures are read page by page ({str(ex).splitlines()[0][:200]})"))
            continue
        if r is None:
            fs.append(finding("MAP-ATL-011", "INFO", f"{eid}: the {len(wins)} pages' windows together are past {imagery.UNION_MAX_PX:,} pixels a side at the "
                              "finest cells a page needs, so each page reads its own picture"))
        else:
            px = (r["record"].get("grid") or {}).get("pixels") or []
            fs.append(finding("MAP-ATL-011", "INFO", f"{eid}: one read of the {len(wins)} pages' windows together"
                              + (f" ({px[0]:,} x {px[1]:,} pixels)" if len(px) == 2 else "") + "; each page is cut from it",
                              {"entry": eid, "pages": len(wins), "cached": bool(r["record"].get("cached"))}))
    return fs


# ---------------------------------------------------------------------------------------------------------------- the whole run (the pipeline calls the pieces; this is the CLI path)
def index_noun(disc: dict) -> str:
    """What the index page counts, in the reader's words: the key's own noun where it is known ("ZIP codes"), else areas, places or lines."""
    noun = str(disc.get("noun") or "").strip()
    if noun:
        return noun[:1].upper() + noun[1:]
    g = disc.get("gdf")
    dim = int(g.geometry.iloc[0].geom_type.replace("Multi", "") == "Polygon") * 2 + int("Line" in g.geometry.iloc[0].geom_type) if g is not None and len(g) else -1
    return {2: "Areas", 1: "Lines", 0: "Places"}.get(dim, "Items")


def _no_other_sheet(f: dict, one_frame: bool = False) -> str:
    """5.29.0 (first pass 67-37, 50-36): the pages of an atlas share one sheet, so a page is not told to take another (three pages, three sheets), and
    in an atlas with one frame for all its pages a page is not told to zoom."""
    if f["id"] != "MAP-CART-009":
        return f["message"]
    if one_frame and "fills only" in f["message"]:
        return re.sub(r"; zoom the extent or choose a template.*$", " (the pages share one frame)", f["message"])
    return re.sub(r" or choose a template that fits the shape better(?: \([^)]*\))?|template [\w-]+ suits a subject [\d.]+ times as wide as it is tall, or ", "", f["message"])


def build_all(spec_path, disc: dict, maps: list[dict], work: Path, formats: list[str], *, brand=None, template=None, http=None) -> list[dict]:
    import build_map as bm
    import label_engine
    import map_plan as mp
    results = []
    pre = prefetch_imagery(maps, template=template, http=http)          # 5.14.0: the pages' picture read once
    fmts = list(dict.fromkeys(["pdf"] + [f for f in formats if f in ("pdf", "png", "svg", "geopdf", "geotiff")]))     # 0.26.0: georeferenced pages too
    one_frame = len(maps) > 1 and len({json.dumps(gc.load_mapspec(Path(m["spec"])).get("extent"), sort_keys=True, default=str) for m in maps}) == 1
    with (label_engine.steady() if one_frame else contextlib.nullcontext()) as names:
        for i, m in enumerate(maps, 1):
            budget.progress(f"page {i} of {len(maps)}: {m['value']}")
            d = work / "maps" / m["slug"]
            try:
                res = bm.build(m["spec"], str(d), fmts, brand=brand, template=template, strict=False, keep=True)
            except mp.PlanError as ex:
                results.append({**m, "ok": False, "files": [], "findings": [finding("MAP-ATL-005", "BLOCK", f"[{m['value']}] cannot be built: {' '.join(x.strip() for x in str(ex).splitlines() if x.strip())[:300]}")], "objects": None})
                continue
            if names is not None:
                names.page()
            obj = res.pop("_objects", None)
            fs = []
            for f in res["findings"]:
                g = dict(f)
                if disc["options"]["mode"] == "focus" and f["id"] == "MAP-CART-009" and "cut by the frame" in f["message"]:
                    g["severity"] = "INFO"                  # a focus map is framed on a few features; the rest are context on purpose
                g["message"] = f"[{m['value']}] {_no_other_sheet(f, one_frame)}"
                fs.append(g)
            ok = not res["blocked"]
            results.append({**m, "ok": ok, "files": res["files"], "findings": fs, "objects": obj, "stem": res["stem"], "fit": (res.get("report") or {}).get("fit"),
                            "legend_place": (res.get("report") or {}).get("legend_place"), **page_record(res)})
        if pre and results:
            results[0]["findings"] = pre + results[0]["findings"]
        out = share_fit(results, work, fmts, brand=brand, template=template)
        out = share_legend(out, work, fmts, brand=brand, template=template)
    nodata_note(out, disc)
    # 5.24.0 (spec one-contract W1; audits RM-01, RM-16, PS-21): the pages of this run, for the atlas's own record (atlas.build reads them
    # after the pipeline returns; the pipeline's stages call this module, so the run is kept here and not in the pipeline's context)
    _LAST_RUN.clear()
    _LAST_RUN.update(work=str(work), disc=disc, results=out)
    return out


def page_record(res: dict) -> dict:
    """5.24.0 (audits RM-16, PS-21, L-09): what one page's build said beyond its findings, kept for the atlas's record: its ledger of checks,
    its deviations from the standing defaults, what did not apply to it, and its brand, template and CRS. A page inside the atlas writes
    no record of its own (build_map writes none inside a caller's frame session); the atlas writes one for all of them."""
    return {"checks": dict(res.get("checks") or {}), "deviations": res.get("deviations"), "not_applicable": res.get("not_applicable"),
            "brand": res.get("brand"), "template": res.get("template"), "crs": res.get("crs"), "display": res.get("display")}


def nodata_note(results: list[dict], disc: dict) -> None:
    """5.24.0 (spec one-contract W6; audit PAR-16): the pages share their classes, so their keys are the same, except for the No data row,
    which a page's key has only when that page has features with no data. Which pages have it is kept in `disc` and said in the shared
    note (the index page, atlas.json and the methods note), so a reader is told why one page's key has a row the others have not."""
    have, n = [], 0
    for r in results:
        plan = (r.get("objects") or {}).get("plan")
        if plan is None:
            continue
        n += 1
        if any(row.get("class") == -1 for row in (getattr(r["objects"].get("rendered"), "report", None) or {}).get("key") or []):
            have.append(str(r["value"]))
    disc["nodata_pages"] = have if 0 < len(have) < n else []


def share_fit(results: list[dict], work: Path, fmts: list[str], *, brand=None, template=None) -> list[dict]:
    """1.3.0 (R1-FIT): the pages of one atlas take one fit. The move that suits the worst page (the most cover before the move) is given to every
    page as extent.fit_pan_mm, and the pages whose own move differs are built again, so the frames stay identical from page to page."""
    import build_map as bm
    import map_plan as mp
    import yaml
    fits = [r for r in results if r.get("fit") and r.get("ok")]
    own = [tuple((gc.load_mapspec(Path(r["spec"])).get("extent") or {}).get("bbox") or ()) for r in fits]
    if len(fits) < 2 or len(set(own)) > 1:                 # pages of different places have frames of their own: one move would suit one of them
        return results
    pans = {tuple(r["fit"]["pan_mm"]) for r in fits}
    if len(pans) == 1:
        return results
    worst = max(fits, key=lambda r: (r["fit"]["cover_before"], -fits.index(r)))
    rooms = [r["fit"].get("room_mm") or [0.0, 0.0, 0.0, 0.0] for r in fits]
    lo_x, hi_x = max(rm[0] for rm in rooms), min(rm[1] for rm in rooms)           # a move every page has room for (each room holds 0)
    lo_y, hi_y = max(rm[2] for rm in rooms), min(rm[3] for rm in rooms)
    wx, wy = worst["fit"]["pan_mm"]
    pan = [round(min(max(float(wx), lo_x), hi_x), 1) + 0.0, round(min(max(float(wy), lo_y), hi_y), 1) + 0.0]
    out = []
    for r in results:
        if not r.get("fit") or list(r["fit"]["pan_mm"]) == pan:
            out.append(r)
            continue
        spec = gc.load_mapspec(Path(r["spec"]))
        spec.setdefault("extent", {})["fit_pan_mm"] = pan
        Path(r["spec"]).write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
        d = work / "maps" / r["slug"]
        try:
            res = bm.build(r["spec"], str(d), fmts, brand=brand, template=template, strict=False, keep=True)
        except mp.PlanError:
            out.append(r)
            continue
        obj = res.pop("_objects", None)
        fs = [dict(f, message=f"[{r['value']}] {f['message']}") for f in res["findings"]]
        out.append({**r, "ok": not res["blocked"], "files": res["files"], "findings": fs, "objects": obj, "stem": res["stem"],
                    "fit": (res.get("report") or {}).get("fit"), **page_record(res)})
    return out


def _rebuild_page(r: dict, work: Path, fmts: list[str], edit, *, brand=None, template=None) -> dict | None:
    """One page built again after `edit(spec)` changed its MapSpec. -> the page's new result, or None when its plan failed."""
    import build_map as bm
    import map_plan as mp
    import yaml
    spec = gc.load_mapspec(Path(r["spec"]))
    edit(spec)
    Path(r["spec"]).write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
    try:
        res = bm.build(r["spec"], str(work / "maps" / r["slug"]), fmts, brand=brand, template=template, strict=False, keep=True)
    except mp.PlanError:
        return None
    obj = res.pop("_objects", None)
    fs = [dict(f, message=f"[{r['value']}] {f['message']}") for f in res["findings"]]
    return {**r, "ok": not res["blocked"], "files": res["files"], "findings": fs, "objects": obj, "stem": res["stem"],
            "fit": (res.get("report") or {}).get("fit"), "legend_place": (res.get("report") or {}).get("legend_place"), **page_record(res)}


def share_legend(results: list[dict], work: Path, fmts: list[str], *, brand=None, template=None) -> list[dict]:
    """5.25.13 (run 20, issue 60-39): a page whose legend would hide a whole part of its data moves the legend to a free corner, so the key of
    a realms atlas sat in three corners on six pages and jumped about in its timelapse. When the pages' corners differ, every page takes one
    corner: the corner a moved page chose, tried in order of use, kept when it hides no part of any page; otherwise each page keeps its own."""
    places = [(r, r.get("legend_place")) for r in results if r.get("ok") and r.get("legend_place")]
    corners = {p["corner"] for _, p in places}
    if len(places) < 2 or len(corners) < 2:
        return results
    moved = [p["corner"] for _, p in places if p.get("moved")]
    order = sorted(set(moved), key=lambda c: (-moved.count(c), moved.index(c)))
    for cand in order:
        trial, bad = [], False
        for r in results:
            lp = r.get("legend_place")
            if not r.get("ok") or not lp or lp["corner"] == cand:
                trial.append(r)
                continue

            def _set(spec, c=cand):
                spec.setdefault("extent", {})["fit_legend_corner"] = c
            nr = _rebuild_page(r, work, fmts, _set, brand=brand, template=template)
            if nr is None or not nr.get("legend_place") or nr["legend_place"].get("hides") or nr["legend_place"]["corner"] != cand:
                bad = True
                break
            trial.append(nr)
        if not bad:
            return trial
    for r in results:                                  # no one corner suits every page: each page keeps its own, written back as built
        def _unset(spec):
            (spec.get("extent") or {}).pop("fit_legend_corner", None)
        if (gc.load_mapspec(Path(r["spec"])).get("extent") or {}).get("fit_legend_corner"):
            _rebuild_page(r, work, fmts, _unset, brand=brand, template=template)
    return results


# ---------------------------------------------------------------------------------------------------------------- the atlas as one deliverable (5.24.0)
def _module():
    """This module as the pipeline's stages import it (`atlas`), also when this file runs as __main__, so the run they kept is read."""
    import atlas as me
    return me


def build(spec_path, out_dir, formats=None, *, options: dict | None = None, brand=None, template=None, strict: bool = False,
          draft: bool = False) -> dict:
    """An atlas from its MapSpec: the map-atlas-run pipeline (plan, build every page under the standing rules, assemble the index, the
    combined PDF and the contact sheet, package), then the atlas's own finish (see `finish`). `options` are the pipeline's atlas options
    (layer, field, by, mode, values, max_maps, shared_classes, index_page, title, title_value, contact_sheet, tiles, unit, cumulative, ...).
    -> the atlas's result record (a dict; `_result_path` is the record's file)."""
    import pipelines as pl
    fmts = [f for f in (formats or ["pdf"]) if f]
    opt = {**(options or {}), "out": str(out_dir), "formats": fmts, **({"brand": brand} if brand else {}), **({"template": template} if template else {})}
    _module()._LAST_RUN.clear()
    p = pl.plan("map-atlas-run", {"spec": str(spec_path)}, opt)
    r = pl.run("map-atlas-run", {"spec": str(spec_path)}, opt, confirm=p.get("confirm_token")) if p.get("ok") else p
    return finish(spec_path, out_dir, r, strict=strict, draft=draft)


def collapse_put_backs(findings: list[dict], n_pages: int) -> list[dict]:
    """5.24.0 (audits RM-16, PS-21): every page put the same default back and said so, so one key was "put back" once per page (a dark
    theme on a three-page atlas: three lines, counted as three). Each put-back is said once, with the number of pages it was put back on."""
    out, groups, same = [], {}, {}
    for f in findings:
        if f.get("id") != "MAP-POL-001":
            # 5.25.9 (run 17, item 49, issue x): a finding every page raised (MAP-CART-009 on each of 35 timelapse frames: 176 WARN lines)
            # is said once, with the number of pages; the first page's numbers stand for the rest
            msg = re.sub(r"^\[[^\]]*\]\s*", "", str(f.get("message") or ""))
            key = (f.get("id"), f.get("severity"), re.sub(r"-?\d+(?:\.\d+)?", "#", msg)) if n_pages > 1 and f.get("id") else None
            if key is None:
                out.append(f)
                continue
            g = same.get(key)
            if g is None:
                g = same[key] = {**f, "message": msg, "_n": 0}
                out.append(g)
            g["_n"] += 1
            continue
        d = f.get("detail") if isinstance(f.get("detail"), dict) else {}
        msg = re.sub(r"^\[[^\]]*\]\s*", "", str(f.get("message") or ""))
        key = (d.get("key"), str(d.get("asked_for")), str(d.get("drawn"))) if d.get("key") else ("message", msg)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {**f, "message": msg, "detail": dict(d), "_n": 0}
            out.append(g)
        g["_n"] += 1
    for g in same.values():
        n = g.pop("_n")
        if n > 1:
            g["message"] = f"{g['message']} (on {n} of {n_pages} pages; the numbers are the first page's)"
            g["detail"] = {**(g.get("detail") if isinstance(g.get("detail"), dict) else {}), "pages": n}
    for g in groups.values():
        n = g.pop("_n")
        if n_pages > 1:
            g["message"] = f"{g['message']} (on {n} of {n_pages} pages)"
            g["detail"]["pages"] = n
    return out


def atlas_deviations(pages: list[dict]) -> dict | None:
    """5.24.0 (audits PS-21, RM-16): the atlas's deviations block. Every page is the same MapSpec with its value written in, so the first
    page's table stands for the atlas (counts, items, what the intent set); a default put back is listed once with the number of pages."""
    devs = [pg["deviations"] for pg in pages if isinstance(pg.get("deviations"), dict)]
    if not devs:
        return None
    first = devs[0]
    rev: dict = {}
    for d in devs:
        for r_ in d.get("reverted") or []:
            e = rev.setdefault(str(r_.get("key")), {**r_, "pages": 0})
            e["pages"] += 1
    n = len(pages)
    line = re.sub(r";\s*\d+ put back to the default$", "", str(first.get("line") or "deviations from the defaults: not checked"))
    out = {k: first[k] for k in ("policy_version", "items", "counts", "free", "mode", "intent_set") if k in first}
    out.update(line=line + f" (the MapSpec of each of the {n} page(s))" + (f"; {len(rev)} put back to the default" if rev else ""),
               reverted=list(rev.values()), pages=n,
               unexplained_lines=[f"{r_.get('line')}" + (f" (on {r_['pages']} of {n} pages)" if n > 1 else "") for r_ in rev.values()]
               or list(first.get("unexplained_lines") or []))
    out.setdefault("intent_set", [])
    return out


def atlas_not_applicable(pages: list[dict]) -> dict | None:
    """L-09: what did not apply was left out page by page (policy.applicability) and the count was dropped; it is counted for the atlas."""
    nas = [pg["not_applicable"] for pg in pages if isinstance(pg.get("not_applicable"), dict) and pg["not_applicable"].get("count")]
    if not nas:
        return None
    return {"count": sum(int(n["count"]) for n in nas), "ids": sorted({i for n in nas for i in n.get("ids") or []}),
            "why": "; ".join(dict.fromkeys(str(n.get("why") or "") for n in nas))}


def _file_checks(path, plan, *, checks, size_mm=None, dpi=None, pages=None) -> list[dict]:
    """5.24.0 (spec one-contract W5; audits L-10, BLD-16): the output and brand guards of one written file (deliver.file_checks). An edition
    without it yet runs the same guards here, as build_map calls them; a file of several pages (the combined PDF) is told as a count, and a
    file with no template size is held to its own."""
    import deliver
    fc = getattr(deliver, "file_checks", None)
    if fc is not None:
        return list(fc(path, plan, checks=checks, size_mm=size_mm, dpi=dpi) or [])
    import lint_run
    import output_lint
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".svg":
        text = p.read_text(encoding="utf-8")
        return checks.run("brand", lambda: lint_run.guard_findings(text, plan)) + checks.run("output", lambda: output_lint.check_svg(text))
    if ext == ".pdf":
        def pdf():
            out = []
            for f in output_lint.check_pdf(str(p), tuple(size_mm) if size_mm else (0.0, 0.0), fonts_allowed=lint_run.pdf_fonts(plan) if plan else None):
                msg = str(f.get("message") or "")
                if not size_mm and f.get("id") == "MAP-OUT-001" and msg.startswith("the PDF page is"):
                    continue                              # no template size to hold the pages to: each page is its map's own size
                if f.get("id") == "MAP-OUT-002" and msg.startswith("the PDF has") and isinstance(f.get("detail"), int):
                    if pages is None or f["detail"] == pages:
                        f = {**f, "severity": "INFO", "message": f"{p.name} has {f['detail']} pages", "detail": {"pages": f["detail"]}}
                out.append(f)
            return out
        return checks.run("output", pdf)
    if ext == ".png":
        def png():
            if dpi is None:
                return []
            info = output_lint.png_info(str(p))
            size = tuple(size_mm) if size_mm else (info["width"] / float(dpi) * 25.4, info["height"] / float(dpi) * 25.4)
            return output_lint.check_png(str(p), size, float(dpi))
        return checks.run("output", png)
    checks.ran("output", 0)
    return []


def _png_stamped(path) -> bool:
    import output_lint
    try:
        return "Accreditation" in (output_lint.png_info(str(path)).get("text") or [])
    except Exception:  # noqa: BLE001 - an unreadable PNG is said by the file check
        return True


CONTACT_DPI = 300                  # 5.25.11 (run 17, item 50 issue ak): the sheet was written at 150 dpi (1650 px), half a page's resolution


def stamp_contact_png(png: Path, plan, contact: dict | None, dest: Path, dpi: float = CONTACT_DPI) -> list[dict]:
    """5.24.0 (audit BLD-16): the contact sheet's PNG was written straight from the rasteriser, with no dpi, no accreditation and no brand
    properties (every other PNG of the plugin carries them, MAP-OUT-001 and MAP-BRAND-004 read them). It is stamped as a map's PNG is, and the
    deliverable's manifest is told its new hash. A PNG already stamped is left as it is."""
    import hashlib

    import map_brand
    import map_export as mx
    if _png_stamped(png):
        return []
    props = map_brand.props_for(plan.brand, plan.manifest, "png")
    c = contact or {}
    png.write_bytes(mx.stamp_png(png.read_bytes(), dpi, props, str(c.get("title") or png.stem), str(c.get("alt") or "")))
    man = dest / "manifest.json"
    try:
        doc = json.loads(man.read_text(encoding="utf-8"))
        sha = hashlib.sha256(png.read_bytes()).hexdigest()
        for e in doc.get("files") or []:
            if Path(str(e.get("path"))).name == png.name:
                e["sha256"] = sha
        man.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass
    return []


def _named(fs: list[dict], what: str) -> list[dict]:
    """A finding of one of the atlas's own files says which file it is about."""
    return [{**f, "message": f"{what}: {f.get('message')}"} for f in fs]


def finish(spec_path, out_dir, r: dict, *, strict: bool = False, draft: bool = False) -> dict:
    """5.24.0 (spec one-contract W1, W2, W5; audits RM-01, RUB-01, REC-03, L-09, L-10, BLD-16, RM-16, PS-21, R-19): the atlas as one
    deliverable, from the pipeline's answer `r` and the run this module kept. An atlas wrote no result record and named its folder as its
    one file; it dropped the pages' not-applicable count and --strict; its combined PDF, index pages and contact sheet were never read
    back, and the contact sheet's PNG was unstamped; a put-back was said once per page; the atlas's own terms register said nothing to the
    build. It ends in deliver.finish("atlas", ...): every file listed (the combined PDF first), the pages' ledgers merged with the atlas's
    own checks, one deviations block, the register's findings, the record beside the combined PDF (`<id>-atlas.result.json`; in the out
    folder when the atlas stopped before it was packaged). -> the record."""
    import deliver
    import lint_run
    import output_lint
    me = _module()
    run = me._LAST_RUN if me._LAST_RUN.get("work") == str(Path(str(r.get("run_dir") or "")) / "atlas-build") else {}
    disc = run.get("disc") or {}
    pages = list(run.get("results") or [])
    n = len(pages)
    try:
        base_id = disc.get("base_id") or gc.load_mapspec(Path(spec_path)).get("id") or Path(spec_path).stem
    except Exception:  # noqa: BLE001 - a MapSpec that cannot be read: the pipeline's findings say why
        base_id = Path(spec_path).stem
    stem = f"{base_id}-atlas"
    rec = r.get("run") or {}
    dest = Path(str(rec["deliverable"])) if r.get("ok") and rec.get("deliverable") else None
    checks = deliver.Checks()
    fs = collapse_put_backs(deliver.normalise(r.get("findings") or []), n)
    rule_err = []
    for pg in pages:                                   # each page's ledger (its own families ran on its own plan and drawing)
        led = dict(pg.get("checks") or {})
        ru = led.pop("rules", None)
        if isinstance(ru, dict) and ru.get("state") == "crashed":
            rule_err.append(f"[{pg.get('value')}] {ru.get('why')}")
        checks.merge(led, prefix=f"[{pg.get('value')}] ")
    if rule_err:
        checks.crashed("rules", "; ".join(rule_err))
    elif pages:
        checks.ran("rules", sum(1 for f in fs if f.get("id") == "MAP-POL-001"))
    checks.ran("atlas", sum(1 for f in fs if str(f.get("id", "")).startswith("MAP-ATL") or f.get("id") == "MAP-CART-014"))

    def add(found: list[dict]) -> None:                   # a file check may repeat what a page's own check already said
        seen = {(f.get("id"), f.get("message")) for f in fs}
        fs.extend(f for f in deliver.normalise(found) if (f.get("id"), f.get("message")) not in seen)
    plan0 = next(((pg.get("objects") or {}).get("plan") for pg in pages if (pg.get("objects") or {}).get("plan") is not None), None)
    files: list[Path] = []
    written: list[Path] = []
    extra: dict = {"id": base_id, "brand": next((pg.get("brand") for pg in pages if pg.get("brand")), None),
                   "template": next((pg.get("template") for pg in pages if pg.get("template")), None),
                   "crs": next((pg.get("crs") for pg in pages if pg.get("crs")), None), "pages": n,
                   "values": [str(pg.get("value")) for pg in pages], "deliverable": str(dest) if dest else None, "run_dir": r.get("run_dir"),
                   "run_status": rec.get("status"), "deviations": atlas_deviations(pages), "display": display_record.of_builds("atlas", pages)}
    na = atlas_not_applicable(pages)
    if na:
        extra["not_applicable"] = na
    if dest is not None and dest.is_dir():
        combined = dest / f"{base_id}-atlas.pdf"
        contact = [x for x in (dest / f"{base_id}-contact-sheet.png", dest / f"{base_id}-contact-sheet.pdf") if x.is_file()]
        page_files = sorted(f for f in (dest / "maps").rglob("*") if f.is_file() and f.suffix.lower() in (".pdf", ".png", ".svg")) if (dest / "maps").is_dir() else []
        files = [x for x in [combined, *contact, *page_files, dest / "index.csv"] if x.is_file()]
        written = sorted(f for f in dest.rglob("*") if f.is_file())
        if plan0 is not None:
            for c in contact:
                if c.suffix == ".png":
                    stamp_contact_png(c, plan0, run.get("contact"), dest)
        if combined.is_file():
            add(_named(_file_checks(combined, plan0, checks=checks, pages=None), "the combined PDF"))
        for c in contact:
            add(_named(_file_checks(c, plan0, checks=checks, dpi=float(CONTACT_DPI) if c.suffix == ".png" else None), f"the contact sheet {c.suffix[1:].upper()}"))
        iplan = run.get("index_plan") or plan0
        for k, svg in enumerate(run.get("index_svgs") or [], 1):
            add(_named(checks.run("brand", lambda svg=svg: lint_run.guard_findings(svg, iplan))
                       + checks.run("output", lambda svg=svg: output_lint.check_svg(svg)), f"index page {k}"))
        cs = run.get("contact") or {}
        if cs.get("svg") and cs.get("plan") is not None:
            add(_named(checks.run("brand", lambda: lint_run.guard_findings(cs["svg"], cs["plan"])), "the contact sheet"))
        # the atlas's own terms register (R-19): the pipeline's package stage writes it for every caller of the pipeline, but its findings
        # never reached the run (the stage returned none). Read here, and written when no caller wrote it.
        if pages:
            import terms_register as tr
            recs = [x for pg in pages if pg.get("objects") for x in (pg["objects"].get("records") or [])]
            svgs = "".join(pg["objects"]["rendered"].svg for pg in pages if pg.get("objects"))
            aud = next((getattr(pg["objects"].get("plan"), "spec", {}).get("audience") for pg in pages
                        if pg.get("objects") and pg["objects"].get("plan") is not None), None)
            reg = [dest / f"{stem}.TERMS.md", dest / f"{stem}.terms.json"]
            try:
                if all(x.is_file() for x in reg):
                    tdoc, tfs = tr.build(recs, deliverable="atlas", stem=stem, outputs={"svg": svgs}, components=tr.font_components(svgs, ""),
                                         title=disc.get("base_title"), audience=aud)
                    tfs = list(tfs) + list(tr.validate(tdoc))
                    tfiles = reg + sorted(dest.glob(f"{stem}*SHARE-ALIKE*"))
                else:
                    tdoc, tfs, tfiles = tr.for_deliverable(dest, recs, deliverable="atlas", stem=stem, outputs={"svg": svgs}, title=disc.get("base_title"),
                                                           audience=aud)
                    written += [Path(x) for x in tfiles]
            except OSError:
                raise
            except Exception as ex:  # noqa: BLE001 - a register that cannot be read is said (MAP-RUN-005), never a silent pass
                checks.crashed("terms", ex)
            else:
                checks.ran("terms", len(tfs))
                add(tfs)
                extra["terms"] = {"files": [str(x) for x in tfiles], "summary": tdoc.get("summary")}
    else:
        why = next((f"{f['id']}: {str(f.get('message') or '')[:120]}" for f in fs if f.get("severity") == "BLOCK"), "the run did not finish")
        for fam in ("terms", "output"):
            checks.skipped(fam, f"the atlas was not packaged, so no atlas file was written or read back ({why})")
    for fam in checks.against("atlas", draft):         # what the run never reached (a MapSpec that does not plan, a page that blocked)
        checks.skipped(fam, "the atlas stopped before its pages were built" if not pages else "not reached")
    blocked = any(f.get("severity") == "BLOCK" for f in fs)
    extra["summary"] = f"atlas: {base_id}: " + ("blocked" if blocked else f"{n} page(s), {len(files)} file(s)")
    # the shared finish (deliver.py): sorted, `blocked`, --strict (a blocked atlas leaves no files in its folder; the record stays and says
    # why), the record. The job is told by the road itself.
    return deliver.finish("atlas", stem=stem, out_dir=dest if dest is not None and dest.is_dir() else out_dir, files=files, findings=fs,
                          checks=checks, spec_path=spec_path, strict=strict, draft=draft, extra=extra, written=written, link=False)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("op", choices=["plan", "build"])
    ap.add_argument("spec")
    ap.add_argument("--layer")
    ap.add_argument("--field")
    ap.add_argument("--mode", default="filter")
    ap.add_argument("--values", help="the values to map, parted by commas; by semicolons when a value holds a comma")
    ap.add_argument("--max-maps", type=int, default=DEFAULT_MAX)
    ap.add_argument("--pages", type=int, help="only the first N pages, in the whole atlas's classes and frame (the road's draft)")
    ap.add_argument("--out")
    ap.add_argument("--formats", default="pdf")
    ap.add_argument("--no-shared-classes", action="store_true")
    ap.add_argument("--no-index", action="store_true")
    ap.add_argument("--by", default=None, choices=["field", "time", "admin1", "admin2", "regions", "h3"],
                    help="time: one map per period of the layer's time_field (M15); admin1, admin2, regions, h3: one map per area (3.1.0)")
    ap.add_argument("--region", help="by admin1|admin2|h3: the region to divide (a place or admin codes); default the MapSpec's region: block")
    ap.add_argument("--resolution", type=int, default=4, help="by h3: the cell resolution of the pages")
    ap.add_argument("--unit", default="auto", help="by time: auto, year, quarter, month, day or hour")
    ap.add_argument("--cumulative", action="store_true", help="by time: each map shows everything up to its period, the period's own features larger")
    ap.add_argument("--no-planned", action="store_true", help="by time, cumulative: leave out the features still planned")
    ap.add_argument("--later-label", help="5.20.0, by time, cumulative: the legend name of the features still to come (default Later for a past "
                    "series, else Planned)")
    ap.add_argument("--animate", help="by time: gif,mp4 written after the atlas (map_export --animate)")
    ap.add_argument("--years", help="5.9.0, by time over imagery: 1984-2025 (with --season)")
    ap.add_argument("--season", help="5.9.0, by time over imagery: each year's dates as MM-DD/MM-DD")
    ap.add_argument("--skip", help="5.9.0, by time over imagery: periods left out (2012)")
    ap.add_argument("--dates-from", help="5.9.0, by time over imagery: the series file imagery.py series wrote (its periods and dates)")
    ap.add_argument("--table", help="5.9.0, by time over imagery: a CSV of each period's figures for the MapSpec's {placeholders}")
    ap.add_argument("--table-key", help="5.9.0: the table's period column (default period)")
    ap.add_argument("--overwrite", action="store_true", help="5.23.2: replace the atlas folder an earlier build left (the road's own builds pass it)")
    # 5.24.0 (spec one-contract W2; audit RM-20): every option of the map-atlas-run pipeline has a flag, so the road (gmap.py build --as atlas
    # ... -- <these flags>) and a person reach them all; before, the contact sheet, the title, the brand and the template needed the pipeline
    ap.add_argument("--contact-sheet", action="store_true", help="5.24.0: also write the maps side by side on one sheet (PDF and PNG), up to 24 maps")
    ap.add_argument("--title", help="5.24.0: each page's title, with {title}, {value} and {field} (default \"{title}, {value}\")")
    ap.add_argument("--title-value", choices=["title", "subtitle", "none"], help="5.24.0: where each page's value goes: its title (default), "
                    "its subtitle, or nowhere")
    ap.add_argument("--tiles", action=argparse.BooleanOptionalAction, default=None, help="5.24.0: keep the MapSpec's tile basemap on every page "
                    "(--no-tiles draws the bundled basemap); not said, the job's own prepared composite is kept when the pages share its extent")
    ap.add_argument("--animate-sizes", help="5.24.0, by time with --animate: square,slide (the default) or one of them")
    ap.add_argument("--hold", type=float, help="5.24.0, by time with --animate: seconds each frame is held (default 1.0)")
    ap.add_argument("--last-hold", type=float, help="5.24.0, by time with --animate: seconds the last frame is held (default 3.0)")
    ap.add_argument("--brand", help="5.24.0: the brand of every page (default: the MapSpec's, then the plugin's default)")
    ap.add_argument("--template", help="5.24.0: the template of every page (default: the MapSpec's)")
    ap.add_argument("--strict", action="store_true", help="5.24.0: a blocked atlas leaves no files in its folder (its result record still says why)")
    ap.add_argument("--draft", action="store_true", help="5.24.0: the atlas is a draft (the road's first pages): its record is <id>-atlas_draft.result.json, "
                    "so it never replaces a finished atlas's record")
    a = ap.parse_args(argv)
    budget.arm("atlas" if a.op == "build" else "op", a.spec)
    opt = {"layer": a.layer, "field": a.field, "mode": a.mode, "values": a.values, "max_maps": a.max_maps, "pages": a.pages,
           "shared_classes": False if a.no_shared_classes else True, "index_page": False if a.no_index else True,
           "by": a.by, "unit": a.unit, "cumulative": a.cumulative, **({"planned": False} if a.no_planned else {}), **({"animate": a.animate} if a.animate else {}),
           **({"region": a.region} if a.region else {}), "resolution": a.resolution,
           **{k: v for k, v in {"later_label": a.later_label, "years": a.years, "season": a.season, "skip": a.skip, "dates_from": a.dates_from, "table": a.table,
                                "table_key": a.table_key, "title": a.title, "animate_sizes": a.animate_sizes, "hold": a.hold, "last_hold": a.last_hold}.items() if v},
           **({"overwrite": True} if a.overwrite else {}), **({"contact_sheet": True} if a.contact_sheet else {}),
           **({"title_value": False if a.title_value == "none" else a.title_value} if a.title_value else {}),
           **({"tiles": a.tiles} if a.tiles is not None else {})}
    try:
        d = discover(a.spec, opt)
    except AtlasError as ex:
        print(json.dumps({"ok": False, "findings": [finding(ex.fid, "BLOCK", str(ex))]}, indent=2))
        return 3
    if a.op == "plan":
        rep = {"ok": True, "layer": d["layer"], "field": d["field"], "mode": d["options"]["mode"], "maps": len(d["values"]), "values": d["values"], "shared": d["shared"],
               "findings": d["findings"]}
        if d.get("time"):
            rep.update({"by": "time", "unit": d["time"]["unit"], "periods": [d["time"]["labels"][v] for v in d["values"]], "cumulative": d["options"]["cumulative"]})
            rep.update({"animation": plan_extra(d)} if d["options"].get("animate") else {})
        print(json.dumps(rep, indent=2, default=str))
        return 0
    if not a.out:
        print("atlas: build needs --out", file=sys.stderr)
        return 2
    # 5.24.0 (spec one-contract W1; audits RM-01, REC-03): the atlas ends in its own record (deliver.finish). The answer keeps the keys the road
    # reads (ok, deliverable, findings) and adds the files one by one and the record's path; the last line on stderr names the record.
    res = _module().build(a.spec, a.out, [f for f in a.formats.split(",") if f], options=opt, brand=a.brand, template=a.template, strict=a.strict,
                          draft=a.draft)
    ok = not res["blocked"] and res.get("run_status") in ("ok", "needs-size-confirmation", "awaiting-reads")
    print(json.dumps({"ok": ok, "deliverable": res.get("deliverable"), "findings": res["findings"], "kind": "atlas", "stem": res["stem"],
                      "files": res["files"], "deviations": res.get("deviations"), "not_applicable": res.get("not_applicable"),
                      "result_file": res.get("_result_path")}, indent=2, default=str))
    if res.get("_result_path"):
        print(f"result file: {res['_result_path']}", file=sys.stderr)
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
