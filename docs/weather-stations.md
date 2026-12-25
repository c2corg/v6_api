# Weather stations

Snow depth, temperature, wind and precipitation of the mountain stations, harvested from their providers by the
framework of [harvest.md](harvest.md) into one model, for the maps, the charts and the snow of a route. Code:
`c2corg_api/weather_stations/` (`model.py`: what a harvester gives; `store.py`: the writes), tables:
`c2corg_api/models/weather_station.py`.

## One model, nothing lost

The providers measure about the same things, but not in the same unit, at the same cadence, nor with the same
meaning. Two layers reconcile them:

- **Columns** for what we draw, compare and search: one unit and one meaning, whatever the provider. A column is null
  when the provider does not give *that* measure: a near one goes in `extra`, never in the column.
- **`extra`** (JSONB) for everything else in the record, under the **names and in the units of the provider**. A field
  used enough to be queried across providers becomes a column, filled from `extra` by a migration.

The rule a harvester is tested on: **every non-empty field of the source is found again**, from a column (by a
conversion that can be reversed) or from `extra`. What can be computed again from the rest is the only exception, and
is listed below.

## Routes

`GET /weather-stations`: a GeoJSON `FeatureCollection` (WGS84). Only the stations with an observation in the last 7 days,
unless `active=false`. Filters, all optional: `bbox=west,south,east,north`, `snow=true` (has a snow depth sensor;
`false`: no filter), `elevation_min=<m>` (leaves out the unknown elevations), `near=<lon>,<lat>` (nearest first, adds
`distance`, in metres) and `limit` (1 to 100, with `near`; ignored without). Without `near`, the features are by id.

```json
{"type": "Feature", "id": "meteofrance:06073005",
 "geometry": {"type": "Point", "coordinates": [7.15, 44.18]},
 "properties": {
   "id": "meteofrance:06073005", "provider": "meteofrance", "network": null, "code": "06073005",
   "name": "ISOLA 2000", "country": "FR", "elevation": 1912, "kind": "automatic",
   "sensors": ["snow_depth", "temperature"],
   "metadata_url": "https://...", "attribution": "Météo-France", "license": "Licence Ouverte 2.0",
   "last_observation": "2026-12-24T03:00:00Z",
   "latest": {"snow_depth": {"value": 52, "time": "2026-12-24T03:00:00Z"}}}}
```

`sensors` lists what the station measures, among `snow_depth`, `temperature`, `wind`, `humidity` and `precipitation`
(`model.SENSORS`): no other value.

`GET /weather-stations/{id}/observations?days=7` (1 to 30, back from now): the properties of the station, and the series
as arrays of one length, at the cadence of the provider. A suspect value is null. Only the variables the station has:

```json
{"station": {"id": "meteofrance:06073005", "name": "ISOLA 2000", "...": "as above"},
 "times": ["2026-12-24T02:00:00Z", "2026-12-24T03:00:00Z"],
 "series": {"snow_depth": [52, 52], "temperature": [-1.2, -1.4]}}
```

The variables are the columns of the table below (`new_snow` comes with `new_snow_hours`, in `series` and in `latest`).
A variable is in `series` when the station has a value of it in the days asked, and `latest` when it ever had one: a
reader must not expect a key. A time without any column value (a row with fields of `extra` only) is left out. An
unknown station: 404; a known one without observations in those days: `"times": []` and `"series": {}`. Units are those
of the table: the UI converts the wind to km/h. Times are UTC.

An invalid `bbox` or `near`: 400 (`errors`, as the other routes); another invalid parameter: 422; the database
unreachable: 503. Both answers have an `ETag` and `Cache-Control: public, max-age=600`, and are kept up to an hour in
Redis, under a key that changes as soon as a harvest writes something of the stations.

## Observations: `weather_observations`

One row by station and time, **at the cadence of the provider** (an hour, 30 minutes, twice a day): an hourly or daily
series is made when reading, not when storing. `time` is the end of the measure, with its time zone.

| Column | Unit | Météo-France (hourly CSV) | ARPA Piemonte (`misure_<id>.json`) |
| --- | --- | --- | --- |
| `time` | | `AAAAMMJJHH`, UTC | `DATA_ORA`, local time, see below |
| `snow_depth` | cm | `NEIGETOT` | `HS` |
| `snow_depth_checked` | cm | | `HS_V`, at the time of `DATA_ORA_HS_V` |
| `new_snow`, `new_snow_hours` | cm, h | `HNEIGEF` (6), else `HNEIGEFI3` (3), else `HNEIGEFI1` (1) | |
| `temperature` | °C | `T` | `T` |
| `temperature_min`, `temperature_max` | °C | `TN`, `TX` (of the hour) | |
| `wind_speed`, `wind_direction` | m/s, ° | `FF`, `DD` (10 min mean, at 10 m) | `VV` / 3.6, `DD` |
| `wind_gust`, `wind_gust_direction` | m/s, ° | `FXI`, `DXI` (max of the hour) | `VVR` / 3.6, `DDR` |
| `humidity` | % | `U` | `RH` |
| `precipitation_1h` | mm | `RR1` | `P_1H` |
| `suspect` | | the variables of quality code 2 | |
| `extra` | | the other fields; `Q`: the quality codes | the other series |

- **Doubtful values** are kept in their column and named in `suspect`: by the provider, or by the ranges of
  `model.PLAUSIBLE`. The charts, `latest` and the summaries leave them out.
- **Quality codes** of Météo-France (one by field): `extra.Q` is `{"*": <the most frequent of the row>, "<field>":
  <code>}`, the fields being only those that differ, those that have a code but no value, and those with a value but no
  code (`null`). A field with a value and not listed has the code `*`.
- **ARPA times** are local: the last value of a file is ahead of UTC. In winter that is UTC+1. Whether they follow
  the summer time is **to be confirmed before the end of March**; the store refuses a time in the future, so a wrong
  zone fails the source instead of shifting the series.
- **`DATA_ORA_HS_V`/`HS_V`** are a series of their own, of 7 days: not aligned with `DATA_ORA`.
- **ARPA rows overlap**: `P_1H` is given every 30 minutes for the hour before. A sum takes the rows on the hour.
- **Not stored**, computed again from the rest: ARPA `P_3H` and `P_24H` once their hours are stored, `DATI_STAT`
  (the extremes of the day). `I`, `I_STATO` (rivers) are out of scope.

## Stations: `weather_stations`

- `id` is `<provider>:<code>`: `meteofrance:06073005`, `arpa_piemonte:PIE_001`.
- **Which ones**: from 800 m up, with a snow depth or a wind sensor (snow depth only for ARPA, a request by station).
  A snow station without a known elevation is kept.
- `network`: ARPA Piemonte relays Liguria (`LIG`) and the Aosta Valley (`VDA`): `attribution` credits the network,
  not only the relay.
- `kind`: `manual` for the stations read by an observer (the ski patrols of the Météo-France `_NIVO` and `-S-` ones),
  once or twice a day: a chart draws points, not a line. The codes do not tell (`06153400` is an automatic Nivôse): it
  is found from the number of observations a day.
- `latest`: each variable with **its own time**: a snow sensor may stop hours before the thermometer. A value
  withdrawn by a correction gives way to the one before. `last_observation` is the time of the newest of them: a
  station that only sends doubtful values, or fields of `extra`, has nothing to show and is not active.
- `extra`: what the provider says of the station (ARPA `NOTE_STAZ`: rain gauge out of order, snow data blanked in
  summer...).
- The same site in two feeds stays two stations: a reader may group them by distance, the store does not.

## Days: `weather_observation_days`

One row by station and day (Europe/Paris), **kept forever**; the observations are kept 30 days. Computed from
the observations before they are pruned (`source = 'observations'`), or read from the archive of a provider
(`archive`: ARPA `dati_giornalieri_nivo`), which does not replace the first.

Computed by `weather_stations/days.py`, for all the providers; the suspect values are left out. What is read at a time
(the depth, the temperature, the wind, the humidity) counts for the day of that time; what is measured over the hour
before (the precipitation, the extremes, the gust, the new snow) for the day that hour is in: the row of midnight ends
the day before.

- `observations`: the rows of the day with a reading (a column other than `snow_depth_checked`); a day without any
  row has no summary.
- A day whose rows have **no reading** (ARPA gives the checked depth of 7 days, the rest of 3.5) is not a computed one:
  `observations` null and `source = 'archive'`, added only where there is no row yet, so that the archive of the
  provider and later readings replace it.
- A day computed from observations replaces an `archive` row, but keeps its `new_snow_24h` when the observations give
  none.
- `snow_depth`: the reading of the morning (`snow_depth_checked` first, else the last one up to 08:00).
  `snow_depth_min`, `snow_depth_max`: of `snow_depth`.
- `new_snow_24h` is **measured** by the provider: the measures of the day that cover 24 hours without overlap, else
  null. A rise of the snow depth is not the same (it settles, it drifts): a figure computed from the depth has another
  name wherever it is shown. Météo-France measures over 6 hours, at 06:00 and 12:00 UTC at most: its days have none
  today.
- `temperature_min`, `temperature_max`: of the extremes of the hours, of the readings without them (ARPA);
  `temperature_mean`, `wind_speed_mean`, `humidity_mean`: of the readings.
- `precipitation`: the sum of the rows on the hour.
- `wind_direction_main`: the compass sector (16 of 22.5°, as ARPA's `settore_prevalente`) with the most readings,
  calms aside; on a tie, the windier one. Not a mean of the degrees, which would give south for winds from 350° and
  10°, and nothing meaningful for the two opposite winds of a valley (day and night).
- `wind_direction_main_share`, `wind_calm_share` (%): how much of the day the wind came from that sector (a steady or
  a shifting wind), and was calm, under 0.3 m/s (Beaufort 0). The archive of ARPA gives both as minutes of the day.
- The daily figures are those every provider can give, its archive included: no direction of the strongest wind,
  which the archive of ARPA does not have.

The job `maintain_weather_observations` (`jobs/weather_stations.py`, daily at 02:30, with the harvest on) computes again
the days of every station which are still kept (further back when its last summary is older), then deletes the
observations older than 30 days, station by station, never one whose day has no summary. A harvester may write days
too, as it reads them.

## Volume

449 stations of the two providers by the rule above (340 of Météo-France, 180 of them manual, and 109 of ARPA):
about 9,100 observations a day, so 270,000 rows and 120 MB with the index for 30 days (extrapolated from 436 bytes a
row, measured on 2026-12-24; more than half of it is `extra`). No partitions:
the pruning goes by station, through the primary key, and the vacuum gives its space to the new rows.

The scheduler runs on a VM of 1 GB without swap: a file of Météo-France is about 200 MB once unzipped, so it is read as
a stream (`save_observations` takes a generator).

## Météo-France (`weather.meteofrance`)

`weather_stations/meteofrance.py`, switched on by `harvest.weather.meteofrance.enabled` ([harvest.md](harvest.md)).

- **Files**: one by département,
  `https://meteofrance.s3.sbg.io.cloud.ovh.net/data/synchro_ftp/BASE/HOR/H_<dep>_latest-<Y-1>-<Y>.csv.gz` (3 to
  34 MB gzipped), written again every night before 07:00 UTC, the fields described in `H_descriptif_champs.csv` next to
  them. The years change in January: the harvester asks for the current ones, then, on a 404, the ones before; a 404 for
  both is an error. The 37 départements with a station to keep are listed in the module (checked on 2026-12-24: a new
  station in another one needs adding it).
- **Schedule**: once a day from 07:15 UTC, again every hour until 13:00 while the file has not changed; one département
  a tick. A file is held as downloaded and read as a stream, twice (the stations, then their observations, a station at
  a time).
- **Window**: at the first harvest of a station, its observations of the last 30 days are stored and the summaries of
  all its days in the file computed (from 2025-01-01 in the files of 2025-2026); afterwards the last 30 days only,
  counted back from the last time of the previous harvest (values and quality codes are corrected later). Older
  observations are never stored.
- **Selection**: from 800 m up with a snow depth or a wind value in the file (of an unknown elevation: a snow depth).
  `kind`: `manual` under 12 rows a day on average. `sensors`: the variables with a value in the file.
- **Cost** (measured on a laptop, 2026-12-24, the files of 06, 20 and 73): 40 to 80 s for the first harvest of a
  département, 10 to 15 s afterwards, and at most 75 MB more than the 135 MB of the process. In all, 340 stations (160
  automatic) and some 120,000 observations within the 30 days: about 75 MB of table and index, at 620 bytes a row
  (extrapolated).
