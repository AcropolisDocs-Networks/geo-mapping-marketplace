#!/usr/bin/env python3
"""handoff_check: before a map file is handed to the person, say whether it has a build record (5.20.0, audit A10).

A map is handed over by sending a file (SendUserFile) or writing it to the person's computer (device_commit_files). This hook reads those
calls only, and only the files among them that are this plugin's maps: a name `<brand>_<id>_<template>_v<YYYYMMDD>[_draft].<png|svg|pdf|html>`
or a sibling `<stem>.provenance.json`. For each one it looks for the build's own record beside it, `<stem>.result.json` (or the same stem
without a _draft or _mute ending): a map with no record was made off the road (a script of the session's own, or a copy of an earlier build),
and one whose record says `blocked: true` was built with a BLOCK finding. Either is named to the session in one line, so it is said when the
map is handed over. It never refuses the call (exit 0 always) and reads no file content beyond the record's `blocked` flag. Reaches no network.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

MAP_NAME = re.compile(r"_v\d{8}(?:_draft|_mute)?\.(?:png|svg|pdf|html)$", re.I)
TOOLS = re.compile(r"(^SendUserFile$|device_commit_files$)")


def _paths(tool_input: dict) -> list[str]:
    out = []
    for f in tool_input.get("files") or []:
        if isinstance(f, str):
            out.append(f)
        elif isinstance(f, dict):
            out += [str(f[k]) for k in ("stagedPath", "devicePath", "path") if f.get(k)]
    return out


def _record(p: Path) -> Path | None:
    stem = re.sub(r"(_draft|_mute)$", "", p.stem)
    for cand in (p.with_name(stem + ".result.json"), p.parent / "out" / (stem + ".result.json")):
        if cand.is_file():
            return cand
    return None


def check(paths: list[str]) -> list[str]:
    lines = []
    for s in paths:
        p = Path(s)
        if not p.is_file() or p.suffix.lower() not in (".png", ".svg", ".pdf", ".html"):
            continue
        ours = bool(MAP_NAME.search(p.name)) or p.with_name(re.sub(r"(_draft|_mute)$", "", p.stem) + ".provenance.json").is_file()
        if not ours:
            continue
        rec = _record(p)
        if rec is None:
            lines.append(f"{p.name}: no build record (result.json) beside it: made off the road or copied without its record; say so when you hand it over")
            continue
        try:
            r = json.loads(rec.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if r.get("blocked"):
            ids = sorted({f.get("id") for f in r.get("findings") or [] if f.get("severity") == "BLOCK"})
            lines.append(f"{p.name}: built with BLOCK finding(s) {', '.join(i for i in ids if i) or ''}; fix them or say so when you hand it over")
    return lines


def handle(event: dict) -> int:
    if not TOOLS.search(str(event.get("tool_name") or "")):
        return 0
    lines = check(_paths(event.get("tool_input") or {}))
    if lines:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "additionalContext": "geo-mapping hand-off check:\n" + "\n".join("- " + x for x in lines)}}))
    return 0


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    return handle(event) if isinstance(event, dict) else 0


if __name__ == "__main__":
    sys.exit(main())
