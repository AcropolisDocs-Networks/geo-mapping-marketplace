"""display.record: the display record of a job (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.1).

One file a job, `display.json` in the job's folder (schemas/display.schema.json): what each surface of the map shows, decided before it is
drawn. A builder hands over the part of the surface it drew; the record keeps the last one of each.

    of_print(plan, rendered, surface)    the part of a sheet, or of a video's or an atlas page's picture of one
    of_page(plan, defs, rows)            the part of a web page
    pictures(kind, parts)                the parts of a deliverable of several pictures (an atlas's pages, a carousel's beats), each kind of one once
    asks(spec, base, page)               what the MapSpec asks the surface to show, as data: the ground of the hash
    stamp(res, spec_path)                on a result record: `display_sha256`
    keep(res)                            the job's display.json, with the surfaces of a record that was written
    stale(doc)                           the hand-over's question: was this output built from the map as it was last built
    words(rec, part, surface)            the record in words (gmap.py show display)

`display_sha256` is taken from what the MapSpec asks of a kind of surface (its layers, their data, their credits), not from the picture, so
a tour rendered before a layer was changed names another hash than the map's own build does.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from display import DISPLAY_VERSION, decisions, visibility
from display import credits as ledger
from display import drawn as drawn_
from display import frame as framing
from display import named
from display import text

FILE = "display.json"
PAGE_KINDS = ("web", "cube", "story.page", "video.flythrough")          # what is drawn from the web page, with its hidden layers in it
YEAR_FIELD = re.compile(r"(?:^|_)(?:year|yr|jahr|annee|anio|ano)$", re.I)


# ------------------------------------------------------------------------------------------------------------- the parts
def _hidden(spec: dict) -> list[dict]:
    """The layers the MapSpec keeps but switches off, by every name a key could give them."""
    out = []
    for ly in spec.get("layers") or []:
        if isinstance(ly, dict) and ly.get("visible", True) is False:
            names = [(ly.get("legend") or {}).get("title"), (ly.get("legend") or {}).get("label"), ly.get("title"), ly.get("name")]
            out.append({"id": str(ly.get("id")), "names": list(dict.fromkeys(str(n) for n in names if n))})
    return out


def drawn_years(l) -> list[int] | None:
    """[first, last] year of the rows a layer draws, from its time field or a column of years; None when it has none."""
    gdf = getattr(l, "gdf", None)
    if gdf is None or not len(gdf):
        return None
    t = (getattr(l, "spec", None) or {}).get("time")
    asked = (t.get("field") if isinstance(t, dict) else t) or None
    for col in [asked] if asked in gdf.columns else [c for c in gdf.columns if YEAR_FIELD.search(str(c))][:1]:
        ys = [int(m.group()) for m in (re.match(r"[12]\d{3}(?!\d)", str(v)) for v in gdf[col].dropna().unique()) if m]
        if ys:
            return [min(ys), max(ys)]
    return None


def classes(plan, medium: str, drawn: dict) -> list[dict]:
    """The classes of each data layer as a surface draws them, each colour with its strength and as a reader sees it over the map's ground.
    `drawn` is {layer: the class numbers with a mark on it}."""
    import colorlib as cl
    from display import class_colours, key, symbols
    land, out = plan.tokens.get("land") or plan.tokens.get("background"), []
    for l in plan.layers:
        lid = str(l.id)
        if lid not in drawn or l.kind not in symbols.DRAWN:
            continue
        marks = symbols.marks(plan, l, medium)
        order = [c for c in symbols.class_indices(l) if c in marks and c != -1]
        row: dict = {"layer": lid, "mark": l.kind, "kind": getattr(l.cls, "kind", None) or "classes" if symbols.classed(l) else "one symbol", "drawn": sorted(drawn[lid], key=str)}
        row["ink"] = list(getattr(l, "flat_at", ()))
        if symbols.classed(l):
            c = (l.spec or {}).get("classification") or {}
            strength = [round(marks[i].strength * (marks[i].stroke_opacity if l.kind == "line" else marks[i].opacity), 3) for i in order]
            colors = [str(marks[i].color) for i in order]
            row.update(field=l.value_field or c.get("field"), labels=[str(x) for x in l.cls.labels], colors=colors, strength=strength,
                       seen=[cl.mix(land, x, s) if s < 1 and x.startswith("#") else x for x, s in zip(colors, strength, strict=True)],
                       edges=[float(e) for e in getattr(l.cls, "edges", None) or []], ramp=str(getattr(l, "palette_kind", "") or ""), ground=sorted(class_colours.backgrounds(l)),
                       shared=bool(getattr(l.cls, "fixed", False) or c.get("keep_absent")), wet=bool(l.kind == "polygon" and class_colours.wet(plan, l)))
        elif l.role == "proportional":
            row["kind"] = "sized"
        if key.left_out(l) or key.legend_of(l).get("single"):
            row["keyed"] = "the MapSpec asks for no rows"
        elif l.role == "context":
            row["keyed"] = "part of the ground"
        elif str((l.symbol or {}).get("shape") or "") == "none":
            row["keyed"] = "drawn as its names alone"
        elif getattr(l, "direct_texts", None) or getattr(l, "direct_block", None) is not None:
            row["keyed"] = "named on the map"
        out.append({k: v for k, v in row.items() if v not in (None, [], "", False)})
    return out


def _part(surface: str, plan, layers: list[str], rows: list, printed: list[str], key: list[str], **more) -> dict:
    years = {str(l.id): y for l in plan.layers if str(l.id) in layers and (y := drawn_years(l))}
    t = plan.tokens
    out = {"surface": surface, "layers": layers, "hidden": _hidden(plan.spec or {}), "credits": ledger.public(rows), "notices": ledger.notices(plan),
           "printed": printed, "key": key, "years": years, "ground": {k: t[k] for k in ("land", "water") if t.get(k)},
           "decisions": decisions.of_plan(plan), "read": decisions.pairs(plan), **more}
    return {k: v for k, v in out.items() if v or k in ("surface", "layers", "credits")}


def torn(plan) -> list[dict]:
    """The layers and the ground of a sheet whose shapes cannot be drawn as they are: [{layer, nan, invalid, long}] (geom.faults)."""
    import geom as gk
    if getattr(plan, "extent", None) is None:
        return []
    wide = float(plan.extent[2]) - float(plan.extent[0])
    rows = [*((str(l.id), l.gdf) for l in plan.layers), *((f"ground: {b.get('kind')}", b.get("gdf")) for b in plan.basemap or [])]
    return [{"layer": name, **f} for name, gdf in rows if gdf is not None and len(gdf) and (f := gk.faults(gdf, wide))]


def of_print(plan, rendered, surface: str = "print.sheet", printed: list | None = None, key: list | None = None) -> dict:
    """`printed` and `key` where the source note and the key are not in the drawing (a slide's text boxes)."""
    rep, got = rendered.report or {}, drawn_.read(rendered.svg)
    note = printed if printed is not None else (rep.get("footer") or {}).get("text") or got["words"].get("gm-footer") or []
    part = _part(surface, plan, [r["id"] for r in visibility.layers(plan) if r["print"]], ledger.ledger(plan), [str(x) for x in note],
                 key if key is not None else got["words"].get("gm-legend") or [], entries=rep.get("key") or [], classes=classes(plan, "sheet", rep.get("drawn_classes") or {}),
                 swatches=drawn_.compare(got), frame=framing.of_print(plan, rep), names=named.of_sheet(plan, rep, got.get("names") or []), placed=named.elements(plan, rep),
                 title={"asked": list(text.titles(plan.spec or {})), "drawn": got["words"].get("gm-title") or []} if got["words"].get("gm-title") else {},
                 numbers=text.of_plan(plan))
    bad = torn(plan)
    return {**part, "torn": bad} if bad else part


def of_sheet(plans: list, svg: str, rendered: list) -> dict:
    """Several maps on one sheet under one source note and one key."""
    got = drawn_.read(svg)
    parts = [_part("sheet", p, [r["id"] for r in visibility.layers(p) if r["print"]], [], [], [], entries=(r.report or {}).get("key") or [],
                   classes=classes(p, "sheet", (r.report or {}).get("drawn_classes") or {})) for p, r in zip(plans, rendered, strict=True)]
    out = {k: list(dict.fromkeys(x for p in parts for x in p.get(k) or [])) for k in ("layers", "notices")}
    out.update({k: v for k in ("decisions", "read") if (v := [x for i, p in enumerate(parts) for x in p.get(k) or [] if not any(x in (q.get(k) or []) for q in parts[:i])])})
    hidden = {h["id"]: h for p in parts for h in p.get("hidden") or [] if h["id"] not in out["layers"]}
    entries, looks = [], {}
    for p in parts:
        entries += [e for e in p.get("entries") or [] if e not in entries]
        for c in p.get("classes") or []:                 # a layer on several panels is one row, with the classes any of them draws
            same = looks.setdefault(json.dumps({**c, "drawn": None}, sort_keys=True), c)
            same["drawn"] = sorted({*(same.get("drawn") or []), *(c.get("drawn") or [])}, key=str)
    return {"surface": "sheet", **out, "hidden": list(hidden.values()), "credits": ledger.public(ledger.fold(ledger.merge([c for p in plans for c in ledger.claims(p)]))),
            "printed": got["words"].get("gm-footer") or [], "key": got["words"].get("gm-legend") or [], "entries": entries, "classes": list(looks.values()),
            "ground": parts[0].get("ground") or {}, "swatches": drawn_.compare(got)}


def of_page(plan, defs: list[dict], rows: list, blocks: list, box=None, names: list | None = None) -> dict:
    """The page's part. What it prints is read where a reader reads it, in the opened page (lints/web_layout_check.py)."""
    from display import key as mapkey
    from display import symbols
    on = [str(d["id"]) for d in defs if d.get("visible", True) is not False]
    held = {str(l.id): ({int(x) for x in l.cls.assigned} if symbols.classed(l) else {None} if l.gdf is not None and len(l.gdf) else set())
            for l in plan.layers if str(l.id) in {str(d["id"]) for d in defs} and l.role not in ("context", "contour", "labels")}
    zooms = {str(d["id"]) for d in defs if d.get("zoomRange")}
    entries = [{**r, **({"zoom": "said" if b.get("zoomed") else "not said"} if r["layer"] in zooms else {})} for b in blocks for r in mapkey.rows([b])]
    return _part("web", plan, on, ledger.fold(rows), [], [], entries=entries, classes=classes(plan, "page", held),
                 frame=framing.of_page(plan, box) if box else {}, names=named.of_page(plan, names) if names else {},
                 title={"asked": list(text.titles(plan.spec or {}))}, numbers=text.of_plan(plan))


def pictures(kind: str, parts) -> dict:
    """{surface: part} of a deliverable made of pictures of maps: `kind` for one, `kind.1`, `kind.2` ... for several. Two pictures that show the
    same layers, key and credits (the frames of a time-lapse) are one."""
    out: list[dict] = []

    def look(p: dict) -> dict:                             # a stop of a tour is the same map in another window; the pages of a time atlas share one
        fr = p.get("frame") or {}
        return {**p, "years": None, "surface": None, "frame": fr.get("drawn") if fr.get("shared") else None, "names": None, "placed": None, "title": None, "numbers": None}
    for p in (p for p in parts if p):
        same = next((i for i, q in enumerate(out) if look(q) == look(p)), None)
        if same is None:
            out.append(p)
        elif p.get("names") or p.get("placed"):
            out[same] = {**out[same], **{k: named.merge(out[same].get(k), p.get(k)) for k in ("names", "placed") if p.get(k)}}
    names = [kind] if len(out) == 1 else [f"{kind}.{n}" for n in range(1, len(out) + 1)]
    return {s: {**p, "surface": s} for s, p in zip(names, out)}


def of_builds(kind: str, builds) -> dict:
    """The same from the results of the builds that drew the pictures."""
    return pictures(kind, [p for b in builds for p in ((b or {}).get("display") or {}).values()])


# ------------------------------------------------------------------------------------------------------------- the hash
def _source(src, base: Path) -> dict:
    """A layer's source as asked, a file by its content."""
    import deliver
    if not isinstance(src, dict):
        return {"ref": str(src)}
    out = {k: v for k, v in src.items() if k != "path"}
    if src.get("path"):
        p = Path(str(src["path"])).expanduser()
        out["file"] = deliver.sha16(p if p.is_absolute() else base / p) or p.name
    return out


def asks(spec: dict, base, page: bool) -> list[dict]:
    out = []
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict) or ly.get("draw", True) is False or (not page and ly.get("visible", True) is False):
            continue
        prov = ly.get("provenance") or {}
        row = {"id": ly.get("id"), "role": ly.get("role"), "source": _source(ly.get("source"), Path(str(base))), "filter": ly.get("filter"),
               "credit": {k: prov.get(k) for k in ("source", "license", "attribution", "vintage") if prov.get(k)}}
        if page:
            row.update(visible=ly.get("visible", True) is not False, zoom=ly.get("zoom_range"))
        out.append({k: v for k, v in row.items() if v not in (None, {})})
    return out


def sha(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def side_of(kind: str) -> str:
    return "page" if kind in PAGE_KINDS else "print"


# ------------------------------------------------------------------------------------------------------------- the file
def read(folder) -> dict | None:
    try:
        d = json.loads((Path(str(folder)) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("display_version") == DISPLAY_VERSION else None


def _now(spec_path) -> tuple[dict, dict] | tuple[None, None]:
    """(the MapSpec, its hash for a print picture and for a page); (None, None) for a file that is no MapSpec (a sheet's, a views file)."""
    import gmap_common as gc
    p = Path(str(spec_path)).expanduser()
    spec = gc.load_yaml(p) if p.is_file() else None
    if not isinstance(spec, dict) or not isinstance(spec.get("layers"), list):
        return None, None
    return spec, {"print": sha(asks(spec, p.parent, False)), "page": sha(asks(spec, p.parent, True))}


def stamp(res: dict, spec_path) -> None:
    """`display_sha256` on a result record. What was made from a built file (a pen drawing, a flight over a page) shows that file's map, so it
    takes the hash of the file's own record."""
    import deliver
    src = deliver.read_record(res["of"]) if res.get("of") else None
    if src is not None:
        if src.get("display_sha256"):
            res["display_sha256"] = src["display_sha256"]
        return
    now = _now(spec_path)[1]
    if now:
        res["display_sha256"] = now[side_of(str(res.get("kind")))]


def keep(res: dict) -> None:
    """The job's display.json with the surfaces of this record. A picture drawn on the way to another deliverable writes no record, and so
    does not stand for the job's map."""
    import job_link
    spec, now = _now(res["spec"]) if res.get("spec") and res.get("display") else (None, None)
    job = job_link.job_for_spec(res["spec"]) if now else None
    if job is None:
        return
    old = (read(job.parent) or {}).get("surfaces") or {}
    kind = str(res.get("kind"))
    old = {s: p for s, p in old.items() if s != kind and not re.fullmatch(re.escape(kind) + r"\.\d+", s)}
    new = {s: {**part, "sha256": now["page" if s == "web" else "print"]} for s, part in res["display"].items()}
    doc = {"display_version": DISPLAY_VERSION, "map": str(spec.get("id") or Path(res["spec"]).stem), "sha256": now, "surfaces": {**old, **new}}
    (job.parent / FILE).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def of_job(spec_path) -> dict | None:
    """The display record of the job that owns this MapSpec."""
    import job_link
    job = job_link.job_for_spec(spec_path) if spec_path else None
    return read(job.parent) if job is not None else None


def stale(doc: dict) -> bool:
    """Whether a result record shows other layers, data or credits than the job's map had at its last build."""
    mine = doc.get("display_sha256")
    rec = of_job(doc.get("spec")) if mine else None
    return bool(rec and mine != rec["sha256"][side_of(str(doc.get("kind")))])


# ------------------------------------------------------------------------------------------------------------- in words
PARTS = ("layers", "classes", "key", "credits", "decisions")


def words(rec: dict, part: str | None = None, surface: str | None = None) -> list[str]:
    now, out = rec.get("sha256") or {}, []
    for name, p in (rec.get("surfaces") or {}).items():
        if surface and not (name == surface or name.startswith(surface + ".")):
            continue
        old = p.get("sha256") not in (None, now.get("page" if name == "web" else "print"))
        out.append(f"{name}" + (" (built before the map's last change)" if old else ""))
        if part in (None, "layers"):
            out.append("  layers: " + (", ".join(p.get("layers") or []) or "none"))
            if p.get("hidden"):
                out.append("  switched off: " + ", ".join(h["id"] for h in p["hidden"]))
        if part in (None, "classes"):
            for c in p.get("classes") or []:
                rows = [f"{lab} {color}" + (f" at {k:.0%}" if k < 1 else "") for lab, color, k in zip(c.get("labels") or [], c.get("colors") or [], c.get("strength") or [], strict=False)]
                out.append(f"  classes of {c['layer']}: " + ("; ".join(rows) if rows else c["kind"]) + (f" ({c['ramp']})" if c.get("ramp") else ""))
        if part in (None, "key"):
            for e in p.get("entries") or []:
                look = [str(e[k]) for k in ("shape", "color", "dash", "pattern") if e.get(k)] + ([f"{float(e['size_mm']):g} mm"] if e.get("size_mm") else [])
                out.append(f"  key: {e.get('label') or e.get('title')}" + (f" ({e['title']})" if e.get("title") and e.get("label") else "") + (f", {', '.join(look)}" if look else ""))
        if part in (None, "credits"):
            for r in p.get("credits") or []:
                head = "; ".join(r.get("wording") or []) or r["holder"]
                of = ", ".join(r.get("layers") or []) or "the ground"
                out.append(f"  credit: {head}" + (" (required)" if r.get("required") else "") + f", for {of}")
            out += [f"  note: {n}" for n in p.get("notices") or []]
        if part in (None, "decisions"):
            out += [f"  {decisions.words(d)}" for d in p.get("decisions") or []]
    return out or [f"the record has no surface {surface}" if surface else "no surface has been drawn yet: gmap.py draft or build writes the record"]
