"""The danger and the snow of the regions by day (GET /avalanche/days)."""

from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from c2corg_api.avalanche_bulletins import days, snow, store
from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.contract.test_avalanche_bulletins_stored import (
    MISSING_TABLE,
    massif,
    moved,
    norway,
    slf,
)

DAYS = ('GET', '/avalanche/days')

OVER = 'immutable'


@pytest.fixture(autouse=True)
def now(monkeypatch):
    """Set the time of the requests, by default on the day of the fixtures."""

    def set_now(value):
        monkeypatch.setattr('c2corg_api.web.avalanche_days._now', lambda: value)

    set_now(datetime(2026, 11, 22, 12, tzinfo=CET))
    return set_now


def found(browser, **params):
    return browser.get('/avalanche/days', params=params).json['days']


def keys(rows):
    return [(row['date'], row['region']) for row in rows]


@pytest.fixture
def stored(client, session):
    store.save(session, 'meteofrance', 'fr', massif())
    store.save(session, 'CH', 'fr', slf())
    store.save(session, 'CH', 'fr', moved(slf(), -24, '2026-11-21', 'high'))
    session.flush()


@pytest.mark.usefixtures('stored')
class TestAvalancheDays:
    @contract(DAYS)
    def test_latest(self, browser):
        response = browser.get('/avalanche/days')
        check_snapshot('avalanche_days_latest', response)
        assert response.headers['Cache-Control'] == 'public, max-age=300'
        rows = response.json['days']
        assert keys(rows) == [
            ('2026-11-22', 'CH-1112'),
            ('2026-11-22', 'CH-1113'),
            ('2026-11-22', 'FR-03'),
        ]
        # danger only, and no key for the snow
        assert all('snow' not in row for row in rows)
        fr = rows[2]['danger']
        assert (fr['max'], fr['low'], fr['high'], fr['elevationBound']) == (
            4,
            3,
            4,
            '2200',
        )
        assert fr['trend'] == 'steady'
        assert fr['validEnd'] == '2026-11-22T17:00:00+00:00'
        assert fr['groupId'] is not None
        assert rows == found(browser, date='latest', include='danger')

    @contract(DAYS)
    def test_latest_row_that_is_over(self, browser, now):
        now(datetime(2026, 11, 23, 12, tzinfo=CET))
        rows = found(browser, regions='FR-03')
        assert keys(rows) == [('2026-11-22', 'FR-03')]
        end = datetime.fromisoformat(rows[0]['danger']['validEnd'])
        assert end < datetime(2026, 11, 23, 12, tzinfo=CET)

    @contract(DAYS)
    def test_latest_stale_left_out(self, browser, now):
        # within the recent window, but over for more than 2 days
        now(datetime(2026, 11, 25, 12, tzinfo=CET))
        assert found(browser) == []

    @contract(DAYS)
    def test_latest_of_norway_without_rating(self, browser, session, now):
        now(datetime(2026, 12, 17, 12, tzinfo=CET))
        bulletins = norway()
        for bulletin in bulletins:
            bulletin['dangerRatings'] = [{'mainValue': 'no_snow'}]
        store.save(session, 'NO', 'en', bulletins)
        session.flush()
        [row] = found(browser)
        assert (row['region'], row['danger']['max'], row['danger']['trend']) == (
            'NO-3011',
            None,
            None,
        )

    @contract(DAYS)
    def test_a_day_and_a_period(self, browser):
        response = browser.get(
            '/avalanche/days',
            params={
                'from': '2026-11-20',
                'to': '2026-11-23',
                'include': 'snow,danger',
            },
        )
        check_snapshot('avalanche_days', response)
        rows = response.json['days']
        assert keys(rows)[-1] == ('2026-11-23', 'FR-03')
        by_key = {(row['date'], row['region']): row for row in rows}
        # asked for both: both keys, null without
        ch = by_key['2026-11-21', 'CH-1112']
        assert ch['snow'] is None and ch['danger']['max'] == 4
        fr = by_key['2026-11-20', 'FR-03']
        assert fr['danger'] is None
        assert fr['snow']['new'] == [
            {'elevation': 1800, 'min': 30, 'max': 40, 'forecast': False}
        ]
        assert fr['snow']['limit'] == {'north': 1300, 'south': 1300}
        # a day is the period of that day, a past one not immutable either
        response = browser.get('/avalanche/days', params={'date': '2026-11-21'})
        assert keys(response.json['days']) == [
            ('2026-11-21', 'CH-1112'),
            ('2026-11-21', 'CH-1113'),
        ]
        assert response.headers['Cache-Control'] == 'public, max-age=300'
        assert OVER not in response.headers['Cache-Control']

    @contract(DAYS)
    def test_snow_only(self, browser):
        rows = found(browser, date='2026-11-21', include='snow')
        assert keys(rows) == [('2026-11-21', 'FR-03')]
        assert set(rows[0]) == {'region', 'date', 'snow'}
        assert len(rows[0]['snow']['depth']) == 3

    @contract(DAYS)
    def test_regions(self, browser):
        params = {'from': '2026-11-22', 'to': '2026-11-22'}
        assert keys(found(browser, **params, regions='CH')) == [
            ('2026-11-22', 'CH-1112'),
            ('2026-11-22', 'CH-1113'),
        ]
        assert len(found(browser, **params, regions='FR-03,CH-1113,FR-03')) == 2
        # well formed, unknown: no row
        assert found(browser, **params, regions='XX-99') == []
        # 14 days for all, a year with regions
        assert found(browser, **{'from': '2026-11-10', 'to': '2026-11-23'})
        assert found(
            browser, **{'from': '2025-11-23', 'to': '2026-11-23'}, regions='CH'
        )

    @contract(DAYS)
    def test_to_come(self, browser):
        rows = found(browser, **{'from': '2026-11-23', 'to': '2026-11-30'})
        assert rows == []
        [row] = found(browser, date='2026-11-23', include='snow')
        assert row['snow']['new'][0]['forecast'] is True

    @contract(DAYS)
    def test_cached_and_corrected(self, browser, session):
        params = {'date': '2026-11-21', 'include': 'danger,snow', 'regions': 'FR-03'}
        [row] = found(browser, **params)
        assert row['danger'] is None
        # the day before, harvested late: a key of its own, no stale answer
        store.save(session, 'meteofrance', 'fr', moved(massif(), -24, '2026-11-21'))
        session.flush()
        [row] = found(browser, **params)
        assert row['danger']['max'] == 4
        # corrected at the same time
        corrected = moved(massif(), -24, '2026-11-21', 'low')
        store.save(session, 'meteofrance', 'fr', corrected)
        session.flush()
        [row] = found(browser, **params)
        assert row['danger']['max'] == 1
        snow.save(
            session,
            ['FR-03'],
            datetime(2026, 11, 30, tzinfo=CET),
            {},
            {
                datetime(2026, 11, 21).date(): {
                    'depth': [],
                    'limit_north': 500,
                    'limit_south': None,
                }
            },
        )
        session.flush()
        [row] = found(browser, **params)
        assert row['snow']['limit'] == {'north': 500, 'south': None}
        assert row['snow']['depth'] == []

    @contract(DAYS)
    def test_queries_do_not_grow(self, browser, session, db_connection):
        statements = []

        def count(conn, cursor, statement, *args):
            if 'avalanche' in statement:
                statements.append(statement)

        event.listen(db_connection, 'before_cursor_execute', count)
        params = {'from': '2026-11-20', 'to': '2026-11-23', 'include': 'danger,snow'}
        found(browser, **params)
        # for each of the two: the version and the rows
        assert len(statements) == 4
        statements.clear()
        # from the cache: the versions only
        found(browser, **params)
        assert len(statements) == 2
        event.remove(db_connection, 'before_cursor_execute', count)

    @contract(DAYS)
    @pytest.mark.parametrize(
        ('params', 'name'),
        [
            ({'date': '2026-02-30'}, 'date'),
            ({'date': 'today'}, 'date'),
            ({'date': '2026-11-22', 'from': '2026-11-22', 'to': '2026-11-22'}, 'date'),
            ({'date': 'latest', 'to': '2026-11-22'}, 'date'),
            ({'from': '2026-11-22'}, 'to'),
            ({'to': '2026-11-22'}, 'from'),
            ({'from': '2026-W47', 'to': '2026-11-22'}, 'from'),
            ({'from': '2026-11-22', 'to': 'latest'}, 'to'),
            ({'from': '2026-11-22', 'to': '2026-11-21'}, 'from'),
            ({'from': '2026-11-09', 'to': '2026-11-23'}, 'from'),
            ({'from': '2025-11-22', 'to': '2026-11-23', 'regions': 'CH'}, 'from'),
            ({'regions': 'ch'}, 'regions'),
            ({'regions': 'CH,,FR-03/'}, 'regions'),
            ({'regions': ','.join(f'FR-{i}' for i in range(21))}, 'regions'),
            ({'include': 'weather'}, 'include'),
            ({'include': 'snow'}, 'include'),
            ({'include': 'danger,snow', 'date': 'latest'}, 'include'),
        ],
    )
    def test_invalid_parameters(self, browser, params, name):
        response = browser.get('/avalanche/days', params=params, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', name)

    @contract(DAYS)
    def test_twenty_regions(self, browser):
        found(browser, regions=','.join(f'FR-{i:02d}' for i in range(20)))

    @contract(DAYS)
    def test_head(self, browser):
        response = browser.request('HEAD', '/avalanche/days')
        assert response.status_int == 200


@pytest.mark.usefixtures('client')
class TestAvalancheDaysUnavailable:
    @contract(DAYS)
    def test_empty_database(self, browser):
        assert found(browser) == []

    @contract(DAYS)
    @pytest.mark.parametrize(
        'failure', [MISSING_TABLE, OperationalError('SELECT', {}, Exception('down'))]
    )
    def test_database_fails(self, browser, failure):
        with patch.object(days, 'latest', side_effect=failure):
            response = browser.get('/avalanche/days', status=503)
        check_snapshot('avalanche_days_unavailable', response)
        with patch.object(days, 'period', side_effect=failure):
            browser.get('/avalanche/days?date=2026-11-22', status=503)
