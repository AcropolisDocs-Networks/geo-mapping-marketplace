---
name: isochrone-map
description: >
  Make travel-time (isochrone) areas and maps on foot, by bike, by car or by transit from sites, stations or venues. Trigger on: isochrone,
  walkshed, drive time.
---

# isochrone-map

Travel-time areas around one or more origins, as non-overlapping bands (0-5, 5-10, 10-15 min) in a GeoPackage with its record beside it.
That file is data. A map of the bands is made on the road, as in `map-create`: the router is taken from the source sheet and the file
enters the job with `gmap.py data add` (see Mapping the bands), never through a build of your own. A straight-line ring (`geo-analyze`
buffer) answers "within 800 m"; this answers "within a 10-minute walk", which follows the streets, the water and the bridges.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/isochrone.py" providers                                      # modes, limits and terms of each provider
python3 "$GMAP_ROOT/scripts/isochrone.py" --in stations.gpkg --id stop_name --mode walk --minutes 5,10,15 --out walk.gpkg
python3 "$GMAP_ROOT/scripts/isochrone.py" --point=-122.3367,47.6116 --name Westlake --mode drive --minutes 10,20,30 --provider ors --credential cred:ors --out drive.gpkg
python3 "$GMAP_ROOT/scripts/isochrone.py" --point=-122.3367,47.6116 --name Westlake --mode transit --gtfs feed.zip --date 2026-11-10 --depart 08:00 --window 60 --minutes 15,30,45 --out transit.gpkg
```

The same anywhere: walksheds round Lisbon's Baixa-Chiado station, the map in kilometres, an A4 sheet and the Portuguese national grid when built
with `template: auto` (1.5.0):

```bash
python3 "$GMAP_ROOT/scripts/isochrone.py" --point=-9.1405,38.7107 --name Baixa-Chiado --mode walk --minutes 5,10,15 --out lisbon_walk.gpkg
```

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read credential-broker        # any module in the table
```

| Module              | Read it |
|---------------------|---|
| `credential-broker` | when the person's openrouteservice key is used |
| `map-ground-global` | for a metro or city map: the detailed water the bands stop at (`ground_detail.py prepare`) |

A western longitude starts with a minus sign: write `--point=LON,LAT` with the equals sign. The bundled server offers the same as the `isochrone`
tool (`mode`, `minutes`, `provider`, `points="lon,lat;lon,lat"`, `names="A;B"` or `file=` with `id_column=`, `credential`,
`gtfs_feed`, `date`, `depart`, `window`, `step`, `dissolve`, `nested`, `work_folder`); it is the route when the person's openrouteservice key is on
their computer, since the key is read there and never comes into the chat.

## Choosing the provider

| Mode | Provider | Ask the person | Limits |
|---|---|---|---|
| walk, bike, drive | `valhalla` (default) | Nothing: the default. A free community server for light use; the plugin keeps to its terms (one request a second, the origin cap, the OpenStreetMap credit) | one request a second, at most 25 origins a run, bands up to 60 min |
| walk, bike, drive | `valhalla` + `--valhalla-url` | Their own Valhalla server's public address | bands up to 120 min |
| walk, bike, drive | `ors` | Their own openrouteservice key, registered once: `credentials_add name=ors host=api.heigit.org inject=header:Authorization`, then they paste the key into the file it names. Never ask for the key in chat | free plan: 20 a minute, 500 a day; bands up to 60 min; up to 200 origins a run |
| walk, bike, drive | `geoapify` | Their own Geoapify key, the one the geocoder uses (`credentials_add name=geoapify host=api.geoapify.com inject=query:apiKey`); credential `cred:geoapify` | one request a band, four a second; bands up to 60 min; 100 origins a run, in runs of 25 |
| transit | `gtfs` | The agency's GTFS feed (London: request `gtfs` of the TfL entry; else see `map-create`, transit maps), a service date inside the feed's dates, a departure time | computed here; bands up to 120 min |

More than 25 origins on the public server go in runs of 25, one after another at its pace, in one command; a call stops in time and the same
command continues, then the bands are joined and the count said (MAP-ISO-010; 5.22.0). `ors` with their key takes 200 a run.

## Transit, and what to say about it

Transit areas are computed from the timetable: walk to the stops within reach, ride the trips in service that day (connections, transfers within
250 m and those in transfers.txt), walk on from each stop reached in the time left. Walking there is straight-line distance times 1.3 at 4.5 km/h,
not the street network, so say "about". One departure depends on luck with the timetable; for a fair picture use `--window 60 --step 10` (the
median over departures every 10 minutes for an hour) and say which on the map (the MAP-ISO-006 note has the words). A feed with only rail shows
rail reach; for buses too, use the agency's bus feed (some regions publish one combined feed). For day against night give several times in one
run (`--depart 08:00,23:00`, or `00:00-23:00` for every hour; trips past midnight are read from both service days): each time's bands carry it
in `depart`. A brief of kind sheet draws 2 to 6 of them side by side; an atlas by `depart` plays as a time-lapse.

## Mapping the bands

On a map job (`map-create` walks it): name the need on the brief (`--need routing`), take the router from the source sheet
(`gmap.py sources`, then `gmap.py choose routing <the router's entry id>`), make the bands as above, and bring the file in:

```bash
python3 "$GMAP_ROOT/scripts/gmap.py" data add routing --file walk.gpkg --tool isochrone           # recorded on the job: source, licence, date
python3 "$GMAP_ROOT/scripts/gmap.py" compose                                                      # then gmap.py draft, gmap.py build, gmap.py grade
```

The job reads the record beside the file (`walk.isochrone.json`), so the layer is credited from it; `gmap.py compose` writes the layer
and `gmap.py set ... --layer walk` changes it. The map is then drafted, built and graded like every map. The layer looks like this:

```yaml
layers:
- id: walk
  source: {type: file, path: walk.gpkg, layer: isochrones}
  role: polygons
  value_field: band
  classification: {method: categorical, order: [0-5 min, 5-10 min, 10-15 min], ordered: true, strong: first}
  symbol: {opacity: 0.8, stroke: '@brand.background', stroke_width: 0.6}
  legend: {title: Walking time, swatch: rect}
  provenance: {source: "walk times by Valhalla, FOSSGIS on OpenStreetMap", publisher: {name: "Valhalla, FOSSGIS", product: walk times},
               derived_from: osm, license: ODbL-1.0, attribution: "© OpenStreetMap contributors", retrieved_at: '2026-11-06'}
```

- Darker is nearer: `ordered: true, strong: first` puts the nearest band on the strongest step of one ramp (5.21.2: hand-picked
  `sequential.5/.3/.1` at 55% opacity read as look-alike keys, MAP-STORY-004 and MAP-CART-044, on run day 6's Copenhagen map). The bands do not overlap, so they can be opaque; keep some transparency when
  streets or names must show through.
- Credit: the job takes it from the record; a MapSpec written by hand copies the record's `provenance` block as it is (0.19.0). `derived_from: osm` files the bands under OpenStreetMap on the
  consolidated source line, the service in the parentheses: "© OpenStreetMap contributors (walk times by Valhalla, FOSSGIS)"; a transit
  isochrone is credited to the agency named in the feed.
- Many origins: `--dissolve` draws one set of bands, "within N minutes of any station"; without it each origin has its own bands (good for one to
  five origins, crowded beyond).
- A map of the walk to the nearest of many places along every street (not bands round a few origins) takes the `access` intent on the
  road (`gmap.py brief --intent access`, 5.12.0): `network_nearest`, minute classes strongest at the far end, the method in the small print.
- An area as the origin (a park, a campus) is entered at its edge by default (5.14.0, `--entry auto`): up to 8 points round its outline,
  their bands joined back into one per area. Each point is a request, so when the areas' edge points would pass the provider's origin cap
  (25 a run on the public server, 200 with openrouteservice) auto asks once from each area's middle instead and says so (MAP-ISO-009).
  `--entry edge` keeps the edge points (with your own server), `--entry centroid` always asks from the middle.
- A metro or city map: run `ground_detail.py prepare --spec` first, so the water the bands stop at is drawn in detail (`map-ground-global`).

Tell the person: the provider and its terms, how many origins were skipped (no road near them, MAP-ISO-007) and, for transit, the date, the
departures and that walking is approximate. The GeoPackage alone is data, not a finished map: say which they are getting.
