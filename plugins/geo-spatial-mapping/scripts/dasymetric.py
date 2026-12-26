"""dasymetric: each zone's total moved onto the part of it where people live (5.23.0, the map-types spec of 2026-12-03, T7; GIS Geography
type 11).

    ops: [{op: dasymetric, value: population, mask: buildings}]                        a polygon layer of this spec (building footprints)
    ops: [{op: dasymetric, value: population, mask: built-up}]                         ESA WorldCover's built-up class (library raster)
    ops: [{op: dasymetric, value: population, mask: built-up, mask_raster: wc.tif,     a land cover raster of the person's own, with weights
           weights: {50: 1.0, 40: 0.15, 30: 0.05}}]                                     per class (built-up 50, cropland 40, grassland 30)

The zones (polygons with a count) become their inhabited parts: each zone cut to the mask (a polygon layer, or the raster's cells of the
weighted classes turned to polygons), its whole `value` spread over those parts in proportion to area x weight. The result has the zone's
columns, `value` re-apportioned (`<value>_dasy`), `density_km2` (people per km2 of inhabited ground) and `mask_class`; drawn as a choropleth of
density, the empty ground is left blank. Rules (the spec's T7):

  - Totals per zone are checked to 0.1 percent (MAP-OPS-046 when a zone's parts do not add back up).
  - A zone with no mask inside it keeps its whole area, with MAP-OPS-045 naming it.
  - The mask is named in the legend note and credited (MAP-OPS-044; the library entry's credit when it came from the library).

`population_covered --mode dasymetric --param mask=...` uses the same parts, so people inside a footprint are counted where they live.
"""
from __future__ import annotations

import numpy as np
import geom as gk

WORLDCOVER = "ref.context.world.landcover.esa-worldcover"
BUILT_UP_WEIGHTS = {50: 1.0}               # WorldCover class 50 is built-up
TOTAL_TOL = 0.001
NO_MASK = "whole zone (no mask)"
NO_MASK_LABEL = "No mask: people spread over the whole area"


def _weights(p) -> dict:
    w = p.get("weights")
    if not w:
        return dict(BUILT_UP_WEIGHTS)
    if not isinstance(w, dict):
        raise ValueError("dasymetric weights is a mapping of raster class to weight, e.g. {50: 1.0, 40: 0.15}")
    return {int(k): float(v) for k, v in w.items() if float(v) > 0}


def mask_polygons(gdf_m, p: dict, ctx, go, crs) -> tuple[object, str, dict]:
    """(GeoDataFrame of mask pieces in `crs` with a `weight` column, what the mask is (for the note), provenance extra)."""
    import geopandas as gpd
    mask = p.get("mask")
    if not mask:
        raise go.OpsError("dasymetric needs mask: built-up (WorldCover), buildings or the id of a polygon layer of this spec")
    mask = str(mask)
    if mask in ctx.layers or (mask == "buildings" and "buildings" in ctx.layers):
        other = ctx.other(mask, "dasymetric")
        if go._families(other) - {"Polygon"}:
            raise go.OpsError(f"dasymetric mask: layer '{mask}' must be polygons (building footprints, built-up areas)")
        o = go._in_measure(other, crs)
        wf = p.get("weight_field")
        w = go.pd_numeric(o[wf]).fillna(0).clip(lower=0).to_numpy(dtype=float) if wf and wf in o.columns else np.ones(len(o))
        return gpd.GeoDataFrame({"weight": w}, geometry=o.geometry.values, crs=crs), f"layer '{mask}'", {"mask_layer": mask,
                                                                                                    "mask_words": _layer_words(mask, ctx)}
    if mask in ("built-up", "built_up", "builtup") or p.get("mask_raster"):
        import rasterio
        from rasterio import features
        from rasterio.mask import mask as rmask
        src = p.get("mask_raster") or WORLDCOVER
        entry, fetch_rec, extra_f = None, None, []
        if str(src).startswith("ref."):
            import raster_fetch as rf
            fetch = ctx.raster_fetch or (lambda eid, b: rf.raster_for(eid, b))
            r = fetch(str(src), go._wgs84_bounds(gk.measure(gdf_m, 4326), 0.01))
            path, entry, fetch_rec = r["path"], r.get("entry"), r.get("record")
            extra_f = list(r.get("findings") or [])
        else:
            path = go._local_path(src, ctx)
            if not path.is_file():
                raise go.OpsError(f"dasymetric: mask raster not found: {src}")
        wts = _weights(p)
        pieces, wv = [], []
        with rasterio.open(path) as ds:
            zones_r = gk.measure(gdf_m, ds.crs)
            try:
                arr, tr = rmask(ds, list(zones_r.geometry.values), crop=True, filled=True, nodata=0, indexes=1)
            except ValueError:
                arr, tr = np.zeros((1, 1), dtype="uint8"), ds.transform
            for cls, wgt in wts.items():
                m = arr == cls
                if not m.any():
                    continue
                for geom, _v in features.shapes(m.astype("uint8"), mask=m, transform=tr):
                    from shapely.geometry import shape
                    pieces.append(shape(geom))
                    wv.append(wgt)
            rcrs = ds.crs
        g = gk.measure(gpd.GeoDataFrame({"weight": wv}, geometry=pieces, crs=rcrs), crs) if pieces else gpd.GeoDataFrame({"weight": []}, geometry=[], crs=crs)
        name = (entry or {}).get("title") or ("ESA WorldCover" if src == WORLDCOVER else str(src))
        credit = ((entry or {}).get("license") or {}).get("attribution_text")
        what = f"{name}, class{'es' if len(wts) > 1 else ''} {', '.join(f'{k} (weight {v:g})' for k, v in wts.items())}"
        return g, what, {"mask_raster": str(src), "weights": wts, "mask_words": f"the built-up land of {name}", "credit": credit, "library_ref": (entry or {}).get("id"),
                         **({"fetch": {k: v for k, v in fetch_rec.items() if k != "files"}} if fetch_rec else {}), "_findings": extra_f}
    if mask == "buildings":
        raise go.OpsError("dasymetric mask buildings needs the building footprints as a layer of this spec named buildings (draw: false), or "
                          "name the footprints layer's id as the mask")
    raise go.OpsError(f"dasymetric mask '{mask}' is not a layer of this spec; use built-up (WorldCover), a polygon layer's id, or mask_raster")


def _layer_words(mask: str, ctx) -> str:
    """5.23.0 (cold reads, fixkeys 5): a mask layer in a reader's words for the key and the source line: its name, else its id ("buildings" ->
    "the buildings"; "footprints_2024" -> "the footprints 2024")."""
    name = None
    for ly in (getattr(ctx, "spec", None) or {}).get("layers") or []:
        if isinstance(ly, dict) and ly.get("id") == mask:
            name = ly.get("name")
    w = str(name or mask).replace("_", " ").replace("-", " ").strip()
    return w if w[:4].lower() == "the " else f"the {w[:1].lower() + w[1:] if w[1:2].islower() else w}"


def apportion(zones, val: str, pieces, crs):
    """Each zone cut to the mask pieces, its value spread by area x weight. -> (parts GeoDataFrame, per-zone check rows, zones with no mask)."""
    import geopandas as gpd
    import shapely
    zv = zones.copy()
    zv["__z"] = np.arange(len(zv))
    zv[val] = go_numeric(zv[val])
    parts, empty = [], []
    if len(pieces):
        tree = shapely.STRtree(np.asarray(pieces.geometry.values, dtype=object))
        pw = pieces["weight"].to_numpy(dtype=float)
    attrs = [c for c in zones.columns if c != zones.geometry.name]
    for i, z in enumerate(zv.geometry.values):
        total = float(zv[val].iloc[i])
        hits = tree.query(z, predicate="intersects") if len(pieces) else []
        geoms, ws = [], []
        for j in hits:
            g = shapely.intersection(z, pieces.geometry.values[j])
            if g.is_empty or g.area <= 0:
                continue
            geoms.append(g)
            ws.append(g.area * pw[j])
        if not geoms or sum(ws) <= 0:
            empty.append(i)
            parts.append((i, z, total, NO_MASK))
            continue
        tot_w = sum(ws)
        # pieces of one weight merged per zone: fewer, larger polygons
        by_w: dict = {}
        for g, w_ in zip(geoms, ws, strict=True):
            k = round(w_ / g.area, 9)
            by_w.setdefault(k, []).append((g, w_))
        for k, items in by_w.items():
            gg = shapely.union_all([x[0] for x in items])
            share = sum(x[1] for x in items) / tot_w
            parts.append((i, gg, total * share, f"mask (weight {k:g})"))
    rows, geoms = [], []
    for i, g, v, cls in parts:
        rec = {a: zones.iloc[i][a] for a in attrs}
        rec[f"{val}_dasy"] = v
        rec["mask_class"] = cls
        rec["_zone"] = i
        rows.append(rec)
        geoms.append(g)
    out = gpd.GeoDataFrame(rows, geometry=geoms, crs=crs)
    if len(out):
        a_km2 = out.geometry.area.to_numpy() / 1e6
        out["density_km2"] = np.where(a_km2 > 0, out[f"{val}_dasy"].to_numpy(dtype=float) / np.maximum(a_km2, 1e-12), 0.0)
        # 5.23.0 (cold reads of the golden jobs, fixkeys 5): a zone with no mask has no density on inhabited ground: it is left unclassed
        # (the map's No mask class, hatched and keyed "No mask: whole area"), so its whole area, drawn pale, no longer takes the eye and
        # sets the class breaks; its re-apportioned count is kept
        out.loc[out["mask_class"] == NO_MASK, "density_km2"] = np.nan
    return out, empty


def go_numeric(s):
    import pandas as pd
    return pd.to_numeric(s, errors="coerce").fillna(0.0).clip(lower=0)


def run(gdf, p: dict, ctx, go):
    go._require_crs(gdf, "dasymetric")
    if go._families(gdf) - {"Polygon"}:
        raise go.OpsError("dasymetric needs polygons: the zones whose totals are moved (census areas, districts)")
    val = p.get("value")
    if not val or val not in gdf.columns:
        raise go.OpsError("dasymetric needs value: the count each zone holds (population, households)" + (f" ('{val}' is not a column)" if val else ""))
    import ops_lint
    findings = ops_lint.lint_value_is_rate(val, go.pd_numeric(gdf[val]).to_numpy(dtype=float))
    findings = [{**f, "message": f["message"].replace("population_covered", "dasymetric")} for f in findings]
    crs, why = go.measure_crs(gdf, "area", ctx=ctx)
    zones = go._in_measure(gdf, crs)
    try:
        pieces, what, extra = mask_polygons(zones, p, ctx, go, crs)
    except ValueError as ex:
        raise go.OpsError(f"dasymetric: {ex}") from None
    findings += extra.pop("_findings", [])
    out, empty = apportion(zones, val, pieces, crs)
    src_tot = go_numeric(zones[val]).to_numpy(dtype=float)
    back = np.bincount(out["_zone"].to_numpy(dtype=int), weights=out[f"{val}_dasy"].to_numpy(dtype=float), minlength=len(zones)) if len(out) else np.zeros(len(zones))
    off = np.where(src_tot > 0, np.abs(back - src_tot) / np.maximum(src_tot, 1e-12), np.abs(back))
    bad = np.where(off > TOTAL_TOL)[0]
    name_f = p.get("id_field") if p.get("id_field") in gdf.columns else next((c for c in ("name", "NAME", "GEOID", "id") if c in gdf.columns), None)

    def nm(i):
        return str(gdf.iloc[i][name_f]) if name_f else f"row {i}"
    if bad.size:
        findings.append({"id": "MAP-OPS-046", "severity": "WARN", "detail": {"zones": [nm(i) for i in bad[:20]], "worst": float(off.max())},
                         "message": f"dasymetric: {bad.size} zone(s) do not add back up to their total within {TOTAL_TOL:.1%} (worst {off.max():.2%}: "
                                    f"{', '.join(nm(i) for i in bad[:5])}); the parts are wrong, so the map is not drawn from them (a defect to report)"})
    if empty:
        findings.append({"id": "MAP-OPS-045", "severity": "WARN", "detail": {"zones": [nm(i) for i in empty[:50]]},
                         "message": f"dasymetric: {len(empty)} zone(s) have no mask inside them ({', '.join(nm(i) for i in empty[:6])}"
                                    f"{'...' if len(empty) > 6 else ''}) and keep their whole area: their people are spread evenly over it, as on a "
                                    "choropleth. Check the mask covers the map (a building layer for the whole area, the right raster window)"})
    credit = extra.get("credit")
    import reader_words as rw
    mw = extra.pop("mask_words", None) or what
    vw = rw.label(val)
    findings.insert(0, {"id": "MAP-OPS-044", "severity": "INFO", "detail": {"mask": what, "zones": int(len(zones)), "parts": int(len(out))},
                        "message": f"dasymetric: each zone's {val} moved onto where people live by the mask ({what}); density is drawn only there, "
                                   "and the legend note names the mask" + (f" (credit: {credit})" if credit else "")})
    out = out.drop(columns=["_zone"])
    out = go._back(out, gdf.crs)
    inhabited = float(gk.measure(out.loc[out["mask_class"] != NO_MASK], crs).geometry.area.sum() / 1e6) if len(out) else 0.0
    zone_km2 = float(zones.geometry.area.sum() / 1e6)
    note = (f"Dasymetric: {val} of {len(zones)} zone(s) moved onto their inhabited part by the mask ({what}), in proportion to area x weight, "
            f"measured in {crs} ({why}); {inhabited:,.1f} of {zone_km2:,.1f} km2 is inhabited ground; totals per zone kept to {TOTAL_TOL:.1%}."
            + (f" Mask credit: {credit}." if credit else ""))
    return go.OpResult(out, [note], findings, go._prov("dasymetric", p, len(gdf), len(out), crs, value=val, mask=what, zones_without_mask=len(empty),
                                                        inhabited_km2=round(inhabited, 3), zone_km2=round(zone_km2, 3),
                                                        total=float(src_tot.sum()), total_after=float(back.sum()),
                                                        # 5.23.0 (cold reads, fixkeys 5): the key and the source line in a reader's words
                                                        legend_note=f"People placed where they live: on {mw}",
                                                        method_note=f"Each area's {vw} placed on {mw} inside it, not spread over the whole area"
                                                                    + (f" ({credit})" if credit else ""),
                                                        no_mask_label=NO_MASK_LABEL if empty else None,
                                                        **{k: v for k, v in extra.items() if v is not None}))


def covered(gdf_footprints, zones, val: str, p: dict, ctx, go, crs):
    """population_covered --mode dasymetric: the zones' value moved onto their inhabited parts first, then apportioned to each footprint by
    the share of each part inside it. -> (Series aligned to gdf_footprints.index, the mask's description)."""
    pieces, what, _extra = mask_polygons(go._in_measure(zones, crs), p, ctx, go, crs)
    parts, _empty = apportion(go._in_measure(zones, crs), val, pieces, crs)
    parts = parts[[f"{val}_dasy", parts.geometry.name]].rename(columns={f"{val}_dasy": "__dv"})
    s = go._areal_interpolate(gdf_footprints, parts, "__dv", "area_weighted", crs)
    return s, what
