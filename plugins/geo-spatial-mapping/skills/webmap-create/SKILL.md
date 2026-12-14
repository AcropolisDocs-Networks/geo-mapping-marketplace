---
name: webmap-create
description: >
  Make an interactive branded web map as one self-contained HTML page: layers, popups, time slider, swipe compare, 3D. Trigger on:
  interactive map, web map, AcropolisDocs map, branded map.
---

# webmap-create

Turns a map request into one HTML file the person opens in a browser, emails, or hosts: the same MapSpec as `map-create`, plus an optional
`webmap` block. The page carries its data, its fonts and its map engine inside it; on the bundled background it makes no network request.
**A page takes the same road as every map**, drafted, built and graded as a page:

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/gmap.py" brief --kind web --intent explore --region "<place>" --message "<one sentence>"   # then sources, data, compose, as in map-create
python3 "$GMAP_ROOT/scripts/gmap.py" draft       # the page at its default view: lint, a picture, the readings, the cold-read request for a fresh agent
python3 "$GMAP_ROOT/scripts/gmap.py" build       # one HTML file; --formats html,svg,pdf,png adds the print set
python3 "$GMAP_ROOT/scripts/gmap.py" grade       # before hand-over: fresh agents read the page's pictures; never answer a read yourself
python3 "$GMAP_ROOT/scripts/gmap.py" review
```

A delivery folder for a client or a team (the page, the MapSpec, provenance, the lint report and a page report, after a cost line) is the
`webmap-build` pipeline through `map-run`; `map-run` says how its page is recorded on a job and graded. A story told in beats is `map-story`.

## Your own settings in a Cowork session (3.7.0)

Before the first build in a folder, call the plugin server's `user_settings` (`op=bring`, `work_folder=<the project folder>`) once: it brings
the person's default brand, terms acknowledgment, licence answers and own data sources into the project. Without it the plan warns
MAP-BRAND-017 and uses the shipped brand. Outside Cowork nothing is needed.

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read map-text        # any module in the table
```

| Module                   | Read it |
|--------------------------|---|
| `map-text`               | before writing the title, subtitle or About text |
| `message-check`          | when the build lists Message check findings (`highlight: auto`, emphasis, look-alike keys; a page keeps every key in its Legend tab) |
| `webmap-build`           | for the engine limits and what the build embeds |
| `webmap-controls`        | when choosing the page's controls |
| `webmap-render`          | for how layers, legends, popups and labels are drawn |
| `tile-provider-registry` | when picking the background |
| `tile-licensing`         | before naming any tile provider |
| `classify-and-color`     | for classification |
| `color-accessibility`    | when choosing colours |
| `telecom-geo`            | for sites, sectors, masts and link layers |
| `geo-service-explore`    | to save the host-confirmed public profile a WMS or WMTS layer needs |
| `webmap-block-reference` | **before writing or changing the `webmap:` block**: every option, with examples |
| `webmap-3d-story` | for a 3D page, or chapters written by hand |

Exit codes are the same as `map-create`: 0 built, 3 a BLOCK finding, 2 a request this release cannot do.

## Order of work

**A fresh cloud workspace has no map packages**: the build's first line installs them. Elsewhere run `doctor.py --fix --quick` once, first;
never `pip install -r requirements-dev.txt`. On the person's own computer, ask before installing.

1. **The same road as every map (5.0.0)**, as in `map-create`: `gmap.py brief` (intent `explore`, `--kind web`), `sources`, `data`, `compose`,
   `draft`, `build`, `grade`, `review`. The build itself (`scripts/build_map.py --formats html`) runs through `gmap.py build`, never beside the job.
2. **Decide the page's audience.** `audience:` says who opens the page (`internal`, `external`, `regulatory`, `any`). An unstated audience is treated as public.
   The audience decides which tile providers may be used and whether a confidential layer may go on the page at all.
3. **Pick the background** (read `tile-provider-registry`). The default is `basemap: {provider: bundled}`: country, admin-1 (state or province) and lake outlines that ship with the plugin.
   A tile provider (`carto-positron` with styles positron, voyager, dark-matter; `maptiler`) is used only with the person's own **browser-class** key, restricted to their domain and registered with
   `/geo-spatial-mapping:map-credentials add <provider> --class browser --confirm-restricted`; otherwise the page falls back to the bundled background
   (MAP-WEB-015 says how to add one). A `secret`-class key is never written into a page (MAP-CRED-011). Never ask for a key in the chat and never write one into the spec.
4. **Leave the frame at its defaults** (read `webmap-controls`, the `webmap.frame` reference). The page has one panel (title, then the Story,
   Legend, Layers, Details and About tabs; a tab with nothing to show is left out), one control rail on the map, one playback dock when there is
   time, the brand's small logo in the map's bottom-left corner (as on the print map; `webmap.frame.brand: {show: chip}` adds the name on a pill) and the required credits in its bottom-right corner. Change it only when the person asks:
   a preset (`minimal` for a single-message map, `presentation`, `embed` inside an article), the panel's side or start state, the playback label
   (`frame.playback.label: "km {end}"`), or a co-brand. Give layers a `name:` when two would share one in the Layers tab (MAP-WEB-037).
   The page carries the same place names and context as a print map: the `names:` block (city, water and admin-1 names, tiered by zoom;
   `names: {on: false}` turns them off) and the `context:` block (roads, urban areas, lakes and rivers; presets `auto`, `none`, `roads`,
   `urban`, `water`, `full`, `terrain`). On the bundled background `auto` draws the context; over a tile basemap it draws none: the tiles carry it.
   **Rasters and relief go on the page as pictures.** A `role: raster` layer (a GeoTIFF, a library raster, or a WMS or MapServer picture) and the relief
   of `terrain:` or a `role: hillshade` layer are the pictures the print map draws, warped to Web Mercator and carried inside the page (data
   URIs: no host is called). Relief sits under every layer; a raster sits over the background and under the vector data, with an opacity
   slider in the layer list and the same legend as on paper. Each picture is at most 2,048 px a side on the page; a larger one is carried
   smaller and the notes say so. Contours are line layers.
5. **Let the engine follow the page** (read `webmap-build` for the limits). Leave `webmap.engine` at `auto`: small pages are drawn with
   Leaflet; MapLibre takes over when the page carries more than 20,000 features, a layer is large enough to go in as tiles, the basemap is
   vector tiles, or the time slider or the swipe compare is on. Name an engine only when the person asks. MapLibre draws large layers from
   embedded tiles, clusters dense points, and needs a browser with WebGL (the static picture shows otherwise). `webmap.leaflet: "2"` (5.23.0) builds on Leaflet
   2.0, a beta: only when the person asks (1.9.4 stays the default).
6. **Look, build, grade.** The draft pictures the page at its default view (with no browser here, the page's own plan drawn as a still;
   the draft says which). The cold read is a fresh agent's, never yours. Build and report the findings, with every line of
   `map_text.callout` (the MAP-TEXT findings, never blocking). Where Chromium is installed the build opens the page at 1440x900, 1024x768
   and 390x844 (the layout check); the `webmap-build` pipeline also keeps a screenshot of each in `layout/`. Then `gmap.py grade`; with no
   fresh agent or no browser, `gmap.py grade --none --why agent|chromium`, and say at hand-over that the page was not graded. The panel's
   header carries the print map's title and subtitle, written by the `map-text` module (the About text may run to 3 sentences).
7. **Fix, do not argue.** A BLOCK is a rule the page breaks (an undeclared network host, a refused provider, a confidential layer headed for a public artifact). Change the MapSpec (`gmap.py set`) and draft again.

## Rules the builder enforces

- **No network host that is not declared.** The only hosts a page may call are tile hosts from a registry entry, listed in a host manifest and in the page's content security policy. Analytics, web fonts and CDN scripts are refused (MAP-WEB-001, -002).
- **Keys are public once they are in a page.** Only a browser-class key goes in, with MAP-WEB-003 reminding the person it is visible; without the recorded
  domain restriction the page also warns MAP-CRED-009. A secret-class key in a page is refused (MAP-CRED-011).
- **Attribution cannot be hidden** (MAP-WEB-004, -030, -031). The credits a provider's terms or a dataset's licence require sit in the map's
  bottom-right corner, built from the library's `attribution:` blocks (one holder once: one OpenStreetMap credit serves the tiles and every
  OpenStreetMap-derived layer), linked, and never covered (MAP-WEB-034); a provider logo the terms require (Mapbox, MapTiler on a free account)
  keeps its corner. Method notes and full provenance are in the About tab. An exported picture carries the credits in full, with the
  OpenStreetMap address when its data is on it. For the person's own file give `provenance.credit: {corner: ..., links: [...]}`. A file made from a library source names it with `provenance.library_entry`, and the corner then carries that source's credit and any logo its terms require (OpenWeather's, 1.1.3).
- **Only what the engine needs.** The page's content security policy allows nothing more (MAP-WEB-017): a MapLibre page adds `worker-src blob:`
  and `child-src blob:`, and network access only to the chosen basemap's host.
- **Confidential layers.** A confidential layer (internal, restricted-license or client-confidential) puts a banner and a `noindex` tag on the page. It never goes into an artifact unless the person confirmed (`confirm_publish`) (MAP-WEB-013). Say this before publishing, in one sentence.
- **Colors from the brand tokens, Inter only, accreditation in metadata only**, as for every map. The brand's visible mark is its small logo in the
  bottom-left corner, as on the print map (from the active brand pack; no name, no pill behind it); switching it off needs a reason (MAP-WEB-036).
- **A page that cannot start shows its picture and a message**, not a blank screen.

## Artifacts

A page published as an Artifact runs under the artifact host's content security policy, which may block tile requests. The bundled background always works.
Treat a tile basemap in an artifact as "may not load" until it has been seen loading; the fallback message tells the reader what happened. Never publish a page that holds
a confidential layer unless the person asked for exactly that.

## Tell the person

Say the ready-by time (`first-map`). Lead with the file and one sentence on what it shows and how to use it (pan, zoom, click a feature, toggle layers, Print). Then at most three findings that change what they
would do: the background used and why, a key reminder, a confidentiality note; and the grade, or that it was not graded. Offer one
next step: a print set (`gmap.py build --formats html,svg,pdf,png`) or a different background.
