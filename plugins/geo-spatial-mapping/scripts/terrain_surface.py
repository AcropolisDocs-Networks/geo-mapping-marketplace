#!/usr/bin/env python3
"""terrain_surface: the surface a MapSpec asks lidar points for (5.22.0; the run day 2, item 8 surface, now asked for from a MapSpec).

    terrain:
      on: true
      source: usgs-lidar            # or a LAS / LAZ file beside the MapSpec
      surface: ground+buildings     # dtm (bare earth, the default) | dsm (everything but noise) | ground+buildings
      buildings: buildings          # ground+buildings: a polygon layer of this MapSpec, or a footprints file (Overture, OpenStreetMap)
      resolution_m: 2               # the cell (default: the relief pixel's ground size, never finer than 1 m)

`lidar.py usgs --surface ground+buildings --buildings FILE` made this surface by hand (Tempe, run day 2): the bare ground with each building
raised to its roof (the 90th percentile of the points inside its footprint), trees and wires left out. A MapSpec now asks for it: the window's
3DEP point cloud is read once (lidar.usgs, its nodes kept in the lidar cache), gridded to the surface asked for and cached by (window, cell,
surface, footprints), so a second build reads nothing. A LAS or LAZ file the person brought is gridded the same way. Any other source is a
grid already: terrain.surface is said not to apply (MAP-TER-004 INFO) and the DEM is drawn as it is.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SURFACES = ("dtm", "dsm", "ground+buildings")
MIN_CELL_M = 1.0


def finding(fid: str, sev: str, msg: str) -> dict:
    return {"id": fid, "severity": sev, "message": msg, "detail": None}


def asked(spec: dict) -> str:
    return str(((spec or {}).get("terrain") or {}).get("surface") or "dtm").lower()


def footprints(plan, name):
    """The building footprints: a polygon layer of the plan, or a file beside the MapSpec. -> GeoDataFrame."""
    if not name:
        raise ValueError("terrain.surface ground+buildings needs terrain.buildings: a polygon layer of this MapSpec or a footprints file")
    lyr = next((l for l in getattr(plan, "layers", []) or [] if getattr(l, "id", None) == str(name)), None)
    if lyr is not None:
        if getattr(lyr, "kind", None) != "polygon" or lyr.gdf is None or not len(lyr.gdf):
            raise ValueError(f"terrain.buildings '{name}' is not a polygon layer with features")
        return lyr.gdf
    p = Path(str(name))
    p = p if p.is_absolute() else Path(plan.spec_path).parent / p
    if not p.is_file():
        raise ValueError(f"terrain.buildings '{name}' is neither a layer of this MapSpec nor a file beside it")
    import geo_io
    return geo_io.read(str(p)).gdf


def _fp_key(gdf) -> str:
    try:
        import shapely
        return hashlib.sha1(b"".join(bytes(b) for b in shapely.to_wkb(gdf.geometry.values))).hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return f"n{len(gdf)}"


def dem(plan, win, shape, cfg: dict, explicit: bool, *, usgs=None) -> tuple[dict | None, list[dict], bool]:
    """The DEM for a terrain block with surface dsm or ground+buildings. -> (result {ok, path, record, findings} or None, findings, handled):
    handled False means the source is not lidar and the normal route draws it (the INFO says the surface does not apply)."""
    import gmap_common as gc
    import map_raster as mr_
    import terrain_fetch as tf
    surface = asked(plan.spec)
    sev = "WARN" if explicit else "INFO"
    if surface not in SURFACES:
        return None, [finding("MAP-TER-004", sev, f"terrain.surface is dtm, dsm or ground+buildings, not '{surface}'")], True
    src = cfg["source"]
    tb = (plan.spec.get("terrain") or {}).get("buildings")
    is_file = src not in tf.SOURCE_NAMES
    import lidar
    if is_file:
        p = Path(src)
        p = p if p.is_absolute() else Path(plan.spec_path).parent / p
        if not lidar.is_lidar(p):
            return None, [finding("MAP-TER-004", "INFO", f"terrain.surface {surface} is made from lidar points; {p.name} is a grid already and is drawn as it is")], False
    elif src != "usgs-lidar":
        return None, [finding("MAP-TER-004", "INFO", f"terrain.surface {surface} is made from lidar points (terrain.source usgs-lidar, or a LAS or LAZ "
                                                     f"file); the {src} DEM is drawn as it is")], False
    cell = max(MIN_CELL_M, float(cfg.get("resolution_m") or 0) or mr_.ground_m_per_px(plan, win, shape))
    try:
        fp = footprints(plan, tb) if surface == "ground+buildings" else None
    except ValueError as ex:
        return None, [finding("MAP-TER-004", sev, f"{ex}; the map was built without relief")], True
    wgs = mr_.window_wgs84(plan, win)
    key = hashlib.sha1(json.dumps({"src": "file:" + str(src) if is_file else src, "w": [round(v, 5) for v in wgs], "cell": round(cell, 2),
                                   "surface": surface, "fp": _fp_key(fp) if fp is not None else None}, sort_keys=True).encode()).hexdigest()[:16]
    root = tf.cache_root(gc.workdir(create=True)) / "lidar-surface"
    out = root / f"{key}.tif"
    if out.is_file() and out.with_suffix(".json").is_file():
        rec = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        rec["cached"] = True
        return {"ok": True, "path": str(out), "record": rec, "findings": []}, [], True
    root.mkdir(parents=True, exist_ok=True)
    try:
        if is_file:
            if surface == "ground+buildings":
                g = lidar.ground_plus_buildings([p], fp, cell=cell, crs=cfg.get("crs"))
            else:
                g = lidar.grid([p], cell=cell, surface=surface, crs=cfg.get("crs"))
            rec = lidar.write(g, out, sources=[str(p)])
            rec["source"] = "user"
        else:
            if mr_.offline():
                return None, [finding("MAP-TER-004", "INFO", "offline (GMAP_OFFLINE=1): the lidar points are not fetched and no surface is cached for this window")], True
            rec = (usgs or lidar.usgs)(wgs, out, cell=cell, surface=surface, buildings=fp)
    except lidar.LidarError as ex:
        return None, [finding("MAP-TER-004", sev, f"the {surface} surface could not be made ({ex}); the map was built without relief")], True
    rec.setdefault("retrieved_at", tf.today())
    rec["surface_asked"] = surface
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    note = finding("MAP-TER-001", "INFO", f"terrain.surface {surface}: gridded at {cell:g} m from "
                   + (f"{Path(str(src)).name}" if is_file else f"the 3DEP point cloud {rec.get('resource') or ''}".rstrip())
                   + (f", {rec.get('raised', 0)} of {rec.get('buildings', 0)} buildings raised to their roofs" if surface == "ground+buildings" else ""))
    return {"ok": True, "path": str(out), "record": rec, "findings": [note]}, [note], True
