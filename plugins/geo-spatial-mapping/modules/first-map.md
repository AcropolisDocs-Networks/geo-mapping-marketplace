---
name: first-map
description: >
  KNOWLEDGE MODULE - read by map-create, webmap-create and make. The time a map is promised and kept (the brief's ready-by time, status,
  the review's time line), the first picture shown at the draft, a first map with no file or key, the shipped samples, and the brief's
  first-map lines and the review's one offer (5.25.0).
---

# first-map

The road says these things in its output; this module says what to do with them.

- **Say when it will be ready.** The brief prints a padded estimate and a ready-by time. Say it at once, as a clock time in the person's own
  time zone: "About 10 minutes: ready around 1:12 PM." Restate it at each update with `gmap.py status`; when status says the time has
  passed, give the new time first, then `gmap.py status --ready-by <time>`. Hand over with the review's line, word for word ("Done in 9
  minutes (expected 10)").
- **The first picture goes to the person.** When the draft says "First picture", show that PNG at once, marked as a draft, with the time still
  to come. The cold read and the grade then run while they look.
- **A first map needs no file and no key.** A place and a message are enough: the ground ships with the plugin and the defaults need no key.
  With only a file, `brief --file F` frames the map on the file's extent. With nothing to hand, `first_map.py samples` lists the three
  synthetic samples and `first_map.py sample NAME --to <folder>` copies one; its source and licence lines are printed with it.
- **The brief's first-map lines are said once.** On a computer's first map the brief prints an introduction and, where the data server runs on
  the person's computer, its setup line. Say them in your own words before the map, once. Where the review prints one offer (their own brand, a
  key a better source wanted, a project description), make it after the hand-over, in one or two lines, and never again.
