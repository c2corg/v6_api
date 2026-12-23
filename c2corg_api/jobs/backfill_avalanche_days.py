"""Fill the snow figures and the trend of the bulletins stored before them."""
# Run once after the migration d8a3f5c1e7b4 (scripts/jobs/
# backfill_avalanche_days.py), with the functions of store.save, a batch per
# transaction. Idempotent, and safe while the harvest runs: the order of the
# writes does not change the figures (snow.save), and the trend is only
# written on a row still from the bulletin it was read from, locked.

import logging

from sqlalchemy import func, select, tuple_, update

from c2corg_api.avalanche_bulletins import snow, store
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)
from c2corg_api.models.region_weather import RegionWeatherPeriod

log = logging.getLogger(__name__)

BATCH = 500


def backfill(session, batch=BATCH, progress=log.info):
    """Fill them all: return the bulletins, periods read and trends written."""
    return {
        'bulletins': _snow_of_bulletins(session, batch, progress),
        'periods': _snow_of_weather(session, batch, progress),
        'trends': _trends(session, batch, progress),
    }


def _snow_of_bulletins(session, batch, progress):
    # Météo-France: the figures are in the bulletin (none left in a compacted
    # one)
    bulletin = AvalancheBulletin
    count, last = 0, 0
    while True:
        rows = session.execute(
            select(
                bulletin.id,
                bulletin.publication_time,
                bulletin.region_ids,
                bulletin.caaml[('customData', 'MeteoFrance')].label('meteofrance'),
            )
            .where(bulletin.provider == 'meteofrance', bulletin.id > last)
            .order_by(bulletin.id)
            .limit(batch)
            # a correction of one waits for the batch, then writes over it
            .with_for_update(read=True)
        ).all()
        if not rows:
            return count
        for row in rows:
            new, cover = snow.from_meteofrance(row.meteofrance, row.publication_time)
            snow.save(session, row.region_ids, row.publication_time, new, cover)
        last = rows[-1].id
        count += len(rows)
        session.commit()
        progress(f'snow of {count} bulletins of Météo-France')


def _snow_of_weather(session, batch, progress):
    # SLF: the figures are in the weather, stored apart from the bulletins
    period = RegionWeatherPeriod
    key = tuple_(period.region_id, period.period_start)
    count, last = 0, None
    while True:
        query = select(period.__table__).order_by(*key.clauses).limit(batch)
        if last:
            query = query.where(key > last)
        rows = session.execute(query).all()
        if not rows:
            return count
        for row in rows:
            day, group = snow.from_period(row.period_end, row.new_snow, row.is_forecast)
            if group:
                snow.save(
                    session, [row.region_id], row.publication_time, {day: group}, {}
                )
        last = (rows[-1].region_id, rows[-1].period_start)
        count += len(rows)
        session.commit()
        progress(f'new snow of {count} weather periods of SLF')


def _trends(session, batch, progress):
    # from the bulletin each row is from: null when it was pruned
    region, bulletin = AvalancheBulletinRegion, AvalancheBulletin
    key = tuple_(region.region_id, region.main_date)
    count, done, last = 0, 0, None
    while True:
        query = (
            select(
                region.region_id,
                region.main_date,
                region.bulletin,
                bulletin.main_date.label('bulletin_date'),
                bulletin.caaml['tendency'].label('tendency'),
            )
            .join(bulletin, region.bulletin == bulletin.id)
            .order_by(*key.clauses)
            .limit(batch)
            .with_for_update(read=True, of=bulletin)
        )
        if last:
            query = query.where(key > last)
        rows = session.execute(query).all()
        if not rows:
            return count
        for row in rows:
            trend = store.day_trend(row.tendency, row.main_date, row.bulletin_date)
            count += session.execute(
                update(region)
                .where(
                    region.region_id == row.region_id,
                    region.main_date == row.main_date,
                    region.bulletin == row.bulletin,
                    region.trend.is_distinct_from(trend),
                )
                .values(trend=trend, updated_at=func.clock_timestamp())
            ).rowcount
        last = (rows[-1].region_id, rows[-1].main_date)
        done += len(rows)
        session.commit()
        progress(f'trend of {done} days of regions, {count} written')
