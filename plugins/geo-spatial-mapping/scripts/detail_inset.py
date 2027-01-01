#!/usr/bin/env python3
"""detail_inset: a closer look at one part of the map, in a corner of the same map (2.0.0).

    elements:
      detail: {on: true, layer: sites, where: {site: S07}}          # the feature(s) to look at closer
      detail: {on: true, bbox: [-122.34, 47.59, -122.32, 47.60]}    # or a window in longitude and latitude
      detail: {on: true, subject: true}                             # or what the map is about (the message's layers, their highlight)
              position: lower-left    w_mm: 70    title: "Lumen Field"    pad: 0.25
      detail: {on: true, bbox: [...], layers: [cells, {id: streets, source: ..., role: lines}], opacity: 0.7,
               basemap: {provider: carto-positron}, width: legend}          # 3.4.0: its own layers, strength, ground and width

The locator in the lower right says where the map is; a detail inset says what is at one spot on it, at a scale where it can be read.
a test map's stadium was a twentieth of a frame that also had to show three stations: with a detail inset the frame can keep the stations and
the stadium is still seen. It is the map's own layers, drawn again by the same renderer in a smaller frame (so its type and symbols are the
map's, not a shrunken copy), placed as a figure: labels keep clear of it, and every rebuild draws it again. Its window is outlined on the
map. It carries its own scale bar; the title, legend, north arrow, logo and locator are the map's alone.
"""
from __future__ import annotations

import copy
import html
import re

import geom as gk
import layout as lo
import limits
import schematic
import textmeasure as tm

WIDTH_MM = 70.0
ASPECT = 0.75                      # height to width
PAD = 0.25                         # the room round the features, as a share of their span
MIN_SHARE = 0.03                   # a window narrower than this share of the map's is widened to it (one point has no span)
OFF = ("title", "legend", "inset_map", "north_arrow", "logo")
DROP_KEYS = ("detail", "figures", "section", "callouts", "data_table", "methods_page")
TILE_DROP = ("gm-title", "gm-legend", "gm-inset", "gm-logo", "gm-north", "gm-footer", "gm-page")


class DetailError(ValueError):
    pass


def adds_little(closer: float, spec: dict) -> bool:
    """Whether a detail that shows its place `closer` times as large as the map does is hardly a closer look. The true geography beside a
    schematic is another picture of the same place, not a larger one."""
    return closer < limits.get("detail_enlarges_min") and not schematic.is_schematic(spec)


def window(plan, cfg: dict) -> tuple:
    """The detail's window in the map's display coordinates. Raises DetailError when the place cannot be found."""
    full = tuple(float(v) for v in plan.extent)
    if cfg.get("bbox"):
        w, s, e, n = (float(v) for v in cfg["bbox"])
        tr = gk.transformer("EPSG:4326", plan.crs)
        xs, ys = tr.transform([w, e, w, e], [s, s, n, n])
        box = (min(xs), min(ys), max(xs), max(ys))
        pad = 0.0
    else:
        pad = float(cfg.get("pad", PAD))
        if cfg.get("layer"):
            l = next((x for x in plan.layers if x.id == str(cfg["layer"])), None)
            if l is None:
                raise DetailError(f"elements.detail names layer '{cfg['layer']}', which the map does not have")
            g = l.gdf
            for k, v in (cfg.get("where") or {}).items():
                if k not in g.columns:
                    raise DetailError(f"elements.detail: layer '{l.id}' has no field '{k}'")
                g = g[g[k].astype(str) == str(v)]
            if not len(g):
                raise DetailError(f"elements.detail: nothing in layer '{l.id}' matches {cfg.get('where')}")
            box = gk.box_of(g)
        elif cfg.get("subject"):
            import story_lint
            subj, singled = story_lint.subject(plan)
            if not singled:
                raise DetailError("elements.detail: subject: true needs a map whose message singles something out (a layer it names, or a highlight)")
            box = gk.box_of([g for l, m in subj for g in (l.gdf if m is None else l.gdf[m]).geometry])
        else:
            raise DetailError("elements.detail needs layer (with where), bbox: [w, s, e, n] or subject: true")
    if box is None:
        raise DetailError("elements.detail: what it is to show has no place on this map's projection")
    x0, y0, x1, y1 = box
    least = MIN_SHARE * max(full[2] - full[0], full[3] - full[1])
    if max(x1 - x0, y1 - y0) < least:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        x0, y0, x1, y1 = cx - least / 2, cy - least / 2, cx + least / 2, cy + least / 2
    px, py = (x1 - x0) * pad, (y1 - y0) * pad
    return (x0 - px, y0 - py, x1 + px, y1 + py)


def for_map(plan, cfg: dict, legend_w: float | None = None) -> dict:
    """-> {figure (an elements.figures item the plugin drew), window (display coordinates, as drawn), notes}. 3.4.0: `layers`
    (the ids of the map's layers to draw in it, and layers of its own written inline), `opacity` (the strength of its data layers),
    `basemap` (its own ground, a tile provider for a street inset) and `width: legend` (as wide as the legend, so the two line up)."""
    import atlas
    import map_plan as mp
    import map_render as mr
    import sheet
    edit, w_mm, h_mm = sub_spec(plan, cfg, legend_w)
    sub = mp.prepare(str(plan.spec_path), mode=plan.mode, brand=plan.brand, template=plan.tpl_name, spec_edit=edit, direct_labels=False)
    return _draw(plan, cfg, sub, w_mm, h_mm, mr, atlas, sheet)


def size(cfg: dict, box: tuple, legend_w: float | None = None) -> tuple[float, float]:
    """The inset's width and height (mm) for the window `box` (display coordinates)."""
    if cfg.get("_placed_w_mm"):                              # the room the layout found for it: drawn at that width, so its type and lines are the sheet's own
        w_mm = float(cfg["_placed_w_mm"])
    elif str(cfg.get("width") or "") == "legend" and legend_w:
        w_mm = min(max(float(legend_w), 30.0), 140.0)
    else:
        w_mm = min(max(float(cfg.get("w_mm") or WIDTH_MM), 40.0), 140.0)
    # an asked box gives the inset its shape, so the inset shows that box and no more; what is found on the map takes the usual one
    shape = min(max((box[3] - box[1]) / max(box[2] - box[0], 1e-9), 0.4), 1.6) if cfg.get("bbox") else ASPECT
    return w_mm, round(w_mm * float(cfg.get("aspect") or shape), 2)


def narrower(cfg: dict, drawn: float) -> str:
    """What to say of an inset drawn narrower than the width asked for, '' where it has that width."""
    asked = float(cfg.get("w_mm") or 0)
    return f" ({asked:.0f} mm was asked for, and the sheet has no free place that wide)" if asked > float(drawn) + 1.0 else ""


def marks_here(marks, wgs: list) -> dict:
    """The map's own marks that lie in the inset's window, ringed there too: a start ringed on the map stood unmarked in the closer look at it."""
    if not isinstance(marks, dict) or not marks.get("items"):
        return {"marks": marks} if isinstance(marks, dict) else {}

    def inside(it: dict) -> bool:
        at = [p for p in (it.get(k) for k in ("at", "to", "from")) if isinstance(p, (list, tuple)) and len(p) == 2]
        return bool(at) and all(wgs[0] <= float(x) <= wgs[2] and wgs[1] <= float(y) <= wgs[3] for x, y in at) or (not at and bool(it.get("layer") or it.get("to")))
    items = [it for it in marks["items"] if isinstance(it, dict) and inside(it)]
    return {"marks": {**marks, "items": items} if items else {"on": False}}


def sub_spec(plan, cfg: dict, legend_w: float | None = None):
    """(the edit that makes the detail's own MapSpec from the map's, its width in mm, its height in mm). 5.20.0: split from for_map, so
    basemap_render prepares the inset's tile ground for the same window and width the inset is drawn at."""
    box = window(plan, cfg)
    w_mm, h_mm = size(cfg, box, legend_w)
    tr = gk.transformer(plan.crs, "EPSG:4326")
    lon, lat = tr.transform([box[0], box[2], box[0], box[2]], [box[1], box[1], box[3], box[3]])
    wgs = [min(lon), min(lat), max(lon), max(lat)]
    base = copy.deepcopy(plan.spec)

    def edit(sp: dict) -> None:
        sp.clear()
        sp.update(copy.deepcopy(base))                      # the map as it is being drawn (a story beat's edits included), not the file's
        sp["id"] = f"{base.get('id') or 'map'}-detail"
        sp["extent"] = {"mode": "bbox", "bbox": wgs, "display_bbox": [float(v) for v in box], "padding_pct": 0, "fit": "fixed"}     # the box as it lies on this map's sheet: read back from degrees it grew again
        sp["crs"] = {**(sp.get("crs") or {}), "display": plan.crs}
        els = sp.setdefault("elements", {})
        for k in DROP_KEYS:
            els.pop(k, None)
        els.update(marks_here((base.get("elements") or {}).get("marks"), wgs))
        # 5.29.0 (first pass 55-58, 23-22): in the corner of the inset with the least data under it, unless the map says where
        els["scale_bar"] = {"position": "auto", "clear": True, **(els.get("scale_bar") or {}), "on": True}
        sp.pop("story", None)
        ttl = str(cfg.get("title") or "").strip()
        if ttl:                                             # ...and the names keep off the inset's title
            lpt = float((plan.tpl.get("fonts") or {}).get("label") or 7.0)
            lines, pt, _cut = title_lines(ttl, w_mm - 4.0, lpt)
            kc = els.setdefault("keep_clear", {})
            kc["elements"] = True
            kc["rects_mm"] = list(kc.get("rects_mm") or []) + [[0.0, 0.0, 3.0 + max(tm.width_mm(x, pt, weight=600) for x in lines), 2.4 + len(lines) * pt * 0.3528 * 1.2]]
        if cfg.get("layers"):
            ids = [x for x in cfg["layers"] if isinstance(x, str)]
            own = [copy.deepcopy(x) for x in cfg["layers"] if isinstance(x, dict) and x.get("id")]
            known = {ly.get("id") for ly in sp.get("layers") or []}
            missing = [i for i in ids if i not in known]
            if missing:
                raise DetailError(f"elements.detail.layers names {', '.join(missing)}, which the map does not have")
            sp["layers"] = [ly for ly in sp.get("layers") or [] if ly.get("id") in ids] + own
            kept = {ly.get("id") for ly in sp["layers"]}
            # 5.19.1 (run day 2, item 4): the map's labels of layers the inset leaves out made the inset's MapSpec invalid (MAP-SPEC-003),
            # and the inset was dropped with a warning; they are left out with their layers
            if isinstance(sp.get("labels"), list):
                sp["labels"] = [x for x in sp["labels"] if not isinstance(x, dict) or x.get("layer") in kept]
            if any(isinstance(x, dict) and x.get("role") == "hillshade" for x in own):
                sp.pop("terrain", None)                     # 5.19.1: an inset with relief of its own does not draw the map's relief under it too
        if cfg.get("opacity") is not None:
            for ly in sp.get("layers") or []:
                if ly.get("role") not in ("context", "labels"):
                    ly["symbol"] = {**(ly.get("symbol") or {}), "opacity": float(cfg["opacity"])}
        if isinstance(cfg.get("basemap"), dict):
            sp["basemap"] = copy.deepcopy(cfg["basemap"])
    return edit, w_mm, h_mm


def tile_window(spec_path, *, legend_w: float | None = None) -> dict:
    """5.20.0: the window and width a tile basemap inside `elements.detail` is fetched for, as basemap_render.spec_extent gives a
    map's: {merc, wgs84, width_mm, map_id, display_crs, spec (the detail's MapSpec, its basemap the detail's)}. The map is planned as the build
    plans it, then the detail's own MapSpec, so the composite covers what the inset draws, at the width it prints at (its zoom is chosen for
    that width, not the map's). Raises DetailError when the map has no detail with a tile basemap."""
    import map_plan as mp
    import gmap_common as gc
    from pathlib import Path
    spec0 = gc.load_mapspec(Path(spec_path))
    cfg = ((spec0.get("elements") or {}).get("detail") or {})
    bm = cfg.get("basemap") if isinstance(cfg, dict) else None
    if not isinstance(bm, dict) or str(bm.get("provider") or "none") in ("none", "bundled"):
        raise DetailError("the MapSpec has no elements.detail with a tile basemap (elements.detail.basemap: {provider: ...})")
    plan = mp.prepare(str(spec_path))
    edit, w_mm, h_mm = sub_spec(plan, cfg, legend_w)
    spec_d: dict = {}

    def edit_bundled(sp: dict) -> None:
        edit(sp)
        spec_d.update(copy.deepcopy(sp))
        sp["basemap"] = {"provider": "bundled"}             # planned on the bundled ground: the tiles are what is being prepared
    sub = mp.prepare(str(spec_path), spec_edit=edit_bundled, direct_labels=False)
    wins = [mp.plan_visible_pad(sub)]
    try:                                                    # and the window at the inset's own shape, as it is drawn
        wins.append(tuple(float(v) for v in lo.Frame.fit(lo.Rect(0.0, 0.0, w_mm, h_mm), sub.extent, 0.0).visible))
    except Exception:  # noqa: BLE001 - the planned window alone
        pass
    win = (min(w[0] for w in wins), min(w[1] for w in wins), max(w[2] for w in wins), max(w[3] for w in wins))
    if sub.crs != "EPSG:3857":
        win = mp.box_to_crs(win, sub.crs, "EPSG:3857")
        if win is None:
            raise DetailError(f"the detail's window in {sub.crs} has no Web Mercator image")
    t = gk.transformer("EPSG:3857", "EPSG:4326")
    lo_, la_ = t.transform([win[0], win[2]], [win[1], win[3]])
    pw = bm.get("print_width_mm")
    width = max(10.0, min(float(pw), w_mm)) if pw else w_mm
    return {"merc": tuple(win), "wgs84": (min(lo_), min(la_), max(lo_), max(la_)), "width_mm": width, "map_id": spec_d.get("id") or sub.spec["id"],
            "display_crs": sub.crs if sub.crs != "EPSG:3857" else "EPSG:3857", "spec": spec_d, "h_mm": h_mm}


def _draw(plan, cfg: dict, sub, w_mm: float, h_mm: float, mr, atlas, sheet) -> dict:
    sub.tpl = sheet.bare_template(plan.tpl, w_mm, h_mm)
    local = lo.Rect(0.0, 0.0, w_mm, h_mm)
    frame = lo.Frame.fit(local, sub.extent, 0.0)
    r = mr.render(sub, frame=frame, elements_off=OFF)
    saved = atlas.SHEET_DROP
    try:
        atlas.SHEET_DROP = TILE_DROP
        inner = atlas._tile_svg(r.svg, [0.0, 0.0, w_mm, h_mm], "gmdet-")
    finally:
        atlas.SHEET_DROP = saved
    t = plan.tokens
    inner += (f'<rect x="0.15" y="0.15" width="{w_mm - 0.3:.2f}" height="{h_mm - 0.3:.2f}" fill="none" stroke="{t["label"]}" stroke-width="0.3"/>')
    title = str(cfg.get("title") or "Detail")
    findings: list[dict] = []
    if cfg.get("title"):                                    # its name, in the upper left of the inset, as the map's title is in the map's
        import svg_draw as sd
        lpt = float((plan.tpl.get("fonts") or {}).get("label") or 7.0)
        lines, size, cut = title_lines(title, w_mm - 4.0, lpt)
        y = 1.6 + size * 0.3528
        # on a plate of its own, as a heading: over the ground it read as the name of the place it happened to stand on, while the town itself had none
        wide = 3.6 + max(tm.width_mm(x, size, weight=600) for x in lines)
        inner += (f'<rect class="gm-detail-title" x="0.3" y="0.3" width="{min(wide, w_mm - 0.6):.2f}" height="{1.9 + len(lines) * size * 0.3528 * 1.2:.2f}" '
                  f'fill="{t["legend_bg"]}" stroke="{t["legend_frame"]}" stroke-width="0.15"/>')
        for ln in lines:                                    # 5.5.0: wrapped or set smaller to fit; never clipped at the inset's edge
            inner += sd.text(2.0, y, ln, size, t["label"], weight=600, halo=t["label_halo"], halo_w=max(0.3, size * 0.3528 * 0.22))
            y += size * 0.3528 * 1.2
        if cut:
            findings.append({"id": "MAP-SPEC-005", "severity": "WARN", "detail": title,
                             "message": f"the detail inset's title does not fit in {w_mm:g} mm even on two lines at {size:g} pt; it was shortened. Give a shorter title or a wider inset (w_mm)"})
    own_ids = {x.get("id") for x in cfg.get("layers") or [] if isinstance(x, dict)}
    # 5.5.0: the detail's own layers and its own ground are credited like the map's (source line, provenance, terms); a NAIP picture
    # drawn only in the inset appeared nowhere
    credit_layers = [l for l in sub.layers + list(getattr(sub, "helpers", None) or []) if l.id in own_ids]
    credit_basemap = [b for b in sub.basemap if b.get("entry") or b.get("record")] if isinstance(cfg.get("basemap"), dict) else []
    # 5.19.1 (run day 2, item 4): the inset's own hillshade (IGN RGE ALTI under its Licence Ouverte) is a relief item, not a layer, and its
    # credit was missing from the source line
    credit_basemap += [b for b in sub.basemap if b.get("kind") == "hillshade" and b.get("layer_id") in own_ids and b not in credit_basemap]
    fig = {"_svg": inner, "_box": [0.0, 0.0, w_mm, h_mm], "title": title, "position": str(cfg.get("position") or "lower-left"), "w_mm": w_mm, "h_mm": h_mm}
    vis = frame.visible
    den = (r.report.get("scale") or {}).get("ratio")
    drawn = {html.unescape(x).strip() for x in re.findall(r">([^<>]+)</t(?:ext|span)>", r.svg)}
    return {"figure": fig, "window": tuple(float(v) for v in vis), "names": drawn, "findings": findings, "credit_layers": credit_layers, "credit_basemap": credit_basemap,
            "notes": [f"detail inset '{title}': {w_mm:g} x {h_mm:g} mm" + (f" at {den}" if den else "") + ", its window outlined on the map"] + tile_notes(cfg, sub)}


def tile_notes(cfg: dict, sub) -> list[str]:
    """5.20.0: a detail whose own basemap names a tile provider and drew the bundled ground says how its tiles are prepared."""
    bm = cfg.get("basemap") if isinstance(cfg.get("basemap"), dict) else {}
    prov = str(bm.get("provider") or "none")
    if prov in ("none", "bundled", "pmtiles", "protomaps") or any(b.get("kind") == "tiles" for b in sub.basemap):
        return []
    return [f"detail inset: its '{prov}' tiles are not prepared for its window; basemap_render.py render --spec <map>.yaml --inset detail "
            "fetches them for the inset's window at the width it prints at (basemap_tiles with inset: detail on the computer); the bundled ground is drawn"]


def title_lines(title: str, room_mm: float, pt: float) -> tuple[list[str], float, bool]:
    """5.5.0: the inset title in its room: as set, then up to 15% smaller, then on two lines, then shortened (said). -> (lines, pt, shortened)."""
    for size in (pt, round(pt * 0.92, 2), round(pt * 0.85, 2)):
        if tm.width_mm(title, size, weight=600) <= room_mm:
            return [title], size, False
    size = round(pt * 0.92, 2)
    lines = tm.wrap(title, room_mm, size, weight=600)
    if len(lines) <= 2 and all(tm.width_mm(x, size, weight=600) <= room_mm for x in lines):
        return lines, size, False
    first = lines[0]
    rest = " ".join(lines[1:])
    while rest and tm.width_mm(rest + "…", size, weight=600) > room_mm:
        rest = rest[:-1]
    return [first, rest.rstrip() + "…"], size, True


LAST_NAME_RECT: dict = {"rect": None, "lines": []}       # where the last window name was put and the outline's four lines, for the labels drawn after it


def window_outline(frame, win: tuple, t: dict, title: str | None = None, label_pt: float = 7.0, avoid: list | None = None) -> str:
    """The detail's window on the map: a thin frame in the label ink over a halo of the ground. 5.11.0 (J13): it carries the
    inset's name, just above its upper left corner (below it when the window touches the top of the map), so the two are read as one."""
    import numpy as np
    xs, ys = frame.to_mm(np.array([win[0], win[2]]), np.array([win[3], win[1]]))
    x0, x1 = sorted((float(xs[0]), float(xs[1])))
    y0, y1 = sorted((float(ys[0]), float(ys[1])))
    r = frame.rect
    x0, x1, y0, y1 = max(x0, r.x0), min(x1, r.x1), max(y0, r.y0), min(y1, r.y1)
    if x1 - x0 < 0.6 or y1 - y0 < 0.6:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        x0, x1, y0, y1 = cx - 0.6, cx + 0.6, cy - 0.6, cy + 0.6
    box = f'x="{x0:.2f}" y="{y0:.2f}" width="{x1 - x0:.2f}" height="{y1 - y0:.2f}"'
    name = ""
    LAST_NAME_RECT.update(rect=None, lines=[lo.Rect(x0, y0, x1, y0), lo.Rect(x0, y1, x1, y1), lo.Rect(x0, y0, x0, y1), lo.Rect(x1, y0, x1, y1)])
    if title and str(title).strip() and str(title).strip() != "Detail":
        import layout as lo_
        import svg_draw as sd
        size = max(5.0, label_pt * 0.85)
        txt = str(title).strip()
        tw = tm.width_mm(txt, size, weight=600)
        asc = size * 0.3528
        # above the window, then below it, each from its left and its right edge: the first place inside the map and clear of `avoid`
        # (the callout boxes)
        spots = [(x0, y0 - 0.9), (x1 - tw, y0 - 0.9), (x0, y1 + asc + 0.9), (x1 - tw, y1 + asc + 0.9)]
        pick = None
        for tx, ty in spots:
            rr = lo_.Rect(tx - 0.4, ty - asc - 0.4, tx + tw + 0.4, ty + 0.6)
            if rr.x0 >= r.x0 and rr.x1 <= r.x1 and rr.y0 >= r.y0 and rr.y1 <= r.y1 and not any(rr.hits(q) for q in (avoid or [])):
                pick = (tx, ty)
                LAST_NAME_RECT["rect"] = rr
                break
        if pick is None:                                    # no clear place: the name is left off, and the inset carries it
            return (f'<g class="gm-detail-window"><rect {box} fill="none" stroke="{t["label_halo"]}" stroke-width="1.0" stroke-opacity="0.85"/>'
                    f'<rect {box} fill="none" stroke="{t["label"]}" stroke-width="0.35"/></g>')
        name = sd.text(pick[0], pick[1], txt, size, t["label"], weight=600, halo=t["label_halo"], halo_w=max(0.3, size * 0.3528 * 0.22),
                       extra=' data-role="detail-window-name"')
    return (f'<g class="gm-detail-window"><rect {box} fill="none" stroke="{t["label_halo"]}" stroke-width="1.0" stroke-opacity="0.85"/>'
            f'<rect {box} fill="none" stroke="{t["label"]}" stroke-width="0.35"/>{name}</g>')
