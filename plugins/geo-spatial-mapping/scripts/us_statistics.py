#!/usr/bin/env python3
"""us_statistics: a table of the United States' own statistics as a map layer (the profile of the country names this module; specification 5.7).

    plan_joins(job, layers, entry, say)    a library statistic (an ACS table, the FCC BDC summary) is a table, not a layer: it is joined to the
                                           boundary at its own level, and the measure the need's words name is the value drawn
    asked_measure(job, entry)              that measure, from data/census-measures.yaml, or None
    vintage_credit(provenance)             the years of a table's credit, as the table in hand has them

Its levels, codes and tables are the Census Bureau's; another country's statistics are read by the units and the census door of its profile.
"""
from __future__ import annotations

import functools
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import census_query as cq  # noqa: E402

# the levels a boundary's id names, and the statistic's word for each
STAT_LEVELS = (("block-group", "block group"), ("tract", "tract"), ("county", "county"), ("state", "state"),
               ("school-unified", "school district (unified)"), ("school-elementary", "school district (elementary)"),
               ("school-secondary", "school district (secondary)"), ("cousub", "county subdivision"), ("puma", "puma"), ("zcta", "zcta"), ("cbsa", "cbsa"), ("place", "place"))
STAT_TOOLS = ("census_query", "fcc_bdc")


def vintage_credit(prov: dict) -> None:
    """Credit a table with its own years: an entry's credit names its default span ("5-Year Estimates 2020-2024"), a table fetched for another year
    has another one."""
    v, att = str(prov.get("vintage") or ""), prov.get("attribution")
    if not (v.isdigit() and len(v) == 4 and isinstance(att, str)):
        return

    def fix(m):
        a, b = int(m.group(1)), int(m.group(2))
        return m.group(0) if b == int(v) or not 0 < b - a < 10 else f"{int(v) - (b - a)}-{v}"
    prov["attribution"] = re.sub(r"\b((?:19|20)\d\d)\s*-\s*((?:19|20)\d\d)\b", fix, att)


GEOID_LEVEL = {2: "state", 5: "county", 11: "tract", 12: "block group"}


def _table_level(path) -> str | None:
    """The level a table in hand is at, from the width of its GEOID."""
    try:
        import table_join as tj
        t = tj.read_table(Path(path))
    except Exception:  # noqa: BLE001
        return None
    col = next((c for c in t.columns if str(c).upper() in ("GEOID", "GEO_ID")), None)
    if col is None:
        return None
    w = {len(str(x).split("US")[-1]) for x in t[col].dropna().head(200)}
    return GEOID_LEVEL.get(w.pop()) if len(w) == 1 else None


def _table_columns(path) -> list[str]:
    try:
        import table_join as tj
        return [str(c) for c in tj.read_table(Path(path)).columns]
    except Exception:  # noqa: BLE001
        return []


def boundary_level(x: dict) -> str | None:
    """A layer's boundary level: a library boundary by its id, a file brought for one by its provenance's library entry."""
    src = x.get("source") or {}
    eid = str(src.get("id")) if src.get("type") == "ref" else str((x.get("provenance") or {}).get("library_entry") or "")
    if eid.startswith("ref.boundary."):
        return _level_of(eid)
    if src.get("type") != "file" or x.get("role") not in ("polygons", "choropleth"):
        return None
    have = {c.upper() for c in _file_columns(str(src.get("path") or ""), src.get("layer"))}
    return next((lv for lv, col in CODE_COLUMNS if any(c in have for c in col) and have & {"GEOID", "GEOID20", "GEOID10"}), None)


# the column of its own code that a Census boundary file of each level has, finest first (a block group's file has its tract's too)
CODE_COLUMNS = (("block group", ("BLKGRPCE", "BLKGRPCE20")), ("tract", ("TRACTCE", "TRACTCE20")), ("zcta", ("ZCTA5CE20", "ZCTA5CE10", "ZCTA5CE")), ("county subdivision", ("COUSUBFP",)),
                ("puma", ("PUMACE20", "PUMACE10", "PUMACE")), ("place", ("PLACEFP",)), ("county", ("COUNTYFP",)), ("cbsa", ("CBSAFP",)), ("state", ("STATENS",)))


@functools.lru_cache(maxsize=64)
def _file_columns(path: str, layer=None) -> tuple:
    try:
        import pyogrio
        return tuple(str(c) for c in pyogrio.read_info(path, **({"layer": layer} if layer else {}))["fields"])
    except Exception:  # noqa: BLE001 - a Parquet file, or one that is not here
        try:
            import pyarrow.parquet as pq
            return tuple(pq.read_schema(path).names)
        except Exception:  # noqa: BLE001
            return ()


def _file_states(path: str, layer=None) -> list[str]:
    """The two-figure codes of the states a file of areas holds, when they are few."""
    col = next((c for c in ("STATEFP", "STATEFP20") if c in _file_columns(path, layer)), None)
    if col is None:
        return []
    try:
        import geopandas as gpd
        got = sorted({str(v) for v in (gpd.read_parquet(path, columns=[col, "geometry"]) if path.endswith("parquet") else gpd.read_file(path, columns=[col], ignore_geometry=True))[col]})
        return got if len(got) <= 6 else []
    except Exception:  # noqa: BLE001 - the join then asks for the country's table
        return []


def _level_of(eid: str) -> str | None:
    return next((lv for k, lv in STAT_LEVELS if f".{k}." in f"{eid}."), None)


GEOID20_LEVELS = ("puma", "zcta")           # the boundary files of these levels name their code GEOID20
LEVEL_ORDER = ("block group", "tract", "zcta", "county subdivision", "puma", "place", "county", "cbsa", "state")     # finest first


def _need_of(job: dict, entry_id: str) -> dict:
    return next((x for x in job.get("needs") or [] if x.get("chosen") == entry_id), {})


def asked_measure(job: dict, e: dict) -> dict | None:
    """The measure the need's own words name, else the title's (data/census-measures.yaml), or None. A table with a measure of its own gives way
    only to another measure of the same table, which the subtitle, the message or an ask may name too: "no internet" and "no broadband" are two
    columns of one, and the default stood in for the one asked for with nothing said."""
    n, br = _need_of(job, e.get("id")), job.get("brief") or {}
    first = [" ".join(str(x) for x in (n.get("asked_as"), *(n.get("also_asked_as") or [])) if x), br.get("title")]
    own = e.get("measure") if isinstance(e.get("measure"), dict) else None
    if own is None:
        return next((m for m in map(cq.measure_named, first) if m), None)
    group = str(((e.get("delivery") or {}).get("query") or {}).get("group") or "-")
    said = [*first, br.get("subtitle"), br.get("message"), *(a.get("words") if isinstance(a, dict) else a for a in job.get("asks") or [])]
    got = next((m for m in map(cq.measure_named, said) if m and all(v.startswith(group + "_") for v in m["variables"])), None)
    return {**own, **got} if got else own


def areas_for(job: dict, e: dict) -> tuple[str | None, str]:
    """(entry, whose): the areas a table is drawn by when no layer of the map holds them: the boundary the job chose, the one of the unit the need asks
    by, else, of the library's files of the level the table pairs with, the one drawn nearest to this map's scale that is here. A finer one that is not
    fetched yet is named, not taken for granted."""
    import at_hand
    import brief_place
    import offers
    import ref_library as rl
    import themes
    chosen = next((n["chosen"] for n in job.get("needs") or [] if _level_of(str(n.get("chosen") or "")) and str(n["chosen"]).startswith("ref.boundary.")), None)
    if chosen:
        return chosen, "the boundary the job chose"
    by_unit = offers.unit_source(job, _need_of(job, e.get("id")))
    if by_unit and _level_of(by_unit["id"]):
        return by_unit["id"], f"the need asks by {by_unit['says']}"
    pairs = [str(x) for x in e.get("pairs_with") or []]
    first = next((x for x in pairs if ".county." in x), pairs[0] if pairs else None)
    if first is None:
        return None, ""
    kin = {str(x["id"]): x for x in rl.all_entries("all") if x.get("status") == "active" and str(x.get("id")).rsplit(".", 1)[0] == first.rsplit(".", 1)[0]}
    box = brief_place.window_of(job)
    best, _left = offers.rank(job, None, [themes.candidate(x, (job.get("brief") or {}).get("audience"), box) for x in kin.values()])
    here = next((c for c in best if c["delivery"] == "bundled" or at_hand.find(kin[c["id"]], box)), None) or {"id": first}
    finer = f" ({best[0]['id']} suits it better and is not fetched yet)" if best and best[0]["id"] != here["id"] else ""
    return here["id"], (here.get("why") or "the areas the table pairs with") + finer


def _state(job: dict) -> str | None:
    """The two-letter code of the state the map is in (us-az), from the job's library geography; None for a map of the country or of another one."""
    g = str(job.get("geography") or "").lower()
    return g.split("-", 1)[1].upper() if g.startswith("us-") and len(g) == 5 else None


def _finer(job: dict) -> bool:
    import compose_rules
    return bool(compose_rules.finer_wish(compose_rules.brief_words(job)))


def _code_column(bnd: dict, level: str) -> str:
    """The column of the areas' codes: what a file in hand has, else the one the level's boundary files name it by."""
    src = bnd.get("source") or {}
    usual = "GEOID20" if level in GEOID20_LEVELS else "GEOID"
    have = _file_columns(str(src.get("path") or ""), src.get("layer")) if src.get("type") == "file" else ()
    return next((c for c in (usual, "GEOID", "GEOID20") if c in have), usual)


def _join(job: dict, ly: dict, bnd: dict, level: str, e: dict, m: dict, tool: str) -> None:
    """One boundary layer drawn by the statistic: its table at the areas' level, its measure, classes and legend title."""
    st = _state(job)
    src = bnd["source"]
    held = _file_states(str(src.get("path")), src.get("layer")) if src.get("type") == "file" else []
    within = [cq.fips(st)] if st else held
    if tool == "census_query":
        params = {"level": level, **({"in": f"state:{','.join(within)}"} if within and level not in cq.NATIONAL_LEVELS else {}),
                  **({"variables": list(m["variables"])} if m.get("variables") else {})}
    else:
        params = {"geography": level, **({"state": st} if st else {})}
    table = ly["_table_file"] if ly.get("_table_file") else {"library": e["id"], "params": params}
    if m.get("derive") and isinstance(table, dict):
        table["derive"] = dict(m["derive"])
    elif m.get("derive") and m["field"] not in _table_columns(table):
        # the table in hand lacks the measure: the join derives it from the table's own columns (table_join.apply_spec)
        table = {"path": table, "derive": dict(m["derive"])}
    if st and "where" not in bnd["source"] and bnd["source"].get("type") == "ref":
        if level == "puma":
            bnd["source"]["where"] = f"STATEFP20 = '{cq.fips(st)}'"
        elif level not in cq.NATIONAL_LEVELS:
            bnd["source"]["where"] = f"STATEFP = '{cq.fips(st)}'"            # the state's own areas, not the country's
    unit = str(m.get("unit") or "")
    bnd.update({"name": m["label"], "role": "choropleth", "value_field": m["field"],
                "join": {"table": table, "left": _code_column(bnd, level), "right": str(m.get("key") or "GEOID"), "columns": [m["field"]]},
                "classification": {"method": "auto"},
                "legend": {"title": m["label"] + (f" ({unit})" if unit and unit not in ("share",) else "")}})
    if ly.get("_table_file") and ly.get("provenance"):
        bnd["join"]["provenance"] = ly["provenance"]     # the table in hand is credited as it came in


def plan_joins(job: dict, layers: list[dict], entry, say) -> list[dict]:
    """The layers with each statistic joined to its boundary: the one the job chose, at that boundary's level (areas_for when it has none). The
    measure is the value drawn, its classes are chosen from the data, the legend's title is its name, and a state map keeps that state's areas
    only. `entry` reads a library entry, `say` writes what was done to the job's log."""
    out = list(layers)
    for ly in list(out):
        src = ly.get("source") or {}
        if src.get("type") != "ref":
            continue
        e = entry(src.get("id")) or {}
        tool = (e.get("delivery") or {}).get("tool")
        if e.get("type") != "statistic" or tool not in STAT_TOOLS:
            continue
        m = asked_measure(job, e) if tool == "census_query" else e.get("measure")
        if not m and not ly.get("_table_file") and tool == "census_query":
            out.remove(ly)
            say(f"{e['id']}: any ACS table, and the need names no measure compose knows; no layer is written for it. Write the join on the boundary layer: "
                "join: {table: {library: " + e["id"] + ", params: {variables: B01002_001E, level: ..., in: state:NN}}, left: GEOID, right: GEOID, columns: [...]} "
                "and its value_field")
        if not m:
            continue
        pairs = [str(x) for x in e.get("pairs_with") or []]
        # a table in hand is joined at its own level (tract codes to the tracts), not to the first boundary there is, where nothing would match
        want = _table_level(ly["_table_file"]) if ly.get("_table_file") else None
        cands = [x for x in out if x is not ly and boundary_level(x)
                 and ((x.get("source") or {}).get("type") != "ref" or str(x["source"]["id"]) in pairs or str(x["source"]["id"]).startswith("ref.boundary.us."))]
        bnd = next((x for x in cands if want and boundary_level(x) == want), None)
        if bnd is None:
            # with towns and metro areas both chosen, the finer areas are the picture
            refs = [x for x in cands if (x.get("source") or {}).get("type") == "ref" or not x.get("value_field")]
            bnd = min(refs, key=lambda x: LEVEL_ORDER.index(boundary_level(x)) if boundary_level(x) in LEVEL_ORDER else len(LEVEL_ORDER), default=None)
        if bnd is None:
            pid, whose = areas_for(job, e)
            if not pid:
                continue
            say(f"{e['id']}: its areas are {pid}, {whose}")
            bnd = {"id": "areas", "source": {"type": "ref", "id": pid}}
            out.insert(out.index(ly), bnd)
        level = boundary_level(bnd) or "county"
        _join(job, ly, bnd, level, e, m, tool)
        also = [x for x in cands if x is not bnd and not x.get("value_field") and boundary_level(x) in LEVEL_ORDER and boundary_level(x) not in (level, "cbsa")] if _finer(job) else []
        for x in also:                                        # "finer areas as I zoom in": the same measure by every kind of area taken
            _join(job, ly, x, boundary_level(x), e, m, tool)
            say(f"{e['id']} joined to {x['source'].get('id') or x['id']} at {boundary_level(x)} level too, for the zoom the brief asks for")
        out.remove(ly)
        at = LEVEL_ORDER.index(level) if level in LEVEL_ORDER else -1
        for x in [y for y in out if y is not bnd and not y.get("value_field") and not y.get("join") and boundary_level(y) in LEVEL_ORDER[at + 1:]]:
            # coarser areas beside the finer ones are drawn as lines over their fills, where they show
            out.remove(x)
            out.insert(out.index(bnd) + 1, x)
            words = {"cbsa": "Metro or Micro Area", "county": "County", "state": "State", "puma": "PUMA", "place": "Place"}.get(str(boundary_level(x)), "Boundary")
            x.update({"role": "lines", "name": words, "symbol": {"color": "@brand.categorical.5", "width": 0.7}, "legend": {"title": "Boundaries", "label": words}})
        say(f"{e['id']} joined to {bnd['source'].get('id') or bnd['id']} at {level} level: {m['field']} drawn as a choropleth, classes auto")
    return out
