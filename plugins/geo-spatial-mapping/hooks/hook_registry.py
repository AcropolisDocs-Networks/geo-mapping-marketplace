#!/usr/bin/env python3
"""hook_registry: the deliverables registry for the hooks, read through scripts/deliver.py once a process (5.24.0, spec one-contract W3).

The hand-off check (which file types are a deliverable, whether a kind is graded) and the rules digest (each kind's words and the road's
command for it) read the registry, data/deliverables.yaml, never a list of their own. A hook runs inside a tool call, so the registry as
`deliver.load()` resolves it is kept as JSON in the plugin's work folder (only one that exists already: a hook never makes the plugin's
folder in a project it was not used in), named by the registry's and deliver.py's own size and time: a
hook reads PyYAML and the YAML file only when one of them changed (importing PyYAML and parsing the registry was most of the time a
hand-over added). Nothing here prints or raises past its caller's guard; it reaches no network.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
_D: dict = {}


def _fast_yaml(path):
    """The registry parsed with libyaml when PyYAML has it: the pure-Python parser takes about 100 ms, libyaml a few."""
    import yaml
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def _cache_file(d, cwd) -> Path | None:
    try:
        import hashlib

        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import hook_log
        work = hook_log.workdir_for(str(cwd) if cwd else None)
        if not work.is_dir():
            return None                                  # a folder the plugin never worked in gets no folder of the plugin's from a hook
        key = "|".join(f"{p}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in (Path(d.REGISTRY), Path(d.__file__)))
        return work / "cache" / f"deliverables-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json"
    except Exception:                                    # noqa: BLE001
        return None


def deliver(cwd=None):
    """scripts/deliver.py with its registry loaded (from the JSON kept in the work folder when it is current)."""
    if "m" in _D:
        return _D["m"]
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import deliver as d
    if "doc" not in d._CACHE:
        cf = _cache_file(d, cwd)
        try:
            doc = json.loads(cf.read_text(encoding="utf-8")) if cf is not None and cf.is_file() else None
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("kinds"), dict):
            d._CACHE["doc"] = doc
        else:
            keep = d.gc.load_yaml
            d.gc.load_yaml = _fast_yaml
            try:
                doc = d.load()
            finally:
                d.gc.load_yaml = keep
            if cf is not None:
                try:
                    cf.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cf.with_name(f"{cf.name}.{os.getpid()}.tmp")
                    tmp.write_text(json.dumps(doc, default=str), encoding="utf-8")
                    tmp.replace(cf)
                except OSError:
                    pass
    _D["m"] = d
    return d


def road_command(name: str, k: dict) -> str:
    """The road's command for a kind: `gmap.py make <kind>` for a made kind (`--files` when the kind has no builder command), else
    `gmap.py build`, with `--as` for the kinds the road's build verb takes by name (map, web, sheet, atlas; a cube page and a polyhedral
    map are built as what their MapSpec is)."""
    if k.get("road") == "make":
        return f"gmap.py make {name}" + ("" if k.get("command") else " --files FILE")
    return f"gmap.py build --as {name}" if name in ("web", "sheet", "atlas") else "gmap.py build"
