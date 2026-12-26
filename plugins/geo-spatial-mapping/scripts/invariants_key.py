"""invariants_key: what holds for the key and the classes of every surface (docs/spec-fix-the-class-2026-12-24.md 5.3).

    key(part)                  101 to 104 and 106 on one surface: the key's entries against the marks and classes drawn beside them
    classes(part)              201 to 203 on one surface: the classes as a reader sees them
    differences(a, b)          what two surfaces of one map say otherwise: classes, their colours, the key's entries and their swatches
    between(parts, others)     203 and 204 over all the surfaces of a map
    page(part)                 104 on a page as opened: its small key against its whole key

Every measurement reads the display parts (display/record.py), so no builder is asked again and no fact has a second limit here: distances
are those of class_colours.shortfalls and data/limits.yaml.
"""
from __future__ import annotations

import itertools
import re

import limits
from invariants import RAW, finding

COLUMN = re.compile(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b")
SIDES = ("label", "color", "shape", "pattern", "dash")
# what a page says otherwise than a sheet on purpose, with the reason; tools/parity_check.py reads the same list
MEANT = {"key pattern": "a page paints its areas in plain colours, so its key shows no hatch either"}


def _of(rows, key="layer") -> dict:
    out: dict = {}
    for r in rows or []:
        out.setdefault(str(r.get(key) or ""), []).append(r)
    return out


def _entries(part: dict) -> dict:
    """{layer: its rows in the key}, without the rows that key no layer (rings) or no class (a sheet's dots for areas too small to show)."""
    return {k: v for k, v in _of([r for r in part.get("entries") or [] if not r.get("dot")]).items() if k and not k.startswith("_")}


# ------------------------------------------------------------------------------------------------------------- the key of one surface
def key(part: dict) -> list[dict]:
    on, out = part["surface"], []
    rows, looks = _entries(part), {str(c["layer"]): c for c in part.get("classes") or []}
    for lid, entries in rows.items():
        c = looks.get(lid)
        if c is None:
            continue
        drawn = set(c.get("drawn") or [])
        if not drawn and "class" in entries[0]:
            out.append(finding("MAP-INV-101", f"{on}: the key holds {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} of layer '{lid}', and the map draws nothing of it", {"layer": lid}))
        elif c["kind"] == "categorical" and not c.get("shared"):
            for e in entries:
                if e.get("class") is not None and e["class"] not in drawn:
                    out.append(finding("MAP-INV-101", f"{on}: the key names '{e['label']}', and no mark of it is on the map", {"layer": lid, "class": e["class"]}))
        if any(e.get("zoom") == "not said" for e in entries):
            out.append(finding("MAP-INV-101", f"{on}: the key holds layer '{lid}', drawn only at closer zooms, and does not say so", {"layer": lid}))
    shown = bool(part.get("entries"))
    for lid, c in looks.items():
        if not shown or c.get("keyed") or not c.get("drawn"):
            continue
        mine = rows.get(lid)
        if not mine:
            out.append(finding("MAP-INV-102", f"{on}: layer '{lid}' is drawn and no entry of the key or name on the map says what it is", {"layer": lid}))
            continue
        said = {e["class"] for e in mine if e.get("class") is not None}
        if not said or any(e.get("covers") or e.get("kind") == "bivariate" for e in mine):
            continue                                        # one entry for the whole layer, one that stands for the rest of its classes, or a grid of two measures
        for i in c["drawn"]:
            if i is not None and i not in said:
                name = "No data" if i == -1 else (c.get("labels") or [])[i] if i < len(c.get("labels") or []) else i
                out.append(finding("MAP-INV-102", f"{on}: '{name}' of layer '{lid}' is drawn and not in the key", {"layer": lid, "class": i}))
    out += _swatches(part)
    fields = {str(c["field"]) for c in looks.values() if c.get("field")}
    for text in dict.fromkeys(str(x) for e in part.get("entries") or [] for x in (e.get("title"), e.get("label")) if x):
        what = next((f"{w}: {m.group()}" for w, rx in RAW for m in [rx.search(text)] if m), None)
        m = COLUMN.search(text)
        what = what or (f"a column's name: {m.group() if m else text}" if m or (text in fields and text == text.lower() and not text.isalpha()) else None)
        if what:
            out.append(finding("MAP-INV-106", f"{on}: the key holds {what}", {"words": text}))
    return out


def _swatches(part: dict) -> list[dict]:
    out, off = [], limits.get("swatch_strength_off_max")
    many = {str(e.get("layer")) for e in part.get("entries") or [] if e.get("several")}        # one neutral row for a layer drawn in several colours
    held = {str(c["layer"]): c.get("drawn") or [] for c in part.get("classes") or []}
    for s in part.get("swatches") or []:
        lid, _, ci = str(s["of"]).partition(":")
        if lid in many and s.get("map") is None:
            continue
        if s.get("map") is None and ci.lstrip("-").isdigit() and lid in held and int(ci) not in held[lid]:
            continue                                        # a class with no mark on this picture has no colour to compare (MAP-INV-101 says when it is wrong)
        name = f"layer '{lid}'" + (f", class {ci}" if ci else "")
        if s.get("map") is None:
            out.append(finding("MAP-INV-103", f"{part['surface']}: the key shows {s['color']} for {name}, a colour the map does not draw it in", {"layer": lid, "color": s["color"]}))
        elif abs(float(s["map"]) - float(s["strength"])) > off:
            out.append(finding("MAP-INV-103", f"{part['surface']}: {name} is keyed at {s['strength']:.0%} and drawn at {s['map']:.0%}", {"layer": lid, "key": s["strength"], "map": s["map"]}))
        if s.get("map_mm") and abs(float(s["map_mm"]) - float(s["mm"])) > limits.get("swatch_width_off_max_mm"):
            out.append(finding("MAP-INV-103", f"{part['surface']}: the line of {name} is {s['mm']:g} mm wide in the key and {s['map_mm']:g} mm on the map", {"layer": lid, "key": s["mm"], "map": s["map_mm"]}))
    return out


# ------------------------------------------------------------------------------------------------------------- the classes of one surface
def _steps(c: dict) -> list[float]:
    import colorlib as cl
    return [cl.oklab(x)[0] for x in c.get("seen") or [] if str(x).startswith("#")]


def _turn(c: dict) -> int | None:
    """The place of the lightest class: the end of a ramp, the middle of a scale that runs both ways."""
    light = _steps(c)
    return light.index(max(light)) if light else None


def classes(part: dict) -> list[dict]:
    from display import class_colours
    out, on, ground = [], part["surface"], part.get("ground") or {}
    for c in part.get("classes") or []:
        colors = [x for x in c.get("colors") or [] if str(x).startswith("#")]
        if len({x.upper() for x in colors}) < 2 or len(colors) != len(c.get("strength") or []) or c["kind"] == "bivariate":
            continue                                        # one colour for every class: they are told apart by width or by size
        lid, names = c["layer"], c["kind"] == "categorical" and c.get("ramp") == "categorical"
        miss = class_colours.shortfalls(colors, ground.get("land"), ground.get("water") if c.get("wet") else None, c["strength"], names, set(c.get("ground") or []))
        if "classes" in miss:
            two = "two of its categories" if names else "two neighbouring classes"
            out.append(finding("MAP-INV-201", f"{on}: {two} of layer '{lid}' are too close to tell apart as drawn", {"layer": lid, "short": round(miss["classes"], 2)}))
        for what in ("land", "water"):
            if what in miss:
                out.append(finding("MAP-INV-202", f"{on}: a class of layer '{lid}' reads as the {what} as drawn", {"layer": lid, "short": round(miss[what], 2)}))
        light = _steps(c)
        if c.get("ramp") == "sequential" and len(light) == len(colors) and c["kind"] != "categorical":
            down = [b < a for a, b in zip(light, light[1:])]
            if any(down) and not all(down):
                out.append(finding("MAP-INV-203", f"{on}: the scale of layer '{lid}' does not run one way from light to dark", {"layer": lid}))
    return out


# ------------------------------------------------------------------------------------------------------------- two surfaces
def _one_ink(r: dict, a: dict, q: dict, b: dict) -> bool:
    """Whether two entries show one colour: the same token, or two that read alike at their strength over each surface's land (a page strokes a
    see-through line in the colour that comes out, a sheet in the token at that strength)."""
    if r.get("color") == q.get("color"):
        return True
    seen = [(x.get("color"), (p.get("ground") or {}).get("land"), float(x.get("strength", 1.0))) for x, p in ((r, a), (q, b))]
    if not all(str(c or "").startswith("#") and str(g or "").startswith("#") for c, g, _s in seen):
        return False
    import colorlib as cl
    return cl.delta_e(*(cl.mix(g, c, s) for c, g, s in seen)) < limits.get("ramp_delta_e_min")


def differences(a: dict, b: dict) -> list[dict]:
    """[{"what", "layer", a's surface: value, b's surface: value}] for the layers both surfaces show."""
    out, at, bt = [], a["surface"], b["surface"]

    def add(what, lid, x, y):
        out.append({"what": what, "layer": lid, at: x, bt: y})
    ca, cb = ({str(c["layer"]): c for c in p.get("classes") or []} for p in (a, b))
    for lid in [x for x in ca if x in cb]:
        x, y = ca[lid], cb[lid]
        for what, k in (("classes", "labels"), ("breaks", "edges"), ("colours", "colors")):
            if x.get(k) != y.get(k):
                add(what, lid, x.get(k), y.get(k))
        if x.get("ramp") in ("sequential", "diverging") and x.get("ramp") == y.get("ramp") and _turn(x) != _turn(y):
            add("direction", lid, _turn(x), _turn(y))
    ea, eb = _entries(a), _entries(b)
    for lid in [x for x in ea if x in eb]:
        seen = [set((c.get(lid) or {}).get("drawn") or []) for c in (ca, cb)]
        rows = [[r for r in e[lid] if r.get("class") is None or all(r["class"] in s or r["class"] != -1 and not s for s in seen)] for e in (ea, eb)]
        for k in SIDES:
            x, y = ([r.get(k) for r in rs] for rs in rows)
            if x != y and not (k == "color" and len(x) == len(y) and all(_one_ink(r, a, q, b) for r, q in zip(*rows))):
                add("key " + k, lid, x, y)
                break
    lost = {lid for lid in set(ea) ^ set(eb) if lid in ca and lid in cb and ca[lid].get("drawn") and cb[lid].get("drawn")}
    for lid in sorted(lost):
        add("key entry", lid, lid in ea, lid in eb)
    return out


def comparable(a: dict, b: dict) -> bool:
    """Whether the two surfaces show one map: pages of an atlas or beats that each class their own rows are not one."""
    own = [p for p in (a, b) if re.search(r"\.\d+$", p["surface"])]
    return not any(c.get("labels") and not c.get("shared") for p in own for c in p.get("classes") or []) or len({p["surface"].rsplit(".", 1)[0] for p in (a, b)}) > 1 and not own


def between(parts: list, others: list = ()) -> list[dict]:
    """The surfaces of one build against each other and against the map's `others`, as they were last drawn."""
    out = []
    for a, b in [*itertools.combinations(parts, 2), *itertools.product(parts, others)]:
        if comparable(a, b):
            for d in differences(a, b):
                if d["what"] in MEANT and "web" in (a["surface"], b["surface"]):
                    continue
                where = f"{a['surface']} and {b['surface']}"
                out.append(finding("MAP-INV-203", f"{where}: the scale of layer '{d['layer']}' turns at another class", d) if d["what"] == "direction"
                           else finding("MAP-INV-204", f"{where}: the {d['what']} of layer '{d['layer']}' differ", d))
    return out


# ------------------------------------------------------------------------------------------------------------- a page as opened
def page(part: dict) -> list[dict]:
    out = []
    for s in part.get("seen") or []:
        state = s.get("state") or {}
        small = [k for k in state.get("key") or [] if k["where"] == "small key"]
        shown = {k["layer"] for k in small}
        due = [lid for lid in _entries(part) if lid in (state.get("layers") or []) and lid not in (state.get("waiting") or [])]        # one its zooms hold back is not on the map yet
        if small:                                           # it counts the rows it has no room for; a layer it does not name is lost
            out += [finding("MAP-INV-104", f"page, {s.get('size')}: the small key leaves out layer '{lid}' and does not say so", {"layer": lid}) for lid in due if lid not in shown]
    return out


def of_part(part: dict) -> list[dict]:
    return key(part) + classes(part) + page(part)
