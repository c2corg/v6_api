"""The daily archive of ARPA Piemonte, into `weather_observation_days`.

The live feed holds 3.5 days: the days before come from the documented API
`meteoidro`, snow (`nivo`) and weather (`meteo`), validated and published later
(docs/weather-stations.md, "ARPA archive").

The harvester `weather.arpa_piemonte.archive`, one source by Piemonte station,
reads them from 1 January of the year before at first (as far back as a file of
Météo-France goes), then weekly from the last day it got of each. The framework
spreads the requests, retries a failed station later, and an interrupted run
goes on with the stations left.
"""

import json
import time
from datetime import date, timedelta
from itertools import batched

import requests
from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models import DBSession
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.weather_station import WeatherObservationDay, WeatherStation
from c2corg_api.weather_stations import days
from c2corg_api.weather_stations.arpa_piemonte import (
    PROVIDER,
    TIMEOUT,
    USER_AGENT,
    ArpaPiemonteObservationsHarvester,
)
from c2corg_api.weather_stations.model import PLAUSIBLE, station_id

API_URL = 'https://utility.arpa.piemonte.it/meteoidro/'
BATCH = 1000
# seconds between two requests: be gentle
PAUSE = 4
# the validated days read again, in case they were corrected
AGAIN = timedelta(days=30)
# seconds the lists of stations of the archive are kept
LIST_TTL = 3600
# a station of the archive with the same code is the same one when this close
NEAR_METRES = 200
NEAR_ELEVATION = 30

# by dataset: the list of its stations, the field of a station giving its
# measuring point (also the filter of the days), and the list of the days
DATASETS = {
    'nivo': (
        'stazione_nivologica/',
        'fk_id_punto_misura_nivo',
        'dati_giornalieri_nivo/',
    ),
    'meteo': (
        'stazione_meteorologica/',
        'fk_id_punto_misura_meteo',
        'dati_giornalieri_meteo/',
    ),
}
# the fields of a day: their column, and the range a value must be in
COLUMN_OF = {
    'hs': ('snow_depth', PLAUSIBLE['snow_depth']),
    'hn': ('new_snow_24h', PLAUSIBLE['new_snow']),
    'tmin': ('temperature_min', PLAUSIBLE['temperature_min']),
    'tmax': ('temperature_max', PLAUSIBLE['temperature_max']),
    'tmedia': ('temperature_mean', PLAUSIBLE['temperature']),
    # mm of the day
    'ptot': ('precipitation', (0, 1000)),
    # m/s, unlike the live feed
    'vmedia': ('wind_speed_mean', PLAUSIBLE['wind_speed']),
    'vraffica': ('wind_gust_max', PLAUSIBLE['wind_gust']),
    'umedia': ('humidity_mean', PLAUSIBLE['humidity']),
}
SECTORS = (
    'N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW'.split()  # as ARPA
)
# minutes of the day, stored as a share of it
SHARE_OF = {
    'tempo_permanenza': 'wind_direction_main_share',
    'durata_calma': 'wind_calm_share',
}
COLUMNS = (
    *(column for column, _ in COLUMN_OF.values()),
    'wind_direction_main',
    *SHARE_OF.values(),
)
# what names a record, not a measure
KEYS = ('url', 'data', 'fk_id_punto_misura_nivo', 'fk_id_punto_misura_meteo')

# the lists of stations of the archive: path to (time read, entries)
_lists = {}


def get_json(url, params=None):
    response = requests.get(
        url, params=params, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def pages(path, params=None):
    """Yield the results of a list of the API, page by page."""
    url = API_URL + path
    while url:
        time.sleep(PAUSE)
        data = get_json(url, params)
        yield from data['results']
        # the link of the next page holds the parameters
        url, params = data['next'], None
        if url:
            url = url.replace('http://', 'https://', 1)


def listed(path):
    """Return the stations of a list of the archive, read once an hour."""
    read, entries = _lists.get(path, (None, None))
    if read is None or time.monotonic() - read > LIST_TTL:
        entries = list(pages(path))
        _lists[path] = (time.monotonic(), entries)
    return entries


def point_of(station, lon, lat, entries, key):
    """Return the measuring point of the archive of a station, else None.

    `entries`: the stations of the archive of a dataset, `key` their field of
    the point. Their `codice_stazione` is the code of the live feed (`PIE_004`:
    `004`); the place is checked too.
    """
    code = station.code.partition('_')[2]
    points = {
        entry[key].partition('?')[0].rstrip('/').rsplit('/', 1)[1]
        for entry in entries
        if entry['codice_stazione'] == code
        and _metres(lon, lat, entry) <= NEAR_METRES
        and station.elevation is not None
        and abs(entry['quota_stazione'] - station.elevation) <= NEAR_ELEVATION
    }
    return points.pop() if len(points) == 1 else None


def _metres(lon, lat, entry):
    # good enough over a few hundred metres at this latitude
    dx = (entry['longitudine_e_wgs84_d'] - lon) * 78_000
    dy = (entry['latitudine_n_wgs84_d'] - lat) * 111_000
    return (dx**2 + dy**2) ** 0.5


def days_of(station, datasets):
    """Return the rows of the days of the records of the datasets, by day.

    A value outside its range is kept in `extra`, as are the other fields.
    """
    rows = {}
    # the weather last: its temperatures win over those of the snow
    for name in DATASETS:
        for record in datasets.get(name, ()):
            day = date.fromisoformat(record['data'])
            row = rows.get(day)
            if row is None:
                row = rows[day] = {
                    'station_id': station,
                    'day': day,
                    'source': 'archive',
                    **dict.fromkeys(COLUMNS),
                    'extra': {},
                }
            _fill(row, record)
    for row in rows.values():
        row['extra'] = row['extra'] or None
    return [
        row
        for _, row in sorted(rows.items())
        if row['extra'] or any(row[column] is not None for column in COLUMNS)
    ]


def _fill(row, record):
    for field, value in record.items():
        if field in KEYS or value in (None, ''):
            continue
        if field in COLUMN_OF:
            column, (low, high) = COLUMN_OF[field]
            if low <= value <= high:
                row[column] = value
                continue
        elif field == 'settore_prevalente' and value in SECTORS:
            row['wind_direction_main'] = SECTORS.index(value) * days.SECTOR
            continue
        elif field in SHARE_OF and 0 <= value <= 1440:
            row[SHARE_OF[field]] = round(value / 14.4, 1)
            continue
        row['extra'][field] = value


def save_days(session, rows):
    """Add or correct days of the archive, return how many changed.

    A day computed from observations is not replaced, only its new snow filled
    when it has none; unless it is partial (days.PARTIAL, the first day of the
    harvest): the archive then takes it over. A value the archive does not
    have never erases a stored one.
    """
    day = WeatherObservationDay
    written = 0
    for batch in batched(rows, BATCH, strict=False):
        statement = insert(day).values(list(batch))
        new = statement.excluded
        takes_over = or_(day.source == 'archive', day.observations < days.PARTIAL)
        changes = {
            name: case(
                (takes_over, func.coalesce(new[name], getattr(day, name))),
                else_=getattr(day, name),
            )
            for name in COLUMNS
        }
        changes['new_snow_24h'] = case(
            (takes_over, func.coalesce(new.new_snow_24h, day.new_snow_24h)),
            else_=func.coalesce(day.new_snow_24h, new.new_snow_24h),
        )
        merged = func.coalesce(day.extra.op('||')(new.extra), new.extra, day.extra)
        changes['extra'] = case((takes_over, merged), else_=day.extra)
        changes['source'] = case((takes_over, 'archive'), else_=day.source)
        changed = or_(
            *(
                getattr(day, name).is_distinct_from(value)
                for name, value in changes.items()
            )
        )
        written += session.execute(
            statement.on_conflict_do_update(
                index_elements=['station_id', 'day'], set_=changes, where=changed
            )
        ).rowcount
    return written


class ArpaPiemonteArchiveHarvester(Harvester):
    """The days of the archive of a Piemonte station, weekly."""

    name = 'weather.arpa_piemonte.archive'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 7
    # a station is a few requests to a slow API
    requests_per_minute = 2

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        # the archive has Piemonte only, not the networks it relays
        codes = ArpaPiemonteObservationsHarvester(self.settings).sources()
        return [code for code in codes if code.startswith('PIE_')]

    def url(self, source):
        return API_URL

    def fetch(self, source, state):
        point = func.ST_Transform(WeatherStation.geom, 4326)
        query = select(WeatherStation, func.ST_X(point), func.ST_Y(point)).where(
            WeatherStation.id == station_id(PROVIDER, source)
        )
        with Session(DBSession.get_bind()) as session:
            found = session.execute(query).first()
        if found is None:
            raise ValueError(f'{source}: station not stored')
        content = {}
        for name, (station_list, key, path) in DATASETS.items():
            measuring_point = point_of(*found, listed(station_list), key)
            if measuring_point is None:
                continue
            params = {key: measuring_point, 'data_min': _since(state.data.get(name))}
            content[name] = list(pages(path, params))
        return Payload(json.dumps(content, sort_keys=True).encode(), 'application/json')

    def store(self, session, source, payload):
        datasets = json.loads(payload.content)
        written = save_days(session, days_of(station_id(PROVIDER, source), datasets))
        # the last day got, by dataset: the snow is months behind the weather
        row = session.get(HarvestSource, self.source_id(source))
        state = dict((row and row.state) or {})
        for name, records in datasets.items():
            if records:
                state[name] = max(record['data'] for record in records)
        return Stored(published=bool(written), state=state)


def _since(last):
    """Return the first day to ask for, `last` being the last one got."""
    if last:
        return (date.fromisoformat(last) - AGAIN).isoformat()
    return date(days.day_of(days.now()).year - 1, 1, 1).isoformat()
