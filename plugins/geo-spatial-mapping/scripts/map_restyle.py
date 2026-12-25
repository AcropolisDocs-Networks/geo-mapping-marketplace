#!/usr/bin/env python3
"""map-restyle: change an existing MapSpec in small, checked steps, then lint and (optionally) rebuild.

    map_restyle.py --spec map.yaml [--off legend ...] [--on north_arrow ...] [--template NAME] [--pack ID]
                   [--palette LAYER:NAME[:reverse]] [--classify LAYER:METHOD[:K]] [--brand SLUG]
                   [--basemap none|bundled] [--context auto|none|roads|urban|water|full|terrain] [--names on|off|capitals|major|all]
                   [--terrain on|off|contours]
                   [--title TEXT] [--subtitle TEXT] [--position ELEMENT:CORNER]
                   [--classes-method LAYER:log|head_tail[:K]] [--bivariate LAYER:XFIELD:YFIELD[:2|3]] [--patterns LAYER:auto|on|off]
                   [--set dotted.path=YAML] [--asked "THE PERSON'S WORDS"] [--undo] [--build OUT_DIR [--formats svg,pdf,png]]

5.24.0 (spec one-contract W9; audits BLD-07, SK-01): a change that moves a standing default (data/policy.yaml: the theme, an element
turned off, a palette) is written into the MapSpec's `asks:` with the person's words (--asked), so the road's next build keeps it: an
unexplained default is put back by `gmap.py build`. On a MapSpec that belongs to a job such a change is refused without --asked. `--build`
builds through build_map.build with the job's rules and leaves the builder's own result record beside the files.

Every change is validated before anything is written; the previous spec is kept beside it as `<spec>.prev` (one step of undo).
Nothing here picks colors: palettes are named roles resolved from the brand tokens when the map is built. Comments in the
YAML file are not preserved (the file is rewritten from its data), so the .prev copy is the place to look for them.
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402
import mapspec_lint as ml  # noqa: E402
import spec_gate  # noqa: E402

METHODS = {"quantile", "equal_interval", "pretty", "geometric", "jenks", "std_dev", "manual", "categorical", "log", "head_tail",
           "equal_count", "rounded", "nice"}      # equal_count = quantile; rounded / nice = pretty (see classify.ALIASES)
CONTEXT_PRESETS = ("auto", "none", "roads", "urban", "water", "full", "terrain")   # the bundled context pack under the data (map_plan.CONTEXT_PRESETS)
NAMES_CHOICES = ("on", "off", "auto", "capitals", "major", "all")           # place names: the toggle, or the tier (names.places)
TERRAIN_CHOICES = ("on", "off", "contours")                                  # relief under the map (M12): on, off, or on with contours


class RestyleError(Exception):
    pass


def _suggest(word: str, options) -> str:
    m = difflib.get_close_matches(word, sorted(options), n=1)
    return f" (did you mean '{m[0]}'?)" if m else ""


def _layer(spec: dict, lid: str) -> dict:
    for l in spec.get("layers", []):
        if l.get("id") == lid:
            return l
    ids = [l.get("id") for l in spec.get("layers", [])]
    raise RestyleError(f"no layer '{lid}'; the layers are {', '.join(map(str, ids))}")


def _element(spec: dict, name: str) -> dict:
    if name not in ml.ELEMENTS:
        raise RestyleError(f"unknown element '{name}'{_suggest(name, ml.ELEMENTS)}; elements are {', '.join(sorted(ml.ELEMENTS))}")
    el = spec.setdefault("elements", {}).setdefault(name, {})
    el.setdefault("on", True)                      # the MapSpec schema requires `on` on every element entry
    return el


def set_path(spec: dict, dotted: str, value):
    """Set a dotted path such as elements.legend.columns or layers.counties.legend.title (a list segment is matched by its id); a null value
    removes the key."""
    parts = dotted.split(".")
    cur = spec
    for i, p in enumerate(parts[:-1]):
        if isinstance(cur, list):
            hit = [x for x in cur if isinstance(x, dict) and x.get("id") == p]
            if not hit:
                raise RestyleError(f"'{p}' is not an id in {'.'.join(parts[:i])}")
            cur = hit[0]
        else:
            if p not in cur or cur[p] is None:
                cur[p] = {}
            cur = cur[p]
    if isinstance(cur, list):
        raise RestyleError(f"'{dotted}' ends at a list; name an item by its id")
    if value is None:                                     # 0.22.0: --set path=null takes the key out (a block switched off, e.g. a highlight)
        cur.pop(parts[-1], None)
        return
    cur[parts[-1]] = value
    if len(parts) >= 3 and parts[0] == "elements":
        spec["elements"][parts[1]].setdefault("on", True)


def apply(spec: dict, a, manifest: dict) -> tuple[dict, list[str]]:
    """Return (new spec, plain-language list of changes). Raises RestyleError before anything is written."""
    s = copy.deepcopy(spec)
    done: list[str] = []
    for name in a.off or []:
        _element(s, name)["on"] = False
        done.append(f"{name} off")
    for name in a.on or []:
        _element(s, name)["on"] = True
        done.append(f"{name} on")
    if getattr(a, "pack", None):                     # 1.4.0 (R2-PACK): a new pack is a new build of the whole map from its kept data
        import map_style
        known = [x["id"] for x in map_style.list_packs()] or ["default"]
        if a.pack not in known:
            raise RestyleError(f"no style pack '{a.pack}'{_suggest(a.pack, known)}; the packs are {', '.join(known)}")
        st_ = s.setdefault("style", {}) if isinstance(s.get("style"), dict) else s.setdefault("style", {})
        old_pack = st_.get("pack") or "default"
        if a.pack == "default":
            st_.pop("pack", None)
        else:
            st_["pack"] = a.pack
        if not st_:
            s.pop("style", None)
        done.append(f"style pack {old_pack} -> {a.pack} (the map is built again from its data: plan, colours, labels, legend, layout and every output)")
    if a.template:
        import layout as lo
        try:
            cs = lo.custom_size(a.template)                  # custom:500x700 is a custom sheet in mm (M16)
        except lo.LayoutError as ex:
            raise RestyleError(str(ex))
        if cs is not None:
            probs = lo.custom_problems(*cs)
            if probs:
                raise RestyleError("; ".join(probs))
            s["template"] = {"custom": {"w_mm": cs[0], "h_mm": cs[1]}}
            done.append(f"template custom {cs[0]:g} x {cs[1]:g} mm (scaled from {lo.nearest_template(*cs)})")
        elif a.template not in ml.template_names():
            raise RestyleError(f"no template '{a.template}'{_suggest(a.template, ml.template_names())}; templates are {', '.join(ml.template_names())}, or custom:WIDTHxHEIGHT in mm")
        else:
            s["template"] = a.template
            done.append(f"template {a.template}")
    for item in a.palette or []:
        lid, _, rest = item.partition(":")
        name, _, flag = rest.partition(":")
        if name not in ml.PALETTES:
            raise RestyleError(f"palette '{name}' is not one of {', '.join(sorted(ml.PALETTES))}{_suggest(name, ml.PALETTES)}")
        pal = {"name": name}
        if flag:
            if flag != "reverse":
                raise RestyleError(f"unknown palette flag '{flag}'; only 'reverse' is understood")
            pal["reverse"] = True
        _layer(s, lid)["palette"] = pal
        done.append(f"{lid}: palette {name}" + (" reversed" if flag else ""))
    for item in a.classify or []:
        parts = item.split(":")
        if len(parts) < 2:
            raise RestyleError("--classify needs LAYER:METHOD[:K[:ROUNDING]] (ROUNDING is nice, none or a number)")
        lid, method = parts[0], parts[1]
        if method not in METHODS:
            raise RestyleError(f"unknown method '{method}'{_suggest(method, METHODS)}; methods are {', '.join(sorted(METHODS))}")
        c = {"method": method}
        if len(parts) > 2:
            try:
                c["classes"] = int(parts[2])
            except ValueError:
                raise RestyleError(f"the class count '{parts[2]}' is not a whole number") from None
        if len(parts) > 3:
            r = parts[3]
            if r in ("nice", "none"):
                c["rounding"] = r
            else:
                try:
                    c["rounding"] = float(r)
                except ValueError:
                    raise RestyleError(f"rounding '{r}' is not nice, none or a number") from None
        old = _layer(s, lid).get("classification") or {}
        _layer(s, lid)["classification"] = {**{k: v for k, v in old.items() if k not in ("method", "classes", "breaks", "rounding")}, **c}
        done.append(f"{lid}: {method}" + (f", {c['classes']} classes" if "classes" in c else ""))
    if a.brand:
        here = gc.available_brands(manifest)              # 1.7.0: the shipped brand and the packs this person added
        if a.brand not in here:
            raise RestyleError(f"there is no brand '{a.brand}' here; the brands are {', '.join(here)} (add your own with the brand command)")
        s["brand"] = a.brand
        done.append(f"brand {a.brand}")
    if a.basemap:
        if a.basemap not in ("none", "bundled"):
            raise RestyleError("the basemap is 'none' or 'bundled' in this release; tile providers arrive with the web map milestone")
        s.setdefault("basemap", {})["provider"] = a.basemap
        done.append(f"basemap {a.basemap}")
    if a.title is not None:
        _element(s, "title").update({"on": True, "text": a.title})
        done.append("title text")
    if a.subtitle is not None:
        _element(s, "title").update({"on": True, "subtitle": a.subtitle})
        done.append("subtitle")
    if getattr(a, "theme", None):
        s["theme"] = a.theme
        done.append(f"theme {a.theme}")
    if getattr(a, "context", None):
        if a.context not in CONTEXT_PRESETS:
            raise RestyleError(f"context '{a.context}' is not one of {', '.join(CONTEXT_PRESETS)}{_suggest(a.context, CONTEXT_PRESETS)}")
        s.setdefault("context", {})["preset"] = a.context
        s["context"]["on"] = a.context != "none"
        done.append(f"context {a.context}")
    if getattr(a, "names", None):
        if a.names not in NAMES_CHOICES:
            raise RestyleError(f"names '{a.names}' is not one of {', '.join(NAMES_CHOICES)}{_suggest(a.names, NAMES_CHOICES)}")
        n = s.setdefault("names", {})
        if a.names in ("on", "off"):
            n["on"] = a.names == "on"
        else:
            n["on"], n["places"] = True, a.names
        done.append(f"names {a.names}")
    if getattr(a, "terrain", None):
        if a.terrain not in TERRAIN_CHOICES:
            raise RestyleError(f"terrain '{a.terrain}' is not one of {', '.join(TERRAIN_CHOICES)}{_suggest(a.terrain, TERRAIN_CHOICES)}")
        t = s.setdefault("terrain", {})
        t["on"] = a.terrain != "off"
        if a.terrain == "contours":
            t.setdefault("contours", {})["on"] = True
        elif a.terrain == "off" and isinstance(t.get("contours"), dict):
            t["contours"]["on"] = False
        el = (s.get("elements") or {}).get("terrain")
        if isinstance(el, dict):                           # the element toggle is the same switch; keep the two in step
            el["on"] = a.terrain != "off"
        done.append(f"terrain {a.terrain}" + (" (relief fetched for the window when the map is built: 3DEP in the US; give terrain.source a DEM file to fetch nothing)"
                                               if a.terrain != "off" and str(t.get("source") or "auto") in ("auto", "3dep", "terrarium", "copernicus") else ""))
    for item in a.position or []:
        name, _, pos = item.partition(":")
        if pos == "default":                               # back to the element's default corner
            _element(s, name).pop("position", None)
            done.append(f"{name} at its default corner")
            continue
        if pos not in ml.POSITIONS:
            raise RestyleError(f"position '{pos}' is not one of {', '.join(sorted(ml.POSITIONS))}{_suggest(pos, ml.POSITIONS)}")
        _element(s, name)["position"] = pos
        done.append(f"{name} at {pos}")
    for item in getattr(a, "classes_method", None) or []:          # --classes-method LAYER:log|head_tail[:K] (M15), the same as --classify
        parts = item.split(":")
        if len(parts) < 2 or parts[1] not in METHODS:
            raise RestyleError(f"--classes-method needs LAYER:METHOD[:K] with METHOD one of {', '.join(sorted(METHODS))}")
        old = _layer(s, parts[0]).get("classification") or {}
        c = {"method": parts[1], **({"classes": int(parts[2])} if len(parts) > 2 and parts[2].isdigit() else {})}
        _layer(s, parts[0])["classification"] = {**{k: v for k, v in old.items() if k not in ("method", "classes", "breaks")}, **c}
        done.append(f"{parts[0]}: {parts[1].replace('_', '/')} classes" + (f", up to {c['classes']}" if parts[1] == "head_tail" and "classes" in c else
                                                                          (f", {c['classes']} classes" if "classes" in c else "")))
    for item in getattr(a, "bivariate", None) or []:               # --bivariate LAYER:XFIELD:YFIELD[:2|3] or LAYER:off (M15)
        parts = item.split(":")
        ly = _layer(s, parts[0])
        if len(parts) == 2 and parts[1] == "off":
            ly.pop("bivariate", None)
            done.append(f"{parts[0]}: bivariate off" + ("" if ly.get("value_field") else " (give it a value_field to shade one field)"))
            continue
        if len(parts) < 3:
            raise RestyleError("--bivariate needs LAYER:XFIELD:YFIELD[:CLASSES] (CLASSES 2 or 3), or LAYER:off")
        if ly.get("role") != "choropleth":
            raise RestyleError(f"layer '{parts[0]}' is {ly.get('role')}; a bivariate map is a choropleth of areas")
        bv = {"x": {"field": parts[1]}, "y": {"field": parts[2]}}
        if len(parts) > 3:
            if parts[3] not in ("2", "3"):
                raise RestyleError("the bivariate grid is 2 x 2 or 3 x 3")
            bv["classes"] = int(parts[3])
        ly["bivariate"] = bv
        ly.pop("classification", None)
        done.append(f"{parts[0]}: bivariate {parts[1]} (left to right) by {parts[2]} (bottom to top), {bv.get('classes', 3)} x {bv.get('classes', 3)}")
    for item in getattr(a, "patterns", None) or []:                # --patterns LAYER:auto|on|off (M15)
        lid, _, mode = item.partition(":")
        if mode not in ("auto", "on", "off"):
            raise RestyleError("--patterns needs LAYER:auto, LAYER:on or LAYER:off")
        ly = _layer(s, lid)
        val = {"auto": "auto", "on": True, "off": False}[mode]
        if ly.get("bivariate"):
            ly["bivariate"]["patterns"] = val
        else:
            ly.setdefault("classification", {})["patterns"] = val
        done.append(f"{lid}: hatch patterns {mode}")
    for item in a.set or []:
        import yaml
        k, eq, v = item.partition("=")
        if not eq:
            raise RestyleError("--set needs path=value")
        try:
            val = yaml.safe_load(v)
        except yaml.YAMLError:          # 0.17.0: a brand token such as @brand.categorical.1 is not valid YAML on its own; it is a string
            val = v.strip()
        if val is not None:                                    # 5.27.0 (IN-2): the same answer here as at gmap.py set
            val = spec_gate.settle(k, val)
            refused = spec_gate.refusal(k, val)
            if refused:
                raise RestyleError(refused)
        set_path(s, k, val)
        done.append(f"set {k}")
    return s, done


def defaults_moved(before: dict, after: dict) -> list[str]:
    """The standing defaults this change moves and nothing explains: the keys unexplained in `after` that were not, or had another value,
    in `before` (policy.deviations, the same table the road enforces)."""
    import policy

    def unexplained(spec):
        return {i["key"]: i["value"] for i in policy.deviations(spec)["items"] if i["box"] == "unexplained"}
    b, a = unexplained(before), unexplained(after)
    return [k for k, v in a.items() if k not in b or b[k] != v]


def write_asks(spec: dict, keys: list[str], words: str) -> None:
    """The person's words for `keys` in the MapSpec's asks (the list form `gmap.py set --asked` writes), so the rules count each as asked."""
    asks = spec.get("asks")
    if isinstance(asks, dict):
        for k in keys:
            asks[k] = words
        return
    spec["asks"] = (list(asks) if isinstance(asks, list) else []) + [{"set": k, "words": words} for k in keys]


def parser() -> argparse.ArgumentParser:
    """5.24.0 (W3, hooks R4; audit BLD-24): the command line on its own, so the pre-export hook reads a restyle's changes without running it."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--off", action="append")
    ap.add_argument("--on", action="append")
    ap.add_argument("--template")
    ap.add_argument("--pack", help="the style pack (default, antique, blueprint, classical, editorial, firefly, ink, monochrome, sketch, topographic, or one of yours): a full rebuild from the kept data")
    ap.add_argument("--palette", action="append")
    ap.add_argument("--classify", action="append")
    ap.add_argument("--brand")
    ap.add_argument("--basemap")
    ap.add_argument("--title")
    ap.add_argument("--subtitle")
    ap.add_argument("--position", action="append", help="NAME:CORNER, NAME:auto (may move off the data) or NAME:default")
    ap.add_argument("--theme", choices=["light", "dark"])
    ap.add_argument("--context", help="the bundled context pack under the data: auto, none, roads, urban, water or full")
    ap.add_argument("--names", help="place names: on, off, or the tier to show (auto, capitals, major, all)")
    ap.add_argument("--terrain", help="relief under the map: on, off, or contours (relief with contour lines)")
    ap.add_argument("--classes-method", action="append", help="LAYER:METHOD[:K]; log (log-spaced, values above zero) or head_tail (heavy tails) among the methods")
    ap.add_argument("--bivariate", action="append", help="LAYER:XFIELD:YFIELD[:2|3] shades two fields at once on a 3 x 3 (or 2 x 2) grid; LAYER:off undoes it")
    ap.add_argument("--patterns", action="append", help="LAYER:auto|on|off hatch patterns over the classes (auto: only when colours alone are too close)")
    ap.add_argument("--set", action="append")
    ap.add_argument("--undo", action="store_true")
    ap.add_argument("--asked", help="5.24.0: the person's own words for this change (\"make it dark\"); written into the MapSpec's asks: so the "
                                     "road's build keeps a changed default. Needed on a job's MapSpec when the change moves a default")
    ap.add_argument("--build", help="build the restyled map into this folder (through build_map, with the job's rules; its result record is "
                                    "written beside the files)")
    ap.add_argument("--formats")
    return ap


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    path = Path(a.spec)
    if not path.is_file():
        print(f"map_restyle: no such MapSpec: {path}", file=sys.stderr)
        return gc.EXIT_USAGE
    prev = path.with_name(path.name + ".prev")
    if a.undo:
        if not prev.is_file():
            print("map_restyle: nothing to undo", file=sys.stderr)
            return gc.EXIT_USAGE
        cur = path.read_text(encoding="utf-8")
        shutil.copyfile(prev, path)
        prev.write_text(cur, encoding="utf-8")
        print(json.dumps({"undone": True, "spec": str(path)}))
        return gc.EXIT_OK
    manifest = gc.build_manifest()
    spec = gc.load_mapspec(path)
    try:
        new, done = apply(spec, a, manifest)
    except RestyleError as e:
        print(f"map_restyle: {e}", file=sys.stderr)
        return gc.EXIT_USAGE
    if not done:
        print("map_restyle: no change asked for", file=sys.stderr)
        return gc.EXIT_USAGE
    # 5.24.0 (spec one-contract W9; audits BLD-07, SK-01): a restyle the road would undo. Each standing default the change moves is an ask
    # in the person's words; on a job's MapSpec a default is not moved without them (the road's next build would put it back unsaid)
    import job_link
    try:
        moved = defaults_moved(spec, new)
    except Exception:  # noqa: BLE001 - the rules cannot read this MapSpec: nothing is asked or refused here; the build says it
        moved = []
    job = job_link.job_for_spec(path)
    words = str(a.asked or "").strip()
    if moved and not words and job is not None:
        print(f"map_restyle: this MapSpec belongs to job {job.parent.name} and the change moves a standing default ({', '.join(moved)}); the road's "
              "next build would put it back. Run it again with --asked \"<the person's words>\" (what they asked for), so the change is kept",
              file=sys.stderr)
        return gc.EXIT_REFUSED
    asked_keys = []
    if moved and words:
        write_asks(new, moved, words)
        asked_keys = moved
    findings = ml.lint_spec(new)
    if any(f["severity"] == "BLOCK" for f in findings):
        print(json.dumps({"written": False, "changes": done, "findings": findings}, indent=2))
        return gc.EXIT_LINT
    shutil.copyfile(path, prev)
    path.write_text(gc.dump_mapspec(new), encoding="utf-8")
    out = {"written": True, "spec": str(path), "changes": done, "findings": findings, "undo": f"{Path(sys.argv[0]).name} --spec {path} --undo"}
    if asked_keys:
        out["asks"] = {"keys": asked_keys, "words": words}
    elif moved:
        out["notes"] = [f"{', '.join(moved)}: a standing default moved with no ask; a road build (gmap.py build) puts it back. Say the person's "
                        "words with --asked to keep it"]
    if job is not None:
        out["job"] = job.parent.name
    rc = gc.EXIT_OK
    if a.build:
        import build_map
        import map_plan as mp
        try:
            with job_link.job_rules(path):                 # a job's MapSpec is built as the job builds it (audit RM-06)
                res = build_map.build(str(path), a.build, a.formats.split(",") if a.formats else None)
        except mp.PlanError as ex:                         # audit BLD-17: one line and the plan's own exit code, never a traceback
            print(json.dumps(out, indent=2, default=str))
            print(f"map_restyle: the restyled MapSpec was written; its build stopped: {ex}", file=sys.stderr)
            return ex.code
        # audit BLD-24: what the build said of the map's words, its message and its deviations, and where its own record is
        out["build"] = {k: res.get(k) for k in ("files", "blocked", "findings", "deviations", "map_text", "story")}
        out["build"]["result_file"] = res.get("_result_path")
        import deliver                                     # audit RM-19: a build of a job's MapSpec beside the road tells the job, once
        out["build"]["job"] = deliver.link_job(res, "map_restyle")
        rc = gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK
    print(json.dumps(out, indent=2, default=str))
    if (out.get("build") or {}).get("result_file"):
        print(f"result file: {out['build']['result_file']}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
