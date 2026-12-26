#!/usr/bin/env python3
"""fetch_record: one reader for the record a fetch tool leaves beside the file it wrote (5.24.0).

    fetch_record.py read FILE            the record found beside a data file, normalised, as JSON (or "no record")

5.24.0 (spec one-contract W7; audit R-06, R-09): the fetch tools write about fourteen record shapes and `gmap.py data add` read none
of them, so a file was credited to the need's chosen library entry whatever it was (an ODbL OpenStreetMap extract was recorded as
Natural Earth, public domain) and dated the day it was added. `read(path)` finds the record whatever its shape and gives one answer:

    {source, source_url, license, attribution, retrieved_at, sha256, tool, entry, capture_id, catalog_page,
     vintage, record, shape}  or None

`retrieved_at` is the day the bytes were fetched (an ISO date), never a vintage label or a review date; a vintage goes in `vintage`.
`record` is the record file read and `shape` which of the shapes below it was. A value the record does not state is None: when the
record names a library entry, licence and credit are filled from the entry's own fields (licences.entry_terms).

Shapes, each by the file it sits in (FILE is the data file, STEM its name without the suffix):

    capture            <folder>/capture.json                  a service capture (service_query, request_kit ingest)
    side-capture       STEM.capture.json                      postgis_client, a WCS coverage (service_tools.fetch_coverage)
    fetch              STEM.json, FILE.json                   osm, geofabrik, hist_fetch, osm history, wikidata, census_query, fcc_bdc,
                                                              geoboundaries, hdx_cod, library_request, socrata, a REST library entry,
                                                              and ref_fetch's own cache record
    record             FILE.record.json                       chain_venues
    geocode            STEM.geocode.json                      geocode
    isochrone          STEM.isochrone.json                    isochrone
    fetch-json         STEM.fetch.json, FILE.fetch.json       a record another tool wrote in the same keys
    provenance         STEM.provenance.json, FILE.provenance.json, <folder>/provenance.json or ../provenance.json
                                                              a built map's sidecar or a data package's: the record of the layer named STEM
    earthdata          <folder>/earthdata-fetch.json          earthdata
    cds                <folder>/cds-<job>.json                cds_retrieve
    manifest           <folder>/manifest.yaml or .json        a request kit's fetch manifest (run by the person)
    cache              a file in the library cache            named after its entry: the entry's terms, the day the file was written
    lineage            a line in lineage.jsonl                a file read or converted from a library entry (ref_fetch read, geo_convert)
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

KEYS = ("source", "source_url", "license", "attribution", "retrieved_at", "sha256", "tool", "entry", "capture_id", "catalog_page")
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
MAX_RECORD_BYTES = 20_000_000


def _day(v) -> str | None:
    """An ISO day from a date or a timestamp; None for anything else (a vintage label is never a fetch day)."""
    m = _DATE.match(str(v or "").strip())
    return m.group(1) if m else None


def _load(p: Path):
    try:
        if not p.is_file() or p.stat().st_size > MAX_RECORD_BYTES:
            return None
        if p.suffix.lower() in (".yaml", ".yml"):
            import yaml
            d = yaml.safe_load(p.read_text(encoding="utf-8"))
        else:
            d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a file that is not a record is no record
        return None
    return d if isinstance(d, dict) else None


def _text(v, n: int = 300) -> str | None:
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s[:n] or None


def _licence_of_capture(lic) -> str | None:
    """A capture's licence block as one text: the profile's stated default, else the service's own words (constraints, fees, copyright)."""
    if not isinstance(lic, dict):
        return _text(lic)
    pd = str(lic.get("profile_default") or lic.get("default") or "").strip()
    if pd and pd.lower() not in ("unknown", "per-service-abstract"):
        return pd
    for k in ("access_constraints", "fees", "copyright", "abstract"):
        if _text(lic.get(k)) and str(lic.get(k)).strip().lower() not in ("none", "n/a"):
            return _text(lic[k], 200)
    return "unknown" if pd else None


def _entry_id(*vals) -> str | None:
    for v in vals:
        if isinstance(v, dict):
            v = v.get("id")
        if isinstance(v, str) and v.startswith("ref."):
            return v.split("@")[0]
    return None


def _tool_of(d: dict, shape: str) -> str | None:
    """The tool that wrote a record, from the record's own keys (never from the file's name)."""
    if shape in ("geocode", "isochrone", "earthdata"):
        return {"earthdata": "earthdata_fetch"}.get(shape, shape)
    if shape == "cds":
        return "cds_fetch"
    if shape == "record":
        return "chain_venues"
    if shape == "manifest":
        return _text((d.get("run") or {}).get("tool"), 60) or "request kit"
    if d.get("capture_version") or shape in ("capture", "side-capture"):
        return {"postgis": "postgis_fetch", "wcs-coverage": "ogc_fetch_coverage"}.get(str(d.get("kind") or ""), "ogc_fetch_features")
    if d.get("via") == "geofabrik" or "osm_base" in d:
        return "hist_fetch" if "as_of" in d else "osm_fetch"
    if d.get("op") and "filter" in d and "tiles" in d:
        return "osm_history"
    if "query" in d and "geometry_column" in d:
        return "wikidata_fetch"
    if "dataset" in d and "group" in d:
        return "census_query"
    if "biz_res" in d or "technology" in d:
        return "fcc_bdc_fetch"
    if d.get("request_version"):
        return "socrata" if d.get("request") == "socrata" else "library_request"
    if "iso3" in d and "level" in d:
        return "hdx_cod" if "dataset" in d else "geoboundaries"
    if d.get("fetch_version"):
        # 5.25.13 (run 20, issues 60-6, 60-10): a record that names its own tool (hist_fetch, github_fetch) is that tool's, not ref_fetch's
        own = _text(d.get("tool"), 60) if isinstance(d.get("tool"), str) else None
        if own:
            return own
        if "as_of" in d and "admin_level" in d:
            return "hist_fetch"
        return "ref_fetch"
    if isinstance(d.get("tool"), str) and d["tool"].strip():
        return _text(d["tool"], 60)           # 5.25.13 (run 20, issue 59-4): climate_read's sidecar names its own tool
    return None


def _time_note(d: dict) -> str | None:
    """5.25.12 (run 19, issue 57-41): a coverage captured with a time (WCS subset=time) or with the server's default time says which time it
    shows; the page and the print notes carry it, so a forecast hour or a radar scan is never shown without its time."""
    if not isinstance(d, dict) or not any(k in d for k in ("time_asked", "time_note", "time_tags")):
        return None
    if d.get("time_asked"):
        return f"Valid time {_text(d['time_asked'], 40)} (the time asked of the service)"
    tags = d.get("time_tags") if isinstance(d.get("time_tags"), dict) else {}
    for k, v in tags.items():
        if v and re.search(r"valid|forecast|time", str(k), re.I):
            return f"Valid time {_text(v, 40)} (as the service stamped the file)"
    return "Shown at the service's default time when it was captured; the exact hour was not recorded"


def normalise(d: dict, shape: str, record: Path | None = None) -> dict:
    """One record of any shape as the keys of KEYS (plus vintage, record, shape). Keys the record does not state are None."""
    pv = d.get("provenance") if isinstance(d.get("provenance"), dict) else {}
    res = d.get("result") if isinstance(d.get("result"), dict) else {}
    lic = d.get("license") if d.get("license") is not None else d.get("licence")
    cap_like = isinstance(lic, dict) or shape in ("capture", "side-capture")
    srv = d.get("server") if isinstance(d.get("server"), dict) else {}
    host = _text(d.get("host"), 120)
    from_cat = lic.get("from_catalog") if isinstance(lic, dict) else None
    cat = d.get("catalog")
    title = _text(srv.get("title")) or (_text(lic.get("service_title")) if isinstance(lic, dict) else None)
    source = _text(pv.get("source")) or _text(d.get("source") if not isinstance(d.get("source"), dict) else None) or _text(d.get("source_name"))
    if not source and cap_like and (title or host):
        source = ", ".join(x for x in (title, host if host != "withheld" else None) if x)
    if not source and shape in ("geocode", "isochrone"):
        source = f"{_text(d.get('provider'), 60) or shape} ({shape})"
    if not source and shape == "record":                    # chain_venues reads OpenStreetMap only; its record states no source line
        source = "OpenStreetMap places by chain or category (chain_venues)"
    if not source and shape == "manifest":
        svc = d.get("service") if isinstance(d.get("service"), dict) else {}
        source = f"{_text(svc.get('type'), 40) or 'a service'} (run by the person from a request kit)"
    out = {
        "source": source,
        "source_url": _text(pv.get("url") or d.get("source_url") or (d.get("url") if isinstance(d.get("url"), str) else None) or d.get("page"), 500),
        "license": _text(pv.get("license") or pv.get("licence")) or (_licence_of_capture(lic) if cap_like else _text(lic)) or _text(d.get("licence_id") if not lic else None),
        "attribution": _text(pv.get("attribution") or pv.get("attribution_text") or d.get("attribution") or d.get("attribution_text") or d.get("credit")
                             or (lic.get("attribution") if isinstance(lic, dict) else None)
                             or (lic.get("copyright") if isinstance(lic, dict) else None), 1200),
        "retrieved_at": (_day(d.get("retrieved_at")) or _day(pv.get("retrieved_at")) or _day(d.get("fetched_on")) or _day(d.get("captured_at"))
                         or _day(d.get("finished_at")) or _day((d.get("run") or {}).get("finished_at") if isinstance(d.get("run"), dict) else None)),
        "sha256": _text(d.get("sha256") or res.get("sha256"), 64),
        "tool": _tool_of(d, shape),
        "entry": _entry_id(pv.get("library_ref"), d.get("library_ref"), d.get("entry"), d.get("library_entry"), d.get("id") if not d.get("capture_version") else None),
        "capture_id": _text(d.get("id"), 120) if d.get("capture_version") and d.get("id") else None,
        "catalog_page": _text((from_cat.get("page") if isinstance(from_cat, dict) else None) or (cat.get("page") if isinstance(cat, dict) else None), 500),
        "vintage": _text(pv.get("vintage") or d.get("vintage") or d.get("as_of") or d.get("year"), 80),
        "license_url": _text(pv.get("license_url") or d.get("license_url"), 300),
        "method_note": _text(pv.get("method_note") or d.get("method_note") or _time_note(d), 300),     # 5.24.2 (run 10, item 30.9): a fetch's caveat
        "record": str(record) if record else None,
        "shape": shape,
        # 5.25.10 (run day 18, 52-10): where a capture read from, so a capture of a library entry's own service is recorded as that entry
        "host": host if host and host != "withheld" else None,
        "layer": _text((d.get("request") or {}).get("layer") if isinstance(d.get("request"), dict) else None, 200),
    }
    if out["sha256"] and not re.fullmatch(r"[0-9a-f]{64}", out["sha256"]):
        out["sha256"] = None
    if isinstance(lic, dict) and lic.get("copyright") and out.get("attribution") == _text(lic.get("copyright"), 1200):
        out["_att_from_service"] = True                    # 5.25.12 (run 19, 55-23): the service's own copyright text, not a credit line
    return _with_entry(out)


def _with_entry(out: dict) -> dict:
    """A record that names a library entry and leaves the licence or the credit unsaid takes them from the entry's own fields."""
    if not out.get("entry") or (out.get("license") and out.get("attribution") and out.get("tool") and not out.get("_att_from_service")):
        out.pop("_att_from_service", None)
        return out
    try:
        import licences
        import ref_library as rl
        e = next((x for x in rl.all_entries("all") if x.get("id") == out["entry"]), None)
    except Exception:  # noqa: BLE001 - without the library the record stands as it is
        e = None
    if not e:
        out.pop("_att_from_service", None)
        return out
    t = licences.entry_terms(e)
    out["license"] = out.get("license") or t.get("license")
    if out.pop("_att_from_service", False) and t.get("attribution"):
        # 5.25.12 (run 19, issue 55-23): a page's credit corner carried the service's long bilingual copyright text, cut off with "...";
        # a capture of a library entry's own service is credited in the entry's short attribution
        out["attribution"] = t["attribution"]
    out["attribution"] = out.get("attribution") or t.get("attribution")
    out["tool"] = out.get("tool") or (e.get("delivery") or {}).get("tool")
    if not out.get("source"):
        src = e.get("source") or {}
        out["source"] = f"{src.get('publisher') or ''}: {e.get('title') or e['id']}".strip(": ")
    return out


def _names_file(d: dict, p: Path) -> bool:
    """Whether a folder-level record is about this file (its result path, or a file it lists)."""
    blob = json.dumps(d, default=str)
    return p.name in blob or p.stem in blob


def candidates(p: Path) -> list[tuple[str, Path]]:
    """(shape, record file) for every place a record of this data file could sit, nearest first."""
    stem, folder = p.stem, p.parent
    out = [("record", p.with_name(p.name + ".record.json")), ("side-capture", p.with_suffix(".capture.json")), ("geocode", p.with_suffix(".geocode.json")),
           ("isochrone", p.with_name(stem + ".isochrone.json")), ("fetch-json", p.with_suffix(".fetch.json")), ("fetch-json", p.with_name(p.name + ".fetch.json")),
           ("fetch", p.with_name(p.name + ".json")), ("fetch", p.with_suffix(".json")),
           ("provenance", p.with_suffix(".provenance.json")), ("provenance", p.with_name(p.name + ".provenance.json")),
           ("capture", folder / "capture.json"), ("earthdata", folder / "earthdata-fetch.json")]
    try:
        out += [("cds", q) for q in sorted(folder.glob("cds-*.json"))[:20]]
    except OSError:
        pass
    out += [("manifest", folder / "manifest.yaml"), ("manifest", folder / "manifest.json"),
            ("provenance", folder / "provenance.json"), ("provenance", folder.parent / "provenance.json")]
    return [(s, q) for s, q in out if q != p]


def _from_provenance(d: dict, p: Path) -> dict | None:
    """A built map's sidecar or a data package's provenance.json: the record of the layer this file holds."""
    recs = [r for r in d.get("records") or [] if isinstance(r, dict)] if isinstance(d.get("records"), list) else []
    if not recs and d.get("source_name"):
        recs = [d]
    r = next((r for r in recs if str(r.get("layer_id")) == p.stem), None) or (recs[0] if len(recs) == 1 else None)
    if r is None:
        return None
    return {"source": r.get("source_name"), "url": r.get("source_url"), "license": r.get("license"), "license_url": r.get("license_url"),
            "attribution": r.get("attribution_text"), "retrieved_at": r.get("retrieved_at"), "sha256": r.get("sha256"),
            "library_ref": r.get("library_ref"), "vintage": r.get("vintage")}


def _from_cache(p: Path) -> dict | None:
    """A file in the library cache is named after its entry (ref_fetch.cache_name): the entry's terms; the fetch day is the day the file
    was written, when no record sits beside it."""
    try:
        import ref_fetch
        import ref_library as rl
        if ref_fetch.cache_dir().resolve() != p.parent.resolve():
            return None
        ids = sorted((str(e.get("id")) for e in rl.all_entries("all") if e.get("id")), key=len, reverse=True)
    except Exception:  # noqa: BLE001
        return None
    eid = next((i for i in ids if p.name == f"{i}{p.suffix}" or p.name.startswith(i + "-") or p.name.startswith(i + ".")), None)
    if not eid:
        return None
    try:
        day = dt.date.fromtimestamp(p.stat().st_mtime).isoformat()
    except OSError:
        day = None
    return _with_entry({**{k: None for k in KEYS}, "entry": eid, "retrieved_at": day, "tool": "ref_fetch", "vintage": None, "license_url": None,
                        "record": None, "shape": "cache"})


def entries_behind(path) -> list[str]:
    """The library entries a file was made from, through the files before it (lineage.py): the entry a line names, and the entry of a cached
    library file or of a tool's own record."""
    try:
        import lineage
        chain = lineage.ancestors(str(path))
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for q in chain:
        eid = str(q)[4:] if str(q).startswith("ref:") else (read(q) or {}).get("entry") if Path(str(q)).is_file() else None
        if eid and eid not in out:
            out.append(eid)
    return out


def _from_lineage(p: Path) -> dict | None:
    try:
        import lineage
        refs = [x[4:] for x in lineage.ancestors(str(p)) if str(x).startswith("ref:")]
    except Exception:  # noqa: BLE001
        return None
    if len(set(refs)) != 1:
        return None
    return _with_entry({**{k: None for k in KEYS}, "entry": refs[0], "vintage": None, "license_url": None, "record": None, "shape": "lineage"})


def read(path) -> dict | None:
    """The fetch record beside a data file, normalised (the module's header lists the shapes), or None when the file has none."""
    p = Path(path).expanduser()
    for shape, q in candidates(p):
        d = _load(q)
        if d is None:
            continue
        if shape == "provenance":
            d = _from_provenance(d, p)
            if d is None:
                continue
        elif shape in ("capture", "earthdata", "cds", "manifest") and not _names_file(d, p):
            continue                                        # a folder's record that is about another file
        elif shape == "fetch" and not any(k in d for k in ("retrieved_at", "provenance", "fetch_version", "request_version", "license", "licence", "attribution",
                                                           "attribution_text", "as_of", "sha256")):
            continue                                        # a JSON file beside the data that is not a record (a GeoJSON twin, a style)
        out = normalise(d, shape, q)
        if shape == "fetch" and not out.get("entry"):
            c = _from_cache(p)                              # the library cache's own record names no entry: the file's name does
            if c:
                out = _with_entry({**out, "entry": c["entry"], "tool": out.get("tool") or "ref_fetch"})
        if any(out.get(k) for k in ("source", "license", "attribution", "entry", "retrieved_at")):
            return out
    return _from_cache(p) or _from_lineage(p)


def day(path) -> str | None:
    """The day a file was fetched, from the record beside it; None when nothing says."""
    try:
        return (read(path) or {}).get("retrieved_at")
    except Exception:  # noqa: BLE001 - a record that cannot be read gives no day
        return None


def thinned(path) -> dict | None:
    """{every, cell_m, native_m} of a raster whose fetch kept one cell in several, from the record beside it; None when it is whole or silent."""
    for shape, q in candidates(Path(path).expanduser()):
        d = _load(q) if shape == "fetch" else None
        every = int((d or {}).get("factor") or 1) if str((d or {}).get("factor") or 1).isdigit() else 1
        if every > 1:
            return {"every": every, "entry": d.get("entry")}
    return None


# ------------------------------------------------------------------------------------------------ the files a layer was read from
def files_of(layer_spec: dict, entry: dict | None, base: Path, read_: dict | None = None) -> list[Path]:
    """Every file a layer's rows came from: the person's own, the entry's bundled or kept file (one for each variant), or the one a door read for
    the map's window and named itself (`read_`: {layer id: files})."""
    src = layer_spec.get("source") or {}
    named = (read_ or {}).get(layer_spec.get("id"))
    if named:
        found = [Path(p) for p in named]
    elif src.get("type") == "file":
        found = [base / Path(src["path"])]                  # an absolute path stands as it is
    elif src.get("type") == "ref" and entry:
        d = entry.get("delivery") or {}
        found = []
        if d.get("mode") == "bundled":
            found = [(gc.plugin_root() if entry["_scope"] == "shipped" else gc.workdir()) / d["path"]]
        elif d.get("mode") == "fetch":
            import ref_fetch
            v = src.get("variant")
            found = [ref_fetch.cached_path(entry, str(x)) for x in v] if isinstance(v, (list, tuple)) and v else [ref_fetch.cached_path(entry, v)]
    else:
        found = []
    return found if found and all(p is not None and p.is_file() for p in found) else []


def mark(layer, files: list) -> None:
    """The layer's files, their names and one hash over them in order."""
    import hashlib
    layer.src_paths = list(files)
    if not files:
        layer.src_file = layer.src_sha256 = None
        return
    h = hashlib.sha256()
    for p in files:
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    layer.src_file, layer.src_sha256 = " + ".join(p.name for p in files), h.hexdigest()


def disagreement(rec: dict | None, source: str | None, licence: str | None) -> str | None:
    """What the person typed against what the file's own record says, as one sentence, or None when they agree (or there is no record).
    Licences are compared by what they allow (licences.classify), so "ODbL 1.0" agrees with "ODbL-1.0" and with "share-alike"."""
    if not rec:
        return None
    import licences
    said = []
    if licence and rec.get("license") and licences.stated(rec["license"]):
        a, b = licences.classify(licence), licences.classify(rec["license"])
        # 5.25.6 (run 13, item 37): a record whose licence field holds no licence a reader can classify (a WFS service title: "Defra Network
        # WFS server provided by the Environment Agency") does not disagree with a licence typed by name; and the sentence names the source
        if b.get("class") == "unknown" and a.get("class") != "unknown":
            return None
        if not licences.same_terms(a, b):
            who = rec.get("source") or rec.get("entry") or rec.get("tool") or "the fetch"
            said.append(f"the licence typed is '{licence}' and the file's own record ({who}) says '{rec['license']}'")
    return "; ".join(said) or None


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="The fetch record beside a data file, whatever tool wrote it, in one shape.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read", help="print the normalised record of a data file")
    r.add_argument("file")
    a = ap.parse_args(argv)
    rec = read(a.file)
    print(json.dumps(rec, indent=2) if rec else f"no record beside {a.file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
