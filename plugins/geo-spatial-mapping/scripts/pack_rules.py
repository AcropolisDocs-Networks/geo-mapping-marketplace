"""pack_rules: how the new map types draw under the existing style packs (5.23.0, map-types spec section 4, "New types under the existing packs").

    patterns       chart parts and cartogram classes are told apart by pattern as well as tint under monochrome, blueprint, ink and sketch
                   (monochrome and blueprint already pattern every class: category_patterns; ink and sketch pattern these two kinds only,
                   so a pen drawing's ordinary classes keep their plain hatch)
    glow           dropped with MAP-STYLE-006 under antique, classical, editorial, ink, monochrome and sketch: they draw on a light ground, and
                   glow.config drops a glow on any light ground
    line character arrows, flow lines and Dorling circles take the pack's line character under sketch and ink (they are drawn as M/L paths,
                   which treatments.sketch_map jitters); a small closed mark (an arrowhead, a small circle) is jittered in proportion to its
                   size, so it stays closed and keeps its shape (treatments.SMALL_MARK_MM)
    true ground    cartogram and schematic maps drop the paper packs' hill glyphs and water lining (antique, classical): treatments.merged

`part_patterns` is what a chart symbol (role charts) asks for its parts; `wants_patterns` is what symbology asks for a classed layer.
"""
from __future__ import annotations

PATTERN_PACKS = ("monochrome", "blueprint", "ink", "sketch")
NO_GLOW_PACKS = ("antique", "classical", "editorial", "ink", "monochrome", "sketch")
LINE_CHARACTER_PACKS = ("sketch", "ink")
NO_GROUND_PACKS = ("antique", "classical")


def _pack(plan) -> str:
    st = getattr(plan, "style", None)
    return getattr(st, "id", "default") if st is not None else "default"


def is_cartogram_layer(l) -> bool:
    return any(isinstance(o, dict) and str(o.get("op")).lower() == "cartogram" for o in ((getattr(l, "spec", None) or {}).get("ops") or []))


def is_chart_layer(l) -> bool:
    """A layer drawn as chart symbols (role charts, map-types spec T2), whatever builds them."""
    return getattr(l, "role", None) == "charts" or bool((getattr(l, "spec", None) or {}).get("chart"))


def pattern_pack(plan) -> bool:
    """Whether the build's pack tells parts and classes apart by pattern: a pack named in the spec's table, or any pack with category_patterns."""
    return _pack(plan) in PATTERN_PACKS or bool((getattr(plan, "treatments", None) or {}).get("category_patterns"))


def wants_patterns(plan, l) -> bool:
    """symbology: a classed layer gets patterns as well as tints (the pack's own category_patterns, or a cartogram's classes under a pattern pack)."""
    if (getattr(plan, "treatments", None) or {}).get("category_patterns"):
        return True
    return _pack(plan) in PATTERN_PACKS and (is_cartogram_layer(l) or is_chart_layer(l))


def part_patterns(plan, n: int) -> list | None:
    """The patterns of a chart's n parts under a pattern pack (one per part, in part order, the first plain), or None under any other pack."""
    if not pattern_pack(plan) or n < 2:
        return None
    import patterns as pt
    pats, _note = pt.resolve("on", n, [])
    return pats
