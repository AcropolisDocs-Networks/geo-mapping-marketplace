#!/usr/bin/env python3
"""made: what every builder that makes a deliverable FROM a map shares (5.24.0; docs/spec-one-contract-2026-12-09.md, W2, W4, W5).

The video tools, the slide adapter, the story builder, the exporter and the restyler each kept a different part of the print map's
contract, written by hand (audits L-05, BLD-14, RM-06, RM-19). This module is the part they share, on top of deliver.py and lint_run.py:

    job_rules(spec)                       the job's rules for a job's MapSpec when the environment says nothing (job_link.job_rules)
    rules_of(spec_path)                   the standing rules on the person's MapSpec: its deviations and what a job's build puts back
    rules_first(edit, tool)               an edit for build_map.build / map_plan.prepare: the rules first, then the tool's own settings
    carry(findings, ...)                  the map's own findings a deliverable keeps: BLOCK and WARN alike, for every tool
    take_ledger(checks, res)              the map build's ledger into the deliverable's
    inherit(checks, kind, source)         a deliverable made from a built file (a page, an SVG): its record's findings, ledger and rules
    file_checks(path, plan, checks=...)   what was written, read back (deliver.file_checks when it is there, the output lints when not)
    words(texts, brand, checks=...)       captions, beats, chapters and notes through the text and voice rules (lint_run.text_checks)
    beside(out_dir, stem, ...)            the terms register and the provenance record beside the deliverable
    finish(kind, ...)                     deliver.finish with every family the registry names accounted for
    say(report, res, digest=...)          the tool's own JSON, or with --digest the 25 lines that end `result file: <path>`

Reads no network. Changes no MapSpec: the rules act on the loaded copy, as in build_map.
"""
from __future__ import annotations

import contextlib
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import deliver  # noqa: E402
import gmap_common as gc  # noqa: E402

KEPT = ("BLOCK", "WARN")            # what a deliverable keeps of the findings of the map it was made from, the same for every tool
# the terms register's word for each made kind (schemas/terms.schema.json `deliverable` has map, web map, atlas, sheet, export, data package and
# video): a slide and a carousel picture are the map exported for another medium, a story page a web map, a panel sheet a sheet
TERMS_AS = {"slides": "export", "story.carousel": "export", "story.page": "web map", "story.panels": "sheet", "export.picture": "export",
            "export.data": "data package"}
TOOL_WORDS = "{tool}: set by the tool for this deliverable, not by the person"


# ---------------------------------------------------------------------------------------------------------------- the rules
@contextlib.contextmanager
def job_rules(spec_path=None):
    """The job's rules for the length of a build when the MapSpec belongs to a job and the environment says nothing (audit RM-06: a dark
    video beside a light print map of the same job). -> the mode in force, or None."""
    import job_link
    with job_link.job_rules(spec_path) as mode:
        yield mode


def rules_of(spec_path) -> dict:
    """The standing rules on the person's MapSpec, as policy.on_build gives them to build_map: {intent, dev, applies, reverted} in the mode
    the environment says (enforce on the road). Taken from the file as the person wrote it, before any tool's own edit, so the record of a
    video or a slide says the map's deviations and what was put back (audit PS-23: videos recorded `reverted: []`). The file is not changed."""
    pol: dict = {"dev": None, "reverted": [], "intent": []}
    try:
        import policy
        spec = copy.deepcopy(gc.load_mapspec(Path(str(spec_path))))
        policy.on_build(spec, pol)
    except Exception as ex:  # noqa: BLE001 - the rules never stop a build they cannot read; the ledger says they could not run
        pol["error"] = type(ex).__name__
    return pol


def unexplained(spec: dict) -> dict | None:
    """{key: value} of the loaded MapSpec's unexplained deviations (None when the rules cannot read it)."""
    try:
        import policy
        return {i["key"]: i["value"] for i in policy.deviations(spec)["items"] if i["box"] == "unexplained"}
    except Exception:  # noqa: BLE001 - a MapSpec the rules cannot read
        return None


def explain(spec: dict, before: dict | None, tool: str = "the builder") -> list[str]:
    """After a tool's own edits of a loaded MapSpec: every default-class key the tool changed since `before` (unexplained(spec) taken
    after the rules and before the edits) is explained in the loaded copy, so a later pass of the rules leaves it. -> the keys explained."""
    if before is None:
        return []
    now = unexplained(spec)
    if now is None:
        return []
    mine = [k for k, v in now.items() if k not in before or before[k] != v]
    if not mine:
        return []
    words = TOOL_WORDS.format(tool=tool)
    asks = spec.get("asks")
    if isinstance(asks, dict):
        for k in mine:
            asks.setdefault(k, words)
    else:
        spec["asks"] = (list(asks) if isinstance(asks, list) else []) + [{"set": mine, "words": words}]
    return mine


def rules_first(edit=None, tool: str = "the builder", into: dict | None = None):
    """An edit (map_plan.prepare's `spec_edit`) that applies the standing rules to the loaded MapSpec first and the tool's own settings
    after them. The rules judge what the person wrote; what a tool sets for its own drawing (a bare frame for a video's stops, a map
    without its title for a slide, a fixed window) is not the person's deviation, so each such key is explained in the loaded copy and a
    later pass of the rules (build_map's own) leaves it as the tool set it. `into` receives the rules' own result ({dev, reverted, ...})."""
    def wrapped(spec: dict) -> None:
        import policy
        pol = policy.on_build(spec)
        if into is not None and into.get("dev") is None:
            into.update(pol)
        if edit is None:
            return
        before = unexplained(spec)
        edit(spec)
        explain(spec, before, tool)
    return wrapped


def apply_rules(spec: dict, edit=None, tool: str = "the builder", into: dict | None = None) -> dict:
    """rules_first on a MapSpec already loaded (a builder that writes its own working copy of the MapSpec). -> the same dict."""
    rules_first(edit, tool, into)(spec)
    return spec


# ---------------------------------------------------------------------------------------------------------------- findings and the ledger
def carry(findings, *, label: str | None = None, have: list | None = None, only_ids: set | None = None, **more) -> list[dict]:
    """What a deliverable keeps of the findings of a map it was made from: every BLOCK and WARN, the same for the time-lapse, the camera
    tour, the events video, the slides and the story outputs (audit L-05: one kept both, one only BLOCK, one none). `label` leads each
    message ("[frame 3 slide]"); `have` are findings already kept (one of the same id and words is not kept twice); `only_ids` keeps the
    ids a full render also raised (a render whose furniture the tool turned off raises findings about furniture the overlay draws)."""
    seen = {(f.get("id"), f.get("message")) for f in have or []}
    out = []
    for f in findings or []:
        if not isinstance(f, dict) or f.get("severity") not in KEPT:
            continue
        if only_ids is not None and f.get("id") not in only_ids:
            continue
        msg = f"{label} {f.get('message')}" if label else f.get("message")
        if (f.get("id"), msg) in seen:
            continue
        seen.add((f.get("id"), msg))
        out.append({**f, "message": msg, **more})
    return out


def take_ledger(checks: deliver.Checks, res: dict | None) -> None:
    """The ledger of a map build (build_map's result, or a record read from a file) into the deliverable's own, so its record says which
    of the map's lint families ran, were skipped or crashed."""
    led = (res or {}).get("checks")
    if isinstance(led, dict):
        checks.merge(led)


def account(checks: deliver.Checks, kind: str, why: str, draft: bool = False) -> None:
    """Every family the registry names for this kind has a line: one the builder has no line for is `skipped`, with the reason."""
    for fam in checks.against(kind, draft):
        checks.skipped(fam, why)


def spec_of(file) -> str | None:
    """The MapSpec a built file came from: its record's `spec`, else its provenance record's, when the file is still there."""
    p = Path(str(file))
    rp = deliver.record_path(p)
    doc = deliver.read_record(rp) if rp else None
    cands = [(doc or {}).get("spec")]
    side = sidecar_of(p)
    if side is not None:
        try:
            sref = (json.loads(side.read_text(encoding="utf-8")).get("spec") or {})
            cands.append(sref.get("abs_path"))
        except (OSError, ValueError):
            pass
    for c in cands:
        if c and Path(str(c)).is_file():
            return str(c)
    return None


def sidecar_of(file) -> Path | None:
    """The provenance record beside a built file: `<stem>.provenance.json` (variant endings taken off), else None."""
    p = Path(str(file))
    for name in (p.stem + ".provenance.json", deliver._stem_of(p.name) + ".provenance.json"):
        c = p.with_name(name)
        if c.is_file():
            return c
    return None


def inherit(checks: deliver.Checks, kind: str, source, what: str = "map") -> dict:
    """A deliverable made from a file that is already built (a flythrough of a page, a pen drawing or an export of an SVG) keeps that
    file's contract: its record's BLOCK and WARN findings, its ledger and its deviations. -> {record (path or None), findings, pol
    (deliver.finish's `pol`, None with no record), spec, blocked, doc}. With no record beside the source the families it would have
    carried are `skipped`, and the reason says so."""
    src = Path(str(source))
    rp = deliver.record_path(src)
    doc = deliver.read_record(rp) if rp else None
    out = {"record": str(rp) if rp else None, "findings": [], "pol": None, "spec": spec_of(src), "blocked": False, "doc": doc}
    if doc is None:
        account(checks, kind, f"{src.name} has no result record beside it, so the checks of the {what} it shows are not known here")
        return out
    take_ledger(checks, doc)
    out["findings"] = carry(doc.get("findings"), label=f"[the {what}]")
    out["blocked"] = bool(doc.get("blocked"))
    dev = doc.get("deviations")
    if isinstance(dev, dict):
        # the source's own deviations stand for the deliverable: it shows the source as built and nothing is planned again, so what the
        # source's build put back is what the deliverable draws, and its record says so (audit PS-23: videos recorded `reverted: []`)
        import re
        line = re.sub(r"; \d+ put back to the default$", "", str(dev.get("line") or ""))
        out["pol"] = {"dev": {**{k: v for k, v in dev.items() if k not in ("reverted", "intent_set", "unexplained_lines")}, "line": line},
                      "reverted": [r for r in dev.get("reverted") or [] if isinstance(r, dict) and r.get("line")], "intent": dev.get("intent_set") or []}
    return out


def _brand_of_svg(svg: str) -> str | None:
    import re
    m = re.search(r'data-map-brand="([^"]+)"', svg)
    return m.group(1) if m else None


def svg_guard(svg: str, brand: str | None = None, plan=None, records: list | None = None) -> list[dict]:
    """The brand guard on an SVG as build_map runs it on its own drawing: palette, fonts, stamps and the hidden accreditation. With a plan,
    the plan's own guard (its style pack and publisher colours); without one, the brand and the style pack the SVG itself names, and the
    publisher's class colours of the library rasters its provenance `records` name."""
    import brand_lint
    if plan is not None:
        import lint_run
        return lint_run.guard_findings(svg, plan)
    slug = brand or _brand_of_svg(svg)
    if not slug:
        return [deliver.finding("MAP-BRAND-010", "BLOCK", "the SVG carries no data-map-brand stamp, so its palette and stamps cannot be checked; "
                                                          "name the brand it was made with (--brand)")]
    style = style_of_svg(svg, slug)
    manifest = gc.build_manifest()
    return (brand_lint.check_palette(svg, slug, style, publisher_colors(records)) + brand_lint.check_fonts(svg, style.families() if style is not None else None)
            + brand_lint.check_stamps(svg, slug, manifest) + brand_lint.check_hidden_accreditation(svg, slug, manifest))


def style_of_svg(svg: str, brand: str | None = None):
    """The style pack an SVG names (data-map-style-pack), with the brand's face where the pack keeps it (as deliver.file_checks reads it);
    None for the default pack or one this computer does not have (the brand's own colours and Inter)."""
    import re
    m = re.search(r'data-map-style-pack="([^"]+)"', svg)
    if not m or m.group(1) == "default":
        return None
    try:
        import map_style
        st = map_style.load(m.group(1))
    except Exception:  # noqa: BLE001 - a pack that cannot be read
        return None
    slug = brand or _brand_of_svg(svg)
    if slug:
        try:
            import brandlib as brand_loader          # 5.24.0: the pack loader is brandlib (brand_loader never existed: the pack was dropped)
            face = map_style.brand_face(brand_loader.load_pack(slug))
            if face:
                st = map_style.with_brand_face(st, face)
        except Exception:  # noqa: BLE001 - the brand's face cannot be read: the pack's own
            pass
    return st


def pdf_fonts(style) -> list | None:
    """The faces a PDF of a map in this style pack may embed (None: Inter, the brand's)."""
    try:
        import map_style
        return map_style.pdf_font_names(style)
    except Exception:  # noqa: BLE001
        return None


def svg_plan(svg: str, brand: str | None = None, style=None):
    """What deliver.file_checks reads of a plan (brand, style pack, manifest, layers) for a file made from a built SVG with no plan at hand
    (an export, a pen drawing): the brand and the pack the SVG names, so a PDF in a pack's faces is not held to Inter alone."""
    import types
    return types.SimpleNamespace(brand=brand or _brand_of_svg(svg), style=style if style is not None else style_of_svg(svg, brand),
                                 manifest=gc.build_manifest(), layers=[])


def publisher_colors(records: list | None) -> set:
    """The class colours a publisher's own legend gives a library raster (brand_lint.publisher_colors reads them from the plan; an export
    has the provenance records only): the colours of each entry the records name, so a land-cover map exports without a false MAP-BRAND-001."""
    out: set = set()
    ids = {str(r.get("library_entry") or (r.get("entry") or {}).get("id") or "") for r in records or [] if isinstance(r, dict)}
    ids.discard("")
    if not ids:
        return out
    try:
        import brand_lint
        import ref_library as rl
        for e in rl.all_entries("all"):
            if str(e.get("id")) in ids:
                for v in ((e.get("style") or {}).get("classes") or {}).values():
                    if isinstance(v, dict) and str(v.get("color") or "").startswith("#"):
                        out.add(brand_lint._norm(str(v["color"])))
    except Exception:  # noqa: BLE001 - the library cannot be read: the brand's colours alone
        pass
    return out


def file_checks(path, plan=None, *, checks: deliver.Checks, size_mm=None, dpi=None, size_px=None, seconds=None, brand: str | None = None,
                fonts_allowed=None, guard: bool = True, records: list | None = None, own=None) -> list[dict]:
    """A written file read back, through the ledger (families `output` and, for an SVG, `brand`). deliver.file_checks does this for every
    builder once it is there (output and brand guards by file type); until then, and for what only this builder knows (the pixel size and
    the length it asked a video for, a GIF's frames and holds: `own`, a function that returns findings), the output lints are called
    here. Findings of the same id and words are said once."""
    import output_lint
    p = Path(str(path))
    suf = p.suffix.lower()
    out: list[dict] = []
    shared = getattr(deliver, "file_checks", None)
    if shared is not None:
        try:
            out += list(shared(p, plan, checks=checks, size_mm=size_mm, dpi=dpi) or [])
        except Exception as ex:  # noqa: BLE001 - the shared check could not run: said, and the builder's own check below still runs
            checks.crashed("output", ex)
    if own is not None:
        pass
    elif suf == ".mp4" and size_px is not None and seconds is not None:
        own = lambda: output_lint.check_mp4(str(p), tuple(size_px), float(seconds))          # noqa: E731
    elif shared is None:
        if suf == ".svg":
            def own():
                text = p.read_text(encoding="utf-8")
                return output_lint.check_svg(text, p.name)
        elif suf == ".pdf" and size_mm is not None:
            own = lambda: output_lint.check_pdf(str(p), tuple(size_mm), fonts_allowed=fonts_allowed)      # noqa: E731
        elif suf == ".png" and size_mm is not None and dpi is not None:
            own = lambda: output_lint.check_png(str(p), tuple(size_mm), float(dpi))          # noqa: E731
        elif suf == ".pptx":
            own = lambda: _deck_opens(p)                                                     # noqa: E731
        elif suf not in (".svg", ".pdf", ".png", ".mp4", ".gif", ".html", ".htm"):
            own = lambda: _written(p)                                                        # noqa: E731
    if own is not None:
        out += checks.run("output", own)
    if shared is None and suf == ".svg" and guard:
        out += checks.run("brand", lambda: svg_guard(p.read_text(encoding="utf-8"), brand, plan, records))
    seen, kept = set(), []
    for f in out:
        k = (f.get("id"), f.get("message"))
        if k not in seen:
            seen.add(k)
            kept.append(f)
    return kept


def _written(p: Path) -> list[dict]:
    """Until deliver.file_checks is merged (it reads every type back): a file of a type with no reader here is at least written
    and not empty (the data package's own words for a layer it could not write)."""
    try:
        ok = p.is_file() and p.stat().st_size > 0
    except OSError:
        ok = False
    return [] if ok else [deliver.finding("MAP-RUN-003", "BLOCK", f"{p.name} was not written (the file is missing or empty)", {"file": p.name})]


def _deck_opens(p: Path) -> list[dict]:
    """Until deliver.file_checks is merged: a deck opens as a zip with a slide in it (MAP-PPT-004, the adapter's own id for a deck it
    cannot read)."""
    import zipfile
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
    except (zipfile.BadZipFile, OSError) as ex:
        return [deliver.finding("MAP-PPT-004", "BLOCK", f"{p.name} is not a readable deck ({type(ex).__name__}); PowerPoint will not open it", {"file": p.name})]
    if "ppt/presentation.xml" not in names or not any(n.startswith("ppt/slides/slide") for n in names):
        return [deliver.finding("MAP-PPT-004", "BLOCK", f"{p.name} is not a whole deck (it holds no slide); build it again", {"file": p.name})]
    return []


def words(texts: dict, brand, *, checks: deliver.Checks) -> list[dict]:
    """Captions, beats, chapters, counters and slide notes through the text and voice rules (lint_run.text_checks; audit L-14: they saw a
    MapSpec's title block only). `texts` is {title, subtitle, tagline, captions: [...]}; nothing to check is said in the ledger."""
    import lint_run
    has = any(str(texts.get(k) or "").strip() for k in ("title", "subtitle", "tagline")) or any(str(c or "").strip() for c in texts.get("captions") or [])
    if not has:
        checks.skipped("voice", "this deliverable has no words of its own beyond the map's")
        return []
    return list(lint_run.text_checks(texts, brand, checks=checks))


# ---------------------------------------------------------------------------------------------------------------- terms and provenance
def beside(out_dir, stem: str, *, records: list | None = None, plan=None, meth: dict | None = None, shown: str = "", deliverable: str = "video",
           title: str | None = None, audience: str | None = None, checks: deliver.Checks, svg: str | None = None, source_sidecar=None,
           data_files: list | None = None, more: dict | None = None, embedded: set | None = None) -> dict:
    """The terms register and the provenance record beside a deliverable, the same for every tool (audits BLD-14, PAR-14: only the
    time-lapse wrote terms, the camera tour wrote neither). `records` are the provenance records of the maps it shows (each layer once);
    `shown` is the credit text the deliverable carries (a video's footer, a slide's source lines). With a `plan` the record is
    provenance.write_sidecar's own; without one (a file made from a built page or SVG) the source's record is copied with what was made
    from it. -> {terms: {files, summary} | None, provenance: path | None, findings, files}."""
    out_dir = Path(str(out_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    out: dict = {"terms": None, "provenance": None, "findings": [], "files": []}
    recs = _once(records or [])
    src_doc = None
    if source_sidecar is not None and Path(str(source_sidecar)).is_file():
        try:
            src_doc = json.loads(Path(str(source_sidecar)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            src_doc = None
        if not recs and isinstance(src_doc, dict):
            recs = _once(src_doc.get("records") or [])
            audience = audience or src_doc.get("audience")
    if recs:
        def run_terms():
            import terms_register as tr
            outputs = {"svg": svg} if svg is not None else ({"data": list(data_files)} if data_files is not None else {"video": shown or " "})
            tdoc, tfs, tfiles = tr.for_deliverable(out_dir, recs, deliverable=deliverable, stem=stem, outputs=outputs, title=title, audience=audience,
                                                   embedded=embedded)
            out["terms"] = {"files": [str(f) for f in tfiles], "summary": tdoc["summary"]}
            out["files"] += [str(f) for f in tfiles]
            return tfs
        out["findings"] += checks.run("terms", run_terms)
    else:
        checks.skipped("terms", "no provenance records reached this builder (the map it shows has no record beside it), so no terms register was written")
    side = out_dir / f"{stem}.provenance.json"
    try:
        if plan is not None:
            import provenance
            provenance.write_sidecar(side, plan, recs, meth)
        elif recs or src_doc:
            doc = {k: v for k, v in (src_doc or {}).items() if k in ("map_id", "reproducibility", "style", "audience", "spec", "methods")}
            doc.update(more or {})
            doc["records"] = recs
            doc["made_from"] = {"file": Path(str(source_sidecar)).name if source_sidecar else None, "deliverable": deliverable}
            side.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        else:
            side = None
    except Exception as ex:  # noqa: BLE001 - the record could not be written: said, the deliverable stands
        checks.crashed("provenance", ex)
        side = None
    if side is not None:
        out["provenance"] = str(side)
    return out


def _once(records: list) -> list:
    """Each layer's provenance record once (a video's frames and a tour's renders each carry the same layers)."""
    seen, out = set(), []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        k = (r.get("layer_id"), json.dumps(r.get("source"), sort_keys=True, default=str) if not isinstance(r.get("source"), str) else r.get("source"))
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def with_words(svg: str, lines: list, ink: str) -> str:
    """A picture's SVG with the words set beside it on its page (a slide's source lines are text boxes next to the map picture), so the terms
    register reads them as shown on the map, where a reader sees them."""
    import svg_draw as sd
    i = svg.rfind("</svg>")
    if i < 0 or not lines:
        return svg
    return svg[:i] + "".join(sd.text(0, 4.0 * (k + 1), str(ln), 6.0, ink) for k, ln in enumerate(lines)) + svg[i:]


def video_meta(brand: str | None, title: str) -> dict:
    """The hidden accreditation a video file carries in its metadata, never in a frame (title, comment, copyright, artist), the same for
    every video tool (audit BLD-14: the camera tour's comment was one fixed line with no accreditation)."""
    props = {}
    if brand:
        try:
            import map_brand
            props = map_brand.props_for(brand, gc.build_manifest(), "png")["tEXt"]
        except Exception:  # noqa: BLE001 - a brand that cannot be read: the title alone
            props = {}
    comment = "; ".join(f"{k}: {v}" for k, v in props.items() if k in ("Author", "Accreditation", "BrandPack", "Software"))
    return {"title": str(title), "comment": comment, "copyright": props.get("Author", ""), "artist": props.get("Author", "")}


# ---------------------------------------------------------------------------------------------------------------- the finish
def video_text_findings(kind: str, spec_path) -> list[dict]:
    """5.24.4 (run 11, item 33.14): a video's title and subtitle are its MapSpec's; words for a web page (a swipe, a click) are named."""
    if not str(kind).startswith("video."):
        return []
    import video_text
    got = video_text.findings()
    if not spec_path:
        return got
    try:
        import text_lint
        el = ((gc.load_mapspec(spec_path).get("elements") or {}).get("title") or {})
        return got + text_lint.page_words(el.get("text"), el.get("subtitle"))
    except Exception:  # noqa: BLE001 - an unreadable MapSpec has its own findings
        return got


def finish(kind: str, *, stem: str, out_dir, files, findings, checks: deliver.Checks, spec_path=None, pol: dict | None = None, draft: bool = False,
           extra: dict | None = None, why_skipped: str | None = None, strict: bool = False, link: bool = True, tool: str | None = None, drew=()) -> dict:
    """deliver.finish for a made deliverable: every family the registry names for the kind has a line (what this builder did not run is
    `skipped` with `why_skipped`), the record is written beside the files and the job is told (never of a draft, never twice). `drew` is the
    results of the builds whose pictures it shows, for the display record and the invariants."""
    if drew:
        from display import record
        extra = {**(extra or {}), "display": record.of_builds(kind, drew)}
    account(checks, kind, why_skipped or "not run by this builder for this deliverable", draft)
    findings = list(findings or []) + video_text_findings(kind, spec_path)
    res = deliver.finish(kind, stem=stem, out_dir=out_dir, files=[f for f in files or [] if f], findings=findings, checks=checks,
                         spec_path=str(spec_path) if spec_path else None, pol=pol, strict=strict, draft=draft, extra=extra, link=False)
    if link:
        res["_job_lines"] = deliver.link_job(res, tool)
    return res


def result_line(res: dict) -> str | None:
    rp = (res or {}).get("_result_path")
    return f"result file: {rp}" if rp else None


def into_report(rep: dict, res: dict) -> dict:
    """The tool's own report with the record's shared keys, so a caller that reads the report sees the contract: kind, blocked, the
    findings as recorded, the checks, the deviations, the job's lines and where the record is."""
    rep["kind"] = res.get("kind")
    rep["findings"] = res.get("findings") or []
    rep["blocked"] = bool(res.get("blocked"))
    rep["checks"] = res.get("checks") or {}
    if res.get("deviations") is not None:
        rep["deviations"] = res["deviations"]
    if res.get("not_applicable"):
        rep["not_applicable"] = res["not_applicable"]
    if res.get("_result_path"):
        rep["result_file"] = res["_result_path"]
    rep["job"] = res.get("_job_lines") or []
    return rep


def say(rep: dict, res: dict | None = None, *, digest: bool = False, drop: tuple = ()) -> None:
    """What a tool prints. With --digest: the deliverable in at most 25 lines, the same for every kind, the last one `result file: <path>`
    (what the road reads; deliver.digest_lines). Without: the tool's own report as JSON on stdout, whole and alone, so a caller that parses
    it still can; it carries `result_file`, and the `result file:` line goes to stderr, as build_map.py prints it."""
    res = res or {}
    if digest and res:
        print("\n".join(deliver.digest_lines(res)))
        return
    print(json.dumps({k: v for k, v in rep.items() if k not in drop and not str(k).startswith("_")}, indent=2, default=str))
    line = result_line(res) or (f"result file: {rep['result_file']}" if rep.get("result_file") else None)
    if line:
        print(line, file=sys.stderr)


def add_digest_flag(ap) -> None:
    ap.add_argument("--digest", action="store_true", help="5.24.0: print the deliverable in at most 25 lines, the last one `result file: <path>`, "
                                                          "in place of the whole report (which is in the result record beside the files)")
