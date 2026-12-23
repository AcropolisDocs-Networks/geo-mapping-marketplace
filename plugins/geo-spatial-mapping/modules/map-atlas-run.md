---
name: map-atlas-run
description: >
  PIPELINE - started only through /geo-spatial-mapping:map-run, which reads this guide before planning. Map atlas: one map per value of a
  field from one MapSpec, with shared class edges, an index page and one combined PDF.
---

# map-atlas-run (pipeline)

Started by `/geo-spatial-mapping:map-run map-atlas-run`. Never begin it because a series of maps was mentioned; `map-atlas` is the conversational route.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-atlas-run --spec MAP.yaml --option layer=ID --option field=COL --option out=./atlas [--option mode=filter|focus] [--option values=a,b,c or "x, y; z"] [--option formats=pdf,png,svg]
python3 "$GMAP_ROOT/scripts/pipelines.py" run  map-atlas-run --spec MAP.yaml --option layer=ID --option field=COL --option out=./atlas [...] --confirm TOKEN
```

## Flow

1. **Plan.** The plan reads the data, lists the values, and shows the cost: N renders and about N times the formats in files. A MapSpec with a join table or data file that changes later changes the token.
2. **Confirm.** Run only with the token from that plan.
3. **Stages.** probe, atlas-plan (values, shared class edges, one MapSpec per map in the run folder), build (every map built and linted; findings carry the value in brackets; MAP-CART-014 checks the classes match), assemble (index pages and the combined PDF with bookmarks), package.
4. **Report.** Give the folder, the page count, the BLOCK/WARN counts, and anything the index page says about comparability.

**By area** (3.1.0): `--option by=admin1|admin2|regions|h3 [--option region=...] [--option resolution=4]` makes one page per area of the
region (each page clipped and framed to its area, the classes shared) instead of one per value of a field.
**The value in the words** (5.25.16): `{value}` in the MapSpec's title or subtitle stands for the page's value ("leaving at {value}"), with
`--option title_value=none`. An atlas by a field of clock times or dates plays as a time-lapse too (`make video.timelapse`).

## Package layout

`<out>/<map id>-atlas/` holds `<map id>-atlas.pdf`, `index.csv` (page, value, title, features, folder), `atlas.json` (layer, field, mode, values, class edges), `mapspec.yaml` (the original), `lint_report.md`, `methods.md`, `maps/<value>/` (each map's files and `provenance.json`), and `manifest.json` (every file with its SHA-256).

## Never

Run without a matching token; change the person's MapSpec (the per-map copies live in the run folder); make more than `max_maps` maps without the person raising it; present maps with different classes as comparable.

## Before hand-over: the grade

This pipeline checks every map of its atlas and writes a result record beside it, in report mode: nothing is drafted, read cold or graded. Before
hand-over, put the delivered file on a map job and grade it there (`map-run` has the lines):

```bash
python3 "$GMAP_ROOT/scripts/gmap.py" record <package>/<atlas>.pdf --kind atlas      # needs an open job: gmap.py status, else gmap.py brief
python3 "$GMAP_ROOT/scripts/gmap.py" grade --of <package>/<atlas>.pdf       # the reads are made by fresh agents, never by you
```

Handed over without it, say so: the pipeline checked it and no fresh agent graded it.
