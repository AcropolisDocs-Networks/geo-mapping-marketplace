# Reference library changelog

GENERATED from the `maintenance.changelog` of every entry; do not edit by hand.

## 2027-01-01

- `ref.boundary.us-ca.protected.state-parks` rev 1: Added: the layer and its item page read on 2027-01-01 (462 units).
- `ref.boundary.us-fl.protected.state-parks` rev 1: Added: the layer and its item page read on 2027-01-01 (179 units).
- `ref.boundary.us-tx.protected.state-parks` rev 1: Added: the layer and its item page read on 2027-01-01 (117 units).
- `ref.boundary.us-wa.protected.state-parks` rev 1: Added: the layer and its item page read on 2027-01-01 (207 units).
- `ref.context.us-ca.hazard.fire-perimeters` rev 1: Added: the layer and its item page read on 2027-01-01 (8,892 outlines since 2000).
- `ref.context.us-wa.hazard.fire-perimeters` rev 1: Added: the layer and its item page read on 2027-01-01 (2,454 outlines since 2000).
- `ref.infrastructure.us.road.tiger-all` rev 2: A variant names the year too (53033-2026); the 2026 county file of King County was read on 2027-01-01.
- `ref.infrastructure.us.road.tiger-prisec` rev 3: A variant names the year too (53-2026); the 2026 county file of King County was read on 2027-01-01.
- `ref.public-service.us-wa.transit.king-county-metro` rev 1: Added: the feed downloaded and read (142 routes, 6,271 stops) and the terms read on 2027-01-01.
- `ref.statistic.us.lodes.lehd` rev 3: A variant names the file and the year (wa-od-2024, wa-xwalk): the 2024 Washington origin-destination, workplace and crosswalk files were read on 2027-01-01.

## 2026-12-31

- `ref.infrastructure.us.hifld.cell-tower` rev 3: holds_only added, the line a map's key carries.
- `ref.infrastructure.world.cell.opencellid` rev 6: holds_only added, the line a map's key carries.

## 2026-12-30

- `ref.terrain.antarctica.dem.rema` rev 3: The 10 m and 2 m mosaics are read when the map asks for a finer cell than 32 m; one file of each was opened on 2026-12-30.
- `ref.terrain.arctic.dem.arcticdem` rev 3: The 10 m and 2 m mosaics are read when the map asks for a finer cell than 32 m; one file of each was opened on 2026-12-30.

## 2026-12-29

- `ref.boundary.us.protected.usfs-forests` rev 2: Ten times finer outlines (0.001 degree, 5.0 MB, 112 forests, read on 2026-12-29), and the columns as the service names them.
- `ref.boundary.us.state.cb500k` rev 1: Verified 2025 archive (56 features, SHA-256 recorded). Fetched on demand; not bundled.
- `ref.context.us.landcover.nlcd` rev 3: The layer that is clear outside the United States, and the coverage service for the class codes.
- `ref.terrain.us.dem.3dep` rev 3: The date in the service description moved on to December 21, 2026.

## 2026-12-28

- `ref.context.world.hazard.ndh-hotspots` rev 2: Active (5.32.0): the drought and the multi-hazard zips were downloaded with a real token on 2026-12-28. Corrected: the multi-hazard collection is CIESIN_CHRR_NDH_MULTI_HFD (the name given before does not exist and its concept id was the flood grid), the files are ASCII grids, and the multi-hazard grid holds keys into a table.
- `ref.public-service.dk.weather.dmi` rev 2: The page size is asked for (10,000) and the pages after it are followed; the station list is a request of its own (5.32.0). A week of hourly lows is 11,534 readings; the request without a page size brought 1,000 of them (run 28).
- `ref.public-service.fi.weather.fmi` rev 2: The parameter and the period are asked for (requests hourly and period; 5.32.0): the hourly query answered from the person's computer for 187 stations over eight days on 2026-12-28.
- `ref.public-service.se.weather.smhi` rev 2: The station list and one station's own period are requests of their own, so a past week can be asked for (5.32.0); both addresses answered from the person's computer for 228 stations on 2026-12-28.
- `ref.public-service.world.hazard.nasa-firms` rev 5: Past seasons (5.32.0): the standard products take a date, and the yearly country files need no key. The files for Australia, 2019 and 2020 (1.6 and 0.8 million detections), were read from the person's computer on 2026-12-28; the dated area requests follow NASA's area API page and have not been sent with a key yet. Keep type 0 of a yearly file for vegetation fires.

## 2026-12-27

- `ref.boundary.world.division.overture` rev 5: Says that London's macrohoods leave out the City of London.
- `ref.public-service.uk.transit.tfl` rev 3: Request gtfs: the rail timetable as a GTFS file (tfl_feed.py), read in full from a computer on 2026-12-27 (20 lines, 509 stations).
- `ref.public-service.world.street-imagery.mapillary` rev 7: captured_at (milliseconds since 1970 in the answer) is kept as a date and time, so a filter by year or month reads it. The licence is written by its name, CC-BY-SA-4.0 (terms read 2026-11-08).

## 2026-12-26

- `ref.context.us.watershed.wbd` rev 2: Read for windows up to 14 degrees wide, every state of the lower 48: WBDHU8 over Texas (13.1 degrees) was refused as too wide, so rivers were offered for watersheds.
- `ref.infrastructure.us.structure.nsd` rev 2: Read for windows up to 14 degrees wide, every state of the lower 48: a map of Texas (13.1 degrees) was refused as too wide, though the file is the one of that state.
- `ref.infrastructure.us.tower.fcc-asr` rev 4: A fetch route (route fcc-uls, as the microwave towers have): the weekly file is fetched and its constructed structures read for the window. A map of storm warnings over towers was told that this was a file to bring.
- `ref.infrastructure.us.tower.land-mobile` rev 3: A fetch route (route fcc-uls, as the microwave towers have), so the weekly file is fetched rather than asked of the person.
- `ref.statistic.world.population.gpw-v4-count` rev 2: Active. From the person's computer, earthdata_fetch with the registered Earthdata token downloaded the 2000 and 2020 counts at 2.5 arc-minutes from data.earthdata.nasa.gov; summed by country they sized a cartogram of Africa (1.35 billion people in 2020). Offered beside the density grid, which cannot size a cartogram.

## 2026-12-25

- `ref.basemap-provider.os-maps` rev 6: What the source can give, as fields the source sheet and the build read (capability): Great Britain.
- `ref.basemap-provider.usgs-topo` rev 6: What the source can give, as fields the source sheet and the build read (capability): the United States and its territories.
- `ref.boundary.world.country.geoboundaries` rev 5: Notes about the plugin's own versions are out of the text a person reads.
- `ref.boundary.world.division.overture` rev 4: Serves a city map too, by the levels inside a city (macrohood, neighborhood), whose outlines are detailed; says that the county level is simplified, as an earlier map of London found.
- `ref.boundary.world.state.ne10-locator` rev 2: Names corrected in the bundled file: Nur-Sultan to Astana; Centre Macedonia to Central Macedonia; Odessa to Odesa.
- `ref.context.us.imagery.naip` rev 3: What the source can give, as fields the source sheet and the build read (capability): the conterminous United States.
- `ref.context.us.landcover.nlcd` rev 2: What the source can give, as fields the source sheet and the build read (capability): the conterminous United States.
- `ref.context.world.building.microsoft` rev 3: Notes about the plugin's own versions are out of the text a person reads.
- `ref.context.world.forest.global-forest-change` rev 2: What the source can give, as fields the source sheet and the build read (capability): land from 60 S to 80 N.
- `ref.context.world.ground.overture` rev 3: A call may read 1,000 MB instead of 300. A window of a large sound or coast needs 400 to 800 MB, and the 300 MB cap ended the read twice before the ground was whole; the call's time budget (140 seconds) is what holds a read now, and what was read is kept either way.
- `ref.context.world.imagery.landsat-c2-l2` rev 4: What the source can give, as fields the source sheet and the build read (capability): the satellites' orbit ends at 82.7 degrees.
- `ref.context.world.imagery.landsat-c2-l2` rev 5: Notes about the plugin's own versions are out of the text a person reads.
- `ref.context.world.imagery.sentinel-2-l2a` rev 4: What the source can give, as fields the source sheet and the build read (capability): land from 56 S to 84 N (the mission's acquisition plan).
- `ref.context.world.landcover.esa-worldcover` rev 2: What the source can give, as fields the source sheet and the build read (capability): land from 60 S to 82.75 N.
- `ref.context.world.rivers.ne10` rev 2: Names corrected in the bundled file: Bratul Chillia to Brațul Chilia; Bratul Sulina to Brațul Sulina; Bratul Sfântu Gheorghe to Brațul Sfântu Gheorghe.
- `ref.context.world.rivers.ne10` rev 3: Names corrected in the bundled file: Vorma to Glomma.
- `ref.context.world.rivers.ne50` rev 2: Names corrected in the bundled file: Bratul Chillia to Brațul Chilia; Bratul Sulina to Brațul Sulina; Bratul Sfântu Gheorghe to Brațul Sfântu Gheorghe.
- `ref.context.world.rivers.ne50` rev 3: Names corrected in the bundled file: Vorma to Glomma.
- `ref.context.world.urban.grump-extents` rev 3: What the source can give, as fields the source sheet and the build read (capability): the grid runs from 56 S to 84 N.
- `ref.gazetteer.world.place.ne10` rev 2: Names corrected in the bundled file: Nur-Sultan to Astana; Tirgu Mures to Târgu Mureș; Illichivsk to Chornomorsk; Kirovohrad to Kropyvnytskyi; Odessa to Odesa; Allahabad to Prayagraj; Gurgaon to Gurugram; Port Elizabeth to Gqeberha; Uitenhage to Kariega; Grahamstown to Makhanda; Queenstown to Komani; Pizen to Plzeň; Usti Nad Labem to Ústí nad Labem; Liepaga to Liepāja; Vossavangen to Vossevangen.
- `ref.gazetteer.world.place.ne10` rev 3: Names corrected in the bundled file: Dodoma (adm0cap); Dodoma (featurecla); Dar es Salaam (adm0cap); Dar es Salaam (featurecla); Porto-Novo (adm0cap); Porto-Novo (featurecla); Cotonou (adm0cap); Cotonou (featurecla).
- `ref.gazetteer.world.place.ne110` rev 2: Names corrected in the bundled file: Nur-Sultan to Astana.
- `ref.gazetteer.world.place.ne110` rev 3: Names corrected in the bundled file: Dodoma (adm0cap); Dar es Salaam (adm0cap); Porto-Novo (adm0cap); Cotonou (adm0cap).
- `ref.infrastructure.ca.license.ised-spectrum` rev 5: Notes about the plugin's own versions are out of the text a person reads.
- `ref.infrastructure.world.road.overture` rev 2: Notes about the plugin's own versions are out of the text a person reads.
- `ref.public-service.world.earthquake.usgs` rev 3: Notes about the plugin's own versions are out of the text a person reads.
- `ref.public-service.world.osm.ohsome` rev 3: Notes about the plugin's own versions are out of the text a person reads.
- `ref.public-service.world.wikidata` rev 3: Notes about the plugin's own versions are out of the text a person reads.
- `ref.statistic.us.acs5.broadband` rev 3: A second measure, households with no internet access (B28002_013E over B28002_001E), taken when the ask's own words name it.
- `ref.statistic.us.acs5.broadband` rev 4: The measures an ask can name moved to data/census-measures.yaml, which serves every table of the survey.
- `ref.statistic.us.broadband.bead-ntia` rev 2: What each code of served_lvl means and the words that ask for it (`categories:`).
- `ref.statistic.world.population.kontur` rev 2: The address carries the release (20231101), so a country code alone completes it.
- `ref.terrain.antarctica.dem.rema` rev 2: What the source can give, as fields the source sheet and the build read (capability): land south of 60 S.
- `ref.terrain.arctic.dem.arcticdem` rev 2: What the source can give, as fields the source sheet and the build read (capability): land north of 60 N.
- `ref.terrain.au.dem.ga-lidar-5m` rev 2: What the source can give, as fields the source sheet and the build read (capability): parts of Australia.
- `ref.terrain.be-vlg.dem.dhmv` rev 2: What the source can give, as fields the source sheet and the build read (capability): Flanders.
- `ref.terrain.be-vlg.lidar.dhmv-openlidar` rev 2: The fetch limit said as it is: 64 files or 600 MB a map, a file being one flight line over a 500 m square.
- `ref.terrain.be-vlg.lidar.dhmv-openlidar` rev 2: What the source can give, as fields the source sheet and the build read (capability): Flanders.
- `ref.terrain.ca.dem.mrdem` rev 2: What the source can give, as fields the source sheet and the build read (capability): Canada.
- `ref.terrain.fr.dem.rge-alti` rev 3: What the source can give, as fields the source sheet and the build read (capability): France.
- `ref.terrain.jp.dem.gsi` rev 2: What the source can give, as fields the source sheet and the build read (capability): Japan.
- `ref.terrain.se.dem.lantmateriet-mhm` rev 2: What the source can give, as fields the source sheet and the build read (capability): Sweden.
- `ref.terrain.uk.dem.os-terrain-50` rev 3: What the source can give, as fields the source sheet and the build read (capability): Great Britain.
- `ref.terrain.us.dem.3dep` rev 2: What the source can give, as fields the source sheet and the build read (capability): the lower 48, Alaska, Hawaii, Puerto Rico and the Virgin Islands, reaching a little over the borders.
- `ref.terrain.us.dem.3dep-1m` rev 2: What the source can give, as fields the source sheet and the build read (capability): lidar project areas in the United States.
- `ref.terrain.us.lidar.3dep-ept` rev 3: What the source can give, as fields the source sheet and the build read (capability): lidar project areas in the United States.
- `ref.terrain.us.lidar.3dep-ept` rev 4: Notes about the plugin's own versions are out of the text a person reads.
- `ref.terrain.world.bathymetry.gebco` rev 2: What the source can give, as fields the source sheet and the build read (capability): the whole world.
- `ref.terrain.world.dem.copernicus-glo30` rev 3: What the source can give, as fields the source sheet and the build read (capability): all land, pole to pole.
- `ref.terrain.world.dem.nasadem` rev 2: What the source can give, as fields the source sheet and the build read (capability): the shuttle radar's band, 56 S to 60 N.
- `ref.terrain.world.dem.opentopography` rev 3: What the source can give, as fields the source sheet and the build read (capability): the whole world.
- `ref.terrain.world.dem.terrarium` rev 3: What the source can give, as fields the source sheet and the build read (capability): tiles in Web Mercator, which ends at 85.05 degrees.
- `ref.terrain.world.relief.ne50-hypsometric` rev 2: What the source can give, as fields the source sheet and the build read (capability): the whole world, for small scales.
- `ref.terrain.world.relief.ne50-shaded` rev 2: What the source can give, as fields the source sheet and the build read (capability): the whole world, for small scales.

## 2026-12-24

- `ref.context.antarctica.ice-shelves.ne10` rev 1: New (5.25.17, run 24 item 71). Fetched and read from the build workspace on 2026-12-24: 159 features, 163,651 bytes.
- `ref.context.world.historical.ohm-features` rev 2: Product named OpenHistoricalMap features (5.25.17, run 24 item 70); a street plan was credited as boundaries. Checked on Charleston as of 1900.
- `ref.context.world.urban.grump-extents` rev 2: Active (5.25.17, map build run 24, item 70). One file (usa, 0.6 MB) was downloaded with the person's token and read: it is an ESRI ASCII grid, not a GeoTIFF, with the values 1 and 2. The granule links carry no extension, which the search now accepts.
- `ref.statistic.us.storm-events.noaa` rev 3: Many years in one fetch (delivery.years, 5.25.17): the directory listing gives each year's file, rows are filtered as they are read, and a revised 2025 file is found by its year. Checked on 2026-12-24: 30 files, 1996 to 2025, 14,103 tornado rows in seven states.

## 2026-12-23

- `ref.boundary.us.cousub.tiger` rev 2: A state map takes its own state (5.25.16, run 23 item 67): variant_key names the state code, so a Massachusetts map no longer reads the Washington file of the main address.
- `ref.boundary.us.zcta.cb2020-500k` rev 2: Address corrected (5.25.16, run 23 item 67): the file is in the GENZ2020 folder; the GENZ2025 address answered 404.
- `ref.infrastructure.us.road.tiger-prisec` rev 2: A state map takes its own state (5.25.16, run 23 item 67): variant_key names the state code, so a map no longer reads the state of the main address.
- `ref.statistic.us.acs5.table` rev 2: Levels said in full (5.25.16, run 23 item 67): county subdivisions (towns), places, PUMAs and ZCTAs are fetched too, and each is paired with its boundary file.

## 2026-12-22

- `ref.boundary-derived.us.cbrs-pal.fcc` rev 3: The join note says how Connecticut joins: the auction's eight counties, not the nine planning regions of Census files from 2022 on.
- `ref.public-service.us.telecom.fcc-ecfs` rev 2: Paging (5.25.15, run 22 item 65): both requests take limit (25 unless given) and offset, so a whole docket can be read a page at a time. The text no longer says filings carry an address: none of the 820 filings of docket 17-258 does.
- `ref.terrain.uk.dem.os-terrain-50` rev 2: Active (5.25.15, run 22 item 64): the ASCII grid is read by os_terrain.py and is an elevation source by name.

## 2026-12-21

- `ref.context.world.building.microsoft` rev 2: A fetch route (5.25.14, run 21 item 61): the entry said "a file you bring" although the index and tiles are public; ref_fetch now reads the tiles for a box by quadkey.
- `ref.context.world.ground.overture` rev 2: Release 2026-11-18.0 pinned (5.25.14, run 21 item 63): the bucket no longer lists 2026-10-21.0 (it holds 2026-11-18.0 and 2026-12-16.0, read 2026-12-21), so every ground read was refused; 2026-11-18.0 is the release the other Overture entries pin, and its base theme lists land (64 files), water, land_cover, land_use, infrastructure and bathymetry.
- `ref.infrastructure.world.cell.opencellid` rev 5: The downloads page now takes the token in a form (POST; opencellid.org/downloads.php and docs.opencellid.org read 2026-12-21) and the file addresses answer with that page. The opencellid adapter (coverage_fetch) refuses a page saved as data and reads the region from the cell API instead (getInAreaSize, then getInArea 50 cells a request; 1,000 credits a day). ref_fetch sends this entry to coverage_fetch (5.25.14, run 21 item 62).
- `ref.statistic.world.population.worldpop` rev 3: Two folders (5.25.14, run 21 item 62): Kenya's file is in maxar_v1, not BSGM (the hub's directory listing read 2026-12-21: KEN/ken_ppp_2020_constrained.tif, 33 MB), so the BSGM address answered 404. delivery.folders lists both and the fetch tries them in turn.

## 2026-12-20

- `ref.infrastructure.world.road.overture` rev 1: Run 20 (issue 58-8): added so the roads need has a source a cloud workspace reads at city scale; window read verified for central Zürich.
- `ref.public-service.ch.transit.opentransportdata` rev 3: 5.25.13 (run 20, item 58): the GTFS permalink moved to the 2027 timetable (timetable-2027-gtfs2020): the 2026 feed's service ended 2026-12-17, so travel times after the December timetable change found no trips.

## 2026-12-19

- `ref.infrastructure.ca.license.ised-spectrum` rev 4: Fetched by ref_fetch (5.25.12, run 19 item 55): the site data extract zip is the download; the monthly file is rewritten in place, so no hash is pinned (delivery.rolling).
- `ref.public-service.us.weather.noaa-cdo` rev 4: Units and months (5.25.11, run 17 issue f): the daily request sends units=metric (degrees Celsius, millimetres; without it GHCN-Daily answers in tenths), and a monthly request reads the Global Summary of the Month (GSOM). The CDO v2 data endpoint documents units as standard or metric (no scaling without it) and limits monthly and annual data to ten years a request, other data to one year; the host does not resolve from the build session, so the first live answer confirms it.

## 2026-12-18

- `ref.context.world.building.overture` rev 4: Run day 18 (53-2): read for the map's window like the divisions entry (delivery.window, overture_io), not a file the person brings; release 2026-11-18.0, which overture_io read for Singapore's CBD on 2026-12-18 (3,747 footprints).

## 2026-12-17

- `ref.infrastructure.au.facility.national-public-toilet-map` rev 1: Added (5.25.9, run 17 item 51): the CKAN record read on 2026-12-17 (CC BY 3.0 AU, Department of Health, Disability and Ageing); the catalog search had missed it.

## 2026-12-16

- `ref.basemap-provider.os-maps` rev 5: Browser class allowed and print by acknowledgment (5.25.8, the 100 Item Map Build audit, item 16): OS Data Hub keys are used in web pages (OS's own examples), so a key the owner has restricted serves pages; a printed or static map is drawn once the person answers that their plan's terms allow it (license.acknowledgment), and stays refused without that answer.
- `ref.basemap-provider.thunderforest` rev 5: Browser class allowed (5.25.8, the 100 Item Map Build audit, items 18 and 21): Thunderforest keys are made to sit in a page's tile address (its own Leaflet and OpenLayers examples put the apikey in the URL), and the owner's key serves pages; a secret-class registration still never goes into a page.
- `ref.boundary.uk.admin.os-boundary-line` rev 2: Fetched by the OS Downloads route (byte ranges, continued across calls) instead of user-supplied; a map layer reads its window (5.25.7, run 16 item 48.1).
- `ref.boundary.uk.lad.ons` rev 2: Read through the shipped profile ons-geoportal (protocol arcgis): ref_fetch and a MapSpec layer route to it (5.25.7, run 16 item 48.8).
- `ref.infrastructure.uk.road.os-open-roads` rev 2: A fetch route (5.25.6, run 13, item 37): the OS Downloads API's list gives the GeoPackage zip's address, size and MD5; it is read by byte ranges into the project's folder over as many calls as it takes (about 1 GB, once), then read for the box. Was a file you bring.

## 2026-12-15

- `ref.basemap-provider.usgs-topo` rev 5: provider.getmap (5.25.2, run 15, i044.8): the no-bulk tile cap (6 tiles) held a print of a Phoenix valley hop to zoom 10, about 41 dpi on paper; the same map is now asked of the service's own WMS (USGSTopo MapServer WMSServer, layer 0, EPSG:3857) as one picture at the paper's size. When that request fails the capped tiles are still drawn, with a warning.
- `ref.infrastructure.us.tower.microwave` rev 3: A fetch route (5.25.2, run 15 item 44.1): the weekly file comes through ref_fetch (route fcc-uls), so the data server fetches it; before this the entry was user-supplied with no MCP route.

## 2026-12-14

- `ref.public-service.world.osm.ohsome` rev 2: v1 at api.ohsome.org was shut down on 2026-11-30 (a 301 to the v2 migration guide, run 14 item 40). Moved to v2 at api.heigit.org/ohsome-api/v2 with a HeiGIT key.
- `ref.public-service.world.transit.navitia` rev 2: Paid only: the freemium access was withdrawn (run 14, item 38 follow-up); free is false and avoid_when points to GTFS with the transit isochrone.

## 2026-12-10

- `ref.public-service.us.weather.nws-forecast` rev 2: Run day 10, item 29 (5.23.4): the forecast and hourly requests read one row per period (properties.periods).
- `ref.public-service.world.weather.open-meteo` rev 3: Run day 10, item 29 (5.23.4): a daily request (today's high and low in the local time zone); several places in one request now go in whole.

## 2026-12-09

- `ref.boundary.world.historical.basemaps` rev 2: One file a year (5.23.2, run day 9, item 26): delivery.url_template on raw.githubusercontent.com with variant_required (variant_key year), so a MapSpec layer names its year as source.variant (1500, bc323); without it the build fetched the repository page and read it as KML. world_1300 to world_1700 read on 2026-12-09.

## 2026-12-08

- `ref.basemap-provider.carto-positron` rev 9: Live check (5.23.1, item 63): the keyless addresses of rev 8 answer the 2,049-byte "API KEY REQUIRED" tile (SHA-256 69be4aec..., the reject hash above) for Positron (light_all), Voyager (rastertiles/voyager) and Dark Matter (dark_all), at zooms 0 and 9, on a, the bare host and the old fastly host, with and without a Referer; three web pages built with them drew the watermark over Costa Rica in Chromium. CARTO's plans JSON (dashboard.basemaps.carto.com/v1/plans, terms version 2026-09-29) says api_key.required true, "add ?key= to every basemaps.cartocdn.com URL", and keys registered before 23 September 2026 for commercial use worked as before until 30 November 2026. provider.keyless_url_template and keyless_style_paths are removed: a web page needs the person's browser-class key, and without one the page draws the bundled basemap (MAP-WEB-015) instead of the watermark. The vector style.json and tiles answered without a key on 2026-12-08, but the terms ask for the key on every address, so they are not used keyless either.
- `ref.context.uk.basemap.os-open-zoomstack` rev 2: Active (5.22.0, run day 6, item 16): a fetch route (the OS Downloads API, ranged and resumable across calls, MD5 checked) and a windowed read of one layer from the GeoPackage inside the zip (GDAL's zip reader, the layer's spatial index), so it is offered for UK maps.
- `ref.context.uk.basemap.os-open-zoomstack` rev 3: Checked live (5.23.1): the Downloads API lists the GeoPackage zip at 4,317.3 MB (2026-12 edition, MD5 given) and redirects to a signed address that answers byte ranges; the zip's central directory, read by ranges, holds one deflated OS_Open_Zoomstack.gpkg (12.6 GB). The read in the zip was checked on OS Open Names' zip of the same make (a 2.2 GB deflated GeoPackage: central Cambridge in 11 s); the 4.3 GB file itself was not downloaded from the cloud session.
- `ref.context.world.building.google` rev 2: A fetch route (5.22.0, run day 6, item 19): the v3 files by S2 level-4 cell under storage.googleapis.com/open-buildings-data/v3/polygons_s2_level_4_gzip/, the cells over a box computed by the plugin, read by byte ranges and cut to the box. Not checked live from the cloud session.
- `ref.context.world.building.google` rev 3: Checked live (5.23.1): the S2 level-4 cells the plugin computes for central Lagos (103) and Accra (0fd) exist at the documented address (HTTP 200, ranged reads answer 206), their first rows lie inside each cell and the columns are as listed; the cell sizes are now said (1.5 to 2.5 GB for West African cells), since a whole cell is read before its box is cut.
- `ref.gazetteer.uk.place.os-open-names` rev 2: A fetch route (5.22.0, run day 6, item 16): the OS Downloads API's list gives the GeoPackage zip's address, size and MD5; it is read by byte ranges into the project's folder over as many calls as it takes, then read for the box. Was a file you bring.
- `ref.gazetteer.world.place.geonames` rev 4: delivery.dtypes: population an integer, elevation, dem, latitude and longitude numbers (they were text: population sorted as words and a GeoJSON round trip blocked; run day 8, item 22).
- `ref.gazetteer.world.place.geonames-cities1000` rev 2: delivery.dtypes: population an integer, elevation, dem, latitude and longitude numbers (they were text: population sorted as words and a GeoJSON round trip blocked; run day 8, item 22) and state and metro scales (towns of 1,000 or more).
- `ref.gazetteer.world.place.wof` rev 3: A fetch route for every country (5.22.0, run day 3, item 7): the distribution's documented per-country address (whosonfirst-data-admin-<cc>-latest.db.bz2) by byte ranges over several calls, decompressed once; London and Phoenix were refused before. Not checked live from the cloud session (the host is not reachable there); the US, Canada and Mexico addresses were verified 2026-11-15.
- `ref.infrastructure.us-az.road.adot-functional-system` rev 2: Active (5.23.1, live check item 65): the item found on ArcGIS Online (5a0a654d9c9e496fae9ddb519b3b58b0, AZGeo organisation clPWQMwZfdWn4MQZ on services6.arcgis.com), its terms read (a disclaimer and release, no use restriction), the layer read (fields, 57,347 features, maxRecordCount 2000, WGS 84), source_add and source_test answered (5 rows, the seven columns with geometry), and a window fetched through the new shipped profile azgeo-agol.
- `ref.map-type.chart-symbols` rev 1: Active (5.23.0, the map-types spec T2): role charts (chart_symbols.py) in print, on both web engines (one SVG per feature, at most 500) and grown in the event video.
- `ref.map-type.coxcomb` rev 1: Active (5.23.0, the map-types spec T2): chart kind coxcomb; one value scale for every petal on the map.
- `ref.map-type.dasymetric` rev 1: Active (5.23.0, the map-types spec T7): the dasymetric op (dasymetric.py) and population_covered --mode dasymetric.
- `ref.map-type.firefly` rev 1: Active (5.23.0, the map-types spec T4): the firefly pack (ground dark, data colours lifted to a lightness floor, context desaturated 0.9) and the glow treatment (glow.py): radial gradients under points, fading passes under lines, inset passes in areas; MapLibre circle-blur and line-blur, Leaflet stacked paths, the event video. No SVG filter.
- `ref.map-type.flow-tree` rev 1: Active (5.23.0, the map-types spec T6c): the flow_tree op (flows.py), merged by bearing so it does not cross itself.
- `ref.map-type.interpolated-surface` rev 1: Active (5.23.0, the map-types spec T3): the interpolate op (interpolate.py), as bands or as a smooth surface (as: raster); no kriging (D3).
- `ref.map-type.isolines` rev 1: Active (5.23.0, the map-types spec T3): the interpolate op with as: lines (contour lines through the interpolated grid).
- `ref.map-type.isolines` rev 2: Recommended method rbf (a smooth surface) in place of linear: lines traced from the triangulation broke into jagged pieces and tight loops round single samples (cold read of the golden isolines). The op smooths the surface for lines, picks 4 to 7 levels, drops stubs, fills the bands between the lines lightly and labels the samples.
- `ref.map-type.network-flow` rev 1: Active (5.23.0, the map-types spec T6b): the flow_assign op (flows.py) on the network_distance graph, lines noded where they cross.
- `ref.map-type.radial-flow` rev 1: Active (5.23.0, the map-types spec T6a): flow_lines from one origin, straight (bend 0); a guide tile and the flow intent choose it.
- `ref.map-type.schematic` rev 1: Active (5.23.0, the map-types spec T8): the schematize op (schematic.py), intent schematic, the stations op added to the stops layer, "Not to scale" and the true-geography inset; the best layout ships with MAP-SCH-002 or 003 when it does not settle.
- `ref.map-type.space-time-cube` rev 1: Active (5.23.0, the map-types spec T9): the space_time_bins op (space_time.py), intent space-time-cube, the 3D page with the lit slice and the faint cube, the orbit video stepping the slices, print refused (MAP-STC-004) with the by-time sibling.
- `ref.map-type.time-bands` rev 1: Active (5.23.0, the map-types spec T3): a date or time value gives reached-by bands; the canvas cut into strips of different periods is not built.
- `ref.map-type.topographic` rev 1: Active (5.23.0, the map-types spec T11): relief, contours, water, roads and names as one recipe, so selection can choose it. The topographic style pack (D5) gives the survey-sheet colours (contour_ink and contour_index_ink tokens, a wood tint) and a bar border with coordinate ticks.
- `ref.map-type.typographic` rev 1: Active (5.23.0, the map-types spec T10): labels: {fit: area, size_by} (area_names.py): one name per area, as large as the area holds along its long axis, kept upright, checked inside the shape; size_by scales by square root.
- `ref.map-type.vector-field` rev 1: Active (5.23.0, the map-types spec T5): the vector_field op (vector_field.py) and the arrow symbol; three densities by zoom on the page.
- `ref.public-service.world.earthquake.usgs` rev 2: A service entry with the events and events_world requests (library_request), so the catalog is fetched through the plugin (run day 8, item 23); the query answered for 2025 on 2026-12-08.
- `ref.terrain.fr.dem.rge-alti` rev 2: Live check (5.23.1, item 68): the WMS-R capabilities list ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES in IGNF:WGS84G only. Asked for 1 m Lambert-93 cells near Paris, Tours and Annecy it repeated 68 to 79 percent of neighbouring cells (its pyramid is in degrees, about 3 m by 4.7 m there), and a 2 m window at Chamonix hillshaded with a dashed diagonal texture. RGEALTI-MNT_PYR-ZIP_FXX_LAMB93_WMS (Lambert-93, MinScaleDenominator 3571.43, the 1 m grid) repeated 5 to 10 percent, the same heights within 0.1 to 0.25 m on average. The address uses it for metropolitan France; whole-metre cells on a whole-cell origin (5.20.0) still apply.
- `ref.terrain.us.lidar.3dep-ept` rev 2: Active (5.23.1, live check item 65): lidar.py usgs --bbox=-111.94,33.42,-111.937,33.4225 --cell 2 read the resource index from GitHub and AZ_MaricopaPinal_1_2020 from the bucket (ept.json 200; plan 53 nodes, 2.47 M points, 19.8 MB; 394,307 ground points used, a 167 x 167 bare-earth grid at 2 m, 354 to 358 m, 2 percent filled). The licence is US Government Public Domain on the AWS Open Data registry entry.

## 2026-12-07

- `ref.statistic.world.population.gpw-v4-density` rev 2: Active (5.21.3, run day 7 of the 100 Item Map Build, item 20). From the person's computer, earthdata_fetch with the registered Earthdata token downloaded gpw-v4-population-density-rev11_2020_2pt5_min_tif.zip (22.3 MB) from data.earthdata.nasa.gov (hand-off to a CloudFront address, no token sent there); the GeoTIFF inside it drew the world density map. The access-denied answers reported on the forum did not occur.

## 2026-12-06

- `ref.public-service.us.energy.eia-opendata` rev 2: The plants request (5.21.2, run day 6, item 17): operating generators of one state and month with nameplate MW and coordinates (state=AZ, period=2026-08), one row per generator (several per plant; sum by plantid). The item's "EIA power plants" could not be fetched: the entry had only the state retail-price request. Built from the API documentation; not yet sent with a key (maintainer step).

## 2026-12-04

- `ref.map-type.cartogram-contiguous` rev 1: Active (5.21.0, the map-types spec T1): the cartogram op (cartogram.py). Area error (the share of the map in the wrong area) reported, with the areas furthest off; 25 passes at most.
- `ref.map-type.cartogram-dorling` rev 1: Active (5.21.0, the map-types spec T1): the cartogram op (cartogram.py). Mean move reported; a circle moved further than its own width is said (MAP-OPS-033).
- `ref.map-type.cartogram-noncontiguous` rev 1: Active (5.21.0, the map-types spec T1): the cartogram op (cartogram.py). Draw the true outlines beneath as a second layer (fill none, a thin neutral line).

## 2026-12-02

- `ref.basemap-provider.carto-positron` rev 9: Keyless public tiles for web pages (decided 2026-12-01, 100 Item Map Build run day 1, item 3): provider.keyless_url_template is CARTO's public raster address (a.basemaps.cartocdn.com/{light_all|dark_all|rastertiles/voyager}/{z}/{x}/{y}.png, the form CARTO's basemap-styles page and Leaflet's providers list give), credited "© OpenStreetMap contributors, © CARTO"; a browser-class key is still used when registered, a secret key stays host-side for print. style_aliases take positron, voyager and dark-matter. The keyless address was not fetched from the cloud workspace (CARTO is not reachable there).
- `ref.boundary.us.county.cb` rev 4: Scale tags narrowed to national and regional (1:20,000,000), so a state map ranks the 1:500,000 counties first and MAP-CART-012 warns when this one is drawn finer.
- `ref.boundary.world.country.geoboundaries` rev 4: ODbL accepted (decided 2026-12-01): an ODbL country is fetched, credited with the ODbL line and carried with the share-alike notice (MAP-LIC-016) like OSM. Tested with a mocked API record; no ODbL country was fetched live from the build environment.
- `ref.boundary.world.protected.wdpa` rev 3: Column labels (5.20.0, run day 1, items 1 and 3): delivery.column_labels names each column for a web page's popups (Designation (English), IUCN category), which printed the raw names before.
- `ref.infrastructure.us-az.road.adot-functional-system` rev 1: Draft (5.20.0, the roads theme's gap). Written from the item name; nothing about the layer was verified live. Active only after its terms are read and source_add and source_test succeed from the person's computer.
- `ref.public-service.world.wikidata` rev 2: A fetch route (5.20.0): delivery is a service read by wikidata_fetch (data server) and scripts/wikidata.py (cloud), with the host, User-Agent and caps declared here. Tested with mocked answers only; the endpoint was not reached from the build environment on this date.
- `ref.statistic.us.acs5.broadband` rev 2: A measure block (field, unit, the value derived) so gmap.py compose joins the table to its paired boundary as a choropleth.
- `ref.statistic.us.acs5.computers` rev 2: A measure block (field, unit, the value derived) so gmap.py compose joins the table to its paired boundary as a choropleth.
- `ref.statistic.us.acs5.median-income` rev 2: A measure block (field, unit, the value derived) so gmap.py compose joins the table to its paired boundary as a choropleth.
- `ref.statistic.us.broadband.fcc-bdc-summary` rev 4: A measure block (speed_100_20, keyed by geography_id) so gmap.py compose joins the summary to its paired boundary as a choropleth.
- `ref.terrain.us.lidar.3dep-ept` rev 1: Draft (5.20.0): the bucket address is the one a Tempe tower map read by hand on 2026-11-25; lidar.py usgs (index, hierarchy, nodes, ground+buildings) is tested with mocked answers only, not live from the build environment.

## 2026-12-01

- `ref.boundary.world.protected.wdpa` rev 2: A short credit form (5.18.0): license.attribution_short, printed only when the full citation will not fit the footer.
- `ref.statistic.world.population.ghsl` rev 2: A short credit form (5.18.0): license.attribution_short, printed only when the full citation will not fit the footer (the 100 Item Map Build, item 2: a 16:9 video frame blocked on it).

## 2026-11-29

- `ref.context.world.historical.ohm-features` rev 1: New (5.16.0): the same OHM Overpass host and licence as the boundary entry, read for a town's features with hist_fetch features=...; checked live on Pioneer Square, Seattle (buildings 1878-1889, the 1876-1889 shore, the street names of the 1880s).
- `ref.terrain.world.dem.copernicus-glo30` rev 2: The cap corrected (5.15.0): up to 16 tiles are read whole and a wider window, up to 400 tiles, as COG overviews; Terrarium only past 400. The entry had said 16, and a country-scale window was passed over for that reason.

## 2026-11-28

- `ref.boundary.us.protected.pad-us` rev 3: A parks preset (5.11.0, B6): source.preset parks keeps the parks and green space a person walks into, the filter a Seattle walk-to-park map wrote as its own step (1,045 parks in the Seattle box, 777 in the city).
- `ref.context.us.imagery.naip` rev 2: A window wider than 0.5 degrees reads the declared fallback, Sentinel-2 (a median of that summer), with MAP-TER-009 (5.11.0). A short credit form, source.short, for a footer the full line will not fit (J11).
- `ref.context.world.imagery.sentinel-2-l2a` rev 3: Short credit forms (5.11.0, J11): source.short and license.attribution_short, printed only when the full credit line will not fit the footer.

## 2026-11-27

- `ref.context.world.imagery.landsat-c2-l2` rev 2: Scenes in tiers (5.9.0): Landsat 7 after 31 May 2003 is read last, a pass of the next path within 16 days fills the edges, and the plan lists the candidates by satellite, path and row. The guidance on Landsat 7 now names summer 2012 as the one stretch it is the only choice (Landsat 5 to November 2011, Landsat 8 from April 2013). Checked from the build workspace on 2026-11-27: Planetary Computer lists platform landsat-7 and landsat:wrs_path 038 and 039 over Lake Mead for June 2012.
- `ref.context.world.imagery.landsat-c2-l2` rev 3: Water indexes (5.10.0): product ndwi (green and near infrared) and mndwi (green and short-wave infrared, asset swir16), drawn on the brand's diverging ramp about 0; the water op measures them per area. Checked from the build workspace on 2026-11-27: NDWI over Lake Mead for 3 to 11 July 2022 (Landsat 8 and 9, Planetary Computer) gave 273 km2 of water in the lake's region, against 266 km2 from a hand-built step.
- `ref.context.world.imagery.sentinel-2-l2a` rev 2: Water indexes (5.10.0): product ndwi and mndwi (B11, swir16, at 20 m read onto the 10 m grid), drawn on the brand's diverging ramp about 0.

## 2026-11-25

- `ref.boundary.uk.admin.os-boundary-line` rev 1: New (5.2.0, open data portals P2.6).
- `ref.boundary.us.congressional.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: the national file, 441 features, EPSG:4269, SHA-256 8e804518d333....
- `ref.boundary.us.puma.tiger2025` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 57 areas, EPSG:4269.
- `ref.boundary.us.school-elementary.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 103 districts, EPSG:4269.
- `ref.boundary.us.school-secondary.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 15 districts, EPSG:4269.
- `ref.boundary.us.school-unified.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 98 districts, EPSG:4269.
- `ref.boundary.us.state-legislative-lower.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 30 districts, EPSG:4269.
- `ref.boundary.us.state-legislative-upper.cb500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 30 districts, EPSG:4269.
- `ref.boundary.us.voting-district.cb2020-500k` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Arizona (04), 1,538 voting districts, EPSG:4269.
- `ref.boundary.world.admin.cod-ab` rev 1: New (5.2.0, open data portals P2.5). Verified from the build workspace on 2026-11-25: package_show answered for Kenya, Nigeria, Haiti and Ukraine (all CC BY-IGO, the standard <iso3>_admin_boundaries.geojson.zip) and Colombia (its own layout: refused with its files listed); the Kenya file (6,957,132 bytes) was fetched and admin 1 read (47 counties).
- `ref.boundary.world.admin.gadm41` rev 2: Fetched per country behind the licence pop-up (5.2.0, open data portals P2.7, decision D2): the Kenya GeoPackage answered 200 (47,509,504 bytes) on 2026-11-25 with layers ADM_ADM_0 to ADM_ADM_3, and its ADM_ADM_1 layer was read (47 counties). The entry stays restricted-license: the flags are opened for one person by the uses they acknowledge.
- `ref.boundary.world.disputed-areas.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 28 features, 49,928 bytes.
- `ref.boundary.world.disputed-lines.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 34 features, 22,000 bytes.
- `ref.boundary.world.division.overture` rev 3: Fetched for the map's window (5.4.0, open data portals P4.1 and P2.8): release 2026-11-18.0. Verified from the build workspace on 2026-11-25: Kenya's box (33.9,-4.7,41.9,5.1) read 2,405 areas of every level (161 MB in 37 requests, 25 s); subtype = 'region' AND country = 'KE' kept 50: 48 land areas (the 47 counties and the Elemi Triangle) and 2 maritime ones (Kwale and Lamu; add class = 'land' to leave those out).
- `ref.boundary.world.protected.wdpa` rev 1: New (5.2.0, open data portals P2.9). Verified from the build workspace on 2026-11-25: the service answered with layers WDPA_point_latest and WDPA_poly_latest (maxRecordCount 2000, paging), a count over Kenya's box answered 525 polygons, and a window in southern Kenya was fetched through the shipped profile and drawn.
- `ref.boundary.world.time-zones.ne10` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 120 features, 1,972,370 bytes.
- `ref.context.uk.basemap.os-open-zoomstack` rev 1: New (5.2.0, open data portals P2.6). Draft: the Downloads API lists the GeoPackage (4,301.5 MB) and the vector tiles (2,852.7 MB) on 2026-11-25; neither was downloaded or read, so it is not offered.
- `ref.context.uk.built-up.os-open-built-up-areas` rev 1: New (5.2.0, open data portals P2.6).
- `ref.context.uk.greenspace.os-open-greenspace` rev 1: New (5.2.0, open data portals P2.6).
- `ref.context.uk.rivers.os-open-rivers` rev 1: New (5.2.0, open data portals P2.6).
- `ref.context.us.hydrography.nhd` rev 1: New (5.4.0, open data portals P4.5). Verified from the build workspace on 2026-11-25: the products API listed 9 products over Gilbert (-111.9,33.2,-111.6,33.42); the four HU-8 subbasins whose boxes touch it were downloaded (73 MB, 9 s) and NHDFlowline read 495 features (440 from Middle Gila 15050100, 62 from Lower Salt 15060106, so one unit alone would have left part of the window empty); NHDWaterbody then read 125 from the kept files with no download.
- `ref.context.us.imagery.naip` rev 1: New (5.3.0, open data portals P3.3). Read from the build workspace on 2026-11-25: central Gilbert, Arizona, from the flight of 7 June 2025 (az_m_3311142_NE_12_060_20250607, 0.6 m), 2,400 by 2,149 cells of 1.6 m, 49.3 MB in 43 requests through Planetary Computer.
- `ref.context.us.watershed.wbd` rev 1: New (5.4.0, open data portals P4.5). Verified from the build workspace on 2026-11-25: the products API named region 15 (182 MB, published 2025-01-08) for the Gilbert window; downloaded once (12 s), WBDHU12 read 13 subwatersheds and WBDHU8 then read 2 (Middle Gila 15050100, Lower Salt 15060106) from the kept file.
- `ref.context.world.coastline.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25; the lakes and rivers of this tier are bundled, this layer is fetched when a map names it.
- `ref.context.world.forest.global-forest-change` rev 1: New (5.2.0, open data portals P2.9). Verified from the build workspace on 2026-11-25: byte-range requests answered 206 for the lossyear (97,673,117 bytes), treecover2000 (479,586,770), gain and datamask files of tile 10S_070W; a window across the 10 south line in Rondonia was read from two tiles through the generic reader.
- `ref.context.world.geographic-lines.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 6 features, 31,271 bytes.
- `ref.context.world.glaciers.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 377 features, 216,484 bytes.
- `ref.context.world.hazard.ndh-hotspots` rev 1: Draft (5.2.0, open data portals P2.4). Verified on 2026-11-25: the collection and its files are listed by the Common Metadata Repository with no key, and from the person's computer the fetch plan for one file named data.earthdata.nasa.gov as the only host the token goes to. No file was downloaded: a download needs the person's agreement to the plan, and an Earthdata forum thread reports access-denied answers for GPW files, so the entry is not offered until one download has succeeded. The copy on Harvard Dataverse asks for a guestbook form before each download, so it is not a route.
- `ref.context.world.imagery.landsat-c2-l2` rev 1: New (5.3.0, open data portals P3.3 and P3.4). Read from the build workspace on 2026-11-25: the Aral Sea in 1989 (five Landsat 4 and 5 scenes of 7 August to 2 September, 77.6 MB in 74 requests) and in 2024 (Landsat 8 and 9 scenes of 23 to 25 August), each 1,981 by 2,400 cells of 124 m, through Planetary Computer; the Earth Search route was refused as requester-pays both times.
- `ref.context.world.imagery.sentinel-2-l2a` rev 1: New (5.3.0, open data portals P3.3). Read from the build workspace on 2026-11-25: a true colour window of Lagos from scene S2A_31NEH_20240125_0_L2A (cloud 0.6 percent), 2,400 by 1,601 cells of 28 m from the 20 m overview, 54.5 MB in 47 requests through Earth Search.
- `ref.context.world.lakes.ne50` rev 1: Bundled payload built from the Natural Earth archive downloaded on 2026-11-25 (5.2.0, open data portals P2.2: the 1:50m ground tier).
- `ref.context.world.land.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25; the lakes and rivers of this tier are bundled, this layer is fetched when a map names it.
- `ref.context.world.landcover.esa-worldcover` rev 1: New (5.2.0, open data portals P2.1). Verified from the build workspace on 2026-11-25: HEAD of tile N06E003 answered 200 (123,693,004 bytes, Accept-Ranges bytes) and a window over Lagos was read by byte range through the generic COG reader (see the release note for the bytes and the classes found).
- `ref.context.world.marine-areas.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 118 features, 700,610 bytes.
- `ref.context.world.ocean.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25; the lakes and rivers of this tier are bundled, this layer is fetched when a map names it.
- `ref.context.world.playas.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 27 features, 29,749 bytes.
- `ref.context.world.reefs.ne10` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 1,043 features, 178,301 bytes.
- `ref.context.world.rivers.ne50` rev 1: Bundled payload built from the Natural Earth archive downloaded on 2026-11-25 (5.2.0, open data portals P2.2: the 1:50m ground tier).
- `ref.context.world.urban.grump-extents` rev 1: Draft (5.2.0, open data portals P2.4). Verified on 2026-11-25: the collection and its files are listed by the Common Metadata Repository with no key, and from the person's computer the fetch plan for one file named data.earthdata.nasa.gov as the only host the token goes to. No file was downloaded: a download needs the person's agreement to the plan, and an Earthdata forum thread reports access-denied answers for GPW files, so the entry is not offered until one download has succeeded. The copy on Harvard Dataverse asks for a guestbook form before each download, so it is not a route.
- `ref.gazetteer.uk.place.os-open-names` rev 1: New (5.2.0, open data portals P2.6).
- `ref.gazetteer.uk.postcode.os-code-point-open` rev 1: New (5.2.0, open data portals P2.6).
- `ref.gazetteer.us.address-range.tiger` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Maricopa County (04013), 216,396 segments with address ranges, EPSG:4269.
- `ref.gazetteer.world.place.foursquare-os` rev 1: New (5.4.0, open data portals P4.3; the treatment of exception E2: a Source Cooperative product enters as a library entry read directly). Verified from the build workspace on 2026-11-25: the bucket listing answered 200 with 81 files; the Nairobi window (36.65,-1.45,37.05,-1.15) read 35,394 places (30.7 MB in 159 requests, 131 s the first time, while the 81 footers were kept); Lagos then read 14,734 places in 4.3 s from the kept index; London read 243,655 (128 MB, 125 s).
- `ref.gazetteer.world.place.ne50` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 1,251 features, 553,649 bytes.
- `ref.gazetteer.world.place.overture` rev 3: Fetched for the map's window (5.4.0, open data portals P4.1 and P2.8): release 2026-11-18.0 (16 files, 11.9 GB). Read from the build workspace on 2026-11-25: the box around Kenya gave 105,540 places (99,367 in Kenya) from 7 row groups of 2 files, 70.4 MB in 56 requests, 24 seconds with every footer read for the first time.
- `ref.infrastructure.uk.road.os-open-roads` rev 1: New (5.2.0, open data portals P2.6).
- `ref.infrastructure.us.road.tiger-all` rev 1: New (5.2.0, open data portals P2.3). Fetched and read from the build workspace on 2026-11-25: Maricopa County (04013), 123,711 road segments, EPSG:4269.
- `ref.infrastructure.us.structure.nsd` rev 1: New (5.4.0, open data portals P4.5). Verified from the build workspace on 2026-11-25: for a Providence window (-71.5,41.75,-71.42,41.82) the products API named the Rhode Island file (published 2026-02-27; the catalog said 84.8 MB and the file is 80.9 MB, so the kept copy is checked against what was downloaded); Struct_Point read 108 structures, 47 of them education (ftype 730). A window that meets Massachusetts reads both states. Drawn through the road over Gilbert (Arizona, 611 MB) as schools.
- `ref.infrastructure.world.airport.ne10` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 893 features, 290,778 bytes.
- `ref.infrastructure.world.osm.geofabrik` rev 3: Fetched and read by the plugin (5.4.0, open data portals P4.4). Verified in two halves on 2026-11-25. From the user's computer (the Cowork sandbox): the region index answered 200 (522,918 bytes, 554 regions, 1.5 s); delaware-latest.osm.pbf handed off (307) to delaware-261124.osm.pbf and downloaded (22,290,527 bytes, 19.7 s); liechtenstein likewise (3,527,490 bytes). In the build workspace, on those same files: the primary, trunk and motorway roads of all Delaware (a box of 1.2 square degrees, more than Overpass is asked for) read as 6,479 lines (1,853 km) in 2 s; every building, 113,246 polygons, in 10 s from the kept file; schools, hospitals, pillar hydrants and railways by four tag sets; and a map of the state's main roads was built through the build from the kept extract (source.extract: us/delaware), credited to Geofabrik and OpenStreetMap. Not run as one piece inside the installed plugin: the cloud workspace cannot reach download.geofabrik.de, and the sandbox on the computer had no room to install the readers.
- `ref.infrastructure.world.port.ne10` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 1,081 features, 51,824 bytes.
- `ref.infrastructure.world.rail.ne10` rev 1: New (5.2.0, open data portals P2.2). Fetched and read from the build workspace on 2026-11-25: 25,413 features, 15,116,579 bytes.
- `ref.public-service.uk.mapping.os-ngd-features` rev 1: Draft (5.2.0, open data portals P2.6, exception E3). Verified on 2026-11-25: the collections list answered with no key (94 collections) and an items request without a key answered 401. No request was made with a key: it is the person's to make, and it works only when the NGD API is in their OS Data Hub project. Not offered until one items request has succeeded.
- `ref.statistic.world.population.gpw-v4-count` rev 1: Draft (5.2.0, open data portals P2.4). Verified on 2026-11-25: the collection and its files are listed by the Common Metadata Repository with no key, and from the person's computer the fetch plan for one file named data.earthdata.nasa.gov as the only host the token goes to. No file was downloaded: a download needs the person's agreement to the plan, and an Earthdata forum thread reports access-denied answers for GPW files, so the entry is not offered until one download has succeeded. The copy on Harvard Dataverse asks for a guestbook form before each download, so it is not a route.
- `ref.statistic.world.population.gpw-v4-density` rev 1: Draft (5.2.0, open data portals P2.4). Verified on 2026-11-25: the collection and its files are listed by the Common Metadata Repository with no key, and from the person's computer the fetch plan for one file named data.earthdata.nasa.gov as the only host the token goes to. No file was downloaded: a download needs the person's agreement to the plan, and an Earthdata forum thread reports access-denied answers for GPW files, so the entry is not offered until one download has succeeded. The copy on Harvard Dataverse asks for a guestbook form before each download, so it is not a route.
- `ref.terrain.uk.dem.os-terrain-50` rev 1: New (5.2.0, open data portals P2.6). Draft: the Downloads API lists the ASCII grid (161.7 MB) on 2026-11-25; it was not read, so it is not offered.
- `ref.terrain.us.dem.3dep-1m` rev 1: New (5.4.0, open data portals P4.5). Verified from the build workspace on 2026-11-25: the products API answered 200 in under a second with two tiles of project AZ_MaricopaPinal_2020_B20 over Gilbert (-111.80,33.30,-111.72,33.34); the window was read from both by byte range (45 MB in 37 requests, 28 s; one cell in three, from the overviews) as float32 in EPSG:26912, 372 to 399 m, and drawn through the road under the canals.
- `ref.terrain.world.relief.ne50-hypsometric` rev 1: New (5.3.0, open data portals P2.2, held back from 5.2.0 until three-band drawing). Fetched from the build workspace on 2026-11-25 (102,197,904 bytes; HYP_50M_SR_W.tif, 10,800 x 5,400, three bands) and drawn as a colour picture under a map of the Mediterranean.
- `ref.terrain.world.relief.ne50-shaded` rev 1: New (5.2.0, open data portals P2.2). Fetched from the build workspace on 2026-11-25 (11,380,369 bytes; SR_50M.tif, 10,800 x 5,400, one band) and read as a raster layer. The coloured hypsometric tint is ref.terrain.world.relief.ne50-hypsometric (5.3.0).

## 2026-11-24

- `ref.infrastructure.world.cell.opencellid` rev 4: 4.1.0: delivery.geometry_columns names the lon and lat columns, so a downloaded MCC file reads as points without the person naming them.

## 2026-11-23

- `ref.boundary.world.country.ne10` rev 1: 3.7.0: Natural Earth admin-0 at 1:10m, fetched once into the library cache (4.7 MB zip, sha256 checked), read for source.detail 10m.
- `ref.boundary.world.country.ne50` rev 1: Bundled payload built and verified (M1).
- `ref.infrastructure.world.submarine-cable.telegeography` rev 3: Fetched (3.7.0): the public cable-geo.json (756 KB) and landing-point-geo.json (362 KB) answered HTTP 200 on 2026-11-23; delivery.mode fetch with delivery.files {cable, landing}. The licence pop-up still runs before the first fetch or map (licence_ack), so the rights question stays the person's.

## 2026-11-22

- `ref.infrastructure.world.cell.opencellid` rev 3: 3.6.0: check --probe tests the token on the cell API (getInArea, one cell, key=), so the twice-a-day downloads are not spent; 401 "API Key not known" for a made-up token on 2026-11-22.
- `ref.public-service.ca-bc.transit.translink` rev 3: Fetched by the plugin (3.5.0): the static GTFS (keyless) and GTFS-realtime positions, trip updates and alerts with cred:translink (query apikey); 403 without a key and with a made-up key on 2026-11-22.
- `ref.public-service.ca-on.transit.octranspo` rev 3: Fetched by the plugin (3.5.0): GTFS-realtime positions and trip updates with cred:octranspo (header Ocp-Apim-Subscription-Key, named by the gateway); 401 without a key and with a made-up key on 2026-11-22.
- `ref.public-service.dk.mapping.dataforsyningen` rev 2: 3.6.0: check --probe sends one 64 x 64 GetMap of Copenhagen (GetCapabilities answers with any token); a made-up token answered 403 on 2026-11-22.
- `ref.public-service.es.weather.aemet` rev 3: 3.6.0: fetched by the plugin: observations and the station inventory through library_request, following the datos address; check --probe asks for the inventory; 401 for a made-up key on 2026-11-22.
- `ref.public-service.fr.weather.meteo-france` rev 2: 3.5.0: add also accepts meteofrance and registers it as cred:meteo-france.
- `ref.public-service.se.mapping.lantmateriet` rev 2: 3.6.0: check --probe sends HEAD for one elevation tile on dl1 with the Geotorget login (the file is not downloaded); 401 without a login and with a made-up one on 2026-11-22.
- `ref.public-service.uk.coverage.ofcom-api` rev 2: 3.5.0: add also accepts ofcom and registers it as cred:ofcom-mobile.
- `ref.public-service.uk.transit.tfl` rev 2: 3.5.0: the optional app_key as cred:tfl (query app_key), used when registered and left out when not; a made-up key answered 429 "Invalid app_key is provided." on 2026-11-22.
- `ref.public-service.uk.weather.metoffice-datahub` rev 3: Fetched by the plugin (3.5.0): the site-specific hourly, three-hourly and daily point forecasts through library_request with cred:metoffice-datahub (header apikey); 401 without a key and with a made-up key on 2026-11-22.
- `ref.public-service.us-wa.transit.onebusaway-pugetsound` rev 1: Added (3.5.0): the key the owner registered by hand as pugetsound-oba (host api.pugetsound.onebusaway.org, query key) now has its entry; 401 "permission denied" without a key and with a made-up one on 2026-11-22.
- `ref.public-service.us.telecom.fcc-ecfs` rev 1: Added (3.5.0): the key the owner registered by hand as fcc-ecfs (host publicapi.fcc.gov) now has its entry; 403 API_KEY_MISSING without a key and API_KEY_INVALID with a made-up one on 2026-11-22.
- `ref.public-service.world.router.ors` rev 3: 3.6.0: check --probe sends one short GET directions request in Phoenix with the key in the Authorization header; 401 "Authorization field missing" without a key and 403 with a made-up one on 2026-11-22.
- `ref.public-service.world.weather.visual-crossing` rev 3: Fetched by the plugin (3.5.0): current conditions and daily values by place through library_request with cred:visual-crossing (query key); 401 for a made-up key on 2026-11-22.

## 2026-11-21

- `ref.map-type.what-if-walk` rev 1: Active (3.4.0): the walk-to-water what-if (fountains only 49% of street length 10+ min away, with restaurants 10%) as a map type.
- `ref.public-service.ca-qc.transit.stm` rev 2: 3.2.0: the GTFS address (gtfs_stm.zip, redirected to the current file, 69 MB on 2026-11-21) is fetched by library_request and kept as the zip that map-create reads.
- `ref.public-service.ch.transit.opentransportdata` rev 2: 3.3.0: OJP 2.0 stops (LocationInformationRequest by name or box) and trips (TripRequest with leg tracks) through library_request, the XML built and read by ojp.py and sent as a declared POST; the GTFS permalink fetched as a file (request=gtfs). OJP answered 403 without a token; checked with a token on the person's computer.
- `ref.public-service.fi.transit.digitransit` rev 3: 3.2.0: the GraphQL routing endpoints /routing/v2/finland/gtfs/v1 and /routing/v2/hsl/gtfs/v1 answered 401 "missing subscription key" to a POST without a key on 2026-11-21 (so the path is right); stops by box through library_request.
- `ref.public-service.nl.weather.knmi` rev 3: 3.2.0: the file list and a file's temporary download address through library_request (dataset Actuele10mindataKNMIstations version 2 by default); 401 Authorization field missing without a key on 2026-11-21.
- `ref.public-service.nl.weather.knmi` rev 4: 3.3.0: the 10-minute station data moved to the dataset 10-minute-in-situ-meteorological-observations version 1.0 (files every 10 minutes on 2026-11-21; Actuele10mindataKNMIstations version 2 stopped on 2025-10-02); request=file follows the temporaryDownloadUrl (S3 in eu-west-1, no key) and reads the netCDF into 70 station points with every reading.
- `ref.public-service.no.transit.entur` rev 2: 3.2.0: stops in a box through library_request (a declared GraphQL POST with ET-Client-Name); 117 stop places answered over central Oslo on 2026-11-21.
- `ref.public-service.no.transit.entur` rev 3: 3.3.0: the national GTFS (rb_norway-aggregated-gtfs.zip, 556 MB on 2026-11-21) is fetched by library_request request=gtfs-norway, written to disk as it arrives (at most 900 MB).
- `ref.public-service.world.earth-observation.nasa-earthdata` rev 1: Added (3.2.0): one Earthdata token for CMR and every DAAC (cred:earthdata, a family of hosts), the signed S3 hand-off followed without the token; CMR's 401 for a made-up token and LP DAAC's 302 to the sign-in page seen on 2026-11-21; LAADS's token page and the ESDIS data use guidance read.
- `ref.public-service.world.hazard.nasa-firms` rev 4: 3.2.1: with your key on 2026-11-21, VIIRS NOAA-20 answered 2,048 detections over the lower 48 for two days while VIIRS S-NPP answered none; the sample uses NOAA-20.
- `ref.public-service.world.osm.ohsome` rev 1: Active: used live for an Antakya mapping-history video from both machines (ohsome 1.10.4): contributions/geometry, elementsFullHistory/geometry, users/count and elements/count answered; elements/geometry and elements/centroid answered 403.
- `ref.public-service.world.osm.overpass` rev 3: Fetched by the plugin (3.4.0): the delivery is a service through osm_fetch, with the mirrors and what was seen of each on 2026-11-21 (only overpass-api.de answered from the person's computer; the public instance answered 502 at capacity on most first tries).
- `ref.public-service.world.platform.carto` rev 3: 3.2.0: the connections list and the SQL API query (a SELECT on one of the person's connections) are sent by library_request with the bearer token; without one the API answered 401 Authentication failed on 2026-11-21.
- `ref.public-service.world.platform.carto` rev 4: 3.2.1: the sample is one SQL SELECT on carto_dw, which answered with your token on 2026-11-21; the connections list answered 403 because that token is scoped to the exports, lds, maps and sql APIs.
- `ref.public-service.world.street-imagery.mapillary` rev 6: 3.2.1: a 0.5 km box in downtown Phoenix answered 1,677 images with your key on 2026-11-21; a 2 km box answered HTTP 500; the sample is the small box and avoid_when says so.
- `ref.statistic.world.night-lights.black-marble` rev 1: Added (3.2.0): CMR lists VNP46A4 v2 granules by box and year (2026-11-21); the tile download goes with the Earthdata token from LAADS's cloud archive.
- `ref.terrain.world.dem.nasadem` rev 1: Added (3.2.0): CMR lists the collection and its tiles keylessly; the tile download goes with the Earthdata token and hands off to a signed S3 address (2026-11-21).

## 2026-11-20

- `ref.basemap-provider.geoportail-fr` rev 1: Added (3.1.0, library P3): one Plan IGN v2 tile answered 200 on 2026-11-20; Licence Ouverte 2.0.
- `ref.basemap-provider.here` rev 1: Added (3.1.0, library P3): the plans page and the required copyright notice read on 2026-11-20; a wrong key answered 401.
- `ref.basemap-provider.jawg` rev 1: Added (3.1.0, library P3): pricing and terms read on 2026-11-20 (25,000 map views a month, internal and non-commercial on Basic, attribution always visible); the tile host answered 403 to a wrong token.
- `ref.basemap-provider.tomtom` rev 1: Added (3.1.0, library P3): pricing and the tile documentation read on 2026-11-20; a wrong key answered 401. The copyrights page did not load: '© TomTom' is the recorded minimum.
- `ref.boundary.fr.department.ign-adminexpress` rev 1: Added (3.1.0, IGN, a source the 2026-11-07 dive did not reach): the WFS answered 101 departments as GeoJSON on 2026-11-20.
- `ref.boundary.fr.region.ign-adminexpress` rev 1: Added (3.1.0, IGN, a source the 2026-11-07 dive did not reach): the WFS answered 18 regions as GeoJSON on 2026-11-20.
- `ref.boundary.uk.lad.ons` rev 1: Added (3.1.0): the layer read on 2026-11-20 (fields LAD24CD, LAD24NM); the ONS licence page's wording.
- `ref.boundary.us.protected.usfs-forests` rev 1: Added (3.1.0, gap analysis): the layer and a full GeoJSON query read on 2026-11-20 (112 forests).
- `ref.gazetteer.world.address.openaddresses` rev 1: Added (3.1.0, gap analysis): the keyless listing and the 403 on a download without a login seen on 2026-11-20.
- `ref.gazetteer.world.place.geonames-cities1000` rev 1: Added (3.1.0, G-08): cities1000.zip downloaded from the person's computer (11,101,525 bytes, 172,046 places, SHA-256 recorded); Sandpoint (7,835) and Moscow, Idaho (25,060) are in it. CC BY 4.0 as for cities15000.
- `ref.infrastructure.world.cell.opencellid` rev 2: Fetched by the opencellid adapter (3.1.0) with the person's token: per-MCC files, two downloads a token a day.
- `ref.map-type.carrier-choice-h3` rev 1: Active (2.6.0, H-13): a carrier-count hexagon map as a recipe; the Washington roll-up matches the worked example (24,923 / 8,071 / 4,197 / 461).
- `ref.public-service.ch.transit.opentransportdata` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the GTFS permalink and OJP's answer without a token read on 2026-11-20; terms from the opendata.swiss record.
- `ref.public-service.cz.weather.chmi` rev 1: Added (3.1.0, library P3): the endpoint answered 200 without a key from the person's computer on 2026-11-20; ČHMÚ publishes its open data under CC BY 4.0 (open data portal, 2026-11-20).
- `ref.public-service.de.weather.dwd` rev 1: Added (3.1.0, library P3): the endpoint answered 200 without a key from the person's computer on 2026-11-20; DWD's open data are CC BY 4.0 with the source named (DWD's Nutzungsbedingungen).
- `ref.public-service.dk.mapping.dataforsyningen` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the token behaviour and DAWA's 410 seen on 2026-11-20; the free-data terms read.
- `ref.public-service.dk.weather.dmi` rev 1: Added (3.1.0, library P3): the endpoint answered 200 without a key from the person's computer on 2026-11-20; DMI's open data are CC BY 4.0 with DMI named as the source.
- `ref.public-service.fi.mapping.nls` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): base URL, key methods and the CC BY 4.0 wording read on 2026-11-20; 401 without a key, 403 with a wrong one.
- `ref.public-service.fi.weather.fmi` rev 1: Added (3.1.0, library P3): the endpoint answered 200 without a key from the person's computer on 2026-11-20; FMI's open data are CC BY 4.0.
- `ref.public-service.fr.weather.meteo-france` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the gateway's answer without a token read on 2026-11-20 (401, Bearer); the portal's quota not read.
- `ref.public-service.no.transit.entur` rev 1: Added (3.1.0, library P3): a GraphQL query and the GTFS HEAD answered on 2026-11-20 without a key.
- `ref.public-service.se.mapping.lantmateriet` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the STAC catalogue, its collections and a 401 on a data asset seen on 2026-11-20.
- `ref.public-service.se.weather.smhi` rev 1: Added (3.1.0, library P3): the endpoint answered 200 without a key from the person's computer on 2026-11-20; SMHI's open data are CC BY 4.0 (since 2021, SMHI's open data terms).
- `ref.public-service.uk.coverage.ofcom-api` rev 1: Added (3.1.0): endpoint, header and plans from the API documentation and Ofcom's FOI answer, read 2026-11-20.
- `ref.public-service.world.transit.navitia` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the token methods read in the documentation and the 401 without one seen on 2026-11-20.
- `ref.public-service.world.weather.weatherapi` rev 1: Added (3.1.0, library P3): terms and pricing read on 2026-11-20; a wrong key answered 401.
- `ref.statistic.au.coverage.accc-mobile` rev 1: Added (3.1.0, G-12): the package listed and one KML read on 2026-11-20; CC BY 2.5 Australia from the record.
- `ref.statistic.ca.coverage.wireless-data-network` rev 1: Added (3.1.0, G-12): the service layer read on 2026-11-20 (fields Speed, Year); OGL-Canada from the open.canada.ca record.
- `ref.statistic.de.coverage.bnetza-mobile` rev 1: Added (3.1.0, G-12): the June 2026 zip downloaded and read from the person's computer on 2026-11-20 (106,439,749 bytes); columns and grid from its readme.
- `ref.statistic.fr.coverage.arcep-mobile` rev 1: Added (3.1.0, G-12): the bucket listed and one file (974, Orange, 4G data) read on 2026-11-20; licence from the data.gouv.fr record.
- `ref.statistic.uk.coverage.ofcom-connected-nations` rev 1: Added (3.1.0, G-12): the column scheme from Ofcom's 'About this data' notes; the ONS boundary service read 2026-11-20; Ofcom's site answered a browser check to a script, so the file is user-supplied.
- `ref.statistic.us.climate.noaa-normals` rev 1: Added (3.1.0, gap analysis): the inventory and Seattle-Tacoma's monthly CSV read on 2026-11-20.
- `ref.statistic.us.coverage.fcc-bdc-mobile-h3` rev 1: Active (2.6.0, H-11): the Washington and Idaho files read through the fcc-bdc-mobile adapter; columns confirmed against the 2026-06-30 filing (bdc_53_*_5GNR_35_3_mobile_broadband_h3_*.gpkg).
- `ref.statistic.world.population.hrsl` rev 1: Added (3.1.0, gap analysis): the VRT read on 2026-11-20; raster_fetch.py reads its window.
- `ref.statistic.world.population.kontur` rev 1: Added (3.1.0, gap analysis): the HDX records (cc-by) and two country files read on 2026-11-20; the Liechtenstein file read whole (207 cells, 45,500 people).
- `ref.statistic.world.speed.ookla` rev 3: Fetched by the ookla-open-data adapter (3.1.0); 2025 Q4 is the newest quarter listed on 2026-11-20. Still internal use only.
- `ref.terrain.antarctica.dem.rema` rev 1: Added (3.1.0, T-08): the bucket listing and one STAC item read on 2026-11-20 (licence CC-BY-4.0 in the item); the tile grid worked out from it.
- `ref.terrain.arctic.dem.arcticdem` rev 1: Added (3.1.0, T-08): the bucket listing and one STAC item read on 2026-11-20 (licence CC-BY-4.0 in the item); the tile grid worked out from it.
- `ref.terrain.au.dem.ga-lidar-5m` rev 1: Added (3.1.0, T-08): GetCapabilities and one GetCoverage answered on 2026-11-20; CC BY 4.0 from the GA catalogue record.
- `ref.terrain.be-vlg.dem.dhmv` rev 1: Added (3.1.0, library P3): GetCapabilities and a WCS 1.0.0 GetCoverage answered on 2026-11-20; compared with the lidar tile gridded by lidar.py, the median difference was 4 cm.
- `ref.terrain.be-vlg.lidar.dhmv-openlidar` rev 1: Added (3.1.0, library P3, with the LAS/LAZ reader lidar.py): the WFS tile index and one tile download read on 2026-11-20.
- `ref.terrain.ca.dem.mrdem` rev 1: Added (3.1.0, T-08): the COG answered HEAD 200 from the person's computer on 2026-11-20 (83,854,027,098 bytes); licence from the open.canada.ca record.
- `ref.terrain.fr.dem.rge-alti` rev 1: Added (3.1.0, T-08): one GetMap as raw floats answered on 2026-11-20; Licence Ouverte 2.0 since IGN's open data of 2021.
- `ref.terrain.jp.dem.gsi` rev 1: Added (3.1.0, T-08): one tile answered 200 on 2026-11-20; the decoding rule from GSI's tile documentation.
- `ref.terrain.se.dem.lantmateriet-mhm` rev 1: Added (3.1.0, a source the 2026-11-07 dive did not reach): the STAC collection and items read on 2026-11-20 (CC-BY-4.0); the files need the Geotorget login.
- `ref.terrain.world.bathymetry.gebco` rev 1: Added (3.1.0, T-08): the COG listed on Source Cooperative (3.06 GB) on 2026-11-20.

## 2026-11-19

- `ref.map-type.density-surface` rev 3: 2.1.0: cap (one location counted at most N times, MAP-OPS-014 when one holds over 2 percent), scale (linear, sqrt, log, quantile), peak, within and outside (keep to the land), by (one surface per period on shared band edges).

## 2026-11-18

- `ref.basemap-provider.carto-positron` rev 7: Vector styles recorded: style.json URL pattern gl/{style}/style.json?key= for positron-gl-style, dark-matter-gl-style and voyager-gl-style (carto.com/basemaps read 2026-11-18; Voyager and Positron URLs shown on the page, Dark Matter by the same pattern). Data only: the tile registry and web map do not use vector styles yet.
- `ref.basemap-provider.nasa-gibs` rev 3: provider.getmap (1.19.0): a print basemap held down by the no-bulk tile cap is fetched as one WMS GetMap picture of the window at the print size (one request for one map), the layer and day read from the resolved tile address. A night-lights map used this WMS (epsg3857, VIIRS_Black_Marble) as a raster service picture at full resolution.
- `ref.gazetteer.us.landform.gnis` rev 1: New (1.19.0): the geonames service read on 2026-11-18 (14 layers; layer 5 Landforms, MultiPoint, 10 fields, maxRecordCount 2000; copyright "Data Refreshed October, 2026"). A Grand Canyon map used it for its temples and points.
- `ref.map-type.dot-density` rev 3: The recipe writes symbol.color (1.19.0): with fill the dots fell back to the default colour. Points now read either.
- `ref.public-service.world.platform.carto` rev 1: Draft: the API reference read (bearer token, regional hosts, GET /v3/connections, 429 on rate limit). The rejection status for a wrong token, the terms of service and plan limits are not confirmed; the probe has not been run against a live token.
- `ref.public-service.world.platform.carto` rev 2: Active (1.21.1): the terms located (carto.com/legal points to the Platform Terms & Conditions; the text itself could not be read), the licence kept at its most restrictive (no redistribution, no commercial use claimed); the rate-limit page read (per IP, 429).

## 2026-11-15

- `ref.basemap-provider.os-maps` rev 4: Active (1.17.0): the rate-limiting policy (600 a minute live, 50 in development), the layers page (OpenData zooms 7 to 16, Premium 17 to 20 in EPSG:3857) and the branding statement with its year read from docs.os.uk and OS's branding repository; the plan page itself still needs JavaScript.
- `ref.boundary-derived.us.cbrs-pal.fcc` rev 2: Active (1.17.0): the static file answers at its /download address (results_by_license.zip, 153 KB, SHA-256 recorded): 20,625 licences, 3,220 counties, 228 bidders. The join note corrected: the file has no FIPS column; county_fips is derived from the licence id (delivery.derive, new).
- `ref.boundary.ca.census-division.statcan2021` rev 2: Active (1.17.0) through Statistics Canada's ArcGIS service (geo.statcan.gc.ca, layer 4): 293 features fetched in 6 page(s) of 50 with the server generalizing to 50 m (service_query.py --generalize-m, new); the www12 downloads still refuse automated requests from both networks.
- `ref.boundary.ca.csd.statcan2021` rev 2: Active (1.17.0) through Statistics Canada's ArcGIS service (geo.statcan.gc.ca, layer 9): 5161 features fetched in 3 page(s) of 2000 with the server generalizing to 50 m (service_query.py --generalize-m, new); the www12 downloads still refuse automated requests from both networks.
- `ref.boundary.ca.province.statcan2021` rev 2: Active (1.17.0) through Statistics Canada's ArcGIS service (geo.statcan.gc.ca, layer 0): 13 features fetched in 7 page(s) of 2 with the server generalizing to 50 m (service_query.py --generalize-m, new); the www12 downloads still refuse automated requests from both networks.
- `ref.boundary.mx.municipio.inegi2023` rev 2: Active (1.17.0): www.inegi.org.mx answers from the build session and the owner's computer. The 3.2 GB archive's directory was read by byte ranges: mg_2023_integrado.zip (277 MB, stored) holds 00mun; 2475 municipios read (46.6 MB fetched, CRC-32 checked, EPSG:6372). The free-use terms read.
- `ref.boundary.mx.state.inegi2023` rev 2: Active (1.17.0): www.inegi.org.mx answers from the build session and the owner's computer. The 3.2 GB archive's directory was read by byte ranges: mg_2023_integrado.zip (277 MB, stored) holds 00ent; 32 estados read (12.4 MB fetched, CRC-32 checked, EPSG:6372). The free-use terms read.
- `ref.boundary.us.protected.pad-us` rev 2: Active (1.17.0) through the USGS GAP ArcGIS service (Manager_Type_PADUS, PAD-US 4.1, 655,335 polygons): a Phoenix-area box fetched 1,149 polygons in 2 pages with the full attribute set. The ScienceBase geodatabase (1.6 GB) is named for a full-detail copy.
- `ref.boundary.world.country.ne110` rev 2: distinct_from names the two historical world entries (1.16.0): this is today's countries, they are past polities.
- `ref.boundary.world.historical.awmc` rev 1: New (1.16.0): the licence read in the README; the Cultural-Data file list read through github_fetch (a sparse clone).
- `ref.boundary.world.historical.basemaps` rev 1: New (1.16.0): licence and README read; the 56 files of geojson/ listed through github_fetch (a sparse clone), world_200 read over raw.
- `ref.context.world.building.overture` rev 3: The read route is overture_io.py (anonymous HTTPS, bbox overlap); the inside-the-window filter this note used to show is replaced (1.16.0).
- `ref.gazetteer.world.place.wof` rev 2: Active (1.17.0): data.geocode.earth answers for the US, Canada and Mexico databases (dated 2025-10-30); the Canada database read with the new wof-sqlite layout: 13 regions, 359 counties, localities by box. The licence corrected to what LICENSE.md says (a required link, the structure CC0, per-source terms), not CC BY 4.0 for the whole.
- `ref.infrastructure.us.energy.substations` rev 2: Active (1.17.0) from OpenStreetMap: the HIFLD layer is not re-hosted on the GeoPlatform (its transmission lines and power plants are) and no federal copy is published. A Phoenix-area Overpass query from the owner's computer returned 328 substations, 323 with voltage and 210 with an operator (Salt River Project 118, Arizona Public Service 86).
- `ref.infrastructure.us.tower.land-mobile` rev 2: Active (1.17.0): data.fcc.gov answers (l_LMcomm.zip, 78 MB); its LO and HD tables, 6.4 MB read by byte ranges and through fcc_uls.locations: 415 active land mobile commercial locations in Arizona. The HIFLD route is dropped.
- `ref.infrastructure.us.tower.microwave` rev 2: Active (1.17.0): data.fcc.gov answers (l_micro.zip, 200 MB); its LO and HD tables, 38 MB read by byte ranges and through fcc_uls.locations: 5,601 active microwave locations in Arizona (CF 1,924, MG 1,853, MW 1,228, PF 201). The HIFLD route is dropped.
- `ref.map-type.density-surface` rev 2: Active (1.17.0): the density_surface op (thematic.py) builds a kernel density grid (scipy's Gaussian filter, or numpy) and cuts it into bands with matplotlib's filled contours; MAP-OPS-012 says it shows pattern, not values. Gallery: density-surface.yaml.
- `ref.map-type.dot-density` rev 2: Active (1.17.0): the dot_density op (thematic.py) places one dot per `per` units at random inside each polygon (stochastic rounding, seeded) and the points layer draws them; MAP-OPS-011 says the dots are not locations. Gallery: dot-density.yaml.
- `ref.map-type.flow-line` rev 2: Active (1.17.0): the flow_lines op (thematic.py) draws a quadratic arc from each origin to its destination, bending to the right of travel so both directions of a pair show; the width is graduated by the flow. Gallery: flow-lines.yaml.
- `ref.public-service.ca-bc.transit.translink` rev 2: Active (1.17.0): the Open API Terms of Use read (the disclaimer, 1,000 requests a day per key, redistribution allowed, no use of the marks); the static GTFS answers without a key.
- `ref.public-service.ca-on.transit.octranspo` rev 2: Active (1.17.0): the developers page re-read (commercial use for registered developers, no other terms published); the static feed address found on open.ottawa.ca, a browser download.
- `ref.public-service.es.weather.aemet` rev 2: Active (1.17.0): how the key is sent and refused read from the API itself (a wrong api_key answers 401 with estado 401); the reuse condition (cite AEMET) read on the sign-up page.
- `ref.public-service.fi.transit.digitransit` rev 2: Active (1.17.0): the terms of use read: CC BY 4.0 (HSL, Fintraffic, Waltti), credit with date and time, no fees, ODbL for OSM-derived geography.
- `ref.public-service.nl.weather.knmi` rev 2: Active (1.17.0): the Authorization header, the anonymous and registered key limits, and CC BY 4.0 on the station dataset read.
- `ref.public-service.no.weather.met-frost` rev 2: Active (1.17.0): the licence and credit read on MET Norway's licensing page (NLOD 2.0 and CC BY 4.0) and the client-ID authentication read on the how-to page.
- `ref.public-service.uk.weather.metoffice-datahub` rev 2: Active (1.17.0): the free site-specific plan (360 calls a day) read on the pricing page; the terms open only after sign-in and are accepted there.
- `ref.public-service.us-wa.transit.sound-transit` rev 1: New (1.16.0): the downloads page and the Transit Data Terms of Use read; the feed read (SC-Fall-2026.6).
- `ref.public-service.world.transit.transitland` rev 2: Active (1.17.0): the terms (Transitland credit with a link, per-feed licences) and the plans (free Explorer 5,000 a month non-commercial; Pay As You Go commercial) read.
- `ref.public-service.world.weather.visual-crossing` rev 2: Active (1.17.0): the editions page read: Free plan 1,000 records a day, commercial use allowed, the linked credit required on the free plan.
- `ref.statistic.mx.coverage.ift` rev 2: Retired (1.17.0): the IFT site is an archive of the dissolved regulator; the coverage-maps page has no viewer or data, and no successor coverage dataset is published.
- `ref.statistic.us.coverage.fcc-nbm` rev 4: Retired (1.17.0): the browser-only download route is replaced by the BDC Public Data API entries, which deliver the same files (fcc_bdc_list, fcc_bdc_fetch).

## 2026-11-14

- `ref.basemap-provider.carto-positron` rev 6: Live check (1.15.0): basemaps.cartocdn.com answers HTTP 200 with one 2,049-byte "API KEY REQUIRED" tile for every address when the key is missing or wrong (checked at zooms 0 to 13), so a 401 or 403 never comes and the old zoom-0 probe passed a made-up key; a print map came out with the watermark over it. Its SHA-256 is declared as reject.content_sha256: a tile with those bytes is a rejection (MAP-CRED-008), in the probe and in every tile fetch.
- `ref.infrastructure.us.license.fcc-uls` rev 3: Active (1.15.0): data.fcc.gov answered from the build session (l_cell.zip 23.1 MB, l_micro.zip 209 MB, l_LMpriv.zip 426 MB, files of 2026-11-08); the LO layout read from l_cell (51 fields: DMS at 19 to 26, ground elevation 18, the structure registration number, support and overall heights and type at 37 to 40) and HD (call sign 4, licence status 5, radio service 6); fcc_uls.py reads them (448 active cellular locations in Arizona).
- `ref.infrastructure.us.tower.fcc-asr` rev 3: Active (1.15.0): data.fcc.gov answered r_tower.zip (37.9 MB, file of 2026-11-08) from the build session; the CO and RA layouts read from the file itself (18 and 49 fields; T coordinates; height of structure, ground elevation, overall height above ground and above sea level at RA positions 28 to 31, structure type at 32); fcc_uls.py reads it (1,792 constructed structures in Arizona).
- `ref.infrastructure.world.submarine-cable.telegeography` rev 2: Active (1.15.0): the rights question moves to the person. The first map that uses the entry shows the licence pop-up (provider, terms address, the uses their licence covers); their answer, kept in their own .geo-mapping/licences/, decides internal, publication, commercial and redistribution for them. No data is bundled or fetched; the file stays theirs (user-supplied, provenance.library_entry).
- `ref.public-service.us.weather.noaa-cdo` rev 3: Live check (1.15.0): a wrong token answers HTTP 400 with {"status" : "400", "message" : "The token parameter provided is not valid."}, and no token answers 400 "Token parameter is required."; both mention the token, so both are rejections by reject.body as declared. Read from the build session on 2026-11-14.
- `ref.public-service.world.street-imagery.mapillary` rev 5: Live check (1.15.0): a wrong client token, sent in the authorization header with the OAuth prefix, answers HTTP 401 {"error":{"message":"Error validating application","type":"OAuthException","code":190}}, a rejection by status and body; "Error validating application" added to reject.body. Without a token the Graph API answers 500 MLYApiException "Invalid OAuth 2.0 Access Token"; the plugin always sends the registered token, so that answer is recorded here only. Read 2026-11-14.
- `ref.statistic.us.coverage.fcc-nbm` rev 3: Rechecked 2026-11-14 (1.15.0): broadbandmap.fcc.gov/data-download still answers 403 to automated requests, from the build session and from the owner's own network alike, and its public map API answers 401 without the BDC key. The availability data is reached through the BDC Public Data API with the person''s own fcc-bdc key (fcc_bdc_list, fcc_bdc_fetch; ref.public-service.us.broadband.fcc-bdc-api); this entry stays draft for the manual download route.
- `ref.statistic.world.population.worldpop` rev 2: Byte ranges (1.15.0, the 1.11.0 open question): data.worldpop.org advertises Accept-Ranges: bytes but answers a Range request with HTTP 200 and the whole file, from the build session and from the owner's own network alike (2026-11-14), while the Copernicus bucket on S3 answered 206 to the same request from both. It is the server, not a proxy: the window read cannot engage for country files over 200 MB, and GHSL stays the route for them.

## 2026-11-13

- `ref.infrastructure.world.submarine-cable.telegeography` rev 1: Draft (1.14.0): TeleGeography's map citation and geocoded data licence pages read; user-supplied only. Stays draft until the licence terms for publication are read from an actual licence.

## 2026-11-11

- `ref.basemap-provider.pmtiles-user` rev 4: 1.10.0: a vector tile file is also the ground of a printed map (read through GDAL for the map window at the zoom of the print scale; three schemas). The file's own attribution, read from its metadata, is the credit.

## 2026-11-10

- `ref.basemap-provider.thunderforest` rev 4: Active: the terms of service read 2026-11-10 - commercial use permitted, map images CC-BY-SA 4.0, printed media credited as Maps © www.thunderforest.com, Data © www.osm.org/copyright (now the export wording), no caching proxies or bulk downloads below Small Business; the person holds a key.
- `ref.boundary.world.country.geoboundaries` rev 3: Fetched by geoboundaries.py (1.5.0, R3-LIB): ADM1 and ADM2 per country, the licence read from each API record (CC BY 4.0 or more open only), the LFS file read from media.githubusercontent.com where github.com refuses; verified with NGA ADM1 (37 units, CC BY 4.0).
- `ref.boundary.world.historical.ohm` rev 1: New (1.3.0, R1-HIST): licence read on the OHM copyright page (CC0 unless noted; corrects the 1.2.0 spec's ODbL), routes from the OHM Reuse and Overpass wiki pages. The 1861 query is run from the PC in the live check.
- `ref.boundary.world.state.ne10-locator` rev 1: Bundled payload built and verified (M1).
- `ref.context.world.ground.overture` rev 1: Release 2026-10-21.0 pinned; the base theme listing (land, water, land_cover, land_use, infrastructure, bathymetry) read 2026-11-10; an Athens window read live through overture_io (1.5.0, R3-GND). verify_by is three months on: Overture keeps recent releases only.
- `ref.context.world.land.osm-simplified` rev 1: Added for global ground (1.5.0, R3-GND): the download (24.5 MB) and the licence page read 2026-11-10.
- `ref.public-service.us.broadband.fcc-bdc-api` rev 2: Active: the FCC Public Data API specification (8 June 2026) read 2026-11-10 - host bdc.fcc.gov (rev 1 had broadbandmap.fcc.gov), headers username and hash_value confirmed, 10 calls a minute, the list and download paths recorded; bdc.fcc.gov answers 401 without credentials.
- `ref.public-service.us.broadband.fcc-bdc-api` rev 3: 1.3.0 (R1-FCC): the list and download GETs declared in delivery.api with the 10-a-minute limit (shared across processes by ratelimit.py); fcc_bdc.py uses them; terms_accepted recorded for the terms register.
- `ref.public-service.world.climate.copernicus-cds` rev 1: Draft (release 1.2.0): host, header and base address from the CDS how-to-api page and API definitions; the account endpoint measured as the test address (401 with no token and with a wrong token, from the owner's PC); limits from ECMWF's protection-measures announcement (22 October 2026); credit wording from ECMWF's acknowledgement page. Retrieval of datasets is not built.
- `ref.public-service.world.climate.copernicus-cds` rev 2: Active (1.3.0, R1-CDS): the retrieve API's requests declared in delivery.api (constraints, costing and execution by POST; status, results, licences by GET; job cancel as a change asked for each time); the GET-only avoid_when removed. download_hosts left empty until the live check measures it.
- `ref.public-service.world.climate.copernicus-cds` rev 3: Release 1.3.1 (owner's live check of 1.3.0): download_hosts recorded (object-store.os-api.cci2.ecmwf.int, the host cds_fetch named); the catalogue collection GET declared, where a dataset names its licences (links with rel "license"); a 403 is a licence not accepted, not a wrong token (reject.status stays 401 and is now honoured as declared).
- `ref.public-service.world.router.ors` rev 2: Active: the Standard plan read on account.heigit.org/info/plans (free; isochrones 500 a day, 20 a minute), the hosted API restrictions and the HeiGIT terms of service (results CC-BY-SA 4.0, attribution wording) read 2026-11-10; the person's ors key has been in use since 0.11.0.
- `ref.public-service.world.weather.openweathermap` rev 2: Terms read 2026-11-10 (OpenWeather FAQ and pricing): commercial use allowed; free plan limits as recorded; attribution obligatory - the text, a link and the OpenWeather logo. Still draft until the plugin can place a data provider's logo on a map; the person holds a key.
- `ref.public-service.world.weather.openweathermap` rev 3: Active: the attribution block carries the text, the link and the OpenWeather logo (assets/logos/openweathermap.svg, supplied by the person, drawn at 10 px in the text colour), which the print footer, the web credits corner and Save image draw from release 1.1.3.
- `ref.statistic.us.acs5.broadband` rev 1: New (1.3.0, R1-ACS): fetched by variable with census_query (API with a key, else the table-based Summary File); MOEs and CVs carried.
- `ref.statistic.us.acs5.computers` rev 1: New (1.3.0, R1-ACS): fetched by variable with census_query (API with a key, else the table-based Summary File); MOEs and CVs carried.
- `ref.statistic.us.acs5.median-income` rev 1: New (1.3.0, R1-ACS): fetched by variable with census_query (API with a key, else the table-based Summary File); MOEs and CVs carried.
- `ref.statistic.us.acs5.table` rev 1: New (1.3.0, R1-ACS): fetched by variable with census_query (API with a key, else the table-based Summary File); MOEs and CVs carried.
- `ref.statistic.us.broadband.fcc-bdc-summary` rev 2: The API route corrected: the FCC Public Data API is on bdc.fcc.gov (specification of 8 June 2026), described in ref.public-service.us.broadband.fcc-bdc-api; rev 1 named api.broadbandmap.fcc.gov. Still draft: the download page refuses scripted requests.
- `ref.statistic.us.broadband.fcc-bdc-summary` rev 3: Active (1.3.0, R1-FCC): delivered by the fcc_bdc tool through the public data API with the person's key; the summary columns declared and checked on every read.
- `ref.statistic.world.climate.era5-land-monthly` rev 1: Draft (1.3.0, R1-CDS): the dataset id, grid and credit recorded; active after the live check (one small request from the PC) reads its licence page and the download host.
- `ref.statistic.world.climate.era5-land-monthly` rev 2: Active (1.3.1): licence read from the CDS catalogue (cc-by, revision 1, CC-BY 4.0) and recorded in delivery.cds.licences; the download host measured in the owner's live check of 1.3.0.
- `ref.statistic.world.climate.era5-monthly-single-levels` rev 1: Draft (1.3.0, R1-CDS): the dataset id, grid and credit recorded; active after the live check (one small request from the PC) reads its licence page and the download host.
- `ref.statistic.world.climate.era5-monthly-single-levels` rev 2: Active (1.3.1): licence read from the CDS catalogue (cc-by, revision 1, CC-BY 4.0) and recorded in delivery.cds.licences; the download host measured in the owner's live check of 1.3.0.
- `ref.template.portrait-social` rev 1: 1.2.0: the 4:5 portrait social sheet.
- `ref.terrain.world.dem.copernicus-glo30` rev 1: Added (1.5.0, R3-DEM): the bucket readme, the tile list, the registry citation and the COP-DEM licence notice read 2026-11-10; one tile (N37 E023, 13 MB) answered HTTP 200.

## 2026-11-09

- `ref.basemap-provider.carto-positron` rev 5: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.esri-arcgis` rev 6: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.mapbox` rev 6: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse, the provider logo and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.maptiler` rev 6: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse, the provider logo and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.nasa-gibs` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.os-maps` rev 3: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.osm-standard` rev 4: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.pmtiles-user` rev 3: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.protomaps-api` rev 5: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.stadia` rev 5: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.thunderforest` rev 3: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.basemap-provider.usgs-topo` rev 4: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.boundary.world.division.overture` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.context.world.building.overture` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.gazetteer.world.place.overture` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.public-service.us.weather.noaa-cdo` rev 2: Rejections (1.0.2): the API also answers 400 for a malformed request, so a 400 counts as a rejection only when the answer mentions the token (as "Token parameter is required." does); any other 400 is reported as the service's refusal and the key is left as it was. The answer to a wrong token was not read.
- `ref.public-service.world.hazard.nasa-firms` rev 3: Rejections and the OGC routes (1.0.2): FIRMS answers 400 for a malformed request as well as for a wrong key, and a wrong WFS address locked a working key; a 400 now counts as a rejection only when the answer says Invalid MAP_KEY (reject.body). The WFS and WMS info pages read on 2026-11-09: no global WFS, twelve regions, the WFS layer names, Landsat only in three North American regions; the profiles nasa-firms-wms and nasa-firms-wfs-us ship with the plugin.
- `ref.public-service.world.street-imagery.mapillary` rev 4: Rejections (1.0.2): the Graph API can answer 400 for a malformed request too, so a 400 counts as a rejection only when the answer is an OAuth error (OAuthException, "access token"), the form the Graph API documents for a bad token; the answer to a wrong token was not read here.
- `ref.terrain.world.dem.opentopography` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).
- `ref.terrain.world.dem.terrarium` rev 2: attribution block for the web map frame (release 1.1.0): the short corner credit, its links, the full text, whether the map must show it, when it may collapse and the export wording; terms as recorded above (OSMF Attribution Guidelines and Mapbox attribution help re-read 2026-11-09).

## 2026-11-08

- `ref.basemap-provider.carto-positron` rev 3: Key details (0.23.0): the key request page read on 2026-11-08 (a free key by e-mail, no account; non-commercial use free up to 5M requests a month, commercial use free up to 1M, counted per calendar month in UTC across all keys, raster and vector).
- `ref.basemap-provider.carto-positron` rev 4: Probe address (0.26.0): one tile, basemaps.cartocdn.com/rastertiles/light_all/0/0/0.png, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.basemap-provider.maptiler` rev 4: Key details (0.23.0): the plans page read on 2026-11-08 (Free plan: 5k map sessions and 100k API requests a month, for testing, prototypes, personal or non-commercial use, the MapTiler logo on the map, service paused at the limit).
- `ref.basemap-provider.maptiler` rev 5: Probe address (0.26.0): one tile, api.maptiler.com/maps/streets-v2/0/0/0.png, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.basemap-provider.os-maps` rev 2: Probe address (0.26.0): one tile, api.os.uk/maps/raster/v1/zxy/Road_3857/7/63/42.png, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.basemap-provider.protomaps-api` rev 2: Key details (0.23.0): the API page re-read on 2026-11-08 (free for non-commercial use, commercial use by GitHub sponsorship, allowed sites set per key on the account portal; no request limit stated). The key is the person's own acceptance of the terms: no terms_acknowledged is asked any more.
- `ref.basemap-provider.protomaps-api` rev 3: Limits (0.24.0): the About and FAQ page read on 2026-11-08: the demo API has a soft limit of 1,000,000 tile requests a month; going over is not shut off automatically, and heavy sponsored use is asked to move to its own deployment.
- `ref.basemap-provider.protomaps-api` rev 4: Probe address (0.26.0): one tile, api.protomaps.com/tiles/v4/0/0/0.mvt, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.basemap-provider.stadia` rev 3: Wording (0.23.0): the key is the person's own acceptance of Stadia's terms; the plugin no longer asks for terms_acknowledged. The free plan is still non-commercial.
- `ref.basemap-provider.stadia` rev 4: Probe address (0.26.0): one tile, tiles.stadiamaps.com/tiles/alidade_smooth/0/0/0.png, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.basemap-provider.thunderforest` rev 2: Probe address (0.26.0): one tile, tile.thunderforest.com/transport/0/0/0.png, so credentials check --probe can test a tile key (the key is added at send time).
- `ref.public-service.world.geocoder.nominatim` rev 2: Wording (0.23.0): Nominatim is a customization beyond the default geocoder; the person's one acknowledgment (map-services) replaces terms_acknowledged.
- `ref.public-service.world.router.valhalla-fossgis` rev 2: Wording (0.23.0): the default router; the plugin keeps to its terms by itself (one request a second, 25 origins a run, the credit), so nothing is acknowledged.
- `ref.public-service.world.street-imagery.mapillary` rev 3: Active (0.24.0): the Mapillary Terms of Use read on 2026-11-08: content under CC BY-SA 4.0 unless marked otherwise; data used through the API or vector tiles shows the Mapillary logo with a link to Mapillary; commercial use for the listed purposes (product and dataset development, services to clients) with safeguards against re-identification; no scraping or bulk extraction outside the published interfaces.
- `ref.public-service.world.weather.open-meteo` rev 2: Wording (0.23.0): a customization beyond the defaults; the person's one acknowledgment (map-services) replaces terms_acknowledged.
- `ref.statistic.us.acs5.population` rev 3: Key details (0.23.0): the query limits page read on 2026-11-08: a key must be used with all data queries; up to 50 variables in one query; no daily cap is stated.
- `ref.statistic.us.acs5.population` rev 4: Block groups (0.25.0): the 2024 ACS 5-year examples page (read 2026-11-08) answers block groups for a whole state in one request with in=county:* and in=tract:*; a block group level is added (GEOID of 12 digits: state, county, tract, block group), joining ref.boundary.us.block-group.cb500k.

## 2026-11-07

- `ref.basemap-provider.esri-arcgis` rev 4: Still draft (reference library additions, section 7): E300 read (no bulk tile export with session tokens; authentication for revenue applications); print, caching and attribution are in E204, a PDF not read.
- `ref.basemap-provider.esri-arcgis` rev 5: Active (release 0.16.0): E204CW read (print and static maps allowed with attribution; no caching or storing; no scraping); the static maps attribution guide read; tiles from the Static Basemap Tiles service (512 px, styles arcgis/streets, navigation, light-gray, dark-gray, outdoor, community), which answered 401 for a made-up token. print_ok true, cache_ok false, production_ok true. A person's own key is probed with map-credentials check --probe on first use.
- `ref.basemap-provider.mapbox` rev 4: Still draft (reference library additions, section 7): Terms of Service, attribution guide, static maps help and pricing read on 2026-11-07; the Static Tiles API answered 401 without a token. print_ok false (printing needs Mapbox's permission), cache_ok false, the wordmark required; tile address, styles, signup and free limits recorded. The Product Terms PDF was not read. Blocker: the page cannot show the required Mapbox wordmark.
- `ref.basemap-provider.mapbox` rev 5: Active for web pages (release 0.16.0). The wordmark blocker is met: the page loads the Mapbox logo, while the Mapbox basemap is shown, from Mapbox GL JS 3.9.4's own stylesheet on api.mapbox.com (the a.mapboxgl-ctrl-logo rule, the mark Mapbox's maps show, 88 x 23 px), and a saved image carries it; the plugin ships no copy. Without the stylesheet the word Mapbox is shown. Attribution guide re-read: Leaflet maps still need the logo and text attribution; the logo may sit in another corner and may not be restyled. The Static Tiles API answered 401 for a made-up token (2026-11-07), so the address and the token's place are right; a person's own token is probed with map-credentials check --probe. print_ok stays false (printing needs Mapbox's permission).
- `ref.basemap-provider.nasa-gibs` rev 1: Active (release 0.16.0): GIBS API documentation and Earthdata wiki read; every listed style answered HTTP 200 on 2026-11-07 (jpeg for the daily and relief layers, png for Black Marble) from gibs.earthdata.nasa.gov with CORS open; Level9 layers serve zoom 0 to 9 and Level8 layers 0 to 8 in the 256-pixel numbering (zoom 10 and 9 answer 400); a daily layer with time "default" returned an almost empty tile, so a day is always named.
- `ref.basemap-provider.os-maps` rev 1: Draft (reference library additions): the OS Maps API overview page read (WMTS and ZXY, key per API project); tile pattern and parameter from xyzservices; the host answered 401 without a key. Plans, attribution wording and key restriction not read.
- `ref.basemap-provider.stadia` rev 1: Seed (reference library additions): the authentication page and the pricing page read on 2026-11-07 (query api_key, Stadia-Auth header, domain allowlist, 200,000 credits a month, free plan non-commercial); the tile host answered 401 without a key.
- `ref.basemap-provider.stadia` rev 2: Note only (0.14.0): the header form with the Stadia-Auth prefix is now sendable; the entry keeps the query form for its browser-class tile key (rule R6 names both).
- `ref.basemap-provider.thunderforest` rev 1: Draft (reference library additions, P2): pricing read on 2026-11-07 (150,000 tiles a month, no bulk below Small Business, attribution kept); terms not read.
- `ref.boundary.europe.nuts.gisco2024` rev 1: Seed (reference library additions): the 2024 all-levels 1:20 million file downloaded on 2026-11-07 (2,962,338 bytes, 1,798 regions, SHA-256 recorded); the statistical units page and its copyright conditions read.
- `ref.infrastructure.ca.license.ised-spectrum` rev 3: Active (reference library additions, section 7): the site data and authorization extracts answered from the user's computer on 2026-11-07 with sizes and dates recorded; the Open Government Licence - Canada read on the open.canada.ca dataset page. Still user-supplied.
- `ref.infrastructure.world.osm.geofabrik` rev 2: Active: download.geofabrik.de answered from the user's computer on 2026-11-07 (index-v1.json, 554 regions; the Arizona extract redirects to the current file). Still user-supplied: the plugin reads the converted GeoPackage, not the PBF.
- `ref.public-service.ca-bc.transit.translink` rev 1: Draft (reference library additions, P2): the developer resources page read on 2026-11-07 (key by registration, RTTI deprecated, terms linked); the static URL and key delivery not stated.
- `ref.public-service.ca-on.transit.octranspo` rev 1: Draft (reference library additions, P2): the developers page read on 2026-11-07 (commercial use allowed for registered developers); feed addresses and key delivery not stated.
- `ref.public-service.ca-qc.transit.stm` rev 1: Seed (reference library additions, P2): the French developers page read on 2026-11-07 (static GTFS link with no key, CC BY 4.0, attribution); the real-time portal not read.
- `ref.public-service.ca.weather.eccc-geomet` rev 1: Seed (reference library additions): the collections list answered (104 collections), climate-stations and hydrometric-stations items read with their fields, and the end-use licence read on 2026-11-07. Served through the new shipped eccc-geomet profile.
- `ref.public-service.es.weather.aemet` rev 1: Draft (reference library additions, P2): the information page read on 2026-11-07 (key by e-mail, citation condition); key delivery not stated.
- `ref.public-service.fi.transit.digitransit` rev 1: Draft (reference library additions, P2): the registration and API pages read on 2026-11-07 (key name, hosts, limits); cost, licence and the routing path not confirmed.
- `ref.public-service.nl.weather.knmi` rev 1: Draft (reference library additions, P2): the Open Data API page read (header, limits) and the API answered 401 without a key on 2026-11-07; dataset licences not read.
- `ref.public-service.no.weather.met-frost` rev 1: Draft (reference library additions, P2): the how-to page read and the API answered with its licence on 2026-11-07; limits and terms not read.
- `ref.public-service.uk.transit.tfl` rev 1: Seed (reference library additions, P2): the API portal read (app_key query parameter, data plan) and line status answered without a key on 2026-11-07; transport data terms not read.
- `ref.public-service.uk.weather.metoffice-datahub` rev 1: Draft (reference library additions, P2): the DataHub overview read (products, daily limits at 00:00 UTC); pricing, key delivery and terms not readable as text on 2026-11-07.
- `ref.public-service.us.broadband.fcc-bdc-api` rev 1: Draft (reference library additions, P2): the endpoint answered 401 without credentials on 2026-11-07; the token page is documented by a client library; header names unconfirmed.
- `ref.public-service.us.energy.eia-opendata` rev 1: Seed (reference library additions, P2): API documentation read; the API answered 403 API_KEY_MISSING without a key on 2026-11-07.
- `ref.public-service.us.geocoder.census` rev 1: Seed (reference library additions): documents the geocoder the plugin already uses (geocode.py); the benchmarks endpoint answered on 2026-11-07. The documentation page was not re-read.
- `ref.public-service.us.weather.noaa-cdo` rev 1: Seed (reference library additions): the CDO v2 page read on 2026-11-07 (base address, header token, token page, 5 a second and 10,000 a day); the API answered 400 without a token.
- `ref.public-service.us.weather.nws-forecast` rev 1: Seed (reference library additions, P2): API documentation read and the points endpoint answered on 2026-11-07.
- `ref.public-service.world.geocoder.geoapify` rev 1: Seed (reference library additions, P2): pricing read on 2026-11-07 (3,000 credits a day, 5 a second, commercial use allowed, attribution); the API answered 401 Invalid apiKey without a key.
- `ref.public-service.world.geocoder.nominatim` rev 1: Seed (reference library additions): the OSMF usage policy read and the status endpoint answered on 2026-11-07; documents the server geocode.py already uses.
- `ref.public-service.world.hazard.nasa-firms` rev 1: Draft (reference library additions, P2): the area API page read on 2026-11-07 (URL pattern, sources, 5,000 per 10 minutes); the key sits in the path, which the plugin cannot send.
- `ref.public-service.world.hazard.nasa-firms` rev 2: Active (0.14.0): the plugin can now send a key that sits in the address path; the entry gains cred:nasa-firms with the {key} slot, a probe and 400 as the reject status (an invalid MAP_KEY answered 400 on 2026-11-07).
- `ref.public-service.world.osm.overpass` rev 2: Active: overpass-api.de answered from the user's computer on 2026-11-07 (status endpoint, rate limit 2 slots; a node query returned JSON with the ODbL notice). The fair-use caps stay as recorded from the OSM wiki.
- `ref.public-service.world.router.ors` rev 1: Draft (reference library additions): documents cred:ors as isochrone.py registers it (0.11.0: host, header, limits, caps); the plans page at account.heigit.org could not be read as text, so the free-tier limits are not confirmed.
- `ref.public-service.world.router.valhalla-fossgis` rev 1: Seed (reference library additions): documents the server isochrone.py already uses (0.11.0 terms and caps); the status endpoint answered on 2026-11-07.
- `ref.public-service.world.street-imagery.mapillary` rev 1: Draft (reference library additions): API documentation read on 2026-11-07 (hosts, token by query or OAuth header, rate limits); licence and terms of use not read.
- `ref.public-service.world.street-imagery.mapillary` rev 2: Header form (0.14.0): the token goes in the Authorization header with the OAuth prefix instead of the access_token query parameter, so it never appears in an address. Still draft: licence and terms not read.
- `ref.public-service.world.transit.transitland` rev 1: Draft (reference library additions, P2): the REST API documentation read (base address, apikey) and the API answered 401 without a key on 2026-11-07; plans and terms not read.
- `ref.public-service.world.weather.open-meteo` rev 1: Seed (reference library additions): terms read on 2026-11-07 (non-commercial free tier, call limits, CC BY 4.0); the forecast endpoint answered.
- `ref.public-service.world.weather.openweathermap` rev 1: Draft (reference library additions, P2): pricing and the current weather page read (appid, limits) and the API answered 401 without a key on 2026-11-07; terms not read.
- `ref.public-service.world.weather.visual-crossing` rev 1: Draft (reference library additions, P2): only the endpoint was checked on 2026-11-07; the editions page could not be read.
- `ref.terrain.world.dem.opentopography` rev 1: Seed (reference library additions, P2): the developers page read on 2026-11-07 (limits, area caps, DEM types, licensing note); the API answered 401 without a key.

## 2026-11-06

- `ref.boundary.us.cousub.tiger` rev 1: Verified the 2025 Washington file (242 features, SHA-256 recorded); other states follow the same URL pattern and are fetched by variant. The land base for detailed ground (0.12.0).
- `ref.boundary.us.state.cb5m` rev 1: Bundled for the locator inset (0.11.0); the same 52 features and columns as the 1:20,000,000 entry, from the 2025 1:5,000,000 file.

## 2026-11-05

- `ref.basemap-provider.carto-positron` rev 2: requires_key is replaced by requires_credential (credentials spec, release 0.6.0): the key is the person's own registered credential cred:carto-positron for basemaps.cartocdn.com, secret by default (fetched host-side for print, never written into an output) or browser (restricted to the person's domain, may go into a web page). GEO_MAPPING_KEY_ variables stay a command-line fallback.
- `ref.basemap-provider.esri-arcgis` rev 3: requires_key is replaced by requires_credential (credentials spec, release 0.6.0): the key is the person's own registered credential cred:esri for ibasemaps-api.arcgis.com, secret by default (fetched host-side for print, never written into an output) or browser (restricted to the person's domain, may go into a web page). GEO_MAPPING_KEY_ variables stay a command-line fallback.
- `ref.basemap-provider.mapbox` rev 3: requires_key is replaced by requires_credential (credentials spec, release 0.6.0): the key is the person's own registered credential cred:mapbox for api.mapbox.com, secret by default (fetched host-side for print, never written into an output) or browser (restricted to the person's domain, may go into a web page). GEO_MAPPING_KEY_ variables stay a command-line fallback.
- `ref.basemap-provider.maptiler` rev 3: requires_key is replaced by requires_credential (credentials spec, release 0.6.0): the key is the person's own registered credential cred:maptiler for api.maptiler.com, secret by default (fetched host-side for print, never written into an output) or browser (restricted to the person's domain, may go into a web page). GEO_MAPPING_KEY_ variables stay a command-line fallback.
- `ref.basemap-provider.osm-standard` rev 3: requires_key: false removed (credentials spec, release 0.6.0): a provider that needs no key simply declares no requires_credential.
- `ref.basemap-provider.pmtiles-user` rev 2: M14: the MapLibre web page reads a vector PMTiles file named by basemap.source: pmtiles:FILE (embedded, or beside the page). requires_key: false removed (credentials, 0.6.0): a provider that needs no key declares no requires_credential.
- `ref.basemap-provider.protomaps-api` rev 1: Seed (M14): read the API page (tile URL, key, CORS, non-commercial free tier, zoom 15, attribution) and the site terms; the usage-limit FAQ was not read. Non-commercial only unless the person sets terms_acknowledged.
- `ref.basemap-provider.usgs-topo` rev 3: requires_key: false removed (credentials spec, release 0.6.0): a provider that needs no key simply declares no requires_credential.
- `ref.gazetteer.world.place.geonames` rev 3: Fetch: ref_fetch reads header-less tab text inside a zip by the declared columns (M13 integration). cities15000.zip downloaded again (3,366,174 bytes, 34,204 places, SHA-256 recorded); the file is rewritten daily, so the entry is rolling: a later copy is used with the difference reported.
- `ref.statistic.us.acs5.population` rev 2: requires_key is replaced by requires_credential (credentials spec, release 0.6.0): the request text carries no key and no variable; the key is the person's own registered credential cred:census, added at send time. The API rejects with redirects, not 401 or 403: no key answers 302 to /data/missing_key.html, a bad key 302 to /data/invalid_key.html (checked 2026-11-05); both are declared as reject pages. Requests by level (state, county, tract) for ref_fetch.
- `ref.statistic.us.lodes.lehd` rev 2: Fetch: ref_fetch reads gzip (M13 integration). The Arizona 2022 WAC file downloaded again on 2026-11-05: same SHA-256, 36,998 rows, 53 columns; cached as a text table for joins. The variant template fixes the year at 2022 and takes the state postal code.
- `ref.statistic.us.storm-events.noaa` rev 2: Fetch: ref_fetch reads gzip and declared coordinate columns (M13 integration). The 2025 details file (d2025_c20260819) downloaded on 2026-11-05: 12,585,209 bytes, 72,360 events, SHA-256 recorded; 43,917 carry BEGIN_LAT/BEGIN_LON. The check now asks for that file, so a revision under a new name shows up as a failed check.
- `ref.statistic.world.speed.ookla` rev 2: The read recipe names the plugin's reader (ref_fetch.py read, M13 integration): tile WKT into polygons, a box cut by quadkey prefix first. The Q3 parquet footer read on 2026-11-05 (3,409,380 tiles, schema recorded). Still user-supplied: the licence is non-commercial.

## 2026-11-04

- `ref.basemap-provider.esri-arcgis` rev 2: Still draft: the Master Agreement page and the attribution service both answered on 2026-11-04, but the agreement text could not be read from the build environment, so export, caching and print terms remain unverified.
- `ref.basemap-provider.mapbox` rev 2: Still draft: the Terms of Service page answered on 2026-11-04 but could not be read as text from the build environment, so export, caching and print terms remain unverified.
- `ref.basemap-provider.maptiler` rev 2: Active: the terms page was read on 2026-11-04 (attribution requirement, logo on free accounts, no bulk extraction); key required, print terms per plan (recorded as not stated).
- `ref.basemap-provider.usgs-topo` rev 2: Active: the USGS terms FAQ was read (public domain; acknowledgement line recorded) and the tile address answered again on 2026-11-04; attribution and provider flags recorded.
- `ref.boundary-derived.us.cbrs-pal.fcc` rev 1: Draft: the Auction 105 page answered (HTTP 200, 2026-11-04) and names results_by_license.zip and all_county_status.zip, but the files are served by the page's application and a direct request returned HTML, so the table layout is not verified. The person downloads them in a browser.
- `ref.boundary-derived.us.license-area.fcc` rev 2: Active: the CMA polygons are served from the FCC's ArcGIS Online organization (734 features, fields CMA and NAME, maxRecordCount 2000; read 2026-11-04). BTA, MTA, EA and PEA stay county-list definitions on fcc.gov: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04).
- `ref.boundary.ca.census-division.statcan2021` rev 1: Draft: www12.statcan.gc.ca answered HTTP 403 to the build environment on 2026-11-04 for the boundary file index and the zips, so the files are not verified; the Statistics Canada Open Licence page was read.
- `ref.boundary.ca.csd.statcan2021` rev 1: Draft: www12.statcan.gc.ca answered HTTP 403 to the build environment on 2026-11-04 for the boundary file index and the zips, so the files are not verified; the Statistics Canada Open Licence page was read.
- `ref.boundary.ca.province.statcan2021` rev 1: Draft: www12.statcan.gc.ca answered HTTP 403 to the build environment on 2026-11-04 for the boundary file index and the zips, so the files are not verified; the Statistics Canada Open Licence page was read.
- `ref.boundary.mx.municipio.inegi2023` rev 1: Draft: www.inegi.org.mx answered HTTP 403 for the download zip and the topic page from the build environment on 2026-11-04; the product record page answered 200.
- `ref.boundary.mx.state.inegi2023` rev 1: Draft: www.inegi.org.mx answered HTTP 403 for the download zip and the topic page from the build environment on 2026-11-04; the product record page answered 200.
- `ref.boundary.us.aiannh.cb500k` rev 1: Verified the 2025 national archive (704 features, 1,527,626 bytes, SHA-256 recorded). TIGERweb layer 36 (Federal American Indian Reservations) under the shipped tigerweb profile is the service alternative.
- `ref.boundary.us.military.tiger` rev 1: Verified the 2025 national archive (706 features, 2,917,158 bytes, SHA-256 recorded).
- `ref.boundary.us.place.cb500k` rev 1: Verified the 2025 national archive (32,629 features, 23,057,021 bytes, SHA-256 recorded; read with pyogrio). Fetched on demand; not bundled.
- `ref.boundary.us.protected.pad-us` rev 1: Draft: the ScienceBase catalogue item answered (HTTP 200, 2026-11-04) but no download file or service was verified; the person downloads and clips.
- `ref.boundary.us.surface-management.blm` rev 1: Verified the BLM map service (32 layers; layer 1 polygon, 14 fields, 464,680 features, maxRecordCount 2000) on 2026-11-04. Served through the shipped blm-egis profile.
- `ref.boundary.us.urban-area.cb2020-500k` rev 1: Verified the 2020 archive (2,645 features, 9,445,125 bytes, SHA-256 recorded). The 2025 cartographic set carries no urban area file (checked the GENZ2025 directory listing), so the decennial file is the current one.
- `ref.boundary.world.admin.gadm41` rev 1: Verified the world GeoPackage (HEAD 200, 1.47 GB; too large to download and hash here) and read the licence page on 2026-11-04. Internal, restricted-license.
- `ref.boundary.world.country.geoboundaries` rev 2: Active: the API answered for USA/ADM1 and CAN/ADM1 (2026-11-04) with boundaryLicense, boundarySource and the download links; the links go to github.com, which the build environment cannot reach, so delivery is user-supplied with the API route recorded.
- `ref.boundary.world.division.overture` rev 1: Verified the S3 release listing on 2026-11-04 and recorded the read pattern and the subtype hierarchy.
- `ref.boundary.world.state.ne10` rev 1: Verified the naciscdn.org archive (4,596 features, 14,909,524 bytes, SHA-256 recorded; the same bytes are served from naturalearth.s3.amazonaws.com). Fetched on demand; not bundled.
- `ref.context.us.hazard.fema-nfhl` rev 2: Active: the NFHL map service answered (service root and layer 28 read 2026-11-04: 'Flood Hazard Zones', polygon, EPSG:4269, maxRecordCount 2000, fields FLD_ZONE, ZONE_SUBTY, SFHA_TF, STATIC_BFE). Served through the shipped fema-nfhl profile; bbox required.
- `ref.context.us.hydrography.nhdplus-hr` rev 1: Verified the NHDPlus_HR map service (13 layers, maxRecordCount 2000) and the nhd service on 2026-11-04; USGS terms read (public domain with the acknowledgement line). Served through the shipped usgs-hydro profile.
- `ref.context.us.landcover.nlcd` rev 1: Verified the MRLC GeoServer WMS capabilities (HTTP 200, text/xml) and the data page on 2026-11-04; the S3 GeoTIFF answered 403, so the service is the recorded route. Served through the shipped mrlc-wms profile.
- `ref.context.us.water-area.tiger` rev 1: Verified the 2025 Maricopa County file (1,253 features, SHA-256 recorded, Polygon); other counties follow the same URL pattern and are fetched by variant.
- `ref.context.us.water-linear.tiger` rev 1: Verified the 2025 Maricopa County file (21,283 features, SHA-256 recorded, LineString); other counties follow the same URL pattern and are fetched by variant.
- `ref.context.world.building.google` rev 1: Verified the project page (HTTP 200, 2026-11-04; CC BY 4.0; coverage excludes North America except Mexico and the Caribbean). Files are chosen from the page's download section.
- `ref.context.world.building.microsoft` rev 1: Verified the dataset-links.csv index (7,171,802 bytes; release path 2026-02-03; 2,415 United States tiles) on 2026-11-04.
- `ref.context.world.building.overture` rev 1: Verified the S3 release listing on 2026-11-04 and recorded the bbox-filtered read pattern.
- `ref.context.world.lakes.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 and verified (M10 toponymy and context pack).
- `ref.context.world.ocean.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 (M10 context ground).
- `ref.context.world.rivers.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 and verified (M10 toponymy and context pack).
- `ref.context.world.urban.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 and verified (M10 toponymy and context pack).
- `ref.gazetteer.world.place.geonames` rev 2: Active: cities15000.zip downloaded (3,365,828 bytes, SHA-256 recorded) and the dump readme read (CC BY 4.0, 19 tab-delimited columns, no header). User-supplied because the fetch reader does not read header-less tab text yet.
- `ref.gazetteer.world.place.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 and verified (M10 toponymy and context pack).
- `ref.gazetteer.world.place.overture` rev 1: Verified the S3 release listing (three releases, six themes; places type=place files of 730 to 815 MB) on 2026-11-04 and recorded the pyarrow and DuckDB read pattern.
- `ref.gazetteer.world.place.wof` rev 1: Draft: the licences page answered (HTTP 200, 2026-11-04); the distribution addresses did not (404 and 403), so no file is recorded.
- `ref.infrastructure.ca.license.ised-spectrum` rev 1: Draft: the SMS data page answered (HTTP 200, 2026-11-04; the old sms-sgs.ic.gc.ca address redirects there) but no extract file or its layout was verified.
- `ref.infrastructure.na.road.ne10` rev 1: Bundled payload built from Natural Earth 5.1.2 and verified (M10 toponymy and context pack).
- `ref.infrastructure.us.energy.substations` rev 1: Draft: The HIFLD Open feature service that carried this layer (services1.arcgis.com/Hp6G80Pky0om7QvQ) answers 'Invalid URL' for it (2026-11-04): the layer was withdrawn from HIFLD Open. Third-party copies exist on ArcGIS Online (state agencies, universities) but none from the publisher, so nothing is recorded as a source. The EIA Energy Atlas copy was not confirmed from the build environment.
- `ref.infrastructure.us.energy.transmission-lines` rev 1: Verified the GeoPlatform Federal User Community service (94,619 polylines, 19 fields, maxRecordCount 2000) on 2026-11-04. The HIFLD Open address was withdrawn; quality marked derived.
- `ref.infrastructure.us.hifld.cell-tower` rev 2: Active: served from the GeoPlatform Federal User Community feature service (24,148 points, 27 fields, maxRecordCount 2000, pagination; read 2026-11-04). The HIFLD Open address was withdrawn, so the entry names the re-host and marks quality derived. The summary now says what the layer is: cellular licence locations, not every tower.
- `ref.infrastructure.us.license.fcc-uls` rev 2: Still draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04). The per-service file names and the LO table layout are recorded so the person can download them; the cellular subset is served by ref.infrastructure.us.hifld.cell-tower.
- `ref.infrastructure.us.rail.tiger` rev 1: Verified the 2025 national archive (113,047 features, 34,200,737 bytes, SHA-256 recorded; LineString, EPSG:4269).
- `ref.infrastructure.us.tower.fcc-asr` rev 2: Still draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04), so the r_tower.zip download could not be verified. The route and the table layout are recorded so the person can download it; delivery is user-supplied until a reachable copy exists.
- `ref.infrastructure.us.tower.land-mobile` rev 1: Draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04), and The HIFLD Open feature service that carried this layer (services1.arcgis.com/Hp6G80Pky0om7QvQ) answers 'Invalid URL' for it (2026-11-04): the layer was withdrawn from HIFLD Open. Third-party copies exist on ArcGIS Online (state agencies, universities) but none from the publisher, so nothing is recorded as a source.
- `ref.infrastructure.us.tower.microwave` rev 1: Draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04), and The HIFLD Open feature service that carried this layer (services1.arcgis.com/Hp6G80Pky0om7QvQ) answers 'Invalid URL' for it (2026-11-04): the layer was withdrawn from HIFLD Open. Third-party copies exist on ArcGIS Online (state agencies, universities) but none from the publisher, so nothing is recorded as a source.
- `ref.infrastructure.world.cell.opencellid` rev 1: Verified the downloads page (HTTP 200, 2026-11-04) and recorded the licence (CC BY-SA 4.0), the key requirement and the export columns. User-supplied: the plugin never holds the key or the file.
- `ref.infrastructure.world.osm.geofabrik` rev 1: Draft: download.geofabrik.de and overpass-api.de reset the connection from the build environment (2026-11-04), so no address could be verified here; the hosts are reachable from an ordinary workstation. The route and the ogr2ogr conversion are recorded; the plugin reads the converted GeoPackage, not the PBF.
- `ref.infrastructure.world.road.ne10` rev 1: Verified the naciscdn.org archive (56,600 features, 9,075,919 bytes, SHA-256 recorded). Fetched on demand; the North America subset stays bundled.
- `ref.map-type.coverage-footprint` rev 2: Active: the coverage-map pipeline (M6) overlays a footprint polygon layer (coverage=FILE) and map-create draws one as a polygons layer; FCC National Broadband Map data is worded as availability (MAP-TEL-003). Selection now offers it for an availability message.
- `ref.map-type.rag-status` rev 2: Active: the program-map pipeline (M6) builds it from a tracker export, five statuses each with its own shape as well as color; selection now offers it for a status message.
- `ref.map-type.sector-coverage` rev 2: Active: the coverage-map pipeline (M6) draws sector wedges from a site list with coordinate privacy for confidential sites; selection now offers it for a configuration message over sector data.
- `ref.map-type.small-multiples` rev 2: Active: map-atlas and the map-atlas-run pipeline (M7) build the series from one MapSpec with class edges taken from all the data, an index page and one combined PDF; selection now offers it for a change message over a series.
- `ref.public-service.us-az.gis.azgeo` rev 1: Verified the REST root (https://azgeo.az.gov/arcgis/rest/services) and the discovery hub on 2026-11-04; served through the shipped azgeo profile.
- `ref.public-service.us-ca.gis.geoportal` rev 1: Verified the REST root (https://services3.arcgis.com/uknczv4rpevve42E/arcgis/rest/services) and the discovery hub on 2026-11-04; served through the shipped ca-geoportal profile.
- `ref.public-service.us-fl.gis.fgio` rev 1: Verified the REST root (https://services9.arcgis.com/Gh9awoU677aKree0/arcgis/rest/services) and the discovery hub on 2026-11-04; served through the shipped fl-fgio profile.
- `ref.public-service.us-tx.gis.txgio` rev 1: Verified the REST root (https://feature.geographic.texas.gov/arcgis/rest/services) and the discovery hub on 2026-11-04; served through the shipped txgio profile.
- `ref.public-service.us-wa.gis.geo-wa` rev 1: Verified the REST root (https://services.arcgis.com/jsIt88o09Q0r1j8h/arcgis/rest/services) and the discovery hub on 2026-11-04; served through the shipped wa-geoservices profile.
- `ref.public-service.us.weather.nws` rev 2: Active: the event-driven WWA map service (layer 1, polygon, maxRecordCount 4000) and api.weather.gov/alerts/active (GeoJSON) both answered on 2026-11-04; weather.gov/disclaimer and weather.gov/gis read (public domain). Served through the shipped nws-mapservices profile.
- `ref.public-service.world.earthquake.usgs` rev 1: Verified the FDSN event query (GeoJSON) and the sm_ShakeMap ArcGIS service on 2026-11-04. The GeoJSON is read as a file; no profile is needed.
- `ref.public-service.world.osm.overpass` rev 1: Draft: download.geofabrik.de and overpass-api.de reset the connection from the build environment (2026-11-04), so no address could be verified here; the hosts are reachable from an ordinary workstation. The fair-use caps are recorded from the OSM wiki page (wiki.openstreetmap.org/wiki/Overpass_API, read 2026-11-04).
- `ref.public-service.world.wikidata` rev 1: Verified the SPARQL endpoint with a one-row query (HTTP 200, 2026-11-04) and recorded the public caps.
- `ref.statistic.mx.coverage.ift` rev 1: Draft, reference only: the coverage-maps page answered (HTTP 200, 2026-11-04); it is a viewer without a download.
- `ref.statistic.us.broadband.bead-ntia` rev 1: Verified the NTIA layer (2,616,153 points, 11 fields including County_GEOID and technology, maxRecordCount 2000) on 2026-11-04; served through the shipped ntia-nbam profile. State broadband office layers (AZ, CA) are discoverable from the same organization's hub and were not added because the national layer carries every state.
- `ref.statistic.us.broadband.fcc-bdc-summary` rev 1: Draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04), so neither the download nor the API route could be verified. The route, the geography_id join and the technology codes are recorded from the FCC's published data specification so the person can download and join the files.
- `ref.statistic.us.coverage.fcc-nbm` rev 2: Still draft: The FCC web hosts (fcc.gov, data.fcc.gov, broadbandmap.fcc.gov) refuse automated requests from the build environment (HTTP 403 on 2026-11-04); the download route and the join key are recorded, and the summary layout lives in ref.statistic.us.broadband.fcc-bdc-summary.
- `ref.statistic.us.lodes.lehd` rev 1: Verified the LODES8 directory and the Arizona 2022 WAC file (36,998 rows, 53 columns, SHA-256 recorded) on 2026-11-04. User-supplied until the fetch reader handles gzip.
- `ref.statistic.us.storm-events.noaa` rev 1: Verified the csvfiles directory listing on 2026-11-04 (latest details files d2024_c20260728, d2025_c20260819, d2026_c20261026). User-supplied until the fetch reader handles gzip and the moving file name.
- `ref.statistic.world.population.ghsl` rev 1: Verified by HEAD from the build environment: the 100 m Mollweide tile R6_C9 (HTTP 200, 16,653,343 bytes), the 3-arc-second tile R6_C9 (200, 187,892,270 bytes), the whole-world 100 m zip (200, 5.1 GB) and the JRC catalogue record. No tile was downloaded or bundled (M12).
- `ref.statistic.world.population.worldpop` rev 1: Verified by HEAD from the build environment: USA (HTTP 200, 494,369,192 bytes) and MEX (200, 56,060,408 bytes) constrained files, the hub summary page with its CC BY 4.0 link and the methods page. No file was downloaded or bundled (M12).
- `ref.statistic.world.speed.ookla` rev 1: Verified the S3 listing for 2025 (four quarterly mobile files), the Q3 parquet (HEAD 200, 188.8 MB) and the Q3 shapefile zip (HEAD 200, 131.2 MB) on 2026-11-04; licence read from the AWS registry page. Internal, non-commercial only; user-supplied because each file is worldwide and the parquet is not GeoParquet.
- `ref.terrain.us.dem.3dep` rev 1: Verified the service answers (f=json: pixelType F32, bandCount 1, maxImageWidth 8000) and that exportImage over Phoenix Sky Harbor returns a float32 GeoTIFF reading about 341 m at the terminal (M12 raster and terrain engine).
- `ref.terrain.world.dem.terrarium` rev 1: Verified a tile answers (HTTP 200, image/png, 64 KB) and that nine zoom-12 tiles over Monterrey decode to about 539 m in the city (M12 raster and terrain engine). Attribution copied from the tilezen document on this date.

## 2026-11-02

- `ref.basemap-provider.bing-maps` rev 1: Blocked: kept so that the refusal can say why.
- `ref.basemap-provider.carto-positron` rev 1: Read the provider's basemaps page (HTTP 200): raster tile URL pattern, key requirement, free allowance and attribution. Tiles for light_all, dark_all-style names and voyager answered HTTP 200.
- `ref.basemap-provider.esri-arcgis` rev 1: Draft: placeholder for a keyed commercial provider; nothing verified.
- `ref.basemap-provider.google-maps` rev 1: Blocked: kept so that the refusal can say why.
- `ref.basemap-provider.mapbox` rev 1: Draft: placeholder for a keyed commercial provider; nothing verified.
- `ref.basemap-provider.maptiler` rev 1: Draft: placeholder for a keyed commercial provider; nothing verified.
- `ref.basemap-provider.osm-standard` rev 1: Read the Tile Usage Policy page (HTTP 200) and recorded its requirements: HTTPS tile URL, visible attribution, identifying User-Agent, caching at least 7 days, no bulk download.
- `ref.basemap-provider.osm-standard` rev 2: Adds provider.production_ok false and referer_required true, so the web map page can refuse this server for a public or production page and warn that a page opened from a file sends no Referer.
- `ref.basemap-provider.pmtiles-user` rev 1: Seed: describes a user-supplied file; the plugin holds no tiles.
- `ref.basemap-provider.usgs-topo` rev 1: Draft: the tile URL answered HTTP 200 (image/jpeg), but the publisher's license page could not be read, so the credit line is unverified.
- `ref.boundary-derived.us.license-area.fcc` rev 1: Draft: the FCC site refused automated requests from the build environment (HTTP 403), so the county definitions could not be verified. Verify from a browser, then promote.
- `ref.boundary.us.block-group.cb500k` rev 1: Verified the national archive (242,298 features). A per-state file is also published; the Arizona file was checked.
- `ref.boundary.us.cbsa.cb500k` rev 1: Verified 2025 archive (935 features).
- `ref.boundary.us.county.cb` rev 2: Activated with a verified 2025 payload (3,222 features); replaces the draft seed that carried no payload.
- `ref.boundary.us.county.cb` rev 3: Adds join.pattern so the join check can tell a numeric code from a postal abbreviation.
- `ref.boundary.us.county.cb500k` rev 1: Verified 2025 archive (3,235 features, SHA-256 recorded). Fetched on demand; not bundled.
- `ref.boundary.us.county.tiger` rev 1: URL and size verified against the publisher (HTTP 200, Content-Length 83,989,800 bytes); contents not downloaded.
- `ref.boundary.us.dma.nielsen` rev 1: Seed: describes how to use user-supplied licensed boundaries; no data is held.
- `ref.boundary.us.state.cb20m` rev 1: Bundled payload built and verified (M1).
- `ref.boundary.us.state.cb20m` rev 2: Adds join.pattern so the join check can tell a numeric code from a postal abbreviation.
- `ref.boundary.us.tract.cb500k` rev 1: Verified the national archive (85,184 features). A per-state file is also published; the Arizona file was checked.
- `ref.boundary.us.zcta.cb2020-500k` rev 1: Verified the 2020 archive (33,791 features). The 2025 cartographic set does not include ZCTAs; they are published with the decennial vintage. Revisit when the Bureau publishes ZCTAs for the next vintage.
- `ref.boundary.world.country.geoboundaries` rev 1: Draft: the geoBoundaries site rate-limited the build environment (HTTP 429); the API and the license per country were not verified.
- `ref.boundary.world.country.ne110` rev 1: Bundled payload built and verified (M1).
- `ref.boundary.world.state.ne50` rev 1: Bundled payload built and verified (M1).
- `ref.context.us.hazard.fema-nfhl` rev 1: Draft: the FEMA data host did not answer from the build environment; nothing here is verified.
- `ref.context.world.coastline.ne110` rev 1: Bundled payload built and verified (M1).
- `ref.context.world.lakes.ne110` rev 1: Bundled payload built and verified (M1).
- `ref.crosswalk.us.county-cbsa.omb2023` rev 1: Converted the publisher's workbook to CSV (one row per county, FIPS joined as strings); 1,915 counties, SHA-256 of both files recorded.
- `ref.gazetteer.world.place.geonames` rev 1: Draft: the download host answers, but the license terms and the file layout were not read in this review.
- `ref.gazetteer.world.place.ne110` rev 1: Bundled payload built and verified (M1).
- `ref.infrastructure.us.hifld.cell-tower` rev 1: Draft: the HIFLD open data site answers, but its current availability and license terms were not read in this review.
- `ref.infrastructure.us.license.fcc-uls` rev 1: Draft: the FCC site refused automated requests from the build environment (HTTP 403); nothing here is verified.
- `ref.infrastructure.us.road.tiger-primary` rev 1: Verified the national archive (17,500 features).
- `ref.infrastructure.us.road.tiger-prisec` rev 1: Verified the Arizona file; other states use the same file pattern.
- `ref.infrastructure.us.tower.fcc-asr` rev 1: Draft: the FCC site refused automated requests from the build environment (HTTP 403); the download location and layout are not verified.
- `ref.map-type.choropleth` rev 1: Seed entry (draft).
- `ref.map-type.choropleth` rev 2: Active: the MAP-CART lints exist (M2); the check builds a choropleth and lints it clean.
- `ref.map-type.choropleth` rev 3: Adds chooses_when (message types and data shapes it serves) for ref-library select; pairs with the state boundary too.
- `ref.map-type.coverage-footprint` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.density-surface` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.dot-density` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.flow-line` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.locator-inset` rev 1: Active: the inset element exists and can be toggled; the layout moves it before it covers data.
- `ref.map-type.proportional-symbol` rev 1: Active: the renderer scales by area with a visible minimum, and MAP-CART-010 blocks any other scaling.
- `ref.map-type.rag-status` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.sector-coverage` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.map-type.site-map` rev 1: Active: categorical points render with shape redundancy and the confidentiality banner rule applies.
- `ref.map-type.small-multiples` rev 1: Draft: the renderer does not build this map type yet; the entry records when to choose it so selection can say it is not available.
- `ref.palette.categorical` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.palette.sequential` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.public-service.us.weather.nws` rev 1: Draft: the NWS GIS page answers, but the service endpoints and terms were not verified; M4b verifies public services one at a time.
- `ref.statistic.us.acs5.population` rev 1: Verified the variable B01003_001E exists in the 2024 5-year release and that the data endpoint now requires a key (HTTP 302 to the missing-key page). Data values were not fetched.
- `ref.statistic.us.coverage.fcc-nbm` rev 1: Draft: the FCC site refused automated requests from the build environment (HTTP 403); the data release layout is not verified.
- `ref.symbol-set.basic-shapes` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.template.16x9-slide` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.template.arch-d` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.template.letter-landscape` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.template.square-social` rev 1: Seed entry for a built-in capability; checked by the render tests.
- `ref.template.tabloid-landscape` rev 1: Seed entry for a built-in capability; checked by the render tests.
