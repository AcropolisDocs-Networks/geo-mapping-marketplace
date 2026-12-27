#!/usr/bin/env python3
"""brief_needs: the data needs of a job, read by the resolver, and what the open catalogs hold for one (specification 5.5; the library's own sources
for a need are offers.py's).

    needs_of(named, usual, where, message)     the brief's needs: the person's words by theme, the intent's usual ones; words no theme covers stand
                                               as they are, for the open catalogs
    theme_of(words, where)                     the resolver's answer for one need, with the unit it is asked by
    catalog_lines(job, need)                   what the open data catalogs hold for it in the map's place
"""
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brief_place  # noqa: E402
import gmap_common as gc  # noqa: E402
import resolve  # noqa: E402
import resolve_needs  # noqa: E402


def where_of(brief: dict) -> dict:
    """The place of a brief as the resolver reads a need in it: its country, when it is one, its first-level areas, and whether it is a part of
    the sea floor or a box of open sea."""
    r = brief.get("region_resolved") or {}
    cs, pl = r.get("countries") or [], r.get("place") or {}
    areas = [pl["a1"]] if pl.get("a1") else list(r.get("admin1") or [])
    return {"cc": pl.get("cc") or (cs[0] if len(cs) == 1 else ""), "areas": areas, "label": r.get("name"), "at_sea": bool(r) and (pl.get("kind") == "undersea" or not cs)}


def suits(theme: str, where: dict) -> bool:
    """Whether a theme nobody named has anything in the place: what stands on land only (`on_land`) has nothing on the sea floor."""
    import themes
    return not (where.get("at_sea") and (themes.load()["themes"].get(theme) or {}).get("on_land"))


def theme_of(words: str, where: dict | None = None) -> dict:
    """What a need's words mean in the brief's place (resolve.need), its miss written to the job's log."""
    return resolve.need(words, where)


def _same_kind(theme: str, a: str, b: str) -> bool:
    return resolve_needs.prefer(theme, a) == resolve_needs.prefer(theme, b)


def _row(words: str, got: dict) -> dict:
    return {"theme": got["theme"], "asked_as": words, "status": "open", **({"unit": got["unit"]} if got.get("unit") else {})}


def needs_of(named: list, usual: list, where: dict, message: str = "") -> tuple[list[dict], list[str]]:
    """(the needs, the person's words no theme covers). Two of the person's words for one theme are two needs when they name two kinds of it or two
    units ("streams" and "watersheds"); said twice, they are one. With no need named and none usual, the message's own subjects are the needs."""
    needs: list[dict] = []
    unknown: list[str] = []
    for w in [*named, *(t for t in usual if suits(t, where))]:
        got = theme_of(w, where)
        if not got["sure"]:
            unknown.append(w)
            if gc.slug(w, 32) not in [x["theme"] for x in needs]:
                needs.append({"theme": gc.slug(w, 32), "asked_as": w, "status": "open", "free": True, **({"nearest": [x["theme"] for x in got["near"]]} if got["near"] else {})})
            continue
        name = got["theme"]
        have = [x for x in needs if (x.get("of") or x["theme"]) == name]
        if not have:
            needs.append(_row(w, got))
        elif w in named and gc.slug(w, 32) != name and all(x.get("asked_as") != w for x in have):
            same = next((x for x in have if x["asked_as"] in named and x.get("unit") == got.get("unit") and _same_kind(name, w, x["asked_as"])), None)
            if same is not None:
                same.setdefault("also_asked_as", []).append(w)
            elif any(x["asked_as"] in named for x in have):
                needs.append({**_row(w, got), "theme": f"{name}-{gc.slug(w, 24)}", "of": name})
    if not needs and message:
        needs = [{"theme": x["theme"], "asked_as": x["words"], "status": "open", "from_message": True} for x in resolve_needs.asked_in(message)[:1]]
    return needs, unknown


# ---------------------------------------------------------------------------------------------------------------- what the open catalogs hold
TAKE_FORMATS = ("GeoJSON", "GeoPackage", "Shapefile", "Shapefile (zip)", "KML", "FlatGeobuf")


def use_of(r: dict) -> str:
    """How a catalog find could come into the map, in a phrase (the assessment a person reads before saying yes)."""
    if r.get("marking") in ("subscriber", "premium") or r.get("requester_pays"):
        return "not fetched: " + (r.get("note") or "marked by its catalog")
    svc = str(r.get("service_url") or "")
    if re.search(r"/(FeatureServer|MapServer)(/\d+)?/?$", svc):
        return "a service layer, read for the map's window"
    if any(d.get("format") in TAKE_FORMATS for d in r.get("downloads") or []):
        return "a file, downloaded once"
    if r.get("reader"):
        return "a cloud bucket: " + r["reader"]
    return "a service: explore it first (geo-service-query)" if svc else "its page has to be read first (no map format named by the catalog)"


def _found(i: int, r: dict) -> dict:
    """One find as the job keeps it, for gmap.py take."""
    import catalog_search as cs
    url = r.get("service_url") or next((d.get("url") for d in r.get("downloads") or []), "") or r.get("access_url") or ""
    return {"n": f"c{i}", **{k: r.get(k) for k in ("source", "id", "title", "publisher", "license", "formats", "service_url", "access_url", "updated", "marking", "scope", "asked_for")},
            "catalog": r.get("catalog") or r.get("source"), "license_class": cs.license_class_of(r["license"])[0] if r.get("license") else None,
            "downloads": r.get("downloads") or [], "host": urllib.parse.urlsplit(str(url)).hostname, "use": use_of(r)}


def _places(job: dict) -> list[tuple]:
    """[(name, window, library geography)] the catalogs are asked for: the map's place, or each place of a comparison sheet."""
    b = job["brief"]
    text = str((b.get("region") or {}).get("place") or b.get("place_name") or "")
    first = (text, brief_place.window_of(job), job.get("geography"))
    regs = [str(r) for r in b.get("regions") or []]
    if len(regs) < 2:
        return [first]
    import catalogs
    import region
    out = []
    for r in regs:
        try:
            box = list(region.resolve({"place": r}).bounds)
            out.append((r, box, catalogs.geography_of(bbox=box)))
        except region.RegionError:
            continue
    return out or [first]


def _ask_catalogs(said: str, places: list[tuple]) -> dict:
    """The catalogs' answers for every place, each find once; a find of a comparison sheet says which place it was asked for."""
    import catalog_search as cs
    got: dict = {}
    for text, box, geography in places:
        res = cs.search(said, "auto", box, 5, geography=geography, region=text or None, place=text.split(",")[0].strip() or None)
        if not got:
            got = {**res, "results": []}
        for k, v in (res.get("per_source") or {}).items():
            mine = got["per_source"].setdefault(k, v)
            if mine is not v:
                mine["left_out_elsewhere"] = (mine.get("left_out_elsewhere") or 0) + (v.get("left_out_elsewhere") or 0)
        got["results"] += [{**r, **({"asked_for": text} if len(places) > 1 else {})} for r in res.get("results") or []]
    got["results"] = cs.once(got["results"])
    return got


def catalog_lines(job: dict, n: dict, listed: int = 12) -> list[str]:
    """What the open data catalogs hold for this need in the map's place, beside the library's sheet: the person's own portals, the state's, the
    country's and the world's. Candidates to assess, never tested sources: each line says who publishes it, its terms as the catalog states them and
    how it would come in. Nothing is fetched here; the finds are kept in the need (`found`)."""
    said = str(n.get("asked_as") or n["theme"]).replace("-", " ")
    n["found"] = []
    try:
        places = _places(job)
        listed = listed if len(places) == 1 else max(listed, 5 * len(places))
        res = _ask_catalogs(said, places)
    except ModuleNotFoundError as ex:
        return [f"  the catalogs were not searched: the package {ex.name or str(ex)} is not installed here. Run map-doctor (doctor.py --fix --quick) once, then sources --search again"]
    except Exception as ex:  # noqa: BLE001 - the library's sheet stands on its own
        return [f"  the catalogs were not searched ({type(ex).__name__}: {gc.cut(ex, 120)})"]
    if res.get("not_asked"):
        return [f"  the open data catalogs were not asked for \"{said}\" ({len(res['not_asked'])} not asked: {', '.join(res['not_asked'][:9])}): "
                "GMAP_OFFLINE is set (run gmap.py sources --search with the network allowed, or bring a file: gmap.py data file)"]
    rows = [r for r in res.get("results") or [] if r.get("source") != "library"]
    per = {k: v for k, v in (res.get("per_source") or {}).items() if k != "library"}
    away = sum(v.get("left_out_elsewhere") or 0 for v in per.values())
    L = [f"  in the open data catalogs for \"{said}\" ({len(per)} asked: {', '.join(per)}): {len(rows)} candidate(s)" + (f", the first {listed} listed" if len(rows) > listed else "")
         + (f", {away} of other places left out" if away else "") + "; each is a find to assess, not a tested source"]
    n["found"] = [_found(i, r) for i, r in enumerate(rows[:listed], 1)]
    for r in n["found"]:
        terms = f"{r['license_class']}: {str(r['license'])[:70]}" if r["license"] else "terms not stated"
        L.append(f"    {r['n']}. [{r['source']}] " + (f"for {r['asked_for'].split(',')[0]}: " if r.get("asked_for") else "") + f"{r['title']}  ({r['publisher'] or 'publisher not stated'}; {', '.join((r['formats'] or [])[:3]) or 'format not stated'}; "
                 f"updated {r['updated'] or '?'})")
        L.append(f"        terms: {terms}   use: {r['use']}" + (f"   host: {r['host']}" if r["host"] else ""))
    failed = [(k, re.sub(r".*No module named '([^']+)'.*", r"\1 not installed: run map-doctor", str(v["error"]))) for k, v in per.items() if v.get("error")]
    if failed:
        L.append("    not searched: " + "; ".join(f"{k} ({why[:60]})" for k, why in failed))
    if rows:
        L.append(f"    take one: gmap.py take {n['theme']} c<N> --confirm-host <its host, typed back by the person> [--layer N] [--asked \"<their words>\" when its terms are not open]")
    L.append(f"    a dataset on a city's or agency's own portal that is not listed: gmap.py take {n['theme']} <its page's address> --confirm-host <host> [--as NAME]")
    return L
