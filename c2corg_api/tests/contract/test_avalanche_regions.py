"""The avalanche regions endpoint (GET /avalanche-regions, c2corg/v6_api#2684)."""

import json
from datetime import date

import pytest

from c2corg_api.avalanche_bulletins import region_polygons
from c2corg_api.tests.contract import check_snapshot, contract

REGIONS = ('GET', '/avalanche-regions')

SQUARE_01 = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
SQUARE_02 = [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]]
TWO_REGIONS = json.dumps(
    {
        'type': 'FeatureCollection',
        'features': [
            {
                'type': 'Feature',
                'properties': {'id': 'TEST-01'},
                'geometry': {'type': 'MultiPolygon', 'coordinates': [[SQUARE_01]]},
            },
            {
                'type': 'Feature',
                'properties': {'id': 'TEST-02'},
                'geometry': {'type': 'Polygon', 'coordinates': [SQUARE_02]},
            },
        ],
    }
)


@pytest.mark.usefixtures('client')
class TestAvalancheRegions:
    @contract(REGIONS)
    def test_feature_collection(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        region_polygons._store_names(session, 'en', '{"TEST-01": "One"}')
        session.flush()
        response = browser.get('/avalanche-regions', params={'bbox': '-1,-1,3,2'})
        check_snapshot('avalanche_regions', response)
        ids = {f['id'] for f in response.json['features']}
        assert {'TEST-01', 'TEST-02'} <= ids
        one = next(f for f in response.json['features'] if f['id'] == 'TEST-01')
        assert one['properties']['name'] == 'One'
        two = next(f for f in response.json['features'] if f['id'] == 'TEST-02')
        # no name stored: the id is the last fallback
        assert two['properties']['name'] == 'TEST-02'
        assert response.headers['Cache-Control'] == 'public, max-age=3600'
        assert 'ETag' in response.headers

    @contract(REGIONS)
    def test_bbox_excludes(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        session.flush()
        # far from both TEST-01 and TEST-02
        response = browser.get('/avalanche-regions', params={'bbox': '40,40,41,41'})
        ids = {f['id'] for f in response.json['features']}
        assert not ({'TEST-01', 'TEST-02'} & ids)

    @contract(REGIONS)
    def test_not_valid_before_start_date(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        session.flush()
        before = (region_polygons.DEFAULT_START.replace(year=1899)).isoformat()
        response = browser.get(
            '/avalanche-regions', params={'bbox': '-1,-1,3,2', 'date': before}
        )
        ids = {f['id'] for f in response.json['features']}
        assert not ({'TEST-01', 'TEST-02'} & ids)

    @contract(REGIONS)
    @pytest.mark.parametrize(
        ('params', 'name'),
        [
            ({'date': '2026-02-30'}, 'date'),
            ({'date': 'today'}, 'date'),
            ({'bbox': '1,2,3'}, 'bbox'),
            ({'bbox': 'a,b,c,d'}, 'bbox'),
            ({'bbox': '3,0,1,0'}, 'bbox'),
        ],
    )
    def test_invalid_params(self, browser, params, name):
        response = browser.get('/avalanche-regions', params=params, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', name)

    @contract(REGIONS)
    def test_conditional_get(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        session.flush()
        first = browser.get('/avalanche-regions', params={'bbox': '-1,-1,3,2'})
        etag = first.headers['ETag']
        again = browser.get(
            '/avalanche-regions',
            params={'bbox': '-1,-1,3,2'},
            headers={'If-None-Match': etag},
            status=304,
        )
        assert again.headers['ETag'] == etag
        # one validator of a list, or any
        for header in (f'"other", W/{etag}', '*'):
            browser.get(
                '/avalanche-regions',
                params={'bbox': '-1,-1,3,2'},
                headers={'If-None-Match': header},
                status=304,
            )


def test_today_default(client, session):
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    response = client.get('/avalanche-regions', params={'bbox': '-1,-1,3,2'})
    assert response.status_code == 200
    start = response.json['features'][0]['properties']['startDate']
    assert isinstance(date.fromisoformat(start), date)
