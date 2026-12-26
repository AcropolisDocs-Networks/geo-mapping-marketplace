---
name: map-restyle
description: >
  Change how an existing map looks (legend, palette, classes, size, basemap, relief, labels, brand), then re-check and rebuild. Trigger on:
  change the colors, remove the legend, make it A4.
---

# map-restyle

Changes how a finished map looks by changing its MapSpec; it never edits an SVG by hand and never picks colors. **A restyled map is a new
picture, so it takes the road again**, as in `map-create`: the change is made on the map's job, then draft, build and grade.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/gmap.py" status                                   # the map's job. None: gmap.py brief (its place and message), then gmap.py adopt map.yaml
python3 "$GMAP_ROOT/scripts/gmap.py" set theme=dark elements.legend.position=upper-left --asked "<the person's own words>"
python3 "$GMAP_ROOT/scripts/gmap.py" set palette.name=brand_sequential classification.method=jenks classification.classes=5 --layer counties
python3 "$GMAP_ROOT/scripts/gmap.py" draft                                    # the new picture and its readings; a changed frame or emphasis needs a new cold read
python3 "$GMAP_ROOT/scripts/gmap.py" build
python3 "$GMAP_ROOT/scripts/gmap.py" grade                                    # before hand-over: fresh agents read the new picture; never answer a read yourself
```

- **Their words go with the change.** A standing default (the theme, the look, the pack, an element's switch or corner, names, context,
  the focus) moves only with `--asked "<their words>"`; without it `gmap.py set` stops and asks, and a build draws the default again and says so.
- **A map with no job** is adopted first: `gmap.py brief --region "<its place>" --message "<its message>"`, then `gmap.py adopt map.yaml`.
- **A MapSpec outside any job** (a pipeline's package, a file someone sent): `python3 "$GMAP_ROOT/scripts/map_restyle.py" --spec map.yaml
  --set KEY=VALUE --asked "<their words>"` makes the same checked change, keeps `<spec>.prev` (`--undo` swaps them back) and takes
  `--build OUT`. Files built that way were read by no fresh agent: say at hand-over that the map was not graded, or adopt it and build on the road.

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read map-text        # any module in the table
```

| Module                   | Read it |
|--------------------------|---|
| `map-text`               | when the title, subtitle or a legend title changes |
| `message-check`          | when the person says the map does not make its point, or a rebuild lists Message check findings |
| `cartography-principles` | when a change alters the map type or its classes |
| `classify-and-color`     | for a new classification method, class count or rounding |
| `color-accessibility`    | for a palette change, bivariate keys and hatch patterns |
| `basemap-render`         | for streets or terrain behind the map: the tiles are prepared once, then the rebuild reads them |
| `tile-licensing`         | before naming any tile provider |
| `raster-data`            | for relief or a raster layer |
| `map-layout`             | when an element moves or the template changes |
| `legend-builder`         | when the legend changes |
| `label-engine`           | when place names or labels change |
| `map-brand`              | when the brand changes |
| `sld-style-import`       | to take a GeoServer SLD's styling (by attribute, widths, sizes, labels) onto a layer |

## Phrase to key

Each row is a MapSpec key: on the job `gmap.py set KEY=VALUE [--asked "..."]`, and a row that starts `LAYER:` is `gmap.py set KEY=VALUE
--layer LAYER`; `gmap.py set --unset KEY` takes a key out (back to its default). Off a job the same keys are `map_restyle.py --set KEY=VALUE`
(`--set layers.LAYER.KEY=VALUE`). A row that says *edit* is written into the job's MapSpec file by hand; `gmap.py check` then lists any problem.

| The person says | Key |
|---|---|
| remove / drop / hide the legend, north arrow, scale bar, inset, logo | `elements.legend.on=false` (`north_arrow`, `scale_bar`, `inset_map`, `logo`) |
| show / add the north arrow or graticule | `elements.north_arrow.on=true` |
| move the legend to the top left | `elements.legend.position=upper-left` |
| put it back where it was / the usual place | `--unset elements.legend.position` |
| let the layout find room for the inset | `elements.inset_map.position=auto` |
| dark map, dark mode / back to light | `theme=dark` / `theme=light` |
| different colors, reverse the colors | `LAYER: palette.name=brand_sequential` (`palette.reverse=true`) |
| the ramp in another brand color (green, the second brand color) | `LAYER: palette.anchor=@brand.categorical.1` |
| colour all 9 categories, not 7 and Other / list them in this order | `LAYER: classification.max_categories=9` (past 8, the brand's status and ramp colours are added) / `LAYER: "classification.order=[A, B, C]"` |
| the old look, exactly as it was before 0.17 / back to the new look | `style.look=classic` / `style.look=auto` |
| make it bolder for a slide or social post / a dark map / a named look | `style.look=bold` / `dark` / `network` (focus, clean, network, terrain, surface) |
| make some features stand out (the rest greyed) / no highlight | `LAYER: "highlight={column: band, in: [n41]}"` / `--unset highlight --layer LAYER` |
| bigger or smaller points than the automatic size | `LAYER: symbol.size=8` (points; the automatic size goes by how many there are) |
| no light band under the lines | `LAYER: symbol.casing=false` |
| don't fade the land around the study area / no shadow under it | `focus.mask=false` / `focus.lift=false` |
| fade around a different area (one layer's outline) | `focus.area=LAYER` |
| one short line of sources / the full source lines | `elements.source_note.style=consolidated` / `detailed` |
| a wider title box, so a long title stays on one line | `elements.title.max_width_pct=70` |
| the tile basemap as fetched / quieter still behind the data | `basemap.treatment=none` / `knockout` |
| fewer / more classes, use Jenks or quantiles | `LAYER: classification.method=jenks classification.classes=5` |
| log scale classes, the values span orders of magnitude / a few huge values dominate | `LAYER: classification.method=log` / `head_tail` |
| show two measures at once, compare X with Y on one map | `LAYER: "bivariate={x: {field: X}, y: {field: Y}}"` (3 x 3; `classes: 2` for 2 x 2); back: `--unset bivariate`, then `value_field=FIELD` |
| hatch the classes, it must work in black and white / for colour-blind readers | `LAYER: classification.patterns=true` (`auto`: only when colours alone fail the check) |
| thicker lines / bigger points for bigger values | `LAYER: symbol.graduated=true` (a classed layer; `symbol.widths_mm`, `symbol.sizes` in points set each class) |
| dots / no dots at the ends of the lines | `LAYER: symbol.nodes=true` / `false` |
| draw the roads over the zones | `gmap.py order zones roads` (bottom to top; `LAYER: keep_order=true` keeps a line under what hides it) |
| centre the map on the Pacific / on a meridian | `crs.center_lon=180` |
| nested circles in the size key | `LAYER: legend.nested=true` |
| larger sheet, slide size, square for social | `template=tabloid-landscape` / `16x9-slide` / `square-social` |
| portrait, A4, A3, a story for social | `template=letter-portrait` (also `tabloid-portrait`, `arch-d-portrait`) / `a4-portrait`, `a4-landscape`, `a3-portrait`, `a3-landscape` / `story` |
| an exact sheet size, 500 by 700 mm | `template=custom:500x700` (mm; 100 to 1,500 a side, at most 3:1) |
| the same map as another file type, at another DPI, transparent, with bleed, PDF/A, Inkscape layers, outlined text | not a restyle: `map-export` |
| plain background, no basemap / back to the bundled outlines | `basemap.provider=none` / `bundled` |
| streets or terrain behind the map | not a restyle key: `basemap-render` prepares the tiles once (`plan`, then `render`) and the next build reads them |
| add roads, towns and water / take the roads off / only water | `context.preset=full` / `context.on=false` / `context.preset=water` (presets: auto, none, roads, urban, water, full, terrain) |
| put hillshade / relief / terrain under this map, add contours, take the relief off | `terrain.on=true` / `terrain.contours.on=true` / `terrain.on=false` (the source chain by coverage: 3DEP, Copernicus, Terrarium, mosaicked across borders; fetched once and cached; a DEM file: `terrain.source=dem.tif`) |
| make the raster see-through, lighter colours on the raster | `LAYER: raster.opacity=0.7` / `raster.vmax=2000` |
| turn off the place names / put the city names back / fewer names | `names.on=false` / `names.on=true` / `names.places=major` (`capitals`, `all`) |
| change the title | `"elements.title.text=..."`, `"elements.title.subtitle=..."` (written by the `map-text` module: subject-led Title Case title, a subtitle with one job; list the build's `map_text.callout` lines) |
| use another brand (the shipped one, or a pack you added with the brand command) | `brand=<slug>` |
| a compass rose / plain arrow / bigger north arrow | `elements.north_arrow.style=compass` (`needle`, `arrow`, `triangle`, `compass`) / `elements.north_arrow.size=14` (mm) |
| a simple line scale bar, ticks on the scale bar | `elements.scale_bar.style=line` / `ticks` (`alternating` is the default) |
| a title on the legend, no box behind the legend | `"elements.legend.title=Map key"` / `elements.legend.frame=false` |
| graticule without labels, solid or dotted graticule | `elements.graticule.labels=false` / `elements.graticule.style=dotted` |
| shade the locator box, mark it in red | `elements.inset_map.highlight.style=fill` (`box`, `fill`, `corners`) / `elements.inset_map.highlight.color=danger` |
| the wordmark logo instead of the mark | `elements.logo.variant=secondary` (when the brand pack has one) |
| point out a site, add a note with an arrow | edit `elements.callouts.items`: `{text, at: [lon, lat]}` or `{text, layer, where: {field: value}}`, optional `direction: ne` |
| ring a place, point an arrow at it, bracket a stretch (2.0.0) | edit `elements.marks.items`: `{type: ring, layer, where: {field: value}, label}`, `{type: arrow, to: [lon, lat] or {layer, where}, label}`, `{type: bracket, from: [lon, lat], to: [lon, lat], label}`; a mark points and a callout explains, so try the mark first |
| show one part closer, keep the frame wide (2.0.0) | edit `elements.detail: {on: true, layer, where: {field: value}}` (or `bbox`, or `subject: true`), with `title`; the detail inset takes a free corner and its window is outlined on the map |
| a top-5 table or bar chart on the map | `elements.data_table.on=true elements.data_table.layer=L elements.data_table.value_field=F elements.data_table.label_field=NAME` (`kind=bar`, `top=5`, `title=...`) |
| label the roads / the routes along the line | edit `labels`: an entry for the lines layer (`{layer, field}`); line labels follow the line |
| bolder names / names in the brand's accent | edit the layer's `labels` entry: `weight: bold`, `color: "@brand.accent"` (paper and page) |
| anything not in this table | `gmap.py settings WORD ...` lists the settings whose name or description holds the words, and what each takes |
| labels that do not fit: use leader lines | edit the point layer's `labels` entry: `leaders: true` |
| say how current the data is | `elements.date_stamp.data_as_of=2026-11-07` (or `true` to take it from the captures) |
| anything else in the MapSpec | `elements.legend.columns=2`; `mapspec-reference` names every key |

## Rules

- A request for an exact color is answered with the nearest palette role or token; custom colors are not allowed. Data layers take palette colors
  (`@brand.categorical.N`, `@brand.status.*`, `@brand.accent`), never `@brand.label` or another page or text color (MAP-CART-015).
- Move an element only when the person asks; never move one on your own to clear data (the builder keeps the corner clear itself).
- Turning off the legend on a map with classed layers is refused by the lint (MAP-CART-005); say why, and offer direct labels instead.
- Turning off the source note needs a stated reason (`"elements.source_note.reason=..."`, MAP-LIC-011); the credits a licence requires stay in the footer anyway (MAP-LIC-010). Ask the person for the reason; never invent one.
- `brand=` takes a brand that is here (`set_brand.py list`); an unknown one is refused with the list. Adding a brand is the brand command's job, not this skill's.
- Relief outside the United States uses the AWS Terrain Tiles, a default: their credit is printed for you, nothing to acknowledge.
  Relief that cannot be fetched never stops the build.
- Off a job each `map_restyle.py` change keeps the previous spec as `<spec>.prev`; comments in the YAML file are not kept.
- At hand-over say what changed in the picture, the deviations line and any new findings, and whether the new picture was graded.

## Another style pack (1.4.0)

"Use the antique style" is `style.pack=antique` (or `default`, `blueprint`, `classical`, `editorial`, `firefly`, `monochrome`, `sketch`, `ink`, `topographic`, or one of the person's own). `ink` (5.16.0): pen and paper, a fineliner
drawing on a sketchbook page over faint pencil guides, pen-hatched fills (cross-hatched on dark colours), water lining and hand lettering; the
one to draw on (`map-export`: a pen drawing). `classical` (1.16.0):
Cinzel inscriptional capitals, EB Garamond, marble ground, Pompeian red and Tyrian purple, a dentil frame, for the ancient world.
`firefly` (5.23.0): the data glows on a very dark grey ground, the context nearly grey (a night map); `topographic` (5.23.0):
the survey-sheet colours (brown contours, blue water, green woods, black culture) in a bar border with coordinate ticks.
That is not a small change: the whole map is built again from its kept data (nothing is fetched again), with a new plan, colours, labels,
legend and layout, under new file names; the build says so (MAP-STYLE-002) and the earlier files stay. A restyle that keeps the pack stays a
restyle. `style_pack.py list` names the packs, `show ID` describes one.
