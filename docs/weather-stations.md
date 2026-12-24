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
unless `active=false`. Filters, all optional: `bbox=west,south,east,north`, `snow=true` (has a snow depth sensor),
`elevation_min=<m>`, `near=<lon>,<lat>` (nearest first, adds `distance`, in metres) and `limit` (with `near`).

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

`GET /weather-stations/{id}/observations?days=7` (1 to 31, back from now): the properties of the station, and the series
as arrays of one length, at the cadence of the provider. A suspect value is null. Only the variables the station has:

```json
{"station": {"id": "meteofrance:06073005", "name": "ISOLA 2000", "...": "as above"},
 "times": ["2026-12-24T02:00:00Z", "2026-12-24T03:00:00Z"],
 "series": {"snow_depth": [52, 52], "temperature": [-1.2, -1.4]}}
```

The variables are the columns of the table below (`new_snow` comes with `new_snow_hours`). An unknown station: 404; a
known one without observations: empty arrays. Units are those of the table: the UI converts the wind to km/h.

## Observations: `weather_observations`

One row by station and time, **at the cadence of the provider** (an hour, 30 minutes, twice a day): an hourly or daily
series is made when reading, not when storing. `time` is the end of the measure, with its time zone.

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
  <code>}`, the fields being only those that differ.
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

## Stations: `weather_stations`

- `id` is `<provider>:<code>`: `meteofrance:06073005`, `arpa_piemonte:PIE_001`.
- **Which ones**: from 800 m up, with a snow depth or a wind sensor (snow depth only for ARPA, a request by station).
  A snow station without a known elevation is kept (ARPA: `QUOTA` absent or 0).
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

## Days: `weather_observation_days`

One row by station and day (Europe/Paris), **kept forever**; the observations are kept about 400 days. Computed from
the observations before they are pruned (`source = 'observations'`), or read from the archive of a provider
(`archive`: ARPA `dati_giornalieri_nivo`), which does not replace the first.

- `snow_depth`: the reading of the morning (`snow_depth_checked` first, else the last one up to 08:00).
- `new_snow_24h` is **measured** by the provider. A rise of the snow depth is not the same (it settles, it drifts):
  a figure computed from the depth has another name wherever it is shown.
- `precipitation`: the sum of the rows on the hour.

### ARPA archive

`scripts/jobs/backfill_weather_arpa_days.py <ini> [--since 2015-10-01] [--station PIE_004]` fills the days of the
Piemonte stations harvested from `dati_giornalieri_nivo` of the documented API
[meteoidro](https://utility.arpa.piemonte.it/docs/): validated, back to the 1980s, but months behind (2026-06-30 on
2026-12-24). Run once after the station list is read; safe to run again. The API is slow: the whole history of a
station (13,000 days) took about 100 s, so two hours for all of them.

- `hs` → `snow_depth`, `hn` → `new_snow_24h`, `tmin`/`tmax` → the temperatures (rarely there); `data`
  is the day. A value outside `model.PLAUSIBLE` goes to `extra`.
- The station of the archive is found by `codice_stazione` (`004` for `PIE_004`), within 200 m and 30 m of altitude:
  the 66 Piemonte stations harvested on 2026-12-24 all matched one. Liguria and the Aosta Valley are not in it.
- A day computed from observations is never replaced, so it keeps no archived `new_snow_24h`. The job computing the
  days must, the other way, replace an `archive` row.

## Volume

449 stations of the two providers by the rule above (340 of Météo-France, 180 of them manual, and 109 of ARPA):
3.6 million rows for 400 days, 1.6 GB with the index, of which 0.9 GB are `extra` (measured, 2026-12-24). No partitions:
the pruning goes by station, through the primary key, and the vacuum gives its space to the new rows.

The scheduler runs on a VM of 1 GB without swap: a file of Météo-France is about 200 MB once unzipped, so it is read as
a stream (`save_observations` takes a generator).
