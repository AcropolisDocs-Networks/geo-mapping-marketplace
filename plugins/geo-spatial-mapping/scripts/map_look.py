#!/usr/bin/env python3
"""map_look: the map's look (0.17.0).

    style:
      look: auto          # the default: a restrained visual hierarchy (below)
      look: classic       # exactly the 0.16 look, so a map built before 0.17 can be rebuilt unchanged

What `auto` changes, and nothing else:

  colour      Sequential and diverging class colours are generated from a brand colour, not taken from the brand's ramp as it is. The anchor (the
              brand's emphasis colour, or `palette: {anchor: "@brand.categorical.1"}` on a layer) seeds a ramp in Oklch that keeps the anchor's hue
              and runs the full range of tints and shades, so the classes span about 70 L* where the brand's own ramp spanned 45. Chroma peaks in
              the middle and eases off at both ends: the light end is not washed out and the dark end does not go muddy. Diverging ramps are two
              such arms meeting at the brand's light neutral. Categorical colours keep the brand's order, except that a colour too close to one already
              handed out (colour-vision safe) waits its turn, so three bands never get two navies.
  hierarchy   Context (roads) is drawn in the brand's light neutrals at widths below the thinnest data line; data lines and points get a casing
              (a band of the land colour under them) so crossings and clusters separate; point symbols are sized by how many there are; sector
              wedges and other overlapping area symbols are drawn as one group with a little transparency, so overlaps do not darken.

Every colour here is computed from the brand's tokens and nothing else, on every build, so the brand lint (MAP-BRAND-001) recomputes the same
set to allow them (`derived_colors`), the way bivariate grids are allowed. Pure functions; no I/O.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import colorlib as cl  # noqa: E402
import limits  # noqa: E402

LOOKS = ("auto", "classic", "focus", "clean", "network", "terrain", "surface", "bold", "dark")
AUTO_LOOKS = ("focus", "clean", "network", "terrain", "surface")    # what `auto` resolves to, from the map's main data (resolve)
DEFAULT_LOOK = "auto"
RAMP_STEPS = 9                  # the generated ramp kept as the `sequential_ramp` / `diverging_ramp` token (raster ramps and legends read it)
CLASS_COUNTS = range(1, 10)     # class counts a palette is generated for (and the brand lint allows)
SMOOTH_COUNTS = tuple(sorted({min(48, 6 * k) for k in range(2, 10)}))   # 2.3.0: the steps of a smooth density surface (geo_ops SMOOTH_*)

# Oklab lightness of the two ends of a generated sequential ramp, light ground and dark ground. 0.94 is about L* 93, 0.36 about L* 25.
SEQ_L = {"light": (0.94, 0.36), "dark": (0.90, 0.45)}
SEQ_L_BOLD = {"light": (0.96, 0.30), "dark": (0.93, 0.40)}      # bold: a little more span at both ends
SEQ_L_DARK_LOOK = (0.36, 0.90)  # the dark look: low values sit near the dark ground and the high ones glow (the light-ground order flipped)
CHROMA_MAX_BOLD = 0.20
CHROMA_MIN = 0.07               # a near-grey anchor still gives a ramp with a hue
CHROMA_MAX = 0.16               # restrained: never more saturated than this, whatever the anchor
CHROMA_BOOST = 1.15             # the peak sits a little above the anchor's own chroma (the anchor is usually a mid-dark brand colour)
CHROMA_ENDS = (0.35, 0.70)      # share of the peak chroma kept at the light end and at the dark end (the dark end keeps the hue, not grey)
DIV_ARM_L = {"light": (0.88, 0.46), "dark": (0.80, 0.48)}   # each diverging arm, from next to the neutral middle out to its end (5.25.11: a light ground's ends at 0.46, where an olive or navy end keeps its hue)

# What each look sets. `classic` holds the 0.16 constants exactly.
PARAMS = {
    "classic": {
        "point_size_mm": None,                 # symbol.size (pt) or 3 pt
        "point_stroke_mm": 0.12, "proportional_stroke_mm": 0.15,
        "line_width_mm": 1.4 * 0.3528,
        "casing_extra_mm": 0.0, "casing_opacity": 0.0,
        "grad": (0.3, 1.8, 0.45),
        "roads": None,                         # the 0.16 road colours and widths in map_plan.add_context
        "roads_under_lines": 1.0,
        "wedge_opacity": 1.0, "wedge_stroke_mm": None,
        "line_nodes": False, "contour_mm": None, "context_over_surface": 1.0, "casing_color": "land", "ramp": "std",
    },
    "auto": {
        "point_size_mm": ((100, 3.0), (500, 2.5), (2000, 2.0), (float("inf"), 1.5)),   # by the layer's feature count
        "point_stroke_mm": 0.3, "proportional_stroke_mm": 0.25,
        "line_width_mm": 0.6,
        "casing_extra_mm": 0.4, "casing_opacity": 0.9,
        "grad": (0.5, 2.2, 0.5),
        "roads": {"major": (2, 0.25), "secondary": (1, 0.15), "ferry": (2, 0.12)},     # (neutral ramp step, width mm)
        "roads_under_lines": 0.6,              # roads fade further when the data itself is lines
        "wedge_opacity": 0.85, "wedge_stroke_mm": 0.25,
        "line_nodes": False,                   # network: a dot at each line end
        "contour_mm": None,                    # terrain: (minor, index) contour widths; None keeps 0.1 and 0.22
        "context_over_surface": 1.0,           # surface: the context's opacity over a raster surface
        "casing_color": "land",                # dark: the page colour
        "ramp": "std",                         # bold: a wider ramp; dark: the ramp flipped
    },
}
# 0.22.0 (stage 4): the named looks are the auto look with these changes. `auto` itself resolves to one of AUTO_LOOKS (resolve).
_LOOK_CHANGES = {
    "focus": {},                                                     # choropleth, hexbin, grid: mask and lift (map_focus), water-only context
    "clean": {},                                                     # points, sites, sectors: what auto already draws
    "network": {"roads_under_lines": 0.5, "line_nodes": True},
    "terrain": {"contour_mm": (0.15, 0.3)},
    "surface": {"context_over_surface": 0.7},
    "bold": {"point_size_mm": ((100, 3.75), (500, 3.1), (2000, 2.5), (float("inf"), 1.9)), "point_stroke_mm": 0.35, "line_width_mm": 0.75,
             "casing_extra_mm": 0.6, "grad": (0.62, 2.75, 0.62), "wedge_stroke_mm": 0.3, "ramp": "bold"},
    "dark": {"casing_color": "background", "ramp": "flip"},
}
for _k, _v in _LOOK_CHANGES.items():
    PARAMS[_k] = {**PARAMS["auto"], **_v}
POINT_OVERLAP_SHARE = 0.15      # more than this share of points touching a neighbour at their size: one size smaller
POINT_OVERLAP_OPACITY = 0.85    # ...and the stepped-down points drawn as one group at this opacity, so clusters do not go solid (0.22.0)


def look_of(spec: dict) -> str:
    """The look the MapSpec asks for (auto when it names none or one that does not exist)."""
    v = str(((spec or {}).get("style") or {}).get("look") or DEFAULT_LOOK).strip().lower()
    return v if v in LOOKS else DEFAULT_LOOK


def resolve(spec: dict) -> tuple[str, str]:
    """(look drawn, why). A named look is drawn as asked. `auto` picks by the map's main data: `focus` for a choropleth, hexbin or grid,
    `surface` for a raster or heat surface, `terrain` when relief or contours are drawn, `network` for line data, `clean` otherwise (points,
    sites, sectors). `bold` and `dark` are never picked: the person asks for them."""
    asked = look_of(spec)
    if asked != "auto":
        return asked, "asked for"
    layers = [l for l in (spec or {}).get("layers") or [] if isinstance(l, dict)]
    roles = [str(l.get("role") or "") for l in layers]
    if any(r in ("choropleth", "hexbin", "grid") for r in roles):
        return "focus", "a classed fill over areas"
    if any(r in ("raster", "heat") for r in roles):
        return "surface", "a surface"
    terrain = (spec or {}).get("terrain") or {}
    ctx = (spec or {}).get("context") or {}
    if any(r in ("hillshade", "contour") for r in roles) or (isinstance(terrain, dict) and terrain.get("on") is True) or ctx.get("preset") == "terrain":
        return "terrain", "relief or contours"
    if any(r == "lines" for r in roles):
        return "network", "line data"
    return "clean", "points, sites or other data"


def params(look: str) -> dict:
    return PARAMS.get(look, PARAMS[DEFAULT_LOOK])


# ------------------------------------------------------------------------------------------------------------------ colour
def _oklch(h: str) -> tuple[float, float, float]:
    L, a, b = cl.oklab(h)
    return L, math.hypot(a, b), math.atan2(b, a)


def _in_gamut(L: float, a: float, b: float) -> bool:
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return all(-1e-6 <= v <= 1 + 1e-6 for v in (r, g, bb))


def _lch_hex(L: float, C: float, H: float) -> str:
    """Oklch to hex, chroma reduced (hue and lightness kept) until the colour is inside sRGB."""
    for _ in range(60):
        a, b = C * math.cos(H), C * math.sin(H)
        if _in_gamut(L, a, b):
            return cl.from_oklab(L, a, b)
        C *= 0.93
    return cl.from_oklab(L, 0.0, 0.0)


def ground_kind(tokens: dict) -> str:
    return "light" if cl.oklab(tokens.get("land") or tokens["background"])[0] > 0.5 else "dark"


def _arm(anchor: str, n: int, l_from: float, l_to: float, cmax: float = CHROMA_MAX) -> list[str]:
    """n colours of the anchor's hue from lightness l_from to l_to; chroma peaks in the middle and keeps CHROMA_ENDS of the peak at the ends."""
    _L0, C0, H = _oklch(anchor)
    peak = min(max(C0 * CHROMA_BOOST, CHROMA_MIN), cmax)
    light_end, dark_end = CHROMA_ENDS if l_from > l_to else CHROMA_ENDS[::-1]
    out = []
    for i in range(n):
        t = 0.5 if n == 1 else i / (n - 1)
        L = l_from + (l_to - l_from) * t
        floor = light_end + (dark_end - light_end) * t           # the share kept at this end, eased between the two
        C = peak * max(floor, math.sin(math.pi * t) ** 0.7)
        out.append(_lch_hex(L, C, H))
    return out


def sequential(anchor: str, n: int, ground: str = "light", ramp: str = "std") -> list[str]:
    """n class colours, low to high, from one anchor colour: the full range of its tints and shades, light to dark on a light ground.
    ramp `bold` spans a little more and is a little more saturated; `flip` (the dark look) runs from near the dark ground up to light."""
    if ramp == "flip" and ground != "dark":                   # the flipped order is for a dark ground only
        ramp = "std"
    hi, lo = SEQ_L_BOLD[ground] if ramp == "bold" else (SEQ_L_DARK_LOOK if ramp == "flip" else SEQ_L[ground])
    cmax = CHROMA_MAX_BOLD if ramp == "bold" else CHROMA_MAX
    if n == 1:
        return _arm(anchor, 3, hi, lo, cmax)[1:2]
    return _arm(anchor, n, hi, lo, cmax)


def for_small_cells(anchor: str, n: int) -> list[str]:
    """n class colours, low to high, for cells read as dots: from a tint that stands off the land and the sea to the deepest shade, in even steps."""
    return _arm(anchor, n, limits.get("small_cell_light_from"), limits.get("small_cell_light_to"), CHROMA_MAX_BOLD)


def diverging(low_anchor: str, high_anchor: str, middle: str, n: int, ground: str = "light") -> list[str]:
    """n class colours from the low anchor's hue through the neutral middle (odd n) to the high anchor's hue."""
    near, far = DIV_ARM_L[ground]
    k = n // 2
    if k == 0:
        return [middle]
    lo_arm = _div_arm(low_anchor, k, near, far)[::-1]        # darkest first
    hi_arm = _div_arm(high_anchor, k, near, far)
    return lo_arm + ([middle] if n % 2 else []) + hi_arm


DIV_CHROMA_NEAR = 0.45          # 5.25.11 (run 17, issue w): share of the peak chroma next to the middle; it rises to the full peak at the end


def _div_arm(anchor: str, n: int, l_from: float, l_to: float, cmax: float = CHROMA_MAX) -> list[str]:
    """One arm of a diverging ramp, from next to the neutral middle out to its end. 5.25.11 (run 17, issue w): the extremes are the most
    saturated classes (a sequential arm's chroma falls off toward its dark end, so both ends of a diverging ramp read as grey-brown and
    grey-navy: 'both extremes fade to grey'). Chroma rises from DIV_CHROMA_NEAR of the peak to the peak; lightness runs as before."""
    _L0, C0, H = _oklch(anchor)
    peak = min(max(C0 * CHROMA_BOOST, CHROMA_MIN), cmax)
    out = []
    for i in range(n):
        t = 1.0 if n == 1 else i / (n - 1)
        L = l_from + (l_to - l_from) * t
        C = peak * (DIV_CHROMA_NEAR + (1 - DIV_CHROMA_NEAR) * t ** 0.8)
        out.append(_lch_hex(L, C, H))
    return out


HYPSO_SEA_L = {"light": (0.93, 0.32), "dark": (0.86, 0.40)}     # 5.15.0 (R7): the sea arm, shelf (light) to the deepest class (dark)
HYPSO_LAND_L = {"light": (0.84, 0.40), "dark": (0.78, 0.46)}    # the land arm, the lowest class to the highest
HYPSO_LAND_MANY, HYPSO_LAND_DEEP = 5, 0.27    # 5.25.15: from this many land classes the darkest one is this light (OKLab L)
HYPSO_SPLIT_DE = 12.0           # the shelf and the lowest land at least this far apart (delta E), so the coast reads at a glance


def hypsometric_parts(tokens: dict) -> tuple[str, str]:
    """The two anchors of a land-and-sea ramp, both ends of the brand's diverging ramp: the sea takes the end whose hue is nearer the brand's
    water colour, the land the other (a brand whose low end is olive and high end indigo still gets an indigo sea)."""
    lo, hi, _mid = diverging_parts(tokens)
    water = tokens.get("water")
    if water:
        def hue_gap(c):
            _l, _c, h1 = _oklch(c)
            _l2, _c2, h2 = _oklch(water)
            d = abs(h1 - h2) % (2 * math.pi)                # radians
            return min(d, 2 * math.pi - d)
        if hue_gap(hi) < hue_gap(lo):
            return hi, lo
    return lo, hi


def hypsometric(sea_anchor: str, land_anchor: str, n_sea: int, n_land: int, ground: str = "light") -> list[str]:
    """5.15.0 (R7): land-and-sea class colours: the sea's n_sea classes, deepest first, then the land's n_land, lowest first. Each arm is
    stretched over its own classes (a deep trench and a summit each get the arm's darkest colour), and the light ends that meet at the coast
    are kept HYPSO_SPLIT_DE apart: the lowest land steps darker until they are."""
    s_hi, s_lo = HYPSO_SEA_L.get(ground, HYPSO_SEA_L["light"])
    l_hi, l_lo = HYPSO_LAND_L.get(ground, HYPSO_LAND_L["light"])
    sea = _arm(sea_anchor, max(1, n_sea), s_hi, s_lo)[::-1] if n_sea else []
    if n_land >= HYPSO_LAND_MANY and ground != "dark":
        # 5.25.15 (run 22, item 64): six and seven land classes were steps of 0.07 in lightness, and readers could not tell the upper ones
        # apart; from five classes the arm runs deeper
        l_lo = min(l_lo, HYPSO_LAND_DEEP)
    land = []
    if n_land:
        for _k in range(8):
            land = _arm(land_anchor, n_land, l_hi, l_lo)
            if not sea or cl.delta_e(sea[-1], land[0]) >= HYPSO_SPLIT_DE or l_hi - 0.04 <= l_lo:
                break
            l_hi -= 0.04
    return sea + land


ICE_L = {"light": (0.70, 0.985), "dark": (0.46, 0.93)}        # an ice sheet, from its low edge to its highest ground
ICE_CHROMA = limits.get("ice_chroma_max")   # a tint of the water's hue, no colour of its own


def ice(water_anchor: str, n: int, ground: str = "light") -> list[str]:
    """An ice sheet's height classes, lowest first: blue-grey at its edge to near white at its top, whichever ground it lies on."""
    lo, hi = ICE_L.get(ground, ICE_L["light"])
    hue = _oklch(water_anchor)[2]
    return [_lch_hex(lo + (hi - lo) * k / max(1, n - 1), ICE_CHROMA * (1.0 - 0.8 * k / max(1, n - 1)), hue) for k in range(n)]


CATEGORICAL_FLOOR = 25.0        # colour-vision-safe delta E two hand-out colours must keep at symbol size (MAP-CART-015's 15 is for areas)


def categorical_order(colors: list[str], floor: float = CATEGORICAL_FLOOR) -> list[int]:
    """Indices of the brand's categorical colours in the order they are handed out: the brand's own order, except that a colour closer than
    `floor` (smallest delta E across normal vision and the three colour-vision types) to one already handed out waits until the ones that are
    not have been used. Restrained: the brand's sequence is kept wherever it is distinct; only the near-twins move back."""
    order: list[int] = []
    waiting: list[int] = []
    for i, c in enumerate(colors):
        if all(cl.cvd_min_delta_e(c, colors[j]) >= floor for j in order):
            order.append(i)
        else:
            waiting.append(i)
    return order + waiting


def anchors(tokens: dict) -> list[str]:
    """Every colour a ramp may be seeded from: the emphasis colour, the categorical colours, the status colours, the diverging ends."""
    out = [tokens["emphasis"]] + list(tokens.get("categorical") or []) + list((tokens.get("status") or {}).values())
    d = tokens.get("_brand_diverging_ramp") or tokens.get("diverging_ramp") or []
    if d:
        out += [d[0], d[-1]]
    seen, uniq = set(), []
    for c in out:
        if c.upper() not in seen:
            seen.add(c.upper())
            uniq.append(c)
    return uniq


def diverging_parts(tokens: dict) -> tuple[str, str, str]:
    d = list(tokens.get("_brand_diverging_ramp") or tokens["diverging_ramp"])
    return d[0], d[-1], d[len(d) // 2]


def warmth(hx: str) -> float:
    """How warm a colour reads: its OKLCH chroma towards red-orange (positive) or blue-violet (negative)."""
    _L, C, H = _oklch(hx)
    return C * math.cos(H - math.radians(60))


def temperature_tokens(tokens: dict) -> dict | None:
    """5.25.12 (run 19, item 57 issue 57-17): a temperature drawn on a brand diverging ramp whose ends are lavender and olive read its warm side as
    vegetation. Under an `auto` look the ramp for a temperature runs from the ramp's cooler end through the neutral to the brand's danger colour
    (its warm status colour), low values cool; the colours are among the generated ones the brand lint allows. None under classic or with no
    warm status colour."""
    if tokens.get("_look", "classic") == "classic":
        return None
    warm = (tokens.get("status") or {}).get("danger")
    if not warm:
        return None
    lo, hi, mid = diverging_parts(tokens)
    cool = lo if warmth(lo) < warmth(hi) else hi
    t = dict(tokens)
    t["diverging_ramp"] = diverging(cool, warm, mid, RAMP_STEPS, ground_kind(tokens))
    t["_brand_diverging_ramp"] = [cool, mid, warm]
    return t


def class_colors(tokens: dict, kind: str, n: int, anchor: str | None = None) -> list[str] | None:
    """The generated class colours for an `auto` look (None under classic, where the brand ramps are used as they are)."""
    if tokens.get("_look", "classic") == "classic":
        return None
    g = ground_kind(tokens)
    if kind == "sequential":
        return sequential(anchor or tokens["emphasis"], n, g, tokens.get("_ramp") or params(tokens["_look"])["ramp"])
    if kind == "diverging":
        lo, hi, mid = diverging_parts(tokens)
        if anchor:
            hi = anchor
        return diverging(lo, hi, mid, n, g)
    return None


def apply_tokens(tokens: dict, look: str) -> dict:
    """A copy of a mode's tokens for this look. Under `auto` the sequential and diverging ramp tokens become the generated RAMP_STEPS-step ramps
    (what a raster ramp and a ramp legend read), the brand's own ramps are kept under _brand_* (an explicit @brand.sequential.N still means the
    brand's colour), and the categorical colours get a hand-out order. `classic` returns the tokens unchanged (a copy)."""
    t = dict(tokens)
    t["_look"] = look
    if look == "classic":
        return t
    g = ground_kind(t)
    t["_brand_sequential_ramp"] = list(tokens["sequential_ramp"])
    t["_brand_diverging_ramp"] = list(tokens["diverging_ramp"])
    t["sequential_ramp"] = sequential(t["emphasis"], RAMP_STEPS, g, t.get("_ramp") or params(look)["ramp"])     # 5.24.0: a dark-ground pack's own order
    lo, hi, mid = diverging_parts(t)
    t["diverging_ramp"] = diverging(lo, hi, mid, RAMP_STEPS, g)
    t["categorical_order"] = categorical_order(list(t.get("categorical") or []))
    return t


def categorical_pick(tokens: dict, n: int) -> list[str]:
    """The first n categorical colours in hand-out order (the brand's order under classic)."""
    cats = list(tokens.get("categorical") or [])
    order = tokens.get("categorical_order") or list(range(len(cats)))
    out = [cats[i] for i in order[:n]]
    if n == 2 and tokens.get("_look", "classic") != "classic" and len(order) > 2:
        # 5.25.12 (run 19, issue 55-27): two classes (5G and LTE) took two dark colours close in lightness (navy and olive) that read as
        # one in grey and on a phone; the second is the first colour in hand-out order that stands PAIR_MIN_DL apart in lightness
        L0 = _oklch(out[0])[0]
        if abs(_oklch(out[1])[0] - L0) < PAIR_MIN_DL:
            far = next((cats[i] for i in order[2:] if abs(_oklch(cats[i])[0] - L0) >= PAIR_MIN_DL), None)
            if far:
                out[1] = far
    return out


PAIR_MIN_DL = 0.15


def empty_tint(tokens: dict) -> str:
    """The class of zeros of a complete grid on a page: the land with a little of the frame's grey in it."""
    import colorlib as cl
    return cl.mix(tokens["land"], tokens["frame"], limits.get("empty_class_tint_page"))


def thin_ramp(base: str, n: int, ground: str) -> list[str]:
    """Ordered classes on thin marks: neighbouring steps of an area's ramp are close together on a line, so this one starts at the lightest step that
    holds its contrast with the ground and runs darker than an area's (a line on light land still reads near black)."""
    import colorlib as cl
    dark, need = limits.get("thin_ramp_dark_oklab_l"), limits.get("thin_class_contrast_min")
    hi = next((x / 100 for x in range(88, 50, -2) if cl.contrast(_arm(base, 3, x / 100, dark, CHROMA_MAX_BOLD)[0], ground) >= need), 0.6)
    return _arm(base, n, hi, dark, CHROMA_MAX_BOLD)


def derived_colors(tokens: dict) -> set[str]:
    """Every colour an `auto` look can draw for these (brand) tokens: the generated ramps for every anchor and class count, both grounds' rules
    applied to this mode. What MAP-BRAND-001 allows beside the declared tokens."""
    base = dict(tokens)
    g = ground_kind(base)
    out: set[str] = set()
    ramps = ("std", "bold") + (("flip",) if g == "dark" else ())      # every look's ramp for this ground (the dark look's only on a dark one)
    for a in anchors(base):
        for r in ramps:
            for n in list(CLASS_COUNTS) + [RAMP_STEPS] + list(SMOOTH_COUNTS):
                out |= {c.upper() for c in sequential(a, n, g, r)}
        if g == "light":
            out |= {c.upper() for n in CLASS_COUNTS for c in for_small_cells(a, n)}
            out |= {c.upper() for n in CLASS_COUNTS for c in thin_ramp(a, n, base.get("land") or base["background"])}
    lo, hi, mid = diverging_parts(base)
    for h in [hi] + anchors(base):
        for n in list(CLASS_COUNTS) + [RAMP_STEPS] + list(SMOOTH_COUNTS):
            out |= {c.upper() for c in diverging(lo, h, mid, n, g)}
            # 5.25.12 (run 19, 57-17): a temperature keeps the ramp's cool end and takes a warm anchor (the brand's danger colour) at the other
            out |= {c.upper() for c in diverging(hi, h, mid, n, g)}
    sa, la = hypsometric_parts(base)                       # 5.15.0 (R7): every land-and-sea split up to nine classes an arm
    for ns in range(0, 10):
        for nl in range(0, 10):
            if ns + nl:
                out |= {c.upper() for c in hypsometric(sa, la, ns, nl, g)}
    out |= {c.upper() for nl in range(2, 10) for c in ice(sa, nl, g)}
    out |= {c.upper() for c in ice(base["water"], 2, g)} if base.get("water") else set()      # a glacier among a map's areas (display.waters)
    # 5.25.11 (run 17, issues r, ai, al): a class colour that reads as the water is darkened apart from it (water_apart); its twin is a
    # colour of the brand's tokens too, for every ramp colour and every declared one
    out |= water_twins(base, out | {c.upper() for c in _hexes(base)})
    return out | ({empty_tint(base).upper()} if base.get("land") and base.get("frame") else set())


WATER_MIN_DE = limits.get("class_water_delta_e_min")
FIELD_WATER_MIN_DE = 15.0  # 5.25.12 (run 19, issue 57-18): a temperature field's near-zero cool class beside a lavender sea read as water at 11
WATER_APART_DL = 0.04      # ...moved by chroma, its OKLCH lightness falling at most this far before it is darkened
GREY_CHROMA = 0.01         # ...unless it is a grey (OKLCH chroma under this), which is only darkened
GREY_LIGHT_MAX = 0.985     # ...or, lighter than the water, lightened first up to this OKLCH lightness (short of white)


def water_apart(colors, water: str | None, label: str | None, min_de: float = WATER_MIN_DE) -> tuple[list[str], list[str]]:
    """A class colour that reads as the water (delta E under min_de) darkened and saturated on its own hue, step by step, until it stands
    apart. -> (the colours, the 1-based numbers of the classes moved). Pure: the brand lint recomputes the same twins (water_twins)."""
    import colorlib as cl
    if not water or not label:
        return list(colors), []
    out, moved = [], []
    for i, c in enumerate(colors):
        c2, k = c, 0
        L0, C0, H0 = _oklch(c)
        # 5.25.11 (run 18 check of the France tour): mixed toward the label ink, the lightest class of a blue ramp turned grey and read as
        # no data; it is darkened and made more saturated on its own hue instead
        # 5.25.11 (golden isolines): darkened 0.03 a step, the lightest band of a ramp on the water's own hue fell onto the next band (0.94 to
        # 0.851 beside 0.843: two classes alike); it is moved by chroma first, its lightness falling at most WATER_APART_DL, and darkened
        # further only when that cannot set it apart
        grey = C0 < GREY_CHROMA          # a grey has no hue to saturate on: it is only darkened (a monochrome pack stays grey)
        if grey and cl.delta_e(c2, water) < min_de and L0 >= _oklch(water)[0]:
            # 5.25.11 (suite, monochrome reference map): darkened, the lightest grey class fell onto the next one (two greys 0.006 apart);
            # a grey lighter than the water is lightened first, while it stays short of white
            j = 0
            while cl.delta_e(c2, water) < min_de and L0 + 0.006 * (j + 1) <= GREY_LIGHT_MAX:
                j += 1
                c2 = _lch_hex(L0 + 0.006 * j, C0, H0).upper()
            if cl.delta_e(c2, water) < min_de:
                c2 = c
        while cl.delta_e(c2, water) < min_de and k < 24:
            k += 1
            if grey:
                c2 = _lch_hex(max(0.05, L0 - 0.03 * k), C0, H0).upper()
                continue
            L = L0 - min(WATER_APART_DL, 0.006 * k) - (0.03 * (k - 12) if k > 12 else 0.0)
            c2 = _lch_hex(max(0.05, L), C0 + 0.012 * k, H0).upper()
        if c2 != c:
            moved.append(str(i + 1))
        out.append(c2)
    return out, moved


def water_twins(mode: dict, colors) -> set[str]:
    """The water-apart twin of every colour given that reads as this mode's water (what MAP-BRAND-001 allows for a moved class)."""
    import colorlib as cl
    water, label = mode.get("water"), mode.get("label")
    if not isinstance(water, str) or not isinstance(label, str):
        return set()
    out: set[str] = set()
    for de in (WATER_MIN_DE, FIELD_WATER_MIN_DE):           # 5.25.12 (57-18): a temperature field is held further from the water
        near = [c for c in colors if isinstance(c, str) and c.startswith("#") and len(c) == 7 and cl.delta_e(c, water) < de]
        out |= {c.upper() for c in water_apart(near, water, label, de)[0]}
    return out


def _hexes(x) -> set[str]:
    if isinstance(x, str):
        return {x} if x.startswith("#") and len(x) == 7 else set()
    if isinstance(x, dict):
        return set().union(*(_hexes(v) for v in x.values())) if x else set()
    if isinstance(x, (list, tuple)):
        return set().union(*(_hexes(v) for v in x)) if x else set()
    return set()


POLYGON_FILL_OPACITY = 0.4      # 0.22.0: an area layer that is not a choropleth (spec 3.1)...
POLYGON_EDGE_MM = 0.5           # ...with its edge in the fill colour at this width
HIGHLIGHT_DIM_CHROMA = 0.35     # the rest of a highlighted layer keeps this share of its colour's chroma...
HIGHLIGHT_REST_OPACITY = 0.3    # ...and is drawn at this opacity
HIGHLIGHT_SIZE = 1.2            # the highlighted features: symbols and lines this much larger
HIGHLIGHT_REST_CLASSED_OPACITY = 0.6   # 2.3.0: the rest of a classed numeric layer, so its class steps stay apart


def dim(h: str) -> str:
    """A colour desaturated for the rest of a highlighted layer: same lightness and hue, HIGHLIGHT_DIM_CHROMA of the chroma."""
    L, C, H = _oklch(h)
    return _lch_hex(L, C * HIGHLIGHT_DIM_CHROMA, H).upper()


def dim_colors(colors) -> set[str]:
    """The dimmed twin of every colour given: what MAP-BRAND-001 allows for a highlight (computed, never typed)."""
    return {dim(c) for c in colors if isinstance(c, str) and c.startswith("#") and len(c) == 7}


# ------------------------------------------------------------------------------------------------------------------ sizes
def point_size_mm(look: str, count: int) -> float | None:
    """The default point diameter for a layer of `count` features (None: the classic symbol.size default)."""
    steps = params(look)["point_size_mm"]
    if not steps:
        return None
    for upto, d in steps:
        if count < upto:
            return d
    return steps[-1][1]


def smaller_point(look: str, d: float) -> float:
    steps = [s for _u, s in params(look)["point_size_mm"] or []]
    lower = [s for s in steps if s < d - 1e-9]
    return max(lower) if lower else d


def overlap_share(xy_mm, d: float) -> float:
    """Share of points with another point's centre closer than one symbol diameter (they touch or overlap on the sheet)."""
    import numpy as np
    xy = np.asarray(xy_mm, dtype="float64")
    if len(xy) < 2:
        return 0.0
    try:
        from scipy.spatial import cKDTree
        dist, _ = cKDTree(xy).query(xy, k=2)
        return float((dist[:, 1] < d).mean())
    except Exception:  # noqa: BLE001 - no scipy: a grid of cells one diameter wide, neighbours in the same or the next cell
        cells: dict = {}
        for i, (x, y) in enumerate(xy):
            cells.setdefault((int(x // d), int(y // d)), []).append(i)
        hit = 0
        for (cx, cy), idx in cells.items():
            near = [j for dx in (-1, 0, 1) for dy in (-1, 0, 1) for j in cells.get((cx + dx, cy + dy), [])]
            for i in idx:
                if any(j != i and (xy[j, 0] - xy[i, 0]) ** 2 + (xy[j, 1] - xy[i, 1]) ** 2 < d * d for j in near):
                    hit += 1
        return hit / len(xy)


# ------------------------------------------------------------------------------------------------------------------ surfaces (0.20.0, stage 3)
SURFACE_FULL_AT = 0.35          # a continuous sequential surface is fully opaque from this share of its ramp up; below it fades to transparent
CLASS_ALPHAS = (0.5, 0.75)      # the first classes of a hexbin or a classed sequential raster; every class after them is opaque
RELIEF_TINT_ALPHA = 0.55        # the elevation tint's strength at the highest ground (before the relief image's own opacity)
RELIEF_SHADE_GAIN = 1.25        # the shading a little stronger than 0.19's, now that the tint carries the broad shape
TILE_TREATMENT = {"none": (0.0, 0.0), "muted": (0.7, 0.3), "knockout": (0.85, 0.5),    # (desaturate, blend toward the land colour)
                  "night": (0.9, 0.35)}         # 5.23.0 (map-types spec T4): and darkened first (NIGHT_GAIN), toward a dark land
NIGHT_GAIN = 0.38               # 5.23.0: a night ground keeps this share of the picture's brightness (a picture already dark keeps more)
NIGHT_DARK_L = 0.3              # a picture whose mean lightness is under this is already dark (a provider's dark style): it is not darkened again
NIGHT_GROUND_L = 0.218          # the OKLab lightness of the dark grey a night ground leans to under a light theme (very dark, never black)


def surface_alpha(t):
    """Opacity (0..1) of a continuous sequential surface at ramp position t (0 = the low end): value by alpha, so low values let the ground
    show and the high values stand out."""
    import numpy as np
    return np.clip(np.asarray(t, dtype=float) / SURFACE_FULL_AT, 0.0, 1.0)


def class_alphas(k: int) -> list[float]:
    """Opacities for k ordered classes, low to high: the first two fade, the rest are opaque."""
    if k <= 1:
        return [1.0] * k
    if k == 2:
        return [0.5, 1.0]
    return [CLASS_ALPHAS[i] if i < len(CLASS_ALPHAS) else 1.0 for i in range(k)]


def tile_treatment(spec: dict, look: str) -> str:
    v = str(((spec or {}).get("basemap") or {}).get("treatment") or ("none" if look == "classic" else "muted")).lower()
    return v if v in TILE_TREATMENT else "muted"


def night_style(basemap: dict, entry: dict | None) -> str | None:
    """5.23.0 (map-types spec T4): under basemap.treatment night with no style named, the provider's own dark style where its entry lists one
    (a style whose name says dark, as CARTO's dark_all; the entry's terms are the provider's, so its own dark tiles are used as fetched);
    None keeps the provider's default, which the night treatment darkens."""
    if str((basemap or {}).get("treatment") or "").lower() != "night" or (basemap or {}).get("style"):
        return None
    styles = [str(x) for x in (((entry or {}).get("provider") or {}).get("styles") or [])]
    dark = [x for x in styles if "dark" in x.lower()]
    return dark[0] if dark else None


def treat_tiles(png_bytes: bytes, land: str, how: str) -> bytes:
    """The tile composite desaturated and pulled toward the brand's land colour (the tiles step back behind the data, in the brand's ground)."""
    import io
    from PIL import Image
    desat, toward = TILE_TREATMENT.get(how, TILE_TREATMENT["muted"])
    if not desat and not toward:
        return png_bytes
    im = Image.open(io.BytesIO(png_bytes))
    alpha = im.getchannel("A") if im.mode in ("RGBA", "LA") else None
    rgb = im.convert("RGB")
    grey = rgb.convert("L").convert("RGB")
    out = Image.blend(rgb, grey, desat)
    if how == "night":
        # 5.23.0 (map-types spec T4): basemap.treatment night: the picture darkened and desaturated under a night map (a provider's own dark
        # style, already dark, is only desaturated), pulled toward the dark land; on a light theme toward a very dark grey, never black
        import colorlib as cl
        mean_l = sum(grey.convert("L").getdata()) / max(1, grey.size[0] * grey.size[1]) / 255.0
        if mean_l >= NIGHT_DARK_L:
            out = out.point(lambda v: round(v * NIGHT_GAIN))
        if cl.oklab(land)[0] > 0.5:
            land = cl.from_oklab(NIGHT_GROUND_L, 0.0, 0.0)
    h = land.lstrip("#")
    out = Image.blend(out, Image.new("RGB", out.size, tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))), toward)
    if alpha is not None:
        out.putalpha(alpha)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()
