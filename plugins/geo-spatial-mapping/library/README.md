# Reference library

Descriptions and recipes for the data, styles and map types this plugin can use, with a controlled vocabulary (`tags.yaml`) and entry types (`types.yaml`). It holds no client data, credentials or internal hostnames (MAP-LIB-009).

- **Read:** `scripts/ref_library.py select` ranks entries for a need and says why; `get` and `list` show entries.
- **Extend (anyone):** `ref_library.py add` writes a draft into the local overlay (`.geo-mapping/library/`). It asks for what it cannot verify.
- **Maintain (source tree):** `tools/ref_verify.py` and `ref_report.py` check and report; the `reference-refresh` pipeline proposes patches; `ref_library.py apply --approve --library src/library` applies a reviewed one; `tools/ref_release.py release` regenerates `index.yaml` and `CHANGELOG.md`, runs the release gate and bumps `LIBRARY_VERSION`.
- **Generated, do not edit:** `index.yaml`, `CHANGELOG.md`.
- **Services:** an entry with `delivery.mode: service` names a shipped, read-only service profile (`delivery.profile`, a file in `profiles/` beside `library/`) and a layer path under it; `service_query.py fetch --profile P --layer L` pulls it. A working-folder profile with the same name overrides the shipped one.

## Your own sources (3.7.0)

A source the plugin does not ship is a person's own: one entry file in their sources folder (`sources_dir:` in `~/.geo-mapping/config.yaml`,
else `~/.geo-mapping/sources/entries/data/`), read by every project in the order local, user, shipped. It is made and kept with the
`map-sources` skill (`source_add`, `source_test`, ...; `scripts/user_sources.py` on the command line). Differences from a shipped entry:
the id starts `user.` (MAP-SRC-001); `type` is a data type; `delivery.mode` is `service`, `fetch` or `user-supplied`, never `bundled`; a
service needs a `delivery.sample`; the maintainer fields (`maintenance.owner`, `reviewed_on`, `verify_by`, `url_verified_on`) are written by
the tools. Only `source_test` sets `status: active`, after one answer; the last test is kept in `tests/<id>.yaml` beside the entries, and a
change to the request, the reader or the credential block reads as a draft again (MAP-SRC-006). `overrides: ref.<id>` makes an active
source stand in for that shipped entry. A good one can be promoted into the shipped library with the steps below (its id renamed `ref.`):
5.20.0: `source_propose ID` (`user_sources.py propose ID`) writes that proposal for the person, one file with no key for the maintainer: the
entry renamed, set back to draft, its last test as evidence and the steps still to do. 5.20.0 also keeps style and method entries in the user
scope (`palette`, `symbol-set`, `template`, `map-type`, under `entries/style/` and `entries/method/`): they send nothing, so `add` checks them
and they are active at once; a palette names brand tokens, never a colour; `template: user.template.<...>` draws a map on one. A service whose
answer needs more than one request (pages, an asynchronous job, an OAuth client-credentials token) is `delivery.tool: adapter` with a
`delivery.adapter` block (`scripts/tool_adapters.py`).

A Socrata dataset is `delivery.protocol: socrata` with `socrata: {domain, dataset, location, format}`; `scripts/socrata.py` builds the SoQL
from plain options (select, where, group, within_box, within_polygon, order, limit).

## Geography vocabulary (tags.yaml version 2, M13)

The `geography` facet is a hierarchy, and every value names its `parent`:

| Level | Values | Aliases accepted |
|---|---|---|
| World | `world` | |
| Continent | `north-america` (members `us`, `ca`, `mx`) | `na`, `north america` |
| Country | `us`, `ca`, `mx` | `usa`, `united states`, `canada`, `mexico`, `méxico` |
| US state | `us-<postal>` for the 50 states, DC and Puerto Rico (`us-az`, `us-ca`, `us-tx` ...) | `us/state/<postal>` (the spelling before M13), the state's name in lower case (`arizona`) |
| Canadian province or territory | `ca-<postal>` for all 13 (`ca-on`, `ca-qc`, `ca-bc`, `ca-ab` ...) | `ca/province/<postal>`, the name in lower case (`ontario`, `québec`) |
| US Census region | `us/region/northeast`, `midwest`, `south`, `west`, and the informal `southwest`, each with a `members` list of postal codes | |

How selection reads it (`scripts/ref_select.py geo_cover`): an entry covers a request when its geography is the same value (exact), a region whose
members include the requested state (region), the requested value's country (country), `north-america` above it (continent) or `world`. Those
rank in that order. An entry narrower than the request never covers it: a `us-az` entry does not answer a `us` request, and a `us` entry does not
answer `ca-on`. Entries and requests may use any alias; both are resolved to the canonical value before matching. Mexican states have no value
yet: a Mexican request uses `mx`.

## What an entry needs

An entry needs: tags from the vocabulary, a `use_when` and an `avoid_when` that are concrete, a license class consistent with its flags, the join key and CRS, a URL only with `url_verified_on`, an owner, `reviewed_on` and `verify_by` within the type's cadence, and a changelog line for its current `rev`.

## What a source can give: `capability`

An entry says where its source has data and in what detail, as fields; `scripts/capability.py` is the one reader. The source sheet leaves out a
source that has nothing in the map's window or cannot be read for a window that wide, says why, and ranks a source that covers part of it
lower; the elevation chains and the build ask the same fields. Every field may be left out, and an entry whose geography tag says it all needs
no block. MAP-LIB-019 checks it.

| Field | Value | Example |
|---|---|---|
| `coverage` | `world`, `arctic` (60 N and up), `antarctica` (60 S and down), `bbox:W,S,E,N` in degrees, or `country:XX` (ISO codes, several with commas) | `country:US,PR,VI` |
| `buffer_deg` | How far past a country's outline it reaches, in degrees | `0.3` |
| `latitudes` | The parallels it stops at, south first, inside the coverage | `[-60, 82.75]` |
| `resolution_m` | Its finest cell in metres, and its coarsest where it is served in several | `[30, 90]` |
| `zoom` | The levels of a tile set, lowest first; a tile provider's `max_zoom` says it already | `[0, 15]` |
| `window_deg` | The widest window one read takes, in degrees; `delivery.window.max_span_deg` and `delivery.stac.max_span_deg` say it already | `6` |
| `hosts` | The hosts its bytes come from, when the addresses in the entry do not say | `[data.example.org]` |

A program that chooses a source reads them with `capability.of(entry)` (the block and what the delivery says, together),
`capability.share(entry, frame)` (the part of a lon/lat box it covers) and `capability.fits(entry, frame)` (whether it can serve the frame, and
the sentence that says why not).

## Promoting a local entry: a worked example (0.25.0)

A person's draft becomes a shipped entry only in the source tree, by the maintainer. Say a project described its market areas file:

1. **The person's draft.** In their project, `ref_library.py add --file markets.gpkg --request answers.json` reads the file (geometry, CRS,
   columns, extent, feature count, hash), takes the answers it cannot read (title, use_when, avoid_when, licence class) from the request, runs
   the library lint and writes `.geo-mapping/library/entries/data/<id>.yaml` as a `draft` in the local scope. `ref_library.py get <id> --scope local`
   shows it; it is used by that person only.
2. **Copy it into the source tree** as `src/library/entries/data/<id>.yaml` (`style/` or `method/` for those families). Remove the
   `_path` and `_scope` keys if the export carried them.
3. **Read what the draft could not.** The publisher's licence and terms page (record what was read and when in the changelog line), the
   download address with `url_verified_on`, `source.file_sha256` of the publisher's archive, the vintage and cadence. Fill
   `maintenance.owner`, `reviewed_on`, `verify_by` (within the type's cadence) and a `maintenance.check` (`http_head`, `http_get` or
   `feature_count_and_hash` with the expected `features`), so a refresh can verify it without a person.
4. **Decide the delivery.** `bundled` when the plugin ships the payload (the file under `src/assets/`, its `path` and `sha256`; only when the
   licence allows redistribution); `fetch` when each person downloads it once into their cache; `user-supplied` for licensed data.
5. **Status and revision.** `status: active` only when steps 3 and 4 are done; otherwise it stays `draft` and says what was not read.
   `rev: 1` with a changelog line for a new id; a new revision of an existing shipped id instead when the draft improves one.
6. **Check and release the library.** `python tools/ref_release.py check --today YYYY-MM-DD` (MAP-LIB-011 and 013 block), then
   `python tools/ref_release.py release --today YYYY-MM-DD`, which regenerates `index.yaml` and `CHANGELOG.md` and bumps `LIBRARY_VERSION`.
7. **Build and gate.** Build the editions, run the library tests and `tools/release_gate.py --steps library,editions,...`, then release the
   plugin with a new version.
8. **Tell the person to delete their local draft** once they have the new release: a local entry with the same id is read before the
   shipped one, so their old draft would keep standing in for it.
