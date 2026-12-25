"""display.visibility: which layers a surface shows (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.2, class hidden-layer).

One fact a layer, read by the key, the credits, the names and the popups, so that none of them speaks of a layer the reader cannot see.

    layers(plan)            each layer: {id, title, role, print, page, zoom, chapters}. `print` and `page` say whether the sheet draws it and
                            whether the page opens with it; `zoom` is the range a page shows it in; `chapters` the chapters that show it
    unseen(defs, shown)     of a page's layers, those a view with the layer set `shown` leaves out (a chapter's, a video's beat): the
                            context and relief layers stay whatever the set says, as the page's own setLayers leaves them
    seen_in(defs, sets)     the layers at least one of several sets shows: what a whole video draws
    key(blocks, out)        the key's blocks without those of the layers in `out`; a block of no layer stays

The page applies the same rule as the reader switches layers and zooms (assets/web/page.js, `miniKey` and `legendFor`).
"""
from __future__ import annotations

BACKDROP = ("context", "hillshade")            # drawn under the data in every view


def layers(plan) -> list[dict]:
    """Each layer of the plan and where it is seen."""
    chapters = [c for c in (((plan.spec.get("webmap") or {}).get("story") or {}).get("chapters") or []) if isinstance(c, dict)]
    out = []
    for l in plan.layers:
        spec = l.spec or {}
        on = spec.get("visible", True) is not False
        row = {"id": str(l.id), "title": str(l.title or l.id), "role": str(l.role or ""), "print": bool(on and getattr(l, "draw", True) is not False), "page": on}
        rng = {k: float(v) for k, v in (spec.get("zoom_range") or {}).items() if k in ("min", "max") and v is not None}
        if rng:
            row["zoom"] = rng
        if any(c.get("layers") is not None for c in chapters) and l.role not in BACKDROP:
            row["chapters"] = [i + 1 for i, c in enumerate(chapters) if (on if c.get("layers") is None else str(l.id) in [str(x) for x in c["layers"]])]
        out.append(row)
    return out


def _data(defs) -> list[str]:
    return [str(d["id"]) for d in defs or [] if not d.get("context") and d.get("role") not in BACKDROP]


def unseen(defs, shown) -> set[str]:
    return set() if shown is None else set(_data(defs)) - {str(x) for x in shown}


def seen_in(defs, sets) -> set[str]:
    out: set[str] = set()
    for s in sets:
        out |= {str(d["id"]) for d in defs or []} - unseen(defs, s)
    return out


def key(blocks, out) -> list[dict]:
    return [b for b in blocks or [] if isinstance(b, dict) and str(b.get("layer") or "") not in out]
