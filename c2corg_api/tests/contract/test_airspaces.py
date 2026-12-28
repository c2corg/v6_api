"""The airspaces (GET /airspaces, /airspaces/tiles/{z}/{x}/{y}.mvt, c2c_ui#5359)."""

import hashlib

import pytest

from c2corg_api.airspaces.openaip import OpenAipAirspacesHarvester
from c2corg_api.tests.airspaces.test_openaip import airspace, payload
from c2corg_api.tests.contract import check_snapshot, contract

AIRSPACES = ('GET', '/airspaces')
TILE = ('GET', '/airspaces/tiles/{z}/{x}/{y}.mvt')
# the tile of zoom 10 over Annecy, where the test airspace is
ANNECY = '/airspaces/tiles/10/529/364.mvt'
MEDIA_TYPE = 'application/vnd.mapbox-vector-tile'


# a box around Annecy (WGS84), and a polygon inside it whose coordinates are
# not round: they stay floats in the answer, rounded to 5 decimals
AROUND_ANNECY = '6,45.5,7,46.5'
RING = [[6.05, 45.85], [6.25, 45.85], [6.25, 45.95], [6.05, 45.95], [6.05, 45.85]]
POLYGON = {'type': 'Polygon', 'coordinates': [RING]}


def store(session):
    OpenAipAirspacesHarvester().store(session, 'FR', payload(airspace()))
    session.flush()


def store_polygon(session, country='FR'):
    item = airspace(geometry=POLYGON)
    OpenAipAirspacesHarvester().store(session, country, payload(item))
    session.flush()


@pytest.mark.usefixtures('client')
class TestAirspaces:
    @contract(AIRSPACES)
    def test_airspaces(self, browser, session):
        store_polygon(session)
        response = browser.get('/airspaces', params={'bbox': AROUND_ANNECY})
        check_snapshot('airspaces', response)
        assert response.headers['Cache-Control'] == 'public, max-age=86400'
        [feature] = response.json['features']
        assert feature['id'] == 'ctr-annecy'
        assert feature['geometry'] == {
            'type': 'MultiPolygon',
            'coordinates': [[RING]],
        }
        # the limits as openAIP gives them: from the ground to 4500 ft AMSL
        assert feature['properties'] == {
            'openaip_id': 'ctr-annecy',
            'name': 'ANNECY CTR',
            'type': 4,
            'icao_class': 3,
            'lower_value': 0,
            'lower_unit': 1,
            'lower_datum': 0,
            'upper_value': 4500,
            'upper_unit': 1,
            'upper_datum': 1,
        }

    @contract(AIRSPACES)
    def test_an_airspace_of_two_countries_once(self, browser, session):
        store_polygon(session, 'FR')
        store_polygon(session, 'CH')
        response = browser.get('/airspaces', params={'bbox': AROUND_ANNECY})
        assert [f['id'] for f in response.json['features']] == ['ctr-annecy']

    @contract(AIRSPACES)
    def test_none_outside_the_box(self, browser, session):
        store_polygon(session)
        response = browser.get('/airspaces', params={'bbox': '0,40,1,41'})
        assert response.json == {'type': 'FeatureCollection', 'features': []}

    @contract(AIRSPACES)
    @pytest.mark.parametrize(
        'bbox',
        [
            '6,45,7',
            '6,45,7,a',
            '7,45,6,46',
            '6,45,7,nan',
            '6,95,7,96',
            # wider or higher than 3 degrees: a country, which the tiles draw
            '5,45,9,46',
            '6,44,7,48',
        ],
    )
    def test_invalid_bbox(self, browser, bbox):
        response = browser.get('/airspaces', params={'bbox': bbox}, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', 'bbox')

    @contract(AIRSPACES)
    @pytest.mark.parametrize('bbox', ['6,45,9,46', '5.3,45,8.3,46', '6,43,7,46'])
    def test_three_degrees(self, browser, session, bbox):
        # 8.3 - 5.3 is 3.000000000000001: still three degrees
        store_polygon(session)
        response = browser.get('/airspaces', params={'bbox': bbox})
        assert [f['id'] for f in response.json['features']] == ['ctr-annecy']

    @contract(AIRSPACES)
    def test_bbox_is_required(self, browser):
        browser.get('/airspaces', status=422)

    @contract(AIRSPACES)
    def test_conditional_get(self, browser, session):
        store_polygon(session)
        params = {'bbox': AROUND_ANNECY}
        etag = browser.get('/airspaces', params=params).headers['ETag']
        again = browser.get(
            '/airspaces', params=params, headers={'If-None-Match': etag}, status=304
        )
        assert again.headers['ETag'] == etag
        # the tag of the airspaces answered: another box over the same ones has
        # it too, other airspaces another one
        other = browser.get('/airspaces', params={'bbox': '6,45.5,7,46.4'})
        assert other.headers['ETag'] == etag
        empty = browser.get('/airspaces', params={'bbox': '0,40,1,41'})
        assert empty.headers['ETag'] != etag
        OpenAipAirspacesHarvester().store(
            session, 'FR', payload(airspace(name='ANNECY CTR 2', geometry=POLYGON))
        )
        session.flush()
        assert browser.get('/airspaces', params=params).headers['ETag'] != etag


@pytest.mark.usefixtures('client')
class TestAirspaceTiles:
    @contract(TILE)
    def test_tile(self, browser, session):
        store(session)
        response = browser.get(ANNECY)
        check_snapshot('airspace_tile', response)
        assert response.content_type == MEDIA_TYPE
        assert b'ANNECY CTR' in response.body
        assert response.headers['Cache-Control'] == 'public, max-age=86400'
        # the tag of the bytes answered
        digest = hashlib.sha256(response.body).hexdigest()[:32]
        assert response.headers['ETag'] == f'"{digest}"'

    @contract(TILE)
    def test_empty_tile(self, browser, session):
        store(session)
        # far from the airspace, and under the minimum zoom
        for path in ('/airspaces/tiles/10/0/0.mvt', '/airspaces/tiles/2/2/1.mvt'):
            response = browser.get(path)
            assert b'ANNECY CTR' not in response.body

    @contract(TILE)
    @pytest.mark.parametrize(
        ('path', 'name'),
        [
            ('/airspaces/tiles/3/8/0.mvt', 'x'),
            ('/airspaces/tiles/3/0/8.mvt', 'y'),
        ],
    )
    def test_outside_the_zoom_level(self, browser, path, name):
        response = browser.get(path, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('path', name)

    @contract(TILE)
    @pytest.mark.parametrize(
        'path',
        [
            '/airspaces/tiles/13/0/0.mvt',
            '/airspaces/tiles/a/0/0.mvt',
            '/airspaces/tiles/3/-1/0.mvt',
        ],
    )
    def test_invalid_params(self, browser, path):
        browser.get(path, status=422)

    @contract(TILE)
    def test_conditional_get(self, browser, session):
        store(session)
        etag = browser.get(ANNECY).headers['ETag']
        again = browser.get(ANNECY, headers={'If-None-Match': etag}, status=304)
        assert again.headers['ETag'] == etag
        # another version of the airspaces: another tag
        OpenAipAirspacesHarvester().store(
            session, 'FR', payload(airspace(name='ANNECY CTR 2'))
        )
        session.flush()
        assert browser.get(ANNECY).headers['ETag'] != etag
