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

# 5.24.0 (spec one-contract W9; audit PS-13): the MapSpec's words had three sources (the schema, hand lists here, and a regex gmap.py ran
# over this file), and a typo under elements.<name>. or classification. passed all three. The schema is the one source now: the element
# names, the corners and the layer keys are read from it, and a key the schema does not list where it lists the keys is MAP-SPEC-004 when
# it is a near miss of one it does (elements.legend.postion: did you mean position?).
_FALLBACK_ELEMENTS = {"title", "legend", "north_arrow", "scale_bar", "graticule", "neatline", "inset_map", "logo", "source_note", "attribution",
                      "date_stamp", "crs_note", "disclaimer", "confidentiality_banner", "trademark_line", "callouts", "figures", "section", "marks",
                      "detail", "data_table", "methods_page", "names", "context", "terrain", "frame", "strip"}


def mapspec_schema() -> dict:
    """The MapSpec schema (schemas/mapspec.schema.json), read once."""
    if "schema" not in _SCHEMA:
        try:
            _SCHEMA["schema"] = json.loads((gc.plugin_root() / "schemas" / "mapspec.schema.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - without the schema here the lists below fall back and the schema check says so
            _SCHEMA["schema"] = {}
    return _SCHEMA["schema"]


_SCHEMA: dict = {}
_S = mapspec_schema()
ELEMENTS = set(((_S.get("properties") or {}).get("elements") or {}).get("properties") or {}) or _FALLBACK_ELEMENTS
POSITIONS = set((((_S.get("$defs") or {}).get("corner") or {}).get("anyOf") or [{}])[0].get("enum") or
                ["upper-left", "upper-right", "lower-left", "lower-right", "auto"])      # auto: the layout may move it off the data
SCHEMA_LAYER_KEYS = set(((((_S.get("properties") or {}).get("layers") or {}).get("items") or {}).get("properties") or {}))
# 1.13.0 to 5.20.0 these were the layer keys the code reads that the schema did not list; 5.24.0: the schema lists them (qa, symbol,
# value_field, title, provenance, palette, popup, popup_fields, queryable, visible, layout, home_addresses_reviewed, texture, certainty,
# certainty_note, why), so nothing is kept here
LAYER_KEYS_OUTSIDE_SCHEMA: frozenset[str] = frozenset()
PALETTES = {"brand_sequential", "brand_diverging", "brand_categorical", "brand_neutral"}
PLACEHOLDER_MESSAGES = {"map", "a map", "title", "untitled", "todo", "tbd", "lorem ipsum", "test", "message", "my map", "new map"}
ROLES_NEEDING_VALUE = {"choropleth"}


LAYER_KEY_HINTS = {"note": "legend.note", "label": "legend.label",
                   "where": "filter: {column, in: [...]} (a file layer; source.where is for a library service layer)", "color": "symbol.color", "colour": "symbol.color", "size": "symbol.size", "width": "symbol.width",
                   "opacity": "symbol.opacity", "max_size": "symbol.max_size", "scale_with": "symbol.scale_with", "shape": "symbol.shape",
                   "breaks": "classification.breaks", "classes": "classification.classes", "method": "classification.method",
                   "labels": "a labels: entry at the top of the MapSpec (labels: [{layer, field}])", "emphasise": "emphasis", "highlights": "highlight"}


def _user_palette_known(name: str) -> bool:
    try:
        import map_plan as _mp
        return _mp._user_palette(name) is not None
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
        import jsonschema
        schema = mapspec_schema()
        if not schema:
            raise FileNotFoundError("schemas/mapspec.schema.json could not be read")
        for e in sorted(jsonschema.Draft202012Validator(schema).iter_errors(spec), key=lambda e: list(e.path)):
            where = "/".join(str(p) for p in e.path) or "(root)"
            msg = f"{where}: {e.message[:160]}"
            if e.validator == "additionalProperties" and isinstance(e.instance, dict):     # 5.24.0 (PS-13): name the key it was meant to be
                props = list((e.schema or {}).get("properties") or {})
                near = [f"'{k}': did you mean '{n[0]}'?" for k in e.instance if k not in props
                        for n in [_near_key(str(k), props)] if n]
                if near:
                    msg += "; " + "; ".join(near)
            if re.fullmatch(r"layers/\d+/source", where):           # 5.20.0 (audit A7): the refusal says what a valid source looks like
                msg += ("; a layer source is one of {type: file, path: f.gpkg} (a CSV of points adds x: lon, y: lat), {type: ref, id: ref.ENTRY}, "
                        "{type: service, ...}, {type: osm, tags: [...]}, {type: geocode, table: ...}, {type: h3, ...} or {cds: {job, variable}}")
            out.append(finding("MAP-SPEC-001", "BLOCK", msg, where))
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
    known_keys = set(((schema.get("properties") or {}).get("layers") or {}).get("items", {}).get("properties", {})) | LAYER_KEYS_OUTSIDE_SCHEMA
    for ly in layers:
        if not isinstance(ly, dict):
            continue
        for k in ly:                          # 011 (1.13.0): a setting at the wrong level is ignored without a word
            if isinstance(k, str) and not k.startswith("_") and k not in known_keys:
                hint = LAYER_KEY_HINTS.get(k) or next(iter(_near_key(k, known_keys)), None)    # 5.24.0 (PS-13): or the nearest layer key
                out.append(finding("MAP-SPEC-011", "WARN", f"layer '{ly.get('id')}': '{k}' is not a layer setting, so it is ignored"
                                   + (f"; did you mean {hint}?" if hint else ""), k))
        sym_ = ly.get("symbol") if isinstance(ly.get("symbol"), dict) else {}
        sw_ = sym_.get("stroke_width")
        if isinstance(sw_, (int, float)) and 0 < float(sw_) < 0.3:     # 015 (5.17.0): the units of an area's edge
            out.append(finding("MAP-SPEC-015", "INFO", f"layer '{ly.get('id')}': symbol.stroke_width {sw_:g} is in points (about "
                               f"{float(sw_) * 0.3528:.2f} mm, a hairline); a line's symbol.width is in mm. For an edge of {float(sw_):g} mm "
                               f"write about {float(sw_) / 0.3528:.1f}", sw_))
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
    # 004 element typos
    for key, val in (spec.get("elements") or {}).items():
        if key not in ELEMENTS:
            near = _nearest(key)
            out.append(finding("MAP-SPEC-004", "WARN", f"unknown element '{key}'" + (f"; did you mean '{near}'?" if near else ""), key))
        elif isinstance(val, dict) and val.get("position") and isinstance(val["position"], str) and val["position"] not in POSITIONS:
            out.append(finding("MAP-SPEC-004", "WARN", f"element '{key}': position '{val['position']}' is not one of {', '.join(sorted(POSITIONS))}", key))
    # 004 (5.24.0, PS-13) a key misspelt under any block whose keys the schema lists: elements.legend.postion, classification.clases
    for where, key, near in near_miss_keys(spec, schema):
        out.append(finding("MAP-SPEC-004", "WARN", f"{where}: '{key}' is not a key the builder reads there, so it is ignored"
                           + (f"; did you mean '{near}'?" if near else " (mapspec-reference lists the keys)"), f"{where}.{key}"))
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


def _ramp_sizes(spec: dict) -> dict | None:
    """The number of steps in the brand's categorical, sequential and neutral ramps for this MapSpec (its brand, style pack and theme),
    or None when the brand cannot be read here (the build then says why)."""
    try:
        import brandlib as bl
        import map_style
        r = bl.resolve(gc.build_manifest(), spec.get("brand"), None)
        pack = bl.load_pack(r["brand"])
        mode = {"light": "print", "dark": "screen"}.get(str(spec.get("theme") or "light"), "print")
        toks = map_style.mode_tokens(map_style.load(map_style.pack_of(spec)), pack["tokens"]["modes"], mode)
    except Exception:  # noqa: BLE001 - a brand or style pack that does not load is reported by the build, not here
        return None
    return {fam: len(toks.get(key) or []) for fam, key in RAMP_TOKENS.items()}


def _strings(x, path=""):
    if isinstance(x, str):
        yield path, x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from _strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _strings(v, f"{path}[{i}]")


def lint_brand_refs(spec: dict) -> list[dict]:
    """1.14.0: an @brand.categorical.N, .sequential.N or .neutral.N past the end of the brand's ramp is a
    BLOCK here (MAP-SPEC-012), before any data is read. 1.13 let it through the lint and the build stopped on it later."""
    refs = [(where, v, m) for where, v in _strings(spec) if (m := BRAND_RAMP_REF.match(v.strip()))]
    if not refs:
        return []
    sizes = _ramp_sizes(spec)
    if sizes is None:
        return []
    out = []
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


def _near_key(key: str, keys) -> list[str]:
    """The listed key a misspelt one was meant to be (a close spelling), or nothing."""
    import difflib
    return difflib.get_close_matches(key, sorted(str(k) for k in keys), n=1, cutoff=0.8)


def _resolve(node, schema: dict):
    """A schema node with its local $ref followed, and an object alternative of a oneOf or anyOf taken (highlight: auto or a block)."""
    for _ in range(4):
        if isinstance(node, dict) and isinstance(node.get("$ref"), str) and node["$ref"].startswith("#/"):
            cur = schema
            for part in node["$ref"][2:].split("/"):
                cur = (cur or {}).get(part) if isinstance(cur, dict) else None
            node = cur
            continue
        break
    if isinstance(node, dict) and not node.get("properties"):
        for alt in node.get("oneOf") or node.get("anyOf") or []:
            if isinstance(alt, dict) and alt.get("properties"):
                return alt
    return node


# 5.24.3 (run day 12, i036.43): keys other tools use for what the MapSpec calls otherwise: (the block they sit in, the MapSpec's key)
KEY_ALIASES = {"type": ("classification", "method"), "palette": ("classification", "the layer's own palette (layers.<id>.palette)"),
               "n": ("classification", "classes"), "k": ("classification", "classes"), "colours": ("classification", "colors"),
               "value": ("classification", "the layer's value_field"), "attribute": ("classification", "the layer's value_field")}


def near_miss_keys(spec, schema: dict) -> list[tuple[str, str, str]]:
    """5.24.0 (PS-13): (where, key, the key it was meant to be) for every key of the MapSpec, under a block whose keys the schema lists
    and leaves open, that is not one of them and is a close spelling of one. A closed block is the schema's own BLOCK (MAP-SPEC-001); a
    layer's own keys are MAP-SPEC-011; an unknown element is MAP-SPEC-004 above."""
    out: list[tuple[str, str, str]] = []

    def walk(val, node, where: str, depth: int, item_top: bool = False) -> None:
        node = _resolve(node, schema)
        if depth > 8 or not isinstance(node, dict):
            return
        if isinstance(val, list) and isinstance(node.get("items"), dict):
            for i, v in enumerate(val):
                name = f"layer '{v.get('id')}'" if where == "layers" and isinstance(v, dict) and v.get("id") else f"{where}/{i}"
                walk(v, node["items"], name, depth + 1, item_top=where == "layers")
            return
        if not isinstance(val, dict):
            return
        props = node.get("properties") or {}
        extra = node.get("additionalProperties")
        for k, v in val.items():
            k = str(k)
            if k in props:
                walk(v, props[k], f"{where}: {k}" if item_top else (f"{where}.{k}" if where else k), depth + 1)
            elif isinstance(extra, dict):
                continue                     # a key the block takes any of (an element not listed is MAP-SPEC-004 above)
            elif props and extra is not False and not item_top and not k.startswith("_"):
                near = _near_key(k, props)
                if near:
                    out.append((where, k, near[0]))
                elif k in KEY_ALIASES and where.endswith(KEY_ALIASES[k][0]):
                    out.append((where, k, KEY_ALIASES[k][1]))      # 5.24.3 (run day 12, i036.43): classification.type is method
                elif where.endswith("classification") and k not in ("why", "decimals", "integer_data"):     # a why: there is read (policy._why_of); an atlas writes its shared edges' decimals and integer_data
                    out.append((where, k, ""))                     # 5.24.3: an unknown key under classification is said, not passed

    if isinstance(spec, dict) and schema:
        walk(spec, schema, "", 0)
    return out


def _nearest(key: str) -> str | None:
    import difflib
    m = difflib.get_close_matches(key, sorted(ELEMENTS), n=1, cutoff=0.6)
    return m[0] if m else None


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
