"""The avalanche bulletins read from the database, where they are harvested."""

import copy
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from c2corg_api.avalanche_bulletins import caaml, meteofrance, pyavacore, store
from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.models import DBSession
from c2corg_api.models.avalanche_region import AvalancheRegion
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.contract.test_avalanche_bulletins import (  # noqa: F401
    BULLETIN,
    CAAML_GET,
    GET,
    answer,
    bra,
    json_answer,
    meteofrance_key,
    recorded_day,
)
from c2corg_api.tests.contract.test_avalanche_bulletins import (
    caaml as fixture,
)
from c2corg_api.web import avalanche_bulletins as views

# the database before `alembic upgrade head`: the tables are not there
MISSING_TABLE = ProgrammingError(
    'SELECT', {}, type('E', (Exception,), {'pgcode': '42P01'})()
)


def massif(number=3):
    return meteofrance.parse(bra(number), number)


def slf():
    return caaml.parse(fixture('CH_fr.json'), 'CH', 'fr')


def moved(bulletins, hours=0, main_date=None, rating=None):
    """Return the bulletins published later, maybe for another day."""
    bulletins = copy.deepcopy(bulletins)
    for b in bulletins:
        published = datetime.fromisoformat(b['publicationTime'])
        b['publicationTime'] = (published + timedelta(hours=hours)).isoformat()
        if main_date:
            b['customData']['ALBINA']['mainDate'] = main_date
            b['validTime'] = {
                name: (
                    datetime.fromisoformat(time) + timedelta(hours=hours)
                ).isoformat()
                for name, time in b['validTime'].items()
            }
        if rating:
            b['dangerRatings'] = [{'mainValue': rating}]
    return bulletins


def norway():
    return pyavacore.bulletins(
        pyavacore.FEEDS['NO'], 'NO-3011', fixture('NO-3011.json')
    )


@pytest.mark.usefixtures('client')
class TestLatestStored:
    @contract(BULLETIN)
    def test_norway_from_the_database(self, browser, session, monkeypatch):
        monkeypatch.setattr(
            'c2corg_api.avalanche_bulletins.regions._now',
            lambda: datetime(2026, 12, 17, 12, tzinfo=CET),
        )
        store.save(session, 'NO', 'en', norway())
        session.flush()
        with patch(CAAML_GET) as get:
            response = browser.get('/avalanche/bulletins?region=NO-3011')
            day = browser.get('/avalanche/bulletins?region=NO-3011&date=2026-12-17')
        get.assert_not_called()
        [bulletin] = response.json['bulletins']
        assert bulletin['regions'] == [{'regionID': 'NO-3011'}]
        assert bulletin['customData']['ALBINA']['mainDate'] == '2026-12-18'
        assert day.json['bulletins'][0]['validTime']['startTime'].startswith(
            '2026-12-17'
        )

    @contract(BULLETIN)
    def test_from_the_database(self, browser, session):
        store.save(session, 'meteofrance', 'fr', massif())
        session.flush()
        with patch(GET) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_not_called()
        # the same answer as fetched on demand
        check_snapshot('avalanche_bulletin', response)
        assert response.json == {'bulletins': massif()}

    @contract(BULLETIN)
    def test_caaml_from_the_database(self, browser, session):
        store.save(session, 'CH', 'fr', slf())
        session.flush()
        with patch(CAAML_GET) as get:
            response = browser.get(
                '/avalanche/bulletins', params={'region': 'CH-1112', 'lang': 'fr'}
            )
            # a region holding others
            both = browser.get('/avalanche/bulletins?region=CH')
        get.assert_not_called()
        check_snapshot('avalanche_bulletin_caaml', response)
        [bulletin] = response.json['bulletins']
        assert bulletin['regions'][0]['regionID'] == 'CH-1112'
        assert len(both.json['bulletins']) == 2

    @contract(BULLETIN)
    def test_new_publication_shown_at_once(self, browser, session):
        store.save(session, 'meteofrance', 'fr', massif())
        session.flush()
        browser.get('/avalanche/bulletins?region=FR-03')
        store.save(session, 'meteofrance', 'fr', moved(massif(), 1, rating='low'))
        session.flush()
        response = browser.get('/avalanche/bulletins?region=FR-03')
        [bulletin] = response.json['bulletins']
        assert bulletin['dangerRatings'] == [{'mainValue': 'low'}]

    @contract(BULLETIN)
    def test_fetched_when_not_stored(self, browser, session):
        # another massif stored only
        store.save(session, 'meteofrance', 'fr', massif(6))
        session.flush()
        with patch(GET, return_value=answer(200, bra(3))) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()
        assert response.json['bulletins'][0]['regions'][0]['regionID'] == 'FR-03'

    @contract(BULLETIN)
    def test_fetched_when_stale(self, browser, session):
        # the last one of the season before
        store.save(
            session, 'meteofrance', 'fr', moved(massif(), -24 * 200, '2026-05-06')
        )
        session.flush()
        with patch(GET, return_value=answer(404)) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()
        assert response.json == {'bulletins': []}

    @contract(BULLETIN)
    def test_fetched_when_no_longer_valid(self, browser, session, monkeypatch):
        store.save(session, 'meteofrance', 'fr', massif())
        session.flush()
        # after the end of its validity (18:00), the next one not harvested yet
        monkeypatch.setattr(
            'c2corg_api.avalanche_bulletins.regions._now',
            lambda: datetime(2026, 11, 22, 18, 30, tzinfo=CET),
        )
        with patch(GET, return_value=answer(200, bra(3))) as get:
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()
        # still within the staleness of the on-demand fetch
        assert len(response.json['bulletins']) == 1

    @contract(BULLETIN)
    def test_no_session_while_fetching(self, browser):
        def fetch(*args, **kwargs):
            # the connection went back to the pool
            assert not DBSession.registry.has()
            return answer(200, bra(3))

        with patch(GET, side_effect=fetch) as get:
            browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()

    @contract(BULLETIN)
    def test_fetched_when_the_database_fails(self, browser):
        failure = OperationalError('SELECT', {}, Exception('down'))
        with (
            patch.object(store, 'latest_day', side_effect=failure),
            patch(GET, return_value=answer(200, bra(3))) as get,
        ):
            response = browser.get('/avalanche/bulletins?region=FR-03')
        get.assert_called_once()
        assert len(response.json['bulletins']) == 1


@pytest.mark.usefixtures('client')
class TestDay:
    @contract(BULLETIN)
    def test_bulletins_of_a_day(self, browser, session):
        store.save(session, 'CH', 'fr', slf())
        store.save(session, 'CH', 'fr', moved(slf(), -24, '2026-11-21', 'high'))
        session.flush()
        response = browser.get('/avalanche/bulletins?region=CH-1112&date=2026-11-22')
        check_snapshot('avalanche_bulletin_day', response)
        [bulletin] = response.json['bulletins']
        assert bulletin['customData']['ALBINA']['mainDate'] == '2026-11-22'
        # the day of the recorded bulletins is not over
        assert response.headers['Cache-Control'] == 'public, max-age=300'
        # the day before is
        before = browser.get(
            '/avalanche/bulletins',
            params={'region': 'CH', 'date': '2026-11-21', 'lang': 'de'},
        )
        assert [b['dangerRatings'] for b in before.json['bulletins']] == [
            [{'mainValue': 'high'}],
            [{'mainValue': 'high'}],
        ]
        assert 'immutable' in before.headers['Cache-Control']

    @contract(BULLETIN)
    def test_nothing_stored(self, browser, session):
        store.save(session, 'CH', 'fr', slf())
        session.flush()
        response = browser.get('/avalanche/bulletins?region=CH-1112&date=2026-11-20')
        check_snapshot('avalanche_bulletin_nothing', response)
        assert response.json == {'bulletins': []}
        # the day is over, but may be harvested later: not immutable
        assert response.headers['Cache-Control'] == 'public, max-age=300'
        # a region without an on-demand fetch, and one without any service
        for region in ('NO-3011', 'IT-25-SO-LI'):
            response = browser.get(
                '/avalanche/bulletins', params={'region': region, 'date': '2026-11-22'}
            )
            assert response.json == {'bulletins': []}

    @contract(BULLETIN)
    def test_corrected_day_over(self, browser, session):
        day_before = moved(slf(), -24, '2026-11-21')
        store.save(session, 'CH', 'fr', day_before)
        session.flush()
        url = '/avalanche/bulletins?region=CH-1112&date=2026-11-21'
        assert 'immutable' in browser.get(url).headers['Cache-Control']
        # corrected without a new publication time
        corrected = copy.deepcopy(day_before)
        for b in corrected:
            b['dangerRatings'] = [{'mainValue': 'low'}]
        store.save(session, 'CH', 'fr', corrected)
        session.flush()
        [bulletin] = browser.get(url).json['bulletins']
        assert bulletin['dangerRatings'] == [{'mainValue': 'low'}]

    @contract(BULLETIN)
    def test_tables_missing(self, browser):
        with patch.object(views, 'day_bulletins', side_effect=MISSING_TABLE):
            response = browser.get(
                '/avalanche/bulletins?region=FR-03&date=2026-11-22', status=503
            )
        check_snapshot('avalanche_bulletin_not_stored', response)
        assert response.json['status'] == 'error'

    @contract(BULLETIN)
    def test_region_of_a_polygon_only(self, browser, session):
        # neither in the registry: its polygon makes it known
        url = '/avalanche/bulletins?region=XX-01&date=2026-11-22'
        browser.get(url, status=404)
        square = 'SRID=3857;MULTIPOLYGON(((0 0,1 0,1 1,0 0)))'
        session.add(
            AvalancheRegion(
                region_id='XX-01-02',
                country='XX',
                source='XX',
                geom=square,
                geom_simplified=square,
                end_date=date(2020, 1, 1),
            )
        )
        session.flush()
        # retired, and held by the one asked
        assert browser.get(url).json == {'bulletins': []}
