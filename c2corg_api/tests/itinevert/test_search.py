"""The search with the database, Navitia and Redis replaced by fakes."""

import io
import json
import math
from datetime import date
from unittest import mock

import pytest

from c2corg_api.httpexceptions import HTTPBadRequest, HTTPNotFound
from c2corg_api.itinevert import reachability, search
from c2corg_api.models.area import Area
from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint import Waypoint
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
    if url.endswith('/journeys'):
        if 'to' in params and 'from' in params:
            # the check of an access: the outbound, then the return
            if params['datetime_represents'] == 'departure':
                return {
                    'journeys': [_check_journey('20261205T082700', '20261205T073000')]
                }
            return {'journeys': [_check_journey('20261205T190000', '20261205T175500')]}
        if 'from' in params:
            return {'journeys': [_journey('to', '20261205T082700')]}
        return {'journeys': [_journey('from', '20261205T175500')]}
    if url.endswith('/stop_areas') and params.get('distance') == (
        search.DESIGNATED_STOP_RADIUS
    ):
        # around a hub chosen by the members: a bus stop at the point, in
        # Grenoble west of 5.8, in another town east of it
        lon, lat = (float(v) for v in url.split('/coords/')[1].split('/')[0].split(';'))
        return {
            'stop_areas': [
                {
                    'id': f'stop_area:bus:{lon}',
                    'name': 'Arret de bus',
                    'coord': {'lon': str(lon), 'lat': str(lat)},
                    'administrative_regions': [
                        {'insee': '38185' if lon < 5.8 else '38421'}
                    ],
                    'lines': [
                        {
                            'id': f'bus:{i}',
                            'physical_modes': [
                                {'id': 'physical_mode:Bus', 'name': 'Bus'}
                            ],
                        }
                        for i in range(3)
                    ],
                }
            ]
        }
    if url.endswith('/stop_areas'):
        return {
            'stop_areas': [
                {
                    'id': ORIGIN,
                    'name': 'Grenoble',
                    'coord': {'lon': str(GRENOBLE[0]), 'lat': str(GRENOBLE[1])},
                    'administrative_regions': [{'insee': '38185'}],
                    'lines': [
                        {
                            'id': f'line:{i}',
                            'physical_modes': [
                                {'id': 'physical_mode:Train', 'name': 'Train'}
                            ],
                        }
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
    # the outbound and the return
    assert fakes.call_count == calls + 2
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
    assert fakes.call_count == calls + 2


def test_reachable_one_way(client, access, fakes):
    waypoint, route, _ = access
    _propose_hub(client)
    client.get('/itinevert/reachable', params=SEARCH, status=200)
    calls = fakes.call_count
    params = {**SEARCH, 'one_way': 'true'}
    body = client.get('/itinevert/reachable', params=params, status=200).json
    # from the same search: no call
    assert fakes.call_count == calls
    (found,) = [r for r in body['routes'] if r['id'] == route.document_id]
    assert found == {
        'id': route.document_id,
        'arrival': 8 * 60 + 35,
        'departure': None,
        'arrival_waypoint_id': waypoint.document_id,
        'departure_waypoint_id': None,
        'time_on_site': None,
        'duration': found['duration'],
    }


def test_route_arrival_by_any_access():
    waypoints = {
        1: reachability.Access(9 * 60, None),
        2: reachability.Access(8 * 60, 17 * 60),
        3: reachability.Access(None, 18 * 60),
    }
    best = reachability.route_arrival([1, 2, 3, 4], waypoints)
    assert (best.arrival, best.arrival_waypoint_id) == (8 * 60, 2)
    assert best.departure is None
    assert reachability.route_arrival([3, 4], waypoints).arrival is None


def test_reachable_invalid(client, fakes):
    # not a hub proposed
    client.get('/itinevert/reachable', params=SEARCH, status=400)
    _propose_hub(client)
    for invalid in (
        {'origin': 'admin:fr:38185'},
        {'origin': 'stop_area:elsewhere'},
        {'date': '2026-13-05'},
        # past, after the last day ahead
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
    # the distance to the address, in meters
    assert body['hubs'][0]['distance'] == pytest.approx(0, abs=1)
    calls = fakes.call_count
    # from the cache of the town
    client.get('/itinevert/hubs', params={**params, 'insee': '38185'}, status=200)
    assert fakes.call_count == calls


def test_hubs_ile_de_france_asks_the_long_distance_lines(client, fakes):
    with mock.patch.object(search, 'get_coverage', return_value='fr-idf'):
        client.get('/itinevert/hubs', params=HUB_PARAMS, status=200)
    calls = [(c.args[0], c.kwargs['params']) for c in fakes.call_args_list]
    assert [url.split('/coords')[0].split('/')[-1] for url, _ in calls] == [
        'fr-idf',
        'fr-ne',
    ]
    assert calls[0][1]['distance'] == 5000
    # the other coverage does not know every physical mode
    assert calls[1][1]['filter'] == 'physical_mode.id=physical_mode:Train'


def test_hubs_one_call_elsewhere(client, fakes):
    client.get('/itinevert/hubs', params=HUB_PARAMS, status=200)
    assert fakes.call_count == 1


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


def test_max_days_ahead(monkeypatch):
    today = date(2026, 12, 2)
    assert search.max_days_ahead() == 90
    search.check_date(date(2027, 3, 2), today)
    with pytest.raises(HTTPBadRequest):
        search.check_date(date(2027, 3, 3), today)
    with pytest.raises(HTTPBadRequest):
        search.check_date(date(2026, 12, 1), today)
    monkeypatch.setenv('ITINEVERT_MAX_DAYS_AHEAD', '10')
    assert search.max_days_ahead() == 10
    search.check_date(date(2026, 12, 12), today)
    with pytest.raises(HTTPBadRequest):
        search.check_date(date(2026, 12, 13), today)
    # an invalid setting: the default
    monkeypatch.setenv('ITINEVERT_MAX_DAYS_AHEAD', 'far')
    assert search.max_days_ahead() == 90


def test_reachable_date_out_of_navitia_data(client, fakes):
    # the safety net: Navitia refuses the date, nothing is cached
    def refused(url, params=None, headers=None):
        if url.endswith('/journeys'):
            raise HTTPNotFound('date_out_of_bounds')
        return _navitia(url, params, headers)

    fakes.side_effect = refused
    _propose_hub(client)
    response = client.get('/itinevert/reachable', params=SEARCH, status=400)
    assert response.json['errors'][0]['description'] == 'date_out_of_range'
    redis = search.redis_client()
    assert not [k for k in redis.data if ':search:' in k]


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
    client.get('/routes', params={'itv': f'{itv},return'}, status=400)


def test_route_listing_of_a_one_way_search(client, session, access, fakes):
    _, route, reverse = access
    reset_search_index(session)
    _propose_hub(client)
    client.get('/itinevert/reachable', params=SEARCH, status=200)
    calls = fakes.call_count
    body = client.get('/routes', params={'itv': f'{ORIGIN},2026-12-05,oneway'}).json
    assert sorted(d['document_id'] for d in body['documents']) == sorted(
        [route.document_id, reverse.document_id]
    )
    # the same search: no call
    assert fakes.call_count == calls


def _check_params(waypoint, **more):
    return {
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
        'waypoint': waypoint.document_id,
        **more,
    }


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
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    # 08:27 + 8 minutes of walk, 17:55 - 8 minutes
    assert body == {
        'lon': GRENOBLE[0],
        'lat': GRENOBLE[1],
        'date': '2026-12-05',
        'waypoint': waypoint.document_id,
        'return_waypoint': waypoint.document_id,
        'arrival': 8 * 60 + 35,
        'departure': 17 * 60 + 47,
        'time_on_site': 17 * 60 + 47 - (8 * 60 + 35),
        'outbound': {
            'departure': 7 * 60 + 30,
            'arrival': 8 * 60 + 27,
            'transfers': 1,
            'sections': [],
        },
        'return': {
            'departure': 17 * 60 + 55,
            'arrival': 19 * 60,
            'transfers': 1,
            'sections': [],
        },
        'one_way': False,
    }
    # the two journeys, from and to the address
    assert fakes.call_count == calls + 2
    position = f'{GRENOBLE[0]};{GRENOBLE[1]}'
    out, back = [c.kwargs['params'] for c in _check_calls(fakes)]
    assert out == {
        'from': position,
        'to': out['to'],
        'datetime': '20261205T060000',
        'datetime_represents': 'departure',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }
    assert back == {
        'from': back['from'],
        'to': position,
        'datetime': '20261205T210000',
        'datetime_represents': 'arrival',
        'max_duration': 5 * 3600,
        'max_nb_transfers': 3,
    }
    # not cached: the same check calls Navitia again
    client.get('/itinevert/check', params=_check_params(waypoint), status=200)
    assert fakes.call_count == calls + 4
    assert not [k for k in search.redis_client().data if ':check:' in k]


def test_check_best_journeys(client, access, fakes):
    waypoint, _, _ = access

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
        'sections': [],
    }
    assert body['return'] == {
        'departure': 18 * 60,
        'arrival': 20 * 60,
        'transfers': 3,
        'sections': [],
    }
    assert body['arrival'] == 9 * 60 + 8
    assert body['departure'] == 18 * 60 - 8


def test_check_one_way(client, access, fakes):
    waypoint, _, _ = access
    calls = fakes.call_count
    params = _check_params(waypoint, one_way='true')
    body = client.get('/itinevert/check', params=params, status=200).json
    # the outbound alone: one call
    assert fakes.call_count == calls + 1
    assert body['one_way'] is True
    assert body['arrival'] == 8 * 60 + 35
    assert body['departure'] is None
    assert body['time_on_site'] is None
    assert body['return'] is None


def test_check_sections(client, access, fakes):
    waypoint, _, _ = access
    outbound = {
        **_check_journey('20261205T082700', '20261205T073000'),
        'sections': [
            {
                'type': 'street_network',
                'mode': 'walking',
                'departure_date_time': '20261205T073000',
                'arrival_date_time': '20261205T073600',
                'from': {'name': 'Rue Lesdiguières'},
                'to': {'name': 'Gare de Grenoble'},
                'geojson': {'coordinates': [[5.7246, 45.1871], [5.714631, 45.191402]]},
            },
            {'type': 'waiting', 'duration': 240},
            {
                'type': 'public_transport',
                'departure_date_time': '20261205T074000',
                'arrival_date_time': '20261205T082700',
                'from': {'name': 'Gare de Grenoble'},
                'to': {'name': 'Arret'},
                'display_informations': {
                    'code': 'C',
                    'commercial_mode': 'TER',
                    'physical_mode': 'Train régional',
                    'network': 'TER Auvergne-Rhône-Alpes',
                    'direction': 'Chambéry',
                    'color': '0055A4',
                    'text_color': 'FFFFFF',
                },
                # a line without shape: from stop to stop
                'geojson': {'coordinates': []},
                'stop_date_times': [
                    {'stop_point': {'coord': {'lon': '5.7146', 'lat': '45.1914'}}},
                    {
                        'stop_point': {
                            'coord': {'lon': str(STOP[0]), 'lat': str(STOP[1])}
                        }
                    },
                ],
            },
        ],
    }

    def with_sections(url, params=None, headers=None):
        if (
            url.endswith('/journeys')
            and 'to' in params
            and params['datetime_represents'] == 'departure'
        ):
            return {'journeys': [outbound]}
        return _navitia(url, params, headers)

    fakes.side_effect = with_sections
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    walk, train = body['outbound']['sections']
    assert walk == {
        'type': 'street_network',
        'mode': 'walking',
        'departure': 7 * 60 + 30,
        'arrival': 7 * 60 + 36,
        'from_name': 'Rue Lesdiguières',
        'to_name': 'Gare de Grenoble',
        'line': None,
        'commercial_mode': None,
        'physical_mode': None,
        'network': None,
        'direction': None,
        'color': None,
        'text_color': None,
        'coordinates': [[5.7246, 45.1871], [5.71463, 45.1914]],
    }
    assert train['line'] == 'C'
    assert train['commercial_mode'] == 'TER'
    assert train['color'] == '0055A4'
    assert (train['departure'], train['arrival']) == (7 * 60 + 40, 8 * 60 + 27)
    assert train['coordinates'] == [[5.7146, 45.1914], list(STOP)]


def test_check_one_side_without_solution(client, access, fakes):
    waypoint, _, _ = access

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


def test_check_by_the_position_of_the_stop_area(client, access, fakes):
    waypoint, _, _ = access
    client.get('/itinevert/check', params=_check_params(waypoint), status=200)
    out, back = [c.kwargs['params'] for c in _check_calls(fakes)]
    position = f'{GRENOBLE[0]};{GRENOBLE[1]}'
    for param in (out['to'], back['from']):
        lon, lat = (float(v) for v in param.split(';'))
        assert lon == pytest.approx(STOP[0], abs=1e-4)
        assert lat == pytest.approx(STOP[1], abs=1e-4)
    assert out['from'] == back['to'] == position


def test_check_stop_area_without_service(client, access, fakes):
    waypoint, _, _ = access

    def nothing(url, params=None, headers=None):
        if url.endswith('/journeys'):
            raise HTTPNotFound('no_destination')
        return _navitia(url, params, headers)

    fakes.side_effect = nothing
    calls = fakes.call_count
    body = client.get('/itinevert/check', params=_check_params(waypoint)).json
    assert body['arrival'] is None
    assert body['departure'] is None
    assert body['outbound'] is None
    assert body['return'] is None
    # one request per direction, no retry
    assert fakes.call_count == calls + 2


def test_check_invalid(client, access, fakes):
    waypoint, _, _ = access
    params = _check_params(waypoint)
    for invalid in (
        {'lon': 181},
        {'lon': -181},
        {'lat': 91},
        {'lat': -91},
        {'date': '2026-13-05'},
        {'date': '2026-12-01'},
        {'date': '2027-03-03'},
        # a waypoint without stop area
        {'waypoint': 999999999},
        {'return_waypoint': 999999999},
    ):
        client.get('/itinevert/check', params={**params, **invalid}, status=400)
    # no position
    client.get('/itinevert/check', params=SEARCH, status=422)
    assert not _check_calls(fakes)


def test_check_invalid_position(client, access, fakes):
    waypoint, _, _ = access
    params = _check_params(waypoint, lon=200)
    response = client.get('/itinevert/check', params=params, status=400)
    assert response.json['errors'][0]['description'] == 'invalid_position'


def test_check_without_coverage(client, access, fakes):
    waypoint, _, _ = access
    with mock.patch.object(search, 'get_coverage', return_value=None):
        response = client.get(
            '/itinevert/check', params=_check_params(waypoint), status=400
        )
    assert response.json['errors'][0]['description'] == 'no_coverage'
    assert not _check_calls(fakes)


def test_check_date_out_of_range(client, access, fakes):
    waypoint, _, _ = access
    response = client.get(
        '/itinevert/check',
        params=_check_params(waypoint, date='2027-03-03'),
        status=400,
    )
    assert response.json['errors'][0]['description'] == 'date_out_of_range'
    assert not _check_calls(fakes)


def _mercator(lon, lat):
    x = math.radians(lon) * 6378137
    y = math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * 6378137
    return f'SRID=3857;POINT({x} {y})'


def _article(session, title, categories=('soft_mobility',), article_type='collab'):
    article = Article(
        categories=list(categories),
        activities=['hiking'],
        article_type=article_type,
        locales=[DocumentLocale(lang='fr', title=title)],
    )
    session.add(article)
    session.flush()
    return article


@pytest.fixture
def hubs_article(session):
    """A page of a town: `choose` associates an access waypoint to it (or to
    another article), served by the train and the bus unless told."""
    page = _article(session, "Depuis Grenoble - Changer d'approche")

    def choose(
        lon,
        lat,
        waypoint_type='access',
        article_parent=False,
        article=None,
        transports=('train', 'bus'),
    ):
        waypoint = Waypoint(
            waypoint_type=waypoint_type,
            elevation=200,
            public_transportation_types=list(transports),
            geometry=DocumentGeometry(geom=_mercator(lon, lat)),
            locales=[DocumentLocale(lang='fr', title='Pole')],
        )
        session.add(waypoint)
        session.flush()
        linked = article or page
        parent, child = (linked, waypoint) if article_parent else (waypoint, linked)
        session.add(Association.create(parent, child))
        session.flush()
        return waypoint

    return choose


def test_designated_points(hubs_article):
    near = hubs_article(5.72, 45.19)
    other = hubs_article(5.70, 45.18, article_parent=True)
    # not an access, too far
    hubs_article(5.71, 45.19, waypoint_type='summit')
    hubs_article(6.5, 45.19)
    points = search.designated_points(*GRENOBLE)
    assert [p[0] for p in points] == [near.document_id, other.document_id]
    assert points[0][1:3] == pytest.approx((5.72, 45.19))


def test_designated_points_served_by_public_transport_only(hubs_article):
    # the start of an outing the page also links: no hub
    hubs_article(5.72, 45.19, transports=())
    bus = hubs_article(5.73, 45.19, transports=('bus',))
    assert [p[0] for p in search.designated_points(*GRENOBLE)] == [bus.document_id]


def test_designated_points_of_the_pages_of_the_towns_only(session, hubs_article):
    # the stops of a line, a personal article, an article of another category
    hubs_article(5.72, 45.19, article=_article(session, '[Ligne TC] Bus T64'))
    hubs_article(
        5.72, 45.19, article=_article(session, 'Mes sorties', article_type='personal')
    )
    hubs_article(5.72, 45.19, article=_article(session, 'Gear', categories=['gear']))
    assert search.designated_points(*GRENOBLE) == []


def test_hubs_chosen_by_the_members(client, fakes, hubs_article):
    # at the station (a gate): no call more; a bus stop away from it: one
    hubs_article(GRENOBLE[0] + 0.001, GRENOBLE[1])
    hubs_article(5.75, 45.17)
    body = client.get('/itinevert/hubs', params=HUB_PARAMS, status=200).json
    assert [(h['id'], h['lines']) for h in body['hubs']] == [
        (ORIGIN, 12),
        ('stop_area:bus:5.75', 3),
    ]
    # the page of the town, for the town pages of the interface
    page = search.designated_points(*GRENOBLE)[0][3]
    assert [h.get('page') for h in body['hubs']] == [page, page]
    assert fakes.call_count == 2
    # the search can start from the bus stop
    assert search.known_hub('stop_area:bus:5.75')['insee'] == '38185'
    # from the cache of the town
    client.get('/itinevert/hubs', params={**HUB_PARAMS, 'insee': '38185'}, status=200)
    assert fakes.call_count == 2


def test_hubs_chosen_in_another_town_ignored(client, fakes, hubs_article):
    hubs_article(5.85, 45.2)
    body = client.get('/itinevert/hubs', params=HUB_PARAMS, status=200).json
    # the gates of the rule
    assert [h['id'] for h in body['hubs']] == [ORIGIN]


def test_hubs_computed_again_when_the_members_change_them(client, fakes, hubs_article):
    params = {**HUB_PARAMS, 'insee': '38185'}
    client.get('/itinevert/hubs', params=params, status=200)
    calls = fakes.call_count
    hubs_article(5.75, 45.17)
    body = client.get('/itinevert/hubs', params=params, status=200).json
    assert fakes.call_count > calls
    assert 'stop_area:bus:5.75' in [h['id'] for h in body['hubs']]


def test_hubs_of_a_page(client, fakes, hubs_article):
    # the points of the page of a town, for its module of ideas
    hubs_article(GRENOBLE[0] + 0.001, GRENOBLE[1])
    hubs_article(5.75, 45.17)
    page = search.designated_points(*GRENOBLE)[0][3]
    body = client.get('/itinevert/hubs', params={'page': page}, status=200).json
    assert body['insee'] == '38185'
    assert {h['id'] for h in body['hubs']} == {ORIGIN, 'stop_area:bus:5.75'}
    assert {h['page'] for h in body['hubs']} == {page}
    calls = fakes.call_count
    # the town of the page is kept: its hubs come from the cache
    client.get('/itinevert/hubs', params={'page': page}, status=200)
    assert fakes.call_count == calls


def test_hubs_of_a_page_around_its_stations(client, fakes, hubs_article):
    # the station of the town, and the start of an outing far away served by
    # the bus (the ski resort of the page of Clermont-Ferrand): the centre is
    # the station, the start is no hub
    hubs_article(GRENOBLE[0] + 0.001, GRENOBLE[1])
    far = hubs_article(6.5, 45.4, transports=('bus',))
    page = search.designated_points(*GRENOBLE)[0][3]
    body = client.get('/itinevert/hubs', params={'page': page}, status=200).json
    assert body['insee'] == '38185'
    assert [h['id'] for h in body['hubs']] == [ORIGIN]
    assert far.document_id not in [p[0] for p in search.designated_points(*GRENOBLE)]


def test_hubs_of_a_page_without_station(client, fakes, hubs_article):
    # starts of outings only, one served by the bus: no town to find
    hubs_article(6.5, 45.4, transports=('bus',))
    hubs_article(6.6, 45.5, transports=())
    page = search._access_points(search.town_pages())[0][3]
    body = client.get('/itinevert/hubs', params={'page': page}, status=200).json
    assert body['hubs'] == []
    assert fakes.call_count == 0


def test_hubs_of_a_page_without_access(client, fakes, session):
    page = _article(session, 'Depuis Lyon')
    body = client.get(
        '/itinevert/hubs', params={'page': page.document_id}, status=200
    ).json
    assert body['hubs'] == []
    assert fakes.call_count == 0


def test_hubs_without_position_nor_page(client, fakes):
    client.get('/itinevert/hubs', status=400)
    assert fakes.call_count == 0
