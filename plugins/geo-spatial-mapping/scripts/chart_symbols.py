"""chart_symbols: a small chart drawn at each place (5.23.0, the map-types spec of 2026-12-03, T2; GIS Geography types 15 and 21).

A layer with `role: charts` and a `chart:` block draws one chart per feature (a point, or the inside point of an area):

    chart: {kind: pie | donut | bar | stacked | coxcomb | spark, fields: [a, b, c], size: {by: total, min_mm: 6, max_mm: 18},
            max_shift_mm: <how far a symbol may move off its place, default half the largest>, labels: {a: "Label"}}

Rules (the spec's T2):
  - At most six parts; the rest are summed as Other (MAP-CART-049). One order and one colour per part on every symbol.
  - pie, donut: the area of the symbol is proportional to the total (diameter by the square root), slices clockwise from the top.
  - coxcomb: petals at equal angles, the first at the top; a petal's radius by the square root of its value over the largest value anywhere.
  - bar: one bar per part on one height scale across the map; stacked: one column whose height is the total, on one scale.
  - spark: the fields are a series in order (periods); every spark shares one y scale.
  - Symbols that collide move off their place by up to max_shift_mm with a thin leader back to it; the smallest that still collide are left
    out with MAP-CART-050. The key gives the parts (swatches), then the size.

The same geometry serves the print map (millimetres on the sheet), the web page (one SVG per feature, in CSS pixels, at most WEB_CAP of them:
MAP-WEB-048 above it) and the event video (a pie or a coxcomb grown with its total).
"""
from __future__ import annotations

import math
import re

import numpy as np

import limits

KINDS = ("pie", "donut", "bar", "stacked", "coxcomb", "spark")
ROUND_KINDS = ("pie", "donut", "coxcomb")
MAX_PARTS = 6
WEB_CAP = 500                 # spike S4: at most this many chart images on one page
DEFAULT_MIN_MM = 6.0
DEFAULT_MAX_MM = 18.0
OTHER = "Other"


class ChartError(ValueError):
    """A chart block that cannot be drawn (no fields, an unknown kind)."""


def _num(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if abs(v) < 1e6 else f"{v:.0f}"


def config(chart: dict | None, columns) -> dict:
    """The chart block made whole: kind, fields (as given; the columns must exist), size, max_shift_mm, labels. Raises ChartError."""
    c = dict(chart or {})
    kind = str(c.get("kind") or "pie").lower()
    if kind not in KINDS:
        raise ChartError(f"chart kind is one of {', '.join(KINDS)}, not '{kind}'")
    fields = [str(f) for f in (c.get("fields") or [])]
    if not fields:
        raise ChartError("chart needs fields: the columns each chart is made of (the parts, or the periods of a spark)")
    cols = set(str(x) for x in columns)
    miss = [f for f in fields if f not in cols]
    if miss:
        raise ChartError(f"chart fields {', '.join(miss)} are not columns of the layer")
    size = dict(c.get("size") or {})
    mn, mx = float(size.get("min_mm", DEFAULT_MIN_MM)), float(size.get("max_mm", DEFAULT_MAX_MM))
    if not 0 < mn <= mx:
        raise ChartError("chart size: min_mm and max_mm are positive, min_mm no larger than max_mm")
    labels = {str(k): str(v) for k, v in (c.get("labels") or {}).items()}
    return {"kind": kind, "fields": fields, "min_mm": mn, "max_mm": mx, "by": str(size.get("by") or "total"), "unit": c.get("unit"),
            # 5.23.0 (fixkeys 6): by default a chart may move up to three quarters of the largest symbol, with a leader: with whole circles
            # kept apart (no 8 percent overlap any more) half of it left a pie that overlapped a neighbour nowhere to go
            "max_shift_mm": float(c["max_shift_mm"]) if c.get("max_shift_mm") is not None else mx * 0.75, "labels": labels}


def values(gdf, cfg: dict) -> tuple[np.ndarray, list[str], list[dict]]:
    """(values n x k, part names, findings): the fields as numbers (missing and negative as 0). A pie, donut, bar, stacked or coxcomb chart
    keeps at most six parts: the largest five by their sum across the map, and Other summing the rest (MAP-CART-049). A spark keeps its
    periods in order (a series has no Other)."""
    import pandas as pd
    v = np.column_stack([pd.to_numeric(gdf[f], errors="coerce").to_numpy(dtype="float64", na_value=np.nan) for f in cfg["fields"]]) \
        if len(gdf) else np.zeros((0, len(cfg["fields"])))
    import reader_words as rw            # 5.23.0 (cold reads, fixkeys 3): "mhz_600" keyed "600 MHz", "h18" keyed "18:00"
    names = [cfg["labels"].get(f, rw.label(f)) for f in cfg["fields"]]
    findings = []
    if cfg["kind"] == "spark":
        return v, names, findings
    v = np.where(np.isfinite(v) & (v > 0), v, 0.0)
    if v.shape[1] > MAX_PARTS:
        sums = v.sum(axis=0)
        keep = sorted(np.argsort(-sums)[: MAX_PARTS - 1].tolist())            # the five largest, in the order given
        rest = [i for i in range(v.shape[1]) if i not in keep]
        findings.append({"id": "MAP-CART-049", "severity": "WARN", "detail": {"parts": v.shape[1], "grouped": [cfg["fields"][i] for i in rest]},
                         "message": f"chart: {v.shape[1]} parts are more than {MAX_PARTS} a reader can tell apart; "
                                    f"{', '.join(cfg['fields'][i] for i in rest)} are summed as Other (name fewer fields, or group them first)"})
        v = np.column_stack([v[:, keep], v[:, rest].sum(axis=1)])
        names = [names[i] for i in keep] + [OTHER]
    return v, names, findings


def part_colors(tokens: dict, names: list[str]) -> list[str]:
    """One colour per part, from the brand's categorical colours; Other in the no-data grey."""
    import classify as cf
    n = len(names) - (1 if names and names[-1] == OTHER else 0)
    cols = list(cf.palette(tokens, "categorical", max(1, n))["colors"])[:n] if n else []
    if names and names[-1] == OTHER:
        cols.append(tokens.get("no_data") or tokens["frame"])
    return cols


def sizes_mm(v: np.ndarray, cfg: dict) -> np.ndarray:
    """The symbol's size per feature, in mm on the sheet. Round charts: the diameter, area proportional to the total (min_mm..max_mm). Bars,
    stacks and sparks: the box width, max_mm for all (their heights carry the values, on one scale)."""
    n = v.shape[0]
    if cfg["kind"] == "coxcomb":                 # the longest petal: radius by the square root of the largest part over the map's largest
        rowmax = np.nanmax(np.where(np.isfinite(v), v, 0.0), axis=1) if n else np.zeros(0)
        top = float(rowmax.max()) if n and rowmax.max() > 0 else 1.0
        d = cfg["max_mm"] * np.sqrt(np.clip(rowmax, 0, None) / top)
        return np.where(rowmax > 0, np.maximum(d, cfg["min_mm"] / 2), 0.0)
    if cfg["kind"] not in ROUND_KINDS:
        return np.full(n, cfg["max_mm"])
    tot = np.nansum(np.where(np.isfinite(v), v, 0.0), axis=1)
    tmax = float(tot.max()) if n and tot.max() > 0 else 1.0
    d = cfg["max_mm"] * np.sqrt(np.clip(tot, 0, None) / tmax)
    return np.where(tot > 0, np.maximum(d, cfg["min_mm"]), 0.0)


def scale_of(v: np.ndarray, cfg: dict) -> float:
    """The one value scale every symbol of the layer shares: the largest part (coxcomb, bar), the largest total (stacked) or the largest
    value of any period (spark)."""
    if not v.size:
        return 1.0
    if cfg["kind"] == "stacked":
        m = float(np.nanmax(np.nansum(v, axis=1)))
    else:
        m = float(np.nanmax(np.where(np.isfinite(v), v, -np.inf)))
    return m if m > 0 else 1.0


# ---------------------------------------------------------------------------------------------------------------- shapes (sheet units)
def _wedge(cx, cy, r0, r1, a0, a1) -> str:
    """A ring sector (r0 = 0 for a pie slice) from angle a0 to a1, in degrees clockwise from up."""
    def pt(r, a):
        t = math.radians(a)
        return cx + r * math.sin(t), cy - r * math.cos(t)
    if a1 - a0 >= 359.999:                                   # a whole ring: two halves
        return _wedge(cx, cy, r0, r1, a0, a0 + 180) + _wedge(cx, cy, r0, r1, a0 + 180, a1)
    large = 1 if a1 - a0 > 180 else 0
    x0, y0 = pt(r1, a0)
    x1, y1 = pt(r1, a1)
    d = f"M{_num(x0)} {_num(y0)}A{_num(r1)} {_num(r1)} 0 {large} 1 {_num(x1)} {_num(y1)}"
    if r0 > 0:
        x2, y2 = pt(r0, a1)
        x3, y3 = pt(r0, a0)
        d += f"L{_num(x2)} {_num(y2)}A{_num(r0)} {_num(r0)} 0 {large} 0 {_num(x3)} {_num(y3)}Z"
    else:
        d += f"L{_num(cx)} {_num(cy)}Z"
    return d


def shapes(kind: str, vals, cx: float, cy: float, size: float, scale: float, grow: float = 1.0) -> list[tuple[int, str]]:
    """[(part index, path data)] for one chart centred at (cx, cy) of `size` (diameter, or box width), y down. `scale` is the layer's shared
    value scale (scale_of); `grow` 0..1 draws it part-grown (the video). A spark is one path with index -1."""
    vals = [float(x) if x is not None and math.isfinite(float(x)) else float("nan") for x in vals]
    r = size / 2 * grow
    out: list[tuple[int, str]] = []
    if r <= 0:
        return out
    if kind in ("pie", "donut"):
        tot = sum(x for x in vals if x > 0)
        if tot <= 0:
            return out
        a = 0.0
        for i, x in enumerate(vals):
            if x <= 0:
                continue
            span = 360.0 * x / tot
            out.append((i, _wedge(cx, cy, r * 0.52 if kind == "donut" else 0.0, r, a, a + span)))
            a += span
        return out
    if kind == "coxcomb":                        # `size` is the longest petal's diameter (sizes_mm): the others by the square root
        k = len(vals)
        step = 360.0 / max(1, k)
        top = max([x for x in vals if x > 0] or [1.0])
        for i, x in enumerate(vals):
            if x > 0:
                # 5.23.0 (cold reads, fixkeys 7): petal i is centred on i x step clockwise from 12 o'clock, so the first period points up,
                # as the key says (5.23.0 laid petal 1 from 12 to 3 o'clock: the petals sat in quadrants)
                out.append((i, _wedge(cx, cy, 0.0, size / 2 * grow * math.sqrt(x / top), i * step - step / 2, i * step + step / 2)))
        return out
    w, h = size, size * 0.8
    x0, base = cx - w / 2, cy + h / 2
    if kind == "bar":
        k = len(vals)
        bw = w / max(1, k)
        for i, x in enumerate(vals):
            if x > 0:
                bh = h * grow * x / scale
                out.append((i, f"M{_num(x0 + i * bw + bw * 0.1)} {_num(base)}h{_num(bw * 0.8)}v{_num(-bh)}h{_num(-bw * 0.8)}Z"))
        return out
    if kind == "stacked":
        y = base
        cw = w * 0.45
        for i, x in enumerate(vals):
            if x > 0:
                bh = h * grow * x / scale
                out.append((i, f"M{_num(cx - cw / 2)} {_num(y)}h{_num(cw)}v{_num(-bh)}h{_num(-cw)}Z"))
                y -= bh
        return out
    if kind == "spark":
        pts = [(x0 + w * j / max(1, len(vals) - 1), base - h * (v / scale)) for j, v in enumerate(vals[: max(1, int(round(len(vals) * grow)))]) if math.isfinite(v)]
        if len(pts) >= 2:
            out.append((-1, "M" + "L".join(f"{_num(px)} {_num(py)}" for px, py in pts)))
        return out
    raise ChartError(f"unknown chart kind '{kind}'")


def extent(kind: str, size: float) -> tuple[float, float]:
    """(half width, half height) of a symbol of this size."""
    return (size / 2, size / 2) if kind in ROUND_KINDS else (size / 2, size * 0.4)


# ---------------------------------------------------------------------------------------------------------------- collisions
def place(xs, ys, sizes, kind: str, shift_mm: float, bounds=None, taken=None) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """(x, y, moved, dropped): symbols placed largest first; one that collides with one placed before tries 24 spots on 6 rings around its place up to
    shift_mm away (the nearest free one wins, with a leader back); one that finds none is dropped (the smallest go first, so the dropped are
    the smallest that collide). `bounds` (x0, y0, x1, y1) keeps them on the sheet's frame; `taken` are rectangles already in use."""
    xs, ys, sizes = np.asarray(xs, float), np.asarray(ys, float), np.asarray(sizes, float)
    n = len(xs)
    px, py = xs.copy(), ys.copy()
    moved = np.zeros(n, dtype=bool)
    dropped: list[int] = []
    placed: list[tuple[float, float, float, float]] = list(taken or [])
    gap = 0.3

    def hits(x, y, hw, hh):
        if bounds is not None and not (bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]):
            return True                                      # a symbol moved off the frame is no place for it
        for (a, b, c, d) in placed:
            if x - hw < c + gap and x + hw > a - gap and y - hh < d + gap and y + hh > b - gap:
                return True
        return False
    for i in np.argsort(-sizes, kind="stable"):
        if sizes[i] <= 0:
            continue
        hw, hh = extent(kind, sizes[i])
        if kind in ROUND_KINDS:
            hw = hh = sizes[i] / 2                            # 5.23.0 (fixkeys 6): the whole circle; 0.92 of it let two pies overlap
        spot = None
        if not hits(xs[i], ys[i], hw, hh):
            spot = (xs[i], ys[i])
        else:
            for step in np.linspace(shift_mm / 6, shift_mm, 6):
                for k in range(24):
                    a = 2 * math.pi * k / 24
                    cx, cy = xs[i] + step * math.cos(a), ys[i] + step * math.sin(a)
                    if not hits(cx, cy, hw, hh):
                        spot = (cx, cy)
                        break
                if spot:
                    break
        if spot is None:
            dropped.append(int(i))
            continue
        px[i], py[i] = spot
        moved[i] = spot != (xs[i], ys[i])
        placed.append((spot[0] - hw, spot[1] - hh, spot[0] + hw, spot[1] + hh))
    return px, py, moved, sorted(dropped)


# ---------------------------------------------------------------------------------------------------------------- print
def print_markup(plan, l, src, mx, my, vis, frame_rect, rep: dict, obstacles: list, Rect) -> str:
    """The layer's charts on the sheet (map_render calls it for role charts): the symbols, the leaders of those moved, the drop finding.
    `src` maps each drawn point to its row (map_render's explode_points); `frame_rect` is the map frame on the sheet."""
    tokens = plan.tokens
    cfg = l.chart
    src = np.asarray(src, dtype=int)
    v, sizes = l.chart_values[src], l.chart_sizes[src]
    idx = np.where(vis & (sizes > 0))[0]
    scale = l.chart_scale
    x0, y0, x1, y1 = frame_rect.x0, frame_rect.y0, frame_rect.x1, frame_rect.y1
    # 5.23.0 (cold reads of the golden jobs, fixkeys 6): the key, the north arrow, the scale bar and the locator are placed before the data
    # (map_render keeps their boxes on the plan): a chart under one moves off it with a leader, or is left out with MAP-CART-050
    over = [(r.x0, r.y0, r.x1, r.y1) for r in (getattr(plan, "_overlay_rects", None) or [])]
    px, py, moved, dropped = place(mx[idx], my[idx], sizes[idx], cfg["kind"], cfg["max_shift_mm"], bounds=(x0, y0, x1, y1), taken=over)
    edge = tokens["background"]
    out = [f'<g data-role="charts" stroke="{edge}" stroke-width="0.15" stroke-linejoin="round">']
    lead = leaders(mx[idx], my[idx], px, py, sizes[idx], moved, dropped, cfg["kind"])
    if lead:
        ink = tokens.get("label", "#333")
        out.append(f'<path fill="none" stroke="{ink}" stroke-width="0.2" stroke-linecap="round" d="{"".join(d for d, _ in lead)}"/>')
        out.append(f'<g fill="{ink}" stroke="{edge}" stroke-width="0.1">' + "".join(f'<circle cx="{_num(a)}" cy="{_num(b)}" r="0.45"/>' for _, (a, b) in lead)
                   + "</g>")
    drop = set(dropped)
    for j in np.argsort(-sizes[idx], kind="stable"):
        if j in drop:
            continue
        i = idx[j]
        if cfg["kind"] in ("bar", "stacked", "spark"):
            hw, hh = extent(cfg["kind"], sizes[i])
            out.append(f'<rect x="{_num(px[j] - hw)}" y="{_num(py[j] - hh)}" width="{_num(2 * hw)}" height="{_num(2 * hh)}" fill="{edge}" '
                       f'fill-opacity="0.75" stroke="{tokens.get("frame", "#999")}" stroke-width="0.12"/>')
        for k, d in shapes(cfg["kind"], v[i], px[j], py[j], sizes[i], scale):
            if k < 0:
                out.append(f'<path fill="none" stroke="{l.chart_colors[0]}" stroke-width="0.45" d="{d}"/>')
            else:
                out.append(f'<path fill="{l.chart_colors[k]}" d="{d}"/>')
        hw, hh = extent(cfg["kind"], sizes[i])
        obstacles.append(Rect(px[j] - hw, py[j] - hh, px[j] + hw, py[j] + hh))
    out.append("</g>")
    n_drawn = len(idx) - len(dropped)
    rep.setdefault("drawn", {})[l.id] = n_drawn
    rep.setdefault("charts", {})[l.id] = {"kind": cfg["kind"], "drawn": n_drawn, "moved": int(moved.sum()), "dropped": len(dropped)}
    if dropped and not any(f.get("id") == "MAP-CART-050" and f.get("layer") == l.id for f in plan.findings):
        plan.findings.append(drop_finding(l.id, len(dropped), len(idx)))
    return "".join(out)


def leaders(ox, oy, px, py, sizes, moved, dropped, kind: str) -> list[tuple[str, tuple[float, float]]]:
    """5.23.0 (cold reads, fixkeys 6): a moved chart's leader runs from its true place (marked with a dot) to the chart's edge, and only when
    the place is outside the chart; a chart moved less than its own radius still covers its place and needs none (a short stub between
    two pies read as a stray mark)."""
    out = []
    drop = set(dropped)
    for j in range(len(ox)):
        if not moved[j] or j in drop:
            continue
        hw, hh = extent(kind, sizes[j])
        dx, dy = float(ox[j] - px[j]), float(oy[j] - py[j])
        dist = math.hypot(dx, dy)
        r = hw if kind in ROUND_KINDS else math.hypot(hw, hh)
        if dist <= r + 0.6:
            continue
        ex, ey = px[j] + dx / dist * r, py[j] + dy / dist * r
        out.append((f"M{_num(ox[j])} {_num(oy[j])}L{_num(ex)} {_num(ey)}", (float(ox[j]), float(oy[j]))))
    return out


def drop_finding(lid: str, n_drop: int, n: int) -> dict:
    return {"id": "MAP-CART-050", "severity": "WARN", "layer": lid, "detail": {"dropped": n_drop, "charts": n},
            "message": f"layer '{lid}': {n_drop} of {n} chart symbol(s) collide with larger ones, or with the key, the north arrow, the scale "
                       "bar or the locator, even moved off their place, and are left out (the smallest first); make them smaller "
                       "(chart.size.max_mm), the map larger, or show fewer places"}


# ---------------------------------------------------------------------------------------------------------------- plan
def style(plan, l, lg) -> None:
    """map_plan's styling of a charts layer: the config, the values, the colours, the sizes and the key (the parts as swatches, the size
    note). Findings go to plan.findings; a block that cannot be drawn raises ChartError."""
    cfg = config(l.spec.get("chart"), l.gdf.columns)        # ChartError: map_plan turns it into a PlanError naming the layer
    v, names, fs = values(l.gdf, cfg)
    for f in fs:
        plan.findings.append({**f, "layer": l.id, "message": f"layer '{l.id}': {f['message']}"})
    t = plan.tokens
    cols = part_colors(t, names) if cfg["kind"] != "spark" else [t.get("emphasis") or t["label"]]
    l.chart, l.chart_values, l.chart_names, l.chart_colors = cfg, v, names, cols
    l.chart_sizes, l.chart_scale = sizes_mm(v, cfg), scale_of(v, cfg)
    l.fill = cols[0]
    l.stroke = l.chart_edge = t["background"]
    l.chart_ink = t["label"]
    lgd = l.spec.get("legend") or {}
    total = str(lgd.get("size_title") or "the total")
    note = lgd.get("note") or {"pie": f"Circle area shows {total}", "donut": f"Ring area shows {total}",
                                "coxcomb": "Petals at equal angles, the first at the top; a petal's area shows its value",
                                "bar": "Bars on one height scale", "stacked": f"Column height shows {total}, on one scale",
                                "spark": f"{', '.join(names[:1])} to {names[-1]}, one y scale for every place"}[cfg["kind"]]
    if cfg["kind"] == "spark":
        items = [{"label": f"{names[0]} to {names[-1]}", "stroke": cols[0], "width_mm": 0.45}]
        kind = "lines"
    else:
        items = [{"label": n, "fill": c, "stroke": t.get("frame") or c} for n, c in zip(names, cols, strict=True)]
        kind = "polygons"
    import reader_words as rw
    # 5.23.0 (cold reads, fixkeys 3): the key's parts are titled by what they are ("Band (MHz)", "Hour of day"), not by the layer's name
    # ("Markets" over a list of bands)
    title = lgd.get("title") or rw.family_title(cfg["fields"]) or l.title
    if cfg["kind"] == "coxcomb" and (not lgd.get("note") or str(lgd.get("note")).startswith("Petals at equal angles, the first at the top")):
        # the generic note (the library entry's) names the first period and the turn, so a reader can match petals to periods
        note = f"Petals at equal angles, {names[0]} at the top, then clockwise; a petal's area shows its value"
    l.legend_block = {"layer": l.id, "title": title, "kind": kind, "items": items, "note": note, "own": True}
    if not (l.spec.get("popup") or {}).get("fields"):          # the page's popup is the chart's table: the place, then each part
        name = name_column(l.gdf)
        l.spec["popup"] = {**(l.spec.get("popup") or {}), "fields": ([name] if name else []) + list(cfg["fields"]),
                           "labels": {**{f: n for f, n in zip(cfg["fields"], [cfg["labels"].get(f, rw.label(f)) for f in cfg["fields"]], strict=True)},
                                      **((l.spec.get("popup") or {}).get("labels") or {})}}
    plan.notes.append(f"layer '{l.id}': a {cfg['kind']} chart at each of {len(l.gdf)} place(s), {len(names)} part(s)")


def size_block(l, tokens: dict, lg) -> dict | None:
    """The size half of the key (_size_block); its circles are neutral, since the charts are drawn in several colours, and the key says so."""
    blk = _size_block(l, tokens, lg)
    for it in (blk or {}).get("items") or []:
        it["several"] = True
    return blk


def _size_block(l, tokens: dict, lg) -> dict | None:
    """The size half of the key, for round charts: three nested circles at the total's top, middle and low values, titled with the unit
    (chart.unit, or the one the fields' names share: "Total (MHz)"). 5.23.0 (cold reads, fixkeys 7): a coxcomb has one too, the circles a
    petal reaches at those values (5.23.0 drew none, so no value could be read)."""
    import reader_words as rw
    unit = l.chart.get("unit") or rw.common_unit(l.chart.get("fields"))
    lgd = l.spec.get("legend") or {}
    if l.chart["kind"] == "coxcomb":
        vals = l.chart_values[np.isfinite(l.chart_values) & (l.chart_values > 0)] if l.chart_values.size else np.array([])
        if not len(vals):
            return None
        top, rmax = float(vals.max()), l.chart["max_mm"] / 2
        return lg.proportional_block({"id": l.id, "title": rw.with_unit(str(lgd.get("size_title") or "A petal's value"), unit), "legend": {}},
                                     tokens, list(vals), lambda x: max(0.4, rmax * (x / top) ** 0.5),
                                     lambda x: f"{x:,.0f}" if x >= 10 else f"{x:.2g}", tokens.get("no_data") or tokens["frame"])
    if l.chart["kind"] not in ("pie", "donut"):
        return None
    tot = np.nansum(l.chart_values, axis=1) if l.chart_values.size else np.array([])
    tot = tot[tot > 0]
    if not len(tot):
        return None
    tmax, dmax, dmin = float(tot.max()), l.chart["max_mm"], l.chart["min_mm"]
    blk = lg.proportional_block({"id": l.id, "title": rw.with_unit(str(lgd.get("size_title") or "Total"), unit), "legend": {}}, tokens, list(tot),
                                lambda x: max(dmin / 2, dmax / 2 * (x / tmax) ** 0.5), lambda x: f"{x:,.0f}" if x >= 10 else f"{x:.2g}",
                                tokens.get("no_data") or tokens["frame"])
    return blk


# ---------------------------------------------------------------------------------------------------------------- web
PX_PER_MM = limits.get("page_px_per_mm")


def name_column(gdf) -> str | None:
    """The column that names each place: name, title, label, or one ending in _name (adm1_name, site_name). 5.25.13 (run 20, issue 59-14):
    a COD-AB division's adm1_name was not found, so the charts' popups and captions named no division."""
    cols = [str(c) for c in gdf.columns if c != getattr(gdf.geometry, "name", "geometry")]
    for c in ("name", "NAME", "Name", "site_name", "title", "label"):
        if c in cols:
            return c
    ends = [c for c in cols if c.lower().endswith("_name") and not c.lower().startswith(("adm0", "country"))]
    ends.sort(key=lambda c: (-int(re.search(r"(\d+)", c).group(1)) if re.search(r"(\d+)", c) else 0))
    return ends[0] if ends else None


CAPTION_PX = 11.0


def web_svg(kind: str, vals, size_mm: float, scale: float, colors: list[str], edge: str, caption: str | None = None, ink: str | None = None) -> str:
    """One chart as a standalone SVG in CSS pixels (a Leaflet icon, a MapLibre image). 5.25.13 (run 20, issue 59-14): a bar, stacked or spark
    chart carries its place's name under the plate (the page's divisions were named nowhere, and a label beside the plate collided with it)."""
    s = max(8.0, size_mm * PX_PER_MM)
    hw, hh = extent(kind, s)
    w, h = math.ceil(2 * hw + 2), math.ceil(2 * hh + 2)
    parts = []
    if kind in ("bar", "stacked", "spark"):
        parts.append(f'<rect x="1" y="1" width="{w - 2}" height="{h - 2}" fill="{edge}" fill-opacity="0.8"/>')
    for k, d in shapes(kind, vals, w / 2, h / 2, s, scale):
        parts.append(f'<path fill="none" stroke="{colors[0]}" stroke-width="1.6" d="{d}"/>' if k < 0 else f'<path fill="{colors[k]}" d="{d}"/>')
    import svg_draw as sd
    body = f'<g stroke="{edge}" stroke-width="0.6">' + "".join(parts) + "</g>"
    if caption and ink and kind in ("bar", "stacked", "spark"):
        import html as _h
        import textmeasure as tm
        tw = tm.width_mm(str(caption), CAPTION_PX / PX_PER_MM * 2.835, 600) * PX_PER_MM + 6 if hasattr(tm, "width_mm") else len(str(caption)) * 6.5 + 6
        W = max(w, math.ceil(tw))
        dx = (W - w) / 2
        body = (f'<g transform="translate({sd.num(dx)} 0)">{body}</g>'
                f'<rect x="{sd.num(W / 2 - tw / 2)}" y="{sd.num(h)}" width="{sd.num(tw)}" height="{sd.num(CAPTION_PX + 4)}" fill="{edge}" fill-opacity="0.8"/>'
                f'<text x="{sd.num(W / 2)}" y="{sd.num(h + CAPTION_PX + 0.5)}" text-anchor="middle" font-size="{sd.num(CAPTION_PX)}" font-weight="600" '
                f'font-family="sans-serif" fill="{ink}">{_h.escape(str(caption))}</text>')
        w, h = W, h + CAPTION_PX + 4
    return sd.svg_doc(w, h, body)


def web_icons(l) -> tuple[list[str | None], dict | None]:
    """([an SVG per row, or None], finding): the page's charts, the largest WEB_CAP of them (MAP-WEB-048 above it)."""
    sizes = l.chart_sizes
    order = np.argsort(-sizes, kind="stable")
    keep = set(order[:WEB_CAP].tolist())
    edge = getattr(l, "chart_edge", None) or l.stroke or "white"
    g = getattr(l, "gdf", None)
    nc = name_column(g) if g is not None and l.chart.get("captions", True) else None
    names = [None if nc is None or g[nc].iloc[i] is None else str(g[nc].iloc[i]) for i in range(len(sizes))]
    out = [web_svg(l.chart["kind"], l.chart_values[i], float(sizes[i]), l.chart_scale, l.chart_colors, edge, names[i], getattr(l, "chart_ink", None))
           if (i in keep and sizes[i] > 0) else None for i in range(len(sizes))]
    f = None
    n = int((sizes > 0).sum())
    if n > WEB_CAP:
        f = {"id": "MAP-WEB-048", "severity": "WARN", "layer": l.id, "detail": {"charts": n, "drawn": WEB_CAP},
             "message": f"layer '{l.id}': {n:,} charts are more than the {WEB_CAP} a page draws well; the {WEB_CAP} largest are drawn and the rest "
                        "are in the table (filter the places, or aggregate them first)"}
    return out, f


def popup_rows(l, i: int) -> list[tuple[str, str]]:
    """The chart's table for the popup: each part and its value."""
    return [(n, f"{float(x):,.0f}" if math.isfinite(float(x)) else "") for n, x in zip(l.chart_names, l.chart_values[i], strict=True)]


# ---------------------------------------------------------------------------------------------------------------- video
def video_parts(plan, lid: str, n_rows: int) -> list[dict] | None:
    """For the event video: each row's chart (kind, values, colours, the layer's scale, the size in mm), or None when the layer is no charts
    layer. events_anim draws a pie or a coxcomb grown from nothing over its pop, a bar or spark grown upward."""
    l = next((x for x in plan.layers if x.id == lid), None)
    if l is None or getattr(l, "role", None) != "charts" or getattr(l, "chart", None) is None or len(l.chart_sizes) != n_rows:
        return None
    return [{"kind": l.chart["kind"], "values": [float(x) for x in l.chart_values[i]], "colors": l.chart_colors, "scale": l.chart_scale,
             "size_mm": float(l.chart_sizes[i])} for i in range(n_rows)]


def draw_pil(draw, ch: dict, x: float, y: float, px_per_mm: float, grow: float, alpha: int = 235) -> None:
    """One chart on a PIL ImageDraw at (x, y) pixels, grown by `grow` (0..1)."""
    def rgb(h):
        h = h.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    s = ch["size_mm"] * px_per_mm
    kind, vals, cols = ch["kind"], ch["values"], ch["colors"]
    if kind in ("pie", "donut"):
        tot = sum(v for v in vals if v > 0)
        r = s / 2 * grow
        a = -90.0
        for i, v in enumerate(vals):
            if v > 0 and tot > 0 and r > 0:
                span = 360.0 * v / tot
                draw.pieslice([x - r, y - r, x + r, y + r], a, a + span, fill=(*rgb(cols[i]), alpha))
                a += span
        if kind == "donut" and r > 0:
            ri = r * 0.52
            draw.ellipse([x - ri, y - ri, x + ri, y + ri], fill=(255, 255, 255, alpha))
    elif kind == "coxcomb":
        step = 360.0 / max(1, len(vals))
        top = max([v for v in vals if v > 0] or [1.0])
        for i, v in enumerate(vals):
            if v > 0:
                r = s / 2 * grow * math.sqrt(v / top)
                draw.pieslice([x - r, y - r, x + r, y + r], -90 + i * step - step / 2, -90 + i * step + step / 2, fill=(*rgb(cols[i]), alpha))
    else:
        for k, d in shapes(kind, vals, x, y, s, ch["scale"], grow):
            nums = [float(t) for t in d.replace("M", " ").replace("L", " ").replace("h", " h ").replace("v", " v ").replace("Z", " ").split()
                    if t not in ("h", "v")]
            if k < 0:
                pts = list(zip(nums[0::2], nums[1::2], strict=False))
                if len(pts) >= 2:
                    draw.line(pts, fill=(*rgb(cols[0]), alpha), width=max(1, round(px_per_mm * 0.45)))
            else:
                x0, y0, ww, hh = nums[0], nums[1], nums[2], nums[3]
                draw.rectangle([x0, y0 + hh, x0 + ww, y0], fill=(*rgb(cols[k]), alpha))
