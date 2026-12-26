#!/usr/bin/env python3
"""limits: the measured limits, read from one file (5.24.0; docs/spec-one-contract-2026-12-09.md 4.4 and W5; audits L-13, RUB-11).

    limits.get(name, medium="print")     one limit for a medium: the smallest text in points, a contrast ratio, a colour distance
    limits.for_medium(medium)            every limit for a medium, {name: value}
    limits.about(name)                   what a limit is: {says, unit, side, rule, ...}
    limits.medium_of(template_kind=, kind=)   the medium a deliverable is held to: a page is web, a video is video, slides are slide,
                                         a map is its template's kind (print, slide, social)
    limits.reading_lines(medium)         the lines a draft's and a finished map's readings are held to, {reading: (op, value)}
    limits.line(name, medium)            a limit in words for a message ("6 pt", "4.5:1", "delta E 10")

    limits.py show [--medium M] [--json]     the limits, for a person
    limits.py check [--strict]               validates data/limits.yaml and compares the code constants it names

The file is data/limits.yaml. A lint, a generator or a reading that needs one of these numbers asks here; it never writes the number
itself. Reads no network, writes nothing.
"""
from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILE = HERE.parent / "data" / "limits.yaml"
UNITS = ("pt", "px", "mm", "deg", "km", "km2", "ratio", "share", "times", "count", "people", "year", "seconds", "mb", "delta_e", "delta_l", "percent")
SIDES = ("min", "max")
DEFAULT_MEDIUM = "print"

_CACHE: dict = {}


class LimitError(KeyError):
    """A limit or a medium the file does not name."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def load(path: Path | None = None) -> dict:
    """The file as written: {limits_version, media, limits}. Read once."""
    key = str(path or FILE)
    if key not in _CACHE:
        import yaml
        _CACHE[key] = yaml.safe_load(Path(key).read_text(encoding="utf-8")) or {}
    return _CACHE[key]


def media() -> tuple[str, ...]:
    return tuple(load().get("media") or (DEFAULT_MEDIUM,))


def names() -> list[str]:
    return list(load().get("limits") or {})


def about(name: str) -> dict:
    row = (load().get("limits") or {}).get(name)
    if not isinstance(row, dict):
        raise LimitError(f"'{name}' is not a limit in data/limits.yaml; one of: {', '.join(names())}")
    return row


def _value(row: dict, medium: str):
    by = row.get("by_medium") or {}
    if medium in by:
        return by[medium]
    if "value" in row:
        return row["value"]
    return by.get(DEFAULT_MEDIUM)


def get(name: str, medium: str = DEFAULT_MEDIUM) -> float:
    """One limit for a medium; a count is a whole number, so it can take a step of a ramp or a place in a list. A medium the file does not name (a data export, a template kind added later) is held to print's."""
    row = about(name)
    v = _value(row, medium if medium in media() else DEFAULT_MEDIUM)
    if v is None:
        raise LimitError(f"'{name}' has no value for {medium} in data/limits.yaml")
    return int(v) if row.get("unit") == "count" and float(v).is_integer() else float(v)


def for_medium(medium: str = DEFAULT_MEDIUM) -> dict:
    """Every limit for one medium: {name: value}."""
    return {n: get(n, medium) for n in names()}


def medium_of(template_kind: str | None = None, kind: str | None = None) -> str:
    """The medium a deliverable is held to. `kind` is a deliverable kind (data/deliverables.yaml): a page is web, a video is video, slides are
    slide, a carousel is social; a map, a sheet, an atlas and an export are their template's kind (print, slide, social)."""
    k = str(kind or "")
    if k in ("web", "cube", "story.page"):
        return "web"
    if k.startswith("video."):
        return "video"
    if k == "slides":
        return "slide"
    if k == "story.carousel":
        return "social"
    t = str(template_kind or DEFAULT_MEDIUM)
    return t if t in media() else DEFAULT_MEDIUM


def reading_lines(medium: str = DEFAULT_MEDIUM, *, palette_kind: str | None = None, fit_cover_pct: float | None = None) -> dict:
    """The lines the readings of a draft and of a finished map are held to: {reading: (">=" or "<=", value)}, from the limits that name
    a `reading`, for this medium. They are the build's own numbers, so a reading is flagged where the build's rule would be, and nowhere
    else (audit RUB-11: the readings held every medium to 6 pt, 3:1 and delta E 10 while the build asked 10 pt of a slide, 4.5:1, and 5
    of a ramp). `palette_kind` "categorical" holds the legend's colours to the categorical distance; `fit_cover_pct` is the map's own
    `extent.fit_cover_pct` when its MapSpec sets one."""
    out: dict = {}
    rows = [(n, about(n)) for n in names() if about(n).get("reading")]
    for want in (None, palette_kind):
        for n, row in rows:
            if row.get("reading_for") != want or (want is None and row.get("reading_for")):
                continue
            v = get(n, medium)
            if fit_cover_pct is not None and n == "furniture_cover_max_pct":
                v = float(fit_cover_pct)
            out[str(row["reading"])] = (">=" if row.get("side") == "min" else "<=", round(v * float(row.get("reading_scale") or 1.0), 6))
    return out


def line(name: str, medium: str = DEFAULT_MEDIUM) -> str:
    """A limit in words for a message: `6 pt`, `4.5:1`, `delta E 10`, `5%`."""
    v, unit = get(name, medium), about(name).get("unit")
    return {"pt": f"{v:g} pt", "px": f"{v:g} px", "mm": f"{v:g} mm", "share": f"{v:.0%}", "ratio": f"{v:g}:1", "delta_e": f"delta E {v:g}", "delta_l": f"{v:g} L*",
            "percent": f"{v:g}%", "deg": f"{v:g}\N{DEGREE SIGN}", "count": f"{v:,.0f}", "seconds": f"{v:g} s", "mb": f"{v:g} MB"}.get(str(unit), f"{v:g}")


# ---------------------------------------------------------------------------------------------------------------- check
_REF = re.compile(r"^([a-z_0-9]+)\.([A-Za-z_0-9]+)(?:\[([a-z_0-9]+)\])?$")


def _constant(ref: str):
    """The value of `module.NAME` or `module.NAME[key]` in the plugin's own code."""
    m = _REF.match(ref)
    if not m:
        raise ValueError(f"'{ref}' is not module.NAME or module.NAME[key]")
    for d in (HERE, HERE.parent / "lints"):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    v = getattr(importlib.import_module(m.group(1)), m.group(2))
    return v[m.group(3)] if m.group(3) else v


def _expected(name: str, ref: str) -> float:
    """What a constant should be: the limit for the medium its key names (`layout.MIN_FONT_PT[slide]`), else for print."""
    m = _REF.match(ref)
    key = m.group(3) if m else None
    return get(name, key if key in media() else DEFAULT_MEDIUM)


def check(strict: bool = False) -> dict:
    """-> {ok, problems: [..], copies: [..]}. A problem: the file is malformed, or a constant under `read_by` does not equal the file.
    A copy: a constant under `copies` (code that still states the number itself), with whether it agrees; with `strict`, a copy that
    differs is a problem."""
    doc = load()
    probs: list[str] = []
    copies: list[dict] = []
    md = doc.get("media")
    if not isinstance(md, list) or DEFAULT_MEDIUM not in (md or []):
        probs.append("media: a list that holds 'print' is needed")
    if not isinstance(doc.get("limits"), dict) or not doc.get("limits"):
        probs.append("limits: no limit is stated")
    for name, row in (doc.get("limits") or {}).items():
        if not isinstance(row, dict):
            probs.append(f"{name}: not a mapping")
            continue
        if not str(row.get("says") or "").strip():
            probs.append(f"{name}: says is missing (what the limit is)")
        if row.get("unit") not in UNITS:
            probs.append(f"{name}: unit '{row.get('unit')}' is not one of {', '.join(UNITS)}")
        if row.get("side") not in SIDES:
            probs.append(f"{name}: side '{row.get('side')}' is not min or max")
        by = row.get("by_medium") or {}
        for m_ in by:
            if m_ not in (md or []):
                probs.append(f"{name}: by_medium names '{m_}', which is not a medium")
        for m_ in md or []:
            v = _value(row, m_)
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                probs.append(f"{name}: no number for {m_}")
        for ref in row.get("read_by") or []:
            try:
                got, want = float(_constant(ref)), _expected(name, ref)
            except Exception as ex:  # noqa: BLE001 - a name that is not there is the problem to say
                probs.append(f"{name}: read_by {ref} cannot be read ({type(ex).__name__}: {str(ex)[:80]})")
                continue
            if abs(got - want) > 1e-9:
                probs.append(f"{name}: {ref} is {got:g}, the file says {want:g}")
        for ref in row.get("copies") or []:
            try:
                got, want = float(_constant(ref)), _expected(name, ref)
            except Exception as ex:  # noqa: BLE001
                copies.append({"limit": name, "constant": ref, "agrees": None, "note": f"cannot be read ({type(ex).__name__})"})
                continue
            agrees = abs(got - want) <= 1e-9
            copies.append({"limit": name, "constant": ref, "agrees": agrees, "code": got, "file": want})
            if strict and not agrees:
                probs.append(f"{name}: the copy {ref} is {got:g}, the file says {want:g}")
    return {"ok": not probs, "problems": probs, "copies": copies}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="op", required=True)
    s = sub.add_parser("show", help="the limits, one line each")
    s.add_argument("--medium", default=DEFAULT_MEDIUM, help="print (the default), slide, social, web or video")
    s.add_argument("--json", action="store_true", help="as JSON: {name: value}")
    c = sub.add_parser("check", help="validate data/limits.yaml and compare the code constants it names")
    c.add_argument("--strict", action="store_true", help="also fail when code that still holds its own copy of a number differs from the file")
    a = ap.parse_args(argv)
    if a.op == "show":
        if a.medium not in media():
            print(f"limits: '{a.medium}' is not a medium; one of: {', '.join(media())}", file=sys.stderr)
            return 2
        if a.json:
            print(json.dumps(for_medium(a.medium), indent=2))
            return 0
        for n in names():
            row = about(n)
            print(f"{n:<26} {line(n, a.medium):<14} {'at least' if row.get('side') == 'min' else 'at most'}; {row.get('says')}" + (f" ({row['rule']})" if row.get('rule') else ""))
        return 0
    r = check(strict=a.strict)
    for p in r["problems"]:
        print(f"problem: {p}")
    for cpy in r["copies"]:
        if cpy["agrees"] is False:
            print(f"copy differs: {cpy['constant']} is {cpy['code']:g}, the file says {cpy['file']:g} ({cpy['limit']})")
        elif cpy["agrees"] is None:
            print(f"copy not read: {cpy['constant']} ({cpy['note']})")
    n_diff = sum(1 for cpy in r["copies"] if cpy["agrees"] is False)
    print(f"limits: {len(names())} limit(s), {len(r['problems'])} problem(s), {len(r['copies'])} cop(ies) in code, {n_diff} of them differ")
    return 0 if r["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
