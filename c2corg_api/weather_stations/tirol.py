"""The stations of Land Tirol (LWD Tirol and HD Tirol), CC BY 4.0.

One GeoJSON file of the open data of Tirol with the latest values of all the
stations, no key. Mapping, units and times: docs/weather-stations.md, "Tirol".

`weather.tirol` (one source): every hour, one row by station at the time the
file gives. No history.
"""

import json
from datetime import UTC, datetime

from c2corg_api.harvest.harvester import Harvester, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.weather_stations import feeds
from c2corg_api.weather_stations.model import Observation, Station

PROVIDER = 'tirol'
ATTRIBUTION = 'Datenquelle: Land Tirol - data.tirol.gv.at'
LICENSE = 'CC BY 4.0'
# the address of the catalogue (data.gv.at); it redirects to the file
URL = 'https://lawine.tirol.gv.at/data/produkte/ogd.geojson'

# property to column; the speeds in km/h
COLUMNS = {
    'HS': 'snow_depth',
    'LT': 'temperature',
    'RH': 'humidity',
    'WG': 'wind_speed',
    'WG_BOE': 'wind_gust',
    'WR': 'wind_direction',
}
SPEEDS = ('wind_speed', 'wind_gust')
# property: sensor
SENSORS = {
    'HS': 'snow_depth',
    'LT': 'temperature',
    'RH': 'humidity',
    'WG': 'wind',
    'WG_BOE': 'wind',
    'WR': 'wind',
    'N6': 'precipitation',
    'N24': 'precipitation',
}
TIME_FIELD = 'date'
# the properties which describe the station
STATION_FIELDS = (
    'name',
    'operator',
    'operatorLink',
    'plot',
    'LWD-Nummer',
    'LWD-Region',
    'Beobachtungsbeginn',
)
EXPECTED = {'name', TIME_FIELD, 'LT', 'HS', 'WG', 'WR'}


class TirolHarvester(Harvester):
    """The latest values of all the stations (one source), every hour."""

    name = 'weather.tirol'
    policy = Policy(default_every=60)
    keep_payloads_days = 1

    def __init__(self, settings=None):
        self.settings = settings

    def sources(self):
        return ['stations']

    def url(self, source):
        return URL

    def fetch(self, source, state):
        return feeds.get(URL, state)

    def store(self, session, source, payload):
        features = read_features(payload.content)
        before = feeds.source_state(session, self, source).get('stations', 0)
        feeds.check_list(len(features), before, self.name)
        stations, observations = [], {}
        for feature in features:
            properties = feature['properties']
            # a station without a date has nothing yet
            if not properties.get(TIME_FIELD):
                continue
            station = station_of(feature)
            stations.append(station)
            observations[station.code] = observation_of(station, properties)
        selected = feeds.save_selected(session, self.settings, PROVIDER, stations)
        written = feeds.save_latest_values(
            session,
            self.settings,
            [observations[code] for code in selected],
            self.name,
        )
        return Stored(published=bool(written), state={'stations': len(features)})


def read_features(content):
    document = json.loads(content)
    features = document.get('features') if isinstance(document, dict) else None
    if not features:
        raise ValueError('tirol: no features')
    missing = EXPECTED - {name for f in features for name in f['properties']}
    if missing:
        raise ValueError(f'tirol: no {", ".join(sorted(missing))}')
    return features


def station_of(feature):
    properties = feature['properties']
    lon, lat, altitude = feature['geometry']['coordinates']
    altitude = feeds.number(altitude)
    return Station(
        provider=PROVIDER,
        # a UUID made from the station, the only key every station has
        code=feature['id'],
        name=properties['name'].strip(),
        country='AT',
        lon=float(lon),
        lat=float(lat),
        elevation=None if altitude is None else round(altitude),
        sensors=tuple(
            sorted({sensor for n, sensor in SENSORS.items() if n in properties})
        ),
        attribution=ATTRIBUTION,
        license=LICENSE,
        extra={
            name: properties[name]
            for name in STATION_FIELDS
            if name != 'name' and properties.get(name) not in (None, '')
        },
    )


def observation_of(station, properties):
    """Return the observation of the latest values of a station."""
    moment = datetime.fromisoformat(properties[TIME_FIELD])
    if moment.tzinfo is None:
        raise ValueError(f'tirol: a date without offset, {moment}')
    values, extra = {}, {}
    for name, raw in properties.items():
        if name in STATION_FIELDS or name == TIME_FIELD or raw in (None, ''):
            continue
        column = COLUMNS.get(name)
        number = feeds.number(raw)
        if column is None or number is None:
            extra[name] = raw
        elif column in SPEEDS:
            values[column] = round(number / 3.6, 2)
        else:
            values[column] = number
            # the column is a whole number of degrees
            if column == 'wind_direction' and not number.is_integer():
                extra[name] = number
    return Observation(
        station.id, moment.astimezone(UTC), extra=extra or None, **values
    )
