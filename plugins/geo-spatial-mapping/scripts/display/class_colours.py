"""display.class_colours: which colour each class of a layer takes, decided once for every surface.

    choose(plan, l, res, kind, c)      the colours of a layer's classes from the brand's palettes, the MapSpec's own, or one ordered ramp
    hold_apart(plan, l)                the builder's own colours measured as they are drawn (over the land, at the layer's strength), and set
                                       apart where a class cannot be told from the land, the water or another class
    report(plan, l)                    what is left too close, said once (MAP-CART-044)
    assign_palette(plan)               a colour for every layer that names none, so two layers never share one by accident

Every choice is a brand token or a step of a ramp made from one.
"""
from __future__ import annotations

import itertools
import math
import re


import classify as cf
import colorlib as cl
import gmap_common as gc
import limits
import map_emphasis
import map_look
import map_plan as mp
from display import waters

TWIN_DE = limits.get("key_delta_e_min")
PAIR_DE = limits.get("largest_classes_delta_e_min")
RAMP_DE = limits.get("ramp_delta_e_min")
CATEGORY_DE = limits.get("categorical_delta_e_min")
POINT_DE = limits.get("small_symbol_delta_e_min")
GROUND_DE = limits.get("class_ground_delta_e_min")
WATER_DE = limits.get("class_water_delta_e_min")
HINT_HUE = limits.get("hinted_hue_deg_max")
AMBER_GAIN = limits.get("amber_hue_gain_min")
STRENGTH_MAX = limits.get("area_strength_max")


# ------------------------------------------------------------------------------------------------------------- the palette a layer names
def palette_of(ly: dict) -> dict:
    """A layer's palette as a block: {name, anchor}; a bare name ("brand_sequential") is its name, and auto or none is the data's own choice."""
    p = ly.get("palette")
    if isinstance(p, dict):
        if str(p.get("name") or "").strip().lower() in ("auto", "none"):
            return {k: v for k, v in p.items() if k != "name"}
        return p
    if isinstance(p, str) and p.strip().lower() not in ("", "auto", "none"):
        return {"name": p.strip()}
    return {}


def user_palette(name) -> dict | None:
    """The body of a palette entry of the person's own (user_sources), by its id, or None."""
    if not name or str(name).startswith("brand_"):
        return None
    try:
        import user_sources as us
        r = us.get(str(name))
    except Exception:  # noqa: BLE001 - no such entry: the brand's own palettes
        return None
    e = (r or {}).get("entry") or {}
    if not r.get("ok") or e.get("type") != "palette" or e.get("status") == "draft":
        return None
    return e.get("palette") if isinstance(e.get("palette"), dict) else None


def _reversed(l, c: dict) -> bool:
    return bool(palette_of(l.spec).get("reverse") or c.get("reverse") or getattr(l, "auto_reversed", False))


def _anchor(l, t: dict) -> str | None:
    pal = palette_of(l.spec)
    return mp.resolve_color(pal["anchor"], t, f"layer '{l.id}' palette anchor") if pal.get("anchor") else None


# ------------------------------------------------------------------------------------------------------------- the colours of the classes
def choose(plan, l, res, kind: str, c: dict) -> tuple[list[str], str]:
    """(one colour a class, the palette kind)."""
    pal = palette_of(l.spec)
    names = res.kind == "categorical"
    pk = "categorical" if names else {"brand_sequential": "sequential", "brand_diverging": "diverging", "brand_categorical": "categorical",
                                      "brand_neutral": "neutral"}.get(pal.get("name"), kind)
    given = c.get("colors")
    try:
        colors = _from_palette(plan, l, res, c, pk)
        if names and not given:
            from display import classes
            colors = _own_slots(plan, l, res, colors)
            colors = _other_in_grey(plan, l, res, c, colors)
            if not c.get("ordered"):
                colors = _hinted(plan, l, res, colors)
            scale = classes.ordered_classes(c, res, plan)
            if scale is not None and getattr(l, "_hinted", None) and not c.get("ordered"):
                scale = None                               # "1 Line" and "2 Line" are names, not steps: each has a colour of its own in the data
            if scale is not None:
                if _reversed(l, c) and not c.get("strong"):
                    scale = {**scale, "strong": "first" if scale["strong"] == "last" else "last"}
                    l.notes.append(f"layer '{l.id}': the ordered ramp runs the other way (palette.reverse), strongest at the {scale['strong']} class")
                # ordered categories (walk-time bands) take one ramp of a brand anchor, strongest at the end the message is about; the
                # exception class, when named, stands apart in the brand's danger colour
                colors, note = ordered_colors(plan.tokens, res.k, scale, _anchor(l, plan.tokens), plan, kind=l.kind)
                l.notes.append(note)
                return colors, "sequential"
    except cf.ClassifyError as ex:
        raise mp.PlanError(f"layer '{l.id}': {ex}", gc.EXIT_USAGE) from None
    own = user_palette(pal.get("name"))
    if own and own.get("colors") and not given:
        colors = _spread(l, res.k, own, pk, pal.get("name"), _reversed(l, c), plan.tokens)
    if given:
        colors, pk = _as_given(l, res, given, colors, plan.tokens), "status" if names else pk
    elif names and pk == "categorical" and (res.k >= 3 or getattr(l, "_hinted", None)) and not c.get("keep_absent"):
        # an atlas's shared categories (keep_absent) keep the palette's order: the repair reads each page's own counts (MAP-CART-014)
        fix = cvd_pair_repair(list(colors), list(getattr(res, "counts", None) or []), list(plan.tokens.get("categorical") or []), list(res.categories),
                              hints=getattr(l, "_hinted", None) or None)
        if fix:
            colors, why = fix
            l.notes.append(f"layer '{l.id}': {why}")
    return list(colors), pk


FIRE = re.compile(r"\b(?:wild|bush|forest |grass)?fires?\b(?! (?:station|brigade|department|district|hydrant|code|house|insurance|protection|service|rescue|risk to))|\b(?:burnt|burned|burn) (?:area|scar|severity)|\bactive fire", re.I)
WATER_HUE = limits.get("fire_water_hue_deg")


def _hue_apart(a: str, b: str | None) -> float:
    """The angle between two colours' hues, 180 where one has none."""
    import colorsys
    if not b:
        return 180.0
    (ha, _la, sa), (hb, _lb, sb) = (colorsys.rgb_to_hls(*cl.hex_to_rgb(c)) for c in (a, b))
    return 180.0 if min(sa, sb) < limits.get("hue_saturation_min") else abs((ha - hb + 0.5) % 1.0 - 0.5) * 360.0


def _from_palette(plan, l, res, c: dict, pk: str) -> list[str]:
    t, rev, anchor = plan.tokens, _reversed(l, c), _anchor(l, plan.tokens)
    if pk in ("sequential", "diverging") and res.kind != "categorical" and not palette_of(l.spec) and not c.get("colors"):
        said = (l.value_field, l.id, l.title, l.spec.get("name"), (l.spec.get("legend") or {}).get("title"), c.get("format"))
        if pk == "diverging" and cf.is_temperature(*said):
            t = map_look.temperature_tokens(t) or t
        warm = (t.get("status") or {}).get("danger") if pk == "sequential" and map_look.ground_kind(t) == "light" and t.get("_look", "classic") != "classic" else None
        if warm and FIRE.search(" ".join(str(w or "").replace("_", " ") for w in said)) and _hue_apart(t["emphasis"], t.get("water")) < WATER_HUE:
            anchor = l._warm = warm                        # fire in the blue-violet of the lakes beside it read as water
            l.notes.append(f"layer '{l.id}': fire is drawn on the brand's warm colour, since the emphasis colour is in the water's hue (palette: brand_sequential keeps it)")
        low = [float(e) for e in getattr(res, "edges", None) or []]
        if pk == "sequential" and low and low[-1] <= 0 and low[0] < 0 and c.get("reverse") is None:
            rev = l.auto_reversed = True                   # depths and frosts: the farther below zero, the darker
            l.notes.append(f"layer '{l.id}': every value is at or below zero, so the ramp is darkest at the lowest (palette: {{reverse: false}} turns it)")
    if pk == "diverging" and getattr(res, "midpoint", None) is not None and not c.get("colors"):
        own = cf.diverging_palette(t, [float(e) for e in res.edges], float(res.midpoint), rev, anchor)
        if own:
            return own
    held = len(t.get("categorical") or [])
    given = c.get("colors")
    if pk == "categorical" and isinstance(given, list) and len(given) == res.k and res.k > held:
        # nine colours named for nine categories are the colours, whatever the palette holds; an entry left null takes the wider palette's
        wide = cf.extended_categorical(t, res.k, partial=True) or []
        return (wide + [t["no_data"]] * res.k)[:res.k]
    if (l.kind in ("point", "line") or l.spec.get("extrude")) and pk == "sequential" and res.k >= 2 and not given and map_look.ground_kind(t) == "light":
        # thin marks and raised blocks leave the ramp's palest step, which is the land's own colour
        more = cf.palette(t, pk, res.k + 1, rev, anchor=anchor)["colors"]
        return more[:-1] if rev else more[1:]
    return cf.palette(t, pk, res.k, rev, anchor=anchor, extend=res.kind == "categorical" and res.k > held)["colors"]


def _own_slots(plan, l, res, colors: list[str]) -> list[str]:
    """A categorical layer starts at the first palette colour no earlier categorical layer of this map took; the first point layer of a map
    takes colours that stand apart as small dots."""
    t = plan.tokens
    taken = plan.__dict__.setdefault("_cat_taken", [])
    whole = list(t.get("categorical") or [])
    first = not taken
    # the colours another layer names for its classes are that layer's: olive was a flood warning's area and a site under a watch on one page
    others = [x for x in getattr(plan, "layers", None) or [] if x is not l and x.kind and (x.spec.get("classification") or {}).get("colors")]
    named = _colors_taken(plan, others) if others and not (l.spec.get("classification") or {}).get("colors") else set()
    if (taken or named) and res.k < len(whole):
        used = {u.upper() for u in taken} | named
        free = [x for x in cf.palette(t, "categorical", len(whole), False)["colors"] if x.upper() not in used]
        if len(free) >= res.k and any(x.upper() in used for x in colors):
            colors = free[:res.k]
    if first and l.kind == "point" and 3 <= res.k < len(whole):
        n = sum(str(c) != "Other" for c in res.categories[:res.k]) or res.k       # 'Other' takes a grey of its own afterwards
        pal = cf.palette(t, "categorical", len(whole), False)["colors"]
        worn = _colors_taken(plan, [x for x in getattr(plan, "layers", None) or [] if x is not l and x.kind and x.spec.get("role") != "context" and _explicit_colors(x.spec)])
        own = [x for x in pal if x.upper() not in worn]    # a colour another layer names is that layer's: street photos in red beside red maples
        apart = apart_for_points(own if len(own) >= n else pal, n) or (own[:n] if len(own) >= n and any(x.upper() in worn for x in pal[:n]) else None)
        if apart:
            left = iter([*apart, *(x for x in whole if x not in apart)])
            seats = sorted(range(res.k), key=lambda i: str(res.categories[i]) == "Other" if i < len(res.categories) else False)
            given = dict(zip(seats, left, strict=False))
            colors = [given[i] for i in range(res.k)]
    taken += list(colors)
    return list(colors)


def _other_in_grey(plan, l, res, c: dict, colors: list[str]) -> list[str]:
    """'Other' is a neutral, apart from the named categories; of the brand's neutrals the middle one that reads as neither the land nor
    'No data' as each is drawn, areas with no data half see-through (a grey that does is a second, unnamed class)."""
    t = plan.tokens
    greys = [x for x in (t.get("neutral_ramp") or []) if isinstance(x, str)]
    if len(colors) < 2 or (getattr(res, "categories", None) or [None])[-1] != "Other" or not greys:
        return colors
    near = [x for x in (t.get("land"), t.get("no_data")) if isinstance(x, str)]
    if len(near) == 2 and l.kind == "polygon" and map_emphasis.config(plan.spec, plan.look) != "off":
        near[1] = drawn(near[1], near[0], map_emphasis.NODATA_OPACITY)
    middle = len(greys) // 2
    clear = [g for g in greys if all(cl.delta_e(g, x) >= TWIN_DE for x in near)]
    grey = min(clear, key=lambda g: abs(greys.index(g) - middle)) if clear else greys[middle]
    l.notes.append("'Other' is drawn in the brand's neutral grey, apart from the named categories")
    total = int(l.gdf[l.value_field].nunique()) if l.value_field in l.gdf.columns else 0
    if c.get("max_categories") is None and total <= len(cf.extended_categorical(t, total, partial=True) or []):
        plan.findings.append({"id": "MAP-CART-044", "severity": "INFO", "layer": l.id,
                              "message": f"layer '{l.id}': {total} categories, so the smallest are grouped as 'Other'; "
                                         f"classification.max_categories: {total} colours every one (the brand's status and "
                                         "ramp colours are added after its categorical palette)"})
    return list(colors[:-1]) + [grey]


def _hinted(plan, l, res, colors: list[str]) -> list[str]:
    """Categories whose name or field says a colour (a 'Red Line', a route's own colour) take the brand colour nearest it."""
    if l.value_field not in l.gdf.columns:
        return colors
    hints = cf.colour_hints(l.gdf, l.value_field, list(res.categories))
    if len(hints) < 2:
        return colors
    pool = list(plan.tokens.get("categorical") or [])
    amber = (plan.tokens.get("status") or {}).get("warning")
    if amber and str(amber).upper() not in {str(x).upper() for x in colors} and any(cf.hue_gap(h, amber) + AMBER_GAIN < min(cf.hue_gap(h, x) for x in pool) for h in hints.values()):
        pool.append(amber)                                 # no palette colour is near orange: an Orange Line was drawn violet
    out, notes = cf.match_colour_hints(list(res.categories), list(colors), pool, hints)
    l.notes += notes
    l._hinted = hints
    return out


def _spread(l, k: int, own: dict, pk: str, name, rev: bool, t: dict) -> list[str]:
    """A palette of the person's own: its brand tokens in order, stretched or cut to the class count."""
    toks = [str(x) for x in own.get("colors") or []]
    if len(toks) >= k:
        pick = [toks[round(i * (len(toks) - 1) / max(1, k - 1))] for i in range(k)] if pk != "categorical" else toks[:k]
    else:
        pick = [toks[min(len(toks) - 1, int(i * len(toks) / k))] for i in range(k)]
    l.notes.append(f"layer '{l.id}': coloured by your palette '{name}' ({len(toks)} brand tokens)")
    return [mp.resolve_color(x, t, f"layer '{l.id}' palette {name}") for x in (pick[::-1] if rev else pick)]


def _as_given(l, res, given, colors: list[str], t: dict) -> list[str]:
    """classification.colors, one a class; an entry left null keeps the palette's own colour, so one class can be called out alone."""
    what = "categories" if res.kind == "categorical" else "classes"
    if len(given) != res.k:
        raise mp.PlanError(f"layer '{l.id}': classification.colors has {len(given)} entries but there are {res.k} {what} ({', '.join(res.labels)})", gc.EXIT_USAGE)
    return [colors[i] if x in (None, "", "auto") else mp.resolve_color(x, t, f"layer '{l.id}' class color") for i, x in enumerate(given)]


def ground_classes(plan, l, res, c: dict, colors: list[str]) -> list[str]:
    """A polygon class named in classification.background (a catch-all "rest of the county") is ground: drawn in the brand's greys, so it does
    not compete with the classes the map is about. On points the word means drawn first."""
    names = [str(x) for x in (c.get("background") or [])]
    hit = [i for i, lab in enumerate(res.labels) if str(lab) in names] if l.kind == "polygon" and res.kind == "categorical" else []
    out = list(colors)
    for n, i in enumerate(hit):
        out[i] = neutral_rest_color(plan.tokens, n)
    if hit:
        l.notes.append(f"classification.background: {', '.join(res.labels[i] for i in hit)} drawn in the brand's greys, as ground")
    return out


def neutral_rest_color(tokens: dict, i: int) -> str:
    """The grey a class of a highlighted layer's rest takes with rest: neutral: the brand's neutral ramp, steps 1 to 3 in turn, so areas
    side by side stay apart."""
    ramp = list((tokens or {}).get("neutral_ramp") or [])
    steps = ramp[1:4] or ramp or [(tokens or {}).get("frame") or (tokens or {}).get("land")]
    return steps[i % len(steps)]


def rest_greys(plan, l, n: int) -> list[str]:
    """The greys of the n classes a highlight holds back under rest: neutral: the brand's in turn, without one that as drawn reads as a class
    in its own colour or as this layer's No data; where none is left, the one farthest from them."""
    t = plan.tokens
    land, ramp = t.get("land") or t["background"], [c for c in (t.get("neutral_ramp") or [])[1:] if isinstance(c, str)]
    group = getattr(l, "group_opacity", 1.0)
    s = float(1.0 if group is None else group) * (float(l.fill_opacity) if l.kind == "polygon" and getattr(l, "fill_opacity", None) is not None else 1.0)
    others = [drawn(c, land, s) for c in l.colors or [] if str(c).startswith("#")]
    if l.cls is not None and getattr(l.cls, "nodata", 0):
        others.append(drawn(t["no_data"], land, s * float(getattr(l, "nodata_opacity", 1.0) or 1.0)))

    def gap(c: str) -> float:
        return min((cl.delta_e(drawn(c, land, s), x) for x in others), default=99.0)
    clear = [c for c in dict.fromkeys(neutral_rest_color(t, i) for i in range(3)) if gap(c) >= TWIN_DE] or [max(ramp, key=gap) if ramp else neutral_rest_color(t, 0)]
    return [clear[i % len(clear)] for i in range(n)]


def apart_for_points(pal: list[str], k: int) -> list[str] | None:
    """The categorical colours a point layer of k classes takes: the palette's first k when they stand apart as small dots, for normal vision
    and every colour-vision type, else the palette's first colour with the k - 1 others that keep the closest pair farthest apart (a search one
    colour at a time gave blue and violet to two of five kinds of tree). -> the colours, or None to keep them."""
    def closest(cols) -> float:
        return min((cl.cvd_min_delta_e(a, b) for a, b in itertools.combinations(cols, 2)), default=99.0)
    now = closest(pal[:k])
    if now >= POINT_DE or k > len(pal):
        return None
    best = max(((pal[0], *rest) for rest in itertools.combinations(pal[1:], k - 1)), key=closest)
    return list(best) if closest(best) > now else None


def cvd_pair_repair(colors: list, counts: list, palette: list, cats: list, hints: dict | None = None) -> tuple[list, str] | None:
    """The two largest classes, which meet most on the map, kept further apart than the rest: when they are too close under colour-vision
    simulation the second takes, of the palette's unused colours and the other classes' (swapped), the one farthest from the largest's.
    'Other' keeps its grey; a class whose own colour is known (`hints`) takes none of another hue. -> (colours, why) or None when the pair already stands apart or nothing is better."""
    n = min(len(colors), len(counts))
    if n < 2:
        return None
    named = [k for k in range(n) if str(cats[k] if k < len(cats) else "") != "Other"]
    if len(named) < 2:
        return None
    i0, i1 = sorted(named, key=lambda k: -float(counts[k] or 0))[:2]
    a, b = str(colors[i0]), str(colors[i1])
    if not (a.startswith("#") and b.startswith("#")):
        return None
    now = float(cl.cvd_min_delta_e(a, b))
    if now >= PAIR_DE:
        return None
    used = {str(x).upper() for x in colors}
    cands = [(x, None) for x in palette if str(x).upper() not in used] + [(colors[k], k) for k in named if k not in (i0, i1)]

    if hints:                                              # an Orange Line is no violet one, whatever that does for the pair: its name and its key tell it
        def fits(k, col):
            return cats[k] not in hints or cf.hue_gap(hints[cats[k]], col) <= HINT_HUE
        cands = [(x, k) for x, k in cands if fits(i1, x) and (k is None or fits(k, b))]

    def ok(col, swap_k):
        trial = list(colors)
        trial[i1] = col
        if swap_k is not None:
            trial[swap_k] = b
        hexes = [str(x) for x in trial if str(x).startswith("#")]
        twins = any(cl.delta_e(p_, q_) < TWIN_DE for j, p_ in enumerate(hexes) for q_ in hexes[j + 1:])
        return trial, float(cl.cvd_min_delta_e(a, str(col))), twins
    best = None
    for col, k in cands:
        trial, de, twins = ok(col, k)
        if not twins and de > now and (best is None or de > best[1]):
            best = (trial, de)
    if best is None:
        return None
    return best[0], (f"its two largest classes ('{cats[i0]}', '{cats[i1]}') were {now:.1f} apart under colour-vision simulation; "
                     f"'{cats[i1]}' takes another colour ({best[1]:.1f} apart)")


def is_ramp(colors: list) -> bool:
    """Three or more colours that only get darker, or only lighter: classes in an order (minutes, ages), where neighbours are meant to be close
    and "another hue" would break the reading."""
    hexes = [str(x) for x in colors if str(x).startswith("#")]
    if len(hexes) < 3 or len(hexes) != len(colors):
        return False
    lab = [cl.lab(x) for x in hexes]
    steps = [q[0] - p_[0] for p_, q in zip(lab, lab[1:], strict=False)]
    if not (all(s > 4 for s in steps) or all(s < -4 for s in steps)):
        return False
    hues = [math.degrees(math.atan2(v[2], v[1])) for v in lab if math.hypot(v[1], v[2]) > 6]
    return all(abs((h - hues[0] + 180) % 360 - 180) <= 40 for h in hues)


# ------------------------------------------------------------------------------------------------------------- measured as drawn
def drawn(color: str, ground: str, strength: float) -> str:
    """The colour a reader sees: a mark of this strength over the ground."""
    return color if strength >= 1 else cl.mix(ground, color, strength)


def shortfalls(colors: list[str], ground: str | None, water: str | None, strength=1.0, names: bool = False, loose=()) -> dict:
    """How far each limit is missed as drawn, {what: how much}: every class off the land and off the water; neighbours of a ramp apart, or any
    two categories. `strength` is one number or one a class; `loose` are the class numbers whose colour is not the builder's to hold."""
    s = [float(strength)] * len(colors) if isinstance(strength, (int, float)) else [float(x) for x in strength]
    base = ground or "white"
    seen = [drawn(c, ground, x) if ground else c for c, x in zip(colors, s, strict=True)]
    out: dict = {}

    def short(what, measured, limit):
        if measured < limit:
            out[what] = out.get(what, 0.0) + (limit - measured) / limit
    for i, x in enumerate(seen):
        if i in loose:
            continue
        if ground:
            short("land", cl.delta_e(x, base), GROUND_DE)
        if water:
            short("water", cl.delta_e(x, water), WATER_DE)
    pairs = [(i, j) for i in range(len(seen)) for j in range(i + 1, len(seen))] if names else [(i, i + 1) for i in range(len(seen) - 1)]
    for i, j in pairs:
        if i in loose and j in loose:
            continue
        short("classes", cl.cvd_min_delta_e(seen[i], seen[j]), CATEGORY_DE if names else RAMP_DE)
    return out


def surface_strength(colors: list[str], fades: list[float] | None, strength: float, ground: str, free: bool) -> tuple[list[float] | None, float, str]:
    """(the classes' fades, the surface's strength, what changed in words) a classed picture is drawn with: neighbours that read as one colour
    over the land lose the fade of the low classes first, then, where the strength is the builder's to choose, the surface takes the least
    strength that tells them apart (the relief under it still shows), or all of it."""
    def told(f, s):
        seen = [drawn(c, ground, s * (f[i] if f else 1.0)) for i, c in enumerate(colors)]
        return min((cl.cvd_min_delta_e(a, b) for a, b in zip(seen, seen[1:])), default=TWIN_DE) >= TWIN_DE
    if told(fades, strength):
        return fades, strength, ""
    words = "the lower classes are not faded: faded, two classes read as one colour" if fades else ""
    if told(None, strength) or not free or strength >= 1:
        return None, strength, words
    step = limits.get("strength_step")
    more = [round(strength + step * i, 2) for i in range(1, round((1.0 - strength) / step) + 1)]
    at = next((s for s in more if told(None, s)), 1.0)
    return None, at, "; ".join(x for x in (words, f"drawn at {at:.0%} strength: at {strength:.0%} two classes read as one colour over the land") if x)


def wet(plan, l) -> bool:
    """Whether a layer's areas are held off the water's colour: water lies beside them."""
    c = l.spec.get("classification") or {}
    # the pages of an atlas take the whole map's answer (apart_from_water), or an inland page and a coastal one draw one class in two colours
    return c["apart_from_water"] if isinstance(c.get("apart_from_water"), bool) else mp.water_near(plan, l)


def hold_layers(plan) -> None:
    """Every vector layer's colours measured as they are drawn, at the strength its emphasis leaves it, and what is still too close said."""
    if plan.look == "classic":
        return
    for l in plan.layers:
        if l.kind not in ("polygon", "line", "point") or l.role in ("context", "labels") or getattr(l, "smooth", None):
            continue
        if l.cls is not None:
            small_cells(plan, l)
            small_patches(plan, l)
            hold_apart(plan, l)
            seat_neighbours(plan, l)
            report(plan, l)
        elif l.kind == "polygon" and l.fill and not l.wedge_info and not getattr(l, "footprint", False):
            _hold_fill(plan, l)
        quiet_points(plan, l)


def small_cells(plan, l) -> None:
    """A grid of small cells takes the whole of the ramp, solid: the palest class off the land and the water, the darkest as dark as the brand's
    hue goes. In cells of a millimetre the three darkest classes read as one, and the faded low ones as the sea."""
    from display import edges
    c = l.spec.get("classification") or {}
    if (l.palette_kind != "sequential" or not l.colors or c.get("colors") or user_palette(palette_of(l.spec).get("name")) or len(l.colors) < 3
            or map_look.ground_kind(plan.tokens) != "light" or plan.tokens.get("_chroma_cap") is not None or not edges.cells_small(plan, l)):
        return
    anchor, dark = getattr(l, "_warm", None) or _anchor(l, plan.tokens) or plan.tokens["emphasis"], cl.lab(l.colors[0])[0] < cl.lab(l.colors[-1])[0]
    ramp = map_look.for_small_cells(anchor, len(l.colors))
    l.colors, l.class_opacity = ramp[::-1] if dark else ramp, None
    l.notes.append(f"layer '{l.id}': its cells are small on the sheet, so its classes take the whole of the ramp and none is faded")


def small_steps(plan, l, c: dict) -> None:
    """Classes of a number on small patches here and there (the fires of twenty-five years): the palest step of an area's ramp is the land's colour, and
    nothing beside it says there is an area. They take the ramp small cells take."""
    if c.get("colors") or user_palette(palette_of(l.spec).get("name")) or map_look.ground_kind(plan.tokens) != "light" or plan.tokens.get("_chroma_cap") is not None:
        return
    anchor, dark = getattr(l, "_warm", None) or _anchor(l, plan.tokens) or plan.tokens["emphasis"], cl.lab(l.colors[0])[0] < cl.lab(l.colors[-1])[0]
    ramp = map_look.for_small_cells(anchor, len(l.colors))
    l.colors, l.class_opacity = ramp[::-1] if dark else ramp, None
    l.notes.append(f"layer '{l.id}': its areas are small patches on open land, so its palest class starts darker than the land")


def small_patches(plan, l) -> None:
    """Categories drawn as small patches here and there are solid: a see-through fill is for areas that lie edge to edge, and in patches of a millimetre
    on open land it read as a stain of the ground."""
    from display import edges, symbols
    asked = {"opacity", "fill_opacity"} & set(l.spec.get("symbol") or {})
    steps = l.cls.kind == "numeric" and l.palette_kind == "sequential" and len(l.colors or []) >= 2
    if (l.kind != "polygon" or l.role != "polygons" or not (steps or l.cls.kind == "categorical" and l.palette_kind == "categorical") or asked or l.gdf is None or not len(l.gdf)
            or plan.extent is None or not str((l.colors or [""])[0]).startswith("#")):
        return
    width, share = edges.patches(l.gdf.geometry.values, plan.extent)
    if width * symbols.sheet_frame(plan).scale < limits.get("small_patch_mm") and share < limits.get("small_patch_share_max"):
        l.fill_opacity = l.symbol["opacity"] = 1.0
        if steps:
            return small_steps(plan, l, l.spec.get("classification") or {})
        l.notes.append(f"layer '{l.id}': its areas are small patches on open land, so they are drawn solid")


def seat_neighbours(plan, l) -> None:
    """The categories of an area layer seated so that no two areas side by side wear the closest of its colours. The colours stay the ones chosen; which
    category has which changes only where neighbours are hard to tell apart: a brown district lay inside an olive one, two apart in the key and one on the map."""
    c = l.spec.get("classification") or {}
    if (l.kind != "polygon" or l.cls.kind != "categorical" or l.palette_kind != "categorical" or c.get("colors") or c.get("keep_absent") or c.get("ordered")
            or getattr(l, "_hinted", False) or l.spec.get("bivariate") or len(l.colors or []) != l.cls.k or not 3 <= l.cls.k <= limits.get("seated_classes_max")
            or not all(str(x).startswith("#") for x in l.colors) or user_palette(palette_of(l.spec).get("name"))):
        return
    fixed = backgrounds(l) | {i for i, x in enumerate(getattr(l.cls, "categories", None) or []) if str(x) == "Other"}
    pairs = _side_by_side(l)
    free = [i for i in range(l.cls.k) if i not in fixed]
    if not pairs or len(free) < 3:
        return
    land = plan.tokens.get("land") or plan.tokens["background"]
    k = float(getattr(l, "group_opacity", 1.0) or 1.0) * float(l.fill_opacity if l.fill_opacity is not None else 1.0)
    seen = {x: drawn(x, land, k) for x in l.colors}
    gap = {(a, b): cl.cvd_min_delta_e(seen[a], seen[b]) for a in seen for b in seen}
    need = limits.get("neighbour_delta_e_min")

    def score(cols) -> tuple:
        got = sorted(gap[cols[i], cols[j]] for i, j in pairs)
        return tuple(min(g, need) for g in got[:6])
    best, now = score(l.colors), list(l.colors)
    if best[0] >= need:
        return
    better = True
    while better:
        better = False
        for i, j in itertools.combinations(free, 2):
            trial = list(now)
            trial[i], trial[j] = trial[j], trial[i]
            if (s := score(trial)) > best:
                now, best, better = trial, s, True
    if now != list(l.colors):
        l.colors = now
        l.notes.append(f"layer '{l.id}': its colours are handed out so that areas side by side stand apart (closest pair {best[0]:.0f})")


def _side_by_side(l) -> set[tuple[int, int]]:
    """The pairs of classes with an area of one against an area of the other."""
    import shapely
    if l.value_field not in l.gdf.columns or len(l.gdf) > limits.get("seated_areas_max"):
        return set()
    at = {str(x): i for i, x in enumerate(l.cls.categories or [])}
    of = [at.get(str(v), -1) for v in l.gdf[l.value_field]]
    g = l.gdf.geometry.values
    a, b = shapely.STRtree(g).query(g, predicate="intersects")
    return {(min(of[i], of[j]), max(of[i], of[j])) for i, j in zip(a, b, strict=True) if i < j and of[i] != of[j] and of[i] >= 0 and of[j] >= 0}


def quiet_points(plan, l) -> None:
    """A point layer that its emphasis makes quieter is drawn solid, in the colour its strength leaves over the land. A see-through dot takes
    the colour of what lies under it, a line, an area or a picture, and then the key shows neither. A strength the MapSpec gives stays, and
    so does what a crowd of points gives up for the map under it."""
    k = float(getattr(l, "group_opacity", 1.0) or 1.0) / getattr(l, "crowded_at", 1.0)
    asked = (l.spec.get("symbol") or {}).get("opacity") if isinstance(l.spec.get("symbol"), dict) else None
    if asked is None and getattr(l, "emphasis", "primary") != "primary":
        at = k if l.cls is not None or not 0 < k < 1 else _seen_strength(plan, l, k)
        if at > k:
            l.group_opacity = min(1.0, float(l.group_opacity) * at / k)
        draw_solid(plan, l, at)


def _seen_strength(plan, l, k: float) -> float:
    """The strength from `k` up at which a layer of one colour can still be made out on the land (MAP-A11Y-007), where its colour can be."""
    land, need = plan.tokens.get("land") or plan.tokens["background"], limits.get("graphic_contrast_min")
    if not str(l.fill).startswith("#") or cl.contrast(l.fill, land) < need:
        return k
    step = limits.get("strength_step")
    return next((s for s in (min(1.0, round(k + step * i, 4)) for i in range(round((1.0 - k) / step) + 2)) if cl.contrast(drawn(l.fill, land, s), land) >= need), 1.0)


def may_be_solid(l) -> bool:
    """Whether a quiet part of a layer can be drawn solid: points of one size. Symbols sized by value and charts lie over each other and stay
    see-through."""
    return l.kind == "point" and l.role not in ("proportional", "charts")


def draw_solid(plan, l, k: float) -> None:
    """A point layer's colours mixed with the land at a strength, and the layer drawn solid in them."""
    if not may_be_solid(l) or not k < 1:
        return
    land = plan.tokens.get("land") or plan.tokens["background"]

    def pale(c):
        return drawn(c, land, k) if str(c).startswith("#") else c
    l.colors, l.fill, l.stroke = [pale(c) for c in l.colors or []], pale(l.fill), pale(l.stroke)
    l.nodata_fill = pale(getattr(l, "nodata_fill", None) or plan.tokens["no_data"])
    l.group_opacity, l.flat_at = min(1.0, round(float(getattr(l, "group_opacity", 1.0) or 1.0) / k, 6)), (*getattr(l, "flat_at", ()), round(k, 4))


def _strengths(l) -> list[tuple[float, float]]:
    """(the fill's strength, the whole layer's) to try, weakest first: first a see-through fill the MapSpec gives no strength for, then what its
    emphasis took, so a layer that is meant to be quieter stays the quieter one as long as it can."""
    f = float(l.fill_opacity if l.kind == "polygon" and l.fill_opacity is not None else 1.0)
    g = float(getattr(l, "group_opacity", 1.0) or 1.0)
    out, step = [(f, g)], limits.get("strength_step")
    asked = "opacity" in (l.spec.get("symbol") or {})
    while f < STRENGTH_MAX and not asked and l.kind == "polygon":
        f = min(STRENGTH_MAX, round(f + step, 2))
        out.append((f, g))
    while g < 1 and g * f < STRENGTH_MAX and not (asked and l.kind != "polygon"):
        g = min(1.0, round(g + step, 2))
        out.append((f, g))
    return out


def _draw_at(l, strength: tuple[float, float]) -> None:
    f, g = strength
    if l.kind == "polygon" and f != l.fill_opacity:
        l.fill_opacity = l.symbol["opacity"] = f
    if g != float(getattr(l, "group_opacity", 1.0) or 1.0):
        l.group_opacity = g


def hold_apart(plan, l) -> None:
    """The builder's own class colours, measured as this layer draws them and set apart when a limit is missed. The layer first grows
    stronger (a see-through mark mixes every class toward the land), then a ramp leaves its palest steps, then a class on the water's colour
    moves off it; a category too close to an earlier one takes the declared brand colour that stands farthest from the rest. A colour, a
    palette or a strength the MapSpec gives is left as given."""
    c, t = l.spec.get("classification") or {}, plan.tokens
    if not l.colors or c.get("colors") or l.spec.get("bivariate") or len(l.colors) != l.cls.k or user_palette(palette_of(l.spec).get("name")):
        return
    land = t.get("land") or t.get("background")
    names = l.cls.kind == "categorical" and l.palette_kind == "categorical"
    water = t.get("water") if l.kind == "polygon" and wet(plan, l) else None
    fades, loose, worn = getattr(l, "class_opacity", None), backgrounds(l), _worn_by_others(plan, l)

    def score(colors, strength):
        s = strength[0] * strength[1]
        return shortfalls(colors, land, water, [f * s for f in fades] if fades else s, names, loose)
    tries = _strengths(l)
    miss = score(l.colors, tries[0])
    if not miss:
        return
    before = list(l.colors)
    best, colors, strength = sum(miss.values()), before, tries[0]
    for s in tries:
        for trial in _candidates(l, t, names, water, s[0] * s[1], land, loose, worn):
            left = sum(score(trial, s).values())
            if left < best - 1e-6:
                best, colors, strength = left, trial, s
        if best <= 0:
            break
    if colors == before and strength == tries[0]:
        return
    moved = [str(l.cls.labels[i]) for i, (a, b) in enumerate(zip(before, colors, strict=True)) if a.upper() != b.upper()]
    why = {"land": "the land", "water": "the water", "classes": "one another"}
    l.notes.append(f"layer '{l.id}': as drawn, its classes came out too close to " + " and ".join(why[k] for k in miss)
                   + (f"; {', '.join(moved[:6])}{' ...' if len(moved) > 6 else ''} set apart" if moved else "")
                   + (f"; drawn at {strength[0] * strength[1]:.0%}" if strength != tries[0] else ""))
    l.colors = list(colors)
    _draw_at(l, strength)
    plan.palette_reports[l.id] = cf.palette_report(l.colors, t["background"])


def _hold_fill(plan, l) -> None:
    """An area layer of one colour that its emphasis fades into the land or the water, drawn as strong as it takes to be seen."""
    t = plan.tokens
    land = t.get("land") or t.get("background")
    if l.fill in (land, t.get("water")) or not str(l.fill).startswith("#"):
        return
    water = t.get("water") if mp.water_near(plan, l) else None
    tries = _strengths(l)

    def left(s):
        return sum(shortfalls([l.fill], land, water, s[0] * s[1]).values())
    if not left(tries[0]):
        return
    best = min(tries, key=lambda s: (round(left(s), 6), s))
    if best != tries[0]:
        _draw_at(l, best)
        l.notes.append(f"layer '{l.id}': as drawn, its colour read as the land or the water; drawn at {best[0] * best[1]:.0%}")


def backgrounds(l) -> set:
    """The classes that are ground, whose colour is meant to step back."""
    names = {str(x) for x in ((l.spec.get("classification") or {}).get("background") or [])}
    return {i for i, lab in enumerate(l.cls.labels) if str(lab) in names}


def _worn_by_others(plan, l) -> set:
    """The colours the other layers of the map are drawn in."""
    return {str(c).upper() for x in plan.layers if x is not l for c in [*(getattr(x, "colors", None) or []), getattr(x, "fill", None), getattr(x, "stroke", None)] if str(c).startswith("#")}


def _candidates(l, t: dict, names: bool, water: str | None, strength: float, land: str, loose: set, worn: set):
    """The colours to try, the ones that change least first."""
    now = list(l.colors)
    yield now
    if names:
        if not getattr(l, "_hinted", False):
            yield _spread_apart(t, now, list(getattr(l.cls, "categories", None) or []), land, water, strength, loose, worn)
        return
    off = map_look.FIELD_WATER_MIN_DE if strength < 1 else WATER_DE        # mixed toward the land, a colour needs more room to begin with
    if water:
        yield map_look.water_apart(now, water, t.get("label"), off)[0]
    if l.palette_kind != "sequential" or l.cls.kind == "categorical":
        return
    rev, anchor = _reversed(l, l.spec.get("classification") or {}), _anchor(l, t)
    for skip in range(1, 4):
        try:
            more = cf.palette(t, "sequential", len(now) + skip, rev, anchor=anchor)["colors"]
        except cf.ClassifyError:
            return
        cut = more[:-skip] if rev else more[skip:]
        yield cut
        if water:
            yield map_look.water_apart(cut, water, t.get("label"), off)[0]


def _spread_apart(t: dict, now: list[str], cats: list, land: str, water: str | None, strength: float, loose: set, worn: set = frozenset()) -> list[str]:
    """The categories in order, each keeping its colour while it stands apart from the ones before it, the land and the water as drawn; one
    that does not takes the declared brand colour that stands farthest from all of them ('Other' the neutral that does), one no other layer
    wears while such a one stands apart."""
    greys = [x for x in (t.get("neutral_ramp") or []) if isinstance(x, str)]
    pool = [c for c in dict.fromkeys([*(t.get("categorical") or []), *cf.extended_pool(t)]) if cl.delta_e(drawn(c, land, strength), land) >= limits.get("category_ground_delta_e_min")]
    out: list[str] = []
    fixed = [drawn(now[i], land, strength) for i in sorted(loose)]

    def room(color: str) -> float:
        x = drawn(color, land, strength)
        gaps = [cl.cvd_min_delta_e(x, y) / CATEGORY_DE for y in [drawn(o, land, strength) for o in out] + fixed]
        gaps += [cl.delta_e(x, land) / GROUND_DE] + ([cl.delta_e(x, water) / WATER_DE] if water else [])
        return min(gaps)
    for i, color in enumerate(now):
        if i not in loose and room(color) < 1:
            other = i < len(cats) and cats[i] == "Other"
            in_use = {x.upper() for x in now[i + 1:]} | {x.upper() for x in out}
            free = [x for x in (greys if other else pool) if x.upper() not in in_use]
            color = max([x for x in free if x.upper() not in worn and room(x) >= 1] or [color, *free], key=room)
        out.append(color)
    return out


# ------------------------------------------------------------------------------------------------------------- what is said
def report(plan, l) -> None:
    """Two classes of a layer still too close to tell apart, said once (MAP-CART-044); a pattern or a dash that tells them apart counts."""
    if l.cls is not None and l.cls.kind == "categorical" and l.colors and not l.spec.get("bivariate"):
        plan.findings += class_colour_twins(l.id, list(l.cls.labels), list(l.colors), counts=list(getattr(l.cls, "counts", None) or []))
        twins_told_apart(plan, l)


def class_colour_twins(lid: str, labels: list, colors: list, counts: list | None = None) -> list[dict]:
    """MAP-CART-044 (WARN) when two classes of one layer resolve to the same colour, or to colours closer than TWIN_DE
    (the closed basins and the Colorado drainage were one blue: @brand.accent is @brand.categorical.0 in the acropolisdocs brand)."""
    out = []
    for i in range(len(colors)):
        for j in range(i + 1, len(colors)):
            a, b = str(colors[i]), str(colors[j])
            if not (a.startswith("#") and b.startswith("#")):
                continue
            de = 0.0 if a.upper() == b.upper() else float(cl.delta_e(a, b))
            if de < TWIN_DE:
                li = labels[i] if i < len(labels) else i
                lj = labels[j] if j < len(labels) else j
                out.append({"id": "MAP-CART-044", "severity": "WARN", "layer": lid, "detail": {"classes": [str(li), str(lj)], "colors": [a, b], "delta_e": round(de, 1)},
                            "message": f"layer '{lid}': classes '{li}' and '{lj}' are " + ("the same colour" if de == 0 else f"only {de:.1f} apart (10 reads as two)")
                                       + f" ({a}, {b}); a reader cannot tell them apart. Note @brand.accent is @brand.categorical.0; give one of them another colour"})
    if counts and len(counts) >= 2 and len(colors) >= 2 and not out:
        order = sorted(range(min(len(counts), len(colors))), key=lambda k: -float(counts[k] or 0))[:2]
        a, b = str(colors[order[0]]), str(colors[order[1]])
        if a.startswith("#") and b.startswith("#"):
            de = float(cl.cvd_min_delta_e(a, b))
            if de < PAIR_DE and not (abs(order[0] - order[1]) == 1 and is_ramp(colors)):     # Neighbours on a light-to-dark ramp
                out.append({"id": "MAP-CART-044", "severity": "WARN", "layer": lid, "detail": {"classes": [str(labels[order[0]]), str(labels[order[1]])], "delta_e": round(de, 1)},
                            "message": f"layer '{lid}': its two largest classes '{labels[order[0]]}' and '{labels[order[1]]}' are {de:.1f} apart under colour-vision "
                                       f"simulation; they meet most on the map and need {PAIR_DE:g}: give one of them a colour of another hue"})
    return out


def twins_told_apart(plan, l) -> None:
    """MAP-CART-044 is not raised for two classes the map already tells apart by their hatching or dash pattern
    (the five hatched designation groups of Costa Rica's protected land were warned about although each had its own pattern)."""
    sym = l.symbol or {}
    marks = sym.get("_patterns") or sym.get("_class_dash")
    if not marks or l.cls is None:
        return
    labels = [str(x) for x in getattr(l.cls, "labels", None) or []]

    def mark(lab):
        i = labels.index(lab) if lab in labels else None
        return marks[i] if i is not None and i < len(marks) else None
    keep = []
    for f in plan.findings:
        two = (f.get("detail") or {}).get("classes") if f.get("id") == "MAP-CART-044" and f.get("layer") == l.id else None
        if two and len(two) == 2 and mark(two[0]) != mark(two[1]):
            l.notes.append(f"classes '{two[0]}' and '{two[1]}' are close in colour and told apart by their pattern")
            continue
        keep.append(f)
    plan.findings[:] = keep


def nodata_apart(plan, l) -> None:
    """No data told from the lowest class, flat or lit in 3D: when the brand's grey sits close to a class, the map's No data takes the neutral
    tone farthest from every class (and still off the ground), said in the layer's notes."""
    t, least = plan.tokens, limits.get("no_data_lightness_min")
    try:
        nd = t["no_data"]
        ls = [cl.oklab(c)[0] for c in l.colors if isinstance(c, str)]
        ground = cl.oklab(t.get("land") or t["background"])[0]
        if not ls or min(abs(cl.oklab(nd)[0] - x) for x in ls) >= least:
            return
        # only the brand's own greys (MAP-BRAND-001: every colour on the map is a token)
        cands = [x for x in (t.get("neutral_ramp") or []) if isinstance(x, str) and x.startswith("#")]
        cands += [t[k] for k in ("frame", "legend_frame", "line") if isinstance(t.get(k), str) and str(t.get(k)).startswith("#")]
        best, score = None, -1.0
        for c in dict.fromkeys(cands):
            L = cl.oklab(c)[0]
            if abs(L - ground) < least:
                continue
            sc = min(abs(L - x) for x in ls)
            if sc > score:
                best, score = c, sc
        if best is None or score < least:
            return
        t["no_data"] = best
        l.notes.append(f"No data drawn in the brand grey {best} (the usual {nd} sat beside the class colours)")
    except Exception:  # noqa: BLE001 - the brand's grey stands
        return


def ordered_colors(t: dict, k: int, how: dict, anchor: str | None, plan, kind: str = "polygon") -> tuple[list[str], str]:
    """The colours of k ordered classes from one brand anchor (the emphasis colour unless palette.anchor names one), light to
    dark towards the strong end, checked under colour-vision simulation; the exception class (when named) in the brand's danger colour."""
    ex = how.get("exception")
    n = k - (1 if ex is not None else 0)
    base = anchor or t["emphasis"]
    g = map_look.ground_kind(t)
    tried = []
    ground = t.get("land") or t["background"]
    thin_mark = kind in ("line", "point")
    need = limits.get("thin_class_contrast_min" if thin_mark else "ordered_area_contrast_min")
    for ramp in ((t["_ramp"],) if t.get("_ramp") else ("std", "bold")):         # a dark-ground pack's own order
        cols = map_look.sequential(base, max(n, 1), g, ramp)[:n]
        # the lightest class keeps its contrast with the ground: the ramp is stepped in from its light end until it holds
        for extra in range(1, 4):
            if cl.contrast(cols[0], ground) >= need:
                break
            cols = map_look.sequential(base, max(n, 1) + extra, g, ramp)[extra:extra + n]
        worst = min((cl.cvd_min_delta_e(a, b) for a, b in zip(cols, cols[1:])), default=99.0)
        tried.append((worst, cols, ramp))
        if worst >= CATEGORY_DE:
            break
    worst, cols, ramp = max(tried, key=lambda x: x[0])
    if thin_mark and n >= limits.get("thin_ramp_classes_min") and g == "light" and not t.get("_ramp"):
        thin = map_look.thin_ramp(base, n, ground)
        de_now = min((cl.delta_e(a, b) for a, b in zip(cols, cols[1:])), default=99.0)
        de_thin = min((cl.delta_e(a, b) for a, b in zip(thin, thin[1:])), default=99.0)
        cvd_thin = min((cl.cvd_min_delta_e(a, b) for a, b in zip(thin, thin[1:])), default=99.0)
        if de_thin > de_now and cvd_thin >= min(worst, CATEGORY_DE) and cl.contrast(thin[0], ground) >= need:
            cols, worst, ramp = thin, cvd_thin, "thin-mark"
    if how["strong"] == "first":
        cols = cols[::-1]
    if ex is not None:
        cols = cols[:ex] + [t["status"]["danger"]] + cols[ex:]
    note = (f"ordered classes on one ramp of {base} ({ramp}), strongest at the {how['strong']} class"
            + ("; the exception class in the brand's danger colour" if ex is not None else "")
            + (f"; neighbouring classes are only {worst:.0f} apart under colour-vision simulation (under {CATEGORY_DE:g}): name another palette.anchor"
               if worst < CATEGORY_DE else ""))
    if worst < CATEGORY_DE:
        plan.findings.append({"id": "MAP-CART-015", "severity": "WARN", "message": note, "detail": {"min_cvd_delta_e": round(worst, 1)}})
    return cols, note


def smooth_surface(plan, l) -> None:
    """A density surface made with `smooth: true` (geo_ops: fine bands that stack) is drawn as a smooth heat map: each fine band in its
    own step of the layer's ramp, no edges, and a continuous ramp in the legend, named at its ends by the first and last coarse classes. The coarse classes
    stay the layer's classes, so the checks, the highlight and the counts read the map as before."""
    ly = l.spec
    if l.kind != "polygon" or l.gdf is None or "band_fine" not in l.gdf.columns or l.cls is None or getattr(l.cls, "kind", None) != "numeric":
        return
    import map_types
    if not any(isinstance(o, dict) and o.get("op") == "density_surface" and o.get("smooth") for o in (ly.get("ops") or [])) \
            and not map_types.is_smooth(ly.get("ops")):
        return
    import pandas as pd

    import legend as lg
    fine = pd.to_numeric(l.gdf["band_fine"], errors="coerce").fillna(1).astype(int).to_numpy() - 1
    n = int(fine.max()) + 1
    t = plan.tokens
    kind = l.palette_kind if l.palette_kind in ("sequential", "diverging") else "sequential"
    try:
        cols = cf.palette(t, kind, n, _reversed(l, l.spec.get("classification") or {}), anchor=_anchor(l, t))["colors"]
    except cf.ClassifyError:
        return
    l.smooth = {"fine": fine, "colors": cols}
    l.stroke, l.stroke_w_mm = "none", 0.0
    k = l.cls.k
    if l.legend_block is not None:
        lspec = {**ly, "title": l.title}
        labs = list(l.cls.labels[:k])
        stops = [{"label": labs[0], "pos": 0.0}, {"label": labs[-1], "pos": 1.0}]      # a heat ramp reads from its two ends; five names crowd it
        l.legend_block = lg.ramp_block(lspec, stops, cols, t, note=(ly.get("legend") or {}).get("note"))
    plan.notes.append(f"layer '{l.id}': drawn smooth, {n} steps of the ramp with no edges; the legend is a continuous ramp named at its ends")


# ------------------------------------------------------------------------------------------------------------- layers of one colour
def neutral(t: dict, i: int) -> str:
    ramp = t.get("neutral_ramp") or [t["frame"]]
    return ramp[min(i, len(ramp) - 1)]


def neutral_on_land(t: dict, i: int = 3, skip=()) -> str:
    """The mid brand neutral from step `i`, or the first darker step that keeps limits.get("graphic_contrast_min")
    contrast on the land (MAP-A11Y-007)."""
    ramp = t.get("neutral_ramp") or [t["frame"]]
    land = t.get("land")
    if not land:
        return neutral(t, i)
    skip = {str(c).upper() for c in skip}
    for j in range(min(i, len(ramp) - 1), len(ramp)):
        if cl.contrast(ramp[j], land) >= limits.get("graphic_contrast_min") and ramp[j].upper() not in skip:
            return ramp[j]
    return max((c for c in ramp if c.upper() not in skip) or ramp, key=lambda c: cl.contrast(c, land))


def _explicit_colors(ly: dict) -> list[str]:
    sym = ly.get("symbol") or {}
    return [sym[k] for k in ("color", "fill") if sym.get(k)]


def _ramp_tokens(t: dict, ly: dict) -> list[str]:
    """The colours a layer's own ramp can show: a raster's, or a classed number's."""
    r = ly.get("raster") or {}
    c = ly.get("classification") or {}
    kind = str(r.get("ramp") or "sequential") if ly.get("role") == "raster" else "diverging" if "diverging" in str(palette_of(ly).get("name") or "") or c.get("midpoint") is not None else "sequential"
    if kind == "hypsometric":
        sea, land = map_look.hypsometric_parts(t)
        return [sea, land, *map_look.hypsometric(sea, land, 4, 4, map_look.ground_kind(t))]
    return [x for x in t.get({"categorical": "categorical", "diverging": "diverging_ramp"}.get(kind, "sequential_ramp")) or [] if isinstance(x, str)]


def _is_categorical(c: dict) -> bool:
    from display import classes
    return cf.ALIASES.get(c.get("method", classes.default_class_method()), c.get("method")) == "categorical"


def _colors_taken(plan, layers=None) -> set:
    """The colours layers already show: named ones, those of categorical classes, a raster's ramp, and the accent a proportional layer uses."""
    t = plan.tokens
    used = set()
    for l in plan.layers if layers is None else layers:
        ly = l.spec
        for v in _explicit_colors(ly) + list((ly.get("classification") or {}).get("colors") or []):
            try:
                used.add(mp.resolve_color(v, t).upper())
            except mp.PlanError:
                pass
        if l.cls is not None and l.cls.kind == "categorical":
            worn = l.colors or []
            if plan.look == "classic" and len(worn) <= len(t["categorical"]):        # that look keeps the picture it had: the palette's first colours count as taken
                worn = map_look.categorical_pick(t, len(worn))
            used |= {str(x).upper() for x in worn if str(x).startswith("#")}
        if l.role == "proportional" and not _explicit_colors(ly):
            used.add(t["emphasis"].upper())
        if l.role == "raster" and (l.raster or {}).get("src") != "service":     # points over a raster must not share its hue
            used |= {x.upper() for x in _ramp_tokens(t, ly)}
    return used


STREAM_WORDS = re.compile(r"^(?!.*\b(paths?|trails?|roads?|routes?|rail(way)?s?|gauges?|crossings?|bridges?)\b).*\b(rivers?|streams?|creeks?|canals?|waterways?|brooks?)\b", re.I)
COASTLINE_WORDS = re.compile(r"(?<![a-z])coast(?:line|lines)?(?![a-z])", re.I)


def is_coastline(l) -> bool:
    """A line layer that is the coast: its id, title or source (a path, a library id) says coastline."""
    ly = getattr(l, "spec", None) or {}
    src = ly.get("source") or {}
    words = " ".join(str(x or "") for x in (getattr(l, "id", ""), ly.get("title"), src.get("path"), src.get("id")))
    return bool(COASTLINE_WORDS.search(words.replace("_", " ").replace("-", " ").replace(".", " ")))


def _said_stream(l) -> str:
    """The words of a layer (its id, title or source) that say it is running water, or ""."""
    ly = getattr(l, "spec", None) or {}
    src = ly.get("source") or {}
    words = [str(x or "") for x in (getattr(l, "id", ""), ly.get("name"), ly.get("title"), str(src.get("path") or "").rsplit("/", 1)[-1], src.get("id"))]
    return next((w for w in (re.sub(r"[_.\-/]", " ", w) for w in words if w) if STREAM_WORDS.search(w)), "")


def is_stream(l) -> bool:
    """A line layer that is running water: its id, title or source says rivers or streams, and no other thing on them (a river gauge, a river town)."""
    return getattr(l, "kind", None) == "line" and bool(_said_stream(l))


def is_river_shape(l) -> bool:
    """An area layer that is a river's own water, drawn from bank to bank: not the basin, the park or the district named for one."""
    said = _said_stream(l) if getattr(l, "kind", None) == "polygon" else ""
    return bool(said) and not BY_THE_RIVER.search(said)


BY_THE_RIVER = re.compile(r"\b(basins?|catchments?|watersheds?|districts?|zones?|parks?|areas?|council|count(y|ies)|corridors?|buffers?|flood\w*|valleys?|wards?|sites?)\b", re.I)


def assign_palette(plan) -> None:
    """Every line or point layer that names no colour gets the next brand palette colour no other layer shows, so two layers never share one
    by accident and the whole palette is used before any colour repeats. An area layer with no fill takes it on its edge, or as its fill when
    the map is about those areas. A layer marked supporting or background chooses after the others, so the subject has one colour whatever lies
    under it on this output or the next. Layers that name a colour keep it; classified, proportional and context layers are not touched. The
    choice is written into the layer's symbol and noted."""
    t, classic = plan.tokens, plan.look == "classic"
    used = _colors_taken(plan)
    palette = list(t["categorical"])
    order = list(t.get("categorical_order") or range(len(palette)))     # near-twin colours wait their turn
    near = set(used)                       # every colour in use, the hue families of classed ramps too
    for l in plan.layers:
        c = l.spec.get("classification") or {}
        if c and not classic and not _is_categorical(c):
            near |= {x.upper() for x in _ramp_tokens(t, l.spec)}
    # beside classes a layer with no free colour of its own steps back to a neutral; two plain layers alone share the palette
    classed = (near - used) | _colors_taken(plan, [l for l in plan.layers if l.spec.get("classification") or l.role == "raster"])
    greys: set = set()
    given: dict = {}                       # the colours handed out so far, to lines and outlines and to points: a grey beside an olive line reads as one
    k = 0

    def room(color: str, others) -> float:
        return min((cl.cvd_min_delta_e(color, u) for u in others if u != color.upper()), default=99.0)

    def vivid(color: str) -> float:
        return math.hypot(*cl.oklab(color)[1:])
    turn = {} if classic else {"supporting": 1, "background": 2}
    subject = {l.id for l in map_emphasis.subject_layers(plan.spec, plan.layers)}
    for l in sorted(plan.layers, key=lambda x: turn.get(x.spec.get("emphasis"), 0)):          # the ground takes what the subject leaves
        ly, sym = l.spec, l.spec.get("symbol") or {}
        outline = l.role == "polygons" and l.kind == "polygon" and not l.wedge_info and mp._is_outline(ly) and not classic
        shaded = outline and map_emphasis.subject_area(plan, l)
        to = "fill" if shaded else "stroke" if outline else "color"
        if (l.role not in mp.AUTO_ROLES and not outline) or ly.get("classification") or (_explicit_colors(ly) and not outline):
            continue
        if outline and (sym.get("stroke") or mp.water_polygons(l) or waters.ice_polygons(l)):         # lakes are filled in the water colour, glaciers in the ice's
            continue
        pal = palette_of(ly)
        if pal.get("anchor") or pal.get("name") == "brand_neutral":        # the palette's one colour, on an outline's edge or on the mark
            own = mp.resolve_color(pal["anchor"], t, f"layer '{l.id}' palette.anchor") if pal.get("anchor") else neutral(t, 3)
            ly["symbol"] = dict(sym, **{to: own})
            plan.notes.append(f"layer '{l.id}' takes " + (f"{pal['anchor']} ({own}) from palette.anchor" if pal.get("anchor") else f"a mid brand neutral ({own}) from palette: brand_neutral"))
            used.add(str(own).upper())
            near.add(str(own).upper())
            continue
        if l.kind == "line" and not outline and not classic and is_coastline(l):
            ly["symbol"] = dict(sym, color=t["frame"])         # a coastline is ground, drawn and keyed in the ground's coast ink
            plan.notes.append(f"layer '{l.id}' is a coastline and takes the ground's coast colour ({t['frame']}); write symbol.color to change it")
            continue
        if l.kind == "line" and not outline and not classic and is_stream(l):
            ink = waters.water_ink(t)
            ly["symbol"] = dict(sym, color=ink)                # streams in olive beside lakes in blue read as paths
            used.add(ink.upper())
            near.add(ink.upper())
            given.setdefault("line", set()).add(ink.upper())
            plan.notes.append(f"layer '{l.id}' is running water and takes the ink of water names ({ink}); write symbol.color to change it")
            continue
        free = [i for i in order if palette[i].upper() not in used]
        far = [i for i in free if room(palette[i], near) >= map_look.CATEGORICAL_FLOOR] if not classic else []
        quiet, drawn_as = ly.get("emphasis") in turn, "point" if l.kind == "point" else "line"
        if not far and not outline and not classic and (quiet or classed and l.id not in subject):
            grey = neutral_on_land(t, 3, skip=greys)
            beside, best = greys | given.get(drawn_as, set()), max((room(palette[i], greys | given.get(drawn_as, set())) for i in free), default=0.0)
            if room(grey, beside) >= min(best, limits.get("layers_delta_e_min")):
                greys.add(grey.upper())
                ly["symbol"] = dict(sym, color=grey)
                plan.notes.append(f"layer '{l.id}'" + (f" (emphasis: {ly['emphasis']})" if quiet else "")
                                  + f" takes a mid brand neutral ({grey}): no free palette colour stands apart from the classes")
                continue
            # a second neutral reads as the first, a grey as the olive line beside it: the free palette colour farthest from everything drawn keeps the two layers apart
            far = [max(free, key=lambda i: room(palette[i], near | greys))] if free else []
        elif not far and free and classed and not classic:                 # nothing is free of the classes: the subject stands out, its ground steps back
            far = [min(free, key=lambda i: vivid(palette[i])) if quiet else max(free, key=lambda i: room(palette[i], near | greys))]
        i = far[0] if far else (free[0] if free else order[k % len(order)])
        k += 1
        used.add(palette[i].upper())
        near.add(palette[i].upper())
        given.setdefault(drawn_as, set()).add(palette[i].upper())
        ly["symbol"] = dict(sym, **{to: f"@brand.categorical.{i}"})
        plan.notes.append(f"layer '{l.id}' is what the map is about and names no fill, so its areas are shaded in brand palette color categorical.{i} ({palette[i]}); "
                          "symbol.fill: none draws an outline" if shaded else
                          f"layer '{l.id}' is an outline (no fill), so its edge takes brand palette color categorical.{i} ({palette[i]})" if outline else
                          f"layer '{l.id}' named no color, so it takes brand palette color categorical.{i} ({palette[i]})")


def distinct_point_fill(plan, l, t: dict) -> str:
    """The first unclassed point layer that names no colour takes the emphasis colour; a later one the first brand categorical colour that
    stands apart from the earlier ones (MAP-CART-016)."""
    first = t["emphasis"]
    if l.role not in ("points", None) or l.cls is not None:
        return first
    earlier = []
    for o in plan.layers:
        if o is l:
            break
        if o.kind == "point" and o.role in ("points", None) and o.cls is None and isinstance(getattr(o, "fill", None), str) and o.fill.startswith("#"):
            earlier.append(o.fill)
    if not earlier:
        return first
    for c in [first] + [x for x in (t.get("categorical") or []) if isinstance(x, str)]:
        try:
            if all(cl.delta_e(c, e) >= PAIR_DE for e in earlier):
                return c
        except Exception:  # noqa: BLE001 - a colour the library cannot read is passed over
            continue
    return first


def see_through_apart(plan, l, sym: dict) -> None:
    """A see-through area named one fill whose mix with the land reads as the water is made more solid, in small steps, until it stands apart;
    the colour stays the brand token. When no strength sets it apart, the plan says so."""
    t = plan.tokens or {}
    fill, land, water = sym.get("_fill"), t.get("land"), t.get("water")
    if l.kind != "polygon" or l.role == "context" or not all(isinstance(c, str) and c.startswith("#") for c in (fill, land, water)):
        return
    try:
        op = float(sym.get("opacity", 1.0))
    except (TypeError, ValueError):
        return
    if op >= STRENGTH_MAX:
        return
    # read by its hue over the land, a see-through area is held as far off the water as a field's classes, wherever water is drawn
    near = lambda o: cl.delta_e(cl.mix(land, fill, o), water) < map_look.FIELD_WATER_MIN_DE  # noqa: E731
    if not near(op):
        return
    o = op
    while near(o) and o + 0.05 <= STRENGTH_MAX + 1e-9:
        o = round(o + 0.05, 2)
    if near(o):
        plan.notes.append(f"layer '{l.id}': its see-through fill over the land reads close to the water's colour at any opacity up to "
                          f"{STRENGTH_MAX:.0%}; give it another fill (symbol.fill) where water lies beside it")
        return
    sym["opacity"] = o
    plan.notes.append(f"layer '{l.id}': opacity {op:g} over the land read as the water's colour; drawn at {o:g} so the areas stand apart from the water")


def palette_colors(ly: dict) -> None:
    """`palette.colors` is where a person writes the colours of a layer's classes; the drawing reads `classification.colors`. The first passed `set` and changed nothing on
    the map, so it is moved to the second where that has none of its own."""
    p, c = ly.get("palette"), ly.get("classification")
    if not isinstance(p, dict) or not p.get("colors") or not isinstance(c, dict) or c.get("colors"):
        return
    ly["classification"] = {**c, "colors": p["colors"]}
    rest = {k: v for k, v in p.items() if k != "colors"}
    if rest:
        ly["palette"] = rest
    else:
        ly.pop("palette")
