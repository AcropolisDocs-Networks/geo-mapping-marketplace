#!/usr/bin/env python3
"""geo-analyze: one geoprocessing op on a file, written as a new layer file with a report (M11).

    geo_analyze.py <op> --in A.gpkg [--other B.gpkg] [op args] --out C.gpkg [--report report.json] [--json]
    geo_analyze.py ops                       list the ops and their parameters

    --in PATH [--layer L]           the layer the op works on (any format geo-io reads; CSV takes --lat-col/--lon-col/--wkt-col)
    --other PATH [--other-layer L]  the second layer, for ops that need one (clip, overlays, joins, nearest, counts, population)
    --crs-assume C                  CRS to assume for a source that has none
    --out PATH                      the result; the format comes from the extension.  --overwrite  replaces it
    --report PATH                   the full JSON report (notes, findings, provenance, equivalents); --json prints it instead of the summary
    --no-strict                     keep the output when a check blocks

Op arguments are given as flags named like the op parameters: --distance 2 --units km, --rings 1,2,5, --dissolve, --layer is implied by
--other, --predicate within, --how inner, --max-distance 5 --units mi, --k 3, --by market, --agg pop:sum, --field households_covered,
--value households, --mode centroid, --resolution 8, --size 500 --units m, --shape hex, --ratio 0.3, --tolerance 50, --fields a,b,
--prefix x_, --id-field site_id, --inside, --bbox x0 y0 x1 y1, --extent bbox-or-layer, --min-count 2, --cap flat, --join mitre,
--min-degree 3 --merge 15 (junctions, 5.20.0), --bins 36 --tolerance 5 --rose-title T (orientation: degrees; the rose is <out>.rose.svg).
Anything else: --param name=value (repeatable).

Every run reads with notes, runs the op, writes, reads the result back and runs the round-trip check (MAP-OUT-005), prints the notes
(the sentences the methods page uses), the findings, the provenance record and the equivalent GeoPandas and PostGIS expressions.
Exit 0 done; 1 a runtime refusal; 2 a usage error; 3 a BLOCK finding (the output is removed unless --no-strict).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import data_lint as dl  # noqa: E402
import geo_io  # noqa: E402
import geo_ops  # noqa: E402
import gmap_common as gc  # noqa: E402

OTHER_ID = "other"
OTHER_PARAM = {"massing": "opening"}             # an op that names its second layer by a word of its own
CHART_ONLY = {"rose_title"}          # words of the figure written beside the file: no op reads them
# flags that map straight onto op parameters; (flag, parameter, kind)
PARAM_FLAGS = [
    ("--distance", "distance", "num_or_text"), ("--units", "units", "text"), ("--rings", "rings", "list"), ("--dissolve", "dissolve", "flag"),
    ("--cap", "cap", "text"), ("--join", "join", "text"), ("--segments", "segments", "int"), ("--inside", "inside", "flag"),
    ("--predicate", "predicate", "text"), ("--how", "how", "text"), ("--max-distance", "max_distance", "num_or_text"), ("--fields", "fields", "list"),
    ("--prefix", "prefix", "text"), ("--k", "k", "int"), ("--id-field", "id_field", "text"), ("--exclusive", "exclusive", "flag"),
    ("--by", "by", "text"), ("--agg", "agg", "text"), ("--tolerance", "tolerance", "num_or_text"), ("--geometry", "geometry", "flag"),
    ("--ratio", "ratio", "float"), ("--allow-holes", "allow_holes", "flag"), ("--clip-layer", "clip_layer", "text"), ("--bbox", "bbox", "bbox"),
    ("--extend-km", "extend_km", "float"), ("--field", "field", "text"), ("--value", "value", "text"), ("--mode", "mode", "text"),
    ("--size", "size", "num_or_text"), ("--shape", "shape", "text"), ("--extent", "extent", "text"), ("--min-count", "min_count", "int"),
    ("--resolution", "resolution", "text"),
    # 1.16.0: fill_holes, massing, thin_lines, reconcile (massing's own numbers go in with --param, e.g. --param top_m=46)
    ("--max-area", "max_area", "float"), ("--min-area", "min_area", "float"), ("--form", "form", "text"), ("--height-m", "height_m", "float"),
    ("--cell", "cell", "num_or_text"), ("--max-per-cell", "max_per_cell", "int"), ("--rank-field", "rank_field", "text"),
    ("--keep-share", "keep_share", "float"), ("--threshold", "threshold", "float"),
    # 1.17.0: dot_density, density_surface, flow_lines
    ("--per", "per", "float"), ("--seed", "seed", "int"), ("--bandwidth", "bandwidth", "num_or_text"), ("--classes", "classes", "int"),
    ("--weight", "weight", "text"), ("--to-x", "to_x", "text"), ("--to-y", "to_y", "text"), ("--to-id", "to_id", "text"), ("--bend", "bend", "float"), ("--top", "top", "int"),
    ("--min-value", "min_value", "float"),
    # 5.5.0: depressions, trace_downstream, sample_along, sea_route
    ("--dem", "dem", "text"), ("--raster", "raster", "text"), ("--spacing", "spacing", "num_or_text"), ("--min-depth-m", "min_depth_m", "float"),
    ("--min-area-m2", "min_area_m2", "float"), ("--to-field", "to_field", "text"), ("--order-field", "order_field", "text"), ("--cell-deg", "cell_deg", "float"),
    ("--margin-deg", "margin_deg", "float"),
    # 5.20.0 (run day 2, item 8): junctions, orientation (--tolerance is degrees there)
    ("--min-degree", "min_degree", "int"), ("--merge", "merge", "num_or_text"), ("--bins", "bins", "int"), ("--rose-title", "rose_title", "text"),
]


class AnalyzeError(geo_ops.OpsError):
    """A usage error (exit 2): the op, its arguments or the output path."""


def _num_or_text(v):
    try:
        return float(v) if any(c in v for c in ".eE") else int(v)
    except ValueError:
        return v


def op_params(a: argparse.Namespace, op: str) -> dict:
    """The op's parameter dict from the parsed flags."""
    p: dict = {"op": op}
    for flag, name, kind in PARAM_FLAGS:
        v = getattr(a, name, None)
        if v is None or v is False:
            continue
        if kind == "flag":
            p[name] = True
        elif kind == "list":
            p[name] = [x.strip() for x in str(v).split(",") if x.strip()]
        elif kind == "int":
            p[name] = int(v)
        elif kind == "float":
            p[name] = float(v)
        elif kind == "bbox":
            p[name] = [float(x) for x in v]
        elif kind == "num_or_text":
            p[name] = _num_or_text(v)
        else:
            p[name] = v
    if op == "dissolve" and p.get("agg"):
        import geo_convert as gcv
        p["agg"] = gcv.parse_pairs(p["agg"])
    if op == "grid" and p.get("agg") in (None, "count"):
        p["agg"] = "count"
    if op == "overlap" and "layer" not in p and a.other is None:
        p["layer"] = "self"
    if op == "voronoi" and a.other is not None and not p.get("clip_layer"):
        p["clip_layer"] = OTHER_ID
    for kv in a.param or []:
        k, _, v = kv.partition("=")
        if not v:
            raise AnalyzeError(f"--param needs name=value, got '{kv}'")
        try:
            p[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            p[k.strip()] = v
    if a.other is not None and op in geo_ops.NEEDS_LAYER:
        p["layer"] = OTHER_ID
    if "resolution" in p and p["resolution"] != "auto":
        p["resolution"] = int(p["resolution"])
    return p


HEAVY_VERTICES = 100_000      # 5.25.7 (run 16, item 48.10): a dissolve or difference of 394k-vertex isochrones took minutes


def vertex_hint(op: str, frames: list) -> str | None:
    """The simplify step to run first when an overlay or a dissolve meets very many vertices, said before it runs (None when light)."""
    if op not in geo_ops.TOPO_OPS:
        return None
    try:
        import shapely
        import numpy as np
        n = int(sum(int(shapely.get_num_coordinates(np.asarray(g.geometry.values, dtype=object)).sum()) for g in frames if g is not None and len(g)))
    except Exception:  # noqa: BLE001
        return None
    if n <= HEAVY_VERTICES:
        return None
    return (f"{op} works on {n:,} vertices, which can take minutes; travel-time areas and other modelled shapes keep their meaning simplified "
            "first: gmap.py data derive NAME --op simplify --in FILE --param tolerance=25 --param units=m (then this op on its output) runs in seconds")


RASTER_OPS = ("slope", "aspect", "hillshade", "calc", "anomaly")
RASTER_SUFFIXES = (".tif", ".tiff", ".vrt")


def _bands(spec, n: int) -> list[int]:
    """'1-30', '1,3,5', 7 or [1, 2] as 1-based band numbers, each checked against the stack's n bands."""
    out: list[int] = []
    items = spec if isinstance(spec, list) else str(spec).replace(" ", "").split(",")
    for it in items:
        t = str(it)
        if "-" in t[1:]:
            lo, hi = t.split("-", 1)
            out += list(range(int(lo), int(hi) + 1))
        elif t:
            out.append(int(t))
    bad = [b for b in out if b < 1 or b > n]
    if not out or bad:
        raise AnalyzeError(f"bands {spec!r}: the raster has bands 1 to {n}" + (f"; {bad[:3]} are outside" if bad else ""))
    return out


CALC_FUNCS = ("abs", "sqrt", "log", "exp", "minimum", "maximum", "where")


def _calc(expr: str, names: dict):
    """A band expression on whole arrays: names a, b (and b1, b2 ... of the first raster), numbers, + - * / ** and the functions of
    CALC_FUNCS. Anything else (attributes, calls of other names, subscripts) is refused before it runs."""
    import ast
    import numpy as np
    tree = ast.parse(str(expr), mode="eval")
    ok = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Load, ast.Call, ast.Compare, ast.Add, ast.Sub, ast.Mult,
          ast.Div, ast.Pow, ast.USub, ast.UAdd, ast.Gt, ast.Lt, ast.GtE, ast.LtE, ast.Eq, ast.NotEq, ast.Mod)
    for n in ast.walk(tree):
        if not isinstance(n, ok):
            raise AnalyzeError(f"calc expression: {type(n).__name__} is not allowed (names, numbers, + - * / ** and {', '.join(CALC_FUNCS)})")
        if isinstance(n, ast.Call) and not (isinstance(n.func, ast.Name) and n.func.id in CALC_FUNCS):
            raise AnalyzeError(f"calc expression: only {', '.join(CALC_FUNCS)} may be called")
        if isinstance(n, ast.Name) and n.id not in names and n.id not in CALC_FUNCS:
            raise AnalyzeError(f"calc expression: unknown name '{n.id}' (use {', '.join(sorted(names)[:6])} ...)")
    env = {f: getattr(np, f) for f in CALC_FUNCS}
    env.update(names)
    with np.errstate(all="ignore"):
        # every node was checked against the list above, and no builtins are reachable
        return np.asarray(eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, env), dtype="float64")  # noqa: S307


def analyze_raster_calc(op: str, src: str, out: str, *, other: str | None = None, params: dict | None = None) -> dict:
    """5.25.11 (run 17, issue d): band arithmetic and anomalies on a raster, so an ERA5 anomaly is a data derive and not a step script.
    calc: params expr ("a - b", "b2 - b1", "where(a > 0, a, 0)"); a is the first raster's band (param band, 1), b the second raster's
    (--other, param other_band, 1), b1 ... bN every band of the first raster. anomaly: one band (param band, or the last) minus the mean of
    the baseline bands (param baseline, e.g. "1-30"), or minus --other when a baseline raster is given; the result is in the data's units."""
    import numpy as np
    import raster_io
    rio = raster_io._rasterio()
    p = dict(params or {})
    with rio.open(src) as ds:
        stack = ds.read(masked=True).astype("float64").filled(np.nan)
        tr, crs, n = ds.transform, ds.crs, ds.count
    other_arr = None
    if other:
        with rio.open(other) as ds2:
            if ds2.width != stack.shape[2] or ds2.height != stack.shape[1]:
                raise AnalyzeError(f"{Path(other).name} is {ds2.width} x {ds2.height} cells and {Path(src).name} is {stack.shape[2]} x {stack.shape[1]}: "
                                   "the two rasters must share one grid (warp one onto the other first)")
            other_arr = ds2.read(int(p.get("other_band", 1)), masked=True).astype("float64").filled(np.nan)
    if op == "calc":
        if not p.get("expr"):
            raise AnalyzeError('calc needs params expr, e.g. --param \'{"expr": "a - b"}\'')
        names = {f"b{i + 1}": stack[i] for i in range(n)}
        names["a"] = stack[_bands(p.get("band", 1), n)[0] - 1]
        if other_arr is not None:
            names["b"] = other_arr
        arr = _calc(p["expr"], names)
        if arr.shape != stack.shape[1:]:
            arr = np.broadcast_to(arr, stack.shape[1:]).astype("float64")
        what = f"band arithmetic {p['expr']}"
    else:
        band = _bands(p.get("band", n), n)[0]
        if other_arr is not None:
            base, bdesc = other_arr, Path(other).name
        else:
            bl = _bands(p.get("baseline", f"1-{max(1, n - 1)}"), n)
            if band in bl and len(bl) > 1:
                bl = [b for b in bl if b != band]
            with np.errstate(all="ignore"):
                base = np.nanmean(stack[[b - 1 for b in bl]], axis=0)
            bdesc = f"the mean of bands {bl[0]} to {bl[-1]}" if bl == list(range(bl[0], bl[-1] + 1)) else f"the mean of bands {bl}"
        arr = stack[band - 1] - base
        what = f"anomaly: band {band} minus {bdesc}"
    outp = Path(out)
    outp.parent.mkdir(parents=True, exist_ok=True)
    raster_io.write_geotiff(outp, np.ma.masked_invalid(arr).astype("float32"), tr, crs, nodata=-9999.0)
    ok = np.isfinite(arr)
    note = (f"{what} of {Path(src).name}: {int(ok.sum()):,} cells"
            + (f", {float(np.nanmin(arr)):.2f} to {float(np.nanmax(arr)):.2f}" if ok.any() else "") + ".")
    return {"op": op, "input": str(src), "output": str(outp), "features_in": None, "features_out": None, "notes": [note], "findings": [],
            "blocked": False, "provenance": {"method_note": f"{what}, worked out cell by cell"}}


def analyze_raster(op: str, src: str, out: str, *, params: dict | None = None, overwrite: bool = False, other: str | None = None) -> dict:
    """5.25.10 (run day 18, issue 54-2): slope, aspect and hillshade of an elevation model, from a GeoTIFF to a GeoTIFF, so slope classes are
    drawn from a DEM through `gmap.py data derive NAME --op slope --in dem.tif --out slope.tif` (a role: raster layer) and not through a
    step script of one's own. Parameters: z_factor (1), units (degrees | percent, slope), azimuth (315) and altitude (45), hillshade."""
    import numpy as np
    import raster_io
    rio = raster_io._rasterio()
    p = dict(params or {})
    outp = Path(out)
    if outp.exists() and not overwrite:
        raise AnalyzeError(f"{outp.name} exists; pass --overwrite to replace it")
    if Path(src).resolve() == outp.resolve():
        raise AnalyzeError("the output would overwrite its own source; choose another output path")
    if outp.suffix.lower() not in (".tif", ".tiff"):
        raise AnalyzeError(f"the {op} of an elevation model is a raster: give --out a .tif file")
    if op in ("calc", "anomaly"):
        return analyze_raster_calc(op, src, out, other=other, params=p)
    with rio.open(src) as ds:
        dem = ds.read(1, masked=True).astype("float64").filled(np.nan)
        tr, crs = ds.transform, ds.crs
        lat = (ds.bounds.top + ds.bounds.bottom) / 2 if raster_io.is_geographic(crs) else raster_io.centre_lat(tr, dem.shape, crs)
    z = float(p.get("z_factor", 1.0))
    if op == "slope":
        units = str(p.get("units", "degrees")).lower()
        if units not in ("degrees", "percent"):
            raise AnalyzeError("slope units are degrees or percent")
        arr = raster_io.slope(dem, tr, z, units, crs=crs, lat=lat)
        what = f"slope in {units} (Horn)"
    elif op == "aspect":
        arr = raster_io.aspect(dem, tr, z, crs=crs, lat=lat)
        what = "aspect in degrees clockwise from north (flat cells empty)"
    else:
        arr = raster_io.hillshade(dem, tr, float(p.get("azimuth", 315.0)), float(p.get("altitude", 45.0)), z, crs=crs, lat=lat)
        what = "hillshade (0 shadow to 1 lit)"
    outp.parent.mkdir(parents=True, exist_ok=True)
    raster_io.write_geotiff(outp, np.ma.masked_invalid(arr).astype("float32"), tr, crs, nodata=-9999.0)
    ok = np.isfinite(arr)
    note = (f"{what} of {Path(src).name}: {int(ok.sum()):,} cells"
            + (f", {float(np.nanmin(arr)):.1f} to {float(np.nanmax(arr)):.1f}" if ok.any() else "") + ".")
    return {"op": op, "input": str(src), "output": str(outp), "features_in": None, "features_out": None, "notes": [note], "findings": [],
            "blocked": False, "provenance": {"method_note": f"{what}, worked out from the elevation model cell by cell"}}


def analyze(op: str, src: str, out: str, *, other: str | None = None, layer: str | None = None, other_layer: str | None = None,
            params: dict | None = None, crs_assume: str | None = None, overwrite: bool = False, strict: bool = True,
            lat_col=None, lon_col=None, wkt_col=None) -> dict:
    """Run one op from files to a file. Returns the report dict (what --report writes)."""
    op = str(op).lower()
    if op in RASTER_OPS and Path(src).suffix.lower() in RASTER_SUFFIXES:
        return analyze_raster(op, src, out, params=params, overwrite=overwrite, other=other)
    if op not in geo_ops.OPS:
        raise AnalyzeError(f"unknown op '{op}'. Ops: {', '.join(sorted(geo_ops.OPS))}")
    outp = Path(out)
    fmt = geo_io.detect_format(outp)
    if outp.exists() and not overwrite:
        raise AnalyzeError(f"{outp.name} exists; pass --overwrite to replace it")
    for sp in (src, other):
        if sp and Path(sp).resolve() == outp.resolve():
            raise AnalyzeError("the output would overwrite its own source; choose another output path")
    p = dict(params or {})
    p["op"] = op
    if op in geo_ops.NEEDS_LAYER and not other:
        raise AnalyzeError(f"op '{op}' needs --other, the second layer")
    notes: list[str] = []
    r = geo_io.read(src, layer=layer, crs_assume=crs_assume, lat_col=lat_col, lon_col=lon_col, wkt_col=wkt_col)
    io_notes = [n.as_dict() for n in r.notes]
    in_findings = [x for x in dl.lint_data(r.gdf, assumed=r.crs_assumed) if not (x["id"] == "MAP-DATA-001" and x["severity"] == "INFO")]
    layers = {}
    other_rows = None
    if other:
        ro = geo_io.read(other, layer=other_layer, crs_assume=crs_assume)
        io_notes += [dict(n.as_dict(), source="other") for n in ro.notes]
        in_findings += [dict(x, message="other: " + x["message"]) for x in dl.lint_data(ro.gdf, assumed=ro.crs_assumed) if not (x["id"] == "MAP-DATA-001" and x["severity"] == "INFO")]
        layers[OTHER_ID] = ro.gdf
        stem = Path(other).stem                                  # 5.11.0: the other layer is also known by its file's name
        if stem and stem != OTHER_ID and stem != Path(src).stem:
            layers[stem] = ro.gdf
        if other_layer and other_layer not in layers:
            layers[other_layer] = ro.gdf
        other_rows = len(ro.gdf)
        p.setdefault(OTHER_PARAM.get(op, "layer"), OTHER_ID)
    third = {"population_covered": "within", "coverage_share": "within", "network_nearest": "compare"}.get(op)
    if third and p.get(third) and Path(str(p[third])).expanduser().is_file():
        more = Path(str(p[third])).expanduser()                # a third file: the areas only what lies inside is counted in, or the sites a what-if adds
        p[third] = more.stem if more.stem not in layers else f"{more.stem}-2"
        layers[p[third]] = geo_io.read(str(more), crs_assume=crs_assume).gdf
    fixed = geo_ops.fixed_ids([p])
    if fixed:
        in_findings = [x for x in in_findings if x["id"] not in fixed]           # the op's own finding replaces the input finding it fixes
    if op == "nearest" and other and Path(other).resolve() == Path(src).resolve() and (other_layer or None) == (layer or None):
        p.setdefault("exclusive", True)                                          # a layer against itself: a feature is not its own nearest
    ctx = geo_ops.Ctx(layers=layers, layer_id=Path(src).stem)
    hint = vertex_hint(op, [r.gdf] + [g for k, g in layers.items() if k == OTHER_ID])
    gdf, notes, op_findings = geo_ops.apply_ops(r.gdf, [{k: v for k, v in p.items() if k not in CHART_ONLY}], ctx)
    if hint:
        notes = [hint] + list(notes)
    prov = ctx.provenance[0]
    if other:
        prov["other_path"] = str(other)
        prov["other_rows"] = other_rows
    prov["source_path"] = str(src)
    if len(gdf) == 0:
        op_findings.append(dl.finding("MAP-OPS-003", "WARN", "the op left no feature; nothing was written", None)) if not any(f["id"] == "MAP-OPS-003" for f in op_findings) else None
        eq = geo_ops.equivalent(op, {k: v for k, v in p.items() if k not in CHART_ONLY}, prov)
        return {"op": op, "output": None, "format": fmt, "features": 0, "notes": notes, "io_notes": io_notes, "findings": in_findings + op_findings,
                "provenance": prov, "equivalent": eq, "blocked": False, "removed": []}
    wr = geo_io.write(gdf, outp, fmt, overwrite=True)
    io_notes += [n.as_dict() for n in wr.notes]
    back = geo_io.read(outp)
    checks = dl.round_trip(gdf, back.gdf, fmt=fmt, field_map=wr.field_map, crs_forced_wgs84=geo_io.FORMATS[fmt].wgs84_only)
    if fmt == "geojson":
        checks += dl.check_geojson_rfc7946(outp)
    if fmt in ("kml", "kmz"):
        checks += dl.check_kml(outp)
    findings = sorted(in_findings + op_findings + checks, key=lambda x: (dl.SEV_ORDER[x["severity"]], x["id"]))
    blocked = any(x["severity"] == "BLOCK" for x in findings)
    removed, kept_blocked = [], []          # 5.21.6: a blocked file the folder will not let us delete is kept and said
    if blocked and strict:
        for suffix in ("", ".prj", ".cpg", ".shx", ".dbf"):
            q = outp if suffix == "" else outp.with_suffix(suffix)
            if q.exists():
                if gc.remove_quietly(q):
                    removed.append(str(q))
                else:
                    kept_blocked.append(str(q))
    eq = geo_ops.equivalent(op, {k: v for k, v in p.items() if k not in CHART_ONLY}, prov)
    stats_path = None
    if (prov or {}).get("stats") and not (blocked and strict):
        # 5.12.0 (B4): an op's numbers (class_share) kept beside its file, for a caption or a beat to read
        stats_path = outp.with_name(outp.stem + ".stats.json")
        stats_path.write_text(json.dumps({"op": op, "by": prov.get("by"), "measure": prov.get("measure"), "stats": prov["stats"]}, indent=1), encoding="utf-8")
    rose_path = None
    if op == "orientation" and stats_path is not None:
        # 5.20.0 (run day 2, item 8): the rose as a figure beside the file, in the brand (rose_chart.py), for a sheet panel or a caption
        try:
            import rose_chart
            ch = rose_chart.draw(prov["stats"], title=p.get("rose_title") or None, tolerance=float(p.get("tolerance", 5.0)))
            rose_path = outp.with_name(outp.stem + ".rose.svg")
            rose_path.write_text(ch["svg"], encoding="utf-8")
            findings += [f for f in ch["findings"] if f.get("severity") != "INFO"]
        except Exception as ex:  # noqa: BLE001 - the numbers stand without the picture; the note says why it is missing
            notes.append(f"the rose figure was not drawn: {str(ex)[:160]}")
    return {"op": op, "output": None if (blocked and strict) else {"path": str(outp), "features": wr.features, "crs": wr.crs, "field_map": wr.field_map,
                                                                    **({"stats": str(stats_path)} if stats_path else {}),
                                                                    **({"rose": str(rose_path)} if rose_path else {})},
            "format": fmt, "features": len(gdf), "fields": [c for c in gdf.columns if c != gdf.geometry.name], "notes": notes, "io_notes": io_notes,
            "findings": findings, "provenance": prov, "equivalent": eq, "blocked": blocked, "removed": removed, **({"kept_blocked": kept_blocked} if kept_blocked else {})}


def print_summary(rep: dict) -> None:
    for n in rep["notes"]:
        print(f"note: {n}")
    for n in rep.get("io_notes", []):
        if n.get("sev") == "WARN":
            print(f"note: {n['msg']}")
    for f in rep["findings"]:
        print(f"{f['id']} {f['severity']}: {f['message']}")
    o = rep.get("output")
    if o:
        print(f"wrote {o['path']}: {o['features']} feature(s), {o['crs'] or 'no CRS'}" + (f"; fields: {', '.join(rep.get('fields') or [])}" if rep.get("fields") else ""))
    elif rep.get("removed"):
        print("output removed: a finding blocked it (see above)")
    else:
        print("nothing written")
    print("provenance: " + json.dumps(rep["provenance"], default=str))
    print("equivalent (geopandas): " + rep["equivalent"]["geopandas"])
    print("equivalent (postgis):   " + rep["equivalent"]["postgis"])


def list_ops() -> str:
    lines = []
    seen = set()
    for name, fn in geo_ops.OPS.items():
        doc = (fn.__doc__ or "").strip().split("\n")[0]
        if id(fn) in seen:
            continue
        seen.add(id(fn))
        lines.append(f"{name:22s} {doc}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("op", help="the op (geo_analyze.py ops lists them)")
    ap.add_argument("--in", dest="src")
    ap.add_argument("--layer")
    ap.add_argument("--other")
    ap.add_argument("--other-layer")
    ap.add_argument("--out")
    ap.add_argument("--report")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--crs-assume")
    ap.add_argument("--lat-col")
    ap.add_argument("--lon-col")
    ap.add_argument("--wkt-col")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--no-strict", action="store_true")
    ap.add_argument("--param", action="append")
    for flag, name, kind in PARAM_FLAGS:
        if kind == "flag":
            ap.add_argument(flag, dest=name, action="store_true")
        elif kind == "bbox":
            ap.add_argument(flag, dest=name, nargs=4, type=float)
        else:
            ap.add_argument(flag, dest=name)
    a = ap.parse_args(argv)
    if a.op == "ops":
        print(list_ops())
        return gc.EXIT_OK
    if not a.src or not a.out:
        print("geo-analyze: --in and --out are required", file=sys.stderr)
        return gc.EXIT_USAGE
    try:
        params = op_params(a, a.op.lower())
        rep = analyze(a.op, a.src, a.out, other=a.other, layer=a.layer, other_layer=a.other_layer, params=params, crs_assume=a.crs_assume,
                      overwrite=a.overwrite, strict=not a.no_strict, lat_col=a.lat_col, lon_col=a.lon_col, wkt_col=a.wkt_col)
    except geo_io.AmbiguousColumns as e:
        print(json.dumps({"error": str(e), "candidates": e.candidates}, indent=2))
        return gc.EXIT_USAGE
    except geo_ops.MeasureCRSError as e:
        print(f"geo-analyze: {e.finding['id']} {e}", file=sys.stderr)
        return gc.EXIT_RUNTIME
    except geo_ops.OpsError as e:
        print(f"geo-analyze: {e}", file=sys.stderr)
        return gc.EXIT_USAGE
    except geo_io.GeoIOError as e:
        print(f"geo-analyze: {e}", file=sys.stderr)
        return gc.EXIT_RUNTIME
    if a.report:
        Path(a.report).parent.mkdir(parents=True, exist_ok=True)
        Path(a.report).write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    if a.json:
        print(json.dumps(rep, indent=2, default=str))
    else:
        print_summary(rep)
    return gc.EXIT_LINT if rep["blocked"] and not a.no_strict else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
