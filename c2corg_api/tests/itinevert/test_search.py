"""The search with the database, Navitia and Redis replaced by fakes."""

import io
import json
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
from c2corg_api.views import navitia as navitia_views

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


def _check_journey(arrival, departure, transfers=1):
    return {
        'departure_date_time': departure,
        'arrival_date_time': arrival,
        'nb_transfers': transfers,
    }


def _navitia(url, params=None, headers=None):
    """Answer as Navitia, from the path of the url."""
    if url.endswith('/coverage/fr-se'):
        return {'regions': [{'end_production_date': '20270302'}]}
    if url.endswith('/journeys'):
        if str(params.get('to', '')).startswith('stop_area:'):
            # the check of an access: the outbound
            return {'journeys': [_check_journey('20261205T082700', '20261205T073000')]}
        if str(params.get('from', '')).startswith('stop_area:'):
            return {'journeys': [_check_journey('20261205T190000', '20261205T175500')]}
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


def streamed(navitia):
    """Fake `navitia_get_items` from a fake of `navitia_get`, counting its calls."""

    def items(url, prefix, params=None, headers=None):
        assert prefix == 'journeys.item'
        yield from navitia(url, params=params, headers=headers)['journeys']

    return items


@pytest.fixture
def fakes():
    redis = FakeRedis()
    with (
        mock.patch.object(search, 'redis_client', return_value=redis),
        mock.patch.object(search, 'navitia_get', side_effect=_navitia) as navitia,
        mock.patch.object(search, 'navitia_get_items', side_effect=streamed(navitia)),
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


HUB_PARAMS = {'lon': GRENOBLE[0], 'lat': GRENOBLE[1]}
SEARCH = {'origin': ORIGIN, 'date': '2026-12-05'}


def _propose_hub(client):
    # a search starts from a hub proposed by /itinevert/hubs
    client.get('/itinevert/hubs', params=HUB_PARAMS, status=200)


def test_reachable(client, access, fakes):
    waypoint, route, _ = access
    _propose_hub(client)
    calls = fakes.call_count
    body = client.get('/itinevert/reachable', params=SEARCH, status=200).json
    assert body['origin_name'] == 'Grenoble'
    assert (body['origin_lon'], body['origin_lat']) == GRENOBLE
    assert body['origin_insee'] == '38185'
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
    assert fakes.call_count == calls + 3
    journeys = [c for c in fakes.call_args_list if c.args[0].endswith('/journeys')]
    # from the position of the hub, in the windows of the day
    position = f'{GRENOBLE[0]};{GRENOBLE[1]}'
    assert journeys[0].kwargs['params'] == {
        'from': position,
        'datetime': '20261205T060000',
        'datetime_represents': 'departure',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }
    assert journeys[1].kwargs['params'] == {
        'to': position,
        'datetime': '20261205T210000',
        'datetime_represents': 'arrival',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }

    # another Saturday of the class: from the cache
    params = {**SEARCH, 'date': '2026-12-12'}
    body = client.get('/itinevert/reachable', params=params, status=200).json
    assert body['computed_on'] == '2026-12-05'
    assert fakes.call_count == calls + 3


def test_reachable_invalid(client, fakes):
    # not a hub proposed
    client.get('/itinevert/reachable', params=SEARCH, status=400)
    _propose_hub(client)
    for invalid in (
        {'origin': 'admin:fr:38185'},
        {'origin': 'stop_area:elsewhere'},
        {'date': '2026-13-05'},
        # past, after the end of the timetables
        {'date': '2026-12-01'},
        {'date': '2027-03-03'},
    ):
        client.get('/itinevert/reachable', params={**SEARCH, **invalid}, status=400)
    # a required parameter missing
    client.get('/itinevert/reachable', params={'origin': ORIGIN}, status=422)
    # no search computed
    assert not [c for c in fakes.call_args_list if c.args[0].endswith('/journeys')]


def test_reachable_nothing_found(client, fakes):
    def nothing(url, params=None, headers=None):
        if url.endswith('/journeys'):
            raise HTTPNotFound('no_solution')
        return _navitia(url, params, headers)

    fakes.side_effect = nothing
    _propose_hub(client)
    body = client.get('/itinevert/reachable', params=SEARCH, status=200).json
    assert body['routes'] == []


def test_hubs(client, fakes):
    params = {**HUB_PARAMS, 'date': '2026-12-05'}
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
    _propose_hub(client)
    client.get('/itinevert/reachable', params=SEARCH, status=200)
    params = {**HUB_PARAMS, 'date': '2026-12-12'}
    body = client.get('/itinevert/hubs', params=params, status=200).json
    assert body['hubs'][0]['cached'] is True


def test_search_waits_for_the_one_computing(client, fakes, monkeypatch):
    _propose_hub(client)
    calls = fakes.call_count
    redis = search.redis_client()
    key = search._search_key(ORIGIN, search.day_class(DAY, '38185'))
    redis.set(f'{key}:lock', 1)
    monkeypatch.setattr(search, 'LOCK_WAIT', 0)
    monkeypatch.setattr(search.time, 'sleep', lambda s: None)
    with pytest.raises(search.HTTPServiceUnavailable):
        search.search_stop_times(ORIGIN, DAY)
    assert fakes.call_count == calls


def test_windows(monkeypatch):
    assert search.windows() == (
        ('060000', '110000', 5 * 3600),
        ('160000', '210000', 5 * 3600),
    )
    monkeypatch.setenv('ITINEVERT_OUTBOUND_WINDOW', '05:30-12:00')
    # an invalid setting: the default
    monkeypatch.setenv('ITINEVERT_RETURN_WINDOW', '21:00-16:00')
    assert search.windows() == (
        ('053000', '120000', 6 * 3600 + 1800),
        ('160000', '210000', 5 * 3600),
    )


def test_max_transfers(monkeypatch):
    assert search.max_transfers() == 3
    monkeypatch.setenv('ITINEVERT_MAX_TRANSFERS', '2')
    assert search.max_transfers() == 2
    monkeypatch.setenv('ITINEVERT_MAX_TRANSFERS', 'many')
    assert search.max_transfers() == 3


def test_navitia_answer_parsed_while_read(monkeypatch):
    body = json.dumps({'journeys': [{'id': 1}, {'id': 2}], 'links': []}).encode()

    class Response:
        ok = True
        raw = io.BytesIO(body)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(navitia_views.requests, 'get', lambda *a, **k: Response())
    monkeypatch.setattr(navitia_views, 'consume_navitia_budget', lambda: None)
    items = navitia_views.navitia_get_items('url', 'journeys.item')
    assert [item['id'] for item in items] == [1, 2]


def test_route_listing_of_a_search(client, session, access, fakes):
    _, route, reverse = access
    reset_search_index(session)
    itv = f'{ORIGIN},2026-12-05'
    _propose_hub(client)
    calls = fakes.call_count
    # the search not computed yet: the listing does not call Navitia
    client.get('/routes', params={'itv': itv}, status=400)
    assert fakes.call_count == calls

    client.get('/itinevert/reachable', params=SEARCH, status=200)
    body = client.get('/routes', params={'itv': itv}, status=200).json
    assert sorted(d['document_id'] for d in body['documents']) == sorted(
        [route.document_id, reverse.document_id]
    )
    assert body['total'] == 2
    # with the filters of the topoguide
    body = client.get('/routes', params={'itv': itv, 'act': 'skitouring'}).json
    assert body['total'] == 0
    client.get('/routes', params={'itv': 'stop_area:1'}, status=400)


def _check_params(waypoint, **more):
    return {**SEARCH, 'waypoint': waypoint.document_id, **more}


def _check_calls(fakes):
    return [
        c
        for c in fakes.call_args_list
        if c.args[0].endswith('/journeys')
        and 'to' in c.kwargs['params']
        and 'from' in c.kwargs['params']
    ]


def test_check(client, access, fakes):
    waypoint, _, _ = access
    _propose_hub(client)
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    # 08:27 + 8 minutes of walk, 17:55 - 8 minutes
    assert body == {
        'origin': ORIGIN,
        'date': '2026-12-05',
        'waypoint': waypoint.document_id,
        'return_waypoint': waypoint.document_id,
        'arrival': 8 * 60 + 35,
        'departure': 17 * 60 + 47,
        'time_on_site': 17 * 60 + 47 - (8 * 60 + 35),
        'outbound': {'departure': 7 * 60 + 30, 'arrival': 8 * 60 + 27, 'transfers': 1},
        'return': {'departure': 17 * 60 + 55, 'arrival': 19 * 60, 'transfers': 1},
    }
    # the coverage (end of the timetables) and the two journeys
    assert fakes.call_count == calls + 3
    position = f'{GRENOBLE[0]};{GRENOBLE[1]}'
    out, back = [c.kwargs['params'] for c in _check_calls(fakes)]
    assert out == {
        'from': position,
        'to': 'stop_area:1',
        'datetime': '20261205T060000',
        'datetime_represents': 'departure',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }
    assert back == {
        'from': 'stop_area:1',
        'to': position,
        'datetime': '20261205T210000',
        'datetime_represents': 'arrival',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }
    # cached: no new call
    client.get('/itinevert/check', params=_check_params(waypoint), status=200)
    assert fakes.call_count == calls + 3


def test_check_best_journeys(client, access, fakes):
    waypoint, _, _ = access
    _propose_hub(client)

    def two(url, params=None, headers=None):
        if url.endswith('/journeys'):
            if params['datetime_represents'] == 'departure':
                return {
                    'journeys': [
                        _check_journey('20261205T093000', '20261205T080000', 0),
                        _check_journey('20261205T090000', '20261205T074500', 2),
                    ]
                }
            return {
                'journeys': [
                    _check_journey('20261205T190000', '20261205T170000', 0),
                    _check_journey('20261205T200000', '20261205T180000', 3),
                ]
            }
        return _navitia(url, params, headers)

    fakes.side_effect = two
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    assert body['outbound'] == {
        'departure': 7 * 60 + 45,
        'arrival': 9 * 60,
        'transfers': 2,
    }
    assert body['return'] == {
        'departure': 18 * 60,
        'arrival': 20 * 60,
        'transfers': 3,
    }
    assert body['arrival'] == 9 * 60 + 8
    assert body['departure'] == 18 * 60 - 8


def test_check_one_side_without_solution(client, access, fakes):
    waypoint, _, _ = access
    _propose_hub(client)

    def no_return(url, params=None, headers=None):
        if url.endswith('/journeys') and params['datetime_represents'] == 'arrival':
            raise HTTPNotFound('no_solution')
        return _navitia(url, params, headers)

    fakes.side_effect = no_return
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    assert body['arrival'] == 8 * 60 + 35
    assert body['departure'] is None
    assert body['time_on_site'] is None
    assert body['return'] is None
    assert body['outbound'] is not None


def _add_stop_areas(session, waypoint, *areas):
    """Link stop areas (Navitia id, km) to the waypoint."""
    for navitia_id, km in areas:
        stoparea = Stoparea(
            navitia_id=navitia_id,
            stoparea_name=navitia_id,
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
                distance=km,
            )
        )
    session.flush()


def _unserved(*unserved, empty=()):
    """Fake Navitia: the stop areas without service (404 or empty answer)."""

    def answer(url, params=None, headers=None):
        if url.endswith('/journeys'):
            area = next(
                v for v in (params['to'], params['from']) if v.startswith('stop_area:')
            )
            if area in unserved:
                raise HTTPNotFound('no_destination')
            if area in empty:
                return {}
        return _navitia(url, params, headers)

    return answer


def test_closest_stop_areas(access, session):
    waypoint, _, _ = access
    # more candidates than the limit
    _add_stop_areas(
        session,
        waypoint,
        ('stop_area:3', 1.5),
        ('stop_area:2', 1.0),
        ('stop_area:1', 2.0),
        ('stop_area:4', 3.0),
    )
    assert search._closest_stop_areas(waypoint.document_id) == [
        ('stop_area:1', 0.5),
        ('stop_area:2', 1.0),
        ('stop_area:3', 1.5),
    ]
    assert len(search._closest_stop_areas(waypoint.document_id, limit=10)) == 4
    with pytest.raises(search.HTTPBadRequest):
        search._closest_stop_areas(999999999)


def test_check_next_candidate_when_not_served(client, access, session, fakes):
    waypoint, _, _ = access
    _add_stop_areas(session, waypoint, ('stop_area:2', 2.0))
    _propose_hub(client)
    fakes.side_effect = _unserved('stop_area:1')
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    # the walk of the second stop area: 2 km
    walk = search.walking_minutes(2.0)
    assert walk > search.walking_minutes(0.5)
    assert body['arrival'] == 8 * 60 + 27 + walk
    assert body['departure'] == 17 * 60 + 55 - walk
    assert body['outbound'] is not None
    assert body['return'] is not None
    # the coverage, then 2 requests for each direction
    assert fakes.call_count == calls + 5
    tried = [
        (c.kwargs['params'].get('to'), c.kwargs['params'].get('from'))
        for c in _check_calls(fakes)
    ]
    assert tried[0][0] == 'stop_area:1'
    assert tried[1][0] == 'stop_area:2'
    assert tried[2][1] == 'stop_area:1'
    assert tried[3][1] == 'stop_area:2'


def test_check_no_candidate_served(client, access, session, fakes):
    waypoint, _, _ = access
    _add_stop_areas(
        session,
        waypoint,
        ('stop_area:2', 1.0),
        ('stop_area:3', 1.5),
        ('stop_area:4', 2.0),
    )
    _propose_hub(client)
    fakes.side_effect = _unserved('stop_area:1', 'stop_area:2', empty=('stop_area:3',))
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    assert body['arrival'] is None
    assert body['departure'] is None
    assert body['time_on_site'] is None
    assert body['outbound'] is None
    assert body['return'] is None
    # the coverage, then the 3 closest candidates for each direction
    assert fakes.call_count == calls + 7
    assert not any(
        'stop_area:4' in (c.kwargs['params'].get('to'), c.kwargs['params'].get('from'))
        for c in _check_calls(fakes)
    )


def test_check_duplicate_navitia_id_tried_once(client, access, session, fakes):
    waypoint, _, _ = access
    # another row of the same Navitia id, farther
    _add_stop_areas(session, waypoint, ('stop_area:1', 0.9))
    _propose_hub(client)
    fakes.side_effect = _unserved('stop_area:1')
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    assert body['outbound'] is None
    assert body['return'] is None
    assert fakes.call_count == calls + 3


def test_check_invalid(client, access, fakes):
    waypoint, _, _ = access
    params = _check_params(waypoint)
    # not a hub proposed
    client.get('/itinevert/check', params=params, status=400)
    _propose_hub(client)
    for invalid in (
        {'origin': 'admin:fr:38185'},
        {'origin': 'stop_area:elsewhere'},
        {'date': '2026-13-05'},
        {'date': '2026-12-01'},
        {'date': '2027-03-03'},
        # a waypoint without stop area
        {'waypoint': 999999999},
        {'return_waypoint': 999999999},
    ):
        client.get('/itinevert/check', params={**params, **invalid}, status=400)
    client.get('/itinevert/check', params=SEARCH, status=422)
    assert not _check_calls(fakes)
