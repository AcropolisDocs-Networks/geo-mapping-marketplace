#!/usr/bin/env python3
"""peak_labels: the named summits of a mountain that stand too close to name apart (5.22.0, run day 5, item 14).

Fuji's crater rim carries eight named peaks within a few hundred metres; on a map of the mountain they fell within a few millimetres of each
other, and their eight labels were set in a tangle round the summit that a reader (and the cold read) could not match to their dots. A point
layer of peaks (a `natural` column of peak or volcano, an `ele` or `elevation` column, or a layer named for peaks or summits) has its labels
thinned before they are placed: of the named peaks within CLUSTER_MM of each other on the sheet, the highest is named, its label saying how
many more stand round it ("Ken-ga-mine and 7 more peaks"), and the others keep their dots unnamed. The labels are offered highest first.

    labels:
    - {layer: peaks, field: name, peaks: auto}       # auto (the default): on a layer of peaks; true: on any point layer; false: off
      cluster_mm: 4                                    # how close counts as one summit on the sheet

The methods note says how many names were held back and where.
"""
from __future__ import annotations

import re

import numpy as np

CLUSTER_MM = 4.0
ELEV_FIELDS = ("ele", "elevation", "elev", "elev_m", "height", "altitude")
PEAK_WORDS = re.compile(r"peak|summit|mountain|volcano|crater", re.I)


def elevation_field(gdf, lb: dict) -> str | None:
    f = lb.get("elevation_field")
    if f and f in gdf.columns:
        return str(f)
    return next((c for c in ELEV_FIELDS if c in gdf.columns), None)


def is_peaks(layer, gdf, lb: dict) -> bool:
    """Whether a labels entry is for a layer of peaks: peaks true, or auto with a natural column of peaks or volcanoes, or a peak layer name."""
    want = lb.get("peaks", "auto")
    if want is False or str(want).lower() == "false":
        return False
    if want is True or str(want).lower() == "true":
        return True
    if "natural" in gdf.columns:
        nat = gdf["natural"].astype(str).str.lower()
        if nat.isin(["peak", "volcano"]).mean() >= 0.5:
            return True
    words = " ".join(str(x) for x in (getattr(layer, "id", ""), getattr(layer, "title", ""), (getattr(layer, "spec", None) or {}).get("name", "")))
    return bool(PEAK_WORDS.search(words)) and elevation_field(gdf, lb) is not None


def _elev(v) -> float:
    try:
        return float(str(v).replace(",", "").split()[0].rstrip("m"))
    except (TypeError, ValueError, IndexError):
        return float("nan")


def thin(gdf, idx, vals, mx, my, lb: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """The rows to name, their texts and their priorities (the elevation), and stats {held, clusters}. idx: candidate rows; mx, my: every
    row's sheet position (mm)."""
    idx = np.asarray(idx, dtype=int)
    vals = np.asarray(vals, dtype=object)
    ef = elevation_field(gdf, lb)
    el = np.array([_elev(v) for v in gdf[ef].to_numpy()[idx]]) if ef else np.full(len(idx), np.nan)
    r = float(lb.get("cluster_mm") or CLUSTER_MM)
    order = np.argsort(-np.where(np.isfinite(el), el, -1e9), kind="stable")
    keep, held, extra = [], 0, {}
    used = np.zeros(len(idx), bool)
    for j in order:
        if used[j]:
            continue
        used[j] = True
        x, y = float(mx[idx[j]]), float(my[idx[j]])
        near = [q for q in range(len(idx)) if not used[q] and abs(float(mx[idx[q]]) - x) <= r and abs(float(my[idx[q]]) - y) <= r
                and (float(mx[idx[q]]) - x) ** 2 + (float(my[idx[q]]) - y) ** 2 <= r * r]
        for q in near:
            used[q] = True
        held += len(near)
        keep.append(j)
        if near:
            extra[j] = len(near)
    keep = np.array(sorted(keep, key=lambda j: list(order).index(j)), dtype=int)
    texts = np.array([str(vals[j]) + (f" and {extra[j]} more peak{'s' if extra[j] > 1 else ''}" if j in extra else "") for j in keep], dtype=object)
    prio = np.where(np.isfinite(el[keep]), el[keep], -1e9) if len(keep) else np.zeros(0)
    return idx[keep], texts, prio.astype("float64"), {"held": int(held), "clusters": int(len(extra))}
