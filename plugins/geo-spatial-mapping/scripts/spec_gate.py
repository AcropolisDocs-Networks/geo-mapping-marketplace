"""spec_gate: the one check of what is written into a MapSpec (5.27.0; specification 5.4, IN-1 to IN-3).

The schema (schemas/mapspec.schema.json) lists every key the build reads; a block is closed, or says in `x-open` why it is not. Every door asks
here: `brief --ask`, `set`, `compose`, `check`, `draft` and `build` (through the spec lint). The same value gets the same answer at each of them,
and a key or a value that is refused is refused in words: the nearest valid name, or the right place for a key that belongs elsewhere
(data/moved-keys.yaml).

    whole(spec)               -> [{at, key, message}]   everything the schema refuses in one MapSpec
    refusal(path, value)      -> str | None             why `set path=value` cannot be written (None: it can)
    settle(path, value)       -> value                  the value as the schema spells it (a choice written in another case)
    known(path)               -> bool                   whether the build reads a key at this dotted path (layers.<key>: a layer's own)
    paths()                   -> [(path, node)]         every path the schema lists (the property test walks them)
"""
from __future__ import annotations

import difflib
import functools
import json
import re
import sys
from pathlib import Path

import gmap_common as gc

# what `anyOf` and its like add to a node; a condition (`if`) tests a value and names no key of its own
_BRANCHES = ("anyOf", "oneOf", "allOf")
_MAX_MESSAGE = 200


@functools.lru_cache(maxsize=1)
def schema() -> dict:
    return json.loads((gc.plugin_root() / "schemas" / "mapspec.schema.json").read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _tables() -> dict:
    import yaml
    return yaml.safe_load((gc.plugin_root() / "data" / "moved-keys.yaml").read_text(encoding="utf-8")) or {}


def moved() -> dict:
    """{where a key was written: where it belongs}, and the words for it (data/moved-keys.yaml)."""
    return _tables().get("moved") or {}


def plain() -> dict:
    """{a block: the one of its keys a plain value written for the block means}: crs=EPSG:3035 is crs.display (data/moved-keys.yaml)."""
    return _tables().get("plain") or {}


def _resolve(node, root=None) -> dict:
    root = root or schema()
    for _ in range(20):
        if not (isinstance(node, dict) and "$ref" in node):
            break
        cur = root
        for part in node["$ref"].lstrip("#/").split("/"):
            cur = cur[part]
        node = {**cur, **{k: v for k, v in node.items() if k != "$ref"}}
    return node if isinstance(node, dict) else {}


def _alternatives(node, root=None) -> list[dict]:
    """A node and every branch it may be read as, its references followed."""
    node = _resolve(node, root)
    out = [node]
    for k in _BRANCHES:
        for b in node.get(k) or []:
            out += _alternatives(b, root)
    if isinstance(node.get("then"), dict):
        out += _alternatives(node["then"], root)
    return out


def _keys(nodes: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for n in nodes:
        for k, v in (n.get("properties") or {}).items():
            out.setdefault(k, []).append(v)
    return out


def _step(nodes: list[dict], part: str) -> tuple[list[dict], bool]:
    """The nodes one path part further, and whether the block takes any key (x-open, or no key listed at all)."""
    own = [n for n in nodes if n.get("type") != "array" or "items" not in n]
    item = [a for n in nodes if isinstance(n.get("items"), dict) for a in _alternatives(n["items"])]
    if re.fullmatch(r"\d+", part) and item:
        return item, False
    pool = own + item
    found = [a for v in _keys(pool).get(part, []) for a in _alternatives(v)]
    if found:
        return found, False
    any_of = [a for n in pool if isinstance(n.get("additionalProperties"), dict) for a in _alternatives(n["additionalProperties"])]
    if any_of:
        return any_of, False
    is_open = any(n.get("x-open") or (n.get("type") == "object" and n.get("additionalProperties") is not False and not n.get("properties")
                                      and not any(n.get(b) for b in _BRANCHES)) for n in pool)
    return [], is_open


def _walk(nodes: list[dict], parts: list[str]) -> tuple[list[dict], bool]:
    for part in parts:
        nodes, is_open = _step(nodes, part)
        if not nodes:
            return [], is_open
    return nodes, False


def own_key(path: str) -> str:
    """`layers.roads.symbol.color` (a layer named by its id) as the key it is, `layers.symbol.color`. A layer may be named as a key is
    (`grid`): the reading that names a key the build reads is the one meant."""
    parts = path.split(".")
    if len(parts) < 3 or parts[0] != "layers" or path in moved():
        return path
    as_key, by_id = _walk(_layer_nodes(), parts[1:]), _walk(_layer_nodes(), parts[2:])
    if as_key[0] or as_key[1]:
        return path
    return ".".join([parts[0], *parts[2:]]) if by_id[0] or by_id[1] or not _step(_layer_nodes(), parts[1])[0] else path


@functools.lru_cache(maxsize=1)
def _layer_nodes() -> list[dict]:
    return _alternatives(schema()["properties"]["layers"]["items"])


def nodes_at(path: str, layer: bool = False) -> tuple[list[dict], bool]:
    """(the schema nodes at a dotted path, whether the path runs through a block that takes any key). `layer`: the path is of a layer already
    picked, so its first part is a key of the layer and never the name of one (palette.role is no key: it read as the role of a layer called palette)."""
    return _walk(_alternatives(schema()), (path if layer else own_key(path)).split("."))


def known(path: str, layer: bool = False) -> bool:
    nodes, is_open = nodes_at(path, layer)
    return bool(nodes) or is_open


def _siblings(path: str) -> list[str]:
    parts = path.split(".")
    nodes = _alternatives(schema())
    for n, part in enumerate(parts):
        if n == len(parts) - 1 or not _step(nodes, part)[0]:
            pool = nodes + [a for x in nodes if isinstance(x.get("items"), dict) for a in _alternatives(x["items"])]
            return sorted(_keys(pool))
        nodes = _step(nodes, part)[0]
    return []


def near(key: str, names) -> str | None:
    """The name a misspelt key was meant to be: the same word in another case or with another separator, else a close spelling."""
    names = [str(n) for n in names]
    plain = {re.sub(r"[^a-z0-9]", "", n.lower()): n for n in names}
    same = plain.get(re.sub(r"[^a-z0-9]", "", str(key).lower()))
    if same:
        return same
    m = difflib.get_close_matches(str(key), names, n=1, cutoff=0.7)
    return m[0] if m else None


def _bad_part(path: str, layer: bool = False) -> tuple[str, str]:
    """(the path up to the block that does not know the key, that key)."""
    parts = path.split(".")
    for n in range(1, len(parts) + 1):
        if not known(".".join(parts[:n]), layer):
            return ".".join(parts[:n - 1]), parts[n - 1]
    return "", ""


def place_for(path: str, layer: bool = False) -> str | None:
    """Where a key that is not read at `path` belongs: the moved table (the path itself, then a block above it), or the one place under
    `elements` with this name."""
    table = moved()
    full = f"layers.{path}" if layer else path
    parts = full.split(".")
    for n in range(len(parts), 0, -1):
        hit = table.get(".".join(parts[:n]))
        if hit and (not isinstance(hit, dict) or hit.get("to")):
            rest = ".".join(parts[n:])
            to = hit["to"] if isinstance(hit, dict) else hit
            whole = f"{to}.{rest}" if rest else to
            return whole if not rest or known(whole) else to
    if not layer and known(f"elements.{path}") and not known(path):
        return f"elements.{path}"
    return None


def note_for(path: str, layer: bool = False) -> str | None:
    """The moved table's own words for a key whose right place is not one key (a layer's `label` is the labels block)."""
    hit = moved().get(f"layers.{path}" if layer else path)
    return hit.get("say") if isinstance(hit, dict) else None


def unknown_key(path: str, layer: bool = False) -> str | None:
    """Why the build does not read a key at this path, in words; None when it does."""
    full = f"layers.{path}" if layer else own_key(path)
    if known(full, layer):
        return None
    layer = layer or full != path
    block, key = _bad_part(full, layer)
    shown = block[len("layers"):].lstrip(".") if layer else block
    if not shown:
        shown = "a layer" if layer else "the MapSpec"
    said = f"'{key}' is not a key the build reads under {shown}"
    path = full[len("layers."):] if layer else path
    words, to = note_for(path, layer), place_for(path, layer)
    if words:
        return f"{said}: {words}"
    if to:
        return f"{said}: it belongs at {to[len('layers.'):] if layer and to.startswith('layers.') else to}"
    sib = _siblings(full if block else key)
    guess = near(key, sib)
    if guess:
        return f"{said}: did you mean '{guess}'?"
    return said + (f" (it reads {', '.join(sib[:14])}{' and more' if len(sib) > 14 else ''})" if sib else "")


@functools.lru_cache(maxsize=1)
def _root():
    import jsonschema
    return jsonschema.Draft202012Validator(schema())


def _validator(sub: dict):
    """A validator of one node, its references read in the whole schema."""
    return _root().evolve(schema=sub)


def _type_words(node: dict) -> str:
    t = node.get("type")
    names = {"object": "a block", "array": "a list", "string": "text", "number": "a number", "integer": "a whole number", "boolean": "true or false", "null": "null"}
    return " or ".join(names.get(x, x) for x in ([t] if isinstance(t, str) else t or [])) or "another kind of value"


def _choices(nodes: list[dict]) -> list | None:
    """The allowed values where a key takes a closed list only."""
    out: list = []
    for n in nodes:
        if "enum" in n or "const" in n:
            out += [v for v in (n["enum"] if "enum" in n else [n["const"]]) if v not in out]
        elif not any(n.get(b) for b in _BRANCHES):
            if n.get("type") == "boolean":
                out += [v for v in (True, False) if v not in out]
            elif set(n) - {"description", "x-open", "default"}:
                return None
    return out or None


MANY = 14          # a longer list of choices is said with the nearest one first and cut here


def _listed(got, choices: list) -> str:
    words = [_say(c) for c in choices]
    if len(words) <= MANY:
        return f"one of: {', '.join(words)}"
    guess = near(str(got), words)
    return (f"'{guess}', perhaps, or " if guess else "") + f"one of: {', '.join(words[:MANY - 2])} and {len(words) - MANY + 2} more"


def _say(v) -> str:
    return {True: "true", False: "false", None: "null"}.get(v, str(v)) if isinstance(v, (bool, type(None))) else str(v)


def names_of(path: str) -> list[str] | None:
    """The names a key takes where they are files of the plugin or of the person, not a list the schema can hold: the sheets and the style packs."""
    if path == "template":
        return sorted(p.stem for p in (gc.plugin_root() / "templates").glob("*.yaml"))
    if path == "style.pack":
        import map_style
        return [p["id"] for p in map_style.list_packs()]
    return sorted(_palettes().PALETTES) if own_key(path).split(".")[-2:] == ["palette", "name"] else None


def words(path: str, layer: bool = False) -> list[str]:
    """The words a key takes: its listed choices, the names of the plugin's own files, and the words a free text key reads as something else
    (`x-words` in the schema: symbol.fill takes a colour, or none)."""
    nodes = nodes_at(f"layers.{path}" if layer else path, layer)[0]
    own = [w for n in nodes for w in n.get("x-words") or []]
    return [c for c in _choices(nodes) or [] if isinstance(c, str)] + own + ((names_of(path) or []) if not layer else [])


def _not_a_name(path: str, value) -> str | None:
    names = names_of(path) if isinstance(value, str) else None
    if not names or value in names or value == "default" or value.lower().startswith("custom:") or value.lower().endswith((".yaml", ".yml")):
        return None
    hit = near(value, names)
    return f"{path}={value} is not one this plugin has" + (f"; did you mean {hit}?" if hit else "") + f" They are {', '.join(names)}"


@functools.lru_cache(maxsize=1)
def _brand_tokens() -> dict:
    """The colours a map of the brand in use can name, as a plan makes them."""
    import brandlib as bl
    import map_look
    import map_style
    pack = bl.load_pack(bl.resolve(gc.build_manifest(), None, None)["brand"])
    spec: dict = {"layers": []}
    style, base, _notes = map_style.resolve_for_plan(spec, pack, "print")
    return map_style.after_look(style, map_look.apply_tokens(base, map_look.resolve(spec)[0]))


def _not_a_colour(path: str, value) -> str | None:
    """A brand colour named that no brand has, in the build's own words: it was written, and the draft then stopped on it."""
    if not isinstance(value, str) or not value.startswith("@brand."):
        return None
    try:
        import map_plan as mp
        tokens = _brand_tokens()
    except Exception:  # noqa: BLE001 - no brand can be read here: the build says it
        return None
    try:
        mp.resolve_color(value, tokens, path)
    except mp.PlanError as ex:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lints"))
        import mapspec_lint
        return next((f["message"] for f in mapspec_lint.unknown_tokens([(path, value)], tokens) if "; write @brand." in f["message"]), str(ex))      # the name it was meant to be, where one is near
    except Exception:  # noqa: BLE001 - a token the build derives later (a sequential step): not judged here
        return None
    return None


def settle(path: str, value, layer: bool = False):
    """The value as the schema spells it, where it was written in another case (`Upper-Left`) and no two choices differ by case alone."""
    if not isinstance(value, str):
        return value
    hit = [c for c in words(path, layer) if c.casefold() == value.strip().casefold()]
    return hit[0] if len(hit) == 1 else value


def _palettes():
    """The lint that holds the palettes' names and knows the person's own."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lints"))
    import mapspec_lint
    return mapspec_lint


def _not_a_palette(path: str, value) -> str | None:
    """A palette name the lint would refuse at the draft (MAP-SPEC-003), refused where it is written."""
    if own_key(path).split(".")[-2:] != ["palette", "name"] and not (own_key(path).endswith("palette") and isinstance(value, dict)):
        return None
    name, ml = value.get("name") if isinstance(value, dict) else value, _palettes()
    if not isinstance(name, str) or name.strip().lower() == "auto" or name in ml.PALETTES or ml._user_palette_known(name):
        return None
    return f"palette.name={_say(name)} is not a palette the build has; it is {_listed(name, sorted(ml.PALETTES))}, or a palette of your own"


def refusal(path: str, value, layer: bool = False) -> str | None:
    """Why `path: value` cannot be written into a MapSpec, or None. The one answer of `set`, `brief --ask` and compose."""
    bad = unknown_key(path, layer)
    if bad:
        return bad
    full = f"layers.{path}" if layer else path
    nodes, _ = nodes_at(full, layer)
    if not nodes:
        return None                                           # inside a block that takes any key
    top = nodes[0]
    errs = sorted(_validator(top).iter_errors(value), key=lambda e: (len(list(e.absolute_path)), str(e.message)))
    if not errs:
        return _not_a_colour(path, value) or _not_a_palette(path, value) or (None if layer else _not_a_name(path, value))
    if isinstance(value, dict) and _keys(nodes):
        for k, v in value.items():                            # a block: name the key inside it that is wrong
            inner = refusal(f"{path}.{k}", v, layer)
            if inner:
                return inner
    choices = _choices(nodes)
    if choices and not isinstance(value, (dict, list)):
        return f"{path}={_say(value)} is not a value the build takes; {path} is {_listed(value, choices)}"
    keys = list(_keys(nodes))
    if keys and not isinstance(value, dict):
        meant = plain().get(own_key(full))
        if meant and refusal(meant, value) is None:
            said = meant[len("layers."):] if layer else meant
            return f"{path} is a block, not a value: this one belongs at {said} ({said}={_say(value)})"
        return f"{path} is a block, not a value: set one of its keys ({', '.join(keys[:8])}{', ...' if len(keys) > 8 else ''})"
    e = deepest(errs[0])
    where = ".".join([path, *map(str, e.absolute_path)])
    if e.validator == "additionalProperties":                 # a key inside an item of a list (labels: [{feild: ...}])
        inner = ".".join([path, *[str(p) for p in e.absolute_path if not isinstance(p, int)]])
        hit = next((w for w in (unknown_key(f"{inner}.{k}", layer) for k in e.instance) if w), None)
        if hit:
            return hit
    return f"{where}: {words_of(e)}"


def deepest(e):
    """The error a person can act on: of an anyOf, the branch the value came closest to."""
    while e.validator in ("anyOf", "oneOf") and e.context:
        inner = sorted(e.context, key=lambda c: (-len(list(c.absolute_path)), c.validator == "type", str(c.message)))
        if inner[0].validator == "type" and len(list(inner[0].absolute_path)) == len(list(e.absolute_path)):
            return e
        e = inner[0]
    return e


def words_of(e) -> str:
    """One schema error as a sentence."""
    v, s = e.validator, e.schema if isinstance(e.schema, dict) else {}
    got = _say(e.instance) if not isinstance(e.instance, (dict, list)) else ("a block" if isinstance(e.instance, dict) else "a list")
    got = got if len(got) <= 60 else got[:57] + "..."
    if v in ("enum", "const"):
        vals = s.get("enum") or [s.get("const")]
        return f"{got} is not {_listed(got, vals)}"
    if v in ("anyOf", "oneOf"):
        ch = _choices(_alternatives(s))
        if ch:
            return f"{got} is not {_listed(got, ch)}"
        kinds = list(dict.fromkeys(_type_words(a) for a in _alternatives(s) if a.get("type")))
        return f"{got} is not {', '.join(kinds) or 'a value the build takes here'}"
    if v == "type":
        name = next((str(e.instance[k]) for k in ("id", "name") if e.instance.get(k)), None) if isinstance(e.instance, dict) and s.get("type") == "string" else None
        return f"{got} is not {_type_words(s)}" + (f"; write the name alone: {name}" if name else "")
    if v in ("minimum", "exclusiveMinimum"):
        return f"{got} is under the least it takes ({s.get(v)})"
    if v in ("maximum", "exclusiveMaximum"):
        return f"{got} is over the most it takes ({s.get(v)})"
    if v in ("minItems", "maxItems"):
        lo, hi = s.get("minItems"), s.get("maxItems")
        want = f"{lo}" if lo == hi else (f"at least {lo}" if hi is None else f"at most {hi}" if lo is None else f"{lo} to {hi}")
        return f"a list of {len(e.instance)}; it takes {want}"
    if v in ("minLength", "maxLength"):
        return f"'{got}' is {len(e.instance)} character(s); it takes at {'least' if v == 'minLength' else 'most'} {s.get(v)}"
    if v == "required":
        return e.message.replace("is a required property", "is needed here")
    if v == "pattern":
        return f"'{got}' does not have the form it takes ({s.get('pattern')})"
    return str(e.message)[:_MAX_MESSAGE]


def _name(spec, path: list) -> str:
    """A path as a person reads it: a layer by its id."""
    out: list[str] = []
    cur = spec
    for i, p in enumerate(path):
        nxt = cur[p] if isinstance(cur, (dict, list)) and (p in cur if isinstance(cur, dict) else isinstance(p, int) and p < len(cur)) else None
        if isinstance(p, int):
            if i == 1 and path[0] == "layers" and isinstance(nxt, dict) and nxt.get("id"):
                out = [f"layer '{nxt['id']}'"]
            else:
                out.append(str(p))
        else:
            out.append(str(p))
        cur = nxt
    if out and out[0].startswith("layer '"):
        return out[0] + (": " + ".".join(out[1:]) if len(out) > 1 else "")
    return ".".join(out) or "the MapSpec"


def whole(spec) -> list[dict]:
    """Everything the schema refuses in one MapSpec: [{at: "layers/0/symbol", key, message, unknown}], in the order of the file."""
    out: list[dict] = []
    for top in sorted(_root().iter_errors(spec), key=lambda e: [str(p) for p in e.absolute_path]):
        e = deepest(top)
        path = list(e.absolute_path)
        at = "/".join(map(str, path)) or "(root)"
        if e.validator == "additionalProperties" and isinstance(e.instance, dict):
            allowed = set((e.schema or {}).get("properties") or {})
            pats = list((e.schema or {}).get("patternProperties") or {})
            dotted = [str(p) for p in path if not isinstance(p, int)]
            for k in e.instance:
                k = str(k)
                if k in allowed or any(re.search(p, k) for p in pats):
                    continue
                layer = path[:1] == ["layers"] and len(path) > 1
                inner = ".".join([*(dotted[1:] if layer else dotted), k])
                said = unknown_key(inner, layer) or f"'{k}' is not a key the build reads here"
                out.append({"at": at, "key": k, "message": f"{_name(spec, path)}: {said}", "unknown": True})
            continue
        out.append({"at": at, "key": str(path[-1]) if path else "", "message": f"{_name(spec, path)}: {words_of(e)}", "unknown": False})
    return out


def column_keys() -> list[tuple[str, str]]:
    """The keys whose value is a column of the layer's own data (`x-column` in the schema): (dotted path, value | keys)."""
    out = []
    for p, n in paths():
        how = next((x["x-column"] for x in _alternatives(n) if x.get("x-column")), None)
        if how:
            out.append((p, str(how)))
    return out


def find(words: list[str], limit: int = 14) -> list[str]:
    """`gmap.py settings WORD ...`: the settings whose name or description holds the words, one line each with what they take, the closest
    first. 5.27.0: the setting for a wish (a detail inset, the dots at line ends) was found by reading the reference or the code."""
    want = [w.lower() for w in words if w.strip()]
    rows = []
    for p, n in paths():
        name, says = p.lower(), " ".join(str(x.get("description") or "") for x in _alternatives(n)).lower()
        hits = [3 if w == name.rsplit(".", 1)[-1] else 2 if w in name else 1 if re.search(rf"\b{re.escape(w)}", says) else 0 for w in want]
        if want and all(hits):
            rows.append((-sum(hits), p.count("."), p, n))
    rows.sort(key=lambda x: x[:3])
    out = []
    for *_, p, n in rows[:limit]:
        pick = _choices(_alternatives(n))
        says = next((str(x["description"]) for x in _alternatives(n) if x.get("description")), "")
        says = re.sub(r"^\d+\.\d+\.\d+(?: \([^)]*\))?: ", "", says)
        out.append(p + (f" [{' | '.join(_say(x) for x in pick)}]" if pick else "") + (f": {says[:220]}" if says else ""))
    return out + ([f"({len(rows) - limit} more: add a word)"] if len(rows) > limit else [])


def paths(max_depth: int = 7) -> list[tuple[str, dict]]:
    """Every dotted path the schema lists, with its node; a layer's own keys as layers.<key>."""
    out: list[tuple[str, dict]] = []
    seen: set[str] = set()

    def walk(node, at: str, depth: int) -> None:
        if depth > max_depth:
            return
        alts = _alternatives(node)
        pool = alts + [a for n in alts if isinstance(n.get("items"), dict) for a in _alternatives(n["items"])]
        for k, vs in _keys(pool).items():
            p = f"{at}.{k}" if at else k
            if p in seen:
                continue
            seen.add(p)
            sub = vs[0] if len(vs) == 1 else {"anyOf": vs}
            out.append((p, sub))
            walk(sub, p, depth + 1)
    walk(schema(), "", 1)
    return out
