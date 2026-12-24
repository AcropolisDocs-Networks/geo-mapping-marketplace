#!/usr/bin/env python3
"""compose_rules: which of a job's files and library layers compose draws, and how (5.22.0).

Kept apart from gmap.py so the rules can be read and tested on their own. Each rule answers one question from the job record (job.json) and
the lineage of files made outside the job's steps (lineage.py):

- `derived_from_entry`: a step's or an op's result made from a need's library entry (towns derived from GeoNames are the places), so the raw
  library layer is not drawn beside it (run day 8, item 22).
- `replaced_inputs` / `is_input_of`: the inputs an op or a step replaces. A count over areas (count_in, sum_in) replaces the areas and keeps
  the points it counted; the files a later file was converted from (geo_convert, lineage) are replaced too (run day 4, items 10 and 11).
- `same_file_as_step`: the person's file that a step or an op wrote again in place (run day 3, items 7 to 9).
- `count_style`: a count over areas is a choropleth of its count, not plain polygons (run day 4, items 10 and 11).
- `carry_join_provenance`: a joined table that is a file of the job is credited as it came in (run day 7, item 17: MAP-LIC-001 asked for
  join.provenance).
- `parents_of`: the registered items (and library entries) a file was made from, through lineage, for its source and licence.
"""
from __future__ import annotations

import re
from pathlib import Path

import lineage

# ops whose second input (--other) stands beside the result: the points a count over areas counted. 5.24.2 (run day 10, item 28): the
# population a band or coverage share was measured with (census tracts) is a denominator, not a layer of the map; population_covered and
# coverage_share replace both their inputs
KEEPS_OTHER = {"count_in", "sum_in"}
# ops whose result is a value per area, drawn as a choropleth of it: op -> the field it writes when its params name none
COUNT_FIELD = {"count_in": "count", "grid": "count", "hexbin": "count"}
DERIVED_DOORS = ("registered step", "op")


def norm(p) -> str:
    return lineage.norm(p)


def _ip(i) -> str | None:
    v = i.get("path") if isinstance(i, dict) else i
    return str(v) if v else None


def replaced_inputs(x: dict, derives_new: set) -> list[str]:
    """The inputs (normalised, with what each was made from) that the item `x` replaces on the map."""
    if x.get("door") == "op" and x.get("op") in derives_new:
        return []
    ins = [p for p in (_ip(i) for i in x.get("inputs") or []) if p]
    if x.get("door") == "op" and x.get("op") in KEEPS_OTHER:
        ins = ins[:1]
    out: list[str] = []
    table = lineage.rows(ins)
    for p in ins:
        for q in [norm(p), *lineage.ancestors(p, table)]:
            if q not in out:
                out.append(q)
    return out


def is_input_of(job: dict, d: dict, derives_new: set) -> bool:
    """Whether another item of the job read this one's file (or a file made from it) and replaces it on the map."""
    if not d.get("path"):
        return False
    rp = norm(d["path"])
    table = lineage.rows([x.get("path") for x in job.get("data") or [] if x.get("path")])
    for x in job.get("data") or []:
        if x is d or norm(x.get("path") or "") == rp:
            continue
        if x.get("sidecar") or x.get("draw") is False:
            # 5.25.11 (run 18, item 52 issue 8): a step that read the dissolved départements and wrote a table (a sidecar, never drawn)
            # replaced nothing on the map, yet compose left the départements out until `data keep`
            continue
        if rp in replaced_inputs(x, derives_new):
            return True
        if x.get("path") and rp in lineage.ancestors(x["path"], table):
            return True                                    # x's own file was converted from this one (the raw take before the points)
    return False


def same_file_as_step(job: dict, d: dict) -> dict | None:
    """The step or op item that wrote `d`'s own file again (the person's file cleaned in place), else None."""
    if d.get("door") in DERIVED_DOORS or not d.get("path"):
        return None
    rp = norm(d["path"])
    return next((x for x in job.get("data") or [] if x is not d and x.get("door") in DERIVED_DOORS and not x.get("sidecar")
                 and norm(x.get("path") or "") == rp), None)


def _words_of_entry(e: dict) -> list[str]:
    src = e.get("source") or {}
    words = [str(src.get("publisher") or ""), str(src.get("product") or ""), str(e.get("title") or "")]
    tail = str(e.get("id") or "").rsplit(".", 1)[-1]
    words.append(re.sub(r"[-_]\d.*$", "", tail))          # geonames-cities1000 -> geonames
    out = []
    for w in words:
        w = w.split(":")[0].split("(")[0].strip()
        if len(w) >= 4 and w.lower() not in ("open", "data", "world", "places", "the "):
            out.append(w.lower())
    return list(dict.fromkeys(out))


def derived_from_entry(job: dict, need: dict, entry: dict, entry_kind: str | None, cached: str | None = None) -> dict | None:
    """The step or op result (not a sidecar, not another need's layer) made from this need's library entry: one whose inputs or their lineage
    hold the entry's cached file or `ref:<id>`, or one whose source names the entry's publisher and whose geometry is the entry's kind.
    -> that item, else None."""
    eid = str(entry.get("id") or need.get("chosen") or "")
    words = _words_of_entry(entry)
    table = lineage.rows([_ip(i) for x in job.get("data") or [] for i in x.get("inputs") or [] if _ip(i)])
    for x in job.get("data") or []:
        if x.get("door") not in DERIVED_DOORS or x.get("sidecar") or x.get("draw") is False:
            continue
        if x.get("need") and x.get("need") != need.get("theme"):
            continue                                       # it is another need's layer
        anc = []
        for i in x.get("inputs") or []:
            p = _ip(i)
            if p:
                anc += [norm(p), *lineage.ancestors(p, table)]
        if f"ref:{eid}" in anc or (cached and norm(cached) in anc):
            return x
        if entry_kind and x.get("kind") and x.get("kind") != entry_kind:
            continue
        if ".osm." in eid or ".overpass" in eid:
            continue                                       # OpenStreetMap serves many needs: its name alone says nothing of which
        src = str((x.get("provenance") or {}).get("source") or "").lower()
        m = re.match(r"^derived \([^)]*\) from (.+)$", src)
        if m and any(w in m.group(1) for w in words):
            return x
    return None


def count_style(d: dict) -> dict | None:
    """The choropleth a count over areas is drawn as: {role, value_field, classification, legend}, else None."""
    op = d.get("op")
    if d.get("door") != "op" or d.get("kind") != "polygon":
        return None
    p = d.get("params") or {}
    if op in COUNT_FIELD:
        field = str(p.get("field") or COUNT_FIELD[op])
        if op in ("grid", "hexbin") and p.get("value") and str(p.get("agg") or "count") != "count":
            field = str(p.get("field") or f"{p['value']}_{p['agg']}")
    elif op == "sum_in" and p.get("value"):
        field = str(p.get("field") or f"{p['value']}_sum")
    else:
        return None
    title = field.replace("_", " ")
    return {"role": "choropleth", "value_field": field, "classification": {"method": "auto"}, "legend": {"title": title[:1].upper() + title[1:]}}


def carry_join_provenance(job: dict, layers: list[dict], spec_dir: Path) -> list[str]:
    """A layer's `join.table` that is a file of the job takes that file's record as `join.provenance` when it has none. -> what was said."""
    said = []
    by_path = {norm(d["path"]): d for d in job.get("data") or [] if d.get("path") and d.get("provenance")}
    for ly in layers:
        j = ly.get("join")
        if not isinstance(j, dict) or j.get("provenance"):
            continue
        t = j.get("table")
        p = t.get("path") if isinstance(t, dict) else t
        if not isinstance(p, str) or not p:
            continue
        q = Path(p) if Path(p).is_absolute() else Path(spec_dir) / p
        d = by_path.get(norm(q))
        if d is not None:
            j["provenance"] = dict(d["provenance"])
            said.append(f"layer {ly.get('id')}: the joined table {q.name} is credited as it came in ({d['provenance'].get('source')})")
    return said


def parents_of(job: dict, paths, exclude=None, entry_of_cached=None) -> tuple[list[dict], list[dict]]:
    """(the job's items each path was made from, the library entries it was made from). A path is matched as given, normalised (a Windows
    path's case), by the file an item was added as before it was unpacked (`given_path`), then through lineage."""
    items = [d for d in job.get("data") or [] if d is not exclude and d.get("provenance") and not d.get("auto_provenance")]
    by = {}
    for d in items:
        for k in ("path", "given_path"):
            if d.get(k):
                by.setdefault(norm(d[k]), d)
    found, ents = [], []
    table = lineage.rows([p for p in paths if p])
    for p in paths:
        if not p:
            continue
        chain = [norm(p), *lineage.ancestors(p, table)]
        for q in chain:
            d = by.get(q)
            if d is not None:
                if d not in found:
                    found.append(d)
                break
            if q.startswith("ref:"):
                if q[4:] not in ents:
                    ents.append(q[4:])
                break
            if entry_of_cached:
                e = entry_of_cached(q)
                if e and e not in ents:
                    ents.append(e)
                    break
    return found, ents


HEIGHT_SAID = re.compile(r"\b(elevations?|altitudes?|(?:surface|ground|land) heights?|heights? (?:above|of the (?:land|ground|ice))|"
                         r"\d[\d,.]* ?(?:m|metres?|meters?|ft|feet)\b[^.]{0,20}\b(?:high|tall|above sea)|above sea level|high plateau)\b", re.I)


def says_height(brief: dict) -> bool:
    """5.25.17 (run 24, item 71): whether the brief's message, title or subtitle is about how high the ground is."""
    return bool(HEIGHT_SAID.search(" ".join(str(brief.get(k) or "") for k in ("message", "title", "subtitle"))))
