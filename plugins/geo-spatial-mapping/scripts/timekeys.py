"""timekeys: read a layer's `time_field` as periods (gap P2-2, M15): dates, years, months, quarters or named periods, in order.

    periods(values, unit="auto") -> Periods(keys, unit, order, labels, unreadable)

`keys[i]` is the period of row i (None when it cannot be read); `order` lists the periods from first to last; `labels` gives each period's
reader-facing name ("March 2026", "Q1 2026", "2026", "March 15, 2026", or the value itself for a named period). Keys sort as text in time
order (2026-03, 2026-Q1, 2026), so "up to this period" is `key <= period`.

    unit auto     whole numbers 1800 to 2200 are years; YYYY-MM is a month; YYYY-Qn (or Qn YYYY) a quarter; YYYY a year; anything else
                  pandas reads as a date is a date, grouped by year when every one is January 1 at midnight (years stored as dates), by
                  month when the dates span more than one month, else by day; what is left
                  are named periods ("Phase 1", "Wave 2"), in natural order (or the order the spec gives)
    unit year | quarter | month | day   group dates (or months, quarters) into that unit
    unit hour | minute | instant        1.14.0: times of day (08:15:30) and timestamps within a day; auto picks instant (each
                  distinct moment) when every value falls on one day and they are not all midnight
"""
from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass, field

import limits

MOST_READINGS = limits.get("atlas_readings_max")          # an atlas has at most this many pages (max_maps)
UNITS = ("auto", "year", "quarter", "month", "day", "hour", "minute", "instant")      # 1.14.0: hour, minute, instant
_MONTH = re.compile(r"^\s*(\d{4})[-/](\d{1,2})\s*$")
_QUARTER = re.compile(r"^\s*(\d{4})\s*[-/ ]?\s*Q([1-4])\s*$|^\s*Q([1-4])\s*[-/ ]?\s*(\d{4})\s*$", re.I)
_YEAR = re.compile(r"^\s*(\d{4})\s*$")


class TimeError(ValueError):
    pass


@dataclass
class Periods:
    keys: list
    unit: str
    order: list = field(default_factory=list)
    labels: dict = field(default_factory=dict)
    unreadable: int = 0

    def upto(self, period) -> list[bool]:
        return [k is not None and k <= period for k in self.keys]

    def at(self, period) -> list[bool]:
        return [k == period for k in self.keys]

    def label(self, period) -> str:
        return self.labels.get(period, str(period))

    @property
    def word(self) -> str:
        """'month', 'quarter', 'year', 'day' or 'period', for legend labels ('New this month')."""
        return self.unit if self.unit in ("month", "quarter", "year", "day", "hour", "minute") else "period"


def _isnull(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() in ("", "NaT", "nan", "None")


def _natural(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def _label(key: str, unit: str) -> str:
    if unit == "year":
        return key
    if unit == "quarter":
        y, q = key.split("-Q")
        return f"Q{q} {y}"
    if unit == "month":
        y, m = key.split("-")
        return f"{calendar.month_name[int(m)]} {y}"
    if unit == "day":
        y, m, d = key.split("-")
        return f"{calendar.month_name[int(m)]} {int(d)}, {y}"
    if unit in ("hour", "minute", "instant"):
        clock = key[11:] if unit == "instant" else key[11:16]
        return clock
    return key


def _from_date(ts, unit: str) -> str:
    if unit == "instant":
        return ts.strftime("%Y-%m-%d %H:%M:%S")
    if unit == "minute":
        return ts.strftime("%Y-%m-%d %H:%M")
    if unit == "hour":
        return ts.strftime("%Y-%m-%d %H:00")
    if unit == "year":
        return f"{ts.year:04d}"
    if unit == "quarter":
        return f"{ts.year:04d}-Q{(ts.month - 1) // 3 + 1}"
    if unit == "month":
        return f"{ts.year:04d}-{ts.month:02d}"
    return f"{ts.year:04d}-{ts.month:02d}-{ts.day:02d}"


def _coarsen(key: str, from_unit: str, to_unit: str) -> str:
    """A month or quarter key in a coarser unit (2026-05 -> 2026-Q2 or 2026)."""
    y = key[:4]
    if to_unit == "year":
        return y
    if to_unit == "quarter" and from_unit == "month":
        return f"{y}-Q{(int(key[5:7]) - 1) // 3 + 1}"
    if to_unit == from_unit:
        return key
    raise TimeError(f"cannot read {from_unit} values by {to_unit}")


_CLOCK = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?\s*m\.?)?\s*$", re.I)


def _is_clock(t: str) -> bool:
    """'9 pm', '12 am', '6:30 am': a clock name (a bare number, or '21:00', which stays a time of the day, is not one)."""
    m = _CLOCK.match(str(t))
    return bool(m) and bool(m.group(3)) and 1 <= int(m.group(1)) <= 12


_TOD = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*(?:[A-Za-z]{1,5}|[+-]\d{2}:?\d{2})\s*$")   # a time with its zone ("00:00 UTC"); a bare clock stays an instant


def _is_tod(t: str) -> bool:
    """5.24.2 (run 10, item 29.12): '00:00 UTC', '21:00', '06:30 CET': a time of the day with no date, a named period (pandas read it as
    today at that time and the pages said '00:00:00')."""
    m = _TOD.match(str(t))
    return bool(m) and int(m.group(1)) <= 24 and int(m.group(2)) < 60


def _tod_minutes(t: str) -> int:
    m = _TOD.match(str(t))
    return int(m.group(1)) * 60 + int(m.group(2))


def _clock_minutes(t: str) -> int:
    m = _CLOCK.match(str(t))
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap == "a":
        h = 0 if h == 12 else h
    elif ap == "p":
        h = 12 if h == 12 else h + 12
    return h * 60 + mi


def _hourly_series(ts) -> bool:
    """A few days of readings taken at the same hours each day (every six hours, say): each reading is its own period, never several on one page.
    Events at any time of day are not one."""
    moments = sorted(set(ts))
    days = {t.normalize() for t in moments}
    if not 1.5 * len(days) <= len(moments) <= MOST_READINGS or any(t.minute or t.second for t in moments):
        return False
    gaps = {b - a for a, b in zip(moments, moments[1:], strict=False)}
    return len(gaps) == 1


def _order_is_finer(order, texts: list[str], keys: list) -> bool:
    """True when the order written for the periods lists nearly all values as they are written, and reading them as dates would fold several into one
    (`keys`: the names they would then have)."""
    raw = set(texts)
    listed = raw & {str(x).strip() for x in order}
    return len(listed) >= 0.9 * len(raw) and len({k for k in keys if k is not None}) < len(listed)


def periods(values, unit: str = "auto", order=None) -> Periods:
    if unit not in UNITS:
        raise TimeError(f"time unit is one of {', '.join(UNITS)}, not '{unit}'")
    vals = list(values)
    present = [v for v in vals if not _isnull(v)]
    if not present:
        raise TimeError("the time field holds no values")
    import pandas as pd
    texts = [str(v).strip() for v in present]
    kind = None
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) and float(v).is_integer() and 1800 <= float(v) <= 2200 for v in present):
        kind, parse = "year", (lambda v: f"{int(float(v)):04d}")
    elif all(_YEAR.match(t) for t in texts):
        kind, parse = "year", (lambda v: f"{int(str(v).strip()):04d}")
    elif all(_MONTH.match(t) for t in texts):
        kind = "month"

        def parse(v):
            m = _MONTH.match(str(v))
            if not m or not 1 <= int(m.group(2)) <= 12:
                return None
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    elif all(_QUARTER.match(t) for t in texts):
        kind = "quarter"

        def parse(v):
            m = _QUARTER.match(str(v))
            y, q = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
            return f"{int(y):04d}-Q{int(q)}"
    clock = bool(texts) and all(_is_clock(t) for t in texts)
    tod = not clock and bool(texts) and all(_is_tod(t) for t in texts)
    if kind:
        keys = [None if _isnull(v) else parse(v) for v in vals]
        if unit not in ("auto", kind):
            keys = [None if k is None else _coarsen(k, kind, unit) for k in keys]
            kind = unit
    elif (clock or tod) and unit == "auto":
        # 4.1.0: "12 am", "9 pm", "21:00" are named periods of a day, in clock order; pandas read them as today's date at
        # that hour and the slider showed "20:00" (or every one as "00:00")
        kind = "period"
        keys = [None if _isnull(v) else str(v).strip() for v in vals]
    else:
        ts = pd.to_datetime(pd.Series([None if _isnull(v) else v for v in vals], dtype="object"), errors="coerce", format="mixed")
        ok = ts.notna()
        if ok.sum() >= 0.95 * len(present):
            u = unit
            if u == "auto":
                good = ts[ok]
                u = "month" if (good.dt.year * 12 + good.dt.month).nunique() > 1 else "day"
                if u == "month" and good.dt.year.nunique() > 1 and ((good.dt.month == 1) & (good.dt.day == 1) & (good == good.dt.normalize())).all():
                    u = "year"                                       # 5.25.12 (run 19, 55-34): years stored as Jan 1 dates
                if u == "day" and good.dt.normalize().nunique() == 1 and (good != good.dt.normalize()).any():
                    u = "instant"                                    # 1.14.0: one day of timestamps or times of day
                elif _hourly_series(good):
                    u = "hour"
            kind = u
            keys = [_from_date(t, u) if isinstance(t, pd.Timestamp) and not pd.isna(t) else None for t in ts]
        else:
            if unit not in ("auto",):
                raise TimeError(f"the time field holds values that are not dates ({', '.join(sorted(set(texts))[:4])}); use unit auto for named periods")
            kind = "period"
            keys = [None if _isnull(v) else str(v).strip() for v in vals]
    if order and kind != "period" and _order_is_finer(order, texts, [None if k is None else _label(k, kind) for k in keys]):
        # an order that names more periods than the dates in them keep apart ("20 Dec, 12:00" and "20 Dec, 18:00" are one day): the names are the periods
        kind, clock, tod = "period", False, False
        keys = [None if _isnull(v) else str(v).strip() for v in vals]
    if order and kind != "period":
        # 5.25.13 (run 20, issue 58-19): a service day from 05:00 to 00:30 the next night sorted 00:30 first; a time_order the layer gives
        # is kept for times as it is for named periods, and the pages are named by their times
        raw = {}
        for v, k in zip(vals, keys):
            if k is not None and not _isnull(v):
                raw.setdefault(str(v).strip(), k)
        lab_of = {k: re.sub(r"^(\d{1,2}:\d{2}):00$", r"\1", _label(k, kind)) for k in set(raw.values())}
        seq = []
        for g in [str(x).strip() for x in order]:
            k = raw.get(g) or next((k_ for k_, lb in lab_of.items() if lb == g), None)
            if k is not None and k not in seq:
                seq.append(k)
        seq += sorted(k for k in lab_of if k not in seq)
        rank = {k: f"{i:05d}" for i, k in enumerate(seq)}
        return Periods(keys=[None if k is None else rank[k] for k in keys], unit="period", order=[rank[k] for k in seq],
                       labels={rank[k]: lab_of[k] for k in seq}, unreadable=sum(1 for k in keys if k is None) - (len(vals) - len(present)))
    distinct = sorted({k for k in keys if k is not None}, key=(_clock_minutes if (kind == "period" and clock) else _tod_minutes if (kind == "period" and tod) else (lambda s: _natural(s)) if kind == "period" else None))
    if order and kind == "period":
        # 5.25.13 (run 20, issue 58-19): times of day read as datetime.time ('05:00:00') matched no time_order entry written '05:00'
        def _hm(x: str) -> str:
            return re.sub(r"^(\d{1,2}:\d{2}):00$", r"\1", str(x).strip())
        given = [next((d for d in distinct if d == str(x) or _hm(d) == _hm(str(x))), str(x)) for x in order]
        distinct = [g for g in given if g in distinct] + [d for d in distinct if d not in given]
        rank = {k: f"{i:05d}" for i, k in enumerate(distinct)}       # named periods sort by the given order
        labels = {rank[k]: _hm(k) for k in distinct}
        keys = [None if k is None else rank[k] for k in keys]
        distinct = [rank[k] for k in distinct]
        return Periods(keys=keys, unit=kind, order=distinct, labels=labels, unreadable=sum(1 for k in keys if k is None) - (len(vals) - len(present)))
    if kind == "period":                                            # natural order ("Wave 2" before "Wave 10") as sortable keys
        rank = {k: f"{i:05d}" for i, k in enumerate(distinct)}
        labels = {rank[k]: k for k in distinct}
        keys = [None if k is None else rank[k] for k in keys]
        distinct = [rank[k] for k in distinct]
    else:
        labels = {k: _label(k, kind) for k in distinct}
        if kind in ("hour", "minute", "instant") and len({k[:10] for k in distinct}) > 1:        # past midnight a clock time alone names several moments
            labels = {k: f"{int(k[8:10])} {calendar.month_abbr[int(k[5:7])]}, {labels[k]}" for k in distinct}
    return Periods(keys=keys, unit=kind, order=distinct, labels=labels, unreadable=sum(1 for k in keys if k is None) - (len(vals) - len(present)))
