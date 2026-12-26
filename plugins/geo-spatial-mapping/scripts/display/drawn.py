"""display.drawn: what a finished drawing holds, read back from its SVG once, for the record and the invariants.

    read(svg)                  {"words": {group class: [text, ...]}, "swatches": [...], "layers": {layer: {"colors": {colour: [strength, ...]}, "widths": {colour: [mm, ...]}}}}
    key_lines(svg)             the key's lines as (colour, width in mm)
    key_colours(svg)           the colours the key tells apart by a filled swatch: each swatch's own, and the fills of what is no swatch (a ramp, a grid)
    name_units(root), names(units)  the place names and data labels of a sheet, as elements and as words with their place and ink
    edge_sides(measured)       the sides of the frame the data runs off, from the evaluator's measurement of it
    compare(got)               the swatches with what the map draws beside them: `map` is the layer's own strength (or width) of that colour
                               nearest the swatch's, or None when the layer draws nothing in that colour

A swatch names what it keys on its own group (legend_draw.swatch: data-of, data-color, data-strength, data-mm), and the map's groups carry the
colours, strengths and widths they are painted with, so the two are compared as drawn and not as planned.
"""
from __future__ import annotations

import math
import re

import limits

WORDS = ("gm-legend", "gm-footer", "gm-title")
_NONE = (None, "", "none")
EDGE_REACHED = limits.get("data_runs_off_side_min")   # data on this share of a side's length runs off that side
EDGE_CUT = limits.get("data_cut_at_edge_max")
NS = "{http://www.w3.org/2000/svg}"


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
        kinds = (g.get("class") or "").split()
        for cls in WORDS:
            if cls in kinds:
                found = [" ".join("".join(t.itertext()).split()) for t in g.iter("{*}text")]
                out["words"].setdefault(cls, []).extend(x for x in found if x)
        if g.get("data-key"):
            out["swatches"].append({"of": g.get("data-of") or "", "kind": g.get("data-key"), "color": g.get("data-color"), "strength": _num(g.get("data-strength")),
                                    **({"mm": _num(g.get("data-mm"))} if g.get("data-mm") else {})})
        lid = str(g.get("id") or "")
        if lid.startswith("gm-layer-"):
            layer = out["layers"].setdefault(lid[len("gm-layer-"):].removesuffix("--rest"), {"colors": {}, "widths": {}, "hatched": False})
            _paint(g, 1.0, None, 1.0, None, 1.0, 0.0, layer)
    out["names"] = names(name_units(root))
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


def key_lines(svg: str) -> list[tuple[str, float]]:
    """The key's lines that data is drawn with, [(colour, width in mm)]: lines are told apart by colour, by width, or by both."""
    out = [(str(s["color"]).upper(), float(s.get("mm") or 0)) for s in read(svg)["swatches"] if s["kind"] == "line" and str(s["color"]).startswith("#")]
    return list(dict.fromkeys(out))[:24]


def compare(got: dict) -> list[dict]:
    out = []
    for s in got["swatches"]:
        layer = got["layers"].get(s["of"].split(":")[0])
        color = str(s["color"] or "").upper()
        if layer is None or layer["hatched"] or not layer["colors"] or not color.startswith("#"):
            continue                                     # a mark that is no layer's (a ring, a chart's part), one a pen style hatches, or a picture's
        near = layer["colors"].get(color)
        row = {**s, "map": min(near, key=lambda v: abs(v - s["strength"])) if near else None}
        if s["kind"] == "line" and "mm" in s and layer["widths"].get(color):
            row["map_mm"] = min(layer["widths"][color], key=lambda v: abs(v - s["mm"]))
        out.append(row)
    return out


# ------------------------------------------------------------------------------------------------------------- the names
NAME_GROUPS = ("gm-names", "gm-labels")      # the place names and the data labels


def _in_names(el) -> bool:
    p = el.getparent()
    while p is not None:
        if any(c.startswith(NAME_GROUPS) for c in (p.get("class") or "").split()):
            return True
        p = p.getparent()
    return False


def _in_inset(el) -> bool:
    """Whether an element stands in a picture set into the sheet (a detail): its numbers are that picture's own, not the sheet's."""
    return sum(1 for a in el.iterancestors(f"{NS}svg")) > 1


def name_units(root, *, insets: bool = True) -> list:
    """The names of a sheet as elements: every <text> of the names and data labels, and 5.22.0 (the open list's
    outlined names) every name drawn as outlines in its script's face (a halo path and a glyph group carrying data-gm-at): HÀ NỘI stayed in
    the map picture, grew with the zoom and was drawn huge. Without `insets` a detail's names stay in its picture."""
    out = []
    for el in root.iter(f"{NS}text", f"{NS}path", f"{NS}g"):
        if not _in_names(el):
            continue
        if el.tag == f"{NS}g" and LINE_LABEL in (el.get("class") or "").split():
            out.append(el)                                # 5.24.0: a name set along its line is one name (see line_name)
        elif el.tag == f"{NS}text":
            if not any(LINE_LABEL in (a.get("class") or "").split() for a in el.iterancestors()):
                out.append(el)
        elif el.get("data-gm-at") and not any(a.get("data-gm-at") for a in el.iterancestors()):
            out.append(el)
    return out if insets else [el for el in out if not _in_inset(el)]


LINE_LABEL = "gm-line-label"     # map_extras.line_label_markup: one group per name along a line, a halo and an ink <text> per letter


def _mm(v, d: float = 0.0) -> float:
    return float(v) if v not in (None, "") else d


def line_name(el) -> dict | None:
    """5.24.0 (spec one-contract W6; audit PAR-12): a name set along its line (a road, a river: one <text> per letter, each turned to the
    line) read as one name. The tour took every <text> of the names for a name of its own and placed them one at a time, so "Highway 10"
    reached the video as "Highway", "1", "0", or as a few of its letters. -> {text, x, y (the name's middle, sheet mm), size, glyphs:
    [(x, y, angle)], halo, ...}; the words are the letters in order, a space where the gap between two letters is a space wide."""
    glyphs, halo, size, weight = [], 0.0, 3.5, 500
    for t in el.iter(f"{NS}text"):
        ch = "".join(t.itertext())
        if t.get("stroke"):                               # the halo's copy of the letter
            halo = max(halo, _mm(t.get("stroke-width")))
            continue
        if not ch.strip():
            continue
        rot = re.search(r"rotate\(\s*(-?[0-9.]+)", t.get("transform") or "")
        size = _mm(t.get("font-size"), size)
        weight = int(_mm(t.get("font-weight"), weight))
        glyphs.append((ch, _mm(t.get("x")), _mm(t.get("y")) - size * 0.35, float(rot.group(1)) if rot else 0.0))
    if not glyphs:
        return None
    import textmeasure as tm
    pt = size * 72.0 / 25.4

    def wide(ch: str) -> float:
        try:
            return float(tm.width_mm(ch, pt, 500))
        except Exception:  # noqa: BLE001 - a letter the face cannot measure: an average one
            return 0.55 * size
    words = glyphs[0][0]
    for (c0, x0, y0, _a0), (c1, x1, y1, _a1) in zip(glyphs, glyphs[1:]):
        # the print map steps a space 0.28 of the size along the line and draws no letter for it: a gap half of that wider than the two
        # letters' own halves is a space
        words += (" " if math.hypot(x1 - x0, y1 - y0) > (wide(c0) + wide(c1)) / 2 + 0.14 * size else "") + c1
    cx = sum(g[1] for g in glyphs) / len(glyphs)
    cy = sum(g[2] for g in glyphs) / len(glyphs)
    return {"text": words, "x": cx, "y": cy, "size": size, "anchor": "middle", "weight": weight, "tracking": 0.0, "rotate": 0.0, "halo": halo,
            "glyphs": [(g[1], g[2], g[3]) for g in glyphs]}


def _lines_of(el) -> str | None:
    """The whole of a name set on several lines, from any of them."""
    return next((a.get("data-lines") for a in el.iterancestors() if a.get("data-lines")), None)


def names(units: list) -> list[dict]:
    """The names among the elements of `name_units`, each once with its halo passes: [{text, x, y (sheet mm), size (mm), anchor, weight, rotate,
    tracking, halo (mm), of (gm-names or gm-labels), ink, halo_ink, kind, tier, inset (in a detail: its place is in that
    picture's own mm)}]."""
    names: dict = {}
    for el in units:
        at = (el.get("data-gm-at") or "").split()
        if LINE_LABEL in (el.get("class") or "").split():
            ln = line_name(el)
            if ln:
                names[("line", _in_inset(el), round(ln["x"], 3), round(ln["y"], 3), ln["text"])] = {**ln, **({"inset": True} if _in_inset(el) else {})}
            continue
        if len(at) == 6:          # 5.22.0: an outlined name (script_text.svg_label): its words, place and size are on the element
            s = (el.get("aria-label") or el.get("data-gm-text") or "").strip()
            key = (at[0], at[1], s, el.get("transform"))
            info = {"x": _mm(at[0]), "y": _mm(at[1]), "size": _mm(at[2], 3.5), "w_mm": _mm(at[3]), "anchor": at[4], "weight": int(_mm(at[5], 400)),
                    "tracking": 0.0}
        else:
            s = "".join(el.itertext()).strip()
            key = (el.get("x"), el.get("y"), s, el.get("transform"))
            info = {"x": _mm(el.get("x")), "y": _mm(el.get("y")), "size": _mm(el.get("font-size"), 3.5), "anchor": el.get("text-anchor") or "start",
                    "weight": int(_mm(el.get("font-weight"), 400)), "tracking": _mm(el.get("letter-spacing"))}
        if not s:
            continue
        rot = re.search(r"rotate\(\s*(-?[0-9.]+)", el.get("transform") or "")
        n = names.setdefault((*key, _in_inset(el)), {"text": s, **info, "rotate": float(rot.group(1)) if rot else 0.0, "halo": 0.0})
        n["halo"] = max(n["halo"], _mm(el.get("stroke-width")) if el.get("stroke") else 0.0)
        n["halo_ink" if el.get("stroke") else "ink"] = el.get("fill")
        n["of"] = next((c for a in el.iterancestors() for c in (a.get("class") or "").split() if c in NAME_GROUPS), None)
        n.update({k: v for k, v in (("kind", el.get("data-name")), ("tier", el.get("data-tier")), ("whole", _lines_of(el)), ("inset", _in_inset(el))) if v})
    return list(names.values())


def edge_sides(measured: dict) -> list[str] | None:
    """The sides of the frame the data runs off, from M-10; None where the data was not measured apart from the ground (5.29.0, first pass 6-33: a
    page's coastlines were read as its rivers)."""
    m = (measured or {}).get("M-10") or {}
    if m.get("edge_reached"):
        return [k for k, v in m["edge_reached"].items() if v >= EDGE_REACHED or (m.get("data_at_frame_edge") or {}).get(k, 0) > EDGE_CUT]
    if m.get("data_at_frame_edge"):
        return [k for k, v in m["data_at_frame_edge"].items() if isinstance(v, (int, float)) and v > EDGE_CUT]
    return None
