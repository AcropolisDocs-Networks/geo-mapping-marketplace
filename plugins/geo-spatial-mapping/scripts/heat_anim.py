"""heat_anim: heat in a video, on one fixed scale (2.1.0, 14 and 15).

a test map's video was drawn by hand: 47,000 events as solid dots that never faded blanketed the city, so the month-by-month heat, the chart of
complaint shares and the average-high line were drawn by a script of the session's own. This module gives the events video three things:

- **settle** (`events_anim --trail settle`): each event flashes and fades, and what it leaves behind is a heat surface that grows on one scale,
  fixed at the end's peak, so the city warms up as the events come in, never re-scaled from frame to frame.
- **periods** (`events_anim --periods COLUMN`): one heat surface per value of a column (a month, a year), every one on the same scale (the
  peak of the busiest period), held and cross-faded in order. An atlas by time re-scales each period to its own peak and hides the seasons.
- **chart** (a timeline's `chart:` block): bars, and a line on its own axis, one row per period or moment, the current row marked as the
  video reaches it; the panel keeps clear of the map's legend, inset, title and logo.

The surface is drawn in the frame's own pixels: the events are counted on a grid of `cell_px` pixels and smoothed with a Gaussian kernel of
the bandwidth asked for (metres on the map), kept on land when the map has a ground, and coloured from the brand's sequential ramp, clear at
the low end, so the base map shows through where there is little.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
import geom as gk

import limits
import timeline as tlm
import video_text
from display import over

CELL_PX = 3                  # the grid the events are counted on, in frame pixels
LOW_CLEAR = 0.04             # below this share of the scale nothing is drawn
MAX_ALPHA = 0.86             # the strongest heat, as opacity
FLASH_S = 1.0                # settle: how long an event's flash takes to fade
CHART_W, CHART_H = 0.36, 0.22    # the chart panel's share of the frame


class HeatError(ValueError):
    pass


def _blur(h, sigma: float):
    try:
        from scipy.ndimage import gaussian_filter
        return gaussian_filter(h, sigma=sigma, mode="constant")
    except ImportError:                                            # numpy only: a separable kernel along each axis
        r = int(math.ceil(4 * sigma))
        k = np.exp(-0.5 * (np.arange(-r, r + 1) / max(sigma, 1e-6)) ** 2)
        k /= k.sum()
        z = np.apply_along_axis(lambda a: np.convolve(a, k, mode="same"), 0, h)
        return np.apply_along_axis(lambda a: np.convolve(a, k, mode="same"), 1, z)


def _hex(h: str) -> tuple[int, int, int]:
    h = str(h).lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def ramp_of(tokens: dict, n: int = 64) -> np.ndarray:
    """n colours (n x 3, 0-255) from the brand's sequential ramp, light to dark, interpolated; the emphasis colour alone when there is none."""
    r = tokens.get("sequential_ramp") or tokens.get("_brand_sequential_ramp") or []       # the ramp a raster reads under the map's look
    r = [c for c in (r if isinstance(r, (list, tuple)) else []) if isinstance(c, str) and c.startswith("#")]
    if len(r) < 2:
        e = _hex(tokens["emphasis"])                       # the brand's tokens always carry these two
        bg = _hex(tokens["background"])
        r = ["#%02x%02x%02x" % tuple(int(bg[i] + (e[i] - bg[i]) * f) for i in range(3)) for f in (0.25, 1.0)]
    cs = np.array([_hex(c) for c in r], dtype=float)
    t = np.linspace(0, 1, len(cs))
    u = np.linspace(0, 1, n)
    return np.stack([np.interp(u, t, cs[:, i]) for i in range(3)], axis=1)


class Field:
    """Events in frame pixels -> heat images on one scale. `px`: (n, 2) pixel positions; `size`: (w, h); `sigma_px`: the kernel in pixels;
    `mask`: an (h, w) array of 0..1 (land) or None."""

    def __init__(self, px, size, sigma_px: float, tokens: dict, mask=None, weights=None):
        self.w, self.h = int(size[0]), int(size[1])
        self.gw, self.gh = max(1, math.ceil(self.w / CELL_PX)), max(1, math.ceil(self.h / CELL_PX))
        p = np.asarray(px, dtype=float).reshape(-1, 2)
        ok = np.isfinite(p).all(axis=1)
        self.gx = np.clip((p[:, 0] / CELL_PX).astype(int), 0, self.gw - 1)
        self.gy = np.clip((p[:, 1] / CELL_PX).astype(int), 0, self.gh - 1)
        self.ok = ok & (p[:, 0] >= 0) & (p[:, 0] < self.w) & (p[:, 1] >= 0) & (p[:, 1] < self.h)
        self.wt = np.ones(len(p)) if weights is None else np.asarray(weights, dtype=float)
        self.sigma = max(0.6, sigma_px / CELL_PX)
        self.ramp = ramp_of(tokens)
        self.mask = None
        if mask is not None:
            from PIL import Image
            m = Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8)).resize((self.gw, self.gh), Image.BILINEAR)
            self.mask = np.asarray(m, dtype=float) / 255.0
        self.peak = None

    def grid(self, keep) -> np.ndarray:
        """The smoothed count of the events `keep` selects (a boolean array), on the grid."""
        k = np.asarray(keep, dtype=bool) & self.ok
        h = np.zeros((self.gh, self.gw), dtype=float)
        np.add.at(h, (self.gy[k], self.gx[k]), self.wt[k])
        z = _blur(h, self.sigma)
        if self.mask is not None:
            z = z * self.mask
        return z

    def fix_scale(self, grids) -> float:
        """The scale every frame shares: the highest cell of the given grids (the end of a settle, the busiest period)."""
        self.peak = max(float(np.max(g)) for g in grids) if grids else 0.0
        if self.peak <= 0:
            raise HeatError("the heat has no weight: no event falls inside the map")
        return self.peak

    def look(self, share):
        """(colour, strength 0..1) of a share of the peak: what the frames paint and what the key shows."""
        u = np.sqrt(np.clip(share, 0, 1))                          # a perceptual lift: the low end is not lost against the ground
        idx = np.clip((u * (len(self.ramp) - 1)).astype(int), 0, len(self.ramp) - 1)
        return self.ramp[idx], np.where(u < LOW_CLEAR, 0.0, np.clip((u - LOW_CLEAR) / (1 - LOW_CLEAR), 0, 1) ** 0.7 * MAX_ALPHA)

    def key_colours(self, land: str, n: int = 64) -> list[str]:
        """The surface's colours from none to the peak, evenly in value, as they are seen over the land."""
        rgb, a = self.look(np.linspace(0, 1, n))
        seen = np.array(_hex(land), dtype=float) * (1 - a[:, None]) + rgb * a[:, None]
        return ["#%02X%02X%02X" % tuple(int(round(v)) for v in c) for c in seen]

    def image(self, z, strength: float = 1.0):
        """An RGBA image of the frame's size for grid z on the fixed scale."""
        from PIL import Image
        if self.peak is None:
            self.fix_scale([z])
        rgb, a = self.look(z / self.peak)
        a = a * float(strength)
        arr = np.dstack([rgb, a[..., None] * 255]).astype(np.uint8)
        return Image.fromarray(arr, "RGBA").resize((self.w, self.h), Image.BILINEAR)


def land_mask(plan, win: dict, ppm: float, size) -> np.ndarray | None:
    """The map's land in frame pixels (1 on land, 0 on water), from the plan's ground; None when the map has no land ground."""
    import shapely
    from PIL import Image

    import events_anim as ea
    land, lakes = [], []
    for b in plan.basemap or []:
        g = b.get("gdf")
        if g is None or not len(g):
            continue
        if b.get("kind") in ("land", "country", "state"):
            land += [x for x in g.geometry.values if x is not None and not x.is_empty]
        elif b.get("kind") == "lake":
            lakes += [x for x in g.geometry.values if x is not None and not x.is_empty]
    if not land:
        return None
    ex0, ey0, ex1, ey1 = win["extent"]
    box = shapely.box(ex0, ey0, ex1, ey1)
    geom = shapely.intersection(shapely.union_all(shapely.make_valid(np.asarray(land, dtype=object))), box)
    if lakes:
        geom = shapely.difference(geom, shapely.union_all(shapely.make_valid(np.asarray(lakes, dtype=object))))
    w, h = int(size[0]), int(size[1])
    im = Image.new("L", (w, h), 0)
    d = video_text.pen(im)
    for poly in shapely.get_parts(np.asarray([geom], dtype=object)):
        if poly.geom_type != "Polygon":
            continue
        rings = [np.asarray(poly.exterior.coords)] + [np.asarray(r.coords) for r in poly.interiors]
        for j, r in enumerate(rings):
            xs, ys = ea.to_px(r[:, 0], r[:, 1], win, ppm)
            pts = list(zip(np.asarray(xs).tolist(), np.asarray(ys).tolist(), strict=True))
            if len(pts) >= 3:
                d.polygon(pts, fill=255 if j == 0 else 0)
    m = np.asarray(im, dtype=float) / 255.0
    return m if m.any() else None


def region_mask(plan, win: dict, ppm: float, size, xy=None) -> np.ndarray | None:
    """5.25.17 (run 24, item 72): the map's own region in frame pixels, when nearly every event lies in it: the reports of one state spread a glow over
    its neighbours, whose reports the map does not hold. `xy`: the events in the map's CRS. None when the map has no region or the events pass it."""
    import shapely
    from PIL import Image

    import events_anim as ea
    reg = getattr(getattr(plan, "region", None), "geometry", None)
    if reg is None or reg.is_empty or "Polygon" not in reg.geom_type or getattr(plan, "crs", None) is None:
        return None
    g = gk.on_sheet(reg, plan.crs)
    if xy is not None and len(xy) and float(shapely.contains_xy(g.buffer(max(g.area, 0) ** 0.5 * 0.02), np.asarray(xy)).mean()) < 0.98:
        return None
    im = Image.new("L", (int(size[0]), int(size[1])), 0)
    d = video_text.pen(im)
    pts = np.asarray(xy, dtype=float) if xy is not None and len(xy) else np.zeros((0, 2))
    for p in shapely.get_parts(g):
        # a territory inside the region that is no part of it by name but holds events is no hole in the heat (the capital's, within New South Wales)
        inner = [r for r in p.interiors if not shapely.contains_xy(shapely.Polygon(r), pts).any()] if p.geom_type == "Polygon" else []
        for j, r in enumerate([p.exterior, *inner] if p.geom_type == "Polygon" else []):
            c = np.asarray(r.coords)
            xs, ys = ea.to_px(c[:, 0], c[:, 1], win, ppm)
            if len(c) >= 3:
                d.polygon(list(zip(np.asarray(xs).tolist(), np.asarray(ys).tolist(), strict=True)), fill=255 if j == 0 else 0)
    m = np.asarray(im, dtype=float) / 255.0
    return m if m.any() else None


def with_strays(own: np.ndarray, px, sigma: float) -> np.ndarray:
    """The region's mask opened round the events that lie outside it: the counter counts them, so the heat shows them, and does not stop at a straight
    border with events on both sides."""
    from PIL import Image, ImageDraw, ImageFilter
    p = np.asarray(px, dtype=float).reshape(-1, 2)
    h, w = own.shape
    p = p[(p[:, 0] >= 0) & (p[:, 0] < w) & (p[:, 1] >= 0) & (p[:, 1] < h)]
    out = p[own[p[:, 1].astype(int), p[:, 0].astype(int)] < 0.5]
    if not len(out):
        return own
    im = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(im)
    r = max(2.0, 2.5 * sigma)
    for x, y in np.unique(np.round(out / 2) * 2, axis=0):
        d.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return np.maximum(own, np.asarray(im.filter(ImageFilter.GaussianBlur(max(1.0, sigma / 2))), dtype=float) / 255.0)


def sigma_px(bandwidth_m: float, win: dict, ppm: float, crs_is_geographic: bool) -> float:
    """A kernel in metres as frame pixels, through the map window (the extent in the map's CRS over the rectangle it fills)."""
    ex0, _ey0, ex1, _ey1 = win["extent"]
    rx0, _ry0, rx1, _ry1 = win["rect_mm"]
    px_per_unit = (rx1 - rx0) * ppm / max(ex1 - ex0, 1e-12)
    units_per_m = 1.0 / 111_320.0 if crs_is_geographic else 1.0
    return max(0.8, float(bandwidth_m) * units_per_m * px_per_unit)


# ---------------------------------------------------------------------------------------------------------------- periods
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTH_WORDS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december", "sept")
DAY_WORDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "tues", "thur", "thurs")


def calendar_rank(v) -> int | None:
    """5.25.17 (run 24, item 72): the place of a month's or a weekday's name in the calendar ("April" 4, "Tue" 2), None for anything else. The storm
    database names its months, and a video by month ran April, August, December."""
    w = str(v).strip().lower().rstrip(".") if isinstance(v, str) else ""
    if w in MONTHS or w in MONTH_WORDS:
        return MONTHS.index(w[:3]) + 1
    return DAYS.index(w[:3]) + 1 if w in DAYS or w in DAY_WORDS else None


def period_words(values) -> list[str]:
    """The periods as a reader says them: a file's 2019-12-09 is 9 Dec 2019, one of a run of weeks is the week of that day, 2019-12 is Dec 2019. Anything
    else as it is written."""
    import datetime as dt
    texts = [str(v)[:10] if re.fullmatch(r"\d{4}-\d\d-\d\d[T ]00:00(:00(\.0+)?)?(Z|[+-]00:?00)?", str(v)) else str(v) for v in values]
    months = [t[:3].title() for t in MONTHS]
    try:
        if texts and all(re.fullmatch(r"\d{4}-\d\d", t) for t in texts):
            return [f"{months[int(t[5:]) - 1]} {t[:4]}" for t in texts]
        if not texts or not all(re.fullmatch(r"\d{4}-\d\d-\d\d", t) for t in texts):
            return texts
        days = [dt.date.fromisoformat(t) for t in texts]
    except (ValueError, IndexError):
        return texts
    order = sorted(set(days))
    weeks = len(order) > 2 and all((b - a).days % 7 == 0 for a, b in zip(order, order[1:]))
    return [f"{'Week of ' if weeks else ''}{d.day} {months[d.month - 1]} {d.year}" for d in days]


def axis_words(words: list[str]) -> list[str]:
    """period_words as an axis takes them: no "Week of", and no year where the run is shorter than one (the counter says it)."""
    out = [w.removeprefix("Week of ") for w in words]
    bare = [re.sub(r"^(\d{1,2} [A-Z][a-z]{2}|[A-Z][a-z]{2}) \d{4}$", r"\1", w) for w in out]
    return bare if len(set(bare)) == len(bare) else out


def period_plan(values, *, hold_s: float, fade_s: float, intro_s: float = 0.0) -> list[dict]:
    """The periods in order, each held `hold_s` after a cross-fade of `fade_s` from the one before: [{value, start, end}] in seconds."""
    keys = [v for v in dict.fromkeys(list(values)) if v is not None and not (isinstance(v, float) and math.isnan(v))]
    try:
        keys = sorted(keys, key=calendar_rank) if keys and all(calendar_rank(k) is not None for k in keys) else sorted(keys)
    except TypeError:
        pass
    if not 1 <= len(keys) <= 120:
        raise HeatError(f"{len(keys)} periods; a period video takes 1 to 120 of them")
    out, t = [], float(intro_s)
    for i, v in enumerate(keys):
        start = t
        t += (fade_s if i else 0.0) + hold_s
        out.append({"value": v.item() if hasattr(v, "item") else v, "start": round(start, 3), "end": round(t, 3)})
    return out


def period_at(periods: list[dict], t: float, fade_s: float) -> tuple[int, int, float]:
    """(i, j, f): the period before, the one after and the blend at t (f = 0 shows i alone)."""
    for j, p in enumerate(periods):
        if t < p["end"]:
            if j == 0:
                return 0, 0, 0.0
            f = (t - p["start"]) / fade_s if fade_s > 0 else 1.0
            return (j - 1, j, float(min(1.0, max(0.0, f)))) if f < 1 else (j, j, 0.0)
    return len(periods) - 1, len(periods) - 1, 0.0


# ---------------------------------------------------------------------------------------------------------------- the chart panel
CHART_KINDS = ("bars", "profile")
MIN_TEXT_1080 = 20           # 5.5.0: the smallest chart text on a 1080-line frame, in pixels (scaled to the frame's height)


BASELINES = ("first", "last")
LABEL_MODES = ("all", "ends")


def _rows_from_csv(c: dict, base) -> list[dict]:
    """5.8.0: bars read from a table, never typed: {source: areas.csv, label: year, bar: area_km2, line: col?}. A relative path is
    read from the timeline's own folder."""
    import csv
    p = Path(str(c["source"]))
    if not p.is_absolute() and base is not None:
        p = Path(base) / p
    if not p.is_file():
        raise HeatError(f"chart source {p} was not found")
    lab, bar, line = c.get("label"), c.get("bar"), c.get("line")
    if not lab or not bar:
        raise HeatError("a chart with a source names its columns: label: <column>, bar: <column> (line: <column> optional)")
    with open(p, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        cols = rd.fieldnames or []
        for col in [x for x in (lab, bar, line) if x]:
            if col not in cols:
                raise HeatError(f"chart source {p.name} has no column '{col}' (it has {', '.join(cols)})")
        rows = []
        for i, r in enumerate(rd):
            try:
                rows.append({"label": str(r[lab]), "bar": float(r[bar]), "line": float(r[line]) if line and str(r.get(line, "")).strip() else None})
            except ValueError:
                raise HeatError(f"chart source {p.name} row {i + 2}: '{r[bar]}' in {bar} is not a number") from None
    if not rows:
        raise HeatError(f"chart source {p.name} has no rows")
    return rows


CHART_KEYS = {"kind", "rows", "source", "label", "bar", "line", "title", "position", "x_map", "w", "h", "baseline", "baseline_label", "invert", "labels", "bar_label",
              "line_label", "reveal", "bar_format", "line_format", "key", "value_label", "y_axis", "min_text_px", "raster", "column", "y_label", "x_label", "samples",
              "value_format", "along"}


def _baseline_of(bl, rows: list[dict]) -> tuple[float, str]:
    if bl in BASELINES:
        r0 = rows[0] if bl == "first" else rows[-1]
        return r0["bar"], r0["label"]
    try:
        return float(bl), f"{float(bl):,g}"
    except (TypeError, ValueError):
        raise HeatError(f"chart baseline is first, last or a number, not '{bl}'") from None


def chart_from_layer(ch: dict, values: list, bars: list[float]) -> None:
    """5.27.0 (first pass 72-59): the rows of a chart with `source: layer`, one per period of the video: the counter counted the reports of
    each month and the same twelve numbers had to be typed again as the chart's rows."""
    ch["rows"] = [{"label": str(v), "bar": float(b), "line": None, "start": None} for v, b in zip(values, bars, strict=True)]
    if not ch["rows"]:
        raise HeatError("chart source: layer: the layer has no periods to chart")
    if ch.get("_baseline_ask") is not None:
        ch["baseline"], lab = _baseline_of(ch["_baseline_ask"], ch["rows"])
        ch["baseline_label"] = ch["baseline_label"] or lab


def load_chart(c, base=None) -> dict | None:
    """A timeline's `chart:` block, checked. Two kinds:

    bars (the default): {rows: [{label, bar, line?, start?}], bar_label, line_label, title, position, line_format, bar_format}. `start`
      (seconds) is when a row becomes the current one; a period video fills it in from its periods.
      5.8.0: the rows may come from a table instead (`source: areas.csv, label: year, bar: area_km2`, read from the timeline's
      folder); `baseline: first | last | <number>` draws each bar as its difference from that value, rising above a zero line for a gain and
      hanging below it in the brand's danger colour for a loss (`baseline_label` names the line; the first row's label by default);
      `reveal: true` draws only the rows up to the current one, on the whole run's scale; `labels: ends` keeps the first, the last and the
      current row's label (for a long run of years) instead of every label that fits.
      5.27.0: `source: layer` takes the rows from the layer of a period video (--periods): the events of each period counted, or `bar:
      COLUMN` summed.
    profile (5.5.0): a value along the timeline's flow, the marker at the flow's front on every frame (no row times):
      {kind: profile, along: flow, raster: FILE | column: NAME, invert: true, y_label: "Depth (m)", x_label: "Day at sea",
       x_map: {from: 0, to: 64}, samples: 240}; `reveal: true` (5.27.0) draws the line as far as the marker, on the whole run's scale

    Both take (5.5.0) w and h (shares of the frame, or pixels on a 1080 frame when above 1), value_label (the words beside the
    current value), y_axis (2 or 3 ticks; on by default for a profile), invert (bars hang from the top; a profile's values grow downward),
    min_text_px (the smallest text on a 1080 frame, 20 by default) and position (auto keeps inside the map frame, clear of the credits band,
    legend, locator, logo and counters)."""
    if not c:
        return None
    if not isinstance(c, dict):
        raise HeatError("chart is a mapping: {rows: [...]} or {kind: profile, along: flow, raster: FILE}")
    kind = str(c.get("kind") or "bars")
    if kind not in CHART_KINDS:
        raise HeatError(f"chart kind is {' or '.join(CHART_KINDS)}, not '{kind}'")
    extra = sorted(set(map(str, c)) - CHART_KEYS)
    if extra:                                            # 5.27.0: a key the chart does not have was read by nothing and said by nothing
        import difflib
        near = difflib.get_close_matches(extra[0], CHART_KEYS, 1)
        raise HeatError(f"chart has no key '{extra[0]}'" + (f" (did you mean {near[0]}?)" if near else f"; its keys are {', '.join(sorted(CHART_KEYS))}"))
    rows = []
    from_layer = kind == "bars" and c.get("source") == "layer"
    if c.get("source") is not None and c.get("rows"):
        raise HeatError("a chart takes rows: or source:, not both")
    if from_layer:
        pass                                             # filled by chart_from_layer once the periods are known
    elif kind == "bars" and c.get("source") is not None:
        rows = [{**r, "start": None} for r in _rows_from_csv(c, base)]
    elif kind == "bars":
        if not isinstance(c.get("rows"), list) or not c["rows"]:
            raise HeatError("chart needs rows: [{label, bar, line, start}, ...] or source: FILE with label: and bar: columns")
        for i, r in enumerate(c["rows"]):
            if not isinstance(r, dict) or "label" not in r or "bar" not in r:
                raise HeatError(f"chart row {i + 1} needs label and bar")
            rows.append({"label": str(r["label"]), "bar": float(r["bar"]), "line": None if r.get("line") is None else float(r["line"]),
                         "start": None if r.get("start") is None else float(r["start"])})
    else:
        if str(c.get("along") or "flow") != "flow":
            raise HeatError("a profile chart runs along: flow (the timeline's flow layer)")
        if not c.get("raster") and not c.get("column"):
            raise HeatError("a profile chart needs raster: FILE or column: NAME (the value along the flow)")
    pos = str(c.get("position", "auto"))
    if pos not in ("auto", "top-left", "top-right", "bottom-left", "bottom-right", "left", "right"):
        raise HeatError(f"chart position is auto, top-left, top-right, bottom-left, bottom-right, left or right, not '{pos}'")
    xm = c.get("x_map")
    if xm is not None and not (isinstance(xm, dict) and "from" in xm and "to" in xm):
        raise HeatError("chart.x_map is {from: <value at the start>, to: <value at the end>}")

    def _size(v, d):
        if v is None:
            return d
        v = float(v)
        if v <= 0:
            raise HeatError("chart w and h are above 0")
        return v
    base_v, base_lab = None, ""
    bl = c.get("baseline")
    if bl is not None:
        if kind != "bars":
            raise HeatError("baseline is for a bars chart")
        if not from_layer:
            base_v, base_lab = _baseline_of(bl, rows)
        if c.get("invert"):
            raise HeatError("a chart with a baseline draws gains up and losses down; leave out invert")
        if any(r.get("line") is not None for r in rows):
            raise HeatError("a chart with a baseline draws bars only; leave out the line series")
    labels_mode = str(c.get("labels") or "all")
    if labels_mode not in LABEL_MODES:
        raise HeatError(f"chart labels is {' or '.join(LABEL_MODES)}, not '{labels_mode}'")
    return {**({"from_layer": True, "bar": c.get("bar"), "_baseline_ask": bl} if from_layer else {}), "kind": kind, "rows": rows, "title": str(c.get("title") or ""), "bar_label": str(c.get("bar_label") or ""),
            "baseline": base_v, "baseline_label": str(c.get("baseline_label") or base_lab), "reveal": bool(c.get("reveal")), "labels": labels_mode,
            "line_label": str(c.get("line_label") or ""), "position": pos,
            "bar_format": str(c.get("bar_format") or ("{:+,.0f}" if bl is not None else "{:,.0f}")),
            "line_format": str(c.get("line_format") or "{:,.0f}"), "key": c.get("key", True) is not False,
            "w": _size(c.get("w"), CHART_W), "w_auto": c.get("w") is None, "h_auto": c.get("h") is None, "h": _size(c.get("h"), CHART_H), "value_label": str(c.get("value_label") or c.get("y_label") or ""),
            "y_axis": bool(c.get("y_axis", kind == "profile" or (bl is None and (from_layer or len(rows) > 6)))), "invert": bool(c.get("invert")), "min_text_px": float(c.get("min_text_px") or MIN_TEXT_1080),
            "raster": c.get("raster"), "column": c.get("column"), "y_label": str(c.get("y_label") or ""), "x_label": str(c.get("x_label") or ""),
            "x_map": xm, "samples": int(c.get("samples") or 240), "value_format": str(c.get("value_format") or "{:,.0f}")}


def chart_current(ch: dict, t: float) -> int:
    cur = 0
    for i, r in enumerate(ch["rows"]):
        if r["start"] is not None and r["start"] <= t:
            cur = i
    return cur


def panel_size(ch: dict, W: int, H: int) -> tuple[int, int]:
    """The panel's pixels: w and h as shares of the frame, or (above 1) pixels on a 1080-line frame, scaled."""
    f = H / 1080.0
    w = ch.get("w", CHART_W)
    h = ch.get("h", CHART_H)
    return (int(W * w) if w <= 1 else int(w * f)), (int(H * h) if h <= 1 else int(h * f))


PANEL_ALPHA = 255                    # 5.25.16 (run 23, item 68): solid; a place name under the panel read as a grey ghost on the bars (was 225)
MINUS = "\u2212"


BUSY_CELL = over.CELL                # 5.25.16: the frame is read for busy ground in cells of this many pixels


def busy_ground(frames):
    """Where the map changes from one frame to the next, as counts of changing cells summed from the top left corner (an integral image), or
    None. 5.25.16 (run 23, item 68): the chart of a time-lapse stood on the western half of the area the video was about."""
    if len(frames) < 2:
        return None
    W, H = frames[0].size
    small = np.stack([np.asarray(f.convert("L").resize((max(1, W // BUSY_CELL), max(1, H // BUSY_CELL))), dtype="int16") for f in frames])
    moved = (small.max(axis=0) - small.min(axis=0)) > 12
    return np.pad(moved.cumsum(0).cumsum(1), ((1, 0), (1, 0)))


def busy_heat(grids, size, peak: float):
    """5.25.17 (run 24, item 72): the ground the heat of any period covers, as busy_ground gives it: the chart lay over the west of Oklahoma."""
    W, H = int(size[0]), int(size[1])
    top = np.max(np.stack([np.asarray(g) for g in grids]), axis=0)
    ys, xs = np.nonzero(top > LOW_CLEAR * max(peak, 1e-12))
    m = np.zeros((H // BUSY_CELL + 2, W // BUSY_CELL + 2))
    m[np.clip((ys * H / top.shape[0]).astype(int) // BUSY_CELL + 1, 0, m.shape[0] - 1), np.clip((xs * W / top.shape[1]).astype(int) // BUSY_CELL + 1, 0, m.shape[1] - 1)] = 1
    return m.cumsum(axis=0).cumsum(axis=1)


def counted_cells(mask: np.ndarray) -> np.ndarray:
    """A frame's mask (land, 1) as busy_ground gives its cells, for place_panel."""
    m = np.asarray(mask)[::BUSY_CELL, ::BUSY_CELL] > 0.5
    return np.pad(m.cumsum(0).cumsum(1), ((1, 0), (1, 0)))


def cells_under(table, x: int, y: int, w: int, h: int) -> int:
    """The counted cells (busy_ground, counted_cells) a panel at x, y covers."""
    if table is None:
        return 0
    cx0, cy0, cx1, cy1 = (min(int(v) // BUSY_CELL, n - 1) for v, n in zip((x, y, x + w, y + h), table.shape[::-1] * 2))
    return int(table[cy1, cx1] - table[cy0, cx1] - table[cy1, cx0] + table[cy0, cx0])


def fitted_panel(size, w: int, h: int, avoid, want: str, pad: int, frame, busy, land, narrower: bool) -> tuple[int, int, int]:
    """A panel's place and width. Where every place for its full width covers land, or the ground that changes when no land is known, a panel
    whose width nobody asked for is made narrower while that puts it clear of everything. -> (x, y, w)."""
    spot = place_panel(size, w, h, avoid, want, pad=pad, frame=frame, busy=busy, land=land)
    if want != "auto" or not narrower or (land is None and busy is None):
        return (*spot, w)
    least = limits.get("chart_panel_width_min")
    for share in (1.0, (1.0 + least) / 2, least):
        w_ = int(w * share)
        x, y = spot if w_ == w else place_panel(size, w_, h, avoid, want, pad=pad, frame=frame, busy=busy, land=land)
        meets = any(x < a[2] and a[0] < x + w_ and y < a[3] and a[1] < y + h for a in avoid or [])
        if not meets and not cells_under(busy, x, y, w_, h) and not cells_under(land, x, y, w_, h):
            return x, y, w_
    return (*spot, w)


def seated_panel(size, w: int, h: int, avoid, want: str, pad: int, frame, busy, land, ch: dict) -> tuple[int, int, int, int]:
    """fitted_panel, and a lower panel where no width finds a clear place: the chart of a time-lapse lay over the south of Java with open sea under
    it. -> (x, y, w, h). A width or height the timeline gives is kept."""
    x, y, w_ = fitted_panel(size, w, h, avoid, want, pad, frame, busy, land, bool(ch.get("w_auto")))

    def clear(x, y, w, h):
        return (not any(x < a[2] and a[0] < x + w and y < a[3] and a[1] < y + h for a in avoid or [])
                and not cells_under(busy, x, y, w, h) and not cells_under(land, x, y, w, h))
    if want != "auto" or not ch.get("h_auto") or (busy is None and land is None) or clear(x, y, w_, h):
        return x, y, w_, h
    least = limits.get("chart_panel_height_min")
    for share in ((1.0 + least) / 2, least):
        h_ = int(h * share)
        x2, y2, w2 = fitted_panel(size, w, h_, avoid, want, pad, frame, busy, land, bool(ch.get("w_auto")))
        if clear(x2, y2, w2, h_):
            return x2, y2, w2, h_
    return x, y, w_, h


def place_panel(size, w: int, h: int, avoid, want: str = "auto", pad: int = 16, frame=None, busy=None, land=None) -> tuple[int, int]:
    """Where a w x h panel goes: the asked corner, else the free place (corners, then the middle of each side) with the least overlap with
    the overlays in `avoid` (pixel rectangles). 5.5.0: `frame` ([x0, y0, x1, y1] pixels, the map frame) keeps the panel inside the
    map, so the credits band under it is never covered, whatever corner is asked."""
    W, H = size
    fx0, fy0, fx1, fy1 = (frame if frame else (0, 0, W, H))
    fx0, fy0, fx1, fy1 = int(fx0), int(fy0), int(fx1), int(fy1)
    w, h = min(w, max(8, fx1 - fx0 - 2 * pad)), min(h, max(8, fy1 - fy0 - 2 * pad))
    spots = {"top-left": (fx0 + pad, fy0 + pad), "top-right": (fx1 - w - pad, fy0 + pad), "bottom-left": (fx0 + pad, fy1 - h - pad),
             "bottom-right": (fx1 - w - pad, fy1 - h - pad), "left": (fx0 + pad, (fy0 + fy1 - h) // 2), "right": (fx1 - w - pad, (fy0 + fy1 - h) // 2)}

    def overlap(x, y):
        return sum(max(0, min(x + w, a[2]) - max(x, a[0])) * max(0, min(y + h, a[3]) - max(y, a[1])) for a in avoid or [])
    if want in spots:                                     # the asked corner, a little up or down its own side where the scale bar, the logo or the key stands in it
        x, y = spots[want]
        ways = [y, *(int(a[1]) - h - pad // 2 for a in avoid or []), *(int(a[3]) + pad // 2 for a in avoid or [])]
        clear = [v for v in ways if fy0 + pad <= v <= fy1 - h - pad and overlap(x, v) <= 0]
        return x, min(clear, key=lambda v: abs(v - y), default=y)

    def moving(x, y):                                     # 5.25.16 (run 23, item 68): the changing cells the panel would cover (busy_ground)
        return cells_under(busy, x, y, w, h)

    def ground(x, y):                                     # with open sea in the frame, no coast is covered
        return cells_under(land, x, y, w, h)
    order = ["bottom-left", "top-left", "bottom-right", "top-right", "left", "right"]
    best = min(order, key=lambda k: (overlap(*spots[k]), moving(*spots[k]), ground(*spots[k]), order.index(k)))
    if overlap(*spots[best]) <= 0 and moving(*spots[best]) <= 0 and ground(*spots[best]) <= 0:
        return spots[best]
    # 5.25.16 (run 23, item 69): no named place is free: the panel slides along the map's edges, bottom first, and takes the first free place
    x_lo, x_hi, y_lo, y_hi = fx0 + pad, max(fx0 + pad, fx1 - w - pad), fy0 + pad, max(fy0 + pad, fy1 - h - pad)
    step = max(2, pad // 4)
    over = sorted({int(a[1]) - h - pad // 2 for a in avoid or [] if y_lo <= int(a[1]) - h - pad // 2 < y_hi}, reverse=True)      # or right above what stands there
    slid = [(x, y) for y in (y_hi, *over, y_lo) for x in range(x_lo, x_hi + 1, step)] + [(x, y) for x in (x_lo, x_hi) for y in range(y_lo, y_hi + 1, step)]
    return min([spots[best]] + slid, key=lambda p: (overlap(*p), moving(*p), ground(*p)))


def _fonts(font_path: str, H: int, ch: dict):
    from PIL import ImageFont
    k = H / 720.0
    floor_px = max(9, int(round(float(ch.get("min_text_px") or MIN_TEXT_1080) * H / 1080.0)))
    return k, ImageFont.truetype(font_path, max(floor_px, int(11 * k))), ImageFont.truetype(font_path, max(floor_px + 2, int(13 * k)))


def _ticks(lo: float, hi: float, n: int = 3) -> list[float]:
    """Two or three round values from lo to hi (the y axis)."""
    span = hi - lo
    if not math.isfinite(span) or span <= 0:
        return [lo]
    raw = span / max(1, n - 1)
    mag = 10 ** math.floor(math.log10(raw))
    best: list[float] = []
    # 5.29.0 (first pass 69-27): the widest step that gives three values; a depth axis to 10,900 m had 0 and 10,000 alone
    for m in (10, 5, 2.5, 2, 1, 0.5):
        step = m * mag
        first = math.ceil(lo / step - 1e-9) * step
        got = [round(first + i * step, 6) for i in range(int((hi - first) / step + 1e-9) + 1)] if first <= hi else []
        if len(got) > n + 2:
            break
        best = got if len(got) > len(best) else best
        if len(best) >= n:
            break
    return best or [lo]


EVEN_TICKS_FROM = 11           # 5.25.16, 5.25.17 (twelve months read Jan, Mar, May, Jul, Aug): an axis of more labels than this drops them at an even step


def tick_labels_kept(boxes: list[tuple[float, float]], cur: int, gap: float) -> list[int]:
    """5.5.0: which of the tick labels (x0, x1 each) are drawn: the current one always, then the others from left to right when they
    keep `gap` pixels from every one already kept. 5.25.16 (run 23, item 68): a long axis takes an even step (every second hour), where it read
    "06, 08, 10, 11, 12, 13"; the current label stands in for a neighbour it would overprint. -> indices."""
    n = len(boxes)
    if n > EVEN_TICKS_FROM:
        for step in range(1, n):
            at = list(range(0, n, step))
            if all(boxes[a][1] + gap <= boxes[b][0] for a, b in zip(at, at[1:])):
                clear = [i for i in at if not 0 <= cur < n or i == cur or boxes[i][1] + gap <= boxes[cur][0] or boxes[i][0] >= boxes[cur][1] + gap]
                return sorted(set(clear) | ({cur} if 0 <= cur < n else set()))
    keep = [cur] if 0 <= cur < len(boxes) else []
    for i, (a0, a1) in enumerate(boxes):
        if i == cur:
            continue
        if all(a1 + gap <= boxes[j][0] or a0 >= boxes[j][1] + gap for j in keep):
            keep.append(i)
    return sorted(keep)


def said_once(labels: list[str]) -> list[str]:
    """The labels of a long axis whose periods share a name up to a comma ("Sun 20, 6 am", "Sun 20, noon"): the shared name at its first period, nothing at
    the others."""
    heads = [lb.split(",")[0].strip() for lb in labels]
    if not all("," in lb for lb in labels) or len(set(heads)) < 2 or len(set(heads)) == len(heads):
        return labels
    return [h if i == 0 or heads[i - 1] != h else "" for i, h in enumerate(heads)]


def paint_chart(img, t: float, ch: dict, tokens: dict, *, font_path: str, avoid=None, ramp=None, frame=None, current: int | None = None):
    """The chart panel on a frame: bars (the current row in the emphasis colour, the others lighter), the line on its own axis with a dot on
    the current row, the row labels, the two series' names, and the heat key (Fewer, More) when `ramp` is given (the colours as seen, Field.key_colours); or (5.5.0) a profile along
    the flow with its marker at the flow's front. -> (image, panel rect). 5.24.0 (audit PAR-13): `current` is the current row when the
    caller knows it by something other than the rows' start times (a camera tour: the row of the view the camera is at; -1: no row)."""
    from PIL import Image
    W, H = img.size
    k, f_s, f_t = _fonts(font_path, H, ch)
    pw, ph = panel_size(ch, W, H)
    key = (W, H, pw, ph, tuple(frame) if frame else None, tuple(tuple(a) for a in avoid or []))
    if ch.get("_placed", (None,))[0] != key:              # one place for the whole video, found once
        ch["_placed"] = (key, seated_panel((W, H), pw, ph, avoid, ch["position"], int(16 * k), frame, ch.get("_busy"), ch.get("_land"), ch))
    x0, y0, pw, ph = ch["_placed"][1]
    if frame:
        pw, ph = min(pw, int(frame[2] - frame[0] - 32 * k)), min(ph, int(frame[3] - frame[1] - 32 * k))
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = video_text.pen(over)
    bg = _hex(tokens.get("legend_bg") or tokens["background"])
    ink = _hex(tokens["label"])
    emph = _hex(tokens["emphasis"])
    danger = _hex(((tokens.get("status") or {}).get("danger")) or tokens["emphasis"])
    soft = tuple(int(bg[i] + (emph[i] - bg[i]) * 0.38) for i in range(3))
    d.rounded_rectangle([x0, y0, x0 + pw, y0 + ph], radius=int(6 * k), fill=(*bg, PANEL_ALPHA))
    # 5.25.16 (run 23, item 69): the panel is laid on the frame first and the chart on a sheet of its own; drawn on one sheet, a see-through
    # fill or grid line replaced the panel under it and the map showed inside the chart
    img = img.convert("RGBA")
    img.alpha_composite(over)
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = video_text.pen(over)
    pad = int(10 * k)
    top = y0 + pad
    if ch["title"]:
        d.text((x0 + pad, top), ch["title"], font=f_t, fill=(*ink, 255))
        top += int(f_t.size * 1.35)
    if ch.get("kind") == "profile":
        return _paint_profile(img, over, d, t, ch, x0, y0, pw, ph, top, pad, k, f_s, ink, emph, danger, bg)
    names = " · ".join(x for x in (ch["bar_label"], ch["line_label"]) if x)
    if names:
        d.text((x0 + pad, top), names, font=f_s, fill=(*ink, 200))
        top += int(f_s.size * 1.35)
    key_title = str(ch.get("_key_title") or "")             # 5.25.17 (run 24, item 72): five readers took the untitled ramp for the bars' own
    key_h = int(f_s.size * (3.0 if key_title else 1.6)) if ramp is not None and ch.get("key") else 0
    if ch.get("baseline") is not None:
        _paint_diverging(d, t, ch, x0, y0, pw, ph, top, pad, k, f_s, ink, emph, danger, bg, key_h)
        im = img.convert("RGBA")
        im.alpha_composite(over)
        return im.convert("RGB"), [x0, y0, x0 + pw, y0 + ph]
    rows = ch["rows"]
    n = len(rows)
    cur = chart_current(ch, t) if current is None else int(current)
    bmax = max(r["bar"] for r in rows) or 1.0
    axis_w = 0
    if ch.get("y_axis"):
        ticks = _ticks(0.0, bmax)
        axis_w = int(max(d.textlength(ch["bar_format"].format(v), font=f_s) for v in ticks) + 6 * k)
    left = x0 + pad + axis_w
    bw_all = pw - 2 * pad - axis_w
    slot = bw_all / n
    inv = bool(ch.get("invert"))
    lab_h = int(f_s.size * 1.4)
    if inv:                                            # 5.5.0: bars hang from a baseline at the top (depth reads downward); labels above it
        base_y = top + lab_h
        bottom = y0 + ph - pad - key_h
    else:
        base_y = y0 + ph - pad - lab_h - key_h
        bottom = base_y
    # the current value stands on its own bar; at the panel's right end "12" of 2019 stood over the bar of 2026
    on_bar = not inv and not ch.get("value_label") and all(r["line"] is None for r in rows)
    if ch.get("y_axis") or on_bar:
        top += int(f_s.size * (1.3 if on_bar else 0.6))      # room for that value, and for the axis's top number under the title
    hh = max(4, (bottom - base_y) if inv else (base_y - top))
    lv = [r["line"] for r in rows if r["line"] is not None]
    lmin, lmax = (min(lv), max(lv)) if lv else (0.0, 1.0)
    span = (lmax - lmin) or 1.0
    pts = []
    centers = []
    for i, r in enumerate(rows):
        bx0 = left + i * slot + slot * 0.15
        bx1 = left + (i + 1) * slot - slot * 0.15
        bh = hh * r["bar"] / bmax
        box = [bx0, base_y, bx1, base_y + bh] if inv else [bx0, base_y - bh, bx1, base_y]
        d.rectangle(box, fill=(*(emph if i == cur else soft), 255))
        if r["line"] is not None:
            pts.append(((bx0 + bx1) / 2, base_y - hh * 0.08 - (hh * 0.84) * (r["line"] - lmin) / span))
        centers.append((bx0 + bx1) / 2)
    if ch.get("y_axis"):
        for v in _ticks(0.0, bmax):
            yv = base_y + hh * v / bmax if inv else base_y - hh * v / bmax
            lab = ch["bar_format"].format(v)
            d.text((left - 4 * k - d.textlength(lab, font=f_s), yv - f_s.size * 0.6), lab, font=f_s, fill=(*ink, 170))
            d.line([(left - 2 * k, yv), (x0 + pw - pad, yv)], fill=(*ink, 40), width=1)
    labs = [r["label"] for r in rows]
    if n > 6 and all(calendar_rank(lb) is not None or not re.search(r"\d", lb) for lb in labs):       # January is Jan; "9 Dec" was "9 D", a day "20" and an hour alike
        labs = [lb[:3] for lb in labs]
    if n > 6:
        labs = said_once(labs)
    if all(re.fullmatch(r"\d{1,2}:00", r["label"].strip()) for r in rows) and n > 6:
        labs = [r["label"].strip()[:-3] for r in rows]       # 5.25.16 (run 23, item 68): hours of the day read "00:", "02:"
    wid = [d.textlength(lb, font=f_s) for lb in labs]
    boxes = [(c - w_ / 2, c + w_ / 2) for c, w_ in zip(centers, wid)]
    ly = (top if inv else base_y + int(2 * k))
    for i in tick_labels_kept(boxes, cur, gap=4 * k):            # 5.5.0: the current label never overprints its neighbours
        d.text((boxes[i][0], ly), labs[i], font=f_s, fill=(*ink, 255 if i == cur else 170))
    if len(pts) >= 2:
        d.line(pts, fill=(*danger, 255), width=max(2, int(2 * k)))
    if pts and 0 <= cur < n and rows[cur]["line"] is not None:
        cx, cy = pts[min(cur, len(pts) - 1)]
        rr = max(3, int(3.5 * k))
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(*danger, 255), outline=(*bg, 255))
    if 0 <= cur < n:                                    # 5.24.0: with no current row (a tour between its charted views) no value is printed
        vals = ch["bar_format"].format(rows[cur]["bar"]) + (("  ·  " + ch["line_format"].format(rows[cur]["line"])) if rows[cur]["line"] is not None else "")
        if ch.get("value_label"):
            vals = f"{ch['value_label']}: {vals}"
        tw = d.textlength(vals, font=f_s)
        if on_bar:
            at = (min(max(centers[cur] - tw / 2, x0 + pad + axis_w), x0 + pw - pad - tw), base_y - hh * rows[cur]["bar"] / bmax - f_s.size * 1.25)
        else:
            at = (x0 + pw - pad - tw, y0 + pad)
        d.text(at, vals, font=f_s, fill=(*ink, 255))
    if key_h:
        ky = y0 + ph - pad - int(f_s.size * 1.1)
        if key_title:
            d.text((x0 + pad, ky - int(f_s.size * 1.5)), key_title, font=f_s, fill=(*ink, 255))
        less, more = ch.get("_key_ends") or ("Fewer", "More")           # 5.25.17 (run 24, item 72): the scale's own numbers where they are known
        lw = d.textlength(less, font=f_s)
        kx0, kx1 = x0 + pad + lw + int(6 * k), x0 + pw - pad - d.textlength(more, font=f_s) - int(6 * k)
        d.text((x0 + pad, ky - int(f_s.size * 0.15)), less, font=f_s, fill=(*ink, 255))
        d.text((kx1 + int(6 * k), ky - int(f_s.size * 0.15)), more, font=f_s, fill=(*ink, 255))
        for i in range(int(kx1 - kx0)):
            c = _hex(ramp[int(i / max(1, kx1 - kx0 - 1) * (len(ramp) - 1))])
            d.line([(kx0 + i, ky), (kx0 + i, ky + int(f_s.size * 0.7))], fill=(int(c[0]), int(c[1]), int(c[2]), 255))
    im = img.convert("RGBA")
    im.alpha_composite(over)
    return im.convert("RGB"), [x0, y0, x0 + pw, y0 + ph]


def _signed(fmt: str, v: float) -> str:
    """A formatted value with a true minus sign (U+2212) for a loss, never a hyphen; zero reads as 0, not +0."""
    import re
    s = re.sub(r"^[+\-]0(?=$|[^\d.,])", "0", fmt.format(v))          # +0 and -0 (a rounded small value) read 0
    return s.replace("-", "−")


def diverging_geometry(rows: list[dict], base: float, top: float, bottom: float) -> dict:
    """5.8.0: where the zero line and each bar's ends fall in a panel from `top` to `bottom` (pixels): the scale runs from the largest loss to
    the largest gain of the whole run (zero always inside it), so a revealed bar never rescales the chart. -> {zero_y, y(v), lo, hi, diffs}."""
    diffs = [r["bar"] - base for r in rows]
    lo, hi = min(0.0, min(diffs)), max(0.0, max(diffs))
    span = (hi - lo) or 1.0
    h = max(4.0, bottom - top)

    def y(v: float) -> float:
        return top + (hi - v) / span * h
    return {"zero_y": y(0.0), "y": y, "lo": lo, "hi": hi, "diffs": diffs}


def _paint_diverging(d, t, ch, x0, y0, pw, ph, top, pad, k, f_s, ink, emph, danger, bg, key_h):
    """5.8.0: bars from a baseline: a gain rises from the zero line in the emphasis colour, a loss hangs below it in the danger colour;
    the current row at full strength, the others lighter, the rows after it left out when `reveal` is on; the zero line carries the baseline's
    name, and the current difference is printed top right."""
    rows = ch["rows"]
    n = len(rows)
    cur = chart_current(ch, t)
    base = float(ch["baseline"])
    lab_h = int(f_s.size * 1.4)
    bottom = y0 + ph - pad - lab_h - key_h
    top = top + int(f_s.size * 0.4)
    g = diverging_geometry(rows, base, top, bottom)
    fmt = ch["bar_format"]
    ticks = sorted(set([0.0] + (_ticks(g["lo"], g["hi"]) if ch.get("y_axis") else [])))
    tick_txt = {v: (ch["baseline_label"] if abs(v) < 1e-9 and ch["baseline_label"] else _signed(fmt, v)) for v in ticks}
    axis_w = int(max(d.textlength(s_, font=f_s) for s_ in tick_txt.values()) + 6 * k)
    left = x0 + pad + axis_w
    slot = (pw - 2 * pad - axis_w) / n

    def lighter(c):
        return tuple(int(bg[i] + (c[i] - bg[i]) * 0.42) for i in range(3))
    for v in ticks:
        yv = g["y"](v)
        s_ = tick_txt[v]
        d.text((left - 4 * k - d.textlength(s_, font=f_s), yv - f_s.size * 0.6), s_, font=f_s, fill=(*ink, 255 if abs(v) < 1e-9 else 170))
        if abs(v) >= 1e-9:
            d.line([(left - 2 * k, yv), (x0 + pw - pad, yv)], fill=(*ink, 40), width=1)
    centers = []
    for i, r in enumerate(rows):
        bx0 = left + i * slot + slot * 0.12
        bx1 = left + (i + 1) * slot - slot * 0.12
        centers.append((bx0 + bx1) / 2)
        if ch.get("reveal") and i > cur:
            continue
        dv = g["diffs"][i]
        col = emph if dv >= 0 else danger
        ya, yb = sorted((g["zero_y"], g["y"](dv)))
        if yb - ya < 1:
            yb = ya + 1
        d.rectangle([bx0, ya, bx1, yb], fill=(*(col if i == cur else lighter(col)), 255))
    d.line([(left - 2 * k, g["zero_y"]), (x0 + pw - pad, g["zero_y"])], fill=(*ink, 200), width=max(1, int(1.5 * k)))
    labs = [r["label"] for r in rows]
    keep = sorted({0, n - 1, cur}) if ch.get("labels") == "ends" else list(range(n))
    wid = {i: d.textlength(labs[i], font=f_s) for i in keep}
    boxes = [(centers[i] - wid[i] / 2, centers[i] + wid[i] / 2) for i in keep]
    for j in tick_labels_kept(boxes, keep.index(cur), gap=6 * k):
        i = keep[j]
        bx = min(max(boxes[j][0], left), x0 + pw - pad - wid[i])
        d.text((bx, bottom + int(2 * k)), labs[i], font=f_s, fill=(*ink, 255 if i == cur else 170))
    vals = _signed(fmt, g["diffs"][cur])
    if ch.get("value_label"):
        vals = f"{ch['value_label']}: {vals}"
    tw = d.textlength(vals, font=f_s)
    d.text((x0 + pw - pad - tw, y0 + pad), vals, font=f_s, fill=(*(danger if g["diffs"][cur] < 0 else ink), 255))


def profile_value_at(ch: dict, u: float) -> float:
    """The profile's value at progress u (0 to 1)."""
    xs, ys = ch["_profile"]
    if not len(xs):
        return float("nan")
    x = xs[0] + (xs[-1] - xs[0]) * float(u)
    ok = np.isfinite(ys)
    return float(np.interp(x, xs[ok], ys[ok])) if ok.any() else float("nan")


def x_text(ch: dict, u: float, label: bool = True) -> str:
    xm = ch.get("x_map")
    if not xm:
        return ""
    v = float(xm["from"]) + (float(xm["to"]) - float(xm["from"])) * float(u)
    return f"{ch['x_label'] + ' ' if label and ch.get('x_label') else ''}{tlm.reached(v)}"


def _paint_profile(img, over, d, t, ch, x0, y0, pw, ph, top, pad, k, f_s, ink, emph, danger, bg):
    """5.5.0: the profile: the area under the line (or hanging from the top when inverted), the marker at the flow's front."""
    xs, ys = ch["_profile"]
    u = float(ch["_progress"](t)) if ch.get("_progress") else 0.0
    ok = np.isfinite(ys)
    lo_, hi_ = (float(np.nanmin(ys)), float(np.nanmax(ys))) if ok.any() else (0.0, 1.0)
    inv = bool(ch.get("invert"))
    vals = np.abs(ys) if inv and hi_ <= 0 else ys                   # depths stored as negative elevations read as metres down
    vlo, vhi = (float(np.nanmin(vals)), float(np.nanmax(vals))) if ok.any() else (0.0, 1.0)
    if inv:
        vlo = min(0.0, vlo)
    ticks = _ticks(vlo, vhi) if ch.get("y_axis") else []
    axis_w = int(max([d.textlength(ch["value_format"].format(v), font=f_s) for v in ticks] or [0]) + (6 * k if ticks else 0))
    bottom_lab = int(f_s.size * 1.5) if ch.get("x_map") or ch.get("x_label") else 0
    cx0, cx1 = x0 + pad + axis_w, x0 + pw - pad
    cy0, cy1 = top + int(f_s.size * (0.75 if ticks else 0.2)), y0 + ph - pad - bottom_lab      # the top value's label clear of the title
    span = (vhi - vlo) or 1.0
    sx = lambda x: cx0 + (x - xs[0]) / max(xs[-1] - xs[0], 1e-9) * (cx1 - cx0)       # noqa: E731
    sy = (lambda v: cy0 + (v - vlo) / span * (cy1 - cy0)) if inv else (lambda v: cy1 - (v - vlo) / span * (cy1 - cy0))   # noqa: E731
    pts = [(sx(x), sy(v)) for x, v in zip(xs, vals) if np.isfinite(v)]
    if ch.get("reveal") and ok.any():                    # 5.27.0 (first pass 69-23): it was taken for a profile and changed nothing
        x_now, v_end = cx0 + u * (cx1 - cx0), profile_value_at({"_profile": (xs, vals)}, u)
        pts = [p for p in pts if p[0] < x_now] + ([(x_now, sy(v_end))] if np.isfinite(v_end) and x_now >= pts[0][0] else [])
    if len(pts) >= 2:
        edge = cy0 if inv else cy1
        d.polygon([(pts[0][0], edge)] + pts + [(pts[-1][0], edge)], fill=(*emph, 70))
        d.line(pts, fill=(*emph, 255), width=max(2, int(2 * k)))
    for v in ticks:
        yv = sy(v)
        lab = ch["value_format"].format(v).replace("-", MINUS)
        d.text((cx0 - 4 * k - d.textlength(lab, font=f_s), yv - f_s.size * 0.6), lab, font=f_s, fill=(*ink, 170))
        d.line([(cx0, yv), (cx1, yv)], fill=(*ink, 40), width=1)
    mx = cx0 + u * (cx1 - cx0)
    v_now = profile_value_at({"_profile": (xs, vals)}, u)
    d.line([(mx, cy0), (mx, cy1)], fill=(*ink, 150), width=max(1, int(k)))
    if np.isfinite(v_now):
        my = sy(v_now)
        rr = max(4, int(4.5 * k))
        d.ellipse([mx - rr, my - rr, mx + rr, my + rr], fill=(*danger, 255), outline=(*bg, 255), width=max(1, int(1.5 * k)))
        txt = (f"{ch['y_label']}: " if ch.get("y_label") else (f"{ch['value_label']}: " if ch.get("value_label") else "")) + ch["value_format"].format(tlm.reached(v_now, ch["value_format"])).replace("-", MINUS)
        tw = d.textlength(txt, font=f_s)
        d.text((x0 + pw - pad - tw, y0 + pad), txt, font=f_s, fill=(*ink, 255))
    if bottom_lab:
        a = x_text(ch, 0.0, label=False) if ch.get("x_map") else ""
        b = x_text(ch, 1.0, label=False) if ch.get("x_map") else ""
        now = x_text(ch, u) if ch.get("x_map") else ch.get("x_label", "")
        yb = cy1 + int(2 * k)
        # 5.25.16 (run 23, item 69): the axis's name stands under the middle of the axis (it ran with the marker, off the panel at both ends),
        # and a value that moves with the marker stays inside the panel
        half = d.textlength(now, font=f_s) / 2
        mid = min(max(mx, x0 + pad + half), x0 + pw - pad - half) if ch.get("x_map") else (cx0 + cx1) / 2
        boxes = [(cx0, cx0 + d.textlength(a, font=f_s)), (mid - half, mid + half),
                 (cx1 - d.textlength(b, font=f_s), cx1)]
        texts = [a, now, b]
        for i in tick_labels_kept(boxes, 1, gap=4 * k):
            if texts[i]:
                d.text((boxes[i][0], yb), texts[i], font=f_s, fill=(*ink, 255 if i == 1 else 170))
    im = img.convert("RGBA")
    im.alpha_composite(over)
    return im.convert("RGB"), [x0, y0, x0 + pw, y0 + ph]
