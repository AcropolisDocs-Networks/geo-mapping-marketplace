"""locator: what a locator names (5.29.0; specification "fix the class", W6).

`main_unit` is the county a metro area's locator names, `wide_places` where a name lies widest on a piece of land, `country_spot` the place of a
country's name on the small map, in full or by its shorter form."""
from __future__ import annotations

import re

import limits
import numpy as np
import shapely
import textmeasure as tm
from label_engine import Rect

PT = tm.PT_MM
NAMED_SHARE = limits.get("locator_named_share")
NAME_EDGE_MM = limits.get("locator_name_edge_mm")


def main_unit(touch, nm_col: str, wpoly, spec: dict | None) -> int:
    """The unit a metro locator names. A Denver map whose window held more of Jefferson County than of Denver was
    labelled Jefferson. A unit the title, the message or the place names comes first; then the one under the window's centre; then the one
    with the most of the window, as before. -> its row position in `touch`."""
    sp = spec or {}
    el = ((sp.get("elements") or {}).get("title") or {}) if isinstance(sp.get("elements"), dict) else {}
    ext = sp.get("extent") if isinstance(sp.get("extent"), dict) else {}
    reg = sp.get("region") if isinstance(sp.get("region"), dict) else {}
    text = " ".join(str(x or "") for x in (el.get("text"), el.get("subtitle"), sp.get("message"), ext.get("place"), reg.get("place")))
    low = text.lower()
    names = [str(x or "") for x in (touch[nm_col] if nm_col in touch.columns else touch.get("NAME", [""] * len(touch)))]
    hits = []
    for i, nm in enumerate(names):
        core = re.sub(r"\s+(county|city and county|parish|borough|census area|municipality|district)$", "", nm.strip(), flags=re.I).strip()
        core = re.sub(r"^(city and county of|city of|county of)\s+", "", core, flags=re.I).strip()
        if len(core) >= 3 and re.search(r"\b" + re.escape(core.lower()) + r"\b", low):
            hits.append((core.lower(), i))
    # 5.29.0 (panel): the longest name in the title won, so "Albany-Schenectady-Troy" with Albany in the middle was named Schenectady
    # County, and an atlas whose message speaks of Worcester named that county on the page of Keene, where only its edge shows. A name inside a
    # longer one is not named by it, a county at the edge of the window is not what the map is about, and of several the one with the most counts
    held = {i: touch.geometry.iloc[i].intersection(wpoly).area for c_, i in hits if not any(c_ != o and c_ in o for o, _ in hits)}
    land = sum(g.intersection(wpoly).area for g in touch.geometry if g is not None)
    held = {i: a for i, a in held.items() if a >= NAMED_SHARE * land}
    if held:
        return max(held, key=held.get)
    try:
        c = wpoly.centroid
        inside = [i for i, g in enumerate(touch.geometry) if g is not None and g.contains(c)]
        if inside:
            return inside[0]
    except Exception:  # noqa: BLE001
        pass
    return int(np.argmax([g.intersection(wpoly).area for g in touch.geometry]))


def wide_places(part, n: int = 9) -> list:
    """Where a name lies widest on a piece of land: the middle of its longest stretch at each of `n` heights, the longest first."""
    x0, y0, x1, y1 = part.bounds
    runs = [max(shapely.get_parts(part.intersection(shapely.LineString([(x0, y), (x1, y)]))), key=shapely.length, default=None)
            for y in np.linspace(y0, y1, n + 2)[1:-1]]
    return [shapely.line_interpolate_point(r, 0.5, normalized=True) for r in sorted((r for r in runs if r is not None and r.length > 0), key=shapely.length, reverse=True)]


def said_ways(name: str, pt: float, track: float) -> list[tuple[str, float]]:
    """A name on a locator in full and, where a country has one, by its shorter form ("United States"), in capitals, each with its width."""
    import map_plan as mp
    short = name.split(" of ")[0]
    ways = [mp.upper_name(x) for x in ([name, short] if " " in short and short != name else [name])]
    return [(x, tm.width_mm(x, pt, 500) + track * max(len(x) - 1, 0)) for x in ways]


def country_spot(c: dict, pt: float, w: float, h: float, taken: list) -> tuple | None:
    """A country's name on a locator: at the middle of its land, else where its land is widest and clear of the box; the country the map lies in goes by its
    shorter name where the whole one finds no place. -> (words, tracking, rect) or None."""
    track = pt * PT * 0.12
    for words, wide in said_ways(c["name"], pt, track)[:2 if c.get("home") else 1]:
        for x, y in [(c["x"], c["y"]), *(c.get("spots") or [])]:
            x = min(max(x, wide / 2 + NAME_EDGE_MM), w - NAME_EDGE_MM - wide / 2)
            r = Rect(x - wide / 2, y - pt * PT * 0.5, x + wide / 2, y + pt * PT * 0.5)
            if wide <= w - 2 * NAME_EDGE_MM and r.y0 >= NAME_EDGE_MM and r.y1 <= h - NAME_EDGE_MM and not any(r.hits(q) for q in taken):
                return words, track, r
    return None
