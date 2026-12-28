"""The danger and the snow of the regions by day, from the database, cached."""
# The rows of avalanche_bulletin_regions (store) and avalanche_region_snow
# (snow), joined on the region and the day. The same date does not mean the
# same in both: the day a bulletin is valid for, and the day the snow fell or
# was measured.

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on

from c2corg_api import caching
from c2corg_api.avalanche_bulletins.cache import CET, STALE_AFTER
from c2corg_api.avalanche_bulletins.store import RECENT_DAYS
from c2corg_api.caching import cache_avalanche_bulletin
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletinRegion as Danger,
)
from c2corg_api.models.avalanche_bulletin import (
    AvalancheRegionSnow as Snow,
)

DANGER = 'danger'
SNOW = 'snow'
# what a day can hold
INCLUDES = (DANGER, SNOW)

# kept this long (s); a new or changed row changes the key at once
EXPIRATION = 600


def version(session, model, *conditions):
    """Return what changes with the rows of a table matching conditions."""
    count, last = session.execute(
        select(func.count(), func.max(model.updated_at)).where(*conditions)
    ).one()
    return f'{count}:{last.isoformat()}' if count else 'none'


def period(session, date_from, date_to, region_ids=(), include=(DANGER,)):
    """Return a row by region and day of a period (both included).

    Sorted by date then region; a region without any of the data of `include`
    a day has no row that day. `region_ids`: regions, or regions holding
    others (`CH`); all by default.
    """
    conditions = {}
    if DANGER in include:
        conditions[DANGER] = [
            Danger.main_date.between(date_from, date_to),
            *_in_regions(Danger, region_ids),
        ]
    if SNOW in include:
        conditions[SNOW] = [
            Snow.day.between(date_from, date_to),
            *_in_regions(Snow, region_ids),
        ]
    versions = [
        version(session, Danger if name == DANGER else Snow, *found)
        for name, found in conditions.items()
    ]
    return _cached(
        ('period', date_from, date_to, region_ids, include, versions),
        lambda: _period(session, conditions),
    )


def latest(session, region_ids=(), now=None):
    """Return the latest danger of every region, not stale.

    Per region, the newest day within the recent window (RECENT_DAYS) whose
    validity is not stale (STALE_AFTER, the rule of `store.latest_day`): a
    region whose newest day is stale falls back to an earlier one of the
    window still current, else is left out. Sorted by date then region.
    """
    now = now or datetime.now(CET)
    since = now.astimezone(CET).date() - RECENT_DAYS
    # bound to the recent window: not a scan of the whole history. The
    # staleness depends on `now`, not on a row: the cache expires on its own
    conditions = [Danger.main_date >= since, *_in_regions(Danger, region_ids)]
    versions = [version(session, Danger, *conditions)]

    def read():
        rows = session.scalars(
            select(Danger)
            .ext(distinct_on(Danger.region_id))
            .where(*conditions, Danger.valid_end > now - STALE_AFTER)
            .order_by(Danger.region_id, Danger.main_date.desc())
        )
        found = [
            {'region': r.region_id, 'date': r.main_date.isoformat(), **_danger(r)}
            for r in rows
        ]
        return sorted(found, key=lambda row: (row['date'], row['region']))

    return _cached(('latest', since, region_ids, versions), read)


def _cached(parts, creator):
    key = ':'.join(map(str, (caching.CACHE_VERSION, 'days', *parts)))
    return caching.get_or_create(
        cache_avalanche_bulletin, key, creator, expiration_time=EXPIRATION
    )


def _in_regions(model, region_ids):
    return [model.region_keys.overlap(list(region_ids))] if region_ids else []


def _period(session, conditions):
    # by (date, region): {'danger': ..., 'snow': ...}
    found = {}
    if DANGER in conditions:
        for row in session.execute(select(Danger.__table__).where(*conditions[DANGER])):
            key = (row.main_date.isoformat(), row.region_id)
            found.setdefault(key, {}).update(_danger(row))
    if SNOW in conditions:
        for row in session.execute(select(Snow.__table__).where(*conditions[SNOW])):
            key = (row.day.isoformat(), row.region_id)
            found.setdefault(key, {}).update(_snow(row))
    empty = dict.fromkeys(conditions)
    return [
        {'region': region, 'date': day, **empty, **found[day, region]}
        for day, region in sorted(found)
    ]


def _danger(row):
    return {
        DANGER: {
            'max': row.max_rating,
            'low': row.rating_low,
            'high': row.rating_high,
            'elevationBound': row.elevation_bound,
            'bands': row.bands,
            'trend': row.trend,
            'problems': row.problems,
            'aspects': row.aspects,
            'validEnd': row.valid_end.isoformat() if row.valid_end else None,
            # the publication the row is from: the regions of a bulletin
            'groupId': str(row.bulletin) if row.bulletin is not None else None,
        }
    }


def _snow(row):
    new = [{**entry, 'forecast': row.new_snow_forecast} for entry in row.new_snow or []]
    limit = None
    if row.limit_north is not None or row.limit_south is not None:
        limit = {'north': row.limit_north, 'south': row.limit_south}
    return {SNOW: {'new': new, 'depth': row.depth or [], 'limit': limit}}
