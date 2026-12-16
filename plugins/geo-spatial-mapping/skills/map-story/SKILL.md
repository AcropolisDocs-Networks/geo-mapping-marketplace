---
name: map-story
description: >
  Tell a story with a map in a few beats, written once: web story page, video timeline and captions, panel sheet, carousel, slides.
  Trigger on: tell the story of, story map, walk me through, carousel.
---

# map-story

One story, many formats (2.0.0). A map makes one claim; a story makes it in steps. The claim and its beats are written once, in a `story:`
block of the MapSpec, and every format is made from them. A single map does not need this skill: use `map-create`. **Every story output is
made on the map's job** (`gmap.py make`), so it is built under the job's rules, recorded with its kind and graded before hand-over.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/gmap.py" check                                           # every problem of the job's MapSpec and its story: block
python3 "$GMAP_ROOT/scripts/story.py" plan map.yaml                                  # the beats as resolved, and what each output builds; writes nothing
python3 "$GMAP_ROOT/scripts/gmap.py" make story.panels                              # the panel sheet from the job's story: block; also story.page, story.carousel
python3 "$GMAP_ROOT/scripts/gmap.py" make video.story                              # the story video: the job's page flown on the beats' views and captions
python3 "$GMAP_ROOT/scripts/gmap.py" grade --of story.panels                         # fresh agents read it; one grade for each output handed over
python3 "$GMAP_ROOT/scripts/gmap.py" review                                          # every deliverable of the job, its checks and its grade
```

## Your own settings in a Cowork session (3.7.0)

Before the first build in a folder, call the plugin server's `user_settings` with `work_folder=<the project folder>` and `op=bring` (once per
folder): it brings the person's default brand and its pack, their terms acknowledgment, licence answers and their own data sources into the
project, where the build reads them. Without it the plan warns MAP-BRAND-017 and uses the shipped brand. Outside Cowork nothing is needed.

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read story-beats        # any module in the table
```

| Module                   | Read it |
|--------------------------|---|
| `story-beats`            | **before writing the `story:` block**: every field, how a beat's frame and emphasis are worked out, each output, the findings |
| `message-check`          | before the story: the map itself must make its point with no words (the mute picture) |
| `map-text`               | for the map's title (subject-led, the same on every beat) |
| `mapspec-reference`      | for the MapSpec the story sits in |
| `webmap-3d-story`        | for a 3D page, a pitch or bearing per beat, or chapters written by hand |
| `export-animation-profile` | for the video: the flythrough's draft and final, sizes, narration and captions |

## Order of work

**The same road as every map (5.0.0).** Gather the request as `map-create` does: `gmap.py brief` (intent `story`), `sources` and `choose`,
`data`, `compose` (the defaults stay unwritten). Finish the single map (`gmap.py draft`, `build`, `grade`), then tell it in beats as below.

1. **The map first.** A story is built on a finished map. If there is none, make it with `map-create` (and `webmap-create` for a page) and
   pass its message check: a beat cannot rescue a map that needs explaining.
2. **The claim.** One sentence the whole story shows. If the request does not give it, ask once: "What should someone believe after the
   last beat?" It is `story.claim`; the map's `message` is used when you leave it out.
3. **The beats: three to five**, each **a change in what stands out**, not a paragraph. Propose them to the person in one short list before
   building, in this shape:
   - **establish**: the whole picture (`show: {view: fit}`), often with no line at all;
   - **evidence**: what the claim rests on (`show: {highlight: ...}`: the frame follows the highlighted features);
   - **turn**: the exception, the cost or the surprise (another highlight, or other layers);
   - **so-what**: what follows (`show: {focus: <layer>}` or the whole picture again).
   A beat's line (`say`) is a caption: 84 characters or fewer, one fact, and it may state a finding. Its key number goes in `figure`. The
   map's title does not change from beat to beat and stays subject-led. A beat can point (`show.marks`: a ring, an arrow, a bracket), and
   a number that runs through the video is a `story.counters` entry read from the data, never typed.
4. **Write the block** in the job's MapSpec (read `story-beats` first), `gmap.py check`, then `story.py plan`. Read back each beat's `highlighted` count and
   `bbox`: a beat that highlights nothing (MAP-STORY-024) or repeats the beat before it (MAP-STORY-025) is fixed here, before anything is built.
5. **Say the cost, then build.** The plan's `map_builds` is the number of maps the outputs draw (a page counts its chapters' print
   pictures). Say it in one line ("4 beats, 3 outputs, 13 map builds"); over 20, ask before building. Then one `gmap.py make <kind> --
   map.yaml` for each output asked for (the kinds are in the table below).
6. **Look, then grade.** Open the sheet's PNG (the whole story on one page) and two of the carousel pictures. Each beat should read
   without its caption; if it does not, change its `show`, not its words, and make it again. Then `gmap.py grade --of <kind>` for each
   output: every read is a fresh agent's, never yours. With no way to start one: `gmap.py grade --of <kind> --none`, and say at hand-over
   that the output was not graded.
7. **The video** is a second step, after the page (`make story.page` or `build --as web`). `gmap.py make video.story` writes
   `out/story/video/<id>_timeline.yaml` (the camera and the caption times come from the beats; do not type them) with `<id>.srt` and
   `<id>.vtt`, and flies the job's page on it: a draft first (`-- --quality draft`), final after the person has looked; `-- --audio FILE`
   lays their own narration under it. (`-- --timeline T.yaml` draws a flat events video over the print map instead.) A page that has no job is flown by the `flythrough` pipeline of
   `/geo-spatial-mapping:map-run`, after its cost is confirmed (there the two files are `--option keyframes=FILE --option timeline=FILE`).
   5.13.0: a zoom tour over the print map (a city's street network, which a web page cannot show below zoom 14) takes a views file
   instead: `gmap.py make video.tour -- views.yaml` (module `export-animation-profile`): stops, holds, captions by view and a chart lit
   by view, with the furniture drawn once.

## What each kind makes

| `gmap.py make` kind | Files | From each beat |
|---|---|---|
| `story.page` | `web/<name>.html` | a chapter: its heading, its line, its view, its layers, and its highlight drawn by the page |
| `video.story` | `video/<id>_timeline.yaml`, `.srt`, `.vtt` | a camera keyframe at its view, held for its line's reading time |
| `story.panels` | `sheet/<name>.svg`, `.pdf`, `.png` | a numbered panel with its caption; six to a sheet |
| `story.carousel` | `carousel/<name>-NN_portrait-social.png` | one picture, 1080 x 1350: the line as the subtitle, "N of M" in the tagline |

`story.json` lists the claim, the beats and each beat's files, for whoever places them in an article. One slide a beat
(`slides/<id>_story.pptx`: the map as a picture, the title, the line and the key as editable shapes) has no `make` kind: build it with
`story.py build map.yaml --out out --outputs slides`, then `gmap.py record out/slides/<id>_story.pptx --kind slides --tool story` puts it
on the job and `gmap.py grade --of slides` grades it. One slide of the map itself is `gmap.py make slides`.

## Rules

- **Every beat is a map like any other**: linted, credited and recorded by the same builders. A BLOCK on one beat is fixed in the MapSpec.
- **Element corners do not move** between beats; the frame, the emphasis and the layers do.
- **No number typed twice.** A figure in a beat's line comes from the data you read for the map; say where in the reply. Check it against
  the plan's `highlighted` counts: a line and a layer that count different things is the commonest fault in a story.
- **Confidential layers** follow the map's own rules on every output; a page with one is never published unless the person asked.

## Tell the person

Lead with the sheet's PNG and the claim in one sentence. Then the files by output, one line each, with each output's grade (or that it
was not graded). Then at most three findings that change what they would do, and the message check and map text lines as `map-create`
gives them. Offer one next step: the video draft, or a beat to change.
