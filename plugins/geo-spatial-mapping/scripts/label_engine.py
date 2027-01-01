#!/usr/bin/env python3
"""label-engine: collision-free label placement with halos (spec 7.3, 12.3b MAP-CART-007).

Works in sheet millimetres. A label is a rectangle sized with real Inter metrics; it is placed only if it stays inside the map
frame and overlaps neither an obstacle (a legend, a symbol, another label) nor a label already placed. Higher-priority labels are
placed first, so when space runs out it is the least important ones that are dropped, and every drop is counted and reasoned.
"""
from __future__ import annotations

import contextlib
import math
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits  # noqa: E402
import textmeasure as tm  # noqa: E402

PAD_MM = 0.35
POINT_OFFSET_MM = 1.4
MISREAD_MARGIN_MM = 0.3      # 5.24.3: a point label may not sit this much nearer another dot than its own


@dataclass
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    def grown(self, d: float) -> "Rect":
        return Rect(self.x0 - d, self.y0 - d, self.x1 + d, self.y1 + d)

    def hits(self, o: "Rect") -> bool:
        return self.x0 < o.x1 and o.x0 < self.x1 and self.y0 < o.y1 and o.y0 < self.y1

    def inside(self, o: "Rect") -> bool:
        return self.x0 >= o.x0 and self.y0 >= o.y0 and self.x1 <= o.x1 and self.y1 <= o.y1

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass
class Candidate:
    text: str
    kind: str                       # "area" | "point"
    x: float                        # anchor in mm (area: label center; point: the symbol center)
    y: float
    priority: float = 0.0
    avail_w: float | None = None    # area: width of the feature on the sheet, to skip labels far wider than their shape
    radius: float = 0.0             # point: symbol radius in mm
    fill: str | None = None         # the color under the label, so its text color can be chosen for contrast
    weight: int | None = None       # this label's own weight (a capital is bold where the layer's labels are regular)
    tracking: float = 0.0           # extra letter-spacing in mm (admin names are set loose), counted in the width
    style: dict | None = None       # free-form styling the renderer reads back (tier, slant, colour); carried to Placed untouched
    keep_off: object = None         # 5.25.11: a test of a label box (mm) this label may not sit on (a neighbour's name off the map's own country)
    shape: object = None            # 5.29.0: the area on the sheet, so its name may stand anywhere on it (display.label_place)
    on_shape: bool = False          # ...and nowhere else: a country's name off its own land reads as its neighbour's
    far: bool = False               # 5.29.0: a place the map may not leave unnamed looks a step farther out from its dot


@dataclass
class Placed:
    text: str
    x: float                        # text anchor (start for point labels, middle for area labels)
    y: float                        # baseline
    anchor: str
    rect: Rect
    fill: str | None = None
    style: dict | None = None
    weight: int | None = None

    @property
    def name(self) -> str:
        """The name on one line, however it was set."""
        return self.text.replace("\n", " ")


@dataclass
class Result:
    placed: list[Placed] = field(default_factory=list)
    dropped_collision: int = 0
    dropped_size: int = 0
    dropped_outside: int = 0
    dropped_lines: list = field(default_factory=list)      # 1.2.0: names left out only because every free position crossed a line
    dropped_misread: list = field(default_factory=list)    # 5.24.3: tries skipped because the label would sit nearer another dot
    led: list = field(default_factory=list)                # the candidates set with a leader before the rest (display.first_names)
    led_boxes: list = field(default_factory=list)          # ...and the boxes of their names
    dropped_texts: list = field(default_factory=list)      # 4.1.0: what was left out, so a small layer's drop is said by name

    @property
    def total(self) -> int:
        return len(self.placed) + self.dropped_collision + self.dropped_size + self.dropped_outside

    def as_dict(self) -> dict:
        return {"placed": len(self.placed), "dropped_collision": self.dropped_collision, "dropped_size": self.dropped_size,
                "dropped_outside": self.dropped_outside, "dropped_texts": list(self.dropped_texts[:20])}


def _text_rect(text: str, size_pt: float, weight: int, cx: float, cy: float, anchor: str, tracking: float = 0.0) -> tuple[Rect, float, float]:
    """Rect for text with its anchor at (cx, cy) as the middle (area) or start (point) of the baseline box."""
    w = tm.width_mm(text, size_pt, weight) + tracking * max(len(text) - 1, 0)
    h = size_pt * tm.PT_MM * 1.0                       # cap-ish height box, tight enough for map labels
    asc = h * 0.78
    if anchor == "middle":
        x0 = cx - w / 2
    elif anchor == "end":
        x0 = cx - w
    else:
        x0 = cx
    return Rect(x0, cy - asc, x0 + w, cy - asc + h * 1.12), x0, cy


MAX_CANDIDATES = 2000
INDEX_CELL_MM = 4.0


class RectIndex:
    """Rectangles filed in a uniform grid of INDEX_CELL_MM cells, so a hit test looks only at the rectangles that share a cell with it (M16).
    The answer is the same as testing every rectangle: two rectangles that overlap share at least one cell. A rectangle with a coordinate
    that is not finite is tested every time."""

    def __init__(self, rects=(), cell: float = INDEX_CELL_MM):
        self.cell = float(cell)
        self.cells: dict = {}
        self.rects: list[Rect] = []
        self.always: list[int] = []
        for r in rects:
            self.add(r)

    @staticmethod
    def _regular(r: Rect) -> bool:
        return all(math.isfinite(v) for v in (r.x0, r.y0, r.x1, r.y1)) and r.x0 <= r.x1 and r.y0 <= r.y1 and (r.x1 - r.x0) < 1e5 and (r.y1 - r.y0) < 1e5

    def _span(self, r: Rect):
        c = self.cell
        return range(math.floor(r.x0 / c), math.floor(r.x1 / c) + 1), range(math.floor(r.y0 / c), math.floor(r.y1 / c) + 1)

    def add(self, r: Rect) -> None:
        i = len(self.rects)
        self.rects.append(r)
        if not self._regular(r):
            self.always.append(i)
            return
        xs, ys = self._span(r)
        for gx in xs:
            for gy in ys:
                self.cells.setdefault((gx, gy), []).append(i)

    def hits(self, r: Rect) -> bool:
        for i in self.always:
            if r.hits(self.rects[i]):
                return True
        if not self._regular(r):
            return any(r.hits(o) for o in self.rects)
        xs, ys = self._span(r)
        seen: set = set()
        for gx in xs:
            for gy in ys:
                for i in self.cells.get((gx, gy), ()):
                    if i not in seen:
                        seen.add(i)
                        if r.hits(self.rects[i]):
                            return True
        return False

    def __iter__(self):
        return iter(self.rects)

    def __len__(self) -> int:
        return len(self.rects)


def rect_gap(r: Rect, x: float, y: float) -> float:
    """How far a point lies from a rectangle (0 inside it)."""
    dx = max(r.x0 - x, 0.0, x - r.x1)
    dy = max(r.y0 - y, 0.0, y - r.y1)
    return (dx * dx + dy * dy) ** 0.5


def reads_as_other(r: Rect, own: tuple, dots: list, margin: float = MISREAD_MARGIN_MM) -> bool:
    """5.24.3 (i036.45): a point label whose box sits nearer another dot than its own reads as that dot's name, so the try is skipped."""
    mine = rect_gap(r, *own)
    return any(rect_gap(r, x, y) + margin < mine for x, y in dots if (x, y) != tuple(own))


class Steady:
    """The places names took on the first page of a series with one frame, so the pages after it set them there again where there is room:
    each page chose by its own data, and in a time-lapse Jayapura's name jumped from one side of its dot to the other between two years."""

    def __init__(self):
        self.kept: dict = {}          # name -> (from its place across, down, anchor, text as set) of the pages before
        self.now: dict = {}

    def page(self) -> None:
        """A page is finished: what it was first to name is kept."""
        for k, v in self.now.items():
            self.kept.setdefault(k, v)
        self.now = {}


_STEADY: list[Steady] = []


@contextlib.contextmanager
def steady():
    """Names keep their places from page to page inside this block (atlas.build_all, for pages on one frame)."""
    s = Steady()
    _STEADY.append(s)
    try:
        yield s
    finally:
        _STEADY.remove(s)


def _area_offers(c: Candidate, size_pt: float, wt: int, frame: Rect) -> list[tuple]:
    """5.29.0: [(text, x, baseline, box)] for the name of an area that knows its shape: whole on it in one line, whole on it in two, then the
    places where most of it is."""
    from display import label_place as lp
    h = size_pt * tm.PT_MM
    step = 1.12
    words_ = tm.words(c.text)
    rows = [c.text]
    if len(words_) > 1:
        cuts = [(" ".join(words_[:k]), " ".join(words_[k:])) for k in range(1, len(words_))]
        rows.append("\n".join(min(cuts, key=lambda q: max(len(q[0]), len(q[1])))))
    offers = []
    for order, txt in enumerate(rows):
        lines = txt.split("\n")
        w = max(tm.width_mm(q, size_pt, wt) + c.tracking * max(len(q) - 1, 0) for q in lines)
        hh = h * (1.12 + step * (len(lines) - 1))
        for x, y, share in lp.in_area(c.shape, w, hh, frame=frame):
            offers.append((0 if share >= lp.WHOLE else 1, order if share >= lp.WHOLE else 1 - share, txt, x, y - hh / 2 + h * 0.78, Rect(x - w / 2, y - hh / 2, x + w / 2, y + hh / 2)))
    offers.sort(key=lambda o: (o[0], o[1]))
    return [(*o[2:], o[0] == 0) for o in offers]


def place(cands: list[Candidate], frame: Rect, obstacles: list[Rect], size_pt: float, weight: int = 400, min_pt: float = 6.0,
          max_candidates: int = MAX_CANDIDATES, avoid=None, cost=None) -> Result:
    """Place labels in priority order. Area labels sit centered on the anchor (nudged up to 2 label-heights to fit); point labels try
    right, left, above and below the symbol, then the diagonals. At most `max_candidates` are tried, and every test is against a spatial
    index of what is already taken, so a large layer costs its candidates, not their square (M16). 5.29.0: `cost(box)` is how much of the
    data a name there would lie on: of the free places the one with the least is taken, the first of equals."""
    res = Result()
    if size_pt < min_pt:
        res.dropped_size = len(cands)
        return res
    taken = RectIndex(o.grown(PAD_MM) for o in obstacles)
    dots = [(c.x, c.y) for c in cands if c.kind != "area"]
    for c in sorted(cands, key=lambda c: -c.priority)[:max_candidates]:
        wt = c.weight if c.weight is not None else weight
        w = tm.width_mm(c.text, size_pt, wt) + c.tracking * max(len(c.text) - 1, 0)
        offers = _area_offers(c, size_pt, wt, frame) if c.shape is not None and c.kind == "area" else []
        if c.on_shape and not offers:
            res.dropped_size += 1
            res.dropped_texts.append(c.text)
            continue
        if not offers and c.kind == "area" and c.avail_w is not None and w > c.avail_w * 1.6 and c.avail_w < 20:
            res.dropped_size += 1
            res.dropped_texts.append(c.text)
            continue
        tries: list[tuple[float, float, str]] = []
        more_from = 0                                       # where the places looked at only for less data under the name begin
        if c.kind == "area":
            hh = size_pt * tm.PT_MM
            tries = [] if c.on_shape else [(c.x, c.y + hh * 0.35, "middle")] + [(c.x, c.y + hh * (0.35 + d), "middle") for d in (-0.9, 0.9, -1.8, 1.8)]
        else:
            from display import label_place as lp
            tries = lp.by_point(c.x, c.y, c.radius + POINT_OFFSET_MM, size_pt * tm.PT_MM, far=c.far)
            if getattr(cost, "told", False) and not c.far:             # looked at last: a free place at the usual eight that hides nothing comes first
                more_from, tries = len(tries), tries + lp.clear_of(c.x, c.y, c.radius + POINT_OFFSET_MM, size_pt * tm.PT_MM)
        outside_only = True
        done = False
        line_blocked = False
        best = None
        boxed = [(txt, x, y, "middle", r) for txt, x, y, r, _on in offers]
        n_on = sum(o[-1] for o in offers)                   # the places whole on the area come first: none that crosses its edge is better for lying on less data
        ring = len(tries) // 2 if c.kind != "area" and c.far else 0
        kept = _STEADY[-1].kept.get(c.text) if _STEADY else None
        first = [(kept[3], c.x + kept[0], c.y + kept[1], kept[2], None)] if kept else []
        for k, (txt, tx, ty, anchor, r) in enumerate(first + boxed + [(c.text, tx_, ty_, an_, None) for tx_, ty_, an_ in tries], -len(first)):
            if k == 0 and best is not None:                 # the place it has on the pages before is free here too
                break
            if ring and k == ring and best is not None:     # a free place at the dot is better than an emptier one farther off
                break
            if n_on and k == n_on and best is not None:
                break
            if more_from and k >= more_from and best is None:
                break
            if r is None:
                r, _x0, _base = _text_rect(txt, size_pt, wt, tx, ty, anchor, c.tracking)
            if not r.inside(frame):
                continue
            outside_only = False
            if taken.hits(r):
                continue
            if c.kind != "area" and reads_as_other(r, (c.x, c.y), dots):
                res.dropped_misread.append(c.text)
                continue
            if c.keep_off is not None and c.keep_off(r):
                continue
            if avoid is not None and avoid(r):          # 1.0.0: a shape the label may not sit on (a data line, for place names)
                line_blocked = True
                continue
            worth = float(cost(r)) if cost is not None else 0.0
            if best is None or worth < best[0] - 1e-9:
                best = (worth, txt, tx, ty, anchor, r)
            if worth <= 0:
                break
        if best is not None:
            _w, txt, tx, ty, anchor, r = best
            res.placed.append(Placed(txt, tx, ty, anchor, r, c.fill, c.style, wt))
            if _STEADY and "\n" not in txt:
                _STEADY[-1].now[c.text] = (tx - c.x, ty - c.y, anchor, txt)
            taken.add(r.grown(PAD_MM))
            done = True
        if not done:
            if outside_only:
                res.dropped_outside += 1
            else:
                res.dropped_collision += 1
                res.dropped_texts.append(c.text)
                if line_blocked:
                    res.dropped_lines.append(c.text)
    return res


BESIDE_MM = limits.get("beside_land_reach")   # a land's name that finds no room on its middle stands this far beside it


def beside_middle(lands: list, res, map_rect, taken: list, size: float, floor: float, cost) -> None:
    """The names of `lands` that found no room on their own middle, set beside it: added to `res`, the placement of the lands."""
    lost = [replace(c, kind="point", radius=BESIDE_MM, far=True) for c in lands if c.text not in {p.text for p in res.placed}]
    if lost:
        more = place(lost, map_rect, taken + [p.rect.grown(PAD_MM) for p in res.placed], size, 400, floor, cost=cost)
        res.placed = list(res.placed) + list(more.placed)
        res.dropped_texts = [x for x in res.dropped_texts if x not in {p.text for p in more.placed}]
