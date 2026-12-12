#!/usr/bin/env python3
"""geoboundaries: one country's ADM1 or ADM2 boundaries from the geoBoundaries gbOpen release (1.5.0, R3-LIB).

    ref_fetch.py fetch ref.boundary.world.country.geoboundaries --variant nga --level adm1
    geoboundaries.py fetch NGA ADM1 [--refresh]          the same, from this script
    geoboundaries.py info  NGA ADM2                      the API record (source, licence, year, unit count); nothing is downloaded

Rules:
- Only gbOpen. The API record's `boundaryLicense` is read for every country and level, and only CC BY 4.0 or a more open licence (CC0, public
  domain, the ODC Public Domain Dedication) or the ODbL is used; anything else is refused with the licence named, before the boundaries are downloaded.
- 5.20.0 (run day 2, item 1; decided 2026-12-01): an ODbL country (gbOpen holds some) is taken and treated like OpenStreetMap: credited with the
  ODbL line, its record's licence is `ODbL-1.0`, so the build's provenance carries it and a web page or data export that carries its features gets
  the share-alike notice (MAP-LIC-016, LICENSE-SHARE-ALIKE.txt). A print map is a Produced Work: the credit only.
- Every request goes through SafeHTTP. The GeoJSON link the API gives is a github.com file stored with Git LFS; where github.com refuses the
  request (the cloud workspace), the same file is read from media.githubusercontent.com, GitHub's host for LFS content.
- The boundaries are cached as GeoParquet in the library cache with a record beside them: source, licence, year, the commit in the link, SHA-256.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

API = "https://www.geoboundaries.org/api/current/gbOpen/{iso3}/{adm}/"
LEVELS = ("ADM0", "ADM1", "ADM2", "ADM3", "ADM4")
# 5.21.4 (run day 6, item 16): the national open government licences that ask only for attribution, as CC BY 4.0 does: the UK's Open
# Government Licence v3.0 (geoBoundaries GBR ADM2 was refused for a locator), Canada's OGL, France's Licence Ouverte 2.0 (Etalab), Germany's
# Datenlizenz Deutschland Namensnennung 2.0
OPEN = re.compile(r"(?i)\bCC0\b|public domain|creative commons attribution 4\.0|\bCC[ -]BY[ -]4\.0\b|open data commons public domain|\bPDDL\b"
                  r"|open government licen[cs]e(?:\s*v?(?:ersion)?\s*3(?:\.0)?|\s*-\s*canada)|\bOGL[ -]?(?:UK[ -]?)?v?3(?:\.0)?\b"
                  r"|licence ouverte(?:\s*/\s*open licen[cs]e)?\s*(?:v(?:ersion)?\s*)?2(?:\.0)?|etalab[ -]2\.0|dl-de/by-2-0|datenlizenz deutschland.{0,12}namensnennung")
ODBL = re.compile(r"(?i)\bODbL\b|open database licen[cs]e")      # 5.20.0 (run day 2, item 1): share-alike, taken like OSM
ODBL_NAME = "ODbL-1.0"
ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
GH_RAW = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/raw/([0-9a-f]{6,40})/(.+)$")
MAX_BYTES = 150_000_000


class GBError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_SERVICE, rule: str | None = None):
        super().__init__(message)
        self.code, self.rule = code, rule


def _http(http=None):
    if http is not None:
        return http
    import ogc_http
    return ogc_http.SafeHTTP(limits={"timeout_s": 90, "max_bytes": MAX_BYTES})


def _norm(iso3: str, level: str) -> tuple[str, str]:
    iso3 = str(iso3 or "").strip().upper()
    lv = str(level or "ADM1").strip().upper().replace("ADMIN", "ADM")
    if not re.match(r"^[A-Z]{3}$", iso3):
        raise GBError(f"'{iso3}' is not an ISO 3166-1 alpha-3 code (NGA, GRC, JPN)", gc.EXIT_USAGE)
    if lv not in LEVELS:
        raise GBError(f"level '{level}' is not one of {', '.join(LEVELS)}", gc.EXIT_USAGE)
    return iso3, lv


def info(iso3: str, level: str = "ADM1", *, http=None) -> dict:
    iso3, lv = _norm(iso3, level)
    r = _http(http).get(API.format(iso3=iso3, adm=lv), max_bytes=2_000_000)
    if r.status != 200:
        raise GBError(f"geoBoundaries has no gbOpen {lv} for {iso3} (HTTP {r.status})")
    d = json.loads(r.content)
    d = d[0] if isinstance(d, list) else d
    keep = ("boundaryID", "boundaryName", "boundaryISO", "boundaryType", "boundaryCanonical", "boundaryYearRepresented", "boundarySource",
            "boundaryLicense", "licenseDetail", "licenseSource", "boundarySourceURL", "admUnitCount", "gjDownloadURL", "simplifiedGeometryGeoJSON",
            "tjDownloadURL")
    return {k: d.get(k) for k in keep if k in d}


def licence_ok(rec: dict) -> bool:
    lic = str(rec.get("boundaryLicense") or "")
    return bool(OPEN.search(lic) or ODBL.search(lic))


def share_alike(rec: dict) -> bool:
    """5.20.0 (run day 2, item 1): the record's licence is the ODbL (share-alike, like OSM)."""
    return bool(ODBL.search(str(rec.get("boundaryLicense") or rec.get("licence") or "")))


def credit(meta: dict) -> str:
    """The credit line: the country's source and licence; an ODbL country names the ODbL as OSM's credit does."""
    if share_alike(meta):
        return f"Boundaries: geoBoundaries (geoboundaries.org), {meta.get('boundarySource')}, under the Open Database License (ODbL 1.0)."
    return f"Boundaries: geoBoundaries (geoboundaries.org), {meta.get('boundarySource')}, {meta.get('boundaryLicense')}."


def layer_terms(entry: dict, variant) -> dict | None:
    """5.20.0 (run day 2, item 1): the licence and credit of one cached country and level, from the record beside it, for the build's provenance
    (map_plan.layer_provenance): {license, attribution, license_url?}, or None without a record. The entry's class (attribution) stays the
    default; an ODbL country's record says ODbL-1.0, so the terms register treats it as share-alike (MAP-LIC-016) as it does OSM."""
    import ref_fetch as rf
    v = variant[0] if isinstance(variant, (list, tuple)) and variant else variant
    p = rf.cached_path(entry, None if v is None else str(v))
    rp = p.with_suffix(".json") if p is not None else None
    if rp is None or not rp.is_file():
        return None
    try:
        rec = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sa = bool(rec.get("share_alike")) or share_alike(rec)
    out = {"license": ODBL_NAME if sa else rec.get("licence"), "attribution": rec.get("attribution_text"), "license_url": ODBL_URL if sa else None}
    return {k: x for k, x in out.items() if x}


def media_url(url: str) -> str | None:
    m = GH_RAW.match(url or "")
    return f"https://media.githubusercontent.com/media/{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(4)}" if m else None


def _download(url: str, http) -> tuple[bytes, str]:
    """The GeoJSON bytes and the URL they came from: github.com first, GitHub's LFS host when github.com refuses or answers an LFS pointer."""
    tried = []
    for u in [url, media_url(url)]:
        if not u:
            continue
        try:
            r = http.get(u, max_bytes=MAX_BYTES)
        except Exception as ex:  # noqa: BLE001 - a refused host is tried on the other
            tried.append(f"{u.split('/')[2]}: {type(ex).__name__} {str(ex)[:120]}")
            continue
        if r.status == 200 and r.content[:200].lstrip().startswith(b"{"):
            return r.content, u
        tried.append(f"{u.split('/')[2]}: HTTP {r.status}" + (" (a Git LFS pointer)" if r.content.startswith(b"version https://git-lfs") else ""))
    raise GBError("the geoBoundaries file could not be read (" + "; ".join(tried) + ")")


def _download_topo(url: str, http) -> tuple[bytes, str]:
    try:
        r = http.get(url, max_bytes=MAX_BYTES)
    except Exception as ex:  # noqa: BLE001
        raise GBError(f"{url.split('/')[2]}: {type(ex).__name__} {str(ex)[:120]}") from None
    if r.status == 200 and r.content[:200].lstrip().startswith(b"{"):
        return r.content, url
    raise GBError(f"{url.split('/')[2]}: HTTP {r.status}")


def cache_path(entry_id: str, iso3: str, lv: str) -> Path:
    import ref_fetch as rf
    return rf.cache_dir() / rf.cache_name(entry_id, f"{iso3.lower()}-{lv.lower()}")


def fetch(iso3: str, level: str = "ADM1", *, entry_id: str = "ref.boundary.world.country.geoboundaries", http=None, refresh: bool = False,
          simplified: bool = False) -> dict:
    import geopandas as gpd
    iso3, lv = _norm(iso3, level)
    out = cache_path(entry_id, iso3, lv)
    rec_p = out.with_suffix(".json")
    if out.is_file() and rec_p.is_file() and not refresh:
        rec = json.loads(rec_p.read_text(encoding="utf-8"))
        return {"id": entry_id, "variant": iso3.lower(), "level": lv, "path": str(out), "record": str(rec_p), "cached": True,
                "licence": rec.get("licence"), "features": rec.get("features"),
                **({"generalised": True, "note": rec.get("generalised_note")} if rec.get("generalised") else {})}
    h = _http(http)
    meta = info(iso3, lv, http=h)
    if not licence_ok(meta):
        raise GBError(f"geoBoundaries {iso3} {lv} is under '{meta.get('boundaryLicense')}', which is not CC BY 4.0 or more open, nor the ODbL; it is not used "
                      "(gbOpen, licence read from the API record)", gc.EXIT_REFUSED)
    url = meta.get("simplifiedGeometryGeoJSON" if simplified else "gjDownloadURL") or meta.get("gjDownloadURL")
    try:
        data, got_from = _download(url, h)
        ext = ".geojson.part"
    except GBError as ex:
        # 5.23.4 (run day 10, item 30): Australia's ADM2 GeoJSON is 157 MB, over the cap, and the API no longer lists a simplified
        # file; the same boundaries as TopoJSON (21 MB, which GDAL reads) are taken instead, and the refusal names the reason
        tj = meta.get("tjDownloadURL")
        if not tj:
            raise
        try:
            data, got_from = _download_topo(tj, h)
        except GBError as ex2:
            raise GBError(f"{ex}; and the TopoJSON: {ex2}") from None
        url, ext = tj, ".topojson.part"
    tmp = out.with_suffix(ext)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    try:
        g = gpd.read_file(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    g = g.set_crs("EPSG:4326", allow_override=True) if g.crs is None else g.to_crs("EPSG:4326")
    g.to_parquet(out)
    commit = (GH_RAW.match(url or "") or [None, None, None, None])[3] if GH_RAW.match(url or "") else None
    rec = {"source": "geoBoundaries gbOpen", "iso3": iso3, "level": lv, "api": API.format(iso3=iso3, adm=lv), "url": url, "read_from": got_from,
           "commit": commit, "licence": meta.get("boundaryLicense"), "licence_source": meta.get("licenseSource"), "boundary_source": meta.get("boundarySource"),
           "year": meta.get("boundaryYearRepresented"), "units_stated": meta.get("admUnitCount"), "features": len(g), "bytes": len(data),
           "sha256": hashlib.sha256(data).hexdigest(), "retrieved_at": dt.date.today().isoformat(),
           "share_alike": share_alike(meta), "attribution_text": credit(meta)}
    if rec["share_alike"]:                          # 5.20.0 (run day 2, item 1): what an ODbL country asks, said where the record is read
        rec.update(license_name=ODBL_NAME, license_url=ODBL_URL, share_alike_note=(
            "ODbL: a rendered map is a Produced Work (the credit is required); a web page or data export that carries these features passes the "
            "database on under the ODbL, with the notice LICENSE-SHARE-ALIKE.txt (MAP-LIC-016), as OpenStreetMap data does"))
    topo_note = None
    if ext.startswith(".topojson"):
        # 5.24.2 (run 10, item 30.9): the TopoJSON stand-in is quantised and generalised (the ACT came out a four-point shape); said in the
        # record, the answer and the layer's method note, so the map's source note and the person know the outlines are not the full file's
        topo_note = (f"geoBoundaries {iso3} {lv} read from its TopoJSON (the GeoJSON is over the download cap): the outlines are generalised, "
                     "so small areas are drawn with few points; for full detail fetch the GeoJSON elsewhere and add it as a file")
        rec.update(generalised=True, generalised_note=topo_note, method_note="Boundaries generalised (geoBoundaries TopoJSON): small areas drawn with few points")
    rec_p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    notes_ = [x for x in (rec.get("share_alike_note"), topo_note) if x]
    return {"id": entry_id, "variant": iso3.lower(), "level": lv, "path": str(out), "record": str(rec_p), "cached": False,
            "licence": rec["licence"], "features": len(g), **({"share_alike": True} if rec["share_alike"] else {}),
            **({"generalised": True} if topo_note else {}), **({"note": " ".join(notes_)} if notes_ else {})}


def from_library(entry: dict, params: dict, *, refresh: bool = False, http=None, store=None) -> dict:
    """ref_fetch's hook (`delivery.tool: geoboundaries`): variant = the ISO 3166-1 alpha-3 code (nga), level = adm1 or adm2."""
    p = params or {}
    v = str(p.get("state") or p.get("iso3") or "")
    if len(v) == 2:                                  # an alpha-2 code: the table's alpha-3
        import geo_locale as gl
        v = (gl.country(v) or {}).get("iso3") or v
    return fetch(v, p.get("level") or "ADM1", entry_id=entry["id"], http=http, refresh=refresh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("fetch", "info"))
    ap.add_argument("iso3")
    ap.add_argument("level", nargs="?", default="ADM1")
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = info(a.iso3, a.level) if a.cmd == "info" else fetch(a.iso3, a.level, refresh=a.refresh)
        print(json.dumps(r, indent=2))
        return gc.EXIT_OK
    except GBError as ex:
        print(f"geoboundaries: {ex}", file=sys.stderr)
        return ex.code


if __name__ == "__main__":
    sys.exit(main())
