"""failure: what a failed step says, and whose fault it was (docs/spec-fix-the-class-2026-12-24.md 5.8, FF-6 and FF-7).

Every door of the plugin ends a fault the same way, whoever runs it (the road, a session's shell, the data server): one sentence with a
finding (MAP-RUN-007), the whole trace in a file the sentence names, and the kind of the failure in the run ledger, which map-trace counts.

    KINDS                      usage     what the call gave was refused: an option, a name, a MapSpec, a file
                               route     something outside did not serve: a service, the network, a package, the computer the data is on
                               internal  the plugin's own fault, and any failure that says nothing about itself
    of_class(error_class)      the kind of an error class of map-trace ("service" -> route)
    of_exit(code, said)        the kind an exit code stands for, with the last sentence the step wrote
    of_exception(exc)          the kind of an exception: its own `kind`, else what it is
    typed(exc)                 whether an exception is one the plugin raises to be read by a person
    crash(exc, where)          {finding, trace, kind, sentence}: the sentence, the finding, and the trace file it wrote
    words(exc, where)          what a door that caught an exception prints: its own message, or the crash sentence

It imports nothing of the plugin when it loads, so the first module of every script (gmap_common) can use it.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULE = "MAP-RUN-007"
KINDS = ("usage", "route", "internal")
TRACES = "traces/crashes"

# an error class of map-trace, or the error_kind of a service result -> the kind. None: the session's own command set the failure
CLASS_KIND = {"usage": "usage", "input": "usage", "lint": "usage", "lint-block": "usage", "refused": "usage", "format": "usage", "brand": "usage",
              "service": "route", "network": "route", "timeout": "route", "environment": "route", "dependency": "route", "credential": "route",
              "plugin-moved": "route", "crash": "internal", "runtime": "internal", "failed": "internal",
              "shell-tail": None, "inline-script": None, "session-script": None}
EXIT_KIND = {2: "usage", 3: "usage", 4: "usage", 5: "route", 6: "usage"}        # gmap_common.EXIT_*; a door that stops for another reason says it

_ROUTE = re.compile(r"\b(?:could not (?:download|reach|connect)|did not answer|not answer(?:ing)?|timed out|unreachable|not reachable|connection|HTTP \d{3}|offline|"
                    r"network|proxy|is not installed|no such host|quota|permission denied|does not allow it)\b", re.I)
_REPORT = re.compile(r"\breport it\b|" + RULE, re.I)


def of_class(error_class: str | None) -> str | None:
    """The kind of a failed call from its error class; None for one that the session's own command set."""
    return CLASS_KIND.get(error_class or "failed", "internal")


def of_exit(code, said: str | None = None) -> str:
    """The kind an exit code stands for. A step that ended with 1 and a sentence of its own refused something in words (a fault nobody expected
    goes through `crash`): the sentence says whether a source did not serve, or the plugin asks for a report. With no sentence it is internal."""
    if code in EXIT_KIND:
        return EXIT_KIND[code]
    said = str(said or "").strip()
    if not said or _REPORT.search(said):
        return "internal"
    return "route" if _ROUTE.search(said) else "usage"


def typed(exc: BaseException) -> bool:
    """An exception class the plugin defines for a refusal (PlanError, FetchError, Refusal): its message was written to be read. The plugin's
    classes are the ones defined in its own modules."""
    f = getattr(sys.modules.get(type(exc).__module__), "__file__", None)
    try:
        return bool(f) and Path(f).resolve().is_relative_to(ROOT)
    except OSError:
        return False


def of_exception(exc: BaseException) -> str:
    """What an exception says of the failure: its own `kind` when the class gives one, else its exit code, else what it is."""
    own = getattr(exc, "kind", None)
    if own in KINDS:
        return own
    if isinstance(exc, (ConnectionError, TimeoutError, ImportError)) or type(exc).__name__ in ("URLError", "HTTPError", "ConnectError", "TimeoutExpired", "ServiceError"):
        return "route"
    if typed(exc):
        code = getattr(exc, "code", None)
        return of_exit(code) if code in EXIT_KIND else "usage"
    return "route" if isinstance(exc, PermissionError) else "internal"


def site(exc: BaseException) -> str | None:
    """Where in the plugin it was raised: the last frame inside its scripts, lints, mcp or hooks folder ('scripts/map_plan.py:116')."""
    at = None
    for fr in traceback.extract_tb(exc.__traceback__):
        try:
            rel = Path(fr.filename).resolve().relative_to(ROOT)
        except (ValueError, OSError):
            continue
        if rel.parts and rel.parts[0] in ("scripts", "lints", "mcp", "hooks"):
            at = f"{rel.as_posix()}:{fr.lineno}"
    return at


def _said(exc: BaseException, cap: int = 240) -> str:
    """The exception's message as one line, secrets out, cut at a word."""
    text = " ".join(str(exc).split())
    try:
        import redact
        text, _ = redact.scrub(text)
    except Exception:  # noqa: BLE001 - the masker could not load: the type alone is said
        return ""
    return text if len(text) <= cap else text[:cap].rsplit(" ", 1)[0] + " ..."


def _prune(folder: Path) -> None:
    """The newest traces are kept (data/limits.yaml). A trace may tell of a missing library, so nothing here may raise."""
    try:
        import gmap_common as gc
        import limits
        for old in sorted(folder.glob("*.txt"))[:-int(limits.get("crash_traces_max"))]:
            gc.remove_quietly(old)
    except Exception:  # noqa: BLE001 - the trace is written; the old ones go next time
        pass


def write_trace(exc: BaseException, where: str) -> Path | None:
    """The whole trace in a file of the work folder, secrets out. None when no folder can be written."""
    import gmap_common as gc
    now = dt.datetime.now(dt.timezone.utc)
    body = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        import redact
        body, _ = redact.scrub(body)
    except Exception:  # noqa: BLE001 - never a trace with a secret in it
        body = "".join(f"  {f.filename}:{f.lineno} in {f.name}\n" for f in traceback.extract_tb(exc.__traceback__)) + type(exc).__name__ + "\n"
    head = [f"step: {where}", f"at: {now.isoformat(timespec='seconds')}", f"python: {sys.version.split()[0]} on {sys.platform}",
            f"options: {' '.join(a.split('=', 1)[0] for a in sys.argv[1:] if a.startswith('--')) or 'none'}", ""]
    name = f"{now:%Y%m%dT%H%M%S}-{''.join(c if c.isalnum() else '-' for c in where)[:40].strip('-')}-{os.getpid()}.txt"
    for base in (gc.workdir, gc.user_folder):
        try:
            d = base() / TRACES
            d.mkdir(parents=True, exist_ok=True)
            f = d / name
            f.write_text("\n".join(head) + "\n" + body, encoding="utf-8")
            _prune(d)
            return f
        except OSError:
            continue
    return None


def _own(module: str) -> bool:
    """Whether a module that did not import is one of the plugin's own files: a fault of the plugin, not a package to install."""
    here = Path(__file__).resolve().parent.parent
    top = module.split(".")[0]
    return any((here / d / f"{top}.py").is_file() or (here / d / top).is_dir() for d in ("scripts", "lints", "mcp"))


def crash(exc: BaseException, where: str) -> dict:
    """An exception nobody expected, as a finding a person can read: {finding, trace, kind, sentence}. The sentence says that nothing they gave is
    at fault, what broke and where, and where the whole trace is."""
    if isinstance(exc, ModuleNotFoundError) and exc.name and not _own(exc.name):
        msg = (f"{where} needs the Python package {exc.name.split('.')[0]}, which this Python ({sys.executable}) does not have; nothing you gave it was "
               "refused. Install the plugin's packages with map-doctor (doctor.py --fix), or run the step with the Python map-doctor names")
        return {"finding": {"id": "MAP-RUN-007", "severity": "BLOCK", "message": msg, "detail": None}, "trace": None, "kind": of_exception(exc),
                "sentence": f"{where}: {RULE} BLOCK {msg}"}
    lib = re.match(r"cannot load library '?([\w.+-]+)", str(exc)) if isinstance(exc, OSError) else None
    if lib:
        import pdf_stack
        msg = (f"{where} draws PDF and PNG with system libraries this computer does not have ({lib.group(1)}); nothing you gave it was refused. "
               + (pdf_stack.weasyprint_status()["fix"] or "Run map-doctor") + ". An SVG and a web map need none of them")
        return {"finding": {"id": "MAP-RUN-007", "severity": "BLOCK", "message": msg, "detail": None}, "trace": None, "kind": of_exception(exc),
                "sentence": f"{where}: {RULE} BLOCK {msg}"}
    f = write_trace(exc, where)
    said, at = _said(exc), site(exc)
    what = type(exc).__name__ + (f": {said}" if said else "") + (f", at {at}" if at else "")
    msg = (f"{where} stopped on a fault of the plugin's own ({what})" + (f"; the whole trace is in {f}" if f else "; no trace file could be written")
           + ". Nothing you gave it was refused: try the step again with one thing less (a layer, a detail), and run map-trace to report it")
    return {"finding": {"id": "MAP-RUN-007", "severity": "BLOCK", "message": msg, "detail": None}, "trace": str(f) if f else None, "kind": of_exception(exc),
            "sentence": f"{where}: {RULE} BLOCK {msg}"}


def read(sentence: str) -> tuple[str | None, str | None]:
    """(exception, where) out of a crash sentence, for map-trace: (None, None) for any other text."""
    m = re.search(r"fault of the plugin's own \((\w+)(.*?)\); (?:the whole trace|no trace file)", sentence or "", re.S)
    at = re.search(r", at ((?:scripts|lints|mcp|hooks)/[\w./-]+:\d+)$", m.group(2)) if m else None
    return (m.group(1) if m else None), (at.group(1) if at else None)


def words(exc: BaseException, where: str) -> str:
    """What to print for an exception a door caught: the message of one the plugin raised to be read, the crash sentence of any other."""
    return str(exc) if typed(exc) else crash(exc, where)["finding"]["message"]
