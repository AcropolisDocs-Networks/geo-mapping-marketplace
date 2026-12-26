"""webmap_story: the story map and the KPI panel on the web page (M15 web half, gap analysis P2-3). `webmap.build_page` calls it.

    webmap:
      story:
        chapters:
          - title: Three venue clusters
            text: "Twelve masts serve SoFi Stadium, Exposition Park and the arena district."
            view: {bbox: [-118.36, 33.94, -118.25, 34.05], pitch: 45, bearing: -20}     # or {center: [lon, lat], zoom: 15}
            layers: [buildings, masts, links]                                         # the layers shown; the others are hidden
            time: "Jun 2027"                                                          # a period of the time slider (label, value or index)
            select: {layer: masts, field: venue, in: [SoFi Stadium]}                  # the KPI panel's totals for these features
      panel: {title: Venue KPIs, fields: [peak_users, {field: throughput_gbps, label: Throughput, unit: Gbps, agg: sum}]}

One map, a column of chapters beside it (a sheet under it on a phone). The chapter at the reading line flies the map to its view and shows its
layers and its period (1.16.0, 1.16.0: a chapter that names no layers shows the page's data layers, where it used to keep the previous chapter's set); the keyboard moves between chapters (arrow keys, Page Up and Down, Home, End), and with reduced motion the map jumps
instead of flying. The print view lists the chapters, each with a static picture made at build time through the print path (the same
renderer as the print map, with the chapter's window, layers and period). MAP-WEB-026 checks the chapters: layers the page has, a view,
a period the slider has, and a view that shows some of its layers' features.
"""
from __future__ import annotations

import html
import math
import geom as gk

import map_emphasis
from display.symbols import PX_PER_MM

VIEW_PX = (960, 600)                   # a centre and a zoom is read as a window of this size (the print picture's and the checks' window)
CHAPTERS_MAX = 30


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def view_bbox(view: dict) -> list[float] | None:
    """A chapter's view as a lon/lat box: its bbox, or the VIEW_PX window around its centre at its zoom (the page's zoom numbers)."""
    if view.get("bbox"):
        b = [float(v) for v in view["bbox"]]
        return b if len(b) == 4 and b[0] < b[2] and b[1] < b[3] else None
    c = view.get("center")
    if not c or view.get("zoom") is None:
        return None
    lon, lat = float(c[0]), float(c[1])
    z = float(view["zoom"])
    R = 6378137.0
    m_px = 2 * math.pi * R / (256 * 2 ** z)                 # Web Mercator metres per pixel (not ground metres)
    x = lon * math.pi * R / 180
    y = math.log(math.tan(math.pi / 4 + math.radians(gk.clamp_lat(lat, 85.0)) / 2)) * R
    hw, hh = VIEW_PX[0] / 2 * m_px, VIEW_PX[1] / 2 * m_px
    def ll(xx, yy):
        return xx * 180 / (math.pi * R), math.degrees(2 * math.atan(math.exp(yy / R)) - math.pi / 2)
    w, s = ll(x - hw, y - hh)
    e, n = ll(x + hw, y + hh)
    return [w, s, e, n]


def panel_fields(panel: dict | None) -> list[dict]:
    out = []
    for f in (panel or {}).get("fields") or []:
        if isinstance(f, str):
            f = {"field": f}
        if not isinstance(f, dict) or not f.get("field"):
            continue
        out.append({"field": str(f["field"]), "label": str(f.get("label") or str(f["field"]).replace("_", " ").capitalize()),
                    "agg": str(f.get("agg") or "sum"), "unit": f.get("unit"), "decimals": f.get("decimals")})
    return out


def panel_config(panel: dict | None, defs: list[dict], columns: dict[str, list[str]]) -> tuple[dict | None, list[dict]]:
    """The KPI panel for the page: its title and fields, the fields any layer carries. -> (config or None, findings)."""
    if not panel:
        return None, []
    fields = panel_fields(panel)
    fs = []
    have = {c for cols in columns.values() for c in cols}
    missing = [f["field"] for f in fields if f["field"] not in have]
    if missing:
        fs.append(finding("MAP-WEB-026", "WARN", f"webmap.panel names field(s) no layer of the page has: {', '.join(missing)} (a joined table's columns count once the join runs)", missing))
    fields = [f for f in fields if f["field"] in have]
    if not fields:
        return None, fs
    return {"title": str(panel.get("title") or "Key figures"), "fields": fields, "hint": str(panel.get("hint") or "Click a feature on the map")}, fs


def chapter_time(t, time_cfg: dict | None, index=None):
    """A chapter's period on the slider (1.1.0): `time_index` is an index; `time` is a value or a label, and the value wins:
    `time: 6` on a numeric slider is the period holding 6 (km 6), not the seventh period. An integer that is no value of the slider is read as
    an index, as before 1.1.0. -> the index, or -1 when it is not a period of the slider."""
    if not time_cfg:
        return None
    labels = time_cfg.get("labels") or []
    if index is not None and not isinstance(index, bool):
        try:
            k = int(index)
        except (TypeError, ValueError):
            return -1
        return k if 0 <= k < len(labels) else -1
    if t is None:
        return None
    s = str(t).strip()
    if s in labels:
        return labels.index(s)
    num = time_cfg.get("num")
    if num and isinstance(t, (int, float, str)) and not isinstance(t, bool):
        try:
            v = float(t)
            k = int(math.floor((v - float(num["lo"])) / float(num["step"]) + 1e-9))
            if 0 <= k < len(labels):
                return k
        except (TypeError, ValueError):
            pass
    import pandas as pd
    try:                                                  # a date in the period: 2027-06 or 2027-06-15 for "Jun 2027"
        ts = pd.Timestamp(s)
        for k, lab in enumerate(labels):
            for cand in (ts.strftime("%b %Y"), str(ts.year), f"{ts.year} Q{ts.quarter}", ts.strftime("%Y-%m-%d")):
                if cand == lab:
                    return k
    except (ValueError, TypeError):
        pass
    try:
        f = float(s)
        for k, lab in enumerate(labels):
            if lab.split(" to ")[0] == f"{f:g}":
                return k
    except ValueError:
        pass
    if isinstance(t, int) and not isinstance(t, bool) and 0 <= t < len(labels):
        return t
    return -1


def plan(story: dict | None, defs: list[dict], collections: dict, time_cfg: dict | None, page_bbox) -> tuple[dict | None, list[dict], list[str]]:
    """The story's chapters for the page. -> (config {chapters: [{title, text, view, bbox, layers, time, select}]}, findings, notes)."""
    if not story:
        return None, [], []
    chs = list(story.get("chapters") or [])
    fs, notes = [], []
    if not chs:
        return None, [finding("MAP-WEB-026", "BLOCK", "webmap.story has no chapters")], notes
    if len(chs) > CHAPTERS_MAX:
        fs.append(finding("MAP-WEB-026", "WARN", f"the story has {len(chs)} chapters; the page carries the first {CHAPTERS_MAX}"))
        chs = chs[:CHAPTERS_MAX]
    alias = {d["alias"]: d["id"] for d in defs if d.get("alias") and d["alias"] != d["id"]}   # 1.1.0: the spec's id of the relief
    ids = {d["id"] for d in defs} | set(alias)
    data_ids = [d["id"] for d in defs if not d.get("context")]
    out = []
    for i, ch in enumerate(chs):
        n = i + 1
        title = str(ch.get("title") or f"Chapter {n}")
        view = dict(ch.get("view") or {})
        if not view:
            view = {"bbox": list(page_bbox)}
        bb = view_bbox(view)
        if bb is None:
            fs.append(finding("MAP-WEB-026", "BLOCK", f"chapter {n} ('{title}'): its view needs bbox: [w, s, e, n], or center: [lon, lat] with a zoom"))
            continue
        layers = ch.get("layers")
        if layers is not None:
            layers = [alias.get(x, x) for x in layers]
            unknown = [x for x in layers if x not in ids]
            if unknown:
                fs.append(finding("MAP-WEB-026", "BLOCK", f"chapter {n} ('{title}') names layer(s) the page does not have: {', '.join(map(str, unknown))}; "
                                  f"the layers are {', '.join(sorted(ids))}", unknown))
                continue
        shown = list(layers) if layers is not None else data_ids
        t = chapter_time(ch.get("time"), time_cfg, ch.get("time_index"))
        if (ch.get("time") is not None or ch.get("time_index") is not None) and not time_cfg:
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n} ('{title}') has a time, but the page has no time slider (a layer needs a time_field and webmap.time)"))
            t = None
        elif t == -1:
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n} ('{title}'): time '{ch.get('time', ch.get('time_index'))}' is not a period of the slider ({', '.join((time_cfg or {}).get('labels', [])[:6])}...)"))
            t = None
        # a chapter that lands on an empty view: none of its layers' features in its window
        hit = 0
        for lid in shown:
            for f in (collections.get(lid) or {}).get("features") or []:
                if t is not None and lid in ((time_cfg or {}).get("layers") or []):
                    pt = f["properties"].get("_t")
                    if pt is None or pt < 0 or (pt > t if (time_cfg or {}).get("mode") == "cumulative" else pt != t):
                        continue
                if _touches(f["geometry"], bb):
                    hit += 1
                    break
            if hit:
                break
        tiled = [lid for lid in shown if not (collections.get(lid) or {}).get("features")]
        if not hit and shown and len(tiled) < len(shown):
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n} ('{title}') lands on an empty view: none of the features of {', '.join(shown)} are inside it", {"chapter": n, "bbox": bb}))
        sel = ch.get("select")
        if sel:
            if not isinstance(sel, dict) or sel.get("layer") not in ids or not sel.get("field") or not isinstance(sel.get("in"), list):
                fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n} ('{title}'): select needs layer (one of the page's), field and a list in:; the panel shows nothing for it"))
                sel = None
            else:
                sel = {"layer": sel["layer"], "field": str(sel["field"]), "in": [str(v) for v in sel["in"]], "label": str(sel.get("label") or ", ".join(map(str, sel["in"])))}
        v = {k: view[k] for k in ("center", "zoom", "bbox", "pitch", "bearing") if view.get(k) is not None}
        hlc = ch.get("highlight") if isinstance(ch.get("highlight"), dict) else None      # 2.0.0: what stands out in this chapter
        if hlc and hlc.get("layer") not in ids:
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n} ('{title}'): its highlight names layer '{hlc.get('layer')}', which the page does not have; "
                              "the chapter is drawn without it"))
            hlc = None
        marks, mfs = chapter_marks(ch.get("marks"), collections, ids, alias, n) if ch.get("marks") else ([], [])
        fs += mfs
        out.append({"title": title, "text": str(ch.get("text") or ""), "view": v, "bbox": [round(x, 6) for x in bb], "layers": shown, "layers_given": layers,
                    "time": t, "hl": alias.get(hlc["layer"], hlc["layer"]) if hlc else None, "highlight": hlc, "figure": ch.get("figure"),
                    "select": sel, "id": f"gm-ch-{i}", "marks": marks or None})
    if not out:
        return None, fs, notes
    notes.append(f"story: {len(out)} chapter(s); each flies the map to its view and shows its layers")
    return {"chapters": out}, fs, notes


MARK_TYPES = ("ring", "arrow", "bracket")
RING_MM = 4.5                        # map_extras: a ring's radius when none is given
ARROW_OFFSET_MM = (-16.0, -11.0)     # map_extras: where an arrow's tail sits from its head when no `from` is given


def _mark_place(where, collections: dict, ids: set, alias: dict):
    """[lon, lat] of a mark's place: [lon, lat] as written, or {layer, where: {field: value}} (the first matching feature's point on surface)."""
    if isinstance(where, (list, tuple)) and len(where) == 2:
        try:
            return [round(float(where[0]), 6), round(float(where[1]), 6)]
        except (TypeError, ValueError):
            return None
    if not isinstance(where, dict) or not where.get("layer"):
        return None
    lid = alias.get(where["layer"], where["layer"])
    if lid not in ids:
        return None
    from shapely.geometry import shape
    for f in (collections.get(lid) or {}).get("features") or []:
        props = f.get("properties") or {}
        if all(str(props.get(k)) == str(v) for k, v in (where.get("where") or {}).items()):
            try:
                p = shape(f["geometry"]).representative_point()
            except Exception:  # noqa: BLE001 - a geometry shapely cannot read: try the next
                continue
            return [round(p.x, 6), round(p.y, 6)]
    return None


def resolve_mark_places(plan, story: dict | None) -> None:
    """2.3.0: a mark placed by {layer, where: {field: value}} is found in the map's own layer data (every column, before the page keeps only the
    fields it shows) and written as [lon, lat], in place, so the page's chapters carry plain places."""
    import shapely
    tr = None
    by_id = {l.id: l for l in list(plan.layers) + list(getattr(plan, "helpers", None) or [])}

    def place(w):
        nonlocal tr
        if not isinstance(w, dict) or not w.get("layer") or w["layer"] not in by_id:
            return w
        g = by_id[w["layer"]].gdf
        for k, v in (w.get("where") or {}).items():
            if k not in g.columns:
                return w
            g = g[g[k].astype(str) == str(v)]
        if not len(g):
            return w
        pt = shapely.point_on_surface(g.geometry.values[0])
        if g.crs is not None and not g.crs.equals("EPSG:4326"):
            tr = tr or gk.transformer(g.crs, "EPSG:4326")
            x, y = tr.transform(pt.x, pt.y)
        else:
            x, y = pt.x, pt.y
        return [round(float(x), 6), round(float(y), 6)]
    for ch in (story or {}).get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        for m in ch.get("marks") or []:
            if not isinstance(m, dict):
                continue
            if m.get("type") == "ring" and m.get("at") is None and m.get("layer"):
                m["at"] = place({"layer": m.get("layer"), "where": m.get("where")})
            for key in ("to", "from"):
                if isinstance(m.get(key), dict):
                    m[key] = place(m[key])


def chapter_marks(marks, collections: dict, ids: set, alias: dict, n: int) -> tuple[list[dict], list[dict]]:
    """2.3.0: a chapter's marks (a story beat's show.marks) for the page: each place as [lon, lat], each size in page pixels. The page draws
    them over the map while the chapter is open, so the video flown over the page carries them too. -> (marks, findings)."""
    out, fs = [], []
    for i, m in enumerate(marks or []):
        if not isinstance(m, dict) or m.get("type") not in MARK_TYPES:
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n}, mark {i + 1}: type is one of {', '.join(MARK_TYPES)}; it is not drawn"))
            continue
        k, label = m["type"], str(m.get("label") or "").strip()
        if k == "ring":
            at = _mark_place(m.get("at") if m.get("at") is not None else {x: m[x] for x in ("layer", "where") if x in m}, collections, ids, alias)
            if at is None:
                fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n}, mark {i + 1}: the ring's place was not found; it is not drawn"))
                continue
            out.append({"type": "ring", "at": at, "r": round(max(3.0, float(m.get("radius_mm") or RING_MM)) * PX_PER_MM, 1), "label": label})
        elif k == "arrow":
            to = _mark_place(m.get("to"), collections, ids, alias)
            frm = _mark_place(m.get("from"), collections, ids, alias) if m.get("from") is not None else None
            if to is None:
                fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n}, mark {i + 1}: the arrow's head was not found; it is not drawn"))
                continue
            off = m.get("offset_mm") or ARROW_OFFSET_MM
            item = {"type": "arrow", "to": to, "label": label}
            if frm is not None:
                item["from"] = frm
            else:
                item["dx"], item["dy"] = round(float(off[0]) * PX_PER_MM, 1), round(float(off[1]) * PX_PER_MM, 1)
            out.append(item)
        else:
            a, b = _mark_place(m.get("from"), collections, ids, alias), _mark_place(m.get("to"), collections, ids, alias)
            if a is None or b is None:
                fs.append(finding("MAP-WEB-026", "WARN", f"chapter {n}, mark {i + 1}: the bracket needs from and to places; it is not drawn"))
                continue
            out.append({"type": "bracket", "from": a, "to": b, "side": "right" if str(m.get("side") or "left") == "right" else "left", "label": label})
    return out, fs


def chapter_highlights(plan, story: dict | None) -> list[dict]:
    """2.0.0: each chapter's `highlight: {layer, column, in | min | max | top}` as a mask on its layer (`layer.chapter_hl = {chapter index:
    mask}`), set before the page's features are made so every feature carries the chapters it stands out in. A highlight that matches
    nothing, or cannot be read, is reported and left off. -> findings."""
    import map_plan as mp
    import story as story_mod
    fs = []
    by_id = {l.id: l for l in plan.layers}
    for i, ch in enumerate((story or {}).get("chapters") or []):
        hl = ch.get("highlight") if isinstance(ch, dict) else None
        if not isinstance(hl, dict):
            continue
        l = by_id.get(str(hl.get("layer")))
        if l is None or l.kind == "raster":
            continue
        try:
            m, what = map_emphasis.highlight_mask(l, {k: v for k, v in hl.items() if k not in ("layer", "auto")})
        except mp.PlanError as ex:
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {i + 1}: its highlight cannot be read ({str(ex)[:160]}); the chapter is drawn without it"))
            continue
        if not m.any():
            fs.append(finding("MAP-WEB-026", "WARN", f"chapter {i + 1}: its highlight ({what}) matches no feature of '{l.id}'; the chapter is drawn without it"))
            continue
        ch["singled"] = story_mod.singled(plan.spec, l, m, hl)
        cur = dict(getattr(l, "chapter_hl", None) or {})
        cur[i] = m
        l.chapter_hl = cur
    return fs


def chapter_name_features(story: dict | None) -> list[dict]:
    """The names of what the chapters single out, as features of the page's names: `ch` lists the chapters a name is shown in (",1,3,")."""
    at: dict[tuple, dict] = {}
    for i, ch in enumerate((story or {}).get("chapters") or []):
        for q in (ch.get("singled") if isinstance(ch, dict) else None) or []:
            f = at.setdefault((q["text"], *q["at"]), {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(q["at"])}, "properties": {
                "name": q["text"], "tier": "chapter", "min_zoom": 0.0, "prio": 1e8, "kind": "said", "ch": ",", **({"beside": 1} if q.get("beside") else {})}})
            f["properties"]["ch"] += f"{i},"
    return list(at.values())


def _touches(g: dict, bb) -> bool:
    def walk(c):
        if isinstance(c[0], (int, float)):
            yield c
        else:
            for x in c:
                yield from walk(x)
    for x, y in walk(g["coordinates"]):
        if bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]:
            return True
    return False


# ---------------------------------------------------------------------------------------------------------------- pictures
def picture_edit(base_edit, ch: dict, time_cfg: dict | None, time_values: dict, title: str):
    """A spec_edit for one chapter's static picture: the page's print edits, then the chapter's window, its layers (a layer another layer's
    ops need stays as a helper), its period (a filter on the time field) and its title."""
    def edit(spec):
        base_edit(spec)
        spec["extent"] = {"mode": "bbox", "bbox": list(ch["bbox"]), "padding_pct": 0}
        given = ch.get("layers_given", ch.get("layers"))
        keep = set(given) if given is not None else None
        if keep is not None:
            needed = set()
            for ly in spec.get("layers") or []:
                if ly["id"] in keep:
                    for o in ly.get("ops") or []:
                        if isinstance(o, dict):
                            for k in ("to", "layer"):
                                if isinstance(o.get(k), str):
                                    needed.add(o[k])
            out = []
            for ly in spec.get("layers") or []:
                if ly["id"] in keep or ly.get("role") in ("context", "hillshade", "contour", "raster"):
                    out.append(ly)
                elif ly["id"] in needed:
                    out.append(dict(ly, draw=False))
            spec["layers"] = out
            # 5.25.13 (run 20, issue 60-25): the picture of a chapter that shows three of four layers kept the story block, whose fourth beat
            # names the layer left out; the story check BLOCKed the picture and two chapters printed without one. A chapter's picture is a
            # single map: the story is the page's
            spec.pop("story", None)
        if ch.get("time") is not None and time_cfg:
            for ly in spec.get("layers") or []:
                if ly["id"] in (time_cfg.get("layers") or []) and ly["id"] in time_values:
                    vals = time_values[ly["id"]](ch["time"])
                    if vals:
                        f = ly.get("filter")
                        fl = [f] if isinstance(f, dict) else list(f or [])
                        ly["filter"] = fl + [{"column": time_values[ly["id"]].field, "in": vals}]
        hlc = ch.get("highlight")
        if isinstance(hlc, dict):                          # 2.0.0: the chapter's print picture shows what the chapter makes stand out
            for ly in spec.get("layers") or []:
                if ly["id"] == hlc.get("layer"):
                    ly["highlight"] = {k: v for k, v in hlc.items() if k not in ("layer", "auto")}
                else:
                    ly.pop("highlight", None)
        els = spec.setdefault("elements", {})
        els["title"] = dict(els.get("title") or {}, on=True, text=ch["title"], subtitle=title)
        els["scale_bar"] = {"on": True}
    return edit


def pictures(spec_path, chapters: list[dict], *, brand, template, mode: str, base_edit, time_cfg, time_values, title: str, uri) -> tuple[list, list[str]]:
    """A static picture per chapter, through the print path. -> ([data URI or None], notes).
    5.24.0 (spec one-contract W4; audit RM-09): each picture is planned through the standing rules first (the intent's settings and, on the
    road or for a job's MapSpec, every default put back), as the page's own plan is; the pictures were planned with the page's print edit
    alone, so an art map's chapter picture drew the names and the ground its print map leaves out."""
    import made
    import map_plan as mp
    import map_render as mr
    out, notes = [], []
    for i, ch in enumerate(chapters):
        try:
            p = mp.prepare(spec_path, mode=mode, brand=brand, template=template, use_tiles=False,
                           spec_edit=made.rules_first(picture_edit(base_edit, ch, time_cfg, time_values, title), "the story page's chapter picture"))
            r = mr.render(p)
            out.append(uri(r, ch["title"], notes))
        except Exception as ex:  # noqa: BLE001 - a chapter without a picture still prints its words
            out.append(None)
            # 5.25.13 (run 20, issue 60-25): the reason, past the first line ("the MapSpec has blocking problems:"), is what can be acted on
            why = " ".join(x.strip() for x in str(ex).splitlines() if x.strip())
            notes.append(f"story: chapter {i + 1} has no print picture ({why[:300]})")
    return out, notes


# ---------------------------------------------------------------------------------------------------------------- markup
def paragraphs(text: str) -> str:
    return "".join(f"<p>{esc(p.strip())}</p>" for p in str(text).split("\n\n") if p.strip())


def column_html(story: dict, *, title: str, subtitle: str, message: str, logo: str) -> str:
    """The column of chapters (a sheet on a phone). Each chapter is focusable; the reading line picks the active one."""
    n = len(story["chapters"])
    parts = [f'<aside id="gm-story" aria-label="Story: {esc(title)}"><header class="gm-story-head">{logo}<div><h2 id="gm-title">{esc(title)}</h2>'
             + (f'<p id="gm-subtitle">{esc(subtitle)}</p>' if subtitle else "") + f'</div></header><p class="gm-story-msg">{esc(message)}</p>'
             '<p class="gm-story-help">Scroll, or use the arrow keys, to move through the chapters.</p>']
    for i, ch in enumerate(story["chapters"]):
        prev = '<button type="button" data-go="prev" aria-label="Previous chapter">Previous</button>' if i > 0 else "<span></span>"
        nxt = '<button type="button" data-go="next" aria-label="Next chapter">Next</button>' if i < n - 1 else "<span></span>"
        parts.append(f'<section class="gm-chapter" id="{ch["id"]}" tabindex="0" aria-labelledby="{ch["id"]}-h"><p class="gm-ch-n">{i + 1} of {n}</p>'
                     f'<h3 id="{ch["id"]}-h">{esc(ch["title"])}</h3>{paragraphs(ch["text"])}<div class="gm-ch-nav">{prev}{nxt}</div></section>')
    parts.append('<div class="gm-story-end" aria-hidden="true"></div><p id="gm-story-live" class="gm-sr" aria-live="polite"></p></aside>')
    return "".join(parts)


def print_html(story: dict, pics: list, *, title: str, message: str) -> str:
    """The print view: every chapter with its static picture and its words (the live map is not printed on a story page)."""
    rows = []
    for i, (ch, pic) in enumerate(zip(story["chapters"], pics, strict=True)):
        img = f'<img alt="{esc(ch["title"])}: the map for this chapter" src="{pic}">' if pic else ""
        rows.append(f'<article class="gm-pch"><h2>{i + 1}. {esc(ch["title"])}</h2>{img}{paragraphs(ch["text"])}</article>')
    return f'<section id="gm-story-print" aria-label="The story, for print"><h1>{esc(title)}</h1><p>{esc(message)}</p>{"".join(rows)}</section>'


def panel_html(panel: dict) -> str:
    return (f'<section class="gm-panel" id="gm-kpi" aria-label="{esc(panel["title"])}"><div class="gm-body"><h3>{esc(panel["title"])}</h3>'
            f'<p id="gm-kpi-what" aria-live="polite">{esc(panel["hint"])}</p><dl id="gm-kpi-dl"></dl></div></section>')
