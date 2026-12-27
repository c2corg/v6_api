"""The harvesters of GeoSphere Austria, on answers cut from the real ones.

data/geosphere_metadata.json: stations 11343 (3109 m), 11266 (931 m) and 11125
(929 m), one below 800 m and one stopped. data/geosphere_data.json: the three
on 26 December 2026 from 17:50 to 20:20 UTC, without values after 20:00 (as the
API pads a window which ends later). 11343 has no rain gauge.
"""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import feeds
from c2corg_api.weather_stations import geosphere as gs

NOW = utc(2026, 12, 26, 20, 20)
SINCE = utc(2026, 12, 26, 18)
HOUR = utc(2026, 12, 26, 19)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def metadata():
    return providers.content('geosphere_metadata.json')


def data():
    return providers.content('geosphere_data.json')


def changed(name, **values):
    """Return the data with a parameter of station 11343 changed."""
    document = json.loads(data())
    for feature in document['features']:
        if feature['properties']['station'] == '11343':
            feature['properties']['parameters'][name] |= values
    return json.dumps(document).encode()


def store_list(session):
    """Store the list, as the runner does with its state."""
    harvester = gs.GeoSphereStationsHarvester()
    stored = harvester.store(session, 'stations', Payload(metadata()))
    session.merge(
        HarvestSource(
            id=harvester.source_id('stations'),
            harvester=harvester.name,
            state=stored.state,
            next_run_at=NOW,
        )
    )
    session.flush()
    return stored


def store_data(session, content=None, since=SINCE, settings=None):
    harvester = gs.GeoSphereObservationsHarvester(settings)
    payload = gs.DataPayload(content or data(), since=since)
    return harvester.store(session, 'data', payload)


def found(session):
    return providers.stations(session, 'geosphere')


def observed(session, code):
    return providers.observations(session, f'geosphere:{code}')


def test_list(db_session):
    stored = store_list(db_session)
    # active and from 800 m up
    assert sorted(stored.state['stations']) == ['11125', '11266', '11343']
    assert found(db_session) == {}


def test_stations_and_hours(db_session):
    store_list(db_session)
    stored = store_data(db_session)
    assert stored.published
    # the last time with a value, not the last of the file
    assert stored.state == {'until': '2026-12-26T20:00:00+00:00'}
    stations = found(db_session)
    assert set(stations) == {'11125', '11266', '11343'}
    station = stations['11343']
    assert (station.country, station.elevation, station.kind) == (
        'AT',
        3109,
        'automatic',
    )
    assert (station.attribution, station.license) == (
        'GeoSphere Austria',
        'CC BY 4.0',
    )
    assert station.sensors == ['humidity', 'snow_depth', 'temperature', 'wind']
    assert 'precipitation' in stations['11266'].sensors
    rows = observed(db_session, '11343')
    assert list(rows) == [HOUR, HOUR + timedelta(hours=1)]
    row = rows[HOUR]
    assert (row.snow_depth, row.temperature, row.humidity) == (98, -2.6, 30)
    assert (row.temperature_min, row.temperature_max) == (-3.2, -2.5)
    assert (row.wind_speed, row.wind_direction) == (7.8, 5)
    assert (row.wind_gust, row.wind_gust_direction) == (10.6, 2)
    # no rain gauge: unknown, not dry
    assert row.precipitation_1h is None
    assert observed(db_session, '11125')[HOUR].precipitation_1h == 0
    assert row.extra == {'TP': -17.9, 'P': 702.3, 'SO': 0, 'GLOW': 0}
    assert not row.suspect


def test_hour_not_ended(db_session):
    """Nulls after the last value do not end an hour."""
    store_list(db_session)
    document = json.loads(data())
    after = document['timestamps'].index('2026-12-26T19:50+00:00')
    for feature in document['features']:
        for parameter in feature['properties']['parameters'].values():
            count = len(parameter['data']) - after
            parameter['data'][after:] = [None] * count
    store_data(db_session, json.dumps(document).encode())
    assert list(observed(db_session, '11343')) == [HOUR]


def test_fraction_of_direction(db_session):
    store_list(db_session)
    document = json.loads(data())
    at = document['timestamps'].index('2026-12-26T19:00+00:00')
    values = document['features'][0]['properties']['parameters']['DD']['data']
    code = document['features'][0]['properties']['station']
    values[at] = 90.4
    store_data(db_session, json.dumps(document).encode())
    row = observed(db_session, code)[HOUR]
    assert (row.wind_direction, row.extra['DD']) == (90, 90.4)


@pytest.mark.parametrize(
    'content',
    [
        b'<html>maintenance</html>',
        b'{"message": "rate limit exceeded"}',
        b'{"timestamps": [], "features": []}',
        changed('TL', unit='K'),
        changed('TL', data=[1.0]),
    ],
)
def test_broken_data(db_session, content):
    store_list(db_session)
    store_data(db_session)
    with pytest.raises(ValueError):
        store_data(db_session, content)


def test_broken_list(db_session):
    store_list(db_session)
    harvester = gs.GeoSphereStationsHarvester()
    for content in (b'{"stations": []}', metadata().replace(b'altitude', b'alt')):
        with pytest.raises(ValueError, match='geosphere'):
            harvester.store(db_session, 'stations', Payload(content))
    one = json.dumps({'stations': json.loads(metadata())['stations'][:1]})
    with pytest.raises(ValueError, match='1 stations, 3 before'):
        harvester.store(db_session, 'stations', Payload(one.encode()))


def test_fetch(harvest_session, clock):  # noqa: F811
    listing = gs.GeoSphereStationsHarvester()
    settings = {'weather_stations.geosphere.stations': '11343,11266'}
    harvester = gs.GeoSphereObservationsHarvester(settings)
    runner.sync_sources(harvest_session, [listing, harvester])
    assert harvester.sources() == []
    with patch.object(feeds.requests, 'get') as get:
        get.return_value = providers.response(metadata())
        runner.run_source(listing, listing.source_id('stations'), State())
        assert harvester.sources() == ['data']
        get.return_value = providers.response(data())
        harvester.fetch('data', State())
        url = get.call_args.args[0]
        query = parse_qs(urlsplit(url).query)
        assert urlsplit(url).path.endswith('/historical/tawes-v1-10min')
        # 3 days at first
        assert query['start'] == ['2026-12-23T20:00']
        assert query['end'] == ['2026-12-26T20:20']
        assert query['station_ids'] == ['11266,11343']
        assert query['parameters'][0].split(',')[0] == 'SCHNEE'
        harvester.fetch('data', State(data={'until': '2026-12-26T20:00:00+00:00'}))
        query = parse_qs(urlsplit(get.call_args.args[0]).query)
        assert query['start'] == ['2026-12-26T14:00']


def test_subset(db_session):
    store_list(db_session)
    store_data(db_session, settings={'weather_stations.geosphere.stations': '11266'})
    assert set(found(db_session)) == {'11266'}


def test_switched_off():
    providers.check_switched_off(
        'geosphere', ['weather.geosphere.stations', 'weather.geosphere.observations']
    )
