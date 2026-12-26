#!/usr/bin/env python3
"""admin1_now: the first-level units as they are now, where the bundled Natural Earth table still holds the ones they merged from (5.25.16).

    current(gdf)    the table with each group of data/admin1-now.yaml joined into its new unit (name, code, one shape); others unchanged
    now_code(code)  the code of the unit an old code belongs to now ("NO-05" -> "NO-34"), or the code itself
    replaced(code)  whether a reform divided or redrew this unit, or any unit of this country, since the table was drawn (Kenya's provinces)
    standing(gdf)   the units a map can name: current(), without the replaced ones
"""
from __future__ import annotations

import functools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmap_common as gc  # noqa: E402



@functools.lru_cache(maxsize=1)
def _doc() -> dict:
    try:
        return gc.load_yaml(gc.plugin_root() / "data" / "admin1-now.yaml") or {}
    except OSError:
        return {}


def table() -> list[dict]:
    return list(_doc().get("merged") or [])


def replaced(code: str) -> bool:
    old, c = {str(x) for m in _doc().get("replaced") or [] for x in m["from"]}, str(code).strip().upper()
    return c in old or c.split("-")[0] in old or "-" not in c and any(x.startswith(c + "-") for x in old)


def standing(gdf):
    out = current(gdf)
    return out if out is None or "iso_3166_2" not in out.columns else out[~out["iso_3166_2"].astype(str).map(replaced)]


def now_code(code: str) -> str:
    return next((str(m["code"]) for m in table() if str(code).strip().upper() in [str(x) for x in m["from"]]), str(code))


def current(gdf):
    """The table with merged units joined. A table without ISO 3166-2 codes, or one that already holds the new units, is returned as it is."""
    if gdf is None or not len(gdf) or "iso_3166_2" not in gdf.columns:
        return gdf
    import pandas as pd
    import shapely
    codes = gdf["iso_3166_2"].astype(str)
    out = gdf
    for m in table():
        old = out[out["iso_3166_2"].astype(str).isin([str(x) for x in m["from"]])]
        if not len(old) or (codes == str(m["code"])).any():
            continue
        row = old.iloc[[int(shapely.area(old.geometry.values).argmax())]].copy() if len(old) > 1 else old.iloc[[0]].copy()
        for c in row.columns:
            if c == "name" or c == "name_en" or (c == "name_local" and isinstance(row[c].iloc[0], str)):
                row[c] = str(m["name"])
            elif c.startswith("name_"):
                row[c] = None                             # the old unit's name in another language is not the new one's
        row["iso_3166_2"] = str(m["code"])
        shape = shapely.make_valid(shapely.union_all(list(old.geometry.values), grid_size=None))
        row = row.set_geometry([shape], crs=gdf.crs)
        pt = shape.representative_point()
        if {"latitude", "longitude"} <= set(row.columns) and gdf.crs is not None and gdf.crs.is_geographic:
            row["latitude"], row["longitude"] = float(pt.y), float(pt.x)
        out = pd.concat([out.drop(index=old.index), row])
    return out if out is gdf else out.reset_index(drop=True)
