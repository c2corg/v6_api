from datetime import UTC, date, datetime

import pytest

from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.partner_outing import (
    PartnerOuting,
    PartnerOutingWaypoint,
    PartnerSource,
    PartnerTrack,
)
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests.contract import check_snapshot, contract

LISTING = ('GET', '/partner-outings')
SOURCES = ('GET', '/partner-outings/sources')
TRACK = ('GET', '/partner-outings/{id}/track')
ROUTES = ('GET', '/partner-routes')

DAY = date(2026, 11, 22)
# the position of the outings of the fixture (EPSG:3857)
BBOX = '0,0,1000,1000'


@pytest.fixture(autouse=True)
def rows(session, user_ids, monkeypatch):
    """A partner outing and a c2c outing, both in the default window."""
    monkeypatch.setattr(
        'c2corg_api.views.partner_outings.today', lambda: date(2026, 11, 24)
    )
    area = Area(
        area_type='range', locales=[DocumentLocale(lang='fr', title='Belledonne')]
    )
    session.add(area)
    session.flush()
    outing = Outing(
        activities=['skitouring'],
        date_start=DAY,
        date_end=DAY,
        ski_rating='3.2',
        elevation_max=2500,
        locales=[
            OutingLocale(
                lang='fr',
                title='Pointe du Grand Rocher',
                conditions='Neige **dure** le matin',
            )
        ],
        geometry=DocumentGeometry(geom='SRID=3857;POINT(100 100)'),
    )
    session.add(outing)
    session.flush()
    session.add(
        AreaAssociation(document_id=outing.document_id, area_id=area.document_id)
    )
    session.add(
        Association(
            parent_document_id=user_ids['contributor'],
            parent_document_type='u',
            child_document_id=outing.document_id,
            child_document_type='o',
        )
    )
    summit = Waypoint(
        waypoint_type='summit',
        elevation=3464,
        locales=[WaypointLocale(lang='fr', title="Pic de l'Etendard")],
    )
    session.add(summit)
    session.flush()
    partner = PartnerOuting(
        source='skitour',
        external_id='123456',
        url='https://skitour.fr/sorties/123456',
        title="Pic de l'Etendard",
        lang='fr',
        date=DAY,
        author='jdoe',
        region='Grandes Rousses',
        activities=['skitouring'],
        ski_rating_min='3.2',
        ski_rating_max='3.2',
        rating_raw='3.2',
        rating_system='c2c_ski',
        orientations=['N'],
        snow={'top_cm': 40},
        gpx_url='https://skitour.fr/sorties/123456.gpx',
        texts={'narrative': 'A partner narrative, never served'},
        routes=[{'id': '4213', 'title': "Pic de l'Etendard, Combe NE"}],
        elevation_max=3464,
        geom='SRID=3857;POINT(110 110)',
        geom_quality='summit',
        area_ids=[area.document_id],
    )
    session.add(partner)
    session.flush()
    session.add(
        PartnerOutingWaypoint(
            outing_id=partner.id,
            document_id=summit.document_id,
            role='summit',
            position=0,
            method='name',
        )
    )
    session.add(
        PartnerTrack(
            source='skitour',
            external_id='123456',
            gpx_url='https://skitour.fr/sorties/123456.gpx',
            status='ok',
            attempts=1,
            last_attempt_at=datetime(2026, 11, 24, 10, 15, tzinfo=UTC),
            fetched_at=datetime(2026, 11, 24, 10, 15, tzinfo=UTC),
            geom='SRID=3857;MULTILINESTRING((100 100, 120 130))',
            point_count=2,
        )
    )
    session.add(
        PartnerSource(
            source='skitour',
            status='ok',
            last_success_at=datetime(2026, 11, 24, 10, 15, tzinfo=UTC),
            last_run_at=datetime(2026, 11, 24, 10, 15, tzinfo=UTC),
            last_fetched=10,
            cursor={'secret': 'x'},  # nosec B105 (a fake cursor)
        )
    )
    session.flush()


class TestPartnerOutings:
    @contract(LISTING)
    def test_listing(self, browser):
        response = browser.get('/partner-outings')
        check_snapshot('partner_outings_listing', response)
        assert response.json['total'] == 2
        # the stored texts of a partner outing are never served
        assert 'never served' not in response.text
        assert all('texts' not in item for item in response.json['items'])

    @contract(LISTING)
    def test_listing_filtered(self, browser):
        response = browser.get(
            '/partner-outings',
            params={'sources': 'skitour', 'act': 'skitouring', 'limit': 1},
        )
        check_snapshot('partner_outings_listing_filtered', response)
        assert [i['id'] for i in response.json['items']] == ['skitour:123456']

    @contract(LISTING)
    def test_invalid_parameter(self, browser):
        response = browser.get('/partner-outings', params={'date': 'x'}, status=400)
        check_snapshot('partner_outings_invalid', response)
        assert response.json['errors'][0]['description'] == 'invalid date'

    @contract(LISTING)
    def test_head(self, browser):
        response = browser.request('HEAD', '/partner-outings')
        assert response.status_int == 200


class TestPartnerOutingsRelations:
    @contract(LISTING)
    def test_listing_for_a_route(self, browser, c2c_route):
        _summit, route = c2c_route
        response = browser.get(
            '/partner-outings', params={'for_route': route, 'pl': 'fr', 'bbox': BBOX}
        )
        check_snapshot('partner_outings_listing_for_route', response)
        assert [(i['source'], i['relation']) for i in response.json['items']] == [
            ('skitour', 'route'),
            ('c2c', 'nearby'),
        ]
        item = response.json['items'][0]
        assert item['match'] == {
            'document_id': route,
            'title': 'Combe NE',
            'score': 1.0,
        }

    @contract(LISTING)
    def test_listing_for_a_waypoint(self, browser, c2c_route):
        summit, _route = c2c_route
        response = browser.get(
            '/partner-outings', params={'for_waypoint': summit, 'bbox': BBOX}
        )
        check_snapshot('partner_outings_listing_for_waypoint', response)
        assert response.json['items'][0]['relation'] == 'summit'
        assert all('match' not in item for item in response.json['items'])

    @contract(LISTING)
    def test_both_references(self, browser):
        response = browser.get(
            '/partner-outings',
            params={'for_route': 1, 'for_waypoint': 2},
            status=400,
        )
        check_snapshot('partner_outings_invalid_references', response)
        assert response.json['errors'][0]['name'] == 'for_waypoint'

    @contract(LISTING)
    def test_without_a_reference_nothing_is_added(self, browser):
        response = browser.get('/partner-outings')
        assert all('relation' not in item for item in response.json['items'])
        assert all('match' not in item for item in response.json['items'])


class TestPartnerOutingsSources:
    @contract(SOURCES)
    def test_sources(self, browser):
        response = browser.get('/partner-outings/sources')
        check_snapshot('partner_outings_sources', response)
        assert 'cursor' not in response.text


class TestPartnerOutingTrack:
    @contract(TRACK)
    def test_track(self, browser):
        response = browser.get('/partner-outings/skitour:123456/track')
        check_snapshot('partner_outing_track', response)
        assert response.json['type'] == 'Feature'
        assert response.json['geometry']['type'] == 'MultiLineString'

    @contract(TRACK)
    def test_no_track(self, browser):
        response = browser.get('/partner-outings/skitour:999/track', status=404)
        check_snapshot('partner_outing_track_not_found', response)


@pytest.fixture
def c2c_route(session):
    """The c2c route of the topo of the partner outing, on its summit."""
    summit = session.query(Waypoint).one()
    route = Route(
        activities=['skitouring'],
        main_waypoint_id=summit.document_id,
        locales=[
            RouteLocale(lang='fr', title='Combe NE', title_prefix="Pic de l'Etendard")
        ],
    )
    session.add(route)
    session.flush()
    return summit.document_id, route.document_id


class TestPartnerRoutes:
    @contract(ROUTES)
    def test_routes_of_a_waypoint(self, browser, c2c_route):
        summit, route = c2c_route
        response = browser.get('/partner-routes', params={'w': summit})
        check_snapshot('partner_routes_waypoint', response)
        assert [i['id'] for i in response.json['items']] == ['skitour:4213']
        assert response.json['items'][0]['match']['document_id'] == route

    @contract(ROUTES)
    def test_required_parameter(self, browser):
        response = browser.get('/partner-routes', status=400)
        check_snapshot('partner_routes_invalid', response)
