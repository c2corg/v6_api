from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, insert, select, text

from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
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


def test_latest_withdrawn_by_a_correction(db_session):
    store.save_stations(db_session, [ISOLA])
    store.save_observations(
        db_session,
        [
            observation(2, snow_depth=40, new_snow=5, new_snow_hours=6),
            observation(1, snow_depth=50, temperature=-3),
            observation(0, new_snow=9, new_snow_hours=3),
        ],
    )
    # doubtful: the one before is the latest again; none left: no latest
    store.save_observations(db_session, [observation(1, snow_depth=4000)])
    store.save_observations(db_session, [observation(0, humidity=80)])
    saved = station(db_session)
    before = '2026-12-24T10:00:00+00:00'
    assert saved.latest == {
        'snow_depth': {'value': 40, 'time': before},
        'new_snow': {'value': 5, 'time': before},
        'new_snow_hours': {'value': 6, 'time': before},
        'humidity': {'value': 80, 'time': '2026-12-24T12:00:00+00:00'},
    }
    store.save_observations(db_session, [observation(0, extra={'a': 1})])
    assert station(db_session).last_observation == NOW - timedelta(hours=2)


def test_the_hour_given_twice_in_october(db_session):
    store.save_stations(db_session, [ISOLA])
    local = datetime(2026, 10, 25, 2, 30, tzinfo=ZoneInfo('Europe/Rome'))
    rows = [
        Observation(ISOLA.id, local.replace(fold=fold), temperature=fold)
        for fold in (1, 0)
    ]
    assert store.save_observations(db_session, rows) == 2
    # the second one is the latest, whatever the order
    assert station(db_session).latest['temperature']['value'] == 1


def test_updated_only_when_something_changed(db_session):
    store.save_stations(db_session, [ISOLA])
    # what the read side looks at to answer again
    first = station(db_session).updated_at
    rows = [observation(0, snow_depth=54)]
    store.save_observations(db_session, rows)
    second = station(db_session).updated_at
    assert second > first
    store.save_observations(db_session, rows)
    assert station(db_session).updated_at == second


def test_written_as_given(db_session):
    store.save_stations(db_session, [ISOLA])
    # no extra, no doubt: NULL, not a JSON null; a direction is a whole number
    store.save_observations(
        db_session, [observation(0, wind_direction=270.0, temperature=-1.25)]
    )
    assert (
        db_session.scalar(
            select(func.count()).where(
                WeatherObservation.extra.is_(None), WeatherObservation.suspect.is_(None)
            )
        )
        == 1
    )
    row = db_session.get(WeatherObservation, (ISOLA.id, NOW))
    assert (row.wind_direction, row.temperature) == (270, -1.25)


def test_no_extra_is_null_in_sql(db_session):
    store.save_stations(db_session, [ISOLA])
    rows = [observation(1, temperature=-3), observation(0, temperature=-2, extra={})]
    assert store.save_observations(db_session, rows) == 2
    assert store.save_observations(db_session, rows) == 0
    # not the JSON null
    count = text(
        'SELECT count(*) FROM guidebook.weather_observations WHERE extra IS NULL'
    )
    assert db_session.scalar(count) == 2

    day = {'station_id': ISOLA.id, 'day': NOW.date(), 'extra': None}
    db_session.execute(insert(WeatherObservationDay).values([day]))
    count = text(
        'SELECT count(*) FROM guidebook.weather_observation_days WHERE extra IS NULL'
    )
    assert db_session.scalar(count) == 1
