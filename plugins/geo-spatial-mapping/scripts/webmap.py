#!/usr/bin/env python3
"""webmap: MapSpec in, one self-contained web map page out (spec 7.2 webmap-render and webmap-controls, 10.1).

    webmap.py --spec map.yaml [--out DIR] [--brand SLUG]

The page is a single .html file: its map engine and style inlined with their licences, Inter embedded, brand chrome from the brand pack's
screen or print tokens, the data embedded, a bundled background that works with no network, and, when the MapSpec names a tile provider
the registry allows, tiles from that provider's host only. A Content-Security-Policy in the page lets it call nothing but the hosts in its
own manifest. The accreditation is hidden metadata only. `build_map.py --formats html` calls this.

Two engines (M14): Leaflet (BSD-2) draws GeoJSON in the page; MapLibre GL JS (BSD-3, with the `pmtiles` reader) draws GeoJSON and, for
large layers, PMTiles archives embedded in the page, labels as real symbol layers in Inter, and a Protomaps vector basemap. `webmap.engine:
auto` (the default) picks MapLibre when the page carries more than AUTO_MAPLIBRE_FEATURES features, a layer goes into the page as tiles, the
basemap is vector tiles, or the time slider or the swipe compare is on; Leaflet otherwise. The page's controls are the same on both: one
controller (assets/web/page.js) and one small adapter per engine (assets/web/engine-leaflet.js, engine-maplibre.js).
"""
from __future__ import annotations

import argparse
import base64
import functools
import datetime as dt
import hashlib
import html
import json
import math
import re
import warnings
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import confidentiality as cfd  # noqa: E402
import gmap_common as gc  # noqa: E402
import page_shapes  # noqa: E402
import geo_locale as gl  # noqa: E402
import legend as lg  # noqa: E402
import map_look  # noqa: E402
import map_plan as mp  # noqa: E402
import policy as _policy  # noqa: E402
import provenance  # noqa: E402
import tile_registry as tr  # noqa: E402
import text_lint  # noqa: E402
import webmap_leaflet2 as wl2  # noqa: E402
import webmap_maplibre as wml_top  # noqa: E402

LEAFLET_VERSION = "1.9.4"
MARKERCLUSTER_VERSION = "2.0.0"   # 5.20.0 (decided 2026-12-01): Leaflet.markercluster on Leaflet 1.9.4 pages (vendor/markercluster)
MARKERCLUSTER_LICENSE = "MIT"     # the package and its repository's MIT-LICENCE.txt at v2.0.0 say MIT (the TODO said BSD-2-Clause)
MARKERCLUSTER_DIR = "markercluster"
import licences  # noqa: E402  5.24.0 (spec one-contract W7; audit R-05, PAR-10): a CC BY layer was withheld from the page's download
import crs_engine as _crs_engine  # noqa: E402
#                                and shipped in the data package; the one set decides both

OPEN_LICENSES = licences.OPEN
WEB_DATA_MIN_RADIUS_PX = 4.5    # the smallest a data point is drawn on a page, where the MapSpec gives no size
WEB_ASKED_MIN_RADIUS_PX = 0.75  # 5.27.0 (first pass, five maps): a size the MapSpec gives is the size drawn; under this a dot is not on the screen
BUNDLED_MAX_ZOOM = 8            # the bundled background (Natural Earth) holds its shape to about this zoom; past it, it is faded, not a limit
BUNDLED_ZOOM_IN = 4             # with only the bundled background, the page still zooms this far past the zoom that fits the data
OVERZOOM_LEVELS = 2             # past a provider's last zoom the page enlarges its last tiles, up to this many levels (4x), and never asks for tiles that do not exist
LARGE_LAYER_FEATURES = 2000     # above this many line or polygon features, the page carries only those within the map window plus a margin
LARGE_LAYER_VERTICES = 100_000  # 5.20.0: above this many vertices a line or area layer is windowed, cut to the window and simplified too
# 5.20.0: point shapes the page draws as the print does (circle is the default dot). 5.24.0 (audit PAR-20): from the legend's own list
KEY_SHAPE_D = {"triangle": "M0-5L5 4H-5Z", "cross": "M-1.6-5H1.6V-1.6H5V1.6H1.6V5H-1.6V1.6H-5V-1.6H-1.6Z"}      # 5.25.15: the key's own shapes
WEB_SHAPES = tuple(x for x in lg.SHAPES if x != "circle")
SIMPLIFY_DIV = 1500             # large layers are simplified to a tolerance of this fraction of the map's width
WINDOW_PAD = 0.5                # the margin, as a fraction of the map's width and height on each side
DEFAULT_MAX_ZOOM = 16
COORD_DECIMALS = 5
# 5.24.0 (spec one-contract W4; audits PS-02, BLD-05): a page's controls were a table here that data/policy.yaml did not know, so a page
# with no logo, legend, title panel or scale was "deviations 0". The table is policy.yaml's `values.webmap.controls` (logo, legend,
# title_panel and scale are spellings of the standing defaults there, counted and put back like `elements.logo.on`). M14: an opacity
# slider per layer, clustering of large point layers, measure, the time slider and the swipe compare (each only when webmap.time /
# webmap.compare is set), and image export (MapLibre; Leaflet saves through the print view).
CONTROL_DEFAULTS = _policy.table("webmap.controls")
ENGINES = ("auto", "leaflet", "maplibre")
# 5.20.0 (run day 2, items 4 to 6): the checks of a printed sheet that a page does not have: its scale bar (CRS-003), its fixed frame and the
# legend's share of it (CART-009, CART-020, STORY-001, STORY-003), points crowded on paper (CART-011, OUT-012; a page zooms and clusters) and
# the title block over the data (CART-045; a page's title is in its panel). Kept off an HTML build, from its picture and from the page alike.
# 5.24.0 (spec one-contract W5/W6; audit L-16): the two other checks measured in millimetres on the sheet still reached a page (points
# under 1.4 mm, CART-031; ink in square millimetres, CART-035), and build_map kept a second list; this is the one complete list of
# print-only checks, and build_map's STATIC_ONLY is made from it.
PRINT_ONLY = frozenset({"MAP-CART-009", "MAP-CRS-003", "MAP-CART-020", "MAP-STORY-001", "MAP-STORY-003", "MAP-CART-011", "MAP-OUT-012", "MAP-CART-045",
                        "MAP-CART-029", "MAP-CART-039",    # 5.21.5: line weight and length at print scale
                        "MAP-CART-031", "MAP-CART-035"})   # 5.24.0: point size and ink weight at print scale
AUTO_MAPLIBRE_FEATURES = 20_000   # engine auto: above this many features on the page, MapLibre
SEARCH_TILED_MAX = 50_000         # a tiled layer's search index is carried as plain JSON up to this many features
SEARCH_PACKED_MAX = 500_000       # 1.0.0 (TODO M14): above it, packed (texts and positions, gzip) and unpacked by the browser, up to this many
TIME_STEPS = ("auto", "instant", "second", "minute", "hour", "day", "week", "month", "quarter", "year")   # 1.14.0: auto and the steps under a day


WORLD_LON_SPAN = 300.0             # 5.25.7: a page box this wide in longitude is a world page
WORLD_OPEN_LAT = (-58.0, 76.0)     # 5.25.7: the latitudes a world page opens on (no Antarctica, no Arctic swell)
COMPARE_POINTS_UNCLUSTERED = 5000   # 5.25.16: a side of a swipe compare with this many points or fewer is drawn as points, not clusters
PERIOD_POINTS_UNCLUSTERED = 1500   # 5.21.7: a slider period with this many points or fewer is drawn as points, not clusters


def time_start(v, labels) -> int:
    """5.25.1 (run 14 item 40): where the time slider opens. `last` (the whole network, what a growth story ends on), `first` (default), a
    period's label or value (2013), or an index. A value outside the periods opens on the nearest end."""
    n = len(labels or [])
    if n == 0 or v is None or v == "" or v == "first":
        return 0
    if v == "last":
        return n - 1
    sv = str(v)
    for i, lab in enumerate(labels):
        if str(lab) == sv:
            return i
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0
    if x.is_integer() and 0 <= x < n:
        return int(x)
    import re as _re
    starts = [float(m.group()) if (m := _re.match(r"-?\d+(\.\d+)?", str(lab).strip())) else None for lab in labels]
    for i, st in enumerate(starts):
        if st is not None and st >= x:
            return i
    return n - 1 if any(st is not None for st in starts) else 0


def finding(fid: str, sev: str, message: str, detail=None, layer: str | None = None) -> dict:
    d = {"id": fid, "severity": sev, "message": message, "detail": detail}
    if layer:
        d["layer"] = layer
    return d


@dataclass
class WebPage:
    html: str
    findings: list
    report: dict
    stem: str
    plan: object = None
    rendered: object = None
    hosts: list = field(default_factory=list)
    basemaps: list = field(default_factory=list)
    records: list = field(default_factory=list)
    display: dict = field(default_factory=dict)          # its part of the display record (display/record.py)


# ---------------------------------------------------------------------------------------------------------------- configuration
def config_of(spec: dict) -> dict:
    wm = dict(spec.get("webmap") or {})
    controls = _policy.table("webmap.controls") or dict(CONTROL_DEFAULTS)      # read at each build: the file is the value drawn
    controls.update(wm.get("controls") or {})
    fb = {"static_image": True, "error_banners": True} | (wm.get("fallbacks") or {})
    controls["error_banners"] = bool(controls["error_banners"] and fb["error_banners"])
    return {"engine": wm.get("engine", "auto"), "projection": str(wm.get("projection") or "auto").lower(), "theme": wm.get("theme") or spec.get("theme") or _policy.default_of("theme") or "light",
            "delivery": wm.get("delivery") or ["file"],
            "basemaps": wm.get("basemaps"), "controls": controls, "view": wm.get("initial_view") or view_of_centre(wm.get("view")), "fallbacks": fb,
            "search_field": wm.get("search_field"), "confirm_publish": bool(wm.get("confirm_publish")),
            "time": wm.get("time"), "compare": wm.get("compare"), "basemap_file": wm.get("basemap_file") or "embed",
            "asked_controls": dict(wm.get("controls") or {}), "story": wm.get("story"), "panel": wm.get("panel")}


def web_edit(spec: dict) -> None:
    """The in-memory edits the web build makes to the spec before planning: the static fallback has no scale bar (the page has its own, true at
    the centre of the view) and draws the bundled basemap; a 3D page with terrain draws the print relief from the same DEM (webmap_3d)."""
    print_edit(spec)
    els = spec.setdefault("elements", {})
    els["scale_bar"] = {"on": False}
    true_shape_layers(spec)
    import schematic                     # 5.23.0 (map-types spec T8, T9): the schematic's true lines, off; the cube's slabs and lit slice
    import space_time
    schematic.web_edit(spec)
    space_time.web_edit(spec)


def true_shape_layers(spec: dict) -> None:
    """5.21.0 (map-types spec T1): a cartogram's page carries the true shapes too, as an outline layer under it that is off until the reader
    turns it on in the Layers tab (the true-shape / cartogram switch), drawn over it. Skipped when the spec already draws those outlines itself."""
    import copy
    layers = spec.get("layers") or []
    out = []
    for ly in layers:
        ops = [o for o in ly.get("ops") or [] if isinstance(o, dict)]
        if any(str(o.get("op")).lower() == "cartogram" for o in ops) and not any(
                x is not ly and x.get("source") == ly.get("source") and not any(str((o or {}).get("op")).lower() == "cartogram"
                                                                              for o in x.get("ops") or [] if isinstance(o, dict)) for x in layers):
            t = {k: copy.deepcopy(v) for k, v in ly.items() if k in ("source", "join", "provenance")}
            t.update({"id": f"{ly.get('id')}-true-shape", "name": "True shape", "role": "polygons", "visible": False,
                      "ops": [o for o in ops if str(o.get("op")).lower() != "cartogram"],
                      "symbol": {"fill": "none", "stroke": "@brand.neutral.4"}, "legend": {"include": False}})
            if not t["ops"]:
                del t["ops"]
            out += [ly, t]                                   # over it, so the outlines read across the resized areas
            continue
        out.append(ly)
    spec["layers"] = out


def print_edit(spec: dict) -> None:
    """The edits a story chapter's print picture shares with the fallback: the bundled basemap (nothing is fetched) and the 3D page's relief."""
    import webmap_3d as w3
    if (spec.get("basemap") or {}).get("provider") not in (None, "none"):
        spec["basemap"] = dict(spec["basemap"], provider="bundled")
    w3.web_edit(spec)


def fit_zoom(bbox, view_px=(960, 600)) -> int:
    """The Web Mercator zoom at which a lon/lat box fits a typical window (256-pixel tiles, Leaflet's numbering)."""
    lo0, la0, lo1, la1 = (float(v) for v in bbox)
    def my(lat):
        lat = max(min(lat, 85.0511), -85.0511)
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    wx = max((lo1 - lo0) / 360.0, 1e-9)
    wy = max((my(la1) - my(la0)) / (2 * math.pi), 1e-9)
    return max(0, int(math.floor(math.log2(min(view_px[0] / (256 * wx), view_px[1] / (256 * wy))))))


def requested_providers(spec: dict, cfg: dict) -> list[str]:
    if cfg["basemaps"]:
        return list(cfg["basemaps"])
    p = (spec.get("basemap") or {}).get("provider", "bundled")
    return [p]


# ---------------------------------------------------------------------------------------------------------------- data
def round_coords(obj, nd: int = COORD_DECIMALS):
    if isinstance(obj, (list, tuple)):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(v), nd) for v in obj[:2]]
        return [round_coords(o, nd) for o in obj]
    return obj


def finite_wgs84(gdf):
    """`gdf` in lon/lat with every vertex finite. 5.25.16 (run 23, item 69): a world outline drawn in Robinson lies on the projection's own edge
    (180 degrees), and a hair past it there is no way back: PROJ answers infinity, which was written into the page. Such a vertex is read
    again a hair inside the edge; one that still has no place takes its neighbour's."""
    import numpy as np
    import shapely
    import seam
    if gdf.crs is not None and seam.polar_view(gdf.crs):
        gdf_, n_cut = seam.to_lonlat(gdf, "EPSG:4326")      # 5.25.17 (run 24, item 71): the Ross Ice Shelf, edge on both sides of 180, was a ring round the pole
        if n_cut and np.isfinite(shapely.get_coordinates(np.asarray(gdf_.geometry.values, dtype=object))).all():
            return gdf_
    g = gdf.to_crs(4326)
    geoms = np.asarray(g.geometry.values, dtype=object)
    bad = ~np.isfinite(shapely.get_coordinates(geoms)).all(axis=1)
    if not bad.any():
        return g
    from pyproj import Transformer
    xy = shapely.get_coordinates(np.asarray(gdf.geometry.values, dtype=object))
    ll = shapely.get_coordinates(geoms)
    tr = Transformer.from_crs(gdf.crs, 4326, always_xy=True)
    for pull in (1e-9, 1e-7, 1e-5, 1e-3):
        i = np.flatnonzero(bad)
        if not len(i):
            break
        lon, lat = tr.transform(xy[i, 0] * (1 - pull), xy[i, 1] * (1 - pull))
        ok = np.isfinite(lon) & np.isfinite(lat)
        ll[i[ok]] = np.column_stack([lon[ok], lat[ok]])
        bad[i[ok]] = False
    out, at = [], 0
    for geom in geoms:                                      # neighbours only within one feature
        n = shapely_count(geom)
        c, b = ll[at:at + n], bad[at:at + n]
        at += n
        if b.any():
            good = np.flatnonzero(~b)
            if not len(good):
                out.append(None)
                continue
            c = c[good[np.clip(np.searchsorted(good, np.arange(n)), 0, len(good) - 1)]]
        out.append(shapely.set_coordinates(shapely.force_2d(geom), c) if n else geom)
    g = g.set_geometry(gdf.geometry.__class__(out, index=g.index, crs=4326))
    return g


def to_wgs84(gdf):
    g = gdf if gdf.crs is None or gdf.crs.to_epsg() == 4326 else finite_wgs84(gdf)
    if g is not None and g.crs is not None and _crs_engine.pole_encircled(g):
        g = _crs_engine.close_pole_rings(g)                  # 5.25.11 (an): a ring round a pole has no inside on the page's plane
    return g


def shapely_count(g) -> int:
    """5.20.0: a geometry's vertex count (0 for none)."""
    import shapely
    return 0 if g is None else int(shapely.get_num_coordinates(g))


def view_of_centre(view) -> dict:
    """`webmap.view: {center, zoom}`, a story chapter's way of saying where the camera stands, as the opening box: what a map 1,000 by 700
    pixels wide shows at that page zoom."""
    import math
    v = view if isinstance(view, dict) else {}
    c, z = v.get("center"), v.get("zoom")
    if not (isinstance(c, (list, tuple)) and len(c) == 2) or not isinstance(z, (int, float)):
        return {}
    dx = 500 * 360 / (256 * 2 ** float(z))
    dy = 350 * 360 / (256 * 2 ** float(z)) * math.cos(math.radians(float(c[1])))
    return {"mode": "bbox", "bbox": [round(float(c[0]) - dx, 6), round(float(c[1]) - dy, 6), round(float(c[0]) + dx, 6), round(float(c[1]) + dy, 6)]}


def jsonable(v):
    import numpy as np
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if not math.isfinite(float(v)) else (int(v) if float(v).is_integer() and abs(v) < 1e15 else round(float(v), 6))
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def starts_on_purpose(lid: str, starts: int, opens: int, layers) -> bool:
    """A layer whose own zoom_range.min holds it back while another layer covers the zooms from the opening view up to it: hexagons that hand
    over to their points. Nothing is missing from the opening view, so MAP-WEB-047 has nothing to say."""
    def rng(l):
        z = (l.spec or {}).get("zoom_range")
        return z if isinstance(z, dict) else {}
    me = next((l for l in layers if l.id == lid), None)
    if me is None or rng(me).get("min") is None or starts > float(rng(me)["min"]) + 1:
        return False
    return any(l.id != lid and l.role not in ("context", "labels", "hillshade", "contour") and rng(l).get("max") is not None
               and float(rng(l).get("min") or 0) <= opens and float(rng(l)["max"]) + 1 >= float(rng(me)["min"]) for l in layers)


def popup_fields(l, label_field: str | None) -> dict:
    given_ = l.spec.get("popup")
    if given_ is False or l.spec.get("popup_fields") == [] or (isinstance(given_, dict) and given_.get("fields") == [] and not given_.get("title")):
        return {"fields": [], "title": None, "labels": {}, "classRow": False}       # the author said none; the click goes to what is under it
    pop = dict(given_) if isinstance(given_, dict) else {}
    listed = [c for c in pop.get("fields") or [] if isinstance(c, dict) and c.get("field")]
    if listed:                                       # the schema's {field, label} form, read as a field and its label
        pop["labels"] = {**{c["field"]: c["label"] for c in listed if c.get("label")}, **(pop.get("labels") if isinstance(pop.get("labels"), dict) else {})}
        pop["fields"] = [c["field"] if isinstance(c, dict) else c for c in pop["fields"] if not isinstance(c, dict) or c.get("field")]
    cols = [c for c in l.gdf.columns if c != l.gdf.geometry.name]
    # 5.25.11 (run 17, issue q): the layer's popup_fields (the schema's flat spelling) was read nowhere; popup.fields wins when both are given
    fields = [c for c in (pop.get("fields") or l.spec.get("popup_fields") or []) if c in cols]
    if not fields:
        pref = [label_field, _name_col(cols), l.value_field] + [c for c in ("NAME", "name", "NAMELSAD", "STUSPS", "GEOID") if c in cols]
        fields = []
        for c in pref:
            if c and c in cols and c not in fields:
                fields.append(c)
        fields = fields[:6]
    title = pop.get("title") if pop.get("title") in cols else (label_field if label_field in cols else _name_col(cols))
    # 5.27.0 (first pass, two maps): a heading in words ('Voting precinct', or 'Precinct {number}') is the heading; it was dropped without a word,
    # since only a column's name was read
    heading = str(pop["title"]) if pop.get("title") and pop["title"] not in cols else None
    inside = [c for c in re.findall(r"\{([^{}]+)\}", heading or "") if c in cols]
    # 5.20.0 (run day 1, items 1 and 3): each field is shown under a label, not its raw name ("Desig Eng", "Iucn Cat", "Whs Id"): popup.labels
    # first, then the library entry's column_labels, then the name read out (desig_eng: Designation (English)); the class row is left out when
    # the field it classes is already listed (it said the same thing twice)
    given = pop.get("labels") if isinstance(pop.get("labels"), dict) else {}
    lib = column_labels_of(l)
    labels = {c: str(given.get(c) or lib.get(c) or field_label(c)) for c in fields}
    cl = l.spec.get("classification") or {}
    cf = cl.get("field") or l.value_field
    # 5.25.17 (run 24, item 72): a map of reports per 1,000 square miles opened a county on its reports and its area, and never on the number that
    # colours it; the divided value, a column no author can name, comes first, under the key's own title
    if (cl.get("normalize") or cl.get("denominator") or cl.get("per")) and l.value_field in cols and l.value_field not in fields and l.value_field != title:
        fields = [l.value_field, *fields]
        labels[l.value_field] = str(given.get(l.value_field) or l.title)
        cf = l.value_field
    out = {"fields": fields, "title": title, "labels": labels, "classRow": not (cf and cf in fields)}
    if heading:
        out.update({"heading": heading, "title": None, "parts": inside})
    big = [c for c in fields if _counts(l.gdf[c])]
    return {**out, "numbers": big} if big else out


def _counts(col) -> bool:
    """A numeric column with values that are no year: 1290 in it is 1,290, not the year 1290 (5.25.17)."""
    import pandas as pd
    if not pd.api.types.is_numeric_dtype(col) or pd.api.types.is_bool_dtype(col):
        return False
    v = col.dropna()
    return bool(len(v)) and bool(((v < 1000) | (v > 2100)).any())


# 5.21.5 (run day 6, item 16): a feature's name in the columns publishers use (OS Open Greenspace's distinctive_name_1 left Holyrood Park unnamed)
NAME_COLS = ("NAME", "name", "Name", "NAMELSAD", "name_en", "NAME_EN", "name:en", "distinctive_name_1", "distinctive_name", "NAME_1", "name_1",
             "nom", "nombre", "shapeName", "site_name", "SITE_NAME", "title", "label")


COLUMN_LABELS = {"distinctive_name_1": "Name", "distinctive_name": "Name", "name_1": "Name", "shapename": "Name", "name_en": "Name (English)",
                 "namelsad": "Name", "site_name": "Name", "nom": "Nom", "nombre": "Nombre"}


def _name_col(cols) -> str | None:
    return next((c for c in NAME_COLS if c in cols), None)


FIELD_WORDS = {"stusps": "State", "statefp": "State FIPS", "countyfp": "County FIPS", "namelsad": "Name", "aland": "Land area (m²)",
               "awater": "Water area (m²)", "m2": "(m²)", "mi2": "(mi²)", "mw": "MW", "kv": "kV", "ele": "elevation", "id": "ID", "iucn": "IUCN", "iso": "ISO", "iso2": "ISO2", "iso3": "ISO3", "whs": "WHS", "gis": "GIS", "fips": "FIPS", "geoid": "GEOID",
               "url": "URL", "osm": "OSM", "un": "UN", "unesco": "UNESCO", "fcc": "FCC", "bead": "BEAD", "acs": "ACS", "pop": "population",
               "desig": "designation", "cat": "category", "yr": "year", "num": "number", "cnt": "count", "pct": "percent", "eng": "(English)",
               "en": "(English)", "rep": "reported", "gov": "governance", "mang": "management", "auth": "authority", "elev": "elevation",
               "addr": "address", "lat": "latitude", "lon": "longitude", "lng": "longitude", "dist": "distance", "km2": "km²", "sqkm": "km²"}


def field_label(col: str) -> str:
    """5.20.0: a column name read out for a popup: words split at _ and -, common abbreviations spelled out, the first letter capitalised."""
    c = str(col)
    if c.lower() in COLUMN_LABELS:                     # 5.21.5: whole column names publishers use for a name or a code
        return COLUMN_LABELS[c.lower()]
    upper = c.isupper()
    words = []
    for w in re.split(r"[_\-\s]+", c):
        if not w:
            continue
        lw = w.lower()
        words.append(FIELD_WORDS.get(lw) or (lw if upper else w))
    s = " ".join(words) or c
    return s[:1].upper() + s[1:]


def column_labels_of(l) -> dict:
    """5.20.0: the column labels of a layer's library entry (`column_labels`), from the layer's own entry or its provenance.library_ref."""
    e = getattr(l, "entry", None) or None
    if not e:
        ref = (l.spec.get("provenance") or {}).get("library_ref") or ((l.spec.get("source") or {}).get("id") if (l.spec.get("source") or {}).get("type") == "ref" else None)
        if ref:
            try:
                e = mp.library_entry(str(ref))
            except Exception:  # noqa: BLE001 - an entry this library does not hold has no labels
                e = None
    cl = (e or {}).get("column_labels") or ((e or {}).get("delivery") or {}).get("column_labels") or {}
    return {str(k): str(v) for k, v in cl.items()} if isinstance(cl, dict) else {}


def _one_family(g, kind: str):
    """5.25.12 (run 19, item 55): a shape cut to the page's window can come back a GeometryCollection (polygon parts with a stray line
    where it touches the box), which has no coordinates and stopped the build with KeyError; the parts of the layer's own family are kept."""
    if g is None or getattr(g, "geom_type", "") != "GeometryCollection":
        return g
    from shapely.geometry import MultiLineString, MultiPoint, MultiPolygon
    want = {"polygon": ("Polygon", "MultiPolygon"), "line": ("LineString", "MultiLineString"), "point": ("Point", "MultiPoint")}.get(kind)
    parts = [p for q in g.geoms for p in getattr(q, "geoms", [q]) if want is None or q.geom_type in want]
    if not parts:
        return MultiPolygon() if kind == "polygon" else MultiLineString() if kind == "line" else MultiPoint()
    t = parts[0].geom_type
    return (MultiPolygon if t == "Polygon" else MultiLineString if t == "LineString" else MultiPoint)([p for p in parts if p.geom_type == t])


def layer_collection(plan, l, label_field: str | None, px: dict, time_field: str | None = None, extra: dict | None = None,
                     extra_fields: list | None = None) -> tuple[dict, dict]:
    """(GeoJSON FeatureCollection in lon/lat with only the fields the page uses, popup definition). A time field's value travels as `_tv`
    (turned into the period number `_t` by time_periods); a contour carries `_i` (1 on an index line) and `_e` (its elevation as text).
    `extra` is {property: one value per row} (3D heights `_h`, `_b`); `extra_fields` are more columns to keep (the KPI panel's, M15)."""
    import numpy as np
    from shapely.geometry import mapping
    gdf = to_wgs84(l.gdf)
    # 5.25.11 (run 17, item 50 issue an): an area round a pole is filled from its plane polygon (to_wgs84); its outline is its own rings, so
    # the page draws no line along 180 degrees or up to the pole. Each such feature carries `_pc`; its rings follow as a line feature `_pe`
    pole_edges = None
    if l.kind == "polygon" and l.gdf is not None and l.gdf.crs is not None:
        raw = l.gdf if l.gdf.crs.to_epsg() == 4326 else finite_wgs84(l.gdf)
        if _crs_engine.pole_encircled(raw):
            pole_edges = [_crs_engine.pole_ring_lines(g) for g in raw.geometry.values]
        else:
            seams = [_crs_engine.seam_ring_lines(g) for g in gdf.geometry.values]
            pole_edges = seams if any(x is not None for x in seams) else None
    pop = popup_fields(l, label_field)
    keep = list(dict.fromkeys(pop["fields"] + ([pop["title"]] if pop["title"] else []) + pop.get("parts", []) + ([l.value_field] if l.value_field else [])
                              + ([label_field] if label_field else []) + [c for c in (extra_fields or []) if c in gdf.columns]))
    tvals = gdf[time_field].tolist() if time_field and time_field in gdf.columns else None
    contour = l.role == "contour" and "elevation" in gdf.columns
    rot_f = (l.symbol or {}).get("rotate_field") if l.kind == "point" else None
    rots = None
    if rot_f and rot_f in gdf.columns:                  # 1.14.0: a heading per point, as the print map draws it
        import pandas as pd
        rots = pd.to_numeric(gdf[rot_f], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    if contour:
        c_idx = gdf["index"].to_numpy(dtype=bool) if "index" in gdf.columns else np.zeros(len(gdf), bool)
        c_elev = gdf["elevation"].to_numpy(dtype=float)
    assigned = np.asarray(l.cls.assigned) if l.cls is not None else None
    vals = None
    vmax = 1.0
    if l.role == "proportional":
        vals = gdf[l.value_field].to_numpy(dtype="float64", na_value=np.nan)
        ok = np.isfinite(vals) & (vals > 0)
        # 5.24.0 (audit PAR-04): the largest value of the layer's scale as print sizes it (symbol.scale_with shares one scale), from layer_style
        vmax = float(px["vmax"]) if px.get("vmax") else (float(np.nanmax(vals[ok])) if ok.any() else 1.0)
    # 5.24.0 (spec one-contract W6; audit PAR-06): a classed area layer's No data recedes on print (map_emphasis.NODATA_OPACITY) and was
    # drawn at full strength on the page while the page's own key showed it at half; each no-data feature carries its strength as `_o`
    nd_op = float(getattr(l, "nodata_opacity", 1.0) or 1.0) if l.kind == "polygon" else 1.0
    # 5.24.0 (audit PAR-22): a context road's popup showed the file's raw route number ("10") where print names it "Highway 10"
    road_cols = []
    if l.role == "context" and getattr(l, "context_kind", None) == "roads":
        import context_names
        road_cols = [c for c in context_names.NAME_COLS if c in gdf.columns]
    feats = []
    cols = {c: gdf[c].tolist() for c in keep if c in gdf.columns}
    shown = set(pop["fields"]) - {time_field, label_field} - set(extra_fields or [])      # 5.21.4: the popup's fields, rounded for reading
    hl = np.asarray(l.highlight, dtype=bool) if getattr(l, "highlight", None) is not None and len(l.highlight) == len(gdf) else None
    hl_dim = bool((getattr(l, "highlight_rest", None) or {}).get("dim", True)) and not (getattr(l, "highlight_rest", None) or {}).get("keep")
    # 2.0.0: the story chapters this feature stands out in, as ",0,2," (a text the page's filters can search, in a GeoJSON layer and a tiled one)
    chl = {int(k): np.asarray(m, dtype=bool) for k, m in (getattr(l, "chapter_hl", None) or {}).items() if len(m) == len(gdf)}
    if hl is not None:                       # 0.23.0: the print's highlight on the page: the rest dimmed and faded, the subset larger
        import map_look
        base_c = l.stroke if l.kind == "line" else l.fill
    geoms = list(gdf.geometry)
    window = None
    # 5.20.0 (run day 1, item 2): a few large shapes are as heavy as many small ones (INEGI's 32 states of Mexico at full detail made a 26 MB
    # page under a Mexico City map), so a line or area layer is also windowed, clipped and simplified when its vertices pass LARGE_LAYER_VERTICES
    heavy = l.kind != "point" and len(geoms) and int(sum(shapely_count(g) for g in geoms)) > LARGE_LAYER_VERTICES
    if len(geoms) > LARGE_LAYER_FEATURES or heavy:      # a layer far bigger than the map (a national road or tower file under a state map) would bloat the page
        w = mp._wgs84_extent(plan)
        pw, ph = (w[2] - w[0]) * WINDOW_PAD, (w[3] - w[1]) * WINDOW_PAD
        window = (w[0] - pw, w[1] - ph, w[2] + pw, w[3] + ph)
        tol = (w[2] - w[0]) / SIMPLIFY_DIV
    clipped = 0
    if window is not None and l.kind != "point":            # cut to the window and simplified together, so shared borders stay shared
        kind_parts = _areas if l.kind == "polygon" else _lines
        was = sum(1 for g in geoms if g is not None and not g.is_empty)
        geoms, clipped = page_shapes.for_page(geoms, window, tol, l.kind == "polygon", LARGE_LAYER_VERTICES // 2, kind_parts)
        gone = was - sum(1 for g in geoms if g is not None)
    # 5.20.0 (run day 2, items 4 and 6): graduated line widths and point shapes travel with each feature (`_w` in CSS pixels, `_s` a shape name)
    widths = (l.symbol or {}).get("_widths") if l.kind == "line" else None
    class_mm = (l.symbol or {}).get("_class_sizes_mm") if l.kind == "point" and getattr(l, "cls", None) is not None else None
    shapes = None
    if l.kind == "point":
        one = str((l.symbol or {}).get("shape") or "circle").lower()
        shapes = list(getattr(l, "class_shapes", None) or []) or (one if one in WEB_SHAPES else None)
    skipped = 0 if window is None or l.kind == "point" else gone
    for i, g in enumerate(geoms):
        if g is None or g.is_empty:
            continue
        if window is not None and l.kind == "point":         # points are windowed, never simplified: a site is where it is
            b = g.bounds
            if b[2] < window[0] or b[0] > window[2] or b[3] < window[1] or b[1] > window[3]:
                skipped += 1
                continue
        props = {c: (popup_number(cols[c][i]) if c in shown else jsonable(cols[c][i])) for c in cols}
        for c in road_cols:
            if c in props:
                props[c] = context_names._name({c: cols[c][i]}, [c]) or props[c]
        if l.cls is not None and assigned is not None and i < len(assigned):
            ci = int(assigned[i])
            if ci >= 0 and ci == getattr(l, "empty_class", None) and getattr(l, "empty_mode", "fill") == "none":
                continue                                    # 5.24.3 (run day 12, i035.74): the empty class drawn as nothing, as on print
            props["_c"] = (getattr(l, "nodata_fill", None) or plan.tokens["no_data"]) if ci < 0 else l.colors[ci]
            if ci >= 0 and ci == getattr(l, "empty_class", None) and getattr(l, "empty_mode", "fill") == "outline":
                # 5.24.3 (run day 12, i035.74): the zero class of a complete grid is an outline swatch named None in the key; on the page it
                # was the ramp's palest tint, white specks that read as texture. It is the print map's frame-colour tint over the land
                import colorlib as _cl
                props["_c"] = _cl.mix(plan.tokens["land"], plan.tokens["frame"], WEB_EMPTY_TINT)
            props["_k"] = lg.NO_DATA_LABEL if ci < 0 else l.cls.labels[ci]       # 5.24.0 (audit PAR-22): the key's own words ("no data" here)
            if ci < 0 and nd_op < 1:
                props["_o"] = round(nd_op, 3)
            if widths and 0 <= ci < len(widths):
                props["_w"] = round(max(0.5, float(widths[ci]) * PX_PER_MM), 2)
            elif widths:
                props["_w"] = round(max(0.5, float(min(widths)) * PX_PER_MM), 2)
            if isinstance(shapes, list) and 0 <= ci < len(shapes) and str(shapes[ci]).lower() in WEB_SHAPES:
                props["_s"] = str(shapes[ci]).lower()
        if isinstance(shapes, str):
            props["_s"] = shapes
        # 5.24.0 (spec one-contract W6; audit PAR-03): this sat inside the point-shape test above since the 5.20.0 shape edit, and a smooth
        # surface is an area layer, so it never ran and the page drew 5 class colours under a 30-step ramp key; each area takes its own step
        sm = getattr(l, "smooth", None)
        if sm is not None and len(sm["fine"]) == len(gdf):              # 2.3.0: a smooth surface's step of the ramp, as in print
            props["_c"] = sm["colors"][int(sm["fine"][i])]
        if vals is not None:
            v = vals[i]
            if not (v == v) or v <= 0:
                continue
            props["_r"] = round(max(px["min_r"], px["max_r"] * (v / vmax) ** 0.5), 2)        # radius ~ sqrt(value): area is proportional (MAP-CART-010)
        elif class_mm:                                   # 5.27.0 (first pass 23-20): points sized by class, as the print draws them
            ci_ = int(np.asarray(l.cls.assigned)[i])
            props["_r"] = round(max(WEB_ASKED_MIN_RADIUS_PX, (min(class_mm) if ci_ < 0 else class_mm[ci_]) * PX_PER_MM / 2), 2)
        if tvals is not None:
            props["_tv"] = tvals[i]
        if rots is not None and np.isfinite(rots[i]):
            props["_rot"] = round(float(rots[i]) % 360.0, 1)          # compass degrees clockwise from north (Web Mercator keeps north up)
        if contour:
            props["_i"] = int(bool(c_idx[i]))
            props["_e"] = f"{c_elev[i]:,.0f}"
        for k, vs in (extra or {}).items():
            props[k] = vs[i]
        if chl:
            props["_hc"] = "," + ",".join(str(k) for k, m in sorted(chl.items()) if m[i]) + ","
            if hl is None:
                props["_hl"] = 1                 # no highlight of the map's own: every feature at full strength until a chapter says otherwise
        if hl is not None:
            props["_hl"] = int(hl[i])
            # 5.25.11 (run 18, item 53 issues 5 and 10): `rest: fade` fades the rest and keeps its class colours, as the print does; the
            # page desaturated them too, and five greyed classes of towers could not be told apart on the 3D page
            if not hl[i] and (getattr(l, "highlight_rest", None) or {}).get("neutral"):
                # 5.25.13 (run 20, issue 60-23): rest: neutral drew the other realms in their category colours on the page (teal Rome) while
                # the print and the key had them in the brand's greys
                props["_c"] = mp.neutral_rest_color(plan.tokens, max(int(np.asarray(l.cls.assigned)[i]), 0) if getattr(l, "cls", None) is not None else 0)
            elif not hl[i] and hl_dim:
                c0 = props.get("_c") or base_c
                if isinstance(c0, str) and c0.startswith("#"):
                    props["_c"] = map_look.dim(c0)
        if pole_edges is not None and i < len(pole_edges) and pole_edges[i] is not None:
            props["_pc"] = 1
            me = mapping(pole_edges[i])
            feats.append({"type": "Feature", "properties": {**props, "_pe": 1, "_pc": 0},
                          "geometry": {"type": me["type"], "coordinates": round_coords(me["coordinates"])}})
        m = mapping(page_shapes.largest_first(_one_family(g, l.kind)))
        if not m.get("coordinates"):
            continue
        feats.append({"type": "Feature", "properties": props, "geometry": {"type": m["type"], "coordinates": round_coords(m["coordinates"])}})
    if window is not None and skipped:
        plan.notes.append(f"layer '{l.id}': the page carries the {len(feats):,} of {len(geoms):,} features near the map window"
                          + ("" if l.kind == "point" else ", simplified") + "; the rest lie far outside it")
    elif window is not None and l.kind != "point":
        plan.notes.append(f"layer '{l.id}': its {len(geoms):,} features are drawn simplified for the page"
                          + (f", {clipped:,} of them cut to the map window" if clipped else ""))
    if hl is not None:
        feats.sort(key=lambda f: f["properties"].get("_hl", 1))         # the rest first, so the highlighted features are drawn over it
    return {"type": "FeatureCollection", "features": feats}, pop


NAMES_MAX_FEATURES = 900        # the page carries at most this many place, water and admin names (the highest tiers first)
NAMES_ID = "gm-names"
WEB_EMPTY_TINT = 0.22          # 5.24.3 (i035.74): the empty class of a cells grid on a page, a share of the frame colour over the land
ADMIN_NAME_ZOOM = (4, 8)        # state and province names are shown between these zooms


SAME_NAME_DEG = 0.12            # a place name is left out of the page when a data label this close (in degrees) says the same name (1.14.0)


def data_label_points(plan) -> list:
    """(name key, lon, lat) of every feature the MapSpec's labels name, so the page's place names leave out a name the data already says."""
    return [(k, p.x, p.y) for k, p, _g in _data_label_places(plan)]


def _data_label_places(plan) -> list:
    """(name key, a point of the feature, its shape when it is an area)."""
    import map_render as mr
    out = []
    for lb in plan.spec.get("labels") or []:
        l = next((x for x in plan.layers if x.id == lb.get("layer")), None)
        fld = lb.get("field")
        if l is None or not fld or fld not in l.gdf.columns or not len(l.gdf):
            continue
        g = to_wgs84(l.gdf)
        pts = g.geometry.representative_point()
        for v, p, shp in zip(g[fld].tolist(), pts, g.geometry):
            if v is not None and v == v and p is not None and not p.is_empty:
                out.append((mr.name_key(v), p, shp if shp.geom_type in ("Polygon", "MultiPolygon") else None))
    return out


def _said_by_data(places: list, name: str, x: float, y: float) -> bool:
    """A data label close by, or of the area the place lies in, already says this name."""
    import map_render as mr
    import shapely
    key = mr.name_key(name)
    near = any(mr.says_place(k, key) and abs(p.x - x) < SAME_NAME_DEG and abs(p.y - y) < SAME_NAME_DEG for k, p, _g in places)
    return near or named_by_its_area(places, key, shapely.Point(x, y))


def named_by_its_area(places: list, key: str, pt) -> bool:
    """5.25.15 (run 22, item 66): a town inside a labelled area of its own name is said by that label. Mesa's dot lay further than
    SAME_NAME_DEG from the point of the Mesa district, so the page read Mesa twice."""
    import map_render as mr
    return any(shp is not None and mr.says_place(k, key) and shp.intersects(pt) for k, _p, shp in places)


def _hood_names(plan, win, fit: int, max_zoom: int, feats: list, feat) -> dict:
    """5.25.14 (run 21, item 61): the neighbourhood names the print draws (names.neighbourhoods, kept by hoods.py for the window) on a local
    page too: the districts from the opening zoom, the smaller neighbourhoods from the next. A Lusaka page named only LUSAKA,
    so its dense compounds could not be told apart. -> stats."""
    want = (plan.spec.get("names") or {}).get("neighbourhoods", "auto")
    if want is False or str(want).lower() in ("off", "false", "none"):
        return {}
    try:
        import hoods
        # 5.25.14 (run 21, item 61): the page's padded name window is wider than the print's, so the file kept for the print map's window
        # was never found and the page named no neighbourhood; the print's own window is tried next (the names are cut to the page below)
        kept = hoods.find(win) or hoods.find(mp._wgs84_extent(plan))
    except Exception:  # noqa: BLE001
        kept = None
    if kept is None:
        return {"hoods_note": "no neighbourhood names are kept for this window (ground_detail.py prepare --spec reads them)"}
    import geopandas as gpd
    import map_render as mr_
    g = gpd.read_parquet(kept)
    g = g[g["subtype"].isin(("macrohood", "neighborhood"))]
    have = {mr_.name_key(f["properties"]["name"]) for f in feats if f["properties"]["kind"] == "place"}
    n = 0
    for nm, sub, pt in zip(g["name"], g["subtype"], g.geometry):
        if pt is None or pt.is_empty or not (win[0] <= pt.x <= win[2] and win[1] <= pt.y <= win[3]):
            continue
        if mr_.name_key(str(nm)) in have:
            continue                                   # a town of the same name is already said
        mz = min(max_zoom, fit + (0 if sub == "macrohood" else 1))     # the print names both at its scale; the opening view names the districts
        feats.append(feat(pt.x, pt.y, str(nm), "hood", mz, 10.0 if sub == "macrohood" else 1.0, "hood"))
        n += 1
    return {"hoods": n, **({"hoods_entry": mp.library_entry(hoods.ENTRY)} if n else {})}


def given_name_features(plan) -> list[dict]:
    """5.25.17 (run 24, item 70): `names.add`, the names the person gave, on the page as on the print (map_render.given_names): at every zoom, ahead of
    every other name, on a historical map too; a water name in the water ink, an area's in spaced capitals with no dot."""
    import map_render as mr
    out = []
    for i, g in enumerate((plan.spec.get("names") or {}).get("add") or []):
        if not isinstance(g, dict) or not str(g.get("text") or "").strip():
            continue
        kind = mr.given_kind(g)
        # 5.27.0 (first pass 38-19, 4-41): a town or a city stands with its dot, in the type of the map's own; an area's name is written as given
        tier, sort = {"water": ("water", "river"), "area": ("hood", "hood"), "place": ("hood", "hood")}.get(kind) or (kind, "place")
        out.append({"type": "Feature", "properties": {"name": str(g["text"]).strip(), "tier": tier, "min_zoom": 0.0, "prio": 1e7 - i, "kind": sort,
                                                      **({"asis": 1} if sort == "hood" else {})},
                    "geometry": {"type": "Point", "coordinates": [round(float(v), COORD_DECIMALS) for v in g["at"]]}})
    return out


def seas_named(plan, bbox, cfg: dict) -> list[tuple]:
    """5.27.0 (first pass 26-24): the seas, gulfs, bays and straits of the page's window, [(lon, lat, name, scalerank)], by the rule the print
    has (names.marine true or asked for, a subject at sea, else only a sea the MapSpec's own words name); names.marine was read by the print
    alone. A sea is named at its own label point, or in its widest open water when that point lies off the window and the sea fills much of it."""
    import re as _re

    import geopandas as gpd
    import map_render as mr
    import shapely
    mar = cfg.get("marine", "auto")
    if mar is False:
        return []
    every = mar is True or mr.seas_asked(plan) or mr.subject_at_sea(plan)
    folder = gc.plugin_root() / "assets" / "basemaps"
    try:
        areas = gpd.read_parquet(folder / "ne_10m_marine_areas.parquet")
        spots = gpd.read_parquet(folder / mr.GEOGRAPHY_LABELS)
    except Exception:  # noqa: BLE001 - the bundled files are missing: no sea names, as before
        return []
    spots = {str(n): p for n, k, p in zip(spots["name"], spots["kind"], spots.geometry, strict=True) if k == "marine"}
    box, said, out = shapely.box(*bbox), "" if every else mp.spec_texts(plan.spec), []
    for nm, rank, g in zip(areas["name"].astype(str), areas["scalerank"], areas.geometry, strict=True):
        if nm in {o[2] for o in out} or not g.intersects(box) or not (every or _re.search(r"(?<![A-Za-z])" + _re.escape(nm) + r"(?![A-Za-z])", said)):
            continue
        p = spots.get(nm)
        if p is None or not box.contains(p):
            part = shapely.make_valid(g).intersection(box)
            if part.is_empty or part.area < (mr.OPEN_SEA_SHARE * box.area if every else 0):
                continue
            big = max(shapely.get_parts(part), key=lambda q: q.area)
            p = shapely.Point(shapely.maximum_inscribed_circle(big, tolerance=max(big.area ** 0.5 / 50, 1e-6)).coords[0]) if big.area else big.representative_point()
        out.append((float(p.x), float(p.y), nm, float(rank)))
    return out


def names_collection(plan, bbox, fit: int, max_zoom: int) -> tuple[dict, dict]:
    """The place, water and admin names a page may show, as GeoJSON points in lon/lat (the same selection as the print map at the page's
    first zoom, extended to what its deepest zoom can carry). Each feature carries `tier`, `min_zoom` (Natural Earth's own, so zooming in
    reveals the next tier), `max_zoom` for admin names, `prio` for the page's collision pass and `kind`. Returns (collection, stats)."""
    from shapely.geometry import box as sbox
    cfg = mp.names_config(plan.spec)
    import geo_locale as _gl
    cfg["_home"] = _gl.plan_country(plan)        # 5.22.0: the page's own country, for names.language auto (one script beside Latin)
    stats = {"on": cfg["on"], "places": 0, "water": 0, "admin": 0}
    import map_render as _mr
    past = cfg["on"] and _mr.historical_map(plan) and not ((plan.spec.get("names") or {}).get("modern") is True)
    if past and _mr.seas_asked(plan):                 # 5.27.0 (first pass 26-24): as on the print, the seas asked for and no other modern name
        cfg.update(places="none", admin=False, water=True, marine=True, _seas_only=True)
        plan.notes.append("names: a historical map names its places from its own data; of today's names only the seas asked for are on the page")
    elif past:
        # 5.25.13 (run 20, issue 60-22): the Silk Road page of 100 CE named Tehran, Kuwait City and Baghdad; the print had left today's names
        # off a historical map since 5.24.2 (the owner's decision), the page had not
        plan.notes.append("names: a historical map names its places from its own data; today's place names are left off the page "
                          "(names: {modern: true} adds them for reference)")
        stats.update(on=False, why="a historical map: modern names only on request")
        return {"type": "FeatureCollection", "features": []}, stats
    if not cfg["on"]:
        return {"type": "FeatureCollection", "features": []}, stats
    lat = (bbox[1] + bbox[3]) / 2
    den_first = mp.denominator_for_zoom(fit, lat)
    den_deep = mp.denominator_for_zoom(max_zoom, lat)
    tier_first, tier_deep = mp.scale_tier(den_first), mp.scale_tier(den_deep)
    stats["tier"] = tier_first["tier"]
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    win = (max(-180.0, bbox[0] - w * WINDOW_PAD), max(-85.0, bbox[1] - h * WINDOW_PAD), min(180.0, bbox[2] + w * WINDOW_PAD), min(85.0, bbox[3] + h * WINDOW_PAD))
    wbox = sbox(*win)
    feats: list[dict] = []

    def load(key):
        try:
            gdf, _e = mp.load_ref_layer(mp.NAMES_REFS[key])
        except mp.PlanError:
            return None
        import map_render as _mr
        g = to_wgs84(_mr.moved_places(gdf) if key == "places" else gdf)
        g = g[g.geometry.intersects(wbox)]
        #                # 5.22.0 (run day 8, item 24): Natural Earth's wrong names are corrected on pages too
        if "name" in g.columns and _mr.NAME_FIXES.get(key):
            g = g.assign(name=g["name"].replace(_mr.NAME_FIXES[key]))
        return g

    def feat(x, y, name, tier, min_zoom, prio, kind, max_zoom_=None):
        p = {"name": name, "tier": tier, "min_zoom": round(float(min_zoom), 1), "prio": round(float(prio), 1), "kind": kind}
        if max_zoom_ is not None:
            p["max_zoom"] = max_zoom_
        return {"type": "Feature", "properties": p, "geometry": {"type": "Point", "coordinates": [round(float(x), COORD_DECIMALS), round(float(y), COORD_DECIMALS)]}}

    import map_render as mr
    own = mr.own_countries(plan)                  # 5.25.12 (run 19, 55-31, 55-32): the page's own countries, as on the print map
    own_tok = mr.OWN_COUNTRIES.set(own)
    own_map = bool(own and own[1] and len(own[0]) <= mr.FOREIGN_FEW_COUNTRIES)
    if own_map and tier_first["tier"] in ("world", "continental"):
        cfg["_foreign_strict"] = True                # the page opens wide: a neighbour's places are its great cities only, at every zoom
    try:
        col, stats = _names_collection(plan, bbox, fit, max_zoom, cfg, stats, tier_first, tier_deep, win, wbox, load, feat, feats, mr, own, own_map)
        if cfg.get("exclude"):                       # 5.25.17 (run 24, item 70): a town left out by name came back from GeoNames; every kind is asked
            col["features"] = [f for f in col["features"] if not mp.name_excluded(f["properties"]["name"], cfg["exclude"])]
        return col, stats
    finally:
        mr.OWN_COUNTRIES.reset(own_tok)


def _names_collection(plan, bbox, fit, max_zoom, cfg, stats, tier_first, tier_deep, win, wbox, load, feat, feats, mr, own, own_map):
    import shapely
    from shapely.geometry import box as sbox
    places = load("places") if cfg["places"] != "none" else None
    if places is not None and len(places):
        sel = mr.select_places(places, cfg, tier_deep)
        # 1.5.0 (R3-SCRIPT): the same name choice as the print map. 1.9.0: the page's label glyphs are Inter's Latin, Greek and Cyrillic
        # ranges; a name in another script is given in English there and said (MAP-LOC-003)
        import webmap_maplibre as wml
        try:
            web_names, _alt, _left = mp.choose_place_names(sel, cfg) if len(sel) else ([], [], set())
        except Exception:  # noqa: BLE001 - the plain names
            web_names = list(sel["name"].astype(str))
        said_at = _data_label_places(plan)
        for i in range(len(sel)):
            g = sel.geometry.iloc[i]
            tr = str(sel["_tier"].iloc[i])
            mz = float(sel["min_zoom"].iloc[i]) if "min_zoom" in sel.columns and sel["min_zoom"].iloc[i] == sel["min_zoom"].iloc[i] else 6.0
            if tr == "capital":
                mz = min(mz, 3.0)
            nm = str(web_names[i])
            # 1.9.0: Greek and Cyrillic names are drawn as they are (the page's glyphs cover them now); a name with a character the
            # glyph files do not hold still falls back to English
            if not wml.glyphs_cover(nm):
                from fontTools import unicodedata as ud_
                stats.setdefault("script_fallback", set()).update({ud_.script(ch) for ch in nm} - {"Zyyy", "Zinh", "Zzzz", "Latn"})
                nm = str(sel["name"].iloc[i])
            if not nm.isascii():                             # which Inter range files the page carries beside Latin
                from fontTools import unicodedata as ud2_
                plan.web_name_scripts = set(getattr(plan, "web_name_scripts", ())) | ({ud2_.script(ch) for ch in nm} & set(INTER_SCRIPT_FACES))
            if _said_by_data(said_at, nm, g.x, g.y):
                stats["same_as_label"] = stats.get("same_as_label", 0) + 1       # 1.14.0: a data label already says it
                continue
            feats.append(feat(g.x, g.y, nm, tr, mz, sel["_prio"].iloc[i], "place"))
            stats["places"] += 1
    if cfg["places"] != "none" and (bbox[2] - bbox[0]) <= LOCAL_TOWNS_MAX_DEG:
        # 5.20.0 (run day 2, item 4): a local page names its towns as it is zoomed (Chamonix and Courmayeur under the Mont Blanc massif; Natural
        # Earth's places stop at the larger towns): GeoNames' towns in the window, when its file is here, each from a zoom by its population
        have = {mr.name_key(f["properties"]["name"]) for f in feats if f["properties"]["kind"] == "place"}
        towns, tentry, why = local_towns(win, have)
        said_at = _data_label_places(plan)                # 5.25.15 (run 22, item 66): GeoNames' towns too leave out a name the data says
        n_t = len(towns)
        towns = [w_ for w_ in towns if not _said_by_data(said_at, w_[2], w_[0], w_[1])]
        if n_t > len(towns):
            stats["same_as_label"] = stats.get("same_as_label", 0) + n_t - len(towns)
        for x, y, nm, pop in towns:
            mz = min(max_zoom, fit + (0 if pop >= 100_000 else 1 if pop >= 20_000 else 2 if pop >= 5_000 else 3))
            feats.append(feat(x, y, nm, "town" if pop >= 10_000 else "village", mz, min(pop, 5e5) / 10.0, "place"))
        if towns:
            stats["places"] += len(towns)
            stats["towns"] = len(towns)
            stats["towns_entry"] = tentry
        elif why:
            stats["towns_note"] = why
    if cfg["places"] != "none" and (bbox[2] - bbox[0]) <= LOCAL_TOWNS_MAX_DEG:
        stats.update(_hood_names(plan, win, fit, max_zoom, feats, feat))
    if cfg["water"]:
        for x, y, nm, rank in seas_named(plan, bbox, cfg):
            feats.append(feat(x, y, nm, "water", max(0.0, rank - 1.0), 2e6 - rank * 1e4, "marine"))
            stats["water"] += 1
        lakes = None if cfg.get("_seas_only") else load("lakes")
        if lakes is not None and len(lakes):
            lakes = lakes[lakes["name"].notna()]
            if tier_deep["water"] is not None:
                lakes = lakes[lakes["scalerank"].astype(float) <= tier_deep["water"]]
            for i in range(len(lakes)):
                g = lakes.geometry.iloc[i]
                p = shapely.point_on_surface(g)
                feats.append(feat(p.x, p.y, str(lakes["name"].iloc[i]), "water", lakes["min_zoom"].iloc[i], 1e6 - float(lakes["scalerank"].iloc[i]) * 1e4, "lake"))
                stats["water"] += 1
        rivers = None if cfg.get("_seas_only") else load("rivers")
        if rivers is not None and len(rivers):
            rivers = rivers[rivers["name"].notna() & (rivers["featurecla"].astype(str) != "Lake Centerline")]
            if tier_deep["water"] is not None:
                rivers = rivers[rivers["scalerank"].astype(float) <= tier_deep["water"]]
            for i in range(len(rivers)):
                g = rivers.geometry.iloc[i].intersection(wbox)
                if g.is_empty:
                    continue
                ln = max(g.geoms, key=lambda q: q.length) if hasattr(g, "geoms") else g
                if ln.geom_type != "LineString":
                    continue
                p = ln.interpolate(0.5, normalized=True)
                feats.append(feat(p.x, p.y, str(rivers["name"].iloc[i]), "water", rivers["min_zoom"].iloc[i], 5e5 - float(rivers["scalerank"].iloc[i]) * 1e4, "river"))
                stats["water"] += 1
    if cfg["admin"] and tier_first["tier"] != "world":
        in_us = -180 <= bbox[0] and bbox[2] <= -60 and 15 <= bbox[1] and bbox[3] <= 72 and (not own or set(own[0]) <= {"US"})
        adm = load("states" if in_us else "admin1")
        name_col = "NAME" if in_us else "name"
        if adm is not None and len(adm) and name_col in adm.columns:
            vbox = sbox(*bbox)
            for i in range(len(adm)):
                iso_ = "US" if in_us else (str(adm["iso_a2"].iloc[i]).upper() if "iso_a2" in adm.columns else "")
                if own_map and iso_ and iso_ not in own[0] and tier_first["tier"] in ("world", "continental"):
                    stats["admin_foreign"] = stats.get("admin_foreign", 0) + 1       # 5.25.12 (55-32, 55-33): no US states on a Canada page
                    continue
                if cfg["exclude"] and mp.name_excluded(str(adm[name_col].iloc[i]), cfg["exclude"]):
                    stats["admin_excluded"] = stats.get("admin_excluded", 0) + 1    # 5.25.12 (57-37): names.exclude takes admin names off too
                    continue
                g = adm.geometry.iloc[i].intersection(vbox)
                if g.is_empty or min(g.bounds[2] - g.bounds[0], (g.bounds[3] - g.bounds[1]) * 2) < ADMIN_SLIVER * (vbox.bounds[2] - vbox.bounds[0]):
                    # 5.25.17 (run 24, item 72): a neighbour that shows as a sliver along the map's edge had its name laid on the border ("KANSAS" on
                    # Oklahoma's north line); its name goes to the middle of what the page's wider window holds
                    g = adm.geometry.iloc[i].intersection(wbox)
                g = g if not g.is_empty else adm.geometry.iloc[i]
                g = mr.main_part(g)                       # 5.25.12 (57-29, 55-33): on the main body, not an outlying island
                p = shapely.point_on_surface(g)
                feats.append(feat(p.x, p.y, str(adm[name_col].iloc[i]).upper(), "admin", ADMIN_NAME_ZOOM[0], 2e6 + g.area, "admin", ADMIN_NAME_ZOOM[1]))
                stats["admin"] += 1
    feats.sort(key=lambda f: -f["properties"]["prio"])
    if len(feats) > NAMES_MAX_FEATURES:
        feats = feats[:NAMES_MAX_FEATURES]
        stats["capped"] = NAMES_MAX_FEATURES
    return {"type": "FeatureCollection", "features": feats}, stats


ADMIN_SLIVER = 0.15             # 5.25.17: a state's part of the view narrower than this share of its width is a sliver
BUNDLED_50M_FIT = 4             # 5.20.0: from this fit zoom (a window of about 40 degrees or less) the page's background is Natural Earth 1:50m
BUNDLED_10M_FIT = 7             # and from this one (about 5 degrees or less) 1:10m, when its file is here (it is fetched on demand)
BUNDLED_DETAIL_ZOOM = {"110m": BUNDLED_MAX_ZOOM, "50m": 9, "10m": 11}    # the zoom past which each is faded as approximate
BUNDLED_WINDOW_PAD = 1.5        # the finer background is cut to the map's window plus this share of its width and height on each side


def bundled_resolution(wgs) -> tuple[str, str, str, str, int]:
    """5.20.0 (run day 2, item 4): (resolution, countries entry, lakes entry, US states entry, coordinate decimals) for a page of this window."""
    fz = fit_zoom(wgs)
    R = mp.BASEMAP_REFS
    if fz >= BUNDLED_10M_FIT:
        try:
            mp.load_ref_layer(R["countries_10"])
            return "10m", R["countries_10"], R["lakes10"], R["states5m"], 5
        except Exception:  # noqa: BLE001 - not cached here: the 1:50m background, which ships with the plugin
            pass
    if fz >= BUNDLED_50M_FIT:
        try:
            mp.load_ref_layer(R["countries_50"])
            mp.load_ref_layer(R["lakes50"])
            return "50m", R["countries_50"], R["lakes50"], R["states5m"] if fz >= BUNDLED_10M_FIT else R["states"], 4
        except Exception:  # noqa: BLE001
            pass
    return "110m", R["countries"], R["lakes"], R["states"], 3


LOCAL_TOWNS_MAX_DEG = 2.0       # 5.20.0: a page at most this wide (degrees of longitude) also names GeoNames' towns as it is zoomed
LOCAL_TOWNS_MAX = 250           # at most this many, the most populous first


def local_towns(window, have: set) -> tuple[list, dict | None, str | None]:
    """5.20.0 (run day 2, item 4): ([(lon, lat, name, population)], the GeoNames entry, why none) for the towns in a page's window that the
    bundled places leave out, from GeoNames cities1000 (else cities15000) when its file is already here; a page build never downloads it."""
    import map_render as mr
    try:
        import ref_fetch
    except Exception:  # noqa: BLE001
        return [], None, None
    for eid in mr.GEONAMES_TOWNS:
        try:
            e = ref_fetch.find_entry(eid)
            if ref_fetch.cached_path(e) is None:
                continue
            g, e = mp.load_ref_layer(eid)
        except Exception:  # noqa: BLE001 - not here: the next, or none
            continue
        g = to_wgs84(g)
        g = g.cx[window[0]:window[2], window[1]:window[3]]
        if not len(g) or "name" not in g.columns:
            continue
        import pandas as pd
        pop = pd.to_numeric(g["population"], errors="coerce").fillna(0) if "population" in g.columns else pd.Series(0, index=g.index)
        g = g.assign(_pop=pop).sort_values("_pop", ascending=False)
        out, seen = [], set(have)
        for nm, p, geom in zip(g["name"].astype(str), g["_pop"], g.geometry):
            k = mr.name_key(nm)
            if k in seen or geom is None or geom.is_empty:
                continue
            seen.add(k)
            out.append((float(geom.x), float(geom.y), nm, int(p)))
            if len(out) >= LOCAL_TOWNS_MAX:
                break
        return out, e, None
    return [], None, ("town names past the bundled places need GeoNames' towns on this computer: "
                      f"ref_fetch.py fetch {mr.GEONAMES_TOWNS[0]}, then build the page again")


def bundled_detail_zoom(plan) -> int:
    """5.20.0: the zoom past which the page's bundled background is faded, by the resolution bundled_background chose."""
    return int((getattr(plan, "_web_bundled", None) or {}).get("detail_zoom") or BUNDLED_MAX_ZOOM)


def _areas(g):
    """The polygon parts of a cut outline (a cut can leave lines and points on the window's edge); None when nothing is left."""
    if g is None or g.is_empty:
        return None
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    from shapely.geometry import MultiPolygon
    parts = [p for p in getattr(g, "geoms", []) if p.geom_type in ("Polygon", "MultiPolygon")]
    flat = [q for p in parts for q in (p.geoms if p.geom_type == "MultiPolygon" else [p])]
    return MultiPolygon(flat) if flat else None


def _lines(g):
    """5.20.0: the line parts of a cut line (a cut can leave points where a line touches the window's edge); None when nothing is left."""
    if g is None or g.is_empty:
        return None
    if g.geom_type in ("LineString", "MultiLineString"):
        return g
    from shapely.geometry import MultiLineString
    flat = [q for p in getattr(g, "geoms", []) for q in (p.geoms if p.geom_type == "MultiLineString" else [p]) if q.geom_type == "LineString"]
    return MultiLineString(flat) if flat else None


def _is_cartogram(spec: dict) -> bool:
    """5.21.0: a layer of this spec runs the cartogram op. 5.23.0 (map-types spec T8): or the schematize op: neither lies on true ground,
    so neither has a ground background or a scale on the page."""
    return any(isinstance(o, dict) and str(o.get("op")).lower() in ("cartogram", "schematize") for ly in (spec or {}).get("layers") or [] for o in (ly.get("ops") or []))


def bundled_background(plan) -> tuple[list[dict], dict, list[dict]]:
    """Countries, US states when the data is in the US, and lakes, from the bundled library entries: (defs, collections, records)."""
    from shapely.geometry import mapping
    t = plan.tokens
    wgs = mp._wgs84_extent(plan)
    in_us = -180 <= wgs[0] and wgs[2] <= -60 and 15 <= wgs[1] and wgs[3] <= 72
    # 5.20.0 (run day 2, item 4): the background at the page's scale, not always 1:110m (under a 1:200,000 page of the Mont Blanc massif the
    # France-Italy border was kilometres off): 1:50m from a regional window, 1:10m (when its file is here) from a local one, cut to a window
    # round the map so the finer outlines stay small; the 1:110m world otherwise
    res, cref, lref, sref, nd = bundled_resolution(wgs)
    plan._web_bundled = {"resolution": res, "detail_zoom": BUNDLED_DETAIL_ZOOM[res]}
    if _is_cartogram(plan.spec):
        # 5.21.0 (map-types spec T1): a cartogram's areas do not lie on true ground; the page has no ground under them (as the print map)
        plan.notes.append("background on the page: none under the cartogram (its areas no longer lie where true ground is)")
        return [], {}, []
    import map_render as _mr
    past = _mr.historical_map(plan) and mp.bundled_mode(plan.spec) in ("auto", "land")
    # 5.25.13 (run 20, issue 60-22): today's borders under the realms of 100 CE on the page; the print draws land without them on a
    # historical map (5.25.13, issue 60-7), and so does the page now
    todo = [("countries", cref, {"fillColor": t["land"], "fillOpacity": 1, "color": t["land"] if past else t["frame"], "weight": 0.8, "opacity": 1}, nd)]
    if in_us and not past:
        todo.append(("states", sref, {"fillColor": t["land"], "fillOpacity": 1, "color": t["frame"], "weight": 0.6, "opacity": 1}, nd))
    todo.append(("lakes", lref, {"fillColor": t["water"], "fillOpacity": 1, "color": t["water"], "weight": 0.5, "opacity": 1}, nd))
    cut = None
    if res != "110m":
        from shapely.geometry import box as _box
        pw, ph = (wgs[2] - wgs[0]) * BUNDLED_WINDOW_PAD, (wgs[3] - wgs[1]) * BUNDLED_WINDOW_PAD
        cut = _box(max(-180.0, wgs[0] - pw), max(-90.0, wgs[1] - ph), min(180.0, wgs[2] + pw), min(90.0, wgs[3] + ph))
        plan.notes.append(f"background on the page: Natural Earth 1:{res[:-1]}m countries and lakes, cut to a window round the map")
    defs, cols, recs = [], {}, []
    ground = detailed_ground(plan)
    if ground and getattr(plan, "_page_over_tiles", False):
        plan.notes.append(f"ground on the page: {ground['provider']} land and water left out under the tile basemap (the tiles are the ground)")
        # what the page does not carry has no record on it: the register asked for OpenStreetMap's credit for land only the print map draws
        plan._not_on_page = {"land", "lake"} if ground["water"] is not None else {"land"}
        ground = None
    if ground and ground["water"] is not None:
        todo = [x for x in todo if x[0] != "lakes"]            # the detailed water replaces the 1:10m lakes (one resolution for both)
    for name, ref, style, nd in todo:
        gdf, e = mp.load_ref_layer(ref)
        gdf = to_wgs84(gdf)
        feats = []
        if name == "countries":
            coast = gdf
        elif name == "states" and res == "50m":
            # 5.25.15 (run 22, item 65): the Census 1:20m states hold Pamlico Sound and the Atchafalaya's bay as land, so white patches stood
            # beside the shaded markets; the states end at the countries' coast
            try:
                import shapely as _sh
                land_ = _sh.union_all(_sh.make_valid(coast[coast.intersects(_sh.box(-180, 15, -60, 72))].geometry.values))
                gdf = gdf.assign(geometry=[_areas(_sh.intersection(_sh.make_valid(g), land_)) if g is not None else None for g in gdf.geometry])
            except Exception:  # noqa: BLE001 - the states as they come
                pass
        for g in gdf.geometry:
            if g is None or g.is_empty:
                continue
            if cut is not None:
                if not g.intersects(cut):
                    continue
                if not cut.contains(g):
                    g = _areas(g.intersection(cut))
                    if g is None:
                        continue
            m = mapping(page_shapes.largest_first(g))
            feats.append({"type": "Feature", "properties": {}, "geometry": {"type": m["type"], "coordinates": round_coords(m["coordinates"], nd)}})
        if name == "states":
            # 5.25.10 (run day 18, issue 54-13): a page of Whistler lies inside the US-shaped box, so the US states and the Census credit
            # came onto a Canadian page; the states are drawn (and credited) only when one of them reaches the map
            from shapely.geometry import box as _box
            view = _box(*wgs)
            if not any(g is not None and not g.is_empty and g.intersects(view) for g in gdf.geometry):
                continue
        cid = f"base-{name}"
        defs.append({"id": cid, "style": style})
        cols[cid] = {"type": "FeatureCollection", "features": feats}
        recs.append(e)
    if ground:
        # 1.14.0: the print map's detailed land and water on the page too, at full strength past the zoom where the
        # bundled outlines fade, and their sources in the credits; 1.13 drew only the 1:10m background, so a sound read as land and
        # (where it faded) land as water
        for name, geom, colour in (("ground-sea", ground.get("sea"), t["water"]), ("ground-land", ground["land"], t["land"]), ("ground-water", ground["water"], t["water"])):
            if geom is None:
                continue
            m = mapping(page_shapes.largest_first(geom))
            cid = f"base-{name}"
            edge = name == "ground-water" and shore_needed(t)
            # 5.25.11 (run 18, issue 53-7): where the brand's land and water are close in lightness, the shore takes a thin frame-grey line
            defs.append({"id": cid, "detail": True, "style": {"fillColor": colour, "fillOpacity": 1, "color": t["frame"] if edge else colour,
                                                              "weight": SHORE_PX if edge else 0, "opacity": SHORE_OPACITY if edge else 0}})
            cols[cid] = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                                                                   "geometry": {"type": m["type"], "coordinates": round_coords(m["coordinates"], 5)}}]}
        # 5.25.17 (run 24, item 72): the detailed land lies over the bundled states and countries, so past the first zooms their borders were gone
        # (a page of Oklahoma drew no state line). The borders two areas share are drawn again on top; the coast stays the ground's own
        lines = shared_borders([cols.get("base-countries"), cols.get("base-states")]) if not past else None
        if lines is not None:
            m = mapping(lines)
            defs.append({"id": "base-borders", "lines": True, "style": {"fillColor": t["frame"], "fillOpacity": 0, "color": t["frame"], "weight": 0.8, "opacity": 1}})
            cols["base-borders"] = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                                                                               "geometry": {"type": m["type"], "coordinates": round_coords(m["coordinates"], 5)}}]}
        recs += [e for e in ground["entries"] if e and all(e is not r for r in recs)]
        plan.notes.append(f"ground on the page: {ground['provider']} land and water ({ground['kb']:,} KB, simplified to {ground['tol_m']:,.0f} m), "
                          "the same ground as the print map")
    return defs, cols, recs


def shared_borders(collections: list):
    """5.25.17 (run 24, item 72): the lines two areas of one collection share (its borders, without the coasts), as one MultiLineString or None."""
    import numpy as np
    import shapely
    from shapely.geometry import shape
    out = []
    for col in collections:
        geoms = [shape(f["geometry"]) for f in (col or {}).get("features") or []]
        segs = []
        for g in geoms:
            for ring in shapely.get_rings(np.asarray([g], dtype=object)):
                xy = np.round(shapely.get_coordinates(ring), 5)
                p, q = xy[:-1], xy[1:]
                flip = (p[:, 0] > q[:, 0]) | ((p[:, 0] == q[:, 0]) & (p[:, 1] > q[:, 1]))
                segs.append(np.where(flip[:, None], np.hstack([q, p]), np.hstack([p, q])))
        if not segs:
            continue
        u, n = np.unique(np.vstack(segs), axis=0, return_counts=True)
        u = u[(n >= 2) & ((u[:, 0] != u[:, 2]) | (u[:, 1] != u[:, 3]))]
        if len(u):
            out.append(shapely.line_merge(shapely.multilinestrings(shapely.linestrings(u.reshape(-1, 2, 2)))))
    parts = [p for g in out for p in shapely.get_parts(g)]
    return shapely.multilinestrings(parts) if parts else None


GROUND_PAGE_MAX_KB = 3000        # detailed ground carried by a page; past it the tolerance is doubled until it fits, or the ground is left out


LABEL_GIVE_WAY = "A name that would cross another is left out until you zoom in."
LAND_WATER_MIN_DL = 0.08     # 5.25.11 (run 18, issue 53-7): land and water closer than this in OKLab lightness get a shore line on the page
SHORE_PX, SHORE_OPACITY = 0.7, 0.8


def shore_needed(t: dict) -> bool:
    """Whether the page's land and water are too close in lightness to tell apart without a shore line (the brand's off-white land and
    pale lavender water are 0.066 apart: readers saw 'pale fills' and no coast)."""
    import colorlib as cl_
    try:
        return abs(cl_.oklab(t["land"])[0] - cl_.oklab(t["water"])[0]) < LAND_WATER_MIN_DL
    except Exception:  # noqa: BLE001 - tokens that cannot be read: as before
        return False


def detailed_ground(plan) -> dict | None:
    """The detailed land and water the print map drew (TIGER, Overture or OSM, map_plan.choose_ground), in lon/lat for the page: clipped to a
    window a little past the map, simplified to about a pixel at the page's deepest bundled zoom. None when the print drew the bundled ground."""
    import shapely
    gd_info = (getattr(plan, "crs_info", {}) or {}).get("ground_detail") or {}
    prov = ((getattr(plan, "crs_info", {}) or {}).get("ground_provider") or {}).get("provider")
    if not gd_info.get("drawn") and prov not in ("global-osm-simplified",):
        return None
    land = next((b for b in plan.basemap if b.get("kind") == "land"), None)
    water = next((b for b in reversed(plan.basemap) if b.get("kind") == "lake"), None)
    if land is None:
        return None
    w = mp._wgs84_extent(plan)
    pw, ph = (w[2] - w[0]) * 0.6, (w[3] - w[1]) * 0.6
    from shapely.geometry import box
    clip = box(w[0] - pw, w[1] - ph, w[2] + pw, w[3] + ph)

    def ll(item):
        if item is None or item.get("gdf") is None or not len(item["gdf"]):
            return None
        g = to_wgs84(item["gdf"])
        return shapely.make_valid(shapely.intersection(shapely.union_all(g.geometry.values), clip))
    land_ll, water_ll = ll(land), ll(water)
    lat = (w[1] + w[3]) / 2
    tol = 360.0 / (256 * 2 ** 13) / 2                         # half a pixel at zoom 13, in degrees of longitude (about 10 m at 47 N)
    for _ in range(6):
        ls = shapely.simplify(land_ll, tol, preserve_topology=True) if land_ll is not None else None
        ws = shapely.simplify(water_ll, tol, preserve_topology=True) if water_ll is not None else None
        kb = round(sum(len(json.dumps(round_coords(mapping_of(g)["coordinates"], 5))) for g in (ls, ws) if g is not None) / 1024)
        if kb <= GROUND_PAGE_MAX_KB:
            import math
            sea = None
            if ls is not None and str(prov or "").startswith("global-"):
                # 5.25.15 (run 22, item 64): the background's coarse land showed through where the detailed coast has a firth narrower than it
                # draws (the Beauly Firth, Loch Alsh): inside the detailed window what is not land is sea
                here = shapely.intersection(clip, box(*mp.detail_window(plan)))
                sea = _areas(shapely.make_valid(shapely.difference(here, shapely.make_valid(ls))))
            return {"land": ls, "water": ws, "sea": sea, "provider": prov or "detailed", "kb": kb, "tol_m": tol * 111_320 * math.cos(math.radians(lat)),
                    "entries": [land.get("entry"), (water or {}).get("entry")]}
        tol *= 2
    plan.notes.append("ground on the page: the detailed land and water are too large to carry even simplified; the page draws the bundled ground")
    return None


def mapping_of(g):
    from shapely.geometry import mapping
    return mapping(g)


# ---------------------------------------------------------------------------------------------------------------- markup helpers
def esc(s) -> str:
    return html.escape(str(s), quote=True)


def _non_finite_at(obj, path: str = "", depth: int = 0) -> str:
    """' (at layers.0.data)' for the first number in `obj` that is not finite; '' when none is found."""
    if isinstance(obj, float):
        return f" (at {path or 'the top'})" if not math.isfinite(obj) else ""
    if depth > 24:
        return ""
    items = obj.items() if isinstance(obj, dict) else enumerate(obj) if isinstance(obj, (list, tuple)) else ()
    for k, v in items:
        hit = _non_finite_at(v, f"{path}.{k}".lstrip("."), depth + 1)
        if hit:
            return hit
    return ""


def script_json(obj) -> str:
    """JSON safe to place inside a <script> element. 5.25.16 (run 23, item 69): never Infinity or NaN, which a browser refuses to parse, so
    one such number left the whole page blank; the build stops and says so instead."""
    try:
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError as ex:
        raise ValueError(f"the page's data holds a number that is not finite{_non_finite_at(obj)}: a browser cannot read it, and the page would "
                          "stay blank. Look for a coordinate past the projection's limits, or an empty value in a style") from ex
    return s.replace("</", "<\\/").replace("<!--", "<\\!--").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a: str, b: str) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def logo_html(plan, ground: str, height_px: int = 28) -> str:
    logo = plan.pack["brand"]["logo"]
    key = "dark" if luminance(ground) < 0.18 else "light"
    svg = logo.get(key) or logo.get("light") or logo.get("dark")
    if not svg:
        return ""
    m = re.search(r'viewBox="([\d.\-\s]+)"', svg)
    vb = [float(v) for v in m.group(1).split()] if m else [0, 0, 100, 100]
    w = round(height_px * vb[2] / vb[3])
    inner = re.sub(r"^<\?xml[^>]*>\s*", "", svg.strip())
    return re.sub(r"<svg\b([^>]*)>", lambda mm: f'<svg width="{w}" height="{height_px}" viewBox="{m.group(1) if m else "0 0 100 100"}" class="gm-logo" role="img" '
                  f'aria-label="{esc(plan.brand_name)} logo" xmlns="http://www.w3.org/2000/svg">', inner, count=1)


def _pointer_d() -> str:
    """The print map's pointer (svg_draw.pointer_path) as a path in a 20-unit box, pointing up: the web key and the page's icon share it."""
    import svg_draw
    return svg_draw.pointer_path(0.0, 0.0, 20.0, 0.0)


POINTER_D = _pointer_d()


VIEW_GROW_MAX = 3.0
VIEW_TILED_SHARE = 0.5         # 5.25.16: a choropleth whose areas cover this share of the box tiles it
VIEW_GROW_MAX_PARTS = 20                      # 5.25.12: more parts than this inside the box: the box is a zoom, not a cut


MERCATOR_NOTE_LAT = 60.0          # 5.25.12: a page reaching this far from the equator says what Web Mercator does to its areas...
MERCATOR_NOTE_SPAN = 15.0         # ...when it spans this many degrees of latitude (a city page far north does not need it)


def mercator_note(bbox) -> str | None:
    """5.25.12 (run 19, issue 55-26): a national page of Canada drew the Arctic islands as large as the provinces and nothing said why. A page
    whose opening box reaches 60 degrees north or south and spans 15 degrees of latitude says in its notes how much Web Mercator enlarges
    its far edge against its near one. -> the line, or None."""
    import math
    try:
        s_, n_ = float(bbox[1]), float(bbox[3])
    except Exception:  # noqa: BLE001
        return None
    far = max(abs(s_), abs(n_))
    if far < MERCATOR_NOTE_LAT or n_ - s_ < MERCATOR_NOTE_SPAN:
        return None
    near = 0.0 if s_ <= 0 <= n_ else min(abs(s_), abs(n_))
    k = (math.cos(math.radians(near)) / math.cos(math.radians(min(far, 85.0)))) ** 2
    return (f"The web map uses Web Mercator, which enlarges areas away from the equator: land at {far:.0f}\u00b0 appears about {k:.0f} times "
            f"as large as the same area at {near:.0f}\u00b0.") if k >= 2 else None


WORLD_LAYER_DEG = 300.0        # 5.25.16: a layer this wide goes round the world


def grow_to_data(box, plan):
    """5.24.3 (run day 12, i034.21): a page opened on the brief's box cut its largest data layer on every side (four lights' 30 km viewsheds
    round a 25 km box). When a data layer runs past the box on three or more sides, the page opens on the box grown to hold it, at most three
    times the box's span. -> (bbox, note or None)."""
    try:
        bx = [float(v) for v in box]
        bw, bh = bx[2] - bx[0], bx[3] - bx[1]
        best = None
        for l in plan.layers:
            if l.role in ("context", "contour") or getattr(l, "emphasis", "primary") == "background" or l.kind not in ("polygon", "line", "point") \
                    or l.gdf is None or not len(l.gdf) or (getattr(l, "spec", None) or {}).get("visible") is False:
                # 5.25.1 (run 14, i038.1): a background layer never widens the opening view; nor (5.25.16) one the page opens with switched off
                continue
            # 5.25.11 (run 18, item 52 issue 11): only the parts that reach into the box grow it; France's overseas départements
            # (Réunion, Guyane) pulled the page out to Europe and North Africa, France small in its middle
            from shapely.geometry import box as _bx
            parts = l.gdf.to_crs("EPSG:4326").geometry.explode(index_parts=False)
            parts = parts[parts.intersects(_bx(*bx))]
            if not len(parts):
                continue
            _box = _bx(*bx)
            with warnings.catch_warnings():                 # degrees are fine for a share of the box
                warnings.simplefilter("ignore")
                _cover = float(parts.intersection(_box).area.max())
                # 5.25.16 (run 23, item 67): the few large areas of a choropleth that tile the box (15 PUMAs over Greater Boston, the bay left
                # out) are such a zoom too; the page opened on the whole of eastern Massachusetts
                _tiled = float(parts.intersection(_box).area.sum()) if l.role == "choropleth" else 0.0
            if len(parts) > VIEW_GROW_MAX_PARTS or _cover >= 0.8 * _box.area or _tiled >= VIEW_TILED_SHARE * _box.area:
                # 5.25.12 (run 19, 56-12): a box over a few of many areas (Phoenix's tracts in Maricopa County) is a zoom the brief chose;
                # only a few large features cut by the box (viewsheds) grow it; an area covering most of the box (the county outline) does not
                continue
            b = [float(v) for v in parts.total_bounds]
            if b[2] - b[0] >= WORLD_LAYER_DEG and bw < WORLD_LAYER_DEG:
                continue                      # 5.25.16 (run 23, item 69): a world layer (the ocean's outline) says nothing about the window asked for
            sides = sum((b[0] < bx[0] - 0.02 * bw, b[1] < bx[1] - 0.02 * bh, b[2] > bx[2] + 0.02 * bw, b[3] > bx[3] + 0.02 * bh))
            if sides >= 3:
                best = b if best is None else [min(best[0], b[0]), min(best[1], b[1]), max(best[2], b[2]), max(best[3], b[3])]
        if best is None:
            return bx, None
        cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
        hw, hh = VIEW_GROW_MAX * bw / 2, VIEW_GROW_MAX * bh / 2
        out = [max(min(bx[0], best[0]), cx - hw), max(min(bx[1], best[1]), cy - hh), min(max(bx[2], best[2]), cx + hw), min(max(bx[3], best[3]), cy + hh)]
        return out, "The page opens on the brief's box grown to hold the data that ran past it on three or more sides"
    except Exception:  # noqa: BLE001 - the box as given
        return list(box), None


COMPARE_WINDOW = 0.5        # 5.25.8: the swipe's opening window, this share of the data box's width and height...
COMPARE_STEPS = 8           # ...tried at this many offsets a side
COMPARE_GAIN = 1.25         # ...and taken when it holds this many times the whole box's share of changed pixels


def compare_view(plan, compare_cfg: dict, bbox) -> tuple[list | None, str | None]:
    """5.25.8 (run 13, item 39.8): the box a swipe compare opens on. When each side has a picture (a raster layer) and the two pictures share
    one grid, the pixels whose colour differs between them are counted in windows half the box's span a side; the page opens on the window
    with the most change, when it holds clearly more than the box as a whole. -> (lon/lat bbox, note), or (None, None) to keep the view."""
    import numpy as np
    try:
        by_id = {l.id: l for l in plan.layers}

        def pic(ids):
            for i in ids:
                l = by_id.get(i)
                im = ((getattr(l, "raster", None) or {}).get("image") if l is not None and l.kind == "raster" else None)
                if im and im.get("rgba") is not None:
                    return im
            return None
        a, b = pic(compare_cfg.get("left") or []), pic(compare_cfg.get("right") or [])
        if a is None or b is None:
            return None, None
        ra, rb = np.asarray(a["rgba"]), np.asarray(b["rgba"])
        if ra.shape != rb.shape or tuple(a["transform"])[:6] != tuple(b["transform"])[:6] or ra.ndim != 3 or ra.shape[0] < 4:
            return None, None
        both = (ra[3] > 0) & (rb[3] > 0)
        diff = both & np.any(ra[:3] != rb[:3], axis=0)
        n_both = int(both.sum())
        if n_both == 0 or not diff.any():
            return None, None
        share_all = float(diff.sum()) / n_both
        H, W = diff.shape
        wh, ww = max(1, int(round(H * COMPARE_WINDOW))), max(1, int(round(W * COMPARE_WINDOW)))
        ci = np.pad(np.cumsum(np.cumsum(diff, 0), 1), ((1, 0), (1, 0)))
        cb = np.pad(np.cumsum(np.cumsum(both, 0), 1), ((1, 0), (1, 0)))

        def win(r0, c0, c_):
            return float(c_[r0 + wh, c0 + ww] - c_[r0, c0 + ww] - c_[r0 + wh, c0] + c_[r0, c0])
        best = None
        for r0 in np.linspace(0, H - wh, COMPARE_STEPS).astype(int):
            for c0 in np.linspace(0, W - ww, COMPARE_STEPS).astype(int):
                nb = win(r0, c0, cb)
                if nb < 0.5 * wh * ww:                # a window mostly off the pictures is no opening view
                    continue
                sh = win(r0, c0, ci) / nb
                if best is None or sh > best[0]:
                    best = (sh, int(r0), int(c0))
        if best is None or best[0] < COMPARE_GAIN * share_all:
            return None, None
        tr = a["transform"]
        x0, y0 = tr[2] + best[2] * tr[0], tr[5] + best[1] * tr[4]
        x1, y1 = x0 + ww * tr[0], y0 + wh * tr[4]
        from pyproj import Transformer
        tf = Transformer.from_crs(a["crs"], "EPSG:4326", always_xy=True)
        w_, s_, e_, n_ = tf.transform_bounds(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        out = [max(w_, float(bbox[0])), max(s_, float(bbox[1])), min(e_, float(bbox[2])), min(n_, float(bbox[3]))]
        if out[2] <= out[0] or out[3] <= out[1]:
            return None, None
        return out, (f"the swipe opens where its two sides differ most ({best[0]:.0%} of the pixels changed there, {share_all:.0%} over the whole "
                     "map), so the divider crosses one place at two dates; webmap.initial_view: {mode: bbox} sets another")
    except Exception:  # noqa: BLE001 - the view as planned
        return None, None


def _over(fill: str, a: float, ground: str) -> str:
    """The colour of `fill` at opacity a over `ground` (5.24.3), as two CSS background layers of brand tokens (the fill at its strength over
    the ground colour), so the page carries no colour of its own making (MAP-BRAND-001)."""
    rg = _rgba(fill, max(0.0, min(1.0, float(a))))
    if not str(ground or "").startswith("#") or rg == str(fill):
        return rg
    return f"linear-gradient({rg},{rg}),{ground}"


def _rgba(hexc: str, a: float) -> str:
    """A #RRGGBB colour at opacity a, as CSS rgba() (the colour itself when it is not a plain hex)."""
    h = str(hexc or "").lstrip("#")
    if len(h) != 6:
        return str(hexc)
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return str(hexc)
    return f"rgba({r},{g},{b},{a:g})"


def swatch_html(block: dict, item: dict) -> str:
    kind = block["kind"]
    if kind == "swatches":                           # a MapServer legend swatch, as the server drew it (M12)
        return f'<img class="gm-sw-img" alt="" src="{item["href"]}">'
    if kind in ("classes", "categories", "polygons") and not (item.get("shape") and block.get("point_keys")):
        sw = block.get("swatch")
        if sw == "hexagon":                      # a hexbin key in the cell's own shape (M11); the border becomes a same-colour outline by the clip
            return f'<span class="gm-sw gm-hex" style="background:{item["fill"]}"></span>'
        if sw == "square":
            return f'<span class="gm-sw gm-sq" style="background:{item["fill"]};border-color:{item.get("stroke", item["fill"])}"></span>'
        if item.get("outline") or item.get("dash"):     # 1.2.0: an outline (or dashed) polygon layer's swatch is its edge
            style = "dashed" if item.get("dash") else "solid"
            bg = "transparent" if item.get("outline") else item["fill"]
            return (f'<span class="gm-sw" style="background:{bg};border-color:{item.get("stroke", item["fill"])};border-style:{style};'
                    f'border-width:2px"></span>')
        # 5.23.3 (run day 9, item 26): an area drawn see-through (40 percent) keys at that strength, its edge at full; the key's strong colours
        # did not match the washed-out fills (READ-2 = 1 on the page)
        op = float(item.get("opacity", 1.0) or 1.0)
        if op < 1:
            # 5.24.3 (run day 12, i034.20 / i034.23; run day 11, i033.11): the key is the colour the reader sees, the fill over what it is
            # drawn over (the sea, the layer under it, the land), not a see-through colour over the white panel
            bg = _over(item["fill"], op, item.get("ground")) if item.get("ground") else _rgba(item["fill"], op)
            return (f'<span class="gm-sw" style="background:{bg};border-color:{item.get("stroke", item["fill"])}"></span>')
        return f'<span class="gm-sw" style="background:{item["fill"]};border-color:{item.get("stroke", item["fill"])}"></span>'
    if kind == "lines":
        dash = "dashed" if item.get("dash") else "solid"
        # 5.25.14 (run 21, item 63): the swatch at its class's own width, as print draws it (graded and graduated classes read alike
        # on the page, every swatch one CSS width: "the legend swatches are short and thin and barely differ")
        ws_ = {it.get("width_mm") for it in block.get("items") or [] if not it.get("nodata")}
        wpx = (f";border-top-width:{max(1.5, round(float(item['width_mm']) * PX_PER_MM, 1)):g}px"
               if item.get("width_mm") and len(ws_) > 1 else "")
        return f'<span class="gm-ln" style="border-top-color:{item["stroke"]};border-top-style:{dash}{wpx}"></span>'
    d = max(8, round(float(item.get("size_mm", 2.5)) * PX_PER_MM))
    shape = item.get("shape", "circle")
    if shape == "pointer":                       # 1.14.0: the direction-of-travel key, as on paper (a dot with a nose, pointing up)
        return (f'<svg class="gm-pt-svg" width="{d}" height="{round(d * 1.45)}" viewBox="-10 -19.5 20 29" aria-hidden="true">'
                f'<path d="{POINTER_D}" fill="{item["fill"]}" stroke="{item.get("stroke", item["fill"])}" stroke-width="1.5" stroke-linejoin="round"/></svg>')
    if shape == "arrow":                         # 5.23.0 (map-types spec T5): a vector field's reference arrow, pointing right
        import vector_field
        w_ = max(16, round(float(item.get("size_mm", 6)) * PX_PER_MM))
        return (f'<svg class="gm-pt-svg" width="{w_}" height="10" viewBox="0 0 {w_} 10" aria-hidden="true"><path d="'
                f'{vector_field.arrow_path(w_ / 2, 5, w_ - 2, 90.0, width=2.0)}" fill="{item["fill"]}"/></svg>')
    if shape in ("triangle", "cross"):           # 5.25.15 (run 22, item 64): summits drawn as triangles were keyed by a square
        return (f'<svg class="gm-pt-svg" width="{max(14, d + 2)}" height="{max(14, d + 2)}" viewBox="-6 -6 12 12" aria-hidden="true">'
                f'<path paint-order="stroke" d="{KEY_SHAPE_D[shape]}" fill="{item["fill"]}" stroke="{item.get("stroke", item["fill"])}" '
                f'stroke-width="0.8" stroke-linejoin="round" opacity="{float(item.get("opacity", 1.0)):g}"/></svg>')
    rad = "50%" if shape == "circle" else "0"
    rot = "transform:rotate(45deg);" if shape == "diamond" else ""
    op = f"opacity:{float(item['opacity']):g};" if float(item.get("opacity", 1.0)) < 1 else ""      # 5.22.0: a highlight's dimmed rest
    return f'<span class="gm-pt" style="width:{d}px;height:{d}px;border-radius:{rad};{rot}{op}background:{item["fill"]};border-color:{item.get("stroke", item["fill"])}"></span>'


def bivariate_key_html(block: dict) -> str:
    """1.0.0 (TODO M15): a bivariate layer's key on a web page as on the print map: the n x n grid (y up, x to the right), each cell titled
    with its two classes, the fields' titles with arrows, the low and high edges; no-data below it."""
    n = int(block["n"])
    cells, items = block["cells"], block.get("items") or []
    rows = []
    for j in reversed(range(n)):
        for i in range(n):
            k = j * n + i
            lab = items[k]["label"] if k < len(items) else ""
            rows.append(f'<span class="gm-bv-c" style="background:{cells[j][i]["fill"]}" title="{esc(lab)}"></span>')
    x, y = block.get("x") or {}, block.get("y") or {}
    xt, yt = list(x.get("ticks") or []), list(y.get("ticks") or [])
    out = (f'<div class="gm-bv" role="img" aria-label="Bivariate key: {esc(x.get("title") or "x")} increases to the right, {esc(y.get("title") or "y")} '
           f'increases upward, {n} classes each">'
           f'<div class="gm-bv-yt">&uarr; {esc(y.get("title") or "")}</div>'
           f'<div class="gm-bv-body"><div class="gm-bv-yl"><span>{esc(yt[-1] if yt else "")}</span><span>{esc(yt[0] if yt else "")}</span></div>'
           f'<div class="gm-bv-g" style="grid-template-columns:repeat({n},18px)">{"".join(rows)}</div></div>'
           f'<div class="gm-bv-xl"><span>{esc(xt[0] if xt else "")}</span><span>{esc(xt[-1] if xt else "")}</span></div>'
           f'<div class="gm-bv-xt">{esc(x.get("title") or "")} &rarr;</div></div>')
    nd = block.get("nodata")
    if nd:
        out += (f'<ul><li><span class="gm-sw" style="background:{nd["fill"]};border-color:{nd["fill"]}"></span>'
                f'<span class="gm-lb">{esc(nd["label"])}</span></li></ul>')
    return out


def key_swatch_html(block: dict, item: dict) -> str:
    """A key's swatch at the strength the layer is drawn at. 5.24.0 (spec one-contract W6; audit PAR-05): a supporting or background
    layer's key is dimmed on print (the block's `key_opacity`, map_emphasis) and was at full strength on the page; the swatch, not its
    label, is dimmed, as print does."""
    sw = swatch_html(block, item)
    kop = float(block.get("key_opacity", 1.0) or 1.0)
    if item.get("shape") in KEY_SHAPE_D:         # 5.25.15 (run 22, item 64): the page draws these shapes solid, so their key is solid too
        kop = 1.0
    return f'<span class="gm-kdim" style="opacity:{kop:g}">{sw}</span>' if kop < 1 else sw


MINIKEY_ITEMS = 6
MINIKEY_ALL = 9                  # 5.25.17: a phone key of up to this many rows in all is not cut
MINIKEY_CLASSES = 9              # 5.25.15: a classed key of up to this many classes is shown whole
PHONE_LABEL_MAX_FEATURES = 300


MINIKEY_LABEL_MAX = 48
MINIKEY_TITLE_MAX = 56          # 5.25.12: the key's title wraps in two lines of the key's width


def _mk_label(t: str, most: int = MINIKEY_LABEL_MAX) -> str:
    """5.25.12 (run 19, issue 56-14): a cut ends at a word ('Households without a broadband subscript' read as a whole, wrong title)."""
    if len(t) <= most:
        return t
    cut = t[:most - 1]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > most // 2 else cut).rstrip(" ,;:-") + "\u2026"


def minikey_html(blocks, totals: dict | None = None, defs: list | None = None) -> str:
    """The keys of the data layers, small, in the map's corner on a phone while the sheet is at its peek and the Legend tab hidden under it:
    every layer's block with all its rows, two layers of the same classes and colours as one block under both names. Which blocks and how many
    rows show is the page's to say as the reader and the chapters switch layers (page.js, miniKey): at most MINIKEY_ITEMS rows, the first
    layer's classes never cut up to MINIKEY_CLASSES, two short sets whole up to MINIKEY_ALL, a row for each layer, the rest counted. With no
    script there is no peek and no small key."""
    joined: list = []
    for b in blocks or []:
        if not isinstance(b, dict) or b.get("kind") not in ("classes", "categories", "polygons", "points", "lines"):
            continue
        items = [it for it in b.get("items") or [] if isinstance(it, dict) and it.get("label")]
        if not items:
            continue
        sig = json.dumps([{k: v for k, v in it.items() if k not in ("count", "n")} for it in items], sort_keys=True, default=str)
        same = next((j for j in joined if j[2] == sig and len(items) > 1 and b.get("title") and j[0][0].get("title") and b.get("kind") == j[0][0].get("kind")), None)
        if same:
            same[0].append(b)
        else:
            joined.append(([b], items, sig))
    if not joined:
        return ""
    by_id = {str(d.get("id")): d for d in defs or []}

    def count(b) -> str:
        n = (totals or {}).get(b.get("layer"))
        return f' <span class="gm-mk-n">{n:,}</span>' if n is not None else ""

    parts = []
    for bs, items, _ in joined:
        b = bs[0]
        one = len(items) == 1 and (not b.get("title") or str(items[0].get("label")) == str(b.get("title")))
        late = '<span class="gm-mk-z" hidden> (zoom in)</span>' if one and (by_id.get(str(b.get("layer"))) or {}).get("zoomRange") else ""
        rows = "".join(f'<li data-mk>{key_swatch_html(b, it)}<span>{esc(_mk_label(str(it["label"])))}{late}</span>{count(b) if one else ""}</li>' for it in items)
        if len(items) > 1:
            rows += '<li class="gm-mk-more" hidden><span></span></li>'
        ids = "" if any(x.get("title") for x in bs) and not one else f' data-mk-layer="{esc(str(b.get("layer") or ""))}"'
        heads = "".join(f'<p class="gm-mk-t" data-mk-layer="{esc(str(x.get("layer") or ""))}">{esc(_mk_label(str(x["title"]), MINIKEY_TITLE_MAX))}{count(x)}</p>' for x in bs) if not ids else ""
        parts.append(f'<div data-kind="{esc(str(b["kind"]))}">{heads}<ul{ids}>{rows}</ul></div>')
    return (f'<div class="gm-minikey" aria-hidden="true" data-rows="{MINIKEY_ITEMS}" data-classes="{MINIKEY_CLASSES}" data-all="{MINIKEY_ALL}">'
            + "".join(parts) + "</div>\n")


STRONG_LABEL_MAX = 40            # up to this many labelled features, the data's names are set in the weight of the city names
ZOOM_NOTE = "Shown when you zoom in."
COMPARE_WORDS = re.compile(r"\b(while|whereas|than|compared?|comparison|versus|vs\.?|against|outnumber\w*|twice|half as)\b", re.I)


def totals_of(plan, defs, counts: dict, spec) -> dict:
    """{layer id: count} when the page shows totals (totals_html), else {}."""
    if not totals_html(plan, defs, counts, spec):
        return {}
    return {d["id"]: int(counts[d["id"]]) for d in defs if isinstance(d, dict) and d.get("id") in counts and not d.get("context")}


def totals_html(plan, defs, counts: dict, spec) -> str:
    """5.25.11 (run 17, item 51 issue bo): a page comparing two layers (toilets against cafes) classed and clustered the first by its own
    field, and nothing showed the two totals side by side: the message's numbers never appeared. `webmap.totals: auto` (on when two or more
    data layers are drawn and the message compares them) heads the Legend tab with each layer's count; true always, false never.
    `counts` is {layer id: features on the page}."""
    asked = (spec.get("webmap") or {}).get("totals", "auto")
    if asked is False:
        return ""
    # 5.25.12 (run 19, issues 55-22 / 55-32): on auto only point and line layers are totalled. A count of coverage polygons ("2 LTE and
    # 5G") or of the areas a choropleth shades ("290 census divisions") is a number that means nothing to the reader; true keeps them.
    kinds = ("point", "polygon", "line") if asked is True else ("point", "line")
    data = [d for d in defs if isinstance(d, dict) and not d.get("context") and d.get("kind") in kinds
            and d.get("id") in counts and d.get("role") not in ("hillshade", "contour", "raster")]
    if not data or (len(data) < 2 and asked is not True):
        return ""
    if asked is not True and not COMPARE_WORDS.search(str(spec.get("message") or "")):
        return ""
    if asked is not True and len({int(counts[d["id"]]) for d in data}) == 1:
        # 5.25.16 (run 23, item 68): the same places twice, coloured by two fields: "863 Departures, 8 to 9 am | 863 Departures, 11 pm to
        # midnight" was the number of stops under the name of what was counted at them
        return ""
    cells = []
    for d in data:
        nm = d.get("name") or d.get("title") or d["id"]
        cells.append(f'<div class="gm-tot"><span class="gm-tot-n">{int(counts[d["id"]]):,}</span><span class="gm-tot-l">{esc(str(nm))}</span></div>')
    return f'<div class="gm-totals" role="group" aria-label="Totals">{"".join(cells)}</div>'


def legend_block_html(block: dict, hidden: bool = False) -> str:
    title = f'<h3>{esc(block["title"])}</h3>' if block.get("title") else ""
    said = str(block.get("note") or "")
    if block.get("zoomed"):                          # 5.25.16: page.js writes the line that fits the zoom; it shows only while the layer is out of range
        said = said[len(ZOOM_NOTE):].strip() if said.startswith(ZOOM_NOTE) else said
    note = f'<p class="gm-note">{esc(said)}</p>' if said else ""
    if block.get("zoomed"):
        note = f'<p class="gm-note gm-zoomnote">{ZOOM_NOTE}</p>{note}'
    cont = ' data-continues="1"' if block.get("continues") else ""      # 1.14.0: drawn close under the block it continues
    turns = " gm-turns" if block.get("zoomed") and title else ""      # 5.25.16: folded to its title while the page's zoom leaves the layer out
    head = f'<section class="gm-lg{turns}" data-legend-for="{esc(block["layer"])}"{cont}{" hidden" if hidden else ""}>{title}'
    if block["kind"] == "ramp":                      # a continuous bar through the brand ramp's tokens, the values under it (M12)
        stops = block["stops"]
        grad = ",".join(f"{c} {100 * i / (len(stops) - 1):.1f}%" for i, c in enumerate(stops))
        labs = "".join(f'<span class="gm-ramp-lb" style="left:{100 * float(it["pos"]):.1f}%">{esc(it["label"])}</span>' for it in block["items"])
        op = float(block.get("opacity", 1.0)) * float(block.get("key_opacity", 1.0) or 1.0)
        return (head + f'<div class="gm-ramp" role="img" aria-label="{esc(block.get("title") or "")}: {esc(block["items"][0]["label"])} to {esc(block["items"][-1]["label"])}">'
                f'<div class="gm-ramp-bar" style="background:linear-gradient(to right,{grad});opacity:{op:g}"></div><div class="gm-ramp-lbs">{labs}</div></div>{note}</section>')
    if block["kind"] == "image":                     # the service's own legend picture
        imgs = "".join(f'<img class="gm-lg-img" alt="Legend from the service" src="{it["href"]}">' for it in block["items"])
        return head + imgs + note + "</section>"
    if block["kind"] == "bivariate" and block.get("cells"):
        bv, kop = bivariate_key_html(block), float(block.get("key_opacity", 1.0) or 1.0)
        if kop < 1:                                  # 5.24.0 (audit PAR-05): print dims the whole grid of a quieter layer, as here
            bv = f'<div class="gm-kdim" style="opacity:{kop:g}">{bv}</div>'
        return head + bv + note + "</section>"
    # 5.24.0 (audits PS-02, PAR-08): `legend.counts` (bars or numbers) draws the features per class on the page as on print
    cm = lg.counts_mode(block)
    top = max((int(it.get("count") or 0) for it in block["items"]), default=0) or 1

    def _ct(it):
        if not cm or it.get("count") is None:
            return ""
        bar = f'<span class="gm-ct-bar" style="width:{round(36 * int(it["count"]) / top)}px"></span>' if cm == "bars" else ""
        return f'<span class="gm-ct">{bar}{esc(lg.count_text(it))}</span>'
    if block.get("same_as"):                         # 5.25.16 (run 23, item 68): a swipe's two layers printed one key twice; the second keeps its eye
        return f'{head}<p class="gm-note">Same colors as {esc(block["same_as"])}.</p>{note}</section>'
    rows = "".join(f'<li>{key_swatch_html(block, it)}<span class="gm-lb">{esc(it["label"])}</span>{_ct(it)}</li>' for it in block["items"])
    return f'{head}<ul>{rows}</ul>{note}</section>'


def popup_number(v):
    """5.21.4 (items 19, 21): a measured number in a popup at the precision a reader uses ("Area m2 155.37596" -> 155.4); whole numbers and
    text are left as they are."""
    import math
    v = jsonable(v)
    if isinstance(v, float) and math.isfinite(v) and not float(v).is_integer():
        a = abs(v)
        return round(v) if a >= 1000 else round(v, 1) if a >= 1 else float(f"{v:.3g}")
    return v


# 5.24.0 (spec one-contract W6; audit PAR-20): the page's unit factors and strengths, each written once (the millimetre factor stood five
# more times in this file as a literal, the point factor twice, the point strength here and four times in the MapLibre style)
PX_PER_MM = 3.78                 # CSS pixels per millimetre: a print width becomes a page width
PX_PER_PT = 1.333                # CSS pixels per point: a MapSpec symbol size (points) becomes a page size
POINT_OPACITY = wml_top.POINT_OPACITY     # a page's points let the ground through where they overlap (print draws them solid on a fixed sheet)
MIN_RADIUS_PX = 2.5              # the smallest proportional symbol on a page: it has to be found with a pointer (print: map_render.MIN_SYMBOL_MM)
MIN_MAX_RADIUS_PX = 6.0          # ...and the largest symbol is at least this


def proportional_scale(plan, l) -> tuple[float, float]:
    """(the value drawn at the largest size, that radius in CSS pixels) of a proportional layer, from the print map's own scale
    (map_render.proportional_scale: symbol.max_size, and the scale the layer shares under symbol.scale_with)."""
    import map_render as mr
    vmax, dmax_mm = mr.proportional_scale(plan, l)
    return vmax, max(MIN_MAX_RADIUS_PX, round(dmax_mm * PX_PER_MM / 2, 1))


def proportional_key(plan, l, px: dict) -> dict | None:
    """5.24.0 (spec one-contract W6; audit PAR-04): the size key of a proportional layer on a page is the print implementation's block
    (legend.proportional_block through map_render.proportional_key: round values from legend.nice_key_values, legend.values, legend.count,
    legend.format, the shared scale, the layer's emphasis), with each circle at the size the page draws that value. The page used to
    key its own three values (the smallest, a rounded middle, the largest: 1, 20, 499 where print keyed 20, 100, 250)."""
    import map_render as mr
    vmax = float(px.get("vmax") or 0.0) or None
    return mr.proportional_key(plan, l, plan.tokens,
                               radius_mm=(lambda v: max(px["min_r"], px["max_r"] * (v / vmax) ** 0.5) / PX_PER_MM) if vmax else None)


def size_asked(l) -> bool:
    """Whether the MapSpec itself gives this point layer's size (symbol.size or symbol.size_mm)."""
    sym = (getattr(l, "spec", None) or {}).get("symbol")
    return isinstance(sym, dict) and (sym.get("size") is not None or sym.get("size_mm") is not None)


def layer_style(plan, l) -> tuple[dict, dict]:
    """(leaflet style dict, radius info for point layers) from the same plan the static map uses."""
    t = plan.tokens
    px_w = max(0.5, round(l.stroke_w_mm * PX_PER_MM, 2))
    no_stroke = str(l.stroke or "").lower() == "none"        # the context pack's urban tint has no outline
    # 5.24.0 (spec one-contract W6; audit PAR-05): the layer's strength as a group (its emphasis tier: supporting 55 percent, background
    # 30; a wedge layer's see-through group; symbol.opacity on lines) reached the page for lines only (5.11.0, A1), so a supporting
    # choropleth was quiet on paper and at full strength on the page. Areas take it on fill and edge, points are never stronger than it.
    go_ = getattr(l, "group_opacity", 1.0)
    grp = max(0.0, min(1.0, float(1.0 if go_ is None else go_)))       # 5.27.0 (first pass 26-57): an opacity of 0 is 0, not the default
    if l.kind == "polygon":
        fill_op = float(l.fill_opacity) * grp
    elif l.role == "proportional":
        fill_op = lg.PROPORTIONAL_OPACITY * grp      # audit PAR-04: sized symbols at the print map's strength (the page drew them stronger)
    else:
        # 5.25.15 (run 22, item 64): a triangle or a cross is read by its form and colour, so it is drawn solid: over dark relief the
        # see-through fill went slate and no longer matched the key
        # 5.27.0 (first pass 23-19): the strength the MapSpec gives is the one drawn, 1 as well
        fill_op = grp if "opacity" in (((getattr(l, "spec", None) or {}).get("symbol") or {}) if isinstance((getattr(l, "spec", None) or {}).get("symbol"), dict) else {}) else min(POINT_OPACITY, grp)
        if (l.symbol or {}).get("shape") in KEY_SHAPE_D and "opacity" not in (l.symbol or {}):
            fill_op = 1.0
    s = {"fill": l.fill or t["land"], "fillOpacity": round(fill_op, 2),
         "stroke": (l.fill or t["land"]) if no_stroke else (l.stroke or t["frame"]), "weight": 0 if no_stroke else px_w,
         "dash": (l.symbol or {}).get("dash") and "6 4", "radius": max(3, round(float((l.symbol or {}).get("size", 3)) * PX_PER_PT * 0.9, 1)),
         "opacity": round(float(getattr(l, "stroke_opacity", 1.0)) * grp, 2)}
    if l.kind == "polygon" and grp < 1 and s["weight"]:
        # 5.24.2 (run 10, item 29.10): a supporting or background area layer's edges thin with its strength too; at background emphasis
        # the time zones' many edges still read heavier than the data over them
        s["weight"] = round(max(0.4, s["weight"] * (0.5 + grp / 2)), 2)
    least = WEB_ASKED_MIN_RADIUS_PX if size_asked(l) else WEB_DATA_MIN_RADIUS_PX
    if l.kind == "point" and l.role not in ("context", "labels") and s["radius"]:
        # 5.24.2 (29.10): a data point stays a dot a finger can find on a page
        s["radius"] = max(least, s["radius"])
    if l.kind == "polygon" and float(getattr(l, "nodata_opacity", 1.0) or 1.0) < 1:
        s["nodataOpacity"] = round(float(l.nodata_opacity), 3)          # audit PAR-06: the factor each no-data feature carries as `_o`
    if l.kind == "point" and (l.symbol or {}).get("rotate_field"):
        s["pointer"] = True                                   # 1.14.0: a pointer where the heading is known, a dot elsewhere
    if getattr(l, "outline", False):                          # 1.2.0: an outline polygon layer has no fill on the page either
        s["fillOpacity"] = 0.0
    if l.kind == "point" and str((l.symbol or {}).get("shape", "")).lower() == "none":
        s.update(radius=0, weight=0, fillOpacity=0.0, opacity=0.0)          # 1.2.0: a label-only point layer
    if l.kind == "line" and (l.symbol or {}).get("_widths"):
        s["graduated"] = True                                 # 5.20.0 (run day 2, item 6): each feature's own width, `_w`
    if l.kind == "point" and (getattr(l, "class_shapes", None) or str((l.symbol or {}).get("shape", "")).lower() in WEB_SHAPES):
        s["shapes"] = True                                    # 5.20.0 (run day 2, item 4): each feature's own shape, `_s`
    px = {"min_r": MIN_RADIUS_PX, "max_r": max(MIN_MAX_RADIUS_PX, round(float((l.symbol or {}).get("max_size", 14)) * PX_PER_PT / 2, 1))}
    if l.role == "proportional":
        px["vmax"], px["max_r"] = proportional_scale(plan, l)
    # 0.22.0 (web parity with the print look): the casing under data lines, points at the print size with the print's light outline
    cas = getattr(l, "casing", None)
    if cas and l.kind == "line":
        s["casing"] = {"color": cas["color"], "weight": round((float(l.stroke_w_mm) + float(cas["extra_mm"])) * PX_PER_MM, 2), "opacity": float(cas["opacity"])}
    if l.kind == "point" and l.role != "proportional" and getattr(plan, "look", "classic") != "classic" and (l.symbol or {}).get("_size_mm"):
        s["radius"] = round(max(least, float(l.symbol["_size_mm"]) * PX_PER_MM / 2), 1)
        s["pointWeight"] = round(max(1.0, float(l.symbol.get("_stroke_mm", 0.3)) * PX_PER_MM), 2)
    if l.kind == "point" and l.role != "proportional":
        # 5.25.11 (run 17, item 49 issue ab): symbol.stroke and stroke_width (pt; 0 or stroke: none for no casing) reach the page's points in
        # every look; the classic look drew a 1 px casing whatever the MapSpec said
        sym_ = l.symbol or {}
        asked = (l.spec.get("symbol") or {}) if hasattr(l, "spec") else {}
        if str(l.stroke or "").lower() == "none" or float(sym_.get("_stroke_mm", 0.3) or 0) <= 0:
            s["pointWeight"] = 0
        elif "stroke_width" in asked or "pointWeight" not in s:
            s["pointWeight"] = round(max(0.5, float(sym_.get("_stroke_mm", 0.3)) * PX_PER_MM), 2)
    if getattr(l, "highlight", None) is not None:              # 0.23.0: the print's highlight (map_look), carried to Leaflet and MapLibre
        import map_look
        s["highlight"] = {"rest": map_look.HIGHLIGHT_REST_OPACITY, "size": 1.0 if l.role == "proportional" else map_look.HIGHLIGHT_SIZE}
    elif getattr(l, "chapter_hl", None):                       # 2.0.0: a story chapter's highlight: the two passes, the same size until a chapter picks its features
        import map_look
        s["highlight"] = {"rest": map_look.HIGHLIGHT_REST_OPACITY, "size": 1.0}
    import glow
    g_ = glow.web_style(plan, l)                                # 5.23.0 (map-types spec T4): the print's glow, as blurred layers or stacked paths
    if g_:
        s["glow"] = g_
    return s, px


def layer_credit(plan, l) -> str:
    """A layer's credit, as a tile file and the page's fallback control carry it: each of its holders once."""
    import credits
    from display import credits as dc
    return "; ".join(credits.head_of(r).rstrip(".") for r in dc.of_layer(plan, l))


DATA_SOURCE_MAX = 220


def data_source_line(plan, rows: list) -> str:
    """5.25.15: "Data: U.S. Census Bureau, ACS 2020-2024 ..." under the page's keys: the sources of the layers that
    carry the map's message, first the ones a value or a class is drawn from (5.27.0: the source of the drive times stood behind the state
    boundaries' and was cut, 28-53). A source that does not fit is left to the About tab whole, never cut."""
    import credits
    import provenance as pv
    subject = {str(l.id) for l in plan.layers if l.role != "context" and (l.value_field or l.legend_block)}
    mine = [r for r in rows if any(k in ("data", "table") for k in r.kinds)]
    told = []
    for r in sorted(mine, key=lambda r: not subject & set(r.layers)):
        s = credits.full(r, [u for u in r.uses if u["kind"] in ("data", "table")]).rstrip(".")
        told.append(s if len(s) <= DATA_SOURCE_MAX // 2 else credits.one(r).rstrip("."))
    if not told:
        return ""
    line, left = f"Data: {told[0]}", told[1:]
    while left and len(line) + len(left[0]) + 2 <= DATA_SOURCE_MAX:
        line += "; " + left.pop(0)
    return line + ("; more in About" if left else "") + "." + (" Survey estimates with margins of error." if pv.acs_estimate_note(plan) else "")


def raster_overlay(im: dict, colors: int | None = None, fade_border: float = 0.0, plan=None) -> dict:
    """A print picture (raster layer or relief) as a Leaflet imageOverlay: warped to Web Mercator, at most map_raster.WEB_MAX_PX a side, a data URI
    (the page's CSP already allows data: images; no host is added). `colors` writes it as a palette PNG of that many colours (1.19.0)."""
    import map_raster
    rgba = map_raster.cap_mask(plan, im["rgba"], im["transform"]) if plan is not None else im["rgba"]
    if plan is not None and getattr(plan, "polar_cap", None):
        fade_border = 0.0                                  # 5.25.17: the picture ends at the map's own parallel and goes on over the pole
    ov = map_raster.web_overlay(rgba, im["transform"], im["crs"], colors=colors, fade_border=fade_border)
    cap = map_raster.pole_cap(rgba, im["transform"], im["crs"])
    return {**ov, "cap": cap} if cap else ov


def relief_web_colors(spec: dict) -> int | None:
    """1.19.0: the relief's colours on a page: webmap.relief_colors (0 or false: the full RGBA picture), default 48."""
    import map_raster
    v = (spec.get("webmap") or {}).get("relief_colors", map_raster.RELIEF_WEB_COLORS)
    return None if v in (0, False, None, "full") else int(v)


# ---------------------------------------------------------------------------------------------------------------- M14: time, engine, units
def _as_time(v):
    """A time value as a pandas Timestamp, or None (numbers are not dates)."""
    import pandas as pd
    if v is None or isinstance(v, bool) or isinstance(v, (int, float)):
        return None
    try:
        ts = pd.Timestamp(v)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(ts) else ts


def _clock_only(v) -> bool:
    """A time of day with no date ("9 pm", "21:00"): pandas reads it as today at that hour."""
    import timekeys
    return isinstance(v, str) and timekeys._is_clock(v)


def time_periods(tcfg: dict, cols: dict[str, dict]) -> dict:
    """The time slider's periods from the `_tv` values of the time layers' features, and each feature's period number `_t` (-1: no value).
    Numbers step by `step` (default 1); dates by instant, second, minute, hour, day, week, month, quarter or year (default auto: month over
    more than a month, day within a month, each moment within a day; 1.14.0). Returns {labels, step, kind, missing}."""
    import pandas as pd
    vals = [f["properties"].get("_tv") for c in cols.values() for f in c["features"]]
    present = [v for v in vals if v is not None and v == v]
    numeric = bool(present) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present)
    step = tcfg.get("step")
    out = {"labels": [], "kind": "number" if numeric else "date", "missing": 0}
    if not present:
        for c in cols.values():
            for f in c["features"]:
                f["properties"].pop("_tv", None)
                f["properties"]["_t"] = -1
        out["missing"] = len(vals)
        return out
    if numeric:
        step = float(step or 1)
        lo = math.floor(min(present) / step) * step
        hi = max(present)
        n = int(math.floor((hi - lo) / step)) + 1
        if n > 400:
            raise ValueError(f"the time field spans {n} steps of {step:g}; set webmap.time.step larger (at most 400 periods)")
        fmt = (lambda x: f"{x:g}") if float(step).is_integer() else (lambda x: f"{x:.6g}")
        # 5.23.3 (run day 9, item 26): when every value sits on a step (snapshots of 1300, 1400 ... 1700) each step is that one value, so it reads
        # "1300", not "1300 to 1400"
        on_steps = all(abs((float(v) - lo) / step - round((float(v) - lo) / step)) < 1e-9 for v in present)
        out["labels"] = [fmt(lo + k * step) if (step == 1 or on_steps) else f"{fmt(lo + k * step)} to {fmt(lo + (k + 1) * step)}" for k in range(n)]
        key = lambda v: int(math.floor((float(v) - lo) / step))        # noqa: E731
        out["num"] = {"lo": lo, "step": step}
    elif tcfg.get("order") or any(_as_time(v) is None for v in present) or all(_clock_only(v) for v in present):
        # 4.1.0: "12 am", "2 pm" are names of periods, not today's date at that hour; and an order the spec writes names them
        # 1.3.0 (R1-TIME): named periods ("Phase 1", "Wave 2"): the periods and their order come from timekeys.periods, the reader the print atlas
        # uses, so the same values give the same periods on paper and on the page. Order: webmap.time.order, else the layer's time_order, else
        # natural order (MAP-WEB-042). With an order given, values it does not list are hidden while the slider is on (MAP-WEB-043).
        import timekeys
        given = tcfg.get("order") or tcfg.get("_layer_order")
        out["order_from"] = "webmap.time.order" if tcfg.get("order") else ("time_order" if tcfg.get("_layer_order") else "natural")
        texts = [str(v).strip() for v in present]
        listed = [str(x) for x in given] if given else None
        per = timekeys.periods(texts, unit="auto", order=listed)
        if per.unit != "period":                                 # years, months or quarters written as text: their own keys, in time order
            rank = {}
            for t, k in zip(texts, per.keys):
                rank.setdefault(t, per.order.index(k))
            out.update({"kind": "named", "labels": [per.label(k) for k in per.order], "step": "named", "unlisted": []})
            out["key"] = lambda v: rank[str(v).strip()]          # noqa: E731
            return _assign(out, cols, out["key"])
        names = [per.labels[k] for k in per.order]
        out["unlisted"] = [n for n in names if n not in listed] if listed else []
        names = [n for n in names if n not in out["unlisted"]]
        index = {n: k for k, n in enumerate(names)}
        out.update({"kind": "named", "labels": names, "step": "named"})

        def key(v):
            return index[str(v).strip()]
        out["key"] = key
        return _assign(out, cols, key)
    else:
        step = str(step or "auto")
        if step not in TIME_STEPS:
            raise ValueError(f"webmap.time.step '{step}' is not one of {', '.join(TIME_STEPS)} (for a date field) or a number")
        ts = [_as_time(v) for v in present]
        ts = [pd.Timestamp(t).tz_localize(None) for t in ts]          # wall-clock time, as the page shows it
        if step == "auto":
            step = _auto_time_step(ts)
            out["auto_step"] = step
        if step in ("instant", "second", "minute", "hour"):
            return _sub_day_periods(out, cols, ts, step)
        freq = {"day": "D", "week": "W-MON", "month": "M", "quarter": "Q", "year": "Y"}[step]
        per = lambda t: pd.Timestamp(t).tz_localize(None).to_period(freq)     # noqa: E731
        ps = sorted({per(t) for t in ts})
        rng = pd.period_range(ps[0], ps[-1], freq=freq)
        if len(rng) > 400:
            raise ValueError(f"the time field spans {len(rng)} {step}s; choose a longer step (at most 400 periods)")
        index = {p: k for k, p in enumerate(rng)}

        def label(p):
            if step == "year":
                return str(p.year)
            if step == "quarter":
                return f"{p.year} Q{p.quarter}"
            if step == "month":
                return p.start_time.strftime("%b %Y")
            if step == "week":
                return "Week of " + p.start_time.strftime("%Y-%m-%d")
            return p.start_time.strftime("%Y-%m-%d")
        out["labels"] = [label(p) for p in rng]
        out["starts"] = [p.start_time.strftime("%Y-%m-%d") for p in rng]
        key = lambda v: index[per(_as_time(v))]                        # noqa: E731
    out["step"] = step
    out["key"] = key                                                     # a raw value's period number (a story chapter's print filter, M15)
    return _assign(out, cols, key)


SUB_DAY = {"second": "s", "minute": "min", "hour": "h"}


def _auto_time_step(ts: list) -> str:
    """1.14.0: the step a date field gets when webmap.time.step is not set. Values that span more than one month go by month
    (as before); within one month by day; within one day (times of day such as 08:15:30, or timestamps of one morning) each distinct moment is a
    period when there are at most 400 of them, else the finest of second, minute and hour that fits in 400. 1.13 read every date field by
    month, so 121 positions taken 30 seconds apart folded into one period ("Nov 2026")."""
    import pandas as pd
    lo, hi = min(ts), max(ts)
    if (hi.year * 12 + hi.month) != (lo.year * 12 + lo.month):
        return "month"
    if hi.normalize() != lo.normalize():
        return "day"
    if len({t for t in ts}) <= 400:
        return "instant"
    for st in ("second", "minute", "hour"):
        if len(pd.period_range(pd.Timestamp(lo).floor(SUB_DAY[st]), pd.Timestamp(hi).floor(SUB_DAY[st]), freq=SUB_DAY[st])) <= 400:
            return st
    return "hour"


def _sub_day_periods(out: dict, cols: dict, ts: list, step: str) -> dict:
    """Periods shorter than a day: each distinct moment (instant) or each second, minute or hour from the first to the last. Labels are the
    clock time (08:15:30, 08:15, 08:00), with the date in front when the values cross midnight."""
    import pandas as pd
    if step == "instant":
        rng = sorted(set(ts))
        if len(rng) > 400:
            raise ValueError(f"the time field has {len(rng)} distinct moments; choose step second, minute or hour (at most 400 periods)")
        floor = lambda t: t                                                   # noqa: E731
    else:
        f = SUB_DAY[step]
        rng = list(pd.date_range(min(ts).floor(f), max(ts).floor(f), freq=f))
        if len(rng) > 400:
            raise ValueError(f"the time field spans {len(rng)} {step}s; choose a longer step (at most 400 periods)")
        floor = lambda t: t.floor(f)                                          # noqa: E731
    index = {t: k for k, t in enumerate(rng)}
    one_day = rng[0].normalize() == rng[-1].normalize()
    secs = any(t.second for t in rng) or step == "second"
    clock = "%H:%M:%S" if secs else "%H:%M"
    fmt = clock if one_day else "%Y-%m-%d " + clock
    out.update({"labels": [t.strftime(fmt) for t in rng], "starts": [t.strftime("%Y-%m-%dT%H:%M:%S") for t in rng], "step": step})

    def key(v):
        t = pd.Timestamp(_as_time(v)).tz_localize(None)
        return index[floor(t)]
    out["key"] = key
    return _assign(out, cols, key)


def _assign(out: dict, cols: dict, key) -> dict:
    """Each feature's period number `_t`: -1 with no value (counted in `missing`) or with a named value the given order leaves out (`hidden`)."""
    out.setdefault("hidden", 0)
    for c in cols.values():
        for f in c["features"]:
            v = f["properties"].pop("_tv", None)
            if v is None or v != v:
                f["properties"]["_t"] = -1
                out["missing"] += 1
                continue
            try:
                f["properties"]["_t"] = key(v)
            except KeyError:
                f["properties"]["_t"] = -1
                out["hidden"] += 1
    return out


_LABEL_FMT = re.compile(r"\{value(?::([^{}]*))?\}")


def format_period_label(template: str, value) -> str:
    """webmap.time.label_format (1.3.0): "km {value:.1f}". Only {value}, with an optional format spec, is allowed; nothing else is evaluated."""
    rest = _LABEL_FMT.sub("", str(template))
    if "{" in rest or "}" in rest:
        raise ValueError("webmap.time.label_format may hold only the value placeholder ('{value}' with an optional format spec), not " + repr(template))
    return _LABEL_FMT.sub(lambda m: format(float(value), m.group(1) or "g"), str(template))


class _PeriodValues:
    """The values of a layer's time field (as the layer filter compares them, text) whose period is a chapter's, or every period up to it on a
    cumulative slider: a story chapter's print picture is filtered by them (M15)."""

    def __init__(self, field: str, pairs: list, key, cumulative: bool):
        self.field, self.pairs, self.key, self.cumulative = field, pairs, key, cumulative

    def __call__(self, t: int) -> list[str]:
        out = []
        for raw, text in self.pairs:
            try:
                k = self.key(raw)
            except Exception:  # noqa: BLE001 - a value with no period is in no chapter
                continue
            if (0 <= k <= t) if self.cumulative else k == t:
                out.append(text)
        return out


def time_values(plan, time_layers: dict, time_cfg: dict | None, tp: dict | None) -> dict:
    if not time_cfg or not tp or not tp.get("key"):
        return {}
    out = {}
    for l in plan.layers:
        f = time_layers.get(l.id)
        if f and f in l.gdf.columns:
            pairs = list(dict.fromkeys((r, s) for r, s in zip(l.gdf[f].tolist(), l.gdf[f].astype(str).tolist()) if r is not None and r == r))
            out[l.id] = _PeriodValues(f, pairs, tp["key"], time_cfg["mode"] == "cumulative")
    return out


# 0.16.0: providers whose terms require their logo on every map (Mapbox). The page loads the logo from the provider's own published stylesheet, on
# the tile host, when the basemap is shown; the plugin ships no copy of it. The pinned file is Mapbox GL JS's, whose a.mapboxgl-ctrl-logo rule
# carries the wordmark Mapbox's own maps show (a white mark with a dark outline, readable on any ground), 88 x 23 px as there.
WORDMARKS = {"ref.basemap-provider.mapbox": {"css": "https://api.mapbox.com/mapbox-gl-js/v3.9.4/mapbox-gl.css", "selector": "a.mapboxgl-ctrl-logo",
                                             "link": "https://www.mapbox.com/", "alt": "Mapbox", "w": 88, "h": 23},
             # 1.1.0: MapTiler's own published logo on its tile host (docs.maptiler.com, add attribution: a free account shows it, linked, bottom left)
             "ref.basemap-provider.maptiler": {"img": "https://api.maptiler.com/resources/logo.svg", "link": "https://www.maptiler.com", "alt": "MapTiler", "w": 0, "h": 24}}


def beside_antimeridian(box) -> bool:
    """Whether a wide window opened on this box needs ground past 180 degrees (the page's engine makes the same sum). 5.25.16 (run 23, item 69)."""
    if not box:
        return False
    my = lambda la: math.degrees(math.log(math.tan(math.pi / 4 + math.radians(max(-85.0, min(85.0, la))) / 2)))      # noqa: E731
    need, mid = max(box[2] - box[0], (my(box[3]) - my(box[1])) * 1.8), (box[0] + box[2]) / 2
    return need < 300 and (mid + need / 2 > 180 or mid - need / 2 < -180)


def _first_box(plan, spec: dict, cfg: dict):
    """The lon/lat box the page is asked to open on: webmap.initial_view's, else the extent's own; None when the data frames it."""
    for v in (cfg.get("view"), spec.get("extent")):
        if isinstance(v, dict) and isinstance(v.get("bbox"), (list, tuple)) and len(v["bbox"]) == 4 and v.get("mode", "bbox") == "bbox":
            return [float(x) for x in v["bbox"]]
    return None


def choose_engine(asked: str, *, features: int, tiled: list[str], vector_base: bool, time_on: bool, compare_on: bool, three_d: bool = False,
                  story: bool = False, live_vector: list[str] | None = None, links: list[str] | None = None, globe: bool = False,
                  round_world: bool = False) -> tuple[str, str]:
    """(engine, why) for webmap.engine (auto, leaflet, maplibre)."""
    reasons = []
    if live_vector:
        reasons.append(f"live vector tile layer(s) {', '.join(live_vector)}")
    if three_d:
        reasons.append("the page is in 3D")
    if story:
        reasons.append("the page tells a story in chapters")
    if features > AUTO_MAPLIBRE_FEATURES:
        reasons.append(f"the page carries {features:,} features (over {AUTO_MAPLIBRE_FEATURES:,})")
    if tiled:
        reasons.append(f"layer(s) {', '.join(tiled)} go into the page as tiles")
    if vector_base:
        reasons.append("the basemap is vector tiles")
    if time_on:
        reasons.append("the time slider is on")
    if compare_on:
        reasons.append("the swipe compare is on")
    if globe:
        reasons.append("the page opens on the globe")
    if round_world:
        reasons.append("the map lies beside the antimeridian, and the ground past 180 degrees shows")
    if links:
        # 5.25.2 (run 15, i044.17): a small page with a line-of-sight layer was built with Leaflet, which carries no profile charts, so the
        # link's popup said only its verdict; the flat MapLibre page gives each link its chart (said last, after the page's own reasons)
        reasons.append(f"line-of-sight layer(s) {', '.join(links)} carry profile charts")
    if asked == "leaflet":
        return "leaflet", "webmap.engine is leaflet"
    if asked == "maplibre":
        return "maplibre", "webmap.engine is maplibre"
    if reasons:
        return "maplibre", "auto: " + "; ".join(reasons)
    return "leaflet", f"auto: a small page ({features:,} features, no tiles, no time slider or compare)"


GLOBE_FIT_PX = 340.0               # 5.25.11: the first globe view holds the data's edge this far from its centre
GLOBE_REACH_DEG = 75.0             # 5.25.11: data this close to a pole, all the way round it, opens on the globe (projection: auto)
GLOBE_CENTRE_LAT = 85.0           # 5.25.11: the first globe view looks down from here (MapLibre keeps a centre within 85.05 degrees)


def globe_view(plan, asked: str = "auto") -> dict | None:
    """5.25.11 (run 17, item 50 issue an): a page had no polar or globe view: Arctic data had to be cut into sectors in a step, stopped at 85 N
    in Web Mercator, and the first view of a -180 to 180 box zoomed into North America. webmap.projection: globe (or auto, for data that goes
    round a pole, or reaches past GLOBE_REACH_DEG all round) opens the MapLibre page on the globe, centred on the data's pole.
    -> {center: [lon, lat], zoom, note} or None."""
    import crs_engine as ce
    if asked in ("mercator", "web-mercator", "flat"):
        return None
    if asked != "globe":
        # 5.25.16 (run 23, item 69): the MapSpec's own box says where the page looks. A map of the western Pacific with the world ocean's outline
        # on it opened over the North Pole, Greenland in the middle
        ext = plan.spec.get("extent") if isinstance(getattr(plan, "spec", None), dict) else None
        box = ext.get("bbox") if isinstance(ext, dict) and ext.get("mode", mp.extent_default_mode(ext, True)) == "bbox" else None
        if isinstance(box, (list, tuple)) and len(box) == 4 and max(abs(float(box[1])), abs(float(box[3]))) < GLOBE_REACH_DEG:
            return None
    pole = 0
    lo_lat = hi_lat = None
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "role", None) == "context" or getattr(l, "gdf", None) is None or not len(l.gdf):
            continue
        try:
            g = l.gdf.to_crs("EPSG:4326")
        except Exception:  # noqa: BLE001
            continue
        p = ce.pole_encircled(g)
        b = g.total_bounds
        if p:
            pole = pole or p
        elif float(b[2]) - float(b[0]) >= 300 and (float(b[3]) >= GLOBE_REACH_DEG or float(b[1]) <= -GLOBE_REACH_DEG):
            pole = pole or (1 if float(b[3]) >= GLOBE_REACH_DEG else -1)
        lo_lat = float(b[1]) if lo_lat is None else min(lo_lat, float(b[1]))
        hi_lat = float(b[3]) if hi_lat is None else max(hi_lat, float(b[3]))
    if not pole and asked != "globe":
        return None
    if not pole:                                   # globe asked for data away from the poles: centred on the data
        wgs = mp._wgs84_extent(plan)
        cx, cy = (wgs[0] + wgs[2]) / 2, (wgs[1] + wgs[3]) / 2
        span = max(wgs[2] - wgs[0], (wgs[3] - wgs[1]) * 2, 1e-6)
        return {"center": [round(cx, 4), round(cy, 4)], "zoom": round(max(0.0, min(8.0, math.log2(360.0 / span))), 2),
                "note": "webmap.projection: globe, centred on the data"}
    edge = lo_lat if pole > 0 else hi_lat
    reach = max(5.0, min(80.0, 90.0 - abs(edge if edge is not None else 60.0)))
    lat = GLOBE_CENTRE_LAT if pole > 0 else -GLOBE_CENTRE_LAT
    # MapLibre's globe zoom is the Web Mercator zoom at the centre's latitude: the sphere's radius on screen is 512 / 2 pi px times 2^zoom
    # over cos(latitude). The data's edge, `reach` degrees from the pole, sits GLOBE_FIT_PX from the centre of the first view
    radius_px = GLOBE_FIT_PX / math.sin(math.radians(reach))
    z = math.log2(radius_px * math.cos(math.radians(lat)) / (512.0 / (2 * math.pi)))
    if z < 0:                                       # data far from the pole: zoom 0 is the least, so the view looks down from lower
        lat = math.copysign(math.degrees(math.acos(min(1.0, (512.0 / (2 * math.pi)) / radius_px))), lat)
        z = 0.0
    zoom = round(min(6.0, z), 2)
    lat = round(lat, 2)
    return {"center": [0.0, lat], "zoom": zoom, "fitPx": GLOBE_FIT_PX,
            "note": f"the page opens on the globe over the {'North' if pole > 0 else 'South'} Pole (the data goes round it; webmap.projection: mercator keeps the flat map)"}


def _los_links(plan) -> list[str]:
    """The line layers made by the line_of_sight op that carry link names (a, b): their popups hold profile charts."""
    import webmap_3d as w3
    try:
        return [l.id for l in plan.layers if l.kind == "line" and l.gdf is not None and "a" in l.gdf.columns and w3.los_op(l) is not None]
    except Exception:  # noqa: BLE001 - an engine is still chosen without it
        return []


def _los_links_spec(spec: dict) -> list[str]:
    """The preview's reading of _los_links: the layers whose last op, or last recorded op, is line_of_sight."""
    out = []
    for l in spec.get("layers") or []:
        ops = [o for o in (l.get("ops") or []) if isinstance(o, dict)] or \
              [o for o in ((l.get("provenance") or {}).get("ops") or []) if isinstance(o, dict)]
        if ops and str(ops[-1].get("op", "")).lower() == "line_of_sight":
            out.append(str(l.get("id")))
    return out


def page_units(spec_in: dict, wgs, plan=None) -> dict:
    """The distance units of a page, by the print scale bar's rule (scalebar.units_auto). 5.24.0 (spec one-contract W6; audit PAR-18): the
    page chose its units by a rule of its own (the country under the centre, never the map's region; `nmi` and `both` read as auto) and
    its scale control always showed kilometres and miles, in France as in the United States, where the print bar shows one. Now: the
    MapSpec's elements.scale_bar.units when it names a system, `both` for both, else the region's units or the units of the country
    under the centre, with a second system when a region mixes them. -> {"measure": imperial|metric, "metric": bool, "imperial": bool,
    "note": a sentence when the page cannot draw what the MapSpec asks (nautical miles)}."""
    u = str((((spec_in.get("elements") or {}).get("scale_bar") or {}).get("units") or "auto")).lower()
    second = None
    note = None
    if u in ("mi", "ft", "imperial"):
        unit = "mi"
    elif u in ("km", "m", "metric"):
        unit = "km"
    elif u == "both":
        unit, second = "mi", "km"
    elif u == "nmi":
        unit = "km"
        note = "the page's scale and its measure tool are in kilometres: a nautical-mile scale bar is drawn on the print map only"
    else:
        unit = "km"
        try:
            import scalebar as sb
            reg = list(plan.region.countries) if plan is not None and getattr(plan, "region", None) is not None else None
            tok = sb.REGION_COUNTRIES.set(reg)
            try:
                unit, _why, mixed = sb.units_auto("EPSG:4326", tuple(float(v) for v in wgs))
            finally:
                sb.REGION_COUNTRIES.reset(tok)
            if reg and mixed:
                second = "km" if unit == "mi" else "mi"
        except Exception:  # noqa: BLE001 - a place that cannot be read is in kilometres, as on print
            unit = "km"
    if unit not in ("mi", "km"):
        unit = "km"
    return {"measure": "imperial" if unit == "mi" else "metric", "metric": unit == "km" or second == "km", "imperial": unit == "mi" or second == "mi",
            "note": note}


def measure_units(spec_in: dict, wgs, plan=None) -> str:
    """'imperial' or 'metric' for the measure tool, from the MapSpec's scale bar units (auto: as the print scale bar, page_units)."""
    return page_units(spec_in, wgs, plan)["measure"]


def export_legend(blocks: list[dict]) -> list[dict]:
    """The legend blocks as plain data for the image export (the page draws them onto the picture): swatches, lines, points and ramps."""
    out = []
    for b in blocks:
        kind = b.get("kind")
        items = []
        for it in b.get("items") or []:          # 1.0.0: picture legends (a service's image, MapServer swatches) keep their address
            # 5.24.0 (audit PAR-06): "opacity" was left out, so the saved picture keyed No data (and any see-through area) at full strength
            items.append({k: it.get(k) for k in ("label", "fill", "stroke", "dash", "shape", "size_mm", "pos", "href", "opacity") if it.get(k) is not None})
        row = {"layer": b.get("layer"), "title": b.get("title"), "kind": kind, "items": items, "stops": b.get("stops"), "note": b.get("note")}
        if float(b.get("key_opacity", 1.0) or 1.0) < 1:        # audit PAR-05: a supporting or background layer's key, at the layer's strength
            row["key_opacity"] = float(b["key_opacity"])
        if kind == "ramp" and float(b.get("opacity", 1.0) or 1.0) < 1:
            row["opacity"] = float(b["opacity"])
        if kind == "bivariate" and b.get("cells"):  # 1.0.0: the grid, not the list of nine
            row.update(n=int(b["n"]), cells=[[c["fill"] for c in r] for r in b["cells"]], x_title=(b.get("x") or {}).get("title"),
                       y_title=(b.get("y") or {}).get("title"), nodata=(b.get("nodata") or {}).get("fill"), nodata_label=(b.get("nodata") or {}).get("label"))
        out.append(row)
    return out


def area_label_point(g):
    """Where an area's one label sits: the centre of its largest part when that lies well inside it, else the part's most inner point."""
    from shapely.ops import polylabel
    big = max(getattr(g, "geoms", [g]), key=lambda x: x.area)
    c = big.centroid
    r = (big.area / 3.1416) ** 0.5
    if big.contains(c) and big.boundary.distance(c) >= 0.35 * r:
        return c
    try:
        return polylabel(big, tolerance=max(r / 50, 1e-9))
    except Exception:  # noqa: BLE001 - a part that polylabel cannot read keeps a point on it
        return big.point_on_surface()


def name_order(col: dict, field: str | None, keep: bool = True) -> dict:
    """`_sk` on each feature: its place in the queue for a name's room, the largest value of `field` first (labels.priority_field). The column
    itself stays in the page only where the page shows it."""
    if not field:
        return col
    feats = [f for f in col.get("features") or [] if isinstance(f.get("properties"), dict)]

    def rank(f):
        v = f["properties"].get(field)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else float("-inf")
    for i, f in enumerate(sorted(feats, key=rank, reverse=True)):
        f["properties"]["_sk"] = i
    if not keep:
        for f in feats:
            f["properties"].pop(field, None)
    return col


def label_point_collection(col: dict, field: str, value_field: str | None = None) -> dict:
    """One point a feature that has a label: inside the feature's largest part (5.25.13, issue 60-27). `_sk` (5.25.17, run 24, item 71) is its place in
    the queue for room, the largest value first: on a phone the two ice shelves the page is about had no name, and small ones had."""
    from shapely.geometry import shape
    out = []

    def rank(f):
        v = (f.get("properties") or {}).get(value_field) if value_field else None
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else float("-inf")
    feats = col.get("features") or []
    if any("_sk" in (f.get("properties") or {}) for f in feats):                    # labels.priority_field has ordered them (name_order)
        order = {id(f): (f.get("properties") or {}).get("_sk", len(feats)) for f in feats}
    else:
        order = {id(f): i for i, f in enumerate(sorted(feats, key=rank, reverse=True))} if value_field else {}
    for f in col.get("features") or []:
        v = (f.get("properties") or {}).get(field)
        if v is None or str(v).strip() == "":
            continue
        try:
            g = shape(f["geometry"])
        except Exception:  # noqa: BLE001 - a feature that does not read is not labelled
            continue
        if g.is_empty:
            continue
        p = area_label_point(g)
        out.append({"type": "Feature", "properties": {field: v, **({"_c": c} if (c := f["properties"].get("_c")) else {}), **({"_sk": order[id(f)]} if order else {})},
                    "geometry": {"type": "Point", "coordinates": [round(p.x, 5), round(p.y, 5)]}})
    return {"type": "FeatureCollection", "features": out}


def search_index(col: dict, field: str) -> dict:
    """A compact search index for a tiled layer: the field's text and a point on each feature."""
    import shapely
    from shapely.geometry import shape
    t, x, y = [], [], []
    for f in col["features"]:
        v = f["properties"].get(field)
        if v is None:
            continue
        g = shape(f["geometry"])
        p = g if g.geom_type == "Point" else shapely.point_on_surface(g)
        t.append(str(v))
        x.append(round(p.x, 5))
        y.append(round(p.y, 5))
    return {"t": t, "x": x, "y": y}


def search_index_packed(col: dict, field: str) -> tuple[str, int, int]:
    """1.0.0 (TODO M14): the search index of a very large tiled layer, packed: a little-endian header (count, text bytes), the texts joined by
    U+001F (padded to 4 bytes), then the longitudes and latitudes as int32 at 1e-5 degree; gzip, then base64 for a <script> block. The page
    unpacks it with the browser's DecompressionStream. -> (base64 text, entries, packed bytes)."""
    import gzip
    import struct
    import numpy as np
    si = search_index(col, field)
    txt = "\x1f".join(s.replace("\x1f", " ") for s in si["t"]).encode("utf-8")
    txt += b"\0" * ((4 - len(txt) % 4) % 4)
    xs = np.round(np.asarray(si["x"], float) * 1e5).astype("<i4")
    ys = np.round(np.asarray(si["y"], float) * 1e5).astype("<i4")
    raw = struct.pack("<II", len(si["t"]), len(txt)) + txt + xs.tobytes() + ys.tobytes()
    gz = gzip.compress(raw, 6, mtime=0)
    return base64.b64encode(gz).decode("ascii"), len(si["t"]), len(gz)


# ---------------------------------------------------------------------------------------------------------------- assemble
CSS = """
*,*::before,*::after{box-sizing:border-box}
[hidden]{display:none!important}
html,body{margin:0;height:100%;background:@@background@@;color:@@label@@;font-family:Inter,system-ui,sans-serif;font-size:14px;line-height:1.4}
body{overflow:hidden}
#gm-map{position:absolute;inset:0;background:@@water@@}
#gm-fallback{position:absolute;inset:0;margin:0;background:@@background@@;display:flex;align-items:center;justify-content:center}
#gm-fallback img{max-width:100%;max-height:100%}
.gm-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.gm-found{position:absolute;left:0;top:0;width:30px;height:30px;border-radius:50%;border:3px solid @@emphasis@@;box-shadow:0 0 0 2px @@legend_bg@@,inset 0 0 0 2px @@legend_bg@@;
  pointer-events:none;z-index:650}
.gm-mc{display:flex;align-items:center;justify-content:center;border-radius:50%;border:1.5px solid;font:600 11px Inter,system-ui,sans-serif;opacity:.92}
.leaflet-marker-icon.gm-mc-icon,.leaflet-marker-icon.gm-shape-icon{background:none;border:0}

.gm-lg li{display:flex;align-items:center;gap:8px;font-size:12px;padding:1px 0}
.gm-lb{font-variant-numeric:tabular-nums}
.gm-ct{margin-left:auto;display:flex;align-items:center;gap:4px;font-size:11px;font-variant-numeric:tabular-nums;opacity:.85}
.gm-ct-bar{display:inline-block;height:6px;background:currentColor;opacity:.45;border-radius:1px}
.gm-lg-title{margin:0 0 6px}
.gm-sw{width:22px;height:12px;border:1px solid;flex:none}
.gm-sw.gm-hex{width:14px;height:12px;border:0;clip-path:polygon(25% 0,75% 0,100% 50%,75% 100%,25% 100%,0 50%)}
.gm-sw.gm-sq{width:12px;height:12px}
.gm-ln{width:22px;border-top-width:3px;flex:none}
.gm-pt{border:1px solid;flex:none;display:inline-block}
.gm-note{margin:2px 0 0;font-size:11px}
.gm-kdim{display:inline-flex;flex:none;align-items:center}
.gm-ramp{width:220px;max-width:100%;margin:2px 8px 4px}.gm-ramp-bar{height:12px;border:1px solid @@legend_frame@@}
.gm-ramp-lbs{position:relative;height:16px;font-size:11px;font-variant-numeric:tabular-nums}.gm-ramp-lb{position:absolute;top:2px;transform:translateX(-50%);white-space:nowrap}
.gm-zoomnote{display:none}.gm-offzoom .gm-zoomnote{display:block}.gm-turns.gm-offzoom ul,.gm-turns.gm-offzoom .gm-ramp{display:none}
.gm-lg-img{display:block;max-width:200px;max-height:150px;object-fit:contain;object-position:left top}.gm-lg-failed .gm-lg-img,.gm-lg-failed ul,.gm-lg-failed .gm-ramp{opacity:.35}.gm-lg-failnote{font-size:11px;margin:4px 0 0}#gm-toasts{position:absolute;z-index:50;left:12px;bottom:36px;width:min(360px,calc(100% - 80px));display:flex;flex-direction:column;gap:4px;pointer-events:none}@media (max-width:639px){.gm-lg-img{max-height:110px}}.gm-sw-img{width:16px;height:16px;flex:none;object-fit:contain}.gm-bv{display:inline-block;font-size:11px;margin:2px 0 4px}.gm-bv-body{display:flex;align-items:stretch;gap:4px}.gm-bv-yl{display:flex;flex-direction:column;justify-content:space-between;text-align:right;font-variant-numeric:tabular-nums}.gm-bv-g{display:grid;gap:1px}.gm-bv-c{width:18px;height:18px;display:block}.gm-bv-xl{display:flex;justify-content:space-between;font-variant-numeric:tabular-nums;margin-left:var(--gm-bv-yl,26px)}.gm-bv-xt,.gm-bv-yt{font-weight:600}
.gm-conf{position:absolute;z-index:850;top:0;left:50%;transform:translateX(-50%);background:@@status_danger@@;color:@@conf_ink@@;font-weight:700;font-size:12px;letter-spacing:.04em;padding:3px 14px;border-radius:0 0 6px 6px}
.gm-banner{margin:0;padding:6px 10px;background:@@legend_bg@@;color:@@label@@;border:1px solid @@status_warning@@;border-left-width:4px;border-radius:4px;font-size:12px;pointer-events:auto}
.gm-popup{font-family:Inter,system-ui,sans-serif;font-size:13px}
.gm-faint path.gm-bundled{stroke-opacity:.45}
.gm-name-icon{background:none;border:0;pointer-events:none}
.gm-ptr{background:none;border:0}
.gm-name{position:absolute;white-space:nowrap;font-family:Inter,system-ui,sans-serif;font-size:11px;line-height:1;color:@@label@@;pointer-events:none;
  text-shadow:0 0 2px @@land@@,0 0 2px @@land@@,0 0 3px @@land@@,0 0 3px @@land@@,0 0 4px @@land@@}
.gm-name-dot{position:absolute;left:-2px;top:-2px;width:4px;height:4px;border-radius:50%;background:@@admin_label@@}
.gm-name-capital .gm-name-dot{left:-3.5px;top:-3.5px;width:5px;height:5px;background:@@legend_bg@@;border:1.5px solid @@label@@}
.gm-name-text{position:absolute;left:6px;top:-6px}
.gm-name-capital .gm-name-text{font-weight:700;text-transform:uppercase;letter-spacing:.06em;font-size:12px}
.gm-name-city .gm-name-text{font-weight:700;font-size:12px}
.gm-name-village .gm-name-text{font-size:10px}
.gm-name-hood .gm-name-text{left:auto;top:auto;transform:translate(-50%,-50%);font-size:10px;text-transform:uppercase;letter-spacing:.1em}
.gm-name-asis .gm-name-text{text-transform:none;letter-spacing:.02em}
.gm-name-water .gm-name-text,.gm-name-admin .gm-name-text{left:auto;top:auto;transform:translate(-50%,-50%)}
.gm-name-water .gm-name-text{color:@@water_label@@;font-style:oblique 12deg}
.gm-name-admin .gm-name-text{color:@@admin_label@@;font-weight:500;text-transform:uppercase;letter-spacing:.16em}
.gm-name-on .gm-name-text{color:@@label@@}
.gm-hidden{visibility:hidden!important}
.leaflet-tooltip.gm-elev{background:none;border:0;box-shadow:none;padding:0;font-family:Inter,system-ui,sans-serif;font-size:10px;color:@@label@@;text-shadow:0 0 2px @@land@@,0 0 2px @@land@@}
.leaflet-tooltip.gm-elev::before{display:none}
.leaflet-tooltip.gm-flabel{background:none;border:0;box-shadow:none;padding:0 0 0 2px;font-family:Inter,system-ui,sans-serif;font-size:11px;font-weight:600;color:@@label@@;
  text-shadow:0 0 2px @@land@@,0 0 2px @@land@@,0 0 3px @@land@@,0 0 3px @@land@@;pointer-events:none}
.leaflet-tooltip.gm-flabel::before{display:none}
.leaflet-tooltip.gm-flabel-lt{color:@@background@@;text-shadow:0 0 2px @@label@@,0 0 3px @@label@@}
.gm-popup dl{margin:4px 0 0;display:grid;grid-template-columns:auto 1fr;gap:2px 10px}
.gm-popup dt{font-weight:600}.gm-live-info dt{text-transform:capitalize}.gm-popup dd{margin:0;font-variant-numeric:tabular-nums}
.leaflet-container{background:@@water@@;color:@@label@@;font-family:Inter,system-ui,sans-serif}
.leaflet-container a{color:@@emphasis@@}
.leaflet-control-scale-line{background:@@legend_bg@@;color:@@label@@;border-color:@@frame@@;font-size:11px}
.leaflet-popup-content-wrapper,.leaflet-popup-tip{background:@@legend_bg@@;color:@@label@@;box-shadow:0 1px 4px @@frame@@}
.leaflet-container .leaflet-popup-close-button{color:@@label@@}
.maplibregl-map{font-family:Inter,system-ui,sans-serif}
.maplibregl-ctrl-scale{background:@@legend_bg@@;color:@@label@@;border-color:@@frame@@;font-size:11px}
.maplibregl-ctrl-scale.gm-scale-mid::after{content:" across mid-view"}
.maplibregl-popup-content{background:@@legend_bg@@;color:@@label@@;box-shadow:0 1px 4px @@frame@@;font-family:Inter,system-ui,sans-serif;padding:10px 12px}
.maplibregl-popup-anchor-top .maplibregl-popup-tip,.maplibregl-popup-anchor-top-left .maplibregl-popup-tip,.maplibregl-popup-anchor-top-right .maplibregl-popup-tip{border-bottom-color:@@legend_bg@@}
.maplibregl-popup-anchor-bottom .maplibregl-popup-tip,.maplibregl-popup-anchor-bottom-left .maplibregl-popup-tip,.maplibregl-popup-anchor-bottom-right .maplibregl-popup-tip{border-top-color:@@legend_bg@@}
.maplibregl-popup-anchor-left .maplibregl-popup-tip{border-right-color:@@legend_bg@@}.maplibregl-popup-anchor-right .maplibregl-popup-tip{border-left-color:@@legend_bg@@}
.maplibregl-popup-close-button{color:@@label@@;font-size:18px;width:28px;height:28px}
#gm-map-b{position:absolute;inset:0}
#gm-ctl-host{position:absolute;inset:0;pointer-events:none;z-index:792}
#gm-compare{position:absolute;z-index:790;top:0;bottom:var(--gm-bottom,0px);width:0;left:50%;border-left:2px solid @@emphasis@@;touch-action:none}
#gm-compare button{position:absolute;top:30%;left:-23px;width:44px;height:44px;margin-top:-22px;border:1px solid @@emphasis@@;border-radius:6px;background:@@legend_bg@@;color:@@label@@;
  font:inherit;font-size:14px;font-weight:700;cursor:ew-resize;touch-action:none}
.gm-cmp-tag{position:absolute;z-index:791;top:calc(30% + 30px);margin:0;max-width:40vw;padding:2px 8px;font-size:11px;font-weight:600;background:@@legend_bg@@;
  color:@@label@@;border:1px solid @@legend_frame@@;border-radius:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;pointer-events:none}
#gm-cmp-tag-l{right:calc(50% + 8px)}#gm-cmp-tag-r{left:calc(50% + 8px)}
@media (max-width:600px){.gm-cmp-tag{top:auto;bottom:calc(var(--gm-bottom,0px) + 64px)}}  /* 5.24.5 (run 13, item 39): on a phone the date tags sat on the floating legend */
.gm-link-popup .maplibregl-popup-content{padding:8px 10px}
.gm-link-pop strong{display:block;margin:0 26px 4px 0}
.gm-profile{display:block;width:min(600px,84vw);height:auto}
.gm-lg-profile{margin:10px 12px 4px}.gm-lg-profile h3{margin:0 0 4px;font-size:13px}.gm-lg-profile .gm-profile{width:100%;cursor:zoom-in}  /* 5.25.2 (run 15, item 44.19): the one link's chart under the legend */
.gm-profile.gm-profile-big{position:fixed;z-index:60;left:50%;top:50%;transform:translate(-50%,-50%);width:min(960px,96vw);background:@@legend_bg@@;border:1px solid @@legend_frame@@;border-radius:6px;box-shadow:0 2px 16px @@frame@@;cursor:zoom-out}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
@page{size:landscape;margin:10mm}@media print{
  html,body{height:auto;overflow:visible}
  #gm-root{height:auto;-webkit-print-color-adjust:exact;print-color-adjust:exact}
  #gm-banners,#gm-toasts,#gm-measure,#gm-compare button{display:none!important}
  #gm-root.gm-story-page{display:none!important}
  #gm-story-print{display:block!important;font-size:11pt}#gm-story-print h1{font-size:20pt;margin:0 0 4mm}
  .gm-pch{break-inside:avoid;page-break-inside:avoid;margin:0 0 8mm}.gm-pch h2{font-size:14pt;margin:0 0 3mm}
  .gm-pch img{display:block;width:100%;max-height:150mm;object-fit:contain;margin:0 0 3mm}
}
#gm-root{position:relative;width:100%;height:100vh;height:100dvh;background:@@water@@;font-family:Inter,system-ui,sans-serif}
.gm-lg ul,#gm-layer-list,#gm-base-list{list-style:none;margin:0;padding:0}
.gm-banner{margin:0;padding:6px 10px;background:@@legend_bg@@;color:@@label@@;border:1px solid @@status_warning@@;border-left-width:4px;border-radius:4px;font-size:12px;pointer-events:auto}
.maplibregl-ctrl-bottom-left,.leaflet-bottom.leaflet-left{left:var(--gm-bl,var(--gm-bl0,8px))!important;bottom:var(--gm-sb,8px)!important}
#gm-root:has(#gm-brand){--gm-bl0:40px}  /* 5.25.2 (run 15, item 44.22): before the frame lays out the bottom row, the scale bar sat under the logo */
.maplibregl-ctrl-bottom-left .maplibregl-ctrl,.leaflet-bottom.leaflet-left .leaflet-control{margin:0!important;float:none}
#gm-story-print{display:none}
"""


def build_css(t: dict) -> str:
    css = CSS
    import map_render as mr
    import classify as cf
    danger = cfd.token_color(t)          # 5.24.0 (audit PAR-15): the banner in the danger status, as on print (it was the emphasis colour here)
    vals = {"background": t["background"], "label": t["label"], "legend_bg": t["legend_bg"], "legend_frame": t["legend_frame"], "frame": t["frame"],
            "emphasis": t["emphasis"], "water": t["water"], "land": t["land"], "status_warning": t["status"]["warning"],
            "status_danger": danger, "conf_ink": cf.text_on(danger, t["label"], t["background"]),
            "water_label": mr.water_label_color(t, quiet=True), "admin_label": mr.admin_label_color(t)[0]}
    for k, v in vals.items():
        css = css.replace(f"@@{k}@@", v)
    assert "@@" not in css
    return css


# 1.9.0: the Inter range files a page adds beside Latin when its names are written in Greek or Cyrillic (the browser takes each only for
# the characters in its unicode-range, so the page's own text and controls stay on the Latin file)
INTER_SCRIPT_FACES = {"Grek": (("inter-greek-wght-normal.woff2", "U+0370-03FF"), ("inter-greek-ext-wght-normal.woff2", "U+1F00-1FFF")),
                      "Cyrl": (("inter-cyrillic-wght-normal.woff2", "U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116"),
                               ("inter-cyrillic-ext-wght-normal.woff2", "U+0460-052F,U+1C80-1C88,U+20B4,U+2DE0-2DFF,U+A640-A69F,U+FE2E-FE2F"))}


def inter_face(scripts=()) -> str:
    d = gc.plugin_root() / "assets" / "fonts" / "inter"
    b = base64.b64encode((d / "inter-latin-wght-normal.woff2").read_bytes()).decode("ascii")
    out = ("@font-face{font-family:Inter;font-style:normal;font-weight:100 900;font-display:swap;"
           f"src:url(data:font/woff2;base64,{b}) format('woff2')}}")
    for sc in sorted(set(scripts) & set(INTER_SCRIPT_FACES)):
        for name, rng in INTER_SCRIPT_FACES[sc]:
            b = base64.b64encode((d / name).read_bytes()).decode("ascii")
            out += ("@font-face{font-family:Inter;font-style:normal;font-weight:100 900;font-display:swap;"
                    f"src:url(data:font/woff2;base64,{b}) format('woff2');unicode-range:{rng}}}")
    return out


# ---------------------------------------------------------------------------------------------------------------- 1.4.0: style packs
def _web_fonts(plan) -> bool:
    st = getattr(plan, "style", None)
    return st is not None and st.fonts != "brand" and st.web in ("full", "palette-and-fonts")


@functools.lru_cache(maxsize=16)
def _face_woff2(path: str) -> str:
    """A pack face as WOFF2 for a web page (the whole font: popups show data the page cannot know in advance)."""
    import io
    from fontTools.ttLib import TTFont
    f = TTFont(path)
    f.flavor = "woff2"
    buf = io.BytesIO()
    f.save(buf)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def page_fonts(plan) -> str:
    """The page's @font-face: Inter, and the style pack's faces when its web level carries fonts (full, palette-and-fonts)."""
    scripts = getattr(plan, "web_name_scripts", ())            # set while the names were chosen (names_collection)
    if not _web_fonts(plan):
        return inter_face(scripts)
    import map_style
    st = plan.style
    out, seen = [inter_face(scripts)], set()                # Inter stays for the map engine's own labels and controls
    for r in map_style.ROLES:
        f = st.type.get(r) or st.type.get("body")
        if f is None or f.get("brand") or (f["family"], f.get("style")) in seen:
            continue
        seen.add((f["family"], f.get("style")))
        out.append(f"@font-face{{{map_style.FF}:'{f['family']}';font-style:{f.get('style', 'normal')};font-weight:100 900;font-display:swap;"
                   f"src:url(data:font/woff2;base64,{_face_woff2(f['file'])}) format('woff2')}}")
    return "".join(out)


def pack_css(plan, css: str) -> str:
    """The page's CSS with the pack's body face in place of Inter (its title face on the title, its label face on the names)."""
    if not _web_fonts(plan):
        return css
    import map_style
    st = plan.style
    body = st.type.get("body") or {}
    fam = "Inter" if (not body or body.get("brand")) else body["family"]
    gen = body.get("generic") or "sans-serif"
    css = css.replace("font-family:Inter,system-ui,sans-serif", f"{map_style.FF}:'{fam}',{gen}")
    extra = []
    for r, sel in (("title", ".gm-title,#gm-title,h1"), ("label", ".gm-name,.leaflet-tooltip.gm-flabel")):
        f = st.type.get(r)
        if f and not f.get("brand"):
            extra.append(f"{sel}{{{map_style.FF}:'{f['family']}',{f.get('generic') or 'serif'};font-style:{f.get('style', 'normal')}}}")
    return css + "".join(extra)


def pack_web_findings(plan) -> list[dict]:
    """MAP-STYLE-008 WARN: what of the pack a web page cannot carry (its `web:` level; ornaments and treatments are print only)."""
    st = getattr(plan, "style", None)
    if st is None or st.is_default:
        return []
    left = []
    if st.fonts != "brand" and not _web_fonts(plan):
        left.append("its fonts (web level " + st.web + ")")
    if st.fonts != "brand" and _web_fonts(plan) and (st.type.get("label") or {}).get("file"):
        import webmap_maplibre as wml_
        if wml_.pack_stack(st) is None:                              # 1.10.0: a pack with glyph files (glyphs/) labels in its own face
            left.append("its label face on labels the vector map engine draws (they stay in Inter: the pack has no glyphs/ folder for it)")
    orn = [k for k, v in st.elements.items() if k != "callouts" and v and not (isinstance(v, dict) and v.get("style") == "single")]
    if orn:
        left.append("the ornaments (" + ", ".join(sorted(orn)) + ")")
    tr = [k for k in (getattr(plan, "treatments", None) or {}) if k != "category_patterns"]
    if tr:
        left.append("the treatments (" + ", ".join(sorted(tr)) + ")")
    if not left:
        return []
    return [finding("MAP-STYLE-008", "WARN", f"the web page carries the {st.id} pack's palette" + (" and fonts" if _web_fonts(plan) else "")
                    + " but not " + "; ".join(left) + ": those are print only")]


def vendor(name: str, folder: str = "leaflet") -> str:
    return (gc.plugin_root() / "vendor" / folder / name).read_text(encoding="utf-8")


def asset_web(name: str) -> str:
    return (gc.plugin_root() / "assets" / "web" / name).read_text(encoding="utf-8")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def today() -> dt.date:
    import map_render as mr
    return mr.today()


def _page_basemaps(audience, cfg, env, findings, plan, rl, spec_in, spec_path):
    """build_page, stage 2 (1.9.0): the basemaps, each through the tile registry: terms, keys, attribution, the relief under the page. Split from build_page() unchanged."""
    # ---- basemap(s) through the registry
    entries = [e for e in rl.all_entries("all") if e.get("type") == "basemap-provider"]
    chosen = []
    asked = spec_in.get("basemap") or {}                                # the spec as written: plan.spec has the static fallback's bundled basemap
    for name in requested_providers(spec_in, cfg):
        mine = name == asked.get("provider")
        # 5.23.0 (map-types spec T4): basemap.treatment night takes the provider's own dark style where its entry lists one
        r = tr.resolve(name, entries, style=(asked.get("style") or map_look.night_style(asked, tr.entry_for(name, entries))) if mine else None, audience=audience, env=env,
                       terms_acknowledged=bool(asked.get("terms_acknowledged")), source=asked.get("source") if mine else None,
                       base_dir=Path(spec_path).parent, time=asked.get("time") if mine else None)
        findings += r["findings"]
        if not r["ok"]:
            continue
        chosen.append((name, r))
    base_defs = []
    for name, r in list(chosen):
        if r.get("wordmark") and r.get("entry") not in WORDMARKS:     # a provider that requires its logo, and no source of it we know: not used
            findings.append(finding("MAP-WEB-011", "BLOCK", f"{r['title']} requires its logo on the map and this page has no source for it; use another basemap"))
            chosen.remove((name, r))
    for name, r in chosen:
        if r["mode"] == "tiles":
            off = int(r.get("zoom_offset") or 0)
            native_max = int(r["max_zoom"]) - off           # in the page's zoom numbering: 512 tiles (offset -1) reach one zoom further
            base_defs.append({"id": name, "mode": "tiles", "title": r["title"], "url": r["url"], "attribution": r["attribution"],
                              "nativeMaxZoom": native_max, "nativeMinZoom": max(0, int(r.get("min_zoom") or 0) - off), "zoomOffset": off,
                              "maxZoom": native_max + OVERZOOM_LEVELS, "tileSize": r["tile_size"], "host": r["hosts"][0], "entry": r["entry"], "rev": r.get("rev"),
                              "wordmark": WORDMARKS.get(r["entry"]) if r.get("wordmark") else None})
            how = map_look.tile_treatment(plan.spec, getattr(plan, "look", "classic"))
            if how != "none":                              # 0.22.0: the print's tile treatment (grey, then a share of the land colour under it)
                desat, toward = map_look.TILE_TREATMENT[how]
                base_defs[-1]["treatment"] = {"grayscale": desat, "opacity": round(1 - toward, 2)}
                if how == "night" and "dark" not in str(r.get("style") or "").lower():
                    base_defs[-1]["treatment"]["brightness"] = map_look.NIGHT_GAIN      # 5.23.0 (T4): darkened, as the print's night ground
        elif r["mode"] in ("vector", "vector-file"):
            mz = int(r.get("max_zoom") or 15)
            base_defs.append({"id": name, "mode": r["mode"], "title": r["title"], "url": r.get("url"), "attribution": r["attribution"],
                              "nativeMaxZoom": mz, "nativeMinZoom": 0, "zoomOffset": 0, "maxZoom": min(DEFAULT_MAX_ZOOM + 2, mz + 4), "tileSize": 512,
                              "host": (r.get("hosts") or [None])[0], "entry": r["entry"], "rev": r.get("rev"), "file": r.get("file")})
            if r["mode"] == "vector-file":                 # 1.10.0: the file's own tile schema decides the page's basemap layers
                import vector_ground as vgr
                try:
                    vi = vgr.inspect(r["file"])
                except vgr.VectorGroundError:
                    vi = {"schema": None, "layers": []}
                base_defs[-1]["schema"] = vi["schema"]
                if vi["schema"] is None:
                    findings.append(finding("MAP-WEB-011", "WARN", f"the basemap file {Path(r['file']).name} is not in a tile schema the page styles (Protomaps, "
                                            f"OpenMapTiles, Shortbread); its layers are {', '.join(vi['layers'][:10]) or 'none'}, so the basemap may draw nothing"))
    return base_defs, entries, findings


def base_entry(b: dict, entries: list[dict]) -> dict:
    """The library entry of a page's background; a person's own tile address stands on the credit it was given with."""
    e = next((x for x in entries if x.get("id") == b.get("entry")), None)
    return e or {"id": b["id"], "source": {"publisher": b.get("title")}, "provider": {"attribution_html": b.get("attribution")},
                 "license": {"class": "attribution", "attribution_text": html.unescape(re.sub(r"<[^>]+>", "", str(b.get("attribution") or "")))}, "delivery": {"mode": "tiles"}}


def _page_layers(cfg, ctl, findings, live_specs, notes, pfields, plan, s3, spec, spec_path, t, w3, wlv):
    """build_page, stage 3 (1.9.0): the data layers in draw order: each collection, its popups, legend block and layer definition; live layers. Split from build_page() unchanged."""
    # ---- layers
    label_by_layer = {lb.get("layer"): lb.get("field") for lb in (spec.get("labels") or []) if isinstance(lb, dict)}
    first_by = {lb.get("layer"): lb["priority_field"] for lb in (spec.get("labels") or []) if isinstance(lb, dict) and lb.get("priority_field")}
    collections: dict[str, dict] = {}
    flat_links: list[str] = []                       # 1.0.0: line-of-sight layers on a flat page (their profiles go in the popups)
    defs: list[dict] = []
    blocks: list[dict] = []
    # 5.24.0 (spec one-contract W6; audit PAR-01; decision D1): the page tested for client-confidential alone, so an internal or
    # restricted-license layer went into the page as if public (downloadable, indexed, no banner) while the data package refused it.
    # Every layer that is not public is listed, and what each class may do on a page is read from the one table (confidentiality.py)
    conf = cfd.layers(plan)
    non_ctx = [l for l in plan.layers if l.role != "context"]
    search_field = cfg["search_field"] or next((label_by_layer.get(l.id) for l in non_ctx if label_by_layer.get(l.id)), None) or \
        next((c for l in non_ctx for c in ("NAME", "name", "NAMELSAD") if c in l.gdf.columns), None)
    tcfg = dict(cfg["time"] or {})
    time_layers = {l.id: l.spec["time_field"] for l in plan.layers if l.spec.get("time_field")}
    if tcfg and not time_layers and tcfg.get("field"):
        time_layers = {l.id: tcfg["field"] for l in non_ctx if l.kind != "raster" and tcfg["field"] in l.gdf.columns}
    if not tcfg and time_layers and (spec.get("webmap") or {}).get("time") is not False:
        # 5.25.11 (run 17, item 50 issue ap): a layer's time_field alone drew every period stacked on one another with no slider; the slider
        # needed a webmap.time block. A time_field is the page's time (webmap.time: false keeps every period drawn at once)
        tcfg = {"auto": True}
        notes.append(f"time slider: from the time_field of {', '.join(sorted(time_layers))} (webmap.time: false draws every period at once)")
    images = 0
    for b in plan.basemap:                           # relief: the same shading as the print map, warped to Web Mercator, under every layer (M12)
        if b.get("kind") != "hillshade":
            continue
        # 5.25.11 (run 18, issues 53-7 and 54-21): the relief's picture ended in a straight cut where a taller view (a tablet, a phone) passed
        # the print window; it eases out at its edge like a raster's
        import map_raster as _mrr
        ov = raster_overlay(b["image"], relief_web_colors(plan.spec), fade_border=_mrr.EDGE_FADE_FRAC, plan=plan)
        if ov["downsampled"]:
            notes.append(f"relief: the page carries the shading at {ov['width']} x {ov['height']} px (the print picture is larger)")
        if ov.get("colors"):
            notes.append(f"relief: a {ov['colors']}-colour palette picture on the page ({ov['bytes'] / 1e6:.1f} MB; webmap.relief_colors: 0 keeps every colour)")
        defs.append({"id": f"relief-{b.get('layer_id')}", "alias": b.get("layer_id"), "title": "Relief", "kind": "image", "role": "hillshade", "visible": True, "style": {}, "popup": None,
                     "searchable": False, "downloadable": False, "context": False, "url": ov["url"], "bounds": ov["bounds"], "opacity": float(b["image"].get("opacity", 0.35)),
                     "slider": False, "pane": "gm-relief", **({"cap": ov["cap"]} if ov.get("cap") else {})})
        collections[f"relief-{b.get('layer_id')}"] = {"type": "FeatureCollection", "features": []}
        images += 1
    raster_keys: set = set()
    for l in mp.draw_order(plan.layers):             # the page adds layers in this order: the context pack under the data
        if getattr(l, "legend_only", False):         # 1.14.0: keyed in the legend, not drawn (no eye: there is nothing to hide)
            if l.legend_block:
                blocks.append({**l.legend_block, "layer": ""})
            continue
        if l.kind == "raster":                       # a raster layer: the print picture warped to Web Mercator as an image overlay with an opacity slider (M12)
            im = (l.raster or {}).get("image")
            if not im:
                continue
            import map_raster as _mrr
            ov = raster_overlay(im, fade_border=0.0 if im.get("edge") == "hard" else _mrr.EDGE_FADE_FRAC, plan=plan)   # 5.25.11: no straight cut where a view passes it
            if ov["downsampled"]:
                notes.append(f"layer '{l.id}': the page carries the picture at {ov['width']} x {ov['height']} px (the print picture is larger)")
            defs.append({"id": l.id, "title": l.title, "kind": "image", "role": l.role, "visible": l.spec.get("visible", True) is not False, "style": {},
                         "popup": None, "searchable": False, "downloadable": False, "context": False, "url": ov["url"], "bounds": ov["bounds"],
                         "opacity": float(im.get("opacity", 1.0)), "slider": bool(ctl["opacity"]), "pane": "gm-raster", **({"cap": ov["cap"]} if ov.get("cap") else {})})
            collections[l.id] = {"type": "FeatureCollection", "features": []}
            images += 1
            if l.legend_block:
                # 5.24.5 (run 13, item 39): two pictures with the same classes (a swipe's February and April) gave two identical keys side by side;
                # one key serves both
                sig = json.dumps({k: v for k, v in l.legend_block.items() if k != "layer"}, sort_keys=True, default=str)
                if sig not in raster_keys:
                    raster_keys.add(sig)
                    blocks.append(l.legend_block)
            continue
        style, px = layer_style(plan, l)
        extra, d3, xst = {}, None, None
        if s3 and l.spec.get("extrude") and l.kind == "polygon":
            try:
                hs, bs, xnotes, xst = w3.extrude_heights(l.id, l.spec["extrude"], l.gdf)
            except w3.Web3DError as ex:
                raise mp.PlanError(str(ex), gc.EXIT_USAGE) from None
            extra, d3 = {"_h": hs, "_b": bs}, "extrude"             # MAP-WEB-024 reads the heights back from the page (web_lint.check_3d)
            notes += xnotes
            mom = (l.spec["extrude"] or {}).get("moments")
            if mom:                                           # 1.19.0: values per moment, for a timeline grow: block
                miss = [c for c in mom if c not in l.gdf.columns]
                if miss:
                    raise mp.PlanError(f"layer '{l.id}': extrude.moments names {', '.join(miss)}, which are not fields of the layer", gc.EXIT_USAGE)
                import numpy as np
                import pandas as pd
                arr = np.column_stack([pd.to_numeric(l.gdf[c], errors="coerce").fillna(0).to_numpy(dtype=float) for c in mom])
                for j_ in range(arr.shape[1]):                 # one scalar per moment (_m0 .. _mN): vector tiles carry no arrays
                    extra[f"_m{j_}"] = [round(float(v), 3) for v in arr[:, j_]]
                notes.append(f"layer '{l.id}': {len(mom)} moments per block for a timeline grow: block ({', '.join(mom[:3])}{', ...' if len(mom) > 3 else ''})")
        elif s3 and l.spec.get("mast") and l.kind == "point":
            try:
                hs = w3.mast_heights(l.id, l.spec["mast"], l.gdf)
            except w3.Web3DError as ex:
                raise mp.PlanError(str(ex), gc.EXIT_USAGE) from None
            extra, d3 = {"_h": hs}, "mast"
        elif s3 and l.kind == "line" and w3.los_op(l) is not None and "a" in l.gdf.columns:
            d3 = "links"
        elif l.kind == "line" and w3.los_op(l) is not None and "a" in l.gdf.columns:
            flat_links.append(l.id)                 # 1.0.0 (TODO M15): a flat MapLibre page gives its links their profile charts too
        keep_more = list(pfields) + (["a", "b", "status", "verdict", "h_a_m", "h_b_m", "length_m"] if d3 == "links" or l.id in flat_links else [])
        import map_types                                     # 5.23.0 (map-types spec T2, T5): a chart or an arrow per feature, as one SVG
        extra, more_f, mt_f = map_types.web_extra(plan, l, style, extra)
        keep_more += more_f
        findings += mt_f
        rank_f = first_by.get(l.id)                          # 5.27.0 (first pass): labels.priority_field, read by the print only
        col, pop = layer_collection(plan, l, label_by_layer.get(l.id), px, time_layers.get(l.id), extra=extra, extra_fields=keep_more + ([rank_f] if rank_f else []))
        name_order(col, rank_f, keep=rank_f in [*pop["fields"], pop["title"], *pop.get("parts", []), *keep_more, l.value_field, label_by_layer.get(l.id)])
        collections[l.id] = col
        pv_ = l.spec.get("provenance") or {}                 # 5.24.0 (audit PAR-10): the data package's gate (licences.layer_gate) decides
        redistribute = pv_["redistribute_ok"] if "redistribute_ok" in pv_ else licences.layer_gate(pv_.get("license"), l.entry)["ok"]
        d = {"id": l.id, "title": l.title, "kind": l.kind, "role": l.role, "visible": l.spec.get("visible", True) is not False, "style": style,
             "popup": pop if (pop["fields"] or pop["title"] or pop.get("heading")) and cfd.requires(l, "popups") and l.spec.get("popup") is not False else None,
             **({"quiet": True} if l.spec.get("popup") is False else {}),      # popup: false: a click goes to what lies under the layer
             "searchable": l.role != "context" and bool(search_field and search_field in l.gdf.columns) and bool(cfd.requires(l, "search_index")),
             "downloadable": l.role != "context" and bool(cfd.requires(l, "page_download")) and redistribute, "context": l.role == "context",
             "slider": bool(ctl["opacity"]) and l.role != "context",
             "credit": layer_credit(plan, l)}
        if l.kind == "point" and l.spec.get("thin") is True:
            # 5.27.0 (first pass 5-33): `thin: true` was taken and nothing said what a page does instead
            notes.append(f"layer '{l.id}': thin: true thins the print map; the page holds every point, gathered in clusters or tiles until they stand apart")
        if isinstance(l.spec.get("zoom_range"), dict) and l.spec["zoom_range"]:
            d["zoomRange"] = {k: float(v) for k, v in l.spec["zoom_range"].items() if k in ("min", "max") and v is not None}   # 5.25.14 (run 21, item 61)
        if any(f["properties"].get("_pe") for f in col["features"]):
            d["poleEdges"] = True               # 5.25.11 (an): the fill and the outline of an area round a pole are separate features
        if l.id in time_layers:
            d["time"] = True
            if str(l.spec.get("_time_mode") or "") == "before":
                d["timeMode"] = "before"            # 5.23.0: a cube's faint copy shows the periods under the lit one (space_time.web_edit)
        if d3:
            d["d3"] = d3
        if d3 == "extrude" and any(isinstance(o, dict) and str(o.get("op")).lower() == "space_time_bins" for o in l.spec.get("ops") or []):
            d["time_axis"] = True               # 5.23.0 (map-types spec T9): a space-time cube's heights are time, not metres of building
        if d3 == "extrude" and (l.spec.get("extrude") or {}).get("moments"):
            d["moments"] = len(l.spec["extrude"]["moments"])
            if l.cls is not None and getattr(l.cls, "kind", "") != "categorical" and l.colors and len(l.cls.edges) > 2:
                # 1.20.0: the classes recoloured as the values grow: each block takes the class of its value at that moment (the moments
                # must count what value_field counts)
                d["moment_classes"] = {"edges": [float(e) for e in l.cls.edges[1:-1]], "colors": list(l.colors)}
        if d3 == "extrude" and (l.spec.get("extrude") or {}).get("per_unit_m") is not None:
            d["per_unit_m"] = float(l.spec["extrude"]["per_unit_m"])          # 1.19.0: a bar chart; MAP-WEB-024 reads it
            if l.legend_block is not None and not l.legend_block.get("note"):
                u = (l.spec["extrude"].get("unit") or "unit").strip()
                l.legend_block = {**l.legend_block, "note": f"Height: {d['per_unit_m']:g} m per {u}"}
        if d3 == "extrude" and xst and l.legend_block is not None and not l.legend_block.get("note"):
            hn = w3.height_note(l.spec["extrude"], xst, len(l.gdf))
            if hn:                                        # 5.25.11 (run 18, issue 53-6): the reader is told which heights are guessed
                l.legend_block = {**l.legend_block, "note": hn}
        if l.role == "contour" and "elevation" in l.gdf.columns:             # index lines heavier, elevations along them at the deeper zooms (TODO M12)
            d["contour"] = {"index_stroke": l.symbol.get("index_stroke") or style["stroke"],
                            "index_weight": round(max(1.0, float(l.symbol.get("index_w_mm") or l.stroke_w_mm * 2) * PX_PER_MM), 2),
                            "labels": bool(l.symbol.get("labels", True)), "label_zoom": 12}
        defs.append(d)
        if l.role == "proportional" and l.legend_block is None and (l.spec.get("legend") or {}).get("include", True) is not False:
            b = proportional_key(plan, l, px)          # audit PAR-04: the print implementation's block, at the page's sizes; the layer's
            if b:                                      # own legend_block stays unset, so the fallback picture keys the print sizes
                blocks.append(b)
        elif l.legend_block:
            blocks.append(l.legend_block)
    # 5.22.0: the layers are drawn points last (map_plan.draw_order), but the key keeps the MapSpec's order, as on paper
    _pos = {l.id: i for i, l in enumerate(plan.layers)}
    # 5.24.3 (run day 12, i036.50): the subject's key first, then supporting, then background, as print orders it (map_render.EMPHASIS_RANK)
    import map_render as _mr
    _emph = {l.id: _mr.EMPHASIS_RANK.get(getattr(l, "emphasis", "primary"), 1) for l in plan.layers}
    blocks = sorted(blocks, key=lambda b: (_emph.get(b.get("layer"), 1), _pos.get(b.get("layer"), len(_pos))))
    live = wlv.resolve(live_specs, tokens=t, base_dir=Path(spec_path).parent, controls=ctl) if live_specs else None
    if live:                                         # pictures under the data (after the relief and rasters), vector layers on top
        findings += live["findings"]
        notes += live["notes"]
        blocks += live["blocks"]
        lr = [d for d in live["defs"] if d["raster"]]
        lv = [d for d in live["defs"] if not d["raster"]]
        for d in lr:
            d["pane"] = "gm-raster"
        imgs = [d for d in defs if d["kind"] == "image"]
        defs = imgs + lr + [d for d in defs if d["kind"] != "image"] + lv
        for d in live["defs"]:
            collections[d["id"]] = {"type": "FeatureCollection", "features": []}
        images += len(lr)
    live_defs = live["defs"] if live else []
    bdefs, bcols, brecs = bundled_background(plan)
    collections.update(bcols)
    vector_defs = [d for d in defs if d["kind"] not in ("image", "live")]
    source_counts = {d["id"]: len(collections[d["id"]]["features"]) for d in vector_defs}
    payload_features = sum(source_counts.values())
    return bdefs, blocks, brecs, collections, conf, defs, findings, flat_links, images, label_by_layer, live, live_defs, notes, payload_features, search_field, source_counts, tcfg, time_layers, vector_defs


def _page_engine_view(base_defs, cfg, collections, compare_cfg, ctl, defs, findings, live, live_defs, notes, payload_features, plan, s3, spec, time_cfg, vector_defs, w3, wlv, wml):
    """build_page, stage 5 (1.9.0): the engine (Leaflet or MapLibre, and why), the first view and the zoom range. Split from build_page() unchanged."""
    # ---- engine
    tiled_candidates = [d["id"] for d in vector_defs if not d["context"] and wml.needs_tiles(collections[d["id"]])]
    vector_base = any(b["mode"] in ("vector", "vector-file") for b in base_defs)
    live_mvt = [d["id"] for d in live_defs if d["live"] == "mvt"]
    globe = globe_view(plan, cfg.get("projection", "auto"))
    engine, engine_why = choose_engine(cfg["engine"], features=payload_features, tiled=tiled_candidates, vector_base=vector_base,
                                       time_on=bool(time_cfg), compare_on=bool(compare_cfg), three_d=bool(s3), story=bool(cfg["story"]), live_vector=live_mvt,
                                       links=_los_links(plan), globe=bool(globe), round_world=beside_antimeridian(_first_box(plan, spec, cfg)))
    if globe and engine == "maplibre":
        plan._web_globe = globe
        notes.append(globe["note"])
    elif globe:
        findings.append(finding("MAP-WEB-025", "WARN", f"the page would open on the globe ({globe['note']}), but it is drawn with Leaflet ({engine_why}), "
                                "which is Web Mercator only: data near the pole is cut at 85 degrees. Leave webmap.engine at auto or maplibre"))
    if engine == "maplibre":
        why_not = wml.available()
        if why_not:
            findings.append(finding("MAP-WEB-015", "WARN", f"the MapLibre engine cannot be built here ({why_not}); the page is built with Leaflet"))
            engine, engine_why = "leaflet", f"MapLibre is not available ({why_not})"
    if engine == "leaflet" and s3:
        what = [w for w, on in (("a pitch or bearing", s3["pitch_asked"] or s3["bearing"]), ("terrain", s3["terrain"]), ("extruded layers " + ", ".join(s3["extruded"]), s3["extruded"]),
                                ("masts " + ", ".join(s3["masts"]), s3["masts"])) if on]
        findings.append(finding("MAP-WEB-025", "WARN", f"3D is asked for ({'; '.join(what) or 'webmap.3d'}) but the page is drawn with Leaflet ({engine_why}), which is flat and north up: "
                                "the page is 2D. Leave webmap.engine at auto (or maplibre) for 3D", what))
        s3 = None
        for d in defs:
            d.pop("d3", None)
    if engine == "leaflet" and cfg["story"] and any(isinstance(c, dict) and ((c.get("view") or {}).get("pitch") or (c.get("view") or {}).get("bearing"))
                                                   for c in (cfg["story"].get("chapters") or [])):
        findings.append(finding("MAP-WEB-025", "INFO", "the story's chapters have a pitch or bearing, which the Leaflet page does not draw: its chapters fly flat and north up"))
    if engine == "leaflet" and live_mvt:
        findings.append(finding("MAP-SVC-043", "BLOCK", f"live vector tile layer(s) {', '.join(live_mvt)} are drawn by the MapLibre engine only; this page is built with Leaflet "
                                f"({engine_why}). Leave webmap.engine at auto or maplibre"))
    if engine == "maplibre":
        for d in live_defs:
            if d["raster"] and not d.get("cors_checked"):
                findings.append(finding("MAP-WEB-005", "WARN", f"live layer '{d['id']}': the MapLibre page fetches every tile with fetch(), which works only if {d['host']} allows "
                                        "requests from web pages (CORS); check it with ogc_cors_check and record the day as source.cors_checked, or use webmap.engine: leaflet", layer=d["id"]))
                d["needs_cors"] = True
    if engine == "leaflet":
        for b in [b for b in base_defs if b["mode"] in ("vector", "vector-file")]:
            findings.append(finding("MAP-WEB-015", "WARN", f"{b['title']} is a vector basemap, which only the MapLibre engine draws; the page is built with Leaflet "
                                    "(webmap.engine), so the bundled background is used"))
            base_defs.remove(b)
        big_pts = [d["id"] for d in vector_defs if d["kind"] == "point" and d.get("time") and len(collections[d["id"]]["features"]) > wml.CLUSTER_MIN_POINTS]
        if big_pts and cfg["asked_controls"].get("cluster"):              # 5.20.0: Leaflet clusters too, but not a layer on the time slider
            findings.append(finding("MAP-WEB-015", "INFO", f"a layer on the time slider is clustered by the MapLibre engine only; this Leaflet page draws every point of "
                                    f"{', '.join(big_pts)} (webmap.engine: auto picks MapLibre for a large point layer)"))
        if cfg["asked_controls"].get("export_image") and ctl["print_view"]:
            findings.append(finding("MAP-WEB-015", "INFO", "the Leaflet page saves a picture through Print (choose Save as PDF there); the MapLibre engine saves a PNG"))
        if payload_features > AUTO_MAPLIBRE_FEATURES:
            notes.append(f"the page draws {payload_features:,} features with Leaflet; webmap.engine: auto would use MapLibre for this many")
    base_defs.append({"id": "bundled", "mode": "bundled", "title": "Bundled background (works offline)"})
    notes.append(f"engine: {engine} ({engine_why})")
    hosts = []
    for b in base_defs:
        if b["mode"] in ("tiles", "vector") and b.get("host") and b["host"] not in [h["host"] for h in hosts]:
            hosts.append({"host": b["host"], "purpose": f"basemap tiles ({b['title']})", "provider": b["id"], "entry": b["entry"]})
    for hh in (live["hosts"] if live else []):
        if hh["host"] not in [h["host"] for h in hosts]:
            hosts.append(hh)

    # ---- view
    wgs = mp._wgs84_extent(plan)
    iv = cfg["view"]
    # 5.23.3 (run day 9, items 26 and 27): the page opened on the print plan's extent, grown to the sheet's shape (and, with no extent, the
    # data's); the brief's own box frames the page when the spec gives one
    _ext = spec.get("extent") if isinstance(spec.get("extent"), dict) else {}
    _sb = _ext.get("bbox") if _ext.get("mode", mp.extent_default_mode(_ext, True)) == "bbox" and isinstance(_ext.get("bbox"), (list, tuple)) and len(_ext["bbox"]) == 4 else None
    _rb = None
    # 5.25.13 (run 20, issues 58-17 and 58-18): a spec whose extent is {mode: fit_layers} still opened on the brief's whole region, the
    # areas in the middle third; the spec's own fit_layers frames the page as webmap.initial_view's does
    _fit = iv.get("mode") == "fit_layers" or (_ext.get("mode") == "fit_layers" and iv.get("mode") != "bbox")
    if not _sb and getattr(plan, "region", None) is not None and not _fit:
        try:
            _rb = [float(v) for v in plan.region.frame_bounds]           # the region without its remote specks (region.frame_geometry)
        except Exception:  # noqa: BLE001
            _rb = None
    if _rb and getattr(plan, "reach_top_box", None):
        # 5.25.14 (run 21, issue 63-9): the print's frame took in the busiest lines past the region's edge; the page opens on them too
        from pyproj import Transformer
        _t = Transformer.from_crs(plan.crs, "EPSG:4326", always_xy=True)
        _x0, _y0, _x1, _y1 = plan.reach_top_box
        _xs, _ys = _t.transform([_x0, _x1, _x0, _x1], [_y0, _y0, _y1, _y1])
        _rb = [min(_rb[0], min(_xs)), min(_rb[1], min(_ys)), max(_rb[2], max(_xs)), max(_rb[3], max(_ys))]
    bbox = (list(iv["bbox"]) if iv.get("mode") == "bbox" and iv.get("bbox") else
            [float(v) for v in _sb] if _sb and iv.get("mode") != "fit_layers" else
            _rb if _rb else [float(v) for v in wgs])
    if _sb and not (iv.get("mode") == "bbox" and iv.get("bbox")):
        bbox, _grew = grow_to_data(bbox, plan)
        if _grew:
            plan.notes.append(_grew)
    if compare_cfg and not (iv.get("mode") == "bbox" and iv.get("bbox")):
        # 5.25.8 (run 13, item 39.8): a swipe of two dates opened on the whole Alps, so the divider put February's western Alps beside
        # April's eastern Alps and the reader compared two ranges, not two dates; it opens on the part of the map where the two sides differ most
        _cv, _cnote = compare_view(plan, compare_cfg, bbox)
        if _cv is not None:
            bbox = _cv
            plan.notes.append(_cnote)
    if bbox[2] - bbox[0] >= WORLD_LON_SPAN and (bbox[1] < WORLD_OPEN_LAT[0] or bbox[3] > WORLD_OPEN_LAT[1]) and not (iv.get("mode") == "bbox" and iv.get("bbox")):
        # 5.25.7 (run 16, 46-10): a world page opened on -90..90 and Web Mercator drew Antarctica as large as Asia, the cities in a band
        # across the middle; it opens on the inhabited latitudes (the reader can still pan south)
        bbox = [bbox[0], max(bbox[1], WORLD_OPEN_LAT[0]), bbox[2], min(bbox[3], WORLD_OPEN_LAT[1])]
        plan.notes.append(f"a world page opens on latitudes {WORLD_OPEN_LAT[0]:g} to {WORLD_OPEN_LAT[1]:g} (Web Mercator swells the poles); "
                          "webmap.initial_view: {mode: bbox} sets another")
    pad_pct = float((spec.get("extent") or {}).get("padding_pct", _policy.default_of("webmap.padding_pct") or 6))    # 5.24.0 (audit PS-12): the page's own room, stated in policy.yaml
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    mb = [max(-180.0, bbox[0] - w), max(-85.0, bbox[1] - h), min(180.0, bbox[2] + w), min(85.0, bbox[3] + h)]
    for d in live_defs:                              # a live WFS is read once, for the area the page can show
        if d["live"] == "wfs":
            d["url"] = d["url"].replace("{bbox}", urllib.parse.quote(wlv.bbox_text(mb), safe=",:"))
    tiles_active = base_defs and base_defs[0]["mode"] in ("tiles", "vector", "vector-file")
    fit = fit_zoom(bbox)
    bundled_max = max(BUNDLED_MAX_ZOOM, min(DEFAULT_MAX_ZOOM, fit + BUNDLED_ZOOM_IN))
    asked_max = int(iv["max_zoom"]) if iv.get("max_zoom") else None
    if asked_max:                                                    # 5.27.0 (first pass): the page said 14 and stopped at the bundled background's 12
        bundled_max = max(bundled_max, min(DEFAULT_MAX_ZOOM, asked_max))
    for c_ in ((cfg.get("story") or {}).get("chapters") or []):       # 5.25.17 (run 24, item 70): a chapter on eleven wharves stopped four zooms short of its own box
        v_ = (c_ or {}).get("view") or {} if isinstance(c_, dict) else {}
        z_ = float(v_["zoom"]) if v_.get("zoom") is not None else fit_zoom(v_["bbox"]) if v_.get("bbox") else 0
        bundled_max = max(bundled_max, min(DEFAULT_MAX_ZOOM, int(-(-z_ // 1)) + 1)) if z_ else bundled_max
    if engine == "maplibre" and s3 and (s3["extruded"] or s3["masts"]) and not asked_max:
        bundled_max = max(bundled_max, w3.MAX_ZOOM_3D)              # buildings and masts are seen from street level (M15)
        if fit >= w3.SITE_FIT_ZOOM:                                  # 1.16.0: a site (a stadium, a campus) is walked round
            bundled_max = max(bundled_max, min(w3.SITE_MAX_ZOOM_3D, fit + 5))
    if engine == "maplibre" and not asked_max:                        # a dense point layer: the page zooms until its points stand apart
        import tiles_out as to
        for d in vector_defs:
            col = collections[d["id"]]
            if d["kind"] == "point" and len(col["features"]) > wml.CLUSTER_MIN_POINTS:
                g3 = wml.collection_gdf(col).to_crs("EPSG:3857")
                top, _why = to.auto_maxzoom(g3, "point")
                if top > bundled_max:
                    notes.append(f"layer '{d['id']}': the page zooms to {min(DEFAULT_MAX_ZOOM, top)}, where its points stand apart")
                    bundled_max = max(bundled_max, min(DEFAULT_MAX_ZOOM, top))
    if tiles_active:
        b0 = base_defs[0]
        max_zoom = min(asked_max, b0["maxZoom"]) if asked_max else min(DEFAULT_MAX_ZOOM, b0["nativeMaxZoom"] if b0["mode"] == "tiles" else b0["maxZoom"])
        if asked_max and asked_max > b0["maxZoom"]:
            findings.append(finding("MAP-WEB-010", "WARN", f"webmap.initial_view.max_zoom {asked_max} is past what {b0['title']} serves (zoom {b0['nativeMaxZoom']}, enlarged up to {b0['maxZoom']}); "
                                    f"the page stops at {b0['maxZoom']}"))
        elif max_zoom > b0["nativeMaxZoom"]:
            findings.append(finding("MAP-WEB-010", "INFO", f"past zoom {b0['nativeMaxZoom']} the page enlarges {b0['title']}'s last tiles (up to {max_zoom}); they look soft but never blank"))
    else:
        max_zoom = asked_max or bundled_max
        bdz = bundled_detail_zoom(plan)
        if max_zoom > bdz:
            findings.append(finding("MAP-WEB-010", "INFO", f"the data needs zoom {fit} to fit, so the page zooms to {max_zoom}; the bundled background is generalized and is faded past zoom "
                                    f"{bdz}, where its coasts and borders are approximate. For street-level context use a tile basemap"))
    # 5.24.2 (run 10, item 29.11): a world page opens on the whole world; min zoom 2 held a phone (and a desktop) to half of it
    min_zoom = int(iv.get("min_zoom") if iv.get("min_zoom") is not None else max(0, min(2, fit - 1)))
    if fit < min_zoom:
        findings.append(finding("MAP-WEB-010", "WARN", f"the data needs zoom {fit} to fit in a window, below the page's minimum zoom {min_zoom}; the first view shows only part of it"))
    if fit > max_zoom:
        findings.append(finding("MAP-WEB-010", "WARN", f"the data needs zoom {fit} to fit, above the page's maximum zoom {max_zoom}; the first view shows it smaller than the window"))
    return bbox, bundled_max, engine, engine_why, fit, h, hosts, max_zoom, mb, min_zoom, pad_pct, s3, vector_base, wgs


def _drop_subpixel(col: dict, zmax: int) -> tuple[dict, int]:
    """5.11.0 (C9): the features of a line or area collection whose whole extent is under one pixel (512-pixel tiles) at zoom `zmax`."""
    import numpy as np
    import shapely
    feats = col.get("features") or []
    if not feats:
        return col, 0
    try:
        from shapely.geometry import shape
        from pyproj import Transformer
        tr = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
        px = 40075016.686 / (512 * 2 ** max(0, int(zmax)))
        keep = []
        for f_ in feats:
            g = f_.get("geometry")
            if not g:
                keep.append(True)
                continue
            b = shape(g).bounds
            x0, y0 = tr.transform(b[0], b[1])
            x1, y1 = tr.transform(b[2], b[3])
            keep.append(max(abs(x1 - x0), abs(y1 - y0)) >= px)
        keep = np.asarray(keep, dtype=bool)
    except Exception:  # noqa: BLE001 - nothing is dropped when it cannot be measured
        return col, 0
    n = int((~keep).sum())
    if not n:
        return col, 0
    _ = shapely
    return {**col, "features": [f_ for f_, k in zip(feats, keep) if k]}, n


def add_water_labels(plan, names_col: dict, label_by_layer: dict, fit) -> int:
    """5.22.0 (run day 5, item 14): the labels the MapSpec asks for on a water polygon layer (the Fuji Five Lakes) were drawn on the print map
    and not on the page, which labels point layers only. Each lake's name goes into the page's names as a water name (oblique, in the water
    ink), at its inside point, from the zoom the page opens at. -> the number added."""
    import shapely
    n = 0
    for l in plan.layers:
        fld = label_by_layer.get(l.id)
        if not fld or l.kind != "polygon" or fld not in l.gdf.columns or not mp.water_polygons(l):
            continue
        g = to_wgs84(l.gdf)
        for nm, geom in zip(g[fld], g.geometry, strict=True):
            if geom is None or geom.is_empty or nm is None or str(nm).strip() in ("", "nan", "None"):
                continue
            p = shapely.point_on_surface(geom)
            names_col.setdefault("features", []).append(
                {"type": "Feature", "properties": {"name": str(nm), "tier": "water", "min_zoom": round(float(fit), 1), "prio": 2e6, "kind": "lake"},
                 "geometry": {"type": "Point", "coordinates": [round(float(p.x), COORD_DECIMALS), round(float(p.y), COORD_DECIMALS)]}})
            n += 1
    return n


def _page_names_tiles(base_defs, bbox, bdefs, blocks, brecs, cfg, collections, ctl, defs, engine, findings, fit, flat_links, label_by_layer, max_zoom, min_zoom, mr, notes, pfields, plan, s3, search_field, t, tempfile, vector_base, vector_defs, w3, wml):
    """build_page, stage 6 (1.9.0): place, water and admin names; on MapLibre the large layers as embedded PMTiles, clusters, glyphs and the style. Split from build_page() unchanged."""
    # ---- names: place, water and admin names as text labels, tiered by zoom, and feature labels for the layers the spec labels
    names_col, names_stats = names_collection(plan, bbox, fit, max_zoom)
    given = given_name_features(plan)
    if given:
        names_col.setdefault("features", []).extend(given)
        names_stats["on"] = True
        names_stats["given"] = len(given)
    lake_n = add_water_labels(plan, names_col, label_by_layer, fit)   # 5.22.0 (run day 5, item 14): a lakes layer's labels on the page
    if lake_n:
        names_stats["on"] = True
        names_stats["water"] = int(names_stats.get("water", 0)) + lake_n
    import area_names                                               # 5.23.0 (map-types spec T10): names that fill their area, on the page too
    fit_names = area_names.page_names(plan, fit)
    if fit_names:
        names_col.setdefault("features", []).extend(fit_names)
        names_stats["on"] = True
    notes += [n for n in plan.notes if n not in notes]              # what the layers said while they were packed (a windowed layer)
    names_on = bool(names_stats.get("on")) and bool(names_col["features"])
    if names_stats.get("script_fallback"):                   # 1.5.0: the page's glyphs are Inter's; such names are in English here
        sc_ = sorted(names_stats.pop("script_fallback"))
        findings.append({"id": "MAP-LOC-003", "severity": "WARN", "message": f"place names in {', '.join(sc_)} are given in English on the web page: "
                         "its label glyphs cover Latin, Greek and Cyrillic (the print map outlines the others in their Noto face)", "detail": {"scripts": sc_}})
    if names_on:
        collections[NAMES_ID] = names_on_fills(names_col, [collections.get(l.id) for l in plan.layers if l.kind == "polygon"],
                                               mr.admin_label_color(plan.tokens)[0], plan.tokens)
        notes.append(f"{names_stats['places']} place names, {names_stats['water']} water names, {names_stats['admin']} admin names on the page, shown by zoom"
                     + (f" (capped at {names_stats['capped']})" if names_stats.get("capped") else ""))
    named_by = [names_stats.pop(k, None) for k in ("towns_entry", "hoods_entry")]
    names_stats["entries"] = [e for e in named_by if e] if names_on else []      # who the page's names are from, for its credits
    if names_on and named_by[0]:                       # 5.20.0: GeoNames' towns on a local page
        te = named_by[0]
        notes.append(f"{names_stats['towns']} town names from GeoNames ({te.get('id')}), shown as the page is zoomed in")
    elif names_stats.get("towns_note"):
        notes.append(names_stats.pop("towns_note"))
    feature_labels = [{"layer": l.id, "field": label_by_layer[l.id]} for l in plan.layers
                      if l.kind in ("point", "polygon") and label_by_layer.get(l.id) and label_by_layer[l.id] in l.gdf.columns]
    if engine != "maplibre":                              # 5.25.15 (run 22, item 66): the Leaflet page reads the ink on the area itself
        for fl in feature_labels:
            if any(l.id == fl["layer"] and l.kind == "polygon" for l in plan.layers) and collections.get(fl["layer"]):
                label_inks(collections[fl["layer"]], plan.tokens, fl["field"], fill_strength(defs, fl["layer"]))
    if engine == "maplibre" and feature_labels:
        # 5.25.11 (run 18, issue 54-20): two peaks were shown with no name and nothing said why; the key says how names give way
        fl_ids = {fl["layer"] for fl in feature_labels}
        for i_, b_ in enumerate(blocks):
            if b_.get("layer") in fl_ids and LABEL_GIVE_WAY not in str(b_.get("note") or ""):
                blocks[i_] = {**b_, "note": ((b_.get("note") or "") + " " if b_.get("note") else "") + LABEL_GIVE_WAY}
    label_zoom = max(min_zoom, fit)
    # 5.24.3 (run day 12, i034.24, i036.54): a phone fits the same box two zoom levels further out, so a page whose labels started at the
    # desktop's fit zoom opened on a phone with dots and no names; a small labelled layer (the collision check keeps names apart) starts two
    # levels out
    if feature_labels and sum(len(l.gdf) for l in plan.layers if l.id in {fl["layer"] for fl in feature_labels}) <= PHONE_LABEL_MAX_FEATURES:
        label_zoom = max(min_zoom, fit - 2)
    few_ = {l.id for l in plan.layers if len(l.gdf if l.gdf is not None else []) <= STRONG_LABEL_MAX}
    for d in defs:                                   # 5.25.16 (run 23, item 69): ten trench names in thin type lost to the bold city names around them
        if isinstance(d, dict) and d.get("id") in few_ and d["id"] in {fl["layer"] for fl in feature_labels}:
            d["labelStrong"] = True
    for fl in feature_labels:                        # 5.27.0 (first pass 41-20): the weight and the ink the MapSpec gives a layer's names
        ty_ = mp.label_type(next(lb for lb in plan.spec["labels"] if lb.get("layer") == fl["layer"]), plan.tokens, f"labels: layer '{fl['layer']}'")
        fl.update({k: v for k, v in ty_.items() if v})
        d_ = next((x for x in defs if isinstance(x, dict) and x.get("id") == fl["layer"]), None)
        if d_ is not None and ty_["weight"]:
            d_["labelStrong"], d_["labelWeight"] = ty_["weight"] >= 550, ty_["weight"]
        if d_ is not None and ty_["color"]:
            d_["labelColor"] = ty_["color"]
    if feature_labels:
        # 5.24.3 (run day 12, i034.25): two beacons 80 m apart: one name was hidden by the collision check without a word on the page
        notes.append("Names that would overlap another are hidden until the map is zoomed in far enough to set them apart; every feature keeps its popup")

    # ---- MapLibre: large layers as embedded PMTiles (clusters baked in), clusters, the style and the glyphs it needs
    ml = None
    p3 = None
    flat_profiles: dict = {}
    tiles: dict = {}
    clusters: dict = {}
    search_idx: dict = {}
    search_packed: dict = {}                         # 1.0.0: {layer id: base64 of the packed index} for tiled layers over SEARCH_TILED_MAX
    if engine == "maplibre":
        scratch = Path(tempfile.mkdtemp(prefix="gmap_web_"))
        zmin_ml, zmax_ml = int(wml.ml_zoom(min_zoom)), max(int(wml.ml_zoom(min_zoom)), int(math.ceil(wml.ml_zoom(max_zoom))))
        fit_ml = max(int(wml.ml_zoom(min_zoom)), int(wml.ml_zoom(fit)))          # 5.14.0: the zoom the page opens at
        tiles_text: dict[str, set[str]] = {}
        peer = _cluster_peers(vector_defs, collections, wml)
        try:
            for d in vector_defs:
                col = collections[d["id"]]
                n = len(col["features"])
                pts = d["kind"] == "point"
                # 5.20.0 (run day 2, item 5): a dot-density layer (its dots carry dot_value) is never clustered: its dots are the picture, and
                # 68,394 of them drawn as one bubble said nothing
                ops_ = (next((x.spec for x in plan.layers if x.id == d["id"]), {}) or {}).get("ops") or []
                dots_ = any(isinstance(o_, dict) and o_.get("op") == "dot_density" for o_ in ops_) or any(
                    "dot_value" in (f.get("properties") or {}) for f in col["features"][:20])
                # 5.23.0 (map-types spec T2, T5): charts and arrows are the picture, never clustered (the arrows thin by zoom themselves)
                cl_ok = bool(ctl["cluster"]) and not (pts and dots_) and not (d.get("style") or {}).get("svgIcons") and not _sized_unasked(plan, d, cfg)
                cluster_on = cl_ok and pts and (n > wml.CLUSTER_MIN_POINTS or d["id"] in peer) and not d.get("time")
                if cluster_on and d["id"] in peer and n <= wml.CLUSTER_MIN_POINTS:
                    notes.append(f"layer '{d['id']}': clustered like the other point layer, so the two counts compare at the opening view")
                periods = None
                if not pts and d.get("time") and not d["context"]:      # 4.1.0: lines and areas on the slider are tiled a period at a time
                    periods = {"cumulative": str((cfg["time"] or {}).get("mode") or "period") == "cumulative"}
                if cl_ok and pts and d.get("time") and not d["context"] and wml.needs_tiles(col):
                    # 1.11.0: a tiled point layer on the time slider is clustered too: one cluster set per period
                    tt = [int(f["properties"].get("_t", -1)) for f in col["features"]]
                    n_per = max(tt) + 1 if tt else 0
                    per_max = max((tt.count(i) for i in range(n_per)), default=0)
                    if n_per >= 1 and per_max <= PERIOD_POINTS_UNCLUSTERED:
                        # 5.21.7 (run day 8, item 23): 646 earthquakes over twelve months (at most 102 in one) were drawn as numbered
                        # circles on every month, so the slider never showed a magnitude; a period this light shows its points
                        notes.append(f"layer '{d['id']}': not clustered on the time slider (at most {per_max:,} points in a period)")
                    elif n_per >= 1 and n * n_per <= wml.PERIOD_CLUSTER_MAX:
                        periods = {"t": tt, "n": n_per, "cumulative": str((cfg["time"] or {}).get("mode") or "period") == "cumulative"}
                        cluster_on = True
                    elif n_per >= 1:
                        notes.append(f"layer '{d['id']}': not clustered on the time slider ({n:,} points over {n_per} periods is past the "
                                     f"{wml.PERIOD_CLUSTER_MAX:,} the page bakes); its points show from the zoom where a tile holds them")
                has_classes = any("_c" in f["properties"] for f in col["features"][:50])
                cl_fill = t["emphasis"] if has_classes else d["style"]["fill"]
                cl_text = t["legend_bg"] if contrast(t["legend_bg"], cl_fill) >= contrast(t["label"], cl_fill) else t["label"]
                cl_classes = cluster_classes(col, t) if pts and has_classes else []
                lspec0 = next((x.spec for x in plan.layers if x.id == d["id"]), {}) or {}
                if (d.get("d3") == "extrude" and not d.get("time") and not d.get("moments") and wml.needs_tiles(col)
                        and (lspec0.get("extrude") or {}).get("dissolve", "auto") != "off"):
                    dz_ = wml.dissolve_by_value(col)
                    if dz_ is not None and not wml.needs_tiles(dz_[0]):
                        collections[d["id"]] = col = dz_[0]
                        d["popup"] = None
                        d["searchable"] = False
                        notes.append(f"layer '{d['id']}': {n:,} blocks dissolved into {dz_[1]:,} by height and class, so the layer stays GeoJSON and shows at "
                                     "every zoom (no popup per block; extrude.dissolve: off tiles them instead)")
                        n = len(col["features"])
                if not d["context"] and wml.needs_tiles(col):
                    lspec = next((x.spec for x in plan.layers if x.id == d["id"]), {}) or {}
                    import lod as lod_
                    lcfg = (lod_.config(lspec["extrude"]) if isinstance(lspec.get("extrude"), dict) else
                            lod_.config(lspec["lod"]) if isinstance(lspec.get("lod"), dict) else None)    # 1.6.0 (R4-BLD): a level-of-detail pyramid
                    n_sub = 0
                    if not pts and (lcfg is None or d["kind"] == "line"):
                        # 5.11.0 (C9): a part under one pixel at the page's top zoom cannot be seen there; it is left out before the
                        # tiles are cut and said with its count (the read-back then expects what was kept, not a BLOCK for what no zoom draws)
                        col, n_sub = _drop_subpixel(col, zmax_ml)
                        if n_sub:
                            findings.append(finding("MAP-WEB-018", "INFO", f"layer '{d['id']}': {n_sub:,} part(s) smaller than one pixel at the page's top "
                                                    f"zoom ({zmax_ml + 1}) were left out of its tiles", {"layer": d["id"], "dropped": n_sub}))
                            n = len(col["features"])
                    tl = wml.tile_layer(d["id"], col, d["kind"], zmin=zmin_ml, zmax=zmax_ml, cluster=cluster_on, scratch=scratch, attribution=d.get("credit"),
                                        lod_cfg=lcfg, periods=periods)
                    if (d["kind"] == "polygon" and lcfg is None and not periods and int(tl.get("zmin", zmin_ml)) > max(zmin_ml, fit_ml)
                            and (lspec.get("lod") is None)):
                        # 5.22.0 (run day 6, item 19): a large area layer (26,475 buildings) that fits a tile only from zoom 16 showed nothing at
                        # the zoom the page opens at (14); it gets the level of detail an extruded layer has (blocks below its first zoom), so it
                        # shows from the opening zoom. `lod: {lod: off}` keeps the zoom it starts at
                        tl_lod = wml.tile_layer(d["id"], col, d["kind"], zmin=zmin_ml, zmax=zmax_ml, cluster=False, scratch=scratch,
                                                attribution=d.get("credit"), lod_cfg=lod_.config({}), periods=None)
                        if int(tl_lod.get("zmin", 99)) < int(tl["zmin"]):
                            notes.append(f"layer '{d['id']}': fits a tile only from zoom {int(tl['zmin']) + 1}, so it is drawn as blocks below that "
                                         "(level of detail), from the zoom the page opens at")
                            tl, lcfg = tl_lod, lod_.config({})
                    if n_sub:
                        tl["dropped_subpixel"] = n_sub
                    for z_, r_ in ((tl.get("lod") or {}).get("report") or {}).items():
                        if ("length_kept" in r_ and r_["length_kept"] < lod_.LINE_KEEP_MIN      # 5.14.0 (C8): a line network's level of detail,
                                and z_ >= fit_ml - 1):                                                # said at the zooms the page is read at
                            findings.append(finding("MAP-WEB-018", "INFO", f"layer '{d['id']}': at zoom {z_ + 1} its joined lines keep {r_['length_kept']:.0%} of "
                                                    "the network's length; the parts shorter than a quarter of a pixel there show from the zoom where they are longer",
                                                    {"layer": d["id"], "zoom": z_ + 1, "length_kept": r_["length_kept"]}))
                        if r_.get("area_kept", 1.0) < lod_.KEEP_AREA_MIN:     # MAP-WEB-018 extended: the share of the footprint area each zoom keeps
                            findings.append(finding("MAP-WEB-018", "WARN", f"layer '{d['id']}': at zoom {z_ + 1} its blocks keep {r_['area_kept']:.1%} of the footprint "
                                                    f"area (under {lod_.KEEP_AREA_MIN:.0%}); "
                                                    # 5.24.3 (run day 12, i035.75): the 3D key only for an extruded layer
                                                    + ("raise extrude.merge_gap_m or min_zoom" if d.get("d3") == "extrude" else
                                                       "set the layer's min_zoom, or draw it coarser (h3.resolution one lower for a grid)"),
                                                    {"layer": d["id"], "zoom": z_ + 1, "area_kept": r_["area_kept"]}))
                    tl["b64"] = wml.b64_file(tl["path"])
                    if int(tl.get("zmin", zmin_ml)) > max(zmin_ml, fit_ml) and not starts_on_purpose(d["id"], int(tl["zmin"]) + 1, fit_ml + 1, plan.layers):
                        # 4.1.0: never silent: a tiled layer that starts above the zoom the page opens at is blank until one
                        # zooms in (5.14.0: judged at the opening zoom, the fit; a line network's level of detail starts at or below it)
                        findings.append(finding("MAP-WEB-047", "WARN", f"layer '{d['id']}' shows from zoom {int(tl['zmin']) + 1}; the page opens at "
                                                f"zoom {fit_ml + 1}, where it draws nothing until the reader zooms in. Simplify it, clip it, or "
                                                "set webmap.initial_view.min_zoom to the layer's zoom", {"layer": d["id"], "starts": int(tl["zmin"]) + 1,
                                                                                              "page": fit_ml + 1}))
                    tiles[d["id"]] = tl
                    notes += tl["notes"]
                    notes.append(f"layer '{d['id']}': {n:,} features go into the page as PMTiles ({tl['bytes'] / 1048576:.1f} MB, zooms {tl['zmin'] + 1} to {tl['zmax'] + 1})")
                    if d["searchable"] and search_field:
                        if n <= SEARCH_TILED_MAX:
                            search_idx[d["id"]] = search_index(col, search_field)
                        elif n <= SEARCH_PACKED_MAX:
                            b64_, k_, nb_ = search_index_packed(col, search_field)
                            search_packed[d["id"]] = b64_
                            notes.append(f"layer '{d['id']}': search covers its {k_:,} features through a packed index ({nb_ / 1048576:.1f} MB), unpacked by the "
                                         "browser when the page opens")
                        else:
                            notes.append(f"layer '{d['id']}': search does not cover its {n:,} features (over {SEARCH_PACKED_MAX:,}); it covers the other layers and the place names")
                    lf = label_by_layer.get(d["id"])
                    if lf:
                        tiles_text[d["id"]] = {str(f["properties"].get(lf)) for f in col["features"] if f["properties"].get(lf) is not None}
                    d["tiled"] = True
                    if d["downloadable"]:
                        d["downloadable"] = False
                        notes.append(f"layer '{d['id']}': its data is in tiles, so the page offers no download of it; the data package carries it")
                    collections[d["id"]] = {"type": "FeatureCollection", "features": []}
                    if cluster_on:
                        clusters[d["id"]] = {"points_zoom": tl["points_zoom"], "fill": cl_fill, "stroke": t["legend_bg"], "text": cl_text}
                        if periods:
                            clusters[d["id"]].update(periods=True, period0=0)
                            notes.append(f"layer '{d['id']}': clustered on the time slider, one cluster set for each of its {periods['n']} periods")
                elif cl_ok and pts and d.get("time") and not d["context"] and n > wml.CLUSTER_MIN_POINTS:
                    # 1.12.0: a GeoJSON point layer on the time slider: MapLibre's own clustering cannot follow the slider, so the cluster sets
                    # are made here, one per period and zoom, and travel as a small collection beside the layer
                    lon = [f["geometry"]["coordinates"][0] for f in col["features"]]
                    lat = [f["geometry"]["coordinates"][1] for f in col["features"]]
                    tt = [int(f["properties"].get("_t", -1)) for f in col["features"]]
                    n_per = max(tt) + 1 if tt else 0
                    pz_ = wml.points_zoom(lon, lat, zmin_ml, zmax_ml)
                    if n_per >= 1 and pz_ > zmin_ml:
                        baked = wml.bake_period_clusters(lon, lat, tt, n_per, str((cfg["time"] or {}).get("mode") or "period") == "cumulative", range(zmin_ml, pz_),
                                                         [f["properties"].get("_c") for f in col["features"]] if cl_classes else None)
                        feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(float(g_.x), 6), round(float(g_.y), 6)]},
                                  "properties": {"point_count": int(pc_), "point_count_abbreviated": str(pa_), "_per": int(pp_), "_z": int(z_),
                                                 **({"_c": str(cc_)} if cc_ else {})}}
                                 for z_, gdf_ in sorted(baked.items())
                                 for g_, pc_, pa_, pp_, cc_ in zip(gdf_.geometry, gdf_["point_count"], gdf_["point_count_abbreviated"], gdf_["_per"],
                                                                   gdf_["_c"] if "_c" in gdf_.columns else [None] * len(gdf_), strict=True)]
                        key_ = f"{d['id']}__pc"
                        collections[key_] = {"type": "FeatureCollection", "features": feats}
                        clusters[d["id"]] = {"points_zoom": pz_, "fill": cl_fill, "stroke": t["legend_bg"], "text": cl_text, "geojson": key_, "zmin": zmin_ml,
                                             "period0": 0}
                        notes.append(f"layer '{d['id']}': clustered on the time slider, one cluster set for each of its {n_per} periods ({len(feats):,} clusters)")
                elif cluster_on:
                    lon = [f["geometry"]["coordinates"][0] for f in col["features"]]
                    lat = [f["geometry"]["coordinates"][1] for f in col["features"]]
                    clusters[d["id"]] = {"points_zoom": wml.points_zoom(lon, lat, zmin_ml, zmax_ml), "fill": cl_fill, "stroke": t["legend_bg"], "text": cl_text}
                if d["id"] in clusters:
                    if cl_classes:
                        clusters[d["id"]]["classes"] = cl_classes
                    d["cluster"] = {"pointsZoom": clusters[d["id"]]["points_zoom"] + 1}
                    # 5.25.11 (run 17, item 51 issue bm): the key says how a cluster shows the classes it holds
                    mix = ("" if len(cl_classes) < 2 else
                           " Each circle groups points of one class, in its colour." if not wml.needs_tiles(col) and not clusters[d["id"]].get("geojson") else
                           " A circle takes the colour of most of its points.")
                    for i, b in enumerate(blocks):
                        if b.get("layer") == d["id"]:
                            nb = dict(b)
                            nb["note"] = ((b.get("note") or "") + " " if b.get("note") else "") + "A circle with a number is a group of nearby points; zoom in or click it to see them." + mix
                            blocks[i] = nb
        finally:
            import shutil
            shutil.rmtree(scratch, ignore_errors=True)
        for fl in feature_labels:
            # 5.25.13 (run 20, issue 60-27): an area layer's label was placed on every part of a multipolygon in every tile ('Roman Empire' a
            # dozen times on the Silk Road page); the page labels one point a feature, inside its largest part, as the print does
            d_ = next((x for x in defs if x.get("id") == fl["layer"]), None)
            col_ = collections.get(fl["layer"])
            if d_ is not None and d_.get("kind") == "polygon" and fl["layer"] not in tiles and col_ is not None:
                collections[f"{fl['layer']}--lpt"] = label_inks(label_point_collection(
                    col_, fl["field"], next((x.value_field for x in plan.layers if x.id == fl["layer"] and isinstance(x.value_field, str)), None)), t, opacity=fill_strength(defs, fl["layer"]))
        st = wml.style(t=t, bdefs=bdefs, base_defs=[b for b in base_defs if b["mode"] != "bundled"],
                       defs=defs, tiles=tiles, label_fields={fl["layer"]: fl["field"] for fl in feature_labels}, clusters=clusters, names_on=names_on, label_zoom=label_zoom,
                       admin_color=mr.admin_label_color(t)[0], water_color=mr.water_label_color(t, quiet=True), detail_zoom=bundled_detail_zoom(plan))
        for b in base_defs:                          # a basemap file is read through the same in-memory PMTiles source as the layers
            if b["mode"] == "vector-file":
                fpath = Path(b["file"])
                if cfg["basemap_file"] == "beside" or fpath.stat().st_size > wml.PMTILES_EMBED_MAX:
                    b["beside"] = fpath.name
                    st["sources"][f"base-{b['id']}"]["url"] = f"pmtiles://{fpath.name}"
                    findings.append(finding("MAP-WEB-020", "INFO", f"the basemap file {fpath.name} is not embedded ({fpath.stat().st_size / 1048576:.0f} MB); copy it beside the page and "
                                            "serve both from a web server (a page opened from a file cannot read a file beside it)"))
                else:
                    b["key"] = f"gm-base-{b['id']}"
                    b["b64"] = wml.b64_file(fpath)
                    st["sources"][f"base-{b['id']}"]["url"] = f"pmtiles://{b['key']}"
        if s3:                                       # 3D (M15): terrain tiles, extrusions, masts, links in the air, their profiles
            chp = [float((c.get("view") or {}).get("pitch")) for c in ((cfg["story"] or {}).get("chapters") or [])
                   if isinstance(c, dict) and isinstance((c.get("view") or {}).get("pitch"), (int, float))]
            p3 = w3.page(plan, dict(s3, top_pitch=max([float(s3["pitch"])] + chp)), st, defs, collections, bbox, pfields)   # a chapter may tilt further
            notes += p3["notes"]
            findings += p3["findings"]
        elif flat_links:                             # 1.0.0: a flat page: each link's profile chart in its popup, no tubes in the air
            for lid in flat_links:
                lk = next(x for x in plan.layers if x.id == lid)
                if len(collections[lid]["features"]) > FLAT_PROFILE_MAX:
                    notes.append(f"layer '{lid}': {len(collections[lid]['features']):,} links is more than {FLAT_PROFILE_MAX} profile charts (about 35 KB each); "
                                 "the popups show the verdict only")
                    continue
                _f, profs, _n, fs_ = w3.links(plan, lk, collections[lid], plan.brand)
                findings += fs_
                if profs:
                    flat_profiles.update(profs)
                    notes.append(f"layer '{lid}': {len(profs)} link(s) with their profile chart in the popup")
        for lid_, tl_ in tiles.items():                # 1.6.0: a pyramid's style layers, one zoom each, under the top zoom's
            if tl_.get("lod") and tl_["lod"]["zooms"]:
                st["layers"] = wml.lod_style(st["layers"], tl_["source_layer"], tl_["lod"])
        pstack = wml.pack_stack(plan.style) if _web_fonts(plan) else None
        if pstack:                                     # 1.10.0: the pack's label face on every label the engine draws
            nl = wml.use_pack_stack(st, pstack["stack"])
            notes.append(f"labels drawn by the map engine are in the pack's label face ({pstack['stack']}; {nl} label layer(s))")
        findings += wml.style_id_findings(st)          # 3.7.0 (B14): a repeated layer or source id makes MapLibre refuse the whole style
        texts = wml.style_texts(st, collections, tiles_text)
        ranges = wml.glyph_ranges_for(texts)
        if vector_base and any(b["mode"] in ("vector", "vector-file") for b in base_defs):
            ranges.setdefault(pstack["stack"] if pstack else "Inter Regular", set()).update(wml.BASEMAP_GLYPH_RANGES)
        glyphs, gmissing = wml.glyph_payload(ranges, pstack)
        ml = {"style": st, "glyphs": glyphs, "glyph_missing": gmissing, "texts": texts}
    else:
        # 5.20.0 (run day 1, item 3; decided 2026-12-01): on a Leaflet page a point layer past CLUSTER_MIN_POINTS is clustered too, by the vendored
        # Leaflet.markercluster 2.0.0 (control `cluster`), in the brand's colours and, on a classed layer, the colour of most of its points
        peer = _cluster_peers(vector_defs, collections, wml)
        for d in vector_defs:
            col = collections[d["id"]]
            if not (bool(ctl["cluster"]) and d["kind"] == "point" and (len(col["features"]) > wml.CLUSTER_MIN_POINTS or d["id"] in peer)
                    and not d.get("time") and not d["context"]) \
                    or (d.get("style") or {}).get("svgIcons") or _sized_unasked(plan, d, cfg):     # 5.23.0: charts and arrows are never clustered
                continue
            has_classes = any("_c" in f["properties"] for f in col["features"][:50])
            cl_fill = t["emphasis"] if has_classes else d["style"]["fill"]
            cl_text = t["legend_bg"] if contrast(t["legend_bg"], cl_fill) >= contrast(t["label"], cl_fill) else t["label"]
            clusters[d["id"]] = {"points_zoom": None, "fill": cl_fill, "stroke": t["legend_bg"], "text": cl_text}
            d["cluster"] = {"fill": cl_fill, "stroke": t["legend_bg"], "text": cl_text}
            mix = " Its ring shows the share of each class it holds." if has_classes and len(cluster_classes(col, t)) > 1 else ""
            for i, b in enumerate(blocks):
                if b.get("layer") == d["id"]:
                    blocks[i] = {**b, "note": ((b.get("note") or "") + " " if b.get("note") else "")
                                 + "A circle with a number is a group of nearby points; zoom in or click it to see them." + mix}
            notes.append(f"layer '{d['id']}': its {len(col['features']):,} points are clustered on the page (Leaflet.markercluster)")
    return clusters, feature_labels, findings, flat_profiles, label_zoom, ml, names_on, names_stats, notes, p3, search_idx, search_packed, tiles


def fill_strength(defs: list[dict], lid: str) -> float:
    """How strongly the page draws a layer's fills (0 to 1)."""
    st = next((d.get("style") or {} for d in defs if d.get("id") == lid), {})
    return float(st.get("fillOpacity", 1)) * float(st.get("groupOpacity", 1) or 1)


def label_inks(col: dict, t: dict, place: str | None = None, opacity: float = 1.0) -> dict:
    """5.25.15 (run 22, item 66): an area's label on the page takes the ink that reads on its own class, as in print (`_ink` 1: the light
    ink); dark names on the darkest districts read only by their halo. `place`: the label field of areas whose features also carry the
    point their label sits at (`_lp`, for the Leaflet page). `opacity`: how strongly the layer's fills are drawn; a dark class at 40 percent
    is a pale one."""
    import classify as cf
    from shapely.geometry import shape
    for f in col.get("features") or []:
        c = (f.get("properties") or {}).get("_c")
        if c and cf.text_on(cf.drawn_fill(c, opacity, t["land"]), t["label"], t["background"]) != t["label"]:
            f["properties"]["_ink"] = 1
        if place and str((f.get("properties") or {}).get(place) or "").strip() and "Polygon" in str((f.get("geometry") or {}).get("type")):
            q = area_label_point(shape(f["geometry"]))
            f["properties"]["_lp"] = [round(q.x, 5), round(q.y, 5)]
    return col


def names_on_fills(names: dict, cols: list, muted: str, t: dict) -> dict:
    """5.25.15 (run 22, item 65): a state's name in its muted grey could not be read over the darker classes of a page's areas; a name whose
    point falls on a class that grey does not stand out from (under 3:1) is marked `on`, and is drawn in the towns' label ink, as in print."""
    from shapely.geometry import Point, shape
    from shapely.strtree import STRtree
    adm = [f for f in (names or {}).get("features") or [] if (f.get("properties") or {}).get("tier") == "admin"]
    if not adm:
        return names
    dark = [shape(f["geometry"]) for c in cols for f in (c or {}).get("features") or []
            if (f.get("properties") or {}).get("_c") and "Polygon" in str((f.get("geometry") or {}).get("type"))
            and contrast(muted, f["properties"]["_c"]) < 3.0]
    if not dark:
        return names
    tree = STRtree(dark)
    for f in adm:
        if len(tree.query(Point(f["geometry"]["coordinates"][:2]), predicate="intersects")):
            f["properties"]["on"] = 1
    return names


def zoom_note(blocks: list, defs: list, fit: float) -> list:
    """5.25.15 (run 22, item 65): the key of a layer that is drawn only once the page is zoomed in (zoom_range.min past the opening zoom) says
    so: readers looked for the site dots the key listed and found none."""
    late = {d["id"] for d in defs if float((d.get("zoomRange") or {}).get("min") or 0) > float(fit)}
    ranged = {d["id"] for d in defs if d.get("zoomRange")}               # 5.25.16: their keys fold away at the zooms that leave them out
    blocks = [{**b, "zoomed": True} if b.get("layer") in ranged else b for b in blocks]
    return [{**b, "note": ZOOM_NOTE + (" " + b["note"] if b.get("note") else "")} if b.get("layer") in late else b for b in blocks]


CLUSTER_PEER_MIN = 30          # 5.25.11 (bm): a point layer this large is clustered when another point layer on the page is


def _cluster_peers(vector_defs, collections, wml) -> set:
    """5.25.11 (run 17, item 51 issue bm): the comparison layer's points were drawn one by one beside the first layer's clusters, so the two
    counts could not be compared at the opening view. When one data point layer is clustered, every other one of CLUSTER_PEER_MIN points or
    more is clustered too. -> the ids clustered for that reason."""
    pts = [d for d in vector_defs if d["kind"] == "point" and not d["context"] and not d.get("time") and not d.get("side")]
    big = [d for d in pts if len(collections[d["id"]]["features"]) > wml.CLUSTER_MIN_POINTS]
    if not big:
        return set()
    return {d["id"] for d in pts if d not in big and len(collections[d["id"]]["features"]) >= CLUSTER_PEER_MIN}


def cluster_classes(col: dict, t: dict) -> list[dict]:
    """5.20.0 (run day 2, item 5): the class colours of a classed point layer (at most webmap_maplibre.CLUSTER_CLASSES_MAX), each with the text
    colour that reads on it, for clusters coloured by their points' class. [] past that many."""
    import webmap_maplibre as wml
    seen: list[str] = []
    for f in col["features"]:
        c = f["properties"].get("_c")
        if isinstance(c, str) and c not in seen:
            seen.append(c)
            if len(seen) > wml.CLUSTER_CLASSES_MAX:
                return []
    return [{"color": c, "text": t["legend_bg"] if contrast(t["legend_bg"], c) >= contrast(t["label"], c) else t["label"]} for c in seen]


def _page_frame(base_defs, blocks, cfg, collections, credit_rows, ctl, defs, engine, findings, names_on, panel_cfg, plan, s3, search_field, source_counts, spec_in, story_cfg, t, tiles, time_cfg):
    """build_page, stage 8 (1.9.0): the frame: webmap.frame, the credits corner, the brand mark, search and the panel. Split from build_page() unchanged."""
    # ---- the frame (1.1.0): webmap.frame, the credits corner, the brand chip, the layer names and the playback label
    import credits
    import webmap_frame as wf
    # 5.24.0 (spec one-contract W4; audits PS-02, PAR-08): `elements.title.on`, `elements.legend.on`, `elements.logo.on` and
    # `elements.scale_bar.on` did nothing on a page (an asked `elements.logo.on: false` kept the logo). They are read here from the
    # MapSpec as the rules left it (`spec_in`: the plan's own copy has the static picture's scale bar switched off by web_edit).
    fc, ffs = wf.resolve(spec_in.get("webmap") or {}, story=bool(story_cfg), time_on=bool(time_cfg), three_d=bool(s3), delivery=cfg["delivery"], engine=engine,
                         elements=spec_in.get("elements") or {})
    findings += ffs
    findings += wf.layer_names(defs, blocks, spec_in.get("layers") or [])
    credit_list, cfs = wf.credit_items(credit_rows)
    findings += cfs
    findings += wf.check_required(credit_list, credits.asked(credit_rows))
    bd = wf.brand(plan, fc, t)
    shown_ids = [d for d in defs if not d["context"]]
    has_details = bool(panel_cfg) or (fc["popups"] != "off" and any(d.get("popup") for d in defs))
    layers_on = not (set(fc["_layers_off"]) >= {"layer_switcher"} and (len(base_defs) <= 1 or "basemap_switcher" in fc["_layers_off"]))
    want_tabs = [x for x in (fc["panel"].get("tabs") or wf.TABS) if x in wf.TABS and x not in fc["_drop_tabs"]]
    have = {"story": bool(story_cfg), "legend": bool(blocks), "layers": layers_on and (bool(shown_ids) or len(base_defs) > 1 or names_on), "details": has_details, "about": True}
    tabs = [x for x in want_tabs if have.get(x)][:5]
    # 5.24.0 (audit PS-02): what the page shows, said as it is (the result's `web.controls` said logo, legend and title_panel on for a
    # page that had none of them). The legend is on the page when its tab is, or when it floats on a page with no panel.
    fc["legend"]["on"] = bool(blocks) and not fc["legend"].get("off") and ("legend" in tabs or fc["panel"]["show"] == "off")
    ctl["logo"] = bd["show"] != "off"
    ctl["legend"] = bool(fc["legend"]["on"])
    ctl["title_panel"] = fc["panel"]["show"] != "off"
    ctl["title"] = fc.get("title") != "off" and (fc["panel"]["show"] != "off" or fc.get("title_chip", "auto") not in ("off", False))
    default_tab = fc["panel"].get("default_tab") or "auto"
    if default_tab == "auto" or default_tab not in tabs:
        default_tab = "story" if "story" in tabs else ("legend" if "legend" in tabs else (tabs[0] if tabs else "about"))
    fc["panel"]["default_tab"] = default_tab
    named = sum(len(collections[d["id"]]["features"]) for d in defs if d.get("searchable") and d["id"] in collections) + sum(
        (tiles.get(d["id"]) or {}).get("features", 0) for d in defs if d.get("searchable"))
    named = max(named, sum(source_counts.get(d["id"], 0) for d in defs if d.get("searchable")))
    if fc["search"] == "auto":
        tsearch = bool(search_field or names_on) and (named > wf.SEARCH_AUTO_MIN or bool(cfg["asked_controls"].get("search")))
    else:
        tsearch = fc["search"] in ("on", True) and bool(search_field or names_on)
    ctl["search"] = tsearch
    ctl["scale"] = bool(fc["scale_bar"]) and not _is_cartogram(spec_in)      # 5.21.0: a cartogram has no ground scale
    # 5.25.11 (run 18, issue 54-22): a scale bar the MapSpec asks for by name stays on a pitched (3D) page, measured across the middle of
    # the view and labelled so; left to the default it is shown in 2D only
    ctl["scale_3d"] = bool(ctl["scale"]) and (((spec_in.get("elements") or {}).get("scale_bar") or {}).get("on") is True)
    ctl["popups"] = fc["popups"] != "off"
    any_dl = any(d["downloadable"] for d in defs)
    ctl["data_download"] = bool(any_dl and "download" in fc["tools"])
    tools, tfs, tool_notes = wf.tools_for(fc, engine=engine, downloadable=bool(any_dl), share=bool(ctl["share_state_in_url"]))
    findings += tfs
    if engine != "maplibre" and "save_image" in tools and "print" in tools:
        tools.remove("save_image")                        # the Leaflet page saves its picture through Print (Save as PDF)
    pbk = fc["playback"]
    tdisp = None
    if time_cfg:
        tdisp = wf.period_display(time_cfg, pbk.get("label"), (spec_in.get("webmap") or {}).get("time", {}).get("decimals"),
                                  (spec_in.get("webmap") or {}).get("time", {}).get("format"))
        if not pbk.get("label") and time_cfg.get("num") and any(" to " in x for x in time_cfg["labels"]):
            findings.append(finding("MAP-WEB-022", "INFO", "the playback label shows each period as a range ('6 to 6.2'); set webmap.frame.playback.label (for example "
                                    "\"km {end}\") to say what the numbers are"))
        tw = (spec_in.get("webmap") or {}).get("time") or {}
        if tw.get("label_format") and time_cfg.get("num") and not pbk.get("label"):     # 1.3.0: "km {value:.1f}" for a numeric field
            lo_, st_ = float(time_cfg["num"]["lo"]), float(time_cfg["num"]["step"])
            try:
                tdisp = [format_period_label(tw["label_format"], lo_ + k * st_) for k in range(len(time_cfg["labels"]))]
            except ValueError as ex:
                raise mp.PlanError(str(ex), gc.EXIT_USAGE) from None
        if tw.get("labels"):                              # 1.3.0: {value: label} renames periods for display; a chapter still names the value
            ren = {str(k): str(v) for k, v in tw["labels"].items()} if isinstance(tw["labels"], dict) else {}
            if isinstance(tw["labels"], list):            # 4.1.0: a list names the periods in order
                ren = {str(lab): str(v) for lab, v in zip(time_cfg["labels"], tw["labels"])}
            num = time_cfg.get("num")
            # 4.1.0: with step 2 a period is "20 to 22"; its label is found by its first value (20) too
            starts = ([f"{float(num['lo']) + k * float(num['step']):g}" for k in range(len(time_cfg["labels"]))] if num
                      else [None] * len(time_cfg["labels"]))
            tdisp = [ren.get(str(lab), ren.get(st, d) if st is not None else d) for lab, d, st in zip(time_cfg["labels"], tdisp, starts)]
        time_cfg["display"] = tdisp
        if pbk["mode"] == "slider":
            time_cfg["play"] = False
        if not pbk["on"]:                                  # no dock: the time is fixed at its first period (time.start)
            findings.append(finding("MAP-WEB-022", "INFO", f"the playback dock is off (webmap.frame.playback); the page shows period {time_cfg['labels'][max(0, min(len(time_cfg['labels']) - 1, time_cfg['start']))]} only"))
    return bd, credit_list, default_tab, fc, findings, pbk, tabs, tdisp, tool_notes, tools, tsearch, wf


def _sized_unasked(plan, d: dict, cfg: dict) -> bool:
    """5.25.7 (run 16, 46-9): a proportional layer's circle sizes are the picture; clustered, 400 million-person cities became count bubbles
    and the sizes the key named were lost. It is drawn as its circles unless clustering is asked for (webmap.controls cluster)."""
    if (cfg.get("asked_controls") or {}).get("cluster"):
        return False
    lp = next((x for x in plan.layers if x.id == d.get("id")), None)
    if d.get("side") and lp is not None and len(lp.gdf) <= COMPARE_POINTS_UNCLUSTERED:
        # 5.25.16 (run 23, item 68): 863 stops under a swipe became the same count bubbles on both sides; the change is in each point's colour
        return True
    return lp is not None and lp.role == "proportional"


def _page_config_tabs(base_defs, bbox, bd, bdefs, blocks, bundled_max, cfg, clusters, compare_cfg, conf, credit_list, credit_rows, ctl, default_tab, defs, els, engine, fc, feature_labels, findings, images, label_zoom, max_zoom, mb, min_zoom, names_on, names_stats, notes, notes_lines, p3, pad_pct, panel_cfg, pbk, plan, print_pics, rendered, s3, search_field, search_idx, search_packed, source_counts, spec, spec_in, story_cfg, subtitle, t, tabs, tdisp, tiles, time_cfg, title, title_el, tool_notes, tools, tsearch, w3, wf, wgs):
    """build_page, stage 9 (1.9.0): the page configuration the script reads, and the tabs of the panel. Split from build_page() unchanged."""
    # ---- page configuration
    import map_brand
    units_ = page_units(spec_in, wgs, plan)          # 5.24.0 (audit PAR-18): the scale control and the measure tool by the print bar's rule
    if units_["note"] and units_["note"] not in notes:
        notes.append(units_["note"])
    page_cfg = {
        "engine": engine, "minZoom": min_zoom, "maxZoom": max_zoom, "bundledMaxZoom": bundled_max, "bundledDetailZoom": bundled_detail_zoom(plan), "bounds": [round(v, 5) for v in bbox],
        **({"globe": {k: v for k, v in plan._web_globe.items() if k != "note"}} if engine == "maplibre" and getattr(plan, "_web_globe", None) else {}),
        "maxBounds": [[mb[1], mb[0]], [mb[3], mb[2]]], "padding": int(max(8, min(80, pad_pct * 6))), "controls": ctl, "layers": defs, "bundled": bdefs,
        "basemaps": [{k: v for k, v in b.items() if k in ("id", "mode", "url", "attribution", "maxZoom", "nativeMaxZoom", "nativeMinZoom", "zoomOffset", "tileSize", "host", "wordmark", "treatment")}
                     for b in base_defs],
        **({"sizeBudgetMb": float((spec_in.get("webmap") or {})["size_budget_mb"])} if (spec_in.get("webmap") or {}).get("size_budget_mb") else {}),
        "searchField": search_field, "searchNames": bool(tsearch and names_on), "imperial": units_["imperial"], "metric": units_["metric"],
        "noDataLabel": lg.NO_DATA_LABEL, "pointOpacity": POINT_OPACITY, "downloadName": f"{plan.spec['id']}.geojson",
        "names": {"id": NAMES_ID, "on": names_on, "tier": names_stats.get("tier")}, "featureLabels": feature_labels, "labelZoom": label_zoom,
        "imagePanes": images > 0, "units": units_["measure"], "time": time_cfg, "compare": compare_cfg, "locale": gl.plan_locale(plan),
        "legend": export_legend(blocks if fc["legend"].get("on", True) else []), "searchIndex": search_idx, "searchPacked": {k: f"gmap-search-{k}" for k in search_packed},
        "tokens": {**{k: t[k] for k in ("label", "land", "water", "legend_bg", "legend_frame", "frame", "emphasis", "background")},
                   "label_halo": t.get("label_halo") or t["background"]},             # 2.3.0: the halo of the story's marks, as in print
        # the PNG text chunks of the print PNG, base64 so the page text holds none of their words (the brand lint reads the page for them)
        "export": {"fileName": f"{plan.spec['id']}.png", "text64": base64.b64encode(json.dumps(map_brand.props_for(plan.brand, plan.manifest, "png")["tEXt"]).encode("ascii")).decode("ascii")},
        "frame": {"preset": fc["preset"], "panel": {k: fc["panel"][k] for k in ("show", "side", "width", "start", "remember", "default_tab", "phone_start")},
                  "playback": {k: pbk.get(k) for k in ("mode", "position", "speeds", "loop", "autoplay")} | {"on": pbk["on"]},
                  "legend": {"float": bool(fc["legend"]["float"]), "toggles": bool(fc["legend"].get("toggles", True))},
                  "brand": {"show": bd["show"], "name": bd["name"]}, "attribution": fc["attribution"], "popups": fc["popups"], "shortcuts": fc["shortcuts"],
                  "fade_rail": fc["fade_rail"], "tools": tools, "delivery": fc["delivery"],
                  "credits": [{k: it[k] for k in ("key", "holder", "corner", "links", "full", "required", "collapse", "export", "short", "dynamic", "bases", "layers", "always", "covers", "logo")} for it in credit_list]},
    }
    if any((d.get("style") or {}).get("pointer") for d in defs):
        page_cfg["pointer"] = POINTER_D                  # 1.14.0: the direction-of-travel symbol's outline (both engines)
    if engine == "maplibre":
        page_cfg["ml"] = {"pmtiles": [{"key": tl["key"], "el": f"gmap-pmtiles-{tl['key']}"} for tl in tiles.values()]
                          + [{"key": b["key"], "el": f"gmap-pmtiles-{b['key']}"} for b in base_defs if b.get("key")],
                          "tiles": {lid: {"key": tl["key"], "sourceLayer": tl["source_layer"], "pointsZoom": tl["points_zoom"],
                                          "layers": tl["layers"], "features": source_counts[lid] - int(tl.get("dropped_subpixel") or 0),
                                          **({"dropped_subpixel": int(tl["dropped_subpixel"])} if tl.get("dropped_subpixel") else {})} for lid, tl in tiles.items()},
                          "clusters": {lid: {"pointsZoom": c["points_zoom"]} for lid, c in clusters.items()}}

        if p3 and p3["dem"]:
            page_cfg["ml"]["dem"] = w3.dem_config(p3["dem"])
        if p3 and p3.get("links3d"):
            page_cfg["ml"]["links3d"] = p3["links3d"]          # 1.15.0: links drawn and picked by the page's own WebGL layer
        if p3 and p3.get("undersides"):
            page_cfg["ml"]["undersides"] = p3["undersides"]    # 1.16.0: the undersides of raised extrusions (a roof canopy from below)
    if p3:
        page_cfg["view3d"] = p3["cfg"]
    story_in = cfg["story"] or {}
    if story_cfg:
        page_cfg["story"] = {"chapters": [{k: c.get(k) for k in ("title", "view", "layers", "time", "select", "id", "hl", "marks")} for c in story_cfg["chapters"]],
                             "hl_layers": sorted({c["hl"] for c in story_cfg["chapters"] if c.get("hl")}),
                             "navigation": story_in.get("navigation") or "buttons", "follow_time": bool(story_in.get("follow_time")),
                             "printPictures": print_pics}
    if panel_cfg:
        page_cfg["panel"] = panel_cfg

    # ---- the panel's tabs
    wid = esc
    lyr_names = {d.get("id"): d.get("name") for d in defs if isinstance(d, dict)}   # 5.21.1 (item 13): the eye says the layer's name, not its id
    import space_time as _stl
    blocks = _stl.legend_order(blocks)                    # 5.23.0: a cube's lit slice keyed before its faint earlier periods
    # 5.24.0 (audits PS-02, PAR-08): elements.legend.counts for every classed key, a layer's own legend.counts winning, as map_render does
    counts_default = (els.get("legend") or {}).get("counts")
    for b in blocks:
        own = ((next((l.spec for l in plan.layers if l.id == b.get("layer")), None) or {}).get("legend") or {}).get("counts")
        if own is not None:
            b["counts"] = own
        elif counts_default and "counts" not in b:
            b["counts"] = counts_default
    seen_keys: dict = {}
    for b in blocks:
        if b.get("kind") == "ramp" or b.get("counts") or b.get("zoomed") or not b.get("title") or len(b.get("items") or []) < 3:
            continue
        sig_ = (b["kind"], json.dumps([{k: v for k, v in it.items() if k not in ("count", "n")} for it in b["items"] if isinstance(it, dict)], sort_keys=True, default=str))
        if sig_ in seen_keys and seen_keys[sig_] != b["title"]:
            b["same_as"] = seen_keys[sig_]
        seen_keys.setdefault(sig_, b["title"])
    legend_inner = "".join(wf.legend_block(b, toggles=bool(fc["legend"].get("toggles", True)), legend_html=legend_block_html(b),
                                           name=lyr_names.get(b.get("layer"))) for b in blocks)
    if bool(fc["legend"].get("toggles", True)):
        # 5.22.0 (run day 5, items 13, 14): the relief and contours have no key, so the Legend tab had no eye for them and a page without the
        # Layers tab could not switch them off; each gets a row with its eye under the keys
        keyed = {b.get("layer") for b in blocks}
        for d in defs:
            if isinstance(d, dict) and not d.get("context") and d.get("role") in ("hillshade", "contour") and d.get("id") not in keyed:
                legend_inner += wf.legend_block({"layer": d["id"]}, toggles=True, name=d.get("name"),
                                                legend_html=(f'<section class="gm-lg" data-legend-for="{esc(d["id"])}"><h3>{esc(d.get("name") or d["id"])}</h3>'
                                                             "</section>"))
    tot = totals_html(plan, defs, source_counts, spec)
    if tot:
        legend_inner = tot + legend_inner
        notes.append("the Legend tab opens with each data layer's total, side by side (webmap.totals: false leaves them out)")
    src_line = data_source_line(plan, credit_rows) if blocks else ""
    if src_line:
        legend_inner += f'<p class="gm-note gm-lg-src">{esc(src_line)}</p>'
    legend_title = str((els.get("legend") or {}).get("title") or "").strip()   # 5.24.0 (PS-02, PAR-08): the legend's own title heads the tab, as on print
    if legend_title and blocks:
        legend_inner = f'<h2 class="gm-h gm-lg-title">{esc(legend_title)}</h2>' + legend_inner
    float_inner = "".join(legend_block_html(b) for b in blocks) if fc["panel"]["show"] == "off" else ("" if not blocks else " ")   # with a panel, frame.js copies its Legend tab
    if legend_title and float_inner.strip():
        float_inner = f'<h2 class="gm-h gm-lg-title">{esc(legend_title)}</h2>' + float_inner
    if not fc["legend"].get("on", True):
        float_inner = ""                                  # 5.24.0 (audits PS-02, PAR-08): a legend switched off is not offered floating either
    panes = {}
    if "story" in tabs:
        panes["story"] = wf.story_tab(story_cfg, message=str(story_in.get("claim") or spec["message"]), cards=story_in.get("cards") or "compact", time_display=tdisp,
                                      panel_cfg=panel_cfg)                     # 2.0.0: a story from beats leads with its claim
    if "legend" in tabs:
        panes["legend"] = legend_inner
    if "layers" in tabs:
        panes["layers"] = wf.layers_tab(defs, blocks, base_defs if len(base_defs) > 1 and "basemap_switcher" not in fc["_layers_off"] else [],
                                        names_id=NAMES_ID if names_on else None, three_d=(p3["cfg"] if p3 and (p3["cfg"] or {}).get("terrain") else None),
                                        rows=("layer_switcher" not in fc["_layers_off"]))
    if "details" in tabs:
        panes["details"] = (f'<p id="gm-details-hint" class="gm-hint">{wid((panel_cfg or {}).get("hint") or "Click a feature on the map to see its details here.")}</p>'
                            f'<div id="gm-details-feature"></div>'
                            + (f'<h2>{wid(panel_cfg["title"])}</h2><p id="gm-kpi-what" aria-live="polite">{wid(panel_cfg["hint"])}</p><dl id="gm-kpi-dl"></dl>' if panel_cfg else ""))
    notes_lines = list(notes_lines) + tool_notes
    if "about" in tabs:
        panes["about"] = wf.about_tab(plan, message=spec["message"], rows=credit_rows, notes_lines=notes_lines, base_defs=base_defs, brand=bd, house=plan.manifest.get("house_brand") == plan.brand,
                                      made=f'{plan.manifest.get("plugin_name", "geo-mapping")} {plan.manifest.get("version", "")}'.strip(),
                                      date=gl.plan_date_text(plan, today()), shortcuts=fc["shortcuts"])
    title_on = fc.get("title") != "off"                   # 5.24.0 (audits PS-02, PAR-08): elements.title.on: false, as on paper
    frame_parts = wf.markup(fc=fc, tabs=tabs, panes=panes, default_tab=default_tab, title=title if title_on else "", subtitle=subtitle if title_on else "",
                            tagline=(title_el.get("tagline") or "") if title_on else "", logo=logo_html(plan, t["legend_bg"]) if bd["show"] == "chip" else "",
                            small_logo=logo_html(plan, t["legend_bg"], 20) if bd["show"] == "chip" else "", brand=bd, items=credit_list,
                            tools=tools, search=tsearch, search_field=search_field, names_on=names_on, three_d=bool(s3), engine=engine,
                            story=story_cfg, time_cfg=time_cfg, tdisp=tdisp, float_legend=float_inner, has_wordmark=any(b.get("wordmark") for b in base_defs),
                            share=bool(ctl["share_state_in_url"]))
    if not title_on:                                      # no empty heading and no empty title chip left behind
        frame_parts = {k: v.replace('<h1 id="gm-title"></h1>', "").replace('<span class="gm-ct"></span>', "") for k, v in frame_parts.items()}
    extra_ui = ""
    if fc["panel"]["show"] != "off" and fc["legend"].get("on", True):
        # 5.25.17 (run 24, item 71): a picture's classes (the ice's height) come after the data drawn on it, whose classes were the ones cut
        pic_ = {x.get("id") for x in defs if x.get("kind") == "image"}
        extra_ui += minikey_html(sorted(blocks, key=lambda b: b.get("layer") in pic_), totals_of(plan, defs, source_counts, spec), defs)
    if "measure" in tools:
        extra_ui += '<div id="gm-measure" role="status" aria-live="polite" hidden></div>\n'
    if compare_cfg:
        pos = max(5.0, min(95.0, 100 * compare_cfg["position"]))
        extra_ui += (f'<div id="gm-compare" role="separator" aria-orientation="vertical" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{pos:.0f}" style="left:{pos:.2f}%">'
                     f'<button type="button" aria-label="Drag, or use the arrow keys, to move the divider. Left: {esc(compare_cfg["leftLabel"])}. Right: {esc(compare_cfg["rightLabel"])}">&#8249;&#8250;</button></div>\n'
                     # 5.25.10 (run day 18, issue 52-12): the tags start beside the divider where it is, not at the middle of the map
                     f'<p class="gm-cmp-tag" id="gm-cmp-tag-l" style="right:calc({100 - pos:.2f}% + 8px)">{esc(compare_cfg["leftLabel"])}</p>'
                     f'<p class="gm-cmp-tag" id="gm-cmp-tag-r" style="left:calc({pos:.2f}% + 8px)">{esc(compare_cfg["rightLabel"])}</p>\n')
    # 5.24.0 (spec one-contract W6; audit PAR-01, PAR-15): the banner's classes, its text and its colour are confidentiality.py's, the
    # same as on the print map (the default text stood here, in map_render and in qgis_layout)
    banner_, need_banner, banner_off = cfd.banner_state(plan, els, t)
    conf_html = ""
    if banner_ is not None:
        conf_html = f'<div class="gm-conf" role="note" data-class="{esc(banner_["class"])}">{esc(banner_["text"])}</div>'
    elif banner_off:
        findings.append(finding("MAP-LIC-007", "BLOCK", cfd.off_message(plan, need_banner)))
    # 5.24.0 (audit PAR-17): the page's description took the print sheet's ("Scale about 1:1,070,000"); a page has no fixed scale, and the
    # fallback picture is shown at whatever size the window is, so the description is written without one
    import map_render as mr
    alt = mr.alt_text(plan, title, blocks, {})
    summary = (f"<p>{esc(alt)}</p><ul>" + "".join(f"<li>{esc(d['title'])}: {esc(d['role'])}, {source_counts.get(d['id'], 0) if d['kind'] != 'image' else 0} features</li>" for d in defs) + "</ul>")
    fb_img = noscript = ""
    if cfg["fallbacks"]["static_image"]:
        # one copy of the picture: shown when the engine cannot start, and, with scripts off, by the noscript style (M14: it was carried twice)
        fb_uri = fallback_uri(rendered, title, notes)
        fb_img = f'<figure id="gm-fallback" hidden><img alt="{esc(alt)}" src="{fb_uri}"></figure>'
        noscript = '<noscript><style>#gm-fallback[hidden]{display:flex!important}#gm-map{display:none}</style></noscript>'
    return conf_html, extra_ui, fb_img, frame_parts, map_brand, noscript, page_cfg, summary


def _page_document(audience, base_defs, bd, cfg, clusters, collections, compare_cfg, conf, conf_html, credit_list, ctl, defs, engine, engine_why, entries, extra_ui, fb_img, fc, findings, fit, flat_profiles, frame_parts, h, hosts, live_defs, map_brand, max_zoom, min_zoom, ml, noscript, notes, p3, page_cfg, panel_cfg, payload_features, plan, rendered, search_field, search_packed, source_counts, spec, story_cfg, story_pics, summary, t, tabs, tiles, time_cfg, title, tools, w3, wf, wlv, wml, ws):
    """build_page, stage 10 (1.9.0): the head (stamps, hidden accreditation, host manifest, CSP), the vendor scripts and data blobs, and the document. Split from build_page() unchanged."""
    # ---- head: stamps, hidden accreditation, host manifest, CSP
    props = map_brand.props_for(plan.brand, plan.manifest, "html")
    root_attrs = " ".join(f'{k}="{esc(v)}"' for k, v in props["root_attributes"].items())
    metas = "".join(f'<meta name="{esc(m["name"])}" content="{esc(m["content"])}">' for m in props["meta"])
    tile_hosts = [h["host"] for h in hosts]
    raster_hosts = [b["host"] for b in base_defs if b["mode"] == "tiles"]
    fetch_hosts = [b["host"] for b in base_defs if b["mode"] == "vector" and b.get("host")]
    if engine == "maplibre":
        fetch_hosts += raster_hosts                  # MapLibre fetches raster tiles with fetch(): connect-src, and no img-src host (test_m14_web proves both)
    logo_hosts = []
    for b in base_defs:                              # 0.16.0: a provider's logo, read from its stylesheet on the tile host; 1.1.0: or its own picture
        if b.get("wordmark") and b["wordmark"].get("css"):
            fetch_hosts.append(urllib.parse.urlsplit(b["wordmark"]["css"]).hostname)
        elif b.get("wordmark") and b["wordmark"].get("img"):
            logo_hosts.append(urllib.parse.urlsplit(b["wordmark"]["img"]).hostname)
    live_img, live_conn = wlv.hosts_for(live_defs, engine)
    csp = wml.csp(engine, list(dict.fromkeys((raster_hosts if engine == "leaflet" else []) + live_img + logo_hosts)), list(dict.fromkeys(fetch_hosts + live_conn)),
                  self_fetch=any(b.get("beside") for b in base_defs))
    robots = '<meta name="robots" content="noindex,nofollow">' if (cfd.layers(plan, "page_indexable") or audience in ("internal",)) else ""
    page_js = asset_web("page.js")
    leaflet_v, page_script_html = wl2.wanted(spec), None       # 5.23.0 (TODO: Leaflet 2.0)
    if engine == "maplibre":
        lib_js, lib_css, pm_js = wml.vendor_text("maplibre-gl.js"), wml.vendor_text("maplibre-gl.css"), wml.vendor_text("pmtiles.js")
        libs = [{"name": "maplibre-gl", "version": wml.MAPLIBRE_VERSION, "inlined": True, "license": "BSD-3-Clause",
                 "sha256": {"maplibre-gl.js": sha256_text(lib_js), "maplibre-gl.css": sha256_text(lib_css)}},
                {"name": "pmtiles", "version": wml.PMTILES_VERSION, "inlined": True, "license": "BSD-3-Clause", "sha256": {"pmtiles.js": sha256_text(pm_js)}}]
        lic_txt = (wml.vendor_text("LICENSE-maplibre-gl.txt") + "\n\npmtiles " + wml.PMTILES_VERSION + "\n" + wml.vendor_text("LICENSE-pmtiles.txt")).replace("*/", "* /").replace("-->", "- ->")
        head_vendor = (f'<!-- gmap:vendor:begin maplibre-gl {wml.MAPLIBRE_VERSION}, pmtiles {wml.PMTILES_VERSION} (BSD-3-Clause)\n{lic_txt}\n-->\n'
                       f'<style id="gm-maplibre-css">{lib_css}</style>\n<!-- gmap:vendor:end -->\n')
        body_vendor = (f'<!-- gmap:vendor:begin maplibre-gl {wml.MAPLIBRE_VERSION} -->\n<script id="gm-maplibre-js">{lib_js}</script>\n'
                       f'<script id="gm-pmtiles-js">{pm_js}</script>\n<!-- gmap:vendor:end -->\n')
        engine_js = asset_web("engine-maplibre.js")
        blobs = (f'<script type="application/json" id="gmap-style">{script_json(ml["style"])}</script>\n'
                 f'<script type="application/json" id="gmap-glyphs">{script_json(ml["glyphs"])}</script>\n'
                 + (f'<script type="application/octet-stream" id="gmap-dem">{base64.b64encode(p3["dem"]["blob"]).decode("ascii")}</script>\n' if p3 and p3["dem"] else "")
                 + (f'<script type="application/octet-stream" id="gmap-profiles">{w3.b64_json(p3["profiles"])}</script>\n' if p3 and p3["profiles"] else "")
                 + (f'<script type="application/octet-stream" id="gmap-profiles">{w3.b64_json(flat_profiles)}</script>\n' if flat_profiles else "")
                 + "".join(f'<script type="application/octet-stream" id="gmap-search-{esc(k)}">{v}</script>\n' for k, v in search_packed.items())
                 + "".join(f'<script type="application/octet-stream" id="gmap-pmtiles-{tl["key"]}">{tl["b64"]}</script>\n' for tl in tiles.values())
                 + "".join(f'<script type="application/octet-stream" id="gmap-pmtiles-{b["key"]}">{b["b64"]}</script>\n' for b in base_defs if b.get("key")))
    else:
        # 5.23.0 (TODO, waiting list: Leaflet 2.0): webmap.leaflet "2" (or GMAP_LEAFLET=2) builds the page on Leaflet 2.0 (webmap_leaflet2)
        lf_ver, lf_dir = (wl2.LEAFLET2_VERSION, wl2.LEAFLET2_DIR) if leaflet_v == "2" else (LEAFLET_VERSION, "leaflet")
        lib_js, lib_css = vendor("leaflet.js", lf_dir), vendor("leaflet.css", lf_dir)
        libs = [{"name": "leaflet", "version": lf_ver, "inlined": True, "license": "BSD-2-Clause",
                 "sha256": {"leaflet.js": sha256_text(lib_js), "leaflet.css": sha256_text(lib_css)}}]
        lic_txt = vendor("LICENSE", lf_dir).replace("*/", "* /")
        head_vendor = f'<!-- gmap:vendor:begin leaflet {lf_ver} (BSD-2-Clause)\n{lic_txt}\n-->\n<style id="gm-leaflet-css">{lib_css}</style>\n<!-- gmap:vendor:end -->\n'
        body_vendor = f'<!-- gmap:vendor:begin leaflet {lf_ver} -->\n<script id="gm-leaflet-js">{lib_js}</script>\n<!-- gmap:vendor:end -->\n'
        if clusters:                                 # 5.20.0: Leaflet.markercluster, only on a page that clusters a layer
            mc_js, mc_css = vendor("leaflet.markercluster.js", MARKERCLUSTER_DIR), vendor("MarkerCluster.css", MARKERCLUSTER_DIR)
            libs.append({"name": "leaflet.markercluster", "version": MARKERCLUSTER_VERSION, "inlined": True, "license": MARKERCLUSTER_LICENSE,
                         "sha256": {"leaflet.markercluster.js": sha256_text(mc_js), "MarkerCluster.css": sha256_text(mc_css)}})
            mc_lic = vendor("LICENSE", MARKERCLUSTER_DIR).replace("*/", "* /").replace("-->", "- ->")
            head_vendor += (f'<!-- gmap:vendor:begin leaflet.markercluster {MARKERCLUSTER_VERSION} ({MARKERCLUSTER_LICENSE})\n{mc_lic}\n-->\n'
                            f'<style id="gm-markercluster-css">{mc_css}</style>\n<!-- gmap:vendor:end -->\n')
            body_vendor += (f'<!-- gmap:vendor:begin leaflet.markercluster {MARKERCLUSTER_VERSION} -->\n<script id="gm-markercluster-js">{mc_js}</script>\n'
                            '<!-- gmap:vendor:end -->\n')
        engine_js = asset_web("engine-leaflet.js")
        blobs = ""
        if leaflet_v == "2":                         # 5.23.0: one module script carries Leaflet 2.0, markercluster's ES build and the page code
            mc_esm = vendor(wl2.MARKERCLUSTER_ESM, MARKERCLUSTER_DIR) if clusters else None
            body_vendor = ""                        # the libraries sit inside gm-page-js, each between its vendor markers
            if clusters:
                libs[-1]["sha256"]["leaflet.markercluster.js"] = sha256_text(mc_esm)
            page_script_html = wl2.page_script(lib_js, engine_js, asset_web("frame.js"), page_js, cluster_esm=mc_esm)
    manifest = {"schema": "gmap-host-manifest/1", "hosts": hosts, "libraries": libs, "analytics": False}
    map_div = '<div id="gm-map" role="application" aria-label="Interactive map: {t}. {m}"></div>'.format(t=esc(title), m=esc(spec["message"]))
    story_print = ws.print_html(story_cfg, story_pics, title=title, message=spec["message"]) + "\n" if story_cfg else ""
    root_cls = f' class="gm-frame gm-preset-{fc["preset"]} gm-side-{fc["panel"]["side"]}{" gm-story-page" if story_cfg else ""}{" gm-nopanel" if fc["panel"]["show"] == "off" else ""}"'
    frame_css = wf.css(t, fc["panel"]["width"], spec.get("elements") or {})     # 5.24.0 (PS-02): the logo's corner the MapSpec names
    frame_js = asset_web("frame.js")
    classic_page_script = f'<script id="gm-page-js">{engine_js}\n{frame_js}\n{page_js}</script>'
    doc = (
        f'<!doctype html>\n<html lang="en" {root_attrs} data-map-id="{esc(plan.spec["id"])}" data-engine="{engine}">\n<head>\n<!-- adocs:no-furniture reason="a map page with its own frame, brand mark and credits" -->\n<meta charset="utf-8">\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{esc(title)}</title>\n'
        f'<meta name="description" content="{esc(spec["message"])}">\n{robots}{metas}\n'
        f'<meta http-equiv="Content-Security-Policy" content="{esc(csp)}">\n'
        f'<style id="gm-font">{page_fonts(plan)}</style>\n'
        f'{head_vendor}'
        f'<style id="gm-style">{pack_css(plan, build_css(t))}</style>\n<style id="gm-frame-css">{pack_css(plan, frame_css)}</style>\n</head>\n<body>\n{wf.sprite()}\n'
        f'<div id="gm-root" role="region" aria-label="{esc(title)}"{root_cls} data-panel="{"off" if fc["panel"]["show"] == "off" else "open"}" data-sheet="peek">\n'
        f'{frame_parts["panel"]}\n'
        f'<div id="gm-stage">\n{map_div}\n{fb_img}\n<div id="gm-banners" role="status" aria-live="polite"></div>\n{conf_html}\n{extra_ui}'
        f'{frame_parts["overlays"]}\n</div>\n'
        f'{frame_parts["menus"]}\n'
        f'<section class="gm-sr" id="gm-summary" aria-label="Text summary of the map">{summary}</section>\n</div>\n{noscript}\n'
        f'{story_print}'
        f'<script type="application/json" id="gmap-host-manifest">{script_json(manifest)}</script>\n'
        f'<script type="application/json" id="gmap-config">{script_json(page_cfg)}</script>\n'
        f'<script type="application/json" id="gmap-data">{script_json(collections)}</script>\n'
        f'{blobs}'
        f'{body_vendor}'
        f'{page_script_html or classic_page_script}\n</body>\n</html>\n'
    )
    data_bytes = len(script_json(collections).encode("utf-8")) + sum(len(tl["b64"]) for tl in tiles.values())
    report = {"map_window": rendered.report.get("map_window"),          # 0.26.0 (TODO M8): the print frame's window, as the GeoPDF and GeoTIFF carry it
              "engine": engine, "engine_why": engine_why, "features": payload_features, "source_features": source_counts, "data_bytes": data_bytes,
              "page_bytes": len(doc.encode("utf-8")), "hosts": tile_hosts, "controls": ctl,
              "layers": [d["id"] for d in defs], "basemaps": [b["id"] for b in base_defs], "min_zoom": min_zoom, "max_zoom": max_zoom, "confidential": conf,
              "confidentiality": cfd.summary(plan),          # 5.24.0: each confidential layer's class and what was done about precision
              "audience": audience, "delivery": cfg["delivery"], "contrast": round(contrast(t["label"], t["legend_bg"]), 2),
              "credits_contrast": round(contrast(t["label"], t["legend_bg"]), 2), "frame": {"preset": fc["preset"], "tabs": tabs, "tools": tools,
              "credits": [it["corner"] for it in credit_list if it["required"]], "brand": bd["show"]},
              "provider_limits": {b["id"]: b["nativeMaxZoom"] for b in base_defs if b["mode"] == "tiles"}, "fit_zoom": fit,
              "theme": cfg["theme"], "has_noindex": bool(robots), "confirm_publish": cfg["confirm_publish"], "search_field": search_field,
              "downloadable": [d["id"] for d in defs if d["downloadable"]], "notes": notes, "static_svg_bytes": len(rendered.svg.encode("utf-8")),
              "tiled": {lid: {"bytes": tl["bytes"], "layers": tl["layers"], "points_zoom": tl["points_zoom"]} for lid, tl in tiles.items()},
              "clusters": sorted(clusters), "time": time_cfg, "compare": compare_cfg, "csp": csp, "units": page_cfg["units"],
              "glyph_ranges": sorted(ml["glyphs"]) if ml else [], "glyph_missing": ml["glyph_missing"] if ml else [],
              "three_d": p3["report"] if p3 else None,
              "story": ({"chapters": len(story_cfg["chapters"]), "pictures": sum(1 for x in story_pics if x)} if story_cfg else None),
              "panel": [f["field"] for f in panel_cfg["fields"]] if panel_cfg else None,
              "live": [{"id": d["id"], "protocol": d["live"], "host": d["host"], "profile": d["profile"], "cors": bool(d.get("cors_checked"))} for d in live_defs],
              "live_hosts": sorted({d["host"] for d in live_defs})}
    import web_lint
    try:
        findings += web_lint.lint_page(doc, report, plan, [b for b in base_defs if b["mode"] in ("tiles", "vector")])
    except Exception as ex:  # noqa: BLE001 - 5.24.0 (spec one-contract W5; audit L-07): the build says it (`web` crashed, MAP-RUN-005)
        report["lint_crashed"] = f"{type(ex).__name__}: {str(ex)[:160]}"
    recs = tile_records(base_defs, entries)
    if engine == "leaflet":                          # 5.23.0 (TODO: Leaflet 2.0): which Leaflet the page runs on, and why a beta when it is one
        report["leaflet"] = wl2.LEAFLET2_VERSION if leaflet_v == "2" else LEAFLET_VERSION
        if wl2.note(leaflet_v):
            report["notes"] = list(report.get("notes") or []) + [wl2.note(leaflet_v)]
    return doc, findings, recs, report


def build_page(spec_path, *, brand: str | None = None, template: str | None = None, env=None, spec_edit=None) -> WebPage:
    """Plan, resolve the basemap, choose the engine, assemble and return the page text with its findings. Writes nothing."""
    import tempfile
    import ref_library as rl
    import map_render as mr
    import webmap_maplibre as wml
    spec_in = mp.layer_autos(gc.load_mapspec(Path(spec_path)))     # 5.24.0 (audit PS-11): `auto` written out is the default, as in the plan
    # 5.24.0 (spec one-contract W4; audits PS-01, RM-03, BLD-04): the page read its theme, controls, frame, 3D, basemap and context from
    # the file before the standing rules ran, so a road build said "theme: dark was not asked for; drawn as light" and drew it dark.
    # The rules (and the caller's edit: build_map's wrapper) act on this copy first, as they act on the plan's, and every read of
    # `spec_in` below sees what the plan sees: the intent's settings written in and, on the road, every unexplained deviation put back.
    _policy.for_plan(spec_in)
    try:
        if spec_edit is not None:
            spec_edit(spec_in)
    finally:
        _policy.end_plan(spec_in)
    import space_time as _stc                      # 5.23.0 (map-types spec T9): a cube's 3D, slider and engine, read from the spec as planned
    _stc.web_edit(spec_in)
    cfg = config_of(spec_in)
    mode = "screen" if cfg["theme"] == "dark" else "print"
    import webmap_live as wlv
    live_specs: list[dict] = []

    def edit(sp):                                  # 0.15.0: live service layers go to the page only; the plan and the static picture never see them
        if spec_edit is not None:                  # 5.20.0 (run day 2, platform item 2): the standing rules (build_map's policy edit), as on a print map
            spec_edit(sp)
        web_edit(sp)
        live_specs.extend(wlv.split(sp))
    import page_frame                              # 5.22.0 (run day 7, item 19): rasters read for the page's view, see-through on its basemap
    with page_frame.reading():
        plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, spec_edit=edit, use_tiles=False, direct_labels=False, keep_hidden=True)
    plan.notes += _stc.page_camera(plan, spec_in)     # 5.23.0 (cold read of the golden cube): opens on the densest slice, from its side
    spec = plan.spec
    t = plan.tokens
    findings: list[dict] = list(plan.findings) + pack_web_findings(plan)
    # 2.0.0: a MapSpec with a story: block and no chapters of its own gets its chapters from the beats (story.py); a chapter's highlight
    # (a beat's, or one written by hand) is worked out here, before the features are made, so each feature knows the chapters it stands out in
    import story as story_mod
    import webmap_story as ws
    if not cfg["story"] and story_mod.block(spec_in) is not None:
        cfg["story"], story_fs = story_mod.web_story(spec_in, plan)
        findings += story_fs
    findings += ws.chapter_highlights(plan, cfg["story"])
    ws.resolve_mark_places(plan, cfg["story"])        # 2.3.0: a chapter's marks found in the full layer data, before the page keeps its few fields
    notes = list(plan.notes)
    audience = spec.get("audience") or "external"
    ctl = cfg["controls"]
    import webmap_3d as w3
    import webmap_story as ws
    s3 = w3.settings(spec_in)                     # 3D (M15): terrain, extrusions, masts, links in the air; None on a flat page
    if ctl.get("compass") and not s3:
        findings.append(finding("MAP-WEB-015", "WARN", "the compass control is drawn on a 3D page only (webmap.view pitch or bearing, or webmap.3d): this page is north-up, so no arrow is needed"))
    pfields = [f["field"] for f in ws.panel_fields(cfg["panel"])]
    pfields += [str(((c or {}).get("select") or {}).get("field")) for c in ((cfg["story"] or {}).get("chapters") or []) if isinstance(c, dict) and (c.get("select") or {}).get("field")]

    base_defs, entries, findings = _page_basemaps(audience, cfg, env, findings, plan, rl, spec_in, spec_path)
    # 5.22.0 (run day 5, item 16): over a tile or vector basemap the page carries no detailed ground (Overture, OSM land): the tiles are the
    # ground, and the Natural Earth background stays under them only as the offline fallback
    plan._page_over_tiles = bool(base_defs and base_defs[0]["mode"] in ("tiles", "vector", "vector-file"))

    if base_defs and base_defs[0]["mode"] in ("tiles", "vector", "vector-file") and str((spec_in.get("context") or {}).get("preset") or "auto") == "auto":
        # 1.10.0: as on paper, a tile or vector basemap carries its own roads, water and built-up land; the bundled context pack over it
        # drew them twice. `context.preset` named in the MapSpec keeps it.
        ctx_n = len([l for l in plan.layers if l.role == "context"])
        if ctx_n:
            plan.layers = [l for l in plan.layers if l.role != "context"]
            plan.notes.append(f"context pack left out of the page: {base_defs[0]['title']} carries its own roads and water (name context.preset to keep it)")
    bdefs, blocks, brecs, collections, conf, defs, findings, flat_links, images, label_by_layer, live, live_defs, notes, payload_features, search_field, source_counts, tcfg, time_layers, vector_defs = _page_layers(cfg, ctl, findings, live_specs, notes, pfields, plan, s3, spec, spec_path, t, w3, wlv)

    # ---- time slider: periods from the time layers' values; the classes stay those of the whole layer (no re-classing per period)
    time_cfg = None
    if tcfg and time_layers and ctl["time_slider"]:
        lorder = next((l.spec.get("time_order") for l in plan.layers if l.id in time_layers and l.spec.get("time_order")), None)
        try:
            tp = time_periods({**tcfg, "_layer_order": lorder}, {lid: collections[lid] for lid in time_layers if lid in collections})
        except ValueError as ex:
            raise mp.PlanError(f"webmap.time: {ex}", gc.EXIT_USAGE) from None
        if tp.get("kind") == "named":                # 1.3.0 (R1-TIME)
            if tp.get("order_from") == "natural":
                findings.append(finding("MAP-WEB-042", "INFO", f"webmap.time: the {len(tp['labels'])} named periods are in natural order ({', '.join(tp['labels'][:4])}"
                                        + (", ..." if len(tp["labels"]) > 4 else "") + "); set the layer's time_order or webmap.time.order to give another"))
            if tp.get("hidden"):
                findings.append(finding("MAP-WEB-043", "WARN", f"webmap.time: {tp['hidden']} feature(s) have a period the order does not list "
                                        f"({', '.join(tp.get('unlisted', [])[:4])}); they are hidden while the slider is on", tp.get("unlisted")))
        if tp["labels"]:
            mode_t = tcfg.get("mode") or "period"
            time_cfg = {"labels": tp["labels"], "layers": sorted(time_layers), "mode": mode_t, "play": bool(tcfg.get("play", True)),
                        "intervalMs": int(tcfg.get("interval_ms") or 1200), "field": next(iter(time_layers.values())), "start": time_start(tcfg.get("start"), tp["labels"])}
            if tp.get("num"):
                time_cfg["num"] = {"lo": tp["num"]["lo"], "step": tp["num"]["step"]}
            if tp.get("starts"):
                time_cfg["starts"] = tp["starts"]
            if tp.get("kind") == "named":
                time_cfg["named"] = True
            notes.append(f"time slider: {len(tp['labels'])} periods ({tp['labels'][0]} to {tp['labels'][-1]}) on {', '.join(sorted(time_layers))}"
                         + (f"; {tp['missing']} feature(s) have no time and are hidden while the slider is on" if tp["missing"] else ""))
        else:
            findings.append(finding("MAP-WEB-022", "WARN", f"webmap.time: the time field has no values on layer(s) {', '.join(sorted(time_layers))}, so the page has no time slider"))
    elif tcfg and not time_layers:
        findings.append(finding("MAP-WEB-022", "WARN", "webmap.time is set but no layer has a time_field (or the field webmap.time.field names), so the page has no time slider"))
    for c in collections.values():                   # a time value never travels without its period number
        for f in c["features"]:
            f["properties"].pop("_tv", None)

    # ---- swipe compare
    compare_cfg = None
    cmp_in = cfg["compare"]
    if cmp_in and ctl["compare"]:
        ids_all = {d["id"] for d in defs}
        left, right = list(cmp_in.get("left") or []), list(cmp_in.get("right") or [])
        unknown = [x for x in left + right if x not in ids_all]
        if unknown:
            findings.append(finding("MAP-WEB-022", "BLOCK", f"webmap.compare names layer(s) the page does not have: {', '.join(unknown)}; the layers are {', '.join(sorted(ids_all))}", unknown))
        both = sorted(set(left) & set(right))
        if both:
            findings.append(finding("MAP-WEB-022", "BLOCK", f"webmap.compare puts {', '.join(both)} on both sides; a layer on both sides needs no listing"))
        if not unknown and not both and (left or right):
            title_of = {d["id"]: d["title"] for d in defs}
            compare_cfg = {"left": left, "right": right, "leftLabel": cmp_in.get("left_label") or ", ".join(title_of[x] for x in left) or "Both sides",
                           "rightLabel": cmp_in.get("right_label") or ", ".join(title_of[x] for x in right) or "Both sides", "position": float(cmp_in.get("position", 0.5))}
            for d in defs:
                d["side"] = "left" if d["id"] in left else ("right" if d["id"] in right else None)

    bbox, bundled_max, engine, engine_why, fit, h, hosts, max_zoom, mb, min_zoom, pad_pct, s3, vector_base, wgs = _page_engine_view(base_defs, cfg, collections, compare_cfg, ctl, defs, findings, live, live_defs, notes, payload_features, plan, s3, spec, time_cfg, vector_defs, w3, wlv, wml)

    clusters, feature_labels, findings, flat_profiles, label_zoom, ml, names_on, names_stats, notes, p3, search_idx, search_packed, tiles = _page_names_tiles(base_defs, bbox, bdefs, blocks, brecs, cfg, collections, ctl, defs, engine, findings, fit, flat_links, label_by_layer, max_zoom, min_zoom, mr, notes, pfields, plan, s3, search_field, t, tempfile, vector_base, vector_defs, w3, wml)

    blocks[:] = zoom_note(blocks, defs, fit)

    # ---- story and KPI panel (M15): the chapters checked against the page's layers, periods and features
    story_cfg, sfs, snotes = ws.plan(cfg["story"], defs, collections, time_cfg, bbox)
    findings += sfs
    notes += snotes
    panel_cfg, pfs = ws.panel_config(cfg["panel"], defs, {l.id: [c for c in l.gdf.columns if c != l.gdf.geometry.name] for l in plan.layers})
    findings += pfs

    # ---- text
    els = spec.get("elements") or {}
    title_el = els.get("title") or {}
    title = text_lint.title_text(spec)
    subtitle = title_el.get("subtitle") or ""
    rendered = mr.render(plan)          # the static map: the fallback image, and the same checks the print build makes
    import build_map as _bm
    if _bm._fetch_script_fonts(rendered):   # 5.25.13 (run 20, issue 60-24): the page's pictures fetch the Noto faces as the print build does
        rendered = mr.render(plan)
    findings += [f for f in rendered.findings if f["id"].startswith(("MAP-DATA", "MAP-CART", "MAP-LIC", "MAP-CRS")) and f["id"] not in PRINT_ONLY]
    import dem_coverage                  # 5.22.0 (run day 8, item 24): the relief's DEM against the page's own view, not the print frame
    import page_frame
    findings += dem_coverage.page_findings(plan, page_frame.view_lonlat(bbox), {x.get("layer") for x in findings if x.get("id") == "MAP-CART-040"})
    story_pics = []
    print_pics = str((cfg["story"] or {}).get("print_pictures", "on")).lower() if story_cfg else "on"
    if print_pics in ("true", "false"):
        print_pics = "on" if print_pics == "true" else "off"
    if story_cfg and print_pics != "off":   # a static picture per chapter through the print path, for the print view (1.1.0: on, off or first)
        tvals = time_values(plan, time_layers, time_cfg, tp if time_cfg else None)
        chs = story_cfg["chapters"][:1] if print_pics == "first" else story_cfg["chapters"]
        story_pics, pnotes = ws.pictures(spec_path, chs, brand=brand, template=template, mode=mode, base_edit=print_edit,
                                         time_cfg=time_cfg, time_values=tvals, title=title,
                                         uri=lambda r, t_, n_: fallback_uri(r, t_, n_, dpi=int((cfg["story"] or {}).get("print_dpi") or 96)))
        story_pics += [None] * (len(story_cfg["chapters"]) - len(story_pics))
        notes += pnotes
    elif story_cfg:
        story_pics = [None] * len(story_cfg["chapters"])
        notes.append("story: chapter print pictures are off (webmap.story.print_pictures: off); the print view carries each chapter's words")
    # the lines a source note carries beside its sources (an API's notice, an as-of date, how a measure was made); the sources are the About tab's own
    from display import credits as dc
    notes_lines = dc.notices(plan) if (els.get("source_note") or {}).get("on", True) else provenance.api_notice_lines(plan)
    # 5.24.0 (spec one-contract W6; audit PAR-07): the page's Notes held the source lines, the trademark line and the date; the
    # disclaimer and the projection note were print-only lines read nowhere in the page code. The small print is one list
    # (map_render.small_print), in the print footer's order; the projection note says the page's own projection beside the print map's
    notes_lines += mr.small_print(plan, els, medium="page")
    _mn = mercator_note(bbox)
    if _mn:
        notes_lines.append(_mn)
    date_line = mr.date_stamp_text(plan, els)
    if date_line:
        notes_lines.append(date_line)
    credit_rows = dc.merge(dc.page_claims(plan, defs, [(b["id"], base_entry(b, entries)) for b in base_defs if b["mode"] != "bundled"], brecs,
                                          names_stats.get("entries") or [], terrain=bool(p3 and p3["dem"])))

    bd, credit_list, default_tab, fc, findings, pbk, tabs, tdisp, tool_notes, tools, tsearch, wf = _page_frame(base_defs, blocks, cfg, collections, credit_rows, ctl, defs, engine, findings, names_on, panel_cfg, plan, s3, search_field, source_counts, spec_in, story_cfg, t, tiles, time_cfg)

    conf_html, extra_ui, fb_img, frame_parts, map_brand, noscript, page_cfg, summary = _page_config_tabs(base_defs, bbox, bd, bdefs, blocks, bundled_max, cfg, clusters, compare_cfg, conf, credit_list, credit_rows, ctl, default_tab, defs, els, engine, fc, feature_labels, findings, images, label_zoom, max_zoom, mb, min_zoom, names_on, names_stats, notes, notes_lines, p3, pad_pct, panel_cfg, pbk, plan, print_pics, rendered, s3, search_field, search_idx, search_packed, source_counts, spec, spec_in, story_cfg, subtitle, t, tabs, tdisp, tiles, time_cfg, title, title_el, tool_notes, tools, tsearch, w3, wf, wgs)

    doc, findings, recs, report = _page_document(audience, base_defs, bd, cfg, clusters, collections, compare_cfg, conf, conf_html, credit_list, ctl, defs, engine, engine_why, entries, extra_ui, fb_img, fc, findings, fit, flat_profiles, frame_parts, h, hosts, live_defs, map_brand, max_zoom, min_zoom, ml, noscript, notes, p3, page_cfg, panel_cfg, payload_features, plan, rendered, search_field, search_packed, source_counts, spec, story_cfg, story_pics, summary, t, tabs, tiles, time_cfg, title, tools, w3, wf, wlv, wml, ws)
    recs += provenance.name_records(names_stats.get("entries"), "web page")
    from display import record
    return WebPage(html=doc, findings=findings, report=report, stem=rendered.filename_stem, plan=plan, rendered=rendered, hosts=hosts, basemaps=base_defs, records=recs,
                   display=record.of_page(plan, defs, credit_rows))


FLAT_PROFILE_MAX = 200           # 1.0.0: profile charts carried on a flat page (about 35 KB each)
FALLBACK_SVG_MAX = 1_500_000      # a static fallback picture larger than this as SVG goes into the page as a PNG


def fallback_uri(rendered, title: str, notes: list, dpi: int = 96) -> str:
    """The static picture as a data URI: the print SVG, or for a dense map (100,000 sites make an SVG of many megabytes) a PNG of it, at `dpi`
    (96; a story's chapters take `webmap.story.print_dpi`, 0.25.0)."""
    raw = rendered.svg.encode("utf-8")
    if len(raw) > FALLBACK_SVG_MAX:
        import map_export as mx
        png, why = None, ""
        try:                    # headless Chromium draws a dense SVG in seconds; the PDF route takes minutes for 100,000 circles
            png = mx._chromium_png(rendered.svg, dpi)
        except Exception as ex:  # noqa: BLE001 - Playwright is optional: the PDF route next
            why = str(ex)[:80]
        if png is None:
            try:
                png = mx.rasterize(mx.to_pdf_bytes(rendered.svg, title), dpi, rendered.svg)
            except Exception as ex:  # noqa: BLE001 - the SVG still works, only larger
                why = str(ex)[:80]
        if png:
            notes.append(f"the fallback picture is a PNG at {dpi} dpi ({len(png) / 1048576:.1f} MB): as SVG it would be {len(raw) / 1048576:.1f} MB")
            return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        notes.append(f"the fallback picture stays SVG ({len(raw) / 1048576:.1f} MB): it could not be made a PNG here ({why})")
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")


def preview(spec_path, env=None) -> dict:
    """What a page from this MapSpec will be, without building it (the webmap-build plan): its features, the page size to expect, the engine
    and why, the basemap, and what the page calls when it is opened. Reads the layer files' feature counts only; fetches nothing."""
    import pyogrio
    import ref_library as rl
    import webmap_maplibre as wml
    spec = gc.load_mapspec(Path(spec_path))
    _policy.on_build(spec)                         # 5.24.0 (audit PS-01): the rules first, as build_page reads it
    import space_time as _stc                      # 5.23.0: as build_page plans it
    _stc.web_edit(spec)
    cfg = config_of(spec)
    base = Path(spec_path).parent
    feats, big, unknown = 0, [], []
    for l in spec.get("layers") or []:
        s = l.get("source") or {}
        if l.get("role") in ("raster", "hillshade"):
            continue
        n = None
        if s.get("type") == "file" and s.get("path"):
            try:
                n = int(pyogrio.read_info(base / s["path"], layer=s.get("layer"))["features"])
            except Exception:  # noqa: BLE001 - an unreadable file is the build's to report
                n = None
        if n is None:
            unknown.append(l.get("id"))
            continue
        feats += n
        if n > wml.TILE_LAYER_FEATURES:
            big.append(l.get("id"))
    entries = [e for e in rl.all_entries("all") if e.get("type") == "basemap-provider"]
    asked = spec.get("basemap") or {}
    basemap, hosts, vector_base = "the bundled background (works offline)", [], False
    for name in requested_providers(spec, cfg):
        mine = name == asked.get("provider")
        r = tr.resolve(name, entries, style=asked.get("style") if mine else None, audience=spec.get("audience") or "external", env=env,
                       terms_acknowledged=bool(asked.get("terms_acknowledged")), source=asked.get("source") if mine else None, base_dir=base,
                       time=asked.get("time") if mine else None)
        if r["ok"] and r["mode"] in ("tiles", "vector", "vector-file"):
            basemap = r.get("title") or name
            hosts = list(r.get("hosts") or [])
            vector_base = r["mode"] != "tiles"
            break
    ctl = cfg["controls"]
    import webmap_3d as w3
    s3 = w3.settings(spec)
    n_ch = len(((cfg["story"] or {}).get("chapters") or []))
    engine, why = choose_engine(cfg["engine"], features=feats, tiled=big, vector_base=vector_base, time_on=bool(cfg["time"]) and ctl["time_slider"],
                                compare_on=bool(cfg["compare"]) and ctl["compare"], three_d=bool(s3), story=bool(n_ch), links=_los_links_spec(spec))
    per = 70 if (engine == "leaflet" or not big) else 40
    page_mb = (1.6 if engine == "leaflet" else 2.8) + feats * per / 1048576 + (0.4 if feats > 20000 else 0)
    if s3 and engine == "maplibre":                  # M15: terrain tiles (capped), profile charts; a print picture per story chapter
        page_mb += (min(s3["max_dem_mb"], 2.0) if s3["terrain"] else 0) + (0.8 if s3["links"] else 0)
    page_mb += 0.5 * n_ch
    return {"features": feats, "unknown_layers": unknown, "engine": engine, "engine_why": why, "basemap": basemap, "hosts": hosts,
            "network": ("none (everything is inside the page)" if not hosts else f"basemap tiles from {', '.join(hosts)} in the viewer's browser"),
            "page_mb": round(page_mb, 1), "three_d": bool(s3 and engine == "maplibre"), "story_chapters": n_ch}


def tile_records(base_defs: list[dict], entries: list[dict]) -> list[dict]:
    """Provenance records for the tile providers a page can call (the viewer's browser fetches them live)."""
    out = []
    for b in base_defs:
        if b["mode"] not in ("tiles", "vector", "vector-file"):
            continue
        e = next((x for x in entries if x.get("id") == b["entry"]), None) or {}
        src = e.get("source") or {}
        out.append({"layer_id": f"basemap:tiles:{b['id']}", "source_name": f"{src.get('publisher', '')}, {src.get('product', e.get('title', ''))}".strip(", "),
                    "source_url": src.get("url"), "retrieved_at": str(e.get("url_verified_on") or (e.get("maintenance") or {}).get("reviewed_on")),
                    "license": (e.get("license") or {}).get("class"), "attribution_text": (e.get("license") or {}).get("attribution_text"),
                    "crs_original": "EPSG:3857", "crs_used": "EPSG:3857",
                    "transformations": [f"{'raster' if b['mode'] == 'tiles' else 'vector'} tiles requested live from {b['host']} by the viewer's browser; nothing is stored in the page"
                                        if b.get("host") else "vector tiles from the person's own PMTiles file, " + ("served beside the page" if b.get("beside") else "embedded in the page")],
                    "row_count": 0,
                    "library_ref": e.get("id"), "library_rev": e.get("rev")})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", default=".")
    ap.add_argument("--brand")
    a = ap.parse_args(argv)
    import build_map as bm
    try:
        res = bm.build(a.spec, a.out, ["html"], brand=a.brand)
    except mp.PlanError as ex:
        print(f"webmap: {ex}", file=sys.stderr)
        return ex.code
    print(json.dumps(res, indent=2, default=str))
    return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
