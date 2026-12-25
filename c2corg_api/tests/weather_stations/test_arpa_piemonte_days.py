"""The daily job (summaries of the days, pruning) on the rows of ARPA Piemonte."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from c2corg_api.jobs import weather_stations as job
from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
)
from c2corg_api.weather_stations import arpa_piemonte as arpa
from c2corg_api.weather_stations import arpa_piemonte_archive as archive
from c2corg_api.weather_stations import store

DATA = Path(__file__).parent / 'data'
NOW = datetime(2026, 12, 24, 21, tzinfo=UTC)
PIE, VDA = 'arpa_piemonte:PIE_007', 'arpa_piemonte:VDA_1040'
CHECKED = ('snow_depth_checked',)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    for module in (store, job):
        monkeypatch.setattr(module, '_now', lambda: NOW)


def harvested(session):
    """Store two stations and their files as the harvester does."""
    entries = json.loads((DATA / 'arpa_piemonte_stations.json').read_text())
    codes = ('PIE_007', 'VDA_1040')
    stations = [e for e in entries if e['IDRETE_CODSTAZ'] in codes]
    store.save_stations(session, [arpa.station_of(e) for e in stations])
    for code in codes:
        content = (DATA / f'arpa_piemonte_{code}.json').read_bytes()
        rows, alone, _ = arpa.parse_observations(code, content)
        store.save_observations(session, rows)
        store.save_observations(session, alone, only=CHECKED)
    # the job commits in savepoints of the test's transaction
    session.commit()


def day(session, station, number, month=12, year=2026):
    session.expire_all()
    key = (station, date(year, month, number))
    return session.get(WeatherObservationDay, key)


def summary(session, station, number):
    found = day(session, station, number)
    return found.source, found.observations, found.snow_depth


def archived(session, **records):
    nivo = [
        {'data': date_.replace('_', '-')[1:], **values}
        for date_, values in records.items()
    ]
    return archive.save_days(session, archive.days_of(PIE, {'nivo': nivo}))


def test_the_days_of_arpa_rows(db_session):
    harvested(db_session)
    job.summarize_weather_days()
    # the checked depth alone: not a day computed from observations
    assert summary(db_session, PIE, 18) == ('archive', None, 69)
    assert summary(db_session, PIE, 19) == ('archive', None, 69)
    # 30 minute rows, the depth of the day the checked one
    assert summary(db_session, PIE, 20) == ('observations', 2, 86)
    assert summary(db_session, PIE, 21) == ('observations', 2, 89)
    first = day(db_session, PIE, 21)
    assert (first.snow_depth_min, first.snow_depth_max) == (80, 88)
    assert (first.temperature_min, first.temperature_max) == (-9.4, -8.5)
    assert first.new_snow_24h is None
    assert summary(db_session, VDA, 21)[:2] == ('observations', 2)

    # the archive: a day with the checked depth alone, a partial one, an old one
    assert (
        archived(
            db_session,
            d2026_12_18={'hs': 70.0, 'hn': 2.0},
            d2026_12_21={'hs': 90.0, 'hn': 12.0, 'tmin': -20.0},
            d2025_01_01={'hs': 50.0},
        )
        == 3
    )
    db_session.commit()
    job.summarize_weather_days()
    assert summary(db_session, PIE, 18) == ('archive', None, 70)
    # 2 observations only, a partial day: the archive took it over, and keeps it
    taken = day(db_session, PIE, 21)
    assert (taken.source, taken.snow_depth, taken.temperature_min) == (
        'archive',
        90,
        -20,
    )
    assert taken.new_snow_24h == 12


def test_the_days_stay_when_the_rows_are_pruned(db_session, monkeypatch):
    harvested(db_session)
    monkeypatch.setattr(job, '_now', lambda: NOW + timedelta(days=402))
    job.maintain_weather_observations()
    left = select(func.count()).select_from(WeatherObservation)
    assert db_session.scalar(left) == 0
    assert summary(db_session, PIE, 19) == ('archive', None, 69)
    assert summary(db_session, PIE, 21) == ('observations', 2, 89)
    assert summary(db_session, VDA, 24)[0] == 'observations'
