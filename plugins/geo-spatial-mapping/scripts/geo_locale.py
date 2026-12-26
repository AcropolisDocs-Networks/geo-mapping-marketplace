"""geo_locale: where a map is, and what that means for it (1.5.0, R3-UNITS, R3-CRS, R3-LOC).

    country_at(lon, lat)      the ISO 3166-1 alpha-2 code under a point: the bundled Natural Earth 10m admin-1 (simplified), else the 110m
                              countries, else the nearest admin-1 unit within 25 km (a coastal city centre on the water); None at sea
    country(iso)              its row of data/countries.yaml: name, M49 region, units, locale, paper, admin words
    units_at, locale_at       the distance units and the date style there (miles and en-US in the US, Liberia and Myanmar; km and en-GB elsewhere)
    date_text(d, locale)      "November 10, 2026" (en-US), "10 November 2026" (en-GB), "2026-11-10" (iso)
    national_crs(iso, purpose, lon)   the country's preset (data/national-crs.yaml), or None

No code path here assumes the United States: the US is one row of the table like any other.
"""
from __future__ import annotations

import math

import datetime as dt
import functools
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402

LOCALES = ("en-US", "en-GB", "iso")
NEAREST_KM = 25.0


@functools.lru_cache(maxsize=1)
def state_names() -> frozenset[str]:
    """The names of the United States' states, from the bundled outlines."""
    import pandas as pd
    try:
        return frozenset(pd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "us_states_cb.parquet", columns=["NAME"])["NAME"].astype(str))
    except (OSError, KeyError, ValueError):                # no bundled outlines here: no name is held back for a state's
        return frozenset()


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return gc.load_yaml(gc.plugin_root() / "data" / "countries.yaml")["countries"]


@functools.lru_cache(maxsize=1)
def crs_table() -> dict:
    return gc.load_yaml(gc.plugin_root() / "data" / "national-crs.yaml")


def country(iso: str | None) -> dict | None:
    return table().get(str(iso).upper()) if iso else None


@functools.lru_cache(maxsize=1)
def _admin1():
    import geopandas as gpd
    import shapely
    g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_10m_admin1_loc.parquet")
    import admin1_now
    g = admin1_now.current(g)
    return g, shapely.STRtree(g.geometry.values)


@functools.lru_cache(maxsize=1)
def _admin0():
    import geopandas as gpd
    import shapely
    g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_110m_countries.parquet")
    return g, shapely.STRtree(g.geometry.values)


def admin1_at(lon: float, lat: float) -> dict | None:
    """The admin-1 unit under a point (its row as a dict, with the geometry), or the nearest within NEAREST_KM."""
    import math
    import shapely
    if not (math.isfinite(float(lon)) and math.isfinite(float(lat))) or abs(float(lon)) > 180 or abs(float(lat)) > 90:
        return None                    # 5.25.9 (run 17, item 50, issue av): a polar map's centre in its own metres stopped the build (GEOSException)
    g, tree = _admin1()
    p = shapely.Point(float(lon), float(lat))
    try:
        idx = tree.query(p, predicate="intersects")
    except Exception:  # noqa: BLE001 - a point GEOS cannot test is under no unit
        return None
    if not len(idx):
        near = tree.query_nearest(p, max_distance=NEAREST_KM / 111.0)
        if not len(near):
            return None
        idx = near
    r = g.iloc[int(idx[0])]
    return {k: r[k] for k in g.columns}


@functools.lru_cache(maxsize=4096)
def country_at(lon: float, lat: float) -> str | None:
    a = admin1_at(round(float(lon), 4), round(float(lat), 4))
    if a is not None and a.get("iso_a2") and str(a["iso_a2"]) not in ("-1", "-99", "None"):
        return str(a["iso_a2"]).upper()
    import shapely
    g, tree = _admin0()
    idx = tree.query(shapely.Point(float(lon), float(lat)), predicate="intersects")
    for i in idx:
        v = str(g.iloc[int(i)].get("ISO_A2_EH") or g.iloc[int(i)].get("ISO_A2") or "")
        if len(v) == 2 and v.isalpha():
            return v.upper()
    return None


def units_at(lon: float, lat: float) -> str:
    c = country(country_at(lon, lat))
    return (c or {}).get("units", "km")


def locale_for(iso: str | None) -> str:
    return (country(iso) or {}).get("locale", "en-GB")


def date_text(d: dt.date, locale: str = "en-US") -> str:
    if locale == "iso":
        return d.isoformat()
    if locale == "en-GB":
        return f"{d.day} {d.strftime('%B')} {d.year}"
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def admin_word(iso: str | None, level: int = 1) -> str:
    words = (country(iso) or {}).get("admin") or ["region"]
    return words[min(level, len(words)) - 1]


WORLD_SPAN_DEG = 120.0       # a map wider than this (in longitude) shows no one country: no country under the centre (1.14.0)


def plan_country(plan) -> str | None:
    """The country a plan is of (cached on the plan): the one its region lies in, else the one under the centre of its window, taken back to
    longitude and latitude (the middle of its box is another place on a map centred on 150 degrees east). A country's own middle can be water:
    Hudson Bay is Canada's. None when the plan has no window, for a region of several countries whose middle is sea, and for a map of the
    world or an ocean (wider than WORLD_SPAN_DEG)."""
    cache = getattr(plan, "__dict__", {})
    lands = list(getattr(getattr(plan, "region", None), "countries", None) or [])
    if "_country" not in cache and len(lands) == 1:
        cache["_country"] = lands[0]
    if "_country" not in cache:
        try:
            import map_plan as mp
            x0, y0, x1, y1 = plan.extent
            lon, lat = gk.transformer(plan.crs, "EPSG:4326").transform((x0 + x1) / 2, (y0 + y1) / 2)
            if mp.ground_window(plan).span >= WORLD_SPAN_DEG or not (math.isfinite(lon) and math.isfinite(lat)):
                cache["_country"] = None
            else:
                cache["_country"] = country_at(lon, lat)
        except Exception:  # noqa: BLE001 - a chart without a map window
            cache["_country"] = None
    return cache.get("_country")


ENGLISH_READERS = ("US", "GB", "IE", "CA", "AU", "NZ", "ZA", "IN", "SG", "HK", "NG", "KE", "GH", "UG", "TZ", "ZM", "ZW", "BW", "NA", "JM", "TT", "BB", "BS", "MT", "PH", "PK",
                   "GI", "IM", "JE", "GG", "BM", "FJ", "PG", "MU", "SC", "LK", "GY", "BZ")


def plan_locale(plan) -> str:
    """locale: auto (the country under the centre where English is read there, else en-US), en-US, en-GB or iso; the brand pack may set a default (`locale:` in its PACK.json).
    A plan with no window (a chart) keeps en-US, the form every stamp had before 1.5.0."""
    spec = getattr(plan, "spec", None) or {}
    pack = (getattr(plan, "pack", None) or {}).get("pack") or {}
    asked = str(spec.get("locale") or pack.get("locale") or "auto").strip()
    if asked in LOCALES:
        return asked
    # 5.29.0 (first pass 26-45): the date is written for the map's reader. A country that reads English has its own form; a map of any other took
    # that country's, so a map's date changed its form when its frame moved from open sea to Italy
    iso = plan_country(plan)
    return locale_for(iso) if iso in ENGLISH_READERS else "en-US"


def plan_date_text(plan, d: dt.date) -> str:
    return date_text(d, plan_locale(plan))


def locale_finding(plan, sb_info: dict | None = None) -> list[dict]:
    """MAP-LOC-001 (INFO): the locale and units chosen, and why; MAP-LOC-002 (WARN): the window crosses countries with other units."""
    iso = plan_country(plan)
    loc = plan_locale(plan)
    spec = getattr(plan, "spec", None) or {}
    why_loc = (f"locale {loc}: asked" if str(spec.get("locale") or "auto") != "auto"
               else f"locale {loc}: {'the map is of ' + ((country(iso) or {}).get('name') or iso) if iso in ENGLISH_READERS else 'the form of the brand; set locale to choose'}")
    out = [{"id": "MAP-LOC-001", "severity": "INFO", "message": why_loc + (f"; units {sb_info['units']}: {sb_info['units_reason']}"
                                                                           if sb_info and sb_info.get("units_reason") else ""),
            "detail": {"country": iso, "locale": loc, "units": (sb_info or {}).get("units")}}]
    mixed = (sb_info or {}).get("units_mixed") or []
    if (sb_info or {}).get("bar_hidden"):
        mixed = []                                    # 5.21.4 (run day 7, item 20): no scale bar, no units to disagree about
    if mixed:
        named = [(country(c) or {}).get("name") or c for c in mixed]       # 1.13.0: Canada, not CA (which reads as California)
        if len(named) > 4:                            # 5.21.4: a world map listed every country on Earth
            named = named[:3] + [f"{len(named) - 3} more countries"]
        out.append({"id": "MAP-LOC-002", "severity": "WARN",
                    "message": (f"the window also covers {', '.join(named)}, which use{'s' if len(mixed) == 1 else ''} other distance units; the scale bar "
                                f"is in {sb_info['units']}, the units of the country under the centre (set elements.scale_bar.units to choose)"),
                    "detail": {"other_countries": mixed}})
    return out


def countries_in(bbox, n: int = 5) -> list[str]:
    """The countries a WGS84 window covers, read on an n x n grid and the centre (sea points skipped), the centre's country first."""
    x0, y0, x1, y1 = (float(v) for v in bbox)
    pts = [((x0 + x1) / 2, (y0 + y1) / 2)] + [(x0 + (x1 - x0) * i / (n - 1), y0 + (y1 - y0) * j / (n - 1)) for i in range(n) for j in range(n)]
    out: list[str] = []
    for lo, la in pts:
        c = country_at(round(lo, 4), round(la, 4))
        if c and c not in out:
            out.append(c)
    return out


def land_share(iso: str, bbox) -> float:
    """How much of the land in a WGS84 window is one country's (0 to 1; 1.0 where the coarse outlines hold no land at all)."""
    import shapely
    g, tree = _admin0()
    box = shapely.box(*(float(v) for v in bbox))
    at = tree.query(box, predicate="intersects")
    part = shapely.area(shapely.intersection(g.geometry.values[at], box))
    own = (g["ISO_A2_EH"].astype(str).str.upper() == str(iso).upper()).to_numpy()[at]
    return float(part[own].sum() / part.sum()) if part.sum() > 0 else 1.0


def national_crs(iso: str | None, purpose: str, lon: float) -> dict | None:
    """The country's preset for a purpose: {crs, name, equal_area}. thematic takes `thematic` when the country has one, else its grid."""
    if not iso:
        return None
    e = (crs_table().get("countries") or {}).get(str(iso).upper())
    if not e:
        return None
    if purpose == "thematic" and e.get("thematic"):
        return {"crs": e["thematic"], "name": "ETRS89-extended / LAEA Europe" if e["thematic"] == "EPSG:3035" else e["thematic"], "equal_area": True}
    if e.get("utm"):
        zone = int((float(lon) + 180) // 6) + 1
        code = e["utm"].get(zone) or e["utm"].get(str(zone))
        if not code:
            return None
        return {"crs": code, "name": f"{e.get('name', 'UTM')} zone {zone}", "equal_area": False}
    return {"crs": e["crs"], "name": e.get("name", e["crs"]), "equal_area": bool(e.get("equal_area"))}
