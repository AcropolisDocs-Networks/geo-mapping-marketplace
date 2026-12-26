"""display.past: what a map of the past may show of today, decided once for every output.

    of_the_past(l)      whether a layer says what stood at an earlier time (historical-basemaps, OpenHistoricalMap, the Ancient World Mapping Center)
    is_past(plan)       whether such a layer is what the map is about
    realms(plan, l)     whether a layer's areas are named as the countries of its time
    lakes(plan, gdf)    the lakes without today's reservoirs
    shore_note(plan)    the sentence that says the shore under an old street plan is today's
    to_coast(...)       realms drawn on a coarser coast reach the coast the map draws

A map of 1500 with its data read from a plain file lost all of this: the file's own record named the source in words and not by a library entry, so today's
countries, their names and their dams were drawn over the realms.
"""
from __future__ import annotations

import re

import limits

SHORE_SCALE = limits.get("past_shore_scale")
COAST_MM = limits.get("past_coast_mm")
COAST_SHARE = limits.get("past_coast_share_max")

ENTRY = re.compile(r"\.historical\.|hist_fetch")
WORDS = re.compile(r"\bhistorical[- ]?basemaps?\b|\bopen ?historical ?map\b|\bancient world mapping\b|\bawmc\b|\bnhgis\b", re.I)


def of_the_past(l) -> bool:
    pv = getattr(l, "provenance", None) or {}
    src = (getattr(l, "spec", None) or {}).get("source") or {}
    ids = " ".join(str(x) for x in (pv.get("library_entry"), src.get("id") if isinstance(src, dict) else None, pv.get("tool"), *(pv.get("derived_from") or [])) if x)
    return bool(ENTRY.search(ids) or WORDS.search(str(pv.get("source") or "")))


def is_past(plan) -> bool:
    return any(l.role != "context" and of_the_past(l) for l in getattr(plan, "layers", None) or [])


def realms(plan, l) -> bool:
    """Whether a layer holds the realms of a map that shows several: with today's countries left out, they are the countries it names."""
    import map_plan as mp
    import map_render as mr
    if not of_the_past(l) or l.kind != "polygon" or l.role == "context" or "on" in (names := (plan.spec or {}).get("names") or {}) and not names["on"]:
        return False
    return mp.scale_tier(mp_scale(plan))["tier"] in mr.COUNTRY_NAME_TIERS


def lakes(plan, gdf):
    """The lakes a map of the past draws: a lake behind a dam of the last century was not there."""
    if gdf is None or "featurecla" not in getattr(gdf, "columns", ()) or not is_past(plan):
        return gdf
    return gdf[gdf["featurecla"].astype(str) != "Reservoir"]


def _told(plan) -> bool:
    """Whether the map's own words already say whose shore it is."""
    spec = getattr(plan, "spec", None) or {}
    els = spec.get("elements") or {}
    texts = [str(v.get("text") or "") if isinstance(v, dict) else str(v or "") for v in (spec.get("title"), spec.get("subtitle"), *els.values())]
    texts += [str((els.get("title") or {}).get("subtitle") or "")] if isinstance(els.get("title"), dict) else []
    return any(re.search(r"\b(shore|coast|water)\w*\b.{0,40}\btoday|\btoday\W?s?\b.{0,20}\b(shore|coast|water)", t, re.I | re.S) for t in texts)


def shore_note(plan, said: bool = True) -> str | None:
    """On a map close enough for it to matter, the shore of today under what stood then is said: a harbour's fill moved it by a street or two.
    `said`: not where the map's own words say it."""
    ground = [b for b in getattr(plan, "basemap", None) or [] if b.get("kind") in ("land", "lake", "tiles")]
    if getattr(plan, "look", "classic") == "classic" or not ground or not is_past(plan):
        return None
    import map_plan as mp
    if said and _told(plan):
        return None
    return "The shore and the water are today's." if mp.scale_denominator(plan) <= SHORE_SCALE else None


def to_coast(plan) -> None:
    """The realms' coast is coarser than the map's: strips of land no realm holds ran along every shore. Land within reach of a realm, and of no realm, is
    given to the nearest one, where it is a rim of what the layer holds. Only areas change; the rows, their values and what lies in the sea stay."""
    import geom as gk
    import numpy as np
    import shapely
    land = next((b["gdf"] for b in getattr(plan, "basemap", None) or [] if b.get("kind") == "land" and b.get("gdf") is not None and len(b["gdf"])), None)
    if land is None:
        land = next((b["gdf"] for b in getattr(plan, "basemap", None) or [] if b.get("kind") == "country" and b.get("gdf") is not None and len(b["gdf"])), None)
    if land is None or getattr(plan, "look", "classic") == "classic" or gk.is_degrees(plan.crs):
        return
    reach = COAST_MM / 1000.0 * mp_scale(plan)
    for l in plan.layers:
        if l.kind != "polygon" or l.role == "context" or not of_the_past(l) or l.gdf is None or len(l.gdf) < 1 or len(l.gdf) > 2000:
            continue
        own = shapely.make_valid(np.asarray(l.gdf.geometry.values, dtype=object))
        near = shapely.make_valid(np.asarray(land.geometry.values, dtype=object))
        held = shapely.union_all(own)
        shore = shapely.intersection(shapely.union_all(near), gk.widened(held, reach))
        free = shapely.difference(shore, held)
        parts = [g for g in shapely.get_parts(free) if g.geom_type == "Polygon" and g.area > 0]
        if not parts or sum(g.area for g in parts) > COAST_SHARE * held.area:      # buildings and wharves are no realms: a church grew over its town
            continue
        tree, more = shapely.STRtree(own), {}
        for g in parts:
            hit = sorted(tree.query(g, predicate="dwithin", distance=reach), key=lambda i, g=g: shapely.distance(own[i], shapely.point_on_surface(g)))
            left = g
            for i in hit:
                take = left if i == hit[-1] else shapely.intersection(left, own[i].buffer(reach / 2))
                if take.is_empty:
                    continue
                more.setdefault(int(i), []).append(take)
                left = shapely.difference(left, take)
                if left.is_empty:
                    break
        if not more:
            continue
        geoms = own.copy()
        for i, add in more.items():
            geoms[i] = shapely.make_valid(shapely.union_all([own[i], *add]))
        l.gdf = l.gdf.set_geometry(geoms, crs=l.gdf.crs)
        plan.notes.append(f"layer '{l.id}': its coast is coarser than the map's; land up to {reach / 1000:.0f} km from a realm and in none was given to the nearest one ({len(more)} realm(s))")


def mp_scale(plan) -> float:
    import map_plan as mp
    return float(mp.scale_denominator(plan))
