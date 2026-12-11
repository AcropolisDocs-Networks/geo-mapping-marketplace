---
name: map-build
description: >
  PIPELINE - started only through /geo-spatial-mapping:map-run, which reads this guide before planning. Map build: from a MapSpec to a
  finished, linted package (PDF, PNG, SVG, the MapSpec, provenance, lint report, methods note, optional data package).
---

# map-build (pipeline)

Started by `/geo-spatial-mapping:map-run map-build`. Never begin it because a map was mentioned; `map-create` is the conversational route.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-build --spec MAP.yaml --option out=./maps [--option formats=pdf,png,svg] [--option data_package=true]
python3 "$GMAP_ROOT/scripts/pipelines.py" run  map-build --spec MAP.yaml --option out=./maps --confirm TOKEN
```

## Flow

1. **Plan.** Show the cost line the plan returns (renders, files, minutes). The build never touches the network; service layers are drawn from existing captures.
2. **Confirm.** Run only with the token from that plan. If the MapSpec or a layer file changed since, the token no longer fits: plan again.
3. **Stages.** probe the tier, lint the MapSpec, prepare and render with every lint, write the package, then the data package if asked.
4. **Report.** Give the folder, the lint counts (BLOCK/WARN/INFO) and anything the run flagged. A BLOCK stops the run before packaging; name the rule and the fix.
   List the run's `map_text.callout` lines as written (MAP-TEXT findings: the text found and one suggested fix, never blocking; the `map-text`
   module has the rules). Do not rewrite the MapSpec's title or subtitle unless the person asks.

## Package layout

`<out>/<map id>/` holds the map files, `mapspec.yaml`, `provenance.json`, `lint_report.md`, `methods.md`, `manifest.json` (every file with its SHA-256), and `data/` only when asked.

## Data package gates

Layer data is written only when `data_package=true`. A layer whose license does not allow redistribution stops it (MAP-LIC-003); a confidential layer (internal, restricted-license or client-confidential) goes in only after the person says so (`include_confidential=true`, MAP-LIC-007). Never set either on your own.

## Never

Run without a matching token; overwrite an existing package without `overwrite=true`; put raw coordinates of a confidential layer in a package unasked.

## Before hand-over: the grade

This pipeline checks its map and writes a result record beside it, in report mode: nothing is drafted, read cold or graded. Before
hand-over, put the delivered file on a map job and grade it there (`map-run` has the lines):

```bash
python3 "$GMAP_ROOT/scripts/gmap.py" record <package>/<stem>.png --kind map      # needs an open job: gmap.py status, else gmap.py brief
python3 "$GMAP_ROOT/scripts/gmap.py" grade --of <package>/<stem>.png       # the reads are made by fresh agents, never by you
```

Handed over without it, say so: the pipeline checked it and no fresh agent graded it.
