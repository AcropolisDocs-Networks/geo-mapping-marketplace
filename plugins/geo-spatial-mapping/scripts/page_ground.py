"""The ground a web page carries itself, under the tiles and the data: land, lakes and borders from the bundled library entries at the page's scale, and the
detailed land and water the print map drew. Two rules hold it together: the finer outlines are cut to a window round the map and the coarse ones go on past it,
so the ground has no end the reader can zoom out to; and an edge that a cut makes (that window, 180 degrees, the end of the sheet round a pole, two pieces of
one river) is filled across and never drawn as a line."""
from __future__ import annotations

import json
import math

import geom as gk
import limits
import map_plan as mp
import page_shapes

MAX_ZOOM = 8                # the zoom past which 1:110m outlines are no position reference any more
FIT_50M = 4                 # from this fit zoom (a window of about 40 degrees or less) the ground is Natural Earth 1:50m
FIT_10M = 7                 # and from this one (about 5 degrees or less) 1:10m, when its file is here (it is fetched on demand)
DETAIL_ZOOM = {"110m": MAX_ZOOM, "50m": 9, "10m": 11}    # the zoom past which each is faded as approximate
WINDOW_PAD = 1.5            # the finer outlines are cut to the map's window plus this share of its width and height on each side
DETAIL_PAD = 0.6            # and the detailed land and water to this much
LAP = 0.004                 # the coarse ground reaches this share of the window into it, so no hairline of sea shows between the two
DETAIL_MAX_KB = 3000        # detailed ground carried by a page; past it the tolerance is doubled until it fits, or the ground is left out
SHORE_MIN_DL = 0.08         # land and water closer than this in OKLab lightness get a shore line
SHORE_PX, SHORE_OPACITY = 0.7, 0.8
US = gk.Bounds(165.0, 15.0, -60.0, 72.0)          # a window inside this has the states of the United States, where one of them reaches it


def resolution(window) -> tuple[str, str, str, str, int]:
    """(resolution, countries entry, lakes entry, US states entry, coordinate decimals) for a page of this window."""
    import webmap
    fz = webmap.fit_zoom(gk.Bounds.parse(window).unrolled())
    R = mp.BASEMAP_REFS
    if fz >= FIT_10M:
        try:
            mp.load_ref_layer(R["countries_10"])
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


def shore(land, water, window):
    """Where dry land ends, as lines: coasts, lake shores and river banks, with no line where one water runs into another and none along the window's edge."""
    import shapely
    dry = gk.valid(shapely.intersection(land, window))
    if water is not None:
        dry = shapely.difference(dry, gk.valid(water))
    return gk.of_dim(shapely.difference(dry.boundary, window.boundary.buffer(1e-7)), 1)


# ---------------------------------------------------------------------------------------------------------------- what the page carries
def carried(plan) -> tuple[list[dict], dict, list[dict]]:
    """The page's own ground: (definitions in drawing order, collections by id, library records)."""
    import numpy as np
    import shapely
    t = plan.tokens
    window = mp.ground_window(plan)
    # the ground at the page's scale, not always 1:110m (whose borders are kilometres off under a page of one massif): 1:50m from a regional window, 1:10m (when its file is here) from a local one, cut to a window round the map; 1:110m otherwise
    res, cref, lref, sref, nd = resolution(window)
    plan._web_bundled = {"resolution": res, "detail_zoom": DETAIL_ZOOM[res]}
    import webmap
    if webmap._is_cartogram(plan.spec):
        # 5.21.0 (map-types spec T1): a cartogram's areas do not lie on true ground; the page has no ground under them (as the print map)
        plan.notes.append("background on the page: none under the cartogram (its areas no longer lie where true ground is)")
        return [], {}, []
    import map_render as _mr
    # a historical map's page has land without today's borders, as its print has
    past = _mr.historical_map(plan) and mp.bundled_mode(plan.spec) in ("auto", "land")
    near = far = wider = None
    if res != "110m":
        near = window.pad(share=WINDOW_PAD).to_geometry()
        wider = window.pad(share=WINDOW_PAD + 1.0)                # what is read of the finer outlines: past `near`, so cut() still finds the edge it makes
        far = window.pad(share=WINDOW_PAD - LAP).to_geometry()
        plan.notes.append(f"background on the page: Natural Earth 1:{res[:-1]}m countries and lakes in a window round the map, 1:110m past it")
    ground = detailed(plan)
    if ground and getattr(plan, "_page_over_tiles", False):
        plan.notes.append(f"ground on the page: {ground['provider']} land and water left out under the tile basemap (the tiles are the ground)")
        # what the page does not carry has no record on it: the register asked for OpenStreetMap's credit for land only the print map draws
        plan._not_on_page = {"land", "lake"} if ground["water"] is not None else {"land"}
        ground = None
    R = mp.BASEMAP_REFS
    land_style = {"fillColor": t["land"], "fillOpacity": 1, "color": t["land"] if past else t["frame"], "opacity": 1}
    todo = [("countries", cref, R["countries"], {**land_style, "weight": 0.8})]
    if US.covers(window) and not past:
        todo.append(("states", sref, R["states"], {**land_style, "color": t["frame"], "weight": 0.6}))
    todo.append(("lakes", lref, R["lakes"], {"fillColor": t["water"], "fillOpacity": 1, "color": t["water"], "weight": 0.5, "opacity": 1}))
    defs, cols, recs, shared, coast = [], {}, [], [], None
    for name, ref, coarse, style in todo:
        gdf, e = mp.load_ref_layer(ref)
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
            line = borders(seen) if ground and not past else None
            if line is not None:
                shared.append(line)
        if name == "states" and res == "50m":
            # the generalised states hold sounds and bays as land: they end at the countries' coast
            dry = shapely.union_all(gk.valid(coast))
            gdf = gdf.assign(geometry=[gk.of_dim(shapely.intersection(gk.valid(g), dry), 2) for g in seen])
        # the detailed water takes the place of the lakes where it was read (one resolution for both); past that the lakes stay
        read = ground["window"] if ground and name == "lakes" and ground["water"] is not None else None
        pieces = cut(gdf, inside=near, outside=read)
        if far is not None:
            wide, _e = mp.load_ref_layer(coarse)
            wide, places = gk.degrees(wide), int(limits.get("coarse_ground_decimals"))
            wide = wide.set_geometry(list(gk.valid(shapely.transform(wide.geometry.values, lambda a, places=places: np.round(a, places)))), crs=wide.crs)
            pieces = cut(wide, outside=far) + pieces
        defs.append({"id": f"base-{name}", "style": style})
        cols[f"base-{name}"] = {"type": "FeatureCollection", "features": features(pieces, nd)}
        recs.append(e)
    if ground:
        # the print map's detailed land and water on the page too, at full strength past the zoom where the bundled outlines fade, and their sources in the
        # credits: with the 1:10m ground alone a sound reads as land
        parts = [("ground-sea", ground.get("sea"), t["water"], False), ("ground-land", ground["land"], t["land"], False), ("ground-water", ground["water"], t["water"], False)]
        if ground["water"] is not None and ground["land"] is not None and shore_needed(t):
            # where the brand's land and water are close in lightness, the shore takes a thin frame-grey line
            parts.append(("ground-shore", shore(ground["land"], ground["water"], ground["window"]), t["frame"], True))
        # the detailed land lies over the bundled states and countries and would hide their borders past the first zooms: the borders two areas share are drawn again on top; the coast stays the ground's own
        lines = [shapely.intersection(x, near) if near is not None else x for x in shared]
        for name, g, colour, line in [*parts, ("borders", shapely.union_all(lines) if lines else None, t["frame"], True)]:
            g = gk.of_dim(g, 1) if line and g is not None else g
            if g is None or g.is_empty:
                continue
            px, op = (0, 0) if not line else (0.8, 1) if name == "borders" else (SHORE_PX, SHORE_OPACITY)
            d = {"id": f"base-{name}", "style": {"fillColor": colour, "fillOpacity": 0 if line else 1, "color": colour, "weight": px, "opacity": op}}
            defs.append({**d, **({"lines": True} if line else {}), **({"detail": True} if name != "borders" else {})})
            cols[d["id"]] = {"type": "FeatureCollection", "features": [_feature(g, 5)]}
        recs += [e for e in ground["entries"] if e and all(e is not r for r in recs)]
        plan.notes.append(f"ground on the page: {ground['provider']} land and water ({ground['kb']:,} KB, simplified to {ground['tol_m']:,.0f} m), "
                          "the same ground as the print map")
    return defs, cols, recs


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
            return {"land": ls, "water": ws, "sea": sea, "window": clip, "provider": prov or "detailed", "kb": kb,
                    "tol_m": tol * 111_320 * math.cos(math.radians(w.center[1])), "entries": [land.get("entry"), (water or {}).get("entry")]}
        tol *= 2
    plan.notes.append("ground on the page: the detailed land and water are too large to carry even simplified; the page draws the bundled ground")
    return None
