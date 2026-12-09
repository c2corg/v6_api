"""GET /partner-outings with `for_route` / `for_waypoint`: the relation of each item."""

from dataclasses import dataclass
from datetime import date

import pytest
from sqlalchemy import event

from c2corg_api.models.association import Association
from c2corg_api.models.route import RouteLocale
from c2corg_api.tests.views.test_partner_outings import _outing as _c2c_outing
from c2corg_api.tests.views.test_partner_routes import _outing as _partner_outing
from c2corg_api.tests.views.test_partner_routes import _route, _waypoint
from c2corg_api.views.partner_outings import (
    _c2c_side,
    _partner_side,
    cache_key,
    parse_params,
)

TODAY = date(2026, 11, 24)
RANGE = '2026-11-01,2026-11-24'
# the bbox of the page (EPSG:3857): the outings "here" are inside, the others far
BBOX = '0,0,1000,1000'
HERE = '100 100'
FAR = '900000 900000'
HIKING = ['hiking']


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr('c2corg_api.views.partner_outings.today', lambda: TODAY)


@dataclass
class Data:
    """The ids of the documents of `data`."""

    summit: int
    old_summit: int  # merged into `summit`
    other_summit: int
    col: int  # a parking associated to the route
    face_nord: int  # the c2c route of the topo 100
    old_face_nord: int  # merged into `face_nord`
    tunnel: int  # the c2c route of the topo 300, another route of the summit
    couloir_a: int  # two routes of the same name: the topo 200 is none of them
    couloir_b: int
    arete: int  # a route of the other summit
    c2c: dict  # {name: c2c outing id}


def _associate(session, parent, parent_type, child):
    session.add(
        Association(
            parent_document_id=parent,
            parent_document_type=parent_type,
            child_document_id=child,
            child_document_type='o',
        )
    )


@pytest.fixture
def data(session, user_ids):
    summit = _waypoint(session, [('fr', 'Pic Test'), ('en', 'Test Peak')])
    old_summit = _waypoint(session, [('fr', 'Pic Test (doublon)')], redirects_to=summit)
    other = _waypoint(session, [('fr', 'Autre Pic')])
    col = _waypoint(session, [('fr', 'Col du Test')], waypoint_type='access')
    face_nord = _route(session, summit, 'Face nord')
    old_face_nord = _route(session, summit, 'Face nord', redirects_to=face_nord)
    tunnel = _route(session, summit, 'Par le tunnel')
    couloir_a = _route(session, summit, 'Couloir ouest')
    couloir_b = _route(session, summit, 'Couloir ouest')
    arete = _route(session, other, 'Arete', prefix='Autre Pic')
    session.add(
        Association(
            parent_document_id=col,
            parent_document_type='w',
            child_document_id=face_nord,
            child_document_type='r',
        )
    )

    day = date
    c2c = {
        # associated to the route: in the bbox, or far (not returned: only the
        # partner outings of the reference are added to the selection)
        'route': _c2c_outing(session, {'fr': 'route'}, day(2026, 11, 20), HERE),
        'route_far': _c2c_outing(session, {'fr': 'route far'}, day(2026, 11, 21), FAR),
        # associated to the merged route
        'old_route': _c2c_outing(session, {'fr': 'old'}, day(2026, 11, 12), HERE),
        # a route of the summit that is not the route
        'tunnel': _c2c_outing(session, {'fr': 'tunnel'}, day(2026, 11, 19), HERE),
        'near': _c2c_outing(session, {'fr': 'near'}, day(2026, 11, 16), HERE),
        # a route of another summit
        'other': _c2c_outing(session, {'fr': 'other'}, day(2026, 11, 15), HERE),
    }
    session.flush()
    _associate(session, face_nord, 'r', c2c['route'])
    _associate(session, face_nord, 'r', c2c['route_far'])
    _associate(session, old_face_nord, 'r', c2c['old_route'])
    _associate(session, tunnel, 'r', c2c['tunnel'])
    _associate(session, arete, 'r', c2c['other'])
    session.flush()

    s, o, t = summit, old_summit, other
    face = [{'id': '100', 'title': 'Pic Test, Face nord'}]
    tun = [{'id': '300', 'title': 'Pic Test, Par le tunnel'}]

    def partner(external_id, when, routes, links=(), point=FAR, source='skitour'):
        _partner_outing(
            session,
            source,
            external_id,
            when,
            routes,
            links,
            geom=f'SRID=3857;POINT({point})',
            geom_quality='summit',
        )

    # the topo 100 is the route: linked or not, here or far
    partner('r-in', day(2026, 11, 20), face, [(s, 'summit')], HERE)
    partner('r-far', day(2026, 11, 10), face, [(s, 'summit')])
    # not linked to any waypoint, far: found by its route only
    partner('r-free', day(2026, 11, 5), face)
    # the same route id on another site is another route
    partner('b-free', day(2026, 11, 6), face, source='bivouak')
    # a year ago: out of the window, but it is what links the topo 100 to the summit
    partner('r-old', day(2026, 5, 1), face, [(s, 'summit')])
    # the topo 300 is the route `tunnel`; linked by a merged waypoint, or the topo
    # 200, which is none of the two routes of that name
    partner('s-far', day(2026, 11, 22), tun, [(s, 'summit')])
    partner('s-old', day(2026, 11, 19), tun, [(o, 'summit')])
    # linked as a start, no route
    partner('s-start', day(2026, 11, 21), [], [(s, 'start')])
    ouest = [{'id': '200', 'title': 'Pic Test, Couloir ouest'}]
    partner('tie', day(2026, 11, 18), ouest, [(s, 'summit')])
    # in the bbox, linked to another summit or to none
    partner('near', day(2026, 11, 23), [{'id': '777', 'title': 'Nowhere'}], (), HERE)
    partner('other', day(2026, 11, 17), [], [(t, 'summit')], HERE)
    # linked to the waypoint associated to the route: a start (the parking of
    # the route: not a summit of it) and a summit
    partner('col-start', day(2026, 11, 13), [], [(col, 'start')])
    partner('col-summit', day(2026, 11, 14), [], [(col, 'summit')])
    # far, linked to nothing: never returned
    partner('lost', day(2026, 11, 16), [])
    session.flush()
    return Data(
        summit,
        old_summit,
        other,
        col,
        face_nord,
        old_face_nord,
        tunnel,
        couloir_a,
        couloir_b,
        arete,
        c2c,
    )


def get(client, status=200, **params):
    return client.get('/partner-outings', params=params, status=status)


def listing(client, **params):
    params = {'date': RANGE, 'bbox': BBOX, **params}
    return get(client, **params)


def relations(response):
    return {item['id']: item['relation'] for item in response.json['items']}


def ids(response):
    return [item['id'] for item in response.json['items']]


def c2c(data, name):
    return f'c2c:{data.c2c[name]}'


# what `for_route=face_nord` gives, in order: the relation, then the day (newest
# first), then the source (c2c first), then the id
def expected_for_route(data):
    return [
        (c2c(data, 'route'), 'route'),
        ('skitour:r-in', 'route'),
        (c2c(data, 'old_route'), 'route'),
        ('skitour:r-far', 'route'),
        ('skitour:r-free', 'route'),
        ('skitour:s-far', 'summit'),
        (c2c(data, 'tunnel'), 'summit'),
        ('skitour:s-old', 'summit'),
        ('skitour:tie', 'summit'),
        ('skitour:col-summit', 'summit'),
        ('skitour:near', 'nearby'),
        ('skitour:other', 'nearby'),
        (c2c(data, 'near'), 'nearby'),
        (c2c(data, 'other'), 'nearby'),
    ]


class TestForRoute:
    def test_every_item_has_its_relation_in_that_order(self, client, data):
        response = listing(client, for_route=data.face_nord)
        expected = expected_for_route(data)
        assert [(i['id'], i['relation']) for i in response.json['items']] == expected
        # the total counts the union
        assert response.json['total'] == len(expected)

    def test_without_the_reference_those_far_are_not_there(self, client, data):
        # the bbox selects 7 (here: 'near' of both sides, ...), not the far ones
        plain = listing(client)
        assert 'skitour:r-far' not in ids(plain)
        assert 'skitour:r-free' not in ids(plain)
        assert 'skitour:s-far' not in ids(plain)
        assert all('relation' not in item for item in plain.json['items'])

    def test_a_partner_outing_of_the_route_far_from_the_bbox_is_returned(
        self, client, data
    ):
        response = listing(client, for_route=data.face_nord, pl='fr')
        by_id = {i['id']: i for i in response.json['items']}
        # linked to the summit, far
        far = by_id['skitour:r-far']
        assert far['relation'] == 'route'
        assert far['match'] == {
            'document_id': data.face_nord,
            'title': 'Face nord',
            'score': 1.0,
        }
        # not even linked to a waypoint, far: found by its route
        free = by_id['skitour:r-free']
        assert free['relation'] == 'route'
        assert free['match']['document_id'] == data.face_nord
        assert free['geometry'] is not None

    def test_the_same_route_id_of_another_site_is_not_the_route(self, client, data):
        assert 'bivouak:b-free' not in ids(listing(client, for_route=data.face_nord))

    def test_the_outings_of_the_summit_far_from_the_bbox_are_returned(
        self, client, data
    ):
        found = relations(listing(client, for_route=data.face_nord))
        # linked through a merged waypoint, or by the topo of another route of
        # the summit
        assert found['skitour:s-far'] == 'summit'
        assert found['skitour:s-old'] == 'summit'

    def test_the_others_in_the_bbox_are_nearby(self, client, data):
        found = relations(listing(client, for_route=data.face_nord))
        assert found['skitour:near'] == 'nearby'
        assert found['skitour:other'] == 'nearby'
        assert found[c2c(data, 'near')] == 'nearby'
        assert found[c2c(data, 'other')] == 'nearby'

    def test_what_is_far_and_unrelated_is_not_returned(self, client, data):
        response = listing(client, for_route=data.face_nord)
        assert 'skitour:lost' not in ids(response)
        # a c2c outing of the route is not added to the selection: only the
        # partner outings are
        assert c2c(data, 'route_far') not in ids(response)

    def test_a_near_tie_is_not_the_route(self, client, data):
        response = listing(client, for_route=data.couloir_a)
        found = relations(response)
        # the topo 200 names a route of two c2c routes of the same name
        assert found['skitour:tie'] == 'summit'
        assert not any(
            i.get('match') for i in response.json['items'] if i['id'] == 'skitour:tie'
        )
        assert [k for k, v in found.items() if v == 'route'] == []

    def test_c2c_outings(self, client, data):
        items = {
            i['id']: i for i in listing(client, for_route=data.face_nord).json['items']
        }
        assert items[c2c(data, 'route')]['relation'] == 'route'
        # no `match` for a c2c outing: its routes say it
        assert 'match' not in items[c2c(data, 'route')]
        # a route of the summit, the summit itself (an association)
        assert items[c2c(data, 'tunnel')]['relation'] == 'summit'
        assert items[c2c(data, 'other')]['relation'] == 'nearby'

    def test_the_match_is_only_on_the_partner_outings_of_the_route(self, client, data):
        response = listing(client, for_route=data.face_nord)
        for item in response.json['items']:
            if item['relation'] == 'route' and item['source'] != 'c2c':
                assert item['match']['document_id'] == data.face_nord
            else:
                assert 'match' not in item

    def test_a_merged_route_answers_as_the_one_it_was_merged_into(self, client, data):
        new = listing(client, for_route=data.face_nord)
        old = listing(client, for_route=data.old_face_nord)
        assert old.json == new.json
        # the c2c outing associated to the old route is of the route
        assert relations(new)[c2c(data, 'old_route')] == 'route'

    def test_the_match_title_follows_pl(self, client, session, data):
        session.add(
            RouteLocale(
                document_id=data.face_nord,
                lang='en',
                title='North face',
                title_prefix='Test Peak',
            )
        )
        session.flush()
        titles = {
            pl: {
                i['id']: i['match']['title']
                for i in listing(client, for_route=data.face_nord, pl=pl).json['items']
                if 'match' in i
            }
            for pl in ('en', 'fr')
        }
        assert set(titles['en'].values()) == {'North face'}
        assert set(titles['fr'].values()) == {'Face nord'}

    def test_the_window_does_not_change_what_the_route_is(self, client, data):
        # only the outing of the 5th is in the window: the topo 100 is the route
        # of the summit because of the outings out of it
        response = listing(
            client, for_route=data.face_nord, date='2026-11-04,2026-11-05'
        )
        assert relations(response) == {'skitour:r-free': 'route'}

    def test_a_route_with_no_partner_route(self, client, data):
        response = listing(client, for_route=data.arete)
        found = relations(response)
        # the outings of the other summit's waypoint are `summit` for that summit
        assert found['skitour:other'] == 'summit'
        assert found[c2c(data, 'other')] == 'route'
        assert 'route' not in {v for k, v in found.items() if k.startswith('skitour:')}

    def test_the_filters_apply_to_every_part(self, client, data):
        # sources: no c2c outing, and the partner ones of the reference stay
        only = listing(client, for_route=data.face_nord, sources='skitour')
        assert not [i for i in ids(only) if i.startswith('c2c:')]
        assert 'skitour:r-far' in ids(only)
        # c2c only: nothing is added to the selection
        c2c_only = listing(client, for_route=data.face_nord, sources='c2c')
        assert all(i.startswith('c2c:') for i in ids(c2c_only))
        assert c2c(data, 'route_far') not in ids(c2c_only)
        # the activity: every outing of the topo 100 is on skis
        assert ids(listing(client, for_route=data.face_nord, act='hiking')) == []

    def test_without_selection_only_the_outings_of_the_reference_are_returned(
        self, client, data
    ):
        response = get(client, for_route=data.face_nord, date=RANGE)
        found = relations(response)
        # the ones of the route and of its summits, sorted; no c2c outing (they
        # are selected by the selection alone), nothing of `nearby`
        assert list(found.items()) == [
            (i, r)
            for i, r in expected_for_route(data)
            if i.startswith('skitour:') and r != 'nearby'
        ]
        assert found['skitour:r-free'] == 'route'
        assert 'skitour:lost' not in found
        assert 'skitour:near' not in found
        assert response.json['total'] == len(found)

    def test_the_selection_of_w_alone_counts(self, client, data):
        # `w` selects (c2c outings of its routes) and the reference adds its own
        response = get(client, for_route=data.face_nord, date=RANGE, w=data.summit)
        assert c2c(data, 'route') in ids(response)
        assert 'skitour:r-far' in ids(response)

    def test_without_selection_and_c2c_only_there_is_nothing(self, client, data):
        response = get(client, for_route=data.face_nord, date=RANGE, sources='c2c')
        assert response.json['total'] == 0
        assert response.json['items'] == []

    def test_only_a_summit_link_counts_for_a_route(self, client, data):
        # the parking associated to the route: a link as a start is no outing of
        # the route's summits, a link as a summit is
        found = relations(listing(client, for_route=data.face_nord))
        assert found['skitour:col-summit'] == 'summit'
        assert 'skitour:col-start' not in found
        # for the waypoint itself every role counts
        found = relations(listing(client, for_waypoint=data.col))
        assert found['skitour:col-start'] == 'summit'
        assert found['skitour:col-summit'] == 'summit'
        # the same for the summit of the route: a start there counts for the
        # waypoint, not for the route
        assert 'skitour:s-start' not in relations(
            listing(client, for_route=data.face_nord)
        )
        found = relations(listing(client, for_waypoint=data.summit))
        assert found['skitour:s-start'] == 'summit'

    def test_the_matched_routes_are_capped_by_their_outings(
        self, client, session, data, monkeypatch
    ):
        # a second partner route that is the route too, with fewer outings
        _partner_outing(
            session,
            'skitour',
            'r101',
            date(2026, 11, 8),
            [{'id': '101', 'title': 'Pic Test, Face nord'}],
            [(data.summit, 'summit')],
        )
        session.flush()
        both = relations(listing(client, for_route=data.face_nord))
        assert both['skitour:r101'] == 'route'
        monkeypatch.setattr('c2corg_api.views.partner_routes.MAX_MATCHED_ROUTES', 1)
        capped = relations(listing(client, for_route=data.face_nord, limit=300))
        # the topo 100 has the most outings: it stays; the other is a plain summit
        assert capped['skitour:r-far'] == 'route'
        assert capped['skitour:r101'] == 'summit'

    def test_the_outings_of_the_routes_are_read_by_alternatives(self):
        from c2corg_api.views.partner_outings import _route_outings_query

        sql, binds = _route_outings_query({('skitour', '1'): 1.0, ('gulliver', '9'): 1})
        assert sql.count(' OR ') == 1
        assert 'jsonb_array_elements' not in sql
        assert binds == {
            'src0': 'gulliver',
            'route0': '[{"id": "9"}]',
            'src1': 'skitour',
            'route1': '[{"id": "1"}]',
        }


class TestForWaypoint:
    def test_relations(self, client, data):
        response = listing(client, for_waypoint=data.summit)
        found = relations(response)
        assert found == {
            c2c(data, 'route'): 'summit',
            'skitour:r-in': 'summit',
            c2c(data, 'old_route'): 'summit',
            'skitour:r-far': 'summit',
            'skitour:s-far': 'summit',
            'skitour:s-start': 'summit',
            c2c(data, 'tunnel'): 'summit',
            'skitour:s-old': 'summit',
            'skitour:tie': 'summit',
            'skitour:near': 'nearby',
            'skitour:other': 'nearby',
            c2c(data, 'near'): 'nearby',
            c2c(data, 'other'): 'nearby',
        }
        assert response.json['total'] == len(found)

    def test_no_route_relation_and_no_match(self, client, data):
        response = listing(client, for_waypoint=data.summit)
        assert all('match' not in item for item in response.json['items'])
        assert 'route' not in relations(response).values()
        # the topo 100 is not looked for: what is not linked nor near is absent
        assert 'skitour:r-free' not in ids(response)

    def test_the_summit_come_first(self, client, data):
        response = listing(client, for_waypoint=data.summit)
        order = list(relations(response).values())
        assert order == sorted(order, key=['summit', 'nearby'].index)

    def test_a_merged_waypoint_answers_as_the_one_it_was_merged_into(
        self, client, data
    ):
        new = listing(client, for_waypoint=data.summit)
        old = listing(client, for_waypoint=data.old_summit)
        assert old.json == new.json
        # linked to the old one
        assert relations(new)['skitour:s-old'] == 'summit'

    def test_another_waypoint(self, client, data):
        found = relations(listing(client, for_waypoint=data.other_summit))
        assert found['skitour:other'] == 'summit'
        assert found[c2c(data, 'other')] == 'summit'
        assert found['skitour:near'] == 'nearby'
        assert 'skitour:r-far' not in found


class TestOrderAndPaging:
    def test_the_pages_follow_the_order_and_the_total_is_the_union(self, client, data):
        full = listing(client, for_route=data.face_nord)
        total = full.json['total']
        assert total == 14
        pages = []
        for offset in range(0, total, 4):
            page = listing(client, for_route=data.face_nord, limit=4, offset=offset)
            assert page.json['total'] == total
            pages += ids(page)
        assert pages == ids(full)

    def test_the_route_is_on_the_first_page_whatever_its_date(self, client, data):
        # r-free is the oldest of all but the nearby ones are newer
        first = listing(client, for_route=data.face_nord, limit=5)
        assert ids(first)[-1] == 'skitour:r-free'
        assert set(relations(first).values()) == {'route'}
        second = listing(client, for_route=data.face_nord, limit=5, offset=5)
        assert set(relations(second).values()) == {'summit'}

    def test_without_the_reference_the_order_is_the_day(self, client, data):
        plain = listing(client)
        days = [item['date'] for item in plain.json['items']]
        assert days == sorted(days, reverse=True)


class TestRequest:
    def test_both_references_are_refused(self, client, data):
        response = get(
            client, for_route=data.face_nord, for_waypoint=data.summit, status=400
        )
        assert response.json == {
            'status': 'error',
            'errors': [
                {
                    'location': 'querystring',
                    'name': 'for_waypoint',
                    'description': 'for_route and for_waypoint cannot be used together',
                }
            ],
        }

    @pytest.mark.parametrize('name', ['for_route', 'for_waypoint'])
    @pytest.mark.parametrize('value', ['x', '0', '-1', '1.5'])
    def test_invalid_ids(self, client, name, value):
        response = get(client, status=400, **{name: value})
        assert response.json['errors'][0]['name'] == name
        assert response.json['errors'][0]['description'] == f'invalid {name}'

    @pytest.mark.parametrize('name', ['for_route', 'for_waypoint'])
    def test_empty_is_not_given(self, client, data, name):
        assert get(client, **{name: ''}).json == get(client).json

    def test_an_unknown_reference_answers_as_without(self, client, data):
        plain = listing(client)
        assert 'relation' not in plain.json['items'][0]
        # no such document, a document of another type, empty or a merged route
        # that is gone: no relation, the same answer
        for name, value in (
            ('for_route', 999999),
            ('for_route', data.summit),
            ('for_waypoint', 999999),
            ('for_waypoint', data.face_nord),
        ):
            assert listing(client, **{name: value}).json == plain.json

    def test_the_span_of_the_date_is_lifted_for_a_reference_that_exists(
        self, client, data
    ):
        year = '2025-11-23,2026-11-24'
        for name, value in (
            ('for_route', data.face_nord),
            ('for_waypoint', data.summit),
        ):
            assert get(client, date=year, **{name: value}).json['total'] > 0
            get(client, date='2025-11-22,2026-11-24', status=400, **{name: value})
        get(client, date=year, status=400)

    def test_an_unknown_reference_keeps_the_span_of_a_listing(self, client, data):
        for name, value in (
            ('for_route', 999999),
            ('for_route', data.summit),  # not a route
            ('for_waypoint', data.face_nord),  # not a waypoint
        ):
            response = get(
                client, date='2026-08-01,2026-11-24', status=400, **{name: value}
            )
            assert response.json['errors'][0]['name'] == 'date'
            assert response.json['errors'][0]['description'] == 'invalid date'
            # 31 days are fine, as without
            get(client, date='2026-10-24,2026-11-24', **{name: value})
        # `w` lifts it, with or without a reference
        get(client, date='2026-08-01,2026-11-24', w=data.summit, for_route=999999)

    def test_the_default_window_stays(self, client, data):
        response = get(client, for_route=data.face_nord, bbox=BBOX)
        # 2026-11-11 to 2026-11-24: not r-far (the 10th), not r-free
        assert 'skitour:r-far' not in ids(response)
        assert relations(response)['skitour:r-in'] == 'route'

    def test_the_reference_is_in_the_cache_key(self, client, data):
        a = parse_params({'for_route': '5'})
        b = parse_params({'for_waypoint': '5'})
        plain = parse_params({})
        assert len({cache_key(a), cache_key(b), cache_key(plain)}) == 3
        assert 'for_route' in cache_key(a)
        # and the answers differ
        assert (
            listing(client, for_route=data.face_nord).json
            != listing(client, for_waypoint=data.summit).json
        )

    def test_without_a_reference_nothing_changes(self, client, data):
        params = parse_params({})
        # no new key: the cache keys of the listings are what they were
        assert 'for_route' not in params
        assert 'for_waypoint' not in params
        assert cache_key(params) == cache_key(parse_params({'for_route': ''}))
        # no new column in the SQL
        assert ' rel' not in _partner_side(params, {})
        assert ' rel' not in _c2c_side(params, {})
        assert ' rel' in _partner_side(params, {}, relation=True)
        assert ' rel' in _c2c_side(params, {}, relation=True)

    def test_head(self, client, data):
        response = client.head(
            '/partner-outings', params={'for_route': data.face_nord}, status=200
        )
        assert response.headers['Cache-Control'] == 'public, max-age=120'


class TestCost:
    @staticmethod
    def count(db_connection, call):
        statements = []

        def record(_conn, _cursor, statement, *_rest):
            statements.append(statement)

        event.listen(db_connection, 'before_cursor_execute', record)
        try:
            call()
        finally:
            event.remove(db_connection, 'before_cursor_execute', record)
        return len(statements)

    def test_a_few_more_queries_whatever_the_size(
        self, client, session, db_connection, data
    ):
        # every item on the page, c2c included: the page's own queries are the same
        def call(**params):
            return lambda: listing(client, limit=300, **params)

        plain = self.count(db_connection, call())
        for_waypoint = self.count(db_connection, call(for_waypoint=data.summit))
        for_route = self.count(db_connection, call(for_route=data.face_nord))
        # a waypoint: it (1), the merges (1), its linked outings (1); a route: it,
        # its waypoints and the merges (3), the matching (at most 5), the linked
        # outings and those of its partner routes (2)
        assert 0 < for_waypoint - plain <= 3
        assert 0 < for_route - plain <= 10
        # many more outings: no query per outing
        for n in range(30):
            _partner_outing(
                session,
                'skitour',
                f'more{n}',
                date(2026, 11, 2 + n % 20),
                [{'id': '100', 'title': 'Pic Test, Face nord'}],
                [(data.summit, 'summit')],
            )
        session.flush()
        assert (
            self.count(db_connection, call(for_route=data.face_nord, offset=1))
            == for_route
        )
        assert (
            self.count(db_connection, call(for_waypoint=data.summit, offset=1))
            == for_waypoint
        )
