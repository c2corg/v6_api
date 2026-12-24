from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.weather_stations import store
from c2corg_api.weather_stations.model import Observation, Station

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
ISOLA = Station(
    provider='meteofrance',
    code='06073005',
    name='ISOLA 2000',
    country='FR',
    lon=7.15,
    lat=44.18,
    elevation=1912,
    attribution='Météo-France',
    license='Licence Ouverte 2.0',
    sensors=('temperature', 'snow_depth'),
)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(store, '_now', lambda: NOW)


def observation(hours_ago=0, **values):
    return Observation(ISOLA.id, NOW - timedelta(hours=hours_ago), **values)


def station(session):
    session.expire_all()
    return session.get(WeatherStation, ISOLA.id)


def test_station_upsert(db_session):
    store.save_stations(db_session, [ISOLA])
    store.save_observations(db_session, [observation(snow_depth=54)])
    store.save_stations(db_session, [replace(ISOLA, name='Isola')])
    saved = station(db_session)
    assert saved.name == 'Isola'
    # what was measured is not lost by an update of the list
    assert saved.latest['snow_depth']['value'] == 54
    lon = db_session.scalar(
        select(func.ST_X(func.ST_Transform(WeatherStation.geom, 4326)))
    )
    assert lon == pytest.approx(7.15)


def test_observations_replaced_when_changed(db_session):
    store.save_stations(db_session, [ISOLA])
    first = [observation(1, temperature=-3), observation(0, temperature=-2)]
    assert store.save_observations(db_session, iter(first)) == 2
    assert store.save_observations(db_session, first) == 0
    assert store.save_observations(db_session, [observation(1, temperature=-4)]) == 1
    query = select(WeatherObservation.temperature).order_by(WeatherObservation.time)
    assert db_session.scalars(query).all() == [-4, -2]


def test_latest_has_the_time_of_each_variable(db_session):
    store.save_stations(db_session, [ISOLA])
    store.save_observations(
        db_session,
        [observation(2, snow_depth=54, temperature=-3), observation(0, temperature=1)],
    )
    # older ones do not replace it
    store.save_observations(db_session, [observation(5, snow_depth=20)])
    saved = station(db_session)
    assert saved.latest['snow_depth'] == {
        'value': 54,
        'time': '2026-12-24T10:00:00+00:00',
    }
    assert saved.latest['temperature']['value'] == 1
    assert saved.last_observation == NOW


def test_suspect_kept_but_not_latest(db_session):
    store.save_stations(db_session, [ISOLA])
    store.save_observations(
        db_session,
        [
            observation(1, snow_depth=50, temperature=-3),
            observation(
                0, snow_depth=4000, temperature=2, suspect=frozenset({'temperature'})
            ),
        ],
    )
    row = db_session.get(WeatherObservation, (ISOLA.id, NOW))
    assert row.snow_depth == 4000
    assert row.suspect == ['snow_depth', 'temperature']
    assert station(db_session).latest['snow_depth']['value'] == 50
    assert station(db_session).latest['temperature']['value'] == -3


def test_empty_skipped_extra_kept(db_session):
    store.save_stations(db_session, [ISOLA])
    rows = [observation(1), observation(0, extra={'TSNEIGE': -4.5})]
    assert store.save_observations(db_session, rows) == 1
    assert db_session.scalar(select(WeatherObservation.extra)) == {'TSNEIGE': -4.5}


def test_wrong_time_zone_refused(db_session):
    store.save_stations(db_session, [ISOLA])
    with pytest.raises(ValueError, match='in the future'):
        store.save_observations(db_session, [observation(-1, temperature=1)])
    with pytest.raises(ValueError, match='no time zone'):
        Observation(ISOLA.id, datetime(2026, 12, 24))
