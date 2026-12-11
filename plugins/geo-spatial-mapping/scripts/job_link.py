#!/usr/bin/env python3
"""job_link: a video made from a job's MapSpec is recorded as a build of that job by the tool that made it (5.22.0, run day 4 TODO, all
items: "a camera tour is not recorded against its job unless `gmap.py record` is run").

The job is the one whose record names this MapSpec (job.json `spec`), looked for in the working folder's jobs and in the MapSpec's own
folder's .geo-mapping/jobs. Recording is gmap.record_videos, so the build line, the deviations and the history are the ones `gmap.py record`
writes; a file already recorded is not recorded again. Nothing is said or changed when no job names the MapSpec.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

VIDEO_EXT = (".mp4", ".gif", ".webm", ".mov")
DIR_FILES_MAX = 400          # a folder handed over as one deliverable is listed by its files, up to this many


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


def rules_mode(spec=None) -> str | None:
    """5.24.0 (spec one-contract W2, W4; audits RM-06, BLD-06): how a builder run beside the road treats the standing rules. The environment
    says it on the road (GMAP_POLICY, set by gmap.py). When it says nothing and a job's record names this MapSpec, the job's rules hold:
    `enforce`, so a video, a slide or an export of a job's map draws what the job's own build drew. -> enforce | report | None (the
    environment says nothing and no job names the MapSpec: the configured default stands)."""
    v = (os.environ.get("GMAP_POLICY") or "").strip().lower()
    if v in ("enforce", "report"):
        return v
    if spec is not None:
        try:
            if job_for_spec(spec) is not None:
                return "enforce"
        except Exception:  # noqa: BLE001 - a job that cannot be read changes nothing
            return None
    return None


@contextlib.contextmanager
def job_rules(spec=None):
    """`with job_link.job_rules(spec):` a job's MapSpec is built with the job's rules for the length of the block, and the environment is put
    back after it (a library caller, a test and the next map in the same process are not changed). -> the mode in force, or None."""
    had = os.environ.get("GMAP_POLICY")
    mode = rules_mode(spec)
    said = (had or "").strip().lower() in ("enforce", "report")
    if mode and not said:
        os.environ["GMAP_POLICY"] = mode
    try:
        yield mode
    finally:
        if mode and not said:
            if had is None:
                os.environ.pop("GMAP_POLICY", None)
            else:
                os.environ["GMAP_POLICY"] = had


def enforce_if_job(spec) -> str | None:
    """For a command-line entry (the process ends with it): the job's rules for the rest of the run when a job names this MapSpec and the
    environment says nothing. -> the mode set, or None."""
    mode = rules_mode(spec)
    if mode and (os.environ.get("GMAP_POLICY") or "").strip().lower() not in ("enforce", "report"):
        os.environ["GMAP_POLICY"] = mode
    return mode


def deliverable_files(files) -> list[str]:
    """The files of a deliverable as a job lists them: each file by its full path; a folder handed over whole (a story page's folder, an
    atlas's pages) by the files in it, so a job never lists a folder as a file (audit BLD-15). Hidden working folders are left out."""
    out: list[str] = []
    for f in files or []:
        p = Path(str(f))
        try:
            if p.is_file():
                out.append(str(p.resolve()))
            elif p.is_dir():
                inside = sorted(q for q in p.rglob("*") if q.is_file() and not any(part.startswith(".") for part in q.relative_to(p).parts))
                out += [str(q.resolve()) for q in inside[:DIR_FILES_MAX]]
        except OSError:
            continue
    return list(dict.fromkeys(out))


def record_deliverable(spec, res: dict, tool: str) -> list[str]:
    """5.24.0 (docs/spec-one-contract-2026-12-09.md, W2): any deliverable built from a job's MapSpec beside the road (a video tool,
    map_export, story.py, the slide adapter called directly) is a build of that job, with its kind and its record. A file the job
    already lists is not recorded again, and a draft is never recorded (audit RM-19: one tool recorded its drafts, another did not).
    The one function every builder's finish uses (deliver.link_job); the build line carries what `gmap.py record` wrote (the files, the
    formats, the deviations' counts, the tool) and what it could not know: the kind, blocked, what was put back, the result record.
    -> the lines said (empty when no job names the MapSpec)."""
    try:
        import datetime as dt
        if res.get("draft"):
            return []
        jf = job_for_spec(spec)
        if jf is None:
            return []
        files = deliverable_files(res.get("files"))
        if not files:
            return []
        job = json.loads(jf.read_text(encoding="utf-8"))
        known = {str(Path(str(x)).resolve()) for b in job.get("builds") or [] for x in b.get("files") or []}
        if not [f for f in files if f not in known]:
            return []
        dev = res.get("deviations") or {}
        at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec = {"at": at, "exit": 3 if res.get("blocked") else 0, "kind": res.get("kind"), "files": files, "blocked": bool(res.get("blocked")),
               "tool": tool, "stem": res.get("stem"), "result": res.get("_result_path"), "deviations": dev.get("counts"),
               "reverted": [r.get("key") for r in dev.get("reverted") or []],
               "formats": ",".join(sorted({Path(f).suffix.lstrip(".").lower() for f in files if Path(f).suffix})), "recorded": "by the builder"}
        job.setdefault("builds", []).append(rec)
        job.setdefault("log", []).append({"at": at, "step": "build", "what": f"{res.get('kind')} made from the MapSpec recorded ({len(files)} file(s))",
                                         "tool": tool})
        jf.write_text(json.dumps(job, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        try:                                              # the history line `gmap.py record` writes, with the deliverable's kind
            import gmap
            gmap.history_line(job, str(res.get("kind") or "video"), rec)
        except Exception:  # noqa: BLE001 - history is a help
            pass
        return [f"recorded against job {job.get('id')}: {res.get('kind')} ({len(files)} file(s))"]
    except Exception:  # noqa: BLE001 - a record is a help, never a reason to fail the deliverable
        return []


def record(spec, files, tool: str) -> list[str]:
    """Record the video files made from `spec` by `tool` as a build of its job. -> the lines said (empty when there is no job).
    Kept for callers written before 5.24.0; a builder's own finish records through record_deliverable (deliver.finish)."""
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
