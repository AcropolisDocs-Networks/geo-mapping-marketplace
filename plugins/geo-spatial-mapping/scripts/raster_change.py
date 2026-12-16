#!/usr/bin/env python3
"""raster_change: the change between two rasters of one place, as a layer a map or a page can draw (5.25.6, run 13 item 39).

A swipe compare of February and April snow opened with the western Alps on one side and the eastern Alps on the other, so no mountain was
seen at both dates. The change itself is the layer that answers "what changed": every cell of the later raster set on the earlier one's grid,
then either the difference (later minus earlier) or, with --threshold, four classes: 1 lost (at or over the threshold before, under it
after), 2 gained, 3 kept, 0 neither (written as nodata, so it draws as nothing).

    raster_change.py EARLIER.tif LATER.tif --out change.tif [--threshold 40] [--nodata 255]

On the road it is a data step (gmap.py data step), and then it reads the step contract: GMAP_STEP_IN is [earlier, later] and GMAP_STEP_OUT
[the change file]; --threshold and --nodata may still be given. Beside the output: <out>.change.json (the inputs, the method, the counts).
Draw the classes with raster: {classes: [1, 2, 3], labels: [Lost, Gained, Kept]} or categorical colours; draw a difference with a diverging
ramp (palette brand_diverging, midpoint 0).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

CLASS_LABELS = {1: "Lost", 2: "Gained", 3: "Kept"}


class ChangeError(Exception):
    def __init__(self, msg: str, code: int = gc.EXIT_USAGE):
        super().__init__(msg)
        self.code = code


def change(earlier, later, out, *, threshold: float | None = None, nodata: float | None = None) -> dict:
    """Write the change raster on the earlier raster's grid. -> a record (inputs, method, counts, file)."""
    import numpy as np
    import rasterio
    from rasterio.warp import Resampling, reproject
    earlier, later, out = Path(earlier), Path(later), Path(out)
    for p in (earlier, later):
        if not p.is_file():
            raise ChangeError(f"no raster at {p}")
    with rasterio.open(earlier) as a_ds:
        a = a_ds.read(1).astype("float64")
        prof = a_ds.profile.copy()
        nd_a = a_ds.nodata if nodata is None else nodata
        b = np.full(a.shape, np.nan)
        with rasterio.open(later) as b_ds:
            nd_b = b_ds.nodata if nodata is None else nodata
            src = b_ds.read(1).astype("float64")
            if nd_b is not None:
                src[src == nd_b] = np.nan
            reproject(src, b, src_transform=b_ds.transform, src_crs=b_ds.crs, dst_transform=a_ds.transform, dst_crs=a_ds.crs,
                      resampling=Resampling.nearest, src_nodata=np.nan, dst_nodata=np.nan)
    if nd_a is not None:
        a[a == nd_a] = np.nan
    valid = ~np.isnan(a) & ~np.isnan(b)
    counts: dict = {}
    if threshold is not None:
        t = float(threshold)
        cls = np.zeros(a.shape, dtype="uint8")
        was, now = (a >= t) & valid, (b >= t) & valid
        cls[was & ~now] = 1
        cls[~was & now & valid] = 2
        cls[was & now] = 3
        counts = {CLASS_LABELS[k]: int((cls == k).sum()) for k in CLASS_LABELS}
        prof.update(dtype="uint8", count=1, nodata=0, compress="deflate")
        data, method = cls, f"classes against the threshold {t:g}: 1 lost, 2 gained, 3 kept; 0 (nodata) neither or no data"
    else:
        diff = np.where(valid, b - a, np.nan).astype("float32")
        prof.update(dtype="float32", count=1, nodata=float("nan"), compress="deflate")
        data, method = diff, "later minus earlier, on the earlier raster's grid (nearest cell)"
        if valid.any():
            counts = {"min": float(np.nanmin(diff)), "max": float(np.nanmax(diff)), "mean": float(np.nanmean(diff))}
    out.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out, "w", **prof) as dst:
        dst.write(data, 1)
    rec = {"tool": "raster_change", "earlier": str(earlier), "later": str(later), "file": str(out), "method": method,
           "threshold": threshold, "cells": int(valid.sum()), "counts": counts}
    out.with_suffix(".change.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("earlier", nargs="?")
    ap.add_argument("later", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--threshold", type=float)
    ap.add_argument("--nodata", type=float)
    a = ap.parse_args(argv)
    ins, outs = [a.earlier, a.later], [a.out]
    if not all(ins) and os.environ.get("GMAP_STEP_IN"):
        ins = json.loads(os.environ["GMAP_STEP_IN"])
        outs = json.loads(os.environ.get("GMAP_STEP_OUT") or "[]") or outs
    if len(ins) < 2 or not all(ins) or not outs or not outs[0]:
        print("raster_change: give EARLIER LATER --out FILE (or run it as a data step with two inputs and one output)", file=sys.stderr)
        return gc.EXIT_USAGE
    try:
        rec = change(ins[0], ins[1], outs[0], threshold=a.threshold, nodata=a.nodata)
    except ChangeError as ex:
        print(f"raster_change: {ex}", file=sys.stderr)
        return ex.code
    print(json.dumps(rec, indent=2))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
