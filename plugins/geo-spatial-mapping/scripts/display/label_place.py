"""label_place: where on its own ground a name can stand (5.29.0).

`label_engine.place` puts names down in order of weight and keeps them off what is already there. It had one place to offer for the name of
an area (its inner point, and a little above and below it), so the name of a wide province was dropped when the key lay on that one point,
ran over a border though the area had room elsewhere, and "DENMARK" stood half on the sea. The places on offer are listed here, best first:

  in_area     the places inside an area where a name of this width and height stands on it
  by_point    the places round a dot, near ones first, then a step farther out
  along       a line of letters beside a river or a road, on a gentle curve that follows it
"""
from __future__ import annotations

import math

import limits
import numpy as np
import textmeasure as tm

GRID = 9                      # places tried across an area each way
WHOLE = limits.get("label_on_area_min")   # a name that has this much of its box on the area stands on it
MOSTLY = limits.get("label_mostly_on_area_min")   # ...and one with less than this much belongs to the neighbour as well
FAR_STEP = limits.get("label_second_ring_times")   # by_point: the second ring, this many times the first ring's distance
FAR_MM = limits.get("label_far_mm")     # ...and never farther than this from the dot: a name a centimetre off names nothing
CURVE_SAMPLES = 25
CURVE_OFF_MAX = limits.get("label_off_line_max")   # along: a name farther from its line than this many letter heights is not beside it
CURVE_TURN_MAX = limits.get("label_line_turn_max")   # ...and a line that turns more than this under the name (degrees) does not carry it


def in_area(shape, w: float, h: float, *, frame=None, grid: int = GRID) -> list[tuple[float, float, float]]:
    """[(x, y, share)] of the middle of a name `w` by `h` (sheet mm) on `shape`: the places where the whole box lies on the area, those with
    the most land round them first, then those where most of it does. Empty when no place holds MOSTLY of it."""
    import shapely
    if shape is None or shape.is_empty or not shape.area:
        return []
    x0, y0, x1, y1 = shape.bounds
    if frame is not None:
        x0, y0, x1, y1 = max(x0, frame.x0), max(y0, frame.y0), min(x1, frame.x1), min(y1, frame.y1)
        if x1 <= x0 or y1 <= y0:
            return []
    base = shapely.point_on_surface(shape)
    mid = shapely.centroid(shape)
    xs = np.unique(np.r_[np.linspace(x0, x1, grid + 2)[1:-1], base.x, mid.x])
    ys = np.unique(np.r_[np.linspace(y0, y1, grid + 2)[1:-1], base.y, mid.y])
    gx, gy = (a.ravel() for a in np.meshgrid(xs, ys))
    shapely.prepare(shape)
    ok = shapely.contains_xy(shape, gx, gy)
    gx, gy = gx[ok], gy[ok]
    if not len(gx):
        return []
    boxes = shapely.box(gx - w / 2, gy - h / 2, gx + w / 2, gy + h / 2)
    full = shapely.contains(shape, boxes)
    share = np.where(full, 1.0, 0.0)
    rest = np.flatnonzero(~full)
    if len(rest):
        share[rest] = shapely.area(shapely.intersection(shape, boxes[rest])) / max(w * h, 1e-9)
    edge = shapely.distance(shapely.boundary(shape), shapely.points(gx, gy))
    off = np.hypot(gx - mid.x, gy - mid.y) / max(math.hypot(x1 - x0, y1 - y0), 1e-9)
    keep = np.flatnonzero(share >= MOSTLY)
    rank = sorted(keep.tolist(), key=lambda i: (0 if share[i] >= WHOLE else 1, 0.0 if share[i] >= WHOLE else -round(share[i], 2), off[i] - 0.02 * edge[i]))
    return [(float(gx[i]), float(gy[i]), float(share[i])) for i in rank]


def by_point(x: float, y: float, reach: float, h: float, *, far: bool = False) -> list[tuple[float, float, str]]:
    """[(x, baseline, anchor)] round a dot: right, left, above, below, then the diagonals; `far`: the same a step farther out."""
    out = []
    for o in ((reach, max(reach, min(reach * FAR_STEP, FAR_MM))) if far else (reach,)):
        d = o * 0.8
        out += [(x + o, y + h * 0.35, "start"), (x - o, y + h * 0.35, "end"), (x, y - o - h * 0.2, "middle"), (x, y + o + h * 0.9, "middle"),
                (x + d, y - d, "start"), (x - d, y - d, "end"), (x + d, y + d + h * 0.6, "start"), (x - d, y + d + h * 0.6, "end")]
    return out


def point_in(shape):
    """A point that lies in an area, or None where nothing of it is left: a tour stopped on a state that met a frame in no more than its edge."""
    import shapely
    p = shapely.point_on_surface(shape) if shape is not None else None
    return None if p is None or p.is_empty else p


def clear_of(x: float, y: float, reach: float, h: float) -> list[tuple[float, float, str]]:
    """Four places more round a dot, each a little higher or lower than a diagonal: a name between them and the dot's own row stood on the
    line its station is on."""
    d, up, down = reach * 0.8, y - reach - h * 0.2, y + reach + h * 0.9
    return [(x + d, up, "start"), (x - d, up, "end"), (x + d, down, "start"), (x - d, down, "end")]


def along(line, text: str, size_pt: float, *, weight: int = 500, tries=(0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9), gap: float = 0.0, sides=(1, -1)):
    """The letters of `text` beside `line` (sheet mm), one offer after another: [(character, x, y, degrees, width)], upright and read from
    left to right, on a gentle curve fitted to the stretch of the line they stand by and clear of it by `gap`. Nothing is offered where the
    line is shorter than the name or turns too much under it."""
    h = size_pt * tm.PT_MM
    ws = [tm.width_mm(ch, size_pt, weight) for ch in text]
    full = tm.width_mm(text, size_pt, weight)
    tw = max(full, sum(ws))
    if line.length < tw * 1.05:
        return
    for frac in tries:
        start = line.length * frac - tw / 2
        if start < 0 or start + tw > line.length:
            continue
        pts = np.array([line.interpolate(start + tw * k / (CURVE_SAMPLES - 1)).coords[0] for k in range(CURVE_SAMPLES)])
        if pts[-1, 0] < pts[0, 0] or (pts[-1, 0] == pts[0, 0] and pts[-1, 1] > pts[0, 1]):
            pts = pts[::-1]
        d = pts[-1] - pts[0]
        chord = float(np.hypot(*d))
        if chord < tw * 0.75:
            continue
        u = d / chord
        n = np.array([u[1], -u[0]])                       # up the sheet from a line read left to right
        rel = pts - pts[0]
        a, b = rel @ u, rel @ n
        fit = np.polyfit(a, b, 2)
        turn = abs(math.degrees(math.atan(2 * fit[0] * a.max() + fit[1]) - math.atan(fit[1])))
        if turn > CURVE_TURN_MAX:
            continue
        miss = b - np.polyval(fit, a)
        for side in sides:
            clear = (float(miss.max()) if side > 0 else -float(miss.min())) + gap
            off = clear + h * (0.42 if side > 0 else 0.62)
            if off > CURVE_OFF_MAX * h:
                continue
            mid = (a.max() + a.min()) / 2
            pos = mid - full / 2
            out = []
            for ch, w in zip(text, ws, strict=True):
                s = pos + w / 2
                slope = 2 * fit[0] * s + fit[1]
                base = np.polyval(fit, s) + side * off
                xy = pts[0] + u * s + n * base
                ang = math.degrees(math.atan2(u[1], u[0]) - math.atan(slope))
                out.append((ch, float(xy[0]), float(xy[1]), ang, w))
                pos += w * (full / max(sum(ws), 1e-9))
            yield out
