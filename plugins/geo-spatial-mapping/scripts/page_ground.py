"""The ground a web page carries itself, under the tiles and the data: land, lakes and borders from the bundled library entries at the page's scale, and the
detailed land and water the print map drew. Three rules hold it together. A view is drawn in one resolution: the finer outlines are cut to a window round the
map and shown while the whole view lies in it (`within`), and the whole coarse world takes their place in any other (`past`), so no reader meets the edge where
two coasts do not join; the detailed land and water, read for the map's own sheet, are drawn over the finer outlines in the view the page opens on and closer ones (`near`). The ground has no end the reader can zoom out to. And an edge that a cut makes (that window, 180 degrees, the end of the sheet round a pole,
two pieces of one river) is filled across and never drawn as a line."""
from __future__ import annotations

import json
import math
import os

import geom as gk
import limits
import map_plan as mp
import page_shapes

MAX_ZOOM = 8                # the zoom past which 1:110m outlines are no position reference any more
FIT_50M = 2                 # from this fit zoom (one large country: Canada, Russia) the ground is Natural Earth 1:50m
FIT_10M = 7                 # and from this one (about 5 degrees or less) 1:10m, when its file is here (it is fetched on demand)
DETAIL_ZOOM = {"110m": MAX_ZOOM, "50m": 9, "10m": 11}    # the zoom past which each is faded as approximate
WIDE, TALL = 2.4, 2.2       # the widest and the tallest screen a map is fitted to, as the shape of the view it opens on
VIEW_ROOM = limits.get("page_detail_views_min")   # the finer outlines reach this many opening views across, on any screen: room to pan, or for one step out
DETAIL_PAD = 0.6            # and the detailed land and water to this much
DETAIL_MAX_KB = 3000        # detailed ground carried by a page; past it the tolerance is doubled until it fits, or the ground is left out
SHORE_MIN_DL = 0.08         # land and water closer than this in OKLab lightness get a shore line
SHORE_PX, SHORE_OPACITY = 0.7, 0.8
US = gk.Bounds(165.0, 15.0, -60.0, 72.0)          # a window inside this has the states of the United States, where one of them reaches it


def _outlines(ref: str):
    """The outlines of a library entry; a job whose step reads the ground (GMAP_READ_GROUND) fetches those that are not here yet, any other
    build stays offline."""
    try:
        return mp.load_ref_layer(ref)
    except Exception:  # noqa: BLE001 - not here yet
        if os.environ.get("GMAP_READ_GROUND") != "1" or os.environ.get("GMAP_OFFLINE") == "1":
            raise
    import ref_fetch
    ref_fetch.fetch_entry(ref)
    return mp.load_ref_layer(ref)


def _close_up(plan) -> bool:
    """Whether a page of a whole country is made to be read at a town's zoom too: a layer of its data is drawn only past the zoom where the 1:50m
    outlines fade. Those tiles were cut to triangles by a coast of three straight lines."""
    return any(float(((l.spec or {}).get("zoom_range") or {}).get("min") or 0) >= DETAIL_ZOOM["50m"] for l in getattr(plan, "layers", None) or [])


def _carries(ref: str, window) -> bool:
    """Whether a page can hold these outlines inside the window its finer ground is cut to."""
    import shapely
    gdf, _e = _outlines(ref)
    seen = gk.degrees(gdf).geometry.values
    box = view_room(gk.Bounds.parse(window)).to_geometry()
    pts = shapely.get_coordinates(shapely.clip_by_rect(seen[shapely.intersects(seen, box)], *box.bounds))
    return len(pts) * 18 / 1024 <= DETAIL_MAX_KB                  # a pair of numbers of five decimals takes about 18 characters


def resolution(window, close_up: bool = False) -> tuple[str, str, str, str, int]:
    """(resolution, countries entry, lakes entry, US states entry, coordinate decimals) for a page of this window."""
    import webmap
    fz = webmap.fit_zoom(gk.Bounds.parse(window).unrolled())
    R = mp.BASEMAP_REFS
    if close_up and FIT_50M <= fz < FIT_10M:
        try:
            if _carries(R["countries_10"], window):
                mp.load_ref_layer(R["lakes10"])
                return "10m", R["countries_10"], R["lakes10"], R["states5m"], 4
        except Exception:  # noqa: BLE001 - not cached here: the ground of the opening view
            pass
    if fz >= FIT_10M:
        try:
            _outlines(R["countries_10"])
            return "10m", R["countries_10"], R["lakes10"], R["states5m"], 5
        except Exception:  # noqa: BLE001 - not cached here: the 1:50m ground, which ships with the plugin
            pass
    if fz >= FIT_50M:
        try:
            mp.load_ref_layer(R["countries_50"])
            mp.load_ref_layer(R["lakes50"])
            return "50m", R["countries_50"], R["lakes50"], R["states5m"] if fz >= FIT_10M else R["states"], 4
        except Exception:  # noqa: BLE001
            pass
    return "110m", R["countries"], R["lakes"], R["states"], 3


def detail_zoom(plan) -> int:
    """The zoom past which the page's own ground is faded, by the resolution carried() chose."""
    return int((getattr(plan, "_web_bundled", None) or {}).get("detail_zoom") or MAX_ZOOM)


def dry_from(collections: dict) -> float | None:
    """The zoom from which what lies past the page's own ground is land too, or None: a window of an inland city is land to its every edge, and a tilted
    view showed the sea beyond the last street. Nearer out the world's coasts are on the page, and the sea keeps its colour."""
    import shapely
    from shapely.geometry import shape
    parts = [shape(f_["geometry"]) for f_ in (collections.get("base-countries") or {}).get("features") or [] if f_.get("geometry")]
    parts = [p for p in parts if p.geom_type in ("Polygon", "MultiPolygon")]
    if not parts:
        return None
    ground = shapely.union_all(parts, grid_size=1e-6)
    x0, y0, x1, y1 = gk.box_of(ground)
    if (x1 - x0) >= 180 or ground.area < limits.get("window_all_land_min") * (x1 - x0) * (y1 - y0):
        return None
    return round(math.log2(360 / max(x1 - x0, 1e-6)), 2)


def shore_needed(t: dict) -> bool:
    """Whether the page's land and water are too close in lightness to tell apart without a shore line (the brand's off-white land and
    pale lavender water are 0.066 apart: readers saw 'pale fills' and no coast)."""
    import colorlib as cl_
    try:
        return abs(cl_.oklab(t["land"])[0] - cl_.oklab(t["water"])[0]) < SHORE_MIN_DL
    except Exception:  # noqa: BLE001 - tokens that cannot be read: as before
        return False


# ---------------------------------------------------------------------------------------------------------------- pieces and their edges
def cut(layer, *, inside=None, outside=None) -> list[tuple]:
    """[(area, edge)] of a ground layer in degrees, inside one shape or outside another. `edge` is the area's own outline as lines where a cut gave it another
    one (an empty line when all of it is the cut), None where its rings are its outline."""
    import numpy as np
    import shapely
    arr = np.asarray(layer.geometry.values, dtype=object)
    own = gk.outlines(layer) or [None] * len(arr)
    out = []
    for g, line in zip(arr, own, strict=True):
        if g is None or g.is_empty:
            continue
        for shape, op, whole in ((inside, shapely.intersection, shapely.contains), (outside, shapely.difference, shapely.disjoint)):
            if shape is None or whole(shape, g):
                continue
            if op is shapely.intersection and not shapely.intersects(shape, g):
                g = shapely.Polygon()
                break
            line = gk.of_dim(op(line if line is not None else g.boundary, shape), 1)
            g = gk.of_dim(op(gk.valid(g), shape), 2)
        if not g.is_empty:
            out.append((g, line))
    return out


def features(pieces: list[tuple], nd: int) -> list[dict]:
    """The pieces as GeoJSON features: an area whose rings are not its outline carries `_pc` and is only filled; its outline follows as a line, `_pe`."""
    out = []
    for g, line in pieces:
        out.append(_feature(g, nd, {} if line is None else {"_pc": 1}))
        if line is not None and not line.is_empty:
            out.append(_feature(line, nd, {"_pe": 1}))
    return out


def _feature(g, nd: int, props: dict | None = None) -> dict:
    import webmap
    from shapely.geometry import mapping
    m = mapping(page_shapes.largest_first(g))
    return {"type": "Feature", "properties": props or {}, "geometry": {"type": m["type"], "coordinates": webmap.round_coords(m["coordinates"], nd)}}


def borders(shapes):
    """The lines two areas share (their borders, without the coasts), as one shape or None. The areas are as their source has them: two neighbours have the
    same corners along their border until one of them is cut or fitted to something."""
    import numpy as np
    import shapely
    segs = []
    for ring in shapely.get_rings(shapely.get_parts(np.asarray(shapes, dtype=object))):       # a state with islands has its rings one level down
        xy = np.round(shapely.get_coordinates(ring), 6)
        p, q = xy[:-1], xy[1:]
        flip = (p[:, 0] > q[:, 0]) | ((p[:, 0] == q[:, 0]) & (p[:, 1] > q[:, 1]))
        segs.append(np.where(flip[:, None], np.hstack([q, p]), np.hstack([p, q])))
    if not segs:
        return None
    u, n = np.unique(np.vstack(segs), axis=0, return_counts=True)
    u = u[(n >= 2) & ((u[:, 0] != u[:, 2]) | (u[:, 1] != u[:, 3]))]
    return shapely.line_merge(shapely.multilinestrings(shapely.linestrings(u.reshape(-1, 2, 2)))) if len(u) else None


def shore(land, water, window, cut=None):
    """Where dry land ends, as lines: coasts, lake shores and river banks, with no line where one water runs into another and none along the window's edge
    or along `cut`, the edge the sheet's own ground was cut to (straight on the sheet, a slant across the page of a phone)."""
    import shapely
    dry = gk.valid(shapely.intersection(land, window))
    if water is not None:
        dry = shapely.difference(dry, gk.valid(water))
    edge = window.boundary.buffer(1e-7)
    return gk.of_dim(shapely.difference(dry.boundary, edge if cut is None else shapely.union(edge, cut)), 1)


# ---------------------------------------------------------------------------------------------------------------- what the page carries
def carried(plan) -> tuple[list[dict], dict, list[dict]]:
    """The page's own ground: (definitions in drawing order, collections by id, library records)."""
    import numpy as np
    import shapely
    t = plan.tokens
    window = mp.ground_window(plan)
    # the ground at the page's scale, not always 1:110m (whose borders are kilometres off under a page of one massif): 1:50m from a regional window, 1:10m (when its file is here) from a local one, cut to a window round the map; 1:110m otherwise
    res, cref, lref, sref, nd = resolution(window, _close_up(plan))
    plan._web_bundled = {"resolution": res, "detail_zoom": DETAIL_ZOOM[res]}
    import webmap
    if webmap._is_cartogram(plan.spec):
        # 5.21.0 (map-types spec T1): a cartogram's areas do not lie on true ground; the page has no ground under them (as the print map)
        plan.notes.append("background on the page: none under the cartogram (its areas no longer lie where true ground is)")
        return [], {}, []
    import map_render as _mr
    # a historical map's page has land without today's borders, as its print has
    past = _mr.historical_map(plan) and mp.bundled_mode(plan.spec) in ("auto", "land")
    near = wider = held = None
    if res != "110m":
        held = view_room(window)
        near = held.to_geometry()
        wider = held.pad(share=0.25)                              # what is read of the finer outlines: past `near`, so cut() still finds the edge it makes
        plan.notes.append(f"background on the page: Natural Earth 1:{res[:-1]}m countries and lakes in views of the map's own ground, 1:110m in wider ones")
    ground = detailed(plan)
    if ground and getattr(plan, "_page_over_tiles", False):
        plan.notes.append(f"ground on the page: {ground['provider']} land and water left out under the tile basemap (the tiles are the ground)")
        # what the page does not carry has no record on it: the register asked for OpenStreetMap's credit for land only the print map draws
        plan._not_on_page = {"land", "lake"} if ground["water"] is not None else {"land"}
        ground = None
    plan._web_bundled["detailed"] = bool(ground)
    R = mp.BASEMAP_REFS
    land_style = {"fillColor": t["land"], "fillOpacity": 1, "color": t["land"] if past else t["frame"], "opacity": 1}
    todo = [("countries", cref, R["countries"], {**land_style, "weight": 0.8})]
    if US.covers(window) and not past:
        todo.append(("states", sref, R["states"], {**land_style, "color": t["frame"], "weight": 0.6}))
    todo.append(("lakes", lref, R["lakes"], {"fillColor": t["water"], "fillOpacity": 1, "color": t["water"], "weight": 0.5, "opacity": 1}))
    from display import ground_over
    again = any(p.borders for p in ground_over.pieces(plan))
    defs, cols, recs, shared, coast, world = [], {}, [], [], None, []
    for name, ref, coarse, style in todo:
        gdf, e = mp.load_ref_layer(ref)
        if name == "lakes":
            from display import past
            gdf = past.lakes(plan, gdf)
        gdf = gk.degrees(gdf, window=wider)
        seen = np.asarray(gdf.geometry.values, dtype=object)
        if near is not None:
            hit = shapely.intersects(seen, near)
            gdf, seen = gdf[hit], seen[hit]
        # a page north of the border can lie inside the window drawn round the US: its states are drawn, and credited, only when one of them reaches the map
        if name == "states" and not shapely.intersects(seen, window.to_geometry()).any():
            continue
        if name == "countries":
            coast = seen
        if name != "lakes":
            line = borders(seen) if (ground or again) and not past else None
            if line is not None:
                shared.append(line)
        if name == "states" and res == "50m":
            # the generalised states hold sounds and bays as land: they end at the countries' coast
            dry = shapely.union_all(gk.valid(coast))
            gdf = gdf.assign(geometry=[gk.of_dim(shapely.intersection(gk.valid(g), dry), 2) for g in seen])
        if held is not None:
            wide, _e = mp.load_ref_layer(coarse)
            wide, places = gk.degrees(wide), limits.get("coarse_ground_decimals")
            wide = wide.set_geometry(list(gk.valid(shapely.transform(wide.geometry.values, lambda a, places=places: np.round(a, places)))), crs=wide.crs)
            world.append({"id": f"base-{name}-far", "style": style, "past": _window(held)})
            cols[f"base-{name}-far"] = {"type": "FeatureCollection", "features": features(cut(wide), nd)}
        defs.append({"id": f"base-{name}", "style": style, **({"within": _window(held)} if held is not None else {})})
        cols[f"base-{name}"] = {"type": "FeatureCollection", "features": features(cut(gdf, inside=near), nd)}
        recs.append(e)
    if ground:
        # the print map's detailed land and water on the page too, at full strength past the zoom where the bundled outlines fade, and their sources in the
        # credits: with the 1:10m ground alone a sound reads as land
        parts = [("ground-sea", ground.get("sea"), t["water"], False), ("ground-land", ground["land"], t["land"], False), ("ground-water", ground["water"], t["water"], False)]
        if ground["water"] is not None and ground["land"] is not None and shore_needed(t):
            # where the brand's land and water are close in lightness, the shore takes a thin frame-grey line
            parts.append(("ground-shore", shore(ground["land"], ground["water"], ground["window"], ground.get("cut")), t["frame"], True))
        # the detailed land lies over the bundled states and countries and would hide their borders past the first zooms: the borders two areas share are drawn again on top; the coast stays the ground's own
        lines = [shapely.intersection(x, near) if near is not None else x for x in shared]
        for name, g, colour, line in [*parts, ("borders", shapely.union_all(lines) if lines else None, t["frame"], True)]:
            g = gk.of_dim(g, 1) if line and g is not None else g
            if g is None or g.is_empty:
                continue
            px, op = (0, 0) if not line else (0.8, 1) if name == "borders" else (SHORE_PX, SHORE_OPACITY)
            d = {"id": f"base-{name}", "style": {"fillColor": colour, "fillOpacity": 0 if line else 1, "color": colour, "weight": px, "opacity": op}}
            defs.append({**d, **({"lines": True} if line else {}), **({"detail": True} if name != "borders" else {}), "near": [round(v, 4) for v in ground["window"].bounds],
                         **({"within": _window(held)} if held is not None else {})})
            cols[d["id"]] = {"type": "FeatureCollection", "features": [_feature(g, 5)]}
        recs += [e for e in ground["entries"] if e and all(e is not r for r in recs)]
        plan.notes.append(f"ground on the page: {ground['provider']} land and water ({ground['kb']:,} KB, simplified to {ground['tol_m']:,.0f} m), "
                          "the same ground as the print map")
    defs = world + defs
    if not past and "base-borders" not in cols and shared:
        lines = shapely.union_all([shapely.intersection(x, near) if near is not None else x for x in shared])
        if not lines.is_empty:
            cols["base-borders"] = {"type": "FeatureCollection", "features": [_feature(gk.of_dim(lines, 1), nd)]}
            defs.append({"id": "base-borders", "lines": True, "style": {"fillColor": t["frame"], "fillOpacity": 0, "color": t["frame"], "weight": 0.8, "opacity": 1},
                         **({"within": _window(held)} if held is not None else {})})
    return defs + over_data(plan, defs), cols, recs


WATERS = ("base-lakes-far", "base-lakes", "base-ground-water")


def over_data(plan, defs: list[dict]) -> list[dict]:
    """The page's lakes, rivers and borders again, over each layer that hides them (display.ground_over): `over` names the layer and `data` the outlines, which
    the page carries once."""
    from display import ground_over
    out, wet, detailed_ = [], False, any(d["id"] == "base-ground-land" for d in defs)

    def lines(p) -> tuple:
        if p.shore and not detailed_:                  # an outline of the countries is their coast and their borders
            return ("base-countries-far", "base-countries", *(("base-states",) if p.borders else ()))
        return (*(("base-borders",) if p.borders else ()), *(("base-ground-shore",) if p.shore else ()))
    pieces = {p.after: p for p in ground_over.pieces(plan)}
    for l in ground_over.order_of(plan) if pieces else []:
        p = pieces.get(l.id)
        if p is None or not p.water:
            wet = wet or l.kind == "polygon" and ground_over.about_water(plan, l)      # a quay in the harbour drawn before it would go under the water
        if p is None:
            continue
        for d in defs:
            if d["id"] in WATERS and p.water and not wet:
                out.append({**d, "id": f"over-{l.id}-{d['id']}", "data": d["id"], "over": l.id, "style": {**d["style"], "weight": 0}})
            elif d["id"] in lines(p):
                out.append({**d, "id": f"over-{l.id}-{d['id']}", "data": d["id"], "over": l.id, "lines": True})
    return out


def view_room(window: gk.Bounds) -> gk.Bounds:
    """The window the finer outlines are cut to: every view a page of this map opens on lies in it, on a wide screen or a phone, with room to pan."""
    k = max(0.05, math.cos(math.radians(window.center[1])))
    wide, tall = window.span * k, window.height
    w, h = max(wide, tall * WIDE) * VIEW_ROOM, max(tall, wide * TALL) * VIEW_ROOM
    return gk.Bounds.about(*window.center, w / k / 2, h / 2)


def _window(b: gk.Bounds) -> list[float]:
    """A window as the page tests a view against it: west, south, east, north, east past 180 when it crosses it."""
    return [round(v, 4) for v in b.unrolled()]


def detailed(plan) -> dict | None:
    """The detailed land and water the print map drew (TIGER, Overture or OSM, map_plan.choose_ground), in lon/lat for the page: clipped to a
    window a little past the map, simplified to about a pixel at the page's deepest bundled zoom. None when the print drew the bundled ground."""
    import shapely
    from shapely.geometry import box
    gd_info = (getattr(plan, "crs_info", {}) or {}).get("ground_detail") or {}
    prov = ((getattr(plan, "crs_info", {}) or {}).get("ground_provider") or {}).get("provider")
    if not gd_info.get("drawn") and prov not in ("global-osm-simplified",):
        return None
    land = next((b for b in plan.basemap if b.get("kind") == "land"), None)
    water = next((b for b in reversed(plan.basemap) if b.get("kind") == "lake"), None)
    if land is None:
        return None
    w = mp.ground_window(plan)
    clip = shapely.intersection(w.pad(share=DETAIL_PAD).to_geometry(), box(*mp.detail_window(plan)))

    def ll(item):
        if item is None or item.get("gdf") is None or not len(item["gdf"]):
            return None
        return gk.of_dim(shapely.make_valid(shapely.intersection(shapely.union_all(gk.degrees(item["gdf"], window=clip.bounds).geometry.values), clip)), 2)
    land_ll, water_ll = ll(land), ll(water)
    tol = 360.0 / (256 * 2 ** 13) / 2                         # half a pixel at zoom 13, in degrees of longitude (about 10 m at 47 N)
    for _ in range(6):
        ls = shapely.simplify(land_ll, tol, preserve_topology=True) if land_ll is not None else None
        ws = shapely.simplify(water_ll, tol, preserve_topology=True) if water_ll is not None else None
        kb = round(sum(len(json.dumps(_feature(g, 5))) for g in (ls, ws) if g is not None) / 1024)
        if kb <= DETAIL_MAX_KB:
            sea = None
            if ls is not None and str(prov or "").startswith("global-"):
                # the background's coarse land shows through where the detailed coast has a firth narrower than it draws: inside the detailed
                # window what is not land is sea
                sea = gk.of_dim(shapely.make_valid(shapely.difference(clip, shapely.make_valid(ls))), 2)
            sheet = gk.box_of(land["gdf"])
            rim = shapely.segmentize(shapely.box(*sheet).boundary, max(sheet[2] - sheet[0], 1e-9) / 200)
            cut = gk.on_sheet(rim, "EPSG:4326", src=land["gdf"].crs).buffer(2 * tol)
            return {"cut": cut, "land": ls, "water": ws, "sea": sea, "window": clip, "provider": prov or "detailed", "kb": kb,
                    "tol_m": tol * 111_320 * math.cos(math.radians(w.center[1])), "entries": [land.get("entry"), (water or {}).get("entry")]}
        tol *= 2
    plan.notes.append("ground on the page: the detailed land and water are too large to carry even simplified; the page draws the bundled ground")
    return None
