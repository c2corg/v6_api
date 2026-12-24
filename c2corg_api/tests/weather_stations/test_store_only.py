"""The observations which only speak of some variables (`only`)."""

from datetime import UTC, datetime

import pytest

from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.weather_stations import store
from c2corg_api.weather_stations.model import Observation, Station

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
STATION = Station(
    provider='arpa_piemonte',
    code='PIE_001',
    name='Colle Lombarda',
    country='IT',
    lon=7.14778,
    lat=44.20778,
    elevation=2305,
    attribution='Arpa Piemonte',
    license='CC BY 4.0',
)
ONLY = ('snow_depth_checked',)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(store, '_now', lambda: NOW)


def observation(**values):
    return Observation(STATION.id, NOW, **values)


def row(session):
    session.expire_all()
    return session.get(WeatherObservation, (STATION.id, NOW))


def test_the_rest_of_the_row_stays(session):
    store.save_stations(session, [STATION])
    full = observation(
        snow_depth=5000, temperature=-3, extra={'P_3H': 0.0}, suspect=frozenset()
    )
    store.save_observations(session, [full])
    checked = observation(snow_depth_checked=45)
    assert store.save_observations(session, [checked], only=ONLY) == 1
    assert store.save_observations(session, [checked], only=ONLY) == 0
    saved = row(session)
    assert (saved.snow_depth_checked, saved.snow_depth, saved.temperature) == (
        45,
        5000,
        -3,
    )
    assert saved.extra == {'P_3H': 0.0}
    assert saved.suspect == ['snow_depth']
    latest = session.get(WeatherStation, STATION.id).latest
    assert latest['snow_depth_checked']['value'] == 45


def test_the_doubts_about_its_variables_follow(session):
    store.save_stations(session, [STATION])
    store.save_observations(session, [observation(snow_depth=50)])
    store.save_observations(session, [observation(snow_depth_checked=-1)], only=ONLY)
    assert row(session).suspect == ['snow_depth_checked']
    store.save_observations(session, [observation(snow_depth_checked=40)], only=ONLY)
    assert row(session).suspect is None


def test_a_new_row(session):
    store.save_stations(session, [STATION])
    store.save_observations(session, [observation(snow_depth_checked=45)], only=ONLY)
    assert (row(session).snow_depth_checked, row(session).snow_depth) == (45, None)


def test_nothing_is_lost_without_a_word(session):
    store.save_stations(session, [STATION])
    for values in ({'temperature': 1.0}, {'extra': {'a': 1}}):
        with pytest.raises(ValueError, match='not in'):
            store.save_observations(
                session, [observation(snow_depth_checked=1, **values)], only=ONLY
            )
    with pytest.raises(ValueError, match='not variables'):
        store.save_observations(session, [], only=('extra',))
