"""Visual hierarchy between a map's data layers (1.13.0).

Every data layer used to be drawn at full strength, so a supporting layer (transmission lines under a rate map, say) competed with the
layers that carry the map's point. Each data layer now has an emphasis:

    primary      full strength: the layers the map is about
    supporting   drawn as one see-through group at SUPPORTING_OPACITY: there for context, readable, quieter
    background   at BACKGROUND_OPACITY: barely there, for orientation only

A layer sets it with `emphasis:` (primary, supporting, background, or auto, the default). Under auto the map's `message` decides: a layer
whose id, legend title or legend label shares a word with the message is primary, and the other auto layers are supporting. Nothing changes
when only one data layer is drawn, when no layer matches the message and none is marked primary, or when `style.hierarchy: off` (and under
the classic look, which keeps the 0.16 drawing). The legend's keys are drawn at the same strength as the layer, so key and map agree. The No
data class of a classed area layer is drawn half see-through (NODATA_OPACITY) for the same reason: it is not what the map is about.

Opacity only: the colours stay the brand's own (MAP-BRAND-001), they just let the ground through.
"""
from __future__ import annotations

import functools
import re

import numpy as np

import limits


EMPHASIS = ("auto", "primary", "supporting", "background")
SUPPORTING_OPACITY = 0.55
BACKGROUND_OPACITY = 0.3
OPACITY = {"primary": 1.0, "supporting": SUPPORTING_OPACITY, "background": BACKGROUND_OPACITY}
NODATA_OPACITY = 0.5           # the No data class of a classed area layer: drawn half see-through, so the grey does not read as a class of its own
FULL_STRENGTH_WARN = 3          # MAP-CART-038 when this many data layers or more are all drawn at full strength
SKIP_ROLES = ("context", "contour", "hillshade", "raster")

STOP = {"the", "and", "for", "with", "from", "that", "this", "which", "while", "where", "what", "when", "into", "onto", "over", "under", "than",
        "then", "their", "there", "these", "those", "them", "they", "its", "it's", "are", "was", "were", "been", "being", "has", "have", "had",
        "not", "but", "all", "any", "each", "per", "own", "out", "off", "one", "two", "three", "more", "most", "less", "least", "much", "many",
        "why", "how", "who", "whom", "our", "your", "his", "her", "about", "around", "near", "across", "between", "within", "without", "also",
        "only", "very", "some", "such", "same", "other", "both", "even", "just", "like", "comes", "come", "make", "makes", "made", "show", "shows",
        "map", "maps", "layer", "layers", "data", "number", "numbers", "count", "counts", "share", "total", "times", "time", "year", "years",
        "above", "below", "and/or", "via", "every", "where's", "it", "is", "of", "in", "on", "to", "a", "an", "by", "or", "as", "at", "be"}


def stem(w: str) -> str:
    w = w.lower().strip("'’")
    if w.endswith("'s") or w.endswith("’s"):
        w = w[:-2]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss") and not w.endswith("us"):
        return w[:-1]
    return w


# a name made of letters and a figure (5G, M4, PM2.5) says which thing is meant; a figure with its unit (30m, 100MW, 1990s) says how much of it
NAMED_WITH_A_FIGURE = re.compile(r"[A-Za-z]+-?\d+|\d[A-Z]")


def words(text) -> set[str]:
    """The content words of a text, stemmed (plural s and ies): 'Hydro dams, 100 MW' -> {hydro, dam}. Numbers and short words are left out, names such as
    5G are not."""
    out = set()
    for w in re.split(r"[^\w’']+", str(text or "")):
        if NAMED_WITH_A_FIGURE.fullmatch(w):
            out.add(w.lower())
            continue
        if len(w) < 3 or w.isdigit() or any(c.isdigit() for c in w):
            continue
        s = stem(w)
        if s not in STOP and w.lower() not in STOP and len(s) >= 3:
            out.add(s)
    return out


def layer_words(l) -> set[str]:
    ly = l.spec or {}
    lg = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
    # 5.25.6 (run 13, item 37): a categorical layer's class names count too. The Ely land-cover layer ("Woods and scrub", "Water, fen and
    # marsh") was drawn at 40 percent as supporting while the message named its fens and woods
    cl = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
    _lb = cl.get("labels") or []
    _lb = list(_lb.values()) if isinstance(_lb, dict) else list(_lb)       # labels may be a mapping (value -> label)
    classes = [str(x) for x in list(cl.get("order") or []) + _lb if isinstance(x, (str, int, float))]
    return words(" ".join(str(v) for v in (l.id.replace("_", " ").replace("-", " "), l.title, lg.get("title"), lg.get("label"),
                                             ly.get("name"), *classes) if v))


def config(spec: dict, look: str) -> str:
    st = spec.get("style") if isinstance(spec.get("style"), dict) else {}
    h = st.get("hierarchy")
    if h in (False, "off"):
        return "off"
    if h is None and look == "classic":
        return "off"
    return "auto"


def candidates(plan) -> list:
    return [l for l in plan.layers if l.role not in SKIP_ROLES and l.kind != "raster" and getattr(l, "context_kind", None) is None]


def subject_layers(spec: dict, layers) -> list:
    """1.22.0: the layers a map is about, known before anything is styled: the ones marked `emphasis: primary`, and the ones the `message`
    names (the same word test as `assign`); when neither picks one, the layers that carry a `highlight:`. An empty list means the message
    singles nothing out, and the whole of the data is the subject. `extent: {mode: fit_message}` frames these (map_plan), and the message
    check measures them (lints/story_lint.py)."""
    cands = [l for l in layers if l.role not in SKIP_ROLES and l.kind != "raster" and getattr(l, "context_kind", None) is None]
    msg = words((spec or {}).get("message"))
    asked = {l.id: str((l.spec or {}).get("emphasis") or "auto") for l in cands}
    hit = [l for l in cands if asked[l.id] == "primary" or (asked[l.id] == "auto" and layer_words(l) & msg)]
    if hit and len(hit) < len(cands):
        return hit
    marked = [l for l in cands if (l.spec or {}).get("highlight") is not None]
    return marked


def subject_area(plan, l) -> bool:
    """Whether an area layer that names no fill is what the map is about, so its areas are shaded: marked primary, or named by the message while
    it is not the ground another layer lies on (the outline of a state round its sites stays an outline)."""
    import map_types
    ly, sym = l.spec, l.spec.get("symbol") or {}
    if sym.get("fill") or sym.get("stroke") or map_types.carried_by_names(plan, l):          # a typographic map's names carry it, not its fills
        return False
    if (ly.get("emphasis") or "auto") != "auto":
        return ly["emphasis"] == "primary"
    lg, said = ly.get("legend"), words(plan.spec.get("message"))
    from display import symbols
    if l.kind != "polygon" or lg is False or (isinstance(lg, dict) and lg.get("include") is False) or not layer_words(l) & said:
        return False
    return not any(symbols.lies_on(o, l) for o in candidates(plan) if o is not l and (o.kind != "line" or layer_words(o) & said))


ANSWER_OPS = ("viewshed", "line_of_sight", "isochrone", "coverage_share", "population_covered")


def _answers_from(l) -> bool:
    """5.24.3 (run day 12, i034.14): a layer made by an op that answers the map's question from a site (what a light sees, how far one
    walks) is the subject with the site: Cape Akrotiri's visible land was "supporting" (40 percent) because its title shares no word with
    the message, and the red drew pale pink over the relief."""
    ops = []
    for src in (getattr(l, "provenance", None) or {}, (getattr(l, "spec", None) or {}).get("provenance") or {}):
        ops += [o for o in (src.get("ops") or []) if isinstance(o, dict)]
    ops += [o for o in ((getattr(l, "spec", None) or {}).get("ops") or []) if isinstance(o, dict)]
    return any(str(o.get("op") or "").split(":")[-1] in ANSWER_OPS for o in ops)


OVERLAY_OPS = ("intersect", "intersection", "union", "difference", "symmetric_difference", "overlap")
TOGETHER = {"both", "either", "neither", "all", "any", "shared", "overlap"}


def _made_of(l, hit: set) -> bool:
    """5.29.0 (first pass 48-43): the layer that holds what the named layers have together (within reach of both services) is one of the things
    compared, so it is as strong as they are: made from one of them by an overlay, or titled for two of them together."""
    ops = [o for src in (getattr(l, "provenance", None) or {}, getattr(l, "spec", None) or {}) for o in (src.get("ops") or []) if isinstance(o, dict)]
    over = any(str(o.get("op") or "").split(":")[-1] in OVERLAY_OPS and {str(o.get("other_layer") or ""), str(o.get("layer") or "")} & hit for o in ops)
    title = {w.lower() for w in re.findall(r"[A-Za-z]+", str((getattr(l, "spec", None) or {}).get("title") or getattr(l, "title", "") or ""))}
    return over or (len(hit) >= 2 and bool(title & TOGETHER))


def least_strength(plan, l) -> float:
    """The strength from which the lines of a layer, or the edges of one drawn in outline, are told from the land; 0 for one drawn in areas or points."""
    if not (l.kind == "line" or (l.kind == "polygon" and getattr(l, "outline", False))):
        return 0.0
    import colorlib as cl
    land, inks = plan.tokens.get("land"), [c for c in ((l.colors if l.cls is not None else None) or [l.stroke]) if str(c or "").startswith("#")]
    own, need = float(getattr(l, "stroke_opacity", 1.0) or 1.0), limits.get("thin_class_contrast_min")
    if not inks or not str(land or "").startswith("#"):
        return 0.0
    return next((s / 100 for s in range(5, 100, 5) if min(cl.contrast(cl.mix(land, c, s / 100 * own), land) for c in inks) >= need), 1.0)


def assign(plan) -> dict:
    """Give each data layer its emphasis and draw strength. -> {layer id: emphasis}; also plan.emphasis, notes and MAP-CART-038."""
    mode = config(plan.spec, getattr(plan, "look", "classic"))
    layers = candidates(plan)
    asked = {l.id: str((l.spec or {}).get("emphasis") or "auto") for l in layers}
    tiers: dict[str, str] = {lid: v for lid, v in asked.items() if v in OPACITY}
    autos = [l for l in layers if asked[l.id] == "auto"]
    why = ""
    if autos:
        if mode == "off" or len(layers) < 2:
            tiers.update({l.id: "primary" for l in autos})
            why = "style.hierarchy off" if mode == "off" else "one data layer"
        else:
            msg = words(plan.spec.get("message"))
            hit = {l.id for l in autos if layer_words(l) & msg}
            any_primary = bool(hit) or any(v == "primary" for v in tiers.values())
            if not any_primary:
                tiers.update({l.id: "primary" for l in autos})
                why = "no layer is named in the message"
            else:
                for l in autos:
                    tiers[l.id] = "primary" if l.id in hit or _answers_from(l) or _made_of(l, hit) else "supporting"
                why = "the layers the message names are primary"
    # 5.25.6 (run 14 item 38): two background line layers (Métro, RER) at 30 percent read as one grey in the map and in the key; quiet line
    # layers that must be told apart are drawn at least at the supporting strength
    quiet_lines = [l for l in layers if l.kind == "line" and tiers.get(l.id, "primary") == "background"]
    lift = len(quiet_lines) >= 2 and len({str(getattr(l, "stroke", "") or "").upper() for l in quiet_lines}) >= 2
    # 5.25.11 (run 18, issue 54-18): background points over a raster (peaks over slope classes) faded to a pale pink that the raster's colours
    # swallowed, in the map and the key; points over a picture are drawn at least at the supporting strength
    picture = any(getattr(x, "role", None) == "raster" and (x.spec or {}).get("visible", True) is not False for x in plan.layers)
    lifted_pts = []
    own_strength: dict[str, float] = {}
    faint: dict[str, float] = {}
    for l in layers:
        tier = tiers.get(l.id, "primary")
        l.emphasis = tier
        k = OPACITY[tier]
        if lift and l in quiet_lines:
            k = max(k, SUPPORTING_OPACITY)
        if picture and tier == "background" and l.kind == "point" and k < SUPPORTING_OPACITY:
            k = SUPPORTING_OPACITY
            lifted_pts.append(l.id)
        src_ = (l.spec or {}).get("source") or {} if isinstance(getattr(l, "spec", None), dict) else {}
        if tier == "background" and isinstance(l.legend_block, dict) and str(src_.get("id") or "").startswith("ref.context.") \
                and "legend" not in (l.spec or {}):
            # 5.25.7 (run 16, 46-3): a background context layer (the world's lakes under a city map) took a row of the key beside the data;
            # it is ground, as the bundled ground is, and keeps a row only when its legend: is written
            l.legend_block = None
            plan.notes.append(f"layer '{l.id}' is background context ({src_.get('id')}) and is kept out of the key; write its legend: to key it")
        own = ((l.spec or {}).get("symbol") or {}).get("opacity") if isinstance((l.spec or {}).get("symbol"), dict) else None
        if k < 1 and own is not None and asked.get(l.id) == "auto":
            # 5.27.0 (first pass 64-57): symbol.opacity: 1 on the lochs was drawn at 0.55, because the message does not name them; the strength
            # the MapSpec gives is the layer's strength, and only an emphasis it asks for makes it quieter
            k, own_strength[l.id] = 1.0, float(own)
        if k < SUPPORTING_OPACITY and (least := least_strength(plan, l)) > k:
            k, faint[l.id] = min(least, SUPPORTING_OPACITY), min(least, SUPPORTING_OPACITY)
        if k < 1:
            l.group_opacity = float(getattr(l, "group_opacity", 1.0)) * k
        if mode != "off" and l.cls is not None and getattr(l.cls, "nodata", 0) and l.kind == "polygon":
            l.nodata_opacity = NODATA_OPACITY
    plan.emphasis = {l.id: l.emphasis for l in layers}
    quiet = [l for l in layers if l.emphasis != "primary"]
    if quiet:
        if lift:
            plan.notes.append("emphasis: " + ", ".join(l.id for l in quiet_lines) + f" are background lines of different colours, so they are drawn at "
                              f"{SUPPORTING_OPACITY:.0%}, not {BACKGROUND_OPACITY:.0%}, to stay apart in the map and the key")
        if lifted_pts:
            plan.notes.append("emphasis: " + ", ".join(lifted_pts) + f" are background points over a raster, so they are drawn at {SUPPORTING_OPACITY:.0%}, "
                              f"not {BACKGROUND_OPACITY:.0%}, to stay visible over its colours")
        if faint:
            plan.notes.append("emphasis: " + ", ".join(f"{i} at {v:.0%}" for i, v in faint.items()) + f", not {BACKGROUND_OPACITY:.0%}: a thin line is seen on the land, and in the key, from there on")
        plan.notes.append("emphasis: " + "; ".join(f"{l.id} {l.emphasis} ({own_strength.get(l.id, faint.get(l.id, OPACITY[l.emphasis])):.0%}{', its own opacity' if l.id in own_strength else ''})" for l in quiet)
                          + f"; primary at full strength: {', '.join(l.id for l in layers if l.emphasis == 'primary') or 'none'}"
                          + (f" ({why})" if why else "") + ". A layer's `emphasis:` sets it by hand.")
    elif len(layers) >= FULL_STRENGTH_WARN and mode != "off" and autos:
        # 5.25.13 (run 20, issue 58-10): layers each marked primary by hand or by compose (three modes' reach, compared as equals) are not
        # a hierarchy left undone
        plan.findings.append({"id": "MAP-CART-038", "severity": "WARN", "detail": {"layers": [l.id for l in layers]},
                              "message": f"all {len(layers)} data layers are drawn at full strength, so nothing stands out "
                                         f"({why or 'every layer is marked primary'}); give the layers that only support the point "
                                         "emphasis: supporting (drawn at 55 percent) or background (30 percent), or name the main layers in the message"})
    return plan.emphasis


# ---------------------------------------------------------------------------------------------------------------- the subject's contrast budget (5.5.0)
BOOST_WIDTH_K = 1.6           # 5.5.0 (Q-01): a subject line drawn this much wider than the look's line, within the bounds below
BOOST_MIN_MM = 0.9
BOOST_MAX_MM = 2.0
BOOST_CASING_MM = 0.5         # a casing in the page colour round it, so it lifts off a busy ground
RASTER_STEP_BACK = 0.8        # a raster that is not the subject, when the subject is a line or points
REFERENCE_WEIGHT = 600        # city and capital names one weight lighter than the 700 they take when they are the map's own
ATTENTION_MIN = 0.15          # 5.6.0 (Q-01): the share of the picture's attention the subject should hold; under it the build boosts again
BOOST2_WIDTH_K = 1.5          # ...the subject's line this much wider again (to BOOST2_MAX_MM)
BOOST2_MAX_MM = 2.8
BOOST2_POINT_K = 1.4
BOOST2_RASTER = 0.6           # ...a raster that is not the subject at this opacity
BOOST2_REST_K = 0.75          # ...context and supporting layers at this share of their strength


STATION_ON_LINE_SHARE = 0.8     # 5.25.6: share of a point layer's points on a subject line for it to be drawn as stations
STATION_K = 1.5                 # a station's diameter, in widths of the line it sits on


def stations_on_lines(plan, subj) -> list[str]:
    """5.25.6 (run 14 item 41): Montréal's 68 métro stations, red discs 1.4 times larger than their lines, hid the line colours the map was
    about. A subject point layer whose points sit on a subject line layer (stations on their lines) is drawn as a transit map draws stations:
    a page-coloured dot ringed in the label colour, about one and a half line widths across, never enlarged. -> notes."""
    lines = [l for l in subj if l.kind == "line" and getattr(l, "gdf", None) is not None and len(l.gdf)]
    if not lines or any(isinstance(o, dict) and o.get("op") == "schematize" for l in lines for o in ((getattr(l, "spec", None) or {}).get("ops") or [])):
        return []                                      # a schematic draws its own stations and interchange rings
    out = []
    t = plan.tokens
    try:
        import shapely
        crs = lines[0].gdf.crs
        if crs is None or crs.is_geographic:
            return []
        wmax = max(float(l.stroke_w_mm or 0.5) for l in lines)
        net = shapely.union_all(np.concatenate([l.gdf.geometry.to_numpy() for l in lines]))
    except Exception:  # noqa: BLE001
        return []
    for l in subj:
        sp_ = getattr(l, "spec", None) or {}
        sym_spec = sp_.get("symbol") if isinstance(sp_.get("symbol"), dict) else {}
        if l.kind != "point" or getattr(l, "gdf", None) is None or not len(l.gdf) or getattr(l, "symbol", None) is None or "size" in sym_spec or "color" in sym_spec or "fill" in sym_spec \
                or getattr(l, "role", "") == "proportional" \
                or getattr(l, "cls", None) is not None:
            continue
        try:
            d = l.gdf.geometry.distance(net).to_numpy()
        except Exception:  # noqa: BLE001
            continue
        if float((d <= 80.0).mean()) < STATION_ON_LINE_SHARE:
            continue
        size = round(max(1.2, min(float(l.symbol.get("_size_mm") or 2.0), wmax * STATION_K)), 2)
        l.symbol["_size_mm"] = size
        l.symbol["_station"] = True
        l.symbol["_stroke_mm"] = 0.3
        l.fill, l.stroke = t["background"], t["label"]
        l.symbol["_color"] = t["background"]
        out.append(f"{l.id} drawn as stations ({size:g} mm page-coloured dots ringed in the label colour), so the lines keep their colours")
    return out


def subject_attention(svg_text: str, ids) -> float | None:
    """5.6.0 (Q-01): the share of the picture's attention (spectral-residual saliency, as the draft readings measure it) on the subject's
    own marks (attention.layer_share). None when it cannot be measured here."""
    import attention
    return attention.layer_share(svg_text, ids)


def _named_lines(plan) -> list:
    """The line layers whose own names are written on the map (its rivers, its routes): those names are what the map is read for, and the
    towns beside them are the reference, whether or not the message says the word for the layer."""
    labels = plan.spec.get("labels")
    named = {str(b.get("layer")) for b in (labels if isinstance(labels, list) else [labels]) if isinstance(b, dict)}
    return [l for l in plan.layers if l.kind == "line" and str(l.id) in named and getattr(l, "emphasis", None) not in ("background", "supporting")]


def subject_boost(plan) -> list[str]:
    """5.5.0 (Q-01, HIER-1): when the message names a line or point layer (a route, a ship's track, a set of sites), that layer is made the
    strongest mark: a line is widened (BOOST_WIDTH_K, BOOST_MIN_MM to BOOST_MAX_MM) and cased in the page colour, a raster that is not the
    subject steps back to RASTER_STEP_BACK, and the reference names (cities, capitals) are set a weight lighter. The Mayflower's route held
    about 3% of the attention under a full-strength sea floor. Off with `style.subject_boost: off`, under the classic look, or when a layer
    sets its own width. -> notes (what was done, so the draft says it)."""
    st = plan.spec.get("style") if isinstance(plan.spec.get("style"), dict) else {}
    if getattr(plan, "look", "classic") == "classic" or st.get("subject_boost") in (False, "off"):
        return []
    subj = [l for l in subject_layers(plan.spec, plan.layers) if l.kind in ("line", "point")]
    if not subj:
        plan._quiet_reference = bool(_named_lines(plan))
        return []
    t = plan.tokens
    done: list[str] = []
    for l in subj:
        sym = l.spec.get("symbol") if isinstance(l.spec.get("symbol"), dict) else {}
        # 5.23.0 (cold reads of the golden flow maps): graduated widths carry the values, so they are never widened, and their key keeps its
        # widths (they were all raised to the boosted width, and five width classes read as one in the key)
        if l.kind == "line" and "width" not in sym and not sym.get("graduated") and not (getattr(l, "symbol", None) or {}).get("_widths"):
            w0 = float(l.stroke_w_mm or 0.5)
            w = round(min(BOOST_MAX_MM, max(w0 * BOOST_WIDTH_K, BOOST_MIN_MM)), 2)
            if w > w0:
                l.stroke_w_mm = w
                sym["_width_mm"] = w
                l.casing = {"color": t["background"], "extra_mm": BOOST_CASING_MM, "opacity": 1.0}
                done.append(f"{l.id} widened to {w:g} mm and cased in the page colour")
    for l in plan.layers:
        if l.role == "raster" and l not in subj:
            r = l.spec.setdefault("raster", {}) if isinstance(l.spec, dict) else {}
            if r.get("opacity", "auto") in (None, "auto"):          # 5.15.0: auto is the default, so it is not the person's value
                r["opacity"] = RASTER_STEP_BACK
                done.append(f"{l.id} stepped back to {RASTER_STEP_BACK:.0%}")
    done += stations_on_lines(plan, subj)
    plan._quiet_reference = True
    plan._subject_ids = [l.id for l in subj]
    if st.get("subject_boost") == "strong":
        # 5.6.0 (Q-01): the measured pass found the subject under ATTENTION_MIN of the attention: stronger again, and the rest steps back
        for l in subj:
            if l.kind == "line" and "width" not in (l.spec.get("symbol") if isinstance(l.spec.get("symbol"), dict) else {}):
                w = round(min(BOOST2_MAX_MM, float(l.stroke_w_mm or 0.5) * BOOST2_WIDTH_K), 2)
                l.stroke_w_mm = w
                l.casing = {"color": t["background"], "extra_mm": BOOST_CASING_MM * 1.4, "opacity": 1.0}
                done.append(f"{l.id} widened again to {w:g} mm")
            elif l.kind == "point" and getattr(l, "symbol", None) is not None and "size" not in l.symbol and not l.symbol.get("_station"):
                l.symbol["_size_mm"] = round(float(l.symbol.get("_size_mm") or 2.0) * BOOST2_POINT_K, 2)
                done.append(f"{l.id} points drawn {BOOST2_POINT_K:g} times larger")
        for l in plan.layers:
            if l in subj or l.kind == "raster":
                continue
            if l.role in ("context", "contour") or getattr(l, "emphasis", "primary") != "primary":
                l.group_opacity = float(getattr(l, "group_opacity", 1.0) or 1.0) * BOOST2_REST_K
        for l in plan.layers:
            if l.role == "raster" and l not in subj:
                r = l.spec.setdefault("raster", {}) if isinstance(l.spec, dict) else {}
                if r.get("opacity", "auto") in (None, "auto") or float(r["opacity"]) > BOOST2_RASTER:
                    r["opacity"] = BOOST2_RASTER
        done.append(f"the ground, the context and other layers stepped back to {BOOST2_RASTER:.0%} and {BOOST2_REST_K:.0%}")
    done.append("city and capital names set a weight lighter")
    note = ("emphasis: the subject (" + ", ".join(l.id for l in subj) + ") is the strongest mark: " + "; ".join(done)
            + ". style.subject_boost: off keeps the look's own strengths.")
    plan.notes.append(note)
    return [note]


# ---------------------------------------------------------------------------------------------------------------- emphasis inside a layer (1.22.0)
# The message often singles out part of a layer, not a layer: one end of the values ("the cheapest power"), a few of them ("the top 5 dams")
# or named ones ("the n41 sites", "Quincy"). 1.13.0 could draw that (`highlight:`), but only when the spec spelled it out. `suggest_highlight`
# reads the message against the layer's own values and classes and returns the `highlight:` block that says the same thing; the message check
# offers it (MAP-STORY-006) and `highlight: auto` on the layer applies it.
LOW_WORDS = {"lowest", "fewest", "cheapest", "smallest", "weakest", "slowest", "shortest", "poorest", "thinnest", "sparsest", "minimum"}
HIGH_WORDS = {"highest", "greatest", "largest", "biggest", "busiest", "strongest", "fastest", "tallest", "richest", "densest", "priciest",
              "costliest", "maximum", "peak"}
TOP_N = re.compile(r"\b(?:top|largest|biggest|busiest|highest)\s+(\d{1,3}|two|three|four|five|six|seven|eight|nine|ten|twelve|twenty)\b", re.I)
NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "twenty": 20}
NAMED_MAX_UNIQUE = 5000          # a text column with more distinct values than this is not searched for names
NAMED_MAX_COLUMNS = 16


# 2.4.0 (V-03): class values that are everyday words ("almost none" is not a name). They match the message only when it quotes
# them or capitalises them mid-sentence ("the 'None' class", "where None is drawn").
VALUE_STOP = {"none", "other", "others", "unknown", "yes", "no", "all", "n/a", "na", "null", "nil", "zero", "some", "many", "few", "high", "low",
              "medium", "mid", "partial", "full", "mixed", "missing", "not", "nothing", "everything", "any"}
QUOTES = "\"'\u2018\u2019\u201c\u201d"


def _quoted_or_capitalised(v: str, msg: str) -> bool:
    w = re.escape(v)
    if re.search("[" + QUOTES + "]" + w + "[" + QUOTES + "]", msg, re.I):
        return True
    for m in re.finditer(r"(?<!\w)" + w + r"(?!\w)", msg):
        word = m.group(0)
        before = msg[:m.start()].rstrip()
        if word[:1].isupper() and before and before[-1] not in ".!?:":     # capitalised, and not because it starts a sentence
            return True
    return False



@functools.lru_cache(maxsize=1)
def _full_names() -> dict:
    """{a country's full name: every short form of it} for the countries whose full name holds another name in it: "the Democratic Republic of the
    Congo" is Dem. Rep. Congo, and not the Congo beside it."""
    import geopandas as gpd
    import gmap_common as gc
    from display import names as dn
    g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / "ne_50m_countries.parquet", columns=["NAME", "ADMIN", "geometry"])
    return {str(a): frozenset({dn.key(n), dn.key(a)}) for n, a in zip(g["NAME"], g["ADMIN"], strict=True) if " " in str(a)}


def named_in(message, texts) -> set[str]:
    """The texts the message names: whole words, case ignored, three characters or more (two when one is a digit: n41, I5)."""
    from display import names as dn
    msg = str(message or "")
    out: set[str] = set()
    if not msg.strip():
        return out
    for full, forms in _full_names().items():
        said = re.compile(rf"(?<!\w){re.escape(full)}(?!\w)", re.I)
        if said.search(msg) and (its := {str(t) for t in texts if dn.key(t) in forms}):
            out |= its
            msg = said.sub(" ", msg)                       # what is said in full is not said again by a word of it
    for v in {str(t) for t in texts}:
        v_ = v.strip()
        if len(v_) < 3 and not (len(v_) == 2 and any(ch.isdigit() for ch in v_)):
            continue
        if v_.lower() in STOP:
            continue
        if v_.lower() in VALUE_STOP:
            if _quoted_or_capitalised(v_, msg):
                out.add(v)
            continue
        if re.search(r"(?<!\w)" + re.escape(v_) + r"(?!\w)", msg, re.I):
            out.add(v)
    return out


def compound_only(v: str, msg: str, longer: set[str]) -> bool:
    """5.20.0 (run day 1, item 1): True when every place the message names the value is the first word of a longer value of the layer:
    "national" in "national parks" is the designation National Park, not the desig_type National (MAP-STORY-006 suggested highlighting the
    national designations of Costa Rica's protected land)."""
    hits = list(re.finditer(r"(?<!\w)" + re.escape(v.strip()) + r"(?!\w)\s+([A-Za-z][\w-]*)", msg, re.I))
    if not hits or len(hits) < len(re.findall(r"(?<!\w)" + re.escape(v.strip()) + r"(?!\w)", msg, re.I)):
        return False
    for m in hits:
        nxt = m.group(1).lower()
        forms = {nxt, nxt[:-1] if nxt.endswith("s") else nxt, nxt[:-3] + "y" if nxt.endswith("ies") else nxt}
        if not any(any(x.startswith(f"{v.strip().lower()} {f}") for x in longer) for f in forms):
            return False
    return True


# 5.21.5 (run days 3 to 5 TODO): a value named just before one of these nouns names something else ("the Columbia River", "transmission lines")
# unless the layer itself is of that kind (a dams layer and "Grand Coulee Dam")
OTHER_THING = {"river", "rivers", "creek", "lake", "lakes", "valley", "basin", "mountains", "mountain", "range", "county", "counties", "city",
               "line", "lines", "network", "grid", "corridor", "corridors", "plant", "plants", "station", "stations", "dam", "dams", "bay",
               "sound", "sea", "gorge", "plateau", "region", "metro", "state", "island", "islands", "peninsula", "road", "roads", "highway",
               "street", "streets", "park", "parks", "district", "area", "areas", "airport", "port"}


def _names_other_thing(v: str, msg: str, l) -> bool:
    """True when every place the message names `v` it is followed by a noun of OTHER_THING the layer's own id and name do not carry."""
    own = f"{getattr(l, 'id', '')} {getattr(l, 'name', '') or ''} {(getattr(l, 'spec', None) or {}).get('name') or ''}".lower().replace("_", " ")
    allm = list(re.finditer(r"(?<!\w)" + re.escape(v.strip()) + r"(?!\w)(\s+([A-Za-z]+))?", msg, re.I))
    if not allm:
        return False
    for m in allm:
        nxt = (m.group(2) or "").lower()
        if nxt not in OTHER_THING:
            return False
        stem = nxt[:-1] if nxt.endswith("s") else nxt
        if re.search(r"\b" + re.escape(stem), own):
            return False
    return True


def _own_kind(v: str, l) -> bool:
    """Whether a value is only the word for what the layer holds: 'River' in a layer of rivers (5.29.0, first pass 6-31: a message about rivers
    was read as asking for the featurecla River, which would have greyed the same rivers where they run through a lake)."""
    own = f"{getattr(l, 'id', '')} {getattr(l, 'name', '') or ''} {(getattr(l, 'spec', None) or {}).get('name') or ''}".lower().replace("_", " ").replace("-", " ")
    stem = v.strip().lower().rstrip("s")
    return " " not in stem and bool(stem) and stem in {w.rstrip("s") for w in own.split()}


def whole_state(v: str, l, uniq: list) -> bool:
    """Whether a value of an area layer is the name of the state the areas are parts of: Oklahoma County in a map of Oklahoma's counties
    (5.29.0, first pass 72-45)."""
    if getattr(l, "kind", None) != "polygon":
        return False
    from tnm import _ABBR
    states = {x.lower() for x in _ABBR}
    return v.strip().lower() in states and sum(u.strip().lower() in states for u in uniq) <= max(1, 0.2 * len(uniq))


PLACE_COLUMN = re.compile(r"(^|_)(name\w*|county|state|city|town|place|municipality|district)$", re.I)


def _common_word(col: str, v: str, msg: str) -> bool:
    """Whether a place's name stands in the message only as the ordinary word, in small letters: "land mobile sites" is not Mobile County."""
    v = v.strip()
    return bool(PLACE_COLUMN.search(col)) and v[:1].isupper() and " " not in v and msg != msg.lower() \
        and re.search(rf"\b{re.escape(v)}\b", msg) is None and re.search(rf"\b{re.escape(v.lower())}\b", msg) is not None


def _named_values(message: str, l, region: str | None = None) -> tuple[str, list] | None:
    """(column, values) when the message names some, but not all, of the distinct values of one of the layer's text columns: whole words,
    case ignored, three characters or more (two when one is a digit: n41, I5). The column with the most named values wins."""
    import pandas as pd
    msg = str(message or "")
    if not msg.strip():
        return None
    best = None
    gdf = l.gdf
    cols = [c for c in gdf.columns if c != gdf.geometry.name and not str(c).startswith("_")][:NAMED_MAX_COLUMNS]
    texts = {}
    for c in cols:
        s = gdf[c]
        if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
            continue
        uniq = [str(v) for v in pd.unique(s.dropna())]
        if 1 < len(uniq) <= NAMED_MAX_UNIQUE:
            texts[str(c)] = uniq
    longer = {v.lower() for u in texts.values() for v in u if " " in v.strip()}
    for c, uniq in texts.items():
        named = named_in(msg, uniq)
        reg = {w.strip().lower() for w in re.split(r"[,;]", str(region or "")) if w.strip()}
        # 5.21.5: a number ("900" of a street number column) and the map's own region word ("Phoenix") are not values the message singles out
        if getattr(l, "value_field", None) == c and getattr(l.cls, "kind", None) == "categorical" and len(named) >= 0.75 * len(uniq):
            continue                                       # 5.29.0 (first pass 36-42): the classes the message speaks of are the ones the layer is coloured by
        hit = [v for v in uniq if v in named and not _common_word(c, v, msg) and not _own_kind(v, l) and not whole_state(v, l, uniq) and not compound_only(v, msg, longer) and not re.fullmatch(r"[\d.,\s-]+", v.strip())
               and v.strip().lower() not in reg and not _names_other_thing(v, msg, l)]
        if hit and len(hit) < len(uniq) and (best is None or len(hit) > len(best[1])):
            best = (str(c), hit)
    return best


GRADIENT_R2 = 0.6               # 2.3.0: a classed layer whose classes follow a straight trend across the frame this well is a gradient
GRADIENT_MIN_FEATURES = 8


def gradient(l) -> dict | None:
    """2.3.0 (the grid example, 2.2.1): does a classed numeric layer already run from one side of the frame to the other? A plane fitted to
    each feature's class against its centre; R squared at or above GRADIENT_R2 is a gradient, and the ramp itself carries a message about
    the highest or lowest values. -> {"r2", "toward"} (the compass direction the values rise toward) or None."""
    cls = getattr(l, "cls", None)
    if cls is None or getattr(cls, "kind", None) != "numeric" or l.gdf is None or len(l.gdf) < GRADIENT_MIN_FEATURES:
        return None
    asg = np.asarray(cls.assigned, dtype="float64")
    if len(asg) != len(l.gdf):
        return None
    ok = asg >= 0
    if ok.sum() < GRADIENT_MIN_FEATURES or len(set(asg[ok].tolist())) < 3:
        return None
    try:
        c = l.gdf.geometry[ok].representative_point()
        x, y = c.x.to_numpy(dtype="float64"), c.y.to_numpy(dtype="float64")
    except Exception:  # noqa: BLE001 - geometry without centres: not a gradient
        return None
    v = asg[ok]
    A = np.column_stack([np.ones_like(x), x - x.mean(), y - y.mean()])
    coef, *_ = np.linalg.lstsq(A, v, rcond=None)
    ss_res = float(((v - A @ coef) ** 2).sum())
    ss_tot = float(((v - v.mean()) ** 2).sum())
    if ss_tot <= 0:
        return None
    r2 = 1 - ss_res / ss_tot
    if r2 < GRADIENT_R2:
        return None
    ang = (np.degrees(np.arctan2(coef[1], coef[2])) + 360) % 360          # bearing of steepest rise (x east, y north)
    toward = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"][int(((ang + 22.5) % 360) // 45)]
    return {"r2": round(r2, 2), "toward": toward}


CLAUSE_SPLIT = re.compile(r"[,;:.!?]|\b(?:while|whereas|where|but|and|although|though)\b", re.I)
SOFT_WORDS = {"also", "the", "their", "there", "these", "those", "with", "which", "where", "values", "value", "areas", "area", "places",
              "most", "least", "very", "much", "more", "less", "than", "that", "this", "they", "them", "from", "into", "over", "under", "each"}


def _end_word_about(msg: str, word: str, l) -> bool:
    """5.25.12 (run 19, issue 56-10): "incomes are also lowest" was read as the drawn layer's lowest values (its value is the share with no
    broadband, high is the point). When the message names the layer's measure in one clause, an end word in another clause that does not
    name it is about something else."""
    lay = " ".join(str(x or "") for x in (getattr(l, "title", None), getattr(l, "value_field", None),
                                           ((getattr(l, "spec", None) or {}).get("legend") or {}).get("title"))).lower()
    stems = {w[:5] for w in re.findall(r"[a-z]{4,}", lay) if w not in SOFT_WORDS}

    def names_layer(cl: str) -> bool:
        return any(w[:5] in stems for w in re.findall(r"[a-z]{4,}", cl.lower()) if w not in SOFT_WORDS and w not in LOW_WORDS | HIGH_WORDS)
    clauses = [c for c in CLAUSE_SPLIT.split(msg) if c and c.strip()]
    if not stems or not any(names_layer(c) for c in clauses):
        return True
    return any(names_layer(c) for c in clauses if re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", c, re.I))


def suggest_highlight(message: str, l, region: str | None = None) -> dict | None:
    """The `highlight:` block the message asks of this layer, with the reason in words: {"highlight": {...}, "why": "..."}; None when the
    message singles nothing out in it. Order: named values, then "top N", then one end of a classed number."""
    if l.kind not in ("polygon", "line", "point") or l.role in SKIP_ROLES:
        return None
    msg = str(message or "")
    named = _named_values(msg, l, region)
    if named:
        col, vals = named
        return {"highlight": {"column": col, "in": vals}, "why": f"the message names {', '.join(vals[:4])}{' and more' if len(vals) > 4 else ''}"}
    vf = l.value_field
    cls = l.cls
    if not vf or vf not in l.gdf.columns or cls is None or getattr(cls, "kind", None) != "numeric":
        return None
    m = TOP_N.search(msg)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else NUMBER_WORDS[m.group(1).lower()]
        if 1 <= n < len(l.gdf):
            return {"highlight": {"column": vf, "top": n}, "why": f"the message speaks of the top {n}"}
    raw = {w.lower().strip("'’.,;:") for w in re.split(r"\s+", msg)}
    edges = [float(e) for e in (cls.edges or [])]
    if len(edges) < 3:
        return None
    if gradient(l):                     # 2.3.0: the ramp already says where the highest (or lowest) values are; a highlight would hide it
        return None
    low, high = raw & LOW_WORDS, raw & HIGH_WORDS
    low = {w for w in low if _end_word_about(msg, w, l)}
    high = {w for w in high if _end_word_about(msg, w, l)}
    if low and not high:
        return {"highlight": {"column": vf, "max": edges[1], "rest": "fade"}, "why": f"the message speaks of the {sorted(low)[0]} values"}
    if high and not low:
        return {"highlight": {"column": vf, "min": edges[-2], "rest": "fade"}, "why": f"the message speaks of the {sorted(high)[0]} values"}
    return None


NAMED_FEW = int(limits.get("singled_names_max"))


def singled_names(l, mask, hl: dict) -> list[dict]:
    """The features a story's step singles out, each by its name at its own place: [{text, at: [lon, lat]}]. A caption that speaks of Summers
    and Pocahontas counties showed two dark counties and named neither. None for a crowd, for lines, or for features without a name of their own."""
    import chart_symbols
    import geom as gk
    import numpy as np
    import shapely
    g = l.gdf[np.asarray(mask, dtype=bool)] if l.kind in ("polygon", "point") else l.gdf[:0]
    if not 0 < len(g) <= NAMED_FEW:
        return []
    own = lambda c: c in g.columns and g[c].map(lambda v: isinstance(v, str) and any(ch.isalpha() for ch in v)).all() and g[c].is_unique      # noqa: E731
    col = next((c for c in (hl.get("column"), chart_symbols.name_column(g)) if c and own(c)), None)
    if col is None:
        return []
    at = gk.measure(g.set_geometry(shapely.point_on_surface(g.geometry.to_numpy()), crs=g.crs), "EPSG:4326").geometry
    return [{"text": str(n), "at": [round(float(p.x), 6), round(float(p.y), 6)]} for n, p in zip(g[col], at, strict=True) if p is not None and not p.is_empty]


def highlight_mask(l, hl: dict):
    """The features a `highlight:` keeps at full strength. -> (mask, a short description).
    column with in: [values] (those values); min / max (numbers at or above / at or below, both for a range); top: N (the N largest)."""
    import gmap_common as gc
    import map_plan as mp
    col = hl.get("column")
    cols = [c for c in l.gdf.columns if c != l.gdf.geometry.name]
    keys = [k for k in ("in", "min", "max", "top") if hl.get(k) is not None]
    if col not in l.gdf.columns or not keys:
        raise mp.PlanError(f"layer '{l.id}': highlight needs column (one of {', '.join(cols)}) and in: [values], min:, max: or top:", gc.EXIT_USAGE)
    if "in" in keys:
        vals = hl["in"]
        if not isinstance(vals, list) or not vals:
            raise mp.PlanError(f"layer '{l.id}': highlight in: needs a list of values", gc.EXIT_USAGE)
        return l.gdf[col].astype(str).isin([str(v) for v in vals]).to_numpy(), f"{col} in {vals}"
    import pandas as pd
    v = pd.to_numeric(l.gdf[col], errors="coerce").to_numpy(dtype="float64")
    if not np.isfinite(v).any():
        raise mp.PlanError(f"layer '{l.id}': highlight min, max or top needs a numeric column; '{col}' holds no numbers", gc.EXIT_USAGE)
    if "top" in keys:
        n = int(hl["top"])
        if n < 1:
            raise mp.PlanError(f"layer '{l.id}': highlight top: needs a whole number of at least 1", gc.EXIT_USAGE)
        ok = np.isfinite(v)
        order = np.argsort(-np.where(ok, v, -np.inf), kind="stable")
        m = np.zeros(len(v), dtype=bool)
        m[order[:n]] = True
        return m & ok, f"the {n} largest by {col}"
    m = np.isfinite(v)
    parts = []
    if hl.get("min") is not None:
        m &= v >= float(hl["min"])
        parts.append(f"{col} >= {hl['min']:g}" if isinstance(hl["min"], (int, float)) else f"{col} >= {hl['min']}")
    if hl.get("max") is not None:
        m &= v <= float(hl["max"])
        parts.append(f"{col} <= {hl['max']:g}" if isinstance(hl["max"], (int, float)) else f"{col} <= {hl['max']}")
    return m, " and ".join(parts)
