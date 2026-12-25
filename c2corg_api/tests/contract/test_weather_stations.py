"""The weather stations (GET /weather-stations and their observations, #3065)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from c2corg_api import caching
from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.weather_stations import store
from c2corg_api.weather_stations.model import Observation, Station
from c2corg_api.web import weather_stations as views

LIST = ('GET', '/weather-stations')
OBSERVATIONS = ('GET', '/weather-stations/{id}/observations')

# whole hours, as the providers publish
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

ISOLA = Station(
    provider='meteofrance',
    code='06073005',
    name='ISOLA 2000',
    country='FR',
    lon=7.149,
    lat=44.1895,
    elevation=1912,
    attribution='Météo-France',
    license='Licence Ouverte 2.0',
    sensors=('snow_depth', 'temperature'),
    metadata_url='https://example.org/fiche.pdf',
)
# about 180 km north, without snow sensor
MONT_CENIS = replace(
    ISOLA,
    code='73144001',
    name='MONT CENIS',
    lon=6.91,
    lat=45.23,
    elevation=2032,
    sensors=('temperature', 'wind'),
)
# not heard of for a month
SILENT = replace(ISOLA, code='06000001', name='SILENT', elevation=None)


def ago(hours):
    return NOW - timedelta(hours=hours)


def stamp(moment):
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


@pytest.fixture
def stations(session):
    store.save_stations(session, [ISOLA, MONT_CENIS, SILENT])
    store.save_observations(
        session,
        [
            Observation(ISOLA.id, ago(24 * 10), snow_depth=10),
            Observation(ISOLA.id, ago(3), snow_depth=52, temperature=-1.2),
            Observation(
                ISOLA.id,
                ago(2),
                snow_depth=4000,
                temperature=-1.4,
                new_snow=3,
                new_snow_hours=6,
            ),
            # nothing of it has a column
            Observation(ISOLA.id, ago(1), extra={'DG': 60}),
            Observation(MONT_CENIS.id, ago(2), wind_speed=8.5, wind_direction=270),
            Observation(SILENT.id, ago(24 * 30), snow_depth=1),
        ],
    )
    session.flush()


def ids(response):
    return [feature['id'] for feature in response.json['features']]


def ours(response):
    known = {ISOLA.id, MONT_CENIS.id, SILENT.id}
    return [i for i in ids(response) if i in known]


@pytest.mark.usefixtures('client', 'stations')
class TestWeatherStations:
    @contract(LIST)
    def test_feature_collection(self, browser):
        response = browser.get('/weather-stations')
        check_snapshot('weather_stations', response)
        assert ours(response) == [ISOLA.id, MONT_CENIS.id]
        feature = next(f for f in response.json['features'] if f['id'] == ISOLA.id)
        assert feature['geometry'] == {'type': 'Point', 'coordinates': [7.149, 44.1895]}
        properties = feature['properties']
        assert properties['last_observation'] == stamp(ago(2))
        assert properties['latest'] == {
            # the implausible one is left out
            'snow_depth': {'value': 52, 'time': stamp(ago(3))},
            'temperature': {'value': -1.4, 'time': stamp(ago(2))},
            'new_snow': {'value': 3, 'time': stamp(ago(2))},
            'new_snow_hours': {'value': 6, 'time': stamp(ago(2))},
        }
        assert 'distance' not in properties
        assert response.headers['Cache-Control'] == 'public, max-age=600'

    @contract(LIST)
    @pytest.mark.parametrize(
        ('params', 'expected'),
        [
            ({'active': 'false'}, [SILENT.id, ISOLA.id, MONT_CENIS.id]),
            ({'bbox': '7,44,7.5,44.5'}, [ISOLA.id]),
            ({'snow': 'true'}, [ISOLA.id]),
            ({'snow': 'false'}, [ISOLA.id, MONT_CENIS.id]),
            ({'elevation_min': '2000'}, [MONT_CENIS.id]),
            # an unknown elevation is not above any
            ({'elevation_min': '0', 'active': 'false'}, [ISOLA.id, MONT_CENIS.id]),
            # without near, nothing to order by: no limit
            ({'limit': '1'}, [ISOLA.id, MONT_CENIS.id]),
        ],
    )
    def test_filters(self, browser, params, expected):
        assert ours(browser.get('/weather-stations', params=params)) == expected

    @contract(LIST)
    def test_near(self, browser):
        response = browser.get(
            '/weather-stations', params={'near': '6.9,45.2', 'limit': '5'}
        )
        check_snapshot('weather_stations_near', response)
        assert ours(response) == [MONT_CENIS.id, ISOLA.id]
        distances = [f['properties']['distance'] for f in response.json['features']]
        assert distances == sorted(distances)
        assert 3000 < distances[0] < 4000
        one = browser.get('/weather-stations', params={'near': '7,44', 'limit': '1'})
        assert ids(one) == [ISOLA.id]
        # the distance is of this answer only
        assert (
            'distance'
            not in browser.get('/weather-stations').json['features'][0]['properties']
        )

    @contract(LIST)
    @pytest.mark.parametrize(
        ('params', 'name'),
        [
            ({'bbox': '1,2,3'}, 'bbox'),
            ({'bbox': '3,0,1,1'}, 'bbox'),
            ({'bbox': 'a,b,c,d'}, 'bbox'),
            ({'near': '7'}, 'near'),
            ({'near': '7,91'}, 'near'),
            ({'near': 'nan,44'}, 'near'),
        ],
    )
    def test_invalid_position(self, browser, params, name):
        response = browser.get('/weather-stations', params=params, status=400)
        [error] = response.json['errors']
        assert (error['location'], error['name']) == ('querystring', name)

    @contract(LIST)
    @pytest.mark.parametrize(
        'params',
        [{'limit': '0'}, {'limit': '101'}, {'elevation_min': 'x'}, {'snow': 'maybe'}],
    )
    def test_invalid_value(self, browser, params):
        browser.get('/weather-stations', params=params, status=422)

    @contract(LIST)
    def test_conditional_get_and_new_data(self, browser, session):
        etag = browser.get('/weather-stations').headers['ETag']
        browser.get('/weather-stations', headers={'If-None-Match': etag}, status=304)
        store.save_observations(
            session, [Observation(ISOLA.id, ago(0), temperature=-3)]
        )
        session.flush()
        # the cached list is not served once the stations changed
        response = browser.get('/weather-stations', headers={'If-None-Match': etag})
        feature = next(f for f in response.json['features'] if f['id'] == ISOLA.id)
        assert feature['properties']['latest']['temperature']['value'] == -3

    @contract(OBSERVATIONS)
    def test_series(self, browser):
        response = browser.get(f'/weather-stations/{ISOLA.id}/observations')
        check_snapshot('weather_station_observations', response)
        answer = response.json
        assert answer['station']['id'] == ISOLA.id
        assert answer['times'] == [stamp(ago(3)), stamp(ago(2))]
        assert answer['series'] == {
            'snow_depth': [52, None],
            'new_snow': [None, 3],
            'new_snow_hours': [None, 6],
            'temperature': [-1.2, -1.4],
        }
        longer = browser.get(
            f'/weather-stations/{ISOLA.id}/observations', params={'days': '15'}
        )
        assert longer.json['series']['snow_depth'] == [10, 52, None]

    @contract(OBSERVATIONS)
    def test_nothing_new_then_new(self, browser, session):
        url = f'/weather-stations/{SILENT.id}/observations'
        first = browser.get(url)
        assert (first.json['times'], first.json['series']) == ([], {})
        browser.get(url, headers={'If-None-Match': first.headers['ETag']}, status=304)
        store.save_observations(session, [Observation(SILENT.id, ago(1), snow_depth=7)])
        session.flush()
        assert browser.get(url).json['series'] == {'snow_depth': [7]}

    @contract(OBSERVATIONS)
    def test_unknown_station(self, browser):
        browser.get('/weather-stations/meteofrance:0/observations', status=404)

    @contract(OBSERVATIONS)
    @pytest.mark.parametrize('station', ['%00', f'{ISOLA.id}%00'])
    def test_id_with_a_nul(self, browser, station):
        browser.get(f'/weather-stations/{station}/observations', status=404)

    @contract(LIST, OBSERVATIONS)
    @pytest.mark.parametrize(
        'url', ['/weather-stations', f'/weather-stations/{ISOLA.id}/observations']
    )
    def test_redis_drops_an_answer_after_an_hour(self, browser, url):
        with patch.object(views, '_cached', wraps=views._cached) as cached:
            browser.get(url)
        region = caching.cache_weather_stations
        key = f'{caching.CACHE_VERSION}:{cached.call_args.args[0]}'
        ttl = region.backend.reader_client.ttl(region.key_mangler(key))
        assert 0 < ttl <= 3600

    @contract(OBSERVATIONS)
    @pytest.mark.parametrize('days', ['0', '32', 'x'])
    def test_invalid_days(self, browser, days):
        browser.get(
            f'/weather-stations/{ISOLA.id}/observations',
            params={'days': days},
            status=422,
        )


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(
    'url', ['/weather-stations', '/weather-stations/meteofrance:1/observations']
)
def test_database_down(browser, url):
    error = OperationalError('', {}, Exception())
    with patch.object(views, 'request_session', side_effect=error):
        browser.get(url, status=503)
