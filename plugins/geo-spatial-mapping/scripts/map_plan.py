#!/usr/bin/env python3
"""Prepare a map: read the MapSpec, load and check every layer, choose the display CRS and extent, classify, and pick colors.

The result (a `Plan`) holds everything the renderer needs, so rendering is pure drawing: no data is read, no choice is made,
no color is computed there. Findings from the spec, data and CRS lints are collected here; a BLOCK stops the build.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import brandlib as bl  # noqa: E402
import crs_engine as ce  # noqa: E402
import data_lint as dl  # noqa: E402
import fetch_record  # noqa: E402
import geo_io  # noqa: E402
import gmap_common as gc  # noqa: E402
import layout as lo  # noqa: E402
import legend as lg  # noqa: E402
import map_look  # noqa: E402
import mapspec_lint as ml  # noqa: E402
import policy as _policy  # noqa: E402
import geom as gk
from display import apart, casing, class_colours, edges, layer_style, order, roads as street_groups  # noqa: E402
from display import frame as framing, names  # noqa: E402
from display import key as mapkey  # noqa: E402
from display import shared as shared_classes  # noqa: E402
import limits  # noqa: E402


def _pdef(key: str, fallback):
    """5.24.0 (spec one-contract W4; audits PS-09, PS-12): a default this module draws with, read from data/policy.yaml (policy.default_of)
    in place of a literal here that only happened to equal it. `fallback` is for a checkout with no policy file; a test holds it equal."""
    try:
        v = _policy.default_of(key)
    except Exception:  # noqa: BLE001 - no policy file here: the fallback
        v = None
    return fallback if v is None else v


def default_template() -> str:
    """The sheet of a map that names none."""
    return str(_pdef("template", "letter-landscape"))


PRESET_BBOX = {          # WGS84 lon/lat boxes for extent.preset
    "conus": (-125.0, 24.3, -66.7, 49.6), "us": (-171.0, 15.5, -65.0, 71.6), "us_states": (-171.0, 15.5, -65.0, 71.6),
    "alaska": (-170.0, 51.0, -129.0, 71.6), "hawaii": (-160.6, 18.8, -154.7, 22.4), "world": (-180.0, -58.0, 180.0, 84.0),
    "north_america": (-170.0, 7.0, -50.0, 72.0), "europe": (-25.0, 34.0, 45.0, 72.0),
}
BASEMAP_REFS = {"countries": "ref.boundary.world.country.ne110", "states": "ref.boundary.us.state.cb20m", "states5m": "ref.boundary.us.state.cb5m",
                "lakes": "ref.context.world.lakes.ne110", "admin1": "ref.boundary.world.state.ne50",
                "ocean": "ref.context.world.ocean.ne10", "lakes10": "ref.context.world.lakes.ne10",
                "admin1_loc": "ref.boundary.world.state.ne10-locator",      # 1.5.0: the admin-1 locator anywhere (R3-LOC)
                "countries_50": "ref.boundary.world.country.ne50", "countries_10": "ref.boundary.world.country.ne10",   # 3.7.0 (C6)
                "lakes50": "ref.context.world.lakes.ne50", "rivers50": "ref.context.world.rivers.ne50"}                # 5.2.0: the 1:50m ground tier
NE10, NE110 = "Natural Earth 1:10m", "Natural Earth 1:110m"   # ground resolutions (MAP-CART-024: land and water always share one)
NE50 = "Natural Earth 1:50m"
MID_GROUND_MAX_DENOMINATOR = 80_000_000   # from 1:10M to 1:80M the ground is the 50m countries and lakes; smaller scales keep the 110m, which is angular in print above it
FINE_GROUND_MAX_DENOMINATOR = 10_000_000  # finer than this the ground is the 10m ocean cut from the window, not the 110m countries (0.3.0)
CONTEXT_REFS = {"urban": "ref.context.world.urban.ne10", "lakes": "ref.context.world.lakes.ne10", "rivers": "ref.context.world.rivers.ne10",
                "roads": "ref.infrastructure.na.road.ne10"}                                  # the bundled context pack (M10, P0-2)
TIGER_ROADS = {"tiger": "ref.infrastructure.us.road.tiger-primary", "tiger-prisec": "ref.infrastructure.us.road.tiger-prisec"}   # 0.25.0: context.roads
TIGER_ROAD_TYPES = {"S1100": "Major Highway", "S1200": "Secondary Highway"}         # MTFCC: primary, secondary; the rest of a file are local roads
NAMES_REFS = {"places": "ref.gazetteer.world.place.ne10", "lakes": "ref.context.world.lakes.ne10", "rivers": "ref.context.world.rivers.ne10",
              "admin1": "ref.boundary.world.state.ne50", "states": "ref.boundary.us.state.cb20m",
              "admin1_world": "ref.boundary.world.state.ne10-locator"}  # toponymy (M10, P0-1); 3.0.0 (G-07): admin-1 names worldwide
# 5.15.0 (R4): the library entries the map draws by itself, and what draws each: the ground (water and land at the map's resolution), the
# context pack, the names. A need served by one of these adds no layer (Natural Earth's ocean composed as a points layer, the places too).
MAP_OWN_REFS = {**{v: "names" for v in NAMES_REFS.values()}, **{v: "context" for v in CONTEXT_REFS.values()}, **{v: "ground" for v in BASEMAP_REFS.values()},
                "ref.context.world.ocean.ne50": "ground"}
CONTEXT_PRESET_OF = {"ref.context.world.urban.ne10": "urban", "ref.context.world.rivers.ne10": "water", "ref.context.world.lakes.ne10": "water",
                     "ref.infrastructure.na.road.ne10": "roads"}
DATA_ROLES = ("choropleth", "points", "lines", "polygons", "proportional", "heat", "hexbin", "grid", "raster", "charts")     # 5.23.0: charts
AREA_ROLES = ("choropleth", "hexbin", "grid")       # a classed fill over areas: equal-area display, water-only context, background-coloured outlines
AGG_ROLES = ("hexbin", "heat", "grid")              # the layer's points are aggregated into cells before anything else looks at them (M11)


RASTER_ROLES = ("raster", "hillshade", "contour")   # read from a raster for the map's window after the extent is known (map_raster, M12)
CONTEXT_PRESETS = {"none": (), "roads": ("roads",), "urban": ("urban",), "water": ("lakes", "rivers"), "full": ("urban", "lakes", "rivers", "roads"),
                   "terrain": ()}                  # terrain: relief only (map_raster.terrain_wanted); full also brings relief on regional to local sheets
ROADS_MAX_DENOMINATOR = 5_000_000       # roads are drawn only on maps larger than 1:5,000,000; smaller than that they are a grey smear
GROUND_PAD_DEG = 25.0                    # the bundled land and water are cut this far round the frame before they are projected
FINE_GROUND_PAD_DEG = 8.0               # and the 1:10m ocean, whose vertices are many
CONTEXT_WINDOW_PAD_DEG = 3.0            # context layers are cut this far around the map before reprojection (the map's own window plus a margin)
NE_ZOOM0_DENOMINATOR = 591_657_550.0    # 1:591,657,550 is Web Mercator zoom 0 at the equator; Natural Earth's min_zoom is in that numbering

# ---------------------------------------------------------------------------------------------------------------- scale tiers
# What a map's scale can carry, by its denominator (the map is 1:denominator). Each row: up to this denominator (exclusive), the tier
# name, the largest Natural Earth scalerank a place may have (None: every place, subject to names.min_pop), the largest scalerank for a
# water name, and the context pack's ranks for urban areas, lakes, rivers and roads (None: all, -1: the kind is left out).
# Natural Earth's scaleranks are monotonic with its min_zoom, so a rank threshold is a zoom threshold; the paper reader sits closer than
# a screen reader, so each tier takes about one zoom more than the web page would at the same scale.
SCALE_TIERS = (
    #  up to           tier           places  water  urban  lakes  rivers  roads
    (500_000,         "local",        None,   None,  None,  None,  None,   None),
    (2_000_000,       "metro",        None,   9,     None,  8,     8,      7),
    (5_000_000,       "regional",     7,      7,     6,     7,     7,      5),
    (10_000_000,      "regional",     6,      6,     5,     6,     6,      -1),
    (50_000_000,      "continental",  4,      4,     3,     4,     4,      -1),
    (float("inf"),    "world",        2,      2,     -1,    2,     2,      -1),
)


def scale_tier(denominator: float) -> dict:
    """The row of SCALE_TIERS for a scale denominator, as a dict: {tier, places, water, urban, lakes, rivers, roads, denominator}."""
    den = float(denominator or 0) or NE_ZOOM0_DENOMINATOR
    for upto, tier, places, water, urban, lakes, rivers, roads in SCALE_TIERS:
        if den < upto:
            return {"tier": tier, "places": places, "water": water, "urban": urban, "lakes": lakes, "rivers": rivers, "roads": roads, "denominator": den}
    raise AssertionError("SCALE_TIERS ends with infinity")


def zoom_for_denominator(denominator: float) -> float:
    """The Web Mercator zoom (equator) whose tiles are at this scale, so a print scale can be read against Natural Earth's min_zoom."""
    import math
    den = max(float(denominator or 0), 1.0)
    return math.log2(NE_ZOOM0_DENOMINATOR / den)


def denominator_for_zoom(zoom: float, lat: float = 0.0) -> float:
    """The scale denominator of a 96 dpi screen at a Web Mercator zoom and latitude (the web page's equivalent of the print scale)."""
    import math
    return NE_ZOOM0_DENOMINATOR * math.cos(math.radians(gk.clamp_lat(lat, 85.0))) / (2 ** float(zoom))


def names_config(spec: dict) -> dict:
    """The `names` block with its defaults, `elements.names.on` honoured as the toggle (every element is individually toggleable)."""
    n = dict(spec.get("names") or {})
    el = ((spec.get("elements") or {}).get("names") or {})
    on = n.get("on", _pdef("names.on", True))
    if "on" in el:
        on = el["on"]
    # 5.22.0 (run day 5, item 14): names.script: local draws the bundled names (places, admin units, the locator's country) in the place's
    # own script, as names.language: local does (SHIZUOKA PREFECTURE and JAPAN stayed English capitals beside Japanese labels)
    script = str(n.get("script") or "auto").lower()
    script = script if script in ("latin", "local") else "auto"
    language = str(n.get("language") or ("local" if script == "local" else "auto"))
    return {"on": on is not False, "places": str(n.get("places") or "auto"), "water": n.get("water", True) is not False,
            "admin": n.get("admin", True) is not False, "countries": n.get("countries", True) is not False, "max": n.get("max"), "min_pop": int(n.get("min_pop") or 0),
            "exclude": {str(x).strip().lower() for x in (n.get("exclude") or [])},
            "language": language, "second_line": str(n.get("second_line") or "none"),
            "script": script,     # 5.15.0 (R9); 5.22.0: local
            # 2.6.0 (V-06): one ink for every name over data (dark on a page-colour halo, the halo wider over dark classes); adaptive is 2.5's
            "ink": str(n.get("ink") or "uniform") if str(n.get("ink") or "uniform") in ("uniform", "adaptive") else "uniform",
            # 3.0.0 (G-08): places the message names are labelled at any scale tier
            "message_places": n.get("message_places", True) is not False,
            # 5.5.0 (Q-02): names kept near a line or point subject, and the seas and land shapes when the subject is at sea
            "near_subject": n.get("near_subject", True) is not False, "near_subject_mm": n.get("near_subject_mm"),
            "marine": n.get("marine", "auto"),
            # 5.25.11 (run 17, item 49 issue z): auto names only the places inside a grid map's data area; frame names the whole frame
            "within": str(n.get("within") or "auto").lower() if str(n.get("within") or "auto").lower() in ("auto", "frame") else "auto"}


PLACE_NAMES = "assets/basemaps/ne_10m_place_names.parquet"     # 1.5.0: the 26 other-language names of the 10m places, by ne_id
LATIN_GREEK_CYRILLIC = {"Latn", "Grek", "Cyrl"}


def place_names_table():
    """The other-language names of the bundled places (name_ar ... name_zht), or None when the file is not in this edition."""
    p = gc.plugin_root() / PLACE_NAMES
    if not p.is_file():
        return None
    import pandas as pd
    return pd.read_parquet(p)


def upper_name(text: str) -> str:
    """A name in capitals as its script writes them: Greek capitals carry no accent (ΑΤΤΙΚΗ, not ΑΤΤΙΚΉ)."""
    import unicodedata
    u = str(text).upper()
    if any("\u0370" <= ch <= "\u03ff" or "\u1f00" <= ch <= "\u1fff" for ch in u):
        u = unicodedata.normalize("NFC", "".join(ch for ch in unicodedata.normalize("NFD", u) if unicodedata.combining(ch) == 0 or ch == "\u0308"))
    return u


_ADMIN1_LOCAL: dict | None = None


def admin1_local_names() -> dict:
    """ISO 3166-2 code -> the admin-1 unit's name in its own country's language, where the bundled table gives another (5.20.0)."""
    global _ADMIN1_LOCAL
    if _ADMIN1_LOCAL is None:
        p = gc.plugin_root() / "data" / "admin1-local-names.yaml"
        try:
            _ADMIN1_LOCAL = {str(k): str(v) for k, v in ((gc.load_yaml(p) or {}).get("names") or {}).items()}
        except OSError:
            _ADMIN1_LOCAL = {}
    return _ADMIN1_LOCAL


def admin_unit_name(row, cfg: dict, col: str = "name") -> str:
    """1.12.0: the name of a first-level unit (a state, a region) by `names.language`, as the place names are chosen: `en` the English name
    (Attica); a language code that language's name; `auto` the unit's own name in the country's language where that is written in Greek or
    Cyrillic (Αττική), the local spelling where it is Latin, English otherwise; `local` the country's language always. A name this plugin
    has no font or shaper for, or a table without the language columns (the US states), gives the table's own name."""
    import geo_locale as gl
    import script_text as st

    def val(k):
        v = row.get(k) if hasattr(row, "get") else None
        return str(v) if isinstance(v, str) and v.strip() and v.strip().lower() not in ("nan", "none") else None

    own = val(col) or ""
    lang_cfg = str((cfg or {}).get("language") or "auto")
    en = val("name_en") or own
    if lang_cfg == "en":
        return en
    iso = val("iso_a2")
    clang = (gl.country(iso) or {}).get("lang") if iso else None
    want = clang if lang_cfg in ("auto", "local") else lang_cfg.lower().split("-")[0]
    local = val(f"name_{want}") if want else None
    script = st.LANG_SCRIPT.get(want or "", "Latn")
    if lang_cfg in ("auto", "local") and script == "Latn":
        # 5.20.0 (run day 2, item 4): the unit's name in its own country's language where Natural Earth gives another (Italy's Valle
        # d'Aosta was drawn AOSTE, the French form) or misspells it (data/admin1-local-names.yaml)
        fixed = admin1_local_names().get(val("iso_3166_2") or "")
        return fixed or val("name_local") or own or en         # the unit's own spelling (Vilniaus, Bayern)
    if not local and want in ("sr", "bg", "mk") and lang_cfg in ("auto", "local"):
        return val("name_local") or own or en          # 5.24.3: no Cyrillic admin-1 names in the table: the unit's own spelling, as before
    if not local:
        return en if lang_cfg not in ("auto", "local") or script != "Latn" else own
    if lang_cfg == "auto" and script not in LATIN_GREEK_CYRILLIC:
        return en
    if lang_cfg == "auto" and not own_script_here(iso, cfg):
        return en
    st.use_lang(want)
    _k, miss = st.plan_for(local)
    return en if miss else local


_COUNTRY_LOCAL: dict | None = None


COMMON_COUNTRIES = {"GB": "United Kingdom", "KR": "South Korea", "KP": "North Korea", "CD": "DR Congo", "RU": "Russia", "SY": "Syria", "LA": "Laos", "VN": "Vietnam", "BN": "Brunei", "XK": "Kosovo"}


def common_country(iso, name: str) -> str:
    """5.29.0: a country's name as a map writes it, not as the standard's list files it ("Bolivia, Plurinational State of" is Bolivia)."""
    return COMMON_COUNTRIES.get(str(iso or "").upper()) or re.sub(r"\s*\(.*?\)", "", str(name).split(",")[0]).strip()


def country_name(iso, cfg: dict | None = None) -> str:
    """5.22.0 (run day 5, item 14): a country's name as the names config asks: its own name in its own script under names.script: local
    (or names.language: local) when this plugin can draw that script (data/country-local-names.yaml), the English name otherwise."""
    import geo_locale as gl
    en = common_country(iso, str((gl.country(iso) or {}).get("name") or iso or ""))
    if str((cfg or {}).get("language") or "auto") != "local":
        return en
    global _COUNTRY_LOCAL
    if _COUNTRY_LOCAL is None:
        try:
            _COUNTRY_LOCAL = {str(k).upper(): str(v) for k, v in ((gc.load_yaml(gc.plugin_root() / "data" / "country-local-names.yaml") or {}).get("names") or {}).items()}
        except OSError:
            _COUNTRY_LOCAL = {}
    local = _COUNTRY_LOCAL.get(str(iso or "").upper())
    if not local:
        return en
    import script_text as st
    st.use_lang((gl.country(iso) or {}).get("lang"))
    try:
        _k, miss = st.plan_for(local)
    finally:
        st.use_lang(None)
    return en if miss else local


def own_script_here(iso, cfg) -> bool:
    """5.22.0 (run day 4, item 12; run day 8, items 23, 24): under names.language auto a Greek or Cyrillic name is drawn in its own script
    only on a map of its own country (the country under the frame's centre, `_home` in the names config). A world or continental map has
    no one country, so Moscow is Moscow there, not МОСКВА among English names. A caller that sets no `_home` keeps the earlier rule."""
    if not isinstance(cfg, dict) or "_home" not in cfg:
        return True
    home = cfg.get("_home")
    return bool(home) and str(iso or "").upper() == str(home).upper()


def is_latin(s) -> bool:
    """5.15.0 (R9): True when every letter of `s` is in the Latin script (accents included); digits and punctuation do not count."""
    import unicodedata as ud
    return all(not ch.isalpha() or "LATIN" in ud.name(ch, "") for ch in str(s))


_PLACE_LOCAL: dict | None = None
PLACE_LANG_EXTRA = {"XK": "sq", "CZ": "cs", "DK": "da", "LV": "lv"}      # languages data/countries.yaml does not hold: Kosovo (5.24.3); Czech, Danish and
# Latvian (5.29.0, first pass 50-42: Prague and Copenhagen stood beside Warszawa and Wien on one map)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def place_local_names() -> dict:
    """ne_id -> {lang: name}: the bundled places' own-language names that Natural Earth's name columns lack (data/place-local-names.yaml)."""
    global _PLACE_LOCAL
    if _PLACE_LOCAL is None:
        try:
            _PLACE_LOCAL = {int(k): {str(a): str(b) for a, b in (v or {}).items()}
                            for k, v in ((gc.load_yaml(gc.plugin_root() / "data" / "place-local-names.yaml") or {}).get("names") or {}).items()}
        except OSError:
            _PLACE_LOCAL = {}
    return _PLACE_LOCAL


def _plain(t) -> str:
    import unicodedata as ud
    return "".join(c for c in ud.normalize("NFKD", str(t)) if not ud.combining(c))


def choose_place_names(g, cfg: dict) -> tuple[list[str], list[str | None], set]:
    """1.5.0 (R3-SCRIPT): (the name to draw, the second line or None, the scripts left out) for each place row, by `names.language`:
    auto: the local name where the place's country writes in Latin, Greek or Cyrillic (Athína is Αθήνα, Munich is München), English otherwise;
    local: the local name always; en: English; a language code: that language's name. A name in a script with no font or shaper here falls back
    to English (MAP-LOC-003). `names.second_line: local | en` adds the other form under it."""
    import geo_locale as gl
    import script_text as st
    lang_cfg = cfg.get("language", "auto")
    second = cfg.get("second_line", "none")
    names = list(g["name"].astype(str))
    if lang_cfg in ("en",) and second == "none":
        return names, [None] * len(names), set()
    tbl = place_names_table()
    if tbl is None or "ne_id" not in g.columns:
        return names, [None] * len(names), set()
    m = g[["ne_id"]].merge(tbl, on="ne_id", how="left")
    extra = place_local_names()
    ne_ids = list(g["ne_id"])
    isos = list(g["iso_a2"].astype(str)) if "iso_a2" in g.columns else [""] * len(g)
    # 5.24.3 (run day 12, i036.37): Kosovo's places carry iso_a2 -99 in Natural Earth; their own languages are Albanian and Serbian
    isos = ["XK" if x == "-99" and str(g["adm0name"].iloc[i] if "adm0name" in g.columns else "").startswith("Kosovo") else x for i, x in enumerate(isos)]
    out, alt, left = [], [], set()
    from display import disputed
    hold = {a["held_by"] for a in disputed.areas()}
    ask = [i for i, x in enumerate(isos) if x in hold] if hasattr(g, "geometry") and g.crs is not None else []
    spots = gk.degrees(g.geometry.iloc[ask]) if ask else []
    neither = {i for i, p in zip(ask, spots) if p is not None and not p.is_empty and disputed.held(p.x, p.y, isos[i])}
    for i, en in enumerate(names):
        en_name = m["name_en"].iloc[i] if "name_en" in m.columns and isinstance(m["name_en"].iloc[i], str) else en
        clang = (gl.country(isos[i]) or {}).get("lang") or PLACE_LANG_EXTRA.get(isos[i])
        want = clang if lang_cfg in ("auto", "local") else (None if lang_cfg == "en" else lang_cfg.lower().replace("-hant", "t").replace("-tw", "t").split("-")[0])
        local = m[f"name_{want}"].iloc[i] if want and f"name_{want}" in m.columns and isinstance(m[f"name_{want}"].iloc[i], str) else None
        if local is None and want:                 # 5.24.3 (run day 12, i036.37): data/place-local-names.yaml where the table has no column
            local = (extra.get(_int(ne_ids[i])) or {}).get(want)
        script = st.LANG_SCRIPT.get(want or "", "Latn")
        if local is None and want and script == "Latn" and lang_cfg in ("auto", "local") and en != en_name:
            local = en                             # the bundled name is the place's own Latin spelling (Sarandë, not Saranda)
        if i in neither:                               # 5.29.0 (first pass 36-50): ground two states claim is named in neither's own words
            first, other, local = en_name, None, None
        elif lang_cfg == "en" or not local:
            first, other = en_name, local
        elif lang_cfg == "auto" and script not in LATIN_GREEK_CYRILLIC:
            first, other = en_name, local
        elif lang_cfg == "auto" and script != "Latn" and not own_script_here(isos[i], cfg):
            first, other = en_name, local          # 5.22.0: Cyrillic and Greek on their own country's map only
        else:
            first, other = local, en_name
        # 5.29.0 (first pass 41-23, 55-70): where the English name is the local one without its marks, the marks stay: Montréal beside QUÉBEC
        first = next((x for x in (other, en) if x and _plain(first) == first != x and _plain(x) == first and is_latin(x)), first)
        if cfg.get("script") == "latin" and not is_latin(first) and is_latin(en_name):     # 5.15.0 (R9): one script on the map
            first, other = en_name, (local if local != en_name else None)
        st.use_lang(want)
        k, miss = st.plan_for(first)
        if miss:
            left |= set(miss)
            first, other = en_name, None
        if other is not None and other != first and second in ("local", "en"):
            k2, miss2 = st.plan_for(other)
            if miss2:
                left |= set(miss2)
                other = None
        st.use_lang(None)
        out.append(first)
        alt.append(other if second in ("local", "en") and other and other != first else None)
    return out, alt, left


def name_excluded(name, patterns) -> bool:
    """`names.exclude` (0.23.0): a whole name, or a pattern with * and ? (`Fort *`, `* Air Force Base`), matched without regard to case."""
    import fnmatch
    n = str(name).strip().lower()
    return any(fnmatch.fnmatchcase(n, p) if any(c in p for c in "*?[") else n == p for p in patterns)


def context_config(spec: dict) -> dict:
    """The `context` block with its defaults, `elements.context.on` honoured as the toggle."""
    c = dict(spec.get("context") or {})
    el = ((spec.get("elements") or {}).get("context") or {})
    on = c.get("on", _pdef("context.on", True))
    if "on" in el:
        on = el["on"]
    return {"on": on is not False, "preset": str(c.get("preset") or "auto"), "roads": c.get("roads"), "urban": c.get("urban"), "water": c.get("water"),
            "opacity": float(c.get("opacity", 1.0)), "terrain": c.get("terrain")}


def _context_roads_tiger(plan, cfg: dict):
    """0.25.0 (TODO M10): the Census TIGER roads for `context.roads: tiger | tiger-prisec`, read from the library cache, with a `type` column in
    the Natural Earth words (S1100 primary as Major Highway, S1200 secondary as Secondary Highway) and `scalerank` 0, so the drawing below is the
    same. (None, None) when the file is not cached: the Natural Earth roads are drawn and the notes say how to fetch the TIGER file."""
    rid = TIGER_ROADS[cfg["roads"]]
    try:
        gdf, e = load_ref_layer(rid)
    except PlanError as ex:
        plan.notes.append(f"context pack: TIGER roads not drawn ({str(ex)[:160]}); the Natural Earth roads stand in")
        return None, None
    col = next((c for c in ("MTFCC", "mtfcc") if c in gdf.columns), None)
    if col is None:
        plan.notes.append(f"context pack: {rid} has no MTFCC column; the Natural Earth roads stand in")
        return None, None
    g = gdf[gdf[col].isin(list(TIGER_ROAD_TYPES))].copy()
    g["type"] = g[col].map(TIGER_ROAD_TYPES)
    g["scalerank"] = 0
    plan.notes.append(f"context pack: roads from {rid} ({len(g):,} primary and secondary road lines in the file)")
    return g, e


OUTSIDE_REGION_MIN = 0.02     # 5.25.12: a choropleth with more than this share of its areas outside the map's region loses them


def _land_water_cols(gdf) -> tuple[str, str] | None:
    """The Census files' own land and water areas (ALAND, AWATER; ALAND20 and AWATER20 in the 2020 files), or None."""
    la = next((c for c in gdf.columns if re.fullmatch(r"ALAND\d*", str(c))), None)
    wa = next((c for c in gdf.columns if re.fullmatch(r"AWATER\d*", str(c))), None)
    return (la, wa) if la and wa else None


def _drop_water_units(plan, l) -> None:
    """5.25.16 (run 23, item 67): the Census files hold units of open water ("County subdivisions not defined", no land at all); nobody lives
    there and no table has them, so a towns map shaded the sea off Cape Cod as "No data". A choropleth leaves them out."""
    cols = _land_water_cols(l.gdf) if l.gdf is not None else None
    if not cols:
        return
    dry = l.gdf[cols[0]].to_numpy(dtype="float64", na_value=np.nan) == 0
    if dry.any() and not dry.all():
        l.gdf = l.gdf[~dry].reset_index(drop=True)
        l.notes.append(f"layer '{l.id}': {int(dry.sum())} unit(s) with no land (open water) left out")


LEGAL_WATER_SHARE = 0.15      # 5.25.16: a unit with more water than this in its legal area is cut to the land


def clip_units_to_land(plan) -> None:
    """5.25.16 (run 23, item 67): the TIGER files give a town its legal area, which runs miles out to sea: the island town of Gosnold was a
    dark slab ten times its land. Units of a choropleth that carry their water area, and whose shape holds it, are cut to the land the map
    draws. The cartographic files (cb) end at the coast already and are left as they are."""
    land = next((b["gdf"] for b in plan.basemap or [] if b.get("kind") == "land" and b.get("gdf") is not None and len(b["gdf"])), None)
    if land is None:
        return
    import shapely
    for l in plan.layers:
        cols = _land_water_cols(l.gdf) if l.role == "choropleth" and l.kind == "polygon" and l.gdf is not None and len(l.gdf) else None
        if not cols:
            continue
        la, wa = (l.gdf[c].to_numpy(dtype="float64", na_value=np.nan) for c in cols)
        shape = gk.areas_km2(l.gdf) * 1e6
        with np.errstate(divide="ignore", invalid="ignore"):
            wet = (wa / (la + wa) > LEGAL_WATER_SHARE) & (shape > la + 0.5 * wa)
        if not wet.any():
            continue
        ground = shapely.make_valid(shapely.union_all(gk.project(land, l.gdf.crs).geometry.values))
        geom = l.gdf.geometry.values.copy()
        cut = shapely.make_valid(shapely.intersection(shapely.make_valid(np.asarray(geom[wet])), ground))
        parts = [shapely.union_all([p for p in shapely.get_parts(g) if p.geom_type in ("Polygon", "MultiPolygon")]) for g in cut]
        new = np.asarray(geom, dtype=object)
        n = 0
        for i, g in zip(np.flatnonzero(wet), parts):
            if g is not None and not g.is_empty:              # an islet the drawn land does not hold keeps its legal area
                new[i], n = g, n + 1
        l.gdf = l.gdf.set_geometry(type(l.gdf.geometry)(new, index=l.gdf.index, crs=l.gdf.crs))
        l.notes.append(f"layer '{l.id}': {n} unit(s) whose legal area runs over water are drawn on their land only")


INNER_EDGE_DEG = 0.012        # 5.25.16: how far inside the region a boundary line stops, so the coast and the region's own border are not drawn twice


def _outer_edges(g, region, inner) -> list:
    """Each boundary line inside the region, and where its area reaches the region's own edge (the state line, the coast) that edge, tidied of its
    inlets and islets: with the shared borders alone an area was open on that side and Boston had no outline."""
    import shapely
    out = []
    for line in g.geometry.values:
        cut = shapely.intersection(line, inner)
        area = [p for p in shapely.get_parts(shapely.polygonize([line])) if p.area > 0] if shapely.get_dimensions(line) == 1 else []
        if area and not cut.is_empty:
            held = shapely.intersection(shapely.union_all(area), region)
            edge = shapely.boundary(gk.tidy_area([held], shapely.length(shapely.box(*region.bounds)) / 4 * EDGE_TIDY_SHARE))
            cut = shapely.union_all([cut, shapely.difference(edge, inner)])
        out.append(cut)
    return out


EDGE_TIDY_SHARE = limits.get("boundary_edge_tidy_share")


def _boundaries_in_region(plan, l) -> None:
    """5.25.16 (run 23, item 67): metro areas outlined on a map of one state were drawn over its neighbours and along every shore, heavier than
    the data. Boundary outlines beside a choropleth are kept inside the map's region (`keep_outside: true` on the layer keeps them all)."""
    reg = getattr(getattr(plan, "region", None), "geometry", None)
    if reg is None or l.spec.get("keep_outside") is True or not any(x.role == "choropleth" for x in plan.layers):
        return
    inner = gk.on_sheet(reg.buffer(-INNER_EDGE_DEG), l.gdf.crs)
    if inner.is_empty:
        return
    g = l.gdf.copy()
    l.names_keep_off = g.geometry.intersection(inner)       # not the edge along the state line and the coast: Framingham, Quincy and Lynn had no free place left
    own = _outer_edges(g, gk.on_sheet(reg, l.gdf.crs), inner)
    g[g.geometry.name] = own
    g = g[~g.geometry.is_empty & g.geometry.notna()]
    if len(g):
        l.gdf = g.reset_index(drop=True)
        l.notes.append(f"layer '{l.id}': boundary lines kept inside {getattr(plan.region, 'name', 'the region')} (layers[].keep_outside: true keeps them all)")


def _mostly_in_region(g4, region, check) -> np.ndarray:
    """5.25.16 (run 23, item 67): Boston, Hull and the island towns were left out of a Massachusetts map: a town's legal area runs out to sea,
    so its inner point can fall in the harbour, outside the state's land. An area whose land lies in the region is the region's: the part of it
    inside is half its land or more (the ALAND the Census files carry), or a third of the whole where no land area is given."""
    out = np.zeros(len(g4), dtype=bool)
    idx = np.flatnonzero(check)
    if not len(idx):
        return out
    part = g4.iloc[idx]
    if not part.geometry.intersects(region).any():
        return out
    cut = part.geometry.intersection(region)
    got = gk.areas_km2(cut) * 1e6
    col = next((c for c in part.columns if re.fullmatch(r"ALAND\d*", str(c))), None)
    if col is not None:
        whole, need = part[col].to_numpy(dtype="float64", na_value=np.nan), 0.5
    else:
        whole, need = gk.areas_km2(part) * 1e6, 1 / 3
    with np.errstate(divide="ignore", invalid="ignore"):
        out[idx] = np.where(whole > 0, got / whole >= need, False)
    return out


def _drop_outside_region(plan, l) -> None:
    """5.25.12 (run 19, issue 56-9): a county's tract map drew the tracts of the neighbouring counties past the county's edge, classed with
    the rest and with no outline to say where the county ends. A choropleth's areas whose inner point lies outside the map's region are left
    out (`keep_outside: true` on the layer keeps them), with a note."""
    reg = getattr(plan, "region", None)
    if reg is None or getattr(reg, "geometry", None) is None or l.gdf is None or len(l.gdf) < 10:
        return
    if (plan.spec.get("extent") or {}).get("bbox"):
        return                                             # 5.25.17 (run 24, item 71): a box the person asked for says what the map holds. Ronne,
                                                           # Filchner and Amery float past the region's own edge, and the page lost 15 of 29 ice shelves
    try:
        import geopandas as _gpd
        g4 = gk.lonlat(l.gdf)
        rg = reg.geometry.buffer(0.002)
        inside = _gpd.GeoSeries(g4.geometry.representative_point(), crs="EPSG:4326").within(rg).to_numpy()
        inside = inside | _mostly_in_region(g4, reg.geometry, ~inside)
        if not inside.all() and gk.is_grid(g4):             # a cell of a grid on the coast or an island belongs to the land it touches, wherever its middle falls
            inside = inside | g4.geometry.intersects(rg).to_numpy()
        if not inside.all() and "Natural Earth" in str(getattr(reg, "sources", "")):
            # A generalized outline is off by a few kilometres. Data that stays that near it all round is the region's own, drawn more finely
            import region as _region
            at = _gpd.GeoSeries(g4.geometry[~inside].representative_point(), crs="EPSG:4326")
            if at.within(_region._buffer(reg.geometry, limits.get("outline_off_max"))).all():
                return
    except Exception:  # noqa: BLE001 - drawn as given
        return
    n_out = int((~inside).sum())
    if not inside.any() or n_out <= OUTSIDE_REGION_MIN * len(inside):
        return
    l.gdf = l.gdf[inside].reset_index(drop=True)
    plan.notes.append(f"layer '{l.id}': {n_out} area(s) outside {getattr(reg, 'name', 'the region')} left out (layers[].keep_outside: true keeps them)")


def context_preset_auto(roles, has_tiles: bool) -> str:
    """The context preset a map gets when it names none: `none` under a tile composite (the tiles carry their own roads and water), `water`
    when a choropleth, polygon or raster layer is present (roads under fills make them hard to read), `full` for point, line and proportional maps.
    An auto preset never brings relief (terrain is off by default; map_raster.terrain_wanted)."""
    if has_tiles:
        return "none"
    data = [r for r in roles if r in DATA_ROLES]
    if any(r in AREA_ROLES or r in ("polygons", "raster") for r in data):
        return "water"
    return "full"


def context_kinds(cfg: dict, roles, has_tiles: bool) -> tuple[str, list[str]]:
    """(preset used, kinds drawn) for a context config: the preset (auto resolved), then the roads/urban/water switches on top of it."""
    if not cfg["on"]:
        return "none", []
    preset = cfg["preset"]
    if preset == "auto":
        preset = context_preset_auto(roles, has_tiles)
    kinds = list(CONTEXT_PRESETS[preset])
    for key, members in (("roads", ("roads",)), ("urban", ("urban",)), ("water", ("lakes", "rivers"))):
        v = cfg.get(key)
        if v is True or (key == "roads" and v in TIGER_ROADS):
            kinds += [m for m in members if m not in kinds]
        elif v is False:
            kinds = [k for k in kinds if k not in members]
    return preset, [k for k in ("urban", "lakes", "rivers", "roads") if k in kinds]
TOKEN_ALIASES = {"accent": "emphasis", "emphasis": "emphasis", "land": "land", "water": "water", "frame": "frame", "label": "label",
                 "background": "background", "no_data": "no_data", "legend_bg": "legend_bg", "legend_frame": "legend_frame"}


class PlanError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME):
        super().__init__(message)
        self.code = code


def crs_label(crs) -> str | None:
    """A short, readable name for a CRS: the authority code when there is one ('EPSG:4269'), otherwise its name. Never the full definition."""
    if crs is None:
        return None
    try:
        if not hasattr(crs, "to_authority"):
            from pyproj import CRS
            crs = CRS.from_user_input(crs)
        a = crs.to_authority(min_confidence=70)
        if a:
            return f"{a[0]}:{a[1]}"
    except Exception:  # noqa: BLE001
        pass
    name = str(getattr(crs, "name", None) or "")
    if name.lower() in ("", "unknown", "undefined"):
        # 5.27.0 (first pass 15-25): a projection made for the map has no name, and the record said "reprojected from EPSG:4326 to unknown"
        how = getattr(getattr(crs, "coordinate_operation", None), "method_name", None)
        return f"{how}, set for this map" if how else "an unnamed coordinate system"
    return name


@dataclass
class LayerPlan:
    id: str
    spec: dict
    role: str
    gdf: object
    kind: str                                   # polygon | line | point
    title: str
    value_field: str | None = None
    cls: object = None
    colors: list = field(default_factory=list)
    palette_kind: str | None = None
    fill: str | None = None
    stroke: str | None = None
    stroke_w_mm: float = 0.15
    fill_opacity: float = 1.0
    symbol: dict = field(default_factory=dict)
    confidentiality: str = "public"
    provenance: dict = field(default_factory=dict)
    entry: dict | None = None
    notes: list = field(default_factory=list)
    legend_block: dict | None = None
    assumed_crs: bool = False
    crs_original: str | None = None
    rows_loaded: int = 0
    src_file: str | None = None
    src_paths: list = field(default_factory=list)       # the files its rows were read from, whatever door gave them: their fetch records say when and what
    src_sha256: str | None = None
    bbox: list | None = None
    transformations: list = field(default_factory=list)
    capture: dict | None = None                 # the capture record of a service or user-run layer (M4b)
    class_shapes: list | None = None            # one symbol shape per category (status maps: shape plus color, never color alone)
    privacy: dict | None = None                 # the coordinate reduction applied to a confidential point layer (M6)
    join_report: dict | None = None             # what a table join matched (M6)
    join_tables: list = field(default_factory=list)  # 5.20.0 (audit A9): where each joined table came from, credited beside the layer
    wedge_info: dict | None = None              # sector wedges drawn from sites (M6)
    stroke_opacity: float = 1.0                 # lines of the context pack can be faded (context.opacity)
    context_kind: str | None = None             # urban | lakes | rivers | roads for a layer the context pack added (M10)
    across_mm: float = 0.0                      # how wide its areas are on the sheet, and on a page at zoom 0 in pixels (display.edges)
    across_px: float = 0.0
    ragged: float = 1.0                         # how compact its areas are (display.edges.raggedness)
    raised_over: tuple = ()                     # the layers it is drawn over although they come later (display.order)
    draw: bool = True                           # False: a helper layer, loaded for other layers' ops and never drawn (M11)
    ops_provenance: list = field(default_factory=list)   # one record per `ops:` step (geo_ops.Ctx.provenance) (M11)
    aggregation: dict | None = None             # how a hexbin, heat or grid layer's points were binned into its cells (M11)
    used_by: list = field(default_factory=list) # the ids of the layers whose ops name this one (M11)
    raster: dict | None = None                  # a raster, hillshade or contour layer: its source, then the picture placed by box and its record (M12)
    group_opacity: float = 1.0                  # 0.17.0: the whole layer drawn as one group at this opacity (overlapping wedges do not darken)
    casing: dict | None = None                  # 0.17.0: {color, extra_mm, opacity}: a band of the land colour under a data line layer
    highlight: object = None                    # 0.22.0: a boolean per feature: the `highlight:` subset (map_render.highlight_groups)
    highlight_rest: dict | None = None          # 1.13.0: how the rest is drawn: {dim, opacity} (highlight.rest, highlight.rest_opacity)
    smooth: dict | None = None                  # 2.3.0: a smooth density surface: {fine: step per feature, colors: the ramp steps} (class_colours.smooth_surface)
    edge_in_fill: bool = False                  # 0.22.0: polygons drawn see-through with the edge in each fill colour at full strength
    outline: bool = False                       # 1.2.0: a polygons layer with no fill, drawn as its edge only
    hollow: bool = False                        # 3.4.0: a point layer with symbol fill: none, drawn as rings
    stroke_named: bool = False                  # 1.2.0: the spec names the edge colour, so it is drawn at full strength
    class_opacity: list | None = None           # 0.20.0: one opacity per class (value by alpha on a hexbin): low classes let the ground show
    emphasis: str = "primary"                   # 1.13.0: primary | supporting | background (map_emphasis): how strongly the layer is drawn
    nodata_opacity: float = 1.0                 # 1.13.0: the No data class drawn see-through (map_emphasis.NODATA_OPACITY) so it recedes
    direct_texts: object = None                 # 1.22.0: one text per feature (or None): the layer or category named on the map in place of its key
    direct_block: dict | None = None            # 1.22.0: the legend block a directly labelled layer gave up (a build puts it back when a name finds no room)

    @property
    def colour(self) -> str | None:
        """4.1.0: the colour the map draws the layer in, whatever its kind (a line's stroke, an area's or a point's fill)."""
        return (self.stroke if self.kind == "line" else self.fill) or self.fill or self.stroke


@dataclass
class Plan:
    spec: dict
    spec_path: Path
    manifest: dict
    brand: str
    brand_name: str
    pack: dict
    tokens: dict
    mode: str
    tpl: dict
    tpl_name: str
    crs: str
    crs_info: dict
    extent: tuple
    layers: list
    basemap: list
    findings: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    palette_reports: dict = field(default_factory=dict)
    helpers: list = field(default_factory=list)      # `draw: false` layers: loaded for ops, with provenance, never drawn (M11)
    look: str = "classic"                            # 0.17.0: style.look (map_look); prepare() sets it from the spec (0.22.0: the look drawn, auto resolved)
    look_asked: str = "classic"                      # 0.22.0: what the MapSpec asked for (auto, a named look, classic)
    focus_sheet: object = None                       # 0.18.0: the study area on the sheet (map_focus), set while the layers are drawn
    style: object = None                             # 1.4.0 (R2-PACK): the style pack, fixed for the whole build (map_style.Style)
    treatments: dict = field(default_factory=dict)  # 1.4.0 (R2-TREAT): the pack's treatments with the MapSpec's style.treatments over them
    vector_ground: dict | None = None                # 1.10.0: roads, rivers and built-up land read from the person's own vector tile file
    window_override: tuple | None = None             # 1.21.0: the build's second pass reads rasters and ground for the frame the fit chose
    raster_window: tuple | None = None               # 1.21.0: the display-CRS window the rasters were read for (map_raster.prepare)
    raster_limits: tuple | None = None               # 1.21.0: where frame-filling rasters' data ends: (x0, y0, x1, y1), None on an open side
    direct_labels: list = field(default_factory=list)  # 1.22.0: the label entries of directly labelled layers ({layer, field, direct: True}); drawn before the spec's own labels
    region: object = None                            # 3.0.0 (G-01): the resolved region (region.Region) when the MapSpec names one
    reach_top_box: tuple | None = None               # 5.25.14 (run 21, 63-9): the region's frame widened to the busiest features (display CRS)
    polar_cap: dict | None = None                    # 5.25.17 (run 24, item 71): {lat, radius_m, centre} of a round polar map
    decisions: list = field(default_factory=list)    # what was read or left out in place of what the spec asks for (display/decisions.py)
    subject: list = field(default_factory=list)      # 1.22.0: [(layer id, mask or None)]: what `extent: {mode: fit_message}` framed (the layers the message names, or their highlighted features)
    policy: dict | None = None                       # 5.24.0: the standing rules' record for this plan (policy.on_build): intent, dev, applies, reverted; None with rules=False


THEME_MODES = {"light": "print", "dark": "screen"}     # the MapSpec says light or dark; the brand pack calls them print and screen


def theme_mode(spec: dict) -> str:
    """The token mode for a spec: light (the default) is print, dark is screen."""
    return THEME_MODES.get(str(spec.get("theme") or _pdef("theme", "light")), "print")


# ---------------------------------------------------------------------------------------------------------------- colors
def resolve_color(value, tokens: dict, what: str = "color") -> str:
    """'@brand.accent' and friends become a declared token; a literal hex must itself be a declared token (palette guard)."""
    if value is None:
        raise PlanError(f"{what}: no color given")
    v = str(value)
    if v.startswith("@brand."):
        key = v[len("@brand."):]
        if key in TOKEN_ALIASES:
            return tokens[TOKEN_ALIASES[key]]
        if key.startswith("status."):
            word = key.split(".", 1)[1]
            if word not in tokens["status"]:              # 5.27.0: a KeyError stopped the build with nothing but the word
                raise PlanError(f"{what}: '{v}' is not one of the brand's status colors ({', '.join('@brand.status.' + k for k in tokens['status'])})", gc.EXIT_USAGE)
            return tokens["status"][word]
        for fam, ramp in (("categorical", tokens.get("categorical")), ("sequential", tokens.get("_brand_sequential_ramp") or tokens.get("sequential_ramp")),
                          ("neutral", tokens.get("neutral_ramp")),          # neutral: planned features on an atlas-by-time page (M15)
                          ("diverging", tokens.get("diverging_ramp"))):     # 3.4.0: the lint passed it, the build refused it
            if key.startswith(fam + "."):
                # 1.2.0: an index past the ramp is a plain message, not an IndexError in the build
                n = len(ramp or [])
                try:
                    i = int(key.split(".", 1)[1])
                except ValueError:
                    raise PlanError(f"{what}: '{v}' needs a number after {fam}. (@brand.{fam}.0 to .{max(n - 1, 0)})", gc.EXIT_USAGE)
                if not 0 <= i < n:
                    raise PlanError(f"{what}: '{v}' is not in the brand's {fam} ramp, which has {n} steps (@brand.{fam}.0 to .{max(n - 1, 0)})", gc.EXIT_USAGE)
                return ramp[i]
        if isinstance(tokens.get(key), str) and str(tokens[key]).startswith("#") and not key.startswith("_"):
            return tokens[key]                # 5.23.0 (map-types spec 4): a pack's own ink token (@brand.wood under the topographic pack)
        raise PlanError(f"{what}: unknown brand color '{v}' (try @brand.accent, .land, .water, .status.success, .categorical.N, .sequential.N, .diverging.N, .neutral.N)")
    allowed = {c.upper() for c in _all_token_colors(tokens)}
    if v.upper() in allowed:
        return v
    raise PlanError(f"{what}: '{v}' is not one of the brand's colors; use an @brand.* token", gc.EXIT_LINT)


def _all_token_colors(tokens: dict):
    stack = list(tokens.values())
    while stack:
        x = stack.pop()
        if isinstance(x, str) and x.startswith("#"):
            yield x
        elif isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            stack.extend(x.values())


# ---------------------------------------------------------------------------------------------------------------- loading
_LIBRARY_INDEX: dict = {}


def _library_index() -> dict:
    """The library's entries by id (the shipped entry wins over a local one with the same id, as the scan always did), read once per process
    and again only when an entry file is added, removed or changed. A map build asks for ten or more entries (the basemap, the context
    pack, the names), and each ask used to parse every entry file (M16)."""
    import ref_library as rl
    dirs = [rl.shipped_lib() / "entries", rl.local_lib() / "entries", rl.user_lib() / "entries", rl.user_lib() / "tests"]   # 3.7.0: your own sources too
    sig = tuple((str(p), st.st_mtime_ns, st.st_size) for d in dirs if d.is_dir() for p in sorted(d.rglob("*.yaml")) for st in [p.stat()])
    if _LIBRARY_INDEX.get("sig") != sig:
        by_id: dict = {}
        for e in rl.all_entries("all"):
            if e.get("_overrides_from"):                  # 3.7.0 (D2): your source stands in for the shipped entry it names in overrides:
                by_id[e.get("id")] = e
                continue
            by_id.setdefault(e.get("id"), e)
        _LIBRARY_INDEX.clear()
        _LIBRARY_INDEX.update(sig=sig, by_id=by_id)
    return _LIBRARY_INDEX["by_id"]


def library_entry(entry_id: str) -> dict:
    import copy
    e = _library_index().get(entry_id)
    if e is not None:
        return copy.deepcopy(e)
    raise PlanError(f"MAP-REF-001: the reference library has no entry '{entry_id}'; run geo-find-data or ref-library list", gc.EXIT_USAGE)


# ---------------------------------------------------------------------------------------------------------------- one plan for many frames
_SESSION: dict | None = None


@contextlib.contextmanager
def frame_session():
    """1.11.0: maps built inside this block share what does not change from one to the next: a library layer is read from disk once
    (load_ref_layer), and the ground of a frame (load_basemap: the land cut from the ocean, the detailed ground, the prepared tiles) is
    worked out once per projection, window and basemap settings. An animation's frames and an atlas's pages differ in their data only, so
    every frame after the first skips that work. Nothing is kept after the block."""
    global _SESSION
    outer = _SESSION
    _SESSION = outer if outer is not None else {"ref": {}, "ground": {}, "hits": {"ref": 0, "ground": 0}}
    try:
        yield _SESSION
    finally:
        _SESSION = outer


NE_COUNTRY_DETAIL = {"110m": "ref.boundary.world.country.ne110", "50m": "ref.boundary.world.country.ne50", "10m": "ref.boundary.world.country.ne10"}


def _with_small_countries(gdf):
    """(the 110m countries with the 50m rows they lack, by ADM0_A3; their names). Each added row has _small_added = True."""
    import pandas as pd
    import geopandas as gpd
    try:
        g50, _e = load_ref_layer(BASEMAP_REFS["countries_50"])
    except Exception:  # noqa: BLE001 - an edition without the 50m layer keeps the 110m one as it is
        return gdf, []
    if "ADM0_A3" not in gdf.columns or "ADM0_A3" not in g50.columns:
        return gdf, []
    extra = g50[~g50["ADM0_A3"].isin(set(gdf["ADM0_A3"]))].copy()
    if not len(extra):
        return gdf, []
    extra = gk.measure(extra, gdf.crs) if gdf.crs is not None and extra.crs is not None and extra.crs != gdf.crs else extra
    extra["_small_added"] = True
    out = gpd.GeoDataFrame(pd.concat([gdf.assign(_small_added=False), extra[[c for c in gdf.columns if c in extra.columns] + ["_small_added"]]],
                                     ignore_index=True), geometry=gdf.geometry.name, crs=gdf.crs)
    return out, sorted(str(x) for x in extra.get("NAME", extra["ADM0_A3"]))


def load_ref_layer(entry_id: str, variant=None):
    """One library layer. 1.19.0: `variant` may be a list ([04, 35]): each variant's cached file is read and the rows are
    merged into one layer (the first variant's CRS), each row keeping the variant it came from in `_variant`, so a two-state map needs no
    hand-merged file and no hand-written provenance."""
    if isinstance(variant, (list, tuple)):
        vs = [str(v) for v in variant]
        if len(vs) == 1:
            return load_ref_layer(entry_id, vs[0])
        import pandas as pd
        import geopandas as gpd
        frames, e = [], None
        missing = []
        for v in vs:
            try:
                g, e = load_ref_layer(entry_id, v)
            except PlanError as ex:
                if "not in the cache yet" in str(ex):
                    missing.append(v)
                    continue
                raise
            if frames and g.crs is not None and frames[0].crs is not None and g.crs != frames[0].crs:
                g = gk.measure(g, frames[0].crs)
            g = g.copy()
            g["_variant"] = v
            frames.append(g)
        if missing:
            raise PlanError(f"library entry '{entry_id}' is fetched on demand and variant(s) {', '.join(missing)} are not in the cache yet; run: "
                            + "; ".join(f"ref_fetch.py fetch {entry_id} --variant {v}" for v in missing), gc.EXIT_REFUSED)
        merged = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry=frames[0].geometry.name, crs=frames[0].crs)
        return merged, e
    if _SESSION is None:
        return _load_ref_layer(entry_id, variant)
    key = (entry_id, variant)
    if key not in _SESSION["ref"]:
        _SESSION["ref"][key] = _load_ref_layer(entry_id, variant)
    else:
        _SESSION["hits"]["ref"] += 1
    gdf, e = _SESSION["ref"][key]
    return gdf.copy(), e


def uncached_ref_layers(spec: dict) -> list[dict]:
    """2.1.0: every library layer of a MapSpec that is fetched on demand and not cached yet, in one list, so a build that
    would stop names them all at once (it stopped at the first, exit 4, one fetch and one rebuild per layer). -> [{layer, entry, variant}]."""
    import ref_fetch
    out = []
    for ly in spec.get("layers") or []:
        src = ly.get("source") if isinstance(ly, dict) else None
        if not isinstance(src, dict) or src.get("type") != "ref" or not src.get("id"):
            continue
        try:
            e = library_entry(str(src["id"]))
        except PlanError:
            continue                                  # the load says what is wrong with the id itself
        if (e.get("delivery") or {}).get("mode") != "fetch" or e.get("status") != "active":
            continue
        if (e.get("delivery") or {}).get("window"):
            continue                                  # 5.4.0: read for the map's window by the build itself (window_read), never cached ahead by variant
        import map_raster
        if (map_raster.is_dem_entry(e["id"]) or ly.get("role") in ("hillshade", "contours", "raster", "terrain")
                or str(e.get("type") or "") in ("terrain", "raster", "dem")):
            continue                                  # 2.4.0 (T-02): a DEM is fetched for the map's window by the build, never cached ahead as a vector file
        v = src.get("variant")
        for one in (v if isinstance(v, (list, tuple)) else [v]):
            if ref_fetch.cached_path(e, None if one is None else str(one)) is None:
                out.append({"layer": ly.get("id"), "entry": e["id"], "variant": None if one is None else str(one)})
    return out


def uncached_message(missing: list[dict]) -> str:
    cmds = [f"ref_fetch.py fetch {m['entry']}" + (f" --variant {m['variant']}" if m["variant"] else "") for m in missing]
    return (f"{len(missing)} library layer(s) are fetched on demand and not in the cache yet ("
            + ", ".join(f"'{m['layer']}' ({m['entry']})" for m in missing) + "). Fetch them all in one step: ground_detail.py prepare --spec "
            "<this MapSpec> (it fetches the ground and every library layer the spec uses), or run: " + "; ".join(dict.fromkeys(cmds)))


def _load_ref_layer(entry_id: str, variant: str | None = None):
    e = library_entry(entry_id)
    st = e.get("status")
    if st in ("blocked", "retired", "draft"):
        why = (e.get("blocked") or {}).get("why") if st == "blocked" else None
        raise PlanError(f"MAP-REF-002: library entry '{entry_id}' is {st}" + (f": {why}" if why else "; it carries no verified payload"), gc.EXIT_REFUSED)
    d = e.get("delivery") or {}
    mode = d.get("mode")
    if mode == "user-supplied":
        raise PlanError(f"library entry '{entry_id}' is user-supplied (licensed): supply your own copy as a file layer; the library holds no data for it", gc.EXIT_REFUSED)
    if mode == "service":
        import map_sources
        raise PlanError(map_sources.load_refusal(e), gc.EXIT_REFUSED)
    if mode == "bundled":
        path = (gc.plugin_root() / d["path"]) if e["_scope"] == "shipped" else (gc.workdir() / d["path"])
    elif mode == "fetch":
        import ref_fetch
        path = ref_fetch.cached_path(e, variant)
        if path is None:
            raise PlanError(f"library entry '{entry_id}' is fetched on demand and is not in the cache yet; run: ref_fetch.py fetch {entry_id}" + (f" --variant {variant}" if variant else ""), gc.EXIT_REFUSED)
    else:
        raise PlanError(f"library entry '{entry_id}' cannot be loaded as a layer (delivery: {mode})", gc.EXIT_REFUSED)
    if not path.is_file():
        raise PlanError(f"library entry '{entry_id}' points at {path}, which is missing", gc.EXIT_RUNTIME)
    return geo_io.read(path).gdf, e


def _load_route_layer(e: dict, layer: dict, window):
    """5.25.7 (run 16, item 48.1): a library entry with a download route (OS Boundary-Line, OS Open Roads, Who's On First) drawn as a MapSpec
    layer. It was refused as user-supplied or "not in the cache"; the file its route kept is read for the map's window (and source.layer)."""
    import ref_fetch
    src = layer.get("source") or {}
    d = e.get("delivery") or {}
    wb, why = window() if window is not None else (None, None)
    path = ref_fetch.route_file(e, list(wb) if wb else None, src.get("variant") if isinstance(src.get("variant"), str) else None)
    if path is None:
        raise PlanError(f"MAP-SVC-001: layer '{layer['id']}': library entry '{e['id']}' is downloaded once by its route and has not been yet; run "
                        f"ref_fetch.py fetch {e['id']} (or the data server's ref_fetch; each call reads a bounded part and the next continues, "
                        f"about {d.get('size_mb', '?')} MB once), then build again: the map reads its own window from the kept file", gc.EXIT_REFUSED)
    _BUILD.setdefault("read", {})[layer["id"]] = [path]
    lay = src.get("layer") or d.get("layer")
    gdf, rnotes = ref_fetch.read_user_file(e, path, list(wb) if wb else None, layer=lay)
    note = (f"library entry {e['id']} rev {e.get('rev')}: read from the file its route kept ({path.name}"
            + (f", layer {lay}" if lay else "") + ")" + (f", inside the box {', '.join(f'{v:g}' for v in wb)} (lon/lat; {why})" if wb else "")
            + f"; {len(gdf):,} feature(s)" + (f"; {'; '.join(str(n) for n in rnotes)}" if rnotes else ""))
    return gdf, e, note


_BUILD = {}          # 2.6.0: what a source loader may need of the build: the region (G-01) and the map frame in mm (H-07)


def known_window(spec: dict, tpl: dict | None) -> tuple | None:
    """5.20.0: the map's window in lon/lat when the MapSpec states it (its region, a bbox, a place or a preset), before any layer is read;
    None when the frame is fitted to the layers."""
    import map_sources as ms
    ext = spec.get("extent") or {}
    pad = framing.padding(spec)
    mode = ext.get("mode", extent_default_mode(ext, _BUILD.get("region") is not None))
    try:
        if mode == "region" and _BUILD.get("region") is not None:
            return ms.frame_window(_BUILD["region"].frame_bounds, tpl, pad)
        if mode == "bbox" and ext.get("bbox"):
            return ms.frame_window(ext["bbox"], tpl, pad)
        if mode == "place" and ext.get("place"):
            return ms.frame_window(place_bbox(ext["place"]), tpl, pad)
        if mode == "preset" and ext.get("preset") in PRESET_BBOX:
            return ms.frame_window(PRESET_BBOX[ext["preset"]], tpl, pad)
    except Exception:  # noqa: BLE001 - no window known: the layer is read whole, as before
        return None
    return None


REF_POINT_WIDEN = 1.5        # the window the points are kept for, as a multiple of the map's (labels and symbols near the edge)


def clip_ref_points(gdf, entry: dict, spec: dict, tpl: dict | None):
    """5.20.0 (run day 2, item 4): a library point layer (bundled or fetched) is kept to the map's window before the lints. GeoNames
    cities1000 (172,233 points) was read whole for a 30 km window: MAP-DATA-008 and MAP-CART-011 judged the world's towns, and a
    `source.where` on lat/lon was the workaround. -> (gdf, note or None). A web page keeps twice the window (it zooms out)."""
    mode = str((entry.get("delivery") or {}).get("mode") or "")
    if mode not in ("bundled", "fetch") or gdf is None or not len(gdf):
        return gdf, None
    try:
        if not gdf.geom_type.dropna().str.contains("Point").all():
            return gdf, None
        box = known_window(spec, tpl)
        if box is None:
            return gdf, None
        k = 2.0 if spec.get("webmap") is not None else REF_POINT_WIDEN
        x0, y0, x1, y1 = box
        cx, cy, hw, hh = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * k / 2, (y1 - y0) * k / 2
        pts = gk.lonlat(gdf).geometry
        rp = pts.representative_point()
        keep = (rp.x >= cx - hw) & (rp.x <= cx + hw) & (rp.y >= cy - hh) & (rp.y <= cy + hh)
    except Exception:  # noqa: BLE001 - the layer as read
        return gdf, None
    n = int((~keep).sum())
    if not n:
        return gdf, None
    return gdf[keep.values].copy(), f"{len(gdf) - n:,} of {len(gdf):,} points of {entry.get('id')} kept: the rest lie outside the map's window"


# 2.6.0 (V-04): template auto-social and auto-slide pick the sheet by the subject's width over its height: (upper limit, template)
SHAPE_AUTO = {"auto-social": ((0.6, "story"), (0.85, "portrait-social"), (1.25, "square-social"), (float("inf"), "16x9-slide")),
              "auto-slide": ((0.75, "portrait-social"), (1.1, "square-social"), (float("inf"), "16x9-slide"))}


def aspect_km(wgs) -> float:
    import math as _m
    W, S, E, N = wgs
    return max(1e-6, (E - W) * _m.cos(_m.radians((S + N) / 2))) / max(1e-6, (N - S))


def mm_per_km(bounds_wgs84, frame_mm) -> float:
    """The page scale a lon/lat box gets in a map frame of (w, h) mm, at a 92 percent fit."""
    import math as _m
    W, S, E, N = bounds_wgs84
    wk = max(1e-6, (E - W) * 111.32 * _m.cos(_m.radians((S + N) / 2)))
    hk = max(1e-6, (N - S) * 110.57)
    return 0.92 * min(frame_mm[0] / wk, frame_mm[1] / hk)


def load_source(layer: dict, base: Path, window=None):
    """`window` (a map build passes it) gives the lon/lat box a library service layer is fetched for (map_sources.window)."""
    src = layer["source"]
    t = src.get("type")
    if t == "h3":                             # 2.6.0 (H-01 to H-03, H-07): H3 ids read, rolled up and completed over the region
        import h3_source as hs
        reg = _BUILD.get("region")
        try:
            mmk = _BUILD.get("mm_per_km")
            if mmk is None and _BUILD.get("frame_mm") and reg is not None:
                mmk = mm_per_km(reg.bounds, _BUILD["frame_mm"])
            gdf, notes, steps, fs, info = hs.load_layer(layer, base, region_geom=reg.geometry if reg is not None else None, mm_per_km=mmk)
        except hs.H3SourceError as ex:
            raise PlanError(f"{ex.rule}: layer '{layer['id']}': {ex}", ex.code) from None
        _BUILD.setdefault("findings", []).extend(fs)
        _BUILD.setdefault("h3", {})[layer["id"]] = info
        ent = None
        if src.get("adapter"):
            import adapters
            ent = adapters.dated(adapters.get(src["adapter"]).entry(), info.get("vintage"))
        return gdf, ent, False, [{"message": n} for n in notes] + [{"step": s} for s in steps], None
    if t == "adapter":                       # 3.1.0: a data adapter that gives polygons (Ofcom's councils): `source: {type: adapter, adapter: NAME, ...}`
        import adapters
        try:
            a = adapters.get(src.get("adapter"))
            if not hasattr(a, "fetch_layer"):
                raise adapters.AdapterError(f"adapter '{src.get('adapter')}' gives an H3 table: use `source: {{type: h3, adapter: {src.get('adapter')}}}`", 2)
            gdf, steps = a.fetch_layer(src, base)
        except adapters.AdapterError as ex:
            raise PlanError(f"{ex.rule}: layer '{layer['id']}': {ex}", ex.code) from None
        return gdf, a.entry(), False, [{"step": s_} for s_ in steps], None
    if t in ("ref", "geocode"):
        import map_sources                    # M13: a library entry served by a data service, and a table geocoded into points
        if t == "geocode":
            return map_sources.load_geocode(layer, base)
        if map_sources.service_entry(src.get("id")) is not None:
            return map_sources.load_service_layer(layer, base, window)
    if t == "ref":
        sid = NE_COUNTRY_DETAIL.get(str(src.get("detail") or "")) if str(src["id"]) == BASEMAP_REFS["countries"] else None
        try:
            ent0 = library_entry(str(src["id"]))
        except PlanError:
            ent0 = None
        if ent0 is not None:
            import licence_ack as la                          # 3.7.0 (C7): a licensed library layer asks its licence before it is drawn
            v0 = src.get("variant") if isinstance(src.get("variant"), str) else None
            if la.required(ent0) and la.current(la.key_for(ent0, v0)) is None:
                raise PlanError(f"MAP-LIC-018: layer '{layer['id']}': {la.refusal(ent0, variant=v0)}", gc.EXIT_REFUSED)
        import window_read
        wnote = None
        if ent0 is not None and window_read.block(ent0) is not None:
            # 5.4.0 (open data portals P4.1, P4.3): a source kept as large GeoParquet files in a public bucket is read for the map's window only
            if window is None:
                raise PlanError(f"layer '{layer['id']}': library entry '{src['id']}' is read for the map window, which only a map build knows", gc.EXIT_USAGE)
            wb, why = window()
            try:
                reg = _BUILD.get("region")                # 5.23.4: by-state files are chosen by the map's region, not its padded frame
                gdf, wrec = window_read.read(ent0, wb, src, focus=getattr(reg, "frame_bounds", None) if reg is not None else None)
            except window_read.WindowError as ex:
                raise PlanError(f"{(ex.rule + ': ') if ex.rule and ex.rule not in str(ex) else ''}layer '{layer['id']}': {ex}{_other_sources(src['id'], str(ex))}",
                                ex.code) from None
            e = ent0
            _BUILD.setdefault("read", {})[layer["id"]] = [Path(wrec["path"])] if wrec.get("path") else []
            how = ("read from the window kept by an earlier build; no request was sent" if wrec.get("cached") else
                   f"read from {wrec.get('files', 0)} staged file(s) ({wrec.get('bytes', 0) / 1e6:,.1f} MB downloaded and kept, {wrec.get('seconds', 0):g} s)"
                   if wrec.get("products") is not None else
                   f"fetched for this map ({wrec.get('files', 0)} file(s), {wrec.get('row_groups', 0)} row group(s), {wrec.get('bytes', 0) / 1e6:,.1f} MB in "
                   f"{wrec.get('requests', 0)} request(s), {wrec.get('seconds', 0):g} s)")
            wnote = (f"library entry {e['id']} rev {e.get('rev')}: {wrec.get('what')}, inside the box {', '.join(f'{v:g}' for v in wb)} (lon/lat; {why}); {how}; "
                     f"{len(gdf):,} feature(s)")
        elif ent0 is not None and (ent0.get("delivery") or {}).get("route") and not sid:
            gdf, e, wnote = _load_route_layer(ent0, layer, window)
        else:
            try:
                gdf, e = load_ref_layer(sid or src["id"], src.get("variant"))
            except PlanError as ex:
                alt = _other_sources(src["id"], str(ex))
                if alt:
                    raise PlanError(f"{ex}{alt}", ex.code) from None
                raise
            gdf, wnote = _clip_big_ref(gdf, window, layer)
        notes = [{"id": "IO", "sev": "INFO", "message": wnote, "step": wnote}] if wnote else []
        if sid:
            notes.append({"message": f"countries at {src['detail']} (Natural Earth, source.detail)", "step": f"read {sid} for detail {src['detail']}"})
        elif str(src["id"]) == BASEMAP_REFS["countries"] and src.get("fill_small", True) is not False:
            # 3.7.0 (C6): the 110m countries leave out 65 small states and territories (Cabo Verde, Curacao); they are added
            # from the 50m layer, and the render draws any that are too small to see as a point in their class colour
            gdf, added = _with_small_countries(gdf)
            if added:
                notes.append({"message": f"{len(added)} small countries the 1:110m layer leaves out were added from the 1:50m layer ({', '.join(added[:6])}"
                                         f"{' ...' if len(added) > 6 else ''}); too small to see at this scale, they are drawn as points",
                              "step": f"added {len(added)} small countries from {BASEMAP_REFS['countries_50']}"})
        if src.get("where"):
            # 2.1.0: a `where` on a library entry that is a file (not a service) was dropped without a word, and the five
            # boroughs' clip ran against all 3,235 US counties. It is read as a file layer's `where` is (DuckDB, or GDAL for the rest)
            try:
                gdf = geo_io._post_filter(gdf, str(src["where"]), None, None, notes_io := [])
            except Exception as ex:  # noqa: BLE001 - a filter GDAL cannot read is the person's to fix, said in full
                raise PlanError(f"MAP-SPEC-005: layer '{layer['id']}': source.where could not be read on library entry '{src['id']}' "
                                f"({str(ex).splitlines()[0][:160]}); write it in SQL as ogr2ogr reads it, or use the layer's filter: block", gc.EXIT_USAGE) from None
            notes = notes + [{"message": f"{n.msg}"} for n in notes_io] + [{"message": f"source.where kept {len(gdf):,} feature(s) of library entry '{src['id']}'",
                                                                    "step": f"kept the features of {src['id']} where {src['where']}"}]
            if not len(gdf):
                raise PlanError(f"MAP-SPEC-005: layer '{layer['id']}': source.where ({src['where']}) keeps no feature of library entry '{src['id']}'", gc.EXIT_USAGE)
        return gdf, e, False, notes, None
    if t == "file":
        p = Path(src["path"])
        p = p if p.is_absolute() else (base / p)
        if not p.is_file():
            raise PlanError(f"layer '{layer['id']}': file not found: {src['path']}", gc.EXIT_USAGE)
        try:
            # 5.25.7 (run 16, item 48.15): source.where on a file layer was dropped without a word (a library layer's was read); it is the
            # same attribute condition here, read at load
            r = geo_io.read(p, layer=src.get("layer"), crs_assume=src.get("crs"), lat_col=src.get("y"), lon_col=src.get("x"),
                            wkt_col=src.get("wkt"), bbox=src.get("bbox"), where=str(src["where"]) if src.get("where") else None)
        except geo_io.AmbiguousColumns as ex:
            raise PlanError(f"layer '{layer['id']}': {ex}", gc.EXIT_USAGE)
        except geo_io.GeoIOError as ex:
            if src.get("where"):
                raise PlanError(f"MAP-SPEC-005: layer '{layer['id']}': source.where could not be read on {p.name} ({ex}); write it as a condition "
                                "on the file's columns, such as \"band = '20 min'\"", gc.EXIT_USAGE) from None
            raise PlanError(f"layer '{layer['id']}': {ex}", gc.EXIT_RUNTIME)
        # 1.1.3: provenance.library_entry names the library source the file came from (weather fetched from OpenWeather and joined to sites):
        # the layer then carries that source's credit, licence and logo
        le = (layer.get("provenance") or {}).get("library_entry") if isinstance(layer.get("provenance"), dict) else None
        ent = library_entry(str(le)) if le else None
        if ent is not None and ent.get("status") == "blocked":
            raise PlanError(f"layer '{layer['id']}': library entry '{le}' is blocked by its terms; its data cannot be drawn", gc.EXIT_REFUSED)
        if ent is not None:
            import licence_ack as la                          # 1.15.0: a third party's licence is acknowledged by the person, in a pop-up
            if la.required(ent) and la.current(ent["id"]) is None:
                raise PlanError(f"MAP-LIC-018: layer '{layer['id']}': {la.refusal(ent)}", gc.EXIT_REFUSED)
        return r.gdf, ent, r.crs_assumed, [n.as_dict() for n in r.notes], None
    if t in ("service", "user-run"):
        return load_capture(layer, base)
    if t == "osm":                           # 3.4.0: OpenStreetMap by tag through Overpass, cached in data/osm/
        import osm
        reg = _BUILD.get("region")
        box = src.get("bbox") or (list(reg.bounds) if reg is not None else None)
        if box is None and window is not None:              # 5.4.0: a map with no region block reads the box of its own frame (the build's window was
            box = list(window()[0]) if callable(window) else window   # passed on as the function it is, and the layer failed with a TypeError)
        try:
            gdf, prov = osm.source_layer(src, base, box)
        except osm.OsmError as ex:
            raise PlanError(f"{ex.rule}: layer '{layer['id']}': {ex}", ex.code) from None
        return gdf, library_entry(prov.get("library_ref") or osm.ENTRY), False, [{"step": f"OpenStreetMap features ({', '.join(src.get('tags') or ['own query'])}) from "
                                                               f"{prov.get('source', 'Overpass')}, {prov.get('vintage', 'live')}: {len(gdf):,} feature(s)"}], None
    if t == "postgis":                       # 5.25.7 (run 16, issue 47-1): a table of the person's own PostGIS database, read at each build
        return load_postgis(layer, base)
    raise PlanError(f"layer '{layer['id']}': source type '{t}' is not a source this plugin knows (file, ref, service, user-run, h3, adapter, osm, postgis)", gc.EXIT_USAGE)


def load_postgis(layer: dict, base: Path):
    """`source: {type: postgis, credential: cred:NAME, table: schema.table, columns: [..], where: "col=value; ...", bbox: [w, s, e, n]}`:
    the rows read live through postgis_client (one read-only connection, the bound and the capture record as postgis_fetch has them) into
    data/postgis/ beside the MapSpec, so the map is drawn from the database as it stands. Offline (GMAP_OFFLINE=1) the last read stands in.
    The layer's provenance, when the MapSpec gives none, is the capture record's (the table, its database and the licence it states)."""
    import hashlib as _hl
    import geopandas as gpd
    import postgis_client as pc
    src = layer["source"]
    lid = layer["id"]
    cred, table = str(src.get("credential") or ""), str(src.get("table") or "")
    if not cred or not table:
        raise PlanError(f"layer '{lid}': a postgis source names credential (cred:NAME) and table (schema.table)", gc.EXIT_USAGE)
    cols = src.get("columns")
    cols = ",".join(cols) if isinstance(cols, list) else (str(cols) if cols else None)
    key = _hl.sha1(json.dumps([cred, table, cols, src.get("where"), src.get("bbox")], default=str).encode()).hexdigest()[:10]
    out = Path(base) / "data" / "postgis" / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', table)}-{key}.gpkg"
    steps = []
    if os.environ.get("GMAP_OFFLINE") == "1" and out.is_file():
        steps.append({"step": f"PostGIS {table}: offline, the last read ({out.name}) stands in"})
    else:
        r = pc.run(cred, "fetch", table=table, out=out, columns_wanted=cols, conditions=src.get("where") or None,
                   bbox=src.get("bbox") or None, max_features=int(src.get("max_features") or 0),
                   source=str((layer.get("provenance") or {}).get("source") or ""), license_=str((layer.get("provenance") or {}).get("license") or ""))
        if not r.get("ok"):
            msg = "; ".join(f["message"] for f in r.get("findings") or [] if f.get("severity") == "BLOCK") or "the read failed"
            if out.is_file():
                steps.append({"message": f"PostGIS {table} could not be read ({msg[:160]}); the last read ({out.name}) stands in"})
            else:
                raise PlanError(f"MAP-SVC-041: layer '{lid}': {msg}", gc.EXIT_USAGE)
        else:
            steps.append({"step": f"PostGIS {table}: {r['features']:,} row(s) read live into {out.name}"})
    gdf = gpd.read_file(out)
    if not layer.get("provenance"):
        import fetch_record
        rec = fetch_record.read(out) or {}
        layer["provenance"] = {"source": rec.get("source") or f"{table} (PostGIS)", "license": rec.get("license") or "internal",
                               "retrieved_at": rec.get("retrieved_at") or __import__("datetime").date.today().isoformat()}
    return gdf, None, False, steps, None


# 0.15.0 MAP-LIC-013: a layer the person supplied that looks like people's home addresses (a person's name beside an address, or a column
# that says it is a home address). Library and service layers are published data and are not read.
PERSON_COL = re.compile(r"^(first|last|given|family|full|sur|middle)_?name$|^(resident|customer|subscriber|patient|tenant|homeowner|occupant|"
                        r"person|account_?holder)(_?name)?$|^(dob|date_?of_?birth|birth_?date|ssn|social_?security(_?number)?)$", re.I)
ADDRESS_COL = re.compile(r"addr|street|house_?(no|num|number)|apt|apartment|unit_?no|zip|postcode|postal", re.I)
HOME_COL = re.compile(r"^(home|residential|residence|mailing|personal)_?(address|addr|street)$", re.I)


def home_address_findings(layers, audience: str) -> list[dict]:
    out = []
    for l in layers:
        src = (l.spec.get("source") or {}) if isinstance(l.spec.get("source"), dict) else {}
        if src.get("type") not in ("file", "user-run", "geocode") or l.entry:
            continue
        cols = [str(c) for c in l.gdf.columns if c != "geometry"]
        home = [c for c in cols if HOME_COL.match(c)]
        person = [c for c in cols if PERSON_COL.match(c)]
        addr = [c for c in cols if ADDRESS_COL.search(c)]
        if not (home or (person and addr)):
            continue
        why = (f"column(s) {', '.join(home)}" if home else f"a person's details ({', '.join(person[:3])}) beside an address ({', '.join(addr[:3])})")
        reviewed = str(l.spec.get("home_addresses_reviewed") or "").strip()
        if len(reviewed) >= 12:
            out.append({"id": "MAP-LIC-013", "severity": "INFO", "message": f"layer '{l.id}' holds {why}; reviewed: {reviewed[:160]}", "detail": None, "layer": l.id})
            continue
        sev = "BLOCK" if __import__("ref_select").is_public(audience) else "WARN"     # 5.24.0 (audit R-17): one test of who may open the map
        out.append({"id": "MAP-LIC-013", "severity": sev, "message": f"layer '{l.id}' looks like private individuals' home addresses ({why}). A map never "
                    "shows where people live: drop those columns and points, aggregate them (hexbin, counts per area), or, if they are business sites, "
                    "say so in the layer's home_addresses_reviewed (a reason of a dozen characters or more)", "detail": {"columns": home or person + addr}, "layer": l.id})
    return out


def find_capture(ref: str, base: Path) -> Path:
    p = Path(ref)
    cands = [p] if p.is_absolute() else [base / p, Path.cwd() / p]
    cands.append(gc.workdir() / "captures" / ref)
    for c in cands:
        c = c / "capture.json" if c.is_dir() else c
        if c.is_file():
            return c
    raise PlanError(f"capture '{ref}' was not found (looked beside the MapSpec and in {gc.workdir() / 'captures'}); run service_query.py fetch or request_kit.py ingest first", gc.EXIT_USAGE)


def load_capture(layer: dict, base: Path):
    """A service or user-run layer is drawn from a capture, never from the network: a build is offline and repeatable (spec 6.4, 6.5)."""
    import hashlib
    import json
    src = layer["source"]
    t = src["type"]
    lid = layer["id"]
    if src.get("mode") == "live":
        raise PlanError(f"layer '{lid}': a live service layer is drawn only in a web page (map_web.py, webmap-create), by the viewer's browser; a printed map draws a capture (MAP-SVC-014): capture the data and draw the capture", gc.EXIT_REFUSED)
    ref = src.get("capture")
    if not ref:
        how = "service_query.py fetch --profile P --layer L" if t == "service" else "request_kit.py build, run the kit, then request_kit.py ingest"
        raise PlanError(f"layer '{lid}': a {t} layer is drawn from a capture, and the build never fetches. Capture the data first ({how}) and give source: {{type: {t}, capture: <capture id or path>}}", gc.EXIT_REFUSED)
    cp = find_capture(str(ref), base)
    try:
        rec = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as ex:
        raise PlanError(f"layer '{lid}': the capture record {cp} cannot be read: {ex}", gc.EXIT_RUNTIME)
    want = "mcp" if t == "service" else "user-run"
    if t == "user-run" and rec.get("route") == "device-run":
        want = "device-run"                                      # an approved run on the person's computer is drawn like data the user supplied
    if rec.get("route") != want:
        raise PlanError(f"layer '{lid}': source type '{t}' needs a capture made by route '{want}', but this one was made by '{rec.get('route')}'"
                        + (" (data from a request kit is a user-run source)" if t == "service" and rec.get("route") == "user-run" else ""), gc.EXIT_USAGE)
    res = rec.get("result") or {}
    if not res.get("path"):
        raise PlanError(f"layer '{lid}': capture {rec.get('id')} holds no data (it received {rec.get('received')} features)", gc.EXIT_USAGE)
    rp = Path(res["path"])
    if not rp.is_file():
        rp = cp.parent / rp.name
    if not rp.is_file():
        raise PlanError(f"layer '{lid}': the data file of capture {rec.get('id')} is missing: {res['path']}", gc.EXIT_RUNTIME)
    if res.get("sha256") and hashlib.sha256(rp.read_bytes()).hexdigest() != res["sha256"]:
        raise PlanError(f"MAP-SVC-008: layer '{lid}': the data file changed after the capture was recorded (checksum differs); capture it again", gc.EXIT_LINT)
    try:
        r = geo_io.read(rp)
    except geo_io.GeoIOError as ex:
        raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_RUNTIME)
    rec["_record_path"] = str(cp)
    rec["_data_path"] = str(rp)
    return r.gdf, None, False, [n.as_dict() for n in r.notes], rec


def unpack_collections(gdf) -> tuple[object, int]:
    """A GeometryCollection row (what repairing a polygon often returns: polygons plus stray lines or points) becomes its polygons, else its lines,
    else its points, so the layer is not read as empty. Returns (gdf, rows changed)."""
    import shapely
    from shapely.geometry import MultiLineString, MultiPoint, MultiPolygon
    gc_rows = gdf.geometry.geom_type == "GeometryCollection"
    if not gc_rows.any():
        return gdf, 0
    def best(g):
        parts = list(shapely.get_parts(shapely.get_parts(g)))
        flat = [q for p in parts for q in (getattr(p, "geoms", None) or [p])]
        for types, cls in ((("Polygon",), MultiPolygon), (("LineString", "LinearRing"), MultiLineString), (("Point",), MultiPoint)):
            got = [p for p in flat if p.geom_type in types and not p.is_empty]
            if got:
                return cls(got) if cls is not MultiLineString else MultiLineString([list(p.coords) for p in got])
        return g
    gdf = gdf.copy()
    gdf.loc[gc_rows, gdf.geometry.name] = [best(g) for g in gdf.geometry[gc_rows]]
    return gdf, int(gc_rows.sum())


def geom_kind(gdf) -> str:
    gt = gdf.geometry[~gdf.geometry.isna()].geom_type
    polys = gt.isin(["Polygon", "MultiPolygon"]).sum()
    lines = gt.isin(["LineString", "MultiLineString"]).sum()
    pts = gt.isin(["Point", "MultiPoint"]).sum()
    best = max((polys, "polygon"), (lines, "line"), (pts, "point"))
    return best[1]


def inside_points(gdf):
    """Each area's inside point, on its largest part (France's circle in Europe, not in French Guiana); the attributes kept (5.20.0)."""
    import shapely

    def one(g):
        if g is None or g.is_empty:
            return g
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda q: q.area)
        return shapely.point_on_surface(g)
    out = gdf.copy()
    out[gdf.geometry.name] = gdf.geometry.apply(one)
    return out


def keep_kind(gdf, kind: str):
    want = {"polygon": ["Polygon", "MultiPolygon"], "line": ["LineString", "MultiLineString"], "point": ["Point", "MultiPoint"]}[kind]
    keep = gdf.geometry.geom_type.isin(want) & ~gdf.geometry.is_empty & ~gdf.geometry.isna()
    return gdf[keep].copy(), int((~keep).sum())


# ---------------------------------------------------------------------------------------------------------------- extent
def _bounds_of(layers: list) -> tuple:
    b = gk.box_of([g for l in layers for g in l.gdf.geometry.values])
    if b is None:
        raise PlanError("there is no data to put on the map", gc.EXIT_USAGE)
    return b


CLEAN_EDGE_OVER = 0.01      # 5.25.6: share of the box's size a polygon layer must reach past it before it is cut on the box


CLEAN_EDGE_MANY = 60       # 5.25.16: a layer of this many polygons that meets the frame on some sides only is taken as units read for the box


def clean_edge(data_layers: list, wgs, display, frame_mm: tuple | None = None, pad_pct: float = 0.0, least: float = 1.0) -> list:
    """5.25.6 (run 13 item 37): a polygon layer read for a lon/lat box keeps every feature the box touches whole, so its edge frayed past the
    box in tile-shaped teeth. A file polygon layer that reaches past the box by more than 1% of its size is cut on the box (extent.clip:
    false keeps it whole). A choropleth's units stay whole: its colour is a rate for the whole unit, and a cut unit reads as a smaller one.
    5.29.0: `least` is the smallest share of its size the map may be drawn at for its elements; a layer cut on the frame is cut where that
    frame can still reach, and on a side where the file goes on past the box it is never cut at the box. -> notes."""
    from shapely.geometry import box as _box
    notes = []
    try:
        poly = gk.on_sheet(gk.Bounds.parse(wgs).to_geometry(), display)
    except Exception:  # noqa: BLE001
        return notes
    bx0, by0, bx1, by1 = poly.bounds
    w, h = bx1 - bx0, by1 - by0
    # 5.25.11 (run 17, item 50 issues as, aw): the frame is the box's projected bounds grown to the sheet's shape, so a layer cut on the box
    # (a fan on a polar map, a narrower box on a 16:9 sheet) showed its cut edge inside the frame. A layer that covers that frame is cut on
    # the frame itself, whose edge is the map's edge; one read for the box alone (its edge frays just past it) is still cut on the box
    frame = None
    if frame_mm and frame_mm[0] > 0 and frame_mm[1] > 0:
        import map_render as _mr
        frame = _box(*_mr.aspect_box((bx0, by0, bx1, by1), float(frame_mm[0]) / float(frame_mm[1]), max(0.0, float(pad_pct)) / 100.0 + 0.02))
    elif poly.area < 0.97 * _box(bx0, by0, bx1, by1).area:
        frame = _box(bx0, by0, bx1, by1)
    for l in data_layers:
        if l.kind != "polygon" or not len(l.gdf) or str((l.spec or {}).get("role") or "") in ("context", "mask", "choropleth"):
            continue
        if str(((l.spec or {}).get("source") or {}).get("type") or "") != "file":
            continue
        x0, y0, x1, y1 = gk.box_of(l.gdf) or poly.bounds
        over = max(bx0 - x0, x1 - bx1, 0) / max(w, 1e-9), max(by0 - y0, y1 - by1, 0) / max(h, 1e-9)
        if max(over) <= CLEAN_EDGE_OVER:
            continue
        on, what = poly, "the extent's box"
        if frame is not None:
            fx0, fy0, fx1, fy1 = frame.bounds
            k = 1.0 / max(float(least), 0.4) - 1.0 if frame_mm else 0.0
            gx, gy = k * (fx1 - fx0), k * (fy1 - fy0)
            reach = (fx0 - gx, fy0 - gy, fx1 + gx, fy1 + gy)
            u = l.gdf.geometry.bounds
            past = (bool((u["maxx"] < bx0).any()), bool((u["maxy"] < by0).any()), bool((u["minx"] > bx1).any()), bool((u["miny"] > by1).any()))
            if any(past):                                # buildings of the whole town in the file: the sheet's strip past the box is theirs too
                on = _box(*(r if p_ else b_ for r, p_, b_ in zip(reach, past, (bx0, by0, bx1, by1))))
                what = "the map's frame" if all(past) else "the extent's box, and the map's frame where the file goes on past it"
            meets = (x0 <= fx0 + 0.01 * w, y0 <= fy0 + 0.01 * h, x1 >= fx1 - 0.01 * w, y1 >= fy1 - 0.01 * h)
            # 5.25.16 (run 23, item 68): a layer that runs past the frame on some sides and ends by itself on the others (an hour's travel round
            # Oslo) was not read for the box, and cut on it the area stopped on a straight line inside the frame
            if all(meets) or (any(meets) and len(l.gdf) < CLEAN_EDGE_MANY):
                on, what = _box(*reach), "the map's frame"
        try:
            cut = l.gdf.clip(on)
        except Exception:  # noqa: BLE001
            continue
        cut = cut[~cut.geometry.is_empty & cut.geometry.notna()]
        if not len(cut):
            continue
        l.gdf, l.cut_on = cut, on                          # the page does not draw the edge this makes (page_shapes.own_edges)
        l.transformations.append(f"cut on {what}, so the edge runs straight (extent.clip: false keeps features whole)")
        notes.append(f"layer '{l.id}' reached past the extent's box by {100 * max(over):.0f}% and was cut on {what} for a clean edge")
    return notes


FIT_MESSAGE_PADDING_PCT = 14.0       # 1.22.0: the room left round the subject under extent fit_message when the spec names no padding_pct
SUBJECT_MIN_SHARE = 0.12             # a subject smaller than this share of the data's span (one site, one block) is given a window this wide


def message_subject(spec: dict, data_layers: list) -> list:
    """1.22.0, extent fit_message: [(layer, mask or None)]: the layers the message names (map_emphasis.subject_layers), each cut to its
    `highlight:` features when it has one that picks some but not all of them. Empty when the message singles nothing out."""
    import map_emphasis
    out = []
    for l in map_emphasis.subject_layers(spec, data_layers):
        mask = None
        hl = (l.spec or {}).get("highlight")
        if hl == "auto":                          # the part of `highlight: auto` that can be read before the classes exist: named values
            sg = map_emphasis.suggest_highlight(spec.get("message"), l, spec.get("region"))
            hl = sg["highlight"] if sg else None
        if isinstance(hl, dict):
            try:
                m, _what = map_emphasis.highlight_mask(l, hl)
                mask = m if m.any() and not m.all() else None
            except PlanError:
                mask = None                       # layer_style says what is wrong with the highlight
        if len(l.gdf if mask is None else l.gdf[mask]):
            out.append((l, mask))
    return out


ROUTE_LINES_READ = 40
ROUTE_SPAN_DEG = 40.0        # 5.5.0 (Q-12): a line subject wider than this in longitude is a long route


def route_projection(layers, spec: dict, hint_only: bool = False) -> dict | None:
    """5.5.0 (Q-12): a two-point equidistant projection on the ends of the longest line the message names (or the longest line layer), for
    `crs: {display: route}`; with hint_only, the note that suggests it when such a route spans more than ROUTE_SPAN_DEG of longitude."""
    import map_emphasis
    lines = [l for l in map_emphasis.subject_layers(spec, layers) if l.kind == "line" and len(l.gdf)] or \
            [l for l in layers if l.kind == "line" and l.role not in ("context",) and len(l.gdf)]
    if not lines:
        return None
    best = None
    for l in lines:
        if l.gdf.crs is None:
            continue
        geoms = gk.degrees(l.gdf).geometry.values
        b = geoms.bounds                                     # the widest ones only: a road file has 100,000 lines
        for geom in geoms[np.argsort(-np.nan_to_num(b[:, 2] - b[:, 0]), kind="stable")[:ROUTE_LINES_READ]]:
            ends = gk.far_ends(geom)
            if ends is not None:
                span = gk.Bounds.from_geometry([geom]).span
                if best is None or span > best[0]:
                    best = (span, *ends, l.id)
    if best is None or best[0] < (ROUTE_SPAN_DEG if hint_only else 1.0):
        return None
    span, a, b, lid = best
    if hint_only:
        return {"note": f"crs: the line '{lid}' spans {span:.0f} degrees of longitude; crs: {{display: route}} draws it in a two-point equidistant "
                        "projection on its ends, so its length is true and the far north is not enlarged"}
    proj = f"+proj=tpeqd +lon_1={a[0]:.4f} +lat_1={a[1]:.4f} +lon_2={b[0]:.4f} +lat_2={b[1]:.4f} +datum=WGS84 +units=m +no_defs"
    return {"proj": proj, "note": f"crs route: two-point equidistant on the ends of '{lid}' ({a[0]:.2f}, {a[1]:.2f} to {b[0]:.2f}, {b[1]:.2f}): "
                                  "distances from either end are true, and the route is not stretched toward the pole"}


REACH_GROWTH_MAX = 0.30      # 5.5.0 (Q-03): a named place outside the data is brought into the frame when it grows the frame's area by less
REACH_MIN_SHARE = 0.03       # and when less than this share of the frame shows it (a corner sliver of the gulf is not the gulf in the frame)
TOP_REACH_SHARE = 0.05       # 5.25.14 (run 21, issue 63-9): the top 5% of a layer's values (at least one feature) is what the map is about
TOP_REACH_GROWTH_MAX = 0.60  # and a region's frame grows by up to this share of its area to show them whole


def spec_texts(spec: dict) -> str:
    """The words a reader is told: the message, the title and subtitle, and each layer's legend title, label, class labels and group headings."""
    el = (spec.get("elements") or {}).get("title") or {}
    out = [str(spec.get("message") or ""), str(el.get("text") or ""), str(el.get("subtitle") or "")]
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict):
            continue
        lg = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
        out += [str(lg.get("title") or ""), str(lg.get("label") or "")]
        c = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
        labs = c.get("labels")
        out += [str(x) for x in (labs.values() if isinstance(labs, dict) else labs or [])]
        out += [str(g.get("label") or "") for g in c.get("groups") or [] if isinstance(g, dict)]
    return " ".join(out)


def reach_named_places(spec: dict, extent: tuple, display) -> tuple[tuple, str | None]:
    """5.5.0 (Q-03): a sea, gulf, bay or strait the map's words name (Natural Earth's geography labels, bundled) whose point lies outside the
    frame is brought into it, when that grows the frame's area by less than REACH_GROWTH_MAX. Arizona's legend named the Gulf of California
    and the frame stopped at the border. `extent: {reach_named: false}` turns it off. -> (extent, note or None)."""
    import geopandas as gpd
    import re as _re
    text = spec_texts(spec)
    if not text.strip():
        return extent, None
    try:
        g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_10m_marine_areas.parquet")
    except Exception:  # noqa: BLE001
        return extent, None
    hit = g[[bool(_re.search(r"(?<![A-Za-z])" + _re.escape(str(n)) + r"(?![A-Za-z])", text)) for n in g["name"].astype(str)]]
    if not len(hit):
        return extent, None
    import shapely
    areas = gk.project(hit, display, rows=True)
    x0, y0, x1, y1 = extent
    a0 = max((x1 - x0) * (y1 - y0), 1e-9)
    frame_box = shapely.box(x0, y0, x1, y1)
    grown, names = list(extent), []
    for nm, poly in zip(hit["name"].astype(str), areas.geometry):
        if poly is None or poly.is_empty or poly.intersection(frame_box).area / a0 >= REACH_MIN_SHARE:
            continue                                         # already in the frame, more than a sliver of it
        # the nearest part of the water (the head of the Gulf of California), and a little of it past that point
        from shapely.ops import nearest_points
        p = nearest_points(poly, frame_box)[0]
        reach = 0.12 * min(x1 - x0, y1 - y0)
        q = poly.intersection(p.buffer(reach))
        p = q.centroid if not q.is_empty else p
        pad_x, pad_y = 0.04 * (x1 - x0), 0.04 * (y1 - y0)
        c = [min(grown[0], p.x - pad_x), min(grown[1], p.y - pad_y), max(grown[2], p.x + pad_x), max(grown[3], p.y + pad_y)]
        if (c[2] - c[0]) * (c[3] - c[1]) / a0 - 1 <= REACH_GROWTH_MAX:
            grown, names = c, names + [nm]
    if not names:
        return extent, None
    return tuple(grown), f"extent: widened to take in {', '.join(names)}, which the map's words name (extent: {{reach_named: false}} keeps the data's frame)"


def reach_top_features(spec: dict, extent: tuple, data_layers: list) -> tuple[tuple, str | None]:
    """5.25.14 (run 21, issue 63-9): a region frames its map, but a layer's highest values can run past the region's edge. Vancouver's two
    busiest bus corridors end at the university, west of the city's box, so the static map and the web page cut both lines short and the
    reads scored LAYOUT-2 low. The features in the top TOP_REACH_SHARE of each layer's value field are brought into the frame whole when that
    grows the frame's area by at most TOP_REACH_GROWTH_MAX. `extent: {reach_top: false}` keeps the region's frame. -> (extent, note or None)"""
    import pandas as pd
    x0, y0, x1, y1 = extent
    a0 = max((x1 - x0) * (y1 - y0), 1e-9)
    grown, ids = list(extent), []
    for l in data_layers:
        vf = (l.spec or {}).get("value_field")
        if not vf or l.gdf is None or not len(l.gdf) or vf not in l.gdf.columns:
            continue
        v = np.asarray(pd.to_numeric(l.gdf[vf], errors="coerce"), dtype=float)
        ok = np.isfinite(v)
        if not ok.any():
            continue
        cut = np.quantile(v[ok], 1.0 - TOP_REACH_SHARE)
        idx = [i for i in np.argsort(-np.where(ok, v, -np.inf)) if ok[i] and v[i] >= cut]
        pad_x, pad_y = 0.03 * (x1 - x0), 0.03 * (y1 - y0)
        took = 0
        for i in idx:                       # the highest first; each one cut by the frame is taken whole while the growth allows it
            b = l.gdf.geometry.iloc[i].bounds if l.gdf.geometry.iloc[i] is not None else None
            if b is None or b[2] < x0 or b[0] > x1 or b[3] < y0 or b[1] > y1:
                continue                    # wholly outside the region: not this map's subject
            if b[0] >= grown[0] and b[1] >= grown[1] and b[2] <= grown[2] and b[3] <= grown[3]:
                continue
            c = [min(grown[0], b[0] - pad_x), min(grown[1], b[1] - pad_y), max(grown[2], b[2] + pad_x), max(grown[3], b[3] + pad_y)]
            if (c[2] - c[0]) * (c[3] - c[1]) / a0 - 1 <= TOP_REACH_GROWTH_MAX:
                grown, took = c, took + 1
        if took:
            ids.append(f"'{l.id}' ({took} feature(s) with {vf} of {cut:g} or more)")
    if not ids:
        return extent, None
    return tuple(grown), ("extent: widened past the region to show whole the highest values of " + ", ".join(ids)
                          + " (extent: {reach_top: false} keeps the region's frame)")


def subject_extent(subject: list, all_bounds: tuple) -> tuple:
    """The box round the subject in display coordinates, never narrower than SUBJECT_MIN_SHARE of the data's longer side: one site or one
    block still gets a window with its surroundings in it, not a frame with nothing else on it."""
    x0, y0, x1, y1 = gk.box_of([g for l, m in subject for g in (l.gdf if m is None else l.gdf[m]).geometry.values]) or all_bounds
    least = SUBJECT_MIN_SHARE * max(all_bounds[2] - all_bounds[0], all_bounds[3] - all_bounds[1])
    if least > 0 and max(x1 - x0, y1 - y0) < least:
        cx, cy, h = (x0 + x1) / 2, (y0 + y1) / 2, least / 2
        x0, y0, x1, y1 = min(x0, cx - h), min(y0, cy - h), max(x1, cx + h), max(y1, cy + h)
    return (x0, y0, x1, y1)


def place_bbox(name: str):
    """A named state, country or admin-1 area from the bundled layers, as a WGS84 bbox."""
    n = name.strip().lower()
    for ref, cols in (("ref.boundary.us.state.cb20m", ("NAME", "STUSPS")), ("ref.boundary.world.country.ne110", ("NAME", "NAME_LONG", "ISO_A2", "ISO_A3")),
                      ("ref.boundary.world.state.ne50", ("name", "NAME"))):
        gdf, _ = load_ref_layer(ref)
        for c in cols:
            if c in gdf.columns:
                hit = gdf[gdf[c].astype(str).str.lower() == n]
                if len(hit):
                    return tuple(gk.Bounds.from_geometry(hit))
    raise PlanError(f"extent.place: '{name}' is not a state or country in the bundled layers; give a bbox instead", gc.EXIT_USAGE)


CURVED_BOX_RATIO = 1.5      # the enclosing rectangle of a projected lon/lat box this many times the box's own area: the box bends


def curved_bbox_core(bbox, crs: str):
    """5.25.12 (run 19, item 57 issue 57-14): a wide lon/lat box in a conic display bends into a fan, and its enclosing rectangle (what the frame
    was fitted to) drew 395% of the box asked. When the rectangle is over CURVED_BOX_RATIO times the projected box's own area, the frame is
    fitted to the box's middle: x from its west and east edges at the middle latitude, y from its south and north edges at the middle
    longitude, then halfway back to the rectangle so the corners are not cut hard. None when the box does not bend that much."""
    try:
        ground = gk.Bounds.parse(bbox)
        own = gk.on_sheet(ground.to_geometry(), crs)
        env = own.bounds
        if ground.whole_turn or own.area <= 0 or (env[2] - env[0]) * (env[3] - env[1]) / own.area < CURVED_BOX_RATIO:
            return None
        w, s_, e, n = ground.unrolled()
        t = gk.transformer("EPSG:4326", crs)
        cx, cy = (w + e) / 2, (s_ + n) / 2
        (xw, xe), _ = t.transform([w, e], [cy, cy])
        _, (ys, yn) = t.transform([cx, cx], [s_, n])
        core = (min(xw, xe), min(ys, yn), max(xw, xe), max(ys, yn))
        got = tuple((a + b) / 2 for a, b in zip(core, env))
        return got if np.isfinite(got).all() else None
    except Exception:  # noqa: BLE001 - the enclosing rectangle stays
        return None


def bbox_wgs84(gdf) -> list | None:
    """A layer's window for its record (west above east when it crosses 180 degrees); None when it has none."""
    try:
        b = gk.Bounds.from_geometry(gdf) if gdf.crs is not None else None
    except gk.GeomError:
        return None
    return b.as_list(5) if b is not None else None


# ---------------------------------------------------------------------------------------------------------------- after loading (M6)
def join_numeric(layer: dict) -> list[str]:
    """The table columns a join reads as numbers whatever their names look like: the layer's value_field and the classification's denominator
    (a value column named like a code, `zip_rate` or `fips_score`, must still be a number), plus whatever `join.numeric` names (M10)."""
    c = layer.get("classification") or {}
    want = [layer.get("value_field"), c.get("denominator")]
    return [str(x) for x in want if x]


def repair_layer(layer: dict, gdf):
    """`repair: true` on a layer: geo_convert.repair (the one repair path, shared with geo-convert --repair) before anything else looks at the
    geometry. Returns (gdf, note). A repair that moves more than 1 percent of the area is a data problem, not a fix: MAP-DATA-002 blocks (M10)."""
    import geo_convert as gcv
    fixed, note = gcv.repair(gdf)
    detail = note.detail if isinstance(note.detail, dict) else {}
    if detail.get("block"):
        raise PlanError(f"MAP-DATA-002 layer '{layer['id']}': {note.msg} (area change {detail.get('area_change', 0.0) * 100:.3f} percent, "
                        f"over the {dl.REPAIR_AREA_BLOCK * 100:g} percent limit); look at the source geometry rather than drawing the repaired shape", gc.EXIT_LINT)
    return fixed, note


def geo_ops_fixed_ids(ops) -> set:
    """The MAP-DATA ids the layer's ops are the fix for (geo_ops.FIXES): dropped from the input lint, since the op's finding replaces them."""
    if not ops:
        return set()
    import geo_ops
    return geo_ops.fixed_ids(ops)


def load_order(layers: list) -> list[dict]:
    """The spec's layers in the order they must be loaded: a layer named by another layer's ops (`layer:`, `clip_layer:`) loads first; otherwise
    the spec's own order is kept. A cycle is a PlanError (the MapSpec lint reports it as MAP-SPEC-007 before this runs)."""
    by_id = {ly["id"]: ly for ly in layers}
    refs = {ly["id"]: [r for r in ml.op_layer_refs(ly) if r in by_id and r != ly["id"]] for ly in layers}
    cycle = ml.ops_cycle(refs)
    if cycle:
        raise PlanError(f"MAP-SPEC-007: layers' ops depend on each other in a cycle ({' -> '.join(cycle)}); no load order can satisfy them", gc.EXIT_LINT)
    done: list[str] = []

    def add(lid: str):
        if lid in done:
            return
        for r in refs[lid]:
            add(r)
        done.append(lid)

    for ly in layers:
        add(ly["id"])
    return [by_id[i] for i in done]


def ops_dem_resolver(spec: dict, base: Path):
    """The DEM a line_of_sight or viewshed op reads when it names none: the terrain block's file, else a DEM fetched for the sites' window
    (terrain_fetch.dem_for: 3DEP in the United States, Terrarium elsewhere with terrain.terms_acknowledged). -> callable(bounds_wgs84, res_m) -> (path, record)."""
    def resolve(bounds_wgs84, res_m: float = 30.0):
        import map_raster
        import terrain_fetch as tf
        cfg = map_raster.terrain_config(spec)
        src = cfg["source"]
        if src not in tf.SOURCE_NAMES:
            p = Path(src)
            p = p if p.is_absolute() else base / p
            r = tf.dem_for(None, dem_path=str(p), lidar_crs=cfg.get("crs"))
            return r["path"], r["record"]
        if map_raster.offline():
            raise PlanError("offline (GMAP_OFFLINE=1): the op needs a DEM; give `dem: <file>` on the op or terrain.source", gc.EXIT_REFUSED)
        r = tf.dem_for(bounds_wgs84, max(10.0, float(res_m)), src, gc.workdir(create=True), terms_acknowledged=cfg["terms_acknowledged"])
        if not r["ok"]:
            raise PlanError("the op's DEM could not be fetched: " + gc.why_refused(r["findings"]), gc.EXIT_REFUSED)
        return r["path"], r["record"]
    return resolve


def apply_layer_ops(layer: dict, gdf, ctx_layers: dict | None, measure_crs: str | None, spec: dict | None = None, base: Path | None = None):
    """The layer's `ops:` list through geo_ops.apply_ops, after its join and repair. -> (gdf, steps, notes, findings, provenance records).
    Each step is one sentence for the methods page: what the op did, its rows in and out, the CRS it measured in, and the GeoPandas equivalent.
    A measurement that would be made in degrees (MAP-OPS-001) is a plugin defect and an EXIT_RUNTIME; a missing h3 is EXIT_RUNTIME too; a
    usage error in the op (an unknown field, a bad unit) is EXIT_USAGE."""
    import geo_ops
    import hexbin as hb
    lid = layer["id"]
    ops = layer.get("ops") or []
    if not ops:
        return gdf, [], [], [], []
    ctx = geo_ops.Ctx(layers={k: v for k, v in (ctx_layers or {}).items() if k != lid}, layer_id=lid, measure_crs=measure_crs, base=base,
                      dem=ops_dem_resolver(spec or {}, base or Path.cwd()), engine=layer.get("engine"), later=tuple(str(x.get("id")) for x in (spec or {}).get("layers") or [] if x.get("id") not in (ctx_layers or {}) and x.get("id") != lid))
    try:
        gdf, notes, findings = geo_ops.apply_ops(gdf, ops, ctx)
    except geo_ops.MeasureCRSError as ex:
        raise PlanError(f"MAP-OPS-001 layer '{lid}': {ex}", gc.EXIT_RUNTIME)
    except hb.HexbinError as ex:
        raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_RUNTIME)
    except geo_ops.OpsError as ex:
        raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_USAGE)
    steps = []
    for spec, prov in zip(ops, ctx.provenance, strict=True):
        name = prov.get("op") or str(spec.get("op")).lower()
        eq = geo_ops.equivalent(name, dict(spec), prov)["geopandas"]
        where = f" in {prov['measure_crs']}" if prov.get("measure_crs") and name not in ("hexbin",) else ""
        extra = ""
        if prov.get("other_layer"):
            extra += f" against layer '{prov['other_layer']}'"
        if (prov.get("engine") or {}).get("engine") == "duckdb":
            extra += " (run in DuckDB)"
        if prov.get("covered_total") is not None and prov.get("source_total") is not None:
            extra += f"; {prov['covered_total']:,.0f} of {prov['source_total']:,.0f} {prov.get('field') or spec.get('value') or ''} apportioned".rstrip()
        steps.append(f"op {name}{extra}: {prov.get('rows_in', len(gdf))} feature(s) in, {prov.get('rows_out', len(gdf))} out{where}; GeoPandas: {eq}")
    return gdf, steps, list(notes), findings, ctx.provenance


ROLE_KIND = {"points": "point", "proportional": "point", "lines": "line", "polygons": "polygon", "choropleth": "polygon"}


def legend_only(layer: dict) -> bool:
    """1.14.0: `legend: {only: true}`: the layer is keyed in the legend and not drawn (a symbol that appears only in an
    animation drawn over the map, or one explained here and drawn elsewhere). Its filter may keep no feature; its kind comes from its role then."""
    return bool((layer.get("legend") or {}).get("only"))


def numeric_filter(gdf, flt: dict, lid: str, layer: dict, out: dict):
    """5.20.0: `filter: {column, min, max}` keeps the rows whose column reads as a number within the bounds (both inclusive; either may be
    left out). A text column of numbers ("4,808", "4808 m") is read as its leading number; a row with none is left out and counted."""
    import pandas as pd
    col, lo_, hi_ = flt.get("column"), flt.get("min"), flt.get("max")
    if col not in gdf.columns:
        raise PlanError(f"layer '{lid}': filter needs column (one of {', '.join(c for c in gdf.columns if c != gdf.geometry.name)}) and in:, min: or max:", gc.EXIT_USAGE)
    try:
        lo_ = float(lo_) if lo_ is not None else None
        hi_ = float(hi_) if hi_ is not None else None
    except (TypeError, ValueError):
        raise PlanError(f"layer '{lid}': filter {col} min and max are numbers", gc.EXIT_USAGE) from None
    v = gdf[col]
    if not pd.api.types.is_numeric_dtype(v):
        v = v.astype(str).str.replace(",", "", regex=False).str.extract(r"(-?\d+(?:\.\d+)?)", expand=False)
    v = pd.to_numeric(v, errors="coerce")
    keep = v.notna()
    if lo_ is not None:
        keep &= v >= lo_
    if hi_ is not None:
        keep &= v <= hi_
    if not keep.any() and not legend_only(layer):
        raise PlanError(f"layer '{lid}': filter {col} {_bounds_text(lo_, hi_)} keeps no feature", gc.EXIT_USAGE)
    nn = int(v.isna().sum())
    out["steps"].append(f"kept {int(keep.sum())} of {len(gdf)} feature(s) where {col} is {_bounds_text(lo_, hi_)}"
                        + (f"; {nn} with no number in {col} left out" if nn else ""))
    return gdf[keep.to_numpy()].copy()


def _bounds_text(lo_, hi_) -> str:
    if lo_ is not None and hi_ is not None:
        return f"from {lo_:g} to {hi_:g}"
    return f"at least {lo_:g}" if lo_ is not None else f"at most {hi_:g}"


LABEL_WEIGHTS = {"light": 300, "regular": 400, "normal": 400, "medium": 500, "semibold": 600, "semi-bold": 600, "bold": 700}


def label_rows(lb: dict, gdf, lid: str):
    """Which rows of a layer `labels[].where` names, as a mask; the sheet and the page read it alike. A dict is field: value (or a list of values) or
    the layer's own filter form ({column:, in:}), and a list of those; a string is SQL, as a source's `where` is read."""
    import geo_io
    import numpy as np
    wh = lb.get("where")
    keep = np.ones(len(gdf), dtype=bool)
    if not wh:
        return keep
    try:
        if isinstance(wh, dict) and not ("column" in wh and "column" not in gdf.columns):
            for k, v in wh.items():
                if k not in gdf.columns:
                    raise PlanError(f"labels: layer '{lid}': where names the column '{k}', which the layer does not have" + near_column(k, gdf.columns), gc.EXIT_USAGE)
                keep &= gdf[k].astype(str).isin({str(x) for x in (v if isinstance(v, list) else [v])}).to_numpy()
            return keep
        numbered = gdf.assign(_row_=np.arange(len(gdf)))
        if isinstance(wh, (dict, list)):                  # written as the layer's own filter is
            kept = _filter_rows(numbered, wh if isinstance(wh, list) else [wh], {}, lid, {"steps": [], "notes": []})
        else:
            kept = geo_io._post_filter(numbered, str(wh), None, None, [])
        keep[:] = False
        keep[np.asarray(kept["_row_"], dtype=int)] = True
    except PlanError:
        raise
    except Exception as ex:  # noqa: BLE001 - a filter that cannot be read is the person's to fix
        raise PlanError(f"labels: layer '{lid}': where could not be read ({str(ex).splitlines()[0][:160]})", gc.EXIT_USAGE) from None
    return keep


def label_type(lb: dict, tokens: dict, who: str) -> dict:
    """5.27.0 (first pass 41-20): the type a labels entry asks for: {weight: 300..700 or None, color: hex or None}. Station names and town names
    stood in one type and could not be told apart, because labels.weight and labels.color were in the schema and read for one kind of label."""
    w = lb.get("weight")
    if w is not None:
        n = LABEL_WEIGHTS.get(str(w).strip().lower())
        try:
            w = n if n is not None else max(300, min(700, int(round(float(w) / 100.0) * 100)))
        except (TypeError, ValueError):
            raise PlanError(f"{who}: weight '{w}' is not a weight: {', '.join(k for k in LABEL_WEIGHTS if '-' not in k)}, or 300 to 700", gc.EXIT_USAGE) from None
    return {"weight": w, "color": resolve_color(lb["color"], tokens, f"{who} color") if lb.get("color") else None}


def near_column(name, columns) -> str:
    """ "; did you mean 'X'?" for the nearest column, else the columns there are."""
    import spec_gate
    cols = [str(c) for c in columns if str(c) != "geometry" and not str(c).startswith("_")]
    hit = next((c for c in cols if c.casefold() == str(name).casefold()), None) or spec_gate.near(str(name), cols)
    return f"; did you mean '{hit}'?" if hit else f" (it has {', '.join(cols[:12])}{' ...' if len(cols) > 12 else ''})"


def columns_not_there(spec: dict, layers: list) -> list[dict]:
    """5.27.0 (first pass 41-21): every key that takes a column of the layer (`x-column` in the schema) is asked for in the data the layer
    drew: a column that is not there did nothing and said nothing. MAP-SPEC-016 WARN each, with the nearest column."""
    import spec_gate
    by = {l.id: l for l in layers if getattr(l, "gdf", None) is not None}
    rows = [(l, l.spec, "layers.", f"layer '{l.id}': ") for l in by.values()]
    rows += [(by[lb["layer"]], lb, "labels.", f"labels of layer '{lb['layer']}': ") for lb in spec.get("labels") or [] if isinstance(lb, dict) and lb.get("layer") in by]
    out = []
    for path, how in spec_gate.column_keys():
        for l, block, pre, who in rows:
            if not path.startswith(pre):
                continue
            v = block
            for part in path[len(pre):].split("."):
                v = v.get(part) if isinstance(v, dict) else None
            names = list(v) if how == "keys" and isinstance(v, dict) else v if isinstance(v, list) else [v] if isinstance(v, str) else []
            for c in names:
                if isinstance(c, str) and c not in l.gdf.columns:
                    out.append({"id": "MAP-SPEC-016", "severity": "WARN", "layer": l.id,
                                "message": f"{who}{path[len(pre):]} names the column '{c}', which the data does not have, so it does nothing{near_column(c, l.gdf.columns)}"})
    return out


def names_nowhere(spec: dict, tables: dict) -> list[dict]:
    """A `labels[].where` that keeps no feature of its layer names nothing, and says so: MAP-SPEC-016 WARN each. One that cannot be read raises the
    PlanError the drawing would. `tables`: {layer id: its rows}."""
    out = []
    for lb in spec.get("labels") or []:
        gdf = tables.get(lb.get("layer")) if isinstance(lb, dict) and lb.get("where") else None
        if gdf is not None and len(gdf) and not label_rows(lb, gdf, lb["layer"]).any():
            out.append({"id": "MAP-SPEC-016", "severity": "WARN", "layer": lb["layer"],
                        "message": f"labels of layer '{lb['layer']}': where ({_short(lb['where'])}) keeps none of its {len(gdf):,} features, so no name is drawn"})
    return out


def _short(wh) -> str:
    import json
    s = wh if isinstance(wh, str) else json.dumps(wh, ensure_ascii=False)
    return s if len(s) <= 90 else s[:89] + "\u2026"


def _filter_rows(gdf, flts: list, layer: dict, lid: str, out: dict):
    """The layer's `filter:` list, every one applied (an atlas adds its own). 5.23.0: split from postload, so the filters on a column an op
    makes run after the ops."""
    for flt in flts:
        col, vals = flt.get("column"), flt.get("in")
        if vals is None and (flt.get("min") is not None or flt.get("max") is not None):
            # 5.20.0 (run day 2, item 4): a numeric filter, `filter: {column, min, max}` (summits over 4,000 m needed a registered step)
            gdf = numeric_filter(gdf, flt, lid, layer, out)
            continue
        if vals is None and isinstance(flt.get("not_in"), list) and flt["not_in"] and col in gdf.columns:
            # 5.25.17 (run 24, item 70): every building but the churches needed a list of the other 21 kinds; a row with no value is left out
            has = gdf[col].notna() & (gdf[col].astype(str).str.strip() != "")
            keep = has & ~gdf[col].astype(str).str.strip().isin({str(v).strip() for v in flt["not_in"]})
            if not keep.any() and not legend_only(layer) and not flt.get("allow_empty"):
                raise PlanError(f"layer '{lid}': filter {col} not in {flt['not_in']} keeps no feature", gc.EXIT_USAGE)
            out["steps"].append(f"kept {int(keep.sum())} of {len(gdf)} feature(s) where {col} is not {', '.join(map(str, flt['not_in']))}"
                                + (f"; {int((~has).sum())} with no {col} left out" if (~has).any() else ""))
            gdf = gdf[keep].copy()
            continue
        if col not in gdf.columns or not isinstance(vals, list) or not vals:
            raise PlanError(f"layer '{lid}': filter needs column (one of {', '.join(c for c in gdf.columns if c != gdf.geometry.name)}) and a list in: (or not_in:)", gc.EXIT_USAGE)
        want = {str(v) for v in vals}
        bools = [v for v in vals if isinstance(v, bool)]
        if bools:
            # 5.5.0: YAML reads an unquoted false/true (and yes/no) as a boolean; against a text column it is the word that was meant
            want |= {str(v).lower() for v in bools} | {("yes" if v else "no") for v in bools}
            out["notes"].append(f"filter {col}: {', '.join(str(v).lower() for v in bools)} read as YAML true/false; compared as the word too (quote it to be sure)")
        if str(gdf[col].dtype) == "bool":
            keep = gdf[col].isin([v for v in vals if isinstance(v, bool)] + [str(v).lower() == "true" for v in vals if str(v).lower() in ("true", "false")])
        else:
            keep = gdf[col].astype(str).isin(want) | gdf[col].astype(str).str.lower().isin({w.lower() for w in want if w.lower() in ("true", "false", "yes", "no")})
        # 5.23.0 (cold read of the golden schematic): `allow_empty: true` lets a filter keep nothing (a schematic's interchanges where no two
        # lines meet)
        if not keep.any() and not legend_only(layer) and not flt.get("allow_empty"):
            raise PlanError(f"layer '{lid}': filter {col} in {vals} keeps no feature", gc.EXIT_USAGE)
        out["steps"].append(f"kept {int(keep.sum())} of {len(gdf)} feature(s) where {col} is {', '.join(map(str, vals))}")
        gdf = gdf[keep].copy()
    return gdf


def postload(layer: dict, gdf, base: Path, ctx_layers: dict | None = None, measure_crs: str | None = None, spec: dict | None = None):
    """Table join, then the layer's ops, then coordinate reduction, then sector wedges, in that order: an op works on the joined attributes,
    and wedges are drawn from the already-reduced positions. `ctx_layers` holds the other layers already loaded (by id) for the ops."""
    out = {"steps": [], "notes": [], "findings": [], "privacy": None, "join": None, "wedges": None, "table_sha256": None, "ops": [], "op_notes": []}
    lid = layer["id"]
    flts = layer.get("filter")
    flts = [flts] if isinstance(flts, dict) else list(flts or [])
    after_ops = []
    if layer.get("ops"):
        # 5.23.0 (map-types spec T9): a filter on a column the layer's ops make (an atlas by time over a space-time cube's stc_start) is
        # applied to what the ops made, after them
        after_ops = [f_ for f_ in flts if isinstance(f_, dict) and f_.get("column") and f_.get("column") not in gdf.columns]
        flts = [f_ for f_ in flts if f_ not in after_ops]
    if flts and {"name", "name_en"} <= set(gdf.columns):
        # 5.25.13 (run 20, issue 60-34): an atlas page keeps the English names of the whole data, so a realm absent from this page is
        # keyed in English too (display.key)
        gdf.attrs["name_gloss"] = {str(o): str(e).strip() for o, e in zip(gdf["name"], gdf["name_en"]) if isinstance(e, str) and e.strip()}
    gdf = _filter_rows(gdf, flts, layer, lid, out)
    if layer.get("join"):
        import table_join as tj
        try:
            gdf, steps, notes, fs, rep, sha = tj.apply_spec(gdf, layer["join"], base, lid, numeric=join_numeric(layer), engine=layer.get("engine"))
        except tj.JoinError as ex:
            out_f = {"id": ex.fid, "severity": "BLOCK", "message": f"layer '{lid}': {ex}", "detail": None}
            raise PlanError(f"{out_f['id']} {out_f['message']}", gc.EXIT_LINT)
        out["steps"] += steps
        out["notes"] += notes
        out["findings"] += fs
        out["join"], out["table_sha256"] = rep, sha
    if layer.get("ops"):
        gdf, steps, notes, fs, prov = apply_layer_ops(layer, gdf, ctx_layers, measure_crs, spec=spec, base=base)
        out["steps"] += steps
        out["notes"] += notes
        out["op_notes"] += [f"layer '{lid}': {n}" for n in notes]
        out["findings"] += fs
        out["ops"] = prov
        if after_ops:
            gdf = _filter_rows(gdf, after_ops, layer, lid, out)
            if len(gdf) == 0 and any(f_.get("allow_empty") for f_ in after_ops) and layer.get("draw", True) is not False:
                layer["draw"] = False                     # 5.23.0: a filter allowed to keep nothing leaves a layer not drawn, not a blocked map
                out["notes"].append(f"layer '{lid}': its filter keeps no feature, so it is not drawn")
        import space_time as _stc                         # 5.23.0 (map-types spec T9): the key's time axis
        _stc.after_ops(layer, prov)
        carto = next((o for o in layer["ops"] if isinstance(o, dict) and str(o.get("op")).lower() == "cartogram"), None)
        if carto is not None and not (layer.get("legend") or {}).get("note"):
            # 5.21.0 (map-types spec T1): the key says what an area's size shows, since it is no longer ground
            import cartogram as cg
            what = cg.size_words(layer, carto)
            layer.setdefault("legend", {})["note"] = cg.size_note(carto, what)
        import map_types
        map_types.after_ops(layer, prov)                 # 5.23.0 (map-types spec T3 to T7): what the new ops' results need to read
        if len(gdf) == 0 and layer.get("draw", True) is not False:
            out["findings"].append({"id": "MAP-OPS-003", "severity": "BLOCK", "detail": {"rows_out": 0},
                                    "message": f"layer '{lid}': nothing is left after its ops ({', '.join(str(o.get('op')) for o in layer['ops'])}); a drawn layer cannot be empty. "
                                               "Check the clip or join layer lies in the same place, the distance and the predicate (a helper layer, draw: false, may be empty)"})
    if layer.get("centroids"):
        gdf = gdf.copy()
        gdf.geometry = gk.inside_points(gdf)
        out["steps"].append("each area is drawn as a point inside it (symbols sized by value)")
    if layer.get("privacy"):
        import site_privacy as sp
        try:
            gdf, steps, notes, fs, rec = sp.apply(gdf, layer["privacy"], lid)
        except sp.PrivacyError as ex:
            raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_USAGE)
        out["steps"] += steps
        out["notes"] += notes
        out["findings"] += fs
        out["privacy"] = rec
        sp.say_in_key(layer, spec)
    if layer.get("wedges"):
        import telecom_geo as tg
        w = layer["wedges"]
        try:
            df = gk.measure(gdf, "EPSG:4326")
            import pandas as pd
            tab = pd.DataFrame(df.drop(columns=df.geometry.name))
            tab["lon"], tab["lat"] = df.geometry.x.to_numpy(), df.geometry.y.to_numpy()
            if w.get("azimuth") and w["azimuth"] != "azimuth":
                tab = tab.rename(columns={w["azimuth"]: "azimuth"})
            if isinstance(w.get("beamwidth"), str) and w["beamwidth"] != "beamwidth":
                tab = tab.rename(columns={w["beamwidth"]: "beamwidth"})
            fixed_bw = None if isinstance(w.get("beamwidth"), str) else (float(w["beamwidth"]) if w.get("beamwidth") else None)
            rf = w.get("radius_field")
            if rf and rf not in tab.columns:
                raise ValueError(f"radius_field '{rf}' is not a column of the layer")
            gdf, wfs = tg.make_wedges(tab, radius_m=float(w.get("radius_m", tg.DEFAULT_RADIUS_M)), beamwidth=fixed_bw, radius_field=rf)
        except (ValueError, AttributeError) as ex:
            raise PlanError(f"layer '{lid}': wedges: {ex}", gc.EXIT_USAGE)
        out["wedges"] = {"sectors": int(len(gdf)), "radius_m": float(w.get("radius_m", tg.DEFAULT_RADIUS_M)), "radius_field": rf}
        rad = (f"radius from '{rf}' ({out['wedges']['radius_m']:g} m where it is empty)" if rf else f"radius {out['wedges']['radius_m']:g} m")
        out["steps"].append(f"{len(gdf)} sector wedge(s) drawn from site positions: {rad}, azimuth and beamwidth from the table (display geometry, not coverage)")
        out["notes"].append(tg.WEDGE_NOTE)
        out["findings"] += wfs
    return gdf, out


def time_window(gdf, ly: dict, lid: str):
    """1.0.0 (TODO M15): `time: {at: 2026-06, cumulative: true}` with the layer's `time_field`: only the features of that period (or, cumulative,
    of every period up to it), read with the same period rules as the atlas and the web time slider. -> (gdf, note)."""
    import timekeys as tk
    t = ly["time"]
    fld = ly.get("time_field")
    if not fld or fld not in gdf.columns:
        raise PlanError(f"layer '{lid}': time.at needs the layer's time_field (a column of dates, years or periods)", gc.EXIT_USAGE)
    unit = str(t.get("unit") or "auto")
    try:
        per = tk.periods(gdf[fld].tolist(), unit, order=ly.get("time_order"))
        wp = tk.periods([t["at"]], per.unit, order=ly.get("time_order"))
        want = wp.keys[0]
    except (tk.TimeError, IndexError) as ex:
        raise PlanError(f"layer '{lid}': time.at '{t['at']}': {ex}", gc.EXIT_USAGE)
    if want is None:
        raise PlanError(f"layer '{lid}': time.at '{t['at']}' is not a {per.word}", gc.EXIT_USAGE)
    cum = bool(t.get("cumulative", False))
    keep = per.upto(want) if cum else per.at(want)
    import numpy as np
    out = gdf[np.asarray(keep, bool)].copy()
    lab = per.labels.get(want) or wp.label(want)
    if not len(out):
        raise PlanError(f"layer '{lid}': no feature of '{fld}' is " + ("in or before " if cum else "in ") + lab, gc.EXIT_USAGE)
    return out, (f"time: {len(out):,} of {len(gdf):,} features, " + (f"everything up to and including {lab}" if cum else f"those of {lab}")
                 + f" ('{fld}')")


def draft_latest_period(gdf, ly: dict, lid: str):
    """5.23.3: a draft's layer with a time field and no time.at, at its latest period. -> (gdf, note)."""
    import timekeys as tk
    fld = ly.get("time_field")
    try:
        per = tk.periods(gdf[fld].tolist(), str((ly.get("time") or {}).get("unit") or "auto"), order=ly.get("time_order"))
        keys = [k for k in per.keys if k is not None]
        if len(set(keys)) < 2:
            return gdf, None
        order = list(per.order or [])
        last = max(set(keys), key=(lambda k: order.index(k)) if order and all(k in order for k in set(keys)) else (lambda k: k))
    except Exception:  # noqa: BLE001 - periods that cannot be read: the draft shows them all, as before
        return gdf, None
    import numpy as np
    keep = np.asarray(per.at(last), bool)
    lab = per.labels.get(last) or str(last)
    n = len(set(keys))
    return gdf[keep].copy(), (f"draft: layer '{lid}' drawn at its latest {per.word} ({lab}) of {n}; the atlas by time, the page's slider "
                              f"or time.at shows the others")


HEX_FEATURES_PER_CELL = 4.0     # `resolution: auto` on a map: cells average about this many features, so a count map has classes to show


def map_hex_resolution(gdf) -> tuple[int, str]:
    """The H3 resolution a `hexbin: {resolution: auto}` map layer gets: the one whose cells would average about HEX_FEATURES_PER_CELL features
    over the data's extent (nearest in log area), never finer than hexbin.auto_resolution's pick for that extent (which aims at a few hundred to
    a few thousand cells and is right for a file, not for a map of 200 points where every point would be its own cell). -> (resolution, why)."""
    import math
    import hexbin as hb
    g = gk.lonlat(gdf)
    minx, miny, maxx, maxy = gk.box_of(g) or (math.nan,) * 4
    n = int(len(g))
    finest = hb.auto_resolution(hb._extent_km(g))
    if n < 2 or not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
        return finest, "chosen from the data extent"
    lat = math.radians((miny + maxy) / 2)
    w_km = max((maxx - minx) * 111.32 * math.cos(lat), 0.5)
    h_km = max((maxy - miny) * 110.57, 0.5)
    want = HEX_FEATURES_PER_CELL * w_km * h_km / n            # km2 per cell
    areas = [2.598 * e * e for e in hb.EDGE_KM]
    res = min(range(16), key=lambda r: abs(math.log(areas[r]) - math.log(want)))
    res = min(res, finest)
    return res, f"chosen for the map: about {HEX_FEATURES_PER_CELL:g} features per cell over the {w_km:,.0f} by {h_km:,.0f} km extent (resolution {res})"


def _fmt_km(km: float) -> str:
    """0.53 -> '530 m', 1.407 -> '1.4 km', 26.07 -> '26 km'."""
    if km < 1:
        return f"{km * 1000:.0f} m"
    return f"{km:.2g} km" if km < 10 else f"{km:,.0f} km"


def aggregate_layer(layer: dict, gdf, measure_crs: str | None) -> tuple[object, dict]:
    """A `role: hexbin`, `heat` or `grid` layer: its points (or a point inside each other feature) counted into H3 hexagons or square cells
    through the geo_ops `hexbin` / `grid` op. -> (cells, info) where info names the value field the map classes (`count`, or `<value>_<agg>`),
    the cell shape, the legend title and note, and the op's provenance record. `heat` is hexbin at automatic resolution with a count: hex density,
    never a kernel density surface (a KDE's bandwidth is a choice the reader cannot see; a cell count is a number they can check)."""
    import geo_ops
    import hexbin as hb
    lid, role = layer["id"], layer["role"]
    basis = None
    if role in ("hexbin", "heat"):
        p = dict(layer.get("hexbin") or {})
        if role == "heat":
            p = {"resolution": "auto", "agg": "count"}
        res = p.get("resolution", "auto")
        if res in (None, "auto"):
            res, basis = map_hex_resolution(gdf)
        spec = {"op": "hexbin", "resolution": res, "agg": p.get("agg", "count"), "min_count": int(p.get("min_count", 1))}
        if p.get("value"):
            spec["value"] = p["value"]
    else:
        p = dict(layer.get("grid") or {})
        if p.get("size") is None:
            raise PlanError(f"layer '{lid}': role grid needs grid: {{size: <distance with units>}}", gc.EXIT_USAGE)
        spec = {"op": "grid", "shape": "square", "size": p["size"], "agg": p.get("agg", "count"), "min_count": int(p.get("min_count", 1))}
        for k in ("units", "value", "extent"):
            if p.get(k) is not None:
                spec[k] = p[k]
    ctx = geo_ops.Ctx(layer_id=lid, measure_crs=measure_crs, engine=layer.get("engine"))
    try:
        cells, notes, findings = geo_ops.apply_ops(gdf, [spec], ctx)
    except geo_ops.MeasureCRSError as ex:
        raise PlanError(f"MAP-OPS-001 layer '{lid}': {ex}", gc.EXIT_RUNTIME)
    except hb.HexbinError as ex:
        raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_RUNTIME)
    except geo_ops.OpsError as ex:
        raise PlanError(f"layer '{lid}': {ex}", gc.EXIT_USAGE)
    if len(cells) == 0:
        raise PlanError(f"layer '{lid}': no cell holds a feature (the layer has {len(gdf)} feature(s); min_count {spec['min_count']})", gc.EXIT_USAGE)
    prov = ctx.provenance[0]
    if basis:
        prov["resolution_basis"] = basis
    agg, val = spec["agg"], spec.get("value")
    vf = "count" if agg == "count" else f"{val}_{agg}"
    if vf not in cells.columns:
        raise PlanError(f"layer '{lid}': the aggregation made no '{vf}' field (fields: {', '.join(c for c in cells.columns if c != cells.geometry.name)})", gc.EXIT_RUNTIME)
    what = lg._layer_title(layer) if agg == "count" else f"{agg.capitalize()} {val}"
    if spec["op"] == "hexbin":
        res = int(prov.get("resolution", 0))
        edge_km = hb.EDGE_KM[res]
        title = f"{what} per hex (about {_fmt_km(2 * edge_km)} across)"
        note = lg.blank_cell(spec, agg)
        info = {"shape": "hexagon", "resolution": res, "edge_km": edge_km, "cells": int(len(cells)), "value_field": vf, "agg": agg, "value": val,
                "title": title, "note": note, "equivalent": geo_ops.equivalent("hexbin", spec, prov)["geopandas"]}
        step = f"{len(gdf)} feature(s) counted into {len(cells)} H3 hexagon(s) at resolution {res} (edge about {_fmt_km(edge_km)}); the map classes `{vf}` per cell"
    else:
        size_m = float(prov.get("size_m") or 0)
        side = _fmt_km(size_m / 1000.0)
        title = f"{what} per {side} cell"
        note = lg.blank_cell(spec, agg)
        info = {"shape": "square", "size_m": size_m, "cells": int(len(cells)), "value_field": vf, "agg": agg, "value": val, "title": title, "note": note,
                "equivalent": geo_ops.equivalent("grid", spec, prov)["geopandas"]}
        step = f"{len(gdf)} feature(s) counted into {len(cells)} square cell(s) of {side} laid in {prov.get('measure_crs')}; the map classes `{vf}` per cell"
    info.update({"op": spec, "provenance": prov, "notes": list(notes), "findings": list(findings), "step": step})
    return cells, info


def _agg_spec(ly: dict, info: dict, cells=None, look: str | None = None) -> dict:
    """The layer spec as the planner, the legend and the lints read an aggregated layer: the cells' value field, a sequential classification of
    round-number classes unless the spec says otherwise, and a legend title that names the cell size (the spec's own title wins)."""
    import classify
    if look == "classic":                                      # the classic look keeps its own even classes and note
        cells, info["note"] = None, f"H3 resolution {info['resolution']}; hex edge about {_fmt_km(info['edge_km'])}" if info.get("resolution") is not None else None
    own = ly.get("legend") or {}
    legend = {"title": info["title"], **own, **({"note": own.get("note") or info["note"]} if info.get("note") else {})}
    return {**ly, "value_field": info["value_field"], "classification": classify.of_an_aggregate(ly.get("classification") or {}, info, cells), "legend": legend}


# ---------------------------------------------------------------------------------------------------------------- main
DIRECT_FIELD = "_gm_direct"
DIRECT_MAX_CATEGORIES = 8


def apply_direct_labels(plan: Plan) -> None:
    """1.22.0: a line or a category the map can name in place is named on the map and leaves the legend, so the key holds only what cannot
    be read off the drawing. Asked for with `elements.legend: {direct: auto}` (every layer that qualifies) or a layer's own
    `legend: {direct: true}`; `legend: {direct: false}` keeps a layer in the key.

    What qualifies: a line layer with one symbol or up to DIRECT_MAX_CATEGORIES categories (each named once, along its longest line that has
    room); an area layer with one symbol or categories (each named in its largest area); a point layer only when every name belongs to one
    point. A layer with numeric classes always keeps its key, and so does a layer the spec already labels. The label engine places these
    names first; a name that finds no room is reported (MAP-STORY-007) and build_map draws the map again with that layer back in the key."""
    els_lg = (plan.spec.get("elements") or {}).get("legend") or {}
    default = els_lg.get("direct") in ("auto", True)
    labelled = {str(lb.get("layer")) for lb in (plan.spec.get("labels") or []) if isinstance(lb, dict)}
    for l in plan.layers:
        lgd = (l.spec or {}).get("legend") if isinstance((l.spec or {}).get("legend"), dict) else {}
        own = lgd.get("direct")
        blk = l.legend_block
        if own is False or not (own is True or default) or not isinstance(blk, dict) or l.role in ("context", "contour", "hillshade", "raster"):
            continue
        why = None
        cat = l.cls is not None and getattr(l.cls, "kind", None) == "categorical"
        items = blk.get("items") or []
        if l.id in labelled:
            why = "the spec already labels it"
        elif l.kind not in ("line", "polygon", "point") or not len(l.gdf):
            why = "it has nothing to name"
        elif l.cls is not None and not cat:
            why = "numeric classes need their key"
        elif blk.get("kind") not in ("lines", "points", "polygons", "categories", "classes", "status") or not items:
            why = "its key is not a list of names"
        elif cat and (l.cls.k > DIRECT_MAX_CATEGORIES or len(l.cls.assigned) != len(l.gdf)):
            why = f"more than {DIRECT_MAX_CATEGORIES} categories"
        elif not cat and len(items) != 1:
            why = "its key has more than one entry"
        if why is None:
            if cat:
                asg = np.asarray(l.cls.assigned)
                texts = np.array([l.cls.labels[int(a)] if int(a) >= 0 else None for a in asg], dtype=object)
            else:
                texts = np.array([str(items[0].get("label") or blk.get("title") or l.title)] * len(l.gdf), dtype=object)
            if l.kind == "polygon":                       # one name per category, in its largest area
                area = l.gdf.geometry.area.to_numpy()
                keep = np.zeros(len(texts), dtype=bool)
                for tx in {t for t in texts if t is not None}:
                    idx = np.where(texts == tx)[0]
                    keep[idx[int(np.argmax(area[idx]))]] = True
                texts = np.where(keep, texts, None)
            elif l.kind == "point":
                names_ = [t for t in texts if t is not None]
                if len(names_) != len(set(names_)):
                    why = "a name would belong to more than one point"
        if why is not None:
            if own is True:
                plan.notes.append(f"layer '{l.id}': legend.direct was asked for, but {why}; it stays in the legend")
            continue
        l.direct_texts, l.direct_block, l.legend_block = texts, blk, None
        plan.direct_labels.append({"layer": l.id, "field": DIRECT_FIELD, "direct": True})
        plan.notes.append(f"layer '{l.id}': named on the map ({', '.join(sorted({str(t) for t in texts if t is not None})[:6])}) and left out of the legend "
                          "(legend.direct)")


def foreign_keys(spec: dict, ly: dict) -> set[str]:
    """3.7.0 (B7): columns of this layer that hold another layer's key, so repeats in them are by design: every other layer's id_field, the
    strip's join column, the layer's own join keys, and any it lists itself (foreign_keys:)."""
    out = {str(x) for x in (ly.get("foreign_keys") or [])}
    for other in spec.get("layers") or []:
        if other is not ly and other.get("id_field"):
            out.add(str(other["id_field"]))
    j = ly.get("join") or {}
    for k in ("key", "left"):
        if isinstance(j.get(k), str):
            out.add(j[k])
    st = (spec.get("elements") or {}).get("strip") or {}
    if (st.get("stack") or {}).get("layer") == ly.get("id") and (st.get("stack") or {}).get("join"):
        out.add(str(st["stack"]["join"]))
    return out


def layer_autos(spec: dict) -> dict:
    """5.24.0 (spec one-contract W4; audit PS-11): a data layer's defaults written out as `auto` (policy.yaml layer_defaults: `palette:
    auto`, `classification.classes: auto`) are the defaults themselves, so they are taken out where the MapSpec is loaded, before the
    rules and the lint read it: `classes: auto` ended the plan in an uncaught ValueError and `palette: auto` (loaded as {name: auto}) was
    refused by MAP-SPEC-003 or put back as a deviation. Another key of the block (`palette: {name: auto, reverse: true}`) is kept."""
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict):
            continue
        p = ly.get("palette")
        if isinstance(p, str) and p.strip().lower() == "auto":
            ly.pop("palette")
        elif isinstance(p, dict) and str(p.get("name") or "").strip().lower() == "auto":
            rest = {k: v for k, v in p.items() if k != "name"}
            if rest:
                ly["palette"] = rest
            else:
                ly.pop("palette")
        class_colours.palette_colors(ly)
        c = ly.get("classification")
        if isinstance(c, dict) and str(c.get("classes") or "").strip().lower() == "auto":
            c = ly["classification"] = {k: v for k, v in c.items() if k != "classes"}
        if isinstance(c, dict) and isinstance(c.get("colors"), dict):
            ly["classification"] = colors_by_value(c)
    return spec


def colors_by_value(c: dict) -> dict:
    """`classification.colors: {value: colour}`, the shape `labels` takes, as the list the drawing reads: in the order of `order` when it is
    given (a class with no colour keeps the ramp's, null), else the mapping's own order becomes the order. The mapping passed `set` and stopped
    the draft with "class color: '0.0' is not one of the brand's colors". A code is one however it is written: 0, '0' and 0.0."""
    from display.classes import catkey
    by = {catkey(k): v for k, v in c["colors"].items()}
    order = c.get("order") if isinstance(c.get("order"), list) and c["order"] else None
    if order is None:
        order = list(c["colors"])
    return {**c, "order": order, "colors": [by.get(catkey(v)) for v in order]}


def prepare(spec_path, *, mode: str | None = None, brand: str | None = None, template: str | None = None, spec_edit=None, use_tiles: bool = True, classic_layout: bool = False,
            window: tuple | None = None, direct_labels: bool = True, rules: bool = True, keep_hidden: bool = False) -> Plan:
    """5.25.9: `keep_hidden=True` keeps a `visible: false` layer in the plan (a web page lists it switched off; a QGIS project keeps it
    unchecked); a print map leaves it off.
    1.22.0: `direct_labels=False` keeps every layer in the legend (a web page and a slide draw their own keys from the blocks).
    `spec_edit(spec)` may adjust the loaded spec in memory (the web page turns the static scale bar off); the file is never changed.
    1.21.0: `window` (display CRS) widens the window rasters and the ground are read for: build_map passes the frame the fit
    chose when it left the first window.
    5.24.0 (spec one-contract W4; audits BLD-12, RM-08, RM-09): the standing rules (policy.on_build: the intent's settings, the deviations
    table and, on the road, every unexplained deviation put back) are applied here, to every plan made from a MapSpec file, on the MapSpec
    as its file has it and before `spec_edit`: a slide's picture, a detail inset, a story chapter's picture and an events plan were
    planned with none, because each builder had to remember the call. The record is `plan.policy`. A `spec_edit` that calls
    policy.on_build itself (build_map's wrapper) gets this same record and nothing is applied twice. `rules=False` is for a caller that
    plans a file it wrote itself from a MapSpec the rules already ran on (a sheet's panel files)."""
    spec_path = Path(spec_path)
    spec = gc.load_mapspec(spec_path)
    gc.note_spec_folder(spec_path)                        # 1.14.0: a cache prepared beside the MapSpec is found from any folder
    layer_autos(spec)
    pol = _policy.for_plan(spec) if rules else None
    try:
        if spec_edit:
            spec_edit(spec)
    finally:
        if rules:
            _policy.end_plan(spec)
    import map_types
    map_types.extra_layers(spec)                          # 5.23.0 (map-types spec T3): an interpolated surface draws its samples too
    import schematic as _sch                              # 5.23.0 (map-types spec T8): a schematic's stations, small print and inset
    sch_notes = _sch.prepare_spec(spec)
    findings: list[dict] = []
    findings += ml.lint_spec(spec)
    if ml.worst(findings):
        raise PlanError("the MapSpec has blocking problems:\n" + "\n".join(f"  {f['id']} {f['message']}" for f in findings if f["severity"] == "BLOCK"), gc.EXIT_LINT)
    manifest = gc.build_manifest()
    try:
        r = bl.resolve(manifest, spec.get("brand"), brand)
    except bl.BrandError as ex:
        raise PlanError(str(ex), gc.EXIT_REFUSED)
    slug = r["brand"]
    pack = bl.load_pack(slug)
    findings += list(r.get("findings") or []) + bl.edit_findings(manifest)    # 3.7.0 (Part D): a default not found here; an edited shipped brand
    import map_look
    look, look_why = map_look.resolve(spec)              # 0.22.0: auto resolves to a named look from the map's main data
    if look == "dark" and not mode:
        mode = THEME_MODES["dark"]                        # the dark look is a dark ground (an explicit --theme still wins)
    import map_style                                      # 1.4.0 (R2-PACK): the pack sets the base tokens and the type; fixed for this build
    if not mode and map_style.dark_ground_asked(spec):
        mode = THEME_MODES["dark"]                        # 5.23.0 (map-types spec T4): a dark-ground pack (firefly) draws in the dark theme
    mode = mode or theme_mode(spec)
    try:
        style, base_tokens, style_notes = map_style.resolve_for_plan(spec, pack, mode)
    except map_style.StyleError as ex:
        raise PlanError(f"{ex.rule}: {ex}", gc.EXIT_LINT)
    tokens = map_style.after_look(style, map_look.apply_tokens(base_tokens, look))      # 0.17.0: generated ramps and the categorical order (auto)
    if isinstance(tokens, dict) and "emphasis" in tokens and "accent" not in tokens:
        tokens = {**tokens, "accent": tokens["emphasis"]}        # 4.1.0: @brand.accent is emphasis; the plan's own tokens say so too
    import style_lint
    findings += style_lint.lint_palette(style, pack["tokens"]["modes"])     # MAP-STYLE-005: the pack's colours for this brand
    tpl_value = template or spec.get("template") or default_template()
    tpl_auto = tpl_value == "auto"                       # 1.5.0 (R3-UNITS): Letter or A-series by the country under the map, chosen once the extent is known
    tpl_shape = tpl_value if isinstance(tpl_value, str) and tpl_value in SHAPE_AUTO else None     # 2.6.0 (V-04): portrait, square or landscape by the region's shape
    if tpl_shape:
        tpl_value = SHAPE_AUTO[tpl_shape][-1][1]          # a provisional sheet; the real one is chosen once the extent is known
    if tpl_auto:
        tpl_value = str((pack.get("pack") or {}).get("default_template") or default_template())
    try:
        tpl_name = lo.template_label(tpl_value)              # a custom sheet goes by custom-<w>x<h>mm (M16)
        tpl = lo.apply_layout(lo.load_template(tpl_value), spec, classic_layout)
    except lo.LayoutError as ex:
        raise PlanError(str(ex), gc.EXIT_LINT)
    base = spec_path.parent
    crs_spec = spec.get("crs") or {}
    import interrupted as _cut                             # 3.7.0 (C5): crs: {display: spilhaus | goode} by name
    if _cut.named(crs_spec.get("display")):
        if str(crs_spec.get("display")).lower() == "spilhaus" and _cut.proj_ok():
            raise PlanError(f"MAP-CRS-012: {_cut.proj_ok()}; run map-doctor --fix", gc.EXIT_LINT)
        crs_spec = dict(crs_spec, display=_cut.named(crs_spec["display"]))
    if crs_spec.get("display") not in (None, "", "auto") and str(crs_spec["display"]).lower() != "route" and (_why := ce.unreadable(crs_spec["display"])):
        raise PlanError(f"crs.display: {_why}", gc.EXIT_USAGE)
    measure_crs = str(crs_spec["measure"]).strip() if crs_spec.get("measure") else None
    plans: dict[str, LayerPlan] = {}
    loaded: dict[str, object] = {}            # each layer's frame after its own steps, by id: what another layer's ops see (M11)
    used_by: dict[str, list[str]] = {}
    for ly in map(lg.on_off, spec["layers"]):
        for ref in ml.op_layer_refs(ly):
            used_by.setdefault(ref, []).append(ly["id"])
    pre_notes: list[str] = []                 # notes made before the Plan exists (a layer repair, an op); appended to plan.notes below
    pre_notes += sch_notes
    _BUILD.clear()                            # 2.6.0: the region resolved once (G-01) and the map frame, for the H3 source and the extent
    if spec.get("region"):
        import region as region_mod
        try:
            _BUILD["region"] = region_mod.resolve(spec["region"], base)
        except region_mod.RegionError as ex:
            raise PlanError(f"{ex.rule}: {ex}", ex.code) from None
        pre_notes += _BUILD["region"].notes
        _BUILD.setdefault("findings", []).extend(getattr(_BUILD["region"], "findings", None) or [])   # 3.4.0: MAP-REG-004
        if "region" not in {ly.get("id") for ly in spec["layers"]}:
            loaded["region"] = _BUILD["region"].gdf()      # `ops: [{op: clip, layer: region}]` clips any layer to the region
    fr = tpl.get("map_full") or tpl.get("map") or {}
    if fr.get("w") and fr.get("h"):
        _BUILD["frame_mm"] = (float(fr["w"]), float(fr["h"]))
    missing = uncached_ref_layers(spec)       # 2.1.0: every uncached library layer named at once, before any is read
    if missing:
        raise PlanError(uncached_message(missing), gc.EXIT_REFUSED)
    import map_sources                        # M13: library service layers load after the layers their window is fitted to
    lg.SAID.set(spec_texts(spec))                       # how the map's own words write a short name (RER)
    for ly in map_sources.defer(load_order(spec["layers"]), spec):     # a layer named by another layer's ops loads first
        lid = ly["id"]
        draw = ly.get("draw", True) is not False
        if ly["role"] in RASTER_ROLES:        # read for the map's window once the extent is known (map_raster.prepare, M12)
            plans[lid] = raster_layer_plan(ly, base)
            # 5.27.0 (first pass 71-51): draw: false (and visible: false on paper) was read for vector layers only, so the elevation raster an
            # op measures was painted over the map and keyed
            plans[lid].draw = draw and (keep_hidden or ly.get("visible", True) is not False)
            continue
        gdf, entry, assumed, io_notes, cap = load_source(ly, base, window=lambda ly=ly: map_sources.window(spec, tpl, ly, loaded, base))
        gdf = gc.composed_columns(gdf)
        if entry and not cap:
            gdf, clip_note = clip_ref_points(gdf, entry, spec, tpl)
            if clip_note:
                pre_notes.append(f"layer '{lid}': {clip_note}")
        repair_note = None
        if ly.get("repair"):
            gdf, repair_note = repair_layer(ly, gdf)
            pre_notes.append(f"layer '{lid}': {repair_note.msg}")
        gdf, post = postload(ly, gdf, base, ctx_layers=loaded, measure_crs=measure_crs, spec=spec)
        draw = draw and ly.get("draw", True) is not False   # 5.23.0: a filter allowed to keep nothing turns its layer into a helper
        if ly.get("visible", True) is False and draw and not keep_hidden:
            # 5.25.9 (run 17, item 51, issue bj): visible: false (a page's layer that opens switched off) was drawn on the print map and in its key;
            # paper has no switch, so the layer is left off and said
            draw = False
            pre_notes.append(f"layer '{lid}': visible: false, so the print map leaves it off (a web page lists it, switched off)")
        los_defaults(ly, gdf, post["ops"])
        density_labels(ly, post["ops"])
        pre_notes += _sch.line_colours(spec, ly, gdf, tokens)     # 5.23.0 (cold read of the golden schematic): the Red line in red
        pre_notes += post["op_notes"]
        role = ly["role"]
        agg_info = None
        layer_spec = ly
        if role in AGG_ROLES:
            if not draw:
                raise PlanError(f"layer '{lid}': a {role} layer is drawn from its cells; a helper (draw: false) keeps its points, so give it role points", gc.EXIT_USAGE)
            gdf, agg_info = aggregate_layer(ly, gdf, measure_crs)
            if role == "heat":
                pre_notes.append(f"layer '{lid}': heat maps are drawn as hex density (H3 cells at automatic resolution, one count per cell), not as a kernel density surface; role hexbin with a `hexbin:` block sets the resolution")
            role = "grid" if role == "grid" else "hexbin"
            layer_spec = _agg_spec(ly, agg_info, gdf, look)
            pre_notes += [f"layer '{lid}': {n}" for n in agg_info["notes"]]
            post["findings"] += agg_info["findings"]
        gdf, unpacked = unpack_collections(gdf)
        kind = geom_kind(gdf) if len(gdf) or not legend_only(ly) else ROLE_KIND.get(role, "point")
        gdf, dropped = keep_kind(gdf, kind)
        if role in ("proportional", "charts") and kind == "polygon" and len(gdf):          # 5.23.0: charts too (map-types spec T2)
            # 5.20.0 (run day 1, item 3): a proportional layer of areas (countries counted) drew no circle: the highlighted polygons filled
            # solid while the key showed circles. The circles stand at each area's inside point (of its largest part), as the web page does
            gdf, kind = inside_points(gdf), "point"
            pre_notes.append(f"layer '{lid}': proportional circles drawn at the inside point of each area ({len(gdf)}); a polygons layer draws the areas themselves")
        time_note = None
        if isinstance(ly.get("time"), dict) and ly["time"].get("at") is not None:
            gdf, time_note = time_window(gdf, ly, lid)          # 1.0.0 (TODO M15): one period (or everything up to it) on a single map
        elif os.environ.get("GMAP_DRAFT_LATEST_PERIOD") == "1" and ly.get("time_field") in gdf.columns and len(gdf):
            # 5.23.3 (run day 9, item 26): the draft of a layer with a time field drew every period on top of each other (five centuries of
            # realms as one dark brown) and named none; it is drafted at its latest period, and the note says so
            gdf, time_note = draft_latest_period(gdf, ly, lid)
        if role == "choropleth" and kind != "polygon":
            raise PlanError(f"layer '{lid}': a choropleth needs polygons, but this layer holds {kind}s", gc.EXIT_USAGE)
        cls_ = layer_spec.get("classification") if isinstance(layer_spec.get("classification"), dict) else {}
        vf_ = layer_spec.get("value_field") or cls_.get("field")      # 5.25.11 (run 17, issue q): classification.field was read nowhere
        if cls_.get("field") and layer_spec.get("value_field") and str(cls_["field"]) != str(layer_spec["value_field"]) and str(cls_["field"]) in gdf.columns:
            # 5.25.13 (run 20, issue 60-29): compose wrote value_field: period, the person set classification.field: name, and the realms
            # were coloured by period with no word; the classification's own field is the later choice and wins, and the plan says so
            vf_ = str(cls_["field"])
            pre_notes.append(f"layer '{lid}': classified by classification.field '{vf_}', not value_field '{layer_spec['value_field']}'")
        lp = LayerPlan(id=lid, spec=layer_spec, role=role, gdf=gdf, kind=kind, title=lg._layer_title(layer_spec), value_field=vf_,
                       confidentiality=ly.get("confidentiality") or ("client-confidential" if cap and cap.get("confidential") else "public"), entry=entry, assumed_crs=assumed, capture=cap)
        lp.draw, lp.aggregation, lp.ops_provenance, lp.used_by = draw, agg_info, list(post["ops"]), list(used_by.get(lid, []))
        lp.legend_only = legend_only(ly)
        if lp.legend_only:
            pre_notes.append(f"layer '{lid}': keyed in the legend only (legend.only), not drawn")
        lp.crs_original = crs_label(gdf.crs)
        if unpacked:
            lp.transformations.append(f"{unpacked} geometry collection(s) reduced to their {kind}s")
        lp.rows_loaded = int(len(gdf)) + int(dropped or 0)
        fetch_record.mark(lp, fetch_record.files_of(ly, entry, base, _BUILD.get("read")))
        if cap:
            lp.src_file, lp.src_sha256 = Path(cap["_data_path"]).name, (cap.get("result") or {}).get("sha256")
            lp.transformations.append(capture_step(cap))
        lp.bbox = bbox_wgs84(gdf)
        if assumed:
            lp.transformations.append(f"the file states no coordinate system; {lp.crs_original} was assumed")
        if repair_note is not None:
            lp.transformations.append(repair_note.msg)
            lp.notes.append(repair_note.msg)
        if dropped:
            lp.notes.append(f"{dropped} feature(s) of another geometry type or with empty geometry were left out")
            lp.transformations.append(f"{dropped} feature(s) of another geometry type or with empty geometry were left out")
        if time_note:
            lp.notes.append(time_note)
            lp.transformations.append(time_note)
        lp.notes += [n["message"] if isinstance(n, dict) and "message" in n else str(n) for n in io_notes]
        lp.transformations += [n["step"] for n in io_notes if isinstance(n, dict) and n.get("step")]     # a loader's methods line (M13)
        lp.transformations += post["steps"]
        lp.notes += post["notes"]
        if agg_info:
            lp.transformations.append(agg_info["step"] + f"; GeoPandas: {agg_info['equivalent']}")
            lp.notes += agg_info["notes"]
            if ly["role"] == "heat":
                lp.notes.append("heat maps are drawn as hex density (one count per H3 cell), not as a kernel density surface")
        if not draw:
            who = ", ".join(f"'{u}'" for u in lp.used_by) or "no layer"
            lp.transformations.append(f"helper layer (draw: false): loaded for the ops of layer(s) {who}; never drawn, not in the legend, the extent, the web page or the data package")
        lp.privacy, lp.join_report, lp.wedge_info = post["privacy"], post["join"], post["wedges"]
        if post["table_sha256"]:
            lp.notes.append(f"joined table fingerprint (SHA-256): {post['table_sha256'][:16]}")
        if ly.get("join"):                                  # 5.20.0 (audit A9): the joined table is a source of the map, credited as one
            tprov, tfs = join_table_provenance(ly, lid)
            lp.join_tables = [tprov] if tprov else []
            findings += tfs
        findings += [{**f, "layer": lid} for f in post["findings"]]
        fixed = geo_ops_fixed_ids(ly.get("ops"))
        qa = ly.get("qa") or {}
        if qa.get("territories") and kind == "polygon":
            # 1.14.0: service territories that overlap, leave gaps or sprawl (MAP-DATA-012)
            name_f = qa.get("name_field") or next((c for c in ("NAME", "name", "utility_name", "Utility") if c in gdf.columns), None)
            findings += [{**f, "layer": lid, "message": f"layer '{lid}': {f['message']}"}
                         for f in dl.check_territories(gdf, name_f, qa.get("density_field"))]
        _dsp = crs_spec.get("display")
        _dsp = _dsp if str(_dsp or "auto").lower() not in ("auto", "route") and not ce.is_web_mercator(_dsp) else None   # 4.1.0: a named projected CRS
        if _dsp is None and crs_spec.get("display") in (None, "", "auto"):
            try:
                _b = gk.Bounds.from_geometry(gdf)
            except gk.GeomError:                           # numbers that are no degrees: the lint below says so
                _b = None
            _pole = _b.round_pole() if _b else 0           # the auto display of data round a pole is polar
            _dsp = ("EPSG:3413" if _pole > 0 else "EPSG:3031") if _pole else None
        _ext = spec.get("extent") if isinstance(spec.get("extent"), dict) else {}
        _win = _ext.get("bbox") if _ext.get("mode", extent_default_mode(_ext, True)) == "bbox" and isinstance(_ext.get("bbox"), (list, tuple)) and len(_ext["bbox"]) == 4 else None
        for f in dl.lint_data(gdf, assumed=assumed, display_crs=_dsp, id_field=ly.get("id_field"), foreign=foreign_keys(spec, ly), window=_win):
            if f["id"] in fixed:
                continue                      # the op that fixes it ran; its own finding replaces the input's (geo_ops.FIXES)
            if not draw and f["id"] == "MAP-DATA-008":
                continue                      # a helper is never drawn, so the renderer guard does not apply to it
            if f["id"] == "MAP-DATA-002" and ly.get("repair") is True:
                continue                      # 1.2.0: the layer's own repair: true ran; its note replaces the input's finding
            msg = f["message"]
            if f["id"] in ("MAP-DATA-002",) and isinstance(f.get("detail"), list) and f["detail"]:
                msg = msg.replace(" feature(s) have", f" feature(s) (rows {', '.join(map(str, f['detail'][:5]))}{', ...' if len(f['detail']) > 5 else ''}) have", 1)
            if not msg.startswith(f"layer '{lid}'"):
                msg = f"layer '{lid}': {msg}"          # 1.2.0: every data finding names its layer in the message, not only in its field
            findings.append({**f, "layer": lid, "message": msg})
        plans[lid] = lp
        loaded[lid] = gdf
    layers: list[LayerPlan] = [plans[ly["id"]] for ly in spec["layers"] if plans[ly["id"]].draw]       # the spec's order is the draw order
    helpers: list[LayerPlan] = [plans[ly["id"]] for ly in spec["layers"] if not plans[ly["id"]].draw]
    for h in helpers:
        h.provenance = layer_provenance(h)
    if not layers:
        raise PlanError("every layer is a helper (draw: false); a map needs at least one layer to draw", gc.EXIT_USAGE)
    findings += home_address_findings(layers, spec.get("audience") or "external")       # 0.15.0: MAP-LIC-013
    if dl.worst([f for f in findings if f["id"].startswith(("MAP-DATA", "MAP-OPS"))]):
        raise PlanError("the data has blocking problems:\n" + "\n".join(f"  {f.get('layer', '')}: {f['id']} {f['message']}" for f in findings if f["severity"] == "BLOCK"), gc.EXIT_LINT)

    # ---- extent in WGS84 first, to choose the display CRS
    ext = spec.get("extent") or {}
    mode_e = ext.get("mode", extent_default_mode(ext, _BUILD.get("region") is not None))      # 3.0.0 (G-01): a region frames its map
    findings += _BUILD.get("findings") or []
    # 2.1.0: a legend-only layer with features (the events a video draws over the map) is part of what the map shows,
    # so the frame fits it too; the square video zoomed in on the other layers until a bbox was written
    placed = [l for l in layers if len(l.gdf)]              # a fetched or service raster has no footprint yet
    # a library service layer is fetched for the window, not fitted to (M13)
    data_layers = [l for l in placed if l.role in DATA_ROLES and l.role not in ("hillshade", "contour") and not (l.entry and l.capture)] or placed
    # 4.1.0: `fit: false` keeps a layer out of the frame. It was honoured only by the layout's fit, so a world cable layer
    # marked fit: false still framed the whole globe
    unfit = [l for l in data_layers if (l.spec or {}).get("fit") is False]
    if unfit:
        fitted = [l for l in data_layers if (l.spec or {}).get("fit") is not False]
        if not fitted and mode_e in ("fit_layers", "fit_message"):
            raise PlanError("every layer says fit: false, so nothing frames the map; mark the layer the map is about fit: true, or give "
                            "extent: {mode: bbox, bbox: [...]}", gc.EXIT_USAGE)
        data_layers = fitted or data_layers
    if not data_layers and mode_e in ("fit_layers", "fit_message"):
        raise PlanError("the map's layers have no extent of their own (a service picture or a fetched raster is read for the map's window); "
                        "give extent: {mode: bbox, bbox: [...]} or {mode: place, place: ...}", gc.EXIT_USAGE)
    wgs = None
    if mode_e == "region":
        if _BUILD.get("region") is None:
            raise PlanError("extent: {mode: region} needs a region: block (admin, place, admin2, file, bbox or h3)", gc.EXIT_USAGE)
        wgs = _BUILD["region"].window
    elif mode_e == "bbox" and ext.get("bbox"):
        wgs = tuple(float(v) for v in ext["bbox"])
    elif mode_e == "place":
        wgs = place_bbox(ext.get("place", ""))
    elif mode_e == "preset":
        if ext.get("preset") not in PRESET_BBOX:
            raise PlanError(f"extent.preset '{ext.get('preset')}' is unknown; use one of {', '.join(PRESET_BBOX)}", gc.EXIT_USAGE)
        wgs = PRESET_BBOX[ext["preset"]]
    else:
        subject = message_subject(spec, data_layers) if mode_e == "fit_message" else []
        if mode_e == "fit_message" and not subject:
            pre_notes.append("extent fit_message: the message names no layer, none is marked emphasis: primary and none carries a highlight, "
                             "so the frame is fitted to all the data (as fit_layers)")
        for l, _m in (subject or [(l, None) for l in data_layers]):
            if l.gdf.crs is None:
                raise PlanError(f"layer '{l.id}' has no coordinate reference system; say which one in the layer source (crs:)", gc.EXIT_LINT)
        try:
            wgs = gk.Bounds.union_all([gk.Bounds.from_geometry(l.gdf if m is None else l.gdf[m]) for l, m in (subject or [(l, None) for l in data_layers])])
        except gk.GeomError as ex:
            raise PlanError(f"the data cannot frame the map: {ex}", gc.EXIT_LINT) from ex
        if wgs is None:
            raise PlanError("there is no data to put on the map", gc.EXIT_USAGE)
        if wgs.round_pole():
            pre_notes.append(f"extent: the data goes round the {'North' if wgs.north > 0 else 'South'} Pole, so the frame is fitted on the pole")
    try:
        ground = gk.Bounds.parse(wgs)
    except gk.GeomError as ex:
        raise PlanError(f"extent: {ex}", gc.EXIT_USAGE) from ex
    wgs = ground.plain()                                 # one box, west under east, for what takes no other
    area_stat = any(l.role in AREA_ROLES for l in layers)
    if tpl_shape:
        asp = aspect_km(ground.unrolled())
        want = next(name for lim, name in SHAPE_AUTO[tpl_shape] if asp < lim)
        if want != tpl_value:
            tpl_value, tpl_name = want, want
            tpl = lo.apply_layout(lo.load_template(want), spec, classic_layout)
        pre_notes.append(f"template {tpl_shape}: {want}, for a subject {asp:.2f} times as wide as it is tall")
    if tpl_auto:
        try:
            import geo_locale as gl
            iso = gl.country_at(*ground.center)
            paper = (gl.country(iso) or {}).get("paper", "a")
            orient = "portrait" if tpl_value.endswith("portrait") else "landscape"
            want = f"{'letter' if paper == 'letter' else 'a4'}-{orient}"
            if want != tpl_value:
                tpl_value, tpl_name = want, want
                tpl = lo.apply_layout(lo.load_template(want), spec, classic_layout)
            pre_notes.append(f"template auto: {want}, the paper of {(gl.country(iso) or {}).get('name', 'the country under the map') if iso else 'the default'}")
        except (lo.LayoutError, Exception) as ex:  # noqa: BLE001 - the brand default stays
            pre_notes.append(f"template auto: kept {tpl_value} ({type(ex).__name__})")
    import basemap_render
    tiles_rec, tiles_notes = basemap_render.prepared_tiles(spec, wgs) if use_tiles and vector_source(spec, base) is None else (None, [])
    carto_layers = [l.id for l in layers if any(str((o or {}).get("op")).lower() == "cartogram" for o in (l.spec.get("ops") or []) if isinstance(o, dict))]
    if carto_layers and tiles_rec:                       # 5.21.0 (map-types spec T1): tiles show true ground; a cartogram's areas do not lie on it
        tiles_rec = None
        pre_notes.append(f"basemap: no tile ground under the cartogram ({', '.join(carto_layers)}): its areas no longer lie where the tiles' places are")
    if tiles_rec and _sch.is_schematic(spec):            # 5.23.0 (map-types spec T8): a schematic's lines are not where the tiles' streets are
        tiles_rec = None
        pre_notes.append("basemap: no tile ground under the schematic: its lines are not drawn where they run")
    choice = ce.choose_display(ground, "thematic" if area_stat else "reference", area_stat=area_stat or None, tiles=bool(tiles_rec), prefer=crs_spec.get("prefer"),
                              legacy=map_look.look_of(spec) == "classic",
                              country=(_reg.countries[0] if mode_e == "region" and (_reg := _BUILD.get("region")) is not None
                                       and len(getattr(_reg, "countries", None) or []) == 1 else None))
    centred = None
    if crs_spec.get("center_lon") is not None:           # 5.27.0 (first pass 15-17): a map centred on a meridian had no key, and an ask for one set nothing
        base_ = crs_spec.get("display") if crs_spec.get("display") not in (None, "auto") else choice["crs"]
        try:
            centred = ce.centred_on(str(base_), crs_spec["center_lon"], wgs)
        except Exception as ex:  # noqa: BLE001 - spilhaus, route and other arrangements that have no central meridian
            raise PlanError(f"crs.center_lon: {crs_spec['center_lon']} cannot be the central meridian of crs.display: {base_} ({str(ex)[:120]}); "
                            "leave display out or name a projection that has one (EPSG:8857, ESRI:54030)", 2) from ex
        crs_spec = {**crs_spec, "display": centred[0]}
    tiles_own_crs = bool(tiles_rec) and crs_spec.get("display") not in (None, "auto", "EPSG:3857")     # 1.11.0: the composite is warped to it
    route_crs = route_projection(layers, spec) if str(crs_spec.get("display") or "").lower() == "route" else None
    if route_crs is None and str(crs_spec.get("display") or "").lower() == "route":
        raise PlanError("crs: {display: route} draws a projection on the two ends of a line, and no line layer of this map has two ends a degree or more apart; "
                        "leave crs.display out", gc.EXIT_USAGE)
    if route_crs:                                       # 5.5.0 (Q-12): distances true along a long route, the far north not enlarged
        crs_spec = {**crs_spec, "display": route_crs["proj"]}
        pre_notes.append(route_crs["note"])
    elif crs_spec.get("display") in (None, "auto") and not tiles_rec:
        hint = route_projection(layers, spec, hint_only=True)
        if hint:
            pre_notes.append(hint["note"])
    cs = ce.mapspec_crs(choice, "EPSG:3857" if tiles_rec and not tiles_own_crs else crs_spec.get("display"))
    if centred:
        cs = {**cs, "rationale": centred[1]}
    display = cs["display"]
    crs_info = {"display": display, "rationale": cs["rationale"], "name": choice["name"], "equal_area": ce.is_equal_area(display),
                "antimeridian": choice.get("antimeridian", False)}
    if ground.span > 200 and crs_spec.get("display") in (None, "auto") and any(l.kind == "line" for l in layers) and _cut.proj_ok() is None:
        # 3.7.0 (C5): a world of lines at sea (cables, shipping, currents) reads as one ocean in Spilhaus, which cuts through the land instead
        pre_notes.append("crs: a world map of lines; if they are at sea (cables, shipping), crs: {display: spilhaus} keeps the oceans whole")
    elements = spec.get("elements") or {}
    sb_on = (elements.get("scale_bar") or {}).get("on", _pdef("elements.scale_bar.on", True)) is not False
    vec = [l for l in layers if l.kind != "raster"]          # a raster is warped into the display grid when it is read; the vector checks are not for it
    findings += dl.lint_crs(display, map_type="choropleth" if area_stat else spec.get("map_type"), extent=wgs, has_tiles=bool(tiles_rec),
                            user_chosen=bool(crs_spec.get("display") and crs_spec.get("display") != "auto"),
                            datum_transforms_declared=len(str(crs_spec.get("datum_note") or "").strip()) >= 12,
                            layer_crs=[l.gdf.crs for l in vec], scale_bar=sb_on, rationale=cs["rationale"],
                            map_width_mm=float((tpl.get("map") or {}).get("w") or dl.MAP_WIDTH_MM))
    # each layer against its own CRS (area of use) and against the display CRS (datum transform accuracy), before anything moves
    findings += dl.lint_layer_crs([(l.id, l.gdf, bool(l.assumed_crs)) for l in vec], display, extent=wgs,
                                  map_width_mm=float((tpl.get("map") or {}).get("w") or dl.MAP_WIDTH_MM))
    if dl.worst([f for f in findings if f["id"].startswith("MAP-CRS")]):
        raise PlanError("the projection has blocking problems:\n" + "\n".join(f"  {f['id']} {f['message']}" for f in findings if f["severity"] == "BLOCK" and f["id"].startswith("MAP-CRS")), gc.EXIT_LINT)
    # ---- reproject and style
    clip_to = str(crs_spec.get("clip_to") or "auto").lower()
    if clip_to == "auto":
        clip_to = "frame" if _cut.has_far_side(display) else "none"
    _cap = polar_cap_of(ext, wgs, display) if mode_e == "bbox" else None
    far_lines: dict = {}                      # 4.1.0: line layers kept in lon/lat, cut and clipped once the frame is known
    for l in layers:
        if l.gdf.crs is None:
            raise PlanError(f"layer '{l.id}' has no coordinate reference system", gc.EXIT_LINT)
        if clip_to in ("frame", "hemisphere") and l.kind == "line" and len(l.gdf) and not _cut.is_cut(display):
            far_lines[l.id] = l.gdf if l.gdf.crs.is_geographic else gk.degrees(l.gdf)
            l.gdf, _n = _cut.split_lines(far_lines[l.id], display, 4.0e7, share=0.05)     # folds (steps over 2,000 km) gone before the frame
        if not l.gdf.crs.equals(display) and l.kind != "raster":          # a raster says itself which grid it was read from
            l.transformations.append(f"reprojected from {l.crs_original} to {crs_label(display)}")
        if l.kind == "line" and _cut.is_cut(display) and len(l.gdf):
            # 3.7.0 (C5): a projection with cuts: lines densified in lon/lat, projected, and split where a step jumps across a cut
            l.gdf, n_cut = _cut.split_lines(l.gdf, display, _cut.world_width(display))
            l.transformations.append(f"densified at {_cut.DENSIFY_DEG} degrees and split at the projection's cuts: {n_cut} of {len(l.gdf)} feature(s) cross one")
            l.notes.append(f"{n_cut} of {len(l.gdf)} feature(s) cross a cut of the projection and are drawn in parts")
            continue
        if l.kind == "polygon" and _cut.is_cut(display) and l.role not in ("context",):
            findings.append({"id": "MAP-CRS-012", "severity": "WARN", "detail": l.id, "layer": l.id,
                             "message": f"layer '{l.id}': polygons in a projection with cuts draw wrongly where one crosses a cut; the ground is drawn "
                                        "by inverse projection, but a data polygon is not: use points, or a projection without cuts"})
        # cut at the projection's own cut, held to what it can show, bent where a straight edge would stray, moved, made valid (geom.project)
        l.gdf = gk.project(l.gdf, display, edge=(_cap or {}).get("lat"), said=l.transformations)
        if l.kind == "line" and len(l.gdf):
            # 4.1.0: touching parts of one feature are joined into one line, so a round cap no longer shows a dot at every
            # join (merged canals, cable systems)
            import shapely as _sh
            _g = np.asarray(l.gdf.geometry.values, dtype=object)
            _m = np.array([x is not None and x.geom_type == "MultiLineString" for x in _g])
            if _m.any():
                _g = _g.copy()
                _g[_m] = _sh.line_merge(_g[_m])
                l.gdf = l.gdf.set_geometry(list(_g), crs=l.gdf.crs)
    # the layers against each other, now that they share one CRS (MAP-CRS-007); crs.alignment_check: false turns it off
    if crs_spec.get("alignment_check", True) is not False:
        findings += dl.lint_alignment([(l.id, l.gdf, l.kind, bool(l.assumed_crs)) for l in vec], display,
                                      skip_outlines={l.id for l in vec if dl.not_an_outline(l.id, l.role, l.title, l.spec)},
                                      skip_checked={l.id for l in vec if (l.spec or {}).get("alignment_check") is False},
                                      bbox_extent=mode_e == "bbox", grounds=raster_grounds(layers, display))
    if mode_e == "fit_message" and subject:
        # 1.22.0: the frame follows what the map is about; the other layers are its surroundings, drawn where the frame reaches them
        extent = subject_extent(subject, _bounds_of(data_layers))
        if ext.get("padding_pct") is None:
            spec.setdefault("extent", {})["padding_pct"] = FIT_MESSAGE_PADDING_PCT
        pre_notes.append("extent fit_message: framed on " + ", ".join(f"'{l.id}'" + (f" ({int(m.sum())} highlighted of {len(m)})" if m is not None else "") for l, m in subject)
                         + f", {float(spec['extent']['padding_pct']):g}% of the frame left round it for the surroundings")
    elif mode_e in ("fit_layers", "fit_message"):
        extent = _bounds_of(data_layers)
    elif mode_e == "region":                  # the region's own outline in the display CRS, not its lon/lat box
        extent = gk.box_of(gk.on_sheet(_BUILD["region"].frame_geometry, display))
        if extent is None:
            raise PlanError(f"extent: {{mode: region}}: {crs_label(display)} shows no part of the region; name another crs.display", gc.EXIT_USAGE)
    else:
        extent = gk.sheet_box(ground, display)
        if mode_e == "bbox" and not ext.get("display_bbox"):
            tight = curved_bbox_core(ground, display)
            if tight is not None:
                extent = tight
                pre_notes.append("extent bbox: the box bends in this projection, so the frame holds the box's middle lines and corners are let go "
                                 "rather than drawing the enclosing rectangle (extent.fit: overlay keeps every corner)")
        if mode_e == "bbox" and isinstance(ext.get("display_bbox"), (list, tuple)) and len(ext["display_bbox"]) == 4:
            # 5.22.0 (run day 4, item 12): a camera tour's render framed exactly on its window in the display CRS; the lon/lat box of a window
            # cut wide and skewed in Equal Earth framed another place, and one past the globe's edge was cropped
            extent = tuple(float(v) for v in ext["display_bbox"])
        elif mode_e == "bbox" and data_layers:
            if ext.get("clip", True) is not False:
                _fr = tpl.get("map_full") or tpl.get("map") or {}
                pre_notes += clean_edge(data_layers, ground, display, (float(_fr["w"]), float(_fr["h"])) if _fr.get("w") and _fr.get("h") else None,
                                        framing.padding(spec), framing.least_size(spec, 0.6))
            import map_types as _mt                   # 5.23.0 (cold reads of the golden isolines and typographic maps): framed on the data
            _fore = [l for l in data_layers if str((l.spec or {}).get("emphasis") or "") != "background" and len(l.gdf)]
            extent, fit_note = _mt.fit_to_data(spec, extent, _bounds_of(_fore or data_layers))
            if fit_note:
                pre_notes.append(fit_note)
    top_box = None
    if mode_e == "region" and str((_BUILD["region"].place or {}).get("kind")) in framing.POINT_PLACES and not framing.given(spec):
        extent, place_note = framing.reach_data(extent, data_layers, _BUILD["region"].name)
        if place_note:
            pre_notes.append(place_note)
            top_box = extent
    if mode_e == "region" and ext.get("reach_top", True) is not False:
        extent, top_note = reach_top_features(spec, extent, data_layers)        # 5.25.14 (run 21, issue 63-9): the busiest lines whole
        if top_note:
            pre_notes.append(top_note)
            top_box = extent
    if mode_e != "bbox" and ext.get("reach_named", True) is not False:
        extent, reach_note = reach_named_places(spec, extent, display)       # 5.5.0 (Q-03): the Gulf the legend names is in the frame
        if reach_note:
            pre_notes.append(reach_note)
    if far_lines:
        for l in layers:
            if l.id in far_lines:
                l.gdf, n_ch = _cut.clip_far_side(far_lines[l.id], display, extent, mode=clip_to)
                if n_ch:
                    l.transformations.append(f"crs.clip_to {clip_to}: densified at {_cut.DENSIFY_DEG} degrees, split where the projection's far side "
                                             f"folds back and clipped round the frame ({n_ch} feature(s) changed)")
    tpl = medium_template(tpl, look)                     # 3.4.0 (eval MEDIUM-2): slide and social sheets read from further away
    plan = Plan(spec=spec, spec_path=spec_path, manifest=manifest, brand=slug, brand_name=bl.brand_name(slug), pack=pack, tokens=tokens, mode=mode,
                tpl=tpl, tpl_name=tpl_name, crs=display, crs_info=crs_info, extent=extent, layers=layers, basemap=[], findings=findings, helpers=helpers,
                look=look, style=style)
    plan.policy = pol                                     # 5.24.0: what the rules did to this plan's MapSpec, for a builder that plans without build_map
    plan.look_asked = map_look.look_of(spec)
    plan.region = _BUILD.get("region")
    plan.reach_top_box = top_box
    plan.subject = [(l.id, m) for l, m in (subject if mode_e == "fit_message" else [])]
    plan.window_override = tuple(float(v) for v in window) if window is not None else None
    if mode_e == "bbox":
        plan.polar_cap = polar_cap_of(ext, wgs, display)
        if plan.polar_cap:
            plan.notes.append(f"round map: nothing is drawn past {abs(plan.polar_cap['lat']):g}°{'N' if plan.polar_cap['lat'] > 0 else 'S'}, the edge of the "
                              "box asked for (extent.polar_cap: false fills the sheet)")
    if (spec.get("extent") or {}).get("crop"):
        crop_extent(plan)
    elif (spec.get("extent") or {}).get("crop") is None and mode_e != "bbox":
        world_crop(plan)                                   # 5.25.7 (run 16, 46-1): a world map on a square or tall sheet
    plan.notes += style_notes
    import treatments as treat_mod
    plan.treatments = treat_mod.merged(style, spec)
    if treat_mod.ground_note(style, spec):
        plan.notes.append(treat_mod.ground_note(style, spec))     # 5.23.0 (map-types spec 4): a cartogram has no true ground for hills
    if look != "classic":
        how = f"chosen by style.look auto for {look_why}" if plan.look_asked == "auto" else "asked for"
        plan.notes.append(f"look '{look}' ({how}): class colours generated from the brand colour, context drawn lighter than the data, casings under "
                          "data lines and points, point sizes by feature count (style.look: classic keeps the 0.16 look)")
    if measure_crs:
        plan.notes.append(f"measurement CRS pinned to {measure_crs} (crs.measure) for every layer op")
    if str(crs_spec.get("datum_note") or "").strip():
        plan.notes.append(str(crs_spec["datum_note"]).strip())
    plan.notes.append(f"brand '{slug}' chosen by rule '{r['rule']}'" + (f", default from {r['from']}" if r.get("from") and r["rule"] == "user_default" else "")
                      + (f" ({r['note']})" if r.get("note") else ""))
    plan.notes += pre_notes
    plan.notes += over_sea(plan, layers)
    plan.notes += street_groups.settle(plan, layers)
    shared_classes.of_compare(plan)
    plan.findings += columns_not_there(spec, plan.layers)
    plan.findings += names_nowhere(spec, {l.id: l.gdf for l in plan.layers if l.gdf is not None})
    layer_style.settle_layers(plan, layers)
    import map_emphasis
    map_emphasis.assign(plan)                 # 1.13.0: the layers the message names at full strength, the others quieter
    map_emphasis.subject_boost(plan)          # 5.5.0 (Q-01): a line or point subject made the strongest mark
    class_colours.hold_layers(plan)           # each layer's colours measured as they are drawn, at the strength its emphasis leaves it
    if look != "classic":
        names.label_what_is_said(plan)         # a river the message names has its name on the map
    if direct_labels:
        apply_direct_labels(plan)             # 1.22.0: lines and categories named on the map leave the legend (legend.direct)
    plan.notes += tiles_notes
    load_basemap(plan, tiles_rec, explained=bool(tiles_notes), vector_file=vector_source(spec, base) if use_tiles else None)
    from display import decisions
    decisions.ground(plan, tiles_notes, use_tiles)
    clip_units_to_land(plan)
    from display import past
    for b_ in plan.basemap or []:
        if b_.get("kind") == "lake":
            b_["gdf"] = past.lakes(plan, b_.get("gdf"))
    past.to_coast(plan)
    add_context(plan)
    street_groups.wanted(plan)                        # words that speak of streets on a map that draws none
    apart.settle(plan)                        # areas and the points on them, each to be seen
    if plan.look != "classic":
        for l in layers:
            layer_style.says_blank(l)
            layer_style.says_which_way(l)
            layer_style.says_how_many(l)
    edges.settle(plan)                        # an edge never covers the areas it goes round
    order.settle(plan)                        # a layer another would bury is drawn over it
    mapkey.settle_plan(plan)                  # each key's swatches from the marks as they are now drawn, over what they are drawn on
    import map_raster
    try:
        map_raster.prepare(plan)              # rasters read for the window, relief under the land's layers, contours as line layers (M12)
    except map_raster.RasterLayerError as ex:
        raise PlanError(str(ex), ex.code)
    casing.settle(plan)                       # points kept apart from the pictures and the lines they lie on
    return plan


def raster_layer_plan(ly: dict, base: Path) -> LayerPlan:
    """A raster, hillshade or contour layer before the extent: its footprint (a file's bounds, or nothing for a fetched or service raster), the
    library entry and what map_raster needs to read it for the window."""
    import map_raster
    lid = ly["id"]
    try:
        map_raster.normalize(ly)
        gdf, entry, info = map_raster.load_layer(ly, base)
    except map_raster.RasterLayerError as ex:
        raise PlanError(str(ex), ex.code)
    # 5.21.3 (run day 7, item 20): a raster file brought from a library source (GPW v4 unzipped by a step) names it in provenance.library_entry,
    # as a vector file does since 1.1.3; the entry was dropped for rasters, so its required credit (CIESIN, CC BY 4.0) became "NASA"
    le = (ly.get("provenance") or {}).get("library_entry") if isinstance(ly.get("provenance"), dict) else None
    if entry is None and le:
        entry = library_entry(str(le))
        if entry.get("status") == "blocked":
            raise PlanError(f"layer '{lid}': library entry '{le}' is blocked by its terms; its data cannot be drawn", gc.EXIT_REFUSED)
    role = ly["role"]
    lp = LayerPlan(id=lid, spec=ly, role=role, gdf=gdf, kind="raster", title=lg._layer_title(ly),
                   confidentiality=ly.get("confidentiality") or "public", entry=entry)
    lp.raster = dict(info)
    lp.crs_original = crs_label((info.get("open_info") or {}).get("crs")) or ("EPSG:4326" if info["src"] != "file" else None)
    lp.rows_loaded = 0
    if info["src"] == "file":
        fetch_record.mark(lp, [Path(info["path"])])
    if role != "raster":
        lp.legend_block = None
    return lp


LOS_CLASSES = (("clear", "@brand.categorical.1", "Clear of the terrain"), ("obstructed", "@brand.categorical.5", "Obstructed by the terrain"))


def los_defaults(ly: dict, gdf=None, done=()) -> None:
    """A layer whose ops end in line_of_sight is drawn as clear and obstructed lines in two brand colours (categorical 1 and 5), unless the spec
    classifies it itself; a viewshed layer is a polygon of visible ground in a see-through brand colour. Runs after the ops, so the classes are the
    ones the links have. The key says "bare earth" where the heights are (`done`, what the ops recorded)."""
    from terrain_fetch import ground_title
    ops = [o for o in (ly.get("ops") or []) if isinstance(o, dict)]
    word = next((d.get("caveat") for d in reversed(list(done or ())) if isinstance(d, dict) and d.get("op") in ("line_of_sight", "viewshed")), None)
    last = str(ops[-1].get("op", "")).lower() if ops else ""
    if last == "line_of_sight" and not ly.get("classification") and not ly.get("value_field"):
        have = set(str(v) for v in gdf["status"]) if gdf is not None and "status" in gdf.columns else {"clear", "obstructed"}
        rows = [r for r in LOS_CLASSES if r[0] in have]
        ly["value_field"] = "status"
        ly["classification"] = {"method": "categorical", "order": [r[0] for r in rows], "colors": [r[1] for r in rows], "labels": [r[2] for r in rows]}
        ly["legend"] = {"title": ground_title("Line of sight", word), "swatch": "line", **(ly.get("legend") or {})}
    elif last == "viewshed" and not ly.get("symbol"):
        ly["symbol"] = {"fill": "@brand.categorical.1", "stroke": "@brand.categorical.1", "opacity": 0.35}
        ly.setdefault("legend", {})
        ly["legend"] = {"title": ground_title("Visible ground", word), **ly["legend"]}


# ---------------------------------------------------------------------------------------------------------------- scale and context pack
def data_raster_in(spec) -> bool:
    """5.25.17: whether the map draws a raster as data (an elevation, a rate), which a filled ground layer above it would hide."""
    return any(isinstance(x, dict) and x.get("role") == "raster" and x.get("visible", True) is not False for x in (spec or {}).get("layers") or [])


def per_words(per) -> str:
    """"1000 mi2" as a key writes it: "1,000 mi²"."""
    m = re.match(r"\s*([\d,.]*)\s*(\S.*)", str(per))
    num = float((m[1] or "1").replace(",", ""))
    unit = m[2].strip().replace("2", "²").replace("sq km", "km²").replace("sq mi", "mi²")
    return unit if num == 1 else f"{num:,g} {unit}"


def density_labels(ly: dict, records) -> None:
    """5.25.17 (run 24, item 72): a density surface with `per` names its bands with values; the layer's key takes them unless the spec labels it."""
    rec = next((r for r in reversed(records or []) if isinstance(r, dict) and r.get("labels")), None)
    if rec is None or str(ly.get("value_field") or "") != "band" or (ly.get("classification") or {}).get("labels"):
        return
    n = len(rec["labels"])
    ly["classification"] = {**(ly.get("classification") or {}), "method": "manual", "edges": [i + 0.5 for i in range(n + 1)], "labels": list(rec["labels"])}
    if not (ly.get("legend") or {}).get("title"):
        ly["legend"] = {**(ly.get("legend") or {}), "title": f"{ly.get('title') or 'Points'} per {per_words(rec['per'])}"}


def scale_denominator(plan: Plan) -> float:
    """The main map's scale denominator as the frame will fit it (before any strip is reserved for overlays): what the tiers are read against."""
    import scalebar as sb
    rect = lo.rect_of(plan.tpl["map"])
    fr = lo.Frame.fit(rect, plan.extent, framing.padding(plan.spec))
    try:
        den = sb.scale_info(plan.crs, fr.visible, rect.w).get("scale_denominator")
    except Exception:  # noqa: BLE001 - an exotic CRS without factors still gets context, at the world tier
        den = None
    return float(den) if den else NE_ZOOM0_DENOMINATOR


def context_window(plan: Plan):
    """The lon/lat window a context layer is cut to: the map's own window plus a margin, never the 25-degree basemap window (the pack is dense)."""
    return ground_window(plan).pad(CONTEXT_WINDOW_PAD_DEG)


def _context_layer(plan: Plan, lid: str, kind: str, gdf, entry: dict, *, geom_kind_: str, fill=None, stroke=None, width_mm=0.15, fill_opacity=1.0,
                   stroke_opacity=1.0, dash=None, title: str = "") -> LayerPlan:
    spec = {"id": lid, "role": "context", "source": {"type": "ref", "id": entry["id"]}, "legend": {"include": False}}
    l = LayerPlan(id=lid, spec=spec, role="context", gdf=gdf, kind=geom_kind_, title=title or lid, entry=entry, context_kind=kind)
    l.fill, l.stroke, l.stroke_w_mm, l.fill_opacity, l.stroke_opacity = fill, stroke, width_mm, fill_opacity, stroke_opacity
    l.symbol = {"dash": dash} if dash else {}
    l.crs_original = crs_label(entry.get("crs")) or "EPSG:4326"
    l.rows_loaded = int(len(gdf))
    fetch_record.mark(l, fetch_record.files_of(spec, entry, plan.spec_path.parent))
    l.bbox = bbox_wgs84(gdf)
    l.transformations.append(f"cut to the map window and reprojected to {crs_label(plan.crs)}; drawn as context, never in the legend or the extent")
    l.provenance = layer_provenance(l)
    return l


def quiet_context(plan, l) -> None:
    """Reference areas in their hundreds (the counties of three states) drawn as firmly as a few made a dark net over the whole window, past the
    region the map is about."""
    if l.role != "context" or l.gdf is None or len(l.gdf) < limits.get("context_net_min") or water_polygons(l):
        return
    _drop_outside_region(plan, l)
    given = l.spec.get("symbol") or {}
    if not any(k in given for k in ("stroke", "stroke_width", "stroke_opacity")):
        l.stroke_opacity = limits.get("context_net_opacity")


def add_context(plan: Plan) -> None:
    """The bundled context pack under the data layers: urban areas as a faint tint of the land, lakes and rivers in the water colour, roads in a
    muted grey (two widths; ferries dashed), each kind included or left out by the map's scale (SCALE_TIERS). Context layers go in front of
    plan.layers after the data layers (so plan.layers[0] is still the first data layer) and are drawn first (draw_order: above the land fill,
    under every data layer); they are never in the legend, never part of the extent, and the colour checks for data layers (MAP-CART-015/016)
    do not read them."""
    cfg = context_config(plan.spec)
    has_tiles = any(b.get("kind") == "tiles" for b in plan.basemap)
    import map_types as _mt
    # sector wedges are site geometry, not an area fill; 5.23.0: the light fill under isolines and a typographic map's faint areas are not
    # area fills either (map_types.context_role), so those maps keep the roads a reader places them by
    roles = ["points" if l.wedge_info else _mt.context_role(plan, l) for l in plan.layers]
    preset, kinds = context_kinds(cfg, roles, has_tiles)
    import map_raster
    if kinds and any(map_raster.is_picture_spec(l.spec, l.entry) for l in plan.layers):
        # 5.3.0: a satellite or aerial picture shows its own water and towns; the pack's would be painted over the photograph (and Natural Earth's
        # lake is the lake of another year). Each is kept only when the map asks for it by name (context: {water: true, urban: true}).
        drop = [k for k in kinds if (k == "urban" and cfg.get("urban") is not True) or (k in ("lakes", "rivers") and cfg.get("water") is not True)]
        if drop:
            kinds = [k for k in kinds if k not in drop]
            plan.notes.append(f"context pack: {', '.join(drop)} left out; the picture shows its own (context: {{water: true}} or {{urban: true}} draws them over it)")
    if kinds and bundled_mode(plan.spec) == "none" and not has_tiles and not plan.vector_ground:
        return                                                                 # 1.21.0: basemap.bundled: none, a bare page
    if plan.vector_ground:
        return _context_from_tiles(plan, cfg, preset, kinds)
    if not kinds:
        if cfg["on"] and preset == "none":
            plan.notes.append("context pack: none" + (" (the tile basemap carries its own roads and water)" if has_tiles else ""))
        return
    t = plan.tokens
    den = scale_denominator(plan)
    tier = scale_tier(den)
    if "roads" in kinds and den >= ROADS_MAX_DENOMINATOR:
        kinds = [k for k in kinds if k != "roads"]
        plan.notes.append(f"context pack: roads left out at 1:{den:,.0f} (drawn only on maps larger than 1:{ROADS_MAX_DENOMINATOR:,})")
    if "roads" in kinds and plan.look != "classic" and den < limits.get("wide_roads_scale_min") and cfg.get("roads") is None:
        kinds = [k for k in kinds if k != "roads"]           # a highway of three straight pieces across a city whose every street corner is drawn
        plan.notes.append(f"context pack: the highways of the wide-scale file are left out at 1:{den:,.0f}, too coarse for it (context: {{roads: true}} draws them; "
                          "a tile basemap or a layer of streets has them as they are)")
    window = context_window(plan)
    from shapely.geometry import box
    vis = box(*plan_visible_pad(plan))
    op = max(0.0, min(1.0, cfg["opacity"]))
    over = map_look.params(plan.look)["context_over_surface"]
    if over < 1 and any(l.kind == "raster" and l.role == "raster" for l in plan.layers) and "opacity" not in (plan.spec.get("context") or {}):
        op *= over                                        # 0.22.0 surface look: the context sits over the surface a little see-through
        plan.notes.append(f"context pack at {over:.0%} over the surface (look 'surface')")
    added: list[LayerPlan] = []
    what: list[str] = []
    gres = (plan.crs_info.get("ground_resolution") or {}).get("water")
    refs = dict(CONTEXT_REFS)
    if gres and NE50 in gres:
        # 5.2.0: on the 1:50m ground the lakes are the ground's own and the rivers are the 1:50m ones, so every shore is one generalisation
        if "lakes" in kinds:
            kinds = [k for k in kinds if k != "lakes"]
        refs["rivers"] = BASEMAP_REFS["rivers50"]
    elif gres and NE10 not in gres and any(k in ("lakes", "rivers") for k in kinds):
        # Rule (0.12.0, MAP-CART-024): the context pack's water is Natural Earth 1:10m; on ground of another resolution it would draw a second
        # shoreline beside the ground's, so the ground's own water stands for it (TIGER holds the lakes and wide rivers; 1:110m maps are national)
        kinds = [k for k in kinds if k not in ("lakes", "rivers")]
        plan.notes.append(f"context pack: lakes and rivers left out; the ground's {gres} water is drawn instead (land and water at one resolution)")
    if "urban" in kinds and cfg.get("urban") is None and cfg["preset"] == "auto" and gres and NE10 not in gres and NE50 not in gres and tier["tier"] == "local":
        # 5.25.16 (run 23, item 68): the pack's built-up areas are 1:10m outlines; on a city's detailed ground they were grey triangles that
        # ran out over the fjord
        kinds = [k for k in kinds if k != "urban"]
        plan.notes.append(f"context pack: urban areas left out; their 1:10m outlines do not fit the {gres} ground of a city map (context: {{urban: true}} draws them)")
    for kind in kinds:
        rank = tier[kind]
        if rank == -1:
            continue
        try:
            gdf, e = _context_roads_tiger(plan, cfg) if kind == "roads" and cfg.get("roads") in TIGER_ROADS else (None, None)
            if gdf is None:
                gdf, e = load_ref_layer(refs[kind])
        except PlanError as ex:
            plan.notes.append(f"context pack: {kind} not drawn ({ex})")
            continue
        if rank is not None and "scalerank" in gdf.columns:
            gdf = gdf[gdf["scalerank"].astype(float) <= rank]
        gdf = gk.project(gdf, plan.crs, window=window)
        gdf = gdf[gdf.geometry.intersects(vis)].copy() if len(gdf) else gdf
        if not len(gdf):
            continue
        if kind == "urban":
            # a light tint of the land: the brand's second neutral step, see-through, reads as land darkened by about 6 percent
            added.append(_context_layer(plan, "context-urban", kind, gdf, e, geom_kind_="polygon", fill=t["neutral_ramp"][1], stroke="none",
                                        width_mm=0.0, fill_opacity=0.45 * op, title="Urban areas"))
            what.append(f"urban areas ({len(gdf)})")
        elif kind == "lakes":
            added.append(_context_layer(plan, "context-lakes", kind, gdf, e, geom_kind_="polygon", fill=t["water"], stroke=t["water"], width_mm=0.1,
                                        fill_opacity=op, stroke_opacity=op, title="Lakes"))
            what.append(f"lakes ({len(gdf)})")
        elif kind == "rivers":
            major = gdf[gdf["scalerank"].astype(float) <= 4]
            minor = gdf[gdf["scalerank"].astype(float) > 4]
            n = 0
            if len(major):
                added.append(_context_layer(plan, "context-rivers-major", kind, major, e, geom_kind_="line", stroke=t["water"], width_mm=0.3, stroke_opacity=op, title="Rivers"))
                n += len(major)
            if len(minor):
                added.append(_context_layer(plan, "context-rivers", kind, minor, e, geom_kind_="line", stroke=t["water"], width_mm=0.18, stroke_opacity=op, title="Rivers"))
                n += len(minor)
            what.append(f"rivers ({n})")
        elif kind == "roads":
            ty = gdf["type"].astype(str)
            rd = map_look.params(plan.look)["roads"]
            if rd:      # 0.17.0 auto: the brand's light neutrals, thinner than the thinnest data line, fainter still when the data is lines
                nr = t["neutral_ramp"]
                tier_f = 0.8 if tier["tier"] in ("regional", "continental", "world") else 1.0
                fade = map_look.params(plan.look)["roads_under_lines"] if any(l.kind == "line" and l.role != "context" for l in plan.layers) else 1.0
                styles = {k: (nr[min(i, len(nr) - 1)], round(w * tier_f, 3)) for k, (i, w) in rd.items()}
            else:
                styles = {"major": (t["frame"], 0.35), "secondary": (t["legend_frame"], 0.2), "ferry": (t["frame"], 0.15)}
                fade = 1.0
            groups = (("context-roads-major", gdf[ty.isin(["Major Highway", "Beltway", "Bypass"])], *styles["major"], None),
                      ("context-roads-secondary", gdf[ty.isin(["Secondary Highway", "Road", "Unknown"])], *styles["secondary"], None),
                      ("context-ferry", gdf[ty == "Ferry Route"], *styles["ferry"], "0.8 0.6"))
            n = 0
            for lid, g, col, w, dash in groups:
                if len(g):
                    added.append(_context_layer(plan, lid, kind, g, e, geom_kind_="line", stroke=col, width_mm=w, stroke_opacity=op * fade, dash=dash, title="Roads"))
                    n += len(g)
            what.append(f"roads ({n})")
    if not added:
        plan.notes.append(f"context pack '{preset}': nothing of it falls inside this map")
        return
    fit_context_weight(plan, added)
    plan.layers += added                     # after the data layers in the list (plan.layers[0] stays the first data layer); drawn first (draw_order)
    plan.notes.append(f"context pack '{preset}' at the {tier['tier']} tier (1:{den:,.0f}): " + ", ".join(what)
                      + (f"; opacity {op:g}" if op < 1 else ""))


CONTEXT_LINE_FLOOR_MM = 0.12                 # 1.13.0: a context line is never thinned below this


def fit_context_weight(plan: Plan, added: list) -> None:
    """1.13.0: the context pack's lines are kept inside the weight budget MAP-CART-029 checks (0.6 times the thinnest data
    line), so the plugin's own context never trips its own check: a rate map with 1 pt transmission lines got 0.3 mm rivers beside them."""
    data_lines = [l for l in plan.layers if l.kind == "line" and l.role not in ("context", "contour")]
    if not data_lines or plan.look == "classic":
        return
    thin = min(min([float(x) for x in (l.symbol or {}).get("_widths") or []] or [float(l.stroke_w_mm or 0)]) for l in data_lines)
    if thin <= 0:
        return
    cap = max(CONTEXT_LINE_FLOOR_MM, 0.6 * thin)
    eased = [l for l in added if l.kind == "line" and float(l.stroke_w_mm or 0) > cap + 1e-9]
    for l in eased:
        l.stroke_w_mm = cap
    if eased:
        plan.notes.append(f"context lines ({', '.join(sorted({l.context_kind or l.id for l in eased}))}) thinned to {cap:.2f} mm, under the thinnest data line")


def _context_from_tiles(plan: Plan, cfg: dict, preset: str, kinds: list) -> None:
    """1.10.0: the context pack on a vector-tile ground comes from the same file as the land and the water, so nothing is drawn at two
    resolutions: the file's built-up land, river lines, roads (two classes, a third on large-scale maps) and ferry routes, in the styles the
    bundled pack uses. The preset still decides which kinds are drawn; lakes are already in the ground's water."""
    vg_ = plan.vector_ground
    e = vg_["entry"]
    if not kinds:
        if cfg["on"] and preset == "none":
            plan.notes.append("context pack: none")
        return
    t = plan.tokens
    op = max(0.0, min(1.0, cfg["opacity"]))
    over = map_look.params(plan.look)["context_over_surface"]
    if over < 1 and any(l.kind == "raster" and l.role == "raster" for l in plan.layers) and "opacity" not in (plan.spec.get("context") or {}):
        op *= over
    added: list[LayerPlan] = []
    what: list[str] = []
    if vg_.get("buildings") is not None and ("urban" in kinds or "roads" in kinds):      # 1.12.0: footprints on maps at 1:25,000 and larger
        added.append(_context_layer(plan, "context-buildings", "urban", vg_["buildings"], e, geom_kind_="polygon", fill=t["neutral_ramp"][min(2, len(t["neutral_ramp"]) - 1)],
                                    stroke="none", width_mm=0.0, fill_opacity=0.7 * op, title="Buildings"))
        what.append("buildings")
    if "urban" in kinds and vg_.get("urban") is not None:
        added.append(_context_layer(plan, "context-urban", "urban", vg_["urban"], e, geom_kind_="polygon", fill=t["neutral_ramp"][1], stroke="none",
                                    width_mm=0.0, fill_opacity=0.45 * op, title="Urban areas"))
        what.append("built-up land")
    if "rivers" in kinds and vg_.get("rivers") is not None:
        added.append(_context_layer(plan, "context-rivers", "rivers", vg_["rivers"], e, geom_kind_="line", stroke=t["water"], width_mm=0.22, stroke_opacity=op, title="Rivers"))
        what.append("rivers")
    if "roads" in kinds and (vg_.get("roads") or vg_.get("ferries") is not None):
        rd = map_look.params(plan.look)["roads"]
        if rd:
            nr = t["neutral_ramp"]
            fade = map_look.params(plan.look)["roads_under_lines"] if any(l.kind == "line" and l.role != "context" for l in plan.layers) else 1.0
            styles = {k: (nr[min(i, len(nr) - 1)], w) for k, (i, w) in rd.items()}
        else:
            styles = {"major": (t["frame"], 0.35), "secondary": (t["legend_frame"], 0.2), "ferry": (t["frame"], 0.15)}
            fade = 1.0
        minor = (styles["secondary"][0], round(styles["secondary"][1] * 0.6, 3))
        rows = (("context-roads-minor", (vg_.get("roads") or {}).get("minor"), *minor, None),
                ("context-roads-secondary", (vg_.get("roads") or {}).get("secondary"), *styles["secondary"], None),
                ("context-roads-major", (vg_.get("roads") or {}).get("major"), *styles["major"], None),
                ("context-ferry", vg_.get("ferries"), *styles["ferry"], "0.8 0.6"))
        n = 0
        for lid, gdf, colour, w, dash in rows:
            if gdf is not None and len(gdf):
                added.append(_context_layer(plan, lid, "roads", gdf, e, geom_kind_="line", stroke=colour, width_mm=w, stroke_opacity=op * fade, dash=dash, title="Roads"))
                n += 1
        if n:
            what.append("roads" + (" with the smaller roads" if (vg_.get("roads") or {}).get("minor") is not None else ""))
    if not added:
        plan.notes.append(f"context pack '{preset}': the basemap file holds none of it inside this map")
        return
    fit_context_weight(plan, added)
    plan.layers += added
    plan.notes.append(f"context pack '{preset}' from {vg_['file']}: " + ", ".join(what) + (f"; opacity {op:g}" if op < 1 else ""))


# ---------------------------------------------------------------------------------------------------------------- styling
UI_TOKENS = ("label", "label_halo", "background", "land", "water", "frame", "legend_bg", "legend_frame", "no_data")   # page and text colors, never data
AUTO_ROLES = ("lines", "points")      # a polygon layer that names no fill stays an outline over the land, so it never buries what is drawn on it


DASHES = {"dashed": "1.2 0.8", "dotted": "0.2 0.6", "dash-dot": "1.2 0.6 0.2 0.6"}


def dash_array(d) -> str:
    """symbol.dash as an SVG dash list in mm: a name (dashed, dotted, dash-dot), a list of numbers, or a string of numbers (1.2.0 on polygons)."""
    if d is True:
        return DASHES["dashed"]
    if isinstance(d, (list, tuple)):
        return " ".join(f"{float(x):g}" for x in d)
    return DASHES.get(str(d).strip().lower(), str(d))


WATER_WORDS = re.compile(r"\b(oceans?|lakes?|reservoirs?|lagoons?|ponds?|lacs?|water ?bod(?:y|ies)|waterbod(?:y|ies))\b", re.I)


def water_polygons(l) -> bool:
    """5.20.0: whether a polygon layer is water (lakes, reservoirs): `water: true`, its id, title or source says so, or Natural Earth's
    featurecla names lakes."""
    if getattr(l, "kind", None) != "polygon":
        return False
    sp = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    if sp.get("water") is True:
        return True
    if sp.get("water") is False:
        return False
    src = sp.get("source") if isinstance(sp.get("source"), dict) else {}
    words = " ".join(str(x) for x in (l.id, getattr(l, "title", ""), src.get("id"), src.get("path"), src.get("layer")) if x)
    if WATER_WORDS.search(re.sub(r"[_.\-/]", " ", words)):
        return True
    g = getattr(l, "gdf", None)
    if g is not None and "featurecla" in g.columns and len(g):
        return bool(g["featurecla"].astype(str).str.lower().str.contains("lake|reservoir").mean() > 0.5)
    return False


OPEN_WATER = frozenset(("ocean", "sea", "gulf", "bay", "strait", "channel", "sound", "fjord", "inlet"))


def named_seas(l) -> bool:
    """Whether an area layer is parts of the sea, by Natural Earth's featurecla: their limits were agreed on paper, and no line lies in the water there."""
    g = getattr(l, "gdf", None)
    return getattr(l, "kind", None) == "polygon" and g is not None and "featurecla" in g.columns and len(g) > 0 \
        and bool(g["featurecla"].astype(str).str.lower().isin(OPEN_WATER).mean() > limits.get("named_seas_share_min"))


def _is_outline(ly: dict) -> bool:
    """1.2.0: a polygons layer with no fill (or fill: none) and no classes is an outline: drawn as its edge only, so it never
    buries the relief, the context or the data under it. 0.2.1 said so; until 1.2.0 the land colour was used as an opaque fill."""
    sym = ly.get("symbol") or {}
    f = sym.get("fill")
    return (f is None or str(f).lower() == "none") and not ly.get("classification") and not ly.get("value_field")


def titled(ly: dict, l: LayerPlan) -> dict:
    """The layer spec as the legend reads it, with the layer's (possibly unit-suffixed) title in both places the legend looks."""
    out = ly | {"title": l.title}
    if l.title != lg._layer_title(ly):
        out["legend"] = {**(ly.get("legend") or {}), "title": l.title}
    return out


def extent_default_mode(ext: dict, has_region: bool) -> str:
    """The extent's mode when the MapSpec names none. 5.25.12 (run 19, item 55): an `extent.bbox` written with no mode (a grade's repair of
    LAYOUT-2 sets only the box) was ignored and the map opened on the region; a box given is the frame."""
    if isinstance(ext, dict) and isinstance(ext.get("bbox"), (list, tuple)) and len(ext["bbox"]) == 4:
        return "bbox"
    return "region" if has_region else "fit_layers"


def medium_template(tpl: dict, look: str) -> dict:
    """3.4.0 (eval MEDIUM-2): a slide or social template's `medium:` block, under every look but classic:
    `fonts` raised for reading across a room or on a phone, and `line_scale` and `point_scale` applied to the look's default widths and sizes
    (a width or size the MapSpec names is kept). Classic keeps the template as it was."""
    med = tpl.get("medium") if isinstance(tpl.get("medium"), dict) else None
    if not med or look == "classic":
        return tpl
    out = dict(tpl)
    out["fonts"] = {**(tpl.get("fonts") or {}), **(med.get("fonts") or {})}
    out["_line_scale"] = float(med.get("line_scale", 1.0))
    out["_point_scale"] = float(med.get("point_scale", 1.0))
    return out


PT_MM = 0.3528


def join_table_provenance(ly: dict, lid: str) -> tuple[dict | None, list[dict]]:
    """5.20.0 (audit A9): where a layer's joined table came from. A library table (join.table: {library: ID}) is credited from its entry (the
    ACS notice the Census API terms ask for included); a file table from join.provenance {source, license, retrieved_at}, and without one the
    map says so (MAP-LIC-001 WARN): the numbers drawn were the table's, and only the boundary was credited."""
    j = ly.get("join") or {}
    t = j.get("table")
    if isinstance(t, dict) and t.get("library"):
        try:
            import ref_fetch as rf
            e = rf.find_entry(t["library"])
        except Exception:  # noqa: BLE001
            return None, []
        lic = e.get("license") or {}
        return ({"source": rf.source_words(e), "license": lic.get("class"),
                 "attribution": lic.get("attribution_text"), "library_entry": e["id"], "vintage": rf.vintage_of(e)}, [])
    p = j.get("provenance") if isinstance(j.get("provenance"), dict) else None
    if p and p.get("source") and p.get("license"):
        return dict(p), []
    return None, [{"id": "MAP-LIC-001", "severity": "WARN", "layer": lid, "detail": "join.provenance",
                   "message": f"layer '{lid}': the joined table {t} has no provenance, so the numbers drawn are not credited; give join.provenance "
                              "{source, license, retrieved_at} (a library table, join.table: {library: ID}, is credited from its entry)"}]


BIG_REF_ROWS = 50_000


def _clip_big_ref(gdf, window, layer: dict):
    """5.21.5 (run day 6 TODO, item 16): a national library layer (OS Open Greenspace, 166,448 areas; OS Open Rivers, 193,722 lines) was kept
    whole for the build (MAP-DATA-008 twice, its categories counted over all of Great Britain, 2 min 20 s a page). Past BIG_REF_ROWS it is cut
    to the map's window, widened by half, when the window is fixed by the region, the extent's box, place or preset (never by this layer).
    -> (frame, note or None)."""
    if window is None or gdf is None or len(gdf) <= BIG_REF_ROWS or (layer.get("source") or {}).get("whole"):
        return gdf, None
    try:
        box, why = window()
    except Exception:  # noqa: BLE001 - no window yet: the layer is read whole, as before
        return gdf, None
    if not any(w in str(why) for w in ("region", "bbox", "place", "preset", "source.bbox")):
        return gdf, None
    try:
        wide = gk.Bounds.parse(box).pad(share=0.25, stop_at_180=True)
        bb = wide.plain() if gdf.crs is None else gk.sheet_box(wide, gdf.crs)
        n0 = len(gdf)
        out = gdf.cx[bb[0]:bb[2], bb[1]:bb[3]]
    except Exception:  # noqa: BLE001 - a frame that cannot be cut is used whole
        return gdf, None
    return out, f"{len(out):,} of {n0:,} features inside the map's window ({why}, widened by half); the rest were left out on reading"


def _other_sources(entry_id, message: str) -> str:
    """5.21.5 (run day 5 TODO, item 13): a library service that does not answer (NHDPlus HR timed out on every query) stopped the map with no
    way on; the message names the other sources of the same need (library/themes.yaml), in their order."""
    if not re.search(r"did not answer|timed? ?out|MAP-SVC-010|429|50[234]", str(message), re.I):
        return ""
    try:
        import themes
        eid = str(entry_id).removeprefix("ref.")
        others = []
        for name, th in (themes.load().get("themes") or {}).items():
            ents = [str(x) for x in th.get("entries") or []]
            if eid in ents:
                others += [f"ref.{x}" for x in ents if x != eid and "*" not in x and f"ref.{x}" not in others][:4]
        return f". Other sources for the same need: {', '.join(others[:4])} (gmap.py choose, or source: {{type: ref, id: ...}})" if others else ""
    except Exception:  # noqa: BLE001 - without the themes the message stands
        return ""


def plain_popup(pop: dict) -> dict:
    """5.25.15 (run 22, item 64): a popup written as fields: [{field, label}] with title "{name}" (the form other web map tools take) stopped the
    page in a traceback; it is read as fields and labels, and a title that is one column in braces is that column."""
    import re as _re
    out = dict(pop)
    if isinstance(out.get("fields"), list) and any(isinstance(f, dict) for f in out["fields"]):
        labels, units = dict(out.get("labels") or {}), dict(out.get("units") or {})
        names = []
        for f in out["fields"]:
            name = str((f.get("field") or f.get("name") or "") if isinstance(f, dict) else f)
            if not name:
                continue
            names.append(name)
            if isinstance(f, dict) and f.get("label") and name not in labels:
                labels[name] = str(f["label"])
            if isinstance(f, dict) and f.get("unit") and name not in units:
                units[name] = str(f["unit"])                 # 85: "Nearest listed site 16.9", its km lost on the way to the page
        out["fields"] = names
        if units:
            out["units"] = units
        if labels:
            out["labels"] = labels
    m = _re.fullmatch(r"\{([^{}]+)\}", str(out.get("title") or "").strip())
    if m:
        out["title"] = m.group(1).strip()
    return out


def capture_step(cap: dict) -> str:
    n, hits = cap.get("received"), cap.get("hits_expected")
    count = f"{n} of {hits} features" if hits is not None else f"{n} features"
    when = str(cap.get("finished_at") or "")[:10]
    if cap.get("route") == "device-run":
        return (f"fetched on {when} from a client network service by an approved, read-only run on the person's computer: {count}; checked against its manifest ({cap.get('verification')}), not verified at the source; capture {cap.get('id')}"
                + ("; INCOMPLETE, accepted: " + str(cap["accepted_incomplete"])[:120] if cap.get("truncated") else ""))
    if cap.get("route") == "user-run":
        return (f"supplied by the user from a request kit on {when}: {count}; checked against its manifest ({cap.get('verification')}), not verified at the source; capture {cap.get('id')}"
                + ("; INCOMPLETE, accepted: " + str(cap["accepted_incomplete"])[:120] if cap.get("truncated") else ""))
    return f"fetched on {when} through the plugin's read-only service client: {count}, paged in stable order; capture {cap.get('id')}"


def capture_provenance(l: LayerPlan, p: dict) -> dict:
    cap = l.capture
    lic = cap.get("license") or {}
    srv = cap.get("server") or {}
    host = cap.get("host")
    user_run = cap.get("route") in ("user-run", "device-run")
    device_run = cap.get("route") == "device-run"
    title = srv.get("title") or lic.get("service_title") or l.title
    p["source_declared"] = True
    p.setdefault("source", f"{title} (client network service; address withheld)" if device_run else f"{title} (data supplied by the user)" if user_run else f"{title}, {host}" if host and host != "withheld" else str(title))
    p.setdefault("license", lic.get("profile_default") or "unknown")
    p.setdefault("retrieved_at", str(cap.get("finished_at") or "")[:10] or None)
    p.setdefault("vintage", str(cap.get("finished_at") or "")[:10] or None)
    if lic.get("copyright"):
        p.setdefault("attribution", lic["copyright"])
    p["capture_id"] = cap.get("id")
    p["capture_route"] = cap.get("route")
    p["attested"] = cap.get("attested")
    p["verification"] = cap.get("verification")
    p["declared"] = True
    return p


def output_dpi(spec: dict, tpl: dict) -> float:
    """The dpi the PNG is drawn at: export.dpi, else the template's default (times export.px_scale, 5.11.0 J12), else 300."""
    ex = spec.get("export") or {}
    if ex.get("dpi"):
        return float(ex["dpi"])
    return float(tpl.get("raster_default_dpi") or 300) * float(ex.get("px_scale") or 1)


def raster_grounds(layers, display) -> list[tuple]:
    """5.15.0 (R6): the raster layers under the data for MAP-CRS-007, as (id, bbox in the display CRS), or (id, None) for one read for the
    map's window (a library raster or an elevation layer: it lies under whatever the window holds)."""
    out = []
    for l in layers:
        if getattr(l, "kind", None) != "raster" or getattr(l, "role", None) not in ("raster", "hillshade") or (l.spec or {}).get("draw", True) is False:
            continue
        g = getattr(l, "gdf", None)
        if g is None or g.empty:
            out.append((l.id, None))
            continue
        try:
            out.append((l.id, gk.box_of(gk.project(g, display) if g.crs is not None and display is not None else g)))
        except Exception:  # noqa: BLE001 - a footprint that cannot be moved: the raster is not a ground for the check
            continue
    return out


def file_source_record(path, base=None) -> dict:
    """5.25.11 (53-12): the record a data tool left beside a file it wrote (`<file>.source.json`: tool, release, vintage); {} when none."""
    if not path:
        return {}
    pp = Path(str(path))
    if not pp.is_absolute() and base:
        pp = Path(str(base)) / pp
    side = pp.with_name(pp.name + ".source.json")
    try:
        rec = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def layer_provenance(l: LayerPlan) -> dict:
    p = dict(l.spec.get("provenance") or {})
    e = l.entry
    if l.ops_provenance:                                    # one record per `ops:` step: op, params, rows in and out, the CRS it measured in (M11)
        # 5.11.0 (B3): the ops a file was made with (gmap.py data derive wrote them into the layer's provenance) come first
        p["ops"] = [dict(r) for r in (p.get("ops") or []) if isinstance(r, dict)] + [dict(r) for r in l.ops_provenance]
    if l.aggregation:
        p["aggregation"] = dict(l.aggregation["provenance"])
    if getattr(l, "join_tables", None):
        p["tables"] = [dict(t) for t in l.join_tables]
    if l.capture:
        if e:                                               # a library service layer (M13): the entry names the source, the capture says when it was fetched
            import map_sources
            map_sources.entry_provenance(p, e)
        return capture_provenance(l, p)
    if e:
        import ref_fetch
        src = e.get("source") or {}
        p.setdefault("source", ref_fetch.source_words(e))
        # 5.25.11 (run 18, item 53 issue 12): a file that records the release it was read from (overture_io read --out) is credited
        # with that release, not the entry's pinned one
        src_ = l.spec.get("source") or {}
        rec = file_source_record(src_.get("path") if src_.get("type") == "file" else None, getattr(l, "spec_dir", None))
        if rec.get("vintage"):
            p.setdefault("vintage", str(rec["vintage"]))
        p.setdefault("vintage", ref_fetch.vintage_of(e, (l.spec.get("source") or {}).get("variant")))
        if (e.get("delivery") or {}).get("tool") == "geoboundaries":
            # 5.20.0 (run day 2, item 1): the licence is per country; the fetched record names it (an ODbL country is share-alike, MAP-LIC-016)
            try:
                import geoboundaries
                for k, v in (geoboundaries.layer_terms(e, (l.spec.get("source") or {}).get("variant")) or {}).items():
                    p.setdefault(k, v)
            except Exception:  # noqa: BLE001 - without a record the entry's terms stand
                pass
        p.setdefault("license", (e.get("license") or {}).get("class"))
        p.setdefault("attribution", (e.get("license") or {}).get("attribution_text"))
        p["library_ref"] = e["id"]
        p["library_rev"] = e.get("rev")
    else:
        src = l.spec.get("source") or {}
        name = Path(src.get("path", "")).name if src.get("path") else l.id
        if not p.get("source"):                             # 5.15.0 (R2): a file a map job registered is credited to what it was made from
            fp = (getattr(l, "raster", None) or {}).get("path") or next(iter(l.src_paths), None)
            item = gc.job_item_for(fp) if fp else None
            for k, v in ((item or {}).get("provenance") or {}).items():
                if v and k in ("source", "license", "attribution", "retrieved_at", "vintage"):
                    p.setdefault(k, v)
        p["source_declared"] = bool(p.get("source"))
        p.setdefault("source", f"supplied data ({name})")
        p["declared"] = bool(l.spec.get("provenance"))
    return p


def vector_source(spec: dict, base: Path | None):
    """The person's own vector tile file named by basemap.source (pmtiles:FILE, or mbtiles:FILE when its tiles are vector tiles), or None.
    A file that is named but missing is returned too, so the build can say so."""
    bm = spec.get("basemap") or {}
    src = str(bm.get("source") or "")
    if ":" not in src or bm.get("provider") == "none":
        return None
    # 1.15.0 (live check with a Protomaps extract): a file named in basemap.source is the person's ground with any provider but `none` (no
    # basemap at all); with provider bundled it used to be passed over without a word, and the map came out on the generalized bundled ground
    kind, name = src.split(":", 1)
    if kind not in ("pmtiles", "mbtiles"):
        return None
    f = Path(name).expanduser()
    if not f.is_absolute() and base is not None:
        f = Path(base) / f
    if kind == "mbtiles":
        import sqlite3
        try:
            con = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
            try:
                fmt = con.execute("select value from metadata where name = 'format'").fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return None
        if not fmt or str(fmt[0]).lower() != "pbf":
            return None                                   # picture tiles: a tile basemap (basemap_render)
    return f


def _wgs84_of_box(plan: Plan, b):
    """The ground a box of the sheet shows, as one plain box of degrees (the whole turn when it crosses 180): for a reader that takes west under east."""
    return (gk.Bounds.from_window(b, plan.crs) or ground_window(plan)).plain()


# 1.12.0: an extract under this share of the map window is not drawn (not worth a seam on a print map). 5.25.14 (run 21, item 61): the
# camera tour sets 0 while it renders: its wide picture is 1.6 times every stop, so a city extract that covers every stop fell under a fifth
# of it and the tour's opening drew the bundled ground, then the extract's at the stops (MAP-CART-037)
VECTOR_GROUND_MIN_SHARE = 0.2


def load_vector_ground(plan: Plan, path: Path) -> bool:
    """1.10.0: the ground from the person's own vector tile file (vector_ground): land, water and border lines into plan.basemap, and the
    file's roads, rivers and built-up land kept for the context pack (add_context), so one file is the whole ground at one resolution. The
    colours are the brand's map roles. Returns False, with a note that says why, when the file cannot be the ground of this map; the
    bundled ground is drawn then."""
    import vector_ground as vg
    import geopandas as gpd
    import ref_library as rl
    name = Path(path).name
    den = scale_denominator(plan)
    rect = lo.rect_of(plan.tpl["map"])
    fr = lo.Frame.fit(rect, plan.extent, framing.padding(plan.spec))
    seen = _wgs84_of_box(plan, fr.visible)
    window = _wgs84_of_box(plan, plan_visible_pad(plan))
    partial = None
    try:
        info = vg.inspect(path)
        b = info["bounds"]
        eps = 1e-6
        if not (b[0] <= seen[0] + eps and b[1] <= seen[1] + eps and b[2] >= seen[2] - eps and b[3] >= seen[3] - eps):
            # 1.12.0: an extract that covers part of the window is still drawn: the file inside its own box, the bundled ground past its edge.
            # Under a fifth of the window it is not worth a seam; the bundled ground is drawn alone.
            ix = (max(b[0], seen[0]), max(b[1], seen[1]), min(b[2], seen[2]), min(b[3], seen[3]))
            share = (max(0.0, ix[2] - ix[0]) * max(0.0, ix[3] - ix[1])) / max(1e-12, (seen[2] - seen[0]) * (seen[3] - seen[1]))
            if share < VECTOR_GROUND_MIN_SHARE:
                raise vg.VectorGroundError(f"{name} covers {b[0]:.2f},{b[1]:.2f} to {b[2]:.2f},{b[3]:.2f} (lon/lat), which is not the whole map window "
                                           f"({seen[0]:.2f},{seen[1]:.2f} to {seen[2]:.2f},{seen[3]:.2f}) nor a fifth of it; use a larger extract or a narrower map")
            partial = {"share": share, "box": [float(v) for v in b]}
            window = (max(b[0], window[0]), max(b[1], window[1]), min(b[2], window[2]), min(b[3], window[3]))
        g = vg.read(path, window, den)
    except vg.VectorGroundError as ex:
        plan.notes.append(f"basemap file: {ex}; drawing the bundled basemap instead")
        plan.findings.append({"id": "MAP-CART-037", "severity": "WARN", "message": f"The vector basemap file is not drawn: {ex}. The bundled ground is drawn instead.",
                              "detail": {"file": name}})
        return False
    if g["land"] is None:
        plan.notes.append(f"basemap file {name}: no land in the map window; drawing the bundled basemap instead")
        return False
    e = next((x for x in rl.all_entries("all") if x.get("id") == "ref.basemap-provider.pmtiles-user"), None)
    e = dict(e) if e else {"id": "user.vector-tiles", "title": "vector tiles supplied by the user", "rev": None, "license": {"class": "user-supplied"}}
    lic = dict(e.get("license") or {})
    if g.get("attribution"):
        lic["attribution_text"] = g["attribution"]                # the file's own credit, read from its metadata
    e["license"] = lic
    e["source"] = {"product": f"vector tiles ({name})"}
    e["title"] = f"Vector tiles: {name}"

    def gdf_of(geom, **cols):
        s = gk.project(gpd.GeoSeries([geom], crs=g["crs"]), plan.crs)
        return gpd.GeoDataFrame({**{k: [v] for k, v in cols.items()}, "geometry": list(s.values)}, crs=plan.crs)

    if partial:
        # the bundled ground first, cut away inside the file's box; the file's own ground is drawn over that hole
        import shapely
        hole = gk.on_sheet(gk.Bounds.parse(partial["box"]).to_geometry(), plan.crs)
        _load_basemap(plan, None, True, None)
        for item in plan.basemap:
            gd = item.get("gdf")
            if gd is not None and len(gd):
                gd = gd.copy()
                gd["geometry"] = shapely.make_valid(shapely.difference(np.asarray(gd.geometry.values, dtype=object), hole))
                item["gdf"] = gd[~gd.geometry.is_empty]
        plan.findings.append({"id": "MAP-CART-037", "severity": "INFO", "message": f"The vector basemap file covers {partial['share']:.0%} of the map window; "
                              "past its edge the bundled ground is drawn, so the detail changes along that edge.", "detail": {"file": name, "share": round(partial["share"], 3)}})
    plan.basemap.append({"kind": "land", "gdf": gdf_of(g["land"]), "entry": e})
    for cls, geom in (g["boundaries"] or {}).items():
        plan.basemap.append({"kind": "boundary", "class": cls, "gdf": gdf_of(geom), "entry": e})
    if g["water"] is not None:
        plan.basemap.append({"kind": "lake", "gdf": gdf_of(g["water"]), "entry": e})
    plan.vector_ground = {"entry": e, "file": name, "schema": g["schema"], "zoom": g["zoom"],
                          "rivers": gdf_of(g["rivers"]) if g["rivers"] is not None else None,
                          "urban": gdf_of(g["urban"]) if g["urban"] is not None else None,
                          "ferries": gdf_of(g["ferries"]) if g["ferries"] is not None else None,
                          "roads": {k: gdf_of(v) for k, v in (g["roads"] or {}).items()},
                          "buildings": gdf_of(g["buildings"]) if g.get("buildings") is not None else None,
                          "places": g.get("places"),                                   # lon/lat points, the gazetteer's columns (draw_names)
                          "road_names": gk.project(g["road_names"], plan.crs) if g.get("road_names") is not None else None,
                          "partial": partial}
    res = f"vector tiles ({name}, zoom {g['zoom']})" + (" and the bundled ground past its edge" if partial else "")
    plan.crs_info["ground_resolution"] = {"land": res, "water": res}
    plan.crs_info["vector_ground"] = {"file": name, "schema": g["schema"], "zoom": g["zoom"], "format": g["format"]}
    extras = [w for w, k in (("its place names", "places"), ("its road names", "road_names"), ("its buildings", "buildings")) if g.get(k) is not None]
    plan.notes.append(f"ground: {name} ({g['schema']} schema), read at zoom {g['zoom']} for 1:{den:,.0f}, drawn in the brand's map colours"
                      + (f", with {', '.join(extras)}" if extras else "")
                      + (f"; it covers {partial['share']:.0%} of the window, the bundled ground is drawn past its edge" if partial else "")
                      + ("; " + "; ".join(g["notes"]) if g["notes"] else ""))
    return True


def load_basemap(plan: Plan, tiles_rec: dict | None = None, explained: bool = False, vector_file: Path | None = None) -> None:
    try:
        return _load_basemap_any(plan, tiles_rec, explained, vector_file)
    finally:
        _cut_ground(plan)


def _cut_ground(plan: Plan) -> None:
    """3.7.0 (C5): in a projection with cuts the ground is one picture made by inverse projection, in place of the vector land and water."""
    import interrupted as _cut
    if not _cut.is_cut(plan.crs) or not plan.basemap:
        return
    kinds = ("land", "country", "state", "lake", "ocean", "boundary")
    if not any(b.get("kind") in kinds for b in plan.basemap):
        return
    try:
        rect = lo.rect_of(plan.tpl["map"])
        img = _cut.ground_image(plan.crs, plan_visible_pad(plan), int(rect.w / 25.4 * 220), plan.tokens["land"], plan.tokens["water"])
    except Exception as ex:  # noqa: BLE001 - the vector ground stays, with the note
        plan.notes.append(f"the ground by inverse projection could not be made ({str(ex)[:160]}); the vector ground is drawn")
        return
    try:
        ent = library_entry(BASEMAP_REFS["ocean"])
    except PlanError:
        ent = None
    plan.basemap = [b for b in plan.basemap if b.get("kind") not in kinds] + [{"kind": "ground_image", "ground": img, "entry": ent, "gdf": None}]
    plan.notes.append(f"ground: drawn by inverse projection at {img['px'][0]} x {img['px'][1]} px from the 1:10m ocean (a projection with cuts)")


def _load_basemap_any(plan: Plan, tiles_rec: dict | None = None, explained: bool = False, vector_file: Path | None = None) -> None:
    if _SESSION is None:
        return _load_basemap(plan, tiles_rec, explained, vector_file)
    import map_raster
    rect = lo.rect_of(plan.tpl["map"])
    key = json.dumps([plan.crs, [round(float(v), 4) for v in plan.extent], [rect.x0, rect.y0, rect.w, rect.h], plan.spec.get("basemap"), plan.spec.get("context"),
                      (plan.spec.get("elements") or {}).get("context"), (plan.spec.get("extent") or {}).get("padding_pct"),
                      ["points" if l.wedge_info else l.role for l in plan.layers], bool(map_raster.needs_ground(plan.spec)), (tiles_rec or {}).get("sha256"),
                      str(vector_file) if vector_file else None, bool(explained), getattr(plan, "window_override", None)], sort_keys=True, default=str)
    hit = _SESSION["ground"].get(key)
    if hit is None:
        n0, f0, c0 = len(plan.notes), len(plan.findings), dict(plan.crs_info)
        _load_basemap(plan, tiles_rec, explained, vector_file)
        _SESSION["ground"][key] = {"basemap": list(plan.basemap), "notes": plan.notes[n0:], "findings": plan.findings[f0:],
                                   "crs_info": {k: v for k, v in plan.crs_info.items() if k not in c0 or c0[k] is not v}, "vector_ground": plan.vector_ground}
        return
    _SESSION["hits"]["ground"] += 1
    plan.basemap += [dict(b) for b in hit["basemap"]]
    plan.notes += list(hit["notes"])
    plan.findings += [dict(f) for f in hit["findings"]]
    plan.crs_info.update(hit["crs_info"])
    plan.vector_ground = hit["vector_ground"]


BUNDLED_MODES = ("auto", "none", "land", "full")


def bundled_mode(spec: dict) -> str:
    """1.21.0: basemap.bundled, what the bundled ground draws when no tiles do: auto, none, land (land and water, no boundary
    lines) or full. true reads as full and false as none."""
    v = (spec.get("basemap") or {}).get("bundled", "auto")
    if v is True:
        return "full"
    if v is False or v is None:
        return "none" if v is False else "auto"
    v = str(v).lower()
    return v if v in BUNDLED_MODES else "auto"


def _load_basemap(plan: Plan, tiles_rec: dict | None = None, explained: bool = False, vector_file: Path | None = None) -> None:
    bm = (plan.spec.get("basemap") or {})
    prov = bm.get("provider", "none")
    if vector_file is not None and not tiles_rec:
        if load_vector_ground(plan, vector_file):
            return
        explained = True
    if bundled_mode(plan.spec) == "none" and not tiles_rec and prov in ("none", "bundled"):
        # 4.2.0 (#4): basemap.bundled: none leaves the page bare whatever the provider word. Until 4.1.0 it was read only beside
        # provider: none, so `provider: bundled, bundled: none` still loaded the land, the state lines and the lakes: they were credited in
        # the source note and the ground-detail checks ran on a map that asked for no ground.
        plan.notes.append("ground: none (basemap.bundled: none): no bundled land, water, boundary lines or context pack; the map sits on the paper")
        return
    if prov == "none":
        # The context pack brings the ground with it (0.3.0): roads and city names over page-white, with the sea the same white as the
        # desert, read as nothing. A map that draws any context kind gets the bundled land and water under it; `context: {on: false}`
        # or `preset: none` keeps the page bare.
        cfg = context_config(plan.spec)
        roles = ["points" if l.wedge_info else l.role for l in plan.layers]
        _preset, kinds = context_kinds(cfg, roles, False)
        import map_raster
        relief = map_raster.needs_ground(plan.spec)              # relief needs land under it (M12)
        if not kinds and not relief:
            return
        # 1.21.0: `provider: none` names no tile provider; the bundled ground under the relief or the context pack is its own
        # choice: basemap.bundled: none leaves the page bare (no land, water, boundary lines or context pack), land drops the boundary lines
        mode = bundled_mode(plan.spec)
        plan.notes.append("ground: the bundled land and water are drawn under the " + ("context pack" if kinds else "relief") + " (basemap provider is none"
                          + ("; no boundary lines, basemap.bundled: land)" if mode == "land" else "; basemap.bundled: none leaves them out)"))
    if tiles_rec:
        vis = lo.Frame.fit(lo.rect_of(plan.tpl["map"]), plan.extent, framing.padding(plan.spec)).visible
        bb = tiles_rec["bbox_3857"]
        vis_m = vis if plan.crs == "EPSG:3857" else box_to_crs(vis, plan.crs, "EPSG:3857")
        item = None
        why = "the prepared tiles do not cover the whole map window"
        if vis_m is not None and bb[0] <= vis_m[0] and bb[1] <= vis_m[1] and bb[2] >= vis_m[2] and bb[3] >= vis_m[3]:
            item = tiles_item(tiles_rec, plan)
            if plan.crs != "EPSG:3857":
                try:
                    warp_tiles(item, plan)
                except Exception as ex:  # noqa: BLE001 - rasterio's own message is the reason; the bundled ground is drawn
                    item, why = None, f"the tiles could not be warped to {crs_label(plan.crs)} ({type(ex).__name__}: {str(ex)[:120]})"
        if item is not None:
            plan.basemap.append(item)
            size = f" (labels about {tiles_rec['label_pt']:g} pt, {tiles_rec.get('paper_dpi')} dpi on paper)" if tiles_rec.get("label_pt") else ""
            warped = f", warped from Web Mercator to {crs_label(plan.crs)}" if item["image"].get("warped") else ""
            plan.notes.append(f"basemap: {tiles_rec.get('title') or tiles_rec['provider']} tiles, zoom {tiles_rec['zoom']}{size}{warped}, prepared {tiles_rec.get('retrieved_at')}")
            return
        plan.notes.append(f"{why}; drawing the bundled basemap instead (prepare them again)")
        plan.crs_info["tiles_unused"] = True
    elif prov != "bundled" and not explained:
        plan.notes.append(f"basemap provider '{prov}': tiles are loaded by the web page itself; the bundled basemap is the fallback")
    from shapely.geometry import box
    seen = ground_window(plan)
    wgs = seen.plain()
    layers = []
    in_us = -180 <= wgs[0] and wgs[2] <= -60 and 15 <= wgs[1] and wgs[3] <= 72
    vis = box(*plan_visible_pad(plan))
    window = seen.pad(GROUND_PAD_DEG)
    fine = scale_denominator(plan) < FINE_GROUND_MAX_DENOMINATOR
    if fine:
        # Finer than 1:10M the 110m countries draw a coast that is kilometres off. The frame is already water-coloured, so the ground is
        # one land polygon: a window well past the frame (8 degrees) with the 10m ocean cut out of it, built in lon/lat where the ocean
        # is exact, then projected; the country and state polygons are trimmed to that land so their coasts follow the same shoreline.
        try:
            ocean, oe = load_ref_layer(BASEMAP_REFS["ocean"])
            import shapely as _sh
            import geopandas as gpd
            wide = seen.pad(FINE_GROUND_PAD_DEG)
            wbox, ocean = wide.to_geometry(), gk.degrees(gk.lonlat(ocean), window=wide)
            # cut each ocean polygon to the window first, then merge them: the same sea as merging the world's ocean and cutting it, 25
            # times faster (M16: the 10 m ocean has 370,000 vertices; the merge took 3 s of every regional map)
            sea_ll = _sh.make_valid(_sh.union_all(_sh.intersection(ocean.geometry.values, wbox)))
            land_ll = _sh.make_valid(wbox.difference(sea_ll))
            detail = choose_ground(plan, land_ll)                          # 1.5.0: the finest provider that covers the whole window
            if detail and detail.get("land_ll") is not None:
                land_ll = detail["land_ll"]
            land_geom = gk.on_sheet(land_ll, plan.crs)
            if detail and detail.get("water") is not None and len(detail["water"]):
                # the land's edge follows TIGER's detailed shoreline where the water reaches inside the 1:500,000 coast (0.11.0)
                land_geom = _sh.make_valid(_sh.difference(land_geom, _sh.union_all(detail["water"].geometry.values)))
            plan.basemap.append({"kind": "land", "gdf": gpd.GeoDataFrame({"geometry": [land_geom]}, crs=plan.crs),
                                 "entry": (detail or {}).get("land_entry") or oe})
            # 5.21.6 (run day 8, item 22): the 110m countries drawn over a fine ground put their coarse coast across the land as straight
            # lines (Iceland at 1:2,200,000); the country outlines come from the finest Natural Earth countries in hand: 10m, else 50m
            layers.append(("country", fine_countries_ref()))
            if in_us:
                layers.append(("state", BASEMAP_REFS["states5m" if detail else "states"]))
            for kind, ref in layers:
                gdf, e = load_ref_layer(ref)
                gdf = gk.project(gdf, plan.crs, window=window)
                gdf = gdf[gdf.geometry.intersects(vis)].copy() if len(gdf) else gdf
                if len(gdf):
                    gdf["geometry"] = _sh.make_valid(gdf.geometry.intersection(land_geom).values)
                    gdf = gdf[~gdf.geometry.is_empty]
                if kind == "state" and not len(gdf):
                    continue                     # 5.20.0 (run day 1, item 2): no US state in sight (Mexico City is inside the US box), no Census credit
                plan.basemap.append({"kind": kind, "gdf": gdf, "entry": e})
            if detail and detail.get("water") is not None:
                plan.basemap.append({"kind": "lake", "gdf": detail["water"], "entry": detail["water_entry"], "named": detail.get("named")})
                return
            lakes, le = load_ref_layer(BASEMAP_REFS["lakes10"])
            lakes = gk.project(lakes, plan.crs, window=window)
            lakes = lakes[lakes.geometry.intersects(vis)].copy() if len(lakes) else lakes
            plan.basemap.append({"kind": "lake", "gdf": lakes, "entry": le})
            res = (detail or {}).get("resolution") or NE10                   # 1.5.0: the OSM simplified land with these lakes is one ground
            plan.crs_info["ground_resolution"] = {"land": res, "water": res}
            return
        except PlanError as ex:
            plan.notes.append(f"ground: the 10m ocean is not available ({ex}); drawing the 110m countries instead")
    mid = scale_denominator(plan) < MID_GROUND_MAX_DENOMINATOR
    if mid:                                              # 5.2.0: between 1:10M and 1:50M, land and lakes both at 1:50m (MAP-CART-024)
        try:
            load_ref_layer(BASEMAP_REFS["countries_50"])
            load_ref_layer(BASEMAP_REFS["lakes50"])
        except PlanError as ex:
            mid = False
            plan.notes.append(f"ground: the 1:50m ground is not available ({ex}); drawing the 110m countries instead")
    layers.append(("country", BASEMAP_REFS["countries_50" if mid else "countries"]))
    if in_us:
        layers.append(("state", BASEMAP_REFS["states"]))
    layers.append(("lake", BASEMAP_REFS["lakes50" if mid else "lakes"]))
    window = (gk.Bounds.from_window(plan_visible_pad(plan), plan.crs) or seen).pad(GROUND_PAD_DEG)      # 5.29.0: the sheet of a world map shows far past its data
    for kind, ref in layers:
        gdf, e = load_ref_layer(ref)
        gdf = gk.project(gdf, plan.crs, window=window)
        gdf = gdf[gdf.geometry.intersects(vis)].copy() if len(gdf) else gdf
        if kind == "state" and not len(gdf):
            continue                             # 5.20.0 (run day 1, item 2): the US states credited only where one is drawn
        plan.basemap.append({"kind": kind, "gdf": gdf, "entry": e})
    plan.crs_info["ground_resolution"] = {"land": NE50, "water": NE50} if mid else {"land": NE110, "water": NE110}


def fine_countries_ref() -> str:
    """5.21.6 (run day 8, item 22): the country outlines for a map finer than 1:10,000,000: the 10m countries when cached, else the bundled 50m
    ones; the 110m countries only when neither can be read."""
    for key in ("countries_10", "countries_50"):
        try:
            load_ref_layer(BASEMAP_REFS[key])
            return BASEMAP_REFS[key]
        except PlanError:
            continue
    return BASEMAP_REFS["countries"]


DETAIL_PAD_DEG = 0.02          # the margin the detailed ground is read beyond the frame


def detail_window(plan: Plan) -> tuple:
    """The lon/lat box of the main map's visible frame plus a margin: what detailed ground covers (ground_detail prepare and the build use the same)."""
    x0, y0, x1, y1 = plan_visible_pad(plan)
    xs, ys = np.meshgrid(np.linspace(x0, x1, 12), np.linspace(y0, y1, 12))
    lon, lat = gk.transformer(plan.crs, "EPSG:4326").transform(xs.ravel(), ys.ravel())
    p = DETAIL_PAD_DEG
    return (round(float(np.min(lon)) - p, 4), round(float(np.min(lat)) - p, 4), round(float(np.max(lon)) + p, 4), round(float(np.max(lat)) + p, 4))


def choose_ground(plan: Plan, land_ne_ll):
    """1.5.0 (R3-GND): the ground provider for the map's window (data/ground-providers.yaml): the finest whose coverage holds the whole window,
    whose scales include the map's and whose files are cached. Records MAP-GND-001 (the choice and why), MAP-GND-002 (detailed ground finer
    than 1:1,500,000 is not cached: the build stays offline) and MAP-GND-004 (the pinned Overture release is past its review date). -> the
    detail dict the ground code draws ({land_ll, water, land_entry, water_entry, resolution}) or None for Natural Earth."""
    import ground_detail as gd
    den = scale_denominator(plan)
    bm = plan.spec.get("basemap") or {}
    if bm.get("ground_detail") is False:
        plan.findings.append({"id": "MAP-GND-001", "severity": "INFO", "message": "ground: Natural Earth, bundled (basemap ground_detail: false)",
                              "detail": {"provider": "bundled-ne"}})
        plan.crs_info["ground_provider"] = {"provider": "bundled-ne", "why": "asked (basemap ground_detail: false)"}
        return None
    win = detail_window(plan)
    try:
        sel = gd.choose(win, den, asked=bm.get("ground"))
    except Exception as ex:  # noqa: BLE001 - the bundled ground is always there
        plan.notes.append(f"ground: the providers could not be read ({type(ex).__name__}); drawing the bundled ground")
        return None
    pid = sel["provider"]
    plan.crs_info["ground_provider"] = {"provider": pid, "why": sel["why"], "skipped": sel["skipped"]}
    if den < gd.DETAIL_MAX_DENOMINATOR:
        plan.crs_info.setdefault("ground_detail", {"provider": pid, "missing": [m for k in sel["skipped"] for m in (k.get("missing") or [])][:12]})
    plan.findings.append({"id": "MAP-GND-001", "severity": "INFO", "message": f"ground: {pid}: {sel['why']}",
                          "detail": {"provider": pid, "skipped": [k["provider"] for k in sel["skipped"]]}})
    if den < gd.DETAIL_MAX_DENOMINATOR:
        for k in sel["skipped"]:
            if k.get("missing"):
                was = gd.tried(k["provider"], win)
                if was:
                    plan.findings.append({"id": "MAP-GND-002", "severity": "INFO", "message": f"detailed ground ({k['provider']}) could not be read for this window ({was['why']}, "
                                          f"tried {was['at'][:16].replace('T', ' ')} UTC); {pid} is drawn", "detail": {"provider": k["provider"], "tried": was["at"]}})
                    break
                # 5.25.17 (run 24, item 70): the Overture ground is as fine as TIGER's here: nothing is lost by drawing it
                plan.findings.append({"id": "MAP-GND-002", "severity": "INFO" if pid == "global-overture" else "WARN",
                                      "message": (f"detailed ground ({k['provider']}) is not cached for this window; run ground_detail.py prepare --spec on this "
                                                  f"MapSpec once (the build stays offline), then build again; {pid} is drawn meanwhile"),
                                      "detail": {"provider": k["provider"], "missing": k["missing"][:12]}})
                plan.notes.append(f"ground: detailed land and water are not prepared for this window ({k['provider']}); run "
                                  "ground_detail.py prepare --spec on this MapSpec once, then build again")
                break
    if pid == "us-tiger":
        return ground_detail(plan, land_ne_ll)
    if pid == "bundled-ne":
        return None
    from shapely.geometry import box
    import shapely
    x0, y0, x1, y1 = plan_visible_pad(plan)
    rect = lo.rect_of(plan.tpl["map"])
    try:
        got = gd.load_overture(win, plan.crs, rect.w, (x1 - x0) * float(gd_units(plan.crs))) if pid == "global-overture" else gd.load_osm(win)
    except Exception as ex:  # noqa: BLE001 - an unreadable cache never stops a map
        plan.notes.append(f"ground: the {pid} cache could not be read ({type(ex).__name__}); drawing the bundled ground")
        return None
    if got.get("land_ll") is None:
        return None
    import ground_clean
    got["land_ll"], isl = ground_clean.restore_islands(got["land_ll"], land_ne_ll, win)
    if isl:
        plan.notes.append(f"ground: {len(isl)} island(s) missing from the {pid} land drawn from Natural Earth: "
                          + ", ".join(f"{km:,} km² at {y:g}, {x:g}" for x, y, km in isl[:5]))
    if pid == "global-overture":
        # 5.22.0 (run day 3, item 8): a stray tile-cut piece dropped, and the inland core of the coarse land kept as land (ground_clean)
        got["land_ll"], mend = ground_clean.mend_land(got["land_ll"], land_ne_ll, win)
        if mend["dropped"] or mend["filled_km2"] >= 0.1:
            plan.notes.append(f"ground: Overture land mended: {mend['dropped']} stray piece(s) off the coast left out, "
                              f"{mend['filled_km2']:,.1f} km² of inland ground the tiles did not cover drawn as land")
    wbox = box(*win)
    e = got["entries"][0] if got.get("entries") else None
    if pid == "global-overture":
        import datetime as _dt
        vb = str(((e or {}).get("maintenance") or {}).get("verify_by") or "")
        try:
            if vb and _dt.date.fromisoformat(vb) < _dt.date.today():
                plan.findings.append({"id": "MAP-GND-004", "severity": "WARN",
                                      "message": f"the pinned Overture release {(e.get('delivery') or {}).get('release')} is past the entry's review date ({vb}); "
                                                 "refresh the library entry to a current release", "detail": {"verify_by": vb}})
        except ValueError:
            pass
    plan.notes.append(f"ground: {pid} land" + (" and water" if got.get("water") is not None else " with the Natural Earth 10m lakes") + " for the window (cached), "
                      "one source for both")
    plan.crs_info["ground_resolution"] = {"land": got["resolution"], "water": got["resolution"]}
    if pid == "global-overture":
        plan.crs_info.setdefault("ground_detail", {})["drawn"] = True
    return {"water": got.get("water"), "named": got.get("named"), "water_entry": e if got.get("water") is not None else None,
            "land_ll": shapely.make_valid(shapely.union(shapely.difference(land_ne_ll, wbox), got["land_ll"])),
            "land_entry": e, "resolution": got["resolution"]}


def ground_detail(plan: Plan, land_ne_ll):
    """Detailed ground for a US map finer than 1:1,500,000, from the library cache (ground_detail.py prepare fills it). -> dict or None.

    Inside the window the land is the Census 1:500,000 counties; outside it, beyond the frame, the Natural Earth land stays, so the seam is never seen.
    A window with land outside the US keeps the Natural Earth land throughout (the border country stays) and takes the TIGER water only."""
    import ground_detail as gd
    import shapely
    from shapely.geometry import box
    den = scale_denominator(plan)
    if den >= gd.DETAIL_MAX_DENOMINATOR or (plan.spec.get("basemap") or {}).get("ground_detail") is False:
        return None
    win = detail_window(plan)
    x0, y0, x1, y1 = plan_visible_pad(plan)
    rect = lo.rect_of(plan.tpl["map"])
    try:
        got = gd.load(win, plan.crs, den, rect.w, (x1 - x0) * float(gd_units(plan.crs)))
    except Exception as ex:  # noqa: BLE001 - an unreadable cache never stops a map: the bundled ground is drawn and the reason noted
        plan.notes.append(f"ground: the detailed land and water could not be read ({type(ex).__name__}); drawing the bundled ground")
        return None
    plan.crs_info["ground_detail"] = {"counties": len(got["counties"]), "missing": got["missing"]}
    if got["land_ll"] is None and got["water"] is None:
        plan.notes.append(f"ground: detailed land and water are not prepared for this window ({len(got['counties'])} counties); run "
                          "ground_detail.py prepare --spec on this MapSpec once, then build again")
        return None
    # Rule (0.12.0, MAP-CART-024): land and water come from one source at one resolution. Detailed ground is all or nothing: TIGER land with TIGER
    # water, or Natural Earth for both. Never TIGER water on Natural Earth land (a border window, or land files not cached).
    if got["land_ll"] is None or got["water"] is None or got["missing"]:
        why = ("detail file(s) are not cached (" + "; ".join(got["missing"][:3]) + "); run ground_detail.py prepare --spec again") if got["missing"] else \
              "the TIGER land or water is empty for this window"
        plan.notes.append(f"ground: detailed land and water are not drawn: {why}; Natural Earth land and water are drawn together instead")
        return None
    wbox = box(*win)
    states, _ = load_ref_layer(BASEMAP_REFS["states"])
    us = shapely.union_all(gk.lonlat(states).geometry.values).buffer(0.02)
    ne_here = shapely.intersection(land_ne_ll, wbox)
    abroad = shapely.difference(ne_here, us).area / max(ne_here.area, 1e-12)
    if abroad > 0.005:
        plan.notes.append("ground: the window holds land outside the US, which TIGER does not cover, so Natural Earth land and water are drawn together "
                          "(one resolution for both)")
        return None
    out = {"water": got["water"], "water_entry": next((e for e in got["entries"] if e["id"] == gd.WATER_REF), None),
           "land_ll": shapely.make_valid(shapely.union(shapely.difference(land_ne_ll, wbox), got["land_ll"])),
           "land_entry": next((e for e in got["entries"] if e["id"] == gd.LAND_REF), None), "resolution": gd.RESOLUTION}
    plan.notes.append(f"ground: TIGER/Line land and water for {len(got['counties'])} counties (cached), one source for both, not the 1:10,000,000 Natural Earth coast")
    plan.crs_info["ground_detail"]["drawn"] = True
    plan.crs_info["ground_resolution"] = {"land": gd.RESOLUTION, "water": gd.RESOLUTION}
    return out


def gd_units(crs) -> float:
    """Metres per CRS unit (1 for a metric projection, 0.3048 for feet)."""
    from pyproj import CRS
    c = CRS.from_user_input(crs)
    try:
        return float(c.axis_info[0].unit_conversion_factor or 1.0)
    except Exception:  # noqa: BLE001
        return 1.0


def box_to_crs(b, src: str, dst: str, n: int = 24):
    """The box (x0, y0, x1, y1) of a box of `src` in `dst`: its edges and inside are sampled, since a straight edge in one projection is a
    curve in another. None when a sample has no image there."""
    t = gk.transformer(src, dst)
    X, Y = np.meshgrid(np.linspace(b[0], b[2], n), np.linspace(b[1], b[3], n))
    x, y = t.transform(X.ravel(), Y.ravel())
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if not (np.isfinite(x).all() and np.isfinite(y).all()):
        return None
    return (float(x.min()), float(y.min()), float(x.max()), float(y.max()))


def warp_tiles(item: dict, plan: Plan) -> None:
    """1.11.0: a prepared composite (Web Mercator) warped to the map's own CRS for the map window: a PNG beside the composite, see-through
    where the composite has no pixels, named by the CRS and the window so a rebuild reads it again. The item's image then carries `bbox`
    (display CRS) and `warped`."""
    import hashlib
    import rasterio
    from PIL import Image
    from rasterio.transform import from_bounds
    from rasterio.warp import Resampling, reproject
    im = item["image"]
    src = Path(im["path"])
    win = plan_visible_pad(plan)
    key = hashlib.sha256(f"{im.get('sha256')}|{plan.crs}|{[round(v, 3) for v in win]}".encode()).hexdigest()[:16]
    out = src.with_name(f"composite-warped-{key}.png")
    sx0, sy0, sx1, sy1 = im["bbox_3857"]
    sw, sh = im["pixels"]
    # as many pixels across the window as the composite has across the same ground (never more than 6,000 a side)
    mw = box_to_crs(win, plan.crs, "EPSG:3857")
    share = min(1.0, (mw[2] - mw[0]) / (sx1 - sx0)) if mw else 1.0
    w = int(max(64, min(6000, round(sw * share))))
    h = int(max(64, min(6000, round(w * (win[3] - win[1]) / (win[2] - win[0])))))
    if not out.is_file():
        a = np.asarray(Image.open(src).convert("RGB"))
        dst = np.zeros((4, h, w), dtype=np.uint8)
        st = from_bounds(sx0, sy0, sx1, sy1, sw, sh)
        dt_ = from_bounds(win[0], win[1], win[2], win[3], w, h)
        for i in range(3):
            reproject(a[:, :, i], dst[i], src_transform=st, src_crs="EPSG:3857", dst_transform=dt_, dst_crs=plan.crs, resampling=Resampling.bilinear)
        reproject(np.full((sh, sw), 255, dtype=np.uint8), dst[3], src_transform=st, src_crs="EPSG:3857", dst_transform=dt_, dst_crs=plan.crs,
                  resampling=Resampling.nearest)
        Image.fromarray(np.moveaxis(dst, 0, 2), "RGBA").save(out, compress_level=6)      # 5.8.0: not optimize (slow, barely smaller)
    im["source_path"], im["path"] = str(src), str(out)
    im["bbox"] = [float(v) for v in win]
    im["warped"] = {"from": "EPSG:3857", "to": plan.crs, "pixels": [w, h], "resampling": "bilinear"}
    _ = rasterio


def tiles_item(rec: dict, plan: Plan) -> dict:
    """A plan.basemap item for a prepared composite. The entry carries the attribution that goes into the source note and the provenance."""
    import ref_library as rl
    e = None
    if rec.get("entry"):
        e = next((x for x in rl.all_entries("all") if x.get("id") == rec["entry"]), None)
    e = dict(e) if e else {"id": f"user.tiles.{rec.get('provider')}", "title": rec.get("title") or "tiles supplied by the user", "rev": None, "source": {}, "license": {"class": rec.get("license") or "user-supplied"}}
    lic = dict(e.get("license") or {})
    if rec.get("attribution"):
        lic["attribution_text"] = rec["attribution"]
    e["license"] = lic
    # 5.20.0 (run day 1, item 1): whether the tiles letter their own place names (a composite written before 5.20.0 is read by its style's name)
    import basemap_render as br_
    labelled = rec.get("labelled") if isinstance(rec.get("labelled"), bool) else br_.default_detail(rec.get("style") or rec.get("provider")) == "legible"
    return {"kind": "tiles", "gdf": None, "entry": e, "labelled": labelled,
            "image": {k: rec[k] for k in ("path", "bbox_3857", "pixels", "zoom", "sha256", "retrieved_at", "source", "tiles", "fetched", "from_cache", "terms_acknowledged", "customization") if k in rec}}


SEA_WORDS = re.compile(r"\b(sea[ -]?ice|ice concentration|ice extent|sea surface|sst|ocean (?:colou?r|temperature|current)s?|chlorophyll|"
                       r"significant wave|wave height|marine heatwave)\b", re.I)


def over_of(l) -> str | None:
    """5.25.11 (run 17, item 50 issue bf): where a layer's values belong: `over: sea` (sea ice, sea surface temperature), `over: land`, or
    None. Written in the layer, or read from its id, title, source and library entry when it says a sea field."""
    ly = getattr(l, "spec", None) or {}
    o = str(ly.get("over") or "auto").lower()
    if o in ("sea", "land"):
        return o
    if o != "auto":
        return None
    src = ly.get("source") or {}
    words = " ".join(str(x or "") for x in (getattr(l, "id", ""), ly.get("title"), src.get("path"), src.get("id"),
                                           (getattr(l, "entry", None) or {}).get("title") if isinstance(getattr(l, "entry", None), dict) else ""))
    return "sea" if SEA_WORDS.search(words.replace("_", " ").replace("-", " ")) else None


def land_shape(plan, bounds_crs, crs):
    """The bundled land (Natural Earth 1:50m countries) near a box of the map's CRS, in that CRS, as one geometry (None when unknown)."""
    import geopandas as gpd
    import shapely
    try:
        seen = gk.Bounds.from_window(bounds_crs, crs)
        if seen is None:
            return None
        g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_50m_countries.parquet")
        g = gk.project(g[["geometry"]], crs, window=seen.pad(1.0))
        if not len(g):
            return None
        return shapely.union_all(shapely.make_valid(np.asarray(g.geometry.values, dtype=object)))
    except Exception:  # noqa: BLE001 - no land known: the layer is drawn as it is
        return None


WATER_NEAR_SHARE = 0.01      # 5.25.11: a layer's box with more than this share off the land has water beside its classes


def water_near(plan, l) -> bool:
    """5.25.11 (golden isolines): whether water lies beside a layer's areas: the map's own water layers, or more than WATER_NEAR_SHARE of
    the layer's box (grown a twentieth) off the bundled land. True when the land cannot be read, as before."""
    if any((x.spec or {}).get("water") is True for x in getattr(plan, "layers", None) or []):
        return True
    g = getattr(l, "gdf", None)
    if g is None or not len(g) or g.crs is None:
        return True
    return water_near_box(plan, gk.box_of(g), g.crs)


def water_near_box(plan, bounds, crs) -> bool:
    """water_near for a box of `crs` (a raster's grid): more than WATER_NEAR_SHARE of it, grown a twentieth, off the bundled land."""
    import shapely
    if any((x.spec or {}).get("water") is True for x in getattr(plan, "layers", None) or []):
        return True
    try:
        x0, y0, x1, y1 = (float(v) for v in bounds)
    except (TypeError, ValueError):
        return True
    if not (x1 > x0 and y1 > y0):
        return True
    gx, gy = (x1 - x0) / 20, (y1 - y0) / 20
    b = (x0 - gx, y0 - gy, x1 + gx, y1 + gy)
    land = land_shape(plan, b, crs)
    if land is None:
        return True
    box_ = shapely.box(*b)
    return (1.0 - land.intersection(box_).area / box_.area) > WATER_NEAR_SHARE


def over_sea(plan, layers) -> list[str]:
    """5.25.11 (run 17, item 50 issue bf): a sea field drawn from coarse cells (NSIDC's 25 km ice) shaded the land along every coast
    (Greenland's). Its areas are cut off the bundled land; a raster is masked where it is read (map_raster). `over: land` cuts the sea
    away instead; `over: none` keeps the layer whole. -> notes."""
    import shapely
    notes = []
    for l in layers:
        o = over_of(l)
        if o is None:
            continue
        if l.role in RASTER_ROLES:
            l.spec["_over"] = o
            notes.append(f"layer '{l.id}' is a {'sea' if o == 'sea' else 'land'} field: its pixels over the {'land' if o == 'sea' else 'sea'} "
                         "are left out (over: none keeps them)")
            continue
        if l.kind != "polygon" or getattr(l, "gdf", None) is None or not len(l.gdf) or l.gdf.crs is None:
            continue
        land = land_shape(plan, gk.box_of(l.gdf), l.gdf.crs)
        if land is None or land.is_empty:
            continue
        geo = np.asarray(l.gdf.geometry.values, dtype=object)
        cut = shapely.difference(geo, land) if o == "sea" else shapely.intersection(geo, land)
        keep = ~shapely.is_empty(cut)
        g = l.gdf.copy()
        g[g.geometry.name] = cut
        l.gdf = g[keep]
        l.transformations.append(f"cut off the {'land' if o == 'sea' else 'sea'} (Natural Earth 1:50m), as a {o} field")
        notes.append(f"layer '{l.id}' is a {o} field: its areas over the {'land' if o == 'sea' else 'sea'} were cut off "
                     "(Natural Earth 1:50m land; over: none keeps them whole)")
    return notes


def ground_window(plan: Plan) -> gk.Bounds:
    """The ground that the map's frame shows, over 180 degrees and up to a pole when it does."""
    b = gk.Bounds.from_window(plan.extent, plan.crs)
    if b is None:
        raise PlanError("the map's frame shows no part of the Earth in this projection; give extent.bbox in longitude and latitude, or another crs.display", gc.EXIT_USAGE)
    return b


def _wgs84_extent(plan: Plan) -> tuple:
    """ground_window as one plain box, the whole turn when it crosses 180 degrees: for a reader that takes west under east."""
    return ground_window(plan).plain()


def polar_cap_of(ext: dict, wgs, crs) -> dict | None:
    """5.25.17 (run 24, item 71): a box of every longitude that ends at a pole is a cap, and its edge is a parallel. On a polar projection the frame
    grew the box to the sheet, so a map asked for south of 60 S showed South America; it is drawn round, to that parallel. -> {lat, radius_m,
    centre} in the display CRS, or None."""
    given = ext.get("polar_cap")
    given = float(given) if isinstance(given, (int, float)) and not isinstance(given, bool) else None
    if ext.get("polar_cap") is False or (ext.get("display_bbox") and given is None):
        return None
    # a parallel named outright (a camera tour's stops, whose windows are parts of the round map) is cut there whatever the window is
    W, S, E, N = ((-180.0, -90.0, 180.0, given) if given < 0 else (-180.0, given, 180.0, 90.0)) if given is not None else (float(v) for v in wgs)
    if E - W < 359.9 or not (S <= -89.9 or N >= 89.9) or (S <= -89.9 and N >= 89.9):
        return None
    try:
        from pyproj import CRS
        d = CRS.from_user_input(crs).to_dict()
        pole = float(d.get("lat_0", 0) or 0)
        lat = N if S <= -89.9 else S
        if d.get("proj") not in ("stere", "laea", "aeqd", "ortho") or abs(abs(pole) - 90.0) > 1e-6 or (pole > 0) == (S <= -89.9) or abs(lat) < 20.0:
            return None
        t = gk.transformer("EPSG:4326", crs)
        cx, cy = t.transform(0.0, pole)
        x, y = t.transform(0.0, lat)
        r = float(np.hypot(x - cx, y - cy))
    except Exception:  # noqa: BLE001 - not a cap this projection can draw
        return None
    return {"lat": lat, "radius_m": r, "centre": (float(cx), float(cy))} if np.isfinite(r) and r > 0 else None


def crop_extent(plan: Plan, size_mm: tuple | None = None) -> None:
    """1.14.0: `extent.crop: true`: the map shows the extent's box cut to the map frame's shape, so nothing outside the box
    is drawn. Without it the frame grows the box to its own shape (a world box ending at 58 degrees south on a 16:9 slide grew down to show
    Antarctica). The longer side of the box is trimmed about its centre, and the padding is set to 0 for this build (the file is unchanged).
    `size_mm` is the map's own size once a border or a title band has taken its room; the box is cut to it again, from the whole of it."""
    rect = lo.rect_of(plan.tpl["map"])
    again = getattr(plan, "crop_box", None)
    plan.crop_box = tuple(again or (float(v) for v in plan.extent))
    x0, y0, x1, y1 = plan.crop_box
    w, h = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    want = size_mm[0] / max(size_mm[1], 1e-9) if size_mm else rect.w / max(rect.h, 1e-9)
    if w / h > want:
        nw = h * want
        cx = (x0 + x1) / 2
        plan.extent = (cx - nw / 2, y0, cx + nw / 2, y1)
        cut = f"trimmed at the left and right ({1 - nw / w:.0%} of its width)"
    else:
        nh = w / want
        cy = (y0 + y1) / 2
        plan.extent = (x0, cy - nh / 2, x1, cy + nh / 2)
        cut = f"trimmed at the top and bottom ({1 - nh / h:.0%} of its height)"
    plan.spec.setdefault("extent", {})["padding_pct"] = 0
    plan.notes = [n for n in plan.notes if not str(n).startswith("extent.crop: ")]
    plan.notes.append(f"extent.crop: the box is cut to the map's shape, {cut}; nothing outside it is drawn")


WORLD_LON_SPAN = 300.0          # 5.25.7: a box at least this wide in longitude is a world map
WORLD_CROP_RATIO = 1.25         # ... and it is cut when its shape is this many times wider than the map frame's
WORLD_CROP_SHAPE = 1.1          # ... on a square or tall sheet only (the sheet at most this wide to 1 high: square 1.0, letter landscape 1.29)


def world_crop(plan: Plan) -> None:
    """5.25.7 (run 16, 46-1): a world box (about 2.7 wide to 1 high) on a square or portrait sheet left 45-55% of the frame empty, since the
    frame cannot grow past the poles. The box is cut to the frame's shape about the data's centre of weight (the value field when the layer
    sizes or shades by one, else the count of features), so the map fills the frame where the data is; the note names what is left out.
    `extent.crop: false` keeps the whole world, letterboxed."""
    import pandas as pd
    try:
        seen = ground_window(plan)
    except Exception:  # noqa: BLE001
        return
    if seen.span < WORLD_LON_SPAN:
        return
    rect = lo.rect_of(plan.tpl["map"])
    x0, y0, x1, y1 = (float(v) for v in plan.extent)
    w, h = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    want = rect.w / max(rect.h, 1e-9)
    sw, sh = (float(v) for v in (plan.tpl.get("size_mm") or [rect.w, rect.h]))
    if sw / max(sh, 1e-9) > WORLD_CROP_SHAPE or (w / h) / max(want, 1e-9) < WORLD_CROP_RATIO:
        return                                             # a landscape sheet shows the whole world, as it always has
    xs, ws = [], []
    for l in plan.layers:
        if str((l.spec or {}).get("emphasis") or "") == "background" or l.gdf is None or not len(l.gdf):
            continue
        try:
            c = l.gdf.geometry.representative_point()
        except Exception:  # noqa: BLE001
            continue
        vf = (l.spec or {}).get("value_field")
        wt = pd.to_numeric(l.gdf[vf], errors="coerce").fillna(0).clip(lower=0).to_numpy(float) if vf in l.gdf.columns else np.ones(len(c))
        ok = np.isfinite(c.x.to_numpy(float))
        xs.append(c.x.to_numpy(float)[ok])
        ws.append(wt[ok])
    if not xs or not np.concatenate(ws).sum():
        return
    X, W = np.concatenate(xs), np.concatenate(ws)
    cx = float((X * W).sum() / W.sum())
    nw = h * want
    a = min(max(cx - nw / 2, x0), x1 - nw)
    plan.extent = (a, y0, a + nw, y1)
    inside = ((X >= a) & (X <= a + nw))
    left_out = 1 - float(W[inside].sum() / W.sum())
    plan.spec.setdefault("extent", {})["padding_pct"] = 0
    plan.notes.append(f"extent: a world map on a {'tall' if sw < 0.95 * sh else 'square'} sheet is cut to the "
                      f"sheet's shape about the data's centre of weight ({1 - nw / w:.0%} of the width left out, and with it {left_out:.0%} of the "
                      "data's weight), so the map fills the frame; extent.crop: false keeps the whole world, letterboxed")


def plan_visible_pad(plan: Plan):
    """The frame the map is fitted to, plus a tenth of its longer side all round: what rasters and the ground are read for. 1.21.0: with a window override (the build's second pass, after the fit moved the frame) the union of the two."""
    rect = lo.rect_of(plan.tpl["map"])
    fr = lo.Frame.fit(rect, plan.extent, framing.padding(plan.spec))
    x0, y0, x1, y1 = fr.visible
    pad = 0.1 * max(x1 - x0, y1 - y0)
    out = (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    ov = getattr(plan, "window_override", None)
    if ov:
        out = (min(out[0], ov[0]), min(out[1], ov[1]), max(out[2], ov[2]), max(out[3], ov[3]))
    return out
