# Avalanche bulletins

The avalanche risk of routes and outings on camptocamp.org, and the bulletins of YETI: the danger of the EAWS regions,
from bulletins the API harvests and stores. Tracking:
[c2c_ui#5174](https://github.com/c2corg/c2c_ui/issues/5174).

**Architecture:** [harvesting (`docs/harvest.md`)](../../docs/harvest.md) ·
[background jobs and harvesters diagram](https://c2corg.github.io/v6_api/architecture/batch.html) ·
[backend diagram](https://c2corg.github.io/v6_api/architecture/backend.html)

## Backend (this package)

- **Harvesters** (`../harvest/`, `harvesters.py`): `avalanche.meteofrance` (the BRA of each French massif,
  Météo-France DPBRA API) and `avalanche.caaml` (CAAML v6 of the EAWS services: SLF, avalanche.report, AINEVA,
  Lauegi...). A `harvest_tick` every minute fetches the due sources, more often in the publication windows, November
  to June. Requests and parsing shared with the on-demand fetch: `meteofrance.py`, `caaml.py`.
- **Storage** (`store.py`, `snow.py`, `weather.py`; PostgreSQL, migrations `5e3c1a7b9d42`, `d8a3f5c1e7b4`):
  `avalanche_bulletins` (each publication, `main_date`, `region_keys`), `avalanche_bulletin_regions` (the danger of
  each region each day and its trend, kept forever), `avalanche_region_snow` (the new snow, depth and limits by day,
  kept forever), the SLF weather; pruning (02:00) and compaction after 18 months (monthly). After the second
  migration, `make backfill-avalanche-days` once.
- **Routes** (`../web/avalanche_*.py`; `regions.py`, `days.py`, `region_polygons.py`), cached in Redis, joined on the
  region id:
  - `GET /avalanche/regions?lang=`: the regions of today, their service, centre and bounding box;
    `/avalanche/regions/polygons` their GeoJSON;
  - `GET /avalanche/days?date=|from=&to=&regions=&include=danger,snow`: the danger and snow by day;
  - `GET /avalanche/bulletins?region=&date=latest|YYYY-MM-DD&lang=`: the CAAML bulletins (`latest`: stored, else on
    demand from the service);
  - `GET /avalanche/bulletins/{region_id}/pdf`: the Météo-France PDF (the key stays on the server).
- Pull requests: storage and the day route [#2733](https://github.com/c2corg/v6_api/pull/2733); the feature
  [#2685](https://github.com/c2corg/v6_api/issues/2685); EAWS polygons, to find the regions server-side
  [#2684](https://github.com/c2corg/v6_api/issues/2684).

## UI ([c2c_ui](https://github.com/c2corg/c2c_ui))

- **The box** (`src/views/document/utils/boxes/AvalancheBox.vue`), for skitouring, snow_ice_mixed, ice_climbing and
  snowshoeing:
  - a **route**: the latest bulletin, the danger at the route's `elevation_max`, links to the official bulletin and
    YETI ([c2c_ui#5217](https://github.com/c2corg/c2c_ui/pull/5217));
  - an **outing**: the bulletins of its `date_start`; the box is shown only once one is there; no official/YETI
    links (they show the latest bulletin) ([c2c_ui#5249](https://github.com/c2corg/c2c_ui/pull/5249)).
- **Regions** (`src/components/yeti/bulletin-regions.ts`, `findBulletinRegions`): the EAWS micro-regions
  (`/avalanche/regions/polygons`, fetched by `src/js/apis/avalanche-regions.ts`) which the document's geometry (an
  outing without one: its routes') crosses, with a small buffer: those of today for a route, those of its day
  (`date=`) for an outing. Regions are re-cut between seasons, sometimes under the same ids (the French massifs on
  2026-11-01).
- **API client** (`src/js/apis/avalanche-bulletin-service.ts`): `getBulletins`, `pdfUrl`, `getLatestDays`,
  `getSnowDays`, `getRegions`, `getRegionPolygons`; the types of the answers, CAAML v6 included.
- **Conditions page** (`/conditions`, `src/views/portals/conditions/`): the latest danger, its trend and the snow of
  every region in a table; an open row shows its bulletin and the recent outings (`/partner-outings?region=`).
- **Display**: `src/components/yeti/avalanche-bulletin.ts` (danger at an elevation), `BulletinDetail.vue` (the
  bulletin; `historical` for a past day), and the map layer `src/components/yeti/maplibre/bulletins-overlay.ts`
  (the danger of each region, from `/avalanche/days?date=latest`).

## Infra (docker_compose)

- The **scheduler** container (`make run-background-jobs`) harvests; the API containers read PostgreSQL and Redis.
- Switches, in the deployment's env (`config/env.default`): `harvest_enabled` (all harvesters, `false` by default), or
  one by one `harvest_meteofrance_enabled` / `harvest_caaml_enabled`. The partner outings have their own group switch
  (`harvest_partners_enabled`, on by default), so they can run while the avalanche harvest is off.
- Secret `METEOFRANCE_API_KEY`: 50 requests a minute, shared by the harvester (40 at most) and the on-demand PDFs.
  Without it, the Météo-France sources are disabled.
- Check: `GET /health` → `harvest["avalanche.meteofrance"]`, `harvest["avalanche.caaml"]` (sources, failing,
  last run).
- History starts when the harvest is switched on, as it only reads the latest bulletins. Many services keep an archive
  the past days can be imported from: see
  ["Past bulletins"](../../docs/harvest.md#past-bulletins) in `docs/harvest.md`. Météo-France has an import
  (`bra_archive.py`, `../jobs/import_meteofrance_archive.py`), back to March 2016. For a service not listed there,
  assume that a day not harvested is lost.
