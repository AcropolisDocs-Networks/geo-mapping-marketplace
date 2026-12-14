---
name: map-run
description: "Run a map pipeline once its cost is confirmed: map, web map or atlas build, QA, coverage, market, program, network analysis, data, service or library refresh, flythrough and more. Trigger on: run the map pipeline, map QA."
---
Start the pipeline the person named. The pipelines are `map-build`, `webmap-build`, `map-qa`, `data-refresh`, `format-batch`, `service-harvest`, `service-refresh`, `coverage-map`, `market-map`, `program-map`, `network-analysis`, `map-atlas-run`, `reference-refresh`, `climate-fetch` (a Copernicus CDS job), `fcc-fetch` (an FCC BDC file over 100 MB), `flythrough` (a video flown over a 3D web page: a draft first, the final after you confirm), `map-evaluate` (grades finished maps from their pictures for improving the plugin; it never changes a map, and the floor before hand-over is the road's grade step) and `move-data` (2.6.0: files fetched on the person's computer and staged here, unzipped into the work folder's data/ in one step with sizes and hashes recorded); with no name, list them and ask which.

3.7.0: every input a pipeline declares is reachable from the command line: `--page`, `--dataset`, `--request`, `--file-id`, or
`--input KEY=VALUE`. The confirm token covers the inputs and options only (a flythrough's estimate no longer changes it); when an estimate
moves by more than half, `run` says so and asks again with the same token. A flythrough takes `camera=street|neighbourhood|city` (900,
1,500 or 4,000 m kept in view) or `lookahead_m`, `smooth_m`, `rail_m`; its draft frames the same ground as the final; a resume after a
credit or title change composites the frames again without drawing them again; credits shorten to their organizations (then two lines)
before a draft would stop.

Each pipeline's guide is a module, not a skill: read it with the line below before planning (never with the Skill tool, which has no
pipeline skills to load).

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/modules.py" read <pipeline>       # the pipeline's guide: inputs, every option, stages, rules (any pipeline, flythrough too)
python3 "$GMAP_ROOT/scripts/pipelines.py" list                # the pipelines, when the person named none
```

1. Read that pipeline's module and `plan` it with the person's inputs, as the module shows. The plan reads and hashes the inputs and changes nothing.
2. Show the cost line, the plan's ready-by time (said as a clock time in the person's own time zone) and what will be written, and wait for a clear yes. The yes is the confirmation token from that plan; a token from an earlier plan does not carry over, because changing an input changes the token.
3. `run` with the token. Report the outcome from `run.json`: status, the folder, the BLOCK/WARN counts, and the reproducibility digest. For `map-qa`, give each file's word and the overall line as the report prints them; the needs-eyes items are the person's or a fresh agent's (the road's cold read), never yours when you built the map, and QA does not replace `gmap.py grade`. For `map-evaluate` the run stops at `awaiting-reads`: follow its module's steps 3 to 5 (fresh agents make the reads, then `record`). For `webmap-build`, say which engine the page uses and why (`page-report.json`), and its size. A run that stops says why in its exit code: 3 for a check that blocks, 4 for a refusal (a licence, a credential, or a customization the person has not acknowledged: name `/geo-spatial-mapping:map-services`).

Never run without the person's yes, never pass a token you made up, and never set `include_confidential`, `allow_restricted_data`, `overwrite` or `apply` unless the person asked for it.

## A pipeline's maps are not graded until they are on a job

`map-build`, `coverage-map`, `market-map`, `program-map` and `network-analysis` deliver print maps, `webmap-build` a page, `map-atlas-run`
an atlas and `flythrough` a video. The pipeline checks each one and writes its result record beside it, in report mode: no fresh agent has
read it, and nothing was drafted, read cold or graded. Before hand-over, record each delivered file on a map job and grade it there:

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/gmap.py" status                                      # a job is open? If not: gmap.py brief --region "<place>" --message "<the map's message>"
python3 "$GMAP_ROOT/scripts/gmap.py" record <folder>/<stem>.png --kind map       # a page (.html): --kind web; an atlas (.pdf): atlas; a flythrough (.mp4): video.flythrough
python3 "$GMAP_ROOT/scripts/gmap.py" grade --of <folder>/<stem>.png              # the reads are made by fresh agents; never answer one yourself
python3 "$GMAP_ROOT/scripts/gmap.py" review                                      # every deliverable of the job, its checks and its grade
```

A map below the floor is repaired in the package's MapSpec and the pipeline is planned and run again. When a delivered map is handed
over without this, say so in these words: it was checked by the pipeline and not graded. A map made from a request, not from a
package, takes the road from the start (`map-create`, `webmap-create`, `map-atlas`), where it is also drafted and read cold.
