"""The stations and snow plots of Meteotrentino, Province of Trento (CC BY).

The web service of dati.meteotrentino.it, no key. Mapping, units and times:
docs/weather-stations.md, "Meteotrentino".

- `weather.meteotrentino.stations` (source `list`): the list of the stations,
  weekly;
- `weather.meteotrentino.observations` (one source by station of the list): its
  values of yesterday and today, every 15 minutes, as one row an hour;
- `weather.meteotrentino.snow_plots` (source `snow_plots`): the sites read by
  observers and their readings of the last week.
"""

import json
import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from defusedxml.ElementTree import fromstring

from c2corg_api.harvest.harvester import Harvester, NotModified, Payload, Stored
from c2corg_api.harvest.policy import Policy, Window
from c2corg_api.weather_stations import config, feeds, store
from c2corg_api.weather_stations.model import MANUAL, Observation, Station

PROVIDER = 'meteotrentino'
ATTRIBUTION = 'Meteotrentino - Provincia autonoma di Trento'
LICENSE = 'CC BY 4.0'
BASE_URL = 'https://dati.meteotrentino.it/service.asmx/'
STATIONS_URL = BASE_URL + 'getListOfMeteoStations'
DATA_URL = BASE_URL + 'getLastDataOfMeteoStation?codice={code}'
PLOTS_URL = BASE_URL + 'listaCampiNeveJson'
READINGS_URL = BASE_URL + 'tuttiUltimiRilieviNeve'
NAMESPACE = '{http://www.meteotrentino.it/}'
LIST_SOURCE = 'list'
PLOTS_SOURCE = 'snow_plots'
SUBSET = f'weather_stations.{PROVIDER}.stations'
STATION_FIELDS = ('code', 'name', 'elevation', 'latitude', 'longitude', 'enddate')
STEP = timedelta(minutes=15)
# a station without snow nor wind is asked again after this
RECHECK = timedelta(days=1)

# the values of a station: element of a list: its units
UNITS = {
    'air_temperature': {'UM': '°C'},
    'precipitation': {'UM': 'mm'},
    'snow_depth': {'UM': 'cm'},
    'relative_humidity': {'UM': '%'},
    'global_radiation': {'UM': 'W/mq'},
    'wind10m': {'UM_speed': 'm/s', 'UM_windgust': 'm/s', 'UM_direction': 'gN'},
}
# (element, child): column
COLUMNS = {
    ('air_temperature', 'value'): 'temperature',
    ('precipitation', 'value'): 'precipitation',
    ('snow_depth', 'value'): 'snow_depth',
    ('relative_humidity', 'value'): 'humidity',
    ('wind10m', 'speed_value'): 'wind_speed',
    ('wind10m', 'windgust'): 'wind_gust',
    ('wind10m', 'direction_value'): 'wind_direction',
}
# element: sensor
SENSORS = {
    'air_temperature': 'temperature',
    'precipitation': 'precipitation',
    'snow_depth': 'snow_depth',
    'relative_humidity': 'humidity',
    'wind10m': 'wind',
}

# the clock of the observers
TZ = ZoneInfo('Europe/Rome')
# fields of a reading of a snow plot which are not measurements
PLOT_KEYS = ('dataMis', 'codStaz', 'oraDB')
# a depth from this is a code, not centimetres
CODES_FROM = 800
# 8NN, but 899: NN cm of new snow, with rain (as the service decodes them)
WITH_RAIN = re.compile(r'8(?!99)(\d\d)')
# what the observer leaves empty: `/`, `//`, `///`
EMPTY = re.compile(r'/*')


def _root(content, name):
    root = fromstring(content)
    if root.tag != NAMESPACE + name:
        raise ValueError(f'meteotrentino: {root.tag} instead of {name}')
    return root


def _fields(element):
    return {c.tag.removeprefix(NAMESPACE): (c.text or '').strip() for c in element}


def listed_stations(content):
    """Return the stations measuring, high enough: {code: its fields}."""
    rows = [_fields(e) for e in _root(content, 'ArrayOfPointOfMeasureInfo')]
    missing = set(STATION_FIELDS) - {name for row in rows for name in row}
    if missing:
        raise ValueError(f'meteotrentino: no {", ".join(sorted(missing))}')
    return {
        row['code']: row
        for row in rows
        if not row['enddate']
        and (feeds.number(row['elevation']) or 0) >= feeds.MIN_ELEVATION
    }


class MeteotrentinoStationsHarvester(Harvester):
    """The list of the stations, weekly (one source).

    Its state is what the harvester of their values works from. A station is
    stored when its values show a snow depth or a wind sensor.
    """

    name = 'weather.meteotrentino.stations'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 1

    def sources(self):
        return [LIST_SOURCE]

    def url(self, source):
        return STATIONS_URL

    def fetch(self, source, state):
        return feeds.get(STATIONS_URL)

    def store(self, session, source, payload):
        found = listed_stations(payload.content)
        before = feeds.source_state(session, self, source).get('stations', {})
        feeds.check_list(len(found), len(before), self.name)
        return Stored(state={'stations': found})


class MeteotrentinoObservationsHarvester(Harvester):
    """The values of a station (source: its code), as one row an hour."""

    name = 'weather.meteotrentino.observations'
    policy = Policy(default_every=60)
    requests_per_minute = 10
    # 150 kB by station and hour
    keep_payloads_days = 0

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        codes = feeds.listed_codes(
            MeteotrentinoStationsHarvester(), LIST_SOURCE, 'stations'
        )
        return config.chosen(self.settings, SUBSET, sorted(codes))

    def url(self, source):
        return DATA_URL.format(code=source)

    def fetch(self, source, state):
        since = state.data.get('nothing')
        if since and feeds.now() - datetime.fromisoformat(since) < RECHECK:
            raise NotModified
        return feeds.get(self.url(source))

    def store(self, session, source, payload):
        readings, sensors = station_readings(payload.content)
        listed = feeds.source_state(
            session, MeteotrentinoStationsHarvester(), LIST_SOURCE
        )['stations']
        station = station_of(listed[source], sensors)
        if not feeds.save_selected(session, self.settings, PROVIDER, [station]):
            return Stored(state={'nothing': feeds.now().isoformat()})
        if not readings:
            return Stored(state={})
        first = min(r.time for r in readings)
        observations = feeds.hourly(station.id, readings, first - STEP, STEP)
        written = feeds.save_observations(session, self.settings, observations)
        return Stored(published=bool(written), state={})


def station_of(row, sensors):
    return Station(
        provider=PROVIDER,
        code=row['code'],
        name=row['name'],
        country='IT',
        lon=float(row['longitude']),
        lat=float(row['latitude']),
        elevation=round(float(row['elevation'])),
        sensors=tuple(sorted(sensors)),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra={name: row[name] for name in ('shortname', 'startdate') if row.get(name)},
    )


def station_readings(content):
    """Return the readings of the file of a station, and its sensors."""
    readings, sensors = [], set()
    for values in _root(content, 'lastData'):
        for element in values:
            name = element.tag.removeprefix(NAMESPACE)
            units = UNITS.get(name)
            if units and dict(element.attrib) != units:
                raise ValueError(f'meteotrentino: {name} in {element.attrib}')
            if name in SENSORS:
                sensors.add(SENSORS[name])
            readings.append(_reading(name, _fields(element)))
    return readings, sensors


def _reading(element, fields):
    moment = datetime.fromisoformat(fields.pop('date'))
    if moment.tzinfo is None:
        raise ValueError(f'meteotrentino: a date without offset, {moment}')
    values, extra = {}, {}
    for child, text in fields.items():
        if not text:
            continue
        column = COLUMNS.get((element, child))
        number = feeds.number(text)
        key = element if child == 'value' else f'{element}.{child}'
        if column and number is not None:
            values[column] = number
            # the column is a whole number of degrees
            if column == 'wind_direction' and not number.is_integer():
                extra[key] = number
        else:
            extra[key] = feeds.value(text)
    return feeds.Reading(moment.astimezone(UTC), values, extra)


class MeteotrentinoSnowPlotsHarvester(Harvester):
    """The snow plots and their readings of the last week (one source)."""

    name = 'weather.meteotrentino.snow_plots'
    # read in the morning, typed in during the day
    policy = Policy(
        tz=TZ,
        windows=(Window(time(7), time(12), 30),),
        default_every=3 * 60,
    )
    keep_payloads_days = 1

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        return [PLOTS_SOURCE]

    def url(self, source):
        return READINGS_URL

    def fetch(self, source, state):
        plots = feeds.get(PLOTS_URL).content
        readings = feeds.get(READINGS_URL).content
        content = {'plots': plots.decode(), 'readings': readings.decode()}
        return Payload(json.dumps(content).encode(), 'application/json')

    def store(self, session, source, payload):
        content = json.loads(payload.content)
        plots = json.loads(content['plots'])['listacampineve']
        before = feeds.source_state(session, self, source).get('stations', 0)
        feeds.check_list(len(plots), before, self.name)
        stations = [plot_of(plot) for plot in plots]
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        latest = feeds.now() + store.FUTURE
        observations = {}
        for element in _root(content['readings'].encode(), 'ArrayOfRilievo_neve'):
            fields = _fields(element)
            code = fields.get('codStaz')
            if code not in selected:
                continue
            found = observation_of(selected[code].id, fields)
            # a time typed wrong may be ahead
            if found is not None and found.time <= latest:
                observations[found.station_id, found.time] = found
        written = feeds.save_observations(
            session, self.settings, list(observations.values())
        )
        return Stored(published=bool(written), state={'stations': len(plots)})


def plot_of(plot):
    elevation = feeds.number(plot.get('quota'))
    return Station(
        provider=PROVIDER,
        code=plot['codice'],
        name=plot['nome'].strip(),
        country='IT',
        lon=float(plot['lon']),
        lat=float(plot['lat']),
        elevation=None if elevation is None else round(elevation),
        kind=MANUAL,
        sensors=('snow_depth', 'temperature'),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra={'nomebreve': plot['nomebreve']} if plot.get('nomebreve') else {},
    )


def reading_time(fields):
    """Return the UTC time of a reading (`dataMis`, `oraDB`: 830), or None."""
    day, clock = fields.get('dataMis'), fields.get('oraDB')
    if not day or not clock or not clock.isdigit():
        return None
    day = datetime.strptime(day.split()[0], '%d/%m/%Y')  # noqa: DTZ007
    hour, minute = divmod(int(clock), 100)
    if hour > 23 or minute > 59:
        return None
    return day.replace(hour=hour, minute=minute, tzinfo=TZ).astimezone(UTC)


def observation_of(station, fields):
    """Return the observation of a reading of a snow plot, None without time."""
    moment = reading_time(fields)
    if moment is None:
        return None
    values, extra = {}, {}
    for name, text in fields.items():
        if name in PLOT_KEYS or EMPTY.fullmatch(text):
            continue
        depth = int(text) if text.isdigit() else None
        if depth is not None and depth >= CODES_FROM:
            depth = None
        number = feeds.number(text)
        if name == 'hs' and depth is not None:
            values['snow_depth'] = depth
        elif name == 'ta' and number is not None:
            values['temperature'] = number
        elif name == 'hn' and (depth is not None or WITH_RAIN.fullmatch(text)):
            values['new_snow'] = depth if depth is not None else int(text[1:])
            values['new_snow_hours'] = 24
            if depth is None:
                extra[name] = feeds.value(text)
        else:
            extra[name] = feeds.value(text)
    return Observation(station, moment, extra=extra or None, **values)
