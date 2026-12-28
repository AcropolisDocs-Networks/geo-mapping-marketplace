"""display.empty_lands: the countries of a group the words name that the data says nothing about (5.32.0).

A map of "the Nordics' coldest night" with stations in Denmark, Sweden and Finland left Norway empty, and nothing on it said that no station of
Norway is in the data: a reader takes bare land for a mild night.

    scattered(plan)   whether the map's one classed layer of areas leaves most of its region bare (metropolitan areas over a country)
    none_of(plan)     the names of those countries that show in the frame, [] when each has data or the words name no group
    note(plan)        "No data for Norway", a line under the key of the first data layer, on every output
"""
from __future__ import annotations

import re

import limits
import numpy as np

SEEN = limits.get("empty_land_frame_share")
SAMPLES = int(limits.get("empty_land_samples"))
GROUPS = limits.get("empty_land_members_max")
EDGE = limits.get("empty_land_border_deg")
OFF = ("context", "contour", "hillshade", "labels")


def _said(plan) -> str:
    spec = getattr(plan, "spec", None) or {}
    el = spec.get("elements") if isinstance(spec.get("elements"), dict) else {}
    title = el.get("title")
    parts = list(title.values()) if isinstance(title, dict) else [title]
    return " ".join(str(p) for p in [spec.get("title"), *parts, spec.get("message")] if isinstance(p, str))


def _group(text: str) -> tuple[str, ...]:
    """The countries of the one group of countries a text names by its name or an alias of it, () when it names none or several."""
    import resolve_places
    found = {}
    for r in resolve_places.named_regions():
        codes = [str(c).upper() for c in r.get("codes") or r.get("members") or []]
        if not 2 <= len(codes) <= GROUPS or not all(re.fullmatch(r"[A-Z]{2}", c) for c in codes):
            continue
        for name in [r.get("name"), *(r.get("aliases") or [])]:
            if name and str(name)[:1].isupper() and re.search(rf"(?<!\w){re.escape(re.sub(r's$', '', str(name)))}s?(?!\w)", text):
                found[frozenset(codes)] = tuple(codes)
    return next(iter(found.values())) if len(found) == 1 else ()


def none_of(plan) -> list[str]:
    if (kept := getattr(plan, "_empty_lands", None)) is not None:
        return kept
    plan._empty_lands = []
    if getattr(plan, "look", "classic") == "classic":
        return []
    want = _group(_said(plan))
    data = [l for l in plan.layers if l.role not in OFF and getattr(l, "emphasis", "primary") != "background" and l.kind in ("point", "polygon")
            and getattr(l, "gdf", None) is not None and len(l.gdf) and l.gdf.crs is not None]
    if not want or not data or any(l.kind in ("raster", "line") and l.role not in OFF for l in plan.layers):
        return []
    import geom as gk
    import map_plan as mp
    import shapely
    land = mp.load_ref_layer(mp.BASEMAP_REFS["countries_50"])[0]
    iso = next((c for c in land.columns if c.lower() == "iso_a2_eh"), None) or next(c for c in land.columns if c.lower() == "iso_a2")
    box = shapely.box(*mp._wgs84_extent(plan))
    pts = []
    for l in data:
        g = l.gdf.iloc[::max(1, len(l.gdf) // SAMPLES)]
        pts.append(gk.measure(g[~(g.geometry.isna() | g.geometry.is_empty)].representative_point().to_frame("geometry"), "EPSG:4326").geometry.to_numpy())
    pts = np.concatenate(pts)
    codes, shapes = land[iso].astype(str).str.upper().to_numpy(), shapely.make_valid(land.geometry.to_numpy())
    empty = []
    for code in want:
        shape = shapely.union_all(shapes[codes == code])
        shown = shapely.intersection(shape, box)
        if shown.is_empty or shown.area < SEEN * box.area:
            continue
        near = pts[shapely.dwithin(shape, pts, EDGE)]
        if len(near) and shapely.dwithin(shapely.union_all(shapes[(codes != code) & shapely.dwithin(shapes, shape, 2 * EDGE)]), near, EDGE).all():
            held = shapely.contains(shapely.buffer(shape, -EDGE), near).any()      # a station by the border may be the neighbour's: the drawn border is a simplified one
        else:
            held = bool(len(near))
        if not held:
            empty.append(mp.country_name(code, mp.names_config(plan.spec)) or code)
    plan._empty_lands = empty if len(empty) < len(want) else []
    return plan._empty_lands


def _areas(plan):
    """The one classed layer of areas a map is about, or None."""
    data = [l for l in plan.layers if l.role not in OFF and getattr(l, "emphasis", "primary") != "background"]
    ok = len(data) == 1 and data[0].role == "choropleth" and data[0].kind == "polygon" and getattr(data[0], "gdf", None) is not None
    return data[0] if ok and len(data[0].gdf) >= limits.get("scattered_areas_min") and data[0].gdf.crs is not None else None


def scattered(plan) -> bool:
    if (kept := getattr(plan, "_scattered", None)) is not None:
        return kept
    plan._scattered = False
    l, reg = _areas(plan), getattr(getattr(plan, "region", None), "geometry", None)
    if l is None or reg is None or getattr(plan, "look", "classic") == "classic":
        return False
    import geom as gk
    import geopandas as gpd
    import shapely
    box = shapely.box(*gk.box_of(gk.measure(l.gdf, "EPSG:4326")))
    ground = float(gk.areas_km2(gpd.GeoDataFrame(geometry=[shapely.intersection(shapely.make_valid(reg), box)], crs="EPSG:4326")).sum())
    plan._scattered = bool(ground) and float(gk.areas_km2(l.gdf).sum()) < limits.get("scattered_share_max") * ground
    return plan._scattered


def _blank_land(plan) -> str:
    l = _areas(plan)
    name = str((l.spec or {}).get("name") or "").strip()
    return f"Blank land is outside the {name[:1].lower() + name[1:]}" if name and len(name) <= NAME_MAX else "Blank land is outside the mapped areas"


NAME_MAX = limits.get("blank_land_name_max")


def _left_out(plan) -> str | None:
    """The states of a national map that lie outside its frame, which a reader would look for."""
    reg = getattr(plan, "region", None)
    countries = list(getattr(reg, "countries", None) or [])
    import country_profile as cp
    far = cp.outside(countries[0]) if len(countries) == 1 else {}
    if not far or 0 < len(getattr(reg, "admin1", None) or []) < limits.get("national_states_min") or _areas(plan) is None or getattr(plan, "look", "classic") == "classic":
        return None
    import map_plan as mp
    w, s, e, n = mp._wgs84_extent(plan)
    if e - w < limits.get("national_view_deg"):                # a view of one state leaves out more than these
        return None
    gone = [k for k, b in far.items() if not (w <= b[0] <= e and s <= b[1] <= n)]
    return (gone[0] if len(gone) == 1 else ", ".join(gone[:-1]) + " and " + gone[-1]) + " not shown" if gone else None


def note(plan) -> str | None:
    """The line under the key, None when there is nothing to say."""
    names = none_of(plan)
    if not names:
        said = [_blank_land(plan) if scattered(plan) else None, _left_out(plan)]
        return ". ".join(s for s in said if s) or None
    return "No data for " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])
