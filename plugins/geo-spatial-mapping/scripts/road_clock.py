#!/usr/bin/env python3
"""The road's clock (5.25.0; adoption scope GMAP-ADOPT-20261212, programs D1 and D4, decisions M-2 and M-3).

A map from a request takes the road (brief, sources, data, compose, draft, build, grade, review), and until 5.25.0 the road never said how
long that would be: only the pipelines printed "roughly N minutes". The brief now plans the map's time from data/road-times.yaml (the
timing hook's medians), padded up to whole minutes, and states a ready-by clock time; `gmap.py status` restates it against the clock and
says when it has slipped; `gmap.py review` says "done in N minutes (expected M)" and records both in road-times.jsonl in the person's own
folder. After `min_actuals` finished maps of a kind there, their median replaces the plan for that kind.

The clock printed is this machine's (a cloud workspace runs on UTC): the skill says it again in the person's own time zone.

    road_clock.py plan [--kind map|web|sheet|atlas] [--needs N] [--packages]   the plan in minutes and the ready-by time from now
    road_clock.py actuals                                                    the recorded maps of this computer, by kind
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

TIMES_FILE = HERE.parent / "data" / "road-times.yaml"
LEDGER_NAME = "road-times.jsonl"
KINDS = ("map", "web", "sheet", "atlas")


def times() -> dict:
    return gc.load_yaml(TIMES_FILE) or {}


def utcnow() -> dt.datetime:
    fixed = os.environ.get("GMAP_CLOCK_NOW")         # tests: a fixed "now" (ISO, UTC)
    if fixed:
        return parse(fixed)
    return dt.datetime.now(dt.timezone.utc)


def parse(text: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def ledger_path(create: bool = False) -> Path:
    return gc.user_folder(create=create) / LEDGER_NAME


def actuals(kind: str | None = None) -> list[dict]:
    p = ledger_path()
    rows: list[dict] = []
    if not p.is_file():
        return rows
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("actual_s") and (kind is None or r.get("kind") == kind):
            rows.append(r)
    return rows


def plan_seconds(kind: str = "map", needs: int = 1, packages: bool = False, doc: dict | None = None) -> tuple[int, str]:
    """(seconds, basis): the plan for one map of `kind` with `needs` named needs. The basis says where the number came from."""
    d = doc or times()
    kind = kind if kind in KINDS else "map"
    seen = actuals(kind)
    if len(seen) >= int(d.get("min_actuals") or 5):
        med = statistics.median(r["actual_s"] for r in seen)
        s = med * float(d.get("actual_pad") or 1.1)
        basis = f"the median of {len(seen)} {kind} map(s) finished on this computer"
    else:
        st = d.get("step_seconds") or {}
        steps = sum(int(v) for v in st.values())
        reads = int(d.get("read_seconds") or 0) * (1 + int(d.get("grade_reads") or 0))       # the cold read and the grade's reads
        redraft = int(d.get("extra_drafts") or 0) * (int(st.get("draft", 0)) + int(d.get("turn_seconds") or 0))
        turns = int(d.get("turn_seconds") or 0) * len(st)
        more = int(d.get("per_need_seconds") or 0) * max(0, int(needs) - 1)
        s = (steps + reads + redraft + turns + more) * float((d.get("kind_factor") or {}).get(kind, 1.0))
        basis = "the timing hook's step medians (data/road-times.yaml)"
    if packages:
        s += int(d.get("packages_seconds") or 0)
    return int(round(s)), basis


def padded_minutes(seconds: float) -> int:
    """M-3: a stated time is padded: rounded up to whole minutes, never under one."""
    return max(1, math.ceil(seconds / 60))


def minutes(n: int) -> str:
    return f"{n} minute" + ("" if n == 1 else "s")


def clock(t: dt.datetime) -> str:
    """The time on this machine's clock, with its zone, as the person would read it (1:10 PM UTC)."""
    loc = t.astimezone()
    h = loc.strftime("%I:%M %p").lstrip("0")
    return f"{h} {loc.tzname() or 'UTC'}"


def start(job: dict, kind: str = "map", needs: int = 1, packages: bool = False) -> dict:
    """The job's timing block, written by the brief."""
    s, basis = plan_seconds(kind, needs, packages)
    mins = padded_minutes(s)
    t0 = utcnow()
    tm = {"started": t0.isoformat(timespec="seconds"), "kind": kind, "plan_s": s, "expected_min": mins, "basis": basis,
          "ready_by": (t0 + dt.timedelta(minutes=mins)).isoformat(timespec="seconds"), "packages": bool(packages)}
    job["timing"] = tm
    return tm


def brief_lines(tm: dict) -> list[str]:
    rb = parse(tm["ready_by"])
    return [f"  time: about {tm['expected_min']} minutes, ready around {clock(rb)} ({tm['ready_by']})"
            + ("; it includes installing the map packages" if tm.get("packages") else ""),
            "    say it now, as a clock time in the person's own time zone: \"About N minutes: ready around H:MM.\" Restate it at each update "
            "(gmap.py status), and give a new time before this one passes"]


def remaining_seconds(job: dict, doc: dict | None = None) -> int:
    """What is left of the road from the job's step, at the medians (no padding: status pads the sum)."""
    d = doc or times()
    st = d.get("step_seconds") or {}
    order = ["brief", "sources", "data", "compose", "draft", "build", "grade", "review"]
    at = job.get("step", "brief")
    left = order[order.index(at) + 1:] if at in order else order
    turn = int(d.get("turn_seconds") or 0)
    s = sum(int(st.get(x, 0)) + turn for x in left)
    if "draft" in left:
        s += int(d.get("read_seconds") or 0) + int(st.get("cold", 0))                           # the cold read on the draft
    if "grade" in left:
        s += int(d.get("read_seconds") or 0) * int(d.get("grade_reads") or 0)
    f = float((d.get("kind_factor") or {}).get((job.get("timing") or {}).get("kind") or "map", 1.0))
    return int(round(s * f))


def status_lines(job: dict) -> list[str]:
    tm = job.get("timing")
    if not tm:
        return []
    now_ = utcnow()
    t0, rb = parse(tm["started"]), parse(tm["ready_by"])
    spent = (now_ - t0).total_seconds()
    if tm.get("actual_s"):
        return [f"  time: done in {minutes(padded_minutes(tm['actual_s']))} (expected {tm['expected_min']})"]
    if now_ <= rb:
        # 5.25.9 (run 17, item 49, issue g): "0 of 11 minutes gone" read as nothing done; under a minute says so
        gone = "under a minute" if spent < 60 else f"{int(spent // 60)} minute{'s' if int(spent // 60) != 1 else ''}"
        return [f"  time: {gone} in, of about {tm['expected_min']} expected; on track for {clock(rb)}"]
    new_rb = now_ + dt.timedelta(minutes=padded_minutes(remaining_seconds(job)))
    return [f"  time: past the ready-by time ({clock(rb)}) by {padded_minutes((now_ - rb).total_seconds())} minute(s); "
            f"at the medians the rest takes until about {clock(new_rb)}",
            f"    say the new time now, in the person's own time zone (\"Running about N minutes over: now ready around H:MM.\"), "
            f"then: gmap.py status --ready-by {new_rb.isoformat(timespec='seconds')}"]


def move_ready_by(job: dict, when: str) -> list[str]:
    tm = job.get("timing")
    if not tm:
        return ["  this job has no ready-by time (it was briefed before 5.25.0)"]
    old = tm["ready_by"]
    tm.setdefault("moved", []).append({"from": old, "to": when, "at": utcnow().isoformat(timespec="seconds")})
    tm["ready_by"] = parse(when).isoformat(timespec="seconds")
    return [f"  ready-by moved from {clock(parse(old))} to {clock(parse(tm['ready_by']))}"]


def _version() -> str | None:
    try:
        return (gc.build_manifest() or {}).get("version")
    except (OSError, ValueError):                       # the source tree, not a built edition
        return None


def finished_at(job: dict) -> dt.datetime:
    """When the map was ready: the last grade or build of the job, else now."""
    ts = [parse(e["at"]) for e in job.get("log") or [] if e.get("step") in ("build", "grade") and e.get("at")]
    return max(ts) if ts else utcnow()


def finish(job: dict) -> list[str]:
    """At review: the time the map took against the time stated, recorded once in the person's own folder (D4)."""
    tm = job.get("timing")
    if not tm or not job.get("builds"):
        return []
    q = job.get("quality") or {}
    if not (q.get("shipped") or q.get("stop") or q.get("graded") is False) and not tm.get("actual_s"):
        spent = max(1, int((utcnow() - parse(tm["started"])).total_seconds()))
        return [f"  time: {minutes(padded_minutes(spent))} so far (expected {tm['expected_min']}); recorded once the map is graded"]
    end = finished_at(job)
    actual = max(1, int((end - parse(tm["started"])).total_seconds()))
    drafts = len(job.get("drafts") or [])
    builds = len([b for b in job.get("builds") or [] if not b.get("kind") or b.get("kind") in KINDS]) or len(job.get("builds") or [])
    first = not tm.get("actual_s")
    tm["actual_s"] = actual
    tm["finished"] = end.isoformat(timespec="seconds")
    if first and os.environ.get("GMAP_NO_ROAD_TIMES") != "1":
        row = {"at": tm["finished"], "job": job.get("id"), "kind": tm.get("kind"), "intent": (job.get("brief") or {}).get("intent"),
               "expected_s": tm["expected_min"] * 60, "plan_s": tm.get("plan_s"), "actual_s": actual, "drafts": drafts, "builds": builds,
               "moved": len(tm.get("moved") or []), "packages": tm.get("packages"), "plugin_version": _version()}
        try:
            with open(ledger_path(create=True), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            pass
    am = padded_minutes(actual)
    within = abs(actual - tm["expected_min"] * 60) <= 0.2 * tm["expected_min"] * 60
    return [f"  time: done in {minutes(am)} (expected {tm['expected_min']})" + ("" if within else "; outside 20% of the stated time")
            + f"; drafts {drafts} for {builds} build(s)",
            f"    say it with the hand-over, word for word: \"Done in {minutes(am)} (expected {tm['expected_min']}).\""]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="road_clock.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--kind", default="map", choices=KINDS)
    p.add_argument("--needs", type=int, default=1)
    p.add_argument("--packages", action="store_true")
    sub.add_parser("actuals")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        s, basis = plan_seconds(a.kind, a.needs, a.packages)
        m = padded_minutes(s)
        print(f"about {m} minutes ({s} s, from {basis}); ready around {clock(utcnow() + dt.timedelta(minutes=m))}")
        return 0
    rows = actuals()
    if not rows:
        print("no finished maps recorded on this computer yet")
        return 0
    for k in KINDS:
        r = [x for x in rows if x.get("kind") == k]
        if r:
            ratio = statistics.median(x["actual_s"] / max(1, x["expected_s"]) for x in r)
            print(f"{k}: {len(r)} map(s); median {padded_minutes(statistics.median(x['actual_s'] for x in r))} min; actual/expected {ratio:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
