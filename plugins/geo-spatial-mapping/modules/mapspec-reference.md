---
name: mapspec-reference
description: >
  KNOWLEDGE MODULE - read by map-create. The MapSpec, field by field: layers, roles, symbols,
  classification, elements, names, context, basemap, extent, theme and the worked examples, as the builder reads them.
  Read the part for your map: modules.py read mapspec-reference --for <intent>.
---

# mapspec-reference

## A MapSpec

```yaml
mapspec_version: 1
id: az-water-share                 # file names start from this
template: letter-landscape         # letter-landscape | tabloid-landscape | arch-d | 16x9-slide | square-social | portrait-social
                                   # portrait-social (4:5, 1080 x 1350 px): a social post of a tall subject (a city, Arizona, a corridor)
theme: light                       # light (default) | dark; dark only when the person asks for it, never because the map is for a screen or social post
style: {look: auto}                # auto (default) picks focus (areas), clean (points), network (lines), terrain (relief) or surface (raster) from the data;
                                   # bold (a quarter larger, for slides and social) and dark (a dark ground) only when asked; classic: the 0.16 look
focus: {mask: auto, lift: true}    # auto: a choropleth or grid fades the land around it and sits on a soft shadow; area: <layer id> picks the outline
#   2.3.0: area may name a point or line layer: the mask opens reach_mm (default 6) around them on the sheet; the lift stays for areas
# elements.source_note.style: consolidated (one Sources: line, each organization once; default on slide and social) or detailed (print default);
#   what each output credits, and for which layers: gmap.py show display --part credits
message: "Water makes up a small share of Arizona county area, highest along the Colorado River."
audience: external                 # any | internal | external | regulatory; who sees the map (default external, the safe assumption)
task: [market-rollup]              # optional: what the map is for; the library warns when a layer says it is a poor fit
extent: {mode: fit_layers, padding_pct: 5}   # 5 is the print default, 6 a page's (policy.yaml values.extent); leave it out to take the default
basemap: {provider: bundled}       # or none; streets or terrain: {provider: carto-positron, style: light_all} after the `basemap-render` module's steps have prepared the tiles;
                                   # your own vector tile file as the ground, nothing to prepare: {provider: pmtiles, source: pmtiles:FILE}
                                   # 1.21.0: bundled: none (a bare page: no land, water, boundary lines or context pack) | land (no boundary lines) | full
layers:
  - id: counties
    source: {type: ref, id: ref.boundary.us.county.cb}       # or {type: file, path: data.gpkg, layer: counties}
    role: choropleth
    value_field: water_share_pct
    classification: {method: jenks, classes: 5, rounding: nice}   # auto (the default: one rule picks jenks, quantile or one class per value, and classes: auto five, four or three by the count of areas) | quantile (equal_count) | equal_interval | pretty (rounded) | geometric | jenks | std_dev | log | head_tail | manual | categorical; rounding: nice (default) | none | a number
    legend: {title: "Water share of area (%)"}
    # a library layer needs no provenance block: the entry supplies source, license and vintage
labels:
  - {layer: counties, field: NAME}
names: {on: true}                  # place names from the bundled Natural Earth 10m data: cities, water bodies and admin-1 names (states, provinces, regions), tiered by scale; on by default, `on: false` turns them off
context: {preset: auto}            # roads, urban areas, lakes and rivers from the bundled Natural Earth 10m data; presets auto | none | roads | urban | water | full | terrain
elements:
  title: {on: true, text: "Water Share of County Area, Arizona", subtitle: "2025 boundaries"}   # tagline: "#Series · Item · Theme" adds a slanted line
  legend: {on: true}               # no position: the default corner applies
```

## Field notes

Each note says what a key does. The version that added it is in the plugin's changelog, not here.

<!-- for: all -->
### Every map

- a layer's highlight: {column: band, in: [n41]} draws those features full colour and a fifth larger, the rest of the layer greyed at 30%; {column: MW, min: 1000} | {max: 5} | {top: 8}, rest: fade (keep the colours), rest_opacity: 0.4 4.0.0: rest: neutral draws the rest in the brand's greys, solid, so the highlighted features are the only colour on the layer `outline: true` draws one line round the highlighted areas together, and `rest_label` writes the key's line on the faded rest.
- a layer's emphasis: primary | supporting (55%) | background (30%) | auto (default: the layers the message names are primary, the rest supporting)
- a library service layer's filter goes in its source: {type: ref, id: ..., where: "VOLT_CLASS IN ('345','500')"}; a file layer uses filter: {column, in} (or not_in: every other value; 5.25.17)
- source: {type: ref, id: ref.boundary.us.protected.pad-us, preset: parks}: a filter the entry names (here: open-access parks and green space, 0.25 acre or more, joined by name); export.px_scale: 2 (or build_map.py --px 2x) draws the PNG at twice the template's size
- elements.figures: {on: true, items: [{svg: section.svg, position: lower-left | upper-left | ..., w_mm: 110} | {svg: ..., rect_mm: [x, y, w, h]}]}: an SVG drawn into the map frame on every build (a section box, a chart), stacked beside the corner's elements; labels keep clear of it. rect_mm is measured from the map frame's top-left corner, not the page's ( `from: page` measures it from the page)
- source.variant: [04, 35] merges two states' files of one library entry into one layer (each row keeps _variant)
- crs.clip_to: auto | frame | hemisphere | none. A projection with a far side (two-point equidistant, orthographic, azimuthal) folds long lines back across the map; auto (default) cuts them where they jump and clips them to the frame. A layer's fit: false keeps it out of the frame (every layer fit: false is a PlanError). A ring round a pole in a projected crs.display is drawn whole (MAP-DATA-009 INFO)
- change a MapSpec with map_restyle.py --set (or gmap_common.dump_mapspec): plain PyYAML writes on: back as true: (read as on again since 1.13.0)

<!-- for: choropleth, comparison, coverage, access, reference -->
### Classed areas (choropleth, comparison, coverage, access, reference)

- a layer's highlight: auto writes the highlight the message implies (values it names, "top 5", "cheapest" or "highest" of a classed number); extent: {mode: fit_message} frames what the message names (its highlighted features when it has them), the rest as surroundings (padding_pct default 14); elements.legend: {direct: auto} names lines and categories on the map and takes them out of the key (a layer's legend: {direct: true | false} decides for it); legend: {counts: bars | numbers} on a classed layer (or elements.legend.counts for all) draws the features per class beside each class; build_map.py --draft writes <stem>_draft.png and <stem>_mute.png only; the message-check module has the loop and the MAP-STORY findings
- a line layer's symbol.opacity (the layer as one see-through group: crossings of one class do not darken) and symbol.stroke_opacity (each stroke's own); a class of a line layer keyed as a line (legend.swatch: line) is at least 1.0 mm wide
- classification.colors works on numeric classes too ([null, null, null, null, '@brand.status.danger']: null keeps the ramp's colour); manual breaks print at their own precision (5–10); a point layer reads symbol.stroke, stroke_width (0: no casing) and fill as well as color

<!-- for: site-map, network, coverage, story, explore -->
### Points, callouts, marks and detail insets

- style.hierarchy: off draws every layer at full strength; a proportional layer's symbol.scale_with: <layer id> shares that layer's size scale
- Sources (moved from map-create in 3.0.0): a service entry (FEMA flood zones, HIFLD cellular towers, FCC CMAs, transmission lines) is fetched once for the map window and kept, so a rebuild sends nothing; source: {type: ref, id: ..., where: "SFHA_TF = 'T'"} filters any library entry, a service or a file (the where goes inside source); venue, site or business addresses become points with source: {type: geocode, table: venues.csv, address: [street, city, state, zip], purpose: venues} (the geocode-addresses rules apply); data on the H3 grid: source: {type: h3, ...} (h3-grids)
- elements.callouts: {on: true, items: [{text: "Large-load queue", figure: "692 MW", at: [lon, lat] | layer: id, where: {field: value}}]}: the figure set large
- elements.detail.window_name: false leaves the inset's name off its window on the map (it is drawn by default); a callout whose place is just outside the detail inset's window points into it, and its box prefers water or empty ground
- elements.marks: {on: true, items: [{type: ring, layer: id, where: {field: value} | at: [lon, lat], radius_mm: 5, label: "Quincy"}, {type: arrow, to: [lon, lat] | {layer, where}, from: [lon, lat] | offset_mm: [dx, dy], label: "692 MW queued"}, {type: bracket, from: [lon, lat], to: [lon, lat], label: "42 km with no site", side: left | right}]}: marks that point without explaining, in the label ink; labels keep clear of them; a place not found or outside the frame is MAP-CART-026 (WARN, not drawn). Three on one map is the most that reads
- elements.detail: {on: true, layer: id, where: {field: value} | bbox: [w, s, e, n] | subject: true, title, position: lower-left, w_mm: 70, pad: 0.25}: a detail inset: the same layers drawn closer in a corner, with its own scale bar and its window outlined on the map (for a subject that is small in a frame that has to stay wide). The locator (inset_map) says where the map is; the detail says what is at one spot on it
- elements.detail takes layers: [ids, or inline layers], opacity, basemap: {...} and width: legend (as wide as the legend)

<!-- for: terrain, art, imagery -->
### Relief, rasters and sections

- Symbols: a role: polygons layer with no fill (or symbol: {fill: none}) is an outline: no fill, its edge in the next palette color at 0.4 mm, so relief and context show through (1.2.0). Color it with symbol: {fill: "@brand.categorical.2", opacity: 0.4} (inside symbol, not at the layer's top level); symbol.stroke names the edge (drawn at full strength even in the fill's color), symbol.stroke_opacity its strength, symbol.dash: dashed | dotted | [1.2, 0.8] dashes it (a tribal or planning boundary), and the legend swatch shows the same. A point layer with symbol: {shape: none} draws only its labels (names at chosen spots; no legend entry)
- elements.title.halo: glow (default: a soft cloud of the page colour under the title block) | crisp | thin | none; crisp is the default over imagery; elements.title.subtitle_style: italic draws the subtitle slanted (a challenge line)
- classification.ordered (read so for an order of number bands, "0-5 min" ... "15+ min"): one ramp of a brand anchor, strongest at `strong: last` (the far end, the default) or first; `exception: "15+ min"` draws that class in the brand's danger colour beyond the ramp. The class the message, a callout or a beat names is drawn 1.5 times wider and on top. symbol.width: auto measures a dense network's spacing on the sheet (0.15 to 1.5 mm; a slide's floor is 0.25). raster.treatment: auto mutes imagery under data (natural keeps it). names.neighbourhoods: auto draws Overture's neighbourhood names at 1:300,000 and larger (ground_detail.py prepare --spec reads them once)
- elements.section: {on: true, line: [[lon, lat], [lon, lat]] | {layer: cut}, sun: auto, labels: [{text, at: [lon, lat]}], ends: [A, "A′"], title, position, w_mm, dem}: a terrain cross-section box (true scale, or the least exaggeration that fits), the cut dashed on the map; with a one-sun hillshade (sun: auto) the air in shadow and the grazing rays, exact when the cut runs along the sun's bearing
- a layer's fit: false makes it annotation (landmark points, a section line): the fit and the cover checks leave it out. A raster other than the hillshade that fills the extent makes the map picture-led: its vector layers are annotation unless one says fit: true
- a relief or raster read from a FILE that ends just past the map's box keeps the frame on its data (moved, then zoomed in at most 15%); one that ends deeper in is MAP-CART-040: fetch the DEM for the whole frame. A layer's alignment_check: false leaves it out of MAP-CRS-007
- role hillshade takes one sun: hillshade: {azimuth: 278, altitude: 18, cast_shadows: true, opacity: 0.6, max_px: 4096}

<!-- for: explore, story -->
### Web maps

- web: extrude: {per_unit_m: 25, value_field: n, unit: collaborator} draws a bar chart (the legend says the scale); extrude.moments: [c0, ..., c18] keeps values per moment for a flythrough timeline grow: {layer, start, end}; a large extruded grid is dissolved by value (extrude.dissolve: off tiles it); webmap.relief_colors (48) writes the page relief as a palette PNG; source.widen reads a layer wider
- web: webmap.size_budget_mb (default 500, 1-2000): the page size that blocks (MAP-WEB-020); above 16 MB it is a file, not an artifact. A tiled layer that starts above the page's opening zoom is MAP-WEB-047; a period layer is tiled by what one period shows
- web: a line layer too dense for a tile at the opening zoom (a city's streets) gets a level of detail: every line from the zoom where they fit, and below it the lines of each class joined end to end and simplified for each zoom, so the network shows at city zoom (one feature per class and tile; no popup on the joined lines). lod: {lod: off} on the layer keeps the old tiling

<!-- for: story -->
### Stories

- story: {claim, beats: [{role, title, say, figure, show: {view, focus, highlight, layers, time, marks}, hold}], counters, outputs}: one story, many formats (the map-story skill and the story-beats module; scripts/story.py plan | build). A map without it is a single map, as before

<!-- for: imagery -->
### Pictures of the ground (imagery)

- the picture is a `role: raster` layer, usually a library entry read for the map's window (`source: {type: ref, id: ...}` for land cover, a satellite or aerial picture, night lights); it is drawn as itself and never shaded as relief
- land cover: `raster: {ramp: categorical}` keeps the producer's classes, names and colours (`colors: publisher`, the default; `brand` for the brand's); `raster.groups: [{label, classes, color}]` merges classes into the few the message needs (`classes: rest` for the others; without `color` a group takes its largest class's own)
- a satellite or aerial picture: `raster.rgb: true` (or three band numbers, `[4, 3, 2]`) draws the bands as colour with no ramp and no legend; `raster.treatment: natural` keeps its own colours (auto mutes a picture that is ground under other layers)
- a filled area or an opaque raster hides the ground: lakes, wide rivers, borders and context roads (over a picture the coast too) are drawn over it, unless the data is about water; `basemap: {over_data: false}` leaves the data on top
- night lights and other counts: `raster: {ramp: sequential, stretch: log}` for a skewed count; `vmin`, `vmax` fix the range
- the date: a picture is of one time and one sensor; name its date or season and its source in the subtitle or the source line. One picture per period is an atlas by time (`map-atlas`, `imagery.py series`)

<!-- for: field -->
### Measured and modelled fields (field)

- the field is a `role: raster` layer (a model or analysis grid: temperature, precipitation, wind, snow depth, air quality), drawn in classes on a
  ramp that suits its measure: `raster: {ramp: sequential}` for an amount, `raster: {ramp: diverging, midpoint: 0}` about a value that means
  something (0 °C for freezing); `classes: [breaks]` gives a classed legend, `unit` names the measure in it
- a field is of one time: name the model run and the valid hour (or the period of an analysis) in the subtitle or the source line, and the grid
  and its spacing in the method note; say where the grid ends when it stops inside the frame

<!-- for: reference -->
### Reference maps (reference)

- one colour per holder: `classification: {method: categorical}` on the holder's name field, the holders the message names first (`highlight: {column: NAME, in: [...]}`), the rest kept quiet (`rest: neutral` in the same block)
- the names are the map's content: `labels: [{layer, field, fit: area}]` sets each holder's name inside its area; `names.places` (`capitals`, `major`, `all`) sets how many towns are named, `names.marine: true` names the seas (auto names them when the subject is at sea or the words name a sea), on paper and on a page
- a historical map (data from a historical library entry or hist_fetch) names its places from its own data, as they were then; today's place names are left off unless `names: {modern: true}` asks for them as a reference (5.24.2)
- a map of a past year states its year (title or subtitle) and draws no modern towns unless asked: `names: {on: false}` with the period's own towns as a points layer

<!-- for: all -->

By default the title sits inside the map at the upper left with no panel behind it (the logo has none either), the legend is at the upper right with the north arrow just left of it, the logo (as tall as the scale bar) is at the lower left with the scale bar to its right, and the locator inset is at the lower right, zoomed out at most 5x from the map (`inset_map: {max_zoom_out: N}` changes it; the box on the locator is the main map's whole frame, so a wide map gives a wide box); the source lines and date sit under the map. `elements.title: {placement: outside}` restores the title band above the map.

**Always use the default positions.** Do not write a `position` unless the person asks for an element somewhere else, and do not move an element
because it sits on data: the builder keeps every element in its corner and shrinks the map a little to keep that corner clear. When the person asks for
a different arrangement, write the corner they named; `position: auto` lets the builder move that one element to a freer corner.

**A changed default needs the person's words.** The defaults are in `data/policy.yaml` (`policy.py show`): light theme, title in the
map, the corners above, logo, locator, names, context and ground on, the look and the hierarchy chosen by the builder. Every build lists what
the MapSpec changed, in its digest and in `<stem>.result.json` (`deviations`): **asked** when `asks:` carries the person's words for it,
**unexplained** when it does not. Write the ask when you write the change, in their words, never a reason of your own:

```yaml
theme: dark
asks:
  - {set: theme, words: "make it dark, like a circuit board"}
  - {set: [names.on, context.preset], words: "no labels and no streets"}
outcome: explain                   # what the map is for: explain | compare | locate | inventory | monitor | explore | sequence | evoke
```

`intent` (5.0.0) names the kind of map in one word, so the switches that belong together move together: `site-map`, `choropleth`,
`network`, `terrain`, `transit`, `coverage`, `comparison`, `access`, `story`, `explore`, `art`, `cartogram`, `imagery`, `reference`, `flow`,
`schematic`, `space-time-cube` (`gmap.py intents`). `imagery`
(5.22.0) is a map whose subject is a picture of the ground: land cover classes, a satellite or aerial picture, night lights, drawn as
itself (never shaded as relief); the brief's words take the land-cover, satellite-imagery or night-lights need. What an intent sets counts as
explained (`art` turns the names, the context, the bundled ground, the legend, the scale bar, the north arrow and the locator off, and
leaves out the checks that ask for them). A build run by a job (`gmap.py draft`, `gmap.py build`) draws a default changed with no ask and
no intent at its default and says so (MAP-POL-001); a direct build only lists it.

`outcome` says what the map is for, from the request: explain (one point), compare (a pattern across places), locate (find things),
inventory (what is where, exactly), monitor (status at a glance), explore (a web map to dig into), sequence (a story), evoke (the look is the
point). `secondary_outcome` adds a second. `elements.frame: {on: false}` draws no line round the map; `elements.title.supplied: true` (or
`[subtitle]`) marks text the person wrote, which is drawn as written and not marked by the text check; `focus.mask` takes `none`, `off` and
`on` like the other switches. A title above the map (`elements.title.placement: outside`) moves the title only: the logo stays in the map.

**Light is the default theme.** Use `theme: dark` only when the person asks for a dark map. Dark draws on a very dark grey (never black) with land,
water, the locator and the frame kept apart by the contrast rules in MAP-A11Y-006.

**Every map carries place names and context unless told otherwise.** The `names:` block draws city, water-body and admin-1 (state, province, region) names from the bundled
Natural Earth 10m data, tiered by scale (a state or province map names the big cities, a metro map the towns), placed by the label engine so they never collide
with the data labels; `names: {on: false}` turns them off, and `names: {exclude: ["Fort *", Gila Bend]}` leaves out a name or a pattern. `names: {add: [{text: Cooper River, at: [-79.922, 32.776], kind: water}]}`
sets a name the gazetteer lacks at its place (`kind: area` for a district; `town`, `city` or `village` stands beside its dot, in the map's own
type; a name outside the map or with no room is a finding).
`names: {script: latin}` keeps one script on the map for a reader of English (Αθήνα is drawn Athens, München stays); MAP-LOC-005 says
when a map mixes scripts. The `context:` block draws roads, urban areas, lakes and rivers from the same bundled data
under the data layers: `auto` (the default) is `full` on a site map, water only under a choropleth, and nothing over a tile basemap; `none`, `roads`,
`urban`, `water` and `full` set it outright. Both come from the plugin's own files, so a map stays offline. On a US map, `context: {roads: tiger}` (or `tiger-prisec`) draws the Census TIGER roads instead, once the file is in the library cache (`ref_fetch.py fetch ref.infrastructure.us.road.tiger-primary`); until then the Natural Earth roads stand in. Say in one phrase when names were thinned
or context was left off, and why.

<!-- for: all -->
**Four layer keys do data work the person would otherwise do by hand.** `repair: true` on a layer makes invalid geometry valid before anything
else looks at it (the same repair as `geo-convert --repair`, logged with the area change; a repair that moves more than 1 percent of the area
blocks with MAP-DATA-002, because that is a data problem to show the person, not to fix quietly). A `join:` reads the layer's `value_field` and
the classification's `denominator` as numbers whatever their names look like, and keeps every other code-like column (FIPS, ZIP, ids) as text with
its leading zeros; `join: {numeric: [col, ...]}` names any further column to read as a number. `classification: {normalize: area_km2}` (or
`area_mi2`, `area_m2`, `area_ha`, `area_acre`) divides the value by each feature's geodesic area, so a count becomes a density without a
denominator column; the legend title gains "per km²" and the methods page records the division. `classification: {midpoint: auto}` picks the
diverging palette and centres it: on 0 when the values run below and above zero (a change, a net add), else on the median; a number is used as
given. Use one of `normalize` and `denominator`, and never a `midpoint` with a categorical method (MAP-SPEC-006).

<!-- for: all -->
**A layer can be computed, not just drawn: `ops:`.** A list of geoprocessing steps runs on the layer after its join and repair, in order
(the `geo-analyze` ops: `buffer`, `clip`, `intersect`, `union`, `difference`, `spatial_join`, `nearest`, `dissolve`, `explode`, `dedupe`, `repair`,
`simplify`, `antimeridian_split`, `convex_hull`, `concave_hull`, `voronoi`, `area`, `length`, `count_in`, `sum_in`, `population_covered`,
`coverage_share`, `overlap`, `grid`, `hexbin`, `cartogram`, `interpolate`, `vector_field`, `flow_assign`, `flow_tree`, `flow_ends`, `dasymetric`, `schematize`, `space_time_bins`,
and 5.24.3's `filter`: `{op: filter, field: name, equals: "Akrotiri"}`, or `in:`, `not_in:`, `contains:`, to keep features by a column's value; and 5.25.6's `group`: `{op: group, field: habitat, groups: {Fields: [Arable*, "Improved grassland"], Water: ["Fen*", "Open water"]}}`
gathers a text column's values into the classes the map draws, in the column `habitat_group`). An op that works
against another layer names it with `layer:` (`clip_layer:` for a Voronoi, `network:` for flow_assign, `mask:` for dasymetric);
that layer is loaded first whatever the order in the spec, and a layer that is only there for the ops gets `draw: false` (loaded, joined, never
drawn, never in the legend, the extent, the web page or the data package; its source still goes in the source note). Nothing is measured in
degrees: a buffer or a grid is computed in a projected CRS chosen for the data, or in `crs: {measure: EPSG:26912}` when the person wants one
pinned; areas and lengths are geodesic. Each op writes one sentence to the methods page with the GeoPandas expression that does the same, and a
record to the provenance. An op that leaves a drawn layer empty blocks (MAP-OPS-003); an op naming a layer the spec does not have is MAP-SPEC-007;
a missing parameter is MAP-OPS-008, found before any data is read. "How many households are inside 2 km of these sites" is two ops and a helper:

```yaml
layers:
  - id: tracts
    source: {type: ref, id: ref.boundary.us.tract.cb500k}
    join: {table: acs.csv, left: GEOID, right: geoid, columns: [households]}
    draw: false                                  # a helper: available to the ops below by its id, never drawn
  - id: footprint
    source: {type: file, path: sites.csv, x: lon, y: lat, crs: "EPSG:4326"}
    role: polygons
    ops:
      - {op: buffer, distance: 2, units: km, dissolve: true}
      - {op: population_covered, layer: tracts, value: households, field: hh_covered}
    legend: {title: "2 km around the sites"}
```

<!-- for: cartogram, choropleth -->
**A cartogram resizes each area by a count: `op: cartogram` with `intent: cartogram`.** `method: contiguous` (the default) keeps the areas
touching and bends their shapes until each one's share of the map is its share of the value (a flow-based cartogram; `max_error`, default 0.05,
is the area error it stops at, the share of the map drawn in the wrong area, and the methods page states the error reached and the areas
furthest off); `noncontiguous` shrinks each area in place about its own
centre, the densest at true size; `dorling` draws a circle (`shape: square` for squares) of the value's area near each area's place, pushed
apart so none overlap. The value is a count (people, votes, sites), never a rate (MAP-OPS-034); an area with no value is drawn at a floor and
named (MAP-OPS-032). The intent turns the scale bar, names, context and bundled ground off (a cartogram has no ground scale and no true shape
under it) and the locator on; the legend says what the area shows ("Area shows people (2019 estimate)") unless `legend.note` is written, and
the colour may show the same value or a second one. For a non-contiguous map, draw the true outlines under it as a second layer with no fill.
`cartogram.py morph --spec map.yaml --layer countries --out video/` makes a short MP4 from the true shapes to the cartogram (contiguous and
non-contiguous).

```yaml
intent: cartogram
layers:
  - id: countries
    source: {type: ref, id: ref.boundary.world.country.ne50, where: "CONTINENT = 'Africa'"}
    role: choropleth
    ops: [{op: cartogram, value: POP_EST, method: contiguous, id_field: NAME}]
    value_field: POP_EST
    legend: {title: People (2019 estimate)}
```

<!-- for: choropleth, comparison, site-map, coverage, explore -->
**A small chart at each place: `role: charts` with a `chart:` block (5.23.0).** `kind: pie | donut | bar | stacked | coxcomb | spark`, `fields`
the columns each chart is made of in one order (one colour per part on every symbol; at most six parts, the rest summed as Other:
MAP-CART-049), `size: {by: total, min_mm: 6, max_mm: 18}` (a pie's or donut's area shows its total; a coxcomb's petals sit at equal angles, the
first at the top, a petal's area its value; bars and stacks share one height scale, sparks one y scale). Areas are charted at their inside
point. Charts that collide move off their place by up to `max_shift_mm` with a thin leader, and the smallest that still collide are left out
(MAP-CART-050). The key gives the parts, then the size. On a page each chart is one SVG (Leaflet icon, MapLibre image), at most 500 (the
largest; MAP-WEB-048), the parts in the popup; the event video grows each chart over `time_field`. `gmap.py brief --map-type chart-symbols`
(or `coxcomb`) plans it from the library entry.

```yaml
layers:
  - id: markets
    source: {type: file, path: spectrum.csv, x: lon, y: lat}
    role: charts
    chart: {kind: pie, fields: [mhz_600, mhz_700, mhz_1900, mhz_2500], size: {min_mm: 6, max_mm: 18}}
    legend: {title: Spectrum by band (MHz)}
```

<!-- for: choropleth, coverage, site-map, comparison -->
**A value measured at points, carried between them: `op: interpolate` (5.23.0).** `{value, method: idw | linear | rbf, power: 2, max_dist: auto,
within: <land layer>, classes: 5, as: bands | lines | raster, unit}` on a point layer of samples: `bands` are polygons classed on `band` with
labels in the value's unit (`role: choropleth`), `lines` are isolines with `value` and `label` (`role: lines`), `raster` a smooth surface drawn as
a continuous ramp. Nothing is drawn further than `max_dist` from a sample (default twice the median spacing): no extrapolation. The samples are
drawn small over it (a `<id>-samples` layer is added unless the spec draws the same source; `samples: false` leaves it out). The methods line
and the op's record carry a leave-one-out error (RMSE and its share of the range): MAP-OPS-036 under 10 samples, 037 when the error passes
25 percent of the range; the legend note is "Interpolated from N points (IDW)". A signal surface is "interpolated measurements", never
coverage (MAP-TEL-020). A date or time `value` gives "reached by" bands (time bands). No kriging. `--map-type interpolated-surface`, `isolines`
or `time-bands` plans it.

<!-- for: site-map, network, coverage, terrain -->
**Direction arrows: `op: vector_field` and `symbol: {shape: arrow}` (5.23.0).** `{u, v}` component columns, or `{speed, direction, direction_is:
from | to}` (a direction with no direction_is is read as from, the weather convention: MAP-OPS-039), or `{u_raster, v_raster}` (ERA5 u10 and
v10 through the CDS tools); `spacing_mm: 6` on a `frame_mm: 180` frame (or `spacing` in metres), `calm: 0.5`. The result is a grid of points
with `speed`, `bearing` (where the flow goes), `calm` and `tier`; draw with `symbol: {shape: arrow, rotate_field: bearing, length_field: speed,
length: {min_mm: 1.5, max_mm: 7}, unit: m/s}` (set by default after the op). The key holds a reference arrow and the calm dot; the page
shows three densities by zoom. `vector_field.py openmeteo --bbox W,S,E,N --out winds.geojson` reads the current wind from Open-Meteo
(keyless, non-commercial). No moving particles.

<!-- for: flow, network, site-map -->
**Flows (5.23.0, intent `flow`).** Radial: `flow_lines` from one origin with `bend: 0` (and `top`). Network flow: `op: flow_assign {network:
<line layer id>, to_x, to_y | to_id, value}` routes each pair on the network (lines joined where they cross; `node: false` keeps bridges apart,
`snap_m: 50`) and sums the volumes on each piece (`flow`, `pairs`); unrouted pairs are MAP-OPS-041; the small print says modelled paths, not
measured traffic. Distributive: `op: flow_tree {to_x, to_y, value}` from one origin merges the destinations by bearing into branches as wide as
everything downstream; "Branches show grouping, not the route travelled" (MAP-OPS-042; 043 for rows from another origin or a crossing). All
three draw `role: lines` with graduated widths on `flow`. The flow intent picks one from the data (a line layer beside the pairs: network flow;
one origin: radial, or a tree when the message speaks of distribution), or `--map-type`. Every flow layer also draws its origin (a labelled
square named from an origin-name column or the place the message names: Depot) and its destinations (dots named from a name column), both
keyed (`<id>-origin`, `<id>-destinations`, from `op: flow_ends`; `ends: false` leaves them out). The key title carries the unit: the op's
`unit:`, the layer's `units: {tonnes: t}`, or a unit word in the column's name (MAP-OPS-049 when none says). The tree cannot cross itself (each
branch point stands between its children's bearings, close enough to the origin that every branch moves outward). A flow_assign network
with a name column is named along its streets, muted.

<!-- for: choropleth, coverage, comparison -->
**People where they live: `op: dasymetric` (5.23.0).** `{value, mask: built-up | buildings | <layer id>, weights, mask_raster}` on zones with a
count moves each zone's total onto its inhabited part (WorldCover's built-up class by default, `weights: {50: 1, 40: 0.15}` for more classes,
or a building layer of the spec) and draws `density_km2` there only; totals per zone are kept to 0.1 percent (MAP-OPS-046), a zone with no
mask keeps its whole area (MAP-OPS-045), and the mask is named and credited (MAP-OPS-044). `population_covered --mode dasymetric --param
mask=...` counts the people inside a footprint where they live.

<!-- for: network, site-map, art, explore, story -->
**Firefly: data that glows on a dark ground (5.23.0).** `style: {pack: firefly}` draws the map on the brand's dark ground (a very dark grey, never
black), the context nearly grey and the data colours lifted to read as light, with a glow round every data point, line and area: a radial gradient
round each point, fading passes under each line, inset passes along each area's edge, in each feature's own class colour (one gradient per
colour), never an SVG filter. Any dark map can glow without the pack: `theme: dark` (or `style.look: dark`) with
`style.treatments: {glow: true}`, or `{glow: {points_mm: 2.4, lines_mm: 1.1, passes: 3, core: 0.55}}`; a layer's `glow: false` leaves it plain.
On a light ground (the paper packs, a light theme) the glow is dropped with MAP-STYLE-006. A tile or picture ground under it takes
`basemap: {treatment: night}` (the provider's own dark style where its entry lists one, CARTO `dark_all`; else darkened and desaturated). The
web page draws the glow as MapLibre `circle-blur` and `line-blur` layers or Leaflet stacked paths; the event video draws it under each event;
the draw-on video draws it with its layer. `ref.map-type.firefly`.

<!-- for: art, choropleth, explore, reference -->
**Names that fill their area (5.23.0): `labels: [{layer, field, fit: area, size_by}]`.** One name per area, set as large as the area holds along
its long axis (`max_size`, default 60 pt), turned to that axis and kept upright (a level name wins when it is nearly as large), checked inside the
shape; `size_by: <count column>` sets every name on one scale, by the square root of its value against the largest (so a size is a value), and
draws a key (the word Name at the largest and the smallest value's size with those values; `key: false`, `key_title`, `key_sample`). A name
that meets another is set smaller, down to the sheet's smallest label size; one that still cannot be set inside its area is left out and said
(MAP-CART-051). Word clouds inside areas are not built. `ref.map-type.typographic`.

```yaml
intent: art
layers:
  - {id: countries, role: polygons, source: {type: ref, id: ref.boundary.world.country.ne50, where: "CONTINENT = 'South America'"}}
labels:
  - {layer: countries, field: NAME, fit: area, size_by: POP_EST}
```

<!-- for: schematic, transit, network -->
**A schematic redraws a line network as a diagram: `op: schematize` with `intent: schematic`.** The lines (a field naming each line,
`line_field`) are cut down to the stops, the junctions and the line ends; every edge between them runs at 0, 45 or 90 degrees, each node's
edges keep the turn order they have on the ground, and no crossing is added (checked). `spacing: equal` (the default) makes every edge one
length; `proportional` keeps each as long as its track. The layout that does not settle is still drawn, the best one found, with MAP-SCH-002
(edges off the grid, turn order changed, more than eight branches at a node) or MAP-SCH-003 (a crossing the ground does not have). Name the
stops with `layer:` and they are drawn at their stations (the stops layer gets the stations op, and the true lines and stops are read from
hidden helper layers `<id>-true`); a stop further than `snap_m` (150 m) from every line is left out (MAP-SCH-004). The intent turns the ground,
context, scale bar, north arrow, graticule and locator off; "Not to scale" goes in the small print and a detail inset shows the true lines
(write `elements.detail` to place it yourself); it keeps off the stations. Colour the lines by their line and give them `symbol.parallel:
true`, so lines along one edge run side by side; a line whose data has a colour (`route_color`, `colour`) is drawn in it, one whose name is a
colour word (Red, Blue line) in the brand's colour for it. The stops are drawn as a metro map draws them: the interchanges (layer
`<stops>-interchanges`) as white rings with a dark edge, the other stops as small dark dots; every station is named, horizontal, clear of the
lines, interchanges first (`sch_name`, `sch_rank`). On the web page the true lines are a layer that is off until the reader turns it on.

```yaml
intent: schematic
layers:
  - id: lines
    source: {type: file, path: metro_lines.geojson}
    role: lines
    classification: {method: categorical, field: line}
    symbol: {parallel: true, width: 2.5}
    ops: [{op: schematize, layer: stops, line_field: line, spacing: equal}]
  - {id: stops, source: {type: file, path: metro_stops.geojson}, role: points}
labels: [{layer: stops, field: name}]
```

<!-- for: space-time-cube, explore, comparison -->
**A space-time cube stacks a hexbin by period: `op: space_time_bins` with `intent: space-time-cube`.** Events with a time (`time_field`) are
counted in H3 hexagons at one resolution (or a square grid: the op's `grid` set to `square`, with `size`) for each `unit` (hour, day, week, month, quarter, year; `auto` takes
the finest with at most 60 periods), every period from the first to the last a slice; `value` with `agg` (sum, mean, median, max, min) in
place of the count. Each row is a cell in a period with `stc_value` (the colour), `stc_start`, `stc_label` and its slab (`stc_base_m`,
`stc_top_m`, `stc_at_m`, `slab_m` high, auto about 0.6 times the data's width over the periods). On the web page the layer is drawn as slabs on
the 3D page (`extrude`), one set of classes for every slice, the time slider lighting one slice over a faint neutral copy of the whole cube
(`webmap.time.mode: slice`), the key saying "Height is time" with the first and last period. The page opens on the slice with the most in it,
seen from the side its busiest cell is on and framed on the whole cube (unless `webmap.time.start` or `webmap.view` say otherwise), over the
cells' footprint on the ground with a north arrow, N, E, S and W, and the nearest places; the video is an orbit of the page that steps
through the slices (`map_export.py --flythrough PAGE.html --orbit`). Print is refused (MAP-STC-004, decision D6): `space_time.py by-time
map.yaml` writes the flat sibling for `atlas.py build ... --by time --field stc_start` (one map per period, classes shared).

```yaml
intent: space-time-cube
export: {formats: [html]}
layers:
  - id: alarms
    source: {type: file, path: alarms.csv, x: lon, y: lat, crs: "EPSG:4326"}
    ops: [{op: space_time_bins, time_field: raised_at, unit: hour, resolution: auto}]
    legend: {title: Alarms per cell}
```

<!-- for: site-map, choropleth, coverage, explore -->
**Dense points are counted into cells: `role: hexbin`, `heat` or `grid`.** The layer's points (or a point inside each other feature) are
counted into H3 hexagons (`hexbin: {resolution: 0-15 | auto, value, agg: count|sum|mean|median|max|min, min_count}`) or square cells
(`grid: {size: 1, units: km, value, agg, min_count}`) and the cells are drawn like a choropleth of `count` (or `<value>_<agg>`) on the sequential
ramp in round-number classes, with a hexagon (or square) legend key, the cell size in the legend title ("Sites per hex (about 7.5 km across)",
"Sites per 1 km cell") and the H3 resolution and edge length in a note. `auto` picks the resolution at which cells average about four features
over the extent. `role: heat` is `hexbin` at automatic resolution with a count: hex cells a reader can count, and the methods page says so.
<!-- for: site-map, choropleth, coverage -->
**A smoothed heat map is the `density_surface` op**: a point layer with
`role: choropleth`, `ops: [{op: density_surface, bandwidth: 300, units: m}]` and `value_field: band` (the map type
`ref.map-type.density-surface` has the full block). Use the hexbin when a reader should count; the surface when the pattern matters more than
any cell. The surface's options: `within:` / `outside:` a layer (keep it on land, off the water), `cap:` (one address counts at most N
times), `scale: linear | sqrt | log | quantile` (how the bands are cut), `peak:` (the top of the scale, per km2, so separate maps share it) and `by:`
(one surface per period on shared bands, each row carrying its period: draw it with `split_by` or an atlas by time). `per: 1000 mi2` (or `100 km2`,
5.25.17) puts the bands on round numbers and the key says how many points on that much ground, not Lowest to Highest. `smooth: true` (2.3.0)
draws it as a smooth heat map rather than bands: many fine steps of the ramp with no edges, and a continuous ramp in the legend named at
its ends by the first and last classes (keep `value_field: band` and the classification as they are). MAP-OPS-014 (WARN) says
when one location holds more than 2 percent of the points and no `cap` is given: it would make a bullseye. A cell count is not a raw count over unequal units (cells are equal), so MAP-CART-001
does not apply; MAP-DATA-008 and MAP-CART-011 (too many points to draw) point here. As circles over a shaded map: `role: proportional`,
`value_field: count`, `ops: [{op: hexbin, as: points}]` (one point a cell, standing on one of the features it counts; compose writes it for more
than 5,000 points over a choropleth on a sheet).

```yaml
layers:
  - id: drive_test
    source: {type: file, path: drive_test.csv, x: lon, y: lat, crs: "EPSG:4326"}
    role: hexbin
    hexbin: {resolution: auto, value: rsrp, agg: mean, min_count: 3}
    legend: {title: "Mean RSRP per hex (dBm)"}
```

<!-- for: choropleth, comparison -->
**Two rates at once: a bivariate choropleth.** When the person asks how two measures line up across areas ("site density against income",
"coverage gap against population"), give the choropleth a `bivariate:` block instead of a `value_field`. Each field is cut into 3 classes
(quantile unless the axis names another `method`; `classes: 2` makes a 2 x 2 grid) and every area takes one of nine colours computed from the
brand's diverging ramp: one hue to the right, the other up, darkest where both are high. The key is the grid with an arrow along each axis, the
field's title beside it and the class edges at the ticks. Both fields must be rates, not counts (MAP-CART-001 checks each); fewer than about nine
areas per cell is a WARN (MAP-CART-018); when the dark theme's grid is too close under colour-vision simulation the rows get hatch patterns
(`patterns: auto`, the default).

```yaml
  - id: tracts
    source: {type: file, path: tracts.gpkg}
    role: choropleth
    bivariate:
      x: {field: sites_per_10k, title: "Sites per 10,000 people"}
      y: {field: income_k, title: "Median household income ($k)", method: quantile}
```

<!-- for: choropleth, comparison, coverage, access, network, site-map, reference -->
**Other classed looks.** `classification: {method: log}` gives classes of equal ratio (values above zero only) and `head_tail` follows a heavy
tail (a few very large values: the class count comes from the data, `classes` is the most). A classed lines layer is keyed with line samples; add
`symbol: {graduated: true}` to draw its classes as wider lines in one colour (`widths_mm: [...]` sets them; MAP-CART-019 checks they can be told
apart). On a classed points layer the same word sizes the points class by class, on paper, on a page and in the key (`sizes: [4, 9, 16]` sets them, in points). `classification: {patterns: auto}` hatches the classes of an area layer when colour alone fails the colour-vision check (`true` always).
A proportional layer with `legend: {nested: true}` keys its sizes as nested circles with leader lines. 1.14.0: `legend: {single: true, label: ...}`
keys a classed layer with one entry (its symbol in a mid neutral, `legend.color` for another brand colour) when another block already explains
its classes; `legend: {only: true}` keys a layer without drawing it (a symbol that appears only in an animation over the map; its filter may keep
no feature). `symbol: {min_length_mm: 1.5}` on a lines layer marks each line shorter than that on the sheet with a dot that long, so a 100 km
segment shows on a world map (MAP-CART-039 warns when most of a layer is under 0.8 mm). `extent: {crop: true}` cuts the box to the map frame's
shape (no padding) instead of growing it, so a world box that ends at 58 degrees south does not show Antarctica on a 16:9 slide. `qa: {territories: true}`
on a polygon layer of service territories checks they tile the ground (`qa: {territories: true, name_field: NAME, density_field: customers}`):
overlaps, gaps such as a city no territory covers, and a territory far sparser than the others (MAP-DATA-012). A layer with `time_field: on_air` (dates,
years, months, quarters or named periods) can be made into one map per period with `map-atlas` (`by: time`); a single map of one period takes `time: {at: 2026-06}` on the layer (`cumulative: true` for everything up to it).

<!-- for: terrain, art, site-map, coverage, imagery, field -->
**Rasters, relief and service pictures go on the map as layers too.** All four are read for the map's own window once its extent is known (the
frame plus a margin, in the map's projection, at the export's pixel size, at most 4,096 px a side) and drawn as embedded pictures placed by their
box; the build reads the network only for a DEM, a service picture or a population raster, caches each, and a second build is offline.

- `role: raster` with `source: {type: file, path: grid.tif}` (or `raster: {path: ...}`, or a library raster such as
  `{type: ref, id: ref.statistic.world.population.ghsl}`, fetched for the window; 5.15.0: any elevation entry of the terrain registry too, such as
  `{type: ref, id: ref.terrain.world.bathymetry.gebco}` for land and sea floor in one grid, read for the frame's own window with no step):
  coloured on the brand's ramp, never a hex. The `raster:` block:
  `band`, `ramp: sequential | diverging | hypsometric | categorical`, `vmin`, `vmax` (default: the 2nd and 98th percentile, rounded), `midpoint`
  (diverging; hypsometric: sea level, default 0), `classes: [breaks]` (a classed raster with a box legend; without it the legend is one continuous
  bar; hypsometric with no classes cuts four a side, closed at the data's own extremes), `labels`, `opacity` (5.15.0: auto, the default, is 0.8 when
  relief is drawn under it, 1 otherwise), `resampling`, `nodata`
  (a value drawn transparent, 0 for a population grid), `unit` (added to the legend title). A sequential ramp starts at the land colour so low values
  fade into the ground. The provenance records the file's SHA-256, the band, the window and the resampling.
- `role: hillshade` with `dem: dem.tif` (nothing is fetched) or `source: {type: ref, id: ref.terrain.us.dem.3dep}` (fetched for the window):
  multidirectional relief in two brand neutrals at 35 percent, above the land and under every layer, never in the legend or the extent; its credit
  goes in the source note.
- `role: contour` with a DEM the same way and `contours: {interval: 50 | auto, index_every: 5}`: thin neutral lines, every fifth one heavier and
  labelled with its elevation along the line; the interval goes in the source note.
- **A topographic map (5.23.0, `ref.map-type.topographic`)**: relief, contours, water, roads and names as one recipe (`intent: terrain`,
  `terrain: {on: true, contours: {on: true}}`, `context: {preset: full}`, names on). `style: {pack: topographic}` turns relief and contours on
  (unless `terrain` says off) and says a map left flat with MAP-TER-010 (no DEM could be read). It gives the survey-sheet
  convention: brown contours (the pack's `contour_ink`, heavier `contour_index_ink`), blue water, a green wood tint (`symbol: {fill: "@brand.wood"}`
  on a woods layer; any pack's own ink token is named `@brand.<token>`), black roads, names and buildings, a bar border with coordinate ticks.
  Under antique and classical a cartogram or schematic map leaves the hill glyphs and water lining off (no true ground under it).
- **Terrain as context**: `terrain: {on: true}` draws relief from the authoritative DEM for the place: USGS 3DEP inside the United States (public domain),
  the Copernicus DEM GLO-30 everywhere else (keyless, from the AWS Open Data bucket; up to 16 one-degree tiles whole and up to 400 as COG overviews,
  GLO-90 where a 30 m tile is not public, its one-sentence notice printed for you), or `terrain: {source: dem.tif}`; `terrain.contours: {on: true}` adds contour lines. Terrain is off by default; `context: {preset: full}` on a
  regional, metro or local sheet also brings it when the DEM can be had, and `context: {preset: terrain}` brings relief alone. A fetch that fails never
  stops the map: it is built without relief, with a note (MAP-TER-004).
- **A WMS or ArcGIS picture as a print layer**: `role: raster` with `source: {type: service, mode: image, protocol: wms | arcgis, url, layers}`.
  The picture is requested in Web Mercator in tiles (1,024 px for WMS, 2,048 px for a MapServer), each placed on the box the server drew, warped into
  the map's projection, and cached; the service's own legend (GetLegendGraphic, or the MapServer's swatches with Inter labels) goes in the map legend.
  State the service's licence in `provenance`. A service picture has no extent of its own: another layer, or `extent:`, sets the window.

Relief under a site map, from the DEM the person sent:

```yaml
basemap: {provider: bundled}
terrain: {on: true, source: dem.tif, contours: {on: true, interval: 50}}    # or source: auto (the chain by coverage: 3DEP, Copernicus, Terrarium; mosaicked across a border; cached)
layers:
  - id: sites
    source: {type: file, path: sites.csv, x: lon, y: lat, crs: "EPSG:4326"}
    role: points
    legend: {title: "Candidate sites"}
    provenance: {source: "Client site list", license: "client-confidential", retrieved_at: "2026-11-05"}
labels: [{layer: sites, field: site_id}]
```

The vegetation picture under the power lines (one spec away):

```yaml
layers:
  - id: vegetation
    role: raster
    source: {type: service, mode: image, protocol: arcgis, url: "https://egis.fire.ca.gov/arcgis/rest/services/FRAP/fveg_WHR13/MapServer", layers: [0]}
    raster: {opacity: 0.85}
    legend: {title: "Vegetation (CAL FIRE FRAP, WHR13)"}
    provenance: {source: "CAL FIRE FRAP California Vegetation (fveg22_1)", license: "attribution", attribution: "Vegetation: CAL FIRE FRAP."}
  - id: hv
    source: {type: file, path: ca_hv.geojson}
    role: lines
    filter: {column: VOLT_CLASS, in: ["220-287", "345", "500"]}
    legend: {title: "Power lines, 220 kV and above"}
    provenance: {source: "HIFLD electric power transmission lines", license: "public-domain", retrieved_at: "2026-11-03"}
```

Three ops read rasters and terrain: `raster_zonal {raster: pop.tif | ref.statistic.world.population.ghsl, stat: sum}` (people under each polygon;
GHSL tiles and WorldPop country files are fetched for the window and credited, CC BY 4.0), `line_of_sight {to: <layer> or every pair, heights:
{a_field | a_m, b_field | b_m}, freq_ghz, k}` on a point layer drawn with `role: lines` (clear and obstructed in two brand colours, with a methods
sentence naming k, the heights, the DEM's cell size and the bare-earth caveat), and `viewshed {h_m, radius_m}` on a point layer drawn with
`role: polygons` (the visible ground). Both take `dem: dem.tif`, or use `terrain.source`, or fetch a DEM for the sites' window.
`water {raster: ref.context.world.imagery.landsat-c2-l2, dates: 2022-07-03/2022-07-11, index: ndwi}` on a polygon layer (a lake's
region, a basin) keeps the water inside each polygon: the index read for the window (NDWI, or MNDWI with short-wave infrared, which keeps
built-up ground out), cells above `threshold` (0) as polygons, patches under `min_area` (0.05 km2) left out, with `water_km2`, its cells and
`water_km2_seen` (the share the picture covers: a cloud is not dry ground). `raster:` may be a one-band index GeoTIFF (imagery.py fetch
--product ndwi). Dry ground since a baseline is a `difference` of two water layers.

<!-- for: all -->
`palette: brand_neutral` is the short form of `palette: {name: brand_neutral}`, and an unclassed line or point layer honours
it. `@brand.accent` is the same colour as `@brand.categorical.0` in the acropolisdocs brand: two classes of one layer that resolve to one colour,
or closer than 10 apart, raise MAP-CART-044 (and the two largest categories closer than 20 under colour-vision simulation). A layer's
`legend: {on: false}` leaves it out of the key (as `include: false`). `classification: {measure: true}` says the value is a measure with a unit,
not a count (a field ending `_m`, `_km`, `_c`, `_pct`, or a legend title naming a unit, is read as one); `classification.groups: [{label:
"To the Gulf of California", classes: [...]}, {label: "Nowhere", classes: [...]}]` sets headings over the classes in the key.
`elements.marks.items[].legend: "Largest closed basins"` keys a mark (one row per distinct label). A layer's `certainty: observed | modelled |
reconstructed` says how it was made: a reconstructed line is drawn dashed, and both others put a line in the source note (`certainty_note:`
gives its words); a title that states a modelled layer as fact is MAP-STORY-029. A filter value YAML reads as a boolean (`in: [false]`)
is compared as the word too. `extent: {mode: bbox, bbox: [w, s, e, n]}` frames exactly that box; otherwise a sea the map's words name
(the legend's "Gulf of California") is brought into the frame when it grows it by less than 30% (`extent: {reach_named: false}` keeps the
data's frame). On a region's frame the top 5% of a layer's values (the busiest bus corridors) are shown whole when that grows the frame by at
most 60% (`extent: {reach_top: false}` keeps the region's frame). `crs: {display: route}` draws a long line subject in a two-point equidistant projection on its ends. `names: {near_subject:
true, near_subject_mm, marine: auto}`: with a line or point subject the place names far from it are left out unless the message names them, and
seas, gulfs, islands and peninsulas are named when the subject is at sea (a sea the words name is named at any scale); `names.within: auto`
(5.25.11) names only the places inside a grid's data area when a raster is the map's only data (`frame` names the whole frame). `style.subject_boost:
auto` makes a line or point subject the strongest mark (wider, cased, a raster stepped back, reference names a weight lighter; off keeps the
look's strengths). `elements.scale_bar: {units: nmi}` reads in nautical miles; `true_at: 41.5` (or `centre`) draws the bar true at one latitude
and labels it so, which keeps a Web Mercator sea chart's bar. An element block with keys and no `on` keeps that element's default.
`elements.section.line` is two or more points, or `{layer: route}` (the whole line, its parts joined; `straight: true` for the two ends only):
the profile follows the line leg by leg and the cut on the map lies on it; `exaggeration: 3` and `rect_mm: [x, y, w, h]` set the box
(5.22.0: `rect_mm` is measured from the map frame's top-left corner, not the page's; `from: page` measures it from the page). Without
rect_mm the box goes to a corner where it covers neither the cut nor the place at either end of it. `vertex_names: [Santiago, Los Andes,
Mendoza]` (one per point of the line, or `{text, at: [lon, lat]}` items) names the route's points under the distance ticks, and
`high_point: true` (the default; `high_name` for the summit's name) prints the top height beside the low point. A
`terrain.source` file fetched from the library is credited to its entry (`terrain.entry`, which compose writes). A US town given as
`region: {place: "Gilbert, Arizona"}` is its Census place outline, not a circle.

<!-- for: all -->
Less common keys, one line each. `map_type` names the library map type the brief planned (`gmap.py brief --map-type`). `crs.datum_note`
(at least 12 characters) acknowledges that the layers and the display CRS use different datums. `names.message_places` (default true)
names the places the message names at any scale; `names.min_pop` keeps only places of at least that population on a local map.
`terrain.resolution_m` is the DEM cell size to fetch (default: one output pixel, never finer than 10 m). `basemap.print_width_mm` is the
width an inset's basemap prints at. A layer's `centroids: true` draws each area as a point inside it (symbols sized by value);
`class_shapes` gives each class of a point layer its own shape; `keep_order: true` keeps a layer at its place in the list (points
are otherwise drawn last, and a line or an outline of the legend over a solid area or a wider line that would hide it); `classification.keep_absent: true` keeps every category of `order` in the legend where no feature has it (an
atlas's shared categories); `raster.classes_fixed: true` keeps the classes as given in every window (a camera tour); `raster.sea: false`
(5.25.15) keeps ground under sea level in the lowest land class of a hypsometric ramp (the Fens; a national land model sets it itself); `raster.from_land:
false` starts a sequential ramp at its own first colour, not the land's; `bivariate.swap_colors: true` puts the y hue on the x axis;
`source.group_field` (an h3 source) is the column `h3.by` groups come from; `extrude: {floors_field, floor_m}` raises a block from its
floor count, `extrude: {at_m, slab_m}` draws a slab at a height, and `extrude.lod_height` (`max`, the default, or `mean`) and `extrude.min_zoom`
set a block's height and the lowest zoom that shows blocks. `source: {cds: {job, variable}}` reads a fetched Copernicus CDS job's
variable as a raster. `classification.max_categories` is the most categories before the rest become one class. A web page's
`popup_fields` lists the fields a layer's popup shows, `popup: false` opens none, and `texture: true` says a layer is drawn as a
texture on purpose; `home_addresses_reviewed: true` records that the person confirmed geocoded points are not private homes. The
elements `neatline` (the line round the sheet) and `crs_note` (the projection line) take `on` like the others. `style_origin`
(`file`, `style`, `server`, `layer`, `fetched_on`) records where an imported SLD style came from (written by `sld_import.py`; the
provenance carries it). `webmap.fallbacks: {static_image: false, error_banners: false}` leaves out the page's still
picture for a browser without WebGL and its error banners. `export.bleed_mm`, `export.crop_marks` and `export.outline_text` are the
print-shop options (`map-pdf-publisher`). Written by the tools, never by hand: `extent.display_bbox` and `extent.fit_pan_mm` (a camera
tour, an atlas or a sheet), `basemap.prepared_as` (an atlas's shared tiles).

A `data step` script reads its files from the environment, never from paths typed into it: `GMAP_STEP_IN`, `GMAP_STEP_OUT` and
`GMAP_STEP_SIDECAR` are JSON lists of absolute paths in the order given (`json.loads(os.environ["GMAP_STEP_OUT"])`). `--out FILE[:role]`
names a drawn output (points, lines, polygons, raster, ...) and `--sidecar FILE` one that is not drawn (a stats JSON or CSV); each drawn file
takes its own `--out-source` and `--out-license` (in order), else the step's. A file without geometry is never a layer. The water ops need no
step: `depressions {dem, min_depth_m, min_area_m2}` (the hollows rain fills: depth, area, volume, marked modelled), `trace_downstream
{id_field, to_field: tohuc}` (where each watershed's water ends: ocean, closed basin or out of the window, and the steps to it),
`sample_along {raster, spacing}` (a raster read every so many metres along a line) and `sea_route {order_field, cell_deg, margin_deg}` (the
shortest way at sea between ports in order, marked reconstructed). The cold read is made on the draft you mean to build: a draft whose
picture changed asks for a new one and marks the old read stale (`build` says so), and the answer is compared with the MapSpec's message as
it is now. `brief --title` is a title Claude wrote (the map-text check reads it); `--title-supplied` is the person's own words, kept as
written.

point labels that crowd (three or more left out within 10 mm of each other, two with `leaders: true` or `stack: true`) are set as a
column off the cluster with a leader from each point to its name, and the leaders never cross (`labels: [{layer, field, stack: false}]` keeps
them dropped); two names at one dot are one label, joined with a middle dot ("Provincetown · Cape Cod"; `merge: false` keeps them apart).
With a line or point subject, a capital the message does not name is a reference name: its own case, a weight lighter, the muted reference
ink. The build measures the subject's share of the picture's attention (`report.subject_attention`); under 15% it draws the subject again
stronger (wider, the ground at 60%, context and supporting layers at 75%) and says both numbers; `style.subject_boost: strong` asks for that at
once. The title and subtitle never sit over the data: the map is set below them when that costs it under a fifth of its size, else MAP-CART-045
says so (`extent.fit: overlay` or `fixed` keeps the frame). A metro locator (a town with the counties round it) names its state in a corner and the one or
two largest cities outside the box (`inset_map: {names: false}` leaves them off). 5.16.0: `inset_map: {place: "Seattle, WA"}` frames
the locator on that US place's Census outline (today's limits), outlined and named, for a neighbourhood or an old-town map.
5.25.15: `inset_map: {relief: shaded}` (or `hypsometric`) draws the locator on Natural Earth's 50m relief, for a terrain map whose locator
should show the ground too; it is credited on the source line.
Under the sketch and ink packs an area layer's fill is hatched; `symbol: {hatch: false}` keeps it solid (a wharf's deck over the water) (5.16.0).
Units: `symbol.width` (a line), `symbol.stroke_width` (an area's or a point's edge) and `symbol.size` are in points (1 pt = 0.353 mm), so 1.4 is a
0.5 mm pen line; a string with its unit is read as written (`width: "0.5 mm"`). MAP-SPEC-015 says when a value reads as mm written in points. A point layer's `symbol.size` (5.21.4) is the symbol's
diameter in points too: 4 is about 1.4 mm, the smallest a reader finds and tells apart (MAP-CART-031); 2.4 is 0.85 mm. Line labels too long for a short street are tried with the
street word shortened (Street St., Avenue Ave. ...) before being dropped; `labels: [{layer, field, abbreviate: false}]` keeps names whole.
Areas too small for the sheet and drawn as dots get a key row (`legend: {small_points: false}` on the layer leaves it out).

what a map is: everything within its border. The title and subtitle, the logo, the legend, the locator, the north arrow, the
scale bar, callouts, figures and the confidentiality banner are drawn inside the map frame; outside it there is only the credits' small print
(the sources, the date of production, the projection, a disclaimer or trademark line, "Data as of", and a logo a data licence requires beside
its credit). An element outside the border is MAP-CART-046 (BLOCK); `elements.title.placement: outside` is the one opt-out (said as INFO).

Elements (each `{on: true|false, position: upper-left|upper-right|lower-left|lower-right|auto}`): title, legend, north_arrow, scale_bar, graticule, `north_arrow: {plate: true}` sets the arrow on a light plate, for dark ground; the key of a raster in classes says what blank land is by itself, one of heights or a continuous ramp when asked (`legend: {blank: "Not rated"}` on the layer words it, `blank: false` leaves it out).
inset_map, logo, source_note, date_stamp, confidentiality_banner, methods_page (off by default), terrain (the same switch as `terrain.on`). The brand is written into the spec the first time a map is built, so a later
default change never restyles it.
