#!/usr/bin/env python3
"""road_rubric: how a deliverable was made, in numbers (4.2.0; the road file, road.yaml, beside the picture rubric).

The map trace calls `measure(summary)` with its own summary and prints `lines(road)`. Everything comes from records the session already
left: the trace's counts, each finished deliverable's result record (`deliver.record_path`: its kind, its job, the deviations table, the
quality block the grade step wrote), the provenance sidecars and the job records. No model reads anything and nothing here changes a map.

5.24.0 (road rubric 0.3; spec one-contract W8; audits RUB-13, REC-11): the measures, their targets and the status are read from road.yaml
(`load()`), and the file and this module must name the same measures or neither loads. Deliverables are found through their result
records, so an atlas, a video in a subfolder and a pipeline's map are each counted once with their kind; a job is counted once however
many deliverables it made; four measures say whether the work was graded before hand-over.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROAD_FILE = HERE.parent / "evaluation" / "road.yaml"
EXTRA_JOBS: list = []        # 5.22.0: job folders (.geo-mapping/jobs) in the records map_trace --records was given
FORMAT_SUFFIX = re.compile(r"\.(svg|pdf|png|html|htm|mp4|gif|webm|mov|jpg|jpeg|webp|pptx|kmz|gpkg|pmtiles|zip)$", re.I)
TARGET = re.compile(r"^\s*(>=|<=|=)\s*([0-9.]+)\s*$")
JOB_PARENTS = 4              # how far above a file its work folder's .geo-mapping/jobs is looked for (out/, out/tour/, an atlas folder)
_CACHE: dict = {}


class RoadError(Exception):
    """road.yaml and this module disagree, or the file cannot be read."""


# ---------------------------------------------------------------------------------------------------------------- the file
def load(path: Path | None = None) -> dict:
    """road.yaml, checked against the measures this module computes. -> {road_version, status, measures: {name: {name, how, target}}}.
    A measure in the file that the code does not compute, or one the code computes that the file does not define, is an error here:
    the file used to be read for its version alone, and its targets, status and measure list were restated in code or not at all."""
    key = str(path or ROAD_FILE)
    if key in _CACHE:
        return _CACHE[key]
    try:
        import yaml
        doc = yaml.safe_load(Path(key).read_text(encoding="utf-8")) or {}
    except Exception as ex:  # noqa: BLE001
        raise RoadError(f"the road rubric ({Path(key).name}) cannot be read: {type(ex).__name__}") from None
    ms = doc.get("measures") or {}
    in_file, in_code = set(ms), set(MEASURES)
    if in_file != in_code:
        raise RoadError("the road rubric and road_rubric.py name different measures: "
                        + "; ".join(x for x in (f"in road.yaml and not computed: {', '.join(sorted(in_file - in_code))}" if in_file - in_code else "",
                                                f"computed and not in road.yaml: {', '.join(sorted(in_code - in_file))}" if in_code - in_file else "") if x))
    for name, m in ms.items():
        t = (m or {}).get("target")
        if t is not None and not TARGET.match(str(t)):
            raise RoadError(f"road.yaml: the target of {name} ('{t}') is not `>= N`, `<= N` or `= N`")
        if not str((m or {}).get("how") or "").strip():
            raise RoadError(f"road.yaml: {name} does not say how it is measured")
    if not doc.get("road_version"):
        raise RoadError("road.yaml has no road_version")
    out = {"road_version": str(doc["road_version"]), "status": str(doc.get("status") or ""), "measures": {k: dict(v or {}) for k, v in ms.items()}}
    _CACHE[key] = out
    return out


def version() -> str | None:
    try:
        return load()["road_version"]
    except RoadError:
        return None


def met(value, target) -> bool | None:
    """A value against its target (`>= 0.70`, `= 1.0`, `= 0`). None when there is no target or no value to judge."""
    m = TARGET.match(str(target)) if target is not None else None
    if not m or value is None or isinstance(value, (dict, list)):
        return None
    op, n = m.group(1), float(m.group(2))
    v = float(value)
    return v >= n - 1e-9 if op == ">=" else v <= n + 1e-9 if op == "<=" else abs(v - n) < 1e-9


# ---------------------------------------------------------------------------------------------------------------- the records
def _stem(path: str) -> Path:
    return Path(FORMAT_SUFFIX.sub("", str(path)))


def _json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _deliver():
    import deliver
    return deliver


def _record_of(path: Path) -> tuple[Path | None, dict | None]:
    """A file's result record, through the one lookup the hook and the road use (never a draft's record for a finished file)."""
    try:
        d = _deliver()
        rp = d.record_path(path)
        rec = d.read_record(rp) if rp else None
    except Exception:  # noqa: BLE001 - a record is a help
        return None, None
    if not isinstance(rec, dict) or (rec.get("draft") and "_draft" not in path.stem):
        return None, None
    return rp, rec


def _provenance_layers(files: list[Path], rec: dict | None) -> tuple[list[dict], str | None]:
    """The layers of a deliverable from every provenance sidecar its files carry (a map's own, each page of an atlas, the one copied
    into a pipeline's deliverable folder), each layer once. -> (layers, outcome)."""
    cands: list[Path] = []
    if isinstance((rec or {}).get("provenance"), str):
        cands.append(Path(rec["provenance"]))
    for f in files:
        st = _stem(str(f))
        cands += [f.with_name(f.name + ".provenance.json"), st.with_name(st.name + ".provenance.json"), f.parent / "provenance.json"]
    layers, seen, done, outcome = [], set(), set(), None
    for c in cands:
        if str(c) in done:
            continue
        done.add(str(c))
        prov = _json(c)
        if not isinstance(prov, dict):
            continue
        if outcome is None and isinstance(prov.get("spec"), dict):
            outcome = prov["spec"].get("outcome")
        for r in prov.get("records") or []:
            lid = str(r.get("layer_id") or "")
            if lid.startswith(("basemap:", "context:", "locator:", "names:", "relief:")) or ":basemap:" in lid or lid in seen:
                continue
            seen.add(lid)
            ops = [t for t in (r.get("transformations") or []) if isinstance(t, (str, dict)) and "op" in str(t).lower()]
            door = "library" if r.get("library_ref") else "service" if (r.get("capture_id") or r.get("capture") or r.get("service")) else "op" if (r.get("ops") or ops) else "file"
            layers.append({"layer": lid, "door": door, "library_ref": r.get("library_ref"), "sha256": r.get("sha256")})
    return layers, outcome


def output_records(outputs: list[dict]) -> list[dict]:
    """One row per finished deliverable: its kind, its job, its deviations and its grade (from the result record), its layers (from the
    provenance sidecars).

    5.24.0 (audits RUB-13, REC-11): a deliverable is found through its result record, not by guessing from file names. The files one
    record lists are one deliverable (an atlas's PDF and pages, a map's SVG, PDF and PNG); a file with no record is still counted, by
    its stem, as made off the road, where it used to be dropped; the kind is the record's."""
    rows: dict[str, dict] = {}
    for o in outputs or []:
        raw = o.get("path") or ""
        st = _stem(raw)
        if not st.name:
            continue
        path = Path(raw)
        rp, rec = _record_of(path)
        key = str(rp) if rp is not None else str(st)
        row = rows.get(key)
        if row is None:
            row = rows[key] = {"id": o.get("id") or st.name, "stem": (rec or {}).get("stem") or st.name, "record": rp is not None, "_rec": rec, "_files": [],
                               "_stem": st}
        row["_files"].append(path)
    out = []
    for row in rows.values():
        rec, files, st = row.pop("_rec"), row.pop("_files"), row.pop("_stem")
        listed = [Path(str(f)) for f in (rec or {}).get("files") or [] if not Path(str(f)).is_dir()]
        layers, outcome = _provenance_layers(files + [f for f in listed if f not in files], rec)
        job = job_of(st, rec, files)
        try:
            d = _deliver()
            kind = (rec or {}).get("kind") if (rec or {}).get("kind") in d.kinds() else None
            kind = kind or (job or {}).get("build_kind") or d.kind_of_file(files[0])
            gradable = d.applies(kind, "grade") if kind in d.kinds() else d.medium_of_file(files[0]) in ("picture", "page", "video")
        except Exception:  # noqa: BLE001 - no registry: the file type says
            kind, gradable = (rec or {}).get("kind") or "map", True
        dev = ((rec or {}).get("deviations") or {}).get("counts") or ((job or {}).get("build_deviations") if job else None)
        # the grade: the deliverable's own record first; a job's main deliverable also stands under the job's quality block
        q = (rec or {}).get("quality") if isinstance((rec or {}).get("quality"), dict) else None
        if q is None and job and job.get("quality") and not job.get("made"):
            q = job["quality"]
        out.append({**row, "kind": kind, "job": job, "job_id": str((rec or {}).get("job") or (job or {}).get("id") or "") or None,
                    "deviations": dev or None, "layers": layers, "outcome": outcome, "gradable": bool(gradable),
                    "quality": grade_state(q), "files": [str(f) for f in files]})
    return out


def grade_state(q: dict | None) -> dict:
    """What a quality block says, in the four facts the road measures: graded (a graded read was made), reason (not graded, and why is
    written down), floor_met, statement (the words a below-floor deliverable ships with)."""
    q = q if isinstance(q, dict) else {}
    shipped = q.get("shipped") if isinstance(q.get("shipped"), dict) else {}
    graded = shipped.get("effectiveness") is not None or shipped.get("craft") is not None
    stop = str(q.get("stop") or "")
    return {"graded": graded, "reason": (stop if (not graded and stop.lower().startswith("not graded")) else None),
            "floor_met": (bool(shipped.get("floor_met")) if graded else None), "statement": bool(str(q.get("statement") or "").strip())}


def derived_from(name: str, job_id: str) -> bool:
    """5.15.0 (R12): whether an output file's name carries the job's map id as a whole part (a camera tour, a slide export of the job's map:
    'acropolisdocs_mc29-aegean-rim-to-trench-video_16x9-slide_...' is of job 'mc29-aegean-rim-to-trench')."""
    return bool(job_id) and re.search(r"(^|_)" + re.escape(job_id) + r"($|[_-])", name) is not None


def _job_roots(stem: Path) -> list[Path]:
    import os
    roots = [up / ".geo-mapping" / "jobs" for up in [stem.parent, *list(stem.parent.parents)[:JOB_PARENTS - 1]]]
    if os.environ.get("GEO_MAPPING_HOME"):               # the working folder was put somewhere else: its jobs are there
        roots.append(Path(os.environ["GEO_MAPPING_HOME"]) / "jobs")
    roots += [Path(x) for x in EXTRA_JOBS]                # 5.22.0: the jobs of records made on another computer (map_trace --records)
    seen, keep = set(), []
    for r in roots:
        if str(r) not in seen:
            seen.add(str(r))
            keep.append(r)
    return keep


def _same_file(a, b: Path) -> bool:
    try:
        return Path(str(a)).resolve() == b.resolve()
    except OSError:
        return str(a) == str(b)


def _matching_builds(j: dict, stem: Path, files: list[Path]) -> list[dict]:
    """The job's unblocked builds that made this deliverable: by stem, by a listed file (path, or name without its type), or by a folder
    a build lists that holds the file (an atlas)."""
    out = []
    for b in j.get("builds") or []:
        if b.get("blocked"):
            continue
        bf = [str(f) for f in b.get("files") or []]
        if (b.get("stem") == stem.name or any(_stem(f).name == stem.name for f in bf) or any(_same_file(f, p) for f in bf for p in files)
                or any(Path(f) in p.parents for f in bf for p in files)):
            out.append(b)
    return out


def job_of(stem: Path, rec: dict | None = None, files: list[Path] | None = None) -> dict | None:
    """5.0.0: the job that built this deliverable (gmap.py), from the job records of its work folder: what the road itself recorded.
    5.24.0 (audit REC-11): the record's own `job` is looked up first, and the work folder is looked for up to four folders above the
    file (a tour in out/tour/, an atlas in its own folder were not found two folders up)."""
    files = files or []
    want = str((rec or {}).get("job") or "")
    for jobs in _job_roots(stem):
        if not jobs.is_dir():
            continue
        cands = ([jobs / want / "job.json"] if want and (jobs / want / "job.json").is_file() else []) or sorted(jobs.glob("*/job.json"))
        for jf in cands:
            j = _json(jf)
            if not isinstance(j, dict):
                continue
            builds = _matching_builds(j, stem, files)
            if not builds and want and str(j.get("id")) == want:
                builds = [b for b in j.get("builds") or [] if not b.get("blocked")] or [{}]
            if not builds and j.get("id") and any(not b.get("blocked") for b in j.get("builds") or []) and derived_from(stem.name, str(j["id"])):
                builds = [b for b in j["builds"] if not b.get("blocked")]      # 5.15.0 (R12): a video or export of the job's own map
            if not builds:
                continue
            needs = j.get("needs") or []
            data = j.get("data") or []
            enrich = j.get("enrich") or []
            last = builds[-1]
            try:
                made = str(last.get("kind") or "") in _deliver().made_kinds() or last.get("kind") == "video"
            except Exception:  # noqa: BLE001
                made = last.get("kind") == "video"
            return {"id": j.get("id"), "intent": (j.get("brief") or {}).get("intent"), "needs": len(needs),
                    "sources_seen": sum(len(n.get("candidates") or []) for n in needs), "sources_taken": sorted({n["chosen"] for n in needs if n.get("chosen")}),
                    "offered": len(enrich), "answered": sum(1 for e in enrich if e.get("answer")),
                    "registered_steps": list(dict.fromkeys(d.get("step") or d.get("name") for d in data if d.get("door") == "registered step")),
                    "cold_read": (j.get("cold_read") or {}).get("made"), "put_back": list(last.get("reverted") or []), "drafts": len(j.get("drafts") or []),
                    "video_deviations": last.get("deviations") if str(last.get("kind") or "").startswith("video") else None,   # 5.24.0: video.tour, video.events, ...
                    "build_deviations": last.get("deviations") if isinstance(last.get("deviations"), dict) else None,
                    "build_kind": last.get("kind") if last.get("kind") and not str(last.get("kind")).startswith("video") else None, "made": made,
                    "quality": j.get("quality") if isinstance(j.get("quality"), dict) else None,
                    "data": [{"name": d.get("name"), "layer": d.get("layer"), "sha256": d.get("sha256")} for d in data]}
    return None


def _through(layer: dict, job: dict | None) -> bool:
    """A layer came through the plugin's door: a library entry, a service capture or an op made it, or the job's own data record holds
    the file it was read from (`gmap.py data`). A file written into the MapSpec by hand is not through the door, job or no job."""
    if layer["door"] != "file":
        return True
    for d in (job or {}).get("data") or []:
        if (layer.get("sha256") and d.get("sha256") == layer["sha256"]) or layer["layer"] in (d.get("name"), d.get("layer")):
            return True
    return False


# ---------------------------------------------------------------------------------------------------------------- the measures
def _share(n, d):
    return round(n / d, 3) if d else None


# Each measure of road.yaml, by name: its value from the counts `measure()` gathers. load() refuses a name that is here and not in the
# file, or in the file and not here.
MEASURES = {
    "inside_share": lambda c: _share(c["plugin"], c["plugin"] + c["outside"]),
    "plugin_share_of_session": lambda c: _share(c["plugin"], c["total"]),
    "layers_with_record": lambda c: _share(c["through"], c["layers"]),
    "library_entries_used": lambda c: len(c["libs"]),
    "deviations_unexplained": lambda c: c["unexplained"],
    "outside_steps": lambda c: c["outside"],
    "maps_on_the_road": lambda c: _share(c["on_road"], c["deliverables"]),
    "sources_seen": lambda c: c["sources_seen"],
    "cold_reads": lambda c: _share(c["cold_reads"], c["jobs"]),
    "put_back": lambda c: c["put_back"] if c["jobs"] else None,
    "result_parsed_by_hand": lambda c: c["by_hand"],
    "graded": lambda c: _share(c["graded"] + c["reason"], c["gradable"]),
    "floor_met": lambda c: _share(c["floor_met"], c["graded"]),
    "statement_carried": lambda c: _share(c["statement"], c["below"]),
    "kinds": lambda c: dict(c["kinds"]),
}


def measure(o: dict) -> dict:
    """The road rubric from a map-trace summary. The flat keys are counts (as since 4.2.0); `measures` holds each measure of road.yaml
    by name with its value, its target from the file and whether the target is met."""
    road = load()
    calls = o.get("calls") or {}
    plugin, total = int(calls.get("map") or 0), int(calls.get("total") or 0)
    outside = o.get("outside_plugin") or []
    fails = o.get("failures") or []
    by_hand = sum(1 for f in fails if (f.get("class") or f.get("error_class")) == "inline-script")
    recs = output_records(o.get("outputs") or [])
    layers = [ly for r in recs for ly in r["layers"]]
    through = [ly for r in recs for ly in r["layers"] if _through(ly, r.get("job"))]
    # 5.24.0 (audit RUB-13): a job is counted once; one job with a map and a video used to report its sources and its cold read twice
    jobs: dict[str, dict] = {}
    for r in recs:
        if r.get("job"):
            jobs.setdefault(str(r["job"].get("id")), r["job"])
    on_road = [r for r in recs if r.get("job_id")]       # the record names its job, or the job's own record lists the deliverable
    libs = sorted({str(ly["library_ref"]) for ly in layers if ly.get("library_ref")})
    dev = [r["deviations"] for r in recs if r.get("deviations")]

    def tot(k):
        return sum(int(d.get(k) or 0) for d in dev) if dev else None
    gradable = [r for r in recs if r["gradable"]]
    graded = [r for r in gradable if r["quality"]["graded"]]
    below = [r for r in graded if r["quality"]["floor_met"] is False]
    kinds: dict[str, int] = {}
    for r in recs:
        kinds[str(r["kind"])] = kinds.get(str(r["kind"]), 0) + 1
    put_back = {(str(r["job"].get("id")), k) for r in on_road if r.get("job") for k in r["job"].get("put_back") or []}
    counts = {"plugin": plugin, "total": total, "outside": len(outside), "by_hand": by_hand, "layers": len(layers), "through": len(through), "libs": libs,
              "unexplained": tot("unexplained"), "deliverables": len(recs), "on_road": len(on_road), "jobs": len(jobs),
              "sources_seen": sum(j["sources_seen"] for j in jobs.values()) if jobs else None,
              "cold_reads": sum(1 for j in jobs.values() if j.get("cold_read")), "put_back": len(put_back),
              "gradable": len(gradable), "graded": len(graded), "reason": sum(1 for r in gradable if not r["quality"]["graded"] and r["quality"]["reason"]),
              "floor_met": sum(1 for r in graded if r["quality"]["floor_met"]), "below": len(below),
              "statement": sum(1 for r in below if r["quality"]["statement"]), "kinds": dict(sorted(kinds.items()))}
    measures = {}
    for name, m in road["measures"].items():
        v = MEASURES[name](counts)
        measures[name] = {"value": v, "target": m.get("target"), "met": met(v, m.get("target"))}
    return {"road_version": road["road_version"], "status": road["status"], "measures": measures, "maps": len(recs),
            "inside_share": measures["inside_share"]["value"], "plugin_share_of_session": measures["plugin_share_of_session"]["value"],
            "plugin_calls": plugin, "session_calls": total, "outside_steps": len(outside),
            "layers": len(layers), "layers_with_record": len(through), "layers_from_files": len(layers) - len(through),
            "library_entries_used": libs,
            "deviations": ({"asked": tot("asked"), "intent": tot("intent"), "unexplained": tot("unexplained"), "free": tot("free")} if dev else None),
            "result_parsed_by_hand": by_hand,
            "maps_on_the_road": len(on_road), "maps_off_the_road": len(recs) - len(on_road), "jobs": len(jobs),
            "sources_seen": counts["sources_seen"], "sources_taken": sum(len(j["sources_taken"]) for j in jobs.values()) if jobs else None,
            "cold_reads": counts["cold_reads"] if jobs else None, "put_back": len(put_back) if jobs else None,
            "registered_steps": [s for j in jobs.values() for s in j["registered_steps"]],
            "kinds": counts["kinds"], "gradable": len(gradable), "graded": len(graded), "not_graded_with_reason": counts["reason"],
            "not_graded": len(gradable) - len(graded) - counts["reason"], "floor_met": counts["floor_met"], "below_floor": len(below),
            "statement_carried": counts["statement"], "no_record": sum(1 for r in recs if not r["record"]),
            "per_map": recs, "looked": o.get("records_looked")}


def _pct(x) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def _t(r: dict, name: str) -> str:
    """A measure's target from road.yaml and whether it is met, as the bracket printed after its value ('' when it has no target)."""
    m = (r.get("measures") or {}).get(name) or {}
    if m.get("target") is None:
        return ""
    return f"  [target {m['target']}: {'met' if m.get('met') else 'not known' if m.get('met') is None else 'not met'}]"


def lines(r: dict) -> list[str]:
    st = f", {r['status']}" if r.get("status") else ""
    L = ["", f"Road      how the maps were made (road rubric {r.get('road_version') or '-'}{st}; the picture is graded apart)"]
    L.append(f"  plugin's share of the map work   {_pct(r['inside_share'])}  ({r['plugin_calls']} plugin call(s), {r['outside_steps']} step(s) outside it; "
             f"{_pct(r['plugin_share_of_session'])} of all {r['session_calls']} calls)" + _t(r, "inside_share"))
    if r["layers"]:
        L.append(f"  layers through the plugin's door {r['layers_with_record']} of {r['layers']}  ({r['layers_from_files']} from a file with no fetch, op or "
                 "job data record)" + _t(r, "layers_with_record"))
        L.append(f"  library entries drawn            {len(r['library_entries_used'])}" + (f"  ({', '.join(x.replace('ref.', '') for x in r['library_entries_used'][:5])})" if r["library_entries_used"] else ""))
    else:
        lk = r.get("looked") or {}
        where = (f"; looked in {', '.join(lk['records'])}" if lk.get("records") else
                 f"; the builds ran on another computer ({lk['foreign'][0]}): map_trace.py --records <the work folder or a .zip of it>" if lk.get("foreign") else "")
        L.append("  layers                           not known (no finished map's provenance was found" + where + ")")
    d = r.get("deviations")
    L.append("  deviations from the defaults     " + (f"asked {d['asked']}, intent {d['intent']}, unexplained {d['unexplained']}; free choices {d['free']}" if d
                                                     else "not known (maps built before 4.2.0 carry no deviations table)") + (_t(r, "deviations_unexplained") if d else ""))
    L.append(f"  build results parsed by hand     {r['result_parsed_by_hand']}" + _t(r, "result_parsed_by_hand"))
    if r.get("maps"):                                   # 5.0.0: which maps took the road (a gmap job), and what the job recorded
        kinds = ", ".join(f"{k} {v}" for k, v in (r.get("kinds") or {}).items())
        L.append(f"  maps made on the road            {r.get('maps_on_the_road', 0)} of {r['maps']}" + (f"  ({r['maps_off_the_road']} built with no job: an unmanaged build)" if r.get("maps_off_the_road") else "")
                 + (f"  (by kind: {kinds})" if kinds else "") + _t(r, "maps_on_the_road"))
        if r.get("gradable"):                           # 5.24.0: graded before hand-over, or the reason written down
            L.append(f"  graded before hand-over          {r['graded']} of {r['gradable']}" + (f", {r['not_graded_with_reason']} not graded with the reason recorded" if r.get("not_graded_with_reason") else "")
                     + (f", {r['not_graded']} with no grade and no reason" if r.get("not_graded") else "") + _t(r, "graded"))
        if r.get("graded"):
            L.append(f"  at or above the quality floor    {r['floor_met']} of {r['graded']}" + _t(r, "floor_met")
                     + (f"; below-floor statements carried {r['statement_carried']} of {r['below_floor']}" + _t(r, "statement_carried") if r.get("below_floor") else ""))
    if r.get("maps_on_the_road"):
        n = r.get("jobs") or r["maps_on_the_road"]
        L.append(f"  sources seen before choosing     {r['sources_seen']} for {r['sources_taken']} taken; cold reads {r['cold_reads']} of {n}" + _t(r, "cold_reads")
                 + f"; defaults put back {r['put_back']}" + _t(r, "put_back") + f"; registered steps {len(r['registered_steps'])}")
    return L
