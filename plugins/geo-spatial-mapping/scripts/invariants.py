"""invariants: what holds on every surface of every map, checked on what was drawn (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.3).

    of_build(res)            the findings of a build's display parts (`res["display"]`, display/record.py)
    credits(part)            301 to 305 on one surface: the ledger against the source note as printed
    hidden(part)             105 on one surface: the layers switched off against the key as drawn
    shapes(part)             901 on one surface: the shapes as they were handed to the drawing
    served(part)             903 on one surface: each source the MapSpec names against the one read, and the credit of the one read
    page(part)               the same on a page, from its own state at each size (window.__gmap.state(), lints/web_layout_check.py)

The frame (0xx) is measured in invariants_frame, the key and the classes (1xx, 2xx) in invariants_key, the names and the layout (4xx, 5xx) in
invariants_names, on one surface and between the surfaces of a map.

data/invariants.yaml states each one. While its mode is `observe` a finding is a note (INFO): it is read on the panel for one release, and
becomes a warning or a block only when at most one in twenty was a false alarm.
"""
from __future__ import annotations

import functools
import re

import gmap_common as gc
from display import decisions
from display import parties as P

YEARS = re.compile(r"(?<!\d)([12]\d{3})\s*(?:-|\u2013|to)\s*([12]\d{3})(?!\d)")
_LEAD = r"(?:data\s+)?sources?|data|credits?|basemap|elevation|relief|imagery|context|bathymetry"
RAW = (("an entry id", re.compile(r"\b(?:ref|svc|cat|user)\.[a-z0-9-]+\.[a-z0-9.\-]+", re.I)),
       ("a script", re.compile(r"\b[a-z_]+\.py\b|\b(?:gmap|geopandas|rasterio|ogr2ogr|gdal\w*)\b", re.I)),
       ("a file name", re.compile(r"\b[\w\-]+\.(?:tiff?|gpkg|geojson|json|csv|tsv|xlsx?|shp|zip|parquet|kml|kmz|gpx|nc|pmtiles|fgb)\b", re.I)),
       ("the steps of a file", re.compile(r"\bDerived \([^)]*\) from\b")),
       ("a doubled lead", re.compile(rf"\b(?:{_LEAD})\s*:\s*(?:{_LEAD})\s*:", re.I)))


@functools.lru_cache(maxsize=1)
def catalogue() -> dict:
    return (gc.load_yaml(gc.plugin_root() / "data" / "invariants.yaml") or {}).get("invariants") or {}


def finding(fid: str, message: str, detail=None) -> dict:
    row = catalogue()[fid]
    return {"id": fid, "severity": "INFO" if row["mode"] == "observe" else row["severity"], "message": message, "detail": detail}


def _bare(x) -> str:
    return " " + " ".join(re.sub(r"[^\w]+", " ", str(x or "").replace(".", "").lower()).split()) + " "


def _forms(r: dict) -> list[str]:
    """Every way a holder's own name is written, the longest first."""
    pub = P.by_key(str(r["id"])[2:]) if str(r["id"]).startswith("p:") else None
    forms = [r["holder"], *(r.get("short") or []), *([pub.get("name"), pub.get("short"), *(pub.get("aka") or [])] if pub else [])]
    return sorted({_bare(f) for f in forms if f and _bare(f).strip()}, key=len, reverse=True)


def _times(text: str, forms: list[str]) -> int:
    t, n = _bare(text), 0
    for f in forms:
        while f in t:
            t, n = t.replace(f, "  |  ", 1), n + 1
    return n


def _once(r: dict) -> int:
    """How many times one credit names its holder: in the wording the licence asks for, and again in the title of what is drawn, which the note prints
    behind it ("Société de transport de Montréal (STM), CC BY 4.0 (STM Montréal GTFS)")."""
    forms = _forms(r)
    titles = [re.sub(rf"^{re.escape(str(r['holder']))}\s*[:,]\s*", "", str(x)) for x in r.get("sources") or []]
    words = max([0, *(_times(x, forms) for x in r.get("wording") or [])])
    return max(1, *(_times(x, forms) for x in [*(r.get("short") or []), *(r.get("sources") or []), r["holder"]]), words + max([0, *(_times(x, forms) for x in titles)]))


def _note(part: dict) -> str:
    """The credits of the source note alone: its lines without the notices."""
    text = " ".join(part.get("printed") or [])
    for n in part.get("notices") or []:
        text = text.replace(n, " ").replace(n.rstrip("."), " ")
    return " ".join(re.sub(r"\b[Ll]and of [^.;]+", " ", text).split())     # says whose land is drawn (credits._lands_of), and is no second credit


def credits(part: dict, where: str = "") -> list[dict]:
    rows, text = part.get("credits") or [], _note(part)
    if not text:
        return []
    on, out = where or part["surface"], []
    for r in rows:
        # a licence's name may stand after the first of its sentences, so each is looked for
        whole = [w for w in r.get("wording") or [] if all(x.rstrip(".") in text for x in re.split(r"(?<=[a-z)]\.)\s+(?=[A-Z])", " ".join(w.split())))]
        # a name inside another holder's own wording is that licence's words ("© OpenStreetMap contributors, Overture Maps Foundation (ODbL)")
        within = sum(_times(w, _forms(r)) for o in rows if o is not r for w in [*(o.get("wording") or []), *(o.get("made_by") or [])] if " ".join(w.split()).rstrip(".") in text)
        n = max(_times(text, _forms(r)) - within, 1 if whole or within else 0)
        if not n:
            out.append(finding("MAP-INV-301", f"{on}: {r['holder']} is not in the source note", {"holder": r["holder"], "layers": r.get("layers")}))
        elif n > _once(r):
            out.append(finding("MAP-INV-301", f"{on}: {r['holder']} is named {n} times in the source note", {"holder": r["holder"], "times": n}))
        if r.get("required") and r.get("wording") and not whole and not any(" ".join(s.split()).rstrip(".") in text for s in r.get("short") or []):
            out.append(finding("MAP-INV-303", f"{on}: the wording {r['holder']} requires is not printed as written: {r['wording'][0][:160]}", {"holder": r["holder"]}))
    said = " ".join(str(x) for r in rows for v in r.values() if isinstance(v, (list, str)) for x in (v if isinstance(v, list) else [v]))
    known = {str(r["id"]) for r in rows} | {P.id_of(p) for p in P.named(said)}
    out += [finding("MAP-INV-302", f"{on}: the source note names {p['name']}, and nothing drawn comes from it", {"holder": p["name"]})
            for p in P.named(text) if P.id_of(p) not in known]
    for what, rx in RAW:
        m = rx.search(text)
        if m:
            out.append(finding("MAP-INV-304", f"{on}: the source note holds {what}: {m.group()}", {"words": m.group()}))
    out += _vintage(part, on)
    return out


def _vintage(part: dict, on: str) -> list[dict]:
    out = []
    for lid, (first, last) in (part.get("years") or {}).items():
        for r in part.get("credits") or []:
            if lid not in (r.get("layers") or []) or len(r["layers"]) > 1 and len(r.get("sources") or []) > 1:
                continue                                   # which of several sources a layer's years belong to is not in the row
            spans = [(int(a), int(b)) for a, b in YEARS.findall(" ".join([*(r.get("sources") or []), *(r.get("vintage") or [])]))]
            if spans and (first < min(a for a, _ in spans) or last > max(b for _, b in spans)):
                a, b = min(a for a, _ in spans), max(b for _, b in spans)
                out.append(finding("MAP-INV-305", f"{on}: {r['holder']} is credited for {a} to {b}, and layer '{lid}' draws {first} to {last}",
                                   {"holder": r["holder"], "layer": lid, "credited": [a, b], "drawn": [first, last]}))
    return out


def hidden(part: dict, where: str = "") -> list[dict]:
    key = {_bare(x) for x in part.get("key") or []}
    return [finding("MAP-INV-105", f"{where or part['surface']}: the key names '{n}', a layer that is switched off", {"layer": h["id"]})
            for h in part.get("hidden") or [] for n in h["names"][:1] if _bare(n) in key]


TORN = (("nan", "with a vertex that is no number"), ("invalid", "with an outline that crosses itself"), ("long", "with an edge that runs the wrong way round the world"))


def shapes(part: dict, where: str = "") -> list[dict]:
    return [finding("MAP-INV-901", f"{where or part['surface']}: {'the ' if row['layer'].startswith('ground') else 'layer '}{row['layer']} has "
                    + ", ".join(f"{row[k]} shape(s) {says}" for k, says in TORN if row.get(k)), row) for row in part.get("torn") or []]


def served(part: dict) -> list[dict]:
    """What was read in place of a source is said, and the credits name what was read and not what was asked for."""
    rows, on, out = part.get("credits") or [], part["surface"], []
    told = {(d["part"], d.get("layer")) for d in part.get("decisions") or [] if d["status"] == "fallback"}
    for r in part.get("read") or []:
        if r["asked"] not in r["served"] and (r["part"], r["layer"]) not in told:
            out.append(finding("MAP-INV-903", f"{on}: '{r['layer']}' asks for {r['asked']} and is drawn from {', '.join(r['served'])}, and the build does not say so", r))
    credited = {str(r["id"]) for r in rows}
    wanted = {h for r in part.get("read") or [] for s in r["served"] for h in decisions.source(s).get("holders") or []}
    for d in part.get("decisions") or []:
        if d["status"] != "fallback":
            continue
        gives, asks = d["served"].get("holders") or [], d["asked"].get("holders") or []
        name = d["served"].get("title") or d["served"]["source"]
        if gives and not credited & set(gives):
            out.append(finding("MAP-INV-903", f"{on}: the {d['part']} is drawn from {name}, which is not credited", d))
        wrong = [r["holder"] for r in rows if r["id"] in set(asks) - set(gives) - wanted and d.get("layer") in [str(x).split(":")[-1] for x in r.get("layers") or []]]
        if wrong:
            out.append(finding("MAP-INV-903", f"{on}: {', '.join(wrong)} is credited for the {d['part']}, which is drawn from {name}", d))
    return out


def page(part: dict) -> list[dict]:
    """A page as opened: its `seen` is [{size, state}] with the state's layers, key, corner and note."""
    out: list[dict] = []
    for s in part["seen"]:
        st, on = s.get("state") or {}, f"page, {s.get('size')}"
        if not st:
            continue
        shown = set(st.get("layers") or [])
        out += credits({**part, "printed": st.get("note") or []}, on)
        out += [finding("MAP-INV-105", f"{on}: the {k['where']} shows layer '{k['layer']}', which is not on the map", {"layer": k["layer"]})
                for k in st.get("key") or [] if k["layer"] not in shown and not k.get("off")]
        corner = st.get("corner") or []
        for c in corner:
            if c.get("layers") and not shown & set(c["layers"]) and not c.get("bases") and not c.get("always"):
                out.append(finding("MAP-INV-302", f"{on}: the corner credits {c['holder']}, and none of its layers is on the map", {"holder": c["holder"]}))
        names = [c["holder"] for c in corner]
        out += [finding("MAP-INV-301", f"{on}: the corner credits {n} {names.count(n)} times", {"holder": n, "times": names.count(n)})
                for n in dict.fromkeys(names) if names.count(n) > 1]
        covered = {h for c in corner for h in c.get("covers") or []}
        for r in part.get("credits") or []:
            due = r.get("required") and (r.get("wording") or r.get("licence")) and (not r.get("layers") or shown & set(r["layers"]))
            if due and st.get("corner") is not None and r["holder"] not in names and r["holder"] not in covered and not st.get("offered"):
                out.append(finding("MAP-INV-301", f"{on}: {r['holder']} is not in the corner, and its licence asks for the credit", {"holder": r["holder"]}))
    return out


def _beside(res: dict) -> list[dict]:
    """The other surfaces of the same map, as its last builds left them: those made from the MapSpec as it is now."""
    from display import record
    doc = record.of_job(res.get("spec")) or {}
    now, mine = set((doc.get("sha256") or {}).values()), res.get("display") or {}
    return [p for s, p in (doc.get("surfaces") or {}).items() if s not in mine and p.get("sha256") in now]


def of_build(res: dict) -> list[dict]:
    import invariants_frame
    import invariants_key
    import invariants_names
    import invariants_text
    out: list[dict] = []
    parts = list((res.get("display") or {}).values())
    for part in parts:
        out += served(part) + (page(part) if part.get("seen") else credits(part) + hidden(part) + shapes(part))
        out += invariants_frame.of_part(part) + invariants_key.of_part(part) + invariants_names.of_part(part) + invariants_text.of_part(part)
    out += invariants_frame.between(parts) + invariants_key.between(parts, _beside(res))
    told, kept = set(), []
    for f in out:                                         # the same fault at three sizes of a page, or on twenty pages of an atlas, is one finding
        k = (f["id"], f["message"].split(": ", 1)[-1])
        if k not in told:
            told.add(k)
            kept.append(f)
    return kept
