"""display.stacks: the column of names beside a crowd of points, and the names its leaders run through.

    column(stack, left, cands, res, taken, names)   (svg, rects, candidates set, the placed names that joined the column)

A name placed beside its own dot before the column was set could lie in the way of a leader from behind it: "Symphony" was led through "Westlake" and
"Beacon Hill" through "SODO", so two names struck out two others. Such a name joins the column, where no leader crosses another.

    in_row(...)   dots that stand closer together than a name is tall, where a name could be read as its neighbour's, named as one column with leaders

Of five stations downtown, "Westlake" stood as near to Symphony's dot as to its own, and "Pioneer Square" beside a dot with no name.
"""
from __future__ import annotations

import math

import limits
import map_extras as mex
import label_engine as le
from label_engine import PAD_MM

ROUNDS = int(limits.get("name_column_rounds_max"))


def _struck(done: list, rects: list, placed: list) -> list:
    """The placed names a leader of the column runs through."""
    dots = mex.leader_boxes(done, rects)
    return [p for p in placed if any(p.rect.hits(d) for d in dots)]


def column(stack, left: list, cands: list, res, taken: list, names: list) -> tuple[str, list, list, list]:
    """`stack(left, taken, names)` sets a column (map_extras.stack_labels); it is set again with the names it struck out, as long as that strikes fewer
    and leaves nobody out who was named before."""
    own = {(c.style or {}).get("_cid"): c for c in cands}
    svg, rects, done = stack(left, taken, names)
    joined: list = []
    for _ in range(ROUNDS):
        rest = [p for p in res.placed if p not in joined]
        struck = [p for p in _struck(done, rects, rest) if (p.style or {}).get("_cid") in own]
        if not done or not struck:
            break
        now = [*joined, *struck]
        gone = {id(p.rect) for p in now}
        more = [own[p.style["_cid"]] for p in now]
        free = [r for r in taken if not any(r == p.rect.grown(PAD_MM) for p in now)]
        s2, r2, d2 = stack([*left, *more], free, [r for r in names if id(r) not in gone])
        held = {id(c) for c in d2}
        if not all(id(c) in held for c in [*done, *more]):
            break
        if len(_struck(d2, r2, [p for p in res.placed if p not in now])) >= len(struck) + len(joined):
            break
        svg, rects, done, joined = s2, r2, d2, now
    return svg, rects, done, joined


def crowds(cands: list, res, tall: float) -> list[list]:
    """The chains of dots less than `tall` apart that hold a name left out, or set as near to another dot as to its own."""
    dots = [(c.x, c.y) for c in cands]
    at = {(p.style or {}).get("_cid"): p.rect for p in res.placed}
    own = {id(c): at.get((c.style or {}).get("_cid")) for c in cands}
    return [g for g in mex._clusters([c for c in cands if c.kind == "point"], tall) if len(g) >= mex.STACK_MIN and
            any(own[id(c)] is None or le.reads_as_other(own[id(c)], (c.x, c.y), dots, -le.MISREAD_MARGIN_MM) for c in g)]


def in_row(plan, cands: list, res, frame, area, taken: list, size: float, floor: float, cost, out: list, kept: list):
    """Each crowd set as a column first and the other names placed round it, where that names no fewer; -> the placement, as first_names.settle's."""
    some = [c for g in crowds(cands, res, size * le.tm.PT_MM) for c in g]
    if not some:
        return res
    named = {(p.style or {}).get("_cid") for p in res.placed}
    best = res
    for _ in range(ROUNDS):
        svg, rects, done = mex.stack_labels(plan, some, frame, taken, size, names=[])
        ids, boxes = {id(c) for c in done}, [r.grown(PAD_MM) for r in rects]
        more = le.place([c for c in cands if id(c) not in ids], area, [*taken, *boxes, *mex.leader_boxes(done, rects)], size, 400, floor, cost=cost)
        now = {(p.style or {}).get("_cid") for p in more.placed}
        if done and len(now) + len(done) >= len(best.placed) + len(getattr(best, "led", None) or []):
            more.led, more.led_boxes, best, drawn = [*done], boxes, more, svg
        lost = [c for c in cands if id(c) not in ids and (k := (c.style or {}).get("_cid")) not in now and c not in some
                and (k in named or min(math.hypot(c.x - q.x, c.y - q.y) for q in some) <= size * le.tm.PT_MM * mex.STACK_ROW)]
        if not lost:
            break
        some = [*some, *lost]                            # a name the column took the room of joins it: Stadium, next below the four
    if best is not res:
        out.append(drawn)
        kept.extend(best.led_boxes)
    return best
