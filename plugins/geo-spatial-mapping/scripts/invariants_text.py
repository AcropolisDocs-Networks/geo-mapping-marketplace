"""invariants_text: what holds for the words of every surface and for a page in use (docs/spec-fix-the-class-2026-12-24.md 5.3).

    title(part)       601: the title and subtitle drawn are the MapSpec's
    numbers(part)     602: each number in the map's words is one its data gives (display.text)
    in_use(part)      701 the ground of a page at its opening view and two closer zooms; 702 what a click on a feature answers
"""
from __future__ import annotations

import re

import limits
from display import text
from invariants import finding

WRONG = limits.get("page_ground_wrong_share")
RAW = re.compile(r"\b(undefined|null|nan|none|\[object)\b", re.I)
COLUMN = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)+$|^[A-Z0-9]+(_[A-Z0-9]+)+$")


def _title(asked, drawn, on: str) -> list[dict]:
    have, out = text.folded(" ".join(str(x) for x in drawn)), []
    for name, want in zip(("title", "subtitle"), asked, strict=True):
        if want and have and text.folded(want) not in have:
            out.append(finding("MAP-INV-601", f"{on}: the {name} drawn is not the MapSpec's, '{want}'", {"drawn": list(drawn)}))
    return out


def title(part: dict) -> list[dict]:
    t = part.get("title") or {}
    if not t.get("asked"):
        return []
    if part.get("seen"):
        return [f for s in part["seen"] if (s.get("state") or {}).get("title") for f in _title(t["asked"], s["state"]["title"], f"page, {s.get('size')}")]
    return _title(t["asked"], t.get("drawn") or [], part["surface"])


def numbers(part: dict) -> list[dict]:
    got = part.get("numbers")
    return [finding("MAP-INV-602", f"{part['surface']}: the map's data gives none of these numbers of its words: {', '.join(got)}", {"numbers": got})] if got else []


def in_use(part: dict) -> list[dict]:
    out = []
    for g in part.get("ground_drawn") or []:
        if g["of"] and len(g["wrong"]) > WRONG * g["of"]:
            out.append(finding("MAP-INV-701", f"page: at zoom {g['zoom']} land and water are drawn wrong at {len(g['wrong'])} of {g['of']} points", {"at": g["wrong"][:12]}))
    for a in part.get("popups") or []:
        words = [w.strip() for w in a.get("words") or []]
        bad = [w for w in words if RAW.fullmatch(w) or COLUMN.match(w)]
        if bad or not any(words):
            out.append(finding("MAP-INV-702", f"page: a click on layer '{a['layer']}' answers with " + (f"raw words: {', '.join(bad[:4])}" if bad else "nothing"), {"layer": a["layer"], "words": words}))
    return out


def of_part(part: dict) -> list[dict]:
    return title(part) + numbers(part) + in_use(part)
