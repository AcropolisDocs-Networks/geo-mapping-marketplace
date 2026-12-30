#!/usr/bin/env python3
"""lint_run: the lint families of a planned and drawn map, run the same way by every builder (5.24.0; docs/spec-one-contract-2026-12-09.md,
W1 and W5).

The print map's builder ran fifteen lint families in one expression of its own; a sheet ran seven of them, an export one, each video tool
a different few (audit L-01, L-04, L-05). This module is that expression, for all of them:

    plan_checks(plan, rendered, checks=, draft=, recs=, out_dir=)   the families of one planned and drawn map -> (findings, story measures)
    text_checks(texts, brand, checks=)                              title, subtitle, captions, beats and chapters of any deliverable
    chapter_texts(spec)                                             a page's story chapters as `texts` for text_checks
    page_checks(page, checks=)                                      a written page opened in a browser (web_layout_check), or skipped and said
    map_file_checks(path, plan, checks=, size_mm=, dpi=)            deliver.file_checks for a file of one map (a PDF of two pages is a BLOCK)
    settle_legend_off(findings, spec)                               MAP-CART-005 when the intent or an ask took the legend off
    left_to_full_build(checks)                                      what a draft left to the full build, read from the ledger
    guard_findings, voice_findings, text_findings, style_findings, reference_findings        the families' own functions

Each family runs through the ledger (deliver.Checks): the record says it ran, was left to the full build by a draft, or could not run
(MAP-RUN-005). The file checks of what was written (PDF, PNG, MP4, PPTX, a page) are deliver's `file_checks`, called by the builder after
it wrote the files.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import a11y_lint  # noqa: E402
import brand_lint  # noqa: E402
import cartographic_lint  # noqa: E402
import map_plan as mp  # noqa: E402
import map_render as mr  # noqa: E402
import output_lint  # noqa: E402
import provenance  # noqa: E402
import ref_lint  # noqa: E402
import service_lint  # noqa: E402
import story_lint  # noqa: E402
import telecom_lint  # noqa: E402
import text_lint  # noqa: E402
import ref_library as rl  # noqa: E402
import library_lint as ll  # noqa: E402

import deliver  # noqa: E402


def guard_findings(svg: str, plan: mp.Plan) -> list[dict]:
    st = getattr(plan, "style", None)                  # 1.4.0: the brand lints check against the resolved style pack
    return (brand_lint.check_palette(svg, plan.brand, st, brand_lint.publisher_colors(plan)) + brand_lint.check_fonts(svg, st.families() if st is not None else None)
            + brand_lint.check_stamps(svg, plan.brand, plan.manifest)
            + brand_lint.check_hidden_accreditation(svg, plan.brand, plan.manifest))


def pdf_fonts(plan) -> list[str] | None:
    import map_style
    return map_style.pdf_font_names(getattr(plan, "style", None))


def last_build_pack(out_dir, plan: mp.Plan) -> str | None:
    """The style pack of the newest earlier build of this map in the output folder (its provenance sidecar), or None."""
    prefix = plan.pack["tokens"].get("output_prefix") or ""
    best = None
    for p in Path(out_dir).glob(f"{prefix}{plan.spec['id']}_*.provenance.json") if Path(out_dir).is_dir() else []:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if doc.get("map_id") != plan.spec["id"]:
            continue
        if best is None or p.stat().st_mtime > best[0]:
            best = (p.stat().st_mtime, (doc.get("style") or {}).get("pack") or "default")
    return best[1] if best else None


def style_findings(plan: mp.Plan, out_dir) -> list[dict]:
    """MAP-STYLE-002 INFO: the pack changed since the last build of this map: the whole map was built again from its kept data (4.2)."""
    st = getattr(plan, "style", None)
    if st is None or out_dir is None:
        return []
    prev = last_build_pack(out_dir, plan)
    if prev is not None and prev != st.id:
        # 5.24.0 (audit L-17): a literal with no `detail`; built by the one helper, with the two packs as its detail
        return [deliver.finding("MAP-STYLE-002", "INFO", f"the pack changed from {prev} to {st.id}: the map is rebuilt from its data "
                                "(the data, analysis and notes are kept; the plan, colours, labels, legend, layout and every output are new, under a "
                                "new file name)", {"from": prev, "to": st.id})]
    return []


def reference_findings(plan: mp.Plan) -> list[dict]:
    import datetime as dt
    import os
    tags, types = ll.load_vocab(rl.shipped_lib())
    today = dt.date.fromisoformat(os.environ["GMAP_FIXED_DATE"]) if os.environ.get("GMAP_FIXED_DATE") else None
    return ref_lint.lint_plan(plan, rl.all_entries("all"), tags, types, today)


def voice_findings(plan: mp.Plan, rendered: mr.Rendered) -> list[dict]:
    text = " ".join([rendered.title, plan.spec["message"]] + [str(((plan.spec.get("elements") or {}).get("title") or {}).get("subtitle") or "")]
                    + [l.title for l in plan.layers])
    return brand_lint.check_voice(text, plan.brand)


def text_findings(plan: mp.Plan, rendered: mr.Rendered) -> list[dict]:
    """MAP-TEXT-001 to 012 (0.21.0, the map-text module): the title and subtitle against the elements that own the other facts.
    WARN or INFO only, never BLOCK (D3)."""
    els = plan.spec.get("elements") or {}
    el = els.get("title") or {}
    if el.get("on") is False:
        return []
    legends = [str((l.legend_block or {}).get("title") or "") for l in plan.layers if l.legend_block]
    dt_cfg = els.get("data_table") or {}
    fs = text_lint.lint(text_lint.title_text(plan.spec), el.get("subtitle"), tagline=el.get("tagline"), legend_titles=[x for x in legends if x],
                        table_title=dt_cfg.get("title") if dt_cfg.get("on") else None,
                        message=(plan.spec or {}).get("message"))
    fs += text_lint.numbers_inside_classes(el.get("subtitle"), class_edges(plan))
    # 4.2.0: text the person supplied is drawn as written and not marked. elements.title.supplied: true (the title and the
    # subtitle) or a list of the supplied ones ([subtitle]) says which; a brief's asks set it (5.0.0).
    sup = el.get("supplied")
    supplied = {"title", "subtitle"} if sup is True else {str(x) for x in sup} if isinstance(sup, (list, tuple)) else set()
    return [f for f in fs if (f.get("detail") or {}).get("element") not in supplied]


def class_edges(plan) -> list[dict]:
    """The class edges of every visible classed layer and raster ({layer, edges, unit}), for MAP-TEXT-016."""
    out = []
    for l in plan.layers:
        cls = getattr(l, "cls", None)
        edges = list(getattr(cls, "edges", None) or []) if cls is not None and getattr(cls, "kind", "") != "categorical" else []
        if not edges:
            r = (getattr(l, "spec", None) or {}).get("raster") or {}
            edges = [b for b in (r.get("classes") or []) if isinstance(b, (int, float))]
        if len(edges) >= 3 and (l.spec or {}).get("visible", True) is not False:
            unit = str(((l.spec or {}).get("legend") or {}).get("unit") or ((l.spec or {}).get("legend") or {}).get("title") or "")
            out.append({"layer": l.id, "edges": [float(e) for e in edges], "unit": "°" if "°" in unit or "degree" in unit.lower() else _unit_of(unit)})
    return out


def _unit_of(title: str) -> str:
    """The unit a key's title ends on ("Median download, Mbps", "Depth (m)"), or ""."""
    m = re.search(r"(?:,\s*|\(\s*)([A-Za-z%/]{1,8})\s*\)?$", str(title or "").strip())
    return m[1] if m else ""


LEGEND_OFF = "the legend is off but the map has classed or categorical layers"
DRAFT_OUTPUT_WHY = "a draft writes one small picture, so no finished file is read back (the drawing's own SVG checks ran)"


def legend_off_by(spec: dict) -> str | None:
    """Who took the legend off on purpose, in words, or None: the intent itself (its `sets`) or an ask (the MapSpec's `asks`). A legend
    switched off with neither is not on purpose: on the road it is put back, and off the road MAP-CART-005 stays a BLOCK."""
    try:
        import policy
        it = next((i for i in policy.deviations(spec or {})["items"] if i.get("id") == "legend-on"), None)
    except Exception:  # noqa: BLE001 - the rules could not read this MapSpec: nothing is known to be on purpose
        return None
    if it is None:
        return None
    if it.get("box") == "asked":
        words = str(it.get("words") or "").strip()
        return "it was asked for" + (f" (\"{words[:80]}\")" if words else "")
    if it.get("box") == "intent":
        return f"the intent {(spec or {}).get('intent')} sets it"
    return None


def settle_legend_off(findings: list[dict], spec: dict) -> list[dict]:
    """5.24.0 (spec one-contract W5; audits L-08, BLD-21): the `art` intent turns the legend off and lists MAP-CART-005 as not applicable, and
    was then blocked by MAP-CART-005 on a classed layer, because what does not apply never removes a BLOCK. That rule stays. The cause is
    taken away instead: when the intent itself or an ask took the legend off, the BLOCK is not raised; the finding is its INFO form, which
    says who took it off (and which an intent's `checks_off` then leaves out and counts)."""
    hit = [f for f in findings if f.get("id") == "MAP-CART-005" and f.get("severity") == "BLOCK" and str(f.get("message") or "").startswith(LEGEND_OFF)]
    if not hit:
        return findings
    why = legend_off_by(spec)
    if not why:
        return findings
    msg = (f"the legend is off because {why}; the map has classed or categorical layers, so its title, labels or caption must say what the "
           "colours mean")
    return [deliver.finding("MAP-CART-005", "INFO", msg, {"legend_off": why}) if any(f is h for h in hit) else f for f in findings]


def plan_checks(plan, rendered, *, checks, draft: bool = False, recs: list | None = None, out_dir=None) -> tuple[list[dict], dict]:
    """The lint families of one planned and drawn map, through the ledger. -> (findings, the message check's measures).
    `recs` are the provenance records (provenance.records(plan) when not given). A draft leaves the reference library's checks and the
    read-back of the finished files to the full build, and says so in the ledger."""
    if recs is None:
        recs = provenance.records(plan)
    checks.ran("plan", len(plan.findings))
    checks.ran("render", len(rendered.findings))
    findings = list(plan.findings) + settle_legend_off(list(rendered.findings), getattr(plan, "spec", None) or {})
    findings += checks.run("brand", lambda: guard_findings(rendered.svg, plan))
    findings += checks.run("voice", lambda: voice_findings(plan, rendered))
    findings += checks.run("provenance", lambda: provenance.validate(plan, recs))
    if draft:
        checks.skipped("reference", "a draft leaves the reference library's checks to the full build")
    else:
        findings += checks.run("reference", lambda: reference_findings(plan))
    findings += checks.run("service", lambda: service_lint.lint_plan(plan))
    findings += checks.run("telecom", lambda: telecom_lint.lint_plan(plan))
    findings += checks.run("cartographic", lambda: cartographic_lint.lint_plan(plan, rendered.report, rendered.svg))
    findings += checks.run("a11y", lambda: a11y_lint.lint(plan, rendered))
    if draft:
        # 5.24.0 (audit L-12): a draft's ledger said `output: ran` while every finished file's read-back (names, PDF, PNG, the export
        # variants) was left to the full build. The drawing's own SVG checks still run in a draft (crowded points, a heavy file); the
        # family is `skipped`, with that reason, unless those checks crashed.
        try:
            findings += output_lint.check_svg(rendered.svg) + output_lint.check_layer_load(rendered.svg)
        except Exception as ex:  # noqa: BLE001 - said in the ledger and as MAP-RUN-005
            checks.crashed("output", ex)
        else:
            checks.skipped("output", DRAFT_OUTPUT_WHY)
    else:
        findings += checks.run("output", lambda: output_lint.check_svg(rendered.svg) + output_lint.check_layer_load(rendered.svg))
    findings += checks.run("text", lambda: text_findings(plan, rendered))
    findings += checks.run("style", lambda: style_findings(plan, out_dir))
    # 1.22.0: the message check, on every build: does the drawing carry the message by itself? Measures and findings, never a BLOCK.
    story_fs, story_measures = checks.run("story", lambda: story_lint.lint(plan, rendered.report), count=lambda r: len(r[0]),
                                          default=([], {"error": "the message check could not run"}))
    return findings + list(story_fs), story_measures


# ---------------------------------------------------------------------------------------------------------------- words outside a title block
HEADING_RULES = ("MAP-TEXT-001", "MAP-TEXT-003", "MAP-TEXT-013")     # a part's heading: its length, a filler start, an end that leads into more


def _labelled(items, word: str) -> list[tuple[str, str]]:
    """[(element, text)] from strings, (element, text) pairs or {element, text} mappings; a bare string is `<word> n`."""
    out = []
    for i, it in enumerate(items or [], 1):
        if isinstance(it, dict):
            el, txt = it.get("element") or f"{word} {i}", it.get("text")
        elif isinstance(it, (list, tuple)) and len(it) == 2:
            el, txt = it
        else:
            el, txt = f"{word} {i}", it
        if txt is not None and str(txt).strip():
            out.append((str(el), str(txt)))
    return out


def text_checks(texts: dict, brand, *, checks, client: bool = False) -> list[dict]:
    """The text and voice rules for words that are not a MapSpec's title block: a sheet's title and captions, story beats, video captions,
    slide notes, a page's chapters (audit L-14). `texts`:

        title, subtitle, tagline, legend_titles, source   a title block of its own (a sheet's, a story's, a deck's): every MAP-TEXT rule
        headings: [..]     headings of parts (a chapter, a beat, a panel): length, a filler start, an end that leads into more
        captions: [..]     running words (a caption, a chapter's text, a note)
        where: ".."        what the words belong to ("the sheet", "chapter 2"); said at the start of each message

    Headings and captions are strings, (element, text) pairs or {element, text} mappings. Every word goes through the brand's voice
    (MAP-BRAND-005). Every finding says which element it is about: `detail.element` ("title", "caption 2", "chapter 2 title"), and for
    anything but a plain title block the message starts with it. -> findings."""
    where = str(texts.get("where") or "").strip()
    block = [(k, str(texts.get(k))) for k in ("title", "subtitle", "tagline") if texts.get(k) and str(texts.get(k)).strip()]
    heads = _labelled(texts.get("headings"), "heading")
    caps = _labelled(texts.get("captions"), "caption")

    def named(el: str) -> str:
        return f"{where} {el}" if where else el

    def run_text():
        fs = []
        if texts.get("title") or texts.get("subtitle"):
            for f in text_lint.lint(texts.get("title"), texts.get("subtitle"), tagline=texts.get("tagline"),
                                    legend_titles=[x for x in texts.get("legend_titles") or [] if x]):
                d = dict(f.get("detail") or {})
                d["element"] = named(str(d.get("element") or "map text"))
                fs.append({**f, "message": f"{where}: {f['message']}" if where else f["message"], "detail": d})
        for el, txt in heads:
            for f in text_lint.lint(txt):
                if f["id"] in HEADING_RULES:
                    fs.append({**f, "message": f"{named(el)}: " + str(f["message"]).replace("the title", "it", 1),
                               "detail": {**(f.get("detail") or {}), "element": named(el)}})
        return fs

    def run_voice():
        fs, seen = [], set()
        for el, txt in block + heads + caps:
            for f in brand_lint.check_voice(txt, brand):
                plain = not where and el in ("title", "subtitle", "tagline")
                key = (f["message"], txt)
                if key in seen:
                    continue
                seen.add(key)
                fs.append({**f, "message": f["message"] if plain else f"{named(el)}: {f['message']}",
                           "detail": {"element": named(el), "text": f.get("detail")}})
        return fs

    out: list[dict] = []
    if texts.get("title") or texts.get("subtitle") or heads:
        out += checks.run("text", run_text)
    if block or heads or caps:
        out += checks.run("voice", run_voice)
    return out


def chapter_texts(spec: dict) -> list[dict]:
    """A page's story chapters (`webmap.story.chapters`) as `texts` for text_checks, one per chapter: its title as a heading, its text as
    a caption. [] when the page has none."""
    story = ((spec or {}).get("webmap") or {}).get("story") if isinstance((spec or {}).get("webmap"), dict) else None
    chs = (story or {}).get("chapters") if isinstance(story, dict) else None
    out = []
    for i, ch in enumerate(chs or [], 1):
        if not isinstance(ch, dict):
            continue
        t = {"where": f"chapter {i}", "headings": [("title", ch["title"])] if ch.get("title") else [],
             "captions": [("text", ch["text"])] if ch.get("text") else []}
        if t["headings"] or t["captions"]:
            out.append(t)
    return out


# ---------------------------------------------------------------------------------------------------------------- written files
def page_checks(page, *, checks, layout: bool = True, report: dict | None = None) -> list[dict]:
    """5.24.0 (spec one-contract W5; audits L-03, RM-11, BLD-13): the written page opened in a headless browser at three sizes
    (web_layout_check: MAP-WEB-034, a BLOCK when something covers the credits or a provider's logo; 035, 039, 040 and the measured halves
    of 033 and 038). It ran only in the webmap-build pipeline, never for a page built on the road. One browser start, no screenshots.
    Through the ledger as `web_layout`: ran, or `skipped` with the reason when no browser can open the page (Playwright or its Chromium
    is not installed) or the caller opens the page itself (`layout=False`), or `crashed` with MAP-RUN-005. `report`, when given, is
    filled with what was measured ({sizes, states, findings, seen: the page's own state at each size}) or why not ({skipped}). -> findings."""
    rep = report if report is not None else {}
    if not layout:
        why = "left to the caller, which opens the page in a browser itself"
        checks.skipped("web_layout", why)
        rep["skipped"] = why
        return []
    try:
        import web_layout_check
        r = web_layout_check.check(Path(str(page)), None, screenshots=False)
    except Exception as ex:  # noqa: BLE001 - said in the ledger and as MAP-RUN-005, never a failed build
        checks.crashed("web_layout", ex)
        rep["skipped"] = f"the layout check could not run ({type(ex).__name__})"
        return []
    if r.get("skipped"):
        why = f"no browser opened the page: {str(r['skipped']).splitlines()[0][:150]}"
        checks.skipped("web_layout", why)
        rep["skipped"] = why
        return []
    sizes = [s for s in (r.get("report") or {}).get("sizes") or [] if isinstance(s, dict)]
    rep.update(sizes=[s.get("size") for s in sizes], states=sum(len(s.get("states") or []) for s in sizes), findings=len(r["findings"]),
               seen=(r.get("report") or {}).get("seen") or [], used={k: v for k, v in (("popups", (r.get("report") or {}).get("popups")), ("ground_drawn", (r.get("report") or {}).get("ground"))) if v})
    checks.ran("web_layout", len(r["findings"]))
    return list(r["findings"])


def map_file_checks(path, plan, *, checks, size_mm=None, dpi=None) -> list[dict]:
    """deliver.file_checks for a file of ONE map (its PDF or PNG, its methods page): the same guards, and a PDF of more than one page is a
    BLOCK (a map is one page), where the shared check only counts the pages of a file that may hold many."""
    out = []
    for f in deliver.file_checks(path, plan, checks=checks, size_mm=size_mm, dpi=dpi):
        d = f.get("detail")
        if f.get("id") == "MAP-OUT-002" and f.get("severity") == "INFO" and isinstance(d, dict) and "pages" in d:
            f = {**f, "severity": "BLOCK", "message": f"the PDF has {d['pages']} pages; a map is one page", "detail": d["pages"]}
        out.append(f)
    return out


def left_to_full_build(checks) -> list[str]:
    """What a draft left to the full build, read from the ledger (audit L-12): each skipped family with what it checks, in the registry's
    words. A draft's note names all of them; it used to name the reference checks alone."""
    fam = deliver.families()
    return [f"{name} ({(fam.get(name) or {}).get('says') or e.get('why')})" for name, e in checks.ledger().items() if e.get("state") == "skipped"]
