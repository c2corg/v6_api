"""The weather stations (GET /weather-stations and their observations, #3065)."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import func
from sqlalchemy.exc import OperationalError

from c2corg_api import caching
from c2corg_api.models.avalanche_region import AvalancheRegion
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
        # the cached list is not served once the stations changed, from the next
        # 10 minutes on
        later = datetime.now(UTC) + views.LIST_SLOT
        with patch.object(views, '_now', return_value=later):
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
            f'/weather-stations/{ISOLA.id}/observations', params={'days': '30'}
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


def change(browser, station=ISOLA):
    """Return the 7-day change of a station, the same in both answers."""
    listed = browser.get('/weather-stations', params={'active': 'false'})
    of_list = next(f for f in listed.json['features'] if f['id'] == station.id)
    read = browser.get(f'/weather-stations/{station.id}/observations').json['station']
    value = of_list['properties']['snow_depth_change_7d']
    assert read['snow_depth_change_7d'] == value
    return value


WEEK = 24 * 7


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(
    ('observations', 'expected'),
    [
        # nothing, or nothing a week before
        ([], None),
        ([(3, {'snow_depth': 50})], None),
        # counted from the latest depth, not from now: the nearest to a week before
        (
            [
                (30 + WEEK + 20, {'snow_depth': 1}),
                (30 + WEEK - 2, {'snow_depth': 40}),
                (30 + WEEK + 5, {'snow_depth': 2}),
                (30, {'snow_depth': 35}),
            ],
            -5,
        ),
        # a day away at most
        ([(WEEK + 25, {'snow_depth': 40}), (0, {'snow_depth': 50})], None),
        ([(WEEK - 24, {'snow_depth': 40}), (0, {'snow_depth': 50})], 10),
        ([(WEEK, {'snow_depth': 50}), (0, {'snow_depth': 50})], 0),
        # doubtful readings are left out, at both ends
        (
            [
                (WEEK, {'snow_depth': 4000}),
                (WEEK + 1, {'snow_depth': 40}),
                (1, {'snow_depth': 52}),
                (0, {'snow_depth': 4000}),
            ],
            12,
        ),
        # no reading of the sensor then: the checked depths on both ends
        (
            [
                (WEEK + 2, {'snow_depth_checked': 40}),
                (6, {'snow_depth_checked': 47}),
                (0, {'snow_depth': 50}),
            ],
            7,
        ),
        # but not a checked depth against one of the sensor
        ([(WEEK, {'snow_depth_checked': 40}), (0, {'snow_depth': 50})], None),
        # the sensor first
        (
            [
                (WEEK, {'snow_depth': 30, 'snow_depth_checked': 40}),
                (0, {'snow_depth': 50, 'snow_depth_checked': 47}),
            ],
            20,
        ),
    ],
)
def test_snow_depth_change(browser, session, observations, expected):
    store.save_stations(session, [ISOLA])
    store.save_observations(
        session,
        [Observation(ISOLA.id, ago(hours), **v) for hours, v in observations],
    )
    session.flush()
    assert change(browser) == expected


def computed(browser, station, name):
    """Return a computed property of a station, the same in both answers."""
    listed = browser.get('/weather-stations', params={'active': 'false'})
    of_list = next(f for f in listed.json['features'] if f['id'] == station.id)
    read = browser.get(f'/weather-stations/{station.id}/observations').json['station']
    assert read[name] == of_list['properties'][name]
    assert read['latest'] == of_list['properties']['latest']
    return of_list['properties'][name], of_list['properties']


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(
    ('depths', 'expected'),
    [
        ([(0, 50)], None),
        # once a day, not at the same hour: the nearest to a day before
        ([(36, 40), (0, 50)], 10),
        ([(30, 45), (21, 48), (0, 50)], 2),
        ([(18, 45), (0, 40)], -5),
        ([(17, 45), (0, 40)], None),
        ([(37, 45), (0, 40)], None),
        # doubtful readings are left out
        ([(24, 4000), (25, 44), (0, 50)], 6),
    ],
)
def test_snow_depth_change_24h(browser, session, depths, expected):
    store.save_stations(session, [ISOLA])
    store.save_observations(
        session,
        [Observation(ISOLA.id, ago(hours), snow_depth=v) for hours, v in depths],
    )
    session.flush()
    assert computed(browser, ISOLA, 'snow_depth_change_24h')[0] == expected


def rain(hours, value=0.5, **kwargs):
    return Observation(ISOLA.id, ago(hours), precipitation_1h=value, **kwargs)


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(
    ('observations', 'expected'),
    [
        # 24 hours, not the one before
        ([rain(h) for h in range(2, 27)], 12),
        # two hours missing or doubted at most
        ([rain(h) for h in range(2, 24)], 11),
        ([rain(h) for h in range(2, 23)], None),
        (
            [rain(h) for h in range(2, 23)]
            + [rain(h, suspect=frozenset({'precipitation_1h'})) for h in (23, 24)],
            None,
        ),
        # every 30 minutes, each the hour before: once an hour
        ([rain(2 + h / 2) for h in range(48)], 12),
        # nothing fell: not unknown
        ([rain(h, 0) for h in range(2, 26)], 0),
    ],
)
def test_precipitation_24h(browser, session, observations, expected):
    store.save_stations(session, [ISOLA])
    store.save_observations(session, observations)
    session.flush()
    value, properties = computed(browser, ISOLA, 'precipitation_24h')
    assert value == expected
    found = properties['latest'].get('precipitation_24h')
    assert found == (
        None if expected is None else {'value': expected, 'time': stamp(ago(2))}
    )


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(('provider', 'field'), list(views.DAILY_PRECIPITATION.items()))
def test_precipitation_24h_of_the_provider(browser, session, provider, field):
    station = replace(ISOLA, provider=provider, sensors=('precipitation',))
    store.save_stations(session, [station])
    store.save_observations(
        session,
        [
            Observation(station.id, ago(30), extra={field: 9}),
            Observation(station.id, ago(5), extra={field: 4.1}),
            Observation(station.id, ago(1), extra={field: 'x'}),
        ],
    )
    session.flush()
    value, properties = computed(browser, station, 'precipitation_24h')
    assert value == 4.1
    assert properties['last_observation'] == stamp(ago(5))
    assert station.id in ids(browser.get('/weather-stations'))


def patrol(code, **kwargs):
    return replace(ISOLA, code=code, kind='manual', **kwargs)


BASE, COPY = patrol('31508400'), patrol('31508401', lon=7.16, elevation=2000)


def readings(station, hours, depth=10, **kwargs):
    return [
        Observation(
            station.id,
            ago(h),
            snow_depth=depth,
            temperature=h / 10,
            humidity=50,
            **kwargs,
        )
        for h in hours
    ]


@pytest.mark.usefixtures('client')
@contract(LIST)
@pytest.mark.parametrize(
    ('copy', 'observations', 'listed'),
    [
        # each reading of the copy is one of the other: hidden
        (COPY, readings(COPY, (24, 48, 72)), [BASE.id]),
        # one value differs
        (
            COPY,
            readings(COPY, (24, 48)) + readings(COPY, (72,), depth=11),
            [BASE.id, COPY.id],
        ),
        # too few to tell
        (COPY, readings(COPY, (24, 48)), [BASE.id, COPY.id]),
        # not a neighbour
        (
            replace(COPY, lon=7.3),
            readings(COPY, (24, 48, 72)),
            [BASE.id, COPY.id],
        ),
    ],
)
def test_repeated_station(browser, session, copy, observations, listed):
    store.save_stations(session, [BASE, copy])
    store.save_observations(
        session,
        readings(BASE, (24, 48, 72, 96), new_snow=1, new_snow_hours=24) + observations,
    )
    session.flush()
    assert ids(browser.get('/weather-stations')) == listed
    # still readable by its id
    browser.get(f'/weather-stations/{copy.id}/observations')


@pytest.mark.usefixtures('client')
@contract(LIST)
@pytest.mark.parametrize(
    ('base', 'copy', 'listed'),
    [
        # the same amount of new snow over another period
        ({'new_snow_hours': 6}, {'new_snow_hours': 3}, [BASE.id, COPY.id]),
        # only the copy has a trusted depth
        ({'suspect': frozenset({'snow_depth'})}, {}, [BASE.id, COPY.id]),
        # a suspect value of the copy tells nothing more
        ({}, {'suspect': frozenset({'snow_depth'})}, [BASE.id]),
    ],
)
def test_repeat_compares_what_is_trusted(browser, session, base, copy, listed):
    store.save_stations(session, [BASE, COPY])
    hours = (24, 48, 72)
    new_snow = {'new_snow': 3, 'new_snow_hours': 6}
    store.save_observations(
        session,
        readings(BASE, (*hours, 96), **new_snow | base)
        + readings(COPY, hours, **new_snow | copy),
    )
    session.flush()
    assert ids(browser.get('/weather-stations')) == listed


@pytest.mark.usefixtures('client')
@contract(LIST)
@pytest.mark.parametrize(
    ('hours_later', 'listed'),
    # the same size: the first id stays
    [(2, [BASE.id]), (6, [BASE.id, COPY.id])],
)
def test_repeat_sent_later(browser, session, hours_later, listed):
    store.save_stations(session, [BASE, COPY])
    store.save_observations(
        session,
        readings(BASE, (24, 48, 72))
        + [
            replace(o, time=o.time + timedelta(hours=hours_later))
            for o in readings(COPY, (24, 48, 72))
        ],
    )
    session.flush()
    assert ids(browser.get('/weather-stations')) == listed


def square(region_id, west, south, size, start='2020-01-01', end=None):
    wkt = (
        f'MULTIPOLYGON((({west} {south},{west + size} {south},'
        f'{west + size} {south + size},{west} {south + size},{west} {south})))'
    )
    point = func.ST_Transform(func.ST_GeomFromText(wkt, 4326), 3857)
    return AvalancheRegion(
        region_id=region_id,
        start_date=date.fromisoformat(start),
        end_date=end and date.fromisoformat(end),
        country=region_id.split('-')[0],
        source=region_id.split('-')[0],
        geom=point,
        geom_simplified=point,
    )


@pytest.mark.usefixtures('client', 'stations')
@contract(LIST, OBSERVATIONS)
def test_region(browser, session):
    def regions():
        listed = browser.get('/weather-stations')
        read = browser.get(f'/weather-stations/{ISOLA.id}/observations')
        found = {f['id']: f['properties']['region'] for f in listed.json['features']}
        assert read.json['station']['region'] == found[ISOLA.id]
        return found[ISOLA.id], found[MONT_CENIS.id]

    assert regions() == (None, None)
    session.add_all(
        [
            square('FR-99', 7, 44, 1),
            # retired, then not valid yet: smaller, but not of today
            square('FR-98', 7.1, 44.1, 0.1, end='2021-01-01'),
            square('FR-97', 7.1, 44.1, 0.1, start='2999-01-01'),
        ]
    )
    session.flush()
    # the cached answers are not served once the regions changed
    assert regions() == ('FR-99', None)
    # where two overlap, the smallest one
    session.add(square('IT-99', 7.1, 44.1, 0.1))
    session.flush()
    assert regions() == ('IT-99', None)


@pytest.mark.usefixtures('client')
@contract(LIST, OBSERVATIONS)
@pytest.mark.parametrize(
    'url', ['/weather-stations', '/weather-stations/meteofrance:1/observations']
)
def test_database_down(browser, url):
    error = OperationalError('', {}, Exception())
    with patch.object(views, 'request_session', side_effect=error):
        browser.get(url, status=503)
