#!/usr/bin/env python3
"""ground_detail: detailed land and water under a map, from the finest provider that covers the whole window (0.11.0 US; 1.5.0 anywhere).

    ground_detail.py prepare --spec MAP.yaml        fetch, once, what the map's window needs into the cache
    ground_detail.py prepare --bbox=W,S,E,N [--scale 150000] [--provider ID]   the same for a lon/lat box
    ground_detail.py status  --spec MAP.yaml        which provider the map takes, what is cached and what is missing; fetches nothing

1.5.0 (R3-GND): the providers are in data/ground-providers.yaml, finest first: us-tiger (a window wholly inside the United States), global-overture
(anywhere, finer than 1:1,500,000: the Overture base theme's land and water, read per z8 quadkey tile by overture_io), global-osm-simplified (1:10M
to 1:1.5M: the OSM simplified land polygons with the Natural Earth 10m lakes) and bundled-ne. Per window the build takes the finest provider whose
coverage holds the WHOLE window, at one resolution for land and water (MAP-CART-024), and says which and why (MAP-GND-001); a finer provider that is
not cached is skipped for the next and said (MAP-GND-002). A Seattle and Vancouver window is not wholly inside the US, so it takes Overture for all
its ground, not TIGER on one side and OSM on the other. The TIGER provider, as before:

The bundled ground is Natural Earth: its 1:10,000,000 coast is kilometres off on a map of a city. Finer than DETAIL_MAX_DENOMINATOR (1:1,500,000)
a US map draws instead:
  water  TIGER/Line area water for each county in the window (`ref.context.us.water-area.tiger`, one file a county): sounds, bays, lakes,
         reservoirs and wide rivers at the full TIGER detail, small ponds dropped by size at the map's scale
  land   TIGER/Line county subdivisions for each state in the window (`ref.boundary.us.cousub.tiger`, one file a state), which cover the land and
         its coastal and inland water, with that same TIGER water cut out (the build does the cut): the land's edge IS the water's edge, at one
         resolution. Rule (0.12.0): land and water on a map always come from one source at one resolution (MAP-CART-024). The 1:500,000
         counties used in 0.11.0 drew a generalized coast beside a detailed water edge.
  states the 1:5,000,000 state lines (`ref.boundary.us.state.cb5m`, bundled)
All three are public domain (U.S. Census Bureau). `prepare` fetches them through ref_fetch (the entries' own HTTPS URLs, hashes where stated) into
.geo-mapping/cache/library/; a map build reads only that cache and never goes online. A window with land outside the US (a map at the Canadian or
Mexican border) is not TIGER's: it takes the next provider that covers it whole.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import budget  # noqa: E402
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402
import limits  # noqa: E402

DETAIL_MAX_DENOMINATOR = 1_500_000
LAND_REF = "ref.boundary.us.cousub.tiger"                # per state (variant = two-digit FIPS); 0.11.0 used the 1:500,000 counties
RESOLUTION = "TIGER/Line (full resolution)"              # what both the land and the water of detailed ground are (MAP-CART-024)
WATER_REF = "ref.context.us.water-area.tiger"
COUNTY_INDEX_REF = "ref.boundary.us.county.cb"          # bundled: which counties a window touches
STATES_REF = "ref.boundary.us.state.cb5m"
MAX_COUNTIES = 60                                         # kept for older callers; 3.0.0 (G-09) caps by area and bytes instead
MAX_WINDOW_KM2 = 60_000                                   # a metro or city window (Seattle's metro is about 15,000 km2, Munich's 5,500)
MAX_DETAIL_MB = 500                                       # the estimated download of the US TIGER variant (land per state, water per county)
EST_MB_STATE, EST_MB_COUNTY = 30.0, 2.5


def window_km2(window_ll) -> float:
    import math
    x0, y0, x1, y1 = window_ll
    return abs(x1 - x0) * 111.32 * math.cos(math.radians((y0 + y1) / 2)) * abs(y1 - y0) * 110.57


def too_large(window_ll, download_mb: float = 0.0) -> str | None:
    """3.0.0 (G-09): why a window is too large for detailed ground (by its area and the expected bytes, the same rule anywhere), or None."""
    a = window_km2(window_ll)
    if a > MAX_WINDOW_KM2:
        return f"the window is about {a:,.0f} km2; detailed ground is for metro and city maps (at most {MAX_WINDOW_KM2:,} km2)"
    if download_mb > MAX_DETAIL_MB:
        return f"the window's detailed ground would be about {download_mb:,.0f} MB to fetch (at most {MAX_DETAIL_MB} MB)"
    return None
OSM_FALLBACK_MIN_DEN = 500_000                            # 5.22.0: the OSM simplified land stands in for partly read Overture ground from this scale
CALL_BUDGET_S = 140.0                                     # 5.22.0: a prepare call stops in time for a shell with a 170-180 s limit, and continues next call
MIN_WATER_MM2 = 0.8                                       # a pond smaller than this on the page is left out
NAMED_WATER_MM = limits.get("named_water_side_min")       # ...and one as large as a square of this side carries its name
NO_GROUND_WATER = ("swimming_pool", "wastewater")          # a club's pools and a plant's basins: pale shapes on a map of a few streets that nobody could name
STANDING_WATER = ("lake", "lagoon", "reservoir", "bay")   # a river's banks are named along the river, not here


class DetailError(Exception):
    pass


def counties_in(window_ll) -> list[str]:
    """Five-digit county FIPS codes whose (bundled, generalized) outline meets the lon/lat window."""
    import map_plan as mp
    from shapely.geometry import box
    g, _ = mp.load_ref_layer(COUNTY_INDEX_REF)
    g = gk.lonlat(g)
    w = box(*window_ll).buffer(0.02)
    hit = g[g.geometry.intersects(w)]
    col = "GEOID" if "GEOID" in hit.columns else next(c for c in hit.columns if c.upper() == "GEOID")
    return sorted(str(v).zfill(5) for v in hit[col])


def _entry(eid: str) -> dict:
    import ref_fetch as rf
    return rf.find_entry(eid)


def status(window_ll) -> dict:
    import ref_fetch as rf
    fips = counties_in(window_ll)
    states = sorted({f[:2] for f in fips})
    le, we = _entry(LAND_REF), _entry(WATER_REF)
    land = {s: rf.cached_path(le, s) for s in states}
    water = {f: rf.cached_path(we, f) for f in fips}
    return {"window": [round(v, 5) for v in window_ll], "counties": fips, "states": states,
            "land": {s: (str(p) if p else None) for s, p in land.items()},
            "water": {f: (str(p) if p else None) for f, p in water.items()},
            "missing": [f"{LAND_REF} --variant {s}" for s, p in land.items() if p is None] + [f"{WATER_REF} --variant {f}" for f, p in water.items() if p is None]}


def prepare(window_ll, refresh: bool = False, http=None) -> dict:
    import ref_fetch as rf
    st = status(window_ll)
    why = too_large(window_ll, len(st["states"]) * EST_MB_STATE + len(st["counties"]) * EST_MB_COUNTY)
    if why:
        raise DetailError(why)
    done = []
    for s_, p in st["land"].items():
        if refresh or p is None:
            r = rf.fetch_entry(LAND_REF, variant=s_, refresh=refresh, http=http)
            done.append({"entry": LAND_REF, "variant": s_, "path": r.get("path") or r.get("cache")})
    for f, p in st["water"].items():
        if refresh or p is None:
            r = rf.fetch_entry(WATER_REF, variant=f, refresh=refresh, http=http)
            done.append({"entry": WATER_REF, "variant": f, "path": r.get("path") or r.get("cache")})
    after = status(window_ll)
    return {"fetched": done, "counties": after["counties"], "missing": after["missing"]}


def load(window_ll, plan_crs, scale_den: float, map_width_mm: float, visible_width_m: float):
    """What a build draws, from the cache only: {land_ll, water (GeoDataFrame in plan_crs), entries, missing, counties}. Nothing is fetched."""
    import geopandas as gpd
    import shapely
    from shapely.geometry import box
    st = status(window_ll)
    out = {"land_ll": None, "water": None, "entries": [], "missing": st["missing"], "counties": st["counties"], "resolution": RESOLUTION}
    wbox = box(*window_ll)
    if st["water"] and any(p is None for p in st["water"].values()):
        return out                                      # land without all its water would draw water as land: all of a window, or none of it
    lparts = [gpd.read_parquet(p) for p in st["land"].values() if p]
    if lparts and all(st["land"].values()):
        import pandas as pd
        land = gpd.GeoDataFrame(pd.concat([gk.measure(x, "EPSG:4326") for x in lparts], ignore_index=True), crs="EPSG:4326")
        near = land[land.geometry.intersects(wbox)]
        if len(near):
            # the subdivisions cover land and water; the build cuts the TIGER water out, so the land's edge is the water's edge
            out["land_ll"] = shapely.make_valid(shapely.union_all(shapely.intersection(near.geometry.values, wbox)))
            out["entries"].append(_entry(LAND_REF))
            extra = _outside_us_land(window_ll)
            if extra is not None:                          # 1.14.0: a sliver across the border is land too (TIGER stops at it)
                out["land_ll"] = shapely.make_valid(shapely.union(out["land_ll"], extra))
                out["outside_us_share"] = round(extra.area / max(out["land_ll"].area, 1e-12), 5)
    parts = [gpd.read_parquet(p) for p in st["water"].values() if p]
    if parts:
        import pandas as pd
        w = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=parts[0].crs)
        w = gk.lonlat(w)
        w = w[w.geometry.intersects(wbox)].copy()
        w["geometry"] = shapely.make_valid(shapely.intersection(w.geometry.values, wbox))
        w = gk.project(w[~w.geometry.is_empty], plan_crs)
        mm_per_m = map_width_mm / max(visible_width_m, 1e-9)              # page millimetres per ground metre
        w = w[w.geometry.area * mm_per_m ** 2 >= MIN_WATER_MM2]
        # TIGER cuts water at county lines (Puget Sound is a dozen pieces): merged into one shape, so no county line is drawn across open water
        merged = shapely.make_valid(shapely.union_all(w.geometry.values)) if len(w) else None
        out["water"] = gpd.GeoDataFrame({"geometry": [merged] if merged is not None and not merged.is_empty else []}, crs=w.crs)
        out["entries"].append(_entry(WATER_REF))
    return out


# ------------------------------------------------------------------------------------------------------------------------ 1.5.0: providers
OVERTURE_REF = "ref.context.world.ground.overture"
OSM_REF = "ref.context.world.land.osm-simplified"
LAKES_REF = "ref.context.world.lakes.ne10"
OVERTURE_RES = "Overture base theme (OSM coastline and water)"
OSM_RES = "OSM simplified land polygons, Natural Earth 1:10m lakes"
NE_RES = "Natural Earth 1:10m"


def providers() -> list[dict]:
    return gc.load_yaml(gc.plugin_root() / "data" / "ground-providers.yaml")["providers"]


def _in_scale(p: dict, den: float | None) -> bool:
    if den is None:
        return True
    if p.get("max_denominator") and den >= float(p["max_denominator"]):
        return False
    return not (p.get("min_denominator") and den < float(p["min_denominator"]))


US_LAND_SHARE_OUTSIDE = 0.005          # TIGER takes a window whose land outside the US (with a 2 km margin) is at most this share of its land


def _land_split(window_ll, margin_deg: float = 0.02):
    """(the window's 10m land, the part of it outside the US states with a margin, 2 km by default), in lon/lat."""
    import shapely
    import map_plan as mp
    from shapely.geometry import box
    wbox = box(*window_ll)
    ocean, _ = mp.load_ref_layer(mp.BASEMAP_REFS["ocean"])
    ocean = gk.lonlat(ocean)
    land = shapely.difference(wbox, shapely.union_all(shapely.intersection(ocean.geometry.values, wbox)))
    if land.area <= 0:
        return land, None
    states, _ = mp.load_ref_layer(mp.BASEMAP_REFS["states"])
    us = shapely.union_all(gk.measure(states, "EPSG:4326").geometry.values)
    return land, shapely.difference(land, us.buffer(margin_deg) if margin_deg else us)


def us_holds(window_ll) -> bool:
    """Whether the window's land lies wholly inside the United States (TIGER's coverage): the 10m land of the window, less the US states with
    a 2 km margin, under 0.5 percent of it. 1.14.0: the land decides, not a grid of sample points. 1.13 first asked
    geo_locale.countries_in, whose corner point in the Strait of Juan de Fuca read as Canada, and refused TIGER for a Puget Sound map whose
    land outside the US was 0.4 percent."""
    land, outside = _land_split(window_ll)
    if outside is None or land.area <= 0:
        return True
    return outside.area / land.area <= US_LAND_SHARE_OUTSIDE


def _outside_us_land(window_ll):
    """The sliver of land outside the US that a TIGER window may hold (at most 0.5 percent of its land), from the bundled 10m coast, so it is
    drawn as land and not as water. None when there is none."""
    try:
        _, outside = _land_split(window_ll, 0.0)            # up to the border itself, where TIGER's land stops
    except Exception:  # noqa: BLE001
        return None
    return None if outside is None or outside.is_empty or outside.area <= 0 else outside


def overture_release() -> str:
    return str((_entry(OVERTURE_REF).get("delivery") or {}).get("release"))


def overture_status(window_ll) -> dict:
    import overture_io as ov
    rel = overture_release()
    tiles = ov.tiles_for(window_ll)
    have = {q: ov.find_tile(rel, q) for q in tiles}
    return {"provider": "global-overture", "release": rel, "tiles": tiles, "paths": {q: str(p) for q, p in have.items() if p},
            "missing": [f"{OVERTURE_REF} --variant {q}" for q, p in have.items() if p is None]}


def osm_status() -> dict:
    import ref_fetch as rf
    p = rf.cached_path(_entry(OSM_REF))
    return {"provider": "global-osm-simplified", "path": str(p) if p else None, "missing": [] if p else [OSM_REF]}


def provider_status(pid: str, window_ll) -> dict:
    if pid == "us-tiger":
        st = status(window_ll)
        why = too_large(window_ll, len(st["states"]) * EST_MB_STATE + len(st["counties"]) * EST_MB_COUNTY)
        if why:
            st["missing"] = st["missing"] or [why]
            st["too_large"] = True
        return {"provider": pid, **st}
    if pid == "global-overture":
        return overture_status(window_ll)
    if pid == "global-osm-simplified":
        return osm_status()
    return {"provider": pid, "missing": []}


def choose(window_ll, den: float | None, *, cached_only: bool = True, asked: str | None = None) -> dict:
    """The provider for a window: the finest whose coverage holds the whole window and whose scales include the map's, and, with cached_only,
    whose files are cached. -> {provider, why, skipped: [{provider, why}], status}."""
    skipped = []
    us = None
    for p in providers():
        pid = p["id"]
        if asked and asked != "auto" and pid != asked and pid != "bundled-ne":
            continue
        fallback = False
        if not _in_scale(p, den):
            # 5.22.0 (run day 7, item 21): while the Overture ground of a 1:500,000 to 1:1,500,000 window is only partly read, the OSM
            # simplified land polygons stand in for it rather than Natural Earth's 1:10,000,000 coast
            if not (pid == "global-osm-simplified" and den is not None and OSM_FALLBACK_MIN_DEN <= den < DETAIL_MAX_DENOMINATOR
                    and any(k["provider"] == "global-overture" and k.get("missing") for k in skipped)):
                continue
            fallback = True
        if p.get("coverage") == "us":
            us = us_holds(window_ll) if us is None else us
            if not us:
                skipped.append({"provider": pid, "why": "the window is not wholly inside the United States"})
                continue
        st = provider_status(pid, window_ll)
        if st.get("too_large"):
            skipped.append({"provider": pid, "why": f"the window is larger than detailed ground is for ({st['missing'][0]})"})
            continue
        if cached_only and st.get("missing"):
            skipped.append({"provider": pid, "why": "not cached for this window (" + "; ".join(st["missing"][:3]) + ("; ..." if len(st["missing"]) > 3 else "") + ")",
                            "missing": st["missing"]})
            continue
        scale = f"1:{den:,.0f}" if den else "this scale"
        why = {"us-tiger": f"the window lies wholly inside the United States and the map is {scale}: TIGER/Line, public domain",
               "global-overture": f"the map is {scale}, finer than 1:1,500,000" + (", and the window is not wholly inside the United States" if us is False else "")
                                  + ": the Overture base theme (OSM-derived, ODbL)",
               "global-osm-simplified": (f"the map is {scale}; the Overture ground of this window is not wholly read yet (ground_detail.py prepare "
                                         "continues it), so the OSM simplified land polygons (ODbL) stand in" if fallback else
                                         f"the map is {scale}, between 1:10,000,000 and 1:1,500,000: the OSM simplified land polygons (ODbL)"),
               "bundled-ne": "Natural Earth, bundled" + (": nothing finer is cached for this window" if skipped else f" (right at {scale})")}[pid]
        return {"provider": pid, "why": why, "skipped": skipped, "status": st, **({"fallback": True} if fallback else {})}
    return {"provider": "bundled-ne", "why": "Natural Earth, bundled", "skipped": skipped, "status": {}}


def load_overture(window_ll, plan_crs, map_width_mm: float, visible_width_m: float) -> dict:
    """Overture land and water for the window, from the cached tiles only. -> {land_ll, water (in plan_crs), entries, missing, resolution}."""
    import geopandas as gpd
    import pandas as pd
    import shapely
    from shapely.geometry import box
    st = overture_status(window_ll)
    out = {"land_ll": None, "water": None, "entries": [], "missing": st["missing"], "resolution": OVERTURE_RES, "tiles": st["tiles"]}
    if st["missing"]:
        return out
    parts = [gpd.read_parquet(st["paths"][q]) for q in st["tiles"]]
    parts = [p for p in parts if len(p)]
    wbox = box(*window_ll)
    g = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs="EPSG:4326") if parts else gpd.GeoDataFrame({"kind": []}, geometry=[], crs="EPSG:4326")
    g = g[g.geometry.intersects(wbox)]
    land = g[g["kind"] == "land"] if len(g) else g
    water = g[g["kind"] == "water"] if len(g) else g
    out["land_ll"] = shapely.make_valid(shapely.union_all(shapely.intersection(land.geometry.values, wbox))) if len(land) else shapely.Polygon()
    w = water.copy()
    if len(w):
        w["geometry"] = shapely.make_valid(shapely.intersection(w.geometry.values, wbox))
        w = gk.project(w[~w.geometry.is_empty], plan_crs)
        mm_per_m = map_width_mm / max(visible_width_m, 1e-9)
        w = w[w.geometry.area * mm_per_m ** 2 >= MIN_WATER_MM2]
        w = w[~w["class"].isin(NO_GROUND_WATER)] if "class" in w.columns else w
        if "name" in w.columns:                          # a tile read before names were kept has none
            named = w[w["name"].notna() & w["class"].isin(STANDING_WATER)][["name", "geometry"]].dissolve(by="name", as_index=False)
            out["named"] = named[named.geometry.area * mm_per_m ** 2 >= NAMED_WATER_MM ** 2]
    merged = shapely.make_valid(shapely.union_all(w.geometry.values)) if len(w) else None
    out["water"] = gpd.GeoDataFrame({"geometry": [merged] if merged is not None and not merged.is_empty else []}, crs=plan_crs)
    e = _entry(OVERTURE_REF)
    out["entries"] = [e]
    return out


def load_osm(window_ll) -> dict:
    """The OSM simplified land for the window (lon/lat), from the cached file only; the water is the inverse with the Natural Earth 10m lakes."""
    import geopandas as gpd
    import shapely
    from shapely.geometry import box
    st = osm_status()
    out = {"land_ll": None, "water": None, "entries": [], "missing": st["missing"], "resolution": OSM_RES}
    if st["missing"]:
        return out
    wbox = box(*window_ll)
    t = gk.transformer("EPSG:4326", "EPSG:3857")
    xs, ys = t.transform([window_ll[0], window_ll[2], window_ll[0], window_ll[2]], [window_ll[1], window_ll[1], window_ll[3], window_ll[3]])
    g = gpd.read_parquet(st["path"], bbox=None)
    g = g.cx[min(xs):max(xs), min(ys):max(ys)] if g.crs is not None and not g.crs.is_geographic else g.cx[window_ll[0]:window_ll[2], window_ll[1]:window_ll[3]]
    g = gk.lonlat(g)
    out["land_ll"] = shapely.make_valid(gk.joined(shapely.intersection(g.geometry.values, wbox))) if len(g) else shapely.Polygon()
    out["entries"] = [_entry(OSM_REF)]
    return out


def _tried_file() -> Path:
    import ref_fetch as rf
    return rf.cache_dir() / "ground-tried.json"


def tried(provider: str, window_ll) -> dict | None:
    """{at, why} when a read of this provider's ground for this window was tried within limits.get("ground_tried_hours") and could not be done."""
    try:
        row = json.loads(_tried_file().read_text(encoding="utf-8")).get(_try_key(provider, window_ll))
        old = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(row["at"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return row if old < dt.timedelta(hours=limits.get("ground_tried_hours")) else None


def _try_key(provider: str, window_ll) -> str:
    return provider + ":" + ",".join(f"{v:.2f}" for v in window_ll)


def _note_try(provider: str, window_ll, why: str) -> None:
    p = _tried_file()
    try:
        rows = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        rows[_try_key(provider, window_ll)] = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "why": why}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(dict(list(rows.items())[-50:])), encoding="utf-8")
    except (OSError, ValueError):
        pass                                              # a note for the next build's words; the read's own error is what matters


def prepare_window(window_ll, den: float | None, *, provider: str | None = None, **kw) -> dict:
    """_prepare_window; a read that fails is noted for the build that follows, so it does not send anybody to the step that has just failed."""
    try:
        return _prepare_window(window_ll, den, provider=provider, **kw)
    except Exception as ex:
        _note_try(provider or choose(window_ll, den, cached_only=False)["provider"], window_ll, gc.cut(ex, 160))
        raise


def _prepare_window(window_ll, den: float | None, *, refresh: bool = False, http=None, provider: str | None = None, cap_bytes: int | None = None,
                    time_budget_s: float | None = None) -> dict:
    """Fetch, once, what the window's provider needs: the finest provider that covers the whole window at this scale (not only what is cached).
    Overture tiles are read one at a time through ref_fetch (host-side through the MCP tool, as every fetch), within the window's byte cap.
    5.22.0: the Overture read is resumable (_prepare_overture): `done` says whether the window is whole, and a call that stops (its time or
    its cap) keeps what it read for the next."""
    import ref_fetch as rf
    sel = choose(window_ll, den, cached_only=False, asked=provider)
    pid = sel["provider"]
    out = {"provider": pid, "why": sel["why"], "fetched": [], "skipped": sel["skipped"]}
    if pid == "us-tiger":
        try:
            out.update(prepare(window_ll, refresh, http=http))
        except rf.FetchError as ex:
            # 5.25.17 (run 24, item 70): www2.census.gov did not answer and a street map was drawn on the bundled 1:10,000,000 coast; the next
            # provider of this scale (the Overture ground, anywhere in the world) is read instead, unless TIGER was asked for by name
            if provider == "us-tiger":
                raise
            _note_try("us-tiger", window_ll, gc.cut(ex, 160))
            out = prepare_window(window_ll, den, refresh=refresh, http=http, provider="global-overture", cap_bytes=cap_bytes, time_budget_s=time_budget_s)
            out["why"] = f"TIGER/Line could not be read ({gc.cut(ex, 160)}); {out['why']}"
            out["skipped"] = [{"provider": "us-tiger", "why": f"could not be downloaded ({gc.cut(ex, 160)})"}] + list(out.get("skipped") or [])
    elif pid == "global-overture":
        out.update(_prepare_overture(window_ll, den, refresh=refresh, http=http, cap_bytes=cap_bytes, time_budget_s=time_budget_s))
    elif pid == "global-osm-simplified":
        if refresh or osm_status()["missing"]:
            r = rf.fetch_entry(OSM_REF, refresh=refresh, http=http)
            out["fetched"].append({"entry": OSM_REF, "path": r.get("path")})
        out["missing"] = osm_status()["missing"]
    else:
        out["missing"] = []
    return out


def prepare_frames(frames: list[tuple], http=None) -> list[dict]:
    """The ground of every frame a video films, [(lon/lat window, scale denominator)]: a stop's frame is wider than the print map's, so the
    ground read for the map can end inside it, and one stop drew a river the next one had lost. Best effort: a frame whose ground cannot be
    read keeps the build's own finding (MAP-GND-002). The frames share one call's time (call_budget). -> what each frame got."""
    import time
    out, budget, t0 = [], call_budget(), time.monotonic()
    for win, den in frames:
        left = None if budget is None else budget - (time.monotonic() - t0)
        if left is not None and left < 5:
            break
        try:
            out.append(prepare_window(win, den, http=http, time_budget_s=left))
        except Exception as ex:  # noqa: BLE001 - said by the build that draws the frame
            out.append({"provider": None, "error": str(ex).splitlines()[0][:200] if str(ex) else type(ex).__name__})
    return out


def progress_path(window_ll, release: str) -> Path:
    """5.22.0 (run day 8, items 22, 24): where a window's prepare records how far it got, beside the shared tiles (keyed by area and release)."""
    import hashlib
    import overture_io as ov
    key = hashlib.sha256((",".join(f"{float(v):.4f}" for v in window_ll) + "|" + str(release)).encode()).hexdigest()[:16]
    return ov.ground_dir(release) / "_progress" / f"{key}.json"


def read_progress(window_ll, release: str | None = None) -> dict:
    try:
        return json.loads(progress_path(window_ll, release or overture_release()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_progress(window_ll, release: str, rec: dict) -> None:
    p = progress_path(window_ll, release)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        part = p.with_name(f"{p.name}.{os.getpid()}.part")          # 5.27.0: replaced whole, so another build never reads half a record
        part.write_text(json.dumps(rec, indent=2), encoding="utf-8")
        os.replace(part, p)
    except OSError:
        pass


def call_budget(asked: float | None = None) -> float | None:
    """The seconds one prepare call may spend: --time-budget-s, else GEO_MAPPING_CALL_BUDGET_S, else CALL_BUDGET_S; 0 means no limit."""
    v = asked if asked is not None else os.environ.get("GEO_MAPPING_CALL_BUDGET_S")
    try:
        v = float(v) if v is not None else CALL_BUDGET_S
    except ValueError:
        v = CALL_BUDGET_S
    return None if v <= 0 else v


def cap_for_call(cap_bytes: int | None = None) -> int:
    """5.22.0 (run day 8, items 22, 24): the bytes one call may read: --cap-mb, else GEO_MAPPING_GROUND_CAP_MB (so a draft that runs prepare for
    you can be given more), else the library entry's cap_mb. It is the call's cap, said whole in every message: never the part a tile had left."""
    if cap_bytes:
        return int(cap_bytes)
    env = os.environ.get("GEO_MAPPING_GROUND_CAP_MB")
    try:
        if env and 1 <= float(env) <= 5000:
            return int(float(env) * 1e6)
    except ValueError:
        pass
    return int(float((_entry(OVERTURE_REF).get("delivery") or {}).get("cap_mb", 1000)) * 1e6)


def _prepare_overture(window_ll, den, *, refresh: bool = False, http=None, cap_bytes: int | None = None, time_budget_s: float | None = None) -> dict:
    """5.22.0 (run day 7, item 21; run day 8, items 22, 24): one bounded chunk of a window's Overture ground. Tiles are read in order; each
    file's rows are kept as they arrive (overture_io.partial_dir), so a call stopped by its time (TimeUp) or its cap (CapExceeded) loses
    nothing, and the next call, from any job folder, continues: the tiles and the progress record are in the shared cache.
    -> {fetched, bytes, missing, done, tiles, tiles_done, progress, findings, next?}; `stopped` says what ended it."""
    import time as _t

    import overture_io as ov
    rel = overture_release()
    cap = cap_for_call(cap_bytes)
    budget = call_budget(time_budget_s)
    deadline = (_t.monotonic() + budget) if budget else None
    tiles = overture_status(window_ll)["tiles"]
    prog = {} if refresh else read_progress(window_ll, rel)
    prog.update({"window": [round(float(v), 5) for v in window_ll], "release": rel, "tiles": tiles, "calls": int(prog.get("calls") or 0) + 1})
    out = {"fetched": [], "bytes": 0, "tiles": len(tiles), "findings": []}
    used = idx = 0
    stop = None
    try:
        for q in tiles:
            if ov.find_tile(rel, q) is not None and not refresh:
                continue
            if deadline is not None and _t.monotonic() > deadline:
                raise ov.TimeUp("the call's time ran out between tiles")
            try:
                r = ov.fetch_tile(q, rel, http=http, refresh=refresh, cap_bytes=max(1, cap - used), deadline=deadline)
            except ov.CapExceeded:
                stop = "cap"
                raise
            used += int(r.get("bytes") or 0)
            idx += int(r.get("index_bytes") or 0)
            out["fetched"].append({"entry": OVERTURE_REF, "variant": q, "path": r["path"], "bytes": r.get("bytes")})
    except ov.TimeUp as ex:
        stop = "time"
        out["stopped"] = str(ex)
        # 5.23.1 (live check of 5.23.0, the run day 7/8 Overture prepare): the rows and footers read before the time ran out are this call's too
        used += int(getattr(ex, "bytes", 0) or 0)
        idx += int(getattr(ex, "index_bytes", 0) or 0)
    except ov.CapExceeded:                                 # a part, as when the time ran out: what was read is kept, and a coarser ground is drawn meanwhile
        out["stopped"] = f"the call read its {cap / 1e6:,.4g} MB"
        out["findings"].append({"id": "MAP-GND-003", "severity": "WARN", "message": f"this call read its cap of {cap / 1e6:,.4g} MB of Overture data before the window's "
                                "ground was whole; what was read is kept. Run prepare again to go on, with a larger --cap-mb to read more at once, or make the map's window smaller"})
    missing = overture_status(window_ll)["missing"]
    done = not missing
    prog.update({"bytes_read": int(prog.get("bytes_read") or 0) + used, "last_stop": stop, "done": done,
                 "tiles_done": len(tiles) - len(missing)})
    _write_progress(window_ll, rel, prog)
    out.update({"bytes": used, "index_bytes": idx, "missing": missing, "done": done, "tiles_done": len(tiles) - len(missing), "progress": str(progress_path(window_ll, rel)),
                "cache": str(ov.ground_dir(rel))})
    if not done:
        out["next"] = ("run the same prepare again: it continues where this call stopped (the tiles and the rows read so far are kept, "
                       "for every job on this window)")
        out["findings"].append({"id": "MAP-GND-005", "severity": "INFO",
                                "message": f"the Overture ground is {len(tiles) - len(missing)} of {len(tiles)} tile(s) read after {prog['calls']} call(s) "
                                           f"({used / 1e6:,.1f} MB this call" + (f", and {idx / 1e6:,.1f} MB of the files' index, read once" if idx else "")
                                           + f"); {out['next']}"})
        if den is not None and OSM_FALLBACK_MIN_DEN <= float(den) < DETAIL_MAX_DENOMINATOR and osm_status()["missing"] and \
                (deadline is None or _t.monotonic() < deadline + 30):
            # 5.22.0 (run day 7, item 21): the stand-in a build draws meanwhile (24 MB, once for every map)
            try:
                import ref_fetch as rf
                rf.fetch_entry(OSM_REF, http=http)
                out["fallback"] = {"provider": "global-osm-simplified", "entry": OSM_REF}
            except Exception as ex:  # noqa: BLE001 - the bundled ground is then drawn, as before
                out["fallback"] = {"provider": "bundled-ne", "why": gc.cut(ex, 160) if str(ex) else type(ex).__name__}
        elif den is not None and OSM_FALLBACK_MIN_DEN <= float(den) < DETAIL_MAX_DENOMINATOR:
            out["fallback"] = {"provider": "global-osm-simplified", "entry": OSM_REF}
    return out


def window_of_spec(spec: str):
    import map_plan as mp
    plan = mp.prepare(spec)
    return mp.detail_window(plan), mp.scale_denominator(plan)


def windows_of_spec(spec: str) -> list[tuple]:
    """Every (window, scale) the spec draws: one for a map, a sheet's own for its panels (5.25.16)."""
    import sheet
    return sheet.ground_windows(spec) if sheet.is_sheet(spec) else [window_of_spec(spec)]


def panel_files(spec_path: str) -> list[str]:
    """The MapSpecs a spec is made of: itself, or a sheet's panels."""
    import sheet
    if not sheet.is_sheet(spec_path):
        return [str(spec_path)]
    base = Path(spec_path).parent
    return list(dict.fromkeys(str(base / str(p.get("spec") or p.get("base"))) for p in sheet.load(Path(spec_path))["panels"]))


def fetch_spec_layers(spec_path: str, refresh: bool = False) -> list[dict]:
    """2.1.0: the library layers a MapSpec uses that are fetched on demand, fetched in the same step as the ground, so the
    build does not stop once per uncached layer. -> one record per file: {layer, entry, variant, status, error?}."""
    import gmap_common as gc_
    import map_plan as mp
    import ref_fetch as rf
    spec = gc_.load_mapspec(spec_path)
    todo = mp.uncached_ref_layers(spec) if not refresh else [
        {"layer": ly.get("id"), "entry": ly["source"]["id"], "variant": None} for ly in spec.get("layers") or []
        if isinstance(ly.get("source"), dict) and ly["source"].get("type") == "ref"
        and (mp.library_entry(ly["source"]["id"]).get("delivery") or {}).get("mode") == "fetch"]
    out = []
    for m in todo:
        try:
            rf.fetch_for_layer(mp.library_entry(m["entry"]), m["variant"], refresh=refresh)
            out.append({**m, "status": "fetched"})
        except Exception as ex:  # noqa: BLE001 - one file that cannot be fetched is said; the others still are
            out.append({**m, "status": "failed", "error": gc.cut(ex, 200)})
            print(f"ground_detail: {m['entry']} was not fetched: {gc.cut(ex, 200)}", file=sys.stderr)
    return out


def prepare_hoods(win, den, refresh: bool = False) -> dict:
    """5.12.0 (B5): a city or local map's neighbourhood names, read once with its ground (hoods.py); a read that fails is said, never fatal."""
    import hoods
    if den is not None and float(den) > hoods.MAX_DEN:
        return {"skipped": f"1:{float(den):,.0f} is smaller than 1:{hoods.MAX_DEN:,}"}
    try:
        return hoods.prepare(win, refresh=refresh)
    except Exception as ex:  # noqa: BLE001
        return {"failed": f"{type(ex).__name__}: {gc.cut(ex, 160)}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("prepare", "status"))
    ap.add_argument("--spec")
    ap.add_argument("--bbox")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--scale", type=float, help="the map's scale denominator with --bbox (default: none, every provider is considered)")
    ap.add_argument("--provider", help="a provider id from data/ground-providers.yaml (default: the finest that covers the window)")
    ap.add_argument("--layers-only", action="store_true", help="5.0.1: with prepare --spec, fetch the library layers the MapSpec uses and leave the ground alone")
    ap.add_argument("--cap-mb", type=float, help="1.14.0: the most Overture data to read for the window, in MB (default: the library entry's, 1000); "
                                                 "a large sound or coast may need more (Puget Sound read about 400). 5.22.0: a cap for this call; "
                                                 "what it read is kept and the next call continues")
    ap.add_argument("--time-budget-s", type=float, help="5.22.0: the seconds this call may read for (default 140, or GEO_MAPPING_CALL_BUDGET_S; "
                                                        "0 for no limit); it stops between files, keeps what it read, and the next call continues")
    a = ap.parse_args(argv)
    budget.arm("ground", a.spec)
    gc.note_vm_mount()                                     # 5.22.0 (run day 8, items 20, 21): the data server can then tell the connected folder
    if a.cap_mb is not None and not 1 <= a.cap_mb <= 5000:
        print("ground_detail: --cap-mb is between 1 and 5000", file=sys.stderr)
        return gc.EXIT_USAGE
    try:
        pre = None
        if a.spec and a.cmd == "prepare":
            # 5.0.1: the MapSpec's own library layers first. The window is asked from the plan, and the plan stops at a layer that is not
            # in the cache yet, so prepare never reached the step that fetches it (a MapSpec framed by its region, 5.0.0's road).
            pre = [x for f in panel_files(a.spec) for x in fetch_spec_layers(f, refresh=a.refresh)]
            if a.layers_only:
                print(json.dumps({"library_layers": pre}, indent=2, default=str))
                return gc.EXIT_OK if not any(x["status"] == "failed" for x in pre) else gc.EXIT_SERVICE
        if a.spec:
            wins = windows_of_spec(a.spec)
            win, den = wins[0]
        elif a.bbox:
            win, den = tuple(float(v) for v in a.bbox.split(",")), a.scale
        else:
            print("ground_detail: give --spec MAP.yaml or --bbox=W,S,E,N", file=sys.stderr)
            return gc.EXIT_USAGE
        if a.spec and a.cmd == "prepare" and not os.environ.get("GEO_MAPPING_HOME"):
            # 1.14.0: the ground for a MapSpec is kept beside it, so its build finds it from any folder
            with gc.outputs_in(Path(a.spec).resolve().parent) as od:
                res = {}
                for win, den in reversed(wins):           # a sheet whose panels have their own frames: each is read, the first one's record kept
                    was = res
                    res = prepare_window(win, den, refresh=a.refresh, provider=a.provider, cap_bytes=int(a.cap_mb * 1e6) if a.cap_mb else None,
                                         time_budget_s=a.time_budget_s)
                    if was.get("done") is False:
                        res["done"] = False
                res.setdefault("cache", str(od / "cache"))
                res["library_layers"] = pre if pre is not None else fetch_spec_layers(a.spec, refresh=a.refresh)
                res["neighbourhoods"] = prepare_hoods(win, den, refresh=a.refresh)
            print(json.dumps(res, indent=2, default=str))
            return gc.EXIT_OK
        if a.cmd == "status":
            sel = choose(win, den, cached_only=True, asked=a.provider)
            best = choose(win, den, cached_only=False, asked=a.provider)
            res = {"window": [round(v, 5) for v in win], "scale_denominator": round(den) if den else None, "provider": sel["provider"], "why": sel["why"],
                   "finest": best["provider"], "skipped": sel["skipped"], "status": best.get("status")}
            if best["provider"] == "global-overture":           # 5.22.0: how far an earlier prepare got
                pr = read_progress(win)
                if pr:
                    res["progress"] = {k: pr.get(k) for k in ("tiles_done", "calls", "bytes_read", "last_stop", "done")}
        else:
            res = prepare_window(win, den, refresh=a.refresh, provider=a.provider, cap_bytes=int(a.cap_mb * 1e6) if a.cap_mb else None,
                                 time_budget_s=a.time_budget_s)
        print(json.dumps(res, indent=2, default=str))
        return gc.EXIT_OK
    except DetailError as ex:
        print(f"ground_detail: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE
    except Exception as ex:  # noqa: BLE001 - a refused read is said, never a traceback
        if type(ex).__name__ in ("Refused", "PlanError"):      # 5.0.1: a plan that cannot be made is said in one line, never a traceback
            print(f"ground_detail: {ex}", file=sys.stderr)
            return getattr(ex, "code", None) or gc.EXIT_REFUSED
        if type(ex).__name__ in ("FetchError", "ServiceError", "Refusal"):     # 5.25.15 (run 22): a host that refuses or does not answer, said in one line
            print(f"ground_detail: {ex}", file=sys.stderr)
            code = getattr(ex, "code", None)
            return code if isinstance(code, int) and 0 < code < 10 else gc.EXIT_SERVICE
        raise


if __name__ == "__main__":
    sys.exit(main())
