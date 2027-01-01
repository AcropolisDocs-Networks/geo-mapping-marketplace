#!/usr/bin/env python3
"""classify-and-color: classification, number formatting, normalization checks and palette picking (spec 7.3, 12.3b, 12.4).

    classify.py breaks  FILE --field F [--method quantile] [--classes 5] [--manual 1,2,3] [--layer L] [--normalize area_km2] [--midpoint auto|0]
    classify.py palette --spec map.yaml --kind sequential|diverging|categorical --classes 5 [--reverse]
    classify.py check   FILE --field F        (is the field safe to shade as a choropleth?)

--normalize area_km2 (area_mi2, area_m2, area_ha, area_acre) divides the field by each feature's geodesic area, the alternative to a
denominator column; --midpoint auto picks a diverging palette around 0 when the values straddle zero, else around the median.

Classification is pure (numpy only). Breaks are snapped to the decimals the labels show, so a legend label states exactly which
values fall in a class. Class colors are picked from the brand's declared ramps, never interpolated: the palette guard
(MAP-BRAND-001) allowlists declared colors only, so a computed color would fail it.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import colorlib as cl  # noqa: E402
import limits  # noqa: E402
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402

METHODS = ("quantile", "equal_interval", "pretty", "geometric", "jenks", "std_dev", "log", "head_tail", "manual", "categorical", "discrete")
DISCRETE_MAX = 12          # 2.4.0 (V-01): one class per distinct value, up to this many
DISCRETE_AUTO = 7          # a numeric field of at most this many distinct whole numbers classes as discrete when no method is given
ALIASES = {"equal": "equal_interval", "natural_breaks": "jenks", "natural": "jenks", "stddev": "std_dev", "sd": "std_dev",
           "quantiles": "quantile", "fisher_jenks": "jenks", "unique": "categorical", "categories": "categorical",
           "equal_count": "quantile", "equal_counts": "quantile", "equal_frequency": "quantile", "count": "quantile",
           "nice": "pretty", "rounded": "pretty", "round": "pretty", "even": "pretty", "even_interval": "pretty",
           "geometric_interval": "geometric", "geo": "geometric",
           "log10": "log", "logarithmic": "log", "log_scale": "log", "headtail": "head_tail", "head-tail": "head_tail", "head_tail_breaks": "head_tail",
           "ht": "head_tail"}
# rounding of interior breaks for the data-driven methods: "nice" snaps each break to a round number (1, 2, 2.5, 5 x 10^n) when that
# moves it by no more than a sixth of the class beside it; "none" keeps the exact value; a number snaps to a multiple of that number.
ROUNDING_MODES = ("nice", "none")
DEFAULT_ROUNDING = "nice"
NICE_MULTIPLES = (1.0, 2.0, 2.5, 5.0, 10.0)
MIN_CLASSES, MAX_CLASSES = 3, 7
MAX_CATEGORIES = 8
JENKS_MAX_POINTS = 1500
HEAD_TAIL_SHARE = 0.4          # head/tail breaks stop when the head (values above the mean) is this share of what is left or more (Jiang 2013)
LOG_LADDER = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 7.5)   # round numbers per decade a log break may snap to
LOG_SNAP_DECADES = 0.07        # ...when that moves it by no more than this many decades (about 17 percent)


class ClassifyError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------------------- number formatting
@dataclass
class NumberFormat:
    decimals: int | None = None          # None = chosen from the breaks
    prefix: str = ""                      # "$"
    suffix: str = ""                      # "%" or " sites"
    thousands: bool = True
    compact: bool = False                 # 1.2M, 340k

    def fmt(self, v: float, decimals: int | None = None) -> str:
        d = self.decimals if decimals is None else decimals
        d = 0 if d is None else d
        if self.compact and abs(v) >= 1000:
            for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
                if abs(v) >= div:
                    return f"{self.prefix}{_trim(v / div, max(d, 0) if d else 1)}{unit}{self.suffix}"
        s = f"{v:,.{d}f}" if self.thousands else f"{v:.{d}f}"
        if s.startswith("-") and float(s.replace(",", "")) == 0:
            s = s[1:]                     # never "-0.0"
        sign = "-" if s.startswith("-") else ""
        return f"{sign}{self.prefix}{s.lstrip('-')}{self.suffix}"


def _trim(x: float, d: int) -> str:
    s = f"{x:.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def number_format(spec: dict | None) -> NumberFormat:
    spec = spec or {}
    return NumberFormat(decimals=spec.get("decimals"), prefix=spec.get("prefix", ""), suffix=spec.get("suffix", ""),
                        thousands=spec.get("thousands", True), compact=spec.get("compact", False))


YEAR_FIELD = re.compile(r"(?:^|[^a-z])(?:fire|tax|model|fiscal|census|build|data|start|end|first|last|open(?:ing|ed)?)?_?(?:years?|yrs?|yyyy|built|seasons?)(?:$|[^a-z])", re.I)
YEARS = limits.get("year_first_min"), limits.get("year_last_max")      # whole numbers of four figures a column called a year holds


def holds_years(field: str | None, values) -> bool:
    """Whether a column is calendar years: called so, and every value a whole number of a year's size ("years of school" holds 12)."""
    x = np.asarray(values, dtype="float64")
    x = x[np.isfinite(x)]
    return bool(x.size and YEAR_FIELD.search(re.sub(r"(?<=[a-z])(?=[A-Z])", "_", str(field or ""))) and np.all(x == np.round(x))
                and x.min() >= YEARS[0] and x.max() <= YEARS[1])


def year_classes(spec: dict | None, field: str | None, values, breaks=None) -> tuple[dict | None, list | None]:
    """(the number format, the breaks) of a field of years: written without a thousands comma (2008, never 2,008), and a break past the last year of the
    data ends no class (2018 to 2026 for fires up to 2025)."""
    if not holds_years(field, values):
        return spec, breaks
    top = float(np.nanmax(np.asarray(values, dtype="float64")))
    kept = [b for b in breaks or [] if float(b) <= top]
    return {"thousands": False, **(spec or {})}, kept or breaks


def _decimals_exact(edges: list[float], cap: int = 4) -> int:
    """The fewest decimals that show every edge exactly (round-number breaks: 0.5, 1, 1.5 need one; 25, 50 need none)."""
    for d in range(0, cap + 1):
        if all(abs(round(e, d) - e) < 1e-9 for e in edges):
            return d
    return cap


def _figures(v: float, d: int) -> int:
    """How many figures a number is written with at `d` decimals, trailing zeros not counted (250,000: 2; 494,474: 6; 60.6: 3)."""
    return len(f"{abs(float(v)):.{max(int(d), 0)}f}".replace(".", "").strip("0")) or 1


def ragged_end(end: float, breaks, d: int = 0) -> bool:
    """Whether the data's own extreme reads as a stray figure beside the breaks (1,092 beside 5,000; 10,619 beside 8,000): the end class is
    then named by its break alone, since the extreme changes with the box, the date and the grid while the class does not."""
    inner = [float(b) for b in breaks]
    return bool(inner) and _figures(end, d) >= max(_figures(b, d) for b in inner) + int(limits.get("end_figures_more_min"))


def _decimals_needed(edges: list[float], cap: int = 4) -> int:
    """The fewest decimals at which the interior edges stay distinct and ordered."""
    for d in range(0, cap + 1):
        r = [round(e, d) for e in edges]
        if all(r[i] < r[i + 1] for i in range(len(r) - 1)):
            return d
    return cap


# ---------------------------------------------------------------------------------------------------------------- results
@dataclass
class Classification:
    method: str
    kind: str                            # "numeric" | "categorical"
    edges: list[float] = field(default_factory=list)       # k+1 numeric edges (class i is [e_i, e_i+1); the last is closed)
    categories: list[str] = field(default_factory=list)    # categorical: class i is categories[i]; the last may be "Other"
    labels: list[str] = field(default_factory=list)
    counts: list[int] = field(default_factory=list)
    assigned: np.ndarray | None = None                     # per input value: class index, or -1 for no data
    decimals: int = 0
    integer_data: bool = False
    stepped: bool = False         # every value is written at the breaks' own decimals, so a class ends one step below the next
    nodata: int = 0
    notes: list[str] = field(default_factory=list)
    fixed: bool = False                                    # edges were given (shared across an atlas), not derived from these values

    @property
    def k(self) -> int:
        return len(self.labels)

    @property
    def ranges(self) -> list[list[float]]:
        """5.20.0 (audit): each class as [low, high]. A class holding only the highest value is [max, max]; edges carry that as a repeated
        last edge, which read as a duplicate break to anyone reading the numbers."""
        e = self.edges or []
        if self.kind != "numeric" or len(e) < 2:
            return []
        return [[float(e[i]), float(e[i + 1])] for i in range(len(e) - 1)]

    def as_dict(self) -> dict:
        d = {"method": self.method, "kind": self.kind, "classes": self.k, "edges": self.edges, "categories": self.categories,
             "labels": self.labels, "counts": self.counts, "nodata": self.nodata, "decimals": self.decimals, "notes": self.notes}
        if self.kind == "numeric" and self.edges:
            d["ranges"] = self.ranges
            d["top_value_alone"] = len(self.edges) >= 3 and self.edges[-1] == self.edges[-2]
        return d


# ---------------------------------------------------------------------------------------------------------------- algorithms
def _quantile_edges(x: np.ndarray, k: int) -> list[float]:
    return [float(v) for v in np.quantile(x, np.linspace(0, 1, k + 1))]


def _equal_edges(x: np.ndarray, k: int) -> list[float]:
    return [float(v) for v in np.linspace(x.min(), x.max(), k + 1)]


def _std_edges(x: np.ndarray, k: int) -> list[float]:
    mu, sd = float(x.mean()), float(x.std())
    if sd == 0:
        return [float(x.min()), float(x.max())]
    if k % 2:                                              # odd: the middle class is mean +- 0.5 sd
        half = (k - 1) // 2
        inner = [(-half + 0.5) + i for i in range(k - 1)]
    else:                                                  # even: a break at the mean
        half = k // 2
        inner = [float(i) for i in range(-half + 1, half)]
    edges = [mu + s * sd for s in inner]
    return [float(x.min())] + [e for e in edges if x.min() < e < x.max()] + [float(x.max())]


def _jenks_edges(x: np.ndarray, k: int) -> list[float]:
    """Fisher-Jenks optimal breaks, on a weighted, capped sample so it stays fast and deterministic."""
    vals, counts = np.unique(x, return_counts=True)
    if len(vals) > JENKS_MAX_POINTS:                       # pre-bin the distinct values by quantile, keep weights
        idx = np.unique(np.linspace(0, len(vals) - 1, JENKS_MAX_POINTS).astype(int))
        bins = np.searchsorted(idx, np.arange(len(vals)), side="right") - 1
        w = np.bincount(bins, weights=counts)
        v = np.bincount(bins, weights=vals * counts) / w
        vals, counts = v, w
    n = len(vals)
    if n <= k:
        return [float(vals[0])] + [float(v) for v in vals[1:]]
    w = counts.astype(float)
    cw = np.concatenate([[0.0], np.cumsum(w)])
    cs = np.concatenate([[0.0], np.cumsum(w * vals)])
    cs2 = np.concatenate([[0.0], np.cumsum(w * vals * vals)])

    def ssd(i: np.ndarray | int, j: int):                  # sum of squared deviations of vals[i:j]
        sw = cw[j] - cw[i]
        s = cs[j] - cs[i]
        return (cs2[j] - cs2[i]) - s * s / sw

    inf = float("inf")
    dp = np.full((k + 1, n + 1), inf)
    back = np.zeros((k + 1, n + 1), dtype=int)
    for j in range(1, n + 1):
        dp[1, j] = ssd(0, j)
    for c in range(2, k + 1):
        for j in range(c, n + 1):
            i = np.arange(c - 1, j)
            cost = dp[c - 1, i] + ssd(i, j)
            m = int(np.argmin(cost))
            dp[c, j] = cost[m]
            back[c, j] = int(i[m])
    cuts, j = [], n
    for c in range(k, 1, -1):
        j = back[c, j]
        cuts.append(j)
    cuts = sorted(cuts)
    edges = [float(vals[0])] + [float(vals[c]) for c in cuts] + [float(x.max())]
    return edges


def nice_number(x: float, mode: str = "round") -> float:
    """A round number (1, 2, 5 or 10 times a power of ten) near x. mode: round | floor | ceil."""
    if x <= 0 or not math.isfinite(x):
        return x
    e = math.floor(math.log10(x))
    f = x / 10 ** e
    steps = (1.0, 2.0, 5.0, 10.0)
    if mode == "floor":
        n = max(c for c in steps if c <= f + 1e-12)
    elif mode == "ceil":
        n = min(c for c in steps if c >= f - 1e-12)
    else:
        n = 1.0 if f < 1.5 else 2.0 if f < 3.0 else 5.0 if f < 7.0 else 10.0
    return n * 10 ** e


def _pretty_edges(x: np.ndarray, k: int) -> list[float]:
    """Equal-width classes on round numbers (an axis that 'could be the size'): the step is 1, 2, 2.5 or 5 x 10^n, the first and last edge are
    the round numbers at or beyond the data's minimum and maximum, and the step is the one whose class count lands nearest k (3-7 classes)."""
    lo, hi = float(x.min()), float(x.max())
    base = (hi - lo) / k
    best = None
    for e in range(math.floor(math.log10(base)) - 1, math.floor(math.log10(base)) + 2):
        for m in (1.0, 2.0, 2.5, 5.0):
            step = m * 10 ** e
            a0, b0 = math.floor(lo / step + 1e-9) * step, math.ceil(hi / step - 1e-9) * step
            n = int(round((b0 - a0) / step))
            if not (MIN_CLASSES <= n <= MAX_CLASSES):
                continue
            key = (abs(n - k), -step)                       # nearest class count; the larger step when tied
            if best is None or key < best[0]:
                best = (key, a0, step, n)
    if best is None:                                        # a tiny range (all but one value alike): fall back to one nice step
        step = nice_number(base, "round")
        a0 = math.floor(lo / step + 1e-9) * step
        n = max(int(round((math.ceil(hi / step - 1e-9) * step - a0) / step)), 1)
        return [round(a0 + i * step, 10) for i in range(n + 1)]
    _, a0, step, n = best
    return [round(a0 + i * step, 10) for i in range(n + 1)]


def _geometric_edges(x: np.ndarray, k: int) -> list[float]:
    """Each class is a constant multiple wider than the one below it; suits strongly right-skewed counts (sites per county, users per cell)."""
    lo, hi = float(x.min()), float(x.max())
    if lo > 0:
        return [float(v) for v in np.geomspace(lo, hi, k + 1)]
    pos = x[x > 0]
    if pos.size == 0:
        return _equal_edges(x, k)
    s0 = float(pos.min())                                  # zero or negative values: build the series on the values shifted to start at the smallest positive one
    return [float(v) + lo - s0 for v in np.geomspace(s0, hi - lo + s0, k + 1)]


def growing_breaks(x: np.ndarray, most: int = 6) -> list[float]:
    """Breaks that grow by about three each time (10, 30, 100, 300, 1,000 ...), over the part of the range that holds the values: the reader's own
    round numbers for a long-tailed count. At most `most` classes, the lowest starting where a tenth of the values lie below."""
    lo, hi = max(float(np.quantile(x, 0.1)), 1.0), float(x.max())
    top = float(np.quantile(x, 0.995))
    for each in ((1, 3), (1,)):                                # a range too long for steps of three goes by tens
        inside = [b for b in (m * 10.0 ** e for e in range(-1, 13) for m in each) if lo < b < hi]
        while len(inside) > most - 1:                          # the end that holds the fewest values gives way first
            inside = inside[:-1] if inside[-1] > top else inside[1:]
        if inside and np.histogram(x, [-np.inf, *inside, np.inf])[0].max() <= limits.get("one_class_share_max") * len(x):
            return inside
    return inside or [float(np.median(x))]


def of_counts(values) -> dict:
    """Round-number classes for the cells of a count, unless most cells would fall in one of them: counts are long-tailed (one city holds 49,000
    places and half the cells under 100), and equal steps left a map of one colour. Then the steps grow by a ratio."""
    v = np.asarray(values, dtype="float64")
    v = v[np.isfinite(v)]
    even = {"method": "pretty", "classes": 5}
    try:
        c = classify_numeric(v, "pretty", 5)
    except ClassifyError:
        return even
    tailed = max(c.counts) / len(v) > limits.get("one_class_share_max") and v.min() > 0
    return {"method": "manual", "breaks": growing_breaks(v)} if tailed else even


def of_an_aggregate(own: dict, info: dict, cells=None) -> dict:
    """The classification of a grid's cells: the MapSpec's own keys over round-number classes, over the classes of a count where its values are one."""
    counted = cells is not None and info.get("agg") == "count" and not set(own) & {"method", "breaks", "edges", "classes"}
    return {**(of_counts(cells[info["value_field"]]) if counted else {"method": "pretty", "classes": 5}), **own}


def _log_edges(x: np.ndarray, k: int) -> list[float]:
    """Classes of equal width on a log scale (each class spans the same ratio), for positive data that runs over several orders of magnitude.
    The interior breaks snap to a round number of their decade (1, 1.5, 2, 2.5, 3, 4, 5, 7.5 x 10^n) when that moves them less than
    LOG_SNAP_DECADES. Zero or negative values are refused, not shifted (the geometric method shifts them)."""
    if x.min() <= 0:
        n = int((x <= 0).sum())
        raise ClassifyError(f"log classes need values above zero; {n} value(s) are zero or negative. Use geometric (it shifts the series), "
                            "quantile, or filter the zeros out first")
    lo, hi = float(x.min()), float(x.max())
    raw = list(np.geomspace(lo, hi, k + 1))
    out = [lo]
    for e in raw[1:-1]:
        d = math.floor(math.log10(e))
        cands = [m * 10 ** dd for dd in (d - 1, d, d + 1) for m in LOG_LADDER]
        c = min(cands, key=lambda v: abs(math.log10(v) - math.log10(e)))
        out.append(float(c) if abs(math.log10(c) - math.log10(e)) <= LOG_SNAP_DECADES and out[-1] < c < hi else float(e))
    return out + [hi]


def _head_tail_edges(x: np.ndarray, k: int) -> list[float]:
    """Head/tail breaks (Jiang 2013) for heavy-tailed data (a few very large values, many small ones): split at the mean, keep the head (the
    values above it) and split it again at its own mean, while the head stays under HEAD_TAIL_SHARE of what it was cut from and there are
    classes left to make. The class count follows the data; `k` is the most it may reach."""
    edges = [float(x.min())]
    cur = x
    while len(edges) < k:
        m = float(cur.mean())
        head = cur[cur > m]
        if head.size == 0 or head.size == cur.size or m <= edges[-1]:
            break
        edges.append(m)
        if head.size / cur.size >= HEAD_TAIL_SHARE or head.size < 2:
            break
        cur = head
    return edges + [float(x.max())]


def _snap_edges(edges: list[float], rounding) -> list[float]:
    """Round the interior breaks of a data-driven classification to numbers a reader expects. The outer edges stay the data's own range."""
    if rounding in (None, "none", False) or len(edges) < 3:
        return edges
    out = list(edges)
    for i in range(1, len(edges) - 1):
        e = edges[i]
        left, right = edges[i] - edges[i - 1], edges[i + 1] - edges[i]
        width = min(left, right) if min(left, right) > 0 else max(left, right)
        if width <= 0:
            continue
        if isinstance(rounding, (int, float)) and not isinstance(rounding, bool):
            step = float(rounding)
            cand = round(e / step) * step
        else:
            mag = 10 ** math.floor(math.log10(width))
            tol = width / 6.0
            cand = e
            for m in (10.0, 5.0, 2.5, 2.0, 1.0, 0.5, 0.25, 0.1):          # coarsest round number that does not move the break far
                c = round(e / (m * mag)) * m * mag
                if abs(c - e) <= tol:
                    cand = c
                    break
        out[i] = round(cand, 10)
    for i in range(1, len(out) - 1):                       # a snap must keep the breaks inside the data range and in order; otherwise keep the exact one
        if not (out[i - 1] < out[i] < edges[-1]):
            out[i] = edges[i] if edges[i] > out[i - 1] else out[i - 1]
    return out


def _dedupe(edges: list[float]) -> list[float]:
    out = [edges[0]]
    for e in edges[1:]:
        if e > out[-1]:
            out.append(e)
    return out


# ---------------------------------------------------------------------------------------------------------------- numeric classification
def classify_numeric(values, method: str = "quantile", classes: int = 5, manual_breaks=None, fmt: NumberFormat | None = None,
                     label_style: str = "auto", rounding=DEFAULT_ROUNDING) -> Classification:
    method = ALIASES.get(method, method)
    if method not in METHODS or method == "categorical":
        raise ClassifyError(f"unknown numeric method '{method}' (use one of {', '.join(m for m in METHODS if m != 'categorical')})")
    fmt = fmt or NumberFormat()
    arr = np.asarray(values, dtype="float64")
    ok = np.isfinite(arr)
    x = arr[ok]
    res = Classification(method=method, kind="numeric", nodata=int((~ok).sum()))
    if x.size == 0:
        raise ClassifyError("no numeric values to classify")
    k = int(classes)
    if method != "manual" and not (MIN_CLASSES <= k <= MAX_CLASSES):
        res.notes.append(f"class count {k} is outside {MIN_CLASSES}-{MAX_CLASSES}; using {min(max(k, MIN_CLASSES), MAX_CLASSES)}")
        k = min(max(k, MIN_CLASSES), MAX_CLASSES)
    nuniq = int(np.unique(x).size)
    top_single = False
    if nuniq == 1:
        res.notes.append("every value is the same; one class")
        edges = [float(x[0]), float(x[0])]
    elif method == "discrete":
        u = np.unique(x)
        if u.size > DISCRETE_MAX:
            raise ClassifyError(f"discrete classes are for at most {DISCRETE_MAX} distinct values; this field has {u.size} (use quantile, pretty or manual)")
        edges = [float(v) for v in u]
        top_single = True                                     # each value its own class, the highest included: [v1, v2, ..., vn, vn]
    elif method == "manual":
        if not manual_breaks:
            raise ClassifyError("manual classification needs breaks")
        mb = sorted(float(b) for b in manual_breaks)
        if len(set(mb)) != len(mb):
            raise ClassifyError("manual breaks must be unique")
        lo_x, hi_x = float(x.min()), float(x.max())
        edges = [min(lo_x, mb[0])] + [b for b in mb if lo_x < b < hi_x] + [max(hi_x, mb[-1])]
        edges = _dedupe(edges)
        # 2.4.0 (V-02): a break is where a class starts. One at the data's maximum starts a class of its own (the top values),
        # one at the minimum is the first class's own start: neither is dropped. The note is only for breaks truly outside the data.
        if hi_x in mb and lo_x < hi_x and len(edges) >= 2:
            top_single = True
        outside = [b for b in mb if b < lo_x or b > hi_x]
        if outside:
            res.notes.append("some manual breaks fall outside the data range and were dropped: " + ", ".join(f"{b:g}" for b in outside))
    else:
        if nuniq < k:
            res.notes.append(f"only {nuniq} distinct values; using {nuniq} classes")
            k = max(nuniq, 2)
        edges = {"quantile": _quantile_edges, "equal_interval": _equal_edges, "pretty": _pretty_edges, "geometric": _geometric_edges,
                 "jenks": _jenks_edges, "std_dev": _std_edges, "log": _log_edges, "head_tail": _head_tail_edges}[method](x, k)
        if method == "head_tail" and len(edges) - 1 < k:
            res.notes.append(f"head/tail breaks found {len(edges) - 1} classes (the head reached {HEAD_TAIL_SHARE:.0%} of the values or ran out); "
                             "the data is less heavy-tailed than this method expects" if len(edges) - 1 < MIN_CLASSES else
                             f"head/tail breaks found {len(edges) - 1} classes; the class count follows the data's tail")
        before = len(edges) - 1
        top_single = method == "jenks" and len(edges) >= 3 and edges[-1] == edges[-2]    # Jenks may isolate the single highest value
        if top_single:
            edges = edges[:-1]
        edges = _dedupe(edges)
        if top_single and len(edges) >= 3:
            res.notes.append("the highest value forms a class of its own")
        else:
            top_single = False
        if method not in ("pretty", "std_dev", "log") and not top_single and rounding not in (None, "none", False) and len(edges) > 2:
            snapped_nice = _dedupe(_snap_edges(edges, rounding))
            if snapped_nice != edges:
                edges = snapped_nice
                res.notes.append("breaks are rounded to round numbers" + ("" if method in ("equal_interval", "geometric") else "; class sizes are close to, not exactly, the method's"))
        if method == "std_dev":
            pass
        elif method == "head_tail":
            pass
        elif len(edges) - 1 + (1 if top_single else 0) < before:
            res.notes.append(f"tied values collapsed {before} classes to {len(edges) - 1}")
    res.integer_data = bool(np.all(x == np.round(x)))
    span = max(float(x.max() - x.min()), 1e-12)
    if fmt.decimals is not None:
        d = fmt.decimals
    elif res.integer_data:
        d = 0
    elif method == "manual" and len(edges) > 2:
        # 1.19.0: manual breaks are shown at their own precision (5, 10, 20, 35 read 5–10, not 5.0–10.0, whatever the
        # data's own decimals); a numeric `rounding` step sets it instead when given
        d = _decimals_exact([float(rounding)]) if isinstance(rounding, (int, float)) and not isinstance(rounding, bool) else \
            _decimals_exact([e for i, e in enumerate(edges) if 0 < i < len(edges) - 1 or e in mb])        # a break given at the data's end is written too
    elif method == "pretty" or any("rounded to round" in n for n in res.notes):
        d = _decimals_exact(edges if method == "pretty" else edges[1:-1])
    else:                                    # fine enough that rounding moves a break by under a hundredth of a class width
        d = max(_decimals_needed(edges), min(4, max(0, math.ceil(-math.log10(span / (max(len(edges) - 1, 1) * 100))))))
        # 5.21.7 (run day 8, item 23): magnitudes kept to one decimal were labelled "6.400-7.100"; a break is never shown finer than the
        # data itself is written, unless the classes need it to stay apart
        data_d = _decimals_exact([float(v) for v in np.unique(x)[:5000]])
        d = max(_decimals_needed(edges), min(d, data_d))
    if fmt.decimals is None and method != "manual" and d > 0 and max(abs(float(e)) for e in edges) >= 1000 and _decimals_needed(edges) == 0:
        d = 0                                # 5.24.2 (run 10, item 30.7): thousands are not shown to the hundredth ("80,011.01 per km²")
    if method == "manual" and not top_single:            # an end nobody gave is the data's own, written so that it holds it: "75–95" closed under a 95.4
        step = 10.0 ** d
        edges[0], edges[-1] = (min(edges[0], round(math.floor(edges[0] * step + 1e-9) / step, d)), max(edges[-1], round(math.ceil(edges[-1] * step - 1e-9) / step, d)))
    # Snap the interior edges to the shown precision so a label states exactly which values it holds.
    # Whole-number data: ceil keeps every value in the class it was already in.
    if method == "discrete" and not res.integer_data and fmt.decimals is None:
        d = _decimals_exact(edges)
    if len(edges) > 2 and method != "discrete":
        interior = [math.ceil(e - 1e-9) if (res.integer_data and d == 0) else round(e, d) for e in edges[1:-1]]
        snapped = _dedupe([edges[0]] + interior + [edges[-1]])
        if len(snapped) < len(edges):
            res.notes.append("breaks that rounded to the same value were merged")
        edges = snapped
    if top_single:
        edges = edges + [edges[-1]]
    res.edges, res.decimals = edges, d
    res.assigned = np.full(arr.shape, -1, dtype=int)
    kk = len(edges) - 1
    res.assigned[ok] = np.clip(np.searchsorted(np.array(edges[1:-1]), x, side="right"), 0, max(kk - 1, 0)) if kk > 1 else 0
    res.counts = [int((res.assigned == i).sum()) for i in range(kk)]
    empty = [i + 1 for i, c in enumerate(res.counts) if c == 0]
    if empty:
        res.notes.append(f"class {', '.join(map(str, empty))} holds no features")
    if label_style == "auto" and method not in ("manual", "discrete") and fmt.decimals is None and 0 < d <= 2 and not isinstance(rounding, (int, float)):
        res.stepped = bool(np.allclose(x * 10**d, np.round(x * 10**d), rtol=0, atol=1e-6)) and all(b - a > 1.5 * 10.0 ** -d for a, b in zip(edges, edges[1:]))
    res.labels = range_labels(edges, d, fmt, res.integer_data, "integer" if res.stepped else label_style)
    if method == "discrete":                                  # 2.4.0 (V-01): the values themselves, in order
        res.labels = [fmt.fmt(v, d) for v in edges[:-1]]
    return res


def classify_fixed(values, edges, decimals: int = 0, fmt: NumberFormat | None = None, integer_data: bool = False, label_style: str = "auto", method: str = "fixed") -> Classification:
    """Classes whose edges are given, not derived from these values: the same edges, labels and class count in every map of an atlas (MAP-CART-014).
    A value below the first edge or above the last falls in the end class; a class that holds nothing stays in the legend."""
    fmt = fmt or NumberFormat()
    e = [float(x) for x in edges]
    # 5.24.3 (run day 12, i035.64): discrete classes' edges end on their top value twice ([0, 1, 2, 3, 4, 4]: each value its own class, the
    # highest included); shared across a sheet's panels they were refused here and every panel BLOCKed with MAP-PNL-001
    top_single = len(e) >= 3 and e[-1] == e[-2] and all(b > a for a, b in zip(e[:-1], e[1:-1]))
    if len(e) < 3 or (not top_single and any(b <= a for a, b in zip(e, e[1:]))):
        raise ClassifyError("fixed edges need at least three increasing values")
    arr = np.asarray(values, dtype="float64")
    ok = np.isfinite(arr)
    res = Classification(method=method, kind="numeric", nodata=int((~ok).sum()))
    if fmt.decimals is None and int(decimals) > 0 and max(abs(v) for v in e) >= 1000 and _decimals_needed(e) == 0:
        decimals = 0                         # 5.24.2 (run 10, item 30.7): an atlas's shared classes in thousands too
    res.edges, res.decimals, res.integer_data, res.fixed = e, int(decimals), bool(integer_data), True
    kk = len(e) - 1
    res.assigned = np.full(arr.shape, -1, dtype=int)
    res.assigned[ok] = np.clip(np.searchsorted(np.array(e[1:-1]), arr[ok], side="right"), 0, kk - 1)
    res.counts = [int((res.assigned == i).sum()) for i in range(kk)]
    res.labels = [fmt.fmt(v, res.decimals) for v in e[:-1]] if top_single else range_labels(e, res.decimals, fmt, res.integer_data, label_style)
    return res


HALF_OPEN_NOTE = "class ranges include their lower value and stop below the next class's lower value"


def classic_labels(labels: list[str], integer_style: bool = False) -> list[str]:
    """The 0.16 wording for the classic look: 'a to under b' for the inner continuous classes, 'a – b' (spaced) for the last one and for
    integer classes; 'Under b' stays."""
    out = []
    for i, x in enumerate(labels):
        parts = re.split(r"\s?–\s?", x, maxsplit=1)
        if len(parts) != 2 or len(labels) == 1:
            out.append(x)
        elif integer_style or i == len(labels) - 1:
            out.append(f"{parts[0]} – {parts[1]}")
        elif i == 0:
            out.append(f"Under {parts[1]}")     # 5.25.11: the lowest class closed at the data's minimum (run 17, issue k) is not the 0.16 wording
        else:
            out.append(f"{parts[0]} to under {parts[1]}")
    return out


def _true_minus(x: str) -> str:
    """A leading hyphen of a number ('-4', '-0.5') as the minus sign U+2212, which typesetting keeps apart from a range dash."""
    x = str(x)
    return "\u2212" + x[1:] if len(x) > 1 and x[0] == "-" and (x[1].isdigit() or x[1] == ".") else x


def dash(a: str, b: str) -> str:
    """A range in the map-text style (1.13.0): an en dash with no spaces ('5–8'); spaced (' – ') when either end has a space
    or a sign of its own, so '-5 – 0' and '1.2 M – 3 M' still read as two numbers."""
    a, b = _true_minus(a), _true_minus(b)          # 5.25.11 (run 17, issue aa): a negative end takes the true minus sign ('−4 to −2')
    tight = not any(c in x for x in (a, b) for c in (" ", "-", "−", "+"))
    if str(b).strip()[:1] in ("-", "−"):
        # 5.25.9 (run 17, item 49, issue aa): two negative ends ('-4 – -2') read as a subtraction; the second end negative takes 'to'
        return f"{a} to {b}"
    return f"{a}–{b}" if tight else f"{a} – {b}"


def one_style(pairs: list[tuple[str, str]]) -> list[str]:
    """The ranges of one key in one form: where any of them needs the word ('−15 to −10'), all take it, and where any needs a spaced dash all are spaced."""
    alone = [dash(a, b) for a, b in pairs]
    if any(" to " in x for x in alone):
        return [f"{a} to {b}" for a, b in pairs]
    return [f"{a} – {b}" for a, b in pairs] if any(" – " in x for x in alone) else alone


def range_labels(edges: list[float], d: int, fmt: NumberFormat, integer_data: bool, style: str = "auto") -> list[str]:
    """Labels that never overlap. Integer data: 'a–b' with b = next edge - 1. Continuous data: 'Under b', 'a–b', ..., 'a–b' (1.2.0, the classes are still half-open, which the methods note says once). 1.13.0: every range is
    written the one way the map-text rule asks, an en dash ('5–8'), where 1.12 mixed '5 to 8' with '11 – 17' in one legend. An end class is
    closed at the data's own extreme unless that reads as a stray figure beside the breaks (`ragged_end`): 'Under 5,000', '250,000 and over'."""
    k = len(edges) - 1
    if k == 1 and edges[0] == edges[1]:
        return [fmt.fmt(edges[0], d)]
    pairs: list[tuple[str, str]] = []

    def dash(a: str, b: str) -> str:
        pairs.append((_true_minus(a), _true_minus(b)))
        return f"\0{len(pairs) - 1}"
    low, high = (k > 1 and edges[i] != edges[j] and ragged_end(edges[i], edges[1:-1], d) for i, j in ((0, 1), (-1, -2)))
    style = ("integer" if integer_data and d == 0 else "continuous") if style == "auto" else style
    out = []
    for i in range(k):
        lo, hi = edges[i], edges[i + 1]
        last = i == k - 1
        if i == 0 and low:
            out.append(f"Under {_true_minus(fmt.fmt(hi, d))}")
        elif last and high:
            out.append(f"{_true_minus(fmt.fmt(lo, d))} and over")
        elif style == "integer":
            top = hi if last else round(hi - 10.0 ** -d, d)       # values written to one decimal stop a tenth below the next class (44.0–47.4)
            out.append(fmt.fmt(lo, d) if lo >= top else dash(fmt.fmt(lo, d), fmt.fmt(top, d)))
        else:
            if fmt.fmt(lo, d) == fmt.fmt(hi, d):
                # 5.25.11 (run 17, issue q): two ends that print alike ('1–1' at whole numbers) are one value
                out.append(fmt.fmt(lo, d))
            elif last and lo == hi:
                out.append(fmt.fmt(lo, d))
            elif last:
                out.append(dash(fmt.fmt(lo, d), fmt.fmt(hi, d)))
            else:
                # 5.25.11 (run 17, issue k): the lowest class is closed at the data's minimum as the highest is at its maximum ('-6 to -4',
                # ..., '4–7'); 'Under -4' left the low end open while the high end was closed, and read as if colder values were missing
                out.append(dash(fmt.fmt(lo, d), fmt.fmt(hi, d)))
    joined = one_style(pairs)
    return [joined[int(x[1:])] if x.startswith("\0") else x for x in out]


# ---------------------------------------------------------------------------------------------------------------- categorical
def natural_order(values) -> list[str]:
    """5.20.1 (run day 3, item 8): the distinct category values in the order of the first number each holds ('0-5 min' < '5-10 min' <
    '10-15 min'; '5' < '10' < '15'), values with no number after them in text order. For ordered classes (classification.ordered: true)."""
    import re as _re
    seen = []
    for v in values:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        t = str(v)
        if t and t not in seen:
            seen.append(t)

    def key(t):
        m = _re.search(r"-?\d+(?:[.,]\d+)?", t)
        if not m:
            return (1, 0.0, 0, t)
        n = float(m.group(0).replace(",", "."))
        # 5.21.1 (item 13): 'UNDER 100' comes before '100-161' (it ended in text order after it), '735 AND ABOVE' after '500'
        low = _re.search(r"\b(under|below|less than|fewer than|up to)\b|<", t, _re.I)
        side = -1 if low and low.start() < m.start() else 0
        return (0, n, side, t)
    return sorted(seen, key=key)


def classify_categorical(values, max_categories: int = MAX_CATEGORIES, order=None, other_label: str = "Other", keep_absent: bool = False) -> Classification:
    """Most frequent categories first (or the given order); the rest become one 'Other' class so colors stay distinguishable.
    keep_absent (0.24.0): every category of `order` keeps its place and colour even when no feature here has it (an atlas page)."""
    s = ["" if v is None or (isinstance(v, float) and math.isnan(v)) else str(v) for v in values]
    present = [v for v in s if v != ""]
    res = Classification(method="categorical", kind="categorical", nodata=len(s) - len(present))
    if not present:
        raise ClassifyError("no category values to classify")
    freq: dict[str, int] = {}
    for v in present:
        freq[v] = freq.get(v, 0) + 1
    ranked = [c for c in (order or []) if c in freq or keep_absent] + sorted((c for c in freq if c not in (order or [])), key=lambda c: (-freq[c], c))
    if keep_absent and order and other_label in order:
        # 5.25.13 (run 20, issue 60-31): an atlas's shared categories with an 'Other' (ten realms over five centuries, eight colours): each page
        # ranked its own leftovers and coloured them apart, and MAP-CART-014 stopped the time-lapse; a page takes the shared list as it is and
        # puts every category outside it in 'Other'
        res.categories = [str(c) for c in order]
    elif len(ranked) > max_categories:
        keep = ranked[:max_categories - 1]
        res.notes.append(f"{len(ranked)} categories; the {len(ranked) - len(keep)} smallest are grouped as '{other_label}'")
        res.categories = keep + [other_label]
    else:
        res.categories = ranked
    idx = {c: i for i, c in enumerate(res.categories)}
    other = idx.get(other_label)
    res.assigned = np.array([-1 if v == "" else idx.get(v, other if other is not None else -1) for v in s], dtype=int)
    res.labels = list(res.categories)
    res.counts = [int((res.assigned == i).sum()) for i in range(len(res.categories))]
    if keep_absent:
        # 5.25.12 (run 19, issue 55-36): a time-lapse keyed 5G from 2013 on, though no 5G feature exists before 2020; a category kept in
        # the key for its place and colour, with no feature on this page, says so
        res.labels = [f"{lab} (none)" if n == 0 else lab for lab, n in zip(res.labels, res.counts, strict=True)]
    return res


# 5.25.1 (run 14 item 41): colour names a category carries. STM's lines are 'Ligne 1 - Verte', 'Ligne 2 - Orange', 'Ligne 4 - Jaune' and
# 'Ligne 5 - Bleue', and GTFS gives each its route_color; the categorical palette handed colours out by frequency, so Verte was drawn navy
# and Bleue green. Hue angles in OKLCH degrees (no colour values here: the colours drawn stay the brand's).
COLOUR_WORDS = {
    "red": 29, "rouge": 29, "rojo": 29, "rot": 29, "rosso": 29, "vermelho": 29,
    "orange": 55, "naranja": 55, "arancione": 55, "laranja": 55,
    "yellow": 100, "jaune": 100, "amarillo": 100, "gelb": 100, "giallo": 100, "amarelo": 100, "gold": 90,
    "green": 145, "verte": 145, "vert": 145, "verde": 145, "gruen": 145, "grün": 145, "groen": 145,
    "teal": 190, "turquoise": 190, "cyan": 200,
    "blue": 255, "bleue": 255, "bleu": 255, "azul": 255, "blau": 255, "blu": 255, "navy": 260,
    "purple": 305, "violet": 305, "mauve": 315, "morado": 305, "lila": 305, "viola": 305,
    "pink": 350, "rose": 350, "rosa": 350,
    "brown": -55, "brun": -55, "marron": -55, "marrón": -55, "braun": -55,
    "grey": None, "gray": None, "gris": None, "grau": None, "silver": None, "argent": None,
}
# 5.25.6 (run 13 item 37): what a class is about, when its name names no colour. A land-cover map drew Fen in the brand's orange and
# Woodland in its blue. A stem matches the start of a word (woodland, rivers). Hues as above; only the brand's colours are drawn.
MEANING_STEMS = (
    (("water", "lake", "river", "stream", "sea", "ocean", "fen", "marsh", "wetland", "bog", "swamp", "estuar", "reservoir", "pond",
      "canal", "lagoon", "eau", "agua", "wasser"), 245),
    (("wood", "forest", "tree", "scrub", "conifer", "broadleaf", "jungle", "foret", "bosque", "wald"), 145),
    (("grass", "meadow", "pasture", "heath", "moor", "prairie", "park", "lawn"), 125),
    (("arable", "crop", "field", "farm", "cultivat", "orchard", "vineyard", "cereal", "agricultur"), 95),
    (("bare", "sand", "rock", "quarr", "mine", "desert", "dune", "gravel", "scree"), -55),
    (("urban", "town", "city", "built", "suburb", "industr", "residential", "commercial", "settlement", "pavement", "road"), None),
)


def meaning_hint(text: str):
    import re as _re
    for w in _re.findall(r"[^\W\d_]+", str(text).lower()):
        for stems, v in MEANING_STEMS:
            if any(w.startswith(st) for st in stems):
                return ("grey", None) if v is None else ("brown", 55.0) if v < 0 else ("hue", float(v))
    return None


COLOUR_FIELDS = ("route_color", "route_colour", "colour", "color", "line_color", "line_colour")


def year_led(values) -> bool:
    """True when every category starts with a year (1994-2006: first lines, 2013: W Line): such classes read in time order."""
    import re as _re
    seen = {str(v).strip() for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v).strip()}
    return len(seen) >= 2 and all(_re.match(r"(1[5-9]|2[0-1])\d\d\b", t) for t in seen)


def colour_hints(gdf, field: str, categories: list[str]) -> dict:
    """{category: (kind, hue_deg)} for the categories whose features carry a colour (a GTFS route_color, a colour column holding #RRGGBB)
    or whose name holds a colour word. kind is 'hue' (hue_deg set), 'grey' or 'brown'. Data colours are read only to pick among the brand's."""
    import re as _re
    import map_look
    out: dict = {}
    col = next((c for c in COLOUR_FIELDS if c in getattr(gdf, "columns", [])), None)
    for cat in categories:
        hint = None
        if col is not None:
            vals = [str(x) for x in gdf.loc[gdf[field].astype(str) == str(cat), col].dropna().tolist()]
            vals = [("#" + v.lstrip("#")) for v in vals if _re.fullmatch(r"#?[0-9A-Fa-f]{6}", v)]
            if vals:
                top = max(set(vals), key=vals.count)
                try:
                    L, C, h = map_look._oklch(top)
                    hint = ("grey", None) if C < 0.03 else ("hue", math.degrees(h) % 360)
                except Exception:  # noqa: BLE001
                    hint = None
        if hint is None:
            for w in _re.findall(r"[^\W\d_]+", str(cat).lower()):
                if w in COLOUR_WORDS:
                    v = COLOUR_WORDS[w]
                    hint = ("grey", None) if v is None else ("brown", 55.0) if v < 0 else ("hue", float(v))
                    break
        if hint is not None:
            out[cat] = hint
    if len(out) < 2:                                       # 5.25.6: no colour given, so the class's meaning picks it
        out = {}
        for cat in categories:
            hint = meaning_hint(cat)
            if hint is not None:
                out[cat] = hint
        if len({h for h in out.values()}) < 2:
            out = {}
    return out


def hue_gap(hint: tuple, color: str) -> float:
    """How far (degrees) a colour's hue lies from a hint of `colour_hints`; a near-grey colour is far from every hue, and close to grey."""
    import map_look
    try:
        _L, C, h = map_look._oklch(color)
    except Exception:  # noqa: BLE001
        return 180.0
    kind, hue = hint
    if kind == "grey":
        return 0.0 if C < limits.get("grey_chroma_max") else 180.0
    return 180.0 if C < limits.get("grey_chroma_max") else abs((math.degrees(h) % 360 - hue + 180) % 360 - 180)


def match_colour_hints(categories: list[str], colors: list[str], pool: list[str], hints: dict) -> tuple[list[str], list[str]]:
    """The layer's colours with each hinted category given the pool colour nearest its hue (greedy, closest pair first); the others keep
    the colours left, in order. Returns (colors, notes)."""
    import map_look
    if len(hints) < 2:
        return colors, []

    def lch(c):
        try:
            L, C, h = map_look._oklch(c)
            return L, C, math.degrees(h) % 360
        except Exception:  # noqa: BLE001
            return None

    P = [(c, lch(c)) for c in dict.fromkeys(pool)]
    P = [(c, v) for c, v in P if v is not None]

    def cost(hint, v):
        kind, hue = hint
        L, C, h = v
        if kind == "grey":
            return C * 1000
        d = abs((h - hue + 180) % 360 - 180)
        pen = 0.0 if C >= 0.04 else 90.0                    # a near-grey brand colour is no green
        if kind == "brown":
            pen += 40.0 * max(0.0, L - 0.55)
        return d + pen

    pairs = sorted(((cost(hints[cat], v), cat, c) for cat in categories if cat in hints for c, v in P), key=lambda t: t[0])
    got: dict = {}
    used: set = set()
    for d, cat, c in pairs:
        if cat in got or c.upper() in used:
            continue
        got[cat] = c
        used.add(c.upper())
    rest = [c for c in colors if c.upper() not in used] + [c for c, _ in P if c.upper() not in used and c not in colors]
    out = []
    for cat in categories:
        if cat in got:
            out.append(got[cat])
        else:
            out.append(rest.pop(0) if rest else colors[len(out) % len(colors)])
    notes = [f"{len(got)} classes take the brand colour nearest the colour their data or name gives (GTFS route_color, a colour word, or what the class is: water blue, woods green)"]
    return out, notes


def classify(values, method="quantile", classes=5, manual_breaks=None, fmt: NumberFormat | None = None, **kw) -> Classification:
    m = ALIASES.get(method, method)
    if m == "categorical":
        return classify_categorical(values, kw.get("max_categories", MAX_CATEGORIES), kw.get("order"), kw.get("other_label", "Other"), bool(kw.get("keep_absent")))
    return classify_numeric(values, m, classes, manual_breaks, fmt, kw.get("label_style", "auto"), kw.get("rounding", DEFAULT_ROUNDING))


# ---------------------------------------------------------------------------------------------------------------- normalization
RAW_COUNT_HINT = re.compile(r"(^|[_\s])(count|cnt|total|num|number|n|pop|population|sites|towers|sum|households|hh|jobs|employees)([_\s]|$)", re.I)
RATE_HINT = re.compile(r"(per|pct|percent|ratio|rate|share|density|avg|average|mean|median|index|score|_pc$|per_)", re.I)
# 5.5.0: a measure with a unit (depth in metres, a temperature, a slope) is not a count, whatever its values look like
MEASURE_FIELD = re.compile(r"(?:^|_)(m|km|cm|mm|ft|mi|nmi|c|f|k|degc|degf|deg|pct|kmh|mph|ms|m2|km2|ha|db|dbm|mbps|hz|mhz|ghz|years?|yrs?|hours?|hrs?|"
                           r"min|mins|minutes|s|sec|secs|seconds|days?)$", re.I)
MEASURE_UNIT = re.compile(r"\((?:m|km|cm|mm|ft|mi|nmi|°\s*[cf]?|deg|%|m²|km²|ha|db|dbm|mbps|mhz|ghz|years?|hours?|min|minutes|s|days?)\)|"
                          r"\b(?:metres?|meters?|kilometres?|kilometers?|feet|miles|degrees?|celsius|fahrenheit|elevation|depth|height|"
                          r"temperature|slope|speed|minutes|hours|years)\b", re.I)


def is_measure(name: str, unit_text: str = "", stated: bool | None = None) -> bool:
    """5.5.0: True when a value field is a measure with a unit (its name ends in one, `_m`, `_km`, `_c`, `_pct`; or its legend
    title names one, "Depth (m)", "metres"), or the layer says so (classification.measure: true)."""
    if stated is not None:
        return bool(stated)
    return bool(MEASURE_FIELD.search(str(name or ""))) or bool(MEASURE_UNIT.search(str(unit_text or "")))


def normalization_check(name: str, values, areas=None, populations=None) -> dict:
    """MAP-CART-001: is this field a raw count that would make big units look 'high' just by being big?

    Returns {raw_count_suspected, reasons, suggest}. It is a heuristic: a field named like a rate passes, a non-negative integer
    field named like a count over units of unequal size fails, and a field that tracks unit area closely fails whatever it is called.
    """
    x = np.asarray(values, dtype="float64")
    x = x[np.isfinite(x)]
    reasons: list[str] = []
    named_rate = bool(RATE_HINT.search(name))
    named_count = bool(RAW_COUNT_HINT.search(name))
    integer = x.size > 0 and bool(np.all(x == np.round(x))) and bool(np.all(x >= 0))
    if integer and named_count and not named_rate:
        reasons.append(f"'{name}' reads like a count and holds whole numbers")
    elif integer and not named_rate and x.size > 5 and x.max() > 50:
        reasons.append(f"'{name}' holds whole numbers with a range up to {int(x.max()):,}; counts are common here")
    if areas is not None:
        a = np.asarray(areas, dtype="float64")
        if a.shape == np.asarray(values).shape:
            m = np.isfinite(np.asarray(values, dtype="float64")) & np.isfinite(a) & (a > 0)
            if m.sum() > 5:
                r = np.corrcoef(np.log1p(np.asarray(values, dtype="float64")[m].clip(min=0)), np.log(a[m]))[0, 1]
                if np.isfinite(r) and r > 0.6 and not named_rate:
                    reasons.append(f"the values rise with unit area (log correlation {r:.2f})")
    spread = (a.max() / a.min()) if areas is not None and np.isfinite(np.asarray(areas, dtype=float)).all() and np.min(areas) > 0 else None
    suspected = bool(reasons) and not named_rate
    return {"raw_count_suspected": suspected, "reasons": reasons, "area_spread": None if spread is None else float(spread),
            "suggest": "divide by population, households or area (for example sites per 100,000 people or per sq mi)" if suspected else None}


# ---------------------------------------------------------------------------------------------------------------- palettes
def ramp_pick(ramp: list[str], n: int, reverse: bool = False, even_lightness: bool = False) -> list[str]:
    """n evenly spaced steps picked from a declared ramp (never interpolated; spec 11.3)."""
    if not (1 <= n <= len(ramp)):
        raise ClassifyError(f"cannot pick {n} classes from a {len(ramp)}-step ramp")
    if n == 1:
        idx = [len(ramp) // 2]
    else:
        idx = [int(round(i * (len(ramp) - 1) / (n - 1))) for i in range(n)]
    if even_lightness and 2 < n < len(ramp):
        idx = even_steps(ramp, n) or idx
    out = [ramp[i] for i in idx]
    return out[::-1] if reverse else out


def even_steps(ramp: list[str], n: int) -> list[int] | None:
    """5.24.3 (run day 12, i035.72): the n steps of a one-hue ramp, both ends kept, whose smallest lightness step is the largest: picking
    evenly by position put classes 2, 3 and 4 of the brand's 7-step ramp 6 L apart (one grey in print), because the ramp's own steps are not
    even. Ties keep the positional pick."""
    import itertools
    import map_look
    try:
        L = [map_look._oklch(c)[0] for c in ramp]
    except Exception:  # noqa: BLE001 - a colour this cannot read: the positional pick
        return None
    last = len(ramp) - 1
    pos = [int(round(i * last / (n - 1))) for i in range(n)]
    best, best_gap = None, -1.0
    for mid in itertools.combinations(range(1, last), n - 2):
        idx = [0, *mid, last]
        gap = min(abs(L[b] - L[a]) for a, b in zip(idx, idx[1:]))
        if gap > best_gap + 1e-9 or (abs(gap - best_gap) <= 1e-9 and idx == pos):
            best, best_gap = idx, gap
    pos_gap = min(abs(L[b] - L[a]) for a, b in zip(pos, pos[1:]))
    return best if best_gap > pos_gap + 0.005 else None


EXTEND_MIN_DE = 12.0      # 5.25.7: an added categorical colour stands at least this far (CIEDE2000) from every colour already handed out


def extended_pool(tokens: dict) -> list[str]:
    """5.25.7 (run 16, issue 47-6): the brand's other DECLARED colours, in the order they are tried after the categorical palette runs out:
    the status colours, then the diverging and sequential ramps' ends and middles. Only declared tokens, so MAP-BRAND-001 holds."""
    out: list[str] = []
    st = tokens.get("status") or {}
    out += [str(st[k]) for k in ("warning", "danger", "success") if st.get(k)]
    for r in ("diverging_ramp", "sequential_ramp"):
        ramp = [str(x) for x in tokens.get(r) or [] if isinstance(x, str)]
        if ramp:
            out += [ramp[0], ramp[-1], ramp[len(ramp) // 2]]
    seen: set[str] = set()
    return [c for c in out if not (c.upper() in seen or seen.add(c.upper()))]


def extended_categorical(tokens: dict, n: int, partial: bool = False) -> list[str] | None:
    """n categorical colours when n is more than the categorical palette holds: the palette in hand-out order, then each declared brand
    colour (extended_pool) that stands EXTEND_MIN_DE from every colour taken and off the land. None when the brand has too few."""
    import colorlib as cl
    import map_look
    cat = list(tokens.get("categorical") or [])
    cols = map_look.categorical_pick(tokens, len(cat))
    land = tokens.get("land")
    for c in extended_pool(tokens):
        if len(cols) >= n:
            break
        if all(cl.delta_e(c, x) >= EXTEND_MIN_DE for x in cols) and (not land or cl.delta_e(c, land) >= limits.get("category_ground_delta_e_min")):
            cols.append(c)
    return cols[:n] if len(cols) >= n or partial else None



def palette(tokens: dict, kind: str, n: int, reverse: bool = False, anchor: str | None = None, extend: bool = False) -> dict:
    """Class colors from a mode's tokens. kind: sequential | diverging | categorical | neutral | status.

    0.17.0: under the `auto` look (map_look) sequential and diverging classes are generated for exactly n classes from a brand colour (the
    emphasis colour, or `anchor`), and categorical colours are handed out in map_look's order; under `classic` the brand ramps are picked from."""
    import map_look
    gen = map_look.class_colors(tokens, kind, n, anchor) if kind in ("sequential", "diverging") else None
    if gen and tokens.get("_chroma_cap") is not None:          # 1.4.0: a brand-derived style pack's chroma cap (monochrome stays grey)
        import map_style
        gen = [map_style.cap_color(c, tokens["_chroma_cap"]) for c in gen]
    if gen is not None:
        cols = gen[::-1] if reverse else gen
    elif kind == "sequential":
        cols = ramp_pick(tokens["sequential_ramp"], n, reverse, even_lightness=True)
    elif kind == "diverging":
        cols = ramp_pick(tokens["diverging_ramp"], n, reverse)
    elif kind == "neutral":
        cols = ramp_pick(tokens["neutral_ramp"], n, reverse)
    elif kind == "categorical":
        cat = tokens["categorical"]
        if n > len(cat) and extend:
            cols = extended_categorical(tokens, n)
            if cols is None:
                raise ClassifyError(f"{n} categories exceed the {len(extended_pool(tokens))} colors the brand can tell apart; group the smallest as Other")
        elif n > len(cat):
            raise ClassifyError(f"{n} categories exceed the {len(cat)} distinguishable colors; group the smallest as Other "
                                "(or raise classification.max_categories to draw more, in the brand's other declared colours)")
        else:
            cols = map_look.categorical_pick(tokens, n)
    else:
        raise ClassifyError(f"unknown palette kind '{kind}'")
    return {"kind": kind, "colors": cols, "no_data": tokens.get("no_data"), "reverse": reverse}


TEMPERATURE = re.compile(r"\b(temperatures?|temp|t2m|tmin|tmax|tmean|tavg|lows?|highs?)\b.*(°\s?c\b|\bcelsius\b|\bdeg ?c\b)|(°\s?c\b|\bcelsius\b|\bdeg ?c\b).*\b(temp\w*|lows?|highs?)\b|"
                         r"\b(air|surface|land|sea|water|soil|night|day|mean|minimum|maximum|lowest|highest|average)[ _-](surface[ _-])?temp(erature)?s?\b|\btemperature\b", re.I)


def is_temperature(*words) -> bool:
    """Whether a layer's own words (its field, id, title, key's title and unit) say that its values are temperatures: not a difference from a normal, a
    count of hot days or a share."""
    said = " ".join(str(w or "").replace("_", " ") for w in words)
    return bool(TEMPERATURE.search(said)) and not re.search(r"\b(anomal\w*|change|difference|days?|share|percent\w*|number of|count)\b|%", said, re.I)


def diverging_palette(tokens: dict, edges: list[float], mid: float, reverse: bool = False, anchor: str | None = None) -> list[str] | None:
    """The colours of a diverging scale whose classes do not lie evenly about its midpoint: the classes under it from one side of the ramp, those over it
    from the other, in equal steps away from it, and the neutral for a class that holds it. None where they lie evenly (or all on one class)."""
    k = len(edges) - 1
    low = sum(1 for i in range(k) if edges[i + 1] <= mid)
    high = sum(1 for i in range(k) if edges[i] >= mid and not edges[i + 1] <= mid)
    across = k - low - high
    if low == high or across > 1 or k < 2:
        return None
    side = max(low, high)
    cols = palette(tokens, "diverging", 2 * side + across, reverse, anchor=anchor)["colors"]
    return cols[side - low:side + across + high]


def diverging_midpoint(values, midpoint=None) -> float | None:
    """The midpoint a diverging palette turns on, or None for a sequential one.

    A number is taken as given. `auto` (or nothing, when the values straddle zero) works it out: 0 when the values run from negative to
    positive (a change, a difference from plan, a net add), else the median (a deviation from a typical value). Nothing is diverging on
    its own when the values are all one sign and no midpoint was asked for: a count or a rate reads as a sequence."""
    if midpoint is not None and not (isinstance(midpoint, str) and midpoint.strip().lower() == "auto"):
        return float(midpoint)
    if values is None:
        return None if midpoint is None else 0.0
    x = np.asarray(values, dtype="float64")
    x = x[np.isfinite(x)]
    if x.size == 0:
        return None
    straddles = bool(x.min() < 0 < x.max())
    if straddles:
        return 0.0
    if midpoint is None:
        return None
    return float(np.median(x))


def choose_kind(method: str, midpoint=None, values=None) -> str:
    """sequential | diverging | categorical for a classification. `midpoint` is the spec's `classification.midpoint` (a number, `auto`,
    or absent); `values` lets an absent midpoint still pick diverging when the values straddle zero (see diverging_midpoint)."""
    if ALIASES.get(method, method) == "categorical":
        return "categorical"
    if midpoint is not None and not (isinstance(midpoint, str) and midpoint.strip().lower() == "auto"):
        return "diverging"
    return "diverging" if diverging_midpoint(values, midpoint) is not None else "sequential"


# ---------------------------------------------------------------------------------------------------------------- area normalization
AREA_UNITS = {"area_km2": ("km2", 1e-6, "per km²"), "area_m2": ("m2", 1.0, "per m²"), "area_mi2": ("mi2", 1 / 2_589_988.110336, "per sq mi"),
              "area_ha": ("ha", 1e-4, "per hectare"), "area_acre": ("acre", 1 / 4046.8564224, "per acre")}


def geodesic_area(gdf):
    """Each feature's area in square metres on the ellipsoid (pyproj Geod, WGS 84), so the figure does not depend on the display projection.
    Data in a projected CRS is taken back to degrees first; a layer with no CRS cannot be measured."""
    from pyproj import Geod
    if gdf.crs is None:
        raise ClassifyError("the layer has no CRS, so its areas cannot be measured; state the CRS first")
    g = gk.measure(gdf, "EPSG:4326")
    geod = Geod(ellps="WGS84")
    out = np.full(len(g), np.nan)
    for i, geom in enumerate(g.geometry):
        if geom is None or geom.is_empty or geom.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        out[i] = abs(geod.geometry_area_perimeter(geom)[0])
    return out


def normalize_by_area(gdf, field: str, unit: str = "area_km2"):
    """value / area, as a numpy array aligned with the frame: `normalize: area_km2` (or area_mi2, area_m2, area_ha, area_acre) in place of a
    denominator column. The area is geodesic (see geodesic_area), so a county in Alaska and one in Florida are measured the same way.
    Returns (values, info) where info names the unit and the label suffix for the legend ("per km²")."""
    if unit not in AREA_UNITS:
        raise ClassifyError(f"unknown area unit '{unit}'; use one of {', '.join(AREA_UNITS)}")
    if field not in gdf.columns:
        raise ClassifyError(f"no field '{field}' to normalize")
    key, factor, suffix = AREA_UNITS[unit]
    area = geodesic_area(gdf) * factor
    vals = np.asarray(gdf[field].to_numpy(dtype="float64", na_value=np.nan), dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(area > 0, vals / area, np.nan)
    n_bad = int(np.sum(np.isfinite(vals) & ~(area > 0)))
    return out, {"unit": key, "suffix": suffix, "no_area": n_bad, "note": f"{field} divided by each feature's geodesic area in {key}" + (f"; {n_bad} feature(s) have no measurable area and are No data" if n_bad else "")}


def palette_report(colors: list[str], ground: str) -> dict:
    """Adjacent-class distinctness under normal vision and the three color-vision deficiencies, and contrast with the ground."""
    pairs = []
    for a, b in zip(colors, colors[1:]):
        pairs.append({"normal": round(cl.delta_e(a, b), 1), "min_cvd": round(cl.cvd_min_delta_e(a, b), 1)})
    return {"adjacent": pairs, "min_normal": min((p["normal"] for p in pairs), default=None),
            "min_cvd": min((p["min_cvd"] for p in pairs), default=None),
            "contrast_with_ground": [round(cl.contrast(c, ground), 2) for c in colors]}


# ---------------------------------------------------------------------------------------------------------------- CLI
TABLE_SUFFIXES = {".csv", ".tsv", ".txt", ".xlsx", ".xls", ".parquet"}


def _plain_table(path: str):
    """5.20.0 (audit): breaks and check are about a column of numbers; a table with no coordinates is read as a table, not refused."""
    import pandas as pd
    suf = Path(path).suffix.lower()
    if suf in (".xlsx", ".xls"):
        return pd.read_excel(path)
    if suf == ".parquet":
        return pd.read_parquet(path)
    return pd.read_csv(path, sep="\t" if suf == ".tsv" else None, engine="python")


def _load(path: str, layer, field_name: str):
    import geo_io
    try:
        df = geo_io.read(path, layer=layer).gdf
    except Exception as e:  # noqa: BLE001
        if Path(path).suffix.lower() not in TABLE_SUFFIXES:
            raise SystemExit(f"classify: {path} could not be read: {e}") from None
        df = _plain_table(path)
    if field_name not in df.columns:
        geom = getattr(getattr(df, "geometry", None), "name", None)
        raise SystemExit(f"no field '{field_name}'; fields: {', '.join(str(c) for c in df.columns if c != geom)}")
    return df


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("breaks")
    b.add_argument("file")
    b.add_argument("--field", required=True)
    b.add_argument("--layer")
    b.add_argument("--method", default="quantile")
    b.add_argument("--classes", type=int, default=5)
    b.add_argument("--manual")
    b.add_argument("--decimals", type=int)
    b.add_argument("--rounding", default=DEFAULT_ROUNDING, help="nice (default), none, or a number to snap breaks to a multiple of")
    b.add_argument("--prefix", default="")
    b.add_argument("--suffix", default="")
    b.add_argument("--normalize", choices=list(AREA_UNITS), help="divide the field by each feature's geodesic area")
    b.add_argument("--midpoint", help="a number, or auto: the value a diverging palette turns on")
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--field", required=True)
    c.add_argument("--layer")
    p = sub.add_parser("palette")
    p.add_argument("--spec", required=True)
    p.add_argument("--kind", default="sequential")
    p.add_argument("--classes", type=int, default=5)
    p.add_argument("--mode", default="print")
    p.add_argument("--reverse", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "breaks":
            g = _load(a.file, a.layer, a.field)
            manual = [float(v) for v in a.manual.split(",")] if a.manual else None
            categorical = ALIASES.get(a.method, a.method) == "categorical"
            info = None
            if a.normalize and not categorical:
                vals, info = normalize_by_area(g, a.field, a.normalize)
            else:
                vals = g[a.field].tolist() if categorical else g[a.field].to_numpy(dtype="float64", na_value=np.nan)
            res = classify(vals, a.method, a.classes, manual, NumberFormat(a.decimals, a.prefix, a.suffix or (f" {info['suffix']}" if info else "")),
                           rounding=(float(a.rounding) if a.rounding.replace(".", "", 1).isdigit() else a.rounding))
            rep = res.as_dict()
            if rep.get("top_value_alone"):           # 5.20.0: the printed breaks are distinct; the last class is the highest value alone
                rep["edges"] = rep["edges"][:-1]
                rep["breaks_note"] = "the last class holds only the highest value; ranges lists every class as [low, high]"
            if info:
                rep["normalization"] = info
                res.notes.append(info["note"])
                rep["notes"] = res.notes
            if not categorical:
                mid = diverging_midpoint(vals, a.midpoint)
                rep["palette_kind"] = choose_kind(a.method, a.midpoint, vals)
                rep["midpoint"] = mid
            print(json.dumps(rep, indent=2))
        elif a.cmd == "check":
            g = _load(a.file, a.layer, a.field)
            areas = None
            try:
                import crs_engine as ce
                areas = gk.measure(g, ce.choose_display(g, "thematic")["crs"]).area.to_numpy() if g.crs is not None else None
            except Exception:  # noqa: BLE001
                pass
            print(json.dumps(normalization_check(a.field, g[a.field].to_numpy(dtype="float64", na_value=np.nan), areas), indent=2))
        else:
            import brandlib as bl
            spec = gc.load_mapspec(Path(a.spec)) or {}
            slug = spec.get("brand") or bl.resolve(gc.build_manifest(), None, None)["brand"]
            toks = bl.load_pack(slug)["tokens"]["modes"][a.mode]
            out = palette(toks, a.kind, a.classes, a.reverse)
            out["report"] = palette_report(out["colors"], toks["background"])
            print(json.dumps(out, indent=2))
    except (ClassifyError, FileNotFoundError) as e:
        print(f"classify: {e}", file=sys.stderr)
        return gc.EXIT_RUNTIME
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
