#!/usr/bin/env python3
"""themes: what a thing is, and every library entry that serves it (4.2.0; library/themes.yaml).

    themes.py list                                  the themes and how many sources each has
    themes.py find WORDS...                         the themes a phrase names ("cell towers", "night lights")
    themes.py show THEME [--geography us-az] [--audience external] [--format json|text]
                                                    every candidate for a theme, in the order to consider them, with its licence, how it is
                                                    delivered, the key it needs and where it can be fetched from
    themes.py check                                 active data entries in no theme, and themes with fewer than two sources

A request for "cell sites" used to find the one entry with those words in its title. `show` lists every source the library holds for the
theme, so the one taken is chosen with the others in view; `compare: true` on a theme says to count each candidate in the map's window
first. Standard library and PyYAML only: it reads files on this computer and reaches no network.
"""
from __future__ import annotations

import argparse
import fnmatch
import functools
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))

THEMES_FILE = HERE.parent / "library" / "themes.yaml"
HOST_MODES = {"service": "cloud or computer", "fetch": "cloud or computer", "bundled": "here (shipped with the plugin)", "user-supplied": "a file you bring"}
CLOUD_BLOCKED = ("overpass", "ohsome", "nominatim", "geofabrik")       # hosts the cloud workspace's egress does not reach (execution-routes.yaml)
# 5.20.0 (run day 2, item 5): the data tools that read with one of the person's keys, for an entry that names the tool and not the key (the FCC
# BDC summary was "read for the window from the cloud workspace"; fcc_bdc needs the fcc-bdc key, which is on the person's computer)
TOOL_KEYS = {"fcc_bdc": "fcc-bdc", "census_query": "census"}


def load(path: Path | None = None) -> dict:
    import yaml
    return yaml.safe_load(Path(path or THEMES_FILE).read_text(encoding="utf-8")) or {}


def _entries(scope: str = "all") -> list[dict]:
    import ref_library as rl
    return [e for e in rl.all_entries(scope) if str(e.get("id", "")).startswith("ref.")]


def is_data(e: dict) -> bool:
    return str(e.get("type") or "") not in ("map-type", "template", "palette", "symbol-set") and not re.match(r"^ref\.(map-type|template|palette|symbol-set|style)\.", str(e.get("id")))


def members(theme: dict, entries: list[dict]) -> list[dict]:
    """The theme's entries in its own order (a pattern's matches by id), each once."""
    out, seen = [], set()
    by_id = {str(e["id"])[4:]: e for e in entries}
    for pat in theme.get("entries") or []:
        hits = [pat] if pat in by_id else sorted(i for i in by_id if fnmatch.fnmatchcase(i, pat))
        for i in hits:
            if i not in seen:
                seen.add(i)
                out.append(by_id[i])
    return out


def find(words: str, doc: dict | None = None) -> list[tuple[str, int]]:
    """[(theme, score)] for a phrase: a whole theme word or phrase found in it scores by its length, so "cell towers" beats "towers"."""
    doc = doc or load()
    q = " " + re.sub(r"[^a-z0-9#]+", " ", str(words).lower()).strip() + " "
    out = []
    for name, th in (doc.get("themes") or {}).items():
        best = 0
        for w in [name.replace("-", " "), *(th.get("words") or [])]:
            # 5.25.7 (run 16, issue 48-6): a word with a hyphen ("built-up") never matched, since the phrase's hyphens are read as spaces
            w_ = " " + re.sub(r"[^a-z0-9#]+", " ", str(w).lower()).strip() + " "
            # 5.20.0 (run day 1, item 2): a plural in -ies ("municipalities" for "municipality") is the word too
            if w_ in q or (w_.rstrip() + "s ") in q or (w_.rstrip().endswith("y") and (w_.rstrip()[:-1] + "ies ") in q):
                best = max(best, len(w_.strip()))
        if best:
            out.append((name, best))
    return sorted(out, key=lambda x: (-x[1], x[0]))


def _covers(e: dict, geography: str | None) -> bool:
    if not geography:
        return True
    geos = [str(g) for g in ((e.get("tags") or {}).get("geography") or [])]
    if not geos and str(e.get("type") or "") == "basemap-provider":
        geos = ["world"]          # 5.24.2 (run 11, item 31.2): a tile service with no place tag serves the world (Protomaps listed nowhere)
    try:
        import ref_select as rs
        return rs.geo_cover(geos, geography.lower(), _regions()) is not None
    except Exception:  # noqa: BLE001 - without the vocabulary, a plain prefix test
        g = geography.lower()
        return any(x == "world" or g == x or g.startswith(x + "-") or x in ("north-america",) for x in geos)


@functools.lru_cache(maxsize=1)
def _regions() -> dict:
    import library_lint as ll
    import ref_library as rl
    import ref_select as rs
    tags, _types = ll.load_vocab(rl.shipped_lib())
    return rs.regions(tags)


def _public(audience) -> bool:
    import ref_select as rs
    return rs.is_public(audience)


def _audience_reasons(e: dict, audience) -> list[str]:
    try:
        import ref_select as rs
        return rs.audience_reasons(e, audience)
    except Exception:  # noqa: BLE001 - without the selector the entry's own flag is the test, for every public audience
        lic = e.get("license") or {}
        return ["license_class: external_ok is false"] if (audience != "internal" and lic.get("external_ok") is False) else []


_REACH: dict[str, bool] = {}


def entry_host(e: dict) -> str:
    """The host an entry's data comes from: its declared API host, its download address, or its service profile's address.

    5.25.13 (run 20, issue 60-3): the source address is often the publisher's home or terms page (OpenHistoricalMap's copyright page on
    openhistoricalmap.org), not the host the data comes from (overpass-api.openhistoricalmap.org), so the delivery's own host is read first."""
    import urllib.parse
    dl = e.get("delivery") or {}
    api = dl.get("api")
    api_host = str((api.get("host") if isinstance(api, dict) else "") or "").strip().lower()      # some entries write api: as a word
    if api_host:
        return api_host
    url = str(dl.get("url") or (e.get("source") or {}).get("url") or "")
    if dl.get("mode") == "service" and dl.get("profile"):
        try:
            import service_registry as sr
            prof = sr.load(dl["profile"]) if hasattr(sr, "load") else None
            url = str((prof or {}).get("base_url") or url)
        except Exception:  # noqa: BLE001 - no profile: the source address stands
            pass
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def keyless_requests(e: dict) -> list[str]:
    """5.25.13 (run 20, issue 58-3): the requests of a keyed entry that need no key (opentransportdata's GTFS file beside its OJP API)."""
    reqs = (((e.get("delivery") or {}).get("read") or {}).get("requests") or {})
    return sorted(k for k, v in reqs.items() if isinstance(v, dict) and v.get("keyless"))


def _keyless_host(e: dict, name: str) -> str:
    import urllib.parse
    dl = e.get("delivery") or {}
    url = str((dl.get("requests") or {}).get(name) or dl.get(name) or "")
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def cloud_unreachable(host: str, untried: bool = False) -> bool:
    """5.25.12 (55-21): True when this is a cloud workspace and an HTTPS request to the host is refused or does not connect within a few seconds.
    Never probed on the person's computer, offline, under tests, or with GMAP_NO_REACH_PROBE=1; each host is tried once a session."""
    import os
    # 5.25.13: `untried` is the answer when no probe is made (offline, under tests, GMAP_NO_REACH_PROBE=1): a host on the usually-blocked
    # list stays out of reach then, as before 5.25.13; any other host is taken as reachable
    if not host:
        return False
    if os.environ.get("GMAP_OFFLINE") == "1" or os.environ.get("GMAP_NO_REACH_PROBE") == "1" or os.environ.get("PYTEST_CURRENT_TEST"):
        return untried
    try:
        import env_probe
        if not env_probe.cloud_workspace():
            return False
    except Exception:  # noqa: BLE001
        return False
    if host not in _REACH:
        import urllib.error
        import urllib.request
        try:
            urllib.request.urlopen(urllib.request.Request(f"https://{host}/", method="HEAD", headers={"User-Agent": "geo-spatial-mapping reach probe"}),
                                   timeout=REACH_TIMEOUT_S).close()
            _REACH[host] = True
        except urllib.error.HTTPError as ex:              # the host answered (404, 405): reachable; a proxy's refusal is a 403 naming the allowlist
            body = b""
            try:
                body = ex.read(400) or b""
            except Exception:  # noqa: BLE001
                pass
            _REACH[host] = not (ex.code in (403, 407) and (b"allowlist" in body.lower() or "proxy" in str(ex.headers.get("Server", "")).lower()))
        except Exception:  # noqa: BLE001 - refused, unresolved or timed out
            _REACH[host] = False
    return not _REACH[host]


REACH_TIMEOUT_S = 4


def already_here(e: dict) -> bool:
    """5.25.16 (run 23, item 67): the source's file or table is in the cache already (fetched on the computer and brought over, or read in an
    earlier session). The sheet stopped the job with "ask the person to link the computer" for files that lay beside it."""
    import gmap_common as gc
    eid, tool = str(e.get("id")), (e.get("delivery") or {}).get("tool")
    try:
        if tool == "census_query":
            return any((gc.outputs_dir() / "cache" / "census").glob("acs-*.parquet"))
        return any(p.stem == eid or p.stem.startswith(eid + "__") for p in (gc.outputs_dir() / "cache" / "library").glob("ref.*.parquet"))
    except OSError:
        return False


def candidate(e: dict, audience: str | None = None) -> dict:
    dl = e.get("delivery") or {}
    lic = e.get("license") or {}
    cred = dl.get("requires_credential") or e.get("requires_credential") or ({"name": TOOL_KEYS[dl["tool"]]} if dl.get("tool") in TOOL_KEYS else {})
    mode = str(dl.get("mode") or "-")
    eid = str(e.get("id"))
    where = HOST_MODES.get(mode, "-")
    keyless = keyless_requests(e) if cred else []
    if cred and keyless:
        # 5.25.13 (run 20, issue 58-3): a keyed entry with a keyless request is not the computer's alone: that request comes from here too
        kh = _keyless_host(e, keyless[0])
        where = ("the person's computer (it holds the key; its keyless " + ", ".join(keyless) + " request cannot be reached from the cloud workspace today)"
                 if kh and cloud_unreachable(kh) else "cloud or computer (" + ", ".join(keyless) + " needs no key; the rest needs the person's key)")
    elif cred:
        where = "the person's computer (it holds the key)"
    elif any(h in eid for h in CLOUD_BLOCKED) and (not entry_host(e) or cloud_unreachable(entry_host(e), untried=True)):
        # 5.25.13 (run 20, issue 58-2): the list names hosts that usually do not answer the cloud workspace; one that does answer today is offered
        where = "the person's computer (the cloud workspace cannot reach it)"
    elif mode in ("service", "fetch") and cloud_unreachable(entry_host(e)):
        # 5.25.12 (run 19, issue 55-21): StatCan's and NRCan's services were offered 'from: cloud or computer' in a cloud workspace whose
        # network does not reach them; the host is tried once (a few seconds) and the sheet says where it can come from
        where = "the person's computer (the cloud workspace cannot reach it today)"
    if where.startswith("the person's computer") and already_here(e):
        where = "here (read before and kept in this folder's cache)"
    ok = True
    why = None
    asks = False
    try:                                                   # 5.2.0: a use the person acknowledged for their own licence opens the source for them
        import licence_ack as la
        if la.required(e) and not la.required(e).get("per_variant"):
            asks = True
            lic = la.effective(lic, la.current(eid))
    except Exception:  # noqa: BLE001
        pass
    # 5.24.0 (spec one-contract W7; audit R-03, R-17): the sheet's own test (`external_ok is False`, for the word `external` only) was
    # weaker than the library's, so restricted NUTS was the DEFAULT for an external map and nothing was flagged for a regulatory one.
    # The sheet asks the library's gate: licence class and flags, the entry's audience tags and its confidentiality.
    reasons = _audience_reasons(e, audience) if audience else []
    if any("is not acknowledged yet" in r for r in reasons) and (not _public(audience) or lic.get("external_ok") is not False):
        # a source that asks the licence pop-up is still a choice: the build asks the person before it is drawn (MAP-LIC-018)
        reasons = [r for r in reasons if "is not acknowledged yet" not in r]
    if reasons:
        ok, why = False, ("its terms keep it to internal maps unless the person says theirs cover publication (the licence pop-up, licence_acknowledge)" if asks
                          else "its licence keeps it to internal maps" if any(r.startswith("license_class") for r in reasons)
                          else "; ".join(reasons))
    return {"id": eid, "title": e.get("title"), "delivery": mode, "license": lic.get("class"), "key": (cred.get("name") if isinstance(cred, dict) else None),
            "fetch_from": where, "needs_computer": where.startswith("the person's computer"), "brings_file": mode == "user-supplied", "audience_ok": ok, "audience_note": why, "status": e.get("status"),
            "geography": (e.get("tags") or {}).get("geography") or [], "scale": (e.get("tags") or {}).get("scale") or []}


def show(name: str, geography: str | None = None, audience: str | None = None, doc: dict | None = None, entries: list[dict] | None = None,
         all_places: bool = False, asked: str | None = None) -> dict:
    doc = doc or load()
    th = (doc.get("themes") or {}).get(name)
    if th is None:
        raise KeyError(name)
    ents = entries if entries is not None else _entries()
    mem = [e for e in members(th, ents) if e.get("status") == "active"]
    cov = [e for e in mem if _covers(e, geography)]
    folded = []
    # 5.20.0 (run day 2, item 5): a theme marked local_first lists its worldwide sources only for a place none of its own sources covers. A
    # West Virginia map's boundary need listed geoBoundaries, GADM and the disputed lines beside the Census counties.
    if th.get("local_first") and geography and geography != "world" and not all_places:
        g0 = geography.lower()
        own = [e for e in cov if any(g == g0 or g0.startswith(g + "-") for g in (str(x).lower() for x in ((e.get("tags") or {}).get("geography") or [])))]
        if own:
            # 5.25.10 (run day 18, issue 52-1): the need's words name a kind the place's own sources do not hold (French communes:
            # IGN has departments and regions only), so the worldwide sources of that kind stay on the sheet
            pref = prefer_for(name, asked, doc=doc) if asked else []
            keep = ([e for e in cov if e not in own and _preferred(str(e["id"]), pref)]
                    if pref and not any(_preferred(str(e["id"]), pref) for e in own) else [])
            folded = [str(e["id"]) for e in cov if e not in own and e not in keep]
            cov = own + keep
    here = [candidate(e, audience) for e in cov]
    return {"theme": name, "says": th.get("says"), "compare": bool(th.get("compare")), "note": th.get("note"), "gap": th.get("gap"),
            "geography": geography, "candidates": here, "elsewhere": len(mem) - len(here) - len(folded), "folded": folded,
            **({"osm_tags": list(th["osm_tags"])} if th.get("osm_tags") else {})}


def osm_tags(name: str, doc: dict | None = None, asked: str | None = None) -> list[str]:
    """5.20.0 (run day 2, item 4): the OpenStreetMap tags a theme names for osm_fetch (places-names: natural=peak, natural=glacier).
    5.24.3 (run day 12, i034.11): the need's own words pick a narrower set where the theme names one (`osm_tags_by`): "island names" asks
    for place=island and place=islet, which Natural Earth and GeoNames' towns do not carry for small islands (Thirasia, Nea Kameni)."""
    th = ((doc or load()).get("themes") or {}).get(name) or {}
    words = set(re.split(r"[^a-z]+", str(asked or "").lower())) - {""}
    for grp in th.get("osm_tags_by") or []:
        if isinstance(grp, dict) and words & {str(w).lower() for w in grp.get("words") or []}:
            return [str(t) for t in grp.get("tags") or []]
    return [str(t) for t in th.get("osm_tags") or []]


TIERS = ("world", "national", "regional", "state", "metro", "local")


def tier_of_span(km: float | None) -> str | None:
    """5.20.0 (audit A6): the scale tier of a map from its window's longest side: world, national, regional, state, metro, local."""
    if km is None:
        return None
    return ("world" if km > 8000 else "national" if km > 2500 else "regional" if km > 1000 else "state" if km > 150 else "metro" if km > 15 else "local")


def prefer_for(name: str, *words, doc: dict | None = None) -> list[str]:
    """5.22.0 (run day 4, items 10 and 11; run days 4 and 5, items 13 and 15): the entry patterns of the theme's `prefer` group that the
    need's words name ("towns" the populated places, "summits" GNIS and OpenStreetMap, "rivers" the river lines), the first words that name
    one deciding; [] when none does."""
    th = ((doc or load()).get("themes") or {}).get(name) or {}
    for w in words:
        q = " " + re.sub(r"[^a-z0-9]+", " ", str(w or "").lower()).strip() + " "
        if not q.strip():
            continue
        for grp in th.get("prefer") or []:
            if any((" " + re.sub(r"[^a-z0-9]+", " ", str(x).lower()).strip() + " ") in q for x in grp.get("words") or []):
                return [str(x) for x in grp.get("entries") or []]
    return []


def apart_for(name: str, *words, doc: dict | None = None) -> list[str]:
    """5.25.6 (run 13, item 37): the entry patterns of the theme's other `prefer` groups when the group the need's words name says `apart:
    true` (a flood need is not served by earthquakes); [] otherwise. The flood need's first offer was USGS earthquakes."""
    th = ((doc or load()).get("themes") or {}).get(name) or {}
    groups = th.get("prefer") or []
    for w in words:
        q = " " + re.sub(r"[^a-z0-9]+", " ", str(w or "").lower()).strip() + " "
        if not q.strip():
            continue
        for grp in groups:
            if any((" " + re.sub(r"[^a-z0-9]+", " ", str(x).lower()).strip() + " ") in q for x in grp.get("words") or []):
                if not grp.get("apart"):
                    return []
                mine = {str(x) for x in grp.get("entries") or []}
                return sorted({str(x) for g in groups if g is not grp for x in g.get("entries") or []} - mine)
    return []


def _paid_only(e: dict) -> bool:
    """5.25.6: an entry whose credential block (or the entry itself) says `free: false`."""
    if e.get("free") is False:
        return True
    rc = (e.get("delivery") or {}).get("requires_credential")
    return isinstance(rc, dict) and rc.get("free") is False


def _preferred(eid: str, prefer: list[str]) -> bool:
    i = eid[4:] if eid.startswith("ref.") else eid
    return any(fnmatch.fnmatchcase(i, p) for p in prefer)


def rank(cands: list[dict], entries: dict, geography: str | None, tier: str | None, keys_ready=None, computer_linked: bool = True,
         prefer: list[str] | None = None, countries: list[str] | None = None, apart: list[str] | None = None) -> list[dict]:
    """5.20.0 (audit A6): the candidates in the order to take them, best first, each with its `score` and `why`: the source made for this
    place (us-az over us over world), the one drawn at this map's scale (a state map takes 1:500,000 counties, a national map 1:20,000,000;
    a source whose finest scale is coarser than the map's is put back), one that can be fetched here and now (no key missing, no computer
    needed when none is linked), one the audience may see, and one the library marks authoritative. Stable: ties keep the library's order."""
    g = (geography or "").lower()
    out = []
    for i, c in enumerate(cands):
        e = entries.get(c["id"]) or {}
        tags = e.get("tags") or {}
        geos = [str(x).lower() for x in tags.get("geography") or []]
        sc, why = 0.0, []
        if g and g in geos:
            sc += 3; why.append(f"made for {g}")
        elif g and any(g.startswith(x + "-") for x in geos):
            sc += 2; why.append(f"covers {g.split('-')[0]}")
        elif "world" in geos:
            why.append("worldwide")
        scales = [str(x).lower() for x in tags.get("scale") or []]
        if tier and scales:
            ti = TIERS.index(tier) if tier in TIERS else None
            idx = [TIERS.index(x) for x in scales if x in TIERS]
            if tier in scales:
                sc += 3; why.append(f"drawn for a {tier} map")
                if ti is not None and idx and max(idx) > ti:
                    sc += 1
            elif ti is not None and idx and max(idx) < ti:
                sc -= 3; why.append(f"too coarse for a {tier} map")
            elif ti is not None and idx and min(idx) > ti:
                sc -= 1; why.append(f"finer than a {tier} map needs")
        if not c.get("audience_ok", True):
            sc -= 10; why.append("not for this audience")
        if c.get("key") and keys_ready is not None and str(c["key"]).lower() not in keys_ready:
            sc -= 1; why.append(f"needs the {c['key']} key")
        if c.get("needs_computer") and not computer_linked:
            sc -= 2; why.append("needs the person's computer")
        if c.get("brings_file"):
            sc -= 2; why.append("a file the person brings")
        if _paid_only(e):
            # 5.25.6 (run 14, item 38): Navitia, paid only since December 2026, stayed the first rail-transit source for France
            sc -= 3; why.append("paid plans only")
        if "authoritative" in [str(x).lower() for x in tags.get("quality") or []]:
            sc += 0.5
        if prefer and _preferred(str(c["id"]), prefer):
            sc += 4; why.append("the kind the need names")
        elif apart and _preferred(str(c["id"]), apart):
            sc -= 4; why.append("a different kind than the need names")
        if countries and len(countries) > 1 and geos and "world" not in geos:
            # 5.22.0 (run day 4, items 10 and 11): TIGER's primary roads (US only) were the default for a US, Canada and Mexico window
            have = [cc for cc in countries if _covers(e, cc.lower())]
            if len(have) < len(countries):
                sc -= 4; why.append(f"covers {', '.join(have) or 'none'} of the window's {', '.join(countries)}")
        out.append((-sc, i, {**c, "score": round(sc, 1), "why": "; ".join(why)}))
    return [c for _s, _i, c in sorted(out, key=lambda t: (t[0], t[1]))]


def check(doc: dict | None = None, entries: list[dict] | None = None) -> dict:
    doc = doc or load()
    ents = [e for e in (entries if entries is not None else _entries("shipped")) if e.get("status") == "active" and is_data(e)]
    covered: set[str] = set()
    thin, empty = [], []
    for name, th in (doc.get("themes") or {}).items():
        mem = [e for e in members(th, ents)]
        covered |= {str(e["id"]) for e in mem}
        if not mem:
            empty.append(name)
        elif len(mem) < 2:
            thin.append(name)
    missing = sorted(str(e["id"]) for e in ents if str(e["id"]) not in covered)
    return {"themes": len(doc.get("themes") or {}), "entries": len(ents), "in_no_theme": missing, "one_source": sorted(thin), "no_source": sorted(empty),
            "gaps": {n: t["gap"] for n, t in (doc.get("themes") or {}).items() if t.get("gap")}}


def text_of(s: dict) -> str:
    L = [f"{s['theme']}: {s['says']}" + (f" (in {s['geography']})" if s.get("geography") else "")]
    if s.get("compare"):
        L.append("  count each candidate in the map's window before choosing: they differ in how complete they are")
    if s.get("note"):
        L.append(f"  note: {s['note']}")
    for i, c in enumerate(s["candidates"], 1):
        L.append(f"  {i}. {c['id']}  [{c['license']}, {c['delivery']}" + (f", key {c['key']}" if c["key"] else "") + f"]  fetch from: {c['fetch_from']}"
                 + ("" if c["audience_ok"] else f"  (not for this audience: {c['audience_note']})"))
        L.append(f"     {c['title']}")
    if not s["candidates"]:
        L.append("  no library source covers this place for the theme: hand over to geo-find-data")
    if s.get("elsewhere"):
        L.append(f"  {s['elsewhere']} more source(s) of this theme cover other places")
    if s.get("gap"):
        L.append(f"  not in the library yet: {s['gap']}")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("op", choices=["list", "find", "show", "check"])
    ap.add_argument("words", nargs="*")
    ap.add_argument("--geography")
    ap.add_argument("--audience", choices=["any", "internal", "external", "regulatory"])
    ap.add_argument("--format", choices=["json", "text"], default="text")
    a = ap.parse_args(argv)
    doc = load()
    if a.op == "list":
        ents = _entries()
        rows = [{"theme": n, "says": t.get("says"), "sources": len([e for e in members(t, ents) if e.get("status") == "active"]), "compare": bool(t.get("compare"))}
                for n, t in (doc.get("themes") or {}).items()]
        print(json.dumps(rows, indent=1) if a.format == "json" else "\n".join(f"{r['theme']:<24} {r['sources']:>3}  {r['says']}" for r in rows))
        return 0
    if a.op == "check":
        r = check(doc)
        print(json.dumps(r, indent=1))
        return 3 if r["in_no_theme"] or r["no_source"] else 0
    if a.op == "find":
        hits = find(" ".join(a.words), doc)
        if a.format == "json":
            print(json.dumps([{"theme": n, "score": s} for n, s in hits]))
        else:
            print("\n".join(n for n, _ in hits) if hits else "no theme names that; try themes.py list, or ref_library.py search")
        return 0
    if not a.words:
        print("show needs a theme name (themes.py list)", file=sys.stderr)
        return 2
    name = a.words[0] if a.words[0] in (doc.get("themes") or {}) else (find(" ".join(a.words), doc)[:1] or [(None, 0)])[0][0]
    if not name:
        print(f"no theme '{' '.join(a.words)}' (themes.py list)", file=sys.stderr)
        return 2
    s = show(name, a.geography, a.audience, doc)
    print(json.dumps(s, indent=1, default=str) if a.format == "json" else text_of(s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
