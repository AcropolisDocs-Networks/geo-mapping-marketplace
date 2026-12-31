#!/usr/bin/env python3
"""country_profile: what differs from country to country, read in one place (specification 5.7, CP-1 to CP-3).

    profile("KE")              the levels and their words, the statistical units, the census door, how a fetch is split, the script and spelling
    level("JP", "prefectures") the level a word names in that country (admin1), or None
    units("US", "US-MA")       the units its tables come by, the ones of one state first
    split("US", codes)         the parts a region is fetched in there: one country, or its first-level areas

A country's file is data/country-profiles/<iso3>.yaml (schemas/country-profile.schema.json); one with none takes any.yaml. The national grid is
data/national-crs.yaml's, the units of distance, spelling and paper are data/countries.yaml's: added here, never written twice.

    country_profile.py show KE | list | check
"""
from __future__ import annotations

import functools
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from resolve_text import words as _words  # noqa: E402

FOLDER = HERE.parent / "data" / "country-profiles"
SCHEMA = HERE.parent / "schemas" / "country-profile.schema.json"


@functools.lru_cache(maxsize=1)
def _countries() -> dict:
    import gmap_common as gc
    return gc.load_yaml(HERE.parent / "data" / "countries.yaml")["countries"]


def iso2(country: str | None) -> str | None:
    """The two-letter code of a country given by its two or three letters, or by the code of an area in it (US-AZ)."""
    c = str(country or "").strip().upper().split("-")[0]
    if len(c) == 3:
        return next((k for k, v in _countries().items() if v.get("iso3") == c), None)
    return c if c in _countries() else None


@functools.lru_cache(maxsize=64)
def profile(country: str | None) -> dict:
    """The country's own profile, else the one any country has, with its grid, units, spelling and paper from their own tables."""
    import gmap_common as gc
    cc = iso2(country)
    row = _countries().get(cc) or {}
    own = FOLDER / f"{str(row.get('iso3') or '').lower()}.yaml"
    d = dict(gc.load_yaml(own if row and own.is_file() else FOLDER / "any.yaml"))
    crs = (gc.load_yaml(HERE.parent / "data" / "national-crs.yaml").get("countries") or {}).get(cc) if cc else None
    return {**d, "frame": d.get("frame") or (d.get("frames") or {}).get(str(row.get("iso3"))), "iso2": cc, "iso3": row.get("iso3"), "name": row.get("name"), "own": bool(row) and own.is_file(), "crs": crs, "distance": row.get("units") or "km",
            "locale": row.get("locale") or "en-GB", "paper": row.get("paper") or "a"}


def level(country: str | None, word: str) -> dict | None:
    """The administrative level a word names in a country: "prefectures" is Japan's first, "counties" the second in the United States and the
    first in Kenya."""
    w = _words(word)
    return next((lv for lv in profile(country)["levels"] if any(_words(x) == w for x in (lv["name"], *lv["words"]))), None)


def units(country: str | None, areas=()) -> list[dict]:
    """The units a country's tables come by, its levels among them. One that a country keeps for some of its areas (`in`: the
    towns of New England) comes only where every one of the map's `areas` is one of them, and first."""
    p = profile(country)
    own = [u for u in p.get("units") or [] if areas and set(areas) <= set(u.get("in") or ())]
    rest = [u for u in p.get("units") or [] if not u.get("in")]
    levels = [{"unit": lv["name"].replace(" ", "-") if p["own"] else lv["level"], "says": lv["name"], "words": [lv["name"], *lv["words"]], "boundary": lv["boundary"], "level": lv["level"]} for lv in p["levels"]]
    out, seen = [], set()
    for u in (*own, *rest, *levels):
        if u["unit"] not in seen:
            seen.add(u["unit"])
            # the longest wording first, so "census tract" is read before "tract"
            out.append({**u, "words": sorted(u["words"], key=lambda x: -len(x))})
    return out


def split(codes: list[str]) -> dict[str, list[str]]:
    """How a region is fetched: for each country, its first-level areas where the country's files come by them, else the country whole.
    `codes` are the first-level codes (US-AZ, KE-30) or the countries (KE) the region touches."""
    out: dict[str, list[str]] = {}
    for c in codes:
        cc = str(c).split("-")[0]
        parts = out.setdefault(cc, [])
        if profile(cc)["split"]["unit"] == "admin1" and "-" in str(c):
            parts.append(str(c))
        elif cc not in parts and profile(cc)["split"]["unit"] == "country":
            parts.append(cc)
    return out


def part_code(area: str) -> str | None:
    """The code a country's own files write an area by ("US-AZ" is 04), or None where they write the ISO code."""
    return (profile(area)["split"].get("codes") or {}).get(str(area).upper())


def area_of(country: str, code: str) -> str | None:
    """The area a country's own files write by a code (04 is US-AZ): part_code the other way."""
    return next((a for a, c in (profile(country)["split"].get("codes") or {}).items() if c == str(code)), None)


def outside(country: str | None) -> dict[str, list]:
    """The parts of a country outside the frame its national maps have, by name, with the middle of each."""
    block = (profile(country) or {}).get("frame") or {}
    return dict(block.get("outside") or {})


def territories(country: str) -> dict[str, str]:
    """{country: code}: the countries of the ISO list whose data this one's files hold beside its own areas."""
    return dict(profile(country)["split"].get("territories") or {})


def modules() -> dict[str, str]:
    """{script: country}: the scripts that read one country's sources and need no country beside a state, a county or a census table."""
    import gmap_common as gc
    return {m: d["iso3"] for f in sorted(FOLDER.glob("*.yaml")) for d in [gc.load_yaml(f)] for m in d.get("modules") or []}


def land_of(module: str) -> str:
    """The country whose sources a script reads ("census_query" is the United States): the profile that names it says so, never the caller."""
    return iso2(modules()[module])


def shape_modules() -> list[str]:
    """The scripts that hold a country's own shapes (`shapes` in its profile)."""
    import gmap_common as gc
    return sorted({d["shapes"] for f in FOLDER.glob("*.yaml") for d in [gc.load_yaml(f)] if d.get("shapes")})


def check() -> list[str]:
    """What is wrong with the profiles: a file its schema refuses, one named for another country, a boundary the library has not got."""
    import gmap_common as gc
    import jsonschema
    import ref_library as rl
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    known = {e["id"] for e in rl.all_entries("shipped") if e.get("status") == "active"}
    probs = []
    for f in sorted(FOLDER.glob("*.yaml")):
        d = gc.load_yaml(f)
        probs += [f"{f.name}: {'/'.join(map(str, e.absolute_path)) or 'file'}: {e.message}" for e in jsonschema.Draft202012Validator(schema).iter_errors(d)]
        if d.get("iso3", "").lower() != f.stem:
            probs.append(f"{f.name}: iso3 is {d.get('iso3')}")
        for x in [lv.get("boundary") for lv in d.get("levels") or []] + [u.get("boundary") for u in d.get("units") or []] + [(d.get("census") or {}).get("entry")]:
            if x and x != "bundled" and x not in known:
                probs.append(f"{f.name}: {x} is not an active entry of the library")
        probs += [f"{f.name}: module {m} is not a script of the plugin" for m in d.get("modules") or [] if not (HERE / f"{m}.py").is_file()]
    return probs


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show").add_argument("country")
    sub.add_parser("list")
    sub.add_parser("check")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        print(json.dumps(profile(a.country), indent=2, ensure_ascii=False))
    elif a.cmd == "list":
        print("\n".join(f.stem for f in sorted(FOLDER.glob("*.yaml"))))
    else:
        probs = check()
        print("\n".join(probs) or f"{len(list(FOLDER.glob('*.yaml')))} profiles, each as its schema says")
        return 1 if probs else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
