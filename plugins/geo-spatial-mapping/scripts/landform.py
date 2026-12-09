#!/usr/bin/env python3
"""landform: a peak, a volcano, a range or another named landform as a map's region (5.22.0, run day 5, item 14).

"Mount Fuji, Japan" was MAP-REG-001: the region gazetteer knows areas, GeoNames' cities file knows towns, and nothing knew a mountain.
GeoNames' per-country dump (download.geonames.org/export/dump/<CC>.zip, CC BY 4.0, the same 19 tab-delimited columns as cities15000)
holds every named feature of the country; its class T features are the mountains, hills, rocks, valleys and volcanoes. The dump of the
country named after the comma is read once and kept in the library cache (geonames-dump/<CC>.txt, class T rows only); a peak frames the
map round its point (region.LANDFORM_BUFFER_KM), as a town without an outline does.

    find(name, country, fetch=True, opener=None) -> {name, lon, lat, elevation, code, country, source} | None
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from pathlib import Path

DUMP_URL = "https://download.geonames.org/export/dump/{cc}.zip"
SOURCE = "GeoNames (CC BY 4.0)"
COLUMNS = ("geonameid", "name", "asciiname", "alternatenames", "latitude", "longitude", "feature_class", "feature_code", "country_code", "cc2",
           "admin1_code", "admin2_code", "admin3_code", "admin4_code", "population", "elevation", "dem", "timezone", "modification_date")
# the codes a name most likely means, first: a summit or a volcano before the range, before a hill or a rock
CODE_ORDER = ("VLC", "PK", "MT", "PKS", "MTS", "HLL", "HLLS", "MSTN", "PLAT", "RDGE", "VAL", "CNYN", "GLCR", "DUNE", "DUNES")
PREFIXES = ("mount ", "mt ", "mont ", "monte ", "mount of ", "pic ", "pico ", "piz ", "cerro ", "volcan ", "volcano ", "nevado ", "puy ")
SUFFIXES = (" san", " yama", " zan", " dake", " berg", " volcano", " mountain", " peak")
LANDFORM_WORDS = ("mount", "mt", "mont", "monte", "peak", "pic", "pico", "piz", "cerro", "volcano", "volcan", "nevado", "puy", "hill",
                  "mountains", "range", "massif", "ridge", "glacier", "valley", "canyon", "plateau", "san", "yama", "dake")


class LandformError(Exception):
    pass


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def looks_like(name: str) -> bool:
    """Whether a name reads as a landform ("Mount Fuji", "Kilimanjaro" does not, so a plain name is still looked up when a country is given)."""
    return any(w in norm(name).split() for w in LANDFORM_WORDS)


def keys(name: str) -> set[str]:
    """The forms a landform's name is matched by: as written, without 'Mount'/'Mont'/'Pico' in front or '-san'/'-yama' behind."""
    n = norm(name)
    out = {n}
    for p in PREFIXES:
        if n.startswith(p):
            out.add(n[len(p):].strip())
    for s_ in SUFFIXES:
        for k in list(out):
            if k.endswith(s_):
                out.add(k[: -len(s_)].strip())
    return {k for k in out if k}


def _cache_file(cc: str) -> Path:
    import ref_fetch
    return Path(ref_fetch.cache_dir()) / "geonames-dump" / f"{cc.upper()}.txt"


def _download(cc: str, opener=None) -> bytes:
    """The country's dump, by ref_fetch's HTTPS download (a test passes `opener(url) -> bytes`)."""
    url = DUMP_URL.format(cc=cc.upper())
    if opener is not None:
        return opener(url)
    import os
    import tempfile
    if os.environ.get("GMAP_OFFLINE") == "1":
        raise LandformError("GMAP_OFFLINE is set, so the GeoNames dump cannot be read here")
    import ref_fetch
    with tempfile.TemporaryDirectory() as td:
        dest = Path(td) / f"{cc.upper()}.zip"
        try:
            ref_fetch.download(url, dest)
        except Exception as ex:  # noqa: BLE001
            raise LandformError(str(ex)) from None
        return dest.read_bytes()


def rows(cc: str, *, fetch: bool = True, opener=None) -> list[list[str]]:
    """The class T rows of the country's dump (kept once in the cache)."""
    p = _cache_file(cc)
    if not p.is_file():
        if not fetch:
            return []
        raw = _download(cc, opener)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            member = next((m for m in z.namelist() if m.upper() == f"{cc.upper()}.TXT"), None)
            if member is None:
                raise LandformError(f"the GeoNames dump for {cc} holds no {cc.upper()}.txt")
            text = z.read(member).decode("utf-8", "replace")
        keep = [ln for ln in text.splitlines() if ln.count("\t") >= 18 and ln.split("\t")[6] == "T"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(keep) + "\n", encoding="utf-8")
    return [ln.split("\t") for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1e9


def find(name: str, country: str, *, fetch: bool = True, opener=None) -> dict | None:
    """The landform `name` in `country` (ISO 3166-1 alpha-2), or None. Several of that name: the most likely kind (CODE_ORDER), then the
    highest."""
    if not country or not re.fullmatch(r"[A-Za-z]{2}", str(country)):
        return None
    want = keys(name)
    hits = []
    for r in rows(country, fetch=fetch, opener=opener):
        if len(r) < 19:
            continue
        names = {norm(r[1]), norm(r[2])} | {norm(x) for x in r[3].split(",") if x}
        forms = set().union(*(keys(x) for x in names if x)) if names else set()
        if want & forms:
            hits.append(r)
    if not hits:
        return None

    def order(r):
        code = r[7]
        return (CODE_ORDER.index(code) if code in CODE_ORDER else len(CODE_ORDER), -max(_num(r[15]), _num(r[16])))
    r = sorted(hits, key=order)[0]
    elev = max(_num(r[15]), _num(r[16]))
    return {"name": r[1], "lon": float(r[5]), "lat": float(r[4]), "elevation": elev if elev > -1e8 else None, "code": r[7], "country": r[8],
            "source": SOURCE}
