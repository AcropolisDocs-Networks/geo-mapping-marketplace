#!/usr/bin/env python3
"""map-export: SVG master to PDF and PNG (spec 7.1 map-export, 12.7).

    map_export.py --svg MAP.svg --out DIR --formats pdf,png [--dpi 300]
    map_export.py --animate ATLAS_DIR --out DIR [--sizes square,slide] [--formats gif,mp4] [--hold 1.0] [--last-hold 3.0]
    map_export.py --animate --spec MAP.yaml --frames 2019.tif 2020.tif ... --out DIR [--labels ...] [--layer ID] [--sizes auto]
                  (5.22.0: a time-lapse from a series of raster files, no atlas folder written by hand; raster_series.py)

--draw MAP.svg (5.16.0) draws a built map on the screen line by line, as a fast hand with a pen would (drawon.py): paper, pencil guides, the
shore, the streets, every building outline closed and hatched, then the names written and the furniture last, in under 45 seconds.
--animate (M15) takes the folder of an atlas made with `by: time` and writes an animated GIF and an MP4 of its periods at 1080 x 1080 and
1920 x 1080, each period redrawn at that size (animate.py). The MP4 needs ffmpeg (pip install imageio-ffmpeg); without it the GIF is still written.

PDF: WeasyPrint places the SVG on a page of exactly the template's size, with Inter embedded as a subset and the text kept as text,
then pikepdf writes the Info dictionary and XMP with the hidden accreditation. PNG: the PDF is rasterized by pypdfium2 (pdftoppm, then Chromium, when it is missing) at the
requested DPI, and the accreditation goes into PNG text chunks. Nothing visible is added. The PDF libraries load through pdf_stack.py.

Export options (M16, gap analysis P1-10), on the command line here and in build_map.py, or under `export:` in the MapSpec:

    --transparent [page|all]   PNG with no page fill: everything outside the map frame is see-through; the frame keeps its own background
                               (the sea, or the page colour) unless `all`, when only what is drawn on the map stays opaque.   export.transparent
    --bleed MM [--crop-marks]  print PDF: the page grows by MM on every side, the page colour runs into that bleed, TrimBox is the sheet and
                               BleedBox the sheet plus the bleed; crop marks (in the brand's text colour) sit outside the bleed.  export.bleed_mm, crop_marks
    --pdfa                     PDF/A-2b: WeasyPrint's PDF/A variant (sRGB output intent, fonts embedded), XMP with the title and the hidden
                               accreditation, the Info dictionary and the XMP kept in agreement.                               export.pdfa
    --inkscape                 the SVG with every gm-layer-* group and the furniture groups as Inkscape layers (inkscape:groupmode and
                               inkscape:label, the namespace declared); nothing else in the file changes.                     export.inkscape
    --outline-text             also <stem>_outlined_v<date>.svg: every text drawn as Inter glyph outlines (fontTools, kerned, tabular figures
                               where the map asks for them), each with its words as its accessible name and listed in the metadata.  export.outline_text
    --social                   also <stem>_social_v<date>.png: 2160 px wide and under 5 MB for X; full colour when it fits, else an adaptive
                               256-colour palette, else that at half the width (1.2.0).                                         export.social

Each is read back by output_lint (MAP-OUT-014 to MAP-OUT-018). A large PNG (over PNG_OPTIMIZE_MAX_PIXELS) is written at zlib level 6 instead
of Pillow's optimize pass, which took six times as long for files 2 to 6 percent smaller (measured on letter maps from 2 to 60 megapixels).
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

MM_PER_IN = 25.4
PT_PER_MM = 72.0 / 25.4
MIN_DPI, MAX_DPI = 72, 1200
MAX_PIXELS = 160_000_000
PNG_OPTIMIZE_MAX_PIXELS = 12_000_000      # above this Pillow's optimize pass costs 2.5 to 13 s for 2 to 6 percent (M16 bench); zlib level 6 instead
MAX_BLEED_MM = 25.0
CROP_MARK_OFFSET_MM = 1.0                 # crop marks start this far outside the bleed edge, so a mark never prints into the bleed
CROP_MARK_LEN_MM = 5.0
CROP_MARK_W_MM = 0.1                      # 0.28 pt: the usual registration-mark weight
TRANSPARENT_MODES = ("page", "all")
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
FURNITURE = {"gm-legend": "Legend", "gm-scalebar": "Scale bar", "gm-north": "North arrow", "gm-inset": "Locator map", "gm-title": "Title",
             "gm-footer": "Footer: sources and notes", "gm-labels": "Labels", "gm-names": "Place names", "gm-contour-labels": "Contour labels",
             "gm-graticule": "Graticule", "gm-crop-marks": "Crop marks"}


class ExportError(Exception):
    pass


def options_from(export_spec: dict | None, overrides: dict | None = None) -> dict:
    """The export options in one form: {transparent: None|'page'|'all', bleed_mm: float, crop_marks: bool, pdfa: bool, inkscape: bool,
    outline_text: bool}, from the MapSpec's `export:` block with command-line `overrides` on top (a None override leaves the spec's value)."""
    e = dict(export_spec or {})
    for k, v in (overrides or {}).items():
        if v is not None:
            e[k] = v
    tr = e.get("transparent")
    tr = "page" if tr is True or tr == "outside" else (None if tr in (None, False, "none", "off") else str(tr))
    if tr is not None and tr not in TRANSPARENT_MODES:
        raise ExportError(f"transparent is page or all, not '{tr}'")
    bleed = float(e.get("bleed_mm") or 0.0)
    if not (0.0 <= bleed <= MAX_BLEED_MM):
        raise ExportError(f"a bleed of {bleed:g} mm is outside 0 to {MAX_BLEED_MM:g} mm (3 mm is usual)")
    marks = bool(e.get("crop_marks", False))
    return {"transparent": tr, "bleed_mm": bleed, "crop_marks": marks, "pdfa": bool(e.get("pdfa", False)),
            "inkscape": bool(e.get("inkscape", False)), "outline_text": bool(e.get("outline_text", False)), "social": bool(e.get("social", False))}


SOCIAL_WIDTH_PX = 2160              # 1.2.0: the social PNG's width (X shows it sharp at 1080 on a 2x screen)
SOCIAL_MAX_BYTES = 5_000_000        # X's image limit


def social_png(pdf_bytes: bytes, svg: str, props: dict, title: str, alt: str, *, width_px: int = SOCIAL_WIDTH_PX,
               max_bytes: int = SOCIAL_MAX_BYTES) -> tuple[bytes, dict]:
    """A PNG for a social post: `width_px` wide, under `max_bytes`. Full colour when it fits; else an adaptive 256-colour palette (the map's
    data colours are few and survive it); else the palette at half the width. Returns (png, {width, height, colours, bytes, step})."""
    from PIL import Image
    w_mm, _h = svg_size_mm(svg)
    dpi = width_px / (w_mm / 25.4)
    full = stamp_png(rasterize(pdf_bytes, dpi, svg), dpi, props, title, alt)
    if len(full) <= max_bytes:
        im = Image.open(io.BytesIO(full))
        return full, {"width": im.size[0], "height": im.size[1], "colours": "full", "bytes": len(full), "step": "full colour", "dpi": round(dpi, 2)}
    last = None
    for scale in (1.0, 0.5):
        src = full if scale == 1.0 else stamp_png(rasterize(pdf_bytes, dpi * scale, svg), dpi * scale, props, title, alt)
        im = Image.open(io.BytesIO(src)).convert("RGB")
        q = im.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        buf = io.BytesIO()
        q.save(buf, "PNG", optimize=True, dpi=(dpi * scale, dpi * scale))
        pal = stamp_png(buf.getvalue(), dpi * scale, props, title, alt)
        last = (pal, {"width": q.size[0], "height": q.size[1], "colours": 256, "bytes": len(pal), "dpi": round(dpi * scale, 2),
                      "step": "256-colour palette" + ("" if scale == 1.0 else " at half the width")})
        if len(pal) <= max_bytes:
            return last
    return last


# ---------------------------------------------------------------------------------------------------------------- SVG variants (M16)
def _drop_rect(svg: str, cls: str) -> str:
    return re.sub(r'<rect\b[^>]*\bclass="' + re.escape(cls) + r'"[^>]*/>', "", svg, count=1)


def transparent_svg(svg: str, mode: str = "page") -> str:
    """The sheet with no page fill (`page`), or also without the map frame's own background, the sea or page colour under the data (`all`)."""
    if mode not in TRANSPARENT_MODES:
        raise ExportError(f"transparent is page or all, not '{mode}'")
    out = _drop_rect(svg, "gm-page")
    if mode == "all":
        out = _drop_rect(out, "gm-frame-bg")
    return out


def frame_rect_mm(svg: str) -> tuple[float, float, float, float] | None:
    """(x, y, w, h) of the map frame, from its clip path."""
    m = re.search(r'<clipPath id="gm-clip"><rect x="([-0-9.]+)" y="([-0-9.]+)" width="([0-9.]+)" height="([0-9.]+)"', svg)
    return tuple(float(v) for v in m.groups()) if m else None


def brand_ink(svg: str) -> str:
    """The brand's text colour in the light (print) theme, for crop marks on the paper outside the bleed."""
    m = re.search(r'data-map-brand="([^"]+)"', svg)
    try:
        import brandlib as bl
        return str(bl.load_pack(m.group(1) if m else "acropolisdocs")["tokens"]["modes"]["print"]["label"])
    except Exception:  # noqa: BLE001 - a sheet without a brand stamp falls back to the house brand's ink
        import brandlib as bl
        return str(bl.load_pack("acropolisdocs")["tokens"]["modes"]["print"]["label"])


def bleed_svg(svg: str, bleed_mm: float, crop_marks: bool = False) -> tuple[str, dict]:
    """The sheet on a larger page: `bleed_mm` on every side, filled with the page colour, and, with crop marks, a further slug for the marks.
    Returns (svg, boxes) with boxes in mm from the page's lower-left corner: media, bleed and trim, as (x0, y0, x1, y1)."""
    W, H = svg_size_mm(svg)
    b = float(bleed_mm)
    slug = (CROP_MARK_OFFSET_MM + CROP_MARK_LEN_MM + 1.0) if crop_marks else 0.0
    pad = b + slug
    PW, PH = W + 2 * pad, H + 2 * pad
    m = re.search(r"<svg\b[^>]*>", svg)
    root = m.group(0)
    root = re.sub(r'viewBox="[^"]*"', f'viewBox="{-pad:g} {-pad:g} {PW:g} {PH:g}"', root, count=1)
    root = re.sub(r'\bwidth="[^"]*"', f'width="{PW:g}mm"', root, count=1)
    root = re.sub(r'\bheight="[^"]*"', f'height="{PH:g}mm"', root, count=1)
    body = svg[m.end():]

    def grow(mm):
        tag = mm.group(0)
        tag = re.sub(r'\bx="[^"]*"', f'x="{-b:g}"', tag, count=1)
        tag = re.sub(r'\by="[^"]*"', f'y="{-b:g}"', tag, count=1)
        tag = re.sub(r'\bwidth="[^"]*"', f'width="{W + 2 * b:g}"', tag, count=1)
        return re.sub(r'\bheight="[^"]*"', f'height="{H + 2 * b:g}"', tag, count=1)
    body = re.sub(r'<rect\b[^>]*\bclass="gm-page"[^>]*/>', grow, body, count=1)
    if crop_marks:
        o, L = b + CROP_MARK_OFFSET_MM, CROP_MARK_LEN_MM
        segs = []
        for x in (0.0, W):
            segs += [f"M{x:g} {-o:g}V{-o - L:g}", f"M{x:g} {H + o:g}V{H + o + L:g}"]
        for y in (0.0, H):
            segs += [f"M{-o:g} {y:g}H{-o - L:g}", f"M{W + o:g} {y:g}H{W + o + L:g}"]
        marks = (f'<g class="gm-crop-marks" fill="none" stroke="{brand_ink(svg)}" stroke-width="{CROP_MARK_W_MM:g}">'
                 f'<path d="{"".join(segs)}"/></g>')
        body = body[:body.rindex("</svg>")] + marks + "</svg>"
    boxes = {"media": (0.0, 0.0, PW, PH), "bleed": (slug, slug, PW - slug, PH - slug), "trim": (pad, pad, pad + W, pad + H),
             "bleed_mm": b, "crop_marks": bool(crop_marks), "sheet_mm": (W, H)}
    return svg[:m.start()] + root + body, boxes


def inkscape_svg(svg: str) -> str:
    """Every `gm-layer-*` group, the map group and the furniture groups as Inkscape layers: inkscape:groupmode="layer" and an inkscape:label,
    with the namespace declared on the root. Only those attributes are added; nothing else in the file changes."""
    if "xmlns:inkscape=" not in svg[:2000]:
        svg = re.sub(r"<svg\b", f'<svg xmlns:inkscape="{INKSCAPE_NS}"', svg, count=1)

    def label_for(attrs: str) -> str | None:
        gid = re.search(r'\bid="([^"]*)"', attrs)
        gid = gid.group(1) if gid else ""
        if gid == "gm-map":
            return "Map"
        if gid.startswith("gm-layer-"):
            lid = re.search(r'\bdata-layer="([^"]*)"', attrs)
            role = re.search(r'\bdata-role="([^"]*)"', attrs)
            name = lid.group(1) if lid else gid[len("gm-layer-"):]
            return f"Layer: {name}" + (f" ({role.group(1)})" if role else "")
        cls = re.search(r'\bclass="([^"]*)"', attrs)
        classes = cls.group(1).split() if cls else []
        if "gm-base" in classes:
            kind = next((c[len("gm-base-"):] for c in classes if c.startswith("gm-base-")), "")
            return f"Basemap: {kind.replace('-', ' ')}" if kind else "Basemap"
        for c in classes:
            if c in FURNITURE:
                return FURNITURE[c]
        return None

    def tag(mm):
        attrs = mm.group(1)
        if "inkscape:groupmode" in attrs:
            return mm.group(0)
        lab = label_for(attrs)
        if lab is None:
            return mm.group(0)
        safe = lab.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        return f'<g{attrs} inkscape:groupmode="layer" inkscape:label="{safe}">'
    head, sep, rest = svg.partition("<defs>")
    if not sep:
        return re.sub(r"<g\b([^>]*)>", tag, svg)
    defs, sep2, body = rest.partition("</defs>")
    return head + sep + defs + sep2 + re.sub(r"<g\b([^>]*)>", tag, body)


def strip_inkscape(svg: str) -> str:
    """inkscape_svg undone: what MAP-OUT-017 compares with the master SVG."""
    svg = svg.replace(f' xmlns:inkscape="{INKSCAPE_NS}"', "", 1)
    return re.sub(r' inkscape:groupmode="layer" inkscape:label="[^"]*"', "", svg)


# ---------------------------------------------------------------------------------------------------------------- outlined text (M16)
class _Face:
    """Inter at one weight, for drawing glyph outlines: the glyph set, advances, the `kern` pairs of GPOS and the `tnum` digits of GSUB."""

    def __init__(self, weight: int, path=None):
        from fontTools.ttLib import TTFont
        from fontTools.varLib import instancer
        import textmeasure as tm
        f = TTFont(str(path or tm.font_file()))             # 1.12.0: a style pack's own face (outline_text_svg), Inter otherwise
        if "fvar" in f:
            axes = {a.axisTag: a for a in f["fvar"].axes}
            loc = {tag: a.defaultValue for tag, a in axes.items() if tag != "wght"}      # an optical-size or other axis stays at its default
            if "wght" in axes:
                loc["wght"] = max(axes["wght"].minValue, min(axes["wght"].maxValue, float(weight)))
            f = instancer.instantiateVariableFont(f, loc, inplace=False)
        self.font = f
        self.upm = f["head"].unitsPerEm
        self.cmap = f.getBestCmap()
        self.glyphs = f.getGlyphSet()
        self.hmtx = f["hmtx"]
        self.pairs, self.classes = self._kerning(f)
        self.tnum = self._single_subst(f, "tnum")

    @staticmethod
    def _lookups(table, feature: str) -> list:
        if table is None or not getattr(table.table, "FeatureList", None):
            return []
        idx = set()
        for fr in table.table.FeatureList.FeatureRecord:
            if fr.FeatureTag == feature:
                idx.update(fr.Feature.LookupListIndex)
        out = []
        for i in sorted(idx):
            lk = table.table.LookupList.Lookup[i]
            for st in lk.SubTable:
                if lk.LookupType in (7, 9) and hasattr(st, "ExtSubTable"):          # GSUB 7 and GPOS 9 are extensions
                    st = st.ExtSubTable
                out.append(st)
        return out

    def _kerning(self, f):
        pairs: dict = {}
        classes: list = []
        for st in self._lookups(f.get("GPOS") if "GPOS" in f else None, "kern"):
            if getattr(st, "LookupType", 2) != 2:
                continue
            cov = st.Coverage.glyphs
            if st.Format == 1:
                for g1, ps in zip(cov, st.PairSet, strict=True):
                    for rec in ps.PairValueRecord:
                        v = getattr(rec.Value1, "XAdvance", 0) if rec.Value1 else 0
                        if v:
                            pairs.setdefault((g1, rec.SecondGlyph), v)
            elif st.Format == 2:
                classes.append((set(cov), st.ClassDef1.classDefs, st.ClassDef2.classDefs, st.Class1Record))
        return pairs, classes

    def kern(self, a: str, b: str) -> int:
        v = self.pairs.get((a, b))
        if v is not None:
            return v
        for cov, cd1, cd2, recs in self.classes:
            if a in cov:
                r = recs[cd1.get(a, 0)].Class2Record[cd2.get(b, 0)]
                return int(getattr(r.Value1, "XAdvance", 0) or 0) if r.Value1 else 0
        return 0

    def _single_subst(self, f, feature: str) -> dict:
        out: dict = {}
        for st in self._lookups(f.get("GSUB") if "GSUB" in f else None, feature):
            if hasattr(st, "mapping"):
                out.update(st.mapping)
        return out

    def glyph(self, ch: str, tnum: bool) -> str:
        g = self.cmap.get(ord(ch)) or self.cmap.get(0xFFFD) or ".notdef"
        return self.tnum.get(g, g) if tnum else g


_FACES: dict = {}


def _face(weight: int, path=None) -> _Face:
    w = min((400, 500, 600, 700), key=lambda v: abs(v - int(weight)))
    key = (str(path) if path else None, w)
    if key not in _FACES:
        _FACES[key] = _Face(w, path)
        _FACES[key].key = key
    return _FACES[key]


_HB: dict = {}


def _hb_font(fc: "_Face", weight: int):
    """1.0.0 (TODO M16): a HarfBuzz font for the instanced face, when uharfbuzz is installed (optional); None otherwise."""
    weight = (getattr(fc, "key", (None, weight))[0], weight)
    if weight in _HB:
        return _HB[weight]
    try:
        import io
        import uharfbuzz as hb
        buf = io.BytesIO()
        flavor = fc.font.flavor
        fc.font.flavor = None                         # HarfBuzz reads plain sfnt, not the WOFF2 the plugin ships
        try:
            fc.font.save(buf)
        finally:
            fc.font.flavor = flavor
        _HB[weight] = hb.Font(hb.Face(hb.Blob(buf.getvalue())))
    except Exception:  # noqa: BLE001 - not installed, or this build cannot load the font: the fontTools path below
        _HB[weight] = None
    return _HB[weight]


def _shape(fc: "_Face", weight: int, s: str, tnum: bool):
    """[(glyph name, x advance, x offset, y offset)] in font units, shaped by HarfBuzz with kern, liga, calt (and tnum when asked): the
    ligatures and contextual forms (Inter's arrows from "->", for one) come out as the live text draws them. None without uharfbuzz."""
    f = _hb_font(fc, weight)
    if f is None:
        return None
    import uharfbuzz as hb
    b = hb.Buffer()
    b.add_str(s)
    b.guess_segment_properties()
    hb.shape(f, b, {"kern": True, "liga": True, "calt": True, "tnum": bool(tnum)})
    order = fc.font.getGlyphOrder()
    return [(order[i.codepoint], p.x_advance, p.x_offset, p.y_offset) for i, p in zip(b.glyph_infos, b.glyph_positions, strict=True)]


def text_path(s: str, x: float, y: float, size_mm: float, weight: int = 400, anchor: str = "start", tnum: bool = False,
              tracking_mm: float = 0.0, face_file=None) -> tuple[str, float]:
    """(path data, advance in mm) for `s` set in Inter at `size_mm`, its baseline starting at (x, y) as SVG's text-anchor places it, kerned;
    shaped by HarfBuzz (ligatures and contextual forms too) when uharfbuzz is installed."""
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    fc = _face(weight, face_file)
    k = size_mm / fc.upm
    shaped = _shape(fc, min((400, 500, 600, 700), key=lambda v: abs(v - int(weight))), s, tnum)
    if shaped is not None:
        names = [g for g, _a, _dx, _dy in shaped]
        adv = [a * k + tracking_mm for _g, a, _dx, _dy in shaped]
        offs = [(dx * k, dy * k) for _g, _a, dx, dy in shaped]
    else:
        names = [fc.glyph(ch, tnum) for ch in s]
        offs = [(0.0, 0.0)] * len(names)
        adv = []
        for i, g in enumerate(names):
            a = fc.hmtx[g][0] * k if g in fc.hmtx.metrics else 0.0
            if i + 1 < len(names):
                a += fc.kern(g, names[i + 1]) * k
            adv.append(a + tracking_mm)
    total = sum(adv) - (tracking_mm if names else 0.0)
    x0 = x - (total / 2 if anchor == "middle" else total if anchor == "end" else 0.0)
    pen = SVGPathPen(fc.glyphs, ntos=lambda v: (f"{v:.3f}".rstrip("0").rstrip(".") or "0"))
    cx = x0
    for g, a, (dx, dy) in zip(names, adv, offs, strict=True):
        if g in fc.glyphs:
            fc.glyphs[g].draw(TransformPen(pen, (k, 0, 0, -k, cx + dx, y - dy)))
        cx += a
    return pen.getCommands(), total


PAINT_ORDER = re.compile(r'<text\b(?P<a>[^>]*?)\spaint-order\s*=\s*"(?:stroke|stroke fill|stroke markers fill|stroke fill markers)"(?P<b>[^>]*)>(?P<body>.*?)</text>', re.S)
PAINT_ORDER_STYLE = re.compile(r'<text\b(?P<a>[^>]*?)\sstyle\s*=\s*"(?P<st>[^"]*paint-order\s*:\s*stroke[^"]*)"(?P<b>[^>]*)>(?P<body>.*?)</text>', re.S)


def split_paint_order(svg: str) -> tuple[str, int]:
    """1.19.0: a <text> haloed with paint-order="stroke" (text a person or a script added to the map) prints as a white blob
    through the PDF path: WeasyPrint ignores paint-order and strokes over the fill. Each such text becomes the map's own two-element halo,
    the stroked copy (halo colour for fill and stroke) under an unstroked copy in the text's fill. Returns (svg, texts rewritten)."""
    n = 0

    def attr(a: str, k: str):
        m = re.search(r'\s' + k + r'\s*=\s*"([^"]*)"', a)
        return m.group(1) if m else None

    def drop(a: str, keys) -> str:
        for k in keys:
            a = re.sub(r'\s' + k + r'\s*=\s*"[^"]*"', "", a)
        return a

    def rewrite(attrs: str, body: str) -> str | None:
        nonlocal n
        stroke = attr(attrs, "stroke")
        if not stroke or stroke == "none":
            return None
        n += 1
        base = drop(attrs, ("stroke", "stroke-width", "stroke-linejoin", "stroke-opacity", "fill", "id"))
        halo = f'<text{base} fill="{stroke}" stroke="{stroke}" stroke-width="{attr(attrs, "stroke-width") or "0.3"}" stroke-linejoin="round" aria-hidden="true">{body}</text>'
        ink = f'<text{drop(attrs, ("stroke", "stroke-width", "stroke-linejoin", "stroke-opacity"))}>{body}</text>'
        return halo + ink

    def sub_attr(m):
        out = rewrite(m.group("a") + m.group("b"), m.group("body"))
        return out if out is not None else m.group(0)

    def sub_style(m):
        st = m.group("st")
        decl = dict((k.strip(), v.strip()) for k, v in (x.split(":", 1) for x in st.split(";") if ":" in x))
        a = m.group("a") + m.group("b")
        for k in ("stroke", "stroke-width", "stroke-linejoin", "fill"):
            if k in decl and attr(a, k) is None:
                a += f' {k}="{decl[k]}"'
        rest = "; ".join(f"{k}: {v}" for k, v in decl.items() if k not in ("paint-order", "stroke", "stroke-width", "stroke-linejoin", "fill"))
        a = a + (f' style="{rest}"' if rest else "")
        out = rewrite(a, m.group("body"))
        return out if out is not None else m.group(0)

    svg = PAINT_ORDER.sub(sub_attr, svg)
    svg = PAINT_ORDER_STYLE.sub(sub_style, svg)
    return svg, n


def outline_text_svg(svg: str, style=None) -> tuple[str, dict]:
    """1.12.0: under a style pack that brings its own faces (`style`, a map_style.Style) each text is outlined in the face it is set in: the
    title face on `.gm-r-title`, the label face on `.gm-r-label`, the body face elsewhere; a role the pack leaves to the brand stays Inter.

    Every <text> drawn as Inter glyph outlines: a <path> with the text's own paint, transform, id and data attributes. A text's fill pass
    becomes a group whose accessible name and <title> are the words; its halo pass (a stroked copy under it) is a path hidden from screen
    readers. The words are also listed in the root <metadata> (geo:outlined_text), and the @font-face is dropped: nothing needs Inter.
    Returns (svg, {texts, halos, chars})."""
    from lxml import etree
    SVG = "{http://www.w3.org/2000/svg}"
    root = etree.fromstring(svg.encode("utf-8"), etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True))
    stats = {"texts": 0, "halos": 0, "chars": 0}
    words: list[str] = []
    keep = ("fill", "fill-opacity", "stroke", "stroke-width", "stroke-linejoin", "stroke-opacity", "opacity", "transform", "id", "visibility")
    def face_for(classes: str):
        if style is None or getattr(style, "fonts", "brand") == "brand":
            return None
        role = "title" if "gm-r-title" in classes else "label" if "gm-r-label" in classes else "body"
        f = (style.type or {}).get(role) or (style.type or {}).get("body")
        if not f or f.get("brand") or not f.get("file"):
            return None
        p = Path(style.dir) / f["file"]
        return p if p.is_file() else None

    stats["faces"] = set()
    for el in list(root.iter(SVG + "text")):
        s = "".join(el.itertext())
        a = el.attrib
        if not s.strip():
            el.getparent().remove(el)
            continue
        size = float(a.get("font-size") or 3.0)
        ff = face_for(a.get("class") or "")
        stats["faces"].add(ff.name if ff else "Inter")
        d, _w = text_path(s, float(a.get("x") or 0), float(a.get("y") or 0), size, int(float(a.get("font-weight") or 400)),
                          a.get("text-anchor") or "start", "gm-num" in (a.get("class") or ""), float(a.get("letter-spacing") or 0), face_file=ff)
        path = etree.Element(SVG + "path")
        path.set("d", d or "M0 0")
        for k_ in keep:
            if a.get(k_) is not None and k_ != "id":
                path.set(k_, a.get(k_))
        halo = a.get("stroke") not in (None, "none")
        if halo:
            path.set("class", "gm-outlined-halo")
            path.set("aria-hidden", "true")
            for k_, v in a.items():
                if k_.startswith("data-"):
                    path.set(k_, v)
            stats["halos"] += 1
            new = path
        else:
            new = etree.Element(SVG + "g")
            new.set("class", "gm-outlined")
            new.set("role", "img")
            new.set("aria-label", s)
            for k_, v in a.items():
                if k_ == "id" or k_.startswith("data-"):
                    new.set(k_, v)
            t_ = etree.SubElement(new, SVG + "title")
            t_.text = s
            new.append(path)
            stats["texts"] += 1
            stats["chars"] += len(s)
            words.append(s)
        new.tail = el.tail
        el.getparent().replace(el, new)
    for st in root.iter(SVG + "style"):
        if st.text and "@font-face" in st.text:
            st.text = re.sub(r"@font-face\s*\{.*?\}\s*", "", st.text, flags=re.S)
    GEO = "{https://acropolisdocs.com/ns/geo-mapping#}"
    RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
    desc = root.find(".//" + RDF + "Description")
    if desc is not None:
        ot = etree.SubElement(desc, GEO + "outlined_text")
        ot.text = "\n".join(words)
    root.set("data-text-outlined", "true")
    stats["faces"] = sorted(stats["faces"])
    return etree.tostring(root, encoding="unicode"), stats


def _fixed_or_now() -> dt.datetime:
    fixed = os.environ.get("GMAP_FIXED_DATE")
    if fixed:
        return dt.datetime.fromisoformat(fixed).replace(tzinfo=dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def svg_size_mm(svg: str) -> tuple[float, float]:
    """The sheet size from the root element's viewBox (its origin may be negative: a page with bleed, M16)."""
    root = re.search(r"<svg\b[^>]*>", svg)
    m = re.search(r'viewBox="(-?[0-9.]+) (-?[0-9.]+) ([0-9.]+) ([0-9.]+)"', root.group(0)) if root else None
    if not m:
        raise ExportError("the SVG has no viewBox, so its sheet size is unknown")
    return float(m.group(3)), float(m.group(4))


def to_pdf_bytes(svg: str, title: str = "", *, pdfa: bool = False) -> bytes:
    """Vector PDF of exactly the sheet size. Fonts come from the @font-face inside the SVG, copied to the page. `pdfa` asks WeasyPrint for its
    PDF/A-2b variant (PDF 1.7, an sRGB output intent, the pdfaid XMP), which stamp_pdf then completes."""
    import pdf_stack
    W, H = svg_size_mm(svg)
    faces = "\n".join(re.findall(r"@font-face\s*\{.*?\}\s*", svg, re.S))
    safe = re.sub(r"[<>&]", "", title or "Map")
    html = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{safe}</title><style>{faces}'
            f"@page{{size:{W}mm {H}mm;margin:0}}html,body{{margin:0;padding:0;font-family:Inter,sans-serif}}"
            f"svg{{display:block;width:{W}mm;height:{H}mm}}</style></head><body>{svg}</body></html>")
    return pdf_stack.html_to_pdf(html, pdf_variant="pdf/a-2b" if pdfa else None)


def stamp_pdf(raw: bytes, props: dict, title: str, subject: str = "", *, pdfa: bool = False, boxes: dict | None = None) -> bytes:
    """Info dictionary plus XMP carrying the hidden accreditation. Dates are fixed when GMAP_FIXED_DATE is set.

    `boxes` (from bleed_svg) sets the page's BleedBox and TrimBox. With `pdfa` the Info entries that have an XMP twin (Title, Author, Subject,
    Creator, Producer, the two dates) are written so the two agree, as PDF/A requires: the subject is dc:description, the creator tool is the
    Info Creator, and the accreditation's address and the brand pack go into dc:relation instead of dc:description. (Without `pdfa` the
    mirroring pikepdf does leaves /Subject as the accreditation line, as every PDF before M16 had it.)"""
    import pikepdf
    now = _fixed_or_now()
    stamp = now.strftime("D:%Y%m%d%H%M%S+00'00'")
    iso = now.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    pdf = pikepdf.open(io.BytesIO(raw))
    info = props["Info"]
    x = props["XMP"]
    subj = subject or info.get("Subject", "")
    with pdf:
        di = pdf.docinfo
        di[pikepdf.Name.Title] = title
        di[pikepdf.Name.Author] = info["Author"]
        di[pikepdf.Name.Creator] = x["creator_tool"] if pdfa else info["Creator"]
        di[pikepdf.Name.Producer] = info["Producer"]
        di[pikepdf.Name.Subject] = subj
        di[pikepdf.Name.CreationDate] = stamp
        di[pikepdf.Name.ModDate] = stamp
        di[pikepdf.Name("/Accreditation")] = x["accreditation"]
        di[pikepdf.Name("/AccreditationURL")] = x["accreditation_url"]
        di[pikepdf.Name("/BrandPack")] = x["brand_pack"]
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:          # pikepdf mirrors each XMP twin into the Info dictionary
            meta["dc:title"] = title
            meta["dc:creator"] = [info["Author"]]
            meta["dc:publisher"] = [x["accreditation"]]
            meta["xmp:CreatorTool"] = x["creator_tool"]
            meta["xmp:CreateDate"] = iso
            if pdfa:
                meta["dc:description"] = subj
                meta["dc:relation"] = [x["accreditation_url"], f"brand pack {x['brand_pack']}"]
                meta["xmp:ModifyDate"] = iso
                meta["xmp:MetadataDate"] = iso
                meta["pdf:Producer"] = info["Producer"]
            else:
                meta["dc:description"] = f"{x['accreditation_url']} | {x['brand_pack']}"
        if boxes:
            pg = pdf.pages[0]
            pg.obj[pikepdf.Name.BleedBox] = pikepdf.Array([round(v * PT_PER_MM, 4) for v in boxes["bleed"]])
            pg.obj[pikepdf.Name.TrimBox] = pikepdf.Array([round(v * PT_PER_MM, 4) for v in boxes["trim"]])
        out = io.BytesIO()
        pdf.save(out, deterministic_id=True)
    return out.getvalue()


def rasterize(pdf_bytes: bytes, dpi: float, svg: str | None = None, *, alpha: bool = False) -> bytes:
    """PDF to PNG bytes at `dpi`. pypdfium2 first (the acropolisdocs page rasterizer); then pdftoppm; headless Chromium when neither is there.
    `alpha` keeps what the page leaves unpainted see-through (RGBA); pdftoppm cannot, so a transparent PNG goes to Chromium without pdfium."""
    if not (MIN_DPI <= dpi <= MAX_DPI):
        raise ExportError(f"dpi {dpi:g} is outside {MIN_DPI}-{MAX_DPI}")
    W, H = svg_size_mm(svg) if svg else (None, None)
    if W and (W / MM_PER_IN * dpi) * (H / MM_PER_IN * dpi) > MAX_PIXELS:
        raise ExportError("the requested size is too large to rasterize")
    import pdf_stack
    if pdf_stack.pdfium_available():
        try:
            return nominal_pixels(pdf_stack.render_png(pdf_bytes, dpi, alpha=alpha), W, H, dpi)
        except Exception:  # noqa: BLE001
            pass                                           # fall through to pdftoppm
    if alpha:
        if svg is not None:
            return _chromium_png(svg, dpi, alpha=True)
        raise ExportError("a transparent PNG needs pypdfium2 or Playwright Chromium; pdftoppm draws on white")
    exe = shutil.which("pdftoppm")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "m.pdf"
        src.write_bytes(pdf_bytes)
        if exe:
            r = subprocess.run([exe, "-r", f"{dpi:g}", "-png", "-singlefile", "-aa", "yes", "-aaVector", "yes", str(src), str(Path(td) / "m")],
                               capture_output=True, text=True, timeout=300)
            if r.returncode != 0 or not (Path(td) / "m.png").is_file():
                raise ExportError(f"pdftoppm failed: {r.stderr.strip()[:200]}")
            return (Path(td) / "m.png").read_bytes()
    if svg is not None:
        return _chromium_png(svg, dpi)
    raise ExportError("no rasterizer found: install pypdfium2, poppler (pdftoppm) or Playwright Chromium; run the doctor to see what is missing")


def nominal_pixels(png: bytes, w_mm: float | None, h_mm: float | None, dpi: float) -> bytes:
    """3.4.0: a sheet whose size in millimetres is rounded (the 16x9 slide's 338.67 mm) comes out one pixel over its nominal size
    at some dpi (3841 x 2160 at 288 dpi). The one extra column or row (a sliver of the page edge, never the map) is cut so the PNG is
    3840 x 2160 as the slide is."""
    if not w_mm or not h_mm:
        return png
    import io

    from PIL import Image
    import math
    im = Image.open(io.BytesIO(png))
    xw, xh = w_mm / MM_PER_IN * dpi, h_mm / MM_PER_IN * dpi
    # only a size a hair over a whole pixel (338.67 mm at 288 dpi is 3840.03 px) is cut back; a real fraction (A4 at 72 dpi, 595.3 px) keeps
    # the rasterizer's own rounding up, as every earlier PNG and the golden pictures have it
    tw = math.floor(xw) if 0 < xw - math.floor(xw) < 0.1 else im.width
    th = math.floor(xh) if 0 < xh - math.floor(xh) < 0.1 else im.height
    if (im.width, im.height) == (tw, th) or not (0 <= im.width - tw <= 1 and 0 <= im.height - th <= 1):
        return png
    out = io.BytesIO()
    im.crop((0, 0, tw, th)).save(out, format="PNG", **({"dpi": im.info["dpi"]} if "dpi" in im.info else {}))
    return out.getvalue()


def _chromium_png(svg: str, dpi: float, alpha: bool = False) -> bytes:
    gc.use_plugin_browsers()  # 5.20.0 (run day 2, platform item 4): Chromium from the plugin's folder on Windows
    from playwright.sync_api import sync_playwright
    W, H = svg_size_mm(svg)
    scale = dpi / 96.0
    wpx, hpx = W / MM_PER_IN * 96, H / MM_PER_IN * 96
    if wpx * hpx * scale * scale > MAX_PIXELS:
        raise ExportError("the requested size is too large for the fallback rasterizer")
    with sync_playwright() as p:
        b = gc.launch_chromium(p)
        pg = b.new_page(viewport={"width": round(wpx), "height": round(hpx)}, device_scale_factor=scale)
        pg.set_content(f'<html><body style="margin:0{";background:transparent" if alpha else ""}">{svg}</body></html>')
        pg.wait_for_timeout(200)
        data = pg.screenshot(type="png", clip={"x": 0, "y": 0, "width": wpx, "height": hpx}, omit_background=alpha)
        b.close()
    return data


def stamp_png(png: bytes, dpi: float, props: dict, title: str, alt: str) -> bytes:
    """DPI plus text chunks (accreditation hidden, alt text for screen readers). Pixels are untouched (an alpha channel is kept).
    Up to PNG_OPTIMIZE_MAX_PIXELS Pillow's optimize pass; above it zlib level 6 (see the module docstring for the measurements)."""
    from PIL import Image, PngImagePlugin
    im = Image.open(io.BytesIO(png))
    info = PngImagePlugin.PngInfo()
    for k, v in props["tEXt"].items():
        info.add_text(k, str(v))
    info.add_text("Title", title)
    if alt:
        info.add_text("Description", alt)
    info.add_text("Creation Time", _fixed_or_now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    out = io.BytesIO()
    if im.size[0] * im.size[1] > PNG_OPTIMIZE_MAX_PIXELS:
        im.save(out, "PNG", pnginfo=info, dpi=(dpi, dpi), compress_level=6)
    else:
        import map_plan as _mp                     # 5.8.0: a frame of a video is not kept as a file, so it skips the slow optimize pass
        frames = bool((getattr(_mp, "_SESSION", None) or {}).get("frames"))      # set by animate.render_frames
        im.save(out, "PNG", pnginfo=info, dpi=(dpi, dpi), **({"compress_level": 6} if frames else {"optimize": True}))
    return out.getvalue()


def _variant_stem(stem: str, tag: str) -> str:
    """`<prefix><id>_<template>_<tag>_v<date>`: a variant keeps the naming convention, with its tag before the version date."""
    return re.sub(r"(_v\d{8})$", rf"_{tag}\1", stem) if re.search(r"_v\d{8}$", stem) else f"{stem}_{tag}"


def export(svg: str, out_dir: Path, stem: str, formats: list[str], *, props: dict, title: str, alt: str, dpi: float, subject: str = "",
           options: dict | None = None, style=None) -> dict:
    """Write the requested formats next to each other. Returns {files: [...], dpi, size_mm, options, variants}.

    `options` (options_from): a transparent PNG, a PDF with bleed (and crop marks), PDF/A-2b, the SVG as Inkscape layers and an outlined-text SVG.
    The PNG is always the sheet's own size (never the bleed); `svg` in `formats` writes <stem>.svg here (build_map writes its own)."""
    gc.ledger_start_lazy("map_export.export")
    out_dir.mkdir(parents=True, exist_ok=True)
    opt = options_from(None, options or {})              # idempotent: options already in this form pass through unchanged
    res = {"files": [], "dpi": dpi, "size_mm": svg_size_mm(svg), "options": opt, "variants": {}, "title": title}
    plain = None

    def plain_pdf():
        nonlocal plain
        if plain is None:
            plain = stamp_pdf(to_pdf_bytes(svg, title, pdfa=opt["pdfa"]), props["pdf"], title, subject, pdfa=opt["pdfa"])
        return plain
    if "pdf" in formats:
        p = out_dir / f"{stem}.pdf"
        if opt["bleed_mm"] or opt["crop_marks"]:
            bsvg, boxes = bleed_svg(svg, opt["bleed_mm"], opt["crop_marks"])
            p.write_bytes(stamp_pdf(to_pdf_bytes(bsvg, title, pdfa=opt["pdfa"]), props["pdf"], title, subject, pdfa=opt["pdfa"], boxes=boxes))
            res["variants"]["bleed"] = {"file": str(p), **{k: list(v) if isinstance(v, tuple) else v for k, v in boxes.items()}}
        else:
            p.write_bytes(plain_pdf())
        res["files"].append(str(p))
        if opt["pdfa"]:
            # 5.20.2 (run day 4, item 10): the PDF/A took the plain PDF's name, so asking for one replaced the other; it is a file of its
            # own now (<stem>_pdfa_v<date>.pdf, with the same bleed and boxes), listed after the PDF of the stem's own name
            pa = out_dir / f"{_variant_stem(stem, 'pdfa')}.pdf"
            pa.write_bytes(p.read_bytes())
            res["variants"]["pdfa"] = {"file": str(pa), "part": 2, "conformance": "B"}
            res["files"].append(str(pa))
    if "png" in formats:
        p = out_dir / f"{stem}.png"
        p.write_bytes(stamp_png(rasterize(plain_pdf(), dpi, svg), dpi, props["png"], title, alt))
        if opt["transparent"]:
            # 5.20.2 (run day 4, item 10): the transparent PNG replaced the plain one under the same name; it is <stem>_transparent_v<date>.png
            tp = out_dir / f"{_variant_stem(stem, 'transparent')}.png"
            tsvg = transparent_svg(svg, opt["transparent"])
            tpdf = stamp_pdf(to_pdf_bytes(tsvg, title), props["pdf"], title, subject)
            tp.write_bytes(stamp_png(rasterize(tpdf, dpi, tsvg, alpha=True), dpi, props["png"], title, alt))
            res["variants"]["transparent"] = {"file": str(tp), "mode": opt["transparent"], "frame_mm": list(frame_rect_mm(svg) or ())}
            res["files"].append(str(tp))
        res["files"].append(str(p))
    if opt.get("social"):
        p = out_dir / f"{_variant_stem(stem, 'social')}.png"
        data, info = social_png(plain_pdf(), svg, props["png"], title, alt)
        p.write_bytes(data)
        res["variants"]["social"] = {"file": str(p), **info}
        res["files"].append(str(p))
    if "svg" in formats or opt["inkscape"]:
        p = out_dir / f"{stem}.svg"
        p.write_text(inkscape_svg(svg) if opt["inkscape"] else svg, encoding="utf-8")
        if opt["inkscape"]:
            res["variants"]["inkscape"] = {"file": str(p)}
        if str(p) not in res["files"]:
            res["files"].append(str(p))
    if opt["outline_text"]:
        osvg, stats = outline_text_svg(svg, style)
        p = out_dir / f"{_variant_stem(stem, 'outlined')}.svg"
        p.write_text(osvg, encoding="utf-8")
        res["variants"]["outlined"] = {"file": str(p), **stats}
        res["files"].append(str(p))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--svg")
    ap.add_argument("--animate", metavar="ATLAS_DIR", help="an atlas-by-time folder: write an animated GIF and an MP4 of its periods (animate.py)")
    ap.add_argument("--out", help="the folder (or file) to write to; 5.11.0 (J22): with --svg it defaults to the SVG's own folder")
    ap.add_argument("--formats", help="pdf,png for --svg (the default); gif,mp4 for --animate (the default)")
    ap.add_argument("--dpi", type=float, default=300)
    ap.add_argument("--sizes", default="square,slide", help="--animate: square (1080 x 1080), portrait (1080 x 1350) and/or slide (1920 x 1080); 5.22.0: auto, the one that fits the map's box")
    ap.add_argument("--hold", type=float, help="--animate: seconds each period stays on screen (5.24.4: by default the run is about 30 s)")
    ap.add_argument("--last-hold", type=float, default=3.0, help="--animate: seconds the last period stays")
    ap.add_argument("--brand")
    ap.add_argument("--jobs", default="auto", help="5.9.0, --animate: frames drawn at once (worker processes), or auto")
    ap.add_argument("--fresh", action="store_true", help="5.9.0, --animate: draw every frame again, not the ones kept in OUT/.frames")
    ap.add_argument("--fade", type=float, default=0.0, help="5.10.0, --animate: seconds each period dissolves into the next (0: a cut)")
    ap.add_argument("--timeline", help="5.8.0, --animate: a timeline with a chart: block, drawn on every period's frame (story and counters stay with --story)")
    ap.add_argument("--draw", metavar="MAP.svg", help="5.16.0: the built map drawn line by line, as by a fast pen: an MP4 and a page that plays it "
                    "(drawon.py; --timeline T.yaml with a draw: block, --duration, --size, --formats mp4,html,gif)")
    ap.add_argument("--flythrough", metavar="PAGE.html", help="1.6.0: a video flown over a 3D web page (flythrough.py); run it through map-run")
    ap.add_argument("--timelapse", metavar="PAGE.html", help="1.14.0: a video of a MapLibre page's time slider played from its own view (flythrough --slider)")
    ap.add_argument("--events", metavar="MAP.yaml", help="1.14.0: an event-timeline video over the map: a point layer's events in time order (events_anim.py)")
    ap.add_argument("--external", metavar="FILE", help="1.16.0: QA, required credits and provenance for a PNG or MP4 made outside the pipeline (with --spec)")
    ap.add_argument("--h3-cells", metavar="MAP.yaml", help="2.6.0 (H-06): write an h3 layer's cells (--layer ID) to --out: .csv/.parquet ids only, .gpkg/.fgb/.geojson polygons")
    ap.add_argument("--layer", help="with --h3-cells: the layer id")
    ap.add_argument("--story", metavar="MAP.yaml", help="1.16.0: a story video over the map from a --timeline (story line, counters, feature events)")
    add_option_flags(ap)
    if argv is None:
        argv = sys.argv[1:]
    if "--external" in argv:                   # 1.16.0: QA, credits and provenance for a file made outside the pipeline
        import external_qa as xq
        i = argv.index("--external")
        return xq.main([argv[i + 1]] + argv[:i] + argv[i + 2:])
    if "--story" in argv:                      # 1.16.0: the events video with a timeline and no point layer
        import events_anim as ev
        i = argv.index("--story")
        return ev.main([argv[i + 1]] + argv[:i] + argv[i + 2:])
    if "--timelapse" in argv:                  # 1.14.0: the flythrough capture holding the page's view, stepping its slider
        import flythrough as fl
        i = argv.index("--timelapse")
        return fl.main([argv[i + 1], "--slider"] + argv[:i] + argv[i + 2:])
    if "--animate" in argv and "--views" in argv:   # 5.13.0 (C1): a camera over a print map, from a views file (views_anim.py)
        import views_anim as va
        i = argv.index("--views")
        rest = [x for j, x in enumerate(argv) if j not in (i, i + 1) and x != "--animate"]
        spec = rest.pop(rest.index("--spec") + 1) if "--spec" in rest else None
        rest = [x for x in rest if x != "--spec"]
        if not spec:
            print("map_export: --animate --views needs --spec MAP.yaml", file=sys.stderr)
            return gc.EXIT_USAGE
        return va.main([spec, argv[i + 1]] + rest)
    if "--animate" in argv and "--frames" in argv:  # 5.22.0 (run day 3, item 9): a time-lapse from a series of raster files (raster_series.py)
        import raster_series as rs
        rest = [x for x in argv if x != "--animate"]
        spec = rest.pop(rest.index("--spec") + 1) if "--spec" in rest else None
        rest = [x for x in rest if x != "--spec"]
        if not spec:
            print("map_export: --animate --frames needs --spec MAP.yaml (the map that draws one of the files)", file=sys.stderr)
            return gc.EXIT_USAGE
        return rs.main([spec] + rest)
    if "--events" in argv:                     # 1.14.0: its own options (--layer, --time-field, --highlight, --counter, ...)
        import events_anim as ev
        i = argv.index("--events")
        return ev.main([argv[i + 1]] + argv[:i] + argv[i + 2:])
    if "--draw" in argv:                       # 5.16.0: the built map drawn line by line by a fast pen (drawon.py)
        import drawon
        i = argv.index("--draw")
        return drawon.main([argv[i + 1]] + argv[:i] + argv[i + 2:])
    if "--flythrough" in argv:                 # 1.6.0 (R4-FLY): its own options (--path, --chapters, --orbit, --size, --quality, --resume, ...)
        import flythrough as fl
        i = argv.index("--flythrough")
        return fl.main([argv[i + 1]] + argv[:i] + argv[i + 2:])
    ap.add_argument("--spec", help="5.24.0: the MapSpec (with --retemplate: the map built again at that template; with --svg: the map the "
                                   "SVG was built from, when its record does not say)")
    ap.add_argument("--retemplate", "--template", dest="retemplate", metavar="TEMPLATE", action="append", help="5.24.0: the map built again from --spec at this template (16x9-slide, "
                    "tabloid-landscape, custom:WxH), into its own folder under --out, never over the build's picture and record; "
                    "recorded as an export of the graded map when the sheet has the same shape, else as a new picture to grade. 5.25.7: a comma "
                    "list (square-social,portrait-social) or the flag again builds each, each in a folder of its name under --out")
    ap.add_argument("--allow-restricted-data", action="store_true", help="5.24.0, with --h3-cells: write the cells although the layer's licence "
                    "does not allow its data to be passed on (only when you hold the right to share it)")
    ap.add_argument("--include-confidential", action="store_true", help="5.24.0, with --h3-cells: write the cells of a layer that is not "
                    "public (internal, restricted-license, client-confidential) after you have confirmed it may leave")
    ap.add_argument("--strict", action="store_true", help="5.24.0: a blocked export leaves no files (its record says why)")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    if a.retemplate:                           # 5.24.0 (spec one-contract W2, W4; audits RM-10, SK-02): a new template of a job's map
        if not a.spec or not a.out:
            print("map_export: --retemplate TEMPLATE needs --spec MAP.yaml and --out DIR", file=sys.stderr)
            return gc.EXIT_USAGE
        # 5.25.7 (run 16, 46-5): one picture a call; a square, a portrait and a slide of one map took three runs. --retemplate takes a
        # comma list (or is given again), each sheet built into its own folder and said in turn; the exit is the worst of them
        tpls = list(dict.fromkeys(t.strip() for x in a.retemplate for t in str(x).split(",") if t.strip()))
        worst = gc.EXIT_OK
        for tpl_ in tpls:
            out_ = a.out if len(tpls) == 1 else str(Path(a.out) / tpl_)
            try:
                res = retemplate(a.spec, tpl_, out_, [f.strip() for f in (a.formats or "svg,pdf,png").split(",") if f.strip()],
                                 brand=a.brand, strict=a.strict, options=option_flags(a))
            except ExportError as e:
                print(f"map_export: {e}", file=sys.stderr)
                worst = max(worst, gc.EXIT_USAGE)
                continue
            except Exception as ex:  # noqa: BLE001 - a plan error says its own line and keeps its exit code, as build_map.py does
                import map_plan as mp_
                if isinstance(ex, mp_.PlanError):
                    print(f"map_export: {ex}", file=sys.stderr)
                    worst = max(worst, int(ex.code))
                    continue
                raise
            made.say(res, res, digest=a.digest)
            if res["blocked"]:
                worst = max(worst, gc.EXIT_LINT)
        return worst
    if not a.out:
        if a.svg:
            a.out = str(Path(a.svg).resolve().parent)
        else:
            ap.error("--out is needed (only --svg writes beside its input by default)")
    if a.h3_cells:                             # 2.6.0 (H-06): H3 out
        if not a.layer:
            print("map_export: --h3-cells needs --layer ID", file=sys.stderr)
            return gc.EXIT_USAGE
        import h3_source as hs
        try:
            res = export_h3(a.h3_cells, a.layer, a.out, allow_restricted=a.allow_restricted_data, include_confidential=a.include_confidential)
        except hs.H3SourceError as ex:
            print(f"map_export: {ex}", file=sys.stderr)
            return ex.code
        made.say(res, res.get("_record"), digest=a.digest)
        if res.get("refused"):
            return gc.EXIT_REFUSED
        return gc.EXIT_LINT if res.get("blocked") else gc.EXIT_OK
    if a.animate:                              # M15: animated export from an atlas-by-time run
        import animate as an
        try:
            r = an.animate(a.animate, a.out, sizes=[s.strip() for s in a.sizes.split(",") if s.strip()],
                           formats=[s.strip() for s in (a.formats or "gif,mp4").split(",") if s.strip()], hold=a.hold, last_hold=a.last_hold, brand=a.brand,
                           timeline=a.timeline, jobs=a.jobs, fresh=a.fresh, fade=a.fade, progress=lambda m: print(m, file=sys.stderr, flush=True),
                           spec_path=a.spec)
        except an.AnimateError as e:
            print(f"map_export: {e}", file=sys.stderr)
            return gc.EXIT_USAGE
        made.say(r, r.get("_record"), digest=a.digest)
        return gc.EXIT_LINT if r["blocked"] else gc.EXIT_OK
    if not a.svg:
        print("map_export: give --svg MAP.svg (or --animate ATLAS_DIR)", file=sys.stderr)
        return gc.EXIT_USAGE
    try:
        res = export_svg(a.svg, a.out, [f.strip() for f in (a.formats or "pdf,png").split(",") if f.strip()], dpi=a.dpi, brand=a.brand,
                         options=option_flags(a), spec_path=a.spec, strict=a.strict)
    except ExportError as e:
        print(f"map_export: {e}", file=sys.stderr)
        return gc.EXIT_USAGE if "brand stamp" in str(e) else gc.EXIT_RUNTIME
    made.say(res, res.get("_record"), digest=a.digest)
    return gc.EXIT_LINT if res["blocked"] else gc.EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- 5.24.0: the export's contract
OWN_FOLDER = "export"          # an export never writes over the build's own picture and record: it goes in this folder beside them


def _not_over_a_build(out: Path, stem: str, notes: list) -> Path:
    """5.24.0 (audit RM-10): the folder an export of `stem` writes to. A folder that holds the record of a build of the same stem (the map, a
    page, a sheet) keeps that build's picture and record: the export goes into its own folder inside it, and the note says so."""
    import deliver
    rp = out / deliver.record_name(stem)
    doc = deliver.read_record(rp) if rp.is_file() else None
    if doc is not None and str(doc.get("kind") or "map") != "export.picture":
        notes.append(f"the build's own picture and record are in {out}; the export is written to {out / OWN_FOLDER} so they stay as they are")
        return out / OWN_FOLDER
    return out


def export_svg(svg_path, out_dir, formats: list[str], *, dpi: float = 300, brand: str | None = None, options: dict | None = None, spec_path=None,
               strict: bool = False) -> dict:
    """A built map's SVG as PDF and PNG (and its variants), as a deliverable of kind export.picture. 5.24.0 (spec one-contract W5; audits
    L-04, BLD-18): the SVG read is held to the brand guard as build_map holds its own drawing (palette, faces, stamps, hidden accreditation)
    and every file written is read back (deliver.file_checks), so an SVG edited by hand with an off-palette colour is blocked where it was
    exported clean. The map's own record gives the export its BLOCK and WARN findings, its checks and its deviations (a new DPI or file type
    of the graded picture carries the map's grade: `of` names that record); the terms register and the provenance record are written beside
    the files; one result record is written by deliver.finish. -> the report, with `_record`."""
    import deliver
    import made
    import map_brand
    sys.path.insert(0, str(HERE.parent / "lints"))
    import output_lint
    svg_path = Path(svg_path)
    raw = svg_path.read_text(encoding="utf-8")
    svg, n_po = split_paint_order(raw)
    m = re.search(r'data-map-brand="([^"]+)"', svg)
    slug = brand or (m.group(1) if m else None)
    if not slug:
        raise ExportError("the SVG carries no brand stamp; pass --brand")
    manifest = gc.build_manifest()
    props = {f: map_brand.props_for(slug, manifest, f) for f in ("pdf", "png")}
    t = re.search(r"<title[^>]*>(.*?)</title>", svg, re.S)
    d = re.search(r"<desc[^>]*>(.*?)</desc>", svg, re.S)
    stem = svg_path.stem
    notes: list[str] = []
    checks = deliver.Checks()
    got = made.inherit(checks, "export.picture", svg_path, what="map")
    side = made.sidecar_of(svg_path)
    pdoc, recs = {}, []
    if side is not None:
        try:
            pdoc = json.loads(side.read_text(encoding="utf-8"))
            recs = pdoc.get("records") or []
        except (OSError, ValueError):
            pdoc, recs = {}, []
    fs = list(made.carry(got["findings"]))
    # the SVG as read: the brand guard (with the publisher's colours of the library rasters its provenance names) and the SVG checks
    style = made.style_of_svg(svg)
    fs += checks.run("brand", lambda: made.svg_guard(raw, slug, records=recs))
    fs += checks.run("output", lambda: output_lint.check_svg(raw, svg_path.name))
    opts = options_from(None, options or {})
    fmts = list(formats)
    out = Path(out_dir)
    if "svg" in fmts and out.resolve() == svg_path.resolve().parent and not opts["inkscape"]:
        fmts.remove("svg")                                  # the SVG asked for is the one given
    out = _not_over_a_build(out, stem, notes)
    res = export(svg, out, stem, fmts, props=props, title=t.group(1) if t else "Map", alt=d.group(1) if d else "", dpi=dpi, options=opts,
                 style=style)
    shim = made.svg_plan(svg, slug, style)
    for fp in res["files"]:
        p = Path(fp)
        if p.suffix.lower() == ".svg" and p.read_text(encoding="utf-8") == svg:
            continue                                        # the SVG given, copied: read above
        if p.suffix.lower() in (".pdf", ".png") and any(v.get("file") == fp for v in res["variants"].values()):
            continue                                        # a variant (bleed, PDF/A, transparent, social) is read back by check_export below
        fs += made.file_checks(p, shim, checks=checks, size_mm=res["size_mm"], dpi=dpi, fonts_allowed=made.pdf_fonts(style), guard=False)
    fs += checks.run("output", lambda: output_lint.check_export(res, svg))
    if n_po:
        fs.append({"id": "MAP-OUT-030", "severity": "INFO", "message": f"{n_po} text(s) haloed with paint-order were redrawn as the map's two-pass halo "
                   "(halo copy under the ink) because the PDF renderer ignores paint-order; the given SVG file is unchanged", "detail": n_po})
    bes = {"terms": None, "provenance": None, "findings": []}
    if res["files"]:
        # 1.3.0 (R1-TERMS): the export's own terms register, from the map's provenance; 5.24.0: and its provenance record beside it
        bes = made.beside(out, stem, records=recs, source_sidecar=side, deliverable="export", title=t.group(1) if t else None,
                          audience=pdoc.get("audience"), checks=checks, svg=svg) if (recs or side) else bes
        if not (recs or side):
            checks.skipped("terms", f"{svg_path.name} has no provenance record beside it, so no terms register was written")
        fs += bes["findings"]
    if bes["terms"]:
        res["terms"] = bes["terms"]
    spec_ = got["spec"] or (str(Path(spec_path).resolve()) if spec_path else None)
    rec = made.finish("export.picture", stem=stem, out_dir=out, files=res["files"], findings=fs, checks=checks, spec_path=spec_, pol=got["pol"],
                      strict=strict, extra={"id": stem, "brand": slug, "of": got["record"], "svg": str(svg_path), "dpi": dpi,
                                            "provenance": bes["provenance"], "terms": bes["terms"], "notes": notes,
                                            "export": {k: v for k, v in res["variants"].items()}},
                      why_skipped="the map this export shows was checked by its own build", tool="map_export")
    res["notes"] = notes
    made.into_report(res, rec)
    res["files"] = rec["files"]
    res["_record"] = rec
    return res


def _graded_build(spec_path) -> dict | None:
    """The record of the job's own map build of this MapSpec ({record, template, doc}), or None when no job names it or it has not been built."""
    import deliver
    import job_link
    try:
        jf = job_link.job_for_spec(spec_path)
        job = json.loads(jf.read_text(encoding="utf-8")) if jf else None
    except (OSError, ValueError):
        job = None
    for b in reversed((job or {}).get("builds") or []):
        if b.get("kind") not in (None, "map", "web", "sheet") or b.get("blocked") or not b.get("files"):
            continue
        for f in b["files"]:
            rp = deliver.record_path(f)
            doc = deliver.read_record(rp) if rp else None
            if doc is not None and str(doc.get("kind") or "map") in ("map", "sheet", "polyhedral"):
                return {"record": str(rp), "template": doc.get("template"), "doc": doc}
    return None


SHAPE_TOLERANCE = 1.10          # two sheets whose width-to-height ratios are within 10 percent have the same shape (letter and A4, landscape)


def same_shape(a, b) -> bool | None:
    """True when templates `a` and `b` are sheets of the same shape (portrait or landscape, ratio within SHAPE_TOLERANCE); None when either
    cannot be read."""
    import layout as lo
    try:
        ra = [float(v) for v in lo.load_template(a)["size_mm"]]
        rb = [float(v) for v in lo.load_template(b)["size_mm"]]
    except Exception:  # noqa: BLE001 - a template that cannot be read: the shape is not known
        return None
    x, y = ra[0] / ra[1], rb[0] / rb[1]
    return max(x, y) / min(x, y) <= SHAPE_TOLERANCE


def retemplate(spec_path, template: str, out_dir, formats: list[str], *, brand: str | None = None, strict: bool = False,
               options: dict | None = None) -> dict:
    """5.24.0 (spec one-contract W2, W4; audits RM-10, SK-02): the map built again at another template, as a deliverable of kind
    export.picture, the road's way. `build_map.py --template` wrote into the build's folder under the build's stem, so the road's picture and
    its record (readings, quality) were replaced by a picture nobody graded. Here the map is built with the job's rules (the job's MapSpec
    is built as the job builds it) into its own folder (never the build's), and the record says which graded picture it came from (`of`)
    when the new sheet has the same shape; a new shape is a new picture to grade (`of` is None and `same_shape` False). -> the record."""
    import build_map as bm
    import deliver
    import job_link
    import layout as lo
    spec_path = Path(spec_path).resolve()
    if not spec_path.is_file():
        raise ExportError(f"no such MapSpec: {spec_path}")
    try:
        lo.load_template(template)
    except Exception as ex:  # noqa: BLE001 - an unknown template is said in the layout's own words
        raise ExportError(f"--retemplate: {ex}") from None
    base = _graded_build(spec_path)
    out = Path(out_dir)
    notes: list[str] = []
    if base is not None and out.resolve() == Path(base["record"]).parent.resolve():
        out = out / f"{OWN_FOLDER}-{lo.template_label(template)}"
        notes.append(f"the job's build is in {Path(base['record']).parent}; this template is written to {out}, so the graded picture and its "
                     "record stay as they are")
    with job_link.job_rules(spec_path):
        res = bm.build(str(spec_path), str(out), formats or ["svg", "pdf", "png"], brand=brand, template=template, strict=strict,
                       export_options=options, record=False)
    shape = same_shape(base["template"], template) if base is not None and base.get("template") else None
    checks = deliver.Checks()
    checks.merge(res.get("checks") or {})
    if base is None:
        notes.append("no graded build of this MapSpec is recorded in a job, so this picture is graded on its own (gmap.py grade --of export.picture)")
    elif not shape:
        notes.append(f"the {template} sheet is not the shape of the graded {base['template']} map: it is a new picture to grade "
                     "(gmap.py grade --of export.picture)")
    keep = {k: v for k, v in res.items() if k not in ("findings", "files", "blocked", "checks", "kind", "result_version", "at", "file_hashes",
                                                      "stem", "draft", "job", "spec")}
    rec = deliver.finish("export.picture", stem=res["stem"], out_dir=out, files=res.get("files") or [], findings=res.get("findings") or [],
                         checks=checks, spec_path=str(spec_path), pol=None, strict=strict, link=False,
                         extra={**keep, "of": base["record"] if (base and shape) else None, "same_shape": shape, "retemplate": template,
                                "notes": list(keep.get("notes") or []) + notes})
    rec["_job_lines"] = deliver.link_job(rec, "map_export")
    return rec


def _h3_record(ly: dict, cells: int) -> dict:
    """The provenance record of an h3 layer written as data, from its MapSpec block (no map is planned for an export of cells)."""
    p = ly.get("provenance") or {}
    rec = {"layer_id": ly.get("id"), "source_name": p.get("source") or ly.get("id"), "source_url": p.get("url"), "retrieved_at": p.get("retrieved_at") or "unknown",
           "license": p.get("license") or "unknown", "license_url": p.get("license_url"), "attribution_text": p.get("attribution"),
           "crs_original": "EPSG:4326", "crs_used": "EPSG:4326", "transformations": [], "row_count": int(cells), "library_ref": p.get("library_ref")}
    if ly.get("confidentiality") and ly.get("confidentiality") != "public":
        rec["confidentiality"] = ly["confidentiality"]
    return rec


def h3_gates(ly: dict, *, allow_restricted: bool = False, include_confidential: bool = False) -> list[dict]:
    """5.24.0 (spec one-contract W5; audit BLD-19): the data package's gates on a layer about to leave as data (pipelines.data_package):
    a licence that does not allow the data to be passed on (MAP-LIC-003), a share-alike licence that is not named (MAP-LIC-012), a layer
    that is not public (MAP-LIC-007, the confidentiality table's `data_package` column). -> findings; a BLOCK means nothing is written."""
    import pipelines as pl
    import terms_register as tr
    lid = ly.get("id")
    p = ly.get("provenance") or {}
    lic = str(p.get("license") or "").strip().lower()
    ent = tr.entry_index().get(p.get("library_ref")) if p.get("library_ref") else None
    ent_lic = (ent or {}).get("license") or {}
    sa = lic in pl.SHARE_ALIKE or ent_lic.get("class") == "share-alike"
    out = []
    if ((lic not in pl.OPEN_LICENSES and not sa) or ent_lic.get("redistribute_ok") is False) and not allow_restricted:
        out.append({"id": "MAP-LIC-003", "severity": "BLOCK", "message": f"layer '{lid}': its license ('{lic or 'none stated'}') does not allow the data "
                    "to be passed on; pass --allow-restricted-data only if you hold the right to share it", "detail": lid})
    if sa and not (p.get("license_name") or p.get("license_url") or lic in pl.SHARE_ALIKE_NAMES):
        out.append({"id": "MAP-LIC-012", "severity": "BLOCK", "message": f"layer '{lid}' is share-alike but its licence is not named, so the cells "
                    "cannot carry it: give provenance.license_name (ODbL 1.0, CC BY-SA 4.0) or license_url", "detail": lid})
    try:
        import confidentiality as conf_mod                 # the webparity package's one table (merged at integration)
        needs = conf_mod.requires(ly, "data_package") == "confirm"
    except ImportError:
        needs = str(ly.get("confidentiality") or "public") not in ("public", "")
    if needs and not include_confidential:
        out.append({"id": "MAP-LIC-007", "severity": "BLOCK", "message": f"layer '{lid}' is {ly.get('confidentiality')}: its cells leave as data only "
                    "after explicit confirmation (--include-confidential)", "detail": lid})
    return out


def export_h3(spec_path, layer_id: str, out, *, allow_restricted: bool = False, include_confidential: bool = False) -> dict:
    """2.6.0 (H-06): an h3 layer's cells written as data (h3_source.export_cells), as a deliverable of kind export.data. 5.24.0 (audit
    BLD-19): the cells pass the data package's licence and confidentiality gates first (h3_gates; a BLOCK writes nothing), the file is
    read back, the terms register is written beside it with the layer's data as carried, and one result record is written."""
    import deliver
    import h3_source as hs
    import made
    sp = Path(spec_path).resolve()
    spec = gc.load_mapspec(sp)
    ly = next((x for x in spec.get("layers") or [] if isinstance(x, dict) and x.get("id") == layer_id), None)
    if ly is None or (ly.get("source") or {}).get("type") != "h3":
        raise hs.H3SourceError(f"layer '{layer_id}' is not an h3 layer of {sp.name}", gc.EXIT_USAGE, "MAP-HEX-001")
    o = Path(out)
    stem = o.stem
    checks = deliver.Checks()
    gates = checks.run("data", lambda: h3_gates(ly, allow_restricted=allow_restricted, include_confidential=include_confidential))
    rep: dict = {"ok": False, "out": str(o), "layer": layer_id}
    if any(f["severity"] == "BLOCK" for f in gates):
        rep["refused"] = True
        rec = made.finish("export.data", stem=stem, out_dir=o.parent, files=[], findings=gates, checks=checks, spec_path=sp, pol=None,
                          extra={"id": layer_id, "layer": layer_id, "refused": True}, why_skipped="nothing was written: the layer's data may not leave",
                          tool="map_export")
        made.into_report(rep, rec)
        rep["_record"] = rec
        return rep
    rep.update(hs.export_cells(sp, layer_id, o))
    fs = list(gates)
    fs += made.file_checks(o, checks=checks)
    recs = [_h3_record(ly, rep.get("cells") or 0)]
    bes = made.beside(o.parent, stem, records=recs, deliverable=made.TERMS_AS["export.data"], data_files=[o.name], audience=spec.get("audience"),
                      embedded={layer_id}, checks=checks, title=layer_id,
                      more={"map_id": spec.get("id"), "spec": {"path": str(sp)}, "layer": layer_id})
    fs += bes["findings"]
    rec = made.finish("export.data", stem=stem, out_dir=o.parent, files=[str(o)], findings=fs, checks=checks, spec_path=sp, pol=None,
                      extra={"id": layer_id, "layer": layer_id, "cells": rep.get("cells"), "resolution": rep.get("resolution"),
                             "terms": bes["terms"], "provenance": bes["provenance"]},
                      why_skipped="not run for a table of cells", tool="map_export")
    rep["terms"], rep["provenance"] = bes["terms"], bes["provenance"]
    made.into_report(rep, rec)
    rep["ok"] = not rep["blocked"]
    rep["_record"] = rec
    return rep


def add_option_flags(ap) -> None:
    """The M16 export options as command-line flags (also on build_map.py)."""
    ap.add_argument("--transparent", nargs="?", const="page", choices=list(TRANSPARENT_MODES),
                    help="PNG with no page fill outside the map frame; 'all' also drops the frame's own background")
    ap.add_argument("--bleed", type=float, metavar="MM", help="print PDF with this bleed on every side (TrimBox and BleedBox set)")
    ap.add_argument("--crop-marks", action="store_true", default=None, help="crop marks outside the bleed (with --bleed)")
    ap.add_argument("--pdfa", action="store_true", default=None, help="PDF/A-2b")
    ap.add_argument("--inkscape", action="store_true", default=None, help="the SVG with its layer groups as Inkscape layers")
    ap.add_argument("--outline-text", action="store_true", default=None, help="also an SVG with every text drawn as Inter outlines")
    ap.add_argument("--social", action="store_true", default=None, help="also <stem>_social.png: 2160 px wide, under 5 MB (1.2.0)")


def option_flags(a) -> dict:
    return {"transparent": getattr(a, "transparent", None), "bleed_mm": getattr(a, "bleed", None), "crop_marks": getattr(a, "crop_marks", None),
            "pdfa": getattr(a, "pdfa", None), "inkscape": getattr(a, "inkscape", None), "outline_text": getattr(a, "outline_text", None),
            "social": getattr(a, "social", None)}


if __name__ == "__main__":
    sys.exit(main())
