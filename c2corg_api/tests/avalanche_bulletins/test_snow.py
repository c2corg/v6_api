"""The snow figures of the regions, from the bulletins (snow, store.save)."""

import copy
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from c2corg_api.avalanche_bulletins import snow, store
from c2corg_api.models.avalanche_bulletin import AvalancheRegionSnow
from c2corg_api.tests.avalanche_bulletins.test_store import bra
from c2corg_api.tests.avalanche_bulletins.test_weather import slf

# the publication of the BRA fixtures, and the day they are valid for
PUBLISHED = datetime(2026, 11, 21, 15, 21, tzinfo=UTC)
EARLIER = datetime(2026, 11, 20, 15, tzinfo=UTC)
LATER = datetime(2026, 11, 22, 15, tzinfo=UTC)
DAY = date(2026, 11, 22)


def meteofrance(massif=3):
    [bulletin] = bra(massif)
    published = datetime.fromisoformat(bulletin['publicationTime'])
    return bulletin['customData']['MeteoFrance'], published


def new_snow(amount, forecast=False):
    entry = {'elevation': 1800, 'min': amount, 'max': amount}
    return {DAY: {'new_snow': [entry], 'new_snow_forecast': forecast}}


def cover(depth, limit=900):
    levels = [{'elevation': 2000, 'north': depth, 'south': None}]
    return {DAY: {'depth': levels, 'limit_north': limit, 'limit_south': None}}


def stored(session, region_id='FR-03', day=DAY):
    session.expire_all()
    return session.scalar(
        select(AvalancheRegionSnow).where(
            AvalancheRegionSnow.region_id == region_id,
            AvalancheRegionSnow.day == day,
        )
    )


def amount(session):
    row = stored(session)
    return row.new_snow[0]['min'], row.new_snow_forecast


def test_meteofrance_days_of_publication():
    new, found = snow.from_meteofrance(*meteofrance())
    # the history, then the days of the bulletin, then its 2 forecast days
    assert sorted(new) == [date(2026, 11, d) for d in range(16, 24)]
    assert [new[d]['new_snow_forecast'] for d in sorted(new)] == [False] * 6 + [
        True
    ] * 2
    # the day of publication is observed
    assert new[date(2026, 11, 21)] == {
        'new_snow': [{'elevation': 1800, 'min': 25, 'max': 30}],
        'new_snow_forecast': False,
    }
    # the snow cover: 7 days up to the day of publication, no forecast
    assert sorted(found) == [date(2026, 11, d) for d in range(15, 22)]
    assert found[date(2026, 11, 21)] == {
        'depth': [
            {'elevation': 1500, 'north': 40, 'south': 40},
            {'elevation': 2000, 'north': 100, 'south': 100},
            {'elevation': 2500, 'north': 130, 'south': 120},
        ],
        'limit_north': 1300,
        'limit_south': 1300,
    }


def test_day_of_publication_is_that_of_paris():
    data = {
        'newSnow': {
            'elevation': 1800,
            'days': [{'date': '2026-11-22', 'min': 1, 'max': 2}],
        }
    }
    # 23:30 UTC the 21st is the 22nd in Paris: observed
    new, _ = snow.from_meteofrance(data, datetime(2026, 11, 21, 23, 30, tzinfo=UTC))
    assert new[DAY]['new_snow_forecast'] is False
    new, _ = snow.from_meteofrance(data, datetime(2026, 11, 21, 22, 30, tzinfo=UTC))
    assert new[DAY]['new_snow_forecast'] is True


def test_amended_the_next_morning_still_forecasts():
    data, _ = meteofrance()
    # published again the 22nd at 08:00, the history still ending the 21st
    new, _ = snow.from_meteofrance(data, datetime(2026, 11, 22, 7, tzinfo=UTC))
    assert new[DAY]['new_snow_forecast'] is True


def test_limit_of_zero_is_no_cover():
    _, found = snow.from_meteofrance(*meteofrance(7))
    bare = found[date(2026, 11, 15)]
    assert (bare['limit_north'], bare['limit_south']) == (None, None)
    # the depths of 0 are measures
    assert bare['depth'][0] == {'elevation': 1000, 'north': 0, 'south': 0}
    assert found[date(2026, 11, 16)]['limit_north'] == 1800


def test_missing_and_negative_figures():
    data = {
        'newSnow': {
            'elevation': 1800,
            'days': [
                {'date': '2026-11-19'},
                {'date': '2026-11-20', 'min': 5},
                {'date': '2026-11-21', 'min': -1, 'max': 4},
                {'date': '2026-11-22', 'min': 0, 'max': 0},
            ],
        },
        'snowCover': {
            'date': '2026-11-21',
            'limitNorth': -1,
            'levels': [
                {'elevation': 2500, 'north': 10, 'south': -1},
                {'elevation': 1500, 'south': 0},
                {'elevation': 2000},
            ],
        },
    }
    new, found = snow.from_meteofrance(data, PUBLISHED)
    # never 0 for a missing figure: the day without both has none
    assert sorted(new) == [DAY]
    assert found == {
        date(2026, 11, 21): {
            'depth': [
                {'elevation': 1500, 'north': None, 'south': 0},
                {'elevation': 2500, 'north': 10, 'south': None},
            ],
            'limit_north': None,
            'limit_south': None,
        }
    }
    assert snow.from_meteofrance(None, PUBLISHED) == ({}, {})
    assert snow.from_meteofrance(
        {'snowCover': {'date': '2026-11-21', 'limitNorth': 0, 'levels': []}},
        PUBLISHED,
    ) == ({}, {})


def test_slf_day_is_the_end_of_the_period():
    periods = [
        # 24 h ending at 23:00 UTC: the next day in Paris
        {
            'period': {'end': '2026-11-21T23:00:00.000Z'},
            'newSnow': [
                {'snowCm': 7.6, 'elevationM': 2500},
                {'snowCm': 0, 'elevationM': 1500},
                {'snowCm': None, 'elevationM': 3000},
            ],
        },
        {'period': {'end': '2026-11-20T16:00:00.000Z'}, 'newSnow': []},
    ]
    assert snow.from_weather(periods, datetime(2026, 11, 21, 7, tzinfo=UTC)) == {
        DAY: {
            'new_snow': [
                {'elevation': 1500, 'min': 0, 'max': 0},
                {'elevation': 2500, 'min': 8, 'max': 8},
            ],
            'new_snow_forecast': True,
        }
    }


@pytest.mark.parametrize(
    ('writes', 'expected'),
    [
        # observed over a forecast, even published before it
        ([(EARLIER, 5, False), (LATER, 20, True)], (5, False)),
        # the latest publication among two of a kind
        ([(EARLIER, 5, False), (LATER, 20, False)], (20, False)),
        ([(EARLIER, 5, True), (LATER, 20, True)], (20, True)),
    ],
)
def test_precedence_in_both_orders(session, writes, expected):
    for region, order in (('FR-03', writes), ('FR-06', writes[::-1])):
        for published, value, forecast in order:
            snow.save(session, [region], published, new_snow(value, forecast), {})
    for region in ('FR-03', 'FR-06'):
        row = stored(session, region)
        assert (row.new_snow[0]['min'], row.new_snow_forecast) == expected


def test_same_value_later_keeps_its_time(session):
    # written 3rd, the publication of 2nd must not win over the one of 3rd
    middle = datetime(2026, 11, 21, 12, tzinfo=UTC)
    snow.save(session, ['FR-03'], EARLIER, new_snow(5), {})
    first = stored(session).updated_at
    snow.save(session, ['FR-03'], LATER, new_snow(5), {})
    # the figures did not change: neither does the cache
    assert stored(session).updated_at == first
    snow.save(session, ['FR-03'], middle, new_snow(9), {})
    assert amount(session) == (5, False)


def test_correction_at_the_same_time(session):
    snow.save(session, ['FR-03'], PUBLISHED, new_snow(5), cover(40))
    before = stored(session).updated_at
    snow.save(session, ['FR-03'], PUBLISHED, new_snow(5), cover(40))
    assert stored(session).updated_at == before
    snow.save(session, ['FR-03'], PUBLISHED, new_snow(6), cover(50))
    row = stored(session)
    assert (row.new_snow[0]['min'], row.depth[0]['north']) == (6, 50)
    assert row.updated_at > before


def test_groups_are_independent(session):
    snow.save(session, ['FR-03'], LATER, new_snow(5), {})
    # an earlier publication fills the group the later one does not have
    snow.save(session, ['FR-03'], EARLIER, {}, cover(40))
    # a later one without the cover leaves it
    snow.save(session, ['FR-03'], datetime(2026, 11, 23, tzinfo=UTC), new_snow(7), {})
    row = stored(session)
    assert row.new_snow[0]['min'] == 7
    assert (row.depth[0]['north'], row.limit_north) == (40, 900)
    assert row.cover_publication_time == EARLIER
    # the latest publication of the cover wins, a null limit included
    snow.save(session, ['FR-03'], PUBLISHED, {}, cover(60, None))
    snow.save(session, ['FR-03'], EARLIER, {}, cover(10))
    row = stored(session)
    assert (row.depth[0]['north'], row.limit_north) == (60, None)


def test_saved_with_the_bulletin(session):
    store.save(session, 'meteofrance', 'fr', bra(3))
    row = stored(session, day=date(2026, 11, 21))
    assert row.region_keys == ['FR', 'FR-03']
    assert row.new_snow == [{'elevation': 1800, 'min': 25, 'max': 30}]
    assert row.new_snow_forecast is False
    assert row.limit_north == 1300
    assert row.new_snow_publication_time == PUBLISHED.replace(hour=15, minute=21)
    forecast = stored(session, day=date(2026, 11, 23))
    assert forecast.new_snow_forecast is True
    assert forecast.depth is None
    assert forecast.cover_publication_time is None


def test_saved_when_only_the_weather_changed(session):
    store.save(session, 'CH', 'fr', slf())
    day = date(2026, 11, 23)
    assert stored(session, 'CH-1227', day).new_snow == [
        {'elevation': 1500, 'min': 18, 'max': 18},
        {'elevation': 2500, 'min': 28, 'max': 28},
    ]
    corrected = copy.deepcopy(slf())
    for bulletin in corrected:
        for period in bulletin['customData']['CH']['weather']:
            for values in period['newSnow']:
                values['snowCm'] += 1
    # the CAAML is the same, without the weather
    assert store.save(session, 'CH', 'fr', corrected) is False
    assert [e['min'] for e in stored(session, 'CH-1227', day).new_snow] == [19, 29]
