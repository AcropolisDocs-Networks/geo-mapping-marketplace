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

import math
import re
from pathlib import Path

import lineage
import limits  # noqa: E402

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


# 5.27.0 (first pass, Paris and Montréal): a registered step that reads a file to make something of another kind (the start point of a
# travel-time file, the station names of a feed that also holds the routes) makes a companion of what it read, not its replacement. What a
# step makes of the same kind (cleaned polygons) or gathers into areas (points into hexagons) takes the file's place, as before
COMPANION = {("point", "line"), ("point", "polygon"), ("point", "raster"), ("line", "polygon")}


def is_companion(x: dict, d: dict) -> bool:
    """Whether a registered step's result `x` is drawn beside the file `d` it read."""
    return x.get("door") == "registered step" and (x.get("kind"), d.get("kind")) in COMPANION


def is_input_of(job: dict, d: dict, derives_new: set) -> bool:
    """Whether another item of the job read this one's file (or a file made from it) and replaces it on the map."""
    return replaced_by(job, d, derives_new) is not None


def replaced_by(job: dict, d: dict, derives_new: set) -> dict | None:
    """The item of the job that read this one's file (or a file made from it) and takes its place on the map, else None."""
    if not d.get("path"):
        return None
    rp = norm(d["path"])
    table = lineage.rows([x.get("path") for x in job.get("data") or [] if x.get("path")])
    for x in job.get("data") or []:
        if x is d or norm(x.get("path") or "") == rp:
            continue
        if x.get("sidecar") or x.get("draw") is False:
            # 5.25.11 (run 18, item 52 issue 8): a step that read the dissolved départements and wrote a table (a sidecar, never drawn)
            # replaced nothing on the map, yet compose left the départements out until `data keep`
            continue
        if is_companion(x, d):
            continue
        if rp in replaced_inputs(x, derives_new):
            return x
        if x.get("path") and rp in lineage.ancestors(x["path"], table):
            return x                                       # x's own file was converted from this one (the raw take before the points)
    return None


def same_file_as_step(job: dict, d: dict) -> dict | None:
    """The step or op item that wrote `d`'s own file again (the person's file cleaned in place), else None."""
    if d.get("door") in DERIVED_DOORS or not d.get("path"):
        return None
    rp = norm(d["path"])
    return next((x for x in job.get("data") or [] if x is not d and x.get("door") in DERIVED_DOORS and not x.get("sidecar")
                 and norm(x.get("path") or "") == rp), None)


def entry_of(ly: dict) -> str:
    """The library entry a layer's features come from: its own source, or the entry its file was fetched from (not one it was worked out from)."""
    src, pv = ly.get("source") or {}, ly.get("provenance") or {}
    return str(src.get("id") or ("" if pv.get("ops") or pv.get("derived_from") else pv.get("library_entry") or pv.get("library_ref")) or "")


def classes_of_the_old_field(target: dict, val, set_by_hand: dict) -> bool:
    """A layer's value field changed by hand: the classes compose read from the old column go with it, and those set by hand stay. -> whether any went."""
    old = target.get("value_field")
    if not str(target.get("why") or "").startswith("compose:") or val == old or "classification" in set_by_hand or (target.get("classification") or {}).get("field") not in (None, old):
        return False
    target.pop("classification", None)
    kept = {k.split(".", 1)[1]: v for k, v in set_by_hand.items() if k.startswith("classification.")}
    if kept:
        target["classification"] = kept                       # a method or breaks set by hand stay; compose's order of the old column does not
    target.pop("why", None)
    return True


def said_as_subject(job: dict, ly: dict) -> bool:
    """Whether the title or the message is about a boundary layer by its own name or kind ("Italy's twenty regions"): then it is the map's subject."""
    b = job.get("brief") or {}
    said = " " + " ".join(re.findall(r"[a-z0-9]+", " ".join(str(b.get(k) or "") for k in ("title", "message")).lower())) + " "
    own = [w for w in re.findall(r"[a-z]+", str(ly.get("name") or ly.get("id") or "").lower()) if len(w) > 4]
    return any(f" {w} " in said or f" {w}s " in said or (w.endswith("s") and f" {w[:-1]} " in said) for w in own)


SAME_PLACE = limits.get("same_outline_off_max")   # of the layer's own width: the same outline written by another tool, or moved to another CRS and back


def same_features_in(job: dict, d: dict, derives_new) -> dict | None:
    """The later item that holds the same features as `d` with something added (a column of labels): the same kind, count and ground. A part cut out of it,
    or a buffer round it, is another layer. The labelled copy of a map's boroughs was filled over the boroughs a person had styled."""
    by = replaced_by(job, d, derives_new)
    if not by or by.get("sidecar") or not by.get("path") or not d.get("path"):
        return None
    try:
        import geo_io
        import geom as gk
        import numpy as np
        import shapely
        a, b = (geo_io.read(Path(x["path"]), layer=x.get("layer")).gdf for x in (d, by))
        if len(a) != len(b) or a.crs is None or b.crs is None or set(a.geom_type) != set(b.geom_type):
            return None
        ba, bb = (np.sort(shapely.bounds(np.asarray(gk.degrees(g).geometry)), axis=0) for g in (a, b))
    except Exception:  # noqa: BLE001 - a file that cannot be read here is compared by nobody: both are drawn
        return None
    size = max(float(np.nanmax(bb[:, 2:]) - np.nanmin(bb[:, :2])), 1e-9)
    return by if bool(np.nanmax(np.abs(ba - bb)) <= size * SAME_PLACE) else None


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


RASTER_OP_STYLE = {"slope": {"title": "Slope, degrees", "classes": [5, 15, 30, 45]}, "aspect": {"title": "Facing, degrees from north"}, "calc": {}, "anomaly": {}}


def raster_op_style(d: dict) -> dict | None:
    """What a raster worked out from another is drawn as: a classed or tinted picture of its own values. A slope in degrees was shaded as if it
    were the ground, in the role the terrain intent gives its elevation model. None for a layer no raster op made, and for a hillshade."""
    st = RASTER_OP_STYLE.get(str(d.get("op"))) if d.get("door") == "op" and d.get("kind") == "raster" else None
    if st is None:
        return None
    out = {"role": "raster", **({"legend": {"title": st["title"]}} if st.get("title") else {})}
    if str((d.get("params") or {}).get("units") or "degrees") == "percent":
        return {**out, "legend": {"title": "Slope, percent"}}
    return {**out, **({"raster": {"classes": list(st["classes"])}} if st.get("classes") else {})}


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


def points_twice(layers: list[dict], spec_dir: Path) -> list[str]:
    """A point layer whose every point stands in another one (the stations of today, handed in for the walk to them, beside today's and the planned ones)
    is drawn once, by the fuller layer: beneath it, its dots tinted the ones over them. An op still reads it by its id."""
    import geo_io
    import geom as gk
    have = []
    for ly in layers:
        p = (ly.get("source") or {}).get("path")
        if ly.get("role") != "points" or not p or str(p).lower().endswith(".zip"):
            continue
        try:
            g = gk.measure(geo_io.read((Path(spec_dir) / p).resolve(), layer=(ly.get("source") or {}).get("layer")).gdf, 4326)
        except Exception:  # noqa: BLE001 - a file that cannot be read is said by the draft
            continue
        have.append((ly, {(round(q.x, 5), round(q.y, 5)) for q in g.geometry if q is not None and not q.is_empty and q.geom_type == "Point"}))
    said = []
    for a, pa in have:
        b = next((b for b, pb in have if b is not a and pa and pa < pb), None)
        if b is not None and "include" not in (a.get("legend") or {}) and "draw" not in a and not a.get("value_field"):
            a["draw"] = False
            a.setdefault("why", f"compose: every one of its points is in {b['id']}, which draws them")
            said.append(f"{a['id']}: not drawn, every one of its points is in {b['id']} too")
    return said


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


# 5.27.0 (first pass, Oslo): "at 8 in the morning and at 11 at night" beside a file of 24 departure hours: the map showed midnight, the first
_HOUR = re.compile(r"\b(?:(?P<noon>noon|midday)|(?P<mid>midnight)|(?P<h>[01]?\d|2[0-4])(?::(?P<m>[0-5]\d))?\s*(?P<half>am|pm|a\.m\.?|p\.m\.?)?"
                   r"(?:\s*(?:o'clock)?\s*(?P<part>in the morning|in the afternoon|in the evening|at night))?)(?!\w)", re.I)


def hours_said(text: str) -> list[str]:
    """The hours of the day a text names, as HH:MM in the order it names them; a bare number is no hour."""
    out: list[str] = []
    for m in _HOUR.finditer(str(text or "")):
        if m["noon"] or m["mid"]:
            v = "12:00" if m["noon"] else "00:00"
        else:
            half, part = (m["half"] or "").lower().replace(".", ""), (m["part"] or "").lower()
            if not (m["m"] or half or part):
                continue
            h = int(m["h"])
            late = half == "pm" or part in ("in the afternoon", "in the evening") or (part == "at night" and 6 <= h < 12)
            early = half == "am" or part == "in the morning" or part == "at night"
            h = h + 12 if late and h < 12 else 0 if early and not late and h == 12 else h
            v = f"{h % 24:02d}:{m['m'] or '00'}"
        if v not in out:
            out.append(v)
    return out


def hour_of(value) -> str | None:
    """The HH:MM of a departure value ('08:00', '8:00:00', '2027-01-13T08:00')."""
    m = re.search(r"(\d{1,2}):(\d{2})", str(value))
    return f"{int(m[1]):02d}:{m[2]}" if m else None


def brief_words(job: dict) -> str:
    """The person's own words: the message, the title, the subtitle and every ask."""
    b = job.get("brief") or {}
    return " ".join([str(b.get(k) or "") for k in ("message", "title", "subtitle")] + [str(x.get("words") or "") for x in job.get("asks") or []])


# 5.27.0 (first pass 47-27): "with a detail of Tucson" was kept as words, and the setting that does it was found in the reference by hand
_DETAIL_OF = re.compile(r"\b(?:an?\s+)?(?:detail|inset|close-?up|enlargement|zoom(?:ed)?(?:-|\s)?in)(?:\s+(?:map|view|box))?\s+(?:of|on|for|round|around)\s+(?:the\s+)?"
                        r"(?P<name>[A-Z][\w'’.-]*(?:\s+(?:of\s+|de\s+|la\s+)?[A-Z][\w'’.-]*)*)")


def detail_named(text: str) -> str | None:
    """The place a text asks a detail inset of ("with a detail of Tucson"), else None."""
    m = _DETAIL_OF.search(str(text or ""))
    return m["name"].rstrip(".,") if m else None


# 5.27.0 (first pass 15-17): the meridian a map is centred on, by an ocean's name or in degrees
_CENTRED = r"\bcent(?:re|er)(?:d|ed)?\s+(?:on|at|around|over)\s+(?:the\s+|longitude\s+|meridian\s+)*"
_CENTRED_AT = re.compile(_CENTRED + r"(?P<deg>-?\d{1,3}(?:\.\d+)?)\s*(?:\N{DEGREE SIGN}|deg(?:rees)?)?\s*(?P<side>[EW]\b|east\b|west\b)?(?P<word>[^.;,]{0,24}\b(?:meridian|longitude)\b)?", re.I)
_CENTRED_OCEAN = re.compile(_CENTRED + r"(?P<name>pacific|antimeridian|(?:international\s+)?date\s?line|atlantic|indian ocean)\b", re.I)
OCEAN_MERIDIAN = {"pacific": 180.0, "antimeridian": 180.0, "date": 180.0, "international": 180.0, "atlantic": -30.0, "indian": 75.0}


def meridian_wish(text: str) -> float | None:
    """The central meridian a text asks for ("centred on the Pacific", "centered on 150 E", "centred on the 180 meridian"), else None."""
    t = str(text or "")
    if m := _CENTRED_OCEAN.search(t):
        return OCEAN_MERIDIAN[m["name"].lower().replace("dateline", "date line").split()[0]]
    m = _CENTRED_AT.search(t)
    if not m or not (m["side"] or m["word"]):
        return None
    lon = float(m["deg"]) * (-1 if str(m["side"] or "").lower().startswith("w") else 1)
    return lon if -180 <= lon <= 360 else None


# 5.33.0 (86-7): "at Arch D, 300 dpi, with crop marks, bleed and PDF/A" set the sheet, and the picture was made at the sheet's own 150 dpi
_DPI = re.compile(r"\b(\d{2,4})\s*-?\s*(?:dpi|ppi|dots per inch)\b", re.I)
_BLEED_MM = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*mm\s+(?:of\s+)?bleed\b|\bbleed\s+(?:of\s+)?(\d{1,2}(?:\.\d+)?)\s*mm\b", re.I)
_NOT = re.compile(r"\b(?:no|without)\s+(?:a\s+|any\s+)?(?P<what>bleed|crop marks)\b", re.I)


def print_wish(text: str) -> dict:
    """The export settings a text asks for: {dpi, bleed_mm, crop_marks, pdfa}, only those it names."""
    t = str(text or "")
    out: dict = {}
    if (m := _DPI.search(t)) and 72 <= int(m[1]) <= 1200:
        out["dpi"] = int(m[1])
    refused = {m["what"].lower() for m in _NOT.finditer(t)}
    if m := _BLEED_MM.search(t):
        out["bleed_mm"] = float(m[1] or m[2])
    elif re.search(r"\bbleed\b", t, re.I) and "bleed" not in refused:
        out["bleed_mm"] = limits.get("bleed_usual")
    if re.search(r"\bcrop[- ]?marks?\b", t, re.I) and "crop marks" not in refused:
        out["crop_marks"] = True
    if re.search(r"\bpdf\s?/\s?a\b", t, re.I):
        out["pdfa"] = True
    return out


# 5.27.0 (first pass 67-26): one set of areas hands over to a finer one as the reader zooms in
_FINER = re.compile(r"\b(?:finer|smaller|more detailed|detailed)\b[^.;]{0,50}\bzoom|\bzoom(?:s|ed|ing)?(?:\s+in)?\b[^.;]{0,50}\b(?:finer|smaller|more detailed)\b", re.I)


def finer_wish(text: str) -> str | None:
    """The words that ask for finer areas on zooming in, else None."""
    m = _FINER.search(str(text or ""))
    return m.group(0).strip() if m else None


def handover_zooms(width_deg: float, n: int) -> list[float]:
    """The page zooms at which n area layers, coarse to fine, hand over: the first a zoom and a half past the zoom the window opens at on a
    page 1,100 px wide, each next one two further."""
    fit = math.log2(360.0 * 1100 / (256.0 * max(width_deg, 1e-3)))
    return [round((fit + 1.5 + 2.0 * i) * 2) / 2 for i in range(n - 1)]


# 5.27.0 (first pass 6-11): "wider lines for bigger rivers" beside a file with a river_size column was drawn at one width, without a word
_WIDTH_WISH = re.compile(r"\b(?:wider|thicker|broader|heavier)\b[^.;]{0,40}\blines?\b|\blines?\b[^.;]{0,40}\b(?:wider|thicker|broader|heavier|"
                         r"(?:sized|drawn|scaled|wide|thick)\s+(?:by|to|with|as))\b", re.I)
_WIDTH_NAME = re.compile(r"(size|width|flow|volume|discharge|traffic|aadt|count|passenger|ridership|capacity|tonnage|strahler|trips|weight)", re.I)


def width_wish(text: str) -> str | None:
    """The words that ask for lines drawn wider where there is more, else None."""
    m = _WIDTH_WISH.search(str(text or ""))
    return m.group(0).strip() if m else None


def year_pair(df) -> tuple | None:
    """((year, column), (year, column)) when the table holds one measure for exactly two years (n_2020, n_2026), else None."""
    import pandas as pd
    by: dict[str, list] = {}
    for c in df.columns:
        m = re.search(r"(?<!\d)((?:18|19|20)\d\d)(?!\d)", str(c))
        if m and pd.to_numeric(df[c], errors="coerce").notna().any():
            by.setdefault(str(c).replace(m[1], "#"), []).append((m[1], str(c)))
    two = [sorted(v) for v in by.values() if len(v) == 2]
    return tuple(two[0]) if len(two) == 1 and len(by) == 1 else None


def width_columns(df) -> list[str]:
    """The numeric columns a line's width can follow, by their names."""
    import pandas as pd
    out = []
    for c in df.columns:
        if str(c) == "geometry" or not _WIDTH_NAME.search(str(c)):
            continue
        v = pd.to_numeric(df[c], errors="coerce")
        if v.notna().mean() >= 0.8 and v.nunique() >= 2:
            out.append(str(c))
    return out


_TIME_NAME = re.compile(r"(^|_)(year|yr|date|month|quarter|period|epoch|decade|century|time|day|depart|hour)($|_)", re.I)


def time_field_of(df) -> tuple[str | None, list[str]]:
    """(the one column a slider can run on, every candidate): a column named for a date, a year or a period with two or more values."""
    cands = [str(c) for c in df.columns if str(c) != "geometry" and _TIME_NAME.search(str(c)) and not re.search(r"retriev|updated|created|modified", str(c), re.I)
             and df[c].dropna().astype(str).nunique() >= 2]
    return (cands[0] if len(cands) == 1 else None), cands


def says_height(brief: dict) -> bool:
    """5.25.17 (run 24, item 71): whether the brief's message, title or subtitle is about how high the ground is."""
    return bool(HEIGHT_SAID.search(" ".join(str(brief.get(k) or "") for k in ("message", "title", "subtitle"))))
