from datetime import date
from unittest import mock

import pytest

from c2corg_api.itinevert import search
from c2corg_api.models.area import Area
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.itinevert.test_search import (
    ORIGIN,
    FakeRedis,
    _navitia,
    streamed,
)
from c2corg_api.tests.views.test_reachable import POINT, add_route, add_waypoint

CHECK = ('GET', '/itinevert/check')
HUBS = ('GET', '/itinevert/hubs')
REACHABLE = ('GET', '/itinevert/reachable')
POSITION = {'lon': 5.7146, 'lat': 45.1914}


@pytest.fixture
def fakes():
    with (
        mock.patch.object(search, 'redis_client', return_value=FakeRedis()),
        mock.patch.object(search, 'navitia_get', side_effect=_navitia) as navitia,
        mock.patch.object(search, 'navitia_get_items', side_effect=streamed(navitia)),
        mock.patch.object(search, 'get_coverage', return_value='fr-se'),
        mock.patch.object(search, 'today_in_france', return_value=date(2026, 12, 2)),
        mock.patch('c2corg_api.web.itinevert.navitia_rate_limited', return_value=False),
        mock.patch.dict('os.environ', {'NAVITIA_API_KEY': 'contract-test-key'}),
    ):
        yield navitia


@pytest.fixture
def reachable_route(session):
    area = Area(area_type='range', locales=[DocumentLocale(lang='fr', title='A')])
    session.add(area)
    session.flush()
    waypoint = add_waypoint(session, area, 'access', 'Arret')
    stoparea = Stoparea(
        navitia_id='stop_area:1',
        stoparea_name='Arret',
        line='1',
        operator='Bus',
        geom=POINT,
    )
    session.add(stoparea)
    session.flush()
    session.add(
        WaypointStoparea(
            waypoint_id=waypoint.document_id,
            stoparea_id=stoparea.stoparea_id,
            distance=0.5,
        )
    )
    add_route(session, area, 'hiking', 'Boucle', waypoint)
    session.flush()
    return waypoint


@pytest.mark.usefixtures('fakes')
class TestItinevert:
    @contract(HUBS)
    def test_hubs(self, browser):
        response = browser.get(
            '/itinevert/hubs', params={**POSITION, 'date': '2026-12-05'}
        )
        check_snapshot('itinevert_hubs', response)
        assert response.json['hubs'][0]['id'] == ORIGIN

    @contract(HUBS)
    def test_hubs_invalid(self, browser):
        response = browser.get(
            '/itinevert/hubs', params={**POSITION, 'insee': 'x'}, status=400
        )
        check_snapshot('itinevert_invalid', response)

    @pytest.mark.usefixtures('reachable_route')
    @contract(REACHABLE)
    def test_reachable(self, browser):
        browser.get('/itinevert/hubs', params=POSITION)
        response = browser.get(
            '/itinevert/reachable',
            params={'origin': ORIGIN, 'date': '2026-12-05'},
        )
        check_snapshot('itinevert_reachable', response)
        assert len(response.json['routes']) == 1

    @contract(REACHABLE)
    def test_reachable_out_of_range(self, browser):
        browser.get('/itinevert/hubs', params=POSITION)
        response = browser.get(
            '/itinevert/reachable',
            params={'origin': ORIGIN, 'date': '2027-06-01'},
            status=400,
        )
        check_snapshot('itinevert_invalid', response)
        assert response.json['errors'][0]['description'] == 'date_out_of_range'

    @contract(CHECK)
    def test_check(self, browser, reachable_route):
        browser.get('/itinevert/hubs', params=POSITION)
        response = browser.get(
            '/itinevert/check',
            params={
                'origin': ORIGIN,
                'date': '2026-12-05',
                'waypoint': reachable_route.document_id,
            },
        )
        check_snapshot('itinevert_check', response)
        assert response.json['time_on_site'] > 0
