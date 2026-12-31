"""display.figure_place: where the figures a map draws for itself stand on it, and what they hide of its data.

    detail_box, detail_corner       the closer look at one part of the map (elements.detail), an element of the layout
    key_clear                       the key off the pieces of the data it hides, by moving the map from under it
    section, count_section          the terrain section's box (elements.section)
"""
from __future__ import annotations

import layout as lo
import limits
import numpy as np
import policy
from layout import Rect

FIT_COVER_PCT = policy.default_of("extent.fit_cover_pct")
KEY_CLEAR = limits.get("key_clear_size_min")
KEY_STRIPS = (0.25, 0.5, 0.75, 1.0)
DETAIL_SIZES = (1.0, 0.85, 0.7, 0.6)
SECTION_CORNERS = ("lower-left", "upper-left", "lower-right", "upper-right")
DETAIL_COVER_COST = limits.get("detail_cover_cost")   # a detail inset is made a tenth smaller rather than cover a four-hundredth of the data more


def detail_box(plan, els: dict, legend_fit) -> dict | None:
    """The detail inset as an element of the layout: {w, h (mm), corner, asked, k (its size: 1, less, or 0 for left out), window}. None where
    there is none, or it is placed another way (a schematic's true-geography inset keeps off the stations)."""
    cfg = els.get("detail") or {}
    if not cfg.get("on") or getattr(plan, "look", "classic") == "classic":
        return None
    import detail_inset as dvi
    import schematic as _sch
    if _sch.is_schematic(plan.spec):
        return None
    try:
        win = dvi.window(plan, cfg)
        w, h = dvi.size(cfg, win, (legend_fit or {}).get("size", {}).get("width") if legend_fit and legend_fit.get("fits") else None)
    except Exception:  # noqa: BLE001 - what is wrong with it is said where it is drawn
        return None
    asked = str(cfg.get("position") or "") if str(cfg.get("position") or "") in lo.CORNERS else ""
    return {"w": w, "h": h, "corner": asked or "lower-left", "asked": bool(asked), "k": 1.0, "window": win}


def with_strip(evaluate, reserve, add, pan) -> dict:
    """The fit with a strip more kept free, moved no farther than its own data can go: a smaller map has less room in its frame than the one whose
    move is asked again."""
    strip = tuple(a + b for a, b in zip(reserve, add, strict=True))
    c = evaluate(strip, pan)
    room = c.get("room") or (pan[0], pan[0], pan[1], pan[1])
    held = min(max(pan[0], room[0]), room[1]), min(max(pan[1], room[2]), room[3])
    return c if held == tuple(pan) else evaluate(strip, held)


def key_clear(best: dict, evaluate, hidden, least: float) -> dict | None:
    """The fit with the map moved from under its key, where every corner of the sheet hides a piece of the data and there is room beside the map:
    Shetland lay whole under the key of a map of Scotland with half the sheet's width free. `hidden(fit)` counts the pieces under the key; the
    least that is given up of the map's size wins, down to KEY_CLEAR of it (`least` where the frame was asked for), and None where nothing serves."""
    key, full = best["placed"]["legend"], best["frame"].scale
    w, h = key["rect"].w + lo.CORNER_INSET_MM, key["rect"].h + lo.CORNER_INSET_MM
    right, low = "right" in str(key.get("corner")), "lower" in str(key.get("corner"))
    pan, r0, fits = best.get("pan", (0.0, 0.0)), tuple(best["reserve"]), []
    for k in KEY_STRIPS:
        for add in ((0.0 if right else w * k, 0.0, w * k if right else 0.0, 0.0), (0.0, 0.0 if low else h * k, 0.0, h * k if low else 0.0)):
            c = with_strip(evaluate, r0, add, pan)
            if (not c["err"] and set(c["placed"]) == set(best["placed"]) and c["frame"].scale >= max(KEY_CLEAR * full, least)
                    and c["cover"] <= best["cover"] + 1e-9 and not hidden(c)):
                fits.append(c)
    return max(fits, key=lambda c: round(c["frame"].scale / full, 2)) if fits else None


def section(plan, frame, map_rect, placed: dict, sc: dict, cfg: dict) -> None:
    """The corner and the width of the section's box, as the detail inset has them: off its own cut, and no wider than the data under it bears
    (at its full width the box hid a third of the town it cuts). A width, a corner or a place the MapSpec gives is kept."""
    fig = sc["figure"]
    fig["_section"] = True
    if getattr(plan, "_data_under", None) is None or cfg.get("rect_mm") or cfg.get("w_mm"):
        return
    import map_extras as mex
    import section as sec
    import shapely
    occ, avoid = plan._data_under[0], fig.get("_avoid")
    taken, first = [v["rect"] for v in placed.values()], str(cfg.get("position") or "")
    tries = []
    for k in DETAIL_SIZES:
        it = fig if k == 1.0 else sec.at_width(plan, cfg, sc, k)
        for i, corner in enumerate([first] if first in lo.CORNERS else SECTION_CORNERS):
            r, _k = mex._corner_rect(map_rect, corner, it["w_mm"], it["h_mm"], taken, scale_ok=False)
            if r is not None:
                own = avoid is not None and float(avoid.intersection(shapely.box(r.x0, r.y0, r.x1, r.y1)).area) > 0
                tries.append((own, DETAIL_COVER_COST * lo.covered_fraction(frame, occ, [r]) + 1.0 - k, i, k, corner, it))
    if tries:
        *_, corner, it = min(tries, key=lambda t: t[:4])
        fig.update({x: it[x] for x in ("_svg", "_box", "w_mm", "h_mm")}, position=corner)


def count_section(plan, frame, rep: dict, findings: list, items: list) -> None:
    """What the section's box hides counts with the other elements: a draft said that they cover none of a town of which the box hid a third."""
    at = next((it["_rect"] for it in items if it.get("_section") and it.get("_rect") is not None), None)
    if at is None or getattr(plan, "_data_under", None) is None:
        return
    occ, geoms = plan._data_under
    share = lo.covered_fraction(frame, occ, [at])
    if rep.get("fit"):
        rep["fit"]["cover_after"] = round(rep["fit"]["cover_after"] + 100 * share, 2)
    if n := lo.parts_hidden(frame, geoms, at):
        rep.setdefault("hides", {})["section"] = n
    rep.setdefault("section", {})["covers"] = round(share, 3)
    limit = float((rep.get("fit") or {}).get("cover_limit_pct", FIT_COVER_PCT)) / 100
    if share > limit:
        findings.append({"id": "MAP-SPEC-010", "severity": "WARN", "detail": {"share": round(share, 3)},
                         "message": f"the section's box covers {share:.1%} of the data (limit {limit:.1%}): give it a smaller elements.section.w_mm, or a taller sheet "
                                    "(template) where it has a place of its own"})


def detail_corner(d: dict, evaluate, geoms, tree, limit: float) -> None:
    """The corner and the size of the detail inset: the largest that hides no whole piece of the data, keeps off the place it shows and stays
    within the cover limit; where no corner does, the one that hides the least. `d` is given them."""
    tries = []
    for k in DETAIL_SIZES:
        for i, corner in enumerate([d["corner"]] + ([] if d["asked"] else [c for c in ("lower-left", "upper-left", "lower-right", "upper-right") if c != d["corner"]])):
            d.update(k=k, corner=corner)
            c = evaluate((0.0, 0.0, 0.0, 0.0))
            if c["err"] or "detail" not in c["placed"]:
                continue
            r, fr = c["placed"]["detail"]["rect"], c["frame"]
            xs, ys = fr.to_mm(np.array([d["window"][0], d["window"][2]]), np.array([d["window"][3], d["window"][1]]))
            own = r.hits(Rect(float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))))
            hid = lo.parts_hidden(fr, geoms, r, tree=tree)
            over = lo.covered_fraction(fr, c["occ"], [r])
            tries.append(((own, hid > 0, over > limit), (own, hid, round(over, 3), -k, i), k, corner))
        if any(not any(t[0]) and t[1][2] < limits.get("detail_covers_none_max") for t in tries):
            break
    if not tries:
        d["k"] = 0.0
        return
    good = [t for t in tries if not any(t[0])]
    _f, _s, d["k"], d["corner"] = min(good, key=lambda t: (DETAIL_COVER_COST * t[1][2] + 1.0 - t[2], t[1])) if good else min(tries, key=lambda t: t[1])


HIDDEN_MIN, HIDDEN_SHARE = int(limits.get("points_hidden_min")), limits.get("points_hidden_share_min")
SAID_AS = {"legend": "the legend", "inset": "the locator", "title": "the title", "data_table": "the table", "north": "the north arrow", "scale": "the scale bar", "logo": "the logo"}


def points_hidden(plan, placed: dict) -> list[tuple[str, dict]]:
    """[(words, detail)] of each layer of the map's own points of which some lie under a box on the map: seven stations of a line stood under the key and the
    locator, and nothing said so. A few of thousands are not told."""
    out = []
    for l in plan.layers:
        marks = (getattr(plan, "_obstacles_by_layer", None) or {}).get(l.id) or []
        if l.role in ("context", "labels") or l.kind != "point" or not marks:
            continue
        under: dict[str, int] = {}
        for r in marks:
            x, y = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            on = next((k for k, v in placed.items() if k in SAID_AS and v["rect"].x0 <= x <= v["rect"].x1 and v["rect"].y0 <= y <= v["rect"].y1), None)
            if on:
                under[on] = under.get(on, 0) + 1
        n = sum(under.values())
        if n >= HIDDEN_MIN and n >= HIDDEN_SHARE * len(marks):
            where = " and ".join(SAID_AS[k] for k in sorted(under, key=lambda k: -under[k]))
            out.append((f"{n} of the {len(marks)} points of '{l.id}' on the sheet lie under {where}, where nobody sees them: give the map more room (extent.padding_pct), or the box "
                        "another corner (its position under elements)", {"layer": l.id, "hidden": n, "of": len(marks), "under": under}))
    return out
