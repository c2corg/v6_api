"""The stations of MeteoSwiss, from its open data (data.geo.admin.ch).

CSV files by station, `;` separated, Windows-1252, times in UTC (CC BY 4.0,
« Source: MeteoSwiss »): the automatic network SwissMetNet (SMN, every 10
minutes) and the manual precipitation stations (NIME, one reading a day).
No key. Mapping and times: docs/weather-stations.md, "MeteoSwiss".

- `weather.meteoswiss.stations`: the lists, weekly. The codes of the stations
  kept are the state of its source;
- `weather.meteoswiss.smn`: one source by automatic station, its file of today
  (`_t_now`), and once a day the end of the file up to yesterday (`_t_recent`);
- `weather.meteoswiss.nime`: one source by manual station, its days of the year.

The hourly files are not used: their temperature, humidity and wind are means
of the hour.
"""

import csv
import io
import json
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import requests

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy, Window
from c2corg_api.models.weather_station import WeatherObservation
from c2corg_api.weather_stations import config, feeds
from c2corg_api.weather_stations.model import (
    AUTOMATIC,
    MANUAL,
    Observation,
    Station,
    station_id,
)

PROVIDER = 'meteoswiss'
ATTRIBUTION = 'Source: MeteoSwiss'
LICENSE = 'CC BY 4.0'
BASE_URL = 'https://data.geo.admin.ch/ch.meteoschweiz.ogd-'
ENCODING = 'cp1252'
LIST_SOURCE = 'list'
# a manual station often has the abbreviation of an automatic one
NIME_SUFFIX = '-nime'

# the cadence of the automatic stations
STEP = timedelta(minutes=10)
# the time of the last of them in a day
LAST_STEP = time(23, 50)
# `_t_recent` ends the day before: written again by then
RECENT_FROM = time(3, 30)
# its end read: some 3 days of 144 rows
RECENT_BYTES = 64 * 1024

# source field to column, automatic stations (10 minutes)
SMN_COLUMNS = {
    'tre200s0': 'temperature',
    'ure200s0': 'humidity',
    'fkl010z0': 'wind_speed',  # m/s: fu3010* are the same in km/h
    'dkl010z0': 'wind_direction',
    'fkl010z1': 'wind_gust',
    'rre150z0': 'precipitation',
    'htoauts0': 'snow_depth',
}
# the parameters of the inventory which show a sensor
SENSORS = {
    'smn': {
        'htoauts0': 'snow_depth',
        'tre200s0': 'temperature',
        'fkl010z0': 'wind',
        'dkl010z0': 'wind',
        'ure200s0': 'humidity',
        'rre150z0': 'precipitation',
    },
    'nime': {'hto000d0': 'snow_depth', 'rre150d0': 'precipitation'},
}
TIME_FIELD = 'reference_timestamp'
CODE_FIELD = 'station_abbr'
EXPECTED = {
    'smn': {CODE_FIELD, TIME_FIELD, 'tre200s0', 'fkl010z0', 'htoauts0'},
    'nime': {CODE_FIELD, TIME_FIELD, 'hto000d0', 'hns000d0'},
}
# the fields of the list of stations kept in `extra`
STATION_EXTRA = (
    'station_canton',
    'station_wigos_id',
    'station_type_en',
    'station_dataowner',
    'station_data_since',
    'station_height_barometer_masl',
    'station_exposition_en',
)


def file_url(network, abbr, name):
    abbr = abbr.lower()
    return f'{BASE_URL}{network}/{abbr}/ogd-{network}_{abbr}_{name}.csv'


def list_url(network, name):
    return f'{BASE_URL}{network}/ogd-{network}_meta_{name}.csv'


class MeteoSwissStationsHarvester(Harvester):
    """The lists of the stations of the two networks, weekly (one source)."""

    name = 'weather.meteoswiss.stations'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 1

    def sources(self):
        return [LIST_SOURCE]

    def url(self, source):
        return list_url('smn', 'stations')

    def fetch(self, source, state):
        # only the stations kept: stored again when a list or the rules change
        content = {
            network: kept_stations(
                network,
                feeds.get(list_url(network, 'stations')).content,
                feeds.get(list_url(network, 'datainventory')).content,
            )
            for network in SENSORS
        }
        return Payload(json.dumps(content, sort_keys=True).encode(), 'application/json')

    def store(self, session, source, payload):
        data = json.loads(payload.content)
        before = feeds.source_state(session, self, source)
        stations, state = [], {}
        for network, entries in data.items():
            found = [station_of(network, *entry) for entry in entries]
            feeds.check_list(
                len(found), len(before.get(network, [])), f'{self.name} {network}'
            )
            state[network] = sorted(s.code for s in found)
            stations += found
        # all of them: the subset applies to the sources of their observations
        feeds.save_selected(session, None, PROVIDER, stations)
        return Stored(state=state)


class _StationHarvester(Harvester):
    """One source by station of a network, those of the list."""

    network = None
    requests_per_minute = 10

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        codes = feeds.listed_codes(
            MeteoSwissStationsHarvester(), LIST_SOURCE, self.network
        )
        key = 'weather_stations.meteoswiss.stations'
        return config.chosen(self.settings, key, codes)


class MeteoSwissSmnHarvester(_StationHarvester):
    """The automatic stations (source: `DAV`), as one row an hour."""

    name = 'weather.meteoswiss.smn'
    network = 'smn'
    policy = Policy(default_every=60)
    keep_payloads_days = 1

    def url(self, source):
        return file_url('smn', source, 't_now')

    def fetch(self, source, state):
        now = feeds.now()
        read = state.data.get('recent')
        need_recent = read is None or (
            read < now.date().isoformat() and now.time() >= RECENT_FROM
        )
        # a 304 of today's file would leave out the recent one
        today = feeds.get(self.url(source), None if need_recent else state)
        recent = _recent_end(source) if need_recent else ''
        content = {'now': today.content.decode(ENCODING), 'recent': recent}
        return Payload(
            json.dumps(content).encode(),
            'application/json',
            today.etag,
            today.last_modified,
        )

    def store(self, session, source, payload):
        content = json.loads(payload.content)
        today = smn_readings(source, content['now'])
        recent = smn_readings(source, content['recent']) if content['recent'] else []
        # one series when the two files meet, else each covers only itself
        if recent and today and recent[-1].time >= today[0].time - STEP:
            series = [recent + today]
        else:
            series = [recent, today]
        station = station_id(PROVIDER, source)
        written = sum(
            feeds.save_observations(
                session,
                self.settings,
                feeds.hourly(station, readings, readings[0].time - STEP, STEP),
            )
            for readings in series
            if readings
        )
        state = dict(feeds.source_state(session, self, source))
        yesterday = feeds.now().date() - timedelta(days=1)
        # the file up to yesterday is read: not again today
        if recent and recent[-1].time >= datetime.combine(yesterday, LAST_STEP, UTC):
            state['recent'] = feeds.now().date().isoformat()
        return Stored(published=bool(written), state=state)


def _recent_end(source):
    """Return the header and the last lines of `_t_recent`, '' without them.

    On 1 January it is missing or empty: that of today is still read.
    """
    url = file_url('smn', source, 't_recent')
    try:
        header = feeds.get(url, headers={'Range': 'bytes=0-2047'}).content
        end = feeds.get(url, headers={'Range': f'bytes=-{RECENT_BYTES}'}).content
    except requests.HTTPError as e:
        # 416: an empty file has no range to give
        if e.response is None or e.response.status_code not in (404, 416):
            raise
        return ''
    if not header.strip():
        return ''
    # whole lines of the station: not the header, nor a line cut
    start = f'{source};'.encode()
    lines = [line for line in end.splitlines() if line.startswith(start)]
    return b'\n'.join([header.splitlines()[0], *lines]).decode(ENCODING)


class MeteoSwissNimeHarvester(_StationHarvester):
    """The manual stations (source: `ARO-nime`), a reading a day."""

    name = 'weather.meteoswiss.nime'
    network = 'nime'
    # written again in the night, the year in one file
    policy = Policy(
        tz=UTC,
        windows=(Window(time(3, 30), time(10), 60),),
        default_every=6 * 60,
    )
    keep_payloads_days = 7

    def url(self, source):
        return file_url('nime', source.removesuffix(NIME_SUFFIX), 'd_recent')

    def fetch(self, source, state):
        return feeds.get(self.url(source), state)

    def store(self, session, source, payload):
        observations = nime_observations(source, payload.content.decode(ENCODING))
        limit = feeds.now()
        written = feeds.save_observations(
            session,
            self.settings,
            _keep_the_eve(session, [o for o in observations if o.time <= limit]),
        )
        return Stored(published=bool(written))


def _keep_the_eve(session, observations):
    """Keep what fell before the first day of the file, as stored.

    The file holds the current year: what fell up to the morning of its first
    day is on the line of the day before, which it has no more from 2 January
    on, and a row is replaced as a whole. `observations`: in order of time.
    """
    if not observations:
        return observations
    first, *others = observations
    stored = session.get(
        WeatherObservation, (first.station_id, first.time), populate_existing=True
    )
    if first.new_snow is None and stored is not None:
        extra = dict(first.extra or {})
        if 'rre150d0' in (stored.extra or {}):
            extra.setdefault('rre150d0', stored.extra['rre150d0'])
        first = replace(
            first,
            new_snow=stored.new_snow,
            new_snow_hours=stored.new_snow_hours,
            extra=extra or None,
        )
    return [first, *others]


def read_csv(content, expected, what):
    """Return the rows of a file, as dicts of their non-empty fields."""
    reader = csv.DictReader(io.StringIO(content, newline=''), delimiter=';')
    missing = expected - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f'{what}: no column {", ".join(sorted(missing))}')
    return [{name: value for name, value in row.items() if value} for row in reader]


def kept_stations(network, stations, inventory):
    """Return the stations to keep of a list, as (entry, sensors)."""
    sensors = {}
    expected = {CODE_FIELD, 'parameter_shortname', 'data_till'}
    for row in read_csv(inventory.decode(ENCODING), expected, 'the inventory'):
        sensor = SENSORS[network].get(row['parameter_shortname'])
        # one measured no more has an end
        if sensor and not row.get('data_till', '').strip():
            sensors.setdefault(row[CODE_FIELD], set()).add(sensor)
    expected = {
        CODE_FIELD,
        'station_name',
        'station_height_masl',
        'station_coordinates_wgs84_lat',
        'station_coordinates_wgs84_lon',
    }
    found = []
    for row in read_csv(stations.decode(ENCODING), expected, 'the station list'):
        measured = sorted(sensors.get(row[CODE_FIELD], ()))
        if feeds.kept(_elevation(row), measured):
            found.append((row, measured))
    return sorted(found, key=lambda s: s[0][CODE_FIELD])


def _elevation(entry):
    value = feeds.number(entry.get('station_height_masl'))
    return None if value is None else round(value)


def station_of(network, entry, sensors):
    """Return the Station of an entry of a list."""
    manual = network == 'nime'
    elevation = _elevation(entry)
    extra = {name: entry[name] for name in STATION_EXTRA if name in entry}
    if feeds.number(entry.get('station_height_masl')) != elevation:
        extra['station_height_masl'] = entry['station_height_masl']
    code = entry[CODE_FIELD]
    return Station(
        provider=PROVIDER,
        code=code + NIME_SUFFIX if manual else code,
        name=entry['station_name'].strip() or code,
        country='LI' if entry.get('station_canton') == 'FL' else 'CH',
        lon=float(entry['station_coordinates_wgs84_lon']),
        lat=float(entry['station_coordinates_wgs84_lat']),
        elevation=elevation,
        kind=MANUAL if manual else AUTOMATIC,
        sensors=tuple(sensors),
        metadata_url=entry.get('station_url_en'),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra=extra,
    )


def _time(text):
    """Return a time of the files (`26.12.2026 19:30`, UTC)."""
    return datetime.strptime(text, '%d.%m.%Y %H:%M').replace(tzinfo=UTC)


def _rows(content, network, abbr):
    for row in read_csv(content, EXPECTED[network], abbr):
        if row.pop(CODE_FIELD) != abbr:
            raise ValueError(f'{abbr}: not the file of this station')
        yield _time(row.pop(TIME_FIELD)), row


def smn_readings(code, content):
    """Return the readings of a file of an automatic station, in order.

    The stamp of a row is the end of its 10 minutes.
    """
    readings = []
    for moment, row in _rows(content, 'smn', code):
        values, extra = {}, {}
        for name, raw in row.items():
            column = SMN_COLUMNS.get(name)
            number = feeds.number(raw)
            if column is None or number is None:
                extra[name] = feeds.value(raw)
                continue
            values[column] = number
            # whole degrees in the column
            if column == 'wind_direction' and not number.is_integer():
                extra[name] = number
        readings.append(feeds.Reading(moment, values, extra))
    return sorted(readings, key=lambda r: r.time)


def nime_observations(code, content):
    """Return the observations of the days of a manual station.

    A day D of the file gives two readings, at 06:00 UTC: its depth
    (`hto000d0`, the morning of D) and, in the row of D+1, what fell from D to
    D+1 (`hns000d0`, and the precipitation `rre150d0`).
    """
    found = {}

    def at(moment):
        return found.setdefault(moment, ({}, {}))

    for moment, row in _rows(content, 'nime', code.removesuffix(NIME_SUFFIX)):
        morning = moment.replace(hour=6)
        following = morning + timedelta(days=1)
        for name, raw in row.items():
            number = feeds.number(raw)
            if name == 'hto000d0' and number is not None:
                at(morning)[0]['snow_depth'] = number
            elif name == 'hns000d0' and number is not None:
                at(following)[0].update(new_snow=number, new_snow_hours=24)
            elif name == 'rre150d0':
                at(following)[1][name] = feeds.value(raw)
            else:
                at(morning)[1][name] = feeds.value(raw)
    station = station_id(PROVIDER, code)
    return [
        Observation(station, moment, extra=extra or None, **values)
        for moment, (values, extra) in sorted(found.items())
    ]
