#!/usr/bin/env python3
"""deliver: the contract every deliverable keeps, in one place (5.24.0; docs/spec-one-contract-2026-12-09.md).

The print map's builder had the whole contract in its own `finish()`: what does not apply is left out and counted, findings are sorted,
`--strict` is honoured, a result record is written beside the files. The other builders (a page, a sheet, an atlas, the videos, slides,
story outputs, exports) each kept a different part of it, written by hand, and drifted. This module is that finish for all of them:

    kinds(), kind(name), stage(kind, stage)          the registry (data/deliverables.yaml): what each kind keeps, or why not
    Checks                                           the ledger of lint families: ran, skipped (why), crashed (MAP-RUN-005, never silent)
    finding(id, severity, message, detail)           one shape for a finding
    finish(kind, ...)                                the shared finish: not-applicable, sort, blocked, strict, the record, the job link
    write_record(res, out_dir) / record_path(file)   `<stem>.result.json` (schemas/result.schema.json), and the one way to find a file's record
    read_record(path), validate(res)
    extensions(), kind_of_file(path), is_ours(path)  one table of file types and one test of "a file this plugin made"
    file_checks(path, plan, checks=, size_mm=, dpi=) the output and brand guards of one written file, by its type (svg, pdf, png, html, mp4, pptx)

    deliver.py kinds | show KIND | check RESULT.json | record FILE

Reads no network. Never changes a deliverable: it writes the record and, when the MapSpec belongs to a job, one line in that job.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

RESULT_VERSION = 1
REGISTRY = HERE.parent / "data" / "deliverables.yaml"
SCHEMA = HERE.parent / "schemas" / "result.schema.json"
STAGES = ("rules", "lints", "record", "readings", "cold_read", "grade", "handoff")
SEV = {"BLOCK": 0, "WARN": 1, "INFO": 2}
HASH_MAX_BYTES = 400_000_000
# endings a working or variant file carries after the deliverable's stem; a file with one shares the record of the stem without it
VARIANT_ENDINGS = ("_draft", "_mute", "_methods", "_geo", "_social", "_transparent", "_bleed", "_poster", "_thumb", "_preview", "_inkscape",
                   "_outline", "_contact", "_index")
MAP_NAME = re.compile(r"_v\d{8}(?:_[a-z0-9-]+)*\.[a-z0-9]+$", re.I)

_CACHE: dict = {}


class DeliverError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------- the registry
def load() -> dict:
    """The registry with every `same_as` resolved, so each kind stands whole. Raises DeliverError on a kind that names no known one."""
    if "doc" in _CACHE:
        return _CACHE["doc"]
    import yaml  # 5.24.0 (W3, hooks R1): libyaml parses the registry in a few ms, the pure-Python loader in about 100 (every hook reads it)
    doc = yaml.load(REGISTRY.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
    raw = doc.get("kinds") or {}
    out: dict = {}

    def resolve(name: str, seen: tuple = ()) -> dict:
        if name in out:
            return out[name]
        if name not in raw:
            raise DeliverError(f"deliverables.yaml: '{name}' is not a kind")
        if name in seen:
            raise DeliverError(f"deliverables.yaml: '{name}' is the same as itself")
        k = dict(raw[name] or {})
        base = k.pop("same_as", None)
        if base:
            b = dict(resolve(str(base), seen + (name,)))
            add = list(k.pop("lints_add", []) or [])
            notes = {**(b.get("notes") or {}), **(k.get("notes") or {})}
            b.pop("main", None)                        # being about a job is said per kind, never inherited
            k = {**b, **k}
            if add:
                k["lints"] = list(k.get("lints") or []) + [x for x in add if x not in (k.get("lints") or [])]
            if notes:
                k["notes"] = notes
        if k.get("road") == "make" and "make" not in (k.get("next") or {}):
            k["next"] = {"make": "review" if isinstance(k.get("grade"), dict) and "na" in k["grade"] else "grade", "grade": "review"}
        k["name"] = name
        out[name] = k
        return k

    for n in raw:
        resolve(n)
    _CACHE["doc"] = {**doc, "kinds": out}
    return _CACHE["doc"]


def kinds() -> dict:
    return load()["kinds"]


def kind(name: str) -> dict:
    k = kinds().get(str(name))
    if k is None:
        raise DeliverError(f"'{name}' is not a kind of deliverable; one of: {', '.join(kinds())}")
    return k


def main_kinds() -> list[str]:
    """The kinds a job is about (gmap.py build makes them)."""
    return [n for n, k in kinds().items() if k.get("main")]


def made_kinds() -> list[str]:
    """The kinds made from a job's map (gmap.py make)."""
    return [n for n, k in kinds().items() if k.get("road") == "make"]


def built_as(kind_name: str) -> str:
    """The kind the road builds a kind as: a main kind written `same_as` another main kind (cube as web, polyhedral as map) is built as that
    one; every other kind as itself."""
    if "raw" not in _CACHE:
        _CACHE["raw"] = (gc.load_yaml(REGISTRY) or {}).get("kinds") or {}
    base = (_CACHE["raw"].get(str(kind_name)) or {}).get("same_as")
    return str(base) if base and kind(kind_name).get("main") and kind(str(base)).get("main") else str(kind_name)


def road_kinds() -> list[str]:
    """The main kinds `gmap.py draft|build --as` takes: map, web, sheet, atlas (a cube and a polyhedral map are built as a page and a map)."""
    return [n for n in main_kinds() if built_as(n) == n]


def stage(kind_name: str, stage_name: str):
    """What a kind keeps of a stage: its value, or {"na": reason}."""
    if stage_name not in STAGES:
        raise DeliverError(f"'{stage_name}' is not a stage; one of: {', '.join(STAGES)}")
    v = kind(kind_name).get(stage_name)
    return {"na": "not stated in the registry"} if v is None else v


def applies(kind_name: str, stage_name: str) -> bool:
    v = stage(kind_name, stage_name)
    return not (isinstance(v, dict) and "na" in v)


def families() -> dict:
    return load().get("families") or {}


def families_for(kind_name: str, draft: bool = False) -> list[str]:
    """The lint families a builder of this kind runs. In a draft the families marked `draft: skipped` are left to the full build."""
    v = stage(kind_name, "lints")
    names = list(v) if isinstance(v, list) else []
    if draft:
        fam = families()
        names = [n for n in names if (fam.get(n) or {}).get("draft") != "skipped"]
    return names


def words(kind_name: str) -> str:
    return str(kind(kind_name).get("words") or kind_name)


def extensions(kind_name: str | None = None) -> tuple[str, ...]:
    """File types of one kind, or of every kind (the one list the hooks, the trace and the evaluator share)."""
    if kind_name:
        return tuple(str(e).lower() for e in kind(kind_name).get("extensions") or [])
    out: list[str] = []
    for k in kinds().values():
        for e in k.get("extensions") or []:
            if str(e).lower() not in out:
                out.append(str(e).lower())
    return tuple(out)


PICTURE_EXT = (".png", ".svg", ".pdf", ".jpg", ".jpeg", ".webp", ".tif")
PAGE_EXT = (".html", ".htm")
VIDEO_EXT = (".mp4", ".gif", ".webm", ".mov")
DECK_EXT = (".pptx",)
DATA_EXT = (".kmz", ".kml", ".gpkg", ".pmtiles", ".qgz", ".qgs", ".geojson", ".zip")


def medium_of_file(path) -> str:
    """picture | page | video | deck | data | other, from the file type alone."""
    s = Path(str(path)).suffix.lower()
    return ("picture" if s in PICTURE_EXT else "page" if s in PAGE_EXT else "video" if s in VIDEO_EXT else "deck" if s in DECK_EXT
            else "data" if s in DATA_EXT else "other")


def kind_of_file(path, hint: str | None = None) -> str:
    """The kind a file most likely is, when nothing recorded it: the hint when it is a kind, else by file type."""
    if hint and hint in kinds():
        return hint
    return {"picture": "map", "page": "web", "video": "video.timelapse", "deck": "slides", "data": "export.data"}.get(medium_of_file(path), "map")


# ---------------------------------------------------------------------------------------------------------------- findings and the ledger
def finding(fid: str, severity: str, message: str, detail=None, **extra) -> dict:
    """One shape for a finding: id, severity, message, detail (None when there is none), then any keys a lint adds (layer, fix, entry)."""
    if severity not in SEV:
        raise DeliverError(f"{fid}: '{severity}' is not a severity (BLOCK, WARN, INFO)")
    return {"id": fid, "severity": severity, "message": message, "detail": detail, **extra}


def normalise(findings) -> list[dict]:
    """Every finding with the four keys, a known severity and a string message; anything that is not a finding is dropped and counted by
    the caller's ledger (it never happens in the plugin's own lints; a registered step may return anything)."""
    out = []
    for f in findings or []:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        sev = f.get("severity") if f.get("severity") in SEV else "WARN"
        out.append({**f, "severity": sev, "message": str(f.get("message") or ""), "detail": f.get("detail")})
    return out


class Checks:
    """The ledger of what was checked. Every family a builder runs is named with how it ended, so a family that stopped running is seen in
    the record (and by the golden jobs and the wiring check), and one that crashed is a finding, never a silent pass (audit L-07)."""

    def __init__(self) -> None:
        self._led: dict[str, dict] = {}
        self.findings: list[dict] = []

    def ran(self, family: str, n: int = 0) -> None:
        e = self._led.get(family)
        if e and e.get("state") == "ran":
            e["findings"] = int(e.get("findings") or 0) + int(n)
        elif not e or e.get("state") != "crashed":
            self._led[family] = {"state": "ran", "findings": int(n)}

    def skipped(self, family: str, why: str) -> None:
        if family not in self._led:
            self._led[family] = {"state": "skipped", "why": str(why)[:200]}

    def crashed(self, family: str, ex) -> None:
        why = f"{type(ex).__name__}: {str(ex)[:160]}" if isinstance(ex, BaseException) else str(ex)[:200]
        self._led[family] = {"state": "crashed", "why": why}
        self.findings.append(finding("MAP-RUN-005", "WARN", f"the {family} check could not run ({why}); what it would have found is missing "
                                                            "from this result", {"family": family}))

    def run(self, family: str, fn, *, count=None, default=None):
        """Run one family. -> what `fn` returned; on an exception the family is `crashed`, MAP-RUN-005 is added, and `default` (else [])
        is returned. `count(result)` gives the number of findings when the result is not a list of them."""
        try:
            out = fn()
        except Exception as ex:  # noqa: BLE001 - a check that cannot run is said, and the build goes on
            self.crashed(family, ex)
            return [] if default is None else default
        try:
            n = count(out) if count else (len(out) if isinstance(out, (list, tuple)) else 0)
        except Exception:  # noqa: BLE001
            n = 0
        self.ran(family, n)
        return out

    def forget(self, family: str) -> None:
        """Drop a family's line, for one that is measured again on the whole deliverable."""
        self._led.pop(family, None)

    def merge(self, other: "Checks | dict | None", prefix: str = "") -> None:
        """Take another ledger's lines (a panel's, a page's): a family that crashed anywhere is crashed; ran counts add up."""
        led = other.ledger() if isinstance(other, Checks) else (other or {})
        for fam, e in led.items():
            if not isinstance(e, dict):
                continue
            if e.get("state") == "crashed":
                self._led[fam] = {"state": "crashed", "why": (prefix + str(e.get("why") or ""))[:200]}
            elif e.get("state") == "ran":
                self.ran(fam, int(e.get("findings") or 0))
            elif e.get("state") == "skipped":
                self.skipped(fam, str(e.get("why") or ""))
        if isinstance(other, Checks):
            self.findings += [f for f in other.findings if f not in self.findings]

    def ledger(self) -> dict:
        return {k: dict(v) for k, v in sorted(self._led.items())}

    def against(self, kind_name: str, draft: bool = False) -> list[str]:
        """The families the registry names for this kind that this ledger has no line for."""
        return [f for f in families_for(kind_name, draft) if f not in self._led]


def apply_not_applicable(findings: list[dict], applies_: dict | None) -> tuple[list[dict], dict | None]:
    """What does not apply to this kind of map is left out and counted, never a BLOCK (policy.applicability: the outcome's and the intent's
    checks_off), and so is the lesser of two findings whose advice is opposite (rules.settle). -> (the findings kept, {count, ids, why} or None)."""
    import rules
    off = set((applies_ or {}).get("checks_off") or [])
    gone = [f for f in findings if f.get("id") in off and f.get("severity") != "BLOCK"]
    kept, less = rules.settle([f for f in findings if f not in gone] if gone else findings)
    if not gone:
        return kept, less
    why = "outcome " + str((applies_ or {}).get("outcome")) + (", intent " + str(applies_["intent"]) if (applies_ or {}).get("intent") else "")
    out = {"count": len(gone), "ids": sorted({f["id"] for f in gone}), "why": why}
    if less:
        out = {"count": out["count"] + less["count"], "ids": sorted({*out["ids"], *less["ids"]}), "why": f"{why}; {less['why']}"}
    return kept, out


def sort_findings(findings: list[dict]) -> list[dict]:
    """BLOCK, WARN, INFO; a degraded map's own warning leads its severity; then by id."""
    return sorted(findings, key=lambda f: (SEV.get(f.get("severity"), 3), not f.get("degraded"), str(f.get("id"))))


def deviations_of(pol: dict | None) -> dict:
    """The deviations block of a record from policy.on_build's own dict ({dev, reverted, intent, error})."""
    pol = pol or {}
    dev = pol.get("dev")
    if dev is None:
        dev = {"line": f"deviations from the defaults: not checked ({pol.get('error') or 'no MapSpec was planned'})", "items": [], "counts": {}}
    dev = {**dev, "reverted": pol.get("reverted") or [], "intent_set": pol.get("intent") or []}
    if dev["reverted"]:
        dev["line"] = str(dev.get("line") or "") + f"; {len(dev['reverted'])} put back to the default"
        dev["unexplained_lines"] = [r_["line"] for r_ in dev["reverted"]]
    return dev


def policy_findings(pol: dict | None, checks: Checks | None = None) -> list[dict]:
    """MAP-POL-001 for each default put back (said once each, never blocking), and the rules themselves in the ledger: ran, or crashed
    with MAP-RUN-005 when policy.on_build could not read the MapSpec (it used to be one "not checked" line and nothing else, audit L-07)."""
    pol = pol or {}
    out = [finding("MAP-POL-001", "INFO", r_["line"], {"key": r_.get("key"), "asked_for": r_.get("value"), "drawn": r_.get("default")})
           for r_ in pol.get("reverted") or []]
    if checks is not None:
        if pol.get("error"):
            checks.crashed("rules", str(pol["error"]))
        elif pol.get("dev") is not None:
            checks.ran("rules", len(out))
    return out


# ---------------------------------------------------------------------------------------------------------------- the record
def _stem_of(name: str) -> str:
    """A file's stem without its working or variant endings (`x_v20261209_draft.png` -> `x_v20261209`)."""
    stem = Path(name).name
    for suf in (".result.json", ".provenance.json", ".terms.json"):
        if stem.endswith(suf):
            return stem[: -len(suf)]
    stem = Path(stem).stem
    changed = True
    while changed:
        changed = False
        for e in VARIANT_ENDINGS:
            if stem.endswith(e):
                stem, changed = stem[: -len(e)], True
        m = re.search(r"_\d{3,5}x\d{3,5}$", stem)              # a video or picture named with its pixel size
        if m:
            stem, changed = stem[: m.start()], True
    # 5.24.0 (W3, hooks R2; audit BLD-11): map_export's variants carry their tag before the version date (<stem>_social_v20261209.png)
    return re.sub(r"_(?:social|transparent|pdfa|outlined)(_v\d{8})$", r"\1", stem)


def record_name(stem: str, draft: bool = False) -> str:
    return f"{stem}{'_draft' if draft else ''}.result.json"


def _lists(rec: Path, name: str) -> bool:
    try:
        doc = json.loads(rec.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return any(Path(str(f)).name == name for f in doc.get("files") or [])


def record_path(file) -> Path | None:
    """The record of a deliverable file, or None: the record that carries the file's stem (a draft's is `<stem>_draft.result.json`), in the
    file's own folder, an `out` folder beside it or the folder above; else a record in those folders whose `files` lists the file (an
    atlas page, a story panel, a video named by its size). The one lookup the hook, the road and the trace share."""
    p = Path(str(file))
    stem = _stem_of(p.name)
    is_draft = "_draft" in p.stem
    # 5.24.0 (builders R6): an atlas page (<dest>/maps/<slug>/<page>.png) lies three folders below the atlas's record
    dirs = [p.parent, p.parent / "out", p.parent.parent, p.parent.parent.parent]
    names = [record_name(stem, True), record_name(stem)] if is_draft else [record_name(stem)]
    for d in dirs:
        for n in names:
            c = d / n
            if c.is_file():
                return c
    for d in dirs:
        try:
            cands = sorted(d.glob("*.result.json"), key=lambda q: q.stat().st_mtime, reverse=True)[:60]
        except OSError:
            continue
        for c in cands:
            if _lists(c, p.name):
                return c
    return None


def is_variant(path) -> bool:
    """A working or variant file of a deliverable, never its own picture: a draft, a mute picture, a transparent, social, bleed or PDF/A copy, a
    picture named by its pixel size (`<stem>_<tag>.png` or `<prefix>_<template>_<tag>_v<date>.png`)."""
    name = Path(str(path)).name
    if _stem_of(name) != Path(name).stem:
        return True
    return bool(re.search(r"_(?:draft|mute|transparent|social|bleed|pdfa|outlined|inkscape|poster|thumb|preview)_v\d{8}", Path(name).stem, re.I))


def read_record(path) -> dict | None:
    try:
        d = json.loads(Path(str(path)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def sha16(path) -> str | None:
    try:
        p = Path(str(path))
        if not p.is_file() or p.stat().st_size > HASH_MAX_BYTES:
            return None
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return None


def has_mark(path) -> bool:
    """5.24.0 (W3, hooks R3; audit REC-08): the file carries this plugin's mark: a provenance sidecar beside it, the PNG's Software/BrandPack
    text, the MP4 comment the encoder writes, the page's generator meta or the SVG's data-map-edition. One test for the hook and the trace."""
    p = Path(str(path))
    for side in (p.with_name(p.name + ".provenance.json"), p.with_name(p.stem + ".provenance.json")):
        if side.is_file():
            return True
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            head = fh.read(400_000)
            if p.suffix.lower() in (".mp4", ".webm") and size > 400_000:
                fh.seek(max(0, size - 400_000))           # an MP4's metadata (moov) is often at its end
                head += fh.read(400_000)
    except OSError:
        return False
    suf = p.suffix.lower()
    if suf == ".png":
        return b"BrandPack" in head or (b"Software" in head and b"geo-mapping" in head)
    if suf in (".mp4", ".webm", ".gif"):
        return b"geo-mapping" in head or b"geo-spatial-mapping" in head or b"BrandPack" in head or b"brand_pack" in head
    if suf in (".html", ".svg"):
        return b"data-map-edition" in head or (b'name="generator"' in head and b"geo-mapping" in head)
    if suf == ".pdf":
        return b"geo-mapping" in head
    return False


def is_ours(path) -> bool:
    """A file this plugin made: it has a record, or a provenance sidecar beside it, or the plugin's own file name."""
    p = Path(str(path))
    if record_path(p) is not None:
        return True
    if p.with_name(_stem_of(p.name) + ".provenance.json").is_file():
        return True
    return bool(MAP_NAME.search(p.name))


def job_of(spec_path=None) -> str | None:
    """The job a build belongs to: the road's own (GMAP_JOB), else the job whose record names this MapSpec."""
    j = os.environ.get("GMAP_JOB")
    if j:
        return j
    if spec_path:
        try:
            import job_link
            jf = job_link.job_for_spec(spec_path)
            if jf is not None:
                return jf.parent.name
        except Exception:  # noqa: BLE001 - a job link is a help
            return None
    return None


def _clean(res: dict) -> dict:
    """The record as written: no private keys (a pipeline's `_objects`), paths as strings."""
    return {k: v for k, v in res.items() if not str(k).startswith("_")}


def stamp(res: dict, kind_name: str, *, spec_path=None, checks: Checks | None = None, draft: bool = False) -> dict:
    """The keys every record carries, added in place: result_version, kind, job, draft, checks, file hashes, the time."""
    kind(kind_name)                                    # an unknown kind is a programming error, said at once
    res["result_version"] = RESULT_VERSION
    res["kind"] = kind_name
    res.setdefault("job", job_of(spec_path))
    res["draft"] = bool(draft or res.get("draft"))
    res.setdefault("blocked", any(f.get("severity") == "BLOCK" for f in res.get("findings") or []))
    res.setdefault("findings", [])
    res.setdefault("files", [])
    if checks is not None:
        res["checks"] = checks.ledger()
    res.setdefault("checks", {})
    res["at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if spec_path:
        res.setdefault("spec", str(spec_path))
        try:
            from display import record
            record.stamp(res, spec_path)
        except Exception as ex:  # noqa: BLE001 - a deliverable stands without the hash of its map, and the reader is told
            res["findings"].append(finding("MAP-RUN-005", "WARN", f"the hash of the map this shows could not be taken ({type(ex).__name__}: {str(ex)[:160]}); "
                                                                  "the hand-over cannot tell whether this file is of the map as it is now", {"family": "invariants"}))
    hashes = {}
    for f in res.get("files") or []:
        h = sha16(f)
        if h:
            hashes[Path(str(f)).name] = h
    res["file_hashes"] = hashes
    return res


def write_record(res: dict, out_dir) -> Path | None:
    """The record beside the files: `<stem>.result.json`, or `<stem>_draft.result.json` for a draft, so a draft never overwrites the
    record of the finished build it follows (audit REC-06). -> the file, or None when it could not be written."""
    try:
        stem = str(res.get("stem") or res.get("id") or "map")
        p = Path(str(out_dir)) / record_name(stem, bool(res.get("draft")))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(_clean(res), indent=2, default=str), encoding="utf-8")
        from display import record
        record.keep(res)
        return p
    except OSError:
        return None


def update_record(path, **keys) -> bool:
    """Add or replace top-level keys of a record (the road adds `readings` and `quality` after the build). False when it could not."""
    doc = read_record(path)
    if doc is None:
        return False
    doc.update(keys)
    try:
        Path(str(path)).write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
        return True
    except OSError:
        return False


def validate(res: dict) -> list[str]:
    """Problems of a record against schemas/result.schema.json, as lines ([] when it is valid)."""
    try:
        import jsonschema
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        v = jsonschema.Draft202012Validator(schema)
        return [f"{'/'.join(str(x) for x in e.path) or '(record)'}: {e.message[:200]}" for e in v.iter_errors(json.loads(json.dumps(_clean(res), default=str)))]
    except Exception as ex:  # noqa: BLE001
        return [f"the record could not be validated ({type(ex).__name__}: {str(ex)[:120]})"]


def link_job(res: dict, tool: str | None = None) -> list[str]:
    """Tell the job about a deliverable its MapSpec was built into by a builder run beside the road (a video tool, map_export, story.py
    called directly). The road's own builds (GMAP_ROAD=1) record themselves. -> the lines said; [] when there is no job or nothing new."""
    if os.environ.get("GMAP_ROAD") == "1" or res.get("draft"):
        return []
    spec = res.get("spec")
    if not spec:
        return []
    try:
        import job_link
        return job_link.record_deliverable(spec, res, tool or str(kind(res.get("kind") or "map").get("builder") or ""))
    except Exception:  # noqa: BLE001 - a record is a help, never a reason to fail the deliverable
        return []


def hold(res: dict, checks: Checks, kind_name: str) -> list[dict]:
    """The invariants on what the build drew (invariants.py), through the ledger. -> the findings. A file made from a built one carries that
    file's own line."""
    if "invariants" not in families_for(kind_name):
        return []
    if not res.get("display"):
        checks.skipped("invariants", "nothing was drawn" if not res.get("of") else "the map this shows was built before its surfaces were recorded")
        return []
    import invariants
    return checks.run("invariants", lambda: invariants.of_build(res))


def finish(kind_name: str, *, stem: str, out_dir, files, findings, checks: Checks | None = None, spec_path=None, pol: dict | None = None,
           strict: bool = False, draft: bool = False, extra: dict | None = None, write: bool = True, link: bool = True,
           written: list | None = None) -> dict:
    """The shared finish of every builder: the rules' own findings and ledger line, what does not apply left out and counted, the ledger's
    crash findings added, sorted, `blocked` set, `--strict` honoured (a blocked build leaves no files), the record written and the job told.
    `extra` are the builder's own keys (id, brand, template, report, notes, provenance, terms, ...). -> the record (a dict)."""
    checks = checks or Checks()
    fs = normalise(list(findings or []))
    if pol is not None:
        fs += policy_findings(pol, checks)
    if (extra or {}).get("display"):                         # measured on what this deliverable shows, in place of what its parts' builds said of theirs
        checks.forget("invariants")
        fs = [f for f in fs if not f["id"].startswith("MAP-INV-")]
    fs += hold(extra or {}, checks, kind_name)
    fs += [f for f in checks.findings if f not in fs]
    fs, na = apply_not_applicable(fs, (pol or {}).get("applies"))
    fs = sort_findings(fs)
    res: dict = {"id": None, **(extra or {}), "stem": stem, "files": [str(f) for f in files or []], "findings": fs,
                 "blocked": any(f["severity"] == "BLOCK" for f in fs)}
    if na:
        res["not_applicable"] = na
    if pol is not None:
        res["deviations"] = deviations_of(pol)
    if res["blocked"] and strict:
        for w in list(written or files or []):
            try:
                Path(str(w)).unlink(missing_ok=True)
            except OSError:               # a folder that keeps its files; the blocked record still lists none
                pass
        res["files"] = []
        res.pop("provenance", None)
    stamp(res, kind_name, spec_path=spec_path, checks=checks, draft=draft)
    try:
        gc.ledger_note(outputs=[f for f in res["files"] if Path(f).is_file()], findings=fs)
    except Exception:  # noqa: BLE001
        pass
    if write:
        rp = write_record(res, out_dir)
        if rp is not None:
            res["_result_path"] = str(rp)
    if link:
        res["_job_lines"] = link_job(res)
    return res


# ---------------------------------------------------------------------------------------------------------------- file checks
def _brand_of(text: str, plan):
    """(brand slug, style pack, manifest, the publisher's colours) for the brand guard of a file: from the builder's plan when it has one,
    else from the file's own stamp (`data-map-brand`, `data-map-style-pack`) and the edition's manifest."""
    import brand_lint
    if plan is not None:
        return plan.brand, getattr(plan, "style", None), plan.manifest, brand_lint.publisher_colors(plan)
    manifest = gc.build_manifest()
    m = re.search(r"data-map-brand\s*=\s*[\"']([^\"']+)[\"']", text)
    slug = m.group(1) if m else str(manifest.get("default_content_brand") or manifest["house_brand"])
    if not (gc.brand_dir(slug) / "PACK.json").is_file():             # a stamp that names a brand this edition does not have
        slug = str(manifest.get("default_content_brand") or manifest["house_brand"])
    style = None
    sp = re.search(r"data-map-style-pack\s*=\s*[\"']([^\"']+)[\"']", text)
    if sp and sp.group(1) != "default":
        try:
            import brandlib as brand_loader          # 5.24.0: the pack loader is brandlib (brand_loader never existed: the pack was dropped)
            import map_style
            style = map_style.load(sp.group(1))
            face = map_style.brand_face(brand_loader.load_pack(slug))
            if face:
                style = map_style.with_brand_face(style, face)
        except Exception:  # noqa: BLE001 - a pack this computer does not have: the file is held to the brand's own colours
            style = None
    return slug, style, manifest, set()


def _brand_guard(text: str, plan, *, page: bool = False) -> list[dict]:
    """Palette, fonts, stamps and hidden accreditation of an SVG or a page (MAP-BRAND-001, 003, 004, 010, 011)."""
    import brand_lint
    slug, style, manifest, extra = _brand_of(text, plan)
    body = text
    fams = style.families() if style is not None else None
    if page:
        import web_lint                                   # a page embeds its engine and its data: the colours judged are the page's own
        body = web_lint.without_blobs(web_lint.without_data(web_lint.strip_vendor(text)))
        fams = (set(fams) | {"Inter"}) if fams else None
    return (brand_lint.check_palette(body, slug, style, extra) + brand_lint.check_fonts(body, fams)
            + brand_lint.check_stamps(text, slug, manifest) + brand_lint.check_hidden_accreditation(text, slug, manifest))


def _deck_read_back(p: Path) -> list[dict]:
    """A deck opens and holds a slide with a picture (the map is drawn on its slide as pictures and shapes)."""
    import zipfile
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            bad = z.testzip()
    except (zipfile.BadZipFile, OSError) as ex:
        return [finding("MAP-OUT-043", "BLOCK", f"{p.name} is not a readable deck ({type(ex).__name__}); PowerPoint will not open it", {"file": p.name})]
    if bad or "ppt/presentation.xml" not in names or not any(re.fullmatch(r"ppt/slides/slide\d+\.xml", n) for n in names):
        return [finding("MAP-OUT-043", "BLOCK", f"{p.name} is not a whole deck (" + (f"{bad} is damaged" if bad else "it holds no slide")
                        + "); build it again", {"file": p.name})]
    if not any(n.startswith("ppt/media/") for n in names):
        return [finding("MAP-OUT-043", "WARN", f"{p.name} holds no picture; a map slide carries the map as pictures, so the map may be missing "
                                               "from the deck", {"file": p.name})]
    return []


def file_checks(path, plan=None, *, checks, size_mm=None, dpi=None) -> list[dict]:
    """The output and brand guards of one written file, by its type, through the ledger (families `output` and `brand`), so a builder cannot
    forget one (5.24.0, spec one-contract W5; audits L-04, L-10, BLD-18). `plan` is the builder's map_plan.Plan when it has one (its brand,
    its style pack's colours and faces); without it the brand is read from the file's own stamp. `size_mm` is the sheet's (width, height)
    and `dpi` the picture's, when the builder knows them; a file is otherwise read back for what it says of itself.

        .svg           output_lint.check_svg; palette, fonts, stamps, hidden accreditation (brand_lint)
        .pdf           output_lint.check_pdf: fonts embedded and the pack's, vector kept, no leaks; the page size when `size_mm` is given.
                       A PDF of several pages is an INFO here (detail {"pages": n}): an atlas holds many, a single map's builder makes it a BLOCK
        .png           output_lint.check_png: readable; the declared dpi when `dpi` is given; the pixel size when `size_mm` is given too
        .html, .htm    web_lint.lint_file (the page read back from disk); palette, fonts, stamps, hidden accreditation
        .mp4           output_lint.check_mp4: H.264 in yuv420p with even dimensions, read against the file's own size and length
        .pptx          the deck opens and holds a slide with a picture (MAP-OUT-043)
        anything else  written and not empty (MAP-OUT-043)

    -> findings. A check that cannot run is a `crashed` line in the ledger and MAP-RUN-005, never a silent pass."""
    lints = str(HERE.parent / "lints")
    if lints not in sys.path:
        sys.path.insert(0, lints)
    own = checks is None
    checks = Checks() if own else checks
    p = Path(str(path))
    ext = p.suffix.lower()
    out: list[dict] = []

    def missing() -> bool:
        try:
            return not p.is_file() or p.stat().st_size == 0
        except OSError:
            return True

    def not_written() -> list[dict]:
        return [finding("MAP-OUT-043", "BLOCK", f"{p.name} was not written (the file is missing or empty)", {"file": p.name})]

    if ext == ".pdf":
        def pdf():
            import output_lint
            fonts = None
            if plan is not None:
                import map_style
                fonts = map_style.pdf_font_names(getattr(plan, "style", None))
            return output_lint.check_pdf(str(p), tuple(size_mm) if size_mm else None, fonts_allowed=fonts, pages=None)
        out += checks.run("output", pdf)
    elif ext == ".png":
        def png():
            import output_lint
            if missing():
                return output_lint.check_png(str(p), (0.0, 0.0), 0.0)             # "was not written", under the PNG's own id
            try:
                info = output_lint.png_info(str(p))
            except Exception as ex:  # noqa: BLE001
                return [output_lint.finding("MAP-OUT-001", "BLOCK", f"{p.name} is not a readable PNG: {str(ex)[:80]}", None)]
            if dpi is None:
                return []
            size = tuple(size_mm) if size_mm else (info["width"] / float(dpi) * 25.4, info["height"] / float(dpi) * 25.4)
            return output_lint.check_png(str(p), size, float(dpi))
        out += checks.run("output", png)
    elif ext == ".mp4":
        def mp4():
            import output_lint
            if missing():
                return output_lint.check_mp4(str(p), (0, 0), 0.0)
            try:
                info = output_lint.mp4_info(str(p))
            except Exception:  # noqa: BLE001 - check_mp4 says why: no reader installed (INFO), or not a video (BLOCK)
                return output_lint.check_mp4(str(p), (0, 0), 0.0)
            return output_lint.check_mp4(str(p), tuple(info["size"]), float(info["seconds"]))
        out += checks.run("output", mp4)
    elif missing():
        checks.ran("output", 1)
        out += not_written()
    elif ext == ".svg":
        text = p.read_text(encoding="utf-8", errors="replace")

        def svg():
            import output_lint
            return output_lint.check_svg(text)
        out += checks.run("output", svg)
        out += checks.run("brand", lambda: _brand_guard(text, plan))
    elif ext in (".html", ".htm"):
        text = p.read_text(encoding="utf-8", errors="replace")

        def page():
            import web_lint
            return web_lint.lint_file(str(p))
        out += checks.run("output", page)
        out += checks.run("brand", lambda: _brand_guard(text, plan, page=True))
    elif ext == ".pptx":
        out += checks.run("output", lambda: _deck_read_back(p))
    else:
        checks.ran("output", 0)
    if own:
        out += checks.findings
    return normalise(out)


DIGEST_FINDINGS = 12


def digest_lines(res: dict, result_file=None) -> list[str]:
    """A deliverable in at most 25 lines, the same for every kind: what was built, the deviations, the findings that matter, the checks
    that did not run, and where the full record is."""
    fs = sorted(res.get("findings") or [], key=lambda f: SEV.get(f.get("severity"), 3))
    n = {s: sum(1 for f in fs if f.get("severity") == s) for s in SEV}
    kn = res.get("kind") or "map"
    head = f"{'BLOCKED' if res.get('blocked') else 'built'}: {words(kn) if kn in kinds() else kn} {res.get('id') or res.get('stem')}"
    L = [head] + [f"file: {f}" for f in (res.get("files") or [])[:6]]
    if len(res.get("files") or []) > 6:
        L.append(f"  ... and {len(res['files']) - 6} more file(s)")
    dev = res.get("deviations") or {}
    if dev.get("line"):
        L.append(dev["line"])
        L += [f"  {x}" for x in (dev.get("unexplained_lines") or [])[:4]]
    na = res.get("not_applicable") or {}
    L.append(f"findings: {n['BLOCK']} BLOCK, {n['WARN']} WARN, {n['INFO']} INFO" + (f"; {na['count']} left out as not applicable ({na['why']})" if na.get("count") else ""))
    L += [f"  {f.get('id')} {f.get('severity')}: {str(f.get('message') or '')[:200]}" for f in fs if f.get("severity") in ("BLOCK", "WARN")][:DIGEST_FINDINGS]
    led = res.get("checks") or {}
    bad = [f"{k} ({v.get('state')}: {v.get('why')})" for k, v in led.items() if isinstance(v, dict) and v.get("state") in ("skipped", "crashed")]
    if bad:
        L.append("checks not run: " + "; ".join(bad)[:400])
    L = L[:24]
    rp = result_file or res.get("_result_path")
    if rp:
        L.append(f"result file: {rp}")
    return L


# ---------------------------------------------------------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="op", required=True)
    sub.add_parser("kinds", help="every kind of deliverable and what it keeps of the contract")
    s = sub.add_parser("show", help="one kind, whole")
    s.add_argument("kind")
    c = sub.add_parser("check", help="validate a result record against the schema")
    c.add_argument("record")
    r = sub.add_parser("record", help="the record of a deliverable file")
    r.add_argument("file")
    a = ap.parse_args(argv)
    try:
        if a.op == "kinds":
            for n, k in kinds().items():
                cells = []
                for st in STAGES:
                    v = k.get(st)
                    cells.append(f"{st}: " + ("n/a" if isinstance(v, dict) and "na" in v else "yes" if v else "?"))
                print(f"{n:<18} {str(k.get('words')):<22} road: {str(k.get('road')):<6} " + ", ".join(cells))
            return gc.EXIT_OK
        if a.op == "show":
            print(json.dumps(kind(a.kind), indent=2, default=str))
            return gc.EXIT_OK
        if a.op == "check":
            doc = read_record(a.record)
            if doc is None:
                print(f"deliver: {a.record} is not a readable record", file=sys.stderr)
                return gc.EXIT_USAGE
            probs = validate(doc)
            print(json.dumps({"ok": not probs, "problems": probs}, indent=2))
            return gc.EXIT_OK if not probs else gc.EXIT_LINT
        rp = record_path(a.file)
        print(json.dumps({"file": a.file, "record": str(rp) if rp else None, "ours": is_ours(a.file)}, indent=2))
        return gc.EXIT_OK
    except DeliverError as ex:
        print(f"deliver: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
