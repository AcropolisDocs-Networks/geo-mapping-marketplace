#!/usr/bin/env python3
"""geo-inspect: say what is in a geodata file and flag problems before anyone builds on it (spec 7).

    geo_inspect.py FILE [--layer L] [--crs EPSG:n] [--thumbnail OUT.png] [--text]

A GeoTIFF or another raster is reported by its size, cells, CRS, bands, values and nodata (5.25.17). A vector file:
file and layer facts, CRS, geometry types, feature count, bounding box (native and WGS84), the attribute schema with null
and distinct counts, invalid and empty geometry counts, encoding, size, and the findings of the data and CRS lints. It also
proposes a display projection with the reason. The optional thumbnail is neutral grey and carries no text, so it never needs
a brand or a font; the styled map is made by the map skills.

Exit code 3 when any finding is a BLOCK (the data should not be mapped as it is).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import crs_engine as ce  # noqa: E402
import data_lint as dl  # noqa: E402
import geo_io  # noqa: E402
import gmap_common as gc  # noqa: E402

THUMB_MAX_FEATURES = 20_000
SAMPLE_VALUES = 3


def _schema(gdf) -> list[dict]:
    out = []
    geom = gdf.geometry.name
    for c in gdf.columns:
        if c == geom:
            continue
        s = gdf[c]
        nn = int(s.notna().sum())
        item = {"name": c, "type": str(s.dtype), "non_null": nn, "null": int(len(s) - nn)}
        try:
            item["distinct"] = int(s.nunique(dropna=True))
        except TypeError:
            item["distinct"] = None
        vals = s.dropna().astype(str).unique()[:SAMPLE_VALUES]
        item["sample"] = [v[:40] for v in vals]
        if s.dtype.kind in "iuf" and nn:
            item["min"], item["max"] = float(s.min()), float(s.max())
        out.append(item)
    return out


RASTER_EXTS = (".tif", ".tiff", ".vrt", ".img", ".asc", ".jp2")
STATS_MAX_PX = 1024              # a raster's values are read at this size at most, for its range


def inspect_raster(path, thumbnail=None) -> dict:
    """5.25.17 (run 24, item 71): the same report for a GeoTIFF (or another raster): size, cells, CRS, bands, nodata, values, whether it is a Cloud
    Optimized GeoTIFF. The skill said it answers what is in a geodata file, and a GeoTIFF was refused."""
    import numpy as np
    import raster_io as rio
    from pyproj import CRS, Transformer
    p = Path(path)
    try:
        info = rio.open_info(p)
    except rio.RasterError as e:
        raise geo_io.GeoIOError(str(e)) from None
    import rasterio
    bands, findings = [], []
    with rasterio.open(p) as ds:
        k = max(1.0, max(ds.width, ds.height) / STATS_MAX_PX)
        shape = (max(1, int(ds.height / k)), max(1, int(ds.width / k)))
        for b in ds.indexes:
            a = ds.read(b, out_shape=shape, masked=True)
            a = np.ma.masked_invalid(a)
            v = a.compressed()
            bands.append({"band": b, "type": ds.dtypes[b - 1], "description": ds.descriptions[b - 1], "unit": ds.units[b - 1],
                          "nodata": info["nodatavals"][b - 1], "empty_share": round(1 - v.size / a.size, 4),
                          **({"min": float(v.min()), "median": float(np.median(v)), "max": float(v.max())} if v.size else {})})
            if b == 1 and thumbnail and v.size:
                from PIL import Image
                lo, hi = (float(x) for x in np.percentile(v, (2, 98)))
                g = np.clip((np.ma.filled(a, lo) - lo) / ((hi - lo) or 1.0), 0, 1) * 200 + 40
                Path(thumbnail).parent.mkdir(parents=True, exist_ok=True)
                Image.fromarray(np.where(np.ma.getmaskarray(a), 255, g).astype("uint8")).save(thumbnail)
    crs = {"defined": bool(info["crs"]), "authority": info["crs"], "assumed": False}
    rep = {"file": {"name": p.name, "bytes": p.stat().st_size, "format": info["driver"], "layers": [], "layer_read": None, "encoding": None}, "kind": "raster",
           "size_px": info["size"], "cell": info["res"], "crs": crs, "bands": bands, "cloud_optimized": info["is_cog"], "cog_reason": info["cog_reason"],
           "overviews": info["overviews"][0] if info["overviews"] else [], "compression": info["compression"], "bbox_native": info["bounds"]}
    if info["crs"]:
        c = CRS.from_user_input(info["crs"])
        crs["name"], crs["units"] = c.name, (c.axis_info[0].unit_name if c.axis_info else None)
        try:
            rep["bbox_wgs84"] = [float(v) for v in Transformer.from_crs(c, 4326, always_xy=True).transform_bounds(*info["bounds"], densify_pts=41)]
        except Exception as e:  # noqa: BLE001 - a raster past its projection's edge has no box in degrees
            rep["bbox_wgs84_note"] = str(e)[:100]
    else:
        findings.append({"id": "MAP-CRS-001", "severity": "BLOCK", "message": "the raster has no coordinate reference system: ask what it is before it is mapped"})
    if any(b["empty_share"] >= 1 for b in bands):
        findings.append({"id": "MAP-DATA-018", "severity": "BLOCK", "message": "a band holds no value at all"})
    for b in bands:
        if b["nodata"] is None and "min" in b and b["min"] <= -9999:
            findings.append({"id": "MAP-DATA-018", "severity": "WARN", "message": f"band {b['band']} holds {b['min']:g} and names no nodata value: it reads as a missing-value mark"})
    rep["findings"], rep["io_notes"] = findings, []
    rep["verdict"] = "do not map as is: " + "; ".join(f["message"] for f in findings if f["severity"] == "BLOCK") if any(f["severity"] == "BLOCK" for f in findings) \
        else "usable, with warnings" if findings else "usable"
    if thumbnail:
        rep["thumbnail"] = str(thumbnail) if Path(thumbnail).is_file() else None
    return rep


def inspect(path, layer=None, crs_assume=None, thumbnail=None, **read_kw) -> dict:
    p = Path(path)
    if p.suffix.lower() in RASTER_EXTS:
        return inspect_raster(p, thumbnail)
    r = geo_io.read(p, layer=layer, crs_assume=crs_assume, **read_kw)
    g = r.gdf
    import shapely

    geoms = g.geometry
    types = geoms[~geoms.isna()].geom_type.value_counts().to_dict()
    rep: dict = {
        "file": {"name": p.name, "bytes": p.stat().st_size, "format": r.format, "layers": r.layers or [r.layer], "layer_read": r.layer,
                 "encoding": r.encoding},
        "features": int(len(g)),
        "geometry_types": {k: int(v) for k, v in types.items()},
        "vertices": dl.vertex_count(g),
        "empty_or_null_geometry": int((geoms.isna() | geoms.is_empty).sum()),
        "invalid_geometry": int((~shapely.is_valid(geoms.values) & ~geoms.isna().values).sum()),
        "crs": ce.describe(g) | {"assumed": r.crs_assumed},
        "attributes": _schema(g),
    }
    if len(g) and not any(map(lambda v: v != v, g.total_bounds)):
        rep["bbox_native"] = [float(v) for v in g.total_bounds]
        if g.crs is not None and not g.crs.equals("EPSG:4326"):
            rep["bbox_wgs84"] = [float(v) for v in g.to_crs("EPSG:4326").total_bounds]
        elif g.crs is not None:
            rep["bbox_wgs84"] = rep["bbox_native"]
    findings = dl.lint_data(g, assumed=r.crs_assumed) + row_checks(g)
    rep["findings"] = findings
    rep["io_notes"] = [n.as_dict() for n in r.notes]
    if g.crs is not None and len(g):
        try:
            choice = ce.choose_display(g, "thematic")
            rep["suggested_display_crs"] = {k: choice[k] for k in ("crs", "name", "rationale", "equal_area")}
        except Exception as e:                       # a suggestion must never stop a report
            rep["suggested_display_crs"] = {"error": str(e)[:100]}
    rep["verdict"] = ("do not map as is: " + "; ".join(f["message"] for f in findings if f["severity"] == "BLOCK")[:300]) \
        if any(f["severity"] == "BLOCK" for f in findings) else \
        ("usable, with warnings" if any(f["severity"] == "WARN" for f in findings) else "usable")
    if thumbnail:
        rep["thumbnail"] = make_thumbnail(g, thumbnail)
    return rep


CODE_NAMES = ("zip", "zipcode", "postcode", "postal", "postal_zip", "fips", "geoid", "statefp", "countyfp", "tract", "blockgroup", "zip5")


def row_checks(g) -> list[dict]:
    """5.20.2 (run day 4, item 11): the rows a table brings that a map should not take on trust, each counted with examples. A raw address CSV
    from Boulder County had 453 rows with no coordinates (reported only as 139,359 points of 139,812), 285 places with more than one row
    (325 at one point) and ZIP codes read as decimals (80503.0); inspect said "usable, with warnings" about none of them.
    MAP-DATA-013 rows with no geometry, MAP-DATA-014 several rows at one point, MAP-DATA-015 a code column read as a number."""
    import numpy as np
    fs: list[dict] = []
    n = len(g)
    if not n:
        return fs
    geoms = g.geometry
    missing = geoms.isna() | geoms.is_empty
    k = int(missing.sum())
    if k:
        ex = ", ".join(str(i) for i in list(g.index[missing.to_numpy()])[:5])
        fs.append(dl.finding("MAP-DATA-013", "WARN", f"{k:,} of {n:,} row(s) have no location (no coordinates or an empty geometry; rows {ex}"
                             + (" ..." if k > 5 else "") + "): they are left off the map; count them in the caption or fix the source"))
    pts = geoms[~missing]
    if len(pts) and (pts.geom_type == "Point").all():
        xy = np.round(np.column_stack([pts.x.to_numpy(), pts.y.to_numpy()]), 7)
        _, counts = np.unique(xy, axis=0, return_counts=True)
        many = counts[counts > 1]
        if len(many):
            fs.append(dl.finding("MAP-DATA-014", "INFO", f"{len(many):,} place(s) hold more than one row ({int(many.sum()):,} rows in all; up to {int(many.max()):,} at one point):"
                                 " units of one building, or a placeholder location; a dot map draws each place once"))
    for c in g.columns:
        if c == g.geometry.name:
            continue
        name = str(c).lower().replace(" ", "").replace("-", "_")
        if name in CODE_NAMES or name.endswith(("_zip", "zip", "_fips", "_geoid")):
            if str(g[c].dtype).startswith(("float", "int")):
                fs.append(dl.finding("MAP-DATA-015", "WARN", f"'{c}' looks like a code (ZIP, FIPS, GEOID) but was read as a number ({g[c].dtype}): leading "
                                     "zeros are lost and a float writes 80503.0; read it as text before joining on it"))
    return fs


def make_thumbnail(gdf, out) -> str | None:
    """A small neutral-grey preview, no text. Returns the path, or None when there is nothing to draw."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    g = gdf[~(gdf.geometry.isna() | gdf.geometry.is_empty)]
    if g.empty:
        return None
    if len(g) > THUMB_MAX_FEATURES:
        g = g.sample(THUMB_MAX_FEATURES, random_state=0)
    if g.crs is not None and not g.crs.is_projected:
        try:
            g = g.to_crs(ce.choose_display(g, "reference")["crs"])
        except Exception:
            pass
    fig, ax = plt.subplots(figsize=(6.4, 4.0), dpi=100)
    kinds = set(g.geom_type)
    if kinds & {"Polygon", "MultiPolygon"}:
        g.plot(ax=ax, color="0.82", edgecolor="0.35", linewidth=0.4)
    elif kinds & {"LineString", "MultiLineString"}:
        g.plot(ax=ax, color="0.3", linewidth=0.6)
    else:
        g.plot(ax=ax, color="0.25", markersize=6)
    ax.set_aspect("equal")
    ax.axis("off")
    fig.subplots_adjust(0.01, 0.01, 0.99, 0.99)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, facecolor="white")
    plt.close(fig)
    return str(out)


def as_text(rep: dict) -> str:
    f = rep["file"]
    if rep.get("kind") == "raster":
        lines = [f"{f['name']}  {rep['size_px'][0]} x {rep['size_px'][1]} cells of {rep['cell'][0]:g}  {f['format']}  {len(rep['bands'])} band(s)",
                 f"CRS: {rep['crs'].get('authority') or 'none'}", "Cloud optimized: " + ("yes" if rep["cloud_optimized"] else "no") + f" ({rep['cog_reason']})"]
        if "bbox_wgs84" in rep:
            lines.append("Extent (WGS84): " + ", ".join(f"{v:.4f}" for v in rep["bbox_wgs84"]))
        lines += [f"Band {b['band']}: {b['type']}, " + (f"{b['min']:g} to {b['max']:g}" if "min" in b else "empty") + f", {b['empty_share']:.0%} empty, nodata {b['nodata']}"
                  for b in rep["bands"]]
        return "\n".join(lines + [f"{x['severity']:5} {x['id']}  {x['message']}" for x in rep["findings"]] + ["Verdict: " + rep["verdict"]])
    lines = [f"{f['name']}  {rep['features']} features  {f['format']}  layer '{f['layer_read']}'"
             + (f"  ({len(f['layers'])} layers)" if len(f["layers"]) > 1 else "")]
    c = rep["crs"]
    lines.append(f"CRS: {c.get('authority') or c.get('name')} {'(assumed) ' if c.get('assumed') else ''}" if c.get("defined") else "CRS: none")
    lines.append("Geometry: " + ", ".join(f"{k} {v}" for k, v in rep["geometry_types"].items()) + f"; {rep['vertices']} vertices")
    if "bbox_wgs84" in rep:
        lines.append("Extent (WGS84): " + ", ".join(f"{v:.4f}" for v in rep["bbox_wgs84"]))
    lines.append("Attributes: " + ", ".join(f"{a['name']} ({a['type']}, {a['null']} null)" for a in rep["attributes"][:12])
                 + (" ..." if len(rep["attributes"]) > 12 else ""))
    for x in rep["findings"]:
        lines.append(f"{x['severity']:5} {x['id']}  {x['message']}")
    if "suggested_display_crs" in rep and "crs" in rep["suggested_display_crs"]:
        s = rep["suggested_display_crs"]
        lines.append(f"Suggested display CRS: {s['name']} ({s['crs'][:40]})")
    lines.append("Verdict: " + rep["verdict"])
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path")
    ap.add_argument("--layer")
    ap.add_argument("--crs", help="CRS to assume when the file has none")
    ap.add_argument("--thumbnail", help="write a neutral PNG preview here")
    ap.add_argument("--lat-col")
    ap.add_argument("--lon-col")
    ap.add_argument("--wkt-col")
    ap.add_argument("--text", action="store_true", help="plain-text summary instead of JSON")
    a = ap.parse_args(argv)
    try:
        rep = inspect(a.path, a.layer, a.crs, a.thumbnail, lat_col=a.lat_col, lon_col=a.lon_col, wkt_col=a.wkt_col)
    except geo_io.AmbiguousColumns as e:
        print(json.dumps({"error": str(e), "candidates": e.candidates}, indent=2))
        return gc.EXIT_USAGE
    except geo_io.GeoIOError as e:
        print(f"geo-inspect: {e}", file=sys.stderr)
        return gc.EXIT_RUNTIME
    print(as_text(rep) if a.text else json.dumps(rep, indent=2, default=str))
    return dl.worst(rep["findings"])


if __name__ == "__main__":
    sys.exit(main())
