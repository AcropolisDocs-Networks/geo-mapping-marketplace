#!/usr/bin/env python3
"""ref_fetch: bring a `fetch`-mode library entry into the local cache so a map can use it (spec 9.3.2 delivery modes).

    ref_fetch.py fetch ENTRY_ID [--variant 04] [--refresh]    download, verify the hash when the entry states one, convert to GeoParquet
    ref_fetch.py status ENTRY_ID [--variant 04]               where the cached copy is, or that there is none

Only the URL written in the entry is ever fetched, only over HTTPS, and only for an entry that is `active` (draft, blocked and
retired entries are refused). The cache is `.geo-mapping/cache/library/`; it is never part of a build artifact. No keys are sent.

The download is read as what it is: a zipped shapefile (or a zip holding several, a GeoJSON, a GeoPackage or a CSV), a GeoJSON or
TopoJSON, a GeoPackage, a CSV, a FlatGeobuf, a KML/KMZ or a Parquet file. The first bytes decide; the entry's `delivery.format`, the
URL's extension and the response's Content-Type are checked against them and a disagreement is reported, never acted on quietly.

M13: a gzip file (`.csv.gz`, `.geojson.gz`) is decompressed (at most MAX_DECOMPRESSED) and read as what it holds. A file whose layout the
entry declares is read by that declaration, not by guessing: `delivery.header: false` with `delivery.columns` (the names, in order) and
`delivery.delimiter` (`"\\t"`, `","`, `"|"`) for header-less text such as the GeoNames dump, alone or inside a zip (`delivery.member` names the
file when the zip holds several); `delivery.geometry_columns` (`{lon: X, lat: Y}`, `{wkt: COL}` or `{wkb: COL}`, CRS `delivery.geometry_crs`,
default EPSG:4326) for a CSV with several coordinate pairs or a plain Parquet without GeoParquet metadata. A row without coordinates keeps
its attributes and has no geometry. `delivery.rolling: true` says the publisher rewrites the file in place (GeoNames, daily): the recorded
hash and count are those verified on `url_verified_on`, and a fetch that differs is used, with the difference reported (the count within
`delivery.features_tolerance_pct`, default 5).

    ref_fetch.py read ENTRY_ID FILE [--out OUT] [--bbox=W,S,E,N]   read a file you supplied by the entry's declared layout (Ookla's WKT
                                                                   tiles: `delivery.quadkey_column` lets a box skip the rest of the world)
                 [--placetype region]                              1.17.0: a Who's On First SQLite database (`delivery.layout: wof-sqlite`)

0.6.0 (credentials spec §7.2, §10): an entry that needs a key says so in `delivery.requires_credential` (name, kind, host, how it is sent, how
the service says no). Its request text carries no key and no variable. The fetch resolves `cred:NAME` from the person's own credential folder
in this process (host-side in the MCP server's `ref_fetch` tool; in-process with the folder connected as the fallback), adds the key at send
time, follows no redirect, and stops on the first rejection (MAP-CRED-008). Without a registered credential it stops with "run map-credentials
add NAME" (MAP-CRED-013). A `service`-mode entry with a REST JSON request (the Census Data API) is fetched once and cached as a table:

    ref_fetch.py plan  ENTRY_ID [--variant 04] [--level tract]     the run card: the request with key=***, the credential name and host
    ref_fetch.py fetch ENTRY_ID [--variant 04] [--level tract]     the table, cached as Parquet with a GEOID column, and a record beside it
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_result  # noqa: E402
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402

MAX_BYTES = 400 * 1024 * 1024
MAX_DECOMPRESSED = 1024 * 1024 * 1024     # a gzip or zip member is read up to 1 GB uncompressed (decompression-bomb guard)
UA = "geo-mapping-plugin/0.1 (reference-library fetch)"
VARIANT = re.compile(r"^[0-9a-z]{1,8}$")
DELIMITERS = {"\\t": "\t", "tab": "\t", "\t": "\t", ",": ",", "comma": ",", "|": "|", "pipe": "|", ";": ";", "semicolon": ";"}
TEXT_MEMBERS = (".txt", ".csv", ".tsv", ".tab", ".dat")


class FetchError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME, rule: str | None = None):
        super().__init__(message)
        self.code = code
        self.rule = rule


def source_words(entry: dict | None) -> str:
    """A library entry as the source line names it: its publisher and its product ("US Census Bureau, American Community Survey 5-Year Estimates
    2020-2024"), the publisher once ("GEBCO 2026 Grid"). An entry's title is the catalogue's name for it ("any table by variable (Census Data
    API or Summary File)", "... as of a date"): no reader is shown it."""
    from display import parties
    e = entry or {}
    s = e.get("source") or {}
    pub, product = str(s.get("publisher") or "").strip(), str(s.get("product") or e.get("title") or e.get("id") or "").strip()
    holder = parties.leading(pub, e.get("id"))
    said = pub.lower() in product.lower() or holder is not None and parties.says(product, holder)
    return product if said or not pub else f"{pub}, {product}".strip(", ")


def cache_dir() -> Path:
    """The library cache: in the folder a tool call named (MCP work_folder=), else the working folder (0.9.4)."""
    return gc.outputs_dir() / "cache" / "library"


def cache_name(entry_id: str, variant: str | None = None) -> str:
    # 5.25.17 (run 24, item 72): a years variant (1996-2025;EVENT_TYPE=Tornado) holds characters a file name may not
    return f"{entry_id}{'__' + re.sub(r'[^0-9A-Za-z._,-]+', '-', str(variant)) if variant else ''}.parquet"


def cached_path(entry: dict, variant: str | None = None) -> Path | None:
    """The cached file of an entry: where this call writes first, then the MapSpec's folder, the working folder and home (1.14.0)."""
    p = cache_dir() / cache_name(entry["id"], variant)
    if p.is_file():
        return p
    return gc.find_cached("cache", "library", cache_name(entry["id"], variant))


def fill_template(t: str, variant: str, entry_id: str = "") -> str:
    """4.1.0: put the variant into every named field of a url_template, whatever the field is called ({statefp}, {st},
    {variant}, {mcc}). Before, only the three state names were filled, so OpenCelliD's `{mcc}` raised a bare KeyError: 'mcc'."""
    import string
    fields = [f for _, f, _, _ in string.Formatter().parse(t) if f]
    bad = [f for f in fields if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", f)]
    if bad:
        raise FetchError(f"{entry_id}: the url_template has fields that are not plain names ({', '.join(bad)})", gc.EXIT_LINT)
    return t.format(**{f: (variant.upper() if f.isupper() else variant) for f in fields})      # 5.2.0: {ISO3} takes the code in capitals


def kind_url(entry: dict, variant: str) -> str | None:
    """The address of a variant that names more than its area: `wa-od-2024` is Washington's origin and destination file of 2024, where the entry lists its
    files by kind (delivery.variant_kinds). None for a bare area code, which the entry's own url_template reads."""
    d = entry.get("delivery") or {}
    kinds = d.get("variant_kinds")
    code, *rest = str(variant).split("-")
    if not rest or not isinstance(kinds, dict):
        return None
    year = next((x for x in rest if re.fullmatch(r"(19|20)\d\d", x)), str(d.get("default_year") or ""))
    named = [x for x in rest if x != year]
    if len(named) > 1 or named and named[0] not in kinds or not VARIANT.match(code):
        raise FetchError(f"{entry['id']}: '{variant}' is not one of its files; a variant is the area's code, then {' or '.join(kinds)}, then a year "
                         f"({code}-{next(iter(kinds))}-{year})", gc.EXIT_USAGE)
    return fill_template(str(kinds[named[0] if named else next(iter(kinds))]).replace("{year}", year), code, entry["id"])


def split_variant(entry: dict, variant: str | None) -> tuple[str | None, str | None]:
    """5.2.0: (code, level) of a variant. An entry kept as one file a country with a layer for each admin level (delivery.layer_template)
    takes `ken-adm1`: the code names the file, the level the layer; with no level the entry's default_level is read."""
    d = entry.get("delivery") or {}
    if not variant or not d.get("layer_template"):
        return variant, None
    code, _, lvl = str(variant).partition("-")
    return code, (lvl or str(d.get("default_level") or "adm1"))


def normalise_variant(entry: dict, variant: str | None, level: str | None) -> tuple[str | None, str | None]:
    """5.25.10 (run day 18, 52-4): a country code in capitals (FRA) is the same code as fra, and an entry kept as one file a country with a
    layer per admin level (GADM) takes the level as --level 4 or adm4 too: it becomes the variant's level (fra-adm4)."""
    d = entry.get("delivery") or {}
    v = str(variant).strip() if variant else None
    if v and (d.get("url_template") or d.get("layer_template")) and not isinstance(d.get("files"), dict):
        v = v.lower()
    if v and level and d.get("layer_template") and "-" not in v:
        n = re.sub(r"\D", "", str(level))
        if n:
            return f"{v}-adm{int(n)}", None
    if v and re.match(r"\d+(-|$)", v) and "{st}" in str(d.get("url_template")):
        # an address that spells an area by its letters: the code its country's files number it by is turned into them (04 is az)
        import country_profile as cp
        import resolve_needs
        lands = [c for g in resolve_needs.tagged(entry)["geography"] for c in [cp.iso2(g)] if c]
        area, dash, rest = v.partition("-")
        v = next((a.split("-")[1].lower() for a in [cp.area_of(c, area) for c in lands] if a), area) + dash + rest
    return v, level


def layer_for(entry: dict, variant: str | None) -> str | None:
    d = entry.get("delivery") or {}
    code, lvl = split_variant(entry, variant)
    if not lvl:
        return d.get("layer")
    n = re.sub(r"\D", "", lvl)
    if n == "":
        raise FetchError(f"{entry['id']}: '{lvl}' is not an admin level (adm0, adm1, adm2 ...)", gc.EXIT_USAGE)
    return str(d["layer_template"]).format(n=int(n), code=code, CODE=str(code).upper())


def source_url(entry: dict, variant: str | None) -> tuple[str, bool]:
    """(url, hash_applies). The `source.file_sha256` describes the entry's main URL only, never a per-variant URL."""
    d = entry.get("delivery") or {}
    variant = split_variant(entry, variant)[0]
    if variant and isinstance(d.get("files"), dict):          # 3.7.0 (C7): named files of one entry (TeleGeography: cable, landing)
        if variant not in d["files"]:
            raise FetchError(f"{entry['id']} has the files {', '.join(d['files'])}; '{variant}' is not one", gc.EXIT_USAGE)
        return str(d["files"][variant]), False
    if variant:
        t = d.get("url_template")
        if not t:
            raise FetchError(f"{entry['id']} has no per-variant file; fetch it without --variant", gc.EXIT_USAGE)
        by_kind = kind_url(entry, variant)
        if by_kind:
            return by_kind, False
        if not VARIANT.match(variant):
            raise FetchError(f"variant '{variant}' is not a plain code such as a state FIPS (04) or an MCC (310)", gc.EXIT_USAGE)
        return fill_template(t, variant, entry["id"]), False
    if d.get("variant_required"):                              # 5.2.0: an entry published only as one file per state, county or country
        what = {"statefp": "a state's 2-digit FIPS code (04)", "county": "a county's 5-digit FIPS code (04013)", "iso3": "a country's ISO alpha-3 code (ken)",
                "year": "the year of the snapshot (1500; bc323 before Christ)"}.get(
            str(d.get("variant_key") or ""), "the code its url_template names")
        raise FetchError(f"{entry['id']} is one file per {str(d.get('variant_key') or 'variant').replace('statefp', 'state').replace('iso3', 'country')}: "
                         f"give --variant with {what} (in a MapSpec: source.variant)", gc.EXIT_USAGE)
    url = (entry.get("source") or {}).get("url")
    if not url:
        raise FetchError(f"{entry['id']} records no download URL", gc.EXIT_REFUSED)
    return url, True


def download_with_type(url: str, dest: Path, opener=None) -> tuple[str, str | None]:
    """Stream a URL to dest. Returns (sha256, content-type or None). Only HTTPS, only up to MAX_BYTES."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https":
        raise FetchError("only HTTPS downloads are allowed", gc.EXIT_REFUSED)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    h, total, ctype = hashlib.sha256(), 0, None
    open_ = opener or urllib.request.urlopen
    try:
        with open_(req, timeout=120) as r, open(dest, "wb") as f:
            headers = getattr(r, "headers", None)
            if headers is not None:
                try:
                    ctype = headers.get("Content-Type")
                except Exception:   # noqa: BLE001 - a header object without get() just gives no content type
                    ctype = None
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise FetchError(f"the download is larger than {MAX_BYTES // (1024 * 1024)} MB; stopped", gc.EXIT_REFUSED)
                h.update(chunk)
                f.write(chunk)
    except FetchError:
        raise
    except Exception as ex:   # network, TLS, HTTP errors
        if opener is None and getattr(ex, "code", None) in (401, 403):
            # 5.25.10 (run day 18, issues 52-5 and 52-18): IGN's Géoplateforme WFS answered 401 to this plain download on the PC while the
            # same GetFeature through the OGC client (its headers, its proxy handling) came back; the OGC client is tried once before failing
            try:
                return _download_ogc(url, dest)
            except Exception as ex2:  # noqa: BLE001 - both answers are said
                raise FetchError(f"could not download {u.netloc}: {ex}; through the OGC client too: {str(ex2)[:200]}", gc.EXIT_SERVICE) from None
        raise FetchError(f"could not download {u.netloc}: {ex}", gc.EXIT_SERVICE)
    return h.hexdigest(), (str(ctype) if ctype else None)


def _download_ogc(url: str, dest: Path) -> tuple[str, str | None]:
    """The download through the plugin's OGC HTTP client: (sha256, content type)."""
    import ogc_http
    r = ogc_http.SafeHTTP().download(url, dest, max_mb=MAX_BYTES // (1024 * 1024))
    if int(getattr(r, "status", 200) or 200) >= 400:
        raise FetchError(f"the service answered {r.status}", gc.EXIT_SERVICE)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    ct = (getattr(r, "headers", None) or {}).get("content-type") if isinstance(getattr(r, "headers", None), dict) else None
    return h.hexdigest(), (str(ct) if ct else getattr(r, "content_type", None))


MOJIBAKE = re.compile("[\u00c2-\u00c5\u00c9\u00ce\u00d0\u00d1][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122]")


def unmojibake(v):
    """5.24.3 (run day 12, i036.35): UTF-8 text that was decoded as Latin-1 or cp1252 ('BeogradÂ', 'MÃ©xico') back to what it says; any
    other value is returned as it is."""
    if not isinstance(v, str) or not MOJIBAKE.search(v):
        return v
    for enc in ("cp1252", "latin-1"):
        try:
            out = v.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        return out
    return v


def coarse_note(url: str) -> list[str]:
    """What the entry's own address asks the server to leave out of its outlines (maxAllowableOffset, in degrees), said with the file."""
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(str(url)).query))
    try:
        deg = float(q.get("maxAllowableOffset") or 0)
    except ValueError:
        return []
    if not deg or str(q.get("outSR", "")) not in ("4326", "4269"):
        return []
    return [f"the server simplified these outlines by up to {gk.KM_PER_DEG_LON * deg:.1g} km: a backdrop, not for areas, overlays or a close map"]


def fix_mojibake(df) -> list[str]:
    """Repair mis-decoded text in every text column of a table, in place; the names of the columns changed."""
    changed = []
    for c in df.columns:
        if c == getattr(df, "_geometry_column_name", "geometry") or str(df[c].dtype) not in ("object", "string", "str"):
            continue
        col = df[c]
        new = col.map(unmojibake)
        if not new.equals(col):
            df[c] = new
            changed.append(str(c))
    return changed


NE_MIRROR = "naturalearth.s3.amazonaws.com"


def mirror_of(url: str) -> str | None:
    """5.24.3 (run day 12, i036.34): Natural Earth's own mirror of a naciscdn.org file (naciscdn.org/naturalearth/10m/cultural/X.zip is
    naturalearth.s3.amazonaws.com/10m_cultural/X.zip); None for any other address."""
    m = re.match(r"https://(?:www\.)?naciscdn\.org/naturalearth/(10m|50m|110m)/(cultural|physical|raster)/([^/?#]+)$", str(url))
    return f"https://{NE_MIRROR}/{m.group(1)}_{m.group(2)}/{m.group(3)}" if m else None


NE_GITHUB = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master"
NE_MEMBERS = (".shp", ".shx", ".dbf", ".prj", ".cpg")


def github_members_of(url: str) -> list[str]:
    """5.25.11 (run 17, item 50 issue ad): the files of a naciscdn.org vector zip in Natural Earth's own GitHub repository (the same release,
    unzipped: 50m_physical/ne_50m_coastline.shp and its sidecars), when both the CDN and the S3 mirror fail; [] for any other address."""
    m = re.match(r"https://(?:www\.)?naciscdn\.org/naturalearth/(10m|50m|110m)/(cultural|physical)/([^/?#]+)\.zip$", str(url))
    return [f"{NE_GITHUB}/{m.group(1)}_{m.group(2)}/{m.group(3)}{ext}" for ext in NE_MEMBERS] if m else []


def mirror_worth(ex) -> bool:
    """A failure another host may not share: the service failed, or the host did not resolve or could not be reached from here (MAP-SVC-020:
    a cloud workspace whose network does not allow naciscdn.org). A refusal of the request itself (a private address, a cap) is not."""
    return ex.code == gc.EXIT_SERVICE or getattr(ex, "rule", None) == "MAP-SVC-020"


def fetch_github_zip(url: str, dest: Path, http=None, opener=None) -> str:
    """Natural Earth's GitHub copy of a vector zip's members, zipped into `dest`. -> its sha256 (not the CDN zip's: the entry's hash does not
    apply, the feature count does). FetchError when the .shp, .shx or .dbf cannot be had."""
    import zipfile
    parts = Path(tempfile.mkdtemp(prefix="gmap-negh-"))
    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for u in github_members_of(url):
                f = parts / u.rsplit("/", 1)[1]
                try:
                    download_safe(u, f, http, None) if http is not None else download_with_type(u, f, opener)
                except FetchError:
                    if f.suffix in (".prj", ".cpg"):
                        continue
                    raise
                z.write(f, f.name)
    finally:
        shutil.rmtree(parts, ignore_errors=True)
    return hashlib.sha256(dest.read_bytes()).hexdigest()


def download(url: str, dest: Path, opener=None) -> str:
    """Stream a URL to dest and return its sha256 (ref_maint's verify uses this form)."""
    return download_with_type(url, dest, opener)[0]


def download_safe(url: str, dest: Path, http, auth=None) -> tuple[str, str | None]:
    """The same through SafeHTTP (public addresses only, GET, capped bytes and time, audited): the host-side MCP tool's route, and the only route
    for an entry that needs a credential (added at send time, never followed across a redirect)."""
    import ogc_http as oh
    if urllib.parse.urlparse(url).scheme != "https":
        raise FetchError("only HTTPS downloads are allowed", gc.EXIT_REFUSED)
    try:
        r = http.get(url, expect="any", auth=auth, max_bytes=MAX_BYTES)
    except oh.Refusal as ex:
        raise FetchError(str(ex), gc.EXIT_REFUSED, ex.rule)
    except oh.ServiceError as ex:
        raise FetchError(str(ex), gc.EXIT_SERVICE, ex.rule)
    dest.write_bytes(r.content)
    return hashlib.sha256(r.content).hexdigest(), r.content_type or None


# ---------------------------------------------------------------------------------------------------------------- 0.6.0: entries that need a credential
def credential_for(entry: dict, url: str, store=None):
    """The resolved credential an entry's request needs, or None when it needs none. FetchError MAP-CRED-013 when none is registered, or when the
    registered host is not the request's host."""
    import credentials as cr
    b = cr.entry_block(entry)
    if not b:
        return None
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not cr.covers(str(b.get("host") or ""), cr.family_of(None, b), host):      # 3.2.0: or a host of the credential's family
        raise FetchError(f"{entry['id']}: the credential '{b.get('name')}' is declared for {b.get('host')}, but the request goes to {host}", gc.EXIT_REFUSED, "MAP-CRED-013")
    try:
        if b.get("optional") and (store or cr.Store()).get(str(b["name"])) is None:
            return None                     # 3.5.0: an optional key (TfL's app_key) that is not registered: the request goes without one
        return cr.resolve(f"cred:{b['name']}", store=store, host=host, block=b)
    except cr.CredentialError as ex:
        raise FetchError(ex.findings[0]["message"], gc.EXIT_LINT if ex.rule in ("MAP-CRED-002", "MAP-CRED-003") else gc.EXIT_REFUSED, ex.rule)


def request_url(entry: dict, variant: str | None = None, level: str | None = None) -> str:
    """The REST request of a service-mode entry, for one level and state. The entry's text carries no key and no variable (MAP-CRED-001)."""
    d = entry.get("delivery") or {}
    reqs = d.get("requests") or {}
    if level:
        tpl = reqs.get(level)
        if not tpl:
            raise FetchError(f"{entry['id']} has no request for level '{level}'; the levels are {', '.join(reqs) or 'none'}", gc.EXIT_USAGE)
    else:
        tpl = d.get("request")
    if not tpl:
        raise FetchError(f"{entry['id']} records no request", gc.EXIT_REFUSED)
    if re.search(r"(?i)[?&](key|api_key|apikey|token|access_token)=", tpl) or "$" in tpl:
        raise FetchError(f"{entry['id']}: the request text carries a key or a variable; a library entry names the credential in requires_credential instead", gc.EXIT_LINT, "MAP-CRED-001")
    if any(t in tpl for t in ("{statefp}", "{st}", "{variant}")):
        if not variant:
            raise FetchError(f"{entry['id']} needs --variant: a state FIPS code such as 04", gc.EXIT_USAGE)
        if not VARIANT.match(variant):
            raise FetchError(f"variant '{variant}' is not a plain code such as a state FIPS (04)", gc.EXIT_USAGE)
        tpl = tpl.replace("{statefp}", variant).replace("{st}", variant).replace("{variant}", variant)
    elif variant:
        raise FetchError(f"{entry['id']} takes no --variant at this level", gc.EXIT_USAGE)
    if not tpl.startswith("https://"):
        raise FetchError("only HTTPS requests are sent", gc.EXIT_REFUSED)
    return tpl


def run_card(entry: dict, variant: str | None = None, level: str | None = None) -> dict:
    """What will be sent, shown before it is: the request with key=***, the credential's name and host. Never a value or a file path."""
    import credentials as cr
    url = request_url(entry, variant, level)
    b = cr.entry_block(entry)
    shown = url
    if b:
        inj = cr.parse_inject(b.get("inject")) or {}
        q = cr.inject_query_shown(inj)
        shown = cr.shown_url(url, inj) + (("&" if "?" in url else "?") + q if q else "")
    return {"entry": entry["id"], "rev": entry.get("rev"), "request": shown, "method": "GET, once; redirects are not followed",
            "credential": f"cred:{b['name']}" if b else None, "host": (b or {}).get("host") or urllib.parse.urlsplit(url).hostname,
            "sent_with": (cr._inject_shown(cr.parse_inject(b.get("inject"))) if b else None),
            "where": "the key is read and added on your computer at send time; it is never shown, logged or written" if b else None}


CENSUS_GEO = ("state", "county", "tract", "block group")
CENSUS_VAR = re.compile(r"^[A-Z]\d{5}[A-Z]?_\d{3}[A-Z]{1,2}$")
CENSUS_SENTINELS = {-999999999, -888888888, -666666666, -555555555, -333333333, -222222222}


def fetch_service(entry: dict, variant: str | None = None, level: str | None = None, refresh: bool = False, http=None, store=None) -> dict:
    """A service-mode REST JSON entry (the Census Data API): one GET, the answer cached as a Parquet table with a GEOID column, and a record beside
    it that names the credential and host, never the value or the file."""
    import ogc_http as oh
    if entry.get("status") != "active":
        raise FetchError(f"{entry['id']} is {entry.get('status')}; only active entries are fetched", gc.EXIT_REFUSED)
    d = entry.get("delivery") or {}
    if d.get("mode") != "service" or d.get("protocol") != "rest-json":
        raise FetchError(f"{entry['id']} is not a REST JSON service entry", gc.EXIT_USAGE)
    card = run_card(entry, variant, level)
    url = request_url(entry, variant, level)
    tag = "-".join(x for x in (level, variant) if x) or None
    out = cache_dir() / cache_name(entry["id"], tag)
    rec_path = out.with_suffix(".json")
    if out.is_file() and not refresh:
        return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "level": level, "path": str(out), "record": str(rec_path), "cached": True, "run_card": card}
    if offline() and http is None:                         # 5.24.0 (audit R-15)
        raise FetchError(f"offline (GMAP_OFFLINE=1): {entry['id']} is not in the cache and nothing is asked", gc.EXIT_REFUSED, "MAP-SVC-001")
    auth = credential_for(entry, url, store)
    http = http or oh.SafeHTTP(limits={"timeout_s": 60, "max_bytes": 100_000_000, "retries": 1})
    try:
        r = http.get(url, expect="json", auth=auth)
    except oh.Refusal as ex:
        raise FetchError(str(ex), gc.EXIT_REFUSED, ex.rule)
    except oh.ServiceError as ex:
        raise FetchError(str(ex), gc.EXIT_SERVICE, ex.rule)
    finally:
        if auth is not None:
            auth.close()
    try:
        rows = json.loads(r.content)
        assert isinstance(rows, list) and rows and all(isinstance(x, list) for x in rows)
    except (ValueError, AssertionError):
        raise FetchError(f"{entry['id']}: the service did not answer with a table (a JSON list of rows)", gc.EXIT_SERVICE, "MAP-SVC-013")
    import pandas as pd
    df = pd.DataFrame(rows[1:], columns=[str(c) for c in rows[0]])
    notes = []
    geo = [c for c in CENSUS_GEO if c in df.columns]
    if geo:
        df["GEOID"] = df[geo].astype(str).agg("".join, axis=1)
        notes.append("GEOID = " + " + ".join(geo) + " (leading zeros kept)")
    blanked = 0
    for c in [c for c in df.columns if CENSUS_VAR.match(c)]:
        v = pd.to_numeric(df[c], errors="coerce")
        bad = v.isin(list(CENSUS_SENTINELS))
        blanked += int(bad.sum())
        df[c] = v.mask(bad)
    if blanked:
        notes.append(f"{blanked} value(s) were Census 'not available' codes and are left empty")
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    import datetime as _dt
    record = {"fetch_version": 1, "id": entry["id"], "rev": entry.get("rev"), "variant": variant, "level": level,
              "retrieved_at": __import__("os").environ.get("GMAP_FIXED_DATE") or _dt.date.today().isoformat(),
              "request": card["request"], "host": card["host"], "auth": auth.record() if auth is not None else None,
              "provenance": {"library_ref": entry["id"], "library_rev": entry.get("rev"), "credential": card["credential"], "host": card["host"],
                             "attribution_text": (entry.get("license") or {}).get("attribution_text")},
              "rows": int(len(df)), "columns": list(df.columns), "sha256": hashlib.sha256(out.read_bytes()).hexdigest(), "calls": http.audit.calls, "notes": notes}
    import redact
    record, _ = redact.scrub_obj(record)
    rec_path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "level": level, "path": str(out), "record": str(rec_path), "cached": False,
            "rows": int(len(df)), "columns": list(df.columns), "run_card": card, "notes": notes, "geometry": False,
            "join": "a table without geometry: join it to a boundary layer on GEOID (table_join)"}


def find_entry(entry_id: str) -> dict:
    import ref_library as rl
    hits = [e for e in rl.all_entries("all") if e.get("id") == entry_id]
    if not hits:
        raise FetchError(f"no entry '{entry_id}'", gc.EXIT_USAGE)
    return rl.pick(hits)                     # 3.7.0: local, then the person's own sources (user), then shipped


# 5.24.0 (spec one-contract W7; audit R-14): how each value of a library entry's `delivery.tool` comes in. `gmap.py data plan` named the
# tool from a word in the entry's id, so ERA5 (cds_retrieve) and GPW (earthdata) were said to be fetched by the draft, which this
# module refuses. `by_build`: the build's own fetch step runs it for a `ref` layer; otherwise `tool` is what the person's data server
# (or `cli` in the cloud) runs, and its file comes in with `gmap.py data add`. Every value an entry uses must be a key (MAP-REF-010).
TOOL_ROUTES = {
    "census_query": {"by_build": True, "tool": "census_query", "cli": "census_query.py"},
    "fcc_bdc": {"by_build": True, "tool": "fcc_bdc_fetch", "cli": "fcc_bdc.py"},
    "geoboundaries": {"by_build": True, "tool": "ref_fetch", "cli": "geoboundaries.py"},
    "hdx_cod": {"by_build": True, "tool": "ref_fetch", "cli": "hdx_cod.py"},
    "noaa_normals": {"by_build": True, "tool": "ref_fetch", "cli": "noaa_normals.py"},
    "overture_io": {"by_build": True, "tool": "ref_fetch", "cli": "overture_io.py"},
    "adapter": {"by_build": True, "tool": "ref_fetch", "cli": "tool_adapters.py"},
    "github_fetch": {"by_build": True, "tool": "ref_fetch", "cli": "github_fetch.py"},
    "lidar": {"by_build": True, "tool": "ref_fetch", "cli": "lidar.py"},
    "earthdata": {"by_build": False, "tool": "earthdata_search then earthdata_fetch", "cli": "earthdata.py search | fetch"},
    "cds_retrieve": {"by_build": False, "tool": "cds_plan, then cds_submit and cds_fetch", "cli": "cds_retrieve.py plan | submit | fetch"},
    "hist_fetch": {"by_build": False, "tool": "hist_fetch", "cli": "hist_fetch.py fetch"},
    "wikidata_fetch": {"by_build": False, "tool": "wikidata_fetch", "cli": "wikidata.py fetch"},
    "osm_fetch": {"by_build": False, "tool": "osm_fetch", "cli": "osm.py fetch"},
    "osm_history": {"by_build": False, "tool": "osm_history", "cli": "osm.py history"},
}


def tool_route(entry: dict | None) -> dict | None:
    """The route of the entry's own `delivery.tool` (TOOL_ROUTES), or None when the entry names no tool or one that is not known."""
    t = ((entry or {}).get("delivery") or {}).get("tool")
    return dict(TOOL_ROUTES[t], name=t) if t in TOOL_ROUTES else None


def offline() -> bool:
    """GMAP_OFFLINE=1: nothing is downloaded (audit R-15: a brief's place lookup downloaded two library files, 53 MB, with it set)."""
    import os
    return os.environ.get("GMAP_OFFLINE") == "1"


_DAY_SAID = re.compile(r"(?:(?:January|February|March|April|May|June|July|August|September|October|November|December) (?:\d{1,2}, )?)?(?:19|20)\d{2}(?:-\d{2}){0,2}")


def years_of(entry: dict, variant) -> str | None:
    """The years a one-file-per-year entry was read for ("1996 to 2025"); None for any other entry or variant."""
    if not variant or isinstance(variant, list) or not ((entry or {}).get("delivery") or {}).get("years"):
        return None
    m = re.match(r"\s*(\d{4})(?:\s*-\s*(\d{4}))?\s*(?:;|$)", str(variant))
    if not m:
        return None
    return f"{m[1]} to {m[2]}" if m[2] and m[2] != m[1] else m[1]


def vintage_of(entry: dict | None, variant=None) -> str | None:
    """A library entry's vintage as a reader is told it: the years it was read for, else the release or the date its `vintage.current` opens
    with. What a catalogue notes beside it ("(naciscdn.org current file)", "monthly, updated about five days after each month") is for the
    library's keeper: None where it states no release and no date."""
    ys = years_of(entry or {}, variant)
    if ys:
        return ys
    t = re.split(r"\s*[;(]", str(((entry or {}).get("vintage") or {}).get("current") or ""), maxsplit=1)[0].strip(" ,")
    if len(t) > VINTAGE_CHARS:
        m = _DAY_SAID.search(t)
        return m.group(0) if m else None
    return t if t.lower() == "live" or re.search(r"\d", t) else None


VINTAGE_CHARS = 40         # past this a vintage is a sentence, and its date is what a credit gives


def write_fetch_record(out: Path, entry: dict, *, url: str | None, sha256: str | None, variant: str | None = None, features: int | None = None) -> Path | None:
    """5.24.0 (audit R-09): a fetched library file left no record, so nothing said the day its bytes were fetched and the sidecar printed
    a vintage label as `retrieved_at`. The record sits beside the cached file (<cache>.json), in the keys fetch_record reads."""
    import datetime as _dt
    import os
    rec = {"fetch_version": 1, "entry": entry.get("id"), "rev": entry.get("rev"), "variant": variant,
           "retrieved_at": os.environ.get("GMAP_FIXED_DATE") or _dt.date.today().isoformat(), "url": url, "sha256": sha256, "features": features,
           "provenance": {"library_ref": entry.get("id"), "library_rev": entry.get("rev"), "vintage": vintage_of(entry, variant)}}
    try:
        p = Path(out).with_suffix(".json")
        p.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
        return p
    except OSError:                                        # a cache folder that cannot be written: the file itself is still used
        return None


TOOLS = ("census_query", "fcc_bdc", "hist_fetch", "cds_retrieve", "overture_io", "geoboundaries", "noaa_normals", "hdx_cod",
         "adapter")                                     # 5.20.0 (run day 2, platform item 6): an adapter written as configuration (tool_adapters.py)
LAYER_TOOLS = ("geoboundaries", "hdx_cod")            # 5.2.0: tools whose answer is one cached layer a variant (<country>-<level>)


def fetch_for_layer(entry: dict, variant: str | None, refresh: bool = False, http=None, store=None) -> dict:
    """5.2.0: fetch what a MapSpec layer names (source: {type: ref, id, variant}), whatever fetches it: the file itself, or the tool of an entry
    that has one (geoBoundaries and COD-AB take <country>-<level>). The road's one fetch step calls this for every library layer."""
    t = (entry.get("delivery") or {}).get("tool")
    if t in LAYER_TOOLS:
        code, _, lvl = str(variant or "").partition("-")
        return fetch_by_tool(entry, {"state": code, "level": lvl or None}, refresh=refresh, http=http, store=store)
    return fetch(entry, variant, refresh, http=http, store=store)


@fetch_result.door
def fetch_by_tool(entry: dict, params: dict, *, refresh: bool = False, http=None, store=None) -> dict:
    """1.3.0: an entry whose delivery names a tool (`delivery.tool`) is fetched by that tool: census_query (ACS tables by variable), fcc_bdc (the BDC
    summary). `params` are the tool's ({level, state, ...}); the answer is the tool's (a cached table's path, rows, columns, findings)."""
    t = (entry.get("delivery") or {}).get("tool")
    if entry.get("status") not in ("active",):
        raise FetchError(f"{entry['id']} is {entry.get('status')}; only active entries are fetched", gc.EXIT_REFUSED)
    p = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    try:
        if t == "census_query":
            import census_query as cq
            return cq.from_library(entry, p, refresh=refresh, store=store, http=http)
        if t == "fcc_bdc":
            import fcc_bdc as fb
            return fb.from_library(entry, p, store=store, http=http, refresh=refresh)
        if t == "geoboundaries":                    # 1.5.0: gbOpen ADM1 or ADM2 for one country, CC BY 4.0 or more open only
            import geoboundaries as gb
            return gb.from_library(entry, p, refresh=refresh, http=http, store=store)
        if t == "hdx_cod":                          # 5.2.0: OCHA's COD-AB boundaries for one country and level, from HDX
            import hdx_cod as hc
            return hc.from_library(entry, p, refresh=refresh, http=http, store=store)
        if t == "noaa_normals":                     # 3.1.0: the monthly normals of the stations in a region, as a point layer
            import noaa_normals as nn
            return nn.from_library(entry, p, refresh=refresh, http=http, store=store)
        if t == "adapter":                          # 5.20.0: paging, an asynchronous job, an OAuth token, from the entry's delivery.adapter
            import tool_adapters as adapters
            return adapters.from_library(entry, p, refresh=refresh, http=http, store=store)
        if t == "overture_io":                      # 1.5.0: one z8 tile of detailed ground a variant (ground_detail.py prepare names them)
            import overture_io as ov
            return ov.from_library(entry, p, refresh=refresh, http=http, store=store)
    except Exception as ex:  # noqa: BLE001 - the tool's own error, with its rule
        rule = getattr(ex, "rule", None)
        raise FetchError(str(ex), getattr(ex, "code", gc.EXIT_SERVICE) if isinstance(getattr(ex, "code", None), int) else gc.EXIT_SERVICE, rule) from None
    raise FetchError(f"{entry['id']} is fetched with {t}: use that tool (hist_fetch.py fetch, cds_retrieve.py plan/submit/fetch); it needs a date, a box or a "
                     "request that ref_fetch does not take", gc.EXIT_USAGE)


WINDOW_PROTOCOLS = ("arcgis", "wfs", "ogcapi", "wms", "wmts")


def service_route(entry: dict, bbox=None) -> str | None:
    """5.20.0 (run day 2, item 1): the message for a data service read for a window (an ArcGIS, WFS or OGC API layer such as WDPA), which neither a
    variant nor a region fetches into the cache: the entry's own request line (service_query.py ...), with the region's box filled in when one
    is known, and the MapSpec layer that reads it for the map's window. None for any other entry."""
    d = entry.get("delivery") or {}
    if d.get("mode") != "service" or d.get("protocol") not in WINDOW_PROTOCOLS or d.get("tool"):
        return None
    req = " ".join(str(d.get("request") or "").split())
    if not req and d.get("profile") and d.get("layer"):
        req = f"service_query.py fetch --profile {d['profile']} --protocol {d['protocol']} --layer {d['layer']} --bbox=W,S,E,N"
    if bbox is not None and req:
        b = ",".join(f"{float(v):.4f}".rstrip("0").rstrip(".") for v in bbox)
        req = re.sub(r"--bbox[= ]W,S,E,N", f"--bbox={b}", req)
    return (f"{entry['id']} is a data service ({d.get('protocol')}) read for a window, not a file fetched by variant or region: run "
            + (f"{req}" if req else "service_query.py fetch with the entry's profile and layer")
            + f" (the data server's ogc_fetch_features does the same), or draw it as a MapSpec layer (source: {{type: ref, id: {entry['id']}}}), "
            "which reads it for the map's window")


@fetch_result.door
def fetch_route(e: dict, *, variant: str | None = None, bbox=None, refresh: bool = False, http=None, time_budget_s: float | None = None) -> dict:
    """5.22.0: an entry with `delivery.route` (fetch_routes.py: OS Downloads, Who's On First per country, Google Open Buildings by S2 cell),
    one bounded call; `done` says whether the file is whole, `next` how to continue."""
    import fetch_routes as fr
    import ogc_http as oh
    if e.get("status") != "active":
        raise FetchError(f"{e['id']} is {e.get('status')}; only active entries are fetched", gc.EXIT_REFUSED)
    try:
        return fr.download(e, variant=variant, bbox=bbox, http=http, refresh=refresh,
                           time_budget_s=fr.CALL_BUDGET_S if time_budget_s is None else time_budget_s)
    except fr.RouteError as ex:
        raise FetchError(str(ex), ex.code, ex.rule) from None
    except (oh.Refusal, oh.ServiceError) as ex:        # 5.25.2 (run 15, item 44.26): a host that did not resolve printed a traceback
        code = gc.EXIT_REFUSED if isinstance(ex, oh.Refusal) else gc.EXIT_SERVICE
        raise FetchError(f"{e['id']}: {ex} (a part already downloaded is kept; the same command continues it)", code, getattr(ex, "rule", None)) from None


def route_file(e: dict, bbox=None, variant: str | None = None) -> Path | None:
    """5.22.0: the file an entry's route keeps (for `read` without a FILE), or None when it has not been fetched yet."""
    import fetch_routes as fr
    d = e.get("delivery") or {}
    r = d.get("route")
    if r == "os-downloads":
        return fr.os_kept(str(d.get("os_product") or ""))
    if r == "fcc-uls":                                    # 5.25.2 (run 15, item 44.1)
        return fr.find_download("fcc-uls", f"{d.get('uls_file')}.zip")
    if r == "wof-country":
        ccs = [str(variant).lower()] if variant else (fr.countries_of(bbox) if bbox else [])
        for cc in ccs:
            p = fr.find_download("wof", f"whosonfirst-data-admin-{cc}-latest.db")
            if p is not None:
                return p
    return None


def _raster_route(e: dict, variant: str | None) -> dict | None:
    """5.24.2 (run 10, item 30.3): a library raster that raster_fetch reads (WorldPop by country, GHSL by tile, a COG) was refused here as
    "not a file type this plugin reads". It is fetched for a window: the variant is W,S,E,N or a country (ISO 3166 alpha-2 or alpha-3, or its
    name), whose Natural Earth outline gives the box. None when the entry is not such a raster."""
    try:
        import raster_fetch as rf
        if not rf.known(e["id"]) or rf.terrain_source(e["id"]) is not None:
            return None
    except Exception:  # noqa: BLE001 - no raster reader here: the vector path answers
        return None
    v = str(variant or "").strip()
    bounds = None
    if re.fullmatch(r"\s*-?\d+(\.\d+)?\s*(,\s*-?\d+(\.\d+)?\s*){3}", v):
        bounds = tuple(float(x) for x in v.split(","))
    elif v:
        try:
            import country_profile
            import region as rg
            import resolve_places
            code = country_profile.iso2(v) if len(v) == 3 else resolve_places.country_of(v)
            cs = rg._basemap(rg.COUNTRIES)
            hit = cs[cs["ISO_A2_EH"] == code]
            if len(hit):
                bounds = tuple(float(x) for x in hit.geometry.iloc[0].bounds)
        except Exception:  # noqa: BLE001
            bounds = None
    if bounds is None:
        raise FetchError(f"{e['id']} is a raster read for a window: give the variant as W,S,E,N (a box in degrees) or a country (AU, AUS or "
                         "Australia); a map's raster layer reads it for its own frame, and raster_zonal for its zones", gc.EXIT_USAGE)
    try:
        r = rf.raster_for(e["id"], bounds)
    except rf.RasterFetchError as ex:
        raise FetchError(str(ex), gc.EXIT_REFUSED) from None
    return {"id": e["id"], "variant": v, "path": str(r["path"]), "raster": True, "bbox": list(bounds), "record": r.get("record"),
            "findings": r.get("findings") or []}


@fetch_result.door
def fetch_entry(entry_id: str, variant: str | None = None, level: str | None = None, refresh: bool = False, http=None, store=None) -> dict:
    """One library fetch by id, whatever its mode (the host-side MCP tool and the CLI share this)."""
    e = find_entry(entry_id)
    d = e.get("delivery") or {}
    variant, level = normalise_variant(e, variant, level)
    if d.get("route"):                                   # 5.22.0 (run day 6, items 16, 19; run day 3, item 7): a large open file's own route
        return fetch_route(e, variant=variant, refresh=refresh, http=http)
    svc = service_route(e)
    if svc:                                              # 5.20.0 (run day 2, item 1): said "delivered as service" with nowhere to go
        raise FetchError(svc, gc.EXIT_USAGE, "MAP-SVC-001")
    try:
        import map_raster
        dem = map_raster.is_dem_entry(e["id"])
    except Exception:  # noqa: BLE001
        dem = False
    if dem or str(e.get("type") or "") in ("terrain", "dem"):
        # 2.4.0 (T-02): a DEM is not a vector file to cache; the build fetches it for its own window (terrain_fetch.dem_for)
        nasa = "nasadem" in entry_id.lower()             # 5.24.2 (run 11, item 31.7): the route that works for NASADEM, named
        raise FetchError(f"{entry_id} is an elevation model: DEM entries are fetched for a window by the build (role: hillshade, terrain: "
                         "{on: true}), not cached ahead; to fetch one for a box run "
                         + ("terrain.py fetch --source nasadem --bounds W,S,E,N --out dem.tif (with an Earthdata token or OpenTopography key), or "
                            "earthdata_fetch the NASADEM_HGT tiles and terrain.py fetch --hgt them" if nasa else
                            "terrain.py fetch --bounds W,S,E,N --source auto --out dem.tif"), gc.EXIT_USAGE, "MAP-TER-007")
    rast = _raster_route(e, variant)                      # 5.24.2 (run 10, item 30.3): a library raster (WorldPop) through raster_fetch
    if rast is not None:
        return rast
    if d.get("tool") == "earthdata":                     # 3.2.0: NASA Earthdata needs a box, dates and the person's agreement to a download plan
        raise FetchError(f"{entry_id} is fetched with the Earthdata tools and your one token (cred:earthdata): earthdata_search to find files, "
                         "earthdata_fetch to download them after the plan is agreed" + (", earthdata_nightlights for a box" if "black-marble" in entry_id else ""),
                         gc.EXIT_USAGE, "MAP-SVC-001")
    if d.get("tool") == "adapter":                       # 5.20.0: whatever the entry's type, its adapter fetches it
        return fetch_by_tool(e, {"variant": variant, "request": level}, refresh=refresh, http=http, store=store)
    if d.get("tool") == "wikidata_fetch":                # 5.20.0 (run day 2, item 3): a SPARQL query of the person's, not a variant
        raise FetchError(f"{entry_id} is read by a SPARQL query: the data server's wikidata_fetch (query=, plan first), or in the cloud "
                         "wikidata.py fetch --query-file Q.rq --out data/wikidata/X.gpkg; then add the file as a layer", gc.EXIT_USAGE, "MAP-SVC-001")
    if d.get("tool") in TOOLS and e.get("type") != "public-service":
        return fetch_by_tool(e, {"level": level, "state": variant}, refresh=refresh, http=http, store=store)
    req_host = (urllib.parse.urlsplit(str(d.get("request") or next(iter((d.get("requests") or {}).values()), "")).replace("{", "").replace("}", "")).hostname or "")
    if d.get("mode") == "service" and d.get("protocol") == "rest-json" and req_host == "api.census.gov":
        return fetch_service(e, variant, level, refresh, http=http, store=store)
    if d.get("mode") == "service" and (d.get("request") or d.get("requests")) and d.get("protocol") not in ("arcgis", "wms", "wmts", "wfs", "ogcapi", "stac", "overpass"):
        # 3.2.0: every other service entry with a request of its own (weather, energy, transit, imagery, hazard): library_request
        import library_request as lr
        try:
            return lr.run(entry_id, request=level or None, params={"variant": variant} if variant else None, refresh=refresh, http=http, store=store)
        except lr.RequestError as ex:
            raise FetchError(str(ex) + ("; library_request takes params= and bbox=" if ex.rule == "MAP-SVC-001" else ""), ex.code, ex.rule) from None
    if level and d.get("layer_template") and variant:      # 5.2.0: one file a country, one layer a level (GADM)
        return fetch(e, f"{variant}-{str(level).lower()}", refresh, http=http, store=store)
    if level:
        raise FetchError(f"{entry_id} takes no --level", gc.EXIT_USAGE)
    return fetch(e, variant, refresh, http=http, store=store)


FORMAT_WORDS = (("shapefile", ".zip"), ("geopackage", ".gpkg"), ("gpkg", ".gpkg"), ("geojson", ".geojson"), ("topojson", ".topojson"),
                ("parquet", ".parquet"), ("flatgeobuf", ".fgb"), ("kmz", ".kmz"), ("kml", ".kml"), ("gpx", ".gpx"), ("csv", ".csv"), ("tsv", ".tsv"),
                ("json", ".json"), ("zip", ".zip"))
CONTENT_TYPES = {"application/zip": ".zip", "application/x-zip-compressed": ".zip", "application/geo+json": ".geojson", "application/json": ".json",
                 "application/geopackage+sqlite3": ".gpkg", "application/x-sqlite3": ".gpkg", "text/csv": ".csv", "text/tab-separated-values": ".tsv",
                 "application/vnd.apache.parquet": ".parquet", "application/vnd.google-earth.kml+xml": ".kml", "application/vnd.google-earth.kmz": ".kmz",
                 "application/gpx+xml": ".gpx", "application/vnd.flatgeobuf": ".fgb"}
KNOWN_SUFFIXES = (".zip", ".gpkg", ".geojson", ".json", ".topojson", ".parquet", ".geoparquet", ".fgb", ".kml", ".kmz", ".gpx", ".csv", ".tsv", ".shp")


def sniff_suffix(head: bytes) -> str | None:
    """The file type from its first bytes, which is the one thing a publisher cannot mislabel: zip, SQLite (GeoPackage), Parquet,
    FlatGeobuf, JSON, XML (KML or GPX) or delimited text."""
    if head.startswith(b"PK\x03\x04"):
        return ".zip"
    if head.startswith(b"SQLite format 3\x00"):
        return ".gpkg"
    if head.startswith(b"PAR1"):
        return ".parquet"
    if head.startswith(b"fgb"):
        return ".fgb"
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text[:1] in (b"{", b"["):
        return ".json"
    if text[:1] == b"<":
        low = text[:2048].lower()
        return ".gpx" if b"<gpx" in low else ".kml"
    try:
        s = text.decode("utf-8")
    except UnicodeDecodeError:
        try:
            s = text.decode("cp1252")
        except UnicodeDecodeError:
            return None
    first = s.splitlines()[0] if s.splitlines() else ""
    if any(d in first for d in (",", ";", "\t", "|")):
        return ".csv"
    return None


def choose_suffix(url: str, format_text: str | None, content_type: str | None, head: bytes) -> tuple[str, list[str]]:
    """The suffix the download is read under, and notes. The bytes decide; the entry's `delivery.format`, the URL and the Content-Type
    only break ties among text files and are reported when they disagree with the bytes."""
    notes = []
    from_bytes = sniff_suffix(head)
    path_suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    from_url = path_suffix if path_suffix in KNOWN_SUFFIXES else None
    from_format = None
    low = (format_text or "").lower()
    for word, suf in FORMAT_WORDS:
        if word in low:
            from_format = suf
            break
    from_ctype = None
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        from_ctype = CONTENT_TYPES.get(ct)
    stated = from_format or from_url or from_ctype
    if from_bytes is None:
        if stated is None:
            raise FetchError("the download is not a file type this plugin reads (not a zip, GeoPackage, Parquet, FlatGeobuf, JSON, KML, GPX or CSV)", gc.EXIT_LINT)
        return stated, notes
    if from_bytes == ".json" and stated in (".geojson", ".json", ".topojson"):
        return stated, notes
    if from_bytes == ".csv" and stated in (".csv", ".tsv"):
        return stated, notes
    if stated and stated != from_bytes and not (stated == ".zip" and from_bytes == ".zip"):
        notes.append(f"the entry says {format_text or from_url or content_type} but the download is a {from_bytes[1:]} file; it was read as what it is")
    return from_bytes, notes


# ---------------------------------------------------------------------------------------------------------------- M13: gzip and declared layouts
def gunzip(src: Path, dest: Path, limit: int = MAX_DECOMPRESSED) -> Path:
    """Decompress a gzip file to dest, stopping at `limit` bytes uncompressed."""
    import gzip
    total = 0
    with gzip.open(src, "rb") as g, open(dest, "wb") as f:
        while True:
            try:
                chunk = g.read(1 << 20)
            except (OSError, EOFError) as ex:
                raise FetchError(f"the gzip download is damaged: {ex}", gc.EXIT_LINT)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise FetchError(f"the gzip download holds more than {limit // (1024 * 1024)} MB; stopped", gc.EXIT_REFUSED)
            f.write(chunk)
    return dest


def has_geo_metadata(path: Path) -> bool:
    """A Parquet file with GeoParquet metadata (the `geo` key) is read by geo_io; a plain one needs `delivery.geometry_columns`."""
    try:
        import pyarrow.parquet as pq
        md = pq.read_schema(path).metadata or {}
        return b"geo" in md
    except Exception:  # noqa: BLE001 - unreadable here; geo_io reports it properly
        return True


def declares_layout(d: dict, suffix: str, path: Path | None = None) -> bool:
    """Whether the entry's own declaration decides how the file is read (rather than geo_io's guess)."""
    if d.get("header") is False or d.get("delimiter"):
        return True
    if d.get("geometry_columns") and suffix in (".csv", ".tsv", ".parquet", ".zip"):
        return True
    return bool(suffix == ".parquet" and path is not None and not has_geo_metadata(path))


def _delimiter(d: dict, name: str) -> str:
    raw = d.get("delimiter")
    if raw is None:
        return "\t" if Path(name).suffix.lower() in (".tsv", ".tab", ".txt") or d.get("header") is False else ","
    if str(raw) not in DELIMITERS and len(str(raw)) != 1:
        raise FetchError(f"delivery.delimiter '{raw}' is not one character (tab, comma, pipe, semicolon)", gc.EXIT_USAGE)
    return DELIMITERS.get(str(raw), str(raw))


def _zip_member(src: Path, d: dict, work: Path) -> Path:
    import zipfile
    with zipfile.ZipFile(src) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        want = d.get("member")
        if want:
            pick = [i for i in infos if i.filename == want or Path(i.filename).name == want]
        else:
            pick = [i for i in infos if Path(i.filename).suffix.lower() in TEXT_MEMBERS + (".parquet",)]
        if len(pick) != 1:
            names = ", ".join(i.filename for i in infos[:8])
            raise FetchError(f"the zip holds {len(infos)} file(s) ({names}); name the one to read in delivery.member", gc.EXIT_USAGE)
        info = pick[0]
        if info.file_size > MAX_DECOMPRESSED:
            raise FetchError(f"{info.filename} is {info.file_size // (1024 * 1024)} MB uncompressed; more than this reader takes", gc.EXIT_REFUSED)
        out = work / ("member" + (Path(info.filename).suffix.lower() or ".txt"))
        with z.open(info) as r, open(out, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        return out


def geometry_from(df, gcols: dict | None, crs: str | None = None):
    """(GeoDataFrame or the table unchanged, rows without geometry). `gcols` is {lon, lat} | {wkt} | {wkb}; no declaration gives the table."""
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    import shapely
    if not gcols:
        return df, None
    crs = crs or "EPSG:4326"
    if gcols.get("lon") and gcols.get("lat"):
        miss = [c for c in (gcols["lon"], gcols["lat"]) if c not in df.columns]
        if miss:
            raise FetchError(f"delivery.geometry_columns names {', '.join(miss)}, which the file does not have", gc.EXIT_LINT)
        x = pd.to_numeric(df[gcols["lon"]], errors="coerce").to_numpy(dtype=float)
        y = pd.to_numeric(df[gcols["lat"]], errors="coerce").to_numpy(dtype=float)
        ok = np.isfinite(x) & np.isfinite(y) & (np.abs(x) <= 180) & (np.abs(y) <= 90)
        geom = np.array([None] * len(df), dtype=object)
        if ok.any():
            geom[ok] = shapely.points(x[ok], y[ok])
    elif gcols.get("wkt") or gcols.get("wkb"):
        col = gcols.get("wkt") or gcols.get("wkb")
        if col not in df.columns:
            raise FetchError(f"delivery.geometry_columns names {col}, which the file does not have", gc.EXIT_LINT)
        vals = df[col]
        if gcols.get("wkt"):
            geom = shapely.from_wkt(vals.where(vals.astype(str).str.strip() != "", None).to_numpy(dtype=object), on_invalid="ignore")
        else:
            v = vals.to_numpy(dtype=object)
            v = np.array([bytes.fromhex(s) if isinstance(s, str) and s else s for s in v], dtype=object)
            geom = shapely.from_wkb(v, on_invalid="ignore")
        df = df.drop(columns=[col])
    else:
        raise FetchError("delivery.geometry_columns is {lon, lat}, {wkt} or {wkb}", gc.EXIT_USAGE)
    g = gpd.GeoDataFrame(df.reset_index(drop=True), geometry=gpd.GeoSeries(list(geom), crs=crs), crs=crs)
    return g, int(g.geometry.isna().sum())


def read_declared(d: dict, src: Path, work: Path | None = None) -> tuple[object, bool, str, list[str]]:
    """Read a file by the entry's declared layout. -> (frame, table_only, format read, notes)."""
    import pandas as pd
    notes: list[str] = []
    work = work or src.parent
    path = src
    if src.suffix.lower() == ".zip":
        path = _zip_member(src, d, work)
        notes.append(f"read {d.get('member') or 'the one data file'} from the zip")
    suf = path.suffix.lower()
    if suf == ".parquet":
        df = pd.read_parquet(path)
        fmt = "parquet"
    else:
        import csv
        header = d.get("header", True) is not False
        cols = d.get("columns") or []
        if not header and not cols:
            raise FetchError("a file without a header row needs delivery.columns: the column names in order", gc.EXIT_USAGE)
        sep = _delimiter(d, path.name)
        df = pd.read_csv(path, sep=sep, header=0 if header else None, dtype=str, keep_default_na=False, index_col=False,
                         quoting=csv.QUOTE_NONE if sep == "\t" else csv.QUOTE_MINIMAL, encoding="utf-8-sig", engine="c")
        if not header:
            if len(df.columns) != len(cols):
                raise FetchError(f"the file has {len(df.columns)} columns; the entry declares {len(cols)}", gc.EXIT_LINT)
            df.columns = [str(c) for c in cols]
        fmt = "delimited text" + ("" if header else " without a header row")
        df, typed = apply_dtypes(df, d.get("dtypes"))
        if typed:
            notes.append(f"typed as the entry declares: {', '.join(typed)}")
    gcols = d.get("geometry_columns")
    out, missing = geometry_from(df, gcols, d.get("geometry_crs"))
    if gcols is None:
        notes.append("no geometry columns are declared; cached as a table without geometry (for joins), not as a layer")
        return out, True, fmt, notes
    if missing:
        notes.append(f"{missing} of {len(out)} row(s) carry no usable coordinates; they are kept as rows without geometry")
    return out, False, fmt, notes


def apply_dtypes(df, dtypes):
    """5.21.6 (run day 8, item 22): text read with dtype=str keeps its numbers and dates as text, so GeoNames' population sorted as words
    ("9000" over "40040") and a GeoJSON write read its modification_date back as a datetime (MAP-OUT-005, a BLOCK on a plain nearest op).
    `delivery.dtypes: {column: int | float}` makes those columns numbers (blank cells empty); every other column stays text, so a
    date written as text is read back as the same text. -> (df, [the columns typed])."""
    import pandas as pd
    typed = []
    for col, kind in (dtypes or {}).items():
        if col not in df.columns:
            continue
        v = pd.to_numeric(df[col].replace("", None), errors="coerce")
        df[col] = v.round().astype("Int64") if str(kind).lower() in ("int", "integer") else v.astype("float64")
        typed.append(col)
    return df, typed


def quadkey_prefixes(bbox, max_tiles: int = 64) -> list[str]:
    """The Bing-style quadkeys at the deepest zoom (at most 16) whose tiles, at most `max_tiles`, cover the lon/lat box."""
    import math

    def tile(lon, lat, z):
        lat = gk.clamp_lat(lat)
        n = 2 ** z
        x = int((lon + 180.0) / 360.0 * n)
        y = int((1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n)
        return min(max(x, 0), n - 1), min(max(y, 0), n - 1)

    def qk(x, y, z):
        return "".join(str(((x >> (i - 1)) & 1) + 2 * ((y >> (i - 1)) & 1)) for i in range(z, 0, -1))

    w, s, e, n_ = (float(v) for v in bbox)
    best = [""]
    for z in range(1, 17):
        x0, y0 = tile(w, n_, z)
        x1, y1 = tile(e, s, z)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > max_tiles:
            break
        best = [qk(x, y, z) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    return best


def derive_columns(df, spec: dict | None) -> list[str]:
    """1.17.0: `delivery.derive: {NEW: {column: SRC, start: i, end: j}}` adds NEW as characters i to j of SRC (a join key held inside another
    code: Auction 105's licence PL-D01001-P1 carries the county FIPS 01001 at 4 to 9). The source column must exist; the result is text."""
    out = []
    for new, rule in (spec or {}).items():
        src = (rule or {}).get("column")
        if src not in df.columns:
            raise FetchError(f"delivery.derive.{new}: the column '{src}' is not in the file", gc.EXIT_LINT)
        a, b = int(rule.get("start", 0)), rule.get("end")
        df[new] = df[src].astype("string").str.slice(a, None if b is None else int(b))
        out.append(f"{new} = characters {a} to {b} of {src}")
    return out


def read_wof_sqlite(path: Path, placetype: str | None, bbox=None):
    """1.17.0: a Who's On First SQLite distribution (whosonfirst-data-admin-<cc>-latest.db): the current, not deprecated records of one
    placetype (region, county, locality, ...) as a layer from each record's own GeoJSON, with id, name, placetype, parent_id and country."""
    import json as _json
    import sqlite3

    import geopandas as gpd
    import shapely.geometry as sg
    if not placetype:
        raise FetchError("a Who's On First database holds every placetype; give one with --placetype (country, region, county, locality, ...)", gc.EXIT_USAGE)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        q = ("SELECT s.id, s.name, s.placetype, s.parent_id, s.country, g.body FROM spr s JOIN geojson g ON g.id = s.id AND g.is_alt = 0 "
             "WHERE s.placetype = ? AND s.is_current != 0 AND s.is_deprecated = 0")
        args: list = [placetype]
        if bbox:
            q += " AND s.max_longitude >= ? AND s.min_longitude <= ? AND s.max_latitude >= ? AND s.min_latitude <= ?"
            args += [float(bbox[0]), float(bbox[2]), float(bbox[1]), float(bbox[3])]
        rows = con.execute(q, args).fetchall()
    except sqlite3.DatabaseError as ex:
        raise FetchError(f"{path.name} is not a Who's On First database ({ex})", gc.EXIT_LINT)
    finally:
        con.close()
    recs, geoms = [], []
    for wid, name, pt, parent, cc, body in rows:
        try:
            geoms.append(sg.shape(_json.loads(body)["geometry"]))
        except Exception:  # noqa: BLE001 - a record without a readable geometry is skipped and counted
            continue
        recs.append({"wof_id": int(wid), "name": name, "placetype": pt, "parent_id": parent, "country": cc})
    gdf = gpd.GeoDataFrame(recs, geometry=geoms, crs="EPSG:4326")
    return gdf, [f"read {len(gdf)} current {placetype} record(s) from the Who's On First database" + (" over the box" if bbox else "")
                 + (f"; {len(rows) - len(gdf)} without a readable geometry skipped" if len(rows) > len(gdf) else "")]


UNPACK_BUDGET_S = 140.0        # 5.24.4 (run 11, item 32.1): one call unpacks for at most this long (the device shell ends a call at 180 s)


def unpack_resumable(z, info, part: Path, budget_s: float | None = None) -> tuple[bool, int]:
    """5.24.4 (run 11, item 32.1): the Texas structures GeoPackage (2.5 GB zipped, 10 GB unpacked) was unpacked from the start on every
    180 s call and never finished on the device shell. The member is written to `part` for a bounded time and kept; the next call skips what
    `part` already holds (decompressing it without writing, the fast part) and goes on. -> (done, bytes in part)."""
    import time as _t
    budget = float(budget_s if budget_s is not None else os.environ.get("GMAP_UNPACK_BUDGET_S") or UNPACK_BUDGET_S)
    have = part.stat().st_size if part.is_file() else 0
    if have > info.file_size:
        part.unlink()
        have = 0
    t0 = _t.monotonic()
    with z.open(info) as zs, open(part, "ab") as out_f:
        if have:
            zs.seek(have)
        while True:
            chunk = zs.read(1 << 22)
            if not chunk:
                break
            out_f.write(chunk)
            have += len(chunk)
            if _t.monotonic() - t0 > budget and have < info.file_size:
                return False, have
    return have == info.file_size, have


def read_user_file(entry: dict, path: Path, bbox=None, placetype: str | None = None, layer: str | None = None) -> tuple[object, list[str]]:
    """A file the person supplied for a user-supplied entry, read by the entry's declared layout (or by geo_io when it declares none); a box
    keeps what intersects it (with `delivery.quadkey_column`, a Parquet is first cut to the quadkeys over the box, so the world is not parsed)."""
    import geo_io
    d = entry.get("delivery") or {}
    suffix = path.suffix.lower()
    notes: list[str] = []
    if suffix == ".gz":
        tmp = Path(tempfile.mkdtemp(prefix="gmap-read-"))
        inner = gunzip(path, tmp / Path(path.stem).name)
        path, suffix = inner, inner.suffix.lower()
        notes.append("decompressed the gzip file")
    if d.get("layout") == "wof-sqlite" and suffix in (".db", ".sqlite", ".sqlite3"):
        return read_wof_sqlite(path, placetype, bbox)
    if bbox and suffix == ".parquet" and d.get("quadkey_column"):
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        col = d["quadkey_column"]
        pre = quadkey_prefixes(bbox)
        t = pq.read_table(path)
        if col not in t.column_names:
            raise FetchError(f"delivery.quadkey_column '{col}' is not in the file", gc.EXIT_LINT)
        qcol = pc.cast(t[col], "string")
        mask = None
        for p_ in pre:
            m = pc.starts_with(qcol, p_)
            mask = m if mask is None else pc.or_(mask, m)
        t = t.filter(mask) if mask is not None else t
        tmp = Path(tempfile.mkdtemp(prefix="gmap-read-"))
        cut = tmp / "cut.parquet"
        pq.write_table(t, cut)
        notes.append(f"kept the {t.num_rows} row(s) whose {col} starts with one of {len(pre)} quadkey(s) over the box")
        path = cut
    if declares_layout(d, suffix, path):
        g, table_only, _fmt, more = read_declared(d, path)
        notes += more
    else:
        lay = layer or d.get("layer")
        own = None
        if bbox and suffix in (".gpkg", ".fgb", ".zip"):          # 5.2.0: a national GeoPackage is read for the box only, never whole
            try:
                import pyogrio
                if suffix == ".zip":                                 # the one GeoPackage inside a publisher's zip: unpacked once beside it, then read by its index
                    import zipfile
                    with zipfile.ZipFile(path) as z:
                        inner = [i for i in z.infolist() if i.filename.lower().endswith(".gpkg") and ".." not in i.filename and not i.filename.startswith("/")]
                        if len(inner) == 1 and d.get("read_in_zip"):
                            # 5.22.0 (run day 6, item 16): a national GeoPackage too large to unpack (OS Open Zoomstack, 4.3 GB zipped) is read
                            # in place through GDAL's zip reader, the box only, by the layer's spatial index
                            vsi = f"/vsizip/{path.as_posix()}/{inner[0].filename}"
                            info = pyogrio.read_info(vsi, layer=lay)
                            crs = info.get("crs")
                            own_box = None
                            if crs:
                                t = gk.transformer("EPSG:4326", crs)
                                own_box = t.transform_bounds(*[float(v) for v in bbox], densify_pts=21)
                            g = pyogrio.read_dataframe(vsi, layer=lay, bbox=tuple(own_box) if own_box else None)
                            notes.append(f"read layer {lay or '(the first)'} of {inner[0].filename} inside the zip, for the box only ({len(g)} feature(s))")
                            import shapely as _sh
                            box_ = _sh.box(*[float(v) for v in bbox])
                            gg = gk.lonlat(g)
                            keep = gg.geometry.notna() & gg.geometry.intersects(box_)
                            notes.append(f"kept {int(keep.sum())} of {len(g)} feature(s) inside the box")
                            return g[keep.to_numpy()].copy(), notes
                        if len(inner) == 1:
                            dest = path.with_name(path.stem + "__" + Path(inner[0].filename).name)
                            if not dest.is_file() or dest.stat().st_size != inner[0].file_size:
                                if inner[0].file_size > 12 * 1024 ** 3:
                                    raise FetchError(f"{inner[0].filename} is {inner[0].file_size / 1e9:.1f} GB unpacked; unzip it yourself and give the .gpkg", gc.EXIT_REFUSED)
                                part = dest.with_suffix(".part")
                                # 5.21.2 (run day 6, item 16): on a small disk the unpack failed part-way, the error was swallowed below and
                                # the read fell through to the zip itself ("archive expands to 2087 MB; the limit is 2048 MB"), with a 1.8 GB
                                # .part left behind. Check the room first, and say the real cause.
                                free = shutil.disk_usage(dest.parent).free
                                if free < inner[0].file_size + (64 << 20):
                                    raise FetchError(f"{inner[0].filename} unpacks to {inner[0].file_size / 1e9:.1f} GB and {dest.parent} has "
                                                     f"{free / 1e9:.1f} GB free: put the zip on a disk with room (the project's folder) and read it "
                                                     "there, or unzip it yourself and give the .gpkg", gc.EXIT_REFUSED)
                                try:
                                    done, got = unpack_resumable(z, inner[0], part)
                                except OSError as err:
                                    with contextlib.suppress(OSError):
                                        part.unlink()
                                    raise FetchError(f"{inner[0].filename} could not be unpacked beside the zip ({err})", gc.EXIT_REFUSED) from err
                                if not done:
                                    raise FetchError(f"{inner[0].filename}: {got / 1e9:,.2f} of {inner[0].file_size / 1e9:,.2f} GB unpacked and kept; run the "
                                                     "same read again to continue (each call unpacks for a bounded time)", gc.EXIT_SERVICE)
                                part.replace(dest)
                                notes.append(f"unpacked {inner[0].filename} ({inner[0].file_size / 1e6:,.0f} MB) beside the zip, once")
                            path, suffix = dest, ".gpkg"
                if suffix != ".zip":
                    crs = pyogrio.read_info(str(path), layer=lay).get("crs")
                    if crs:
                        t = gk.transformer("EPSG:4326", crs)
                        own = t.transform_bounds(*[float(v) for v in bbox], densify_pts=21)
            except FetchError:
                raise
            except Exception:  # noqa: BLE001 - the whole layer is then read and cut below
                own = None
        r = geo_io.read(path, layer=lay, bbox=tuple(own) if own else None)
        g, table_only = r.gdf, False
        if own:
            notes.append(f"read layer {lay or '(the first)'} for the box only ({len(g)} feature(s))")
    if bbox and not table_only:
        import shapely
        box = shapely.box(*[float(v) for v in bbox])
        gg = gk.lonlat(g)
        keep = gg.geometry.notna() & gg.geometry.intersects(box)
        notes.append(f"kept {int(keep.sum())} of {len(g)} feature(s) inside the box")
        g = g[keep.to_numpy()].copy()
    return g, notes


def is_gtfs_zip(path: Path) -> bool:
    """5.24.5: a zip that is a GTFS feed (stops.txt with routes.txt or trips.txt, at the top or in one folder)."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            names = {Path(n).name.lower() for n in z.namelist() if n.count("/") <= 1}
    except (zipfile.BadZipFile, OSError):
        return False
    return "stops.txt" in names and bool({"routes.txt", "trips.txt"} & names)


def gtfs_layers_beside(feed: Path) -> list[str]:
    """5.25.6 (run 14, item 41): a GTFS feed fetched from the library came back as its stops only, so the STM's métro lines and stations were
    read by hand from the zip. Its routes (lines, one row a route with its colour) and its stations are written beside the cache as
    GeoPackages a job brings in with `gmap.py data add <need> --file <path> --tool ref_fetch`. -> the notes that name them."""
    out = []
    try:
        import gtfs
    except Exception:  # noqa: BLE001
        return out
    for kind in ("routes", "stations"):
        try:
            g, _n = gtfs.read_layer(feed, kind)
        except Exception as ex:  # noqa: BLE001 - one layer that cannot be read leaves the others
            out.append(f"the feed's {kind} could not be read ({type(ex).__name__}: {str(ex)[:120]})")
            continue
        if g is None or g.empty:
            continue
        dest = feed.with_name(feed.name.replace(".gtfs.zip", f".gtfs-{kind}.gpkg"))
        try:
            g.to_file(dest, driver="GPKG")
        except Exception as ex:  # noqa: BLE001
            out.append(f"the feed's {kind} could not be written ({type(ex).__name__})")
            continue
        out.append(f"the feed's {kind}: {len(g)} written as {dest.name} beside it (gmap.py data add <need> --file {dest} --tool ref_fetch)")
    return out


def gtfs_stops(path: Path):
    """The stops of a GTFS zip as points in EPSG:4326 (stop_id, stop_name, location_type and the rest of stops.txt as text)."""
    import zipfile
    import geopandas as gpd
    import pandas as pd
    with zipfile.ZipFile(path) as z:
        member = next(n for n in z.namelist() if Path(n).name.lower() == "stops.txt")
        with z.open(member) as f:
            df = pd.read_csv(f, dtype=str, encoding="utf-8-sig", keep_default_na=False)
    lat, lon = pd.to_numeric(df.get("stop_lat"), errors="coerce"), pd.to_numeric(df.get("stop_lon"), errors="coerce")
    ok = lat.notna() & lon.notna()
    df = df[ok].reset_index(drop=True)
    return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(lon[ok], lat[ok]), crs="EPSG:4326")


def _fetch_members(entry: dict, url: str, out: Path, tmp: Path, http=None) -> dict:
    """1.17.0: `delivery.remote_members` ({path, prefix, crc32}): only the named files of a large remote zip, read by byte ranges
    (remote_zip.py), each checked against the CRC-32 the archive records and the one the entry recorded."""
    import geo_io
    import remote_zip as rz
    d = entry.get("delivery") or {}
    rm = d["remote_members"]
    try:
        got = rz.extract(url, list(rm.get("path") or []), str(rm["prefix"]), tmp / "members", http=http, crc32=rm.get("crc32"), max_bytes=MAX_BYTES)
    except rz.RemoteZipError as ex:
        raise FetchError(f"{entry['id']}: {ex}", gc.EXIT_LINT if "CRC-32" in str(ex) else gc.EXIT_RUNTIME)
    files = [Path(f) for f in got["files"]]
    main = next((f for f in files if f.suffix.lower() in (".shp", ".gpkg", ".geojson", ".fgb", ".csv")), None)
    if main is None:
        raise FetchError(f"{entry['id']}: none of {', '.join(f.name for f in files)} is a data file", gc.EXIT_LINT)
    try:
        res = geo_io.read(main, layer=d.get("layer"))
    except geo_io.GeoIOError as ex:
        raise FetchError(f"{entry['id']}: {main.name} could not be read: {ex}", gc.EXIT_LINT)
    gdf = res.gdf
    exp = d.get("features")
    if exp and len(gdf) != exp:
        raise FetchError(f"{entry['id']}: {len(gdf)} features read, the entry says {exp}", gc.EXIT_LINT)
    geo_io.write(gdf, out, "geoparquet")
    return {"id": entry["id"], "rev": entry.get("rev"), "variant": None, "path": str(out), "cached": False, "url": url,
            "members": got["members"], "fetched_bytes": got["fetched_bytes"], "hash_checked": bool(rm.get("crc32")), "features": int(len(gdf)),
            "crs": str(gdf.crs), "format": res.format, "geometry": True,
            "notes": [f"read {', '.join(sorted(got['members']))} from the archive by byte ranges ({got['fetched_bytes'] / 1048576:.1f} MB fetched)"]}


def fetch(entry: dict, variant: str | None = None, refresh: bool = False, opener=None, http=None, store=None) -> dict:
    """Download the entry's file, verify it, read it whatever its format and cache it as GeoParquet.

    The format comes from the bytes (see sniff_suffix), checked against `delivery.format`, the URL and the Content-Type; a zip is read by what
    it holds (a shapefile, several shapefiles, a GeoJSON, a GeoPackage, a CSV: geo_io decides). A CSV with no coordinate columns is a table,
    not a layer: it is cached as plain Parquet with no geometry, and the record says so, so a join can use it.
    `http` (a SafeHTTP) sends the download through the public-address, byte and time caps (the MCP tool's route); an entry that needs a
    credential always goes that way, with the key added at send time."""
    import geo_io
    if entry.get("status") != "active":
        if entry.get("_scope") == "user":
            raise FetchError(f"your source {entry['id']} is a draft ({entry.get('_src_changed') or 'not tested yet'}): test it first with map-sources test "
                             f"{entry['id']}", gc.EXIT_REFUSED, "MAP-SRC-010")
        raise FetchError(f"{entry['id']} is {entry.get('status')}; only active entries are fetched", gc.EXIT_REFUSED)
    if (entry.get("delivery") or {}).get("mode") == "bundled":      # 5.25.15 (run 22, item 65): "delivered as bundled, not by fetch" left the
        f = str((entry.get("delivery") or {}).get("path") or (entry.get("delivery") or {}).get("file") or "")      # reader with no way on
        at = gc.plugin_root() / f if f and (gc.plugin_root() / f).is_file() else None
        raise FetchError(f"{entry['id']} ships with the plugin, so there is nothing to fetch: use it in a MapSpec as source: {{type: ref, id: "
                         f"{entry['id']}}}" + (f", or read the file at {at}" if at else ""), gc.EXIT_USAGE)
    if (entry.get("delivery") or {}).get("mode") != "fetch":
        raise FetchError(f"{entry['id']} is delivered as {(entry.get('delivery') or {}).get('mode')}, not by fetch", gc.EXIT_USAGE)
    if (entry.get("delivery") or {}).get("route"):       # 5.22.0: a large open file's own route (fetch_routes.py)
        return fetch_route(entry, variant=variant, refresh=refresh, http=http)
    if (entry.get("delivery") or {}).get("window"):      # 5.24.4 (run 11, item 32.2): its source.url is a web page, never the data
        raise FetchError(f"{entry['id']} is read for a window, never downloaded whole: ref_fetch with bbox=W,S,E,N, or window_read.py read "
                         f"{entry['id']} --bbox=W,S,E,N, or a MapSpec layer (source: {{type: ref, id: {entry['id']}}})", gc.EXIT_USAGE)
    import licence_ack as la                               # 3.7.0 (C7): a third party's licence is asked before its data is fetched
    if la.required(entry) and la.current(la.key_for(entry, variant)) is None:
        raise FetchError(f"MAP-LIC-018: {la.refusal(entry, variant=variant)}", gc.EXIT_REFUSED, "MAP-LIC-018")
    if not (entry.get("url_verified_on")):
        raise FetchError(f"{entry['id']} has no verified URL", gc.EXIT_REFUSED)
    if variant and (entry.get("delivery") or {}).get("years"):      # 5.25.17 (run 24, item 72): one file per year, read as one layer
        return fetch_years(entry, variant, refresh=refresh, opener=opener, http=http)
    if variant and _national_file(entry):
        return _fetch_state_cut(entry, variant, refresh=refresh, opener=opener, http=http, store=store)
    url, hash_applies = source_url(entry, variant)
    out = cache_dir() / cache_name(entry["id"], variant)
    if out.is_file() and not refresh:
        return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": True, "url": url}
    if offline() and opener is None and http is None:      # 5.24.0 (audit R-15): asked through no transport of the caller's, with the network off
        raise FetchError(f"offline (GMAP_OFFLINE=1): {entry['id']} is not in the cache and nothing is downloaded", gc.EXIT_REFUSED, "MAP-SVC-001")
    out.parent.mkdir(parents=True, exist_ok=True)
    import credentials as cr
    auth = credential_for(entry, url, store) if cr.entry_block(entry) else None
    if auth is not None and http is None:
        import ogc_http as oh
        http = oh.SafeHTTP(limits={"timeout_s": 120, "max_bytes": oh.CEILING["max_bytes"]})
    tmp = Path(tempfile.mkdtemp(prefix="gmap-fetch-"))
    if (entry.get("delivery") or {}).get("remote_members"):
        try:
            return _fetch_members(entry, url, out, tmp, http)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    try:
        raw = tmp / "download.bin"
        notes: list[str] = []
        from_github = False
        try:
            try:
                sha, ctype = download_safe(url, raw, http, auth) if http is not None else download_with_type(url, raw, opener)
            except FetchError as ex:
                today = replaced_year_file(entry, url, ex, http, opener) if hash_applies else None
                alt = today or mirror_of(url)
                if alt is None or auth is not None or not (today or mirror_worth(ex)):
                    raise
                # 5.24.3 (run day 12, i036.34): Natural Earth's CDN failed; the same file from Natural Earth's own S3 mirror. 5.25.11 (run 17,
                # issue ad): also when the CDN's host does not resolve here (the SafeHTTP route said MAP-SVC-020 and no mirror was tried), and
                # from Natural Earth's GitHub repository when the S3 mirror fails too
                try:
                    sha, ctype = download_safe(alt, raw, http, None) if http is not None else download_with_type(alt, raw, opener)
                    if today:
                        notes.append(f"the publisher has replaced {url.rsplit('/', 1)[-1]}; today's file for the same year was read: {today.rsplit('/', 1)[-1]}")
                        url, hash_applies = today, False
                    else:
                        notes.append(f"{urllib.parse.urlsplit(url).hostname} failed ({ex}); the same file came from Natural Earth's mirror {urllib.parse.urlsplit(alt).hostname}")
                except FetchError as ex2:
                    if not github_members_of(url) or not mirror_worth(ex2):
                        raise ex from None
                    sha, ctype = fetch_github_zip(url, raw, http, opener), "application/zip"
                    from_github = True
                    notes.append(f"{urllib.parse.urlsplit(url).hostname} and Natural Earth's mirror failed ({ex2}); the same release came from Natural "
                                 "Earth's GitHub repository (raw.githubusercontent.com), checked by its feature count (the entry's hash is the zip's)")
        finally:
            if auth is not None:
                auth.close()
        d = entry.get("delivery") or {}
        rolling = d.get("rolling") is True
        want = (entry.get("source") or {}).get("file_sha256")
        if hash_applies and want and sha != want and not from_github:
            if not rolling:
                raise FetchError(f"the downloaded file does not match the hash in {entry['id']} (got {sha[:12]}…, expected {want[:12]}…); the publisher may have replaced it. "
                                 "Not used: run ref-library verify, or ask for the entry to be refreshed", gc.EXIT_LINT)
            notes.append(f"the publisher rewrites this file in place (delivery.rolling); today's copy (SHA-256 {sha[:12]}…) differs from the one verified on "
                         f"{entry.get('url_verified_on')} ({want[:12]}…) and was used")
        with open(raw, "rb") as f:
            head = f.read(4096)
        name_url = url
        if head.startswith(b"\x1f\x8b"):                       # gzip (M13): read what it holds
            raw = gunzip(raw, tmp / "download.unz")
            with open(raw, "rb") as f:
                head = f.read(4096)
            name_url = re.sub(r"\.gz$", "", url.split("?")[0], flags=re.I)
            ctype = None
            notes.append("the download is gzip-compressed; it was decompressed and read as what it holds")
        suffix, more = choose_suffix(name_url, d.get("format"), ctype, head)
        notes += more
        src = tmp / f"download{suffix}"
        raw.rename(src)
        table_only = False
        try:
            gtfs_zip = suffix == ".zip" and is_gtfs_zip(src)
            if gtfs_zip:
                # 5.24.5 (run 13, item 38): a GTFS feed (Île-de-France Mobilités) was read by GDAL's GTFS driver, which builds lines from
                # shapes.txt and failed on an empty part ("Can't create MultiLineString with empty component"), so the source never left draft.
                # A feed is read as its stops (points); the zip itself is kept beside the cache for the transit tools (isochrone gtfs_feed=)
                gdf = gtfs_stops(src)
                fmt_read = "gtfs"
                keep = out.with_name(out.stem + ".gtfs.zip")
                shutil.copyfile(src, keep)
                notes.append(f"a GTFS feed: cached as its {len(gdf)} stop(s); the feed itself is kept as {keep.name} for transit travel times")
                notes += gtfs_layers_beside(keep)
            elif declares_layout(d, suffix, src):                # header-less text, several coordinate pairs, a plain Parquet (M13)
                gdf, table_only, fmt_read, more = read_declared(d, src, tmp)
                notes += more
            else:
                res = geo_io.read(src, layer=layer_for(entry, variant))
                gdf = res.gdf
                notes += [n.msg for n in res.notes if n.sev == "WARN" or n.id == "IO"]
                fmt_read = res.format
        except geo_io.AmbiguousColumns:
            if suffix not in (".csv", ".tsv", ".zip"):              # 1.17.0: a zip holding one CSV table (Auction 105's results) too
                raise
            import pandas as pd
            gdf = pd.read_csv(src, dtype=str, sep=None, engine="python", encoding="utf-8-sig",
                              compression="zip" if suffix == ".zip" else "infer")
            table_only, fmt_read = True, "csv"
            notes.append("the CSV has no coordinate columns; cached as a table without geometry (for joins), not as a layer")
        except geo_io.GeoIOError as ex:
            raise FetchError(f"{entry['id']}: the download could not be read as {suffix[1:]}: {ex}", gc.EXIT_LINT)
        notes += derive_columns(gdf, d.get("derive")) + coarse_note(url)
        fixed = fix_mojibake(gdf)
        if fixed:
            notes.append(f"text read twice as Latin-1 (mojibake such as 'MÃ©xico') repaired to UTF-8 in {', '.join(fixed)}")
        exp = d.get("features")
        if hash_applies and exp and len(gdf) != exp:
            tol = float(d.get("features_tolerance_pct", 5)) / 100.0 if rolling else 0.0
            if abs(len(gdf) - exp) > tol * exp:
                raise FetchError(f"{entry['id']}: {len(gdf)} features read, the entry says {exp}", gc.EXIT_LINT)
            notes.append(f"{len(gdf)} features read; the entry recorded {exp} on {entry.get('url_verified_on')} (a rolling file, within {tol * 100:g} percent)")
        if table_only:
            gdf.to_parquet(out, index=False)
        else:
            geo_io.write(gdf, out, "geoparquet")
        write_fetch_record(out, entry, url=url, sha256=sha, variant=variant, features=int(len(gdf)))
        return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": False, "url": url, "sha256": sha,
                "hash_checked": bool(hash_applies and want and not from_github), "features": int(len(gdf)), "crs": None if table_only else str(gdf.crs), "notes": notes,
                "format": fmt_read, "content_type": ctype, "geometry": not table_only}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


STATE_COLUMNS = ("STATEFP", "STATEFP20", "STATEFP10", "STATE_FIPS", "STATE", "STUSPS", "ST")


YEARS = re.compile(r"^(\d{4})(?:-(\d{4}))?$")


def years_variant(years: str | None, where: list[str] | None = None) -> str | None:
    """5.25.17: the variant of `--years 1996-2025 --where EVENT_TYPE=Tornado --where STATE=OKLAHOMA`."""
    if not years:
        return None
    return ";".join([str(years).strip(), *[str(w).strip() for w in where or []]])


def parse_years(entry: dict, variant: str) -> tuple[int, int, list[tuple[str, list[str]]]]:
    """(first, last, filters) of a years variant: YEAR or FIRST-LAST, then `;COLUMN=VALUE[|VALUE]` for each filter."""
    from datetime import date
    head, *rest = [p.strip() for p in str(variant).split(";")]
    m = YEARS.match(head)
    if not m:
        raise FetchError(f"{entry['id']} is one file per year: the variant is a year (2024) or a run of years (1996-2025), then ;COLUMN=VALUE for the rows "
                         f"to keep (1996-2025;EVENT_TYPE=Tornado;STATE=OKLAHOMA), not '{variant}'", gc.EXIT_USAGE)
    a, b = int(m[1]), int(m[2] or m[1])
    first = int(((entry.get("delivery") or {}).get("years") or {}).get("first") or 0)
    if a > b or a < first or b > date.today().year:
        raise FetchError(f"{entry['id']} holds the years {first} to {date.today().year}, first year before last; '{head}' is not in them", gc.EXIT_USAGE)
    known = [str(c) for c in (entry.get("delivery") or {}).get("columns") or []]
    filters = []
    for r in [x for x in rest if x]:
        col, eq, val = r.partition("=")
        if not eq or not val.strip():
            raise FetchError(f"'{r}' is not COLUMN=VALUE", gc.EXIT_USAGE)
        if known and col.strip().upper() not in {c.upper() for c in known}:
            raise FetchError(f"{entry['id']} has no column '{col.strip()}' (it has {', '.join(known)})", gc.EXIT_USAGE)
        filters.append((col.strip(), [v.strip().casefold() for v in val.split("|") if v.strip()]))
    return a, b, filters


def year_files(entry: dict, http=None, opener=None) -> dict[int, str]:
    """{year: address} read from the publisher's directory page (delivery.years: {listing, file}): a file replaced under a new creation date is
    still found, and the newest of two files for a year is used."""
    y = (entry.get("delivery") or {}).get("years") or {}
    tmp = Path(tempfile.mkdtemp(prefix="gmap-list-"))
    try:
        page = tmp / "listing.html"
        if http is not None:
            download_safe(str(y["listing"]), page, http)
        else:
            download_with_type(str(y["listing"]), page, opener)
        text = page.read_text(encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out: dict[int, tuple[str, str]] = {}
    for m in re.finditer(str(y["file"]), text):
        yr, made = int(m["year"]), m["made"]
        if yr not in out or made > out[yr][0]:
            out[yr] = (made, urllib.parse.urljoin(str(y["listing"]), m[0]))
    if not out:
        raise FetchError(f"{entry['id']}: the directory {y['listing']} lists no file of the expected name; the publisher may have changed it", gc.EXIT_LINT)
    return {k: v[1] for k, v in sorted(out.items())}


def replaced_year_file(entry: dict, url: str, ex: Exception, http=None, opener=None) -> str | None:
    """5.25.17 (run 24, item 72): the recorded address of a yearly file answered 404: NCEI replaces a year's file under a new creation date. The
    publisher's directory names today's file for the same year. None when the entry has no yearly files or the failure was another one."""
    y = (entry.get("delivery") or {}).get("years")
    m = re.search(str(y["file"]), url) if y and "404" in str(ex) else None
    return year_files(entry, http=http, opener=opener).get(int(m["year"])) if m else None


def fetch_years(entry: dict, variant: str, refresh: bool = False, opener=None, http=None) -> dict:
    """5.25.17 (run 24, item 72): an entry published as one file per year (`delivery.years`) read for a run of years as one layer. Thirty years of
    storm reports were thirty files the person had to find and join; the entry fetched one fixed year, whose address dies when NCEI revises it.
    Each year is read by the entry's own layout and filtered before the next is read, so the whole country's rows are never held at once."""
    import geo_io
    import geopandas as gpd
    import pandas as pd
    a, b, filters = parse_years(entry, variant)
    out = cache_dir() / cache_name(entry["id"], variant)
    if out.is_file() and not refresh:
        return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": True}
    if offline() and opener is None and http is None:
        raise FetchError(f"offline (GMAP_OFFLINE=1): {entry['id']} is not in the cache and nothing is downloaded", gc.EXIT_REFUSED, "MAP-SVC-001")
    files = year_files(entry, http=http, opener=opener)
    missing = [y for y in range(a, b + 1) if y not in files]
    if missing:
        raise FetchError(f"{entry['id']}: the publisher lists no file for {', '.join(map(str, missing))} (it has {min(files)} to {max(files)})", gc.EXIT_USAGE)
    out.parent.mkdir(parents=True, exist_ok=True)
    d = entry.get("delivery") or {}
    parts, names, digests, bare = [], [], hashlib.sha256(), 0
    for y in range(a, b + 1):
        tmp = Path(tempfile.mkdtemp(prefix="gmap-year-"))
        try:
            raw = tmp / "download.bin"
            sha = (download_safe(files[y], raw, http) if http is not None else download_with_type(files[y], raw, opener))[0]
            digests.update(sha.encode())
            with open(raw, "rb") as f:
                zipped = f.read(2) == b"\x1f\x8b"
            src = gunzip(raw, tmp / "year.csv") if zipped else raw.rename(tmp / "year.csv")
            g = read_declared(d, src, tmp)[0]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        by_name = {str(c).upper(): c for c in g.columns}
        for col, vals in filters:
            if col.upper() not in by_name:
                raise FetchError(f"{entry['id']}: the {y} file has no column '{col}'", gc.EXIT_LINT)
            g = g[g[by_name[col.upper()]].astype(str).str.strip().str.casefold().isin(vals)]
        bare += int((g.geometry.isna() | g.geometry.is_empty).sum()) if hasattr(g, "geometry") else 0
        names.append(files[y].rsplit("/", 1)[-1])
        parts.append(g)
    whole = pd.concat(parts, ignore_index=True)
    if not len(whole):
        raise FetchError(f"{entry['id']}: no row of {a} to {b} matches {'; '.join(c + '=' + '|'.join(v) for c, v in filters)}", gc.EXIT_USAGE)
    whole = gpd.GeoDataFrame(whole, geometry="geometry", crs=parts[0].crs)
    geo_io.write(whole, out, "geoparquet")
    listing = str(d["years"]["listing"])
    write_fetch_record(out, entry, url=listing, sha256=digests.hexdigest(), variant=variant, features=int(len(whole)))
    notes = [f"{b - a + 1} yearly file(s), {a} to {b}: {names[0]}" + (f" ... {names[-1]}" if len(names) > 1 else "")]
    if bare:
        notes.append(f"{bare} of {len(whole)} row(s) carry no usable coordinates; they are kept as rows without geometry")
    return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": False, "url": listing, "files": names,
            "features": int(len(whole)), "crs": str(whole.crs), "notes": notes, "format": "delimited text", "geometry": True}


def _national_file(entry: dict) -> bool:
    """One file for the whole country, with no per-state address (5.11.0)."""
    d = entry.get("delivery") or {}
    return not d.get("url_template") and not isinstance(d.get("files"), dict) and not d.get("variant_required") and not d.get("remote_members")


def _fetch_state_cut(entry: dict, variant: str, **kw) -> dict:
    """5.11.0: a state's rows of a national file: the whole file is fetched (and kept) once, then its rows whose state column holds the
    variant (a FIPS code, 53, or a postal code, WA) are kept as the variant's own cache."""
    if not VARIANT.match(str(variant)) and not re.fullmatch(r"[A-Za-z]{2}", str(variant)):
        raise FetchError(f"variant '{variant}' is not a state code (a FIPS code such as 53, or a postal code such as WA)", gc.EXIT_USAGE)
    out = cache_dir() / cache_name(entry["id"], variant)
    if out.is_file() and not kw.get("refresh"):
        return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": True, "cut_from": "the national file"}
    whole = fetch(entry, None, **kw)
    import geopandas as gpd
    import geo_io
    g = gpd.read_parquet(whole["path"])
    col = next((c for c in STATE_COLUMNS if c in g.columns), None)
    if col is None:
        raise FetchError(f"{entry['id']} has no per-variant file, and as one national file it has no state column ({', '.join(STATE_COLUMNS[:4])} ...) to cut by; "
                         "fetch it without --variant and clip it to the map's region", gc.EXIT_USAGE)
    vals = g[col].astype(str).str.upper()
    cut = g[vals == str(variant).upper()]
    if not len(cut):
        raise FetchError(f"{entry['id']}: no row has {col} = {variant}", gc.EXIT_USAGE)
    geo_io.write(cut, out, "geoparquet")
    return {"id": entry["id"], "rev": entry.get("rev"), "variant": variant, "path": str(out), "cached": False, "features": int(len(cut)),
            "notes": [f"{entry['id']} is one national file: the {len(cut)} rows with {col} = {variant} were kept as this variant (the whole file is "
                      "cached too)"], "geometry": True, "url": whole.get("url")}


def read_main(e: dict, a) -> int:
    """`ref_fetch.py read ID FILE`: the person's own copy of a user-supplied (or any) entry, read by its declared layout into a layer file."""
    import geo_io
    if not a.file and (e.get("delivery") or {}).get("route"):          # 5.22.0: the file its route fetched
        bb = [float(v) for v in a.bbox.split(",")] if a.bbox else None
        found = route_file(e, bb, getattr(a, "variant", None))
        if found is None:
            print(f"{e['id']} has not been fetched yet: ref_fetch.py fetch {e['id']}" + (" --variant CC" if (e.get('delivery') or {}).get('route') == 'wof-country' else "")
                  + " (it continues across calls), then read it", file=sys.stderr)
            return gc.EXIT_USAGE
        a.file = str(found)
    if not a.file:
        print("read needs the file you supplied: ref_fetch.py read ENTRY_ID FILE", file=sys.stderr)
        return gc.EXIT_USAGE
    src = Path(a.file).expanduser()
    if not src.is_file():
        print(f"no such file: {src}", file=sys.stderr)
        return gc.EXIT_USAGE
    bbox = [float(v) for v in a.bbox.split(",")] if a.bbox else None
    if bbox is not None and len(bbox) != 4:
        print("--bbox is four numbers: W,S,E,N", file=sys.stderr)
        return gc.EXIT_USAGE
    g, notes = read_user_file(e, src, bbox, placetype=a.placetype, layer=getattr(a, "layer", None))
    out = Path(a.out).expanduser() if a.out else src.with_name(re.sub(r"\.(gz|zip)$", "", src.name).split(".")[0] + "-read.parquet")
    if hasattr(g, "geometry") and getattr(g, "crs", None) is not None:
        geo_io.write(g, out, "geoparquet" if out.suffix.lower() == ".parquet" else None)
    else:
        g.to_parquet(out, index=False)
    lic = (e.get("license") or {})
    try:                                                 # 5.22.0: the read file is the entry's own data (lineage.py)
        import lineage
        lineage.note(out, [f"ref:{e['id']}", str(src)], "ref_fetch read")
    except Exception:  # noqa: BLE001
        pass
    print(json.dumps({"id": e["id"], "file": src.name, "out": str(out), "rows": int(len(g)), "notes": notes, "license": lic.get("class"),
                      "attribution": lic.get("attribution_text"), "draw_it": f"source: {{type: file, path: {out.name}}} with provenance from {e['id']}"}, indent=2))
    return gc.EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("op", choices=["fetch", "status", "read", "plan"])
    ap.add_argument("id")
    ap.add_argument("file", nargs="?", help="read: the file you supplied for the entry")
    ap.add_argument("--variant")
    ap.add_argument("--level", help="a service entry's level (state, county, tract, \"block group\"), from its delivery.requests")
    ap.add_argument("--credentials-dir", help="the credential folder, when it is connected to this session (the fallback route)")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--out", help="read: where to write the layer (GeoParquet, GeoPackage or GeoJSON by extension); default <file>-read.parquet beside it")
    ap.add_argument("--bbox", help="read: keep what intersects W,S,E,N (write --bbox=-112.4,33.2,-111.6,33.8)")
    ap.add_argument("--layer", help="read (5.2.0): the layer of a GeoPackage to read, when the entry holds several (its delivery.layers lists them)")
    ap.add_argument("--placetype", help="read, a Who's On First database (1.17.0): the placetype to read (region, county, locality, ...)")
    ap.add_argument("--years", help="fetch, an entry published as one file per year (5.25.17): a year or a run of years, 1996-2025")
    ap.add_argument("--where", action="append", metavar="COLUMN=VALUE", help="with --years: keep the rows whose column holds the value (VALUE|VALUE for several)")
    ap.add_argument("--time-budget-s", type=float, help="fetch, an entry with a route (5.22.0): the seconds this call may download for (default 140); "
                                                        "the next call continues")
    a = ap.parse_args(argv)
    import credentials as cr
    try:
        e = find_entry(a.id)
    except FetchError as ex:
        print(str(ex), file=sys.stderr)
        return ex.code
    if a.where and not a.years:
        print("ref_fetch: --where goes with --years (an entry published as one file per year)", file=sys.stderr)
        return gc.EXIT_USAGE
    if a.years:
        if not (e.get("delivery") or {}).get("years"):
            print(f"ref_fetch: {a.id} is not published as one file per year, so it takes no --years", file=sys.stderr)
            return gc.EXIT_USAGE
        a.variant = years_variant(a.years, a.where)
    with cr.value_scope() as vs:
        try:
            if a.op == "status":
                # 5.25.13 (run 20, issue 59-11): status joined level then variant as typed ("adm1-BGD") while fetch keeps the file as
                # "bgd-adm1", so a fetched file was reported as not cached; the variant is put the way fetch puts it
                v_, l_ = normalise_variant(e, a.variant, a.level)
                tags = [t for t in dict.fromkeys(("-".join(x for x in (str(v_).lower() if v_ else None, l_) if x) or None, str(v_).lower() if v_ else None,
                                                  v_, "-".join(x for x in (a.level, a.variant) if x) or None)) if t] or [None]
                p = next((q for q in (cached_path(e, t) for t in tags) if q), None)
                print(json.dumps({"id": a.id, "cached": bool(p), "path": str(p) if p else None}, indent=2))
                return gc.EXIT_OK
            if a.op == "read":
                return read_main(e, a)
            if a.op == "plan":
                print(json.dumps(run_card(e, a.variant, a.level), indent=2))
                return gc.EXIT_OK
            store = cr.Store(a.credentials_dir) if a.credentials_dir else None
            # 5.21.7 (run day 8, item 22): read's options given to fetch were ignored without a word; fetch keeps the whole file in the cache
            if (e.get("delivery") or {}).get("route"):        # 5.22.0: a route takes the box (Open Buildings, WOF) and a time budget
                bb = [float(v) for v in a.bbox.split(",")] if a.bbox else None
                got = fetch_route(e, variant=a.variant, bbox=bb, refresh=a.refresh, time_budget_s=a.time_budget_s)
                print(json.dumps(got, indent=2, default=str))
                if got.get("done") is False:               # a part of the file read as a success to a script that looks at the exit code alone
                    print(f"ref_fetch: NOT FINISHED, part of {a.id} is here. Give the same command again to go on from it", file=sys.stderr)
                    return gc.EXIT_SERVICE
                return gc.EXIT_OK
            unused = [f"--{k}" for k in ("bbox", "out", "layer", "placetype") if getattr(a, k, None)]
            if a.op == "fetch" and unused:
                # 5.25.13 (run 20, issue 59-11): the hint left out read's FILE, so following it failed ("read needs the file you supplied")
                print(f"ref_fetch: {', '.join(unused)} {'is' if len(unused) == 1 else 'are'} for read; fetch puts the whole file in the cache. "
                      f"Then cut it: ref_fetch.py read {a.id} <the cached file, from ref_fetch.py status {a.id}"
                      f"{' --variant ' + a.variant if a.variant else ''}{' --level ' + a.level if a.level else ''}> "
                      f"{' '.join(u + '=...' for u in unused)}", file=sys.stderr)
            print(json.dumps(vs.clean(fetch_entry(a.id, a.variant, a.level, a.refresh, store=store)), indent=2, default=str))
            return gc.EXIT_OK
        except FetchError as ex:
            print(f"ref_fetch: {vs.clean(str(ex))}" + (f" ({ex.rule})" if ex.rule else ""), file=sys.stderr)
            return ex.code


if __name__ == "__main__":
    sys.exit(main())
