"""reader_words: a data column's name in a reader's words, and the unit it is measured in (5.23.0, cold reads of the golden jobs, fixkeys 3).

The cold reads of the map types found column names drawn as they are in the file: "mhz 600" for the 600 MHz band, "h00" for midnight,
"Measured points (on_air)", an RMSE with no unit. These helpers turn a column name into the words a key shows, and read the unit a column
is measured in from its name when the spec names none:

    label(field)            "mhz_600" -> "600 MHz", "h18" -> "18:00", "on_air" -> "on air", "temp_c" -> "temp"
    unit_for(field)         "rsrp" -> "dBm", "temp_c" -> "°C", "mhz_600" -> "MHz", "rain_mm" -> "mm"; None when the name says nothing
    family_title(fields)    the parts' common kind for a chart's key title: hours -> "Hour of day", bands in MHz -> "Band (MHz)"
    common_unit(fields)     the unit every field shares, or None

Nothing here is specific to one country: units are SI or the measure's own (dBm for received power), and an explicit unit always wins.
"""
from __future__ import annotations

import re

# (pattern on the lower-case column name, unit). The first match wins; a measure's own unit before a generic suffix.
UNIT_HINTS: tuple[tuple[str, str], ...] = (
    (r"(^|_)(rsrp|rscp|rssi|dbm|rx_?power|tx_?power|signal_?dbm)(_|$)", "dBm"),
    (r"(^|_)(rsrq|sinr|snr|db)(_|$)", "dB"),
    (r"(^|_)(temp|temperature|t)_?c(_|$)|celsius|(^|_)degc(_|$)", "°C"),
    (r"(^|_)(temp|temperature|t)_?f(_|$)|fahrenheit|(^|_)degf(_|$)", "°F"),
    (r"(^|_)ghz(_|$)|ghz_?\d|\d_?ghz", "GHz"),
    (r"(^|_)mhz(_|$)|mhz_?\d|\d_?mhz", "MHz"),
    (r"(^|_)(mbps|mbit)(_|$)", "Mbps"),
    (r"(^|_)(gbps)(_|$)", "Gbps"),
    (r"(^|_)(pct|percent|share_pct)(_|$)", "%"),
    (r"(^|_)(kmh|kph|km_h)(_|$)", "km/h"),
    (r"(^|_)mph(_|$)", "mph"),
    (r"(^|_)(m_?s|mps)(_|$)", "m/s"),
    (r"(^|_)(km2|sqkm|sq_km)(_|$)", "km²"),
    (r"(^|_)(mi2|sqmi|sq_mi|square_miles)(_|$)", "sq mi"),
    (r"(^|_)mm(_|$)", "mm"),
    (r"(^|_)cm(_|$)", "cm"),
    (r"(^|_)km(_|$)", "km"),
    (r"(^|_)(hpa|mbar)(_|$)", "hPa"),
    (r"(^|_)(ppm)(_|$)", "ppm"),
    (r"(^|_)(ugm3|ug_m3)(_|$)", "µg/m³"),
    (r"(^|_)(elev|elevation|height|alt|altitude)_?m(_|$)", "m"),
    (r"(^|_)(tonnes|tons|t)(_|$)", "t"),
    (r"(^|_)(kwh)(_|$)", "kWh"),
    (r"(^|_)(mw)(_|$)", "MW"),
)
HOUR = re.compile(r"^(?:h|hr|hour|hour_)_?(\d{1,2})(?:00)?$", re.I)
MONTH_NUM = re.compile(r"^(?:m|mon|month)_?(\d{1,2})$", re.I)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
# 5.25.13 (run 20, issue 59-13): month columns named by the month ("jun_mm", "july") keyed "jun"; they key as the month
MONTH_WORD = re.compile(r"^(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*(?:_[a-z0-9]+)?$", re.I)
_MON3 = [m[:3].lower() for m in MONTHS]


def month_of(field: str) -> str | None:
    """The month a column is named by ("jun_mm", "July", "sep_total") or None. The word must be the month's start, three letters or the whole name."""
    m = MONTH_WORD.match(str(field or "").strip())
    if not m:
        return None
    head = re.split(r"_", str(field).strip())[0].lower()
    i = _MON3.index(m.group(1)[:3].lower())
    return MONTHS[i] if head in (MONTHS[i].lower(), MONTHS[i][:3].lower(), "sept" if i == 8 else MONTHS[i][:3].lower()) else None
NUMBER_UNIT = re.compile(r"^(?:(mhz|ghz|mbps|mm|km|m|pct)_?(\d+(?:[._]\d+)?)|(\d+(?:[._]\d+)?)_?(mhz|ghz|mbps|mm|km|m|pct))$", re.I)
UNIT_WORDS = {"mhz": "MHz", "ghz": "GHz", "mbps": "Mbps", "mm": "mm", "km": "km", "m": "m", "pct": "%"}
# a unit suffix dropped from a label when the unit is said elsewhere (the key's title, the note)
UNIT_SUFFIX = re.compile(r"[_ ](sq_?mi|sq_?km|mi2|km2|c|f|degc|degf|mm|cm|km|m|pct|dbm|db|mhz|ghz|kmh|kph|mph|ms|hpa|ppm)$", re.I)
SQUARE_UNITS = {"mi": "sq mi", "miles": "sq mi", "km": "km²", "m": "m²", "ft": "sq ft", "feet": "sq ft"}


def square_unit(column: str) -> tuple[str, str | None]:
    """(a column's name without the square unit it ends in, that unit): a unit of two words is one unit ("area_sq_mi")."""
    m = re.search(r"(?i)(?<=[a-z0-9])[_\s](sq|square)[_\s](mi|miles|km|m|ft|feet)$", column)
    return (column[:m.start()], SQUARE_UNITS[m.group(2).lower()]) if m else (column, None)


# short names written out, and measures that are acronyms
WORDS = {"temp": "temperature", "pop": "population", "elev": "elevation", "alt": "altitude", "precip": "precipitation", "hh": "households",
         "rsrp": "RSRP", "rsrq": "RSRQ", "sinr": "SINR", "snr": "SNR", "rssi": "RSSI", "rscp": "RSCP", "pm25": "PM2.5", "pm10": "PM10",
         "no2": "NO₂", "co2": "CO₂", "aqi": "AQI"}
TIME_NAME = re.compile(r"(date|time|on_?air|launch|opened|_at$|year)", re.I)


def unit_for(field: str | None) -> str | None:
    """The unit a column is measured in, read from its name; None when the name says nothing."""
    if not field:
        return None
    low = str(field).strip().lower()
    for rx, u in UNIT_HINTS:
        if re.search(rx, low):
            return u
    return None


def common_unit(fields) -> str | None:
    us = {unit_for(f) for f in fields or []}
    return next(iter(us)) if len(us) == 1 and None not in us else None


def label(field: str | None) -> str:
    """A column name as a key shows it: "mhz_600" -> "600 MHz", "h18" -> "18:00", "m03" -> "March", "on_air" -> "on air"; a name that is
    already words ("Band 66", "North") is kept."""
    f = str(field or "").strip()
    if not f:
        return f
    m = HOUR.match(f)
    if m and 0 <= int(m.group(1)) <= 24:
        return f"{int(m.group(1)):02d}:00"
    m = MONTH_NUM.match(f)
    if m and 1 <= int(m.group(1)) <= 12:
        return MONTHS[int(m.group(1)) - 1]
    mo = month_of(f)
    if mo:
        return mo
    m = NUMBER_UNIT.match(f)
    if m:
        unit, num = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        num = num.replace("_", ".")
        u = UNIT_WORDS[unit.lower()]
        return f"{num}{u}" if u == "%" else f"{num} {u}"
    if " " in f or ("_" not in f and "-" not in f and not f.islower()):
        return f                                          # words already, or a name with capitals the person chose
    w = UNIT_SUFFIX.sub("", f) if unit_for(f) else f
    w = " ".join(WORDS.get(x.lower(), x) for x in w.replace("_", " ").replace("-", " ").split())
    return w.strip() or f.replace("_", " ")


FILE_DATE = re.compile(r"(\d{1,2})-([A-Za-z]{3})-(\d{2}|\d{4})(?:[ T](\d\d:\d\d)(?::\d\d(?:\.\d+)?)?)?")
SMALL_WORDS = {"of", "the", "and", "at", "in", "on", "de", "la", "du", "des", "le"}


def plain(values: list) -> list:
    """A text column as a reader writes it: a file's own dates (05-MAY-01 19:15:00) with the whole year, and names a file keeps in capitals
    (CORDELL) in ordinary letters. A column is changed as a whole or not at all, and one of codes keeps its capitals."""
    said = [str(v).strip() for v in values if isinstance(v, str) and v.strip()]
    if not said:
        return values
    if all(FILE_DATE.fullmatch(v) and month_of(FILE_DATE.fullmatch(v).group(2)) for v in said):
        return [_whole_date(v) if isinstance(v, str) and v.strip() else v for v in values]
    words = [w for v in said for w in re.findall(r"[^\W\d_]+", v)]
    letters = [v for v in said if re.search(r"[^\W\d_]", v)]
    names = letters and all(v == v.upper() for v in letters) and not any(re.search(r"\d", v) for v in said)
    if names and sum(len(w) > 4 for w in words) >= len(said) / 2:
        return [_ordinary(v) if isinstance(v, str) else v for v in values]
    return values


def _whole_date(v: str) -> str:
    import datetime as dt
    day, mon, year, clock = FILE_DATE.fullmatch(v.strip()).groups()
    y = int(year)
    if len(year) == 2:
        y += 2000 if y <= dt.date.today().year % 100 else 1900
    n = next(i for i, m in enumerate(MONTHS, 1) if m[:3].lower() == mon.lower())
    return f"{y:04d}-{n:02d}-{int(day):02d}" + (f" {clock}" if clock and clock != "00:00" else "")


def _ordinary(v: str) -> str:
    def word(m):
        w = m.group().lower()
        if m.start() and w in SMALL_WORDS:
            return w
        return "Mc" + w[2:].capitalize() if w.startswith("mc") and len(w) > 4 else w.capitalize()
    return re.sub(r"[^\W\d_]+(?:['’][^\W\d_]+)?", word, v)


def date_label(field: str | None) -> str:
    """A date column as words: "on_air" -> "on-air date", "launched" -> "launched date" is avoided ("launch date" stays)."""
    w = label(field)
    if not re.search(r"\b(date|time|day|year|month)\b", w, re.I):
        w = w.replace(" ", "-") + " date"
    return w


def family_title(fields) -> str | None:
    """The kind of thing a chart's parts are, for the key's title: every field an hour -> "Hour of day", a month -> "Month", a number in
    one unit -> "Band (MHz)" for frequencies, else "<unit>"; None when the fields say nothing in common."""
    fs = [str(f) for f in fields or []]
    if not fs:
        return None
    if all(HOUR.match(f) for f in fs):
        return "Hour of day"
    if all(MONTH_NUM.match(f) or month_of(f) for f in fs):
        u = common_unit(fs) if all(month_of(f) for f in fs) else None
        return f"Month ({u})" if u else "Month"
    if all(NUMBER_UNIT.match(f) for f in fs):
        u = common_unit(fs) or ""
        if u in ("MHz", "GHz"):
            return f"Band ({u})"
        return f"Part ({u})" if u else None
    return None


def with_unit(text: str, unit: str | None) -> str:
    """'Total' + 'MHz' -> 'Total (MHz)'; unchanged when the unit is missing or already in the text."""
    if not unit or unit.lower() in str(text).lower():
        return text
    return f"{text} ({unit})"


def singular(word: str) -> str:
    """An English plural in the singular: "events" -> "event", "countries" -> "country", "crossings" -> "crossing", "losses" -> "loss"."""
    low = word.lower()
    if low.endswith("ies") and len(low) > 4:
        return word[:-3] + "y"
    if low.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]
    return word[:-1] if low.endswith("s") and not low.endswith(("ss", "us", "is")) else word
