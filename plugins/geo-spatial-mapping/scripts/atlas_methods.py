"""atlas_methods: one methods page for a set of maps made from one design (an atlas, a time series).

Each page of an atlas is built with its own data, so its methods differ: the rows it holds, the filter that picked them. The page beside the
set describes the set: what every page did is said once, and what each page did with its own value is said with the values.

    over(pages)      pages: [(what the page shows, its methods)] -> one methods object of the same shape
"""
from __future__ import annotations

import difflib
import hashlib
from pathlib import Path

import limits


def over(pages: list[tuple[str, dict]], spec: Path | None = None) -> dict:
    """`spec` is the set's own MapSpec: its fingerprint is the one that makes the set again, not a page's."""
    pages = [(str(name), m) for name, m in pages if m]
    if len(pages) < 2:
        return pages[0][1] if pages else {}
    first = pages[0][1]
    out = {**first, "layers": [_layer(ly, [(n, _same(m, ly)) for n, m in pages]) for ly in _every_layer(pages)], "projection": _projection(pages),
           "notes": _lines([(n, m.get("notes") or []) for n, m in pages]), "attribution": _union(m.get("attribution") or [] for _n, m in pages)}
    if len({m.get("title") for _n, m in pages}) > 1:
        out["title"] = f"{first.get('title')}, and {len(pages) - 1} more pages"
    if spec is not None:
        out["reproducibility"] = {**(first.get("reproducibility") or {}), "mapspec_sha256": hashlib.sha256(Path(spec).read_bytes()).hexdigest()}
    return out


def _projection(pages) -> dict:
    """The projection of the set: one where every page has the same, else each with its pages."""
    each: dict = {}
    for n, m in pages:
        p = m.get("projection") or {}
        each.setdefault(p.get("code"), []).append((n, p))
    if len(each) == 1:
        p = pages[0][1].get("projection") or {}
        return {**p, "why": (_lines([(n, [q["why"]] if q.get("why") else []) for n, q in next(iter(each.values()))]) or [None])[0]} if p else p
    return {"name": "Each page in the projection chosen for its own area", "code": "; ".join(f"{ps[0][1].get('name')}, {code}, on {_named([n for n, _p in ps])}" for code, ps in each.items()),
            "equal_area": all(p.get("equal_area") for ps in each.values() for _n, p in ps), "why": None}


def _every_layer(pages) -> list[dict]:
    seen: dict = {}
    for _n, m in pages:
        for ly in m.get("layers") or []:
            seen.setdefault(ly["layer"], ly)
    return list(seen.values())


def _same(m: dict, ly: dict) -> dict | None:
    return next((x for x in m.get("layers") or [] if x["layer"] == ly["layer"]), None)


def _layer(ly: dict, on: list) -> dict:
    here = [(n, x) for n, x in on if x is not None]
    rows = [x.get("rows") for _n, x in here]
    out = {**ly, "rows": rows[0] if len(set(rows)) == 1 else _range(rows)}
    dates = sorted({str(x.get("date")) for _n, x in here if x.get("date")})
    if len(dates) > 1:
        out["date"] = f"{dates[0]} to {dates[-1]}"
    if any(x.get("steps") for _n, x in here):
        out["steps"] = _lines([(n, x.get("steps") or []) for n, x in here])
    return out


def _range(rows: list) -> str:
    nums = [r for r in rows if isinstance(r, (int, float))]
    return f"{min(nums):,} to {max(nums):,} a page, {sum(nums):,} on {len(rows)} pages" if len(nums) == len(rows) else ", ".join(map(str, rows))


def _union(lists) -> list:
    return list(dict.fromkeys(x for each in lists for x in each))


def _lines(on: list[tuple[str, list]]) -> list[str]:
    """The lines of every page: one said the same everywhere once; one whose words are those of another page but for a value, once with the values
    of the pages; one that some pages have, with the pages that have it."""
    groups: list[dict] = []
    shown = int(limits.get("pages_named_max"))
    for name, lines in on:
        used = set()
        for ln in map(str, lines):
            g = next((g for i, g in enumerate(groups) if i not in used and _alike(g["said"][0][1], ln)), None)
            if g is None:
                g = {"said": []}
                groups.append(g)
            used.add(groups.index(g))
            g["said"].append((name, ln))
    out = []
    for g in groups:
        texts: dict = {}
        for n, t in g["said"]:
            texts.setdefault(t, []).append(n)
        if len(texts) == 1:
            out.append(g["said"][0][1] + ("" if len(g["said"]) == len(on) else f" (on {_named([n for n, _t in g['said']])})"))
        else:
            rest = sum(len(ns) for ns in list(texts.values())[shown:])
            out.append("Each page with its own value: " + "; ".join(f"{t} (on {_named(ns)})" for t, ns in list(texts.items())[:shown])
                       + (f"; and {rest} more pages in the same way" if rest else ""))
    return out


def _named(names: list) -> str:
    shown = int(limits.get("pages_named_max"))
    return ("; " if any("," in n for n in names) else ", ").join(names[:shown]) + (f" and {len(names) - shown} more" if len(names) > shown else "")


def _alike(a: str, b: str) -> bool:
    """The same sentence but for its values: the words that are not numbers or names in quotes are the same."""
    if a == b:
        return True
    wa, wb = a.split(), b.split()
    if not wa or not wb:
        return False
    return wa[0] == wb[0] if len(wa) == 1 else difflib.SequenceMatcher(None, wa, wb, autojunk=False).ratio() >= limits.get("same_sentence_min")
