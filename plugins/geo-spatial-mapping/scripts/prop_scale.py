"""prop_scale (5.22.0, run day 4, item 12): the default size of the largest proportional symbol.

The default was 14 pt (4.9 mm) at every scale, so on a Letter world map the 137-airport United States circle read small against a whole
continent. On a world or continental map with no `symbol.max_size`, the largest symbol is now MAX_SHARE of the map frame's shorter side,
between 14 pt and MAX_PT. A regional, metro or local map of a few symbols takes `sized_few_share_max` of the frame, since they are what the
map is about and have the room; one of many symbols keeps 14 pt.
"""
from __future__ import annotations

import limits

DEFAULT_PT = 14.0
MAX_PT = 40.0
MAX_SHARE = 0.07            # of the frame's shorter side
PT_MM = 0.3528


def default_max_size(plan, n: int | None = None) -> float | None:
    """The largest symbol's diameter in points for this plan and a layer of `n` symbols, or None to keep the 14 pt default."""
    import layout as lo
    import map_plan as mp
    try:
        tier = mp.scale_tier(mp.scale_denominator(plan))["tier"]
        rect = lo.rect_of(plan.tpl["map"])
    except Exception:  # noqa: BLE001 - without a frame the default stands
        return None
    if tier not in ("world", "continental") and (not (n and n <= limits.get("sized_few_max")) or getattr(plan, "look", "") == "classic"):
        return None
    pt = min(rect.w, rect.h) * (MAX_SHARE if tier in ("world", "continental") else limits.get("sized_few_share_max")) / PT_MM
    pt = max(DEFAULT_PT, min(MAX_PT, pt))
    return round(pt, 1) if pt > DEFAULT_PT + 0.5 else None
