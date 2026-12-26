"""display.drawn: what a finished drawing holds, read back from its SVG once, for the record and the invariants.

    read(svg)                  {"words": {group class: [text, ...]}, "swatches": [...], "layers": {layer: {"colors": {colour: [strength, ...]}, "widths": {colour: [mm, ...]}}}}
    key_colours(svg)           the colours the key tells apart by a filled swatch: each swatch's own, and the fills of what is no swatch (a ramp, a grid)
    compare(got)               the swatches with what the map draws beside them: `map` is the layer's own strength (or width) of that colour
                               nearest the swatch's, or None when the layer draws nothing in that colour

A swatch names what it keys on its own group (legend_draw.swatch: data-of, data-color, data-strength, data-mm), and the map's groups carry the
colours, strengths and widths they are painted with, so the two are compared as drawn and not as planned.
"""
from __future__ import annotations

WORDS = ("gm-legend", "gm-footer")
_NONE = (None, "", "none")


def _num(v, default: float = 1.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _paint(el, op: float, fill, fop: float, line, sop: float, mm: float, out: dict) -> None:
    """The colours below `el`, each at the strength the groups above and the element itself leave it."""
    tag = _tag(el)
    if tag in ("defs", "text", "clipPath", "mask", ""):
        return
    op *= _num(el.get("opacity"))
    fill, fop = el.get("fill", fill), _num(el.get("fill-opacity"), fop)
    line, sop, mm = el.get("stroke", line), _num(el.get("stroke-opacity"), sop), _num(el.get("stroke-width"), mm)
    if tag == "g":
        for ch in el:
            _paint(ch, op, fill, fop, line, sop, mm, out)
        return
    if str(fill).startswith("url("):
        out["hatched"] = True
    elif fill not in _NONE:
        out["colors"].setdefault(str(fill).upper(), set()).add(round(op * fop, 3))
    if line not in _NONE and mm > 0:
        out["colors"].setdefault(str(line).upper(), set()).add(round(op * sop, 3))
        out["widths"].setdefault(str(line).upper(), set()).add(round(mm, 3))


def _root(svg: str):
    from lxml import etree
    try:
        return etree.fromstring(svg.encode("utf-8"), etree.XMLParser(huge_tree=True, recover=True))
    except (etree.XMLSyntaxError, ValueError):
        return None


def read(svg: str) -> dict:
    out: dict = {"words": {}, "swatches": [], "layers": {}}
    root = _root(svg)
    if root is None:
        return out
    for g in root.iter("{*}g"):
        names = (g.get("class") or "").split()
        for cls in WORDS:
            if cls in names:
                found = [" ".join("".join(t.itertext()).split()) for t in g.iter("{*}text")]
                out["words"].setdefault(cls, []).extend(x for x in found if x)
        if g.get("data-key"):
            out["swatches"].append({"of": g.get("data-of") or "", "kind": g.get("data-key"), "color": g.get("data-color"), "strength": _num(g.get("data-strength")),
                                    **({"mm": _num(g.get("data-mm"))} if g.get("data-mm") else {})})
        lid = str(g.get("id") or "")
        if lid.startswith("gm-layer-"):
            layer = out["layers"].setdefault(lid[len("gm-layer-"):].removesuffix("--rest"), {"colors": {}, "widths": {}, "hatched": False})
            _paint(g, 1.0, None, 1.0, None, 1.0, 0.0, layer)
    return out


def key_colours(svg: str) -> list[str]:
    """A swatch is one colour, the one its group names: the land under it and the edge round it are no colours of the key."""
    root = _root(svg)
    key = next((g for g in root.iter("{*}g") if "gm-legend" in (g.get("class") or "").split()), None) if root is not None else None
    if key is None:
        return []
    seen: list = []

    def walk(el) -> None:
        if el.get("data-key"):
            seen.append(None if el.get("data-key") == "line" else el.get("data-color"))
        elif _tag(el) in ("rect", "path", "circle", "polygon"):
            seen.append(el.get("fill"))
        elif _tag(el) not in ("defs", "text", "clipPath", ""):
            for ch in el:
                walk(ch)
    for ch in key:
        walk(ch)
    colors = [str(c).upper() for c in seen if str(c).startswith("#")]
    panel = colors[:1] if len(key) and _tag(key[0]) == "rect" else []                 # the key's own ground, drawn first
    return [c for c in dict.fromkeys(colors) if c not in panel][:24]


def compare(got: dict) -> list[dict]:
    out = []
    for s in got["swatches"]:
        layer = got["layers"].get(s["of"].split(":")[0])
        color = str(s["color"] or "").upper()
        if layer is None or layer["hatched"] or not color.startswith("#"):
            continue                                     # a mark that is no layer's (a ring, a chart's part), or one a pen style hatches
        near = layer["colors"].get(color)
        row = {**s, "map": min(near, key=lambda v: abs(v - s["strength"])) if near else None}
        if s["kind"] == "line" and "mm" in s and layer["widths"].get(color):
            row["map_mm"] = min(layer["widths"][color], key=lambda v: abs(v - s["mm"]))
        out.append(row)
    return out
