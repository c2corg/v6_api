"""The daily job of the weather stations, whatever their provider.

Summarise the days of the observations (weather_stations.days), then delete
the observations older than the retention: only those of a day that has its
summary, which is kept forever.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import Date, cast, delete, exists, func, select
from sqlalchemy.orm import Session

from c2corg_api.models import DBSession
from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
from c2corg_api.weather_stations import days

log = logging.getLogger(__name__)

# the days computed again each time: more than what a provider corrects
# afterwards (30 days, Météo-France)
RECOMPUTED = timedelta(days=35)


def maintain_weather_observations():
    """Summarise the days, then prune the observations."""
    summarize_weather_days()
    prune_weather_observations()


def summarize_weather_days():
    """Compute the summaries of the last days of each station.

    From further back for a station whose last summary is older (the job was
    not run for a while).
    """
    now = _now()
    today = days.day_of(now)
    oldest = days.day_of(days.retention_start(now))
    with Session(DBSession.get_bind()) as session:
        last = dict(
            session.execute(
                select(
                    WeatherObservationDay.station_id,
                    func.max(WeatherObservationDay.day),
                )
                .where(WeatherObservationDay.source == 'observations')
                .group_by(WeatherObservationDay.station_id)
            ).all()
        )

        def summarize(station):
            first = min(today - RECOMPUTED, last.get(station, oldest))
            return days.refresh(session, station, max(first, oldest), today)

        count = _each_station(session, summarize)
    log.info('Weather stations: %d days summarised', count)


def prune_weather_observations():
    """Delete the observations older than the retention, their days summarised."""
    cutoff = days.retention_start(_now())
    with Session(DBSession.get_bind()) as session:
        count = _each_station(session, lambda station: _prune(session, station, cutoff))
    log.info('Weather stations: %d observations pruned', count)


def _prune(session, station, cutoff):
    old = (
        WeatherObservation.station_id == station,
        WeatherObservation.time < cutoff,
    )
    day = cast(func.timezone(days.TZ.key, WeatherObservation.time), Date)

    def summarised(*conditions):
        return exists().where(
            WeatherObservationDay.station_id == station,
            WeatherObservationDay.day == day,
            *conditions,
        )

    missing = set(
        session.scalars(
            select(day)
            .where(*old, ~summarised(WeatherObservationDay.source == 'observations'))
            .distinct()
        )
    )
    if missing:
        days.refresh(session, station, min(missing), max(missing), only=missing)
    return session.execute(
        delete(WeatherObservation).where(*old, summarised())
    ).rowcount


def _each_station(session, run):
    """Run a task on each station, committed one by one; return the sum."""
    # by station: the queries go through the primary key, the transactions stay
    # short, and a station that fails does not hold the others
    count = 0
    stations = session.scalars(
        select(WeatherStation.id).order_by(WeatherStation.id)
    ).all()
    for station in stations:
        try:
            count += run(station)
            session.commit()
        except Exception:
            session.rollback()
            log.exception('Weather station %s failed', station)
    return count


def _now():
    return datetime.now(UTC)
