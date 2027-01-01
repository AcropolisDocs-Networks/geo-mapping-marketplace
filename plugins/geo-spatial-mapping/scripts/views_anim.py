#!/usr/bin/env python3
"""views_anim: a camera that zooms and pans over a print map, from a list of views (5.13.0, decision DEC-1 b).

    map_export.py --animate --spec map.yaml --views views.yaml --out OUT [--size slide|square|portrait] [--fps 25] [--draft]
    views_anim.py map.yaml views.yaml --out OUT [...]

A views file:

    transition_s: 1.5                 # the move between two stops (a view's own transition_s overrides it)
    views:
    - id: seattle                     # a stop: the camera rests here for `hold` seconds
      bbox: [W, S, E, N]              # lon/lat; or center: [lon, lat] with height_km (the frame's shape is kept)
      hold: 3
      caption: "91% of Seattle's street length is under a 10-minute walk from a park"
    - {id: midt, bbox: [W, S, E, N], about: {region_name: Midtjylland}, caption: "..."}     # the areas the view is about, by a column of
                                      # the data (one value or a list): they keep their colours and an outline, every other area recedes
    - {id: across, center: [-122.34, 47.63], height_km: 9, stop: false}    # a pass-through: no hold, no caption needed
    chart:                            # C15, optional: drawn once in the overlay, one row lit as the camera arrives at its view
      title: "15+ min share of streets"
      rows: [{view: capitol-hill, label: Capitol Hill, value: 2}, ...]     # or stats: walk_share.stats.json with class: "15+ min"
      format: "{v:.0f}%"
    story:                            # optional captions keyed by view (C6) in place of each view's caption
    - {at: sodo, until: leaves, line: "..."}

How it is drawn (DEC-1 b): each stop is rendered once by the print builder, wider than the view (OVERSIZE) and with no furniture; one wide
render covers every view. The frames between stops are scaled and cropped from those renders, the finer one cross-fading into the coarser as
the scale passes, so street detail changes without a jump. The furniture (title, legend, locator, credits, logo, north arrow) is drawn once,
from the first view's layout (5.15.0: its own SVG with the map taken out, so no name placed for that one render is left behind), and laid
over every frame (C3, C7); every render is pinned to the print map's projection and a fixed frame; callouts are carried as pins; the locator's own box moves with the camera, the scale bar is drawn for
each frame, and the captions and the chart sit in the same overlay, so nothing ghosts in a move. Line widths are the MapSpec's own per view:
`symbol.width: auto` measures each render's spacing (C5). 5.20.0: the names and data labels are taken out of every render and drawn once a
frame at the print map's size, pinned to their places, never twice in a dissolve and never over the furniture; a hold is its stop's render
alone; the frames go to ffmpeg as raw pictures and a held frame is the last one again. Beside the MP4: <stem>.holds.json (each view's time on screen, for the grader),
<stem>.vtt and the poster PNG.
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import video_text  # noqa: E402
import geom as gk
import limits  # noqa: E402
import textmeasure as _tm  # noqa: E402
import tour_window  # noqa: E402
from display import over, said_areas, symbols  # noqa: E402

SIZES = {"slide": ((1920, 1080), "16x9-slide"), "square": ((1080, 1080), "square-social"), "portrait": ((1080, 1350), "portrait-social")}
OVERSIZE = 1.6               # a stop is rendered this much wider than its view, so the camera can pull back from it
HOLD_S, TRANSITION_S, FPS = 3.0, 1.5, 25
FOOTER_SPARE_LINES, FOOTER_NOTE_PT = 1, 10.0      # 5.25.15: the room a tour's footer keeps for a credit its stops add
OVERLAY_MAX = 0.45           # the furniture never covers more of the map than this; more means the two renders did not line up
FADE_FROM = 0.72             # the finer render starts to give way to the coarser when the view is this share of its window
OFF = ("title", "legend", "inset_map", "north_arrow", "scale_bar", "logo", "callouts", "detail", "data_table", "figures", "marks", "section",
       "strip")                      # the footer (source note, date stamp) stays, so the bare render's map is the full one's to the pixel


class ViewsError(Exception):
    def __init__(self, msg: str, code: int = gc.EXIT_USAGE):
        super().__init__(msg)
        self.code = code


def finding(fid: str, sev: str, msg: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": msg, "detail": detail}


# ---------------------------------------------------------------------------------------------------------------- the views
def built_window(spec_path) -> list | None:
    """5.25.14 (run 21, item 63): the lon/lat window of the print map last built from this MapSpec (its result record's map_window_lonlat),
    so a view with no window is the map's own frame also when the extent is a place ("region: Vancouver"), not only a bbox. None when
    no print map was built."""
    out = Path(spec_path).resolve().parent / "out"
    recs = sorted((p for p in out.glob("*.result.json") if not p.name.endswith("_draft.result.json")), key=lambda p: p.stat().st_mtime, reverse=True) \
        if out.is_dir() else []
    for p in recs:
        try:
            w = json.loads(p.read_text(encoding="utf-8")).get("map_window_lonlat")
        except (OSError, ValueError):
            continue
        if isinstance(w, list) and len(w) == 4:
            return [float(x) for x in w]
    return None


def load_views(src, default_bbox=None) -> dict:
    """The views document from a YAML file, a dict, or a polygon file (a `view`/`id` column, `seq`, `hold`, `caption`). -> {views: [{id, bbox, hold, stop, caption, transition_s}], transition_s, chart, story}."""
    doc: dict
    if isinstance(src, dict):
        doc = copy.deepcopy(src)
    else:
        p = Path(src)
        if p.suffix.lower() in (".yaml", ".yml", ".json"):
            doc = gc.load_mapspec(p) if p.suffix.lower() != ".json" else json.loads(p.read_text(encoding="utf-8"))
        else:
            import geopandas as gpd
            g = gk.measure(gpd.read_file(p), 4326)
            if "seq" in g.columns:
                g = g.sort_values("seq")
            idc = next((c for c in ("id", "view", "name") if c in g.columns), None)
            vs = []
            for i, (_, r) in enumerate(g.iterrows()):
                b = [round(float(v), 6) for v in r.geometry.bounds]
                v = {"id": slug(str(r[idc])) if idc else f"view-{i + 1}", "bbox": b, "label": str(r[idc]) if idc else None}
                for k in ("hold", "caption", "stop", "transition_s"):
                    if k in g.columns and r[k] is not None and str(r[k]) not in ("", "nan", "None"):
                        v[k] = r[k]
                vs.append(v)
            doc = {"views": vs}
    views = doc.get("views") or []
    if len(views) < 2:
        raise ViewsError("a views file needs two views or more (views: [{id, bbox | center + height_km, hold, caption}])")
    out, seen = [], set()
    for i, v in enumerate(views):
        if not isinstance(v, dict):
            raise ViewsError(f"view {i + 1} is not a mapping")
        vid = slug(str(v.get("id") or f"view-{i + 1}"))
        if vid in seen:
            raise ViewsError(f"two views are called '{vid}'; each view needs its own id")
        seen.add(vid)
        if v.get("bbox"):
            b = [float(x) for x in v["bbox"]]
            if len(b) != 4 or b[0] >= b[2] or b[1] >= b[3]:
                raise ViewsError(f"view '{vid}': bbox is [W, S, E, N] in degrees")
        elif v.get("center") and v.get("height_km"):
            lon, lat = (float(x) for x in v["center"])
            hk = float(v["height_km"])
            dlat = hk / 111.32 / 2
            dlon = dlat / max(0.05, math.cos(math.radians(lat)))
            b = [lon - dlon, lat - dlat, lon + dlon, lat + dlat]          # widened to the frame's shape once the frame is known
        elif default_bbox and len(default_bbox) == 4:     # 5.20.1 (run day 3, item 7): a view with no window is the map's own frame
            b = [float(x) for x in default_bbox]
        else:
            raise ViewsError(f"view '{vid}': give bbox: [W, S, E, N], or center: [lon, lat] with height_km (a view with neither is the map's own "
                             f"frame when the MapSpec's extent is a bbox or the print map was built)")
        square = [float(x) for x in v["center"]] + [float(v["height_km"])] if not v.get("bbox") and v.get("center") and v.get("height_km") else None
        stop = v.get("stop", True) is not False
        out.append({"id": vid, "square": square, "label": v.get("label") or v.get("id") or vid, "bbox": b, "stop": stop,
                    "hold": float(v.get("hold", HOLD_S if stop else 0.0)) if stop else 0.0, "caption": v.get("caption"), "focus": v.get("focus"),
                    "about": about_of(v.get("about"), vid),
                    "transition_s": float(v.get("transition_s", doc.get("transition_s", TRANSITION_S)))})
    return {"views": out, "transition_s": float(doc.get("transition_s", TRANSITION_S)), "chart": doc.get("chart"), "story": doc.get("story") or [],
            "title": doc.get("title")}


def about_of(about, vid: str) -> dict | None:
    """What a view is about, `{column: value or [values]}` -> {column: [values as text]}."""
    if about is None:
        return None
    if not isinstance(about, dict) or not about or any(isinstance(x, dict) or x in (None, [], "") for x in about.values()):
        raise ViewsError(f"view '{vid}': about names a column of the data and the value or values the view is about, such as "
                         "about: {region_name: Midtjylland}")
    return {str(k): [str(x) for x in (x_ if isinstance(x_, (list, tuple)) else [x_])] for k, x_ in about.items()}


COMPASS = {"north": 0, "northeast": 45, "east": 90, "southeast": 135, "south": 180, "southwest": 225, "west": 270, "northwest": 315,
           "nord": 0, "est": 90, "sud": 180, "ouest": 270}


def compass_mismatch(views: list) -> list[str]:
    """5.25.6 (run 14 item 41): a stop named by a compass point ("south") that lies another way from the first stop (east, across the river
    to Longueuil): the beat and the picture disagree. Judged on true north, from the first view's centre. -> notes."""
    if len(views) < 2:
        return []
    def mid(b):
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    x0, y0 = mid(views[0]["bbox"])
    out = []
    for v in views[1:]:
        words = [w for w in re.split(r"[^a-z]+", str(v.get("id") or "").lower() + " " + str(v.get("label") or "").lower()) if w in COMPASS]
        if not words:
            continue
        x, y = mid(v["bbox"])
        dx, dy = (x - x0) * math.cos(math.radians(y0)), y - y0
        if math.hypot(dx, dy) < 1e-6:
            continue
        bearing = math.degrees(math.atan2(dx, dy)) % 360
        want = COMPASS[words[0]]
        if abs((bearing - want + 180) % 360 - 180) > 67.5:
            card = min(("north", 0), ("northeast", 45), ("east", 90), ("southeast", 135), ("south", 180), ("southwest", 225), ("west", 270),
                       ("northwest", 315), ("north", 360), key=lambda c: abs(bearing - c[1]))[0]
            out.append(f"view '{v['id']}' is named {words[0]}, but it lies {card} of the first view (true north); rename it, so the beat and the picture agree")
    return out


def slug(s: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "view"


def schedule(views: list[dict], fps: float = FPS) -> tuple[list[dict], float]:
    """The run: each stop held, a move between consecutive views. -> ([{kind: hold|move, a, b, t0, t1}], seconds). A pass-through view is a
    waypoint inside a move (no hold)."""
    segs, t = [], 0.0
    for i, v in enumerate(views):
        if v["stop"] and v["hold"] > 0:
            segs.append({"kind": "hold", "a": i, "b": i, "t0": t, "t1": t + v["hold"]})
            t += v["hold"]
        if i + 1 < len(views):
            d = max(0.2, float(views[i + 1].get("transition_s") or TRANSITION_S))
            segs.append({"kind": "move", "a": i, "b": i + 1, "t0": t, "t1": t + d})
            t += d
    return segs, round(t, 3)


def ease(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


def camera(views_disp: list[tuple], segs: list[dict], t: float) -> tuple[tuple, dict]:
    """The camera's window (display units) at time t: held, or moving from a to b with its height changing geometrically (a zoom that
    feels even) and its centre on a straight line. -> (window, the segment)."""
    seg = next((s for s in segs if s["t0"] <= t < s["t1"]), segs[-1])
    a, b = views_disp[seg["a"]], views_disp[seg["b"]]
    if seg["kind"] == "hold":
        return a, seg
    u = ease((t - seg["t0"]) / max(1e-9, seg["t1"] - seg["t0"]))
    (ax, ay, aw, ah), (bx, by, _bw, bh) = _cwh(a), _cwh(b)
    h = math.exp(math.log(ah) + (math.log(bh) - math.log(ah)) * u)
    w = h * (aw / ah)
    cx, cy = ax + (bx - ax) * u, ay + (by - ay) * u
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), seg


def _cwh(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[2] - b[0], b[3] - b[1])


def caption_room(b, view: dict, mw: float, mh: float, s: float) -> tuple:
    """5.24.2 (run 10, item 28.26): a view's display box grown on the side its caption is drawn (caption_layout: 30 px words in lines of
    62% of the map, 40 px apart), so the hold shows the whole box above (or below) the caption."""
    line = str(view.get("caption") or "")
    if not line or mh <= 0:
        return tuple(b)
    per_line = max(20, int(mw * 0.62 / (15 * max(s, 1e-6))))   # about 15 px a letter at 30 px
    n = max(1, -(-len(line) // per_line))
    share = min(0.35, ((40 * n + 22) * s + 24 * s) / mh)
    x0, y0, x1, y1 = b
    grow = (y1 - y0) * share / (1 - share)
    where = str(view.get("caption_where") or view.get("where") or "bottom")
    return (x0, y0, x1, y1 + grow) if where.startswith("top") else (x0, y0 - grow, x1, y1)


CLEAR_ZOOM_MAX = 1.8         # 5.25.11: a view is zoomed out at most this far to clear the furniture...
CLEAR_ZOOM_STEP = 0.05       # ...in steps of this much...
CLEAR_SHIFTS = (0.0, -0.05, 0.05, -0.1, 0.1, -0.15, 0.15, -0.2, 0.2)   # ...each tried at these shifts (share of the window's width, then height)
CLEAR_OVERLAP = 0.015        # ...and the view's box may lie this share of its area under them at no cost
CLEAR_COST = (1.0, 1.5, 6.0)     # 5.29.0: what a stop pays for being drawn smaller, pushed off the middle (more) and covered (most)


def caption_box_px(view: dict, mrect: list, s: float) -> list | None:
    """The band a view's caption takes (video pixels), as caption_room counts it: 62 percent of the map's width, centred, at the bottom or top."""
    line = str(view.get("caption") or "")
    mw, mh = mrect[2] - mrect[0], mrect[3] - mrect[1]
    if not line or mh <= 0:
        return None
    per_line = max(20, int(mw * 0.62 / (15 * max(s, 1e-6))))
    n = max(1, -(-len(line) // per_line))
    h = (40 * n + 22) * s + 24 * s
    cx = (mrect[0] + mrect[2]) / 2
    w = min(mw * 0.62 + 36 * s, len(line) * 15 * s + 36 * s)
    where = str(view.get("caption_where") or view.get("where") or "bottom")
    return [cx - w / 2, mrect[1], cx + w / 2, mrect[1] + h] if where.startswith("top") else [cx - w / 2, mrect[3] - h, cx + w / 2, mrect[3]]


def clear_window(own, view: dict, boxes: list, mrect: list, aspect: float, s: float):
    """The window (display units, the frame's shape) that shows a view's own box whole, as large, as near the middle and as clear of the
    furniture and its caption as it goes. 5.29.0 (issue 28-60): the first window that cleared them was taken, so a state asked for by its own
    box was drawn 17 degrees wide with a quarter of the frame's width of push to the right; each now has a price and the cheapest wins."""
    mw, mh = mrect[2] - mrect[0], mrect[3] - mrect[1]
    if mw <= 0 or mh <= 0:
        return None
    if view.get("one_height"):
        return tour_window.exact(own, aspect)
    obst = [list(b) for b in boxes or []]
    cb = caption_box_px(view, mrect, s)
    if cb is not None:
        obst.append(cb)
    cx, cy, w0, h0 = _cwh(fit_aspect(own, aspect))
    best = None
    for step in range(int(round((CLEAR_ZOOM_MAX - 1.0) / CLEAR_ZOOM_STEP)) + 1):
        z = 1.0 + step * CLEAR_ZOOM_STEP
        if best is not None and CLEAR_COST[0] * (z - 1.0) >= best[0]:
            break
        w, h = w0 * z, h0 * z
        for sx_, sy_ in itertools.product(CLEAR_SHIFTS, CLEAR_SHIFTS):
            wx0, wy0 = cx - w / 2 + sx_ * w, cy - h / 2 + sy_ * h
            win = (wx0, wy0, wx0 + w, wy0 + h)
            if own[0] < win[0] or own[2] > win[2] or own[1] < win[1] or own[3] > win[3]:
                continue
            px0, px1 = mrect[0] + (own[0] - win[0]) / w * mw, mrect[0] + (own[2] - win[0]) / w * mw
            py0, py1 = mrect[1] + (win[3] - own[3]) / h * mh, mrect[1] + (win[3] - own[1]) / h * mh
            area = max(1e-9, (px1 - px0) * (py1 - py0))
            hit = sum(max(0.0, min(px1, b[2]) - max(px0, b[0])) * max(0.0, min(py1, b[3]) - max(py0, b[1])) for b in obst) / area
            cost = CLEAR_COST[0] * (z - 1.0) + CLEAR_COST[1] * math.hypot(sx_, sy_) + CLEAR_COST[2] * max(0.0, hit - CLEAR_OVERLAP)
            if best is None or cost < best[0] - 1e-9:
                best = (cost, win)
    return best[1] if best else None


FURNITURE_ROOM_MAX = 0.3      # 5.24.3: a stop is grown by at most this share of its width (or height) on a side the furniture takes


def furniture_room(b, boxes: list, mrect: list) -> tuple:
    """5.24.3 (run day 12, i035.82): a stop's display box grown on each side of the frame that furniture (the legend, the locator, the
    north arrow, in video pixels) stands against, by the share of the map it takes there, so the stop's own box lies in the clear part."""
    mw, mh = mrect[2] - mrect[0], mrect[3] - mrect[1]
    if mw <= 0 or mh <= 0 or not boxes:
        return tuple(b)
    grow = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    for x0, y0, x1, y1 in boxes:
        gaps = {"left": x0 - mrect[0], "right": mrect[2] - x1, "top": y0 - mrect[1], "bottom": mrect[3] - y1}
        side = min(gaps, key=gaps.get)
        if gaps[side] > 0.08 * (mw if side in ("left", "right") else mh):
            continue                                   # not against an edge: a box in the middle is not furniture to frame round
        depth = (x1 - mrect[0] if side == "left" else mrect[2] - x0) / mw if side in ("left", "right") else \
                (y1 - mrect[1] if side == "top" else mrect[3] - y0) / mh
        grow[side] = max(grow[side], min(FURNITURE_ROOM_MAX, max(0.0, depth)))
    x0, y0, x1, y1 = b
    w, h = x1 - x0, y1 - y0
    k = lambda g: g / (1 - g) if g < 1 else 0.0
    return (x0 - w * k(grow["left"]), y0 - h * k(grow["bottom"]), x1 + w * k(grow["right"]), y1 + h * k(grow["top"]))


def fit_aspect(b, aspect: float) -> tuple:
    """A window grown to the frame's shape (width / height) about its centre."""
    cx, cy, w, h = _cwh(b)
    if w / h < aspect:
        w = h * aspect
    else:
        h = w / aspect
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


TALL_CUT_RATIO = 1.6     # 5.25.7: a view this many times wider than a square or tall frame is cut to the frame, not shrunk into it
TALL_FRAME_MAX = 1.25    # ... a frame at most this wide to 1 high
TALL_CUT_LON = 120.0     # ... and a view at least this many degrees of longitude wide (a continent or the world)


def tall_cut(disp: list, own: list, views: list, aspect: float) -> tuple[list, list[str]]:
    """5.25.7 (run 16, 46-13): a world view (about 2.6 wide to 1 high) grown to a 4:5 frame drew the world as a band across a third of the
    picture. On a square or tall frame such a view is cut to the frame at its own height, about the centre of the tour's other stops inside
    it (the places the tour goes to), else its own centre. -> (windows, notes)."""
    if aspect > TALL_FRAME_MAX:
        return disp, []
    out, notes = list(disp), []
    for i, (o, v) in enumerate(zip(own, views)):
        cx, cy, w, h = _cwh(o)
        bb = v.get("bbox") or [0, 0, 0, 0]
        if (w / max(h, 1e-9)) / aspect < TALL_CUT_RATIO or float(bb[2]) - float(bb[0]) < TALL_CUT_LON:
            continue                                       # a regional stop keeps its whole box
        inside = [_cwh(own[j])[0] for j in range(len(own)) if j != i and own[j][0] >= o[0] and own[j][2] <= o[2] and _cwh(own[j])[2] < w * 0.9]
        fx = sum(inside) / len(inside) if inside else cx
        nw = h * aspect
        x0 = min(max(fx - nw / 2, o[0]), o[2] - nw)
        out[i] = (x0, cy - h / 2, x0 + nw, cy + h / 2)
        notes.append(f"view '{v.get('id')}' is {w / h:.1f} times wider than high and the frame is {aspect:.2f}: it is shown at its own height, "
                     f"cut to the frame ({nw / w:.0%} of its width) about the tour's stops inside it")
    return out, notes


def to_display(b_ll, crs) -> tuple:
    """A lon/lat view as a box on the map's sheet, framed as the print builder frames a bbox: its edges are followed, since its four corners alone cut the
    middle of a conic map's southern edge, and what of it lies past the projection's end is left out."""
    try:
        return gk.sheet_box(b_ll, crs)
    except gk.GeomError:
        raise ViewsError(f"the view {[round(float(v), 4) for v in b_ll]} lies outside the map's projection; give a smaller view", gc.EXIT_USAGE) from None


def view_box(v: dict, crs) -> tuple:
    """A view's window in the display CRS: its own (tour_window.of_heights), else its lon/lat box projected."""
    return tuple(v["disp"]) if v.get("disp") else to_display(v["bbox"], crs)


def _grown(b, k: float):
    cx, cy, w, h = _cwh(b)
    return (cx - w * k / 2, cy - h * k / 2, cx + w * k / 2, cy + h * k / 2)


def _union(bs):
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def prefetch_imagery(spec_path, windows_ll: list) -> dict | None:
    """5.14.0 (E2 finished): the MapSpec's library picture read once for every render's window (each grown by the build's own tenth all round),
    so each stop and the wide render cut theirs from it. -> {entry, pixels, cached} or None (no library picture, or past the union's size)."""
    import imagery
    s = gc.load_mapspec(Path(spec_path))
    ly = next((ly for ly in s.get("layers") or [] if str(ly.get("role")) == "raster" and str((ly.get("source") or {}).get("type")) == "ref"
               and imagery.stac_block(str((ly.get("source") or {}).get("id"))) is not None), None)
    if ly is None or not windows_ll:
        return None
    wins = []
    for w in windows_ll:
        pad = 0.1 * max(w[2] - w[0], w[3] - w[1])
        wins.append([w[0] - pad, w[1] - pad, w[2] + pad, w[3] + pad])
    try:
        r = imagery.prefetch_union(str(ly["source"]["id"]), wins, dict(ly["source"]))
    except imagery.ImageryError:
        return None
    if r is None:
        return None
    return {"entry": str(ly["source"]["id"]), "pixels": (r["record"].get("grid") or {}).get("pixels"), "cached": bool(r["record"].get("cached"))}


def prepare_frames(plan, frames: list[tuple]) -> None:
    """On the road, the detailed ground of the tour's own frames, [(lon/lat box, scale denominator)], before any of them is drawn."""
    import os
    import ground_detail
    import map_plan as mp
    bm = plan.spec.get("basemap") if isinstance(plan.spec.get("basemap"), dict) else {}
    if os.environ.get("GMAP_ROAD") != "1" or os.environ.get("GMAP_OFFLINE") == "1" or bm.get("ground_detail") is False \
            or mp.bundled_mode(plan.spec) == "none" or str(bm.get("provider") or "none") not in ("none", "bundled", "auto"):
        return
    pad = mp.DETAIL_PAD_DEG
    ground_detail.prepare_frames([((b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad), den) for b, den in frames])


def read_window(b) -> tuple:
    """What a build reads for a frame: the frame and a tenth of its longer side all round (map_plan.plan_visible_pad), and a little for
    the fit that moves it."""
    pad = 0.12 * max(b[2] - b[0], b[3] - b[1])
    return (b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad)


def scale_of(box_ll, map_mm_w: float) -> float:
    """The scale denominator at which a lon/lat box fills the map's width in millimetres."""
    import math
    return (box_ll[2] - box_ll[0]) * 111_320.0 * max(0.01, math.cos(math.radians((box_ll[1] + box_ll[3]) / 2))) / (map_mm_w / 1000.0)


def ground_changes(renders: list[tuple[str, dict]]) -> list[dict]:
    """MAP-GND-002 for a tour's own renders, [(name, render)]: those drawn on the generalized ground, while others stand on the detailed one."""
    lack = [n for n, r in renders if any(f.get("id") == "MAP-GND-002" and f.get("severity") == "WARN" for f in r["findings"])]
    fine = [n for n, r in renders if any(f.get("id") == "MAP-GND-001" and (f.get("detail") or {}).get("provider") in ("global-overture", "us-tiger") for f in r["findings"])]
    if not lack or not fine:                               # every view on one ground: the build's own finding says which
        return []
    return [finding("MAP-GND-002", "WARN", f"the detailed land and water are not cached for the whole frame of {', '.join(lack)}, so a river or coast drawn in "
                                           f"{', '.join(fine)} is missing there; run ground_detail.py prepare --bbox=W,S,E,N over the frame, then make the tour again")]


def to_lonlat(b, crs) -> list:
    """The lon/lat box of a display box, one plain box; what of it lies past the edge of the globe is left out."""
    w = gk.Bounds.from_window(b, crs)
    if w is None:
        raise ViewsError("a view lies outside the map's projection; give a smaller view", gc.EXIT_USAGE)
    return list(w.plain() if gk.polar(crs) else gk.held(w.plain(), 85.0))


# ---------------------------------------------------------------------------------------------------------------- captions and the chart
def caption_plan(doc: dict, segs: list[dict]) -> tuple[list[dict], list[dict]]:
    """C6: each caption keyed by view: on from the camera's arrival at its view to the moment it leaves (`until: leaves`, the default), or to
    another view's arrival (`until: <id>`). A stop view with no caption is MAP-STORY-030 (WARN). -> (captions [{start, end, line, view}], findings)."""
    views = doc["views"]
    ids = [v["id"] for v in views]
    arrive = {}
    leave = {}
    for s in segs:
        if s["kind"] == "hold":
            arrive.setdefault(ids[s["a"]], s["t0"])
            leave[ids[s["a"]]] = s["t1"]
        else:
            arrive.setdefault(ids[s["b"]], s["t1"])
            leave.setdefault(ids[s["a"]], s["t0"])
    rows, fs = [], []
    story = doc.get("story") or []
    keyed = {slug(str(x.get("at"))): x for x in story if isinstance(x, dict) and x.get("at")}
    for v in views:
        st = keyed.get(v["id"])
        line = (st or {}).get("line") or v.get("caption")
        if not line:
            if v["stop"]:
                fs.append(finding("MAP-STORY-030", "WARN", f"view '{v['id']}' is a stop with no caption: a stop the camera rests on says what it shows "
                                                         "(caption:, or a story line at: the view's id)", v["id"]))
            continue
        until = str((st or {}).get("until") or "leaves")
        end = leave.get(v["id"], arrive.get(v["id"], 0.0)) if until == "leaves" else arrive.get(slug(until))
        if end is None:
            fs.append(finding("MAP-STORY-030", "WARN", f"the caption of view '{v['id']}' runs until '{until}', which is not a view; it ends as the camera leaves"))
            end = leave.get(v["id"])
        start = arrive.get(v["id"], 0.0)
        if end is not None and end > start:
            rows.append({"start": round(start, 3), "end": round(end, 3), "line": str(line), "view": v["id"], "_leaves": until == "leaves"})
    # 5.25.12 (run 19, issue 56-25): between two captioned stops the screen went blank for the whole move; a caption that ends as the camera
    # leaves is carried through a move of up to CAPTION_BRIDGE_S, fading out as the next one fades in
    rows.sort(key=lambda r: r["start"])
    for a, b in zip(rows, rows[1:]):
        gap = (b["start"] - CAPTION_LEAD_S) - a["end"]
        if a.get("_leaves") and 0 < gap <= CAPTION_BRIDGE_S:
            # 5.25.14 (run 21, items 61 and 63): through the first half of the move only: carried to the next stop, the caption ("George")
            # stood over the places the camera passed on the way (Chinika, Kanyama), and every grader of both tours read it as wrong
            a["end"] = round(a["end"] + gap / 2, 3)
    for r in rows:
        r.pop("_leaves", None)
    unknown = [str(x.get("at")) for x in story if isinstance(x, dict) and slug(str(x.get("at"))) not in ids]
    for u in unknown:
        fs.append(finding("MAP-STORY-030", "WARN", f"a story line is keyed to '{u}', which is not one of the views ({', '.join(ids)})"))
    return rows, fs


def chart_rows(doc: dict, base: Path | None = None) -> tuple[dict | None, list[dict]]:
    """C15: the chart's rows, each keyed to a view (or a clock), read from `rows:` or from a class_share stats file. -> (chart, findings)."""
    ch = doc.get("chart")
    if not ch:
        return None, []
    fs = []
    rows = []
    if ch.get("stats"):
        p = Path(ch["stats"])
        if base is not None and not p.is_absolute():
            p = base / p
        st = json.loads(p.read_text(encoding="utf-8"))
        cls = str(ch.get("class") or "")
        for zone, rec in (st.get("stats") or {}).items():
            share = rec.get("share") or {}
            if cls not in share:
                raise ViewsError(f"chart.class '{cls}' is not a class of {p.name} ({', '.join(share)})")
            rows.append({"label": zone, "view": slug(zone), "value": round(100.0 * float(share[cls]), 1)})
        order = [slug(x) for x in (ch.get("order") or [])]
        if order:
            rows.sort(key=lambda r: order.index(r["view"]) if r["view"] in order else len(order))
    else:
        for r in ch.get("rows") or []:
            rows.append({"label": str(r.get("label") or r.get("view")), "view": slug(str(r.get("view") or r.get("label"))), "value": float(r["value"])})
    if not rows:
        raise ViewsError("chart: give rows: [{view, label, value}] or stats: FILE.stats.json with class:")
    ids = {v["id"] for v in doc["views"]}
    loose = [r["view"] for r in rows if r["view"] not in ids and not ch.get("clock")]
    if loose:
        fs.append(finding("MAP-STORY-031", "WARN", f"chart rows keyed to no view: {', '.join(loose)}; they stay unlit (name them as the views are named, or key them by clock:)"))
    return {"title": ch.get("title") or "", "rows": rows, "format": ch.get("format"), "clock": ch.get("clock"),
            "position": ch.get("position") or "auto"}, fs


def lit_row(chart: dict, doc: dict, segs: list[dict], t: float) -> dict:
    """{row index: strength 0..1} for time t: the row of the view the camera is at, easing to the next row's over a move (C15)."""
    if chart.get("clock"):
        out = {}
        marks = sorted((float(c["t"]), slug(str(c["row"]))) for c in chart["clock"])
        cur = [m for m in marks if m[0] <= t]
        if cur:
            vid = cur[-1][1]
            for i, r in enumerate(chart["rows"]):
                if r["view"] == vid:
                    out[i] = 1.0
        return out
    ids = [v["id"] for v in doc["views"]]
    seg = next((s for s in segs if s["t0"] <= t < s["t1"]), segs[-1])
    idx = {r["view"]: i for i, r in enumerate(chart["rows"])}
    out: dict = {}
    a, b = ids[seg["a"]], ids[seg["b"]]
    if seg["kind"] == "hold" or a == b:
        if a in idx:
            out[idx[a]] = 1.0
        return out
    u = ease((t - seg["t0"]) / max(1e-9, seg["t1"] - seg["t0"]))
    if a in idx:
        out[idx[a]] = 1.0 - u
    if b in idx:
        out[idx[b]] = max(out.get(idx[b], 0.0), u)
    return out


# ---------------------------------------------------------------------------------------------------------------- renders
def raster_keys(plan) -> dict:
    """5.15.0 (R10): each raster layer's classes and labels (or its ramp's ends) as the print map drew them, so every render of the tour colours
    the same values the same way and the legend in the overlay is true on every frame (a render classed its own window's values)."""
    out = {}
    for l in plan.layers:
        lb = getattr(l, "legend_block", None) or {}
        if getattr(l, "role", None) != "raster" or not lb:
            continue
        given = (l.spec or {}).get("raster") or {}
        if lb.get("kind") == "classes" and lb.get("breaks"):
            out[l.id] = {"classes": [float(b) for b in lb["breaks"]], "labels": [str(it["label"]) for it in lb.get("items") or [] if not it.get("nodata")], "classes_fixed": True}
        elif lb.get("kind") == "ramp":
            vals = [float(it["value"]) for it in lb.get("items") or [] if it.get("value") is not None]
            if len(vals) >= 2 and given.get("vmin") is None and given.get("vmax") is None:
                out[l.id] = {"vmin": vals[0], "vmax": vals[-1]}
    return {k: v for k, v in out.items() if v}


def _edit(view_ll, *, furniture: bool, template: str, crs: str | None = None, keys: dict | None = None, also_credit: list | None = None,
          sheet_k: float | None = None, display_bbox=None, said: list | None = None):
    def edit(spec: dict) -> None:
        if said:                                         # 5.25.11 (run 17, item 51 issue bq): the stop's captions, whose places its map names
            spec["names"] = {**(spec.get("names") or {}), "said": [str(x) for x in said]}
        if _KEYS.get("footer_mm"):                       # 5.25.15 (run 22, item 66): one footer height in every render of the tour
            els_ = spec.setdefault("elements", {})
            els_["source_note"] = {**(els_.get("source_note") or {}), "room_mm": _KEYS["footer_mm"]}
        if also_credit:                                  # what the stops draw, credited on the overlay's footer
            els_ = spec.setdefault("elements", {})
            els_["source_note"] = {**(els_.get("source_note") or {}), "_claims": list(also_credit)}
        for ly in spec.get("layers") or []:              # 5.15.0 (R10): the print map's classes, in every render
            if isinstance(ly, dict) and ly.get("id") in (keys or {}):
                ly["raster"] = {**(ly.get("raster") or {}), **keys[ly["id"]]}
        # 5.22.0 (run days 4 to 7, tour frames): a stop is drawn on the template's sheet scaled to its wider window (layout.scaled_template),
        # so the view in it has the print map's own millimetres: symbols, lines and names at the print size on every hold
        import layout as _lo
        if spec.get("template") != template:             # 5.25.2 (run 15, item 44.20): a box placed in millimetres on the print sheet (a section, an
            for _b in (spec.get("elements") or {}).values():  # inset, a chart) fell off the video's shorter sheet (MAP-CART-046 BLOCK); on
                if isinstance(_b, dict) and _b.get("rect_mm"):  # another sheet it takes the corner the builder chooses
                    _b.pop("rect_mm", None)
        spec["template"] = _lo.scaled_name(template, sheet_k) if sheet_k else template
        # 5.15.0 (R10): every render has the print map's own projection and a frame that never moves or shrinks, so the overlay, the stops and
        # the wide picture line up whatever the first view is (a centre and height first view moved the full render's map, not the bare one's)
        spec["extent"] = {"mode": "bbox", "bbox": [round(v, 6) for v in view_ll], "fit": "fixed", "padding_pct": 0}
        if display_bbox is not None:                     # 5.22.0 (run day 4, item 12): framed on the window itself, in the display CRS
            spec["extent"]["display_bbox"] = [float(v) for v in display_bbox]
        if _KEYS.get("polar_cap") is not None:           # 5.25.17 (run 24, item 71): a round polar map stays round at every stop
            spec["extent"]["polar_cap"] = _KEYS["polar_cap"]
        if crs:
            spec["crs"] = {**(spec.get("crs") or {}), "display": crs}
        els = spec.setdefault("elements", {})
        if furniture:
            # 5.25.11 (run 18, item 52 issue 26): the locator's own box of the first view stayed under the camera's moving box, two boxes
            # with nothing to tell them apart; the tour draws the camera's box alone
            _im = els.get("inset_map") if isinstance(els.get("inset_map"), dict) else {}
            if _im.get("on", "auto") is not False:
                els["inset_map"] = {**_im, "highlight": {**(_im.get("highlight") or {}), "style": "none"}}
            # 5.25.2 (run 15, item 44.21): the section box too: its cut line (A to A') is drawn on the map in the overlay, which stays put while
            # the camera moves, so the cut drifted off the line it measures, and the box sat over the data on the video's sheet
            for k in ("scale_bar", "callouts", "detail", "marks", "figures", "section"):
                els[k] = {**(els.get(k) or {}), "on": False}
            if els.get("north_arrow") is not False:
                na = els.get("north_arrow")
                els["north_arrow"] = {"plate": True, **(na if isinstance(na, dict) else {})}      # a dark area may come under it at any stop
            els["title"] = {"halo": "plate", **(els.get("title") or {})}           # 5.29.0 (28-59): the stops bring every colour of the map under it
            # 5.29.0 (74-20): one key stands over every stop, and an area too small to see at the first is large at the next: no note on a dot
            for ly in spec.get("layers") or []:
                if isinstance(ly, dict) and isinstance(ly.get("legend", {}), dict):
                    ly["legend"] = {**(ly.get("legend") or {}), "small_points": False}
        else:
            for k in OFF:
                els[k] = {**(els.get(k) or {}), "on": False}
            # 5.21.7 (run day 8, item 22): a stop is drawn 1.6 times wider than its view, and leader lines and stacked columns were placed for
            # that wider sheet; their lines stayed in the picture while the names were drawn for the frame, a fan of lines running out of it.
            # The tour's names are placed beside their symbols only
            spec["labels"] = [{**lb, "leaders": False, "stack": False} if isinstance(lb, dict) else lb for lb in spec.get("labels") or []]
        spec.pop("story", None)
        ex = spec.setdefault("export", {})
        ex.pop("px_scale", None)
        if _KEYS.get("terrain"):                         # 5.22.0 (run day 7, item 21): the tour's one DEM, read once before the renders
            import tour_relief
            tour_relief.apply(spec, _KEYS["terrain"])
        if _KEYS.get("relief_z") and isinstance(spec.get("terrain"), dict) and spec["terrain"].get("exaggeration") in (None, "auto"):
            spec["terrain"] = {**spec["terrain"], "exaggeration": _KEYS["relief_z"]}
    return edit


def render(spec_path: Path, view_ll, out_dir: Path, dpi: float, *, furniture: bool, template: str, brand=None, crs: str | None = None,
           svg: bool = False, keys: dict | None = None, names_apart: bool = False, also_credit: list | None = None, sheet_k: float | None = None,
           display_bbox=None, said: list | None = None) -> dict:
    """One build of the map at this window. -> {png, svg (when asked), visible (display), rect_px, crs, report, claims}. 5.20.0:
    `names_apart` builds the SVG alone and draws it twice: the map without its names (the png) and the names alone (`names`, see
    split_names). 5.22.0: `sheet_k` draws it on the template's sheet that many times larger, `display_bbox` frames it on a display-CRS box."""
    import build_map as bm
    edit = _edit(view_ll, furniture=furniture, template=template, crs=crs, keys=keys if keys is not None else _KEYS.get("keys"),
                 also_credit=also_credit, sheet_k=sheet_k, display_bbox=display_bbox, said=said)

    def edit2(spec, _e=edit, _dpi=dpi):
        _e(spec)
        spec.setdefault("export", {})["dpi"] = max(72, int(math.ceil(float(_dpi))))
    out_dir.mkdir(parents=True, exist_ok=True)
    import made
    # 5.23.4 (run day 10, item 28): a render is kept with a key of what it is drawn from, so a tour cut off by a shell's time limit picks up
    # where it stopped instead of drawing every stop again (the device shell's 180 s calls never finished a six-stop tour)
    kept, ckey = (None, "") if furniture else _kept_render(spec_path, out_dir, view_ll, dpi, furniture=furniture, template=template, brand=brand, crs=crs, svg=svg,
                              keys=keys if keys is not None else _KEYS.get("keys"), names_apart=names_apart, also_credit=also_credit,
                              sheet_k=sheet_k, display_bbox=display_bbox, **({"said": list(said)} if said else {}))
    if kept is not None:
        return kept
    import map_plan as _mp
    try:
        # 5.24.0 (spec one-contract W4; audits RM-06, PS-23): the standing rules act on the person's MapSpec first and the tour's own
        # settings (a bare frame, a fixed window) after them, so a tour of a job's map draws what the job's build drew and a rule put
        # back never turns the stops' furniture on again (made.rules_first)
        res = bm.build(str(spec_path), str(out_dir), ["svg"] if names_apart else (["png", "svg"] if svg else ["png"]), brand=brand, strict=False,
                       keep=True, record=False, spec_edit=made.rules_first(edit2, "the camera tour"))
    except _mp.PlanError as ex:
        # 5.21.3 (run day 7, item 19): a stop's wider window past a raster's read cap (HRSL: 4,096 cells a side) ended the tour in a traceback;
        # it is said as the view that cannot be drawn, with the plan's own reason
        raise ViewsError(f"the view {out_dir.name.replace('stop-', '')} ({', '.join(f'{v:.3f}' for v in view_ll)}) cannot be drawn: {ex} "
                         "(a stop is drawn 1.6 times wider than its view; give a smaller view)", getattr(ex, "code", gc.EXIT_USAGE)) from None
    objs = res.pop("_objects", None) or {}
    png = next((f for f in res["files"] if f.endswith(".png") and "_mute" not in f), None)
    svg_path = next((f for f in res["files"] if f.endswith(".svg") and "_mute" not in f), None)
    names = None
    if names_apart and svg_path:
        names = draw_apart(Path(svg_path), float(res.get("dpi") or dpi))
        png = names.pop("png")
    if png is None:
        raise ViewsError(f"the render for {view_ll} wrote no picture: " + gc.why_refused(res["findings"]),
                         gc.EXIT_LINT)
    fr = (res.get("report") or {}).get("frame") or {}
    k = float(res.get("dpi") or dpi) / 25.4
    r = fr.get("rect_mm") or [0, 0, 0, 0]
    rec = {"png": png, "svg": svg_path, "visible": tuple(fr.get("visible") or ()), "crs": fr.get("crs") or res.get("crs"),
            "rect_px": [r[0] * k, r[1] * k, r[2] * k, r[3] * k], "report": res.get("report") or {}, "findings": res.get("findings") or [],
            "dpi": float(res.get("dpi") or dpi), "names": names, "claims": claims_of(objs.get("plan")), "sheet_k": sheet_k or 1.0,
            "display": res.get("display") or {},
            "checks": res.get("checks") or {}, "records": list(objs.get("records") or []), "plan": objs.get("plan") if furniture else None}
    if not furniture:                                # 5.23.4: a stop's render is kept; a frame with its furniture (the plan) is not
        _keep_render(out_dir, ckey, {k: v for k, v in rec.items() if k not in ("plan", "records")})
    return rec


KEPT_RENDER = "render.kept.json"


def _render_key(spec_path: Path, view_ll, dpi, **kw) -> str:
    """What a render is drawn from: the MapSpec's bytes, the files it names (size and time), the window and every option, and the plugin's code."""
    import hashlib
    h = hashlib.sha256()
    sp = Path(spec_path)
    try:
        h.update(sp.read_bytes())
        spec = gc.load_mapspec(sp)
    except Exception:  # noqa: BLE001 - an unreadable spec is simply not kept
        return ""
    for ly in (spec or {}).get("layers") or []:
        f = ((ly or {}).get("source") or {}).get("path")
        if f:
            q = (sp.parent / f) if not Path(f).is_absolute() else Path(f)
            if q.is_file():
                st = q.stat()
                h.update(f"{q}:{st.st_size}:{st.st_mtime_ns}".encode())
    h.update(json.dumps({"view": list(view_ll), "dpi": dpi, **kw, "footer_mm": _KEYS.get("footer_mm"), "polar_cap": _KEYS.get("polar_cap"), "code": gc.code_state()}, sort_keys=True, default=str).encode())
    return h.hexdigest()


def _kept_render(spec_path: Path, out_dir: Path, view_ll, dpi, **kw) -> tuple:
    key = _render_key(spec_path, view_ll, dpi, **kw)
    f = Path(out_dir) / KEPT_RENDER
    if not key or not f.is_file():
        return None, key
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, key
    rec = doc.get("render") or {}
    if doc.get("key") != key or not rec.get("png") or not Path(rec["png"]).is_file():
        return None, key
    rec["visible"] = tuple(rec.get("visible") or ())
    rec.setdefault("records", [])                     # 5.24.0 merge: a kept stop carries no plan objects (a frame with furniture is not kept)
    rec.setdefault("plan", None)
    labels = ((rec.get("names") or {}).get("labels")) or []
    if labels:                                        # each name's picture is kept beside the record
        from PIL import Image
        try:
            for lb in labels:
                lb["image"] = Image.open(Path(out_dir) / lb["image"]).copy()
        except (OSError, KeyError, TypeError):
            return None, key
    return rec, key


def _keep_render(out_dir: Path, key: str, rec: dict) -> None:
    if not key:
        return
    try:
        doc = copy.deepcopy({k: v for k, v in rec.items() if k != "names"})
        names = rec.get("names")
        if names:
            nd = {k: v for k, v in names.items() if k != "labels"}
            nd["labels"] = []
            for i, lb in enumerate(names.get("labels") or []):
                fn = f"name-{i:04d}.png"
                lb["image"].save(Path(out_dir) / fn)
                nd["labels"].append({**{k: v for k, v in lb.items() if k != "image"}, "image": fn})
            doc["names"] = nd
        (Path(out_dir) / KEPT_RENDER).write_text(json.dumps({"key": key, "render": doc}, default=str), encoding="utf-8")
    except (OSError, TypeError, ValueError, AttributeError):
        pass


def claims_of(plan) -> list[dict]:
    """What a render's map draws, as credit claims another render's footer can carry (display.credits)."""
    from display import credits as dc
    return [c.as_dict() for c in dc.claims(plan)] if plan is not None else []


def missing_credits(have: list[dict], others: list[list[dict]]) -> list[dict]:
    """The other renders' claims that the footer's render (`have`) does not make, each once: a holder, a wording or a product it does not name."""
    said = {(c["party"], c.get("wording"), c.get("product"), c.get("via")) for c in have}
    out = []
    for c in (c for recs in others for c in recs):
        k = (c["party"], c.get("wording"), c.get("product"), c.get("via"))
        if k not in said:
            said.add(k)
            out.append(c)
    return out


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: the names apart
def split_names(svg_text: str) -> tuple[str, str, list[dict]]:
    """5.20.0 (run day 1, item 2; run day 2, item 4): a render's SVG as (the map without its names, the names alone on a see-through page,
    the names [{text, x, y (sheet mm), size (mm), anchor, weight, rotate, tracking, halo (mm)}]). Every <text> of the names and the data
    labels is one name with its halo passes; what is not a <text> (a name outlined in its script's face, a place's dot) stays in the map."""
    from lxml import etree
    import map_preview as pv
    from display import drawn
    ns = "{http://www.w3.org/2000/svg}"
    root = etree.fromstring(svg_text.encode("utf-8"), pv._parser())
    texts = drawn.name_units(root, insets=False)
    names = drawn.names(texts)
    keep = set()
    for el in texts:
        keep.add(el)
        keep.update(el.iterancestors())
        keep.update(el.iterdescendants())         # an outlined name's <title> and glyph path go with it
    base = etree.fromstring(svg_text.encode("utf-8"), pv._parser())
    for el in drawn.name_units(base, insets=False):
        el.getparent().remove(el)
    # the names alone: everything that is neither a name, a group holding one, nor the defs and styles (fonts, clips) is taken out
    for el in list(root.iter()):
        if el is root or el in keep or not isinstance(el.tag, str):
            continue
        if el.tag in (f"{ns}defs", f"{ns}style") or any(a.tag == f"{ns}defs" for a in el.iterancestors()):
            continue
        p = el.getparent()
        if p is not None and (p is root or p in keep):
            p.remove(el)
    return etree.tostring(base, encoding="unicode"), etree.tostring(root, encoding="unicode"), names


def whole_names(names: list[dict]) -> list[list[int]]:
    """The positions of `names` that make up one name: a name on two lines is drawn whole or not at all (a tour of the Balkans lost the
    first line of СЕВЕРНА МАКЕДОНИЈА to a town beside it, and named another country)."""
    out: list[list[int]] = []
    for i, n in enumerate(names):
        last = names[out[-1][-1]] if out else {}
        same = n.get("whole") and last.get("whole") == n["whole"] and abs(last["x"] - n["x"]) < n["size"] and 0 < n["y"] - last["y"] < 2 * n["size"]
        if same:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def draw_apart(svg_path: Path, dpi: float) -> dict:
    """The render drawn twice from its SVG: the map without its names (a PNG beside the SVG) and each name as its own small picture, cut from
    the names drawn alone at the render's dpi. -> {png, labels: [{text, image (RGBA), cx, cy (render px)}]}."""
    import io
    import numpy as np
    from PIL import Image
    import map_export as mx
    base_svg, names_svg, names = split_names(svg_path.read_text(encoding="utf-8"))
    png = svg_path.with_name(svg_path.stem + ".png")
    png.write_bytes(mx.rasterize(mx.to_pdf_bytes(base_svg, "map"), dpi, base_svg))
    out = {"png": str(png), "labels": []}
    if not names:
        return out
    layer = Image.open(io.BytesIO(mx.rasterize(mx.to_pdf_bytes(names_svg, "names"), dpi, names_svg, alpha=True))).convert("RGBA")
    from scipy import ndimage
    alpha = np.asarray(layer.getchannel("A"))
    k = dpi / 25.4
    measure = {}
    boxes = []                                           # each name's measured box, in its own (unrotated) frame about its anchor
    box_of = []                                          # 5.24.0: the name each box belongs to (a name along a line has a box per letter)
    for i_n, n in enumerate(names):
        if n.get("glyphs"):
            hs = n["size"] * k
            pad = (n["halo"] / 2 + 0.3) * k
            for gx, gy, ga in n["glyphs"]:
                boxes.append((gx * k, gy * k, math.radians(ga), -0.6 * hs - pad, -0.75 * hs - pad, 0.6 * hs + pad, 0.75 * hs + pad))
                box_of.append(i_n)
            continue
        box_of.append(i_n)
        wt = 600 if n["weight"] >= 550 else 400
        if wt not in measure:
            measure[wt] = _font(wt)
        size_px = max(4, int(round(n["size"] * k)))
        try:
            # 5.22.0: an outlined name carries its own width (its script's face, which Inter cannot measure)
            w = n["w_mm"] * k if n.get("w_mm") else measure[wt](size_px).getlength(n["text"]) + n["tracking"] * k * len(n["text"])
        except Exception:  # noqa: BLE001 - a face that cannot measure: a generous guess
            w = 0.62 * size_px * len(n["text"])
        x, y, s = n["x"] * k, n["y"] * k, n["size"] * k
        x0 = x - (w / 2 if n["anchor"] == "middle" else w if n["anchor"] == "end" else 0.0)
        pad = (n["halo"] / 2 + 0.3) * k
        boxes.append((x, y, math.radians(n["rotate"]), x0 - pad - x, -1.0 * s - pad, x0 + w + pad - x, 0.35 * s + pad))
    # every blob of ink (a letter with its halo) goes to the name whose box holds its centre, so a name's picture never carries a piece of
    # the name beside it, however close the two were set
    lab, nb = ndimage.label(alpha > 6)
    owner = np.zeros(nb + 1, dtype=np.int64) - 1
    objs = ndimage.find_objects(lab)
    for j, sl in enumerate(objs, start=1):
        if sl is None:
            continue
        cy, cx = (sl[0].start + sl[0].stop) / 2, (sl[1].start + sl[1].stop) / 2
        best, bd = -1, None
        for i, (x, y, a, l0, t0, l1, t1) in enumerate(boxes):
            u = (cx - x) * math.cos(a) + (cy - y) * math.sin(a)
            v = -(cx - x) * math.sin(a) + (cy - y) * math.cos(a)
            d = max(l0 - u, u - l1, 0.0) + max(t0 - v, v - t1, 0.0)
            if bd is None or d < bd:
                best, bd = i, d
        if best >= 0 and bd <= 0.6 * k:
            owner[j] = box_of[best]
    for lines in whole_names(names):
        i, n = lines[0], names[lines[0]]
        js = np.where(np.isin(owner, lines))[0]
        if not len(js):
            continue
        tx0, ty0 = min(objs[j - 1][1].start for j in js), min(objs[j - 1][0].start for j in js)
        tx1, ty1 = max(objs[j - 1][1].stop for j in js), max(objs[j - 1][0].stop for j in js)
        m = np.isin(lab[ty0:ty1, tx0:tx1], js)
        im = layer.crop((tx0, ty0, tx1, ty1))
        a_ = np.asarray(im.getchannel("A")) * m
        im.putalpha(Image.fromarray(a_.astype("uint8")))
        # the name is pinned by its anchor (the point the label engine set it from, beside its place's dot), its picture kept at its offset
        out["labels"].append({"text": n.get("whole") or n["text"], "image": im, "ax": n["x"] * k, "ay": n["y"] * k, "ox": tx0 - n["x"] * k, "oy": ty0 - n["y"] * k})
    return out


def name_sprites(rec: dict, k: float) -> list[dict]:
    """A render's names as the frames draw them: each name's picture scaled once by `k` (the render's pixels to the video's at the print
    map's own size, so a name never grows or shrinks with the camera) and its centre in display units."""
    from PIL import Image
    x0, y0, x1, y1 = rec["visible"]
    px0, py0, px1, py1 = rec["rect_px"]
    sx, sy = (px1 - px0) / (x1 - x0), (py1 - py0) / (y1 - y0)
    out = []
    for lb in (rec.get("names") or {}).get("labels") or []:
        im = lb["image"]
        w, h = max(1, int(round(im.size[0] * k))), max(1, int(round(im.size[1] * k)))
        im = im.resize((w, h), Image.Resampling.LANCZOS) if (w, h) != im.size else im
        out.append({"text": lb["text"], "rgb": im.convert("RGB"), "a": im.getchannel("A"), "w": w, "h": h, "ox": lb["ox"] * k, "oy": lb["oy"] * k,
                    "x": x0 + (lb["ax"] - px0) / sx, "y": y1 - (lb["ay"] - py0) / sy})
    return out


def blocked_table(mask):
    """A summed-area table of the pixels names keep off (the furniture over the map): any(box) in O(1)."""
    import numpy as np
    m = np.asarray(mask, dtype=bool).astype(np.int32)
    t = np.zeros((m.shape[0] + 1, m.shape[1] + 1), dtype=np.int64)
    t[1:, 1:] = m.cumsum(0).cumsum(1)
    return t


def _box_hits(t, box) -> bool:
    h, w = t.shape[0] - 1, t.shape[1] - 1
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    x1, y1 = min(w, int(math.ceil(box[2]))), min(h, int(math.ceil(box[3])))
    if x1 <= x0 or y1 <= y0:
        return False
    return bool(t[y1, x1] - t[y0, x1] - t[y1, x0] + t[y0, x0] > 0)


def place_names(pic, sources: list[tuple[list[dict], float]], win: tuple, table=None, gap: float = 4.0, avoid=(), dry: bool = False,
                size: tuple | None = None, prefer=()) -> list[dict]:
    """5.20.0: the names on this frame's map picture, each drawn once. The finer render's names go first; a name the coarser render also
    has is drawn whole (never two copies cross-fading at two sizes), one the other render does not have fades with its render's weight; a
    name that would touch one already drawn, or the furniture over the map (`table`, blocked_table), is left out. -> the names drawn.
    5.22.0 (run day 4, item 12; run day 5, items 16 and 17): a name already drawn near its place is not drawn again from another render
    ("Canongate" twice, "DAKAR DAKAR"); a name under a box of `avoid` (the caption, map picture pixels) is left out while that box shows;
    `dry` places without drawing (`pic` may then be None, with `size`). 5.24.3 (run day 12, i034.30): the names in `prefer` (the ones the
    showing caption says) are placed first, so a caption that names Fira and Thirasia finds them on the map."""
    mw, mh = pic.size if pic is not None else size
    if prefer:
        pf = set(prefer)
        sources = [(sorted(labs, key=lambda lb: lb["text"] not in pf), w_) for labs, w_ in sources]
    # 5.25.14 (run 21, item 61): of one name in two cases (the ground's "KANYAMA", the place names' "Kanyama"), the one in the area names'
    # capitals goes first, so the name kept matches the neighbourhood names round it
    _folds: dict = {}
    for labs, _w in sources:
        for lb in labs:
            _folds.setdefault(str(lb["text"]).casefold(), set()).add(lb["text"])
    if any(len(v) > 1 for v in _folds.values()):
        pf2 = {str(x).casefold() for x in prefer or ()}
        def turn(lb, f) -> tuple:                      # a town the caption says is its own dot's name, not its province's: Bolzano stood there unnamed
            return bool(pf2) and f not in pf2, not (len(_folds[f]) > 1 and str(lb["text"]).isupper() == (f not in pf2))
        sources = [(sorted(labs, key=lambda lb: turn(lb, str(lb["text"]).casefold())), w_) for labs, w_ in sources]
    drawn, boxes = [], []
    placed: dict = {}                          # text -> the centres where it is drawn
    placed_exact: set = set()                  # the names drawn, in their own case
    texts = [{lb["text"] for lb in labs} for labs, _w in sources]
    for si, (labs, wgt) in enumerate(sources):
        others = set().union(*[t for j, t in enumerate(texts) if j != si]) if len(sources) > 1 else set()
        for lb in labs:
            if not (win[0] <= lb["x"] <= win[2] and win[1] <= lb["y"] <= win[3]):
                continue
            a = 1.0 if len(sources) == 1 or lb["text"] in others else float(wgt)
            if a < 0.03:
                continue
            fx = (lb["x"] - win[0]) / (win[2] - win[0]) * mw
            fy = (win[3] - lb["y"]) / (win[3] - win[1]) * mh
            box = (fx + lb["ox"], fy + lb["oy"], fx + lb["ox"] + lb["w"], fy + lb["oy"] + lb["h"])
            if box[0] < 0 or box[1] < 0 or box[2] > mw or box[3] > mh:
                continue                          # 5.23.3 (run day 9, item 27): a name whose place shows but whose letters run past the frame
            near = max(lb["w"], lb["h"]) * 2.0 + gap
            # 5.25.14 (run 21, item 61): the same name in another case is the same name ("KANYAMA" from the ground's neighbourhood names,
            # "Kanyama" from the place names, drawn side by side)
            if any(abs(fx - px_) < near and abs(fy - py_) < near for px_, py_ in placed.get(str(lb["text"]).casefold(), ())) \
                    or (lb["text"] not in placed_exact and str(lb["text"]).casefold() in placed):
                # ... and is drawn once in the frame: a neighbourhood's area name and its settlement's point name sat 190 px apart
                continue
            if any(box[0] < b[2] + gap and b[0] < box[2] + gap and box[1] < b[3] + gap and b[1] < box[3] + gap for b in boxes):
                continue
            if any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in avoid or ()):
                continue
            if table is not None and _box_hits(table, box):
                continue
            if not dry:
                m = lb["a"] if a >= 0.999 else lb["a"].point(lambda v, _a=a: int(v * _a))
                pic.paste(lb["rgb"], (int(round(box[0])), int(round(box[1]))), m)
            boxes.append(box)
            placed.setdefault(str(lb["text"]).casefold(), []).append((fx, fy))
            placed_exact.add(lb["text"])
            drawn.append({"text": lb["text"], "box": box, "alpha": a})
    return drawn


# ---------------------------------------------------------------------------------------------------------------- one frame
RENDERS_HELD = 3            # 5.24.4 (run 11, item 32.12): decoded renders kept in memory at once (a blend takes two, the next stop a third)


class RenderCache:
    """5.24.4 (run 11, item 32.12): the camera's renders, decoded when a frame needs one and let go of when RENDERS_HELD others are newer.
    Every render was held decoded for the whole tour: with an aerial picture under the data (NAIP over Houston) the stops, the wide
    picture and the renders between were each tens of megapixels, and the tour was killed at 8 GB, even at --draft."""

    def __init__(self, paths: list, held: int = RENDERS_HELD):
        self.paths, self.held = [str(p) for p in paths], max(1, int(held))
        self._open: dict = {}
        self.loads = 0

    def __len__(self) -> int:
        return len(self.paths)

    def __getitem__(self, i: int):
        from PIL import Image
        if i in self._open:
            img = self._open.pop(i)
        else:
            with Image.open(self.paths[i]) as im:
                img = im.convert("RGB")
            self.loads += 1
            while len(self._open) >= self.held:
                self._open.pop(next(iter(self._open)))       # the one used longest ago
        self._open[i] = img
        return img


def crop(img, rec: dict, win: tuple, size: tuple):
    """The part of a render's map area that shows `win`, scaled to `size` (subpixel exact: an affine transform, not a rounded crop)."""
    from PIL import Image
    x0, y0, x1, y1 = rec["visible"]
    px0, py0, px1, py1 = rec["rect_px"]
    sx, sy = (px1 - px0) / (x1 - x0), (py1 - py0) / (y1 - y0)
    l, t = px0 + (win[0] - x0) * sx, py0 + (y1 - win[3]) * sy
    r, b = px0 + (win[2] - x0) * sx, py0 + (y1 - win[1]) * sy
    return img.transform(size, Image.Transform.EXTENT, (l, t, r, b), resample=Image.Resampling.BILINEAR)


def contains(outer: tuple, inner: tuple, tol: float = 1e-6) -> bool:
    return outer[0] <= inner[0] + tol and outer[1] <= inner[1] + tol and outer[2] >= inner[2] - tol and outer[3] >= inner[3] - tol


def sources_for(recs: list[dict], win: tuple) -> list[tuple[int, float]]:
    """The renders to draw `win` from, finest first, with their weights: the finest render holding the window, cross-fading into the next
    coarser one as the window grows from FADE_FROM of the finer render's own window to all of it (C4)."""
    # 5.22.0 (run days 4 to 7, tour frames): renders are ranked by the window at which their marks are the print map's size (`nominal`), so
    # the finest one holding the window draws it; a coarser render far past the print size (a stop's blobs) is not faded in over it
    hold = sorted([i for i, r in enumerate(recs) if contains(r["visible"], win)], key=lambda i: _nominal(recs[i]))
    if not hold:
        widest = max(range(len(recs)), key=lambda i: recs[i]["visible"][2] - recs[i]["visible"][0])
        return [(widest, 1.0)]
    ww = win[2] - win[0]
    # 5.29.0 (38-37): of the renders that hold it, the pair whose marks are just under and just over their print size; the finest alone drew a railway at
    # 0.6 of its width until the window left it, so its lines turned thin and broke up in every move
    k = max((n for n, i in enumerate(hold) if recs[i].get("nominal") and _nominal(recs[i]) <= ww), default=0)
    fine = hold[k]
    if k + 1 >= len(hold):
        return [(fine, 1.0)]
    nxt = hold[k + 1]
    nf, nc = _nominal(recs[fine]), _nominal(recs[nxt])
    if recs[nxt].get("nominal") and nc / ww > FADE_MAG_MAX:
        return [(fine, 1.0)]
    share = ww / (recs[fine]["visible"][2] - recs[fine]["visible"][0])
    u = ease(min(1.0, max(0.0, (share - FADE_FROM) / (1.0 - FADE_FROM))))
    if recs[fine].get("nominal") and recs[nxt].get("nominal") and nf < ww < nc:
        at, a0 = math.log(ww / nf) / math.log(nc / nf), min(FADE_AT[1], max(FADE_AT[0], 1.0 - math.log(MAG_MAX) / math.log(nc / nf)))
        u = max(u, ease(min(1.0, max(0.0, (at - a0) / FADE_OVER))))
    return [(fine, 1.0 - u), (nxt, u)] if 0.0 < u < 1.0 else [(nxt if u else fine, 1.0)]


MAG_MAX = 1.3                # 5.22.0: a frame is drawn from a render whose marks are at most this many times the print map's size
MAG_AIM = limits.get("tour_render_zoom_aim")   # a render added for a move is planned to this, so its drawn sheet, a few pixels off the plan, stays within MAG_MAX
FADE_AT = (0.35, 0.5)        # between two renders the picture starts to pass from one to the other this far along their scales: as soon as the coarser one's
FADE_OVER = limits.get("tour_fade_share")   # marks are near enough to their print size, at the middle at the latest, and over this part of the way
FADE_MAG_MAX = 2.0           # a coarser render is faded in only while its marks are at most this many times the print size
RES_MIN = 0.72               # a frame is drawn from a render with at least this many of its pixels to one of the video's
LADDER_MAX = 16              # at most this many renders are added between stops for a tour
LADDER_MAX_K = 2.4           # a render added between stops is drawn on a sheet at most this many times the template


def _nominal(rec: dict) -> float:
    """The window width (display units) at which a render's marks are the print map's size; a render without one (an older caller) is
    taken at its whole width."""
    v = rec.get("nominal")
    return float(v) if v else float(rec["visible"][2] - rec["visible"][0])


def frame_ok(metas: list[dict], win: tuple, mw: float) -> bool:
    """Whether some render holds `win` with its marks within MAG_MAX of their print size, larger or smaller, and at least RES_MIN of its pixels to one of
    the video's: [{visible, nominal, ppu (render pixels per display unit)}]."""
    ww = win[2] - win[0]
    hold = [m for m in metas if contains(m["visible"], win)]
    if not hold:
        return False
    m = min(hold, key=lambda m: abs(math.log(_nominal(m) / ww)))
    return 1.0 / MAG_MAX - 1e-9 <= _nominal(m) / ww <= MAG_MAX + 1e-9 and (m.get("ppu") is None or m["ppu"] * ww / mw >= RES_MIN)


def plan_ladder(wins: list[tuple], metas: list[dict], aspect: float, mw: float, cap: int = LADDER_MAX) -> tuple[list[dict], int]:
    """5.22.0 (run days 4 to 7, tour frames: "line widths of the zoomed-in render on the zoomed-out view", "694 cell sites at the state view's
    size, a solid mass"): the renders a tour needs between its stops, so that every frame of a move is drawn from a render at about the print
    map's size. Walking the moves' windows in order, a window no render draws well gets a new render: its window grown OVERSIZE times,
    widened over the windows that follow while they fit on a sheet LADDER_MAX_K times the template's and their marks stay within MAG_MAX.
    -> ([{visible (display), nominal, sheet_k}], frames still drawn from a render past those limits once `cap` renders were added)."""
    metas = list(metas)
    out: list[dict] = []
    poor = 0
    i = 0
    while i < len(wins):
        w = wins[i]
        if frame_ok(metas, w, mw):
            i += 1
            continue
        if len(out) >= cap:
            poor += 1
            i += 1
            continue
        # its own scale lies as far along the move as window i allows, so one render serves the windows before it and after it
        w0, nxt = w[2] - w[0], next((x for x in wins[i + 1:] if abs((x[2] - x[0]) / (w[2] - w[0]) - 1.0) > limits.get("tour_same_scale_max")), w)
        ww = w0 * (MAG_AIM if nxt[2] - nxt[0] > w0 * 1.01 else 1.0 / MAG_AIM if nxt[2] - nxt[0] < w0 / 1.01 else 1.0)
        box = fit_aspect(_grown(w, max(1.02, OVERSIZE * ww / w0)), aspect)
        j = i + 1
        while j < len(wins):
            cand = fit_aspect(_union([box, _grown(wins[j], 1.02)]), aspect)
            wj = wins[j][2] - wins[j][0]
            if cand[2] - cand[0] > LADDER_MAX_K * ww or not 1.0 / MAG_MAX - 1e-9 <= ww / wj <= MAG_MAX + 1e-9:
                break
            box = cand
            j += 1
        rec = {"visible": box, "nominal": ww, "sheet_k": round((box[2] - box[0]) / ww, 3), "ppu": mw * (box[2] - box[0]) / ww / (box[2] - box[0])}
        out.append(rec)
        metas.append(rec)
        i += 1
    return out, poor


# ---------------------------------------------------------------------------------------------------------------- the run
def run(spec_path, views_src, out_dir, **kw) -> dict:
    """The camera tour (see _run), as a deliverable of kind video.tour. 5.24.0 (spec one-contract W2, W4, W5): built with the job's rules
    when the MapSpec belongs to a job (job_link.job_rules), its record written by deliver.finish, the job told once and never of a draft."""
    import made
    import map_plan as mp
    floor, mp.VECTOR_GROUND_MIN_SHARE = mp.VECTOR_GROUND_MIN_SHARE, 0.0    # 5.25.14 (run 21, item 61): the person's extract wherever it reaches
    try:
        with made.job_rules(spec_path):
            return _run(spec_path, views_src, out_dir, **kw)
    finally:
        mp.VECTOR_GROUND_MIN_SHARE = floor


def _run(spec_path, views_src, out_dir, *, size: str = "slide", fps: float = FPS, brand: str | None = None, draft: bool = False,
         stem: str | None = None, keep_frames: bool = False) -> dict:
    """Render the stops, the wide picture and the overlay, then the frames and the MP4. -> the report."""
    from PIL import Image
    import deliver
    import made
    import animate as an
    import map_plan as mp
    spec_path = Path(spec_path).resolve()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _ext = (gc.load_mapspec(spec_path).get("extent") or {})
    doc = load_views(views_src, default_bbox=(_ext.get("bbox") if str(_ext.get("mode") or "bbox") == "bbox" else None) or built_window(spec_path))
    if size not in SIZES:
        raise ViewsError(f"--size is one of {', '.join(SIZES)}")
    (W, H), template = SIZES[size]
    if draft:
        W, H, fps = W // 2, H // 2, min(fps, 12.5)
    spec = gc.load_mapspec(spec_path)
    stem = stem or f"{spec.get('id', 'map')}_views_{size}"
    work = out_dir / f".{stem}-renders"
    fs: list[dict] = []
    segs, seconds = schedule(doc["views"], fps)
    caps, cfs = caption_plan(doc, segs)
    fs += cfs
    chart, chfs = chart_rows(doc, Path(views_src).parent if not isinstance(views_src, dict) else spec_path.parent)
    fs += chfs
    if chart:                                         # a row keyed to a view reads the view's own name
        names = {v["id"]: str(v.get("label") or v["id"]) for v in doc["views"]}
        for r in chart["rows"]:
            if r["label"] == r["view"] and r["view"] in names:
                r["label"] = names[r["view"]]
    # 0. the print map as it is: its projection pins every render (5.15.0, R10), its tokens colour the overlay, its callouts follow the camera
    # 5.20.1 (run day 3, item 8): the standing rules, as build_map applies them to every render, so the tour's classes are the map's.
    # 5.24.0: the rules' own result on the MapSpec as the person wrote it is the record's (its deviations, what was put back)
    checks = deliver.Checks()
    pol = made.rules_of(spec_path)
    plan0 = mp.prepare(str(spec_path), direct_labels=False, spec_edit=made.rules_first())
    # 5.25.14 (run 21, item 63): the tour's bar in the print map's manner, a ticked line over a map drawn only in lines
    _sb_cfg = (gc.load_mapspec(spec_path).get("elements") or {}).get("scale_bar") or {}
    try:
        import map_render as _mr_sb
        bar_style = _sb_cfg.get("style") if _sb_cfg.get("style") in ("alternating", "line", "ticks") else ("ticks" if _mr_sb.quiet_scale_bar(plan0) else "alternating")
    except Exception:  # noqa: BLE001 - the plan unread: the filled bar, as before
        bar_style = "alternating"
    pinned = str(plan0.crs)
    tour_window.of_heights(doc["views"], pinned)
    tokens = plan0.tokens
    pins = callout_pins(plan0)
    _KEYS["keys"] = raster_keys(plan0)
    _KEYS["polar_cap"] = float(plan0.polar_cap["lat"]) if getattr(plan0, "polar_cap", None) else None
    # 5.22.0 (run day 7, item 21): one DEM for every render, read before the first one (each render fetched its own at the video's size)
    import tour_relief
    t_wins, t_px = tour_windows(doc, pinned, W / H, W)
    relief_pre = tour_relief.prefetch(plan0, t_wins, t_px)
    _KEYS["terrain"] = relief_pre["terrain"]
    # 5.25.2 (run 15, item 44.23): one relief strength for every render. A stop and the wide picture fell in different scale tiers, so the
    # relief was exaggerated differently and the stop's picture showed as a darker box on the wide one where the two met
    try:
        import map_raster as mr_
        _t = plan0.spec.get("terrain") if isinstance(plan0.spec.get("terrain"), dict) else {}
        _KEYS["relief_z"] = mr_.exaggeration(_t.get("exaggeration"), mp.scale_tier(mp.scale_denominator(plan0))["tier"])
    except Exception:  # noqa: BLE001 - each render keeps its own
        _KEYS["relief_z"] = None
    fs += relief_pre["findings"]
    # 1. the overlay: the first view with its furniture, its SVG drawn with the map taken out (the furniture alone), and the same view bare
    v0 = doc["views"][0]
    _KEYS["footer_mm"] = None
    first = render(spec_path, v0["bbox"], work / "overlay", 96.0, furniture=True, template=template, brand=brand, crs=pinned, display_bbox=v0.get("disp"))
    # 5.25.15 (run 22, item 66): the stops' names (GeoNames) brought a third credit line after the map was filmed; the frame of the redrawn
    # sheet was shorter than the map under it, which ran over the credits. The footer keeps a line for them from the start
    need_ = float(((first.get("report") or {}).get("footer") or {}).get("need_mm") or 0.0)
    _KEYS["footer_mm"] = round(need_ + FOOTER_SPARE_LINES * _tm.line_height_mm(FOOTER_NOTE_PT), 2) if need_ else None
    tpl_w_px = Image.open(first["png"]).size[0]
    dpi_out = 96.0 * W / tpl_w_px                                    # the dpi at which the sheet is exactly the video's width
    first = render(spec_path, v0["bbox"], work / "overlay", dpi_out, furniture=True, template=template, brand=brand, crs=pinned, display_bbox=v0.get("disp"), svg=True)
    # 5.25.15 (run 22, item 64): a credit only the furniture brings (the relief in the locator) made the full sheet's footer a line taller
    # than the bare one's, so the two map frames differed and the video stopped; the bare sheet carries the same credits
    bare = render(spec_path, v0["bbox"], work / "bare", dpi_out, furniture=False, template=template, brand=brand, crs=pinned, display_bbox=v0.get("disp"),
                  also_credit=first["claims"])
    crs = first["crs"]
    if any(abs(a_ - b_) > 1.5 for a_, b_ in zip(first["rect_px"], bare["rect_px"])):
        raise ViewsError("the bare render's map frame is not where the full render's is; the frame is fixed for a video, so this is a defect: "
                         "report it with the MapSpec", gc.EXIT_RUNTIME)
    sheet_b = Image.open(bare["png"]).convert("RGBA").resize((W, H), Image.Resampling.LANCZOS)
    overlay = furniture_overlay(first, (W, H)) if first.get("svg") else overlay_of(
        Image.open(first["png"]).convert("RGBA").resize((W, H), Image.Resampling.LANCZOS), sheet_b)
    import numpy as np
    import shapely
    k0 = W / Image.open(first["png"]).size[0]
    r0 = [int(v * k0) for v in first["rect_px"]]
    cover = float((np.asarray(overlay.getchannel("A"))[r0[1]:r0[3], r0[0]:r0[2]] > 0).mean())
    if cover > OVERLAY_MAX:                           # the furniture would hide the moving map
        raise ViewsError(f"the furniture covers {cover:.0%} of the map; turn some of it off for the video (elements.*.on: false)", gc.EXIT_RUNTIME)
    # 5.24.0 (spec one-contract W5; audit L-05): the map's own findings are kept as every video tool keeps them, BLOCK and WARN alike
    # (the tour kept BLOCK only, so a text or accessibility warning of the same MapSpec was said for a time-lapse and not for a tour)
    # 5.25.11 (run 18, item 53 issue 15): the sheet and the stops' renders are canvases the camera crops from (a stop's is OVERSIZE wider
    # than its view), so their framing (MAP-CART-009, "the data fills only 16%") measured a picture nobody sees whole; each stop's own
    # window is measured instead (stop_fill_findings)
    fs += made.carry([f for f in first["findings"] if f.get("id") not in CANVAS_IDS], have=fs)
    made.take_ledger(checks, first)
    # 5.21.5 (run day 3 TODO, item 8): a sheet whose furniture does not fit (the footer's credits running out of the frame) is not filmed
    sheet_blocks = [f for f in first["findings"] if f["severity"] == "BLOCK" and f.get("id") == "MAP-SPEC-005"]
    if sheet_blocks:
        raise ViewsError(f"the video's sheet does not fit: {sheet_blocks[0].get('message')}; fix it on the {template or 'slide'} map first "
                         "(shorter notes, fewer credits, or a larger size), then make the tour", gc.EXIT_RUNTIME)
    own_ids = {f.get("id") for f in first["findings"]}
    kx, ky = W / Image.open(first["png"]).size[0], H / Image.open(first["png"]).size[1]
    mrect = [first["rect_px"][0] * kx, first["rect_px"][1] * ky, first["rect_px"][2] * kx, first["rect_px"][3] * ky]
    mw, mh = int(round(mrect[2] - mrect[0])), int(round(mrect[3] - mrect[1]))
    aspect = mw / max(1, mh)
    # 5.24.2 (run 10, item 28.26): a stop holds its whole box clear of its caption; the caption sat over Arizona's south on the first stop
    furn_boxes = [[r["rect_mm"][0] * first["dpi"] / 25.4 * kx, r["rect_mm"][1] * first["dpi"] / 25.4 * ky,
                   r["rect_mm"][2] * first["dpi"] / 25.4 * kx, r["rect_mm"][3] * first["dpi"] / 25.4 * ky]
                  for r in ((first["report"] or {}).get("overlays") or {}).values() if r.get("rect_mm")]
    # 5.24.3 (run day 12, i035.82): and clear of the legend, the locator and the north arrow, which sat over the cells of zoomed stops
    # 5.25.11 (run 18, items 52 issue 27, 53 issue 15): a view is framed at the least zoom-out (and a small shift) that keeps its own box off
    # the furniture and the caption; growing the box by every side's furniture first made France a quarter of a 16:9 frame
    views_own = [view_box(v, crs) for v in doc["views"]]

    def stop_windows(boxes: list) -> tuple[list, list]:
        wins = [clear_window(own, v, boxes, mrect, aspect, W / 1920)
                or fit_aspect(furniture_room(caption_room(own, v, mw, mh, W / 1920), boxes, mrect), aspect) for own, v in zip(views_own, doc["views"], strict=True)]
        return tall_cut(wins, views_own, doc["views"], aspect)
    views_disp, notes_cut = stop_windows(furn_boxes)
    # 5.29.0 (first pass 2-35, 2-36): the chart took the bottom left corner over the scale bar and the key, and the stops were framed clear of the
    # title and the key and not of it: it is placed first, where the stops show least of what the map is about, and the stops then clear it too
    about_ = over.shapes(plan0, crs)
    panel, panel_font, panel_avoid = None, None, []
    if chart:
        import flythrough as _fl
        import heat_anim as _ha
        panel = chart_panel(chart)
        panel_font = str(_fl.face_ttf(getattr(plan0, "style", None), "body", 600))
        s_c = W / 1920
        panel_avoid = [list(r) for r in furn_boxes] + [[mrect[0], mrect[3] - 72 * s_c, mrect[0] + mw * 0.32 + 80 * s_c, mrect[3]]]
        panel["_busy"] = over.ground(about_, [views_disp[i] for i, v in enumerate(doc["views"]) if v["stop"]], mrect, (W, H))
        panel_rect = [float(v) for v in _ha.paint_chart(Image.new("RGB", (W, H)), 0.0, panel, tokens, font_path=panel_font, avoid=panel_avoid, frame=mrect, current=-1)[1]]
        views_disp, notes_cut = stop_windows(furn_boxes + [panel_rect])
    # 2. the renders the camera crops from: each stop OVERSIZE wider, and one wide picture of every view. 5.22.0 (run days 4 to 7, tour
    # frames): each on the template's sheet scaled to its window (so a stop's view has the print map's own millimetres: marks at the print
    # size, never 1.6 times it), framed on its window in the display CRS (run day 4, item 12: a lon/lat box of a skewed Equal Earth window
    # framed another place, and one past the globe was cropped), and renders added between stops where a move would draw from one far
    # past the print size (plan_ladder)
    import layout as _lo
    try:
        _rm = _lo.apply_layout(_lo.load_template(_lo.scaled_name(template, 1.0)), spec)["map"]
        aspect_r = float(_rm["w"]) / float(_rm["h"])
    except (_lo.LayoutError, KeyError, TypeError, ZeroDivisionError):
        aspect_r = aspect
    map_mm_w = (first["rect_px"][2] - first["rect_px"][0]) / (first["dpi"] / 25.4)

    def _meta(r):                                       # the window at which the render's marks are the print size, its pixels per unit
        vw = r["visible"][2] - r["visible"][0]
        pw = r["rect_px"][2] - r["rect_px"][0]
        r["nominal"] = vw * map_mm_w / max(1e-9, pw / (r["dpi"] / 25.4))
        r["ppu"] = pw / max(1e-12, vw)
        return r

    def _draw(win_d, nominal_w, name, said=None):
        k_ = max(1.0, min(_lo.SCALED_MAX, (win_d[2] - win_d[0]) / max(1e-12, nominal_w)))
        return _meta(render(spec_path, to_lonlat(win_d, crs), work / name, dpi_out, furniture=False, template=template, brand=brand, crs=pinned,
                            names_apart=True, sheet_k=round(k_, 3), display_bbox=win_d, said=said))
    recs = []
    stops = [i for i, v in enumerate(doc["views"]) if v["stop"]]
    pre = prefetch_imagery(spec_path, [to_lonlat(_grown(views_disp[i], OVERSIZE), crs) for i in stops]
                           + [to_lonlat(_grown(_union(views_disp), 1.1), crs)])
    prepare_frames(plan0, [(to_lonlat(read_window(fit_aspect(_grown(b, OVERSIZE), aspect_r)), crs), scale_of(to_lonlat(b, crs), map_mm_w))
                           for b in [views_disp[i] for i in stops] + [_union(views_disp)]])
    import time as _time
    t_r = _time.time()
    seen_w: dict = {}
    stop_rec: dict = {}                                 # view -> its stop's render
    # 5.25.11 (run 17, item 51 issue bq): each stop's render names the places its captions say (Darling Harbour, Central Station), gathered
    # over every stop that shares the render
    said_w: dict = {}
    for i in stops:
        k_w = tuple(round(v, 6) for v in fit_aspect(_grown(views_disp[i], OVERSIZE), aspect_r))
        said_w.setdefault(k_w, []).extend(c["line"] for c in caps if c.get("view") == doc["views"][i]["id"])
    for i in stops:
        b = views_disp[i]
        wide = fit_aspect(_grown(b, OVERSIZE), aspect_r)
        key = tuple(round(v, 6) for v in wide)
        if key in seen_w:                               # 5.20.0 (run day 2, item 4): a stop the tour comes back to is rendered once
            stop_rec[i] = seen_w[key]
            continue
        seen_w[key] = stop_rec[i] = len(recs)
        recs.append(_draw(wide, b[2] - b[0], f"stop-{doc['views'][i]['id']}", said=list(dict.fromkeys(said_w.get(key) or [])) or None))
    union = (min(b[0] for b in views_disp), min(b[1] for b in views_disp), max(b[2] for b in views_disp), max(b[3] for b in views_disp))
    union = fit_aspect((union[0] - (union[2] - union[0]) * 0.05, union[1] - (union[3] - union[1]) * 0.05,
                        union[2] + (union[2] - union[0]) * 0.05, union[3] + (union[3] - union[1]) * 0.05), aspect_r)
    # 5.20.0 (run day 1, item 2): the wide picture only when no stop's render already holds every view; it was finer than a whole-region stop
    # and cross-faded into it through the final hold, so the names were drawn twice at two sizes
    if not any(contains(r["visible"], union) for r in recs):
        widest_view = max(b[2] - b[0] for b in views_disp)
        recs.append(_draw(union, max(widest_view, (union[2] - union[0]) / 3.0), "wide"))
    # the moves' frames: where none of these draws a frame near the print size, a render between (5.22.0)
    move_wins = []
    for f_ in range(max(1, int(round(seconds * fps)))):
        w_, s_ = camera(views_disp, segs, f_ / fps)
        if s_["kind"] == "move":
            move_wins.append(w_)
    ladder, poor = plan_ladder(move_wins, [{"visible": r["visible"], "nominal": r["nominal"], "ppu": r["ppu"]} for r in recs], aspect_r, mw)
    for j, lw in enumerate(ladder):
        recs.append(_draw(lw["visible"], lw["nominal"], f"between-{j + 1}"))
    if poor:
        fs.append(finding("MAP-OUT-013", "INFO", f"{poor} frame(s) of the moves are drawn from a render more than {MAG_MAX:g} times the print map's "
                                                 f"size or below its resolution: the tour already has {LADDER_MAX} renders between its stops "
                                                 "(shorten the long moves or add a stop between)"))
    fs += ground_changes([(f"the stop '{doc['views'][i]['id']}'", recs[n]) for i, n in stop_rec.items()])
    for r in recs:
        if r["crs"] != crs:
            raise ViewsError(f"a render came back in {r['crs']}, the overlay in {crs}, although every render is pinned to the print map's projection; "
                             "report it with the MapSpec", gc.EXIT_RUNTIME)
        fs += own_blocks([f for f in r["findings"] if f.get("id") not in CANVAS_IDS], own_ids, fs)
        made.take_ledger(checks, r)
    fs += stop_fill_findings(plan0, crs, views_disp, doc["views"], views_own, aspect)
    # The overlay's footer is the first view's: what a stop draws and the first view does not (its names, a layer, the finer ground) is
    # credited on it too, so every frame names every holder of what the video shows
    more = missing_credits(first["claims"], [r.get("claims") or [] for r in recs])
    if more:
        kw = {"template": template, "brand": brand, "crs": pinned, "display_bbox": v0.get("disp")}
        first = render(spec_path, v0["bbox"], work / "overlay", dpi_out, furniture=True, svg=True, also_credit=more, **kw)
        # 5.24.2 (run 10, item 28.25): the bare sheet keeps its footer (OFF), so it is drawn again with the same credits; the first view's
        # shorter source line stayed under the overlay's longer one and the two printed over each other
        bare = render(spec_path, v0["bbox"], work / "bare", dpi_out, furniture=False, also_credit=first["claims"], **kw)
        sheet_b = Image.open(bare["png"]).convert("RGBA").resize((W, H), Image.Resampling.LANCZOS)
        overlay = furniture_overlay(first, (W, H)) if first.get("svg") else overlay_of(
            Image.open(first["png"]).convert("RGBA").resize((W, H), Image.Resampling.LANCZOS), sheet_b)
        fs.append(finding("MAP-LIC-014", "INFO", f"the tour's footer also credits what its stops draw and its first view does not: {', '.join(dict.fromkeys(c['name'] for c in more))}"))
    imgs = RenderCache([r["png"] for r in recs])       # 5.24.4 (run 11, item 32.12): at most RENDERS_HELD decoded at once
    style0 = getattr(plan0, "style", None)
    font = _font(600, style0, "title")                # the captions and the pins' figures: the video's headline words, in the title's face
    font_r = _font(400, style0, "body")
    inset = (first["report"] or {}).get("inset") or {}
    units = ((first["report"] or {}).get("scale") or {}).get("units") or "km"
    asked_u = str(((spec.get("elements") or {}).get("scale_bar") or {}).get("units") or "auto")
    logo_px = _logo_px(first, first["dpi"] / 25.4 * kx, first["dpi"] / 25.4 * ky)     # 5.21.5: the scale bar's box kept off the logo
    # 5.21.5 (run day 7 TODO): miles over Hanoi; each frame's window takes its own place's units. 5.24.0: units the MapSpec names
    # (nautical miles on a sea chart, metres on a plan) are the tour's too, as they are the print map's
    units_by_frame = asked_u not in ("mi", "km", "nmi", "m")
    if not units_by_frame:
        units = asked_u
    # the furniture's boxes the caption keeps clear of (the locator, the legend), in video pixels
    keep_clear = [[r["rect_mm"][0] * first["dpi"] / 25.4 * kx, r["rect_mm"][1] * first["dpi"] / 25.4 * ky,
                   r["rect_mm"][2] * first["dpi"] / 25.4 * kx, r["rect_mm"][3] * first["dpi"] / 25.4 * ky]
                  for r in ((first["report"] or {}).get("overlays") or {}).values() if r.get("rect_mm")]
    # 5.20.0 (run day 1, item 2; run day 2, item 4): the names are drawn apart from the map, once a frame, at the print map's own size: each
    # render's names as small pictures (name_sprites), placed where their places are in this frame's window, kept off the furniture over the
    # map (the title block, the north arrow, the legend, the scale bar) and never two copies of one name in a dissolve
    mx0, my0 = int(round(mrect[0])), int(round(mrect[1]))
    from PIL import ImageFilter
    furn = overlay.getchannel("A").crop((mx0, my0, mx0 + mw, my0 + mh)).point(lambda v: 255 if v > 24 else 0).filter(ImageFilter.MaxFilter(5))
    fa = np.asarray(furn) > 0
    s_ = W / 1920
    fa[max(0, mh - int(72 * s_)):, :min(mw, int(mw * 0.32 + 80 * s_))] = True       # the scale bar's corner (_scale_bar), drawn each frame
    for r in keep_clear:
        fa[max(0, int(r[1] - my0)):max(0, int(math.ceil(r[3] - my0))), max(0, int(r[0] - mx0)):max(0, int(math.ceil(r[2] - mx0)))] = True
    if chart:
        # 5.24.0 (audit PAR-13): the chart is the videos' one chart panel, placed once for the whole run, inside the map frame and clear of
        # the furniture and the scale bar's corner; the names and the captions keep clear of it as of any other element
        prect = panel_rect
        keep_clear = keep_clear + [prect]
        fa[max(0, int(prect[1] - my0)):max(0, int(math.ceil(prect[3] - my0))), max(0, int(prect[0] - mx0)):max(0, int(math.ceil(prect[2] - mx0)))] = True
    table = blocked_table(fa)
    sprites = [name_sprites(r, (dpi_out / r["dpi"]) * kx) for r in recs]
    # 5.22.0 (run day 8, items 22 and 23): each caption sits where it covers the fewest names of its view (the bottom first, then the top,
    # then a lower corner), and a name its box still meets is left out while it shows: a tour caption box covered Hvolsvöllur
    subj_pts = subject_points(plan0, crs)
    # 5.24.3 (run day 12, i035.84 and i035.81): on a map whose colours run light to dark for less to more, a veil that lightens the land
    # outside the stop reads as less of the thing; there it greys the land instead, keeping its lightness
    # 5.25.12 (run 19, issue 56-21): the greyed land outside a stop read as the map's No data grey; a map that keys No data fades toward the
    # page colour instead
    _nd = any(int(getattr(getattr(l, "cls", None), "nodata", 0) or 0) > 0 for l in getattr(plan0, "layers", []) or [])
    veil_grey = not _nd and any(getattr(l, "palette_kind", None) in ("sequential", "diverging") for l in getattr(plan0, "layers", []) or [])
    # 5.25.11 (run 18, issues 52-23, 53-16): each stop's veil opens on its own areas, and a stop with no area outside them in view is not veiled
    f_shapes = focus_shapes(plan0, crs)
    openings = [about_opening(plan0, crs, v["about"], v["id"]) if v.get("about") else stop_opening(f_shapes, views_own[i])
                for i, v in enumerate(doc["views"])]
    veil_ok: dict = {}
    # a stop with no areas of its own to open on, over a surface or classed areas: the veil would cross them with an edge of its own and show
    # one value in two colours, a class the key does not have; it is veiled only where the view asks for it (focus: true)
    coloured = any(l.role in ("raster", "contour") or (l.kind == "polygon" and symbols.classed(l)) for l in plan0.layers)
    veil_off = [coloured and o is None for o in openings]
    # the data's own areas a caption names are marked at its stop, and named where the map does not name them (display.said_areas)
    marked: dict = {}
    for i, v in enumerate(doc["views"]):
        for c in caps:
            if c.get("view") == v["id"] and i in stop_rec:
                here = [a for a in said_areas.find(plan0, crs, c["line"]) if a.shape.intersects(shapely.box(*views_disp[i]))]
                if here:
                    marked.setdefault(i, []).extend(here)
                    have_ = {str(lb["text"]).casefold() for lb in sprites[stop_rec[i]]}
                    sprites[stop_rec[i]] += said_areas.names([a for a in here if a.said.casefold() not in have_], font, tokens, W, views_disp[i], sprites[stop_rec[i]], mw)
    all_texts = {lb["text"] for sp in sprites for lb in sp}
    stay = None
    for c in caps:
        win_c, seg_c = camera(views_disp, segs, min(seconds - 1e-6, c["start"] + 1e-3))
        src_c = hold_source(recs, stop_rec, seg_c, win_c)
        c["said"] = said_names(c["line"], all_texts)
        drawn_c = place_names(None, [(sprites[i], wgt) for i, wgt in src_c], win_c, table, dry=True, size=(mw, mh), prefer=c["said"])
        # 5.25.11 (run 17, item 51 issue bq): a name the caption says weighs as the message's own marks, and the caption keeps the place
        # the last one had unless that covers clearly more (the Newtown caption jumped to the top left over one name)
        said_boxes = [(d["box"][0] + mx0, d["box"][1] + my0, d["box"][2] + mx0, d["box"][3] + my0) for d in drawn_c if d["text"] in c["said"]]
        c["where"], c["box"], c["covers"] = caption_place(c["line"], (W, H), mrect, font, keep_clear,
                                                          [(d["box"][0] + mx0, d["box"][1] + my0, d["box"][2] + mx0, d["box"][3] + my0) for d in drawn_c],
                                                          lambda b: _box_hits(table, (b[0] - mx0, b[1] - my0, b[2] - mx0, b[3] - my0)),
                                                          subject=subject_boxes(subj_pts, win_c, [mx0, my0, mx0 + mw, my0 + mh], W / 1920) + said_boxes,
                                                          stay=stay, keep_off=[veil_key_box(mrect, W, font_r, furn_boxes, veil_words(veil_grey))],
                                                          ground=over.ground(about_, [win_c], mrect, (W, H)))
        stay = c["where"]
    t_f = _time.time()
    # 3. the frames, piped to ffmpeg as raw pictures (5.20.0, run day 2, item 4: a 40 s tour took 8 min 47 s writing and reading a PNG a frame);
    # a frame whose window, renders and lit row are the last frame's (every frame of a hold) reuses its map and furniture
    exe = an.ffmpeg_exe()
    files = []
    mp4 = out_dir / f"{stem}_{W}x{H}.mp4"
    enc = None
    if exe:
        # 5.24.0 (audit BLD-14): the hidden accreditation in the file's metadata, as every other video tool writes it (the tour's comment
        # was one fixed line), never in a frame
        meta = made.video_meta(plan0.brand, str(spec.get("id") or stem))
        cmd = [exe, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-framerate", f"{fps:g}", "-i", "-",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
               # 5.24.3 (run day 12, i035.78): a ceiling on the bit rate, so a dense mesh (France's H3 cells) does not make a 49 s tour 25.6 MB
               "-maxrate", f"{tour_kbps(W, H)}k", "-bufsize", f"{TOUR_BURST_S * tour_kbps(W, H)}k"]
        for k_, v_ in meta.items():
            if v_:
                cmd += ["-metadata", f"{k_}={v_}"]
        cmd.append(str(mp4))
        enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    frames_dir = Path(tempfile.mkdtemp(prefix="gm-views-"))
    poster = out_dir / f"{stem}_poster.png"
    n = max(1, int(round(seconds * fps)))
    last_key, last_base, reused = None, None, 0
    last_whole, last_bytes = None, b""
    named: dict = {}
    mark_scale = 0.0
    bar_totals: dict = {}            # 5.25.6: each stop's held bar length, by units
    for f in range(n):
        t = f / fps
        win, seg = camera(views_disp, segs, t)
        # 5.20.0 (run day 1, item 2): a hold is drawn from its own stop's render alone, never a dissolve
        src = hold_source(recs, stop_rec, seg, win)
        mark_scale = max(mark_scale, _nominal(recs[src[0][0]]) / (win[2] - win[0]))     # 5.22.0: the marks' size against the print map's
        lit = lit_row(chart, doc, segs, t) if chart else {}
        cap = next((c for c in caps if c["start"] - CAPTION_LEAD_S <= t < c["end"]), None)
        fade = min(1.0, (t - (cap["start"] - CAPTION_LEAD_S)) / 0.3, (cap["end"] - t) / 0.3) if cap else 0.0
        cap_box = cap.get("box") if cap and fade > 0.02 else None
        veil = focus_veil_alpha(doc["views"], views_own, views_disp, seg, t)
        if veil_off[seg["a"]] and doc["views"][seg["a"]].get("focus") is not True:
            veil = 0.0
        if veil > 0:
            vk = (seg["a"], tuple(round(v, 6) for v in win))
            if vk not in veil_ok:
                veil_ok[vk] = veil_needed(f_shapes, openings[seg["a"]], win, told=bool(doc["views"][seg["a"]].get("about")))
            veil = veil if veil_ok[vk] else 0.0
        key = (tuple(round(v, 6) for v in win), tuple((i, round(w_, 4)) for i, w_ in src), current_row(lit) if chart else -1,
               tuple(round(v, 1) for v in cap_box) if cap_box else None, round(veil, 2), seg["a"] if seg["kind"] == "hold" and seg["a"] in marked else -1)
        whole = (key, cap["line"] if cap else None, round(fade, 3), round(pin_alpha(seg, t), 3) if pins else 0.0)
        if whole == last_whole and f > 0:              # a held frame with its caption and pins as they were: the same picture again
            if enc is not None:
                try:
                    enc.stdin.write(last_bytes)
                except (BrokenPipeError, OSError):
                    break
            if keep_frames:
                shutil.copy(frames_dir / f"f{f - 1:05d}.png", frames_dir / f"f{f:05d}.png")
            reused += 1
            continue
        if key == last_key:
            frame = last_base.copy()
            reused += 1
        else:
            pic = None
            for i, wgt in src:
                part = crop(imgs[i], recs[i], win, (mw, mh))
                pic = part if pic is None else Image.blend(pic, part, wgt)
            if veil > 0.005:
                veil_seen: dict = {}
                pic = _focus_veil(pic, views_own[seg["a"]], win, tokens, veil, grey=veil_grey, opening=openings[seg["a"]], sample=veil_seen)
            if seg["kind"] == "hold" and seg["a"] in marked:
                pic = said_areas.outline(pic, marked[seg["a"]], win, tokens, W)
            avoid_c = [(cap_box[0] - mx0, cap_box[1] - my0, cap_box[2] - mx0, cap_box[3] - my0)] if cap_box else []
            if veil > 0.005:                           # 5.25.14 (run 21, item 63): a name kept off the paler-ground note ("South Hill" ran into it)
                vb_ = veil_key_box(mrect, W, font_r, furn_boxes, veil_words(veil_grey))
                avoid_c = list(avoid_c) + [(vb_[0] - mx0, vb_[1] - my0, vb_[2] - mx0, vb_[3] - my0)]
            for d_ in place_names(pic, [(sprites[i], wgt) for i, wgt in src], win, table, avoid=avoid_c, prefer=(cap or {}).get("said") or ()):
                named[d_["text"]] = named.get(d_["text"], 0) + 1
                if cap is not None:
                    cap.setdefault("_shown", set()).add(d_["text"])
            frame = under_map(sheet_b, pic, (mx0, my0), mrect)
            frame = Image.alpha_composite(frame.convert("RGBA"), overlay)
            _locator_box(frame, inset, win, crs, first["dpi"] / 25.4 * kx, first["dpi"] / 25.4 * ky, tokens)
            _u = _frame_units(crs, win, units) if units_by_frame else units
            if _u not in bar_totals:
                bar_totals[_u] = {i: (scale_bar_model(v, crs, map_mm_w, _u) or {}).get("total") for i, v in enumerate(views_disp)}
            _scale_bar(frame, win, mrect, mw, _u, tokens, font_r, crs, after=logo_px, frame_mm=map_mm_w,
                       keep=tour_bar_total(seg, t, bar_totals[_u]), style=bar_style)
            if veil > 0.005:
                _veil_key(frame, mrect, tokens, font_r, furn_boxes, swatch=veil_seen.get("rgb"), words=veil_words(veil_grey))
            if chart:
                import heat_anim as _ha
                frame = _ha.paint_chart(frame, t, panel, tokens, font_path=panel_font, avoid=panel_avoid, frame=mrect,
                                        current=current_row(lit))[0].convert("RGBA")
            last_key, last_base = key, frame.copy()
        if pins:
            _pins(frame, pins, win, seg, t, mrect, (mw, mh), tokens, font, font_r)
        if cap:
            _caption(frame, cap["line"], mrect, tokens, font, fade, avoid=keep_clear, where=cap.get("where") or "bottom")
        rgb = frame.convert("RGB")
        last_whole, last_bytes = whole, rgb.tobytes()
        if enc is not None:
            try:
                enc.stdin.write(last_bytes)
            except (BrokenPipeError, OSError):
                break
        if f == 0:
            rgb.save(poster)
        if keep_frames:
            rgb.save(frames_dir / f"f{f:05d}.png")
        elif enc is None:
            break                                       # no ffmpeg: the poster is all there is to write
    timing = {"renders_s": round(t_f - t_r, 1), "frames_s": round(_time.time() - t_f, 1), "frames_reused": reused}
    # 5.24.3 (run day 12, i034.30): a caption that names a place the map has a name for, while that name never shows under it
    unseen = caption_names_unseen(caps, locator_names(Path(first["svg"]).read_text(encoding="utf-8")) if first.get("svg") else None)
    if enc is not None:
        fs += unseen
    # 4. the video, its holds record, its captions and its poster
    if enc is not None:
        _out, err = enc.communicate()
        if enc.returncode != 0 or not mp4.is_file():
            raise ViewsError(f"ffmpeg failed: {(err or b'').decode('utf-8', 'replace').strip()[:300]}", gc.EXIT_RUNTIME)
        files.append(str(mp4))
        holds = []
        for s in segs:
            v = doc["views"]
            holds.append({"label": v[s["a"]]["id"], "start": round(s["t0"], 3), "end": round(s["t1"], 3)} if s["kind"] == "hold" else
                         {"label": f"{v[s['a']]['id']} to {v[s['b']]['id']}", "start": round(s["t0"], 3), "end": round(s["t1"], 3), "transition": True})
        Path(str(mp4) + ".holds.json").write_text(json.dumps({"video": mp4.name, "seconds": seconds, "holds": holds}, indent=1), encoding="utf-8")
        files.append(str(mp4) + ".holds.json")
    else:
        fs.append(finding("MAP-OUT-013", "WARN", an.FFMPEG_MISSING))
    vtt = out_dir / f"{stem}.vtt"
    vtt.write_text("WEBVTT\n\n" + "\n".join(f"{_ts(c['start'])} --> {_ts(c['end'])}\n{c['line']}\n" for c in caps), encoding="utf-8")
    files.append(str(vtt))
    files.append(str(poster))
    if keep_frames:
        shutil.copytree(frames_dir, out_dir / f".{stem}-frames", dirs_exist_ok=True)
    shutil.rmtree(frames_dir, ignore_errors=True)
    rep = {"files": files, "seconds": seconds, "frames": n, "fps": fps, "size": [W, H], "views": [v["id"] for v in doc["views"]],
           "stops": len(stops), "renders": len(recs) + 2, "between": len(ladder), "imagery_union": pre, "captions": caps, "chart": bool(chart), "findings": fs,
           "blocked": any(f["severity"] == "BLOCK" for f in fs), "timing": timing,
           "names": {"drawn": len(named), "sources": [len(s_) for s_ in sprites], "texts": sorted(named)[:500]},
           "max_mark_scale": round(mark_scale, 3), "logo_px": [round(v, 1) for v in logo_px] if logo_px else None}
    if relief_pre["notes"] or relief_pre["record"]:
        rep["relief"] = {"notes": relief_pre["notes"], "record": relief_pre["record"]}
    _KEYS.pop("terrain", None)
    # 5.24.0 (spec one-contract W2, W5; audits L-05, L-14, BLD-14, PAR-14, RM-19): the tour finishes as the print map does. Its MP4 is
    # read back (it never was), its captions and chart words go through the text and voice rules, the terms register and the provenance
    # record are written beside it (it wrote neither), and one result record says the kind, the checks that ran and the map's deviations
    import flythrough as _fl
    note_f = _fl.face_note(style0)
    if note_f:
        rep["notes"] = [note_f]
    for nt in compass_mismatch(doc["views"]) + notes_cut:
        rep.setdefault("notes", []).append(nt)
    checks.ran("sequence", len(cfs) + len(chfs) + (1 if poor else 0))      # the stops against each other: captions, chart rows, moves
    if enc is not None:
        fs += made.file_checks(mp4, checks=checks, size_px=(W, H), seconds=n / fps)
    else:
        checks.skipped("output", "no MP4 was written (ffmpeg is not installed here), so there is no video file to read back")
    fs += made.words({"captions": [c["line"] for c in caps] + ([chart["title"]] + [r["label"] for r in chart["rows"]] if chart else [])},
                     plan0.brand, checks=checks)
    shown = ""
    try:
        import terms_register as tr
        shown = tr.svg_shown(Path(first["svg"]).read_text(encoding="utf-8")) if first.get("svg") else ""
    except Exception:  # noqa: BLE001 - the footer's text could not be read back: the register says what it cannot find
        shown = ""
    recs_p = list(first.get("records") or []) + [x for r in recs for x in r.get("records") or []]
    side = made.beside(out_dir, stem, records=recs_p, plan=first.get("plan"), shown=shown, deliverable="video",
                       title=str(((spec.get("elements") or {}).get("title") or {}).get("text") or spec.get("id") or stem),
                       audience=spec.get("audience"), checks=checks)
    fs += side["findings"]
    res = made.finish("video.tour", stem=stem, out_dir=out_dir, files=files, findings=fs, checks=checks, spec_path=spec_path, pol=pol, draft=draft,
                      extra={"id": spec.get("id"), "brand": plan0.brand, "template": template, "provenance": side["provenance"], "terms": side["terms"],
                             "seconds": seconds, "size": [W, H], "views": rep["views"]},
                      why_skipped="not run by the camera tour for this video", tool="views_anim", drew=[first])
    rep["terms"], rep["provenance"] = side["terms"], side["provenance"]
    made.into_report(rep, res)
    rep["_record"] = res
    return rep


def tour_windows(doc: dict, crs: str, aspect: float, video_w: int) -> tuple[list, list]:
    """5.22.0: the lon/lat windows the tour's renders read (each stop grown to the video's shape and by OVERSIZE, the wide picture of them
    all, each with the build's tenth round it) and the pixels each is drawn across, for the tour's one DEM (tour_relief)."""
    disp = [fit_aspect(view_box(v, crs), aspect) for v in doc["views"]]
    wins = [_grown(b, OVERSIZE * 1.25) for b, v in zip(disp, doc["views"]) if v.get("stop", True)]
    px = [int(video_w * OVERSIZE * 1.25)] * len(wins)
    u = _union(disp)
    wins.append(_grown(fit_aspect(u, aspect), 1.1 * 1.25))
    px.append(int(video_w * 1.2 * 1.25))
    out_w, out_px = [], []
    for w, p in zip(wins, px):
        try:
            out_w.append(to_lonlat(w, crs))
            out_px.append(p)
        except ViewsError:
            continue
    return out_w, out_px


def _ts(s: float) -> str:
    h, rem = divmod(float(s), 3600)
    m, sec = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{sec:06.3f}"


_KEYS: dict = {}             # the print map's raster classes for this run's renders (raster_keys)
CAPTION_BRIDGE_S = 4.0       # 5.25.12: a move between two captioned stops this short keeps the first caption until the next fades in
CAPTION_LEAD_S = 0.4         # 5.15.0: a caption starts to fade in this long before the camera arrives, so a stop never opens uncaptioned


def own_blocks(found: list[dict], own_ids: set, have: list[dict]) -> list[dict]:
    """5.15.0 (R10): a render with its furniture off by the animator reports only the findings the full render also reports (the legend
    check on a bare stop, MAP-CART-005, is about furniture the overlay draws), each once. 5.24.0 (audit L-05): BLOCK and WARN alike."""
    import made
    # a warning the full render already gave (the ground is generalized at this scale, the subject is small in the frame) is not said
    # again for every stop with another number in it: one per id; a BLOCK is said for each stop it holds for
    warned = {f.get("id") for f in have if f.get("severity") == "WARN"}
    return [f for f in made.carry(found, have=have, only_ids=own_ids) if f["severity"] == "BLOCK" or f.get("id") not in warned]


def furniture_overlay(first: dict, size: tuple):
    """5.15.0 (R10): the furniture alone, from the full render's own SVG with its map, names and page taken out (svg_groups), drawn on a
    see-through page at the video's size. Nothing placed for the full render's map (a label that avoided the legend) can be left in it."""
    import io
    from PIL import Image
    import map_export as mx
    import svg_groups
    svg_text = Path(first["svg"]).read_text(encoding="utf-8")
    only = svg_groups.variant(svg_text, {"data", "context"}, drop_page=True)
    png = mx.rasterize(mx.to_pdf_bytes(only, "overlay"), float(first["dpi"]), only, alpha=True)
    return Image.open(io.BytesIO(png)).convert("RGBA").resize(size, Image.Resampling.LANCZOS)


def under_map(sheet, pic, at: tuple, rect: list):
    """The sheet with one frame of the moving map on it. A map's edge falls between two pixels, so the frame is a pixel short of it on a side,
    where the still map under it stayed in view (half a hospital's dot stood on the lower edge of every stop): the last row and column of the
    frame are drawn on to the edge."""
    out = sheet.convert("RGB").copy()
    x1, y1 = at[0] + pic.width, at[1] + pic.height
    right, low = max(0, math.ceil(rect[2]) - x1), max(0, math.ceil(rect[3]) - y1)
    left, top = max(0, at[0] - math.floor(rect[0])), max(0, at[1] - math.floor(rect[1]))
    pic = pic.convert("RGB")
    if left or top or right or low:
        w, h = pic.size
        out.paste(pic.resize((w + left + right, h + top + low), box=(0, 0, w, h), resample=0), (at[0] - left, at[1] - top))
    out.paste(pic, at)
    return out


def callout_pins(plan) -> list[dict]:
    """5.15.0 (R10): the print map's callouts as pins the camera carries: [{x, y (map CRS), figure, text}]; one that cannot be found is left out."""
    import map_extras as mex
    co = ((plan.spec.get("elements") or {}).get("callouts") or {})
    if co.get("on") is False:
        return []
    out = []
    for it in co.get("items") or []:
        if not isinstance(it, dict):
            continue
        try:
            xy = mex.callout_xy(plan, it)
        except Exception:  # noqa: BLE001 - a callout the plan cannot place is not carried
            xy = None
        if xy is not None:
            out.append({"x": xy[0], "y": xy[1], "figure": str(it.get("figure") or ""), "text": str(it.get("text") or "")})
    return out


def pin_alpha(seg: dict, t: float) -> float:
    """A pin is shown while the camera rests at a stop, fading in and out over 0.3 s."""
    if seg.get("kind") != "hold":
        return 0.0
    return max(0.0, min(1.0, (t - seg["t0"]) / 0.3, (seg["t1"] - t) / 0.3))


def pin_px(pin: dict, win: tuple, mrect: list, mwh: tuple) -> tuple[float, float] | None:
    """The pin's position in video pixels for this window, or None outside it."""
    if not (win[0] <= pin["x"] <= win[2] and win[1] <= pin["y"] <= win[3]):
        return None
    mw, mh = mwh
    return (mrect[0] + (pin["x"] - win[0]) / (win[2] - win[0]) * mw, mrect[1] + (win[3] - pin["y"]) / (win[3] - win[1]) * mh)


def _pins(frame, pins: list[dict], win: tuple, seg: dict, t: float, mrect: list, mwh: tuple, tk: dict, font, font_r) -> None:
    """The callouts on this frame: a dot at the anchor and a chip with the figure and the words, beside it, while the camera holds."""
    from PIL import Image
    a = pin_alpha(seg, t)
    if a <= 0:
        return
    s = frame.size[0] / 1920
    layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    d = video_text.pen(layer)
    fb, fr = font(int(26 * s)), font_r(int(20 * s))
    for p in pins:
        xy = pin_px(p, win, mrect, mwh)
        if xy is None:
            continue
        x, y = xy
        r = 6 * s
        d.ellipse([x - r - 2 * s, y - r - 2 * s, x + r + 2 * s, y + r + 2 * s], fill=_hex(tk["background"], int(255 * a)))
        d.ellipse([x - r, y - r, x + r, y + r], fill=_hex(tk["label"], int(255 * a)))
        maxw = (mrect[2] - mrect[0]) * 0.3
        lines, cur = [], ""
        for wd in _tm.words(p["text"]):                     # the words in two lines at most, the chip a third of the map wide at most
            nxt = (cur + " " + wd).strip()
            if d.textlength(nxt, font=fr) > maxw and cur:
                lines.append(cur)
                cur = wd
            else:
                cur = nxt
        if cur:
            lines.append(cur)
        if len(lines) > 2:
            lines = lines[:2]
            lines[1] = lines[1].rstrip(".,;:") + "..."
        w = max([d.textlength(p["figure"], font=fb)] + [d.textlength(x_, font=fr) for x_ in lines]) + 20 * s
        h = 38 * s + 26 * s * len(lines)
        x0 = min(max(x - w / 2, mrect[0] + 4 * s), mrect[2] - w - 4 * s)     # above the dot, clear of a name beside it
        y0 = y - h - 14 * s
        if y0 < mrect[1] + 4 * s:
            y0 = y + 14 * s
        d.line([x, y - r if y0 < y else y + r, x, y0 + h if y0 < y else y0], fill=_hex(tk["label"], int(200 * a)), width=max(1, int(2 * s)))
        d.rounded_rectangle([x0, y0, x0 + w, y0 + h], radius=5 * s, fill=_hex(tk["legend_bg"], int(230 * a)))
        d.text((x0 + 10 * s, y0 + 6 * s), p["figure"], font=fb, fill=_hex(tk["label"], int(255 * a)))
        for k, x_ in enumerate(lines):
            d.text((x0 + 10 * s, y0 + 36 * s + 26 * s * k), x_, font=fr, fill=_hex(tk["label"], int(255 * a)))
    frame.alpha_composite(layer)


def overlay_of(full, bare):
    """The furniture: the pixels where the full sheet differs from the bare one, kept with their own colour (C3)."""
    import numpy as np
    from PIL import Image, ImageFilter
    a = np.asarray(full.convert("RGB"), dtype=np.int16)
    b = np.asarray(bare.convert("RGB"), dtype=np.int16)
    diff = np.abs(a - b).max(axis=2)
    mask = Image.fromarray(np.where(diff > 6, 255, 0).astype("uint8")).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(0.6))
    out = full.convert("RGBA").copy()
    out.putalpha(mask)
    return out


def _font(weight: int, style=None, role: str = "body"):
    """A face at a weight as a function of the size. 5.24.0 (audit PAR-13): the style pack's face for the role (flythrough.face_ttf),
    Inter where the pack keeps the brand's typeface; the overlays loaded Inter whatever the pack."""
    from PIL import ImageFont
    import flythrough as fl
    path = str(fl.face_ttf(style, role, weight))
    return lambda size: ImageFont.truetype(path, int(size))


def _hex(c: str, a: int = 255) -> tuple:
    c = c.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a)


LOCATOR_ALL_IN_VIEW = 0.7    # 5.25.11: a camera box over this share of the locator is not drawn


LOCATOR_MIN_BOX_PX = 14     # 5.25.14: the camera's box on the locator is at least this wide and tall (at 1920 px)


def _locator_box(frame, inset: dict, win: tuple, crs: str, sx: float, sy: float, t: dict) -> None:
    """C3: the locator keeps its one extent; the camera's window is a box that moves over it."""
    if not inset.get("frame") or not inset.get("rect_mm"):
        return
    import layout as lo
    fr = inset["frame"]
    f = lo.Frame(lo.Rect(*fr["rect_mm"]), fr["scale"], fr["cx"], fr["cy"], lo.Rect(*fr["inner_mm"]))
    tr = gk.transformer(inset.get("main_crs") or crs, inset["crs"])
    xs, ys = tr.transform([win[0], win[2], win[2], win[0]], [win[1], win[1], win[3], win[3]])
    mx, my = f.to_mm(xs, ys)
    r = inset["rect_mm"]
    pts = []
    for x, y in zip(mx, my):
        x = min(max(float(x), 0.0), r[2] - r[0])
        y = min(max(float(y), 0.0), r[3] - r[1])
        pts.append((x, y))
    poly = [((r[0] + x) * sx, (r[1] + y) * sy) for x, y in pts]
    # 5.25.11 (run 18, item 52 issue 26): on a view of the whole place the camera's box was the locator's own frame, larger than the map it
    # names; when the window holds most of the locator, no box is drawn (the whole locator is in view)
    bx = [min(p_[0] for p_ in pts), min(p_[1] for p_ in pts), max(p_[0] for p_ in pts), max(p_[1] for p_ in pts)]
    if (bx[2] - bx[0]) * (bx[3] - bx[1]) >= LOCATOR_ALL_IN_VIEW * max(1e-9, (r[2] - r[0]) * (r[3] - r[1])):
        return
    d = video_text.pen(frame)
    xs_, ys_ = [p[0] for p in poly], [p[1] for p in poly]
    # 5.25.14 (run 21, item 61): a street-level view on a province's locator was a 3 px sliver the graders could not find; the box keeps
    # LOCATOR_MIN_BOX_PX a side round its centre
    m_ = LOCATOR_MIN_BOX_PX * frame.size[0] / 1920
    cx_, cy_ = (min(xs_) + max(xs_)) / 2, (min(ys_) + max(ys_)) / 2
    hw, hh = max((max(xs_) - min(xs_)) / 2, m_ / 2), max((max(ys_) - min(ys_)) / 2, m_ / 2)
    box = [cx_ - hw, cy_ - hh, cx_ + hw, cy_ + hh]
    d.rectangle(box, outline=_hex(t["status"]["danger"]), width=max(2, int(frame.size[0] / 640)))
    # 5.25.6 (run 13 item 37): the locator showed two boxes and nothing said which was which; the camera's box is named
    try:
        f_ = _font(500)(_note_px(frame.size[0]))
    except Exception:  # noqa: BLE001
        f_ = None
    if f_ is not None:
        tw, th = d.textlength("In view", font=f_), float(f_.size) * 1.2
        ix0, iy0, ix1, iy1 = r[0] * sx, r[1] * sy, r[2] * sx, r[3] * sy
        # 5.25.14 (run 21, item 61): the tag went right of the box whatever was there, and ran into the locator's own place name ("In view"
        # over "LUSAKA"); it takes the side, right, below, left or above, inside the locator, where the picture is plainest
        cands = [(box[2] + 4, box[1]), (box[0], box[3] + 3), (box[0] - 4 - tw, box[1]), (box[0], box[1] - 3 - th),
                 (box[2] + 4, box[3] - th), (box[2] - tw, box[3] + 3), (box[0] - 4 - tw, box[3] - th), (box[2] - tw, box[1] - 3 - th)]      # each side's other end
        inside = [(x, y) for x, y in cands if ix0 <= x and x + tw <= ix1 and iy0 <= y and y + th <= iy1] or \
                 [(min(max(x, ix0 + 3), ix1 - 3 - tw), min(max(y, iy0 + 3), iy1 - 3 - th)) for x, y in cands]          # never over the locator's own edge
        if tw + 6 > ix1 - ix0:
            return
        ink_ = sum(w_ * v_ for w_, v_ in zip((0.299, 0.587, 0.114), _hex(t["label"])[:3], strict=True))

        def _ink(xy):
            import numpy as np
            a = np.asarray(frame.crop((int(xy[0]), int(xy[1]), int(xy[0] + tw), int(xy[1] + th))).convert("L"), dtype=float)
            # letters are worse than lines: "In view" stood over "UNITED STATES", since the coast beside it was the stronger edge
            return (float(a.std()) + limits.get("letters_under_tag_weight") * float((abs(a - ink_) < limits.get("letter_tone_near")).mean())) if a.size else 1e9
        at = min(inside, key=_ink)
        d.text(at, "In view", font=f_, anchor="lt", fill=_hex(t["label"]),
               stroke_width=max(1, int(frame.size[0] / 960)), stroke_fill=_hex(t.get("label_halo") or t["background"]))


# 5.25.9 (run 17, item 51, issue bp): "stop" is the builder's word, not the viewer's. 5.25.12 (run 19, issues 56-21 / 57-42): "Faded" and
# "highlighted area" were unclear (nothing looked highlighted); the note names what the ground outside is, beside a swatch of it
def veil_words(grey: bool) -> str:
    """The note's words, for the look the veil has: without its colours over a light-to-dark scale, else faded toward the page."""
    return f"{'Grey' if grey else 'Paler'}: outside the area this view is about"


VEIL_REST_MIN = 0.08     # 5.25.12 (56-24): areas outside the stop must cover this share of the frame before it is faded at all


def _note_px(width: int) -> int:
    """The note's letter size in video pixels, readable in the smallest draft too."""
    return max(int(limits.get("video_note_min_px")), int(17 * width / 1920))


def veil_key_box(mrect: list, width: int, font, avoid: list | None = None, words: str = "") -> tuple:
    """The box (video pixels) the Faded note takes above the scale bar (5.25.11, run 18, issue 53-18: a caption sat on it).
    5.25.14 (run 21, item 63): moved right of any furniture box in `avoid` it would touch (the legend in the lower left hid its last
    class under the note)."""
    s, words = _note_px(width) / 17, words or veil_words(False)
    f = font(_note_px(width))
    try:
        w = f.getlength(words)
    except Exception:  # noqa: BLE001 - a font without metrics: a generous width
        w = 9.5 * 17 * s * len(words) / 1.9
    x0, base = mrect[0] + 26 * s, mrect[3] - 74 * s
    full = w + VEIL_SWATCH_PX * s

    def _hits(x_):
        box_ = (x_ - 6 * s, base - 22 * s, x_ + full + 6 * s, base + 6 * s)
        return [b for b in (avoid or []) if box_[0] < b[2] and b[0] < box_[2] and box_[1] < b[3] and b[1] < box_[3]]
    if _hits(x0):                                   # the lower right corner first, where the caption keeps off it; then past the furniture
        right = mrect[2] - 26 * s - full
        x0 = right if not _hits(right) else max(b[2] for b in _hits(x0)) + 16 * s
    return (x0 - 6 * s, base - 22 * s, x0 + w + VEIL_SWATCH_PX * s + 6 * s, base + 6 * s)


VEIL_SWATCH_PX = 30      # the swatch before the note, at 1920 px


def _veil_key(frame, mrect: list, t: dict, font, avoid: list | None = None, swatch: tuple | None = None, words: str = "") -> None:
    """The ground outside a stop said in words, above the scale bar, beside a swatch of it, so it is not read as data."""
    s, words = _note_px(frame.size[0]) / 17, words or veil_words(False)
    d = video_text.pen(frame)
    bx = veil_key_box(mrect, frame.size[0], font, avoid, words)
    x0, base = bx[0] + 6 * s, bx[3] - 6 * s
    try:                                               # the swatch: the land as the veil leaves it
        la, bg = _hex(t.get("land") or t["background"]), _hex(t["background"])
        la = la[:3] if isinstance(la, tuple) else la
        bg = bg[:3] if isinstance(bg, tuple) else bg
        sw = swatch or tuple(int(round(a + (b - a) * FOCUS_GREY_LIFT)) for a, b in zip(la, bg, strict=False))
        d.rectangle([x0, base - 15 * s, x0 + 22 * s, base - 1 * s], fill=sw, outline=_hex(t.get("legend_frame") or t["label"]), width=max(1, int(s)))
    except Exception:  # noqa: BLE001 - the words alone
        pass
    d.text((x0 + VEIL_SWATCH_PX * s, base), words, font=font(_note_px(frame.size[0])), fill=_hex(t["label"]), anchor="ls",
           stroke_width=max(1, int(round(2 * s))), stroke_fill=_hex(t.get("label_halo") or t["background"]))


def _frame_units(crs, win, fallback: str) -> str:
    """The distance units of the place under a frame's window (scalebar.units_auto), the print map's units when that cannot be read."""
    try:
        import scalebar as sb
        u = sb.units_auto(crs, tuple(win))[0]
        return u if u in ("mi", "km") else fallback
    except Exception:  # noqa: BLE001 - an unreadable window keeps the print map's units
        return fallback


def _thousands(v) -> str:
    """5.21.5 (run day 4 TODO, items 10 to 12): a chart value with thousands separators ("12,345", not "12345"); decimals kept below 1,000."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(f) >= 1000 or f.is_integer():
        return f"{f:,.0f}"
    return f"{f:,.3g}" if abs(f) < 1 else f"{f:,.1f}".rstrip("0").rstrip(".")


def _logo_px(first: dict, sx: float, sy: float) -> list | None:
    """The logo's box in video pixels, read from the full render's SVG (class gm-logo, in mm), or None."""
    import re
    try:
        txt = Path(first["svg"]).read_text(encoding="utf-8") if first.get("svg") else ""
    except OSError:
        return None
    m = re.search(r'<svg x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"[^>]*class="gm-logo"', txt)
    if not m:
        return None
    x, y, w, h = (float(v) for v in m.groups())
    return [x * sx, y * sy, (x + w) * sx, (y + h) * sy]


TOUR_BAR_FRAC = (0.06, 0.40)     # 5.25.6 (run 13 item 37.16): the share of the frame a kept bar may span before it takes a new length


def tour_bar_total(seg: dict, t: float, totals: dict) -> float | None:
    """5.25.6 (run 13 item 37.16; graders: the scale bar changes between stops): on a move the bar keeps the ground length of the stop it
    leaves for the first half and of the stop it reaches for the second, so it grows or shrinks with the zoom and its number changes once,
    not every few frames. `totals` maps a stop's index to its held bar's total. -> the total to keep, or None (a hold: its own)."""
    if not seg or seg.get("kind") == "hold":
        return None
    u = (t - seg["t0"]) / max(1e-9, seg["t1"] - seg["t0"])
    return totals.get(seg["a"] if u < 0.5 else seg["b"])


def scale_bar_model(win: tuple, crs: str, frame_mm: float, units: str, keep: float | None = None) -> dict | None:
    """5.24.0 (spec one-contract W6; audit PAR-13): a frame's scale bar is the print map's (scalebar.scale_info and bar_model): its length
    corrected for the projection's local scale at the window's centre, in miles, kilometres, nautical miles or metres, a round total of at
    most 28 percent of the frame, and no bar at all below 1:50M. The tour had a second bar of its own (a grid distance, miles or kilometres
    only, 18 percent of the frame). `frame_mm` is the map frame's width on the print-size sheet. -> scalebar's bar ({total, unit,
    length_mm, segments, ticks}), or None where print draws none."""
    import scalebar as sb
    try:
        info = sb.scale_info(crs, tuple(win), float(frame_mm), units=units if units in sb.PER_UNIT else "km")
    except Exception:  # noqa: BLE001 - a window the projection cannot measure has no bar
        return None
    bar = info.get("bar") or None
    if bar and keep and bar.get("total") and bar.get("length_mm"):
        gmpm = bar["total"] * sb.PER_UNIT.get(bar["unit"], 1.0) / bar["length_mm"]
        kept = sb.bar_model(gmpm, float(frame_mm), bar["unit"], total=keep)
        if TOUR_BAR_FRAC[0] * float(frame_mm) <= kept["length_mm"] <= TOUR_BAR_FRAC[1] * float(frame_mm):
            return kept
    return bar


def _scale_bar(frame, win: tuple, mrect: list, mw: int, units: str, t: dict, font, crs: str, after: list | None = None,
               frame_mm: float | None = None, keep: float | None = None, style: str = "alternating") -> None:
    """A scale bar for this frame's window, in the lower left of the map (drawn each frame, never twice): the print map's bar
    (scale_bar_model) in the print map's manner, filled and open segments with haloed labels and no box behind them."""
    import scalebar as sb
    bar = scale_bar_model(win, crs, frame_mm or 250.0, units, keep=keep)
    if not bar or not bar.get("ticks"):
        return
    k = mw / float(frame_mm or 250.0)                   # video pixels to one millimetre of the print-size frame
    px = bar["length_mm"] * k
    s = frame.size[0] / 1920
    x0, y1 = mrect[0] + 26 * s, mrect[3] - 26 * s
    if after and after[0] < x0 + px + 50 * s and after[2] > x0 - 6 * s and after[1] < y1 + 6 * s and after[3] > y1 - 40 * s:
        x0 = after[2] + 16 * s                 # 5.21.5 (run days 4 to 7 TODO): the bar hid the logo in the same corner; it starts after it
    d = video_text.pen(frame)
    ink = _hex(t["label"])
    paper = _hex(t["background"])
    halo = _hex(t.get("label_halo") or t["background"])
    hh = max(4, int(7 * s))
    if style in ("line", "ticks"):                  # 5.25.14: the print map's ticked line (map_render.draw_scale_bar)
        lw = max(1, int(round(1.5 * s)))
        d.line([x0, y1, x0 + px, y1], fill=ink, width=lw)
        stops = [0.0, bar["length_mm"]] if style == "line" else sorted({0.0, bar["length_mm"], *[sg["start_mm"] for sg in bar["segments"]],
                                                                         *[sg["end_mm"] for sg in bar["segments"]]})
        for st in stops:
            tall = st in (0.0, bar["length_mm"])
            d.line([x0 + st * k, y1, x0 + st * k, y1 - (hh if tall else hh * 0.6)], fill=ink, width=lw)
    else:
        for i, sg in enumerate(bar["segments"]):
            d.rectangle([x0 + sg["start_mm"] * k, y1 - hh, x0 + sg["end_mm"] * k, y1], fill=ink if i % 2 == 0 else paper, outline=ink,
                        width=max(1, int(1.5 * s)))
    f = font(max(BAR_TEXT_MIN_PX, int(17 * s)))
    for tk in sb.thin_ticks(bar["ticks"], lambda lab: d.textlength(str(lab), font=f) / k, halo_mm=sb.LABEL_HALO_MM):
        d.text((x0 + tk["at_mm"] * k, y1 - hh - 4 * s), str(tk["label"]), font=f, fill=ink, anchor="ms", stroke_width=max(1, int(round(2 * s))),
               stroke_fill=halo)


BAR_TEXT_MIN_PX = limits.get("video_bar_text_min_px")         # the scale bar's figures at the draft's half size
CAPTION_PLACES = ("bottom", "top", "bottom-left", "bottom-right", "top-left", "top-right")
NARROW = "~"
FOCUS_VEIL = 0.38            # 5.23.3 (run day 9, item 27): how far the land outside a stop's own box recedes while the camera rests on it


def focus_veil_alpha(views: list, own: list, disp: list, seg: dict, t: float) -> float:
    """What lies outside a stop recedes under a veil of the page colour while the camera rests there, on a view that says what it is about
    (`about: {region: [Utah]}`) or asks for it (`focus: true`). 5.29.0 (issue 67-27): it also came by itself where the video's shape widened a
    stop's box by a third, so three stops of a tour greyed their neighbours and two did not. -> the veil's strength now (0 to FOCUS_VEIL)."""
    if seg.get("kind") != "hold":
        return 0.0
    v = views[seg["a"]] if seg["a"] < len(views) else {}
    if v.get("focus") is False or not (v.get("focus") is True or v.get("about")):
        return 0.0
    return FOCUS_VEIL                                 # whole for the hold, so its frames stay one picture (held frames are reused)


FOCUS_SHAPES_MAX = 20000     # 5.25.11 (run 18, issues 52-23, 53-16): the areas a stop's veil follows, at most this many
FOCUS_GREY_LIFT = 0.45       # ...and the faded areas greyed and lifted this far toward the page colour (dark grey pulled the eye)
OPENING_GROW = 0.1           # ...counting the areas whose inner point lies within the stop's box grown by this share a side
FOCUS_EDGE_PX = 2.0          # ...with the highlighted areas' outline this wide at 1920 px
FOCUS_EDGE_MIN_PX = 16.0     # ...on areas at least this many px across at 1920 px (a smaller one would be all outline)


CANVAS_IDS = {"MAP-CART-009"}   # 5.25.11 (53-15): framing findings of a render the camera crops from, not of a frame anyone sees
STOP_ONE_AREA = 0.35            # 5.25.12: one area over this share of a stop's frame is warned
STOP_FILL_MIN = 0.6             # a stop's subject should fill this share of its window...
STOP_FILL_SHAPE = 0.85          # ...or, where the subject's own shape caps it, this share of the most it could fill


def stop_fill_findings(plan, crs, windows: list, views: list, owns: list | None = None, aspect: float | None = None) -> list[dict]:
    """5.25.11 (run 18, item 53 issue 15): how much of each stop's own window (display units, the video's shape) the map's data fills.
    A stop whose data is wider or taller than the frame's shape can fill at most the shapes' ratio of it, less what the window was zoomed
    out to keep the stop's box off the furniture and the caption (`owns`, the stops' own boxes); it is warned only when it is looser than
    that (MAP-CART-009, WARN), and an INFO says when the shape and the furniture keep it below STOP_FILL_MIN."""
    import numpy as np
    import shapely
    from shapely.geometry import box as _box
    shapes = focus_shapes(plan, crs)
    if not shapes:
        return []
    arr = shapely.bounds(np.asarray(shapes, dtype=object))
    seen = drawn_bounds(plan, crs)                     # every layer a viewer sees fills the frame, not the areas alone: the lines, the boroughs
    seen = arr if seen is None else np.vstack([arr, seen])
    out: list[dict] = []
    for j, (w, v) in enumerate(zip(windows, views)):
        if not v.get("stop", True):
            continue
        z2 = 1.0                                       # the window's area over the stop's own box fitted to the frame's shape
        if owns is not None and aspect:
            fb = fit_aspect(owns[j], aspect)
            z2 = max(1.0, ((w[2] - w[0]) * (w[3] - w[1])) / max(1e-12, (fb[2] - fb[0]) * (fb[3] - fb[1])))
        wb = _box(*w)
        sel = seen[(seen[:, 2] > w[0]) & (seen[:, 0] < w[2]) & (seen[:, 3] > w[1]) & (seen[:, 1] < w[3])]
        if not len(sel):
            continue
        d = _box(sel[:, 0].min(), sel[:, 1].min(), sel[:, 2].max(), sel[:, 3].max()).intersection(wb)
        fill = d.area / max(1e-12, wb.area)
        # 5.25.12 (run 19, issue 56-26): the Scottsdale stop was centred on one large tract of the top class, which set the view's colour
        # against its caption; a stop where one area takes much of the frame says so
        try:
            hit = [g for g, b_ in zip(shapes, arr) if b_[2] > w[0] and b_[0] < w[2] and b_[3] > w[1] and b_[1] < w[3]]
            if len(hit) > 3:
                big = max(g.intersection(wb).area for g in hit) / max(1e-12, wb.area)
                if big >= STOP_ONE_AREA:
                    out.append(finding("MAP-CART-009", "WARN", f"stop '{v.get('id')}': one area takes {big:.0%} of its frame and sets the colour the "
                                                               "viewer reads there; frame the stop on the places its caption names (bbox)", round(big, 3)))
        except Exception:  # noqa: BLE001
            pass
        fa = (w[2] - w[0]) / max(1e-12, w[3] - w[1])
        x0, y0, x1, y1 = d.bounds
        da = (x1 - x0) / max(1e-12, y1 - y0)
        cap = min(da / fa, fa / da) / z2               # the most a box of the data's shape fills of the frame's, once clear of the furniture
        if fill >= STOP_FILL_MIN:
            continue
        if fill >= STOP_FILL_SHAPE * cap:
            room = " and the room the title, key and caption take" if z2 > 1.01 else ""
            out.append(finding("MAP-CART-009", "INFO", f"stop '{v.get('id')}': the data fills {fill:.0%} of its frame, as much as its shape{room} "
                                                       f"allow (it is {da:.2f} times as wide as it is tall and the frame {fa:.2f})", round(fill, 3)))
        elif tour_window.one_height(v, views):         # the person set the scale, to compare the stops
            out.append(finding("MAP-CART-009", "INFO", f"stop '{v.get('id')}': the data fills {fill:.0%} of its frame, at the height its tour's stops share", round(fill, 3)))
        else:
            out.append(finding("MAP-CART-009", "WARN", f"stop '{v.get('id')}': the data fills only {fill:.0%} of its frame (its shape allows "
                                                       f"{cap:.0%}); give the stop a tighter bbox", round(fill, 3)))
    return out


def about_opening(plan, crs, about: dict, vid: str):
    """The areas a view says it is about (`about: {region_name: Midtjylland}`), as one shape. The stop's box alone
    also kept the neighbours' areas inside it at full colour, so the picture was not the region the caption named."""
    import shapely
    held: list = []
    columns: set = set()
    for l in getattr(plan, "layers", []) or []:
        g = getattr(l, "gdf", None)
        if getattr(l, "kind", None) != "polygon" or getattr(l, "context_kind", None) or g is None or not len(g):
            continue
        columns |= {str(c) for c in g.columns} - {"geometry"}
        if not all(k in g.columns for k in about):
            continue
        rows = g[[all(str(r[k]) in vals for k, vals in about.items()) for _, r in g[list(about)].iterrows()]]
        if len(rows):
            held += [x for x in gk.project(rows, crs).geometry if x is not None and not x.is_empty]
    if not held:
        said = ", ".join(f"{k}: {' or '.join(v)}" for k, v in about.items())
        gone = [k for k in about if k not in columns]
        raise ViewsError(f"view '{vid}' is about {said}, and no area of the map " + (f"has a column {', '.join(gone)} (it has {', '.join(sorted(columns)[:12])})"
                                                                                     if gone else "holds that value"))
    return shapely.union_all(held)


def drawn_bounds(plan, crs):
    """The boxes of every feature of the map's own vector layers, in the display CRS; None when there are none."""
    import numpy as np
    out = []
    for l in getattr(plan, "layers", []) or []:
        g = getattr(l, "gdf", None)
        if g is None or not len(g) or getattr(l, "context_kind", None) or getattr(l, "role", None) == "context" or (getattr(l, "spec", None) or {}).get("visible") is False:
            continue
        b = (gk.project(g, crs) if g.crs is not None and str(g.crs) != str(crs) else g).geometry.bounds.to_numpy()
        out.append(b[np.isfinite(b).all(axis=1)])
    return np.vstack(out) if out else None


def focus_shapes(plan, crs) -> list:
    """5.25.11 (run 18, item 52 issue 23, item 53 issue 16): the areas of the map's primary polygon layers, in the display CRS, that a stop's
    veil opens on: the départements or buildings of the stop, never a rectangle across its neighbours. [] when there are none or too many."""
    out: list = []
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "kind", None) != "polygon" or getattr(l, "emphasis", "primary") != "primary" or getattr(l, "context_kind", None):
            continue
        if getattr(l, "role", None) in ("context", "hillshade", "raster") or (getattr(l, "spec", None) or {}).get("visible") is False:
            continue
        g = getattr(l, "gdf", None)
        if g is None or not len(g):
            continue
        try:
            gg = gk.project(g, crs) if g.crs is not None and str(g.crs) != str(crs) else g
        except Exception:  # noqa: BLE001
            continue
        out += [x for x in gg.geometry if x is not None and not x.is_empty]
        if len(out) > FOCUS_SHAPES_MAX:
            return []
    return out


def stop_opening(shapes: list, own: tuple):
    """The areas of the stop: those whose inner point lies in its own box, as one shape (display units); None when none do."""
    import shapely
    from shapely.geometry import box as _box
    if not shapes:
        return None
    # the box grown by a tenth: a view of France drawn to the brief's box (Corsica just past its east edge) left Corsica faded grey
    gx, gy = (own[2] - own[0]) * OPENING_GROW, (own[3] - own[1]) * OPENING_GROW
    b = _box(own[0] - gx, own[1] - gy, own[2] + gx, own[3] + gy)
    inside = [g for g in shapes if g.intersects(b) and b.contains(g.representative_point())]
    return shapely.union_all(inside) if inside else None


def veil_needed(shapes: list, opening, win: tuple, told: bool = False) -> bool:
    """Whether any of the areas outside the stop's own lies in the window: on a view of the whole country every area is the stop's, so
    nothing is faded and the frame says nothing about fading (the note stayed on full-country views)."""
    from shapely.geometry import box as _box
    if opening is None or not shapes:
        return True
    w = _box(*win)
    rest = [g for g in shapes if g.intersects(w) and not opening.contains(g.representative_point())]
    if not rest or told:                               # a view that says what it is about fades whatever else is in it
        return bool(rest)
    # 5.25.12 (run 19, issue 56-24): an overview of the whole county faded a few slivers of neighbouring tracts at its edge and said so on
    # frames where nothing was highlighted; a frame whose outside areas cover little of it is drawn as it is
    try:
        import shapely
        return shapely.union_all([g.intersection(w) for g in rest]).area >= VEIL_REST_MIN * w.area
    except Exception:  # noqa: BLE001
        return True


def _veil_sample(faded, mask, bg: tuple, out: dict | None) -> None:
    """5.25.14 (run 21, item 61): the colour the veil leaves the map in (the median of the faded pixels that are not the page), for the
    note's swatch: a white swatch keyed grey hexagons."""
    if out is None:
        return
    try:
        import numpy as np
        a = np.asarray(faded.convert("RGB"), dtype=np.int16)
        mk = np.asarray(mask, dtype=np.uint8)
        m = mk >= max(1, int(mk.max() * 0.8))        # the veil's own strength (alpha x 255 while it fades in), not full opacity
        far = np.abs(a - np.array(bg[:3], dtype=np.int16)).sum(axis=2) > 24
        sel = a[m & far]
        if len(sel) >= 50:
            out["rgb"] = tuple(int(v) for v in np.median(sel[:: max(1, len(sel) // 20000)], axis=0))
    except Exception:  # noqa: BLE001 - the swatch then shows the faded land, as before
        pass


def _focus_veil(pic, own: tuple, win: tuple, t: dict, alpha: float, grey: bool = False, opening=None, sample: dict | None = None):
    """The page colour at `alpha` over the map picture outside the stop's own box (display units -> picture pixels), its edge softened.
    5.24.3 (run day 12, i035.84): `grey` turns the land outside grey at its own lightness instead (a sequential map's light means less).
    5.25.11 (run 18, issues 52-23, 53-16, 52-28): with `opening` (the stop's areas, stop_opening) the veil follows those areas, not a box that
    tinted half of each neighbour, their outline is drawn, and the grey is lifted toward the page colour so faded dark areas stop pulling
    the eye."""
    from PIL import Image, ImageFilter
    w, h = pic.size
    sx, sy = w / max(1e-12, win[2] - win[0]), h / max(1e-12, win[3] - win[1])
    if opening is not None and not opening.is_empty:
        import shapely

        def px(ring):
            return [((x - win[0]) * sx, (win[3] - y) * sy) for x, y in ring.coords]
        mask = Image.new("L", (w, h), int(255 * alpha))
        dm = video_text.pen(mask)
        polys = [p for p in shapely.get_parts(opening) if p.geom_type == "Polygon"]
        blur = max(1.0, w / 960)
        # 5.25.11 (run 18, item 53 tour): the opening is grown by the blur before it is softened; a footprint 2 or 3 px across lost its
        # fill to the soft edge and showed page-white inside its outline, a swatch the key does not have
        grow = max(1, int(round(2 * blur)))
        for p in polys:
            dm.polygon(px(p.exterior), fill=0, outline=0, width=grow)
            for hole in p.interiors:
                dm.polygon(px(hole), fill=int(255 * alpha))
        mask = mask.filter(ImageFilter.GaussianBlur(blur))
        base = pic.convert("RGB")
        bg = Image.new("RGB", (w, h), (_hex(t["background"])[:3] if t.get("background") else (255, 255, 255)))
        if grey:
            faded = Image.blend(base.convert("L").convert("RGB"), bg, FOCUS_GREY_LIFT)
            out = Image.composite(faded, base, mask.point(lambda v: min(255, int(v / max(alpha, 1e-6)))))
            _veil_sample(faded, mask, bg.getpixel((0, 0)), sample)
        else:
            out = Image.composite(bg, base, mask)
        d = video_text.pen(out)
        ink = _hex(t["label"])[:3]
        lw = max(1, int(round(FOCUS_EDGE_PX * w / 1920)))
        for p in polys:
            x0, y0, x1, y1 = p.bounds
            if min((x1 - x0) * sx, (y1 - y0) * sy) < FOCUS_EDGE_MIN_PX * w / 1920:
                continue                              # a shape this small would be all edge: its fill says it is in the stop
            d.line(px(p.exterior), fill=ink, width=lw, joint="curve")
        return out
    box = [(own[0] - win[0]) * sx, (win[3] - own[3]) * sy, (own[2] - win[0]) * sx, (win[3] - own[1]) * sy]
    mask = Image.new("L", (w, h), int(255 * alpha))
    video_text.pen(mask).rectangle(box, fill=0)
    # 5.25.2 (run 15, item 44.24): a wide feather, so the veil reads as a vignette round the stop; its edge at a 7 px blur read to graders as a
    # rectangular data seam in the relief ("a square patch in the shaded relief")
    r = max(2, w // 24)
    # 5.25.6 (run 14 item 38): a rectangle read as a soft-edged box laid on the map; the opening is an ellipse round the stop's box, so it
    # reads as a spotlight on the place
    cx_, cy_ = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    ex, ey = (box[2] - box[0]) / 2 * 1.3, (box[3] - box[1]) / 2 * 1.3
    mask = Image.new("L", (w, h), int(255 * alpha))
    video_text.pen(mask).ellipse([cx_ - ex, cy_ - ey, cx_ + ex, cy_ + ey], fill=0)
    mask = mask.filter(ImageFilter.GaussianBlur(r * 1.5))
    video_text.pen(mask).rectangle(box, fill=0)        # the stop's own box is untouched; the feather runs across the oval's rim
    veil = Image.new("RGB", (w, h), (_hex(t["background"])[:3] if t.get("background") else (255, 255, 255)))
    if grey:
        base = pic.convert("RGB")
        faded = Image.blend(base.convert("L").convert("RGB"), veil, FOCUS_GREY_LIFT)
        _veil_sample(faded, mask, veil.getpixel((0, 0)), sample)
        return Image.composite(faded, base, mask.point(lambda v: min(255, int(v / max(alpha, 1e-6)))))
    return Image.composite(veil, pic.convert("RGB"), mask)


def _mid_map(b: tuple, mrect: list) -> bool:
    """5.23.3 (run day 9, item 27; graders LAYOUT-1): a caption box whose middle lies in the middle two fifths of the map's height sits over
    the subject; a bottom caption pushed up above a tall legend ended there."""
    mh = mrect[3] - mrect[1]
    cy = (b[1] + b[3]) / 2
    return mrect[1] + 0.3 * mh < cy < mrect[3] - 0.3 * mh


def caption_layout(size: tuple, line: str, mrect: list, font, avoid=(), where: str = "bottom") -> dict:
    """The caption's lines and box (video pixels) for a place on the map: bottom (centred, above any element it would touch, 5.15.0), top
    (centred, below any element), bottom-left or bottom-right (5.22.0); with NARROW behind it, in shorter lines against that side of the map.
    -> {box, lines, cx, lh, size, s}."""
    from PIL import Image
    s = size[0] / 1920
    f = font(int(30 * s))
    d = video_text.pen(Image.new("L", (4, 4)))
    where, narrow = where.removesuffix(NARROW), where.endswith(NARROW)
    maxw = (mrect[2] - mrect[0]) * (limits.get("caption_narrow_share") if narrow else 0.62)
    words = _tm.words(str(line))

    def wrap(width):
        out, cur = [], ""
        for w in words:
            nxt = (cur + " " + w).strip()
            if d.textlength(nxt, font=f) > width and cur:
                out.append(cur)
                cur = w
            else:
                cur = nxt
        out.append(cur)
        return out
    lines = wrap(maxw)
    if len(lines) > 1:
        # 5.25.12 (run 19, issue 57-48): a greedy wrap left one word alone on the last line ('zero', '°C'); the lines are balanced to the
        # same count at an even width
        even = d.textlength(" ".join(words), font=f) / len(lines) * CAPTION_BALANCE
        longest = max(d.textlength(w, font=f) for w in words)
        # 5.25.14 (run 21, item 63): when the even width wraps into one line more, it widens step by step up to the greedy width, so the
        # last line is not one word ("city") left alone
        wd = max(even, longest)
        while wd < maxw:
            trial = wrap(wd)
            if len(trial) == len(lines):
                lines = trial
                break
            wd += 8 * s
    lh = 40 * s
    bw = max(d.textlength(x, font=f) for x in lines) + 36 * s
    bh = lh * len(lines) + 22 * s
    cx = (mrect[0] + mrect[2]) / 2
    if where in ("bottom-left", "top-left"):
        cx = mrect[0] + (mrect[2] - mrect[0]) * 0.27
    elif where in ("bottom-right", "top-right"):
        cx = mrect[0] + (mrect[2] - mrect[0]) * 0.73
    if narrow:
        cx = mrect[0] if where.endswith("left") else mrect[2]
    cx = min(max(cx, mrect[0] + bw / 2 + 12 * s), mrect[2] - bw / 2 - 12 * s)
    if where.startswith("top"):
        y0 = mrect[1] + 24 * s
        for r in sorted(avoid or (), key=lambda r: r[3]):       # below any element the box would touch
            if r[0] < cx + bw / 2 + 8 * s and cx - bw / 2 - 8 * s < r[2] and r[1] < y0 + bh + 4 * s and y0 - 4 * s < r[3]:
                y0 = max(y0, r[3] + 12 * s)
        y1 = y0 + bh
    else:
        y1 = mrect[3] - 70 * s
        for r in sorted(avoid or (), key=lambda r: -r[1]):        # 5.15.0 (R10): above any element the box would touch (the locator)
            if r[0] < cx + bw / 2 + 8 * s and cx - bw / 2 - 8 * s < r[2] and r[1] < y1 + 4 * s and y1 - bh - 4 * s < r[3]:
                y1 = min(y1, r[1] - 12 * s)
    return {"box": (cx - bw / 2, y1 - bh, cx + bw / 2, y1), "lines": lines, "cx": cx, "lh": lh, "font": f, "s": s}


CAPTION_BALANCE = 1.08       # 5.25.12: a wrapped caption's lines are aimed at this share over an even split of its width
CAPTION_STAY = 2             # 5.25.11 (run 17, item 51 issue bq): names more a caption may cover to keep the last caption's place
CAPTION_STAY_GROUND = limits.get("caption_stay_ground_max")
SUBJECT_HIT = 5              # 5.24.3 (run day 12, i034.28): a caption over one of the message's own marks counts as covering this many names
GROUND_HIT = int(limits.get("caption_on_subject_cost"))   # 5.29.0: a caption that lies wholly on the ground the map is about counts as covering this many names
SUBJECT_R_PX = 14            # the half-size (video pixels at 1920 wide) of the box a subject mark keeps clear of a caption


def locator_names(svg_text: str) -> set:
    """5.25.11 (run 18, item 53 tour): the names the locator inset shows (casefolded). The inset stays on every frame, so a caption that says
    "Singapore" while the locator reads SINGAPORE names a place the reader sees."""
    try:
        from lxml import etree
        root = etree.fromstring(svg_text.encode("utf-8"))
    except Exception:  # noqa: BLE001 - no locator read: no names from it
        return set()
    out = set()
    for g in root.iter("{http://www.w3.org/2000/svg}g", "g"):
        if "gm-inset" in (g.get("class") or "").split():
            for el in g.iter("{http://www.w3.org/2000/svg}text", "text"):
                t = " ".join("".join(el.itertext()).split())
                if t:
                    out.add(t.casefold())
    return out


def caption_names_unseen(caps: list[dict], always: set | None = None) -> list[dict]:
    """5.24.3 (run day 12, i034.30): a caption that names a place the map has a name for, while that name never shows on any frame under it
    (MAP-STORY-032, WARN). Each caption carries `said` (the names it says) and `_shown` (the names drawn while it was on); `_shown` is dropped.
    `always` (casefolded): names the furniture shows on every frame (the locator's, 5.25.11)."""
    out = []
    always = always or set()
    for c in caps:
        # 5.25.14 (run 21, item 61): a name is drawn once a frame in one case (Kanyama, not KANYAMA as well), so it is matched in any case
        shown = {str(x).casefold() for x in c.get("_shown") or set()}
        miss = list({str(x).casefold(): x for x in c.get("said") or [] if str(x).casefold() not in shown and str(x).casefold() not in always}.values())
        c.pop("_shown", None)
        if miss:
            out.append(finding("MAP-STORY-032", "WARN", f"the caption \"{c['line'][:60]}\" names {', '.join(miss)}, but the map never shows that name "
                                                       "while it is on (the caption or the furniture covers it, or it is outside the stop): "
                                                       "move the stop or the caption, or say what the map shows", c.get("view")))
    return out


def said_names(line: str, texts) -> list[str]:
    """5.24.3 (run day 12, i034.30): the map's names a caption says (whole words, any case): Fira, Thirasia."""
    line = str(line or "")
    said = sorted({str(t) for t in texts if t and len(t) > 2 and _says(line, str(t))}, key=len, reverse=True)
    out, rest = [], line
    for t in said:                                         # the longest first: "Red Mesa" and "Lake Havasu City" say neither Mesa nor Lake
        if _says(rest, t):
            out.append(t)
            rest = re.sub(r"(?<!\w)" + re.escape(t) + r"(?!\w)", "\u2026", rest, flags=re.IGNORECASE)
    return sorted(out)


def _says(line: str, name: str) -> bool:
    """Whether a line says this name, and not a longer one that holds it: "the Colorado River" is not Colorado, and "Cuajimalpa de Morelos"
    not Morelos (5.29.0, first pass 28-62 and 2-38)."""
    import re
    from display import names as dn
    for m in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", line, re.IGNORECASE):
        after = re.match(r"\s+([^\W\d_][\w'\u2019-]*)", line[m.end():])
        before = re.search(r"([^\W\d_][\w'\u2019-]*)\s+(?:de|del|de la|do|da|du|of)\s+$", line[:m.start()])
        kind = after and after.group(1)[:1].isupper() and dn.key(after.group(1)) in dn.KIND_WORDS
        if not kind and not (before and before.group(1)[:1].isupper() and dn.key(before.group(1)) not in dn.KIND_WORDS | dn.SHARE_WORDS):
            return True
    return False


def subject_points(plan, crs: str) -> list[tuple]:
    """5.24.3 (run day 12, i034.28 and i036.57): the message's own marks a caption keeps clear of: the points of the primary point layers
    (a lighthouse, the capitals), in the display CRS, at most 400."""
    out: list = []
    for l in getattr(plan, "layers", []) or []:
        if getattr(l, "kind", None) != "point" or getattr(l, "emphasis", "primary") != "primary" or getattr(l, "context_kind", None):
            continue
        g = getattr(l, "gdf", None)
        if g is None or len(g) == 0 or len(g) > 400:
            continue
        try:
            gg = gk.project(g, crs) if g.crs is not None and str(g.crs) != str(crs) else g
            out += [(float(p.x), float(p.y)) for p in gg.geometry.representative_point() if p is not None and not p.is_empty]
        except Exception:  # noqa: BLE001 - a layer that cannot be projected is left out of the caption's check
            continue
    return out[:400]


def subject_boxes(points: list, win: tuple, mrect: list, s: float = 1.0) -> list[tuple]:
    """The subject marks inside `win` (display units) as small boxes in video pixels."""
    mw, mh = mrect[2] - mrect[0], mrect[3] - mrect[1]
    r = SUBJECT_R_PX * s
    out = []
    for x, y in points:
        if win[0] <= x <= win[2] and win[1] <= y <= win[3]:
            fx = mrect[0] + (x - win[0]) / (win[2] - win[0]) * mw
            fy = mrect[1] + (win[3] - y) / (win[3] - win[1]) * mh
            out.append((fx - r, fy - r, fx + r, fy + r))
    return out


def hold_source(recs: list[dict], stop_rec: dict, seg: dict, win: tuple) -> list[tuple[int, float]]:
    """5.24.3 (run day 12, i034.29): a hold is drawn from its stop's render alone when that render holds the whole window; a closing stop
    whose window ran past its oversize render showed the render's lighter edge against the sea outside it, so such a hold is drawn from the
    renders that hold it (sources_for)."""
    if seg.get("kind") == "hold" and seg.get("a") in stop_rec and contains(recs[stop_rec[seg["a"]]]["visible"], win, tol=1e-6 * max(1.0, win[2] - win[0])):
        return [(stop_rec[seg["a"]], 1.0)]
    return sources_for(recs, win)


TOUR_BURST_S = limits.get("tour_burst_s")             # ...held over this many seconds: a move between two stops needs several times what a hold does, and with a short budget it smeared the last picture into the next
TOUR_KBPS_1080 = 2800        # 5.24.3: the tour's bit rate ceiling at 1920x1080 (about 21 MB a minute), scaled by the frame's pixels


def tour_kbps(w: int, h: int) -> int:
    return max(600, int(round(TOUR_KBPS_1080 * (w * h) / (1920 * 1080))))


def caption_place(line: str, size: tuple, mrect: list, font, avoid, name_boxes: list, on_furniture=None, subject: list | None = None,
                  stay: str | None = None, keep_off: list | None = None, ground=None) -> tuple[str, tuple, int]:
    """5.22.0 (run day 8, items 22 and 23): the place of CAPTION_PLACES where the caption covers the fewest of its view's names (video
    pixels), in that order on a tie, never one over the furniture or out of the map. -> (place, box, names it still covers).
    5.24.3 (run day 12, i034.28): a mark of the message's own (`subject`, subject_boxes) under the box counts SUBJECT_HIT names.
    5.25.11 (run 17, item 51 issue bq): `stay`, the place the tour's last caption took, is kept while it covers at most CAPTION_STAY names more
    than the best place (a caption that hops corner to corner from stop to stop is read as a new kind of note).
    5.29.0 (first pass 28-58, 67-31, 73-16): a box that lies on what the map is about (`ground`, display.over) counts up to GROUND_HIT names:
    the caption of a tour lay on the hospitals of Nogales with the Pacific empty."""
    best = None
    subject = subject or []
    keep_off = list(keep_off or [])                   # 5.25.11 (run 18, 53-18): boxes a caption never covers (the Faded note)
    seen: dict = {}
    on_it: dict = {}                                  # the share of each box that lies on what the map is about
    for where in (*CAPTION_PLACES, *(w + NARROW for w in CAPTION_PLACES if "-" in w)):
        if where.endswith(NARROW) and best is not None and best[2] < SUBJECT_HIT:
            break                                      # a long line over a mark it names: shorter lines in a corner clear it
        b = caption_layout(size, line, mrect, font, avoid, where)["box"]
        if b[1] < mrect[1] or b[3] > mrect[3] or _mid_map(b, mrect) or (where != "bottom" and on_furniture is not None and on_furniture(b)):
            continue
        if any(k[0] < b[2] and b[0] < k[2] and k[1] < b[3] and b[1] < k[3] for k in keep_off):
            continue
        hits = sum(1 for n in name_boxes if n[0] < b[2] and b[0] < n[2] and n[1] < b[3] and b[1] < n[3])
        hits += SUBJECT_HIT * sum(1 for n in subject if n[0] < b[2] and b[0] < n[2] and n[1] < b[3] and b[1] < n[3])
        hits += round(GROUND_HIT * (lies := over.under(ground, b)))
        seen[where], on_it[where] = (where, b, hits), lies
        if best is None or (hits, round(lies, 2)) < (best[2], round(on_it[best[0]], 2)):
            best = (where, b, hits)
        if hits == 0 and lies <= CAPTION_STAY_GROUND and (stay is None or where == stay):
            break
    if best is not None and stay in seen and seen[stay][2] <= best[2] + CAPTION_STAY and on_it[stay] <= on_it[best[0]] + CAPTION_STAY_GROUND:
        best = seen[stay]
    if best is None:                                  # every place is off the map or over its middle: the one nearest an edge
        cands = []
        for where in CAPTION_PLACES:
            b = caption_layout(size, line, mrect, font, avoid, where)["box"]
            if b[1] >= mrect[1] and b[3] <= mrect[3]:
                cands.append((min(b[1] - mrect[1], mrect[3] - b[3]), where, b))
        if cands:
            _d, where, b = min(cands, key=lambda c: c[0])
        else:
            where, b = "bottom", caption_layout(size, line, mrect, font, avoid, "bottom")["box"]
        best = (where, b, sum(1 for n in name_boxes if n[0] < b[2] and b[0] < n[2] and n[1] < b[3] and b[1] < n[3]))
    return best


def _caption(frame, line: str, mrect: list, t: dict, font, fade: float, avoid=(), where: str = "bottom") -> None:
    from PIL import Image
    lay = caption_layout(frame.size, line, mrect, font, avoid, where)
    s, f, lh = lay["s"], lay["font"], lay["lh"]
    x0, y0, x1, y1 = lay["box"]
    layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    d = video_text.pen(layer)
    a = int(235 * max(0.0, min(1.0, fade)))
    d.rounded_rectangle([x0, y0, x1, y1], radius=6 * s, fill=_hex(t["legend_bg"], a))
    for i, x in enumerate(lay["lines"]):
        d.text((lay["cx"], y0 + 11 * s + lh * i), x, font=f, fill=_hex(t["label"], int(255 * max(0.0, min(1.0, fade)))), anchor="ma")
    frame.alpha_composite(layer)


class _ValueFormat:
    """A tour chart's value as the chart panel prints it: the views file's own format ("{v:.0f}%"), else with thousands separators."""

    def __init__(self, fmt: str | None):
        self.fmt = fmt

    def format(self, v) -> str:
        return self.fmt.format(v=v) if self.fmt else _thousands(v)


PANEL_PLACES = {"lower-left": "bottom-left", "lower-right": "bottom-right", "upper-left": "top-left", "upper-right": "top-right",
                "bottom-left": "bottom-left", "bottom-right": "bottom-right", "top-left": "top-left", "top-right": "top-right", "left": "left",
                "right": "right", "auto": "auto"}


def chart_panel(chart: dict) -> dict:
    """5.24.0 (spec one-contract W6; audit PAR-13): the tour's chart as the videos' one chart panel (heat_anim.load_chart, drawn by
    heat_anim.paint_chart as on a time-lapse and an events video): the row of the camera's view in the brand's emphasis colour, the panel
    placed inside the map frame and clear of the furniture. The tour drew a chart of its own (the lit row in the danger colour, one fixed
    place)."""
    import heat_anim as ha
    ch = ha.load_chart({"rows": [{"label": r["label"], "bar": float(r["value"])} for r in chart["rows"]], "title": chart.get("title") or "",
                        "position": PANEL_PLACES.get(str(chart.get("position") or "auto"), "auto")})
    ch["bar_format"] = _ValueFormat(chart.get("format"))
    return ch


def current_row(lit: dict) -> int:
    """The row the chart panel shows as current: the one the camera is at or nearer to in a move (lit_row), -1 when its view has no row."""
    if not lit:
        return -1
    i, k = max(lit.items(), key=lambda kv: kv[1])
    return int(i) if k >= 0.5 else -1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("spec")
    ap.add_argument("views")
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", default="slide", choices=tuple(SIZES))
    ap.add_argument("--fps", type=float, default=FPS)
    ap.add_argument("--brand")
    ap.add_argument("--draft", action="store_true", help="half size at 12.5 fps, to look at before the final")
    ap.add_argument("--quality", choices=("draft", "final"), help="5.25.7 (run 16, 46-15): as the flythrough takes it; draft is --draft, "
                    "final the full size (the default)")
    ap.add_argument("--stem")
    ap.add_argument("--keep-frames", action="store_true")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    if a.quality == "draft":
        a.draft = True
    try:
        rep = run(a.spec, a.views, a.out, size=a.size, fps=a.fps, brand=a.brand, draft=a.draft, stem=a.stem, keep_frames=a.keep_frames)
    except ViewsError as ex:
        print(f"views_anim: {ex}", file=sys.stderr)
        return ex.code
    # 5.24.0 (audit RM-19): a camera tour of a job's MapSpec is a build of that job, recorded once by the shared finish (deliver.finish
    # through job_link.record_deliverable) with its kind, its record and what was put back; a draft is never recorded
    made.say(rep, rep.get("_record"), digest=a.digest, drop=("captions",))
    return gc.EXIT_LINT if rep["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
