#!/usr/bin/env python3
"""brief_place: where a job's map is, worked out once (specification 5.5 and 5.7).

    resolved(block, text, around)     the region the build will draw, from the resolver, with the other places of the ask; a refusal with the three nearest when none leads
    geography_of(brief)               the library's own term for the place (us-az, us, europe, world), which picks the sources and the catalogs
    window_of(job)  countries_of(job) the box and the countries of the map
    sheet(name, countries)            the sheet named, or for a map whose size nobody named the default one on the paper of its countries

A name that only the rest of the ask decides ("Vancouver" beside Portland) is pinned: `pinned` gives the region block that means it on its own, so the
build, which reads the MapSpec and not the ask, draws the same place.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmap_common as gc  # noqa: E402
from resolve_needs import library_term  # noqa: E402
from resolve_text import name_key  # noqa: E402


# ---------------------------------------------------------------------------------------------------------------- the library's own terms
def common_term(terms: list) -> str:
    """The narrowest geography term every one of these lies in (us and ca: north-america); a country the vocabulary has not got, or none in
    common, is the world."""
    try:
        import library_lint as ll
        import ref_library as rl
        vals = ll.load_vocab(rl.shipped_lib())[0]["facets"]["geography"]["values"]
    except Exception:  # noqa: BLE001
        return "world"

    def chain(t):
        out = []
        while t:
            out.append(t)
            t = (vals.get(t) or {}).get("parent") or (t.split("-")[0] if "-" in t and t.split("-")[0] in vals else None)
        return out
    if not terms or any(t is None for t in terms):
        return "world"
    chains = [chain(t) for t in terms]
    return next((t for t in chains[0] if all(t in c for c in chains[1:])), "world")


def _term_of(countries: list, area: str = "") -> str | None:
    """The term of a place that lies in these countries: what several share, else the one area it is in, else its country."""
    if len(countries) > 1:
        return common_term([library_term(c) for c in countries])
    return library_term(area, *countries)


def _mostly_one(box: list, codes: list) -> bool:
    """Whether one country holds most of the box's land (the United States in a box over its lower 48), so the box is not across borders."""
    import limits
    import region as region_mod
    from shapely.geometry import box as _box
    cs = region_mod._basemap(region_mod.COUNTRIES)
    b = _box(*[float(v) for v in box])
    areas = [float(g.intersection(b).area) for g in cs[cs["ISO_A2_EH"].isin(codes)].geometry.values if g is not None]
    return bool(areas) and max(areas) >= limits.get("place_box_one_country") * sum(areas)


def _box_term(box: list) -> str | None:
    """The term of a map framed by a box: its state or province when the box is small, its country, what the countries across it share, and
    the world for one whose middle is open sea."""
    import geo_locale as gl
    import region as region_mod
    x0, y0, x1, y1 = (float(v) for v in box)
    lon, lat = (x0 + x1) / 2, (y0 + y1) / 2
    cs = list(region_mod.resolve({"bbox": [x0, y0, x1, y1]}).countries)
    if len(cs) > 1 and not _mostly_one(box, cs):
        return _term_of(cs)
    area = str((gl.admin1_at(lon, lat) or {}).get("iso_3166_2") or "") if x1 - x0 < 8 else ""
    return library_term(area, gl.country_at(lon, lat)) or (library_term(cs[0]) if len(cs) == 1 else None) or "world"


def geography_of(brief: dict) -> str | None:
    """The library's geography term for the brief's place; None lists every source of a theme."""
    reg = brief.get("region") if isinstance(brief.get("region"), dict) else {}
    try:
        if reg.get("admin"):
            codes = [str(c) for c in (reg["admin"] if isinstance(reg["admin"], list) else [reg["admin"]])]
            return _term_of(list(dict.fromkeys(c.split("-")[0] for c in codes)), codes[0] if len(codes) == 1 else "")
        if brief.get("bbox"):
            return _box_term(brief["bbox"])
        if not reg:
            return None
        r = brief.get("region_resolved") or record(reg)
        pl = r.get("place") or {}
        if pl.get("kind") in ("world", "continent"):
            return library_term(name_key(pl["name"]).replace(" ", "-")) or "world"
        # a region of several states or districts takes its country's sources, a town or a county its state's
        area = pl.get("a1") or (r["admin1"][0] if len(r.get("admin1") or []) == 1 else "")
        return _term_of(list(r.get("countries") or []) or ["world"], area)
    except ImportError:
        return None
    except Exception:  # noqa: BLE001 - the sheet then lists every source of the theme, and says the place was not read
        return None


def geography_again(brief: dict) -> tuple[str | None, str]:
    """The geography once more, and why there is none: a package missing here, or a place the resolver does not know."""
    import importlib.util
    missing = [m for m in ("geopandas", "pyproj", "shapely") if importlib.util.find_spec(m) is None]
    if missing:
        return None, f"{', '.join(missing)} not installed here (map-doctor --fix installs it), so the place could not be looked up"
    g = geography_of(brief)
    return (g, "") if g else (None, "the place's state or country was not recognised (name it, as 'Tempe, Arizona', or give region.admin)")


# ---------------------------------------------------------------------------------------------------------------- the region
def compared(a) -> bool:
    """Whether several --region are places to set beside each other (a panel each on a sheet), not the parts of one map."""
    return "comparison" in (a.intent, getattr(a, "map_type", None)) and a.kind != "web" or a.kind == "sheet" or a.outcome == "compare"


def listed(places: list) -> str:
    """Several places as one region's words: "Denmark, Sweden and Finland"; their codes stay a list of codes."""
    import region
    parts = [str(p).strip() for p in places]
    if all(region.CODE.match(p.upper()) and p.isupper() for p in parts):
        return ",".join(parts)
    held = {p.rpartition(",")[2].strip() for p in parts}
    if len(held) == 1 and all("," in p for p in parts):           # "Utah, USA" and "Nevada, USA": the country is said once
        parts = [p.rpartition(",")[0].strip() for p in parts]
        return f"{', '.join(parts[:-1])} and {parts[-1]}, {held.pop()}"
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def record(block: dict, around: str = "") -> dict:
    """What a region block resolves to, as a job keeps it: name, definition, countries, areas, boxes, and the place the resolver named."""
    import region as region_mod
    r = region_mod.resolve(block, around=around)
    rec = {**r.record(), "frame_bounds": [round(v, 5) for v in r.frame_bounds], "place": r.place}
    return {k: rec[k] for k in ("name", "definition", "countries", "admin1", "bounds", "frame_bounds", "place")}


def resolved(block: dict, text: str, around: str = "") -> dict | None:
    """The region the build will draw, or a refusal with the three nearest names; None when the map packages are not here to look it up."""
    try:
        import region as region_mod
    except ImportError:
        return None
    try:
        return record(block, around)
    except region_mod.RegionError as ex:
        miss = files_missing() if os.environ.get("GMAP_OFFLINE") == "1" else []
        off = (f" GMAP_OFFLINE is set and the town lookup's files ({', '.join(miss)}) are not in the cache, so nothing was downloaded: run "
               "the brief with the network allowed to look the place up." if miss else "")
        raise gc.JobError(f"the region '{text}' is not one the build can draw ({ex.rule}): {ex}.{off} Or frame the map with --bbox W,S,E,N "
                         "(and --place NAME for its title)") from None
    except ImportError:
        return None


def pinned(block: dict, rec: dict | None) -> dict:
    """The block that means the same place without the ask around it: its name with its state and country, when the name alone does not lead there."""
    import resolve_places
    label = ((rec or {}).get("place") or {}).get("label")
    if not label or "place" not in block:
        return block
    alone = resolve_places.find(str(block["place"]))
    if alone["sure"] and alone["label"] == label or resolve_places.find(label).get("label") != label:
        return block
    return {**block, "place": label}


def files_missing() -> list[str]:
    """The library files a place lookup would fetch (the towns of a thousand people or more) that are not in the cache."""
    import ref_fetch
    import region as region_mod
    try:
        return [eid for eid in region_mod.TOWN_IDS if ref_fetch.cached_path(ref_fetch.find_entry(eid)) is None]
    except ref_fetch.FetchError:
        return []


def window_of(job: dict) -> list | None:
    """The map's box: the person's own, else the one its region is framed by (a country without its far islands)."""
    b = job["brief"]
    if b.get("bbox") or (b.get("region_resolved") or {}).get("frame_bounds"):
        return list(b.get("bbox") or b["region_resolved"]["frame_bounds"])
    try:
        return record(b["region"])["frame_bounds"]
    except Exception:  # noqa: BLE001 - no packages, or a place only the build can look up
        return None


def countries_of(job: dict) -> list[str]:
    """The countries the map's window touches (its region, else its box), worked out once: a window across a border lists every boundary source."""
    if "countries" not in job:
        cs = (job["brief"].get("region_resolved") or {}).get("countries")
        if cs is None and job["brief"].get("bbox"):
            try:
                cs = record({"bbox": job["brief"]["bbox"]})["countries"]
            except Exception:  # noqa: BLE001 - no packages here: no country is known yet
                cs = None
        job["countries"] = list(cs or [])
    return job["countries"]


# ---------------------------------------------------------------------------------------------------------------- the sheet
WAYS = ("portrait", "landscape")


def paper_of(countries: list) -> str:
    """The paper these countries print on: "a" when every one of them uses the A sizes, else "letter"."""
    import country_profile
    return "a" if countries and all(country_profile.profile(c)["paper"] == "a" for c in countries) else "letter"


def known_sheet(name: str | None) -> str | None:
    """The template a plain word means ("slide", "a4", "tabloid"), or the word itself for a way up (portrait, landscape), which `sheet` puts on the
    map's own paper. A name that is none is refused with the list."""
    if not name or str(name).lower().startswith("custom:") or Path(str(name)).suffix:
        return name
    have = sorted(p.stem for p in (gc.plugin_root() / "templates").glob("*.yaml"))
    word = str(name).strip().lower()
    if word in have or word in WAYS or not have:
        return word
    if word.endswith("-landscape") and word[:-len("-landscape")] in have:
        return word[:-len("-landscape")]                   # arch-d-landscape: arch-d is that sheet
    hit = sorted((t for t in have if word in t.split("-")), key=lambda t: ("landscape" not in t, t))
    if not hit:
        raise gc.JobError(f"no template '{name}'; the templates are {', '.join(have)}")
    return hit[0]


def sheet(name: str | None, countries: list) -> str:
    """The template of a map of these countries: the one named, else the default one on their own paper, turned as the person asks."""
    import policy
    if name and name not in WAYS:
        return name
    base = str(policy.default_of("template"))
    if paper_of(countries) == "a":
        base = base.replace("letter", "a4")
    return re.sub(r"(portrait|landscape)$", name, base) if name else base
