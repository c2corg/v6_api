"""The harvester of Tirol, on a file cut from the real one.

data/tirol.geojson, 26 December 2026 (newest 20:50, UTC+1): Lämmerbichlalm
(snow, 2020 m), Rastkogel Windstation and Schaufeljoch (wind), See im Paznaun
(snow and precipitation, 1027 m), Kirchberg in Tirol (799 m), Prägraten (rain
gauge only) and Villfurtalm (no date).
"""

import json
from unittest.mock import patch

import pytest

from c2corg_api.harvest.harvester import NotModified, Payload, State
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import feeds, tirol

NOW = utc(2026, 12, 26, 19, 58)
NEWEST = utc(2026, 12, 26, 19, 50)
LAMMERBICHL = '02cc5845-5c98-46fb-04e2-d9b2a7678a53'
RASTKOGEL = '92aec241-eab0-9402-7dfc-c9a1972ed6d6'
SCHAUFELJOCH = '028f3167-5aa0-3ca4-b63b-52e0621f3a32'
PAZNAUN = '03c7082d-58b8-235e-8824-771427b02cc5'
PRAEGRATEN = '034270c2-12eb-4d7c-6a54-510d9cd97a1c'
SELECTED = {LAMMERBICHL, RASTKOGEL, SCHAUFELJOCH, PAZNAUN, PRAEGRATEN}


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def features():
    return {f['id']: f for f in providers.document('tirol.geojson')['features']}


def payload(*features_):
    content = list(features_ or features().values())
    return Payload(json.dumps({'features': content}).encode())


def changed(code, **properties):
    feature = features()[code]
    feature['properties'] |= properties
    return payload(*(features() | {code: feature}).values())


def store(session, content=None, settings=None):
    harvester = tirol.TirolHarvester(settings)
    return harvester.store(session, 'stations', content or payload())


def found(session):
    return providers.stations(session, 'tirol')


def observed(session, code):
    return providers.observations(session, f'tirol:{code}')


def test_stations(db_session):
    stored = store(db_session)
    assert stored.published
    assert stored.state == {'stations': 7}
    stations = found(db_session)
    assert set(stations) == SELECTED
    station = stations[LAMMERBICHL]
    assert (station.name, station.country, station.elevation, station.kind) == (
        'Lämmerbichlalm',
        'AT',
        2020,
        'automatic',
    )
    assert (station.attribution, station.license) == (
        'Datenquelle: Land Tirol - data.tirol.gv.at',
        'CC BY 4.0',
    )
    assert station.sensors == ['humidity', 'snow_depth', 'temperature']
    assert station.extra['LWD-Nummer'] == 'TLAE2'
    assert station.extra['operator'] == 'LWD Tirol'


def test_observations_and_nothing_lost(db_session):
    store(db_session)
    for code in SELECTED:
        properties = features()[code]['properties']
        observation = next(iter(observed(db_session, code).values()))
        extra = observation.extra or {}
        for name, raw in properties.items():
            if name in tirol.STATION_FIELDS or name == 'date':
                continue
            if name in ('WG', 'WG_BOE'):
                column = getattr(observation, tirol.COLUMNS[name])
                assert column * 3.6 == pytest.approx(raw, abs=0.02)
            elif name in tirol.COLUMNS:
                column = getattr(observation, tirol.COLUMNS[name])
                # a direction is stored whole, the fraction in `extra`
                if name == 'WR':
                    assert (column, extra[name]) == (round(raw), raw)
                else:
                    assert column == pytest.approx(raw)
            else:
                assert extra[name] == raw
    (time, observation), *others = observed(db_session, RASTKOGEL).items()
    assert not others
    assert time == NEWEST
    # 8.788 km/h and 17.028 km/h
    assert (observation.wind_speed, observation.wind_gust) == (2.44, 4.73)
    # the extremes of 24 hours are not those of an hour
    assert observation.temperature_min is None
    assert observation.extra['LT_MIN'] == -2.4
    assert observed(db_session, LAMMERBICHL)[NEWEST].new_snow is None


def test_latest_values_only(db_session):
    """An older time than the stored one changes nothing."""
    store(db_session)
    older = changed(LAMMERBICHL, date='2026-12-26T19:50:00+01:00', HS=10)
    store(db_session, older)
    assert list(observed(db_session, LAMMERBICHL)) == [NEWEST]
    assert observed(db_session, LAMMERBICHL)[NEWEST].snow_depth == 110


def test_summer_offset(db_session, monkeypatch):
    providers.freeze(monkeypatch, utc(2026, 7, 14, 13))
    summer = features()
    for feature in summer.values():
        feature['properties']['date'] = '2026-07-14T14:00:00+02:00'
    store(db_session, payload(*summer.values()))
    assert utc(2026, 7, 14, 12) in observed(db_session, LAMMERBICHL)


def test_implausible_value_is_suspect(db_session):
    store(db_session, changed(LAMMERBICHL, RH=100.6, HS=None))
    observation = observed(db_session, LAMMERBICHL)[NEWEST]
    assert observation.suspect == ['humidity']
    assert observation.snow_depth is None


@pytest.mark.parametrize(
    'content',
    [
        Payload(b'<html>maintenance</html>'),
        Payload(b'{"features": []}'),
        Payload(b'[]'),
        payload({'id': 'x', 'properties': {'name': 'x'}}),
    ],
)
def test_broken_file(db_session, content):
    store(db_session)
    with pytest.raises(ValueError):
        store(db_session, content)
    assert set(found(db_session)) == SELECTED


def test_half_the_stations(db_session):
    with (
        patch.object(feeds, 'source_state', return_value={'stations': 223}),
        pytest.raises(ValueError, match='7 stations, 223 before'),
    ):
        store(db_session)


def test_subset(db_session):
    store(db_session, settings={'weather_stations.tirol.stations': PAZNAUN})
    assert set(found(db_session)) == {PAZNAUN}


def test_conditional_fetch():
    harvester = tirol.TirolHarvester()
    with patch.object(feeds.requests, 'get') as get:
        get.return_value = providers.response(status=304)
        with pytest.raises(NotModified):
            harvester.fetch('stations', State(etag='"1"'))
        assert get.call_args.kwargs['headers']['If-None-Match'] == '"1"'


def test_switched_off():
    providers.check_switched_off('tirol', ['weather.tirol'])
