from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from c2corg_api.jobs import weather_stations as job
from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
from c2corg_api.weather_stations import days, store
from c2corg_api.weather_stations.model import Observation, Station

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
# a station of ARPA Piemonte: every 30 minutes, without extremes of the hour
STATION = Station(
    provider='arpa_piemonte',
    code='PIE_001',
    name='TEST',
    country='IT',
    lon=7.0,
    lat=45.0,
    elevation=2000,
    attribution='Arpa Piemonte',
    license='CC BY 4.0',
)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    for module in (store, job):
        monkeypatch.setattr(module, '_now', lambda: NOW)


@pytest.fixture
def job_session(db_session):
    """Save the station; the job commits in savepoints of the test's transaction."""
    store.save_stations(db_session, [STATION])
    db_session.commit()
    return db_session


def observation(when, **values):
    return Observation(STATION.id, when, **values)


def utc(month, day, hour=0, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def summaries(observations):
    return {row['day']: row for row in days.summarize(observations)}


def winds(*readings):
    """Return the summary of a day of these (speed, direction), half-hourly."""
    observations = [
        observation(
            utc(12, 18, 8) + timedelta(minutes=30 * i),
            wind_speed=speed,
            wind_direction=direction,
        )
        for i, (speed, direction) in enumerate(readings)
    ]
    day = summaries(observations)[date(2026, 12, 18)]
    return (
        day['wind_direction_main'],
        day['wind_direction_main_share'],
        day['wind_calm_share'],
    )


def test_the_main_direction_of_the_wind():
    # both sides of the north are the same sector, not a mean in the south
    assert winds((3, 350), (3, 10), (3, 180), (0, 0)) == (0, 50, 25)
    # two opposite winds: the longest, not their mean
    assert winds((2, 90), (2, 90), (9, 270)) == (90, 66.7, 0)
    # on a tie, the windier one; 360 is the north
    assert winds((2, 90), (5, 360)) == (0, 50, 0)
    # a calm has no direction, a wind without one counts in the shares
    assert winds((0.2, 90), (0.3, 270), (4, None), (4, None)) == (270, 25, 25)
    assert winds((0, 90)) == (None, None, 100)
    assert winds((None, 90)) == (None, None, None)


def test_a_day_is_from_midnight_to_midnight_in_paris():
    # in winter, 23:00 UTC is midnight
    result = summaries(
        [
            observation(utc(12, 17, 22, 30), temperature=-1, precipitation_1h=1),
            observation(utc(12, 17, 23), temperature=-2, precipitation_1h=2),
            observation(utc(12, 17, 23, 30), temperature=-3, precipitation_1h=4),
            observation(utc(12, 18, 0), temperature=-4, precipitation_1h=8),
        ]
    )
    first, second = result[date(2026, 12, 17)], result[date(2026, 12, 18)]
    assert (first['observations'], second['observations']) == (1, 3)
    # the hour ending at midnight is of the day before; the row of the half
    # hour overlaps the hours and is not summed
    assert (first['precipitation'], second['precipitation']) == (2, 8)
    assert (first['temperature_min'], first['temperature_max']) == (-1, -1)
    assert (second['temperature_min'], second['temperature_max']) == (-4, -2)
    assert second['temperature_mean'] == -3


def test_the_snow_depth_of_the_morning():
    morning = [
        observation(utc(12, 18, 6), snow_depth=40),
        # 08:00 in Paris
        observation(utc(12, 18, 7), snow_depth=42),
        observation(utc(12, 18, 7, 30), snow_depth=50),
    ]
    summary = summaries(morning)[date(2026, 12, 18)]
    assert summary['snow_depth'] == 42
    assert (summary['snow_depth_min'], summary['snow_depth_max']) == (40, 50)
    # the reading checked by the provider comes first
    morning.append(observation(utc(12, 18, 8), snow_depth_checked=41))
    assert summaries(morning)[date(2026, 12, 18)]['snow_depth'] == 41
    afternoon = [observation(utc(12, 19, 12), snow_depth=30)]
    assert summaries(afternoon)[date(2026, 12, 19)]['snow_depth'] is None


def test_suspect_left_out():
    summary = summaries(
        [
            observation(utc(12, 18, 6), snow_depth=40, wind_speed=2, wind_gust=5),
            observation(
                utc(12, 18, 7),
                snow_depth=4000,
                wind_speed=30,
                temperature=-5,
                humidity=80,
                suspect=frozenset({'wind_speed'}),
            ),
        ]
    )[date(2026, 12, 18)]
    assert summary['snow_depth'] == summary['snow_depth_max'] == 40
    assert (summary['wind_speed_mean'], summary['wind_speed_max']) == (2, 2)
    assert (summary['wind_gust_max'], summary['humidity_mean']) == (5, 80)


@pytest.mark.parametrize(
    ('measures', 'total'),
    [
        ([(8, 24, 10)], 10),
        ([(0, 6, 1), (6, 6, 2), (12, 6, 3), (18, 6, 4)], 10),
        # 12 h only
        ([(6, 6, 2), (12, 6, 3)], None),
        # 24 h of measures, but two of them over the same hours
        ([(6, 6, 1), (9, 6, 2), (12, 6, 3), (18, 6, 4)], None),
    ],
)
def test_new_snow_of_24h_is_measured(measures, total):
    # hours UTC of 18 December, the first ones being of that day in Paris too
    observations = [
        observation(utc(12, 18, hour), new_snow=value, new_snow_hours=hours)
        for hour, hours, value in sorted(measures)
    ]
    summary = summaries(observations)[date(2026, 12, 18)]
    assert summary['new_snow_24h'] == total


def test_refresh_from_the_database(job_session):
    store.save_observations(
        job_session,
        [
            observation(utc(12, 18, 6), snow_depth=40, temperature=-2.5),
            observation(utc(12, 18, 7), snow_depth=42, temperature=-1.3),
        ],
    )
    on = date(2026, 12, 18)
    assert days.refresh(job_session, STATION.id, on, on) == 1
    # nothing changed, nothing written
    assert days.refresh(job_session, STATION.id, on, on) == 0
    saved = job_session.get(WeatherObservationDay, (STATION.id, on))
    assert (saved.snow_depth, saved.temperature_mean) == (42, pytest.approx(-1.9))


def test_archive_does_not_replace_observations(job_session):
    row = {'station_id': STATION.id, 'day': date(2026, 12, 18), 'snow_depth': 1}
    archive = {**row, 'source': 'archive'}
    observed = {**row, 'source': 'observations', 'snow_depth': 2}
    assert days.save_days(job_session, [archive]) == 1
    assert days.save_days(job_session, [observed]) == 1
    assert days.save_days(job_session, [archive]) == 0
    saved = job_session.get(WeatherObservationDay, (STATION.id, date(2026, 12, 18)))
    assert (saved.source, saved.snow_depth) == ('observations', 2)


def day(session, on):
    session.expire_all()
    return session.get(WeatherObservationDay, (STATION.id, on))


def archive(on, **values):
    return {'station_id': STATION.id, 'day': on, 'source': 'archive', **values}


def test_job_replaces_an_archive_day(job_session):
    on = date(2026, 12, 18)
    days.save_days(job_session, [archive(on, snow_depth=30, new_snow_24h=12)])
    store.save_observations(job_session, [observation(utc(12, 18, 6), snow_depth=42)])
    job_session.commit()
    job.summarize_weather_days()
    saved = day(job_session, on)
    assert (saved.source, saved.snow_depth) == ('observations', 42)
    # measured, and the observations give none: kept, also the next time
    assert saved.new_snow_24h == 12
    job.summarize_weather_days()
    assert day(job_session, on).new_snow_24h == 12
    # a measure of the observations replaces it
    store.save_observations(
        job_session,
        [observation(utc(12, 18, 8), new_snow=5, new_snow_hours=24)],
    )
    job_session.commit()
    job.summarize_weather_days()
    assert day(job_session, on).new_snow_24h == 5


def test_a_day_with_the_checked_depth_alone(job_session):
    on = date(2026, 12, 18)
    checked = observation(utc(12, 18, 7), snow_depth_checked=45)
    store.save_observations(job_session, [checked])
    job_session.commit()
    job.summarize_weather_days()
    saved = day(job_session, on)
    # not a computed day: the archive of the provider may replace it
    assert (saved.source, saved.observations, saved.snow_depth) == (
        'archive',
        None,
        45,
    )
    # the readings, when they come
    store.save_observations(job_session, [observation(utc(12, 18, 12), temperature=-2)])
    job_session.commit()
    job.summarize_weather_days()
    saved = day(job_session, on)
    assert (saved.source, saved.observations) == ('observations', 1)
    assert (saved.snow_depth, saved.temperature_min) == (45, -2)


def test_the_checked_depth_alone_does_not_replace_an_archive(job_session):
    on = date(2026, 12, 18)
    days.save_days(job_session, [archive(on, snow_depth=40, temperature_min=-9)])
    store.save_observations(
        job_session, [observation(utc(12, 18, 7), snow_depth_checked=45)]
    )
    job_session.commit()
    job.summarize_weather_days()
    saved = day(job_session, on)
    assert (saved.snow_depth, saved.temperature_min) == (40, -9)


def test_job_prunes_the_checked_depth_alone(job_session):
    old = days.retention_start(NOW) - timedelta(days=3)
    store.save_observations(job_session, [observation(old, snow_depth_checked=45)])
    job_session.commit()
    job.prune_weather_observations()
    assert job_session.scalar(select(func.count(WeatherObservation.time))) == 0
    assert day(job_session, days.day_of(old)).snow_depth == 45


def stored_days(session):
    session.expire_all()
    return session.scalars(
        select(WeatherObservationDay.day).order_by(WeatherObservationDay.day)
    ).all()


def test_job_summarises_the_last_days(job_session):
    store.save_observations(
        job_session,
        [
            observation(NOW - timedelta(days=10), snow_depth=10),
            observation(NOW - timedelta(days=2), snow_depth=20),
        ],
    )
    job_session.commit()
    job.summarize_weather_days()
    # never summarised: from the start of the retention
    assert stored_days(job_session) == [date(2026, 12, 14), date(2026, 12, 22)]


def test_job_goes_back_to_the_last_summary(job_session):
    old = date(2026, 9, 1)
    days.save_days(
        job_session,
        [{'station_id': STATION.id, 'day': old, 'source': 'observations'}],
    )
    # not summarised since then: the job was not run
    store.save_observations(job_session, [observation(utc(9, 20, 6), snow_depth=0)])
    job_session.commit()
    job.summarize_weather_days()
    assert stored_days(job_session) == [old, date(2026, 9, 20)]


def test_job_prunes_after_the_retention(job_session):
    kept = days.retention_start(NOW)
    assert kept == datetime(2026, 11, 23, 23, tzinfo=UTC)
    store.save_observations(
        job_session,
        [
            observation(kept - timedelta(days=30), snow_depth=10),
            observation(kept - timedelta(hours=1), snow_depth=11, precipitation_1h=1),
            # ends the last hour of the day before
            observation(kept, snow_depth=12, precipitation_1h=2),
            observation(NOW - timedelta(days=1), snow_depth=13),
        ],
    )
    job_session.commit()
    job.prune_weather_observations()
    assert job_session.scalars(
        select(WeatherObservation.snow_depth).order_by(WeatherObservation.time)
    ).all() == [12, 13]
    # summarised before they are deleted
    assert stored_days(job_session) == [date(2026, 10, 25), date(2026, 11, 23)]
    last = job_session.get(WeatherObservationDay, (STATION.id, date(2026, 11, 23)))
    assert (last.precipitation, last.snow_depth_max) == (3, 11)
    # once more: nothing left to do, the summaries stay
    job.prune_weather_observations()
    assert len(stored_days(job_session)) == 2


def test_job_keeps_what_it_cannot_summarise(job_session, monkeypatch):
    store.save_observations(
        job_session, [observation(utc(1, 1) - timedelta(days=400), snow_depth=1)]
    )
    job_session.commit()
    monkeypatch.setattr(days, 'refresh', lambda *args, **kwargs: 0)
    job.prune_weather_observations()
    assert job_session.scalar(select(func.count(WeatherObservation.time))) == 1
    assert job_session.get(WeatherStation, STATION.id)


def test_job_scheduled_with_the_harvest(settings):
    from unittest.mock import Mock, patch

    from c2corg_api.jobs import configure_scheduler_from_config

    scheduler = Mock()
    with patch('c2corg_api.jobs.BackgroundScheduler', return_value=scheduler):
        configure_scheduler_from_config({**settings, 'harvest.enabled': 'true'})
    ids = [call.kwargs['id'] for call in scheduler.add_job.call_args_list]
    assert 'maintain_weather_observations' in ids
