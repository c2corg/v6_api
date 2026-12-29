import datetime
import json
import os
from unittest import mock
from urllib.parse import quote

import pytest
import requests

from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.transport import navitia
from c2corg_api.transport.navitia import DailyBudget, NavitiaError
from c2corg_api.transport.network import KnownLine, KnownStop

# a Monday
DAY = datetime.date(2026, 10, 26)
SUNDAY = datetime.date(2026, 11, 1)
LON, LAT = 6.7738, 46.0538
STOP = KnownStop('stop_area:KNOWN', 'Gare', 'fr-se', LON, LAT)
LINE = KnownLine('line:Y02', 'Y02', 'Annemasse - Sixt', 'Cars', 'Coach', 'fr-se')


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(navitia, 'paris_today', lambda: DAY)


@pytest.fixture
def week():
    return navitia.Week(DAY)


def direct(kind, key, creator):
    """No cache: always creates."""
    return creator()


class MemoryCache:
    def __init__(self):
        self.values = {}

    def __call__(self, kind, key, creator):
        if (kind, key) not in self.values:
            self.values[(kind, key)] = creator()
        return self.values[(kind, key)]


def stop_schedule(code, line_id, times, network='Haute-Savoie - Reseau 74'):
    return {
        'route': {'id': 'route:' + line_id, 'line': {'id': line_id}},
        'display_informations': {
            'code': code,
            'label': code,
            'name': 'Line ' + code,
            'color': 'AFCA0B',
            'text_color': 'FFFFFF',
            'network': network,
            'commercial_mode': 'Coach',
            'direction': 'Annemasse',
        },
        'date_times': [{'date_time': time} for time in times],
    }


class FakeNavitia:
    """Answers like Navitia, and remembers the paths asked for."""

    def __init__(self, stop_schedules=None, route_schedules=None):
        self.calls = []
        # the ids Navitia does not have any more
        self.gone = ()
        self.stop_schedules = stop_schedules or []
        self.route_schedules = route_schedules or []

    def __call__(self, path, params=None):
        self.calls.append((path, params))
        if any(quote(navitia_id, safe='') in path for navitia_id in self.gone):
            raise NavitiaError(404, 'unknown_object')
        if path.startswith('/coord/'):
            return {'regions': ['fr-se']}
        if path.endswith('/stop_schedules'):
            wide = params['duration'] > 7 * 86400
            return {'stop_schedules': self.stop_schedules if not wide else self.wide}
        if path.endswith('/route_schedules'):
            return {'route_schedules': self.route_schedules}
        raise AssertionError('unexpected path ' + path)

    wide = []

    def paths(self):
        return [path.split('/')[-1] for path, _ in self.calls]


@pytest.fixture(autouse=True)
def no_budget(monkeypatch):
    """Nothing is counted in Redis."""
    monkeypatch.setattr(navitia.navitia_views, 'consume_navitia_budget', lambda: None)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeNavitia()
    monkeypatch.setattr(navitia, 'get_json', fake)
    return fake


def test_date_times_are_read():
    assert navitia.parse_date_time('20261026T060500') == (DAY, '06:05')
    assert navitia.parse_date_time('') is None
    assert navitia.parse_date_time('20261326T060500') is None
    assert navitia.parse_date_time(None) is None


def test_a_week_starts_on_monday_but_not_before_today(monkeypatch):
    thursday = DAY + datetime.timedelta(days=3)
    monkeypatch.setattr(navitia, 'paris_today', lambda: thursday)

    # seven days from today, kept with the week of today
    for day in (thursday, SUNDAY, DAY):
        current = navitia.Week(day)
        assert (current.monday, current.first) == (DAY, thursday)
        assert current.last == thursday + datetime.timedelta(days=6)

    following = navitia.Week(thursday + datetime.timedelta(days=7))
    assert following.first == following.monday == DAY + datetime.timedelta(days=7)
    assert following.last == SUNDAY + datetime.timedelta(days=7)


def test_departures_with_the_days_of_each(week):
    data = {
        'stop_schedules': [
            stop_schedule('B', 'line:B', []),
            stop_schedule(
                'A',
                'line:A',
                [
                    '20261026T170000',
                    '20261026T060500',
                    '20261026T060500',
                    '20261027T060500',
                    '20261031T090000',
                    '20261102T080000',
                ],
            ),
        ]
    }

    lines, last = navitia.parse_stop_schedules(data, week)

    assert last == SUNDAY
    # lines that run come first
    assert [line['code'] for line in lines] == ['A', 'B']
    # the one of the next week is left out
    assert lines[0]['departures'] == [
        {'time': '06:05', 'days': [1, 2], 'on_demand': False},
        {'time': '09:00', 'days': [6], 'on_demand': False},
        {'time': '17:00', 'days': [1], 'on_demand': False},
    ]
    assert lines[0]['line_id'] == 'line:A'
    assert lines[0]['color'] == 'AFCA0B'
    assert lines[0]['mode'] == 'Coach'
    assert lines[1]['departures'] == []


def test_next_day_with_a_departure():
    data = {
        'stop_schedules': [
            stop_schedule(
                'A', 'line:A', ['20261030T060500', '20261028T060500', '20261026T080000']
            )
        ]
    }

    assert navitia.next_running_date(data, DAY) == '2026-10-28'
    assert navitia.next_running_date({'stop_schedules': []}, DAY) is None


def stop_timetable(cached, stop=STOP, **options):
    return navitia.stop_timetable(stop, DAY, cached, **options)


def test_stop_timetable_makes_one_request_then_none(fake):
    fake.stop_schedules = [stop_schedule('A', 'line:A', ['20261026T060500'])]
    cache = MemoryCache()

    first = stop_timetable(cache)
    second = stop_timetable(cache)

    assert first == second
    assert first['stop_area'] == {
        'id': 'stop_area:KNOWN',
        'name': 'Gare',
        'lon': LON,
        'lat': LAT,
    }
    assert first['published'] is True
    assert [d['time'] for d in first['lines'][0]['departures']] == ['06:05']
    assert (first['first_day'], first['last_day']) == ('2026-10-26', '2026-11-01')
    assert first['next_date'] is None
    ((path, params),) = fake.calls
    assert path == '/coverage/fr-se/stop_areas/stop_area%3AKNOWN/stop_schedules'
    assert params['data_freshness'] == 'base_schedule'
    assert params['from_datetime'] == '20261026T000000'
    assert params['duration'] == 7 * 86400


def test_the_days_of_a_week_share_one_request(fake):
    cache = MemoryCache()

    for day in (DAY, DAY + datetime.timedelta(days=2), SUNDAY):
        navitia.stop_timetable(STOP, day, cache)
        navitia.line_timetable(LINE, day, cache)

    assert fake.paths() == ['stop_schedules', 'route_schedules']


def test_a_week_with_too_many_departures_stops_at_the_last_whole_day(monkeypatch, week):
    monkeypatch.setattr(navitia, 'MAX_ITEMS', 3)
    times = ['20261026T060500', '20261027T060500', '20261028T060500']
    data = {'stop_schedules': [stop_schedule('A', 'line:A', times)]}

    # Wednesday may have other departures, that Navitia cut
    lines, last = navitia.parse_stop_schedules(data, week)
    assert last == DAY + datetime.timedelta(days=1)
    assert [d['days'] for d in lines[0]['departures']] == [[1, 2]]

    stops = [('A', 'Annemasse')]
    table = route_schedule('Sixt', stops, [[time] for time in times])
    directions, _, last = navitia.parse_route_schedules(
        {'route_schedules': [table]}, week
    )
    assert last == DAY + datetime.timedelta(days=1)
    assert [trip['days'] for trip in directions[0]['trips']] == [[1, 2]]


def test_a_stop_without_region_asks_for_it(fake):
    stop_timetable(direct, STOP._replace(region=None))

    assert fake.paths() == ['6.7738;46.0538', 'stop_schedules']


def test_an_id_navitia_does_not_have_any_more_is_asked_once(fake):
    fake.gone = ['stop_area:KNOWN', 'line:Y02']
    cache = MemoryCache()

    for _ in range(2):
        assert stop_timetable(cache) is None
        assert line_timetable(cache) is None

    assert fake.paths() == ['stop_schedules', 'route_schedules']


def test_an_id_cannot_change_the_path(fake):
    stop_timetable(direct, STOP._replace(navitia_id='a/../../lines/b'))

    ((path, _),) = fake.calls
    assert path == '/coverage/fr-se/stop_areas/a%2F..%2F..%2Flines%2Fb/stop_schedules'


def test_the_next_day_of_service_is_only_searched_when_asked_for(fake):
    fake.stop_schedules = [stop_schedule('A', 'line:A', [])]
    fake.wide = [stop_schedule('A', 'line:A', ['20261102T060500'])]
    cache = MemoryCache()

    assert stop_timetable(cache)['next_date'] is None
    assert fake.paths() == ['stop_schedules']

    assert stop_timetable(cache, search_next=True)['next_date'] == '2026-11-02'
    assert fake.paths() == ['stop_schedules'] * 2


def test_the_next_day_is_not_searched_when_something_runs(fake):
    fake.stop_schedules = [stop_schedule('A', 'line:A', ['20261026T060500'])]

    assert stop_timetable(direct, search_next=True)['next_date'] is None
    assert len(fake.calls) == 1


@pytest.fixture
def too_far(monkeypatch):
    """Navitia has no timetable for that day yet."""
    calls = []

    def refuse(path, params=None):
        calls.append(path)
        raise NavitiaError(404, 'date_out_of_bounds')

    monkeypatch.setattr(navitia, 'get_json', refuse)
    return calls


def test_a_week_not_published_yet_is_not_a_week_without_service(too_far):
    stop = stop_timetable(direct, search_next=True)
    line = line_timetable(direct, search_next=True)

    assert (stop['published'], stop['lines'], stop['next_date']) == (False, [], None)
    assert (line['published'], line['directions']) == (False, [])
    assert 'asked_on' not in stop
    # no next day to search either
    assert len(too_far) == 2


def test_a_day_not_published_yet_is_asked_again_the_next_day(monkeypatch, too_far):
    cache = MemoryCache()
    line_timetable(cache)
    line_timetable(cache)
    assert len(too_far) == 1

    tomorrow = navitia.paris_today() + datetime.timedelta(days=1)
    monkeypatch.setattr(navitia, 'paris_today', lambda: tomorrow)
    line_timetable(cache)
    line_timetable(cache)
    assert len(too_far) == 2


def line_timetable(cached, line=LINE, **options):
    return navitia.line_timetable(line, DAY, cached, **options)


def route_schedule(direction, stops, columns):
    """stops: [(id, name)]; columns: one list of times (or None) per trip."""
    rows = []
    for index, (stop_id, name) in enumerate(stops):
        rows.append(
            {
                'stop_point': {
                    'id': 'stop_point:' + stop_id,
                    'name': name,
                    'label': f'{name} (Annecy)',
                    'stop_area': {'id': 'stop_area:' + stop_id},
                },
                'date_times': [
                    {'date_time': column[index] or ''} for column in columns
                ],
            }
        )
    return {
        'display_informations': {'direction': direction},
        'table': {'headers': [{} for _ in columns], 'rows': rows},
    }


def test_route_schedules_are_read_trip_by_trip(week):
    data = {
        'route_schedules': [
            route_schedule(
                'Sixt',
                [('A', 'Annemasse'), ('B', 'Cluses'), ('C', 'Sixt')],
                [
                    ['20261026T060500', '20261026T070500', '20261026T074500'],
                    ['20261027T060500', '20261027T070500', '20261027T074500'],
                    ['20261026T170500', None, '20261026T182000'],
                    ['20261031T080000', None, '20261031T092000'],
                    ['20261102T060500', '20261102T070500', '20261102T074500'],
                ],
            )
        ]
    }

    directions, stop_area_ids, last = navitia.parse_route_schedules(data, week)

    assert last == SUNDAY
    assert stop_area_ids == ['stop_area:A', 'stop_area:B', 'stop_area:C']
    assert len(directions) == 1
    assert directions[0]['direction'] == 'Sixt'
    assert [stop['name'] for stop in directions[0]['stops']] == [
        'Annemasse',
        'Cluses',
        'Sixt',
    ]
    # the same trip on two days is one trip; the one of the next week is left out
    assert directions[0]['trips'] == [
        {'times': ['06:05', '07:05', '07:45'], 'days': [1, 2], 'on_demand': False},
        {'times': ['08:00', None, '09:20'], 'days': [6], 'on_demand': False},
        {'times': ['17:05', None, '18:20'], 'days': [1], 'on_demand': False},
    ]


def test_a_trip_that_ends_after_midnight_belongs_to_the_day_it_starts(week):
    data = {
        'route_schedules': [
            route_schedule(
                'Sixt',
                [('A', 'Annemasse'), ('C', 'Sixt')],
                [
                    ['20261025T233000', '20261026T001500'],
                    ['20261101T233000', '20261102T001500'],
                    ['20261102T001000', '20261102T005500'],
                ],
            )
        ]
    }

    directions, _, _ = navitia.parse_route_schedules(data, week)

    assert directions[0]['trips'] == [
        {'times': ['23:30', '00:15'], 'days': [7], 'on_demand': False}
    ]


def test_line_timetable_makes_one_request_then_none(fake):
    fake.route_schedules = [
        route_schedule(
            'Sixt',
            [('A', 'Annemasse'), ('C', 'Sixt')],
            [['20261026T060500', '20261026T074500']],
        )
    ]
    cache = MemoryCache()

    first = line_timetable(cache)
    second = line_timetable(cache)

    assert first == second
    assert first['line'] == {
        'line_id': 'line:Y02',
        'code': 'Y02',
        'name': 'Annemasse - Sixt',
        'network': 'Cars',
        'mode': 'Coach',
    }
    assert first['stop_area_ids'] == ['stop_area:A', 'stop_area:C']
    assert first['next_date'] is None
    assert [path for path, _ in fake.calls] == [
        '/coverage/fr-se/lines/line%3AY02/route_schedules'
    ]


def test_line_without_trips_that_week_gives_the_next_day(fake):
    fake.route_schedules = [route_schedule('Sixt', [('A', 'Annemasse')], [[None]])]

    def wide_route_schedules(path, params=None):
        if path.endswith('/route_schedules') and params['duration'] > 7 * 86400:
            return {
                'route_schedules': [
                    route_schedule('Sixt', [('A', 'Annemasse')], [['20261102T060500']])
                ]
            }
        return FakeNavitia.__call__(fake, path, params)

    with mock.patch.object(navitia, 'get_json', wide_route_schedules):
        assert line_timetable(direct)['next_date'] is None
        result = line_timetable(direct, search_next=True)

    assert result['directions'][0]['trips'] == []
    assert result['next_date'] == '2026-11-02'


def test_daily_budget_stops_the_requests_beyond_the_cap():
    counts = iter([1, 2, 3])
    budget = DailyBudget(2, counter=lambda day: next(counts), today=lambda: DAY)

    budget.consume()
    budget.consume()
    with pytest.raises(NavitiaError) as error:
        budget.consume()
    assert error.value.status == 429


def test_daily_budget_is_ignored_when_unlimited_or_when_the_counter_is_down():
    DailyBudget(0, counter=lambda day: 10**9).consume()
    DailyBudget(5).consume()

    def broken(day):
        raise ConnectionError

    DailyBudget(5, counter=broken).consume()


def answer(status, body=None):
    response = mock.Mock(status_code=status, ok=status < 400)
    response.json.return_value = body or {'ok': True}
    return response


def test_the_reason_of_a_404_is_kept(monkeypatch):
    monkeypatch.setenv('NAVITIA_API_KEY', 'key')
    body = {'error': {'id': 'date_out_of_bounds', 'message': '...'}}
    with mock.patch.object(requests, 'get', return_value=answer(404, body)):
        with pytest.raises(NavitiaError, match='date_out_of_bounds'):
            navitia.get_json('/x')


def test_the_requests_count_in_the_budget_of_the_api(monkeypatch):
    monkeypatch.setenv('NAVITIA_API_KEY', 'key')
    refused = HTTPServiceUnavailable('navitia_budget_exceeded', {'Retry-After': '60'})
    with (
        mock.patch.object(requests, 'get') as get,
        mock.patch.object(
            navitia.navitia_views, 'consume_navitia_budget', side_effect=refused
        ),
    ):
        with pytest.raises(NavitiaError) as error:
            navitia.get_json('/x')
    assert (error.value.status, error.value.code) == (503, 'navitia_budget_exceeded')
    assert error.value.headers == {'Retry-After': '60'}
    get.assert_not_called()


@pytest.mark.parametrize(
    'status, expected',
    [(404, 404), (400, 400), (500, 502), (403, 502), (429, 502)],
)
def test_navitia_errors_become_errors_of_the_api(monkeypatch, status, expected):
    monkeypatch.setenv('NAVITIA_API_KEY', 'key')
    with mock.patch.object(requests, 'get', return_value=answer(status)):
        with pytest.raises(NavitiaError) as error:
            navitia.get_json('/coverage/fr-se/lines')
    assert error.value.status == expected


def test_navitia_timeout_and_missing_key(monkeypatch):
    monkeypatch.setenv('NAVITIA_API_KEY', 'key')
    with mock.patch.object(requests, 'get', side_effect=requests.exceptions.Timeout):
        with pytest.raises(NavitiaError) as error:
            navitia.get_json('/x')
    assert error.value.status == 504

    monkeypatch.delenv('NAVITIA_API_KEY')
    with pytest.raises(NavitiaError) as error:
        navitia.get_json('/x')
    assert error.value.status == 500


def test_navitia_request_carries_the_key_and_the_parameters(monkeypatch):
    monkeypatch.setenv('NAVITIA_API_KEY', 'secret')
    with mock.patch.object(requests, 'get', return_value=answer(200)) as get:
        assert navitia.get_json('/coord/1;2', {'a': 1}) == {'ok': True}

    args, kwargs = get.call_args
    assert args[0] == 'https://api.navitia.io/v1/coord/1;2'
    assert kwargs['headers'] == {'Authorization': 'secret'}
    assert kwargs['params'] == {'a': 1}


def test_a_point_without_coverage(monkeypatch):
    monkeypatch.setattr(navitia, 'get_json', lambda path, params=None: {'regions': []})

    with pytest.raises(NavitiaError) as error:
        navitia.region_of(0.0, 0.0, direct)
    assert error.value.status == 404


def test_on_demand_departures_of_a_stop_are_flagged(week):
    schedule = stop_schedule('Y02', 'line:Y02', ['20261026T060500', '20261026T170000'])
    schedule['date_times'][1]['additional_informations'] = ['on_demand_transport']

    lines, _ = navitia.parse_stop_schedules({'stop_schedules': [schedule]}, week)

    assert [(d['time'], d['on_demand']) for d in lines[0]['departures']] == [
        ('06:05', False),
        ('17:00', True),
    ]


def test_on_demand_trips_of_a_line_are_flagged(week):
    data = {
        'route_schedules': [
            route_schedule(
                'Sixt',
                [('A', 'Annemasse'), ('B', 'Sixt')],
                [
                    ['20261026T060500', '20261026T070500'],
                    ['20261026T170500', '20261026T180500'],
                ],
            )
        ]
    }
    table = data['route_schedules'][0]['table']
    table['headers'][0]['additional_informations'] = ['odt_with_stop_time']
    table['rows'][0]['date_times'][1]['additional_informations'] = [
        'on_demand_transport'
    ]

    directions, _, _ = navitia.parse_route_schedules(data, week)

    assert [trip['on_demand'] for trip in directions[0]['trips']] == [True, True]
    del table['headers'][0]['additional_informations']
    directions, _, _ = navitia.parse_route_schedules(data, week)
    assert [trip['on_demand'] for trip in directions[0]['trips']] == [False, True]


def test_a_real_route_schedules_answer_of_navitia(week):
    """Shortened answer of Navitia for the line Y02 of Haute-Savoie, a Monday."""
    path = os.path.join(os.path.dirname(__file__), 'navitia_route_schedules.json')
    with open(path, encoding='utf-8') as answer:
        data = json.load(answer)

    directions, stop_area_ids, _ = navitia.parse_route_schedules(data, week)

    assert len(directions) == 2
    assert len(stop_area_ids) == 6
    towards_sixt, towards_annemasse = directions
    assert [stop['name'] for stop in towards_sixt['stops']][0] == 'Gare Routière'
    # the first and third trips run on demand
    assert [trip['on_demand'] for trip in towards_sixt['trips']] == [True, False, True]
    assert towards_sixt['trips'][0]['times'][0] == '08:35'
    # Navitia leaves a cell empty when a trip does not call at a stop
    assert towards_annemasse['trips'][0]['times'][0] == '06:05'
    assert all(len(trip['times']) == 3 for trip in towards_annemasse['trips'])


def test_a_real_stop_schedules_answer_of_navitia(week):
    """Answer of Navitia for the stop of Sixt-Fer-à-Cheval, a Monday."""
    path = os.path.join(os.path.dirname(__file__), 'navitia_stop_schedules.json')
    with open(path, encoding='utf-8') as answer:
        data = json.load(answer)

    lines, _ = navitia.parse_stop_schedules(data, week)

    # the lines that run come first
    assert [(line['code'], bool(line['departures'])) for line in lines] == [
        ('Y02', True),
        ('Y94', True),
        ('Y02', False),
        ('Y94', False),
    ]
    departures = {d['time']: d['on_demand'] for d in lines[0]['departures']}
    assert list(departures) == ['06:05', '06:55', '09:40', '12:30', '15:30']
    assert [time for time, on_demand in departures.items() if on_demand] == ['09:40']
    assert lines[0]['line_id'] == 'line:R74:HAUTExSAVOIE:Line:1007006:LOC'
    assert [d['time'] for d in lines[1]['departures']] == ['06:45', '10:15', '19:15']
    assert lines[0]['color'] == 'AFCA0B'
