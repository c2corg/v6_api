from datetime import timedelta
from unittest import mock

import pytest
from sqlalchemy import func

from c2corg_api.models.association import Association
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.stoparea import NavitiaMapLine, NavitiaMapStop, Stoparea
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.transport import navitia
from c2corg_api.web import transport as transport_web

TODAY = navitia.paris_today()
TODAY_ISO = TODAY.isoformat()


def navitia_answers(stop_schedules=None, route_schedules=None, calls=None):
    """What Navitia answers, by kind of request."""

    def get_json(path, params=None):
        if calls is not None:
            calls.append(path)
        if path.startswith('/coord/'):
            return {'regions': ['fr-se']}
        if path.endswith('/stop_schedules'):
            return {'stop_schedules': stop_schedules or []}
        if path.endswith('/route_schedules'):
            return {'route_schedules': route_schedules or []}
        raise AssertionError('unexpected request ' + path)

    return get_json


def stop_schedule(code, line_id, times):
    return {
        'route': {'id': 'route:' + line_id, 'line': {'id': line_id}},
        'display_informations': {
            'code': code,
            'label': code,
            'name': 'Line ' + code,
            'color': 'AFCA0B',
            'text_color': 'FFFFFF',
            'network': 'Network',
            'commercial_mode': 'Coach',
            'direction': 'Annemasse',
        },
        'date_times': [
            {'date_time': TODAY.strftime('%Y%m%dT') + time + '00'} for time in times
        ],
    }


def route_schedule(direction, stops, trips):
    """stops: [(id, name)], trips: one list of 'HHMM' (or None) per trip."""
    rows = [
        {
            'stop_point': {
                'id': 'stop_point:' + stop_id,
                'name': name,
                'label': f'{name} (Annecy)',
                'stop_area': {'id': 'stop_area:' + stop_id},
            },
            'date_times': [
                {'date_time': TODAY.strftime('%Y%m%dT') + trip[index] + '00'}
                if trip[index]
                else {'date_time': ''}
                for trip in trips
            ],
        }
        for index, (stop_id, name) in enumerate(stops)
    ]
    return {
        'display_informations': {'direction': direction},
        'table': {'headers': [{} for _ in trips], 'rows': rows},
    }


def map_stop(navitia_id, name='Gare du lac'):
    return NavitiaMapStop(
        navitia_id=navitia_id,
        name=name,
        region='fr-se',
        lon=6.87,
        lat=45.92,
        line_ids=['line:A'],
    )


def map_line(navitia_id):
    return NavitiaMapLine(
        navitia_id=navitia_id,
        code='A',
        name='Annemasse - Sixt',
        network='Network',
        mode='Coach',
        region='fr-se',
    )


def no_cache(kind, key, creator):
    return creator()


def error_of(response):
    """The description of an error, as the application formats it."""
    return response.json['errors'][0]['description']


class TestTransportSchedules:
    @pytest.fixture(autouse=True)
    def documents(self, client, session):
        self.app = client
        self.session = session
        self._add_test_data()

    def _add_test_data(self):
        waypoint = Waypoint(waypoint_type='summit', elevation=2000)
        waypoint.locales.append(WaypointLocale(lang='fr', title='Parking du lac'))
        self.session.add(waypoint)
        route = Route(activities=['hiking'], elevation_max=2000)
        route.locales.append(RouteLocale(lang='fr', title='Tour du lac'))
        self.session.add(route)
        self.session.flush()
        self.session.add(Association.create(waypoint, route))
        self.session.add(
            Stoparea(
                stoparea_id=9101,
                navitia_id='stop_area:TEST:9101',
                stoparea_name='Gare du lac',
                line='A',
                operator='Operator',
            )
        )
        # outside the regions of the map: known by its access waypoint only
        self.session.add(
            Stoparea(
                stoparea_id=9102,
                navitia_id='stop_area:TEST:FAR',
                stoparea_name='Mairie',
                line='A',
                operator='Operator',
                geom=func.ST_Transform(
                    func.ST_SetSRID(func.ST_MakePoint(6.1234, 45.9012), 4326), 3857
                ),
            )
        )
        self.session.flush()
        self.session.add(
            WaypointStoparea(
                waypoint_id=waypoint.document_id, stoparea_id=9101, distance=0.7
            )
        )
        self.session.add_all([map_stop('stop_area:TEST:9101'), map_line('line:A')])
        self.waypoint_id = waypoint.document_id
        self.route_id = route.document_id
        # a request ends its session: what is only flushed would be rolled back
        self.session.commit()

    def _get(self, url, status=200, **answers):
        # no cache: a test must not see the timetables of another
        with (
            mock.patch.object(navitia, 'get_json', navitia_answers(**answers)),
            mock.patch.object(transport_web, 'cached', no_cache),
        ):
            return self.app.get(url, status=status)

    def test_stop_schedules(self):
        response = self._get(
            f'/transport/stops/schedules?date={TODAY_ISO}'
            '&navitia_id=stop_area:TEST:9101&lang=fr',
            stop_schedules=[
                stop_schedule('B', 'line:B', []),
                stop_schedule('A', 'line:A', ['0605', '1700']),
            ],
        )

        body = response.json
        assert body['first_day'] == TODAY_ISO
        assert body['last_day'] == (TODAY + timedelta(days=6)).isoformat()
        assert body['stop_area']['id'] == 'stop_area:TEST:9101'
        assert [line['code'] for line in body['lines']] == ['A', 'B']
        assert body['lines'][0]['departures'] == [
            {'time': time, 'days': [TODAY.isoweekday()], 'on_demand': False}
            for time in ('06:05', '17:00')
        ]
        assert body['next_date'] is None
        assert body['published'] is True
        assert response.headers['Cache-Control'] == 'public, max-age=3600'

    def test_stop_schedules_with_what_the_stop_leads_to(self):
        body = self._get(
            f'/transport/stops/schedules?date={TODAY_ISO}'
            '&navitia_id=stop_area:TEST:9101&lang=fr',
            stop_schedules=[stop_schedule('A', 'line:A', ['0605'])],
        ).json

        associations = body['associations']
        assert associations['waypoints'] == [
            {
                'document_id': self.waypoint_id,
                'title': 'Parking du lac',
                'waypoint_type': 'summit',
                'distance': 0.7,
            }
        ]
        assert associations['routes'] == [
            {'document_id': self.route_id, 'title': 'Tour du lac'}
        ]
        assert associations['outings'] == []

    @pytest.mark.parametrize(
        'url, code',
        [
            ('/transport/stops/schedules?navitia_id=stop_area:TEST:9101', 'stop'),
            ('/transport/lines/schedules?navitia_id=line:A', 'line'),
        ],
    )
    def test_an_id_navitia_does_not_have_any_more(self, url, code):
        gone = navitia.NavitiaError(404, 'unknown_object')
        with (
            mock.patch.object(navitia, 'get_json', side_effect=gone),
            mock.patch.object(transport_web, 'cached', no_cache),
        ):
            response = self.app.get(url, status=404)

        assert error_of(response) == f'unknown_{code}'

    def test_nothing_is_asked_for_an_id_that_is_not_on_the_map(self):
        # Navitia is paid per request, and anybody can send any id
        calls = []
        for url, code in (
            ('/transport/stops/schedules?navitia_id=stop_area:INVENTED', 'stop'),
            ('/transport/stops/schedules?navitia_id=line:A', 'stop'),
            ('/transport/lines/schedules?navitia_id=line:INVENTED', 'line'),
            ('/transport/lines/schedules?navitia_id=stop_area:TEST:9101', 'line'),
        ):
            response = self._get(url, status=404, calls=calls)
            assert error_of(response) == f'unknown_{code}'

        assert calls == []

    def test_a_stop_outside_the_regions_of_the_map(self):
        calls = []
        body = self._get(
            '/transport/stops/schedules?navitia_id=stop_area:TEST:FAR', calls=calls
        ).json

        assert body['stop_area']['name'] == 'Mairie'
        assert round(body['stop_area']['lon'], 4) == 6.1234
        # its region is asked first
        assert calls[0].startswith('/coord/6.12')
        assert len(calls) == 2

    def test_a_client_over_its_limit_only_gets_what_is_known(self):
        url = '/transport/lines/schedules?navitia_id=line:A'
        calls = []
        with mock.patch.object(transport_web, 'client_rate_limited', return_value=60):
            response = self._get(url, status=429, calls=calls)

            assert error_of(response) == 'too_many_timetables'
            assert response.headers['Retry-After'] == '60'
            assert calls == []
            # already in the cache: not counted
            known = {
                'published': True,
                'directions': [],
                'stop_area_ids': [],
                'first_day': TODAY_ISO,
                'last_day': TODAY_ISO,
                'next_date': None,
            }
            with mock.patch.object(
                transport_web, 'cached', lambda kind, key, creator: known
            ):
                self.app.get(url, status=200)

    def test_the_navitia_id_is_required(self):
        self.app.get('/transport/stops/schedules', status=422)
        self.app.get('/transport/lines/schedules', status=422)

    def test_the_next_day_of_service_is_searched_when_asked_for(self):
        calls = []
        url = (
            f'/transport/stops/schedules?date={TODAY_ISO}'
            '&navitia_id=stop_area:TEST:9101'
        )
        answers = {'stop_schedules': [stop_schedule('A', 'line:A', [])]}

        assert self._get(url, calls=calls, **answers).json['next_date'] is None
        assert len(calls) == 1
        self._get(url + '&search_next=true', calls=calls, **answers)
        assert len(calls) == 3

    def test_line_schedules(self):
        body = self._get(
            f'/transport/lines/schedules?date={TODAY_ISO}&navitia_id=line:A&lang=fr',
            route_schedules=[
                route_schedule(
                    'Annemasse',
                    [('TEST:9101', 'Gare du lac'), ('TEST:9102', 'Mairie')],
                    [['0605', '0615'], ['1700', None]],
                )
            ],
        ).json

        assert body['line']['line_id'] == 'line:A'
        assert body['line']['network'] == 'Network'
        assert body['directions'][0]['direction'] == 'Annemasse'
        assert body['directions'][0]['stops'][0]['label'] == 'Gare du lac (Annecy)'
        assert [trip['times'] for trip in body['directions'][0]['trips']] == [
            ['06:05', '06:15'],
            ['17:00', None],
        ]
        assert body['associations']['routes'][0]['title'] == 'Tour du lac'

    def test_invalid_language(self):
        # checked by FastAPI, as the typed parameters of the other routes
        self.app.get('/transport/stops/schedules?navitia_id=a&lang=xx', status=422)

    @pytest.mark.parametrize(
        'date', ['26/10/2026', '20261026', '2999-01-01', '2000-01-01']
    )
    def test_invalid_date(self, date):
        response = self.app.get(
            f'/transport/stops/schedules?navitia_id=a&date={date}',
            status=400,
        )

        assert response.json['errors'][0]['name'] == 'date'

    def test_errors_of_navitia_are_errors_of_the_api(self):
        for status in (429, 502, 503, 504):

            def failing(path, params=None, status=status):
                raise navitia.NavitiaError(status, 'failure')

            with (
                mock.patch.object(navitia, 'get_json', failing),
                mock.patch.object(transport_web, 'cached', no_cache),
            ):
                response = self.app.get(
                    '/transport/stops/schedules?navitia_id=stop_area:TEST:9101',
                    status=status,
                )
            assert error_of(response) == 'failure'

    def test_the_answer_is_kept_for_the_next_click(self):
        calls = []
        answers = navitia_answers(
            stop_schedules=[stop_schedule('A', 'line:A', ['0605'])], calls=calls
        )
        memory = {}

        def cache(kind, key, creator):
            if (kind, key) not in memory:
                memory[(kind, key)] = creator()
            return memory[(kind, key)]

        url = (
            f'/transport/stops/schedules?date={TODAY_ISO}'
            '&navitia_id=stop_area:TEST:9101'
        )
        with (
            mock.patch.object(navitia, 'get_json', answers),
            mock.patch.object(transport_web, 'cached', cache),
        ):
            first = self.app.get(url).json
            requests_made = len(calls)
            second = self.app.get(url).json

        assert first['lines'] == second['lines']
        assert requests_made == 1
        assert len(calls) == requests_made
