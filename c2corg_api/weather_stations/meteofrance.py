"""The stations of Météo-France, harvested daily from its open data files.

One file of the hourly observations by département (« Données climatologiques
de base - horaires », Licence Ouverte 2.0), without key: gzipped CSV, `;`
separated, some 20 MB and 800,000 rows of 200 columns, the rows of a station
together and in time order, in UTC. The fields: H_descriptif_champs.csv next
to them.

The scheduler has a few hundred MB: the file is held as downloaded and read as
a stream, twice: the stations first, then their observations, a station at a
time.

Stored: the stations from 800 m up with a snow depth, a wind or a
precipitation sensor, found in the data. At the first run of a station, its
observations of the retention (days.RETENTION) and the summaries of all its
days in the file; afterwards the last 30 days only, corrected by Météo-France
for a while.
"""

import csv
import gzip
import io
import logging
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from datetime import time as clock
from itertools import groupby
from operator import itemgetter

import requests
from sqlalchemy import select

from c2corg_api.harvest.harvester import Harvester, NotModified, Payload, Stored
from c2corg_api.harvest.policy import Policy, Window
from c2corg_api.models.weather_station import WeatherStation
from c2corg_api.weather_stations import config, days, feeds, store
from c2corg_api.weather_stations.model import (
    AUTOMATIC,
    MANUAL,
    Observation,
    Station,
    station_id,
)

log = logging.getLogger(__name__)

PROVIDER = 'meteofrance'
ATTRIBUTION = 'Météo-France'
LICENSE = 'Licence Ouverte 2.0'
FILE_URL = (
    'https://meteofrance.s3.sbg.io.cloud.ovh.net/data/synchro_ftp/BASE/HOR/'
    'H_{department}_latest-{first}-{last}.csv.gz'
)
METADATA_URL = (
    'https://donneespubliques.meteofrance.fr/metadonnees_publiques/fiches/'
    'fiche_{code}.pdf'
)
USER_AGENT = 'camptocamp.org weather stations (+https://www.camptocamp.org)'
TIMEOUT = (5, 60)
# for the whole download: TIMEOUT only bounds each read, and the lease of a
# source is 10 minutes
FETCH_SECONDS = 180

# the départements with a station to keep (checked in their files, 2026-12-24):
# Alps and Provence, Pyrenees, Massif Central, Jura, Vosges, Corsica (20)
DEPARTMENTS = (
    *('01', '04', '05', '06', '26', '38', '73', '74', '83', '84'),
    *('09', '11', '31', '64', '65', '66'),
    *('03', '07', '12', '15', '19', '30', '34', '42', '43', '48', '63', '69', '81'),
    *('25', '39', '67', '68', '70', '88', '90'),
    '20',
)

# from there up, and every snow station of an unknown elevation
MIN_ELEVATION = 800
# fewer rows a day than this: read by an observer (24 for an automatic one)
MANUAL_ROWS_A_DAY = 12
# the values and their quality codes are corrected afterwards
WINDOW = timedelta(days=30)

# source field to column
COLUMNS = {
    'NEIGETOT': 'snow_depth',
    'T': 'temperature',
    'TN': 'temperature_min',
    'TX': 'temperature_max',
    'FF': 'wind_speed',
    'DD': 'wind_direction',
    'FXI': 'wind_gust',
    'DXI': 'wind_gust_direction',
    'U': 'humidity',
    'RR1': 'precipitation_1h',
}
INTEGER_COLUMNS = {'wind_direction', 'wind_gust_direction'}
# the new snow, and the hours it is measured over: the first given is taken
NEW_SNOW = (('HNEIGEF', 6), ('HNEIGEFI3', 3), ('HNEIGEFI1', 1))
# the fields that show a station has a sensor
SENSOR_FIELDS = {
    'snow_depth': ('NEIGETOT',),
    'temperature': ('T', 'TN', 'TX'),
    'wind': ('FF', 'DD', 'FXI', 'DXI'),
    'humidity': ('U',),
    'precipitation': ('RR1',),
}
# the fields of the station, the same on each of its rows
STATION_FIELDS = ('NUM_POSTE', 'NOM_USUEL', 'LAT', 'LON', 'ALTI')
TIME_FIELD = 'AAAAMMJJHH'
# quality code of a doubtful value
DOUBTFUL = '2'


@dataclass(frozen=True)
class FilePayload(Payload):
    """A file, with its address and what the last harvest of the source left."""

    url: str = ''
    previous: dict = field(default_factory=dict)


def file_urls(department, year):
    """Return the addresses of the file of a département, the likely first.

    The name holds the years, the last one and the current one: it changes in
    January, some days after the new year.
    """
    return [
        FILE_URL.format(department=department, first=y - 1, last=y)
        for y in (year, year - 1)
    ]


class MeteoFranceStationsHarvester(Harvester):
    """The stations of each mountain département (source: its number)."""

    name = 'weather.meteofrance'
    # the files are written again every night, before 07:00 UTC: read once a
    # day, again every hour until it is there
    policy = Policy(
        tz=UTC,
        windows=(Window(clock(7, 15), clock(13), 60),),
        default_every=24 * 60,
        after_publication_every=24 * 60,
    )
    # 20 MB a day each, read again from them if needed
    keep_payloads_days = 0
    # a file a tick: some tens of seconds, and the other harvests wait for it
    requests_per_minute = 1

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        key = 'weather_stations.meteofrance.departments'
        return config.chosen(self.settings, key, DEPARTMENTS)

    def url(self, source):
        return file_urls(source, _now().year)[0]

    def fetch(self, source, state):
        urls = file_urls(source, _now().year)
        for url in urls:
            headers = {'User-Agent': USER_AGENT}
            # an ETag or a date means nothing for the other file
            if url == state.data.get('url'):
                headers |= state.conditional_headers()
            with requests.get(
                url, headers=headers, timeout=TIMEOUT, stream=True
            ) as response:
                if response.status_code == 404:
                    continue
                if response.status_code == 304:
                    raise NotModified()
                response.raise_for_status()
                return FilePayload(
                    _download(response, url),
                    response.headers.get('Content-Type'),
                    response.headers.get('ETag'),
                    response.headers.get('Last-Modified'),
                    url=url,
                    previous=state.data,
                )
        raise ValueError(f'{source}: no file (404): {", ".join(urls)}')

    def store(self, session, source, payload):
        stations, until = scan(payload.content)
        if until is None:
            raise ValueError(f'{source}: no observations in {payload.url}')
        known = set(
            session.scalars(
                select(WeatherStation.id).where(
                    WeatherStation.id.in_([s.id for s in stations.values()])
                )
            )
        )
        store.save_stations(session, stations.values())
        # the oldest observation kept, and the first day read again of the known
        # stations: further back, their days are computed again from the file
        kept = days.retention_start(_now(), config.retention(self.settings))
        window = None
        if previous := payload.previous.get('until'):
            last = min(until, datetime.fromisoformat(previous))
            window = days.start_of(days.day_of(last) - WINDOW)
        # a station not stored yet is read as at a first harvest: the whole file
        since = {
            code: window if previous and station.id in known else None
            for code, station in stations.items()
        }
        manual = {s.id for s in stations.values() if s.kind == MANUAL}
        written = summaries = 0
        for rows in observations(payload.content, since):
            ended = []
            retained = _retained(rows, kept, ended, manual)
            written += store.save_observations(session, retained)
            summaries += days.save_days(session, ended)
        log.info(
            'Météo-France %s: %d stations, %d observations and %d days written',
            source,
            len(stations),
            written,
            summaries,
        )
        return Stored(
            published=bool(written),
            state={'url': payload.url, 'until': until.isoformat()},
        )


def _retained(rows, kept, summaries, manual):
    """Yield the observations of a station to store: those of the retention.

    The summaries of the days of all of them are added to `summaries`.
    """
    summarizer = days.Summarizer(manual)
    for o in rows:
        summaries += summarizer.add(o)
        if o.time >= kept:
            yield o
    summaries += summarizer.close()


def _download(response, url):
    deadline = time.monotonic() + FETCH_SECONDS
    content = bytearray()
    for chunk in response.iter_content(1 << 16):
        content += chunk
        if time.monotonic() > deadline:
            raise ValueError(f'{url}: not downloaded within {FETCH_SECONDS} s')
    return bytes(content)


def read_rows(content):
    """Return the column names of a file, and its rows, read as they are asked."""
    stream = io.TextIOWrapper(
        gzip.GzipFile(fileobj=io.BytesIO(content)), encoding='utf-8', newline=''
    )
    reader = csv.reader(stream, delimiter=';')
    header = next(reader, [])
    missing = {*STATION_FIELDS, TIME_FIELD, *COLUMNS} - set(header)
    if missing:
        raise ValueError(f'no column {", ".join(sorted(missing))}')
    return header, reader


def scan(content):
    """Return the stations to keep of a file (by code), and its last time."""
    header, rows = read_rows(content)
    code_at, when_at = header.index('NUM_POSTE'), header.index(TIME_FIELD)
    sensor_fields = {
        sensor: [header.index(name) for name in names]
        for sensor, names in SENSOR_FIELDS.items()
    }
    stations = {}
    until = ''
    for code, group in groupby(rows, itemgetter(code_at)):
        if code in stations:
            # read a station at a time: its rows must be together
            raise ValueError(f'the rows of station {code} are apart')
        sensors, missing = set(), dict(sensor_fields)
        count = day_count = 0
        day = last = None
        for row in group:
            count += 1
            if row[when_at][:8] != day:
                day = row[when_at][:8]
                day_count += 1
            if missing:
                for sensor, indexes in list(missing.items()):
                    if any(row[i] for i in indexes):
                        sensors.add(sensor)
                        del missing[sensor]
            last = row
        until = max(until, last[when_at])
        stations[code] = _station(header, last, sensors, count / day_count)
    selected = {code: s for code, s in stations.items() if s is not None}
    return selected, _time(until) if until else None


def _station(header, row, sensors, rows_a_day):
    """Return the station of a row, None if not one to keep."""
    value = dict(zip(header, row, strict=True))
    elevation = round(float(value['ALTI'])) if value['ALTI'] else None
    if elevation is None:
        if 'snow_depth' not in sensors:
            return None
    elif elevation < MIN_ELEVATION or not sensors & feeds.KEPT_SENSORS:
        return None
    code = value['NUM_POSTE']
    return Station(
        provider=PROVIDER,
        code=code,
        name=value['NOM_USUEL'].strip(),
        country='FR',
        lon=float(value['LON']),
        lat=float(value['LAT']),
        elevation=elevation,
        attribution=ATTRIBUTION,
        license=LICENSE,
        kind=MANUAL if rows_a_day < MANUAL_ROWS_A_DAY else AUTOMATIC,
        sensors=tuple(sorted(sensors)),
        metadata_url=METADATA_URL.format(code=code),
    )


def observations(content, since):
    """Yield the observations of each station of `since`, a station at a time.

    `since`: {station code: the time to read from, None: all}. Each iterator is
    read before the next one.
    """
    header, rows = read_rows(content)
    parse = row_parser(header)
    code_at, time_at = header.index('NUM_POSTE'), header.index(TIME_FIELD)
    for code, group in groupby(rows, itemgetter(code_at)):
        if code not in since:
            continue
        if start := since[code]:
            # as written in the file, to parse no more rows than needed
            first = start.astimezone(UTC).strftime('%Y%m%d%H')
            group = (row for row in group if row[time_at] >= first)
        yield map(parse, group)


def row_parser(header):
    """Return the function that reads a row of these columns as an Observation.

    Nothing is lost: each non-empty field is in a column, converted by a
    reversible conversion, or in `extra` under its name, the quality codes in
    `extra.Q`.
    """
    index = {name: i for i, name in enumerate(header)}
    # the quality code of the field X is the column 'QX' ('T': 'QT')
    code_at = {
        name[1:]: i
        for name, i in index.items()
        if name[:1] == 'Q' and name[1:] in index
    }
    fields = [
        (name, i, code_at.get(name))
        for name, i in index.items()
        if name not in (*STATION_FIELDS, TIME_FIELD)
        and not (name[:1] == 'Q' and name[1:] in index)
    ]
    code_index = index['NUM_POSTE']
    time_index = index[TIME_FIELD]

    def parse(row):
        values, extra, codes, suspect = {}, {}, [], set()
        for name, at, quality_at in fields:
            raw = row[at]
            code = row[quality_at] if quality_at is not None else ''
            column = COLUMNS.get(name)
            if code:
                codes.append((name, code, bool(raw)))
            elif raw and quality_at is not None:
                codes.append((name, '', True))
            if not raw:
                continue
            if column is None:
                extra[name] = _extra_value(raw)
                continue
            number = _float(raw)
            if number is None:
                extra[name] = raw
                continue
            if column in INTEGER_COLUMNS:
                if not number.is_integer():
                    extra[name] = _extra_value(raw)
                number = round(number)
            values[column] = number
            if code == DOUBTFUL:
                suspect.add(column)
        for name, hours in NEW_SNOW:
            number = _float(extra.get(name))
            if number is not None:
                del extra[name]
                values['new_snow'] = number
                values['new_snow_hours'] = hours
                at = code_at.get(name)
                if at is not None and row[at] == DOUBTFUL:
                    suspect.add('new_snow')
                break
        if codes:
            extra['Q'] = _quality(codes)
        return Observation(
            station_id(PROVIDER, row[code_index]),
            _time(row[time_index]),
            suspect=frozenset(suspect),
            extra=extra or None,
            **values,
        )

    return parse


def _quality(codes):
    """Return `extra.Q`: the most frequent code, then the fields that differ.

    A field with a value has the code '*' unless listed (null: none); a field
    without a value has a code only if listed.
    """
    common = Counter(code for _, code, valued in codes if valued and code)
    quality = {}
    most = None
    if common:
        most = common.most_common(1)[0][0]
        quality['*'] = _code(most)
    for name, code, valued in codes:
        if not valued or code != most:
            quality[name] = _code(code) if code else None
    return quality


def _code(code):
    return int(code) if code.isdecimal() else code


def _float(text):
    try:
        number = float(text)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _extra_value(text):
    """Return a field as a number when it can be written back the same."""
    try:
        number = int(text)
    except ValueError:
        number = _float(text)
        return number if number is not None and repr(number) == text else text
    return number if str(number) == text else text


def _time(text):
    return datetime(
        int(text[:4]), int(text[4:6]), int(text[6:8]), int(text[8:10]), tzinfo=UTC
    )


def _now():
    return datetime.now(UTC)
