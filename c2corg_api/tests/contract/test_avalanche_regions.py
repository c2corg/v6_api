"""The avalanche regions (GET /avalanche/regions and its polygons, #2684)."""

import json
from datetime import date
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from c2corg_api import caching
from c2corg_api.avalanche_bulletins import region_polygons
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.web import avalanche_regions as views

LIST = ('GET', '/avalanche/regions')
REGIONS = ('GET', '/avalanche/regions/polygons')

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
        response = browser.get(
            '/avalanche/regions/polygons', params={'bbox': '-1,-1,3,2'}
        )
        check_snapshot('avalanche_region_polygons', response)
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
        response = browser.get(
            '/avalanche/regions/polygons', params={'bbox': '40,40,41,41'}
        )
        ids = {f['id'] for f in response.json['features']}
        assert not ({'TEST-01', 'TEST-02'} & ids)

    @contract(REGIONS)
    def test_not_valid_before_start_date(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        session.flush()
        before = (region_polygons.DEFAULT_START.replace(year=1899)).isoformat()
        response = browser.get(
            '/avalanche/regions/polygons', params={'bbox': '-1,-1,3,2', 'date': before}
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
        response = browser.get('/avalanche/regions/polygons', params=params, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', name)

    @contract(REGIONS)
    def test_conditional_get(self, browser, session):
        region_polygons._store_country(session, 'TEST', TWO_REGIONS)
        session.flush()
        first = browser.get('/avalanche/regions/polygons', params={'bbox': '-1,-1,3,2'})
        etag = first.headers['ETag']
        again = browser.get(
            '/avalanche/regions/polygons',
            params={'bbox': '-1,-1,3,2'},
            headers={'If-None-Match': etag},
            status=304,
        )
        assert again.headers['ETag'] == etag
        # one validator of a list, or any
        for header in (f'"other", W/{etag}', '*'):
            browser.get(
                '/avalanche/regions/polygons',
                params={'bbox': '-1,-1,3,2'},
                headers={'If-None-Match': header},
                status=304,
            )
        # a new version of the code may name the regions otherwise
        with patch.object(caching, 'CACHE_VERSION', 'next'):
            browser.get(
                '/avalanche/regions/polygons',
                params={'bbox': '-1,-1,3,2'},
                headers={'If-None-Match': etag},
                status=200,
            )


def test_today_default(client, session):
    region_polygons._store_country(session, 'TEST', TWO_REGIONS)
    session.flush()
    response = client.get('/avalanche/regions/polygons', params={'bbox': '-1,-1,3,2'})
    assert response.status_code == 200
    start = response.json['features'][0]['properties']['startDate']
    assert isinstance(date.fromisoformat(start), date)


def _square(x, y, size=1):
    corners = [[x, y], [x + size, y], [x + size, y + size], [x, y + size], [x, y]]
    return {'type': 'Polygon', 'coordinates': [corners]}


def _collection(*ids):
    # squares of 1 degree side by side
    return json.dumps(
        {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {'id': id},
                    'geometry': _square(i, 45),
                }
                for i, id in enumerate(ids)
            ],
        }
    )


@pytest.mark.usefixtures('client')
class TestAvalancheRegionList:
    @pytest.fixture(autouse=True)
    def regions(self, session):
        ids = ('FR-14', 'CH-1112', 'AD-01', 'ES-CT-L-04', 'NO-3011', 'IT-25-SO-LI')
        region_polygons._store_country(session, 'TEST', _collection(*ids))
        region_polygons._store_names(session, 'en', '{"FR-14": "Vercors"}')
        region_polygons._store_names(session, 'fr', '{"FR-14": "Le Vercors"}')
        session.flush()

    def found(self, browser, **params):
        response = browser.get('/avalanche/regions', params=params)
        return {region['id']: region for region in response.json['regions']}

    @contract(LIST)
    def test_regions(self, browser):
        response = browser.get('/avalanche/regions', params={'lang': 'fr'})
        check_snapshot('avalanche_regions', response)
        assert response.headers['Cache-Control'] == 'public, max-age=3600'
        ids = [region['id'] for region in response.json['regions']]
        assert ids == sorted(ids)
        found = {region['id']: region for region in response.json['regions']}
        fr = found['FR-14']
        assert (fr['name'], fr['country']) == ('Le Vercors', 'FR')
        assert fr['bbox'] == [0, 45, 1, 46]
        lon, lat = fr['center']
        assert 0 < lon < 1 and 45 < lat < 46
        assert fr['hasPdf'] is True
        assert fr['service'] == {
            'id': 'FR',
            'name': 'Météo-France',
            'url': 'https://meteofrance.com/meteo-montagne',
            'coverage': 'bulletin',
        }
        # no name: the id
        assert found['CH-1112']['name'] == 'CH-1112'
        assert found['CH-1112']['service']['url'] == (
            'https://whiterisk.ch/fr/conditions'
        )
        assert found['CH-1112']['hasPdf'] is False

    @contract(LIST)
    def test_services(self, browser):
        found = self.found(browser)
        assert found['FR-14']['name'] == 'Vercors'
        # the ratings only
        assert found['AD-01']['service']['coverage'] == 'rating'
        # ICGC's, not Lauegi's ES-CT-L
        assert found['ES-CT-L-04']['service']['id'] == 'ES-CT'
        assert found['NO-3011']['service']['coverage'] == 'bulletin'
        assert found['IT-25-SO-LI']['service'] is None
        assert found['CH-1112']['service']['url'].endswith('/en/conditions')

    @contract(LIST)
    def test_conditional_get_and_changes(self, browser, session):
        first = browser.get('/avalanche/regions')
        etag = first.headers['ETag']
        headers = {'If-None-Match': etag}
        browser.get('/avalanche/regions', headers=headers, status=304)
        region_polygons._store_names(session, 'en', '{"FR-14": "Renamed"}')
        session.flush()
        response = browser.get('/avalanche/regions', headers={'If-None-Match': etag})
        assert response.headers['ETag'] != etag
        assert 'Renamed' in [r['name'] for r in response.json['regions']]

    @contract(LIST)
    def test_retired_left_out(self, browser, session):
        session.execute(
            text(
                'UPDATE guidebook.avalanche_regions SET end_date = :day, '
                "updated_at = clock_timestamp() WHERE region_id = 'FR-14'"
            ),
            {'day': date(2020, 1, 1)},
        )
        assert 'FR-14' not in self.found(browser)

    @contract(LIST)
    def test_invalid_language(self, browser):
        browser.get('/avalanche/regions?lang=xx', status=422)

    @contract(LIST)
    def test_database_down(self, browser):
        failure = OperationalError('SELECT', {}, Exception('down'))
        with patch.object(views, 'version', side_effect=failure):
            browser.get('/avalanche/regions', status=503)
