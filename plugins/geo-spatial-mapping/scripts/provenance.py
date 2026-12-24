#!/usr/bin/env python3
"""provenance-ledger: one record per layer, and everything printed from them (spec 6.2, 12.6).

    records(plan)            -> [record]   the provenance.json content (schema: schemas/provenance.schema.json)
    validate(plan, records)  -> findings   MAP-LIC-001 (source, date, license present), MAP-LIC-009 (no internal hosts), schema shape
    source_lines(plan)       -> [str]      the source note under the map (source, vintage; attribution; basemap credit)
    methods(plan, rendered)  -> dict       the structured "Data & Methods" content
    methods_svg(plan, m)     -> str        that content as a letter-size appendix page in the brand's tokens
    write_sidecar(path, ...)               provenance.json: records + methods + reproducibility block

Records are built from what the build actually did (the CRS read, the steps taken, the rows used), never from memory.
"""
from __future__ import annotations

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
import licences  # noqa: E402
import svg_draw as sd  # noqa: E402
import textmeasure as tm  # noqa: E402

PT = 25.4 / 72
# Host names and addresses that must not reach a rendered output unless the user opts in (MAP-LIC-009).
_INTERNAL = re.compile(r"(?i)(?:https?://)?(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|localhost|127\.0\.0\.1|[\w-]+(?:\.[\w-]+)*\.(?:internal|corp|lan|local|intra))\b[^\s\"']*")
PAGE_MM = (215.9, 279.4)           # the appendix is always US Letter portrait


def _today() -> dt.date:
    fixed = os.environ.get("GMAP_FIXED_DATE")
    return dt.date.fromisoformat(fixed) if fixed else dt.date.today()


def withheld(text):
    """The text with internal host names replaced by the neutral phrase (MAP-LIC-009)."""
    if text is None:
        return None
    return _INTERNAL.sub("internal data service", str(text))


def has_internal(text) -> bool:
    return bool(text and _INTERNAL.search(str(text)))


# ------------------------------------------------------------------------------------------------------------- records
def _date_of(p: dict, entry: dict | None) -> str | None:
    for k in ("retrieved_at", "date", "vintage"):
        if p.get(k):
            return str(p[k])
    if entry:
        return str(entry.get("url_verified_on") or (entry.get("maintenance") or {}).get("reviewed_on") or "") or None
    return None


_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _library_day() -> str | None:
    """The reference library's version as a day (2026.12.9 -> 2026-12-09): the day a bundled entry's bytes were taken."""
    m = re.fullmatch(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", _library_version())
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def retrieved_day(l, p: dict, e: dict | None) -> str | None:
    """5.24.0 (spec one-contract W7; audit R-09): `retrieved_at` held the day a file was added, a capture's time, a vintage label
    ("Natural Earth 5.1.2") or the day a maintainer last checked the entry's address, by door. It is the day the bytes were fetched,
    for every door: the layer's own `retrieved_at` when that is a day; else the fetch record beside the file the layer was read from
    (fetch_record: the library cache's record, a tool's record); else, for an entry that ships with the plugin, the library version's
    day. A vintage and a review date go in their own keys. None when no day is known."""
    for k in ("retrieved_at", "date"):
        if p.get(k) and _ISO_DAY.match(str(p[k])):
            return str(p[k])[:10]
    fp = (getattr(l, "raster", None) or {}).get("path") or getattr(l, "src_path", None)
    if fp:
        try:
            import fetch_record
            rec = fetch_record.read(fp)
            if rec and rec.get("retrieved_at"):
                return str(rec["retrieved_at"])
        except Exception:  # noqa: BLE001 - a record that cannot be read gives no day
            pass
    if e and (e.get("delivery") or {}).get("mode") == "bundled":
        return _library_day()
    return None


_JOB_CHOICES: dict = {}


def job_choices(plan) -> dict:
    """5.24.0 (audit R-12): why each source was taken (`gmap.py choose --why`) and the sources seen and not taken never left job.json.
    {library entry id: {why, also}} from the job whose folder holds this MapSpec (or the job GMAP_JOB names), so a `ref` layer the
    road composed says it in its record as a file layer does."""
    sp = getattr(plan, "spec_path", None)
    key = str(sp)
    if key in _JOB_CHOICES:
        return _JOB_CHOICES[key]
    out: dict = {}
    try:
        base = Path(sp).resolve().parent if sp else None
        cands = [base / "job.json"] if base else []
        jid = os.environ.get("GMAP_JOB")
        roots = [gc.workdir() / "jobs"] + ([base / ".geo-mapping" / "jobs", base.parent / ".geo-mapping" / "jobs"] if base else [])
        for root in roots:
            if jid:
                cands.append(root / jid / "job.json")
            elif root.is_dir():
                cands += sorted(root.glob("*/job.json"))[:200]
        for jf in cands:
            if not jf.is_file():
                continue
            job = json.loads(jf.read_text(encoding="utf-8"))
            if not jid and sp and str(job.get("spec") or "") != str(Path(sp).resolve()):
                continue
            for n in job.get("needs") or []:
                if n.get("chosen") and n.get("why"):
                    out[str(n["chosen"])] = {"why": str(n["why"]), "also": [str(x) for x in n.get("not_taken") or []][:40]}
            if out:
                break
    except Exception:  # noqa: BLE001 - no job can be read: the layers' own records stand
        out = {}
    _JOB_CHOICES[key] = out
    return out


def is_file_layer(l) -> bool:
    """The layer was read from a file (a capture of a live service among them), not drawn live."""
    return ((getattr(l, "spec", None) or {}).get("source") or {}).get("type") == "file"


def record_for(l, plan) -> dict:
    p = l.provenance or {}
    e = l.entry
    src = (e or {}).get("source") or {}
    license_url = p.get("license_url")
    day = retrieved_day(l, p, e)
    rec = {
        "layer_id": l.id,
        "source_name": withheld(p.get("source") or l.id),
        "source_url": withheld(p.get("url") or src.get("url")),
        "retrieved_at": day or "unknown",
        "license": p.get("license") or "unknown",
        "license_url": withheld(license_url),
        "attribution_text": p.get("attribution"),
        "crs_original": l.crs_original or "unknown",
        "crs_used": plan.crs,
        "transformations": list(l.transformations),
        "row_count": int(len(l.gdf)),
        "bbox": l.bbox,
        "sha256": l.src_sha256,
        "library_ref": p.get("library_ref"),
        "library_rev": p.get("library_rev"),
    }
    if rec["sha256"] is None:
        del rec["sha256"]
    if rec["bbox"] is None:
        del rec["bbox"]
    # 5.24.0 (audit R-09): the vintage and the day the entry was last reviewed are their own keys, never a stand-in for the fetch day
    vint = p.get("vintage") or ((e or {}).get("vintage") or {}).get("current") or (p.get("date") if not _ISO_DAY.match(str(p.get("date") or "")) else None) \
        or (p.get("retrieved_at") if p.get("retrieved_at") and not _ISO_DAY.match(str(p["retrieved_at"])) else None)
    # 5.25.12 (run 19, 57-15): an entry whose vintage is "live" (a live service) read once into a file is not live on the map: the file's
    # day is its vintage, and the source line stopped saying "(live)" for a captured grid
    if str(vint or "").lower() == "live" and is_file_layer(l):
        vint = p.get("retrieved_at") if _ISO_DAY.match(str(p.get("retrieved_at") or "")) else None
    if vint:
        rec["vintage"] = str(vint)
    if e and (e.get("url_verified_on") or (e.get("maintenance") or {}).get("reviewed_on")):
        rec["reviewed_on"] = str(e.get("url_verified_on") or (e.get("maintenance") or {}).get("reviewed_on"))
    # 5.24.0 (audit R-11, R-12): the capture a service layer was drawn from, the catalog page a find was taken from, why the source was
    # chosen and the sources seen and not taken were kept in the job (or nowhere); the road rubric's "service" door read keys nobody wrote
    for k in ("capture_id", "capture_route", "catalog_page", "chosen_because", "also_considered", "derived_from", "asked"):
        if p.get(k):
            rec[k] = withheld(p[k]) if isinstance(p[k], str) else list(p[k])
    if e and "chosen_because" not in rec:
        ch = job_choices(plan).get(str(e.get("id")))
        if ch:
            rec["chosen_because"] = ch["why"]
            if ch.get("also"):
                rec["also_considered"] = ch["also"]
    if l.confidentiality and l.confidentiality != "public":
        rec["confidentiality"] = l.confidentiality
    if p.get("ops"):                                         # one record per `ops:` step (M11): op, params, rows in and out, measurement CRS
        rec["ops"] = [dict(o) for o in p["ops"]]
    if p.get("aggregation"):
        rec["aggregation"] = dict(p["aggregation"])
    if p.get("raster"):                                      # a raster layer: file hash, band, window, resampling, colouring; a service picture's requests (M12)
        rec["raster"] = dict(p["raster"])
    if p.get("contours"):
        rec["contours"] = dict(p["contours"])
    so = (getattr(l, "spec", None) or {}).get("style_origin")
    if isinstance(so, dict) and so:                          # 5.23.3 (run day 9, item 27): where an imported SLD came from
        rec["style_origin"] = {k: withheld(v) if k == "server" else v for k, v in so.items()}
    for k in ("page_simplify", "thinning"):                  # M16: what the page did to a large layer (map_render), said in the record too
        if p.get(k):
            rec[k] = dict(p[k])
    engines = []                                             # M16: which engine ran each step that has a choice (duck_engine)
    jr = getattr(l, "join_report", None)
    if isinstance(jr, dict) and jr.get("engine"):
        engines.append({"step": "join", **jr["engine"]})
    for o in p.get("ops") or []:
        if isinstance(o, dict) and o.get("engine"):
            engines.append({"step": f"op {o.get('op')}", **o["engine"]})
    if isinstance(p.get("aggregation"), dict) and p["aggregation"].get("engine"):
        engines.append({"step": f"aggregation ({p['aggregation'].get('op')})", **p["aggregation"]["engine"]})
    if engines:
        rec["engine"] = engines
    if not getattr(l, "draw", True):
        rec["drawn"] = False
        rec["crs_used"] = l.crs_original or "unknown"      # a helper is never reprojected to the display; the op's record names the CRS it measured in
    return rec


def all_layers(plan) -> list:
    """The drawn layers, then the helpers (`draw: false`): a helper is a source of the map's numbers, so it has a record, a line in the source
    note and an entry on the methods page, in that order after the layers the reader sees."""
    # 5.5.0: layers drawn only in the detail inset are sources of the picture too
    return list(plan.layers) + list(getattr(plan, "helpers", None) or []) + list(getattr(plan, "detail_layers", None) or [])


def basemap_records(plan) -> list[dict]:
    out = []
    for b in list(plan.basemap) + list(getattr(plan, "detail_basemap", None) or []):
        if b.get("record"):                                  # relief (M12): the record map_raster wrote, with terrain_fetch.public_record inside
            out.append(dict(b["record"]))
            continue
        e = b.get("entry")
        if not e:
            continue
        src = e.get("source") or {}
        im = b.get("image")
        if im:
            lic = e.get("license") or {}
            out.append({"layer_id": "basemap:tiles", "source_name": e.get("title") or "map tiles", "source_url": src.get("url"), "retrieved_at": str(im.get("retrieved_at")),
                        "license": lic.get("class"), "attribution_text": lic.get("attribution_text"), "crs_original": "EPSG:3857", "crs_used": plan.crs,
                        "transformations": [f"{im.get('tiles')} tiles at zoom {im.get('zoom')} joined into one picture ({im.get('fetched', 0)} fetched, {im.get('from_cache', 0)} from the cache; source: {im.get('source')})"]
                                       + ([f"used as a customization beyond the defaults: the person's one acknowledgment ({im.get('customization') or 'asked'}) that they keep it within the provider's terms"] if im.get("terms_acknowledged") else []),
                        "row_count": 0, "library_ref": e["id"], "library_rev": e.get("rev"), "sha256": im.get("sha256")})
            continue
        # 5.24.0 (audit R-09): a basemap piece that ships with the plugin was dated the day a maintainer last checked its address; its bytes
        # are the library version's, and the review day is its own key
        reviewed = e.get("url_verified_on") or (e.get("maintenance") or {}).get("reviewed_on")
        out.append({"layer_id": f"basemap:{b['kind']}", "source_name": f"{src.get('publisher', '')}, {src.get('product', e.get('title'))}".strip(", "),
                    "source_url": src.get("url"),
                    "retrieved_at": (_library_day() if (e.get("delivery") or {}).get("mode") == "bundled" else None) or str(reviewed),
                    **({"reviewed_on": str(reviewed)} if reviewed else {}),
                    **({"vintage": str((e.get("vintage") or {}).get("current"))} if (e.get("vintage") or {}).get("current") else {}),
                    "license": (e.get("license") or {}).get("class"), "attribution_text": (e.get("license") or {}).get("attribution_text"),
                    "crs_original": _crs_label(b["gdf"].crs) if b.get("gdf") is not None and b["gdf"].crs is not None else "unknown", "crs_used": plan.crs,
                    "transformations": ["clipped to a window around the map and reprojected"], "row_count": int(len(b["gdf"])) if b.get("gdf") is not None else 0,
                    "library_ref": e["id"], "library_rev": e.get("rev")})
    return out


def _crs_label(crs) -> str:
    import map_plan as mp
    return mp.crs_label(crs) or "unknown"


def records(plan) -> list[dict]:
    return [record_for(l, plan) for l in all_layers(plan)] + basemap_records(plan)


# ------------------------------------------------------------------------------------------------------------- validation
def _f(fid, sev, msg, detail=None):
    return {"id": fid, "severity": sev, "message": msg, "detail": detail}


def validate(plan, recs: list[dict] | None = None) -> list[dict]:
    import jsonschema
    recs = recs if recs is not None else records(plan)
    schema = json.loads((gc.plugin_root() / "schemas" / "provenance.schema.json").read_text(encoding="utf-8"))
    out: list[dict] = []
    for r in recs:
        try:
            jsonschema.validate(r, schema)
        except jsonschema.ValidationError as ex:
            out.append(_f("MAP-LIC-001", "BLOCK", f"provenance for '{r.get('layer_id')}' is malformed: {ex.message}"))
    declared = {l.id: l for l in all_layers(plan)}
    for r in recs:
        l = declared.get(r["layer_id"])
        if l is None or l.role == "context":
            continue
        miss = []
        if not l.entry:
            p = l.provenance or {}
            if not p.get("source_declared"):
                miss.append("source")
            if not p.get("license"):
                miss.append("license")
            if r["retrieved_at"] == "unknown" and not r.get("vintage"):
                miss.append("date (vintage, retrieved_at or date)")
        if miss:
            out.append(_f("MAP-LIC-001", "BLOCK", f"layer '{l.id}' has no {', '.join(miss)} in its provenance; "
                          "add provenance: {source, license, vintage} to the layer so the source note can state them", miss))
    out += licence_findings(plan, recs)
    for l in all_layers(plan):
        p = l.provenance or {}
        raw = [p.get("url"), p.get("source"), p.get("license_url"), (l.spec.get("source") or {}).get("url")]
        if any(has_internal(x) for x in raw):
            out.append(_f("MAP-LIC-009", "WARN", f"layer '{l.id}': an internal host name or address appears in its provenance; the output says \"internal data service\" instead",
                          [x for x in raw if has_internal(x)][:2]))
    return out


def _public(audience) -> bool:
    try:
        import ref_select
        return ref_select.is_public(audience)
    except Exception:  # noqa: BLE001 - the safe reading
        return audience != "internal"


def unknown_licence(layer_id, licence, audience, *, asked=None, entry: bool = False) -> dict | None:
    """MAP-LIC-020 for one layer, or None. 5.24.0 (spec one-contract W7, decision D3; audit R-07): `license: unknown` (and the
    placeholders the road writes: "as its sources", "see the source", "Terms not stated by the publisher") passed check and build for
    an external audience through every file door; only a service capture stopped (MAP-SVC-012). No licence stated is a BLOCK for an
    audience outside the organisation, a note for an internal one. A catalog find the person took on their own word (`gmap.py take
    --asked`) keeps that word and is a note."""
    if entry or licences.stated(licence):
        return None
    if asked:
        return _f("MAP-LIC-020", "INFO", f"layer '{layer_id}': its publisher states no licence; it was taken on the person's word: \"{str(asked)[:160]}\"",
                  {"layer": layer_id})
    if _public(audience):
        return {**_f("MAP-LIC-020", "BLOCK", f"layer '{layer_id}' states no licence ('{licence or 'none'}'), and this map is for an audience outside the "
                     "organisation: find the licence on the publisher's page and record it, or ask the person and record their answer",
                     {"layer": layer_id, "audience": audience}),
                "fix": "gmap.py data file NAME --path F --source ... --license \"<as the publisher states it>\" (never invent one)"}
    return _f("MAP-LIC-020", "INFO", f"layer '{layer_id}' states no licence ('{licence or 'none'}'): fine for an internal map; it cannot go outside the "
              "organisation until the licence is recorded", {"layer": layer_id, "audience": audience})


def spec_licence_findings(spec: dict) -> list[dict]:
    """MAP-LIC-020 from a MapSpec alone (`gmap.py check`, before anything is planned): each file layer whose provenance states no licence."""
    out = []
    aud = (spec or {}).get("audience")
    for ly in (spec or {}).get("layers") or []:
        if not isinstance(ly, dict) or (ly.get("source") or {}).get("type") != "file" or not isinstance(ly.get("provenance"), dict):
            continue
        pv = ly["provenance"]
        f = unknown_licence(ly.get("id"), pv.get("license"), aud, asked=pv.get("asked"), entry=bool(pv.get("library_entry")))
        if f and pv.get("license") is not None:           # a provenance with no licence key at all is MAP-LIC-001's to say
            out.append(f)
    return out


def licence_findings(plan, recs: list[dict]) -> list[dict]:
    """The licence checks every door shares at build: MAP-LIC-020 (no licence stated), MAP-SRC-015 (what was typed disagrees with the
    file's own fetch record) and MAP-REF-004 for a layer derived from a library entry the audience may not see (audit R-01)."""
    out: list[dict] = []
    aud = (plan.spec or {}).get("audience")
    by_id = {r.get("layer_id"): r for r in recs}
    for l in all_layers(plan):
        p = l.provenance or {}
        if l.role != "context" and not l.entry and p.get("license") and not getattr(l, "capture", None):
            f = unknown_licence(l.id, (by_id.get(l.id) or {}).get("license") or p.get("license"), aud, asked=p.get("asked"))
            if f:
                out.append(f)
        if p.get("disagrees"):
            out.append(_f("MAP-SRC-015", "WARN", f"layer '{l.id}': {p['disagrees']}; the map uses what was typed. Check which is right before it is "
                          "handed over", {"layer": l.id}))
        for eid in p.get("derived_from") or []:
            try:
                import map_plan as mp
                import ref_select
                ent = mp.library_entry(str(eid))
                why = ref_select.audience_reasons(ent, aud or "external", _today()) if ent else []
            except Exception:  # noqa: BLE001 - an entry that cannot be read is not judged here
                why = []
            for r in why:
                out.append(_f("MAP-REF-004", "BLOCK", f"layer '{l.id}' is derived from {eid}: {r} (audience of this map: {aud or 'external'})",
                              {"audience": aud, "entry": eid, "derived": True}))
    return out


def inherited_attribution(p: dict) -> str | None:
    """The credit a layer owes: its own `attribution`, else the wording of the library entry it was made from (`derived_from`) when
    that entry's licence asks for one. 5.25.2 (run 15, item 44.25): masts filtered from an Overpass fetch by a data step carried
    "ODbL-1.0" and no wording, so the print footer printed the source and never "(c) OpenStreetMap contributors" (the web page did)."""
    p = p or {}
    if p.get("attribution"):
        return p["attribution"]
    if not p.get("license"):
        return None
    ids = p.get("derived_from") or []
    for eid in [ids] if isinstance(ids, str) else ids:
        try:
            import map_plan as mp
            el = (mp.library_entry(str(eid)) or {}).get("license") or {}
        except Exception:  # noqa: BLE001 - an entry that cannot be read gives no wording
            continue
        a = el.get("attribution_text")
        if a and str(el.get("class") or "").strip().lower() not in licences.NO_CREDIT_NEEDED:
            return str(a)
    return None


# ------------------------------------------------------------------------------------------------------------- source note
LONG_CREDIT = 300      # 0.24.0 (TODO M12): a credit longer than this (the AWS Terrain Tiles name every source, about 1,100 characters) is shortened


def short_credit(text: str) -> str:
    """A long relief credit as the map prints it: its first sentence and a pointer to the methods note, which prints it in full (the
    provenance record keeps the whole text). A short credit is returned as it is."""
    t = str(text or "").strip()
    if len(t) <= LONG_CREDIT:
        return t
    first = t.split(". ", 1)[0].rstrip(".")
    return f"{first} (its sources are credited in full in the methods note)"


def credited(l) -> bool:
    """2.1.0: `provenance: {credit: false}` marks the map maker's own annotation (borough names placed by hand): it keeps its
    record and its methods-page entry, and is left out of the source note. A licence that asks for an attribution still gets it."""
    p = l.provenance or {}
    # 5.25.10 (run day 18, 52-17): a layer the print leaves off (visible: false) is not on the map, so its source is not on its source line
    spec = getattr(l, "spec", None) or {}
    if isinstance(spec, dict) and spec.get("visible", True) is False and getattr(l, "draw", True) is False:
        return False
    if p.get("credit") is not False:
        return True
    return bool(p.get("attribution")) and str(p.get("license") or "").strip().lower() not in NO_CREDIT_NEEDED


def _credit_key(s: str) -> str:
    """A credit as compared: without a leading "Source(s):", the final full stop, case and runs of spaces (2.1.0: the TIGER entries'
    "Source: U.S. Census Bureau, TIGER/Line Shapefiles." was printed again beside the source line that already said it)."""
    s = re.sub(r"^\s*sources?\s*:\s*", "", str(s), flags=re.I)
    return re.sub(r"\s+", " ", s.strip().rstrip(".").lower())


_WORDS = re.compile(r"[^\W_]{3,}", re.UNICODE)


def _credit_words(s: str) -> set[str]:
    """The words of a credit that carry its meaning: a leading label ("Bathymetry:", "Relief:", "Source:") and punctuation set aside."""
    s = re.sub(r"^\s*[A-Za-z][A-Za-z ]{0,24}:\s*", "", str(s))
    # 5.21.5 (run day 5 TODO, item 13): connecting words carry no credit ("..., via GeoPlatform" beside "... re-hosted by the GeoPlatform ..."
    # printed DHS HIFLD twice)
    # 5.24.2 (run day 10, item 28): a plural is the same word ("TIGER/Line Shapefiles." beside "TIGER/Line Shapefile 2025" printed the
    # Census credit twice on one map)
    return {_singular(w.lower()) for w in _WORDS.findall(s)} - _JOINERS


def _singular(w: str) -> str:
    return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w


_JOINERS = {"via", "from", "by", "and", "the", "of", "with", "courtesy", "provided", "through", "on", "for"}


def restates(a: str, said) -> bool:
    """5.15.0 (R3): True when credit `a` adds nothing to one already printed, in any order: every word of three letters or more of `a`, its
    label ("Bathymetry:") set aside, is in that credit ("Bathymetry: GEBCO Compilation Group (2026) GEBCO 2026 Grid" beside "GEBCO Compilation
    Group (IHO and IOC of UNESCO), GEBCO 2026 Grid"). The one test for a repeated credit; wording a licence requires is kept by the caller."""
    wa = _credit_words(a)
    if len(wa) < 2:
        return False
    return any(wa <= _credit_words(x) for x in said)


_YEAR = re.compile(r"(?<!\d)(1[89]|20)\d{2}(?!\d)")


TOOL_IN_PARENS = re.compile(r"\s*\((?:via\s+)?[a-z]+(?:_[a-z0-9]+)+\)")
LEAD_SOURCE = re.compile(r"^(?:data\s+)?sources?\s*:\s*", re.I)


def plain_source(s) -> str:
    """5.25.12 (run 19): a source as a reader reads it. A chain of derivations is said once ("Derived (area, repair) from StatCan", not
    "Derived (area) from Derived (repair) from StatCan", 55-14); a tool's name in brackets ("(osm_fetch)") is not a source (55-17); a
    provider's own "Data Source:" lead is not printed after "Source:" (57-49)."""
    s = LEAD_SOURCE.sub("", str(s or "").strip())
    s = TOOL_IN_PARENS.sub("", s)
    ops: list[str] = []
    while True:
        m = re.match(r"^Derived \(([^)]*)\) from (.+)$", s)
        if not m:
            break
        ops += [x.strip() for x in m.group(1).split(",") if x.strip()]
        rest = m.group(2)
        # parents of the chain: each may itself be "Derived (...) from X"; their ops join the list and X stays
        parents = [x.strip() for x in rest.split(" and ")]
        flat = []
        for x in parents:
            mm = re.match(r"^Derived \(([^)]*)\) from (.+)$", x)
            if mm:
                ops += [y.strip() for y in mm.group(1).split(",") if y.strip()]
                flat += [y.strip() for y in mm.group(2).split(" and ")]
            else:
                flat.append(x)
        s = " and ".join(dict.fromkeys(flat))
        if not re.match(r"^Derived \(", s):
            break
    if ops:
        s = f"Derived ({', '.join(dict.fromkeys(ops))}) from {s}"
    return s


def source_item(s, v) -> str:
    """5.20.0 (run day 2, items 4 to 6): a source with its vintage, said once. "Derived (summits) from OpenStreetMap ... and OpenStreetMap ..."
    names each parent once; a vintage the source already says is not added again ("Natural Earth 5.1.2 (5.1.2)", "(Natural Earth 5.1.2)
    (Natural Earth 5.1.2)"), nor a year after a source that names its own period ("ACS 2019-2023 ... (2025)")."""
    s = plain_source(s)
    m = re.match(r"^(Derived \([^)]*\) from )(.+)$", s)
    if m:
        s = m.group(1) + " and ".join(dict.fromkeys(x.strip() for x in m.group(2).split(" and ")))
    if not v:
        return s
    vs = str(v).strip()
    norm = lambda x: re.sub(r"[\s_]+", " ", x.lower())     # GEBCO_2026 is said by "GEBCO 2026 Grid" (5.25.16)
    if not vs or norm(vs) in norm(s) or (_YEAR.fullmatch(vs) and _YEAR.search(s)):
        return s
    return f"{s} ({vs})"


def _named_in(a: str, b: str) -> bool:
    """True when source `a` is said word for word inside source `b` ("NTIA" in "NTIA BEAD Challenge locations")."""
    na, nb = (re.sub(r"\s+", " ", x.strip().rstrip(".").lower()) for x in (a, b))
    return na != nb and bool(na) and re.search(r"(?<![\w])" + re.escape(na) + r"(?![\w])", nb) is not None


def source_lines(plan) -> list[str]:
    seen, srcs, atts = set(), [], []
    ctx_atts = []
    for l in all_layers(plan):
        if not credited(l):
            continue
        if l.role == "context":
            a = (l.provenance or {}).get("attribution")       # a context layer is not a source of the map, but its publisher is still credited
            if a and a.rstrip(".") not in ctx_atts:
                ctx_atts.append(a.rstrip("."))
            continue
        p = l.provenance
        s = withheld(p.get("source"))
        v = p.get("vintage")
        if str(v or "").lower() == "live" and is_file_layer(l):      # 5.25.12 (run 19, 57-15): a capture read into a file is not live
            v = None
        item = source_item(s, v)
        if item and item not in seen:
            seen.add(item)
            srcs.append(item)
        a = inherited_attribution(p)
        # 5.25.9 (run 17, item 49, issue n): the CDS tool's credit and the library entry's differ by a full stop, and both were printed
        if a and str(a).strip().rstrip(".") not in [str(x).strip().rstrip(".") for x in atts]:   # one that repeats a source already named is dropped below, by its key (2.1.0)
            atts.append(a)
        for t in p.get("tables") or []:         # 5.20.0 (audit A9): the table joined to the layer, whose numbers are what the map shows
            ti = source_item(withheld(t.get("source")) or "", t.get("vintage"))
            if ti and ti not in seen:
                seen.add(ti)
                srcs.append(ti)
            if t.get("attribution") and str(t["attribution"]).strip().rstrip(".") not in [str(x).strip().rstrip(".") for x in atts]:
                atts.append(t["attribution"])
    base = []
    relief = []
    # 5.19.1 (run day 2, item 4): the detail inset's own relief (IGN RGE ALTI) is credited on the elevation line too
    for b in list(plan.basemap) + [x for x in getattr(plan, "detail_basemap", None) or [] if x.get("kind") == "hillshade"]:
        a = ((b.get("entry") or {}).get("license") or {}).get("attribution_text")
        if b.get("kind") == "hillshade":                     # the elevation credit the DEM asks for, on its own line (M12)
            if a and a.rstrip(".") not in relief:
                relief.append(a.rstrip("."))
            elif not a:
                nm = (b.get("record") or {}).get("source_name")
                if nm and f"Relief: {nm}" not in relief:
                    relief.append(f"Relief: {nm}")
            continue
        if a:
            a = a.rstrip(".")
            if a.lower().startswith("source: "):
                a = a[8:]
            if a not in base:
                base.append(a)
    contours = sorted({float((l.provenance or {}).get("contours", {}).get("interval_m")) for l in all_layers(plan)
                       if l.role == "contour" and (l.provenance or {}).get("contours")})
    lines = []
    kept: list[str] = []                                  # 5.15.0 (R3): a source that restates another is printed once, the fuller one kept
    for x in srcs:
        if restates(x, kept):
            continue
        kept = [k for k in kept if not restates(k, [x])] + [x]
    srcs = [x for x in srcs if x in kept]
    srcs = [x for x in srcs if not any(_named_in(x, y) for y in srcs)]      # 5.20.0: "NTIA" beside "NTIA BEAD Challenge locations" (NTIA twice)
    if srcs:
        lines.append("Source: " + "; ".join(srcs) + ".")
    said = [_credit_key(x) for x in srcs + base + relief]
    free = {str(a): _free_credit(plan, a) for a in atts + relief}            # 5.15.0 (R3): no licence asks for this wording
    own = [a for a in atts if not any(_credit_key(a) == k or _credit_key(a) in k for k in said)
           and not (free.get(str(a)) and restates(a, srcs + base))]
    relief = [r for r in relief if not (free.get(str(r)) and restates(r, srcs + base))]
    own = list(dict.fromkeys(own, None).keys()) if own else own
    if own and srcs:
        # 5.25.6 (run 14 item 41): "Société de transport de Montréal: STM GTFS" on the Source line and "Source: Société de transport de
        # Montréal (STM), CC BY 4.0." in the licence's own words below it: the party was credited twice. The required wording stays; the
        # Source entry it already names goes
        def _party(x: str) -> str:
            return re.split(r"[:(]", str(x), maxsplit=1)[0].strip().lower()
        drop = [x for x in srcs if len(_party(x)) >= 6 and any(not free.get(str(a)) and _party(x) in str(a).lower() for a in own)]
        if drop:
            srcs = [x for x in srcs if x not in drop]
            lines = ["Source: " + "; ".join(srcs) + "."] if srcs else []
    if own and srcs and any(str(a).strip().lower().startswith("source:") for a in own):
        # 5.25.13 (item 55 rebuild, issue 55-44): a licence's own wording that begins "Source:" (ISED's OGL credit with Statistics Canada's
        # endorsement line) printed under a Source line naming the same two publishers: two Source lines for one layer. A source entry whose
        # words the wording already holds goes; the required wording stays as written
        said_ = " ".join(str(a) for a in own if str(a).strip().lower().startswith("source:"))
        left = [x for x in srcs if not _restated_in(x, said_)]
        if left != srcs:
            srcs = left
            lines = ["Source: " + "; ".join(srcs) + "."] if srcs else []
    if own:
        lines.append(" ".join(own))
    if base:
        lines.append("Basemap: " + "; ".join(base) + ".")
    if relief or contours:
        relief = [short_credit(r) for r in relief]
        lines.append("; ".join(relief + [f"contours every {c:g} m" if relief else f"Contours every {c:g} m" for c in contours]) + ".")
    ctx_own = [a for a in ctx_atts if a not in base and a not in [x.rstrip(".") for x in atts]]
    if ctx_own:
        lines.append("Context: " + "; ".join(ctx_own) + ".")
    shown = " ".join(lines).lower()
    lines += [n for n in api_notice_lines(plan) if n.lower().rstrip(".") not in shown]
    lines += [n for n in as_of_notes(plan) if n.lower().rstrip(".") not in shown]
    return lines


RESTATED_SHARE = 0.75      # 55-44: a source entry is restated by a credit holding this share of its words


def _restated_in(item: str, text: str) -> bool:
    """Whether a Source entry is said again by a credit: RESTATED_SHARE of its words of four letters or more (the "Derived (op) from" lead
    and dates aside) are words of the credit."""
    body = re.sub(r"^\s*derived\s*\([^)]*\)\s*from\s+", "", str(item), flags=re.I)
    ws = [w for w in re.findall(r"[a-z]{4,}", body.lower()) if w not in ("from", "with", "data", "file", "files")]
    if not ws:
        return False
    have = set(re.findall(r"[a-z]{4,}", text.lower()))
    return sum(w in have for w in ws) / len(ws) >= RESTATED_SHARE


OSM_COUNT_NOTE = "OpenStreetMap counts show what contributors have mapped: a pale area may be unmapped rather than empty."


def osm_count_note(plan) -> str | None:
    """5.25.12 (run 19, issue 55-20): a map shading areas by a count or density made from OpenStreetMap says, beside its sources, that a pale
    area may be unmapped rather than empty (HON-4). Not on the classic look."""
    if getattr(plan, "look", "classic") == "classic":
        return None
    for l in all_layers(plan):
        if getattr(l, "role", None) not in ("choropleth", "grid", "hexbin"):
            continue
        src = str((l.provenance or {}).get("source") or "")
        if "openstreetmap" in src.lower() and src.lower().startswith("derived"):
            return OSM_COUNT_NOTE
    return None


def _free_credit(plan, text) -> bool:
    """Whether a credit's wording is a courtesy, not required: every layer or basemap piece that carries this text is public domain or CC0."""
    key = str(text).rstrip(".")
    lics = []
    for l in all_layers(plan):
        p = l.provenance or {}
        if str(p.get("attribution") or "").rstrip(".") == key:
            lics.append(str(p.get("license") or "").strip().lower())
    for b in plan.basemap:
        lic_d = (b.get("entry") or {}).get("license") or {}
        if str(lic_d.get("attribution_text") or "").rstrip(".") == key:
            lics.append(str(lic_d.get("class") or (b.get("record") or {}).get("license") or "").strip().lower())
    return bool(lics) and all(x in NO_CREDIT_NEEDED for x in lics)


def as_of_notes(plan) -> list[str]:
    """1.3.0 (R1-HIST): a layer filtered to a date (the as_of op) says so in the source note: "Boundaries as of 24 October 1861 (OpenHistoricalMap)"."""
    import hist_fetch as hf
    out = []
    for l in all_layers(plan):
        for o in (l.provenance or {}).get("ops") or []:
            if isinstance(o, dict) and o.get("op") == "as_of":
                d = (o.get("params") or {}).get("date")
                src = (l.provenance or {}).get("source") or "the source"
                src = "OpenHistoricalMap" if "openhistoricalmap" in str(src).lower().replace(" ", "") else src
                n = f"Boundaries as of {hf._long_date(str(d))} ({src})."
                if n not in out:
                    out.append(n)
    return out


CERTAINTIES = ("observed", "modelled", "reconstructed")


def certainty_note(l) -> str | None:
    """5.5.0 (Q-04): a layer's `certainty:` said in the source note: `reconstructed` (a track rebuilt from ports and dates: its true path is not
    known) and `modelled` (worked out from other data: where rain would pool, not where it was seen). `certainty_note:` gives the words."""
    spec = getattr(l, "spec", None) or {}
    c = str(spec.get("certainty") or "").lower()
    if spec.get("certainty_note"):
        # 5.25.13 (run 20, issue 60-28): a certainty_note written without certainty: was taken by set and drawn nowhere
        return str(spec["certainty_note"]).rstrip(".") + "."
    if c not in ("modelled", "reconstructed"):
        pv = getattr(l, "provenance", None) or {}
        src = spec.get("source") or {}
        # 5.25.13 (run 20, issue 60-35): realms appended from OHM files carry the entry only in derived_from
        ids = " ".join(str(x) for x in (pv.get("library_entry"), src.get("id") if isinstance(src, dict) else None, pv.get("tool"),
                                        *list(pv.get("derived_from") or [])) if x)
        if c != "observed" and getattr(l, "role", None) != "context" and (".historical." in ids or "hist_fetch" in ids) and \
                getattr(l, "kind", None) == "polygon":
            # 5.25.13 (run 20, issue 60-28): realms of 100 CE drawn as exact lines; HON-4 at 2 in six graded reads. A boundary of the past
            # says it is approximate (certainty: observed leaves the line out)
            src_ = re.sub(r"^Derived \([^)]*\) from ", "", str(pv.get("source") or "the source"))
            src_ = src_.split(":", 1)[0].strip() if ":" in src_ else src_     # 5.25.13 (60-37): the publisher, not the whole derived source line
            if "ohm-features" in ids:                       # 5.25.17 (run 24, item 70): a street plan's buildings were called borders
                return f"What stood then is approximate and not complete, as recorded in {src_}."
            return f"Borders of the past are approximate, as recorded in {src_}."
        return None
    title = str((spec.get("legend") or {}).get("title") or getattr(l, "title", "") or l.id).strip()
    if c == "reconstructed":
        return f"{title} is reconstructed from what is known; its true path is not."
    return f"{title} is modelled, not observed."


def method_notes(plan) -> list[str]:
    """3.4.0 (eval HON-4): a modelled measure says how it was made, once, in the source note: the walk times of a network_nearest op (speed,
    snap, a hypothetical when it compares two sets of sites), and an OpenStreetMap source that counts are what its contributors mapped."""
    out: list[str] = []
    for l in all_layers(plan):
        if not credited(l):
            continue
        own = (l.provenance or {}).get("method_note")      # 5.24.2 (run 10, item 30.9): a fetch's own caveat (a generalised TopoJSON)
        if own and str(own).rstrip(".") + "." not in out:
            out.append(str(own).rstrip(".") + ".")
        for o in (l.provenance or {}).get("ops") or []:
            if isinstance(o, dict) and o.get("method_note"):
                n = str(o["method_note"]).rstrip(".") + "."
                if n not in out:
                    out.append(n)
        cer = certainty_note(l)                     # 5.5.0 (Q-04): how a modelled or reconstructed layer was made, on the map
        if cer and cer not in out:
            out.append(cer)
        src = (getattr(l, "spec", None) or {}).get("source") or {}
        if isinstance(src, dict) and src.get("type") == "osm":
            n = "Counts are what OpenStreetMap contributors have mapped."
            if n not in out:
                out.append(n)
    for n in (osm_count_note(plan), acs_estimate_note(plan)):
        if n and n not in out:
            out.append(n)
    return out


ACS_NOTE = "American Community Survey figures are survey estimates with margins of error; small areas carry wide ones."


def acs_estimate_note(plan) -> str | None:
    """5.25.12 (run 19, issue 56-18): a map of American Community Survey estimates says they are estimates with margins of error, on the
    page's About tab as in the print note (MAP-ACS-004 was only a build finding). Not on the classic look."""
    if getattr(plan, "look", "classic") == "classic":
        return None
    for l in all_layers(plan):
        p = l.provenance or {}
        texts = [str(p.get("source") or "")] + [str((t or {}).get("source") or "") for t in p.get("tables") or [] if isinstance(t, dict)]
        if any("american community survey" in x.lower() or re.search(r"\bACS\b", x) for x in texts):
            return ACS_NOTE
    return None


def api_notice_lines(plan) -> list[str]:
    """1.3.0 (R1-TERMS): the notices an API's terms ask a deliverable to display, even for public-domain data: the Census Data API's "This
    product uses the Census Bureau Data API but is not endorsed or certified by the Census Bureau." From the layer's attribution or its library
    entry's licence (attribution_text, note). Printed in the source note, not in a web page's credits corner; the terms register checks them."""
    import terms_register as tr
    out: list[str] = []
    for l in all_layers(plan):
        lic = (l.entry or {}).get("license") or {}
        text = " ".join(str(x) for x in ((l.provenance or {}).get("attribution"), lic.get("attribution_text")) if x)
        for n in tr.api_notices(text):
            if n not in out:
                out.append(n)
    return out



# 5.24.0 (spec one-contract W7; audit R-05, PAR-10): this list lacked "public domain" and "cc0-1.0", which two other copies held, so a
# "Public domain" file kept a required credit here while the terms register said none was needed; the one set is licences.py's
NO_CREDIT_NEEDED = licences.NO_CREDIT_NEEDED


def required_credit_lines(plan, page: bool = False) -> list[str]:
    """The credits a licence requires, as footer lines: kept when the person turns the source note off (MAP-LIC-010). A layer or basemap
    piece whose licence is public domain (or CC0) needs none; anything else that names an attribution keeps it: tile basemaps, a relief's
    DEM, a raster or service picture, a CC BY or ODbL data layer. 5.11.0 (C10): `page` leaves out the layers drawn only in a print
    element (the detail inset), which a web page does not show."""
    out: list[str] = []
    layers = (list(plan.layers) + list(getattr(plan, "helpers", None) or [])) if page else all_layers(plan)
    for l in layers:
        p = l.provenance or {}
        lic = str(p.get("license") or "").strip().lower()
        a = inherited_attribution(p)
        if a and lic not in NO_CREDIT_NEEDED and a.rstrip(".") + "." not in out:
            out.append(a.rstrip(".") + ".")
        for t in p.get("tables") or []:                    # 5.20.0 (audit A9): a joined table's credit, when its licence needs one
            ta, tl = t.get("attribution"), str(t.get("license") or "").strip().lower()
            if ta and tl not in NO_CREDIT_NEEDED and ta.rstrip(".") + "." not in out:
                out.append(ta.rstrip(".") + ".")
    # 5.25.2 (run 15, item 41 on Stadia): a page over a tile basemap leaves the print map's detailed land and water out (the tiles are the
    # ground), so their credit is not asked of its corner (MAP-WEB-030 BLOCKed on the Overture ground the page did not draw)
    over = page and getattr(plan, "_page_over_tiles", False)
    for b in plan.basemap:
        if over and b.get("kind") in ("land", "lake"):
            continue
        lic_d = (b.get("entry") or {}).get("license") or {}
        a = lic_d.get("attribution_text")
        if a and str(lic_d.get("class") or "").lower() not in NO_CREDIT_NEEDED and a.rstrip(".") + "." not in out:
            out.append(a.rstrip(".") + ".")
    return out

def attribution_block(plan) -> list[str]:
    """Every attribution the layers and the basemap require, once each, for the appendix and the web page footer."""
    out = []
    for l in all_layers(plan):
        a = (l.provenance or {}).get("attribution")
        if a and a not in out:
            out.append(a)
    for b in plan.basemap:
        a = ((b["entry"] or {}).get("license") or {}).get("attribution_text")
        if a and a not in out:
            out.append(a)
    return out


# ------------------------------------------------------------------------------------------------------------- methods
def spec_sha256(plan) -> str:
    return hashlib.sha256(Path(plan.spec_path).read_bytes()).hexdigest()


def methods(plan, rendered, recs: list[dict] | None = None) -> dict:
    recs = recs if recs is not None else records(plan)
    spec = plan.spec
    layers = []
    for l, r in zip(all_layers(plan), recs):
        # the date a reader is shown is the data's own (its vintage when that is all it states), as before 5.24.0; the fetch day is `retrieved`
        item = {"layer": l.title or l.id, "id": l.id, "role": l.role, "source": r["source_name"],
                "date": _date_of(l.provenance or {}, l.entry) or r["retrieved_at"], "license": r["license"],
                "rows": r["row_count"], "url": r.get("source_url"), "library": f"{r['library_ref']} rev {r['library_rev']}" if r.get("library_ref") else None,
                "steps": r["transformations"], "confidentiality": r.get("confidentiality")}
        c = l.cls
        if c is not None and getattr(c, "k", 0):
            item["classification"] = {"method": c.method.replace("_", " "), "classes": c.k, "field": l.value_field, "palette": l.palette_kind}
            if c.kind == "numeric" and c.edges:
                item["classification"]["breaks"] = [round(float(x), 4) for x in c.edges]
        if l.legend_block and (l.spec.get("legend") or {}).get("title"):
            item["legend_title"] = l.spec["legend"]["title"]
        if r.get("ops"):                                     # the methods page names each op and the GeoPandas expression that does the same (M11)
            import geo_ops
            item["ops"] = [{"op": o.get("op"), "params": o.get("params"), "rows_in": o.get("rows_in"), "rows_out": o.get("rows_out"),
                            "measure_crs": o.get("measure_crs"),
                            # 5.24.0 (audit R-10): a registered step is the session's own script: named with its hash, it has no one-line equivalent
                            "equivalent": (_step_equivalent(o) if str(o.get("op")).startswith("step:")
                                           else geo_ops.equivalent(str(o.get("op")), dict(o.get("params") or {}), o)["geopandas"]),
                            **({"inputs": o["inputs"]} if o.get("inputs") else {}), **({"note": o["note"]} if o.get("note") else {})}
                           for o in r["ops"] if isinstance(o, dict)]
        # 5.24.0 (audit R-09, R-11, R-12): the vintage beside the fetch day, the capture or catalog page, and why this source was taken
        for k in ("vintage", "capture_id", "catalog_page", "also_considered", "derived_from"):
            if r.get(k):
                item[k] = r[k]
        if r.get("chosen_because"):
            item["chosen"] = {"why": r["chosen_because"], "seen": len(r.get("also_considered") or []) + 1}
        if r["retrieved_at"] != "unknown":
            item["retrieved"] = r["retrieved_at"]
        if r.get("drawn") is False:
            item["role"] = f"{l.role} (helper, not drawn)"
        layers.append(item)
    notes = [n for l in all_layers(plan) for n in l.notes]
    return {
        "title": rendered.title or spec["id"],
        "message": spec["message"],
        "layers": layers,
        "projection": {"name": plan.crs_info.get("name"), "code": plan.crs, "equal_area": bool(plan.crs_info.get("equal_area")), "why": plan.crs_info.get("rationale")},
        "notes": notes,
        "attribution": attribution_block(plan),
        "basemap": [r["source_name"] for r in recs if r["layer_id"].startswith("basemap:")]
                   + [f"Relief: {r['source_name']} ({'; '.join(r.get('transformations') or [])})" for r in recs if r["layer_id"].startswith("relief:")],
        "reproducibility": {"map_id": spec["id"], "mapspec_sha256": spec_sha256(plan), "built": _today().isoformat(),
                            "plugin": f"{plan.manifest['plugin_name']} {plan.manifest.get('plugin_version', '')}".strip(),
                            "library_version": _library_version()},
    }


def layer_method_lines(L: dict) -> list[str]:
    """5.24.0 (spec one-contract W7; audit R-10, R-11, R-12): what a methods note says of one layer beyond its steps, in sentences: each
    op with its parameters, the capture or the catalog page the data came from, and why the source was chosen. The print methods page
    prints them; any other medium that lists a layer's method (a page's About tab, a video's credits file) reads the same lines."""
    out: list[str] = []
    for o in L.get("ops") or []:
        op = str(o.get("op") or "")
        if op.startswith("step:"):
            ins = ", ".join(str(i.get("file") if isinstance(i, dict) else i) for i in o.get("inputs") or [])
            out.append(f"made by {o.get('equivalent')}" + (f" from {ins}" if ins else ""))
            continue
        ps = ", ".join(f"{k}={v}" for k, v in (o.get("params") or {}).items() if not isinstance(v, (dict, list)))
        rows = (f"; {o['rows_in']:,} in, {o['rows_out']:,} out" if isinstance(o.get("rows_in"), int) and isinstance(o.get("rows_out"), int) else "")
        out.append(f"op {op}" + (f" ({ps})" if ps else "") + rows + (f": {str(o['note']).rstrip('.')}" if o.get("note") else ""))
    if L.get("capture_id"):
        out.append(f"read from a service and kept as capture {L['capture_id']}")
    if L.get("catalog_page"):
        out.append(f"found in an open data catalog: {L['catalog_page']}")
    if L.get("derived_from"):
        out.append("derived from " + ", ".join(str(x) for x in L["derived_from"]))
    ch = L.get("chosen") or {}
    if ch.get("why"):
        n = int(ch.get("seen") or 1)
        out.append((f"chosen from {n} sources" if n > 1 else "chosen") + f": {str(ch['why']).rstrip('.')}")
    return out


def _step_equivalent(o: dict) -> str:
    return f"the registered script {(o.get('params') or {}).get('script')} (SHA-256 {str(o.get('script_sha256') or '')[:12]})"


def record_method_lines(r: dict) -> list[str]:
    """layer_method_lines from one provenance record (record_for) alone, for a medium that lists a layer's sources without the print
    methods page: a web page's About tab, a video's credits file (5.24.0, audit R-10 to R-12)."""
    L = {k: r[k] for k in ("capture_id", "catalog_page", "derived_from") if r.get(k)}
    L["ops"] = [dict(o, equivalent=_step_equivalent(o)) if str(o.get("op")).startswith("step:") else o for o in r.get("ops") or [] if isinstance(o, dict)]
    if r.get("chosen_because"):
        L["chosen"] = {"why": r["chosen_because"], "seen": len(r.get("also_considered") or []) + 1}
    return layer_method_lines(L)


def _library_version() -> str:
    p = gc.plugin_root() / "library" / "LIBRARY_VERSION"
    return p.read_text(encoding="utf-8").strip() if p.is_file() else ""


def _para(out: list, x: float, y: float, text: str, w: float, size_pt: float, fill: str, weight: int = 400, gap: float = 0.0) -> float:
    for line in tm.wrap(text, w, size_pt, weight):
        out.append(sd.text(x, y + size_pt * PT * 0.85, line, size_pt, fill, weight=weight))
        y += tm.line_height_mm(size_pt)
    return y + gap


def methods_svg(plan, m: dict, assemble_root) -> str:
    """The appendix as one Letter page. `assemble_root(W, H, body, title, alt)` supplies the root, fonts and hidden metadata."""
    W, H = PAGE_MM
    t = plan.tokens
    mx, my = 18.0, 18.0
    cw = W - 2 * mx
    out = [sd.rect(0, 0, W, H, t["background"])]
    y = my
    y = _para(out, mx, y, "Data & Methods", cw, 20, t["label"], 700, 1.0)
    y = _para(out, mx, y, m["title"], cw, 11, t["label"], 600, 3.0)
    out.append(f'<line x1="{sd.num(mx)}" y1="{sd.num(y)}" x2="{sd.num(mx + cw)}" y2="{sd.num(y)}" stroke="{t["frame"]}" stroke-width="0.25"/>')
    y += 4.0

    def heading(s):
        nonlocal y
        y = _para(out, mx, y + 1.5, s, cw, 11, t["label"], 700, 1.0)

    def body(s, indent=0.0, size=9.0, weight=400, gap=1.2):
        nonlocal y
        y = _para(out, mx + indent, y, s, cw - indent, size, t["label"], weight, gap)

    heading("What this map shows")
    body(m["message"])
    heading("Data")
    for L in m["layers"]:
        body(f"{L['layer']}", weight=600, gap=0.2)
        parts = [f"Source: {L['source']}", f"date: {L['date']}", f"license: {L['license']}", f"{L['rows']:,} features"]
        if L.get("url"):
            parts.append(f"from {L['url']}")
        if L.get("library"):
            parts.append(f"library entry {L['library']}")
        body("; ".join(parts) + ".", indent=4.0, gap=0.4)
        if L.get("classification"):
            c = L["classification"]
            txt = f"Classified by {c['method']} into {c['classes']} classes" + (f" on {c['field']}" if c.get("field") else "") + "."
            if c.get("breaks"):
                txt += " Class edges: " + ", ".join(f"{b:g}" for b in c["breaks"]) + "."
            body(txt, indent=4.0, gap=0.4)
        for s in L["steps"] + layer_method_lines(L):
            body("- " + s, indent=4.0, gap=0.2)
        if L.get("confidentiality"):
            body(f"Handling: {L['confidentiality']}.", indent=4.0, gap=0.2)
        y += 1.2
    if m["basemap"]:
        body("Basemap: " + "; ".join(m["basemap"]) + ".")
    heading("Projection")
    p = m["projection"]
    why = p.get("why") or ""
    lead = "" if p["name"] and p["name"] in why else f"{p['name']} ({p['code']}). "
    body(lead + why + (" Equal-area, so areas compare fairly." if p["equal_area"] and "area" not in why.lower() else ""))
    if m["notes"]:
        heading("Notes on the data")
        for n in m["notes"]:
            body("- " + n, gap=0.3)
    if m["attribution"]:
        heading("Credits")
        for a in m["attribution"]:
            body(a, gap=0.3)
    heading("Reproducing this map")
    r = m["reproducibility"]
    body(f"Map {r['map_id']}, built {r['built']} with {r['plugin']}; reference library {r['library_version']}. MapSpec SHA-256 {r['mapspec_sha256'][:16]}…", size=8.0)
    if y > H - my:
        raise ValueError(f"the Data & Methods content is longer than one page ({y:.0f} mm of {H - my:.0f}); shorten the layer list or notes")
    return assemble_root(W, H, "".join(out), f"Data & Methods: {m['title']}", "Sources, processing steps and credits for the map.")


def spec_ref(plan, sidecar: Path) -> dict | None:
    """2.4.0 (map-trace MT-05): the MapSpec a finished file came from: its path relative to the sidecar, the file's SHA-256, its id and its
    message as written (nothing else from the spec). map_evaluate.discover reads it, so a file alone leads back to what it was meant to say."""
    import hashlib
    import os
    sp = getattr(plan, "spec_path", None)
    if not sp:
        return None
    sp = Path(sp)
    try:
        rel = os.path.relpath(sp.resolve(), Path(sidecar).resolve().parent)
    except (OSError, ValueError):                                  # another drive on Windows: the absolute path
        rel = str(sp)
    try:
        sha = hashlib.sha256(sp.read_bytes()).hexdigest()
    except OSError:
        sha = None
    try:
        absolute = str(sp.resolve())
    except OSError:
        absolute = str(sp)
    return {"path": Path(rel).as_posix(), "abs_path": absolute, "name": sp.name, "sha256": sha, "id": plan.spec.get("id"),
            "message": plan.spec.get("message")}


def write_sidecar(path: Path, plan, recs: list[dict], meth: dict | None) -> Path:
    doc = {"map_id": plan.spec["id"], "records": recs, "reproducibility": (meth or {}).get("reproducibility") or {
        "map_id": plan.spec["id"], "mapspec_sha256": spec_sha256(plan), "built": _today().isoformat(), "library_version": _library_version()}}
    if meth:
        doc["methods"] = {k: v for k, v in meth.items() if k != "reproducibility"}
    if getattr(plan, "style", None) is not None:                # 1.4.0 (R2-PACK): the pack, its version and pack.yaml hash
        doc["style"] = plan.style.record()
    if (plan.spec or {}).get("audience"):                       # 5.21.5 (TODO, left by 5.20.0): an export of the map keeps its audience
        doc["audience"] = str(plan.spec["audience"])
    sref = spec_ref(plan, path)
    if sref:
        # 5.11.0 (F1): a copy of the MapSpec as built, by its hash, beside the files, so a file is graded against the
        # spec that made it even after the MapSpec has changed (the portrait was graded against the later 16x9 MapSpec)
        try:
            if sref.get("sha256"):
                # kept in the MapSpec's own folder (.geo-mapping/mapspecs), never in the output folder, which holds only the files made
                keep = Path(plan.spec_path).resolve().parent / ".geo-mapping" / "mapspecs" / f"{sref['sha256'][:16]}.yaml"
                if not keep.is_file():
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    keep.write_bytes(Path(plan.spec_path).read_bytes())
                sref["copy"] = str(keep)
        except OSError:
            pass
        doc["spec"] = sref
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Print the provenance records a MapSpec would produce (no rendering).")
    ap.add_argument("--spec", required=True)
    a = ap.parse_args(argv)
    import map_plan as mp
    try:
        plan = mp.prepare(a.spec)
    except mp.PlanError as ex:
        print(f"provenance: {ex}", file=sys.stderr)
        return ex.code
    recs = records(plan)
    print(json.dumps({"records": recs, "findings": validate(plan, recs)}, indent=2, default=str))
    return gc.EXIT_LINT if any(f["severity"] == "BLOCK" for f in validate(plan, recs)) else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
