"""What a web page's search knows: every name and word a reader sees in a layer's popups and labels, not one field of one layer.

    fields(l, popup, asked, label)       {"name": the column a row of the list is called by (None: the popup's heading), "also": the text columns
                                         that find it too}
    name_of(props, how, popup)           a feature's name for the list
    index(col, how, popup)               the names and places of a layer whose features travel as tiles
    packed(col, how, popup)              the same of a very large one, packed for a <script> block

The page's own half is assets/web/find.js. A column with a handful of values over many features (a class) is left to the key: it would answer
a search with every feature it has.
"""
from __future__ import annotations

import base64
import gzip
import re
import struct

import numpy as np
import limits  # noqa: E402

NAME_COLUMNS = ("NAME", "name", "NAMELSAD")
CLASS_VALUES = int(limits.get("search_class_values_max"))   # a text column with at most this many values, on more than three features each, is a class and not a name
WORDS_MAX = int(limits.get("search_value_letters_max"))   # a value longer than this is a note, not a word to search by


def _texts(s) -> list[str]:
    return [str(v).strip() for v in s.tolist() if v is not None and v == v and str(v).strip()]


def _names_things(s) -> bool:
    """Whether a column holds words a person would type for one of its features."""
    if not (s.dtype == object or str(s.dtype) in ("string", "str", "category")):
        return False
    vals = _texts(s)
    if not vals or max(len(v) for v in vals) > WORDS_MAX:
        return False
    n = len(set(vals))
    return n > CLASS_VALUES or len(vals) <= 3 * n


def fields(l, popup: dict | None, asked: str | None, label: str | None) -> dict | None:
    """None when nothing in the layer has a name."""
    pop, cols = popup or {}, list(l.gdf.columns)
    head = [c for c in re.findall(r"\{([^{}]+)\}", str(pop.get("heading") or "")) if c in cols]
    name = asked if asked in cols else None
    if name is None and not (head or pop.get("title") in cols):
        name = next((c for c in (label, *NAME_COLUMNS) if c and c in cols), None)
    seen = [c for c in (label, pop.get("title"), *head, *(pop.get("fields") or [])) if c in cols and c != name]
    also = [c for c in dict.fromkeys(seen) if c not in (pop.get("numbers") or []) and (c == label or _names_things(l.gdf[c]))]
    if name is None and not head and pop.get("title") not in cols and not also:
        return None
    return {**({"name": name} if name else {}), **({"also": also} if also else {})}


def name_of(props: dict, how: dict, popup: dict | None) -> str | None:
    pop = popup or {}
    if how.get("name") and props.get(how["name"]) not in (None, ""):
        return str(props[how["name"]])
    if pop.get("heading"):
        said = re.sub(r"\{([^{}]+)\}", lambda m: "" if props.get(m.group(1)) is None else str(props[m.group(1)]), str(pop["heading"]))
        return re.sub(r"\s+", " ", said).strip() or None
    v = props.get(pop.get("title")) if pop.get("title") else None
    return str(v) if v not in (None, "") else next((str(props[c]) for c in how.get("also") or [] if props.get(c) not in (None, "")), None)


def index(col: dict, how: dict, popup: dict | None) -> dict:
    """{t: names, x, y: a place on each, a: the other words that find it, joined by U+001F}."""
    import shapely
    from shapely.geometry import shape
    t, x, y, a = [], [], [], []
    for f in col.get("features") or []:
        p = f.get("properties") or {}
        v = None if p.get("_pe") else name_of(p, how, popup)
        if v is None:
            continue
        g = shape(f["geometry"])
        at = g if g.geom_type == "Point" else shapely.point_on_surface(g)
        t.append(v)
        x.append(round(at.x, 5))
        y.append(round(at.y, 5))
        a.append("\x1f".join(str(p[c]).replace("\x1f", " ") for c in how.get("also") or [] if p.get(c) not in (None, "") and str(p[c]) != v))
    return {"t": t, "x": x, "y": y, **({"a": a} if any(a) else {})}


def packed(col: dict, how: dict, popup: dict | None) -> tuple[str, int, int]:
    """1.0.0 (TODO M14): a little-endian header (count, text bytes), the names joined by U+001F (padded to 4 bytes), then the longitudes and
    latitudes as int32 at 1e-5 degree; gzip, then base64 for a <script> block. The page unpacks it with the browser's DecompressionStream.
    -> (base64 text, entries, packed bytes)."""
    si = index(col, {k: v for k, v in how.items() if k == "name"} or how, popup)
    txt = "\x1f".join(s.replace("\x1f", " ") for s in si["t"]).encode("utf-8")
    txt += b"\0" * ((4 - len(txt) % 4) % 4)
    xs = np.round(np.asarray(si["x"], float) * 1e5).astype("<i4")
    ys = np.round(np.asarray(si["y"], float) * 1e5).astype("<i4")
    raw = struct.pack("<II", len(si["t"]), len(txt)) + txt + xs.tobytes() + ys.tobytes()
    gz = gzip.compress(raw, 6, mtime=0)
    return base64.b64encode(gz).decode("ascii"), len(si["t"]), len(gz)
