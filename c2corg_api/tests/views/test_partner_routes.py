"""GET /partner-routes: the partner routes of a c2c waypoint or route, derived."""

import json
from dataclasses import dataclass
from datetime import date

import pytest
from sqlalchemy import text

from c2corg_api.models.association import Association
from c2corg_api.models.partner_outing import PartnerOuting, PartnerOutingWaypoint
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale

SKI = ['skitouring']


@dataclass
class Data:
    """The ids of the documents of `data`."""

    summit: int
    old_summit: int  # merged into `summit`
    col: int
    face_nord: int  # the c2c route of the topo 100
    tunnel: int
    face_nord_hiking: int
    old_face_nord: int  # merged into `face_nord`
    ouest_a: int
    ouest_b: int


def _waypoint(session, titles, **fields):
    waypoint = Waypoint(
        waypoint_type=fields.pop('waypoint_type', 'summit'),
        locales=[WaypointLocale(lang=lang, title=title) for lang, title in titles],
        **fields,
    )
    session.add(waypoint)
    session.flush()
    return waypoint.document_id


def _route(session, waypoint, title, prefix='Pic Test', activities=SKI, **fields):
    route = Route(
        activities=activities,
        main_waypoint_id=waypoint,
        locales=[RouteLocale(lang='fr', title=title, title_prefix=prefix)],
        **fields,
    )
    session.add(route)
    session.flush()
    return route.document_id


def _outing(session, source, external_id, day, routes, links=(), **fields):
    """A partner outing, linked to the waypoints `links`: (id, role) pairs."""
    outing = PartnerOuting(
        source=source,
        external_id=external_id,
        url=f'https://{source}.example/{external_id}',
        title=f'{source} {external_id}',
        date=day,
        activities=fields.pop('activities', SKI),
        **({} if routes is ... else {'routes': routes}),
        **fields,
    )
    session.add(outing)
    session.flush()
    for position, (document_id, role) in enumerate(links):
        session.add(
            PartnerOutingWaypoint(
                outing_id=outing.id,
                document_id=document_id,
                role=role,
                position=position,
                method='name',
            )
        )
    session.flush()
    return outing.id


@pytest.fixture
def data(session):
    summit = _waypoint(
        session, [('fr', 'Pic Test'), ('en', 'Test Peak')], elevation=2500
    )
    old_summit = _waypoint(session, [('fr', 'Pic Test (doublon)')], redirects_to=summit)
    col = _waypoint(session, [('fr', 'Col du Test')], waypoint_type='pass')
    face_nord = _route(session, summit, 'Face nord')
    tunnel = _route(session, summit, 'Par le tunnel')
    hiking = _route(session, summit, 'Face nord', activities=['hiking'])
    ouest_a = _route(session, summit, 'Couloir ouest')
    ouest_b = _route(session, summit, 'Couloir ouest')
    # the same title, but merged into another route or empty: not competing
    old_face_nord = _route(session, summit, 'Face nord', redirects_to=face_nord)
    _route(session, summit, 'Face nord', quality='empty')
    # the route is also associated to a pass
    session.add(
        Association(
            parent_document_id=col,
            parent_document_type='w',
            child_document_id=face_nord,
            child_document_type='r',
        )
    )
    session.flush()
    return Data(
        summit,
        old_summit,
        col,
        face_nord,
        tunnel,
        hiking,
        old_face_nord,
        ouest_a,
        ouest_b,
    )


@pytest.fixture
def outings(session, data):
    """The partner outings around the summit; see the tests for what they are."""
    s, c = [(data.summit, 'summit')], [(data.col, 'start')]

    def add(external_id, day, routes, links=(), source='skitour', **fields):
        _outing(session, source, external_id, day, routes, links, **fields)

    def topo(route_id, title, **fields):
        return [{'id': route_id, 'title': title, **fields}]

    # the topo 100: 3 outings, a very old one among them, the newest has the
    # newest title; one of them also goes by the pass
    add(
        'a1',
        date(2024, 12, 20),
        topo('100', 'Pic Test, Face Nord (old title)'),
        s,
        ski_rating_min='3.1',
        ski_rating_max='3.2',
        elevation_max=2490,
        height_diff_up=1100,
        orientations=['N'],
        geom='SRID=3857;POINT(10 20)',
        geom_quality='summit',
    )
    add(
        'a2',
        date(2026, 2, 10),
        topo('100', 'Pic Test, Face nord', url='https://skitour.example/t/100'),
        s + c,
        ski_rating_min='3.2',
        ski_rating_max='3.3',
        elevation_max=2510,
        height_diff_up=1150,
        orientations=['N', 'NE'],
        geom='SRID=3857;POINT(30 40)',
        geom_quality='start',
    )
    face_nord = topo('100', 'Pic Test, Face nord')
    add(
        'a3',
        date(2026, 3, 5),
        face_nord,
        s,
        ski_rating_min='3.1',
        ski_rating_max='3.1',
        elevation_max=2500,
    )
    # the topo 200 goes to the summit that was merged into the first one;
    # its c2c route has a twin
    old_summit = [(data.old_summit, 'summit')]
    add('b1', date(2026, 1, 15), topo('200', 'Pic Test, Couloir ouest'), old_summit)
    # a route with only one outing, no better than "Par le tunnel"
    add('c1', date(2026, 3, 5), topo('300', 'Pic Test, Par le tunnel'), s)
    # gulliver: its route id is a post id, it is stored with a link
    itinerario = topo('77', 'Itinerario', url='https://gulliver.example/77/')
    add('g1', date(2026, 2, 20), itinerario, s, source='gulliver')
    # on foot: the same title as a ski route, but another activity
    add(
        'h1',
        date(2026, 4, 1),
        topo('900', 'Pic Test, Face nord'),
        s,
        'bivouak',
        activities=['hiking'],
    )
    # without routes: NULL, JSON null, and []; they link the summit all the same
    add('n1', date(2026, 4, 2), ..., s)
    add('n2', date(2026, 4, 3), None, s)
    add('n3', date(2026, 4, 4), [], s)
    # a topo of the pass only
    add(
        'd1',
        date(2026, 3, 1),
        topo('500', 'Col du Test, Combe'),
        [(data.col, 'summit')],
    )
    # the topo 100 again, but no link to a waypoint: not found by any
    add('x1', date(2026, 3, 6), face_nord)
    # a route listed twice by one outing counts once; the entries without an
    # id (or not objects) are no route
    twice = topo('600', 'Pic Test, Z') + [
        {'id': '600'},
        {'title': 'x'},
        'x',
        {'id': ''},
    ]
    add('z1', date(2026, 3, 7), twice, s)
    session.flush()


@pytest.fixture
def facts_outings(session, data):
    """Outings around the summit with what the site says of its routes."""
    s = [(data.summit, 'summit')]

    def add(external_id, day, routes, **fields):
        _outing(session, 'skitour', external_id, day, routes, s, **fields)

    def topo(route_id, title, **fields):
        return [{'id': route_id, 'title': title, **fields}]

    # what a site says of its route, in c2c's vocabulary, beats the columns of
    # the outing; the columns of an outing of several routes say nothing of one
    facts = {
        'elevation_max': 1176,
        'height_diff_up': 1287,
        'route_length': 34000,
        'orientations': ['S'],
        'ratings': {'global_rating': 'AD'},
        'grades_raw': {'grade_mtb_up': 'MC+'},
        'start': {'name': 'Villardora', 'elevation': 350},
    }
    add(
        'f1',
        date(2026, 3, 8),
        topo('700', 'Pic Test, Facts', facts=facts),
        elevation_max=9999,
        height_diff_up=9999,
    )
    add(
        'm1',
        date(2026, 3, 9),
        topo('710', 'Pic Test, Multi A') + topo('711', 'Pic Test, Multi B'),
        elevation_max=2800,
        height_diff_up=4250,
        orientations=['W'],
        ski_rating_min='4.2',
        ski_rating_max='4.2',
    )
    session.flush()


def get(client, status=200, **params):
    return client.get('/partner-routes', params=params, status=status)


def by_id(response):
    return {item['id']: item for item in response.json['items']}


def ids(response):
    return [item['id'] for item in response.json['items']]


class TestWaypoint:
    def test_the_routes_of_a_waypoint_by_last_outing_then_count(
        self, client, data, outings
    ):
        response = get(client, w=data.summit)
        # by last outing, then count; the outings without routes (NULL, JSON null,
        # []) name none
        assert ids(response) == [
            'bivouak:900',
            'skitour:600',
            'skitour:100',
            'skitour:300',
            'gulliver:77',
            'skitour:200',
        ]
        assert response.json['total'] == 6

    def test_a_topo_of_three_outings_newest_title_wins(self, client, data, outings):
        item = by_id(get(client, w=data.summit))['skitour:100']
        # the outing without a link to a waypoint is not counted; the date of
        # the oldest is far outside any default window
        assert item['outing_count'] == 3
        assert item['first_outing_date'] == '2024-12-20'
        assert item['last_outing_date'] == '2026-03-05'
        assert item['title'] == 'Pic Test, Face nord'
        # the link stored with the newest outing that has one, else built
        assert item['url'] == 'https://skitour.example/t/100'
        assert item['source'] == 'skitour'
        assert item['activities'] == ['skitouring']
        assert item['credit'] == {
            'site': 'skitour.fr',
            'site_url': 'https://skitour.fr',
        }

    def test_the_figures_of_a_route(self, client, data, outings):
        item = by_id(get(client, w=data.summit))['skitour:100']
        # the highest of the outings; the others of the latest that has them
        assert item['elevation_max'] == 2510
        assert item['height_diff_up'] == 1150
        assert item['orientations'] == ['N', 'NE']
        # the lowest and the highest rating of the group
        assert item['ski_rating_min'] == '3.1'
        assert item['ski_rating_max'] == '3.3'
        # the point of the newest outing that has one
        assert json.loads(item['geometry']['geom'])['coordinates'] == [30, 40]
        assert item['geometry']['quality'] == 'start'
        other = by_id(get(client, w=data.summit))['skitour:300']
        assert other['geometry'] is None
        assert other['elevation_max'] is None
        assert other['ski_rating_min'] is None
        assert other['orientations'] == []

    def test_the_facts_of_the_site_beat_the_columns_of_its_outings(
        self, client, data, facts_outings
    ):
        item = by_id(get(client, w=data.summit))['skitour:700']
        assert item['elevation_max'] == 1176
        assert item['height_diff_up'] == 1287
        assert item['orientations'] == ['S']
        assert item['route_length'] == 34000
        assert item['ratings'] == {'global_rating': 'AD'}
        assert item['grades_raw'] == {'grade_mtb_up': 'MC+'}
        assert item['start'] == {'name': 'Villardora', 'elevation': 350}
        assert item['elevation_min'] is None
        # no facts: empty objects, not null
        plain = by_id(get(client, w=data.summit))['skitour:710']
        assert (plain['ratings'], plain['grades_raw'], plain['start']) == ({}, {}, None)

    def test_an_outing_of_several_routes_gives_none_of_its_columns(
        self, client, data, facts_outings
    ):
        items = by_id(get(client, w=data.summit))
        for route_id in ('skitour:710', 'skitour:711'):
            item = items[route_id]
            assert item['outing_count'] == 1
            assert item['height_diff_up'] is None
            assert item['elevation_max'] is None
            assert item['orientations'] == []
            assert item['ski_rating_min'] is None

    def test_a_link_is_built_from_the_id_when_none_is_stored(
        self, client, data, outings
    ):
        items = by_id(get(client, w=data.summit))
        assert items['skitour:300']['url'] == 'https://skitour.fr/topos/300'
        # gulliver cannot build one: the stored one
        assert items['gulliver:77']['url'] == 'https://gulliver.example/77/'

    def test_the_waypoints_of_a_route(self, client, data, outings):
        items = by_id(get(client, w=data.summit))
        # all the waypoints of its outings, not only the one asked for: the
        # summit first
        assert items['skitour:100']['waypoints'] == [
            {
                'document_id': data.summit,
                'title': 'Pic Test',
                'role': 'summit',
                'outing_count': 3,
            },
            {
                'document_id': data.col,
                'title': 'Col du Test',
                'role': 'start',
                'outing_count': 1,
            },
        ]
        # the merged waypoint is served as the one it was merged into
        assert items['skitour:200']['waypoints'] == [
            {
                'document_id': data.summit,
                'title': 'Pic Test',
                'role': 'summit',
                'outing_count': 1,
            }
        ]

    def test_a_route_listed_twice_counts_once(self, client, data, outings):
        item = by_id(get(client, w=data.summit))['skitour:600']
        assert item['outing_count'] == 1

    def test_the_merged_waypoint_is_followed_both_ways(self, client, data, outings):
        new = get(client, w=data.summit)
        old = get(client, w=data.old_summit)
        assert old.json == new.json
        assert 'skitour:200' in by_id(old)

    def test_only_the_outings_linked_to_the_waypoint_count(self, client, data, outings):
        response = get(client, w=data.col)
        assert ids(response) == ['skitour:500', 'skitour:100']
        # the outing of the topo 100 that goes by the pass, one of three
        assert by_id(response)['skitour:100']['outing_count'] == 1
        assert by_id(response)['skitour:100']['last_outing_date'] == '2026-02-10'


class TestMatch:
    def test_a_title_like_a_c2c_route_matches_it(self, client, data, outings):
        items = by_id(get(client, w=data.summit))
        assert items['skitour:100']['match'] == {
            'document_id': data.face_nord,
            'title': 'Face nord',
            'score': 1.0,
            'method': 'name',
        }
        assert items['skitour:300']['match']['document_id'] == data.tunnel
        # the merged or empty "Face nord" routes do not compete (else a tie), nor
        # does the hiking one: the hiking topo is matched to it, and only it
        assert items['bivouak:900']['match']['document_id'] == data.face_nord_hiking

    def test_the_title_of_the_match_follows_pl(self, client, session, data, outings):
        from c2corg_api.models.route import RouteLocale

        session.add(
            RouteLocale(
                document_id=data.face_nord,
                lang='en',
                title='North face',
                title_prefix='Test Peak',
            )
        )
        session.flush()
        item = by_id(get(client, w=data.summit, pl='en'))['skitour:100']
        assert item['match']['title'] == 'North face'
        assert item['waypoints'][0]['title'] == 'Test Peak'
        item = by_id(get(client, w=data.summit, pl='fr'))['skitour:100']
        assert item['match']['title'] == 'Face nord'

    def test_the_match_of_a_route_does_not_depend_on_the_waypoint_asked(
        self, client, data, outings
    ):
        # the pass has the route by association; the topo goes to the summit too
        by_pass = by_id(get(client, w=data.col))['skitour:100']
        assert by_pass['match']['document_id'] == data.face_nord
        # a topo of the pass only: nothing like
        assert by_id(get(client, w=data.col))['skitour:500']['match'] is None


class TestRoute:
    def test_the_partner_routes_that_are_the_route(self, client, data, outings):
        response = get(client, r=data.face_nord)
        assert ids(response) == ['skitour:100']
        assert response.json['total'] == 1
        assert response.json['items'][0]['match']['document_id'] == data.face_nord

    def test_all_gives_the_other_routes_of_its_waypoints_with_their_match(
        self, client, data, outings
    ):
        response = get(client, r=data.face_nord, all=1)
        items = by_id(response)
        # the waypoints of the route: its main waypoint and the pass
        assert sorted(items) == sorted(
            [
                'bivouak:900',
                'gulliver:77',
                'skitour:100',
                'skitour:200',
                'skitour:300',
                'skitour:500',
                'skitour:600',
            ]
        )
        assert items['skitour:100']['match']['document_id'] == data.face_nord
        assert items['skitour:300']['match']['document_id'] == data.tunnel
        assert items['bivouak:900']['match']['document_id'] == data.face_nord_hiking
        assert items['skitour:200']['match'] is None
        assert response.json['total'] == 7

    def test_the_other_route_asks_for_its_own(self, client, data, outings):
        assert ids(get(client, r=data.tunnel)) == ['skitour:300']
        assert ids(get(client, r=data.face_nord_hiking)) == ['bivouak:900']
        # a route nothing is like
        assert ids(get(client, r=data.ouest_a)) == []
        assert get(client, r=data.ouest_a, all='true').json['total'] == 6

    def test_a_merged_route_answers_as_the_one_it_was_merged_into(
        self, client, data, outings
    ):
        assert (
            get(client, r=data.old_face_nord).json == get(client, r=data.face_nord).json
        )

    def test_the_waypoint_of_the_route_may_be_merged(
        self, client, session, data, outings
    ):
        # a route whose main waypoint was merged into the summit since
        route = _route(session, data.old_summit, 'Autre', prefix='Pic Test')
        _outing(
            session,
            'skitour',
            'm1',
            date(2026, 5, 1),
            [{'id': '700', 'title': 'Pic Test, Autre'}],
            [(data.summit, 'summit')],
        )
        assert ids(get(client, r=route)) == ['skitour:700']


class TestFilters:
    def test_unknown_or_other_documents_give_nothing(self, client, data, outings):
        nothing = {'total': 0, 'items': []}
        assert get(client, w=data.summit + 100000).json == nothing
        for document_id in (data.summit + 100000, data.summit, data.col):
            assert get(client, r=document_id, all=1).json == nothing

    def test_date_counts_the_outings_of_the_range_only(self, client, data, outings):
        response = get(client, w=data.summit, date='2026-02-01,2026-03-01')
        assert ids(response) == ['gulliver:77', 'skitour:100']
        item = by_id(response)['skitour:100']
        assert item['outing_count'] == 1
        assert item['first_outing_date'] == item['last_outing_date'] == '2026-02-10'
        # a day alone
        assert ids(get(client, w=data.summit, date='2026-04-01')) == ['bivouak:900']

    def test_the_span_of_date_is_a_year(self, client, data, outings):
        get(client, w=data.summit, date='2025-02-28,2026-03-01')
        get(client, status=400, w=data.summit, date='2025-02-27,2026-03-01')

    def test_activities(self, client, data, outings):
        assert ids(get(client, w=data.summit, act='hiking')) == ['bivouak:900']
        # the outings of those activities are counted
        response = get(client, w=data.summit, act='skitouring,snowshoeing')
        assert 'bivouak:900' not in ids(response)
        assert get(client, w=data.summit, act='rock_climbing').json['total'] == 0

    def test_sources(self, client, data, outings):
        assert ids(get(client, w=data.summit, sources='gulliver,bivouak')) == [
            'bivouak:900',
            'gulliver:77',
        ]
        assert get(client, w=data.summit, sources='onice').json['total'] == 0

    def test_paging(self, client, data, outings):
        everything = ids(get(client, w=data.summit))
        assert ids(get(client, w=data.summit, limit=2)) == everything[:2]
        page = get(client, w=data.summit, limit=2, offset=4)
        assert ids(page) == everything[4:]
        assert page.json['total'] == 6
        assert ids(get(client, w=data.summit, offset=50)) == []

    def test_paging_a_route_filters_before_it_counts(self, client, data, outings):
        response = get(client, r=data.face_nord, all=1, limit=1, offset=1)
        assert response.json['total'] == 7
        assert len(response.json['items']) == 1
        # without `all`: one, the page after it is empty
        response = get(client, r=data.face_nord, offset=1)
        assert response.json == {'total': 1, 'items': []}


class TestRequest:
    def test_head_and_cache_control(self, client, data, outings):
        response = client.head(f'/partner-routes?w={data.summit}', status=200)
        assert response.headers['Cache-Control'] == 'public, max-age=120'
        response = get(client, w=data.summit)
        assert response.headers['Cache-Control'] == 'public, max-age=120'

    def test_w_or_r_is_required(self, client):
        response = get(client, status=400)
        assert response.json == {
            'status': 'error',
            'errors': [
                {
                    'location': 'querystring',
                    'name': 'w',
                    'description': 'w or r is required',
                }
            ],
        }
        get(client, status=400, act='skitouring')
        get(client, status=400, w='', r='')

    def test_w_and_r_are_exclusive(self, client):
        response = get(client, status=400, w=1, r=2)
        assert response.json['errors'][0]['name'] == 'r'

    @pytest.mark.parametrize(
        ('name', 'value'),
        [
            ('w', 'x'),
            ('w', '0'),
            ('w', '-1'),
            ('r', 'x'),
            ('r', '0'),
            ('act', 'swimming'),
            ('act', 'skitouring,'),
            ('sources', 'nowhere'),
            ('sources', 'c2c'),
            ('sources', 'skitour,'),
            ('date', '2026-13-01'),
            ('date', 'yesterday'),
            ('date', '2026-11-22,2026-11-20'),
            ('date', '2025-01-01,2026-11-22'),
            ('date', '2026-11-01,2026-11-02,2026-11-03'),
            ('all', 'maybe'),
            ('pl', 'xx'),
            ('limit', '0'),
            ('limit', '301'),
            ('limit', 'x'),
            ('offset', '-1'),
            ('offset', 'x'),
        ],
    )
    def test_invalid_parameters(self, client, name, value):
        params = {name: value} if name in ('w', 'r') else {'w': 1, name: value}
        response = get(client, status=400, **params)
        assert response.json == {
            'status': 'error',
            'errors': [
                {
                    'location': 'querystring',
                    'name': name,
                    'description': f'invalid {name}',
                }
            ],
        }

    def test_empty_parameters_are_not_given(self, client, data, outings):
        response = get(client, w=data.summit, r='', act='', sources='', date='', all='')
        assert response.json['total'] == 6

    def test_cached_for_the_same_parameters(self, client, session, data, outings):
        first = get(client, w=data.summit, limit=2).json
        _outing(
            session,
            'skitour',
            'late',
            date(2026, 6, 1),
            [{'id': '800', 'title': 'Pic Test, Late'}],
            [(data.summit, 'summit')],
        )
        # the same normalised query: the cached answer; another is not
        assert get(client, w=data.summit, limit='2').json == first
        assert get(client, w=data.summit, limit=3).json['total'] == 7


class TestSql:
    def test_the_outings_are_found_by_the_index_of_the_links(self, session, data):
        # With the sequential scans off (the tables of a test are tiny), the
        # links are found by an index on their waypoint and the outings by an
        # index. Which index, and which table the plan starts from, is the
        # choice of the planner and depends on the statistics: not asserted
        # (it starts from the date index of the outings when the tables look
        # empty, and probes the primary key of the links).
        from c2corg_api.views.partner_routes import outing_routes_query

        params = {'date': None, 'act': None, 'sources': None}
        sql, binds = outing_routes_query(params, [data.summit])
        session.execute(text('SET LOCAL enable_seqscan = off'))
        plan = '\n'.join(
            row[0] for row in session.execute(text(f'EXPLAIN {sql}'), binds)
        )
        assert 'Seq Scan' not in plan, plan
        assert 'on partner_outing_waypoints pw' in plan, plan
        assert 'Index Cond: (document_id = ANY' in plan, plan
