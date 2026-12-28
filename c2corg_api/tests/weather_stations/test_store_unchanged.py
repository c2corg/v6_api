"""A save which changes nothing writes nothing, not even a lock on the rows."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import literal_column, select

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


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(store, '_now', lambda: NOW)


def observations(**last):
    """Three rows with what a REAL does not hold exactly, nulls, all types."""
    rows = [
        {
            'temperature': -3.0500000000000114,
            'wind_speed': 30 / 3.6,
            'wind_direction': 270,
            'extra': {'P_3H': 0.1},
        },
        {'new_snow': 0.1, 'new_snow_hours': 24, 'humidity': 101.3},
        {'snow_depth': 123.4, 'temperature': 0.1},
    ]
    rows[-1] |= last
    return [
        Observation(STATION.id, NOW - timedelta(hours=2 - i), **row)
        for i, row in enumerate(rows)
    ]


def versions(session, model, order):
    """Where each row is, and who wrote or locked it: any write changes it."""
    columns = (literal_column(f'{n}::text') for n in ('ctid', 'xmin', 'xmax'))
    return session.execute(select(*columns).select_from(model).order_by(order)).all()


def written(session):
    return (
        versions(session, WeatherObservation, WeatherObservation.time),
        versions(session, WeatherStation, WeatherStation.id),
    )


def test_the_same_again(session):
    store.save_stations(session, [STATION])
    assert store.save_observations(session, observations()) == 3
    before = written(session)
    assert store.save_observations(session, observations()) == 0
    assert written(session) == before


def test_the_same_again_of_some_variables(session):
    store.save_stations(session, [STATION])
    store.save_observations(session, observations())
    # rows just inserted, never locked: a lock would show
    temperatures = [
        Observation(o.station_id, o.time, temperature=o.temperature)
        for o in observations()
    ]
    before = written(session)
    only = ('temperature',)
    assert store.save_observations(session, temperatures, only=only) == 0
    assert written(session) == before


def test_only_the_changed_row(session):
    store.save_stations(session, [STATION])
    store.save_observations(session, observations())
    first = written(session)[0]
    assert store.save_observations(session, observations(temperature=0.2)) == 1
    second = written(session)[0]
    assert second[:2] == first[:2]
    assert second[2] != first[2]
    # a value withdrawn is a change
    assert store.save_observations(session, observations(temperature=None)) == 1
