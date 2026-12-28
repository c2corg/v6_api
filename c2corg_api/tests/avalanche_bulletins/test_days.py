"""The trend of the danger, and the days read from the database (days)."""

import copy
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from c2corg_api.avalanche_bulletins import days, snow, store
from c2corg_api.models.avalanche_bulletin import AvalancheBulletinRegion
from c2corg_api.tests.avalanche_bulletins.test_store import DAY, bra, slf, synthetic

BOTH = (days.DANGER, days.SNOW)


def trends(session, region_id):
    session.expire_all()
    rows = session.scalars(
        select(AvalancheBulletinRegion)
        .where(AvalancheBulletinRegion.region_id == region_id)
        .order_by(AvalancheBulletinRegion.main_date)
    )
    return [row.trend for row in rows]


@pytest.mark.parametrize(
    ('tendency', 'expected'),
    [
        # the list of CAAML: the first type of it
        ([{'tendencyType': 'increasing'}], 'increasing'),
        ([{'highlights': 'x'}, {'tendencyType': 'steady'}], 'steady'),
        ([{'tendencyType': 'decreasing'}, {'tendencyType': 'steady'}], 'decreasing'),
        # an object (Slovakia)
        ({'tendencyType': 'steady'}, 'steady'),
        # null (Norway), an empty object (ICGC), an empty list
        (None, None),
        ([{}], None),
        ([], None),
        ([{'tendencyType': 'unknown'}], None),
    ],
)
def test_day_trend(tendency, expected):
    assert store.day_trend(tendency, DAY, DAY) == expected


def test_trend_of_the_last_day_only(session):
    # valid for three days: the trend is the one after the third
    [bulletin] = synthetic(
        'XX-01',
        '2026-12-07T17:00:00+01:00',
        '2026-12-11T12:00:00+01:00',
        '2026-12-10',
        'considerable',
        '2026-12-07T17:00:00+01:00',
    )
    bulletin['tendency'] = [{'tendencyType': 'increasing'}]
    store.save(session, 'icgc', 'en', [bulletin])
    assert trends(session, 'XX-01') == [None, None, 'increasing']


def test_trend_corrected_and_restored(session):
    store.save(session, 'meteofrance', 'fr', bra(3))
    assert trends(session, 'FR-03') == ['steady']
    # an update of the publication, changing the trend only
    [changed] = bra(3)
    changed['tendency'][0]['tendencyType'] = 'increasing'
    store.save(session, 'meteofrance', 'fr', [changed])
    assert trends(session, 'FR-03') == ['increasing']
    # a later publication, then corrected to another region: the earlier
    # one gives the day back, its trend with it
    [later] = copy.deepcopy(bra(3))
    later['publicationTime'] = '2026-11-22T08:00:00+01:00'
    later['tendency'] = []
    store.save(session, 'meteofrance', 'fr', [later])
    assert trends(session, 'FR-03') == [None]
    later['regions'] = [{'regionID': 'FR-06'}]
    store.save(session, 'meteofrance', 'fr', [later])
    assert trends(session, 'FR-03') == ['increasing']


@pytest.mark.usefixtures('client')
def test_period(session):
    store.save(session, 'meteofrance', 'fr', bra(3))
    store.save(session, 'CH', 'fr', slf())
    found = days.period(
        session, date(2026, 11, 21), date(2026, 11, 23), (), include=BOTH
    )
    # by date then region, a row for either
    assert [(row['date'], row['region']) for row in found] == [
        ('2026-11-21', 'FR-03'),
        ('2026-11-22', 'CH-1112'),
        ('2026-11-22', 'CH-1113'),
        ('2026-11-22', 'FR-03'),
        ('2026-11-23', 'FR-03'),
    ]
    past, ch, _, today, ahead = found
    assert past['danger'] is None and past['snow']['limit'] == {
        'north': 1300,
        'south': 1300,
    }
    assert ch['snow'] is None and ch['danger']['max'] == 3
    assert today['danger']['max'] == 4 and today['danger']['trend'] == 'steady'
    assert today['snow'] == {
        'new': [{'elevation': 1800, 'min': 5, 'max': 10, 'forecast': True}],
        'depth': [],
        'limit': None,
    }
    assert ahead['danger'] is None
    # one of the two only: no key for the other, no row without it
    danger = days.period(session, date(2026, 11, 21), date(2026, 11, 23))
    assert [row['date'] for row in danger] == ['2026-11-22'] * 3
    assert all('snow' not in row for row in danger)
    # regions, and regions holding some
    found = days.period(session, DAY, DAY, ('CH', 'FR-99'))
    assert [row['region'] for row in found] == ['CH-1112', 'CH-1113']


@pytest.mark.usefixtures('client')
def test_latest_newest_current_day(session):
    store.save(session, 'meteofrance', 'fr', bra(3))
    now = datetime(2026, 11, 22, 12, tzinfo=UTC)
    [found] = days.latest(session, (), now)
    assert (found['region'], found['date'], found['danger']['max']) == (
        'FR-03',
        '2026-11-22',
        4,
    )
    # over (valid until the 22nd at 18:00) but less than 2 days ago
    [found] = days.latest(session, (), now + timedelta(days=1))
    assert datetime.fromisoformat(found['danger']['validEnd']) < now + timedelta(days=1)
    assert days.latest(session, (), now + timedelta(days=3)) == []
    assert days.latest(session, ('CH',), now) == []


@pytest.mark.usefixtures('client')
def test_changes_are_read_at_once(session):
    store.save(session, 'meteofrance', 'fr', bra(3))
    period = (date(2026, 11, 20), date(2026, 11, 22))
    assert len(days.period(session, *period, include=BOTH)) == 3
    published = datetime(2026, 11, 23, tzinfo=UTC)
    entry = {'elevation': 1800, 'min': 99, 'max': 99}
    snow.save(
        session,
        ['FR-03'],
        published,
        {period[0]: {'new_snow': [entry], 'new_snow_forecast': False}},
        {},
    )
    first = days.period(session, *period, include=BOTH)[0]
    assert first['snow']['new'][0]['max'] == 99
