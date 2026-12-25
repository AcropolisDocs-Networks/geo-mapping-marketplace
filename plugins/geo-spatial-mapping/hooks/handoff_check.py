#!/usr/bin/env python3
"""handoff_check: before a deliverable is handed to the person, say what its record says must be said (5.20.0, audit A10; 5.24.0 W3).

A deliverable is handed over by sending a file (SendUserFile), writing it to the person's computer (device_commit_files) or publishing it
as an Artifact (a page, or files beside it). This hook reads those calls only. For every file they name (a relative path is read from the
event's `cwd`; an Artifact's `files` from its `root`; a zip by the names in its listing, never unpacked) that is this plugin's, it finds
the build's record with `deliver.record_path` (or, for a copy whose record did not travel, the record in the plugin's work folders whose
`file_hashes` holds the file's hash) and adds one line per thing that must be said:

    no record           made off the road, or a copy whose record did not travel
    BLOCK               built with blocking findings (which)
    stale               the file is not the one its record describes (its hash differs), the record is a draft's, or the map was built again
                        with other layers, data or credits after this file was made from it (the job's display.json, 5.27.0)
    not graded          the grade was not made (why), or the kind is graded and its record has no verdict
    below the floor     the statement to say, word for word; or that repairs are still pending
    terms not met       a source's terms are not met (the terms register, MAP-LIC-019)

A graded deliverable above the floor with a current record gets no line. The kinds, their file types and whether a kind is graded come
from the registry (data/deliverables.yaml) through scripts/deliver.py, read once a process and only when a call names a file. It never
refuses the call (exit 0 always), reads no file content beyond the records, a zip's listing and, for a file with no record, its hash and
the plugin's mark, and reaches no network.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 5.24.0 (spec one-contract W3; audit REC-08): an Artifact publish hands a page over as surely as SendUserFile; it was never read
TOOLS = re.compile(r"^SendUserFile$|device_commit_files$|(?:^|__)Artifact$")
DATE_TAG = re.compile(r"^(?P<head>.+)_(?P<tag>[a-z]+)(?P<tail>_v\d{8}(?:_[a-z0-9-]+)*)$", re.I)
MAX_LINES = 24
MAX_JOBS = 60
MAX_RECORDS = 400
MAX_HASHED = 12

_D: dict = {}


def wants(event: dict) -> bool:
    """True for the calls that hand a file over (dispatch.py routes them here)."""
    return bool(TOOLS.search(str(event.get("tool_name") or "")))


# ---------------------------------------------------------------------------------------------------------------- the registry, once
def deliver():
    """scripts/deliver.py with its registry loaded, once a process (hooks/hook_registry.py; 5.24.0 W3: the file types and kinds are the
    registry's, not a list here)."""
    if "m" in _D:
        return _D["m"]
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import hook_registry
    d = hook_registry.deliver(_D.get("cwd"))
    _D["m"] = d
    _D["ext"] = set(d.extensions())
    return d


# ---------------------------------------------------------------------------------------------------------------- the files handed over
def _resolve(s, base: Path | None) -> Path | None:
    if not isinstance(s, str) or not s.strip():
        return None
    p = Path(s).expanduser()
    if not p.is_absolute() and base is not None:
        p = base / p
    return p


def paths_of(event: dict) -> list[Path]:
    """Every local file the call hands over, relative paths resolved against the event's `cwd` (an Artifact's `files` against its `root`)."""
    tool = str(event.get("tool_name") or "")
    ti = event.get("tool_input") or {}
    if not isinstance(ti, dict):
        return []
    cwd = Path(str(event.get("cwd"))) if event.get("cwd") else None
    raw: list[tuple[object, Path | None]] = []
    if tool.endswith("Artifact"):
        if str(ti.get("action") or "publish") != "publish" or ti.get("from_url"):
            return []                                    # a read, list, delete or a server-side copy hands nothing new over
        root = _resolve(ti.get("root"), cwd) if ti.get("root") else cwd
        raw.append((ti.get("file_path"), cwd))
        raw += [(x, cwd) for x in ti.get("file_paths") or []]
        files = ti.get("files")
        if isinstance(files, dict):
            for src in files.values():
                raw.append((src.get("from") if isinstance(src, dict) else src, root))
        elif isinstance(files, list):
            raw += [(e.get("path"), root) for e in files if isinstance(e, dict)]
    else:
        for f in ti.get("files") or []:
            if isinstance(f, str):
                raw.append((f, cwd))
            elif isinstance(f, dict):                    # device_commit_files: the staged copy is the one this side can read
                cands = [_resolve(f.get(k), cwd) for k in ("stagedPath", "devicePath", "path") if f.get(k)]
                hit = next((c for c in cands if c is not None and c.is_file()), None)
                raw.append((str(hit) if hit else None, None))
    out: list[Path] = []
    for s, base in raw:
        p = _resolve(s, base)
        if p is not None and p.is_file() and p not in out:
            out.append(p)
    return out


# ---------------------------------------------------------------------------------------------------------------- records
def _record_of(p: Path) -> Path | None:
    """deliver.record_path, then the same with a variant's tag taken from before its date (`_social_v20261209.png`, map_export's
    variants), which record_path does not strip."""
    d = deliver()
    rec = d.record_path(p)
    if rec is None:
        m = DATE_TAG.match(p.stem)
        if m:
            rec = d.record_path(p.with_name(m["head"] + m["tail"] + p.suffix))
    return rec


def _work_folders(cwd) -> list[Path]:
    out: list[Path] = []
    try:
        import hook_log
        out.append(hook_log.workdir_for(str(cwd) if cwd else None))
    except Exception:                                    # noqa: BLE001
        pass
    out.append(Path.home() / ".geo-mapping")
    seen: list[Path] = []
    for w in out:
        if w.is_dir() and w.resolve() not in [s.resolve() for s in seen]:
            seen.append(w)
    return seen


def _record_dirs(work: Path) -> list[Path]:
    dirs: list[Path] = []
    try:
        jobs = sorted(work.glob("jobs/*/job.json"), key=lambda q: q.stat().st_mtime, reverse=True)[:MAX_JOBS]
    except OSError:
        jobs = []
    for jf in jobs:
        try:
            doc = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        dirs += [jf.parent, jf.parent / "out"]
        for b in (doc.get("builds") or []) + (doc.get("deliverables") or []):
            for f in (b.get("files") or []) if isinstance(b, dict) else []:
                fp = Path(str(f))
                dirs.append(fp if fp.is_dir() else fp.parent)
        if doc.get("spec"):
            o = Path(str(doc["spec"])).parent / "out"
            dirs.append(o)
            try:
                dirs += [x for x in o.glob("*/") if x.is_dir()] + [x for x in o.glob("*/*/") if x.is_dir()]
            except OSError:
                pass
    return dirs


def index(cwd) -> dict:
    """{"hash": {sha16: (record, file name)}, "name": {file name: record}, "older": [(record, file)]}: the records in the plugin's work
    folders (each job's build and output folders), so a copy handed over from somewhere else is matched to the record of the file it
    copies. Built once a process, on demand. A record written before file hashes were kept lists its files under "older"."""
    key = ("idx", str(cwd))
    if key in _D:
        return _D[key]
    d = deliver()
    by_hash: dict = {}
    by_name: dict = {}
    older: list = []
    seen: set = set()
    for work in _work_folders(cwd):
        for folder in _record_dirs(work):
            try:
                recs = list(folder.glob("*.result.json")) if folder.is_dir() else []
            except OSError:
                continue
            for rp in recs:
                if rp in seen or len(seen) >= MAX_RECORDS:
                    continue
                seen.add(rp)
                doc = d.read_record(rp) or {}
                fh = doc.get("file_hashes") or {}
                for name, h in fh.items():
                    by_hash.setdefault(str(h), (rp, str(name)))
                for f in doc.get("files") or []:
                    nm = Path(str(f)).name
                    by_name.setdefault(nm, rp)
                    if nm not in fh:
                        older.append((rp, Path(str(f))))
    _D[key] = {"hash": by_hash, "name": by_name, "older": older}
    return _D[key]


def copy_of(p: Path, cwd) -> tuple[Path, str] | None:
    """(record, the original's file name) of the file this one is a byte-for-byte copy of, or None. A file of an older record is hashed only
    when its size is the copy's (at most MAX_HASHED of them), so a large work folder costs a stat per file, not a hash."""
    d = deliver()
    h = d.sha16(p)
    if not h:
        return None
    idx = index(cwd)
    hit = idx["hash"].get(h)
    if hit:
        return hit
    try:
        size = p.stat().st_size
    except OSError:
        return None
    hashed = 0
    for rp, f in idx["older"]:
        try:
            if f.stat().st_size != size:
                continue
        except OSError:
            continue
        hashed += 1
        if d.sha16(f) == h:
            return rp, f.name
        if hashed >= MAX_HASHED:
            break
    return None


def _marked(p: Path) -> bool:
    """The plugin's mark inside the file (map_trace.plugin_mark's test: the PNG's BrandPack text, the encoder line of a video, the page's
    generator, the SVG's edition attribute, the PDF's producer), for a file with no record and a name of its own."""
    d = deliver()
    if hasattr(d, "has_mark"):
        return bool(d.has_mark(p))
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            head = fh.read(400_000)
            if p.suffix.lower() in (".mp4", ".webm") and size > 400_000:
                fh.seek(max(0, size - 400_000))
                head += fh.read(400_000)
    except OSError:
        return False
    suf = p.suffix.lower()
    if suf == ".png":
        return b"BrandPack" in head or (b"Software" in head and b"geo-mapping" in head)
    if suf in (".mp4", ".webm", ".gif"):
        return any(m in head for m in (b"geo-mapping", b"geo-spatial-mapping", b"BrandPack", b"brand_pack"))
    if suf in (".html", ".htm", ".svg"):
        return b"data-map-edition" in head or (b'name="generator"' in head and b"geo-mapping" in head)
    if suf == ".pdf":
        return b"geo-mapping" in head
    return False


# ---------------------------------------------------------------------------------------------------------------- what must be said
def _quality(doc: dict) -> dict | None:
    q = doc.get("quality")
    if isinstance(q, dict) and q.get("of") and q.get("graded") is None and q.get("floor_met") is None:
        other = deliver().read_record(q["of"]) or {}         # a new DPI of the graded picture carries that picture's grade
        q = {**(other.get("quality") or {}), **{k: v for k, v in q.items() if v is not None}}
    return q if isinstance(q, dict) else None


def _grade_state(q: dict) -> tuple[bool | None, str | None, bool | None, str | None]:
    """(graded, why not, floor met, statement) from a quality block in the 5.24.0 shape or the 5.20.0 one (`stop`, `shipped`)."""
    stop = str(q.get("stop") or "")
    graded = q.get("graded")
    if graded is None:
        graded = False if stop.startswith("not graded") else (True if (q.get("shipped") or q.get("floor_met") is not None) else None)
    why = q.get("why_not") or (stop.split(":", 1)[1].strip() if stop.startswith("not graded:") else None)
    floor = q.get("floor_met")
    if floor is None:
        floor = (q.get("shipped") or {}).get("floor_met")
    return graded, why, floor, q.get("statement")


def _map_moved_on(doc: dict) -> bool:
    deliver()                                            # the scripts on the path
    try:
        from display import record
        return record.stale(doc)
    except Exception:                                    # noqa: BLE001 - a job folder that cannot be read says nothing about the file
        return False


def lines_for(p: Path, doc: dict, rec: Path, *, label: str | None = None, check_hash: bool = True) -> list[str]:
    """The lines a file's record asks to be said at hand-over ([] for a graded build above the floor whose record is current)."""
    d = deliver()
    name = label or p.name
    out: list[str] = []
    kind = str(doc.get("kind") or d.kind_of_file(p))
    if doc.get("blocked"):
        ids = sorted({str(f.get("id")) for f in doc.get("findings") or [] if isinstance(f, dict) and f.get("severity") == "BLOCK" and f.get("id")})
        out.append(f"{name}: built with BLOCK finding(s) {', '.join(ids)}; fix them or say so when you hand it over")
    is_draft_file = "_draft" in p.stem
    if is_draft_file:
        out.append(f"{name}: a draft, not the finished build: build it on the road (gmap.py build) and grade it, or say it is a draft when "
                   "you hand it over")
        return out
    if doc.get("draft"):
        out.append(f"{name}: stale: its record ({rec.name}) is a draft's, not this finished file's; build it on the road (gmap.py build) "
                   "so the record and the grade are of this file, or say so when you hand it over")
        return out
    fh = doc.get("file_hashes") or {}
    if check_hash and fh.get(p.name) and d.sha16(p) not in (None, fh[p.name]):
        out.append(f"{name}: stale: the file changed after its build (its hash is not the one in {rec.name}); build it again on the road "
                   "so the record and the grade are of this file, or say it was changed after the build")
    if _map_moved_on(doc):
        again = f"gmap.py make {kind}" if kind in d.made_kinds() else "gmap.py build"
        out.append(f"{name}: stale: the map was built again with other layers, data or credits after this file was made; make it again ({again}), "
                   "or say it shows the earlier map")
    q = _quality(doc)
    try:
        graded_kind = d.applies(kind, "grade")
    except Exception:                                    # noqa: BLE001 - a kind the registry does not know is graded like a map
        graded_kind = True
    if graded_kind:
        grade_cmd = f"gmap.py grade --of {kind}" if kind in d.made_kinds() else "gmap.py grade"
        if q is None:
            out.append(f"{name}: not graded (its record has no verdict): say so when you hand it over, or grade it first ({grade_cmd})")
        else:
            graded, why, floor, statement = _grade_state(q)
            if graded is False:
                out.append(f"{name}: not graded ({why or 'no reason recorded'}): say so when you hand it over")
            elif graded is None or floor is None:
                out.append(f"{name}: not graded: its grade is not finished ({grade_cmd} says what is left); finish it, or say it is not graded")
            elif floor is False and statement:
                out.append(f'{name}: below the quality floor; say this when you hand it over, word for word: "{statement}"')
            elif floor is False:
                out.append(f"{name}: below the quality floor and still in repair ({grade_cmd} lists the levers): repair it, or say it is below "
                           "the floor when you hand it over")
            sha = q.get("picture_sha")
            if graded and sha and fh and sha not in fh.values():
                out.append(f"{name}: stale: its grade is of an earlier picture than the one recorded now; grade it again ({grade_cmd}), or say so")
    terms = doc.get("terms") if isinstance(doc.get("terms"), dict) else {}
    unmet = int(((terms.get("summary") or {}).get("not met")) or 0)
    lic19 = any(isinstance(f, dict) and f.get("id") == "MAP-LIC-019" for f in doc.get("findings") or [])
    if unmet or lic19:
        reg = next((Path(str(f)).name for f in terms.get("files") or [] if str(f).lower().endswith(".md")), None)
        what = f"{unmet} source(s)" if unmet else "MAP-LIC-019"
        out.append(f"{name}: a licence term is not met ({what}{'; ' + reg if reg else ''}): meet it, or say which and why when you hand it over")
    return out


def _no_record(name: str) -> str:
    return (f"{name}: no build record (result.json) beside it or in the plugin's work folders (MAP-RUN-006): made off the road, or a copy "
            "whose record did not travel with it; say so when you hand it over")


def _zip_lines(p: Path, cwd) -> list[str]:
    """A zip is read by its listing: each member that is this plugin's is named with what its record (beside the zip or in the work
    folders) says; the members are never unpacked."""
    import zipfile
    d = deliver()
    try:
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
    except (OSError, zipfile.BadZipFile, ValueError):
        return []
    base = {Path(n).name for n in names}
    out: list[str] = []
    for n in names:
        nm = Path(n).name
        if Path(nm).suffix.lower() not in _D["ext"] or nm.endswith((".result.json", ".provenance.json")):
            continue
        stem = d._stem_of(nm)
        ours = bool(d.MAP_NAME.search(nm)) or f"{stem}.provenance.json" in base or f"{stem}.result.json" in base
        if not ours:
            continue
        rec = _record_of(p.parent / nm) or index(cwd)["name"].get(nm)
        doc = d.read_record(rec) if rec else None
        if doc is not None:
            out += lines_for(p.parent / nm, doc, Path(rec), label=f"{p.name}: {nm}", check_hash=False)
        elif f"{stem}.result.json" not in base:          # a record that travels inside the zip is the person's to read; one that never was is said
            out.append(_no_record(f"{p.name}: {nm}"))
    return out


def check(paths, cwd=None) -> list[str]:
    """The hand-over lines for these files (strings or Paths; relative ones against `cwd`)."""
    lines: list[str] = []
    _D.setdefault("cwd", str(cwd) if cwd else None)
    for s in paths:
        p = _resolve(str(s), Path(str(cwd)) if cwd else None)
        if p is None or not p.is_file():
            continue
        suf = p.suffix.lower()
        d = deliver()
        if suf not in _D["ext"]:                         # the registry's file types: a note, a CSV or a holiday JPEG is not a deliverable
            continue
        rec = _record_of(p)
        label = None
        check_hash = True
        if rec is None:
            hit = copy_of(p, cwd)
            if hit:
                rec, orig = hit
                label = p.name if orig == p.name else f"{p.name} (a copy of {orig}, whose record did not travel)"
                check_hash = False
        doc = d.read_record(rec) if rec else None
        if rec is not None and doc is None:
            lines.append(f"{label or p.name}: its record ({Path(rec).name}) could not be read: build it again on the road, or say what it "
                         "is when you hand it over")
            continue
        if doc is None:
            if suf == ".zip":
                lines += _zip_lines(p, cwd)
                continue
            if d.is_ours(p) or _marked(p):
                lines.append(_no_record(p.name))
            continue
        lines += lines_for(p, doc, Path(rec), label=label, check_hash=check_hash)
        if suf == ".zip":
            lines += _zip_lines(p, cwd)
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"... and {len(lines) - MAX_LINES} more line(s): gmap.py review lists every deliverable's state"]
    return lines


def handle(event: dict) -> int:
    if not wants(event):
        return 0
    try:
        lines = check(paths_of(event), event.get("cwd"))
    except Exception:                                    # noqa: BLE001 - a hand-over is never held up by the check
        return 0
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
