#!/usr/bin/env python3
"""Pre-export lint hook (spec 5 and 12, gap analysis P1-13). On since 1.17.0 (spike P7): see hooks/README.md.

A `PreToolUse` hook (Claude Cowork and Claude Code) on the Bash, PowerShell and device shell tools (PowerShell since 1.17.3: Claude Code's primary shell on Windows; the device shell of a Cowork session linked to a computer since 1.20.1). It reads the hook's JSON from stdin and acts only when the command runs this plugin's
own `build_map.py`, `webmap.py` or `map_restyle.py --build` with a `--spec` (through `$GMAP_ROOT`, the skills' resolver, or this plugin's
root path). For any other command it exits 0 at once and prints nothing, so it scopes itself by the command line, since a hook matcher
selects tools, not files. When it acts, it runs the spec lint (MAP-SPEC-*, and the `ops:` checks inside it) on that MapSpec; a BLOCK
stops the command with exit 2 and the findings on stderr, which Claude Code shows to the model. Anything it cannot read (no spec, a
parse error, a missing module, a schema check that could not run because jsonschema is too old) lets the command run: the build lints the
spec again and is the gate that counts. A `cd DIR &&` before the exporter is followed, so a relative --spec is found where the command runs.

5.24.0 (spec one-contract W3): a SheetSpec (a top-level `sheet_version`) given to `build_map.py --spec` is checked as a SheetSpec, against
its own schema and for its panels' MapSpecs (MAP-PNL-001), never as a MapSpec; a `map_restyle.py --build` is linted as the restyle will
leave the MapSpec (its own parser and `apply`, nothing written), so a restyle that fixes a BLOCK runs. The road (`gmap.py draft|build|make`)
and the other builders are not watched: each lints the MapSpec in its own process before it draws (the road names no MapSpec on its
command line; it is the job's), so a hook in front of them would lint the same file twice (hooks/README.md).

Reaches no network. 1.17.2: a stop also adds one line to the plugin's own hook log (hooks/hook_log.py: the call's id, the script and the
finding ids, never the spec's text), so map-trace can tell a call this hook stopped from one that failed.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPORTERS = ("build_map.py", "webmap.py", "map_restyle.py")
UNJUDGED = "could not be checked against its schema"      # MAP-SPEC-001 when the schema check itself failed (no or old jsonschema): not a verdict
# 1.17.3: PowerShell's Set-Location and Push-Location (and their aliases) as well as cd, with ; or a new line between commands.
CD = re.compile(r"""(?:^|[;&|(\n]\s*)(?:cd|chdir|pushd|sl|Set-Location|Push-Location)\s+(?:-(?:Literal)?Path\s+)?("[^"]*"|'[^']*'|[^\s;&|)]+)""",
                re.I)
EXPORTER_RX = "|".join(re.escape(e) for e in EXPORTERS)
# A literal folder in front of scripts/<exporter>: the PowerShell tool spells the plugin's folder out, and a plugin installed from a
# marketplace added by local path runs in place, from the folder it was added from. It counts only when that folder is a copy of this
# plugin (it holds scripts/gmap_common.py), so another plugin's build script is never linted.
LITERAL = re.compile(r"""((?:[A-Za-z]:)?/[^\s"';&|]*?|~[^\s"';&|]*?)/scripts/(%s)""" % EXPORTER_RX)


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/")


def ours(command: str) -> str | None:
    """The exporter this command runs, when it is this plugin's own; None otherwise."""
    m = _match(command)
    return m[1] if m else None


def run_dir(command: str, cwd: Path) -> Path | None:
    """The folder the exporter runs in: the session's cwd, moved by each `cd DIR` before the exporter. None when a cd cannot be followed."""
    command = _cmd(command)
    m = _match(command)
    here = cwd
    for arg in CD.findall(command[: m[0]] if m else ""):
        arg = arg.strip("\"'")
        if not arg or arg == "-" or "$" in arg or "`" in arg:
            return None
        here = here / Path(arg).expanduser()
    return here


def _cmd(command: str) -> str:
    """The command as the readers see it: Windows path separators as forward slashes (shell_calls.normalized)."""
    try:
        if str(ROOT / "scripts") not in sys.path:
            sys.path.insert(0, str(ROOT / "scripts"))
        import shell_calls
        return shell_calls.normalized(command)
    except Exception:                                    # noqa: BLE001 - without the reader the Bash forms still match
        return command


def _match(command: str) -> tuple[int, str] | None:
    """(where the exporter's path starts, the exporter) when the command runs this plugin's own exporter; None otherwise."""
    command = _cmd(command)
    roots = [re.escape(_norm(str(ROOT))), r"\$GMAP_ROOT", r"\$\{GMAP_ROOT\}", r"\$env:CLAUDE_PLUGIN_ROOT", r"\$\{env:CLAUDE_PLUGIN_ROOT\}"]
    env_root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if env_root:
        roots.append(re.escape(_norm(env_root)))
    m = re.search(r"(?i:%s)/scripts/(%s)" % ("|".join(roots), EXPORTER_RX), command)
    if m:
        return m.start(), m.group(1)
    for m in LITERAL.finditer(command):
        if (Path(m.group(1)).expanduser() / "scripts" / "gmap_common.py").is_file():
            return m.start(), m.group(2)
    return None


def spec_arg(command: str, script: str) -> str | None:
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return None
    if script == "map_restyle.py" and "--build" not in words:
        return None                                       # a restyle without --build writes only the MapSpec
    for i, w in enumerate(words):
        if w == "--spec" and i + 1 < len(words):
            return words[i + 1]
        if w.startswith("--spec="):
            return w.split("=", 1)[1]
    return None


SHEET_KEY = re.compile(r"^sheet_version\s*:", re.M)
SHELL_BREAK = {"&&", "||", ";", "|", "&", ">", ">>", "2>", "2>&1", "<", ")"}


def sheet_findings(path: Path) -> list[dict] | None:
    """A SheetSpec (a top-level `sheet_version`, the test build_map.py makes) checked as one: against schemas/sheetspec.schema.json, and
    each panel's MapSpec there to read, as sheet.load and sheet.panel_specs check it (MAP-PNL-001). None when the file is not a SheetSpec;
    [] when the check could not run here (the build checks it again)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not SHEET_KEY.search(text):
        return None
    try:
        import gmap_common as gc
        d = gc.load_yaml(path)
    except Exception:                                    # noqa: BLE001 - a file the build cannot read either; it says why
        return []
    if not isinstance(d, dict) or "sheet_version" not in d:
        return None
    try:
        import jsonschema
        schema = json.loads((ROOT / "schemas" / "sheetspec.schema.json").read_text(encoding="utf-8"))
        errs = sorted(jsonschema.Draft202012Validator(schema).iter_errors(d), key=lambda e: list(e.absolute_path))
    except Exception:                                    # noqa: BLE001 - no or an old jsonschema: not a verdict
        return []
    out = [{"id": "MAP-PNL-001", "severity": "BLOCK",
            "message": f"the SheetSpec is malformed at {'/'.join(str(p) for p in e.absolute_path) or 'top'}: {e.message}"} for e in errs]
    if not out:
        for k, p in enumerate(d.get("panels") or []):
            ref = (p or {}).get("spec") or (p or {}).get("base") if isinstance(p, dict) else None
            src = Path(str(ref)) if ref else None
            if src is not None and not src.is_absolute():
                src = path.parent / src
            if src is None or not src.is_file():
                out.append({"id": "MAP-PNL-001", "severity": "BLOCK", "message": f"panel {k + 1}: the MapSpec {ref} does not exist"})
    return out


def restyled(command: str, path: Path) -> dict | None:
    """The MapSpec as this `map_restyle.py --build` command will leave it, worked out with map_restyle's own parser and `apply` (nothing is
    written); None when it cannot be (a change map_restyle itself refuses, a new style pack, no change): the command then runs and
    map_restyle lints the result before it writes or builds."""
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return None
    at = next((i for i, w in enumerate(words) if w.replace("\\", "/").endswith("/map_restyle.py") or w == "map_restyle.py"), None)
    if at is None:
        return None
    argv: list[str] = []
    for w in words[at + 1:]:
        if w in SHELL_BREAK or w.endswith(";"):
            break
        argv.append(w)
    try:
        import argparse
        import copy

        import gmap_common as gc
        import map_restyle as mr

        class _Got(Exception):
            pass

        maker = getattr(mr, "parser", None)
        if maker is not None:
            ns = maker().parse_args(argv)
        else:
            # map_restyle builds its parser inside main(), and parsing is the first thing main() does: the parsed arguments are taken
            # there and main() goes no further, so the restyle's own options are read exactly as the command will read them
            keep = argparse.ArgumentParser.parse_args

            def grab(self, args=None, namespace=None):
                raise _Got(keep(self, args, namespace))

            argparse.ArgumentParser.parse_args = grab
            try:
                mr.main(argv)
                return None
            except _Got as got:
                ns = got.args[0]
            finally:
                argparse.ArgumentParser.parse_args = keep
        if getattr(ns, "undo", False):
            prev = path.with_name(path.name + ".prev")
            return gc.load_mapspec(prev) if prev.is_file() else None
        if getattr(ns, "pack", None):
            return None                                  # a new pack rebuilds the map from its kept data; map_restyle checks that itself
        new, done = mr.apply(copy.deepcopy(gc.load_mapspec(path)), ns, gc.build_manifest())
        return new if done else None
    except (Exception, SystemExit):                      # noqa: BLE001 - options map_restyle refuses: it says why, the hook does not
        return None


def decide(event: dict) -> tuple[int, str]:
    """(exit code, message for stderr): 0 and '' to let the command run, 2 and the findings to stop it."""
    tool = str(event.get("tool_name") or "")
    # Bash: the shell of a Cowork session's workspace (and of Claude Code); 1.17.3: PowerShell, Claude Code's primary shell on Windows;
    # 1.20.1: the device shell of a Cowork session linked to the person's computer (mcp__...__device_bash), where builds run on their files
    if tool not in ("Bash", "PowerShell") and not tool.endswith("device_bash"):
        return 0, ""
    command = _cmd(str((event.get("tool_input") or {}).get("command") or ""))
    script = ours(command)
    if not script:
        return 0, ""
    spec = spec_arg(command, script)
    if not spec or "$" in spec:
        return 0, ""
    path = Path(spec).expanduser()
    if not path.is_absolute():
        base = run_dir(command, Path(event.get("cwd") or os.getcwd()))
        if base is None:
            return 0, ""
        path = base / path
    if not path.is_file():
        return 0, ""
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "lints")]
    what, after = "MapSpec", ""
    try:
        import gmap_common as gc
        import mapspec_lint
        # 5.24.0 (spec one-contract W3; audits REC-07, BLD-01): a SheetSpec given to build_map.py --spec was linted as a MapSpec and refused
        # with MAP-SPEC-001; it is checked as a SheetSpec, as build_map.py itself tells the two apart
        findings = sheet_findings(path) if script == "build_map.py" else None
        if findings is not None:
            what = "SheetSpec"
        else:
            spec = None
            if script == "map_restyle.py":
                # 5.24.0 (W3; audit BLD-24): the MapSpec was linted as it stood before the restyle, so a restyle that fixes a BLOCK was
                # refused; it is linted as the restyle will leave it
                spec = restyled(command, path)
                if spec is None:
                    return 0, ""                         # map_restyle lints the MapSpec it makes before it writes or builds
                after = " as this restyle leaves it"
            findings = mapspec_lint.lint_spec(spec if spec is not None else gc.load_mapspec(path))
    except Exception:                                    # noqa: BLE001 - a hook never stops work it cannot judge
        return 0, ""
    if any(UNJUDGED in str(f.get("message")) for f in findings):
        return 0, ""                                     # the schema check did not run here; the build reports it with the fix
    block = [f for f in findings if f.get("severity") == "BLOCK"]
    if not block:
        return 0, ""
    lines = [f"geo-mapping pre-export check: {path.name}{after} has {len(block)} blocking finding(s); fix the {what}, then run the command again."]
    lines += [f"  {f['id']}: {str(f['message'])[:220]}" for f in block[:8]]
    return 2, "\n".join(lines)


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    return handle(event if isinstance(event, dict) else {})


def handle(event: dict) -> int:
    """The verdict on one event: prints the findings and logs a stop (1.22.0: hooks/dispatch.py calls this after the timer)."""
    code, msg = decide(event)
    if msg:
        print(msg, file=sys.stderr)
    if code == 2 and event.get("tool_use_id"):
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hook_log
            ids = sorted(set(re.findall(r"\bMAP-[A-Z0-9]+-[0-9A-Z]+\b", msg)))
            hook_log.append(event, {"e": "stop", "id": str(event["tool_use_id"])[:64], "script": (ours(str((event.get("tool_input") or {}).get("command") or "")) or "")[:-3],
                                    "findings": ids})
        except Exception:                                # noqa: BLE001 - the log never changes the verdict
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
