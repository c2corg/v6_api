"""The search with the database, Navitia and Redis replaced by fakes."""

from datetime import date
from unittest import mock

import pytest

from c2corg_api.httpexceptions import HTTPNotFound
from c2corg_api.itinevert import search
from c2corg_api.models.area import Area
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.tests.search import reset_search_index
from c2corg_api.tests.views.test_reachable import (
    POINT,
    add_route,
    add_waypoint,
)

DAY = date(2026, 12, 5)
ORIGIN = 'stop_area:SNC:StopArea:OCE87747006'
GRENOBLE = (5.7146, 45.1914)
# POINT, the stop area of the tests, in WGS84
STOP = (5.71293, 45.64489)


class FakeRedis:
    """In-memory replacement of the Redis client of the search."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.data:
            return False
        self.data[key] = value if isinstance(value, bytes) else str(value).encode()
        return True

    def exists(self, key):
        return int(key in self.data)

    def delete(self, key):
        self.data.pop(key, None)


def _journey(place_key, moment):
    key = 'arrival_date_time' if place_key == 'to' else 'departure_date_time'
    return {
        place_key: {
            'id': 'stop_point:1',
            'stop_point': {
                'id': 'stop_point:1',
                'coord': {'lon': str(STOP[0]), 'lat': str(STOP[1])},
            },
        },
        key: moment,
    }


def _navitia(url, params=None, headers=None):
    """Answer as Navitia, from the path of the url."""
    if url.endswith('/coverage/fr-se'):
        return {'regions': [{'end_production_date': '20270302'}]}
    if url.endswith('/journeys'):
        if 'from' in params:
            return {'journeys': [_journey('to', '20261205T082700')]}
        return {'journeys': [_journey('from', '20261205T175500')]}
    if url.endswith('/stop_areas'):
        return {
            'stop_areas': [
                {
                    'id': ORIGIN,
                    'name': 'Grenoble',
                    'coord': {'lon': str(GRENOBLE[0]), 'lat': str(GRENOBLE[1])},
                    'administrative_regions': [{'insee': '38185'}],
                    'lines': [
                        {'id': f'line:{i}', 'physical_modes': [{'name': 'Train'}]}
                        for i in range(12)
                    ],
                }
            ]
        }
    raise AssertionError(url)


@pytest.fixture
def fakes():
    redis = FakeRedis()
    with (
        mock.patch.object(search, 'redis_client', return_value=redis),
        mock.patch.object(search, 'navitia_get', side_effect=_navitia) as navitia,
        mock.patch.object(search, 'get_coverage', return_value='fr-se'),
        mock.patch.object(search, 'today_in_france', return_value=date(2026, 12, 2)),
        mock.patch('c2corg_api.web.itinevert.navitia_rate_limited', return_value=False),
        mock.patch.dict('os.environ', {'NAVITIA_API_KEY': 'key'}),
    ):
        yield navitia


@pytest.fixture
def access(session):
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
    # 0.5 km: 8 minutes of walk
    session.add(
        WaypointStoparea(
            waypoint_id=waypoint.document_id,
            stoparea_id=stoparea.stoparea_id,
            distance=0.5,
        )
    )
    route = add_route(session, area, 'hiking', 'Boucle', waypoint)
    reverse = add_route(session, area, 'hiking', 'Inverse', waypoint, reverse=True)
    session.flush()
    return waypoint, route, reverse


def test_stop_area_links(access):
    waypoint, _, _ = access
    links = search.stop_area_links()
    (link,) = [found for found in links if found.waypoint_id == waypoint.document_id]
    assert link.lon == pytest.approx(STOP[0], abs=1e-4)
    assert link.lat == pytest.approx(STOP[1], abs=1e-4)
    assert link.distance_km == 0.5


def test_routes_of_waypoints_both_directions(access):
    waypoint, route, reverse = access
    routes = search.routes_of_waypoints([waypoint.document_id])
    assert routes[route.document_id][0] == [waypoint.document_id]
    assert routes[reverse.document_id][0] == [waypoint.document_id]


def test_reachable(client, access, fakes):
    waypoint, route, _ = access
    params = {
        'origin': ORIGIN,
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
    }
    body = client.get('/itinevert/reachable', params=params, status=200).json
    assert body['day_class'] == '2026:winter:saturday'
    assert body['computed_on'] == '2026-12-05'
    # 08:27 + 8 minutes of walk, 17:55 - 8 minutes
    assert {
        'id': waypoint.document_id,
        'arrival': 8 * 60 + 35,
        'departure': 17 * 60 + 47,
    } in body['waypoints']
    (found,) = [r for r in body['routes'] if r['id'] == route.document_id]
    assert found['time_on_site'] == 17 * 60 + 47 - (8 * 60 + 35)
    assert found['arrival_waypoint_id'] == waypoint.document_id
    # the coverage, the outbound and the return
    assert fakes.call_count == 3

    # another Saturday of the class: from the cache
    params['date'] = '2026-12-12'
    body = client.get('/itinevert/reachable', params=params, status=200).json
    assert body['computed_on'] == '2026-12-05'
    assert fakes.call_count == 3


def test_reachable_invalid(client, fakes):
    params = {'origin': ORIGIN, 'lon': GRENOBLE[0], 'lat': GRENOBLE[1]}
    for invalid in (
        {'date': '2026-12-05', 'origin': 'admin:fr:38185'},
        {'date': '2026-13-05'},
        # past, after the end of the timetables
        {'date': '2026-12-01'},
        {'date': '2027-03-03'},
        {'date': '2026-12-05', 'lon': 200},
    ):
        client.get('/itinevert/reachable', params={**params, **invalid}, status=400)
    # a required parameter missing
    client.get('/itinevert/reachable', params=params, status=422)
    # no search computed
    assert not [c for c in fakes.call_args_list if c.args[0].endswith('/journeys')]


def test_reachable_nothing_found(client, fakes):
    def nothing(url, params=None, headers=None):
        if url.endswith('/journeys'):
            raise HTTPNotFound('no_solution')
        return _navitia(url, params, headers)

    fakes.side_effect = nothing
    params = {
        'origin': ORIGIN,
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
    }
    body = client.get('/itinevert/reachable', params=params, status=200).json
    assert body['routes'] == []


def test_hubs(client, fakes):
    params = {'lon': GRENOBLE[0], 'lat': GRENOBLE[1], 'date': '2026-12-05'}
    body = client.get('/itinevert/hubs', params=params, status=200).json
    assert body['insee'] == '38185'
    assert [(h['id'], h['lines'], h['cached']) for h in body['hubs']] == [
        (ORIGIN, 12, False)
    ]
    calls = fakes.call_count
    # from the cache of the town
    client.get('/itinevert/hubs', params={**params, 'insee': '38185'}, status=200)
    assert fakes.call_count == calls


def test_hubs_cached_search(client, access, fakes):
    search_params = {
        'origin': ORIGIN,
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
        'insee': '38185',
    }
    client.get('/itinevert/reachable', params=search_params, status=200)
    params = {'lon': GRENOBLE[0], 'lat': GRENOBLE[1], 'date': '2026-12-12'}
    body = client.get('/itinevert/hubs', params=params, status=200).json
    assert body['hubs'][0]['cached'] is True


def test_search_waits_for_the_one_computing(fakes, monkeypatch):
    redis = search.redis_client()
    klass = search.day_class(DAY, '38185')
    key = search._search_key(ORIGIN, klass)
    redis.set(f'{key}:lock', 1)
    monkeypatch.setattr(search, 'LOCK_WAIT', 0)
    monkeypatch.setattr(search.time, 'sleep', lambda s: None)
    with pytest.raises(search.HTTPServiceUnavailable):
        search.search_stop_times('fr-se', ORIGIN, DAY, '38185')
    assert fakes.call_count == 0


def test_route_listing_of_a_search(client, session, access, fakes):
    _, route, reverse = access
    reset_search_index(session)
    itv = f'{ORIGIN},2026-12-05'
    # the search not computed yet: the listing does not call Navitia
    client.get('/routes', params={'itv': itv}, status=400)
    assert fakes.call_count == 0

    params = {
        'origin': ORIGIN,
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
    }
    client.get('/itinevert/reachable', params=params, status=200)
    body = client.get('/routes', params={'itv': itv}, status=200).json
    assert sorted(d['document_id'] for d in body['documents']) == sorted(
        [route.document_id, reverse.document_id]
    )
    assert body['total'] == 2
    # with the filters of the topoguide
    body = client.get('/routes', params={'itv': itv, 'act': 'skitouring'}).json
    assert body['total'] == 0
    client.get('/routes', params={'itv': 'stop_area:1'}, status=400)
