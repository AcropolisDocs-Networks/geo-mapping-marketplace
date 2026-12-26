"""legend_draw: the drawing of a key, and of every swatch in it.

    draw_legend(blocks, fit, x, y, t, ...)         the whole key of a sheet (display.key.blocks, sized by legend.fit_legend)
    swatch(b, it, x, mid, t, ...)                  one row's swatch in millimetres, as the mark looks on the map (display.symbols): the only
                                                   place a swatch is drawn, for the sheet, the page, a saved picture and a video
    swatch_svg(b, it, t, scale)                    the same as a small standalone SVG, for a page
    picture(blocks, t, ...)                        a key as one SVG document, for a video's overlay
    bivariate_key(out, block, cx, cy, lpt, t)      the bivariate grid with arrowed axes, ticks and the two titles -> y below it
    nested_key(out, block, cx, cy, lpt, t)         nested proportional circles with leaders -> y below it
    swatch_pattern(it, x, y, w, h, t, layer_id)    a class swatch's hatch, over its colour (classes legends)
    layer_patterns(l, frame, t, to_sheet)          the hatch over each patterned class of an area layer, inside the layer's group

Geometry comes from legend.bivariate_layout and legend.nested_layout, so the size the legend was fitted to is the size drawn.
"""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import legend as lg  # noqa: E402
import limits  # noqa: E402
import patterns as pt  # noqa: E402
import svg_draw as sd  # noqa: E402
import textmeasure as tm  # noqa: E402
from display import symbols  # noqa: E402

PT = sd.PT


def _pattern_ref(layer_id: str, name: str | None, fill: str, t: dict) -> tuple[str, str]:
    """(defs, url) for a pattern over `fill`; ("", "") for none."""
    if not name or name == "none":
        return "", ""
    ink = pt.ink_for(fill, t)
    pid = pt.pattern_id(layer_id, name, ink)
    return pt.defs(pid, name, ink), f"url(#{pid})"


def swatch_pattern(it: dict, x: float, y: float, w: float, h: float, t: dict, layer_id: str) -> str:
    d, url = _pattern_ref(layer_id, it.get("pattern"), it["fill"], t)
    if not url:
        return ""
    return f"<defs>{d}</defs>" + sd.rect(x, y, w, h, url, "none", 0, f'data-pattern="{it["pattern"]}"')


def _arrow(x0, y0, x1, y1, col, w=0.22, head=1.1) -> str:
    """A line from (x0, y0) to (x1, y1) with a filled arrowhead at the far end."""
    a = math.atan2(y1 - y0, x1 - x0)
    bx, by = x1 - head * math.cos(a), y1 - head * math.sin(a)
    px, py = -math.sin(a) * head * 0.42, math.cos(a) * head * 0.42
    return (f'<path d="M{sd.num(x0)} {sd.num(y0)}L{sd.num(bx)} {sd.num(by)}" stroke="{col}" stroke-width="{sd.num(w)}" fill="none"/>'
            f'<path d="M{sd.num(x1)} {sd.num(y1)}L{sd.num(bx + px)} {sd.num(by + py)}L{sd.num(bx - px)} {sd.num(by - py)}Z" fill="{col}"/>')


def bivariate_key(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict) -> float:
    g = lg.bivariate_layout(b, lpt)
    n, c = g["n"], g["cell"]
    col = t["label"]
    ox, oy = cx, cy
    out.append(f'<g class="gm-legend-bivariate" data-layer="{sd.esc(b["layer"])}">')
    # the y field's title on the first line, then its axis up the left side with the arrow pointing up
    out.append(sd.text(ox + g["axis_x"], oy + g["y_title_base"], b["y"]["title"], lpt, col, weight=600, extra=' data-axis="y"'))
    out.append(_arrow(ox + g["axis_x"], oy + g["x_axis_y"], ox + g["axis_x"], oy + g["arrow_top"], col))
    for k, lab in enumerate(b["y"]["ticks"]):
        y = oy + g["grid_bottom"] - k * c
        out.append(f'<path d="M{sd.num(ox + g["axis_x"] - lg.BIV_TICK_MM)} {sd.num(y)}h{sd.num(lg.BIV_TICK_MM)}" stroke="{col}" stroke-width="0.18"/>')
        out.append(sd.text(ox + g["axis_x"] - lg.BIV_TICK_MM - 0.4, y + lpt * PT * 0.35, lab, lpt, col, anchor="end", num_cls=True))
    # the grid: row j = the y class from the bottom, column i = the x class from the left
    for j in range(n):
        for i in range(n):
            cell = b["cells"][j][i]
            x, y = ox + g["grid_left"] + i * c, oy + g["grid_bottom"] - (j + 1) * c
            op = float(cell.get("opacity") or 1.0)
            if op < 1:
                out.append(sd.rect(x, y, c, c, cell.get("ground") or t["land"]))
            out.append(sd.rect(x, y, c, c, cell["fill"], b.get("stroke") or t["background"], 0.3, f'data-cell="{i},{j}"' + (f' fill-opacity="{sd.num(op)}"' if op < 1 else "")))
            if cell.get("pattern") and cell["pattern"] != "none":
                out.append(swatch_pattern({"fill": cell["fill"], "pattern": cell["pattern"]}, x, y, c, c, t, b["layer"]))
    out.append(sd.rect(ox + g["grid_left"], oy + g["grid_top"], n * c, n * c, "none", t["legend_frame"], 0.2))
    # the x axis along the bottom, arrow to the right, its ticks and the x field's title under them
    out.append(_arrow(ox + g["axis_x"], oy + g["x_axis_y"], ox + g["arrow_right"], oy + g["x_axis_y"], col))
    for k, lab in enumerate(b["x"]["ticks"]):
        x = ox + g["grid_left"] + k * c
        out.append(f'<path d="M{sd.num(x)} {sd.num(oy + g["x_axis_y"])}v{sd.num(lg.BIV_TICK_MM)}" stroke="{col}" stroke-width="0.18"/>')
        out.append(sd.text(x, oy + g["x_tick_base"], lab, lpt, col, anchor="middle", num_cls=True))
    out.append(sd.text(ox + g["grid_left"], oy + g["x_title_base"], b["x"]["title"], lpt, col, weight=600, extra=' data-axis="x"'))
    if g["nodata"]:
        y = oy + g["nodata"]["y"]
        out.append(swatch(b, {"stroke": t["legend_frame"], **b["nodata"]}, ox, y + lg.SWATCH_H_MM / 2, t))
        out.append(sd.text(ox + lg.SWATCH_W_MM + 2.0, y + lg.SWATCH_H_MM / 2 + lpt * PT * 0.35, b["nodata"]["label"], lpt, col))
    bottom = oy + g["h"]
    nl = lg.note_lines(b, lpt)
    if nl:
        npt = lpt - 1
        bottom -= tm.line_height_mm(npt) * len(nl)
        for line in nl:
            out.append(sd.text(ox, bottom + npt * PT * 0.85, line, npt, col, num_cls=True))
            bottom += tm.line_height_mm(npt)
    out.append("</g>")
    return bottom


def nested_key(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict) -> float:
    g = lg.nested_layout(b, lpt)
    col = t["label"]
    ring = b.get("ring") or t["label"]
    x0 = cx + g["cx"]
    out.append(f'<g class="gm-legend-nested" data-layer="{sd.esc(b["layer"])}">')
    for it, top in zip(g["items"], g["tops"]):               # largest first, so the smaller circles sit in front
        r = float(it["size_mm"]) / 2
        out.append(f'<circle cx="{sd.num(x0)}" cy="{sd.num(cy + top + r)}" r="{sd.num(r)}" fill="{it["fill"]}" fill-opacity="{sd.num(float(it.get("opacity") or lg.PROPORTIONAL_OPACITY))}" '
                   f'stroke="{ring}" stroke-width="0.18"/>')
    for it, top, ly in zip(g["items"], g["tops"], g["label_ys"]):
        y_top, y_lab = cy + top, cy + ly
        # 5.24.2 (run 10, item 29.7): straight across when the number is level with its circle's top; else across, a short slope, and a
        # level tick into the number, stopping short of it
        bend = 1.4 if abs(y_lab - y_top) > 0.05 else 0.0
        out.append(f'<path d="M{sd.num(x0)} {sd.num(y_top)}H{sd.num(cx + g["leader_x"] - bend - 0.5)}L{sd.num(cx + g["leader_x"] - 0.5)} {sd.num(y_lab)}'
                   f'H{sd.num(cx + g["label_x"] - 0.5)}" '
                   f'stroke="{col}" stroke-width="0.15" fill="none" stroke-dasharray="0.5 0.35"/>')
        out.append(sd.text(cx + g["label_x"], y_lab + lpt * PT * 0.35, it["label"], lpt, col, num_cls=True))
    out.append("</g>")
    return cy + g["h"]


# ------------------------------------------------------------------------------------------------------------- one swatch
LINE, BOX, SYMBOL = "line", "area", "point"


def swatch_kind(b: dict, it: dict) -> str:
    if b["kind"] == "lines" and not it.get("dot"):
        return LINE
    return SYMBOL if it.get("shape") and (b["kind"] in ("points", "proportional") or b.get("point_keys") or it.get("dot")) else BOX


def faint(color, ground: str) -> bool:
    """Whether a colour all but vanishes on the key's ground."""
    import colorlib as cl
    if not color or color == "none":
        return True
    return (str(color).startswith("#") and str(ground).startswith("#") and cl.contrast(color, ground) < limits.get("key_ground_contrast_min")
            and cl.delta_e(color, ground) < limits.get("key_ground_delta_e_min"))


def key_edge(fill, stroke, ground: str, t: dict) -> tuple[str, bool]:
    """(the edge a swatch is drawn with, whether it is the key's and not the mark's): the mark's own while it shows on the key's ground, else
    the key's frame, or the label ink round a fill that vanishes there too."""
    if not faint(stroke, ground):
        return stroke, False
    return (t["label"], True) if faint(fill, ground) else (t["legend_frame"], True)


def seen_color(b: dict, it: dict, t: dict) -> str | None:
    """The one colour a reader sees a row's mark in: its own at its strength, over what the map draws it on."""
    import colorlib as cl
    col = it.get("stroke") if swatch_kind(b, it) == LINE or it.get("outline") else it.get("fill")
    op = float(it.get("opacity") if it.get("opacity") is not None else 1.0) * float(b.get("key_opacity") or 1.0)
    if op >= 1 or not str(col or "").startswith("#"):
        return col
    ground, over = it.get("ground") or t["land"], it.get("ground_over")
    if isinstance(over, dict) and over.get("fill"):
        ground = cl.mix(ground, over["fill"], float(over.get("opacity", 1.0)))
    return cl.mix(ground, col, op)


def swatch_size(b: dict, it: dict) -> tuple[float, float]:
    """The room a swatch takes, (width, height) in mm."""
    kind = swatch_kind(b, it)
    d = float(it.get("size_mm") or 0.0) if kind == SYMBOL else 0.0
    if kind == SYMBOL and it.get("shape") == "pointer":
        d *= 2.0
    return max(lg.SWATCH_W_MM, d + 1.5 if d else 0.0), max(lg.SWATCH_H_MM, d + 0.8 if d else 0.0, float(it.get("width_mm") or 0.0) + 0.4 if kind == LINE else 0.0)


def swatch(b: dict, it: dict, x: float, mid: float, t: dict, *, on: str | None = None, hatch: dict | None = None) -> str:
    """One row's swatch, its left edge at `x`, centred on `mid`: the mark's shape, colours, size, dash and strength, over the ground the map
    draws it on. `on` is the key's own ground; `hatch` {colour: pattern id} the fills a pen style draws hatched. The group names what it
    keys (data-of: the layer, and its class or the rest of a highlight) and how it looks (data-key, data-color, data-strength, data-mm), so a
    check sets the key beside the map without parsing paths."""
    on = on or t["legend_bg"]
    kind = swatch_kind(b, it)
    dim = float(b.get("key_opacity") or 1.0)
    op = float(it.get("opacity") if it.get("opacity") is not None else 1.0)
    body = {LINE: _line_swatch, BOX: _box_swatch, SYMBOL: _symbol_swatch}[kind](b, it, x, mid, t, on, dim, op, hatch or {})
    col = it.get("stroke") if kind == LINE or it.get("outline") else it.get("fill")
    mm = it.get("width_mm") if kind == LINE else it.get("size_mm")
    part = "rest" if it.get("rest") and it.get("class_index") is None else -1 if it.get("nodata") else it.get("class_index")
    of = sd.esc(str(b.get("layer") or "")) + (f":{part}" if part is not None else "")
    says = f'data-key="{kind}" data-of="{of}" data-color="{col}" data-strength="{sd.num(dim * op)}"' + (f' data-mm="{sd.num(float(mm))}"' if mm and kind != BOX else "")
    if kind != LINE and (it.get("shape") or b.get("swatch")):
        says += f' data-shape="{it.get("shape") or b.get("swatch")}"'
    return f"<g {says}{symbols.ink_note(it.get('ink'))}>{body}</g>"


def _dimmed(inner: str, dim: float) -> str:
    return f'<g opacity="{sd.num(dim)}" data-emphasis="key">{inner}</g>' if dim < 1 else inner


def _line_swatch(b, it, x, mid, t, on, dim, op, hatch) -> str:
    w = max(float(it.get("width_mm") or 0.3), limits.get("key_line_min_mm"))
    dash = f' stroke-dasharray="{sd.esc(it["dash"])}"' if it.get("dash") else ""
    out = []
    cas = it.get("casing")
    end = (w + (float(cas["extra_mm"]) if cas and not faint(cas["color"], on) else 0.0)) / 2     # its round ends stay inside the swatch, so wide and thin samples line up
    path = f'd="M{sd.num(x + end)} {sd.num(mid)}h{sd.num(max(lg.SWATCH_W_MM - 2 * end, 0.1))}" fill="none" stroke-linecap="round"'
    if cas and not faint(cas["color"], on):
        out.append(f'<path {path} stroke="{cas["color"]}" stroke-width="{sd.num(w + float(cas["extra_mm"]))}" stroke-opacity="{sd.num(float(cas.get("opacity", 1.0)))}"{dash}/>')
    if dim * op < 1:                                        # the colour a reader sees: the line at its strength over the land it is drawn on
        out.append(f'<path {path} stroke="{t["land"]}" stroke-width="{sd.num(w)}"{dash}/>')
    out.append(_dimmed(f'<path {path} stroke="{it["stroke"]}" stroke-width="{sd.num(w)}"{dash}' + (f' stroke-opacity="{sd.num(op)}"' if op < 1 else "") + "/>", dim))
    return "".join(out)


def _symbol_swatch(b, it, x, mid, t, on, dim, op, hatch) -> str:
    d = max(float(it.get("size_mm") or 1.0), limits.get("key_dot_least_mm"))
    cx = x + swatch_size(b, it)[0] / 2
    alone = d >= limits.get("key_dot_alone_mm") or it.get("hollow")
    step = max(d * 1.4, 1.0)
    spots = [(cx, mid)] if alone else [(cx - step, mid + 0.35), (cx, mid - 0.45), (cx + step, mid + 0.35)]
    shape = it["shape"]
    under, over = [], []
    for px, py in spots:
        if it.get("hollow"):
            ring = float(it.get("ring_mm") or 0.35)
            over.append(f'<path d="{sd.symbol_path(shape, px, py, max(d - ring, ring))}" fill="none" stroke="{it["fill"]}" stroke-width="{sd.num(ring)}"/>')
            continue
        path = f'd="{sd.symbol_path(shape, px, py, d)}"'
        edge, w = it.get("stroke"), float(it.get("width_mm") or 0.0)
        if faint(it.get("fill"), on) and faint(edge, on):
            edge, w = t["label"], 0.2
        cased = edge not in (None, "", "none") and w > 0
        behind = cased and bool(it.get("edge_under"))
        if dim * op < 1:
            under.append(f'<path {path} fill="{t["land"]}"/>')
        paint = f'fill="{hatch.get(it.get("fill"), it.get("fill")) if not it.get("solid") else it.get("fill")}"' + (f' fill-opacity="{sd.num(op)}"' if op < 1 else "")
        ring = f' stroke="{edge}" stroke-width="{sd.num(w)}"' + (f' stroke-opacity="{sd.num(float(it["stroke_opacity"]))}"' if it.get("stroke_opacity") is not None else "") if cased else ""
        if behind:
            over.append(f'<path {path} fill="{edge}"{ring}/>')
        solid = ' data-solid="1"' if it.get("solid") else ""
        over.append(f"<path{solid} {path} {paint}{'' if behind else ring}/>")
    return "".join(under) + _dimmed("".join(over), dim)


def _box_swatch(b, it, x, mid, t, on, dim, op, hatch) -> str:
    w, h = lg.SWATCH_W_MM, lg.SWATCH_H_MM
    fill = None if it.get("outline") else it.get("fill")
    edge, own = key_edge(fill, it.get("stroke"), on, t)
    sw = min(float(it.get("width_mm") or 0.15), limits.get("key_edge_max_mm")) if not own else 0.25 if edge == t["label"] else 0.15
    cell = b.get("swatch")
    if cell in ("hexagon", "square"):
        shape = f'<path d="{swatch_path(cell, x + w / 2, mid, h - sw)}" stroke-linejoin="round"'
    else:
        shape = f'<rect x="{sd.num(x + sw / 2)}" y="{sd.num(mid - h / 2 + sw / 2)}" width="{sd.num(w - sw)}" height="{sd.num(h - sw)}"'
    see = bool(fill) and dim * op < 1
    out = []
    if see:                                                 # over what the map draws it over: the land, the water, the layer under it
        out.append(f'{shape} fill="{it.get("ground") or t["land"]}"/>')
        over = it.get("ground_over")
        if isinstance(over, dict) and over.get("fill"):
            out.append(f'{shape} fill="{over["fill"]}" fill-opacity="{float(over.get("opacity", 1.0)):g}"/>')
        if it.get("relief") and not cell:                   # over a hillshade: the lit and the shaded side
            y0, y1 = mid - h / 2 + sw, mid + h / 2 - sw
            out.append(f'<path d="M{sd.num(x + w - sw)} {sd.num(y0)}V{sd.num(y1)}H{sd.num(x + sw)}Z" fill="{t["label"]}" fill-opacity="0.28"/>')
    inner = []
    if fill:
        inner.append(f'{shape} fill="{hatch.get(fill, fill)}"' + (f' fill-opacity="{sd.num(op)}"' if op < 1 else "") + "/>")
        if it.get("pattern"):
            d, url = _pattern_ref(b.get("layer") or "key", it["pattern"], fill, t)
            if url:
                inner.append(f'<defs>{d}</defs>{shape} fill="{url}" data-pattern="{it["pattern"]}"/>')
    sop = it.get("stroke_opacity") if not own else None
    inner.append(f'{shape} fill="none" stroke="{edge}" stroke-width="{sd.num(sw)}"' + (f' stroke-dasharray="{sd.esc(it["dash"])}"' if it.get("dash") else "")
                 + (f' stroke-opacity="{sd.num(float(sop))}"' if sop is not None else "") + (' data-edge="key"' if own else "") + "/>")
    return "".join(out) + _dimmed("".join(inner), dim)


def swatch_path(shape: str, cx: float, cy: float, h: float) -> str:
    """A cell's shape, `h` mm tall and centred on (cx, cy): a flat-topped hexagon or a square."""
    if shape == "square":
        s = h / 2
        return f"M{sd.num(cx - s)} {sd.num(cy - s)}h{sd.num(2 * s)}v{sd.num(2 * s)}h{sd.num(-2 * s)}Z"
    r = h / 2 / 0.8660254
    pts = [(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in (0, 60, 120, 180, 240, 300)]
    return "M" + "L".join(f"{sd.num(x)} {sd.num(y)}" for x, y in pts) + "Z"


def swatch_svg(b: dict, it: dict, t: dict, scale: float, *, cls: str = "gm-ks", ns: bool = False) -> str:
    """A swatch as its own SVG, `scale` CSS pixels to the millimetre: the page's key, its phone key and its layer list, and with the name
    space the picture a reader saves."""
    w, h = swatch_size(b, it)
    head = ' xmlns="http://www.w3.org/2000/svg"' if ns else ""
    return (f'<svg{head} class="{cls}" width="{sd.num(w * scale)}" height="{sd.num(h * scale)}" viewBox="0 0 {sd.num(w)} {sd.num(h)}" aria-hidden="true">'
            f"{swatch(b, it, (w - lg.SWATCH_W_MM) / 2 if swatch_kind(b, it) != SYMBOL else 0.0, h / 2, t)}</svg>")


def strip_svg(b: dict | None, cells: list[dict], t: dict, scale: float, *, cls: str) -> str:
    """The colours of a layer's classes side by side in one box, each at its strength over what the map draws it on."""
    w, h = lg.SWATCH_W_MM, lg.SWATCH_H_MM
    k, body = w / max(len(cells), 1), []
    for i, it in enumerate(cells):
        op = float(it.get("opacity") if it.get("opacity") is not None else 1.0) * float((b or {}).get("key_opacity") or 1.0)
        x, over = f'x="{sd.num(i * k)}" y="0" width="{sd.num(k + 0.02)}" height="{sd.num(h)}"', it.get("ground_over")
        if op < 1:
            body.append(f'<rect {x} fill="{it.get("ground") or t["land"]}"/>')
            if isinstance(over, dict) and over.get("fill"):
                body.append(f'<rect {x} fill="{over["fill"]}" fill-opacity="{float(over.get("opacity", 1.0)):g}"/>')
        body.append(f'<rect {x} fill="{it.get("fill") or it.get("stroke")}"' + (f' fill-opacity="{sd.num(op)}"' if op < 1 else "") + "/>")
    if cells:
        body.append(sd.rect(0.07, 0.07, w - 0.14, h - 0.14, "none", t["legend_frame"], 0.14))
    return f'<svg class="{cls}" width="{sd.num(w * scale)}" height="{sd.num(h * scale)}" viewBox="0 0 {sd.num(w)} {sd.num(h)}" aria-hidden="true">{"".join(body)}</svg>'


# ------------------------------------------------------------------------------------------------------------- the whole key
def draw_legend(blocks: list[dict], fit: dict, x: float, y: float, t: dict, header: str | None = None, frame: "bool | str" = True, hatch: dict | None = None) -> str:
    """The key of a sheet. `header` is its own title (elements.legend.title); `frame: false` drops the panel behind it; `hatch` as in swatch."""
    size = fit["size"]
    lpt, tpt = fit["label_pt"], fit["label_pt"] + 1.0
    if isinstance(frame, str) and frame in ("ruled", "cartouche"):
        import ornaments
        panel = ornaments.legend_frame(frame, x, y, size["width"], size["height"], t)
    else:
        panel = sd.rect(x, y, size["width"], size["height"], t["legend_bg"], t["legend_frame"], 0.2) if frame else ""
    out = [f'<g class="gm-legend" role="group" aria-label="Legend"{"" if frame else " data-frame=" + chr(34) + "none" + chr(34)}>', panel]
    on = t["legend_bg"] if frame else t["background"]
    cx, cy0 = x + lg.PAD_MM, y + lg.PAD_MM
    if header:
        out.append(sd.text(cx, cy0 + tpt * PT * 0.85, header, tpt + 0.5, t["label"], weight=700))
        cy0 += tm.line_height_mm(tpt + 0.5) + 1.5
    wrap = bool(fit.get("wrap") or size.get("wrap"))
    for ci, idxs in enumerate(size["columns"]):
        cy = cy0
        for bi in idxs:
            b = blocks[bi]
            for line in lg.title_lines(b, lpt, tpt, wrap):
                out.append(sd.text(cx, cy + tpt * PT * 0.85, line, tpt, t["label"], weight=600))
                cy += tm.line_height_mm(tpt)
            cy += 1.0 if b.get("title") else 0.0
            if b["kind"] in ("ramp", "image"):
                cy = _bar_or_picture(out, b, cx, cy, lpt, t) + lg.BLOCK_GAP_MM
            elif b["kind"] == "bivariate" or (b["kind"] == "proportional" and b.get("nested")):
                inner: list[str] = []
                cy = (bivariate_key if b["kind"] == "bivariate" else nested_key)(inner, b, cx, cy, lpt, t) + lg.BLOCK_GAP_MM
                out.append(_dimmed("".join(inner), float(b.get("key_opacity") or 1.0)))
            else:
                cy = _rows(out, b, cx, cy, lpt, t, wrap, on, hatch) + lg.gap_after(blocks, bi) - lg.ROW_GAP_MM
        cx += size["col_widths"][ci] + lg.COL_GAP_MM
    out.append("</g>")
    return "".join(out)


def _rows(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict, wrap: bool, on: str, hatch: dict | None) -> float:
    mode = lg.counts_mode(b)
    left = cx + lg.label_column_width(b, lpt, wrap)
    most = max((int(i.get("count") or 0) for i in b["items"]), default=0) or 1
    heads = lg.group_heading_at(b)
    lh = tm.line_height_mm(lpt)
    for i, it in enumerate(b["items"]):
        if i in heads:
            out.append(sd.text(cx, cy + lpt * PT * 0.85, heads[i], lpt, t["label"], weight=600))
            cy += lh + lg.ROW_GAP_MM
        ih = lg.item_height(it, lpt, wrap)
        mid = cy + ih / 2
        icon_w = max(lg.SWATCH_W_MM, float(it.get("size_mm") or 0) + 1.5)
        if b["kind"] == "swatches":                         # a map service's own picture of its symbol
            s, op = float(it.get("size_mm", lg.SWATCH_IMG_MM)), float(it.get("opacity") or 1.0) * float(b.get("key_opacity") or 1.0)
            out.append(f'<image class="gm-legend-img" x="{sd.num(cx + (icon_w - s) / 2)}" y="{sd.num(mid - s / 2)}" width="{sd.num(s)}" height="{sd.num(s)}"'
                       + (f' opacity="{op:g}"' if op < 1 else "") + f' preserveAspectRatio="xMidYMid meet" href="{it["href"]}"/>')
        else:
            out.append(swatch(b, it, cx, mid, t, on=on, hatch=hatch))
        lines = lg.item_lines(it["label"], lpt, wrap or bool(it.get("wrap")))
        for li, line in enumerate(lines):
            out.append(sd.text(cx + icon_w + 2.0, mid - (len(lines) - 1) * lh / 2 + li * lh + lpt * PT * 0.35, line, lpt, t["label"], num_cls=True))
        if mode and it.get("count") is not None:
            n = int(it["count"])
            if mode == "bars":
                out.append(f'<rect class="gm-legend-count" x="{sd.num(left + lg.COUNT_GAP_MM)}" y="{sd.num(mid - lg.COUNT_BAR_H_MM / 2)}" width="{sd.num(max(lg.COUNT_BAR_W_MM * n / most, 0.25 if n else 0.0))}" '
                           f'height="{sd.num(lg.COUNT_BAR_H_MM)}" fill="{t["label"]}" fill-opacity="0.35"/>')
            out.append(sd.text(left + lg.counts_width(b, lpt), mid + (lpt - 1) * PT * 0.35, lg.count_text(it), lpt - 1, t["label"], anchor="end", num_cls=True))
        cy += ih + lg.ROW_GAP_MM
    return _notes(out, b, cx, cy, lpt, t)


def _notes(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict) -> float:
    for line in lg.note_lines(b, lpt):
        out.append(sd.text(cx, cy + (lpt - 1) * PT * 0.85, line, lpt - 1, t["label"], num_cls=True))
        cy += tm.line_height_mm(lpt - 1)
    return cy


def _stop_at(stops: list, pos: float) -> str:
    """The ramp's own stop nearest a position: no colour is made up."""
    return stops[max(0, min(len(stops) - 1, int(round(pos * (len(stops) - 1)))))]


def _bar_or_picture(out: list, b: dict, cx: float, cy: float, lpt: float, t: dict) -> float:
    """A continuous ramp (one gradient through the brand ramp's tokens, its values under it) or a service's picture of its legend."""
    dim = float(b.get("key_opacity") or 1.0)
    if b["kind"] == "image":
        for it in b["items"]:
            out.append(_dimmed(f'<image class="gm-legend-img" x="{sd.num(cx)}" y="{sd.num(cy)}" width="{sd.num(it["w_mm"])}" height="{sd.num(it["h_mm"])}" preserveAspectRatio="xMinYMin meet" href="{it["href"]}"/>', dim))
            cy += float(it["h_mm"]) + lg.ROW_GAP_MM
        return _notes(out, b, cx, cy, lpt, t)
    items, stops, full = b["items"], b["stops"], b.get("alpha_full_at")
    x0 = cx + (tm.width_mm(items[0]["label"], lpt, 400, tnum=True) / 2 if items else 0.0)
    w, h = float(b.get("w_mm") or lg.RAMP_W_MM), lg.RAMP_H_MM
    gid = f"gm-ramp-{re.sub(r'[^A-Za-z0-9_-]', '-', str(b['layer']))}"
    at = [(i / (len(stops) - 1), c) for i, c in enumerate(stops)]
    if full:                                                # value by alpha: the bar fades in as the surface does
        at = sorted([*at, (float(full), _stop_at(stops, float(full)))])
    out.append(f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="0">'
               + "".join(f'<stop offset="{sd.num(o)}" stop-color="{c}"' + (f' stop-opacity="{sd.num(min(1.0, o / float(full)))}"' if full and o < full else "") + "/>" for o, c in at) + "</linearGradient></defs>")
    op = float(b.get("opacity") or 1.0) * dim
    if op < 1 or full:
        out.append(sd.rect(x0, cy, w, h, t["land"]))
    out.append(sd.rect(x0, cy, w, h, f"url(#{gid})", t["legend_frame"], 0.15, f'fill-opacity="{sd.num(op)}"' if op < 1 else ""))
    for it in items:
        x = x0 + w * float(it["pos"])
        out.append(f'<path d="M{sd.num(x)} {sd.num(cy + h)}v0.8" stroke="{t["label"]}" stroke-width="0.15" fill="none"/>')
        out.append(sd.text(x, cy + h + 0.8 + lpt * PT * 0.95, it["label"], lpt, t["label"], anchor="middle", num_cls=True))
    return _notes(out, b, cx, cy + h + 0.8 + tm.line_height_mm(lpt), lpt, t)


def picture(blocks: list[dict], t: dict, *, label_pt: float, max_w_mm: float, max_h_mm: float, header: str | None = None, frame: bool = True) -> tuple[str, float, float]:
    """A key as one SVG document sized to itself, for a surface that lays pictures over its frames (a video) -> (svg, width mm, height mm)."""
    fit = lg.fit_legend(blocks, max_w_mm, max_h_mm, template_kind="slide", header=header, start_pt=label_pt)
    w, h = float(fit["size"]["width"]), float(fit["size"]["height"])
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{sd.num(w)}mm" height="{sd.num(h)}mm" viewBox="0 0 {sd.num(w)} {sd.num(h)}">'
            f"{draw_legend(blocks, fit, 0.0, 0.0, t, header=header, frame=frame)}</svg>"), w, h


def layer_patterns(l, frame, t: dict, to_sheet) -> str:
    """The hatch over each patterned class of an area layer, drawn inside the layer's group right after its fills, one group per class marked
    with its class and pattern so the accessibility lint can read back what was drawn (a11y_lint.svg_patterns)."""
    pats = (l.symbol or {}).get("_patterns")
    nd = (l.symbol or {}).get("_nodata_pattern")         # 5.23.0 (fixkeys 5): the unclassed areas hatched (a dasymetric zone with no mask)
    one = (l.symbol or {}).get("_one_pattern")
    if one and l.kind == "polygon" and l.cls is None:     # 5.24.3 (run 11, item 32.8): one hatch over a single-symbol area layer
        geoms, keep = to_sheet(l.gdf, frame, True)
        d, url = _pattern_ref(l.id, one, l.fill if str(l.fill or "").startswith("#") else t["land"], t)
        paths = "".join(f'<path d="{p}"/>' for p in (sd.polygon_path(geoms[i]) for i in np.where(keep)[0]) if p)
        if not url or not paths:
            return ""
        return (f"<defs>{d}</defs>" f'<g class="gm-pattern" data-layer="{sd.esc(l.id)}" data-class="0" data-pattern="{one}" fill="{url}" '
                f'stroke="none" fill-rule="evenodd">{paths}</g>')
    if not (pats or nd) or l.kind != "polygon" or l.cls is None:
        return ""
    geoms, keep = to_sheet(l.gdf, frame, True)
    assigned = np.asarray(l.cls.assigned)
    out = []
    if nd:
        d, url = _pattern_ref(l.id, nd, t["no_data"], t)
        sel = np.where(keep & (assigned == -1))[0]
        if url and len(sel):
            paths = "".join(f'<path d="{p}"/>' for p in (sd.polygon_path(geoms[i]) for i in sel) if p)
            out.append(f"<defs>{d}</defs>")
            out.append(f'<g class="gm-pattern" data-layer="{sd.esc(l.id)}" data-class="-1" data-pattern="{nd}" fill="{url}" '
                       f'stroke="{t["label"]}" stroke-width="0.25" fill-rule="evenodd">{paths}</g>')
    pats = pats or []
    for ci, name in enumerate(pats):
        if not name or name == "none" or ci >= len(l.colors):
            continue
        d, url = _pattern_ref(l.id, name, l.colors[ci], t)
        sel = np.where(keep & (assigned == ci))[0]
        out.append(f"<defs>{d}</defs>")
        paths = "".join(f'<path d="{p}"/>' for p in (sd.polygon_path(geoms[i]) for i in sel) if p)
        out.append(f'<g class="gm-pattern" data-layer="{sd.esc(l.id)}" data-class="{ci}" data-pattern="{name}" fill="{url}" stroke="none" fill-rule="evenodd">'
                   f"{paths}</g>")
    return "".join(out)
