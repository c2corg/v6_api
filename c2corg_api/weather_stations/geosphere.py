"""The mountain stations of GeoSphere Austria (TAWES, CC BY 4.0).

The dataset API of GeoSphere Austria, no key, 240 requests an hour: the values
every 10 minutes of many stations in one request. Mapping, units and times:
docs/weather-stations.md, "GeoSphere Austria".

- `weather.geosphere.stations`: the list of the stations, weekly;
- `weather.geosphere.observations`: one source, the last hours of the stations
  of the list in one request, as one row an hour.
"""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models import DBSession
from c2corg_api.weather_stations import config, feeds
from c2corg_api.weather_stations.model import Station, station_id

PROVIDER = 'geosphere'
ATTRIBUTION = 'GeoSphere Austria'
LICENSE = 'CC BY 4.0'
# `historical`: a time window; `current` gives the last step only
BASE_URL = 'https://dataset.api.hub.geosphere.at/v1/station/historical/tawes-v1-10min'
METADATA_URL = BASE_URL + '/metadata'
LIST_SOURCE = 'stations'
DATA_SOURCE = 'data'
SUBSET = f'weather_stations.{PROVIDER}.stations'
STATION_FIELDS = ('id', 'name', 'lat', 'lon', 'altitude', 'is_active')
STEP = timedelta(minutes=10)

# parameter: (unit, column or None for `extra`, sensor)
PARAMETERS = {
    'SCHNEE': ('cm', 'snow_depth', 'snow_depth'),
    'TL': ('°C', 'temperature', 'temperature'),
    'TLMIN': ('°C', 'temperature_min', None),
    'TLMAX': ('°C', 'temperature_max', None),
    'RF': ('%', 'humidity', 'humidity'),
    'FF': ('m/s', 'wind_speed', 'wind'),
    'DD': ('°', 'wind_direction', 'wind'),
    'FFX': ('m/s', 'wind_gust', 'wind'),
    'DDX': ('°', 'wind_gust_direction', None),
    'RR': ('mm', 'precipitation', 'precipitation'),
    'TP': ('°C', None, None),
    'TS': ('°C', None, None),
    'P': ('hPa', None, None),
    'SO': ('sec', None, None),
    'GLOW': ('W/m²', None, None),
}


@dataclass(frozen=True)
class DataPayload(Payload):
    """The values from `since` on."""

    since: datetime | None = None


class GeoSphereStationsHarvester(Harvester):
    """The list of the stations, weekly (one source).

    Its state is what the harvester of their values works from. A station is
    stored when its values show a snow depth or a wind sensor.
    """

    name = 'weather.geosphere.stations'
    policy = Policy(default_every=7 * 24 * 60, backoff_max=12 * 60)
    keep_payloads_days = 1

    def sources(self):
        return [LIST_SOURCE]

    def url(self, source):
        return METADATA_URL

    def fetch(self, source, state):
        return feeds.get(METADATA_URL)

    def store(self, session, source, payload):
        found = listed_stations(payload.content)
        before = feeds.source_state(session, self, source).get('stations', {})
        feeds.check_list(len(found), len(before), self.name)
        return Stored(state={'stations': found})


def listed_stations(content):
    """Return the stations measuring, high enough: {id: its fields}."""
    document = json.loads(content)
    rows = document.get('stations') if isinstance(document, dict) else None
    if not rows:
        raise ValueError('geosphere: no stations')
    missing = set(STATION_FIELDS) - {name for row in rows for name in row}
    if missing:
        raise ValueError(f'geosphere: no {", ".join(sorted(missing))}')
    return {
        str(row['id']): row
        for row in rows
        if row['is_active']
        and (feeds.number(row['altitude']) or 0) >= feeds.MIN_ELEVATION
    }


class GeoSphereObservationsHarvester(Harvester):
    """The last hours of all the stations (one source), every 30 minutes."""

    name = 'weather.geosphere.observations'
    policy = Policy(default_every=30, after_publication_every=None)
    keep_payloads_days = 0

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        # none before the first list
        listed = feeds.listed_codes(
            GeoSphereStationsHarvester(), LIST_SOURCE, 'stations'
        )
        return [DATA_SOURCE] if listed else []

    def url(self, source):
        return BASE_URL

    def fetch(self, source, state):
        with Session(DBSession.get_bind()) as session:
            listed = self._listed(session)
        now = feeds.now()
        since = feeds.window_start(now, state.data.get('until'))
        query = {
            'parameters': ','.join(PARAMETERS),
            'station_ids': ','.join(
                config.chosen(self.settings, SUBSET, sorted(listed))
            ),
            'start': since.strftime('%Y-%m-%dT%H:%M'),
            'end': now.strftime('%Y-%m-%dT%H:%M'),
            'output_format': 'geojson',
        }
        payload = feeds.get(f'{BASE_URL}?{urlencode(query, safe=",:")}')
        return DataPayload(payload.content, payload.content_type, since=since)

    def _listed(self, session):
        return feeds.source_state(session, GeoSphereStationsHarvester(), LIST_SOURCE)[
            'stations'
        ]

    def store(self, session, source, payload):
        found, last = readings(payload.content)
        if last is None:
            raise ValueError(f'{self.name}: no data since {payload.since}')
        listed = self._listed(session)
        stations = [
            station_of(listed[code], sensors)
            for code, (_, sensors) in sorted(found.items())
            if code in listed
        ]
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        observations = (
            observation
            for code in sorted(selected)
            for observation in feeds.hourly(
                station_id(PROVIDER, code),
                found[code][0],
                payload.since - STEP,
                STEP,
            )
        )
        written = feeds.save_observations(session, self.settings, observations)
        return Stored(published=bool(written), state={'until': last.isoformat()})


def station_of(row, sensors):
    code = str(row['id'])
    altitude = feeds.number(row['altitude'])
    return Station(
        provider=PROVIDER,
        code=code,
        name=row['name'].strip() or code,
        country='AT',
        lon=float(row['lon']),
        lat=float(row['lat']),
        elevation=None if altitude is None else round(altitude),
        sensors=tuple(sorted(sensors)),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra={name: row[name] for name in ('state', 'valid_from') if row.get(name)},
    )


def readings(content):
    """Return the readings of a file, by station, and its last time.

    As {station: (readings, sensors)}. The file has every time asked for, with
    nulls where nothing is measured (yet): a time without any value is no
    reading.
    """
    document = json.loads(content)
    features = document.get('features') if isinstance(document, dict) else None
    if not features or 'timestamps' not in document:
        raise ValueError('geosphere: no timestamps or features')
    moments = [datetime.fromisoformat(t) for t in document['timestamps']]
    found, last = {}, None
    for feature in features:
        properties = feature['properties']
        series = _series(properties['parameters'], len(moments))
        sensors, list_ = set(), []
        for i, moment in enumerate(moments):
            values, extra = {}, {}
            for name, (column, data) in series.items():
                value = feeds.number(data[i])
                if value is None:
                    continue
                if column is None:
                    extra[name] = value
                    continue
                values[column] = value
                # the column is a whole number of degrees
                if column.endswith('_direction') and not value.is_integer():
                    extra[name] = value
                if sensor := PARAMETERS[name][2]:
                    sensors.add(sensor)
            if values or extra:
                list_.append(feeds.Reading(moment, values, extra))
                last = moment if last is None else max(last, moment)
        if list_:
            found[str(properties['station'])] = (list_, sensors)
    return found, last


def _series(parameters, count):
    """Return {parameter: (column, its values)}, the units checked."""
    series = {}
    for name, content in parameters.items():
        unit, column, _ = PARAMETERS.get(name, (content['unit'], None, None))
        if content['unit'] != unit:
            raise ValueError(f'geosphere: {name} in {content["unit"]}')
        if len(content['data']) != count:
            raise ValueError(f'geosphere: {name} has not one value by time')
        series[name] = (column, content['data'])
    return series
