---
name: geo-analyze
description: >
  Answer a spatial question in one geoprocessing step: buffers, overlays, joins, nearest, best-server Voronoi, hex grids, population
  covered. Trigger on: buffer these sites, hexbin.
---

# geo-analyze

One question, one op, one new file. The op runs on a layer (and, where it needs one, a second layer), writes the result in the
format the output extension names, reads it back to check it, and prints the sentences the methods page will carry, the findings,
a provenance record and the GeoPandas and PostGIS expression that does the same thing. The answer is a number or a layer file: data,
not a map. A map of it is made on the road, where the op runs on the map's job (rule 3).

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/geo_analyze.py" ops                                     # the ops and their parameters
python3 "$GMAP_ROOT/scripts/geo_analyze.py" buffer --in sites.csv --distance 2 --units km --dissolve --out footprint.gpkg --report footprint.json
python3 "$GMAP_ROOT/scripts/geo_analyze.py" population_covered --in footprint.gpkg --other tracts.gpkg --value households --out covered.gpkg
python3 "$GMAP_ROOT/scripts/geo_analyze.py" nearest --in venues.gpkg --other sites.gpkg --units mi --id-field site_id --out venues_nearest.gpkg
python3 "$GMAP_ROOT/scripts/geo_analyze.py" hexbin --in drive_test.csv --resolution 8 --value rsrp --agg mean --out bins.gpkg
```

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read projections-guide        # any module in the table
```

| Module                 | Read it |
|------------------------|---|
| `projections-guide`    | for the measuring CRS: geodesic against projected distances and areas |
| `telecom-geo`          | for sites, sectors and what the layout analytics measure |
| `site-confidentiality` | before a buffer or Voronoi around confidential sites |
| `h3-grids`             | for data already on H3 (an h3 id column, FCC mobile hexagons): roll-ups with group shares and complete grids, beside `hexbin` for points and polygons |

Exit 0 done; 2 a usage error (an op parameter, an ambiguous CSV); 3 a check blocked and the output was removed (`--no-strict` keeps it).
The same ops run inside `geo-convert` (`--repair`, `--buffer`, `--clip-layer`, `--area`, `--op JSON`) and as an `ops:` list on a
MapSpec layer, so a map can carry its own analysis.

## The ops

| Question | Op and arguments |
|---|---|
| Area around sites, or distance bands | `buffer --distance 2 --units km [--dissolve]`; rings with `--rings 1,2,5 --units mi` (field `ring`, 1 is innermost) |
| A point for each area | `centroid`, or `centroid --inside` for a point that stays inside the shape |
| Cut a layer to an area | `clip --other area.gpkg` (by the polygons, not their box) |
| Where two layers overlap, or what is left | `intersect`, `union`, `difference`, `symmetric_difference` with `--other`; the other layer's fields get a prefix |
| Which features touch, fall inside or are nearest | `spatial_join --other B --predicate intersects|within|contains|nearest [--how inner] [--max-distance 5 --units mi]` |
| How far is the nearest site from each feature | `nearest --other sites.gpkg [--k 3] [--max-distance 10 --units km] [--id-field site_id]` → `nearest_id`, `nearest_distance_<units>` |
| Merge areas | `dissolve --by market --agg pop:sum,sites:count`; no `--by` merges everything |
| One feature per part; drop repeats; fix geometry | `explode`; `dedupe --fields a,b` or `dedupe --geometry`; `repair` (the fix for MAP-DATA-002) |
| Fewer vertices | `simplify --tolerance 50 --units m` (disclosed on the map) |
| Shapes drawn across 180 degrees | `antimeridian_split` (the fix for MAP-DATA-009) |
| An outline around points | `convex_hull [--by market]`; `concave_hull --ratio 0.3` for a tighter one |
| Best-server cells | `voronoi [--other market.gpkg]` (cut to the other layer) or `--bbox x0 y0 x1 y1`; one cell per site. `--param merge_m=150` makes masts of one site one cell (`merged_n` counts them); `--param max_km=8` cuts each cell to that reach, so a lone site does not own the desert (4.1.0). Each site takes the points within `merge_m` of it, the most crowded first; `--param merge_how=chain` links them in a chain instead |
| Cells into sites | `cell_sites --param radio=LTE --param net=2` groups OpenCelliD cells into their sites: LTE by eNodeB (cell id // 256), NR by gNB (`gnb_bits`); `cells` and `enodebs` count them. Run it before `voronoi` |
| How far along a network from a source (water from a dam, a cable from its landing) | `network_distance --param 'from=[-111.69, 33.52]' [--param gap_m=120] [--param speed_kmh=3.24]` on a line layer (or `from=dam` naming a point layer) → `dist_start_m`, `dist_end_m`, `arrive_h`; `gap_m` ties a branch drawn a few metres short of its canal; lines no source reaches are MAP-OPS-016. Modelled: the map says so (4.1.0) |
| Where a packet could have gone between two traceroute hops | `light_budget --param 'a=[-74.0, 40.7]' --param 'b=[-0.1, 51.5]' --param rtt_a_ms=2 --param rtt_b_ms=90` → one ellipse in the two-point equidistant CRS of the hops (set `crs.display` to it); light in fibre at c/1.468, an outer bound (4.1.0) |
| Size of each polygon, length of each line | `area --field area_km2 --units km2|mi2|m2|acres|ha`; `length --field len_mi --units mi` |
| How many points in each polygon; their total | `count_in --other sites.gpkg [--field sites]`; `sum_in --other sites.gpkg --value tenants` |
| Population or households inside each footprint | `population_covered --other tracts.gpkg --value households [--mode centroid] [--field hh]`; `--param within=city.gpkg` counts only the people of one area ("how many Londoners") and keeps the footprints whole |
| Share of a market's population in each footprint | `coverage_share --other tracts.gpkg --value population` (0 to 1) |
| Where footprints or sectors pile up | `overlap` (within the layer) or `overlap --other other_footprints.gpkg` → `overlap_count`, `overlap_area_km2` |
| Density on a grid | `grid --size 500 --units m [--agg mean --value rsrp]`; hexagons with `grid --shape hex --size 500 --units m` |
| Fill a footprint's hole (a stadium bowl, a courtyard) | `fill_holes [--max-area 5000 --units m2]` (1.16.0) |
| A building's 3D form from its outline | `massing --form solid|courtyard|stepped|raked [--height-m 40]` → parts with `base_m`, `height_m` (extrude with `height_field: height_m, base_field: base_m`). `stepped`: `--param 'tiers=[{"inset_m": 0, "height_m": 12}, {"inset_m": 20, "height_m": 60}]'` (a podium and a tower); `raked`: stands rising from the footprint's hole (or `--other opening.gpkg --param opening=other`), `--param row_m=3 --param rake=0.55 --param start_m=2 --param top_m=30`, `--param 'sides=[{"from_deg": 315, "to_deg": 45, "top_m": 20}]'`, `wall_m 3, wall_above_m 4`. Modelled heights: say so (MAP-OPS-010) |
| Cut every feature by another layer's pieces | `split_by --other pieces.gpkg [--id-field piece]` (STRtree: thousands of lines into dozens of pieces in seconds) |
| Fewer lines where a network crowds | `thin_lines --cell 2 --units km --max-per-cell 2 [--rank-field importance]` (disclosed on the map) |
| Where a count concentrates, one dot per N | `dot_density --value population --per 1000 [--seed 1]` → points with `dot_value` (draw as `role: points`, small, `@brand.emphasis`; the dots are not locations: MAP-OPS-011) |
| A smoothed surface from many points | `density_surface [--bandwidth 1.5 --units km] [--classes 5] [--weight w]` (spec options `cap`, `scale`, `within`, `outside`, `by`, `per`) → bands with `band` 1 to k (draw as a choropleth on `band` with labels Lowest to Highest; a pattern, not values: MAP-OPS-012) |
| Where roads meet (vias on a circuit-board map) | `junctions [--min-degree 3] [--merge 15 --units m]` on a line layer → points with `degree` (line ends meeting) and `nodes_merged`; crossings are noded, so a bridge counts as a junction (5.20.0) |
| Which way the streets run | `orientation [--bins 36] [--tolerance 5] [--param by=city] [--rose-title T]` → `bearing` (0-180) and `length_m` per line; `<out>.stats.json` (share on the compass grid, orientation order) and the rose figure `<out>.rose.svg` beside the file (5.20.0) |
| The share of each class in each area (a caption's number) | `class_share --other hoods.gpkg --param by=walk_min_band --param within=hoods [--param measure=length]` → one row per area with `share_<class>` and `<out>.stats.json` beside the file, for a caption or a story beat to read (5.12.0) |
| The walk to the nearest of many sites, along streets | `network_nearest --other fountains.gpkg --param sites=other --param speed_kmh=4.5 [--param 'bands=[5,10,15]'] [--param compare=FILE: a what-if's extra sites, with the minutes each street saves] [--param split=segments]` on a line layer (any number of sites, offline) → `walk_min`, `walk_min_band`; `compare` adds `walk_min_before` and `changed` (a what-if). An area site (a park) is entered anywhere along its edge, and paths inside it are at 0 (5.11.0: `entry: edge`, the default for areas; `centroid` for its middle). Modelled: the map says so in its small print |
| Movement between places | `flow_lines --to-x d_lon --to-y d_lat --value trips [--bend 0.18] [--top 20]` on a table whose points are the origins (read with `x:` and `y:`), or `--to-id dest --other places.gpkg --id-field code` → curved lines with `flow` (draw as lines, `symbol: {graduated: true}` on `flow`: MAP-OPS-013) |
| Two sources of one boundary that disagree at the edges | `reconcile --other extent.gpkg --tolerance 25 --units km [--threshold 0.5] [--id-field piece --param 'overrides={"timgad": true}']` → `<other>_share`, `<other>_share_in` |
| Areas resized by a count (a cartogram) | `cartogram --param value=population --param method=contiguous|noncontiguous|dorling [--param shape=square] [--param max_error=0.05] [--param id_field=name]` on polygons → resized areas with `carto_area_error` (contiguous, non-contiguous) or circles with `carto_move_km` (Dorling); MAP-OPS-031 when the areas miss their values by more than `max_error`, 032 for areas with no value, 033 for a circle pushed far from its place, 034 when the value looks like a rate (a cartogram sizes counts). The map has no scale bar and no true-shape ground; `cartogram.py morph --spec map.yaml --layer L --out D` makes the true-shape-to-cartogram video (5.21.0) |
| A value measured at points, between them (signal, temperature, on-air dates) | `interpolate --value rsrp [--param method=idw|linear|rbf] [--param as=bands|lines|raster] [--param classes=5] [--param max_dist=auto] [--param unit=dBm]` on points → bands (`band`, `band_label`), isolines (`value`, `label`) or a smooth surface; nothing past twice the samples' spacing; a leave-one-out error in the methods line (MAP-OPS-035), 036 under 10 samples, 037 when the error passes 25% of the range; a date gives "reached by" bands. Interpolated measurements, never coverage (5.23.0) |
| Wind or current arrows on a grid | `vector_field --param u=u10 --param v=v10` (or `--param speed=ws --param direction=wd --param direction_is=from`, or `--param u_raster=u10.tif --param v_raster=v10.tif`) `[--param spacing_mm=6] [--param calm=0.5]` → points with `speed`, `bearing` (to), `calm`, `tier`; draw with `symbol: {shape: arrow, rotate_field: bearing, length_field: speed}` (MAP-OPS-038, 039). `vector_field.py openmeteo --bbox W,S,E,N --out winds.geojson` for the current wind (5.23.0) |
| Origin-destination volumes on a road or fibre network | `flow_assign --other roads.gpkg --param network=other --param to_x=d_lon --param to_y=d_lat --value trips` → the network's pieces with `flow` and `pairs` (graduated widths); modelled paths, not measured traffic (MAP-OPS-040); unrouted pairs MAP-OPS-041 (5.23.0) |
| Everything from one place, as a tree | `flow_tree --param to_x=d_lon --param to_y=d_lat --value tonnes` on rows that share one origin → branches with `flow`, `level`, `members`; branches show grouping, not the route (MAP-OPS-042, 043) (5.23.0) |
| Many files into one table (37 isochrone runs) | `append --param files=iso/*.gpkg` (or `layers: [a, b]` in a MapSpec) → one layer, `source_layer` naming each row's file (5.25.7) |
| People where they live, not spread over each zone | `dasymetric --value population --param mask=other --other buildings.gpkg` (or `--param mask=built-up` for WorldCover, `--param mask_raster=wc.tif --param 'weights={"50": 1, "40": 0.15}'`) → inhabited parts with `<value>_dasy` and `density_km2`; zones with no mask MAP-OPS-045; `population_covered --mode dasymetric --param mask=...` counts a footprint's people where they live (5.23.0) |
| A line network as a diagram (a metro map, a fibre ring) | `schematize [--param spacing=equal|proportional] [--param line_field=line] [--other stops.geojson --param layer=stops] [--param snap_m=150]` on lines → the lines at 0, 45 and 90 degrees between stations and junctions (`sch_edges`, `sch_stations`); `--param output=stations` on the stops (with the lines as `layer`) moves each stop to its station (`sch_kind`, `sch_lines`). MAP-SCH-002 when the layout does not settle (edges off the grid, turn order changed, a node with more than eight branches), 003 for a crossing the ground does not have, 004 for stops far from every line. Not to scale: the map says so and shows the true lines in an inset (5.23.0) |
| Events by place and time (a space-time cube) | `space_time_bins --param time_field=raised_at [--param unit=hour|day|week|month|quarter|year|auto] [--resolution 8 or auto] [--value v --agg sum] [--param grid=square --param size=500m] [--param slab_m=40]` on points → one hexagon per cell and period with `count`, `stc_value`, `stc_period`, `stc_start`, `stc_label` and the slab's `stc_base_m`, `stc_top_m`, `stc_at_m`; MAP-STC-002 for too many or too few periods, 003 for unreadable times, 005 when the slabs hold too few events to read. Drawn on a 3D web page and in an orbit video; print is refused (MAP-STC-004): `space_time.py by-time` writes the small multiples by time (5.23.0) |
| Density in H3 hexagons | `hexbin [--resolution 8 or auto] [--value rsrp --agg mean|sum|median|max] [--min-count 3]` |
| The rest | `as_of`, `depressions`, `flow_ends`, `sample_along`, `sea_route`, `trace_downstream`: `geo_analyze.py ops` prints each one's parameters |

## Rules

1. **Units are always stated.** Distances take m, km, mi or ft; areas km2, mi2, m2, acres or ha. A number with no unit is metres.
   Repeat the unit in the reply, and name the field the result went into.
2. **Nothing is measured in degrees.** Every distance, buffer, grid and overlap is computed in a projected CRS picked for the data
   (UTM for a local extent, Conus Albers for the lower 48, an equal-area projection elsewhere); the result comes back in the layer's own CRS.
   Area and length fields are geodesic on the WGS84 ellipsoid, so they do not depend on that pick. The provenance names the CRS used; say it
   in one phrase when the person asks how a number was made.
3. **The result is a layer file plus a report: data.** For a map, run the op on the map's job, so its inputs, its output and its method
   note are recorded and the layer keeps its sources' credit: `gmap.py data derive footprint --op buffer --in sites.csv --param distance=2
   --param units=km --out footprint.gpkg` (the same ops; each option as `--param key=value`, the second layer as `--other`), or put the op
   in the MapSpec as `ops:` so the map carries it. A file already made here enters the job with `gmap.py data file <name> --path <file>
   --source "..." --license "..."` (its inputs' own; never invent them). The map is then made on the road (`map-create`: `gmap.py draft`,
   `gmap.py build`, `gmap.py grade`), never by a build of your own. `cartogram.py morph` (a video) and `space_time.py by-time` (small
   multiples) write deliverables from a job's MapSpec: put each file on the job with `gmap.py record FILE --tool cartogram|space_time`
   and grade it with `gmap.py grade --of FILE` before hand-over. The report JSON holds notes, findings, the provenance record and the
   equivalent expressions.
4. **Population figures carry their vintage.** `population_covered` and `coverage_share` apportion a count by area (uniform density inside
   each zone; say so). When the zone layer came from the library (ACS 5-year population, households), read the entry's `vintage` and state it
   with the number ("about 42,000 households, ACS 2020-2024"). A rate (a percent, a density) cannot be apportioned; MAP-OPS-004 says so; use the
   count it was made from.
5. **Privacy.** No op geocodes anyone and none is run on a list of individuals. Site lists marked client-confidential keep their treatment
   (`site-confidentiality`); a buffer or Voronoi around a confidential site reveals its position, so apply the coordinate reduction first or keep
   the map internal.
6. **A Voronoi cell is geometry, not coverage.** Say "best-server by distance" and never "coverage"; no propagation, terrain or antenna pattern is
   in it (MAP-TEL-020 applies to the map).
7. **Findings.** MAP-OPS-002: a buffer wider than 500 km is approximate; MAP-OPS-003: a join matched nothing; MAP-OPS-005: slivers were reduced;
   MAP-OPS-006: more than 50,000 cells; MAP-OPS-007: a nearest search with no bound on a large layer. Report each in one line with the fix.

## Telecom examples

- *Households in a sector footprint.* the coverage-map pipeline (`/geo-spatial-mapping:map-run coverage-map`) writes the wedges; then `population_covered --in wedges.gpkg --other blockgroups.gpkg --value households`.
  Overlapping wedges each count the households under them; `dissolve` the wedges first for the site total.
- *Sites within 1 mile of each venue.* `spatial_join --in venues.gpkg --other sites.gpkg --predicate nearest --max-distance 1 --units mi --how inner`,
  or `buffer --in venues.gpkg --distance 1 --units mi` then `count_in --other sites.gpkg`.
- *Overlap of n41 footprints.* `overlap --in n41_footprints.gpkg --units km2`; map `overlap_count` as a choropleth of the footprints.
- *Drive-test bins.* `hexbin --in drive_test.csv --resolution 8 --value rsrp --agg mean --min-count 5`, then `map-create` with the cells as a choropleth
  of `rsrp_mean`. Resolution 8 is about 0.7 km2 per cell; 9 for a venue cluster.
- *Best-server cells for a market.* `voronoi --in sites.gpkg --other market.gpkg`, labelled "best server by distance".
