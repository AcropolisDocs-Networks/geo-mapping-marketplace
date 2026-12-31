#!/usr/bin/env python3
"""svg_groups: a plugin SVG with some kinds of its groups taken out (5.15.0, shared by the evaluator and the camera tour).

    import svg_groups as sg
    sg.variant(svg_text, {"data", "context"}, drop_page=True)     # the furniture alone, on a see-through page

Kinds, from the groups' classes (attention.FURNITURE and attention.CONTEXT are the one list of them):
  furniture   the title, legend, locator, logo, north arrow, footer, scale bar, callouts, data table, charts, story text
  context     the ground, names, graticule, focus mask and lift, relief, context or contour layers, and whatever else is drawn in the map
              frame and is neither furniture nor data
  data        every other map layer and the data labels
`drop_text` takes out every text element too; `drop_page` the page fill and the map frame's fill (classes gm-page, gm-frame-bg), so what
is left is drawn on nothing.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from attention import CONTEXT, FURNITURE  # noqa: E402

DATA_TEXT = ("gm-labels",)
PAGE = ("gm-page", "gm-frame-bg")
PANEL_ID = re.compile(r"^p\d+-(?=gm-)")                 # 5.25.16: a sheet's panel writes its ids as p1-gm-layer-..., the same kinds as a single map's


def kind_of(el) -> str | None:
    """'furniture', 'context', 'data' or None for one element of the sheet, by its class and id."""
    cls = (el.get("class") or "").split()
    gid = PANEL_ID.sub("", el.get("id") or "")
    if any(c.startswith(FURNITURE) for c in cls):
        return "furniture"
    if any(c.startswith(CONTEXT) for c in cls) or (gid.startswith("gm-layer-") and el.get("data-role") in ("context", "contour")):
        return "context"
    if gid.startswith("gm-layer-") or any(c.startswith(DATA_TEXT) for c in cls):
        return "data"
    p = el.getparent()
    if p is not None and p.get("id") == "gm-map" and cls and not any(c in PAGE for c in cls):
        return "context"                                 # whatever else stands in the map frame lies on the map: contour values, a section's line
    return None


SUPPORTING = ("supporting", "background")


def has_supporting(svg_text: str) -> bool:
    """5.32.3 (62-20): the sheet has a data layer drawn as supporting or background and one drawn at full strength."""
    return bool(re.search(r'data-emphasis="(?:supporting|background)"', svg_text)) and bool(
        re.search(r'<g id="(?:p\d+-)?gm-layer-[^"]*" data-layer="[^"]*"(?![^>]*data-emphasis=)(?![^>]*data-role="(?:context|contour)")', svg_text))


def variant(svg_text: str, drop: set[str], drop_text: bool = False, drop_page: bool = False, drop_supporting: bool = False) -> str:
    """The SVG with the groups of the kinds in `drop` removed (see the module docstring); `drop_supporting` also takes out the data layers
    drawn as supporting or background (5.32.3, 62-20: a best-server mesh over the whole frame made all of it the data's focus)."""
    from lxml import etree
    import map_preview as pv
    root = etree.fromstring(svg_text.encode("utf-8"), pv._parser())
    ns = "{http://www.w3.org/2000/svg}"
    kill = []
    # 5.20.0 (run day 2, item 4): a path too: the focus mask is one <path class="gm-focus-mask">, and it was left in the tour's furniture overlay
    for g in root.iter(f"{ns}g", f"{ns}svg", f"{ns}image", f"{ns}rect", f"{ns}path"):
        if kind_of(g) in drop or (drop_page and any(c in PAGE for c in (g.get("class") or "").split())) or (
                drop_supporting and g.get("data-emphasis") in SUPPORTING and kind_of(g) == "data"):
            kill.append(g)
    if drop_text:
        kill += list(root.iter(f"{ns}text"))
    for el in kill:
        p = el.getparent()
        if p is not None:
            p.remove(el)
    return etree.tostring(root, encoding="unicode")
