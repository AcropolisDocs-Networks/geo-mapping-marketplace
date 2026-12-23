---
name: geo-find-data
description: >
  Find geodata for a map: the reference library first, then data.gov, ArcGIS Hub, Socrata, STAC and the web, with license and download
  route. Trigger on: find map data, where do I get boundaries.
---

# geo-find-data

Answers "what data should this map use, and where does it come from?" The library comes first because its entries have verified
sources, licenses and join keys. The open-data catalogs come second (`geo-catalog-search`: data.gov, ArcGIS Online and Hub, Socrata, STAC,
in one call, each result with its license and route). The web is the last fallback, and what it finds is reported as a **find record**,
never used silently.

**On a map job the source sheet comes first.** `gmap.py sources` lists every library source for each need of the brief, with licence, key
and route, already held to the map's audience (`--search` adds the catalogs' candidates). Take the source there, so the job records it and
the build credits it: `gmap.py choose <need> <entry id> --why "<one phrase>"` for a library entry; `gmap.py take <need> c<N>
--confirm-host <host>` for a catalog find; `gmap.py data file <name> --path FILE --source "..." --license "..."` for a file from the web
or the person; `gmap.py data add <need> --file FILE` for a file a data tool fetched for the chosen entry. Use the commands below to answer
a question about data when no map is being made, or when the sheet has no fit.

```bash
GMAP_ROOT="${CLAUDE_PLUGIN_ROOT}"
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || GMAP_ROOT=$(for d in "$HOME"/.claude/plugins/cache/*/geo-spatial-mapping/* "$HOME"/.claude/plugins/marketplaces/*/geo-spatial-mapping "$HOME"/mnt/.remote-plugins/plugin_* /mnt/skills/plugin-files/geo-spatial-mapping* "$HOME"/mnt/*-plugin /mnt/skills "$PWD"; do
  [ -f "$d/scripts/gmap_common.py" ] && echo "$(grep -o '"version": *"[0-9.]*' "$d/.claude-plugin/plugin.json" 2>/dev/null | tr -dc 0-9.) $d"; done | sort -V | tail -1 | cut -d' ' -f2-)
[ -f "$GMAP_ROOT/scripts/gmap_common.py" ] || { echo "geo-spatial-mapping: plugin root not found" >&2; false; }
GP=${USERPROFILE:-}/.geo-mapping/runtime/venv/Scripts/python.exe; if [ -f "$GP" ]; then python3(){ "$GP" "$@";}; fi
python3 "$GMAP_ROOT/scripts/ref_library.py" select --geography us-az --level county --use-for choropleth --scale state [--audience external]
python3 "$GMAP_ROOT/scripts/ref_library.py" select --bbox=3.1,6.3,3.7,6.7 --level admin2 --use-for choropleth      # Lagos: the country under the window
python3 "$GMAP_ROOT/scripts/ref_library.py" get ref.boundary.us.county.cb500k
python3 "$GMAP_ROOT/scripts/themes.py" show "cell towers" --geography us-az --audience external                    # 4.2.0: every library source for what the thing is, first
python3 "$GMAP_ROOT/scripts/catalog_search.py" "cell towers" --region "Gilbert, Arizona" --sources auto --limit 5         # 5.1.0: the library, then every catalog that covers the place
python3 "$GMAP_ROOT/scripts/catalog_search.py" "cell towers Arizona" --sources hub --find-record 1 > find.json           # result 1 as a draft record
python3 "$GMAP_ROOT/scripts/catalogs.py" roots --geography us-az                                                          # which catalogs a place is asked of
python3 "$GMAP_ROOT/scripts/find_record.py" template > find.json     # or fill one in by hand, then:
python3 "$GMAP_ROOT/scripts/find_record.py" check find.json
```

## Modules

These are this plugin's reference pages, not skills: read one with the line below when its row applies. The Skill tool cannot load them.

```bash
# GMAP_ROOT: the same lines as the first command block of this page (each command runs in a fresh shell, so start with them)
python3 "$GMAP_ROOT/scripts/modules.py" read geo-catalog-search        # any module in the table
```

| Module                    | Read it |
|---------------------------|---|
| `geo-catalog-search`      | when the library has nothing that fits: data.gov, ArcGIS Online and Hub, Socrata, STAC |
| `geodata-sources`         | for the gotchas of the common public sources |
| `reference-library-guide` | for licence classes and how to read an entry's use_when and avoid_when |
| `ref-library`             | for the `ref_library.py select` and `get` options |
| `geo-service-explore`     | when a find is a live service: what it offers before anything is pulled |
| `regions`                 | when the request names a place: resolve it once, then search by it |

## Order of work

0. **Search by the region** (3.0.0). Resolve the place once (`region.py --place ...`), then list the data adapters that cover it before any
   catalog or web search: `catalog_search.py "<words>" --region "<region>"` ranks them by how much of the region they cover. A US source
   (FCC, Census, 3DEP) appears when the region is in the US, like any national source; a candidate adapter says what is left to verify.
1. **Say what is needed.** Geography, level (admin-1 such as a state or province, admin-2 such as a county, tract, site and so on), what the map does with it (`use_for`), the scale,
   who sees the map (`--audience internal|external|regulatory`). If one of these is missing and the answer would change, ask one question.
   Geography words (1.5.0): `world`; the UN M49 regions and sub-regions (`africa`, `sub-saharan-africa`, `southern-europe`, `eastern-asia`, ...);
   every ISO 3166-1 country by its two letters or its name (`ng` or `nigeria`, `jp`, `gr`; the United Kingdom is `uk`, with `gb` an alias);
   any ISO 3166-2 subdivision (`ng-la`, `gr-i`, `ca-on`, `us-az`), whose parent is its country; `north-america`; a US Census region
   `us/region/west`. A subdivision request also matches entries for its country, its region and `world`. With no geography, `--bbox` of the
   map's window takes the country under its centre (a Lagos window chooses world entries and Nigerian ones, never a US-only entry).
   Levels: `admin0` to `admin4` are the international names and match the older ones (`admin1` = `state`, `admin2` = `county`,
   `admin3` = `county-subdivision`); the country's own word for each is in `data/countries.yaml` (region, prefecture, province, ...).
2. **Ask the library.** `select` returns the best entry, the runners-up and, for each, why it ranked where it did (on a job the sheet's
   own ranking and gates decide: choose from it). Exit 4 means
   "no reference entry fits"; exit 2 means a word is not in the vocabulary (the message lists the valid terms).
   Tell the person which entry fits and how it arrives (bundled, downloaded on first use, a service, or a file they supply).
   A `service` entry names a shipped profile (`delivery.profile`, such as `hifld-geoplatform`, `fema-nfhl`, `tigerweb`) and a layer:
   pull it with `geo-service-query` and that profile, no saving needed. A `user-supplied` entry's `delivery.note` says where to download it.
3. **Check the gates.** An entry is never offered if it is draft or blocked, if its license does not allow the audience, or if the task
   is in its `avoid_for`. Say so when a near-miss was held back, and name the reason in one phrase. A reason that names `licence_acknowledge`
   is not a refusal: the data is under a third party's licence, so show the person the licence pop-up (that tool) and offer it again (1.15.0).
   Since 5.2.0 the pop-up also covers terms the person must accept (GADM, protected areas) and, for COD-AB boundaries, one answer a country
   (`entry_id=<entry>@ken`). A source published one file a state, county or country needs its code (`--variant 04`, `04013`, `ken-adm1`);
   a national file too large to fetch is read for the box from the person's own download (`ref_fetch.py read <entry> <zip> --bbox ...`).
4. **No fit: ask the catalogs.** `catalog_search.py "<words>" --region "<place>"` (or the `catalog_search` tool; `--sources auto` is the
   default since 5.1.0) asks every catalog whose coverage holds the place: the person's own portals first, the US state's portal, then
   data.gov and Socrata (US), Open Canada, data.gov.au, data.gov.uk, data.europa.eu (INSPIRE's datasets since July 2026), HDX, ArcGIS Online,
   ArcGIS Hub, Living Atlas, the AWS open data registry and STAC. A subscriber or premium Living Atlas item and a requester-pays bucket are
   shown marked and never fetched. **A town's, county's or agency's own portal is added once**: the `source_add` tool with `portal=<its
   address>` (the person types the host back as `confirm_host`) finds its platform (ArcGIS Hub, CKAN, Socrata, OpenDataSoft, ArcGIS Server),
   asks it once and saves it among the person's own sources; for a Hub site it also lists the organisation's public layers that are not on
   the site. On the road, `gmap.py sources --search` lists the catalogs' candidates beside the library's sheet and `gmap.py take <need> c<N>
   --confirm-host <host>` brings one in with a record. Read the top results with their license as the catalog states it and their route (a download, or an ArcGIS
   FeatureServer or WFS address). `--find-record N` drafts the record for one result (`confidence: medium`, a caveat that the publisher's page has not
   been read); open that page to fill in the resolution and the data's own vintage before presenting it. A service address in a result is never
   queried from here: `geo-service-explore` with `url=` does that after the person confirms the host.
5. **Still no fit: search the web.** See the recipe below. Only the publisher's own pages count as a source.
6. **Report.** A fit: the entry id, vintage and license, and how it comes in: on a job `gmap.py choose <need> <entry id>` (a MapSpec
   written by hand takes `source: {type: ref, id: ...}`). No fit: the find record.

## Web search recipe (only when the library and the catalogs have no fit)

- Search for the dataset name plus the publisher, then open the publisher's page. A mirror, a forum post or a blog is a lead, not a source.
- Read the page for: the exact product name, the vintage, the file format, the resolution or scale, the license or terms of use, and the download or API address.
- If the page cannot be read (blocked, login wall), say so and give the address for the person to open. Never fill in a license from memory.
- If the search found a **different** product than the one asked for (a lookalike), say so. Put what was asked for in `instead_of` and write a caveat.
- Never put a key, token or user name in a record. If the source needs a key, the route is `api` and the caveat says the person must supply one.
- Record `license_class` using the library words: public-domain, open, attribution, share-alike, restricted, licensed. When the terms are unclear, use `restricted` and say why.

## The find record

Fields: `dataset`, `publisher`, `vintage`, `license_class`, `format`, `resolution`, `route` (download | api | service | request | purchase),
`url` (https), `confidence` (high | medium | low), plus `caveat`, `instead_of`, `mirror_of`, `alt_urls` when they apply. Run `find_record.py check` before
presenting it; fix every BLOCK. A WARN (a host that does not look like the publisher, a low-confidence record without a caveat) is told to the person.

## Tell the person

Lead with the answer: the entry to use, or the dataset found. Then the license in plain words (can it go on a client slide? can it be
shared?), the vintage, and how to get it. One next step: build the map with it (`map-create`: the source is chosen on its sheet), or,
for a web find, bring the file in (`geo-inspect`, then on the job `gmap.py data file`). A find worth keeping becomes a local draft library entry once its file is on disk: `/geo-spatial-mapping:reference-curate`
(`ref_library.py add --file FILE`) reads what it can verify, asks for the rest, and writes the draft into the local overlay. Offer that as the
second step, not the first; a draft is never chosen for a map until the person activates it.

3.7.0: an **API, a file address, a tile address or a Socrata dataset** the library does not have, which the person will use again, becomes
**their own source** instead (`/geo-spatial-mapping:map-sources`: `source_add from_url=...`), kept in their own folder for every project and
tested once with their key. Say plainly which finds are the plugin's library entries and which would be the person's own sources.

## Data-source tools (1.3.0)

- **OpenStreetMap by tag** (3.4.0): `osm_fetch` (Overpass: tags or a query, a box; busy answers retried, mirrors in turn; run on the person's
  computer, the cloud workspace reaches no Overpass) or the MapSpec source `{type: osm, tags: [...]}`. **OSM history:** `osm_history`
  (ohsome: counts, born, snapshot, users). Never write the queries by hand.
- **Historical boundaries:** `ref.boundary.world.historical.ohm` (OpenHistoricalMap, public domain unless a feature says otherwise):
  `hist_fetch` with a date, a box and an admin level; or the op `{as_of: 1861-10-24}` on a layer with start_date / end_date.
- **Census tables by variable:** `ref.statistic.us.acs5.table`, `.broadband` (B28002), `.computers` (B28001), `.median-income` (B19013):
  `census_query` (API with the person's census key, else the keyless Summary File), with MOEs and derived measures; or a MapSpec
  `join: {table: {library: ID, params: {level: tract, state: AZ}, derive: {...}}, left: GEOID, right: GEOID}`.
  Counties to metro areas: `table: {library: ref.crosswalk.us.county-cbsa.omb2023}` on a county layer brings each county's metro area.
- **FCC broadband availability:** `ref.statistic.us.broadband.fcc-bdc-summary` with the person's fcc-bdc key: `fcc_bdc_list`, then
  `fcc_bdc_fetch summary=true` for one filing, geography, state, technology and speed tier.
- **Climate (Copernicus CDS):** the ERA5 entries with the person's copernicus-cds token: `cds_plan` (show the card), `cds_submit`,
  `cds_status`, `cds_fetch`; or the `climate-fetch` pipeline in map-run. The person accepts each dataset's licence on its page first.

## Boundaries and ground outside the United States

- **Admin-1 and admin-2 of any country**: `ref.boundary.world.country.geoboundaries`, fetched by country and level:
  `ref_fetch.py fetch ref.boundary.world.country.geoboundaries --variant nga --level adm2` (the ISO alpha-3 code). Only the gbOpen release, and
  only a country whose licence (read from each API record) is CC BY 4.0 or more open; the record keeps the source, licence and year for the credit.
- **Detailed land and water** for a city map anywhere: `ref.context.world.ground.overture` (read per window by `ground_detail.py prepare`), and the
  OSM simplified land for regional maps (`ref.context.world.land.osm-simplified`). Both ODbL.
- **Elevation** anywhere: `ref.terrain.world.dem.copernicus-glo30` (keyless, the default relief outside the US); the national bare-earth
  models first in their country (3.1.0: Canada MRDEM, France RGE ALTI, Flanders DHMV and its lidar tiles, Sweden's Markhöjdmodell with a free
  login, Australia's 5 m LiDAR, Japan's GSI), ArcticDEM and REMA at the poles, GEBCO for the sea floor (`terrain-analysis`).
- **NASA Earthdata** (3.2.0), with the person's ONE Earthdata token (`/geo-spatial-mapping:map-credentials add earthdata`): `earthdata_search` finds any NASA
  product in CMR (keyless; land cover, vegetation, snow, precipitation, sea surface, night lights) and lists its files in a box and a date
  range; `earthdata_fetch` shows the plan, then downloads from whichever DAAC holds them. Built in: NASADEM elevation
  (`ref.terrain.world.dem.nasadem`, terrain.source nasadem) and Black Marble night lights (`ref.statistic.world.night-lights.black-marble`,
  `earthdata_nightlights`). Only a box or one variable of a big product: `earthdata_subset` (3.3.0) sends NASA Harmony the cut (plan first,
  then a job; fetch its files when it finishes). Daily global imagery as a picture stays NASA GIBS (keyless tiles).
- **Population denominators** for a rate "per 1,000 people" outside the US: GHSL or WorldPop (`ref.statistic.world.population.ghsl`,
  `.worldpop`); Kontur on H3 (`.kontur`, the `kontur-population` adapter); Meta's 30 m HRSL for a site's surroundings (`.hrsl`, read by
  window). The ACS is US-only.
- **Mobile coverage by country** (3.1.0): the regulators' data through the adapters and `coverage_fetch` (Germany, France, Australia,
  Canada, the UK by council), OpenCelliD towers and Ookla speeds (`h3-grids`).
- **Services with a request of their own** (3.2.0): the MCP tool `library_request` sends the entry's request and returns a layer (points
  where the answer has coordinates): `plan_only=true` names the values it needs, `use_sample=true` sends the entry's test request. Weather (NWS,
  Open-Meteo, OpenWeatherMap, WeatherAPI, NOAA CDO, DMI, SMHI, FMI, DWD, CHMI, MET Frost, KNMI, Météo-France), energy (EIA), transit (TfL,
  Entur, Digitransit, Transitland, Navitia; STM's GTFS file), Mapillary images, NASA FIRMS fires, CARTO SQL (one SELECT) and OpenTopography.
  3.3.0: whole GTFS feeds (Norway, Switzerland) stream to disk; KNMI `files` then `file` gives station points; opentransportdata.swiss
  `stops` and `trips` (Open Journey Planner) give stops and the legs of real journeys.
- **National services** (3.1.0): weather from DMI, SMHI, FMI, CHMI and DWD (keyless), Météo-France and WeatherAPI (keyed); transit from Entur,
  opentransportdata.swiss and Navitia; maps from IGN (keyless basemaps and ADMIN EXPRESS boundaries), NLS Finland, Dataforsyningen and
  Lantmäteriet; basemaps from Jawg, HERE and TomTom with the person's key; US climate normals by station (`ref.statistic.us.climate.noaa-normals`,
  `ref_fetch` with `region=`), USFS national forests and OpenAddresses. `ref_library.py select --geo <country>` lists what fits.
