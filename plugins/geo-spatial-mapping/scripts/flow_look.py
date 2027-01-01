"""flow_look: how a flow layer and the two ends of its flows look when nobody said.

  sides(points, dx, dy)            (places the flows start from, places they end at)
  spread(points, dx, dy, values)   the same with how far the largest flow stands over the middle one, kept with the op's record
  names_column(points, op, starts) the column that names the origins where none is called so: the one column of words with a name of its own a place
  settle(layer, provs)             after the ops: widths, classes, the key's title and which end is the marked one

The place the map is about is where the flows meet. Commuters into one downtown were drawn with fifteen heavy squares, each called "Origin", round
one pale dot nobody named: the single end is the marked one, whichever end it is.
"""
from __future__ import annotations

import limits
import numpy as np

EVEN_SPREAD = limits.get("flow_even_spread_max")      # largest over middle flow up to which even steps tell the widths apart
BEND_NOTE = "right of travel"


def sides(points, dx, dy) -> tuple[int, int]:
    import geom as gk
    g = gk.measure(points, "EPSG:4326").geometry
    ok = np.isfinite(dx) & np.isfinite(dy)
    starts = {(round(x, 6), round(y, 6)) for x, y, k in zip(g.x, g.y, ok, strict=True) if k}
    ends = {(round(float(x), 6), round(float(y), 6)) for x, y, k in zip(dx, dy, ok, strict=True) if k}
    return len(starts), len(ends)


def spread(points, dx, dy, values) -> dict:
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v) & (v > 0)]
    return {"sides": list(sides(points, dx, dy)), "spread": round(float(v.max() / np.median(v)), 3) if v.size else None}


def names_column(points, op: dict, starts: int) -> str | None:
    if starts < 2:
        return None
    used = {str(v) for v in op.values() if isinstance(v, str)}
    found = []
    for c in points.columns:
        if c == points.geometry.name or c in used or str(points[c].dtype) not in ("object", "string", "str"):
            continue
        v = points[c].dropna().astype(str).str.strip()
        if len(v) == len(points) and v.nunique() == starts and v.str.contains(r"[^\W\d_]{3}").all():
            found.append(str(c))
    return found[0] if len(found) == 1 else None


def _last(provs, op: str) -> dict | None:
    return next((p for p in reversed(list(provs or [])) if isinstance(p, dict) and p.get("op") == op), None)


def settle(layer: dict, provs) -> None:
    p = _last(provs, "flow_lines")
    if p is not None and p.get("sides"):
        _widths(layer, p)
    p = _last(provs, "flow_ends")
    if p is not None and p.get("sides") and str(layer.get("why") or "").startswith("a flow map marks"):
        _ends(layer, p)


def _widths(layer: dict, p: dict) -> None:
    import reader_words as rw
    layer.setdefault("value_field", "flow")
    sym = layer.setdefault("symbol", {})
    if layer["value_field"] != "flow" or not isinstance(sym, dict):
        return
    sym.setdefault("graduated", True)
    sym.setdefault("nodes", False)                          # a flow's two ends are places of their own, not stops on its line
    c = layer.get("classification") or {}
    if set(c) <= {"method"} and str(c.get("method") or "auto") == "auto":
        layer["classification"] = {"method": "pretty"} if p.get("spread") and p["spread"] <= EVEN_SPREAD else {"method": "auto"}
    key = layer.setdefault("legend", {})
    if isinstance(key, dict):
        if p.get("value") and not key.get("title"):
            word = rw.label(p["value"])
            key["title"] = word[:1].upper() + word[1:]      # the widths are the commuters, not the homes they leave
        if 1 in p["sides"] and BEND_NOTE in str(key.get("note") or ""):
            key.pop("note")                                 # every line meets at one place: which way they go is plain


def _ends(layer: dict, p: dict) -> None:
    starts, ends = p["sides"]
    key = layer.setdefault("legend", {})
    if p.get("which") == "origin" and starts > 1 and key.get("label") == "Origin":
        key["label"] = layer["name"] = "Origins"
    if p.get("which") == "destinations" and ends == 1 and key.get("label") == "Destinations":
        key["label"] = layer["name"] = "Destination"
    if ends != 1 or starts < 2:
        return
    if p.get("which") == "destinations":
        layer.update(symbol={"shape": "square", "size": 8, "color": "@brand.categorical.2", "stroke": "@brand.background"}, emphasis="primary")
    else:
        layer.update(symbol={"shape": "circle", "size": 4.2, "color": "@brand.accent"}, emphasis="supporting")
