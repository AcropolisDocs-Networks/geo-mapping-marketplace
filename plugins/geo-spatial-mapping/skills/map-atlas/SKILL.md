---
name: map-atlas
description: >
  Make a series of branded maps from one design, one per market, region, vendor or month, with shared classes. Trigger on: one map
  per market, map series, small multiples.
---

# map-atlas

Turns one finished MapSpec into many maps that differ only in what they show. **The series is drafted, built and graded on the map's
job**, every page under the job's rules; the atlas builder is never run beside the job.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --layer market --field NAME [--mode focus]    # the count and the values; writes nothing
python3 "$GMAP_ROOT/scripts/gmap.py" draft --as atlas --atlas-layer market --field NAME           # the first pages as pictures, the readings, the cold-read request
python3 "$GMAP_ROOT/scripts/gmap.py" build --as atlas [-- --mode focus --values "A,B"]            # layer and field are kept from the draft; atlas.py's other options follow --
python3 "$GMAP_ROOT/scripts/gmap.py" grade                                                        # before hand-over: fresh agents read the atlas; never answer a read yourself
python3 "$GMAP_ROOT/scripts/gmap.py" review
```

## Flow

**The same road as every map (5.0.0).** Gather the request as `map-create` does: `gmap.py brief` (`--kind atlas`; `--kind sheet` and intent
`comparison` for a sheet), `sources` and `choose`, `data`, `compose` (the defaults stay unwritten). Then the series, as above.

1. Find or make the MapSpec first (`map-create`). An atlas repeats a design that already works. A MapSpec that has no job is adopted
   first: `gmap.py brief --kind atlas` (its place and message), then `gmap.py adopt MAP.yaml`.
2. Ask only what the series needs: which layer, which column makes the pages (`field`), and whether each page should **filter** to the value (one vendor's sites) or **focus** on it (all markets drawn, the extent fitted to one). Default to filter for points and sites, focus for areas. A focus page outlines its own area, says in the key what is faded, frames the whole area where it crosses the region's line, and turns the sheet where that draws it a good deal larger (a template the person asked for stays).
3. Preview the count and the values with `atlas.py plan` (no files are written). Show the person how many maps there will be.
4. Draft, look at the first pages, build, grade. A sheet (several panels on one page) is `gmap.py adopt sheet.yaml`, then `draft`, `build`,
   `grade`, every panel's defaults enforced.
5. A long series whose cost should be confirmed first is the `map-atlas-run` pipeline through `/geo-spatial-mapping:map-run map-atlas-run`;
   `map-run` says how its atlas is then recorded on a job and graded.

**A contact sheet** (`--option contact_sheet=true` on the atlas pipeline): every map of the series side by side on one sheet, each cropped to its
data and captioned with its value, with one shared legend, the title and the source lines, as a PDF and a PNG beside the atlas. It needs shared
classes and at most 24 maps; say so when the run skipped it (MAP-ATL-010).

## Your own settings in a Cowork session (3.7.0)

Before the first build in a folder, call the plugin server's `user_settings` with `work_folder=<the project folder>` and `op=bring` (once per
folder): it brings the person's default brand and its pack, their terms acknowledgment, licence answers and their own data sources into the
project, where the build reads them. Without it the plan warns MAP-BRAND-017 and uses the shipped brand. Outside Cowork nothing is needed.

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read map-atlas-run        # any module in the table
```

| Module               | Read it |
|----------------------|---|
| `map-atlas-run`      | for a long series, started through `/geo-spatial-mapping:map-run map-atlas-run` |
| `export-animation-profile` | for a time-lapse of an atlas built by time |
| `classify-and-color` | for classes shared by every page |
| `map-text`           | for the series title and each page's subtitle |

## One map per area: `by: admin1 | admin2 | regions | h3`

"One map per state", "per département", "per district of Bavaria" or "per hexagon": the pages are the areas of a region, each clipped and
framed to its own area, on classes the whole series shares. `--region` names the region divided (default the MapSpec's `region:`):

```bash
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --layer sites --by admin1 --region "DACH"
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --layer sites --by admin2 --region DE-BY      # geoBoundaries outside the US, counties inside
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --layer sites --by h3 --resolution 4 --region "Cascadia"
python3 "$GMAP_ROOT/scripts/gmap.py" build --as atlas --by admin1 --atlas-layer sites -- --region "DACH"     # draft --as atlas the same way first
```

## One map per period: `by: time`

When the person asks for the map "month by month", "per quarter", "how the rollout grew" or "an animation", the pages are periods, not values.
The layer needs a `time_field` (dates, years, `2026-03` months, `2026-Q1` quarters, or named periods such as "Wave 2"); `--field` names it if the
spec does not. Ask one thing: should each page show **only that period** (the default: this month's outages) or **everything up to it**
(`--cumulative`: a rollout, where the period's own sites are drawn larger in the second palette colour, earlier ones in the layer's colour
and the sites still planned as small grey dots). `--unit quarter` (or `year`, `month`, `day`) groups dates. Every page keeps the
whole data's frame, the classes come from the whole range, and the period is the large label under the title.

```bash
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --layer sites --by time --cumulative
python3 "$GMAP_ROOT/scripts/gmap.py" build --as atlas --by time --atlas-layer sites -- --cumulative
```

For an animation, build the atlas by time, then `gmap.py make video.timelapse -- <the atlas folder> [--sizes square,slide --formats
gif,mp4]` (one render per period and size) and `gmap.py grade --of video.timelapse`; module `export-animation-profile` has its options.

**A picture that changes per period (5.9.0).** When the layer is a library satellite picture (`role: raster`, Landsat or Sentinel-2), each
page is the same frame with that period's picture: give the periods' dates with `--years 1984-2025 --season 06-01/08-31` (`--skip 2012`)
or `--dates-from series.json`. Read the pictures first with `imagery.py series --spec MAP.yaml` (several at once, resumable, at the very
window the pages read; add `--template 16x9-slide,square-social` for the animation's sizes), then the atlas reads them all from the cache.
`--table areas.csv --table-key year` fills each page's text from that period's row: `{area_km2:,.0f}`, `{period}`, and with `--dates-from`
`{scene_month}` of its main scene; write the placeholders in the MapSpec (a filter can take `in: ['{period}']`). These are `atlas.py`
options: on the road they follow `--`; the pipeline takes the same as `--option years=...`.

**A band a period (5.25.11).** Your own multi-band GeoTIFF (35 Decembers, a band a year) as a `role: raster` file layer pages a band a period:
the bands' own descriptions name the periods, or `--years 1991-2025` (one year a band, in order). Every page shares one stretch.

```bash
python3 "$GMAP_ROOT/scripts/imagery.py" series --spec MAP.yaml --years 1984-2025 --season 06-01/08-31 --skip 2012 --out series.json
python3 "$GMAP_ROOT/scripts/atlas.py" plan MAP.yaml --by time --dates-from series.json --table areas.csv --table-key year
python3 "$GMAP_ROOT/scripts/gmap.py" build --as atlas --by time -- --dates-from series.json --table areas.csv --table-key year
```

## Rules

- **Same classes everywhere.** The class edges come from all the data, so a color means the same thing on every page. Turn it off (`-- --no-shared-classes`) only if the person wants each map to stand alone, and then say the index page will tell readers the colors are not comparable.
- A class with nothing in it on one page stays in the legend on purpose.
- More than 60 maps is refused (MAP-ATL-002); ask which values the person wants (`-- --values "A,B"`), or raise `--max-maps` with their yes.
- Every map is linted on its own. One that cannot be built stops the series (MAP-ATL-005); name the value.
- The result is one PDF (index page, then every map, with bookmarks), `index.csv`, and a folder per map. Lead with the PDF, the count
  and the deviations line, then the grade, or that the atlas was not graded (`gmap.py grade --none`).
