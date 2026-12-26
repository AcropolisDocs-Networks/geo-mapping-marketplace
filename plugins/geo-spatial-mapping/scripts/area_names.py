"""area_names: names that fill their area (5.23.0, map-types spec T10, the typographic map; GIS Geography type 24).

    labels:
      - {layer: countries, field: NAME, fit: area}                       # each name as large as its area holds, turned along the long axis
      - {layer: districts, field: name, fit: area, size_by: people}      # the largest value's name the largest; the others by square root

One name per area, set as large as the area holds along its long axis (the minimum rotated rectangle's long side), turned to that axis and
kept upright (never upside down), and checked inside the shape (shrunk step by step until the box fits). `size_by` scales each name by the
square root of its value against the largest (so a name's area follows the value, as a proportional symbol does), never past what the area
holds. A name that cannot be set at the sheet's smallest label size, or meets a label or symbol already placed, is left out and counted.
Outlined text as every label is (a halo), in the label colour or the one that reads on the area's class colour.

Names only: word clouds inside areas are not built (decision D8). For art and evoke maps (ref.map-type.typographic).
"""
from __future__ import annotations

import math
import re

import numpy as np
import shapely

import svg_draw as sd
import textmeasure as tm
import geom as gk

FILL_LENGTH = 0.86            # a name takes at most this share of the area's long side
FILL_HEIGHT = 0.55            # ... and its letters at most this share of the short side
MAX_PT = 60.0                 # the largest a fitted name is set unless labels[].max_size says
MIN_SHARE = 0.35              # size_by: the smallest value's name is at least this share of what its area holds
SHRINK = 0.9                  # each step down when a name's box leaves its shape
STEPS = 22
LEVEL_BIAS = 0.15             # a turned name must be this much larger (at 90 degrees, less in between) to win over a level one
PAD_MM = 0.6


def _largest_part(g):
    if g is None or g.is_empty:
        return None
    if g.geom_type == "MultiPolygon":
        return max(g.geoms, key=lambda p: p.area)
    return g if g.geom_type == "Polygon" else None


def axis(poly) -> tuple[float, float, float, tuple[float, float]]:
    """(long side mm, short side mm, angle in degrees, centre) of the shape's minimum rotated rectangle; the angle kept upright (-90 to 90,
    a near-vertical name reading upwards, as map lettering does)."""
    r = poly.minimum_rotated_rectangle
    xs, ys = r.exterior.coords.xy
    pts = list(zip(xs[:4], ys[:4], strict=True))
    e1 = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
    e2 = (pts[2][0] - pts[1][0], pts[2][1] - pts[1][1])
    l1, l2 = math.hypot(*e1), math.hypot(*e2)
    v, long_, short = (e1, l1, l2) if l1 >= l2 else (e2, l2, l1)
    ang = math.degrees(math.atan2(v[1], v[0]))          # the sheet's y runs down, so a positive angle turns clockwise, as SVG rotate does
    while ang > 90:
        ang -= 180
    while ang <= -90:
        ang += 180
    if ang > 85:                                        # near vertical: read from the bottom up
        ang -= 180
    c = r.centroid
    return long_, short, ang, (c.x, c.y)


def text_box(cx: float, cy: float, w: float, h: float, ang: float):
    """The name's box on the sheet: w x h centred on (cx, cy), turned by ang degrees."""
    from shapely import affinity
    from shapely.geometry import box
    return affinity.rotate(box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), ang, origin=(cx, cy))


def fit(poly, text: str, weight: int, max_pt: float, share: float = 1.0) -> dict | None:
    """The size, angle and place of one name in one shape, or None when the shape is empty. `share` (0 to 1) is the size_by scale.
    Tried along the long axis, level, and half way between, from the shape's inner pole (the point furthest from its edge) and its centre;
    the largest that fits wins, a level name preferred when it is nearly as large (it reads more easily)."""
    from shapely.ops import polylabel
    long_, short, ang, (cx, cy) = axis(poly)
    w10 = tm.width_mm(text, 10.0, weight)
    if w10 <= 0 or long_ <= 0:
        return None
    pt0 = min(10.0 * long_ * FILL_LENGTH / w10, short * FILL_HEIGHT / sd.PT, max_pt) * share
    inner = poly.buffer(-PAD_MM * 0.25) if poly.area > 4 else poly
    centres = []
    try:
        pole = polylabel(poly, tolerance=max(0.05, short / 50))
        centres.append((pole.x, pole.y))
    except Exception:  # noqa: BLE001 - an odd ring: the centre and inner point stand
        pass
    c = poly.centroid
    if poly.contains(c):
        centres.append((c.x, c.y))
    if not centres:
        rp = poly.representative_point()
        centres.append((rp.x, rp.y))
    angles = sorted({round(ang, 1), 0.0, round(ang / 2, 1)}, key=abs)
    best, best_score = None, -1.0
    for a in angles:
        for (x, y) in centres:
            pt = pt0
            for _ in range(STEPS):
                w = tm.width_mm(text, pt, weight)
                h = pt * sd.PT * 0.92
                b = text_box(x, y, w, h, a)
                if inner.contains(b):
                    score = pt * (1.0 - LEVEL_BIAS * abs(a) / 90.0)
                    if score > best_score:
                        best, best_score = {"pt": pt, "angle": a, "x": x, "y": y, "w": w, "h": h, "box": b}, score
                    break
                pt *= SHRINK
    if best is None:
        return {"pt": pt0 * SHRINK ** STEPS, "angle": ang, "x": cx, "y": cy, "w": 0.0, "h": 0.0, "box": None}
    return best


# 5.23.0 (cold read of the golden typographic map): with size_by every name was still set as large as its own area held, scaled by its
# share, so same-sized areas gave names of nearly one size and the value could not be read; one area was left unnamed where its name met a
# neighbour's; and nothing keyed the sizes. With size_by the names share one scale (the largest value's name at SCALE_PT, every other by the
# square root of its value against it), so a size means a value; a name that meets another is set smaller (to the sheet's floor) or moved
# before it is left out, and a name that truly cannot be set is said (MAP-CART-051); and a key shows a name at the largest and the smallest
# value's size with those values.
SCALE_SHARE_Q = 25            # size_by: with a cramped area or two, the common scale is the one at which 75% of the names fit whole
KEY_PAD_MM = 2.0
KEY_MAX_PT = 28.0             # the key's largest sample is drawn no larger than this (its value says the rest)


def shares(gdf, by: str | None) -> tuple:
    """(share 0..1 per row, values, the largest value) for size_by (sqrt of value / largest, at least MIN_SHARE); all 1 without it."""
    n = len(gdf)
    if not by:
        return np.ones(n), None, None
    v = np.asarray(gdf[by].to_numpy(dtype="float64", na_value=np.nan), dtype="float64")
    vmax = float(np.nanmax(v)) if np.isfinite(v).any() else 0.0
    if vmax <= 0:
        return np.ones(n), v, None
    return np.clip(np.sqrt(np.clip(np.nan_to_num(v, nan=0.0), 0, None) / vmax), MIN_SHARE, 1.0), v, vmax


def _title(by: str) -> str:
    t = str(by).replace("_", " ").strip()
    return t[:1].upper() + t[1:]


def _num(x: float) -> str:
    return f"{x:,.0f}" if abs(x) >= 100 or float(x).is_integer() else f"{x:,.1f}"


SEA_WORDS = {"sea", "seas", "ocean", "gulf", "bay", "sound", "strait", "straits", "channel", "lake", "lakes", "mare", "mer", "golfe", "lac", "mar", "golfo", "lago", "meer"}


def of_waters(names) -> bool:
    """Whether a layer's names are names of seas and lakes: most of them say so. They are written as the map writes its own (first pass 26-40)."""
    said = [set(re.findall(r"[^\W\d_]+", str(n).lower())) for n in names if n is not None and n == n and str(n).strip()]
    return bool(said) and sum(bool(w & SEA_WORDS) for w in said) * 2 > len(said)


def draw(plan, l, lb: dict, gdf, frame, taken: list, floor: float, field: str) -> tuple[str, list, dict]:
    """The fitted names of one area layer. -> (svg, the rects they take, stats in draw_labels' form with `fitted` details)."""
    import colorlib
    import map_render as mr
    from label_engine import Rect
    t = plan.tokens
    geoms, keep = mr.to_sheet(gdf, frame, True)
    vals = gdf[field].to_numpy(dtype=object)
    by = lb.get("size_by")
    if by and by not in gdf.columns:
        raise mr.mp.PlanError(f"labels: layer '{l.id}' has no field '{by}' for size_by", 2)
    share, v, vmax = shares(gdf, by)
    type_ = mr.mp.label_type(lb, t, f"labels: layer '{l.id}'")
    weight = type_["weight"] or 600
    max_pt = float(lb.get("max_size", MAX_PT))
    assigned = np.asarray(l.cls.assigned) if (l.cls is not None and len(l.cls.assigned) == len(gdf)) else None
    waters = getattr(plan, "look", "classic") != "classic" and of_waters(vals)
    strength = 1.0 if getattr(plan, "look", "classic") == "classic" else float(getattr(l, "fill_opacity", 1.0) or 0.0) * float(getattr(l, "group_opacity", 1.0) or 1.0)
    rows = [i for i in np.where(keep)[0].tolist() if vals[i] is not None and not (isinstance(vals[i], float) and vals[i] != vals[i])
            and str(vals[i]).strip()]
    # 5.23.3 (run day 9, item 26): a name fitted to a polygon that runs past the map's edge ran past the frame ("Arabs", "Red Sea" cut off);
    # each area is fitted to the part of it that shows inside the frame, less the edge pad
    from shapely.geometry import box as _box
    fr = frame.rect
    win = _box(fr.x0 + PAD_MM, fr.y0 + PAD_MM, fr.x1 - PAD_MM, fr.y1 - PAD_MM)
    parts = {i: _largest_part(shapely.make_valid(geoms[i]).intersection(win) if geoms[i] is not None and not geoms[i].is_empty else geoms[i]) for i in rows}
    rows = [i for i in rows if parts[i] is not None and parts[i].area > 0]
    holds = {}
    for i in rows:                                          # what each area holds on its own
        f0 = fit(parts[i], str(vals[i]), weight, max_pt, 1.0)
        holds[i] = float(f0["pt"]) if (f0 and f0.get("box") is not None) else 0.0
    scale_pt = None
    if by and vmax:
        ratios = [holds[i] / share[i] for i in rows if holds[i] > 0]
        if ratios:
            lo_, med_ = float(np.min(ratios)), float(np.median(ratios))
            # every name at its value's size when the areas allow it; one cramped area does not shrink all the others: past half the
            # median, the scale at which three in four fit is used and the few that do not are set smaller
            scale_pt = min(max_pt, lo_ if lo_ >= 0.5 * med_ else float(np.percentile(ratios, SCALE_SHARE_Q)))
        else:
            scale_pt = max_pt
        target = {i: scale_pt * float(share[i]) for i in rows}
    else:
        target = {i: holds[i] for i in rows}
    rows.sort(key=lambda i: -(target[i] * 1000 + parts[i].area))       # the largest names first: they take their room before the small ones
    out, rects, fitted, texts = [], [], [], []
    st = {"placed": 0, "dropped_collision": 0, "dropped_size": 0, "dropped_outside": 0, "shrunk": 0, "smaller_than_value": []}
    unnamed = []

    def clear(f) -> bool:
        bx0, by0, bx1, by1 = f["box"].bounds
        rr = Rect(bx0, by0, bx1, by1)
        return not (any(rr.hits(o) for o in rects) or any(f["box"].intersects(_poly(o)) for o in taken if rr.hits(o)))
    for i in rows:
        text = str(vals[i])
        cap = max(target[i], floor) if target[i] > 0 else floor
        f, why = None, "size"
        while cap >= floor - 1e-9:
            g = fit(parts[i], text, weight, cap, 1.0)
            if g is None or g["box"] is None or g["pt"] < floor - 1e-9:
                why = "size"
                break
            if clear(g):
                f = g
                break
            why = "collision"
            cap = g["pt"] * SHRINK                         # set smaller, so it clears the name beside it
        if f is None:
            st["dropped_collision" if why == "collision" else "dropped_size"] += 1
            unnamed.append((text, why, i))
            continue
        if f["pt"] < target[i] * 0.97:
            st["shrunk"] += 1
            if by and vmax:
                st["smaller_than_value"].append(text)
        bx0, by0, bx1, by1 = f["box"].bounds
        rr = Rect(bx0, by0, bx1, by1)
        fill = None
        if assigned is not None:
            ci = int(assigned[i])
            fill = t["no_data"] if ci < 0 else l.colors[ci]
        elif l.fill and str(l.fill).startswith("#") and float(getattr(l, "fill_opacity", 1.0) or 1.0) >= 0.5:
            fill = l.fill                                   # 5.23.0: a faint footprint (map_types.faint_named_areas) is no ground for the ink
        fg, halo = t["label"], t["label_halo"]
        if fill:                                            # 5.29.0 (first pass 26-34): the colour as drawn; a dark class at 40 percent is a pale one
            fg = colorlib.text_on(colorlib.drawn_fill(fill, strength, t["land"]), t["label"], t["background"])
            halo = t["background"] if fg == t["label"] else t["label"]
        fg = type_["color"] or (mr.water_label_color(t) if waters and fg == t["label"] else fg)
        a = math.radians(f["angle"])
        off = f["pt"] * sd.PT * 0.34                    # the baseline, a third of the letters' height under the centre, in the turned frame
        x, y = f["x"] - off * math.sin(a), f["y"] + off * math.cos(a)
        out.append(sd.text(x, y, text, f["pt"], fg, anchor="middle", halo=halo, halo_w=max(0.3, f["pt"] * sd.PT * 0.16), weight=weight,
                           rotate=f["angle"] if abs(f["angle"]) > 0.5 else None, slant=mr.WATER_SLANT_DEG if waters else 0.0))
        rects.append(rr.grown(PAD_MM))
        fitted.append({"text": text, "pt": round(f["pt"], 1), "angle": round(f["angle"], 1)})
        texts.append(text)
        st["placed"] += 1
    if unnamed and lb.get("leaders"):
        # 5.27.0 (first pass 5-25): leaders: true was read for points only; a name its area cannot hold stands beside it, with a line to it
        import label_engine as le
        import map_extras as mex
        spots = [(i, parts[i].representative_point()) for _tx, _w, i in unnamed]
        svg_, rects_, drawn_ = mex.leader_labels(plan, [le.Candidate(str(vals[i]), "area", float(p.x), float(p.y), 0.0, style={"_row": i}) for i, p in spots],
                                                 frame, list(taken) + rects, floor, weight, type_["color"])
        done = {(c.style or {}).get("_row") for c in drawn_}
        for _tx, w_, i in unnamed:
            if i in done:
                st["dropped_collision" if w_ == "collision" else "dropped_size"] -= 1
        out.append(svg_)
        rects += rects_
        texts += [str(c.text) for c in drawn_]
        st["with_leader"] = len(drawn_)
        unnamed = [u for u in unnamed if u[2] not in done]
    if unnamed and not any(x.get("id") == "MAP-CART-051" and x.get("layer") == l.id for x in plan.findings):
        small = [tx for tx, w, _i in unnamed if w == "size"]
        crowd = [tx for tx, w, _i in unnamed if w == "collision"]
        bits = []
        if small:
            bits.append(f"{len(small)} too small to hold the name at the sheet's smallest label size ({floor:g} pt): {', '.join(small[:6])}")
        if crowd:
            bits.append(f"{len(crowd)} whose name meets another name or symbol at every size down to {floor:g} pt: {', '.join(crowd[:6])}")
        plan.findings.append({"id": "MAP-CART-051", "severity": "WARN", "layer": l.id, "detail": {"unnamed": [tx for tx, _w, _i in unnamed]},
                              "message": f"layer '{l.id}': {len(unnamed)} of {len(rows) or len(unnamed)} area(s) could not be named inside: "
                                         + "; ".join(bits) + ". " + ("A" if lb.get("leaders") else "leaders: true sets them beside their area with a line; or a") + " larger sheet, a shorter name (labels[].field) or fewer areas names them"})
    key_svg, key_rect = "", None
    if by and vmax and fitted and lb.get("key", True) is not False:
        areas_ = [Rect(*parts[i].bounds) for i in parts if parts[i] is not None]
        key_svg, key_rect = size_key(plan, frame, lb, by, v, vmax, scale_pt, floor, weight, taken + rects + areas_)
        if key_rect is not None:
            rects.append(key_rect)
            st["key"] = {"field": by, "max": vmax, "min": float(np.nanmin(v)), "scale_pt": round(scale_pt, 1)}
    if by and vmax:
        st["scale_pt"] = round(float(scale_pt), 1)
    st["fitted"] = fitted
    st["texts"] = texts
    return '<g class="gm-area-names" data-fit="area">' + "".join(out) + "</g>" + key_svg, rects, st


KEY_LADDER = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8)


def size_for(value: float, vmax: float, scale_pt: float) -> float:
    """The size a name of this value is set at on the map (the same rule as `shares`: the square root against the largest, at least
    MIN_SHARE)."""
    return scale_pt * float(np.clip(math.sqrt(max(value, 0.0) / vmax), MIN_SHARE, 1.0)) if vmax > 0 else scale_pt


def _round_down(x: float) -> float:
    e = 10 ** math.floor(math.log10(x))
    return max(m * e for m in KEY_LADDER if m * e <= x * (1 + 1e-9))


def _round_up(x: float) -> float:
    e = 10 ** math.floor(math.log10(x))
    return min((m * e for m in KEY_LADDER + (10,) if m * e >= x * (1 - 1e-9)))


def key_values(vmin: float, vmax: float, scale_pt: float) -> list[float]:
    """5.23.0 (cold read of the golden typographic map: "only two reference sizes, set at mismatched sizes"): three round values for the size
    key, largest first: the largest round value whose name is no larger than KEY_MAX_PT (and no larger than the data's largest), the smallest
    round value at or above the data's smallest that still has a size of its own (above MIN_SHARE's floor), and a round value between them
    on the square-root scale. Each is drawn at exactly the size a name of that value has on the map."""
    if vmax <= 0:
        return [vmax]
    cap = min(vmax, vmax * (KEY_MAX_PT / max(scale_pt, 1e-6)) ** 2)
    low = max(vmin, (MIN_SHARE ** 2) * vmax, 1e-9)
    hi_ = _round_down(cap) if cap > 0 else vmax
    lo_ = _round_up(low)
    if lo_ >= hi_:                                       # one size (all the values alike): one round value
        return [float(hi_)]
    mid_raw = ((math.sqrt(hi_) + math.sqrt(lo_)) / 2) ** 2
    mid = min((m * 10 ** e for e in range(math.floor(math.log10(lo_)) - 1, math.floor(math.log10(hi_)) + 2) for m in KEY_LADDER),
              key=lambda q: abs(math.log(q / mid_raw)))
    vals = [hi_] + ([mid] if lo_ < mid < hi_ else []) + [lo_]
    return [float(x) for x in vals]


def size_key(plan, frame, lb: dict, by: str, v, vmax: float, scale_pt: float, floor: float, weight: int, avoid: list) -> tuple[str, object]:
    """The key to the names' sizes: the word 'Name' at three round values' sizes (key_values), each with its value, under a title
    (labels[].key_title, else the size_by field). Set in the first corner of the map frame where it meets nothing. -> (svg, rect or None)."""
    from label_engine import Rect
    t = plan.tokens
    vmin = float(np.nanmin(v))
    lpt = max(9.0, floor * 1.4)                              # the key's words at a legend's size, never under the sheet's floor
    title = str(lb.get("key_title") or f"Name sized by {str(by).replace('_', ' ')}")
    sample = str(lb.get("key_sample") or "Name")
    rows_ = [(size_for(x, vmax, scale_pt), _num(x)) for x in key_values(vmin, vmax, scale_pt)]
    col = max(tm.width_mm(sample, p_, weight) for p_, _ in rows_) + 3.0          # the values in one column after the largest sample
    w_ = max([tm.width_mm(title, lpt, 600)] + [col + tm.width_mm(val, lpt, 400) for _p, val in rows_])
    row_h = [max(p_, lpt) * sd.PT * 1.25 for p_, _ in rows_]
    h_ = tm.line_height_mm(lpt) + sum(row_h) + 0.5
    W, H = w_ + 2 * KEY_PAD_MM, h_ + 2 * KEY_PAD_MM
    r = frame.rect if hasattr(frame, "rect") else frame
    m = 3.0
    spots = [(r.x0 + m, r.y1 - m - H), (r.x1 - m - W, r.y1 - m - H), (r.x0 + m, r.y0 + m), (r.x1 - m - W, r.y0 + m)]
    # 5.23.0 (cold read of the golden typographic map: the key was left off when the four corners held the title, the north arrow, the
    # scale bar and the locator): then along the frame's edges, bottom and right first, then anywhere in the frame clear of the names
    step = max(4.0, min(W, H) / 2)
    xs_ = [r.x1 - m - W - k * step for k in range(1, int((r.x1 - r.x0) / step))]
    ys_ = [r.y1 - m - H - k * step for k in range(1, int((r.y1 - r.y0) / step))]
    spots += [(x_, r.y1 - m - H) for x_ in xs_ if x_ >= r.x0 + m] + [(r.x1 - m - W, y_) for y_ in ys_ if y_ >= r.y0 + m]
    spots += [(r.x0 + m, y_) for y_ in ys_ if y_ >= r.y0 + m] + [(x_, r.y0 + m) for x_ in xs_ if x_ >= r.x0 + m]
    spots += [(x_, y_) for y_ in ys_ for x_ in xs_ if x_ >= r.x0 + m and y_ >= r.y0 + m]
    for x0, y0 in spots:
        rr = Rect(x0, y0, x0 + W, y0 + H)
        if any(rr.hits(o) for o in avoid):
            continue
        out = ['<g class="gm-area-names-key" data-key="size_by">', sd.rect(x0, y0, W, H, t["legend_bg"], t["legend_frame"], 0.2)]
        cy = y0 + KEY_PAD_MM + lpt * sd.PT * 0.85
        out.append(sd.text(x0 + KEY_PAD_MM, cy, title, lpt, t["label"], weight=600))
        cy += tm.line_height_mm(lpt) - lpt * sd.PT * 0.85
        for (p_, val), rh in zip(rows_, row_h, strict=True):
            base = cy + rh * 0.78                           # one baseline for the sample and its value
            out.append(sd.text(x0 + KEY_PAD_MM, base, sample, p_, t["label"], weight=weight))
            out.append(sd.text(x0 + KEY_PAD_MM + col, base, val, lpt, t["label"], num_cls=True))
            cy += rh
        out.append("</g>")
        return "".join(out), rr.grown(PAD_MM)
    return "", None


def _poly(r):
    from shapely.geometry import box
    return box(r.x0, r.y0, r.x1, r.y1)


# ---------------------------------------------------------------------------------------------------------------- the web page
PAGE_PX_MM = 25.4 / 96.0             # a CSS pixel in millimetres
PAGE_MIN_PX = 7.0                      # a fitted name smaller than this at the zoom shown is hidden on the page (both engines)
MERC_M_PER_PX_Z0 = 156543.03392804097  # Web Mercator metres per 256-pixel tile pixel at zoom 0 (at the equator)


def page_names(plan, fit_zoom: float) -> list[dict]:
    """5.23.0 (map-types spec T10): the fitted names for a web page, as name features of tier `fit`: each at its area's inner point with its
    size in pixels at the page's opening zoom (`fs`, `fz`; both engines scale it by 2 per zoom level) and its turn (`rot`, degrees clockwise),
    fitted to the area as it shows in Web Mercator at that zoom."""
    import geopandas as gpd

    from map_plan import label_type as _label_type
    from shapely import affinity
    out = []
    labels = [lb for lb in (plan.spec.get("labels") or []) if isinstance(lb, dict) and lb.get("fit") == "area"]
    if not labels:
        return out
    mpp = MERC_M_PER_PX_Z0 / (2.0 ** float(fit_zoom))
    k = PAGE_PX_MM / mpp                                   # metres to page millimetres at the opening zoom
    for lb in labels:
        l = next((x for x in plan.layers if x.id == lb.get("layer") and x.kind == "polygon"), None)
        field = lb.get("field")
        if l is None or l.gdf is None or not len(l.gdf) or field not in l.gdf.columns:
            continue
        g = l.gdf if l.gdf.crs is not None else gpd.GeoDataFrame(l.gdf, crs=plan.crs)
        merc = gk.measure(g, "EPSG:3857")
        to_ll = gk.transformer("EPSG:3857", "EPSG:4326").transform
        by = lb.get("size_by")
        share, _v, vmax_ = shares(g, by if by and by in g.columns else None)
        weight = _label_type(lb, plan.tokens, f"labels: layer '{l.id}'")["weight"] or 600
        max_pt = float(lb.get("max_size", MAX_PT))
        waters = of_waters(g[field].tolist())
        todo = []
        for i, (nm, geom) in enumerate(zip(g[field], merc.geometry, strict=True)):
            if nm is None or (isinstance(nm, float) and nm != nm) or not str(nm).strip():
                continue
            part = _largest_part(geom)
            if part is None:
                continue
            todo.append((i, str(nm), affinity.scale(part, k, -k, origin=(0, 0))))      # page millimetres, y down as on screen
        cap = {}
        if vmax_:                                                  # 5.23.0: size_by on one scale on the page too, as on the print map
            holds = {i: (fit(sh, nm, weight, max_pt, 1.0) or {}).get("pt", 0.0) for i, nm, sh in todo}
            ratios = [holds[i] / share[i] for i in holds if holds[i] > 0]
            if ratios:
                lo_, med_ = float(np.min(ratios)), float(np.median(ratios))
                sc_ = min(max_pt, lo_ if lo_ >= 0.5 * med_ else float(np.percentile(ratios, SCALE_SHARE_Q)))
                cap = {i: sc_ * float(share[i]) for i in holds}
        for i, nm, sheet in todo:
            f = fit(sheet, nm, weight, cap.get(i, max_pt), 1.0 if cap else float(share[i]))
            if f is None or f["box"] is None:
                continue
            x, y = f["x"] / k, -f["y"] / k
            lon, lat = to_ll(x, y)
            out.append({"type": "Feature", "properties": {"name": nm, "tier": "fit", "min_zoom": round(float(fit_zoom) - 2, 1),
                                                          "prio": round(3e6 + f["pt"] * 100),          # the largest placed first
                                                          "kind": "fit", "fs": round(f["pt"] * 4 / 3, 2), "fz": round(float(fit_zoom), 2),
                                                          "rot": round(float(f["angle"]), 1), "w": weight, **({"wet": 1} if waters else {})},
                        "geometry": {"type": "Point", "coordinates": [round(float(lon), 6), round(float(lat), 6)]}})
    return out
