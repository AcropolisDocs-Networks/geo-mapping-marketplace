"""waters: the large lakes and lagoons of the detailed ground, by name (5.29.0).

Natural Earth's lakes name the world's large ones. The Lagos Lagoon, the largest water on a map of Lagos, is not among them, and had no name
on the print or the page though the ground that drew it knows it.

  of           the waters large enough in the frame to be named
  on_sheet     their names as candidates of the print's labels
  on_page      their names as features of the page's names
  ice_polygons whether an area layer is glaciers or land ice
  water_ink    the ink of streams, shores and the edges of ice
"""
from __future__ import annotations

import re

import geom as gk
import label_engine as le
import shapely


def of(plan):
    """A frame with `name`, in the map's own projection; None where the ground names no large water."""
    return next((b["named"] for b in plan.basemap if b.get("kind") == "lake" and b.get("named") is not None and len(b["named"])), None)


def _middle(shape):
    """The middle of the widest water."""
    return shapely.centroid(shapely.maximum_inscribed_circle(shape))


def on_sheet(plan, frame, have: set, covered) -> list:
    """A candidate for each of them that `have` does not name and that no solid data hides (`covered`: a tree of what it covers)."""
    import map_render as mr
    g, out = of(plan), []
    if g is None:
        return out
    for name, s in zip(g["name"].astype(str), mr.to_sheet(g, frame, True)[0], strict=True):
        if s is None or s.is_empty or name in have:
            continue
        p = _middle(s)
        if covered is None or not len(covered.query(p, predicate="intersects")):
            out.append(le.Candidate(name, "area", float(p.x), float(p.y), 1e6 + s.area, avail_w=s.bounds[2] - s.bounds[0], shape=s,
                                    style={"tier": "water", "kind": "lake", "shape": s}))
    return out


def on_page(plan, names_col: dict, fit, decimals: int) -> int:
    """Added to the page's names, from the zoom the page opens at. -> how many."""
    g = of(plan)
    have = {str((f.get("properties") or {}).get("name")) for f in names_col.get("features") or []}
    g = g[~g["name"].astype(str).isin(have)] if g is not None else []
    if not len(g):
        return 0
    at = gk.measure(g.set_geometry(_middle(g.geometry.values), crs=g.crs), "EPSG:4326").geometry
    names_col.setdefault("features", []).extend(
        {"type": "Feature", "properties": {"name": str(n), "tier": "water", "min_zoom": round(float(fit), 1), "prio": 1e6, "kind": "lake"},
         "geometry": {"type": "Point", "coordinates": [round(float(p.x), decimals), round(float(p.y), decimals)]}}
        for n, p in zip(g["name"], at, strict=True))
    return len(g)


ICE_WORDS = re.compile(r"\b(glaciers?|ice ?caps?|ice ?fields?|ice ?sheets?|glaciar(es)?|gletscher|glaci[aä]r(er|erna)?|isbre(er)?)\b", re.I)


def ice_polygons(l) -> bool:
    """Whether a polygon layer is glaciers or land ice, by its id, title or source."""
    if getattr(l, "kind", None) != "polygon":
        return False
    sp = l.spec if isinstance(getattr(l, "spec", None), dict) else {}
    src = sp.get("source") if isinstance(sp.get("source"), dict) else {}
    words = (l.id, sp.get("name"), getattr(l, "title", ""), src.get("id"), str(src.get("path") or "").rsplit("/", 1)[-1], src.get("layer"))
    return any(ICE_WORDS.search(re.sub(r"[_.\-/]", " ", str(x))) for x in words if x)


def water_ink(t: dict) -> str:
    """The colour of a stream, a lake's shore and a glacier's edge: the one water names are set in."""
    import map_render as mr
    return mr.water_label_color(t)
