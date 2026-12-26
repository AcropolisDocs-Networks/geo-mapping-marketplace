"""Spec lint: MAP-SPEC-001 to 007 and 011 to 012 (012, 1.14.0: a brand palette step past the end of its ramp) (spec 12.1; 006 is M10's: classification keys that contradict each other; 007 is M11's: a layer's
`ops:` naming a layer the spec does not have, naming itself, or a `draw: false` helper no op uses). A layer's `ops:` list is also checked by
`ops_lint.lint_ops_spec` here (MAP-OPS-008: an unknown op, a missing `layer:`, `value:`, `distance`, `size` or `tolerance`), before any data is read.

    mapspec_lint.py MAP.yaml           prints findings as JSON; exit 3 on a BLOCK

Reads a MapSpec with the YAML 1.2 loader (`gmap_common.load_mapspec`), so `on:` stays a key.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmap_common as gc  # noqa: E402
import ops_lint  # noqa: E402
import spec_gate  # noqa: E402

CATEGORICAL_METHODS = {"categorical", "unique", "categories"}      # classify.ALIASES maps the last two to categorical
LAYER_REF_KEYS = ("layer", "clip_layer", "to", "within", "outside", "sites", "compare")  # the keys of an op that name another layer of the spec (`to`: line_of_sight, M12;
                                                                     # `within`, `outside`: density_surface, 2.1.0)


def op_layer_refs(layer: dict) -> list[str]:
    """The ids of the other layers a layer's ops name (`layer:`, `clip_layer:`), in order, without repeats."""
    out: list[str] = []
    for o in (layer.get("ops") or []) if isinstance(layer.get("ops"), list) else []:
        if not isinstance(o, dict):
            continue
        for k in LAYER_REF_KEYS:
            v = o.get(k)
            if isinstance(v, str) and v and v not in out:
                out.append(v)
        # 5.23.0 (map-types spec T6b, T7): flow_assign routes on `network:`; dasymetric's `mask:` is a layer unless it names the built-up
        # raster class
        for k in ("network", "mask"):
            v = o.get(k)
            if isinstance(v, str) and v and v not in out and not (k == "mask" and v.lower().replace("_", "-") in ("built-up", "builtup")):
                out.append(v)
    return out


# 5.24.0 (spec one-contract W9; audit PS-13), 5.27.0: the schema is the one source of the MapSpec's words, and spec_gate the one reader of it
_S = spec_gate.schema()
ELEMENTS = set(_S["properties"]["elements"]["properties"])
POSITIONS = set(_S["$defs"]["corner"]["enum"])               # auto: the layout may move it off the data
PALETTES = {"brand_sequential", "brand_diverging", "brand_categorical", "brand_neutral"}
PLACEHOLDER_MESSAGES = {"map", "a map", "title", "untitled", "todo", "tbd", "lorem ipsum", "test", "message", "my map", "new map"}
ROLES_NEEDING_VALUE = {"choropleth"}


def _user_palette_known(name: str) -> bool:
    try:
        from display import class_colours
        return class_colours.user_palette(name) is not None
    except Exception:  # noqa: BLE001 - without the user's entries only the brand's palettes
        return False


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def template_names() -> list[str]:
    d = gc.plugin_root() / "templates"
    return sorted(p.stem for p in d.glob("*.yaml")) if d.is_dir() else []


def lint_spec(spec: dict) -> list[dict]:
    out: list[dict] = []
    # 001 schema
    try:
        # 5.27.0 (IN-1 to IN-3): spec_gate is the one check of what is written, here and at every other door. A key the build does not read is
        # 004 and stops the build (it was a WARN, or nothing, and the setting was ignored); a value it does not take is 001
        for x in spec_gate.whole(spec):
            msg = x["message"]
            if re.fullmatch(r"layers/\d+/source", x["at"]) and not x["unknown"]:           # 5.20.0 (audit A7): the refusal says what a valid source looks like
                msg += ("; a layer source is one of {type: file, path: f.gpkg} (a CSV of points adds x: lon, y: lat), {type: ref, id: ref.ENTRY}, "
                        "{type: service, ...}, {type: osm, tags: [...]}, {type: geocode, table: ...}, {type: h3, ...} or {cds: {job, variable}}")
            out.append(finding("MAP-SPEC-004", "BLOCK", msg, x["key"]) if x["unknown"] else finding("MAP-SPEC-001", "BLOCK", msg, x["at"]))
    except Exception as ex:  # noqa: BLE001
        hint = " (jsonschema 4.0 or later is needed: run map-doctor --fix)" if isinstance(ex, (ImportError, AttributeError)) else ""
        out.append(finding("MAP-SPEC-001", "BLOCK", f"the MapSpec could not be checked against its schema: {ex}{hint}"))
        return out
    if not isinstance(spec, dict):
        return out
    if isinstance(spec.get("story"), dict):                 # 2.0.0: the story block against its own rules (MAP-STORY-020 to 023), before any data is read
        try:
            import story
            out += story.lint(spec)
        except Exception as ex:  # noqa: BLE001 - a check that cannot run is said, never silent
            out.append(finding("MAP-STORY-020", "WARN", f"the story block could not be checked ({type(ex).__name__}: {str(ex)[:120]})"))
    # 002 message
    msg = str(spec.get("message") or "").strip()
    if msg and (msg.lower().rstrip(".") in PLACEHOLDER_MESSAGES or len(msg.split()) < 3):
        out.append(finding("MAP-SPEC-002", "BLOCK", "the message is a placeholder; state what the map should make the reader see", msg))
    elif not msg:
        out.append(finding("MAP-SPEC-002", "BLOCK", "the message is missing; a map needs a point (design principle 3)"))
    # 003 ids and references
    layers = spec.get("layers") or []
    ids = [ly.get("id") for ly in layers if isinstance(ly, dict)]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        out.append(finding("MAP-SPEC-003", "BLOCK", f"layer ids must be unique: {', '.join(map(str, dup))}", dup))
    for lb in spec.get("labels") or []:
        if isinstance(lb, dict) and lb.get("layer") not in ids:
            out.append(finding("MAP-SPEC-003", "BLOCK", f"a label refers to layer '{lb.get('layer')}', which does not exist", lb.get("layer")))
    for ly in layers:
        if not isinstance(ly, dict):
            continue
        sym_ = ly.get("symbol") if isinstance(ly.get("symbol"), dict) else {}
        for k_, least_ in (("stroke_width", 0.3), ("width", 0.6)):     # 015 (5.17.0): the units of an edge; 5.27.0: and of a line
            sw_ = sym_.get(k_)
            if isinstance(sw_, (int, float)) and not isinstance(sw_, bool) and 0 < float(sw_) < least_:
                out.append(finding("MAP-SPEC-015", "INFO", f"layer '{ly.get('id')}': symbol.{k_} {sw_:g} is in points (about "
                                   f"{float(sw_) * 0.3528:.2f} mm, a hairline). For {float(sw_):g} mm write \"{float(sw_):g} mm\"", sw_))
        if ly.get("role") in ("lines", "flow", "network") and sym_.get("stroke") and not sym_.get("color"):
            # 011 (5.21.5, run day 3 TODO, item 7): a line is drawn in symbol.color; symbol.stroke is an area's or a point's edge colour
            out.append(finding("MAP-SPEC-011", "WARN", f"layer '{ly.get('id')}': symbol.stroke is an edge colour and a lines layer has none, so it is "
                               f"ignored; write symbol.color: {sym_.get('stroke')} for the line's colour", "symbol.stroke"))
        sz_ = sym_.get("size")
        if isinstance(sz_, str) and not __import__("re").fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(mm|pt)?\s*", sz_.lower()):
            # 012 (5.21.6, run day 8, item 23): `size: proportional` passed the check and stopped the tile plan and the build; a proportional
            # layer is role: proportional, its sizes from value_field
            out.append(finding("MAP-SPEC-012", "BLOCK", f"layer '{ly.get('id')}': symbol.size '{sz_}' is not a size: a number in points, or a "
                               f"number with mm or pt (\"1.6 mm\"); for sizes from a value use role: proportional with value_field", "symbol.size"))
        if isinstance(sz_, (int, float)) and not isinstance(sz_, bool) and 0 < float(sz_) < 3 and ly.get("role") in ("points", None):
            # 015 (5.20.0, run day 1 item 2): `size: 1.6` meant 1.6 mm and drew a 0.56 mm dot
            out.append(finding("MAP-SPEC-015", "INFO", f"layer '{ly.get('id')}': symbol.size {sz_:g} is in points (about {float(sz_) * 0.3528:.2f} mm "
                               f"across); for {float(sz_):g} mm write symbol.size_mm: {float(sz_):g} (or size: \"{float(sz_):g} mm\")", sz_))
        sw = (ly.get("symbol") or {}).get("scale_with") if isinstance(ly.get("symbol"), dict) else None
        if sw is not None:                    # 1.13.0: proportional layers on one size scale
            roles = {x.get("id"): x.get("role") for x in layers if isinstance(x, dict)}
            if ly.get("role") != "proportional" or roles.get(sw) != "proportional" or sw == ly.get("id"):
                out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': symbol.scale_with names '{sw}'; it must name another proportional "
                                   "layer, and this layer must be proportional too", sw))
        if ly.get("certainty") is not None and str(ly["certainty"]).lower() not in ("observed", "modelled", "modeled", "reconstructed"):
            out.append(finding("MAP-SPEC-001", "BLOCK", f"layer '{ly.get('id')}': certainty is observed, modelled or reconstructed, not '{ly['certainty']}'", ly.get("id")))
        pal = ly.get("palette")
        if pal is not None and not isinstance(pal, dict):   # 5.5.0: never a traceback; the loader reads a string as {name: ...}
            out.append(finding("MAP-SPEC-001", "BLOCK", f"layer '{ly.get('id')}': palette is an object: palette: {{name: brand_neutral}} or "
                               "{anchor: '@brand.categorical.1'}", ly.get("id")))
            pal = None
        pal = (pal or {}).get("name")
        if pal and str(pal).strip().lower() != "auto" and pal not in PALETTES and not _user_palette_known(pal):      # 5.21.5: or a palette of the person's own; 5.24.0 (audit PS-11): auto is the default written out
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': palette '{pal}' is not one of {', '.join(sorted(PALETTES))}", pal))
        if ly.get("role") in ROLES_NEEDING_VALUE and not ly.get("value_field") and not ly.get("bivariate"):
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}' is a choropleth and needs value_field (or bivariate: {{x: field, y: field}})", ly.get("id")))
        bv = ly.get("bivariate")
        if bv is not None:                    # a bivariate choropleth (M15): two different fields, a 2 x 2 or 3 x 3 grid, on a choropleth
            if ly.get("role") != "choropleth":
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': bivariate is for role choropleth, not {ly.get('role')}", ly.get("id")))
            fx = (bv.get("x") or {}).get("field") if isinstance(bv, dict) and isinstance(bv.get("x"), dict) else (bv.get("x") if isinstance(bv, dict) else None)
            fy = (bv.get("y") or {}).get("field") if isinstance(bv, dict) and isinstance(bv.get("y"), dict) else (bv.get("y") if isinstance(bv, dict) else None)
            if not fx or not fy:
                out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': bivariate needs x and y fields (bivariate: {{x: field_a, y: field_b}})", ly.get("id")))
            elif fx == fy:
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': bivariate x and y are both '{fx}'; use two different fields", fx))
            if isinstance(bv, dict) and bv.get("classes") is not None and bv.get("classes") not in (2, 3):
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': bivariate.classes is 2 or 3, not {bv.get('classes')}", bv.get("classes")))
            if ly.get("classification"):
                out.append(finding("MAP-SPEC-006", "WARN", f"layer '{ly.get('id')}': classification is ignored on a bivariate layer; give each axis its method "
                                   "(bivariate.x.method, bivariate.y.method)", ly.get("id")))
            for ax in ("x", "y"):
                m = (bv.get(ax) or {}).get("method") if isinstance(bv, dict) and isinstance(bv.get(ax), dict) else None
                if m and m in CATEGORICAL_METHODS:
                    out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': bivariate.{ax}.method '{m}' is categorical; a bivariate axis is numeric", m))
        src = ly.get("source") or {}
        if src.get("type") == "file" and not src.get("path"):
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': a file source needs a path", ly.get("id")))
        if src.get("type") == "ref" and not src.get("id"):
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': a library source needs an id", ly.get("id")))
        if src.get("cds") and ly.get("role") != "raster":             # 1.3.0: a CDS job's variable is a grid
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': a CDS source (source.cds) is a raster: give the layer role: raster", ly.get("id")))
        cm = (ly.get("classification") or {}).get("method")
        if cm:
            from_classify = {"quantile", "equal_interval", "jenks", "std_dev", "manual", "categorical", "equal", "natural_breaks",
                             "natural", "stddev", "sd", "quantiles", "fisher_jenks", "unique", "categories", "pretty", "geometric",
                             "equal_count", "equal_counts", "equal_frequency", "count", "nice", "rounded", "round", "even", "even_interval",
                             "geometric_interval", "geo", "log", "log10", "logarithmic", "log_scale", "head_tail", "headtail", "head-tail",
                             "head_tail_breaks", "ht", "discrete", "auto"}      # 5.20.0 (audit A4): auto, chosen from the data by one rule
            if cm not in from_classify:
                out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': unknown classification method '{cm}'", cm))
        # 2.6.0: an H3 source and its roll-up (H-01 to H-03)
        hb = ly.get("h3") if isinstance(ly.get("h3"), dict) else None
        if src.get("type") == "h3" and not src.get("id_field") and not src.get("adapter"):
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': an h3 source needs id_field (the column of cell ids) or an adapter", ly.get("id")))
        if src.get("type") in ("h3", "adapter") and src.get("adapter"):          # 3.1.0: a known adapter, and a region for it to read
            try:
                import adapters as _ad
                _a = _ad.get(src["adapter"])
                if src.get("type") == "adapter" and not hasattr(_a, "fetch_layer"):
                    out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': adapter {src['adapter']} gives H3 cells: use source type h3", src["adapter"]))
            except Exception:  # noqa: BLE001 - an unknown name
                out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': no data adapter '{src['adapter']}'", src["adapter"]))
            if not spec.get("region"):
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': adapter {src['adapter']} reads its data for the map's region: add a region: block", "region"))
        if src.get("type") == "adapter" and not src.get("adapter"):
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}': source type adapter needs adapter: NAME", ly.get("id")))
        if hb is not None:
            if hb.get("complete") and not spec.get("region"):
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': h3.complete: region needs a region: block (admin, place, admin2, file, bbox or h3)", "h3.complete"))
            sm = hb.get("share_min")
            if sm is not None and not (isinstance(sm, (int, float)) and 0 < float(sm) <= 1):
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': h3.share_min ({sm}) must be above 0 and at most 1", sm))
            if src.get("type") != "h3":
                out.append(finding("MAP-SPEC-011", "WARN", f"layer '{ly.get('id')}': an h3: block is read only with source type h3; for points or polygons use role hexbin", "h3"))
        # 006 classification keys that contradict each other (M10)
        cl = ly.get("classification") or {}
        if isinstance(cl, dict):
            if cl.get("normalize") and cl.get("denominator"):
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': classification gives both normalize ({cl['normalize']}) and denominator "
                                   f"({cl['denominator']}); a value is divided by its area or by a column, not both. Choose one", {"normalize": cl["normalize"], "denominator": cl["denominator"]}))
            if cl.get("midpoint") is not None and str(cl.get("method")) in CATEGORICAL_METHODS:
                out.append(finding("MAP-SPEC-006", "BLOCK", f"layer '{ly.get('id')}': classification.midpoint ({cl['midpoint']}) has no meaning for a categorical method; "
                                   "a midpoint centres a diverging palette on a number. Drop the midpoint or classify a numeric field", {"midpoint": cl["midpoint"], "method": cl.get("method")}))
        if ly.get("role") == "grid" and (ly.get("grid") or {}).get("size") is None:
            out.append(finding("MAP-SPEC-003", "BLOCK", f"layer '{ly.get('id')}' is a grid and needs grid: {{size: <distance with units>}}", ly.get("id")))
        # MAP-OPS-008: the ops list, checked before any data is read (M11)
        for f_ in ops_lint.lint_ops_spec(ly.get("ops")):
            out.append({**f_, "message": f"layer '{ly.get('id')}': {f_['message']}", "layer": ly.get("id")})
    # 007 ops that name a layer the spec does not have, or the layer itself; helpers no op uses; a dependency cycle (M11)
    out += lint_ops_refs(layers, ids, spec)
    # 005 template exists (region overflow is checked by the layout)
    tpl = spec.get("template")
    if isinstance(tpl, dict) or (isinstance(tpl, str) and tpl.lower().startswith("custom:")):      # a custom sheet (M16)
        import layout as lo
        try:
            w, h = lo.custom_size(tpl)
            for msg in lo.custom_problems(w, h):
                out.append(finding("MAP-SPEC-005", "BLOCK", msg, tpl))
        except lo.LayoutError as ex:
            out.append(finding("MAP-SPEC-005", "BLOCK", str(ex), tpl))
    elif isinstance(tpl, str) and (tpl.startswith("user.template.") or "--x" in tpl):
        # 5.20.0 (run day 2, platform item 5): a template of the person's own; 5.22.0: a template on a larger sheet (a camera tour's renders)
        import layout as lo
        try:
            lo.load_template(tpl)
        except lo.LayoutError as ex:
            out.append(finding("MAP-SPEC-005", "BLOCK", str(ex), tpl))
    elif tpl and tpl not in ("auto", "auto-social", "auto-slide") and tpl not in template_names():          # 1.5.0: auto is Letter or A-series by country; 2.6.0: auto-social, auto-slide by shape
        out.append(finding("MAP-SPEC-005", "BLOCK", f"template '{tpl}' does not exist; choose one of {', '.join(template_names())}, or a custom sheet {{custom: {{w_mm, h_mm}}}}", tpl))
    out += lint_brand_refs(spec)          # 1.14.0: MAP-SPEC-012
    return out


BRAND_RAMP_REF = __import__("re").compile(r"^@brand\.(categorical|sequential|neutral|diverging)(?:\.(.+))?$")   # 5.21.6: a bare family too
RAMP_TOKENS = {"categorical": "categorical", "sequential": "sequential_ramp", "neutral": "neutral_ramp", "diverging": "diverging_ramp"}


def _tokens(spec: dict) -> dict | None:
    """The brand's tokens for this MapSpec (its brand, style pack and theme), or None when the brand cannot be read here (the build then
    says why)."""
    try:
        import brandlib as bl
        import map_style
        r = bl.resolve(gc.build_manifest(), spec.get("brand"), None)
        pack = bl.load_pack(r["brand"])
        mode = {"light": "print", "dark": "screen"}.get(str(spec.get("theme") or "light"), "print")
        return map_style.mode_tokens(map_style.load(map_style.pack_of(spec)), pack["tokens"]["modes"], mode)
    except Exception:  # noqa: BLE001 - a brand or style pack that does not load is reported by the build, not here
        return None


def _strings(x, path=""):
    if isinstance(x, str):
        yield path, x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from _strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _strings(v, f"{path}[{i}]")


def unknown_tokens(named: list[tuple], toks: dict) -> list[dict]:
    """5.27.0 (first pass 28-37): '@brand.neutral_ramp.1' is no colour of the brand: `set` and `check` said there was nothing to fix, and the
    draft stopped on it. The names are the build's own (map_plan.resolve_color)."""
    try:
        from map_plan import TOKEN_ALIASES
    except Exception:  # noqa: BLE001 - without the map packages the build says it
        return []
    status = [f"status.{k}" for k in toks.get("status") or {}]
    plain = [k for k, v in toks.items() if isinstance(v, str) and v.startswith("#") and not k.startswith("_")]
    out = []
    for where, v in named:
        key = v.strip()[len("@brand."):]
        if key in TOKEN_ALIASES or key in status or key in plain:
            continue
        fam = next((f for f, k in RAMP_TOKENS.items() if key.split(".")[0] == k), None)
        out.append(finding("MAP-SPEC-012", "BLOCK", f"{where}: '{v}' is not a color of the brand; " + (
            f"write @brand.{fam}.{key.split('.', 1)[1] if '.' in key else 'N'}" if fam else
            "the names are @brand." + ", @brand.".join([*sorted(set(TOKEN_ALIASES) | set(plain)), *status, "categorical.N", "sequential.N", "diverging.N", "neutral.N"])), where))
    return out


def lint_brand_refs(spec: dict) -> list[dict]:
    """1.14.0: an @brand.categorical.N, .sequential.N or .neutral.N past the end of the brand's ramp is a
    BLOCK here (MAP-SPEC-012), before any data is read. 1.13 let it through the lint and the build stopped on it later."""
    named = [(where, v) for where, v in _strings(spec) if re.fullmatch(r"@brand\.\S+", v.strip())]
    if not named:
        return []
    toks = _tokens(spec)
    if toks is None:
        return []
    refs = [(where, v, m) for where, v in named if (m := BRAND_RAMP_REF.match(v.strip()))]
    sizes = {fam: len(toks.get(key) or []) for fam, key in RAMP_TOKENS.items()}
    out = unknown_tokens([x for x in named if not BRAND_RAMP_REF.match(x[1].strip())], toks)
    for where, v, m in refs:
        fam, idx = m.group(1), m.group(2) or ""   # 5.21.6 (run day 8, item 22): '@brand.neutral' passed the check and stopped the draft
        n = sizes.get(fam, 0)
        top = f"@brand.{fam}.0 to @brand.{fam}.{max(n - 1, 0)}"
        if not idx.isdigit():
            out.append(finding("MAP-SPEC-012", "BLOCK", f"{where}: '{v}' needs a step number ({top})", where))
        elif int(idx) >= n:
            out.append(finding("MAP-SPEC-012", "BLOCK", f"{where}: '{v}' is past the end of the brand's {fam} colours, which has {n} "
                                                        f"(the first is .0, so use {top})", where))
    return out


def element_layer_refs(spec: dict | None) -> set:
    """1.2.0: the layers the map's elements read: the data table, the callouts that sit on a feature."""
    els = (spec or {}).get("elements") or {}
    out = set()
    dt_ = els.get("data_table") or {}
    if isinstance(dt_, dict) and dt_.get("layer"):
        out.add(dt_["layer"])
    for it in ((els.get("callouts") or {}).get("items") or []) if isinstance(els.get("callouts"), dict) else []:
        if isinstance(it, dict) and it.get("layer"):
            out.add(it["layer"])
    return out


def lint_ops_refs(layers: list, ids: list, spec: dict | None = None) -> list[dict]:
    """MAP-SPEC-007: every `layer:` / `clip_layer:` an op names must be another layer of the spec (BLOCK); a layer whose ops name itself is a
    BLOCK (an overlap of a layer with itself leaves `layer` out); a `draw: false` helper no op uses is a WARN (it would be loaded for nothing);
    layers whose ops need each other are a BLOCK (no load order can satisfy them)."""
    out: list[dict] = []
    known = {i for i in ids if i is not None} | ({"region"} if (spec or {}).get("region") else set())    # 3.0.0: the region is a layer for ops
    refs: dict[str, list[str]] = {}
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("id") is None:
            continue
        lid = ly["id"]
        refs[lid] = op_layer_refs(ly)
        for r in refs[lid]:
            if r == lid:
                out.append(finding("MAP-SPEC-007", "BLOCK", f"layer '{lid}': an op names the layer itself; leave `layer` out to work a layer against itself (overlap), or name another layer", {"layer": lid, "ref": r}))
            elif r not in known:
                out.append(finding("MAP-SPEC-007", "BLOCK", f"layer '{lid}': an op names layer '{r}', which the spec does not have (layers: {', '.join(sorted(known))})", {"layer": lid, "ref": r}))
    used = {r for rs in refs.values() for r in rs} | element_layer_refs(spec)
    for ly in layers:
        if isinstance(ly, dict) and ly.get("draw") is False and ly.get("id") not in used:
            out.append(finding("MAP-SPEC-007", "WARN", f"layer '{ly.get('id')}' has draw: false but no op of another layer, the data table or a callout names it; it would be loaded and never used", ly.get("id")))
    cycle = ops_cycle(refs)
    if cycle:
        out.append(finding("MAP-SPEC-007", "BLOCK", f"layers' ops depend on each other in a cycle ({' -> '.join(cycle)}); no load order can satisfy them", cycle))
    return out


def ops_cycle(refs: dict) -> list[str] | None:
    """The first cycle in the layer dependency graph (`refs`: layer id -> ids its ops name) as [a, b, ..., a], or None."""
    state: dict[str, int] = {}
    path: list[str] = []

    def visit(n: str):
        state[n] = 1
        path.append(n)
        for m in refs.get(n, []):
            if m not in refs:
                continue
            if state.get(m) == 1:
                return path[path.index(m):] + [m]
            if state.get(m) is None:
                c = visit(m)
                if c:
                    return c
        path.pop()
        state[n] = 2
        return None

    for n in refs:
        if state.get(n) is None:
            c = visit(n)
            if c:
                return c
    return None


def worst(findings: list[dict]) -> int:
    return gc.EXIT_LINT if any(f["severity"] == "BLOCK" for f in findings) else gc.EXIT_OK


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__)
        return gc.EXIT_USAGE
    path = Path(args[0])
    spec = gc.load_mapspec(path)
    f = lint_spec(spec)
    print(json.dumps({"spec": str(path), "findings": f}, indent=2))
    return worst(f)


if __name__ == "__main__":
    sys.exit(main())
