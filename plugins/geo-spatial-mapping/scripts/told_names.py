#!/usr/bin/env python3
"""told_names: the quarters a map's message names, placed before the others on the sheet and the page (5.32.3).

    message_hoods(plan, cfg)     the runs of one to three words of the message, as name keys, that a quarter's stem is matched against
    place_told(...)              a told quarter that found no room on its middle stands beside it, then over the smallest symbols
    told_first(kept, told, cap)  the told quarters are kept whatever the cap, the others fill what is left
    pop_value(v)                 a quarter's population as a number (Overture leaves most empty)
    strip_code(text)             "Kibera,DC" (a division's code after a comma) is Kibera
    emphasis_attr(layer, esc)    data-emphasis on a supporting or background layer's group
    order_hoods(g)               the page's quarters: the districts first and, of one quarter's names, the shortest

Kept apart from map_render and webmap so those files do not grow (tools/size_budget.py).
"""
from __future__ import annotations

import re
from dataclasses import replace

from display import names as dn


def pop_value(v) -> float:
    """62-16: Overture leaves most quarters' population empty (NaN), and NaN or 0 is NaN, so every such name had a priority of NaN and the
    placing order was arbitrary."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f else 0.0


def hood_prio(subtype, pop, told: bool) -> float:
    """A quarter's placing priority: a district over a quarter, then by population, and a quarter the message names before all (62-15)."""
    return (2.0 if subtype == "macrohood" else 1.0) + pop_value(pop) / 1e7 + (10.0 if told else 0.0)


def message_hoods(plan, cfg: dict) -> set:
    """62-15: the runs of one to three words of the map's message, as name keys ("eastleigh", "kariobangi north"), that a neighbourhood's
    stem is matched against (names.message_places false: none). A quarter the message names (Eastleigh, Kibera and Kariobangi in Nairobi)
    is placed first, as names.message_places does for towns; it was one of 61 candidates and lost its room to quieter quarters."""
    if str(cfg.get("message_places", True)).lower() in ("false", "off"):
        return set()
    w = dn.key(plan.spec.get("message") or "").split()
    return {" ".join(w[i:i + n]) for n in (1, 2, 3) for i in range(len(w) - n + 1)}


def strip_code(text) -> str:
    """62-28: "Kibera,DC" (a division's code after a comma) is Kibera, and was written as a second name beside it."""
    return re.sub(r"\s*,\s*[A-Z]{1,3}\.?\s*$", "", str(text))


def place_told(le, cands, told: set, res, map_rect, room: list, taken: list, size: float, floor, strong, gap: float, cap_h: float, stem):
    """62-15: a quarter the message names that finds no room on its middle (Eastleigh among a dense city's sites) stands beside it, a step
    out, as a land's name does (label_engine BESIDE_MM). Where even that finds no room (Kibera and Eastleigh among hundreds of small site
    dots), the name may lie over the smallest symbols (narrower and lower than its letters), under its halo; never over another name or a
    larger symbol. res.placed gains what is placed."""
    lost = [replace(c, kind="point", radius=le.BESIDE_MM, far=True) for c in cands
            if stem(c.text) in told and c.text not in {p.text for p in res.placed}]
    if not lost:
        return
    res2 = le.place(lost, map_rect, room + [p.rect for p in res.placed], size, 500, floor, avoid=strong)
    res.placed = list(res2.placed) + list(res.placed)
    still = [c for c in lost if c.text not in {p.text for p in res.placed}]
    if still:
        big = [r.grown(gap) for r in taken if (r.x1 - r.x0) >= cap_h or (r.y1 - r.y0) >= cap_h]
        res3 = le.place(still, map_rect, big + [p.rect for p in res.placed], size, 500, floor, avoid=strong)
        res.placed = list(res3.placed) + list(res.placed)


def told_first(kept: list, told: set, cap: int, stem) -> list:
    """The told quarters whatever the cap; the others, strongest first, fill what is left of it."""
    mine = [p for p in kept if stem(p.text) in told]
    return mine + [p for p in kept if stem(p.text) not in told][:max(0, cap - len(mine))]


def emphasis_attr(layer, esc) -> str:
    """62-20: a supporting layer says so, so the furniture reading measures the cover of the layers the message is about."""
    emph = getattr(layer, "emphasis", "primary")
    return f' data-emphasis="{esc(emph)}"' if emph in ("supporting", "background") else ""


def order_hoods(g):
    """62-28: the page's quarters, the districts first and, of one quarter's names, the shortest ("Kibera" before "Kibera,DC")."""
    return g.assign(_k=(g["subtype"] != "macrohood").astype(int), _n=g["name"].astype(str).str.len()).sort_values(["_k", "_n"], kind="stable")


def seen(have: set, stem_: str) -> bool:
    """62-28: whether this quarter is already named on the page ("Kibera,DC" after "Kibera"); it is from now on."""
    if stem_ in have:
        return True
    have.add(stem_)
    return False


def web_told(f: dict, told: set, stem_: str, fit: int, max_zoom: int) -> dict:
    """62-22: a quarter the message names is named from the opening view and before the others, as on the sheet; the page named
    Kariobangi and Dandora but not Eastleigh or Kibera."""
    if stem_ in told:
        p = f["properties"]
        p["min_zoom"], p["prio"], p["msg"] = round(float(min(max_zoom, fit)), 1), round(p["prio"] * 100.0, 1), 1
    return f
