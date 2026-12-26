#!/usr/bin/env python3
"""story_lint: does the display carry the map's message by itself? (1.22.0)

A map should tell its story through what stands out, where the frame sits and what is labelled, before a reader has decoded the legend or
read a callout. The builder has known what a map is about since 1.13.0 (the `message` picks the primary layers). These checks measure
whether the drawing agrees with that, on every build, from the plan and the layout report (nothing is rendered again):

    MAP-STORY-001  the subject spans less than a quarter of the frame
    MAP-STORY-002  the subject carries less of the data's visual weight than a layer that only supports it
    MAP-STORY-003  the legend takes more of the map than a key should (width or area)
    MAP-STORY-004  two keys of one categorical legend look alike as drawn
    MAP-STORY-005  the map is explained in words (callouts) more than it is shown
    MAP-STORY-006  the message singles out part of a layer that the drawing does not single out (with the highlight: line that would)
    MAP-STORY-007  a layer was named on the map in place of its key (legend.direct) and a name found no room
    MAP-STORY-008  (2.3.0) the highlighted features are drawn in colours so close to the land that they barely show at full strength
    MAP-STORY-027  a layer is drawn as data, but the message, title and subtitle never name it
    MAP-STORY-029  (5.5.0) the title states as fact what a modelled layer shows

None blocks, and none moves a map element: each says what to change in the MapSpec. They are called out in chat beside the MAP-TEXT
findings (`summary_lines`). The measures themselves go into the build result (`story.measures`) with the mute preview, a second picture
with the title, the legend's words and the callouts taken off, for the one test no script can make: what does the map say with no words?
"""
from __future__ import annotations

import re
import unicodedata

import colorlib as cl
import limits
import geom as gk

SUBJECT_SPAN_MIN = 0.25          # 001: the subject's longer span as a share of the frame
POINT_SPAN = 0.02                # 001: under this the subject is a point on the sheet, not an area that could fill it
SUBJECT_WEIGHT_MIN = 0.40        # 002: the subject's share of the data's ink, when a supporting layer outweighs it
LEGEND_WIDTH_MAX = limits.get("legend_width_share_max")      # 003: the legend's width as a share of the map's
LEGEND_AREA_MAX = 0.12           # 003: its area as a share of the map's
KEY_DELTA_E = limits.get("key_delta_e_min")   # 004: two categorical keys closer than this, as drawn over the land, read as one (5.24.0: data/limits.yaml)
CALLOUTS_MAX = 2                 # 005
CALLOUT_WORDS_MAX = 30           # 005
SKIP_ROLES = ("context", "contour", "hillshade", "raster")


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def data_layers(plan) -> list:
    return [l for l in plan.layers if l.role not in SKIP_ROLES and l.kind != "raster" and getattr(l, "context_kind", None) is None
            and (l.spec or {}).get("draw", True) is not False and len(l.gdf)]


def subject(plan) -> tuple[list, bool]:
    """([(layer, mask or None)], singled_out): what the map is about. The layers the message names or that are marked primary, each cut to
    its highlighted features; with nothing singled out, every data layer (and singled_out False)."""
    import map_emphasis
    import numpy as np
    layers = data_layers(plan)
    picked = map_emphasis.subject_layers(plan.spec, layers)
    out = []
    for l in (picked or layers):
        m = getattr(l, "highlight", None)
        m = np.asarray(m, dtype=bool) if m is not None and len(m) == len(l.gdf) else None
        out.append((l, m if m is not None and m.any() and not m.all() else None))
    singled = bool(picked) or any(m is not None for _, m in out)
    if not picked and singled:                             # no layer named, but a highlight says which features: those are the subject
        out = [(l, m) for l, m in out if m is not None]
    return out, singled


def frame_share(plan, report: dict, subj: list) -> dict | None:
    """How much of the frame the subject spans: {w, h, span, area} as shares of the visible window."""
    import numpy as np
    win = (report.get("map_window") or {}).get("extent")
    if not win or not subj:
        return None
    x0, y0, x1, y1 = (float(v) for v in win)
    bs = []
    for l, m in subj:
        g = l.gdf if m is None else l.gdf[m]
        b = gk.box_of(g)
        if b:
            bs.append(b)
    if not bs or x1 <= x0 or y1 <= y0:
        return None
    a = np.array(bs)
    bx0, by0, bx1, by1 = max(float(a[:, 0].min()), x0), max(float(a[:, 1].min()), y0), min(float(a[:, 2].max()), x1), min(float(a[:, 3].max()), y1)
    w, h = max(bx1 - bx0, 0.0) / (x1 - x0), max(by1 - by0, 0.0) / (y1 - y0)
    return {"w": round(w, 3), "h": round(h, 3), "span": round(max(w, h), 3), "area": round(w * h, 3)}


def weights(plan, subj: list) -> dict | None:
    """Each data layer's ink in the frame (look_lint.weight: area on the sheet times contrast with the land times opacity), the subject's
    share of it, and the heaviest layer that is not the subject. A highlighted layer counts its highlighted part at full strength and the
    rest at the strength it is drawn. None when a layer cannot be weighed, or a data raster fills the frame."""
    import look_lint
    import numpy as np
    if any(l.kind == "raster" and l.role == "raster" for l in plan.layers):
        return None
    k = look_lint._mm_per_unit(plan)
    layers = data_layers(plan)
    if k <= 0 or not layers:
        return None
    subj_ids = {l.id: m for l, m in subj}
    # 5.25.11 (golden isolines): a fill drawn under a subject layer from the same surface (`fill_under`, an isoline map's bands) is read
    # with its lines, so it weighs with the subject. Once a classed fill was weighed as more than its outlines (52-22), the bands were said
    # to draw the eye from the lines they fill between
    for l in layers:
        if (getattr(l, "spec", None) or {}).get("fill_under") in subj_ids and l.id not in subj_ids:
            subj_ids[l.id] = None
    per, fig = {}, 0.0
    try:
        for l in layers:
            w = float(look_lint.weight(l, plan, k))
            m = getattr(l, "highlight", None)
            if m is not None and len(m) == len(l.gdf) and np.asarray(m, dtype=bool).any():
                mm = np.asarray(m, dtype=bool)
                size = l.gdf.geometry.area.to_numpy() if l.kind == "polygon" else (l.gdf.geometry.length.to_numpy() if l.kind == "line" else np.ones(len(l.gdf)))
                tot = float(np.nansum(size)) or 1.0
                frac = float(np.nansum(size[mm])) / tot
                rest = getattr(l, "highlight_rest", None) or {"dim": True, "opacity": 0.3}
                rest_k = float(rest.get("opacity", 0.3)) * (0.6 if rest.get("dim") else 1.0)
                hl_w, rest_w = w * frac, w * (1 - frac) * rest_k
                per[l.id] = hl_w + rest_w
                if l.id in subj_ids:
                    fig += hl_w if subj_ids[l.id] is not None else hl_w + rest_w
            else:
                per[l.id] = w
                if l.id in subj_ids:
                    fig += w
    except Exception:  # noqa: BLE001 - a layer the weighing cannot read: no measure rather than a wrong one
        return None
    total = sum(per.values())
    if total <= 0:
        return None
    others = {i: w for i, w in per.items() if i not in subj_ids}
    top = max(others, key=others.get) if others else None
    return {"subject_share": round(fig / total, 3), "layers": {i: round(w / total, 3) for i, w in per.items()},
            "heaviest_other": top, "heaviest_other_share": round(others[top] / total, 3) if top else None}


def legend_share(report: dict) -> dict | None:
    lg = ((report.get("overlays") or {}).get("legend") or {}).get("rect_mm")
    mr = (report.get("map_window") or {}).get("rect_mm")
    if not lg or not mr:
        return None
    # what of it lies on the map: a key in the band beside a sheet's panels takes nothing of them (5.29.0, first pass 68-20)
    lw, lh = min(float(lg[2]), float(mr[2])) - max(float(lg[0]), float(mr[0])), min(float(lg[3]), float(mr[3])) - max(float(lg[1]), float(mr[1]))
    mw, mh = float(mr[2]) - float(mr[0]), float(mr[3]) - float(mr[1])
    if min(lw, lh, mw, mh) <= 0:
        return None
    return {"width": round(lw / mw, 3), "height": round(lh / mh, 3), "area": round(lw * lh / (mw * mh), 3)}


def lookalike_keys(plan) -> list[dict]:
    """Pairs of categories in one layer's key that the reader cannot tell apart as drawn: the class colour mixed with the land at the
    strength the layer is drawn (a supporting layer at 55 percent loses most of the distance between two light colours)."""
    out = []
    land = plan.tokens.get("land")
    for l in data_layers(plan):
        cls = l.cls
        if cls is None or getattr(cls, "kind", None) != "categorical" or not l.legend_block or len(l.colors or []) < 2:
            continue
        if isinstance(l.legend_block, dict) and len(l.legend_block.get("items") or []) < 2:
            continue                                      # 2.0.0: keyed as one entry (legend.single): there are no keys to tell apart
        op = float(getattr(l, "group_opacity", 1.0) or 1.0) * (float(l.fill_opacity or 1.0) if l.kind == "polygon" else 1.0)
        try:
            drawn = [cl.mix(land, c, min(max(op, 0.0), 1.0)) if op < 1 else c for c in l.colors]
            pairs = []
            for i in range(len(drawn)):
                for j in range(i + 1, len(drawn)):
                    d = cl.delta_e(drawn[i], drawn[j])
                    if d < KEY_DELTA_E:
                        pairs.append((cls.labels[i], cls.labels[j], round(d, 1)))
        except Exception:  # noqa: BLE001 - a colour that is not a hex value (a pattern, a token left unresolved): not judged
            continue
        if pairs:
            out.append({"layer": l.id, "pairs": pairs, "opacity": round(op, 2)})
    return out


FAINT_DELTA_E = limits.get("highlight_delta_e_min")   # 2.3.0: highlighted features whose colours are all this close to the land barely show at full strength (5.24.0: data/limits.yaml)


def faint_highlights(plan) -> list[dict]:
    """2.3.0: a highlight on the light end of a sequential layer (the lowest values, the fewest) keeps those features at full strength, and
    full strength is still the palest colour of the ramp: they barely stand off the land while the dimmed rest is darker. -> one entry per
    layer whose highlighted colours are all within FAINT_DELTA_E of the land."""
    out = []
    land = plan.tokens.get("land")
    for l in data_layers(plan):
        m = getattr(l, "highlight", None)
        cls = l.cls
        if m is None or cls is None or not l.colors or len(getattr(cls, "assigned", [])) != len(m):
            continue
        import numpy as np
        asg = np.asarray(cls.assigned)[np.asarray(m, dtype=bool)]
        idx = sorted({int(i) for i in asg if 0 <= int(i) < len(l.colors)})
        if not idx:
            continue
        try:
            des = [cl.delta_e(l.colors[i], land) for i in idx]
        except Exception:  # noqa: BLE001 - a pattern or an unresolved token: not judged
            continue
        if max(des) < FAINT_DELTA_E:
            where = None
            hl = (l.spec or {}).get("highlight")
            if isinstance(hl, dict) and hl.get("in") and hl.get("column"):
                where = {str(hl["column"]): hl["in"][0]}
            out.append({"layer": l.id, "delta_e": round(max(des), 1), "classes": [cls.labels[i] for i in idx if i < len(cls.labels)],
                        "suggest": {"type": "ring", "layer": l.id, **({"where": where} if where else {})}})
    return out


def words_on_map(plan) -> dict:
    els = plan.spec.get("elements") or {}
    co = els.get("callouts") or {}
    items = [i for i in (co.get("items") or []) if isinstance(i, dict)] if co.get("on") else []
    words = sum(len(re.findall(r"\w+", f"{i.get('figure') or ''} {i.get('text') or ''}")) for i in items)
    notes = sum(len(re.findall(r"\w+", str((l.legend_block or {}).get("note") or ""))) for l in plan.layers if l.legend_block)
    keys = sum(len((l.legend_block or {}).get("items") or []) for l in plan.layers if l.legend_block)
    return {"callouts": len(items), "callout_words": words, "legend_note_words": notes, "legend_keys": keys}


def suggestions(plan, subj: list) -> list[dict]:
    """The highlight: blocks the message asks for and the spec does not have (map_emphasis.suggest_highlight), one per layer."""
    import map_emphasis
    out = []
    msg = plan.spec.get("message")
    for l, _m in subj:
        if (l.spec or {}).get("highlight") is not None:
            continue
        try:
            s = map_emphasis.suggest_highlight(msg, l, plan.spec.get("region"))
        except Exception:  # noqa: BLE001 - a column the reader cannot search: no suggestion
            s = None
        if s and named_elsewhere(plan, l, (s.get("highlight") or {}).get("in")):
            continue                                     # 3.7.0 (B7): "69 St" in the message is a stop's label, not a value of this layer
        if s and names_the_place(plan, (s.get("highlight") or {}).get("in")):
            continue                                     # 4.2.0: "the Phoenix metro" is where the map is, not the sites whose city is Phoenix
        if s:
            out.append({"layer": l.id, **s})
    return out


def names_the_place(plan, vals) -> bool:
    """4.2.0: True when every value the message named is a word of the map's own place name (region.name, a place extent, the
    title), so the message says where the map is and does not single out the features that carry that word in a column."""
    if not vals:
        return False
    spec = plan.spec or {}
    reg = spec.get("region")
    ext = spec.get("extent") or {}
    names = [reg.get("name") if isinstance(reg, dict) else reg, ext.get("place") if isinstance(ext, dict) else None]
    words: set[str] = set()
    for n in names:
        if isinstance(n, str):
            words.add(n.strip().lower())
            words |= {w for w in re.findall(r"[^\W\d_]{3,}", n.lower())}
    return bool(words) and all(str(v).strip().lower() in words for v in vals)


def named_elsewhere(plan, l, vals) -> bool:
    """3.7.0 (B7): True when every value the message named is the label text of another labelled layer (the stops' names),
    so the message speaks of that layer's features, not of this layer's values."""
    if not vals:
        return False
    texts: set[str] = set()
    for lb in plan.spec.get("labels") or []:
        if lb.get("layer") == l.id or not lb.get("field"):
            continue
        other = next((x for x in plan.layers if x.id == lb.get("layer")), None)
        if other is not None and lb["field"] in other.gdf.columns:
            texts |= {str(v).strip().lower() for v in other.gdf[lb["field"]].dropna().tolist()}
    return bool(texts) and all(str(v).strip().lower() in texts for v in vals)


def _yaml(d: dict) -> str:
    def v(x):
        if isinstance(x, dict):
            return _yaml(x)
        if isinstance(x, list):
            return "[" + ", ".join(v(i) for i in x) + "]"
        if isinstance(x, float):
            return f"{x:g}"
        return str(x)
    return "{" + ", ".join(f"{k}: {v(x)}" for k, x in d.items()) + "}"


def point_subject(subj) -> bool:
    """5.15.0 (R6): True when what the message names is only label anchors: point layers drawn with `symbol: {shape: none}`, whose features
    are names placed on something another layer draws (the trench named on the sea floor raster). They have no span of their own to judge;
    a site drawn as a symbol is still judged."""
    if not subj:
        return False
    for l, _m in subj:
        sym = (getattr(l, "spec", None) or {}).get("symbol") or getattr(l, "symbol", None) or {}
        if getattr(l, "kind", None) != "point" or str(sym.get("shape", "")).lower() != "none":
            return False
    return True


def lint(plan, report: dict) -> tuple[list[dict], dict]:
    """(findings, measures) for one built map."""
    fs: list[dict] = []
    subj, singled = subject(plan)
    names = ", ".join(f"'{l.id}'" for l, _ in subj[:4])
    measures: dict = {"message": plan.spec.get("message"), "subject": [l.id for l, _ in subj], "singled_out": singled}
    mode = (plan.spec.get("extent") or {}).get("mode", "fit_layers")
    share = frame_share(plan, report, subj)
    measures["frame"] = share
    # a subject with no size of its own (one site) cannot span a frame: once the frame is fitted to it (fit_message gives it a window with
    # its surroundings), the framing has done what it can
    framed_point = mode == "fit_message" and share is not None and share["span"] < POINT_SPAN
    # 5.15.0 (R6): a subject made only of label anchors (symbol shape none) has no extent of its own to span
    framed_point = framed_point or point_subject(subj)
    # ...and the deepest point is seen on the sea floor it was found in: a picture of values that fills the frame is its place
    if share is not None and share["span"] < POINT_SPAN and all(l.kind == "point" for l, _m in subj):
        framed_point = framed_point or any(l.kind == "raster" and l.role == "raster" and getattr(l, "emphasis", "primary") == "primary" for l in plan.layers)
    # ...and a map of a place the person named (region: the world) keeps that place: one earthquake of a hundred is seen among the others
    if share is not None and share["span"] < POINT_SPAN and plan.spec.get("region"):
        framed_point = framed_point or all(l.kind == "point" and m is not None for l, m in subj)
    closer = bool(report.get("detail"))                   # 2.0.0: a detail inset draws part of the map closer, so a small subject is still seen
    measures["detail_inset"] = closer
    if share and singled and share["span"] < SUBJECT_SPAN_MIN and not framed_point and not closer:
        fix = ("extent: {mode: fit_message} frames what the message names and keeps the rest as surroundings" if mode != "fit_message"
               else "give the extent a smaller padding_pct, or a bbox round the subject")
        fs.append(finding("MAP-STORY-001", "WARN", f"what the map is about ({names}) spans {share['span']:.0%} of the frame, so the reader sees the "
                          f"surroundings first; {fix}", {**share, "suggest": "extent: {mode: fit_message}" if mode != "fit_message" else "a smaller extent.padding_pct"}))
    w = weights(plan, subj)
    measures["weight"] = w
    if w and singled and w["heaviest_other"] and w["subject_share"] < SUBJECT_WEIGHT_MIN and w["heaviest_other_share"] > w["subject_share"]:
        o = w["heaviest_other"]
        ol = next((l for l in plan.layers if l.id == o), None)
        import look_lint as _ll
        how = ("draw it as an outline (symbol: {fill: none})" if ol is not None and ol.kind == "polygon" and not _ll._no_fill(ol) else
               "draw its outline thinner or lighter (stroke_width, or a neutral colour)" if ol is not None and ol.kind == "polygon" else
               "draw it thinner (symbol: {width: ...})" if ol is not None and ol.kind == "line" else "draw it smaller (symbol: {size: ...})")
        # 5.20.0 (run day 2, item 6): a layer already at emphasis: background is not told to take it again; the other ways are named
        already = ol is not None and (str(getattr(ol, "emphasis", "") or "") == "background" or str((getattr(ol, "spec", None) or {}).get("emphasis") or "") == "background")
        if ol is not None and str(getattr(ol, "emphasis", None) or "auto") not in ("supporting", "background") and in_the_message(plan, ol):
            pass                                           # the message is about this layer too: it may lead
        elif already and (ol.kind == "line" or ol.kind == "polygon" and _ll._no_fill(ol)):
            pass                                           # 5.29.0 (first pass 7-33): outlines already at the back, as faint as a layer is drawn
        elif already:
            fs.append(finding("MAP-STORY-002", "WARN", f"what the map is about ({names}) carries {w['subject_share']:.0%} of the data's visual weight; layer "
                              f"'{o}' carries {w['heaviest_other_share']:.0%} and draws the eye first, although it is already at emphasis: background. "
                              f"{how[:1].upper() + how[1:]}, or strengthen the subject", {**w, "suggest": how}))
        else:
            fs.append(finding("MAP-STORY-002", "WARN", f"what the map is about ({names}) carries {w['subject_share']:.0%} of the data's visual weight; layer "
                              f"'{o}' carries {w['heaviest_other_share']:.0%} and draws the eye first. Give '{o}' emphasis: background (30 percent), {how}, "
                              "or strengthen the subject",
                              {**w, "suggest": f"emphasis: background on layer '{o}'"}))
    ls = legend_share(report)
    measures["legend"] = ls
    if ls and (ls["width"] > LEGEND_WIDTH_MAX or ls["area"] > LEGEND_AREA_MAX):
        # 5.25.7 (run 16, 46-4): the finding named direct: auto when it was already set, and legend: {include: false} for the only data
        # layer, which the rules then put back (MAP-POL-001); it names only the ways still open
        lg_el = ((plan.spec.get("elements") or {}).get("legend") or {}) if isinstance(plan.spec.get("elements"), dict) else {}
        ways = []
        shades = [l for l in plan.layers if l.legend_block and getattr(l.cls, "kind", None) == "numeric"]
        if str(lg_el.get("direct") or "") not in ("auto", "on", "true", "True") and any(l.legend_block and l not in shades for l in plan.layers):
            ways.append("name lines and categories on the map (elements.legend: {direct: auto})")
        many = [l for l in plan.layers if l.legend_block and l not in shades and len((l.legend_block or {}).get("items") or []) > 1]
        if many:
            ways.append(f"key layer '{many[0].id}' as one entry (legend: {{single: true}})")
        quiet = [l.id for l in plan.layers if l.legend_block and str(getattr(l, "emphasis", "") or "") in ("background", "supporting")]
        if quiet:
            ways.append(f"drop the key of layer '{quiet[0]}', which the map does not need to decode (legend: {{include: false}})")
        only_shades = not ways and ls["area"] <= LEGEND_AREA_MAX        # 5.29.0 (first pass 67-38): a shaded map's key is what makes it readable
        ways.append("use a larger sheet, where the same key takes less of the map")
        if not only_shades:
            fs.append(finding("MAP-STORY-003", "WARN", f"the legend takes {ls['width']:.0%} of the map's width and {ls['area']:.0%} of its area: the reader "
                              "decodes before seeing. " + "; or ".join(w[:1].upper() + w[1:] if i == 0 else w for i, w in enumerate(ways)),
                              {**ls, "suggest": ways[0]}))
    alike = lookalike_keys(plan)
    measures["lookalike_keys"] = alike
    for a in alike:
        p = a["pairs"][0]
        more = f" and {len(a['pairs']) - 1} more pair(s)" if len(a["pairs"]) > 1 else ""
        why = f" (the layer is drawn at {a['opacity']:.0%}, which washes its colours out)" if a["opacity"] < 0.99 else ""
        fs.append(finding("MAP-STORY-004", "WARN", f"layer '{a['layer']}': the keys '{p[0]}' and '{p[1]}'{more} look alike as drawn{why}; a reader cannot "
                          "match them to the map. Group categories, give the layer emphasis: primary, or name the categories on the map",
                          {**a, "suggest": "fewer categories, or emphasis: primary"}))
    wm = words_on_map(plan)
    measures["words"] = wm
    if wm["callouts"] > CALLOUTS_MAX or wm["callout_words"] > CALLOUT_WORDS_MAX:
        fs.append(finding("MAP-STORY-005", "INFO", f"{wm['callouts']} callout(s) carry {wm['callout_words']} words: the map is being explained more than "
                          "shown. Keep the one callout the message needs and let highlight:, emphasis: and the frame say the rest",
                          {**wm, "suggest": "one callout; highlight: for the rest"}))
    sg = suggestions(plan, subj)
    measures["suggested_highlights"] = sg
    for s in sg:
        fs.append(finding("MAP-STORY-006", "INFO", f"layer '{s['layer']}': {s['why']}, but the layer is drawn at one strength throughout; "
                          f"highlight: {_yaml(s['highlight'])} holds the rest back (or highlight: auto)",
                          {"layer": s["layer"], "highlight": s["highlight"], "suggest": f"highlight: {_yaml(s['highlight'])}"}))
    faint = faint_highlights(plan)
    measures["faint_highlights"] = faint
    for x in faint:
        fs.append(finding("MAP-STORY-008", "WARN", f"layer '{x['layer']}': the highlighted features are drawn in {', '.join(x['classes'][:3])}, whose colour is only "
                          f"{x['delta_e']} delta E from the land, so at full strength they barely show while the rest is darker. Ring them "
                          f"(elements.marks: {{items: [{_yaml(x['suggest'])}]}}), or reverse the ramp (palette: {{reverse: true}}) so the values the map is about are the dark end",
                          {**x, "suggest": f"elements.marks: {{items: [{_yaml(x['suggest'])}]}}"}))
    direct = ((report.get("labels") or {}).get("direct") or {})
    measures["direct_labels"] = {k: {"named": len(v.get("asked") or []) - len(v.get("missing") or []), "missing": v.get("missing") or []} for k, v in direct.items()}
    for lid, v in direct.items():
        if v.get("missing"):
            fs.append(finding("MAP-STORY-007", "WARN", f"layer '{lid}' was named on the map in place of its key, but {', '.join(v['missing'][:4])} found no "
                              f"room, so the map shows it without saying what it is; legend: {{direct: false}} on the layer puts its key back",
                              {"layer": lid, "missing": v["missing"], "suggest": "legend: {direct: false}"}))
    hedge = modelled_stated_as_fact(plan)
    if hedge:                                           # 5.5.0 (Q-04): a title that states a modelled layer as fact
        fs.append(finding("MAP-STORY-029", "INFO", f"layer(s) {', '.join(repr(x) for x in hedge[:3])} are modelled (certainty: modelled), but the title "
                          "states what they show as fact; say it as a model ('where rain would pool') or name the method in the subtitle",
                          {"layers": hedge, "suggest": "a title that says it is modelled"}))
    import map_emphasis as _me
    off = off_message_layers(plan, {l.id for l in _me.subject_layers(plan.spec, data_layers(plan)) or []})
    measures["off_message"] = off
    if off:
        fs.append(finding("MAP-STORY-027", "INFO", f"layer(s) {', '.join(repr(x) for x in off[:4])} are drawn as data, but the message, title and subtitle "
                          "never name them: each adds marks that compete with what the map says. Leave them off, or give them emphasis: background "
                          "(or role context) when they are surroundings", {"layers": off, "suggest": "drop the layer, or emphasis: background"}))
    return fs, measures


OFF_MESSAGE_ROLES = ("points", "lines", "polygons", "proportional", "choropleth", "hexbin", "grid")


HEDGES = ("routing service", "routing engine", "computed", "calculated", "would", "could", "may", "might", "likely", "model", "modelled", "modeled", "estimate", "estimated", "simulated", "predicted", "expected",
          "probable", "possible", "reconstructed",
          # 5.21.7 (run day 8, item 24): a subtitle that names the method ("along straight legs between the towns") says it is not the thing itself
          "approximate", "approximately", "straight legs", "straight line", "straight-line", "as the crow flies", "simplified", "schematic", "interpolated")


def modelled_stated_as_fact(plan) -> list[str]:
    """5.5.0 (Q-04): the modelled layers (certainty: modelled) when the title and subtitle hold no word that says it is a model."""
    el = (plan.spec.get("elements") or {}).get("title") or {}
    text = " ".join(str(x or "") for x in (el.get("text"), el.get("subtitle"))).lower()
    if not text.strip() or any(w in text for w in HEDGES):
        return []
    return [l.id for l in plan.layers if str((l.spec or {}).get("certainty") or "").lower() == "modelled"]


def _fold(t: str) -> str:
    """Plain lower-case letters: "métro" in a message names the metro layer."""
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c)).lower()


def _words(plan) -> str:
    el = (plan.spec.get("elements") or {}).get("title") or {}
    return _fold(" ".join(str(x or "") for x in (plan.spec.get("message"), el.get("text"), el.get("subtitle"))))


def in_the_message(plan, l, unsaid: bool = False) -> bool:
    """Whether the message, title or subtitle names a layer, by a word of its id, its name or its key's title, or by one of its features.
    `unsaid`: what a layer with no word of its own counts as."""
    words = _words(plan)
    title = " ".join(str(x or "") for x in ((l.spec.get("legend") or {}).get("title"), getattr(l, "title", ""), l.spec.get("name")))
    stems = {w[:-1] if w.endswith("s") else w for w in re.findall(r"[a-z]{4,}", _fold(l.id.replace("_", " ") + " " + title))}
    return unsaid if not stems else any(st in words for st in stems) or names_a_feature(l, words)


def off_message_layers(plan, named: set | None = None) -> list[str]:
    """3.4.0 (eval INFO-3): data layers drawn at full strength that nothing in the message, title
    or subtitle names, by their id or legend title words. Context, supporting and background layers, legend-only and label-only layers are
    never counted, and a map with one data layer has none. `named`: the layers the message was already read to name (map_emphasis)."""
    if not _words(plan).strip():
        return []
    data = [l for l in plan.layers if l.role in OFF_MESSAGE_ROLES and not getattr(l, "legend_only", False)
            and str((l.spec.get("symbol") or {}).get("shape") or "").lower() != "none"]
    if len(data) < 2:
        return []
    out = []
    for l in data:
        emp = str(getattr(l, "emphasis", None) or l.spec.get("emphasis") or "auto")
        if emp in ("supporting", "background"):
            continue
        if str(l.spec.get("emphasis") or "") == "primary":
            # 5.25.13 (run 20, issue 60-18): a layer marked emphasis: primary is what the map is about by the person's own word; the realms of a
            # Silk Road map ("Parthia held the ground", the data in Persian) were told to step back after the check had asked for primary
            continue
        if l.id in (named or ()):
            continue                                       # 5.29.0 (first pass 7-32): the build took the layer as named, and this check as not
        if not in_the_message(plan, l, unsaid=True):
            out.append(l.id)
    return out


def names_a_feature(l, text: str) -> bool:
    """5.5.0: the message names one of the layer's features by value (a rivers layer filtered to the Colorado and the Gila, named
    by the message): the same word test MAP-STORY-006 uses, so the two checks never contradict each other."""
    try:
        import map_emphasis as me
        g = l.gdf
        for c in [c for c in g.columns if c != g.geometry.name][:me.NAMED_MAX_COLUMNS]:
            if str(g[c].dtype) not in ("object", "string", "str"):
                continue
            vals = ["".join(ch for ch in unicodedata.normalize("NFKD", str(v)) if not unicodedata.combining(ch)) for v in g[c].dropna().unique()]
            if 0 < len(vals) <= me.NAMED_MAX_UNIQUE and me.named_in(text, vals):
                return True
    except Exception:  # noqa: BLE001 - the id and title test stands alone
        return False
    return False


def summary_lines(findings: list[dict]) -> list[str]:
    """The chat callout: every MAP-STORY finding, one line each. Never blocking."""
    picked = [f for f in findings if f["id"].startswith("MAP-STORY")]
    if not picked:
        return []
    out = [f"Message check: {len(picked)} finding{'s' if len(picked) != 1 else ''} (not blocking)"]
    for f in picked:
        out.append(f"- {f['id']} {f['message']}")
    return out
