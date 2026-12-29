#!/usr/bin/env python3
"""budget: the time and the memory a step may take (docs/spec-fix-the-class-2026-12-24.md 5.8, FF-5; class `slow-or-large`).

A step that would go on without an end stops with a sentence that says what it was doing, what is heavy in the map and what to change
(MAP-RUN-008), never in a shell's own time limit with nothing said.

    arm(step, spec=None)                in the step's own process: a watcher that stops it past its budget
    run(cmd, step, spec=None, **kw)     subprocess.run for a step that runs another script: the same budget held from outside, for a step that no
                                        longer answers, and an end by the system for want of memory said in words
    progress(text)                      one line of a long step while it runs; a step that runs it passes the line on at once
    slow()                              what to say of a step that ended, but late: how long, and what to make lighter
    BudgetExceeded                      what the watcher raises in the main thread; a reader of `except Exception` does not swallow it
    advice(spec, step)                  what to change: the heaviest layers of the MapSpec and how each is made lighter

A budget is processor time (`<step>_cpu_seconds_max`), so a busy machine does not end a step that is working, and time on the clock
(`<step>_seconds_max`), so a step that waits for something does not wait for ever; and a share of the machine's memory
(`step_memory_max_pct`). All of them stand in data/limits.yaml; GMAP_STEP_BUDGET=<factor> widens the two times for one run (0: no budget).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import gmap_common as gc
import limits

RULE = "MAP-RUN-008"
# what a step is busy with, by the module its work is in: the words of the sentence
DOING = {"region": "cutting the outline of the region", "geo_ops": "running a layer's op", "geom": "mending shapes",
         "map_render": "drawing the layers", "legend": "laying out the key", "map_export": "writing the picture", "webmap": "writing the page", "lod": "drawing thin shapes",
         "ground_detail": "reading the ground", "ground_clean": "mending the ground", "overture_io": "reading the ground", "terrain_fetch": "reading the elevation",
         "dem_sources": "reading the elevation", "imagery": "reading the pictures", "raster_fetch": "reading a raster", "map_raster": "drawing a raster",
         "ref_fetch": "reading a source", "osm": "reading OpenStreetMap", "ogc_http": "waiting for a service", "geo_io": "reading a file", "text_lint": "checking the words",
         "cartographic_lint": "checking the map", "map_plan": "preparing the layers"}
PROGRESS = "progress: "      # a line of a long step that the person sees while it runs
_ARMED: dict = {}


class BudgetExceeded(BaseException):
    """A step past its budget. Not an Exception: a reader that goes on without one part must not go on with the step."""
    kind = "usage"
    code = gc.EXIT_RUNTIME

    def __init__(self, message: str | None = None):
        super().__init__(message or _ARMED.get("said") or f"{RULE} BLOCK the step passed its budget")
        self.finding = finding(str(self))


# ---------------------------------------------------------------------------------------------------------------- measures
def factor() -> float:
    try:
        return max(0.0, float(os.environ.get("GMAP_STEP_BUDGET") or 1.0))
    except ValueError:
        return 1.0


def of(step: str) -> tuple[float, float]:
    """(processor seconds, seconds on the clock) of a step."""
    return limits.get(f"{step}_cpu_seconds_max") * factor(), limits.get(f"{step}_seconds_max") * factor()


def machine_mb() -> float | None:
    """The memory this process may have: the machine's, or its container's when that is less."""
    found = []
    try:
        found.append(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e6)
    except (AttributeError, ValueError, OSError):
        pass
    for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            found.append(int(Path(f).read_text(encoding="ascii")) / 1e6)
        except (OSError, ValueError):
            pass
    return min(found) if found else None


def used_mb() -> float | None:
    """What this process holds now; None where the system does not say (the time budgets hold alone there)."""
    try:
        return int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    except (OSError, ValueError, AttributeError, IndexError):
        return None


# ---------------------------------------------------------------------------------------------------------------- the words
def _minutes(s: float) -> str:
    return f"{s / 60:.0f} minutes" if s >= 90 else f"{s:.0f} seconds"


def doing(frame=None) -> str:
    """What the main thread is busy with: the innermost of the plugin's own modules that has a word for it."""
    f = frame or sys._current_frames().get(threading.main_thread().ident)
    while f is not None:
        word = DOING.get(Path(f.f_code.co_filename).stem) if str(f.f_code.co_filename).startswith(str(gc.plugin_root())) else None
        if word:
            return word
        f = f.f_back
    return "working"


def heavy(spec) -> list[tuple[str, float]]:
    """[(layer, MB of its file)] of a MapSpec's layers, or [(name, MB)] of the files a step reads, the heaviest first."""
    if isinstance(spec, (list, tuple)):
        return sorted(((f.name, f.stat().st_size / 1e6) for f in map(Path, spec) if f.is_file()), key=lambda x: -x[1])
    p = Path(str(spec or ""))
    try:
        doc = gc.load_yaml(p) if p.is_file() else {}
    except Exception:  # noqa: BLE001 - a file that cannot be read has its own message elsewhere
        doc = {}
    out = []
    for ly in (doc or {}).get("layers") or [] if isinstance(doc, dict) else []:
        src = ly.get("source") if isinstance(ly, dict) else None
        f = Path(str(src["path"])).expanduser() if isinstance(src, dict) and src.get("path") else None
        f = f if f is None or f.is_absolute() else p.parent / f
        if f is not None and f.is_file():
            out.append((str(ly.get("id")), f.stat().st_size / 1e6))
    return sorted(out, key=lambda x: -x[1])


def advice(spec, step: str) -> str:
    big = [(n, mb) for n, mb in heavy(spec)[:2] if mb >= limits.get("layer_file_heavy_mb")]
    said = ""
    if big:
        said = "The heaviest layer" + ("s are " if len(big) > 1 else " is ") + " and ".join(f"'{n}' ({mb:,.0f} MB)" for n, mb in big) + ": make " + \
               ("them" if len(big) > 1 else "it") + " lighter for this scale first (gmap.py data derive NAME --op simplify --param tolerance=<metres>, or a filter on the layer), then run the step again"
    if step == "ground":
        return "What was read is kept: run the same step again and it goes on from there" + (f". {said}" if said else "")
    if step == "atlas":
        return "The pages already written are kept: build the rest with --pages" + (f". {said}" if said else "")
    return said or "Take a layer or a detail off the map, or make its window smaller, then run the step again"


def sentence(step: str, what: str, spec=None, *, during: str | None = None) -> str:
    return f"{RULE} BLOCK the {step} stopped {what}" + (f", while {during}" if during else "") + f". {advice(spec, step)}"


# ---------------------------------------------------------------------------------------------------------------- the watcher
def breach(step: str, cpu0: float, t0: float) -> str | None:
    cpu, wall = of(step)
    used, room = used_mb(), machine_mb()
    if cpu and time.process_time() - cpu0 > cpu:
        return f"after {_minutes(cpu)} of processor time, its budget"
    if wall and time.monotonic() - t0 > wall:
        return f"after {_minutes(wall)}, its budget"
    if factor() and used and room and used > room * limits.get("step_memory_max_pct") / 100.0:
        return f"at {used / 1000:,.1f} GB of memory, its budget on this machine"
    return None


def _watch(step: str, spec) -> None:
    cpu0, t0 = time.process_time(), time.monotonic()
    told = t0
    while not _ARMED.get("off"):
        time.sleep(limits.get("step_poll_seconds_max"))
        what, now = breach(step, cpu0, t0), time.monotonic()
        if now - told >= limits.get("progress_every_seconds"):
            told = now
            busy = doing()
            progress(f"{_minutes(now - t0)} so far" + (f", {busy}" if busy else ""))
        if what:
            _ARMED["said"] = sentence(step, what, spec, during=doing())
            _stop(limits.get("step_grace_seconds_max"))
            return


def _stop(grace: float) -> None:
    """The main thread is asked to end; one that is inside a library's own loop does not hear it, and the process ends after the grace."""
    main = threading.main_thread()
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(main.ident), ctypes.py_object(BudgetExceeded))
    main.join(grace)
    if main.is_alive() and not _ARMED.get("off"):
        import atexit
        gc.ledger_note(findings=[finding(_ARMED["said"])], failed_kind="usage", exit=gc.EXIT_RUNTIME)
        print(_ARMED["said"], file=sys.stderr, flush=True)
        atexit._run_exitfuncs()
        os._exit(gc.EXIT_RUNTIME)


def finding(said: str) -> dict:
    return {"id": "MAP-RUN-008", "severity": "BLOCK", "message": said.removeprefix(f"{RULE} BLOCK "), "detail": None}


def arm(step: str, spec=None) -> None:
    """Once a process, in a script run as a program: the first step that is armed is the one the person started."""
    if _ARMED or not factor() or gc.plugin_script() is None or threading.current_thread() is not threading.main_thread():
        return
    _ARMED.update(step=step, spec=spec, cpu0=time.process_time())
    threading.Thread(target=_watch, args=(step, spec), name="budget", daemon=True).start()


def disarm() -> None:
    _ARMED["off"] = True


def slow() -> str | None:
    """A step that took long says so at its end, with what made it heavy: a wait nobody explains is taken for a fault."""
    used = time.process_time() - _ARMED.get("cpu0", time.process_time())
    if used <= limits.get("slow_after_cpu_max"):
        return None
    return f"slow: this {_ARMED['step']} took {_minutes(used)} of processor time. {advice(_ARMED.get('spec'), _ARMED['step'])}"


def progress(text: str) -> None:
    print(PROGRESS + text, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------------------------------------------- a step run from another
def run(cmd: list, step: str, *, spec=None, live: bool = False, **kw) -> subprocess.CompletedProcess:
    """The other script's own watcher stops it first; this one ends it when that can no longer act. `live`: its progress lines are passed on."""
    wall = of(step)[1]
    text = bool(kw.get("text"))
    try:
        rc = (_live if live else subprocess.run)(cmd, timeout=wall + limits.get("step_grace_seconds_max") * 2 if wall else None, **kw)
    except subprocess.TimeoutExpired as ex:
        said = sentence(step, f"after {_minutes(wall)}, its budget", spec)
        out = ex.stdout if isinstance(ex.stdout, str) or not text else (ex.stdout or b"").decode("utf-8", "replace")
        return _ended(cmd, out, said, text, kw)
    if rc.returncode in (-9, 137):
        return _ended(cmd, rc.stdout, sentence(step, "because the system ended it, most often for want of memory", spec), text, kw)
    return rc


def _live(cmd: list, *, timeout: float | None, capture_output: bool, **kw) -> subprocess.CompletedProcess:
    """subprocess.run with both streams kept, whose progress lines are passed on as they come."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    kept: dict = {"out": [], "err": []}
    t0 = time.monotonic()
    last = [t0]

    def read(stream, into: list, relay: bool) -> None:
        for ln in stream:
            if relay and ln.startswith(PROGRESS):
                print(ln.rstrip("\n"), file=sys.stderr, flush=True)
                last[0] = time.monotonic()
            else:
                into.append(ln)
    ts = [threading.Thread(target=read, args=a, daemon=True) for a in ((p.stdout, kept["out"], False), (p.stderr, kept["err"], True))]
    for t in ts:
        t.start()
    every = limits.get("progress_every_seconds")

    def silent() -> None:                                # a script with no watcher of its own is spoken for
        while p.poll() is None:
            time.sleep(limits.get("step_poll_seconds_max"))
            now = time.monotonic()
            if now - last[0] >= every * 1.5 and p.poll() is None:
                last[0] = now
                progress(f"{_minutes(now - t0)} so far, working")
    threading.Thread(target=silent, daemon=True).start()
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        [t.join(1.0) for t in ts]
        raise subprocess.TimeoutExpired(cmd, timeout, output="".join(kept["out"])) from None
    [t.join() for t in ts]
    return subprocess.CompletedProcess(cmd, p.returncode, "".join(kept["out"]), "".join(kept["err"]))


def _ended(cmd, out, said: str, text: bool, kw: dict) -> subprocess.CompletedProcess:
    if not kw.get("capture_output"):
        print(said, file=sys.stderr)
    return subprocess.CompletedProcess(cmd, gc.EXIT_RUNTIME, out if out is not None else ("" if text else b""), said if text else said.encode("utf-8"))
