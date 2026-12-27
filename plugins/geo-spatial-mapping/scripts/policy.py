#!/usr/bin/env python3
"""policy: the map plugin's standing rules as data, and the deviations table every build carries (4.2.0).

    policy.py show                  the fixed rules, the defaults and the free keys
    policy.py digest                the ten lines a map request gets once a session
    policy.py check MAPSPEC         the deviations of a MapSpec from the defaults, by box

The rules live in data/policy.yaml. A MapSpec that sets a default-class key to another value has deviated. A deviation is

    asked        the MapSpec's `asks:` names the key with the person's words:  asks: [{set: theme, words: "make it dark"}]
    intent       a named intent's bundle sets it (5.0.0)
    unexplained  neither

and a free-class key the MapSpec sets is counted as free. 4.2.0 reports and changes nothing: the table is in the build result
(`deviations`) and its one line in the digest. Standard library and PyYAML only; reaches no network.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

POLICY_FILE = HERE.parent / "data" / "policy.yaml"
_MISSING = object()
_CACHE: dict = {}


def load(path: Path | None = None) -> dict:
    p = Path(path or POLICY_FILE)
    key = str(p)
    if key not in _CACHE:
        import yaml
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        for d in doc.get("defaults") or []:
            d["keys"] = [_fix_key(k) for k in d.get("keys") or []]
        for d in doc.get("switches") or []:                # 5.24.0 (audit PS-07): a switch is read like a default with one key
            d["key"] = _fix_key(d.get("key"))
            d["keys"] = [d["key"]]
        _CACHE[key] = doc
    return _CACHE[key]


def _fix_key(k) -> str:
    return str(k)


def _norm_keys(obj):
    """A YAML 1.1 reader turns the bare key `on` into True; a MapSpec read without the plugin's loader is read as written here."""
    if isinstance(obj, dict):
        return {("on" if k is True else "off" if k is False else k): _norm_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_norm_keys(v) for v in obj]
    return obj


def lookup(spec: dict, path: str):
    cur = spec
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _same(v, default, same: list) -> bool:
    def n(x):
        if isinstance(x, str):
            s = x.strip().lower()
            return {"on": True, "yes": True, "true": True, "off": False, "no": False, "false": False, "none": "none"}.get(s, s)
        return x
    a = n(v)
    return a == n(default) or any(a == n(s) for s in same or [])


def asks_of(spec: dict) -> dict:
    """{key or default id: words} from the MapSpec's asks: a list of {set, words} (or a mapping key -> words)."""
    a = spec.get("asks")
    out: dict = {}
    if isinstance(a, dict):
        out = {str(k): str(v) for k, v in a.items()}
    elif isinstance(a, list):
        for it in a:
            if isinstance(it, dict) and it.get("set"):
                for k in (it["set"] if isinstance(it["set"], list) else [it["set"]]):
                    out[str(k)] = str(it.get("words") or "")
    return out


def repairs_of(spec: dict) -> dict:
    """5.20.0: {key: criterion} from the MapSpec's repairs: (gmap.py set --repair)."""
    return {str(r["set"]): str(r.get("criterion") or "") for r in spec.get("repairs") or [] if isinstance(r, dict) and r.get("set")}


def repair_of(key: str, spec: dict) -> str | None:
    """5.24.0 (spec one-contract W4; audit RUB-03): a repair made through a block lever (`style`, `basemap`, `layers.<id>.legend`) was
    matched by its exact key, so the next build put `style.look` back; the criterion of the repair recorded for this key or for a block
    above it, else None. A layer key is covered from `layers.<id>.<block>` down, never by `layers.<id>` alone."""
    reps = repairs_of(spec)
    if not reps:
        return None
    parts = key.split(".")
    least = 3 if parts[0] == "layers" else 1
    for n in range(len(parts), least - 1, -1):
        k = ".".join(parts[:n])
        if k in reps:
            return reps[k]
    return None


def lever_of(key: str, levers, layer: str | None = None) -> str | None:
    """5.24.0 (audit RUB-03): the lever a typed key is changed through: the key itself, or a block lever above it (`style` for
    `style.look`; `layers.legend` for a layer's `legend.title`, typed with gmap.py set --layer, so `layer` is that layer's id and the
    lever is the id-less `layers.<key>`). None when no lever in `levers` covers the key: the repair is refused."""
    lv = set(levers or [])
    parts = (["layers"] if layer else []) + key.split(".")
    least = 2 if parts[0] == "layers" else 1
    for n in range(len(parts), least - 1, -1):
        k = ".".join(parts[:n])
        if k in lv:
            return k
    return None


def _asked(d: dict, key: str, asks: dict) -> str | None:
    """The person's words for this deviation, or None. 5.24.0 (spec one-contract W4; audit PS-08): one ask that named a block
    (`set: elements`, `set: style`) explained every default under it; an ask explains the key it names, the default's id or another
    spelling of the same default, and an ask that names a block (`set: elements.legend`, `set: names`) explains only that block's own
    on/off."""
    names = [key, d["id"], *d["keys"]]
    names += [k[:-3] for k in d["keys"] if k.endswith(".on")]
    for k in names:
        if k in asks and asks[k].strip():
            return asks[k]
    return None


def _key_default(d: dict, key: str):
    """The default of one spelling of a default: its own word where the row gives one (`key_values`), else the row's value."""
    kv = d.get("key_values") or {}
    return kv[key] if key in kv else d.get("value")


def layer_deviations(spec: dict, pol: dict, asks: dict) -> list[dict]:
    """5.20.0 (audit A5): a data layer's defaults (policy.yaml layer_defaults): its classification method, class count and palette are chosen
    from the data unless the layer sets them. One that sets one is counted: asked (an ask names layers.<id>.<key> or the key), reason (the
    layer's `why:`), else unexplained."""
    out = []
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict):
            continue
        for d in pol.get("layer_defaults") or []:
            if ly.get("role") not in (d.get("roles") or [ly.get("role")]) or ly.get("role") in (d.get("not_roles") or []):
                continue
            v = lookup(ly, d["key"])
            if d["key"] == "palette" and isinstance(v, dict) and set(v) <= {"name"}:
                v = v.get("name", d.get("value"))           # 5.24.0 (audit PS-11): `palette: auto` is read as {name: auto}: the default, said by name
            if v is _MISSING or _same(v, d.get("value"), d.get("same") or []):
                continue
            if d["key"] == "legend.include" and (str(ly.get("emphasis") or "").lower() == "background" or ly.get("visible") is False):
                # 5.25.11 (run 17, issue o): a layer drawn as ground under the data (emphasis: background, a coast or a frame of
                # reference) or not drawn at all is not a data layer the key must name; leaving it out is the map maker's call, and the
                # build put it back as an unexplained default
                continue
            cl_ = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
            # 5.21.5 (run days 6 and 7 TODO, items 16, 19, 21): one rule for classes. Breaks are the map maker's call (policy `free`), so a
            # method and a count that follow given breaks are not deviations; categories say what the field is, not a choice of classes
            if d["key"] in ("classification.method", "classification.classes") and (cl_.get("breaks") or cl_.get("edges")):
                continue
            if d["key"] in ("classification.method", "classification.classes") and str(cl_.get("method") or "").lower() in ("categorical", "unique", "categories"):
                continue
            key = f"layers.{ly.get('id')}.{d['key']}"
            words = next((asks[k] for k in (key, d["key"], d["id"]) if k in asks and asks[k].strip()), None)
            rep = repair_of(key, spec)                      # 5.24.0 (audit RUB-03): or of a block above it (layers.<id>.legend)
            why = _why_of(ly, d["key"]) or (_nearest_first(ly) if d["key"] == "palette" else None)
            box, why = (("asked", words) if words is not None else ("repair", f"repair of {rep}") if rep else ("reason", why) if why
                        else ("set", "set by hand with gmap.py set") if set_by(spec, key) else ("unexplained", None))
            out.append({"id": d["id"], "key": key, "value": v, "default": d.get("value"), "box": box, "words": why, "says": d.get("says"), "layer": ly.get("id")})
    return out


def set_by(spec: dict, key: str) -> str | None:
    """5.27.0 (IN-5): who wrote this value, where the MapSpec says so (`set_by: {layers.roads.classification.method: set}`, written by
    gmap.py set). A value someone set is drawn as it was set and counted as set; only a value nobody owns up to is put back."""
    rec = spec.get("set_by") if isinstance(spec, dict) else None
    if not isinstance(rec, dict):
        return None
    parts = key.split(".")
    return next((str(rec[k]) for k in (".".join(parts[:n]) for n in range(len(parts), 0, -1)) if rec.get(k)), None)


TIME_TO = re.compile(r"(?i)(?:^|_)(?:minutes?|mins?|(?:travel|drive|walk|transit|ride)_?time|time_to|minutes_to)(?:_|$)")


def _nearest_first(ly: dict) -> str | None:
    """The reason a time to somewhere brings with it: less is nearer, so its one ramp turned round has the nearest class strongest, as
    compose draws travel-time bands."""
    pal = ly.get("palette")
    if not (isinstance(pal, dict) and pal.get("reverse") is True and set(pal) <= {"name", "reverse"}):
        return None
    if str(pal.get("name") or "auto") not in ("auto", "brand_sequential") or not TIME_TO.search(str(ly.get("value_field") or "")):
        return None
    return "a travel time: the nearest class is the strongest"


def _why_of(ly: dict, key: str) -> str | None:
    """A layer's reason for a key it changes: its own `why:`, or (5.24.3, run day 12, i035.63) the `why:` inside the block the key is in
    (`classification: {method: discrete, why: ...}`), which was ignored without a word."""
    w = str(ly.get("why") or "").strip()
    if w:
        return w
    blk = ly.get(key.split(".")[0]) if "." in key else None
    w = str(blk.get("why") or "").strip() if isinstance(blk, dict) else ""
    return w or None


def intent_sets(spec: dict) -> dict:
    """{key: value} a named intent sets (data/intents/<name>.yaml, 5.0.0); empty when the MapSpec names none or the file is not there.
    5.23.0 (cold read of the golden typographic map): a map whose names fill their areas (labels fit: area) is not given the keys the
    intent lists under `not_for_area_names` (the art intent's bare ground and no furniture): it keeps its template's."""
    doc = intent_doc((spec or {}).get("intent"))
    out = dict(doc.get("sets") or {})
    if doc.get("not_for_area_names") and any(isinstance(lb, dict) and lb.get("fit") == "area" for lb in (spec or {}).get("labels") or []):
        for k in doc["not_for_area_names"]:
            out.pop(k, None)
    return out


def deviations(spec: dict, policy: dict | None = None) -> dict:
    """The MapSpec against the defaults. -> {items: [{id, key, value, default, box, words, says}], counts, line, unexplained_lines}.
    5.24.0 (spec one-contract W4): every spelling of a default is checked (audit PS-04: the second spelling was never looked at once the
    first deviated, so it was never put back); a page's own spellings are among them (PS-02); a switch at one of its `at` values is a
    deviation (PS-07); a repair recorded for a block explains the keys under it (RUB-03)."""
    pol = policy or load()
    spec = _norm_keys(spec or {})
    asks = asks_of(spec)
    isets = intent_sets(spec)
    items = []

    def item(d, key, v, default):
        words = _asked(d, key, asks)
        rep = repair_of(key, spec) if words is None else None
        ival = next((isets[k] for k in d["keys"] if k in isets), _MISSING)
        if words is not None:
            box = "asked"
        elif rep is not None:
            box, words = "repair", f"repair of {rep}"
        elif ival is not _MISSING and _same(v, ival, []):
            box = "intent"                                  # the intent sets this default to this value, by this spelling or another
        elif set_by(spec, key):
            box = "set"
        else:
            box = "unexplained"
        return {"id": d["id"], "key": key, "value": v, "default": default, "box": box, "words": words, "says": d.get("says")}

    for d in pol.get("defaults") or []:
        for key in d["keys"]:
            v = lookup(spec, key)
            if v is _MISSING or isinstance(v, dict):        # a block is not a value (webmap.frame.brand: {show: ...} is read by its own key)
                continue
            if _same(v, _key_default(d, key), [d.get("value"), *(d.get("same") or [])]):
                continue
            items.append(item(d, key, v, _key_default(d, key)))
    for d in pol.get("switches") or []:
        v = lookup(spec, d["key"])
        if v is _MISSING or isinstance(v, dict) or not any(_same(v, o, []) for o in d.get("at") or []):
            continue
        items.append(item(d, d["key"], v, d.get("value", "auto")))
    items += layer_deviations(spec, pol, asks)
    # 5.24.2 (run days 10 and 11, items 28 and 31): an ask for a free choice ("TomTom base": basemap.provider) was recorded and the line
    # still said "asked 0"; a free key the person asked for is now counted as asked, beside the defaults they asked to change
    said = {i["key"] for i in items} | {i["id"] for i in items}
    for k, words in asks.items():
        if k in said or not str(words).strip():
            continue
        v = lookup(spec, k)
        # a block the person asked for (the extent) counts as asked; an ask for a block (elements, style) explains no default changed inside it
        if v is _MISSING or v == {} or (isinstance(v, dict) and any(i["key"].startswith(k + ".") for i in items)):
            continue
        items.append({"id": k, "key": k, "value": v, "default": "a free choice", "box": "asked", "words": words, "says": "a free choice"})
    taken = {i["key"] for i in items}
    dkeys = [k for d in pol.get("defaults") or [] for k in d["keys"]]
    free = sorted({f for f in pol.get("free") or [] if f not in taken and _sets_free(spec, f, dkeys)})
    counts = {b: sum(1 for i in items if i["box"] == b) for b in ("asked", "intent", "reason", "repair", "set", "unexplained")}
    counts["free"] = len(free)
    total = len(items)
    line = (f"deviations from the defaults: {total} (asked {counts['asked']}, intent {counts['intent']}, "
            + (f"reason {counts['reason']}, " if counts["reason"] else "") + (f"repair {counts['repair']}, " if counts["repair"] else "")
            + (f"set {counts['set']}, " if counts["set"] else "") + f"unexplained {counts['unexplained']}); "
            f"free choices: {counts['free']}")
    ul = [f"{i['key']}: {_show(i['value'])} was not asked for (the default is {_show(i['default'])}: {i['says']})" for i in items if i["box"] == "unexplained"]
    return {"policy_version": pol.get("policy_version"), "items": items, "free": free, "counts": counts, "line": line, "unexplained_lines": ul,
            "mode": mode()}


def deviates(key: str, value, spec: dict | None = None, policy: dict | None = None) -> dict | None:
    """5.24.0: the default (or switch) that writing `key: value` into a MapSpec would deviate from, else None: the one question
    `gmap.py set` asks before it wants the person's words. A value the MapSpec's intent sets is no deviation."""
    pol = policy or load()
    isets = intent_sets(spec or {})
    for d in pol.get("defaults") or []:
        if key in d["keys"] and not isinstance(value, dict):
            if _same(value, _key_default(d, key), [d.get("value"), *(d.get("same") or [])]):
                return None
            ival = next((isets[k] for k in d["keys"] if k in isets), _MISSING)
            return None if ival is not _MISSING and _same(value, ival, []) else d
    for d in pol.get("switches") or []:
        if key == d["key"] and any(_same(value, o, []) for o in d.get("at") or []):
            return None if key in isets and _same(value, isets[key], []) else d
    return None


# ---------------------------------------------------------------------------------------------------------------- 5.0.0: the road enforces
MODES = ("report", "enforce")


def default_of(key: str, policy: dict | None = None):
    """The standing default's value for one MapSpec key (elements.logo.position -> lower-left), or None when no default names the key.
    One place for every drawing surface to ask (a map, a sheet, a page), so a default cannot differ between them.
    5.24.0 (spec one-contract W4; audits PS-09, PS-12, PS-23): also a switch's key (names.places -> auto), a data layer's default
    (classification.method or layers.classification.method -> auto) and the values the code draws with when nothing is written
    (policy.yaml `values`: extent.padding_pct -> 5, webmap.frame.panel.side -> left, video.fps -> 25), so a script asks here
    in place of writing the literal again. A block comes back as a copy (see table)."""
    pol = policy or load()
    for d in pol.get("defaults") or []:
        if key in (d.get("keys") or []):
            return _key_default(d, key)
    for d in pol.get("switches") or []:
        if key == d.get("key"):
            return d.get("value", "auto")
    bare = key[len("layers."):] if key.startswith("layers.") else key
    for d in pol.get("layer_defaults") or []:
        if bare == d.get("key"):
            return d.get("value")
    v = lookup(pol.get("values") or {}, key)
    if v is _MISSING:
        return None
    import copy
    return copy.deepcopy(v)


def table(name: str, policy: dict | None = None) -> dict:
    """5.24.0: one block of policy.yaml `values` as a fresh mapping (webmap.controls, webmap.frame, video), {} when it is not there."""
    v = default_of(name, policy)
    return v if isinstance(v, dict) else {}


def counted(key: str, policy: dict | None = None) -> bool:
    """5.24.0 (spec one-contract W4): whether the deviations table counts an ask that names this key: a standing default by any of its
    spellings or its id, a switch by its key or id, a data layer's default (bare, `layers.<key>` or `layers.<id>.<key>`) or its id. A
    value the code merely draws with (`values`: template, padding, a video's timing) is not counted: an ask for it is the person's choice
    said in the brief. gmap.py asks this, not default_of, since default_of also answers for `values`."""
    pol = policy or load()
    for d in list(pol.get("defaults") or []) + list(pol.get("switches") or []):
        if key == d.get("id") or key in (d.get("keys") or []):
            return True
    parts = key.split(".")
    names = {key, ".".join(parts[1:]), ".".join(parts[2:])} if parts[0] == "layers" else {key}     # layers.<key> or layers.<id>.<key>
    return any(key == d.get("id") or d.get("key") in names for d in pol.get("layer_defaults") or [])


def mode() -> str:
    """How the build treats an unexplained deviation. `enforce` (a build on the road: gmap sets GMAP_POLICY=enforce, and `policy: enforce` in
    ~/.geo-mapping/config.yaml makes it so everywhere): the default is drawn and the change is said in one line. `report` (a build run
    directly, a pipeline, an atlas page, a test): the table alone, as in 4.2.0."""
    import os
    v = (os.environ.get("GMAP_POLICY") or "").strip().lower()
    if v not in MODES:
        try:
            import yaml
            home = os.environ.get("GEO_MAPPING_HOME")
            cp = (Path(home) if home else Path.home() / ".geo-mapping") / "config.yaml"
            v = str((yaml.safe_load(cp.read_text(encoding="utf-8")) or {}).get("policy") or "").strip().lower() if cp.is_file() else ""
        except Exception:  # noqa: BLE001
            v = ""
    return v if v in MODES else "report"


def _unset(spec: dict, path: str) -> None:
    parts = path.split(".")
    cur = spec
    for part in parts[:-1]:
        cur = cur.get(part) if isinstance(cur, dict) else None
        if not isinstance(cur, dict):
            return
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)
        for alias, real in ((True, "on"), (False, "off")):        # a plain YAML reader's key
            if parts[-1] == real:
                cur.pop(alias, None)


def _set(spec: dict, path: str, value) -> None:
    parts = path.split(".")
    cur = spec
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def apply_intent(spec: dict) -> list[str]:
    """Write a named intent's settings into a loaded MapSpec where the MapSpec itself says nothing (in memory; the file is not changed).
    -> the keys it set. The MapSpec's own value wins: it is then a deviation like any other."""
    done = []
    for key, value in intent_sets(spec).items():
        if lookup(spec, key) is _MISSING:
            _set(spec, key, value)
            done.append(key)
    return done


def enforce(spec: dict, policy: dict | None = None) -> list[dict]:
    """5.0.0 (decision D1): every unexplained deviation is put back to its default in the loaded MapSpec (in memory; the file is not
    changed). -> what was put back: [{key, value, default, says, line}]. A default the intent set, or one the person asked for, stays.
    5.24.0 (audit PS-04): every spelling that deviates is put back, not the first alone ("drawn as on" was said and it was drawn off)."""
    pol = policy or load()
    dev = deviations(spec, pol)
    isets = intent_sets(spec)
    first = {d["keys"][0]: d for d in pol.get("defaults") or [] if d.get("keys")}
    by_key = {k: d for d in pol.get("defaults") or [] for k in d["keys"]}
    out = []
    for i in dev["items"]:
        if i["box"] != "unexplained":
            continue
        if i.get("layer") is not None:                     # 5.20.0 (audit A5): a layer's data default goes back to auto
            ly = next((x for x in spec.get("layers") or [] if isinstance(x, dict) and x.get("id") == i["layer"]), None)
            sub = i["key"].split(".", 2)[2]
            if sub == "classification.method" and str(i["value"]).lower() in ("categorical", "unique", "categories"):
                continue                                   # 5.20.1 (run day 3, item 8): categories say what the field is; auto crashed on text bands
            if ly is not None:
                if sub == "palette":
                    ly.pop("palette", None)
                else:
                    _set(ly, sub, "auto") if sub == "classification.method" else _unset(ly, sub)
            back = i.get("default") if i.get("default") is not None else "auto"
            out.append({"key": i["key"], "value": i["value"], "default": back, "says": i["says"],
                        "line": f"{i['key']}: {_show(i['value'])} was not asked for and has no reason (why:); drawn as {_show(back)} ({i['says']})"})
            continue
        d = by_key.get(i["key"]) or {}
        ival = next((isets[k] for k in d.get("keys") or [i["key"]] if k in isets), _MISSING)
        if i["key"] in isets:
            _set(spec, i["key"], isets[i["key"]])
            back = isets[i["key"]]
        else:
            _unset(spec, i["key"])
            back = ival if ival is not _MISSING else i["default"]      # the intent's value stands, written by its own spelling
        if i["key"] in first and i["key"].startswith("elements.") and i["key"].endswith(".on") and i["key"] not in isets:
            _set(spec, i["key"], True if back in (True, "auto") else back)       # an element block needs its `on`
        out.append({"key": i["key"], "value": i["value"], "default": back, "says": i["says"],
                    "line": f"{i['key']}: {_show(i['value'])} was not asked for; drawn as {_show(back)} ({i['says']})"})
    return out


# 5.24.0 (spec one-contract W4; audits BLD-12, RM-08, RM-09): a slide's picture, a detail inset, a story chapter's picture and an events
# plan were planned with no rules at all, because each builder had to remember the call. map_plan.prepare now makes it for every plan
# (for_plan below), on the MapSpec as its file has it and BEFORE the builder's own edit: what a builder then changes for its medium (a
# slide's picture without the title, a tour stop without its furniture) is the builder's, never a deviation to put back. A builder that
# calls on_build itself inside its edit (build_map's wrapper, the tour's first plan) is handed the same record: nothing is applied twice.
_PLANNED: dict = {}                # id(spec) -> (spec, record), only while prepare runs the builder's edit on that loaded MapSpec


def for_plan(spec: dict) -> dict:
    """The standing rules on a MapSpec map_plan.prepare has just loaded. -> the record ({intent, dev, applies, reverted}); it stays the
    answer of on_build for this loaded MapSpec until end_plan."""
    _PLANNED.pop(id(spec), None)
    try:
        pol = on_build(spec)
    except Exception as ex:  # noqa: BLE001 - the rules never stop a build: its ledger says they crashed (MAP-RUN-005), as build_map's own call did
        pol = {"intent": [], "dev": None, "applies": [], "reverted": [], "error": type(ex).__name__}
    _PLANNED[id(spec)] = (spec, pol)
    return pol


def end_plan(spec: dict) -> None:
    _PLANNED.pop(id(spec), None)


def on_build(spec: dict, into: dict | None = None) -> dict:
    """5.20.0 (run day 2, platform item 2): the standing rules on one loaded MapSpec, the same for every kind of build: a print map
    (build_map), a web page (webmap.build_page), each panel of a sheet and each page of an atlas. A named intent's settings are written where
    the MapSpec says nothing, the deviations table is taken, and in enforce mode every unexplained deviation is put back.
    -> {intent, dev, applies, reverted} (into `into` when given, so a spec_edit closure can hand it back).
    5.24.0: called on a MapSpec map_plan.prepare already ran the rules on (see for_plan), it hands that record back unchanged."""
    pol = into if into is not None else {}
    done = _PLANNED.get(id(spec))
    if done is not None and done[0] is spec:
        pol.update(done[1])
        return pol
    try:
        pol["intent"] = apply_intent(spec)
        pol["dev"] = deviations(spec)
        pol["applies"] = applicability(spec)
        pol["reverted"] = enforce(spec) if mode() == "enforce" else []
    except Exception as ex:  # noqa: BLE001 - the rules never stop a build they cannot read
        pol["error"] = type(ex).__name__
    return pol


def findings_of(pol: dict | None, prefix: str = "") -> list[dict]:
    """5.24.0: the rules' own findings from a record (a plan's `policy`): one MAP-POL-001 INFO per default put back, in the words the
    road prints. For a builder that plans without build_map (a slide's picture, a net, an events plan) and has to say what was put back."""
    out = []
    for r in (pol or {}).get("reverted") or []:
        out.append({"id": "MAP-POL-001", "severity": "INFO", "message": f"{prefix}{r['line']}",
                    "detail": {"key": r["key"], "asked_for": r["value"], "drawn": r["default"]}})
    return out


def outcome_of(spec: dict) -> tuple[str | None, str | None]:
    """5.24.0 (spec one-contract W8; audit PS-19): the outcome a map is built for and where it came from: (`outcome`, "stated") when the
    MapSpec writes it, (the intent's, "intent") when it names an intent and no outcome, else (None, None). The build (applicability) and
    the evaluator read this one function, so a map with only an intent is not built as `evoke` and graded as `locate`."""
    spec = spec or {}
    if spec.get("outcome"):
        return str(spec["outcome"]), "stated"
    io = intent_doc(spec.get("intent")).get("outcome")
    return (str(io), "intent") if io else (None, None)


def _applicability_doc() -> dict:
    import yaml
    try:
        return yaml.safe_load((HERE.parent / "data" / "applicability.yaml").read_text(encoding="utf-8")) or {}
    except OSError:
        return {}


def applicability(spec: dict) -> dict:
    """What does not apply to this map (data/applicability.yaml by `outcome`, plus the intent's own `checks_off`).
    -> {outcome, outcome_source, intent, checks_off: set, readings_off: set}. 5.24.0 (audit PS-19): the outcome is outcome_of's, and
    `outcome_source` says whether the MapSpec stated it or the intent gave it."""
    spec = spec or {}
    outcome, source = outcome_of(spec)
    out = {"outcome": outcome, "outcome_source": source, "intent": spec.get("intent"), "checks_off": set(), "readings_off": set()}
    row = (_applicability_doc().get("outcomes") or {}).get(str(outcome or "")) or {}
    out["checks_off"] |= set(row.get("checks_off") or [])
    out["readings_off"] |= set(row.get("readings_off") or [])
    out["checks_off"] |= set(intent_doc(spec.get("intent")).get("checks_off") or [])
    return out


# 5.24.0 (spec one-contract W2; audit PS-20): `readings_off` hid a reading's line while the same value was still flagged, because the
# flags are keyed by the measured value and the table by the reading's name. The reading each measured value belongs to:
READING_OF_VALUE = {"first_look_share": "first_look", "attention_on_data": "data_share", "data_share": "data_share", "min_pt": "smallest_text",
                    "below_6pt": "smallest_text", "min_contrast": "contrast", "key_min_contrast": "contrast", "furniture_cover": "furniture",
                    "congestion_mean": "clutter", "congestion_p90": "clutter", "edge_sides": "edge", "thumbnail_overlap": "thumbnail",
                    "legend_de": "legend", "legend_de_deutan": "legend"}


def readings_off(spec: dict) -> set:
    """The names of the readings that do not apply to this map (applicability.yaml `readings_off` for its outcome)."""
    return set(applicability(spec)["readings_off"])


def reading_values_off(spec: dict) -> set:
    """The measured values (the keys of a record's `readings.values`: min_pt, legend_de_deutan ...) whose reading does not apply to this
    map, so a flag is not raised on a value whose line is not shown."""
    off = readings_off(spec)
    return {k for k, name in READING_OF_VALUE.items() if name in off}


def levers(components: list[str], policy: dict | None = None) -> list[str]:
    """5.20.0 (the quality contract): the MapSpec keys a repair may change for these parts of the tool, in order, without repeats."""
    lv = (policy or load()).get("levers") or {}
    return list(dict.fromkeys(k for c in components for k in lv.get(c) or []))


def serving(criterion: str, policy: dict | None = None) -> list[dict]:
    """5.20.0: the defaults (map-wide and per layer) that are there for a criterion (their `serves:`), for the exhausted statement."""
    pol = policy or load()
    return [d for d in list(pol.get("defaults") or []) + list(pol.get("switches") or []) + list(pol.get("layer_defaults") or [])
            if criterion in (d.get("serves") or [])]


SUPPLIED_KEYS = {"title": "elements.title.text", "subtitle": "elements.title.subtitle"}     # the person's own text, by the key that holds it


def held(key: str, spec: dict, supplied: list[str] | None = None, value=_MISSING) -> str | None:
    """Why a repair may not change this key: the person's ask (their words), or text they supplied. None when it is free to change.
    5.24.0 (audit PS-10): the person's subtitle is elements.title.subtitle (it was held against elements.subtitle.text, a key that does
    not exist). (audit RUB-03) `value`: what the repair would write; when it is a whole block, a key under it that is asked for or is
    the person's own text holds the block too, so a block repair never writes over it."""
    asks = asks_of(spec)
    bare = key[len("layers."):] if key.startswith("layers.") else key
    for k in (key, bare, bare.split(".")[0], key.rsplit(".", 1)[0]):
        if k in asks and asks[k].strip():
            return f'asked: "{asks[k]}"'
    for t in supplied or []:
        if key == SUPPLIED_KEYS.get(t, f"elements.{t}.text"):
            return f"the {t} is the person's own text"
    if isinstance(value, dict):
        for k, w in asks.items():
            if k.startswith(key + ".") and w.strip():
                return f'asked: "{w}" ({k})'
        for t in supplied or []:
            if SUPPLIED_KEYS.get(t, f"elements.{t}.text").startswith(key + "."):
                return f"the {t} is the person's own text"
    return None


def intents() -> list[dict]:
    import yaml
    d = HERE.parent / "data" / "intents"
    return [yaml.safe_load(p.read_text(encoding="utf-8")) or {} for p in sorted(d.glob("*.yaml"))] if d.is_dir() else []


def intent_doc(name) -> dict:
    if not isinstance(name, str) or not name:
        return {}
    p = HERE.parent / "data" / "intents" / f"{name}.yaml"
    if not p.is_file():
        return {}
    import yaml
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def _leaves(obj, prefix: str):
    if isinstance(obj, dict) and obj:
        for k, v in obj.items():
            yield from _leaves(v, f"{prefix}.{k}")
    else:
        yield prefix


def _sets_free(spec: dict, f: str, default_keys=()) -> bool:
    v = lookup(spec, f)
    if v is not _MISSING:
        # 5.24.0: a block that holds standing defaults too (webmap.controls with logo) is a free choice only for what else it sets
        under = [k for k in default_keys if k.startswith(f + ".")]
        if under and isinstance(v, dict):
            return any(not any(lf == k or lf.startswith(k + ".") or k.startswith(lf + ".") for k in under) for lf in _leaves(v, f))
        return True
    head = f.split(".")[0]
    if head in ("classification", "symbol", "palette"):
        tail = f.split(".", 1)[1] if "." in f else None
        for ly in spec.get("layers") or []:
            if isinstance(ly, dict) and head in ly and (tail is None or (isinstance(ly[head], dict) and tail in ly[head])):
                return True
    return False


def _show(v) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    return str(v)


def digest(policy: dict | None = None) -> list[str]:
    return [str(x) for x in ((policy or load()).get("digest") or [])][:12]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("op", choices=["show", "digest", "check", "intents"])
    ap.add_argument("spec", nargs="?")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    pol = load()
    if a.op == "digest":
        print("\n".join(digest(pol)))
        return 0
    if a.op == "intents":
        for d in intents():
            print(f"{d.get('intent'):<11} for: {d.get('outcome'):<9} {d.get('says')}")
        return 0
    if a.op == "show":
        if a.json:
            print(json.dumps(pol, indent=2, default=str))
            return 0
        print("Fixed (never changed):")
        for r in pol.get("fixed") or []:
            print(f"  {r['id']}: {r['says']}")
        print("Defaults (changed only when the person asks):")
        for d in pol.get("defaults") or []:
            print(f"  {d['keys'][0]} = {_show(d.get('value'))}: {d['says']}")
        for d in pol.get("switches") or []:
            print(f"  {d['key']} (not {', '.join(_show(o) for o in d.get('at') or [])}): {d['says']}")
        print("Free (the map maker's call): " + ", ".join(pol.get("free") or []))
        return 0
    if not a.spec:
        print("check needs a MapSpec file", file=sys.stderr)
        return 2
    import gmap_common as gc
    try:
        spec = gc.load_mapspec(Path(a.spec))
    except Exception as ex:  # noqa: BLE001
        print(f"policy: {a.spec} cannot be read: {str(ex).splitlines()[0][:200]}", file=sys.stderr)
        return 2
    dev = deviations(spec, pol)
    if a.json:
        print(json.dumps(dev, indent=2, default=str))
        return 0
    print(dev["line"])
    for i in dev["items"]:
        print(f"  {i['box']:<11} {i['key']} = {_show(i['value'])}" + (f"  (\"{i['words']}\")" if i["words"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
