"""first_names: the names a map puts first get their place first, with a leader when there is no room at the dot.

`labels[].priority_field` orders the names of a layer, and `label_engine.place` tries them in that order; but a hub where three lines meet has
its neighbours' dots on every side, so the first name of all was dropped and the small stops round it were named. The names that were asked
for first and found no room at their dot take a place a little way off with a leader, and the others are then set round them.
"""
from __future__ import annotations

import limits

FEW, FEW_SHARE = int(limits.get("few_areas_max")), limits.get("few_areas_share_max")
BESIDE_FEW = int(limits.get("names_beside_few_max"))


def _cid(c) -> object:
    return (c.style or {}).get("_cid")


def few_small_areas(plan) -> bool:
    """Whether a map is about a handful of areas that fill next to nothing of its frame: the first stop of a tour of four parks named forty-six cities
    round four specks."""
    import shapely
    data = [l for l in plan.layers if l.role != "context" and getattr(l, "emphasis", "primary") == "primary" and l.gdf is not None and len(l.gdf)]
    if not data or any(l.kind != "polygon" or len(l.gdf) > FEW for l in data) or plan.extent is None:
        return False
    x0, y0, x1, y1 = plan.extent
    return sum(float(shapely.area(l.gdf.geometry.values).sum()) for l in data) < FEW_SHARE * max((x1 - x0) * (y1 - y0), 1e-9)


def ahead(cands: list, res) -> list:
    """The candidates left out although one with a lower priority was placed, the most wanted first."""
    got = {(p.style or {}).get("_cid") for p in res.placed}
    low = min((c.priority for c in cands if _cid(c) in got), default=None)
    if low is None:
        return []
    return sorted((c for c in cands if _cid(c) not in got and c.priority > low), key=lambda c: -c.priority)


def settle(plan, cands: list, first: list, res, frame, area, taken: list, size: float, floor: float, cost, type_: dict, out: list, kept: list):
    """`first` set with leaders, then the rest placed round them. The drawing goes to `out`, its boxes to `kept`; -> the new placement,
    which lists those set with a leader in `led` and `led_boxes`."""
    import label_engine as le
    import map_extras as mex
    svg, rects, led = mex.leader_labels(plan, first, frame, taken, size, type_["weight"] or 400, type_["color"])
    if not led:
        return res
    ids = {_cid(c) for c in led}
    boxes = [r.grown(le.PAD_MM) for r in rects]
    lines = mex.leader_boxes(led, rects)
    more = le.place([c for c in cands if _cid(c) not in ids], area, [*taken, *boxes, *lines], size, 400, floor, cost=cost)
    more.led, more.led_boxes = [*led], boxes
    out.append(svg)
    kept += boxes + lines
    return more
