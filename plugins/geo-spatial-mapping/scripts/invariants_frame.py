"""invariants_frame: what holds for the frame of every surface (docs/spec-fix-the-class-2026-12-24.md 5.3).

    locator(part)     006 on the same: the map's window on its locator
    print_(part)      001 to 004 on a sheet, an atlas page or a video's picture: the window drawn against what was to be shown
    page(part)        001 on a page as opened: the box it was to open on against the ground in view, at each size
    between(parts)    005 over the pages of a time atlas: one frame

Every measurement reads the display parts (display/frame.py writes them); the limits are those the builders keep to.
"""
from __future__ import annotations

import limits
from invariants import finding

SPARE = limits.get("asked_window_cut_max")   # a share of the asked width or height this small past the edge is no cut
SIDE = {"left": "west", "bottom": "south", "right": "east", "top": "north"}
TURNED_DEG = limits.get("locator_turned_max")
WORLD = limits.get("world_page_degrees_min")   # a box this many degrees wide is a world page's, which no phone holds whole


def _cut(growth: dict) -> list[str]:
    return [f"{SIDE[k]} ({-v:.0%})" for k, v in growth.items() if v < -SPARE]


def print_(part: dict) -> list[dict]:
    fr, on, out = part.get("frame") or {}, part["surface"], []
    grown = fr.get("growth") or {}
    if not grown:
        return out
    what = {"asked": "the box asked for", "set": "the box set", "region": "the region", "data": "the map's data"}[fr["by"]]
    if fr.get("crop"):
        past = [SIDE[k] for k, v in grown.items() if v > SPARE]
        if past:
            out.append(finding("MAP-INV-003", f"{on}: ground outside the box is drawn at the {' and '.join(past)}, though the map is cut to it", {"growth": grown}))
    elif lost := _cut(grown):
        out.append(finding("MAP-INV-001", f"{on}: {what} is cut at the {' and '.join(lost)}", {"growth": grown}))
    if fr.get("holds") is not None and fr["holds"] < limits.get("frame_place_holds_min"):
        out.append(finding("MAP-INV-002", f"{on}: {fr['holds']:.0%} of what the map shows lies in its frame", {"holds": fr["holds"]}))
    if fr.get("exact") and fr.get("scale", 1.0) < 1.0 - limits.get("frame_asked_growth_max") - 0.005:
        out.append(finding("MAP-INV-004", f"{on}: {what} is drawn at {fr['scale']:.0%} of the size it could have, to make room for the map's elements", {"scale": fr["scale"]}))
    return out


def locator(part: dict) -> list[dict]:
    loc = (part.get("frame") or {}).get("locator") or {}
    out = []
    if loc.get("holds", 1.0) < 1.0 - SPARE:
        out.append(finding("MAP-INV-006", f"{part['surface']}: {loc['holds']:.0%} of the map's window lies on its locator", dict(loc)))
    if loc.get("turned", 0.0) > TURNED_DEG:
        out.append(finding("MAP-INV-006", f"{part['surface']}: the locator's north is turned {loc['turned']:g} degrees from the map's", dict(loc)))
    return out


def page(part: dict) -> list[dict]:
    out = []
    for s in part.get("seen") or []:
        st = s.get("state") or {}
        box, view = st.get("box"), st.get("view")
        if not box or not view or box[2] - box[0] >= WORLD or box[2] <= box[0] or box[3] <= box[1]:
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        turn = 360.0 * round(((view[0] + view[2]) - (box[0] + box[2])) / 720.0)                # a page past the 180th meridian counts on
        grown = {"left": (box[0] + turn - view[0]) / w, "bottom": (box[1] - view[1]) / h, "right": (view[2] - box[2] - turn) / w, "top": (view[3] - box[3]) / h}
        if lost := _cut(grown):
            out.append(finding("MAP-INV-001", f"page, {s.get('size')}: the opening view cuts the box it was to show at the {' and '.join(lost)}", {"growth": {k: round(v, 3) for k, v in grown.items()}}))
    return out


def between(parts: list) -> list[dict]:
    """The pages of a time atlas and the frames of its video are one place at several times."""
    same = [p for p in parts if (p.get("frame") or {}).get("shared")]
    if len(same) < 2:
        return []
    a = same[0]["frame"]["drawn"]
    tol = SPARE * max(a[2] - a[0], a[3] - a[1])
    moved = [p["surface"] for p in same[1:] if any(abs(x - y) > tol for x, y in zip(a, p["frame"]["drawn"], strict=True))]
    return [finding("MAP-INV-005", f"{same[0]['surface']} and {', '.join(moved)}: pages of one series are drawn in another window", {"surfaces": moved})] if moved else []


def of_part(part: dict) -> list[dict]:
    return page(part) if part.get("seen") else print_(part) + locator(part)
