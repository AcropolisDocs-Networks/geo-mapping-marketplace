#!/usr/bin/env python3
"""events_anim: an event-timeline video over a branded map (1.14.0).

    map_export.py --events MAP.yaml --layer QUAKES --out DIR [--time-field FIELD] [--highlight FIELD=VALUE | --highlight FIELD>=NUMBER]
                  [--size slide|square|portrait] [--duration 30] [--fps 25] [--intro 2] [--counter "M7+ near a cable: {hl} of {n}"]
                  [--quality draft|final]

The map is built once by the plugin at the video's size, with everything the MapSpec draws except the event layer, which stays in the legend
(legend.only): title, legend, credits, locator, logo as on any map. Then the events play over it in time order, at the time each happened
(the run is linear in time from the first event to the last, after `intro` seconds of the map alone):

  pop      each event appears with a short grow-and-settle, in its layer's colour, and stays
  ripple   an event that meets the highlight (a column's value, or a number at or above a threshold) appears in the brand's danger colour
           with two rings that spread and fade, and stays in that colour
  counter  a running count in the lower left, over a halo: "{n}" events so far, "{hl}" highlighted, "{date}" the time reached

1.16.0 (6 and 7): `--timeline T.yaml` (timeline.py) adds the story line, counters (a year, a scale), the poster frame and the end
hold, and `features:` per-feature events on a polygon layer of the map (show, hide, fade, lift, drift, settle, recolor): that layer is keyed in
the legend only and drawn frame by frame from its state, each piece moved, turned and scaled about its own centre, a lifted piece over a soft
shadow. Its labels (`label_field`) are drawn upright, at one size and with a halo wherever the piece goes. Pieces that end the video on top of
each other are MAP-OUT-027 (WARN). `--layer` is optional: with only a timeline it is a story video over the map (`map_export.py --story`).

The overlay is placed with the build report's `map_window` (the map's extent in its own CRS and the rectangle in millimetres it fills), the hook
any custom overlay can use (docs: export-animation-profile). Points are drawn at twice the size and reduced, so their edges are smooth. Frames are
numbered PNGs; the MP4 is H.264 through ffmpeg, as the other exports. The accreditation goes into the MP4 metadata, never into a frame.

5.22.0 (run a test map, item 23): a run that is cut off (a shell that gives each call 180 s) is run again with the same command and goes on where it
stopped: the frames already drawn are kept in <out>/<stem>_frames (each written whole, then renamed), resume.json there records what they were
drawn from (the map's picture, the events and the options), and a run whose record matches draws only the frames still missing, then encodes.
`--budget-s 150` (or GMAP_CALL_BUDGET_S) stops a run on its own before that limit, with the frames so far kept and "run it again" said.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402
import limits  # noqa: E402
import reader_words  # noqa: E402
import timeline as tlm  # noqa: E402
import video_text  # noqa: E402
import geom as gk  # noqa: E402
import video_key  # noqa: E402
from display import edges, over, symbols  # noqa: E402

POP_S = 0.35                 # seconds an event takes to grow in
RING = limits.get("video_ring_radii")      # that ring's radius, in radii of the event's dot
RIPPLE_S = 1.6               # seconds a highlighted event's rings take to spread and fade, and any new event keeps the one that sets it apart
RIPPLE_RINGS = 2
SS = 2                       # supersampling of the overlay
DRAFT = {"fps": 12.5, "scale": 0.5}
EVENT_LOOK = ("color", "mm", "rank", "strength")       # what display.symbols.each_point says of an event
# what draws over the map's picture: a change in one of these draws the frames again; the map itself is in the key as its pixels
FRAME_CODE = ("animate", "chart_symbols", "display.over", "display.symbols", "events_anim", "flythrough", "geo_locale", "geom", "glow", "heat_anim", "motion",
              "reader_words", "reveal", "timeline", "video_key", "video_text")
RESUME_FILE = "resume.json"  # 5.22.0: beside the frames, what they were drawn from (resume_key)
ENCODE_S_PER_FRAME = 0.02    # a generous guess of the encode's time per frame, so a budgeted run leaves the encode to the next call


FLOW_CLEAR = 0.012                   # 5.25.16: the room a chart's panel leaves each side of the flow it describes, of the frame's height
LEGEND_EDGE_MM = 0.4                 # 5.25.16: how far past the legend's rect its edge line reaches


class EventsError(RuntimeError):
    def __init__(self, msg: str, code: int = gc.EXIT_USAGE):
        super().__init__(msg)
        self.code = code


def parse_highlight(text: str | None):
    """FIELD=VALUE (string match), FIELD>=NUMBER or FIELD<=NUMBER -> a test on a row, or None."""
    if not text:
        return None
    m = re.match(r"^\s*([^=<>]+?)\s*(>=|<=|=)\s*(.+?)\s*$", text)
    if not m:
        raise EventsError(f"--highlight is FIELD=VALUE, FIELD>=NUMBER or FIELD<=NUMBER, not '{text}'")
    col, op, val = m.group(1), m.group(2), m.group(3)
    if op == "=":
        return col, lambda v: str(v).strip().lower() == val.strip().lower()
    num = float(val)
    return col, (lambda v: _num(v) is not None and _num(v) >= num) if op == ">=" else (lambda v: _num(v) is not None and _num(v) <= num)


def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def event_times(values) -> tuple[list[float], str]:
    """Each event's time as a number on one axis (seconds for dates, the value itself for numbers) and its kind ('date' or 'number')."""
    import pandas as pd
    nums = [_num(v) for v in values]
    if all(n is not None for n in nums) and not all(isinstance(v, str) for v in values):
        return [float(n) for n in nums], "number"
    ts = pd.to_datetime(pd.Series(list(values), dtype="object"), errors="coerce", utc=True, format="mixed")
    if ts.isna().all():
        raise EventsError("the time field holds neither dates nor numbers")
    return [float(t.timestamp()) if not pd.isna(t) else float("nan") for t in ts], "date"


def appear_frames(times: list[float], n_frames: int, intro_frames: int) -> list[int]:
    """The frame each event appears at: linear in time from the first event (after the intro) to the last (a few frames before the end)."""
    ok = [t for t in times if t == t]
    if not ok:
        return [-1] * len(times)
    t0, t1 = min(ok), max(ok)
    span = max(t1 - t0, 1e-9)
    last = max(intro_frames, n_frames - max(2, n_frames // 12))
    return [-1 if t != t else intro_frames + round((t - t0) / span * (last - intro_frames)) for t in times]


def clock_frames(times: list[float], clock, fps: float, n_frames: int) -> tuple[list[int], int]:
    """The frame each event appears at under a timeline's clock (real time to video time), and how many come after the last frame."""
    import timeline as tlm
    app = [-1 if t != t else max(0, round(tlm.to_video(clock, t) * fps)) for t in times]
    app = [n_frames - 1 if f == n_frames else f for f in app]      # the clock's own last moment is the last frame, not the one after it
    timed = [f for f in app if f >= 0]
    late = sum(1 for f in timed if f >= n_frames)
    if timed and late == len(timed) or len({f for f in timed}) == 1 and len({t for t in times if t == t}) > 1:
        raise EventsError("no event moves under the timeline's clock: its real times and the layer's time field are not the same kind of time "
                          "(dates against numbers), or do not overlap")
    return app, late


def as_keyed(plan, l, class_field) -> dict:
    """{colours, opacity} a layer's features come in with when the timeline names none: what its key shows, class by class."""
    if not class_field or not symbols.classed(l) or str(class_field) != str(l.value_field) or len(l.cls.assigned) != len(l.gdf):
        return {}
    marks = symbols.marks(plan, l)
    of = dict(zip(l.gdf[class_field].astype(str), l.cls.assigned, strict=True))
    look = {name: marks[int(ci)] for name, ci in of.items() if int(ci) in marks and str(marks[int(ci)].fill or "").startswith("#")}
    return {"colours": {name: m.fill for name, m in look.items()}, "opacity": min((m.opacity * m.strength for m in look.values()), default=1.0)} if look else {}


def to_px(x, y, win: dict, px_per_mm: float):
    """A point in the map's CRS to page pixels, through the build report's map_window (extent in the CRS, the rect it fills in millimetres)."""
    ex0, ey0, ex1, ey1 = win["extent"]
    rx0, ry0, rx1, ry1 = win["rect_mm"]
    mx = rx0 + (x - ex0) / (ex1 - ex0) * (rx1 - rx0)
    my = ry0 + (ey1 - y) / (ey1 - ey0) * (ry1 - ry0)
    return mx * px_per_mm, my * px_per_mm


def _ease_pop(f: float) -> float:
    """0 to 1 with a small overshoot (back-out), so an event lands rather than fades in."""
    f = min(max(f, 0.0), 1.0)
    s = 1.70158
    f -= 1.0
    return f * f * ((s + 1) * f + s) + 1.0


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def own_size(spec_path) -> str:
    """The video's shape when none is asked for: that of the map's own template, a slide for any other sheet."""
    import animate
    own = str(gc.load_mapspec(spec_path).get("template") or "")
    return next((k for k, v in animate.SIZES.items() if v["template"] == own), "slide")


COUNTER_LINE = limits.get("counter_line_height")           # from one line of the running count to the next, in its size


def counter_xy(report: dict, ppm: float, size, font_px: int) -> tuple[int, int]:
    """Where the counter's text starts: just above the logo (lower left, the default corner), in the map; else 3 percent in from the lower left."""
    ov = (report or {}).get("overlays") or {}
    logo = (ov.get("logo") or {}).get("rect_mm")
    if logo:
        return round(logo[0] * ppm), max(0, round(logo[1] * ppm - font_px * 1.6))
    w, h = size
    return round(w * 0.03), round(h * 0.86)


def counter_set(counter: str, face: str, size: int, at: tuple, report: dict, ppm: float, frame, width) -> tuple:
    """The running count as it fits: on one line up to the first element beside it (the legend, the north arrow, the locator) or the frame's edge,
    else on two, in smaller type where even those are too long. `width(words, font)`: the widest the words get. -> (words, font, where they start)."""
    from PIL import ImageFont
    font = ImageFont.truetype(face, size)
    words = str(counter).split(" ")

    def room(lines):
        top, foot = at[1] - (lines - 1) * COUNTER_LINE * font.size, at[1] + font.size * 1.3
        beside = [o["rect_mm"][0] * ppm for k, o in ((report or {}).get("overlays") or {}).items() if k != "logo" and o and o.get("rect_mm")
                  and o["rect_mm"][1] * ppm < foot and o["rect_mm"][3] * ppm > top and o["rect_mm"][0] * ppm > at[0] + font.size]
        return min([*beside, frame[2]]) - font.size * 0.4 - at[0]
    if width(counter, font) <= room(1) or len(words) < 3:
        return counter, font, at
    i = min(range(1, len(words)), key=lambda c: max(width(" ".join(words[:c]), font), width(" ".join(words[c:]), font)))
    two = " ".join(words[:i]) + "\n" + " ".join(words[i:])
    while width(two, font) > room(2) and font.size > 0.6 * size:
        font = ImageFont.truetype(face, font.size - 1)
    return two, font, (at[0], round(at[1] - COUNTER_LINE * font.size))


def counter_box(counter: str, font, at: tuple, wide: float) -> list:
    """The room the running count takes, in pixels."""
    return [at[0] - 4, at[1] - 4, at[0] + wide + 4, at[1] + font.size * (1.3 + COUNTER_LINE * counter.count("\n"))]


def date_formatter(kind: str, times: list[float], date_format: str | None = None, plan=None):
    """5.20.0 (run day 1, item 3): the counter's {date}. A yearly series given as numbers (1978, 1979, ...) printed "1,978"; it is the year
    now, and so is a series of dates that all fall on the first of January ("1978-01-01"); dates all on the first of a month print the month
    and year; other dates the map's own date style. `date_format` (strftime, e.g. %Y or "%b %Y") says it for a date series; for a number
    series %Y (or "year") prints the whole number as a year."""
    import datetime as dt
    ok = [t for t in times if t == t]
    if kind == "number":
        yearly = bool(ok) and all(float(t).is_integer() and 1000 <= t <= 2999 for t in ok)
        if (date_format and ("%Y" in date_format or date_format.lower() == "year")) or (yearly and not date_format):
            return lambda v: f"{int(round(v))}"
        return lambda v: f"{v:,.6g}"
    def day(v):
        return dt.datetime.fromtimestamp(v, dt.timezone.utc)
    if date_format:
        return lambda v: day(v).strftime(date_format)
    ds = [day(t) for t in ok]
    if ds and all(d.month == 1 and d.day == 1 and d.hour == 0 and d.minute == 0 for d in ds):
        return lambda v: f"{day(v).year}"
    if ds and all(d.day == 1 and d.hour == 0 and d.minute == 0 for d in ds):
        return lambda v: day(v).strftime("%B %Y")
    import geo_locale as gl
    return lambda v: gl.plan_date_text(plan, day(v).date())


def names_layer(plan, px: tuple[int, int]):
    """5.20.0 (run day 1, item 3): the base map's names and data labels alone on a see-through sheet the frame's size, drawn again over the
    event dots where a dot falls on one (CIUDAD DE MÉXICO and CAIRO were hidden under the dots). None when the map has no names."""
    import io
    from PIL import Image
    import map_export as mx
    import views_anim as va
    svg, dpi = getattr(plan, "_base_svg", None), getattr(plan, "_base_dpi", None)
    if not svg or not dpi:
        return None
    _b, names_svg, names = va.split_names(svg)
    if not names:
        return None
    # 5.25.17 (run 24, item 72): drawn at twice the size and brought down: at a frame's own dpi pdfium cut the left edge off some first letters
    # (the C of COLORADO, the D of Denton), which four readers of the tornado video saw
    k = 2 if 2 * float(dpi) <= mx.MAX_DPI and 2 * px[0] <= 8192 else 1
    im = Image.open(io.BytesIO(mx.rasterize(mx.to_pdf_bytes(names_svg, "names"), k * float(dpi), names_svg, alpha=True))).convert("RGBA")
    if k > 1:
        im = im.convert("RGBa").resize((round(im.width / k), round(im.height / k)), Image.LANCZOS).convert("RGBA")
    if abs(im.width - px[0]) > 2:                        # drawn at the 72 dpi floor: scaled to the frame's pixels, as the base was
        im = im.resize((px[0], round(im.height * px[0] / im.width)), Image.LANCZOS)
    out = Image.new("RGBA", tuple(px), (0, 0, 0, 0))
    out.paste(im.crop((0, 0, min(px[0], im.width), min(px[1], im.height))), (0, 0))
    return out


def named_over(im, before, names):
    """The frame `im` with the map's names (`names`, names_layer) over what has been drawn since `before`: a reveal's cells hid Islington and Romford."""
    from PIL import ImageChops
    if names is None:
        return im
    im = im.convert("RGBA")
    changed = ImageChops.difference(im.convert("RGB"), before.convert("RGB")).convert("L").point(lambda v: 255 if v > 2 else 0)
    top = names.copy()
    top.putalpha(ImageChops.multiply(names.getchannel("A"), changed))
    im.alpha_composite(top)
    return im.convert("RGB")


def highlight_label(text: str) -> str:
    """The legend row for --highlight: "Magnitude 6 and above" for mag>=6, "Status: closed" for status=closed."""
    m = re.match(r"^\s*([^<>=]+?)\s*(>=|<=|=)\s*(.+?)\s*$", str(text or ""))
    if not m:
        return "Highlighted"
    import webmap
    f, op, v = webmap.field_label(m.group(1).strip()), m.group(2), m.group(3)      # 5.29.0 (first pass 23-44): "Magnitude 7 and above", not the column's "mag"
    return f"{f} {v} and above" if op == ">=" else f"{f} {v} and below" if op == "<=" else f"{f}: {v}"


def in_frame(px, win: dict, px_per_mm: float) -> bool:
    """5.21.7 (run day 8): True when a pixel lies inside the map frame (win["rect_mm"]); events outside it would sit on the credits."""
    rect = win.get("rect_mm")
    if not rect:
        return True
    x0, y0, x1, y1 = [v * px_per_mm for v in rect]
    return x0 - 0.5 <= px[0] <= x1 + 0.5 and y0 - 0.5 <= px[1] <= y1 + 0.5


def lone_rings(events: list[dict], r_px: float, span: int) -> None:
    """The ring round a new event tells it from those already there. Where a good part of those that come together (within `span` frames) would have rings
    that touch, they are a net over the dots and none is drawn: hundreds of aftershocks lost their sizes and shades under it."""
    import shapely
    steps: dict[int, list[dict]] = {}
    for e in events:
        if e.get("fresh") and e["frame"] >= 0:
            steps.setdefault(e["frame"] // span, []).append(e)
    for new in steps.values():
        if len(new) <= limits.get("video_rings_touch_few"):
            continue
        at = shapely.points([e["px"] for e in new])
        r = [RING * max(e.get("r", r_px), r_px) for e in new]
        (one, other), far = shapely.STRtree(at).query_nearest(at, exclusive=True, return_distance=True, all_matches=False)
        touch = sum(d < r[i] + r[k] for i, k, d in zip(one, other, far, strict=True))
        if touch > max(limits.get("video_rings_touch_few"), limits.get("points_few_touch_max") * len(new)):
            for e in new:
                e["fresh"] = False


def draw_frame(base, events: list[dict], k: int, fps: float, *, r_px: float, colours: dict, counter: str | None, font, date_text,
               at: tuple[int, int] | None = None, flash_n: int | None = None, fields: dict | None = None, names=None, ppm: float | None = None,
               glow: dict | None = None) -> "object":
    """One frame: the base map, every event that has appeared by frame k (popping, rippling or settled), and the counter. 2.1.0: with
    `flash_n` an event is drawn only for its first flash_n frames, fading out (the settle trail: what stays is the heat under it); `fields`
    are more values for the counter's text ({period}). 5.20.0: `names` (names_layer) are drawn again over the dots, where there are dots."""
    from PIL import Image, ImageChops
    w, h = base.size
    events = sorted(events, key=lambda e: (e["hl"], e.get("rank", 0)))       # the sheet's order; events of one symbol stay in the order of time
    over = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = video_text.pen(over)
    pop_n, rip_n = max(1, round(POP_S * fps)), max(1, round(RIPPLE_S * fps))
    ppm_ss = ppm * SS if ppm else None                 # 5.23.0: pixels per mm of the supersampled overlay (a chart's size is in mm)
    n = hl = 0
    reached = None
    for e in events:
        a = e["frame"]
        if a < 0 or a > k:
            continue
        n += 1
        hl += 1 if e["hl"] else 0
        reached = e["t"] if reached is None or e["t"] > reached else reached
        x, y = e["px"][0] * SS, e["px"][1] * SS
        age = k - a
        if flash_n and age >= flash_n:
            continue
        fade = 1.0 - age / flash_n if flash_n else 1.0
        col = colours["hl"] if e["hl"] else (e.get("colour") or colours["event"])
        if e["hl"] and age < rip_n:
            for j in range(RIPPLE_RINGS):
                f = age / rip_n - j * 0.25
                if 0 <= f <= 1:
                    rr = max(e.get("r", r_px), r_px) * SS * (1.5 + 5.0 * f)
                    alpha = int(220 * (1 - f) * fade)
                    d.ellipse([x - rr, y - rr, x + rr, y + rr], outline=(*col, alpha), width=max(1, round(SS * 1.6)))
        elif e.get("fresh") and age < rip_n and not e.get("chart"):
            rr = max(e.get("r", r_px), r_px) * SS * RING
            d.ellipse([x - rr, y - rr, x + rr, y + rr], outline=(*col, int(200 * (1 - age / rip_n) * fade)), width=max(1, round(SS * 1.2)))
        scale = _ease_pop(age / pop_n) if age < pop_n else 1.0
        if e.get("chart") and ppm_ss:
            import chart_symbols                   # 5.23.0 (map-types spec T2): the chart grows from nothing over its pop, as its total
            chart_symbols.draw_pil(d, e["chart"], x, y, ppm_ss, min(1.0, max(0.0, scale)), alpha=int(235 * fade))
            continue
        if e.get("new") and age < rip_n and not e["hl"]:       # what has just come is dark and takes its colour: a wave is seen, not only told
            col = tuple(round(b + (a_ - b) * (1 - age / rip_n)) for a_, b in zip(colours["ink"], col, strict=False))
        rr = e.get("r", r_px) * SS * (1.4 if e["hl"] else 1.0) * scale
        if rr > 0 and glow:                              # 5.23.0 (map-types spec T4): the map's glow, as soft rings under the dot
            import glow as glow_mod
            glow_mod.draw_video_glow(d, x, y, rr, col, glow, fade * scale, SS)
        if rr > 0:
            d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=(*col, int(255 * e.get("strength", 1.0) * fade)), outline=(*colours["edge"], int(255 * fade)),
                      width=max(1, round(SS * 0.6)))
    im = base.copy().convert("RGBA")
    import motion
    part, at_ = motion._shrunk(over, (w, h), ss=SS)          # 5.25.16: only the drawn part; a frame with no events shrank an empty picture
    if part is not None:
        im.alpha_composite(part, at_)
    if names is not None and n:
        top = names.copy()
        drawn = Image.new("L", (w, h), 0)                    # the dots' own alpha at the frame's size
        if part is not None:
            drawn.paste(part.getchannel("A"), at_)
        top.putalpha(ImageChops.multiply(names.getchannel("A"), drawn.point(lambda v: 255 if v > 8 else 0)))
        im.alpha_composite(top)
    if counter and not (reached is None and "{date}" in counter):       # 5.29.0 (first pass 23-45): "0 of 0 by" before the first event
        text = counted(counter, n).format(**{"n": f"{n:,}", "hl": f"{hl:,}", "date": date_text(reached) if reached is not None else "", "period": "",
                                             **(fields or {})})
        dd = video_text.pen(im)
        tx, ty = at or (round(w * 0.03), round(h * 0.86))       # 1.14.0: above the logo, never over it
        for i, line in enumerate(text.split("\n")):
            dd.text((tx, ty + i * COUNTER_LINE * font.size), line, font=font, fill=(*colours["ink"], 255), stroke_width=max(2, round(font.size * 0.14)), stroke_fill=(*colours["halo"], 255))
    return im.convert("RGB")


def _token(tokens: dict, ref):
    """A colour from a brand token path (status.danger, emphasis, categorical.3) or a hex string."""
    if ref is None:
        return None
    r = str(ref).lstrip("@").replace("brand.", "", 1)
    if re.fullmatch(r"#?[0-9a-fA-F]{6}", r):
        return "#" + r.lstrip("#")
    cur = tokens
    for part in r.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise EventsError(f"colour '{ref}' is neither a hex colour nor a brand token")
    return cur


def stands(feats) -> bool:
    """Whether a timeline's pieces come, go and change where they stand: then the map's names lie over them, as on the sheet. Pieces that travel pass over the names."""
    return bool(feats) and not feats.get("label_field") and not {e["action"] for e in feats["events"]} & {"lift", "drift", "settle"}


def piece_looks(plan, l) -> dict:
    """{row: the mark its class wears}: a video of a classed layer drew every piece in the layer's one placeholder colour, the land's own, under a key of nine."""
    if not symbols.classed(l) or len(l.cls.assigned) != len(l.gdf):
        return {}
    marks = symbols.marks(plan, l)
    return {i: marks[int(ci)] for i, ci in enumerate(l.cls.assigned) if int(ci) in marks and str(marks[int(ci)].fill or "").startswith("#")}


class Pieces:
    """1.16.0: a polygon layer drawn frame by frame from the timeline's feature events (timeline.feature_state): each piece moved (mm), turned
    and scaled about its centre, faded, recoloured, a lifted piece over a soft shadow; its label upright, one size, haloed, on top."""

    def __init__(self, lp, feats: dict, win: dict, ppm: float, size, tokens: dict, *, font_path: str, looks: dict | None = None):
        from PIL import ImageFont
        g = lp.gdf.reset_index(drop=True)
        idf = feats.get("id_field")
        if idf and idf not in g.columns:
            raise EventsError(f"features.id_field '{idf}' is not a column of '{feats['layer']}'")
        self.ids = [str(v) for v in (g[idf] if idf else range(len(g)))]
        rows = [{k: v for k, v in r.items() if k != g.geometry.name} for r in g.to_dict("records")]
        self.targets = tlm.resolve_targets(feats, rows, self.ids)
        for e, tg in zip(feats["events"], self.targets):
            if not tg:
                raise EventsError(f"the feature event at {e['t']:g} s ({e['action']}) matches no feature of '{feats['layer']}'")
        self.feats, self.ppm, self.size, self.tokens = feats, ppm, size, tokens
        self.edge = (lp.stroke if lp.stroke and lp.stroke != "none" else tokens.get("background"))
        # as the sheet draws it: no edge where none was asked for, and one finer than a pixel as faint as it is fine
        asked_none = (getattr(lp, "symbol", None) or {}).get("stroke_width") == 0
        w = 0.0 if asked_none else (edges.of(lp)["mm"] if getattr(lp, "across_mm", None) else float(lp.stroke_w_mm or 0.15)) * ppm
        self.edge_w, self.edge_a = max(1, round(w)), min(1.0, w)
        looks = looks or {}                                    # {row: mark}: a classed layer's pieces in their classes' colours, as its key shows them
        self.fills = [looks[i].fill if i in looks else lp.fill or tokens.get("emphasis") for i in range(len(rows))]
        self.strengths = [looks[i].opacity * looks[i].strength if i in looks else float(getattr(lp, "fill_opacity", 1.0) or 1.0) for i in range(len(rows))]
        lf = feats.get("label_field")
        self.labels = [str(r.get(lf) or "") for r in rows] if lf else [""] * len(rows)
        self.rings, self.centres = [], []
        for geom in g.geometry:
            polys = list(getattr(geom, "geoms", [geom]))
            rs = [[[to_px(x, y, win, ppm) for x, y in p.exterior.coords]] + [[to_px(x, y, win, ppm) for x, y in r.coords] for r in p.interiors] for p in polys]
            self.rings.append(rs)
            c = geom.representative_point()
            self.centres.append(to_px(c.x, c.y, win, ppm))
        self.font = ImageFont.truetype(font_path, max(11, round(size[1] * 0.02)))
        self._static = {}

    def _xf(self, pts, c, s):
        ang = math.radians(s["rot"])
        ca, sa = math.cos(ang), math.sin(ang)
        dx, dy = s["dx"] * self.ppm, (s["dy"] - s["lift"] * tlm.LIFT_MM) * self.ppm
        out = []
        for x, y in pts:
            u, v = (x - c[0]) * s["scale"], (y - c[1]) * s["scale"]
            out.append((c[0] + u * ca - v * sa + dx, c[1] + u * sa + v * ca + dy))
        return out

    def _colour(self, s, i):
        col = _rgb(_token(self.tokens, s["colour"]) if s.get("colour") else self.fills[i])
        if s.get("_mix"):
            to, u = s["_mix"]
            c2 = _rgb(_token(self.tokens, to))
            col = tuple(round(a + (b - a) * u) for a, b in zip(col, c2))
        return col

    def _paint(self, lay, i, s, shadow: bool):
        """A piece on the sheet `lay`. Its shape is made on a mask of its own and laid on whole: a hole cut in the sheet took with it what other pieces, or
        the piece's own islands, had drawn inside it."""
        from PIL import Image
        c, off = self.centres[i], s["lift"] * tlm.LIFT_MM * 0.6 * self.ppm if shadow else 0.0
        polys = [[[(x + off, y + off * 1.4) for x, y in self._xf(r, c, s)] for r in poly] for poly in self.rings[i]]
        xs, ys = [x for p in polys for x, _y in p[0]], [y for p in polys for _x, y in p[0]]
        x0, y0 = max(0, math.floor(min(xs)) - self.edge_w), max(0, math.floor(min(ys)) - self.edge_w)
        x1, y1 = min(lay.width, math.ceil(max(xs)) + self.edge_w + 1), min(lay.height, math.ceil(max(ys)) + self.edge_w + 1)
        if x1 <= x0 or y1 <= y0:
            return
        box = (x1 - x0, y1 - y0)
        polys = [[[(x - x0, y - y0) for x, y in r] for r in p] for p in polys]
        polys.sort(key=lambda p: -abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p[0], p[0][1:] + p[0][:1]))))      # an island in a lake after the land round it

        def put(mask, colour, k):
            sheet = Image.new("RGBA", box, (*colour, 0))
            sheet.putalpha(mask.point(lambda v: round(v * k)))
            lay.alpha_composite(sheet, (x0, y0))
        mask = Image.new("L", box, 0)
        d = video_text.pen(mask)
        for p in polys:
            d.polygon(p[0], fill=255)
            for hole in p[1:]:
                d.polygon(hole, fill=0)
        if shadow:
            return put(mask, (0, 0, 0), 70 / 255 * s["lift"] * s["opacity"])
        put(mask, self._colour(s, i), self.strengths[i] * s["opacity"])
        if self.edge_a > 0:
            mask = Image.new("L", box, 0)
            d = video_text.pen(mask)
            for p in polys:
                d.line([*p[0], p[0][0]], fill=255, width=self.edge_w)
            put(mask, _rgb(self.edge), self.edge_a * s["opacity"])

    def states(self, t: float) -> dict:
        return tlm.feature_state(self.feats, self.targets, self.ids, t)

    def draw(self, base, t: float):
        from PIL import Image
        st = self.states(t)
        still = tuple(i for i, fid in enumerate(self.ids) if st[fid] == tlm.BASE)
        im = base.copy().convert("RGBA")
        if still not in self._static:                       # the pieces at rest, drawn once for each set of them
            self._static.clear()
            lay = Image.new("RGBA", im.size, (0, 0, 0, 0))
            for i in still:
                self._paint(lay, i, tlm.BASE, False)
            self._static[still] = lay
        im.alpha_composite(self._static[still])
        moving = [i for i, fid in enumerate(self.ids) if i not in set(still) and st[self.ids[i]]["opacity"] > 0.005]
        if moving:
            lay = Image.new("RGBA", im.size, (0, 0, 0, 0))
            for i in sorted(moving, key=lambda j: st[self.ids[j]]["lift"]):
                if st[self.ids[i]]["lift"] > 0.01:
                    self._paint(lay, i, st[self.ids[i]], True)
                self._paint(lay, i, st[self.ids[i]], False)
            im.alpha_composite(lay)
        if any(self.labels):
            d = video_text.pen(im)
            ink, halo = _rgb(self.tokens["label"]), _rgb(self.tokens.get("label_halo") or self.tokens["background"])
            for i, fid in enumerate(self.ids):
                s = st[fid]
                if not self.labels[i] or s["opacity"] < 0.05:
                    continue
                x, y = self._xf([self.centres[i]], self.centres[i], s)[0]
                a = round(255 * s["opacity"])
                d.text((x, y), self.labels[i], font=self.font, anchor="mm", fill=(*ink, a), stroke_width=max(2, round(self.font.size * 0.14)),
                       stroke_fill=(*halo, a))
        return im.convert("RGB")

    def end_findings(self, t: float) -> list[dict]:
        st = self.states(t)
        boxes = {}
        for i, fid in enumerate(self.ids):
            s = st[fid]
            if s == tlm.BASE or s["opacity"] < 0.05 or (abs(s["dx"]) + abs(s["dy"]) < 0.01 and abs(s["rot"]) < 0.01):
                continue
            pts = [p for poly in self.rings[i] for p in self._xf(poly[0], self.centres[i], s)]
            xs, ys = [p[0] / self.ppm for p in pts], [p[1] / self.ppm for p in pts]
            boxes[fid] = (min(xs), min(ys), max(xs), max(ys))
        return tlm.end_collisions(boxes)


def base_dpi(dpi: float, scale: float) -> int:
    """The base map's dpi for a picture `scale` times the size's own (2.1.0): a whole number, never below 72 (the MapSpec's floor)."""
    return max(72, int(round(float(dpi) * float(scale))))


def build_base(spec_path: Path, layer: str | None, size: str, work: Path, brand: str | None, scale: float = 1.0, also: tuple = (),
               reveal: dict | None = None, highlight: str | None = None, by_period: bool = False,
               keep_clear: list | None = None, heat_note: str | None = None, smoothed: float | None = None):
    """The map without the event layer (keyed in the legend only), at the size's template and dpi. `also`: more layers keyed in the legend
    only (1.16.0: a timeline's feature layer, drawn by the overlay). -> (RGB image, report, plan, events frame or None, colour, dpi, {id: plan})."""
    gc.ledger_start_lazy("events_anim.build_base")      # 3.4.0 (F-3): a session's own script that imports this leaves a ledger line
    import animate
    import build_map as bm
    import map_plan as mp
    import yaml
    if size not in animate.SIZES:
        raise EventsError(f"size {size} is not one of {', '.join(animate.SIZES)}")
    cfg = animate.SIZES[size]
    import made
    spec = gc.load_mapspec(spec_path)
    names = ', '.join(ly.get('id', '?') for ly in spec.get('layers') or [])
    # 5.24.0 (spec one-contract W4; audits RM-06, BLD-12, PS-23): the standing rules act on the person's MapSpec before the video's own
    # settings are written into its working copy, and the plan the events and their colours are read from is planned with the rules too
    # (it was planned with none, so not even a named intent's settings reached it)
    made.apply_rules(spec)
    before_ = made.unexplained(spec)
    plan = mp.prepare(str(spec_path), spec_edit=made.rules_first())
    events_gdf, layer_colour, extra = None, None, {}
    if reveal:                                            # 3.4.0: the reveal's layer, keyed only, its flash keyed as a row of its own
        lay = next((ly for ly in spec.get("layers") or [] if ly.get("id") == reveal["layer"]), None)
        lp = next((l for l in plan.layers if l.id == reveal["layer"]), None)
        if lay is None or lp is None or lp.kind not in ("polygon", "point"):
            raise EventsError(f"the timeline's reveal layer '{reveal['layer']}' must be a polygon or point layer that the map draws; its layers: {names}")
        extra[reveal["layer"]] = lp
        lg_ = lay.setdefault("legend", {})
        lg_["only"] = True
        if reveal.get("flash_s", 0) > 0:
            lg_["extra"] = list(lg_.get("extra") or []) + [{"label": reveal.get("flash_label") or "Just added",
                                                           "fill": reveal.get("flash_colour") or "@brand.label"}]
    for lid in ([layer] if layer else []) + list(also):
        lay = next((ly for ly in spec.get("layers") or [] if ly.get("id") == lid), None)
        if lay is None:
            raise EventsError(f"the MapSpec has no layer '{lid}'; its layers: {names}")
        lp = next((l for l in plan.layers if l.id == lid), None)
        if lid == layer:
            if lp is None or lp.kind != "point":
                raise EventsError(f"layer '{layer}' must be a point layer that the map draws")
            events_gdf, layer_colour = lp.gdf.copy(), lp.fill
            # each event as the sheet and its key draw it: its class's colour, its size and its place in the drawing order
            look = symbols.each_point(plan, lp)
            events_gdf = events_gdf.assign(**{f"_gm_{k_}": look[k_] for k_ in EVENT_LOOK})
            if highlight:                                 # 5.21.7: the highlight's colour is keyed in the legend, a row of its own
                tk_ = plan.tokens
                lg_ = lay.setdefault("legend", {})
                lg_["extra"] = list(lg_.get("extra") or []) + [{"label": highlight_label(highlight),
                                                               "fill": (tk_.get("status") or {}).get("danger") or tk_["emphasis"]}]
            if not heat_note and lp.role != "charts":     # an event is dark for its first moments (draw_frame), and the key says so
                lg_ = lay.setdefault("legend", {})
                lg_["extra"] = list(lg_.get("extra") or []) + [{"label": "Just added", "fill": "@brand.label"}]
        else:
            # 4.1.0: a line or point layer may be keyed in the legend only too (the flow's canals, the masts over moving cells)
            if lp is None or lp.kind not in ("polygon", "line", "point"):
                raise EventsError(f"the timeline's layer '{lid}' must be a layer that the map draws (polygons, lines or points)")
            extra[lid] = lp
        lay.setdefault("legend", {})["only"] = True
        if by_period and lid == layer:
            lay["legend"]["include"] = False               # 5.25.17 (run 24, item 72): a period video draws no dot, so the key names none
    spec["template"] = cfg["template"]
    if heat_note:
        import video_key
        heat_note = heat_note.replace("{smoothed}", video_key.smoothed_words(smoothed, miles=video_key.reads_miles(spec)) if smoothed else "").strip()
                                                         # 5.25.17: a smoothed surface says that it is one
        dc_ = (spec.setdefault("elements", {}).get("disclaimer") or {})
        if dc_.get("on") is not False and not dc_.get("text"):
            spec["elements"]["disclaimer"] = {**dc_, "on": True, "text": heat_note}
    if keep_clear:                                       # 5.25.17 (run 24, item 72): no name under the counter and the captions
        spec.setdefault("elements", {})["keep_clear"] = {"rects_mm": [[round(float(v), 2) for v in q] for q in keep_clear]}
    # 2.1.0: the dpi is a whole number of at least 72. 2.0 passed 108.0 x scale, a decimal the MapSpec refuses, and the
    # draft's 0.5 gave 54 dpi: the draft and every scale but 1.0 stopped. The base is drawn at that dpi and fitted to the frame's pixels.
    dpi = base_dpi(cfg["dpi"], scale)
    spec["export"] = {**(spec.get("export") or {}), "dpi": dpi}
    made.explain(spec, before_, "the events video")       # the video's own settings (a map without its key) are not the person's deviations
    work.mkdir(parents=True, exist_ok=True)
    tmp = spec_path.parent / f".{spec_path.stem}.events-base.yaml"          # beside the MapSpec, so its relative data paths still resolve
    tmp.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
    from display import label_ground
    played = label_ground.PLAYED.set(frozenset(str(ly.get("id")) for ly in spec.get("layers") or [] if (ly.get("legend") or {}).get("only")))
    try:
        res = bm.build(str(tmp), str(work / ("base-clear" if keep_clear else "base")), ["png"], brand=brand or spec.get("brand"), keep=True)
    except mp.PlanError as ex:
        raise EventsError(f"the map cannot be built: {str(ex).splitlines()[0]}") from None
    finally:
        label_ground.PLAYED.reset(played)
        gc.remove_quietly(tmp)                 # 5.21.6 (run day 8, item 23): a folder that does not allow deleting no longer stops the video
    obj = res.pop("_objects")
    try:                                    # 5.25.7 (run 16, item 48.20): the plan named the base file, deleted above, and a later provenance read of it crashed
        obj["plan"].spec_path = spec_path
    except Exception:  # noqa: BLE001
        pass
    blocks = [f for f in res["findings"] if f["severity"] == "BLOCK"]
    if blocks:
        raise EventsError("the map has blocking findings: " + "; ".join(f["message"] for f in blocks[:3]), gc.EXIT_LINT)
    png = Path(next(f for f in res["files"] if f.endswith(".png"))).read_bytes()
    px = (round(cfg["px"][0] * scale) // 2 * 2, round(cfg["px"][1] * scale) // 2 * 2)
    if dpi != float(cfg["dpi"]) * float(scale):
        import io

        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGB")       # drawn at the 72 dpi floor: scaled down to the draft's pixels
        if abs(im.width - px[0]) > 2:
            im = im.resize((px[0], round(im.height * px[0] / im.width)), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            png = buf.getvalue()
    base = animate.fit_frame(png, *px, _rgb(obj["plan"].tokens["background"]))
    obj["plan"]._base_svg, obj["plan"]._base_dpi = obj["rendered"].svg, dpi      # 4.1.0: the furniture drawn again on a transparent sheet
    # 5.24.0 (audit L-05): what the video keeps of its map's build: the findings (BLOCK stops above; WARN is carried, it was dropped), the
    # ledger of the checks that ran, and the provenance records for the terms register beside the video
    obj["plan"]._base_build = {"findings": list(res.get("findings") or []), "checks": res.get("checks") or {}, "records": list(obj.get("records") or []),
                               "display": res.get("display") or {}}
    # the frame's own pixels per inch (the base is fitted to them), not the dpi it was drawn at: the overlays are placed by it
    return base, obj["rendered"].report, obj["plan"], events_gdf, layer_colour, float(cfg["dpi"]) * float(scale), extra


def run(spec_path, out_dir, **kw) -> dict:
    """The events, heat or story video (see _run) as a deliverable of kind video.events, video.heat or video.story. 5.24.0 (spec
    one-contract W2, W4, W5): built with the job's rules when the MapSpec belongs to a job, its record written by deliver.finish."""
    import made
    with made.job_rules(spec_path):
        return _run(spec_path, out_dir, **{**kw, "size": kw.get("size") or own_size(spec_path)})


def _run(spec_path, out_dir, *, layer: str | None = None, time_field: str | None = None, highlight: str | None = None, size: str = "slide",
         duration: float | None = None, fps: float = 25.0, intro: float = 2.0, counter: str | None = "{n} events", quality: str = "final",
         brand: str | None = None, frames: int | None = None, timeline=None, poster: str | None = None, trail: str = "stay",
         periods: str | None = None, bandwidth: float | None = None, fade: float = 0.8, date_format: str | None = None,
         budget_s: float | None = None) -> dict:
    """Build the base map, place the events, draw the frames, encode the MP4. `frames` overrides duration x fps (tests). 1.16.0: a timeline
    (story line, counters, feature events, poster, end hold); with a timeline the point event layer is optional. 2.1.0 (heat_anim): `trail`
    settle (each event flashes and fades into a heat surface on the end's scale), `periods` (a heat surface per value of a column, all on the
    busiest period's scale, cross-faded over `fade` seconds), `bandwidth` (the heat's kernel in metres), and a timeline's `chart:` panel."""
    import time as _time
    t_start = _time.time()
    import os as _os
    if budget_s is None and str(_os.environ.get("GMAP_CALL_BUDGET_S") or "").strip():
        try:
            budget_s = float(_os.environ["GMAP_CALL_BUDGET_S"])
        except ValueError:
            budget_s = None
    import heat_anim as ha
    if trail not in ("stay", "settle"):
        raise EventsError(f"--trail is stay or settle, not '{trail}'")
    if (trail == "settle" or periods) and not layer:
        raise EventsError("--trail settle and --periods need --layer (the point layer of events)")
    import animate
    import deliver
    import flythrough as fl
    import made
    import map_brand
    from PIL import ImageFont
    spec_path, out = Path(spec_path), Path(out_dir)
    checks = deliver.Checks()
    pol = made.rules_of(spec_path)
    if quality == "draft":
        fps = DRAFT["fps"]
    scale = DRAFT["scale"] if quality == "draft" else 1.0
    try:
        duration = tlm.length(timeline, duration, 30.0, by_events=bool(layer))
        tl = tlm.load(timeline, duration=duration)
    except (tlm.TimelineError, OSError) as ex:
        raise EventsError(f"timeline: {ex}") from None
    tl["poster"] = tlm.opening(tl, poster, bool(layer) and not frames and not periods, duration)      # a period video's first frame shows its first period
    feats = tl["features"]
    rv_cfg = tl.get("reveal")
    if not layer and not (feats or rv_cfg or tl["story"] or tl["counters"]):
        raise EventsError("give --layer (a point layer of events), or a --timeline with story, counters, features or reveal")
    work = Path(tempfile.mkdtemp(prefix="gm-events-"))
    vcfg, fcfg = tl.get("values"), tl.get("flow")
    also = tuple(dict.fromkeys(([feats["layer"]] if feats else []) + ([vcfg["layer"]] if vcfg else []) + ([fcfg["layer"]] if fcfg else [])))
    heat_note = None
    if trail == "settle" or periods:
        km = " {smoothed}." if bandwidth else ""
        heat_note = f"The shading is a density surface made from the points; it is not a value for each area.{km}"
    base, report, plan, gdf, layer_colour, dpi, extra = build_base(spec_path, layer, size, work, brand, scale, also=also, reveal=rv_cfg,
                                                                   highlight=highlight, by_period=bool(periods), heat_note=heat_note, smoothed=bandwidth)
    n = int(frames or max(2, round(duration * fps)))
    intro_f = min(n - 2, round(intro * fps))
    win = report["map_window"]

    bared = []                                             # the map with no key at all

    def key_back():
        """The map with its key at the small size it steps back to, and that key's place (None, None when the key stays whole)."""
        if not ((tl.get("legend") or {}).get("reduce") and ((report.get("overlays") or {}).get("legend") or {}).get("rect_mm")):
            return None, None
        k_ = tl["legend"]["scale"] if tl["legend"].get("asked") else key_scale(getattr(plan, "_base_svg", None), tl["legend"]["scale"])
        if k_ > KEY_WHOLE:
            return None, None
        bare = without_key(plan, base.size)
        bared[:] = [bare]
        got = reduced_legend_base(base, bare, report, dpi / 25.4, k_) if bare is not None else (None, None)
        if got[0] is None and not any(f["id"] == "MAP-OUT-013" for f in tl["findings"]):
            tl["findings"].append({"id": "MAP-OUT-013", "severity": "INFO", "detail": None,
                                   "message": "the legend stays whole through the video: the map could not be drawn again without it"})
        if got[0] is not None:
            tl["legend"]["scale"] = round(k_, 3)
        return got if got[0] is not None else (None, None)
    small_base, small_key = key_back()
    between = {}                                          # the last map with the key on its way from one size to the other

    def base_at(t_):
        """5.6.0 (Q-07): the map under the frame at time t_: whole key first, then the key set back, drawn at every size between: a cross-fade of
        a large key and a small one read as a jump."""
        m_ = tlm.legend_mix(tl, t_) if small_base is not None else 0.0
        if m_ <= 0.0:
            return base
        if m_ >= 1.0:
            return small_base
        k_ = key_size_at(tl["legend"]["scale"], m_)
        if between.get("scale") != k_:
            got = reduced_legend_base(base, bared[0], report, dpi / 25.4, k_)[0]
            between.update(scale=k_, map=got if got is not None else base)
        return between["map"]
    ppm = dpi / 25.4
    events, kind, clipped = [], "number", 0
    if layer:
        tf = time_field or (plan.spec and next((ly.get("time_field") for ly in plan.spec.get("layers") or [] if ly.get("id") == layer), None))
        if periods and periods not in gdf.columns:
            raise EventsError(f"--periods names '{periods}', which layer '{layer}' does not have; its columns: "
                              f"{', '.join(c for c in gdf.columns if c != gdf.geometry.name)}")
        if periods and (not tf or tf not in gdf.columns):
            gdf = gdf.assign(_gm_t=0.0)                   # a period video needs no time of its own: each period is shown whole
            tf = "_gm_t"
        if not tf or tf not in gdf.columns:
            raise EventsError(f"give --time-field: one of {', '.join(c for c in gdf.columns if c != gdf.geometry.name)}")
        hl = parse_highlight(highlight)
        if hl and hl[0] not in gdf.columns:
            raise EventsError(f"--highlight names '{hl[0]}', which layer '{layer}' does not have")
        times, kind = event_times(gdf[tf].tolist())
        app = appear_frames(times, n, intro_f)
        if tl.get("clock") and not periods:              # 5.27.0 (first pass 23-38): the captions and counters followed the clock and the events did not
            app, late = clock_frames(times, tl["clock"], fps, n)
            if late:
                tl["findings"].append({"id": "MAP-OUT-027", "severity": "WARN", "detail": {"events": late, "video_s": round(n / fps, 1)},
                                       "message": f"{late:,} of {len(times):,} events come after the video ends under the timeline's clock and are never shown; "
                                                  "end the clock with the last event's time at the video's last second"})
        xs, ys = gdf.geometry.x.to_numpy(), gdf.geometry.y.to_numpy()
        pv = gdf[periods].tolist() if periods else [None] * len(gdf)
        ec, mm_, rank_, strength_ = (gdf[f"_gm_{c}"].tolist() for c in EVENT_LOOK)
        import chart_symbols                       # 5.23.0 (map-types spec T2): a charts layer's events grow as their charts
        charts_ = chart_symbols.video_parts(plan, layer, len(gdf))
        for i in range(len(gdf)):
            if not (math.isfinite(xs[i]) and math.isfinite(ys[i])):
                continue
            px_ = to_px(xs[i], ys[i], win, ppm)
            if not in_frame(px_, win, ppm):                     # 5.21.7: an event outside the map frame is not drawn over the margins
                clipped += 1
                continue
            events.append({"px": px_, "row": i, "frame": app[i], "t": times[i], "hl": bool(hl and hl[1](gdf[hl[0]].iloc[i])),
                           "period": pv[i], "colour": _rgb(ec[i]) if str(ec[i] or "").startswith("#") else None, "rank": rank_[i], "strength": strength_[i],
                           **dict.fromkeys(("new", "fresh"), app[i] + round(RIPPLE_S * fps) < n), "r": max(limits.get("video_dot_radius_min_px"), mm_[i] * ppm / 2), **({"chart": charts_[i]} if charts_ else {})})
    else:
        tf, counter = None, None
    events.sort(key=lambda e: (e["frame"], e["hl"]))                    # highlighted events are drawn over the others of their frame
    t = plan.tokens
    colours = {"event": _rgb(layer_colour or t["emphasis"]), "hl": _rgb((t.get("status") or {}).get("danger") or t["emphasis"]), "edge": _rgb(t["background"]),
               "ink": _rgb(t["label"]), "halo": _rgb(t.get("label_halo") or t["background"])}
    date_text = date_formatter(kind, [e["t"] for e in events], date_format, plan)       # 5.20.0: a yearly series counts in years
    names_top = names_layer(plan, base.size) if events or rv_cfg or stands(feats) else None                         # 5.20.0: the names stay over the dots
    # 5.24.0 (audit PAR-13): the overlay's words are set in the style pack's faces (the counter, the pieces and the moving layers' words
    # in the body face, the story line in the title's), Inter where the pack keeps it; they were Inter whatever the pack
    style_ = getattr(plan, "style", None)
    face_b = str(fl.face_ttf(style_, "body", 600))
    font = ImageFont.truetype(face_b, max(12, round(base.size[1] * 0.032)))
    r_px = max(2.0, base.size[1] * 0.0042)
    lone_rings(events, r_px, max(1, round(RIPPLE_S * fps)))
    import glow as glow_mod
    glow_v = glow_mod.video_glow(plan, r_px, ppm)                    # 5.23.0 (map-types spec T4): the map's glow round each event, or None
    at = counter_xy(report, ppm, base.size, font.size)
    stem = f"{spec_path.stem}_{'events' if layer else 'story'}{'_draft' if quality == 'draft' else ''}"
    fdir = out / f"{stem}_frames"
    fdir.mkdir(parents=True, exist_ok=True)
    pieces = Pieces(extra[feats["layer"]], feats, win, ppm, base.size, plan.tokens, font_path=face_b, looks=piece_looks(plan, extra[feats["layer"]])) if feats else None
    rv = None
    if rv_cfg:                                        # 3.4.0 (Antakya #3): the layer appears feature by feature, from an id raster
        import reveal as rvm
        rv_cfg = {**as_keyed(plan, extra[rv_cfg["layer"]], rv_cfg.get("class_field")), **{k: v for k, v in rv_cfg.items() if v is not None and v != {}}}
        try:
            rv = rvm.Reveal(extra[rv_cfg["layer"]].gdf, rv_cfg, tl.get("clock"), lambda x_, y_: to_px(x_, y_, win, ppm), base.size, plan.tokens,
                            lambda ref: _token(plan.tokens, ref), dots=symbols.each_point(plan, extra[rv_cfg["layer"]]), ppm=ppm)
        except (rvm.RevealError, tlm.TimelineError) as ex:
            raise EventsError(str(ex)) from None
        for c in tl.get("counters") or []:            # `source: reveal` counters count the features on the map (or one class's) at each moment
            if c.get("source") == "reveal":
                ts = [i_ / fps for i_ in range(0, n, max(1, round(fps / 5)))] + [(n - 1) / fps]
                c["keys"] = [(t_, float(rv.counts(t_).get(c.get("class") or "alive", 0))) for t_ in ts]
                c["start"] = min(c["start"], 0.0)
    findings = list(tl["findings"])
    built_ = getattr(plan, "_base_build", None) or {}
    carried_ = made.carry(built_.get("findings"), have=findings)      # 5.24.0 (audit L-05): the map's own WARNs, as every video keeps them
    findings += carried_
    made.take_ledger(checks, built_)
    mo = _motion_setup(tl, plan, extra, win, ppm, base.size, duration, findings, fps, n, report)

    def top_back():
        """5.6.0 (Q-07): the furniture drawn over the moving layers carries the whole key; once the key steps back, the sheet without it and
        the small key on it."""
        if not mo or mo.get("top") is None or small_base is None:
            return None
        lg_r = [round(v * ppm) for v in report["overlays"]["legend"]["rect_mm"]]
        top_s = mo["top"].copy()
        # 5.25.16 (run 23, item 69): the key's edge line is drawn on its rect, half outside it: a hairline of the whole key stayed on every
        # frame after it stepped back
        e_ = max(2, math.ceil(ppm * LEGEND_EDGE_MM))
        top_s.paste((0, 0, 0, 0), (max(0, lg_r[0] - e_), max(0, lg_r[1] - e_), min(base.size[0], lg_r[2] + e_), min(base.size[1], lg_r[3] + e_)))
        top_s.paste(small_base.crop(tuple(small_key)).convert("RGBA"), tuple(small_key[:2]))
        return {**mo, "top": top_s}
    mo_small = top_back()
    findings += [f for f in tl.get("findings") or [] if f not in findings]
    bottom_px = max(0, base.size[1] - round(win["rect_mm"][3] * ppm)) + round(base.size[1] * 0.02)
    font_tl = str(fl.face_ttf(style_, "title", 600))
    avoid = [[v * ppm for v in (o or {}).get("rect_mm")] for o in ((report or {}).get("overlays") or {}).values()
             if isinstance(o, dict) and (o or {}).get("rect_mm")]
    heat = _heat_setup(ha, plan, gdf, events, win, ppm, base.size, t, trail=trail, periods=periods, bandwidth=bandwidth, n=n, fps=fps,
                       intro_f=intro_f, fade=fade) if (trail == "settle" or periods) else None
    if heat and periods:
        heat["words"] = ha.period_words([p["value"] for p in heat["periods"]])
        if counter == "{n} events":
            counter = "{period}: {n} " + counted_noun(plan, layer)
    elif counter == "{n} events" and events:
        counter = running_total(counted_noun(plan, layer))
    try:
        tlm.resolve_periods(tl, heat and heat.get("periods"), fade)
    except tlm.TimelineError as ex:
        raise EventsError(f"timeline: {ex}") from None
    chart = tl.get("chart")
    if chart and chart.get("from_layer"):                 # 5.27.0 (first pass 72-59): the bars counted (or summed) from the layer, period by period
        if not (heat and heat.get("periods")):
            raise EventsError("chart source: layer counts the events of each period: give --periods FIELD (or the chart its rows)")
        bars = [float(v) for v in heat["counts"]]
        if chart.get("bar"):
            if chart["bar"] not in gdf.columns:
                raise EventsError(f"chart bar names '{chart['bar']}', which layer '{layer}' does not have; its columns: "
                                  f"{', '.join(c for c in gdf.columns if c != gdf.geometry.name)}")
            nums = [_num(v) or 0.0 for v in gdf[chart["bar"]].tolist()]
            bars = [sum(nums[e["row"]] for e in events if e["period"] == p["value"]) for p in heat["periods"]]
        try:
            ha.chart_from_layer(chart, ha.axis_words(heat["words"]), bars)
        except ha.HeatError as ex:
            raise EventsError(f"chart: {ex}") from None
    if chart and heat and heat.get("periods"):          # rows with no start become the periods' own, in order
        off = [(w, r_["bar"], c_) for w, r_, c_ in zip(heat["words"], chart["rows"], heat["counts"]) if r_["bar"] != c_]
        if off and len(chart["rows"]) == len(heat["counts"]) and all(abs(b_ - c_) <= max(2.0, 0.02 * c_) for _w, b_, c_ in off):
            findings.append({"id": "MAP-OUT-013", "severity": "WARN", "detail": {"rows": [list(o) for o in off]},
                                   "message": f"the chart and the counter say two numbers for {off[0][0]}: {off[0][1]:,g} in the chart's rows, {off[0][2]:,} events on the map"
                                              + (f" ({clipped:,} event(s) lie outside the map)" if clipped else "") + "; chart: {source: layer} counts what the map shows"})
        for i_, (r_, p_) in enumerate(zip(chart["rows"], heat["periods"])):
            if r_["start"] is None:                      # 5.25.17 (run 24, item 72): with the counter, at the middle of the cross-fade
                r_["start"] = p_["start"] + (heat["fade"] / 2 if i_ else 0.0)
        chart["_key_ends"] = heat_key_ends(heat, plan, win, ppm)
        noun = "Reports" if "report" in str(chart.get("title") or "").lower() else counted_noun(plan, layer)
        noun = noun[0].upper() + noun[1:]
        ends_ = chart["_key_ends"]
        if ends_ and " per " in ends_[1]:                # 5.29.0 (first pass 72-57): the title says what is counted and per what, the ends its numbers
            most, unit_ = ends_[1].split(" per ", 1)
            chart["_key_ends"], chart["_key_title"] = (ends_[0], most), f"{noun} per {unit_}"
        else:
            chart["_key_title"] = f"Shading: {noun.lower()} near each place"
        chart["_busy"] = ha.busy_heat(heat["grids"], base.size, heat["field"].peak)
        ground_ = ha.land_mask(plan, win, ppm, base.size)
        chart["_land"] = None if ground_ is None else ha.counted_cells(ground_)
    chart_rect = None
    frame_px = [v * ppm for v in win["rect_mm"]]
    chart_avoid = frame_avoid(report, ppm, base.size, tl)
    if counter and (events or heat):                       # 5.25.17 (run 24, item 72): the running count at the lower left, which the panel covered
        chart_avoid.append([at[0], at[1] - font.size * 0.3, at[0] + font.size * 0.62 * 26, at[1] + font.size * 1.5])
    heat_key, heat_key_at = None, (0, 0)
    if heat and not (chart and chart.get("key") and chart.get("kind") != "profile"):       # a chart carries the surface's key; without one it has its own
        key_rows = heat_key_rows(heat, plan, win, ppm, layer)
        heat_key = video_key.panel(key_rows, t, base.size[1], face=str(fl.face_ttf(style_, "label", 400)), face_bold=font_tl, room_px=base.size)
        taken = chart_avoid + ([list(ha.paint_chart(base, 0.0, chart, t, font_path=font_tl, avoid=chart_avoid, ramp=None, frame=frame_px)[1])] if chart else [])
        heat_key_at = ha.place_panel(base.size, heat_key.width, heat_key.height, taken, frame=frame_px, busy=chart["_busy"] if chart and chart.get("_busy") else
                                     ha.busy_heat(heat.get("grids") or [heat["field"].grid(np.ones(len(events), bool))], base.size, heat["field"].peak))
        heat["key"] = {"rect_px": [*heat_key_at, heat_key_at[0] + heat_key.width, heat_key_at[1] + heat_key.height], "rows": key_rows}
        avoid.append(heat["key"]["rect_px"])
        chart_avoid = chart_avoid + [heat["key"]["rect_px"]]
    if counter and (events or heat):
        counter, font, at = counter_set(counter, face_b, font.size, at, report, ppm, frame_px, lambda w, f: counter_width(w, f, events, heat, date_text))
    if tl["story"]:
        # 5.29.0 (first pass 5-48, 5-p25-26): the story line lay on the county it told about, with room at the top of the map
        tl["story_ground"] = over.ground(over.shapes(plan, win["crs"]), [win["extent"]], frame_px, base.size)
        tl["story_dots"] = [e["px"] for e in events]
        if counter and (events or heat):                   # ...and over the running count (23-42)
            avoid.append(counter_box(counter, font, at, counter_width(counter, font, events, heat, date_text)))
    if chart and chart.get("position", "auto") == "auto" and chart.get("_busy") is None:
        chart["_busy"] = over.ground(over.shapes(plan, win["crs"]), [win["extent"]], frame_px, base.size)
    if tl["story"] and mo and mo.get("flow") is not None:
        tl["story_course"] = mo["flow"].boxes_px(base.size[1] * FLOW_CLEAR)
    if chart and mo and mo.get("flow") is not None:        # 5.25.16 (run 23, item 69): the profile's panel hid the section where it crossed the trench
        chart_avoid = chart_avoid + mo["flow"].boxes_px(base.size[1] * FLOW_CLEAR)
    if chart and chart.get("kind") == "profile" and not chart.get("_profile"):
        raise EventsError("a profile chart needs the timeline's flow: (it is drawn along it)")
    if (not tl.get("poster_set")) and not poster and fcfg:
        tl["poster"] = "preview"                     # 5.5.0 (MEDIUM-3): a flow video opens on the route drawn faint, not on its end state
    if heat and heat.get("periods"):
        findings += story_period_findings(tl["story"], heat["periods"], heat["fade"])
    if tl["story"] or tl["counters"] or (counter and (events or heat)):
        # 5.25.17 (run 24, item 72): the counter and the captions half covered place names, whose ends showed as stray letters; the base map is
        # drawn again with no name in those boxes
        boxes = [counter_box(counter, font, at, counter_width(counter, font, events, heat, date_text))] if counter and (events or heat) else []
        probe_rect = None
        if chart:
            _im, probe_rect = ha.paint_chart(base, 0.0, chart, t, font_path=font_tl, avoid=chart_avoid, ramp=None, frame=frame_px)
        if heat_key is not None:
            boxes.append(heat["key"]["rect_px"])
        for b_ in tl["story"]:
            _im, pl_ = tlm.paint(base, (b_["start"] + min(b_["end"] if b_["end"] is not None else n / fps, n / fps)) / 2, tl, t, font_path=font_tl, logo=None, bottom_px=bottom_px,
                                 top_px=round(win["rect_mm"][1] * ppm), avoid=avoid + ([probe_rect] if probe_rect else []), frame_px=frame_px)
            if pl_.get("story_box"):
                boxes.append(pl_["story_box"])
        if tl["counters"]:                                 # 5.29.0 (first pass 69-25): a counter's box cut "Pacific Ocean" to "Pacific Oc" all through
            for q_ in (0.0, 0.5, 1.0):
                _im, pl_ = tlm.paint(base, q_ * (n - 1) / fps, tl, t, font_path=font_tl, logo=None, bottom_px=bottom_px, top_px=round(win["rect_mm"][1] * ppm),
                                     avoid=avoid + ([probe_rect] if probe_rect else []), frame_px=frame_px)
                boxes += list((pl_.get("counter_boxes") or {}).values())
        if probe_rect:
            boxes.append(list(probe_rect))
        clear = build_base(spec_path, layer, size, work, brand, scale, also=also, reveal=rv_cfg, highlight=highlight, by_period=bool(periods), heat_note=heat_note, smoothed=bandwidth,
                           keep_clear=[[v / ppm for v in q] for q in boxes])
        if (clear[1].get("map_window") or {}).get("extent") == win.get("extent") and clear[1]["map_window"].get("rect_mm") == win.get("rect_mm"):
            base, report = clear[0], clear[1]
            plan._base_svg = clear[2]._base_svg
            names_top = names_layer(plan, base.size) if events or rv_cfg or stands(feats) else None
            if mo and mo.get("top") is not None:
                import motion
                mo["top"] = motion.top_layer(plan._base_svg, getattr(plan, "_base_dpi", 108), base.size, tl.get("top_layers") or ())
            if small_base is not None:                     # ...with the key at both its sizes (a story over a map whose key steps back kept its cut names)
                small_base, small_key = key_back()
                mo_small = top_back()
    if tl.get("poster") == "preview":
        _preview_poster(base, mo, plan, fdir, tl, font_tl, report, ppm)
    # 5.22.0 (run day 8, item 23): 1,065 of 1,125 frames were lost at the shell's limit and the next run began again. The frames drawn from
    # the same map, events and options are kept and only the missing ones are drawn
    key = resume_key(base, small_base, events, {"n": n, "fps": fps, "intro_f": intro_f, "counter": counter, "highlight": highlight, "trail": trail,
                                                "periods": periods, "bandwidth": bandwidth, "fade": fade, "date_format": date_format, "size": size,
                                                "quality": quality, "poster": poster, "heat_key": heat and heat.get("key")}, timeline)
    rec = resume_record(fdir, key, n)
    outside_seen: dict = dict(rec.get("outside_seen") or {})
    kept = 0
    stopped_at = None
    for k in range(n):
        tk = k / fps
        fpath = fdir / f"frame_{k:05d}.png"
        if rec.get("resumed") and _frame_ok(fpath):
            kept += 1
            continue
        if budget_s is not None and _time.time() - t_start > float(budget_s):
            stopped_at = k
            break
        b0 = base_at(tk)
        b = named_over(pieces.draw(b0, tk), b0, names_top if stands(feats) else None) if pieces else b0
        if rv is not None:
            b = named_over(rv.draw(b, tk), b, names_top)
        if mo:
            b = _motion_frame(mo_small if (mo_small is not None and tlm.legend_mix(tl, tk) >= 0.5) else mo, b, tk, plan.tokens, face_b)
        fields = None
        if heat:
            b, shown, fields = _heat_frame(ha, heat, b, k, fps, events, names_top)
        else:
            shown = events
        im = draw_frame(b, shown, k, fps, r_px=r_px, colours=colours, counter=counter, font=font, date_text=date_text, at=at,
                        flash_n=heat and heat.get("flash_n"), fields=fields, names=names_top, ppm=ppm, glow=glow_v)
        if chart:
            im, chart_rect = ha.paint_chart(im, tk, chart, t, font_path=font_tl, avoid=chart_avoid, ramp=heat["field"].key_colours(t["land"]) if heat else None,
                                            frame=frame_px)
        if heat_key is not None:
            im = video_key.lay(im, heat_key, heat_key_at)
        if tl["story"] or tl["counters"]:
            im, _pl = tlm.paint(im, tk, tl, t, font_path=font_tl, logo=None, bottom_px=bottom_px, top_px=round(win["rect_mm"][1] * ppm),
                                avoid=avoid + ([chart_rect] if chart_rect else []) + ([mo["panel"]] if mo and mo.get("panel") else []),
                                frame_px=[v * ppm for v in win["rect_mm"]])
            for name_, box_ in [("the story line", _pl.get("story_box"))] + [(f"the {p_} counter", b_) for p_, b_ in (_pl.get("counter_boxes") or {}).items()]:
                if box_ and not inside_frame(box_, frame_px):
                    outside_seen.setdefault(name_, round(tk, 2))
        if chart_rect and not inside_frame(chart_rect, frame_px):
            outside_seen.setdefault("the chart", round(tk, 2))
        if outside_seen != rec.get("outside_seen"):        # written before the frame, so a run cut off after it still says it
            rec["outside_seen"] = dict(outside_seen)
            _write_record(fdir, rec)
        _save_whole(im, fpath)
    if rec.get("chart_rect") is None and chart_rect is not None:
        rec["chart_rect"] = list(chart_rect)
    elif chart_rect is None and rec.get("chart_rect") is not None:
        chart_rect = tuple(rec["chart_rect"])
    if stopped_at is None:
        rec["done"] = n
        _write_record(fdir, rec)
    if stopped_at is None and budget_s is not None and _time.time() - t_start + n * ENCODE_S_PER_FRAME > float(budget_s) and kept < n:
        stopped_at = n                                  # every frame is drawn; the encode is left to the next call
    if stopped_at is not None:
        rec["done"] = sum(1 for k_ in range(n) if _frame_ok(fdir / f"frame_{k_:05d}.png"))
        _write_record(fdir, rec)
        left = n - rec["done"]
        msg = (f"stopped after {_time.time() - t_start:.0f} s (budget {float(budget_s):g} s): {rec['done']:,} of {n:,} frames are drawn and kept in "
               f"{fdir}; " + (f"{left:,} are left. " if left else "the video is not encoded yet. ")
               + "Run the same command again: it goes on where this run stopped")
        return {"ok": True, "partial": True, "frames": n, "fps": fps, "files": [], "frames_dir": str(fdir),
                "resume": {"frames_done": rec["done"], "frames": n, "kept_from_before": kept, "again": True},
                "findings": list(tl["findings"]) + [{"id": "MAP-OUT-013", "severity": "INFO", "detail": None, "message": msg}],
                "notes": [msg]}
    if outside_seen:
        # 5.7.0 (a map is everything within its border): in a video too, everything but the credits and the date sits inside the map frame
        findings.append({"id": "MAP-CART-046", "severity": "WARN", "detail": {"outside": outside_seen, "frame_px": [round(v, 1) for v in frame_px]},
                         "message": ", ".join(f"{k_} (first at {v_:g} s)" for k_, v_ in outside_seen.items())
                                    + " left the map frame; only the credits and the date may sit outside the map's border"})
    if pieces:
        findings += pieces.end_findings((n - 1) / fps)
    manifest = gc.build_manifest()
    props = map_brand.props_for(plan.brand, manifest, "png")["tEXt"]
    comment = "; ".join(f"{k_}: {v}" for k_, v in props.items() if k_ in ("Author", "Accreditation", "BrandPack", "Software"))
    rep = {"ok": True, "frames": n, "fps": fps, "size": list(base.size), "events": len(events), "highlighted": sum(e["hl"] for e in events),
           "outside_frame": clipped,
           "intro_s": intro_f / fps, "time_field": tf, "files": [], "findings": findings, "frames_dir": str(fdir),
           "pieces": len(pieces.ids) if pieces else 0, "trail": trail,
           "reveal": ({"layer": rv_cfg["layer"], "features": rv.n, "drawn": rv.drawn, "end": rv.counts((n - 1) / fps)} if rv is not None else None),
           "heat": {k_: v for k_, v in (heat or {}).items() if k_ in ("scale_peak", "sigma_px", "masked", "bandwidth_m", "periods", "key")} or None,
           "chart": chart_rect, "legend_reduced": ({"after_s": tl["legend"]["at"], "scale": tl["legend"]["scale"], "rect_px": small_key}
                                                    if small_base is not None else None), "motion": ({"notes": mo["notes"], "top": mo["top"] is not None, "overflow": mo.get("overflow")} if mo else None),
           "notes": [f"{len(events):,} events over {n / fps:.1f} s; the map built once at {size} ({base.size[0]} x {base.size[1]} px)"]
           + ([f"{kept:,} of {n:,} frames were kept from the run before (the same map, events and options)"] if kept else []),
           "resume": {"frames_done": n, "frames": n, "kept_from_before": kept, "again": False}}
    mp4 = out / f"{stem}.mp4"
    seq_dir, n_out = tlm.assemble(fdir, n, fps, tl)
    rep["video_frames"], rep["poster"] = n_out, tl["poster"]
    # 5.24.0 (spec one-contract W5): what the frames were checked for against each other (the timeline, the overlays inside the frame,
    # the pieces' end state) is the `sequence` family; the MP4 is read back through the shared file check
    checks.ran("sequence", max(0, len(findings) - len(carried_)))
    try:
        rep["files"].append(fl.encode(seq_dir, mp4, fps, {"title": plan.spec.get("id") or stem, "comment": comment,
                                                           "copyright": props.get("Author", ""), "artist": props.get("Author", "")})["path"])
        rep["files"] += tlm.write_captions(tl, mp4.parent, mp4.stem, fps)       # 2.0.0: the story line as <stem>.srt and <stem>.vtt
        rep["findings"] += made.file_checks(mp4, checks=checks, size_px=tuple(v - v % 2 for v in base.size), seconds=n_out / fps)
    except (fl.FlyError, animate.AnimateError) as ex:
        rep["findings"].append({"id": "MAP-OUT-013", "severity": "WARN", "message": str(ex)})
        checks.skipped("output", "no MP4 was written, so there is no video file to read back")
    note_f = fl.face_note(style_)
    if note_f:
        rep["notes"].append(note_f)
    # 5.24.0 (audits L-14, BLD-14, PAR-14, RM-19): the video's own words through the text and voice rules, the terms register and the
    # provenance record beside the MP4 (an events video wrote neither), one result record, and the job told once (never of a draft)
    said = [str(r_.get("line") or "") for r_ in tl.get("story") or []] + [str(c_.get("text") or "") for c_ in tl.get("counters") or []]
    said += [str((tl.get("chart") or {}).get("title") or "")] + ([str(counter)] if counter and events else [])
    rep["findings"] += made.words({"captions": [x for x in said if x.strip()]}, plan.brand, checks=checks)
    shown = ""
    try:
        import terms_register as tr
        shown = tr.svg_shown(getattr(plan, "_base_svg", "") or "")
    except Exception:  # noqa: BLE001 - the footer's text could not be read back: the register says what it cannot find
        shown = ""
    stem_r = stem[:-len("_draft")] if stem.endswith("_draft") else stem
    side = made.beside(out, stem_r, records=built_.get("records"), plan=plan, shown=shown, deliverable="video",
                       title=str(((plan.spec.get("elements") or {}).get("title") or {}).get("text") or plan.spec.get("id") or stem_r),
                       audience=plan.spec.get("audience"), checks=checks)
    rep["findings"] += side["findings"]
    rep["terms"], rep["provenance"] = side["terms"], side["provenance"]
    kind = "video.heat" if heat else ("video.events" if layer else "video.story")
    res = made.finish(kind, stem=stem_r, out_dir=out, files=rep["files"], findings=rep["findings"], checks=checks, spec_path=spec_path, pol=pol,
                      draft=quality == "draft",
                      extra={"id": plan.spec.get("id"), "brand": plan.brand, "provenance": side["provenance"], "terms": side["terms"],
                             "seconds": n_out / fps, "size": list(base.size)},
                      why_skipped="not run by the events video for this file", tool="events_anim", drew=[built_])
    made.into_report(rep, res)
    rep["_record"] = res
    rep["ok"] = not rep["blocked"]
    return rep


def resume_key(base, small_base, events: list[dict], opts: dict, timeline=None) -> str:
    """5.22.0 (run day 8, item 23): what a run's frames are drawn from, as one hash: the map's picture (its data, style and size), the
    events (where, when, highlighted, coloured), the options and the timeline's own text, and the code that draws a frame (FRAME_CODE)."""
    import hashlib
    h = hashlib.sha256()
    h.update(base.tobytes())
    if small_base is not None:
        h.update(small_base.tobytes())
    h.update(json.dumps([[round(float(e["px"][0]), 3), round(float(e["px"][1]), 3), int(e["frame"]), bool(e["hl"]), e.get("colour"), str(e.get("period"))]
                         for e in events], default=str).encode("utf-8"))
    h.update(json.dumps(opts, sort_keys=True, default=str).encode("utf-8"))
    if isinstance(timeline, dict):
        h.update(json.dumps(timeline, sort_keys=True, default=str).encode("utf-8"))
    elif timeline:
        p = Path(str(timeline))
        h.update(p.read_bytes() if p.is_file() else str(timeline).encode("utf-8"))
    h.update(gc.code_state(*FRAME_CODE).encode("utf-8"))
    return h.hexdigest()[:32]


def resume_record(fdir: Path, key: str, n: int) -> dict:
    """The frames folder's record: kept when it was written for the same key (`resumed`), else the folder's old frames are cleared and a new
    record is written before the first frame."""
    p = fdir / RESUME_FILE
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    if rec.get("key") == key and int(rec.get("frames") or -1) == n:
        rec["resumed"] = True
        return rec
    for old in list(fdir.glob("frame_*.png")) + list(fdir.glob(".frame_*.tmp.png")):
        if re.fullmatch(r"\.?frame_\d+(\.tmp)?\.png", old.name):       # the preview poster (frame_poster.png) is this run's own
            gc.remove_quietly(old)
    rec = {"key": key, "frames": n, "outside_seen": {}, "resumed": False}
    _write_record(fdir, rec)
    return rec


def _write_record(fdir: Path, rec: dict) -> None:
    import os
    tmp = fdir / (RESUME_FILE + ".tmp")
    tmp.write_text(json.dumps({k: v for k, v in rec.items() if k != "resumed"}, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, fdir / RESUME_FILE)


def _save_whole(im, path: Path) -> None:
    """A frame written whole: to a temporary name first, then renamed, so a run cut off mid-write leaves no half frame to keep."""
    import os
    tmp = path.with_name("." + path.stem + ".tmp.png")
    im.save(tmp, format="PNG", compress_level=1)           # 5.25.16: a frame is read once, by the encoder; the default took 0.7 s of each
    os.replace(tmp, path)


def _frame_ok(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 64
    except OSError:
        return False


def _preview_poster(base, mo, plan, fdir: Path, tl: dict, font_path: str, report, ppm: float) -> None:
    """5.5.0 (MEDIUM-3): the poster `preview`: the map with the whole route drawn faint and the title, no end state; saved as
    frame_poster.png (timeline.assemble holds it, then dissolves into the first frame)."""
    try:
        im = base.convert("RGBA")
        fl_ = (mo or {}).get("flow")
        if fl_ is not None:
            was, fl_.marker = fl_.marker, False             # 5.25.16 (run 23, item 69): the point stood at the far end before the run began
            try:
                full = fl_.overlay(fl_.cfg["start"] + fl_.arrive * 1.01)
            finally:
                fl_.marker = was
            a = np.asarray(full.getchannel("A")).astype(float) * 0.42
            from PIL import Image
            full.putalpha(Image.fromarray(a.astype("uint8"), "L"))
            im.alpha_composite(full)
        if (mo or {}).get("top") is not None:
            im.alpha_composite(mo["top"])
        im.convert("RGB").save(fdir / "frame_poster.png")
    except Exception:  # noqa: BLE001 - no preview: assemble falls back to the first frame
        pass


def beat_contradictions(tl: dict, ch: dict) -> list[dict]:
    """5.5.0: MAP-STORY-028 (WARN) when a story line states a measure ("nearly 5 km of water") that the chart's live value no longer
    shows before the line ends (3.9 km on screen): the line should end sooner, or be tied to the distance (at_km)."""
    import re as _re
    out = []
    if not ch.get("_profile") or not ch.get("_progress"):
        return out
    import heat_anim as ha
    xs, ys = ch["_profile"]
    vals = np.abs(ys) if np.nanmax(ys) <= 0 else ys        # 5.25.16 (run 23, item 69): "about 4,800 m down" is the chart's -4,788, drawn either way up
    unit_m = {"km": 1000.0, "m": 1.0, "metres": 1.0, "meters": 1.0, "ft": 0.3048, "feet": 0.3048, "mi": 1609.344, "miles": 1609.344}
    for r in tl.get("story") or []:
        if r.get("pending") or not math.isfinite(r.get("end", math.inf)):
            continue
        for num, unit in _re.findall(r"(\d+(?:[.,]\d+)?)\s*(km|m|metres|meters|ft|feet|mi|miles)\b", r["line"]):
            said_m = float(num.replace(",", "")) * unit_m[unit]
            # 5.25.16 (run 23, item 69): "then it falls to almost 11,000 m" comes true while the line is up: a value the chart reaches after the
            # line's start is what the line tells, not a contradiction
            at = [ha.profile_value_at({"_profile": (xs, vals)}, ch["_progress"](float(q))) for q in np.linspace(r["start"], r["end"] - 0.05, 25)]
            off = [said_m > 0 and math.isfinite(v) and abs(v - said_m) / said_m > 0.25 for v in at]
            if off[0] and not all(off):
                continue
            for t_ in (r["start"], r["end"] - 0.05):
                now = ha.profile_value_at({"_profile": (xs, vals)}, ch["_progress"](t_))
                if math.isfinite(now) and said_m > 0 and abs(now - said_m) / said_m > 0.25:
                    out.append({"id": "MAP-STORY-028", "severity": "WARN", "detail": {"line": r["line"][:80], "at_s": round(t_, 2), "chart": round(now, 1)},
                                "message": f"the story line '{r['line'][:60]}' says {num} {unit} while the chart shows {now:,.0f} at {t_:.1f} s; "
                                           "end it sooner or tie it to the distance (at_km)"})
                    break
            else:
                continue
            break
    return out


FRAME_TOL_PX = 2.0     # 5.7.0: a box may touch the map frame by this much


def inside_frame(box, frame_px, tol: float = FRAME_TOL_PX) -> bool:
    """Whether a box (x0, y0, x1, y1 in pixels) lies inside the map frame of the video."""
    return (box[0] >= frame_px[0] - tol and box[1] >= frame_px[1] - tol and box[2] <= frame_px[2] + tol and box[3] <= frame_px[3] + tol)


def without_key(plan, px: tuple[int, int]):
    """The base map with its key taken out of the drawing and everything else where it was. 5.29.0 (first pass 23-41): the map was laid out again
    without a key, so when the key stepped back the north arrow changed corners and the small key landed on the locator."""
    import io

    from lxml import etree
    from PIL import Image

    import animate
    import map_export as mx
    svg, dpi = getattr(plan, "_base_svg", None), getattr(plan, "_base_dpi", None)
    if not svg or not dpi:
        return None
    root = etree.fromstring(svg.encode("utf-8"), etree.XMLParser(huge_tree=True))
    keys = [g for g in root.iter("{http://www.w3.org/2000/svg}g") if {"gm-legend", "gm-legend-frame"} & set((g.get("class") or "").split())]
    if not keys:
        return None
    for g in keys:
        if g.getparent() is not None:
            g.getparent().remove(g)
    bare = etree.tostring(root, encoding="unicode")
    im = Image.open(io.BytesIO(mx.rasterize(mx.to_pdf_bytes(bare, "base"), float(dpi), bare))).convert("RGB")
    if abs(im.width - px[0]) > 2:
        im = im.resize((px[0], round(im.height * px[0] / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return animate.fit_frame(buf.getvalue(), *px, _rgb(plan.tokens["background"]))


KEY_WHOLE = limits.get("video_key_step_min")   # a key that can step back by less than this stays at its full size


def key_size_at(small: float, done: float) -> float:
    """The size of a video's key on its way back, `done` of the way (0 to 1) from whole to `small`: slow to start and slow to end."""
    return round(1.0 - (1.0 - small) * done * done * (3 - 2 * done), 3)


def running_total(noun: str) -> str:
    """The words of the default counter: a count that grows through the video says that it is one."""
    return "{n} " + noun + " so far"


def key_scale(svg: str | None, want: float) -> float:
    """How far a video's key steps back: to `want` of its size, but never so far that its smallest words are smaller than text in a video may be
    (5.29.0: the magnitudes of a year of earthquakes stood at 8 pt from the sixth second on)."""
    from textmeasure import PT_MM
    m = re.search(r'<g class="gm-legend[^>]*>.*?(?=<g class="gm-(?!legend)|\Z)', svg or "", re.S)
    sizes = [float(v) for v in re.findall(r'<text[^>]* font-size="([\d.]+)"', m.group(0))] if m else []
    return want if not sizes else min(1.0, max(want, limits.get("text_min_pt", "video") * PT_MM / min(sizes)))


def reduced_legend_base(base, bare, report: dict, ppm: float, scale: float):
    """5.6.0 (Q-07): the map with its key set back: the map drawn without a legend (`bare`), and the legend cut from the full map, made
    `scale` of its size and set in its own corner. -> (image, the small key's rect in pixels) or (None, None) when there is no key in the map."""
    from PIL import Image
    lg = ((report or {}).get("overlays") or {}).get("legend")
    if not lg or not lg.get("rect_mm") or bare.size != base.size:
        return None, None
    x0, y0, x1, y1 = [round(v * ppm) for v in lg["rect_mm"]]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(base.size[0], x1), min(base.size[1], y1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None, None
    key = base.crop((x0, y0, x1, y1))
    w, h = max(1, round(key.width * scale)), max(1, round(key.height * scale))
    small = key.resize((w, h), Image.LANCZOS)
    corner = str(lg.get("corner") or "upper-right")
    px = x1 - w if "right" in corner else x0
    py = y1 - h if ("lower" in corner or "bottom" in corner) else y0
    out = bare.copy()
    out.paste(small, (px, py))
    return out, [px, py, px + w, py + h]


def frame_avoid(report: dict | None, ppm: float, size, tl: dict) -> list:
    """5.5.0: what a chart panel keeps off: the map's legend, locator, title, logo and scale bar, and the corners the counters use."""
    W, H = size
    out = [[v * ppm for v in (o or {}).get("rect_mm")] for o in ((report or {}).get("overlays") or {}).values()
           if isinstance(o, dict) and (o or {}).get("rect_mm")]
    win = (report or {}).get("map_window") or {}
    fr = [v * ppm for v in win.get("rect_mm") or [0, 0, W / ppm, H / ppm]]
    cw, chh = (fr[2] - fr[0]) * 0.3, (fr[3] - fr[1]) * 0.14
    for c in tl.get("counters") or []:
        pos = str(c.get("position") or "top-right")
        x0 = fr[0] if pos.endswith("left") else fr[2] - cw
        y0 = fr[1] if pos.startswith("top") else fr[3] - chh
        out.append([x0, y0, x0 + cw, y0 + chh])
    return out


def _motion_setup(tl, plan, extra, win, ppm, size, duration, findings, fps, n, report=None) -> dict | None:
    """4.1.0: the timeline's values and flow layers, the furniture to draw over them and the overflow mask."""
    import motion
    vcfg, fcfg = tl.get("values"), tl.get("flow")
    if not (vcfg or fcfg or tl.get("top")):
        return None
    px = lambda x, y: to_px(x, y, win, ppm)                         # noqa: E731
    mo: dict = {"notes": [], "values": None, "flow": None, "top": None}
    try:
        if vcfg:
            lp = extra[vcfg["layer"]]
            if lp.kind != "polygon":
                raise EventsError(f"values: layer '{vcfg['layer']}' must be a polygon layer")
            mo["values"] = motion.Values(lp, vcfg, px, size, plan.tokens, float(duration))
            mo["notes"].append(f"values: layer '{vcfg['layer']}' through {mo['values'].n} steps ({vcfg['interpolate']}"
                               + (", cyclic" if vcfg["cyclic"] else "") + ")")
        if fcfg:
            lp = extra[fcfg["layer"]]
            if lp.kind != "line":
                raise EventsError(f"flow: layer '{fcfg['layer']}' must be a line layer")
            others = {l.id: l for l in plan.layers}
            mo["flow"] = motion.Flow(lp, fcfg, plan, px, size, plan.tokens, ppm, others)
            mo["notes"].append(mo["flow"].note)
            for c in tl.get("counters") or []:          # `source: flow` counters run the real hours since the start (format: hm)
                if c.get("source") == "flow":
                    ts = [i_ / fps for i_ in range(0, n, max(1, round(fps / 5)))] + [(n - 1) / fps]
                    if c.get("total") is not None:      # 5.5.0: from..total with the front (a day counter), the chart's x reads the same
                        c["keys"] = [(t_, c["from"] + (c["total"] - c["from"]) * mo["flow"].progress(t_)) for t_ in ts]
                    else:
                        c["keys"] = [(t_, mo["flow"].real_hours(t_)) for t_ in ts]
                    c["start"] = min(c["start"], 0.0)
            mo["notes"] += tlm.resolve_beats(tl, mo["flow"])
            ch = tl.get("chart")
            if ch and ch.get("kind") == "profile":      # 5.5.0: the profile along the flow, its marker at the front on every frame
                rp = ch.get("raster")
                if rp and not Path(str(rp)).is_absolute():
                    rp = str(Path(getattr(plan, "spec_path", Path(".")).parent) / str(rp))
                ch["_profile"] = mo["flow"].profile(raster=rp, column=ch.get("column"), layer=lp, samples=ch.get("samples", 240))
                fl_ = mo["flow"]
                ch["_progress"] = fl_.progress
                cx = next((c for c in tl.get("counters") or [] if c.get("source") == "flow" and c.get("total") is not None), None)
                if cx is not None and not ch.get("x_map"):
                    ch["x_map"] = {"from": cx["from"], "to": cx["total"]}     # one mapping for the counter and the chart's x
                mo["notes"].append(f"chart: a profile along '{fcfg['layer']}' from {Path(str(rp)).name if rp else ch.get('column')}, "
                                   f"{len(ch['_profile'][0])} samples, its marker at the flow's front")
                tl.setdefault("findings", []).extend(beat_contradictions(tl, ch))
    except motion.MotionError as ex:
        raise EventsError(str(ex)) from None
    rect = [v * ppm for v in win["rect_mm"]]
    mo["rect"] = rect
    mo["mask"] = motion.overflow_mask(size, rect, tl.get("overflow") or {"px": 0, "bottom_px": 0})
    mo["overflow"] = tl.get("overflow")
    if tl.get("top"):
        mo["top"] = motion.top_layer(getattr(plan, "_base_svg", None) or "", getattr(plan, "_base_dpi", 108), size,
                                     tl.get("top_layers") or ()) if getattr(plan, "_base_svg", None) else None
        if mo["top"] is None:
            findings.append({"id": "MAP-OUT-013", "severity": "INFO", "message": "the map's furniture could not be drawn again on a transparent sheet here, "
                             "so the moving layers are drawn over it"})
    mo["avoid"] = [[v * ppm for v in o["rect_mm"]] for k_, o in ((report or {}).get("overlays") or {}).items()
                   if isinstance(o, dict) and o.get("rect_mm") and k_ in ("legend", "inset", "title", "scale", "logo")]
    sp = (mo["values"].cfg.get("sparkline") if mo["values"] is not None else None)
    mo["panel"] = motion.sparkline_rect(size, rect, sp, mo["avoid"]) if sp is not None else None
    return mo


def _motion_frame(mo: dict, b, t: float, tokens: dict, font_path: str):
    import motion
    im = b.convert("RGBA")
    if mo["values"] is not None:
        im.alpha_composite(motion.masked(mo["values"].overlay(t), mo["mask"]))
    if mo["flow"] is not None:
        im.alpha_composite(motion.masked(mo["flow"].overlay(t), mo["mask"]))
    if mo["top"] is not None:
        im.alpha_composite(mo["top"])
    if mo["values"] is not None and mo["values"].cfg.get("sparkline") is not None:
        im = motion.paint_sparkline(im, t, mo["values"], mo["values"].cfg["sparkline"], tokens, font_path, mo["rect"], mo.get("avoid"))
    return im.convert("RGB")


def _heat_setup(ha, plan, gdf, events, win, ppm, size, tokens, *, trail, periods, bandwidth, n, fps, intro_f, fade) -> dict:
    """The heat of a settle trail or a period video: the field, its fixed scale, the land mask and (periods) the order and timing."""
    try:
        geographic = bool(gdf.crs and gdf.crs.is_geographic)
        ex = win["extent"]
        bw = float(bandwidth) if bandwidth else None
        if not bw:                                          # a fiftieth of the window's width: a neighbourhood on a city, a county on a state
            w_m = (ex[2] - ex[0]) * (111_320.0 if geographic else 1.0)
            bw = max(50.0, w_m / 50.0)
        sig = ha.sigma_px(bw, win, ppm, geographic)
        mask = ha.land_mask(plan, win, ppm, size)
        own = ha.region_mask(plan, win, ppm, size, np.column_stack([gdf.geometry.x, gdf.geometry.y]) if len(gdf) and (gdf.geom_type == "Point").all() else None)
        if own is not None:
            own = ha.with_strays(own, [e["px"] for e in events], sig)
            mask = own if mask is None else mask * own
        f = ha.Field([e["px"] for e in events], size, sig, tokens, mask=mask)
        out = {"field": f, "sigma_px": round(sig, 2), "masked": mask is not None, "bandwidth_m": round(bw, 1)}
        if periods:
            vals = [e["period"] for e in events]
            hold = max(0.4, ((n - intro_f) / fps - fade * max(0, len(set(vals)) - 1)) / max(1, len(set(vals))))
            pl = ha.period_plan(vals, hold_s=hold, fade_s=fade, intro_s=intro_f / fps)
            keyv = [p["value"] for p in pl]
            pe = [e["period"].item() if hasattr(e["period"], "item") else e["period"] for e in events]
            grids = [f.grid([v == pv for v in pe]) for pv in keyv]
            f.fix_scale(grids)
            out.update({"periods": pl, "grids": grids, "fade": fade, "counts": [sum(1 for v in pe if v == pv) for pv in keyv]})
        else:
            frames = [e["frame"] for e in events]
            f.fix_scale([f.grid([0 <= a for a in frames])])
            out.update({"frames": frames, "flash_n": max(1, round(ha.FLASH_S * fps)), "cache": (None, None)})
        out["scale_peak"] = round(f.peak, 4)
        return out
    except ha.HeatError as ex:
        raise EventsError(f"heat: {ex}") from None


def heat_key_rows(heat: dict, plan, win: dict, ppm: float, layer: str) -> list[dict]:
    """The rows of the key a density surface is drawn with when no chart panel carries it."""
    import legend as lg
    ly = next((x for x in plan.spec.get("layers") or [] if x.get("id") == layer), {"id": layer})
    return video_key.density_rows(lg._layer_title(ly), heat["field"].key_colours(plan.tokens["land"]), heat_key_ends(heat, plan, win, ppm), heat["bandwidth_m"],
                                  miles=video_key.reads_miles(plan.spec, plan))


def heat_key_ends(heat: dict, plan, win: dict, ppm: float) -> tuple[str, str] | None:
    """5.25.17 (run 24, item 72): the heat key's two ends as numbers ("0", "12 per 1,000 sq mi") in place of Fewer and More: the peak of the
    smoothed count over the ground area of one grid cell, measured on the ellipsoid at the map's centre. None when it cannot be measured."""
    try:
        import heat_anim as ha
        from pyproj import Geod
        ex, rc = win["extent"], win["rect_mm"]
        u = (ex[2] - ex[0]) / ((rc[2] - rc[0]) * ppm) * ha.CELL_PX
        cx, cy, k = (ex[0] + ex[2]) / 2, (ex[1] + ex[3]) / 2, 5
        t = gk.transformer(plan.crs, "EPSG:4326")
        xs, ys = t.transform([cx - k * u, cx + k * u, cx + k * u, cx - k * u], [cy - k * u, cy - k * u, cy + k * u, cy + k * u])
        km2 = abs(Geod(ellps="WGS84").polygon_area_perimeter(xs, ys)[0]) / 1e6 / (2 * k) ** 2
        import scalebar
        asked = str(((plan.spec.get("elements") or {}).get("scale_bar") or {}).get("units") or "auto")
        metric = (scalebar.units_auto(plan.crs, ex)[0] if asked == "auto" else asked) in ("km", "metric", "m")
        per_unit = heat["field"].peak / (km2 if metric else km2 / 2.589988110336)
        per = next((p for p in (1, 10, 100, 1000, 10000, 100000) if per_unit * p >= 3), None)
        if per is None or not np.isfinite(per_unit):
            return None
        v = per_unit * per
        return "0", f"{v:,.0f} per {f'{per:,} ' if per > 1 else ''}{'km²' if metric else 'sq mi'}"
    except Exception:  # noqa: BLE001 - the words Fewer and More stay
        return None


def counted_noun(plan, layer: str) -> str:
    """What the counter counts, by the layer's own name when it is a plain name of things ("fire detections"), else "events"."""
    ly = next((x for x in plan.spec.get("layers") or [] if x.get("id") == layer), {})
    name = str(ly.get("name") or "").strip()
    if not re.fullmatch(r"[^\W\d_]+( [^\W\d_]+){0,3}", name) or not name.endswith("s") or name.lower() == str(layer).lower():
        return "events"
    return name if name.split()[0].isupper() else name[0].lower() + name[1:]


def counted(counter: str, n: int) -> str:
    """The counter's words for this count: "{n} events" over one event reads "1 event"."""
    return re.sub(r"(\{n\} )([^\W\d_]+)", lambda m: m[1] + reader_words.singular(m[2]), counter) if n == 1 else counter


def counter_width(counter: str, font, events, heat, date_text) -> float:
    """The widest the running counter gets, in pixels."""
    if heat and heat.get("periods"):
        texts = [(w, f"{n:,}") for w, n in zip(heat.get("words") or [str(p["value"]) for p in heat["periods"]], heat["counts"])]
    else:
        texts = [("", f"{len(events):,}")]
    dates = {str(date_text(e["t"])) for e in (events[:1] + events[-1:]) if e.get("t") is not None} or {""}
    out = 0.0
    for p, n in texts:
        for d in dates:
            words = str(counter)
            for k_, v_ in (("{period}", p), ("{n}", n), ("{date}", d)):
                words = words.replace(k_, v_)
            out = max([out, *(font.getlength(w) for w in words.split("\n"))])
    return out


def story_period_findings(story: list, periods: list, fade: float) -> list[dict]:
    """5.25.17 (run 24, item 72): a caption about May that stays up over June. A story line that names periods of the video is on screen while
    those periods are, within a cross-fade; else MAP-OUT-013 WARN with the seconds they are shown."""
    import re
    out = []
    for r in story or []:
        line = str(r.get("line") or "")
        # "May" the month and "may" the verb: a period's name is matched as it is written, not inside another word
        on = [p for p in periods if re.search(rf"(?<!\w){re.escape(str(p['value']))}(?!\w)", line)]
        if not on:
            continue
        a, b = min(p["start"] for p in on), max(p["end"] for p in on)
        if float(r["start"]) < a - fade - 0.05 and on[0] is not periods[0] or float(r["end"] if r["end"] is not None else periods[-1]["end"]) > b + fade + 0.05:
            out.append({"id": "MAP-OUT-013", "severity": "WARN", "detail": {"line": line, "shown": [r["start"], r["end"]], "periods": [a, b]},
                        "message": f"the caption '{line}' is on screen from {float(r['start']):g} s" + (f" to {float(r['end']):g} s" if r["end"] is not None else "") + f", but the periods it names are "
                                   f"shown from {a:.1f} to {b:.1f} s; set its start and end inside them"})
    return out


def _heat_frame(ha, heat, base, k, fps, events, names=None):
    """The base with the heat at frame k. -> (image, the events to draw over it, the counter's fields)."""
    f = heat["field"]
    im = base.convert("RGBA")
    if heat.get("periods"):
        i, j, b = ha.period_at(heat["periods"], k / fps, heat["fade"])
        z = heat["grids"][i] * (1 - b) + heat["grids"][j] * b
        im.alpha_composite(f.image(z))
        if names is not None:                              # 5.25.17 (run 24, item 72): the place names stay over the heat, with their halo
            im.alpha_composite(names)
        cur = j if b >= 0.5 else i
        said = heat["words"][cur] if heat.get("words") else str(heat["periods"][cur]["value"])
        return im.convert("RGB"), [], {"period": said, "n": f"{heat['counts'][cur]:,}"}
    shown = sum(1 for a in heat["frames"] if 0 <= a <= k)
    ck, cimg = heat["cache"]
    if ck != shown:                                         # the surface changes only when an event arrives
        cimg = f.image(f.grid([0 <= a <= k for a in heat["frames"]])) if shown else None
        heat["cache"] = (shown, cimg)
    if cimg is not None:
        im.alpha_composite(cimg)
        if names is not None:
            im.alpha_composite(names)
    return im.convert("RGB"), events, None


# 1.14.0's name for event_times, kept for scripts that import it (inside run() the name is the --timeline argument).
timeline = event_times


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("spec")
    ap.add_argument("--layer", help="the point layer of events (optional with a --timeline)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--time-field")
    ap.add_argument("--highlight")
    ap.add_argument("--size", help="slide, square or portrait (default: the shape of the map's own template)")
    ap.add_argument("--duration", type=float, help="seconds before the last frame is held (default: the timeline's own last moment, else 30)")
    ap.add_argument("--fps", type=float, default=25.0)
    ap.add_argument("--intro", type=float, default=2.0)
    ap.add_argument("--counter", default="{n} events")
    ap.add_argument("--quality", choices=("draft", "final"), default="draft")
    ap.add_argument("--brand")
    ap.add_argument("--timeline", help="1.16.0: story line, counters, feature events, poster and end hold (timeline.py)")
    ap.add_argument("--poster", help="1.16.0: open the video on a held first or last frame; 5.5.0: preview (the route faint, no end state) or a time in seconds")
    ap.add_argument("--trail", choices=("stay", "settle"), default="stay",
                    help="2.1.0: stay (events stay as dots) or settle (each flashes, fades and adds to a heat surface on one fixed scale)")
    ap.add_argument("--periods", metavar="COLUMN", help="2.1.0: one heat surface per value of COLUMN (a month, a year) on one shared scale, cross-faded")
    ap.add_argument("--bandwidth", type=float, metavar="METRES", help="2.1.0: the heat's kernel (default a fiftieth of the map's width)")
    ap.add_argument("--fade", type=float, default=0.8, help="2.1.0: the cross-fade between periods, in seconds")
    ap.add_argument("--date-format", help="5.20.0: the counter's {date} as strftime (%%Y, \"%%b %%Y\"); a yearly series prints its year by itself")
    ap.add_argument("--budget-s", type=float, help="5.22.0: stop on its own after this many seconds with the frames kept (run the same command "
                                                   "again to go on); default GMAP_CALL_BUDGET_S, else none")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    try:
        rep = run(a.spec, a.out, layer=a.layer, time_field=a.time_field, highlight=a.highlight, size=a.size, duration=a.duration, fps=a.fps,
                  intro=a.intro, counter=a.counter or None, quality=a.quality, brand=a.brand, timeline=a.timeline, poster=a.poster,
                  trail=a.trail, periods=a.periods, bandwidth=a.bandwidth, fade=a.fade, date_format=a.date_format, budget_s=a.budget_s)
    except EventsError as ex:
        print(f"events: {ex}", file=sys.stderr)
        return ex.code
    # 5.24.0 (audit RM-19): an events video of a job's MapSpec is a build of that job, recorded by the shared finish (deliver.finish) with
    # its kind and its record; a draft (this tool's default quality) is never recorded: it was, under a name the evaluator skips
    made.say(rep, rep.get("_record"), digest=a.digest)
    return gc.EXIT_OK if rep.get("ok") else gc.EXIT_LINT


if __name__ == "__main__":
    sys.exit(main())
