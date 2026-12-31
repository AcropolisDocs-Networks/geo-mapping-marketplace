"""Geoprocessing lint, MAP-OPS-* (M11). Pure functions over numbers and names; no data is read, nothing is written.

    lint_ops_spec(ops)                  -> findings for a MapSpec `ops:` list before any data is read (008)
    lint_measure_crs(crs)               -> 001 when a measurement would be made in degrees (the caller raises)
    lint_buffer_distance(metres)        -> 002
    lint_join_emptied(n_in, n_out, op)  -> 003
    lint_value_is_rate(name, values)    -> 004
    lint_collections_reduced(n, op)     -> 005
    lint_grid_cells(n)                  -> 006
    lint_nearest_unbounded(rows, max_d) -> 007

001  BLOCK an op measured in a geographic CRS (never allowed; geo_ops raises MeasureCRSError)
002  WARN  a buffer wider than 500 km: one projection cannot hold a distance that large true everywhere
003  WARN  a spatial join or nearest op kept no row
004  INFO  population_covered or coverage_share on a value that reads like a rate (a percent, a density): apportioning a rate by area is wrong; use the count
005  INFO  an overlay or repair produced GeometryCollections, which were reduced to the layer's own geometry family
006  WARN  a grid or hex aggregation with more than 50,000 cells
007  WARN  nearest or a nearest join with no max_distance on more than 100,000 rows
008  BLOCK an `ops:` entry with an unknown op, a parameter the op does not read (5.27.0), or one that needs `layer:` without it (raster_zonal needs `raster:` and a known stat; a viewshed
           radius is at most 100 km) (M12 added raster_zonal, line_of_sight and viewshed)
009  WARN  coincident points in a Voronoi (raised by geo_ops)
"""
from __future__ import annotations

import functools
import re

BUFFER_WARN_M = 500_000.0
GRID_CELLS_WARN = 50_000
GRID_CELLS_MAX = 2_000_000
NEAREST_ROWS_WARN = 100_000
SEV_ORDER = {"BLOCK": 0, "WARN": 1, "INFO": 2}

# the same vocabulary as classify.normalization_check, used the other way round: a field that reads like a rate must not be apportioned by area
RATE_HINT = re.compile(r"(per|pct|percent|ratio|rate|share|density|avg|average|mean|median|index|score|_pc$|per_)", re.I)
RAW_COUNT_HINT = re.compile(r"(^|[_\s])(count|cnt|total|num|number|n|pop|population|sites|towers|sum|households|hh|jobs|employees|housing|units)([_\s]|$)", re.I)

OP_NAMES = ("buffer", "centroid", "representative_point", "clip", "intersect", "intersection", "union", "difference", "symmetric_difference",
            "spatial_join", "nearest", "dissolve", "explode", "dedupe", "repair", "make_valid", "simplify", "antimeridian_split", "convex_hull",
            "concave_hull", "voronoi", "area", "length", "count_in", "sum_in", "population_covered", "coverage_share", "overlap", "grid", "hexbin",
            "raster_zonal", "line_of_sight", "viewshed", "geocode", "as_of", "fill_holes", "massing", "split_by", "thin_lines", "reconcile",
            "dot_density", "density_surface", "flow_lines", "network_nearest", "network_distance", "light_budget",
            "depressions", "trace_downstream", "sample_along", "sea_route",     # 5.5.0: water ops
            "water",                                                            # 5.10.0: water from a water index
            "class_share",                                                      # 5.12.0 (B4): the share of each class in each area
            "junctions", "orientation",                                         # 5.20.0 (run a test map, item 8): the ops a test map did by hand
            "cartogram",                                                        # 5.21.0 (map-types spec T1)
            "interpolate", "vector_field", "flow_assign", "flow_tree", "dasymetric")    # 5.23.0 (map-types spec T3, T5, T6b, T6c, T7)
ZONAL_STATS = ("sum", "mean", "min", "max", "count", "majority", "median", "std")
NEEDS_LAYER = ("clip", "intersect", "intersection", "union", "difference", "symmetric_difference", "spatial_join", "nearest", "count_in", "sum_in",
               "population_covered", "coverage_share", "split_by", "reconcile")
MASSING_FORMS = ("solid", "courtyard", "stepped", "raked")
NEEDS_VALUE = ("sum_in", "population_covered", "coverage_share", "cartogram", "interpolate", "dasymetric")


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def lint_measure_crs(crs) -> list[dict]:
    """MAP-OPS-001. `crs` is anything pyproj can read."""
    from pyproj import CRS
    try:
        c = CRS.from_user_input(crs)
    except Exception as e:
        return [finding("MAP-OPS-001", "BLOCK", f"the measurement CRS '{crs}' cannot be read: {e}", str(crs))]
    if c.is_geographic:
        return [finding("MAP-OPS-001", "BLOCK", f"a measurement was about to be made in {c.to_string()}, a geographic CRS (degrees are not a distance); this is a plugin defect, not a data problem", c.to_string())]
    return []


def lint_buffer_distance(metres: float) -> list[dict]:
    if metres is not None and metres > BUFFER_WARN_M:
        return [finding("MAP-OPS-002", "WARN", f"a buffer of {metres / 1000:,.0f} km is wider than {BUFFER_WARN_M / 1000:,.0f} km; no single projection keeps a distance that large true everywhere, so the ring is approximate away from the data's centre", metres)]
    return []


def lint_join_emptied(n_in: int, n_out: int, op: str) -> list[dict]:
    if n_in > 0 and n_out == 0:
        return [finding("MAP-OPS-003", "WARN", f"{op} kept none of the {n_in} feature(s): nothing matched (check the predicate, the distance and that both layers lie in the same place)", {"rows_in": n_in})]
    return []


def lint_join_unmatched(n_in: int, unmatched: int, op: str, pred: str) -> list[dict]:
    """5.20.2 (run day 4, item 12): MAP-OPS-017, the features a left join (or a count) could not place. 415 of 1,081 Natural Earth sea ports
    lie just off the 1:50m coast, so 'within' matched no country for them and nothing was said; a share past 5 percent is a WARN with the way
    out (nearest with a max_distance), a smaller one an INFO."""
    if n_in <= 0 or unmatched <= 0:
        return []
    share = unmatched / n_in
    hint = "" if pred == "nearest" else "; points on a generalized coast or border usually fall just outside: predicate nearest with a max_distance (25 km at 1:50m) places them"
    return [finding("MAP-OPS-017", "WARN" if share > 0.05 else "INFO",
                    f"{op}: {unmatched:,} of {n_in:,} feature(s) ({share:.0%}) matched nothing in the other layer" + hint, {"rows_in": n_in, "unmatched": unmatched})]


def lint_value_is_rate(name: str, values) -> list[dict]:
    """MAP-OPS-004: classify's raw-count heuristic in reverse. A rate apportioned by area is a wrong number."""
    import numpy as np
    x = np.asarray(values, dtype="float64") if values is not None else np.array([])
    x = x[np.isfinite(x)]
    named_rate = bool(RATE_HINT.search(name or ""))
    named_count = bool(RAW_COUNT_HINT.search(name or ""))
    integer = x.size > 0 and bool(np.all(x == np.round(x))) and bool(np.all(x >= 0))
    reasons = []
    if named_rate:                      # as in classify: a rate-like name wins over a count-like one (pop_density is a rate)
        reasons.append(f"'{name}' reads like a rate")
    if x.size > 5 and not integer and float(x.max()) <= 100 and float(x.min()) >= 0 and not named_count:
        reasons.append(f"'{name}' holds fractions between 0 and {x.max():g}, which looks like a percent or share")
    if not reasons:
        return []
    return [finding("MAP-OPS-004", "INFO", f"population_covered apportions a count by area; {'; '.join(reasons)}. A rate cannot be summed across zones: use the count it was made from (population, households) and divide afterwards", {"field": name, "reasons": reasons})]


def lint_collections_reduced(n: int, op: str) -> list[dict]:
    if n:
        return [finding("MAP-OPS-005", "INFO", f"{op} produced {n} GeometryCollection or mixed-type result(s) (slivers, stray lines or points along shared edges); they were reduced to the layer's own geometry type", n)]
    return []


def lint_grid_cells(n: int) -> list[dict]:
    if n > GRID_CELLS_WARN:
        return [finding("MAP-OPS-006", "WARN", f"{n:,} cells is more than {GRID_CELLS_WARN:,}; a map cannot show them and the file is large. Use a larger cell size or a coarser resolution", n)]
    return []


def lint_nearest_unbounded(rows: int, max_distance_m) -> list[dict]:
    if max_distance_m is None and rows > NEAREST_ROWS_WARN:
        return [finding("MAP-OPS-007", "WARN", f"nearest on {rows:,} rows with no max_distance searches without a bound; set max_distance to keep it quick and to leave far-off matches out", rows)]
    return []


@functools.lru_cache(maxsize=1)
def op_params() -> dict[str, list[str]]:
    """{op: the parameters it reads} (data/op-params.yaml, written from the code by tools/spec_reads.py --ops)."""
    import gmap_common as gc
    import yaml
    return yaml.safe_load((gc.plugin_root() / "data" / "op-params.yaml").read_text(encoding="utf-8"))


def unknown_params(name: str, o: dict) -> list[str]:
    """5.27.0 (IN-1): one line per parameter the op does not read. `{op: hexbin, resolutoin: 7}` ran on the default size and said nothing."""
    takes = op_params().get(name)
    left = [str(k) for k in o if str(k) != "op" and not str(k).startswith("_") and str(k) not in (takes or [])] if takes is not None else []
    if not left:
        return []
    import spec_gate
    said = []
    for k in left:
        hit = spec_gate.near(k, takes)
        said.append(f"{name} does not read `{k}`" + (f"; did you mean `{hit}`?" if hit else f"; it takes {', '.join(takes)}" if takes else "; it takes no parameter"))
    return said


def lint_ops_spec(ops) -> list[dict]:
    """MAP-OPS-008: the `ops:` list of a layer, checked before any data is read."""
    out = []
    if ops is None:
        return out
    if not isinstance(ops, list):
        return [finding("MAP-OPS-008", "BLOCK", "`ops` must be a list of mappings, each with an `op` name", type(ops).__name__)]
    for i, o in enumerate(ops):
        if isinstance(o, dict) and not o.get("op") and o.get("as_of"):          # 1.3.0: the short form {as_of: DATE}
            o = {"op": "as_of", "date": o["as_of"]}
        if not isinstance(o, dict) or not o.get("op"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] must be a mapping with an `op` name", o))
            continue
        name = str(o["op"]).lower()
        if name not in OP_NAMES:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}]: unknown op '{name}'. Ops: {', '.join(OP_NAMES)}", name))
            continue
        out += [finding("MAP-OPS-008", "BLOCK", f"ops[{i}]: {m}", name) for m in unknown_params(name, o)]
        if name in NEEDS_LAYER and not o.get("layer"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] ({name}) needs `layer:` naming another layer of the spec", name))
        if name in NEEDS_VALUE and not o.get("value"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] ({name}) needs `value:` naming the field to apportion or sum", name))
        if name == "cartogram":                         # 5.21.0 (map-types spec T1)
            meth = str(o.get("method") or "contiguous").lower()
            if meth not in ("contiguous", "noncontiguous", "dorling"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (cartogram) method is contiguous, noncontiguous or dorling, not '{meth}'", name))
            if o.get("value") and RATE_HINT.search(str(o["value"])) and not RAW_COUNT_HINT.search(str(o["value"])):
                out.append(finding("MAP-OPS-034", "WARN", f"ops[{i}] (cartogram): '{o['value']}' reads like a rate or share; an area's size should show an "
                                   "amount (people, subscribers, sales), and a rate is a choropleth's colour on top of it", o["value"]))
        out += _lint_map_type_op(i, name, o)            # 5.23.0 (map-types spec T3 to T7)
        out += _schematic_cube_checks(i, name, o)      # 5.23.0 (map-types spec T8, T9)
        if name == "buffer" and o.get("distance") is None and not o.get("rings"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (buffer) needs `distance` (or `rings`) with units", name))
        if name == "grid" and o.get("size") is None and str(o.get("shape", "square")) != "hex":
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (grid) needs `size` with units", name))
        if name == "simplify" and o.get("tolerance") is None:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (simplify) needs `tolerance` with units", name))
        if name == "thin_lines" and o.get("cell") is None:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (thin_lines) needs `cell` with units (about a millimetre or two on the sheet)", name))
        if name == "dot_density" and (not o.get("value") or o.get("per") is None):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (dot_density) needs value (the count column) and per (the amount one dot stands for)", name))
        if name == "flow_lines" and not ((o.get("to_x") and o.get("to_y")) or o.get("to_id")):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (flow_lines) needs the destination: to_x and to_y (longitude and latitude columns), or to_id with layer and id_field", name))
        if name == "massing":
            form = str(o.get("form") or "solid")
            if form not in MASSING_FORMS:
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (massing): form is one of {', '.join(MASSING_FORMS)}", name))
            elif form == "stepped" and not o.get("tiers"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (massing, stepped) needs tiers, a list of inset_m and height_m pairs", name))
        if name == "raster_zonal":
            if not o.get("raster"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (raster_zonal) needs `raster:` (a GeoTIFF path or a library id)", name))
            if str(o.get("stat", "sum")).lower() not in ZONAL_STATS:
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (raster_zonal): stat is one of {', '.join(ZONAL_STATS)}", name))
        if name == "water":                               # 5.10.0
            if not o.get("raster"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (water) needs `raster:` (a water-index GeoTIFF, or an imagery entry with dates)", name))
            elif str(o["raster"]).startswith("ref.") and not o.get("dates"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (water) reads imagery: give `dates:` (START/END, or a year)", name))
            if str(o.get("index") or "ndwi").lower() not in ("ndwi", "mndwi"):
                out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (water): index is ndwi or mndwi", name))
        if name == "viewshed" and o.get("radius_m") is not None and float(o["radius_m"]) > 100_000:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (viewshed): a radius of {float(o['radius_m']) / 1000:g} km is beyond what a one-degree ray march can show; at most 100 km", name))
        if name == "geocode" and (not o.get("address") or str(o.get("purpose") or "") not in ("sites", "venues", "businesses")):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (geocode) needs `address:` (the column, or street, city, state, zip) and `purpose: sites | venues | businesses` "
                                                   "(private individuals' addresses are never geocoded, MAP-SVC-035)", name))
    return sorted(out, key=lambda f: (SEV_ORDER[f["severity"]], f["id"]))


# 5.23.0 (map-types spec T8, T9): the schematic and the space-time cube.
OP_NAMES = OP_NAMES + ("schematize", "space_time_bins")
OP_NAMES = OP_NAMES + ("flow_ends", "filter")                 # 5.23.0 (cold reads of the golden flow maps): a flow layer's origin and destinations
OP_NAMES = OP_NAMES + ("group",)                              # 5.25.6 (run 13, item 37): a text column's values gathered into the map's classes
OP_NAMES = OP_NAMES + ("append",)                             # 5.25.7 (run 16, item 48.9): many layers or files into one
OP_NAMES = OP_NAMES + ("cell_sites",)                         # 5.32.3: OpenCelliD cells grouped into their sites
STC_UNITS = ("auto", "hour", "day", "week", "month", "quarter", "year")


def _schematic_cube_checks(i: int, name: str, o: dict) -> list[dict]:
    out = []
    if name == "schematize":
        if str(o.get("mode") or "octilinear").lower() != "octilinear":
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (schematize) mode is octilinear (edges at 0, 45 and 90 degrees), not '{o.get('mode')}'", name))
        if str(o.get("spacing") or "equal").lower() not in ("equal", "proportional"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (schematize) spacing is equal or proportional, not '{o.get('spacing')}'", name))
        if str(o.get("output") or "lines").lower() not in ("lines", "stations"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (schematize) output is lines or stations, not '{o.get('output')}'", name))
        elif str(o.get("output") or "lines").lower() == "stations" and not o.get("layer"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (schematize, output: stations) needs `layer:` naming the lines the stations stand on", name))
    if name == "space_time_bins":
        if not o.get("time_field"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (space_time_bins) needs time_field: the column that says when each event happened", name))
        if str(o.get("unit") or "auto").lower() not in STC_UNITS:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (space_time_bins) unit is one of {', '.join(STC_UNITS)}, not '{o.get('unit')}'", name))
        if str(o.get("agg") or "count").lower() != "count" and not o.get("value"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (space_time_bins) agg {o.get('agg')} needs value: the field it aggregates", name))
        if str(o.get("grid") or "h3").lower() == "square" and o.get("size") is None:
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (space_time_bins, grid: square) needs size with units", name))
    return out


def _lint_map_type_op(i: int, name: str, o: dict) -> list[dict]:
    """5.23.0 (map-types spec T3, T5, T6b, T6c, T7): the new ops' parameters, checked before any data is read (MAP-OPS-008)."""
    out = []
    if name == "interpolate":
        meth = str(o.get("method") or "idw").lower()
        if meth not in ("idw", "linear", "rbf"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (interpolate) method is idw, linear or rbf, not '{meth}'"
                               + (" (kriging is not offered: it needs a variogram a person must judge)" if meth.startswith("krig") else ""), name))
        if str(o.get("as") or "bands").lower() not in ("bands", "lines", "raster"):
            out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (interpolate) as is bands, lines or raster, not '{o.get('as')}'", name))
    if name == "vector_field" and not ((o.get("u") and o.get("v")) or (o.get("speed") and o.get("direction")) or (o.get("u_raster") and o.get("v_raster"))):
        out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (vector_field) needs u and v, speed and direction, or u_raster and v_raster", name))
    if name == "vector_field" and o.get("direction_is") not in (None, "from", "to"):
        out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (vector_field) direction_is is from or to", name))
    if name in ("flow_assign", "flow_tree") and not ((o.get("to_x") and o.get("to_y")) or o.get("to_id")):
        out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] ({name}) needs the destination: to_x and to_y (longitude and latitude columns), or to_id with layer and id_field", name))
    if name == "flow_assign" and not o.get("network"):
        out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (flow_assign) needs network: the id of the line layer the pairs are routed on", name))
    if name == "dasymetric" and not (o.get("mask") or o.get("mask_raster")):
        out.append(finding("MAP-OPS-008", "BLOCK", f"ops[{i}] (dasymetric) needs mask: built-up, buildings or a polygon layer's id (or mask_raster)", name))
    return out
