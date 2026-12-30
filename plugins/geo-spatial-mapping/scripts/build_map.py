#!/usr/bin/env python3
"""build_map: MapSpec in, finished map files out (spec 7.1 map-create, 12 run order).

    build_map.py --spec map.yaml --out DIR [--formats svg,pdf,png,html] [--brand SLUG] [--template NAME] [--strict] [--draft] [--no-mute]

1.22.0: `--draft` writes one small picture (<stem>_draft.png, 96 dpi) and the mute picture in place of the full set, for the look-and-fix
loop; every build that makes a picture also writes <stem>_mute.png (the sheet without its words; `--no-mute` leaves it out) and carries the
message check's measures and findings in `story` (lints/story_lint.py, never blocking).

Steps: spec lint -> load and data/CRS lint -> classify and color -> render the SVG master -> guard (palette, Inter, stamps) ->
export the other formats. A BLOCK finding stops the build (exit 3) and, with --strict, leaves no files behind. The brand
resolves by the rules of spec 11.4a and is written back into the MapSpec the first time, so a later default change never restyles it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import budget  # noqa: E402
import georef  # noqa: E402
import gmap_common as gc  # noqa: E402
import map_export as mx  # noqa: E402
import map_plan as mp  # noqa: E402
import map_render as mr  # noqa: E402
import output_lint  # noqa: E402
import provenance  # noqa: E402
import webmap  # noqa: E402
import story_lint  # noqa: E402
import text_lint  # noqa: E402

import deliver  # noqa: E402

SEV = {"BLOCK": 0, "WARN": 1, "INFO": 2}
# 5.24.0 (spec one-contract W5; audit L-16): the checks of a printed sheet that a page does not have were listed here and again in
# webmap.PRINT_ONLY; there is one list, the page's own, and this name is it (kept for the callers that import it).
STATIC_ONLY = webmap.PRINT_ONLY


# 5.24.0 (spec one-contract W1, W5): the lint families and their helpers live in lint_run.py, where every builder shares them; the names
# stay importable from here.
import lint_run  # noqa: E402
from lint_run import (guard_findings, last_build_pack, pdf_fonts, plan_checks, reference_findings, style_findings,  # noqa: E402,F401
                      text_findings, voice_findings)


def map_text_summary(plan: mp.Plan, findings: list[dict]) -> dict:
    """The title and subtitle drawn, and the chat callout (§11.1): every MAP-TEXT WARN, and the INFO ones too on a client deliverable."""
    el = (plan.spec.get("elements") or {}).get("title") or {}
    client = __import__("ref_select").is_public(plan.spec.get("audience"))     # 5.24.0 (audit R-17): one test of who may open the map
    return {"title": text_lint.title_text(plan.spec) if el.get("on") is not False else None, "subtitle": el.get("subtitle"),
            "supplied": bool(el.get("text")), "callout": text_lint.summary_lines(findings, client=client)}


def outside_raster_window(report: dict, tol: float = 0.002) -> tuple | None:
    """1.21.0: the window to read again (the drawn frame plus a tenth all round) when the frame the fit chose reaches past the
    window the rasters were read for by more than `tol` of its size; None when it stays inside, or the map has no raster."""
    rw = report.get("raster_window")
    vis = (report.get("map_window") or {}).get("extent")
    if not rw or not vis:
        return None
    x0, y0, x1, y1 = (float(v) for v in vis)
    m = tol * max(x1 - x0, y1 - y0)
    if x0 >= rw[0] - m and y0 >= rw[1] - m and x1 <= rw[2] + m and y1 <= rw[3] + m:
        return None
    pad = 0.1 * max(x1 - x0, y1 - y0)
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def summary_line(res: dict) -> str:
    """2.4.0 (T-06): one line that says what was built and, loudly, what the spec asked for that is not on the map."""
    n = len(res.get("files") or [])
    head = f"build_map: {res.get('id')}: {'blocked' if res.get('blocked') else ('draft' if res.get('draft') else f'{n} file(s)')}"
    return head + "".join(f"; {d}" for d in res.get("degraded") or [])



def _ground_of_the_frame(plan) -> bool:
    """Read the detailed ground a job's map lacks for its last frame (MAP-GND-002 with files missing); True when it was read. Only for a job
    whose step fetched the ground for the first frame (GMAP_READ_GROUND); a build on its own stays offline, and a read that fails leaves the finding."""
    if os.environ.get("GMAP_READ_GROUND") != "1" or os.environ.get("GMAP_OFFLINE") == "1":
        return False
    if not any(x.get("id") == "MAP-GND-002" and (x.get("detail") or {}).get("missing") for x in plan.findings):
        return False
    import ground_detail as gd
    import map_plan as mp
    try:
        got = gd.prepare_window(mp.detail_window(plan), mp.scale_denominator(plan))
    except Exception:  # noqa: BLE001 - said by MAP-GND-002
        return False
    if isinstance(mp._SESSION, dict):
        mp._SESSION["ground"].clear()                      # what this build kept of the ground was read without it
    return bool(got.get("done", not got.get("missing")))


def _fetch_script_fonts(rendered) -> bool:
    """Fetch the pinned Noto faces a render fell back from (MAP-LOC-003 names the scripts); True when any was fetched. Offline, under
    pytest, or when the fetch fails, nothing changes and the WARN stays with its doctor command."""
    if os.environ.get("GMAP_OFFLINE") == "1" or os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    miss = set()
    for x in rendered.findings or []:
        if x.get("id") == "MAP-LOC-003":
            miss.update(s_ for s_ in ((x.get("detail") or x.get("data") or {}).get("scripts") or []) if s_ != "unknown")
    if not miss:
        return False
    import script_text as st
    keys = sorted({k for k in (st.key_for(s_) for s_ in miss) if k and st.font_path(k) is None})
    if not keys:
        return False
    try:
        got = st.fetch(keys)
    except Exception:  # noqa: BLE001 -- no network here: the WARN keeps its doctor command
        return False
    return any(r.get("ok") and not r.get("cached") for r in got)



# 5.25.14 (run 21, item 61): MAP-DATA-008 (the print renderer's guard) and MAP-OUT-011 (shapes SVG and PDF viewers open slowly) on a web
# page only build are about a drawing nobody is handed; a layer the MapLibre page tiles (PMTiles, levels of detail) is drawn by tile, so they
# are notes there. The page's own size is still checked (MAP-WEB-020).
TILED_GUARDS = ("MAP-DATA-008", "MAP-OUT-011")


def tiled_guards(findings: list, tiled: set) -> list:
    out = []
    for f in findings:
        lid = f.get("layer") or ((f.get("detail") or {}).get("layer") if isinstance(f.get("detail"), dict) else None)
        if f.get("id") in TILED_GUARDS and f.get("severity") == "WARN" and lid in tiled:
            f = {**f, "severity": "INFO", "message": f["message"] + " (the web page draws this layer by tile, so this is about the print drawing only)"}
        out.append(f)
    return out

def build(spec_path: str, out_dir: str, formats: list[str] | None = None, **kw) -> dict:
    """One map (see _build). 5.8.0: a build runs inside a frame session, so a second pass (the fit moved the frame, a name found no room, or
    the subject's attention was under the floor) reads its library layers and ground from the first pass instead of from disk. A caller's own
    session (an animation, an atlas, a story) is the one used."""
    # 5.24.0 (spec one-contract W1; audit BLD-10): the result record is written here, for every caller (a pipeline, a script, the CLI), not
    # by the CLI alone. A build inside a caller's own frame session (an atlas page, an animation's frame, a story's beat) is a part of
    # that caller's deliverable, which writes one record for the whole; `record=True` or `False` says otherwise.
    record = kw.pop("record", None)
    outer = getattr(mp, "_SESSION", None) is not None
    with mp.frame_session():
        res = _build(spec_path, out_dir, formats, **kw)
    if "result_version" not in res:                       # a sheet or a net that has not stamped its own record yet
        deliver.stamp(res, "sheet" if "panels" in res else "map", spec_path=spec_path)
    # a strict build that blocked leaves nothing in the folder when called as a library (as before 5.24.0); the CLI still writes its record
    if record if record is not None else (not outer and not (res.get("blocked") and kw.get("strict"))):
        rp = deliver.write_record(res, out_dir)
        if rp is not None:
            res["_result_path"] = str(rp)
    return res


def _build(spec_path: str, out_dir: str, formats: list[str] | None = None, *, brand: str | None = None, template: str | None = None,
           strict: bool = False, mode: str | None = None, keep: bool = False, export_options: dict | None = None, draft: bool = False,
           mute: bool = False, spec_edit=None, layout: bool = True) -> dict:
    """`export_options` (M16): transparent, bleed_mm, crop_marks, pdfa, inkscape, outline_text over the MapSpec's `export:` block
    (map_export.options_from); each variant is read back (MAP-OUT-014 to 018). 1.3.0 (R1-PANEL): a file with a top-level `sheet_version` is a
    SheetSpec, built by sheet.build (two to six panels with one shared frame). 5.24.0: a written page is opened in a headless browser
    (lint_run.page_checks, the `web_layout` family); `layout=False` is for a caller that opens the page itself (the webmap-build
    pipeline's layout stage), and the ledger says so."""
    gc.ledger_start_lazy("build_map.build")
    import sheet as sheet_mod
    if sheet_mod.is_sheet(spec_path):
        try:
            sh_ = sheet_mod.load(spec_path)
        except sheet_mod.SheetError as ex:
            raise mp.PlanError(f"{ex.fid}: {ex}", gc.EXIT_LINT) from None
        fmts = formats if formats is not None else ((sh_.get("export") or {}).get("formats") or ["svg", "pdf"])
        return sheet_mod.build(spec_path, out_dir, fmts, brand=brand, template=template, strict=strict, export_options=export_options, draft=draft)
    import polyhedral_map as phm
    if phm.is_polyhedral(spec_path):          # 5.23.0 (TODO: polyhedral projections): a net takes its own road (its own projection and sheet)
        return phm.build(spec_path, out_dir, formats, brand=brand, template=template, mode=mode, strict=strict, draft=draft, keep=keep,
                         export_options=export_options, spec_edit=spec_edit)      # 5.24.0 (spec one-contract W4, W5; audit L-02, BLD-08)
    formats = formats if formats is not None else (gc.load_mapspec(Path(spec_path)).get("export", {}).get("formats") or ["svg"])
    formats = ["html" if f == "webmap" else f for f in formats]
    web_fmts = [f for f in formats if f == "html"]
    static = [f for f in formats if f != "html"]
    import space_time as _stc                             # 5.23.0 (map-types spec T9, decision D6): a space-time cube is not printed
    _stc.refuse_print(spec_path, static)
    unknown = [f for f in static if f not in ("svg", "pdf", "png") + georef.GEO_FORMATS]
    if unknown:
        raise mp.PlanError(f"formats {', '.join(unknown)} are not map outputs (data packages come with the map-build pipeline); this build writes svg, pdf, png, geopdf, geotiff and html", gc.EXIT_USAGE)
    # 5.0.0: the standing rules act on the loaded MapSpec before it is planned (data/policy.yaml). A named intent's settings are written
    # where the MapSpec says nothing; the deviations table is taken; and on the road (policy mode enforce) every unexplained deviation is
    # put back to its default and said. The file is never changed.
    pol: dict = {"dev": None, "reverted": [], "intent": []}
    caller_edit = spec_edit

    def spec_edit(spec):                                  # noqa: F811 - wraps the caller's own edit
        if caller_edit:
            caller_edit(spec)
        try:
            import policy as _policy
            _policy.on_build(spec, pol)                   # 5.20.0 (run day 2, platform item 2): one call for a map, a page, a panel, an atlas page
        except Exception as ex:  # noqa: BLE001 - the rules never stop a build they cannot read
            pol["error"] = type(ex).__name__
    # 5.20.0 (run day 2, platform item 2): a web page takes the standing rules as the print map does (it was planned with none, so a page built
    # on the road enforced nothing and said "not checked")
    web = webmap.build_page(spec_path, brand=brand, template=template, spec_edit=spec_edit) if web_fmts else None
    if static or web is None:
        # 5.8.0: inside a frame session (an atlas animation, a story's frames) the subject's attention is measured on the first frame only;
        # when that frame needed the stronger boost, every later frame is planned with it from the start (no second pass, no measure)
        _sess = getattr(mp, "_SESSION", None)
        _att = (_sess or {}).get("attention") if isinstance(_sess, dict) else None
        if _att and _att.get("boost") and os.environ.get("GMAP_NO_ATTENTION") != "1":
            def _boosted(spec_, _prev=spec_edit):
                if _prev:
                    _prev(spec_)
                if not isinstance(spec_.get("style"), dict):
                    spec_["style"] = {}
                spec_["style"].setdefault("subject_boost", "strong")
            spec_edit = _boosted
        # 2.0.0: `spec_edit(spec)` adjusts the loaded MapSpec in memory before it is planned (a story beat: its frame, emphasis and line);
        # the file is never changed, and its folder still resolves the data paths
        plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, spec_edit=spec_edit)
        rendered = mr.render(plan)
        if _fetch_script_fonts(rendered):
            # 5.25.13 (run 20, issue 60-14): a key in Persian, Ge'ez and Chinese (OpenHistoricalMap realm names) was drawn in the renderer's
            # fallback faces and the PDF stopped on MAP-OUT-002 with a doctor command left for the person; the pinned Noto faces (SHA-256 and
            # OFL checked) are fetched here and the map drawn once more
            plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, spec_edit=spec_edit)
            rendered = mr.render(plan)
            plan.notes.append("script fonts fetched for text the plugin's own faces do not cover; the map was drawn again with them")
        wider = outside_raster_window(rendered.report)
        if wider is not None:
            # 1.21.0: the fit moved or shrank the frame past the window the rasters, the relief and the ground were read
            # for (a third of the map had no relief). Read them again for the frame the fit chose, and draw once more.
            plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, window=wider, spec_edit=spec_edit)
            rendered = mr.render(plan)
            plan.notes.append("rasters, relief and ground read a second time: the fit moved the frame past the window they were first read for")
        if _ground_of_the_frame(plan):
            # the frame the layout settled on is not the one the ground was read for: a street map was drawn on the country's coast
            plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, window=wider, spec_edit=spec_edit)
            rendered = mr.render(plan)
            plan.notes.append("detailed ground read for the frame the layout settled on; the map was drawn again on it")
        # 1.22.0: a layer named on the map in place of its key (legend.direct) whose name found no room goes back into the legend, and the
        # map is drawn once more: a map never shows a layer it neither names nor keys.
        crowded = sorted(k for k, v in ((rendered.report.get("labels") or {}).get("direct") or {}).items() if v.get("missing"))
        if crowded:
            def keyed(spec_):
                if spec_edit:
                    spec_edit(spec_)
                for ly in spec_.get("layers") or []:
                    if ly.get("id") in crowded:
                        ly["legend"] = {**(ly.get("legend") if isinstance(ly.get("legend"), dict) else {}), "direct": False}
            plan = mp.prepare(spec_path, mode=mode, brand=brand, template=template, window=wider, spec_edit=keyed)
            rendered = mr.render(plan)
            plan.notes.append("legend.direct: " + ", ".join(f"'{c}'" for c in crowded) + " found no room for a name on the map and stayed in the legend")
        # 5.6.0 (Q-01): the subject's share of the attention, measured on the drawing; under map_emphasis.ATTENTION_MIN the subject is
        # boosted again (wider, and the ground and context step back) and the map drawn once more. The draft says both numbers.
        import map_emphasis as _me
        ids = getattr(plan, "_subject_ids", None)
        if ids and _att is not None and os.environ.get("GMAP_NO_ATTENTION") != "1":
            rendered.report["subject_attention"] = {"layers": list(ids), "share": None, "first_frame": _att.get("share"),
                                                    "boosted": bool(_att.get("boost"))}
            plan.notes.append(f"emphasis: the subject's attention was measured on the session's first frame ({_att.get('share')}) and its "
                              f"decision reused" + (" (the stronger boost)" if _att.get("boost") else ""))
        elif ids and os.environ.get("GMAP_NO_ATTENTION") != "1" and (plan.spec.get("style") or {}).get("subject_boost") != "strong":
            share = _me.subject_attention(rendered.svg, ids)
            if isinstance(_sess, dict):
                _sess["attention"] = {"share": share, "boost": False}
            rendered.report["subject_attention"] = {"layers": list(ids), "share": share}
            if share is not None and share < _me.ATTENTION_MIN:
                def stronger(spec_, _prev=(keyed if crowded else spec_edit)):
                    if _prev:
                        _prev(spec_)
                    if not isinstance(spec_.get("style"), dict):
                        spec_["style"] = {}
                    spec_["style"]["subject_boost"] = "strong"
                plan2 = mp.prepare(spec_path, mode=mode, brand=brand, template=template, window=wider, spec_edit=stronger)
                rendered2 = mr.render(plan2)
                share2 = _me.subject_attention(rendered2.svg, ids)
                if share2 is None or share2 > share:
                    if isinstance(_sess, dict):
                        _sess["attention"] = {"share": share, "boost": True}
                    plan, rendered = plan2, rendered2
                    rendered.report["subject_attention"] = {"layers": list(ids), "share": share2, "before": share}
                    plan.notes.append(f"emphasis: the subject ({', '.join(ids)}) held {share:.0%} of the attention, under {_me.ATTENTION_MIN:.0%}; "
                                      f"boosted again, it holds {share2:.0%}" if share2 is not None else
                                      f"emphasis: the subject held {share:.0%} of the attention; boosted again")
    else:
        plan, rendered = web.plan, web.rendered            # the page's own plan: static scale bar off, bundled basemap
        # 5.21.5 (run day 4 TODO, item 10): a page alone is not named after the print template ("_letter-landscape_"); it is the web page
        tpl_ = f"_{getattr(plan, 'tpl_name', '')}"
        if getattr(plan, "tpl_name", None) and tpl_ in rendered.filename_stem:
            rendered.filename_stem = rendered.filename_stem.replace(tpl_, "_web", 1)
    # write the resolved brand back so a later default change never restyles this map
    if not plan.spec.get("brand") and caller_edit is None:       # 5.0.0: the policy's own wrapper is not a caller's edit
        import map_brand
        map_brand.write_spec_brand(Path(spec_path), plan.brand)
    recs = [r for r in provenance.records(plan) if static or r.get("surface") != "map"] + (web.records if web else [])
    # 5.24.0 (spec one-contract W1; audits L-07, TG-02): every lint family runs through the ledger. The result record says which ran, which
    # a draft left to the full build and which could not run (MAP-RUN-005, a finding: a lint that crashed used to pass in silence), so a
    # family that stops running is seen by the golden jobs and the wiring check.
    checks = deliver.Checks()
    findings, story_measures = plan_checks(plan, rendered, checks=checks, draft=draft, recs=recs, out_dir=out_dir)
    if web and not static:        # a page has its own scale bar and fills its own frame: the print-sheet checks for those do not apply
        findings = [f for f in findings if f["id"] not in webmap.PRINT_ONLY]
    if web:
        seen = {(f["id"], f["message"]) for f in findings}
        # 5.24.0 (audit L-08): the page's own copy of a legend-off BLOCK the intent or an ask explains is settled as the print copy was
        findings += [f for f in lint_run.settle_legend_off(list(web.findings), plan.spec) if (f["id"], f["message"]) not in seen]
        lint_err = (web.report or {}).get("lint_crashed")
        if lint_err:                                      # the page's own lint could not run (webmap.build_page says so in its report)
            checks.crashed("web", str(lint_err))
        else:
            checks.ran("web", len(web.findings))
        # 5.24.0 (spec one-contract W5; audit L-14): the words of a page's story chapters reached no text or voice rule: only the MapSpec's
        # title block did. Each chapter's title and text go through them, and each finding says which chapter it is about.
        for t_ in lint_run.chapter_texts((web.plan or plan).spec):
            findings += lint_run.text_checks(t_, plan.brand, checks=checks, client=__import__("ref_select").is_public(plan.spec.get("audience")))
    dpi = mp.output_dpi(plan.spec, plan.tpl)
    try:
        opts = mx.options_from(plan.spec.get("export"), export_options)
    except mx.ExportError as ex:
        raise mp.PlanError(str(ex), gc.EXIT_USAGE)
    formats = static + (["svg"] if (opts["inkscape"] or opts["outline_text"]) and "svg" not in static else [])
    result = {"id": plan.spec["id"], "brand": plan.brand, "template": plan.tpl_name, "crs": plan.crs, "findings": [],
              "blocked": False, "files": [], "report": rendered.report, "stem": rendered.filename_stem, "notes": plan.notes, "dpi": dpi,
              "map_window_lonlat": (rendered.report.get("map_window") or {}).get("lonlat"),        # 3.4.0: the window drawn, W, S, E, N
              "map_window_area_km2": (rendered.report.get("map_window") or {}).get("area_km2")}
    if web and not static:
        # 5.25.11 (run 17, item 50 issue ap): a page alone reported the print plan's projection (ESRI:54030); the page is drawn in Web Mercator
        result["crs"], result["print_crs"] = "EPSG:3857", plan.crs
    try:                                              # 1.16.0: say when a newer plugin release is out (today's answer only)
        import release_check as rc
        rn = rc.check(cache_only=True)["note"]
        if rn and rn not in result["notes"]:
            result["notes"] = list(result["notes"]) + [rn]
    except Exception:  # noqa: BLE001 - never stops a build
        pass

    # 5.27.0: what each surface shows, for the job's display.json and the checks of the finished picture
    from display import decisions, record
    result["display"] = {**({"web": web.display} if web and web.display else {}), **({"print.sheet": record.of_print(plan, rendered)} if static or not web else {})}
    story = {"message": plan.spec.get("message"), "measures": story_measures}
    result["story"] = story

    def finish():
        # 5.24.0: the shared finish (deliver.py), the same for every builder: the rules' own findings (MAP-POL-001, said once each, never
        # blocking) and their ledger line, the ledger's crash findings, what does not apply left out and counted (never a BLOCK), sorted
        # (2.4.0, T-06: a missing relief leads the warnings)
        findings.extend(deliver.policy_findings(pol, checks) + deliver.hold(result, checks, "web" if (web and not static) else "map"))
        findings.extend(f for f in checks.findings if f not in findings)
        kept, na = deliver.apply_not_applicable(findings, pol.get("applies"))
        if na:
            result["not_applicable"] = na
        findings[:] = deliver.sort_findings(deliver.normalise(kept))
        result["findings"] = findings
        result["degraded"] = [decisions.words(d) for d in decisions.of_plan(plan)]
        # 2.5.0 (I-22): a fetched DEM is never part of the hand-back; its request is, so the person's computer fetches it again if it needs it
        result["refetch"] = [{"layer": b.get("layer_id"), **((b.get("record") or {}).get("terrain") or {}).get("request", {})}
                             for b in getattr(plan, "basemap", []) or [] if b.get("kind") == "hillshade"
                             and ((b.get("record") or {}).get("terrain") or {}).get("request")]
        result["summary"] = summary_line(result)
        # 4.2.0: the MapSpec against the standing defaults (data/policy.yaml). 5.0.0: taken before the plan, with what was put back
        dev = pol.get("dev")
        if dev is None:
            dev = {"line": f"deviations from the defaults: not checked ({pol.get('error') or 'no MapSpec was planned'})", "items": [], "counts": {}}
        dev = {**dev, "reverted": pol.get("reverted") or [], "intent_set": pol.get("intent") or []}
        if dev["reverted"]:
            dev["line"] = dev["line"] + f"; {len(dev['reverted'])} put back to the default"
            dev["unexplained_lines"] = [r_["line"] for r_ in dev["reverted"]]
        result["deviations"] = dev
        gc.ledger_note(outputs=[f for f in result.get("files") or [] if Path(f).is_file()], findings=findings, degraded=result["degraded"])
        result["blocked"] = any(f["severity"] == "BLOCK" for f in findings)
        result["map_text"] = map_text_summary(plan, findings)
        story["callout"] = story_lint.summary_lines(findings)
        deliver.stamp(result, "web" if (web and not static) else "map", spec_path=spec_path, checks=checks, draft=draft)
        return result

    if any(f["severity"] == "BLOCK" for f in findings) and strict:
        why = "the build is blocked and --strict leaves no files, so none was written or read back"
        checks.skipped("terms", why)                      # 5.24.0: the ledger has a line for every family, also when nothing is written
        if web:
            checks.skipped("web_layout", why)
        return finish()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def mute_picture():
        """The sheet without its words, beside the map (1.22.0). A working file: never in the provenance, the terms register or a package."""
        import map_preview as pv
        try:
            p, info = pv.write_mute(rendered.svg, out, rendered.filename_stem)
            story["mute_preview"] = str(p)
            story["mute_removed"] = info
            story["ask"] = pv.MUTE_QUESTION
        except Exception as ex:  # noqa: BLE001 - a preview that cannot be drawn never stops a build
            story["mute_error"] = f"{type(ex).__name__}: {gc.cut(ex, 160)}"

    if draft:
        # 1.22.0: the look-and-fix loop. One small picture of the whole sheet and the mute picture; the SVG, the PDF, the full-size PNG,
        # the provenance sidecar and the terms register are written by the build without --draft, so a finished set is never half replaced.
        import map_preview as pv
        if not static and web is not None:
            raise mp.PlanError("--draft draws the print sheet; a page (--formats html) has its own layout check", gc.EXIT_USAGE)
        try:                                              # 2.3.0: both pictures from one PDF of two pages (one WeasyPrint run, not two)
            dp, mp_, info = pv.write_draft_and_mute(rendered.svg, out, rendered.filename_stem)
            story.update(mute_preview=str(mp_), mute_removed=info, ask=pv.MUTE_QUESTION)
        except Exception:  # noqa: BLE001 - the two-page route failed: the two pictures one at a time, as before
            dp = pv.write_draft(rendered.svg, out, rendered.filename_stem)
            mute_picture()
        result["draft"] = True
        result["dpi"] = pv.DRAFT_DPI
        if os.environ.get("GMAP_DRAFT_SVG"):               # 5.0.0: a job keeps the draft's SVG beside its record, for the draft's readings (never in the output folder)
            try:
                Path(os.environ["GMAP_DRAFT_SVG"]).write_text(rendered.svg, encoding="utf-8")
            except OSError:
                pass
        result["files"] = [str(dp)] + ([story["mute_preview"]] if story.get("mute_preview") else [])
        # 5.24.0 (spec one-contract W5; audit L-12): a draft skips the reference lint, the terms register (MAP-LIC-016, and 017 which
        # BLOCKs) and every read-back of a finished file, and its note named the first alone. The ledger names each family left to the
        # full build, and the note is written from the ledger.
        checks.skipped("terms", "the terms register is written by the full build, not by a draft")
        if web:
            checks.skipped("web_layout", "a draft writes no page; the full build opens it in a browser")
        left = lint_run.left_to_full_build(checks)
        result["notes"] = list(result["notes"]) + ["draft: one picture at 96 dpi; run again without --draft for the SVG, PDF and full-size PNG. "
                                                   "A draft leaves these checks to the full build, and any of them can still stop it: "
                                                   + "; ".join(left)]
        return finish()
    svg_path = out / f"{rendered.filename_stem}.svg"
    svg_path.write_text(mx.inkscape_svg(rendered.svg) if opts["inkscape"] else rendered.svg, encoding="utf-8")
    written = [svg_path]
    meth = None
    if ((plan.spec.get("elements") or {}).get("methods_page") or {}).get("on"):
        meth = provenance.methods(plan, rendered, recs)
        try:
            msvg = provenance.methods_svg(plan, meth, lambda W, H, body, title, alt: mr.assemble_page(plan, W, H, body, title, alt))
        except ValueError as ex:
            raise mp.PlanError(str(ex), gc.EXIT_LINT)
        findings += checks.run("brand", lambda: guard_findings(msvg, plan)) + checks.run("output", lambda: output_lint.check_svg(msvg))
        mpath = out / f"{rendered.filename_stem}_methods.svg"
        mpath.write_text(msvg, encoding="utf-8")
        written.append(mpath)
        if "pdf" in formats:
            import map_brand
            props = map_brand.props_for(plan.brand, plan.manifest, "pdf")
            ppath = out / f"{rendered.filename_stem}_methods.pdf"
            ppath.write_bytes(mx.stamp_pdf(mx.to_pdf_bytes(msvg, meth["title"], pdfa=opts["pdfa"]), props, f"Data & Methods: {meth['title']}",
                                           plan.spec["message"], pdfa=opts["pdfa"]))
            written.append(ppath)
            findings += lint_run.map_file_checks(ppath, plan, checks=checks, size_mm=provenance.PAGE_MM)
    side = provenance.write_sidecar(out / f"{rendered.filename_stem}.provenance.json", plan, recs, meth)
    written.append(side)
    result["provenance"] = str(side)
    # 5.24.0 (spec one-contract W5; audits L-15, BLD-23): the name rule was read off the SVG with the print template's name, so every
    # page built alone (its stem says `_web_`, its SVG is never delivered) carried a false MAP-OUT-008. A file that is delivered is
    # checked: the page as `web`, the print files by their template.
    name_prefix = plan.pack["tokens"].get("output_prefix") or None
    if static or not web:
        findings += checks.run("output", lambda: output_lint.check_name(str(svg_path), name_prefix, plan.spec["id"], plan.tpl_name))
    if any(f in formats for f in ("pdf", "png")) or opts["outline_text"]:
        import map_brand
        props = {f: map_brand.props_for(plan.brand, plan.manifest, f) for f in ("pdf", "png")}
        ex = mx.export(rendered.svg, out, rendered.filename_stem, [f for f in formats if f in ("pdf", "png")], props=props,
                       title=rendered.title, alt=rendered.alt_text, dpi=dpi, subject=plan.spec["message"], options={**opts, "inkscape": False},
                       style=getattr(plan, "style", None))
        # 5.24.0 (spec one-contract W5; audit BLD-09): every PNG the export listed was held to the sheet's size at the sheet's dpi, so the
        # social picture (2160 px wide by design, `--social`) blocked its own build with two MAP-OUT-001. A variant that says its own
        # dpi is read back at that dpi: still its own size and its own declared dpi, never the sheet's.
        own_dpi = {str(v.get("file")): float(v["dpi"]) for v in ex["variants"].values() if isinstance(v, dict) and v.get("dpi")}
        for fp in ex["files"]:
            written.append(Path(fp))
            if fp.endswith((".pdf", ".png")):
                findings += lint_run.map_file_checks(fp, plan, checks=checks, size_mm=ex["size_mm"], dpi=own_dpi.get(str(fp), dpi))
        if opts["inkscape"]:
            ex["variants"]["inkscape"] = {"file": str(svg_path)}
        findings += checks.run("output", lambda: output_lint.check_export(ex, rendered.svg))
        result["export"] = {k: v for k, v in ex["variants"].items()}
    elif opts["inkscape"]:
        findings += checks.run("output", lambda: output_lint.check_inkscape_svg(svg_path.read_text(encoding="utf-8"), rendered.svg))
    geo_fmts = [f for f in formats if f in georef.GEO_FORMATS]
    if geo_fmts:
        import map_brand
        gfind, refused = georef.guard(plan, rendered.report, geo_fmts, dpi)
        findings += gfind
        ok_fmts = [f for f in geo_fmts if f not in refused]
        if ok_fmts:
            win = rendered.report["map_window"]
            pprops = map_brand.props_for(plan.brand, plan.manifest, "pdf")
            pdf = mx.stamp_pdf(mx.to_pdf_bytes(rendered.svg, rendered.title), pprops, rendered.title, plan.spec["message"])
            if "geopdf" in ok_fmts:
                raw = georef.geopdf_bytes(pdf, win)
                gp = out / f"{rendered.filename_stem}_geo.pdf"
                gp.write_bytes(raw)
                written.append(gp)
                findings += georef.verify_pdf(raw, win) + lint_run.map_file_checks(gp, plan, checks=checks, size_mm=mx.svg_size_mm(rendered.svg))
            if "geotiff" in ok_fmts:
                nprops = map_brand.props_for(plan.brand, plan.manifest, "png")["tEXt"]
                raw, _info = georef.geotiff_bytes(mx.rasterize(pdf, dpi, rendered.svg), win, dpi,
                                                  {"title": rendered.title, "author": nprops["Author"], "software": nprops["Software"],
                                                   "items": {"accreditation": nprops["Accreditation"], "brand_pack": nprops["BrandPack"]}})
                tp = out / f"{rendered.filename_stem}_geo.tif"
                tp.write_bytes(raw)
                written.append(tp)
                findings += georef.verify_tiff(raw, win)
    if web:
        hpath = out / f"{rendered.filename_stem}.html"
        hpath.write_text(web.html, encoding="utf-8")
        written.append(hpath)
        result["web"] = {k: v for k, v in web.report.items() if k != "notes"}
        if not static:
            findings += checks.run("output", lambda: output_lint.check_name(str(hpath), name_prefix, plan.spec["id"], "web"))
        # 5.24.0 (spec one-contract W5; audits L-03, RM-11, BLD-13): the page is read back from disk (what is delivered, not what was
        # assembled in memory) and opened in a browser. Both ran only in the webmap-build pipeline; a page built on the road had neither.
        seen = {(f["id"], f["message"]) for f in findings}
        findings += [f for f in deliver.file_checks(hpath, web.plan or plan, checks=checks) if (f["id"], f["message"]) not in seen]
        layout_rep: dict = {}
        findings += lint_run.page_checks(hpath, checks=checks, layout=layout, report=layout_rep)
        seen, used = layout_rep.pop("seen", None), layout_rep.pop("used", None)
        if seen and "web" in result["display"]:              # the page's own state at each size, as opened
            result["display"]["web"].update(seen=seen, **(used or {}))
        result["web"]["layout"] = layout_rep                # the sizes and states measured, or why the page was not opened
        if not static:
            findings[:] = tiled_guards(findings, set((web.report.get("tiled") or {}).keys()))
    # 1.3.0 (R1-TERMS): the terms register beside the outputs, from the records and what the outputs show
    import terms_register as tr
    embedded = None
    if web:
        embedded = {l.id for l in provenance.all_layers(plan) if getattr(l, "kind", None) != "raster" and getattr(l, "draw", True)}
        embedded |= {r["layer_id"] for r in recs if str(r.get("layer_id", "")).startswith("basemap:") and r["layer_id"] != "basemap:tiles"}
    try:
        tdoc, tfs, tfiles = tr.for_deliverable(out, recs, deliverable="map" if static or not web else "web map", stem=rendered.filename_stem,
                                               outputs={"svg": rendered.svg if static or not web else None, "html": web.html if web else None},
                                               embedded=embedded, title=rendered.title, audience=(plan.spec or {}).get("audience"))
    except OSError:                   # a folder that cannot be written is the build's own failure, said by its caller
        raise
    except Exception as ex:  # noqa: BLE001 - 5.24.0 (audit L-07): a register that cannot be made is said (MAP-RUN-005), never a silent pass
        checks.crashed("terms", ex)
        tdoc, tfs, tfiles = {"summary": None}, [], []
    else:
        checks.ran("terms", len(tfs))
    findings += tfs
    written += tfiles
    result["terms"] = {"files": [str(f) for f in tfiles], "summary": tdoc["summary"]}
    if "svg" not in formats:
        for w in [w for w in written if w.suffix == ".svg"]:
            try:
                w.unlink()
            except OSError:            # 5.21.2 (run day 6, items 16, 18): a folder that keeps its files (the Cowork VM's view of a Windows folder,
                pass                   # where deletion needs the person's yes) crashed the page build and the camera tour; the SVG stays, unlisted
        written = [w for w in written if w.suffix != ".svg"]
    result["files"] = [str(w) for w in written if not w.name.endswith(".provenance.json") and w not in tfiles]
    if mute and static and any(x in formats for x in ("png", "pdf")):
        mute_picture()
    result["svg_bytes"] = len(rendered.svg.encode("utf-8"))
    if keep:        # the objects a pipeline packages from (M5); never serialised
        if meth is None:
            try:
                meth = provenance.methods(plan, rendered, recs)
            except Exception:  # noqa: BLE001 - a methods note is a courtesy here, not a gate
                meth = None
        result["_objects"] = {"plan": plan, "rendered": rendered, "records": recs, "methods": meth}
    finish()
    if result["blocked"] and strict:
        for w in written:
            try:
                w.unlink(missing_ok=True)
            except OSError:           # 5.21.5: a folder that keeps its files; the blocked result still lists none
                pass
        result["files"] = []
        result.pop("provenance", None)
    return result


DIGEST_FINDINGS = 12          # 4.2.0: the digest lists this many findings (every BLOCK and WARN first); the result file holds them all
_SEV_ORDER = {"BLOCK": 0, "WARN": 1, "INFO": 2}


def write_result(res: dict, out_dir: str) -> Path | None:
    """4.2.0 (trace T1): the whole build result as a file beside the map, `<stem>.result.json`, so nothing has to read it off the console
    (three traces show a session's own parse of the printed result failing). -> the file, or None when it could not be written.
    5.24.0: written by deliver.write_record, the one writer every builder shares; a draft's record is `<stem>_draft.result.json`."""
    return deliver.write_record(res, out_dir)


def digest_lines(res: dict, result_file: Path | None = None) -> list[str]:
    """The build in at most 25 lines, for a person and for the session that ran it: what was built, the deviations from the defaults, the
    findings that matter, the map text and message callouts, and where the full result is."""
    fs = sorted(res.get("findings") or [], key=lambda f: _SEV_ORDER.get(f.get("severity"), 3))
    n = {s: sum(1 for f in fs if f.get("severity") == s) for s in ("BLOCK", "WARN", "INFO")}
    L = [f"{'BLOCKED' if res.get('blocked') else 'built'}: {res.get('id')} on {res.get('template')} ({res.get('brand')}), {res.get('crs')}"]
    L += [f"file: {f}" for f in (res.get("files") or [])[:6]]
    if res.get("summary"):
        L.append(str(res["summary"]))
    dev = res.get("deviations") or {}
    if dev.get("line"):
        L.append(dev["line"])
        L += [f"  {x}" for x in (dev.get("unexplained_lines") or [])[:4]]
    na = res.get("not_applicable") or {}
    L.append(f"findings: {n['BLOCK']} BLOCK, {n['WARN']} WARN, {n['INFO']} INFO" + (f"; {na['count']} left out as not applicable ({na['why']})" if na.get("count") else ""))
    shown = [f for f in fs if f.get("severity") in ("BLOCK", "WARN")][:DIGEST_FINDINGS]
    L += [f"  {f.get('id')} {f.get('severity')}: {gc.cut(f.get('message'), 200)}" for f in shown]
    L += [str(x) for x in ((res.get("map_text") or {}).get("callout") or [])[:3]]
    L += [str(x) for x in ((res.get("story") or {}).get("callout") or [])[:3]]
    L = L[:24]
    if result_file is not None:
        L.append(f"result file: {result_file}")
    return L


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--digest", action="store_true", help="4.2.0: print the build in at most 25 lines in place of the whole result (which is always written to <stem>.result.json)")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--formats")
    ap.add_argument("--brand")
    ap.add_argument("--template")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--theme", choices=["light", "dark"], help="overrides the MapSpec's theme (default light); dark only when asked for")
    ap.add_argument("--mode", choices=["print", "screen"], help=argparse.SUPPRESS)      # old name: print = light, screen = dark
    ap.add_argument("--draft", action="store_true", help="1.22.0: one small picture (<stem>_draft.png, 96 dpi) and the mute picture, in place of the full set: for looking and fixing")
    ap.add_argument("--no-mute", action="store_true", help="1.22.0: leave out <stem>_mute.png (the sheet without its words)")
    ap.add_argument("--px", help="5.11.0 (J12): the PNG at a multiple of the template's default size, e.g. 2x (sets export.px_scale for this build)")
    mx.add_option_flags(ap)                                                               # M16: --transparent, --bleed, --crop-marks, --pdfa, --inkscape, --outline-text
    a = ap.parse_args(argv)
    budget.arm("draft" if a.draft else "build", a.spec)
    px_edit = None
    if a.px:
        try:
            k = float(str(a.px).lower().rstrip("x"))
        except ValueError:
            print(f"build_map: --px takes a multiple such as 2x, not '{a.px}'", file=sys.stderr)
            return gc.EXIT_USAGE
        if not 1 <= k <= 4:
            print("build_map: --px is between 1x and 4x", file=sys.stderr)
            return gc.EXIT_USAGE

        def px_edit(spec, k=k):
            spec.setdefault("export", {})["px_scale"] = k
    try:
        res = build(a.spec, a.out, a.formats.split(",") if a.formats else None, brand=a.brand, template=a.template, strict=a.strict, mode=(mp.THEME_MODES[a.theme] if a.theme else a.mode),
                    export_options=mx.option_flags(a), draft=a.draft, mute=not a.no_mute, spec_edit=px_edit)
    except mp.PlanError as ex:
        print(f"build_map: {ex}", file=sys.stderr)
        return ex.code
    except PermissionError as ex:
        # 5.21.5 (run day 4 TODO, item 10): a folder that will not let a file be replaced (a connected folder without delete permission)
        # stopped on a raw traceback; one line says which file, and the earlier file is left as it was
        print(f"build_map: cannot replace {getattr(ex, 'filename', None) or 'an output file'} in {a.out}: the folder does not allow it "
              "(on a connected folder, deleting needs the person's permission). Build into a new folder (--out) or allow deletion there",
              file=sys.stderr)
        return gc.EXIT_RUNTIME
    rfile = Path(res["_result_path"]) if res.get("_result_path") else write_result(res, a.out)
    if a.digest:
        print("\n".join([*digest_lines(res, rfile), *([budget.slow()] if budget.slow() else [])]))
        return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK
    print(json.dumps({k: v for k, v in res.items() if not str(k).startswith("_")}, indent=2, default=str))
    if rfile is not None:
        print(f"result file: {rfile}", file=sys.stderr)
    if res.get("summary"):
        print(res["summary"], file=sys.stderr)                       # 2.4.0 (T-06): "relief missing: <reason>" is never only a finding in a list
    for ln in ((res.get("map_text") or {}).get("callout") or []) + ((res.get("story") or {}).get("callout") or []):
        print(ln, file=sys.stderr)                                  # map text §11.1 and the message check (1.22.0): listed in chat, never blocking
    return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

