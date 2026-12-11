---
name: export
description: Export a map made with geo-spatial-mapping as PDF, PNG or SVG at the size and resolution asked for
disable-model-invocation: true
---
Use the `map-export` skill. Each export is made on the map's job (`gmap.py make`), checked after it is written and recorded; one that is a new picture is graded (`gmap.py grade --of`) before it is sent. Send the files and say which checks passed. If something blocks, name the check and the fix.
