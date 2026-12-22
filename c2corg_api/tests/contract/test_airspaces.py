"""The airspace tiles (GET /airspaces/tiles/{z}/{x}/{y}.mvt, c2c_ui#5359)."""

import hashlib

import pytest

from c2corg_api.airspaces.openaip import OpenAipAirspacesHarvester
from c2corg_api.tests.airspaces.test_openaip import airspace, payload
from c2corg_api.tests.contract import check_snapshot, contract

TILE = ('GET', '/airspaces/tiles/{z}/{x}/{y}.mvt')
# the tile of zoom 10 over Annecy, where the test airspace is
ANNECY = '/airspaces/tiles/10/529/364.mvt'
MEDIA_TYPE = 'application/vnd.mapbox-vector-tile'


def store(session):
    OpenAipAirspacesHarvester().store(session, 'FR', payload(airspace()))
    session.flush()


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
