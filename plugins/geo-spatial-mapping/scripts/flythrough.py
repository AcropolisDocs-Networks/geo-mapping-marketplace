#!/usr/bin/env python3
"""flythrough: a video flown over a 3D web page (1.6.0, R4-FLY).

    map_export.py --flythrough PAGE.html --out DIR [--path LAYER | --chapters | --orbit] [--duration 32] [--fps 25]
                  [--size 1280x720 | 1920x1080 | 1080x1350] [--marker LAYER] [--hud on|off] [--quality draft|final] [--resume]

A flythrough always runs through map-run (the `flythrough` pipeline): its cost card shows the frame count and the estimate from a 10-frame
warm-up, the draft (640 x 360 at 12.5 fps, about 8 times faster) is offered first, and the final render runs after the person looks at the draft.

Camera (pure functions of the frame number, unit-tested):
  path      the line layer densified by distance; the camera behind the moving point on the path's smoothed tangent (a moving average over
            smooth_m, 400 m), at the page's pitch and a zoom that keeps the next lookahead_m in view; constant speed, or by a time_field
  chapters  eased flights between the story chapters' views, with a hold at each
  orbit     a bearing sweep around the centre
  slider    1.14.0: a time-lapse of the page's time slider: the camera holds the page's own view and each period is shown for
            an equal share of the run (the last held a little longer), its label in the HUD; a 2D or 3D MapLibre page
  keyframes 1.16.0: the timeline's camera keyframes (--timeline T.yaml, or --keyframes cam.json for keyframes alone): a free
            camera (eye lon/lat/height above the ground and the point it looks at, through MapLibre's calculateCameraOptionsFromTo) with its
            field of view, or the page's own center/zoom/pitch/bearing; pitch up to 115 degrees; the layers and extrusion opacity each keyframe
            sets (a see-through roof). The eye never goes under 6 m above the ground (issue 12).
1.16.0 for every mode: the layers are the page's data layers at the first frame, not the first story chapter's (issue 4); --chapters shows
each chapter's own layers. The HUD draws the brand logo bottom left above the credits (issue 13: the capture hides the page's controls and the
logo with them), the timeline's story line and counters, and --poster first|last opens the video on a held frame that dissolves into the
flight (issue 15: X shows the first frame as the thumbnail).
Capture: Playwright Chromium on the page in capture mode (?gm-capture=1: no controls, the drawing buffer kept, one device pixel per CSS pixel,
no fades). Per frame map.jumpTo(camera), wait for `idle`, screenshot. Software GL is Mesa llvmpipe (--use-angle=gl-egl), SwiftShader the
fallback; `gl: gpu` asks for the hardware GPU (a PC). The moving marker is a DOM element placed with map.project, never a GeoJSON update.
The HUD (title, clock, distance, the provider credits) is composited in Python with Pillow and Inter, never read from WebGL; a required credit
the compositor cannot place is MAP-OUT-020 (BLOCK). Frames are numbered PNGs with a manifest (a camera hash per frame); --resume keeps those
already done. Encoding: ffmpeg H.264 -preset veryfast, CRF 20, yuv420p, even dimensions, +faststart; a GIF too for loops of 10 s or less.
The hidden accreditation goes into the MP4 metadata, never into a frame.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import timeline as tlm  # noqa: E402
import limits  # noqa: E402
import video_text  # noqa: E402
import video_key  # noqa: E402
from display import visibility  # noqa: E402

MARK_SCALE = limits.get("flight_mark_scale")
SIZES = {"1280x720": (1280, 720), "1920x1080": (1920, 1080), "1080x1350": (1080, 1350)}
DRAFT = {"size": (640, 360), "fps": 12.5}
R = 6378137.0
FOV = math.radians(36.8699)
GIF_MAX_S = 10.0
SLIDER_LAST_HOLD = 0.08          # a slider time-lapse holds its last period for this share of the frames
WARMUP = 10
# 1.6.2: "gpu" names the platform's own ANGLE back end. 1.6.0's flags (--enable-gpu-rasterization) left headless Chromium on SwiftShader on
# Windows (measured on a workstation: SwiftShader with them, the AMD Radeon through Direct3D 11 with --use-angle=d3d11). "auto": the GPU on Windows and
# macOS, Mesa llvmpipe on Linux (the cloud workspace has no GPU).
GPU_ARGS = {"win32": ["--use-angle=d3d11", "--enable-gpu", "--ignore-gpu-blocklist"],
            "darwin": ["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"],
            "linux": ["--use-angle=gl", "--enable-gpu", "--ignore-gpu-blocklist"]}
GL_ARGS = {"llvmpipe": ["--use-angle=gl-egl", "--use-gl=angle", "--ignore-gpu-blocklist"],
           "swiftshader": ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
           "gpu": GPU_ARGS.get(sys.platform, GPU_ARGS["linux"])}
SOFTWARE_GL = re.compile(r"swiftshader|llvmpipe|softpipe|basic render|microsoft basic|warp", re.I)
LOGO_JS = """async () => { const el = document.querySelector('svg.gm-brand-logo') || document.querySelector('svg.gm-logo'); if (!el) return null;
  const s = new XMLSerializer().serializeToString(el), img = new Image(); img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(s);
  await img.decode(); const h = 176, w = Math.max(1, Math.round(h * (img.width || 1) / (img.height || 1)));
  const c = document.createElement('canvas'); c.width = w; c.height = h; c.getContext('2d').drawImage(img, 0, 0, w, h); return c.toDataURL('image/png'); }"""
RENDERER_JS = """() => { const g = document.createElement('canvas').getContext('webgl2') || document.createElement('canvas').getContext('webgl');
  if (!g) return null; const e = g.getExtension('WEBGL_debug_renderer_info');
  return String(e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER)); }"""


def gl_auto(gl: str) -> str:
    """The GL route to use: `auto` is the GPU on Windows and macOS, llvmpipe elsewhere."""
    return ("gpu" if sys.platform in ("win32", "darwin") else "llvmpipe") if gl == "auto" else gl


class FlyError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME, rule: str | None = None):
        super().__init__(message)
        self.code, self.rule = code, rule


# ------------------------------------------------------------------------------------------------------------------- geometry helpers
def _metres(a, b) -> float:
    """Ground distance between two lon/lat points (haversine)."""
    lo1, la1, lo2, la2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(h)))


def _bearing(a, b) -> float:
    lo1, la1, lo2, la2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def densify(coords: list, step_m: float = 20.0) -> tuple[list, list]:
    """The line resampled every step_m metres: (points, cumulative distances in metres)."""
    pts, cum = [tuple(coords[0])], [0.0]
    for a, b in zip(coords, coords[1:]):
        d = _metres(a, b)
        n = max(1, int(math.ceil(d / step_m)))
        for k in range(1, n + 1):
            t = k / n
            pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            cum.append(cum[-1] + d / n)
    return pts, cum


def _at(pts: list, cum: list, s: float) -> tuple:
    """The point at distance s along the densified line."""
    import bisect
    s = max(0.0, min(cum[-1], s))
    i = max(1, bisect.bisect_left(cum, s))
    i = min(i, len(cum) - 1)
    d = cum[i] - cum[i - 1]
    t = 0.0 if d <= 0 else (s - cum[i - 1]) / d
    a, b = pts[i - 1], pts[i]
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def zoom_for_span(span_m: float, lat: float, px: float) -> float:
    """The MapLibre zoom (512-pixel tiles) at which span_m metres fill px pixels at latitude lat."""
    return math.log2(2 * math.pi * R * math.cos(math.radians(lat)) * px / (512 * max(span_m, 1.0)))


def zoom_for_bbox(bbox, size) -> float:
    # 5.21.3 (run day 7, item 20): a story's whole-world beat is padded past the poles and the date line (inf or 95 N), and math.cos
    # failed with "math domain error"; the box is held to the globe first
    def _c(v, lim, dflt):
        return max(-lim, min(lim, float(v))) if math.isfinite(float(v)) else dflt
    w, s, e, n = _c(bbox[0], 180.0, -180.0), _c(bbox[1], 85.0, -85.0), _c(bbox[2], 180.0, 180.0), _c(bbox[3], 85.0, 85.0)
    lat = (s + n) / 2
    zx = zoom_for_span(max(1.0, _metres((w, lat), (e, lat))), lat, size[0] * 0.9)
    zy = zoom_for_span(max(1.0, _metres(((w + e) / 2, s), ((w + e) / 2, n))), lat, size[1] * 0.9)
    return min(zx, zy)


def _ease(t: float) -> float:
    return t * t * (3 - 2 * t)


def _lerp_bearing(a: float, b: float, t: float) -> float:
    d = ((b - a + 540.0) % 360.0) - 180.0
    return (a + d * t) % 360.0


# ------------------------------------------------------------------------------------------------------------------- cameras
def rail(pts: list, cum: list, window_m: float) -> list:
    """1.6.2 -> 1.6.3: the camera's rail, the densified line averaged over window_m (a moving mean of the 20 m points, the ends held), so the
    camera rides the route's general direction and not each bend of the road; the marker stays on the line itself."""
    import numpy as np
    a = np.asarray(pts, dtype=float)
    step = (cum[-1] / max(1, len(cum) - 1)) or 20.0
    k = int(max(1, round(window_m / step / 2)))
    if len(a) < 3 or k < 1:
        return [tuple(p) for p in a]
    pad = np.vstack([np.repeat(a[:1], k, axis=0), a, np.repeat(a[-1:], k, axis=0)])
    c = np.cumsum(np.vstack([np.zeros((1, 2)), pad]), axis=0)
    m = (c[2 * k + 1:] - c[:-2 * k - 1]) / (2 * k + 1)
    return [tuple(p) for p in m]


def path_camera(i: int, n: int, line: list, *, pitch: float, size=(1280, 720), smooth_m: float = 400.0, lookahead_m: float = 1500.0,
                times: list | None = None, rail_m: float | None = None, _cache: dict | None = None) -> dict:
    """The camera of frame i of n following a line (lon/lat): the marker at a constant speed (or by `times`, one value per vertex), the
    camera centred lookahead/3 ahead of it on the rail (the line averaged over rail_m, by default the larger of smooth_m and lookahead_m),
    the bearing the rail's direction over the lookahead, the zoom that keeps lookahead_m in view. cameras() then steadies the sequence."""
    rail_m = float(rail_m if rail_m is not None else max(smooth_m, lookahead_m))
    key = (id(line), rail_m)
    if _cache is not None and key in _cache:
        pts, cum, tcum, rl = _cache[key]
    else:
        pts, cum = densify(line)
        rl = rail(pts, cum, rail_m)
        tcum = None
        if times:
            vc, acc = [0.0], 0.0                      # vertex distances, to map each vertex's time to a distance
            for a, b in zip(line, line[1:]):
                acc += _metres(a, b)
                vc.append(acc)
            tcum = (list(map(float, times)), vc)
        if _cache is not None:
            _cache[key] = (pts, cum, tcum, rl)
    f = 0.0 if n <= 1 else i / (n - 1)
    if tcum:
        ts, vc = tcum
        t = ts[0] + (ts[-1] - ts[0]) * f
        import bisect
        j = min(max(1, bisect.bisect_left(ts, t)), len(ts) - 1)
        u = 0.0 if ts[j] == ts[j - 1] else (t - ts[j - 1]) / (ts[j] - ts[j - 1])
        s = vc[j - 1] + (vc[j] - vc[j - 1]) * u
    else:
        s = cum[-1] * f
    marker = _at(pts, cum, s)
    half = max(smooth_m, lookahead_m) / 2
    behind, ahead = _at(rl, cum, s - half), _at(rl, cum, s + half)
    bearing = _bearing(behind, ahead) if behind != ahead else 0.0
    centre = _at(rl, cum, s + lookahead_m / 3)
    zoom = zoom_for_span(lookahead_m, centre[1], size[1] * 0.75)
    return {"center": [round(centre[0], 7), round(centre[1], 7)], "zoom": round(zoom, 4), "bearing": round(bearing, 3), "pitch": float(pitch),
            "marker": [round(marker[0], 7), round(marker[1], 7)], "distance_m": round(s, 1), "fraction": round(f, 6)}


def chapter_camera(i: int, n: int, views: list[dict], *, hold_share: float = 0.35) -> dict:
    """Eased flights between chapter views ({center, zoom, pitch, bearing}); each chapter holds for hold_share of its segment."""
    if len(views) == 1 or n <= 1:
        v = views[0]
        return {k: v[k] for k in ("center", "zoom", "pitch", "bearing")} | {"chapter": 0}
    seg = (n - 1) / (len(views) - 1)
    k = min(len(views) - 2, int(i // seg))
    t = (i - k * seg) / seg
    t = 0.0 if t < hold_share else _ease(min(1.0, (t - hold_share) / (1 - hold_share)))
    a, b = views[k], views[k + 1]
    cen = [a["center"][0] + (b["center"][0] - a["center"][0]) * t, a["center"][1] + (b["center"][1] - a["center"][1]) * t]
    return {"center": [round(cen[0], 7), round(cen[1], 7)], "zoom": round(a["zoom"] + (b["zoom"] - a["zoom"]) * t, 4),
            "pitch": round(a["pitch"] + (b["pitch"] - a["pitch"]) * t, 3), "bearing": round(_lerp_bearing(a["bearing"], b["bearing"], t), 3),
            "chapter": k + (1 if t >= 1.0 else 0)}


def orbit_camera(i: int, n: int, centre, zoom: float, pitch: float, *, start: float = 0.0, sweep: float = 360.0) -> dict:
    f = 0.0 if n <= 1 else i / n                      # a closed loop: the last frame is one step short of the first
    return {"center": [round(centre[0], 7), round(centre[1], 7)], "zoom": round(zoom, 4), "pitch": float(pitch),
            "bearing": round((start + sweep * f) % 360.0, 3)}


def camera_hash(cam: dict) -> str:
    return hashlib.sha256(json.dumps({k: cam[k] for k in sorted(cam)}, sort_keys=True).encode()).hexdigest()[:16]


def views_of(cfg: dict, size) -> list[dict]:
    """The story chapters' views as cameras (a bbox view becomes the centre and zoom that fit it)."""
    out = []
    p0 = float(((cfg.get("ml") or {}).get("view3d") or {}).get("pitch") or 0.0)
    for ch in ((cfg.get("story") or {}).get("chapters") or []):
        v = ch.get("view") or {}
        if v.get("center") is not None and v.get("zoom") is not None:
            c, z = v["center"], float(v["zoom"]) - 1                  # the page's zooms are one higher than MapLibre's
        else:
            bb = v.get("bbox") or cfg["bounds"]
            c, z = [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2], zoom_for_bbox(bb, size)
        out.append({"center": list(c), "zoom": z, "pitch": float(v.get("pitch", p0)), "bearing": float(v.get("bearing", 0.0)),
                    "layers": ch.get("layers")})
    return out


def line_of(data: dict, layer: str) -> tuple[list, list | None]:
    """The coordinates of a page layer's lines joined in order (a MultiLineString's parts end to end), and its time_field values if any."""
    feats = (data.get(layer) or {}).get("features") or []
    if not feats:
        raise FlyError(f"layer '{layer}' has no features on the page (a tiled layer cannot be flown; give a line layer the page carries)", gc.EXIT_USAGE)
    coords = []
    for f in feats:
        g = f.get("geometry") or {}
        parts = [g["coordinates"]] if g.get("type") == "LineString" else (g.get("coordinates") or []) if g.get("type") == "MultiLineString" else []
        for p in parts:
            if coords and tuple(coords[-1]) == tuple(p[0]):
                p = p[1:]
            coords += [tuple(c[:2]) for c in p]
    if len(coords) < 2:
        raise FlyError(f"layer '{layer}' is not a line layer", gc.EXIT_USAGE)
    return coords, None


STEADY_S = 2.0          # 1.6.3: the camera's bearing, centre and zoom are averaged over this many seconds (a Gaussian, sigma a third of it)
MAX_TURN = 30.0         # 1.6.3: and never turn faster than this many degrees a second


def steady(cams: list[dict], fps: float, *, steady_s: float = STEADY_S, max_turn: float = MAX_TURN) -> list[dict]:
    """1.6.3: a path camera that does not shake. Each frame's bearing (unwrapped), centre and zoom are averaged over steady_s seconds of the
    flight, then the bearing is held to max_turn degrees a second (a forward and a backward pass, so the limit is symmetric). The marker is
    left where it is. Still a pure function of the frame numbers: the same flight gives the same frames, so --resume keeps them."""
    import numpy as np
    n = len(cams)
    if n < 3 or steady_s <= 0:
        return cams
    sig = max(0.5, steady_s * fps / 3.0)
    r = int(math.ceil(3 * sig))
    w = np.exp(-0.5 * (np.arange(-r, r + 1) / sig) ** 2)
    w /= w.sum()

    def smooth(v):
        v = np.asarray(v, dtype=float)
        pad = np.concatenate([np.repeat(v[:1], r), v, np.repeat(v[-1:], r)])
        return np.convolve(pad, w, mode="valid")

    br = np.degrees(np.unwrap(np.radians([c["bearing"] for c in cams])))
    br = smooth(br)
    lim = max_turn / fps if max_turn and max_turn > 0 else None
    if lim:
        for _ in range(2):
            for i in range(1, n):
                br[i] = br[i - 1] + max(-lim, min(lim, br[i] - br[i - 1]))
            for i in range(n - 2, -1, -1):
                br[i] = br[i + 1] + max(-lim, min(lim, br[i] - br[i + 1]))
    cx = smooth([c["center"][0] for c in cams])
    cy = smooth([c["center"][1] for c in cams])
    zz = smooth([c["zoom"] for c in cams])
    out = []
    for i, c in enumerate(cams):
        out.append(dict(c, bearing=round(float(br[i]) % 360.0, 3), center=[round(float(cx[i]), 7), round(float(cy[i]), 7)], zoom=round(float(zz[i]), 4)))
    return out


def line_periods(data: dict, layer: str) -> list | None:
    """The time period (`_t`) of each vertex of line_of(data, layer), the period of the feature whose segment ends there; None when the
    layer's features carry no period (1.6.2: the page's time slider follows the marker)."""
    feats = (data.get(layer) or {}).get("features") or []
    if not feats or not any("_t" in (f.get("properties") or {}) for f in feats):
        return None
    out, last = [], None
    for f in feats:
        g = f.get("geometry") or {}
        tv = (f.get("properties") or {}).get("_t")
        parts = [g["coordinates"]] if g.get("type") == "LineString" else (g.get("coordinates") or []) if g.get("type") == "MultiLineString" else []
        for p in parts:
            if out and last is not None and tuple(last) == tuple(p[0]):
                p = p[1:]
            out += [tv] * len(p)
            if p:
                last = p[-1]
    return out


def with_periods(cams: list[dict], mode: str, ctx: dict, layer: str | None) -> list[dict]:
    """1.6.2: each camera's page time period. Following a timed line, the period of the stretch under the marker (so a course draws in as
    the marker runs along it, and the posts appear as it reaches them); otherwise, on a cumulative time page, the last period (everything
    drawn). A page without a time slider is left as it is."""
    T = (ctx.get("cfg") or {}).get("time")
    if not T or not T.get("labels") or mode == "slider":          # a slider time-lapse sets its own period per frame
        return cams
    last = len(T["labels"]) - 1
    per = line_periods(ctx["data"], layer) if (mode == "path" and layer) else None
    if per:
        line, _ = line_of(ctx["data"], layer)
        vc, acc = [0.0], 0.0
        for a, b in zip(line, line[1:]):
            acc += _metres(a, b)
            vc.append(acc)
        import bisect
        for c in cams:
            j = min(max(1, bisect.bisect_left(vc, c["distance_m"])), len(vc) - 1)
            v = per[j]
            c["time"] = int(v) if isinstance(v, (int, float)) else last
        return cams
    if T.get("mode") == "cumulative":
        for c in cams:
            c["time"] = last
    elif T.get("mode") == "slice" and mode == "orbit":
        # 5.23.0 (map-types spec T9): a space-time cube's video: the orbit lights each slice in turn as it goes round, earliest first
        for i, c in enumerate(cams):
            c["time"] = min(last, int(i * (last + 1) / max(len(cams), 1)))
    return cams


def data_layers(ctx: dict) -> list[str]:
    """The page's data layers (not the context or relief layers): what every mode but --chapters shows from the first frame (1.16.0)."""
    return [d["id"] for d in (ctx["cfg"].get("layers") or []) if not d.get("context") and d.get("role") != "hillshade"]


def keyframe_cameras(n: int, fps: float, tl: dict) -> list[dict]:
    """1.16.0: frame i's camera from the timeline's keyframes at t = i / fps."""
    out = []
    for i in range(n):
        c = tlm.camera_at(tl, i / fps)
        if c["free"]:
            out.append({"free": True, "camera": c["camera"], "target": c["target"], "fov": c["fov"], "layers": c["layers"], "opacity": c["opacity"]})
        else:
            out.append({"center": c["center"], "zoom": round(c["zoom"] - 1, 4), "pitch": c["pitch"], "bearing": c["bearing"], "fov": c["fov"],
                        "layers": c["layers"], "opacity": c["opacity"]})
        if c.get("chapter") is not None:                 # 5.20.0 (run day 2, item 5): the beat's highlight is lit (the capture calls storyHighlight)
            out[-1]["chapter"] = c["chapter"]
    return out


def fit_keyframes(tl: dict, size) -> dict:
    """5.20.0 (run day 2, item 5): a keyframe that carries the box it frames (a story beat's) is fitted again at the video's own size, in the
    page's zoom terms, so a 1920 x 1080 video frames the beat as the 1280 x 720 timeline did."""
    ks = tl.get("keyframes") or []
    if not any(k.get("bbox") for k in ks):
        return tl
    return {**tl, "keyframes": [({**k, "zoom": round(zoom_for_bbox(k["bbox"], size) + 1.0, 4)} if k.get("bbox") and not k.get("free") else k)
                                for k in ks]}


def with_layers(cams: list[dict], mode: str, ctx: dict) -> list[dict]:
    """1.16.0: the layer set each frame shows. The capture used to start on the first story chapter's set whatever the mode;
    now a chapter flight shows each chapter's layers, a keyframe its own (or the last one set), and the rest the page's data layers."""
    every = data_layers(ctx)
    if mode == "chapters":
        views = views_of(ctx["cfg"], (1280, 720))
        for c in cams:
            lay = views[min(len(views) - 1, int(c.get("chapter", 0)))].get("layers") if views else None
            c["layers"] = lay if lay is not None else every
        return cams
    for c in cams:
        if c.get("layers") is None:
            c["layers"] = every
    return cams


CAMERA_PRESETS = {"street": (900.0, 300.0), "neighbourhood": (1500.0, 400.0), "neighborhood": (1500.0, 400.0), "city": (4000.0, 800.0)}


def camera_distances(camera: str | None, lookahead_m, smooth_m, rail_m) -> tuple[float, float, float | None]:
    """3.7.0 (B11): (lookahead_m, smooth_m, rail_m) from a preset (street 900 m, neighbourhood 1,500 m, city 4,000 m) and
    any distance given; the defaults are the 1.x values (1,500 m ahead, 400 m smoothing)."""
    la, sm = CAMERA_PRESETS.get(str(camera or "neighbourhood").lower(), CAMERA_PRESETS["neighbourhood"]) if camera else (1500.0, 400.0)
    if camera and str(camera).lower() not in CAMERA_PRESETS:
        raise FlyError(f"camera is one of {', '.join(k for k in CAMERA_PRESETS if k != 'neighborhood')}", gc.EXIT_USAGE)
    la = float(lookahead_m) if lookahead_m not in (None, "") else la
    sm = float(smooth_m) if smooth_m not in (None, "") else sm
    if not (50 <= la <= 50_000 and 0 <= sm <= 20_000):
        raise FlyError("lookahead_m is 50 to 50,000 m and smooth_m 0 to 20,000 m", gc.EXIT_USAGE)
    return la, sm, (float(rail_m) if rail_m not in (None, "") else None)


def credit_forms(items: list, seen) -> list[str]:
    """The video's credit line from the page's credits (its frame's `credits`, one a holder): every holder of what any frame shows, the
    public-domain ones too, since a video has no About tab to name them in. Longest first: the credits in full; the corner's; the names; the
    names on two lines. `seen` is the set of layers the frames show, or None for all of them."""
    act = [it for it in items or [] if it.get("always") or not it.get("layers") or seen is None or it.get("bases") or set(it["layers"]) & set(seen)]
    act = [it for it in act if not any(it.get("key") in (o.get("covers") or []) for o in act if o is not it)]
    if not act:
        return []
    said = [[str(next((it[k] for k in keys if it.get(k)), "")).strip().rstrip(".") for it in act]
            for keys in (("export", "corner"), ("corner", "export"), ("short", "corner", "export"))]
    forms = [" \u00b7 ".join(x for x in row if x) for row in said]
    names = [x for x in said[-1] if x]
    half = (len(names) + 1) // 2
    return list(dict.fromkeys(forms + ([" \u00b7 ".join(names[:half]) + "\n" + " \u00b7 ".join(names[half:])] if half < len(names) else [])))


def fit_credits(forms: list[str], wh, tokens: dict, title, date_text) -> tuple[str, str | None]:
    """The longest of the credit line's forms that fits the band -> (text, a note of what was shortened or None). The last form where none
    fits: the frame's check says so."""
    if not forms:
        return "", None
    from PIL import Image
    blank = Image.new("RGB", tuple(wh), (255, 255, 255))
    for i, text in enumerate(forms):
        if hud(blank.copy(), title=None, lines=[], credits=text, tokens=tokens, info={}, date_text=date_text)[1]["credits"]:
            return text, None if not i else f"the credits are in their short form to fit the {wh[0]} px band: " + text.replace("\n", " \u00b7 ")
    return forms[-1], None


def hud_hash(*, title, credits, date_text, hud_on, logo, tl, wh, tokens) -> str:
    """Everything the HUD draws on a frame (B12): a change to any of it composites the frame again."""
    import hashlib
    lb = b""
    if logo is not None:
        try:
            lb = logo.tobytes()
        except Exception:  # noqa: BLE001
            lb = repr(logo).encode()
    blob = json.dumps({"title": title, "credits": credits, "date": date_text, "hud": bool(hud_on), "tl": tlm.dumps(tl)[:20000], "wh": list(wh),
                       "tokens": tokens, "logo": hashlib.sha256(lb).hexdigest(), **({"pack": getattr(_HUD_STYLE, "id", None)} if _HUD_STYLE else {})},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def cameras(mode: str, n: int, ctx: dict, *, size, layer: str | None = None, pitch: float | None = None, smooth_m: float = 400.0,
            lookahead_m: float = 1500.0, fps: float = 25.0, steady_s: float = STEADY_S, max_turn: float = MAX_TURN, tl: dict | None = None,
            rail_m: float | None = None) -> list[dict]:
    cfg = ctx["cfg"]
    if mode == "keyframes":
        if not tl or not tl.get("keyframes"):
            raise FlyError("--keyframes needs a timeline with keyframes (keyframes: [{t, camera, target} or {t, center, zoom}])", gc.EXIT_USAGE)
        return keyframe_cameras(n, fps, fit_keyframes(tl, size))
    v3 =(cfg.get("ml") or {}).get("view3d") or {}
    p = float(pitch if pitch is not None else v3.get("pitch") or 60.0)
    if mode == "path":
        line, times = line_of(ctx["data"], layer)
        cache: dict = {}
        cams = [path_camera(i, n, line, pitch=p, size=size, smooth_m=smooth_m, lookahead_m=lookahead_m, times=times, _cache=cache, rail_m=rail_m) for i in range(n)]
        return steady(cams, fps, steady_s=steady_s, max_turn=max_turn)
    if mode == "slider":
        T = cfg.get("time") or {}
        P = len(T.get("labels") or [])
        if P < 2:
            raise FlyError("the page has no time slider with two or more periods to play (webmap.time)", gc.EXIT_USAGE)
        b = cfg["bounds"]
        c = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]
        z = zoom_for_bbox(b, size)
        hold_last = max(1, round(n * SLIDER_LAST_HOLD))                   # the last period stays on a little longer
        per = max(1, n - hold_last)
        return [{"center": [round(c[0], 7), round(c[1], 7)], "zoom": round(z, 4), "pitch": float(v3.get("pitch") or 0.0) if pitch is None else float(pitch),
                 "bearing": float(v3.get("bearing") or 0.0), "time": min(P - 1, int(i * P / per)) if i < per else P - 1} for i in range(n)]
    if mode == "chapters":
        views = views_of(cfg, size)
        if not views:
            raise FlyError("the page has no story chapters to fly between", gc.EXIT_USAGE)
        return [chapter_camera(i, n, views) for i in range(n)]
    b = cfg["bounds"]
    c = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]
    return [orbit_camera(i, n, c, zoom_for_bbox(b, size), p, start=float(v3.get("bearing") or 0.0)) for i in range(n)]


# ------------------------------------------------------------------------------------------------------------------- HUD
def _inter_ttf(weight: int) -> Path:
    """Inter at a weight as a TTF Pillow can read (from the bundled variable WOFF2), kept in the work folder."""
    out = gc.workdir(create=True) / "fonts" / f"inter-{weight}.ttf"
    if out.is_file():
        return out
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer
    f = TTFont(str(gc.plugin_root() / "assets" / "fonts" / "inter" / "inter-latin-wght-normal.woff2"))
    f = instancer.instantiateVariableFont(f, {"wght": weight})
    f.flavor = None
    out.parent.mkdir(parents=True, exist_ok=True)
    f.save(str(out))
    return out


FACE_NOTES: dict = {}        # 5.24.0: {family: why Inter was used in its place}, for the builder's notes (never silent)
_HUD_STYLE = None            # 5.24.0: the style pack of the page being flown (run sets it), so the HUD's words are in the pack's faces


def face_ttf(style, role: str, weight: int) -> Path:
    """5.24.0 (spec one-contract W6; audit PAR-13): the face a video overlay sets its words in. Every overlay loaded Inter's Latin file
    whatever the style pack (the editorial pack sets its title in a serif), so a video's caption and its map's title were two typefaces.
    -> the style pack's own face for the role (title, label or body; body when the role has none) as a TTF Pillow can read, at the weight
    asked for when the face is variable; Inter where the pack keeps the brand's typeface, and where its face cannot be read (FACE_NOTES
    says which and why)."""
    f = None
    try:
        t = getattr(style, "type", None) or {}
        f = t.get(role) or t.get("body")
    except Exception:  # noqa: BLE001 - no style: the brand's Inter
        f = None
    if not f or f.get("brand") or not f.get("file"):
        return _inter_ttf(weight)
    src = Path(str(f["file"]))
    try:
        import hashlib
        key = hashlib.sha256(f"{src}:{src.stat().st_size}:{src.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:10]
        name = "".join(c if c.isalnum() else "-" for c in str(f.get("family") or src.stem).lower())
        out = gc.workdir(create=True) / "fonts" / f"{name}-{key}-{weight}.ttf"
        if out.is_file():
            return out
        from fontTools.ttLib import TTFont
        font = TTFont(str(src))
        if "fvar" in font:
            axes = {a.axisTag: (a.minValue, a.maxValue) for a in font["fvar"].axes}
            if "wght" in axes:
                from fontTools.varLib import instancer
                lo, hi = axes["wght"]
                font = instancer.instantiateVariableFont(font, {"wght": max(lo, min(hi, float(weight)))})
        font.flavor = None
        out.parent.mkdir(parents=True, exist_ok=True)
        font.save(str(out))
        return out
    except Exception as ex:  # noqa: BLE001 - a face Pillow cannot be given: Inter, and the builder says so
        FACE_NOTES[str(f.get("family") or src.name)] = f"{type(ex).__name__}: {str(ex)[:120]}"
        return _inter_ttf(weight)


def face_note(style) -> str | None:
    """One line for a builder's notes when a pack face was replaced by Inter in an overlay, else None."""
    fams = [fam for fam in FACE_NOTES if any((f or {}).get("family") == fam for f in (getattr(style, "type", None) or {}).values())]
    if not fams:
        return None
    return (f"the style pack's {', '.join(sorted(fams))} could not be read for the video's overlay ({FACE_NOTES[fams[0]]}); its words are set "
            "in Inter there, the map's own words in the pack's face")


def hud(img, *, title: str | None, lines: list[str], credits: str, tokens: dict, info: dict | None = None, date_text: str | None = None):
    """The overlay drawn on a frame: the title top left, the clock and distance lines under it, the credits along the bottom on a band, and
    (1.19.0) the date at the band's right end in the credits' face, as the print map's footer carries it.
    -> (image, placed: {title, lines, credits, date: bool})."""
    from PIL import Image, ImageFont
    W, H = img.size
    k = H / 720.0
    big = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "title", 700)), max(12, int(30 * k)))      # 5.24.0 (audit PAR-13): the pack's faces
    small = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "body", 500)), max(10, int(18 * k)))
    cred_size = max(9, int(13 * k))
    im = img.convert("RGBA")
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = video_text.pen(over)

    def rgb(hx, a=255):
        hx = hx.lstrip("#")
        return tuple(int(hx[i:i + 2], 16) for i in (0, 2, 4)) + (a,)
    ink, bg = rgb(tokens.get("label") or tokens.get("emphasis")), rgb(tokens.get("background") or tokens.get("legend_bg"), 215)
    x, y = int(24 * k), int(20 * k)
    placed = {"title": False, "lines": False, "credits": False}
    info = info if info is not None else {}
    info.update(band_px=0, top_px=0)
    blocks = ([(title, big)] if title else []) + [(ln, small) for ln in lines if ln]
    if blocks:
        wmax = max(d.textlength(t, font=f) for t, f in blocks)
        hsum = sum(f.size * 1.3 for _t, f in blocks)
        d.rounded_rectangle([x - 12 * k, y - 8 * k, x + wmax + 12 * k, y + hsum + 6 * k], radius=int(6 * k), fill=bg)
        for t, f in blocks:
            d.text((x, y), t, font=f, fill=ink)
            y += int(f.size * 1.3)
        placed["title"] = bool(title)
        placed["lines"] = any(lines)
        info["top_px"] = int(y + 6 * k)
    if date_text:
        placed["date"] = False
    if credits or date_text:
        size = cred_size
        df = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "body", 400)), size)
        dw = (d.textlength(date_text, font=df) + 24 * k) if date_text else 0.0
        cf = df
        clines = [x for x in str(credits or "").split("\n") if x.strip()][:2]       # 3.7.0 (B13): one line, or two

        def widest(font):
            return max((d.textlength(x, font=font) for x in clines), default=0.0)
        while clines and size >= max(7, int(8 * k)):
            cf = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "body", 400)), size)
            if widest(cf) <= W - 32 * k - dw:
                break
            size -= 1
        fits = (not clines) or widest(cf) <= W - 32 * k - dw
        if not fits and date_text:                   # the credits come first: the date steps aside when both do not fit
            date_text, dw = None, 0.0
            cf = df
            fits = widest(cf) <= W - 32 * k
        if fits:
            band = int(max(size, cred_size if not clines else size) * 1.9 + max(0, len(clines) - 1) * size * 1.3)
            d.rectangle([0, H - band, W, H], fill=bg)
            if clines:
                for j, x in enumerate(clines):
                    d.text((int(16 * k), H - band + int(size * 0.45) + int(j * size * 1.3)), x, font=cf, fill=ink)
                placed["credits"] = True
            if date_text:
                df = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "body", 400)), size)
                d.text((W - int(16 * k) - d.textlength(date_text, font=df), H - band + int(size * 0.45)), date_text, font=df, fill=ink)
                placed["date"] = True
            info["band_px"] = band
    return Image.alpha_composite(im, over).convert("RGB"), placed


def hud_boxes(wh, *, title, mode: str, credits: str, tokens: dict, date_text, key, relief, told: str | None = None) -> list[list[float]]:
    """Where the HUD stands on every frame: the title with its lines, the credit band and the key."""
    from PIL import Image, ImageChops
    blank = Image.new("RGB", tuple(wh), (128, 128, 128))
    lines = [x for x in (told, "00.0 km" if mode == "path" else None, relief) if x]
    info: dict = {}
    seen = ImageChops.difference(hud(blank.copy(), title=title, lines=lines, credits="", tokens=tokens, info=info)[0], blank).getbbox()
    out = [[float(v) for v in seen]] if seen else []
    hud(blank.copy(), title=None, lines=[], credits=credits, tokens=tokens, info=info, date_text=date_text)
    if info.get("band_px"):
        out.append([0.0, float(wh[1] - info["band_px"]), float(wh[0]), float(wh[1])])
    if room := key(info.get("band_px") or 0):
        out.append([float(v) for v in room])
    if mode == "orbit":
        out.append(arrow_box(wh))
    return out


def arrow_box(wh) -> list[float]:
    """The room of the north arrow, top right (north_arrow): its disk and the N that goes round it."""
    k = wh[1] / 720.0
    return [wh[0] - 76 * k, 14 * k, float(wh[0]), 90 * k]


def relief_line(cfg: dict) -> str | None:
    """5.25.11 (run 18, issue 54-26): a frame of exaggerated terrain says so (the page says it in its notes; the video had no word of it)."""
    v = (cfg or {}).get("view3d") or {}
    try:
        ex = float(v.get("exaggeration") or 1.0)
    except (TypeError, ValueError):
        return None
    return f"Relief exaggerated {ex:g}\u00d7" if v.get("terrain") and abs(ex - 1.0) > 0.01 else None


def north_arrow(img, bearing: float, tokens: dict):
    """5.25.11 (run 18, issue 54-24): an orbit turns the map under the camera, so the frame carries a north arrow, top right, turned with it
    (a bearing of 90 looks east: north points left)."""
    import math
    from PIL import Image, ImageFont
    W, H = img.size
    k = H / 720.0
    r = 18 * k
    cx, cy = W - 40 * k, 52 * k

    def rgb(hx, a=255):
        hx = hx.lstrip("#")
        return tuple(int(hx[i:i + 2], 16) for i in (0, 2, 4)) + (a,)
    ink, bg = rgb(tokens.get("label") or tokens.get("emphasis")), rgb(tokens.get("background") or tokens.get("legend_bg"), 215)
    im = img.convert("RGBA")
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = video_text.pen(over)
    d.ellipse([cx - r - 6 * k, cy - r - 6 * k, cx + r + 6 * k, cy + r + 6 * k], fill=bg)
    a = math.radians(-bearing)                      # screen angle of north, clockwise from up

    def pt(ang, rad):
        return (cx + rad * math.sin(ang), cy - rad * math.cos(ang))
    d.polygon([pt(a, r), pt(a + math.radians(140), r * 0.7), pt(a, r * 0.25), pt(a - math.radians(140), r * 0.7)], fill=ink)
    f = ImageFont.truetype(str(face_ttf(_HUD_STYLE, "body", 700)), max(9, int(12 * k)))
    nx, ny = pt(a, r + 1 * k)
    d.text((nx, ny), "N", font=f, fill=ink, anchor="mb")
    return Image.alpha_composite(im, over).convert("RGB")


def date_line(tl: dict, locale: str | None = None) -> str | None:
    """The timeline's date: auto (today, or GMAP_FIXED_DATE), a text of its own, or off. 3.7.0 (B12): written by geo_locale.date_text in the
    page's locale, the way the print map writes it ("November 22, 2026" in en-US); with no locale given, "16 November 2026" as before."""
    import datetime as _dt
    import os
    v = tl.get("date", "auto")
    if v in (None, False, "off", "none", ""):
        return None
    if v != "auto":
        return str(v)
    fixed = os.environ.get("GMAP_FIXED_DATE")
    day = _dt.date.fromisoformat(fixed) if fixed else _dt.date.today()
    if locale:
        import geo_locale as gl
        return gl.date_text(day, locale)
    return f"{day.day} {day.strftime('%B')} {day.year}"


# ------------------------------------------------------------------------------------------------------------------- capture
def playwright_ok() -> str | None:
    try:
        import playwright.sync_api  # noqa: F401
        return None
    except Exception:  # noqa: BLE001
        return "the flythrough needs Playwright and its Chromium: pip install playwright, then python -m playwright install chromium"


ENLARGE_JS = """(k) => {
  const m = window.__gmMap, by = (v) => {
    if (typeof v === 'number') return v * k;
    if (!Array.isArray(v)) return v;
    if (v[0] === 'interpolate') return v[1][0] === 'exponential' && v[1][1] === 2 ? v : v.map((x, i) => i > 3 && i % 2 === 0 ? by(x) : x);
    if (v[0] === 'step') return v.map((x, i) => i > 1 && i % 2 === 0 ? by(x) : x);
    return ['*', k, v]; };
  const of = {symbol: [['Layout', 'text-size', 16], ['Layout', 'icon-size', 1]], line: [['Paint', 'line-width', 1]],
              circle: [['Paint', 'circle-radius', 5], ['Paint', 'circle-stroke-width', 0]]};
  (m.getStyle().layers || []).forEach((l) => (of[l.type] || []).forEach(([kind, name, usual]) => {
    if (name === 'icon-size' && !(l.layout || {})['icon-image']) return;
    if (name === 'text-size' && !(l.layout || {})['text-field']) return;
    const now = m['get' + kind + 'Property'](l.id, name);
    m['set' + kind + 'Property'](l.id, name, by(now == null ? usual : now)); }));
  window.__gmMarks = k; }"""


class Capture:
    """One Chromium page in capture mode; frame(cam) jumps, waits for idle, places the marker and returns the PNG bytes."""

    def __init__(self, page_html: Path, size, gl: str = "auto", timeout_s: float = 60.0, hooks: dict | None = None):
        gc.use_plugin_browsers()  # 5.20.0 (run day 2, platform item 4): Chromium from the plugin's folder on Windows
        from playwright.sync_api import sync_playwright
        self.hooks = hooks or {}
        self._pw = sync_playwright().start()
        gl = gl_auto(gl)
        args = GL_ARGS.get(gl, GL_ARGS["llvmpipe"])
        try:
            self.browser = gc.launch_chromium(self._pw, args=args)
        except Exception:  # noqa: BLE001 - SwiftShader when the EGL route is not there
            self.browser = gc.launch_chromium(self._pw, args=GL_ARGS["swiftshader"])
            gl = "swiftshader"
        self.gl = gl
        self.renderer = None
        # the page's Content-Security-Policy allows no eval; the capture's own waits are evaluated by Playwright, so CSP is bypassed for it
        self.page = self.browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1, bypass_csp=True)
        self.page.goto(Path(page_html).resolve().as_uri() + "?gm-capture=1", wait_until="load")
        self.page.wait_for_function("window.__gmMap && window.__gmMap.loaded()", timeout=timeout_s * 1000)
        self.timeout_s = timeout_s
        # 1.19.0: MapLibre reports a bad layer or filter as an error event, not an exception; the capture collects them
        self.page.evaluate("() => { window.__gmErrors = []; window.__gmMap.on('error', (e) => window.__gmErrors.push(String((e && e.error && e.error.message) || e))); }")
        if self.hooks.get("ready"):              # 1.19.0: the capture's own on_ready, run once the page has settled (its restyle is done)
            self.page.evaluate("() => new Promise((r) => { const m = window.__gmMap; if (m.isStyleLoaded() && !m.isMoving()) r(); else m.once('idle', () => r()); })")
            self.page.evaluate(f"(map) => {{ {self.hooks['ready']} }}", None)
        try:                                     # 1.6.2: which renderer WebGL got, so a GPU run that fell back to software says so
            self.renderer = self.page.evaluate(RENDERER_JS)
        except Exception:  # noqa: BLE001
            self.renderer = None

    def context(self) -> dict:
        ctx = self.page.evaluate("() => ({cfg: window.__gmCtx.cfg, data: window.__gmCtx.data, credits: window.__gmCtx.credits(), title: document.title, "
                                 "subtitle: (document.getElementById('gm-subtitle') || {}).textContent || '', "
                                 "water: ((window.__gmMap && window.__gmMap.getStyle() || {}).layers || []).some((l) => /water|lake/.test(l.id)), "
                                 "can_time: typeof window.__gmCtx.setTime === 'function', can_layers: typeof window.__gmCtx.setLayers === 'function'})")
        try:                                     # 1.16.0: the brand logo the page shows, drawn by the browser into a PNG for the HUD
            ctx["logo_png"] = self.page.evaluate(LOGO_JS)
        except Exception:  # noqa: BLE001
            ctx["logo_png"] = None
        return ctx

    def errors(self) -> list[str]:
        try:
            return list(self.page.evaluate("() => (window.__gmErrors || []).splice(0)") or [])
        except Exception:  # noqa: BLE001
            return []

    def keep_clear(self, boxes: list) -> None:
        """What the video draws over the page, [[x0, y0, x1, y1]] in pixels: a name half under it is not shown (view.js over)."""
        with contextlib.suppress(Exception):
            self.page.evaluate("(b) => { window.__gmOver = b.map((r) => ({left: r[0], top: r[1], right: r[2], bottom: r[3]})); }", boxes)

    def enlarge(self, k: float) -> None:
        """The page's names, symbols and lines drawn `k` times their size: they are set for a reader at a desk, and a peak's name was 9 pixels
        high on a video that is watched across a room. What is sized to the ground (a base-2 ramp) keeps its size."""
        with contextlib.suppress(Exception):
            self.page.evaluate(ENLARGE_JS, k)

    def frame(self, cam: dict, marker: bool) -> bytes:
        if self.hooks.get("frame"):              # 1.19.0: on_frame(map, cam) before the camera moves (a layer set per frame)
            self.page.evaluate(f"(cam) => {{ const map = window.__gmMap; {self.hooks['frame']} }}", cam)
        self.page.evaluate("""(c) => new Promise((res) => {
            const m = window.__gmMap;
            if (c.time != null && window.__gmCtx.setTime) window.__gmCtx.setTime(c.time);
            if (c.layers && window.__gmCtx.setLayers) {                                  // 1.16.0: the frame's layer set, set when it changes
              const key = c.layers.join('|'); if (window.__gmFlyLayers !== key) { window.__gmCtx.setLayers(c.layers); window.__gmFlyLayers = key; } }
            if (c.chapter != null && window.__gmCtx.storyHighlight && window.__gmFlyChapter !== c.chapter) {     // 2.0.0: the beat's highlight
              window.__gmCtx.storyHighlight(c.chapter); window.__gmFlyChapter = c.chapter; }
            if (c.opacity) Object.keys(c.opacity).forEach((id) => {                     // a factor of the layer's own opacity, as its slider
              if (window.__gmCtx.setOpacity) { window.__gmCtx.setOpacity(id, c.opacity[id]); return; }
              (m.getStyle().layers || []).forEach((l) => { if (l.type === 'fill-extrusion' && l.metadata && l.metadata['gm:layer'] === id)
                m.setPaintProperty(l.id, 'fill-extrusion-opacity', c.opacity[id]); }); });
            if (c.grow) (m.getStyle().layers || []).forEach((l) => {                       // 1.19.0: each block blended between two moments
              if (l.type !== 'fill-extrusion' || !l.metadata || l.metadata['gm:layer'] !== c.grow.layer) return;
              const g = c.grow, at = (n) => ['to-number', ['get', '_m' + n], 0];
              const v = ['+', ['*', 1 - g.f, at(g.i)], ['*', g.f, at(g.j)]];
              m.setPaintProperty(l.id, 'fill-extrusion-height', ['*', g.k, v]);
              if (g.classes) {                                                             // 1.20.0: each block in its class at that moment
                const st = ['step', v, g.classes.colors[0]];
                g.classes.edges.forEach((e, n) => { st.push(e, g.classes.colors[n + 1]); });
                m.setPaintProperty(l.id, 'fill-extrusion-color', st); } });
            if (c.fov && m.setVerticalFieldOfView) m.setVerticalFieldOfView(c.fov);
            if (c.free) {                                                                  // 1.16.0: a free camera, heights above the ground
              if (m.getMaxPitch() < 115) m.setMaxPitch(115);
              const ground = (ll) => { try { return m.queryTerrainElevation(ll) || 0; } catch (e) { return 0; } };
              const eye = [c.camera[0], c.camera[1]], at = [c.target[0], c.target[1]];
              const o = m.calculateCameraOptionsFromTo(eye, ground(eye) + Math.max(6, c.camera[2]), at, ground(at) + (c.target[2] || 0));
              if (o.zoom > m.getMaxZoom()) m.setMaxZoom(Math.min(24, o.zoom + 0.5));          // the camera is not held back by the page's zoom cap
              m.jumpTo(o);
            } else {
              if (c.pitch > m.getMaxPitch()) m.setMaxPitch(Math.min(115, c.pitch));
              m.jumpTo({center: c.center, zoom: c.zoom, bearing: c.bearing, pitch: c.pitch});
            }
            let mk = document.getElementById('gm-fly-marker');
            if (c.marker) {
              if (!mk) { mk = document.createElement('div'); mk.id = 'gm-fly-marker';
                mk.setAttribute('style', 'position:fixed;width:14px;height:14px;margin:-7px 0 0 -7px;border-radius:50%;border:3px solid #fff;transform:scale(' + (window.__gmMarks || 1) + ');' +
                  'background:' + (window.__gmCtx.cfg.tokens.emphasis || 'red') + ';z-index:2147483646;pointer-events:none'); document.body.appendChild(mk); }
              const p = m.project(c.marker); mk.style.left = p.x + 'px'; mk.style.top = p.y + 'px';
            }
            const done = () => requestAnimationFrame(() => res(true));
            if (m.loaded() && !m.isMoving() && m.areTilesLoaded()) { m.once('idle', done); m.triggerRepaint(); } else { m.once('idle', done); }
        })""", {**cam, "marker": cam.get("marker") if marker else None})
        return self.page.screenshot(type="png")

    def close(self):
        try:
            self.browser.close()
        finally:
            self._pw.stop()


# ------------------------------------------------------------------------------------------------------------------- encoding
WEB_MB = 15.0                     # 1.19.0: an artifact or a post takes a file up to about this size
WEB_CRFS = (26, 28, 30, 32)


AUDIO_TYPES = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac")


def encode(frames_dir: Path, out: Path, fps: float, meta: dict, crf: int = 20, audio=None, seconds: float | None = None) -> dict:
    """2.0.0: `audio` is the person's own narration or sound file, laid under the frames as AAC from the first frame; the video keeps its own
    length (`seconds`): a longer recording is cut at the last frame, a shorter one ends in silence."""
    gc.ledger_start_lazy("flythrough.encode")          # 3.4.0 (F-3)
    import animate
    exe = animate.ffmpeg_exe()
    if not exe:
        raise FlyError(animate.FFMPEG_MISSING.replace("; the GIF was written without it", ""), gc.EXIT_RUNTIME)
    cmd = [exe, "-y", "-loglevel", "error", "-framerate", f"{fps:g}", "-i", str(frames_dir / "frame_%05d.png")]
    if audio:
        cmd += ["-i", str(audio)]
    cmd += ["-c:v", "libx264", "-preset", "veryfast",
            "-crf", str(int(crf)), "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-r", f"{fps:g}", "-movflags", "+faststart"]
    if audio:
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "160k"] + (["-t", f"{seconds:.3f}"] if seconds else [])
    for k, v in meta.items():
        cmd += ["-metadata", f"{k}={v}"]
    cmd.append(str(out))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FlyError(f"ffmpeg failed: {r.stderr.strip()[:300]}")
    gc.ledger_note(outputs=[str(out)])
    return {"path": str(out), "bytes": out.stat().st_size}


def web_copy(frames_dir: Path, mp4: Path, fps: float, meta: dict, cap_mb: float = WEB_MB) -> dict | None:
    """A `<stem>_web.mp4` beside an MP4 over `cap_mb`: the same frames at CRF 26, then 28, 30 and 32, until one is under the cap. None when
    the MP4 is already under it (or the cap is 0)."""
    gc.ledger_start_lazy("flythrough.web_copy")
    if not cap_mb or mp4.stat().st_size <= cap_mb * 1e6:
        return None
    out = mp4.with_name(mp4.stem + "_web.mp4")
    r = None
    for crf in WEB_CRFS:
        r = encode(frames_dir, out, fps, meta, crf=crf)
        r["crf"] = crf
        if r["bytes"] <= cap_mb * 1e6:
            break
    return r


def write_gif(frames_dir: Path, out: Path, fps: float, n: int, comment: str = "") -> dict:
    from PIL import Image
    ims = [Image.open(frames_dir / f"frame_{i:05d}.png").convert("RGB") for i in range(n)]
    pal = [im.quantize(256) for im in ims]
    pal[0].save(out, save_all=True, append_images=pal[1:], duration=int(round(1000 / fps)), loop=0, comment=comment.encode("utf-8"))
    return {"path": str(out), "bytes": out.stat().st_size}


# ------------------------------------------------------------------------------------------------------------------- run
def plan(n_frames: int, sec_per_frame: float | None) -> dict:
    est = None if sec_per_frame is None else n_frames * sec_per_frame
    return {"frames": n_frames, "sec_per_frame": sec_per_frame, "est_seconds": est,
            "line": f"{n_frames} frames" + (f", about {sec_per_frame:.1f} s a frame: {est / 60:.0f} minutes" if est else "")}


def run(page_html, out_dir, **kw) -> dict:
    """The flythrough (see _run) as a deliverable of kind video.flythrough (video.timelapse for a page's time slider). 5.24.0 (spec
    one-contract W2, W5, W6): a video flown over a built page keeps the page's contract. The page's own record gives it the map's
    BLOCK and WARN findings, the checks that ran and the deviations its build put back; the MP4 is read back; the terms register and the
    provenance record are written beside it from the page's; one result record is written by deliver.finish; and the HUD's words are set
    in the page's style pack's faces."""
    global _HUD_STYLE
    import animate
    import made
    had = _HUD_STYLE
    side = made.sidecar_of(page_html)
    try:
        _HUD_STYLE = animate._style_of(((json.loads(side.read_text(encoding="utf-8")).get("style") or {}).get("pack")) if side else None)
    except (OSError, ValueError):
        _HUD_STYLE = None
    def owed(credits: str) -> list[dict]:
        """The credits the page's sources require and the video would not carry, known before the first frame is drawn."""
        import terms_register
        try:
            recs = made._once(json.loads(side.read_text(encoding="utf-8")).get("records") or []) if side else []
        except (OSError, ValueError, AttributeError):
            return []
        return [f for f in terms_register.build(recs, deliverable="video", stem=Path(page_html).stem, outputs={"video": credits or " "})[1] if f["severity"] == "BLOCK"] if recs else []
    try:
        rep = _run(page_html, out_dir, owed=owed, **kw)
    finally:
        style_, _HUD_STYLE = _HUD_STYLE, had
    if rep.get("skipped_reason") or kw.get("warmup_only"):
        rep.pop("_said", None)
        return rep                                       # nothing was made: no record
    return _finish(rep, Path(page_html), Path(out_dir), side, style_, kw)


def _finish(rep: dict, page_html: Path, out: Path, side, style_, kw: dict) -> dict:
    import deliver
    import made
    checks = deliver.Checks()
    slider = kw.get("mode") == "slider"
    kind = "video.timelapse" if slider else "video.flythrough"
    if not slider and os.environ.get("GMAP_MAKE_KIND") == "video.story":
        kind = "video.story"                             # 5.25.7 (run 16, item 48.20): a story video flown over the page from the beats' timeline
    got = made.inherit(checks, kind, page_html, what="page")
    fs = list(rep.get("findings") or [])
    checks.ran("sequence", len(fs))                      # the timeline, the credits on every frame, the page's own errors while it was flown
    fs += made.carry(got["findings"], have=fs)
    draft = kw.get("quality", "final") == "draft"
    stem = f"{page_html.stem}_{'timelapse' if slider else 'flythrough'}"
    mp4 = next((Path(f) for f in rep.get("files") or [] if str(f).endswith(".mp4") and not str(f).endswith("_web.mp4")), None)
    if mp4 is not None and rep.get("video_frames"):
        w_, h_ = (int(v) for v in rep["size"])
        fs += made.file_checks(mp4, checks=checks, size_px=(w_ - w_ % 2, h_ - h_ % 2), seconds=rep["video_frames"] / float(rep["fps"]))
    else:
        checks.skipped("output", "no MP4 was written, so there is no video file to read back")
    said = [str(x) for x in rep.pop("_said", []) if str(x).strip()]
    brand = None
    try:
        import re
        m_ = re.search(r'data-map-brand="([a-z0-9]+)"', page_html.read_text(encoding="utf-8", errors="replace")[:20000])
        brand = m_.group(1) if m_ else None
    except OSError:
        brand = None
    if brand:
        fs += made.words({"captions": said}, brand, checks=checks)
    bes = {"terms": None, "provenance": None, "findings": []}
    if rep.get("files"):
        bes = made.beside(out, stem, source_sidecar=side, shown=str(rep.get("credits") or ""), deliverable="video", title=said[0] if said else None,
                          checks=checks)
        fs += bes["findings"]
    note_f = face_note(style_)
    if note_f:
        rep.setdefault("notes", []).append(note_f)
    res = made.finish(kind, stem=stem, out_dir=out, files=rep.get("files") or [], findings=fs, checks=checks, spec_path=got["spec"], pol=got["pol"],
                      draft=draft, extra={"id": page_html.stem, "provenance": bes["provenance"], "terms": bes["terms"], "page": str(page_html),
                                          "of": got["record"], "size": rep.get("size"), "frames": rep.get("frames")},
                      why_skipped="a tilted 3D frame has no flat text layer to measure; not run by the flythrough for this video", tool="flythrough")
    rep["terms"], rep["provenance"] = bes["terms"], bes["provenance"]
    made.into_report(rep, res)
    rep["_record"] = res
    rep["ok"] = not rep["blocked"]
    return rep


def _run(page_html, out_dir, *, mode: str = "orbit", layer: str | None = None, duration: float | None = None, fps: float = 25.0, size: str = "1280x720",
         marker: str | None = None, hud_on: bool = True, quality: str = "final", resume: bool = False, gl: str = "auto", frames: int | None = None,
         title: str | None = None, warmup_only: bool = False, capture_factory=None, steady_s: float = STEADY_S, max_turn: float = MAX_TURN,
         timeline=None, poster: str | None = None, web_mb: float = WEB_MB, hooks: dict | None = None, audio=None,
         lookahead_m: float | None = None, smooth_m: float | None = None, rail_m: float | None = None, camera: str | None = None,
         legend: bool = True, owed=None) -> dict:
    """Capture, composite and encode. `frames` overrides duration x fps (tests). Returns the report: files, frames done and skipped, the seconds
    a frame took, the findings (MAP-OUT-013 from the read-back, MAP-OUT-020 when a credit could not be placed)."""
    import map_brand
    page_html = Path(page_html)
    out = Path(out_dir)
    why = playwright_ok() if capture_factory is None else None
    if why:
        return {"ok": False, "findings": [{"id": "MAP-OUT-013", "severity": "WARN", "message": why}], "files": [], "skipped_reason": why}
    if mode == "path" and not layer:
        raise FlyError("--path needs the line layer to follow", gc.EXIT_USAGE)
    try:                                               # 1.16.0: the timeline (story line, counters, keyframes, poster, end hold)
        duration = tlm.length(timeline, duration, 32.0, by_events=mode == "slider")
        tl = tlm.load(timeline, duration=duration)
    except (tlm.TimelineError, OSError) as ex:
        raise FlyError(f"timeline: {ex}", gc.EXIT_USAGE) from None
    if poster:
        tl["poster"] = poster
    if mode != "keyframes" and tl["keyframes"]:
        mode = "keyframes" if mode == "orbit" else mode
    if mode == "slider" and '"engine": "leaflet"' in page_html.read_text(encoding="utf-8", errors="replace")[:400000].replace('"engine":"leaflet"', '"engine": "leaflet"'):
        raise FlyError("a time-lapse of the slider is captured from a MapLibre page: build it with webmap.engine: maplibre", gc.EXIT_USAGE)
    if quality == "draft":
        wh, fps = DRAFT["size"], DRAFT["fps"]
    else:
        if size not in SIZES:
            raise FlyError(f"size {size} is not one of {', '.join(SIZES)}", gc.EXIT_USAGE)
        wh = SIZES[size]
    n = int(frames or max(2, round(duration * fps)))
    stem = f"{page_html.stem}_{'timelapse' if mode == 'slider' else 'flythrough'}{'_draft' if quality == 'draft' else ''}"
    fdir = out / f"{stem}_frames"
    fdir.mkdir(parents=True, exist_ok=True)
    man_p = fdir / "manifest.json"
    man = json.loads(man_p.read_text(encoding="utf-8")) if (resume and man_p.is_file()) else {}
    cap = (capture_factory or Capture)(page_html, wh, gl=gl, **({"hooks": hooks} if hooks else {}))
    findings: list[dict] = []
    try:
        ctx = cap.context()
        # 3.7.0 (B10): a draft's cameras are computed at the FINAL size and shifted once below; computing them at the draft's
        # own pixels and then shifting again framed three times the final's area.
        cam_size = SIZES[size] if (quality == "draft" and size in SIZES) else wh
        la, sm, rm = camera_distances(camera, lookahead_m, smooth_m, rail_m)          # 3.7.0 (B11): how close the path camera rides
        cams = with_periods(cameras(mode, n, ctx, size=cam_size, layer=layer, fps=fps, steady_s=steady_s, max_turn=max_turn, tl=tl,
                                    lookahead_m=la, smooth_m=sm, rail_m=rm), mode, ctx, layer)
        cams = with_layers(cams, mode, ctx)
        notes = []
        if quality == "draft" and size in SIZES and SIZES[size][0] != wh[0]:
            # 1.19.0: page zooms are in pixels, so the 640 px draft framed twice the area of the 1280 px final and looked
            # right where the final was too wide. The draft is drawn at the final's field of view, scaled down.
            dz = math.log2(wh[0] / float(SIZES[size][0]))
            cams = [({**c, "zoom": float(c["zoom"]) + dz} if isinstance(c.get("zoom"), (int, float)) else c) for c in cams]
            notes.append(f"draft: zooms {dz:+.0f} so the {wh[0]} px draft shows the {SIZES[size][0]} px final's field of view")
        date_text = date_line(tl, str(ctx["cfg"].get("locale") or "en-US"))
        if hooks and hooks.get("frame"):
            cams = [{**c, "t": round(i / fps, 4)} for i, c in enumerate(cams)]
        if tl.get("grow"):                               # 1.19.0: the layer's blocks rise through their moments
            gd = next((d for d in (ctx["cfg"].get("layers") or []) if d.get("id") == tl["grow"]["layer"]), None)
            if not gd or not gd.get("moments"):
                raise FlyError(f"timeline grow: layer '{tl['grow']['layer']}' has no moments on this page; build it with extrude.moments", gc.EXIT_USAGE)
            k = tl["grow"]["per_unit_m"] or gd.get("per_unit_m") or 1.0
            mc = gd.get("moment_classes") if tl["grow"].get("recolor", True) else None
            cams = [{**c, "grow": {**tlm.grow_at(tl, i / fps, int(gd["moments"])), "k": float(k), **({"classes": mc} if mc else {})}}
                    for i, c in enumerate(cams)]
            notes.append(f"grow: '{gd['id']}' rises through {gd['moments']} moments from {tl['grow']['start']:g} to {tl['grow']['end']:g} s at {k:g} m per unit")
        findings += tl["findings"]
        if ctx.get("can_layers") is False:
            notes.append("the page was built before 1.16.0, so the capture cannot set its layers (it starts on the first story chapter's): rebuild it")
        logo = None
        if ctx.get("logo_png"):
            import base64
            import io as _io
            from PIL import Image as _Image
            logo = _Image.open(_io.BytesIO(base64.b64decode(ctx["logo_png"].split(",", 1)[1])))
        elif tl.get("logo", True):
            notes.append("the page shows no brand logo (svg.gm-brand-logo), so the video carries none")
        font_tl = str(face_ttf(_HUD_STYLE, "title", 600))
        if any("time" in c for c in cams) and ctx.get("can_time") is False:
            notes.append("the page was built before 1.6.2, so its time slider stays where it starts: rebuild the page (webmap.py --spec) for the "
                         "course to draw in as it is flown")
        renderer = getattr(cap, "renderer", None)
        if getattr(cap, "gl", gl) == "gpu" and renderer and SOFTWARE_GL.search(renderer):
            findings.append({"id": "MAP-OUT-021", "severity": "WARN",
                             "message": f"the GPU was asked for, but Chromium drew with {renderer}: the frames are right, only slower; "
                                        "check the graphics driver, or use --gl swiftshader to say so"})
        tokens = ctx["cfg"].get("tokens") or {}
        page_layers = ctx["cfg"].get("layers") or []
        sets = [c.get("layers") for c in cams]
        forms = credit_forms(ctx.get("credits"), visibility.seen_in(page_layers, sets) if page_layers else None)
        credits = forms[0] if forms else ""
        title = title if title is not None else str(ctx.get("title") or ctx["cfg"].get("title") or "") or None
        told = video_text.told_line(ctx.get("subtitle"), mode, hud_on, tl)
        done, skipped, recomposited, times = 0, 0, 0, []
        marks = round(MARK_SCALE * min(wh) / 720.0, 3)
        frames_rec = dict(man.get("frames") or {}) if man.get("size") == list(wh) and man.get("marks") == marks else {}
        if hasattr(cap, "enlarge"):
            cap.enlarge(marks)
        upto = min(n, WARMUP) if warmup_only else n
        # 3.7.0 (B12): a frame is stored twice: as the page drew it (raw_*.png, keyed by its camera) and with the HUD on it
        # (frame_*.png, keyed by the camera and everything the HUD draws: title, credits, date, logo, timeline, size). A resume after a credit
        # changed composites the raw frames again without drawing them again; nothing old is kept by mistake.
        band_credits, band_note = fit_credits(forms, wh, tokens, title if hud_on else None, date_text if hud_on else None)   # 3.7.0 (B13)
        if band_note:
            notes.append(band_note)
            if quality == "draft" or "\n" in band_credits:
                findings.append({"id": "MAP-OUT-020", "severity": "WARN" if quality == "draft" else "INFO", "message": band_note})
        if owed is not None and not warmup_only and (due := owed(credits)):
            # the video was refused for a missing credit after 25 minutes of drawing it
            findings += due
            return {"ok": False, "frames": n, "done": 0, "skipped": 0, "files": [], "notes": notes, "findings": findings, "credits": credits, "size": list(wh), "fps": fps,
                    "_said": [title] if (title and hud_on) else []}
        keys: dict = {}                                 # a layer set -> (the key's rows, the hash of what the HUD draws with them)

        def key_of(shown):
            sid = json.dumps(shown)
            if sid not in keys:
                rows_ = video_key.rows_of(visibility.key(ctx["cfg"].get("legend"), visibility.unseen(page_layers, shown))) if (hud_on and legend) else []
                rows_ = video_key.with_water(rows_, tokens, bool(ctx.get("water")))
                keys[sid] = rows_, hud_hash(title="\n".join(x for x in (title, told) if x) or None, credits=band_credits + ("|key:" + json.dumps(rows_) if rows_ else ""), date_text=date_text,
                                            hud_on=hud_on, logo=logo, tl=tl, wh=wh, tokens=tokens)
            return keys[sid]
        from PIL import Image
        import io

        @functools.lru_cache(maxsize=None)
        def key_room(band_px: int):
            every = {json.dumps(r_): r_ for r_ in (key_of(c_.get("layers"))[0] for c_ in cams)}
            return video_key.room(tuple(wh), list(every.values()), tokens, face=str(face_ttf(_HUD_STYLE, "body", 500)),
                                  face_bold=str(face_ttf(_HUD_STYLE, "title", 700)), bottom_px=band_px)
        if hud_on and hasattr(cap, "keep_clear"):
            cap.keep_clear(hud_boxes(wh, title=title, mode=mode, credits=band_credits, tokens=tokens, date_text=date_text, key=key_room, relief=relief_line(ctx["cfg"]), told=told))
        for i in range(upto):
            cam_h = camera_hash(cams[i])
            key_rows, hud_key = key_of(cams[i].get("layers"))
            fp = fdir / f"frame_{i:05d}.png"
            rp = fdir / f"raw_{i:05d}.png"
            rec = frames_rec.get(str(i))
            rec = rec if isinstance(rec, dict) else {}
            if resume and rec.get("cam") == cam_h and rec.get("hud") == hud_key and fp.is_file():
                skipped += 1
                continue
            t0 = time.monotonic()
            if resume and rec.get("cam") == cam_h and rp.is_file():
                im = Image.open(rp).convert("RGB")
                recomposited += 1
            else:
                png = cap.frame(cams[i], bool(marker) or mode == "path")
                im = Image.open(io.BytesIO(png)).convert("RGB")
                if im.size != tuple(wh):
                    im = im.resize(wh)
                im.save(rp)
                done += 1
            lines = [told] if told else []
            if mode == "path":
                lines.append(f"{cams[i]['distance_m'] / 1000:.1f} km")
            if mode == "slider":
                labs = ((ctx["cfg"].get("time") or {}).get("labels") or [])
                if labs:
                    lines.append(str(labs[cams[i]["time"]]))
            ex_line = relief_line(ctx["cfg"])
            if ex_line:
                lines.append(ex_line)
            info = {"band_px": 0, "top_px": 0}
            if hud_on or credits:
                im, placed = hud(im, title=title if hud_on else None, lines=lines if hud_on else [], credits=band_credits, tokens=tokens, info=info,
                                 date_text=date_text if hud_on else None)
                if credits and not placed["credits"] and not any(f["id"] == "MAP-OUT-020" for f in findings):
                    findings.append({"id": "MAP-OUT-020", "severity": "WARN" if quality == "draft" else "BLOCK",
                                     "message": f"the provider credits ({credits[:80]}...) could not be placed on the frame at {wh[0]} x {wh[1]}, even as two lines "
                                                "of names; a larger size carries them" + (" (a draft is written anyway)" if quality == "draft" else "")})
            if hud_on and abs(float(cams[i].get("bearing") or 0.0)) > 0.5 or (hud_on and mode == "orbit"):
                im = north_arrow(im, float(cams[i].get("bearing") or 0.0), tokens)   # 5.25.11 (run 18, issue 54-24)
            if key_rows:                                # 5.25.7 (run 16, item 48.24): the page's key, which the capture hides
                im = video_key.draw(im, key_rows, tokens, face=str(face_ttf(_HUD_STYLE, "body", 500)), face_bold=str(face_ttf(_HUD_STYLE, "title", 700)),
                                    bottom_px=info["band_px"])
            if hud_on:                                  # 1.16.0: the logo, the story line and the counters
                im, _pl = tlm.paint(im, i / fps, tl, tokens, font_path=font_tl, logo=logo, bottom_px=info["band_px"], top_px=info["top_px"],
                                    avoid=[k_room] if (k_room := key_room(info["band_px"])) else None)
            errs = cap.errors() if hasattr(cap, "errors") else []
            if errs and not any(f.get("detail") == "maplibre" for f in findings):
                findings.append({"id": "MAP-OUT-013", "severity": "WARN", "detail": "maplibre",
                                 "message": f"the page reported an error while frame {i} was drawn (MapLibre raises a bad layer or filter as an event, so it "
                                            f"would pass silently): {errs[0][:200]}"})
            im.save(fp)
            frames_rec[str(i)] = {"cam": cam_h, "hud": hud_key}
            times.append(time.monotonic() - t0)
            if done % 10 == 0:
                man_p.write_text(json.dumps({"size": list(wh), "marks": marks, "fps": fps, "mode": mode, "frames": frames_rec}, indent=1), encoding="utf-8")
        man_p.write_text(json.dumps({"size": list(wh), "marks": marks, "fps": fps, "mode": mode, "frames": frames_rec}, indent=1), encoding="utf-8")
        spf = round(sum(times) / len(times), 2) if times else None
        if recomposited:
            notes.append(f"{recomposited} frame(s) kept as drawn and composited again: their HUD or credits changed since they were made")
        rep = {"ok": True, "frames": n, "done": done, "skipped": skipped, "recomposited": recomposited, "sec_per_frame": spf, "gl": getattr(cap, "gl", gl), "renderer": renderer, "notes": notes, "size": list(wh), "fps": fps,
               "frames_dir": str(fdir), "files": [], "findings": findings, "credits": credits, "estimate": plan(n, spf),
               # 5.24.0 (audit L-14): the words this video adds to the page's (its title, story lines and counters), for the text and voice rules
               "_said": ([title] if (title and hud_on) else []) + ([told] if told else []) + [str(r_.get("line") or "") for r_ in tl.get("story") or []]
                        + [str(c_.get("text") or "") for c_ in tl.get("counters") or []]}
        if warmup_only:
            return rep
    finally:
        cap.close()
    if any(f["severity"] == "BLOCK" for f in findings):
        rep["ok"] = False
        return rep
    manifest = gc.build_manifest()
    import re
    m_ = re.search(r'data-map-brand="([a-z0-9]+)"', page_html.read_text(encoding="utf-8", errors="replace")[:20000])
    props = map_brand.props_for(m_.group(1), manifest, "png")["tEXt"] if m_ else {}
    comment = "; ".join(f"{k}: {v}" for k, v in props.items() if k in ("Author", "Accreditation", "BrandPack", "Software"))
    meta = {"title": title or stem, "comment": comment, "copyright": props.get("Author", ""), "artist": props.get("Author", "")}
    rep["accreditation"] = bool(comment)
    mp4 = out / f"{stem}.mp4"
    seq_dir, n_out = tlm.assemble(fdir, n, fps, tl)        # 1.16.0: the poster frame and the end hold
    rep["video_frames"] = n_out
    rep["poster"] = tl["poster"]
    if audio is not None:                                  # 2.0.0: the person's own recording under the video
        ap_ = Path(str(audio))
        if not ap_.is_file() or ap_.suffix.lower() not in AUDIO_TYPES:
            raise FlyError(f"--audio needs a sound file of your own ({', '.join(AUDIO_TYPES)}); {ap_.name} is not one", gc.EXIT_USAGE)
        rep["audio"] = ap_.name
        rep["notes"].append(f"sound: {ap_.name} laid under the video from its first frame (cut at the last frame, {n_out / fps:.1f} s); the caption "
                            "files carry the same words for a player without sound")
    try:
        rep["files"].append(encode(seq_dir, mp4, fps, meta, audio=audio, seconds=n_out / fps)["path"])
        rep["files"] += tlm.write_captions(tl, out, stem, fps)            # 2.0.0: <stem>.srt and <stem>.vtt when the timeline has a story line
        if quality == "final":                               # (the MP4 is read back by the shared finish, 5.24.0)
            wc = web_copy(seq_dir, mp4, fps, meta, web_mb)
            if wc:
                rep["files"].append(wc["path"])
                rep["notes"].append(f"the MP4 is {mp4.stat().st_size / 1e6:.1f} MB, over {web_mb:g} MB: a web copy at CRF {wc['crf']} is "
                                    f"{wc['bytes'] / 1e6:.1f} MB ({Path(wc['path']).name}) for an artifact or a post")
    except FlyError as ex:
        rep["findings"].append({"id": "MAP-OUT-013", "severity": "WARN", "message": str(ex)})
    if n_out / fps <= GIF_MAX_S:
        rep["files"].append(write_gif(seq_dir, out / f"{stem}.gif", fps, n_out, comment)["path"])
    rep["ok"] = not any(f["severity"] == "BLOCK" for f in rep["findings"])
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("page")
    ap.add_argument("--out", required=True)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--path")
    g.add_argument("--chapters", action="store_true")
    g.add_argument("--orbit", action="store_true")
    g.add_argument("--slider", action="store_true", help="1.14.0: a time-lapse of the page's time slider from its own view")
    g.add_argument("--keyframes", metavar="CAM.yaml", help="1.16.0: fly the camera keyframes of a timeline file (free camera, fov, pitch to 115)")
    ap.add_argument("--duration", type=float, help="seconds before the last frame is held (default: the timeline's own last moment, else 32)")
    ap.add_argument("--fps", type=float, default=25.0)
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--marker")
    ap.add_argument("--hud", choices=("on", "off"), default="on")
    ap.add_argument("--legend", choices=("on", "off"), default="on", help="5.25.7: the page's key, drawn bottom right (the capture hides the page's panels)")
    ap.add_argument("--quality", choices=("draft", "final"), default="draft")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--gl", choices=("auto", *GL_ARGS), default="auto", help="auto: the GPU on Windows and macOS, Mesa llvmpipe on Linux")
    ap.add_argument("--steady", type=float, default=STEADY_S, help="seconds the path camera is averaged over (0: follow every bend)")
    ap.add_argument("--max-turn", type=float, default=MAX_TURN, help="the path camera turns at most this many degrees a second")
    ap.add_argument("--warmup", action="store_true", help="capture the first 10 frames and report the seconds a frame takes")
    ap.add_argument("--timeline", help="1.16.0: a timeline (YAML or JSON): keyframes, story line, counters, poster, end hold (timeline.py)")
    ap.add_argument("--poster", choices=("first", "last", "none"), help="1.16.0: open the video on a held first or last frame")
    ap.add_argument("--on-ready", metavar="READY.js", help="1.19.0: JavaScript run once the page has settled (map is the MapLibre map): add a layer that stays")
    ap.add_argument("--on-frame", metavar="FRAME.js", help="1.19.0: JavaScript run before each frame (map, cam: the frame's camera, its t in cam.t)")
    ap.add_argument("--web-mb", type=float, default=WEB_MB, help="1.19.0: a final MP4 over this many MB also gets a _web.mp4 copy under it (0: none)")
    ap.add_argument("--audio", metavar="FILE", help="2.0.0: your own narration or sound file (mp3, m4a, wav ...), laid under the video from its first frame")
    ap.add_argument("--camera", choices=("street", "neighbourhood", "city"), help="3.7.0 (B11): how close the path camera rides (900, 1,500 or 4,000 m ahead)")
    ap.add_argument("--lookahead-m", type=float, help="3.7.0: metres ahead the path camera keeps in view (default 1,500)")
    ap.add_argument("--smooth-m", type=float, help="3.7.0: metres the line is smoothed over (default 400)")
    ap.add_argument("--rail-m", type=float, help="3.7.0: metres the camera's rail is averaged over (default the larger of the two)")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    mode = "path" if a.path else "chapters" if a.chapters else "slider" if a.slider else "keyframes" if a.keyframes else "orbit"
    try:
        rep = run(a.page, a.out, mode=mode, layer=a.path, duration=a.duration, fps=a.fps, size=a.size, marker=a.marker, hud_on=a.hud == "on",
                  quality=a.quality, resume=a.resume, gl=a.gl, warmup_only=a.warmup, steady_s=a.steady, max_turn=a.max_turn,
                  timeline=a.timeline or a.keyframes, poster=a.poster, web_mb=a.web_mb, audio=a.audio, camera=a.camera,
                  lookahead_m=a.lookahead_m, smooth_m=a.smooth_m, rail_m=a.rail_m, legend=a.legend == "on",
                  hooks={k: Path(v).read_text(encoding="utf-8") for k, v in (("ready", a.on_ready), ("frame", a.on_frame)) if v} or None)
    except FlyError as ex:
        print(f"flythrough: {ex}", file=sys.stderr)
        return ex.code
    if a.warmup:
        # 5.25.10 (run day 18, issue 54-25): the warm-up said only "Nothing was made"; it reports the frames and the seconds a frame takes
        est = rep.get("estimate") or plan(int(rep.get("frames") or 0), rep.get("sec_per_frame"))
        spf = est.get("sec_per_frame")
        print(f"warm-up: {int(rep.get('done') or 0)} "
              f"frame(s) drawn; the video has {est['frames']} frames"
              + (f", about {spf:.1f} s a frame here: about {max(1, round(est['est_seconds'] / 60))} minute(s) in all" if spf else
                 ", and the seconds a frame takes could not be measured")
              + f" ({rep.get('gl') or 'auto'} GL). Nothing was written: run again without --warmup to make the video.")
        return gc.EXIT_OK if rep.get("ok", True) else gc.EXIT_LINT
    made.say(rep, rep.get("_record"), digest=a.digest)
    return gc.EXIT_OK if rep.get("ok") else gc.EXIT_LINT


if __name__ == "__main__":
    sys.exit(main())
