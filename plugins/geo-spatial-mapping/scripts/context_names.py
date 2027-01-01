"""context_names: names for the context pack's roads when the ground is not a vector-tile file (5.23.0).

Cold reads of the golden flow, firefly and vector-field maps (2026-12-08) all asked the same thing: "what are the faint grey lines crossing the
map?". On a vector-tile ground the larger roads are named along their lines (map_render, 1.12.0); on the bundled Natural Earth or TIGER ground
the context pack's roads were drawn with no name and, by rule, no key (context is never keyed). This gives them the same treatment: the
roads the pack drew, with a name built from the file's own columns (Natural Earth's route number as "Highway 10", TIGER's FULLNAME), for the
road-name pass map_render already runs on tile grounds, on maps at 1:1,000,000 and larger. A flow_assign layer's network (marked
`_name_lines` by map_types) is named first, the same way: the streets the volumes are put on.
"""
from __future__ import annotations
import geom as gk

MAX_SCALE = 1_000_000          # roads are named on maps at this scale and larger
NAME_COLS = ("FULLNAME", "fullname", "name_en", "name", "label", "ref")


def _name(row, cols, numbers: bool = True) -> str | None:
    for c in cols:
        v = row.get(c)
        if v is None or (isinstance(v, float) and v != v):
            continue
        t = str(v).strip()
        if not t or t.lower() in ("nan", "none", "0"):
            continue
        if numbers and t.replace(".", "").isdigit():                   # Natural Earth keeps only the route number
            return f"Highway {t.split('.')[0]}"
        return t
    return None


def interstates(g) -> list:
    """"I-90" for each road of the bundled file that is one (data/interstates.yaml), None for the rest: the file keeps the number alone, and "Highway 90"
    is no road a reader in Seattle knows."""
    import gmap_common as gc
    if not {"type", "sov_a3", "name"} <= set(g.columns) or g.crs is None:
        return [None] * len(g)
    boxes = {str(k): v for k, v in (gc.load_yaml(gc.plugin_root() / "data" / "interstates.yaml") or {}).items()}
    hit = [str(n).split(".")[0] if t == "Major Highway" and s == "USA" and str(n).split(".")[0] in boxes else None
           for t, s, n in zip(g["type"], g["sov_a3"], g["name"], strict=True)]
    if not any(hit):
        return hit
    at = gk.measure(g, "EPSG:4326").geometry.bounds
    mid = zip((at.minx + at.maxx) / 2, (at.miny + at.maxy) / 2, strict=True)
    return [f"I-{n}" if n and any(w <= x <= e and s <= y <= t for w, s, e, t in boxes[n]) else None for n, (x, y) in zip(hit, mid, strict=True)]


def road_names(plan, den: float | None = None, tiles=None):
    """A GeoDataFrame (the map's CRS) of the roads to name along their lines, or None when there are none: first the lines of a layer marked
    `_name_lines` (a flow_assign network: map_types), then the tile ground's own road names (`tiles`) or, with none, the context pack's drawn
    roads, longest first."""
    import pandas as pd
    import geopandas as gpd
    own = _named(plan, [l for l in getattr(plan, "layers", []) or [] if (getattr(l, "spec", None) or {}).get("_name_lines")
                        and getattr(l, "kind", None) == "line" and getattr(l, "gdf", None) is not None and len(l.gdf)], OWN_COLS)
    if tiles is not None and len(tiles):
        rest = tiles
    elif den is not None and den > MAX_SCALE:
        rest = None
    else:
        rest = _named(plan, [l for l in getattr(plan, "layers", []) or [] if getattr(l, "role", None) == "context"
                             and getattr(l, "context_kind", None) == "roads" and getattr(l, "gdf", None) is not None and len(l.gdf)], NAME_COLS)
    parts = [g for g in (own, rest) if g is not None and len(g)]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    crs = parts[0].crs
    return gpd.GeoDataFrame(pd.concat([parts[0][["name", "geometry"]], gk.measure(parts[1], crs)[["name", "geometry"]]], ignore_index=True),
                            geometry="geometry", crs=crs)


OWN_COLS = ("name", "NAME", "FULLNAME", "street", "road", "road_name", "street_name", "ref")


def _named(plan, layers, name_cols):
    if not layers:
        return None
    import geopandas as gpd
    import pandas as pd
    parts = []
    for l in layers:
        g = l.gdf
        cols = [c for c in name_cols if c in g.columns]
        if not cols:
            continue
        names = [_name(r, cols, numbers=name_cols is NAME_COLS) for r in g[cols].to_dict("records")]
        if name_cols is NAME_COLS:
            names = [i or n for i, n in zip(interstates(g), names, strict=True)]
        if getattr(plan, "crs", None) is not None and g.crs is not None:
            g = gk.measure(g, plan.crs)
        parts.append(gpd.GeoDataFrame({"name": names}, geometry=g.geometry.values, crs=g.crs))
    if not parts:
        return None
    out = pd.concat(parts, ignore_index=True)
    out = gpd.GeoDataFrame(out, geometry="geometry", crs=parts[0].crs)
    out = out[out["name"].notna()]
    if not len(out):
        return None
    # one line per name (a road comes in many pieces), longest first
    out = out.dissolve(by="name", as_index=False)
    import shapely
    out["geometry"] = [shapely.line_merge(g) if g.geom_type == "MultiLineString" else g for g in out.geometry]
    out = out.assign(_len=out.geometry.length).sort_values("_len", ascending=False).drop(columns="_len").reset_index(drop=True)
    return out
