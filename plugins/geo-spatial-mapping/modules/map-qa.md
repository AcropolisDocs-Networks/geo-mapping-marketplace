---
name: map-qa
description: >
  PIPELINE - started only through /geo-spatial-mapping:map-run, which reads this guide before planning. Map QA: the checks a MapSpec and
  finished files can be put through, each file's word (checks pass, fix, not checked), the grade step's verdict read beside it, the
  visual checklist and a preview image. It does not grade the map.
---

# map-qa (pipeline)

Started by `/geo-spatial-mapping:map-run map-qa`.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/pipelines.py" plan map-qa [--spec MAP.yaml] [--files a.svg,b.pdf,c.png,page.html,clip.mp4]
python3 "$GMAP_ROOT/scripts/pipelines.py" run  map-qa [--spec ...] [--files ...] --confirm TOKEN
```

## Flow

1. **Plan and confirm** as for every pipeline.
2. **Checks.** The MapSpec is linted and built to a preview. Each finished file gets the checks of its type: SVG (structure, fonts,
   leaks), PDF (fonts, images, size; one page unless its record says it is an atlas), PNG (its pixels and dpi against the template's
   sheet at the MapSpec's dpi, or the SVG and dpi its build recorded), page (the page itself: self-contained, hosts, credentials, CSP,
   size, attribution), MP4 (H.264, yuv420p, even dimensions), GIF (loops, hidden accreditation). A type QA has no check for (a deck, a
   WebM) is **not checked**, and so is a PNG when nothing says what sheet and dpi it was drawn for; QA says why, and never counts it as a pass.
3. **Each file's word.** `fix` when a check blocks, or a warning of the cartographic, accessibility, brand, licence, output, data, spec,
   CRS, message, text, standing-rules, readings, page or ground families is open, or a checklist item fails; `checks pass` when every
   check of its type ran clean; `not checked` as above.
4. **The grade, beside it.** When a file's result record holds the grade step's verdict (`gmap.py grade`), the report prints it next to
   QA's own word and never against it: the numbers, whether the floor is met, and a below-floor statement to say word for word. The
   overall line is QA's word, then the grade: `checks pass; graded: floor met`, `fix; graded: below the quality floor`, or
   `checks pass; not graded` for a deliverable no fresh agent graded. QA never calls a deliverable ready to ship: that is the grade
   step's verdict with the hand-over.
5. **Look at the picture.** `preview.png` (and `mute.png`, the sheet without its words) are in the run folder. The items marked
   `needs-eyes` (can a stranger state the message in five seconds; with no words, does the drawing still say it) are answered by the
   person, or by a fresh agent shown only the picture (the road's cold read, `gmap.py cold`), never by the agent that built the map.

## Never

Call a map ready to ship from QA's words; answer a `needs-eyes` item about a map you built; count a file that was not checked as passed;
edit the map during QA.
