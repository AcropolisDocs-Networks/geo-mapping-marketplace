"""display.named: the names and the elements of a finished surface, measured for the invariants (4xx and 5xx).

    of_sheet(plan, rep, names)      a sheet's names as read back from its drawing (display.drawn.names) with its report
    of_page(plan, feats)            the names a page must show at its opening, and those the MapSpec adds or leaves out
    elements(plan, rep)             what the elements of a sheet hide of the data and of each other
    merge(a, b)                     two pictures of one map in one deliverable: the faults of both

A measurement holds only the names at fault and the counts, so the record of an atlas of forty pages stays small.
"""
from __future__ import annotations

import colorlib
import limits
from display import names as dn

TOLD = int(limits.get("names_told_max"))   # at most so many names of a kind are kept
NEAR_MM = limits.get("same_name_near_max")   # two names of one place this close are the same place (map_render.SAME_NAME_MM)
EDGE_MM = limits.get("name_edge_spare_max")
CAP, DROP = 0.74, 0.20            # how far a line of text reaches above and below its baseline, in its size
MEET_SHARE = limits.get("names_touch_share_max")   # two elements that share less than this of the smaller one only touch
HALO_MM = limits.get("name_halo_parts_min")   # a halo thinner than this does not part the letters from what is under them


def _box(n: dict):
    """The ink of a name on the sheet, turned with it (None for one set along a line)."""
    import textmeasure as tm
    from shapely import affinity
    from shapely.geometry import box
    if n.get("glyphs"):
        return None
    size = float(n["size"])
    w = float(n.get("w_mm") or tm.width_mm(n["text"], size * 72.0 / 25.4, weight=n.get("weight") or 400) + (n.get("tracking") or 0.0) * max(0, len(n["text"]) - 1))
    x0 = n["x"] - (w / 2 if n["anchor"] == "middle" else w if n["anchor"] == "end" else 0.0)
    b = box(x0, n["y"] - CAP * size, x0 + w, n["y"] + DROP * size)
    return affinity.rotate(b, n["rotate"], origin=(n["x"], n["y"])) if n.get("rotate") else b


def _faint(n: dict, ground) -> float | None:
    """How a name's ink stands out where it reads worst: on what is under it, and on its own halo when it has one."""
    ink, halo = n.get("ink"), n.get("halo_ink") if n.get("halo", 0.0) >= HALO_MM else None
    if not str(ink or "").startswith("#") or ground is None and halo is None:
        return None
    on_halo = colorlib.contrast(ink, halo) if str(halo or "").startswith("#") else 0.0
    on_ground = colorlib.contrast(ink, ground) if ground else 21.0
    return max(on_halo, on_ground)


def _asked(plan, texts) -> dict:
    """What `names: {add, exclude}` asks, and the message says, against the names that are there."""
    import map_plan as mp
    cfg = (plan.spec or {}).get("names")
    cfg = cfg if isinstance(cfg, dict) else {}
    want = [" ".join(str(a["text"]).split()) for a in cfg.get("add") or [] if isinstance(a, dict) and str(a.get("text") or "").strip()]
    have = {dn.key(t) for t in texts}
    title = ((plan.spec or {}).get("elements") or {}).get("title")
    told = " ".join(str(v) for v in title.values()) if isinstance(title, dict) else str(title or "")
    said = [w for w in dn.said_lands((plan.spec or {}).get("message"), told) if not any(dn.key(w) in h or h in dn.key(w).split() for h in have if h)]
    return {"added_missing": [w for w in want if dn.key(w) not in have], "said_missing": said, "left_out_shown": sorted({t for t in texts if cfg.get("exclude") and mp.name_excluded(t, cfg["exclude"])})}


def of_sheet(plan, rep: dict, names: list) -> dict:
    from shapely.geometry import box
    window = ((rep or {}).get("map_window") or {}).get("rect_mm")
    if not names or not window:
        return {}
    stats = ((rep or {}).get("labels") or {}).get("names") or {}
    places = stats.get("places") or {}
    sheet = box(*window).buffer(EDGE_MM)
    ground = getattr(plan, "_ground_at", None)
    over_ = {k: box(*o["rect_mm"]) for k, o in ((rep or {}).get("overlays") or {}).items() if o and o.get("rect_mm") and k != "title"}
    rows, seen = [], set()
    for n in names:
        b = _box(n)
        rows.append({"n": n, "t": n.get("whole") or n["text"], "box": b, "place": n.get("of") == "gm-names"})
    out: dict = {"n": len(rows), "twice": [], "over": [], "cut": [], "under": [], "faint": []}
    held = [r for r in rows if r["box"] is not None and not r["n"].get("inset")]      # a detail's names are placed on its own ground
    for i, r in enumerate(held):
        n, b = r["n"], r["box"]
        cx, cy = b.centroid.x, b.centroid.y
        if r["place"] and not sheet.contains(b):
            out["cut"].append(r["t"])
        for k, o in over_.items():
            if r["place"] and b.intersection(o).area > 0.15 * b.area:
                out["under"].append([r["t"], k])
        c = _faint(n, ground(cx, cy) if ground else None)
        if c is not None and c < limits.get("graphic_contrast_min"):
            out["faint"].append([r["t"], round(c, 1)])
        for q in held[i + 1:]:
            if abs(q["box"].centroid.y - cy) > NEAR_MM or abs(q["box"].centroid.x - cx) > NEAR_MM or n.get("whole") and n.get("whole") == q["n"].get("whole"):
                continue
            if (r["place"] or q["place"]) and b.intersection(q["box"]).area > 0.15 * min(b.area, q["box"].area):
                out["over"].append([r["t"], q["t"]])
            if (r["place"] or q["place"]) and not dn.junk(r["t"]) and dn.same_place(r["t"], q["t"]) and (pair := tuple(sorted((r["t"], q["t"])))) not in seen:
                seen.add(pair)
                out["twice"].append(list(pair))
    texts = [r["t"] for r in rows]
    out.update(_asked(plan, texts))
    if places.get("must"):
        out["must"] = places["must"]
        cap = ((plan.spec or {}).get("names") or {}).get("max") if isinstance((plan.spec or {}).get("names"), dict) else None
        full = isinstance(cap, int) and int(places.get("placed") or 0) >= cap                  # as many names as were asked for: none is missing
        out["missing"] = [] if full else [m for m in places["must"] if not any(dn.same_place(m, t) for t in texts)]
    if places.get("outside") and places.get("placed"):
        out["outside"] = [int(places["outside"]), int(places["placed"])]
    return {k: v[:TOLD] if isinstance(v, list) and k != "outside" else v for k, v in out.items() if v}


def of_page(plan, feats: list) -> dict:
    texts = [str((f.get("properties") or {}).get("name") or "") for f in feats]
    must = [str(f["properties"]["name"]) for f in feats if (f.get("properties") or {}).get("must")]
    return {k: v for k, v in {"must": must[:TOLD], **_asked(plan, texts)}.items() if v}


def elements(plan, rep: dict) -> dict:
    from shapely.geometry import box
    rep = rep or {}
    at = {k: box(*o["rect_mm"]) for k, o in (rep.get("overlays") or {}).items() if o and o.get("rect_mm")}
    if not at:
        return {}
    ks = sorted(at)
    meet = [[a, b] for i, a in enumerate(ks) for b in ks[i + 1:] if at[a].intersection(at[b]).area > MEET_SHARE * min(at[a].area, at[b].area)]
    window = (rep.get("map_window") or {}).get("rect_mm")
    inside = (plan.tpl or {}).get("overlays", (plan.tpl or {}).get("layout")) == "in-map"
    out = {"hides": {k: n for k, n in (rep.get("hides") or {}).items() if n and k not in ("title", "logo")}, "meet": meet,
           "out": [k for k in ks if window and inside and not box(*window).buffer(EDGE_MM).contains(at[k])],
           "moved": [k for k, o in (rep.get("overlays") or {}).items() if o and o.get("moved_from") and not o.get("reason")]}
    return {k: v for k, v in out.items() if v}


def merge(a: dict, b: dict) -> dict:
    out = dict(a or {})
    for k, v in (b or {}).items():
        if k not in out:
            out[k] = v
        elif isinstance(v, list) and k not in ("outside", "must"):
            out[k] = (out[k] + [x for x in v if x not in out[k]])[:TOLD]
    return out
