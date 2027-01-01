"""invariants_names: what holds for the names and the layout of every surface (docs/spec-fix-the-class-2026-12-24.md 5.3).

    print_(part)      401 to 406 on a sheet, an atlas page or a video's picture, measured by display.named on the finished drawing
    layout(part)      501 to 504 on the same: what the elements hide of the data and of each other, and where they stand
    page(part)        401, 402, 404 and 406 on a page as opened, from the names it shows (window.__gmap.state())
"""
from __future__ import annotations

import limits
from display import names as dn
from invariants import finding


def _few(names, n: int = 4) -> str:
    names = [str(x) for x in names]
    return ", ".join(names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


def print_(part: dict) -> list[dict]:
    nm, on, out = part.get("names") or {}, part["surface"], []
    if nm.get("twice"):
        out.append(finding("MAP-INV-401", f"{on}: a place is named twice: {_few(' / '.join(p) for p in nm['twice'])}", {"names": nm["twice"]}))
    missing = [m for m in nm.get("missing") or [] if not _titled(m, part.get("title"))]
    if missing:
        out.append(finding("MAP-INV-402", f"{on}: the capital, seat or largest places of what the map shows are not named: {_few(missing)}", {"names": missing}))
    hit = [*(f"{a} over {b}" for a, b in nm.get("over") or []), *(f"{a} under the {b}" for a, b in nm.get("under") or []), *(f"{a} at the edge" for a in nm.get("cut") or [])]
    if hit:
        out.append(finding("MAP-INV-403", f"{on}: names that cannot be read whole: {_few(hit)}", {"names": hit}))
    out += _outside(on, *(nm.get("outside") or (0, 0)))
    if nm.get("faint"):
        out.append(finding("MAP-INV-405", f"{on}: names too close to the colour under them: {_few(a for a, _c in nm['faint'])}", {"names": nm["faint"]}))
    return out + _asked(nm, on)


def _outside(on: str, away: int, of: int) -> list[dict]:
    if away <= limits.get("names_outside_min") or away <= limits.get("names_outside_share") * of + 1:
        return []
    return [finding("MAP-INV-404", f"{on}: {away} of its {of} place names lie outside what the map shows", {"outside": away, "of": of})]


def _asked(nm: dict, on: str) -> list[dict]:
    out = []
    if nm.get("added_missing"):
        out.append(finding("MAP-INV-406", f"{on}: names asked for are not on it: {_few(nm['added_missing'])}", {"names": nm["added_missing"]}))
    if nm.get("said_missing"):
        out.append(finding("MAP-INV-406", f"{on}: the message names {_few(nm['said_missing'])}, and the map does not; names: {{add: [...]}} puts a name on it", {"names": nm["said_missing"]}))
    if nm.get("left_out_shown"):
        out.append(finding("MAP-INV-406", f"{on}: names to leave out are on it: {_few(nm['left_out_shown'])}", {"names": nm["left_out_shown"]}))
    return out


def _titled(name: str, title) -> bool:
    """Whether the map's own title says the place: a map called so needs no second Montréal among its stations."""
    return f" {dn.key(name)} " in f" {dn.key(' '.join(str(t) for v in (title.values() if isinstance(title, dict) else [title or '']) for t in (v if isinstance(v, (list, tuple)) else [v])))} "


def page(part: dict) -> list[dict]:
    out, nm = _asked(part.get("names") or {}, "page"), part.get("names") or {}
    for s in part.get("seen") or []:
        got = (s.get("state") or {}).get("names")
        if not got:
            continue
        on = f"page, {s.get('size')}"
        places = [g for g in got if g.get("place")]
        twice = [[a["t"], b["t"]] for i, a in enumerate(places) for b in places[i + 1:] if not dn.junk(a["t"]) and dn.same_place(a["t"], b["t"]) and abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]) < NEAR_PX]
        if twice:
            out.append(finding("MAP-INV-401", f"{on}: a place is named twice: {_few(' / '.join(p) for p in twice)}", {"names": twice}))
        view = (s.get("state") or {}).get("must")
        missing = [m for m in (nm.get("must") or [] if view is None else view) if not _titled(m, part.get("title")) and not any(dn.same_place(m, g["t"]) for g in got)]
        if missing:
            out.append(finding("MAP-INV-402", f"{on}: the capital, seat or largest places of what the page shows are not named as it opens: {_few(missing)}", {"names": missing}))
        out += _outside(on, sum(1 for g in places if g.get("out")), len(places))
    return out


NEAR_PX = int(limits.get("page_same_name_near_max"))


def layout(part: dict) -> list[dict]:
    pl, on, out = part.get("placed") or {}, part["surface"], []
    hides = {k: v for k, v in (pl.get("hides") or {}).items() if v}
    if hides:
        out.append(finding("MAP-INV-501", f"{on}: " + "; ".join(f"the {k} hides {n} whole {'piece' if n == 1 else 'pieces'} of the data" for k, n in hides.items()), {"hides": hides}))
    if pl.get("meet"):
        out.append(finding("MAP-INV-502", f"{on}: elements lie over each other: {_few(' and '.join(p) for p in pl['meet'])}", {"pairs": pl["meet"]}))
    if pl.get("out"):
        out.append(finding("MAP-INV-503", f"{on}: outside the map's border: {_few(pl['out'])}", {"elements": pl["out"]}))
    if pl.get("moved"):
        out.append(finding("MAP-INV-504", f"{on}: away from their places without a reason: {_few(pl['moved'])}", {"elements": pl["moved"]}))
    return out


def of_part(part: dict) -> list[dict]:
    return page(part) if part.get("seen") else print_(part) + layout(part)
