"""The rebuild of the Norwegian bulletins (jobs.backfill_norway_bulletins)."""

import copy
import json
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
import requests
from sqlalchemy import select

from c2corg_api.avalanche_bulletins import store
from c2corg_api.jobs import backfill_norway_bulletins
from c2corg_api.models.avalanche_bulletin import (
    AvalancheBulletin,
    AvalancheBulletinRegion,
)
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.avalanche_bulletins.test_pyavacore import (
    GET,
    NO_URL,
    answer,
    norway,
    norway_days,
    unrated,
)
from c2corg_api.tests.avalanche_bulletins.test_store import bra

SOURCE = 'avalanche.pyavacore:NO:NO-3011'
DAY_18 = date(2026, 12, 18)


def dated(day, valid, published=None):
    """A day of NVE moved to another date."""
    return {
        **day,
        'ValidFrom': f'{valid}T00:00:00',
        'ValidTo': f'{valid}T23:59:59',
        'PublishTime': published or day['PublishTime'],
    }


def stored_placeholder(day):
    """The bulletin an unrated day was stored as, before the fix."""
    bulletin = copy.deepcopy(norway([day])[0])
    bulletin['publicationTime'] = bulletin['validTime']['startTime']
    bulletin['dangerRatings'] = [{'mainValue': 'no_snow'}]
    return bulletin


def seed(session, source=SOURCE):
    d17, d18, d19 = norway_days()
    if source:
        session.add(
            HarvestSource(
                id=source,
                harvester='avalanche.pyavacore',
                next_run_at=datetime.now(UTC),
            )
        )
        session.flush()
    older = dated(d17, '2026-12-16', '2026-12-15T15:30:00')
    store.save(session, 'NO', 'en', norway([older]), source)
    store.save(session, 'meteofrance', 'fr', bra(3))
    # the real forecast of the 18th, hidden by the placeholder stored after
    store.save(session, 'NO', 'en', norway([d18]), source)
    hiding = [stored_placeholder(d18), stored_placeholder(dated(d18, '2026-12-20'))]
    store.save(session, 'NO', 'en', hiding, source)
    session.commit()
    assert days(session)[DAY_18] is None


def days(session):
    """Return the rating of each day of NO-3011."""
    session.expire_all()
    region = AvalancheBulletinRegion
    query = select(region.main_date, region.max_rating).where(
        region.region_id == 'NO-3011'
    )
    return dict(session.execute(query).all())


def bulletins(session, provider='NO'):
    """Return the stored bulletins: day, rating, publication and source."""
    session.expire_all()
    bulletin = AvalancheBulletin
    rows = session.scalars(
        select(bulletin)
        .where(bulletin.provider == provider)
        .order_by(bulletin.main_date, bulletin.publication_time)
    )
    return [
        (
            row.main_date,
            row.caaml['dangerRatings'][0].get('mainValue'),
            row.publication_time,
            row.source_id,
        )
        for row in rows
    ]


def stamps(session):
    """Return when each bulletin and day was written."""
    session.expire_all()
    return [
        sorted(session.scalars(select(model.updated_at)))
        for model in (AvalancheBulletin, AvalancheBulletinRegion)
    ]


def backfill(session, content, status=200):
    def fake_get(*args, **kwargs):
        if isinstance(content, Exception):
            raise content
        return answer(status, content)

    with patch(GET, side_effect=fake_get) as get:
        counts = backfill_norway_bulletins.backfill(
            session,
            since=date(2026, 12, 17),
            until=date(2026, 12, 20),
            regions=['NO-3011'],
            pause=0,
        )
    return counts, get


def as_answer(*days_):
    return json.dumps(list(days_)).encode()


def ratings_of(session):
    return [(day, rating) for day, rating, _, _ in bulletins(session)]


def test_backfill_replaces_the_placeholders(session):
    seed(session)
    d17, d18, d19 = norway_days()
    d20 = unrated(dated(d19, '2026-12-20'))
    content = as_answer(d17, d18, d19, d20)
    others = bulletins(session, 'meteofrance')
    older = bulletins(session)[0]
    counts, get = backfill(session, content)
    assert counts == {'removed': 2, 'regions': 1, 'bulletins': 2, 'failed': []}
    assert get.call_args.args == (NO_URL.format('3011') + '2026-12-17/2026-12-20',)
    assert days(session) == {
        date(2026, 12, 16): 1,
        date(2026, 12, 17): 1,
        DAY_18: 1,
    }
    assert ratings_of(session) == [
        (date(2026, 12, 16), 'low'),
        (date(2026, 12, 17), 'low'),
        (DAY_18, 'low'),
    ]
    assert {source for _, _, _, source in bulletins(session)} == {SOURCE}
    assert bulletins(session)[0] == older
    assert bulletins(session, 'meteofrance') == others
    # again: nothing changes
    before = stamps(session)
    counts, _ = backfill(session, content)
    assert counts['removed'] == 0
    assert stamps(session) == before


def test_backfill_keeps_a_stored_day_nve_no_longer_gives(session):
    seed(session)
    d17, _, _ = norway_days()
    counts, _ = backfill(session, as_answer(d17))
    assert counts['failed'] == []
    assert days(session)[DAY_18] == 1
    assert (DAY_18, 'low') in ratings_of(session)


def test_backfill_refills_a_pruned_day(session):
    _, d18, _ = norway_days()
    store.save(session, 'NO', 'en', [stored_placeholder(d18)])
    session.commit()
    assert days(session) == {DAY_18: None}
    counts, _ = backfill(session, as_answer(d18))
    assert counts == {'removed': 1, 'regions': 1, 'bulletins': 1, 'failed': []}
    assert days(session) == {DAY_18: 1}
    assert ratings_of(session) == [(DAY_18, 'low')]


@pytest.mark.parametrize(
    ('status', 'content'),
    [
        (500, b''),
        (200, requests.exceptions.ConnectionError('down')),
        (200, b'[]'),
        (200, as_answer(*(unrated(day) for day in norway_days()))),
    ],
    ids=['error', 'down', 'empty', 'placeholders'],
)
def test_backfill_failed_region(session, status, content):
    seed(session)
    real = [row for row in bulletins(session) if row[1] != 'no_snow']
    counts, _ = backfill(session, content, status)
    assert counts == {
        'removed': 2,
        'regions': 1,
        'bulletins': 0,
        'failed': ['NO-3011'],
    }
    # the placeholders are gone, the forecast they hid is back
    assert bulletins(session) == real
    assert days(session) == {date(2026, 12, 16): 1, DAY_18: 1}


def test_backfill_keeps_a_rated_bulletin_published_at_its_start(session):
    _, d18, _ = norway_days()
    bulletin = copy.deepcopy(norway([d18])[0])
    bulletin['publicationTime'] = bulletin['validTime']['startTime']
    store.save(session, 'NO', 'en', [bulletin])
    session.commit()
    stored = bulletins(session), days(session), stamps(session)
    counts, _ = backfill(session, b'[]')
    assert counts['removed'] == 0
    assert (bulletins(session), days(session), stamps(session)) == stored
    assert stored[1] == {DAY_18: 1}


def test_backfill_before_the_first_harvest(session):
    seed(session, source=None)
    d17, d18, _ = norway_days()
    counts, _ = backfill(session, as_answer(d17, d18))
    assert counts['failed'] == []
    assert days(session)[date(2026, 12, 17)] == 1
    assert {source for _, _, _, source in bulletins(session)} == {None}
