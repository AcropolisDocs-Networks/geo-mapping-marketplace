#!/usr/bin/env python3
"""dem_coverage: where a DEM has no elevation inside the frame, read from the DEM's own valid cells (5.22.0, run day 8, item 24).

Relief from four NASADEM tiles, one of them missing, drew an L-shaped edge on a web page and MAP-CART-040 said nothing: the finding looked only
at where the file's bounding box ends (file_limits), and a mosaic with a missing tile has a box that covers the whole frame. The relief picture
keeps a small copy of the DEM's valid mask (relief_item: `image.valid`, at most VALID_MAX_PX a side, with its own transform); this module finds
the gaps in it that a reader sees as a straight-edged hole:

  * the no-elevation cells inside the frame, grouped into connected parts that touch the frame's edge;
  * a part that fills at least RECT_FILL of its own bounding box (a missing tile, a DEM that ends on a grid line) and covers at least
    MIN_GAP_SHARE of the frame is a gap. A sea masked out along a coast is ragged, not a block, and is left alone.

The same test serves the print map (map_render.coverage_findings, the frame's visible window) and the page (webmap, the page's view, which
is wider than the print frame on a wide screen). Nothing here draws; it only measures and words the finding.
"""
from __future__ import annotations

import numpy as np

VALID_MAX_PX = 512          # the mask kept beside the relief picture, at most this many cells a side
MIN_GAP_SHARE = 0.02        # a gap smaller than this share of the frame is a speck (a void in the DEM, a lake), not an edge
RECT_FILL = 0.9             # a part that fills this share of its bounding box has straight edges: a tile missing, not a coastline
OUTSIDE_SHARE = 0.03        # a view that reaches past the picture by more than this share of itself shows bare ground beside it


def small_mask(valid: np.ndarray, transform, max_px: int = VALID_MAX_PX) -> tuple[np.ndarray, object]:
    """The valid mask cut down to at most max_px a side (a cell is valid when any cell it stands for is), and its transform."""
    from rasterio.transform import Affine      # affine comes with rasterio; imported through it so no row of its own is needed
    v = np.asarray(valid, bool)
    k = int(np.ceil(max(v.shape) / float(max_px))) if max(v.shape) > max_px else 1
    if k <= 1:
        return v.copy(), transform
    rows, cols = int(np.ceil(v.shape[0] / k)), int(np.ceil(v.shape[1] / k))
    pad = np.zeros((rows * k, cols * k), bool)
    pad[:v.shape[0], :v.shape[1]] = v
    small = pad.reshape(rows, k, cols, k).any(axis=(1, 3))
    return small, transform @ Affine.scale(k, k)


def crop(valid: np.ndarray, transform, box) -> tuple[np.ndarray, float]:
    """The part of the mask inside `box` (x0, y0, x1, y1 in the mask's CRS), with the cells of the box the mask does not reach counted as
    no data. -> (mask of the box, share of the box outside the mask's own grid)."""
    v = np.asarray(valid, bool)
    a, c, e, f = float(transform.a), float(transform.c), float(transform.e), float(transform.f)
    x0, y0, x1, y1 = (float(q) for q in box)
    c0, c1 = int(np.floor((x0 - c) / a)), int(np.ceil((x1 - c) / a))
    r0, r1 = int(np.floor((y1 - f) / e)), int(np.ceil((y0 - f) / e))
    rows, cols = max(1, r1 - r0), max(1, c1 - c0)
    out = np.zeros((rows, cols), bool)
    seen = np.zeros((rows, cols), bool)
    sr0, sr1 = max(0, r0), min(v.shape[0], r1)
    sc0, sc1 = max(0, c0), min(v.shape[1], c1)
    if sr1 > sr0 and sc1 > sc0:
        out[sr0 - r0:sr1 - r0, sc0 - c0:sc1 - c0] = v[sr0:sr1, sc0:sc1]
        seen[sr0 - r0:sr1 - r0, sc0 - c0:sc1 - c0] = True
    return out, float(1.0 - seen.mean())


def _where(bb, shape) -> str:
    """Words for where a block lies in the frame: the upper-right corner, the left side, the middle."""
    r0, c0, r1, c1 = bb
    H, W = shape
    top, bottom = r0 <= 0, r1 >= H
    left, right = c0 <= 0, c1 >= W
    v = "upper" if top and not bottom else "lower" if bottom and not top else ""
    h = "left" if left and not right else "right" if right and not left else ""
    if v and h:
        return f"the {v}-{h} corner"
    if v:
        return f"the {'top' if v == 'upper' else 'bottom'} side"
    if h:
        return f"the {h} side"
    return "the middle"


def gaps(mask: np.ndarray, min_share: float = MIN_GAP_SHARE, rect_fill: float = RECT_FILL) -> list[dict]:
    """The straight-edged no-data blocks of a frame's mask that touch its edge. -> [{share, where, fill}] largest first."""
    from scipy import ndimage
    m = ~np.asarray(mask, bool)
    if not m.any():
        return []
    lab, n = ndimage.label(m)
    total = float(m.size)
    out = []
    for k, sl in enumerate(ndimage.find_objects(lab), start=1):
        if sl is None:
            continue
        part = lab[sl] == k
        size = float(part.sum())
        share = size / total
        if share < min_share:
            continue
        r0, r1, c0, c1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        if not (r0 == 0 or c0 == 0 or r1 == m.shape[0] or c1 == m.shape[1]):
            continue                                       # a hole inside the DEM (a lake, a void) is not an edge of the frame
        fill = size / float(part.size)
        if fill < rect_fill:
            continue
        out.append({"share": round(share, 3), "where": _where((r0, c0, r1, c1), m.shape), "fill": round(fill, 3)})
    return sorted(out, key=lambda g: -g["share"])


def picture_gaps(image: dict, box) -> dict | None:
    """For a relief picture with its kept mask: the gaps inside `box` (the frame's window in the picture's CRS) and the share of the box the
    picture does not reach. None when the picture keeps no mask."""
    v = image.get("valid")
    if v is None or image.get("valid_transform") is None:
        return None
    mask, outside = crop(v, image["valid_transform"], box)
    inside = mask.copy()
    g = gaps(inside)
    return {"gaps": g, "outside": round(outside, 3), "missing": round(float(1.0 - inside.mean()), 3)}


def finding_for(what: str, lid: str, res: dict, frame_word: str = "frame") -> dict | None:
    """MAP-CART-040 for a picture whose DEM leaves a straight-edged block of the frame without elevation."""
    g = res.get("gaps") or []
    if not g:
        return None
    where = "; ".join(f"{x['share']:.0%} of the {frame_word} in {x['where']}" for x in g[:3])
    msg = (f"the {what} '{lid}' has no elevation over {where}: its DEM stops there in a straight edge (a tile missing from the mosaic, or a file "
           f"that ends inside the {frame_word}), so the ground shows bare beside the shading. Fetch the missing tile (terrain.py fetch for the "
           f"{frame_word}'s whole window), or narrow the extent")
    return {"id": "MAP-CART-040", "severity": "WARN", "message": msg, "detail": {"gaps": g, "missing": res.get("missing")}, "layer": lid}


def frame_findings(pics: list[tuple[str, str, dict]], box, already: set, frame_word: str = "frame") -> list[dict]:
    """MAP-CART-040 for each (layer id, what, image) whose kept mask shows a gap inside `box`, unless `already` holds that layer (the file's
    own end was said)."""
    out = []
    for lid, what, im in pics:
        if lid in already or not im:
            continue
        res = picture_gaps(im, box)
        if res is None:
            continue
        f = finding_for(what, lid, res, frame_word)
        if f is not None:
            out.append(f)
    return out


COVERED_SHARE = 0.95               # 5.25.11: the share of a view an opaque raster must cover for the relief under it to go unseen
OPAQUE_AT = 0.6                    # a raster layer at or above this opacity hides the relief under it


def opaque_cover(plan, box) -> float:
    """The share of `box` (x0, y0, x1, y1 in the plan's CRS) under one visible raster layer at OPAQUE_AT opacity or more (its picture's box)."""
    bx0, by0, bx1, by1 = (float(v) for v in box)
    area = max(bx1 - bx0, 1e-12) * max(by1 - by0, 1e-12)
    best = 0.0
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "kind", None) != "raster" or (getattr(l, "spec", {}) or {}).get("visible", True) is False:
            continue
        im = (getattr(l, "raster", None) or {}).get("image") or {}
        bb = im.get("bbox")
        if not bb or float(im.get("opacity", 1.0)) < OPAQUE_AT:
            continue
        w = max(0.0, min(bx1, float(bb[2])) - max(bx0, float(bb[0])))
        h = max(0.0, min(by1, float(bb[3])) - max(by0, float(bb[1])))
        best = max(best, w * h / area)
    return best


def page_findings(plan, view_ll, already: set | None = None) -> list[dict]:
    """5.22.0: the page's own view (lon/lat [W, S, E, N], the box a wide screen shows) against every relief picture's DEM: the gaps, and a view
    that reaches past the picture (the page shows more than the print frame the relief was read for)."""
    from pyproj import Transformer
    already = set(already or ())
    try:
        t = Transformer.from_crs("EPSG:4326", plan.crs, always_xy=True)
        W, S, E, N = (float(v) for v in view_ll)
        xs = np.linspace(W, E, 13)
        ys = np.linspace(S, N, 13)
        X, Y = np.meshgrid(xs, ys)
        px, py = t.transform(X.ravel(), Y.ravel())
        ok = np.isfinite(px) & np.isfinite(py)
        box = (float(np.min(np.asarray(px)[ok])), float(np.min(np.asarray(py)[ok])), float(np.max(np.asarray(px)[ok])), float(np.max(np.asarray(py)[ok])))
    except Exception:  # noqa: BLE001 - a view the map's CRS cannot take is not measured
        return []
    if getattr(plan, "polar_cap", None):
        return []                                          # 5.25.17: a round map past a parallel; the square box round it always has bare corners
    pics = [(b.get("layer_id") or "relief", "relief", b.get("image") or {}) for b in plan.basemap if b.get("kind") == "hillshade"]
    if pics and opaque_cover(plan, box) >= COVERED_SHARE:
        # 5.25.11 (run 17, item 49 issue q): an opaque data raster over the whole view hides the relief, so a relief that stops short of the
        # view is not seen; MAP-CART-040 warned of bare ground nobody could see
        return []
    out = []
    for lid, what, im in pics:
        if lid in already:
            continue
        res = picture_gaps(im, box)
        if res is None:
            continue
        f = finding_for(what, lid, res, "page's view")
        if f is not None:
            out.append(f)
        elif res["outside"] > OUTSIDE_SHARE:
            out.append({"id": "MAP-CART-040", "severity": "WARN", "layer": lid, "detail": {"outside": res["outside"]},
                        "message": f"the {what} '{lid}' was read for the print frame and the page's view reaches past it ({res['outside']:.0%} of the view "
                                   "has no shading): the ground shows bare along the view's edge. Widen the extent, or turn the relief off on the page"})
    return out
