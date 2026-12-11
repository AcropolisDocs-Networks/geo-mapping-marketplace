"""pack_rules: how the new map types draw under the existing style packs (5.23.0, map-types spec section 4, "New types under the existing packs").

    patterns       chart parts and cartogram classes are told apart by pattern as well as tint under a pack whose treatments ask for it
                   (category_patterns: every class, monochrome and blueprint; line_character.hatch_fills: these two kinds only, ink and
                   sketch, so a pen drawing's ordinary classes keep their plain hatch)
    glow           dropped with MAP-STYLE-006 under antique, classical, editorial, ink, monochrome and sketch: they draw on a light ground, and
                   glow.config drops a glow on any light ground
    line character arrows, flow lines and Dorling circles take the pack's line character under sketch and ink (they are drawn as M/L paths,
                   which treatments.sketch_map jitters); a small closed mark (an arrowhead, a small circle) is jittered in proportion to its
                   size, so it stays closed and keeps its shape (treatments.SMALL_MARK_MM)
    true ground    cartogram and schematic maps drop the paper packs' hill glyphs and water lining (antique, classical): treatments.merged

`part_patterns` is what a chart symbol (role charts) asks for its parts; `wants_patterns` is what symbology asks for a classed layer.
"""
from __future__ import annotations

# 5.24.0 (spec one-contract W9; audit PS-26): the behaviour was keyed to these names, so a pack of the person's own (styles/<id>/ in the
# working folder) could not take it. It is keyed to the pack's own treatments now: `category_patterns` patterns every class, and a pen line
# that hatches its fills (`line_character.hatch_fills`, ink and sketch) patterns a cartogram's classes and a chart's parts. The names stay
# as the fallback for a plan that carries no treatments. Glow, line character and the true ground were already read from the treatments
# (glow.config, treatments.sketch_map, treatments.merged); their names below say which shipped packs have them.
PATTERN_PACKS = ("monochrome", "blueprint", "ink", "sketch")
NO_GLOW_PACKS = ("antique", "classical", "editorial", "ink", "monochrome", "sketch")
LINE_CHARACTER_PACKS = ("sketch", "ink")
NO_GROUND_PACKS = ("antique", "classical")


def _pack(plan) -> str:
    st = getattr(plan, "style", None)
    return getattr(st, "id", "default") if st is not None else "default"


def _treatments(plan) -> dict | None:
    """The build's treatments (the pack's, merged with the MapSpec's), else the pack's own, else None when neither is known."""
    t = getattr(plan, "treatments", None)
    if t is None:
        t = getattr(getattr(plan, "style", None), "treatments", None)
    return t if isinstance(t, dict) else None


def patterns_every_class(plan) -> bool:
    """The pack patterns every class of a classed layer (its treatments.category_patterns), read as before 5.24.0: a true value. Note:
    treatments.merged turns `category_patterns: true` into {} for a build, so a build's plan reads false here (reported to the lead, not
    changed: it would change the monochrome and blueprint maps)."""
    t = _treatments(plan)
    return bool(t.get("category_patterns")) if t is not None else _pack(plan) in ("monochrome", "blueprint")


def hatching_pack(plan) -> bool:
    """The pack draws with a pen that hatches its fills (treatments.line_character.hatch_fills), or patterns every class."""
    t = _treatments(plan)
    if t is None:
        return _pack(plan) in PATTERN_PACKS
    lc = t.get("line_character")
    return patterns_every_class(plan) or (isinstance(lc, dict) and bool(lc.get("hatch_fills")))


def is_cartogram_layer(l) -> bool:
    return any(isinstance(o, dict) and str(o.get("op")).lower() == "cartogram" for o in ((getattr(l, "spec", None) or {}).get("ops") or []))


def is_chart_layer(l) -> bool:
    """A layer drawn as chart symbols (role charts, map-types spec T2), whatever builds them."""
    return getattr(l, "role", None) == "charts" or bool((getattr(l, "spec", None) or {}).get("chart"))


def pattern_pack(plan) -> bool:
    """Whether the build's pack tells parts and classes apart by pattern: its category_patterns, or a pen line that hatches its fills."""
    return hatching_pack(plan)


def wants_patterns(plan, l) -> bool:
    """symbology: a classed layer gets patterns as well as tints (the pack's own category_patterns, or a cartogram's classes and a chart's
    parts under a pack whose pen hatches its fills)."""
    if patterns_every_class(plan):
        return True
    return hatching_pack(plan) and (is_cartogram_layer(l) or is_chart_layer(l))


def part_patterns(plan, n: int) -> list | None:
    """The patterns of a chart's n parts under a pattern pack (one per part, in part order, the first plain), or None under any other pack."""
    if not pattern_pack(plan) or n < 2:
        return None
    import patterns as pt
    pats, _note = pt.resolve("on", n, [])
    return pats
