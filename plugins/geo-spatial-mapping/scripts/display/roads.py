"""display.roads: the streets of an OpenStreetMap layer by road group, the larger roads wider and darker, at widths that suit the map's scale.

    settle(plan, layers)       a line layer with a `highway` column and no classes, colour or width of its own is classed by road group; the notes
    group(v)                   the group of one highway value, by its place in GROUPS
    share(plan)                how much of its full width a road keeps at this scale
    wanted(plan)               MAP-GND-006: the map's words speak of streets and it draws none

A motorway drawn 1.6 mm wide reads as a motorway on a city map; over a country the same line is kilometres wide and buries the subject.
"""
from __future__ import annotations

import re

import limits

GROUPS = (("Motorways and trunk roads", ("motorway", "trunk"), "road_motorway_mm"),
          ("Main roads", ("primary", "secondary"), "road_main_mm"),
          ("Tertiary roads", ("tertiary",), "road_tertiary_mm"),
          ("Local streets", ("residential", "unclassified", "living_street", "service", "road", "busway"), "road_local_mm"),
          ("Paths and tracks", ("pedestrian", "footway", "cycleway", "path", "track", "steps", "bridleway", "corridor"), "road_path_mm"))
REST = "Other ways"


def group(v) -> int | None:
    h = str(v or "").strip().lower().removesuffix("_link")
    return next((i for i, (_n, ks, _w) in enumerate(GROUPS) if h in ks), None)


def share(plan) -> float:
    """Full width at a city's scale, then thinner with the cube root of the scale: eight times smaller a scale, half the width."""
    import map_plan as mp
    full = limits.get("road_full_scale")
    return max(limits.get("road_width_share_min"), min(1.0, (full / max(float(mp.scale_denominator(plan) or full), 1.0)) ** (1 / 3)))


def settle(plan, layers) -> list[str]:
    notes = []
    if getattr(plan, "look", "classic") == "classic":
        return notes
    for l in layers:
        ly = l.spec or {}
        sym = ly.get("symbol") or {}
        if l.kind != "line" or l.role not in ("lines",) or l.value_field or ly.get("classification") or getattr(l, "gdf", None) is None:
            continue
        if "highway" not in l.gdf.columns or any(k in sym for k in ("color", "width", "widths_mm")) or (ly.get("road_classes") is False):
            continue
        grp = [group(v) for v in l.gdf["highway"].tolist()]
        present = sorted({g for g in grp if g is not None})
        if len(present) < 2:
            continue
        rest, k = [REST] if any(i is None for i in grp) else [], share(plan)
        l.gdf = l.gdf.assign(_road=[GROUPS[i][0] if i is not None else REST for i in grp])
        order = [GROUPS[i][0] for i in present] + rest
        l.value_field = ly["value_field"] = "_road"
        ly["classification"] = {"method": "categorical", "order": order, "ordered": True, "strong": "first"}
        least = limits.get("road_least_mm")
        ly["symbol"] = dict(sym, _road_widths=[round(max(least, limits.get(w) * k), 3) for w in [GROUPS[i][2] for i in present] + ["road_path_mm"] * len(rest)])
        notes.append(f"layer '{l.id}': the streets are drawn by road group from OpenStreetMap's highway tag ({', '.join(order)}), the larger "
                     f"roads wider and darker{f', at {k:.0%} of their width at this scale' if k < 1 else ''} (road_classes: false draws them all alike)")
    return notes


STREET_WORDS = re.compile(r"\b(streets?|roads?|junctions?|intersections?|highways?|motorways?)\b", re.I)


def wanted(plan) -> None:
    """MAP-GND-006: a city's map whose words speak of streets and that draws none: "found to the street" had no street to be read against."""
    import map_plan as mp
    if plan.look == "classic" or mp.scale_denominator(plan) > limits.get("streets_wanted_scale_max") or any(b.get("kind") in ("tiles", "vector-tiles", "wms") for b in plan.basemap or []):
        return
    spec, els = plan.spec, plan.spec.get("elements") or {}
    title = els.get("title") if isinstance(els.get("title"), dict) else {}
    words = [spec.get("message"), title.get("text"), title.get("subtitle"), *(str(x) for l in plan.layers if l.role != "context" for x in getattr(getattr(l, "cls", None), "labels", None) or [])]
    drawn = any(l.kind == "line" and STREET_WORDS.search(f"{l.id} {getattr(l, 'title', '')} {(l.provenance or {}).get('source') or ''}") for l in plan.layers)
    if drawn or not any(STREET_WORDS.search(str(w or "")) for w in words):
        return
    plan.findings.append({"id": "MAP-GND-006", "severity": "WARN", "detail": None,
                          "message": "the map's words speak of streets, and no street is drawn under it: bring them in (gmap.py need add \"main roads\"; the library's "
                                     "ref.infrastructure.world.road.overture reads a window up to 0.6 degrees wide) or put a tile basemap under the map"})
