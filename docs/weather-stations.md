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

The rule a harvester is tested on: **every non-empty field of a reading which is stored is found again**, from a
column (by a conversion that can be reversed) or from `extra`. What can be computed again from the rest is the only
exception, and is listed below. A reading finer than an hour which is not at the hour is not stored ("One row an
hour"). Nor does the rule hold for the fields aggregated over an hour (the gust and its direction, the sum of the
precipitation, the extremes of the temperature): the result is kept, the single readings are not.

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
   "latest": {"snow_depth": {"value": 52, "time": "2026-12-24T03:00:00Z"},
              "precipitation_1h": {"value": 0, "time": "2026-12-24T03:00:00Z"},
              "precipitation_24h": {"value": 4.2, "time": "2026-12-24T03:00:00Z"}},
   "snow_depth_change_24h": 4, "snow_depth_change_7d": 18, "precipitation_24h": 4.2, "region": "FR-23"}}
```

`sensors` lists what the station measures, among `snow_depth`, `temperature`, `wind`, `humidity` and `precipitation`
(`model.SENSORS`): no other value.

Four properties are computed when reading, on both routes (`web.weather_stations`, one query for all the stations):

- `snow_depth_change_24h` (cm, `null` without): as `snow_depth_change_7d`, against the trusted depth nearest to 24 h
  before the latest one, between 18 and 36 h before it, so that a station read once a day at another hour has one.
- `precipitation_24h` (mm, `null` when unknown or incomplete): the sum of the trusted `precipitation_1h` an hour apart
  over the 24 h up to the latest one, 22 of the 24 at least. For the feeds without hourly values, what they give for
  24 h (Tirol `N24`, MeteoSwiss NIME `rre150d0`, of their latest row which has it). South Tyrol gives only the amount since
  midnight: `null`. When not `null`, `latest.precipitation_24h` holds it with the end of the 24 h, which counts for
  `last_observation`. It may be old: a reader shows or filters its age.

- `snow_depth_change_7d` (cm, `null` without): the latest trusted snow depth (`latest.snow_depth`, so counted from its
  time, not from now) less the trusted one nearest to 7 days before it, within a day. Without such a reading, the
  `snow_depth_checked` of 7 days before is compared with the checked one of the day of the latest depth (ARPA Piemonte:
  its sensor has 3.5 days of history at the first harvest, the checked series 7). Both ends from the same series: the
  checked readings are a centimetre or so from those of the sensor, sometimes more.
- `region` (`null` outside them): the EAWS micro-region the station is in, among the polygons valid today
  (Europe/Paris), as the `region` filter of the partner outings; the smallest one where two files overlap. Its name is
  in `/avalanche/regions`.

The list leaves out the **repeated stations** of Météo-France: a ski patrol also sends its observation under a second
station (`-S-`, at another altitude), at another hour of the day. A manual station is left out when each of its stored
observations is found, with the same values, among those of a manual station within 3 km and less than 6 h apart (three
with a temperature and a humidity at least; the one with more observations stays). Suspect values are not compared. It is found in the data, not by the
name: one value which differs, and both are listed. Nothing is deleted, and the series of a station left out can still
be read by its id. Seen on 2026-12-28: 28 such stations. Which of the two altitudes is right is not known; the one kept
is that of the fuller series.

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
Redis, under a key that changes when a harvest writes something of the stations: at once for the series of a station,
at most every 10 minutes for the list (with sources harvested station by station, something changes every minute).
That bound is of the time of the last change only, in the key of the list: the number of stations is in it too, so a
station added or removed changes it at once (as do the day and the regions).

## Observations: `weather_observations`

One row by station and time, **at the cadence of the provider** (an hour, 30 minutes, twice a day) down to an hour
("One row an hour"): a daily series is made when reading, not when storing. `time` is the end of the measure, with its
time zone.

| Column | Unit | Météo-France (hourly CSV) | ARPA Piemonte (`misure_<id>.json`) |
| --- | --- | --- | --- |
| `time` | | `AAAAMMJJHH`, UTC | `DATA_ORA`, Europe/Rome, see below |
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
| `extra` | | the other fields; `Q`: the quality codes | `P_3H`, `P_24H`, any series without a column |

- **Doubtful values** are kept in their column and named in `suspect`: by the provider, or by the ranges of
  `model.PLAUSIBLE`. The charts, `latest` and the summaries leave them out.
- **Quality codes** of Météo-France (one by field): `extra.Q` is `{"*": <the most frequent of the row>, "<field>":
  <code>}`, the fields being only those that differ, those that have a code but no value, and those with a value but no
  code (`null`). A field with a value and not listed has the code `*`.
- **ARPA rows overlap**: `P_1H` is given every 30 minutes for the hour before. A sum takes the rows on the hour.
- **`DATA_ORA_HS_V`/`HS_V`** are a series of their own, of 7 days, going back further than `DATA_ORA` (3.5 days).
  A checked depth whose time has no row in the file is written alone (`save_observations(only=...)`): the rest of a
  row stored earlier stays.
- **ARPA `P_3H` and `P_24H`** are kept in `extra`: they are the sums of `P_1H` where the file has all its hours, but
  it does not at the start of the window, nor over the holes of `P_1H` (Aosta Valley rows have them without `P_1H`).
- **Not stored**: ARPA `DATI_STAT` (the last values and extremes of the day, all found in the series) and `I`,
  `I_STATO` (rivers), out of scope.

### ARPA times

`DATA_ORA` and `DATA_ORA_HS_V` have no zone. They are read as **Europe/Rome** (UTC+1 in winter, UTC+2 in summer):

- the app says its measures are « riferiti all'ora locale »
  ([its texts](https://www.meteo3r.it/assets/data/testi.json), `ORIGINE_DATI.MISURE`); its code shows them as they are;
- ARPA's documented [realtime API](https://utility.arpa.piemonte.it/api_realtime/docs) (Piemonte only) says
  « date: local time (Europe/Rome) ». On 2026-12-24, for `PIE_001`, it had the same values as the feed at the same
  labels (temperature, humidity, rain, wind, gust, snow), and gave them as `+01:00`;
- the three networks are ahead of UTC: the files written at 20:32 UTC already had values labelled 21:00.

**Not proven: that the feed moves to UTC+2 in summer.** It could not be observed in December, and ARPA's own
downloads are not all on this clock (its [hourly pages](https://www.arpa.piemonte.it/rischi_naturali/document/Guida_alla_lettura_dei_dati_dati_in_tempo_reale.pdf)
are in UTC). If it stayed at UTC+1, summer times would be an hour early, which the store does not see. Two checks
make it fail instead:

- on the night of the change of March, a value at 02:00 or 02:30, which do not exist in Europe/Rome, fails the file;
- in summer, a Piemonte file written 50 minutes or more after its last time fails (it runs up to the half hour it is
  written in). Liguria and Aosta Valley files end up to an hour before: they cannot be checked this way.

**If Piemonte sources fail with « may not follow Europe/Rome » after the end of March**: compare a `DATA_ORA` with the
realtime API, set `arpa_piemonte.TZ` to a fixed UTC+1 if the feed is on it, and delete the observations stored since
the change (the three networks). The files of the last 3.5 days are stored again.

### ARPA units

- `VV`, `VVR`: km/h, stored as m/s (rounded to 0.01). The app labels them km/h; the realtime API documents
  `wind: km/h, gust_of_wind: km/h`, with the same values (checked for Piemonte only: for Liguria and the Aosta Valley
  it rests on the app).
- `DD`, `DDR`: degrees the wind comes from (the map file `misure.geojson`, not used, has the opposite direction).
- **Averaging is not documented for the feed.** ARPA's hourly pages give the speed sampled at the end of the hour and
  the gust as the maximum of the hour before; in the feed, Piemonte gusts are on the hour only, those of the Aosta
  Valley every 30 minutes (over a period unknown).

### One row an hour

The automatic sources finer than an hour (10, 15 or 30 minutes) are stored as **one row an hour**: at their cadence
they would be some 1.8 million rows and 800 MB for 30 days, hourly about 0.65 million rows and 250 MB (estimates), and
a chart of 7 days needs no more. ARPA Piemonte stays at its 30 minutes. A row of the hour H has the meaning of those
of Météo-France (`weather_stations/feeds.py`, `hourly`):

- **read at H** (the reading at H, else null): `snow_depth`, `temperature`, `wind_speed`, `wind_direction`,
  `humidity`, and the `extra` of that reading;
- **over (H−1 h, H]**: `precipitation_1h`, the sum, null when an interval is missing; `wind_gust`, the maximum, with
  its direction; `temperature_min` and `temperature_max`, the extremes of the provider, else of the readings. A
  doubtful value is taken only when there is no other, and then named in `suspect`;
- only the **hours ended** in the data, and only those the fetched window covers **entirely**: a row replaces the
  stored one, so a partial first hour of a window would destroy what an earlier harvest stored.

So not every row is on the hour: ARPA Piemonte has one every 30 minutes, and the feeds which only give the latest
values have theirs at whatever time they give.

The feeds which only give the **latest values** cannot be aggregated: they are read every hour, one row by harvest at
the time the feed gives, without resampling. A station stuck at a time older than the retention is not stored.

The observations of these sources are never stored older than the retention, and their raw files are not kept (a day
at most): no history is rebuilt from them.

## Stations: `weather_stations`

- `id` is `<provider>:<code>`: `meteofrance:06073005`, `arpa_piemonte:PIE_001`.
- **Which ones**: from 800 m up, with a snow depth, a wind or a precipitation sensor (rain gauges).
  A snow station without a known elevation is kept (ARPA: `QUOTA` absent or 0). A feed which does not list the sensors
  shows them by its values: a sensor once seen stays.
- `network`: ARPA Piemonte relays Liguria (`LIG`) and the Aosta Valley (`VDA`): `attribution` credits the network,
  not only the relay (see "ARPA licences").
- `kind`: `manual` for the stations read by an observer (the ski patrols of the Météo-France `_NIVO` and `-S-` ones),
  once or twice a day: a chart draws points, not a line. The codes do not tell (`06153400` is an automatic Nivôse): it
  is found from the number of observations a day.
- `latest`: each variable with **its own time**: a snow sensor may stop hours before the thermometer. A value
  withdrawn by a correction gives way to the one before. `last_observation` is the time of the newest of them: a
  station that only sends doubtful values, or fields of `extra`, has nothing to show and is not active.
- `extra`: what the provider says of the station (ARPA `NOTE_STAZ`: rain gauge out of order, snow data blanked in
  summer...).
- The same site in two feeds stays two stations: a reader may group them by distance, the store does not.

### ARPA licences

`attribution` and `license` are by network (`arpa_piemonte.NETWORKS`; removing a network there stops harvesting it).
The terms are those each owner publishes for its data; **none speaks of the meteo3r.it feed itself**, an unofficial
source.

| Network | `license` | Where it is said |
| --- | --- | --- |
| `PIE` | CC BY 4.0 | [Arpa Piemonte legal notes](https://www.arpa.piemonte.it/note-legali): cite « Fonte: Arpa Piemonte - www.arpa.piemonte.it », say what was changed. Content of third parties is excluded |
| `VDA` | CC BY 4.0 | the [data download](https://presidi2.regione.vda.it/str_dataview_download) of the Centro funzionale. The [notes of the regional site](https://www.regione.vda.it/informazioni_utili/note_legali_i.asp), linked by the app, restrict its content to non commercial use |
| `LIG` | CC BY (no version) | the [open data page of Regione Liguria](https://www.regione.liguria.it/homepage-ambiente/102249-ambiente-opendata/6543-meteo.html) on its meteo database. [Arpal](https://www.arpal.liguria.it/tematiche/meteo/servizi-agli-utenti.html): free access, cite Arpal. Its [site notes](https://www.arpal.liguria.it/note-legali.html) put other content under CC BY-NC-SA 2.5 |

**Decision (December 2026)**: Liguria and the Aosta Valley are harvested with Piemonte. camptocamp.org is a non
commercial community project, which the terms above allow, those limited to non commercial use included.

## The other open-data providers

One module by provider in `weather_stations/`, each off unless `harvest.weather.<provider>.enabled` is `true`, without
key. `weather_stations.<provider>.stations` (`weather_<provider>_stations`, station codes, comma separated) keeps a test
environment small. A column not listed for a provider is null for it.

A file which does not look as expected fails its source, and the stored data stays; so does a list of stations empty,
or half of what it was (not that of the SLF study plots, see below).

### SLF (`weather.slf.imis`, `weather.slf.study_plot`)

`measurement-api.slf.ch` ([description](https://measurement-api.slf.ch/openapi.json), times in UTC), CC BY 4.0: the
source is shown clearly, « WSL Institute for Snow and Avalanche Research SLF (www.slf.ch) », **as a link to
www.slf.ch** in digital products ([terms](https://www.slf.ch/en/services-and-products/slf-data-service/)).

- **IMIS**, about 200 automatic stations (snow and wind): the list, the measurements (every 30 minutes), the
  precipitation (every 10) and the daily snow of the last 24 hours of all of them, four requests every 30 minutes, into
  one row an hour. An hour is stored once the measurements and the precipitation of its station have both reached it (one
  of them more than 2 hours behind the other has stopped, and is not waited for). The measurements are **means over the 30 minutes before**, so those read "at the hour" are of its
  second half. No history is asked: after more than a day without harvest, the hours in between stay empty.
- **Study plots**, about 100 sites read by observers (`kind` `manual`, snow only), once a day around 06:00 UTC: the
  measurements of the last 24 hours. A day without harvest is lost. The list is that of the plots observed: it may
  shrink or be empty out of the season, which is not a failure.

| Column | IMIS | Study plots |
| --- | --- | --- |
| `snow_depth` | `HS` (cm) | `HS` (cm) |
| `new_snow`, `new_snow_hours` | | `HN_1D` (cm), 24: measured |
| `temperature`; `_min`, `_max` | `TA_30MIN_MEAN`; of the two of the hour | |
| `wind_speed`, `wind_direction` | `VW_30MIN_MEAN`, `DW_30MIN_MEAN` (m/s, vector mean) | |
| `wind_gust` | `VW_30MIN_MAX` (m/s, largest 5 s of the half hour), the largest of the hour; no direction | |
| `humidity` | `RH_30MIN_MEAN` | |
| `precipitation_1h` | `RR_10MIN_SUM`, the six of the hour | |
| `extra` | `TSS_*`, `TS0_*` to `TS100_*`, `RSWR_*`, `DW_30MIN_SD`, `daily_snow` | `HNW_1D` (mm) |

- `extra.daily_snow` (on the row of 00:00): `HS` and `HN_1D` of `imis/daily-snow`, **modelled** by the snow cover model
  of the SLF, so not in the columns (`HN_1D` is not a measured new snow, and `HS` differs from the sensor).
- Station `extra`: `canton_code`, `type` (IMIS: `SNOW_FLAT`, `SNOW_SLOPE`, `WIND`, `FLOWCAPT`). `sensors`: those with a
  value in the files read so far; the study plots have `snow_depth`. Liechtenstein has a few stations (`country` `LI`).

### MeteoSwiss (`weather.meteoswiss.*`)

CSV files by station on `data.geo.admin.ch` (`;`, Windows-1252, ETag), [CC BY 4.0, « Source:
MeteoSwiss »](https://opendatadocs.meteoswiss.ch/general/terms-of-use). Times are UTC; for 10 minutes and an hour
[they end the interval, for a day and more they start
it](https://opendatadocs.meteoswiss.ch/general/download).

| Harvester | Stations kept | Reads |
| --- | --- | --- |
| `weather.meteoswiss.stations` | | the lists and data inventories of both networks, weekly; the codes kept are its state |
| `weather.meteoswiss.smn` | SwissMetNet (automatic), from 800 m, snow, wind or rain gauge: 73 (2026-12-28), 34 with snow | by station, every hour: `_t_now.csv` (today); once a day from 03:30 UTC, and at its first run, the end of `_t_recent.csv` (up to yesterday, 7 MB a year: two `Range` requests) |
| `weather.meteoswiss.nime` | manual precipitation stations from 800 m: 122 (2026-12-28), 111 of them measuring the snow | by station: `_d_recent.csv` (the days of the year), every hour from 03:30 to 10:00 UTC, else every 6 |

A manual station has often the abbreviation of an automatic one of the same place (25 among those kept): its code is
`<abbr>-nime` (`meteoswiss:ARO-nime`). Country `CH` (`LI` for the canton `FL`).

| Column | SMN, `_t_now.csv` | NIME, `_d_recent.csv` |
| --- | --- | --- |
| `snow_depth` | `htoauts0` (cm) | `hto000d0`: of the day D, at D 06:00 UTC |
| `new_snow`, `new_snow_hours` | | `hns000d0` of the day D: D 06:00 to D+1 06:00, on the row of D+1 06:00; 24 |
| `temperature`; `_min`, `_max` | `tre200s0`; of the readings of the hour | |
| `wind_speed`, `wind_direction` | `fkl010z0` (m/s, mean of 10 minutes), `dkl010z0` | |
| `wind_gust` | `fkl010z1` (m/s, 1 s), the largest of the hour; no direction | |
| `humidity` | `ure200s0` | |
| `precipitation_1h` | `rre150z0`, the six of the hour | |
| `extra` | the other parameters, `fu3010*` (the wind in km/h) among them | `rre150d0` (mm, of the same 24 hours as `hns000d0`, on its row) |

- The **hourly files (`_h_`) are not used**: their temperature, humidity and wind are means of the hour, not a reading.
- A row of a manual station merges two days of the file. The depth of D and the new snow up to D are published in the
  night after D.
- The files of the current year start anew on 1 January. The new snow stored on the first row of `_d_recent.csv` (from
  31 December) is kept when the file no longer has that day, and a missing or empty `_t_recent.csv` does not stop the
  reading of `_t_now.csv`: it is asked for again at the next run.
- Station `extra`: `station_canton`, `station_wigos_id`, `station_type_en`, `station_dataowner` (« MeteoSchweiz, SLF »
  for some), `station_data_since`, `station_height_barometer_masl`, `station_exposition_en`; `metadata_url`:
  `station_url_en`. `sensors`: the parameters of the inventory without an end; manual stations: `snow_depth`,
  `precipitation` or both.

### ARPA Lombardia (`weather.arpa_lombardia.*`)

Two datasets of the [open data of Regione Lombardia](https://www.dati.lombardia.it) (Socrata), CC0 1.0, « ARPA
Lombardia », no key: [the sensors](https://www.dati.lombardia.it/d/nf78-nj6b) and
[the measures of the current month](https://www.dati.lombardia.it/d/647i-nhxk) of all of them (58 million rows: always
asked by sensor and time). `data` is **UTC+1 all year** (« ora solare ») and ends the interval; the data is 1 to 3 hours
behind.

- `weather.arpa_lombardia.stations`, weekly: the stations from 800 m up with a snow depth, a wind or a precipitation
  sensor without
  `datastop` (66), with all their sensors but the rivers'. Their sensors are the state of its source.
- `weather.arpa_lombardia.observations`, every 30 minutes, one request (CSV): the last 6 hours; after a gap (or at
  first) from 8 hours before the last time got (a sensor can be 6 hours and more behind the newest), 3 days at most. A
  file which reaches `$limit` fails: rows would be missing. The dataset starts at the 1st of the month: the first hour
  in it is not whole, and left out.

| Column | `tipologia`, `idoperatore` (1 mean, 3 maximum, 4 sum) |
| --- | --- |
| `snow_depth` | `Altezza Neve`, 1 (cm) |
| `temperature`; `_min`, `_max` | `Temperatura`, 1; of the readings of the hour |
| `wind_speed`, `wind_direction` | `Velocità Vento` 1 (m/s), `Direzione Vento` 1 |
| `wind_gust`, `wind_gust_direction` | the same, 3 |
| `humidity` | `Umidità Relativa`, 1 |
| `precipitation_1h` | `Precipitazione`, 4, all of the hour (10 minutes; some gauges every minute: the interval is found in the data) |
| `extra` | the others, under `tipologia` (and the operator: `Direzione Vento 3`): `Radiazione Globale` (W/m²) |

- `-9999` and `-999` are missing (null). A direction `777`/`7777` (calm) or `888`/`8888` (variable) is no number of
  degrees: the column is null, the code in `extra`.
- `stato`: `VA`, `VV` valid; a value of another state (`NA`, `NV`, `NC` invalid, `NI` doubtful) is in `suspect`, and
  `extra.stato` gives the state of the values which are not `VA` in the reading at the hour.
- Station `extra`: `sensori` (`{tipologia: idsensore}`), `provincia`, `note`. The place is that of the snow sensor.

### South Tyrol (`weather.bolzano`)

The web service of the [weather open data of the Province of Bolzano](https://data.civis.bz.it/dataset/p-bz-southtyrolean-weatherservice-weatherstations),
CC0 1.0, « Provincia autonoma di Bolzano - Alto Adige », no key:
`api-weather.services.siag.it/api/v2/station?categoryId=<n>`, the valley (1) and the mountain (3) stations, both every
hour (one source). Kept: from 800 m up with `HS` (snow depth), `WG` or `WR` (wind) or `N`
(precipitation) in their `measurements`.

It gives **the latest values only** (written every 10 minutes): one row by station and harvest, at the time it gives, no
hourly aggregation, no history. Hours without a harvest stay empty, and the gusts of a day are **understated**.

- `lastUpdated` has no zone: the clock of `Europe/Rome` (UTC+1 seen in winter; **summer not checked**). In summer, a
  newest time 50 minutes old or more fails the source: the feed is stopped, or stays at UTC+1. A station without
  `lastUpdated` is left out; a value older than the last one of its station changes nothing.
- `--` is missing (null). Units from the dataset's description.

| Column | Field |
| --- | --- |
| `snow_depth` | `hs` (cm) |
| `temperature` | `t` (°C) |
| `wind_speed` | `ff` (km/h, mean; its period is not said) |
| `wind_gust` | `wMax` (**km/h**; its period is not said; no direction) |
| `wind_direction` | `dd`, eight compass sectors (`N`, `NE`...): the degrees of their middle |
| `humidity` | `rh` |
| `extra` | `n` (mm **since midnight**, so not `precipitation_1h`), `p` (hPa), `gs` (global radiation, W/m²), `sd` (sunshine, h:min), `wt` (water, °C), `q`, `w` |

Station `extra`: `id`, `categoryId`, `lwdType`, `measurements`, `visibility` and `zoomLevel` (of their map).

### Meteotrentino (`weather.meteotrentino.*`)

`dati.meteotrentino.it/service.asmx`, CC BY 4.0, « Meteotrentino - Provincia autonoma di Trento », no key (datasets
[stations](https://dati.trentino.it/dataset/meteo-data), [snow plots](https://dati.trentino.it/dataset/dati-recenti-dei-campi-neve)).

- `weather.meteotrentino.stations`, weekly: `getListOfMeteoStations`, the stations without `enddate` from 800 m up
  (78), kept in the state of its source.
- `weather.meteotrentino.observations`, one source by station of the list, every hour, 10 a minute:
  `getLastDataOfMeteoStation?codice=`, the values of yesterday and today every 15 minutes, `date` with its offset, end of
  the interval. A station is stored when it gives a snow depth, wind or precipitation; the others are asked again a day
  later.
- `weather.meteotrentino.snow_plots` (`kind` `manual`): the sites read by observers (`listaCampiNeveJson`, 55) and
  their readings of the last week (`tuttiUltimiRilieviNeve`), every 30 minutes from 7:00 to 12:00 (Trento), else every
  3 hours. `dataMis` and `oraDB` (`830`) are read on the clock of Trento; a reading without them is left out.

The units are those written in the file; other ones fail the station.

| Column | Stations | Snow plots |
| --- | --- | --- |
| `snow_depth` | `snow_depth` (cm) | `hs` (cm) |
| `new_snow`, `new_snow_hours` | | `hn` (cm), 24: measured |
| `temperature`; `_min`, `_max` | `air_temperature`; of the readings of the hour | `ta` (°C) |
| `wind_speed`, `wind_direction` | `speed_value` (m/s), `direction_value` (degrees) | |
| `wind_gust` | `windgust` (m/s), the largest of the hour; no direction | |
| `humidity` | `relative_humidity` | |
| `precipitation_1h` | `precipitation` (mm), the four of the hour | |
| `extra` | `global_radiation` (W/m²) | the other fields as written: `tmin`, `tmax` (since the day before, so not the extremes of an hour), `fi` (density, kg/m³), `ww`, `n`, `v`, `vq1`, `vq2`, `t10`, `t30`, `pr`, `cs`, `s`, `b` |

- **Codes of `hn`** (AINEVA sheet): `8NN` is `NN` cm of new snow **with rain** (`new_snow` `NN`, `extra.hn` the code);
  `899` (rain) and `999` (traces) give no `new_snow`, the code stays in `extra.hn`. No public table of the codes was
  found: this is how the service itself decodes them (`rilieviNeveDiUnGiornoJson`: `HNnum`, `pioggia`; seen on days
  of December 2026 and of January to March 2026). A value of `hs` or `hn` from 800 is never a depth.
- `/`, `//`, `///`: not noted (null).
- Station `extra`: `shortname`, `startdate`; `nomebreve` for the plots.

### Tirol (`weather.tirol`)

« Wetterstationsdaten Tirol » ([data.gv.at](https://www.data.gv.at/katalog/dataset/bb43170b-30fb-48aa-893f-51c60d27056f)),
the stations of LWD Tirol and HD Tirol, CC BY 4.0, « Datenquelle: Land Tirol - data.tirol.gv.at », no key:
`lawine.tirol.gv.at/data/produkte/ogd.geojson` (redirected to `wiski.tirol.gv.at`), one file, every hour. Kept: from
800 m up with `HS`, `WG`, `WG_BOE`, `WR`, `N6` or `N24`. The code of a station is the `id` of its feature (a UUID:
`LWD-Nummer` is not on all of them).

The file has **the latest values only**: one row by station and harvest, at its `date` (with offset), no history. Hours
without a harvest stay empty, and the gusts of a day are **understated**. A station without `date` is left out; a value
older than the last one of its station changes nothing.

| Column | Property (units of the dataset's description) |
| --- | --- |
| `snow_depth` | `HS` (cm) |
| `temperature` | `LT` (°C) |
| `humidity` | `RH` (%) |
| `wind_speed` | `WG` (km/h; its period is not said) |
| `wind_gust` | `WG_BOE` (**km/h**; its period is not said; no direction) |
| `wind_direction` | `WR` (degrees; whole in the column, a fraction also in `extra`) |
| `extra` | `LT_MIN`, `LT_MAX` (**of the last 24 hours**, so not the extremes of an hour), `TD`, `OFT` (surface, °C), `HSD24`, `HSD48`, `HSD72` (change of the depth, cm: not a measured new snow), `N6`, `N24`, `N48`, `N72` (not described; precipitation of the last hours), `GS_O`, `GS_U` (W/m²), `LD` (hPa) |

Station `extra`: `operator`, `operatorLink`, `plot`, `LWD-Nummer`, `LWD-Region`, `Beobachtungsbeginn`.

### GeoSphere Austria (`weather.geosphere.*`)

The [dataset API](https://dataset.api.hub.geosphere.at/v1/docs/) of GeoSphere Austria, its TAWES network, CC BY 4.0,
« GeoSphere Austria », no key, 5 requests a second and 240 an hour (we make two).

- `weather.geosphere.stations`, weekly: `station/historical/tawes-v1-10min/metadata`, the active stations from 800 m up
  (96), kept in the state of its source. A station is stored when its values show a snow depth, a wind or a
  precipitation sensor.
- `weather.geosphere.observations`, every 30 minutes, one request for all of them
  (`station/historical/tawes-v1-10min`; `current` has the last step only): the last 6 hours; after a gap (or at first)
  from 4 hours before the last time got, 3 days at most. Times in UTC, ending the interval of 10 minutes. The answer
  has every time asked for, with `null` where nothing is measured: a time without any value is no reading. No quality
  flags.

| Column | Parameter (units checked) |
| --- | --- |
| `snow_depth` | `SCHNEE` (cm) |
| `temperature`; `_min`, `_max` | `TL` (°C); `TLMIN`, `TLMAX` of the 10 minutes, over the hour |
| `humidity` | `RF` (%) |
| `wind_speed`, `wind_direction` | `FF` (m/s), `DD` |
| `wind_gust`, `wind_gust_direction` | `FFX` (m/s), `DDX`, the largest of the hour |
| `precipitation_1h` | `RR` (mm), the six of the hour |
| `extra` | `TP` (dew point, °C), `TS` (air at 5 cm, °C), `P` (hPa), `SO` (sunshine, s of the 10 minutes), `GLOW` (W/m²) |

The other parameters (ground temperatures, means, minute values) are not asked. Station `extra`: `state`, `valid_from`;
the names are written in capitals, as given.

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
- `snow_depth`: the reading of the morning (`snow_depth_checked` first, else the last one up to 08:00). For a
  `manual` station without a reading up to 08:00, the first one after: the observers of several networks survey later,
  often once. An automatic station without one has none. `snow_depth_min`, `snow_depth_max`: of `snow_depth`.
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

### ARPA archive

The harvester `weather.arpa_piemonte.archive` (`weather_stations/arpa_piemonte_archive.py`, switched with the others of
ARPA) fills the days of the Piemonte stations from the documented API
[meteoidro](https://utility.arpa.piemonte.it/docs/): the snow (`dati_giornalieri_nivo`, months behind: 2026-06-30 on
2026-12-24) and the weather (`dati_giornalieri_meteo`, two days behind). Liguria and the Aosta Valley are not in it.

- **Same history as Météo-France**: from 1 January of the year before at the first run of a station, then weekly from
  the last day got of each dataset, less 30 days (corrections). Older days exist, back to the 1980s: not read.
- **Pace and failures**: two stations a minute, 4 s between requests (about half an hour for the 66). A refused or
  failed request (429, timeout) fails that station only, retried after 15 minutes, doubled up to 12 hours. What a
  station stored is committed with its state: an interrupted run goes on with the stations left.
- `hs` → `snow_depth`, `hn` → `new_snow_24h`, `tmin`, `tmedia`, `tmax` → the temperatures, `ptot` → `precipitation`,
  `vmedia` → `wind_speed_mean` and `vraffica` → `wind_gust_max` (**m/s**, unlike the feed; checked against it for
  `PIE_001` on 2026-12-22), `settore_prevalente` → `wind_direction_main`, `tempo_permanenza` and `durata_calma`
  (minutes) → `wind_direction_main_share` and `wind_calm_share`, `umedia` → `humidity_mean`. The other fields, and
  values out of range, go to `extra`. ARPA's calm threshold is not documented: ours (0.3 m/s) does not give exactly
  its minutes (up to about an hour or two apart on the days compared), probably as it reads finer data.
- A station of the archive is found by `codice_stazione` (`004` for `PIE_004`), within 200 m and 30 m of altitude: the
  66 Piemonte snow stations all matched one of the snow list, the 33 with wind one of the weather list (2026-12-25).
- A day computed from observations is not replaced: only its `new_snow_24h` is filled, when it has none. A **partial**
  one (under 24 observations: the first day of the harvest) is taken over by the archive, and then stays.

## Volume

Before the rain gauges were kept (their number is not known yet, so none of the figures below counts them), 449
stations of the two providers (340 of Météo-France, 180 of them manual, and 109 of ARPA):
about 9,100 observations a day, so 270,000 rows and 120 MB with the index for 30 days (extrapolated from 436 bytes a
row, measured on 2026-12-24; more than half of it is `extra`). No partitions:
the pruning goes by station, through the primary key, and the vacuum gives its space to the new rows.

The seven other providers ([above](#the-other-open-data-providers)), all switched on, live on 2026-12-26: about 1,000
stations, 740 of them automatic, so some 18,000 rows a day (one an hour), 540,000 for 30 days, and **180 MB** at 333
bytes a row with the index (29,586 rows measured). With Météo-France and ARPA Piemonte: some 800,000 rows and 300 MB
(estimates). The list of 965 active stations is 873 kB (67 kB gzipped); at 1,500 stations and 1,080,000 observations
(a test database), its derived query takes 0.12 to 0.2 s and the whole list 0.14 to 0.26 s to build.

The scheduler has little memory: a file of Météo-France is about 200 MB once unzipped, so it is read as a stream
(`save_observations` takes a generator). An observation which changes nothing is not written: it is left out of the
insert, not only of the update, which would lock its row, and a lock goes to the WAL.

## A smaller harvest (test environments)

Three settings, empty in production, keep the database and the requests to the providers small:

| Setting (variable) | Effect |
| --- | --- |
| `weather_stations.meteofrance.departments` (`weather_meteofrance_departments`) | only these départements are read, e.g. `73` |
| `weather_stations.arpa_piemonte.stations` (`weather_arpa_piemonte_stations`) | only these stations are harvested, archive included (the list of the stations is still read) |
| `weather_stations.retention_days` (`weather_retention_days`) | observations kept, 30 if empty, at least 4; the daily summaries stay forever |

A station stored before it was left out stays, without new observations.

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
- **Selection**: from 800 m up with a snow depth, a wind or a precipitation value in the file (of an unknown elevation:
  a snow depth). The départements listed were chosen with snow and wind only.
  `kind`: `manual` under 12 rows a day on average. `sensors`: the variables with a value in the file.
- **Cost** (measured on a laptop, 2026-12-24, the files of 06, 20 and 73): 40 to 80 s for the first harvest of a
  département, 10 to 15 s afterwards, and at most 75 MB more than the 135 MB of the process. In all, 340 stations (160
  automatic) and some 120,000 observations within the 30 days: about 75 MB of table and index, at 620 bytes a row
  (extrapolated).
