"""area_said: the data's own areas that carry their names, as the towns inside them see them.

  told(text)                    a label without the figure it closes with: "Iztapalapa 37%" says Iztapalapa
  places(plan)                  [(name key, a point of the feature, its shape when it is an area)] of the features the map labels, in degrees
  by_its_area(places, k, pt)    whether the area a place lies in already says its name
  Print(plan, said)             the two questions a sheet asks of each town: is it said, and does it give way to the area's own name
"""
from __future__ import annotations

import re

import geom as gk
import limits
from display import names as dn

GIVE_WAY = int(limits.get("quarters_give_way_names_min"))
_FIGURE = re.compile(r"(?<=[^\W\d])[\s:,(]+[+\-−]?[$€£]?\d[\d.,\s]*(?:%|[a-zA-Zµ²³/]{1,5})?\)?\s*$")


def told(text) -> str:
    """A label without the figure it closes with, where a name of letters is left: a borough labelled with its share was read as another place
    than the town in it, and both were named. A number that is part of the name stays ("Paris 13", "District 9")."""
    t = str(text).replace("\n", " ").strip()
    m = _FIGURE.search(t)
    if not m or sum(c.isalpha() for c in t[:m.start()]) < 3 or not re.search(r"[%.,$€£²³]|\d\s*[a-zA-Zµ]", m.group(0)):
        return t
    return t[:m.start()].rstrip(" :,(") or t


def places(plan) -> list:
    import cartogram
    import map_plan as mp
    import map_render as mr
    out = []
    for lb in (getattr(plan, "spec", None) or {}).get("labels") or []:
        l = next((x for x in plan.layers if x.id == lb.get("layer")), None)
        fld = lb.get("field")
        if l is None or not fld or getattr(l, "gdf", None) is None or fld not in l.gdf.columns or not len(l.gdf):
            continue
        g = gk.degrees(cartogram.page_circles(l.gdf, l.spec)[mp.label_rows(lb, l.gdf, l.id)])
        for v, p, shp in zip(g[fld].tolist(), g.geometry.representative_point(), g.geometry, strict=True):
            if v is not None and v == v and p is not None and not p.is_empty:
                out.append((mr.name_key(told(v)), p, shp if shp.geom_type in ("Polygon", "MultiPolygon") else None))
    return out


def by_its_area(places_: list, key: str, pt) -> bool:
    """A town inside a labelled area of its own name is said by that label: Mesa's dot lay far from the point of the Mesa district."""
    import map_render as mr
    return any(shp is not None and (mr.says_place(k, key) or dn.same_place(k, key)) and shp.intersects(pt) for k, _p, shp in places_)


def names_a_place(key: str) -> bool:
    """A name of letters: districts told by number ("17") say nothing of where the reader is, and their towns stay."""
    return any(c.isalpha() for c in key) and not any(c.isdigit() for c in key)


class Print:
    """`said`: the keys of the labels that found room; an area whose own label did not is still named by its town."""

    def __init__(self, plan, said):
        import math
        import map_plan as mp
        window = mp.ground_window(plan)
        keys = {str(k) for k, _x, _y in said or ()}
        self.places = [q for q in places(plan) if q[2] is not None and q[0] in keys] if keys else []
        mid = math.cos(math.radians(max(-80.0, min(80.0, (window[1] + window[3]) / 2))))
        self.close = (window[2] - window[0]) * mid < dn.KEEP_TOWNS_DEG
        self.told = [q for q in self.places if names_a_place(q[0])]
        self.rules = self.close and len(self.told) >= GIVE_WAY

    def on_sheet(self, plan, frame):
        """The named areas as one shape in sheet mm, None where they do not rule."""
        import geopandas as gpd
        import numpy as np
        import shapely
        if not self.rules:
            return None
        g = gk.measure(gpd.GeoDataFrame(geometry=[shp for _k, _p, shp in self.told], crs="EPSG:4326"), plan.crs)
        return shapely.transform(shapely.union_all(gk.valid(np.asarray(g.geometry.values, dtype=object))), lambda xy: np.column_stack(frame.to_mm(xy[:, 0], xy[:, 1])))

    def says(self, key: str, lon: float, lat: float) -> bool:
        import shapely
        return bool(self.places) and by_its_area(self.places, key, shapely.Point(lon, lat))

    def holds(self, lon: float, lat: float) -> bool:
        """Where a close map's own areas carry their names, the towns in them are not named: eleven villages of the gazetteer stood larger and darker than
        the sixteen boroughs the map was about."""
        import shapely
        return self.rules and any(shp.intersects(shapely.Point(lon, lat)) for _k, _p, shp in self.told)
