"""page_names: what joins the gazetteer's names on a web page (moved out of webmap.py in 5.29.0).

  given_name_features   the names the person gave (names.add), as on the print
  add_water_labels      the labels the MapSpec asks for on a layer of lakes
  district_names        the counties, or what stands for them, once the page is zoomed past the states' names
  join                  all of them, with what a story singles out, the large waters of the detailed ground and the names that fill their area
"""
from __future__ import annotations

import math

import geom as gk
import limits
import map_plan as mp

QUARTERS_BY_DATA = int(limits.get("page_quarters_by_data_min"))      # with so many points of its own a map says which quarters matter to it
SAME_PLACE_DEG = limits.get("page_given_same_place_deg")             # a name the person gave and the gazetteer's place of that name this near are one
SAME_PLACE_SHARE = limits.get("page_given_same_place_share")         # ... and as a share of a wide page's width
LINES_READ_MAX = int(limits.get("page_lines_read_max"))              # more lines than this are a network, not lines a reader follows by colour
ON_LINE_SHARE = limits.get("page_place_on_line_share")               # a place's dot this near a line, as a share of the lines' extent, stands on it
QUARTER_REACH = limits.get("page_quarter_reach_max")                 # how far from a quarter's middle a point still counts as in it, as a share of the page


def given_name_features(plan) -> list[dict]:
    """`names.add`, the names the person gave, on the page as on the print (map_render.given_names): at every zoom, ahead of
    every other name, on a historical map too; a water name in the water ink, an area's in spaced capitals with no dot."""
    import webmap as wm
    import map_render as mr
    out = []
    for i, g in enumerate((plan.spec.get("names") or {}).get("add") or []):
        if not isinstance(g, dict) or not str(g.get("text") or "").strip():
            continue
        kind = mr.given_kind(g)
        # a town or a city stands with its dot, in the type of the map's own; an area's name is written as given
        tier, sort = {"water": ("water", "river"), "area": ("hood", "hood"), "place": ("hood", "hood")}.get(kind) or (kind, "place")
        out.append({"type": "Feature", "properties": {"name": str(g["text"]).strip(), "tier": tier, "min_zoom": 0.0, "prio": 1e7 - i, "kind": sort,
                                                      **({"asis": 1} if sort == "hood" else {"must": 1, "given": 1} if sort == "place" else {})},
                    "geometry": {"type": "Point", "coordinates": [round(float(v), wm.COORD_DECIMALS) for v in g["at"]]}})
    return out


def _lines_of_the_map(plan) -> list:
    """The lines a name could be read against: of kinds, each a colour of its own, and what the map is about (metro lines; not the bus routes behind them)."""
    return [l for l in plan.layers if l.kind == "line" and l.role != "context" and getattr(l.cls, "kind", "") == "categorical"
            and getattr(l, "emphasis", "primary") == "primary" and l.gdf is not None and 0 < len(l.gdf) <= LINES_READ_MAX]


def keep_off_lines(plan, labels: list[dict]) -> None:
    """A station's name over another line reads as a stop of that line: each labelled layer of points gets the lines its names keep off (`off`, sides.js)."""
    lines, points = [l.id for l in _lines_of_the_map(plan)], {l.id for l in plan.layers if l.kind == "point"}
    for fl in labels if lines else []:
        if fl["layer"] in points:
            fl["off"] = lines


def off_the_stops(plan, names_col: dict, label_by_layer: dict) -> list[str]:
    """On a map of lines and named stops a place's name has the stops' type and a dot of its own: one whose dot stands on a line is read as a stop, and is
    left to the closer look a search gives. -> the names taken out."""
    import shapely
    import webmap as wm
    lines = _lines_of_the_map(plan)
    if not lines or not any(l.kind == "point" and label_by_layer.get(l.id) for l in plan.layers):
        return []
    geoms = [g for l in lines for g in wm.to_wgs84(l.gdf).geometry if g is not None and not g.is_empty]
    w, s, e, n = gk.box_of(geoms)
    near, whole, out, kept = ON_LINE_SHARE * max(e - w, n - s), shapely.union_all(geoms), [], []
    for f in names_col.get("features") or []:
        p = f["properties"]
        if p.get("kind") == "place" and not p.get("given") and whole.distance(shapely.Point(f["geometry"]["coordinates"][:2])) <= near:
            out.append(p["name"])
        else:
            kept.append(f)
    if out:
        names_col["features"] = kept
    return out


def not_twice(written: list[dict], given: list[dict], bbox) -> list[dict]:
    """The gazetteer's names without the places the person gave: a city added by name was written twice, with two dots, wherever the gazetteer knows it."""
    from display import names as dn
    k = math.cos(math.radians((bbox[1] + bbox[3]) / 2))
    near = max(SAME_PLACE_DEG, SAME_PLACE_SHARE * (bbox[2] - bbox[0]) * k)
    at = [(f["properties"]["name"], *f["geometry"]["coordinates"][:2]) for f in given if f["properties"]["kind"] == "place"]
    return [f for f in written if f["properties"]["kind"] not in ("place", "hood") or not any(
        dn.same_place(t, f["properties"]["name"]) and math.hypot((x - f["geometry"]["coordinates"][0]) * k, y - f["geometry"]["coordinates"][1]) <= near for t, x, y in at)]


def add_water_labels(plan, names_col: dict, label_by_layer: dict, fit) -> int:
    """The labels the MapSpec asks for on a water polygon layer (the Fuji Five Lakes) were drawn on the print map
    and not on the page, which labels point layers only. Each lake's name goes into the page's names as a water name (oblique, in the water
    ink), at its inside point, from the zoom the page opens at. -> the number added."""
    import webmap as wm
    import shapely
    n = 0
    for l in plan.layers:
        fld = label_by_layer.get(l.id)
        if not fld or l.kind != "polygon" or fld not in l.gdf.columns or not mp.water_polygons(l):
            continue
        g = wm.to_wgs84(l.gdf)
        for nm, geom in zip(g[fld], g.geometry, strict=True):
            if geom is None or geom.is_empty or nm is None or str(nm).strip() in ("", "nan", "None"):
                continue
            p = shapely.point_on_surface(geom)
            names_col.setdefault("features", []).append(
                {"type": "Feature", "properties": {"name": str(nm), "tier": "water", "min_zoom": round(float(fit), 1), "prio": 2e6, "kind": "lake"},
                 "geometry": {"type": "Point", "coordinates": [round(float(p.x), wm.COORD_DECIMALS), round(float(p.y), wm.COORD_DECIMALS)]}})
            n += 1
    return n


def _data_tree(plan):
    """An index of the map's own areas (not its ground or context), repaired once here and not at every name (a coverage of half a million corners took two
    minutes), None where it has none or so many that asking them is slow."""
    import numpy as np
    import shapely
    if not hasattr(plan, "_page_areas"):
        geoms = [gk.lonlat(l.gdf).geometry.values for l in plan.layers if l.kind == "polygon" and l.role != "context" and l.gdf is not None and len(l.gdf)]
        flat = np.concatenate([np.asarray(g, dtype=object) for g in geoms]) if geoms else []
        flat = [g for g in flat if g is not None and not g.is_empty]
        plan._page_areas = shapely.STRtree(shapely.make_valid(np.asarray(flat, dtype=object))) if 0 < len(flat) <= limits.get("page_name_areas_max") else None
    return plan._page_areas


def clear_spot(plan, spots: list, name: str, fit: float, within=None):
    """The first of `spots` (lon/lat points, the usual one first) where the name covers least of the map's own areas at the zoom the page opens at. WASHINGTON
    and the Columbia River were written over the densest fires with half the state empty. A spot has to be clearly better to be taken: a map whose
    areas fill the state keeps the middle. The part of the name past `within`, the state's own shape, counts as covered."""
    import numpy as np
    import shapely
    tree = _data_tree(plan)
    if tree is None or len(spots) < 2:
        return spots[0]
    deg = 360 / (256 * 2 ** float(fit))
    wide, high = len(name) * limits.get("page_admin_letter_px") * deg / 2, limits.get("page_admin_letter_px") * deg
    xy = np.array([(p.x, p.y) for p in spots])
    flat = high * np.cos(np.radians(xy[:, 1]))
    boxes = shapely.box(xy[:, 0] - wide, xy[:, 1] - flat, xy[:, 0] + wide, xy[:, 1] + flat)
    at, hit = tree.query(boxes, predicate="intersects")
    over = np.bincount(at, weights=shapely.area(shapely.intersection(boxes[at], tree.geometries[hit])) if len(at) else None, minlength=len(spots)) / shapely.area(boxes)
    if within is not None:
        over = over + 1 - shapely.area(shapely.intersection(boxes, within)) / shapely.area(boxes)
    best = int(np.argmin(np.round(over, 2)))
    return spots[best] if over[0] - over[best] >= limits.get("page_name_clear_gain") else spots[0]


def spots_in(shape, first) -> list:
    """Places for a name inside an area, the usual one first and then by how near to it they are."""
    import numpy as np
    import shapely
    w, s, e, n = shape.bounds
    k = int(limits.get("page_name_spots_side"))
    gx, gy = np.meshgrid(np.linspace(w, e, k + 2)[1:-1], np.linspace(s, n, k + 2)[1:-1])
    pts = shapely.points(gx.ravel(), gy.ravel())
    pts = pts[shapely.contains_properly(shape.buffer(-min(e - w, n - s) / (2 * k)), pts)]
    return [first, *sorted(pts, key=first.distance)]


def spots_along(line) -> list:
    """Places for a river's name along it, its middle first."""
    return [line.interpolate(0.5 + d, normalized=True) for d in sorted((i / 20 - 0.5 for i in range(1, 20)), key=abs)]


def data_about(plan, places: list, win) -> list:
    """How many of the map's own points stand nearest to each place, within a small part of the page's width: which quarter of a city the data is in.
    None for each where the map has too few points to say. On Oslo's stops the page named the hamlets round the city and none of its quarters."""
    import numpy as np
    from scipy.spatial import cKDTree
    pts = [gk.measure(l.gdf, "EPSG:4326").geometry.get_coordinates().to_numpy() for l in plan.layers if l.kind == "point" and l.role != "context" and l.gdf is not None and len(l.gdf)]
    pts = np.vstack(pts) if pts else np.empty((0, 2))
    pts = pts[(pts[:, 0] >= win[0]) & (pts[:, 0] <= win[2]) & (pts[:, 1] >= win[1]) & (pts[:, 1] <= win[3])]
    at = [i for i, p in enumerate(places) if p is not None]
    if len(pts) < QUARTERS_BY_DATA or not at:
        return [None] * len(places)
    k = np.array([np.cos(np.radians((win[1] + win[3]) / 2)), 1.0])
    d, near = cKDTree(np.array([places[i] for i in at]) * k).query(pts * k, distance_upper_bound=QUARTER_REACH * (win[2] - win[0]) * k[0])
    n = np.bincount(near[np.isfinite(d)], minlength=len(at))
    out: list = [0] * len(places)
    for i, c in zip(at, n[:len(at)], strict=True):
        out[i] = int(c)
    return out


def district_names(plan, bbox, max_zoom, fit=None) -> list[dict]:
    """The counties, or what stands for them, by name from the zoom at which the states' names go: a page of a state zoomed in to its points
    said nowhere which county they were in. From the bundled counties, or the country's own file when it is on this computer; nothing is fetched."""
    import importlib

    import country_profile
    import geo_locale
    import geoboundaries
    import geopandas as gpd
    import map_render as mr
    import shapely
    import webmap as wm
    from display import names as dn
    from display import past
    if bbox[2] - bbox[0] > wm.PAGE_TOWNS_MAX_DEG or max_zoom <= wm.ADMIN_NAME_ZOOM[1] or not mp.names_config(plan.spec)["admin"] or past.is_past(plan):
        return []
    land = country_profile.profile(geo_locale.plan_country(plan))
    if land.get("shapes"):
        g = importlib.import_module(land["shapes"]).districts()
    else:
        path = geoboundaries.cache_path(mr.ADMIN2_ENTRY, str(land.get("iso3") or ""), "ADM2")
        if not path.is_file():
            return []
        g = gpd.read_parquet(path, columns=["shapeName", "geometry"]).rename(columns={"shapeName": "name"})
    g = gk.lonlat(g).cx[bbox[0]:bbox[2], bbox[1]:bbox[3]]
    at = shapely.point_on_surface(g.geometry.values)
    rows = [{"type": "Feature", "properties": {"name": str(n).upper(), "tier": "admin", "min_zoom": wm.ADMIN_NAME_ZOOM[1] + 0.01, "prio": 1.0, "kind": "admin"},
             "geometry": {"type": "Point", "coordinates": [round(float(p.x), wm.COORD_DECIMALS), round(float(p.y), wm.COORD_DECIMALS)]}}
            for n, p in zip(g["name"], at, strict=True)]
    about = dn.subject(plan, bbox) if getattr(plan, "look", "classic") != "classic" and mp.names_config(plan.spec).get("within") != "frame" else None
    for f, p in zip(rows, at, strict=True):                # a page about Greater Boston opened with Kent and Providence as strong as its own counties
        if about is not None and not about.holds(float(p.x), float(p.y)):
            f["properties"].update(out=1, prio=1e-3, min_zoom=round(max(f["properties"]["min_zoom"], float(fit or 0) + dn.OUTSIDE_ZOOM), 2))
    return rows


def join(plan, cfg, names_col: dict, names_stats: dict, label_by_layer: dict, fit, findings: list, bbox, max_zoom) -> None:
    """What joins the gazetteer's names on the page: the names the person gave, what a story singles out, the names of lakes, and the names
    that fill their area."""
    import webmap as wm
    import webmap_story
    from display import waters
    given = given_name_features(plan)
    past = [f["properties"]["name"] for f in given if abs(f["geometry"]["coordinates"][1]) > gk.MERCATOR_LAT]
    if past:
        given = [f for f in given if f["properties"]["name"] not in past]
        findings.append(wm.finding("MAP-CART-007", "WARN", f"names.add: {', '.join(past)} {'lies' if len(past) == 1 else 'lie'} past {gk.MERCATOR_LAT:.0f} degrees, where a web page "
                                "has no ground to stand a name on, and is not on the page; the print map draws it", {"not_placed": past}))
    if given:
        names_col["features"] = not_twice(names_col.get("features") or [], given, bbox) + given
        names_stats["on"] = True
        names_stats["given"] = len(given)
    singled = webmap_story.chapter_name_features(cfg["story"])
    if singled:
        names_col.setdefault("features", []).extend(singled)
        names_stats["on"] = True
    off_the_stops(plan, names_col, label_by_layer)
    areas = {l.id for l in plan.layers if l.kind == "polygon"}
    if names_stats.get("on") and not any(k in areas for k, field in label_by_layer.items() if field and field != wm.LABEL_COL):      # areas that carry their own names need no others
        names_col["features"].extend(district_names(plan, bbox, max_zoom, fit))
    lake_n = add_water_labels(plan, names_col, label_by_layer, fit) + waters.on_page(plan, names_col, fit, wm.COORD_DECIMALS)   # and a lakes layer's labels
    if lake_n:
        names_stats["on"] = True
        names_stats["water"] = int(names_stats.get("water", 0)) + lake_n
    import area_names                                               # names that fill their area, on the page too
    fit_names = area_names.page_names(plan, fit)
    if fit_names:
        names_col.setdefault("features", []).extend(fit_names)
        names_stats["on"] = True


def nameless(l, labelled: str | None) -> list[dict]:
    """A page of a few named places says that their names are only in the click: seventeen summits stood on a page about one mountain, none of
    them named, and no finding spoke of it."""
    import webmap as wm
    if labelled or l.kind != "point" or l.role not in ("points", "proportional") or (l.spec or {}).get("visible", True) is False:
        return []
    if l.gdf is None or not 1 < len(l.gdf) <= wm.STRONG_LABEL_MAX:
        return []
    col = next((c for c in l.gdf.columns if str(c).lower() == "name"), None)
    if col is None or l.gdf[col].dropna().astype(str).str.strip().replace("", None).dropna().nunique() < 0.8 * len(l.gdf):
        return []
    return [wm.finding("MAP-WEB-052", "INFO", f"layer '{l.id}' has {len(l.gdf)} places with names and the page shows them only on a click; to write them on the map: "
                    f'gmap.py set \'labels=[{{"layer": "{l.id}", "field": "{col}"}}]\'', {"layer": l.id, "field": str(col)})]
