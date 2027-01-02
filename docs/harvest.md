# Harvesting (avalanche bulletins, partner outings, weather stations)

The scheduler (`make run-background-jobs`, `c2corg_api/scripts/jobs/scheduler.py`) fetches data from outside services
in the background and stores it in PostgreSQL, so that the API reads it from the database instead of asking the
services at each request. The first data harvested are the avalanche bulletins: the BRA of Météo-France (one per French
massif) and the CAAML v6 files of the EAWS services of the Alps and the Pyrenees (SLF, avalanche.report,
lawinen-warnung.eu, AINEVA, Lauegi...). The outings of the partner sites (skitour.fr, gulliver.it...) are harvested
the same way: see [partner-outings.md](partner-outings.md) and [Partner outings](#partner-outings) below, and so are
the observations of the mountain weather stations: see [weather-stations.md](weather-stations.md).

The code is in two parts:

- `c2corg_api/harvest/`: the generic part. `harvester.py` (what a harvester is), `policy.py` (when to fetch a source
  again), `runner.py` (the tick, the claims, the errors, the health status).
- `c2corg_api/avalanche_bulletins/`: the avalanche harvesters (`harvesters.py`), the requests and parsing shared with
  the on-demand fetch (`meteofrance.py`, `caaml.py`, `pyavacore.py`), the storage (`store.py`, `snow.py`,
  `weather.py`) and the read path (`regions.py`, `days.py`, `cache.py`, routes in
  `c2corg_api/web/avalanche_bulletins.py`, `avalanche_days.py` and `avalanche_regions.py`). `region_polygons.py`
  harvests the EAWS micro-region *polygons* (a different table, `avalanche_regions`: see "Avalanche regions" below),
  not the bulletins.

The tables are created by the migration `5e3c1a7b9d42` (`alembic_migration/versions/`; `avalanche_regions`:
`b3f0c6a2d7e1`; the snow and the trend: `d8a3f5c1e7b4`, see "Backfill of the snow and the trend" below). See the
[background jobs diagram](https://c2corg.github.io/v6_api/architecture/batch.html) (the scheduler, the harvest tick, the
harvesters and where a new one plugs in) and the
[backend diagram](https://c2corg.github.io/v6_api/architecture/backend.html).

## Scheduling

A **harvester** has **sources** (`avalanche.meteofrance:FR-03`, `avalanche.caaml:CH:fr`): one URL each, fetched and
stored on its own. Each source is a row of `harvest_sources`, whose `next_run_at` says when it is due.

The scheduler runs `harvest_tick` **every minute** (APScheduler, `max_instances=1`, `coalesce`: a tick still running
makes the next one wait). A tick:

1. every 10 minutes, **syncs** the sources: the sources a harvester lists and the table lacks are added (due now);
   those it no longer lists are disabled (`disabled_at`); a disabled source listed again comes back with its state.
2. **claims** the due sources (`next_run_at <= now`, not disabled, oldest first), with `SELECT ... FOR UPDATE SKIP
   LOCKED`: a source claimed by another scheduler is left to it. Claiming moves `next_run_at` 10 minutes later (the
   lease): a run that dies (crash, restart) is retried after it. At most 60 sources a tick, and at most
   `requests_per_minute` for a harvester with a quota.
3. fetches them in 4 threads, in **lanes by host**: at most 2 lanes for a host, each lane run in turn by a worker, so a
   service never gets more than 2 requests at once, and a slow service does not hold the others.
4. for each source, sends a **conditional GET** (`If-None-Match`, `If-Modified-Since`). A 304, or a content with the
   same SHA-256 as last time, stores nothing. A new content is kept as a payload, then stored by the harvester.
5. records the result and the next `next_run_at`, computed by `policy.next_run`.

```mermaid
flowchart TD
    tick([harvest_tick, every minute]) --> sync{10 min since<br/>the last sync?}
    sync -- yes --> syncsrc[sync_sources: add new,<br/>disable gone, re-enable back]
    sync -- no --> claim
    syncsrc --> claim[claim the due sources<br/>FOR UPDATE SKIP LOCKED<br/>next_run_at = now + lease]
    claim --> lanes[lanes by host, 2 per host,<br/>4 worker threads]
    lanes --> fetch[fetch: conditional GET]
    fetch -- 304 --> ok
    fetch -- error --> err[error_count + 1, last_error<br/>next_run_at with backoff]
    fetch -- content --> same{same SHA-256<br/>as last time?}
    same -- yes --> ok
    same -- no --> keep[keep the payload<br/>harvest_payloads, gzipped]
    keep --> store[harvester.store<br/>bulletins, danger, weather]
    store -- error --> err
    store --> ok[last_success, error_count = 0<br/>next_run_at = policy.next_run]
```

### The policy

Each harvester has a `Policy` (`harvest/policy.py`); the avalanche harvesters share `AVALANCHE_POLICY`:

- **Season**: from November 1st to June 30th. Out of season, one check a day, at the start of the first window.
- **Windows**: the times the services publish, Paris time: 07:00-10:00 and 15:30-19:00, a fetch every 15 minutes.
  Outside the windows, every 60 minutes (`default_every`), and never past the start of the next window.
- **After a publication**: once a window saw a new publication (`last_publication`), an update is still possible but
  rarer: every 60 minutes until the window ends (`after_publication_every`).
- **Backoff**: after errors, 15 minutes, doubled at each error up to 4 hours. An error never brings the next fetch
  closer than the schedule would.
- **Jitter**: up to 60 seconds added, to spread the fetches.

`requests_per_minute` bounds the sources a tick claims for a harvester: 40 for Météo-France, whose key allows 50
requests a minute, shared with the PDFs the API fetches on demand. The CAAML services have no quota.

### Switching it on

- `harvest.enabled` (`common.ini.in`, from `harvest_enabled` in `config/env.default`, `false` by default) switches on
  all the harvesters; `harvest.<name>.enabled` (`harvest.avalanche.meteofrance.enabled` from
  `harvest_meteofrance_enabled`, `harvest.avalanche.caaml.enabled` from `harvest_caaml_enabled`,
  `harvest.avalanche.pyavacore.enabled` from `harvest_pyavacore_enabled`) overrides it for one
  harvester: `true` or `false`, empty (the default) to follow `harvest.enabled`. The most specific switch set wins:
  for `partners.skitour`, `harvest.partners.skitour.enabled`, else `harvest.partners.enabled` (a group), else
  `harvest.enabled`. `config/env.default` sets `harvest.partners.enabled` to `true` (`false` in `env.test`): the
  partner sources run whatever `harvest.enabled`, unless switched off. `harvest.avalanche.regions.enabled`
  (`harvest_regions_enabled`, #2684) is on the same footing: `true` by default (`env.default`), since serving the
  micro-region polygons does not need a bulletin harvester switched on. Set them in an env file
  (`config/env.local`, or the one given with `make CONFIG=... load-env`), then `make load-env`.
  `harvest.weather.arpa_piemonte.enabled` is `false` by default (see "Weather stations (ARPA Piemonte)").
- With no harvester switched on, the scheduler registers none of the harvest jobs (tick, pruning, compaction).
- Without `METEOFRANCE_API_KEY`, the Météo-France harvester lists no source: its sources get disabled.
  `OPENAIP_API_KEY` does the same for `openaip.airspaces`, whose switch is off by default (see "Airspaces").
- `weather.meteofrance` (the weather stations, open files without key) is off by default too:
  `harvest.weather.meteofrance.enabled` (`harvest_weather_meteofrance_enabled`, `false` in `env.default`, whatever
  `harvest.enabled`). Switch it on once the tables are migrated: its first run reads two years of files, one
  département a minute, and stores about 1.5 million rows (see [weather-stations.md](weather-stations.md)).

## State and health

`harvest_sources`, one row by source:

| Column | |
| --- | --- |
| `id`, `harvester` | `avalanche.caaml:CH:fr`, `avalanche.caaml` |
| `next_run_at` | when it is due (indexed) |
| `last_attempt`, `last_success` | the last claim, the last fetch that went through |
| `last_change`, `last_publication` | the last new content, the last one holding a new publication |
| `error_count`, `last_error` | the errors in a row (0 after a success), the last one (1000 characters) |
| `etag`, `last_modified`, `content_sha256` | for the conditional GET, and to skip a content seen last time |
| `state` | JSONB a harvester keeps between two fetches (`Stored.state`) |
| `disabled_at` | no longer listed by its harvester: not fetched |

A disabled source is deleted 30 days later, with its payloads; its bulletins stay (`source_id` set to null).

`GET /health` has a `harvest` section: by harvester, its enabled `sources`, those `failing` (`error_count > 0`) and
`last_run`, the latest run that raised no error (column `last_success`), and `errors`: the first 20 failing source
IDs, sorted by ID (`failing` is the whole count). Detailed errors stay in the logs and database because they can
contain sensitive data. This is not a proof of data: a partner source
`disabled` for a missing key also runs without error. Its real state is in `GET /partner-outings/sources`. A failing source does not fail the health check (the last data is still read); `harvest` is
`null` if the query fails, `{}` while nothing is harvested.

## Raw payloads

Each new content of a source is kept gzipped in `harvest_payloads`, for debugging and to parse the history again: only
when it changed, once per content (a content seen again moves its `fetched_at`). `prune_harvest`, at 02:00, deletes the
payloads older than `Harvester.keep_payloads_days` (30 days; 0 keeps none).

## Avalanche storage

- **`avalanche_bulletins`**: the bulletins as published (CAAML v6 JSON, normalized as on demand), one row by
  publication and language (`provider`, `bulletin_id`, `lang`, `publication_time`). A publication changed by its service
  without a new time is updated in place. `main_date` is the day the bulletin is valid for; `region_keys` holds its
  regions and all the regions holding them (`AT-07-14-01`: `AT-07-14`, `AT-07`, `AT`), GIN-indexed, to find the
  bulletins of a region at any level.
- **`avalanche_bulletin_regions`**: the danger of each region on each day, from its latest publication of the day: the
  maximum rating (1-5), the ratings below and above the elevation bound, all the bands, the problems, the aspects and
  the `trend` (the first `tendencyType` of the `tendency` of CAAML, a list or an object: `decreasing`, `steady` or
  `increasing`, else null; it is the evolution after the day, so that of a bulletin of several days is on the last
  one only), and the `valid_start`/`valid_end` of the publication it is from (backfilled by the migration from
  `avalanche_bulletins.valid_start`/`valid_end` through the `bulletin` FK; null when that publication was already
  pruned, so the row is never current). A few hundred rows a day, **kept forever** for the history of the danger.
- **`avalanche_region_snow`** (`snow.py`): the snow of each region on each day, by `store.save` (also when only the
  weather changed). Two groups, each with the publication time it is from, a publication without one leaving it as it
  is:
  - the **new snow**, by elevation (`{elevation, min, max}`, cm in 24 h), observed or forecast
    (`new_snow_forecast`): Météo-France `newSnow` and `history.newSnow` (one elevation; the days up to the
    publication date, Paris time, and up to the last day of the history, are observed), SLF the `new_snow` of the
    weather periods, under the day the period ends (min = max; forecast as the period says);
  - the **snow cover**, Météo-France only, never forecast: the depth north and south by elevation and the lower
    limits of continuous snow cover (`limit_north`/`limit_south`; 0 means none, stored as null).

  In a group, observed figures replace forecast ones whatever their times, a forecast never replaces observed ones,
  and between two of a kind the latest publication wins (a correction at the same time too): the result does not
  depend on the order of the writes. A missing or negative figure is null or left out, never 0. **Kept forever**,
  untouched by the pruning and the compaction.
- **Day fan-out**: a bulletin whose validity spans several days (ICGC, Romania...) is stored for every day it covers,
  one row each, not only its `main_date` (`store.main_dates`, the same rule as pyAvaCore's `main_dates()`): the first
  day is the one after `valid_start` from 15:00 CET (an overnight bulletin), one more per full day of validity, until
  less than a day is left; `main_date` itself is always the last day written, whatever the computed run ends on. A
  later publication of the same region and day replaces the earlier one by `publication_time` (ties included), the
  other days of a multi-day bulletin untouched.
- **Superseded publications**: a publication whose regions are all in a later publication of the same provider,
  language and day is deleted after **7 days** (`prune_harvest`, 02:00).
- **Compaction**: the 1st of each month at 03:00, `compact_avalanche_bulletins` removes the bulky `customData` of the
  bulletins whose day is more than **18 months** old, and sets `compacted_at` (a partial index finds the others; a
  batch of 500 is committed at a time). Only the paths of `store.COMPACTED` go: `customData.MeteoFrance.weather`,
  `snowCover`, `newSnow` and `history` (the numbers and series), `customData.CH.aggregation`, `dangerRatingEvolution`
  and `weather`. The texts stay, with the ratings, problems, regions and times: the texts of Météo-France are in
  `customData.MeteoFrance` (`headline`, `dangerComment`, `naturalAvalanches`, `triggeredAvalanches`,
  `avalancheProneLocation`...), as `customData.ALBINA.mainDate`, the `dangerPatterns` of the Euregio and the
  `customData` of the ratings and tendencies (`maxDangerRating`). `avalanche_bulletin_regions` is untouched.
- **SLF weather**: SLF sends the weather of each micro-region (`customData.CH.weather`: 13 of the 17 kB of a
  bulletin), the same in every language. It is stored apart, and answered with the bulletins neither from the database
  nor on demand: `region_weather_hours` (temperature and snowfall limit by hour) and `region_weather_periods` (wind and
  new snow by day). The latest publication wins, a forecast hour becoming an observed one; a correction at the same
  publication time too; the other languages, the same, write nothing. `weather.weather()` reads it (no route yet).

### Backfill of the snow and the trend

The migration `d8a3f5c1e7b4` adds the table and the column empty. Fill them once from what is stored:

```sh
make backfill-avalanche-days
# or: python c2corg_api/scripts/jobs/backfill_avalanche_days.py <production.ini> [--batch 500]
```

(`jobs/backfill_avalanche_days.py`) reads by batches, one transaction each, the Météo-France bulletins, the SLF
weather periods, then the bulletin of each row of `avalanche_bulletin_regions`, with the functions of `store.save`.
Idempotent, and safe while the harvest runs. What cannot be found again stays empty: the trend of a row whose bulletin
was pruned, the snow of a compacted bulletin of Météo-France.

In a deployment, run the script in the API container, with `production.ini`. The harvest does not fill what was stored
before (a file unchanged since is not stored again): until the backfill, `/avalanche/days` has no snow for it and a
null `trend`.

### Past bulletins

The harvest only reads the latest bulletins. What the services keep of the past (checked on 2026-12-31 on a few days of
each season: "from" is the first day found):

| Service | Past bulletins | Imported |
| --- | --- | --- |
| Météo-France | XML and PDF from 2016-03-10, `files.data.gouv.fr/meteofrance/data/BULLETIN/BRA/`, Licence Ouverte 2.0 (none from the end of March to May 2020) | below |
| `CH` (SLF) | CAAML from October 2023 (`?activeAt=<time>`), CC BY 4.0; PDF from 1998 (slf.ch, "Archive") | no |
| `AT-07`, `IT-32-BZ`, `IT-32-TN` | CAAML v6 from 2018-12-04, by day, CC BY 4.0 | no |
| `AT-02` | the same address, in January 2025 and after | no |
| `IT-21`, `IT-23`, `IT-25`, `IT-34`, `IT-36`, `IT-57` (AINEVA) | CAAML v6 from 2024-11-26, by day, CC BY 4.0 | no |
| `AT-06`, `AT-08`, `DE-BY` | CAAML v6 in February 2025, not in February 2024 | no |
| `ES-CT-L` | CAAML v6 in February 2023, not in February 2022 | no |
| `NO`, `ES-CT` | their API answers past days: December 2017 and February 2019 at least | no |

### Import of the past bulletins of Météo-France

First deploy a UI which finds the regions of an outing with the polygons of its day
([c2c_ui#6021](https://github.com/c2corg/c2c_ui/pull/6021)): the bulletins show on the pages of the past outings as soon
as they are imported, and with the polygons of today some would be those of another massif.

```sh
# the days of the French xreports about snow and ice, then everything
python c2corg_api/scripts/jobs/import_meteofrance_archive.py production.ini --xreports
python c2corg_api/scripts/jobs/import_meteofrance_archive.py production.ini --from 2016-03-11
# development: make import-meteofrance-archive ARGS="--day 2021-02-11"
```

(`jobs/import_meteofrance_archive.py`, `avalanche_bulletins/bra_archive.py`.) A transaction by day the bulletins are
valid for, the latest first. For each massif: the last publication of the day before (of the four days before without
one: a note of several days may still be valid), and its amendments of the morning. Stored by `store.save_past`, with
the rules of the harvest, then compacted when older than 18 months.

- **Safe while the harvest runs**: a region that has a danger not from the archive on a day is never written. What was
  imported has `customData.MeteoFrance.archive` (`xml`, `pdf`: the addresses of its files).
- **Idempotent**: the days imported are skipped, without a request; `--replace` reads them again after a change of
  the parser. It exits 1 and names the days that failed (a file not read, or the archive not answering). For those
  partly imported, run it again with `--replace --day`.
- **Cost of everything**: about 2,200 days, 80,000 files and 14 GB to download (the files had images until spring
  2023), about 300 MB in the database. Not between 15:30 and 19:00, when the bulletins are published.
- **What the former files lack**: the avalanche problems until spring 2023. Their new snow is the range of the one or
  two sectors of the massif, their trend the arrow drawn in the PDF. The first and last bulletins of a season often
  have no danger.
- **Notes of several days**: the last ones of spring ("Information neige et avalanche", without danger) are often valid
  two or three days, and stored on the day imported only (`store.save_past`). As for any bulletin of several days,
  `/avalanche/days` has each day, `/avalanche/bulletins` the last one only.
- The bulletins of a past day are `immutable` for a week in the browsers: check some before importing more.

### Rebuild of the Norwegian bulletins (temporary)

The unrated days of NVE (see `NO` in "Services read through pyAvaCore") were first stored as bulletins, hiding the
real forecasts published before them. Once after deploying the fix, on each environment, when both the API and the
scheduler run the new image (the previous one could store them again), in the API container:

```sh
python c2corg_api/scripts/jobs/backfill_norway_bulletins.py production.ini [--from 2026-12-17]
# development only (development.ini): make backfill-norway-bulletins
```

(`jobs/backfill_norway_bulletins.py`) deletes the stored placeholders (no danger rating, and published at the start of
their own day) and restores the forecasts they hid, then asks NVE the days since 2026-12-17 (24 requests, a second
apart, `AvalancheWarningByRegion/Detail/{region}/2/{from}/{to}`) for those already pruned. It never deletes a
forecast. Idempotent; it exits 1 and names the regions NVE gave nothing for: run it again. Then check that
`GET /avalanche/days?from=<day>&to=<today>&regions=NO` has 24 rows a day with a `danger.max`. Delete the job, its
script and this section afterwards.

Do not run it around 02:00 (scheduler time), when the daily `prune_harvest` could delete a forecast being restored;
running it again afterwards is safe.

## Avalanche regions

The EAWS micro-region **polygons** (gitlab.com/eaws/eaws-regions, `public/micro-regions`), not the bulletins: a
different table (`avalanche_regions`), a different harvester (`avalanche.regions`,
`avalanche_bulletins/region_polygons.py`), and different routes (`GET /avalanche/regions` and
`/avalanche/regions/polygons`). Decision (#2684, #2685):
the API serves these polygons, not `@eaws/pmtiles` (used by the UI for the bulletins, c2corg/c2c_ui#5171): answering
"which avalanche region is a route/outing in" needs PostGIS, server-side.

- **Table**: `region_id`, `start_date`/`end_date` (half-open, `start_date <= day < end_date`, `end_date` null: still
  current; 166 EAWS features have no `start_date`, defaulted to `1900-01-01`), `names` (`{lang: name}`), `country`
  (the id prefix), `source` (the EAWS file, e.g. `ES-CT`: **never** derived from the id prefix — `ES-CT-L-04` is
  ICGC's, not Lauegi's `ES-CT-L`, which only publishes `L-01..03`), `geom` and `geom_simplified`
  (`geometry(MultiPolygon, 3857)`, the SRID of `documents_geometries`, GiST-indexed), `updated_at`. PK
  `(region_id, start_date)`: a region re-cut between seasons keeps its former polygon, a past day needs it.
- **Harvester** (`avalanche.regions`, its own switch, see "Switching it on"): weekly (`Policy(default_every=10080)`,
  no season, no window: a region is re-cut a few times a year at most), `keep_payloads_days = 0` (the files are a few
  MB, not worth keeping). One source per EAWS country file (all of them except `IT-MeteoMont`, whose regions mostly
  overlap AINEVA's: a documented gap, not a harvested one), plus one per language of `micro-regions_names`: the two
  kinds of sources are fetched and stored independently, so a names file harvested before or after the polygons of
  its regions converges either way (the `UPDATE` of `_store_names` merges into whatever rows already exist). A
  country file groups its features by `(id, start_date, end_date)` and unions the duplicates (a few ids of some files
  are split in several features of the same validity) before storing. Each feature is first normalised in Python
  (`_polygonal`): `shapely.force_2d` (IT-23, IT-25, IT-36, SI and FR mix 2D and 3D features, which PostGIS cannot
  collect into one coverage), `make_valid`, then only its polygonal parts are kept (a self-intersecting ring is made
  valid as a polygon plus a line, which a `MultiPolygon` column refuses); a feature with no polygon left fails the
  source with a `ValueError`. The staging insert keeps `ST_CollectionExtract(ST_MakeValid(ST_Force2D(...)), 3)` as a
  last guard. `geom_simplified` is `ST_CoverageSimplify` (PostGIS >= 3.4: the regions of a file tile each other, so
  simplifying them together avoids the slivers of a per-polygon simplify) when `ST_CoverageInvalidEdges` finds the
  coverage valid, else `ST_SimplifyPreserveTopology` (same tolerance, `0.0005°`). The current regions
  (`end_date IS NULL`) and the retired ones are two coverages checked and simplified apart (they overlap each other by
  construction), and any PostGIS error, the validity check included, falls back for its group instead of failing the
  source.
  The upsert never deletes a row.
- **Routes** (`web/avalanche_regions.py`):
  - `GET /avalanche/regions/polygons?date=&bbox=&simplified=&lang=` answers the regions valid on `date` (default
    today CET) as a GeoJSON `FeatureCollection` (`ST_Transform` to WGS84, coordinates rounded to 5 decimals); `bbox`
    (WGS84) filters by bounding box (`&&`, GiST); `properties.provider` is `null` for now (the coverage/provider
    registry is #2683/#2684 PR 3b); `properties.name` in the language asked, else English, else the region id.
  - `GET /avalanche/regions?lang=` answers `{"regions": [...]}`, the regions valid today (CET), with or without a
    bulletin, without geometry, by id: `id`, `name` (as above), `country`, `center` (`ST_PointOnSurface`), `bbox`,
    `service` (the service which publishes for it, from the same registry as the harvest: `id`, `name`, `url` in the
    language asked, `coverage` `bulletin` or `rating`; null when none we read covers it) and `hasPdf` (Météo-France).

  Both in Redis (`cache_avalanche_regions`), keyed by the parameters and `region_polygons.version` (the rows and the
  last `updated_at` of the period and box asked), with an `ETag` of the same key: kept an hour, a browser revalidates
  with `If-None-Match` after that.
- **#2685** ("which avalanche region is this route/outing in"): `region_polygons.regions_for_geometry(session,
  geometry, day)` answers the region ids a geometry intersects on a day (`ST_Intersects`), `geometry` being anything
  PostGIS accepts where a geometry column is expected — a WKBElement, or a column/subquery expression in the same
  SRID (3857) as `documents_geometries.geom`/`geom_detail`. Example, the regions of a route's `geom_detail`:

  ```python
  from sqlalchemy import select
  from c2corg_api.avalanche_bulletins.region_polygons import regions_for_geometry
  from c2corg_api.models.document import DocumentGeometry

  geom_detail = (
      select(DocumentGeometry.geom_detail)
      .where(DocumentGeometry.document_id == route_id)
      .scalar_subquery()
  )
  region_ids = regions_for_geometry(session, geom_detail, date.today())
  ```

  Not plugged into the route/outing answers yet (no field added to them by this PR): #2685 will call it when a
  route or outing is read or written, most likely storing the result (a day it was computed changes with the
  regions, not with the route) rather than joining at every read.

## Waypoint restrictions

The status and restrictions of the paragliding sites (#2806): a harvester (`restrictions.ffvl`,
`c2corg_api/waypoint_restrictions/ffvl.py`) and a table outside the wiki tables and their archives,
`waypoint_restrictions` (migration `4f2b8d6e1a93`), as decided on the issue.

- **Source**: the FFVL open data on data.gouv.fr (« Terrains de pratique de la FFVL », Licence Ouverte 2.0), one JSON
  file of all its sites (about 2,600, a few MB), republished every night under a new address: the harvester reads the
  dataset first (`DATASET_URL`), then the file. Once a day (`Policy(default_every=1440)`), no payload kept. A file of
  fewer than `MIN_SITES` sites is an error, not the end of the sites.
- **Matching**: a `paragliding_takeoff` or `paragliding_landing` whose `url` is the page of an FFVL site (a host
  `ffvl.fr` or `*.ffvl.fr`, the site id last in the path or as `suid`/`id` in the query), not merged. No matching by
  name or distance: a contributor links the two.
- **Table**: one row by waypoint and source (PK `(waypoint_id, source)`, FK on `waypoints` with `ON DELETE CASCADE`):
  `source_ref` (the FFVL `suid`), `status` (`actif`, `interdit`, `interdit_sauf_autorisation`,
  `actif_autorisation_systematique_requise`, `non_praticable_temporaire`), `restrictions`, `warnings`, `alert` (the
  texts as published: `restrictions`, `warnings`, `alert_msg`), `source_updated_at` (`last_modification_datetime`)
  and `fetched_at` (the last time the row was written).
- **Writes**: only the rows that changed, and the rows of the waypoints no longer linked are deleted; the cache
  version of those waypoints only is incremented, so their pages are answered again.
- **Read**: `GET /waypoints/{id}` (not in the editing view) of a take-off or landing has `restrictions`, a list of
  these rows (empty without any); the other waypoint types have no such key.
- **Switch**: `harvest.restrictions.ffvl.enabled` (`harvest_restrictions_ffvl_enabled`, empty: as `harvest.enabled`).

## Airspaces (openAIP)

The airspaces shown on the maps for free flight (c2corg/c2c_ui#5359), from openAIP (www.openaip.net, CC BY-NC 4.0:
credit openAIP wherever they are shown). The country exports of its site are signed links valid 24 hours: the
harvester reads its Core API instead (`GET https://api.core.openaip.net/api/airspaces?country=&page=&limit=`), with
the key of an openAIP account in the header `x-openaip-api-key`.

- **Key and switch**: `OPENAIP_API_KEY` (environment variable, never in an .ini or a file of the repository);
  without it, the harvester lists no source and its sources get disabled. `harvest.openaip.airspaces.enabled`
  (`harvest_openaip_airspaces_enabled`) is `false` in `env.default`, whatever `harvest.enabled`: switch it on once
  the key is set.
- **Harvester** (`openaip.airspaces`, `c2corg_api/airspaces/openaip.py`): one source per country (`FR`, `CH`, `IT`,
  `AT`, `ES`), weekly (`Policy(default_every=10080)`, an airspace changes with the AIRAC cycles at most), a country
  a tick (`requests_per_minute = 1`: each reads a few pages of 1000), `keep_payloads_days = 0`. The pages are read
  until openAIP gives no `nextPage` (at most 30). The payload is the airspaces sorted by id, so the runner skips a
  country whose airspaces did not change.
- **Kept**: the types that matter to free flight (restricted, danger, prohibited, CTR, TMZ, RMZ, TMA, TRA, TSA,
  ATZ, MATZ, gliding sector, MTA, CTA, aerial sporting or recreational activity (parachuting, winches, free flight:
  ENR 5.5), low altitude overflight restriction, LTA, MCTR: `KEPT_TYPES`) whose floor is below FL195, or
  unknown (better shown than missed). The vertical limits are stored as openAIP gives them (value, unit 0 m / 1 ft /
  6 FL, reference datum 0 GND / 1 MSL / 2 STD).
- **Table** `airspaces`: PK `(country, openaip_id)`, `geom` a `geometry(MultiPolygon, 3857)` (made valid, polygonal
  parts only, GiST-indexed). An airspace across a border is listed by both countries, one row each: each country
  deletes only its own rows, so one cannot remove what the other still lists; a reader takes one row by
  `openaip_id`. An airspace that did not change is not written (`updated_at` stays).
- **Guards**: an empty answer, or one without any airspace of a kept type (every country has CTRs), or none whose
  geometry is left a polygon (only `Polygon`/`MultiPolygon` are read), fails the source instead of deleting its
  airspaces (the polygons the answer brings are counted, not the rows already stored); so does an incomplete one (a
  page without `items`, or fewer distinct airspaces than its `totalCount`), or one slower than 5 minutes for all its
  pages (read by a thread given up when the time is out: the timeouts only bound each read); an HTTP
  error (401: a wrong key, 429: the rate limit of openAIP) fails it too,
  retried by the backoff (up to every 12 hours).
- **Tiles**: `GET /airspaces/tiles/{z}/{x}/{y}.mvt` (`web/airspaces.py`, `airspaces/tiles.py`) answers a Mapbox
  vector tile (`application/vnd.mapbox-vector-tile`) of one layer, `airspaces`: a polygon by airspace (`ST_AsMVT`,
  extent 4096, buffer 64), an airspace listed by two countries drawn once, with `openaip_id`, `name`, `type`,
  `icao_class` and the six limit columns. Empty under zoom 5 (whole countries per tile), no tile
  above zoom 12 (422: the map overzooms); `x`/`y` outside the zoom level: 400. Redis (`cache_airspace_tiles`), keyed by
  the tile and the version of the rows (their count and last `updated_at`), with an `ETag` of the bytes answered: kept a
  day, a browser revalidates with `If-None-Match` after that. Credit openAIP (CC BY-NC 4.0) wherever the layer is shown.
- **A box**: `GET /airspaces?bbox=minx,miny,maxx,maxy` (WGS84, at most 3 degrees wide and high, else 400;
  `airspaces/features.py`) answers the airspaces whose box overlaps it as a GeoJSON FeatureCollection (WGS84, 5
  decimals), each once, with the same properties as the tiles: for the notice of the airspaces a paragliding outing or
  route crosses (c2c_ui#5359), asked as the sensitive areas of Biodiv'Sports are, the page telling which ones its track
  or points really cross. Read as asked (an indexed query over a small box, no Redis), with an `ETag` of the airspaces
  answered, kept a day.

## Weather stations (ARPA Piemonte)

The snow stations of Piemonte, Liguria and the Aosta Valley, from the files behind ARPA Piemonte's app meteo3r.it
(`weather_stations/arpa_piemonte.py`; mapping, times, units and licences: [weather-stations.md](weather-stations.md)).
Not a documented API: what does not look as expected fails the source, and the stored data stays.

- **Switch**: `harvest.weather.arpa_piemonte.enabled` (`harvest_weather_arpa_piemonte_enabled`), `false` in
  `env.default`, whatever `harvest.enabled`. No key.
- **`weather.arpa_piemonte.stations`**: the list (`misureAnagrafica.json`), weekly. It keeps the stations with a snow
  sensor or a rain gauge from 800 m up (about 110 with snow; the number with a rain gauge only is not known) and their
  codes in the state of its source. A list with few snow stations, without
  one of the networks, or with half of a network gone, fails: nothing is disabled.
- **`weather.arpa_piemonte.observations`**: one source by code (`PIE_001`), its file of the last 3.5 days (about
  19 kB) every 2 hours, 10 a minute. No source before the list is read: the first ones come at the sync after it.
  Missed runs are caught up by the next one. Payloads are kept 7 days.
- **`weather.arpa_piemonte.archive`**: one source by Piemonte station, weekly, 2 a minute: the daily snow and weather
  of ARPA's documented API, from 1 January of the year before at first, into the days ([weather-stations.md](weather-stations.md)).

## Weather stations (other open data)

The harvesters of the other providers of [weather-stations.md](weather-stations.md), "The other open-data providers".
Each provider has its switch, `harvest.weather.<provider>.enabled` (`harvest_weather_<provider>_enabled`), `false` in
`env.default` whatever `harvest.enabled`; none needs a key. Switch them on one after the other, watching the memory of
the scheduler.

| Harvester | Sources | Schedule | Payloads kept |
| --- | --- | --- | --- |
| `weather.slf.imis` | `imis`: 4 files, some 5 MB | every 30 minutes | none |
| `weather.slf.study_plot` | `study_plot`: 2 files | every 30 minutes from 06:15 to 10:00 UTC, else 3 hours | 1 day |
| `weather.meteoswiss.stations` | `list`: 4 files | weekly | 1 day |
| `weather.meteoswiss.smn` | a station of the list, 10 a minute | every hour | 1 day |
| `weather.meteoswiss.nime` | a station of the list, 10 a minute | every hour from 03:30 to 10:00 UTC, else 6 hours | 7 days |
| `weather.arpa_lombardia.stations` | `stations`: the sensors | weekly | 1 day |
| `weather.arpa_lombardia.observations` | `data`: the sensors kept, one request | every 30 minutes | none |
| `weather.bolzano` | `stations`: 2 files, the latest values | every hour | 1 day |
| `weather.tirol` | `stations`: one file, the latest values | every hour | 1 day |
| `weather.geosphere.stations` | `stations`: the metadata | weekly | 1 day |
| `weather.geosphere.observations` | `data`: all the stations, one request | every 30 minutes | none |
| `weather.meteotrentino.stations` | `list`: the stations | weekly | 1 day |
| `weather.meteotrentino.observations` | a station of the list, 10 a minute | every hour (every day for a station without a snow, wind nor rain sensor) | none |
| `weather.meteotrentino.snow_plots` | `snow_plots`: 2 files | every 30 minutes from 7:00 to 12:00 (Trento), else 3 hours | 1 day |

## Read path and caching


The routes of the avalanche data are split by the lifetime of what they answer, joined on the region id:

| Route | Reads |
| --- | --- |
| `GET /avalanche/regions`, `/avalanche/regions/polygons` | `avalanche_regions` (see "Avalanche regions" above) |
| `GET /avalanche/days?date=latest` (default) | the latest current danger of every region, one row each (`days.latest`) |
| `GET /avalanche/days?date=` or `?from=&to=` | the danger and snow by day (`days.period`) |
| `GET /avalanche/bulletins?region=&date=latest` (default) | the stored bulletins of the latest day still valid (at most 3 days ago), else on demand |
| `GET /avalanche/bulletins?region=&date=YYYY-MM-DD` | the stored bulletins of a day, `[]` without |
| `GET /avalanche/bulletins/{region_id}/pdf` | the PDF of Météo-France, always on demand |

- **Stored bulletins** go through Redis (`cache_avalanche_bulletin`) under a key holding a version of the region and
  day (`store.version`: the rows, the last id, the last `updated_at`, set at each insert and change): a new
  publication, a correction at the same time or a pruning changes the key at once. Kept 10 minutes for a day not
  over, without expiry for a day over (answered with `Cache-Control: immutable`, a week; not when there is none, which
  a later harvest may change).
- **Days** too, keyed by region, period and `days.version` (the rows and the last `updated_at` of each table read,
  in the period asked, never a scan of the whole table): kept 10 minutes, `Cache-Control: max-age=300`, never
  `immutable` (a late harvest, a correction or the backfill changes a past day).
  `regions=` takes regions or ones holding others, at most 20; the period is at most 14 days for all the regions, 366
  with `regions`. `include=danger,snow` (danger by default). `date=latest` has the danger only: per region the newest
  day whose bulletin ended less than 2 days ago (its row may be over, see `validEnd`), a region with nothing current
  (not harvested, stale, pruned without a backfilled `valid_end`) left out rather than shown stale. A `date` is read
  as stored, whatever its staleness. The two halves of a row of a day do not speak of the same thing: `danger` is that
  of the day the bulletin is valid for, `snow` that of the day it fell or was measured. `groupId` is the `bulletin`
  FK as a string, a display hint only (`null` without a stored bulletin: the ratings-only hook of #2684, not
  implemented yet).
- **On demand**: a region with nothing stored still valid (not harvested yet, harvest off, the next bulletin not
  harvested yet) or a database error falls back to the services, as before the harvester, cached in Redis 10 minutes
  around the publications and an hour otherwise; the last copy is answered while the service fails. The database
  session is ended before: a slow service holds no connection. The answer has the shape of the stored one (without
  the weather of SLF), and a region holds its sub-regions the same way (`region_ids.region_keys`: `CH-4` holds
  `CH-4231`).
- The language asked, else English, else the one published, by provider.

## Avalanche services

`c2corg_api.avalanche_bulletins.caaml.SERVICES` (the native CAAML v6 ones, read by `caaml.py`) and the regions each
service covers (`region_registry.regions_of`/`service_for_region`) are **derived**, not hand-written:

- `eaws_metadata.py` reads `avacore/pyAvaCore.py.json`, a package data file shipped by the `pyavacore` dependency
  (itself a pinned copy of eaws-regions' `outline_properties/index.json`): one entry by EAWS id, each with the `aws`
  (services) publishing for it. A **native CAAML v6** service is picked by its `aws` **name** (ids repeat across
  entries: `IT-21`, `IT-23`... each list several `aws`), never by id, and only if its `api` URL contains `CAAMLv6`
  and it declares `api:lang` (else it is "not sane": `IT-25-SO-LI`'s only CAAMLv6-looking `aws` has none, dead on
  every language anyway). `LANG_OVERRIDES`/`_NATIVE_CAAML_OVERRIDE`/`_CUSTOM_KIND`/`_DEAD_AWS` hold the few verified
  exceptions to this metadata (Aragon's real languages, SLF not spelling "CAAMLv6", Météo-France staying on its own
  mapper, IT-25-SO-LI's dead entry); they are not meant to grow without a live check first (see below).
- `region_registry.py` reads `eaws_regions/*.json`, a pinned, trimmed copy of eaws-regions'
  `public/micro-regions_properties/*.json` (id and `end_date` only): the **explicit** region ids of each service,
  since a micro-region id does not always nest under the service id looking like its prefix (`ES-CT-L-04` is
  ICGC's, `ES-CT`, not Lauegi's, `ES-CT-L`). A region not listed itself but holding listed ones (`CH-11` holds
  `CH-1112`, `CH-1113`) resolves to their service through `region_ids.region_keys`, the same "holds" relationship the
  read path already uses, never through a prefix match on the service id.

### Adding a non-EAWS service (avalanche.ca, avalanche.org, NZ, Japan...)

The registry is open past the EAWS/pyAvaCore metadata: add an entry to `eaws_metadata.EXTRA_SERVICES`, merged after
the derived ones (overriding the same id if it collides). Give it directly, never assuming an EAWS id pattern or
tile:

```python
EXTRA_SERVICES = {
    'CA-BC': {
        'name': 'Avalanche Canada',
        'kind': KIND_CAAML6,  # or KIND_PYAVACORE (PR 2), or KIND_CUSTOM (its own mapper)
        'urls': {
            'en': 'https://www.avalanche.ca',
            'api': 'https://api.avalanche.ca/forecasts/{lang}/{region}.json',
            'api:lang': ['en', 'fr'],
        },
        'regions': ('CA-BC-01', 'CA-BC-02'),  # its own ids, not nested under any EAWS file
    },
}
```

`kind: caaml6` is read by `caaml.py` like any derived service (same `url_for`/`lang_for`); `pyavacore` is read by
`pyavacore.py` (below), `custom` by an own mapper (as `meteofrance.py`).

### Services read through pyAvaCore (`avalanche.pyavacore`)

The `kind: pyavacore` services publish no CAAML v6 (a JSON, XML or HTML of their own): `pyavacore.py` reads them with
the processors of pyAvaCore (`avacore/processor_*.py`: `parse_json` and the like turn the format of the service into
bulletins), while the request stays ours (the harvest framework: user agent, timeout, conditional `GET`, one source
by URL, lanes by host). The bulletins of the processor are exported as CAAML v6 (`Bulletins.to_json()`), given the
provider of the EAWS metadata when they give none (`caaml._normalized`) and `customData.ALBINA.mainDate`, then stored by
`store.save` under the EAWS ids, so `/avalanche/days`, `/avalanche/bulletins` and the coverage work as for any
service. Same `AVALANCHE_POLICY` (season, windows) as the CAAML sources, and its own switch
(`harvest_pyavacore_enabled`, see "Switching it on").

These services have **no on-demand fallback**: the stored bulletins are their only source (the on-demand fetch of the
read path knows Météo-France and the native CAAML services). A region with nothing stored has no row in
`/avalanche/days` and gets an empty list from `/avalanche/bulletins` (a 404 is for an unknown region only) until the
harvest fills the store again. On a database error, `/avalanche/days` and `/avalanche/bulletins?date=YYYY-MM-DD`
answer 503, and `date=latest` an empty list.

A service is a `Feed` of `FEEDS` (`id`, `lang` stored, `parse`, `keys`: one source each, none: a single source named
as the service). Sources are `<service>:<key>` (`avalanche.pyavacore:NO:NO-3011`) or the service (`avalanche.pyavacore:CZ`).
The bulletins of a region absent from the EAWS files (`region_registry`: `CZ-07` of Czechia) are left out: no polygon
draws them. Normally `customData.ALBINA.mainDate` is pyAvaCore's `main_date()` (the day after a bulletin's
validity starts at or after 15:00 local time, otherwise the date it starts). ICGC supplies an inclusive end date:
the adapter gives `store.main_dates` the last covered day and a midnight end boundary so all days are indexed.
Downloads are size-limited (4 MiB) and time-limited (30 s in all, so a slow stream cannot hold the tick), and XML with a DTD or entities is rejected.

- **`NO`** (NVE, <https://www.varsom.no>): one source by region, the 24 of `no_regions` of pyAvaCore, which are the 24
  current EAWS `NO-30xx` ids (type `A` regions of NVE; a test compares them with the region registry). The pinned
  `processor_NO` does *not* read NVE's bulk call (`RegionSummary/Simple`, danger level only, no texts or problems) but
  `AvalancheWarningByRegion/Detail/{region}/2/` (English), once per region: hence one source, one conditional request
  (NVE sends no `ETag`: an unchanged body is skipped by its SHA-256) per region. `avalanche.pyavacore` claims at
  most 12 sources per tick, with at most two concurrent requests per host. The adapter stores every actual forecast
  in the response (typically today and tomorrow), including a final forecast without a following tendency.
  `IsTendency` entries are never rated. A day NVE has not forecast yet is answered with a placeholder (level 0,
  "No Rating", published at 00:00 of that day): left out, and not used as a tendency, else it would be newer than the
  real forecast and hide it. Out of season every day is one: nothing is stored. Dates get separate bulletin IDs even
  when publication times are shared.
  Timestamps without an offset are interpreted in `Europe/Oslo`.
  The bulletin is stored as English, but NVE's detailed comments (`avalancheActivity.comment`,
  `snowpackStructure.comment`) are Norwegian only: they are kept as given, a better fallback than nothing (a client
  can translate them), and the text language is not recorded.
- **`IS`** (IMO, XML, English): one source; the areas without forecast (out of season) are skipped by the processor.
  Probed 2026-12-17: all four areas empty, so the test fixture of a forecast (`IS_forecast.xml`) is that answer with
  one area filled in by hand.
- **`CZ`** (Horská služba, JSON, Czech): one source; the regions are `CZ-04` and `CZ-06` (the answer also holds Beskydy,
  `CZ-07`, which is no EAWS region: left out). A bulletin is valid 24 hours from its publication in the morning.
- **`PL`** (GOPR, JSON, the English bulletins) and **`PL-12`** (TOPR, the Tatra, Polish): `PL-01`..`PL-03`, and
  `PL-12`. TOPR publishes one forecast for both current Tatra polygons (`PL-12-01` and `PL-12-02`); both get
  the same bulletin. Only the size-limited bulletin article is passed to the TOPR regex parser; missing required markup
  or ratings show as a failing source in `/health`.
- **`AD`** (SMA, XML): ratings only (a danger level by area, no text, no problem); `no_snow` out of season.
- **`ES-CT`** (ICGC, JSON, English): the Catalan Pyrenees, `ES-CT-L-04` and the other six, asked for today
  (`values={date};3`). Since the URL changes daily, it does not reuse conditional headers from a previous fetch.

Left out: `IT-MeteoMont` (also a pyAvaCore processor, but its regions overlap AINEVA's, see "Avalanche regions"),
`FI`, `GB`, `SE`, `UA` and `IT-25-SO-LI`, which no issue asked for yet: add the `Feed`.

### Bumping `pyavacore`

Pin a new commit archive in `pyproject.toml` (`uv lock -P pyavacore` after changing the URL, hash-locked, no git
needed in `docker/Dockerfile`), then re-run the derivation (`eaws_metadata.native_services()`) and **probe every
declared language of every derived service live** (a plain `GET`, 200 kept, 404 dropped via `LANG_OVERRIDES` or
`_DEAD_AWS`, anything else investigated) before trusting the new metadata: upstream services have shipped wrong
`api:lang` lists before (Aragon).

### Updating the region files

Fetch the tag/commit to use from <https://github.com/eaws-regions/eaws-regions>, then for each
`micro-regions_properties/<id>_micro-regions.json`, write `c2corg_api/avalanche_bulletins/eaws_regions/<id>_micro-
regions.json` keeping only `id` and (when present) `end_date`:

```python
import json

src = json.load(open('micro-regions_properties/CH_micro-regions.json'))
dst = [{'id': e['id'], **({'end_date': e['end_date']} if e.get('end_date') else {})} for e in src]
json.dump(dst, open('c2corg_api/avalanche_bulletins/eaws_regions/CH_micro-regions.json', 'w'))
```

Use the same tag/commit as the pmtiles the UI self-hosts, so the region ids line up.

## Adding a harvester

The *Next harvester*, *Next service* and *Next tables* boxes of the
[background jobs diagram](https://c2corg.github.io/v6_api/architecture/batch.html) show where it plugs in.

1. Subclass `Harvester` (`c2corg_api/harvest/harvester.py`) with a `name`, a `policy`, `sources()`, `url()`,
   `fetch()` and `store()`; set `requests_per_minute` if the service has a quota and `keep_payloads_days`.
2. `store()` writes with the session it is given, never `DBSession`: the runner commits it with the state of the source,
   or rolls both back. Return `Stored(published=True)` when there was a new publication (it slows the polling down).
3. Add it to `runner.harvesters(settings)` (`settings`: the .ini settings, for a harvester configured by them).
4. Add its tables to `c2corg_api/models/` (imported by `models/__init__.py`) and an alembic migration.
5. Add `harvest.<name>.enabled = {harvest_<name>_enabled}` to `common.ini.in` and `harvest_<name>_enabled=""` to
   `config/env.default` (empty: as `harvest.enabled`).
6. Test it with a fake service (see `c2corg_api/tests/harvest/`), and add its pruning to a job if its data grows.

```python
import requests

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy

class SnowHeightHarvester(Harvester):
    name = 'snow.stations'
    policy = Policy(default_every=60)
    keep_payloads_days = 7

    def sources(self):
        return ['north', 'south']

    def url(self, source):
        return f'https://example.org/stations/{source}.json'

    def fetch(self, source, state):
        response = requests.get(
            self.url(source), headers=state.conditional_headers(), timeout=(3, 10)
        )
        return Payload.of(response)  # raises NotModified on 304

    def store(self, session, source, payload):
        rows = parse(payload.content)
        new = save_rows(session, rows)  # with `session` only
        return Stored(published=new)
```

## Operations

- `METEOFRANCE_API_KEY` (environment variable): the key of the Météo-France DPBRA API, 50 requests a minute, shared by
  the harvester (40 a tick at most) and the on-demand fetches.
- Errors are logged as warnings (`Harvesting <source> failed`), and kept in `harvest_sources.last_error`.
- To run one tick by hand (the scheduler may run meanwhile: SKIP LOCKED keeps them apart):

  ```sh
  uv run --frozen python - <<'EOF'
  from sqlalchemy import engine_from_config
  from c2corg_api.config import get_appsettings
  from c2corg_api.harvest import runner
  from c2corg_api.models import DBSession

  settings = get_appsettings('development.ini')
  DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))
  runner.harvest_tick({**settings, 'harvest.enabled': 'true'}, workers=1)
  EOF
  ```

  It fetches only the due sources: to fetch some now, `UPDATE guidebook.harvest_sources SET next_run_at = now() WHERE
  harvester = 'avalanche.caaml';` first. An individual `.enabled` switch can override the global setting;
  use `harvest.avalanche.caaml.enabled` or `harvest.avalanche.pyavacore.enabled` to explicitly enable them.
  One tick is limited to 60 sources total and 12 pyAvaCore sources. Run subsequent ticks a minute apart to drain
  a full backlog.

## Partner outings

The partner outings (`c2corg_api/partners/`, [partner-outings.md](partner-outings.md)) were first harvested by an
APScheduler job of their own. They now run on this framework; this section records the comparison and the choices.

| | Avalanche harvester (this framework) | Partner job (before) | Now |
| --- | --- | --- | --- |
| Scheduling | `harvest_tick` every minute, `next_run_at` by source, claims `SKIP LOCKED` with a lease, lanes by host | an interval job running every source in turn | the tick: a harvester `partners.<name>` by adapter, one source (`partners.skitour:outings`) |
| Switches | `harvest.enabled`, `harvest.<name>.enabled` | `partners.enabled`, `partners.sources` | `harvest...enabled`, with groups: `harvest.partners.enabled`, `harvest.partners.<name>.enabled` |
| Backoff | `Policy`: from `backoff_min`, doubled up to `backoff_max` | after 3 failures, 2 x to 16 x the interval | the policy: from the interval up to 16 x (`partners.interval_minutes`) |
| Status, health | `harvest_sources` (errors, last success); `/health` `harvest` | `partner_sources` (`ok`, `degraded`, `blocked`, `down`, `failing`, `disabled`); `/health` `partners` | `/health` `harvest` only; `partner_sources` stays the domain status of `/partner-outings/sources` (API unchanged) |
| State | `harvest_sources.state`, ETag, SHA-256; `harvest_payloads` | `partner_sources.cursor`, `partner_lookups` | unchanged: the cursor is committed with the outings; `harvest_payloads` keeps a JSON summary of each run (7 days) |
| Fetching | one URL a source, a conditional GET, `Payload` then `store(session)` | an adapter pages and looks up routes in the database while it fetches | `PartnerHarvester.fetch` runs the whole source (`run_source`) and returns the summary; `store` only reads it |
| HTTP | `requests.get` with a user agent and a timeout; 2 requests at once by host | `partners.transport.HttpTransport`: user agent, delay between requests by host, budget by run, timeouts, `classify` (401/403/429 and challenge pages: blocked; 5xx, timeouts: down) | unchanged for now (follow-up below) |
| Tests | `requests.get` mocked, fixture files for the parsers | `FixtureTransport` (recorded answers, manifests), `RecordingTransport` and the `record`/`shapes` CLI, opt-in live tests | both kept |

Choices:

- **One framework.** The tick, the claims, the lanes, the policy, the switches and the health check are this
  framework's. The partner interval job and its backoff are gone; the purge of the partner rows stays a job of its own,
  scheduled even with the harvest off (it expires the lookup cache; the outings only when a retention is set), with a
  job marking the sources switched off `disabled` when the scheduler starts.
- **Why `fetch` stores.** An adapter makes several requests (pages, route lookups cached in `partner_lookups`) and
  normalises the outings: there is no single content to hash and store later. The partner run keeps its own
  transaction (outings, lookups, cursor and status together); a failed run raises `PartnerRunFailed` (`blocked: HTTP
  403...`, secrets masked) so that the runner counts the error and backs off.
- **The pure adapter contract stays partner-specific.** `HarvestedOuting` and `Adapter.fetch(ctx)` model outings;
  a bulletin is a file fetched with a conditional GET, which `Harvester` already fits. What both could share is the
  transport layer below them.
- **Follow-up: one polite HTTP transport.** Move `HttpResponse`, `classify`, `HttpTransport`, `FixtureTransport` and
  `RecordingTransport` (and `SourceBlocked`/`SourceDown`) from `c2corg_api/partners/transport.py` to
  `c2corg_api/harvest/transport.py`, re-exported by the old module so that the adapters keep their imports; then let
  the avalanche harvesters fetch through it (a `Payload` from an `HttpResponse`, conditional headers passed through)
  and test them on recorded manifests instead of mocks of `requests.get`. A blocked or down service would then be
  told apart in `harvest_sources` too. Not done here: it changes the avalanche code and the imports the adapters
  under development rely on.
