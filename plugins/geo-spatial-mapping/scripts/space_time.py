#!/usr/bin/env python3
"""space_time: a space-time cube (5.23.0, the map-types spec T9; GIS Geography's type 12).

    ops: [{op: space_time_bins, time_field: raised_at, unit: hour, resolution: auto, value: severity, agg: count}]

    space_time.py by-time MAP.yaml [--out MAP-by-time.yaml]     the print sibling: small multiples by time (decision D6)

Events with a time (alarms, trips, calls) are counted in hexagons (H3 at a fixed resolution, so a cell is the same cell in every period; or
`grid: square` with `size`) for each period of `unit` (hour, day, week, month, quarter, year; auto picks the finest that gives at most 60).
Every period from the first to the last is a slice, empty ones too, so height reads as time at one rate. Each row is one cell in one period:
`count`, the aggregate (`<value>_<agg>`), `stc_value` (what the colour shows), `stc_period` (0 is the earliest), `stc_start`, `stc_label`, and
the slab's place in the cube: `stc_base_m`, `stc_top_m` (and `stc_at_m`, its middle, for `extrude: {at_field, slab_m}`), one slab
`slab_m` high per period (auto: the cube about 0.6 times as tall as the data is wide).

On the web page (`web_edit`, before the plan) the layer is drawn on the 3D page as stacked slabs (`extrude`), coloured by one set of classes
for every slice (one layer, so the classes are shared), with the time slider (`webmap.time`, step instant, mode slice) lighting one slice: the
layer itself is filtered to the slider's period, and a faint copy of it (`<id>-cube`, every period, one neutral ink at opacity 0.1, not keyed) keeps the
whole cube in view. The key carries the time axis (legend note: "Height is time: one slab per hour, Mon 30 Nov 00:00 at the bottom to Sun 6
Dec 23:00 at the top"). The video is an orbit of the page (map_export.py --flythrough PAGE.html --orbit) that steps the slider through the
periods as it turns (flythrough.with_periods).

Print is refused (decision D6, MAP-STC-004): a printed cube hides most of its slabs behind the nearer ones. `by-time` writes the print
sibling, the same events binned flat at the same resolution, one map per period with atlas.py --by time (classes shared).

Findings: MAP-STC-001 (INFO, what the cube shows), MAP-STC-002 (WARN, too many or too few periods), MAP-STC-003 (WARN, times that could not
be read), MAP-STC-004 (BLOCK, print), MAP-STC-005 (WARN, too few events per cell and period to read), MAP-STC-006 (WARN, more slabs than a
page draws well).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

UNITS = ("hour", "day", "week", "month", "quarter", "year")
FREQ = {"hour": "h", "day": "D", "week": "W-MON", "month": "MS", "quarter": "QS", "year": "YS"}
LABEL = {"hour": "%a %d %b %H:00", "day": "%a %d %b %Y", "week": "week of %d %b %Y", "month": "%b %Y", "year": "%Y"}
AUTO_MAX = 60                # auto picks the finest unit with at most this many periods
TOO_MANY = 120               # MAP-STC-002 above this
TOO_FEW = 3                  # MAP-STC-002 below this
SPARSE_MEDIAN = 3            # MAP-STC-005: the median count in a filled slab under this
SLABS_WARN = 30_000          # MAP-STC-006
HEIGHT_SHARE = 0.6           # auto slab_m: the cube this many times as tall as the data is wide
# 5.23.0 (cold read of the golden space-time cube): the faint copy of the whole cube was the lit layer's own classed colours at 0.18, so in the
# opening view almost every slab read as a pale class of its own and washed out the lit slice. It is one neutral ink now, fainter.
GHOST_OPACITY = 0.1
GHOST_FILL = "@brand.neutral.3"
# 5.23.0 (second cold read of the golden cube: "the slabs merge into one mass and the top slab hides the lower days"): a slab fills this
# share of its period's height, so a clear gap parts each slice from the next; the faint copy shows only the periods before the lit one
# (`time_mode: before`), so the lit slice is the top of what stands and nothing above hides it, and the faint cells are keyed.
SLAB_FILL = 0.6
GHOST_OPACITY_BEFORE = 0.22
OPEN_PITCH = 45.0             # the opening tilt: the sides of the slabs and the lit slice's tops both show
FRAME_MARGIN = 0.45           # zoom levels kept free round the whole cube in the opening view
NEEDLE_LEN = 0.3              # the north needle: this share of the cube's span long, from the compass ring...
NEEDLE_HALF_DEG = 2.5         # ...and this many degrees of the ring wide on each side
_MEMO: dict = {}


class SpaceTimeError(ValueError):
    pass


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


# ---------------------------------------------------------------------------------------------------------------- time
def read_times(values):
    """A column of times as naive pandas Timestamps (UTC when they carry a zone); whole numbers from 1000 to 3000 are years.
    -> (Series of Timestamp or NaT)."""
    import pandas as pd
    s = pd.Series(values)
    num = pd.to_numeric(s, errors="coerce")
    if num.notna().all() and len(num) and bool(((num % 1) == 0).all()) and float(num.min()) >= 1000 and float(num.max()) <= 3000:
        return pd.to_datetime(num.astype(int).astype(str), format="%Y", errors="coerce")
    t = pd.to_datetime(s, errors="coerce", utc=True, format="mixed")
    return t.dt.tz_convert(None)


def floor_to(t, unit: str):
    import pandas as pd
    if unit == "hour":
        return t.dt.floor("h")
    if unit == "day":
        return t.dt.floor("D")
    if unit == "week":
        return (t - pd.to_timedelta(t.dt.weekday, unit="D")).dt.floor("D")
    return t.dt.to_period({"month": "M", "quarter": "Q", "year": "Y"}[unit]).dt.start_time


def periods(t0, t1, unit: str) -> list:
    import pandas as pd
    return list(pd.date_range(t0, t1, freq=FREQ[unit]))


def label(ts, unit: str) -> str:
    if unit == "quarter":
        return f"Q{(ts.month - 1) // 3 + 1} {ts.year}"
    return ts.strftime(LABEL[unit])


def auto_unit(t0, t1) -> str:
    for u in UNITS:
        if len(periods(floor_to_one(t0, u), t1, u)) <= AUTO_MAX:
            return u
    return "year"


def floor_to_one(ts, unit: str):
    import pandas as pd
    return floor_to(pd.Series([ts]), unit).iloc[0]


# ---------------------------------------------------------------------------------------------------------------- the op
def _digest(gdf, p: dict) -> str:
    h = hashlib.sha256(str(gdf.crs).encode())
    for g in gdf.geometry.values:
        h.update(b"" if g is None else g.wkb)
    for k in sorted({p.get("time_field"), p.get("value")} - {None}):
        if k in gdf.columns:
            h.update("|".join(map(str, gdf[k].tolist())).encode())
    h.update(json.dumps({k: v for k, v in p.items() if k != "op"}, sort_keys=True, default=str).encode())
    return h.hexdigest()


def _nice(x: float) -> float:
    if x <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(x))
    return round(x / e, 1 if x / e < 3 else 0) * e


def _nice125(x: float) -> float:
    """5.23.0: the round length nearest x among 1, 2, 5 and 2.5 times a power of ten (a scale bar's or a cell's size in words)."""
    if x <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(x))
    return min((m * e for m in (1, 2, 2.5, 5, 10)), key=lambda q: abs(math.log(q / x)))


def _square_cells(sub, size_m: float, crs: str, value: str | None, agg: str, min_count: int):
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    from shapely.geometry import box
    g = sub.to_crs(crs)
    pts = g.geometry.representative_point()
    ix, iy = np.floor(pts.x.to_numpy() / size_m).astype(int), np.floor(pts.y.to_numpy() / size_m).astype(int)
    df = pd.DataFrame({"cell": [f"{a}_{b}" for a, b in zip(ix, iy, strict=True)], "ix": ix, "iy": iy})
    if value:
        df[value] = pd.to_numeric(g[value], errors="coerce").to_numpy()
    grp = df.groupby("cell")
    tab = grp.size().rename("count").to_frame()
    tab["ix"], tab["iy"] = grp["ix"].first(), grp["iy"].first()
    if agg != "count":
        tab[f"{value}_{agg}"] = getattr(grp[value], agg)()
    tab = tab[tab["count"] >= min_count]
    geoms = [box(a * size_m, b * size_m, (a + 1) * size_m, (b + 1) * size_m) for a, b in zip(tab["ix"], tab["iy"], strict=True)]
    return gpd.GeoDataFrame(tab.drop(columns=["ix", "iy"]).reset_index(), geometry=geoms, crs=crs)


def bins(gdf, p: dict, ctx=None) -> tuple:
    """-> (cells GeoDataFrame in EPSG:4326 or the square grid's CRS, info dict, findings)."""
    import geopandas as gpd
    import pandas as pd
    import geo_ops as go
    import hexbin
    tf = p.get("time_field")
    if not tf or tf not in gdf.columns:
        raise SpaceTimeError("space_time_bins needs time_field: the column that says when each event happened"
                             + (f" ('{tf}' is not a column; fields: {', '.join(c for c in gdf.columns if c != gdf.geometry.name)})" if tf else ""))
    agg = str(p.get("agg") or "count").lower()
    if agg not in hexbin.AGGS:
        raise SpaceTimeError(f"space_time_bins agg is one of {', '.join(hexbin.AGGS)}, not '{agg}'")
    val = p.get("value")
    if agg != "count" and (not val or val not in gdf.columns):
        raise SpaceTimeError(f"space_time_bins agg '{agg}' needs value: a numeric field of the layer")
    grid = str(p.get("grid") or "h3").lower()
    if grid not in ("h3", "square"):
        raise SpaceTimeError(f"space_time_bins grid is h3 or square, not '{grid}'")
    min_count = int(p.get("min_count", 1))
    findings = []
    t = read_times(gdf[tf].tolist())
    t.index = gdf.index
    bad = int(t.isna().sum())
    if bad:
        findings.append(finding("MAP-STC-003", "WARN", f"space_time_bins: {bad} of {len(gdf)} event(s) have a time in '{tf}' that could not be read; they are left "
                                "out of the cube (write them as ISO dates and times, 2026-11-30T14:05)", {"unreadable": bad}))
    ok = t.notna()
    g = gdf[ok]
    t = t[ok]
    if not len(g):
        raise SpaceTimeError(f"space_time_bins: no event has a time that can be read in '{tf}'")
    unit = str(p.get("unit") or "auto").lower()
    if unit == "auto":
        unit = auto_unit(t.min(), t.max())
    if unit not in UNITS:
        raise SpaceTimeError(f"space_time_bins unit is auto or one of {', '.join(UNITS)}, not '{unit}'")
    fl = floor_to(t, unit)
    pers = periods(fl.min(), fl.max(), unit)
    index = {ts: k for k, ts in enumerate(pers)}
    if grid == "h3":
        res, why = hexbin._resolve(p.get("resolution", "auto"), g)
        cell_what = f"H3 hexagons at resolution {res} ({why})"
        crs_cells = "EPSG:4326"
    else:
        if p.get("size") is None:
            raise SpaceTimeError("space_time_bins grid: square needs size (a distance, e.g. 500 m)")
        size_m = go.to_metres(p["size"], p.get("units"), "size")[0]
        crs_cells, _ = go.measure_crs(g, "area", ctx=ctx)
        res, why = None, None
        cell_what = f"{size_m:g} m squares"
    parts = []
    for ts, k in index.items():
        sub = g[fl == ts]
        if not len(sub):
            continue
        if grid == "h3":
            cells, _n, _pv = hexbin.aggregate(sub, resolution=res, value_field=val, agg=agg, min_count=min_count)
        else:
            cells = _square_cells(sub, size_m, crs_cells, val, agg, min_count)
        if not len(cells):
            continue
        cells = cells.copy()
        cells["stc_period"] = k
        cells["stc_start"] = ts.strftime("%Y-%m-%dT%H:%M:%S")
        cells["stc_label"] = label(ts, unit)
        parts.append(cells)
    if not parts:
        raise SpaceTimeError("space_time_bins: no cell holds an event (min_count may be too high)")
    out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs=parts[0].crs)
    vcol = f"{val}_{agg}" if agg != "count" else "count"
    out["stc_value"] = pd.to_numeric(out[vcol], errors="coerce")
    # the slab height: one per period, the cube about HEIGHT_SHARE as tall as the data is wide
    if p.get("slab_m") not in (None, "auto"):
        slab = float(p["slab_m"])
    else:
        mc, _ = go.measure_crs(g, "distance", ctx=ctx)
        b = g.to_crs(mc).total_bounds
        width = max(float(b[2] - b[0]), float(b[3] - b[1]), 500.0)
        slab = _nice(min(max(HEIGHT_SHARE * width / max(len(pers), 1), 5.0), 5000.0))
    k = out["stc_period"].astype(float)
    out["stc_base_m"] = ((k + 0.5 - SLAB_FILL / 2) * slab).round(2)
    out["stc_top_m"] = ((k + 0.5 + SLAB_FILL / 2) * slab).round(2)
    out["stc_at_m"] = ((k + 0.5) * slab).round(2)
    try:
        a_m2 = float(out.to_crs(go.measure_crs(g, "area", ctx=ctx)[0]).geometry.area.median()) if len(out) else 0.0
    except Exception:  # noqa: BLE001 - the size is a courtesy in the key
        a_m2 = 0.0
    across_m = (math.sqrt(2 * a_m2 / math.sqrt(3)) if grid == "h3" else math.sqrt(a_m2)) if a_m2 > 0 else None
    info = {"unit": unit, "periods": len(pers), "cell_across_m": round(across_m, 1) if across_m else None, "first": label(pers[0], unit), "last": label(pers[-1], unit), "slab_m": slab,
            "cells": int(out.drop_duplicates(subset=[c for c in ("h3", "cell") if c in out.columns][:1] or None).shape[0]) if len(out) else 0,
            "slabs": len(out), "events": int(len(g)), "grid": grid, "resolution": res, "cell_what": cell_what, "value": vcol, "agg": agg,
            "labels": [label(x, unit) for x in pers]}
    med = float(out["count"].median()) if len(out) else 0.0
    findings.insert(0, finding("MAP-STC-001", "INFO",
                               f"space_time_bins: {info['events']} event(s) in {cell_what}, one slice per {unit} for {len(pers)} {unit}(s) from {info['first']} to "
                               f"{info['last']} ({len(out)} slab(s), each {slab:g} m high). Height is time, earliest at the bottom, not altitude; one set of classes "
                               "colours every slice. A cube is drawn on a web page and in a video, not in print (small multiples by time are the printed form)",
                               {k_: info[k_] for k_ in ("unit", "periods", "slab_m", "slabs", "cells", "events")}))
    if len(pers) > TOO_MANY or len(pers) < TOO_FEW:
        many = len(pers) > TOO_MANY
        findings.append(finding("MAP-STC-002", "WARN", f"space_time_bins: {len(pers)} {unit}(s) " + (
            f"is more slices than a reader can tell apart on the slider or in the cube (at most {TOO_MANY}); use a coarser unit" if many else
            f"is too few for a cube (at least {TOO_FEW}); one map, or small multiples by time, says it better"), {"periods": len(pers)}))
    if agg == "count" and med < SPARSE_MEDIAN:
        findings.append(finding("MAP-STC-005", "WARN", f"space_time_bins: too few events per cell and period to read (a filled slab holds {med:g} event(s) at the median, "
                                f"under {SPARSE_MEDIAN}): the slabs are mostly single events, so the cube shows noise, not a pattern. Use a coarser resolution or a "
                                "longer unit", {"median_count": med, "slabs": len(out)}))
    if len(out) > SLABS_WARN:
        findings.append(finding("MAP-STC-006", "WARN", f"space_time_bins: {len(out):,} slabs is more than a page draws smoothly ({SLABS_WARN:,}); use a coarser "
                                "resolution or unit", {"slabs": len(out)}))
    return out, info, findings


def op(gdf, p: dict, ctx):
    """geo_ops entry: space_time_bins {time_field, unit, resolution, value, agg, grid, size, slab_m, min_count}."""
    import geo_ops as go
    go._require_crs(gdf, "space_time_bins")
    key = _digest(gdf, p)
    if key not in _MEMO:
        try:
            _MEMO[key] = bins(gdf, p, ctx)
        except SpaceTimeError as ex:
            raise go.OpsError(str(ex)) from None
        if len(_MEMO) > 8:
            _MEMO.pop(next(iter(_MEMO)))
    cells, info, findings = _MEMO[key]
    out = cells.to_crs(gdf.crs) if not cells.crs.equals(gdf.crs) else cells.copy()
    note = (f"binned into a space-time cube: {info['cell_what']} by {info['unit']}, {info['periods']} period(s) from {info['first']} to {info['last']}, "
            f"{info['slabs']} slab(s) {info['slab_m']:g} m high; height is time")
    prov = go._prov("space_time_bins", p, len(gdf), len(out), None, **{k: v for k, v in info.items() if k != "labels"},
                    first_label=info["first"], last_label=info["last"])
    return go.OpResult(out, [note], [dict(f) for f in findings], prov)


# ---------------------------------------------------------------------------------------------------------------- the MapSpec
def _stc_op(ly: dict):
    return next((o for o in (ly.get("ops") or []) if isinstance(o, dict) and str(o.get("op")).lower() == "space_time_bins"), None) if isinstance(ly, dict) else None


def is_cube(spec: dict) -> bool:
    spec = spec or {}
    return str(spec.get("intent") or "") == "space-time-cube" or any(_stc_op(ly) is not None for ly in spec.get("layers") or [])


def after_ops(layer: dict, prov: list) -> None:
    """After a layer's ops (map_plan.postload): the key's time axis, as the legend note, unless the layer has its own."""
    rec = next((r for r in prov or [] if isinstance(r, dict) and r.get("op") == "space_time_bins"), None)
    if rec is None or (layer.get("legend") or {}).get("note") or layer.get("time_mode") == "before":
        return                                          # (5.23.0: the faint earlier periods are keyed by their label alone)
    across = rec.get("cell_across_m")
    size = ""
    if across:
        # 5.23.0 (cold read of the golden cube: "no scale; I could not tell what a hexagon's size is"): the cell's size in the key
        a_ = _nice125(across)
        size = (f". Each {'hexagon' if rec.get('grid', 'h3') == 'h3' else 'square'} is about "
                + (f"{a_ / 1000:g} km" if a_ >= 1000 else f"{a_:g} m") + " across")
    layer.setdefault("legend", {})["note"] = (f"Height is time: one slab per {rec.get('unit')}, {rec.get('first_label')} at the bottom to "
                                              f"{rec.get('last_label')} at the top{size}")


def legend_order(blocks: list) -> list:
    """5.23.0: the page's key with each cube's faint earlier periods (`<id>-cube`) after its lit slice's classes, not before them."""
    ids = {str(b.get("layer")) for b in blocks if isinstance(b, dict)}
    ghosts = [b for b in blocks if isinstance(b, dict) and str(b.get("layer", "")).endswith("-cube") and str(b["layer"])[:-5] in ids]
    if not ghosts:
        return blocks
    out = [b for b in blocks if not any(b is g for g in ghosts)]
    for g in ghosts:
        at = next((i for i, b in enumerate(out) if isinstance(b, dict) and b.get("layer") == str(g["layer"])[:-5]), len(out) - 1)
        out.insert(at + 1, g)
    return out


def web_edit(spec: dict) -> None:
    """Before the web page is planned: each cube layer drawn as slabs on the 3D page, coloured by stc_value (one set of classes), with the
    slider lighting one slice and a faint copy holding the whole cube."""
    if not isinstance(spec, dict):
        return
    out = []
    lit = False
    for ly in spec.get("layers") or []:
        o = _stc_op(ly)
        if o is None:
            out.append(ly)
            continue
        if ly.get("role") in (None, "points", "polygons", "hexbin", "heat", "grid"):
            ly["role"] = "choropleth"
        ly.setdefault("value_field", "stc_value")
        if not ly.get("extrude"):
            ly["extrude"] = ({"at_field": "stc_at_m", "slab_m": round(float(o["slab_m"]) * SLAB_FILL, 2)} if o.get("slab_m") not in (None, "auto")
                             else {"height_field": "stc_top_m", "base_field": "stc_base_m"})
        ly["extrude"].setdefault("dissolve", "off")
        # 5.23.0 (cold read of the golden cube): no undersides: the page's underside layer drew every raised slab's floor flat over the cube
        # (the faint copy's floors in grey over the lit slice), and a cube is read from above
        ly["extrude"].setdefault("underside", False)
        ly.setdefault("time_field", "stc_start")
        ghost = copy.deepcopy(ly)
        unit = str(o.get("unit") or "auto").lower()
        earlier = f"Earlier {unit}s" if unit in UNITS else "Earlier periods"
        ghost.update({"id": f"{ly['id']}-cube", "name": earlier, "legend": {"label": f"{earlier}: cells with any, faint"}})
        ghost["time_mode"] = "before"                    # 5.23.0: only the periods under the lit one (webmap: the slider's filter)
        # 5.23.0 (cold read of the golden cube): the faint whole is one neutral ink, not the classes again, so only the lit slice is coloured
        for k_ in ("value_field", "classification", "palette"):
            ghost.pop(k_, None)
        ghost["role"] = "polygons"
        ghost["symbol"] = {**{k_: v_ for k_, v_ in (ghost.get("symbol") or {}).items() if k_ not in ("fill", "color")}, "fill": GHOST_FILL}
        ghost["extrude"] = {**ghost["extrude"], "opacity": GHOST_OPACITY_BEFORE}
        ghost["extrude"].pop("dissolve", None)
        out += [ghost, ly]                               # the lit slice over the faint cube
        lit = True
    spec["layers"] = out
    if lit:
        wm = spec.setdefault("webmap", {})
        tm = wm.get("time") if isinstance(wm.get("time"), dict) else {}
        tm.setdefault("step", "instant")
        tm.setdefault("mode", "slice")
        wm["time"] = tm
        wm.setdefault("engine", "maplibre")
        # 5.23.0 (second cold read: "on phone the key and the 'height is time' note are hidden"): the phone's sheet opens at half height
        fr = wm.setdefault("frame", {}) if isinstance(wm.get("frame", {}), dict) else {}
        if isinstance(fr, dict):
            pn = fr.setdefault("panel", {}) if isinstance(fr.get("panel", {}), dict) else None
            if isinstance(pn, dict):
                pn.setdefault("phone_start", "half")


# ---------------------------------------------------------------------------------------------------------------- the 3D page's opening view
# 5.23.0 (cold read of the golden space-time cube): the opening view cut the cube off at the top and left (the camera framed the ground, not
# the cube standing on it), the slab of the densest slice stood behind other columns, and nothing said which way was north or where the
# cube stood. The page opens on the densest slice, from the side that slice's busiest cell is on, framed on the whole cube, over a ground
# footprint with a compass and the nearest places.
def lit_layer(plan):
    """The cube's lit layer of a planned page (the one the slider filters), or None."""
    for l in getattr(plan, "layers", None) or []:
        g = getattr(l, "gdf", None)
        if g is not None and len(g) and {"stc_period", "stc_value", "stc_top_m", "stc_start"} <= set(g.columns) and (l.spec or {}).get("time_field") \
                and (l.spec or {}).get("time_mode") != "before":            # 5.23.0: the faint earlier periods have a time too
            return l
    return None


def densest(gdf) -> dict:
    """The slice with the most in it (the sum of stc_value per period) and its busiest cell: {period, start, start_index, value, lon, lat}."""
    import numpy as np
    g = gdf.to_crs("EPSG:4326") if gdf.crs is not None else gdf
    v = np.nan_to_num(np.asarray(g["stc_value"], dtype="float64"), nan=0.0)
    per = np.asarray(g["stc_period"], dtype=int)
    sums: dict[int, float] = {}
    for k, x in zip(per.tolist(), v.tolist(), strict=True):
        sums[k] = sums.get(k, 0.0) + x
    kmax = max(sums, key=lambda k: (sums[k], -k))
    rows = np.where(per == kmax)[0]
    i = int(rows[np.argmax(v[rows])])
    c = g.geometry.iloc[i].centroid
    starts = sorted({str(x) for x in g["stc_start"]})
    st = str(g["stc_start"].iloc[i])
    return {"period": kmax, "start": st, "start_index": starts.index(st), "value": float(sums[kmax]), "lon": float(c.x), "lat": float(c.y)}


def _bearing(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    """Degrees clockwise from north, from the first point to the second (a local flat approximation)."""
    dx = (lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2))
    dy = lat1 - lat0
    return math.degrees(math.atan2(dx, dy)) % 360.0


def page_camera(plan, spec_in: dict) -> list[str]:
    """Before the page's 3D settings are read (webmap.build_page, after the plan): the slider opens on the densest slice (webmap.time.start)
    and the camera looks at it from the side its busiest cell is on (webmap.view.bearing, pitch OPEN_PITCH), unless the MapSpec sets them.
    -> notes."""
    if not is_cube(spec_in):
        return []
    l = lit_layer(plan)
    if l is None:
        return []
    d = densest(l.gdf)
    wm = spec_in.setdefault("webmap", {})
    notes = []
    tm = wm.get("time") if isinstance(wm.get("time"), dict) else None
    if tm is not None and tm.get("start") is None:
        tm["start"] = int(d["start_index"])
        notes.append(f"space-time cube: the page opens on the slice with the most in it ({d['start'][:16].replace('T', ' ')}, {d['value']:g} in all)")
    view = wm.setdefault("view", {})
    if view.get("bearing") is None and view.get("pitch") is None:
        # 5.23.0 (second cold read of the golden cube: "south-west and north-east cannot be judged from the turned view"): the camera opens
        # north-up from the south. It was turned so the densest slice's busiest cell stood nearest it, because the slabs above the lit slice
        # hid it; the faint copy now shows only the periods under the lit one, so nothing stands above it from any side
        view["bearing"] = 0.0
        view["pitch"] = OPEN_PITCH
        notes.append(f"space-time cube: the camera opens north-up at a pitch of {OPEN_PITCH:g} degrees")
    return notes


def _offset(lon: float, lat: float, bearing: float, metres: float) -> tuple[float, float]:
    r = 6371008.8
    dlat = metres * math.cos(math.radians(bearing)) / r
    dlon = metres * math.sin(math.radians(bearing)) / (r * max(math.cos(math.radians(lat)), 1e-6))
    return lon + math.degrees(dlon), lat + math.degrees(dlat)


def nearest_places(lon: float, lat: float, n: int = 2, within_km: float = 80.0) -> list[dict]:
    """The bundled places (Natural Earth 10m) nearest a point: [{name, km, bearing, region}], nearest first; [] when the file is not here."""
    import gmap_common as gc
    p = gc.plugin_root() / "assets" / "basemaps" / "ne_10m_places.parquet"
    if not p.is_file():
        return []
    import geopandas as gpd
    import numpy as np
    g = gpd.read_parquet(p)
    x = np.asarray(g.geometry.x, dtype="float64")
    y = np.asarray(g.geometry.y, dtype="float64")
    km = 6371.0 * np.hypot(np.radians(x - lon) * math.cos(math.radians(lat)), np.radians(y - lat))
    out = []
    for i in np.argsort(km)[: max(n * 4, 8)].tolist():
        if km[i] > within_km or len(out) >= n:
            break
        row = g.iloc[i]
        region = ", ".join(str(v) for v in (row.get("adm1name"), row.get("adm0name")) if isinstance(v, str) and v.strip())
        out.append({"name": str(row["name"]), "km": float(km[i]), "bearing": _bearing(lon, lat, float(x[i]), float(y[i])), "region": region})
    return out


def page_ground(plan, s3: dict, st: dict, collections: dict, cfg: dict, t: dict) -> list[str]:
    """On a cube's 3D page (webmap_3d.page, after the style is made): the cells' footprint flat on the ground, a north arrow and N, E, S, W
    round it, the nearest places named in their direction at its edge and its region under it, all under the slabs; and the opening camera
    framed on the whole cube (cfg center and zoomOut, read by the page's engine). -> notes."""
    import numpy as np
    from shapely.geometry import Point, Polygon, mapping
    from shapely.ops import unary_union
    l = lit_layer(plan)
    if l is None:
        return []
    g = l.gdf.to_crs("EPSG:4326") if l.gdf.crs is not None else l.gdf
    foot = unary_union(list(g.geometry)).buffer(0)
    b = foot.bounds
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    k = 111320.0 * math.cos(math.radians(cy))
    w_m, h_m = (b[2] - b[0]) * k, (b[3] - b[1]) * 111320.0
    span = max(w_m, h_m, 1.0)
    r = 0.5 * max(w_m, h_m) + 0.08 * span                       # the compass ring, just outside the footprint
    feats = [{"type": "Feature", "properties": {"k": "ground"}, "geometry": mapping(foot)}]
    # 5.23.0 (second cold read of the golden cube: "the north arrow points east-north-east while the N, E, S, W letters say otherwise"): the
    # arrow was a short wide chevron; seen at the opening tilt its depth shrank and its wide base read as the point. It is a long slender
    # needle on the ground from the compass ring to the N, so it points where the N is from any camera bearing
    tip = _offset(cx, cy, 0.0, r + NEEDLE_LEN * span)
    base_l, base_r = _offset(cx, cy, -NEEDLE_HALF_DEG, r), _offset(cx, cy, NEEDLE_HALF_DEG, r)
    feats.append({"type": "Feature", "properties": {"k": "arrow"}, "geometry": mapping(Polygon([tip, base_r, _offset(cx, cy, 0.0, r + 0.05 * span), base_l, tip]))})
    for name, brg, dist in (("N", 0.0, r + (NEEDLE_LEN + 0.08) * span), ("E", 90.0, r), ("S", 180.0, r), ("W", 270.0, r)):
        feats.append({"type": "Feature", "properties": {"k": "dir", "name": name}, "geometry": mapping(Point(*_offset(cx, cy, brg, dist)))})
    # 5.23.0 (cold read: "no scale"): a scale bar on the ground, a round length along the south-west of the ring, ticked and labelled
    bar_m = _nice125(0.4 * span)
    if bar_m >= 1:
        sc_ = _offset(cx, cy, 180.0, r + 0.2 * span)             # under the S, clear of the ring, its length written above it
        a0 = _offset(*sc_, 270.0, bar_m / 2)
        a1 = _offset(*a0, 90.0, bar_m)
        mid = _offset(*a0, 90.0, bar_m / 2)
        tick = 0.025 * span
        feats.append({"type": "Feature", "properties": {"k": "scale"}, "geometry": {"type": "MultiLineString", "coordinates": [
            [list(a0), list(a1)], [list(_offset(*a0, 0.0, tick)), list(a0)], [list(_offset(*a1, 0.0, tick)), list(a1)],
            [list(_offset(*mid, 0.0, tick * 0.6)), list(mid)]]}})
        feats.append({"type": "Feature", "properties": {"k": "scale-label", "name": f"{bar_m / 1000:g} km" if bar_m >= 1000 else f"{bar_m:g} m"},
                      "geometry": mapping(Point(*_offset(*mid, 0.0, 0.06 * span)))})
    places = nearest_places(cx, cy)
    top_m = float(np.nanmax(np.asarray(g["stc_top_m"], dtype="float64"))) if len(g) else 0.0
    cam = float(cfg.get("bearing") or 0.0)
    tilt = math.radians(float(cfg.get("pitch") or 0.0))
    for j, pl in enumerate(places):
        # 5.23.0 (cold read: "Scottsdale 13 km sits on top of data hexes"): a place is named at the ring's edge in its direction, never inside
        # the footprint, and one behind the cube (toward the top of the screen) is set out past the cube's standing height, so the slabs never
        # stand on its name; the region is the state's name alone
        behind = max(0.0, math.cos(math.radians(pl["bearing"] - cam)))
        out_m = r + 0.14 * span + behind * top_m * math.tan(tilt) * 1.05
        at = _offset(cx, cy, pl["bearing"], out_m)
        txt = f"{pl['name']} ({pl['km']:.0f} km)" if pl["km"] * 1000.0 > out_m else pl["name"]
        if j == 0 and pl["region"]:                                 # the region under the nearest place's name
            txt += "\n" + pl["region"].split(",")[0].strip()
        feats.append({"type": "Feature", "properties": {"k": "place", "name": txt}, "geometry": mapping(Point(*at))})
    collections["stc-ground"] = {"type": "FeatureCollection", "features": feats}
    st["sources"]["gm-stc-ground"] = {"type": "geojson", "data": {"gm": "stc-ground"}, "attribution": ""}
    nr = t.get("neutral_ramp") or [t["land"]] * 4
    halo = {"text-halo-color": t["background"], "text-halo-width": 1.6}
    meta = {"gm:role": "stc-ground"}
    lays = [
        {"id": "gm-stc-ground", "type": "fill", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "ground"],
         "paint": {"fill-color": nr[min(1, len(nr) - 1)], "fill-opacity": 0.75}, "metadata": meta},
        {"id": "gm-stc-ground-edge", "type": "line", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "ground"],
         "paint": {"line-color": nr[min(3, len(nr) - 1)], "line-width": 1.0}, "metadata": meta},
        {"id": "gm-stc-north", "type": "fill", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "arrow"],
         "paint": {"fill-color": t["label"]}, "metadata": meta},
        {"id": "gm-stc-compass", "type": "symbol", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "dir"],
         "layout": {"text-field": ["get", "name"], "text-font": ["Inter SemiBold"], "text-size": ["case", ["==", ["get", "name"], "N"], 16, 12],
                    "text-allow-overlap": True, "text-ignore-placement": True},
         "paint": {"text-color": t["label"], **halo}, "metadata": meta},
        {"id": "gm-stc-scale", "type": "line", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "scale"],
         "paint": {"line-color": t["label"], "line-width": 1.6}, "metadata": meta},
        {"id": "gm-stc-scale-label", "type": "symbol", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "scale-label"],
         "layout": {"text-field": ["get", "name"], "text-font": ["Inter Regular"], "text-size": 12, "text-allow-overlap": True, "text-ignore-placement": True},
         "paint": {"text-color": t["label"], **halo}, "metadata": meta},
        {"id": "gm-stc-places", "type": "symbol", "source": "gm-stc-ground", "filter": ["==", ["get", "k"], "place"],
         "layout": {"text-field": ["get", "name"], "text-font": ["Inter Regular"], "text-size": 12,
                    "text-allow-overlap": True, "text-max-width": 14},
         "paint": {"text-color": t["label"], **halo}, "metadata": meta},
    ]
    layers = st["layers"]
    first_data = next((i for i, x in enumerate(layers) if (x.get("metadata") or {}).get("gm:role") not in ("bundled", "basemap", "basemap-label", "hillshade")),
                      len(layers))
    flat_ = [x for x in lays if x["type"] != "symbol"]
    names_ = [x for x in lays if x["type"] == "symbol"]          # the compass letters and the places over the slabs, never hidden by them
    layers = layers[:first_data] + flat_ + layers[first_data:]
    # the faint whole is drawn after the lit slice in 3D: a see-through block drawn first hid every slab behind it from the depth test, so the
    # lit slice showed only where no faint slab stood in front of it (in 2D the faint copy stays under)
    ghost = [x for x in layers if x.get("type") == "fill-extrusion" and str((x.get("metadata") or {}).get("gm:layer") or "") == f"{l.id}-cube"]
    if ghost:
        layers = [x for x in layers if x not in ghost]
        at = max((i for i, x in enumerate(layers) if x.get("type") == "fill-extrusion" and (x.get("metadata") or {}).get("gm:layer") == l.id), default=len(layers) - 1)
        layers = layers[:at + 1] + ghost + layers[at + 1:]
    first_sym = next((i for i, x in enumerate(layers) if x.get("type") == "symbol" and x not in names_ and i > first_data + len(flat_)), len(layers))
    st["layers"] = layers[:first_sym] + names_ + layers[first_sym:]
    # the camera: fitted to the ground at pitch 0, then tilted; zoomed out so the standing cube fits, and centred on its middle height
    top = top_m
    pitch = math.radians(float(cfg.get("pitch") or 0.0))
    ground_m = 2 * r + 0.4 * span
    seen = ground_m * math.cos(pitch) + top * math.sin(pitch)
    cfg["zoomOut"] = round(max(0.0, math.log2(max(seen, ground_m) / max(ground_m * math.cos(pitch), 1.0)) * 0.5) + FRAME_MARGIN, 2)
    lift = 0.25 * top * math.tan(pitch) if pitch > 0 else 0.0
    cfg["center"] = [round(v, 6) for v in _offset(cx, cy, float(cfg.get("bearing") or 0.0), lift)]
    note = ("space-time cube: the footprint of its cells on the ground with a north arrow and N, E, S, W round it"
            + (f", and the nearest places ({', '.join(p_['name'] for p_ in places)})" if places else "")
            + f"; the opening view is framed on the whole cube ({top:,.0f} m of time above {span:,.0f} m of ground)")
    return [note]


def refuse_print(spec_path, formats: list | None) -> None:
    """build_map: a cube in print is refused (decision D6) with the way to its printed form."""
    import gmap_common as gc
    import map_plan as mp
    static = [f for f in (formats or []) if f not in ("html", "webmap")]
    if not static:
        return
    try:
        spec = gc.load_mapspec(Path(spec_path))
    except Exception:  # noqa: BLE001 - the build reports an unreadable MapSpec itself
        return
    if not is_cube(spec):
        return
    ly = next((x for x in spec.get("layers") or [] if _stc_op(x) is not None), None)
    lid = ly.get("id") if ly else "<layer>"
    raise mp.PlanError(f"MAP-STC-004: a space-time cube is drawn on a web page and in a video only (decision D6): in print the nearer slabs hide most "
                       f"of the others. Build the page (--formats html) and its video (map_export.py --flythrough PAGE.html --orbit). For print, small "
                       f"multiples by time: space_time.py by-time {Path(spec_path).name} writes the flat sibling, then atlas.py build it with "
                       f"--layer {lid} --by time (one map per period, classes shared). Asked: {', '.join(static)}", gc.EXIT_REFUSED)


def by_time_spec(spec: dict, resolution: int | None = None) -> dict:
    """The print sibling of a cube's MapSpec: the events binned flat (hexbin at the cube's resolution, or the square grid) for an atlas by
    time. -> the new MapSpec (the cube's own is not changed)."""
    s = copy.deepcopy(spec)
    s["intent"] = "choropleth"
    s["id"] = f"{spec.get('id') or 'map'}-by-time"
    s.pop("webmap", None)
    ex = s.setdefault("export", {})
    ex["formats"] = [f for f in (ex.get("formats") or []) if f not in ("html", "webmap")] or ["pdf"]
    for ly in s.get("layers") or []:
        o = _stc_op(ly)
        if o is None:
            continue
        ly.pop("extrude", None)
        ly.pop("time_field", None)
        flat = {"op": "grid", "shape": "square", "size": o["size"]} if str(o.get("grid") or "h3") == "square" else {"op": "hexbin", "resolution": resolution or o.get("resolution", "auto")}
        if o.get("value"):
            flat["value"] = o["value"]
        flat["agg"] = o.get("agg") or "count"
        ly["ops"] = [flat if x is o else x for x in ly["ops"]]
        ly["role"] = "choropleth"
        ly["value_field"] = "count" if flat["agg"] == "count" else f"{o['value']}_{flat['agg']}"
        ly.setdefault("classification", {})["shared"] = True
        s.setdefault("_by_time", {"layer": ly["id"], "field": o.get("time_field"), "unit": o.get("unit") or "auto"})
    return s


def cmd_by_time(a) -> int:
    import yaml
    import gmap_common as gc
    src = Path(a.spec)
    spec = gc.load_mapspec(src)
    if not is_cube(spec):
        print(f"space_time: {src.name} has no space_time_bins op", file=sys.stderr)
        return gc.EXIT_USAGE
    res = None
    o = next(_stc_op(ly) for ly in spec["layers"] if _stc_op(ly) is not None)
    if str(o.get("grid") or "h3") == "h3":
        if str(o.get("resolution", "auto")) != "auto":
            res = int(o["resolution"])
        else:
            import map_plan as mp
            plan = mp.prepare(str(src))
            rec = next((r for ly in plan.layers for r in (getattr(ly, "spec", {}) or {}).get("_ops_prov", []) or [] if r.get("op") == "space_time_bins"), None)
            res = (rec or {}).get("resolution") or _resolution_of(plan)
    s = by_time_spec(spec, res)
    meta = s.pop("_by_time")
    out = Path(a.out) if a.out else src.with_name(f"{src.stem}-by-time.yaml")
    out.write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
    unit = meta["unit"] if meta["unit"] != "auto" else "auto"
    print(json.dumps({"written": str(out), "resolution": res, "next": f"atlas.py build {out.name} --layer {meta['layer']} --by time --field {meta['field']} "
                      f"--unit {unit} --out by-time/"}, indent=1))
    return 0


def _resolution_of(plan) -> int | None:
    for rec in getattr(plan, "provenance", None) or []:
        if isinstance(rec, dict) and rec.get("op") == "space_time_bins":
            return rec.get("resolution")
    for ly in plan.layers:
        for rec in (getattr(ly, "ops_prov", None) or []):
            if isinstance(rec, dict) and rec.get("op") == "space_time_bins":
                return rec.get("resolution")
    for v in _MEMO.values():                     # the bins the plan just made
        return v[1].get("resolution")
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("by-time", help="write the print sibling of a cube's MapSpec: small multiples by time (atlas.py --by time)")
    b.add_argument("spec")
    b.add_argument("--out")
    a = ap.parse_args(argv)
    return cmd_by_time(a)


if __name__ == "__main__":
    sys.exit(main())
