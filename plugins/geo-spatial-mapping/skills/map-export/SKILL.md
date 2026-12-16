---
name: map-export
description: >
  Export a finished map as PDF, PNG or SVG at another DPI or on a slide, or its data as KMZ, PMTiles, GeoPackage or QGIS; a rollout GIF
  or MP4, slides, or a pen drawing it. Trigger on: export as PDF, 300 dpi, draw the map.
---

# map-export

A finished map as other files. **Every export is made on the map's job** with `gmap.py make`: built under the job's rules, checked after it
is written (page size, fonts embedded, dimensions, DPI), recorded with its kind, and graded when it is a new picture.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/gmap.py" make export.picture -- --formats pdf,png --dpi 300       # the built map as another file type or DPI
python3 "$GMAP_ROOT/scripts/gmap.py" make export.picture -- --retemplate square-social,16x9-slide  # copies on other templates: new pictures
python3 "$GMAP_ROOT/scripts/gmap.py" make video.pen [-- --duration 40 --timeline draw.yaml]   # the map drawn by a pen: MP4 + page
python3 "$GMAP_ROOT/scripts/gmap.py" make slides                                              # an editable one-slide .pptx
python3 "$GMAP_ROOT/scripts/gmap.py" make export.data --files out/<stem>.kmz [FILE ...]       # data files a pipeline or geo-convert wrote
python3 "$GMAP_ROOT/scripts/gmap.py" grade --of export.picture                                # then gmap.py review: every deliverable, its checks, its grade
```

- **Graded or not.** Another file type or DPI of the graded picture carries the map's grade. A new template, a video or slides is a new
  picture: `gmap.py grade --of <kind>` before hand-over (fresh agents read it; never answer a read yourself). Data is not graded.
- **A map with no job** comes onto the road first: `gmap.py brief` (its place and message), `gmap.py adopt map.yaml`, `gmap.py build`.
- **A file made elsewhere** from the job's MapSpec (a pipeline's video, a designer's PNG): `gmap.py record FILE --kind <kind> [--tool NAME]`.
- "Make it A4", the map itself on another sheet, is `map-restyle`. The other videos (`video.timelapse`, `video.tour`, `video.events`,
  `video.heat`, `video.flythrough`) are `gmap.py make` kinds too: read `export-animation-profile` for each one's arguments.

The pen drawing (5.16.0) plays the built map as a fast hand would draw it, within 45 seconds; best in the `ink` pack. A timeline's
`draw:` block sets each phase's order and seconds; it needs Chromium.

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read map-pdf-publisher        # any module in the table
```

| Module              | Read it |
|---------------------|---|
| `map-pdf-publisher` | for sizes, DPI, PDF/A, bleed, crop marks and outlined text |
| `map-pptx-adapter`  | for slide pieces or an editable one-slide .pptx |
| `qgis-layout`       | only when the person asks for the experimental QGIS layout |
| `provenance-ledger` | when exported data needs its attribution and licence notes |
| `tile-licensing`    | when the map carries a tile basemap: whether the provider allows print and export |
| `export-print-sheets` | for a new size, or a file for a print shop, a slide or a designer |
| `export-animation-profile` | for an animated rollout, a time-slider time-lapse, an event-timeline video or a link profile chart |
| `export-data-package` | for the map's data as KMZ, GeoPackage, QGIS, PMTiles or MBTiles |

## Choosing

- **PDF** for print and for sending: one page of the template's exact size, vector, Inter embedded, text selectable.
- **PNG** for slides, documents and email, at the template's own DPI (300 on print sheets, 288 on the slide, 150 on Arch D); `--dpi 150`
  for a small file. Between 72 and 1200 dpi.
- **Print-shop options** are keys of the job's MapSpec, then `gmap.py build`: `gmap.py set export.pdfa=true` (`export.bleed_mm=3
  export.crop_marks=true`, `export.transparent=true`, `export.inkscape=true`, `export.outline_text=true`).
- **GeoPDF** and **GeoTIFF** (`gmap.py build --formats svg,pdf,png,geopdf,geotiff`) place the map in a GIS or a field viewer. Only the map window is georeferenced. State the accuracy the report gives (MAP-GEO-003); never call it survey grade. Client-confidential layers are refused (MAP-GEO-001): offer the plain PDF or PNG; `export.georeference.allow_confidential` with a reason only on the owner's word. GeoTIFF needs an EPSG code.
- **SVG** for editing or for the web: self-contained, no external references.
- "For a slide" is the `16x9-slide` template, not a resized print map, so the type sizes (10 pt minimum) are right. To edit the title or legend on the slide, or add the map to a deck: `gmap.py make slides` (`map-pptx-adapter`).
- The experimental QGIS layout (`qgis-layout`: an editable `.qgz`) needs QGIS installed.
- An interactive page is the `webmap-create` skill. A **data package** (the layer files, each license checked) comes from the `map-build`
  pipeline through `/geo-spatial-mapping:map-run` with `data_package=true`; record its files with `gmap.py make export.data --files`.

## Rules

- Never claim a file was written without the result listing it. Exit 3 means a check blocked: report which one, fix the cause, make it again.
- The person gets the files by `SendUserFile`; name them in plain words (the PDF, the PNG), not by path. A file over 25 MB goes back to
  their computer by its file id once sent, never by its staged path (3.4.0).
- If `pdftoppm` is missing the PNG falls back to headless Chromium; if neither exists, `/geo-spatial-mapping:map-doctor` names the fix.
- Every deliverable folder gets the terms register (`<stem>.TERMS.md`, `.terms.json`): one row per source with its licence, how it is used and
  each obligation's status. A required credit the output does not show is MAP-LIC-017 (BLOCK); ODbL or CC BY-SA features in a page or data
  export get `LICENSE-SHARE-ALIKE.txt` and MAP-LIC-016 (WARN). Mention a row that is "not met" or "person to confirm". It is a record, not legal advice.
