"""The harvested avalanche bulletins, in PostgreSQL: written, read, pruned."""
# The bulletins as published (CAAML v6, normalized as on demand), one row by
# publication and language, and the danger of each region on each day.

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import (
    Text,
    and_,
    delete,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on, insert

from c2corg_api.avalanche_bulletins import snow, weather
from c2corg_api.avalanche_bulletins.cache import CET, STALE_AFTER, main_date
from c2corg_api.avalanche_bulletins.region_ids import region_keys
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)

RATINGS = {'low': 1, 'moderate': 2, 'considerable': 3, 'high': 4, 'very_high': 5}
ASPECTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']
TRENDS = ('decreasing', 'steady', 'increasing')

# the publications superseded the same day are kept this long
SUPERSEDED_RETENTION = timedelta(days=7)
# the latest bulletins are of these last days at most
RECENT_DAYS = timedelta(days=3)
# after (months), the bulletins lose their bulky customData: the numbers
# and series no page shows for an old bulletin. Their texts stay (the
# texts of Météo-France are in customData.MeteoFrance: headline,
# dangerComment, naturalAvalanches, triggeredAvalanches,
# avalancheProneLocation...), as ALBINA.mainDate, the dangerPatterns of
# the Euregio and the customData of the ratings and tendencies.
COMPACT_AFTER_MONTHS = 18
COMPACTED = [
    # Météo-France: the weather forecast, the snow cover and new snow, the
    # danger and snow of the 7 days before
    ['customData', 'MeteoFrance', 'weather'],
    ['customData', 'MeteoFrance', 'snowCover'],
    ['customData', 'MeteoFrance', 'newSnow'],
    ['customData', 'MeteoFrance', 'history'],
    # SLF: how the regions are grouped, the danger hour by hour, the weather
    # (stored apart, weather.extract)
    ['customData', 'CH', 'aggregation'],
    ['customData', 'CH', 'dangerRatingEvolution'],
    ['customData', 'CH', 'weather'],
]


def save(session, provider, lang, bulletins, source_id=None):
    """Store the bulletins new or changed: tell if there was any."""
    new = False
    for bulletin in bulletins:
        bulletin, region_weather = weather.extract(bulletin)
        row = _row(provider, lang, bulletin, source_id)
        # clock_timestamp: changes within a transaction too (the tests)
        insertion = insert(AvalancheBulletin).values(
            **row, updated_at=func.clock_timestamp()
        )
        # a service may change a publication without changing its time
        changed = {
            name: insertion.excluded[name]
            for name in (*row, 'updated_at')
            if name not in ('provider', 'bulletin_id', 'lang', 'publication_time')
        }
        id = session.scalar(
            insertion.on_conflict_do_update(
                constraint='uq_avalanche_bulletins_publication',
                set_=changed,
                where=AvalancheBulletin.caaml != insertion.excluded.caaml,
            ).returning(AvalancheBulletin.id)
        )
        # the weather may be corrected alone
        if region_weather:
            weather.save(
                session,
                provider,
                row['region_ids'],
                row['publication_time'],
                region_weather,
            )
        save_snow(session, row, bulletin, region_weather)
        if id is None:
            continue
        new = True
        danger = summary(bulletin)
        days = main_dates(row['valid_start'], row['valid_end'], row['main_date'])
        for region_id in row['region_ids']:
            for day in days:
                _save_region(
                    session,
                    region_id,
                    {**row, 'main_date': day},
                    id,
                    {
                        **danger,
                        'trend': day_trend(
                            bulletin.get('tendency'), day, row['main_date']
                        ),
                    },
                )
        # A correction can drop regions as well as days. Remove only rows this
        # publication still owns; leave any later publication untouched.
        dropped = session.execute(
            delete(AvalancheBulletinRegion)
            .where(
                AvalancheBulletinRegion.bulletin == id,
                or_(
                    AvalancheBulletinRegion.region_id.not_in(row['region_ids']),
                    AvalancheBulletinRegion.main_date.not_in(days),
                ),
            )
            .returning(
                AvalancheBulletinRegion.region_id, AvalancheBulletinRegion.main_date
            )
        ).all()
        for region_id, day in dropped:
            _restore_region(session, region_id, day, id)
    return new


def save_snow(session, row, bulletin, region_weather=None):
    """Store the snow figures of a publication (`row`, as `_row`)."""
    # Météo-France gives its figures in the bulletin, SLF in its weather
    custom = bulletin.get('customData') or {}
    new, cover = snow.from_meteofrance(
        custom.get('MeteoFrance'), row['publication_time']
    )
    new.update(snow.from_weather(region_weather, row['publication_time']))
    snow.save(session, row['region_ids'], row['publication_time'], new, cover)


def day_trend(tendency, day, main_day):
    """Return the trend of the danger after a day of a bulletin (None without).

    `tendency`: the CAAML one of the bulletin, a list, an object or None; the
    first `tendencyType` of it. A bulletin of several days (main_dates) tells
    the trend after its last one, `main_day`, only.
    """
    if day != main_day:
        return None
    if isinstance(tendency, dict):
        tendency = [tendency]
    found = next(
        (
            t['tendencyType']
            for t in tendency or []
            if isinstance(t, dict) and t.get('tendencyType')
        ),
        None,
    )
    return found if found in TRENDS else None


def main_dates(valid_start, valid_end, day):
    """Return every day a bulletin's validity covers, `day` last.

    One rule for every service (as pyAvaCore's `main_dates()`): the first day
    is the one after its start from 15:00 CET (an overnight bulletin, French
    BRA, SLF, ALBINA, is for tomorrow; one published in the morning, as
    Czechia, is for today), one more for each further full day of validity
    (a multi-day bulletin: ICGC, Romania...), until less than a day is left.
    `day` (`avalanche_bulletins.main_date`, from `customData.ALBINA.mainDate`
    or the fallback of a service without one, unchanged by this) is always
    the last: a provider whose day is not the end of this computed run (none
    of the current ones) gets `day` alone, unaffected.
    """
    start = valid_start.astimezone(CET)
    end = valid_end.astimezone(CET)
    current = start + timedelta(days=1) if start.hour >= 15 else start
    days = []
    while True:
        days.append(current.date())
        remaining = end - current
        current += timedelta(days=1)
        if remaining < timedelta(days=1):
            break
        if remaining < timedelta(days=2) and current.hour <= 12:
            break
    return days if days and days[-1] == day else [day]


def summary(bulletin):
    """Return the danger of a bulletin: ratings (1-5), problems and aspects."""
    # All the ratings go to bands, as given. With one elevation bound, a
    # rating with a lower bound is the one above, with an upper bound the
    # one below, without bound both; with more bounds (three bands), only
    # the bands tell. The morning and afternoon count alike: the maximum.
    bands, values, bounds = [], [], set()
    for rating in bulletin.get('dangerRatings') or []:
        elevation = rating.get('elevation') or {}
        # no_rating, no_snow: no rating
        band = {
            'lower': elevation.get('lowerBound'),
            'upper': elevation.get('upperBound'),
            'rating': RATINGS.get(rating.get('mainValue')),
            'period': rating.get('validTimePeriod'),
        }
        bands.append(band)
        bounds.update(b for b in (band['lower'], band['upper']) if b)
        if band['rating'] is not None:
            values.append(band['rating'])
    max_rating = max(values, default=None)
    low = high = bound = None
    if not bounds:
        low = high = max_rating
    elif len(bounds) == 1:
        [bound] = bounds
        rated = [b for b in bands if b['rating'] is not None]
        low = max((b['rating'] for b in rated if not b['lower']), default=None)
        high = max((b['rating'] for b in rated if not b['upper']), default=None)
    problems = []
    aspects = set()
    for problem in bulletin.get('avalancheProblems') or []:
        if problem.get('problemType') and problem['problemType'] not in problems:
            problems.append(problem['problemType'])
        aspects.update(problem.get('aspects') or [])
    # Météo-France: the most dangerous aspects
    meteofrance = (bulletin.get('customData') or {}).get('MeteoFrance') or {}
    aspects.update((meteofrance.get('avalancheProneLocation') or {}).get('aspects', []))
    return {
        'max_rating': max_rating,
        'rating_low': low,
        'rating_high': high,
        'elevation_bound': bound,
        'bands': bands,
        'problems': problems,
        'aspects': [aspect for aspect in ASPECTS if aspect in aspects],
    }


def latest_for_region(session, region_id, lang, now=None):
    """Return the latest bulletins covering a region, as CAAML (or [])."""
    day = latest_day(session, region_id, now)
    if day is None:
        return []
    return for_region_and_date(session, region_id, day, lang)


def latest_day(session, region_id, now=None, current=False):
    """Return the day of the latest bulletins of a region, None without.

    Those of the latest day, not stale (as regions.latest_bulletins), or
    still valid if `current`.
    """
    now = now or datetime.now(UTC)
    today = now.astimezone(CET).date()
    return session.scalar(
        select(func.max(AvalancheBulletin.main_date)).where(
            AvalancheBulletin.region_keys.contains([region_id]),
            AvalancheBulletin.main_date >= today - RECENT_DAYS,
            AvalancheBulletin.valid_end > (now if current else now - STALE_AFTER),
        )
    )


def version(session, region_id, day):
    """Return what changes with a new or changed bulletin of a region on a day."""
    # the key of the bulletins in the cache: the rows (one by publication
    # and language), the last added, the last change (pruned rows too)
    count, last_id, updated = session.execute(
        select(
            func.count(),
            func.max(AvalancheBulletin.id),
            func.max(AvalancheBulletin.updated_at),
        ).where(
            AvalancheBulletin.region_keys.contains([region_id]),
            AvalancheBulletin.main_date == day,
        )
    ).one()
    return f'{count}:{last_id}:{updated.isoformat()}' if count else None


def ratings_version(session, region_id, date_from, date_to):
    """Return what changes with the danger of a region over days."""
    count, last = session.execute(
        select(func.count(), func.max(AvalancheBulletinRegion.updated_at)).where(
            AvalancheBulletinRegion.region_keys.contains([region_id]),
            AvalancheBulletinRegion.main_date.between(date_from, date_to),
        )
    ).one()
    return f'{count}:{last.isoformat()}' if count else 'none'


def for_region_and_date(session, region_id, day, lang):
    """Return the bulletins covering a region on a day, as CAAML (or [])."""
    rows = session.execute(
        select(
            AvalancheBulletin.provider,
            AvalancheBulletin.lang,
            AvalancheBulletin.region_ids,
            AvalancheBulletin.caaml,
        )
        .where(
            AvalancheBulletin.region_keys.contains([region_id]),
            AvalancheBulletin.main_date == day,
        )
        .order_by(AvalancheBulletin.publication_time.desc(), AvalancheBulletin.id)
    ).all()
    return _latest(rows, region_id, lang)


def ratings(session, region_id, date_from, date_to):
    """Return the danger of a region and its sub-regions each day of a period.

    By day (both dates included, the days without bulletin left out): the
    highest rating of the regions, for a chart of the region, and the danger
    of each (micro-)region covered.
    """
    found = session.scalars(
        select(AvalancheBulletinRegion)
        .where(
            AvalancheBulletinRegion.region_keys.contains([region_id]),
            AvalancheBulletinRegion.main_date.between(date_from, date_to),
        )
        .order_by(AvalancheBulletinRegion.main_date, AvalancheBulletinRegion.region_id)
    )
    days = {}
    for row in found:
        days.setdefault(row.main_date, []).append(
            {
                'regionId': row.region_id,
                'maxRating': row.max_rating,
                'ratingLow': row.rating_low,
                'ratingHigh': row.rating_high,
                'elevationBound': row.elevation_bound,
                'bands': row.bands,
                'problems': row.problems,
                'aspects': row.aspects,
            }
        )
    return [
        {
            'date': day.isoformat(),
            'maxRating': max(
                (r['maxRating'] for r in regions if r['maxRating']), default=None
            ),
            'regions': regions,
        }
        for day, regions in days.items()
    ]


def ratings_all_version(session, day):
    """Return what changes with the danger of every region on a day."""
    count, last = session.execute(
        select(func.count(), func.max(AvalancheBulletinRegion.updated_at)).where(
            AvalancheBulletinRegion.main_date == day
        )
    ).one()
    return f'{count}:{last.isoformat()}' if count else 'none'


def ratings_all(session, day):
    """Return the danger of every region with a rating on a day."""
    found = session.scalars(
        select(AvalancheBulletinRegion)
        .where(AvalancheBulletinRegion.main_date == day)
        .order_by(AvalancheBulletinRegion.region_id)
    )
    return [_region_rating(row) for row in found]


def ratings_latest_version(session, now=None):
    """Return what changes with the latest danger of any region.

    Bound to the same recent window as `ratings_latest` (RECENT_DAYS): not a
    scan of the whole history. The staleness of a day already stored does
    not change this (store.STALE_AFTER depends on `now`, not on a row): the
    cache of `/ratings/latest` expires on its own (web.avalanche_bulletins).
    """
    now = now or datetime.now(UTC)
    today = now.astimezone(CET).date()
    count, last = session.execute(
        select(func.count(), func.max(AvalancheBulletinRegion.updated_at)).where(
            AvalancheBulletinRegion.main_date >= today - RECENT_DAYS
        )
    ).one()
    return f'{count}:{last.isoformat()}' if count else 'none'


def ratings_latest(session, now=None):
    """Return the latest danger of every region, not stale.

    Per region, the newest day within the recent window (RECENT_DAYS) whose
    validity is not stale (STALE_AFTER, the rule of `latest_day`): a region
    whose newest day is stale falls back to an earlier one of the window
    still current, else is left out (no current rating).
    """
    now = now or datetime.now(UTC)
    today = now.astimezone(CET).date()
    rows = session.scalars(
        select(AvalancheBulletinRegion)
        .ext(distinct_on(AvalancheBulletinRegion.region_id))
        .where(
            AvalancheBulletinRegion.main_date >= today - RECENT_DAYS,
            AvalancheBulletinRegion.valid_end > now - STALE_AFTER,
        )
        .order_by(
            AvalancheBulletinRegion.region_id, AvalancheBulletinRegion.main_date.desc()
        )
    )
    return [_region_rating(row) for row in rows]


def prune_superseded(session, now=None):
    """Delete the publications superseded the same day, after a week."""
    # superseded: each of its regions is in a later publication of the
    # provider, in the language, for the day (SLF changes the ids of its
    # bulletins at each publication, and how it groups the regions)
    now = now or datetime.now(UTC)
    return session.execute(
        text(
            """
            WITH superseded AS (
                SELECT b.id FROM guidebook.avalanche_bulletins b
                WHERE b.publication_time < :before
                AND NOT EXISTS (
                    SELECT 1 FROM unnest(b.region_ids) AS r(region_id)
                    WHERE NOT EXISTS (
                        SELECT 1 FROM guidebook.avalanche_bulletins n
                        WHERE n.provider = b.provider
                        AND n.lang = b.lang
                        AND n.main_date = b.main_date
                        AND n.publication_time > b.publication_time
                        AND n.region_ids @> ARRAY[r.region_id]
                    )
                )
            ),
            -- touched before the FK cascade nulls `bulletin` below: a
            -- cached `groupId` (store._region_rating) expires with it
            touched AS (
                UPDATE guidebook.avalanche_bulletin_regions r
                SET updated_at = clock_timestamp()
                WHERE r.bulletin IN (SELECT id FROM superseded)
            )
            DELETE FROM guidebook.avalanche_bulletins b
            WHERE b.id IN (SELECT id FROM superseded)
            """
        ),
        {'before': now - SUPERSEDED_RETENTION},
    ).rowcount


def compact(session, now=None, batch=500):
    """Remove the bulky customData of the bulletins older than 18 months.

    The texts stay, with the ratings, problems, regions and times: only the
    paths of COMPACTED are removed. A batch is committed at a time.
    """
    now = now or datetime.now(UTC)
    before = _months_before(now.astimezone(CET).date(), COMPACT_AFTER_MONTHS)
    caaml = AvalancheBulletin.caaml
    for path in COMPACTED:
        caaml = caaml.op('#-')(literal(path, ARRAY(Text)))
    count = 0
    while True:
        batch_ids = (
            select(AvalancheBulletin.id)
            .where(
                AvalancheBulletin.compacted_at.is_(None),
                AvalancheBulletin.main_date < before,
            )
            .order_by(AvalancheBulletin.id)
            .limit(batch)
            .scalar_subquery()
        )
        done = session.execute(
            update(AvalancheBulletin)
            .where(AvalancheBulletin.id.in_(batch_ids))
            .values(caaml=caaml, compacted_at=now)
        ).rowcount
        session.commit()
        if not done:
            return count
        count += done


def _months_before(day, months):
    month = day.year * 12 + day.month - 1 - months
    year, month = divmod(month, 12)
    # the 31st of a shorter month: its last day
    for last in (day.day, 30, 29, 28):
        try:
            return date(year, month + 1, min(day.day, last))
        except ValueError:
            continue


def _row(provider, lang, bulletin, source_id):
    valid = bulletin['validTime']
    region_ids = sorted({r['regionID'] for r in bulletin['regions']})
    day = ((bulletin.get('customData') or {}).get('ALBINA') or {}).get(
        'mainDate'
    ) or main_date(valid)
    return {
        'provider': provider,
        'bulletin_id': bulletin.get('bulletinID')
        or f'{bulletin["regions"][0]["regionID"]}_{valid["startTime"]}',
        'lang': bulletin.get('lang') or lang,
        'publication_time': _time(
            bulletin.get('publicationTime') or valid['startTime']
        ),
        'valid_start': _time(valid['startTime']),
        'valid_end': _time(valid['endTime']),
        'main_date': date.fromisoformat(day),
        'region_ids': region_ids,
        'region_keys': sorted({key for r in region_ids for key in region_keys(r)}),
        'caaml': bulletin,
        'source_id': source_id,
        # a compacted publication published again is whole again
        'compacted_at': None,
    }


def _restore_region(session, region_id, day, excluded_id):
    # The rating of a region a correction dropped: the latest of the other
    # publications still covering it that day, if any. Locked: a concurrent
    # correction of that publication waits for this transaction (then drops
    # the restored row with its own), or has committed before we read it. Two
    # corrections restoring from each other's publication can deadlock:
    # PostgreSQL aborts one, which the harvest retries.
    others = session.scalars(
        select(AvalancheBulletin)
        .with_for_update(of=AvalancheBulletin)
        .where(
            AvalancheBulletin.id != excluded_id,
            AvalancheBulletin.region_ids.contains([region_id]),
            AvalancheBulletin.main_date >= day,
        )
        .order_by(AvalancheBulletin.publication_time.desc(), AvalancheBulletin.id)
    )
    for other in others:
        if day in main_dates(other.valid_start, other.valid_end, other.main_date):
            row = {
                'main_date': day,
                'valid_start': other.valid_start,
                'valid_end': other.valid_end,
                'publication_time': other.publication_time,
            }
            trend = day_trend(other.caaml.get('tendency'), day, other.main_date)
            _save_region(
                session,
                region_id,
                row,
                other.id,
                {**summary(other.caaml), 'trend': trend},
            )
            return


def _save_region(session, region_id, row, bulletin_id, danger):
    # the latest publication of the day wins, and a publication changed at
    # the same time
    insertion = insert(AvalancheBulletinRegion).values(
        updated_at=func.clock_timestamp(),
        region_id=region_id,
        region_keys=region_keys(region_id),
        main_date=row['main_date'],
        bulletin=bulletin_id,
        valid_start=row['valid_start'],
        valid_end=row['valid_end'],
        publication_time=row['publication_time'],
        **danger,
    )
    excluded = insertion.excluded
    compared = ('publication_time', 'valid_start', 'valid_end', *danger)
    session.execute(
        insertion.on_conflict_do_update(
            index_elements=['region_id', 'main_date'],
            set_={
                name: excluded[name]
                for name in (
                    'bulletin',
                    'publication_time',
                    'valid_start',
                    'valid_end',
                    'updated_at',
                    *danger,
                )
            },
            # the other languages of the publication: no change
            where=and_(
                AvalancheBulletinRegion.publication_time <= excluded.publication_time,
                tuple_(
                    *(getattr(AvalancheBulletinRegion, name) for name in compared)
                ).is_distinct_from(tuple_(*(excluded[name] for name in compared))),
            ),
        )
    )


def _region_rating(row):
    # groupId: a display hint only (store.save's bulletin FK, the provider's
    # grouping), null for a ratings-only row (no bulletin stored, not
    # implemented yet: the hook of c2corg/v6_api#2684)
    return {
        'regionId': row.region_id,
        'mainDate': row.main_date.isoformat(),
        'maxRating': row.max_rating,
        'ratingLow': row.rating_low,
        'ratingHigh': row.rating_high,
        'elevationBound': row.elevation_bound,
        'problems': row.problems,
        'aspects': row.aspects,
        'validEnd': row.valid_end.isoformat() if row.valid_end else None,
        'groupId': str(row.bulletin) if row.bulletin is not None else None,
    }


def _latest(rows, region_id, lang):
    # by provider, the language asked, else English, else the one published;
    # then the latest publication of each region (rows: the latest first)
    by_provider = {}
    for row in rows:
        by_provider.setdefault(row.provider, set()).add(row.lang)
    chosen = {
        provider: lang if lang in langs else 'en' if 'en' in langs else min(langs)
        for provider, langs in by_provider.items()
    }
    found, covered = [], set()
    for row in rows:
        if row.lang != chosen[row.provider]:
            continue
        regions = {r for r in row.region_ids if region_id in region_keys(r)}
        if regions - covered:
            found.append(row.caaml)
            covered |= regions
    return found


def _time(value):
    time = datetime.fromisoformat(value)
    return time if time.tzinfo else time.replace(tzinfo=CET)
