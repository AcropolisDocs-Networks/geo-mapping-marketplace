#!/usr/bin/env python3
"""job_link: a video made from a job's MapSpec is recorded as a build of that job by the tool that made it (5.22.0, run day 4 TODO, all
items: "a camera tour is not recorded against its job unless `gmap.py record` is run").

The job is the one whose record names this MapSpec (job.json `spec`), looked for in the working folder's jobs and in the MapSpec's own
folder's .geo-mapping/jobs. Recording is gmap.record_videos, so the build line, the deviations and the history are the ones `gmap.py record`
writes; a file already recorded is not recorded again. Nothing is said or changed when no job names the MapSpec.
"""
from __future__ import annotations

import json
from pathlib import Path

VIDEO_EXT = (".mp4", ".gif", ".webm", ".mov")


def _roots(spec: Path) -> list[Path]:
    import gmap_common as gc
    out = []
    for r in (gc.workdir() / "jobs", spec.parent / gc.WORKDIR_NAME / "jobs"):
        if r.is_dir() and r.resolve() not in [x.resolve() for x in out]:
            out.append(r)
    return out


def job_for_spec(spec) -> Path | None:
    """The job.json whose MapSpec is `spec` (the newest such job), else None."""
    sp = Path(spec).expanduser().resolve()
    found = []
    for root in _roots(sp):
        for jf in root.glob("*/job.json"):
            try:
                j = json.loads(jf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if j.get("spec") and Path(str(j["spec"])).expanduser().resolve() == sp:
                found.append((jf.stat().st_mtime, jf))
    return sorted(found)[-1][1] if found else None


def record(spec, files, tool: str) -> list[str]:
    """Record the video files made from `spec` by `tool` as a build of its job. -> the lines said (empty when there is no job)."""
    try:
        jf = job_for_spec(spec)
        vids = [Path(f) for f in files or [] if Path(f).suffix.lower() in VIDEO_EXT and Path(f).is_file()]
        if jf is None or not vids:
            return []
        import gmap
        job = json.loads(jf.read_text(encoding="utf-8"))
        lines = gmap.record_videos(job, vids, tool)
        if lines:
            jf.write_text(json.dumps(job, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        return [f"recorded against job {job.get('id')}: " + ln.strip() for ln in lines]
    except Exception:  # noqa: BLE001 - a record is a help, never a reason to fail the video
        return []
