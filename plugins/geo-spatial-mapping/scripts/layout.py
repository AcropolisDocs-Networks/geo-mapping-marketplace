#!/usr/bin/env python3
"""map-layout: the sheet. Templates, the map frame transform, and placement of overlay elements (spec 7.3, 10, 12.1 MAP-SPEC-005).

The frame maps display-CRS coordinates to sheet millimetres (y flipped) with the extent centred and fitted. Overlay elements
(legend, inset, north arrow, scale bar) sit in the frame's corners. Each prefers the corner the spec names, or its default; if
that corner is taken or would cover much of the data, the next corner is tried, and the move is reported.

Templates (M16 export): the five landscape sheets, their portrait variants (letter-portrait, tabloid-portrait, arch-d-portrait, story for the 16:9
slide, square stays square), ISO A4 and A3 in both orientations, and `template: {custom: {w_mm, h_mm}}` (100 to 1,500 mm a side, at most 3:1),
scaled from the nearest built-in template. A template with `footer_fit: true` (square-social, the portrait and A-series sheets, every custom
sheet) fits its footer to its notes at render time and gives the map the room that frees (`fit_footer`).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
from label_engine import Rect  # noqa: E402

CORNERS = ("lower-left", "upper-right", "lower-right", "upper-left")
CORNER_INSET_MM = 3.0
DATA_COVER_LIMIT = 0.30           # an element may cover up to this share of the data before it is moved
GRID = (72, 48)


class LayoutError(ValueError):
    pass


def template_names() -> list[str]:
    d = gc.plugin_root() / "templates"
    return sorted(p.stem for p in d.glob("*.yaml"))


# ---------------------------------------------------------------------------------------------------------------- custom sizes (M16 export)
# `template: {custom: {w_mm, h_mm}}` (or `--template custom:500x700`): a sheet of any size between these bounds. Below 100 mm a side the
# title, legend, inset and scale bar at the smallest legal type sizes leave no room for the map; above 1,500 mm (a 60-inch plotter roll) the
# PNG at even 72 dpi is past the rasterizer's ceiling. A sheet longer than three times its width has no corner room for two overlays.
CUSTOM_MIN_MM, CUSTOM_MAX_MM, CUSTOM_MAX_ASPECT = 100.0, 1500.0, 3.0
CUSTOM_MAX_PIXELS = 100_000_000          # the default PNG dpi of a custom sheet is lowered until the picture is at most this many pixels
import limits as _limits  # noqa: E402 - 5.24.0 (spec one-contract W5; audit L-13): the smallest text by medium, from data/limits.yaml
MIN_FONT_PT = {m: _limits.get("text_min_pt", m) for m in ("print", "slide", "social")}


def custom_size(value) -> tuple[float, float] | None:
    """(w_mm, h_mm) when `value` asks for a custom sheet: {custom: {w_mm, h_mm}} or the string 'custom:WxH' (millimetres); else None."""
    if isinstance(value, dict):
        c = value.get("custom")
        if not isinstance(c, dict) or "w_mm" not in c or "h_mm" not in c:
            raise LayoutError("a custom template is written {custom: {w_mm: N, h_mm: N}}")
        try:
            return float(c["w_mm"]), float(c["h_mm"])
        except (TypeError, ValueError):
            raise LayoutError("custom template: w_mm and h_mm must be numbers (millimetres)") from None
    if isinstance(value, str) and value.lower().startswith("custom:"):
        import re
        m = re.fullmatch(r"custom:\s*([0-9]+(?:\.[0-9]+)?)\s*[x×]\s*([0-9]+(?:\.[0-9]+)?)\s*(?:mm)?", value.strip(), re.I)
        if not m:
            raise LayoutError(f"'{value}': a custom size is written custom:WIDTHxHEIGHT in millimetres, for example custom:500x700")
        return float(m.group(1)), float(m.group(2))
    return None


def _mm_text(v: float) -> str:
    return (f"{v:.1f}".rstrip("0").rstrip(".")).replace(".", "p")


def template_label(value) -> str:
    """The name a template goes by in file names and reports: the template's own name, or custom-<w>x<h>mm (a decimal point written p)."""
    cs = custom_size(value)
    if cs is None:
        return str(value)
    return f"custom-{_mm_text(cs[0])}x{_mm_text(cs[1])}mm"


def custom_problems(w: float, h: float) -> list[str]:
    out = []
    for name, v in (("w_mm", w), ("h_mm", h)):
        if not (CUSTOM_MIN_MM <= v <= CUSTOM_MAX_MM):
            out.append(f"custom template: {name} {v:g} is outside {CUSTOM_MIN_MM:g} to {CUSTOM_MAX_MM:g} mm")
    if w > 0 and h > 0 and max(w / h, h / w) > CUSTOM_MAX_ASPECT:
        out.append(f"custom template: {w:g} x {h:g} mm is longer than {CUSTOM_MAX_ASPECT:g} times its width; the overlays have no corner room")
    return out


def nearest_template(w: float, h: float) -> str:
    """The built-in print template closest in shape (first) and size: the distance is |log aspect| weighted 4 to 1 against |log area|.
    A custom sheet is a print sheet (its type follows the print minimum, 6 pt); the slide, story and square sizes are screen pixels."""
    import math
    best, bd = None, None
    for n in template_names():
        t = gc.load_yaml(gc.plugin_root() / "templates" / f"{n}.yaml")
        if t.get("kind", "print") != "print":
            continue
        W, H = (float(v) for v in t["size_mm"])
        d = 4.0 * abs(math.log((w / h) / (W / H))) + abs(math.log((w * h) / (W * H)))
        if bd is None or d < bd:
            best, bd = n, d
    return best


def custom_template(w: float, h: float) -> dict:
    """A template for a w x h mm sheet, scaled from the nearest built-in one. Margins, the title band, the footer band, the legend's and the
    inset's room, the logo and the type sizes scale by k = sqrt(w h / W H) (type never below the kind's legal minimum); the map region takes
    the rest of the height, so the bands keep their proportions whatever the aspect."""
    import math
    probs = custom_problems(w, h)
    if probs:
        raise LayoutError("; ".join(probs) + " (MAP-SPEC-005)")
    base = nearest_template(w, h)
    t = gc.load_yaml(gc.plugin_root() / "templates" / f"{base}.yaml")
    W, H = (float(v) for v in t["size_mm"])
    k = math.sqrt((w * h) / (W * H))
    r1 = lambda v: round(float(v), 1)                               # noqa: E731
    m = r1(float(t.get("margin_mm", 10)) * k)
    ti, mp_, ft = t["title"], t["map"], t["footer"]
    mf = t.get("map_full") or {**mp_, "y": ti["y"], "h": mp_["y"] + mp_["h"] - ti["y"]}
    gap = (float(ft["y"]) - (float(mp_["y"]) + float(mp_["h"]))) * k
    foot_h = r1(float(ft["h"]) * k)
    foot_y = r1(h - (H - float(ft["y"])) * k)
    title = {"x": m, "y": r1(float(ti["y"]) * k), "w": r1(w - 2 * m), "h": r1(float(ti["h"]) * k)}
    map_y = r1(float(mp_["y"]) * k)
    map_bottom = foot_y - gap
    kind = t.get("kind", "print")
    floor = MIN_FONT_PT.get(kind, 6.0)
    fonts = {key: max(floor, round(float(v) * k * 2) / 2) for key, v in t["fonts"].items()}
    dpi = float(t.get("raster_default_dpi", 300))
    while dpi > 72 and (w / 25.4 * dpi) * (h / 25.4 * dpi) > CUSTOM_MAX_PIXELS:
        dpi -= 10
    return {"name": template_label({"custom": {"w_mm": w, "h_mm": h}}), "label": f"Custom sheet ({w:g} x {h:g} mm, scaled from {base})",
            "kind": kind, "size_mm": [w, h], "margin_mm": m, "custom_from": base, "custom_scale": round(k, 4),
            "title": title, "map": {"x": m, "y": map_y, "w": r1(w - 2 * m), "h": r1(map_bottom - map_y)},
            "map_full": {"x": m, "y": r1(float(mf["y"]) * k), "w": r1(w - 2 * m), "h": r1(map_bottom - float(mf["y"]) * k)},
            "footer": {"x": m, "y": foot_y, "w": r1(w - 2 * m), "h": foot_h}, "footer_fit": True, "fonts": fonts,
            # 0.24.0 (TODO M16): the legend's room follows the sheet's own width and height (within half to twice the area scale), so a long
            # sheet (3:1) gives the legend width rather than height it cannot use
            "legend_max": {"w": r1(float(t["legend_max"]["w"]) * min(max(w / W, k / 2), k * 2)),
                           "h": r1(float(t["legend_max"]["h"]) * min(max(h / H, k / 2), k * 2))},
            "inset_size": {"w": r1(float((t.get("inset_size") or {}).get("w", 52)) * k), "h": r1(float((t.get("inset_size") or {}).get("h", 36)) * k)},
            "logo_height_mm": r1(float(t.get("logo_height_mm", 10)) * k), "raster_default_dpi": int(max(72, dpi))}


SCALED_MAX = 6.0                 # a camera tour's render sheet is at most this many times its template


def scaled_name(base: str, k: float) -> str:
    """5.22.0 (run days 4 to 7, tour frames): the name of `base` drawn on a sheet k times larger ("16x9-slide--x1p6"), see scaled_template."""
    return f"{base}--x{_mm_text(round(float(k), 3))}"


def _scaled_parts(name) -> tuple[str, float] | None:
    import re
    m = re.fullmatch(r"(?P<base>[A-Za-z0-9_.\-]+?)--x(?P<k>[0-9]+(?:p[0-9]+)?)", name) if isinstance(name, str) else None
    if not m:
        return None
    return m.group("base"), float(m.group("k").replace("p", "."))


def scaled_template(base: str, k: float) -> dict:
    """5.22.0 (run days 4 to 7, tour frames): the template `base` on a sheet k times larger, every region, margin, the legend's, locator's and
    logo's room scaled by k and the type, the line floors and the medium's widths kept. A camera tour draws a stop's wider window on it, so
    the stop's view has the print map's own millimetres across it: its symbols, lines and names are the print map's size, not k times it
    (a stop drawn 1.6 times wider on the slide's own sheet showed 694 cell sites at 1.6 times their size, a solid mass). The footer is not
    fitted, so the map region is the template's own shape."""
    if not (1.0 <= float(k) <= SCALED_MAX):
        raise LayoutError(f"template '{scaled_name(base, k)}': a sheet is scaled 1 to {SCALED_MAX:g} times")
    t = dict(load_template(base))
    s = lambda v: round(float(v) * k, 3)                          # noqa: E731
    out = {**t, "size_mm": [s(v) for v in t["size_mm"]], "margin_mm": s(t.get("margin_mm", 10)), "footer_fit": False,
           "name": scaled_name(base, k), "scaled_from": base, "sheet_scale": round(float(k), 4)}
    for key in ("title", "map", "map_full", "footer"):
        if isinstance(t.get(key), dict):
            out[key] = {a: s(v) if a in ("x", "y", "w", "h") else v for a, v in t[key].items()}
    for key in ("legend_max", "inset_size"):
        if isinstance(t.get(key), dict):
            out[key] = {a: s(v) for a, v in t[key].items()}
    out["logo_height_mm"] = s(t.get("logo_height_mm", 10))
    return check_template(out, out["name"])


def load_template(name) -> dict:
    """A template by name (templates/<name>.yaml), or a custom sheet ({custom: {w_mm, h_mm}} or 'custom:WxH'), checked (MAP-SPEC-005).
    5.22.0: '<name>--x<k>' is <name> on a sheet k times larger (scaled_template; a camera tour's renders)."""
    cs = custom_size(name)
    if cs is not None:
        return check_template(custom_template(*cs), template_label(name))
    sc = _scaled_parts(name)
    if sc is not None:
        return scaled_template(*sc)
    if isinstance(name, str) and name.startswith("user.template."):
        return user_template(name)
    p = gc.plugin_root() / "templates" / f"{name}.yaml"
    if not p.is_file() and str(name).endswith("-landscape"):   # arch-d is the landscape sheet: its portrait has a name, so the way up may be said of both
        name = str(name)[:-len("-landscape")]
        p = gc.plugin_root() / "templates" / f"{name}.yaml"
    if not p.is_file():
        raise LayoutError(f"template '{name}' does not exist; choose one of {', '.join(template_names())}, or custom:WIDTHxHEIGHT in mm")
    return check_template(gc.load_yaml(p), name)


def user_template(name: str) -> dict:
    """5.20.0 (run day 2, platform item 5): a template entry of the person's own (user scope, user.template.*): a built-in template by
    another name (template.base) or a custom size (template.custom). Used only while it is active (its last check passed on its body)."""
    import user_sources as us
    try:
        e = us.effective(us._load(name))
    except us.SourceError as ex:
        raise LayoutError(f"template '{name}': {ex}") from None
    if e.get("status") != "active":
        raise LayoutError(f"template '{name}' is your own entry and is not active ({e.get('_src_changed') or e.get('status')}); check it with map-sources test {name}")
    tp = e.get("template") or {}
    if tp.get("base"):
        t = dict(load_template(str(tp["base"])))
    elif isinstance(tp.get("custom"), dict):
        t = custom_template(*custom_size({"custom": tp["custom"]}))
    else:
        raise LayoutError(f"template '{name}' names neither template.base nor template.custom")
    t["name"] = name
    t["user_entry"] = name
    return check_template(t, name)


def check_template(t: dict, name: str) -> dict:
    for key in ("size_mm", "title", "map", "footer", "fonts", "legend_max"):
        if key not in t:
            raise LayoutError(f"template '{name}' lacks '{key}'")
    W, H = t["size_mm"]
    for region in ("title", "map", "footer"):
        r = t[region]
        if r["x"] < 0 or r["y"] < 0 or r["x"] + r["w"] > W + 1e-6 or r["y"] + r["h"] > H + 1e-6:
            raise LayoutError(f"template '{name}': region '{region}' lies outside the sheet (MAP-SPEC-005)")
    tm_, mp, ft = t["title"], t["map"], t["footer"]
    if tm_["y"] + tm_["h"] > mp["y"] + 1e-6 or mp["y"] + mp["h"] > ft["y"] + 1e-6:
        raise LayoutError(f"template '{name}': title, map and footer regions overlap (MAP-SPEC-005)")
    mf = t.get("map_full")
    if mf is not None:
        if mf["x"] < 0 or mf["y"] < 0 or mf["x"] + mf["w"] > W + 1e-6 or mf["y"] + mf["h"] > ft["y"] + 1e-6:
            raise LayoutError(f"template '{name}': region 'map_full' lies outside the sheet or over the footer (MAP-SPEC-005)")
    return t


FOOTER_FIT_PAD_MM = 1.0          # room kept under the last footer line when the footer is fitted to its notes
MAX_FOOTER_LOSS = 0.08           # 5.25.15: the most of its height the map gives a footer whose notes do not fit
MAX_FOOTER_GROWTH = 0.18         # the map region grows by at most this share of its height: the plan's raster and context windows are padded
                                 # by a tenth of the window on each side (map_plan.plan_visible_pad), so the grown frame stays inside them


def fit_footer(tpl: dict, need_mm: float, room_mm: float | None = None) -> float:
    """`footer_fit: true` templates (M16): the footer band shrinks to what its notes need (at least `footer_min_mm`), and the map region,
    with `map_full`, grows down into the room it frees. Changes `tpl` in place; returns the millimetres the map grew (0 when nothing moved,
    negative when the map gave the notes room). `room_mm` is a height the notes are given whatever they need (a video, whose map frame may
    not move when a stop adds a credit)."""
    if not tpl.get("footer_fit"):
        return 0.0
    ft, mp_ = tpl["footer"], tpl["map"]
    need_mm = max(float(need_mm), float(room_mm or 0.0))
    want = max(float(tpl.get("footer_min_mm", 0.0)), float(need_mm) + FOOTER_FIT_PAD_MM)
    grow = min(float(ft["h"]) - want, float(mp_["h"]) * MAX_FOOTER_GROWTH)
    if float(need_mm) > float(ft["h"]) + 0.2:
        # 5.25.15 (run 22, item 64): five required credits needed 26 mm on a slide whose footer holds 21 mm, and the video stopped; the map
        # gives up to MAX_FOOTER_LOSS of its height before the notes are refused
        grow = max(grow, -float(mp_["h"]) * MAX_FOOTER_LOSS)
    elif grow <= 0.5:
        return 0.0
    grow = round(grow, 2)
    tpl["footer"] = {**ft, "y": float(ft["y"]) + grow, "h": float(ft["h"]) - grow}
    tpl["map"] = {**mp_, "h": float(mp_["h"]) + grow}
    if tpl.get("map_full"):
        tpl["map_full"] = {**tpl["map_full"], "h": float(tpl["map_full"]["h"]) + grow}
    tpl["footer_grown_mm"] = grow
    return grow


def _policy_default(key: str, fallback):
    """5.24.0 (spec one-contract W4; audit PS-09): a default read from data/policy.yaml (policy.default_of), so the value drawn is the
    value the deviations table names; `fallback` only for a checkout with no policy file (a test holds it equal to the file)."""
    try:
        import policy as _pol
        v = _pol.default_of(key)
    except Exception:  # noqa: BLE001 - no policy file here
        v = None
    return fallback if v is None else v


def title_placement(spec: dict) -> str:
    """'in-map' (the default: the title sits in a box in the map's upper-left) or 'outside' (the title band above the map).
    5.24.0 (audit PS-09): the default is policy.yaml's `elements.title.placement`, no longer a second literal here."""
    v = (((spec.get("elements") or {}).get("title")) or {}).get("placement") or _policy_default("elements.title.placement", "in-map")
    return "outside" if v == "outside" else "in-map"


def apply_layout(tpl: dict, spec: dict, classic: bool = False) -> dict:
    """The template as the build uses it. In the default layout the map region is `map_full` (it runs up over the title band) and `layout` is
    'in-map'; `classic` (the .pptx and QGIS paths, which place the title and logo themselves) or `elements.title.placement: outside` keeps the
    title band above the map and `layout` is 'classic'."""
    if not classic and tpl.get("map_full") and title_placement(spec) == "in-map":
        return {**tpl, "map": dict(tpl["map_full"]), "layout": "in-map", "overlays": "in-map"}
    # 4.2.0: a title above the map moves the title only. The logo and the other elements keep their in-map places; only the
    # .pptx and QGIS paths (`classic`), which place the title and logo themselves, take the footer logo.
    return {**tpl, "layout": "classic", "overlays": "classic" if classic or not tpl.get("map_full") else "in-map"}


def rect_of(region: dict) -> Rect:
    return Rect(region["x"], region["y"], region["x"] + region["w"], region["y"] + region["h"])


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: one layout resolver
# 5.20.0 (run day 2, platform item 1): 5.0.0 gave every surface one answer for a default (policy.default_of), but map_render, the sheet and the
# web frame still wrote their corners in their own code. Every surface now asks here: the corner of an element is the one the MapSpec names,
# else the standing default's (data/policy.yaml `elements.<el>.position`), else the surface's own fallback below (an element the policy does
# not name, or a template whose overlays sit outside the map). The sheet's rule for its shared elements (one locator for the sheet, in its band)
# is kept beside it, so the three surfaces read one table.
LAYOUT_ELEMENTS = ("title", "legend", "logo", "inset_map", "north_arrow", "scale_bar", "data_table")
FALLBACK_CORNER = {"title": "upper-left", "legend": "upper-right", "logo": "lower-left", "inset_map": "lower-right", "north_arrow": "upper-right",
                   "scale_bar": "lower-left", "data_table": "upper-left"}
OUTSIDE_CORNER = {"legend": "lower-left", "logo": "lower-right", "scale_bar": "lower-right"}     # overlays outside the map (the classic layout)
SHEET_SHARED = {"extent": "union", "scale": "same", "legend": "each", "locator": "one", "north_arrow": "one", "scale_bar": "one", "sources": "one"}
SHEET_PLACE = {"logo": "footer", "locator": "band", "legend": "band", "north_arrow": "band", "scale_bar": "band", "title": "band"}
WEB_EDGE_PX = 8


def default_corner(element: str, inmap: bool = True, policy_doc: dict | None = None) -> str:
    """The standing default corner of one element: policy.yaml's `elements.<element>.position` on an in-map layout, the surface fallback else."""
    if not inmap and element in OUTSIDE_CORNER:
        return OUTSIDE_CORNER[element]
    try:
        import policy as _pol
        v = _pol.default_of(f"elements.{element}.position", policy_doc)
    except Exception:  # noqa: BLE001 - no policy file (a bare checkout): the fallback table, which matches policy.yaml
        v = None
    return str(v) if v in CORNERS else FALLBACK_CORNER.get(element, "upper-left")


def corner(element: str, els: dict | None = None, inmap: bool = True, policy_doc: dict | None = None) -> tuple[str, bool]:
    """(corner, locked) for one element. A corner the MapSpec names is kept (locked); `position: auto` starts at the default and may move to a
    corner with less data under it (0.2.1: defaults always apply, moving is asked for); no position: the default, locked."""
    cfg = (els or {}).get(element) or {}
    p = cfg.get("position") if isinstance(cfg, dict) else None
    d = default_corner(element, inmap, policy_doc)
    if p == "auto":
        return d, False
    return (str(p) if p else d), True


def resolve(surface: str = "map", els: dict | None = None, inmap: bool = True, shared: dict | None = None, policy_doc: dict | None = None) -> dict:
    """The places of every element on one surface: 'map' (the print map), 'sheet' (a comparison sheet or contact sheet) or 'web' (the web
    frame). -> {element: {corner, locked, from}} and, for a sheet, {element: {..., rule, where}} with the sheet's shared rule beside it."""
    if surface not in ("map", "sheet", "web"):
        raise LayoutError(f"unknown layout surface {surface!r}")
    out = {}
    for el in LAYOUT_ELEMENTS:
        c, locked = corner(el, els, inmap, policy_doc)
        named = isinstance((els or {}).get(el), dict) and (els or {}).get(el, {}).get("position") not in (None, "auto")
        out[el] = {"corner": c, "locked": locked, "from": "spec" if named else "policy"}
    if surface == "sheet":
        sh = {**SHEET_SHARED, **(shared or {})}
        for el, key in (("inset_map", "locator"), ("legend", "legend"), ("north_arrow", "north_arrow"), ("scale_bar", "scale_bar")):
            out[el]["rule"] = sh[key]
            out[el]["where"] = "band" if sh[key] in ("one", "shared") else ("panel" if sh[key] == "each" else "none")
        out["logo"]["where"] = SHEET_PLACE["logo"]                  # the sheet's logo is in its footer, on the policy's side
    if surface == "web":
        out["logo"]["css"] = web_css(out["logo"]["corner"])
    return out


def web_css(corner_name: str, edge_px: int = WEB_EDGE_PX) -> str:
    """The CSS offsets that put an absolutely placed element in a corner of the web map: lower-left -> 'left:8px;bottom:8px'."""
    if corner_name not in CORNERS:
        corner_name = "lower-left"
    v = "bottom" if corner_name.startswith("lower") else "top"
    h = "left" if corner_name.endswith("left") else "right"
    return f"{h}:{edge_px}px;{v}:{edge_px}px"


@dataclass
class Frame:
    rect: Rect
    scale: float                 # sheet mm per display unit
    cx: float
    cy: float
    inner: Rect | None = None    # the part of `rect` the data is fitted into (the rest is room for overlays)

    def __post_init__(self):
        if self.inner is None:
            self.inner = self.rect

    @property
    def _ox(self) -> float:
        return (self.inner.x0 + self.inner.x1) / 2

    @property
    def _oy(self) -> float:
        return (self.inner.y0 + self.inner.y1) / 2

    @classmethod
    def fit(cls, rect: Rect, extent, padding_pct: float = 5.0, reserve: tuple = (0.0, 0.0, 0.0, 0.0)) -> "Frame":
        """Fit the extent into `rect`, centred. `reserve` = (left, top, right, bottom) mm kept free of data for overlays."""
        xmin, ymin, xmax, ymax = (float(v) for v in extent)
        ew, eh = max(xmax - xmin, 1e-9), max(ymax - ymin, 1e-9)
        l, t, r, b = reserve
        inner = Rect(rect.x0 + l, rect.y0 + t, rect.x1 - r, rect.y1 - b)
        pad = 1.0 - 2 * padding_pct / 100.0
        scale = min(inner.w * pad / ew, inner.h * pad / eh)
        return cls(rect, scale, (xmin + xmax) / 2, (ymin + ymax) / 2, inner)

    def panned(self, dx_mm: float, dy_mm: float) -> "Frame":
        """1.3.0 (R1-FIT): the same frame with the data moved dx mm right and dy mm down on the sheet (a shift of cx, cy: `to_mm`, `visible` and
        the scale bar's arithmetic are unchanged)."""
        if not dx_mm and not dy_mm:
            return self
        return Frame(self.rect, self.scale, self.cx - dx_mm / self.scale, self.cy + dy_mm / self.scale, self.inner)

    @property
    def visible(self) -> tuple[float, float, float, float]:
        """The display-coordinate window the whole rect shows (the reserved strips show more map, not less)."""
        x0, y0 = self.to_display(self.rect.x0, self.rect.y1)
        x1, y1 = self.to_display(self.rect.x1, self.rect.y0)
        return (float(x0), float(y0), float(x1), float(y1))

    def to_mm(self, x, y):
        mx = self._ox + (np.asarray(x, dtype="float64") - self.cx) * self.scale
        my = self._oy - (np.asarray(y, dtype="float64") - self.cy) * self.scale
        return mx, my

    def to_display(self, mx, my):
        x = self.cx + (np.asarray(mx, dtype="float64") - self._ox) / self.scale
        y = self.cy - (np.asarray(my, dtype="float64") - self._oy) / self.scale
        return x, y


def layout_parts(geoms) -> np.ndarray:
    """The geometries the layout's grids are tested against: every multi-part feature as its parts (2.0.0), missing and empty ones left out.
    What lies under a cell is the same; the tree can then tell which few parts are near it."""
    import shapely
    arr = np.asarray(geoms, dtype=object)
    if not len(arr):
        return arr
    keep = ~shapely.is_missing(arr)
    keep[keep] &= ~shapely.is_empty(arr[keep])
    arr = arr[keep]
    if not len(arr) or int(shapely.get_num_geometries(arr).max()) <= 1:
        return arr
    return np.asarray(shapely.get_parts(arr), dtype=object)


def occupancy(frame: Frame, geoms, tree=None) -> np.ndarray:
    """A coarse boolean grid over the frame: True where a data feature lies under the cell centre. `tree` is an STRtree of `geoms` the
    caller already has (the renderer builds one for every layout it tries, M16)."""
    import shapely
    gx, gy = GRID
    xs = frame.rect.x0 + (np.arange(gx) + 0.5) * frame.rect.w / gx
    ys = frame.rect.y0 + (np.arange(gy) + 0.5) * frame.rect.h / gy
    X, Y = np.meshgrid(xs, ys)
    dx, dy = frame.to_display(X.ravel(), Y.ravel())
    occ = np.zeros(gx * gy, dtype=bool)
    if len(geoms):
        tree = tree if tree is not None else shapely.STRtree(np.asarray(geoms, dtype=object))
        pts = shapely.points(dx, dy)
        # a point or a thin line rarely passes under a cell centre, so a cell counts as data when a feature lies within half a cell of its centre
        half_cell = 0.5 * frame.rect.w / gx / frame.scale
        pairs = tree.query(pts, predicate="dwithin", distance=half_cell)
        occ[np.unique(pairs[0])] = True
    return occ.reshape(gy, gx)


def cover(frame: Frame, occ: np.ndarray, r: Rect) -> float:
    gy, gx = occ.shape
    i0 = max(0, int((r.x0 - frame.rect.x0) / frame.rect.w * gx))
    i1 = min(gx, int(np.ceil((r.x1 - frame.rect.x0) / frame.rect.w * gx)))
    j0 = max(0, int((r.y0 - frame.rect.y0) / frame.rect.h * gy))
    j1 = min(gy, int(np.ceil((r.y1 - frame.rect.y0) / frame.rect.h * gy)))
    sub = occ[j0:j1, i0:i1]
    return float(sub.mean()) if sub.size else 0.0


def covered_fraction(frame: Frame, occ: np.ndarray | None, rects: list[Rect]) -> float:
    """Share of the data grid cells that any of the rects lies over (0 when there is no data)."""
    if occ is None or not occ.any():
        return 0.0
    gy, gx = occ.shape
    mask = np.zeros_like(occ, dtype=bool)
    for r in rects:
        i0 = max(0, int((r.x0 - frame.rect.x0) / frame.rect.w * gx))
        i1 = min(gx, int(np.ceil((r.x1 - frame.rect.x0) / frame.rect.w * gx)))
        j0 = max(0, int((r.y0 - frame.rect.y0) / frame.rect.h * gy))
        j1 = min(gy, int(np.ceil((r.y1 - frame.rect.y0) / frame.rect.h * gy)))
        mask[j0:j1, i0:i1] = True
    return float((mask & occ).sum() / occ.sum())


def window_on_more(occ: np.ndarray | None) -> bool:
    """The data runs on past every side of the map: some of the cells along each edge of its frame hold it (WINDOW_EDGE_SHARE). Such a map
    is a window onto more: made smaller it only shows more of it, and no corner comes clear."""
    if occ is None or min(occ.shape) < 4:
        return False
    return all(float(np.asarray(e, dtype=bool).mean()) >= WINDOW_EDGE_SHARE for e in (occ[0], occ[-1], occ[:, 0], occ[:, -1]))


WINDOW_EDGE_SHARE = _limits.get("window_edge_share")
WINDOW_LOCATOR_COVER = _limits.get("window_locator_cover_max")
HIDDEN_PART_SHARE = 0.5     # 5.25.11 (run 18, item 52 issue 16): a part of the data at least this much under a box is hidden by it


def hides_a_part(frame: Frame, geoms, rect: Rect, tree=None, share: float = HIDDEN_PART_SHARE) -> bool:
    """Whether a box on the sheet hides a whole piece of the data: an island, a département or a point (at least `share` of a part's area or
    length under it, or a point inside it). A locator over 1% of France's cells was within the limit, and it hid Corsica."""
    return parts_hidden(frame, geoms, rect, tree=tree, share=share, most=1) > 0


POINT_MARK_MM = _limits.get("point_mark_half_mm")   # 5.29.0: the half width of a point's mark: a north arrow stood on a town whose centre lay just below it


def cover_by(c: dict, name: str, geoms, over: float) -> float:
    """The share of the data's cells the element `name` of a trial layout lies over, and more than `over` where it hides one of the map's
    points: a dozen parks of Washington are no hundredth of four states' parks, and the subtitle lay on them."""
    rect = c["placed"][name]["rect"]
    share = covered_fraction(c["frame"], c["occ"], [rect])
    pts = [g for g in geoms if g is not None and g.geom_type in ("Point", "MultiPoint")] if share <= over and geoms is not None else []
    return max(share, over * 2) if pts and hides_a_part(c["frame"], pts, rect) else share


def parts_hidden(frame: Frame, geoms, rect: Rect, tree=None, share: float = HIDDEN_PART_SHARE, most: int = 100) -> int:
    """How many whole pieces of the data a box on the sheet hides, counted up to `most` (hides_a_part)."""
    import shapely
    from shapely.geometry import box as _box
    if geoms is None or not len(geoms):
        return 0
    x0, y0 = frame.to_display(rect.x0, rect.y1)
    x1, y1 = frame.to_display(rect.x1, rect.y0)
    b = _box(float(min(x0, x1)), float(min(y0, y1)), float(max(x0, x1)), float(max(y0, y1)))
    near = _box(*(v + q * abs(x1 - x0) / max(rect.w, 1e-9) * POINT_MARK_MM for v, q in zip(b.bounds, (-1, -1, 1, 1), strict=True)))      # a point is hidden with its mark
    idx = tree.query(near) if tree is not None else range(len(geoms))
    n = 0
    for i in idx:
        g = geoms[int(i)]
        if g is None or g.is_empty or not g.intersects(near):
            continue
        for part in shapely.get_parts(g):
            if part.is_empty or not part.intersects(near if part.geom_type == "Point" else b):
                continue
            whole = 0.0 if part.geom_type == "Point" else part.area if part.area > 0 else part.length
            if part.geom_type == "Point" or whole > 0 and (part.intersection(b).area if part.area > 0 else part.intersection(b).length) >= share * whole:
                n += 1
                if n >= most:
                    return n
    return n


def corner_rect(frame_rect: Rect, corner: str, w: float, h: float, inset: float = CORNER_INSET_MM) -> Rect:
    x0 = frame_rect.x0 + inset if corner.endswith("left") else frame_rect.x1 - inset - w
    y0 = frame_rect.y0 + inset if corner.startswith("upper") else frame_rect.y1 - inset - h
    return Rect(x0, y0, x0 + w, y0 + h)


def _stacked(area: Rect, corner: str, w: float, h: float, blockers: list[Rect], gap: float = 1.5) -> list[Rect]:
    """Candidates in the same corner column as `corner`, moved clear of the elements already there (up from a lower corner, down from an upper one)."""
    base = corner_rect(area, corner, w, h)
    out = []
    for b in blockers:
        if not (base.x0 < b.x1 + gap and base.x1 > b.x0 - gap):
            continue
        y0 = b.y0 - gap - h if corner.startswith("lower") else b.y1 + gap
        out.append(Rect(base.x0, y0, base.x1, y0 + h))
    return out


CLEAR_ROOM_MM = _limits.get("clear_element_room_mm")      # an element that is to stand clear keeps this far from the data
CLEAR_STEPS = int(_limits.get("clear_places_count"))
LEAN_MAX = _limits.get("data_lean_max")
BESIDE_GAP_MM = 2.0           # an element set beside another keeps this far from it; an item's gap_mm says otherwise (5.5.0)


def place_overlays(frame: Frame, occ: np.ndarray | None, items: list[dict], banner_h: float = 0.0, blocked=()) -> dict:
    """items: [{name, w, h, prefer, locked, beside?, side?}] in priority order. Returns {name: {rect, corner, moved_from, reason, cover}}.

    `prefer` is a corner name. `locked` means the corner was named (by the spec or the default layout): it is kept unless it overlaps another element.
    An element whose corner is taken stacks next to what is there (above it in a lower corner, below it in an upper one) before another corner is tried.
    `clear`: it leaves its corner for one that hides less, however little it hides there (the scale bar of a detail inset).
    `blocked`: boxes no unlocked element takes (elements.keep_clear: the title of a detail inset). `beside` names an element already placed; this one goes on its `side` ('left' or 'right'), aligned with the anchor's top (bottom in a lower corner), when it fits there.
    """
    placed: dict[str, dict] = {}
    area = Rect(frame.rect.x0, frame.rect.y0 + banner_h, frame.rect.x1, frame.rect.y1)

    def free(r: Rect) -> bool:
        return r.inside(frame.rect) and not any(r.grown(1.0).hits(p["rect"]) for p in placed.values())

    for it in items:
        order = [it["prefer"]] + [c for c in CORNERS if c != it["prefer"]]
        best = None
        pref_issue = None
        cands: list[tuple[str, Rect, bool]] = []
        anchor = placed.get(it.get("beside") or "")
        if anchor is not None:
            a = anchor["rect"]
            low = anchor["corner"].startswith("lower")
            y0 = a.y1 - it["h"] if low else a.y0
            gap = float(it.get("gap_mm", BESIDE_GAP_MM))      # 5.5.0 (Q-11): the north arrow keeps 3 mm from the legend box
            if it.get("side") == "stack":                  # 5.10.0: under the anchor in an upper corner, above it in a lower one, on its outer edge
                right = anchor["corner"].endswith("right")
                x0 = a.x1 - it["w"] if right else a.x0
                y0s = a.y0 - gap - it["h"] if low else a.y1 + gap
                cands.append((anchor["corner"], Rect(x0, y0s, x0 + it["w"], y0s + it["h"]), True))
            elif it.get("side", "left") == "left":
                cands.append((anchor["corner"], Rect(a.x0 - gap - it["w"], y0, a.x0 - gap, y0 + it["h"]), True))
            else:
                cands.append((anchor["corner"], Rect(a.x1 + gap, y0, a.x1 + gap + it["w"], y0 + it["h"]), True))
        for k, corner in enumerate(order):
            cands.append((corner, corner_rect(area, corner, it["w"], it["h"]), k == 0))
            if k == 0:
                for r in _stacked(area, corner, it["w"], it["h"], [p["rect"] for p in placed.values() if p["corner"] == corner]):
                    cands.append((corner, r, True))
        near = CLEAR_ROOM_MM if it.get("clear") else 0.0      # a bar beside a dot took the place of the dot's name
        if near:                                            # and where every corner has something, a place along the top or the bottom edge
            for corner in dict.fromkeys(order):
                r0 = corner_rect(area, corner, it["w"], it["h"])
                free_w = (area.w - it["w"] - 2 * CORNER_INSET_MM) / 2
                cands += [(corner, Rect(r0.x0 + d, r0.y0, r0.x1 + d, r0.y1), False)
                          for d in (free_w * k / CLEAR_STEPS * (1 if corner.endswith("left") else -1) for k in range(1, CLEAR_STEPS + 1)) if free_w > 0]
        for n, (corner, r, is_pref) in enumerate(cands):
            if not r.inside(frame.rect):
                if is_pref and pref_issue is None:
                    pref_issue = "does not fit there"
                continue
            if any(r.grown(1.0).hits(p["rect"]) for p in placed.values()) or not it.get("locked") and any(r.hits(b) for b in blocked):
                if is_pref and pref_issue is None:
                    pref_issue = "is taken by another element"
                continue
            cv = cover(frame, occ, r.grown(near) if near else r) if occ is not None else 0.0
            if is_pref and (cv <= (0.0 if it.get("clear") else DATA_COVER_LIMIT) or it.get("locked")):
                best = (corner, r, cv)
                break
            if is_pref and pref_issue is None:
                pref_issue = f"would cover {cv:.0%} of the data"
            if best is None or cv < best[2]:
                best = (corner, r, cv)
        if best is None:
            raise LayoutError(f"no room for the {it['name']} ({it['w']:.0f} x {it['h']:.0f} mm) in the map frame (MAP-SPEC-005)")
        corner, r, cv = best
        moved = corner != it["prefer"]
        placed[it["name"]] = {"rect": r, "corner": corner, "cover": round(cv, 3), "moved_from": it["prefer"] if moved else None,
                              "reason": (f"{it['prefer']} {pref_issue}" if pref_issue else f"it stands with the {it['beside']}" if anchor is not None else "it hides less there") if moved else None}
    return placed


# ---------------------------------------------------------------------------------------------------------------- 1.3.0 (R1-FIT): move first
FOCUS_RES = 2           # the pan search's grid is twice the occupancy grid's resolution


def pan_room(frame: Frame, data_bbox_mm: tuple, padding_pct: float) -> tuple[float, float, float, float]:
    """(dx_min, dx_max, dy_min, dy_max) mm: how far the data may move and keep its box, with the padding, inside the map frame."""
    bx0, by0, bx1, by1 = data_bbox_mm
    r = frame.rect
    px, py = r.w * padding_pct / 100.0, r.h * padding_pct / 100.0
    lo_x, hi_x = r.x0 + px - bx0, r.x1 - px - bx1
    lo_y, hi_y = r.y0 + py - by0, r.y1 - py - by1
    return (min(0.0, lo_x), max(0.0, hi_x), min(0.0, lo_y), max(0.0, hi_y))


def focus_grid(frame: Frame, geoms, room: tuple, tree=None) -> dict | None:
    """The focus area's cells (the `focus:` layer, or the data) on a grid FOCUS_RES times finer than GRID, over the frame grown by the pan room, as
    a summed-area table, built once per frame. -> {sat, x0, y0, cw, ch, nx, ny, total} or None when there is nothing to cover."""
    import shapely
    if geoms is None or not len(geoms):
        return None
    gx, gy = GRID[0] * FOCUS_RES, GRID[1] * FOCUS_RES
    cw, ch = frame.rect.w / gx, frame.rect.h / gy
    dx0, dx1, dy0, dy1 = room
    # the data moves by (dx, dy) on the sheet; an element at r then lies over the data cells at r - (dx, dy): the grid reaches that far
    x0 = frame.rect.x0 - max(0.0, dx1) - cw
    x1 = frame.rect.x1 - min(0.0, dx0) + cw
    y0 = frame.rect.y0 - max(0.0, dy1) - ch
    y1 = frame.rect.y1 - min(0.0, dy0) + ch
    nx, ny = max(1, int(np.ceil((x1 - x0) / cw))), max(1, int(np.ceil((y1 - y0) / ch)))
    xs = x0 + (np.arange(nx) + 0.5) * cw
    ys = y0 + (np.arange(ny) + 0.5) * ch
    X, Y = np.meshgrid(xs, ys)
    dx_, dy_ = frame.to_display(X.ravel(), Y.ravel())
    tree = tree if tree is not None else shapely.STRtree(np.asarray(geoms, dtype=object))
    pairs = tree.query(shapely.points(dx_, dy_), predicate="dwithin", distance=0.5 * cw / frame.scale)
    occ = np.zeros(nx * ny, dtype=np.int32)
    occ[np.unique(pairs[0])] = 1
    occ = occ.reshape(ny, nx)
    total = int(occ.sum())
    if not total:
        return None
    sat = np.zeros((ny + 1, nx + 1), dtype=np.int64)
    sat[1:, 1:] = occ.cumsum(0).cumsum(1)
    return {"sat": sat, "x0": x0, "y0": y0, "cw": cw, "ch": ch, "nx": nx, "ny": ny, "total": total}


def _rect_cells(fg: dict, r: Rect, dx: float, dy: float) -> int:
    i0 = int(np.clip(np.floor((r.x0 - dx - fg["x0"]) / fg["cw"] + 0.5), 0, fg["nx"]))
    i1 = int(np.clip(np.floor((r.x1 - dx - fg["x0"]) / fg["cw"] + 0.5), 0, fg["nx"]))
    j0 = int(np.clip(np.floor((r.y0 - dy - fg["y0"]) / fg["ch"] + 0.5), 0, fg["ny"]))
    j1 = int(np.clip(np.floor((r.y1 - dy - fg["y0"]) / fg["ch"] + 0.5), 0, fg["ny"]))
    if i1 <= i0 or j1 <= j0:
        return 0
    s = fg["sat"]
    return int(s[j1, i1] - s[j0, i1] - s[j1, i0] + s[j0, i0])


def focus_cover(fg: dict | None, rects: list[Rect], dx: float = 0.0, dy: float = 0.0) -> float:
    """The share of the focus area the rects lie over with the data moved by (dx, dy). The elements never overlap (place_overlays keeps them 1 mm
    apart), so the sum of their cells is the cells of their union."""
    if fg is None:
        return 0.0
    return sum(_rect_cells(fg, r, dx, dy) for r in rects) / fg["total"]


def level(frame: Frame, data_bbox_mm: tuple, pan: tuple, overlay_rects: list[Rect], fg: dict | None, limit: float, room: tuple) -> tuple | None:
    """The move of the data that leaves the room above and below it more even, where `pan` left a fifth of the sheet's height more on one side
    (the lower third of London's map was empty), and the elements still cover no more than the limit. None where it stays as it is."""
    (dx, dy), r = pan, frame.rect

    def lean(v: float) -> float:
        return abs((data_bbox_mm[1] + v - r.y0) - (r.y1 - data_bbox_mm[3] - v)) / r.h
    if fg is None or lean(dy) <= LEAN_MAX:
        return None
    ways = sorted((float(v) for v in np.linspace(room[2], room[3], 33) if lean(v) < lean(dy) - 0.05), key=lean)
    return next(((dx, round(v, 3)) for v in ways if focus_cover(fg, overlay_rects, dx, v) <= limit), None)


def pan_offsets(frame: Frame, data_bbox_mm: tuple, overlay_rects: list[Rect], fg: dict | None, limit: float, room: tuple) -> dict:
    """The smallest move of the data that brings the elements' cover of the focus area to `limit` or under (R1-FIT step 2).

    Candidates: a 9 x 9 lattice over the room, plus the exact moves that clear each element's inner edge (the data box beside or below it), each
    with the other axis at 0 and at its own clearing moves. Each is scored by cover; the nearest one at the limit wins. When none reaches it, the
    one with the least cover (then the shortest move). -> {dx, dy, cover_before, cover_after, reached, tried}."""
    before = focus_cover(fg, overlay_rects)
    out = {"dx": 0.0, "dy": 0.0, "cover_before": before, "cover_after": before, "reached": before <= limit, "tried": 1}
    if fg is None or before <= limit:
        return out
    dx0, dx1, dy0, dy1 = room
    if dx1 - dx0 < 0.05 and dy1 - dy0 < 0.05:
        return out
    bx0, by0, bx1, by1 = data_bbox_mm
    gap = 1.0
    xs = set(np.linspace(dx0, dx1, 9).tolist()) | {0.0}
    ys = set(np.linspace(dy0, dy1, 9).tolist()) | {0.0}
    for r in overlay_rects:
        xs |= {r.x1 + gap - bx0, r.x0 - gap - bx1}
        ys |= {r.y1 + gap - by0, r.y0 - gap - by1}
    xs = {min(max(x, dx0), dx1) for x in xs}
    ys = {min(max(y, dy0), dy1) for y in ys}
    cands = sorted({(round(x, 3), round(y, 3)) for x in xs for y in ys}, key=lambda c: (c[0] ** 2 + c[1] ** 2, abs(c[0]), abs(c[1])))
    best = None
    for x, y in cands:
        cv = focus_cover(fg, overlay_rects, x, y)
        if cv <= limit:
            return {"dx": float(x), "dy": float(y), "cover_before": before, "cover_after": cv, "reached": True, "tried": len(cands)}
        if best is None or cv < best[0] - 1e-12:
            best = (cv, x, y)
    cv, x, y = best
    if cv >= before:
        return {**out, "tried": len(cands)}
    return {"dx": float(x), "dy": float(y), "cover_before": before, "cover_after": cv, "reached": False, "tried": len(cands)}
