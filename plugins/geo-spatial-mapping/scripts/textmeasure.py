"""Text width in millimetres, measured from the bundled Inter (spec 11.8), so layout can place text before anything renders.

    width_mm("Sites per 100k pop.", 9, weight=600)

Advance widths come from the variable font's `hmtx`, instanced at the weight asked for (fontTools; cached). Kerning is not
applied, so a small safety margin is added. Without fontTools the measure falls back to a conservative average advance, and
`exact()` says so; layout then leaves more room.
"""
from __future__ import annotations

import functools
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

PT_MM = 25.4 / 72.0
FALLBACK_EM = 0.60            # a conservative average advance for Inter, in em
MARGIN = 1.02
LINE_HEIGHT = 1.25


def font_file() -> Path:
    return gc.plugin_root() / "assets" / "fonts" / "inter" / "inter-latin-wght-normal.woff2"


@functools.lru_cache(maxsize=8)
def _metrics(weight: int):
    try:
        from fontTools.ttLib import TTFont
        from fontTools.varLib import instancer
        f = TTFont(str(font_file()))
        if "fvar" in f:
            # only the advance widths are read: the layout tables (kerning, substitutions) are dropped before instancing, and the outlines
            # too when HVAR carries the width deltas, which gives the same hmtx in a hundredth of the time (M16; instancing GPOS and gvar
            # took about a second per weight)
            drop = ["GPOS", "GSUB", "GDEF"] + (["glyf", "gvar", "loca"] if "HVAR" in f else [])
            for tag in drop:
                if tag in f:
                    del f[tag]
            f = instancer.instantiateVariableFont(f, {"wght": weight}, inplace=False)
        upm = f["head"].unitsPerEm
        cmap = f.getBestCmap()
        hmtx = f["hmtx"]
        widths = {cp: hmtx[g][0] for cp, g in cmap.items()}
        digits = max(widths[ord(c)] for c in "0123456789")
        return upm, widths, digits
    except Exception:  # noqa: BLE001
        return None


def exact() -> bool:
    return _metrics(400) is not None


# ---------------------------------------------------------------------------------------------------------------- 1.4.0: style-pack type
# A style pack (map_style) may set its own faces for three roles: title, label and body. The plan stage makes them the active type
# (use_type); the code that draws a title or a label says so (`with role("title"):`), and both the measure here and svg_draw.text read
# the same role, so the layout measures the face that is drawn. With no active type (the `default` pack, or a pack that keeps the
# brand's fonts) every width is Inter's, exactly as before 1.4.0.
_ACTIVE: dict | None = None
_ROLE: list[str] = ["body"]


def use_type(type_map: dict | None) -> None:
    """Set the active type: {role: {family, file, style, variable}} for the roles a pack sets, or None for the brand's Inter."""
    global _ACTIVE
    _ACTIVE = dict(type_map) if type_map else None


def active_type() -> dict | None:
    return _ACTIVE


class role:
    """`with role("title"):` measures and draws the title role's face (body when the pack sets none for it)."""

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        _ROLE.append(self.name)
        return self

    def __exit__(self, *exc):
        _ROLE.pop()
        return False


def current_role() -> str:
    return _ROLE[-1]


_FACE_CMAP: dict = {}


def pack_face_covers(text: str) -> bool:
    """5.23.3 (run day 9, item 26): whether the style pack's face for the current role (body when the role has none) draws every letter of
    `text`. A Latin name with letters the embedded Inter file lacks (Chişinău, Iaşi) was outlined in Inter, a plain sans among the antique
    pack's old-style names; the pack's own face draws it when its font has the letters. Never for another script (Greek, Cyrillic, CJK...)."""
    t = _ACTIVE
    if not t:
        return False
    f = t.get(current_role()) or t.get("body")
    if not f or f.get("brand") or not f.get("file"):
        return False
    try:
        import script_text as st
        if st.scripts_in(text):
            return False
    except Exception:  # noqa: BLE001
        return False
    path = str(f["file"])
    if path not in _FACE_CMAP:
        try:
            from fontTools.ttLib import TTFont
            _FACE_CMAP[path] = frozenset(TTFont(path, lazy=True).getBestCmap())
        except Exception:  # noqa: BLE001 - an unreadable face: outlined as before
            _FACE_CMAP[path] = frozenset()
    cm = _FACE_CMAP[path]
    return bool(cm) and all(ord(ch) in cm for ch in str(text) if not ch.isspace())


def face_for(role_name: str | None = None) -> dict | None:
    """The active face for a role (the body face when the pack sets none for it); None under the brand's Inter."""
    if not _ACTIVE:
        return None
    r = role_name or current_role()
    return _ACTIVE.get(r) or _ACTIVE.get("body")


@functools.lru_cache(maxsize=32)
def _face_metrics(path: str, weight: int):
    """Advance widths of a pack face (a TTF, static or variable). A variable face is instanced at the weight in memory only (the file is
    never changed); a static face keeps its one weight (a bolder weight is synthesized by the renderer, which widens it a little: FAUX_BOLD)."""
    try:
        from fontTools.ttLib import TTFont
        from fontTools.varLib import instancer
        f = TTFont(path)
        if "fvar" in f:
            axes = {a.axisTag: a for a in f["fvar"].axes}
            loc = {}
            if "wght" in axes:
                loc["wght"] = max(axes["wght"].minValue, min(axes["wght"].maxValue, weight))
            for tag in ("GPOS", "GSUB", "GDEF") + (("glyf", "gvar", "loca") if "HVAR" in f else ()):
                if tag in f:
                    del f[tag]
            f = instancer.instantiateVariableFont(f, loc, inplace=False) if loc else f
        upm = f["head"].unitsPerEm
        cmap = f.getBestCmap()
        hmtx = f["hmtx"]
        widths = {cp: hmtx[g][0] for cp, g in cmap.items()}
        digits = max(widths.get(ord(c), 0) for c in "0123456789") or upm * 0.56
        static_w = int((f["OS/2"].usWeightClass if "OS/2" in f else 400) or 400)
        return upm, widths, digits, ("fvar" not in TTFont(path, lazy=True)), static_w
    except Exception:  # noqa: BLE001
        return None


FAUX_BOLD = 1.04          # a static face drawn bolder than it is (synthesized emboldening) is measured this much wider


def width_em(text: str, weight: int = 400, tnum: bool = False) -> float:
    face = face_for()
    if face is not None:
        m = _face_metrics(str(face["file"]), int(round(weight / 100.0)) * 100)
        if m is not None:
            upm, widths, digit_w, static, static_w = m
            total = 0
            for ch in text:
                cp = ord(ch)
                total += digit_w if (tnum and ch.isdigit()) else widths.get(cp, widths.get(ord("n"), upm * 0.56))
            k = FAUX_BOLD if (static and weight >= static_w + 200) else 1.0
            return total / upm * k
    m = _metrics(int(round(weight / 100.0)) * 100 if weight not in (400, 500, 600, 700) else weight)
    if m is None:
        return len(text) * FALLBACK_EM
    upm, widths, digit_w = m
    total = 0
    for ch in text:
        cp = ord(ch)
        if tnum and ch.isdigit():
            total += digit_w
        else:
            total += widths.get(cp, widths.get(ord("n"), upm * 0.56))
    return total / upm


def width_mm(text: str, size_pt: float, weight: int = 400, tnum: bool = False) -> float:
    if not str(text).isascii():                      # 1.5.0 (R3-SCRIPT): a label in a script Inter lacks is measured in its own Noto face
        import script_text as st
        if st.needs_font(text) and not pack_face_covers(text):
            k, _missing = st.plan_for(text)
            if k:
                return st.width_mm(text, size_pt * PT_MM, k, weight) * MARGIN
    return width_em(text, weight, tnum) * size_pt * PT_MM * MARGIN


def line_height_mm(size_pt: float) -> float:
    return size_pt * PT_MM * LINE_HEIGHT


_BREAK = None
UNITS = {"km²", "km2", "km", "m", "m²", "mi", "mi²", "sq", "ft", "%", "ha", "acres", "ac", "°C", "°F", "°", "kg", "t", "MW", "GW", "kW", "MB", "GB",
         "TB", "Mbps", "Gbps", "ms", "s", "min", "h", "hrs", "people", "sites", "km/h", "mph", "dB", "dBm", "GHz", "MHz"}


def words(text: str) -> list[str]:
    """5.10.0: the words a line may break between. Only ordinary spaces break: a non-breaking space (U+00A0, U+202F) keeps
    its words together (Python's split() broke there too), and a number keeps the unit after it ('266 km²', '-298 km²', '54 %')."""
    global _BREAK
    import re
    if _BREAK is None:
        _BREAK = (re.compile(r"[ \t\n\r\f\v]+"), re.compile(r"^[+\-−–]?[$€£]?\d[\d,.]*[kKMB]?$"))
    sp, num = _BREAK
    toks = [t for t in sp.split(text) if t]
    out: list[str] = []
    for t in toks:
        bare = t.rstrip(".,;:)")
        if out and bare in UNITS and num.match(out[-1].split("\u00a0")[-1]):
            out[-1] = out[-1] + " " + t
        else:
            out.append(t)
    return out


def held(text: str) -> str:
    """The text with a non-breaking space between a number and its unit, for a page, whose browser breaks the lines ("Mont Blanc's 4,000 / m
    Summits")."""
    return " ".join(w.replace(" ", "\u00a0") for w in words(text)) if text else text


def wrap(text: str, max_mm: float, size_pt: float, weight: int = 400) -> list[str]:
    """Greedy word wrap to a width. A single word wider than the line is left whole (layout flags the overflow). 5.10.0: breaks only at
    ordinary spaces, never inside a number and its unit (textmeasure.words)."""
    lines: list[str] = []
    cur = ""
    for word in words(text):
        trial = word if not cur else cur + " " + word
        if cur and width_mm(trial, size_pt, weight) > max_mm:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines or [""]


def wrap_no_orphan(text: str, max_mm: float, size_pt: float, weight: int = 400) -> list[str]:
    """`wrap`, with a last line of a word or two given company from the line above it, while both fit ("also for the / land." read as a leftover)."""
    lines = wrap(text, max_mm, size_pt, weight)
    if len(lines) < 2:
        return lines
    above, last = words(lines[-2]), words(lines[-1])
    while len(last) < 3 and len(above) > 4 and width_mm(" ".join([above[-1], *last]), size_pt, weight) <= max_mm:
        last.insert(0, above.pop())
    return [*lines[:-2], " ".join(above), " ".join(last)]


LEANS_ON = frozenset("a an the of in on at to for from by and or with over under near per de la le du des di del der den das die y et und".split())


def wrap_even(text: str, max_mm: float, size_pt: float, weight: int = 400) -> list[str]:
    """A title's lines: as many as `wrap` needs and no more, of like length, and none that ends on a number or on a word that leans on the next
    ("Over 20 / Minutes", "A Year of / Rain") where another break fits."""
    greedy, ws = wrap(text, max_mm, size_pt, weight), words(text)
    n = len(greedy)
    if n < 2 or len(ws) > 40:
        return greedy
    wide = {(i, j): width_mm(" ".join(ws[i:j]), size_pt, weight) for i in range(len(ws)) for j in range(i + 1, len(ws) + 1)}
    best: dict[tuple[int, int], tuple[float, tuple]] = {(0, 0): (0.0, ())}
    for k in range(1, n + 1):
        for j in range(k, len(ws) + 1):
            for i in range(k - 1, j):
                if (k - 1, i) not in best or wide[i, j] > max_mm:
                    continue
                last = ws[j - 1]
                bad = 0.0 if j == len(ws) else 1.0 if last.rstrip(".,").replace(",", "").replace(".", "").isdigit() or last.lower() in LEANS_ON else 0.0
                cost = best[k - 1, i][0] + (1 - wide[i, j] / max_mm) ** 2 + bad
                if (k, j) not in best or cost < best[k, j][0]:
                    best[k, j] = (cost, (*best[k - 1, i][1], (i, j)))
    got = best.get((n, len(ws)))
    return [" ".join(ws[i:j]) for i, j in got[1]] if got else greedy


def fit(text: str, max_mm: float, size_pt: float, weight: int = 400, ellipsis: str = "…") -> str:
    """Shorten with an ellipsis so the text is at most max_mm wide."""
    if width_mm(text, size_pt, weight) <= max_mm:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if width_mm(text[:mid].rstrip() + ellipsis, size_pt, weight) <= max_mm:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ellipsis


def _drawn_at(attrs: str) -> float:
    """The scale of a drawing set inside another: its width there against the width of its own view box."""
    w, vb = re.search(r'\bwidth="([\d.]+)', attrs), re.search(r'viewBox="[-\d.]+[ ,]+[-\d.]+[ ,]+([\d.]+)', attrs)
    return float(w.group(1)) / float(vb.group(1)) if w and vb and float(vb.group(1)) else 1.0


def sizes_in(svg_text: str, unit: float) -> dict:
    """Every <text> size of a drawing in points at its printed size (halo copies skipped); `unit`: millimetres in one of its units."""
    import statistics
    sizes, inner = [], []                                      # inner: how much each drawing inside the drawing (a figure, a detail) is made smaller
    for m in re.finditer(r"<text\b([^>]*)>|<svg\b([^>]*)>|</svg>", svg_text):
        if m.group(1) is None:
            if m.group(2) is None:
                inner[-1:] = []
            else:
                inner.append((inner[-1] if inner else 1.0) * (_drawn_at(m.group(2)) if inner else 1.0))
            continue
        attrs = m.group(1)
        if re.search(r'\bstroke="(?!none)', attrs) and "data-name" not in attrs and 'class="gm-t"' in attrs and "fill=" in attrs:
            st = re.search(r'stroke="([^"]+)"', attrs)
            fl = re.search(r'fill="([^"]+)"', attrs)
            if st and fl and st.group(1) == fl.group(1):          # the halo copy drawn under the text
                continue
        fsz = re.search(r'font-size[=:]\s*"?([\d.]+)', attrs)
        if fsz:
            sizes.append(float(fsz.group(1)) * unit * 72 / 25.4 * (inner[-1] if inner else 1.0))
    if not sizes:
        return {"items": 0}
    sizes.sort()
    return {"items": len(sizes), "min_pt": round(sizes[0], 1), "p10_pt": round(sizes[max(0, len(sizes) // 10 - 1)], 1), "median_pt": round(statistics.median(sizes), 1),
            "below_6pt": sum(1 for s in sizes if round(s, 1) < 6.0), "below_7pt": sum(1 for s in sizes if round(s, 1) < 7.0)}
