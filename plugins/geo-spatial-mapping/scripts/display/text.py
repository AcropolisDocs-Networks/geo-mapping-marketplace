"""display.text: the words of a map as every surface prints them, and the numbers in them.

    titles(spec)               (title, subtitle) as the MapSpec gives them
    folded(text)               words to compare: case, spaces and quote marks aside
    numbers(text)              [(value, step, as written)] of the measures a text states: with a unit, a percent sign, a comma, a decimal or two digits and more;
                               years, dates, clock times, scales, sizes of a magnitude and numbers inside a name (US 60) are not measures
    unbacked(plan, texts)      the numbers that no value, count, share, total, mean, highest or lowest of the map's own data rounds to

A caption written by hand is checked by nobody else: two of three numbers in one story were wrong, and every lint passed them.
"""
from __future__ import annotations

import re
import limits  # noqa: E402

YEARS = (1000, 2100)
SMALL = int(limits.get("title_count_words_max"))   # a bare whole number under this is a count of things in the sentence ("three phases"), not a measure
UNITS = r"(?:%|percent|per cent|km2|km²|km|mi2|miles?|mi|metres?|meters?|m|ft|feet|kg|tonnes?|tons?|ha|hectares?|acres?|people|persons?|residents|households|homes|sites|stations|minutes?|min|°c|°f|degrees)"
NUMBER = re.compile(r"(?<![\w.,/:#-])(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+)(?P<big>\s*(?:thousand|million|billion))?(?P<unit>\s*" + UNITS + r"(?![\w]))?(?![\w/:]|,\d|\.\d)", re.I)
OTHER_UNITS = {"km": (1000.0,), "mi": (1609.344, 1.609344), "mile": (1609.344, 1.609344), "miles": (1609.344, 1.609344), "m": (0.001,), "metres": (0.001,), "meters": (0.001,),
               "ft": (0.3048,), "feet": (0.3048,), "ha": (10000.0, 0.01), "hectares": (10000.0, 0.01), "km2": (1e6, 100.0), "km²": (1e6, 100.0),
               "minutes": (60.0, 1 / 60), "minute": (60.0, 1 / 60), "min": (60.0, 1 / 60)}
BIG = {"thousand": 1e3, "million": 1e6, "billion": 1e9}
MONTH = re.compile(r"(january|february|march|april|may|june|july|august|september|october|november|december)\s*$", re.I)
MOST_ROWS = int(limits.get("title_number_rows_max"))


def titles(spec: dict) -> tuple[str, str]:
    el = (spec.get("elements") or {}).get("title")
    el = el if isinstance(el, dict) else {"text": el} if isinstance(el, str) else {}
    return str(el.get("text") or ""), str(el.get("subtitle") or "")


SHARE_OF = re.compile(r"\b\d+(?:\.\d+)?\s?(?:%|per ?cent) of (?:the |its |all )?[\w'’-]+(?: [\w'’-]+)?$", re.I)
ONE_OF = re.compile(r"\b(?:one alone|only one|one of them|the other one|the other|neither)\b", re.I)


def unclear(subtitle) -> list[str]:
    """What a reader of the subtitle alone cannot tell: a share of something with no word on what holds for it ("80% of the land, by two routing
    services"), and one of several that is not named ("Both reach 12% of Scotland's land, one alone 8%")."""
    parts, out = [p.strip() for p in re.split(r"[,;:.]\s", str(subtitle or "").strip().rstrip("."))], []
    if parts and SHARE_OF.fullmatch(parts[0]):
        out.append(f"the subtitle gives a share, '{parts[0]}', and not what holds for it: say what those {parts[0].split(' of ', 1)[1]} are (more than 20 minutes away)")
    if (m := ONE_OF.search(str(subtitle or ""))):
        out.append(f"the subtitle says '{m.group(0)}' and not which: name it")
    return out


def folded(text) -> str:
    return re.sub(r"[\s\u00a0\u202f\u2011-]+", " ", str(text or "").replace("’", "'").replace("“", '"').replace("”", '"')).strip().casefold()


def numbers(text) -> list[tuple[float, float, str]]:
    out, s = [], str(text or "").replace("\u00a0", " ").replace("\u202f", " ")
    for m in NUMBER.finditer(s):
        raw, big, unit = m["n"], (m["big"] or "").strip().lower(), (m["unit"] or "").strip()
        v = float(raw.replace(",", ""))
        whole = "." not in raw
        before = s[:m.start()].rstrip()
        if whole and not big and not unit:
            if "," not in raw and (YEARS[0] <= v <= YEARS[1] or v < SMALL) or MONTH.search(before) or re.search(r"[A-Z]\w*$", before) and "," not in raw:
                continue
        if re.match(r"\s*(a\.?m\.?|p\.?m\.?|o'clock)\b", s[m.end():], re.I):
            continue
        k = BIG.get(big, 1.0)
        step = 10.0 ** -len(raw.split(".")[1]) if not whole else 1.0 if not big and v % 10 else 10.0 ** (len(str(int(v))) - len(str(int(v)).rstrip("0"))) if v and not big else 1.0
        out.append((v * k, step * k, m.group(0).strip()))
    return out


def _values(plan):
    """What the data can answer for: every value of the layers' number columns with their sum, mean and median; the counts of rows and of classes; and
    the shares, in percent, of the classes and of the values in their sum."""
    import numpy as np
    got = []
    for l in getattr(plan, "layers", None) or []:
        g = getattr(l, "gdf", None)
        if g is None or l.role == "context" or not len(g) or len(g) > MOST_ROWS:
            continue
        got.append([float(len(g))])
        counts = np.asarray([c for c in (getattr(getattr(l, "cls", None), "counts", None) or []) if c], float)
        if len(counts):
            got += [counts, 100 * counts / counts.sum(), np.cumsum(counts), 100 * np.cumsum(counts) / counts.sum()]
            got.append(np.asarray([b for b in getattr(l.cls, "breaks", None) or [] if isinstance(b, (int, float))], float))
        for c in g.columns:
            if c == g.geometry.name or str(c).startswith("_") or g[c].dtype.kind not in "iuf":
                continue
            v = g[c].to_numpy(float)
            v = v[np.isfinite(v)]
            if not len(v):
                continue
            s = float(v.sum())
            got += [v, [s, float(v.mean()), float(np.median(v)), float(v.max() - v.min())]]
            if s > 0 and v.min() >= 0:
                got.append(100 * v / s)
            if abs(v).max() <= 1.0:
                got.append(100 * v)
    return np.unique(np.concatenate([np.asarray(x, float) for x in got])) if got else np.asarray([])


def _in_other_units(v: float, step: float, said: str) -> list[tuple[float, float]]:
    """The measure as its data may hold it: "15.6 km" was a column of metres, 15,556."""
    unit = re.sub(r"^[\d.,\s]+|thousand|million|billion", "", said, flags=re.I).strip().lower()
    return [(v * k, step * k) for k in OTHER_UNITS.get(unit, ())]


def unbacked(plan, texts) -> list[str]:
    import numpy as np
    said = [(v, step, w) for t in texts for v, step, w in numbers(t)]
    if not said:
        return []
    have = _values(plan)
    if not len(have):
        return []
    out = []
    for v, step, w in said:
        ways = [(v, step), *_in_other_units(v, step, w)]
        if not any(np.diff(np.searchsorted(have, [a - 0.5 * s * 1.001, a + 0.5 * s * 1.001]))[0] > 0 for a, s in ways) and w not in out:
            out.append(w)
    return out


def of_plan(plan) -> list[str]:
    """The numbers of the map's own words that its data does not give: title, subtitle, message and callouts."""
    spec = getattr(plan, "spec", None) or {}
    els = spec.get("elements") or {}
    calls = els.get("callouts") if isinstance(els.get("callouts"), dict) else {}
    texts = [*titles(spec), spec.get("message"), *(c.get("text") for c in calls.get("items") or [] if isinstance(c, dict))]
    return unbacked(plan, [t for t in texts if t])
