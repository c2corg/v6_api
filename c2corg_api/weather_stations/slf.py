"""The stations of the SLF, from its measurement API.

https://measurement-api.slf.ch (CC BY 4.0, a link to www.slf.ch with the data):
the automatic IMIS stations and the study plots read by observers, both with
the values of the last 24 hours of all their stations in one request each. No
key. Mapping: docs/weather-stations.md, "SLF".

- `weather.slf.imis`: the stations, their measurements (every 30 minutes),
  precipitation (every 10) and daily snow, as one row an hour;
- `weather.slf.study_plot`: the stations and their measurements of the morning.
"""

import json
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta

from c2corg_api.harvest.harvester import Harvester, Stored
from c2corg_api.harvest.policy import Policy, Window
from c2corg_api.weather_stations import feeds
from c2corg_api.weather_stations.model import (
    AUTOMATIC,
    MANUAL,
    Observation,
    Station,
    station_id,
)

PROVIDER = 'slf'
ATTRIBUTION = 'WSL Institute for Snow and Avalanche Research SLF (www.slf.ch)'
LICENSE = 'CC BY 4.0'
BASE_URL = 'https://measurement-api.slf.ch/public/api/'
IMIS_URLS = {
    'stations': BASE_URL + 'imis/stations',
    'measurements': BASE_URL + 'imis/measurements',
    'precipitation': BASE_URL + 'imis/measurements-precipitation',
    'daily_snow': BASE_URL + 'imis/daily-snow',
}
STUDY_PLOT_URLS = {
    'stations': BASE_URL + 'study-plot/stations',
    'measurements': BASE_URL + 'study-plot/measurements',
}

# the cadences: of the measurements, and of the precipitation
STEP = timedelta(minutes=30)
PRECIPITATION_STEP = timedelta(minutes=10)
# a series this far behind the other has stopped: it is not waited for
LATE = timedelta(hours=2)

# source field to column, of the IMIS measurements
COLUMNS = {
    'HS': 'snow_depth',
    'TA_30MIN_MEAN': 'temperature',
    'RH_30MIN_MEAN': 'humidity',
    'VW_30MIN_MEAN': 'wind_speed',
    'VW_30MIN_MAX': 'wind_gust',
    'DW_30MIN_MEAN': 'wind_direction',
}
PRECIPITATION_FIELD = 'RR_10MIN_SUM'
# a field renamed would leave its column empty without a word
EXPECTED = {'HS', 'TA_30MIN_MEAN', 'VW_30MIN_MEAN'}
SENSORS = {
    'snow_depth': 'snow_depth',
    'temperature': 'temperature',
    'humidity': 'humidity',
    'wind_speed': 'wind',
    'wind_gust': 'wind',
    'wind_direction': 'wind',
}
# the fields of a record which say whose and when it is
KEYS = ('station_code', 'measure_date')
# the fields of the list which have a column
STATION_COLUMNS = ('code', 'label', 'lon', 'lat', 'country_code')


class SlfImisHarvester(Harvester):
    """The automatic stations (one source)."""

    name = 'weather.slf.imis'
    policy = Policy(default_every=30, after_publication_every=None)
    # some 5 MB every half hour, held by the service for 24 hours
    keep_payloads_days = 0

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        return ['imis']

    def url(self, source):
        return IMIS_URLS['measurements']

    def fetch(self, source, state):
        return _fetch(IMIS_URLS)

    def store(self, session, source, payload):
        data = json.loads(payload.content)
        listed = _listed(session, self, source, data['stations'])
        readings, sensors, covered_from, covered_to = imis_readings(data)
        stations = [
            station_of(entry, sensors[entry['code']], AUTOMATIC)
            for entry in data['stations']
        ]
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        observations = (
            observation
            for code, station in selected.items()
            for observation in feeds.hourly(
                station.id,
                readings[code],
                covered_from,
                PRECIPITATION_STEP,
                covered_to.get(code),
            )
        )
        written = feeds.save_observations(session, self.settings, observations)
        return Stored(published=bool(written), state=listed)


class SlfStudyPlotHarvester(Harvester):
    """The study plots, read once a day around 06:00 UTC (one source)."""

    name = 'weather.slf.study_plot'
    policy = Policy(
        tz=UTC,
        windows=(Window(time(6, 15), time(10), 30),),
        default_every=3 * 60,
    )
    keep_payloads_days = 1

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        return ['study_plot']

    def url(self, source):
        return STUDY_PLOT_URLS['measurements']

    def fetch(self, source, state):
        return _fetch(STUDY_PLOT_URLS)

    def store(self, session, source, payload):
        data = json.loads(payload.content)
        # the plots observed: fewer, or none, out of the season (no check_list)
        if not isinstance(data['stations'], list):
            raise ValueError(f'{self.name}: no list of stations')
        stations = [
            station_of(entry, {'snow_depth'}, MANUAL) for entry in data['stations']
        ]
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        # none out of the season
        observations = [
            study_plot_observation(record)
            for record in data['measurements']
            if record['station_code'] in selected
        ]
        written = feeds.save_observations(session, self.settings, observations)
        return Stored(published=bool(written))


def _fetch(urls):
    # several files: no conditional GET
    return feeds.combined(
        **{name: feeds.get(url).content for name, url in urls.items()}
    )


def _listed(session, harvester, source, entries):
    """Check the list of stations, return the state of the source."""
    before = feeds.source_state(session, harvester, source).get('stations', 0)
    feeds.check_list(len(entries), before, harvester.name)
    return {'stations': len(entries)}


def station_of(entry, sensors, kind):
    """Return the Station of an entry of a list."""
    elevation = round(entry['elevation'])
    extra = {
        name: value
        for name, value in entry.items()
        if name not in STATION_COLUMNS
        and value not in (None, '')
        # the altitude is in its column, unless that rounded it
        and not (name == 'elevation' and value == elevation)
    }
    return Station(
        provider=PROVIDER,
        code=entry['code'],
        name=entry['label'].strip() or entry['code'],
        country=entry['country_code'],
        lon=entry['lon'],
        lat=entry['lat'],
        elevation=elevation,
        kind=kind,
        sensors=tuple(sorted(sensors)),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra=extra,
    )


def imis_readings(data):
    """Return the readings and the sensors of each station, and the window.

    The window: the time after which the files hold every reading (the service
    sends the last 24 hours, of a start of its own for each file), and by
    station the time up to which its measurements and precipitation both have
    come: the one may be published before the other.
    """
    measurements, precipitation = data['measurements'], data['precipitation']
    missing = EXPECTED - {name for record in measurements for name in record}
    if missing:
        raise ValueError(f'slf: no {", ".join(sorted(missing))} in the measurements')
    if not any(PRECIPITATION_FIELD in record for record in precipitation):
        raise ValueError(f'slf: no {PRECIPITATION_FIELD} in the precipitation')

    readings, sensors = defaultdict(list), defaultdict(set)
    # by station, the last time of each series
    ends = defaultdict(dict)
    for record in measurements:
        reading = _measurement(record)
        code = record['station_code']
        readings[code].append(reading)
        sensors[code] |= {SENSORS[name] for name in reading.values}
        _came(ends[code], 'measurements', reading.time)
    for record in precipitation:
        value = feeds.number(record.get(PRECIPITATION_FIELD))
        if value is None:
            continue
        code, moment = record['station_code'], _time(record)
        readings[code].append(feeds.Reading(moment, values={'precipitation': value}))
        sensors[code].add('precipitation')
        _came(ends[code], 'precipitation', moment)
    # the daily snow, modelled by the SLF: not measured, so in `extra`, of the
    # row of its time (00:00)
    for record in data['daily_snow']:
        values = _fields(record)
        if values:
            readings[record['station_code']].append(
                feeds.Reading(_time(record), extra={'daily_snow': values})
            )
    covered_from = max(
        min(map(_time, measurements)) - STEP,
        min(map(_time, precipitation)) - PRECIPITATION_STEP,
    )
    covered_to = {code: _covered_to(series) for code, series in ends.items()}
    return readings, sensors, covered_from, covered_to


def _came(series, name, moment):
    series[name] = max(moment, series.get(name, moment))


def _covered_to(series):
    newest = max(series.values())
    return min(end for end in series.values() if newest - end <= LATE)


def _measurement(record):
    values, extra = {}, {}
    for name, value in _fields(record).items():
        column = COLUMNS.get(name)
        found = feeds.number(value)
        if column is None or found is None:
            extra[name] = value
            continue
        values[column] = found
        # whole degrees in the column
        if column == 'wind_direction' and not found.is_integer():
            extra[name] = value
    return feeds.Reading(_time(record), values, extra)


def study_plot_observation(record):
    """Return the observation of a record of a study plot: `HN_1D` is measured."""
    values, extra = {}, {}
    for name, value in _fields(record).items():
        found = feeds.number(value)
        if name == 'HS' and found is not None:
            values['snow_depth'] = found
        elif name == 'HN_1D' and found is not None:
            values['new_snow'] = found
            values['new_snow_hours'] = 24
        else:
            extra[name] = value
    return Observation(
        station_id(PROVIDER, record['station_code']),
        _time(record),
        extra=extra or None,
        **values,
    )


def _fields(record):
    return {
        name: value
        for name, value in record.items()
        if name not in KEYS and value not in (None, '')
    }


def _time(record):
    """Return the UTC time of a record (the daily ones are written without)."""
    moment = datetime.fromisoformat(record['measure_date'])
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
