#!/usr/bin/env python3
"""resolve: what the words of an ask mean: its places and its needs, from an index and never by a guess (specification 5.5).

    resolve.py place "Paris, Texas" [--with "the rest of the ask"]     the place, or the three nearest when no place of the name leads
    resolve.py need "median age by ZIP code" [--in "Massachusetts"]    the theme, the unit, and the sources in the order to take them
    resolve.py misses [--job DIR]                                      what was not sure, in this job or in every one of this folder

In code: place(text, around), need(text, place), sources(theme, asked, frame). Each answer says whether it is `sure`; under the confidence limits of
data/limits.yaml it is not, and carries the three nearest instead. Every miss and every unsure answer is written to resolver_misses.jsonl in the
job (miss_log), and tools/issues.py misses rolls the logs up: a miss is closed by data (a synonym in library/themes.yaml, a row in
data/gazetteer-more.yaml), not by code. Places are resolve_places.py's, needs resolve_needs.py's, spelling resolve_text.py's.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resolve_needs  # noqa: E402
import resolve_places  # noqa: E402

LOG = "resolver_misses.jsonl"
_LOG_DIR: list[Path] = []          # the job a command works on, set once by miss_log(); without one a miss is only said


def miss_log(folder: Path | None) -> None:
    """The job whose folder takes the misses from here on (gmap.py sets it), or None for none."""
    _LOG_DIR[:] = [Path(folder)] if folder else []


def _note(kind: str, ans: dict, more: dict) -> dict:
    """Write an answer that is not sure to the job's log, once for the same words; the answer goes on unchanged."""
    if ans.get("sure") or not _LOG_DIR or not ans.get("asked"):
        return ans
    row = {"kind": kind, "asked": ans["asked"], **{k: v for k, v in more.items() if v}, "confidence": ans.get("confidence", 0.0), "why": ans.get("why"),
           "near": [n.get("label") or n.get("theme") for n in ans.get("near") or []]}
    p = _LOG_DIR[0] / LOG
    try:
        have = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []
        if not any(h.get("kind") == kind and h.get("asked") == row["asked"] and h.get("near") == row["near"] for h in have):
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": dt.date.today().isoformat(), **row}, ensure_ascii=False) + "\n")
    except (OSError, ValueError):
        pass                                              # a log that cannot be written stops no map
    return ans


def place(text: str, around: str = "", *, base: Path | None = None) -> dict:
    """The place a name means (resolve_places.find), its miss logged."""
    return _note("place", resolve_places.find(text, around, base=base), {"around": " ".join(str(around).split())[:200]})


def need(text: str, where: dict | None = None) -> dict:
    """What a need's words mean (resolve_needs.need) in a place: `where` is an answer of place(); its miss logged."""
    w = where or {}
    areas = w.get("areas") or [x for x in [w.get("code") if w.get("kind") == "admin1" else w.get("a1")] if x]
    return _note("need", resolve_needs.need(text, country=w.get("cc") or None, areas=areas), {"place": w.get("label")})


def sources(theme: str, asked: list, cands: list[dict], entries: dict, frame: dict, *, area: str | None = None, keys_ready=None,
            computer_linked: bool = True) -> list[dict]:
    """A theme's candidates in the order to take them for a frame (resolve_needs.rank)."""
    return resolve_needs.rank(cands, entries, frame, theme=theme, asked=asked, area=area, keys_ready=keys_ready, computer_linked=computer_linked)


def read_misses(folder: Path) -> list[dict]:
    """The rows of every miss log under a folder, each with the job it came from."""
    out = []
    for p in sorted(Path(folder).rglob(LOG)):
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append({**json.loads(line), "job": p.parent.name})
            except ValueError:
                continue
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("place", help="the place a name means")
    p.add_argument("text")
    p.add_argument("--with", dest="around", default="", help="the rest of the ask: other places it names decide between two of one name")
    n = sub.add_parser("need", help="the theme a need's words mean, and its sources")
    n.add_argument("text")
    n.add_argument("--in", dest="where", default="", help="the place the map is of")
    m = sub.add_parser("misses", help="what the resolver was not sure of")
    m.add_argument("--job", default="")
    a = ap.parse_args(argv)
    if a.cmd == "place":
        ans = place(a.text, a.around)
    elif a.cmd == "need":
        ans = need(a.text, resolve_places.find(a.where) if a.where else None)
    else:
        import gmap_common as gc
        ans = {"sure": True, "misses": read_misses(Path(a.job) if a.job else gc.workdir())}
    print(json.dumps(ans, indent=2, ensure_ascii=False))
    return 0 if ans["sure"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
