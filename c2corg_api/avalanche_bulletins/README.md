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
- **Storage** (`store.py`, `weather.py`; PostgreSQL, migration `5e3c1a7b9d42`): `avalanche_bulletins` (each
  publication, `main_date`, `region_keys`), `avalanche_bulletin_regions` (the danger of each region each day, kept
  forever), the SLF weather; pruning (02:00) and compaction after 18 months (monthly).
- **Routes** (`../web/avalanche_bulletins.py`; `regions.py`, `cache.py`), cached in Redis:
  - `GET /avalanche-bulletins/regions/{id}/latest`: stored, else on demand from the service;
  - `GET /avalanche-bulletins/regions/{id}/{YYYY-MM-DD}`: stored only, 404 without;
  - `GET /avalanche-bulletins/regions/{id}/ratings?from&to`: the danger by day;
  - `GET /avalanche-bulletins/regions/{id}/latest/pdf`: the Météo-France PDF (the key stays on the server).
- Pull requests: storage and the day route [#2733](https://github.com/c2corg/v6_api/pull/2733); the feature
  [#2685](https://github.com/c2corg/v6_api/issues/2685); EAWS polygons, to find the regions server-side
  [#2684](https://github.com/c2corg/v6_api/issues/2684).

## UI ([c2c_ui](https://github.com/c2corg/c2c_ui))

- **The box** (`src/views/document/utils/boxes/AvalancheBox.vue`), for skitouring, snow_ice_mixed, ice_climbing and
  snowshoeing:
  - a **route**: the latest bulletin, the danger at the route's `elevation_max`, links to the official bulletin and
    YETI ([c2c_ui#5217](https://github.com/c2corg/c2c_ui/pull/5217));
  - an **outing**: the bulletin of its `date_start`, hidden until it is fetched; a 404 shows only *No avalanche
    bulletin stored for this day*; no official/YETI links for a past day (they show the latest bulletin)
    ([c2c_ui#5249](https://github.com/c2corg/c2c_ui/pull/5249)).
- **Regions** (`src/components/yeti/bulletin-regions.ts`, `findBulletinRegions`): the document's geometry (an outing
  without one: its routes') → the BRA zones → their EAWS region ids (`FR-16`, `CH-4231`...). Done in the UI until the
  API has the EAWS polygons.
- **API client** (`src/js/apis/avalanche-bulletin-service.ts`): `getLatestBulletins`, `getBulletinsOfDay` (404 → none),
  `pdfUrl`; the CAAML v6 types.
- **Display**: `src/components/yeti/avalanche-bulletin.ts` (danger at an elevation), `BulletinDetail.vue` (the
  bulletin; `historical` for a past day), and in YETI `SubPanelBra.vue` and `map-layers/AvalancheBulletinsLayer.vue`.

## Infra (docker_compose)

- The **scheduler** container (`make run-background-jobs`) harvests; the API containers read PostgreSQL and Redis.
- Switches, in the deployment's env (`config/env.default`): `harvest_enabled` (all harvesters, `false` by default), or
  one by one `harvest_meteofrance_enabled` / `harvest_caaml_enabled`. The partner outings have their own group switch
  (`harvest_partners_enabled`, on by default), so they can run while the avalanche harvest is off.
- Secret `METEOFRANCE_API_KEY`: 50 requests a minute, shared by the harvester (40 at most) and the on-demand PDFs.
  Without it, the Météo-France sources are disabled.
- Check: `GET /health` → `harvest["avalanche.meteofrance"]`, `harvest["avalanche.caaml"]` (sources, failing,
  last run).
- History starts when the harvest is switched on: the services only publish the latest bulletin, so a day not
  harvested can't be fetched later (except by copying the rows of another environment that harvested it).
