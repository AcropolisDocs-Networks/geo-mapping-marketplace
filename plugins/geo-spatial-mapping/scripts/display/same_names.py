"""The names of a sheet's panels that show one frame: a reader compares the panels, so what is named on one of them is named on all.

  alike(svgs)    the same drawings with the names taken out that are not on every one of them, and what was taken out
"""
from __future__ import annotations

import limits
from display import drawn
from display import names as dn

NS = "{http://www.w3.org/2000/svg}"
LEFT_OUT_MAX = limits.get("panel_names_left_out_share_max")   # where the panels name such different places that more than this share would go, they are left as they are


def _said(el) -> str | None:
    """The name an element of the names group writes, None for a dot or a line."""
    if drawn.LINE_LABEL in (el.get("class") or "").split():
        got = drawn.line_name(el)
        return dn.key(got["text"]) if got else None
    if el.get("data-lines"):
        return dn.key(el.get("data-lines"))
    if el.get("data-gm-at"):
        return dn.key(el.get("aria-label") or el.get("data-gm-text") or "")
    if el.tag == f"{NS}text":
        return dn.key("".join(el.itertext()))
    inner = [x for x in el.iter() if x is not el and (x.tag == f"{NS}text" or x.get("data-gm-at"))]
    return _said(inner[0]) if inner else None


def _runs(root) -> list[tuple[str, list]]:
    """[(name, its elements)] of the ground's names in a drawing: the dot before a name and a second line after it go with it."""
    out: list[tuple[str, list]] = []
    for group in root.iter(f"{NS}g"):
        if "gm-names" not in (group.get("class") or "").split():
            continue
        wait: list = []
        for el in group:
            if not isinstance(el.tag, str):
                continue
            said = _said(el)
            if said is None:
                wait.append(el)
            elif out and not wait and (said == out[-1][0] or el.get("data-name") == "place-second"):
                out[-1][1].append(el)                     # the halo under it, or its line in another language
            else:
                out.append((said, [*wait, el]))
                wait = []
    return out


def alike(svgs: list[str]) -> tuple[list[str], list[str]]:
    from lxml import etree
    import map_preview as pv
    roots = [etree.fromstring(s.encode("utf-8"), pv._parser()) for s in svgs]
    runs = [_runs(r) for r in roots]
    sets = [{n for n, _els in r} for r in runs]
    every = set.intersection(*sets) if sets else set()
    gone = set.union(*sets) - every if sets else set()
    if not gone or any(len(s - every) > LEFT_OUT_MAX * len(s) for s in sets):
        return svgs, []
    for run in runs:
        for name, els in run:
            if name in gone:
                for el in els:
                    el.getparent().remove(el)
    return [etree.tostring(r, encoding="unicode") if s - every else svg for r, s, svg in zip(roots, sets, svgs, strict=True)], sorted(gone)
