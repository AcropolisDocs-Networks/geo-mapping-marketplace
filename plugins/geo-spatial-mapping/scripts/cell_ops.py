#!/usr/bin/env python3
"""cell_ops: cell positions to sites (5.32.3), kept apart from geo_ops so that file does not grow.

    cell_sites    {radio: LTE | NR, net, mcc, gnb_bits, merge_m}    OpenCelliD cells grouped into the sites that carry them
    merge_disc    each site takes the points within a distance of it, the most crowded first (voronoi merge_how: disc)
    merge_chain   points linked by any pair closer than a distance are one site (voronoi merge_how: chain)

cell_sites is an op of geo_ops (OPS["cell_sites"]), so it runs from a MapSpec layer's `ops:`, from geo_analyze.py and from
`gmap.py data derive`, with a record like every other op.
"""
from __future__ import annotations

import numpy as np


def merge_chain(xy, mm: float):
    """Sites linked by any pair closer than mm are one site (single linkage). On a dense layer the links chain across a whole city."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    pr = cKDTree(xy).query_pairs(mm, output_type="ndarray")
    return connected_components(coo_matrix((np.ones(len(pr)), (pr[:, 0], pr[:, 1])), shape=(len(xy), len(xy))), directed=False)


def merge_disc(xy, mm: float):
    """5.32.3 (62-7): each site takes the points not yet taken within mm of it, the point with the most neighbours first,
    so no site is wider than twice mm. Linked in a chain (merge_chain), 120 m merged 14,512 of Nairobi's 17,221 cell positions into
    one site."""
    from scipy.spatial import cKDTree
    tree = cKDTree(xy)
    near = tree.query_ball_point(xy, mm)
    lab = np.full(len(xy), -1, dtype=int)
    k = 0
    for i in np.argsort(-np.array([len(v) for v in near]), kind="stable"):
        if lab[i] >= 0:
            continue
        take = [j for j in near[i] if lab[j] < 0]
        lab[take] = k
        k += 1
    return k, lab


def merge_points(m, p: dict, crs):
    """voronoi's merge_m and merge_how (5.32.3, 62-7 and 62-10): (the sites, merged, and the note, or None)."""
    import geopandas as gpd
    import shapely
    import geo_ops as go
    merged_note = None
    mm = go.to_metres(p["merge_m"], "m", "merge_m")[0]
    xy = shapely.get_coordinates(m.geometry.values)
    how = str(p.get("merge_how") or "disc")
    if how not in ("disc", "chain"):
        raise go.OpsError("merge_how is disc (each site takes the points within merge_m of it) or chain (points linked in a chain)")
    k, lab = (merge_chain if how == "chain" else merge_disc)(xy, mm)
    if k < len(m):
        keep = m.reset_index(drop=True).copy()
        keep["_site"] = lab
        keep["merged_n"] = keep.groupby("_site")["_site"].transform("size")
        # 5.32.3 (62-10): a merged site keeps only the fields its points agree on; the first point's cell id, radio or range
        # would have stood for all of them
        gname = keep.geometry.name
        for c in [c for c in keep.columns if c not in (gname, "_site", "merged_n")]:
            if (keep.groupby("_site")[c].nunique(dropna=False) > 1).any():
                keep[c] = keep[c].where(keep["merged_n"] == 1)
        cx = keep.groupby("_site").geometry.apply(lambda g: shapely.get_coordinates(g.values).mean(axis=0))
        keep = keep.drop_duplicates("_site").set_index("_site")
        keep = gpd.GeoDataFrame(keep.drop(columns=[keep.geometry.name]), geometry=gpd.points_from_xy([v[0] for v in cx.loc[keep.index]],
                                [v[1] for v in cx.loc[keep.index]]), crs=crs).reset_index(drop=True)
        merged_note = (f"{len(m) - len(keep)} site(s) within {go._fmt(mm)} m of another were merged ({len(m)} points, {len(keep)} sites; `merged_n` counts them"
                       + ("; points linked in a chain were one site" if how == "chain" else
                          f"; each site took the points within {go._fmt(mm)} m of it, the most crowded first") + ")")
        m = keep
    return m, merged_note


# 5.32.3 (62-11): OpenCelliD lists cells, not sites, so a best-server map of its rows gave one "site" per cell position (17,221 in
# central Nairobi, 110 m apart) or, merged by distance, a tessellation set by the merge radius. An LTE cell id is the eNodeB id x 256 plus
# the cell's own number (3GPP TS 36.300 and TS 36.413, the 28-bit E-UTRAN cell identity: 20-bit eNB id, 8-bit cell id), so the cells of
# one eNodeB are one site; for NR the gNB id takes the cell identity's high bits, gnb_bits of them (22 to 32, TS 38.413; default 24).
def cell_sites(gdf, p: dict, ctx):
    """The body of geo_ops.op_cell_sites."""
    import geo_ops as go
    import geopandas as gpd
    import pandas as pd
    import shapely
    need = [c for c in ("radio", "mcc", "net", "cell") if c not in gdf.columns]
    if need:
        raise go.OpsError(f"cell_sites needs OpenCelliD's columns radio, mcc, net and cell (missing: {', '.join(need)})")
    if go._families(gdf) - {"Point"}:
        raise go.OpsError("cell_sites needs the cells as points")
    radio = str(p.get("radio") or "LTE").upper()
    if radio not in ("LTE", "NR"):
        raise go.OpsError("cell_sites groups LTE cells by eNodeB or NR cells by gNB (radio: LTE | NR); GSM and UMTS cell ids hold no site id")
    d = gdf[gdf["radio"].astype(str).str.upper() == radio].copy()
    if p.get("net") is not None:
        nets = {int(v) for v in go._list(p["net"])}
        d = d[pd.to_numeric(d["net"], errors="coerce").isin(nets)]
    if p.get("mcc") is not None:
        d = d[pd.to_numeric(d["mcc"], errors="coerce").isin({int(v) for v in go._list(p["mcc"])})]
    if d.empty:
        raise go.OpsError(f"cell_sites: no {radio} cell is left to group" + (f" (net {p.get('net')})" if p.get("net") is not None else ""))
    cell = pd.to_numeric(d["cell"], errors="coerce").astype("Int64")
    if radio == "LTE":
        d["site_id"] = (cell // 256).astype("Int64")
        how = "eNodeB id = cell id // 256 (TS 36.413)"
    else:
        bits = int(p.get("gnb_bits", 24))
        if not 22 <= bits <= 32:
            raise go.OpsError("gnb_bits is 22 to 32 (TS 38.413)")
        d["site_id"] = (cell // (2 ** (36 - bits))).astype("Int64")
        how = f"gNB id = the cell identity's top {bits} bits (TS 38.413)"
    d = d[d["site_id"].notna()]
    xy = shapely.get_coordinates(d.geometry.values)
    d["_x"], d["_y"] = xy[:, 0], xy[:, 1]
    g = d.groupby(["mcc", "net", "site_id"], as_index=False).agg(cells=("cell", "size"), _x=("_x", "mean"), _y=("_y", "mean"))
    try:
        from adapters.coverage import network_names
        names = network_names()
    except Exception:  # noqa: BLE001 - the name is a label only
        names = {}
    g["network"] = [names.get(f"{int(m)}-{int(n)}", f"{int(m)}-{int(n)}") for m, n in zip(g["mcc"], g["net"])]
    # one mast often carries several eNodeBs (one per band or layer), whose cells OpenCelliD places at the same estimate: the sites of
    # one network at one position (or within merge_m of it) are one site, so a best-server area is never shared and counted twice
    out = gpd.GeoDataFrame(g.drop(columns=["_x", "_y"]), geometry=gpd.points_from_xy(g["_x"], g["_y"]), crs=gdf.crs)
    mm = go.to_metres(p["merge_m"], "m", "merge_m")[0] if p.get("merge_m") else 0.0
    crs_m, _why = go.measure_crs(out, "distance", ctx=ctx)
    xy_m = shapely.get_coordinates(go._in_measure(out, crs_m).geometry.values)
    lab = np.full(len(out), -1, dtype=int)
    k = 0
    for _key, idx in out.groupby(["mcc", "net"]).indices.items():
        kk, ll = merge_disc(xy_m[idx], max(mm, 0.01))
        lab[idx] = ll + k
        k += kk
    n_sites = len(out)
    if k < n_sites:
        out["_g"] = lab
        out["_x"], out["_y"] = shapely.get_coordinates(out.geometry.values)[:, 0], shapely.get_coordinates(out.geometry.values)[:, 1]
        ids = out.groupby("_g")["site_id"].apply(lambda v: ";".join(str(int(x)) for x in sorted(v)))
        agg = out.groupby("_g").agg(mcc=("mcc", "first"), net=("net", "first"), network=("network", "first"), cells=("cells", "sum"),
                                    enodebs=("site_id", "size"), _x=("_x", "mean"), _y=("_y", "mean"))
        agg["site_id"] = ids
        out = gpd.GeoDataFrame(agg.drop(columns=["_x", "_y"]).reset_index(drop=True),
                               geometry=gpd.points_from_xy(agg["_x"], agg["_y"]), crs=gdf.crs)
    else:
        out["enodebs"] = 1
    per = out.groupby("network").size().sort_values(ascending=False)
    note = (f"{len(d):,} {radio} cell(s) grouped into {n_sites:,} {'eNodeB' if radio == 'LTE' else 'gNB'}(s) by {how}, each placed at the mean "
            f"of its cells' positions (OpenCelliD's positions are estimates from measurements, not surveyed masts)"
            + (f"; {n_sites - len(out):,} shared a position" + (f" or stood within {go._fmt(mm)} m" if mm else "") + " with another of their "
               "network and were taken as one site (`enodebs` counts them)" if len(out) < n_sites else "")
            + f": {len(out):,} site(s), " + ", ".join(f"{k} {v:,}" for k, v in per.items()) + ".")
    return go.OpResult(out, [note], [], go._prov("cell_sites", p, len(gdf), len(out), None))
