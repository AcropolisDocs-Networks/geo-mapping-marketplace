"""rules: what each check advises, where it is valid, and which one speaks when two disagree (data/rules.yaml).

    load()                       the records: {id: {media, advises, person, yields_to, mode}}
    off(medium)                  the checks that are not valid on a medium ("web": those measured on a printed sheet)
    settle(findings)             (kept, {count, ids, why} or None): of two findings on one layer whose advice is opposite only the one that speaks,
                                 and a rule on trial raised as an INFO

A BLOCK is never left out and never lowered.
"""
from __future__ import annotations

import re
from functools import lru_cache

import gmap_common as gc

LAYER = re.compile(r"\blayers? '([^']+)'|\blabels for '([^']+)'|\braster '([^']+)'")


@lru_cache(maxsize=1)
def load() -> dict:
    return gc.load_yaml(gc.plugin_root() / "data" / "rules.yaml")["rules"]


def off(medium: str) -> frozenset:
    return frozenset(i for i, r in load().items() if r.get("media") and medium not in r["media"])


def layers_of(f: dict) -> set:
    """The layers a finding is about: its detail says so, or its words do; none for one about the whole map."""
    d = f.get("detail") if isinstance(f.get("detail"), dict) else {}
    said = d.get("layer") or f.get("layer") or d.get("layers")
    if said:
        return {str(x) for x in (said if isinstance(said, (list, tuple, set)) else [said])}
    return {a or b or c for a, b, c in LAYER.findall(str(f.get("message") or ""))}


def settle(findings: list[dict]) -> tuple[list[dict], dict | None]:
    book, gone, out = load(), [], []
    speaks: dict[str, list] = {}
    for f in findings:
        speaks.setdefault(f["id"], []).append(layers_of(f))
    for f in findings:
        r = book.get(f["id"]) or {}
        if f.get("severity") != "BLOCK" and r.get("yields_to"):
            mine = layers_of(f)
            over = next((i for i in r["yields_to"] if any(not mine or mine & theirs for theirs in speaks.get(i, []))), None)
            if over:
                gone.append((f["id"], over))
                continue
        out.append({**f, "severity": "INFO"} if r.get("mode") == "note" and f.get("severity") == "WARN" else f)
    if not gone:
        return out, None
    return out, {"count": len(gone), "ids": sorted({a for a, _b in gone}), "why": "; ".join(sorted({f"{b} speaks in place of {a}" for a, b in gone}))}
