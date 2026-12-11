---
name: map-evaluate
description: >
  PIPELINE - started only through /geo-spatial-mapping:map-run, or offered by /geo-spatial-mapping:map-trace. Grade finished maps from their
  pictures against the evaluation rubric, by fresh agents: the quality record for improving the plugin. The floor before hand-over is the
  road's grade step (gmap.py grade), which uses the same rubric.
---

# map-evaluate (pipeline, 2.2.0)

Grades finished outputs (a still, an SVG or PDF sheet, a web map's default view, a video's frames, a story's panels) from the pictures
alone, against the rubric in `evaluation/rubric.yaml`. The record is for finding which parts of the plugin to improve.

**Since 5.20.0 the rubric gates (version 1.0, the quality contract).** A map made on the road is graded before it is handed over, by
the road's own grade step (`gmap.py grade`): fresh agents read the finished picture; a map below the floor (Effectiveness 3.0, Craft 3.0,
a "does not work" verdict, or a cap) is repaired through the levers no ask holds, at most twice, and then ships, with a plain statement
when the floor is still not met. That is the **map loop**, closed and bounded, inside the session. This pipeline is the **plugin loop**:
grades of finished work, pooled by component and intent, become spec candidates the owner approves; the grader never tunes the plugin by
itself. A map the grade step already graded is not graded again here.

## Run it

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-evaluate --files a.png,b.svg,page.html,clip.mp4       # or a folder
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-evaluate --outputs <outputs list>                 # what the map trace offers
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-evaluate --option anchors=<anchors.yaml>             # calibration on the anchor set
python3 "$GMAP_ROOT/scripts/pipelines.py" run  map-evaluate <same inputs> --confirm TOKEN [--param model=<model id>]
```

Options: `passes=N` graded reads per output (1 by default; 3 with `mode=calibration` or `anchors=`); `outcome=` and `secondary=` when
the person says what the map is for (explain, compare, locate, inventory, monitor, explore, sequence, evoke); `trace=` the map trace's
JSON whose page gets the Map quality section (the map trace sets it).

1. **Plan and confirm.** Show the cost line (outputs, frames, and how many image reads fresh agents will make) and wait for a clear yes.
2. **Run.** It makes one packet per output in `.geo-mapping/evaluations/<run>/`: the frames, the measurements, the intent card, which
   criteria apply, and the cold-read prompt. Status `awaiting-reads`; `awaiting_reads.evaluation_run` is the run folder.
3. **The reads, by fresh agents only.** Run `python3 "$GMAP_ROOT/scripts/map_evaluate.py" status --run <run folder>`. Each
   `MAP_EVAL_PENDING:` line names a read, its prompt file and its answer file. For each one, start a **new agent** with the agent tool
   (general purpose) and this instruction, and nothing else: *"Read the file <prompt> and follow its instructions exactly. Do nothing
   else."* Never answer a read yourself, never add context, and never pass on what you know about the map: you may have made it, and a
   grader that saw the making grades its own work. All cold reads first (they can run in parallel); then run `status` again, which writes
   the graded prompts (a `save` of a cold read writes its output's graded prompts at once and prints their `MAP_EVAL_PENDING:` lines),
   and start one new agent per graded read. If an agent could not write its file and replied with the JSON, store it
   unchanged with `map_evaluate.py save --run <run folder> --read <id> <file holding the reply>`. With no agent tool in this session, stop
   and say so: the packets are kept and the evaluation can be finished in a session that has one.
4. **Record.** When `MAP_EVAL_READY: yes`, run `python3 "$GMAP_ROOT/scripts/map_evaluate.py" record --run <run folder>` (add
   `--trace <trace JSON>` when the map trace offered it). It writes a scorecard per output (`<output>.eval.json`), one history line per output,
   the improvement backlog and `report.html`, and prints `MAP_EVAL_REPORT:`.
5. **Report.** Send `report.html` (and the map trace's page again when it was updated). Say, per output, Effectiveness, Craft and the works
   verdict, then the two or three components the backlog names most. Keep the two numbers apart; never blend them into one.

## Since 4.2.0

- **Run without asking.** The map trace runs this evaluation for every map that was handed to the person (one cold read, one graded read),
  unless the person's config says `evaluate: ask` or `evaluate: off`. Tries that were built and set aside are graded only when asked.
- **What the map is for** is read from the MapSpec's `outcome` (and `secondary_outcome`) when it has one; the intent card says
  `outcome_source: mapspec`. Nothing is guessed then.
- **Scores that last.** `map_evaluate.py tracker --run <run>` prints one line per output for a tracker entry (Effectiveness, Craft, the
  works verdict, the rubric's version). `map_evaluate.py export --run <run>` writes a small hand-back file with the history lines and no
  picture; `map_evaluate.py import <file>` adds them to the history on the person's computer, each line once.
- **The owner's score sheet** is kept in step with the anchor set by `map_evaluate.py anchors --sync --set anchors.yaml --owner
  owner-scores.yaml` (scored lines are kept as they are).
- **The road rubric** (`evaluation/road.yaml`, printed by the map trace under `Road`) measures how a map was made: the plugin's share of the
  work, the layers that came through its door, the defaults changed with no ask. It is reported beside these grades and never blended
  with them. Since 0.3 (5.24.0) each value is printed with its target from the file, every deliverable is found through its result
  record and counted once with its kind (an atlas, a video in a subfolder, a pipeline's map), and four measures say whether the work was
  graded before hand-over: `graded`, `floor_met`, `statement_carried` and `kinds`.

## Since 5.24.0

- **One reading of the rubric.** Which criteria are not scored is decided by one function from the conditions written beside the
  rubric's `not_applicable` lines (`not_applicable_when`), following each line as written: a web page's desktop and phone views are one
  picture (MEDIUM-3 is not scored); READ-5 is scored for social, slides, a carousel and a video's first frame; HIER-2 is off for an evoke
  map only when the ground is the subject. Outcome exemptions stay in `data/applicability.yaml`, and the rubric's lines name them.
  Every scorecard and history line carries `evaluator_conformance: 2` (a line without it was made before); the trend and the review
  keep the two apart. The rubric is still 1.0.
- **The brief's outcome reaches the gate.** The grade step hands the evaluator the job's card (outcome, intent, message, deliverable
  kind); a MapSpec that names only an intent is read with the intent's outcome, as the build reads it.
- **What could not be measured is said.** M-02, M-05, M-06, M-07 and M-09 need the plugin's own SVG: for a page, an atlas's PDF, a video
  or panels with none, the graded prompt names them and the criteria judged without them, and the run's findings say so (MAP-EVAL-012).
  A page or a PDF handed over with its SVG is measured from it.
- **Reads that score nothing are not a verdict.** When every score of the reads is void, the gate says `void` with the reads' findings
  and asks new agents again; nothing is recorded.
- **Once per run.** Reading a gate run's verdict again writes nothing new; gate runs are in the trend (first passes only) with their job,
  deliverable kind and medium, and `map_evaluate.py tracker` names them.
- **The lock.** `tools/rubric.lock` holds the meaning of rubric.yaml and road.yaml with their versions; the release's check fails when a
  file changed and its version did not.

## What the grades are and are not

- **Effectiveness** (story, information added, hierarchy, readability, honesty, orientation) and **Craft** (layout, style, medium fit)
  are separate headline numbers, with a **works** verdict (yes, partly, no) beside them: a plain map that does its job is never hidden
  behind a low blended score.
- Which criteria count, and how much, follows the map's outcome and family: an inventory map is not graded on story, a world map not on
  its north arrow. The code settles this before any agent sees the picture.
- Every score has evidence (a box on the frame and what is seen there) or it is void. Improvement candidates are about the plugin's
  parts (`label_placer`, `legend_builder`, `extent_fitting` ...), never instructions for the map in hand.
- **Two channels.** Beside the candidate (about the tool), a grader may give a repair note for a criterion it scores 3 or less: one
  sentence on what to change in this map. Only the grade step reads repair notes, to repair a map below the floor.
- The rubric is version 1.0, frozen while it gates. Scores under 0.1 do not compare with 1.0; a change to an area, a criterion, a weight,
  a cap or the contract is 2.0.
- **The contract.** A first graded read more than 0.5 clear of the floor on both numbers stands alone; otherwise the median of three
  reads decides, per criterion. Recorded per map: first-run and shipped numbers, the reads made, each repair (criterion, lever, gain) and
  why the loop stopped. The target (4.0 on both) is judged on first runs only, or repair would hide the plugin's weakness.

## Other commands

```bash
python3 "$GMAP_ROOT/scripts/map_evaluate.py" trend                                   # Effectiveness and Craft over time (trend.html)
python3 "$GMAP_ROOT/scripts/map_evaluate.py" anchors --set anchors.yaml --owner owner-scores.yaml   # agreement with the owner's scores
python3 "$GMAP_ROOT/scripts/map_evaluate.py" review --days 10                         # the 10-day rubric review
```

## Never

Let the agent that built a map grade it; change a map from a grade outside the grade step's repair loop (only its levers, never a key an
ask holds); polish a map that clears the floor; copy scorecards or reports beside a deliverable or into a shared place unless the person asks (they can hold client maps).
