#!/usr/bin/env python3
"""modules: the plugin's reference pages that are not skills (1.0.1).

    modules.py list [--kind utility|knowledge|pipeline] [--json]     every module: name, kind, what it covers
    modules.py read NAME [NAME ...]                                 print the module (or several), without its front matter

Helpers, knowledge pages and pipeline guides live in modules/, not skills/. A skill names the modules it needs and when to read each; Claude
reads them with this script. They are not skills because the host lists every skill's description to the model on every turn (a fixed budget
shared with every other installed plugin) and refuses to load a skill marked disable-model-invocation, so a hidden helper skill could never be
read. A module costs nothing until it is read, and reading it through this script is one line in a map trace.

Exit codes: 0 done, 2 usage or an unknown module name (the closest names are suggested).
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

MODULES = Path(__file__).resolve().parent.parent / "modules"
FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
KINDS = (("UTILITY", "utility"), ("KNOWLEDGE", "knowledge"), ("PIPELINE", "pipeline"))
HEADER = ("[{name}: {kind} module of this map plugin. Another module named in it is read the same way: "
          "modules.py read NAME. Modules are never loaded with the Skill tool.]")


def _front(text: str) -> tuple[dict, str]:
    m = FRONT.match(text)
    if not m:
        return {}, text
    meta: dict = {}
    key = None
    for line in m.group(1).splitlines():
        km = re.match(r"^([\w-]+):\s*(.*)$", line)
        if km:
            key, val = km.group(1), km.group(2).strip()
            meta[key] = "" if val in (">", "|", ">-", "|-") else val.strip("'\"")
        elif key and line.startswith((" ", "\t")):
            meta[key] = (meta[key] + " " + line.strip()).strip()
    return meta, text[m.end():]


def kind_of(desc: str) -> str:
    d = (desc or "").strip().upper()
    for prefix, kind in KINDS:
        if d.startswith(prefix):
            return kind
    return "utility"


def catalog() -> list[dict]:
    out = []
    for p in sorted(MODULES.glob("*.md")):
        meta, _ = _front(p.read_text(encoding="utf-8"))
        desc = " ".join((meta.get("description") or "").split())
        out.append({"name": p.stem, "kind": kind_of(desc), "description": re.sub(r"^[A-Z ]+-\s*", "", desc)})
    return out


FOR_MARK = re.compile(r"^<!-- for: ([^>]*?) -->\s*$", re.M)


def sections_for(body: str, intent: str | None) -> str:
    """5.20.0 (audit B1): a module marked with `<!-- for: a, b -->` lines is read in part: what comes before the first mark, every section
    marked `all`, and the sections marked with this intent. With no intent, or no marks, the whole page (marks removed)."""
    parts = FOR_MARK.split(body)
    if len(parts) == 1:
        return body
    keep = [parts[0]]
    for tags, text in zip(parts[1::2], parts[2::2]):
        names = {t.strip() for t in tags.split(",")}
        if intent is None or "all" in names or intent in names:
            keep.append(text)
    return "".join(keep)


def intents() -> list[str]:
    """The intents a map can have (data/intents/<name>.yaml), the names `--for` takes."""
    return sorted(p.stem for p in (MODULES.parent / "data" / "intents").glob("*.yaml"))


def pipeline_doc(name: str) -> dict | None:
    """5.20.0 (run day 2, item 5): a pipeline's own record (inputs, options, params, stages) from pipelines.py's registry, or None."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pipelines
        return next((r for r in pipelines.listing() if r["id"] == name), None)
    except Exception:  # noqa: BLE001 - a module still reads without the registry
        return None


def pipeline_options(r: dict, whole: bool) -> str:
    """The pipeline's inputs, options and params as the registry declares them, with the plan and run lines; `whole` adds its purpose and
    stages (the guide of a pipeline that has no page of its own)."""
    L = []
    if whole:
        L += [f"# {r['title']} (`{r['id']}`)", "", r["purpose"], "",
              "This pipeline has no guide page of its own; this is its record in the pipeline registry (pipelines.py). Plan it, show the "
              "cost, and run it only with the person's yes and the plan's token.", ""]
    L += ["## Inputs, options and params (from the pipeline registry)", ""]
    for k, v in (r.get("inputs") or {}).items():
        L.append(f"- input `{k}`: {v}  (`--input {k}=...`" + (f" or `--{k.replace('_', '-')}`" if k in ("spec", "page", "dataset", "request", "file_id", "files", "layers") else "") + ")")
    for k, v in (r.get("options") or {}).items():
        L.append(f"- option `{k}`: {v}  (`--option {k}=...`)")
    for k, v in (r.get("params") or {}).items():
        L.append(f"- param `{k}`: {v}  (`--param {k}=...`, not part of the plan)")
    if whole and r.get("stages"):
        L += ["", "## Stages", ""] + [f"{i}. {st}" for i, st in enumerate(r["stages"], 1)]
    L += ["", "```bash", f'python3 "$GMAP_ROOT/scripts/pipelines.py" plan {r["id"]} --input KEY=VALUE [--option KEY=VALUE ...]',
          f'python3 "$GMAP_ROOT/scripts/pipelines.py" run {r["id"]} --input KEY=VALUE [--option KEY=VALUE ...] --confirm <the plan\'s token>', "```"]
    return "\n".join(L) + "\n"


def read(name: str, intent: str | None = None) -> str:
    p = MODULES / f"{name}.md"
    pipe = pipeline_doc(name)
    if not p.is_file():
        if pipe:                                           # 5.20.0 (run day 2, item 5): "read flythrough" had no module
            return HEADER.format(name=name, kind="pipeline") + "\n\n" + pipeline_options(pipe, whole=True)
        near = difflib.get_close_matches(name, [x.stem for x in MODULES.glob("*.md")], n=3, cutoff=0.5)
        raise KeyError(f"no module '{name}'" + (f"; did you mean {', '.join(near)}?" if near else "; run modules.py list"))
    meta, body = _front(p.read_text(encoding="utf-8"))
    body = sections_for(body, intent)
    head = HEADER.format(name=name, kind=kind_of(meta.get("description", "")))
    if intent and FOR_MARK.search(p.read_text(encoding="utf-8")):
        head += f" (the part for a {intent} map; without --for, the whole page)"
    if pipe:                                               # 5.20.0: a pipeline's page ends with every option it takes (they were in `list` only)
        body = body.rstrip("\n") + "\n\n" + pipeline_options(pipe, whole=False)
    return head + "\n\n" + body.lstrip("\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--kind", choices=[k for _, k in KINDS])
    ls.add_argument("--json", action="store_true")
    rd = sub.add_parser("read")
    rd.add_argument("names", nargs="+")
    rd.add_argument("--for", dest="intent", help="5.20.0: the map's intent (choropleth, site-map, terrain ...): read only the parts of a page for it")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        rows = [r for r in catalog() if not a.kind or r["kind"] == a.kind]
        if a.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{r['name']:<26} {r['kind']:<10} {r['description'][:110]}")
        return 0
    if a.intent and a.intent not in intents():
        # 5.24.0 (spec one-contract W9; audit SK-17): an intent that is not one was read as an intent with no sections of its own, so a
        # misspelt name read the same page as `imagery` did, without a word
        near = difflib.get_close_matches(a.intent, intents(), n=3, cutoff=0.5)
        print(f"modules: --for {a.intent} is not an intent" + (f" (did you mean {', '.join(near)}?)" if near else "")
              + f"; the intents are {', '.join(intents())}", file=sys.stderr)
        return 2
    try:
        texts = [read(n, a.intent) for n in a.names]
    except KeyError as e:
        print(f"modules: {e.args[0]}", file=sys.stderr)
        return 2
    print("\n\n".join(texts))
    try:                                                   # 5.20.0 (audit C3): which modules a session read, and how much, in the ledger
        import gmap_common as _gc
        _gc.ledger_note(modules_read=[{"name": n, "bytes": len(t.encode("utf-8"))} for n, t in zip(a.names, texts)])
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
