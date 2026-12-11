#!/usr/bin/env python3
"""package_fit: a map's layers made fit for its data package (5.22.0, run day 4, item 10).

A national map's data package carried a roads layer at its source's full detail: a 24 MB KMZ (an 82 MB KML), a 100 MB GeoJSON and a 68 MB
GeoPackage, for lines the map draws at 1:5,000,000. The render cuts and simplifies a layer for the map's scale (MAP-DATA-008); the package now
does the same, and says so:

  clip      each vector layer is cut to the map's window (the visible frame plus a margin, map_plan.detail_window), as drawn
  simplify  lines and areas are simplified to TOL_MM on the page at the map's scale (0.2 mm: finer than a printed line), topology kept;
            points are kept as they are
  cap       a GeoJSON still over GEOJSON_CAP_MB is left out (the GeoPackage carries the layer), and a layer whose KML would pass KML_CAP_MB
            is left out of the KMZ (Google Earth slows to a stop past it); each said with MAP-DATA-017
MAP-DATA-016 (INFO) says what was clipped and simplified, with the vertex counts. `package_detail: full` in the run's options keeps every
vertex (nothing is clipped or simplified; the caps still apply and are said).

`reference_layers` gives the map's state and country lines (the basemap's boundaries) for the QGIS project, so the project opens with the
map's context as well as its data (they are not written as data files of their own).
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TOL_MM = 0.2
GEOJSON_CAP_MB = 50.0
KML_CAP_MB = 40.0
BYTES_PER_VERTEX_JSON = 38.0            # "[-122.123456789,47.123456789]," plus its share of the properties, measured on TIGER roads
BYTES_PER_VERTEX_KML = 40.0
OPEN_REF_LICENCES = ("public-domain", "open", "attribution", "cc0", "cc-by", "ogl", "odbl")


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def vertices(g) -> int:
    import shapely
    if g is None or not len(g):
        return 0
    return int(shapely.get_num_coordinates(g.geometry.values).sum())


def est_mb(g, per_vertex: float) -> float:
    if g is None or not len(g):
        return 0.0
    n_attr = max(0, len(g.columns) - 1)
    return (vertices(g) * per_vertex + len(g) * (60 + 24 * n_attr)) / 1e6


def window_ll(plan) -> tuple | None:
    try:
        import map_plan as mp
        return tuple(float(v) for v in mp.detail_window(plan))
    except Exception:  # noqa: BLE001 - a plan without a frame (a test double) is not clipped
        return None


def scale_den(plan) -> float | None:
    try:
        import map_plan as mp
        return float(mp.scale_denominator(plan))
    except Exception:  # noqa: BLE001
        return None


def fit(plan, layer_id: str, g, options: dict | None = None) -> tuple[object, list[dict]]:
    """The layer `g` (EPSG:4326) cut to the map's window and simplified for its scale. -> (the layer, findings)."""
    import shapely
    options = options or {}
    if g is None or not len(g) or str(options.get("package_detail") or "").lower() == "full":
        return g, []
    before = vertices(g)
    w = window_ll(plan)
    out = g
    did = []
    if w is not None:
        box = shapely.box(*w)
        inside = out.geometry.notna() & out.geometry.intersects(box)
        if not inside.all() or not shapely.contains(box, out.geometry.values[inside.to_numpy()]).all():
            out = out[inside.to_numpy()].copy()
            out["geometry"] = shapely.clip_by_rect(out.geometry.values, *w)
            out = out[~out.geometry.is_empty]
            did.append("cut to the map's window")
    den = scale_den(plan)
    kind = set(out.geometry.geom_type.dropna().unique()) if len(out) else set()
    if den and kind and not kind <= {"Point", "MultiPoint"}:
        crs = getattr(plan, "crs", None) or "EPSG:3857"
        try:
            pr = out.to_crs(crs)
            tol = TOL_MM / 1000.0 * den
            if pr.crs is not None and pr.crs.is_geographic:
                tol = tol / 111_320.0
            simp = shapely.simplify(pr.geometry.values, tol, preserve_topology=True)
            pr = pr.copy()
            pr["geometry"] = simp
            pr = pr[~pr.geometry.is_empty]
            out = pr.to_crs("EPSG:4326")
            did.append(f"simplified to {TOL_MM:g} mm on the page at 1:{den:,.0f}")
        except Exception:  # noqa: BLE001 - a layer that cannot be projected is kept as it was
            pass
    after = vertices(out)
    if not did or after >= before:
        return g if not did else out, ([] if not did else [finding("MAP-DATA-016", "INFO", f"layer '{layer_id}' was {' and '.join(did)} for the data "
                                                                     "package, as the map draws it", {"layer": layer_id})])
    msg = (f"layer '{layer_id}' was {' and '.join(did)} for the data package, as the map draws it: {before:,} vertices to {after:,} "
           f"({after / max(before, 1):.0%}); set package_detail: full to keep every vertex")
    return out, [finding("MAP-DATA-016", "INFO", msg, {"layer": layer_id, "vertices_before": before, "vertices_after": after})]


def geojson_ok(layer_id: str, g, cap_mb: float = GEOJSON_CAP_MB) -> tuple[bool, list[dict]]:
    mb = est_mb(g, BYTES_PER_VERTEX_JSON)
    if mb <= cap_mb:
        return True, []
    return False, [finding("MAP-DATA-017", "WARN", f"layer '{layer_id}': its GeoJSON would be about {mb:,.0f} MB, over the {cap_mb:g} MB a GeoJSON is "
                           "useful at; it is left out and the GeoPackage carries the layer", {"layer": layer_id, "mb": round(mb, 1)})]


def kml_split(items: list[tuple], cap_mb: float = KML_CAP_MB) -> tuple[list[tuple], list[dict]]:
    """The (LayerPlan, gdf, style) items that go into the KMZ: a layer whose KML would pass the cap is left out, with a finding."""
    keep, fs = [], []
    for it in items:
        lid, g = it[0].id, it[1]
        mb = est_mb(g, BYTES_PER_VERTEX_KML)
        if mb > cap_mb:
            fs.append(finding("MAP-DATA-017", "WARN", f"layer '{lid}': its KML would be about {mb:,.0f} MB, past the {cap_mb:g} MB Google Earth opens "
                              "smoothly; it is left out of the KMZ (the GeoPackage and the QGIS project carry it)", {"layer": lid, "mb": round(mb, 1)}))
            continue
        keep.append(it)
    return keep, fs


def reference_layers(plan, tokens: dict | None = None) -> list[tuple]:
    """The map's own state and country lines (plan.basemap boundaries from an open source), cut to the map's window, for the QGIS project:
    [(id, gdf in EPSG:4326, style dict, title)]."""
    import shapely
    out = []
    w = window_ll(plan)
    seen = set()
    for b in getattr(plan, "basemap", None) or []:
        if b.get("kind") not in ("boundary", "states", "countries") or b.get("gdf") is None or not len(b["gdf"]):
            continue
        lic = str(((b.get("entry") or {}).get("license") or {}).get("class") or "").lower()
        if lic and not __import__("licences").is_open(lic):     # 5.24.0 (audit R-05): the one licence reader
            continue
        cls = str(b.get("class") or b.get("kind"))
        lid = f"context-{cls}".replace(" ", "-").lower()
        if lid in seen:
            continue
        seen.add(lid)
        g = b["gdf"].to_crs("EPSG:4326") if b["gdf"].crs is not None else b["gdf"]
        if w is not None:
            g = g[g.geometry.notna() & g.geometry.intersects(shapely.box(*w))].copy()
            g["geometry"] = shapely.clip_by_rect(g.geometry.values, *w)
            g = g[~g.geometry.is_empty]
        if not len(g):
            continue
        g = g[[g.geometry.name]]
        color = (tokens or {}).get("boundary") or (tokens or {}).get("admin_line") or (tokens or {}).get("label") or (128, 128, 128)
        title = {"state": "State lines", "admin1": "State and province lines", "country": "Country lines"}.get(cls, f"{cls.title()} lines")
        style = {"geometry": "line", "title": title, "layer": lid, "mode": "single", "color": color}
        out.append((lid, g, style, title))
    return out
