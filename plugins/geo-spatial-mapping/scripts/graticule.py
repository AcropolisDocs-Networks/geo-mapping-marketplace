"""The graticule of a print map: its meridians and parallels as they lie on the sheet, and their labels at the edge of what is drawn, which is the frame, or the
parallel a round map ends at."""
from __future__ import annotations

import math

import geom as gk
import map_plan as mp
import svg_draw as sd
import textmeasure as tm
from layout import Rect

STEPS = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 20, 30)
ROUND_LON_STEP = 30.0              # a round map's meridians when no interval is asked for: twelve labels round it
VERTEX_DEG = 5.0                   # a line is written with a vertex this often; the kernel bends what lies between
EDGE_MM = 1.0                      # a point this near a side of the frame lies on it


def label_point(kind: str, pts: list):
    """Where a line's label goes among the points where it meets the frame: a meridian is labelled on the bottom edge (the largest
    y in sheet millimetres; the old rule took the smallest and put every longitude on the top edge), a parallel on the left edge (smallest x)."""
    return max(pts, key=lambda q: q.y) if kind == "lon" else min(pts, key=lambda q: q.x)


def words(kind: str, value: float) -> str:
    """30\N{DEGREE SIGN}E, 45\N{DEGREE SIGN}S; 0 and 180 degrees belong to neither side."""
    v = float(gk.wrap_lon(value)) if kind == "lon" else float(value)
    side = "" if abs(v) < 1e-9 or (kind == "lon" and abs(abs(v) - 180.0) < 1e-9) else ("E" if v > 0 else "W") if kind == "lon" else ("N" if v > 0 else "S")
    return f"{abs(v):g}\N{DEGREE SIGN}{side}"


def _step(want: float) -> float:
    return float(next((s for s in STEPS if s >= want), STEPS[-1]))


def lines(plan, interval=None) -> list[tuple]:
    """[(lon or lat, degrees, the line on the sheet)] of the window the map shows."""
    import numpy as np
    import shapely
    ground = mp.ground_window(plan)
    cap = getattr(plan, "polar_cap", None)
    w, s, e, n = ground.unrolled()
    given = float(interval) if interval and interval != "auto" else None
    auto = _step((n - s) / 4 if cap else min(e - w, (n - s) * 1.4) / 5)
    dx, dy = given or (ROUND_LON_STEP if cap else auto), given or auto
    lons = np.arange(math.floor(w / dx + 1e-9) * dx, math.ceil(e / dx - 1e-9) * dx + dx / 2, dx)
    if ground.whole_turn:                                    # 180 W is 180 E
        lons = lons[lons < w + 360.0 - 1e-9]
    lats = np.arange(math.floor(s / dy + 1e-9) * dy, math.ceil(n / dy - 1e-9) * dy + dy / 2, dy)
    lats = lats[np.abs(lats) < 90.0 - 1e-9]
    if cap:
        lats = lats[np.abs(lats) > abs(cap["lat"]) + dy / 4]
    reach = (float(gk.clamp_lat(s - dy, 89.9)), float(gk.clamp_lat(n + dy, 89.9)))
    span = (-180.0, 180.0) if ground.whole_turn or e - w + 2 * dx >= 360.0 else (w - dx, e + dx)

    def along(a, b):
        return np.linspace(a, b, max(2, math.ceil((b - a) / VERTEX_DEG) + 1))
    out = [("lon", float(v), shapely.LineString(np.c_[np.full(len(y := along(*reach)), v), y])) for v in lons]
    out += [("lat", float(v), shapely.LineString(np.c_[x := along(*span), np.full(len(x), v)])) for v in lats]
    return [(k, v, g) for k, v, line in out if not (g := gk.on_sheet(line, plan.crs)).is_empty]


def draw(plan, frame, spec_el: dict, fonts: dict, obstacles: list[Rect] | None = None) -> tuple[str, str, list[Rect]]:
    """(the lines, their labels, the rectangles the labels take). A label is not drawn where an overlay (the scale bar, the legend) already sits."""
    import numpy as np
    import shapely
    t, rect, cap = plan.tokens, frame.rect, getattr(plan, "polar_cap", None)
    seen = shapely.box(rect.x0, rect.y0, rect.x1, rect.y1)
    ring = None
    if cap:
        cx, cy = (float(v) for v in frame.to_mm(*cap["centre"]))
        ring = (cx, cy, float(cap["radius_m"]) * frame.scale)
        seen = shapely.intersection(seen, shapely.Point(cx, cy).buffer(ring[2], quad_segs=64))
    style = spec_el.get("style", "dashed")                     # 0.15.0: dashed (the default), solid or dotted
    dash = {"solid": "", "dotted": ' stroke-dasharray="0.15 0.6" stroke-linecap="round"'}.get(style, ' stroke-dasharray="0.6 0.9"')
    width = {"solid": 0.1, "dotted": 0.2}.get(style, 0.12)
    out = [f'<g class="gm-graticule" data-style="{sd.esc(style)}" fill="none" stroke="{t["frame"]}" stroke-width="{width}"{dash}>']
    at = []
    for kind, val, g in lines(plan, spec_el.get("interval")):
        mm = shapely.transform(g, lambda a: np.column_stack(frame.to_mm(a[:, 0], a[:, 1])))
        seg = gk.of_dim(shapely.intersection(mm, seen), 1)
        if seg.is_empty:
            continue
        out.append(f'<path d="{sd.line_path(seg)}"/>')
        at.append((kind, val, mm, seg))
    out.append("</g>")
    if spec_el.get("labels", True) is False:                 # 0.15.0: the lines without their edge labels
        return "".join(out), "", []
    pt, taken = fonts["label"], [o.grown(0.6) for o in (obstacles or [])]
    if cap:
        at.append(("lat", cap["lat"], None, None))             # the edge of a round map is a parallel, and says which
    texts, rects = [], []
    for kind, val, mm, _seg in at:
        txt = words(kind, val)
        size = (tm.width_mm(txt, pt, 400, tnum=True), pt * sd.PT)
        places = _round_places(plan, frame, ring, kind, val, size) if cap else _edge_places(kind, mm, rect, size, bool(gk.polar(plan.crs)))
        r = next((p for p in places if p.x0 >= rect.x0 + 0.5 and p.x1 <= rect.x1 - 0.5 and p.y0 >= rect.y0 + 0.5 and p.y1 <= rect.y1 - 0.5 and not any(p.hits(q) for q in taken)), None)
        if r is None:
            continue
        taken.append(r)
        rects.append(r)
        texts.append(sd.text((r.x0 + r.x1) / 2, r.y1 - 0.4, txt, pt, t["label"], anchor="middle", num_cls=True, halo=t["label_halo"], halo_w=0.5))
    return "".join(out), "".join(texts), rects


def _edge_places(kind: str, line, rect: Rect, size: tuple, sides: bool) -> list[Rect]:
    """Just inside the frame where the line meets it: longitudes along the bottom (else the top), latitudes along the left side (else the right). Looking down
    on a pole the meridians run to every side, and `sides` labels them there too."""
    import shapely
    pts = [p for p in shapely.get_parts(shapely.intersection(line, shapely.box(rect.x0, rect.y0, rect.x1, rect.y1).boundary)) if p.geom_type == "Point"]
    if not pts:
        return []
    p, (w, h) = label_point(kind, pts), size
    level = [Rect(p.x - w / 2, y - h - 0.2, p.x + w / 2, y) for y, side in ((rect.y1 - 1.0, rect.y1), (rect.y0 + h + 1.2, rect.y0)) if abs(p.y - side) <= EDGE_MM]
    beside = [Rect(x, p.y - h - 0.3, x + w, p.y - 0.1) for x, side in ((rect.x0 + 1.2, rect.x0), (rect.x1 - w - 1.2, rect.x1)) if abs(p.x - side) <= EDGE_MM]
    return (level + beside if sides else level) if kind == "lon" else beside


def _round_places(plan, frame, ring: tuple, kind: str, val: float, size: tuple) -> list[Rect]:
    """On a round map: a meridian outside the ring where the page has room, else just inside it; a parallel on the line itself, between two meridians."""
    cx, cy, rad = ring
    pole = 90.0 if plan.polar_cap["lat"] > 0 else -90.0
    w, h = size

    def towards(lon, lat):
        x, y = frame.to_mm(*gk.transformer("EPSG:4326", plan.crs).transform(float(gk.wrap_lon(lon)), lat))
        return float(x) - cx, float(y) - cy

    def centred(dx, dy, r):
        k = r / (math.hypot(dx, dy) or 1.0)
        x, y = cx + dx * k, cy + dy * k
        return Rect(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
    if kind == "lon":
        dx, dy = towards(val, pole / 90.0 * 60.0)
        k = math.hypot(dx, dy) or 1.0
        half = abs(dx / k) * w / 2 + abs(dy / k) * h / 2                       # how far the words reach towards the ring
        return [centred(dx, dy, rad + half + 0.8), centred(dx, dy, rad - half - 0.8)]
    out = []
    for lon in (45.0, 135.0, -45.0, -135.0, 75.0, -75.0, 105.0, -105.0):
        dx, dy = towards(lon, val)
        r = math.hypot(dx, dy)
        out.append(centred(dx, dy, r - h / 2 - 0.8 if abs(r - rad) < 0.05 else r))
    return out
