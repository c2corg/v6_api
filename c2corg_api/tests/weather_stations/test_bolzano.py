"""The harvester of South Tyrol, on answers cut from the real ones.

data/bolzano_1.json (valley stations): Sterzing (943 m), Pfelders (1640 m),
Karerpass (1715 m, with a snow depth) and Naturns (541 m).
data/bolzano_3.json (mountain stations): Gsies Pfinnalm, Rittner Horn, Schnals
Finail (stopped since 11:10) and Ulten Weißbrunnspitz (no date). Times of
26 December 2026, the newest 20:40 (UTC+1).
"""

import json
from unittest.mock import patch

import pytest

from c2corg_api.harvest.harvester import Payload, State
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import bolzano, feeds

NOW = utc(2026, 12, 26, 19, 54)
NEWEST = utc(2026, 12, 26, 19, 40)
SELECTED = {
    '37100MS',
    '20500MS',
    '78110MS',
    '45200SF',
    '82500WS',
    '15590SF',
}


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def rows(category):
    return providers.document(f'bolzano_{category}.json')['rows']


def all_rows():
    return {row['code']: row for category in (1, 3) for row in rows(category)}


def payload(valley=None, mountain=None):
    document = {
        'valley': {'rows': rows(1) if valley is None else valley},
        'mountain': {'rows': rows(3) if mountain is None else mountain},
    }
    return Payload(json.dumps(document).encode())


def store(session, content=None, settings=None):
    harvester = bolzano.BolzanoHarvester(settings)
    return harvester.store(session, 'stations', content or payload())


def found(session):
    return providers.stations(session, 'bolzano')


def observed(session, code):
    return providers.observations(session, f'bolzano:{code}')


def changed(code, **values):
    return [{**all_rows()[code], **values}]


def test_stations(db_session):
    stored = store(db_session)
    assert stored.published
    assert stored.state == {'stations': 8}
    stations = found(db_session)
    # not Naturns (541 m), nor the station which gives no date
    assert set(stations) == SELECTED
    station = stations['45200SF']
    assert (station.name, station.country, station.elevation, station.kind) == (
        'Gsies Pfinnalm',
        'IT',
        2152,
        'automatic',
    )
    assert (station.attribution, station.license) == (
        'Provincia autonoma di Bolzano - Alto Adige',
        'CC0 1.0',
    )
    assert station.sensors == ['humidity', 'snow_depth', 'temperature', 'wind']
    assert station.extra['measurements'] == ['LT', 'WR', 'WG', 'LF', 'HS']
    assert station.extra['categoryId'] == 3


def test_observations_and_nothing_lost(db_session):
    store(db_session)
    for code in SELECTED:
        row = all_rows()[code]
        observation = next(iter(observed(db_session, code).values()))
        extra = observation.extra or {}
        for name, raw in row.items():
            if name in bolzano.STATION_FIELDS or name == 'lastUpdated':
                continue
            if raw in (None, '', '--'):
                assert name not in extra
            elif name == 'dd':
                assert observation.wind_direction == bolzano.SECTORS[raw]
            elif name in ('ff', 'wMax'):
                column = getattr(observation, bolzano.COLUMNS[name])
                assert column * 3.6 == pytest.approx(float(raw), abs=0.02)
            elif name in bolzano.COLUMNS:
                assert getattr(observation, bolzano.COLUMNS[name]) == float(raw)
            else:
                # numbers as numbers, the rest as written (`sd`: 'hh:mm')
                assert extra[name] == feeds.value(str(raw))
    (time, observation), *others = observed(db_session, '45200SF').items()
    assert not others
    assert time == NEWEST
    assert observation.snow_depth == 96
    assert observation.wind_speed == 2.5
    assert observation.wind_direction == 270
    assert not observation.suspect
    # the precipitation since midnight is not that of one hour
    valley = observed(db_session, '37100MS')[NEWEST]
    assert valley.precipitation_1h is None
    assert valley.extra['n'] == 0


@pytest.mark.parametrize(
    ('label', 'now', 'expected'),
    [
        ('2026-12-26T20:40:00', NOW, NEWEST),
        ('2026-07-14T14:00:00', utc(2026, 7, 14, 12, 5), utc(2026, 7, 14, 12)),
        # the hour of the autumn change, once then twice
        ('2026-10-25T02:30:00', utc(2026, 10, 25, 0, 35), utc(2026, 10, 25, 0, 30)),
        ('2026-10-25T02:30:00', utc(2026, 10, 25, 1, 35), utc(2026, 10, 25, 1, 30)),
        ('2026-03-29T02:30:00', utc(2026, 3, 29, 2), None),
        (None, NOW, None),
    ],
)
def test_times(label, now, expected):
    assert bolzano._time(label, now) == expected


def test_latest_values_only(db_session):
    """One row by harvest; an older time than the stored one changes nothing."""
    code = '45200SF'
    store(db_session)
    older = changed(code, lastUpdated='2026-12-26T19:40:00', hs='10')
    assert not store(db_session, payload(mountain=older, valley=rows(1))).published
    assert list(observed(db_session, code)) == [NEWEST]
    later = changed(code, lastUpdated='2026-12-26T20:50:00', hs='97')
    store(db_session, payload(mountain=later))
    depths = {t: o.snow_depth for t, o in observed(db_session, code).items()}
    assert depths == {NEWEST: 96, utc(2026, 12, 26, 19, 50): 97}


def test_missing_and_odd_values(db_session):
    store(db_session, payload(mountain=changed('45200SF', hs='--', dd='x', t='?')))
    observation = observed(db_session, '45200SF')[NEWEST]
    assert observation.snow_depth is None
    assert observation.temperature is None
    assert observation.wind_direction is None
    assert observation.extra['dd'] == 'x'
    assert observation.extra['t'] == '?'


def test_times_off_the_clock(monkeypatch, db_session):
    """In summer, a feed on UTC+1 would look an hour old."""
    providers.freeze(monkeypatch, utc(2026, 7, 14, 12, 5))
    ahead = changed('45200SF', lastUpdated='2026-07-14T13:00:00')
    with pytest.raises(ValueError, match='not on Europe/Rome'):
        store(db_session, payload(valley=ahead, mountain=ahead))


@pytest.mark.parametrize(
    'content',
    [
        Payload(b'<html>maintenance</html>'),
        payload(valley=[]),
        payload(mountain=[{'code': 'x', 'name': 'x'}]),
    ],
)
def test_broken_feed(db_session, content):
    store(db_session)
    with pytest.raises(ValueError):
        store(db_session, content)
    assert set(found(db_session)) == SELECTED


def test_half_the_stations(db_session):
    harvester = bolzano.BolzanoHarvester()
    with (
        patch.object(feeds, 'source_state', return_value={'stations': 98}),
        pytest.raises(ValueError, match='8 stations, 98 before'),
    ):
        harvester.store(db_session, 'stations', payload())


def test_subset(db_session):
    store(db_session, settings={'weather_stations.bolzano.stations': '45200SF'})
    assert set(found(db_session)) == {'45200SF'}


def test_fetch():
    files = {
        bolzano.STATIONS_URL.format(category=c): providers.content(f'bolzano_{c}.json')
        for c in (1, 3)
    }
    with patch.object(feeds.requests, 'get', side_effect=providers.answers(files)):
        content = bolzano.BolzanoHarvester().fetch('stations', State())
    document = json.loads(content.content)
    assert len(document['valley']['rows']) == 4
    assert len(document['mountain']['rows']) == 4


def test_policy():
    harvester = bolzano.BolzanoHarvester()
    assert harvester.sources() == ['stations']
    assert harvester.policy.default_every == 60


def test_switched_off():
    providers.check_switched_off('bolzano', ['weather.bolzano'])
