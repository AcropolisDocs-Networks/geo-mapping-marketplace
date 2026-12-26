"""display.disputed: ground one state holds and another claims (data/disputed-ground.yaml), decided once for the sheet and the page (5.29.0, first pass 36-50).

    held(x, y, iso)      whether a place the tables give to `iso` lies on such ground: it is named in English, in neither side's own words
    region(name, iso)    whether a first-level unit is such ground filed with its holder: it is not named as one of the holder's regions
    note(plan)           "Country borders follow Natural Earth's de facto view.", on a map of a region that shows such ground
"""
from __future__ import annotations

import functools
import limits  # noqa: E402

NOTE = "Country borders follow Natural Earth's de facto view."
SEEN = limits.get("disputed_ground_seen_min")   # the least part of the map's window such ground takes before the map says so


@functools.lru_cache(maxsize=1)
def areas() -> list[dict]:
    import gmap_common as gc
    try:
        return list((gc.load_yaml(gc.plugin_root() / "data" / "disputed-ground.yaml") or {}).get("areas") or [])
    except OSError:
        return []


def held(x, y, iso) -> bool:
    return any(str(iso).upper() == a["held_by"] and a["held_by"] != a["claimed_by"] and a["box"][0] <= x <= a["box"][2] and a["box"][1] <= y <= a["box"][3] for a in areas())


def region(name, iso=None) -> bool:
    return any(str(name).strip().lower() in [str(r).lower() for r in a.get("regions") or []] and (not iso or str(iso).upper() in (a["held_by"], "-99")) for a in areas())


def note(plan) -> str | None:
    import map_plan as mp
    if getattr(plan, "look", "classic") == "classic" or not getattr(plan, "tpl", None) or mp.scale_tier(mp.scale_denominator(plan))["tier"] in ("world", "continental"):
        return None
    if not any(b.get("kind") == "country" and ".world.country.ne" in str((b.get("entry") or {}).get("id")) for b in getattr(plan, "basemap", None) or []):
        return None
    w = mp.ground_window(plan).unrolled()
    size = max((w[2] - w[0]) * (w[3] - w[1]), 1e-9)
    for a in areas():
        x0, y0, x1, y1 = a["box"]
        both = max(0.0, min(x1, w[2]) - max(x0, w[0])) * max(0.0, min(y1, w[3]) - max(y0, w[1]))
        if both >= SEEN * size:
            return NOTE
    return None
