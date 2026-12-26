#!/usr/bin/env python3
"""us_geo: the shapes of the United States' own units, by the Census Bureau's files (a module of the US profile: every state, county and code
here is a US one).

    state_shape("US-AZ")          the state, from the finer counties when they are in the cache, else the bundled states
    counties("US-AZ")             its counties, with the source's name
    county_rows(pool, "Maricopa County")    the rows of one county name, as the Census spells it or without its county word
    metro_shape("14460")          a metropolitan area: its counties joined
    town_outline("Tempe", "US-AZ")    a town's own outline (an incorporated place or a census designated place)

region.py asks this module for a shape through the country's profile (`shapes`), so a country with finer files of its own adds a module, not a
branch. The counties at 1:500,000 are fetched into the library cache on first use; without them the bundled ones stand in and FALLBACK says why.
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import geom as gk  # noqa: E402
import gmap_common as gc  # noqa: E402
from resolve_text import name_key  # noqa: E402

STATES = "us_states_cb.parquet"
COUNTIES = "us_counties_cb.parquet"
FINER_COUNTIES = "ref.boundary.us.county.cb500k"
TOWNS = "ref.boundary.us.place.cb500k"
FALLBACK: list = []          # why the finer counties were not used: read once by region.resolve(), which turns it into MAP-REG-004
FETCH_FAILED: list = []      # the reason their download failed, kept for the session: one failed try is enough
_CACHE: dict = {}


def _bundled(name: str):
    if name not in _CACHE:
        import geopandas as gpd
        _CACHE[name] = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / name)
    return _CACHE[name]


def districts():
    """The bundled counties as a map names them: `name` ("Upshur County") and the shape."""
    return _bundled(COUNTIES)[["NAMELSAD", "geometry"]].rename(columns={"NAMELSAD": "name"})


def finer_counties():
    """(the counties at 1:500,000, their source), else the bundled ones, with the reason in FALLBACK."""
    try:
        import ref_fetch
        e = ref_fetch.find_entry(FINER_COUNTIES)
        p = ref_fetch.cached_path(e)
        if p is None and FETCH_FAILED:
            FALLBACK.append(("WARN", FETCH_FAILED[0]))
        elif p is None and os.environ.get("GMAP_OFFLINE") != "1":
            try:
                p = Path(ref_fetch.fetch(e)["path"])
            except Exception as ex:  # noqa: BLE001 - no network: the bundled counties stand in, said loudly
                FETCH_FAILED.append(f"the 1:500,000 counties ({FINER_COUNTIES}) could not be fetched ({type(ex).__name__}: {str(ex)[:120]})")
                FALLBACK.append(("WARN", FETCH_FAILED[-1]))
                p = None
        elif p is None:
            FALLBACK.append(("INFO", f"offline (GMAP_OFFLINE=1): the 1:500,000 counties ({FINER_COUNTIES}) are not cached"))
        if p is not None:
            if p.name not in _CACHE:
                import geopandas as gpd
                g = gpd.read_parquet(p) if p.suffix == ".parquet" else gpd.read_file(p)
                if "STUSPS" not in g.columns and "STATEFP" in g.columns:
                    g = g.merge(_bundled(STATES)[["STATEFP", "STUSPS"]], on="STATEFP", how="left")
                _CACHE[p.name] = g
            return _CACHE[p.name], "US Census cartographic boundary counties 1:500,000 (library cache)"
    except Exception:  # noqa: BLE001 - the bundled counties stand in
        pass
    return _bundled(COUNTIES), "US Census cartographic boundary counties (bundled)"


def state_shape(code: str) -> tuple | None:
    """(shape, source, name) of a state by its ISO code, or None when it is no state the Census draws."""
    post = str(code).split("-")[-1]
    st = _bundled(STATES)
    hit = st[st["STUSPS"] == post]
    if not len(hit):
        return None
    name = str(hit["NAME"].iloc[0])
    cn, src = finer_counties()
    if "library cache" in src and (cn["STUSPS"] == post).any():
        return gk.lonlat(cn[cn["STUSPS"] == post]).geometry.union_all(), src + ", dissolved to the state", name
    return hit.geometry.union_all(), "US Census cartographic boundary states (bundled)", name


def _bare(name: str) -> str:
    """A county name without its county word (Maricopa County is maricopa, Orleans Parish orleans)."""
    import resolve_places as rp
    n = name_key(name)
    for w in sorted((*rp.kinds()["county"]["words"], "city"), key=len, reverse=True):
        if n.endswith(" " + w):
            return n[: -len(w) - 1].strip()
    return n


def county_rows(pool, name: str):
    """The rows of one county name: by its full Census name first (Baltimore County, not also Baltimore city), else without its county word."""
    if "NAMELSAD" in pool.columns:
        full = pool[pool["NAMELSAD"].map(name_key) == name_key(name)]
        if len(full):
            return full
    return pool[pool["NAME"].map(_bare) == _bare(name)]


def second_level(area: str) -> tuple:
    """(the counties of one state, the source, the columns of their code and name)."""
    cn, src = finer_counties()
    pool = gk.lonlat(cn[cn["STUSPS"] == str(area).split("-")[-1]])
    return pool, src, ("GEOID" if "GEOID" in pool.columns else "NAME", "NAME")


def county_by_code(code: str) -> tuple[str, str] | None:
    """("US-AZ", "Maricopa County") for the five digits of a county."""
    cn = _bundled(COUNTIES)
    hit = cn[cn["GEOID"].astype(str) == str(code)]
    return (f"US-{hit['STUSPS'].iloc[0]}", str(hit["NAMELSAD"].iloc[0])) if len(hit) else None


def metro_shape(code: str) -> tuple | None:
    """(shape, source, title) of a metropolitan or micropolitan area by its five digits: its counties joined."""
    path = gc.plugin_root() / "assets" / "crosswalks" / "county_cbsa_omb2023.csv"
    with open(path, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["cbsa_code"] == str(code)]
    cn = _bundled(COUNTIES)
    hit = cn[cn["GEOID"].astype(str).isin({r["county_geoid"].zfill(5) for r in rows})]
    if not len(hit):
        return None
    return gk.lonlat(hit).geometry.union_all(), f"US Census counties (bundled), joined by the OMB's 2023 delineation ({len(hit)} counties)", rows[0]["cbsa_title"]


def town_outline(name: str, area: str, *, fetch: bool = True):
    """A town's own outline by its name and state, or None: read from the library cache, fetched once when it is not there and the network allows."""
    try:
        import map_plan as mp
        import ref_fetch
        e = ref_fetch.find_entry(TOWNS)
        if ref_fetch.cached_path(e) is None:
            if not fetch:
                return None
            ref_fetch.fetch_entry(TOWNS)
        g, _e = mp.load_ref_layer(TOWNS)
    except Exception:  # noqa: BLE001 - no outline here: the town's point and its frame stand in
        return None
    return outline_in(g, name, area)


def outline_in(g, name: str, area: str):
    """The outline of the place `name` in a state from a Census place table (NAME, and STUSPS or STATEFP), or None when it is not one row."""
    import country_profile
    if g is None or not len(g) or "NAME" not in g.columns:
        return None
    pool, post = g, str(area or "").upper().split("-")[-1]
    if post and "STUSPS" in g.columns:
        pool = g[g["STUSPS"].astype(str).str.upper() == post]
    elif post and "STATEFP" in g.columns:
        pool = g[g["STATEFP"].astype(str).str.zfill(2) == country_profile.part_code(f"US-{post}")]
    hit = pool[pool["NAME"].astype(str).map(name_key) == name_key(name)]
    if len(hit) != 1:
        return None
    geom = gk.lonlat(hit).geometry.iloc[0]
    return None if geom is None or geom.is_empty else geom
