#!/usr/bin/env python3
"""lineage: which files a data file was made from, kept beside the jobs (5.22.0, run day 4, items 10 and 11; run day 3, items 7 to 9).

A file made outside a job's own steps (geo_convert.py, `ref_fetch.py read`) left no word of what it was made from, so `gmap.py data derive`
said "Derived (count_in) from bg_boulder.gpkg" and "as its sources", compose drew the 50,000-row take and the raw CSV it was converted from
beside the result, and the library county layer the result was made from stayed on the map. Each such tool now notes one line in
<workdir>/lineage.jsonl: {out, inputs, tool, at}; an input is a path, or `ref:<library entry id>` for a library entry's own data.

    lineage.note(out, inputs, tool)      after a file is written (never raises)
    lineage.ancestors(path)              every input it was made from, through earlier lines (paths normalised; ref: ids as they are)
Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

MAX_LINES = 5000
MAX_DEPTH = 8


def _file() -> Path:
    import gmap_common as gc
    return gc.workdir() / "lineage.jsonl"


def norm(p) -> str:
    s = str(p)
    if s.startswith("ref:"):
        return s
    try:
        s = str(Path(s).expanduser().resolve())
    except OSError:
        pass
    return os.path.normcase(s)


def note(out, inputs, tool: str) -> None:
    """One line: `out` was made from `inputs` by `tool`. A help, so it never stops the tool that wrote the file."""
    try:
        ins = [norm(i) for i in inputs or [] if i]
        if not ins:
            return
        p = _file()
        p.parent.mkdir(parents=True, exist_ok=True)
        row = {"out": norm(out), "inputs": ins, "tool": tool, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _files_near(paths) -> list[Path]:
    """5.23.3 (run day 9, item 26): the lineage files of the work folders beside these files (a file converted in another folder, e.g. the
    item's data folder, noted its lineage there, so the job's compose drew the clipped copy beside the file it was cut from)."""
    out: list[Path] = []
    for p in paths or []:
        try:
            d = Path(str(p)).expanduser().resolve().parent
        except OSError:
            continue
        for q in (d, *list(d.parents)[:3]):
            f = q / ".geo-mapping" / "lineage.jsonl"
            if f.is_file() and f not in out:
                out.append(f)
    return out


def rows(near=None) -> list[dict]:
    """The lineage lines of the work folder, and (5.23.3) of the work folders beside the files in `near`."""
    files = [_file()]
    for f in _files_near(near):
        if f not in files:
            files.append(f)
    out = []
    for fp in files:
        try:
            lines = fp.read_text(encoding="utf-8").splitlines()[-MAX_LINES:]
        except OSError:
            continue
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("out") and isinstance(r.get("inputs"), list):
                out.append(r)
    return out


def parents(path, table: list[dict] | None = None) -> list[str]:
    """The inputs of the newest line that wrote `path` (a file written again is made from what the newest write read)."""
    want = norm(path)
    for r in reversed(table if table is not None else rows()):
        if r["out"] == want:
            return [str(x) for x in r["inputs"]]
    return []


def ancestors(path, table: list[dict] | None = None) -> list[str]:
    """Every input `path` was made from, nearest first, through the lines (at most MAX_DEPTH steps back)."""
    t = table if table is not None else rows()
    seen: list[str] = []
    frontier = [norm(path)]
    for _ in range(MAX_DEPTH):
        nxt = []
        for p in frontier:
            for q in parents(p, t):
                if q not in seen and q != norm(path):
                    seen.append(q)
                    nxt.append(q)
        if not nxt:
            break
        frontier = nxt
    return seen
