"""The mountain stations of ARPA Lombardia, from its open data (CC0 1.0).

Two Socrata datasets of dati.lombardia.it, no key: the sensors, with their
station, and the measures of the current month of all of them (10 minutes,
UTC+1 all year, the time ending the interval). Mapping:
docs/weather-stations.md, "ARPA Lombardia".

- `weather.arpa_lombardia.stations`: the sensors, weekly. The sensors of the
  stations kept are the state of its source;
- `weather.arpa_lombardia.observations`: one source, the last hours of these
  sensors in one request, as one row an hour.
"""

import csv
import io
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models import DBSession
from c2corg_api.weather_stations import config, feeds
from c2corg_api.weather_stations.model import Station, station_id

PROVIDER = 'arpa_lombardia'
ATTRIBUTION = 'ARPA Lombardia'
LICENSE = 'CC0 1.0'
RESOURCE_URL = 'https://www.dati.lombardia.it/resource/'
SENSORS_URL = RESOURCE_URL + 'nf78-nj6b.csv'
# 58 million rows: never asked without a sensor and a time
DATA_URL = RESOURCE_URL + '647i-nhxk.csv'
SENSORS_LIMIT = 10_000
# some 3 days of all the sensors: reached, rows are missing
DATA_LIMIT = 500_000
DATA_BYTES = 32 * 1024 * 1024
LIST_SOURCE = 'stations'
DATA_SOURCE = 'data'

# the clock of `data`: « ora solare », all year
TZ = timezone(timedelta(hours=1))
STEP = timedelta(minutes=10)
# read back at least this far; after a gap, from a while before the last time
# got, and never further than OLDEST (the data is 1 to 3 hours behind)
WINDOW = timedelta(hours=6)
OVERLAP = timedelta(hours=4)
OLDEST = timedelta(days=3)

SENSOR_OF = {
    'Altezza Neve': 'snow_depth',
    'Temperatura': 'temperature',
    'Velocità Vento': 'wind',
    'Direzione Vento': 'wind',
    'Umidità Relativa': 'humidity',
    'Precipitazione': 'precipitation',
}
# the rivers: out of scope
IGNORED = ('Livello Idrometrico', 'Portata fiume')
# (tipologia, idoperatore: 1 mean, 3 maximum, 4 sum) to column
COLUMNS = {
    ('Altezza Neve', '1'): 'snow_depth',
    ('Temperatura', '1'): 'temperature',
    ('Umidità Relativa', '1'): 'humidity',
    ('Velocità Vento', '1'): 'wind_speed',
    ('Velocità Vento', '3'): 'wind_gust',
    ('Direzione Vento', '1'): 'wind_direction',
    ('Direzione Vento', '3'): 'wind_gust_direction',
    ('Precipitazione', '4'): 'precipitation',
}
MISSING = (-9999, -999)
# of a direction: calm, variable. Not degrees
DIRECTION_CODES = (777, 7777, 888, 8888)
# `stato`: VA and VV are valid data; NA, NV, NC invalid, NI doubtful, ND none
VALID = ('VA', 'VV')
# what `extra` does not say of a value
DEFAULT_STATE = 'VA'
DATA_FIELDS = {'idsensore', 'data', 'valore', 'idoperatore', 'stato'}
SENSOR_FIELDS = {
    'idsensore',
    'tipologia',
    'idstazione',
    'nomestazione',
    'quota',
    'datastop',
    'lng',
    'lat',
}


class ArpaLombardiaStationsHarvester(Harvester):
    """The stations and their sensors, weekly (one source)."""

    name = 'weather.arpa_lombardia.stations'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 1

    def sources(self):
        return [LIST_SOURCE]

    def url(self, source):
        return SENSORS_URL

    def fetch(self, source, state):
        url = f'{SENSORS_URL}?{urlencode({"$limit": SENSORS_LIMIT})}'
        content = json.dumps(
            kept_stations(feeds.get(url).content),
            sort_keys=True,
            ensure_ascii=False,
        )
        return Payload(content.encode(), 'application/json')

    def store(self, session, source, payload):
        entries = json.loads(payload.content)
        stations = [station_of(sensors) for sensors in entries]
        before = feeds.source_state(session, self, source).get('codes', [])
        feeds.check_list(len(stations), len(before), self.name)
        feeds.save_selected(session, None, PROVIDER, stations)
        sensors = {
            row['idsensore']: [row['idstazione'], row['tipologia']]
            for rows in entries
            for row in rows
        }
        codes = sorted(s.code for s in stations)
        return Stored(state={'codes': codes, 'sensors': sensors})


@dataclass(frozen=True)
class DataPayload(Payload):
    """The measures, with what was asked."""

    since: datetime | None = None
    sensors: dict | None = None


class ArpaLombardiaObservationsHarvester(Harvester):
    """The last hours of all the stations (one source), every 30 minutes."""

    name = 'weather.arpa_lombardia.observations'
    policy = Policy(default_every=30, after_publication_every=None)
    keep_payloads_days = 0

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        # none before the first list
        codes = feeds.listed_codes(ArpaLombardiaStationsHarvester(), LIST_SOURCE)
        return [DATA_SOURCE] if codes else []

    def url(self, source):
        return DATA_URL

    def fetch(self, source, state):
        sensors = self._sensors()
        since = window_start(feeds.now(), state.data.get('until'))
        ids = ', '.join(f"'{int(i)}'" for i in sorted(sensors, key=int))
        local = since.astimezone(TZ).strftime('%Y-%m-%dT%H:%M:%S')
        query = {
            '$select': ','.join(sorted(DATA_FIELDS)),
            '$where': f"idsensore in ({ids}) AND data > '{local}'",
            '$limit': DATA_LIMIT,
        }
        payload = feeds.get(f'{DATA_URL}?{urlencode(query)}', max_bytes=DATA_BYTES)
        return DataPayload(
            payload.content, payload.content_type, since=since, sensors=sensors
        )

    def _sensors(self):
        """Return {sensor: (station, tipologia)} of the stations to harvest."""
        with Session(DBSession.get_bind()) as session:
            state = feeds.source_state(
                session, ArpaLombardiaStationsHarvester(), LIST_SOURCE
            )
        key = 'weather_stations.arpa_lombardia.stations'
        codes = set(config.chosen(self.settings, key, state.get('codes', [])))
        return {
            sensor: tuple(found)
            for sensor, found in state.get('sensors', {}).items()
            if found[0] in codes
        }

    def store(self, session, source, payload):
        stations, first, last = readings(payload.content, payload.sensors)
        if last is None:
            raise ValueError(f'{self.name}: no data since {payload.since}')
        # the dataset holds the current month: it may start after `since`
        covered_from = max(payload.since, first - STEP)
        observations = (
            observation
            for code, (found, step) in sorted(stations.items())
            for observation in feeds.hourly(
                station_id(PROVIDER, code), found, covered_from, step
            )
        )
        written = feeds.save_observations(session, self.settings, observations)
        return Stored(published=bool(written), state={'until': last.isoformat()})


def window_start(now, until):
    """Return the time from which to ask the data.

    `until`: the last time got by the previous harvest, None at the first.
    """
    start = now - OLDEST
    if until is not None:
        previous = datetime.fromisoformat(until) - OVERLAP
        start = max(start, min(now - WINDOW, previous))
    return start.replace(minute=0, second=0, microsecond=0)


def read_csv(content, expected, what):
    reader = csv.DictReader(
        io.TextIOWrapper(io.BytesIO(content), encoding='utf-8', newline='')
    )
    missing = expected - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f'{what}: no column {", ".join(sorted(missing))}')
    return reader


def kept_stations(content):
    """Return the sensors of each station to keep, by station."""
    stations = {}
    count = 0
    for row in read_csv(content, SENSOR_FIELDS, 'the sensors'):
        count += 1
        if row['datastop'] or row['tipologia'] in IGNORED:
            continue
        row = {name: value for name, value in row.items() if value}
        # computed by Socrata
        row.pop('location', None)
        stations.setdefault(row['idstazione'], []).append(row)
    if count >= SENSORS_LIMIT:
        raise ValueError(f'more than {SENSORS_LIMIT} sensors')
    return [
        rows
        for _, rows in sorted(stations.items())
        if feeds.kept(_elevation(rows), _sensors(rows))
    ]


def _main(rows):
    """Return the sensor giving the place of a station: the snow one first."""
    return min(rows, key=lambda r: (r['tipologia'] != 'Altezza Neve', r['idsensore']))


def _elevation(rows):
    value = feeds.number(_main(rows).get('quota'))
    return None if value is None else round(value)


def _sensors(rows):
    return {SENSOR_OF[r['tipologia']] for r in rows if r['tipologia'] in SENSOR_OF}


def station_of(rows):
    """Return the Station of the sensors of one."""
    main = _main(rows)
    code = main['idstazione']
    extra = {'sensori': {r['tipologia']: r['idsensore'] for r in rows}}
    for name in ('provincia', 'note'):
        if name in main:
            extra[name] = main[name]
    return Station(
        provider=PROVIDER,
        code=code,
        name=main['nomestazione'].strip() or code,
        country='IT',
        lon=float(main['lng']),
        lat=float(main['lat']),
        elevation=_elevation(rows),
        sensors=tuple(sorted(_sensors(rows))),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra=extra,
    )


def readings(content, sensors):
    """Return the readings of a file, by station, and its first and last times.

    As {station: (readings, interval of its precipitation)}.
    """
    found = {}
    first = last = None
    count = 0
    for row in read_csv(content, DATA_FIELDS, 'the data'):
        count += 1
        code, kind = sensors[row['idsensore']]
        moment = datetime.fromisoformat(row['data']).replace(tzinfo=TZ)
        first = moment if first is None else min(first, moment)
        last = moment if last is None else max(last, moment)
        values, extra, suspect = found.setdefault(code, {}).setdefault(
            moment, ({}, {}, set())
        )
        _add(values, extra, suspect, kind, row)
    if count >= DATA_LIMIT:
        raise ValueError(f'the data reaches the limit of {DATA_LIMIT} rows')
    return (
        {
            code: (
                [
                    feeds.Reading(moment, values, extra, frozenset(suspect))
                    for moment, (values, extra, suspect) in times.items()
                ],
                _step(
                    moment
                    for moment, (values, _, _) in times.items()
                    if 'precipitation' in values
                ),
            )
            for code, times in found.items()
        },
        first,
        last,
    )


def _add(values, extra, suspect, kind, row):
    """Add the measure of a sensor to the reading of its station and time."""
    value = feeds.number(row['valore'])
    if value is None or value in MISSING:
        return
    operator, state = row['idoperatore'], row['stato']
    # the name in `extra`: the mean and the sum are the sensor itself
    name = kind if operator in ('1', '4') else f'{kind} {operator}'
    column = COLUMNS.get((kind, operator))
    if kind == 'Direzione Vento' and value in DIRECTION_CODES:
        extra[name] = int(value)
    elif column is None:
        extra[name] = int(value) if value.is_integer() else value
    else:
        values[column] = value
        # the column is a whole number of degrees
        if column.endswith('_direction') and not value.is_integer():
            extra[name] = value
        if state not in VALID:
            suspect.add(column)
    if state and state != DEFAULT_STATE:
        extra.setdefault('stato', {})[name] = state


def _step(times):
    """Return the interval of a rain gauge (some report every minute).

    The smallest between two of its times; None without two, or one which does
    not divide an hour: no sum then.
    """
    ordered = sorted(times)
    step = min((b - a for a, b in pairwise(ordered)), default=None)
    if step is None or step > feeds.HOUR or feeds.HOUR % step:
        return None
    return step
