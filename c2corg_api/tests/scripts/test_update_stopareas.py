from sqlalchemy import text

from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.waypoint import Waypoint as WaypointDocument
from c2corg_api.models.waypoint import WaypointLocale
from c2corg_api.scripts.navitia import update_stopareas as us

PARAMS = us.Params(max_distance=5000, walking_speed=1.12, max_stops=2)
WAYPOINT = us.Waypoint(document_id=1, lon=6.0, lat=45.0, coverage='fr-se')


class FakeNavitia(us.Navitia):
    """Answers by kind of call; a callable answer gets the path and params."""

    def __init__(self, answers):
        super().__init__('key')
        self.answers = answers
        self.paths = []

    def get(self, kind, path, params=None):
        self.calls[kind] += 1
        self.paths.append(path)
        answer = self.answers[kind]
        return answer(path, params) if callable(answer) else answer


def place(stop_id):
    return {
        'id': stop_id,
        'name': f'Stop {stop_id}',
        'embedded_type': 'stop_area',
        'stop_area': {'coord': {'lon': '6.01', 'lat': '45.01'}},
    }


def area(stop_id, *codes):
    return {
        'id': stop_id,
        'lines': [
            {
                'code': code,
                'name': f'Line {code}',
                'commercial_mode': {'name': 'Bus'},
                'network': {'name': 'Network'},
            }
            for code in codes
        ],
    }


def places_answer(areas):
    by_id = {a['id']: a for a in areas}
    return lambda path, params: {
        'places': [{'stop_area': by_id[path.rsplit('/', 1)[1]]}]
    }


def journey(duration):
    return {'journeys': [{'duration': duration}]}


def test_search_keeps_the_stops_bringing_a_new_line():
    navitia = FakeNavitia(
        {
            'places_nearby': {'places_nearby': [place('a'), place('b'), place('c')]},
            'places': places_answer([area('a', '1'), area('b', '1'), area('c', '2')]),
            'journeys': journey(600),
        }
    )
    stops = us.search_waypoint(navitia, us.LineCatalog(navitia), PARAMS, WAYPOINT)

    # b brings no new line
    assert [stop.navitia_id for stop in stops] == ['a', 'c']
    assert stops[0].lines[0].label == 'Bus 1 - Line 1'
    assert stops[0].distance_km == 0.67
    assert navitia.calls == {'places_nearby': 1, 'places': 3, 'journeys': 2}


def test_search_drops_the_stops_without_walking_path_or_too_far():
    navitia = FakeNavitia(
        {
            'places_nearby': {'places_nearby': [place('a'), place('b')]},
            'places': places_answer([area('a', '1'), area('b', '2')]),
            'journeys': lambda path, params: (
                None if params['from'] == 'a' else journey(PARAMS.max_duration + 1)
            ),
        }
    )
    assert us.search_waypoint(navitia, us.LineCatalog(navitia), PARAMS, WAYPOINT) == []


def test_a_stop_area_is_read_once():
    navitia = FakeNavitia(
        {
            'places_nearby': {'places_nearby': [place('a')]},
            'places': places_answer([area('a', '1')]),
            'journeys': journey(60),
        }
    )
    catalog = us.LineCatalog(navitia)
    us.search_waypoint(navitia, catalog, PARAMS, WAYPOINT)
    us.search_waypoint(navitia, catalog, PARAMS, WAYPOINT._replace(document_id=2))
    assert navitia.calls['places'] == 1


def test_a_coverage_read_whole_spares_the_stop_areas_calls():
    def pages(path, params):
        assert path == '/coverage/fr-se/stop_areas'
        assert params['depth'] == 3
        return {
            'pagination': {'total_result': 3},
            'stop_areas': [area(f'p{params["start_page"]}', '1')],
        }

    navitia = FakeNavitia({'stop_areas': pages, 'places': {'places': []}})
    catalog = us.LineCatalog(navitia, page_size=1)
    us.load_catalogs(catalog, [WAYPOINT, WAYPOINT._replace(document_id=2)], 'auto')

    assert navitia.calls == {'stop_areas': 3}
    assert catalog.lines('p2')[0].code == '1'
    assert navitia.calls['places'] == 0
    # missing from the coverage (a border): read alone
    assert catalog.lines('elsewhere') == ()
    assert navitia.calls['places'] == 1


def test_a_coverage_costing_more_than_its_waypoints_is_not_read_whole():
    navitia = FakeNavitia(
        {
            'stop_areas': {
                'pagination': {'total_result': 1000},
                'stop_areas': [],
            }
        }
    )
    us.load_catalogs(us.LineCatalog(navitia, page_size=10), [WAYPOINT], 'auto')
    # the first page only, to learn the size
    assert navitia.calls == {'stop_areas': 1}


def test_failed_waypoints_are_reported_and_the_run_stops_early():
    def nearby(path, params):
        raise us.NavitiaError('places_nearby: HTTP 429')

    navitia = FakeNavitia({'places_nearby': nearby})
    waypoints = [WAYPOINT._replace(document_id=i) for i in range(50)]
    results, failed = us.search_all(
        navitia, us.LineCatalog(navitia), PARAMS, waypoints, 1, 0.05
    )
    assert results == {}
    # stopped once over 5 % of 50: the waypoints left make no call
    assert len(failed) == 3
    assert navitia.calls['places_nearby'] == 3


def access_waypoint(session):
    waypoint = WaypointDocument(
        waypoint_type='access',
        elevation=1000,
        # an access waypoint keeps its links only with a position
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
    )
    waypoint.locales.append(WaypointLocale(lang='fr', title='Parking'))
    session.add(waypoint)
    session.flush()
    return waypoint.document_id


def insert_stop(connection, navitia_id, line, waypoint_id, distance):
    stoparea_id = connection.execute(
        text(
            """
            INSERT INTO guidebook.stopareas
                (navitia_id, stoparea_name, line, operator)
            VALUES (:navitia_id, 'Old name', :line, 'Old network')
            RETURNING stoparea_id
            """
        ),
        {'navitia_id': navitia_id, 'line': line},
    ).scalar_one()
    connection.execute(
        text(
            """
            INSERT INTO guidebook.waypoints_stopareas
                (stoparea_id, waypoint_id, distance)
            VALUES (:stoparea_id, :waypoint_id, :distance)
            """
        ),
        {'stoparea_id': stoparea_id, 'waypoint_id': waypoint_id, 'distance': distance},
    )


def stops_of(connection, waypoint_id):
    return connection.execute(
        text(
            """
            SELECT s.navitia_id, s.line, s.operator, ws.distance
            FROM guidebook.waypoints_stopareas ws
            JOIN guidebook.stopareas s ON s.stoparea_id = ws.stoparea_id
            WHERE ws.waypoint_id = :waypoint_id
            ORDER BY s.navitia_id, s.line
            """
        ),
        {'waypoint_id': waypoint_id},
    ).all()


def new_stop(navitia_id, *codes, distance_km=0.5):
    return us.Stop(
        navitia_id=navitia_id,
        name=f'Stop {navitia_id}',
        lon=6.0,
        lat=45.0,
        lines=tuple(us.Line('Bus', code, f'Line {code}', 'Network') for code in codes),
        distance_km=distance_km,
    )


def test_save_replaces_the_stops_of_the_waypoints_searched(session):
    searched = access_waypoint(session)
    failed = access_waypoint(session)
    connection = session.connection()
    insert_stop(connection, 'nav:gone', 'Bus 0 - Old', searched, 1.0)
    insert_stop(connection, 'nav:shared', 'Bus 1 - Old', searched, 1.0)
    # a waypoint not searched (its calls failed) keeps its stops; linked to
    # a stop area read again, it gets its current lines
    insert_stop(connection, 'nav:shared', 'Bus 1 - Old', failed, 2.0)
    insert_stop(connection, 'nav:other', 'Bus 9 - Old', failed, 3.0)

    summary = us.save(
        connection, {searched: [new_stop('nav:shared', '1', '2', distance_km=0.8)]}
    )

    assert stops_of(connection, searched) == [
        ('nav:shared', 'Bus 1 - Line 1', 'Network', 0.8),
        ('nav:shared', 'Bus 2 - Line 2', 'Network', 0.8),
    ]
    assert stops_of(connection, failed) == [
        ('nav:other', 'Bus 9 - Old', 'Old network', 3.0),
        ('nav:shared', 'Bus 1 - Line 1', 'Network', 2.0),
        ('nav:shared', 'Bus 2 - Line 2', 'Network', 2.0),
    ]
    assert not connection.execute(
        text("SELECT 1 FROM guidebook.stopareas WHERE navitia_id = 'nav:gone'")
    ).first()
    assert summary['lines'] == 2
    assert summary['links'] == 4


def test_save_empties_a_waypoint_without_stops_any_more(session):
    searched = access_waypoint(session)
    connection = session.connection()
    insert_stop(connection, 'nav:gone', 'Bus 0 - Old', searched, 1.0)

    us.save(connection, {searched: []})

    assert stops_of(connection, searched) == []


def test_threads_asking_the_same_stop_area_share_one_call():
    import threading

    started = threading.Event()
    release = threading.Event()

    def places(path, params):
        started.set()
        release.wait(5)
        return {'places': [{'stop_area': area('a', '1')}]}

    navitia = FakeNavitia({'places': places})
    catalog = us.LineCatalog(navitia)
    answers = []
    first = threading.Thread(target=lambda: answers.append(catalog.lines('a')))
    first.start()
    started.wait(5)
    # asked while the first read is in progress
    second = threading.Thread(target=lambda: answers.append(catalog.lines('a')))
    second.start()
    release.set()
    first.join(5)
    second.join(5)

    assert navitia.calls['places'] == 1
    assert [lines[0].code for lines in answers] == ['1', '1']


def test_a_temporary_failure_is_tried_again(monkeypatch):
    from unittest import mock

    answers = [
        mock.Mock(status_code=503, headers={}),
        mock.Mock(status_code=429, headers={'Retry-After': '2'}),
        mock.Mock(status_code=200, json=lambda: {'ok': True}),
    ]
    sleeps = []
    monkeypatch.setattr(us.time, 'sleep', sleeps.append)
    monkeypatch.setattr(us.requests.Session, 'get', lambda *a, **k: answers.pop(0))

    navitia = us.Navitia('key')
    assert navitia.get('places', '/places/a') == {'ok': True}
    assert sleeps == [us.RETRY_DELAY, 2]
    assert navitia.calls['places'] == 3


def test_a_refused_call_is_not_tried_again(monkeypatch):
    from unittest import mock

    import pytest

    monkeypatch.setattr(
        us.requests.Session,
        'get',
        lambda *a, **k: mock.Mock(status_code=401, headers={}),
    )
    navitia = us.Navitia('key')
    with pytest.raises(us.NavitiaError):
        navitia.get('places', '/places/a')
    assert navitia.calls['places'] == 1


def test_a_stop_area_of_several_coverages_gets_the_lines_of_all():
    def pages(path, params):
        coverage = path.split('/')[2]
        return {
            'pagination': {'total_result': 1},
            'stop_areas': [area('station', 'TER' if coverage == 'fr-se' else 'TGV')],
        }

    navitia = FakeNavitia({'stop_areas': pages})
    catalog = us.LineCatalog(navitia)
    catalog.load_coverage('fr-ne', 10)
    catalog.load_coverage('fr-se', 10)
    assert [line.code for line in catalog.lines('station')] == ['TGV', 'TER']


def test_an_unexpected_error_fails_its_waypoint():
    def nearby(path, params):
        raise AttributeError('unexpected answer')

    navitia = FakeNavitia({'places_nearby': nearby})
    results, failed = us.search_all(
        navitia, us.LineCatalog(navitia), PARAMS, [WAYPOINT], 1, 1
    )
    assert (results, failed) == ({}, [WAYPOINT.document_id])


def test_save_deletes_the_links_of_former_access_waypoints(session):
    former = access_waypoint(session)
    connection = session.connection()
    insert_stop(connection, 'nav:old', 'Bus 0 - Old', former, 1.0)
    connection.execute(
        text(
            "UPDATE guidebook.waypoints SET waypoint_type = 'summit' "
            'WHERE document_id = :id'
        ),
        {'id': former},
    )

    summary = us.save(connection, {})

    assert stops_of(connection, former) == []
    assert summary['links of former access waypoints deleted'] == 1


def map_area(stop_id, *line_ids, lon='6.1', lat='45.1'):
    return {
        'id': stop_id,
        'name': f'Stop {stop_id}',
        'coord': {'lon': lon, 'lat': lat},
        'lines': [{'id': i, 'code': i.upper(), 'name': f'Line {i}'} for i in line_ids],
    }


def test_the_coverages_of_the_map_are_read_whole_with_the_ids_of_the_lines():
    areas = {
        'fr-se': [map_area('station', 'ter'), map_area('nowhere', lon='0', lat='0')],
        'fr-sw': [map_area('station', 'ter', 'tgv')],
        'ch': [map_area('bern', 's1')],
    }

    def pages(path, params):
        found = areas[path.split('/')[2]]
        return {'pagination': {'total_result': len(found)}, 'stop_areas': found}

    navitia = FakeNavitia({'stop_areas': pages})
    catalog = us.LineCatalog(navitia)
    network = us.load_map(catalog)

    assert navitia.calls['stop_areas'] == len(us.MAP_COVERAGES)
    # without position, a stop area cannot be matched
    assert sorted(network.stops) == ['bern', 'station']
    station = network.stops['station']
    assert (station.region, station.line_ids) == ('fr-se', ('ter', 'tgv'))
    assert (station.lon, station.lat) == (6.1, 45.1)
    assert network.lines['s1'].region == 'ch'
    assert network.lines['s1'].code == 'S1'

    # read once: the search of the waypoints does not pay for them again
    us.load_catalogs(catalog, [WAYPOINT], 'auto')
    assert navitia.calls['stop_areas'] == len(us.MAP_COVERAGES)


def map_network(*stop_ids):
    network = us.MapNetwork()
    network.add('fr-se', [map_area(stop_id, 'a', 'b') for stop_id in stop_ids])
    return network


def test_save_map_replaces_the_former_stops_and_lines(session):
    import pytest

    connection = session.connection()
    us.save_map(connection, map_network('old', 'kept'))
    summary = us.save_map(connection, map_network('kept', 'new'))

    rows = connection.execute(
        text(
            'SELECT navitia_id, region, line_ids FROM guidebook.navitia_map_stops '
            'ORDER BY navitia_id'
        )
    ).all()
    assert [tuple(row) for row in rows] == [
        ('kept', 'fr-se', ['a', 'b']),
        ('new', 'fr-se', ['a', 'b']),
    ]
    assert summary == {'map stops': 2, 'map lines': 2}

    # an empty answer does not empty the map
    with pytest.raises(us.NavitiaError):
        us.save_map(connection, us.MapNetwork())


def test_map_only_leaves_the_waypoints_alone(monkeypatch):
    from unittest import mock

    monkeypatch.setenv('NAVITIA_API_KEY', 'key')
    monkeypatch.setenv('MAX_DISTANCE_WAYPOINT_TO_STOPAREA', '5000')
    monkeypatch.setenv('WALKING_SPEED', '1.12')
    monkeypatch.setenv('MAX_STOP_AREA_FOR_1_WAYPOINT', '5')
    with (
        mock.patch.object(us, 'setup_logging'),
        mock.patch.object(us, 'get_appsettings', return_value={}),
        mock.patch.object(us, 'engine_from_config'),
        mock.patch.object(us, 'load_map', return_value=map_network('a')) as load_map,
        mock.patch.object(us, 'read_waypoints') as read_waypoints,
        mock.patch.object(us, 'save_map', return_value={}) as save_map,
    ):
        assert us.main(['x', 'test.ini', '--map-only', '--dry-run']) == 0
        save_map.assert_not_called()
        assert us.main(['x', 'test.ini', '--map-only']) == 0
        save_map.assert_called_once()
        assert load_map.call_args.args[1] == us.MAP_COVERAGES
        # a trial on a region
        argv = ['x', 'test.ini', '--map-only', '--map-coverages', 'fr-se']
        assert us.main(argv) == 0
        assert load_map.call_args.args[1] == ['fr-se']
    read_waypoints.assert_not_called()


def test_load_map_reads_only_the_coverages_given():
    page = {'pagination': {'total_result': 1}, 'stop_areas': [map_area('a', 'l')]}
    navitia = FakeNavitia({'stop_areas': lambda path, params: page})
    network = us.load_map(us.LineCatalog(navitia), ['fr-se'])
    assert navitia.calls['stop_areas'] == 1
    assert network.stops['a'].region == 'fr-se'
