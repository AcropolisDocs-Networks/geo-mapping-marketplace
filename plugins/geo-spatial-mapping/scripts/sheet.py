#!/usr/bin/env python3
"""sheet: two to six maps on one sheet with one shared frame (1.3.0, R1-PANEL; a panel or diptych sheet).

    build_map.py --spec sheet.yaml --out DIR          a file with a top-level `sheet_version` is a SheetSpec (schemas/sheetspec.schema.json)

    sheet_version: 1
    id: phoenix-heat-diptych
    template: tabloid-landscape
    title: {text: "Phoenix: Shade and Heat", subtitle: "Tree canopy and land surface temperature, July 2026"}
    arrangement: {columns: 2, rows: 1, gap_mm: 6, caption: below}     # at most 6 panels
    shared:
      extent: union        # union | first | each
      scale: same          # same | each (each only with extent: each; MAP-PNL-004)
      legend: each         # shared | each | none
      locator: one         # one | each | none
      north_arrow: one     # one | each | none
      scale_bar: one       # one | each | none
      sources: one         # one consolidated Sources line for the sheet
    panels:
      - spec: canopy.yaml
        caption: "Shade: tree canopy share"
      - base: canopy.yaml                    # or a second spec
        override: {layers: [{id: lst, source: {path: data/lst_jul2026.tif}}]}
        caption: "Heat: land surface temperature"

How the panels share one frame. The sheet's title band, footer and source line come from the template; the map area is cut into equal panel
rects with a caption band each. What is shared (`one`, `shared`) is drawn once, in a band on the side or bottom with the most room, never inside
a panel. With `legend: each` every panel keeps the same legend room, the largest panel legend's. The frame is computed once (the union of the
panels' extents, or the first's) and handed to every panel's render (`map_render.render(plan, frame=...)`), so the frames are identical by
construction. Panels that classify the same field of the same layer share their class edges (the atlas rule); every panel takes the first
panel's display CRS. The atlas's contact sheet is drawn on this path too (`contact`), up to 24 tiles with one shared legend.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import credits  # noqa: E402
import gmap_common as gc  # noqa: E402
import geo_locale as gl  # noqa: E402
import layout as lo  # noqa: E402
import limits  # noqa: E402
import legend_draw as ld  # noqa: E402
from display import frame as framing  # noqa: E402
from display import key as mapkey  # noqa: E402
from display import record as display_record  # noqa: E402
import geom as gk  # noqa: E402
from display import shared as shared_classes  # noqa: E402

PANEL_MAX = 6
CONTACT_MAX = 24
CAPTION_MM = 6.0
CAPTION_LINES = 2                   # 2.0.0: a caption wider than its panel wraps to this many lines (a story beat's line); the rest is cut with an ellipsis
BAND_GAP_MM = 4.0
LEGEND_MAX_SHARE = 0.3             # a panel's own legend (legend: each) is at most this share of the panel's width; its title wraps
PANEL_MIN_MM = 40.0                 # MAP-PNL-006: below this a panel cannot hold its labels at the template's minimum type size
SHARED_DEFAULTS = dict(lo.SHEET_SHARED)      # 5.20.0 (run day 2, platform item 1): the sheet's rules live beside the corners, in layout.resolve
ELEMENT_OF = {"legend": "legend", "locator": "inset_map", "north_arrow": "north_arrow", "scale_bar": "scale_bar"}
GROUP_OF = {"legend": "gm-legend", "locator": "gm-inset", "north_arrow": "gm-north", "scale_bar": "gm-scalebar"}
# 5.24.0 (spec one-contract W4; audits PS-05, BLD-03, PS-06): the sheet's own settings that stand for a standing default (data/policy.yaml).
# A sheet-wide `none` takes a default element off every panel, and the sheet's pack is every panel's: each is the sheet's deviation, explained
# by the SheetSpec's own `asks:`, counted once, and put back on the road when nobody asked.
SHEET_RULE_KEYS = {"shared.legend": "elements.legend.on", "shared.locator": "elements.inset_map.on", "shared.north_arrow": "elements.north_arrow.on",
                   "shared.scale_bar": "elements.scale_bar.on", "style.pack": "style.pack"}
# what a panel says about furniture the sheet draws once, or about a footer a panel does not have, is not the sheet's finding
SHEET_OWNED = ("MAP-LIC-011", "MAP-CART-020", "MAP-CART-021")


class SheetError(ValueError):
    def __init__(self, message: str, fid: str = "MAP-PNL-001"):
        super().__init__(message)
        self.fid = fid


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def carry(f: dict, k: int, sh: dict, titled: bool = True) -> dict | None:
    """A panel's finding as the sheet's: marked with its panel ("[panel 2] ..."), or None when it is about something the sheet draws for
    the panels (the shared legend, the scale bar and north arrow in the band, the one Sources line, the sheet's footer, the sheet's title).
    5.24.0 (audit BLD-03): with `shared.legend: none` nobody draws a legend, so a panel's MAP-CART-005 stays, as on a single map; with
    `each` the panel's own legend switch is the panel's."""
    fid = f.get("id")
    msg = str(f.get("message") or "")
    if fid in SHEET_OWNED:
        return None
    if fid == "MAP-CART-013" and titled and "title is off" in msg:
        return None                          # a panel's title is never drawn on a sheet: the sheet's own title states the message
    if str(fid).startswith("MAP-TEXT-"):
        return None                          # 5.24.0: the title rules read a panel's own title block, which a sheet never draws; the sheet's
        #                                      title, subtitle and tagline are linted as the sheet's (lint_run.text_checks)
    if fid == "MAP-CART-005" and sh.get("legend") in ("one", "shared"):
        return None
    if fid == "MAP-SPEC-007" and "has draw: false" in msg:
        return None                          # a story's panel leaves out the layers of the other beats
    if fid == "MAP-SPEC-005" and "footer notes need" in msg:
        return None                          # 2.0.0: a panel has no footer of its own: the sources and the disclaimer are in the sheet's footer
    return {**f, "message": f"[panel {k + 1}] {msg}", "panel": k + 1}


def is_sheet(path) -> bool:
    try:
        d = gc.load_yaml(Path(path))
    except Exception:  # noqa: BLE001 - not YAML: not a sheet (the MapSpec reader says what is wrong)
        return False
    return isinstance(d, dict) and "sheet_version" in d


def load(path) -> dict:
    import jsonschema
    d = gc.load_yaml(Path(path))
    schema = json.loads((gc.plugin_root() / "schemas" / "sheetspec.schema.json").read_text(encoding="utf-8"))
    try:
        jsonschema.validate(d, schema)
    except jsonschema.ValidationError as ex:
        raise SheetError(f"the SheetSpec is malformed at {'/'.join(str(p) for p in ex.absolute_path) or 'top'}: {ex.message}", "MAP-PNL-001") from None
    d["_locator_asked"] = "locator" in (d.get("shared") or {})
    d["shared"] = {**SHARED_DEFAULTS, **{k: ("none" if v is False else v) for k, v in (d.get("shared") or {}).items()}}     # 5.24.0: false reads as none
    d["arrangement"] = {"gap_mm": 6, "caption": "below", **(d.get("arrangement") or {})}
    return d


# ---------------------------------------------------------------------------------------------------------------- panel specs
def merge(base, over):
    """`override` onto a base MapSpec, as atlas pages are made: dicts merge key by key, `layers` merge by id (a new id is appended), anything
    else is replaced."""
    if isinstance(over, dict) and over.get("_replace"):
        # 2.0.0: `_replace: true` in an override puts the mapping in place of the base's instead of merging into it (a story beat's own
        # highlight in place of the map's); with `_drop: true` the key is taken out altogether (the caller drops a None)
        return None if over.get("_drop") else {k: copy.deepcopy(v) for k, v in over.items() if k != "_replace"}
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            if k == "layers" and isinstance(v, list) and isinstance(base.get("layers"), list):
                layers = [copy.deepcopy(x) for x in base["layers"]]
                for ly in v:
                    i = next((n for n, x in enumerate(layers) if x.get("id") == ly.get("id")), None)
                    if i is None:
                        layers.append(copy.deepcopy(ly))
                    else:
                        layers[i] = merge(layers[i], ly)
                out[k] = layers
            else:
                out[k] = merge(base.get(k), v) if k in base else merge(None, v)
                if out[k] is None and isinstance(v, dict) and v.get("_drop"):
                    del out[k]
        return out
    return copy.deepcopy(over)


def panel_specs(sheet: dict, sheet_path: Path, work: Path) -> list[dict]:
    """Each panel's MapSpec written into `work` with absolute paths: [{spec (path), caption, index, data (dict)}]. MAP-PNL-001 when one is missing."""
    import atlas
    import yaml
    out = []
    work.mkdir(parents=True, exist_ok=True)
    for k, p in enumerate(sheet["panels"]):
        ref = p.get("spec") or p.get("base")
        src = (sheet_path.parent / ref) if not Path(ref).is_absolute() else Path(ref)
        if not src.is_file():
            raise SheetError(f"panel {k + 1}: the MapSpec {ref} does not exist", "MAP-PNL-001")
        try:
            spec = gc.load_mapspec(src)
        except Exception as ex:  # noqa: BLE001
            raise SheetError(f"panel {k + 1}: {ref} cannot be read: {str(ex).splitlines()[0][:200]}", "MAP-PNL-001") from None
        atlas._abs_paths(spec, src.parent)
        adapter_folders(spec, src.parent)
        if p.get("override"):
            over = copy.deepcopy(p["override"])
            atlas._abs_paths(over, sheet_path.parent)
            spec = merge(spec, over)
        spec["id"] = f"{sheet['id']}-p{k + 1}"
        if sheet.get("audience") and not spec.get("audience"):     # 5.24.3 (run day 12, i035.49): the sheet's audience reaches its panels
            spec["audience"] = sheet["audience"]
        if sheet.get("template"):
            spec["template"] = sheet["template"]
        dest = work / f"panel-{k + 1}.yaml"
        dest.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
        out.append({"spec": str(dest), "caption": p.get("caption"), "index": k, "data": spec})
    return out


def adapter_folders(spec: dict, base: Path) -> None:
    """5.24.3 (run day 12, i035.53): an adapter layer with no `source.path` reads data/<adapter> beside its MapSpec. The panel's spec is
    written into the sheet's work folder, where that folder is not, so every panel of a three-country coverage sheet BLOCKed with MAP-REG-003
    although the files were in the job's data/. The folder is made absolute against the panel's own MapSpec, as its other paths are."""
    for l in spec.get("layers") or []:
        src = l.get("source") if isinstance(l, dict) else None
        if isinstance(src, dict) and src.get("adapter"):
            f = Path(str(src.get("path") or f"data/{src['adapter']}"))
            if not f.is_absolute():
                src["path"] = str((Path(base) / f).resolve())


# ---------------------------------------------------------------------------------------------------------------- geometry
@dataclass
class Grid:
    panels: list                     # [Rect] the panels' map rects on the sheet
    captions: list                   # [(x, y)] caption baselines
    band: object = None              # Rect of the shared band, or None
    band_side: str | None = None     # right | bottom
    pw: float = 0.0
    ph: float = 0.0
    notes: list = field(default_factory=list)


def grid_for_shapes(area, n: int, aspects: list[float], *, gap: float = 6.0, caption: bool = True) -> tuple[int, int]:
    """5.24.3 (run day 12, i035.73): the columns and rows whose panels hold the largest share of their maps: each panel's map (width over
    height `aspects[k]`) is fitted into its cell, and the fitted areas are summed. No grid leaves a whole empty row or column."""
    best, best_score = (max(1, n), 1), -1.0
    for cols in range(1, n + 1):
        rows = -(-n // cols)
        if cols * rows - n >= min(cols, rows):
            continue
        g = panel_grid(area, cols, rows, n, gap=gap, caption=caption)
        if g.pw <= 0 or g.ph <= 0:
            continue
        score = 0.0
        for a in aspects[:n]:
            score += (g.pw * g.pw / a) if a > g.pw / g.ph else (g.ph * g.ph * a)
        if score > best_score + 1e-6:
            best, best_score = (cols, rows), score
    return best


def panel_grid(area, cols: int, rows: int, n: int, *, gap: float, caption: bool, band_w: float = 0.0, band_h: float = 0.0, cap_mm: float | None = None) -> Grid:
    """layout.panel_grid (R1-PANEL): the map area cut into cols x rows equal panels (each with its caption band), with the shared band on the right
    or at the bottom, whichever leaves the larger panels. band_w / band_h: the band's width on the right or height at the bottom (0: no band)."""
    cap = (CAPTION_MM if cap_mm is None else float(cap_mm)) if caption else 0.0     # cap_mm: a taller band for captions of two lines (2.0.0)

    def cut(a, side):
        if side == "right":
            inner = lo.Rect(a.x0, a.y0, a.x1 - band_w - BAND_GAP_MM, a.y1)
            band = lo.Rect(inner.x1 + BAND_GAP_MM, a.y0, a.x1, a.y1)
        elif side == "bottom":
            inner = lo.Rect(a.x0, a.y0, a.x1, a.y1 - band_h - BAND_GAP_MM)
            band = lo.Rect(a.x0, inner.y1 + BAND_GAP_MM, a.x1, a.y1)
        else:
            inner, band = a, None
        pw = (inner.w - (cols - 1) * gap) / cols
        ph = (inner.h - (rows - 1) * gap) / rows - cap
        return inner, band, pw, ph

    sides = ([None] if not (band_w or band_h) else [s for s, v in (("right", band_w), ("bottom", band_h)) if v])
    best = None
    for side in sides:
        inner, band, pw, ph = cut(area, side)
        if best is None or pw * ph > best[3] * best[4]:
            best = (side, inner, band, pw, ph)
    side, inner, band, pw, ph = best
    if side and n == cols * rows - 1:                      # three panels in a grid of four: the band takes the empty place, not a strip beside it
        _i, _b, w_, h_ = cut(area, None)
        tall, wide = h_ + cap >= limits.get("sheet_band_cell_min_mm"), w_ >= limits.get("sheet_band_cell_row_min_mm") and h_ + cap >= band_h
        if w_ >= band_w and (tall or wide):                 # its parts under each other where the place is high, else side by side
            side, inner, pw, ph = "right" if tall else "bottom", area, w_, h_
            band = lo.Rect(area.x1 - w_, area.y1 - h_ - cap, area.x1, area.y1)
    rects, caps = [], []
    for k in range(n):
        c, r = k % cols, k // cols
        x0 = inner.x0 + c * (pw + gap)
        y0 = inner.y0 + r * (ph + cap + gap)
        rects.append(lo.Rect(x0, y0, x0 + pw, y0 + ph))
        caps.append((x0, y0 + ph + CAPTION_MM * 0.72))
    return Grid(panels=rects, captions=caps, band=band, band_side=side, pw=pw, ph=ph)


BAND_MIN_MM = 46.0             # 5.25.16: the shared band is never narrower than its locator, nor (at the bottom) lower than BAND_MIN_H_MM
BAND_MIN_H_MM = 32.0


def room_for_band(tpl: dict) -> tuple[float, float]:
    """The most the shared band may take: its width on the right, its height at the bottom."""
    W, H = (float(v) for v in tpl["size_mm"])
    return min(float(tpl["legend_max"]["w"]), W * 0.24), min(float(tpl["legend_max"]["h"]) * 0.45, H * 0.22)


def fitted_band(p0, tpl: dict, sh: dict, items: list, band_w: float, band_h: float, fonts: dict) -> tuple[float, float]:
    """The shared band's width and height from the legend it will hold, at most what they were. 5.25.16 (run 23, item 68): the band took the
    template's largest legend (24% of a tabloid sheet) for a key half as wide, and the panels stood small beside an empty strip."""
    if "legend" not in items:
        return band_w, band_h
    import legend as lg
    blocks = mapkey.blocks(p0)
    if not blocks:
        return band_w, band_h
    try:
        fit = lg.fit_legend(blocks, band_w - 2, lo.rect_of(tpl["map"]).h, template_kind=tpl.get("kind", "print"), start_pt=float(fonts.get("legend") or 0) or None)
        w, h = float(fit["size"]["width"]), float(fit["size"]["height"])
    except Exception:  # noqa: BLE001 - a legend that cannot be measured keeps the template's room
        return band_w, band_h
    if not fit.get("fits"):
        return band_w, band_h
    return min(band_w, max(w + 4.0, BAND_MIN_MM)), min(band_h, max(h + 4.0, BAND_MIN_H_MM))


def template_for_aspect(aspect: float) -> str:
    """A custom template whose map region (the in-map layout's map_full) has `aspect` (w / h), for a panel's plan: the plan-time windows (basemap,
    rasters, names) are computed for that shape, so they cover the panel."""
    w = 400.0
    lo_h, hi_h = lo.CUSTOM_MIN_MM if hasattr(lo, "CUSTOM_MIN_MM") else 100.0, 1200.0
    lo_h = max(lo_h, w / lo.CUSTOM_MAX_ASPECT + 1)
    hi_h = min(hi_h, w * lo.CUSTOM_MAX_ASPECT - 1, getattr(lo, "CUSTOM_MAX_MM", 2000.0))

    def asp(h):
        t = lo.custom_template(w, h)
        m = t.get("map_full") or t["map"]
        return m["w"] / m["h"]
    for _ in range(40):
        mid = (lo_h + hi_h) / 2
        if asp(mid) > aspect:
            lo_h = mid
        else:
            hi_h = mid
    return f"custom:{w:g}x{round((lo_h + hi_h) / 2, 1):g}"


def bare_template(base: dict, pw: float, ph: float, legend_w: float | None = None) -> dict:
    """The page a panel is drawn on: its map region is the whole panel (0, 0, pw, ph); the footer below it is never shown (the tile is the map)."""
    foot = 30.0
    lm = base.get("legend_max") or {"w": 80, "h": 120}
    return {**copy.deepcopy(base), "size_mm": [pw, ph + foot], "title": {"x": 0, "y": 0, "w": pw, "h": 0}, "map": {"x": 0, "y": 0, "w": pw, "h": ph},
            "map_full": {"x": 0, "y": 0, "w": pw, "h": ph}, "footer": {"x": 0, "y": ph, "w": pw, "h": foot}, "footer_fit": False, "layout": "in-map",
            "legend_max": {"w": round(min(float(lm["w"]), legend_w if legend_w else pw * LEGEND_MAX_SHARE, pw - 2 * lo.CORNER_INSET_MM), 1),
                           "h": round(min(float(lm["h"]), ph * 0.85), 1)}}


# ---------------------------------------------------------------------------------------------------------------- the sheet
def band_chart(bc: dict, width: float, t: dict, fonts: dict) -> tuple[str, float]:
    """5.25.13 (run 20, issue 59-9): a small bar chart, one bar a period, for a contact sheet's band. bc: {"title", "bars": [[label, value]],
    "unit"}. Bars in the brand's accent, labels in the label colour. -> (SVG in a box from 0,0, its height in mm)."""
    import svg_draw as sd
    import textmeasure as tm
    pt = float(fonts.get("legend_label", 7))
    tpt = float(fonts.get("legend_title", 8))
    bars = [(str(k), float(v)) for k, v in bc["bars"]]
    title_ls = tm.wrap(str(bc.get("title") or ""), max(width, 10.0), tpt, 600) if bc.get("title") else []
    lh = tm.line_height_mm(pt)
    top = len(title_ls) * tm.line_height_mm(tpt) + 1.0
    plot_h = max(18.0, min(32.0, width * 0.5))
    vmax = max([v for _k, v in bars] + [1e-9])
    n = len(bars)
    slot = width / max(n, 1)
    bw = slot * 0.66
    out = [sd.text(0, (i + 1) * tm.line_height_mm(tpt) * 0.85, ln, tpt, t["label"], weight=600) for i, ln in enumerate(title_ls)]
    base = top + lh + plot_h
    out.append(f'<line x1="0" y1="{sd.num(base)}" x2="{sd.num(width)}" y2="{sd.num(base)}" stroke="{t["frame"]}" stroke-width="0.25"/>')
    for i, (k, v) in enumerate(bars):
        h = plot_h * max(v, 0.0) / vmax
        x = i * slot + (slot - bw) / 2
        out.append(sd.rect(x, base - h, bw, h, t.get("accent") or t["label"]))
        val = f"{v:.0f}" if abs(v) >= 10 else f"{v:.1f}"
        out.append(sd.text(x + bw / 2, base - h - 0.8, val, pt, t["label"], anchor="middle"))
        out.append(sd.text(x + bw / 2, base + lh, k, pt, t["label"], anchor="middle"))
    return "".join(out), base + lh + 1.0


def _one_unit(plans, local, pad, reserve) -> None:
    """The scale bars of panels side by side read in one unit: Paris in kilometres beside Boston in miles cannot be compared."""
    bars = [_bar(p, lo.Frame.fit(local, p.extent, pad, reserve)) for p in plans]
    metric = {str(b["unit"]) in ("km", "m") for b in bars if b}
    if len(metric) > 1:
        unit = "km"
        for p in plans:
            sb = p.spec.setdefault("elements", {}).setdefault("scale_bar", {})
            if isinstance(sb, dict) and sb.get("units", "auto") == "auto":
                sb["units"] = unit


def has_bar(plan, frame) -> bool:
    """Whether a panel drawn in this frame gets a scale bar: a hemisphere in a small tile gets none, and a strip kept free for it left half the tile blank
    with the round map pushed to the top."""
    cfg = (plan.spec.get("elements") or {}).get("scale_bar") or {}
    return cfg.get("on", True) is not False and _bar(plan, frame) is not None


def _bar(plan, frame) -> dict | None:
    """The scale bar a panel gets in this frame, or None when the scale varies too much across it."""
    import scalebar
    cfg = (plan.spec.get("elements") or {}).get("scale_bar") or {}
    return scalebar.scale_info(plan.crs, frame.visible, frame.rect.w, units=cfg.get("units", "auto"), true_at=cfg.get("true_at"))["bar"]


def compose(sheet: dict, panels: list[dict], tpl: dict, *, contact: bool = False, panel_findings: bool = True) -> dict:
    """The sheet from prepared panel plans ([{plan, caption}]): -> {svg, report, findings, rendered: [Rendered], frames}. `tpl` is the sheet's
    template (classic layout: the title band above the map area). `panel_findings=False` leaves each panel's render findings on its own
    Rendered for the caller to take with the panel's other lints (sheet.build runs lint_run.plan_checks per panel)."""
    import atlas
    import legend as lg
    import map_render as mr
    import svg_draw as sd
    import textmeasure as tm
    from display import edges
    sh = sheet["shared"]
    fs: list[dict] = []
    plans = [p["plan"] for p in panels]
    one_place(sheet, plans)
    p0, t = plans[0], plans[0].tokens
    W, H = (float(v) for v in tpl["size_mm"])
    fonts = dict(tpl["fonts"])
    area = lo.rect_of(tpl["map"])
    arr = sheet["arrangement"]
    n = len(panels)
    cols = int(arr.get("columns") or 0)
    rows = int(arr.get("rows") or 0)
    if not cols and not rows and sheet.get("_grid"):
        cols, rows = (int(v) for v in sheet["_grid"])        # 5.24.3 (i035.73): chosen from the panels' shapes when the plans were made
    if not cols or not rows:
        cols = int(arr.get("columns") or max(1, round((n * area.w / max(area.h, 1)) ** 0.5)))
        rows = -(-n // cols)
    if cols * rows < n:
        raise SheetError(f"the arrangement {cols} x {rows} has room for {cols * rows} panels, not {n}", "MAP-PNL-002")
    band_items = [k for k in ("legend", "locator", "north_arrow", "scale_bar") if sh.get(k) in ("one", "shared")]
    band_w, band_h = room_for_band(tpl) if band_items else (0.0, 0.0)
    band_w, band_h = fitted_band(p0, tpl, sh, band_items, band_w, band_h, fonts)
    grid = panel_grid(area, cols, rows, n, gap=float(arr.get("gap_mm", 6)), caption=arr.get("caption", "below") != "none" or contact,
                      band_w=band_w, band_h=band_h)
    # 2.0.0: a caption is kept inside its own panel's width. 1.3 drew it on one line however long it was, so a story beat's line ran into the
    # next panel's caption. It wraps to CAPTION_LINES lines (the band grows for all panels) and what is left over is cut with an ellipsis
    cap_pt = float(fonts.get("legend_title", 9))
    cap_lines = []
    for pnl in panels:
        ls_ = tm.wrap(str(pnl["caption"]), max(grid.pw, 10.0), cap_pt, 600) if pnl.get("caption") else []
        if len(ls_) > CAPTION_LINES:
            ls_ = ls_[:CAPTION_LINES - 1] + [ls_[CAPTION_LINES - 1].rstrip(" ,;:") + "…"]
            fs.append(finding("MAP-PNL-006", "INFO", f"the caption '{str(pnl['caption'])[:40]}…' does not fit under its panel in {CAPTION_LINES} lines and is cut; "
                              "shorten it, or use fewer columns"))
        cap_lines.append(ls_)
    if max((len(c) for c in cap_lines), default=0) > 1:
        grid = panel_grid(area, cols, rows, n, gap=float(arr.get("gap_mm", 6)), caption=True, band_w=band_w, band_h=band_h,
                          cap_mm=CAPTION_MM + (max(len(c) for c in cap_lines) - 1) * tm.line_height_mm(cap_pt))
    if min(grid.pw, grid.ph) < PANEL_MIN_MM and not contact:
        fs.append(finding("MAP-PNL-006", "BLOCK", f"each panel would be {grid.pw:.0f} x {grid.ph:.0f} mm, too small for the template's minimum type sizes "
                          f"(at least {PANEL_MIN_MM:g} mm a side); use a larger template or fewer panels"))
        return {"svg": None, "report": {}, "findings": fs, "rendered": [], "frames": []}
    # ---- one frame (or one per panel with extent: each)
    pad = framing.padding(p0.spec)
    local = lo.Rect(0.0, 0.0, grid.pw, grid.ph)
    reserve = (0.0, 0.0, 0.0, 0.0)
    if sh.get("legend") == "each" and not contact:
        widths = []
        for plan in plans:
            blocks = mapkey.blocks(plan)
            if blocks:
                fit = lg.fit_legend(blocks, min(float(tpl["legend_max"]["w"]), grid.pw * LEGEND_MAX_SHARE), grid.ph * 0.85, template_kind=tpl.get("kind", "print"),
                                    start_pt=float(fonts.get("legend") or 0) or None)
                if fit.get("fits"):
                    widths.append(float(fit["size"]["width"]))
        if widths:
            reserve = (0.0, 0.0, max(widths) + 2 * lo.CORNER_INSET_MM, 0.0)      # the largest panel legend's room, the same in every panel
    if (sh.get("scale_bar") == "each" or contact) and any(has_bar(plan, lo.Frame.fit(local, plan.extent, pad, reserve)) for plan in plans):
        # a scale bar on every panel: its strip kept free of data, the same in every panel
        reserve = (reserve[0], reserve[1], reserve[2], reserve[3] + scale_strip(fonts))
        _one_unit(plans, local, pad, reserve)
    exts = [[float(v) for v in plan.extent] for plan in plans]
    union = [min(e[0] for e in exts), min(e[1] for e in exts), max(e[2] for e in exts), max(e[3] for e in exts)]
    frames = []
    mode = sh.get("extent", "union")
    if mode == "each":
        frames = [lo.Frame.fit(local, e, pad, reserve) for e in exts]
        if sh.get("scale", "same") == "same":
            s = min(f_.scale for f_ in frames)
            frames = [lo.Frame(f_.rect, s, f_.cx, f_.cy, f_.inner) for f_ in frames]
        elif not contact and max(f_.scale for f_ in frames) > 1.02 * min(f_.scale for f_ in frames):
            fs.append(finding("MAP-PNL-004", "WARN", "the panels are at different scales (shared.scale: each): a reader cannot compare their sizes; the scale bars are drawn on each panel"))
    else:
        one = lo.Frame.fit(local, exts[0] if mode == "first" else union, pad, reserve)
        frames = [one] * n
    # ---- each panel drawn in its frame; the shared elements left out of the tiles
    off = [ELEMENT_OF[k] for k in ELEMENT_OF if sh.get(k) in ("one", "shared", "none")] + ["title", "logo"]
    if contact:
        off = ["legend", "inset_map", "north_arrow", "title", "logo"]
    if mode == "each" and sh.get("scale") == "each" and "scale_bar" in off and sh.get("scale_bar") != "none":
        off.remove("scale_bar")                         # 5.24.3 (run day 12, i035.66): never over shared.scale_bar: none
    if sh.get("legend") in ("one", "shared") and len(plans) > 1:
        shared_classes.panel_notes(plans, [p.get("caption") for p in panels])
    if sh.get("locator") in ("one", "shared") and grid.band is not None:
        # 5.25.16 (run 23, item 68): the sheet's locator stands in the band, off every map, so the rule that leaves out one which would
        # cover the data does not hold for it: a sheet of two city panels had none, without a word
        els_ = dict(p0.spec.get("elements") or {})
        im_ = dict(els_.get("inset_map") or {})
        if im_.get("on", "auto") == "auto":
            p0.spec["elements"] = {**els_, "inset_map": {**im_, "on": True}}
    # the panel that carries the sheet's one key is drawn last, so the key holds the classes of every panel and none that no panel draws
    by_panel, said, band_from, locator_from = {}, {}, None, None
    one_key = sh.get("legend") in ("one", "shared") and grid.band is not None
    for k in ([*range(1, n), 0] if one_key else range(n)):
        plan, fr = plans[k], frames[k]
        if k == 0 and one_key:
            plan.drawn_beside = mapkey.together([by_panel[i].report.get("drawn_classes") for i in range(1, n)])
        shared_legend = k == 0 and sh.get("legend") in ("one", "shared") and grid.band is not None
        plan.tpl = bare_template(tpl, grid.pw, grid.ph, legend_w=(grid.band.w - 2 if grid.band_side == "right" else grid.band.w * 0.5) if shared_legend else None)
        plan.tpl_name = tpl.get("name", plan.tpl_name)
        edges.settle(plan)                               # planned on a wide page, drawn on a panel: an edge that fits there ate the cells here
        if contact:                                      # names at the page's size lay across a small tile's whole map
            small = (grid.pw / area.w) ** 0.5
            plan.tpl["fonts"] = {name: min(pt, max(lo.MIN_FONT_PT.get(tpl.get("kind"), 6.0), pt * small)) for name, pt in plan.tpl["fonts"].items()}
        keep_on = [x for x in off if not (k == 0 and x in ("legend", "inset_map", "north_arrow", "scale_bar")
                                           and sh.get({v: kk for kk, v in ELEMENT_OF.items()}[x]) in ("one", "shared"))]
        try:
            r = mr.render(plan, frame=lo.Frame(local, fr.scale, fr.cx, fr.cy, fr.inner), elements_off=keep_on)
        except lo.LayoutError as ex:
            # 5.24.3 (run day 12, i035.69): a panel with no room for its own scale bar (a small draft picture, a wide country in a short
            # panel) BLOCKed the whole sheet with MAP-SPEC-005; the scale bar is left off that panel, and the sheet says so
            if "scale" not in str(ex) or "scale_bar" in keep_on:
                raise
            keep_on = [*keep_on, "scale_bar"]
            r = mr.render(plan, frame=lo.Frame(local, fr.scale, fr.cx, fr.cy, fr.inner), elements_off=keep_on)
            said[k] = [finding("MAP-PNL-008", "WARN", f"panel {k + 1} has no room for its scale bar, so it is left off that panel ({str(ex)[:120]}); "
                                                      "shared.scale_bar: one draws one bar for the sheet")]
        if k == 0 and keep_on != off and grid.band is not None:
            band_from = r                    # the key and the locator go to the band: the tile itself has no names or scale bar pushed aside for them
            if "locator" in band_items and "inset" not in (band_from.report.get("overlays") or {}):
                # a small tile has no room for the key and the locator together, and then keeps neither: the locator is drawn alone for the band
                kept_ = copy.deepcopy(plan.spec.get("elements"))      # a render writes what it left off into the plan
                here = mr.render(plan, frame=lo.Frame(local, fr.scale, fr.cx, fr.cy, fr.inner), elements_off=["title", "logo", "legend", "north_arrow", "scale_bar"])
                if "inset" in (here.report.get("overlays") or {}):
                    locator_from = here
                plan.spec["elements"] = kept_
            r = mr.render(plan, frame=lo.Frame(local, fr.scale, fr.cx, fr.cy, fr.inner), elements_off=sorted({*off, *keep_on}))
        by_panel[k] = r
        if panel_findings:                   # the legend, scale bar and north arrow are the sheet's; the sources are the sheet's line (carry)
            said.setdefault(k, []).extend(g_ for g_ in (carry(f_, k, sh, bool((sheet.get("title") or {}).get("text"))) for f_ in r.findings) if g_ is not None)
    rend = [by_panel[k] for k in range(n)]
    frames = [r.report.get("frame") or {} for r in rend]
    if n > 1 and getattr(plans[0], "look", "classic") != "classic" and len({(f_.get("scale"), f_.get("cx"), f_.get("cy")) for f_ in frames}) == 1:
        from display import same_names
        texts, gone = same_names.alike([r.svg for r in rend])         # 5.29.0 (first pass 68-5): two panels of one frame name the same places
        for r, svg_ in zip(rend, texts, strict=True):
            r.svg = svg_
        if gone:
            plans[0].notes.append(f"{len(gone)} name(s) that not every panel had room for are left off all of them, so the panels name the same places: {', '.join(gone[:8])}")
    fs += [f_ for k in range(n) for f_ in said.get(k, [])]
    # ---- the sheet
    out = [sd.rect(0, 0, W, H, t["background"], extra='class="gm-page"')]
    ti = tpl["title"]
    st = sheet.get("title") or {}
    if st.get("text"):
        sub_y = ti["y"] + fonts["title"] * 0.3528 * 0.95 + fonts["subtitle"] * 0.3528 * 1.5
        tag_y = (sub_y if st.get("subtitle") else ti["y"] + fonts["title"] * 0.3528 * 0.95) + fonts["subtitle"] * 0.3528 * 1.35
        out.append(f'<g class="gm-title">{sd.text(ti["x"], ti["y"] + fonts["title"] * 0.3528 * 0.95, st["text"], fonts["title"], t["label"], weight=700)}'
                   + (sd.text(ti["x"], sub_y, st["subtitle"], fonts["subtitle"], t["label"]) if st.get("subtitle") else "")
                   # 4.2.0 (sheet #3): the tagline a single map has, slanted the same way
                   + (sd.text(ti["x"], tag_y, str(st["tagline"]), fonts["subtitle"], t["label"], weight=400, slant=mr.TAGLINE_SLANT_DEG, extra=' data-role="tagline"')
                      if st.get("tagline") else "") + "</g>")
    drop = tuple(g for g in atlas.SHEET_DROP if not (g == "gm-legend" and sh.get("legend") == "each" and not contact)
                 and not (g == "gm-scalebar" and "scale_bar" not in off)
                 and not (g == "gm-inset" and sh.get("locator") == "each" and not contact)        # 4.2.0 (sheet #4): locator: each drew none
                 and not (g == "gm-north" and sh.get("north_arrow") == "each" and not contact))
    rects_rep = []
    for k, (r, rr, cap) in enumerate(zip(rend, grid.panels, grid.captions, strict=True)):
        inner = _tile(r.svg, (0.0, 0.0, grid.pw, grid.ph), f"p{k + 1}-", drop)
        out.append(f'<svg x="{sd.num(rr.x0)}" y="{sd.num(rr.y0)}" width="{sd.num(rr.w)}" height="{sd.num(rr.h)}" viewBox="0 0 {sd.num(grid.pw)} {sd.num(grid.ph)}" '
                   f'class="gm-panel" data-panel="{k + 1}">{inner}</svg>')
        out.append(sd.rect(rr.x0, rr.y0, rr.w, rr.h, "none", t["frame"], 0.25))
        for li, ln in enumerate(cap_lines[k]):
            out.append(sd.text(cap[0], cap[1] + li * tm.line_height_mm(cap_pt), ln, cap_pt, t["label"], weight=600))
        fr = r.report.get("frame") or {}
        rects_rep.append({"panel": k + 1, "rect_mm": [round(rr.x0 + v, 3) if i % 2 == 0 else round(rr.y0 + v, 3) for i, v in enumerate(fr.get("rect_mm", [0, 0, grid.pw, grid.ph]))],
                          "scale": fr.get("scale"), "cx": fr.get("cx"), "cy": fr.get("cy")})
    # ---- the shared band: legend, locator, north arrow and scale bar from the first panel, once
    if grid.band is not None:
        band_from = band_from or rend[0]
        bx, by = grid.band.x0, grid.band.y0
        placed_band = []
        for k in band_items:
            name = {"legend": "legend", "locator": "inset", "north_arrow": "north", "scale_bar": "scale"}[k]
            src = locator_from if k == "locator" and locator_from is not None else band_from
            ov = src.report.get("overlays") or {}
            if name not in ov:
                keys = mapkey.blocks(plans[0]) if k == "legend" else []
                if keys:
                    # a key wider than a small tile stands in the band all the same: the band was measured for it, the tile was not
                    fit = lg.fit_legend(keys, grid.band.w - 2, grid.band.y1 - by, template_kind=tpl.get("kind", "print"), start_pt=float(fonts.get("legend") or 0) or None)
                    if not fit.get("fits"):
                        fs.append(finding("MAP-PNL-006", "WARN", "the shared legend does not fit in the sheet's band and is left out"))
                        continue
                    # a pen style's fills are hatched on the panels: the swatches take the same hatches, from the first panel that draws each
                    pen: dict = {}
                    for i_, p_ in enumerate(plans):
                        for colour, pid in (p_.__dict__.get("_hatch") or {}).items():
                            pen.setdefault(colour, f"url(#p{i_ + 1}-{pid})")
                    out.append(f'<g class="gm-sheet-legend">{ld.draw_legend(keys, fit, bx + 1, by + 1, t, hatch=pen)}</g>')
                    placed_band.append(k)
                    by, bx = (by + float(fit["size"]["height"]) + BAND_GAP_MM, bx) if grid.band_side == "right" else (by, bx + float(fit["size"]["width"]) + BAND_GAP_MM)
                continue
            R = ov[name]["rect_mm"]
            w, h = R[2] - R[0], R[3] - R[1]
            if grid.band_side == "right" and by + h > grid.band.y1 + 0.5 or grid.band_side == "bottom" and bx + w > grid.band.x1 + 0.5:
                fs.append(finding("MAP-PNL-006", "WARN", f"the shared {k.replace('_', ' ')} does not fit in the sheet's band and is left out"))
                continue
            # 5.25.16 (run 23, item 68): the locator, sized for the sheet, ran off the page beside a narrow band; it is drawn at the band's width
            fit_ = min(1.0, (grid.band.w if grid.band_side == "right" else grid.band.h) / ((w if grid.band_side == "right" else h) + 2)) if k == "locator" else 1.0
            vb = f"{sd.num(R[0] - 1)} {sd.num(R[1] - 1)} {sd.num(w + 2)} {sd.num(h + 2)}"
            out.append(f'<svg x="{sd.num(bx)}" y="{sd.num(by)}" width="{sd.num((w + 2) * fit_)}" height="{sd.num((h + 2) * fit_)}" viewBox="{vb}" class="gm-sheet-{k.replace("_", "-")}">'
                       f'{_tile(src.svg, R, f"b{k}-", keep_only=GROUP_OF[k])}</svg>')
            placed_band.append(k)
            if grid.band_side == "right":
                by += (h + 2) * fit_ + BAND_GAP_MM
            else:
                bx += (w + 2) * fit_ + BAND_GAP_MM
        # 5.25.13 (run 20, issue 59-9): a contact sheet over a band stack carries the stack's mean per period as a small bar chart under the key,
        # so the sheet says how much as well as where (a month's total rain over South Asia read from six colour maps only)
        bc = sheet.get("band_chart") or {}
        if bc.get("bars"):
            svg_c, ch_h = band_chart(bc, (grid.band.w - 2) if grid.band_side == "right" else min(70.0, grid.band.x1 - bx), t, fonts)
            room = (grid.band.y1 - by) if grid.band_side == "right" else grid.band.y1 - grid.band.y0
            if ch_h <= room + 0.5 and (grid.band_side == "right" or bx + 70.0 <= grid.band.x1 + 0.5):
                out.append(f'<g class="gm-sheet-chart" transform="translate({sd.num(bx + 1)} {sd.num(by + 1)})">{svg_c}</g>')
                placed_band.append("chart")
            else:
                fs.append(finding("MAP-PNL-006", "WARN", "the chart of each period's mean does not fit in the sheet's band and is left out"))
    # ---- footer: one Sources line for the sheet, the date stamp and the logo
    ft = tpl["footer"]
    npt = float(fonts["note"])
    logo_svg, logo_w = mr.logo_markup(p0, t["background"], 0, 0, float(tpl.get("logo_height_mm", 10)))
    # 5.24.0 (spec one-contract W6; audit PAR-21): the logos the panels' providers require beside their credit (OpenWeather's free plan),
    # each once, before the Sources line as on a single map; a sheet drew none, so its terms register could only say "not met"
    import provider_logos as plg
    plogos, pfiles = [], set()
    for plan in plans:
        got, probs = plg.for_plan(plan)
        for pr_ in probs:
            fs.append(finding("MAP-LIC-015", "BLOCK", f"a provider's terms require its logo beside its credit and it cannot be drawn: {pr_}"))
        for _eid, logo in got:
            if logo["file"] not in pfiles:
                pfiles.add(logo["file"])
                plogos.append(logo)
    plogo_h = {logo["file"]: logo["height_px"] * plg.PX_TO_MM for logo in plogos}
    plogo_w = sum(plogo_h[logo["file"]] * logo["aspect"] + 1.2 for logo in plogos)
    note_w = ft["w"] - logo_w - 8.0 - plogo_w
    lines = []
    if sh.get("sources", "one") == "one":
        src = credits.together(plans)
        lines += tm.wrap(src, note_w, npt, 400) if src else []
    els0 = p0.spec.get("elements") or {}
    # 5.24.0 (spec one-contract W6; audit PAR-07): the small print of every panel, each line once: a panel's projection note and disclaimer
    # (2.0.0 kept the first panel's disclaimer only), and the date stamp as the panels set it (it was written whatever `date_stamp` said)
    small: list[str] = []
    for plan in plans:
        els_k = plan.spec.get("elements") or {}
        if (els_k.get("crs_note") or {}).get("on", False):
            small.append(f"Projection: {plan.crs_info['name']}.")
        dis = els_k.get("disclaimer") or {}
        if dis.get("on") and dis.get("text"):
            small.append(str(dis["text"]))
    for ln in dict.fromkeys(small):
        lines += tm.wrap(ln, note_w, npt, 400)
    tml = p0.pack["pack"].get("trademark_line")
    if tml and (els0.get("trademark_line") or {}).get("on", "auto") in ("auto", True):
        lines += tm.wrap(tml, note_w, npt, 400)
    d = mr.today()
    stamps = [(plan.spec.get("elements") or {}).get("date_stamp") or {} for plan in plans]
    if contact or any(ds.get("on", True) for ds in stamps):          # off only when every panel turns its date stamp off
        own = list(dict.fromkeys(str(ds["text"]) for ds in stamps if ds.get("on", True) and ds.get("text") not in (None, "auto")))
        lines += own or [f"Map produced {gl.plan_date_text(p0, d)}"]
    fo = ['<g class="gm-footer">']
    y = ft["y"] + npt * 0.3528 * 1.2
    # 5.0.0: the logo's side is the standing default's (data/policy.yaml, lower left), the same on a sheet as on one map; the text stands beside it
    # 5.20.0 (run day 2, platform item 1): asked of the one layout resolver, as the print map and the web frame ask
    logo_left = bool(logo_svg) and lo.resolve("sheet", shared=sh)["logo"]["corner"].endswith("left")
    tx = ft["x"] + (logo_w + 4.0 if logo_left else 0.0)
    for logo in plogos:                                  # each provider logo at its height, its foot on the first line's baseline
        h_ = plogo_h[logo["file"]]
        fo.append(f'<g class="gm-provider-logo">{plg.print_svg(logo, tx, y + npt * 0.3528 * 0.2 - h_, h_, t["label"])}</g>')
        tx += h_ * logo["aspect"] + 1.2
    for ln in lines:
        fo.append(sd.text(tx, y, ln, npt, t["label"]))
        y += tm.line_height_mm(npt)
    if logo_svg:
        fo.append(mr.logo_markup(p0, t["background"], ft["x"] if logo_left else ft["x"] + ft["w"] - logo_w, ft["y"] + 1.0, float(tpl.get("logo_height_mm", 10)))[0])
    fo.append("</g>")
    out += fo
    title = st.get("text") or sheet["id"]
    alt = sheet_alt([p.get("caption") for p in panels])
    svg = mr.assemble_page(p0, W, H, "".join(out), title, alt)
    rep = {"template": tpl.get("name"), "panels": rects_rep, "grid": {"columns": cols, "rows": rows, "panel_mm": [round(grid.pw, 2), round(grid.ph, 2)],
                                                                      "band": grid.band_side, "band_items": band_items},
           "shared": dict(sh), "frame_shared": len({(round(x["scale"] or 0, 12), round(x["cx"] or 0, 6), round(x["cy"] or 0, 6)) for x in rects_rep}) == 1,
           "footer": {"lines": len(lines), **({"provider_logos": [logo["file"] for logo in plogos]} if plogos else {})}}
    return {"svg": svg, "report": rep, "findings": fs, "rendered": rend, "frames": frames}


def _tile(svg: str, rect, prefix: str, drop: tuple = (), keep_only: str | None = None) -> str:
    import atlas
    if keep_only:
        return atlas._tile_svg(svg, list(rect), prefix, keep_only=keep_only)
    saved = atlas.SHEET_DROP
    try:
        atlas.SHEET_DROP = drop
        return atlas._tile_svg(svg, list(rect), prefix)
    finally:
        atlas.SHEET_DROP = saved


# ---------------------------------------------------------------------------------------------------------------- build
def sheet_rules(sheet: dict) -> dict:
    """5.24.0 (spec one-contract W4; audits PS-05, BLD-03, PS-06): the standing rules on the sheet's own settings. `shared.legend`,
    `shared.locator`, `shared.north_arrow` and `shared.scale_bar` set to none take a default element off every panel, and `style.pack` is
    every panel's pack: each is read as the default it stands for (SHEET_RULE_KEYS) and goes through policy.on_build like a MapSpec's keys,
    with the SheetSpec's own `asks:`. An ask explains only the sheet key it names. On the road (enforce) what nobody asked for is put back
    in `sheet` (in memory) and said. -> {dev, reverted, error}: `dev` as policy.deviations gives it, with the sheet's keys and values."""
    import policy as _policy
    sh = sheet["shared"]
    pack = str((sheet.get("style") or {}).get("pack") or "default")
    back = {v: k for k, v in SHEET_RULE_KEYS.items()}
    pseudo: dict = {"elements": {}}
    for skey, pkey in SHEET_RULE_KEYS.items():
        if skey.startswith("shared.") and sh.get(skey.split(".", 1)[1]) == "none":
            pseudo["elements"][pkey.split(".")[1]] = {"on": False}
    if pack != "default":
        pseudo["style"] = {"pack": pack}
    known = {str(d_.get("id")) for d_ in (_policy.load().get("defaults") or [])}
    asks = {}
    for k, words in _policy.asks_of(sheet).items():      # an ask names the sheet's key, the default's key or the default's id; never a whole block
        if k in SHEET_RULE_KEYS:
            asks[SHEET_RULE_KEYS[k]] = words
        elif k in back or k in known:
            asks[k] = words
    if asks:
        pseudo["asks"] = [{"set": k, "words": w} for k, w in asks.items()]
    pol = _policy.on_build(pseudo)
    out: dict = {"dev": None, "reverted": [], "error": pol.get("error")}
    if pol.get("dev") is None:
        return out
    shown = {skey: (pack if skey == "style.pack" else "none") for skey in SHEET_RULE_KEYS}
    dflt = {skey: ("default" if skey == "style.pack" else SHARED_DEFAULTS[skey.split(".", 1)[1]]) for skey in SHEET_RULE_KEYS}
    items = []
    for it in pol["dev"].get("items") or []:
        skey = back.get(it.get("key"))
        if skey:
            items.append({**it, "key": skey, "value": shown[skey], "default": dflt[skey]})
    counts = {b_: sum(1 for i in items if i["box"] == b_) for b_ in ("asked", "intent", "reason", "repair", "set", "unexplained")}
    counts["free"] = 0
    out["dev"] = {"items": items, "counts": counts,
                  "unexplained_lines": [f"{i['key']}: {i['value']} was not asked for (the default is {i['default']}: {i['says']})"
                                        for i in items if i["box"] == "unexplained"]}
    for r_ in pol.get("reverted") or []:
        skey = back.get(r_.get("key"))
        if not skey:
            continue
        if skey == "style.pack":
            sheet["style"] = {k: v for k, v in (sheet.get("style") or {}).items() if k != "pack"}
        else:
            sh[skey.split(".", 1)[1]] = dflt[skey]
        out["reverted"].append({"key": skey, "value": shown[skey], "default": dflt[skey], "says": r_.get("says"),
                                "line": f"{skey}: {shown[skey]} was not asked for; drawn as {dflt[skey]} ({r_.get('says')})"})
    return out


def _file_checks(path, plan, *, checks, size_mm=None, dpi=None) -> list[dict]:
    """5.24.0 (spec one-contract W5; audits L-01, BLD-22): the output and brand guards of one written file. deliver.file_checks is the one
    place for them; an edition without it yet runs the same guards here, as build_map calls them."""
    import deliver
    import lint_run
    # a file of ONE map (lint_run.map_file_checks: a PDF of two pages is a BLOCK), else the shared check by file type
    fc = getattr(lint_run, "map_file_checks", None) or getattr(deliver, "file_checks", None)
    if fc is not None:
        return list(fc(path, plan, checks=checks, size_mm=size_mm, dpi=dpi) or [])
    import output_lint
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".svg":
        text = p.read_text(encoding="utf-8")
        return checks.run("brand", lambda: lint_run.guard_findings(text, plan)) + checks.run("output", lambda: output_lint.check_svg(text))
    if ext == ".pdf":
        return checks.run("output", lambda: output_lint.check_pdf(str(p), size_mm, fonts_allowed=lint_run.pdf_fonts(plan)))
    if ext == ".png":
        return checks.run("output", lambda: output_lint.check_png(str(p), size_mm, dpi))
    return []


def one_place(sheet: dict, plans: list) -> None:
    """5.29.0 (panel): a sheet of France, Germany and Australia had one locator, with a box on France. Panels that each show ground of their
    own and do not meet have no locator together, unless the person asked for one; each caption says where its map is."""
    sh = sheet["shared"]
    if sh.get("extent") != "each" or sh.get("locator") not in ("one", "shared") or sheet.get("_locator_asked"):
        return
    import map_plan as mp
    a, *rest = [mp.ground_window(p).plain() for p in plans]
    if any(b[0] > a[2] or b[2] < a[0] or b[1] > a[3] or b[3] < a[1] for b in rest):
        sh["locator"] = "none"


def drawn_windows(sheet: dict, plans: list, tpl: dict, grid) -> list:
    """The window each panel shows (in its own CRS) when every panel has its own place and all share one scale, else None for each. A small city
    beside a large one shows far more than its own frame: its ponds and roads stopped at a box inside the panel."""
    sh = sheet["shared"]
    if sh.get("extent") != "each" or sh.get("scale", "same") != "same":
        return [None] * len(plans)
    keep = scale_strip(tpl["fonts"]) if sh.get("scale_bar") == "each" else 0.0
    local = lo.Rect(0.0, 0.0, grid.pw, grid.ph)
    frames = [lo.Frame.fit(local, [float(v) for v in p.extent], framing.padding(plans[0].spec), (0.0, 0.0, 0.0, keep)) for p in plans]
    s = min(f_.scale for f_ in frames)
    return [lo.Frame(f_.rect, s, f_.cx, f_.cy, f_.inner).visible for f_ in frames]


def scale_strip(fonts: dict) -> float:
    """The strip under a panel's data that its scale bar stands in, in millimetres."""
    return 2.6 * float(fonts.get("scale", 8)) * 0.3528 + 2 * lo.CORNER_INSET_MM


def shared_frame(sheet: dict, first: list, tpl: dict) -> tuple[list, list, str, list]:
    """What the second planning pass needs: the extent the panels share (display CRS), the same as a lon/lat box, and a template of the panels'
    own shape, and the window each panel shows where it is wider than its own frame. Writes the grid chosen from the panels' shapes to
    sheet["_grid"]. `first`: the panels planned as written."""
    one_place(sheet, first)
    sh, crs0, n = sheet["shared"], first[0].crs, len(first)
    tx = gk.transformer(crs0, "EPSG:4326")
    exts = [[float(v) for v in p.extent] for p in first]
    ext = exts[0] if sh.get("extent") == "first" else [min(e[0] for e in exts), min(e[1] for e in exts), max(e[2] for e in exts), max(e[3] for e in exts)]
    import numpy as np
    X, Y = np.meshgrid(np.linspace(ext[0], ext[2], 9), np.linspace(ext[1], ext[3], 9))
    lon, lat = tx.transform(X.ravel(), Y.ravel())
    bbox = [float(np.nanmin(lon)), float(np.nanmin(lat)), float(np.nanmax(lon)), float(np.nanmax(lat))]
    arr = sheet["arrangement"]
    cols, rows = int(arr.get("columns") or 0), int(arr.get("rows") or 0)
    area = lo.rect_of(tpl["map"])
    if not cols and not rows:
        # 5.24.3 (run day 12, i035.73): the grid from the panels' shapes: three wide countries side by side left Australia small in a tall
        # panel; the arrangement whose panels hold the most of their maps wins
        shp = exts if sh.get("extent") == "each" else [ext] * n
        aspects = [max(1e-6, (e[2] - e[0])) / max(1e-6, (e[3] - e[1])) for e in shp]
        cols, rows = grid_for_shapes(area, n, aspects, gap=float(arr.get("gap_mm", 6)))
        sheet["_grid"] = [cols, rows]
    elif not cols or not rows:
        cols = cols or max(1, round((n * area.w / max(area.h, 1)) ** 0.5))
        rows = -(-n // cols)
    # 5.25.16 (run 23, item 68): the panels' plans are made for the shape compose will draw them in (it was estimated, and the ground and the
    # data stopped short of the wider panel)
    items_ = [k for k in ("legend", "locator", "north_arrow", "scale_bar") if sh.get(k) in ("one", "shared")]
    bw_, bh_ = fitted_band(first[0], tpl, sh, items_, *(room_for_band(tpl) if items_ else (0.0, 0.0)), dict(tpl["fonts"]))
    g_ = panel_grid(area, cols, rows, n, gap=float(arr.get("gap_mm", 6)), caption=arr.get("caption", "below") != "none", band_w=bw_, band_h=bh_)
    aspect = g_.pw / max(1.0, g_.ph)
    ptpl = template_for_aspect(max(0.3, min(3.0, aspect)))
    return ext, bbox, ptpl, drawn_windows(sheet, first, tpl, g_)


def ground_windows(sheet_path: str) -> list[tuple]:
    """The lon/lat window and the scale of each frame the sheet draws, for ground_detail.py prepare: one for panels that share a frame.
    5.25.16 (run 23, item 68): the road read the detailed ground for a map only, so a sheet of Oslo was drawn on the world's coarse coast."""
    import tempfile

    import map_plan as mp
    import yaml
    sheet_path = Path(sheet_path)
    sheet = load(sheet_path)
    tname = sheet.get("template") or "tabloid-landscape"
    tpl = snug_footer(lo.apply_layout(lo.load_template(tname), {"elements": {"title": {"placement": "outside"}}}, classic=True))
    with tempfile.TemporaryDirectory() as td:
        ps = panel_specs(sheet, sheet_path, Path(td))
        first = [mp.prepare(p["spec"], template=tname, rules=False) for p in ps]
        ext, bbox, ptpl, wins = shared_frame(sheet, first, tpl)
        one = (sheet.get("shared") or {}).get("extent") in ("union", "first")
        out = []
        for k, p in enumerate(ps[:1] if one else ps):
            d = copy.deepcopy(p["data"])
            if one:
                d.setdefault("crs", {})["display"] = first[0].crs
                d["extent"] = {**{a: b for a, b in (d.get("extent") or {}).items() if a not in ("place", "preset")}, "mode": "bbox", "bbox": bbox}
            Path(p["spec"]).write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True), encoding="utf-8")
            plan = mp.prepare(p["spec"], template=ptpl, rules=False, window=wins[k])
            out.append((mp.detail_window(plan), mp.scale_denominator(first[k])))
    return out


def snug_footer(tpl: dict) -> dict:
    """The template with its footer no taller than a sheet's small print and logo, the maps given the rest. 5.25.16 (run 23, item 68): the
    footer kept 30 mm for 15 mm of text and logo, a tenth of the sheet left bare."""
    ft = dict(tpl["footer"])
    line = float(tpl["fonts"]["note"]) * 0.3528 * 1.35
    need = max(float(tpl.get("logo_height_mm", 10)) + 2.0, FOOTER_LINES * line)
    spare = float(ft["h"]) - need
    if spare < 3.0:
        return tpl
    ft.update(y=round(float(ft["y"]) + spare, 2), h=round(need, 2))
    m = dict(tpl["map"])
    m["h"] = round(float(m["h"]) + spare, 2)
    return {**tpl, "footer": ft, "map": m}


FOOTER_LINES = 4               # 5.25.16: the lines of small print a sheet's footer always has room for


def _same_kind(layers: list, l):
    """The first panel's layer that shows what this one does under another id: the same column of another city's file, drawn in the same way."""
    if l.cls is None:
        return None
    return next((x for x in layers if x.cls is not None and x.value_field == l.value_field and x.role == l.role), None)


def build(sheet_path: str, out_dir: str, formats: list[str] | None = None, *, brand: str | None = None, template: str | None = None,
          strict: bool = False, export_options: dict | None = None, draft: bool = False) -> dict:
    """A sheet from its SheetSpec: plan every panel (two passes: the first finds the shared CRS, extent and classes, the second plans with them),
    compose, lint, export (SVG, PDF, PNG), provenance and the terms register.
    5.24.0 (spec one-contract W1, W4, W5): a sheet keeps the contract a single map keeps. The standing rules act on every panel and on the
    sheet's own settings; every panel's plan and drawing go through the lint families of one map (lint_run.plan_checks) and each finding is
    carried to the sheet marked with its panel; the sheet's title, subtitle and captions are linted; the written files are read back; and
    the build ends in deliver.finish, which leaves out what does not apply, honours `strict`, sorts and writes the record. `draft` writes
    one small picture (<stem>_draft.png) in place of the full set, as a map's draft does."""
    import deliver
    import lint_run
    import map_export as mx
    import map_plan as mp
    import map_render as mr
    import output_lint
    import policy as _policy
    import provenance
    import terms_register as tr
    import text_lint
    import yaml
    sheet_path = Path(sheet_path)
    sheet = load(sheet_path)
    fs: list[dict] = []
    checks = deliver.Checks()
    st_ = sheet.get("title") or {}
    extra: dict = {"id": sheet["id"], "brand": brand, "template": None, "crs": None, "panels": len(sheet["panels"])}
    state: dict = {"stem": sheet["id"], "files": [], "written": [], "na": [], "audience": None}
    work = Path(out_dir) / ".sheet-work"

    def done(stopped: bool = False):
        import shutil
        shutil.rmtree(work, ignore_errors=True)
        # every family the registry names has a line: the sheet stopped before its panels were drawn and checked, or a blocked build with
        # --strict wrote no file to read back or register
        block = next((f_["id"] for f_ in fs if f_.get("severity") == "BLOCK"), None)
        why = (f"the sheet stopped before this check ({block})" if stopped else
               f"the sheet is blocked ({block}) and --strict leaves no files, so none was written or read back" if strict and block else "not reached")
        for fam in checks.against("sheet", draft):
            checks.skipped(fam, why)
        if state["na"]:   # what does not apply to a panel's kind of map was left out panel by panel (policy.applicability), and is counted once
            extra["not_applicable"] = {"count": sum(n["count"] for n in state["na"]), "ids": sorted({i for n in state["na"] for i in n["ids"]}),
                                       "why": "; ".join(dict.fromkeys(n["why"] for n in state["na"]))}
        extra["map_text"] = {"title": st_.get("text"), "subtitle": st_.get("subtitle"), "supplied": bool(st_.get("text")),
                             "callout": text_lint.summary_lines(fs, client=__import__("ref_select").is_public(state["audience"]))}
        blocked_now = any(f_.get("severity") == "BLOCK" for f_ in fs)
        extra["summary"] = f"sheet: {sheet['id']}: " + ("blocked" if blocked_now else "draft" if draft else f"{len(state['files'])} file(s)")
        # the shared finish (deliver.py): the ledger's crash findings, sorted, `blocked`, `--strict` (a blocked sheet leaves no files), the
        # record. The job is told by the road itself, as for a print map.
        return deliver.finish("sheet", stem=state["stem"], out_dir=out_dir, files=state["files"], findings=fs, checks=checks, spec_path=sheet_path,
                              strict=strict, draft=draft, extra=extra, written=state["written"], link=False)

    if len(sheet["panels"]) > PANEL_MAX:
        fs.append(finding("MAP-PNL-002", "BLOCK", f"{len(sheet['panels'])} panels: a sheet holds at most {PANEL_MAX}; for more, make an atlas with a contact sheet"))
        return done(True)
    try:
        pspecs = panel_specs(sheet, sheet_path, work)
    except SheetError as ex:
        fs.append(finding(ex.fid, "BLOCK", str(ex)))
        return done(True)
    # 5.24.0 (audits PS-05, BLD-03, PS-06): the sheet's own settings first. A sheet-wide `none` and the sheet's pack are the sheet's
    # deviations, explained by the SheetSpec's `asks:`; on the road what nobody asked for is put back before a panel is planned.
    pack_written = ((sheet.get("style") or {}).get("pack")) or "default"
    srules = sheet_rules(sheet)
    for r_ in srules["reverted"]:
        if r_["key"] == "style.pack":
            fs.append(finding("MAP-POL-001", "INFO", r_["line"], {"key": r_["key"], "asked_for": r_["value"], "drawn": r_["default"]}))
        else:
            fs.append(finding("MAP-POL-003", "INFO", r_["line"], {"key": r_["key"], "asked_for": r_["value"], "drawn": r_["default"]}))
    if not srules["reverted"]:
        # report mode (a build off the road): nothing is put back, and a sheet-wide `none` nobody asked for is said once, on the sheet's own
        # line, as the default element it takes off every panel (a single map says the same in its deviations table)
        for i in ((srules.get("dev") or {}).get("items") or []):
            if i.get("box") == "unexplained" and str(i.get("key")).startswith("shared."):
                fs.append(finding("MAP-POL-003", "INFO", f"{i['key']}: none takes the {i['key'].split('.', 1)[1].replace('_', ' ')} off every panel and "
                                  f"was not asked for (the default is {i['default']}: {i['says']}); say why in the SheetSpec's asks:, or leave it out",
                                  {"key": i["key"], "asked_for": i["value"], "drawn": i["value"]}))
    pack = ((sheet.get("style") or {}).get("pack")) or "default"
    for ps in pspecs:                                   # one pack per build (4.2): a panel that names another is refused
        pp = ((ps["data"].get("style") or {}).get("pack"))
        if pp and pp not in (pack, pack_written):       # a panel that names the pack the sheet named, put back on the road, is put back with it
            fs.append(finding("MAP-PNL-007", "BLOCK", f"panel {ps['index'] + 1} names the style pack '{pp}', but the sheet's is '{pack}': one pack per build"))
    if any(x["severity"] == "BLOCK" for x in fs):
        return done(True)
    # 5.20.0 (run day 2, platform item 2): every panel takes the standing rules as one map does (policy.on_build): its intent written in, its
    # deviations counted, and on the road (enforce) an unexplained one put back and said. The sheet's result carries them all, by panel.
    devs, pols, rule_errors = [], [], [srules["error"]] if srules.get("error") else []
    for ps in pspecs:
        pol_ = _policy.on_build(ps["data"])
        pols.append(pol_)
        if pol_.get("error"):
            rule_errors.append(f"panel {ps['index'] + 1}: {pol_['error']}")
        for r_ in pol_.get("reverted") or []:
            fs.append({**finding("MAP-POL-001", "INFO", f"[panel {ps['index'] + 1}] {r_['line']}", {"key": r_["key"], "asked_for": r_["value"], "drawn": r_["default"]}),
                       "panel": ps["index"] + 1})
        devs.append({"panel": ps["index"] + 1, **{k: v for k, v in (pol_.get("dev") or {}).items() if k in ("counts", "line", "items")},
                     "reverted": pol_.get("reverted") or [], "intent_set": pol_.get("intent") or []})
        # 1.4.0: the sheet's pack is every panel's. 5.24.0 (audit PS-06): written in after the rules ran on the panel, so what the sheet
        # itself sets is never a panel's unexplained deviation (it was put back in every panel on the road, as "not asked for")
        if pack != "default" and not (ps["data"].get("style") or {}).get("pack"):
            ps["data"]["style"] = {**(ps["data"].get("style") if isinstance(ps["data"].get("style"), dict) else {}), "pack": pack}
        Path(ps["spec"]).write_text(yaml.safe_dump(ps["data"], sort_keys=False, allow_unicode=True), encoding="utf-8")
    if rule_errors:
        checks.crashed("rules", "; ".join(rule_errors))
    else:
        checks.ran("rules", sum(len(d_["reverted"]) for d_ in devs) + len(srules["reverted"]))
    counts: dict = {}
    sdev = srules.get("dev") or {"items": [], "counts": {}, "unexplained_lines": []}
    for c_ in [d_.get("counts") or {} for d_ in devs] + [sdev.get("counts") or {}]:
        for k, v in c_.items():
            counts[k] = counts.get(k, 0) + int(v or 0)
    rev = [{**r_, "panel": d_["panel"]} for d_ in devs for r_ in d_["reverted"]] + list(srules["reverted"])
    said = [f"[panel {r_['panel']}] {r_['line']}" if r_.get("panel") else r_["line"] for r_ in rev]
    open_ = [f"[panel {d_['panel']}] {i['key']}: {_show(i['value'])} was not asked for (the default is {_show(i['default'])}: {i['says']})"
             for d_ in devs for i in d_.get("items") or [] if i.get("box") == "unexplained"] + list(sdev.get("unexplained_lines") or [])
    extra["deviations"] = {"counts": counts, "reverted": rev, "panels": devs, "sheet": {**sdev, "reverted": srules["reverted"]}, "mode": _policy.mode(),
                           "intent_set": [k for d_ in devs for k in d_["intent_set"]], "unexplained_lines": said or open_,
                           "line": f"deviations from the defaults over {len(devs)} panels and the sheet's own settings: "
                                   f"{sum(v for k, v in counts.items() if k != 'free')} (unexplained {counts.get('unexplained', 0)})"
                                   + (f"; {len(rev)} put back to the default" if rev else "")}
    tname = template or sheet.get("template") or "tabloid-landscape"
    try:
        tpl = lo.apply_layout(lo.load_template(tname), {"elements": {"title": {"placement": "outside"}}}, classic=True)
    except lo.LayoutError as ex:
        fs.append(finding("MAP-PNL-001", "BLOCK", str(ex)))
        return done(True)
    tpl = snug_footer(tpl)
    tpl["name"] = lo.template_label(tname)
    extra["template"] = tpl["name"]
    # pass 1: each panel as written
    first = []
    for ps in pspecs:
        try:
            first.append(mp.prepare(ps["spec"], brand=brand, template=tname, rules=False))     # the rules ran on the panel above
        except mp.PlanError as ex:
            fs.append(finding("MAP-PNL-001", "BLOCK", f"panel {ps['index'] + 1} does not plan: {str(ex).splitlines()[0][:300]}"))
    if len(first) != len(pspecs):
        return done(True)
    crs0 = first[0].crs
    extra.update(brand=first[0].brand, crs=crs0)
    # 4.2.0 (sheet #1): with shared.extent: each every panel has its own frame, so every panel keeps its own display CRS (Boston beside
    # Gilbert was drawn in Gilbert's UTM zone and came out rotated). One shared CRS is only needed where the panels share one frame.
    own_crs = (sheet.get("shared") or {}).get("extent") == "each"
    for ps, plan in zip(pspecs[1:], first[1:], strict=True):
        named = ((ps["data"].get("crs") or {}).get("display"))
        if named and plan.crs != crs0 and not own_crs:
            fs.append(finding("MAP-PNL-003", "BLOCK", f"panel {ps['index'] + 1} names the display CRS {named}, but the sheet's panels take the first panel's, {crs0}"))
    if any(x["severity"] == "BLOCK" for x in fs):
        return done(True)
    together = shared_classes.of_panels(first)
    classes = {(x["layer"], x["field"]) for x in together}
    sh = sheet["shared"]
    if sh.get("legend") == "shared":
        for plan in first[1:]:
            for l in plan.layers:
                a = next((x for x in first[0].layers if x.id == l.id), None) or _same_kind(first[0].layers, l)
                if l.cls is not None and (a is None or a.cls is None or (getattr(l.cls, "kind", "") == "numeric" and (l.id, l.value_field) not in classes
                                                                     and list(getattr(l.cls, "edges", []) or [])[1:-1] != list(getattr(a.cls, "edges", []) or [])[1:-1])):
                    fs.append(finding("MAP-PNL-005", "BLOCK", f"shared.legend is shared, but layer '{l.id}' is classed differently in another panel; use legend: each"))
                    break
    if any(x["severity"] == "BLOCK" for x in fs):
        return done(True)
    # pass 2: the first panel's CRS, the shared classes and, for union or first, an extent every panel's plan covers
    ext, bbox, ptpl, wins = shared_frame(sheet, first, tpl)
    plans = []
    for ps in pspecs:
        d = copy.deepcopy(ps["data"])
        if not own_crs:
            d.setdefault("crs", {})["display"] = crs0
        if sh.get("extent") in ("union", "first"):
            d["extent"] = {**(d.get("extent") or {}), "mode": "bbox", "bbox": bbox}
            d["extent"].pop("place", None), d["extent"].pop("preset", None)
        for ly in d.get("layers") or []:
            for x in together:
                shared_classes.give(ly, x)
        Path(ps["spec"]).write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True), encoding="utf-8")
        try:
            plans.append(mp.prepare(ps["spec"], brand=brand, template=ptpl, rules=False, window=wins[len(plans)]))
        except mp.PlanError as ex:
            fs.append(finding("MAP-PNL-001", "BLOCK", f"panel {ps['index'] + 1} does not plan with the sheet's CRS and extent: {str(ex).splitlines()[0][:300]}"))
            return done(True)
    if sh.get("extent") in ("union", "first"):                 # the frame is the panels' data, not the padded box the plans were given
        for plan in plans:
            plan.extent = ext
    state["audience"] = sheet.get("audience") or _panels_audience(pspecs)
    try:
        comp = compose(sheet, [{"plan": p, "caption": ps["caption"]} for p, ps in zip(plans, pspecs, strict=True)], tpl, panel_findings=False)
    except SheetError as ex:
        fs.append(finding(ex.fid, "BLOCK", str(ex)))
        return done(True)
    fs += comp["findings"]
    checks.ran("sheet", len([f_ for f_ in fs if str(f_.get("id", "")).startswith("MAP-PNL")]))
    if comp["svg"] is None:
        return done(True)
    svg = comp["svg"]
    p0 = plans[0]
    # 5.24.0 (spec one-contract W5; audits L-01, PAR-02, BLD-02): every panel's plan and drawing through the lint families of one map. A
    # sheet ran 7 of the 15 and dropped every plan-time finding, so a MapSpec blocked alone (no licence, MAP-LIC-001) built clean as a
    # panel, and a confidential layer lost its warning (MAP-TEL-002). Each finding is carried to the sheet marked with its panel; what
    # does not apply to a panel's kind of map is left out and counted, as on one map.
    panel_recs = []
    for k, (plan, r) in enumerate(zip(plans, comp["rendered"], strict=True)):
        recs_k = provenance.records(plan)
        panel_recs.append(recs_k)
        pc = deliver.Checks()
        pfs, _story = lint_run.plan_checks(plan, r, checks=pc, draft=draft, recs=recs_k, out_dir=None)
        pfs = list(pfs) + [f_ for f_ in pc.findings if f_ not in pfs]
        kept, na = deliver.apply_not_applicable(deliver.normalise(pfs), pols[k].get("applies"))
        if na:
            state["na"].append(na)
        fs += [g_ for g_ in (carry(f_, k, sh, bool(st_.get("text"))) for f_ in kept) if g_ is not None]
        checks.merge(pc.ledger(), prefix=f"[panel {k + 1}] ")
    # the sheet's own words: its title, subtitle, tagline and captions (audits L-01, L-14: the title a single map is warned about was drawn
    # on a sheet with no check at all)
    legend_titles = list(dict.fromkeys(str(row.get("title") or "") for r in comp["rendered"] for row in r.report.get("key") or []))
    fs += lint_run.text_checks({"title": st_.get("text"), "subtitle": st_.get("subtitle"), "tagline": st_.get("tagline"),
                                "captions": [ps["caption"] for ps in pspecs], "legend_titles": [x for x in legend_titles if x],
                                "source": credits.together(plans)}, p0.brand, checks=checks, client=__import__("ref_select").is_public(state["audience"]))
    fs += checks.run("brand", lambda: lint_run.guard_findings(svg, p0))
    fs += checks.run("output", lambda: output_lint.check_svg(svg))
    stem = f"{p0.pack['tokens'].get('output_prefix', '')}{sheet['id']}_{tpl['name']}{mr.pack_suffix(p0)}_v{mr.today().strftime('%Y%m%d')}"
    state["stem"] = stem
    # the sheet as one deliverable, for the checks and records that read a plan: its own id, its SheetSpec, its template
    splan = copy.copy(p0)
    splan.spec = {**p0.spec, "id": sheet["id"], "audience": state["audience"], "message": None}
    splan.spec_path = str(sheet_path)
    splan.tpl_name = tpl["name"]
    fs += checks.run("style", lambda: lint_run.style_findings(splan, out_dir))
    if os.environ.get("GMAP_DRAFT_SVG"):
        # 5.24.0 (audit RM-14): a job keeps the drawing's SVG beside its record for the readings, as a map's draft does; a sheet wrote none,
        # so its readings were a third of the set, or were taken from an earlier print draft's SVG
        try:
            Path(os.environ["GMAP_DRAFT_SVG"]).write_text(svg, encoding="utf-8")
        except OSError:
            pass
    extra.update(report=comp["report"], display={"sheet": display_record.of_sheet(plans, svg, comp["rendered"])}, style={"pack": getattr(getattr(p0, "style", None), "id", None) or pack}, audience=state["audience"],
                 **({"panel_crs": [p.crs for p in plans]} if own_crs and len({p.crs for p in plans}) > 1 else {}))
    if strict and any(x["severity"] == "BLOCK" for x in fs):
        return done()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    title = st_.get("text") or sheet["id"]
    written: list[Path] = state["written"]
    if draft:
        # one small picture of the whole sheet; the SVG, the PDF, the full-size PNG, the provenance sidecar and the terms register are
        # written by the build without `draft`, so a finished set is never half replaced
        import map_preview as pv
        dp = pv.write_draft(svg, out, stem)
        written.append(dp)
        state["files"] = [str(dp)]
        extra.update(dpi=pv.DRAFT_DPI, notes=["draft: one picture at 96 dpi; build again without the draft for the SVG, PDF and full-size PNG "
                                              "(and the reference library checks, the terms register and the file checks)"])
        checks.skipped("terms", "the terms register is written by the full build, not by a draft")
        return done()
    formats = formats or ["svg", "pdf"]
    sp = out / f"{stem}.svg"
    sp.write_text(svg, encoding="utf-8")
    written.append(sp)

    def add(found: list[dict]) -> None:               # a file check may repeat what the drawing's own check already said
        seen = {(f_.get("id"), f_.get("message")) for f_ in fs}
        fs.extend(f_ for f_ in found if (f_.get("id"), f_.get("message")) not in seen)
    if "svg" in formats:
        add(_file_checks(sp, splan, checks=checks, size_mm=mx.svg_size_mm(svg)))
    if any(f_ in formats for f_ in ("pdf", "png")):
        import map_brand
        props = {f_: map_brand.props_for(p0.brand, p0.manifest, f_) for f_ in ("pdf", "png")}
        dpi = min(float(p0.tpl.get("raster_default_dpi") or 300), 200)
        ex = mx.export(svg, out, stem, [f_ for f_ in formats if f_ in ("pdf", "png")], props=props, title=title, alt=sheet_alt([ps["caption"] for ps in pspecs]), dpi=dpi,
                       subject=f"A sheet of {len(plans)} maps", options=mx.options_from(None, export_options), style=getattr(p0, "style", None))
        extra["dpi"] = dpi
        for fp in ex["files"]:
            written.append(Path(fp))
            # 5.24.0 (audits L-01, BLD-22): every written file is read back; the PNG never was
            add(_file_checks(fp, splan, checks=checks, size_mm=ex["size_mm"], dpi=dpi))
    # provenance: every panel's records, deduplicated, and a panels block
    recs, seen = [], set()
    for k, recs_k in enumerate(panel_recs):
        for r in recs_k:
            key = (r.get("source_name"), r.get("library_ref"), r.get("sha256"), r.get("layer_id") if not str(r.get("layer_id", "")).startswith("basemap:") else "")
            r = {**r, "layer_id": f"p{k + 1}:{r['layer_id']}"}
            if key in seen:
                continue
            seen.add(key)
            recs.append(r)
    # 5.24.0 (audit BLD-22): the sidecar through provenance.write_sidecar, as a map's is, so it carries the spec it was built from (the
    # SheetSpec, by hash), the style pack and the audience; the hand-written one had none of the three. The panels block stays.
    prov = provenance.write_sidecar(out / f"{stem}.provenance.json", splan, recs, None)
    doc = json.loads(prov.read_text(encoding="utf-8"))
    doc.update({"kind": "sheet", "panels": [{"panel": k + 1, "spec": Path(ps["spec"]).name, "caption": ps["caption"], "frame": comp["report"]["panels"][k]}
                                             for k, ps in enumerate(pspecs)]})
    prov.write_text(json.dumps(doc, indent=2, default=str, ensure_ascii=False) + "\n", encoding="utf-8")
    written.append(prov)
    tdoc, tfs, tfiles = tr.for_deliverable(out, recs, deliverable="sheet", stem=stem, outputs={"svg": svg}, title=title,
                                           audience=state["audience"])       # 5.21.5: an internal sheet says so
    fs += tfs
    checks.ran("terms", len(tfs))
    written += [Path(x) for x in tfiles]
    if "svg" not in formats:
        try:
            sp.unlink()
        except OSError:               # 5.24.0 (audit BLD-22): a folder that keeps its files (5.21.2 guarded the map's same step); the SVG stays, unlisted
            pass
    state["files"] = [str(w) for w in written if w.suffix.lower() in (".svg", ".pdf", ".png") and (w != sp or "svg" in formats)]
    extra.update(provenance=str(prov), terms={"files": [str(x) for x in tfiles], "summary": tdoc["summary"]}, svg_bytes=len(svg.encode("utf-8")))
    return done()


def sheet_alt(captions: list) -> str:
    """The sheet's alternative text, in its SVG and its PNG: how many maps, and each caption."""
    return f"A sheet of {len(captions)} maps: " + "; ".join(str(c or f"panel {k + 1}") for k, c in enumerate(captions)) + "."


def _show(v) -> str:
    return ("on" if v else "off") if isinstance(v, bool) else str(v)


def _panels_audience(pspecs) -> str | None:
    """5.21.5 (TODO, left by 5.20.0): the panels' audience (each panel's MapSpec), so a sheet of internal maps says so in its terms."""
    for ps in pspecs:
        try:
            a = (gc.load_yaml(ps["spec"]) or {}).get("audience")
        except Exception:  # noqa: BLE001 - a panel spec that cannot be read again: no audience
            a = None
        if a:
            return str(a)
    return None
